"""CrossHair symbolic checks for pure-Python J16 resource-limit contracts (#137).

Uses only Python stdlib + pure core functions from
``intelligence.optimization.resource_constraints`` (no numpy, Pyomo, YAML, or hashlib).
Each property isolates 1-2 symbolic arguments and avoids ``math.isfinite`` inside PEP 316
``pre:`` clauses (which causes CrossHair to fall back to concrete float realization) so
Z3 confirms every branch quickly within ``--per_condition_timeout=10``.

Run via:
    PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 \
        --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
        python -m crosshair check --report_all --per_condition_timeout=10 \
        verification.crosshair.check_j16_resource_limits
"""
from __future__ import annotations

import math

from intelligence.optimization.resource_constraints import (
    UtilityDemand,
    UtilityPriceBook,
    allocate_shared_utility,
    evaluate_h2_ledger,
    evaluate_utility_cost,
    min_capacity_bound,
    verify_allocation_conservation,
)


def prop_allocate_conservation_and_nonneg(available: float, loss: float) -> bool:
    """
    post: __return__
    """
    demands = (
        UtilityDemand("C_A", "H2", 20.0, mandatory=True, priority=0),
        UtilityDemand("C_B", "H2", 30.0, mandatory=True, priority=1),
        UtilityDemand("C_C", "H2", 40.0, mandatory=False, priority=2),
    )
    try:
        res = allocate_shared_utility(available, loss, demands)
    except ValueError:
        return True
    allocs = res.allocated_by_consumer
    total = allocs["C_A"] + allocs["C_B"] + allocs["C_C"]
    return (
        res.no_double_allocation
        and allocs["C_A"] >= 0.0
        and allocs["C_B"] >= 0.0
        and allocs["C_C"] >= 0.0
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


def prop_h2_ledger_reproduces_headroom_and_rejects_deficit(smr_t: float) -> bool:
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
    if smr_t < 54.0 or smr_t > 120.0:
        return res["feasible"] is False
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
    return status == "PRICED" and total is not None and total == 10.0 * price


def prop_tightening_bound_never_raises_capacity(cap_a: float, tighten: float) -> bool:
    """
    pre: math.isfinite(cap_a) and math.isfinite(tighten) and 0.0 <= cap_a <= 10000.0 and 0.0 <= tighten <= cap_a
    post: __return__
    """
    _, base_cap = min_capacity_bound({"mech": 5000.0, "h2": cap_a, "comp": 4336.08})
    _, tighter_cap = min_capacity_bound({"mech": 5000.0, "h2": cap_a - tighten, "comp": 4336.08})
    return tighter_cap <= base_cap
