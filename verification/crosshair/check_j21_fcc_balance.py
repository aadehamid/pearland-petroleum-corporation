"""CrossHair symbolic contract checks for J21 FCC coke stock balance helpers (ADR-0090).

Each property isolates one or two symbolic arguments (holding other parameters at valid
nominal values) so CrossHair explores every branch thoroughly within
`--per_condition_timeout=10`.

Run via:
    PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 \
        --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
        python -m crosshair check --report_all --per_condition_timeout=10 \
        verification.crosshair.check_j21_fcc_balance

Zero counterexamples is not a formal proof; Z3, dReal4, Quint/Apalache, and Hypothesis
remain the primary verification tools under ADR-0050.
"""
from __future__ import annotations

import math

from generators.fcc_coke_stock_balance import (
    check_c6_median_budget,
    check_coke_stock_conservation,
    check_fcc_coke_burn_ceiling,
    check_initial_residual_gate,
    check_po17_gate_summary,
    coke_stock_mass,
    coupled_coke_stock_rates,
    detect_shared_flux_mismatch,
)


def _valid_nonneg_finite(x: float) -> bool:
    return math.isfinite(x) and x >= 0.0


def prop_coke_stock_mass_bounds(cat_holdup_kg: float, coke_loading: float) -> bool:
    """
    post: __return__
    """
    valid_domain = (
        _valid_nonneg_finite(cat_holdup_kg)
        and math.isfinite(coke_loading)
        and 0.0 <= coke_loading <= 1.0
    )
    try:
        mass = coke_stock_mass(cat_holdup_kg, coke_loading)
    except ValueError:
        return (not valid_domain) or (not math.isfinite(cat_holdup_kg * coke_loading))
    return (
        valid_domain
        and math.isfinite(mass)
        and mass == cat_holdup_kg * coke_loading
        and 0.0 <= mass <= cat_holdup_kg
    )


def prop_coupled_balance_telescopes(c_rc: float, f_cat_sc: float) -> bool:
    """
    pre: math.isfinite(c_rc) and math.isfinite(f_cat_sc) and 0.0 <= c_rc <= 0.05 and 100.0 <= f_cat_sc <= 400.0
    post: __return__
    """
    r_make = 2.0
    r_burn = 1.5
    f_cat_rc = 250.0
    c_sc = 0.0094
    dm_strip, dm_reg, flux_sr, flux_rs = coupled_coke_stock_rates(
        r_make, r_burn, f_cat_rc, f_cat_sc, c_rc, c_sc
    )
    expected_sr = f_cat_sc * c_sc
    expected_rs = f_cat_rc * c_rc
    expected_dm_strip = r_make + expected_rs - expected_sr
    expected_dm_reg = expected_sr - expected_rs - r_burn
    return (
        flux_sr == expected_sr
        and flux_rs == expected_rs
        and dm_strip == expected_dm_strip
        and dm_reg == expected_dm_reg
        and math.isfinite(dm_strip + dm_reg)
        and abs((dm_strip + dm_reg) - (r_make - r_burn)) <= 1e-9
    )


def prop_coke_stock_conservation_strict(delta_m_strip: float, int_burn: float) -> bool:
    """
    post: __return__
    """
    delta_m_reg = 0.0
    int_make = 100.0
    ref_feed_kg = 1000.0
    rel_tol = 1e-6
    valid_domain = math.isfinite(delta_m_strip) and _valid_nonneg_finite(int_burn)
    try:
        res = check_coke_stock_conservation(
            delta_m_strip, delta_m_reg, int_make, int_burn, ref_feed_kg, rel_tol=rel_tol
        )
    except ValueError:
        return not valid_domain
    if not valid_domain:
        return False
    residual = (delta_m_strip + delta_m_reg) - (int_make - int_burn)
    if not math.isfinite(residual):
        return not res["passed"]
    rel_err = abs(residual) / ref_feed_kg
    return bool(res["passed"]) == (math.isfinite(rel_err) and rel_err <= rel_tol)


def prop_shared_flux_mismatch_detected(flux_out: float, flux_in: float) -> bool:
    """
    post: __return__
    """
    valid_domain = _valid_nonneg_finite(flux_out) and _valid_nonneg_finite(flux_in)
    try:
        res = detect_shared_flux_mismatch(flux_out, flux_in, abs_tol=1e-12)
    except ValueError:
        return not valid_domain
    if not valid_domain:
        return False
    diff = abs(flux_out - flux_in)
    if res["passed"]:
        return math.isfinite(diff) and diff <= 1e-12 and not res["mismatch_detected"]
    return bool(res["mismatch_detected"]) and (not math.isfinite(diff) or diff > 1e-12)


def prop_initial_residual_gate_strict(max_scaled_res: float) -> bool:
    """
    post: __return__
    """
    valid_domain = _valid_nonneg_finite(max_scaled_res)
    try:
        res = check_initial_residual_gate(max_scaled_res, tol=1e-8)
    except ValueError:
        return not valid_domain
    if not valid_domain:
        return False
    if res["passed"]:
        return max_scaled_res <= 1e-8
    return max_scaled_res > 1e-8


def prop_c6_median_budget_strict(wall_s: float) -> bool:
    """
    post: __return__
    """
    valid_domain = _valid_nonneg_finite(wall_s)
    try:
        res = check_c6_median_budget(wall_s, max_s=720.0)
    except ValueError:
        return not valid_domain
    if not valid_domain:
        return False
    if res["passed"]:
        return wall_s <= 720.0
    return wall_s > 720.0


def prop_fcc_coke_burn_ceiling_strict(burn_rate_t_day: float) -> bool:
    """
    post: __return__
    """
    max_feed_t_day = 4340.0
    valid_domain = _valid_nonneg_finite(burn_rate_t_day)
    try:
        res = check_fcc_coke_burn_ceiling(burn_rate_t_day, max_feed_t_day, max_fraction=0.07)
    except ValueError:
        return not valid_domain
    if not valid_domain:
        return False
    if res["passed"]:
        return burn_rate_t_day <= 0.07 * max_feed_t_day
    return burn_rate_t_day > 0.07 * max_feed_t_day


def prop_po17_gate_rejects_shortfalls(traj_samples: int, init_failures: int) -> bool:
    """
    post: __return__
    """
    valid_domain = (
        not isinstance(traj_samples, bool)
        and not isinstance(init_failures, bool)
        and traj_samples >= 0
        and init_failures >= 0
    )
    try:
        res = check_po17_gate_summary(243, traj_samples, 121, 8, 3.2, init_failures)
    except ValueError:
        return not valid_domain
    if not valid_domain:
        return False
    expected = traj_samples >= 481 and init_failures == 0
    return bool(res["passed"]) == expected
