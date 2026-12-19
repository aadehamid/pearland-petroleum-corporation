"""CrossHair symbolic contract checks for J17 Scenario A trace helpers (ADR-0090).

Run via:
    PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 \
        --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
        python -m crosshair check --per_condition_timeout=10 --report_all \
        verification.crosshair.check_j17_trace
"""
from __future__ import annotations

import math

from evaluations.j17_scenario_a_trace import (
    compare_cutoff_views_byte_identical,
    effective_cap_at_execution,
    is_execution_window_open,
    is_feed_within_cap,
    pair_mass_residual_ok,
)


def prop_execution_window_half_open(now_us: int) -> bool:
    """
    pre: 0 <= now_us <= 300
    post: __return__
    """
    return is_execution_window_open(100, now_us, 200) == (100 <= now_us < 200)


def prop_execution_window_rejects_inverted_bounds(auth_us: int) -> bool:
    """
    pre: 150 <= auth_us <= 250
    post: __return__
    """
    return is_execution_window_open(auth_us, 180, 150) is False


def prop_feed_cap_strict_rejection(requested_bpd: float) -> bool:
    """
    pre: math.isfinite(requested_bpd) and -10.0 <= requested_bpd <= 40000.0
    post: __return__
    """
    return is_feed_within_cap(requested_bpd, 30000.0) == (0.0 <= requested_bpd <= 30000.0)


def prop_effective_cap_speed_independent(observed_speed_pct: float) -> bool:
    """
    pre: math.isfinite(observed_speed_pct) and 0.0 <= observed_speed_pct <= 120.0
    post: __return__
    """
    return effective_cap_at_execution(observed_speed_pct, 30000.0, 40000.0, 35000.0) == 30000.0


def prop_effective_cap_tightening_monotonic(tight_cap: float) -> bool:
    """
    pre: math.isfinite(tight_cap) and 0.0 <= tight_cap <= 40000.0
    post: __return__
    """
    base = effective_cap_at_execution(75.0, 30000.0, 40000.0, 35000.0)
    tight = effective_cap_at_execution(75.0, 30000.0, tight_cap, 35000.0)
    return tight <= base


def prop_pair_mass_conservation(debit_kg: float) -> bool:
    """
    pre: math.isfinite(debit_kg) and 990.0 <= debit_kg <= 1010.0
    post: __return__
    """
    # credit + transit_delta + loss == 1000.0; throughput = debit + 1000.0
    if debit_kg == 1000.0:
        return pair_mass_residual_ok(debit_kg, 900.0, 80.0, 20.0) is True
    if debit_kg <= 999.9 or debit_kg >= 1000.1:
        return pair_mass_residual_ok(debit_kg, 900.0, 80.0, 20.0) is False
    rhs = 900.0 + 80.0 + 20.0
    tol = 1e-9 * (debit_kg + rhs)
    return pair_mass_residual_ok(debit_kg, 900.0, 80.0, 20.0) == (abs(debit_kg - rhs) <= tol)


def prop_cutoff_view_noninterference(flag: bool) -> bool:
    """
    pre: type(flag) is bool
    post: __return__
    """
    other = b"view-0816" if flag else b"view-0817"
    return compare_cutoff_views_byte_identical(b"view-0816", other) == flag
