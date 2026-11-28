#!/usr/bin/env python3
"""Dagster asset and tagged job definition for WP-8A Databricks Free Edition KPI parity (ADR-0055, ADR-0064, ADR-0065).

Mirrors `lakehouse/delta/wp0_probes.py:build_dagster_definitions`: attaches the single-writer
run-level concurrency tag (`ppc/delta_table`) via `define_asset_job(tags=...)` so
`infra/dagster/dagster.yaml` (`QueuedRunCoordinator` `tag_concurrency_limits`) enforces pool=1
per Delta table whenever Dagster launches the job. Delegates execution to
`lakehouse.delta.databricks_sync.run_wp8a_live_databricks_parity`, which sanitizes all escaping
errors before they reach Dagster event logs.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from lakehouse.delta.databricks_sync import (
    DEFAULT_DATABRICKS_CATALOG,
    DEFAULT_DATABRICKS_SCHEMA,
    WP8A_JOB_NAME,
    run_wp8a_live_databricks_parity,
)
from lakehouse.delta.wp0_probes import DELTA_CONCURRENCY_POOL_KEY, delta_table_run_tags

WP8A_RUN_TAGS = delta_table_run_tags("slice1_kpi_inputs")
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
    launched_by: str = "dagster",
) -> dict[str, Any]:
    """Execute the WP-8A R2-to-Databricks synced-copy KPI parity asset."""
    env_path = r2_standard_env_path or os.environ.get("PPC_R2_STANDARD_ENV")
    if not env_path:
        raise ValueError("Provide r2_standard_env_path or set PPC_R2_STANDARD_ENV")
    return run_wp8a_live_databricks_parity(
        r2_standard_env_path=env_path,
        catalog=catalog,
        schema=schema,
        launched_by=launched_by,
    )


def build_wp8a_dagster_definitions():
    """Expose WP-8A Dagster asset and tagged job enforcing concurrency pool=1 via run tags."""
    from dagster import Definitions, asset, define_asset_job

    @asset(
        name="wp8a_databricks_kpi_parity_sync",
        op_tags=WP8A_ASSET_TAGS,
        description=(
            "Syncs pinned Slice 1 R2 Delta KPI inputs into run-scoped Databricks Free Edition "
            "workspace-managed Delta tables and verifies DuckDB parity (ADR-0055, ADR-0065)."
        ),
    )
    def wp8a_databricks_kpi_parity_sync_asset() -> dict[str, Any]:
        return materialize_wp8a_databricks_parity(launched_by="dagster")

    wp8a_parity_job = define_asset_job(
        name=WP8A_JOB_NAME,
        selection=[wp8a_databricks_kpi_parity_sync_asset],
        tags=WP8A_RUN_TAGS,
    )

    return Definitions(assets=[wp8a_databricks_kpi_parity_sync_asset], jobs=[wp8a_parity_job])


try:
    from dagster import asset as _dagster_asset

    @_dagster_asset(
        name="wp8a_databricks_kpi_parity_sync",
        op_tags=WP8A_ASSET_TAGS,
        description=(
            "Syncs pinned Slice 1 R2 Delta KPI inputs into run-scoped Databricks Free Edition "
            "workspace-managed Delta tables and verifies DuckDB parity (ADR-0055, ADR-0065)."
        ),
    )
    def wp8a_databricks_kpi_parity_sync() -> dict[str, Any]:
        return materialize_wp8a_databricks_parity(launched_by="dagster")
except ImportError:
    wp8a_databricks_kpi_parity_sync = materialize_wp8a_databricks_parity
