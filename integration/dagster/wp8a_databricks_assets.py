#!/usr/bin/env python3
"""Dagster asset and tagged job definition for WP-8A Databricks Free Edition KPI parity (ADR-0055, ADR-0064, ADR-0065, ADR-0067).

Mirrors `lakehouse/delta/wp0_probes.py:build_dagster_definitions`: exposes a single Dagster
`Definitions` bundle whose tagged job (`wp8a_databricks_kpi_parity_job`) attaches the
single-writer run-level concurrency tag (`ppc/delta_table`) matching `infra/dagster/dagster.yaml`.
The Dagster asset inspects `context.run.run_id` and `context.run.tags` at runtime so evidence
records observed run provenance and execution mode rather than hard-coded launcher claims.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

from lakehouse.delta.databricks_sync import (
    DEFAULT_DATABRICKS_CATALOG,
    DEFAULT_DATABRICKS_SCHEMA,
    PERSISTENT_WP5_DELTA_SUBPATH,
    PERSISTENT_WP5_TABLE_TAG,
    WP8A_JOB_NAME,
    run_wp8a_live_databricks_parity,
)
from lakehouse.delta.wp0_probes import DELTA_CONCURRENCY_POOL_KEY, delta_table_run_tags

WP8A_RUN_TAGS = delta_table_run_tags(PERSISTENT_WP5_TABLE_TAG)
WP8A_ASSET_TAGS = {
    **WP8A_RUN_TAGS,
    "ppc/work_package": "WP-8A",
    "ppc/concurrency_pool": DELTA_CONCURRENCY_POOL_KEY,
}


def materialize_wp8a_databricks_parity(
    *,
    r2_standard_env_path: str | Path | None = None,
    catalog: str = DEFAULT_DATABRICKS_CATALOG,
    schema: str = DEFAULT_DATABRICKS_SCHEMA,
    warehouse_id: str | None = None,
    launched_by: str = "cli",
    dagster_run_id: str | None = None,
    dagster_observed_run_tags: Mapping[str, str] | None = None,
    persistent_r2_delta_subpath: str | None = None,
    pinned_delta_version: int | None = None,
    require_primary_uc_volume: bool = False,
    dagster_execution_mode: str | None = None,
) -> dict[str, Any]:
    """Execute the WP-8A R2-to-Databricks synced-copy KPI parity runner.

    Defaults to `launched_by="cli"` so direct Python calls never falsely claim Dagster launch or
    Dagster tag verification; `build_wp8a_dagster_definitions()` supplies the observed
    `context.run.run_id` and `context.run.tags` when launched by Dagster.
    """
    env_path = r2_standard_env_path or os.environ.get("PPC_R2_STANDARD_ENV")
    if not env_path:
        raise ValueError("Provide r2_standard_env_path or set PPC_R2_STANDARD_ENV")
    resolved_subpath = persistent_r2_delta_subpath or os.environ.get("PPC_WP8A_PERSISTENT_DELTA_SUBPATH") or None
    env_ver = os.environ.get("PPC_WP8A_PINNED_DELTA_VERSION", "").strip()
    resolved_ver = pinned_delta_version if pinned_delta_version is not None else (int(env_ver) if env_ver else None)
    resolved_req_vol = require_primary_uc_volume or (
        os.environ.get("PPC_WP8A_REQUIRE_PRIMARY_UC_VOLUME", "").strip().lower() in {"1", "true", "yes"}
    )
    resolved_exec_mode = dagster_execution_mode or os.environ.get("PPC_WP8A_DAGSTER_EXECUTION_MODE") or None
    return run_wp8a_live_databricks_parity(
        r2_standard_env_path=env_path,
        catalog=catalog,
        schema=schema,
        warehouse_id=warehouse_id or os.environ.get("DATABRICKS_WAREHOUSE_ID"),
        launched_by=launched_by,
        dagster_run_id=dagster_run_id,
        dagster_observed_run_tags=dagster_observed_run_tags,
        persistent_r2_delta_subpath=resolved_subpath,
        pinned_delta_version=resolved_ver,
        require_primary_uc_volume=resolved_req_vol,
        dagster_execution_mode=resolved_exec_mode,
    )


def build_wp8a_dagster_definitions():
    """Expose WP-8A Dagster asset and tagged job carrying the single-writer run concurrency tag."""
    from dagster import Definitions, asset, define_asset_job

    @asset(
        name="wp8a_databricks_kpi_parity_sync",
        op_tags=WP8A_ASSET_TAGS,
        description=(
            "Syncs version-pinned persistent Slice 1 WP-5 R2 Delta KPI inputs into run-scoped "
            "Databricks Free Edition workspace-managed Delta tables via UC Volume Files API + read_files "
            "and verifies DuckDB parity (ADR-0055, ADR-0065, ADR-0067)."
        ),
    )
    def wp8a_databricks_kpi_parity_sync(context) -> dict[str, Any]:
        run_obj = getattr(context, "run", None)
        raw_tags = getattr(run_obj, "tags", None) or {}
        run_id = getattr(run_obj, "run_id", None)
        exec_mode = os.environ.get("PPC_WP8A_DAGSTER_EXECUTION_MODE", "in_process_job_execute").strip()
        return materialize_wp8a_databricks_parity(
            launched_by="dagster",
            dagster_run_id=str(run_id) if run_id else None,
            dagster_observed_run_tags={str(k): str(v) for k, v in dict(raw_tags).items()},
            dagster_execution_mode=exec_mode,
        )

    wp8a_parity_job = define_asset_job(
        name=WP8A_JOB_NAME,
        selection=[wp8a_databricks_kpi_parity_sync],
        tags=WP8A_RUN_TAGS,
    )

    return Definitions(assets=[wp8a_databricks_kpi_parity_sync], jobs=[wp8a_parity_job])
