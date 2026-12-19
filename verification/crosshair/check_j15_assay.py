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
        res["reconciled"] == (abs(cut_s_wt_frac - bulk_s_wt_frac) <= 1e-6)
        and res["bulk_vs_cuts_discrepancy"] == (not res["reconciled"])
    )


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
        and math.isfinite(moved_s)
        and math.isfinite(rem_s)
        and moved_s >= 0.0
        and rem_s >= 0.0
        and abs((moved_s + rem_s) - sulfur_kg) <= 1e-9 * max(1.0, sulfur_kg)
    )


def prop_classify_missing_token_known_sentinels(choice: int) -> bool:
    """
    pre: 0 <= choice <= 4
    post: __return__
    """
    tokens = ("<0.1", "-", "N/A", "", None)
    expected = (
        "BELOW_REPORTING_LIMIT",
        "NOT_REPORTED_DASH",
        "NOT_AVAILABLE",
        "MISSING_EMPTY",
        "MISSING_EMPTY",
    )
    return j15.classify_missing_token(tokens[choice]) == expected[choice]


def prop_holdout_guard_blocks_holdout_id(is_holdout: bool) -> bool:
    """
    post: __return__
    """
    holdout_id = "EQUINOR-OBSERVED-SOUTHERNGREENCANYON202508"
    candidate = holdout_id if is_holdout else "EQUINOR-OBSERVED-MARS202503"
    try:
        j15.assert_no_holdout_in_calibration([candidate], {holdout_id})
    except ValueError:
        return is_holdout
    return not is_holdout
