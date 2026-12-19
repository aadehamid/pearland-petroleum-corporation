"""CrossHair symbolic contract checks for J14 time-grid stability (ADR-0090).

Every property isolates 1-2 symbolic arguments in pure Python (no numpy, hashlib,
or sqlite3) so every check reports `Confirmed over all paths.` quickly within
`--per_condition_timeout=10`.

Run via:
    PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 \
        --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
        python -m crosshair check --report_all --per_condition_timeout=10 \
        verification.crosshair.check_j14_time_grid
"""
from __future__ import annotations

import math

from generators.time_grid_integrator import (
    BlockLatch,
    check_grid_parity,
    integrate_linear_ramp_segment,
    solve_earliest_quadratic_crossing,
)


def prop_quadratic_root_bounds_cases(case_idx: int) -> bool:
    """
    pre: 0 <= case_idx < 8
    post: __return__
    """
    cases = (
        (500.0, 600.0, 0.0, 5.0, 60.0),          # linear interior root
        (500.0, 600.0, 0.0, 0.0, 60.0),          # zero rate, no root
        (500.0, 600.0, 0.0, -5.0, 60.0),         # linear past root (negative t)
        (16.0, 0.0, 2.0, -10.0, 10.0),           # two positive roots (earliest=2)
        (0.0, 100.0, -2.0, 20.0, 20.0),          # exact tangent double root (t=10)
        (0.0, 100.0, -1.0, 5.0, 20.0),           # negative discriminant, no root
        (1e300, -1e300, 1e300, -2e300, 10.0),    # overflow-safe scaled solve
        (1000.0, 1000.0, 0.5, -5.0, 60.0),       # start on bound, second root
    )
    m0, bound, a, b, dt_s = cases[case_idx]
    t = solve_earliest_quadratic_crossing(m0=m0, bound=bound, a=a, b=b, dt_s=dt_s)
    if t is None:
        return True
    return math.isfinite(t) and 0.0 < t <= dt_s


def prop_quadratic_root_starting_on_bound(b: float) -> bool:
    """
    pre: math.isfinite(b) and -20.0 <= b <= 20.0
    post: __return__
    """
    # Starting exactly on the bound must never return t == 0.0.
    t = solve_earliest_quadratic_crossing(m0=1000.0, bound=1000.0, a=0.5, b=b, dt_s=60.0)
    if t is None:
        return True
    return math.isfinite(t) and 0.0 < t <= 60.0


def prop_segment_zero_bound_overshoot(rule_idx: int) -> bool:
    """
    pre: 0 <= rule_idx < 3
    post: __return__
    """
    rule = ("throttle", "divert", "block")[rule_idx]
    for opening in (100.0, 500.0, 950.0, 1000.0):
        res_hi = integrate_linear_ramp_segment(
            opening_kg=opening,
            min_kg=0.0,
            max_kg=1000.0,
            in0=20.0,
            in_slope=-0.5,
            out0=2.0,
            out_slope=0.3,
            loss0=0.5,
            loss_slope=0.0,
            dt_s=40.0,
            rule=rule,
        )
        if not (0.0 <= res_hi["closing_kg"] <= 1000.0):
            return False
        res_lo = integrate_linear_ramp_segment(
            opening_kg=opening,
            min_kg=0.0,
            max_kg=1000.0,
            in0=1.0,
            in_slope=0.4,
            out0=18.0,
            out_slope=-0.3,
            loss0=0.5,
            loss_slope=0.0,
            dt_s=40.0,
            rule=rule,
        )
        if not (0.0 <= res_lo["closing_kg"] <= 1000.0):
            return False
    return True


def prop_segment_four_disposition_conservation(rule_idx: int) -> bool:
    """
    pre: 0 <= rule_idx < 3
    post: __return__
    """
    rule = ("throttle", "divert", "block")[rule_idx]
    res = integrate_linear_ramp_segment(
        opening_kg=900.0,
        min_kg=0.0,
        max_kg=1000.0,
        in0=15.0,
        in_slope=-0.2,
        out0=3.0,
        out_slope=0.1,
        loss0=0.5,
        loss_slope=0.0,
        dt_s=40.0,
        rule=rule,
    )
    disp_sum = (
        res["accepted_kg"]
        + res["throttled_or_deferred_kg"]
        + res["diverted_kg"]
        + res["blocked_kg"]
    )
    out_sum = res["accepted_outflow_kg"] + res["unaccepted_outflow_kg"]
    nonneg = (
        res["accepted_kg"] >= 0.0
        and res["throttled_or_deferred_kg"] >= 0.0
        and res["diverted_kg"] >= 0.0
        and res["blocked_kg"] >= 0.0
        and res["accepted_outflow_kg"] >= 0.0
        and res["unaccepted_outflow_kg"] >= 0.0
        and res["loss_kg"] >= 0.0
    )
    return (
        nonneg
        and abs(disp_sum - res["requested_inflow_kg"]) <= 1e-9
        and abs(out_sum - res["requested_outflow_kg"]) <= 1e-9
        and abs(res["mass_residual_kg"]) <= 1e-9
    )


def _check_subdivision_at(split_s: float) -> bool:
    p1 = integrate_linear_ramp_segment(
        opening_kg=950.0,
        min_kg=0.0,
        max_kg=1000.0,
        in0=10.0,
        in_slope=0.0,
        out0=5.0,
        out_slope=0.0,
        loss0=0.0,
        loss_slope=0.0,
        dt_s=split_s,
        rule="block",
        t_offset_s=0.0,
        block_expires_at_s=60.0,
        tank_id="TK-1",
    )
    if p1["active_block"] is None:
        return False
    p2 = integrate_linear_ramp_segment(
        opening_kg=p1["closing_kg"],
        min_kg=0.0,
        max_kg=1000.0,
        in0=10.0,
        in_slope=0.0,
        out0=5.0,
        out_slope=0.0,
        loss0=0.0,
        loss_slope=0.0,
        dt_s=60.0 - split_s,
        rule="block",
        active_block=p1["active_block"],
        t_offset_s=split_s,
        block_expires_at_s=60.0,
        tank_id="TK-1",
    )
    # Whole [0, 60] exact closed form: hits MAX at t=10, drains 50s at 5 kg/s -> closing=750, blocked=500.
    return (
        p2["active_block"] is None
        and p2["accepted_kg"] == 0.0
        and abs(p1["closing_kg"] - (1000.0 - 5.0 * (split_s - 10.0))) <= 1e-9
        and abs(p2["closing_kg"] - 750.0) <= 1e-9
        and abs((p1["blocked_kg"] + p2["blocked_kg"]) - 500.0) <= 1e-9
    )


def prop_block_latch_persists_across_subdivision(split_idx: int) -> bool:
    """
    pre: 0 <= split_idx < 3
    post: __return__
    """
    if split_idx == 0:
        return _check_subdivision_at(15.0)
    if split_idx == 1:
        return _check_subdivision_at(30.0)
    return _check_subdivision_at(45.0)


def prop_block_latch_refuses_early_release(t_probe: float) -> bool:
    """
    pre: math.isfinite(t_probe) and 10.0 <= t_probe < 60.0
    post: __return__
    """
    latch = BlockLatch(bound="MAX", rule="block", latched_at_s=10.0, expires_at_s=60.0, tank_id="TK-1")
    return latch.is_active_at(t_probe)


def prop_grid_parity_rejects_tank_drift(cand_val: float) -> bool:
    """
    pre: math.isfinite(cand_val) and 0.9 <= cand_val <= 1.1
    post: __return__
    """
    ref = {
        "start_utc": "2026-06-15T11:00:00+00:00",
        "end_utc": "2026-06-16T11:00:00+00:00",
        "tank_totals": {"TK-1": 1.0},
    }
    cand = {
        "start_utc": "2026-06-15T11:00:00+00:00",
        "end_utc": "2026-06-16T11:00:00+00:00",
        "tank_totals": {"TK-1": cand_val},
    }
    res = check_grid_parity({"60s": ref, "1s": cand})
    return res["ok"] == (abs(cand_val - 1.0) <= 1e-9)


def prop_grid_parity_rejects_nonlinear_drift(cand_rvp: float) -> bool:
    """
    pre: math.isfinite(cand_rvp) and 0.9 <= cand_rvp <= 1.1
    post: __return__
    """
    ref = {
        "start_utc": "2026-06-15T11:00:00+00:00",
        "end_utc": "2026-06-16T11:00:00+00:00",
        "tank_totals": {"TK-1": 1.0},
        "nonlinear_outputs": {"rvp": 1.0},
    }
    cand = {
        "start_utc": "2026-06-15T11:00:00+00:00",
        "end_utc": "2026-06-16T11:00:00+00:00",
        "tank_totals": {"TK-1": 1.0},
        "nonlinear_outputs": {"rvp": cand_rvp},
    }
    res = check_grid_parity({"60s": ref, "1s": cand})
    return res["ok"] == (abs(cand_rvp - 1.0) <= 1e-4)


def prop_grid_parity_rejects_crossing_drift(cand_t: float) -> bool:
    """
    pre: math.isfinite(cand_t) and 9.0 <= cand_t <= 11.0
    post: __return__
    """
    ref = {
        "start_utc": "2026-06-15T11:00:00+00:00",
        "end_utc": "2026-06-16T11:00:00+00:00",
        "tank_totals": {"TK-1": 1.0},
        "crossing_times_s": [10.0],
    }
    cand = {
        "start_utc": "2026-06-15T11:00:00+00:00",
        "end_utc": "2026-06-16T11:00:00+00:00",
        "tank_totals": {"TK-1": 1.0},
        "crossing_times_s": [cand_t],
    }
    res = check_grid_parity({"60s": ref, "1s": cand})
    return res["ok"] == (abs(cand_t - 10.0) <= 1e-6)


def prop_grid_parity_rejects_decision_flip(dec_idx: int) -> bool:
    """
    pre: 0 <= dec_idx < 3
    post: __return__
    """
    cand_dec = ("HOLD", "BLOCK", True)[dec_idx]
    ref = {
        "start_utc": "2026-06-15T11:00:00+00:00",
        "end_utc": "2026-06-16T11:00:00+00:00",
        "tank_totals": {"TK-1": 1.0},
        "nonlinear_outputs": {"rvp": 6.25},
        "crossing_times_s": [10.0],
        "decisions": ["HOLD"],
    }
    cand = {
        "start_utc": "2026-06-15T11:00:00+00:00",
        "end_utc": "2026-06-16T11:00:00+00:00",
        "tank_totals": {"TK-1": 1.0},
        "nonlinear_outputs": {"rvp": 6.25},
        "crossing_times_s": [10.0],
        "decisions": [cand_dec],
    }
    res = check_grid_parity({"60s": ref, "1s": cand})
    return res["ok"] == (cand_dec == "HOLD") and res["decision_flips"] == (0 if cand_dec == "HOLD" else 1)
