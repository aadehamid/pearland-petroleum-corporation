"""CrossHair symbolic contract checks for J15 crude inlet reconciliation (PPC issue #136).

Each property isolates one or two symbolic arguments (with other parameters fixed at valid
nominal values) so CrossHair explores branches thoroughly within `--per_condition_timeout=10`.

Run via:
    PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 \
        --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
        python -m crosshair check --per_condition_timeout=10 verification.crosshair.check_j15_assay
"""
from __future__ import annotations

import math

from generators import crude_inlet_reconciliation as j15

_HOLDOUT_ID = "EQUINOR-OBSERVED-SOUTHERNGREENCANYON202508"
_VALID_TOKEN_CLASSES = frozenset(
    {
        "MISSING_EMPTY",
        "NOT_REPORTED_DASH",
        "NOT_AVAILABLE",
        "BELOW_REPORTING_LIMIT",
        "PRESENT_NUMERIC",
    }
)


def prop_validate_donor_transfer_bounds(donor_inlet_kg: float, transfer_kg: float) -> bool:
    """
    post: __return__
    """
    try:
        j15.validate_donor_transfer(donor_inlet_kg, transfer_kg)
    except ValueError:
        return True
    return (
        math.isfinite(donor_inlet_kg)
        and math.isfinite(transfer_kg)
        and donor_inlet_kg >= 0.0
        and 0.0 <= transfer_kg <= donor_inlet_kg
    )


def prop_reconcile_bulk_sulfur_delta_consistent(bulk_s_wt_frac: float, cut_s_wt_frac: float) -> bool:
    """
    post: __return__
    """
    try:
        res = j15.reconcile_bulk_sulfur_delta(bulk_s_wt_frac, cut_s_wt_frac, tol_wt_frac=1e-6)
    except ValueError:
        return True
    return (
        math.isfinite(bulk_s_wt_frac)
        and math.isfinite(cut_s_wt_frac)
        and 0.0 <= bulk_s_wt_frac <= 1.0
        and 0.0 <= cut_s_wt_frac <= 1.0
        and res["reconciled"] == (abs(cut_s_wt_frac - bulk_s_wt_frac) <= 1e-6)
        and res["bulk_vs_cuts_discrepancy"] == (not res["reconciled"])
    )


def prop_cut_element_wt_frac_in_unit_interval(s_frac: float) -> bool:
    """
    post: __return__
    """
    try:
        val = j15._cut_element_wt_frac({"s_wt_frac": s_frac}, "S")
    except ValueError:
        return True
    return math.isfinite(s_frac) and 0.0 <= s_frac <= 1.0 and val == s_frac


def prop_reconcile_cuts_rejects_out_of_range_cut_sulfur(s1: float) -> bool:
    """
    post: __return__
    """
    try:
        res = j15.reconcile_crude_inlet_vs_cuts(
            inlet_mass_kg=100.0,
            bulk_element_wt_frac={"S": 0.02},
            cut_rows=[
                {"cut_label": "A", "yield_wt_frac": 0.5, "s_wt_frac": s1},
                {"cut_label": "B", "yield_wt_frac": 0.5, "s_wt_frac": 0.02},
            ],
        )
    except ValueError:
        return True
    return (
        math.isfinite(s1)
        and 0.0 <= s1 <= 1.0
        and res["bulk_vs_cuts_discrepancy"] == (not res["reconciled"])
    )


def prop_reconcile_cuts_enforces_element_sum_le_one(c_frac: float) -> bool:
    """
    post: __return__
    """
    h_frac = 0.5
    try:
        j15.reconcile_crude_inlet_vs_cuts(
            inlet_mass_kg=100.0,
            bulk_element_wt_frac={"C": c_frac, "H": h_frac},
            cut_rows=[
                {"cut_label": "A", "yield_wt_frac": 1.0, "c_wt_frac": c_frac, "h_wt_frac": h_frac},
            ],
        )
    except ValueError:
        return True
    return math.isfinite(c_frac) and 0.0 <= c_frac <= 1.0 and (c_frac + h_frac) <= 1.0 + 1e-12


def prop_compute_weighted_coverage_pct_bounded(total_yield: float, covered_yield: float) -> bool:
    """
    post: __return__
    """
    try:
        pct = j15.compute_weighted_coverage_pct(total_yield, covered_yield)
    except ValueError:
        return True
    return (
        math.isfinite(total_yield)
        and total_yield > 0.0
        and math.isfinite(covered_yield)
        and 0.0 <= covered_yield <= total_yield
        and math.isfinite(pct)
        and 0.0 <= pct <= 100.0
    )


def prop_transfer_donor_mass_conserves_sulfur(donor_mass_kg: float, transfer_kg: float) -> bool:
    """
    post: __return__
    """
    if not (math.isfinite(donor_mass_kg) and 0.0 <= donor_mass_kg <= 1e9):
        return True
    sulfur_kg = 0.02 * donor_mass_kg
    try:
        res = j15.transfer_donor_mass_and_elements(donor_mass_kg, {"S": sulfur_kg}, transfer_kg)
    except ValueError:
        return True
    moved_s = res["transferred_elements_kg"]["S"]
    rem_s = res["remaining_donor_elements_kg"]["S"]
    return (
        0.0 <= transfer_kg <= donor_mass_kg
        and res["remaining_donor_inlet_limit_kg"] == donor_mass_kg - transfer_kg
        and math.isfinite(moved_s)
        and math.isfinite(rem_s)
        and moved_s >= 0.0
        and rem_s >= 0.0
        and abs((moved_s + rem_s) - sulfur_kg) <= 1e-9 * max(1.0, sulfur_kg)
    )


def prop_transfer_donor_zero_mass_rejects_positive_sulfur(s_kg: float) -> bool:
    """
    post: __return__
    """
    try:
        j15.transfer_donor_mass_and_elements(0.0, {"S": s_kg}, 0.0)
    except ValueError:
        return True
    return math.isfinite(s_kg) and s_kg == 0.0


def prop_transfer_donor_small_mass_rejects_excess_sulfur(s_kg: float) -> bool:
    """
    post: __return__
    """
    mass = 1e-12
    try:
        j15.transfer_donor_mass_and_elements(mass, {"S": s_kg}, mass)
    except ValueError:
        return True
    return math.isfinite(s_kg) and 0.0 <= s_kg <= mass * (1.0 + 1e-9)


def prop_transfer_donor_inlet_limit_decremented(transfer_kg: float, limit_kg: float) -> bool:
    """
    post: __return__
    """
    try:
        res = j15.transfer_donor_mass_and_elements(
            1_000_000.0,
            {"S": 20_000.0},
            transfer_kg,
            donor_inlet_limit_kg=limit_kg,
        )
    except ValueError:
        return True
    return (
        math.isfinite(limit_kg)
        and math.isfinite(transfer_kg)
        and 0.0 <= transfer_kg <= limit_kg
        and transfer_kg <= 1_000_000.0
        and res["remaining_donor_inlet_limit_kg"] == limit_kg - transfer_kg
        and res["remaining_donor_inlet_limit_kg"] >= 0.0
    )


def prop_transfer_donor_sg_60_60_uses_eq01_water_density(transfer_kg: float, sg_60_60: float) -> bool:
    """
    post: __return__
    """
    try:
        res = j15.transfer_donor_mass_and_elements(
            1_000_000.0,
            {"S": 20_000.0},
            transfer_kg,
            donor_sg_60_60=sg_60_60,
        )
    except ValueError:
        return True
    vol = res["transfer_volume_m3"]
    return (
        math.isfinite(sg_60_60)
        and sg_60_60 > 0.0
        and vol is not None
        and math.isfinite(vol)
        and vol >= 0.0
        and vol == transfer_kg / (sg_60_60 * 999.016)
    )


def prop_holdout_guard_symbolic_str_id(candidate: str) -> bool:
    """
    post: __return__
    """
    try:
        j15.assert_no_holdout_in_calibration([candidate], {_HOLDOUT_ID})
    except ValueError:
        return candidate.strip() == "" or candidate.strip().casefold() == _HOLDOUT_ID.casefold()
    return candidate.strip() != "" and candidate.strip().casefold() != _HOLDOUT_ID.casefold()


def prop_holdout_guard_blocks_case_variants(variant: int) -> bool:
    """
    pre: 0 <= variant <= 3
    post: __return__
    """
    candidates = (
        _HOLDOUT_ID,
        _HOLDOUT_ID.lower(),
        f" {_HOLDOUT_ID.title()} ",
        "EQUINOR-OBSERVED-MARS202503",
    )
    should_reject = variant < 3
    try:
        j15.assert_no_holdout_in_calibration([candidates[variant]], {_HOLDOUT_ID})
    except ValueError:
        return should_reject
    return not should_reject


def prop_holdout_guard_symbolic_split_role(split_role: str) -> bool:
    """
    post: __return__
    """
    try:
        j15.assert_no_holdout_in_calibration(
            [{"assay_id": "EQUINOR-OBSERVED-MARS202503", "split_role": split_role}],
            {_HOLDOUT_ID},
        )
    except ValueError:
        return split_role.strip().upper() != "CALIBRATION"
    return split_role.strip().upper() == "CALIBRATION"


def prop_holdout_guard_rejects_bad_roles(choice: int) -> bool:
    """
    pre: 0 <= choice <= 5
    post: __return__
    """
    roles = ("CALIBRATION", "calibration", "HOLD_OUT", "HOLD-OUT", "TEST", "VALIDATION")
    should_accept = choice < 2
    try:
        j15.assert_no_holdout_in_calibration(
            [{"assay_id": "EQUINOR-OBSERVED-MARS202503", "split_role": roles[choice]}],
            {_HOLDOUT_ID},
        )
    except ValueError:
        return not should_accept
    return should_accept


def prop_classify_missing_token_symbolic_str(raw: str) -> bool:
    """
    post: __return__
    """
    try:
        cls = j15.classify_missing_token(raw)
    except ValueError:
        return True
    stripped = raw.strip()
    if stripped == "":
        return cls == "MISSING_EMPTY"
    if stripped == "-":
        return cls == "NOT_REPORTED_DASH"
    if stripped.upper() == "N/A":
        return cls == "NOT_AVAILABLE"
    if cls == "BELOW_REPORTING_LIMIT":
        lim = j15._parse_reporting_limit(raw)
        return lim is not None and math.isfinite(lim)
    return cls in _VALID_TOKEN_CLASSES
