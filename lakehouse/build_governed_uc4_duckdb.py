#!/usr/bin/env python3
"""Materialize the governed read-only DuckDB file for Apache Superset UC-4 scorecards (WP-7C, ADR-0077 D-13).

Reads strictly observable published fixtures (`fixtures/golden/harvey_2017_noaa_eia_vintage.json` and
`fixtures/golden/wp7b_scenario_c_evidence.json`), writes `observable_kpi_facts` and
`observable_uc4_mode_runs`, and executes `infra/superset/uc4_scorecards_views.sql`.
Strictly adheres to the ADR-0053 runtime boundary (no imports from `generators/` or hidden buckets).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Sequence

import duckdb
import pyarrow as pa

REPO_ROOT = Path(__file__).resolve().parents[1]
SUPERSET_VIEWS_SQL_PATH = REPO_ROOT / "infra" / "superset" / "uc4_scorecards_views.sql"
SCNC_EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "wp7b_scenario_c_evidence.json"

SCENARIO_C_CUTOFFS: tuple[tuple[str, str], ...] = (
    ("pre_advisory", "2017-08-24T12:00:00Z"),
    ("landfall_48h", "2017-08-26T12:00:00Z"),
    ("post_landfall", "2017-08-31T12:00:00Z"),
)


def _parse_utc(ts: str) -> datetime:
    norm = ts.strip()
    if norm.endswith("Z"):
        norm = norm[:-1] + "+00:00"
    return datetime.fromisoformat(norm).astimezone(timezone.utc)


def build_governed_uc4_duckdb(
    db_path: str | Path,
    *,
    sql_path: Path = SUPERSET_VIEWS_SQL_PATH,
    scnc_evidence_path: Path = SCNC_EVIDENCE_PATH,
) -> dict[str, Any]:
    """Build governed read-only DuckDB database containing observable Scenario C KPI & UC-4 scorecard views."""
    sql_text = sql_path.read_text(encoding="utf-8")
    ev = json.loads(scnc_evidence_path.read_text(encoding="utf-8"))
    realizations = ev["computed_commercial_realizations"]
    med = realizations["HARVEY_MEDIAN_FLOOD"]
    sev = realizations["SEVERE_FLOOD_MIN_TURNDOWN"]

    published_kpi_releases = [
        {
            "kpi_name": "Unplanned Capacity Loss",
            "release_id": "SCNC-REL-PRE-ADVISORY-20170824T1200Z",
            "branch_id": "scn-c-harvey-baseline",
            "value": 0.0,
            "unit": "bbl/day",
            "ulsd_otif_pct": 100.0,
            "all_product_otif_pct": 100.0,
            "provenance_class": "DERIVED",
            "effective_at_utc": "2017-08-24T11:00:00Z",
            "recorded_at_utc": "2017-08-24T11:15:00Z",
            "published_at_utc": "2017-08-24T11:30:00Z",
            "delivered_at_utc": "2017-08-24T11:45:00Z",
        },
        {
            "kpi_name": "Unplanned Capacity Loss",
            "release_id": "SCNC-REL-LANDFALL-48H-20170826T1200Z",
            "branch_id": "scn-c-harvey-baseline",
            "value": float(med["rate_change_bbl_per_day"]),
            "unit": "bbl/day",
            "ulsd_otif_pct": float(med["ulsd_otif_pct"]),
            "all_product_otif_pct": float(med["all_product_otif_pct"]),
            "provenance_class": "DERIVED",
            "effective_at_utc": "2017-08-26T09:00:00Z",
            "recorded_at_utc": "2017-08-26T10:00:00Z",
            "published_at_utc": "2017-08-26T11:00:00Z",
            "delivered_at_utc": "2017-08-26T11:30:00Z",
        },
        {
            "kpi_name": "Unplanned Capacity Loss",
            "release_id": "SCNC-REL-POST-LANDFALL-20170831T1200Z",
            "branch_id": "scn-c-harvey-baseline",
            "value": float(sev["rate_change_bbl_per_day"]),
            "unit": "bbl/day",
            "ulsd_otif_pct": float(sev["ulsd_otif_pct"]),
            "all_product_otif_pct": float(sev["all_product_otif_pct"]),
            "provenance_class": "DERIVED",
            "effective_at_utc": "2017-08-31T06:00:00Z",
            "recorded_at_utc": "2017-08-31T08:00:00Z",
            "published_at_utc": "2017-08-31T10:00:00Z",
            "delivered_at_utc": "2017-08-31T11:00:00Z",
        },
    ]

    kpi_rows: list[dict[str, Any]] = []
    for slug, as_of_utc in SCENARIO_C_CUTOFFS:
        cutoff_dt = _parse_utc(as_of_utc)
        for row in published_kpi_releases:
            if _parse_utc(str(row["delivered_at_utc"])) <= cutoff_dt:
                kpi_rows.append({"cutoff_slug": slug, **dict(row)})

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
