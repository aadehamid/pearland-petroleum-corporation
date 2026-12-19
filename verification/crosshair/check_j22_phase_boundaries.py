"""CrossHair symbolic contract checks for J22 phase-boundary guards (ADR-0090, issue #142).

Run via:
    PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 \
        --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
        python -m crosshair check --report_all --per_condition_timeout=10 \
        verification.crosshair.check_j22_phase_boundaries

All properties use 1-2 symbolic arguments and avoid vacuous `except ValueError: return True`.
Zero counterexamples is not a formal proof; Z3, dReal4, Quint/Apalache, and Hypothesis remain
the primary verification tools under ADR-0050.
"""
from __future__ import annotations

import math
from types import SimpleNamespace

from generators.phase_boundary_guard import (
    check_po18_proof_box,
    classify_cell_phase_boundary,
    classify_rachford_rice_state,
    evaluate_guarded_thermo,
    evaluate_pr_thermo_guarded,
    lookup_pr_cell_crossing,
    mix_specific_volume_60f,
)


def _dummy_lookup(t_k: float, p_pa: float) -> dict[str, float]:
    return {
        "t_k": t_k,
        "p_pa": p_pa,
        "vapor_fraction": 0.5,
        "enthalpy_j_mol": 1000.0,
        "density_kg_m3": 100.0,
    }


def _dummy_direct_flash(t_k: float, p_pa: float) -> dict[str, float]:
    return {
        "t_k": t_k,
        "p_pa": p_pa,
        "vapor_fraction": 0.5,
        "enthalpy_j_mol": 1000.0,
        "density_kg_m3": 100.0,
    }


def prop_po18_box_rejects_outside(t_rxr_c: float, c_rc: float) -> bool:
    """
    pre: math.isfinite(t_rxr_c) and math.isfinite(c_rc)
    post: __return__
    """
    res = check_po18_proof_box(t_rxr_c, 705.0, c_rc, 6.5, 0.025)
    expected_in = (480.0 <= t_rxr_c <= 560.0) and (0.0002 <= c_rc <= 0.0050)
    if res["in_domain"] != expected_in:
        return False
    if expected_in:
        return len(res["rejected_samples"]) == 0 and res["max_boundary_residual"] == 0.0
    if len(res["rejected_samples"]) == 0:
        return False
    first = res["rejected_samples"][0]
    return bool(first["reason"]) and first["residual"] is not None and first["residual"] > 0.0


def prop_rr_endpoint_classification(z1: float, k1: float) -> bool:
    """
    pre: math.isfinite(z1) and math.isfinite(k1) and 0.05 <= z1 <= 0.95 and 1.2 <= k1 <= 20.0
    post: __return__
    """
    res = classify_rachford_rice_state(z1, k1, 0.25)
    state = res["state"]
    f0 = res["f0"]
    f1 = res["f1"]
    df0 = res["df0"]
    df1 = res["df1"]
    if f0 is None or f1 is None or df0 is None or df1 is None:
        return False
    if not (f0 > f1 and df0 < 0.0 and df1 < 0.0):
        return False
    if state == "subcooled_liquid":
        return f0 < -1e-12 and res["bracket"] is None
    if state == "bubble_endpoint":
        return abs(f0) <= 1e-12 and res["bracket"] == [0.0, 0.0]
    if state == "superheated_vapor":
        return f1 > 1e-12 and res["bracket"] is None
    if state == "dew_endpoint":
        return abs(f1) <= 1e-12 and res["bracket"] == [1.0, 1.0]
    if state == "bracketed_two_phase":
        return f0 > 1e-12 and f1 < -1e-12 and res["bracket"] == [0.0, 1.0]
    return False


def prop_rr_invalid_k_rejected(k1: float, k2: float) -> bool:
    """
    pre: math.isfinite(k1) and math.isfinite(k2) and (k1 <= 1.0 or k2 >= 1.0 or k1 <= 0.0 or k2 <= 0.0)
    post: __return__
    """
    res = classify_rachford_rice_state(0.5, k1, k2)
    return (
        res["state"] == "unbracketed_invalid"
        and res["bracket"] is None
        and len(res["rejected_samples"]) == 1
        and bool(res["rejected_samples"][0]["reason"])
    )


def prop_cell_straddle_flag(vf_lo: float, vf_hi: float) -> bool:
    """
    pre: math.isfinite(vf_lo) and math.isfinite(vf_hi) and 0.0 <= vf_lo <= 1.0 and 0.0 <= vf_hi <= 1.0
    post: __return__
    """
    res = classify_cell_phase_boundary((vf_lo, vf_hi))
    tol = 1e-9
    has_liq = (vf_lo <= tol) or (vf_hi <= tol)
    has_vap = (vf_lo >= 1.0 - tol) or (vf_hi >= 1.0 - tol)
    has_two = (tol < vf_lo < 1.0 - tol) or (tol < vf_hi < 1.0 - tol)
    if has_liq and not has_two and not has_vap:
        return res["phase_class"] == "pure_liquid" and res["crosses_phase"] is False
    if has_vap and not has_two and not has_liq:
        return res["phase_class"] == "pure_vapor" and res["crosses_phase"] is False
    if has_two and not has_liq and not has_vap:
        return res["phase_class"] == "two_phase_interior" and res["crosses_phase"] is False
    if has_liq and has_vap:
        return res["phase_class"] == "straddles_phase_change" and res["crosses_phase"] is True
    if has_liq and has_two:
        return res["phase_class"] == "crosses_bubble" and res["crosses_phase"] is True
    return res["phase_class"] == "crosses_dew" and res["crosses_phase"] is True


def prop_density_decision_requires_fallback(crosses_phase: bool, has_fallback: bool) -> bool:
    """
    pre: isinstance(crosses_phase, bool) and isinstance(has_fallback, bool)
    post: __return__
    """
    fb = _dummy_direct_flash if has_fallback else None
    res = evaluate_guarded_thermo(
        500.0,
        6.0e5,
        lookup_fn=_dummy_lookup,
        direct_flash_fn=fb,
        density_sensitive=True,
        crosses_phase=crosses_phase,
    )
    if crosses_phase and not has_fallback:
        return (
            res["decision_available"] is False
            and res["status"] == "DECISION_UNAVAILABLE_NO_FALLBACK"
            and res["fallback_used"] is False
            and len(res["rejected_samples"]) == 1
        )
    if crosses_phase and has_fallback:
        return res["decision_available"] is True and res["fallback_used"] is True
    return res["decision_available"] is True and res["fallback_used"] is False


def prop_extrapolation_never_silent(t_k: float, p_pa: float) -> bool:
    """
    pre: math.isfinite(t_k) and math.isfinite(p_pa) and t_k > 0.0 and p_pa > 0.0
    post: __return__
    """
    res = evaluate_guarded_thermo(
        t_k,
        p_pa,
        lookup_fn=_dummy_lookup,
        direct_flash_fn=None,
    )
    out_of_box = not (360.0 <= t_k <= 640.0 and 1.0e5 <= p_pa <= 25.0e5)
    if out_of_box:
        return (
            res["extrapolated"] is True
            and res["decision_available"] is False
            and res["status"] == "DECISION_UNAVAILABLE_NO_FALLBACK"
            and res["fallback_used"] is False
            and len(res["rejected_samples"]) == 1
        )
    return res["extrapolated"] is False and res["decision_available"] is True


def prop_specific_volume_mixing_bounded(alpha: float) -> bool:
    """
    pre: math.isfinite(alpha) and 0.0 <= alpha <= 1.0
    post: __return__
    """
    sg_from = 0.8447
    sg_to = 0.8882
    res = mix_specific_volume_60f(sg_from, sg_to, alpha)
    expected_v = (1.0 - alpha) / sg_from + alpha / sg_to
    return (
        sg_from - 1e-12 <= res["sg_60_60"] <= sg_to + 1e-12
        and abs(res["v_spec_rel"] - expected_v) <= 1e-12
        and res["ref_kg_per_bbl_water_60f"] > 0.0
    )


def prop_non_finite_or_non_positive_t_rejected(t_k: float) -> bool:
    """
    post: __return__
    """
    called = False

    def _forbidden(_t: float, _p: float) -> dict[str, float]:
        nonlocal called
        called = True
        return _dummy_lookup(_t, _p)

    if math.isfinite(t_k) and t_k > 0.0:
        return True
    res = evaluate_guarded_thermo(
        t_k,
        5.0e5,
        lookup_fn=_forbidden,
        direct_flash_fn=_forbidden,
    )
    return (
        not called
        and res["decision_available"] is False
        and res["status"] == "REJECTED_INVALID_INPUT"
        and res["phase"] == "invalid"
        and len(res["rejected_samples"]) == 1
    )


def prop_non_finite_or_non_positive_p_rejected(p_pa: float) -> bool:
    """
    post: __return__
    """
    called = False

    def _forbidden(_t: float, _p: float) -> dict[str, float]:
        nonlocal called
        called = True
        return _dummy_lookup(_t, _p)

    if math.isfinite(p_pa) and p_pa > 0.0:
        return True
    res = evaluate_guarded_thermo(
        500.0,
        p_pa,
        lookup_fn=_forbidden,
        direct_flash_fn=_forbidden,
    )
    return (
        not called
        and res["decision_available"] is False
        and res["status"] == "REJECTED_INVALID_INPUT"
        and res["phase"] == "invalid"
        and len(res["rejected_samples"]) == 1
    )


def prop_po18_box_non_finite_rejected(t_rxr_c: float) -> bool:
    """
    post: __return__
    """
    if math.isfinite(t_rxr_c):
        return True
    res = check_po18_proof_box(t_rxr_c, 705.0, 0.0012, 6.5, 0.025)
    return (
        res["in_domain"] is False
        and math.isnan(res["max_boundary_residual"])
        and len(res["rejected_samples"]) == 1
    )


def _mini_pr_table(vf_grid: list[list[float]], lookup_fn=_dummy_lookup, flash_fn=_dummy_direct_flash) -> SimpleNamespace:
    return SimpleNamespace(
        t_grid_k=[360.0, 640.0],
        p_grid_pa=[1.0e5, 25.0e5],
        ln_p_grid=[math.log(1.0e5), math.log(25.0e5)],
        vf_grid=vf_grid,
        bounds={"t_min_k": 360.0, "t_max_k": 640.0, "p_min_pa": 1.0e5, "p_max_pa": 25.0e5},
        lookup=lookup_fn,
        flash_exact=flash_fn,
    )


def prop_lookup_pr_invalid_ep_tol_rejected(ep_tol: float) -> bool:
    """
    post: __return__
    """
    if math.isfinite(ep_tol) and 0.0 <= ep_tol < 0.5:
        return True
    tbl = _mini_pr_table([[0.0, 0.0], [1.0, 1.0]])
    try:
        lookup_pr_cell_crossing(tbl, 300.0, 5.0e5, ep_tol=ep_tol)
    except ValueError:
        return True
    return False


def prop_lookup_pr_out_of_box(t_k: float) -> bool:
    """
    pre: math.isfinite(t_k) and t_k > 0.0
    post: __return__
    """
    tbl = _mini_pr_table([[0.0, 0.5], [0.0, 0.5]])
    res = lookup_pr_cell_crossing(tbl, t_k, 5.0e5)
    expected_oob = not (360.0 <= t_k <= 640.0)
    return res["out_of_box"] is expected_oob and (res["cell"] is None if expected_oob else res["cell"] == [0, 0])


def prop_guarded_pr_straddle_blocks_lookup(density_sensitive: bool, allow_direct_flash: bool) -> bool:
    """
    pre: isinstance(density_sensitive, bool) and isinstance(allow_direct_flash, bool)
    post: __return__
    """
    lookup_called = False

    def _forbidden(_t: float, _p: float) -> dict[str, float]:
        nonlocal lookup_called
        lookup_called = True
        return _dummy_lookup(_t, _p)

    tbl = _mini_pr_table([[0.0, 0.5], [0.0, 0.5]], lookup_fn=_forbidden, flash_fn=_dummy_direct_flash)
    res = evaluate_pr_thermo_guarded(
        tbl,
        500.0,
        5.0e5,
        density_sensitive=density_sensitive,
        allow_direct_flash=allow_direct_flash,
    )
    if lookup_called:
        return False
    if allow_direct_flash:
        return res["decision_available"] is True and res["fallback_used"] is True
    return (
        res["decision_available"] is False
        and res["status"] == "DECISION_UNAVAILABLE_NO_FALLBACK"
        and res["fallback_used"] is False
    )


def prop_guarded_pr_invalid_corner_never_table_ok(bad_vf: float) -> bool:
    """
    post: __return__
    """
    if math.isfinite(bad_vf) and 0.0 <= bad_vf <= 1.0:
        return True
    lookup_called = False

    def _forbidden(_t: float, _p: float) -> dict[str, float]:
        nonlocal lookup_called
        lookup_called = True
        return _dummy_lookup(_t, _p)

    tbl = _mini_pr_table([[0.0, bad_vf], [0.0, 0.5]], lookup_fn=_forbidden, flash_fn=_dummy_direct_flash)
    try:
        res = evaluate_pr_thermo_guarded(
            tbl,
            500.0,
            5.0e5,
            density_sensitive=False,
            allow_direct_flash=False,
        )
    except ValueError:
        return not lookup_called
    return (not lookup_called) and res["status"] != "TABLE_LOOKUP_OK"
