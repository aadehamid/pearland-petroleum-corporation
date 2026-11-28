#!/usr/bin/env python3
"""Dagster asset definition for WP-8A Databricks Free Edition synced-copy KPI parity (ADR-0055, ADR-0064).

Declares the single-writer concurrency pool tag (`ppc/delta_table`) matching `lakehouse/delta/wp0_probes.py`
and delegates execution to `lakehouse.delta.databricks_sync.run_wp8a_live_databricks_parity`.
Works both inside Dagster (when `dagster` is installed) and as a plain callable in offline CI.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from lakehouse.delta.databricks_sync import (
    DEFAULT_DATABRICKS_CATALOG,
    DEFAULT_DATABRICKS_SCHEMA,
    run_wp8a_live_databricks_parity,
)
from lakehouse.delta.wp0_probes import DELTA_CONCURRENCY_POOL_KEY, delta_table_run_tags

WP8A_ASSET_TAGS = {
    **delta_table_run_tags("slice1_kpi_inputs"),
    "ppc/work_package": "WP-8A",
    "ppc/concurrency_pool": DELTA_CONCURRENCY_POOL_KEY,
}


def materialize_wp8a_databricks_parity(
    *,
    r2_standard_env_path: str | Path | None = None,
    catalog: str = DEFAULT_DATABRICKS_CATALOG,
    schema: str = DEFAULT_DATABRICKS_SCHEMA,
) -> dict[str, Any]:
    """Execute the WP-8A R2-to-Databricks synced-copy KPI parity asset."""
    env_path = r2_standard_env_path or os.environ.get("PPC_R2_STANDARD_ENV")
    if not env_path:
        raise ValueError("Provide r2_standard_env_path or set PPC_R2_STANDARD_ENV")
    return run_wp8a_live_databricks_parity(
        r2_standard_env_path=env_path,
        catalog=catalog,
        schema=schema,
    )


try:
    from dagster import asset as _dagster_asset

    @_dagster_asset(
        name="wp8a_databricks_kpi_parity_sync",
        op_tags=WP8A_ASSET_TAGS,
        description="Syncs pinned Slice 1 R2 Delta KPI inputs into isolated Databricks Free Edition schema and verifies DuckDB parity.",
    )
    def wp8a_databricks_kpi_parity_sync() -> dict[str, Any]:
        return materialize_wp8a_databricks_parity()
except ImportError:
    wp8a_databricks_kpi_parity_sync = materialize_wp8a_databricks_parity
