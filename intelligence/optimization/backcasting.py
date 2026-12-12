#!/usr/bin/env python3
"""UC-3 operating comparisons under common prices (EQ-09 and PO-12b).

Reprice the candidate flows without solving again. Keep the quoted margin outside
the bridge. An LP alone cannot establish what a decision maker knew or could do.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, replace
from decimal import Decimal
from functools import lru_cache
import hashlib
import math
from pathlib import Path
from typing import Any

import yaml

from generators import equations as eq
from intelligence.optimization.planning_lp import (
    VALUATION_TERMS, YIELD_PAIRS, PlanningLPInputs, planning_margin, solve_planning_lp,
)

_REQUIRED_SETPOINT_KEYS = (
    "hcu_feed_bpd",
    "cdu_total_bpd",
    "fcc_feed_bpd",
    "butane_vol_frac",
    "linear_bob_rvp_psi",
)


def _require_finite(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{name} must be a finite number, got {value!r}")
    return float(value)


def evaluate_lp_setpoints_in_wp1_physics(
    lp_result: Mapping[str, Any],
    inputs: PlanningLPInputs,
    compressor_circ_fraction: float,
    h2_allocable_t_per_day: float | None = None,
    rvp_cap_psi: float | None = None,
) -> dict[str, Any]:
    """Closed-loop check: bind LP setpoints to `inputs` and evaluate in mechanistic WP-1 EQ-05 & EQ-08 physics."""
    comp_frac = _require_finite("compressor_circ_fraction", compressor_circ_fraction)
    if not (0.0 <= comp_frac <= 1.0):
        raise ValueError(f"compressor_circ_fraction must be in [0, 1], got {comp_frac!r}")
    h2_arg = (
        inputs.h2_hcu_headroom_t_per_day
        if h2_allocable_t_per_day is None
        else _require_finite("h2_allocable_t_per_day", h2_allocable_t_per_day)
    )
    if h2_arg < 0.0:
        raise ValueError(f"h2_allocable_t_per_day must be non-negative, got {h2_arg!r}")
    # Enforce the tighter of caller-supplied allocable H2 and the scenario's pinned headroom cap (SCN-A-H2CONT)
    effective_h2_alloc = min(h2_arg, inputs.h2_hcu_headroom_t_per_day)
    effective_rvp_cap = (
        inputs.bob_rvp_max_psi if rvp_cap_psi is None
        else min(inputs.bob_rvp_max_psi, _require_finite("rvp_cap_psi", rvp_cap_psi))
    )
    if effective_rvp_cap <= 0.0:
        raise ValueError(f"rvp_cap_psi must be positive, got {effective_rvp_cap!r}")

    if not isinstance(lp_result, Mapping):
        raise ValueError("lp_result must be a mapping")
    if lp_result.get("input_digest") != inputs.input_digest():
        raise ValueError(
            "lp_result input_digest does not match supplied PlanningLPInputs; cannot validate cross-scenario setpoints"
        )

    sp = lp_result.get("setpoints")
    if lp_result.get("feasibility_status") != "FEASIBLE" or sp is None:
        return {"closed_loop_feasible": False, "violations": ["LP_INFEASIBLE"]}
    if not isinstance(sp, Mapping):
        raise ValueError("lp_result['setpoints'] must be a mapping")
    missing = [k for k in _REQUIRED_SETPOINT_KEYS if k not in sp]
    if missing:
        raise ValueError(f"lp_result['setpoints'] missing required keys: {missing}")

    violations: list[str] = []
    hcu_feed = _require_finite("hcu_feed_bpd", sp["hcu_feed_bpd"])
    cdu_total = _require_finite("cdu_total_bpd", sp["cdu_total_bpd"])
    fcc_feed = _require_finite("fcc_feed_bpd", sp["fcc_feed_bpd"])
    linear_rvp = _require_finite("linear_bob_rvp_psi", sp["linear_bob_rvp_psi"])
    if cdu_total < inputs.cdu_min_bpd - 1e-6 or cdu_total > inputs.cdu_max_bpd + 1e-6:
        violations.append(
            f"CDU_BOUNDS_EXCEEDED ({cdu_total:.1f} outside [{inputs.cdu_min_bpd:.1f}, {inputs.cdu_max_bpd:.1f}])"
        )
    if fcc_feed > inputs.fcc_max_bpd + 1e-6:
        violations.append(f"FCC_CAP_EXCEEDED ({fcc_feed:.1f} > {inputs.fcc_max_bpd:.1f})")
    if hcu_feed < inputs.hcu_min_bpd - 1e-6 or hcu_feed > inputs.hcu_max_bpd + 1e-6:
        violations.append(
            f"HCU_SCENARIO_CAP_EXCEEDED ({hcu_feed:.1f} outside [{inputs.hcu_min_bpd:.1f}, {inputs.hcu_max_bpd:.1f}])"
        )
    if inputs.fixed_hcu_bpd is not None and abs(hcu_feed - inputs.fixed_hcu_bpd) > 1e-6:
        violations.append(f"HCU_FIXED_FEED_MISMATCH ({hcu_feed:.1f} != {inputs.fixed_hcu_bpd:.1f})")

    implied_h2_used = (hcu_feed / 1000.0) * inputs.hcu_h2_intensity_t_per_kbbl
    if implied_h2_used > inputs.h2_hcu_headroom_t_per_day + 1e-6:
        violations.append(
            f"H2_SCENARIO_HEADROOM_EXCEEDED ({implied_h2_used:.3f} > {inputs.h2_hcu_headroom_t_per_day:.3f} t/day)"
        )
    if "h2_used_hcu_t_per_day" in sp:
        reported_h2 = _require_finite("h2_used_hcu_t_per_day", sp["h2_used_hcu_t_per_day"])
        if reported_h2 > inputs.h2_hcu_headroom_t_per_day + 1e-6:
            violations.append(
                f"H2_REPORTED_HEADROOM_EXCEEDED ({reported_h2:.3f} > {inputs.h2_hcu_headroom_t_per_day:.3f} t/day)"
            )

    hcu_chk = eq.hcu_evaluate(
        requested_feed_bbl_per_day=hcu_feed,
        mech_cap_bbl_per_day=40000.0,
        compressor_circ_fraction=comp_frac,
        h2_allocable_t_per_day=effective_h2_alloc,
        fixture_mode=True,
    )
    if not hcu_chk["feasible"]:
        violations.append(
            f"HCU_INFEASIBLE ({hcu_feed:.1f} > {hcu_chk['max_feed_bbl_per_day']:.1f} bbl/day)"
        )

    # Nonlinear Chevron RVP check on LP's butane blend fraction
    xb = _require_finite("butane_vol_frac", sp["butane_vol_frac"])
    if not (0.0 <= xb <= 1.0):
        raise ValueError(f"butane_vol_frac must be in [0, 1], got {xb!r}")
    nonlin_rvp = eq.chevron_rvp_psi([1.0 - xb, xb], [6.80, 52.0])
    rvp_exceeded = nonlin_rvp > effective_rvp_cap + 1e-9
    if rvp_exceeded:
        violations.append(
            f"NONLINEAR_CHEVRON_RVP_EXCEEDED (linear={linear_rvp:.3f}, chevron={nonlin_rvp:.3f} > {effective_rvp_cap:.2f})"
        )

    hcu_ulsd_bpd = float(hcu_chk["outputs"]["ulsd"]["volume_bbl_per_day"])
    actual_feed_bpd = float(hcu_chk["actual_feed_bbl_per_day"])
    hcu_ulsd_yield: float | None = (hcu_ulsd_bpd / actual_feed_bpd) if actual_feed_bpd > 0.0 else None
    return {
        "closed_loop_feasible": not violations,
        "violations": violations,
        "hcu_mechanistic_ulsd_bpd": hcu_ulsd_bpd,
        "hcu_mechanistic_actual_feed_bpd": actual_feed_bpd,
        "hcu_mechanistic_ulsd_yield_vol": hcu_ulsd_yield,
        "hcu_mechanistic_max_feed_bpd": float(hcu_chk["max_feed_bbl_per_day"]),
        "effective_h2_allocable_t_per_day": effective_h2_alloc,
        "chevron_rvp_psi": nonlin_rvp,
        "linear_rvp_psi": linear_rvp,
        "rvp_nonlinearity_gap_psi": nonlin_rvp - linear_rvp,
    }


DESIGN_BASIS = Path(__file__).resolve().parents[2] / "fixtures/golden/refinery_a_design_basis.yaml"


@lru_cache(maxsize=1)
def _assays(design_basis: bytes):
    return {a["id"]: a for a in yaml.safe_load(design_basis)["crude_assays"]}


def assay_vgo_balance(flows, assays):
    """Compare EQ-04 vacuum gas oil from this crude slate with the two planned draws.

    A shortfall needs a documented import or inventory movement. The reduced
    LP has neither. Keep this test separate from the original PO-12b screen.
    """
    feeds = {}
    for grade, quantity in (
        ("ASSAY-LIGHT-SWEET", "crude_light_bpd"),
        ("ASSAY-MEDIUM-SOUR", "crude_med_bpd"),
        ("ASSAY-HEAVY-SOUR", "crude_heavy_bpd"),
    ):
        sg = eq.api_to_sg_60_60(float(assays[grade]["target_api_gravity"]))
        feeds[grade] = eq.volume_bbl_to_mass_kg(flows[quantity], sg) / 1000.0
    cuts = eq.cdu_vdu_cut_split(feeds, assays)["cuts"]
    available = cuts["VGO"]["volume_bbl_per_day"]
    required = flows["hcu_feed_bpd"] + flows["fcc_feed_bpd"]
    return {
        "available_bpd": available,
        "required_bpd": required,
        "shortfall_bpd": max(0.0, required - available),
        "covered": required <= available + 1e-7,
    }


def margin_bridge(plan, recalibrated, common, quoted, outcome):
    """Subtract levels in integer cents. Z3 runs these same operations on symbolic inputs."""
    calibration = recalibrated - plan
    operating = common - recalibrated
    residual = outcome - common
    total = outcome - plan
    return {
        "lp_calibration_effect": calibration,
        "operating_difference": operating,
        "execution_and_exogenous_residual": residual,
        "total_delta": total,
        "identity_residual": calibration + operating + residual - total,
        "quote_effect": quoted - common,
    }


def _cents(value: float) -> int:
    return round(Decimal(str(_require_finite("margin", value))) * 100)


def _operating_basis(inputs: PlanningLPInputs) -> dict[str, Any]:
    """Only IDs, valuation terms and the candidate's optional dispatch choice can vary."""
    basis = asdict(inputs)
    for name in ("case_id", "branch_id", "fixed_hcu_bpd"):
        del basis[name]
    for rate, _ in VALUATION_TERMS:
        del basis[rate]
    # The LP sees the sum. 0.430 + 0.012 and 0.442 are the same yield.
    for delta, base in YIELD_PAIRS:
        basis[base] += basis.pop(delta)
    return basis


def _comparison_issues(reference, candidate, ref_check, alt_check):
    issues = []
    if reference.case_id == candidate.case_id:
        issues.append("DUPLICATE_CASE_ID")
    if _operating_basis(reference) != _operating_basis(candidate):
        issues.append("OPERATING_BASIS_CHANGED")
    if reference.fixed_hcu_bpd is not None and reference.fixed_hcu_bpd != candidate.fixed_hcu_bpd:
        issues.append("FIXED_COMMITMENT_CHANGED")
    if not ref_check["closed_loop_feasible"]:
        issues.append("RECALIBRATED_WP1_FAILED")
    if not alt_check["closed_loop_feasible"]:
        issues.append("CANDIDATE_WP1_FAILED")
    return issues


def run_uc3_three_way_backcast(
    orig_inputs: PlanningLPInputs,
    recalibrated_hcu_ulsd_yield: float,
    recalibrated_butane_max_vol_frac: float,
    decision_alt_inputs: PlanningLPInputs,
    actual_realized_margin_usd_per_day: float | None = None,
    *,
    assumed_delta_usd_per_day: float | None = None,
    compressor_circ_fraction: float = 0.75,
    h2_allocable_t_per_day: float | None = None,
    rvp_cap_psi: float | None = None,
) -> dict[str, Any]:
    """Execute EQ-09 three-way backcasting attribution and ground PO-12b calibration gap against WP-1 physics."""
    recal_ulsd = _require_finite("recalibrated_hcu_ulsd_yield", recalibrated_hcu_ulsd_yield)
    recal_butane = _require_finite("recalibrated_butane_max_vol_frac", recalibrated_butane_max_vol_frac)
    if (actual_realized_margin_usd_per_day is None) == (assumed_delta_usd_per_day is None):
        raise ValueError("Provide one outcome or one assumed difference from plan")

    orig_lp = solve_planning_lp(orig_inputs)
    recal_inputs = replace(
        orig_inputs,
        case_id=f"{orig_inputs.case_id}-RECAL",
        delta_hcu_ulsd_yield_vol=recal_ulsd - orig_inputs.hcu_ulsd_yield_vol,
        butane_max_vol_frac=recal_butane,
    )
    recal_lp = solve_planning_lp(recal_inputs)
    alt_lp = solve_planning_lp(decision_alt_inputs)

    cases = {"orig_plan": orig_lp, "recal_plan": recal_lp, "candidate": alt_lp}
    if any(r["feasibility_status"] != "FEASIBLE" for r in cases.values()):
        raise ValueError("All three backcasting cases must be feasible for EQ-09 attribution")

    design_basis = DESIGN_BASIS.read_bytes()
    assays = _assays(design_basis)

    def screen(result, inputs):
        return evaluate_lp_setpoints_in_wp1_physics(
            result, inputs, compressor_circ_fraction, h2_allocable_t_per_day, rvp_cap_psi,
        )

    orig_closed_loop = screen(orig_lp, orig_inputs)
    recal_closed_loop = screen(recal_lp, recal_inputs)
    candidate_closed_loop = screen(alt_lp, decision_alt_inputs)
    issues = _comparison_issues(recal_inputs, decision_alt_inputs, recal_closed_loop, candidate_closed_loop)
    if orig_inputs.case_id == decision_alt_inputs.case_id:
        issues.append("DUPLICATE_CASE_ID")

    plan = _cents(orig_lp["margin_usd_per_day"])
    recal = _cents(recal_lp["margin_usd_per_day"])
    quoted = _cents(alt_lp["margin_usd_per_day"])
    common = _cents(planning_margin(recal_inputs, alt_lp["setpoints"]))
    outcome = plan + _cents(assumed_delta_usd_per_day) if assumed_delta_usd_per_day is not None else _cents(
        actual_realized_margin_usd_per_day
    )
    amounts = margin_bridge(plan, recal, common, quoted, outcome)
    # A failed comparison leaves the plan and calibration available for diagnosis.
    bridge = {
        name + "_usd_per_day": value / 100 if not issues or name in ("total_delta", "lp_calibration_effect") else None
        for name, value in amounts.items()
    }

    # Ground PO-12b in actual WP-1 mechanistic discrepancy + closed-loop restoration (not an arbitrary scalar nudge):
    # original LP must show a genuine WP-1 physics gap (violation or mechanistic ULSD yield gap),
    # recalibrated LP must close WP-1 physics cleanly, and the EQ-09 calibration attribution must be non-zero.
    wp1_ulsd_yield = orig_closed_loop["hcu_mechanistic_ulsd_yield_vol"]
    orig_eff_ulsd = orig_inputs.hcu_ulsd_yield_vol + orig_inputs.delta_hcu_ulsd_yield_vol
    orig_has_wp1_gap = (not orig_closed_loop["closed_loop_feasible"]) or (
        wp1_ulsd_yield is not None and abs(orig_eff_ulsd - wp1_ulsd_yield) > 1e-4
    )
    recal_matches_wp1_yield = (
        wp1_ulsd_yield is not None
        and abs(recal_ulsd - wp1_ulsd_yield) < abs(orig_eff_ulsd - wp1_ulsd_yield)
    )
    po12b_world_truth_proven = (
        orig_has_wp1_gap
        and recal_closed_loop["closed_loop_feasible"]
        and recal_matches_wp1_yield
        and amounts["lp_calibration_effect"] != 0
    )

    return {
        "provenance_class": "DERIVED",
        "realized_margin_basis": "SCENARIO_ASSUMPTION",
        "case_order": ["orig_plan", "recal_plan", "candidate_at_common_prices", "assumed_outcome"] if not issues else None,
        "comparison_status": "INCOMPARABLE" if issues else "MODEL_COMPARISON",
        "comparison_issues": issues,
        "pi_orig_plan_usd_per_day": plan / 100,
        "pi_recal_plan_usd_per_day": recal / 100,
        "pi_common_alt_usd_per_day": None if issues else common / 100,
        "pi_feasible_alt_usd_per_day": None,  # Requires a reconciled, executable schedule.
        "design_basis_sha256": hashlib.sha256(design_basis).hexdigest(),
        "vgo_balance": {k: assay_vgo_balance(v["setpoints"], assays) for k, v in cases.items()},
        "pi_quoted_alt_usd_per_day": quoted / 100,
        "pi_actual_usd_per_day": outcome / 100,
        "decision_time_opportunity_usd_per_day": None,
        "candidate_closed_loop": candidate_closed_loop,
        "rate_changes": [
            {"rate": rate, "reference": getattr(recal_inputs, rate), "candidate": getattr(decision_alt_inputs, rate),
             "flow": qty, "quantity": alt_lp["setpoints"][qty]}
            for rate, qty in VALUATION_TERMS
            if getattr(recal_inputs, rate) != getattr(decision_alt_inputs, rate)
        ],
        **bridge,
        "wp1_hcu_ulsd_yield_vol": wp1_ulsd_yield,
        "orig_closed_loop": orig_closed_loop,
        "recal_closed_loop": recal_closed_loop,
        "po12b_nonzero_calibration_proven": po12b_world_truth_proven,
        "cases": cases,
    }
