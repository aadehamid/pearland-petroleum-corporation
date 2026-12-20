#!/usr/bin/env python3
"""UC-3 operating comparisons under common prices (EQ-09 and PO-12b).

Reprice the candidate flows without solving again. Keep the quoted margin outside
the bridge. An LP alone cannot establish what a decision maker knew or could do.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, replace
from fractions import Fraction
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
from typing import Any

import yaml

from generators import equations as eq
from intelligence.optimization.planning_lp import (
    BOB_BASE_PSI, BUTANE_PSI, REVENUE, VALUATION_TERMS, YIELD_PAIRS,
    CutYields, PlanningLPInputs, planning_margin, solve_planning_lp,
)

_REQUIRED_SETPOINT_KEYS = (
    "hcu_feed_bpd",
    "cdu_total_bpd",
    "fcc_feed_bpd",
    "butane_vol_frac",
    "linear_bob_rvp_psi",
)


_UNSET: Any = object()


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
    *,
    expected_input_digest: str | None = None,
    expected_outage_unit: Any = _UNSET,
    expected_effective_h2_headroom_t_per_day: float | None = None,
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
    if "method_class" in lp_result:
        raw_mc = lp_result["method_class"]
        if raw_mc not in ("PLANNING_LP", "CONSTRAINED_PLANNING_LP"):
            raise ValueError(f"Unsupported method_class: {raw_mc!r}")
        is_constrained = raw_mc == "CONSTRAINED_PLANNING_LP"
    else:
        is_constrained = False
    if not is_constrained and (
        expected_input_digest is not None
        or expected_outage_unit is not _UNSET
        or expected_effective_h2_headroom_t_per_day is not None
    ):
        raise ValueError(
            "Constrained-LP expectation kwargs cannot be supplied for unconstrained PLANNING_LP"
        )
    if is_constrained and expected_input_digest is None:
        raise ValueError(
            "expected_input_digest is required when validating a CONSTRAINED_PLANNING_LP result"
        )
    if is_constrained and expected_outage_unit is _UNSET:
        raise ValueError("expected_outage_unit is required for CONSTRAINED_PLANNING_LP")
    digest_to_check = (
        lp_result.get("raw_lp_input_digest")
        if is_constrained
        else lp_result.get("input_digest")
    )
    if digest_to_check != inputs.input_digest():
        raise ValueError(
            "lp_result input_digest does not match supplied PlanningLPInputs; cannot validate cross-scenario setpoints"
        )
    if expected_input_digest is not None:
        if lp_result.get("input_digest") != expected_input_digest:
            raise ValueError(
                "lp_result input_digest does not match expected_input_digest; cannot validate cross-scenario setpoints"
            )
    outage_u: str | None = None
    if is_constrained:
        if "effective_h2_headroom_t_per_day" not in lp_result:
            raise ValueError(
                "CONSTRAINED_PLANNING_LP result missing required key 'effective_h2_headroom_t_per_day'"
            )
        if "outage_unit" not in lp_result:
            raise ValueError(
                "CONSTRAINED_PLANNING_LP result missing required key 'outage_unit'"
            )
        eff_res_h2 = _require_finite(
            "effective_h2_headroom_t_per_day", lp_result["effective_h2_headroom_t_per_day"]
        )
        if eff_res_h2 < 0.0:
            raise ValueError(f"effective_h2_headroom_t_per_day must be non-negative, got {eff_res_h2!r}")
        effective_h2_alloc = min(effective_h2_alloc, eff_res_h2)

        from intelligence.optimization.resource_constraints import (
            SUPPORTED_OUTAGE_UNITS,
            _normalize_outage_unit,
        )

        expected_outage_u = _normalize_outage_unit(expected_outage_unit)
        if expected_effective_h2_headroom_t_per_day is None:
            raise ValueError(
                "expected_effective_h2_headroom_t_per_day is required when validating a CONSTRAINED_PLANNING_LP result"
            )
        expected_eff_h2 = _require_finite(
            "expected_effective_h2_headroom_t_per_day",
            expected_effective_h2_headroom_t_per_day,
        )
        if expected_eff_h2 < 0.0:
            raise ValueError(
                f"expected_effective_h2_headroom_t_per_day must be non-negative, got {expected_eff_h2!r}"
            )
        if not math.isclose(eff_res_h2, expected_eff_h2, rel_tol=0.0, abs_tol=1e-9):
            raise ValueError(
                "lp_result effective_h2_headroom_t_per_day does not match expected_effective_h2_headroom_t_per_day: "
                f"{eff_res_h2!r} != {expected_eff_h2!r}"
            )

        raw_outage = lp_result["outage_unit"]
        if raw_outage is not None:
            if (
                not isinstance(raw_outage, str)
                or raw_outage != raw_outage.strip().upper()
                or raw_outage not in SUPPORTED_OUTAGE_UNITS
            ):
                raise ValueError(
                    f"INVALID_OUTAGE_UNIT:{raw_outage!r}; expected None or normalized {sorted(SUPPORTED_OUTAGE_UNITS)}"
                )
            outage_u = raw_outage
        if outage_u != expected_outage_u:
            raise ValueError(
                f"lp_result outage_unit {outage_u!r} does not match expected_outage_unit {expected_outage_u!r}"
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
    if fcc_feed < 0.0:
        violations.append(f"NEGATIVE_FCC_FEED ({fcc_feed:.1f} < 0.0)")
    if fcc_feed > inputs.fcc_max_bpd + 1e-6:
        violations.append(f"FCC_CAP_EXCEEDED ({fcc_feed:.1f} > {inputs.fcc_max_bpd:.1f})")
    if hcu_feed < inputs.hcu_min_bpd - 1e-6 or hcu_feed > inputs.hcu_max_bpd + 1e-6:
        violations.append(
            f"HCU_SCENARIO_CAP_EXCEEDED ({hcu_feed:.1f} outside [{inputs.hcu_min_bpd:.1f}, {inputs.hcu_max_bpd:.1f}])"
        )
    if inputs.fixed_hcu_bpd is not None and abs(hcu_feed - inputs.fixed_hcu_bpd) > 1e-6:
        violations.append(f"HCU_FIXED_FEED_MISMATCH ({hcu_feed:.1f} != {inputs.fixed_hcu_bpd:.1f})")

    ulsd_present_val: float | None = None
    if "ulsd_bpd" in sp:
        ulsd_present_val = _require_finite("ulsd_bpd", sp["ulsd_bpd"])
        if ulsd_present_val < 0.0:
            violations.append(f"NEGATIVE_ULSD_OUTPUT ({ulsd_present_val:.1f} < 0.0)")

    if is_constrained:
        if outage_u in ("4B", "HCU") and hcu_feed > 1e-6:
            violations.append(f"HCU_OUTAGE_VIOLATION ({hcu_feed:.1f} > 0.0 bbl/day)")
        if outage_u in ("4A", "FCC") and fcc_feed > 1e-6:
            violations.append(f"FCC_OUTAGE_VIOLATION ({fcc_feed:.1f} > 0.0 bbl/day)")
        if outage_u in ("5A", "DHT"):
            if ulsd_present_val is None:
                raise ValueError("lp_result['setpoints'] missing required key: 'ulsd_bpd'")
            hcu_ulsd_cap = (inputs.hcu_ulsd_yield_vol + inputs.delta_hcu_ulsd_yield_vol) * hcu_feed
            if ulsd_present_val > hcu_ulsd_cap + 1e-6:
                violations.append(
                    f"DHT_OUTAGE_ULSD_BYPASS ({ulsd_present_val:.1f} > {hcu_ulsd_cap:.1f} bbl/day)"
                )

    implied_h2_used = (hcu_feed / 1000.0) * inputs.hcu_h2_intensity_t_per_kbbl
    if implied_h2_used > effective_h2_alloc + 1e-6:
        violations.append(
            f"H2_SCENARIO_HEADROOM_EXCEEDED ({implied_h2_used:.3f} > {effective_h2_alloc:.3f} t/day)"
        )
    if "h2_used_hcu_t_per_day" in sp:
        reported_h2 = _require_finite("h2_used_hcu_t_per_day", sp["h2_used_hcu_t_per_day"])
        if reported_h2 < 0.0:
            violations.append(f"NEGATIVE_H2_USED ({reported_h2:.3f} < 0.0)")
        if reported_h2 > effective_h2_alloc + 1e-6:
            violations.append(
                f"H2_REPORTED_HEADROOM_EXCEEDED ({reported_h2:.3f} > {effective_h2_alloc:.3f} t/day)"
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
    nonlin_rvp = eq.chevron_rvp_psi([1.0 - xb, xb], [BOB_BASE_PSI, BUTANE_PSI])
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


CRUDE_FEEDS = (
    ("ASSAY-LIGHT-SWEET", "crude_light_bpd"),
    ("ASSAY-MEDIUM-SOUR", "crude_med_bpd"),
    ("ASSAY-HEAVY-SOUR", "crude_heavy_bpd"),
)


def _nominal_cuts(volumes, basis):
    assays = {a["id"]: a for a in basis["crude_assays"]}
    design = basis["crude_slate"]
    points = design["tbp_cut_points_c"]
    feeds = {}
    for grade, bbl in volumes.items():
        sg = eq.api_to_sg_60_60(float(assays[grade]["target_api_gravity"]))
        feeds[grade] = eq.volume_bbl_to_mass_kg(bbl, sg) / 1000.0
    cuts = eq.cdu_vdu_cut_split(
        feeds, assays, cut_points_c=points, nominal_cut_points_c=points,
        column_loss_wt_frac=design["column_loss_wt_pct"] / 100,
    )["cuts"]
    def volume(key):
        return float(cuts[key]["volume_bbl_per_day"])

    # The reduced LP pools the two naphtha cuts. It does not sell LPG.
    return {
        "VGO": volume("VGO"),
        "NAPHTHA": volume("LSR") + volume("HEAVY_NAPHTHA"),
        "KEROSENE": volume("KEROSENE"),
        "AGO": volume("AGO"),
        "VACUUM_RESIDUE": volume("VACUUM_RESIDUE"),
    }


@lru_cache(maxsize=1)
def nominal_design(design_basis: bytes):
    """Use a single EQ-04 matrix for every modeled straight-run cut. Round down."""
    basis = yaml.safe_load(design_basis)
    rows = [_nominal_cuts({grade: 1.0}, basis) for grade, _ in CRUDE_FEEDS]
    rates = CutYields(**{
        name: tuple(math.floor(row[name] * 1e12) / 1e12 for row in rows) for name in rows[0]
    })
    return basis, rates


def required_cuts(q, inputs):
    """Infer the straight-run draw from products less the LP's linear conversion terms."""
    def converted(unit, product):
        key = unit + "_" + product + "_yield_vol"
        return q[unit + "_feed_bpd"] * (getattr(inputs, key) + getattr(inputs, "delta_" + key))

    return {
        "VGO": q["hcu_feed_bpd"] + q["fcc_feed_bpd"],
        "NAPHTHA": (q["bob_bpd"] - q["butane_to_bob_bpd"]
                    - converted("hcu", "naphtha") - converted("fcc", "naphtha")),
        "KEROSENE": q["jet_bpd"] - converted("hcu", "jet"),
        "AGO": q["ulsd_bpd"] - converted("hcu", "ulsd") - converted("fcc", "lco"),
        "VACUUM_RESIDUE": q["resid_bpd"] - converted("fcc", "slurry"),
    }


def assay_cut_balance(flows, inputs, basis):
    """Check returned flows for drift from the nominal matrix used to constrain the LP."""
    available = _nominal_cuts({grade: flows[key] for grade, key in CRUDE_FEEDS}, basis)
    required = required_cuts(flows, inputs)
    results = {}
    for cut, volume in available.items():
        # The LP permits diesel sales below production, including below conversion output.
        draw = max(0.0, required[cut])
        # Include summation noise when reversing product equations at solver tolerance.
        tolerance = 1e-7 + 16 * math.ulp(max(1., flows["cdu_total_bpd"]))
        covered = draw <= volume + tolerance
        results[cut] = {
            "available_bpd": volume,
            "required_bpd": draw,
            "shortfall_bpd": 0.0 if covered else draw - volume,
            "covered": covered,
        }
    return results


def _quote_basis(candidate, quoted, flows, *, dispatch_input_digest: str | None = None):
    """Hash fixed flows and the complete quote. This is a valuation, never another solve."""
    basis = {
        "case_id": candidate.case_id,
        "dispatch_input_digest": (
            dispatch_input_digest if dispatch_input_digest is not None else candidate.input_digest()
        ),
        "setpoints": flows,
        "rates": {key: getattr(quoted, key) for key, _ in VALUATION_TERMS},
    }
    digest = hashlib.sha256(json.dumps(basis, sort_keys=True, separators=(",", ":"), allow_nan=False).encode())
    return {**basis, "sha256": digest.hexdigest()}


def margin_bridge(plan, recalibrated, common, quoted, outcome, *, comparable):
    """Subtract levels in integer cents. Z3 runs these same operations on symbolic inputs."""
    if not isinstance(comparable, bool):
        raise ValueError("comparable must be a bool")
    calibration = recalibrated - plan
    # A blocked dispatch cannot partition the gap left after calibration.
    operating = common - recalibrated if comparable else None
    residual = outcome - (common if comparable else recalibrated)
    total = outcome - plan
    return {
        "lp_calibration_effect": calibration,
        "operating_difference": operating,
        "execution_and_exogenous_residual": residual if comparable else None,
        "unattributed_after_calibration": None if comparable else residual,
        "total_delta": total,
        "identity_residual": calibration + (operating if comparable else 0) + residual - total,
        "quote_effect": quoted - common,
    }


def _cents(value: float) -> int:
    _require_finite("margin", value)
    return round(Fraction(str(value)) * 100)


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


def _comparison_issues(reference, candidate, ref_check, alt_check, supply):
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
    for key, label in (("recal_plan", "RECALIBRATED"), ("candidate", "CANDIDATE")):
        for cut, record in supply[key].items():
            if not record["covered"]:
                issues.append(f"{label}_{cut}_SHORTFALL")
    return issues


def _issued_inputs():
    reference = PlanningLPInputs(
        case_id="SCN-A-T125-RECAL", branch_id="scn-a-baseline", hcu_max_bpd=30000.0,
        delta_hcu_ulsd_yield_vol=.442 - .430, butane_max_vol_frac=.034,
    )
    quoted = replace(reference, case_id="SCN-A-UC3-ALT", branch_id="scn-a-alt",
                     delta_hcu_ulsd_yield_vol=.012, price_ulsd=106.)
    return reference, quoted


def replay_scenario_a_quotes():
    """Reproduce the two frozen PPC-018 cases, never eligible for the live bridge."""
    reference, quoted = _issued_inputs()
    base, alt = solve_planning_lp(reference), solve_planning_lp(quoted)
    first, second = base["setpoints"], alt["setpoints"]
    if (first is None or second is None or first.keys() != second.keys()
            or any(not math.isclose(value, second[key], rel_tol=0., abs_tol=1e-7)
                   for key, value in first.items())):
        raise ValueError("The frozen PPC-018 comparison no longer reproduces flows at solver tolerance")
    return base, alt


def replay_slice1_calibration(inputs, original, circulation):
    """Reproduce the original Slice 1 benchmark only. Its two fields are part of a sealed digest."""
    ref, _ = _issued_inputs()
    if inputs != PlanningLPInputs("SCN-A-T125", "scn-a-baseline", hcu_max_bpd=30000.0):
        raise ValueError("Expected issued Scenario A inputs")
    recal, quoted = replay_scenario_a_quotes()
    before = evaluate_lp_setpoints_in_wp1_physics(original, inputs, circulation, rvp_cap_psi=9.)
    after = evaluate_lp_setpoints_in_wp1_physics(recal, ref, circulation, rvp_cap_psi=9.)
    plan = original["margin_usd_per_day"]
    adjusted = recal["margin_usd_per_day"]
    alternative = quoted["margin_usd_per_day"]
    assumed = plan - 125000.
    world_yield = before["hcu_mechanistic_ulsd_yield_vol"]
    gap = abs(world_yield - inputs.hcu_ulsd_yield_vol) if world_yield is not None else 0.
    return {
        "po12b_proven": (
            (not before["closed_loop_feasible"] or gap > 1e-4)
            and after["closed_loop_feasible"]
            and world_yield is not None and abs(.442 - world_yield) < gap
            and abs(adjusted - plan) > 1e-6
        ),
        "backcast_identity_residual": (
            (adjusted - plan) + (alternative - adjusted) + (assumed - alternative) - (assumed - plan)
        ),
    }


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
    use_constrained_lp: bool = False,
    utility_basis: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Compare reduced LP cases. The caller's synthetic outcome cannot certify an accounting close.

    When ``use_constrained_lp=True``, solves all three cases through
    ``solve_constrained_planning_lp`` using ``utility_basis`` (or
    ``load_refinery_a_utility_basis()``). ``orig_plan`` keeps ``use_nominal_eq04_cuts=False``
    so the lagged-vs-EQ-04 structural gap stays measurable under PO-12b.
    """
    recal_ulsd = _require_finite("recalibrated_hcu_ulsd_yield", recalibrated_hcu_ulsd_yield)
    recal_butane = _require_finite("recalibrated_butane_max_vol_frac", recalibrated_butane_max_vol_frac)
    if (actual_realized_margin_usd_per_day is None) == (assumed_delta_usd_per_day is None):
        raise ValueError("Provide one outcome or one assumed difference from plan")

    design_basis = DESIGN_BASIS.read_bytes()
    basis, yields = nominal_design(design_basis)
    if decision_alt_inputs.cut_yields not in (None, yields):
        raise ValueError("Candidate must use the nominal EQ-04 supply basis")
    recal_inputs = replace(
        orig_inputs,
        case_id=f"{orig_inputs.case_id}-RECAL-EQ04",
        delta_hcu_ulsd_yield_vol=recal_ulsd - orig_inputs.hcu_ulsd_yield_vol,
        butane_max_vol_frac=recal_butane,
        cut_yields=yields,
    )
    # A quote cannot select a different vertex. Solve both at the reference
    # rates, then apply the candidate quote to the resulting fixed quantities.
    rates = {key: getattr(recal_inputs, key) for key, _ in VALUATION_TERMS}
    candidate = replace(decision_alt_inputs, case_id=decision_alt_inputs.case_id + "-EQ04",
                        cut_yields=yields, **rates)
    if not isinstance(use_constrained_lp, bool):
        raise ValueError(
            f"use_constrained_lp must be bool, got {use_constrained_lp!r}"
        )
    if not use_constrained_lp and utility_basis is not None:
        raise ValueError("utility_basis may only be supplied when use_constrained_lp=True")
    expected_digests: dict[str, str | None] = {
        "orig_plan": None,
        "recal_plan": None,
        "candidate": None,
    }
    expected_eff_h2_map: dict[str, float | None] = {
        "orig_plan": None,
        "recal_plan": None,
        "candidate": None,
    }
    if use_constrained_lp:
        from intelligence.optimization.resource_constraints import (
            DEFAULT_CONSTRAINED_H2_KWARGS,
            compute_constrained_lp_input_digest,
            evaluate_h2_ledger,
            load_refinery_a_utility_basis,
            normalize_utility_basis_kwargs,
            solve_constrained_planning_lp,
        )

        ub = (
            normalize_utility_basis_kwargs(utility_basis)
            if utility_basis is not None
            else load_refinery_a_utility_basis()
        )
        h2_kw = dict(DEFAULT_CONSTRAINED_H2_KWARGS)
        default_pre_h2 = float(
            evaluate_h2_ledger(
                h2_kw["smr_h2_t_per_day"],
                h2_kw["reformer_h2_t_per_day"],
                h2_kw["nht_h2_t_per_day"],
                h2_kw["fcc_hds_h2_t_per_day"],
                h2_kw["h2_header_loss_t_per_day"],
                h2_kw["dht_h2_t_per_day"],
                0.0,
                smr_min_t=h2_kw["smr_min_t_per_day"],
            )["hcu_headroom_t_per_day"]
        )
        for case_key, case_in, use_nom in (
            ("orig_plan", orig_inputs, False),
            ("recal_plan", recal_inputs, True),
            ("candidate", candidate, True),
        ):
            eff_case = replace(
                case_in,
                h2_hcu_headroom_t_per_day=min(case_in.h2_hcu_headroom_t_per_day, default_pre_h2),
                cut_yields=yields if use_nom else case_in.cut_yields,
            )
            expected_digests[case_key] = compute_constrained_lp_input_digest(
                eff_case.input_digest(),
                outage_unit=None,
                use_nominal_eq04_cuts=use_nom,
                **h2_kw,
                **ub,
            )
        orig_lp = solve_constrained_planning_lp(orig_inputs, use_nominal_eq04_cuts=False, **h2_kw, **ub)
        recal_lp = solve_constrained_planning_lp(recal_inputs, use_nominal_eq04_cuts=True, **h2_kw, **ub)
        alt_lp = solve_constrained_planning_lp(candidate, use_nominal_eq04_cuts=True, **h2_kw, **ub)
        for case_key, case_in, res_lp in (
            ("orig_plan", orig_inputs, orig_lp),
            ("recal_plan", recal_inputs, recal_lp),
            ("candidate", candidate, alt_lp),
        ):
            if "effective_h2_headroom_t_per_day" not in res_lp:
                raise ValueError(
                    f"{case_key} missing required key 'effective_h2_headroom_t_per_day'"
                )
            if "outage_unit" not in res_lp:
                raise ValueError(f"{case_key} missing required key 'outage_unit'")
            if res_lp["outage_unit"] is not None:
                raise ValueError(
                    f"{case_key} expected outage_unit=None, got {res_lp['outage_unit']!r}"
                )
            actual_eff_h2 = _require_finite(
                f"{case_key}.effective_h2_headroom_t_per_day",
                res_lp["effective_h2_headroom_t_per_day"],
            )
            expected_eff_h2 = min(case_in.h2_hcu_headroom_t_per_day, default_pre_h2)
            if not math.isclose(actual_eff_h2, expected_eff_h2, rel_tol=0.0, abs_tol=1e-9):
                raise ValueError(
                    f"{case_key} effective_h2_headroom_t_per_day mismatch: "
                    f"{actual_eff_h2!r} != {expected_eff_h2!r}"
                )
            expected_eff_h2_map[case_key] = expected_eff_h2
    else:
        orig_lp = solve_planning_lp(orig_inputs)
        recal_lp = solve_planning_lp(recal_inputs)
        alt_lp = solve_planning_lp(candidate)
    cases = {"orig_plan": orig_lp, "recal_plan": recal_lp, "candidate": alt_lp}
    if any(r["feasibility_status"] != "FEASIBLE" for r in cases.values()):
        raise ValueError("All three backcasting cases must be feasible for EQ-09 attribution")

    def screen(result, inputs, case_key: str):
        if use_constrained_lp:
            return evaluate_lp_setpoints_in_wp1_physics(
                result,
                inputs,
                compressor_circ_fraction,
                h2_allocable_t_per_day,
                rvp_cap_psi,
                expected_input_digest=expected_digests[case_key],
                expected_outage_unit=None,
                expected_effective_h2_headroom_t_per_day=expected_eff_h2_map[case_key],
            )
        return evaluate_lp_setpoints_in_wp1_physics(
            result,
            inputs,
            compressor_circ_fraction,
            h2_allocable_t_per_day,
            rvp_cap_psi,
        )

    orig_closed_loop = screen(orig_lp, orig_inputs, "orig_plan")
    recal_closed_loop = screen(recal_lp, recal_inputs, "recal_plan")
    candidate_closed_loop = screen(alt_lp, candidate, "candidate")
    supply = {
        key: assay_cut_balance(cases[key]["setpoints"], inputs, basis)
        for key, inputs in (("orig_plan", orig_inputs), ("recal_plan", recal_inputs), ("candidate", candidate))
    }
    issues = _comparison_issues(recal_inputs, candidate, recal_closed_loop, candidate_closed_loop, supply)
    if orig_inputs.case_id in (decision_alt_inputs.case_id, candidate.case_id):
        issues.append("DUPLICATE_CASE_ID")

    # Use one evaluation order on the returned quantities. At a half-cent boundary,
    # mixing a solver objective with an independently summed value can invent a penny.
    plan = _cents(planning_margin(orig_inputs, orig_lp["setpoints"]))
    recal = _cents(planning_margin(recal_inputs, recal_lp["setpoints"]))
    common = _cents(planning_margin(candidate, alt_lp["setpoints"]))
    quoted = _cents(planning_margin(decision_alt_inputs, alt_lp["setpoints"]))
    outcome = plan + _cents(assumed_delta_usd_per_day) if assumed_delta_usd_per_day is not None else _cents(
        actual_realized_margin_usd_per_day
    )
    amounts = margin_bridge(plan, recal, common, quoted, outcome, comparable=not issues)
    order = ["orig_plan", "recal_plan"]
    if not issues:
        order.append("candidate_at_common_prices")
    assumed = assumed_delta_usd_per_day is not None
    order.append("assumed_outcome" if assumed else "supplied_synthetic_outcome")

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
        and all(cut["covered"] for cut in supply["recal_plan"].values())
        and recal_matches_wp1_yield
        and amounts["lp_calibration_effect"] != 0
    )

    return {
        "provenance_class": "ESTIMATED",
        "difference_provenance_class": "DERIVED",
        "schedule_recommended": False,
        "quote_basis": _quote_basis(
            candidate,
            decision_alt_inputs,
            alt_lp["setpoints"],
            dispatch_input_digest=alt_lp["input_digest"],
        ),
        "nominal_cut_yields": asdict(yields),
        "realized_margin_basis": "SCENARIO_ASSUMPTION" if assumed else "SYNTHETIC",
        "case_order": order,
        "comparison_status": "INCOMPARABLE" if issues else "MODEL_COMPARISON",
        "comparison_issues": issues,
        "pi_orig_plan_usd_per_day": plan / 100,
        "pi_recal_plan_usd_per_day": recal / 100,
        "pi_common_alt_usd_per_day": None if issues else common / 100,
        "pi_feasible_alt_usd_per_day": None,  # Requires a reconciled, executable schedule.
        "design_basis_sha256": hashlib.sha256(design_basis).hexdigest(),
        "cut_balance": supply,
        "pi_quoted_alt_usd_per_day": quoted / 100,
        "pi_actual_usd_per_day": None if assumed else outcome / 100,
        "assumed_outcome_usd_per_day": outcome / 100 if assumed else None,
        "decision_time_opportunity_usd_per_day": None,
        "candidate_closed_loop": candidate_closed_loop,
        "rate_changes": [
            {"rate": rate, "reference": getattr(recal_inputs, rate), "candidate": getattr(decision_alt_inputs, rate),
             "flow": qty, "quantity": alt_lp["setpoints"][qty],
             "sign": 1 if (rate, qty) in REVENUE else -1,
             "unit": "USD/t" if rate == "cost_h2_per_t" else "USD/bbl"}
            for rate, qty in VALUATION_TERMS
            if getattr(recal_inputs, rate) != getattr(decision_alt_inputs, rate)
        ],
        **{k + "_usd_per_day": None if v is None else v / 100 for k, v in amounts.items()},
        "wp1_hcu_ulsd_yield_vol": wp1_ulsd_yield,
        "orig_closed_loop": orig_closed_loop,
        "recal_closed_loop": recal_closed_loop,
        "po12b_nonzero_calibration_proven": po12b_world_truth_proven,
        "cases": cases,
    }
