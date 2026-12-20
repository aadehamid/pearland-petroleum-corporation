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
    _is_strict_utc_iso,
    compare_cutoff_views_byte_identical,
    d02_record_is_complete,
    effective_cap_at_execution,
    is_execution_window_open,
    is_feed_within_cap,
    pair_mass_residual_ok,
)


def _valid_d02() -> dict:
    return {
        "event_id": "EVT-1",
        "unit_id": "4B",
        "revision": "rev-42",
        "receipt_id": "RCP-1",
        "rate_before_bpd": 36000.0,
        "rate_after_bpd": 30000.0,
        "setpoint_bpd": 28500.0,
        "observed_value": 75.0,
        "quality": "Good",
        "sample_age_s": 15.0,
        "calibrated_range": [0.0, 110.0],
        "cap_reason": "DERATE",
        "destination": "TERM-01",
        "cumulative_accepted_mass_kg": 620.0,
        "work_order_id": "WO-1",
        "work_order_revision": "r1",
        "work_order_at_utc": "2026-06-15T08:25:00Z",
        "handover_ack_id": "ACK-1",
        "handover_ack_at_utc": "2026-06-15T08:14:00Z",
    }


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


def prop_feed_cap_rejects_nonfinite_boundary(choice: int) -> bool:
    """
    pre: 0 <= choice < 3
    post: __return__
    """
    bad = (float("nan"), float("inf"), float("-inf"))[choice]
    return is_feed_within_cap(bad, 30000.0) is False


def prop_effective_cap_speed_independent(observed_speed_pct: float) -> bool:
    """
    pre: math.isfinite(observed_speed_pct) and 0.0 <= observed_speed_pct <= 110.0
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


def prop_pair_mass_rejects_negative_loss(loss_kg: float) -> bool:
    """
    pre: math.isfinite(loss_kg) and -100.0 <= loss_kg <= 0.0
    post: __return__
    """
    if loss_kg < 0.0:
        return pair_mass_residual_ok(100.0, 100.0 - loss_kg, 0.0, loss_kg) is False
    return pair_mass_residual_ok(100.0, 100.0, 0.0, loss_kg) is True


def prop_pair_mass_conservation_boundary(choice: int) -> bool:
    """
    pre: 0 <= choice < 6
    post: __return__
    """
    # Finite boundary cases (not a symbolic proof) on exact Fraction pair_mass_residual_ok:
    # exact equality, inside/outside 1e-9 relative tolerance, tiny negative loss, and 1e308.
    d, c, td, ls, expected = (
        (1000.0, 900.0, 80.0, 20.0, True),
        (1000.0 + 2e-6, 900.0, 80.0, 20.0, True),
        (1000.0 + 2.0001e-6, 900.0, 80.0, 20.0, False),
        (1.0 + 2.0004e-9, 1.0, 0.0, 0.0, False),
        (100.0, 100.0, 0.0, -1e-13, False),
        (1e308, 1e308, 0.0, 0.0, True),
    )[choice]
    return pair_mass_residual_ok(d, c, td, ls) is expected


def prop_pair_mass_small_throughput_floor_boundary(choice: int) -> bool:
    """
    pre: 0 <= choice < 6
    post: __return__
    """
    # Finite boundary cases (not a symbolic proof) checking both sides of the exact 1e-9 kg floor
    # (note: float64 literal 0.25 + 1e-9 exceeds exact 0.25 + Fraction(1, 10**9)).
    d, c, td, ls, expected = (
        (0.25, 0.25, 0.0, 0.0, True),
        (0.25 + 1e-9, 0.25, 0.0, 0.0, False),
        (0.25 - 1e-9, 0.25, 0.0, 0.0, True),
        (0.25 + 1.0004e-9, 0.25, 0.0, 0.0, False),
        (0.501e-12, 334.499e-12, 334.499e-12, 333.499e-12, False),
        (0.499e-12, 333.501e-12, 333.501e-12, 332.501e-12, True),
    )[choice]
    return pair_mass_residual_ok(d, c, td, ls) is expected


def prop_d02_rejects_bad_utc_boundary(choice: int) -> bool:
    """
    pre: 0 <= choice < 6
    post: __return__
    """
    ts = (
        "2026-06-15T08:25:00Z",
        "not-a-date",
        "2026-06-15T08:25:00",
        "2026-06-15T08:25:00.1234567Z",
        "2026-02-30T08:25:00Z",
        "\u0662\u0660\u0662\u0666-\u0660\u0666-\u0661\u0665T\u0660\u0668:\u0662\u0665:\u0660\u0660Z",
    )[choice]
    rec = _valid_d02()
    rec["work_order_at_utc"] = ts
    return d02_record_is_complete(rec) == (choice == 0) and _is_strict_utc_iso(ts) == (choice == 0)


def prop_cutoff_view_noninterference_boundary(flag: bool) -> bool:
    """
    pre: type(flag) is bool
    post: __return__
    """
    other = b"view-0816" if flag else b"view-0817"
    return compare_cutoff_views_byte_identical(b"view-0816", other) == flag
