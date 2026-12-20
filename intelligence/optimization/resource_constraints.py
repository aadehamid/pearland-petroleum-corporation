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
from types import MappingProxyType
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
DEFAULT_CONSTRAINED_H2_KWARGS: Mapping[str, float] = MappingProxyType(
    {
        "smr_h2_t_per_day": 107.0,
        "reformer_h2_t_per_day": 73.0,
        "nht_h2_t_per_day": 5.0,
        "fcc_hds_h2_t_per_day": 5.0,
        "h2_header_loss_t_per_day": 5.0,
        "dht_h2_t_per_day": 40.0,
        "smr_min_t_per_day": SMR_MIN_H2_T_PER_DAY,
    }
)


def _normalize_outage_unit(outage_unit: Any) -> str | None:
    if outage_unit is None:
        return None
    if not isinstance(outage_unit, str) or not outage_unit.strip():
        raise ValueError(f"INVALID_OUTAGE_UNIT:{outage_unit!r}")
    norm = outage_unit.strip().upper()
    if norm not in SUPPORTED_OUTAGE_UNITS:
        raise ValueError(
            f"UNKNOWN_OUTAGE_UNIT:{outage_unit!r}; supported: {sorted(SUPPORTED_OUTAGE_UNITS)}"
        )
    return norm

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
UTILITY_BASIS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_utility_basis.yaml"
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
class UtilityBasis:
    """Validated additive Refinery A steam, fuel-gas, and power basis parameters."""

    steam_intensity_t_per_kbbl: float
    steam_available_t_per_day: float
    fuel_gas_boiler_lhv_ratio: float
    fuel_gas_available_t_per_day: float
    power_intensity_mw_per_kbbl: float
    power_available_mw: float
    provenance_class: str = "SCENARIO_ASSUMPTION"

    def __post_init__(self) -> None:
        _require_pos_finite("steam_intensity_t_per_kbbl", self.steam_intensity_t_per_kbbl)
        _require_pos_finite("steam_available_t_per_day", self.steam_available_t_per_day)
        _require_pos_finite("fuel_gas_boiler_lhv_ratio", self.fuel_gas_boiler_lhv_ratio)
        _require_pos_finite("fuel_gas_available_t_per_day", self.fuel_gas_available_t_per_day)
        _require_pos_finite("power_intensity_mw_per_kbbl", self.power_intensity_mw_per_kbbl)
        _require_pos_finite("power_available_mw", self.power_available_mw)
        if self.provenance_class not in ALLOWED_PROVENANCE_CLASSES:
            raise ValueError(
                f"provenance_class must be one of {sorted(ALLOWED_PROVENANCE_CLASSES)}, "
                f"got {self.provenance_class!r}"
            )

    def to_solver_kwargs(self) -> dict[str, float]:
        """Return keyword arguments accepted by ``solve_constrained_planning_lp``."""
        return {
            "steam_intensity_t_per_kbbl": self.steam_intensity_t_per_kbbl,
            "steam_available_t_per_day": self.steam_available_t_per_day,
            "fuel_gas_boiler_lhv_ratio": self.fuel_gas_boiler_lhv_ratio,
            "fuel_gas_available_t_per_day": self.fuel_gas_available_t_per_day,
            "power_intensity_mw_per_kbbl": self.power_intensity_mw_per_kbbl,
            "power_available_mw": self.power_available_mw,
        }


def validate_utility_basis(
    basis: UtilityBasis,
    *,
    nominal_cdu_kbbl: float = 180.0,
    max_cdu_kbbl: float = 190.0,
    smr_max_h2_t_per_day: float = SMR_MAX_H2_T_PER_DAY,
    smr_gas_per_h2: float = SMR_GAS_PER_H2_KG_PER_KG,
    boiler_efficiency: float = BOILER_EFFICIENCY,
) -> tuple[bool, tuple[str, ...]]:
    """Verify via exact ``Fraction`` arithmetic that utility capacities cover CDU/SMR envelopes."""
    if not isinstance(basis, UtilityBasis):
        raise ValueError(f"Expected UtilityBasis, got {basis!r}")
    nom_kbbl = _require_pos_finite("nominal_cdu_kbbl", nominal_cdu_kbbl)
    max_kbbl = _require_pos_finite("max_cdu_kbbl", max_cdu_kbbl)
    if nom_kbbl > max_kbbl:
        raise ValueError(f"nominal_cdu_kbbl ({nom_kbbl}) must be <= max_cdu_kbbl ({max_kbbl})")
    smr_max = _require_nonneg_finite("smr_max_h2_t_per_day", smr_max_h2_t_per_day)
    smr_ratio = _require_pos_finite("smr_gas_per_h2", smr_gas_per_h2)
    eta_b = _require_pos_finite("boiler_efficiency", boiler_efficiency)
    if eta_b > 1.0:
        raise ValueError(f"boiler_efficiency must be <= 1.0, got {eta_b!r}")

    reasons: list[str] = []
    steam_int = Fraction(basis.steam_intensity_t_per_kbbl)
    steam_cap = Fraction(basis.steam_available_t_per_day)
    pwr_int = Fraction(basis.power_intensity_mw_per_kbbl)
    pwr_cap = Fraction(basis.power_available_mw)
    lhv_ratio = Fraction(basis.fuel_gas_boiler_lhv_ratio)
    fg_cap = Fraction(basis.fuel_gas_available_t_per_day)
    smr_fg_max = Fraction(smr_max) * Fraction(smr_ratio)
    eta_frac = Fraction(eta_b)

    if steam_int * Fraction(nom_kbbl) > steam_cap:
        reasons.append("STEAM_BASIS_INSUFFICIENT_AT_NOMINAL")
    if steam_int * Fraction(max_kbbl) > steam_cap:
        reasons.append("STEAM_BASIS_INSUFFICIENT_AT_MAX")
    if pwr_int * Fraction(nom_kbbl) > pwr_cap:
        reasons.append("POWER_BASIS_INSUFFICIENT_AT_NOMINAL")
    if pwr_int * Fraction(max_kbbl) > pwr_cap:
        reasons.append("POWER_BASIS_INSUFFICIENT_AT_MAX")

    boiler_fg_nom = (steam_int * Fraction(nom_kbbl) * lhv_ratio) / eta_frac
    boiler_fg_max = (steam_int * Fraction(max_kbbl) * lhv_ratio) / eta_frac
    if smr_fg_max + boiler_fg_nom > fg_cap:
        reasons.append("FUEL_GAS_BASIS_INSUFFICIENT_AT_NOMINAL")
    if smr_fg_max + boiler_fg_max > fg_cap:
        reasons.append("FUEL_GAS_BASIS_INSUFFICIENT_AT_MAX")

    return (not reasons, tuple(reasons))


UTILITY_BASIS_KEYS = frozenset(
    {
        "steam_intensity_t_per_kbbl",
        "steam_available_t_per_day",
        "fuel_gas_boiler_lhv_ratio",
        "fuel_gas_available_t_per_day",
        "power_intensity_mw_per_kbbl",
        "power_available_mw",
    }
)


def normalize_utility_basis_kwargs(
    utility_basis: Mapping[str, Any],
    *,
    validate_envelope: bool = True,
) -> dict[str, float]:
    """Strictly validate a mapping containing exactly the 6 ``UtilityBasis`` keys."""
    if not isinstance(validate_envelope, bool):
        raise ValueError(f"validate_envelope must be bool, got {validate_envelope!r}")
    if not isinstance(utility_basis, Mapping):
        raise ValueError(f"utility_basis must be a mapping, got {type(utility_basis).__name__}")
    raw_keys = set(utility_basis.keys())
    if raw_keys != UTILITY_BASIS_KEYS:
        missing = sorted(UTILITY_BASIS_KEYS - raw_keys)
        extra = sorted(raw_keys - UTILITY_BASIS_KEYS)
        raise ValueError(
            f"INVALID_UTILITY_BASIS_KEYS: missing={missing} extra={extra}"
        )
    basis = UtilityBasis(
        steam_intensity_t_per_kbbl=utility_basis["steam_intensity_t_per_kbbl"],
        steam_available_t_per_day=utility_basis["steam_available_t_per_day"],
        fuel_gas_boiler_lhv_ratio=utility_basis["fuel_gas_boiler_lhv_ratio"],
        fuel_gas_available_t_per_day=utility_basis["fuel_gas_available_t_per_day"],
        power_intensity_mw_per_kbbl=utility_basis["power_intensity_mw_per_kbbl"],
        power_available_mw=utility_basis["power_available_mw"],
    )
    if validate_envelope:
        ok, reasons = validate_utility_basis(basis)
        if not ok:
            raise ValueError(f"INVALID_UTILITY_BASIS:{','.join(reasons)}")
    return basis.to_solver_kwargs()


def load_refinery_a_utility_basis(
    path: Path = UTILITY_BASIS_PATH,
    *,
    validate_envelope: bool = True,
) -> dict[str, float]:
    """Lazy-load and validate the additive ``SCENARIO_ASSUMPTION`` utility basis YAML."""
    import yaml

    if not isinstance(validate_envelope, bool):
        raise ValueError(f"validate_envelope must be bool, got {validate_envelope!r}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError(f"Utility basis YAML must be a mapping: {path}")
    basis = UtilityBasis(
        steam_intensity_t_per_kbbl=raw["steam_intensity_t_per_kbbl"],
        steam_available_t_per_day=raw["steam_available_t_per_day"],
        fuel_gas_boiler_lhv_ratio=raw["fuel_gas_boiler_lhv_ratio"],
        fuel_gas_available_t_per_day=raw["fuel_gas_available_t_per_day"],
        power_intensity_mw_per_kbbl=raw["power_intensity_mw_per_kbbl"],
        power_available_mw=raw["power_available_mw"],
        provenance_class=str(raw.get("provenance_class", "")),
    )
    if validate_envelope:
        ok, reasons = validate_utility_basis(basis)
        if not ok:
            raise ValueError(f"INVALID_UTILITY_BASIS:{','.join(reasons)}")
    return basis.to_solver_kwargs()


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
    """Return the greatest IEEE-754 float64 <= ``target`` (non-negative, O(1))."""
    if target <= 0:
        return 0.0
    try:
        val = float(target)
    except OverflowError:
        return sys.float_info.max
    if not math.isfinite(val):
        return sys.float_info.max
    # float(target) rounds to nearest float64, so at most one step down reaches <= target.
    if val > 0.0 and Fraction(val) > target:
        val = math.nextafter(val, 0.0)
    return val


def verify_allocation_conservation(
    available: float,
    loss: float,
    allocation_pairs: Sequence[tuple[str, float]],
) -> tuple[bool, tuple[str, ...]]:
    """Reject duplicate consumers, negative allocations, and any supply over-commitment.

    Uses exact ``fractions.Fraction`` accounting plus ``math.fsum`` so the check is
    order-independent and immune to float64 rounding or overflow masking.
    """
    avail = _require_nonneg_finite("available", available)
    loss_val = _require_nonneg_finite("loss", loss)
    reasons: list[str] = []
    seen: set[str] = set()
    exact_alloc = Fraction(0)
    finite_vals: list[float] = []
    for consumer_id, qty in allocation_pairs:
        _require_nonempty_id("consumer_id", consumer_id)
        if consumer_id in seen:
            reasons.append(f"DOUBLE_ALLOCATION_CONSUMER:{consumer_id}")
        seen.add(consumer_id)
        q = _require_finite_float(f"allocation[{consumer_id}]", qty)
        if q < 0.0:
            reasons.append(f"NEGATIVE_ALLOCATION:{consumer_id}")
        else:
            exact_alloc += Fraction(q)
            finite_vals.append(q)
    effective_loss = min(avail, loss_val)
    try:
        fsum_total = math.fsum([*finite_vals, effective_loss])
    except OverflowError:
        fsum_total = math.inf
    if not math.isfinite(fsum_total) or exact_alloc + Fraction(effective_loss) > Fraction(avail):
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
    avail_exact = Fraction(avail)
    loss_exact = Fraction(effective_loss)
    budget_exact = max(Fraction(0), avail_exact - loss_exact)
    rem_exact = budget_exact

    # Group strictly by ascending priority, sorting keys deterministically inside each tier.
    tiers: dict[int, list[UtilityDemand]] = {}
    for d in clean_demands:
        tiers.setdefault(d.priority, []).append(d)

    for prio in sorted(tiers):
        group = sorted(tiers[prio], key=lambda x: x.consumer_id)
        group_req_exact = sum((Fraction(d.requested_qty) for d in group), Fraction(0))

        if group_req_exact == 0:
            for d in group:
                allocated[d.consumer_id] = 0.0
                unserved[d.consumer_id] = 0.0
            continue

        if rem_exact >= group_req_exact:
            for d in group:
                allocated[d.consumer_id] = d.requested_qty
                unserved[d.consumer_id] = 0.0
            rem_exact -= group_req_exact
        elif rem_exact <= 0:
            for d in group:
                allocated[d.consumer_id] = 0.0
                unserved[d.consumer_id] = d.requested_qty
        else:
            # Exact rational proportional fair share rounded down per consumer so the
            # tier sum is strictly <= rem_exact, order-independent, and overflow-safe.
            # This tier is unsatisfied, so zero rem_exact so rounding dust never leaks lower.
            for d in group:
                share_exact = (rem_exact * Fraction(d.requested_qty)) / group_req_exact
                share = _float_down_from_fraction(min(Fraction(d.requested_qty), share_exact))
                allocated[d.consumer_id] = share
                unserved[d.consumer_id] = max(0.0, d.requested_qty - share)
            rem_exact = Fraction(0)

    # Exact, order-independent conservation verification and defense-in-depth trim.
    ordered_ids = sorted(allocated)
    total_exact = sum((Fraction(allocated[cid]) for cid in ordered_ids), Fraction(0))
    if total_exact > budget_exact:
        trim_demands = sorted(
            clean_demands,
            key=lambda d: (d.priority, 0 if d.mandatory else 1, d.consumer_id),
            reverse=True,
        )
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
        total_exact = sum((Fraction(allocated[cid]) for cid in ordered_ids), Fraction(0))

    remaining_supply = _float_down_from_fraction(max(Fraction(0), budget_exact - total_exact))
    try:
        fsum_total = math.fsum([*(allocated[cid] for cid in ordered_ids), effective_loss])
    except OverflowError:
        fsum_total = math.inf
    no_double_alloc = math.isfinite(fsum_total) and (total_exact + loss_exact <= avail_exact)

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
    higher_unserved = any(
        alloc.unserved_by_consumer[d.consumer_id] > 0.0
        for d in demands
        if d.priority < 2
    )
    peer_extra_unserved = any(
        alloc.unserved_by_consumer[d.consumer_id] > 0.0
        for d in extra_demands
        if d.priority == 2
    )
    if gross_supply < loss_req or higher_unserved:
        hcu_headroom = 0.0
    elif peer_extra_unserved:
        hcu_headroom = alloc.allocated_by_consumer["HCU"]
    else:
        prior_exact = sum(
            (
                Fraction(alloc.allocated_by_consumer[d.consumer_id])
                for d in demands
                if d.priority < 2 or (d.priority == 2 and d.consumer_id != "HCU")
            ),
            Fraction(0),
        )
        hcu_headroom = _float_down_from_fraction(
            max(
                Fraction(0),
                Fraction(gross_supply) - Fraction(alloc.effective_loss) - prior_exact,
            )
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
    steam_demand_t_per_day: float | None = None,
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
    steam_req = _require_optional_nonneg("steam_demand_t_per_day", steam_demand_t_per_day)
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
    if steam_req is None:
        missing_factors.append("steam_demand_t_per_day")
    elif boiler_lhv_ratio is not None:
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

    # 2. Steam header account (fail closed when steam demand or supply is unknown)
    steam_alloc: AllocationResult | None = None
    steam_check_ok = False
    if steam_req is None:
        steam_check_ok = False
    elif steam_avail is not None:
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

    if not isinstance(fixture_mode, bool):
        raise ValueError(f"fixture_mode must be bool, got {fixture_mode!r}")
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


def _lp_crude_sulfur_t_per_bbl(
    basis: Mapping[str, Any],
    *,
    cuts_routed_to_sru: tuple[str, ...] = ("VGO", "AGO"),
) -> tuple[float, float, float]:
    """Compute removed-acid-gas sulfur coefficient (t S / bbl crude) for light, medium, heavy.

    Uses the design-basis cut yields, densities, and sulfur wt% for the hydrotreated cuts
    routed to SRU (``VGO`` and ``AGO`` normally, ``VGO`` only during a DHT outage) so SRU
    sulfur loading tracks the actual LP crude slate rather than a hardcoded constant.
    """
    from generators import equations as eq

    grade_ids = ("ASSAY-LIGHT-SWEET", "ASSAY-MEDIUM-SOUR", "ASSAY-HEAVY-SOUR")
    by_id = {str(a["id"]): a for a in basis["crude_assays"]}
    coeffs: list[float] = []
    for gid in grade_ids:
        assay = by_id[gid]
        cuts = {str(c["name"]): c for c in assay["cuts"]}
        s_t_per_bbl = 0.0
        for cname in cuts_routed_to_sru:
            cut = cuts[cname]
            vol_bbl = float(cut["vol_pct"]) / 100.0
            sg = float(cut["sg_60_60"])
            s_frac = float(cut["sulfur_wt_pct"]) / 100.0
            mass_t = eq.volume_bbl_to_mass_kg(vol_bbl, sg) / 1000.0
            s_t_per_bbl += mass_t * s_frac
        coeffs.append(s_t_per_bbl)
    return (coeffs[0], coeffs[1], coeffs[2])


def _resolve_utility_basis_defaults(
    *,
    use_default_utility_basis: bool,
    fuel_gas_available_t_per_day: float | None,
    steam_intensity_t_per_kbbl: float | None,
    steam_available_t_per_day: float | None,
    fuel_gas_boiler_lhv_ratio: float | None,
    power_intensity_mw_per_kbbl: float | None,
    power_available_mw: float | None,
) -> tuple[float, float | None, float | None, float | None, float | None, float | None]:
    """Fill completely omitted steam, power, or fuel-gas groups from the utility-basis YAML."""
    if not isinstance(use_default_utility_basis, bool):
        raise ValueError(
            f"use_default_utility_basis must be bool, got {use_default_utility_basis!r}"
        )
    if use_default_utility_basis:
        ub = load_refinery_a_utility_basis()
        if (
            steam_intensity_t_per_kbbl is None
            and steam_available_t_per_day is None
            and fuel_gas_boiler_lhv_ratio is None
        ):
            steam_intensity_t_per_kbbl = ub["steam_intensity_t_per_kbbl"]
            steam_available_t_per_day = ub["steam_available_t_per_day"]
            fuel_gas_boiler_lhv_ratio = ub["fuel_gas_boiler_lhv_ratio"]
        if power_intensity_mw_per_kbbl is None and power_available_mw is None:
            power_intensity_mw_per_kbbl = ub["power_intensity_mw_per_kbbl"]
            power_available_mw = ub["power_available_mw"]
        if fuel_gas_available_t_per_day is None:
            fuel_gas_available_t_per_day = ub["fuel_gas_available_t_per_day"]
    elif fuel_gas_available_t_per_day is None:
        fuel_gas_available_t_per_day = 450.0
    return (
        fuel_gas_available_t_per_day,
        steam_intensity_t_per_kbbl,
        steam_available_t_per_day,
        fuel_gas_boiler_lhv_ratio,
        power_intensity_mw_per_kbbl,
        power_available_mw,
    )


def compute_constrained_lp_input_digest(
    base_lp_input_digest: str,
    *,
    outage_unit: str | None = None,
    smr_h2_t_per_day: float = DEFAULT_CONSTRAINED_H2_KWARGS["smr_h2_t_per_day"],
    reformer_h2_t_per_day: float = DEFAULT_CONSTRAINED_H2_KWARGS["reformer_h2_t_per_day"],
    nht_h2_t_per_day: float = DEFAULT_CONSTRAINED_H2_KWARGS["nht_h2_t_per_day"],
    fcc_hds_h2_t_per_day: float = DEFAULT_CONSTRAINED_H2_KWARGS["fcc_hds_h2_t_per_day"],
    h2_header_loss_t_per_day: float = DEFAULT_CONSTRAINED_H2_KWARGS["h2_header_loss_t_per_day"],
    dht_h2_t_per_day: float = DEFAULT_CONSTRAINED_H2_KWARGS["dht_h2_t_per_day"],
    smr_min_t_per_day: float = DEFAULT_CONSTRAINED_H2_KWARGS["smr_min_t_per_day"],
    fuel_gas_available_t_per_day: float | None = None,
    heater_fuel_gas_t_per_day: float = 0.0,
    steam_intensity_t_per_kbbl: float | None = None,
    steam_available_t_per_day: float | None = None,
    fuel_gas_boiler_lhv_ratio: float | None = None,
    power_intensity_mw_per_kbbl: float | None = None,
    power_available_mw: float | None = None,
    sru_capacity_t_per_day: float = SRU_CAPACITY_T_PER_DAY,
    use_nominal_eq04_cuts: bool = True,
    use_default_utility_basis: bool = True,
) -> str:
    """Compute the canonical SHA-256 input digest for ``solve_constrained_planning_lp``."""
    import hashlib
    import json

    _require_nonempty_id("base_lp_input_digest", base_lp_input_digest)
    norm_outage = _normalize_outage_unit(outage_unit)
    if not isinstance(use_nominal_eq04_cuts, bool):
        raise ValueError(
            f"use_nominal_eq04_cuts must be bool, got {use_nominal_eq04_cuts!r}"
        )
    (
        fuel_gas_available_t_per_day,
        steam_intensity_t_per_kbbl,
        steam_available_t_per_day,
        fuel_gas_boiler_lhv_ratio,
        power_intensity_mw_per_kbbl,
        power_available_mw,
    ) = _resolve_utility_basis_defaults(
        use_default_utility_basis=use_default_utility_basis,
        fuel_gas_available_t_per_day=fuel_gas_available_t_per_day,
        steam_intensity_t_per_kbbl=steam_intensity_t_per_kbbl,
        steam_available_t_per_day=steam_available_t_per_day,
        fuel_gas_boiler_lhv_ratio=fuel_gas_boiler_lhv_ratio,
        power_intensity_mw_per_kbbl=power_intensity_mw_per_kbbl,
        power_available_mw=power_available_mw,
    )
    payload = {
        "base_lp_input_digest": base_lp_input_digest,
        "outage_unit": norm_outage,
        "smr_h2_t_per_day": _require_nonneg_finite("smr_h2_t_per_day", smr_h2_t_per_day),
        "reformer_h2_t_per_day": _require_nonneg_finite("reformer_h2_t_per_day", reformer_h2_t_per_day),
        "nht_h2_t_per_day": _require_nonneg_finite("nht_h2_t_per_day", nht_h2_t_per_day),
        "fcc_hds_h2_t_per_day": _require_nonneg_finite("fcc_hds_h2_t_per_day", fcc_hds_h2_t_per_day),
        "h2_header_loss_t_per_day": _require_nonneg_finite("h2_header_loss_t_per_day", h2_header_loss_t_per_day),
        "dht_h2_t_per_day": _require_nonneg_finite("dht_h2_t_per_day", dht_h2_t_per_day),
        "smr_min_t_per_day": _require_nonneg_finite("smr_min_t_per_day", smr_min_t_per_day),
        "fuel_gas_available_t_per_day": _require_nonneg_finite("fuel_gas_available_t_per_day", fuel_gas_available_t_per_day),
        "heater_fuel_gas_t_per_day": _require_nonneg_finite("heater_fuel_gas_t_per_day", heater_fuel_gas_t_per_day),
        "steam_intensity_t_per_kbbl": _require_optional_nonneg("steam_intensity_t_per_kbbl", steam_intensity_t_per_kbbl),
        "steam_available_t_per_day": _require_optional_nonneg("steam_available_t_per_day", steam_available_t_per_day),
        "fuel_gas_boiler_lhv_ratio": _require_optional_pos("fuel_gas_boiler_lhv_ratio", fuel_gas_boiler_lhv_ratio),
        "power_intensity_mw_per_kbbl": _require_optional_nonneg("power_intensity_mw_per_kbbl", power_intensity_mw_per_kbbl),
        "power_available_mw": _require_optional_nonneg("power_available_mw", power_available_mw),
        "sru_capacity_t_per_day": _require_pos_finite("sru_capacity_t_per_day", sru_capacity_t_per_day),
        "use_nominal_eq04_cuts": use_nominal_eq04_cuts,
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()


def solve_constrained_planning_lp(
    inputs: Any,
    *,
    outage_unit: str | None = None,
    smr_h2_t_per_day: float = DEFAULT_CONSTRAINED_H2_KWARGS["smr_h2_t_per_day"],
    reformer_h2_t_per_day: float = DEFAULT_CONSTRAINED_H2_KWARGS["reformer_h2_t_per_day"],
    nht_h2_t_per_day: float = DEFAULT_CONSTRAINED_H2_KWARGS["nht_h2_t_per_day"],
    fcc_hds_h2_t_per_day: float = DEFAULT_CONSTRAINED_H2_KWARGS["fcc_hds_h2_t_per_day"],
    h2_header_loss_t_per_day: float = DEFAULT_CONSTRAINED_H2_KWARGS["h2_header_loss_t_per_day"],
    dht_h2_t_per_day: float = DEFAULT_CONSTRAINED_H2_KWARGS["dht_h2_t_per_day"],
    smr_min_t_per_day: float = DEFAULT_CONSTRAINED_H2_KWARGS["smr_min_t_per_day"],
    fuel_gas_available_t_per_day: float | None = None,
    heater_fuel_gas_t_per_day: float = 0.0,
    steam_intensity_t_per_kbbl: float | None = None,
    steam_available_t_per_day: float | None = None,
    fuel_gas_boiler_lhv_ratio: float | None = None,
    power_intensity_mw_per_kbbl: float | None = None,
    power_available_mw: float | None = None,
    sru_capacity_t_per_day: float = SRU_CAPACITY_T_PER_DAY,
    use_nominal_eq04_cuts: bool = True,
    use_default_utility_basis: bool = True,
) -> dict[str, Any]:
    """Solve the Refinery A Planning LP with pre-solve H2, EQ-04 cut, SRU, and utility caps.

    Unlike the deliberately reduced baseline ``solve_planning_lp`` (kept untouched for
    UC-3 backcasting tests), this solver pushes header H2 headroom, SMR/HCU/FCC outages,
    EQ-04 assay cuts, hydrotreated-cut SRU sulfur, fuel gas, and steam/power intensity
    caps directly into the Pyomo + HiGHS optimization model so an over-committed plan is
    either curtailed or disqualified as ``INFEASIBLE`` before returning setpoints.

    When ``use_default_utility_basis=True`` (the default), any completely omitted steam,
    power, or fuel-gas cap group is loaded from ``fixtures/golden/refinery_a_utility_basis.yaml``
    (``SCENARIO_ASSUMPTION``). Partially supplied steam or power groups still fail closed
    with ``MISSING_FACTOR:*``. Pass ``use_default_utility_basis=False`` to run without
    loading YAML defaults (e.g. for missing-factor diagnostic audits).
    """
    from dataclasses import replace

    import pyomo.environ as pyo

    from intelligence.optimization.backcasting import assay_cut_balance, nominal_design
    from intelligence.optimization.planning_lp import (
        BOB_BASE_PSI,
        BUTANE_PSI,
        planning_problem,
    )

    norm_outage = _normalize_outage_unit(outage_unit)
    if not isinstance(use_nominal_eq04_cuts, bool):
        raise ValueError(
            f"use_nominal_eq04_cuts must be bool, got {use_nominal_eq04_cuts!r}"
        )
    (
        fuel_gas_available_t_per_day,
        steam_intensity_t_per_kbbl,
        steam_available_t_per_day,
        fuel_gas_boiler_lhv_ratio,
        power_intensity_mw_per_kbbl,
        power_available_mw,
    ) = _resolve_utility_basis_defaults(
        use_default_utility_basis=use_default_utility_basis,
        fuel_gas_available_t_per_day=fuel_gas_available_t_per_day,
        steam_intensity_t_per_kbbl=steam_intensity_t_per_kbbl,
        steam_available_t_per_day=steam_available_t_per_day,
        fuel_gas_boiler_lhv_ratio=fuel_gas_boiler_lhv_ratio,
        power_intensity_mw_per_kbbl=power_intensity_mw_per_kbbl,
        power_available_mw=power_available_mw,
    )

    smr_h2_t_per_day = _require_nonneg_finite("smr_h2_t_per_day", smr_h2_t_per_day)
    reformer_h2_t_per_day = _require_nonneg_finite("reformer_h2_t_per_day", reformer_h2_t_per_day)
    nht_h2_t_per_day = _require_nonneg_finite("nht_h2_t_per_day", nht_h2_t_per_day)
    fcc_hds_h2_t_per_day = _require_nonneg_finite("fcc_hds_h2_t_per_day", fcc_hds_h2_t_per_day)
    h2_header_loss_t_per_day = _require_nonneg_finite("h2_header_loss_t_per_day", h2_header_loss_t_per_day)
    dht_h2_t_per_day = _require_nonneg_finite("dht_h2_t_per_day", dht_h2_t_per_day)

    smr_h2_val = _require_nonneg_finite("smr_h2_t_per_day", smr_h2_t_per_day)
    ref_h2_val = _require_nonneg_finite("reformer_h2_t_per_day", reformer_h2_t_per_day)
    nht_h2_val = _require_nonneg_finite("nht_h2_t_per_day", nht_h2_t_per_day)
    fcc_hds_val = _require_nonneg_finite("fcc_hds_h2_t_per_day", fcc_hds_h2_t_per_day)
    loss_h2_val = _require_nonneg_finite("h2_header_loss_t_per_day", h2_header_loss_t_per_day)
    dht_h2_val = _require_nonneg_finite("dht_h2_t_per_day", dht_h2_t_per_day)
    smr_min_val = _require_nonneg_finite("smr_min_t_per_day", smr_min_t_per_day)
    steam_int = _require_optional_nonneg("steam_intensity_t_per_kbbl", steam_intensity_t_per_kbbl)
    steam_cap = _require_optional_nonneg("steam_available_t_per_day", steam_available_t_per_day)
    boiler_lhv = _require_optional_pos("fuel_gas_boiler_lhv_ratio", fuel_gas_boiler_lhv_ratio)
    pwr_int = _require_optional_nonneg("power_intensity_mw_per_kbbl", power_intensity_mw_per_kbbl)
    pwr_cap = _require_optional_nonneg("power_available_mw", power_available_mw)
    fg_cap = _require_nonneg_finite("fuel_gas_available_t_per_day", fuel_gas_available_t_per_day)
    heater_fg = _require_nonneg_finite("heater_fuel_gas_t_per_day", heater_fuel_gas_t_per_day)
    sru_cap = _require_pos_finite("sru_capacity_t_per_day", sru_capacity_t_per_day)

    eff_smr = 0.0 if norm_outage in ("6", "SMR") else smr_h2_val
    eff_smr_min = 0.0 if norm_outage in ("6", "SMR") else smr_min_val
    eff_dht = 0.0 if norm_outage in ("5A", "DHT") else dht_h2_val

    # 1. Pre-solve H2 header availability constrains the LP directly.
    pre_h2 = evaluate_h2_ledger(
        smr_t=eff_smr,
        reformer_t=ref_h2_val,
        nht_t=nht_h2_val,
        fcc_hds_t=fcc_hds_val,
        header_loss_t=loss_h2_val,
        dht_t=eff_dht,
        hcu_req_t=0.0,
        smr_min_t=eff_smr_min,
        hcu_mandatory=False,
    )
    pre_h2_headroom = float(pre_h2["hcu_headroom_t_per_day"])

    basis, nom_rates = nominal_design(DESIGN_BASIS_PATH.read_bytes())
    dht_outage = norm_outage in ("5A", "DHT")
    s_l, s_m, s_h = _lp_crude_sulfur_t_per_bbl(
        basis, cuts_routed_to_sru=("VGO",) if dht_outage else ("VGO", "AGO")
    )

    eff_inputs = replace(
        inputs,
        hcu_max_bpd=0.0 if norm_outage in ("4B", "HCU") else inputs.hcu_max_bpd,
        fcc_max_bpd=0.0 if norm_outage in ("4A", "FCC") else inputs.fcc_max_bpd,
        h2_hcu_headroom_t_per_day=min(inputs.h2_hcu_headroom_t_per_day, pre_h2_headroom),
        cut_yields=nom_rates if use_nominal_eq04_cuts else inputs.cut_yields,
    )

    constrained_input_digest = compute_constrained_lp_input_digest(
        eff_inputs.input_digest(),
        outage_unit=norm_outage,
        smr_h2_t_per_day=smr_h2_val,
        reformer_h2_t_per_day=ref_h2_val,
        nht_h2_t_per_day=nht_h2_val,
        fcc_hds_h2_t_per_day=fcc_hds_val,
        h2_header_loss_t_per_day=loss_h2_val,
        dht_h2_t_per_day=dht_h2_val,
        smr_min_t_per_day=smr_min_val,
        fuel_gas_available_t_per_day=fg_cap,
        heater_fuel_gas_t_per_day=heater_fg,
        steam_intensity_t_per_kbbl=steam_int,
        steam_available_t_per_day=steam_cap,
        fuel_gas_boiler_lhv_ratio=boiler_lhv,
        power_intensity_mw_per_kbbl=pwr_int,
        power_available_mw=pwr_cap,
        sru_capacity_t_per_day=sru_cap,
        use_nominal_eq04_cuts=use_nominal_eq04_cuts,
        use_default_utility_basis=False,
    )
    prov_class = "SCENARIO_ASSUMPTION" if norm_outage is not None else "ESTIMATED"

    missing_factors: list[str] = []
    partial_missing: list[str] = []
    any_steam = (steam_int is not None) or (steam_cap is not None) or (boiler_lhv is not None)
    if steam_int is None:
        missing_factors.append("steam_intensity_t_per_kbbl")
        if any_steam:
            partial_missing.append("steam_intensity_t_per_kbbl")
    elif any_steam:
        if steam_cap is None:
            missing_factors.append("steam_available_t_per_day")
            partial_missing.append("steam_available_t_per_day")
        if boiler_lhv is None:
            missing_factors.append("fuel_gas_boiler_lhv_ratio")
            partial_missing.append("fuel_gas_boiler_lhv_ratio")
    any_power = (pwr_int is not None) or (pwr_cap is not None)
    if pwr_int is None:
        missing_factors.append("power_intensity_mw_per_kbbl")
        if any_power:
            partial_missing.append("power_intensity_mw_per_kbbl")
    elif pwr_cap is None:
        missing_factors.append("power_available_mw")
        partial_missing.append("power_available_mw")

    def _build_result(
        *,
        feasibility_status: str,
        termination_condition: str,
        margin_usd_per_day: float | None,
        setpoints: dict[str, float] | None,
        reasons: list[str],
        cut_bal: dict[str, Any],
        all_cuts_ok: bool,
        sulfur_val: float | None,
        steam_val: float | None,
        power_val: float | None,
        smr_needed: float,
        h2_consumed: float | None,
    ) -> dict[str, Any]:
        return {
            "case_id": eff_inputs.case_id,
            "branch_id": eff_inputs.branch_id,
            "method_class": "CONSTRAINED_PLANNING_LP",
            "outage_unit": norm_outage,
            "provenance_class": prov_class,
            "output_provenance_class": "ESTIMATED",
            "feasibility_status": feasibility_status,
            "termination_condition": termination_condition,
            "margin_usd_per_day": margin_usd_per_day,
            "setpoints": setpoints,
            "pre_h2_headroom_t_per_day": pre_h2_headroom,
            "effective_h2_headroom_t_per_day": eff_inputs.h2_hcu_headroom_t_per_day,
            "pre_h2_ledger": {k: v for k, v in pre_h2.items() if k != "allocation"},
            "missing_intensity_factors": tuple(missing_factors),
            "disqualification_reasons": tuple(reasons),
            "assay_cut_balance": cut_bal,
            "all_cuts_covered": all_cuts_ok,
            "sulfur_to_sru_t_per_day": sulfur_val,
            "steam_demand_t_per_day": steam_val,
            "power_demand_mw": power_val,
            "smr_h2_needed_t_per_day": smr_needed,
            "h2_consumed_t_per_day": h2_consumed,
            "raw_lp_input_digest": inputs.input_digest(),
            "base_lp_input_digest": eff_inputs.input_digest(),
            "input_digest": constrained_input_digest,
        }

    # Populate disqualification reasons up front and fail closed on any partial steam/power inputs.
    disqual_reasons: list[str] = list(pre_h2["disqualification_reasons"])
    for mf in partial_missing:
        tag = f"MISSING_FACTOR:{mf}"
        if tag not in disqual_reasons:
            disqual_reasons.append(tag)
    if partial_missing:
        return _build_result(
            feasibility_status="INFEASIBLE",
            termination_condition=f"missing_{partial_missing[0]}",
            margin_usd_per_day=None,
            setpoints=None,
            reasons=list(dict.fromkeys(disqual_reasons)),
            cut_bal={},
            all_cuts_ok=False,
            sulfur_val=None,
            steam_val=None,
            power_val=None,
            smr_needed=0.0,
            h2_consumed=None,
        )

    # Pre-check minimum required SMR H2 & fuel gas (exact Fraction parity with evaluate_h2_ledger),
    # including mandatory H2/HCU floor and minimum boiler fuel gas (even under SMR outage).
    mandatory_h2_exact = (
        Fraction(nht_h2_val) + Fraction(fcc_hds_val) + Fraction(loss_h2_val) + Fraction(eff_dht)
    )
    mandatory_h2_t = float(nht_h2_val + fcc_hds_val + loss_h2_val + eff_dht)
    reformer_t = float(ref_h2_val)
    min_hcu_bpd = (
        float(eff_inputs.fixed_hcu_bpd)
        if eff_inputs.fixed_hcu_bpd is not None
        else float(eff_inputs.hcu_min_bpd)
    )
    min_hcu_h2_t = (min_hcu_bpd / 1000.0) * float(eff_inputs.hcu_h2_intensity_t_per_kbbl)
    min_smr_req_exact = (
        Fraction(0)
        if norm_outage in ("6", "SMR")
        else max(Fraction(eff_smr_min), mandatory_h2_exact + Fraction(min_hcu_h2_t) - Fraction(ref_h2_val))
    )
    min_smr_req = float(min_smr_req_exact)
    min_cdu_kbbl = float(eff_inputs.cdu_min_bpd) / 1000.0
    min_boiler_fg = (
        (float(steam_int * min_cdu_kbbl) * boiler_lhv) / BOILER_EFFICIENCY
        if (steam_int is not None and boiler_lhv is not None)
        else 0.0
    )

    if norm_outage not in ("6", "SMR") and Fraction(eff_smr) < Fraction(eff_smr_min):
        return _build_result(
            feasibility_status="INFEASIBLE",
            termination_condition="pre_solve_smr_bounds_infeasible",
            margin_usd_per_day=None,
            setpoints=None,
            reasons=list(dict.fromkeys([*disqual_reasons, "SMR_BELOW_MIN_TURNDOWN"])),
            cut_bal={},
            all_cuts_ok=False,
            sulfur_val=None,
            steam_val=None,
            power_val=None,
            smr_needed=0.0,
            h2_consumed=None,
        )

    if (
        norm_outage not in ("6", "SMR")
        and mandatory_h2_exact + Fraction(min_hcu_h2_t) > Fraction(float(eff_smr + ref_h2_val))
    ):
        disqual_reasons.append("MANDATORY_H2_SHORTFALL")
        return _build_result(
            feasibility_status="INFEASIBLE",
            termination_condition="pre_solve_h2_header_infeasible",
            margin_usd_per_day=None,
            setpoints=None,
            reasons=list(dict.fromkeys(disqual_reasons)),
            cut_bal={},
            all_cuts_ok=False,
            sulfur_val=None,
            steam_val=None,
            power_val=None,
            smr_needed=0.0,
            h2_consumed=None,
        )

    if Fraction(min_hcu_h2_t) > Fraction(eff_inputs.h2_hcu_headroom_t_per_day):
        disqual_reasons.append("MANDATORY_H2_SHORTFALL")
        return _build_result(
            feasibility_status="INFEASIBLE",
            termination_condition="pre_solve_h2_headroom_exceeded",
            margin_usd_per_day=None,
            setpoints=None,
            reasons=list(dict.fromkeys(disqual_reasons)),
            cut_bal={},
            all_cuts_ok=False,
            sulfur_val=None,
            steam_val=None,
            power_val=None,
            smr_needed=0.0,
            h2_consumed=None,
        )

    if (
        Fraction(SMR_GAS_PER_H2_KG_PER_KG) * min_smr_req_exact
        + Fraction(heater_fg)
        + Fraction(min_boiler_fg)
        > Fraction(fg_cap)
    ):
        disqual_reasons.append("FUEL_GAS_CAP_EXCEEDED")
        return _build_result(
            feasibility_status="INFEASIBLE",
            termination_condition="pre_solve_fuel_gas_cap_exceeded",
            margin_usd_per_day=None,
            setpoints=None,
            reasons=list(dict.fromkeys(disqual_reasons)),
            cut_bal={},
            all_cuts_ok=False,
            sulfur_val=None,
            steam_val=None,
            power_val=None,
            smr_needed=0.0,
            h2_consumed=None,
        )

    # Pre-check minimum possible SRU sulfur at cdu_min_bpd (respecting crude grade caps 80k / 120k / 60k bpd).
    rem_cdu = float(eff_inputs.cdu_min_bpd)
    min_sru_exact = Fraction(0)
    for coeff, grade_cap in sorted(((s_l, 80000.0), (s_m, 120000.0), (s_h, 60000.0)), key=lambda item: item[0]):
        take = min(rem_cdu, grade_cap)
        min_sru_exact += Fraction(coeff) * Fraction(take)
        rem_cdu -= take
        if rem_cdu <= 0.0:
            break
    min_sru = float(min_sru_exact)
    if min_sru_exact > Fraction(sru_cap):
        disqual_reasons.append("SRU_CAPACITY_EXCEEDED")

    # Pre-check steam & power minimum demand at cdu_min_bpd against exact Fraction caps.
    if steam_int is not None and steam_cap is not None and Fraction(float(steam_int * min_cdu_kbbl)) > Fraction(steam_cap):
        disqual_reasons.append("STEAM_CAP_EXCEEDED")
    if pwr_int is not None and pwr_cap is not None and Fraction(float(pwr_int * min_cdu_kbbl)) > Fraction(pwr_cap):
        disqual_reasons.append("POWER_CAP_EXCEEDED")

    m, flows = planning_problem(eff_inputs)

    # 2. During DHT outage, forbid unhydrotreated straight-run AGO and FCC LCO from entering finished ULSD.
    if dht_outage:
        eff_hcu_ulsd = eff_inputs.hcu_ulsd_yield_vol + eff_inputs.delta_hcu_ulsd_yield_vol
        m.c_j16_dht_outage_ulsd = pyo.Constraint(
            expr=flows["ulsd_bpd"] <= eff_hcu_ulsd * flows["hcu_feed_bpd"]
        )

    # 3. Couple SRU sulfur loading directly to the LP crude slate (hydrotreated cuts only).
    sru_expr = s_l * flows["crude_light_bpd"] + s_m * flows["crude_med_bpd"] + s_h * flows["crude_heavy_bpd"]
    m.c_j16_sru_cap = pyo.Constraint(expr=sru_expr <= sru_cap)

    # 4. Couple fuel gas header directly to exact SMR H2 (respecting online SMR turndown floor) and boiler fuel.
    if norm_outage in ("6", "SMR"):
        smr_h2_expr: Any = 0.0
    else:
        smr_lo = float(eff_smr_min)
        smr_hi = float(eff_smr)
        m.j16_smr_h2 = pyo.Var(domain=pyo.NonNegativeReals, bounds=(smr_lo, smr_hi))
        m.c_j16_smr_bal = pyo.Constraint(
            expr=m.j16_smr_h2 >= mandatory_h2_t + flows["h2_used_hcu_t_per_day"] - reformer_t
        )
        smr_h2_expr = m.j16_smr_h2

    steam_expr = (steam_int * (flows["cdu_total_bpd"] / 1000.0)) if steam_int is not None else None
    boiler_fg_expr: Any = 0.0
    if steam_expr is not None and boiler_lhv is not None:
        boiler_fg_expr = steam_expr * boiler_lhv / BOILER_EFFICIENCY

    fg_expr = SMR_GAS_PER_H2_KG_PER_KG * smr_h2_expr + heater_fg + boiler_fg_expr
    if isinstance(fg_expr, (int, float)):
        if float(fg_expr) > fg_cap:
            disqual_reasons.append("FUEL_GAS_CAP_EXCEEDED")
            return _build_result(
                feasibility_status="INFEASIBLE",
                termination_condition="pre_solve_fuel_gas_cap_exceeded",
                margin_usd_per_day=None,
                setpoints=None,
                reasons=disqual_reasons,
                cut_bal={},
                all_cuts_ok=False,
                sulfur_val=None,
                steam_val=None,
                power_val=None,
                smr_needed=0.0,
                h2_consumed=None,
            )
    else:
        m.c_j16_fuel_gas = pyo.Constraint(expr=fg_expr <= fg_cap)

    # 5. Couple optional D08 steam & power intensity constraints directly into HiGHS.
    if steam_expr is not None and steam_cap is not None:
        if isinstance(steam_expr, (int, float)):
            if float(steam_expr) > steam_cap:
                disqual_reasons.append("STEAM_CAP_EXCEEDED")
        else:
            m.c_j16_steam_cap = pyo.Constraint(expr=steam_expr <= steam_cap)
    power_expr = (pwr_int * (flows["cdu_total_bpd"] / 1000.0)) if pwr_int is not None else None
    if power_expr is not None and pwr_cap is not None:
        if isinstance(power_expr, (int, float)):
            if float(power_expr) > pwr_cap:
                disqual_reasons.append("POWER_CAP_EXCEEDED")
        else:
            m.c_j16_power_cap = pyo.Constraint(expr=power_expr <= pwr_cap)

    if not pre_h2["feasible"] or any(
        tag in disqual_reasons for tag in ("STEAM_CAP_EXCEEDED", "POWER_CAP_EXCEEDED", "SRU_CAPACITY_EXCEEDED")
    ):
        if not pre_h2["feasible"]:
            pre_term = "pre_solve_h2_header_infeasible"
        elif "SRU_CAPACITY_EXCEEDED" in disqual_reasons:
            pre_term = "pre_solve_sru_cap_exceeded"
        elif "STEAM_CAP_EXCEEDED" in disqual_reasons:
            pre_term = "pre_solve_steam_cap_exceeded"
        else:
            pre_term = "pre_solve_power_cap_exceeded"
        return _build_result(
            feasibility_status="INFEASIBLE",
            termination_condition=pre_term,
            margin_usd_per_day=None,
            setpoints=None,
            reasons=list(dict.fromkeys(disqual_reasons)),
            cut_bal={},
            all_cuts_ok=False,
            sulfur_val=None,
            steam_val=None,
            power_val=None,
            smr_needed=0.0,
            h2_consumed=None,
        )

    solver = pyo.SolverFactory("appsi_highs")
    solver.highs_options["primal_feasibility_tolerance"] = 1e-7
    solver.highs_options["dual_feasibility_tolerance"] = 1e-7
    res = solver.solve(m, load_solutions=False)
    term = str(res.solver.termination_condition)

    if res.solver.termination_condition != pyo.TerminationCondition.optimal:
        status = (
            "INFEASIBLE"
            if res.solver.termination_condition
            in (pyo.TerminationCondition.infeasible, pyo.TerminationCondition.infeasibleOrUnbounded)
            else "NON_OPTIMAL"
        )
        return _build_result(
            feasibility_status=status,
            termination_condition=term,
            margin_usd_per_day=None,
            setpoints=None,
            reasons=[*disqual_reasons, f"CONSTRAINED_LP_{status}"],
            cut_bal={},
            all_cuts_ok=False,
            sulfur_val=None,
            steam_val=None,
            power_val=None,
            smr_needed=0.0,
            h2_consumed=None,
        )

    m.solutions.load_from(res)
    setpoints = {name: float(pyo.value(expr)) for name, expr in flows.items()}
    bob_v = setpoints["bob_bpd"]
    but_frac = setpoints["butane_to_bob_bpd"] / bob_v if bob_v > 0.0 else 0.0
    setpoints["butane_vol_frac"] = but_frac
    setpoints["linear_bob_rvp_psi"] = BOB_BASE_PSI * (1.0 - but_frac) + BUTANE_PSI * but_frac

    cut_bal = assay_cut_balance(setpoints, eff_inputs, basis)
    all_cuts_ok = all(bool(rec["covered"]) for rec in cut_bal.values())
    s_to_sru_val = float(pyo.value(sru_expr))
    # Compute unique minimum physically required SMR H2 (avoids simplex degeneracy on zero-cost m.j16_smr_h2)
    # and enforce exact Fraction conservation for fuel gas, steam, power, and SRU (closing HiGHS 1e-7 slack).
    def _strict_cap_clamp(val: float, cap: float, min_val: float, reason_tag: str) -> float | None:
        if Fraction(val) <= Fraction(cap):
            return val
        clamped = _float_down_from_fraction(Fraction(cap))
        if val - clamped <= 1e-6 * max(1.0, abs(cap)) and Fraction(clamped) >= Fraction(min_val):
            return clamped
        disqual_reasons.append(reason_tag)
        return None

    steam_val = float(pyo.value(steam_expr)) if steam_expr is not None else None
    if steam_val is not None and steam_cap is not None:
        steam_val = _strict_cap_clamp(steam_val, steam_cap, float(steam_int * min_cdu_kbbl), "STEAM_CAP_EXCEEDED")
        if steam_val is None:
            return _build_result(
                feasibility_status="INFEASIBLE",
                termination_condition="post_solve_steam_cap_exceeded",
                margin_usd_per_day=None,
                setpoints=None,
                reasons=list(dict.fromkeys(disqual_reasons)),
                cut_bal={},
                all_cuts_ok=False,
                sulfur_val=None,
                steam_val=None,
                power_val=None,
                smr_needed=0.0,
                h2_consumed=None,
            )

    power_val = float(pyo.value(power_expr)) if power_expr is not None else None
    if power_val is not None and pwr_cap is not None:
        power_val = _strict_cap_clamp(power_val, pwr_cap, float(pwr_int * min_cdu_kbbl), "POWER_CAP_EXCEEDED")
        if power_val is None:
            return _build_result(
                feasibility_status="INFEASIBLE",
                termination_condition="post_solve_power_cap_exceeded",
                margin_usd_per_day=None,
                setpoints=None,
                reasons=list(dict.fromkeys(disqual_reasons)),
                cut_bal={},
                all_cuts_ok=False,
                sulfur_val=None,
                steam_val=None,
                power_val=None,
                smr_needed=0.0,
                h2_consumed=None,
            )

    s_to_sru_val_checked = _strict_cap_clamp(s_to_sru_val, sru_cap, min_sru, "SRU_CAPACITY_EXCEEDED")
    if s_to_sru_val_checked is None:
        return _build_result(
            feasibility_status="INFEASIBLE",
            termination_condition="post_solve_sru_cap_exceeded",
            margin_usd_per_day=None,
            setpoints=None,
            reasons=list(dict.fromkeys(disqual_reasons)),
            cut_bal={},
            all_cuts_ok=False,
            sulfur_val=None,
            steam_val=None,
            power_val=None,
            smr_needed=0.0,
            h2_consumed=None,
        )
    s_to_sru_val = s_to_sru_val_checked

    boiler_fg_val = (
        (steam_val * boiler_lhv) / BOILER_EFFICIENCY
        if (steam_val is not None and boiler_lhv is not None)
        else 0.0
    )
    if norm_outage in ("6", "SMR"):
        smr_needed_val = 0.0
    else:
        target_gross = mandatory_h2_exact + Fraction(setpoints["h2_used_hcu_t_per_day"])
        raw_smr_exact = max(Fraction(eff_smr_min), target_gross - Fraction(reformer_t))
        # Round up for both raw_smr_exact and IEEE-754 float(raw_smr_up + reformer_t) >= target_gross.
        raw_smr_up = _float_down_from_fraction(raw_smr_exact)
        if Fraction(raw_smr_up) < raw_smr_exact:
            raw_smr_up = math.nextafter(raw_smr_up, math.inf)
        if Fraction(float(raw_smr_up + reformer_t)) < target_gross:
            gross_up = _float_down_from_fraction(target_gross)
            if Fraction(gross_up) < target_gross:
                gross_up = math.nextafter(gross_up, math.inf)
            smr_needed_exact = max(Fraction(eff_smr_min), Fraction(gross_up) - Fraction(reformer_t))
            raw_smr_up = _float_down_from_fraction(smr_needed_exact)
            if Fraction(raw_smr_up) < smr_needed_exact:
                raw_smr_up = math.nextafter(raw_smr_up, math.inf)
        smr_needed_val = min(float(eff_smr), raw_smr_up)
    if (
        Fraction(float(SMR_GAS_PER_H2_KG_PER_KG * smr_needed_val))
        + Fraction(heater_fg)
        + Fraction(boiler_fg_val)
        > Fraction(fg_cap)
    ):
        fg_rem = Fraction(fg_cap) - Fraction(heater_fg) - Fraction(boiler_fg_val)
        if fg_rem < 0 or norm_outage in ("6", "SMR"):
            return _build_result(
                feasibility_status="INFEASIBLE",
                termination_condition="post_solve_fuel_gas_cap_exceeded",
                margin_usd_per_day=None,
                setpoints=None,
                reasons=list(dict.fromkeys([*disqual_reasons, "FUEL_GAS_CAP_EXCEEDED"])),
                cut_bal={},
                all_cuts_ok=False,
                sulfur_val=None,
                steam_val=None,
                power_val=None,
                smr_needed=0.0,
                h2_consumed=None,
            )
        smr_gas_cap = _float_down_from_fraction(fg_rem)
        cap_smr_exact = Fraction(smr_gas_cap) / Fraction(SMR_GAS_PER_H2_KG_PER_KG)
        cap_smr = _float_down_from_fraction(cap_smr_exact) if cap_smr_exact > 0 else 0.0
        if (
            smr_needed_val - cap_smr <= 1e-6 * max(1.0, abs(smr_needed_val))
            and Fraction(cap_smr) >= min_smr_req_exact
            and Fraction(float(SMR_GAS_PER_H2_KG_PER_KG * cap_smr))
            + Fraction(heater_fg)
            + Fraction(boiler_fg_val)
            <= Fraction(fg_cap)
        ):
            smr_needed_val = cap_smr
        else:
            return _build_result(
                feasibility_status="INFEASIBLE",
                termination_condition="post_solve_fuel_gas_cap_exceeded",
                margin_usd_per_day=None,
                setpoints=None,
                reasons=list(dict.fromkeys([*disqual_reasons, "FUEL_GAS_CAP_EXCEEDED"])),
                cut_bal={},
                all_cuts_ok=False,
                sulfur_val=None,
                steam_val=None,
                power_val=None,
                smr_needed=0.0,
                h2_consumed=None,
            )
    # Enforce exact parity with evaluate_h2_ledger AND eff_inputs.h2_hcu_headroom_t_per_day
    # (preventing HiGHS 1e-7 slack past an explicit scenario H2 cap such as 75.0 t/day).
    max_hcu_h2_exact = min(
        Fraction(float(smr_needed_val + reformer_t)) - mandatory_h2_exact,
        Fraction(eff_inputs.h2_hcu_headroom_t_per_day),
    )
    hcu_h2_val = setpoints["h2_used_hcu_t_per_day"]
    if Fraction(hcu_h2_val) > max_hcu_h2_exact:
        hcu_h2_clamped = _float_down_from_fraction(max_hcu_h2_exact) if max_hcu_h2_exact >= 0 else -1.0
        if (
            Fraction(hcu_h2_clamped) >= Fraction(min_hcu_h2_t)
            and hcu_h2_val - hcu_h2_clamped <= 1e-6 * max(1.0, abs(hcu_h2_val))
        ):
            setpoints["h2_used_hcu_t_per_day"] = hcu_h2_clamped
        else:
            return _build_result(
                feasibility_status="INFEASIBLE",
                termination_condition="post_solve_h2_header_exceeded",
                margin_usd_per_day=None,
                setpoints=None,
                reasons=list(dict.fromkeys([*disqual_reasons, "MANDATORY_H2_SHORTFALL"])),
                cut_bal={},
                all_cuts_ok=False,
                sulfur_val=None,
                steam_val=None,
                power_val=None,
                smr_needed=0.0,
                h2_consumed=None,
            )
    # Final exact post-solve parity gate against evaluate_h2_ledger.
    post_h2 = evaluate_h2_ledger(
        smr_t=smr_needed_val,
        reformer_t=reformer_t,
        nht_t=nht_h2_val,
        fcc_hds_t=fcc_hds_val,
        header_loss_t=loss_h2_val,
        dht_t=eff_dht,
        hcu_req_t=setpoints["h2_used_hcu_t_per_day"],
        smr_min_t=eff_smr_min,
        hcu_mandatory=True,
    )
    if not post_h2["feasible"]:
        return _build_result(
            feasibility_status="INFEASIBLE",
            termination_condition="post_solve_h2_ledger_infeasible",
            margin_usd_per_day=None,
            setpoints=None,
            reasons=list(dict.fromkeys([*disqual_reasons, *post_h2["disqualification_reasons"]])),
            cut_bal={},
            all_cuts_ok=False,
            sulfur_val=None,
            steam_val=None,
            power_val=None,
            smr_needed=0.0,
            h2_consumed=None,
        )
    # Consumer H2 allocated (excludes header loss, matching evaluate_h2_ledger['allocated_by_consumer']).
    consumer_mandatory_h2_t = float(nht_h2_val + fcc_hds_val + eff_dht)
    h2_consumed_val = consumer_mandatory_h2_t + setpoints["h2_used_hcu_t_per_day"]

    return _build_result(
        feasibility_status="FEASIBLE",
        termination_condition=term,
        margin_usd_per_day=float(pyo.value(m.obj)),
        setpoints=setpoints,
        reasons=disqual_reasons,
        cut_bal=cut_bal,
        all_cuts_ok=all_cuts_ok,
        sulfur_val=s_to_sru_val,
        steam_val=steam_val,
        power_val=power_val,
        smr_needed=smr_needed_val,
        h2_consumed=h2_consumed_val,
    )


def audit_monthly_plan_constraints(
    month_index: int | str | None = None,
    *,
    outage_unit: str | None = None,
    price_book: UtilityPriceBook | None = None,
    smr_h2_t_per_day: float = DEFAULT_CONSTRAINED_H2_KWARGS["smr_h2_t_per_day"],
    reformer_h2_t_per_day: float = DEFAULT_CONSTRAINED_H2_KWARGS["reformer_h2_t_per_day"],
    nht_h2_t_per_day: float = DEFAULT_CONSTRAINED_H2_KWARGS["nht_h2_t_per_day"],
    fcc_hds_h2_t_per_day: float = DEFAULT_CONSTRAINED_H2_KWARGS["fcc_hds_h2_t_per_day"],
    h2_header_loss_t_per_day: float = DEFAULT_CONSTRAINED_H2_KWARGS["h2_header_loss_t_per_day"],
    dht_h2_t_per_day: float = DEFAULT_CONSTRAINED_H2_KWARGS["dht_h2_t_per_day"],
    fuel_gas_available_t_per_day: float | None = None,
    sulfur_to_sru_t_per_day: float | None = None,
    steam_intensity_t_per_kbbl: float | None = None,
    steam_available_t_per_day: float | None = None,
    fuel_gas_boiler_lhv_ratio: float | None = None,
    power_intensity_mw_per_kbbl: float | None = None,
    power_available_mw: float | None = None,
    heater_fuel_gas_t_per_day: float = 0.0,
    use_default_utility_basis: bool = True,
) -> dict[str, Any]:
    """Trace M01 (or M01..M12) using ``solve_constrained_planning_lp`` as the primary plan.

    Never mutates frozen baseline files. Solves ``solve_constrained_planning_lp`` first
    (enforcing EQ-04 nominal cuts, H2 header headroom, SMR turndown, SRU sulfur, fuel gas,
    outages, and steam/power limits) and derives active resource ledgers from that plan
    without falling back to the unconstrained baseline LP. When
    ``use_default_utility_basis=True`` (the default), any completely omitted steam, power,
    or fuel-gas group is loaded from ``fixtures/golden/refinery_a_utility_basis.yaml``
    (``SCENARIO_ASSUMPTION``). Partially supplied steam or power groups and explicit
    ``use_default_utility_basis=False`` stay fail-closed and report ``UNKNOWN_CONSTRAINTS``
    / ``MISSING_FACTOR:*``. Retains the unconstrained ``LAGGED_CUTS`` baseline LP strictly
    inside ``baseline_lp_diagnostic``. Reports ``UNKNOWN_PRICE`` when D08 prices are missing,
    and live ``world_kernel.py`` vs ``refinery_a_design_basis.yaml`` factor discrepancies.
    """
    from generators import equations as eq
    from generators.ppc018_world_alignment import MONTHLY_OPERATING_CALENDAR
    from intelligence.optimization.backcasting import assay_cut_balance, nominal_design
    from intelligence.optimization.planning_lp import LAGGED_CUTS, PlanningLPInputs, solve_planning_lp

    norm_outage = _normalize_outage_unit(outage_unit)
    (
        fuel_gas_available_t_per_day,
        steam_intensity_t_per_kbbl,
        steam_available_t_per_day,
        fuel_gas_boiler_lhv_ratio,
        power_intensity_mw_per_kbbl,
        power_available_mw,
    ) = _resolve_utility_basis_defaults(
        use_default_utility_basis=use_default_utility_basis,
        fuel_gas_available_t_per_day=fuel_gas_available_t_per_day,
        steam_intensity_t_per_kbbl=steam_intensity_t_per_kbbl,
        steam_available_t_per_day=steam_available_t_per_day,
        fuel_gas_boiler_lhv_ratio=fuel_gas_boiler_lhv_ratio,
        power_intensity_mw_per_kbbl=power_intensity_mw_per_kbbl,
        power_available_mw=power_available_mw,
    )

    smr_h2_t_per_day = _require_nonneg_finite("smr_h2_t_per_day", smr_h2_t_per_day)
    reformer_h2_t_per_day = _require_nonneg_finite("reformer_h2_t_per_day", reformer_h2_t_per_day)
    nht_h2_t_per_day = _require_nonneg_finite("nht_h2_t_per_day", nht_h2_t_per_day)
    fcc_hds_h2_t_per_day = _require_nonneg_finite("fcc_hds_h2_t_per_day", fcc_hds_h2_t_per_day)
    h2_header_loss_t_per_day = _require_nonneg_finite("h2_header_loss_t_per_day", h2_header_loss_t_per_day)
    dht_h2_t_per_day = _require_nonneg_finite("dht_h2_t_per_day", dht_h2_t_per_day)
    sulfur_to_sru_val = _require_optional_nonneg("sulfur_to_sru_t_per_day", sulfur_to_sru_t_per_day)
    if price_book is not None and not isinstance(price_book, UtilityPriceBook):
        raise TypeError(f"price_book must be UtilityPriceBook or None, got {type(price_book).__name__}")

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
        constrained_lp = solve_constrained_planning_lp(
            lp_in,
            outage_unit=norm_outage,
            smr_h2_t_per_day=smr_h2_t_per_day,
            reformer_h2_t_per_day=reformer_h2_t_per_day,
            nht_h2_t_per_day=nht_h2_t_per_day,
            fcc_hds_h2_t_per_day=fcc_hds_h2_t_per_day,
            h2_header_loss_t_per_day=h2_header_loss_t_per_day,
            dht_h2_t_per_day=dht_h2_t_per_day,
            fuel_gas_available_t_per_day=fuel_gas_available_t_per_day,
            heater_fuel_gas_t_per_day=heater_fuel_gas_t_per_day,
            steam_intensity_t_per_kbbl=steam_intensity_t_per_kbbl,
            steam_available_t_per_day=steam_available_t_per_day,
            fuel_gas_boiler_lhv_ratio=fuel_gas_boiler_lhv_ratio,
            power_intensity_mw_per_kbbl=power_intensity_mw_per_kbbl,
            power_available_mw=power_available_mw,
            use_nominal_eq04_cuts=True,
            use_default_utility_basis=use_default_utility_basis,
        )
        # Keep the unconstrained baseline strictly as a diagnostic comparison, never as the active plan.
        baseline_lp = solve_planning_lp(lp_in)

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
                inventory_delta["OUTAGE_SMR_CAPACITY_LOSS_T_PER_DAY"] = -smr_h2_t_per_day
            elif norm_outage in ("4B", "HCU"):
                limiting = "OUTAGE:HCU"
                inventory_delta["OUTAGE_CAPACITY_LOSS_BPD"] = -m["hcu_bpd"]
            elif norm_outage in ("4A", "FCC"):
                limiting = "OUTAGE:FCC"
                inventory_delta["OUTAGE_CAPACITY_LOSS_BPD"] = -m["fcc_bpd"]
            elif norm_outage in ("5A", "DHT"):
                limiting = "OUTAGE:DHT"

        use_constrained = (
            constrained_lp["feasibility_status"] == "FEASIBLE"
            and constrained_lp["setpoints"] is not None
        )
        if not use_constrained:
            status_tag = f"CONSTRAINED_LP_{constrained_lp['feasibility_status']}"
            reasons.append(status_tag)
            for r in constrained_lp["disqualification_reasons"]:
                if r not in reasons:
                    reasons.append(r)
            if sulfur_to_sru_val is not None and sulfur_to_sru_val > SRU_CAPACITY_T_PER_DAY:
                if "SRU_CAPACITY_EXCEEDED" not in reasons:
                    reasons.append("SRU_CAPACITY_EXCEEDED")
            # Match evaluate_steam_fuel_power_sru_accounts' exact canonical missing-factor names.
            raw_missing = set(constrained_lp["missing_intensity_factors"])
            util_missing: list[str] = []
            if steam_intensity_t_per_kbbl is None:
                util_missing.append("steam_demand_t_per_day")
            else:
                if fuel_gas_boiler_lhv_ratio is None:
                    util_missing.append("fuel_gas_boiler_lhv_ratio")
                if steam_available_t_per_day is None:
                    util_missing.append("steam_available_t_per_day")
            if power_intensity_mw_per_kbbl is None and power_available_mw is None:
                util_missing.append("power_intensity_mw")
            elif (power_intensity_mw_per_kbbl is None) != (power_available_mw is None):
                util_missing.append("power_supply_or_demand_mw")
            for mf in constrained_lp["missing_intensity_factors"]:
                if mf not in (
                    "steam_intensity_t_per_kbbl",
                    "steam_available_t_per_day",
                    "fuel_gas_boiler_lhv_ratio",
                    "power_intensity_mw_per_kbbl",
                    "power_available_mw",
                ) and mf not in util_missing:
                    util_missing.append(mf)
            # Filter raw LP MISSING_FACTOR:* tags so reasons, util_acct, and limiting share one canonical vocabulary.
            raw_mf_tags = {f"MISSING_FACTOR:{mf}" for mf in raw_missing}
            reasons = [r for r in reasons if r not in raw_mf_tags]
            for mf in util_missing:
                tag = f"MISSING_FACTOR:{mf}"
                if tag not in reasons:
                    reasons.append(tag)
            util_reasons = [r for r in constrained_lp["disqualification_reasons"] if r not in raw_mf_tags]
            if sulfur_to_sru_val is not None and sulfur_to_sru_val > SRU_CAPACITY_T_PER_DAY:
                if "SRU_CAPACITY_EXCEEDED" not in util_reasons:
                    util_reasons.append("SRU_CAPACITY_EXCEEDED")
            for mf in util_missing:
                tag = f"MISSING_FACTOR:{mf}"
                if tag not in util_reasons:
                    util_reasons.append(tag)
            if limiting is None:
                limiting = util_reasons[0] if util_reasons else status_tag
            h2_ledger = evaluate_h2_ledger(
                smr_t=eff_smr,
                reformer_t=reformer_h2_t_per_day,
                nht_t=nht_h2_t_per_day,
                fcc_hds_t=fcc_hds_h2_t_per_day,
                header_loss_t=h2_header_loss_t_per_day,
                dht_t=eff_dht_h2,
                hcu_req_t=0.0,
                smr_min_t=0.0 if norm_outage in ("6", "SMR") else SMR_MIN_H2_T_PER_DAY,
                hcu_mandatory=False,
            )
            for k, v in h2_ledger["unserved_by_consumer"].items():
                if v > 0.0:
                    unserved[f"H2:{k}"] = v
            for r in h2_ledger["disqualification_reasons"]:
                if r not in reasons:
                    reasons.append(r)
            inventory_delta["H2_HEADROOM_T_PER_DAY"] = float(h2_ledger["hcu_headroom_t_per_day"])
            hcu_check: dict[str, Any] = {
                "feasible": False,
                "binding_constraint": limiting,
                "hcu_result": None,
            }
            fcc_check: dict[str, Any] = {
                "feasible": False,
                "heat_balance_feasible": False,
                "streams_t_per_day": {"coke_burned": None},
                "energy_residual_rel": None,
            }
            util_acct: dict[str, Any] = {
                "provenance_class": "DERIVED",
                "feasible": False,
                "status": constrained_lp["feasibility_status"],
                "limiting_constraint": limiting,
                "unserved_by_consumer": {},
                "disqualification_reasons": tuple(util_reasons),
                "missing_intensity_factors": tuple(util_missing),
                "parameters": {
                    "boiler_efficiency": BOILER_EFFICIENCY,
                    "smr_gas_per_h2": SMR_GAS_PER_H2_KG_PER_KG,
                    "sru_capacity_t_per_day": SRU_CAPACITY_T_PER_DAY,
                    "sru_recovery_frac": SRU_RECOVERY_FRAC,
                },
                "smr_gas_t_per_day": None,
                "boiler_fuel_gas_t_per_day": None,
                "h2_consumed_t_per_day": None,
                "fuel_gas_allocation": None,
                "steam_allocation": None,
                "power_allocation": None,
                "sru": None,
                "cost_status": "UNAVAILABLE_INFEASIBLE_PLAN",
                "total_cost_usd": None,
                "utility_account_plan_source": status_tag,
            }
            route_ok_u = False
            route_ok_g = False
        else:
            sp = constrained_lp["setpoints"]
            hcu_req_h2_t = float(sp["h2_used_hcu_t_per_day"])
            hcu_feed_bpd = float(sp["hcu_feed_bpd"])
            fcc_feed_bpd = float(sp["fcc_feed_bpd"])
            ulsd_prod_bpd = float(sp["ulsd_bpd"])
            cut_balance = dict(constrained_lp["assay_cut_balance"])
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

            h2_ledger = evaluate_h2_ledger(
                smr_t=float(constrained_lp["smr_h2_needed_t_per_day"]),
                reformer_t=reformer_h2_t_per_day,
                nht_t=nht_h2_t_per_day,
                fcc_hds_t=fcc_hds_h2_t_per_day,
                header_loss_t=h2_header_loss_t_per_day,
                dht_t=eff_dht_h2,
                hcu_req_t=hcu_req_h2_t,
                smr_min_t=0.0 if norm_outage in ("6", "SMR") else SMR_MIN_H2_T_PER_DAY,
                hcu_mandatory=(hcu_req_h2_t > 0.0),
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

            # Evaluate HCU independent bounds and nominal FCC check for the constrained plan feeds.
            hcu_check = evaluate_hcu_independent_bounds(
                requested_feed_bbl_per_day=hcu_feed_bpd,
                compressor_circ_fraction=1.0,
                h2_allocable_t_per_day=float(constrained_lp["effective_h2_headroom_t_per_day"]),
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

            active_smr_h2 = float(constrained_lp["smr_h2_needed_t_per_day"])
            active_h2_consumed = (
                float(constrained_lp["h2_consumed_t_per_day"])
                if constrained_lp["h2_consumed_t_per_day"] is not None
                else sum(h2_ledger["allocated_by_consumer"].values())
            )
            eff_sulfur_to_sru = (
                sulfur_to_sru_t_per_day
                if sulfur_to_sru_t_per_day is not None
                else float(constrained_lp["sulfur_to_sru_t_per_day"])
            )
            derived_steam_req = (
                float(constrained_lp["steam_demand_t_per_day"])
                if constrained_lp["steam_demand_t_per_day"] is not None
                else None
            )
            derived_power_req = (
                float(constrained_lp["power_demand_mw"])
                if constrained_lp["power_demand_mw"] is not None
                else None
            )

            util_acct = evaluate_steam_fuel_power_sru_accounts(
                smr_h2_t_per_day=active_smr_h2,
                steam_demand_t_per_day=derived_steam_req,
                fuel_gas_available_t_per_day=fuel_gas_available_t_per_day,
                steam_available_t_per_day=steam_available_t_per_day,
                fuel_gas_boiler_lhv_ratio=fuel_gas_boiler_lhv_ratio,
                fuel_gas_fired_heater_t_per_day=heater_fuel_gas_t_per_day,
                power_demand_mw=derived_power_req,
                power_available_mw=power_available_mw,
                sulfur_to_sru_t_per_day=eff_sulfur_to_sru,
                h2_consumed_t_per_day=active_h2_consumed,
                price_book=book,
            )
            util_acct["utility_account_plan_source"] = "CONSTRAINED_LP"
            for k, v in util_acct["unserved_by_consumer"].items():
                if v > 0.0:
                    unserved[f"UTIL:{k}"] = v
            for r in util_acct["disqualification_reasons"]:
                if r not in reasons:
                    reasons.append(r)
            if not util_acct["feasible"] and limiting is None:
                limiting = util_acct["limiting_constraint"]

            # Route & treatment eligibility: under a DHT outage, solve_constrained_planning_lp
            # caps ULSD at HCU output (HCU_HYDROTREATED); only flag UNHYDROTREATED_LCO if exceeded.
            hcu_ulsd_cap_bpd = (lp_in.hcu_ulsd_yield_vol + lp_in.delta_hcu_ulsd_yield_vol) * hcu_feed_bpd
            dht_exceeds_hcu_ulsd = norm_outage in ("5A", "DHT") and ulsd_prod_bpd > hcu_ulsd_cap_bpd + 1e-4
            if dht_exceeds_hcu_ulsd:
                ulsd_treatment = "UNHYDROTREATED_LCO"
            elif norm_outage in ("5A", "DHT"):
                ulsd_treatment = "HCU_HYDROTREATED"
            else:
                ulsd_treatment = "DHT_HYDROTREATED"
            route_ok_u, r_u = check_plan_route_and_treatment(
                grade="ULSD",
                route="TK-301->TERM-01",
                treatment=ulsd_treatment,
                contains_unhydrotreated_lco=dht_exceeds_hcu_ulsd,
            )
            if dht_exceeds_hcu_ulsd:
                unserved["ULSD:DHT_OUTAGE"] = ulsd_prod_bpd - hcu_ulsd_cap_bpd
            route_ok_g, r_g = check_plan_route_and_treatment(
                grade="REGULAR", route="TK-303->TERM-01", treatment="NHT_TREATED"
            )
            for r in (*r_u, *r_g):
                if r not in reasons:
                    reasons.append(r)

        feasible = (
            norm_outage is None
            and constrained_lp["feasibility_status"] == "FEASIBLE"
            and bool(constrained_lp["all_cuts_covered"])
            and not shortfalls
            and bool(h2_ledger["feasible"])
            and bool(hcu_check["feasible"])
            and bool(fcc_check["feasible"])
            and bool(util_acct["feasible"])
            and route_ok_u
            and route_ok_g
        )

        baseline_cut_shortfalls: dict[str, float] = {}
        if baseline_lp["feasibility_status"] == "FEASIBLE" and baseline_lp["setpoints"] is not None:
            for cut_name, rec in assay_cut_balance(baseline_lp["setpoints"], lp_in, basis).items():
                if not rec["covered"]:
                    baseline_cut_shortfalls[cut_name] = float(rec["shortfall_bpd"])

        baseline_diagnostic = {
            "feasibility_status": baseline_lp["feasibility_status"],
            "margin_usd_per_day": baseline_lp["margin_usd_per_day"],
            "hcu_h2_req_t_per_day": (
                float(baseline_lp["setpoints"]["h2_used_hcu_t_per_day"])
                if baseline_lp["setpoints"] is not None
                else None
            ),
            "cut_shortfalls_bpd": baseline_cut_shortfalls,
            "note": "Unconstrained baseline LP kept for diagnostic comparison only; never used as the active plan.",
        }

        report = PlanResourceReport(
            feasible=feasible,
            limiting_constraint=limiting,
            unserved_by_consumer=unserved,
            inventory_delta=inventory_delta,
            utility_ledgers={
                "h2": {k: v for k, v in h2_ledger.items() if k != "allocation"},
                "constrained_lp": constrained_lp,
                "baseline_lp_diagnostic": baseline_diagnostic,
                "utilities": util_acct,
                "hcu_bounds": {k: v for k, v in hcu_check.items() if k != "hcu_result"},
                "fcc_nominal": {
                    "feasible": bool(fcc_check["feasible"]),
                    "heat_balance_feasible": bool(fcc_check["heat_balance_feasible"]),
                    "coke_burned_t_per_day": (
                        float(fcc_check["streams_t_per_day"]["coke_burned"])
                        if fcc_check["streams_t_per_day"]["coke_burned"] is not None
                        else None
                    ),
                    "energy_residual_rel": (
                        float(fcc_check["energy_residual_rel"])
                        if fcc_check["energy_residual_rel"] is not None
                        else None
                    ),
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
                "constrained_lp": constrained_lp,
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
