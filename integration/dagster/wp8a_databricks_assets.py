#!/usr/bin/env python3
"""Dagster asset and tagged job definition for WP-8A Databricks Free Edition KPI parity (ADR-0055, ADR-0064, ADR-0065).

Mirrors `lakehouse/delta/wp0_probes.py:build_dagster_definitions`: exposes a single Dagster
`Definitions` bundle whose tagged job (`wp8a_databricks_kpi_parity_job`) attaches the
single-writer run-level concurrency tag (`ppc/delta_table`) matching `infra/dagster/dagster.yaml`.
The Dagster asset inspects `context.run.run_id` and `context.run.tags` at runtime so evidence
records observed run provenance rather than hard-coded launcher claims.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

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
    warehouse_id: str | None = None,
    launched_by: str = "cli",
    dagster_run_id: str | None = None,
    dagster_observed_run_tags: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Execute the WP-8A R2-to-Databricks synced-copy KPI parity runner.

    Defaults to `launched_by="cli"` so direct Python calls never falsely claim Dagster launch or
    Dagster tag-concurrency enforcement; `build_wp8a_dagster_definitions()` supplies the observed
    `context.run.run_id` and `context.run.tags` when launched by Dagster.
    """
    env_path = r2_standard_env_path or os.environ.get("PPC_R2_STANDARD_ENV")
    if not env_path:
        raise ValueError("Provide r2_standard_env_path or set PPC_R2_STANDARD_ENV")
    return run_wp8a_live_databricks_parity(
        r2_standard_env_path=env_path,
        catalog=catalog,
        schema=schema,
        warehouse_id=warehouse_id or os.environ.get("DATABRICKS_WAREHOUSE_ID"),
        launched_by=launched_by,
        dagster_run_id=dagster_run_id,
        dagster_observed_run_tags=dagster_observed_run_tags,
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
    def wp8a_databricks_kpi_parity_sync(context: Any) -> dict[str, Any]:
        run_obj = getattr(context, "run", None)
        raw_tags = getattr(run_obj, "tags", None) or {}
        run_id = getattr(run_obj, "run_id", None)
        return materialize_wp8a_databricks_parity(
            launched_by="dagster",
            dagster_run_id=str(run_id) if run_id else None,
            dagster_observed_run_tags={str(k): str(v) for k, v in dict(raw_tags).items()},
        )

    wp8a_parity_job = define_asset_job(
        name=WP8A_JOB_NAME,
        selection=[wp8a_databricks_kpi_parity_sync],
        tags=WP8A_RUN_TAGS,
    )

    return Definitions(assets=[wp8a_databricks_kpi_parity_sync], jobs=[wp8a_parity_job])
