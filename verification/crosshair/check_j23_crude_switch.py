"""CrossHair symbolic contract checks for J23 crude-switch mixture guards (ADR-0090).

Pure Python only, zero runtime dependency additions, 1-2 symbolic arguments per property, and
fail-closed domain checks on every `ValueError` path (no vacuous `except ValueError: return True`).

Run via:
    PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 \
        --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
        python -m crosshair check --report_all --per_condition_timeout=10 \
        verification.crosshair.check_j23_crude_switch
"""
from __future__ import annotations

import math

from generators import crude_switch_mixture as csm

# Fixed normalized 7-cut yields (Mars/Bakken 50/50 derived blend and Equinor SGC observed)
_FROM_CUTS: tuple[float, ...] = (
    0.025,
    0.130,
    0.200,
    0.105,
    0.200,
    0.195,
    0.145,
)
_TO_CUTS: tuple[float, ...] = (
    0.015,
    0.065,
    0.115,
    0.075,
    0.190,
    0.235,
    0.305,
)
_CSTR_R_1_45: float = -math.expm1(-1.0 / 45.0) / (1.0 / 45.0)


def prop_outlet_fraction_bounded(f_prev: float, alpha: float) -> bool:
    """
    post: __return__
    """
    try:
        f_out = csm.cstr_outlet_fraction_step(f_prev, alpha, dt_min=1.0, tau_min=45.0)
    except ValueError:
        return (
            not math.isfinite(f_prev)
            or not math.isfinite(alpha)
            or f_prev < 0.0
            or f_prev > 1.0
            or alpha < 0.0
            or alpha > 1.0
        )
    if not (math.isfinite(f_prev) and math.isfinite(alpha) and 0.0 <= f_prev <= 1.0 and 0.0 <= alpha <= 1.0):
        return False
    expected = (1.0 - _CSTR_R_1_45) * alpha + _CSTR_R_1_45 * f_prev
    if not (math.isfinite(f_out) and 0.0 <= f_out <= 1.0):
        return False
    if abs(f_out - expected) > 1e-15:
        return False
    lo = min(f_prev, alpha)
    hi = max(f_prev, alpha)
    if abs(f_prev - alpha) > 1e-9:
        return lo <= f_out <= hi and f_out != alpha and f_out != f_prev
    return lo <= f_out <= hi


def prop_blend_cut_weights_conserved(f_to: float) -> bool:
    """
    post: __return__
    """
    try:
        blended = csm.blend_cut_yields(_FROM_CUTS, _TO_CUTS, f_to)
    except ValueError:
        return not math.isfinite(f_to) or f_to < 0.0 or f_to > 1.0
    if not (math.isfinite(f_to) and 0.0 <= f_to <= 1.0):
        return False
    if len(blended) != 7:
        return False
    if f_to == 0.0 and blended != _FROM_CUTS:
        return False
    if f_to == 1.0 and blended != _TO_CUTS:
        return False
    one_minus_f = 1.0 - f_to
    for i in range(7):
        y = blended[i]
        if not math.isfinite(y) or y < 0.0 or y > 1.0:
            return False
        expected_y = one_minus_f * _FROM_CUTS[i] + f_to * _TO_CUTS[i]
        if abs(y - expected_y) > 1e-15:
            return False
    return abs(sum(blended) - 1.0) <= 1e-12


def prop_outlet_consistency_catches_delta(delta: float) -> bool:
    """
    post: __return__
    """
    if not math.isfinite(delta):
        actual = delta
    else:
        actual = 0.5 + delta
    res = csm.check_outlet_mixture_consistent(
        {"f_to_out": 0.5},
        [{"consumer": "CDU-100", "f_to_out": actual}],
        rel_tol=1e-9,
    )
    if not math.isfinite(actual):
        return res["passed"] is False
    if actual < 0.0 or actual > 1.0:
        return res["passed"] is False
    expected_ok = abs(actual - 0.5) <= 1e-9 * 0.5
    return res["passed"] == expected_ok


def prop_flash_mode_extrapolation_flagged(t_k: float, p_pa: float) -> bool:
    """
    post: __return__
    """
    try:
        decision = csm.select_flash_mode(t_k, p_pa)
    except ValueError:
        return (
            not math.isfinite(t_k)
            or t_k <= 0.0
            or not math.isfinite(p_pa)
            or p_pa <= 0.0
        )
    if not (math.isfinite(t_k) and t_k > 0.0 and math.isfinite(p_pa) and p_pa > 0.0):
        return False
    extrap = t_k < 360.0 or t_k > 640.0 or p_pa < 1.0e5 or p_pa > 25.0e5
    expected_mode = "DIRECT_FLASH" if extrap else "TABULATED_LOOKUP"
    return (
        decision["extrapolated"] is extrap
        and decision["use_direct_flash"] is extrap
        and decision["mode"] == expected_mode
    )


def prop_flash_mode_boundary_uses_direct(distance: float) -> bool:
    """
    post: __return__
    """
    try:
        decision = csm.select_flash_mode(560.0, 12.0e5, phase_distance=distance, boundary_margin=0.05)
    except ValueError:
        return not math.isfinite(distance) or distance < 0.0
    if not math.isfinite(distance) or distance < 0.0:
        return False
    if distance <= 0.05:
        return (
            decision["near_phase_boundary"] is True
            and decision["use_direct_flash"] is True
            and decision["mode"] == "DIRECT_FLASH"
        )
    return (
        decision["near_phase_boundary"] is False
        and decision["use_direct_flash"] is False
        and decision["mode"] == "TABULATED_LOOKUP"
    )


def prop_po19_age_bound_refusal(switch_age: int) -> bool:
    """
    post: __return__
    """
    ok_lined = csm.check_po19_switch_age_bound("LINED_UP", switch_age)
    ok_overlap = csm.check_po19_switch_age_bound("OVERLAP_OPEN", switch_age)
    ok_idle = csm.check_po19_switch_age_bound("IDLE", switch_age)
    ok_complete = csm.check_po19_switch_age_bound("COMPLETE", switch_age)
    ok_aborted = csm.check_po19_switch_age_bound("ABORTED", switch_age)
    if switch_age == 4:
        return (
            ok_lined is False
            and ok_overlap is False
            and ok_idle is False
            and ok_complete is True
            and ok_aborted is True
        )
    if switch_age > 4:
        return (
            ok_lined is False
            and ok_overlap is False
            and ok_idle is False
            and ok_complete is False
            and ok_aborted is False
        )
    return (
        ok_lined == (0 <= switch_age <= 2)
        and ok_overlap == (0 <= switch_age <= 3)
        and ok_idle == (0 <= switch_age <= 3)
        and ok_complete == (0 <= switch_age <= 3)
        and ok_aborted == (0 <= switch_age <= 3)
    )


def prop_labelled_diff_catches_swap(swap_edges: bool) -> bool:
    """
    post: __return__
    """
    expected = {
        ("S1", "line_up_switch_1_to_2"): ("OK", "S_LINED_12"),
        ("S2", "line_up_switch_2_to_1"): ("OK", "S_LINED_21"),
    }
    if swap_edges:
        candidate = {
            ("S1", "line_up_switch_1_to_2"): ("OK", "S_LINED_21"),
            ("S2", "line_up_switch_2_to_1"): ("OK", "S_LINED_12"),
        }
        return csm.compare_labelled_edge_maps(expected, candidate) is False
    candidate = dict(expected)
    return csm.compare_labelled_edge_maps(expected, candidate) is True
