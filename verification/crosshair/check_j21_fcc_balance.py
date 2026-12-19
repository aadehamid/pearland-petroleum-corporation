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
    check_fcc_coke_burn_ceiling,
    check_initial_residual_gate,
    check_po17_gate_summary,
    coke_stock_mass,
    coupled_coke_stock_rates,
    detect_shared_flux_mismatch,
)


def prop_coke_stock_mass_bounds(cat_holdup_kg: float, coke_loading: float) -> bool:
    """
    post: __return__
    """
    try:
        mass = coke_stock_mass(cat_holdup_kg, coke_loading)
    except ValueError:
        return True
    return (
        math.isfinite(cat_holdup_kg)
        and math.isfinite(coke_loading)
        and cat_holdup_kg >= 0.0
        and 0.0 <= coke_loading <= 1.0
        and math.isfinite(mass)
        and 0.0 <= mass <= cat_holdup_kg
    )


def prop_coupled_balance_telescopes(c_rc: float, c_sc: float) -> bool:
    """
    pre: math.isfinite(c_rc) and math.isfinite(c_sc) and 0.0 <= c_rc <= 0.05 and 0.0 <= c_sc <= 0.05
    post: __return__
    """
    r_make = 2.0
    r_burn = 1.5
    f_cat = 250.0
    dm_strip, dm_reg, flux_sr, flux_rs = coupled_coke_stock_rates(
        r_make, r_burn, f_cat, f_cat, c_rc, c_sc
    )
    lhs = dm_strip + dm_reg
    rhs = r_make - r_burn
    return (
        math.isfinite(lhs)
        and math.isfinite(flux_sr)
        and math.isfinite(flux_rs)
        and abs(lhs - rhs) <= 1e-9
    )


def prop_shared_flux_mismatch_detected(flux_out: float, flux_in: float) -> bool:
    """
    post: __return__
    """
    try:
        res = detect_shared_flux_mismatch(flux_out, flux_in, abs_tol=1e-12)
    except ValueError:
        return True
    if res["passed"]:
        return (
            math.isfinite(flux_out)
            and math.isfinite(flux_in)
            and flux_out >= 0.0
            and flux_in >= 0.0
            and abs(flux_out - flux_in) <= 1e-12
            and not res["mismatch_detected"]
        )
    return bool(res["mismatch_detected"]) and abs(flux_out - flux_in) > 1e-12


def prop_initial_residual_gate_strict(max_scaled_res: float) -> bool:
    """
    post: __return__
    """
    try:
        res = check_initial_residual_gate(max_scaled_res, tol=1e-8)
    except ValueError:
        return True
    if res["passed"]:
        return math.isfinite(max_scaled_res) and 0.0 <= max_scaled_res <= 1e-8
    return math.isfinite(max_scaled_res) and max_scaled_res > 1e-8


def prop_c6_median_budget_strict(wall_s: float) -> bool:
    """
    post: __return__
    """
    try:
        res = check_c6_median_budget(wall_s, max_s=720.0)
    except ValueError:
        return True
    if res["passed"]:
        return math.isfinite(wall_s) and 0.0 <= wall_s <= 720.0
    return math.isfinite(wall_s) and wall_s > 720.0


def prop_fcc_coke_burn_ceiling_strict(burn_rate_t_day: float) -> bool:
    """
    post: __return__
    """
    max_feed_t_day = 4340.0
    try:
        res = check_fcc_coke_burn_ceiling(burn_rate_t_day, max_feed_t_day, max_fraction=0.07)
    except ValueError:
        return True
    if res["passed"]:
        return (
            math.isfinite(burn_rate_t_day)
            and 0.0 <= burn_rate_t_day <= 0.07 * max_feed_t_day
        )
    return math.isfinite(burn_rate_t_day) and burn_rate_t_day > 0.07 * max_feed_t_day


def prop_po17_gate_rejects_shortfalls(traj_samples: int, init_failures: int) -> bool:
    """
    post: __return__
    """
    try:
        res = check_po17_gate_summary(243, traj_samples, 121, 8, 3.2, init_failures)
    except ValueError:
        return True
    expected = traj_samples >= 481 and init_failures == 0
    return bool(res["passed"]) == expected
