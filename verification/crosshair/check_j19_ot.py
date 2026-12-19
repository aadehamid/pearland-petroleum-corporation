"""CrossHair symbolic contract checks for J19 OT safety, alarm, historian, and diff modules.

Each property keeps one or two symbolic arguments so CrossHair explores branches thoroughly
within `--per_condition_timeout=10`.

Run via:
    PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 \
        --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
        python -m crosshair check --per_condition_timeout=10 verification.crosshair.check_j19_ot
"""
from __future__ import annotations

import math

from ot.alarm_manager import AlarmConfig
from ot.j19_diff import classify_series_differences
from ot.sdt_historian import HistorianSample, QUALITY_BAD, QUALITY_GOOD, reconstruct_linear
from ot.sis_safety import evaluate_2oo3_vote


def prop_2oo3_monotonic_and_truth_table(v_bits: int, b_bits: int) -> bool:
    """
    pre: 0 <= v_bits <= 7 and 0 <= b_bits <= 7
    post: __return__
    """
    v = (bool(v_bits & 1), bool(v_bits & 2), bool(v_bits & 4))
    b = (bool(b_bits & 1), bool(b_bits & 2), bool(b_bits & 4))
    trip, mode = evaluate_2oo3_vote(v, b)

    bad_count = sum(1 for x in b if x)
    healthy_viol = sum(1 for vi, bi in zip(v, b) if (not bi) and vi)

    if bad_count >= 2:
        if not (trip and mode == "FAIL_SAFE_2BAD"):
            return False
    elif bad_count == 1:
        if not (trip == (healthy_viol >= 1) and mode == "1oo2_DEGRADED"):
            return False
    else:
        if not (trip == (healthy_viol >= 2) and mode == "2oo3"):
            return False

    # Monotonicity: adding a violation or marking a channel bad must never clear a trip.
    if trip:
        for i in range(3):
            v_more = tuple(True if j == i else v[j] for j in range(3))
            b_more = tuple(True if j == i else b[j] for j in range(3))
            if not evaluate_2oo3_vote(v_more, b)[0]:
                return False
            if not evaluate_2oo3_vote(v, b_more)[0]:
                return False
    return True


def prop_alarm_hi_never_violated_and_cleared(value: float, deadband: float) -> bool:
    """
    pre: math.isfinite(value) and math.isfinite(deadband) and 0.0 <= deadband <= 1000.0
    post: __return__
    """
    try:
        cfg = AlarmConfig("ALM-CH-HI", "T", "EQ", "HI", 100.0, "LOW", deadband, 0, 0, "C1")
    except ValueError:
        return True
    return not (cfg.is_violated(value) and cfg.is_cleared(value))


def prop_alarm_lo_never_violated_and_cleared(value: float, deadband: float) -> bool:
    """
    pre: math.isfinite(value) and math.isfinite(deadband) and 0.0 <= deadband <= 1000.0
    post: __return__
    """
    try:
        cfg = AlarmConfig("ALM-CH-LO", "T", "EQ", "LO", 100.0, "LOW", deadband, 0, 0, "C1")
    except ValueError:
        return True
    return not (cfg.is_violated(value) and cfg.is_cleared(value))


def prop_alarm_clear_threshold_finite(setpoint: float, deadband: float) -> bool:
    """
    pre: math.isfinite(setpoint) and math.isfinite(deadband) and deadband >= 0.0
    post: __return__
    """
    for direction in ("HI", "LO"):
        try:
            cfg = AlarmConfig("ALM-CH-FIN", "T", "EQ", direction, setpoint, "LOW", deadband, 0, 0, "C1")
        except ValueError:
            continue
        clear = (cfg.setpoint - cfg.deadband) if direction == "HI" else (cfg.setpoint + cfg.deadband)
        if not math.isfinite(clear):
            return False
    return True


def prop_reconstruct_linear_rejects_decreasing_query(t1: float, t2: float) -> bool:
    """
    pre: math.isfinite(t1) and math.isfinite(t2) and t2 < t1
    post: __return__
    """
    archived = [
        HistorianSample("T", 0.0, 10.0, QUALITY_GOOD),
        HistorianSample("T", 60.0, 20.0, QUALITY_GOOD),
        HistorianSample("T", 120.0, 30.0, QUALITY_GOOD),
    ]
    try:
        reconstruct_linear(archived, [t1, t2])
    except ValueError:
        return True
    return False


def prop_reconstruct_linear_same_quality_bounded(y1: float, y2: float) -> bool:
    """
    pre: math.isfinite(y1) and math.isfinite(y2) and -1000.0 <= y1 <= 1000.0 and -1000.0 <= y2 <= 1000.0
    post: __return__
    """
    archived = [
        HistorianSample("T", 0.0, y1, QUALITY_GOOD),
        HistorianSample("T", 100.0, y2, QUALITY_GOOD),
    ]
    vals = reconstruct_linear(archived, [0.0, 50.0, 100.0])
    lo = min(y1, y2) - 1e-9
    hi = max(y1, y2) + 1e-9
    return all(math.isfinite(v) and lo <= v <= hi for v in vals)


def prop_j19_diff_identical_is_empty(y0: float, y1: float) -> bool:
    """
    pre: math.isfinite(y0) and math.isfinite(y1) and -1000.0 <= y0 <= 1000.0 and -1000.0 <= y1 <= 1000.0
    post: __return__
    """
    series = [
        HistorianSample("T", 0.0, y0, QUALITY_GOOD),
        HistorianSample("T", 60.0, y1, QUALITY_GOOD),
    ]
    diff = classify_series_differences(series, series)
    return all(len(bucket) == 0 for bucket in diff.values())


def prop_j19_diff_dropped_quality_transition_caught(mid_val: float) -> bool:
    """
    pre: math.isfinite(mid_val) and -1000.0 <= mid_val <= 1000.0
    post: __return__
    """
    raw = [
        HistorianSample("T", 0.0, 10.0, QUALITY_GOOD),
        HistorianSample("T", 60.0, mid_val, QUALITY_BAD),
        HistorianSample("T", 120.0, 20.0, QUALITY_GOOD),
    ]
    observed = [raw[0], raw[2]]
    diff = classify_series_differences(raw, observed)
    return len(diff["missing_quality_transitions"]) >= 1


def prop_j19_diff_reordered_caught(t_gap: float) -> bool:
    """
    pre: math.isfinite(t_gap) and 0.0 < t_gap <= 1000.0
    post: __return__
    """
    raw = [
        HistorianSample("T", 0.0, 10.0, QUALITY_GOOD),
        HistorianSample("T", t_gap, 20.0, QUALITY_GOOD),
    ]
    observed = [raw[1], raw[0]]
    diff = classify_series_differences(raw, observed)
    return len(diff["reordered_samples"]) >= 1
