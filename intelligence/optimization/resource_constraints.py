#!/usr/bin/env python3
"""Pure-Python material, energy, and utility limit evaluators for Refinery A plans (J16, #137).

Top-level imports are restricted to the Python standard library so CrossHair can import
and symbolically check the core allocation, hydrogen-ledger, pricing, and bound functions
without loading numpy, Pyomo, or YAML. Adapter functions lazy-import ``equations``,
``ppc018_world_alignment``, ``planning_lp``, ``backcasting``, and ``yaml``.

All values carry explicit non-bool finite float validation and provenance classification
per ``AGENTS.md`` (``OBSERVED``, ``DERIVED``, ``ESTIMATED``, ``SYNTHETIC``, or
``SCENARIO_ASSUMPTION``). Unknown or missing utility prices and intensity factors stay
``None`` (``UNKNOWN_PRICE``) rather than defaulting to ``0.0``, and missing capacities or
factors fail closed. Frozen baseline files are never mutated; factor discrepancies between
``generators/world_kernel.py`` and ``fixtures/golden/refinery_a_design_basis.yaml`` are
reported explicitly and fail closed if extraction misses.
"""
from __future__ import annotations

import ast
import math
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

ALLOWED_PROVENANCE_CLASSES = frozenset(
    {"OBSERVED", "DERIVED", "ESTIMATED", "SYNTHETIC", "SCENARIO_ASSUMPTION"}
)

# Refinery A design-basis constants (fixtures/golden/refinery_a_design_basis.yaml)
SMR_MIN_H2_T_PER_DAY = 54.0
SMR_MAX_H2_T_PER_DAY = 120.0
SMR_RAMP_PCT_PER_MIN = 2.0
BOILER_EFFICIENCY = 0.88
SMR_GAS_PER_H2_KG_PER_KG = 3.50
SRU_CAPACITY_T_PER_DAY = 250.0
SRU_RECOVERY_FRAC = 0.995
FCC_MAX_FEED_BBL_PER_DAY = 30000.0
FCC_MAX_COKE_WT_FRAC = 0.070
FCC_DEFAULT_FEED_SG = 0.910
FCC_NOMINAL_FEED_BBL_PER_DAY = 21600.0

ALLOWED_UTILITY_RESOURCES = frozenset({"H2", "STEAM", "FUEL_GAS", "POWER", "SRU"})
PRICE_BOOK_FIELDS = ("h2", "steam", "fuel_gas", "power", "sulfur_credit")
SUPPORTED_OUTAGE_UNITS = frozenset({"6", "SMR", "4B", "HCU", "4A", "FCC", "5A", "DHT"})

APPROVED_ROUTES_BY_GRADE: dict[str, frozenset[str]] = {
    "CRUDE_FEEDSTOCK": frozenset({"TK-101H->CDU", "TK-102->CDU", "TK-103->CDU", "TK-104->CDU"}),
    "ULSD": frozenset(
        {
            f"{src}->{dst}"
            for src in ("TK-301", "TK-302")
            for dst in ("TERM-01", "TERM-02", "TERM-03", "FT")
        }
    ),
    "REGULAR": frozenset(
        {
            f"{src}->{dst}"
            for src in ("TK-303", "TK-304")
            for dst in ("TERM-01", "TERM-02", "TERM-03", "FT")
        }
    ),
    "PREMIUM": frozenset(
        {
            f"{src}->{dst}"
            for src in ("TK-303", "TK-304")
            for dst in ("TERM-01", "TERM-02", "TERM-03", "FT")
        }
    ),
}

APPROVED_TREATMENTS_BY_GRADE: dict[str, frozenset[str]] = {
    "CRUDE_FEEDSTOCK": frozenset({"CRUDE_ASSAY_VERIFIED", "CDU_CHARGE_APPROVED"}),
    "ULSD": frozenset({"DHT_HYDROTREATED", "HCU_HYDROTREATED", "HYDROTREATED"}),
    "REGULAR": frozenset({"NHT_TREATED", "TREATED", "HYDROTREATED", "REFORMED", "ALKYLATE"}),
    "PREMIUM": frozenset({"NHT_TREATED", "TREATED", "HYDROTREATED", "REFORMED", "ALKYLATE"}),
}

_FORBIDDEN_TREATMENT_TOKENS = ("UNTREATED", "UNHYDROTREATED", "RAW", "BYPASS")

REPO_ROOT = Path(__file__).resolve().parents[2]
DESIGN_BASIS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_design_basis.yaml"
WORLD_KERNEL_PATH = REPO_ROOT / "generators" / "world_kernel.py"


def _require_finite_float(name: str, value: Any) -> float:
    """Accept only non-bool finite float or exact IEEE-754 float64 int."""
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite number, not bool")
    if isinstance(value, int):
        try:
            fval = float(value)
        except OverflowError as exc:
            raise ValueError(f"{name} overflows float64") from exc
        if not math.isfinite(fval) or int(fval) != value:
            raise ValueError(f"{name} cannot be represented exactly as float64")
        return fval
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{name} must be finite, got {value!r}")
        return value
    raise ValueError(f"{name} must be a finite number, got {value!r}")


def _require_nonneg_finite(name: str, value: Any) -> float:
    fval = _require_finite_float(name, value)
    if fval < 0.0:
        raise ValueError(f"{name} must be non-negative, got {fval!r}")
    return fval


def _require_pos_finite(name: str, value: Any) -> float:
    fval = _require_finite_float(name, value)
    if fval <= 0.0:
        raise ValueError(f"{name} must be positive, got {fval!r}")
    return fval


def _require_optional_nonneg(name: str, value: Any) -> float | None:
    if value is None:
        return None
    return _require_nonneg_finite(name, value)


def _require_optional_pos(name: str, value: Any) -> float | None:
    if value is None:
        return None
    return _require_pos_finite(name, value)


def _require_nonempty_id(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{name} must be a non-empty unpadded string, got {value!r}")
    return value


@dataclass(frozen=True)
class UtilityPriceBook:
    """Optional unit prices ($/t, $/MWh, or $/t sulfur credit). ``None`` means unknown."""

    h2: float | None = None
    steam: float | None = None
    fuel_gas: float | None = None
    power: float | None = None
    sulfur_credit: float | None = None

    def __post_init__(self) -> None:
        for field in PRICE_BOOK_FIELDS:
            _require_optional_nonneg(f"price_book.{field}", getattr(self, field))


@dataclass(frozen=True)
class UtilityDemand:
    """Single consumer demand on a shared utility header."""

    consumer_id: str
    resource: str
    requested_qty: float
    mandatory: bool
    priority: int

    def __post_init__(self) -> None:
        _require_nonempty_id("consumer_id", self.consumer_id)
        if not isinstance(self.resource, str) or self.resource not in ALLOWED_UTILITY_RESOURCES:
            raise ValueError(
                f"resource must be one of {sorted(ALLOWED_UTILITY_RESOURCES)}, got {self.resource!r}"
            )
        _require_nonneg_finite("requested_qty", self.requested_qty)
        if type(self.mandatory) is not bool:
            raise ValueError(f"mandatory must be bool, got {self.mandatory!r}")
        if type(self.priority) is not int:
            raise ValueError(f"priority must be int, got {self.priority!r}")


@dataclass(frozen=True)
class AllocationResult:
    """Single-pass, conservation-exact result of allocating a shared utility."""

    feasible: bool
    allocated_by_consumer: dict[str, float]
    unserved_by_consumer: dict[str, float]
    effective_loss: float
    remaining_supply: float
    limiting_constraint: str | None
    disqualification_reasons: tuple[str, ...]
    no_double_allocation: bool


@dataclass(frozen=True)
class PlanResourceReport:
    """Consolidated resource, utility, pricing, and discrepancy report for a plan."""

    feasible: bool
    limiting_constraint: str | None
    unserved_by_consumer: dict[str, float]
    inventory_delta: dict[str, float]
    utility_ledgers: dict[str, Any]
    cost_status: str
    total_cost_usd: float | None
    disqualification_reasons: tuple[str, ...]
    factor_discrepancies: tuple[dict[str, Any], ...]
    provenance_class: str = "DERIVED"

    def __post_init__(self) -> None:
        if self.provenance_class not in ALLOWED_PROVENANCE_CLASSES:
            raise ValueError(
                f"provenance_class must be one of {sorted(ALLOWED_PROVENANCE_CLASSES)}, "
                f"got {self.provenance_class!r}"
            )


def _float_down_from_fraction(target: Fraction) -> float:
    """Return the greatest IEEE-754 float64 <= ``target`` (non-negative)."""
    if target <= 0:
        return 0.0
    try:
        val = float(target)
    except OverflowError:
        return sys.float_info.max
    if not math.isfinite(val):
        return sys.float_info.max
    while val > 0.0 and Fraction(val) > target:
        val = math.nextafter(val, 0.0)
    return val


def verify_allocation_conservation(
    available: float,
    loss: float,
    allocation_pairs: Sequence[tuple[str, float]],
) -> tuple[bool, tuple[str, ...]]:
    """Reject duplicate consumers, negative allocations, and any supply over-commitment."""
    avail = _require_nonneg_finite("available", available)
    loss_val = _require_nonneg_finite("loss", loss)
    reasons: list[str] = []
    seen: set[str] = set()
    total_alloc = 0.0
    for consumer_id, qty in allocation_pairs:
        _require_nonempty_id("consumer_id", consumer_id)
        if consumer_id in seen:
            reasons.append(f"DOUBLE_ALLOCATION_CONSUMER:{consumer_id}")
        seen.add(consumer_id)
        q = _require_finite_float(f"allocation[{consumer_id}]", qty)
        if q < 0.0:
            reasons.append(f"NEGATIVE_ALLOCATION:{consumer_id}")
        else:
            total_alloc += q
    effective_loss = min(avail, loss_val)
    if not math.isfinite(total_alloc) or total_alloc + effective_loss > avail:
        reasons.append("SUPPLY_OVERALLOCATED")
    return (not reasons, tuple(reasons))


def allocate_shared_utility(
    available: float,
    loss: float,
    demands: Sequence[UtilityDemand],
) -> AllocationResult:
    """Allocate ``available`` supply after ``loss`` in one deterministic priority pass.

    All demands must target a single utility ``resource``; mixed resources raise
    ``ValueError``. Lower integer ``priority`` values are served first. Equal-priority
    demands receive a deterministic overflow-safe proportional fair share sorted by
    ``consumer_id`` so the result is invariant under any permutation of ``demands``.
    Any final conservation trim runs in descending ``(priority, not mandatory,
    consumer_id)`` order so optional/lower-priority consumers absorb rounding before
    mandatory/higher-priority consumers. Duplicate ``consumer_id`` entries raise
    ``ValueError``.
    """
    avail = _require_nonneg_finite("available", available)
    loss_val = _require_nonneg_finite("loss", loss)

    seen_ids: set[str] = set()
    demand_by_id: dict[str, UtilityDemand] = {}
    resource_seen: str | None = None
    clean_demands: list[UtilityDemand] = []
    for d in demands:
        if not isinstance(d, UtilityDemand):
            raise ValueError(f"Expected UtilityDemand, got {d!r}")
        if d.consumer_id in seen_ids:
            raise ValueError(f"DUPLICATE_CONSUMER_ID:{d.consumer_id}")
        if resource_seen is None:
            resource_seen = d.resource
        elif d.resource != resource_seen:
            raise ValueError(
                f"MIXED_RESOURCE_DEMANDS: expected {resource_seen!r}, got {d.resource!r} "
                f"for {d.consumer_id!r}"
            )
        seen_ids.add(d.consumer_id)
        demand_by_id[d.consumer_id] = d
        clean_demands.append(d)

    allocated: dict[str, float] = {}
    unserved: dict[str, float] = {}
    reasons: list[str] = []

    if avail < loss_val:
        for d in sorted(clean_demands, key=lambda x: x.consumer_id):
            allocated[d.consumer_id] = 0.0
            unserved[d.consumer_id] = d.requested_qty
            if d.mandatory and d.requested_qty > 0.0:
                reasons.append(f"MANDATORY_DEFICIT:{d.consumer_id}")
        reasons.insert(0, "SUPPLY_BELOW_LOSS")
        return AllocationResult(
            feasible=False,
            allocated_by_consumer=allocated,
            unserved_by_consumer=unserved,
            effective_loss=avail,
            remaining_supply=0.0,
            limiting_constraint="HEADER_LOSS_EXCEEDS_SUPPLY",
            disqualification_reasons=tuple(reasons),
            no_double_allocation=True,
        )

    effective_loss = loss_val
    initial_rem = avail - effective_loss
    if initial_rem < 0.0:
        initial_rem = 0.0
    while initial_rem > 0.0 and (
        not math.isfinite(initial_rem + effective_loss) or initial_rem + effective_loss > avail
    ):
        initial_rem = math.nextafter(initial_rem, 0.0)
    rem = initial_rem

    # Group strictly by ascending priority, sorting keys deterministically inside each tier.
    tiers: dict[int, list[UtilityDemand]] = {}
    for d in clean_demands:
        tiers.setdefault(d.priority, []).append(d)

    for prio in sorted(tiers):
        group = sorted(tiers[prio], key=lambda x: x.consumer_id)
        max_req = max(d.requested_qty for d in group)

        if max_req == 0.0:
            for d in group:
                allocated[d.consumer_id] = 0.0
                unserved[d.consumer_id] = 0.0
            continue

        # Scale requests by max_req so large finite demands (e.g. 1e308) never overflow to inf.
        weights = [d.requested_qty / max_req for d in group]
        scaled_tot = 0.0
        for w in weights:
            scaled_tot += w

        tier_fits = max_req <= rem and scaled_tot <= (rem / max_req)
        if tier_fits:
            tier_used = 0.0
            for d in group:
                allocated[d.consumer_id] = d.requested_qty
                unserved[d.consumer_id] = 0.0
                tier_used += d.requested_qty
            rem = max(0.0, rem - tier_used)
        elif rem <= 0.0:
            for d in group:
                allocated[d.consumer_id] = 0.0
                unserved[d.consumer_id] = d.requested_qty
        else:
            # Equal-priority proportional fair share; overflow-safe and permutation invariant.
            tier_alloc: list[float] = []
            tier_sum = 0.0
            for d, w in zip(group, weights):
                share = rem * (w / scaled_tot)
                if share > d.requested_qty:
                    share = d.requested_qty
                if share < 0.0:
                    share = 0.0
                tier_alloc.append(share)
                tier_sum += share

            # Guard against rounding overshoot above remaining supply, trimming optional first.
            if not math.isfinite(tier_sum) or tier_sum > rem:
                trim_indices = sorted(
                    range(len(group)),
                    key=lambda idx: (0 if group[idx].mandatory else 1, group[idx].consumer_id),
                    reverse=True,
                )
                rem_exact = Fraction(rem)
                if not math.isfinite(tier_sum):
                    left_exact = rem_exact
                    tier_alloc = [0.0] * len(group)
                    for idx in reversed(trim_indices):
                        cap = min(Fraction(group[idx].requested_qty), left_exact)
                        val = _float_down_from_fraction(cap)
                        tier_alloc[idx] = val
                        left_exact = max(Fraction(0), left_exact - Fraction(val))
                else:
                    total_exact = sum((Fraction(v) for v in tier_alloc), Fraction(0))
                    excess_exact = total_exact - rem_exact
                    for idx in trim_indices:
                        if excess_exact <= 0:
                            break
                        cur_exact = Fraction(tier_alloc[idx])
                        if cur_exact <= 0:
                            continue
                        new_val = _float_down_from_fraction(max(Fraction(0), cur_exact - excess_exact))
                        tier_alloc[idx] = new_val
                        excess_exact -= cur_exact - Fraction(new_val)
                tier_sum = sum(tier_alloc)
                while not math.isfinite(tier_sum) or tier_sum > rem:
                    stepped = False
                    for idx in trim_indices:
                        cur = tier_alloc[idx]
                        if cur > 0.0:
                            tier_alloc[idx] = math.nextafter(cur, 0.0)
                            stepped = True
                            break
                    if not stepped:
                        break
                    tier_sum = sum(tier_alloc)

            tier_used = 0.0
            for d, share in zip(group, tier_alloc):
                allocated[d.consumer_id] = share
                unserved[d.consumer_id] = max(0.0, d.requested_qty - share)
                tier_used += share
            rem = max(0.0, rem - tier_used)

    # Final strict conservation trim: lower priority first, then optional before mandatory,
    # then reverse consumer_id so rounding never penalizes a mandatory higher-priority consumer.
    ordered_ids = sorted(allocated)
    total_alloc = 0.0
    for cid in ordered_ids:
        total_alloc += allocated[cid]

    if (
        not math.isfinite(total_alloc)
        or not math.isfinite(total_alloc + effective_loss)
        or total_alloc + effective_loss > avail
    ):
        trim_demands = sorted(
            clean_demands,
            key=lambda d: (d.priority, 0 if d.mandatory else 1, d.consumer_id),
            reverse=True,
        )
        budget_exact = max(Fraction(0), Fraction(avail) - Fraction(effective_loss))
        total_exact = sum((Fraction(allocated[d.consumer_id]) for d in clean_demands), Fraction(0))
        if total_exact > budget_exact:
            excess_exact = total_exact - budget_exact
            for d in trim_demands:
                if excess_exact <= 0:
                    break
                cur_exact = Fraction(allocated[d.consumer_id])
                if cur_exact <= 0:
                    continue
                new_val = _float_down_from_fraction(max(Fraction(0), cur_exact - excess_exact))
                allocated[d.consumer_id] = new_val
                unserved[d.consumer_id] = max(0.0, d.requested_qty - new_val)
                excess_exact -= cur_exact - Fraction(new_val)
        total_alloc = 0.0
        for cid in ordered_ids:
            total_alloc += allocated[cid]
        while (
            not math.isfinite(total_alloc)
            or not math.isfinite(total_alloc + effective_loss)
            or total_alloc + effective_loss > avail
        ):
            stepped = False
            for d in trim_demands:
                cur = allocated[d.consumer_id]
                if cur > 0.0:
                    new_val = math.nextafter(cur, 0.0)
                    allocated[d.consumer_id] = new_val
                    unserved[d.consumer_id] = max(0.0, d.requested_qty - new_val)
                    stepped = True
                    break
            if not stepped:
                break
            total_alloc = 0.0
            for cid in ordered_ids:
                total_alloc += allocated[cid]

    remaining_supply = max(0.0, avail - effective_loss - total_alloc)
    no_double_alloc = (
        math.isfinite(total_alloc)
        and math.isfinite(total_alloc + effective_loss)
        and (total_alloc + effective_loss <= avail)
    )

    mandatory_shortfall_res: str | None = None
    optional_shortfall_res: str | None = None
    for d in sorted(clean_demands, key=lambda x: (x.priority, x.consumer_id)):
        deficit = unserved[d.consumer_id]
        if deficit > 0.0:
            if d.mandatory:
                reasons.append(f"MANDATORY_DEFICIT:{d.consumer_id}")
                if mandatory_shortfall_res is None:
                    mandatory_shortfall_res = d.resource
            else:
                reasons.append(f"UNSERVED_OPTIONAL:{d.consumer_id}")
                if optional_shortfall_res is None:
                    optional_shortfall_res = d.resource

    if not no_double_alloc:
        reasons.append("SUPPLY_OVERALLOCATED")

    limiting: str | None = None
    if mandatory_shortfall_res is not None:
        limiting = f"MANDATORY_{mandatory_shortfall_res}_SHORTFALL"
    elif optional_shortfall_res is not None:
        limiting = f"OPTIONAL_{optional_shortfall_res}_SHORTFALL"
    if not no_double_alloc and (limiting is None or limiting.startswith("OPTIONAL_")):
        limiting = "SUPPLY_OVERALLOCATED"

    feasible = no_double_alloc and (mandatory_shortfall_res is None)

    return AllocationResult(
        feasible=feasible,
        allocated_by_consumer={k: allocated[k] for k in ordered_ids},
        unserved_by_consumer={k: unserved[k] for k in ordered_ids},
        effective_loss=effective_loss,
        remaining_supply=remaining_supply,
        limiting_constraint=limiting,
        disqualification_reasons=tuple(reasons),
        no_double_allocation=no_double_alloc,
    )


def evaluate_h2_ledger(
    smr_t: float,
    reformer_t: float,
    nht_t: float,
    fcc_hds_t: float,
    header_loss_t: float,
    dht_t: float,
    hcu_req_t: float,
    *,
    prev_smr_t: float | None = None,
    dt_min: float | None = None,
    smr_min_t: float = SMR_MIN_H2_T_PER_DAY,
    smr_max_t: float = SMR_MAX_H2_T_PER_DAY,
    smr_ramp_pct_per_min: float = SMR_RAMP_PCT_PER_MIN,
    hcu_mandatory: bool = False,
    extra_demands: Sequence[UtilityDemand] = (),
) -> dict[str, Any]:
    """Evaluate Refinery A's single H2 header separating supply from consumption (V17).

    Reproduces ``SCN-A-T125`` (``125.0 t/day`` headroom) and ``SCN-A-H2CONT``
    (``75.0 t/day`` headroom), checks SMR bounds ``[54.0, 120.0]`` and ``2%/min`` ramp
    against the unclamped ``smr_t`` (never fabricating upward H2 when ``smr_t < smr_min_t``),
    rejects non-``H2`` extra demands, deducts higher/equal-priority extra allocations from
    ``hcu_headroom_t_per_day``, and marks any mandatory deficit ``INFEASIBLE``.
    """
    smr_req = _require_nonneg_finite("smr_t", smr_t)
    ref_t = _require_nonneg_finite("reformer_t", reformer_t)
    nht_req = _require_nonneg_finite("nht_t", nht_t)
    fds_req = _require_nonneg_finite("fcc_hds_t", fcc_hds_t)
    loss_req = _require_nonneg_finite("header_loss_t", header_loss_t)
    dht_req = _require_nonneg_finite("dht_t", dht_t)
    hcu_req = _require_nonneg_finite("hcu_req_t", hcu_req_t)
    lo = _require_nonneg_finite("smr_min_t", smr_min_t)
    hi = _require_pos_finite("smr_max_t", smr_max_t)
    ramp_pct = _require_pos_finite("smr_ramp_pct_per_min", smr_ramp_pct_per_min)
    if lo > hi:
        raise ValueError("smr_min_t must be <= smr_max_t")
    if (prev_smr_t is None) != (dt_min is None):
        raise ValueError("prev_smr_t and dt_min must be supplied together")

    for d in extra_demands:
        if not isinstance(d, UtilityDemand):
            raise ValueError(f"Expected UtilityDemand in extra_demands, got {d!r}")
        if d.resource != "H2":
            raise ValueError(
                f"NON_H2_DEMAND: evaluate_h2_ledger accepts only resource='H2', got {d.resource!r} "
                f"for {d.consumer_id!r}"
            )

    reasons: list[str] = []
    smr_bounds_ok = True
    if smr_req < lo:
        smr_bounds_ok = False
        reasons.append("SMR_OUT_OF_BOUNDS")
        reasons.append("SMR_BELOW_MIN_TURNDOWN")
    elif smr_req > hi:
        smr_bounds_ok = False
        reasons.append("SMR_OUT_OF_BOUNDS")
        reasons.append("SMR_ABOVE_MAX_CAP")

    # Check ramp against the UNCLAMPED requested SMR rate. Never clamp upward to smr_min_t.
    smr_ramp_feasible = True
    smr_after_ramp = smr_req
    if prev_smr_t is not None and dt_min is not None:
        prev_val = _require_nonneg_finite("prev_smr_t", prev_smr_t)
        dt_val = _require_nonneg_finite("dt_min", dt_min)
        max_delta = hi * (ramp_pct / 100.0) * dt_val
        delta = smr_req - prev_val
        if abs(delta) > max_delta + 1e-9:
            smr_ramp_feasible = False
            reasons.append("SMR_RAMP_LIMIT_EXCEEDED")
            step = max_delta if delta >= 0.0 else -max_delta
            smr_after_ramp = max(0.0, prev_val + step)

    # Cap supply only downward at nameplate; never fabricate H2 above smr_req or below lo.
    smr_effective = min(smr_after_ramp, hi)
    gross_supply = smr_effective + ref_t

    demands: list[UtilityDemand] = [
        UtilityDemand("NHT", "H2", nht_req, mandatory=True, priority=0),
        UtilityDemand("FCC_HDS", "H2", fds_req, mandatory=True, priority=0),
        UtilityDemand("DHT", "H2", dht_req, mandatory=True, priority=1),
        UtilityDemand("HCU", "H2", hcu_req, mandatory=hcu_mandatory, priority=2),
        *extra_demands,
    ]
    alloc = allocate_shared_utility(gross_supply, loss_req, demands)
    for reason in alloc.disqualification_reasons:
        reasons.append(reason)

    net_plant_supply = gross_supply - nht_req - fds_req
    extra_prior_alloc = 0.0
    for d in extra_demands:
        if d.priority <= 2:
            extra_prior_alloc += alloc.allocated_by_consumer[d.consumer_id]

    hcu_headroom = max(
        0.0,
        gross_supply
        - alloc.effective_loss
        - alloc.allocated_by_consumer["NHT"]
        - alloc.allocated_by_consumer["FCC_HDS"]
        - alloc.allocated_by_consumer["DHT"]
        - extra_prior_alloc,
    )

    total_demand = nht_req + fds_req + loss_req + dht_req + hcu_req
    for d in extra_demands:
        total_demand += d.requested_qty

    limiting = alloc.limiting_constraint
    if alloc.feasible:
        if not smr_bounds_ok:
            limiting = "SMR_BELOW_MIN_TURNDOWN" if smr_req < lo else "SMR_ABOVE_MAX_CAP"
        elif not smr_ramp_feasible:
            limiting = "SMR_RAMP_LIMIT_EXCEEDED"

    feasible = alloc.feasible and smr_bounds_ok and smr_ramp_feasible
    return {
        "provenance_class": "DERIVED",
        "feasible": feasible,
        "status": "FEASIBLE" if feasible else "INFEASIBLE",
        "smr_effective_t_per_day": smr_effective,
        "smr_bounds_ok": smr_bounds_ok,
        "smr_ramp_feasible": smr_ramp_feasible,
        "gross_supply_t_per_day": gross_supply,
        "supply_by_source_t_per_day": {
            "SMR": smr_effective,
            "REFORMER": ref_t,
        },
        "total_demand_t_per_day": total_demand,
        "net_plant_h2_supply_t_per_day": net_plant_supply,
        "hcu_headroom_t_per_day": hcu_headroom,
        "allocated_by_consumer": alloc.allocated_by_consumer,
        "unserved_by_consumer": alloc.unserved_by_consumer,
        "effective_loss_t_per_day": alloc.effective_loss,
        "remaining_supply_t_per_day": alloc.remaining_supply,
        "no_double_allocation": alloc.no_double_allocation,
        "limiting_constraint": limiting,
        "disqualification_reasons": tuple(reasons),
        "allocation": alloc,
    }


def evaluate_utility_cost(
    quantities: Mapping[str, float],
    price_book: UtilityPriceBook,
) -> tuple[str, float | None]:
    """Price consumed utility quantities without ever fabricating ``0.0`` for missing prices.

    Rejects non-string keys, case-variant duplicate keys, and non-finite arithmetic overflow.
    """
    if not isinstance(price_book, UtilityPriceBook):
        raise ValueError(f"Expected UtilityPriceBook, got {price_book!r}")

    normalized: dict[str, float] = {}
    for raw_key, raw_qty in quantities.items():
        if not isinstance(raw_key, str):
            raise ValueError(f"Utility cost key must be str, got {raw_key!r}")
        key = raw_key.lower()
        if key not in PRICE_BOOK_FIELDS:
            raise ValueError(f"Unknown utility cost key: {raw_key!r}")
        if key in normalized:
            raise ValueError(f"DUPLICATE_COST_KEY:{key}")
        normalized[key] = _require_nonneg_finite(f"quantities[{key}]", raw_qty)

    missing_price = False
    total = 0.0
    for key in sorted(normalized):
        qty = normalized[key]
        if qty == 0.0:
            continue
        price = getattr(price_book, key)
        if price is None:
            missing_price = True
            continue
        term = qty * price
        if not math.isfinite(term):
            raise ValueError(f"NONFINITE_COST_TERM:{key}")
        next_total = total - term if key == "sulfur_credit" else total + term
        if not math.isfinite(next_total):
            raise ValueError(f"NONFINITE_COST_TOTAL:{key}")
        total = next_total

    if missing_price:
        return ("UNKNOWN_PRICE", None)
    return ("PRICED", total)


def evaluate_steam_fuel_power_sru_accounts(
    *,
    smr_h2_t_per_day: float,
    steam_demand_t_per_day: float,
    fuel_gas_available_t_per_day: float,
    steam_available_t_per_day: float | None = None,
    fuel_gas_boiler_lhv_ratio: float | None = None,
    fuel_gas_fired_heater_t_per_day: float = 0.0,
    power_demand_mw: float | None = None,
    power_available_mw: float | None = None,
    sulfur_to_sru_t_per_day: float = 0.0,
    h2_consumed_t_per_day: float = 0.0,
    price_book: UtilityPriceBook | None = None,
    boiler_efficiency: float = BOILER_EFFICIENCY,
    smr_gas_per_h2: float = SMR_GAS_PER_H2_KG_PER_KG,
    sru_capacity_t_per_day: float = SRU_CAPACITY_T_PER_DAY,
    sru_recovery_frac: float = SRU_RECOVERY_FRAC,
) -> dict[str, Any]:
    """Compute steam, fuel gas, power, and SRU accounts using design-basis factors.

    Fails closed (``feasible=False``, ``status="UNKNOWN_CONSTRAINTS"``) when required
    utility capacities or intensity factors are missing, and prices allocated consumption
    consistently across fuel gas, steam, and power.
    """
    smr_h2 = _require_nonneg_finite("smr_h2_t_per_day", smr_h2_t_per_day)
    steam_req = _require_nonneg_finite("steam_demand_t_per_day", steam_demand_t_per_day)
    fg_avail = _require_nonneg_finite("fuel_gas_available_t_per_day", fuel_gas_available_t_per_day)
    steam_avail = _require_optional_nonneg("steam_available_t_per_day", steam_available_t_per_day)
    boiler_lhv_ratio = _require_optional_pos("fuel_gas_boiler_lhv_ratio", fuel_gas_boiler_lhv_ratio)
    heater_fg = _require_nonneg_finite("fuel_gas_fired_heater_t_per_day", fuel_gas_fired_heater_t_per_day)
    pwr_req = _require_optional_nonneg("power_demand_mw", power_demand_mw)
    pwr_avail = _require_optional_nonneg("power_available_mw", power_available_mw)
    s_to_sru = _require_nonneg_finite("sulfur_to_sru_t_per_day", sulfur_to_sru_t_per_day)
    h2_used = _require_nonneg_finite("h2_consumed_t_per_day", h2_consumed_t_per_day)
    eta_boiler = _require_pos_finite("boiler_efficiency", boiler_efficiency)
    if eta_boiler > 1.0:
        raise ValueError(f"boiler_efficiency must be <= 1.0, got {eta_boiler!r}")
    smr_ratio = _require_pos_finite("smr_gas_per_h2", smr_gas_per_h2)
    sru_cap = _require_pos_finite("sru_capacity_t_per_day", sru_capacity_t_per_day)
    sru_rec = _require_nonneg_finite("sru_recovery_frac", sru_recovery_frac)
    if sru_rec > 1.0:
        raise ValueError(f"sru_recovery_frac must be <= 1.0, got {sru_rec!r}")
    book = price_book if price_book is not None else UtilityPriceBook()

    reasons: list[str] = []
    missing_factors: list[str] = []
    unserved: dict[str, float] = {}
    limiting: str | None = None

    # 1. SMR feed + fuel gas and fuel-gas header allocation
    smr_gas_t = smr_h2 * smr_ratio
    boiler_fg_t: float | None = None
    if boiler_lhv_ratio is not None:
        boiler_fg_t = (steam_req * boiler_lhv_ratio) / eta_boiler
    elif steam_req > 0.0:
        missing_factors.append("fuel_gas_boiler_lhv_ratio")

    fg_demands = [
        UtilityDemand("SMR_GAS", "FUEL_GAS", smr_gas_t, mandatory=True, priority=0),
        UtilityDemand("FIRED_HEATERS", "FUEL_GAS", heater_fg, mandatory=True, priority=0),
    ]
    if boiler_fg_t is not None:
        fg_demands.append(UtilityDemand("BOILER_FUEL", "FUEL_GAS", boiler_fg_t, mandatory=True, priority=1))
    fg_alloc = allocate_shared_utility(fg_avail, 0.0, fg_demands)
    for k, v in fg_alloc.unserved_by_consumer.items():
        if v > 0.0:
            unserved[k] = v
    reasons.extend(fg_alloc.disqualification_reasons)
    if fg_alloc.limiting_constraint is not None and limiting is None:
        limiting = fg_alloc.limiting_constraint

    # 2. Steam header account (fail closed when steam demand > 0 and supply is unknown)
    steam_alloc: AllocationResult | None = None
    steam_check_ok = False
    if steam_avail is not None:
        steam_alloc = allocate_shared_utility(
            steam_avail,
            0.0,
            [UtilityDemand("STEAM_HEADER", "STEAM", steam_req, mandatory=True, priority=0)],
        )
        steam_check_ok = steam_alloc.feasible
        for k, v in steam_alloc.unserved_by_consumer.items():
            if v > 0.0:
                unserved[k] = v
        reasons.extend(steam_alloc.disqualification_reasons)
        if steam_alloc.limiting_constraint is not None and limiting is None:
            limiting = steam_alloc.limiting_constraint
    elif steam_req == 0.0:
        steam_check_ok = True
    else:
        missing_factors.append("steam_available_t_per_day")

    # 3. Power account (fail closed when either intensity or supply is unknown)
    power_alloc: AllocationResult | None = None
    power_check_ok = False
    if pwr_req is None and pwr_avail is None:
        missing_factors.append("power_intensity_mw")
    elif pwr_req is not None and pwr_avail is not None:
        power_alloc = allocate_shared_utility(
            pwr_avail,
            0.0,
            [UtilityDemand("PLANT_POWER", "POWER", pwr_req, mandatory=True, priority=0)],
        )
        power_check_ok = power_alloc.feasible
        for k, v in power_alloc.unserved_by_consumer.items():
            if v > 0.0:
                unserved[k] = v
        reasons.extend(power_alloc.disqualification_reasons)
        if power_alloc.limiting_constraint is not None and limiting is None:
            limiting = power_alloc.limiting_constraint
    else:
        missing_factors.append("power_supply_or_demand_mw")

    # 4. SRU capacity and recovery account
    sru_feasible = s_to_sru <= sru_cap
    sru_processed = min(s_to_sru, sru_cap)
    sulfur_recovered = sru_processed * sru_rec
    sulfur_unprocessed = max(0.0, s_to_sru - sru_cap)
    tail_sulfur_slip = sru_processed * (1.0 - sru_rec)
    if not sru_feasible:
        reasons.append("SRU_CAPACITY_EXCEEDED")
        unserved["SRU"] = sulfur_unprocessed
        if limiting is None:
            limiting = "SRU_CAPACITY_EXCEEDED"

    for mf in missing_factors:
        reasons.append(f"MISSING_FACTOR:{mf}")
        if limiting is None:
            limiting = f"MISSING_FACTOR:{mf}"

    # 5. Pricing: use ALLOCATED quantities consistently across fuel gas, steam, and power.
    total_fg_consumed = sum(fg_alloc.allocated_by_consumer.values())
    steam_consumed = (
        sum(steam_alloc.allocated_by_consumer.values()) if steam_alloc is not None else 0.0
    )
    power_consumed_mwh = (
        sum(power_alloc.allocated_by_consumer.values()) * 24.0 if power_alloc is not None else 0.0
    )
    qty_map: dict[str, float] = {
        "h2": h2_used,
        "steam": steam_consumed,
        "fuel_gas": total_fg_consumed,
        "power": power_consumed_mwh,
        "sulfur_credit": sulfur_recovered,
    }
    cost_status, total_cost_usd = evaluate_utility_cost(qty_map, book)
    if missing_factors:
        cost_status = "UNKNOWN_PRICE"
        total_cost_usd = None

    known_constraints_ok = (
        fg_alloc.feasible
        and (steam_alloc.feasible if steam_alloc is not None else True)
        and (power_alloc.feasible if power_alloc is not None else True)
        and sru_feasible
    )
    feasible = known_constraints_ok and steam_check_ok and power_check_ok and not missing_factors
    if not known_constraints_ok:
        status = "INFEASIBLE"
    elif missing_factors:
        status = "UNKNOWN_CONSTRAINTS"
    else:
        status = "FEASIBLE"

    return {
        "provenance_class": "DERIVED",
        "feasible": feasible,
        "status": status,
        "limiting_constraint": limiting,
        "unserved_by_consumer": unserved,
        "disqualification_reasons": tuple(reasons),
        "missing_intensity_factors": tuple(missing_factors),
        "parameters": {
            "boiler_efficiency": eta_boiler,
            "smr_gas_per_h2": smr_ratio,
            "sru_capacity_t_per_day": sru_cap,
            "sru_recovery_frac": sru_rec,
        },
        "smr_gas_t_per_day": smr_gas_t,
        "boiler_fuel_gas_t_per_day": boiler_fg_t,
        "h2_consumed_t_per_day": h2_used,
        "fuel_gas_allocation": asdict(fg_alloc),
        "steam_allocation": asdict(steam_alloc) if steam_alloc is not None else None,
        "power_allocation": asdict(power_alloc) if power_alloc is not None else None,
        "sru": {
            "capacity_t_per_day": sru_cap,
            "recovery_frac": sru_rec,
            "sulfur_in_t_per_day": s_to_sru,
            "sulfur_processed_t_per_day": sru_processed,
            "sulfur_recovered_t_per_day": sulfur_recovered,
            "tail_sulfur_slip_t_per_day": tail_sulfur_slip,
            "unprocessed_sulfur_t_per_day": sulfur_unprocessed,
            "feasible": sru_feasible,
        },
        "cost_status": cost_status,
        "total_cost_usd": total_cost_usd,
    }


def min_capacity_bound(bounds: Mapping[str, float]) -> tuple[str, float]:
    """Pure-Python binding-cap selector: tightening any bound never raises capacity (V22)."""
    if not bounds:
        raise ValueError("bounds must be non-empty")
    clean: dict[str, float] = {}
    for k in sorted(bounds):
        _require_nonempty_id("bound_name", k)
        clean[k] = _require_nonneg_finite(f"bounds[{k}]", bounds[k])
    binding = min(clean, key=lambda name: clean[name])
    return (binding, clean[binding])


def evaluate_hcu_independent_bounds(
    requested_feed_bbl_per_day: float = 30000.0,
    *,
    feed_sg_60_60: float = 0.910,
    mech_cap_bbl_per_day: float = 40000.0,
    compressor_circ_fraction: float = 0.75,
    h2_allocable_t_per_day: float = 125.0,
    feed_available_t_per_day: float | None = None,
    downstream_cap_t_per_day: float | None = None,
    quench_cap_t_per_day: float | None = None,
    extra_bounds_t_per_day: Mapping[str, float] | None = None,
    p1_bar: float = 130.0,
    p2_bar: float = 160.0,
    t1_k: float = 320.0,
    mw_gas_kg_kmol: float = 5.5,
    z_avg: float = 1.03,
    k_gamma: float = 1.38,
    eta_p: float = 0.76,
    fixture_mode: bool = True,
) -> dict[str, Any]:
    """Wrap EQ-05 HCU evaluation + GPSA §13 polytropic head with tightening monotonicity (V22).

    ``extra_bounds_t_per_day`` can only tighten existing physical HCU caps via ``min(...)``
    and never relax them. Rejects unphysical ``compressor_circ_fraction > 1.0``,
    ``k_gamma <= 1.0``, and ``p2_bar < p1_bar``.
    """
    from generators import equations as eq

    req_bbl = _require_nonneg_finite("requested_feed_bbl_per_day", requested_feed_bbl_per_day)
    circ_frac = _require_pos_finite("compressor_circ_fraction", compressor_circ_fraction)
    if circ_frac > 1.0:
        raise ValueError(f"compressor_circ_fraction must be in (0, 1], got {circ_frac!r}")
    p1 = _require_pos_finite("p1_bar", p1_bar)
    p2 = _require_pos_finite("p2_bar", p2_bar)
    if p2 < p1:
        raise ValueError(f"p2_bar ({p2}) must be >= p1_bar ({p1})")
    gamma = _require_pos_finite("k_gamma", k_gamma)
    if gamma <= 1.0:
        raise ValueError(f"k_gamma must be > 1.0, got {gamma!r}")

    hcu_res = eq.hcu_evaluate(
        requested_feed_bbl_per_day=req_bbl,
        feed_sg_60_60=_require_pos_finite("feed_sg_60_60", feed_sg_60_60),
        mech_cap_bbl_per_day=_require_nonneg_finite("mech_cap_bbl_per_day", mech_cap_bbl_per_day),
        compressor_circ_fraction=circ_frac,
        h2_allocable_t_per_day=_require_nonneg_finite("h2_allocable_t_per_day", h2_allocable_t_per_day),
        feed_available_t_per_day=_require_optional_nonneg("feed_available_t_per_day", feed_available_t_per_day),
        downstream_cap_t_per_day=_require_optional_nonneg("downstream_cap_t_per_day", downstream_cap_t_per_day),
        quench_cap_t_per_day=_require_optional_nonneg("quench_cap_t_per_day", quench_cap_t_per_day),
        fixture_mode=fixture_mode,
    )
    hp_j_kg = eq.hcu_polytropic_head_j_kg(
        p1_bar=p1,
        p2_bar=p2,
        t1_k=_require_pos_finite("t1_k", t1_k),
        mw_gas_kg_kmol=_require_pos_finite("mw_gas_kg_kmol", mw_gas_kg_kmol),
        z_avg=_require_pos_finite("z_avg", z_avg),
        k_gamma=gamma,
        eta_p=_require_pos_finite("eta_p", eta_p),
    )

    bounds = dict(hcu_res["bounds_t_per_day"])
    if extra_bounds_t_per_day:
        for k, v in extra_bounds_t_per_day.items():
            _require_nonempty_id("extra_bound_name", k)
            val = _require_nonneg_finite(f"extra_bounds_t_per_day[{k}]", v)
            # Never allow extra bounds to relax an existing physical HCU cap.
            bounds[k] = min(bounds[k], val) if k in bounds else val

    binding, max_feed_t = min_capacity_bound(bounds)
    req_t = eq.volume_bbl_to_mass_kg(req_bbl, feed_sg_60_60) / 1000.0
    feasible = req_t <= max_feed_t + 1e-9
    return {
        "provenance_class": "DERIVED",
        "feasible": feasible,
        "status": "FEASIBLE" if feasible else "INFEASIBLE",
        "binding_constraint": binding,
        "bounds_t_per_day": bounds,
        "max_feed_t_per_day": max_feed_t,
        "requested_feed_t_per_day": req_t,
        "polytropic_head_j_kg": hp_j_kg,
        "hcu_result": hcu_res,
    }


def sweep_fcc_108_envelope(
    feed_t_per_day: float | None = None,
    *,
    feed_sg_60_60: float = FCC_DEFAULT_FEED_SG,
    max_feed_bbl_per_day: float = FCC_MAX_FEED_BBL_PER_DAY,
    t_rxr_values: Sequence[float] = (495.0, 522.5, 550.0),
    t_regen_values: Sequence[float] = (670.0, 705.0, 740.0),
    cat_to_oil_values: Sequence[float] = (4.0, 6.5, 9.0),
    w_ccr_values: Sequence[float] = (0.0, 0.05, 0.12, 0.25),
) -> dict[str, Any]:
    """Run the deterministic 108-case FCC envelope sweep over EQ-06 (V23).

    Grid dimensions: 3 ``T_rxr`` x 3 ``T_regen`` x 3 ``cat_to_oil`` x 4 ``w_ccr_feed`` = 108.
    Verifies nonnegative lump fractions summing to ``1.0`` within ``1e-9``,
    ``energy_residual_rel <= 1e-4`` on every heat-feasible corner, and coke burn
    ``<= 0.07 * max_feed_t(30,000 bpd)`` for feasibility.
    """
    from generators import equations as eq

    sg = _require_pos_finite("feed_sg_60_60", feed_sg_60_60)
    max_bbl = _require_pos_finite("max_feed_bbl_per_day", max_feed_bbl_per_day)
    if feed_t_per_day is None:
        feed_t = eq.volume_bbl_to_mass_kg(FCC_NOMINAL_FEED_BBL_PER_DAY, sg) / 1000.0
    else:
        feed_t = _require_nonneg_finite("feed_t_per_day", feed_t_per_day)

    max_feed_t = eq.volume_bbl_to_mass_kg(max_bbl, sg) / 1000.0
    coke_ceiling_t = FCC_MAX_COKE_WT_FRAC * max_feed_t

    cases: list[dict[str, Any]] = []
    feasible_count = 0
    coke_exceeded_count = 0
    heat_deficit_count = 0
    max_sum_error = 0.0
    max_energy_residual_heat_feasible = 0.0
    all_lumps_nonneg_and_sum_ok = True
    all_heat_feasible_energy_ok = True

    for tr in t_rxr_values:
        for tg in t_regen_values:
            for cto in cat_to_oil_values:
                for ccr in w_ccr_values:
                    res = eq.fcc_evaluate(
                        feed_t_per_day=feed_t,
                        w_ccr_feed=ccr,
                        t_rxr_c=tr,
                        t_regen_c=tg,
                        cat_to_oil=cto,
                        max_feed_bbl_per_day=max_bbl,
                        feed_sg_60_60=sg,
                    )
                    lumps = res["lumps"]
                    sum_err = abs(float(lumps["sum"]) - 1.0)
                    nonneg_ok = all(float(lumps[k]) >= 0.0 for k in ("y_A", "y_B", "y_C", "y_D"))
                    if not nonneg_ok or sum_err > 1e-9:
                        all_lumps_nonneg_and_sum_ok = False
                    if sum_err > max_sum_error:
                        max_sum_error = sum_err

                    coke_t = float(res["streams_t_per_day"]["coke_burned"])
                    coke_ok = coke_t <= coke_ceiling_t + 1e-9
                    heat_ok = bool(res["heat_balance_feasible"])
                    e_res = float(res["energy_residual_rel"])
                    if heat_ok:
                        if e_res > max_energy_residual_heat_feasible:
                            max_energy_residual_heat_feasible = e_res
                        if e_res > 1e-4:
                            all_heat_feasible_energy_ok = False
                    else:
                        heat_deficit_count += 1
                    if not coke_ok:
                        coke_exceeded_count += 1
                    if bool(res["feasible"]):
                        feasible_count += 1

                    reject_reasons: list[str] = []
                    if not coke_ok:
                        reject_reasons.append("COKE_CEILING_EXCEEDED")
                    if not heat_ok:
                        reject_reasons.append("HEAT_DEFICIT")
                    if feed_t > max_feed_t + 1e-9:
                        reject_reasons.append("FEED_CEILING_EXCEEDED")

                    cases.append(
                        {
                            "t_rxr_c": tr,
                            "t_regen_c": tg,
                            "cat_to_oil": cto,
                            "w_ccr_feed": ccr,
                            "feasible": bool(res["feasible"]),
                            "heat_balance_feasible": heat_ok,
                            "coke_burned_t_per_day": coke_t,
                            "coke_ceiling_ok": coke_ok,
                            "lump_sum_error": sum_err,
                            "lumps_nonneg": nonneg_ok,
                            "energy_residual_rel": e_res,
                            "rejection_reasons": tuple(reject_reasons),
                        }
                    )

    return {
        "provenance_class": "SYNTHETIC",
        "case_count": len(cases),
        "feed_t_per_day": feed_t,
        "max_feed_t_per_day": max_feed_t,
        "coke_ceiling_t_per_day": coke_ceiling_t,
        "feasible_count": feasible_count,
        "coke_exceeded_count": coke_exceeded_count,
        "heat_deficit_count": heat_deficit_count,
        "max_lump_sum_error": max_sum_error,
        "max_energy_residual_heat_feasible": max_energy_residual_heat_feasible,
        "all_lumps_nonneg_and_sum_ok": all_lumps_nonneg_and_sum_ok,
        "all_heat_feasible_energy_ok": all_heat_feasible_energy_ok,
        "cases": cases,
    }


def check_plan_route_and_treatment(
    *,
    grade: str,
    route: str,
    treatment: str,
    contains_untreated_lsr: bool = False,
    contains_unhydrotreated_lco: bool = False,
) -> tuple[bool, tuple[str, ...]]:
    """Enforce approved Refinery A routes and treatment eligibility (blocking bypass/untreated)."""
    reasons: list[str] = []
    if contains_untreated_lsr is not False:
        reasons.append("UNTREATED_LSR_FORBIDDEN")
    if contains_unhydrotreated_lco is not False:
        reasons.append("UNHYDROTREATED_LCO_FORBIDDEN")
    if grade not in APPROVED_ROUTES_BY_GRADE:
        reasons.append(f"INVALID_GRADE:{grade}")
        return (False, tuple(reasons))

    if not isinstance(route, str) or not route or route != route.strip() or any(ch.isspace() for ch in route):
        reasons.append("INVALID_ROUTE")
    else:
        route_upper = route.upper()
        if "BYPASS" in route_upper or "UNAPPROVED" in route_upper or route_upper not in APPROVED_ROUTES_BY_GRADE[grade]:
            reasons.append(f"UNAPPROVED_ROUTE:{route}")

    if not isinstance(treatment, str) or not treatment or treatment != treatment.strip():
        reasons.append("INVALID_TREATMENT")
    else:
        treat_upper = treatment.upper()
        if any(tok in treat_upper for tok in _FORBIDDEN_TREATMENT_TOKENS):
            reasons.append(f"FORBIDDEN_TREATMENT:{treatment}")
        elif treat_upper not in APPROVED_TREATMENTS_BY_GRADE[grade]:
            reasons.append(f"UNAPPROVED_TREATMENT:{treatment}")

    return (not reasons, tuple(reasons))


def _extract_const_multiplier(binop: ast.BinOp) -> float | None:
    if not isinstance(binop.op, ast.Mult):
        return None
    for side in (binop.right, binop.left):
        if isinstance(side, ast.Constant) and type(side.value) in (int, float):
            return float(side.value)
    return None


def detect_world_kernel_factor_discrepancies(
    design_basis_path: Path = DESIGN_BASIS_PATH,
    world_kernel_path: Path = WORLD_KERNEL_PATH,
) -> tuple[dict[str, Any], ...]:
    """Compare hardcoded NHT and FCC HDS uptake factors in ``world_kernel.py`` vs YAML.

    Fails closed with ``ValueError`` if either factor cannot be extracted from
    ``world_kernel.py`` so silent AST drift cannot hide discrepancies.
    """
    import yaml

    basis = yaml.safe_load(design_basis_path.read_text(encoding="utf-8"))
    units_by_id = {u["id"]: u for u in basis["units"]}
    yaml_nht = float(units_by_id["5D"]["h2_uptake_wt_frac"])
    yaml_fds = float(units_by_id["5B"]["h2_uptake_wt_frac"])

    source = world_kernel_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(world_kernel_path))
    found: dict[str, float] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            target = node.targets[0].id
            if target in ("nht_h2_t", "fcc_hds_h2_t") and isinstance(node.value, ast.BinOp):
                mult = _extract_const_multiplier(node.value)
                if mult is not None:
                    found[target] = mult

    # Regex fallback if AST shape changes (read-only inspection).
    if "nht_h2_t" not in found:
        m = re.search(r"nht_h2_t\s*=\s*heavy_naphtha_t\s*\*\s*([0-9.eE+-]+)", source)
        if m:
            found["nht_h2_t"] = float(m.group(1))
    if "fcc_hds_h2_t" not in found:
        m = re.search(r'fcc_hds_h2_t\s*=\s*fcc\["streams_t_per_day"\]\["fcc_naphtha"\]\s*\*\s*([0-9.eE+-]+)', source)
        if m:
            found["fcc_hds_h2_t"] = float(m.group(1))

    discrepancies: list[dict[str, Any]] = []
    checks = (
        ("5D", "NHT", "nht_h2_t", yaml_nht),
        ("5B", "FCC_HDS", "fcc_hds_h2_t", yaml_fds),
    )
    for unit_id, label, var_name, yaml_val in checks:
        kernel_val = found.get(var_name)
        if kernel_val is None:
            raise ValueError(
                f"FACTOR_EXTRACTION_FAILED:{var_name} in {world_kernel_path}"
            )
        if abs(kernel_val - yaml_val) > 1e-12:
            discrepancies.append(
                {
                    "unit_id": unit_id,
                    "parameter": f"{label}_h2_uptake_wt_frac",
                    "world_kernel_var": var_name,
                    "world_kernel_value": kernel_val,
                    "design_basis_yaml_value": yaml_val,
                    "delta": kernel_val - yaml_val,
                    "relative_diff_pct": 100.0 * (kernel_val - yaml_val) / yaml_val,
                    "source_status": "UNMUTATED_FROZEN_BASELINE",
                }
            )
    return tuple(discrepancies)


def audit_monthly_plan_constraints(
    month_index: int | str | None = None,
    *,
    outage_unit: str | None = None,
    price_book: UtilityPriceBook | None = None,
    smr_h2_t_per_day: float = 107.0,
    reformer_h2_t_per_day: float = 73.0,
    nht_h2_t_per_day: float = 5.0,
    fcc_hds_h2_t_per_day: float = 5.0,
    h2_header_loss_t_per_day: float = 5.0,
    dht_h2_t_per_day: float = 40.0,
    fuel_gas_available_t_per_day: float = 450.0,
    sulfur_to_sru_t_per_day: float = 120.0,
) -> dict[str, Any]:
    """Trace M01 (or M01..M12) against EQ-04 cuts, H2/utilities, routes, HCU, and nominal FCC.

    Never mutates frozen baseline files. Reports ``LAGGED_CUTS`` vs EQ-04 ``nominal_design``
    deltas, blendstock/residue shortfalls from ``assay_cut_balance``, explicit outage
    impacts (for validated units ``6/SMR``, ``4B/HCU``, ``4A/FCC``, ``5A/DHT``),
    ``UNKNOWN_PRICE`` / ``UNKNOWN_CONSTRAINTS`` when D08 prices or intensity factors are
    missing, and live ``world_kernel.py`` vs ``refinery_a_design_basis.yaml`` factor
    discrepancies.
    """
    from generators import equations as eq
    from generators.ppc018_world_alignment import MONTHLY_OPERATING_CALENDAR
    from intelligence.optimization.backcasting import assay_cut_balance, nominal_design
    from intelligence.optimization.planning_lp import LAGGED_CUTS, PlanningLPInputs, solve_planning_lp

    norm_outage: str | None = None
    if outage_unit is not None:
        if not isinstance(outage_unit, str) or not outage_unit.strip():
            raise ValueError(f"INVALID_OUTAGE_UNIT:{outage_unit!r}")
        norm_outage = outage_unit.strip().upper()
        if norm_outage not in SUPPORTED_OUTAGE_UNITS:
            raise ValueError(
                f"UNKNOWN_OUTAGE_UNIT:{outage_unit!r}; supported: {sorted(SUPPORTED_OUTAGE_UNITS)}"
            )

    design_bytes = DESIGN_BASIS_PATH.read_bytes()
    basis, nom_rates = nominal_design(design_bytes)
    discrepancies = detect_world_kernel_factor_discrepancies()

    lagged_vs_eq04: dict[str, dict[str, Any]] = {}
    for cut_name in ("VGO", "NAPHTHA", "KEROSENE", "AGO", "VACUUM_RESIDUE"):
        lag = getattr(LAGGED_CUTS, cut_name)
        nom = getattr(nom_rates, cut_name)
        lagged_vs_eq04[cut_name] = {
            "lagged": lag,
            "eq04_nominal": nom,
            "delta": tuple(l - n for l, n in zip(lag, nom)),
        }

    selected: list[dict[str, Any]]
    if month_index is None:
        selected = list(MONTHLY_OPERATING_CALENDAR)
    elif isinstance(month_index, int) and not isinstance(month_index, bool):
        selected = [m for m in MONTHLY_OPERATING_CALENDAR if m["idx"] == month_index]
        if not selected:
            raise ValueError(f"month_index out of range 1..12: {month_index!r}")
    elif isinstance(month_index, str):
        code = month_index.strip().upper()
        selected = [m for m in MONTHLY_OPERATING_CALENDAR if m["code"] == code]
        if not selected:
            raise ValueError(f"Unknown month code: {month_index!r}")
    else:
        raise ValueError(f"Invalid month_index: {month_index!r}")

    book = price_book if price_book is not None else UtilityPriceBook()
    report_provenance = "SCENARIO_ASSUMPTION" if norm_outage is not None else "DERIVED"

    reports: list[PlanResourceReport] = []
    month_records: list[dict[str, Any]] = []
    shortfall_months: list[str] = []

    for m in selected:
        hcu_max = 0.0 if norm_outage in ("4B", "HCU") else m["hcu_bpd"]
        fcc_max = 0.0 if norm_outage in ("4A", "FCC") else m["fcc_bpd"]
        eff_smr = 0.0 if norm_outage in ("6", "SMR") else smr_h2_t_per_day
        eff_dht_h2 = 0.0 if norm_outage in ("5A", "DHT") else dht_h2_t_per_day

        lp_in = PlanningLPInputs(
            case_id=f"MONTHLY-{m['code']}",
            branch_id=f"ops-{m['ym']}",
            price_bob=m["p_bob"],
            price_ulsd=m["p_ulsd"],
            price_crude_med=m["p_med"],
            cdu_max_bpd=m["cdu_bpd"],
            hcu_max_bpd=hcu_max,
            fcc_max_bpd=fcc_max,
            bob_rvp_max_psi=m["bob_rvp_cap_psi"],
        )
        lp_res = solve_planning_lp(lp_in)

        cut_balance: dict[str, Any] = {}
        shortfalls: dict[str, float] = {}
        inventory_delta: dict[str, float] = {}
        hcu_req_h2_t = 0.0
        hcu_feed_bpd = 0.0
        fcc_feed_bpd = 0.0
        ulsd_prod_bpd = 0.0
        reasons: list[str] = []
        unserved: dict[str, float] = {}
        limiting: str | None = None

        if norm_outage is not None:
            reasons.append(f"UNIT_OUTAGE:{norm_outage}")
            if norm_outage in ("6", "SMR"):
                limiting = "OUTAGE:SMR"
            elif norm_outage in ("4B", "HCU"):
                limiting = "OUTAGE:HCU"
                inventory_delta["OUTAGE_CAPACITY_LOSS_BPD"] = -m["hcu_bpd"]
            elif norm_outage in ("4A", "FCC"):
                limiting = "OUTAGE:FCC"
                inventory_delta["OUTAGE_CAPACITY_LOSS_BPD"] = -m["fcc_bpd"]
            elif norm_outage in ("5A", "DHT"):
                limiting = "OUTAGE:DHT"

        if lp_res["feasibility_status"] != "FEASIBLE" or lp_res["setpoints"] is None:
            reasons.append(f"PLANNING_LP_{lp_res['feasibility_status']}")
            if limiting is None:
                limiting = f"PLANNING_LP_{lp_res['feasibility_status']}"
        else:
            sp = lp_res["setpoints"]
            hcu_req_h2_t = float(sp["h2_used_hcu_t_per_day"])
            hcu_feed_bpd = float(sp["hcu_feed_bpd"])
            fcc_feed_bpd = float(sp["fcc_feed_bpd"])
            ulsd_prod_bpd = float(sp["ulsd_bpd"])
            cut_balance = assay_cut_balance(sp, lp_in, basis)
            for cut_name, rec in cut_balance.items():
                delta_bbl = float(rec["available_bpd"]) - float(rec["required_bpd"])
                inventory_delta[cut_name] = delta_bbl
                if not rec["covered"]:
                    sf = float(rec["shortfall_bpd"])
                    shortfalls[cut_name] = sf
                    unserved[f"CUT:{cut_name}"] = sf
            if shortfalls:
                shortfall_months.append(m["code"])
                reasons.append("ASSAY_CUT_SHORTFALL")
                if limiting is None:
                    worst_cut = max(shortfalls, key=lambda k: shortfalls[k])
                    limiting = f"ASSAY_CUT_SHORTFALL:{worst_cut}"

        # When SMR is down, treat planned HCU H2 as mandatory so the outage forces h2_ledger infeasible.
        h2_ledger = evaluate_h2_ledger(
            smr_t=eff_smr,
            reformer_t=reformer_h2_t_per_day,
            nht_t=nht_h2_t_per_day,
            fcc_hds_t=fcc_hds_h2_t_per_day,
            header_loss_t=h2_header_loss_t_per_day,
            dht_t=eff_dht_h2,
            hcu_req_t=hcu_req_h2_t,
            smr_min_t=0.0 if norm_outage in ("6", "SMR") else SMR_MIN_H2_T_PER_DAY,
            hcu_mandatory=(norm_outage in ("6", "SMR") and hcu_req_h2_t > 0.0),
        )
        for k, v in h2_ledger["unserved_by_consumer"].items():
            if v > 0.0:
                unserved[f"H2:{k}"] = v
        for r in h2_ledger["disqualification_reasons"]:
            if r not in reasons:
                reasons.append(r)
        if not h2_ledger["feasible"] and limiting is None:
            limiting = h2_ledger["limiting_constraint"]

        inventory_delta["H2_HEADROOM_T_PER_DAY"] = float(h2_ledger["hcu_headroom_t_per_day"])

        # Evaluate HCU independent bounds and nominal FCC check for the scheduled feeds.
        hcu_check = evaluate_hcu_independent_bounds(
            requested_feed_bbl_per_day=hcu_feed_bpd,
            compressor_circ_fraction=1.0,
            h2_allocable_t_per_day=float(h2_ledger["hcu_headroom_t_per_day"]),
            mech_cap_bbl_per_day=hcu_max,
        )
        if not hcu_check["feasible"]:
            reasons.append("HCU_BOUNDS_EXCEEDED")
            if limiting is None:
                limiting = hcu_check["binding_constraint"]

        fcc_feed_t = eq.volume_bbl_to_mass_kg(fcc_feed_bpd, FCC_DEFAULT_FEED_SG) / 1000.0
        fcc_check = eq.fcc_evaluate(
            feed_t_per_day=fcc_feed_t,
            w_ccr_feed=0.012,
            max_feed_bbl_per_day=FCC_MAX_FEED_BBL_PER_DAY,
            feed_sg_60_60=FCC_DEFAULT_FEED_SG,
        )
        if not fcc_check["feasible"]:
            reasons.append("FCC_ENVELOPE_EXCEEDED")
            if limiting is None:
                limiting = "FCC_ENVELOPE_EXCEEDED"

        util_acct = evaluate_steam_fuel_power_sru_accounts(
            smr_h2_t_per_day=float(h2_ledger["smr_effective_t_per_day"]),
            steam_demand_t_per_day=0.0,
            fuel_gas_available_t_per_day=fuel_gas_available_t_per_day,
            sulfur_to_sru_t_per_day=sulfur_to_sru_t_per_day,
            h2_consumed_t_per_day=sum(h2_ledger["allocated_by_consumer"].values()),
            price_book=book,
        )
        for k, v in util_acct["unserved_by_consumer"].items():
            if v > 0.0:
                unserved[f"UTIL:{k}"] = v
        for r in util_acct["disqualification_reasons"]:
            if r not in reasons:
                reasons.append(r)
        if not util_acct["feasible"] and limiting is None:
            limiting = util_acct["limiting_constraint"]

        # Route & treatment eligibility: DHT outage makes scheduled ULSD unhydrotreated.
        dht_down_with_ulsd = norm_outage in ("5A", "DHT") and ulsd_prod_bpd > 0.0
        route_ok_u, r_u = check_plan_route_and_treatment(
            grade="ULSD",
            route="TK-301->TERM-01",
            treatment="UNHYDROTREATED_LCO" if dht_down_with_ulsd else "DHT_HYDROTREATED",
            contains_unhydrotreated_lco=dht_down_with_ulsd,
        )
        if dht_down_with_ulsd:
            unserved["ULSD:DHT_OUTAGE"] = ulsd_prod_bpd
        route_ok_g, r_g = check_plan_route_and_treatment(
            grade="REGULAR", route="TK-303->TERM-01", treatment="NHT_TREATED"
        )
        for r in (*r_u, *r_g):
            if r not in reasons:
                reasons.append(r)

        feasible = (
            lp_res["feasibility_status"] == "FEASIBLE"
            and not shortfalls
            and bool(h2_ledger["feasible"])
            and bool(hcu_check["feasible"])
            and bool(fcc_check["feasible"])
            and bool(util_acct["feasible"])
            and route_ok_u
            and route_ok_g
        )

        report = PlanResourceReport(
            feasible=feasible,
            limiting_constraint=limiting,
            unserved_by_consumer=unserved,
            inventory_delta=inventory_delta,
            utility_ledgers={
                "h2": {k: v for k, v in h2_ledger.items() if k != "allocation"},
                "utilities": util_acct,
                "hcu_bounds": {k: v for k, v in hcu_check.items() if k != "hcu_result"},
                "fcc_nominal": {
                    "feasible": bool(fcc_check["feasible"]),
                    "heat_balance_feasible": bool(fcc_check["heat_balance_feasible"]),
                    "coke_burned_t_per_day": float(fcc_check["streams_t_per_day"]["coke_burned"]),
                    "energy_residual_rel": float(fcc_check["energy_residual_rel"]),
                },
                "cut_balance": cut_balance,
                "shortfalls_bpd": shortfalls,
            },
            cost_status=util_acct["cost_status"],
            total_cost_usd=util_acct["total_cost_usd"],
            disqualification_reasons=tuple(reasons),
            factor_discrepancies=discrepancies,
            provenance_class=report_provenance,
        )
        reports.append(report)
        month_records.append(
            {
                "code": m["code"],
                "ym": m["ym"],
                "season": m["season"],
                "outage_unit": norm_outage,
                "shortfalls_bpd": shortfalls,
                "report": report,
            }
        )

    return {
        "provenance_class": "SCENARIO_ASSUMPTION",
        "months": month_records,
        "reports": reports,
        "shortfall_months": tuple(shortfall_months),
        "any_shortfall": bool(shortfall_months),
        "lagged_vs_eq04_cut_deltas": lagged_vs_eq04,
        "factor_discrepancies": discrepancies,
        "eq_reference_constants": {
            "boiler_efficiency": BOILER_EFFICIENCY,
            "smr_gas_per_h2": SMR_GAS_PER_H2_KG_PER_KG,
            "sru_capacity_t_per_day": SRU_CAPACITY_T_PER_DAY,
            "sru_recovery_frac": SRU_RECOVERY_FRAC,
            "rho_water_60f": eq.RHO_WATER_60F_KG_M3,
        },
    }
