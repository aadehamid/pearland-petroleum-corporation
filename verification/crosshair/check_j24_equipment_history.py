"""CrossHair symbolic contract checks for J24 equipment history helpers (Issue #144, ADR-0090).

Each property isolates 1-2 symbolic arguments so CrossHair confirms every postcondition
within `--per_condition_timeout=30` (the two-unbounded-float `QF_FP` check
`prop_replacement_preserves_cumulative_hours` takes ~4.7 s locally, so 30 s prevents
CPU-contention flakes without weakening any assertion), with explicit non-vacuous
ValueError domain checks.

Run via:
    PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 \
        --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
        python -m crosshair check --report_all --per_condition_timeout=30 \
        verification.crosshair.check_j24_equipment_history

Zero counterexamples is not a formal proof; Z3, dReal4, Quint/Apalache, and Hypothesis remain
the primary verification tools under ADR-0050.
"""
from __future__ import annotations

import calendar
import math

from generators.equipment_history import (
    MAX_EXACT_INT,
    calendar_month_hours,
    classify_producer_write,
    compute_cleaned_rf,
    compute_post_replacement_hours,
    intervals_overlap,
)


def prop_calendar_month_hours_bounds(year: int, month: int) -> bool:
    """
    post: __return__
    """
    try:
        hours = calendar_month_hours(year, month)
    except ValueError:
        return (
            isinstance(year, bool)
            or isinstance(month, bool)
            or abs(year) > MAX_EXACT_INT
            or abs(month) > MAX_EXACT_INT
            or not (1 <= year <= 9999)
            or not (1 <= month <= 12)
        )
    if not (1 <= year <= 9999 and 1 <= month <= 12):
        return False
    return (
        hours in (672, 696, 720, 744)
        and hours == calendar.monthrange(year, month)[1] * 24
    )


def prop_clean_recovery_preserves_nonneg_rf(rf0: float) -> bool:
    """
    pre: -1.0 <= rf0 <= 10.0
    post: __return__
    """
    try:
        rf1 = compute_cleaned_rf(rf0, 0.75)
    except ValueError:
        return rf0 < 0.0
    if rf0 < 0.0 or not (0.0 <= rf1 <= rf0):
        return False
    return compute_cleaned_rf(rf0, 1.0) == 0.0


def prop_clean_recovery_rejects_invalid_recovery(recovery: float) -> bool:
    """
    pre: -2.0 <= recovery <= 3.0 and (recovery <= 0.0 or recovery > 1.0)
    post: __return__
    """
    for rf0 in (0.0024, 0.0):
        try:
            compute_cleaned_rf(rf0, recovery)
            return False
        except ValueError:
            pass
    return True


def prop_intervals_overlap_symmetric(s1: int, e1: int) -> bool:
    """
    post: __return__
    """
    try:
        o1 = intervals_overlap(s1, e1, 10, 20)
        o2 = intervals_overlap(10, 20, s1, e1)
    except ValueError:
        return abs(s1) > MAX_EXACT_INT or abs(e1) > MAX_EXACT_INT or e1 <= s1
    if e1 <= s1:
        return False
    if e1 == 10 or s1 == 20:
        return o1 is False and o2 is False
    return o1 == o2 and o1 == (s1 < 20 and 10 < e1)


def prop_replacement_preserves_cumulative_hours(prior_cum: float, dt_hours: float) -> bool:
    """
    post: __return__
    """
    try:
        camp_h, cum_h = compute_post_replacement_hours(prior_cum, dt_hours)
    except ValueError:
        if not math.isfinite(prior_cum) or not math.isfinite(dt_hours):
            return True
        if prior_cum < 0.0 or dt_hours < 0.0:
            return True
        total = prior_cum + dt_hours
        return not math.isfinite(total) or total < prior_cum or total < dt_hours
    if not (math.isfinite(prior_cum) and math.isfinite(dt_hours) and prior_cum >= 0.0 and dt_hours >= 0.0):
        return False
    return camp_h == 0.0 and math.isfinite(cum_h) and cum_h >= prior_cum and cum_h >= dt_hours


def prop_single_producer_conflict_rejected(same_producer: bool, same_payload: bool) -> bool:
    """
    post: __return__
    """
    result = classify_producer_write(same_producer, same_payload)
    if same_producer is True and same_payload is True:
        return result == "ACCEPT_IDEMPOTENT"
    return result == "REJECT_CONFLICT"
