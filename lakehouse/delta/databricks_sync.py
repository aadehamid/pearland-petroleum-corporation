#!/usr/bin/env python3
"""WP-8A Live Databricks Free Edition Synced-Copy KPI Parity Runner (UC-6, ADR-0045, ADR-0055, ADR-0064, ADR-0065, ADR-0067).

Implements the cross-engine equivalence check between local DuckDB (read-only over R2 Delta)
and Databricks Free Edition workspace-managed Delta tables inside an isolated schema
(`workspace.ppc_wp8a_parity`):
1. Resolves either a persistent version-pinned `WP-5` R2 Delta table (e.g.
   `s3://pearland-petroleum-corp/delta/kpi_store/slice1_gold_kpi_facts` at `pinned_delta_version`)
   or, in synthetic fixture mode, publishes deterministic Slice 1 observable KPI & operational-metric
   input rows under a temporary `_probe/wp8a_parity_<run_tag>/` prefix in the standard bucket.
2. Recomputes Slice 1 KPIs, constituent operational metrics, market indicators, SQL NULL handling,
   and threshold statuses (`GREEN`/`AMBER`/`RED`/`UNRESOLVED`) in local DuckDB via read-only
   `delta_scan(...)`, verifies parity with the version-pinned `delta-rs` snapshot in persistent mode,
   and exports the pinned R2 Delta snapshot to Parquet.
3. Syncs the exported Parquet snapshot into run-scoped Databricks Free Edition workspace-managed
   Delta tables inside `workspace.ppc_wp8a_parity` via Unity Catalog Volume Files API +
   `read_files` (failing closed when `require_primary_uc_volume=True`; otherwise falling back
   strictly on `QUOTA_EXCEEDED` / `UC_RESOURCE_QUOTA_EXCEEDED` to a bounded `<= 1,000`-row
   parameterized multi-row `INSERT INTO ... USING DELTA`, `ADR-0065`). Verifies loaded row count,
   executes the identical SQL recomputation query on the Databricks Free Edition Serverless SQL
   Warehouse, and runs `diff_duckdb_vs_databricks_kpis` (`SEM-10`, `EA03C-11`).
4. Cleans up only objects created by this run (temporary R2 `_probe/` prefix in fixture mode and
   run-scoped Databricks tables/volume, never using `CASCADE` and never touching persistent `WP-5`
   tables or pre-existing Databricks volumes) in `finally`.

Per `ADR-0065` and `ADR-0067` (`D3-A`), `wp8a_exit_criterion_met` is `true` ONLY when a
Dagster-launched run with verified `ppc/delta_table` tags reads a persistent version-pinned `WP-5`
R2 Delta table, uses the primary UC Volume Files API + `read_files` path, verifies zero KPI drift
and SQL NULL handling, and completes Databricks cleanup with zero errors. Never prints, logs, or
writes tokens, emails, account IDs, or R2 endpoints to evidence or escaping errors.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

import duckdb

from lakehouse.delta.databricks_parity import diff_duckdb_vs_databricks_kpis
from lakehouse.delta.wp0_probes import (
    DELTA_CONCURRENCY_POOL_KEY,
    DELTA_CONCURRENCY_POOL_LIMIT,
    delta_table_run_tags,
)

REPO_ROOT = Path(__file__).resolve().parents[2]

DEFAULT_DATABRICKS_CATALOG = "workspace"
DEFAULT_DATABRICKS_SCHEMA = "ppc_wp8a_parity"
WP8A_JOB_NAME = "wp8a_databricks_kpi_parity_job"
FALLBACK_MAX_ROWS = 1000
INPUT_SOURCE_SCOPE = "SLICE1_OBSERVABLE_SYNTHETIC_FIXTURE_PENDING_PERSISTENT_WP5_DELTA_EXPORT"
PERSISTENT_WP5_INPUT_SOURCE_SCOPE = "PERSISTENT_VERSION_PINNED_WP5_DELTA_TABLE_ON_R2"
PERSISTENT_WP5_DELTA_SUBPATH = "delta/kpi_store/slice1_gold_kpi_facts"
PERSISTENT_WP5_TABLE_TAG = "slice1_gold_kpi_facts"

_SAFE_SQL_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_REDACT_R2_RE = re.compile(r"(?:https?://)?[^\s\"']*r2\.cloudflarestorage\.com[^\s\"']*", re.IGNORECASE)
_REDACT_DBX_HOST_RE = re.compile(r"(?:https?://)?[^\s\"']*cloud\.databricks\.com[^\s\"']*", re.IGNORECASE)
_REDACT_TOKEN_RE = re.compile(r"(?i)\b(dapi[a-z0-9]{8,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})")
_REDACT_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_REDACT_AUTH_RE = re.compile(
    r"(?i)\b(Authorization|Bearer|R2_SECRET_ACCESS_KEY|R2_ACCESS_KEY_ID|R2_ACCOUNT_ID|"
    r"DATABRICKS_TOKEN|account_id|access_key_id|secret_access_key)\s*[:=]?\s*\S+(?:\s+\S+)?"
)
_REDACT_HEX_SECRET_RE = re.compile(r"(?<![A-Za-z0-9])[0-9a-fA-F]{32,}(?![A-Za-z0-9])")


def _safe_ident(name: str) -> str:
    if not _SAFE_SQL_IDENT.fullmatch(name):
        raise ValueError(f"Unsafe SQL identifier: {name!r}")
    return name


def _validate_persistent_delta_args(
    persistent_r2_delta_subpath: str | None,
    pinned_delta_version: int | None,
) -> tuple[str | None, str]:
    """Validate optional persistent R2 Delta subpath and version pin fail-closed."""
    if persistent_r2_delta_subpath is None:
        return None, "slice1_kpi_inputs"
    if pinned_delta_version is None or pinned_delta_version < 0:
        raise ValueError("persistent_r2_delta_subpath requires non-negative pinned_delta_version")
    clean_subpath = persistent_r2_delta_subpath.strip("/")
    if not clean_subpath.startswith("delta/") or ".." in clean_subpath:
        raise ValueError(f"Unsafe persistent R2 Delta subpath: {persistent_r2_delta_subpath!r}")
    return clean_subpath, clean_subpath.rsplit("/", 1)[-1]


def _sanitize_sync_error(message: str) -> str:
    """Redact tokens, emails, auth headers, bare 32+-hex secrets/IDs, Databricks hosts, and R2 endpoints from errors."""
    cleaned = _REDACT_R2_RE.sub("[REDACTED_R2_ENDPOINT]", message)
    cleaned = _REDACT_DBX_HOST_RE.sub("[REDACTED_DATABRICKS_HOST]", cleaned)
    cleaned = _REDACT_TOKEN_RE.sub("[REDACTED_TOKEN]", cleaned)
    cleaned = _REDACT_EMAIL_RE.sub("[REDACTED_EMAIL]", cleaned)
    cleaned = _REDACT_AUTH_RE.sub(r"\1=[REDACTED]", cleaned)
    cleaned = _REDACT_HEX_SECRET_RE.sub("[REDACTED_HEX]", cleaned)
    return cleaned


def _is_uc_volume_quota_error(exc: Exception) -> bool:
    """Return True iff the exception is Databricks Unity Catalog volume quota exhaustion (ADR-0065)."""
    msg = str(exc)
    return "QUOTA_EXCEEDED" in msg or "UC_RESOURCE_QUOTA_EXCEEDED" in msg


def _validate_fallback_rows(records: Sequence[Mapping[str, Any]]) -> None:
    """Enforce ADR-0065 fallback bounds (non-empty and <= 1,000 rows from exported R2 Parquet)."""
    count = len(records)
    if count <= 0:
        raise RuntimeError("Fallback ingest requires at least 1 exported Parquet row")
    if count > FALLBACK_MAX_ROWS:
        raise RuntimeError(
            f"Fallback row count {count} exceeds ADR-0065 cap of {FALLBACK_MAX_ROWS} rows; "
            "use UC Volume Files API + read_files or obtain a new ADR"
        )


def _canonical_sha256(obj: Any) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _git_head_state() -> tuple[str, bool]:
    try:
        sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True).strip()
        dirty = bool(
            subprocess.check_output(
                ["git", "status", "--porcelain", "--untracked-files=no"], cwd=REPO_ROOT, text=True
            ).strip()
        )
        return sha, dirty
    except Exception:
        return "unknown", True


def build_slice1_kpi_input_rows() -> list[dict[str, Any]]:
    """Observable Slice 1 synthetic KPI, operational-metric, market-indicator, and NULL/UNRESOLVED inputs.

    Every KPI row binds to an EPM KPI registered in `semantic/mappings/epm_kpi_bindings.yaml`.
    Per ADR-0065 Item 2 Condition 4, hard-coded input rows are classed `SYNTHETIC` and hold
    observable values only (reading nothing from the canonical world or hidden bucket).
    """
    return [
        {
            "release_id": "SCN-A-REL-1",
            "branch_id": "scn-a-baseline",
            "kpi_name": "Unplanned Capacity Loss",
            "measure_class": "KPI",
            "effective_at_utc": "2026-06-15T08:15:30Z",
            "unit": "bbl/day",
            "calc_mode": "DIFF",
            "numerator_val": 36000.0,
            "denominator_val": 30000.0,
            "threshold_direction": "LOWER_IS_BETTER",
            "green_limit": 2000.0,
            "amber_limit": 5000.0,
            "provenance_class": "SYNTHETIC",
        },
        {
            "release_id": "SCN-A-REL-1",
            "branch_id": "scn-a-baseline",
            "kpi_name": "Refinery Utilization",
            "measure_class": "KPI",
            "effective_at_utc": "2026-06-15T08:15:30Z",
            "unit": "%",
            "calc_mode": "RATIO_PCT",
            "numerator_val": 174000.0,
            "denominator_val": 180000.0,
            "threshold_direction": "HIGHER_IS_BETTER",
            "green_limit": 95.0,
            "amber_limit": 90.0,
            "provenance_class": "SYNTHETIC",
        },
        {
            "release_id": "SCN-A-REL-1",
            "branch_id": "scn-a-baseline",
            "kpi_name": "Margin Capture %",
            "measure_class": "KPI",
            "effective_at_utc": "2026-06-15T08:15:30Z",
            "unit": "%",
            "calc_mode": "RATIO_PCT",
            "numerator_val": 4275000.0,
            "denominator_val": 4500000.0,
            "threshold_direction": "HIGHER_IS_BETTER",
            "green_limit": 96.0,
            "amber_limit": 92.0,
            "provenance_class": "SYNTHETIC",
        },
        {
            "release_id": "SCN-A-REL-1",
            "branch_id": "scn-a-baseline",
            "kpi_name": "ULSD Netback CPG",
            "measure_class": "KPI",
            "effective_at_utc": "2026-06-15T08:15:30Z",
            "unit": "cents/gal",
            "calc_mode": "DIRECT",
            "numerator_val": 214.50,
            "denominator_val": 1.0,
            "threshold_direction": "HIGHER_IS_BETTER",
            "green_limit": 210.0,
            "amber_limit": 195.0,
            "provenance_class": "SYNTHETIC",
        },
        {
            "release_id": "SCN-A-REL-1",
            "branch_id": "scn-a-baseline",
            "kpi_name": "Inventory Days of Cover",
            "measure_class": "KPI",
            "effective_at_utc": "2026-06-15T08:15:30Z",
            "unit": "days",
            "calc_mode": "DIRECT",
            "numerator_val": None,
            "denominator_val": 1.0,
            "threshold_direction": "HIGHER_IS_BETTER",
            "green_limit": 7.0,
            "amber_limit": 4.0,
            "provenance_class": "SYNTHETIC",
        },
        {
            "release_id": "SCN-A-REL-1",
            "branch_id": "scn-a-baseline",
            "kpi_name": "HCU 4B Feed Throughput",
            "measure_class": "OPERATIONAL_METRIC",
            "effective_at_utc": "2026-06-15T08:15:30Z",
            "unit": "bbl/day",
            "calc_mode": "DIRECT",
            "numerator_val": 30000.0,
            "denominator_val": 1.0,
            "threshold_direction": "HIGHER_IS_BETTER",
            "green_limit": 32000.0,
            "amber_limit": 28000.0,
            "provenance_class": "SYNTHETIC",
        },
        {
            "release_id": "SCN-A-REL-1",
            "branch_id": "scn-a-baseline",
            "kpi_name": "ULSD Crack Spread Reference",
            "measure_class": "MARKET_INDICATOR",
            "effective_at_utc": "2026-06-15T08:15:30Z",
            "unit": "USD/bbl",
            "calc_mode": "DIRECT",
            "numerator_val": 24.75,
            "denominator_val": 1.0,
            "threshold_direction": "HIGHER_IS_BETTER",
            "green_limit": 20.0,
            "amber_limit": 15.0,
            "provenance_class": "SYNTHETIC",
        },
        {
            "release_id": "SCN-A-REL-1",
            "branch_id": "scn-a-h2cont",
            "kpi_name": "Unplanned Capacity Loss",
            "measure_class": "KPI",
            "effective_at_utc": "2026-06-15T08:15:30Z",
            "unit": "bbl/day",
            "calc_mode": "DIFF",
            "numerator_val": 36000.0,
            "denominator_val": 25945.1,
            "threshold_direction": "LOWER_IS_BETTER",
            "green_limit": 2000.0,
            "amber_limit": 5000.0,
            "provenance_class": "SYNTHETIC",
        },
    ]


def build_kpi_recompute_sql(source_table_expr: str) -> str:
    """Shared ANSI SQL recomputation executed identically on DuckDB and Databricks SQL."""
    val_expr = (
        "CASE "
        "WHEN numerator_val IS NULL OR denominator_val IS NULL OR denominator_val = 0.0 THEN NULL "
        "WHEN calc_mode = 'RATIO_PCT' THEN ROUND(100.0 * numerator_val / denominator_val, 6) "
        "WHEN calc_mode = 'DIFF' THEN ROUND(numerator_val - denominator_val, 6) "
        "ELSE ROUND(numerator_val, 6) "
        "END"
    )
    return f"""
    WITH computed AS (
        SELECT
            release_id,
            branch_id,
            kpi_name,
            measure_class,
            effective_at_utc,
            unit,
            threshold_direction,
            green_limit,
            amber_limit,
            {val_expr} AS value
        FROM {source_table_expr}
    )
    SELECT
        release_id,
        branch_id,
        kpi_name,
        measure_class,
        effective_at_utc,
        unit,
        value,
        CASE
            WHEN value IS NULL THEN 'UNRESOLVED'
            WHEN threshold_direction = 'HIGHER_IS_BETTER' THEN
                CASE
                    WHEN value >= green_limit THEN 'GREEN'
                    WHEN value >= amber_limit THEN 'AMBER'
                    ELSE 'RED'
                END
            ELSE
                CASE
                    WHEN value <= green_limit THEN 'GREEN'
                    WHEN value <= amber_limit THEN 'AMBER'
                    ELSE 'RED'
                END
        END AS threshold_status
    FROM computed
    ORDER BY release_id, branch_id, kpi_name, measure_class, effective_at_utc
    """


def _rows_from_cursor(cur: Any) -> list[dict[str, Any]]:
    cols = [d[0] for d in cur.description]
    out: list[dict[str, Any]] = []
    for raw in cur.fetchall():
        rec = dict(zip(cols, raw))
        val = rec.get("value")
        out.append(
            {
                "release_id": str(rec["release_id"]),
                "branch_id": str(rec["branch_id"]),
                "kpi_name": str(rec["kpi_name"]),
                "measure_class": str(rec["measure_class"]),
                "effective_at_utc": str(rec["effective_at_utc"]),
                "unit": str(rec["unit"]),
                "value": None if val is None else float(val),
                "threshold_status": str(rec["threshold_status"]),
            }
        )
    return out


def compute_kpis_local_duckdb(rows: Sequence[Mapping[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Run the shared KPI recomputation query offline in local DuckDB over an Arrow table."""
    import pyarrow as pa

    input_rows = list(rows) if rows is not None else build_slice1_kpi_input_rows()
    schema = pa.schema(
        [
            ("release_id", pa.string()),
            ("branch_id", pa.string()),
            ("kpi_name", pa.string()),
            ("measure_class", pa.string()),
            ("effective_at_utc", pa.string()),
            ("unit", pa.string()),
            ("calc_mode", pa.string()),
            ("numerator_val", pa.float64()),
            ("denominator_val", pa.float64()),
            ("threshold_direction", pa.string()),
            ("green_limit", pa.float64()),
            ("amber_limit", pa.float64()),
            ("provenance_class", pa.string()),
        ]
    )
    tbl = pa.Table.from_pylist(input_rows, schema=schema)
    con = duckdb.connect(":memory:")
    try:
        con.register("slice1_kpi_inputs", tbl)
        cur = con.execute(build_kpi_recompute_sql("slice1_kpi_inputs"))
        return _rows_from_cursor(cur)
    finally:
        con.close()


def _resolve_databricks_connection(
    *,
    host: str | None = None,
    warehouse_id: str | None = None,
    profile: str | None = None,
) -> dict[str, str]:
    """Resolve Databricks host, warehouse http_path, and ephemeral OAuth token via CLI or env."""
    env_host = (host or os.environ.get("DATABRICKS_HOST", "")).strip().rstrip("/")
    env_token = os.environ.get("DATABRICKS_TOKEN", "").strip()
    env_http_path = os.environ.get("DATABRICKS_HTTP_PATH", "").strip()
    cli = shutil.which("databricks")

    profile_args = ["--profile", profile] if profile else []
    if not env_host:
        if not cli:
            raise RuntimeError("DATABRICKS_HOST unset and databricks CLI not found")
        desc = json.loads(
            subprocess.check_output([cli, "auth", "describe", "--output", "json", *profile_args], text=True, timeout=30.0)
        )
        env_host = str(desc.get("details", {}).get("host", "")).strip().rstrip("/")
        if not env_host:
            raise RuntimeError("Unable to resolve Databricks host from CLI auth describe")

    if not env_token:
        if not cli:
            raise RuntimeError("DATABRICKS_TOKEN unset and databricks CLI not found")
        tok_doc = json.loads(
            subprocess.check_output(
                [cli, "auth", "token", "--host", env_host, *profile_args], text=True, timeout=30.0
            )
        )
        env_token = str(tok_doc.get("access_token", "")).strip()
        if not env_token:
            raise RuntimeError("Databricks CLI did not return an OAuth access_token")

    resolved_wh_id = (warehouse_id or os.environ.get("DATABRICKS_WAREHOUSE_ID", "")).strip()
    if not env_http_path:
        if resolved_wh_id:
            env_http_path = f"/sql/1.0/warehouses/{resolved_wh_id}"
        else:
            if not cli:
                raise RuntimeError("DATABRICKS_HTTP_PATH/WAREHOUSE_ID unset and databricks CLI not found")
            whs = json.loads(
                subprocess.check_output([cli, "warehouses", "list", "--output", "json", *profile_args], text=True, timeout=30.0)
            )
            if not whs:
                raise RuntimeError("No Databricks SQL warehouses found")
            resolved_wh_id = str(whs[0]["id"])
            env_http_path = f"/sql/1.0/warehouses/{resolved_wh_id}"
    elif not resolved_wh_id and "/warehouses/" in env_http_path:
        resolved_wh_id = env_http_path.rsplit("/warehouses/", 1)[-1].strip("/")

    return {
        "host": env_host,
        "token": env_token,
        "http_path": env_http_path,
        "warehouse_id": resolved_wh_id,
    }


def _build_launcher_metadata(
    *,
    launched_by: str,
    dagster_run_id: str | None = None,
    dagster_observed_run_tags: Mapping[str, str] | None = None,
    expected_table_tag: str = PERSISTENT_WP5_TABLE_TAG,
    dagster_execution_mode: str | None = None,
    dagster_coordinator_enforced: bool = False,
) -> dict[str, Any]:
    """Build honest launcher metadata derived from observed Dagster instance and run context."""
    observed_tags = (
        {str(k): str(v) for k, v in dagster_observed_run_tags.items()}
        if (launched_by == "dagster" and dagster_observed_run_tags)
        else {}
    )
    declared_tags = delta_table_run_tags(expected_table_tag)
    exact_tag_match = (
        launched_by == "dagster"
        and observed_tags.get(DELTA_CONCURRENCY_POOL_KEY) == expected_table_tag
    )
    exec_mode = dagster_execution_mode if launched_by == "dagster" else None
    coordinator_enforced = bool(exact_tag_match and dagster_coordinator_enforced)
    return {
        "launched_by": launched_by,
        "dagster_run_id": dagster_run_id if launched_by == "dagster" else None,
        "dagster_job_name": WP8A_JOB_NAME,
        "dagster_execution_mode": exec_mode,
        "dagster_declared_run_tags": declared_tags,
        "dagster_observed_run_tags": observed_tags,
        "dagster_concurrency_pool_key": DELTA_CONCURRENCY_POOL_KEY,
        "dagster_concurrency_pool_limit": DELTA_CONCURRENCY_POOL_LIMIT,
        "dagster_run_tags_verified": exact_tag_match,
        "dagster_coordinator_enforced": coordinator_enforced,
        "dagster_concurrency_enforced_in_this_run": coordinator_enforced,
    }


def _evaluate_wp8a_exit_criterion(
    *,
    status_ok: bool,
    is_persistent_wp5: bool,
    pinned_delta_version: int | None,
    launcher_meta: Mapping[str, Any],
    primary_uc_volume_used: bool,
) -> bool:
    """Return True iff every ADR-0065 / ADR-0067 D3-A WP-8A exit requirement passed."""
    return bool(
        status_ok
        and is_persistent_wp5
        and pinned_delta_version is not None
        and pinned_delta_version >= 0
        and launcher_meta.get("launched_by") == "dagster"
        and bool(launcher_meta.get("dagster_run_id"))
        and bool(launcher_meta.get("dagster_run_tags_verified"))
        and primary_uc_volume_used
    )


def _execute_wp8a_live_parity(
    *,
    r2_standard_env_path: str | Path,
    safe_cat: str,
    safe_schema: str,
    host: str | None,
    warehouse_id: str | None,
    profile: str | None,
    launched_by: str,
    dagster_run_id: str | None,
    dagster_observed_run_tags: Mapping[str, str] | None,
    persistent_r2_delta_subpath: str | None = None,
    pinned_delta_version: int | None = None,
    require_primary_uc_volume: bool = False,
    dagster_execution_mode: str | None = None,
    dagster_coordinator_enforced: bool = False,
) -> dict[str, Any]:
    import pyarrow as pa
    import pyarrow.parquet as pq_mod
    import requests
    from databricks import sql as dbsql
    from deltalake import CommitProperties, DeltaTable, Transaction, write_deltalake

    from lakehouse.delta.wp0_probes import (
        delete_r2_prefix,
        load_env_file,
        make_s3_client,
        r2_storage_options,
    )

    is_persistent_wp5 = persistent_r2_delta_subpath is not None
    clean_subpath, expected_table_tag = _validate_persistent_delta_args(
        persistent_r2_delta_subpath, pinned_delta_version
    )

    git_sha, git_dirty = _git_head_state()
    std_env = load_env_file(r2_standard_env_path)
    r2_bucket = std_env["R2_BUCKET"]
    s3 = make_s3_client(std_env)
    storage_opts = r2_storage_options(std_env)
    dbx = _resolve_databricks_connection(host=host, warehouse_id=warehouse_id, profile=profile)

    run_tag = uuid.uuid4().hex[:10]
    r2_prefix: str | None = None if is_persistent_wp5 else f"_probe/wp8a_parity_{run_tag}"
    r2_table_uri = (
        f"s3://{r2_bucket}/{clean_subpath}"
        if is_persistent_wp5
        else f"s3://{r2_bucket}/{r2_prefix}/slice1_kpi_inputs"
    )
    inputs_table_name = f"slice1_kpi_inputs_{run_tag}"
    recomputed_table_name = f"slice1_kpi_recomputed_{run_tag}"
    inputs_fqn = f"{safe_cat}.{safe_schema}.{inputs_table_name}"
    recomputed_fqn = f"{safe_cat}.{safe_schema}.{recomputed_table_name}"
    volume_name = f"staging_{run_tag}"
    volume_fqn = f"{safe_cat}.{safe_schema}.{volume_name}"
    vol_file = f"/Volumes/{safe_cat}/{safe_schema}/{volume_name}/slice1_kpi_inputs_{run_tag}.parquet"

    t0 = time.monotonic()
    r2_deleted = 0
    r2_cleanup_error: str | None = None
    dbx_cleanup_errors: list[str] = []
    dbx_cleaned = False
    outer_exc: Exception | None = None
    try:
        try:
            # 1. Resolve version-pinned R2 Delta source (persistent WP-5 table or ephemeral _probe fixture)
            if is_persistent_wp5:
                assert pinned_delta_version is not None
                dt_latest = DeltaTable(r2_table_uri, storage_options=storage_opts)
                if int(dt_latest.version()) != int(pinned_delta_version):
                    raise RuntimeError(
                        f"Persistent R2 Delta table version mismatch: expected pinned version "
                        f"{pinned_delta_version}, observed latest version {dt_latest.version()}"
                    )
                dt_pinned = DeltaTable(
                    r2_table_uri, version=int(pinned_delta_version), storage_options=storage_opts
                )
                pinned_arrow_tbl = dt_pinned.to_pyarrow_table()
                observed_delta_version = int(dt_pinned.version())
                r2_delta_data_files_count = len(dt_pinned.file_uris())
                input_provenance_classes = sorted(
                    {str(v) for v in pinned_arrow_tbl.column("provenance_class").to_pylist() if v is not None}
                )
                if not input_provenance_classes:
                    raise RuntimeError("Persistent R2 Delta table has no provenance_class values")
            else:
                input_rows = build_slice1_kpi_input_rows()
                pa_schema = pa.schema(
                    [
                        ("release_id", pa.string()),
                        ("branch_id", pa.string()),
                        ("kpi_name", pa.string()),
                        ("measure_class", pa.string()),
                        ("effective_at_utc", pa.string()),
                        ("unit", pa.string()),
                        ("calc_mode", pa.string()),
                        ("numerator_val", pa.float64()),
                        ("denominator_val", pa.float64()),
                        ("threshold_direction", pa.string()),
                        ("green_limit", pa.float64()),
                        ("amber_limit", pa.float64()),
                        ("provenance_class", pa.string()),
                    ]
                )
                pa_tbl = pa.Table.from_pylist(input_rows, schema=pa_schema)
                write_deltalake(
                    r2_table_uri,
                    pa_tbl,
                    mode="overwrite",
                    storage_options=storage_opts,
                    commit_properties=CommitProperties(
                        app_transactions=[Transaction(app_id="ppc-wp8a-sync", version=1)]
                    ),
                )
                pinned_arrow_tbl = None
                observed_delta_version = 0
                r2_delta_data_files_count = 1
                input_provenance_classes = ["SYNTHETIC"]

            # 2. Read R2 Delta strictly read-only in DuckDB, recompute KPIs, and export Parquet scratch
            endpoint_host = std_env["R2_ENDPOINT"].removeprefix("https://").removeprefix("http://").rstrip("/")
            with tempfile.TemporaryDirectory(prefix="ppc-wp8a-") as tmpdir:
                pq_path = Path(tmpdir) / f"slice1_kpi_inputs_{run_tag}.parquet"
                con = duckdb.connect(":memory:")
                try:
                    con.execute("INSTALL delta; LOAD delta;")
                    con.execute("INSTALL httpfs; LOAD httpfs;")
                    con.execute(
                        """
                        CREATE SECRET r2_wp8a_ro (
                            TYPE S3,
                            KEY_ID $key_id,
                            SECRET $secret,
                            ENDPOINT $endpoint,
                            REGION $region,
                            URL_STYLE 'path'
                        );
                        """,
                        {
                            "key_id": std_env["R2_ACCESS_KEY_ID"],
                            "secret": std_env["R2_SECRET_ACCESS_KEY"],
                            "endpoint": endpoint_host,
                            "region": std_env.get("R2_REGION", "auto"),
                        },
                    )
                    duck_rows = _rows_from_cursor(
                        con.execute(build_kpi_recompute_sql(f"delta_scan('{r2_table_uri}')"))
                    )
                    if pinned_arrow_tbl is not None:
                        con.register("pinned_wp5_arrow", pinned_arrow_tbl)
                        pinned_duck_rows = _rows_from_cursor(
                            con.execute(build_kpi_recompute_sql("pinned_wp5_arrow"))
                        )
                        if diff_duckdb_vs_databricks_kpis(duck_rows, pinned_duck_rows)["status"] != "PARITY_PASSED":
                            raise RuntimeError("DuckDB delta_scan drifted from version-pinned delta-rs snapshot")
                        pq_mod.write_table(pinned_arrow_tbl, pq_path)
                    else:
                        con.execute(
                            f"COPY (SELECT * FROM delta_scan('{r2_table_uri}')) TO '{pq_path}' (FORMAT PARQUET)"
                        )
                finally:
                    con.close()

                pq_bytes = pq_path.read_bytes()
                pq_sha256 = hashlib.sha256(pq_bytes).hexdigest()
                exported_records = pq_mod.read_table(pq_path).to_pylist()
                exported_row_count = len(exported_records)

            # 3. Sync exported R2 Delta Parquet snapshot into run-scoped Databricks managed Delta tables
            server_hostname = dbx["host"].removeprefix("https://").removeprefix("http://")
            hdrs = {"Authorization": f"Bearer {dbx['token']}"}
            ingest_mechanism = (
                "r2_delta_pinned_version_parquet -> databricks_files_api_uc_volume -> ctas_using_delta_read_files"
                if is_persistent_wp5
                else "duckdb_r2_delta_parquet -> databricks_files_api_uc_volume -> ctas_using_delta_read_files"
            )
            schema_created_by_run = False
            volume_created = False
            volume_file_uploaded = False
            inputs_created = False
            recomputed_created = False

            with dbsql.connect(
                server_hostname=server_hostname,
                http_path=dbx["http_path"],
                access_token=dbx["token"],
            ) as conn:
                with conn.cursor() as cur:
                    run_exc: Exception | None = None
                    try:
                        cur.execute(f"SHOW SCHEMAS IN {safe_cat} LIKE '{safe_schema}'")
                        existed_before = bool(cur.fetchall())
                        if not existed_before:
                            cur.execute(f"CREATE SCHEMA IF NOT EXISTS {safe_cat}.{safe_schema}")
                            schema_created_by_run = True

                        try:
                            cur.execute(f"CREATE VOLUME IF NOT EXISTS {volume_fqn}")
                            volume_created = True
                        except Exception as vol_exc:
                            if require_primary_uc_volume or not _is_uc_volume_quota_error(vol_exc):
                                raise
                            volume_created = False

                        if volume_created:
                            up = requests.put(
                                f"{dbx['host']}/api/2.0/fs/files{vol_file}?overwrite=true",
                                headers=hdrs,
                                data=pq_bytes,
                                timeout=60,
                            )
                            up.raise_for_status()
                            volume_file_uploaded = True
                            cur.execute(
                                f"CREATE OR REPLACE TABLE {inputs_fqn} USING DELTA "
                                f"AS SELECT * FROM read_files('{vol_file}', format => 'parquet')"
                            )
                            inputs_created = True
                        else:
                            _validate_fallback_rows(exported_records)
                            ingest_mechanism = (
                                "r2_delta_pinned_version_parquet -> databricks_managed_delta_parameterized_insert "
                                "(uc_volume_quota_fallback)"
                                if is_persistent_wp5
                                else "duckdb_r2_delta_parquet -> databricks_managed_delta_parameterized_insert "
                                "(uc_volume_quota_fallback)"
                            )
                            cur.execute(
                                f"""
                                CREATE OR REPLACE TABLE {inputs_fqn} (
                                    release_id STRING,
                                    branch_id STRING,
                                    kpi_name STRING,
                                    measure_class STRING,
                                    effective_at_utc STRING,
                                    unit STRING,
                                    calc_mode STRING,
                                    numerator_val DOUBLE,
                                    denominator_val DOUBLE,
                                    threshold_direction STRING,
                                    green_limit DOUBLE,
                                    amber_limit DOUBLE,
                                    provenance_class STRING
                                ) USING DELTA
                                """
                            )
                            inputs_created = True
                            row_placeholders = "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                            insert_sql = (
                                f"INSERT INTO {inputs_fqn} VALUES "
                                + ", ".join(row_placeholders for _ in exported_records)
                            )
                            flat_params: list[Any] = []
                            for r in exported_records:
                                flat_params.extend(
                                    (
                                        r["release_id"],
                                        r["branch_id"],
                                        r["kpi_name"],
                                        r["measure_class"],
                                        r["effective_at_utc"],
                                        r["unit"],
                                        r["calc_mode"],
                                        r["numerator_val"],
                                        r["denominator_val"],
                                        r["threshold_direction"],
                                        r["green_limit"],
                                        r["amber_limit"],
                                        r["provenance_class"],
                                    )
                                )
                            cur.execute(insert_sql, flat_params)

                        cur.execute(f"SELECT COUNT(*) FROM {inputs_fqn}")
                        loaded_row_count = int(cur.fetchone()[0])
                        if loaded_row_count != exported_row_count:
                            raise RuntimeError(
                                f"Databricks loaded row count ({loaded_row_count}) differs from exported Parquet count ({exported_row_count})"
                            )

                        cur.execute(
                            f"CREATE OR REPLACE TABLE {recomputed_fqn} USING DELTA "
                            f"AS {build_kpi_recompute_sql(inputs_fqn)}"
                        )
                        recomputed_created = True
                        cur.execute(
                            f"SELECT release_id, branch_id, kpi_name, measure_class, effective_at_utc, "
                            f"unit, value, threshold_status "
                            f"FROM {recomputed_fqn} "
                            f"ORDER BY release_id, branch_id, kpi_name, measure_class, effective_at_utc"
                        )
                        dbx_rows = _rows_from_cursor(cur)

                        cur.execute(f"DESCRIBE DETAIL {recomputed_fqn}")
                        d_cols = [d[0] for d in cur.description]
                        detail = dict(zip(d_cols, cur.fetchone()))
                        table_format = str(detail.get("format", ""))
                    except Exception as exc:
                        run_exc = exc
                    finally:
                        # Drop ONLY objects created by this run; guard each DROP independently; NEVER use CASCADE
                        if volume_file_uploaded:
                            try:
                                del_resp = requests.delete(
                                    f"{dbx['host']}/api/2.0/fs/files{vol_file}", headers=hdrs, timeout=30
                                )
                                if del_resp.status_code >= 400 and del_resp.status_code != 404:
                                    dbx_cleanup_errors.append(f"vol_file: HTTP {del_resp.status_code}")
                            except Exception as clean_exc:
                                dbx_cleanup_errors.append(_sanitize_sync_error(f"vol_file: {clean_exc}"))
                        if recomputed_created:
                            try:
                                cur.execute(f"DROP TABLE IF EXISTS {recomputed_fqn}")
                            except Exception as clean_exc:
                                dbx_cleanup_errors.append(_sanitize_sync_error(f"recomputed_table: {clean_exc}"))
                        if inputs_created:
                            try:
                                cur.execute(f"DROP TABLE IF EXISTS {inputs_fqn}")
                            except Exception as clean_exc:
                                dbx_cleanup_errors.append(_sanitize_sync_error(f"inputs_table: {clean_exc}"))
                        if volume_created:
                            try:
                                cur.execute(f"DROP VOLUME IF EXISTS {volume_fqn}")
                            except Exception as clean_exc:
                                dbx_cleanup_errors.append(_sanitize_sync_error(f"volume: {clean_exc}"))
                        if schema_created_by_run:
                            try:
                                cur.execute(f"DROP SCHEMA IF EXISTS {safe_cat}.{safe_schema}")
                            except Exception as clean_exc:
                                dbx_cleanup_errors.append(_sanitize_sync_error(f"schema: {clean_exc}"))
                        dbx_cleaned = len(dbx_cleanup_errors) == 0
                    if run_exc is not None:
                        if dbx_cleanup_errors:
                            raise RuntimeError(
                                f"{type(run_exc).__name__}: {run_exc}; "
                                f"databricks_cleanup_errors={'; '.join(dbx_cleanup_errors)}"
                            )
                        raise run_exc
        except Exception as exc:
            outer_exc = exc
            raise
    finally:
        if r2_prefix is not None:
            try:
                r2_deleted = delete_r2_prefix(s3, r2_bucket, r2_prefix + "/")
            except Exception as clean_exc:
                r2_cleanup_error = _sanitize_sync_error(f"r2_cleanup: {clean_exc}")
                if outer_exc is None:
                    raise RuntimeError(r2_cleanup_error)
                raise RuntimeError(f"{type(outer_exc).__name__}: {outer_exc}; {r2_cleanup_error}") from None

    parity = diff_duckdb_vs_databricks_kpis(duck_rows, dbx_rows)
    elapsed = time.monotonic() - t0
    null_verified = any(r["value"] is None and r["threshold_status"] == "UNRESOLVED" for r in duck_rows) and any(
        r["value"] is None and r["threshold_status"] == "UNRESOLVED" for r in dbx_rows
    )
    launcher_meta = _build_launcher_metadata(
        launched_by=launched_by,
        dagster_run_id=dagster_run_id,
        dagster_observed_run_tags=dagster_observed_run_tags,
        expected_table_tag=expected_table_tag,
        dagster_execution_mode=dagster_execution_mode,
        dagster_coordinator_enforced=dagster_coordinator_enforced,
    )
    primary_uc_volume_used = volume_created and volume_file_uploaded
    r2_cleanup_ok = True if is_persistent_wp5 else (r2_deleted > 0 and r2_cleanup_error is None)
    status_ok = (
        parity["status"] == "PARITY_PASSED"
        and null_verified
        and dbx_cleaned
        and r2_cleanup_ok
        and loaded_row_count == exported_row_count
        and table_format.lower() == "delta"
    )
    wp8a_exit_met = _evaluate_wp8a_exit_criterion(
        status_ok=status_ok,
        is_persistent_wp5=is_persistent_wp5,
        pinned_delta_version=pinned_delta_version,
        launcher_meta=launcher_meta,
        primary_uc_volume_used=primary_uc_volume_used,
    )
    runtime_versions: dict[str, str] = {"duckdb_version": duckdb.__version__}
    if launched_by == "dagster":
        try:
            import dagster as _dagster_mod

            runtime_versions["dagster_version"] = str(_dagster_mod.__version__)
        except Exception:
            pass

    input_prov_label = (
        f"MIXED_{'_AND_'.join(input_provenance_classes)}"
        if len(input_provenance_classes) > 1
        else input_provenance_classes[0]
    )
    report: dict[str, Any] = {
        "work_package": "WP-8A",
        "execution_mode": "LIVE_R2_DUCKDB_VS_DATABRICKS_FREE_EDITION",
        "input_source_scope": PERSISTENT_WP5_INPUT_SOURCE_SCOPE if is_persistent_wp5 else INPUT_SOURCE_SCOPE,
        "input_provenance_class": input_prov_label,
        "input_provenance_classes": input_provenance_classes,
        "provenance_class": "DERIVED",
        "wp8a_exit_criterion_met": wp8a_exit_met,
        "wp8a_exit_note": (
            "WP-8A exit criterion met: Dagster-launched run synced the persistent version-pinned WP-5 "
            "Delta Gold/KPI table from Cloudflare R2 via primary Unity Catalog Volume Files API + read_files "
            "into Databricks Free Edition managed Delta and verified zero KPI recomputation drift against "
            "read-only DuckDB (ADR-0045, ADR-0065, ADR-0067 D3-A)."
            if wp8a_exit_met
            else (
                "WP-8A exit criterion remains open: persistent R2 Delta run requires Dagster launch with "
                "verified ppc/delta_table tags, primary UC Volume Files API + read_files ingest, zero drift, "
                "and clean Databricks teardown (ADR-0065, ADR-0067 D3-A)."
                if is_persistent_wp5
                else (
                    "PARITY_PASSED applies strictly to the deterministic Slice 1 observable synthetic fixture. "
                    "Per ADR-0065, WP-8A exit remains open until a Dagster-launched rerun executes over "
                    "version-pinned persistent WP-5 Delta tables."
                )
            )
        ),
        "executed_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "git_commit": git_sha,
        "git_tracked_dirty": git_dirty,
        "elapsed_seconds": round(elapsed, 3),
        "runtime_versions": runtime_versions,
        "launcher": launcher_meta,
        "sync_pipeline": {
            "mechanism": ingest_mechanism,
            "primary_uc_volume_used": primary_uc_volume_used,
            "fallback_row_cap": FALLBACK_MAX_ROWS,
            "r2_standard_bucket": r2_bucket,
            "r2_delta_uri": r2_table_uri,
            "r2_persistent_subpath": clean_subpath,
            "r2_pinned_delta_version": observed_delta_version,
            "r2_delta_data_files_count": r2_delta_data_files_count,
            "r2_probe_prefix": r2_prefix,
            "r2_cleanup_deleted_objects": r2_deleted,
            "staged_parquet_bytes": len(pq_bytes),
            "staged_parquet_sha256": pq_sha256,
            "exported_parquet_row_count": exported_row_count,
            "databricks_loaded_row_count": loaded_row_count,
            "databricks_catalog": safe_cat,
            "databricks_schema": safe_schema,
            "databricks_inputs_table": inputs_table_name,
            "databricks_recomputed_table": recomputed_table_name,
            "databricks_warehouse_id": dbx["warehouse_id"],
            "databricks_table_format": table_format,
            "databricks_cleanup_completed": dbx_cleaned,
            "databricks_cleanup_error_count": len(dbx_cleanup_errors),
        },
        "parity": parity,
        "null_row_verified": null_verified,
        "measure_classes_covered": sorted({r["measure_class"] for r in duck_rows}),
        "threshold_statuses_covered": sorted({r["threshold_status"] for r in duck_rows}),
        "recomputed_kpis_sha256": _canonical_sha256(dbx_rows),
        "recomputed_rows": dbx_rows,
        "status": "PARITY_PASSED" if status_ok else "PARITY_FAILED",
    }
    report["evidence_sha256"] = _canonical_sha256(report)
    return report


def run_wp8a_live_databricks_parity(
    *,
    r2_standard_env_path: str | Path,
    catalog: str = DEFAULT_DATABRICKS_CATALOG,
    schema: str = DEFAULT_DATABRICKS_SCHEMA,
    host: str | None = None,
    warehouse_id: str | None = None,
    profile: str | None = None,
    launched_by: str = "cli",
    dagster_run_id: str | None = None,
    dagster_observed_run_tags: Mapping[str, str] | None = None,
    persistent_r2_delta_subpath: str | None = None,
    pinned_delta_version: int | None = None,
    require_primary_uc_volume: bool = False,
    dagster_execution_mode: str | None = None,
    dagster_coordinator_enforced: bool = False,
) -> dict[str, Any]:
    """Run live R2 Delta -> DuckDB read-only -> Databricks Free Edition synced-copy KPI parity.

    Sanitizes all escaping runtime exceptions (with __context__ detached) so R2 endpoints,
    account IDs, secret keys, tokens, and emails never leak into Dagster event logs or CLI output.
    """
    safe_cat = _safe_ident(catalog)
    safe_schema = _safe_ident(schema)
    if launched_by not in {"cli", "dagster"}:
        raise ValueError(f"Unsupported launched_by value: {launched_by!r}")
    _validate_persistent_delta_args(persistent_r2_delta_subpath, pinned_delta_version)
    sanitized_err: str | None = None
    try:
        return _execute_wp8a_live_parity(
            r2_standard_env_path=r2_standard_env_path,
            safe_cat=safe_cat,
            safe_schema=safe_schema,
            host=host,
            warehouse_id=warehouse_id,
            profile=profile,
            launched_by=launched_by,
            dagster_run_id=dagster_run_id,
            dagster_observed_run_tags=dagster_observed_run_tags,
            persistent_r2_delta_subpath=persistent_r2_delta_subpath,
            pinned_delta_version=pinned_delta_version,
            require_primary_uc_volume=require_primary_uc_volume,
            dagster_execution_mode=dagster_execution_mode,
            dagster_coordinator_enforced=dagster_coordinator_enforced,
        )
    except Exception as exc:
        sanitized_err = _sanitize_sync_error(f"{type(exc).__name__}: {exc}")
    # Raise outside the except block so raw unsanitized exception is NOT retained on __context__
    raise RuntimeError(sanitized_err)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run WP-8A live DuckDB vs Databricks Free Edition KPI parity.")
    parser.add_argument("--r2-standard-env", type=Path, required=True)
    parser.add_argument("--catalog", default=DEFAULT_DATABRICKS_CATALOG)
    parser.add_argument("--schema", default=DEFAULT_DATABRICKS_SCHEMA)
    parser.add_argument("--host", default=None)
    parser.add_argument("--warehouse-id", default=None)
    parser.add_argument("--profile", default=None)
    parser.add_argument("--persistent-r2-delta-subpath", default=None)
    parser.add_argument("--pinned-delta-version", type=int, default=None)
    parser.add_argument("--require-primary-uc-volume", action="store_true", default=False)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)

    try:
        result = run_wp8a_live_databricks_parity(
            r2_standard_env_path=args.r2_standard_env,
            catalog=args.catalog,
            schema=args.schema,
            host=args.host,
            warehouse_id=args.warehouse_id,
            profile=args.profile,
            launched_by="cli",
            persistent_r2_delta_subpath=args.persistent_r2_delta_subpath,
            pinned_delta_version=args.pinned_delta_version,
            require_primary_uc_volume=args.require_primary_uc_volume,
        )
    except Exception as exc:
        result = {
            "work_package": "WP-8A",
            "status": "PARITY_FAILED",
            "error": _sanitize_sync_error(f"{type(exc).__name__}: {exc}"),
            "executed_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }

    rendered = json.dumps(result, indent=2, sort_keys=True)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)
    return 0 if result.get("status") == "PARITY_PASSED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
