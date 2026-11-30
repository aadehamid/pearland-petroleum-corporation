#!/usr/bin/env python3
"""Materialize the governed read-only DuckDB file for Apache Superset UC-4 scorecards (WP-7C, ADR-0077 D-13).

Reads real Scenario C observable KPI records (`evaluations/scenario_c_slice.py`) and real UC-4 LP
mode-swing runs (`fixtures/golden/wp7b_scenario_c_evidence.json`), writes `observable_kpi_facts`
and `observable_uc4_mode_runs`, and executes `infra/superset/uc4_scorecards_views.sql`.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Sequence

import duckdb
import pyarrow as pa

from evaluations.scenario_c_slice import SCENARIO_C_CUTOFFS, build_scenario_c_observable_records
from evaluations.world_export_bundle_v2 import parse_utc_iso
from generators.harvey_vintage_ingest import DEFAULT_VINTAGE_PATH, load_pinned_harvey_vintage
from intelligence.optimization.scenario_c_model import (
    SCENARIO_C_REALIZATION_PARAMS,
    compute_scenario_c_commercial_impact,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SUPERSET_VIEWS_SQL_PATH = REPO_ROOT / "infra" / "superset" / "uc4_scorecards_views.sql"
SCNC_EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "wp7b_scenario_c_evidence.json"


def build_governed_uc4_duckdb(
    db_path: str | Path,
    *,
    sql_path: Path = SUPERSET_VIEWS_SQL_PATH,
    scnc_evidence_path: Path = SCNC_EVIDENCE_PATH,
    vintage_path: Path = DEFAULT_VINTAGE_PATH,
) -> dict[str, Any]:
    """Build governed read-only DuckDB database containing observable Scenario C KPI & UC-4 scorecard views."""
    sql_text = sql_path.read_text(encoding="utf-8")
    low_sql = sql_text.lower()
    for forbidden in ("pearland-petroleum-hidden", "hidden_truth", "scoring_key", "salt_hex"):
        if forbidden in low_sql:
            raise ValueError(f"Forbidden hidden reference {forbidden!r} in Superset scorecard SQL")

    vintage = load_pinned_harvey_vintage(vintage_path)
    computed_realizations = {
        name: compute_scenario_c_commercial_impact(
            curtailment_fraction=float(p["curtailment_fraction"]),
            term03_truck_outage_days=float(p["term03_truck_outage_days"]),
            term02_marine_outage_days=float(p["term02_marine_outage_days"]),
            horizon_days=int(p["horizon_days"]),
            gross_refining_margin_usd_per_bbl=float(p["gross_refining_margin_usd_per_bbl"]),
        )
        for name, p in SCENARIO_C_REALIZATION_PARAMS.items()
    }
    obs_records = build_scenario_c_observable_records(vintage, computed_realizations)

    # Expand cutoff-eligible KPI facts directly from the authoritative Scenario C builder
    kpi_rows: list[dict[str, Any]] = []
    for slug, as_of_utc in SCENARIO_C_CUTOFFS:
        cutoff_dt = parse_utc_iso(as_of_utc)
        for row in obs_records["kpi_facts"]:
            if parse_utc_iso(str(row["delivered_at_utc"])) <= cutoff_dt:
                kpi_rows.append({"cutoff_slug": slug, **dict(row)})

    ev = json.loads(scnc_evidence_path.read_text(encoding="utf-8"))
    mode_rows = [
        {
            "mode": str(m["mode"]),
            "case_id": str(m["case_id"]),
            "feasibility_status": str(m["feasibility_status"]),
            "cdu_feed_bpd": float(m["cdu_feed_bpd"]),
            "ulsd_production_bpd": float(m["ulsd_production_bpd"]),
            "bob_production_bpd": float(m["bob_production_bpd"]),
            "margin_usd_per_day": float(m["margin_usd_per_day"]),
            "badge": str(m["badge"]),
            "provenance_class": str(m["provenance_class"]),
        }
        for m in ev["uc4_mode_swing"]["modes"].values()
    ]

    db_str = str(db_path)
    if db_str != ":memory:":
        out_p = Path(db_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        if out_p.exists():
            out_p.unlink()

    con = duckdb.connect(db_str)
    try:
        con.register("_tmp_kpi_facts", pa.Table.from_pylist(kpi_rows))
        con.register("_tmp_uc4_modes", pa.Table.from_pylist(mode_rows))
        con.execute("CREATE OR REPLACE TABLE observable_kpi_facts AS SELECT * FROM _tmp_kpi_facts;")
        con.execute("CREATE OR REPLACE TABLE observable_uc4_mode_runs AS SELECT * FROM _tmp_uc4_modes;")
        con.execute(sql_text)

        scorecard_rows = con.execute(
            "SELECT mode, margin_usd_per_day, margin_uplift_vs_balanced_usd_per_day "
            "FROM v_uc4_mode_swing_scorecard ORDER BY margin_usd_per_day DESC"
        ).fetchall()
        epm_rows = con.execute(
            "SELECT cutoff_slug, kpi_row_count, max_unplanned_capacity_loss_bpd, min_ulsd_otif_pct "
            "FROM v_epm_kpi_summary ORDER BY cutoff_slug"
        ).fetchall()
    finally:
        con.close()

    return {
        "db_path": db_str,
        "kpi_rows_written": len(kpi_rows),
        "mode_rows_written": len(mode_rows),
        "views_created": ["v_scn_c_cutoff_kpis", "v_uc4_mode_swing_scorecard", "v_epm_kpi_summary"],
        "scorecard_rows": [
            {"mode": r[0], "margin_usd_per_day": float(r[1]), "uplift_vs_balanced": float(r[2]) if r[2] is not None else None}
            for r in scorecard_rows
        ],
        "epm_summary_rows": [
            {
                "cutoff_slug": r[0],
                "kpi_row_count": int(r[1]),
                "max_unplanned_capacity_loss_bpd": float(r[2]) if r[2] is not None else None,
                "min_ulsd_otif_pct": float(r[3]),
            }
            for r in epm_rows
        ],
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build governed DuckDB database for Superset UC-4 scorecards.")
    parser.add_argument("--out", type=Path, required=True, help="Output DuckDB database path.")
    args = parser.parse_args(argv)
    summary = build_governed_uc4_duckdb(args.out)
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
