"""CrossHair symbolic checks for pure-Python J16 resource-limit contracts (#137).

Uses only Python stdlib + pure core functions from
``intelligence.optimization.resource_constraints`` (no numpy, Pyomo, YAML, or hashlib).
Each property isolates 1-2 symbolic arguments under ``--per_condition_timeout=10``.
Discrete and exact properties confirm over all paths; bounded float properties guard
against counterexamples within the 10-second per-condition budget.

Run via:
    PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 \
        --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
        python -m crosshair check --report_all --per_condition_timeout=10 \
        verification.crosshair.check_j16_resource_limits
"""
from __future__ import annotations

import math
from fractions import Fraction

from intelligence.optimization.resource_constraints import (
    UtilityBasis,
    UtilityDemand,
    UtilityPriceBook,
    allocate_shared_utility,
    evaluate_h2_ledger,
    evaluate_utility_cost,
    min_capacity_bound,
    validate_utility_basis,
    verify_allocation_conservation,
)


def prop_allocate_conservation_and_nonneg(available: float, loss: float) -> bool:
    """
    post: __return__
    """
    demands = (
        UtilityDemand("Z_MAND", "H2", 20.0, mandatory=True, priority=0),
        UtilityDemand("M_MAND", "H2", 30.0, mandatory=True, priority=1),
        UtilityDemand("A_OPT", "H2", 40.0, mandatory=False, priority=2),
    )
    try:
        res = allocate_shared_utility(available, loss, demands)
    except ValueError:
        return True
    allocs = res.allocated_by_consumer
    total = allocs["Z_MAND"] + allocs["M_MAND"] + allocs["A_OPT"]
    return (
        res.no_double_allocation
        and allocs["Z_MAND"] >= 0.0
        and allocs["M_MAND"] >= 0.0
        and allocs["A_OPT"] >= 0.0
        and res.effective_loss >= 0.0
        and res.remaining_supply >= 0.0
        and total + res.effective_loss <= available
    )


def prop_allocate_mandatory_deficit_infeasible(available: float) -> bool:
    """
    post: __return__
    """
    demands = (
        UtilityDemand("NHT", "H2", 5.0, mandatory=True, priority=0),
        UtilityDemand("DHT", "H2", 40.0, mandatory=True, priority=1),
    )
    try:
        res = allocate_shared_utility(available, 5.0, demands)
    except ValueError:
        return True
    has_deficit = (res.unserved_by_consumer["NHT"] > 0.0) or (res.unserved_by_consumer["DHT"] > 0.0)
    if has_deficit or available < 5.0:
        return res.feasible is False
    return res.feasible is True


def prop_allocate_equal_priority_permutation_invariant(available: float) -> bool:
    """
    post: __return__
    """
    d1 = UtilityDemand("UNIT_A", "STEAM", 40.0, mandatory=True, priority=1)
    d2 = UtilityDemand("UNIT_B", "STEAM", 60.0, mandatory=True, priority=1)
    try:
        r_ab = allocate_shared_utility(available, 5.0, (d1, d2))
        r_ba = allocate_shared_utility(available, 5.0, (d2, d1))
    except ValueError:
        return True
    return (
        r_ab.allocated_by_consumer == r_ba.allocated_by_consumer
        and r_ab.unserved_by_consumer == r_ba.unserved_by_consumer
        and r_ab.feasible == r_ba.feasible
    )


def prop_h2_ledger_reproduces_headroom_and_no_fabrication(smr_t: float) -> bool:
    """
    post: __return__
    """
    try:
        res = evaluate_h2_ledger(smr_t, 73.0, 5.0, 5.0, 5.0, 40.0, 100.0)
    except ValueError:
        return True
    if smr_t == 107.0:
        return res["feasible"] is True and res["hcu_headroom_t_per_day"] == 125.0
    if smr_t == 57.0:
        return res["feasible"] is True and res["hcu_headroom_t_per_day"] == 75.0
    if smr_t < 54.0:
        return (
            res["feasible"] is False
            and res["smr_effective_t_per_day"] == smr_t
            and res["gross_supply_t_per_day"] == smr_t + 73.0
        )
    if smr_t > 120.0:
        return res["feasible"] is False and res["smr_effective_t_per_day"] == 120.0
    return res["no_double_allocation"] is True


def prop_h2_ledger_mandatory_deficit_reachable(smr_t: float) -> bool:
    """
    post: __return__
    """
    try:
        res = evaluate_h2_ledger(smr_t, 0.0, 5.0, 5.0, 5.0, 40.0, 0.0)
    except ValueError:
        return True
    if smr_t < 55.0:
        return (
            res["feasible"] is False
            and res["smr_effective_t_per_day"] == smr_t
            and res["gross_supply_t_per_day"] == smr_t
        )
    return res["no_double_allocation"] is True


def prop_h2_double_allocation_rejected(qty: float) -> bool:
    """
    post: __return__
    """
    try:
        ok, _ = verify_allocation_conservation(200.0, 5.0, (("DHT", qty), ("DHT", qty)))
    except ValueError:
        return True
    return ok is False


def prop_utility_cost_missing_price_is_unknown(qty: float) -> bool:
    """
    post: __return__
    """
    if not (math.isfinite(qty) and qty > 0.0):
        return True
    status, total = evaluate_utility_cost({"h2": qty, "steam": 0.0}, UtilityPriceBook(h2=None, steam=10.0))
    return status == "UNKNOWN_PRICE" and total is None


def prop_utility_cost_zero_qty_ignores_missing_price(price: float) -> bool:
    """
    post: __return__
    """
    try:
        status, total = evaluate_utility_cost({"h2": 10.0, "power": 0.0}, UtilityPriceBook(h2=price, power=None))
    except ValueError:
        return True
    return (
        status == "PRICED"
        and total is not None
        and math.isfinite(total)
        and total == 10.0 * price
    )


def prop_allocate_strict_priority_isolation(available: float) -> bool:
    """
    post: __return__
    """
    demands = (
        UtilityDemand("P0_A", "H2", 30.0, mandatory=True, priority=0),
        UtilityDemand("P0_B", "H2", 20.0, mandatory=True, priority=0),
        UtilityDemand("P1_LOW", "H2", 50.0, mandatory=False, priority=1),
    )
    try:
        res = allocate_shared_utility(available, 5.0, demands)
    except ValueError:
        return True
    p0_short = (res.unserved_by_consumer["P0_A"] > 0.0) or (res.unserved_by_consumer["P0_B"] > 0.0)
    if p0_short:
        return res.allocated_by_consumer["P1_LOW"] == 0.0
    return True


def prop_utility_basis_rejects_insufficient_steam(steam_avail: float) -> bool:
    """
    post: __return__
    """
    try:
        basis = UtilityBasis(
            steam_intensity_t_per_kbbl=15.0,
            steam_available_t_per_day=steam_avail,
            fuel_gas_boiler_lhv_ratio=0.060,
            fuel_gas_available_t_per_day=650.0,
            power_intensity_mw_per_kbbl=0.35,
            power_available_mw=75.0,
        )
        ok, _ = validate_utility_basis(basis)
    except ValueError:
        return True
    if steam_avail < 2850.0:
        return ok is False
    return ok is True


def prop_utility_basis_rejects_insufficient_power(power_avail: float) -> bool:
    """
    post: __return__
    """
    try:
        basis = UtilityBasis(
            steam_intensity_t_per_kbbl=15.0,
            steam_available_t_per_day=3200.0,
            fuel_gas_boiler_lhv_ratio=0.060,
            fuel_gas_available_t_per_day=650.0,
            power_intensity_mw_per_kbbl=0.35,
            power_available_mw=power_avail,
        )
        ok, _ = validate_utility_basis(basis)
    except ValueError:
        return True
    if power_avail < 66.5:
        return ok is False
    return ok is True


def prop_utility_basis_rejects_insufficient_fuel_gas(fg_avail: float) -> bool:
    """
    post: __return__
    """
    try:
        basis = UtilityBasis(
            steam_intensity_t_per_kbbl=15.0,
            steam_available_t_per_day=3200.0,
            fuel_gas_boiler_lhv_ratio=0.060,
            fuel_gas_available_t_per_day=fg_avail,
            power_intensity_mw_per_kbbl=0.35,
            power_available_mw=75.0,
        )
        ok, _ = validate_utility_basis(basis)
    except ValueError:
        return True
    # Exact required fuel gas at max CDU (190 kbpd) and max SMR (120 t/day)
    req_exact = Fraction(120) * Fraction(3.50) + (
        Fraction(15.0) * Fraction(190.0) * Fraction(0.060)
    ) / Fraction(0.88)
    if Fraction(fg_avail) < req_exact:
        return ok is False
    return ok is True


def prop_utility_basis_nominal_is_valid(extra_headroom: float) -> bool:
    """
    pre: math.isfinite(extra_headroom) and 0.0 <= extra_headroom <= 5000.0
    post: __return__
    """
    basis = UtilityBasis(
        steam_intensity_t_per_kbbl=15.0,
        steam_available_t_per_day=3200.0 + extra_headroom,
        fuel_gas_boiler_lhv_ratio=0.060,
        fuel_gas_available_t_per_day=650.0 + extra_headroom,
        power_intensity_mw_per_kbbl=0.35,
        power_available_mw=75.0 + extra_headroom,
    )
    ok, reasons = validate_utility_basis(basis)
    return ok is True and reasons == ()


def prop_tightening_bound_never_raises_capacity(cap_a: float, tighten: float) -> bool:
    """
    pre: math.isfinite(cap_a) and math.isfinite(tighten) and 0.0 <= cap_a <= 10000.0 and 0.0 <= tighten <= cap_a
    post: __return__
    """
    _, base_cap = min_capacity_bound({"mech": 5000.0, "h2": cap_a, "comp": 4336.08})
    _, tighter_cap = min_capacity_bound({"mech": 5000.0, "h2": cap_a - tighten, "comp": 4336.08})
    return tighter_cap <= base_cap
