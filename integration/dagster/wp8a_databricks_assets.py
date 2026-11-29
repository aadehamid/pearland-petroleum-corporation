#!/usr/bin/env python3
"""Dagster asset, tagged job, and reproducible CLI runner for WP-8A Databricks Free Edition KPI parity.

Governing ADRs: `ADR-0045`, `ADR-0055`, `ADR-0064`, `ADR-0065`, `ADR-0067` (`D3-A`).

Exposes a single Dagster `Definitions` bundle whose tagged job (`wp8a_databricks_kpi_parity_job`)
attaches the single-writer run-level concurrency tag (`ppc/delta_table`) matching
`infra/dagster/dagster.yaml`. The asset inspects `context.instance`, `context.run.run_id`, and
`context.run.tags` directly at runtime so evidence records observed execution mode and coordinator
enforcement rather than environment variables or hard-coded launcher claims.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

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


def _observe_dagster_execution(context: Any) -> tuple[str, bool]:
    """Derive execution mode and coordinator enforcement strictly from the live Dagster instance.

    Returns `(execution_mode, coordinator_enforced)`. Never reads an environment variable to
    declare coordinator enforcement: `coordinator_enforced` is `True` ONLY when running on a
    non-ephemeral Dagster instance using `QueuedRunCoordinator` with an observed `RUN_ENQUEUED`
    event record for the current `run_id`.
    """
    instance = getattr(context, "instance", None)
    run_obj = getattr(context, "run", None)
    run_id = getattr(run_obj, "run_id", None)
    if instance is None or getattr(instance, "is_ephemeral", True):
        return "in_process_ephemeral_instance", False

    coordinator = getattr(instance, "run_coordinator", None)
    coord_name = type(coordinator).__name__ if coordinator is not None else ""
    if coord_name == "QueuedRunCoordinator" and run_id:
        try:
            from dagster import DagsterEventType

            enqueued = instance.get_records_for_run(
                str(run_id), of_type=DagsterEventType.RUN_ENQUEUED
            )
            records = getattr(enqueued, "records", enqueued)
            if records:
                return "queued_run_coordinator_enqueued", True
        except Exception:
            return "persistent_instance_direct_execute", False
    return "persistent_instance_direct_execute", False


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
    dagster_coordinator_enforced: bool = False,
) -> dict[str, Any]:
    """Execute the WP-8A R2-to-Databricks synced-copy KPI parity runner.

    Defaults to `launched_by="cli"` and `dagster_coordinator_enforced=False` so direct Python
    calls never falsely claim Dagster launch or coordinator enforcement;
    `build_wp8a_dagster_definitions()` supplies the observed `context.run.run_id`,
    `context.run.tags`, and instance-derived execution mode when launched by Dagster.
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
        dagster_execution_mode=dagster_execution_mode,
        dagster_coordinator_enforced=dagster_coordinator_enforced,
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
        exec_mode, coord_enforced = _observe_dagster_execution(context)
        return materialize_wp8a_databricks_parity(
            launched_by="dagster",
            dagster_run_id=str(run_id) if run_id else None,
            dagster_observed_run_tags={str(k): str(v) for k, v in dict(raw_tags).items()},
            dagster_execution_mode=exec_mode,
            dagster_coordinator_enforced=coord_enforced,
        )

    wp8a_parity_job = define_asset_job(
        name=WP8A_JOB_NAME,
        selection=[wp8a_databricks_kpi_parity_sync],
        tags=WP8A_RUN_TAGS,
    )

    return Definitions(assets=[wp8a_databricks_kpi_parity_sync], jobs=[wp8a_parity_job])


def main(argv: Sequence[str] | None = None) -> int:
    """Reproducible CLI entrypoint that executes `wp8a_databricks_kpi_parity_job` via Dagster."""
    parser = argparse.ArgumentParser(
        description="Execute the Dagster WP-8A Databricks Free Edition KPI parity job."
    )
    parser.add_argument("--r2-standard-env", type=Path, required=True)
    parser.add_argument("--persistent-r2-delta-subpath", default=PERSISTENT_WP5_DELTA_SUBPATH)
    parser.add_argument("--pinned-delta-version", type=int, required=True)
    parser.add_argument("--require-primary-uc-volume", action="store_true", default=False)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)

    prev = {
        k: os.environ.get(k)
        for k in (
            "PPC_R2_STANDARD_ENV",
            "PPC_WP8A_PERSISTENT_DELTA_SUBPATH",
            "PPC_WP8A_PINNED_DELTA_VERSION",
            "PPC_WP8A_REQUIRE_PRIMARY_UC_VOLUME",
        )
    }
    try:
        os.environ["PPC_R2_STANDARD_ENV"] = str(args.r2_standard_env)
        os.environ["PPC_WP8A_PERSISTENT_DELTA_SUBPATH"] = str(args.persistent_r2_delta_subpath)
        os.environ["PPC_WP8A_PINNED_DELTA_VERSION"] = str(args.pinned_delta_version)
        os.environ["PPC_WP8A_REQUIRE_PRIMARY_UC_VOLUME"] = "1" if args.require_primary_uc_volume else "0"

        defs = build_wp8a_dagster_definitions()
        res = defs.resolve_job_def(WP8A_JOB_NAME).execute_in_process()
        if not res.success:
            return 1
        out = res.output_for_node("wp8a_databricks_kpi_parity_sync")
    finally:
        for k, val in prev.items():
            if val is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = val

    rendered = json.dumps(out, indent=2, sort_keys=True) + "\n"
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
    return 0 if out.get("status") == "PARITY_PASSED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
