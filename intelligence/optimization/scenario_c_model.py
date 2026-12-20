#!/usr/bin/env python3
"""Authoritative Scenario C commercial impact, UC-4 mode-swing LP, and adverse-control product module (WP-7B).

Shared single source of truth imported by both `api/workspace_service.py` and
`evaluations/scenario_c_slice.py`. Computes all commercial OTIF, customer penalties, Margin-at-Risk,
terminal buffer draws, and UC-4 LP mode swings strictly from `fixtures/golden/refinery_a_design_basis.yaml`
and scenario assumptions (never reading `scn_c_harvey_oracle.json` as an input).
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

import yaml

from intelligence.optimization.planning_lp import PlanningLPInputs
from intelligence.optimization.resource_constraints import (
    load_refinery_a_utility_basis,
    solve_constrained_planning_lp,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DESIGN_BASIS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_design_basis.yaml"

SCENARIO_C_MODES: tuple[str, ...] = ("balanced", "max_distillate", "max_gasoline")

UC4_MODE_YIELD_DELTAS: dict[str, dict[str, float]] = {
    "balanced": {
        "delta_hcu_ulsd_yield_vol": 0.0,
        "delta_hcu_naphtha_yield_vol": 0.0,
        "delta_fcc_lco_yield_vol": 0.0,
        "delta_fcc_naphtha_yield_vol": 0.0,
    },
    "max_distillate": {
        "delta_hcu_ulsd_yield_vol": 0.05,
        "delta_hcu_naphtha_yield_vol": -0.05,
        "delta_fcc_lco_yield_vol": 0.03,
        "delta_fcc_naphtha_yield_vol": -0.03,
    },
    "max_gasoline": {
        "delta_hcu_ulsd_yield_vol": -0.04,
        "delta_hcu_naphtha_yield_vol": 0.04,
        "delta_fcc_lco_yield_vol": -0.04,
        "delta_fcc_naphtha_yield_vol": 0.04,
    },
}

# Scenario C operational realization parameters (inputs, not oracle outputs).
SCENARIO_C_REALIZATION_PARAMS: dict[str, dict[str, Any]] = {
    "MILD_OUTER_BAND": {
        "action_type": "larger_feed_rate_change",
        "curtailment_fraction": 0.15,
        "term03_truck_outage_days": 0.0,
        "term02_marine_outage_days": 0.0,
        "horizon_days": 5,
        "gross_refining_margin_usd_per_bbl": 3.6,
    },
    "HARVEY_MEDIAN_FLOOD": {
        "action_type": "larger_feed_rate_change",
        "curtailment_fraction": 0.37,
        "term03_truck_outage_days": 2.0,
        "term02_marine_outage_days": 0.0,
        "horizon_days": 5,
        "gross_refining_margin_usd_per_bbl": 3.6,
    },
    "SEVERE_FLOOD_MIN_TURNDOWN": {
        "action_type": "larger_feed_rate_change",
        "curtailment_fraction": 75000.0 / 180000.0,
        "term03_truck_outage_days": 3.0,
        "term02_marine_outage_days": 2.0,
        "horizon_days": 5,
        "gross_refining_margin_usd_per_bbl": 3.6,
    },
}

HARVEY_HURRICANE_PRICES_USD_PER_BBL: dict[str, float] = {
    "price_ulsd": 112.0,
    "price_bob": 98.0,
    "price_jet": 96.0,
}


def _parse_utc(ts: str) -> datetime:
    norm = ts.strip()
    if norm.endswith("Z"):
        norm = norm[:-1] + "+00:00"
    dt = datetime.fromisoformat(norm)
    if dt.tzinfo is None:
        raise ValueError(f"Timestamp must carry explicit timezone: {ts!r}")
    return dt.astimezone(timezone.utc)


def compute_scenario_c_commercial_impact(
    *,
    curtailment_fraction: float,
    term03_truck_outage_days: float,
    term02_marine_outage_days: float,
    horizon_days: int = 5,
    gross_refining_margin_usd_per_bbl: float = 3.6,
    design_basis: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute Refinery A crude charge, ULSD/all-product OTIF, penalties, buffer draw, and Margin-at-Risk from design basis."""
    db = design_basis if design_basis is not None else yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))
    nominal_crude = float(db["crude_slate"]["nominal_charge_bbl_per_day"])
    min_crude = float(db["crude_slate"]["min_charge_bbl_per_day"])

    effective_crude = nominal_crude * (1.0 - float(curtailment_fraction))
    if round(effective_crude, 4) < min_crude:
        raise ValueError(
            f"Computed effective crude charge ({effective_crude:.2f} bbl/day) breaches design-basis min ({min_crude:.2f})"
        )
    rate_change_bpd = nominal_crude * float(curtailment_fraction)
    rate_change_pct = float(curtailment_fraction) * 100.0
    margin_effect_usd = rate_change_bpd * float(gross_refining_margin_usd_per_bbl) * int(horizon_days)

    total_ulsd = 0.0
    total_all = 0.0
    t3_truck_ulsd_vol = 0.0
    t3_truck_ulsd_pen = 0.0
    t3_truck_all_vol = 0.0
    t3_truck_all_pen = 0.0
    t2_marine_ulsd_vol = 0.0
    t2_marine_ulsd_pen = 0.0
    t2_marine_all_vol = 0.0
    t2_marine_all_pen = 0.0

    for cust in db["customers"]:
        q = float(cust["contract_bbl_per_day"])
        p = float(cust["penalty_usd_per_bbl"])
        term = str(cust["primary_terminal"])
        mode = str(cust["delivery_mode"])
        is_ulsd = str(cust["product"]) == "ULSD"

        total_all += q
        if is_ulsd:
            total_ulsd += q
        if term == "TERM-03" and mode == "truck":
            t3_truck_all_vol += q
            t3_truck_all_pen += q * p
            if is_ulsd:
                t3_truck_ulsd_vol += q
                t3_truck_ulsd_pen += q * p
        if term == "TERM-02" and mode == "marine":
            t2_marine_all_vol += q
            t2_marine_all_pen += q * p
            if is_ulsd:
                t2_marine_ulsd_vol += q
                t2_marine_ulsd_pen += q * p

    tk_buf = sum(
        float(tk["initial_bbl"]) - float(tk["working_min_bbl"])
        for tk in db["tanks"]
        if tk["id"] in ("TK-301", "TK-302")
    )

    ulsd_prod_bpd = total_ulsd * (1.0 - float(curtailment_fraction))
    daily_ulsd_def = total_ulsd * float(curtailment_fraction)
    five_day_buf_draw = daily_ulsd_def * int(horizon_days)

    horizon_ulsd = total_ulsd * int(horizon_days)
    horizon_all = total_all * int(horizon_days)

    unserved_ulsd = float(term03_truck_outage_days) * t3_truck_ulsd_vol + float(term02_marine_outage_days) * t2_marine_ulsd_vol
    ulsd_otif_pct = ((horizon_ulsd - unserved_ulsd) / horizon_ulsd) * 100.0
    ulsd_pen_usd = float(term03_truck_outage_days) * t3_truck_ulsd_pen + float(term02_marine_outage_days) * t2_marine_ulsd_pen

    unserved_all = float(term03_truck_outage_days) * t3_truck_all_vol + float(term02_marine_outage_days) * t2_marine_all_vol
    all_otif_pct = ((horizon_all - unserved_all) / horizon_all) * 100.0
    all_pen_usd = float(term03_truck_outage_days) * t3_truck_all_pen + float(term02_marine_outage_days) * t2_marine_all_pen

    return {
        "provenance_class": "DERIVED",
        "curtailment_fraction": round(float(curtailment_fraction), 10),
        "nominal_crude_charge_bbl_per_day": nominal_crude,
        "min_continuous_crude_charge_bbl_per_day": min_crude,
        "effective_crude_charge_bbl_per_day": round(effective_crude, 4),
        "rate_change_bbl_per_day": round(rate_change_bpd, 4),
        "rate_change_pct": round(rate_change_pct, 4),
        "volume_bbl_60f_1day_basis": round(rate_change_bpd, 4),
        "margin_effect_usd": round(margin_effect_usd, 2),
        "ulsd_unmitigated_proportional_production_bbl_per_day": round(ulsd_prod_bpd, 4),
        "daily_ulsd_deficit_bbl_per_day": round(daily_ulsd_def, 4),
        "five_day_refinery_ulsd_buffer_draw_bbl": round(five_day_buf_draw, 4),
        "ulsd_refinery_usable_buffer_bbl": tk_buf,
        "buffer_covers_five_day_draw": five_day_buf_draw <= tk_buf,
        "unserved_ulsd_contract_bbl": round(unserved_ulsd, 4),
        "ulsd_otif_pct": round(ulsd_otif_pct, 4),
        "ulsd_customer_penalty_usd": round(ulsd_pen_usd, 2),
        "unserved_all_product_contract_bbl": round(unserved_all, 4),
        "all_product_otif_pct": round(all_otif_pct, 4),
        "all_product_customer_penalty_usd": round(all_pen_usd, 2),
        "total_margin_at_risk_usd": round(margin_effect_usd + all_pen_usd, 2),
    }


def evaluate_uc4_mode_swing(
    *,
    effective_crude_cap_bpd: float = 113400.0,
    min_crude_bpd: float = 105000.0,
) -> dict[str, Any]:
    """Compare UC-4 economic mode swings (balanced, max_distillate, max_gasoline) via Pyomo + HiGHS."""
    if effective_crude_cap_bpd < min_crude_bpd:
        raise ValueError(
            f"effective_crude_cap_bpd ({effective_crude_cap_bpd}) violates design-basis floor ({min_crude_bpd})"
        )

    utility_basis = load_refinery_a_utility_basis()
    runs: dict[str, dict[str, Any]] = {}
    for mode_name in SCENARIO_C_MODES:
        deltas = UC4_MODE_YIELD_DELTAS[mode_name]
        lp_in = PlanningLPInputs(
            case_id=f"SCN-C-UC4-{mode_name.upper()}",
            branch_id=f"scn-c-mode-{mode_name}",
            provenance_class="SCENARIO_ASSUMPTION",
            price_ulsd=HARVEY_HURRICANE_PRICES_USD_PER_BBL["price_ulsd"],
            price_bob=HARVEY_HURRICANE_PRICES_USD_PER_BBL["price_bob"],
            price_jet=HARVEY_HURRICANE_PRICES_USD_PER_BBL["price_jet"],
            cdu_min_bpd=min_crude_bpd,
            cdu_max_bpd=effective_crude_cap_bpd,
            hcu_max_bpd=32000.0,
            fcc_max_bpd=26000.0,
            delta_hcu_ulsd_yield_vol=deltas["delta_hcu_ulsd_yield_vol"],
            delta_hcu_naphtha_yield_vol=deltas["delta_hcu_naphtha_yield_vol"],
            delta_fcc_lco_yield_vol=deltas["delta_fcc_lco_yield_vol"],
            delta_fcc_naphtha_yield_vol=deltas["delta_fcc_naphtha_yield_vol"],
        )
        res = solve_constrained_planning_lp(lp_in, **utility_basis)
        if res["feasibility_status"] != "FEASIBLE":
            raise RuntimeError(f"UC-4 LP mode {mode_name!r} failed: {res['feasibility_status']}")
        sp = res["setpoints"]
        runs[mode_name] = {
            "mode": mode_name,
            "case_id": res["case_id"],
            "branch_id": res["branch_id"],
            "feasibility_status": res["feasibility_status"],
            "cdu_feed_bpd": round(float(sp["cdu_total_bpd"]), 2),
            "hcu_feed_bpd": round(float(sp["hcu_feed_bpd"]), 2),
            "fcc_feed_bpd": round(float(sp["fcc_feed_bpd"]), 2),
            "ulsd_production_bpd": round(float(sp["ulsd_bpd"]), 2),
            "bob_production_bpd": round(float(sp["bob_bpd"]), 2),
            "margin_usd_per_day": round(float(res["margin_usd_per_day"]), 2),
            "input_digest": res["input_digest"],
            "badge": "MODEL_QUANTIFIED",
            "provenance_class": "ESTIMATED",
        }

    best_mode = max(SCENARIO_C_MODES, key=lambda m: runs[m]["margin_usd_per_day"])
    return {
        "provenance_class": "ESTIMATED",
        "price_basis": {
            "price_ulsd_usd_per_bbl": HARVEY_HURRICANE_PRICES_USD_PER_BBL["price_ulsd"],
            "price_bob_usd_per_bbl": HARVEY_HURRICANE_PRICES_USD_PER_BBL["price_bob"],
            "price_jet_usd_per_bbl": HARVEY_HURRICANE_PRICES_USD_PER_BBL["price_jet"],
            "provenance_class": "SCENARIO_ASSUMPTION",
        },
        "effective_crude_cap_bpd": round(effective_crude_cap_bpd, 2),
        "recommended_mode": best_mode,
        "max_distillate_margin_uplift_vs_balanced_usd_per_day": round(
            runs["max_distillate"]["margin_usd_per_day"] - runs["balanced"]["margin_usd_per_day"], 2
        ),
        "max_distillate_ulsd_uplift_vs_balanced_bpd": round(
            runs["max_distillate"]["ulsd_production_bpd"] - runs["balanced"]["ulsd_production_bpd"], 2
        ),
        "modes": runs,
    }


def validate_nhc_advisory_vintage(
    *,
    submitted_issued_utc: str,
    active_issued_utc: str,
) -> dict[str, Any]:
    """Fail-closed NHC advisory vintage monotonicity gate: rejects stale advisories older than active vintage."""
    sub_dt = _parse_utc(submitted_issued_utc)
    act_dt = _parse_utc(active_issued_utc)
    if sub_dt < act_dt:
        return {
            "status": "REJECTED_STALE_VINTAGE",
            "accepted": False,
            "submitted_issued_utc": submitted_issued_utc,
            "active_issued_utc": active_issued_utc,
            "reason": "Submitted NHC advisory precedes active published advisory timestamp",
        }
    return {
        "status": "ACCEPTED",
        "accepted": True,
        "submitted_issued_utc": submitted_issued_utc,
        "active_issued_utc": active_issued_utc,
    }


def screen_terminal_nomination(
    *,
    terminal_id: str,
    delivery_mode: str,
    volume_bbl: float,
    active_holds: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Screen a customer terminal nomination against active flood/berth holds; conflicting nominations are QUARANTINED."""
    if volume_bbl <= 0.0:
        raise ValueError(f"volume_bbl must be positive, got {volume_bbl!r}")
    hold = active_holds.get(terminal_id)
    blocked = set(hold.get("blocked_modes", ())) if hold is not None else set()
    if hold is not None and delivery_mode in blocked:
        return {
            "status": "QUARANTINED",
            "accepted": False,
            "terminal_id": terminal_id,
            "delivery_mode": delivery_mode,
            "volume_bbl": float(volume_bbl),
            "active_hold_id": str(hold.get("hold_id", "UNKNOWN_HOLD")),
        }
    return {
        "status": "ACCEPTED",
        "accepted": True,
        "terminal_id": terminal_id,
        "delivery_mode": delivery_mode,
        "volume_bbl": float(volume_bbl),
        "active_hold_id": None,
    }
