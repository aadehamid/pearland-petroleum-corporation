#!/usr/bin/env python3
"""J26: Reconciled June 2026 (M12) movement and finance ledger exporter and checker.

Scope boundary:
- PPC owns structured source records (D01, D07, D08), the versioned read-only
  ledger export, independent transaction-once reconstruction, and the
  unmatched/provisional list pending Planning and Finance confirmation.
- Interpretation of alternative decisions and the EQ-09 margin bridge remain in
  ``intelligence/optimization/backcasting.py``. This module calls ``planning_lp``
  and ``backcasting`` lazily inside ``run_j26_v06_ledger_check`` without
  duplicating margin-bridge math.
- Calendar anchor: in ``generators/ppc018_world_alignment.py``, ``M06`` is
  ``2025-12``. June 2026 is ``M12`` (``2026-06``), including June 15 Scenario A
  (``SCN-A-T125``, ``SCN-A-H2CONT``) and Scenario B (``SCN-B-QUALITY-HOLD``).
"""
from __future__ import annotations

import ast
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any

# Pure-Python stdlib only at module top level so CrossHair can import and check
# contracts symbolically without loading Pyomo, HiGHS, NumPy, or YAML.

MAX_SAFE_INT = 1 << 53
JUNE_2026_PERIOD_CODE = "M12"
JUNE_2026_YM = "2026-06"
FORBIDDEN_DECEMBER_CODE = "M06"
FORBIDDEN_DECEMBER_YM = "2025-12"

OWNER_STATUS_PENDING = "PENDING_PLANNING_AND_FINANCE"
OWNER_STATUS_CONFIRMED = "CONFIRMED_PLANNING_AND_FINANCE"
ALLOWED_OWNER_STATUSES = frozenset({OWNER_STATUS_PENDING, OWNER_STATUS_CONFIRMED})

ALLOWED_PROVENANCE_CLASSES = frozenset(
    {"OBSERVED", "DERIVED", "ESTIMATED", "SYNTHETIC", "SCENARIO_ASSUMPTION"}
)
ALLOWED_UNITS = frozenset(
    {
        "NET_STD_BBL_60F",
        "kg",
        "t",
        "USD",
        "USD_CENTS",
        "kWh",
        "MMBtu",
        "Nm3",
        "m3",
        "pct",
        "ppmw",
        "hours",
        "days",
    }
)
ALLOWED_OUTCOME_KINDS = frozenset({"FORECAST_PROBABILITY", "REALIZED_OUTCOME"})
ALLOWED_RESIDUAL_BASES = frozenset({"MEASURED", "BOUNDED_ASSUMPTION"})

_UTC_RE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt ][0-9]{2}:[0-9]{2}"
    r"(?::[0-9]{2}(?:[.,][0-9]{1,6})?)?(?:Z|[+-][0-9]{2}:?[0-5][0-9])"
)
_FORBIDDEN_REBUILD_HINT_RE = re.compile(
    r"(?:variance_calc|/reports?\b|report_endpoint|summary_report)",
    re.IGNORECASE,
)


def _nan_propagating_max(a: float, b: float) -> float:
    """Return max(a, b), propagating NaN regardless of argument order."""
    if math.isnan(a) or math.isnan(b):
        return math.nan
    return a if a >= b else b


def require_non_empty_str(name: str, value: Any) -> str:
    """Validate that ``value`` is a non-blank string."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string, got {value!r}")
    return value


def require_strict_int(
    name: str,
    value: Any,
    *,
    min_value: int | None = None,
    max_value: int | None = None,
) -> int:
    """Reject bool, non-int, and integers with magnitude exceeding 2**53."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be a strict int (not bool), got {value!r}")
    if value > MAX_SAFE_INT or value < -MAX_SAFE_INT:
        raise ValueError(f"{name} exceeds exact safe integer range (+/-2^53), got {value!r}")
    if min_value is not None and value < min_value:
        raise ValueError(f"{name} must be >= {min_value}, got {value!r}")
    if max_value is not None and value > max_value:
        raise ValueError(f"{name} must be <= {max_value}, got {value!r}")
    return value


def require_strict_finite_real(
    name: str,
    value: Any,
    *,
    min_value: float | None = None,
    max_value: float | None = None,
) -> float:
    """Reject bool, non-numeric, NaN, Inf, and ints with |value| > 2**53."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite real number, got {value!r}")
    if isinstance(value, int) and (value > MAX_SAFE_INT or value < -MAX_SAFE_INT):
        raise ValueError(f"{name} integer exceeds exact safe range (+/-2^53), got {value!r}")
    fval = float(value)
    if not math.isfinite(fval):
        raise ValueError(f"{name} must be finite, got {value!r}")
    if min_value is not None and fval < min_value:
        raise ValueError(f"{name} must be >= {min_value}, got {fval!r}")
    if max_value is not None and fval > max_value:
        raise ValueError(f"{name} must be <= {max_value}, got {fval!r}")
    return fval


def parse_utc_strict(ts: str) -> datetime:
    """Parse an ISO-8601 timezone-aware timestamp with at most six fractional digits."""
    if not isinstance(ts, str) or not _UTC_RE.fullmatch(ts.strip()):
        raise ValueError(
            f"Expected timezone-aware UTC timestamp with <=6 fractional digits, got {ts!r}"
        )
    normalized = ts.strip().replace(",", ".").replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(normalized).astimezone(timezone.utc)
    except (OverflowError, ValueError) as exc:
        raise ValueError(f"Invalid UTC timestamp {ts!r}") from exc


def validate_june_2026_anchor(period_code: str, period_ym: str) -> None:
    """Anchor June 2026 explicitly to M12 (2026-06), never M06 (2025-12)."""
    code = require_non_empty_str("period_code", period_code)
    ym = require_non_empty_str("period_ym", period_ym)
    if code == FORBIDDEN_DECEMBER_CODE or ym == FORBIDDEN_DECEMBER_YM:
        raise ValueError(
            f"M06 is 2025-12 (December 2025), not June 2026; use M12 / 2026-06 (got {code}/{ym})"
        )
    if code != JUNE_2026_PERIOD_CODE or ym != JUNE_2026_YM:
        raise ValueError(
            f"June 2026 must be anchored to M12 / 2026-06, got {code}/{ym}"
        )


def canonical_json_sha256(payload: Any) -> str:
    """Compute a deterministic SHA-256 hex digest rejecting NaN and Infinity."""
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(
        "utf-8"
    )
    return hashlib.sha256(raw).hexdigest()


def add_cents_exact(a_cents: int, b_cents: int) -> int:
    """Add two exact integer cent values without float drift or safe-int overflow."""
    a = require_strict_int("a_cents", a_cents)
    b = require_strict_int("b_cents", b_cents)
    total = a + b
    if total > MAX_SAFE_INT or total < -MAX_SAFE_INT:
        raise ValueError(f"Integer-cent sum exceeds safe range (+/-2^53): {total!r}")
    return total


def compute_line_total_cents(
    qty_num: int,
    qty_den: int,
    unit_cost_cents: int | None,
) -> tuple[int | None, str]:
    """Multiply exact rational quantity by integer cents; unknown cost stays None.

    Returns ``(total_cents, "KNOWN_COST")`` when ``unit_cost_cents`` is a
    non-negative strict int, or ``(None, "UNKNOWN_COST")`` when it is ``None``.
    An unknown cost is never coerced to zero.
    """
    num = require_strict_int("qty_num", qty_num, min_value=0)
    den = require_strict_int("qty_den", qty_den, min_value=1)
    if unit_cost_cents is None:
        return None, "UNKNOWN_COST"
    cost = require_strict_int("unit_cost_cents", unit_cost_cents, min_value=0)
    exact_cents = Fraction(num, den) * cost
    rounded = round(exact_cents)
    if rounded > MAX_SAFE_INT or rounded < -MAX_SAFE_INT:
        raise ValueError(f"Line total cents exceeds safe range (+/-2^53): {rounded!r}")
    return int(rounded), "KNOWN_COST"


def summarize_cent_totals(values: Sequence[int | None]) -> dict[str, Any]:
    """Aggregate line totals preserving unknown cost propagation (never zero-fill)."""
    known_subtotal = 0
    unknown_count = 0
    for idx, val in enumerate(values):
        if val is None:
            unknown_count += 1
        else:
            known_subtotal = add_cents_exact(
                known_subtotal, require_strict_int(f"values[{idx}]", val)
            )
    return {
        "settled_total_cents": None if unknown_count > 0 else known_subtotal,
        "known_subtotal_cents": known_subtotal,
        "unknown_cost_line_count": unknown_count,
        "reconciled_cost_complete": unknown_count == 0,
    }


def can_settle_provisional(has_owner_ref: bool, status: str) -> bool:
    """Only explicit Planning and Finance confirmation may settle a provisional item."""
    if not isinstance(has_owner_ref, bool):
        raise ValueError(f"has_owner_ref must be a bool, got {has_owner_ref!r}")
    if status not in ALLOWED_OWNER_STATUSES:
        raise ValueError(f"Unknown owner confirmation status: {status!r}")
    return has_owner_ref and status == OWNER_STATUS_CONFIRMED


@dataclass(frozen=True)
class D01MovementRecord:
    """D01 immutable movement and ledger metadata record."""

    lot_id: str
    movement_id: str
    sample_id: str
    disposition_id: str
    revision: int
    recipient_role: str
    recipient_id: str
    receipt_id: str | None
    effective_at_utc: str
    recorded_at_utc: str
    published_at_utc: str
    delivered_at_utc: str
    indexed_at_utc: str
    source_system: str
    branch_id: str
    time_zone: str
    unit: str
    provenance_class: str
    quantity_num: int = 0
    quantity_den: int = 1
    unit_cost_cents: int | None = None
    period_code: str = JUNE_2026_PERIOD_CODE
    period_ym: str = JUNE_2026_YM
    release_id: str | None = None
    supersedes_id: str | None = None
    supersedes_revision: int | None = None
    record_type: str = "D01_MOVEMENT"

    def __post_init__(self) -> None:
        for fname in (
            "lot_id",
            "movement_id",
            "sample_id",
            "disposition_id",
            "recipient_role",
            "recipient_id",
            "source_system",
            "branch_id",
            "time_zone",
            "record_type",
        ):
            require_non_empty_str(fname, getattr(self, fname))
        if self.record_type != "D01_MOVEMENT":
            raise ValueError(
                f"D01MovementRecord.record_type must be 'D01_MOVEMENT', got {self.record_type!r}"
            )
        if self.release_id is not None:
            require_non_empty_str("release_id", self.release_id)
        if self.receipt_id is not None and not isinstance(self.receipt_id, str):
            raise ValueError(f"receipt_id must be str or None, got {self.receipt_id!r}")
        require_strict_int("revision", self.revision, min_value=1)
        require_strict_int("quantity_num", self.quantity_num, min_value=0)
        require_strict_int("quantity_den", self.quantity_den, min_value=1)
        if self.unit_cost_cents is not None:
            require_strict_int("unit_cost_cents", self.unit_cost_cents, min_value=0)
        if self.unit not in ALLOWED_UNITS:
            raise ValueError(f"Unsupported unit {self.unit!r}; expected one of {sorted(ALLOWED_UNITS)}")
        if self.provenance_class not in ALLOWED_PROVENANCE_CLASSES:
            raise ValueError(
                f"Invalid provenance_class {self.provenance_class!r}; expected one of {sorted(ALLOWED_PROVENANCE_CLASSES)}"
            )
        if self.time_zone != "UTC":
            raise ValueError(f"D01 timestamps must use UTC time_zone, got {self.time_zone!r}")
        validate_june_2026_anchor(self.period_code, self.period_ym)

        eff_dt = parse_utc_strict(self.effective_at_utc)
        rec_dt = parse_utc_strict(self.recorded_at_utc)
        pub_dt = parse_utc_strict(self.published_at_utc)
        del_dt = parse_utc_strict(self.delivered_at_utc)
        idx_dt = parse_utc_strict(self.indexed_at_utc)
        if eff_dt > pub_dt:
            raise ValueError(
                f"D01 effective_at_utc ({self.effective_at_utc}) exceeds published_at_utc ({self.published_at_utc})"
            )
        if not (rec_dt <= pub_dt <= del_dt <= idx_dt):
            raise ValueError(
                "D01 lifecycle timestamps must satisfy recorded <= published <= delivered <= indexed"
            )
        if (self.supersedes_id is None) != (self.supersedes_revision is None):
            raise ValueError("supersedes_id and supersedes_revision must both be set or both be None")
        if self.supersedes_id is not None:
            require_non_empty_str("supersedes_id", self.supersedes_id)
            require_strict_int("supersedes_revision", self.supersedes_revision, min_value=1)
            if self.supersedes_id == self.movement_id and self.supersedes_revision >= self.revision:
                raise ValueError(
                    f"D01 cannot supersede same or newer revision ({self.movement_id} r{self.revision} -> r{self.supersedes_revision})"
                )

    @property
    def tx_key(self) -> tuple[str, str, int]:
        return (self.record_type, self.movement_id, self.revision)

    def payload_sha256(self) -> str:
        return canonical_json_sha256(asdict(self))


@dataclass(frozen=True)
class D07CommercialJoinRecord:
    """D07 commercial join record linking nominations, deliveries, prices, and invoices."""

    nomination_id: str
    confirmed_delivery_id: str
    time_window_start_utc: str
    time_window_end_utc: str
    eligible_stock_id: str
    substitution_id: str | None
    service_shortfall_bbl: float
    benchmark_price_cents_per_bbl: int | None
    settlement_id: str
    invoice_id: str
    posting_revision: int
    outcome_kind: str
    receipt_id: str | None = None
    recorded_at_utc: str = "2026-06-15T12:00:00Z"
    published_at_utc: str = "2026-06-15T12:05:00Z"
    delivered_at_utc: str = "2026-06-15T12:10:00Z"
    indexed_at_utc: str = "2026-06-15T12:11:00Z"
    branch_id: str = "ops-2026-06"
    provenance_class: str = "SYNTHETIC"
    quantity_num: int = 0
    quantity_den: int = 1
    unit: str = "NET_STD_BBL_60F"
    period_code: str = JUNE_2026_PERIOD_CODE
    period_ym: str = JUNE_2026_YM
    release_id: str | None = None
    supersedes_id: str | None = None
    supersedes_revision: int | None = None
    movement_id: str | None = None
    record_type: str = "D07_COMMERCIAL_JOIN"

    def __post_init__(self) -> None:
        for fname in (
            "nomination_id",
            "confirmed_delivery_id",
            "eligible_stock_id",
            "settlement_id",
            "invoice_id",
            "branch_id",
            "record_type",
        ):
            require_non_empty_str(fname, getattr(self, fname))
        if self.record_type != "D07_COMMERCIAL_JOIN":
            raise ValueError(
                f"D07CommercialJoinRecord.record_type must be 'D07_COMMERCIAL_JOIN', got {self.record_type!r}"
            )
        if self.release_id is not None:
            require_non_empty_str("release_id", self.release_id)
        if self.movement_id is not None:
            require_non_empty_str("movement_id", self.movement_id)
        if self.substitution_id is not None:
            require_non_empty_str("substitution_id", self.substitution_id)
        if self.receipt_id is not None and not isinstance(self.receipt_id, str):
            raise ValueError(f"receipt_id must be str or None, got {self.receipt_id!r}")
        if self.outcome_kind not in ALLOWED_OUTCOME_KINDS:
            raise ValueError(
                f"outcome_kind must be one of {sorted(ALLOWED_OUTCOME_KINDS)}, got {self.outcome_kind!r}"
            )
        require_strict_finite_real("service_shortfall_bbl", self.service_shortfall_bbl, min_value=0.0)
        if self.benchmark_price_cents_per_bbl is not None:
            require_strict_int(
                "benchmark_price_cents_per_bbl", self.benchmark_price_cents_per_bbl, min_value=0
            )
        require_strict_int("posting_revision", self.posting_revision, min_value=1)
        require_strict_int("quantity_num", self.quantity_num, min_value=0)
        require_strict_int("quantity_den", self.quantity_den, min_value=1)
        if self.unit not in ALLOWED_UNITS:
            raise ValueError(f"Unsupported unit {self.unit!r}")
        if self.provenance_class not in ALLOWED_PROVENANCE_CLASSES:
            raise ValueError(f"Invalid provenance_class {self.provenance_class!r}")
        validate_june_2026_anchor(self.period_code, self.period_ym)

        start_dt = parse_utc_strict(self.time_window_start_utc)
        end_dt = parse_utc_strict(self.time_window_end_utc)
        if start_dt >= end_dt:
            raise ValueError("D07 time_window_start_utc must precede time_window_end_utc")
        rec_dt = parse_utc_strict(self.recorded_at_utc)
        pub_dt = parse_utc_strict(self.published_at_utc)
        del_dt = parse_utc_strict(self.delivered_at_utc)
        idx_dt = parse_utc_strict(self.indexed_at_utc)
        if not (rec_dt <= pub_dt <= del_dt <= idx_dt):
            raise ValueError(
                "D07 lifecycle timestamps must satisfy recorded <= published <= delivered <= indexed"
            )
        if (self.supersedes_id is None) != (self.supersedes_revision is None):
            raise ValueError("supersedes_id and supersedes_revision must both be set or both be None")
        if self.supersedes_id is not None:
            require_non_empty_str("supersedes_id", self.supersedes_id)
            require_strict_int("supersedes_revision", self.supersedes_revision, min_value=1)
            if (
                self.supersedes_id == self.invoice_id
                and self.supersedes_revision >= self.posting_revision
            ):
                raise ValueError(
                    f"D07 cannot supersede same or newer revision ({self.invoice_id} r{self.posting_revision} -> r{self.supersedes_revision})"
                )

    @property
    def tx_key(self) -> tuple[str, str, int]:
        return (self.record_type, self.invoice_id, self.posting_revision)

    @property
    def revision(self) -> int:
        return self.posting_revision

    @property
    def unit_cost_cents(self) -> int | None:
        return self.benchmark_price_cents_per_bbl

    def payload_sha256(self) -> str:
        return canonical_json_sha256(asdict(self))


@dataclass(frozen=True)
class D08UtilityCostFactorRecord:
    """D08 utility, fuel, sulfur recovery, availability, and opening-stock cost factors."""

    factor_id: str
    period_code: str
    period_ym: str
    revision: int
    effective_at_utc: str
    recorded_at_utc: str
    published_at_utc: str
    utility_name: str
    specific_factor_value: float
    specific_factor_basis: str
    specific_factor_provenance: str
    fuel_energy_content_mmbtu_per_unit: float
    fuel_energy_provenance: str
    purchased_qty: float
    purchased_unit: str
    purchased_price_cents_per_unit: int | None
    purchased_provenance: str
    sulfur_recovery_wt_pct: float
    sulfur_recovery_provenance: str
    residual_stream_kg: float
    residual_stream_basis: str
    residual_stream_provenance: str
    availability_calendar_hours: float
    availability_provenance: str
    opening_stock_qty: float
    opening_stock_unit: str
    opening_stock_provenance: str

    def __post_init__(self) -> None:
        for fname in (
            "factor_id",
            "utility_name",
            "specific_factor_basis",
            "purchased_unit",
            "opening_stock_unit",
        ):
            require_non_empty_str(fname, getattr(self, fname))
        validate_june_2026_anchor(self.period_code, self.period_ym)
        require_strict_int("revision", self.revision, min_value=1)
        eff_dt = parse_utc_strict(self.effective_at_utc)
        rec_dt = parse_utc_strict(self.recorded_at_utc)
        pub_dt = parse_utc_strict(self.published_at_utc)
        if eff_dt > pub_dt or rec_dt > pub_dt:
            raise ValueError("D08 effective/recorded timestamps must not exceed published_at_utc")

        require_strict_finite_real("specific_factor_value", self.specific_factor_value, min_value=0.0)
        require_strict_finite_real(
            "fuel_energy_content_mmbtu_per_unit",
            self.fuel_energy_content_mmbtu_per_unit,
            min_value=0.0,
        )
        require_strict_finite_real("purchased_qty", self.purchased_qty, min_value=0.0)
        if self.purchased_price_cents_per_unit is not None:
            require_strict_int(
                "purchased_price_cents_per_unit",
                self.purchased_price_cents_per_unit,
                min_value=0,
            )
        require_strict_finite_real(
            "sulfur_recovery_wt_pct", self.sulfur_recovery_wt_pct, min_value=0.0, max_value=100.0
        )
        require_strict_finite_real("residual_stream_kg", self.residual_stream_kg, min_value=0.0)
        if self.residual_stream_basis not in ALLOWED_RESIDUAL_BASES:
            raise ValueError(
                f"residual_stream_basis must be one of {sorted(ALLOWED_RESIDUAL_BASES)}, got {self.residual_stream_basis!r}"
            )
        if self.purchased_unit not in ALLOWED_UNITS:
            raise ValueError(
                f"Unsupported purchased_unit {self.purchased_unit!r}; expected one of {sorted(ALLOWED_UNITS)}"
            )
        if self.opening_stock_unit not in ALLOWED_UNITS:
            raise ValueError(
                f"Unsupported opening_stock_unit {self.opening_stock_unit!r}; expected one of {sorted(ALLOWED_UNITS)}"
            )
        require_strict_finite_real(
            "availability_calendar_hours",
            self.availability_calendar_hours,
            min_value=0.0,
            max_value=720.0,
        )
        require_strict_finite_real("opening_stock_qty", self.opening_stock_qty, min_value=0.0)
        for pfield in (
            "specific_factor_provenance",
            "fuel_energy_provenance",
            "purchased_provenance",
            "sulfur_recovery_provenance",
            "residual_stream_provenance",
            "availability_provenance",
            "opening_stock_provenance",
        ):
            pval = getattr(self, pfield)
            if pval not in ALLOWED_PROVENANCE_CLASSES:
                raise ValueError(f"{pfield} must be valid provenance class, got {pval!r}")


@dataclass(frozen=True)
class ProvisionalDifference:
    """Explicit unmatched or provisional item awaiting Planning and Finance sign-off."""

    item_id: str
    record_type: str
    source_id: str
    revision: int
    reason_code: str
    detail: str
    expected_cents: int | None
    observed_cents: int | None
    owner_confirmation_status: str = OWNER_STATUS_PENDING
    owner_confirmation_ref: str | None = None
    settled: bool = False

    def __post_init__(self) -> None:
        for fname in ("item_id", "record_type", "source_id", "reason_code", "detail"):
            require_non_empty_str(fname, getattr(self, fname))
        require_strict_int("revision", self.revision, min_value=1)
        if self.expected_cents is not None:
            require_strict_int("expected_cents", self.expected_cents)
        if self.observed_cents is not None:
            require_strict_int("observed_cents", self.observed_cents)
        if not isinstance(self.settled, bool):
            raise ValueError(f"settled must be a bool, got {self.settled!r}")
        if self.owner_confirmation_ref is not None and not isinstance(
            self.owner_confirmation_ref, str
        ):
            raise ValueError("owner_confirmation_ref must be str or None")
        if self.owner_confirmation_status not in ALLOWED_OWNER_STATUSES:
            raise ValueError(
                f"Unknown owner confirmation status: {self.owner_confirmation_status!r}"
            )
        has_ref = bool(self.owner_confirmation_ref and self.owner_confirmation_ref.strip())
        if self.owner_confirmation_status == OWNER_STATUS_CONFIRMED and not has_ref:
            raise ValueError(
                "CONFIRMED_PLANNING_AND_FINANCE requires a non-empty owner_confirmation_ref regardless of settled"
            )
        if not can_settle_provisional(has_ref, self.owner_confirmation_status) and self.settled:
            raise ValueError(
                "Provisional difference cannot be settled without explicit Planning and Finance owner confirmation reference"
            )


def validate_non_report_source(source_endpoint_hint: str | None) -> None:
    """Fail closed if an independent rebuild tries to read a report endpoint or Variance_Calc."""
    if source_endpoint_hint is None:
        return
    hint = require_non_empty_str("source_endpoint_hint", source_endpoint_hint)
    if _FORBIDDEN_REBUILD_HINT_RE.search(hint):
        raise ValueError(
            f"Independent ledger rebuild forbids report endpoints and Variance_Calc formulas: {hint!r}"
        )


def _is_visible_at_cutoff(rec: Any, cutoff_dt: datetime) -> bool:
    """Single cutoff predicate shared by export arrays and rebuild_ledger_from_transactions."""
    pub_dt = parse_utc_strict(rec.published_at_utc)
    if hasattr(rec, "delivered_at_utc"):
        del_dt = parse_utc_strict(rec.delivered_at_utc)
        idx_dt = parse_utc_strict(rec.indexed_at_utc)
        return pub_dt <= cutoff_dt and del_dt <= cutoff_dt and idx_dt <= cutoff_dt
    return pub_dt <= cutoff_dt


def rebuild_ledger_from_transactions(
    records: Sequence[D01MovementRecord | D07CommercialJoinRecord],
    *,
    cutoff_utc: str,
    expected_receipt_ids: set[str] | frozenset[str] | None = None,
    source_endpoint_hint: str | None = None,
) -> dict[str, Any]:
    """Rebuild ledger state independently from immutable source transactions.

    - Keys every transaction by ``(record_type, source_id, revision)``.
    - Never double-counts exact or conflicting duplicate keys; records conflict
      and fails closed (``reconciled = False``).
    - Flags missing or unlinked receipts without inventing settlement totals.
    - Excludes postings whose published/delivered/indexed timestamps exceed
      ``cutoff_utc`` and records them as delayed postings.
    - Preserves both original and revised entries in ``history_transactions``
      for corrections (``supersedes_id`` / ``supersedes_revision``), counting
      only the active non-superseded revision at ``cutoff_utc``.
    - Separates ``FORECAST_PROBABILITY`` rows strictly from ``REALIZED_OUTCOME``
      and ``D01_MOVEMENT`` totals.
    - Keeps unknown costs as ``None`` (never ``0``) and marks the rebuild
      ``reconciled = False`` whenever any active line lacks cost or any
      exception remains pending Planning and Finance confirmation.
    """
    validate_non_report_source(source_endpoint_hint)
    cutoff_dt = parse_utc_strict(cutoff_utc)

    seen_by_key: dict[tuple[str, str, int], tuple[str, D01MovementRecord | D07CommercialJoinRecord]] = {}
    history_entries: list[dict[str, Any]] = []
    duplicate_events: list[dict[str, Any]] = []
    delayed_postings: list[dict[str, Any]] = []
    missing_receipts: list[dict[str, Any]] = []
    provisional_differences: list[ProvisionalDifference] = []
    has_realized_provisional = False
    has_forecast_provisional = False

    def _is_forecast_outcome(rec_obj: Any) -> bool:
        return (
            isinstance(rec_obj, D07CommercialJoinRecord)
            and rec_obj.outcome_kind == "FORECAST_PROBABILITY"
        )

    def _record_diff(
        diff: ProvisionalDifference,
        *,
        is_forecast: bool,
        affects_both: bool = False,
    ) -> None:
        nonlocal has_realized_provisional, has_forecast_provisional
        provisional_differences.append(diff)
        if affects_both:
            has_realized_provisional = True
            has_forecast_provisional = True
        elif is_forecast:
            has_forecast_provisional = True
        else:
            has_realized_provisional = True

    issues: list[str] = []

    eligible_by_key: dict[tuple[str, str, int], D01MovementRecord | D07CommercialJoinRecord] = {}
    conflicted_keys: set[tuple[str, str, int]] = set()

    for rec in records:
        if not isinstance(rec, (D01MovementRecord, D07CommercialJoinRecord)):
            raise ValueError(f"Unsupported transaction record type: {type(rec).__name__}")
        key = rec.tx_key
        rec_type, src_id, rev = key
        digest = rec.payload_sha256()
        line_cents, cost_status = compute_line_total_cents(
            rec.quantity_num, rec.quantity_den, rec.unit_cost_cents
        )

        if key in seen_by_key:
            first_digest, _first_rec = seen_by_key[key]
            dup_kind = "DUPLICATE_EXACT" if first_digest == digest else "DUPLICATE_CONFLICT"
            duplicate_events.append(
                {
                    "record_type": rec_type,
                    "source_id": src_id,
                    "revision": rev,
                    "kind": dup_kind,
                    "first_sha256": first_digest,
                    "duplicate_sha256": digest,
                }
            )
            issues.append(f"{dup_kind}:{rec_type}:{src_id}:r{rev}")
            if dup_kind == "DUPLICATE_CONFLICT":
                conflicted_keys.add(key)
                _f1 = _is_forecast_outcome(_first_rec)
                _f2 = _is_forecast_outcome(rec)
                _record_diff(
                    ProvisionalDifference(
                        item_id=f"PROV-DUP-{src_id}-R{rev}",
                        record_type=rec_type,
                        source_id=src_id,
                        revision=rev,
                        reason_code="DUPLICATE_CONFLICT",
                        detail=f"Conflicting duplicate payload for ({rec_type}, {src_id}, {rev}); never double-counted",
                        expected_cents=None,
                        observed_cents=line_cents,
                    ),
                    is_forecast=(_f1 and _f2),
                    affects_both=(_f1 != _f2),
                )
            # Never double-count either exact or conflicting duplicates.
            continue

        seen_by_key[key] = (digest, rec)
        is_delayed = not _is_visible_at_cutoff(rec, cutoff_dt)
        receipt_ok = bool(rec.receipt_id and rec.receipt_id.strip()) and (
            expected_receipt_ids is None or rec.receipt_id in expected_receipt_ids
        )

        history_entries.append(
            {
                "record_type": rec_type,
                "source_id": src_id,
                "revision": rev,
                "supersedes_id": rec.supersedes_id,
                "supersedes_revision": rec.supersedes_revision,
                "receipt_id": rec.receipt_id,
                "receipt_verified": receipt_ok,
                "published_at_utc": rec.published_at_utc,
                "delivered_at_utc": rec.delivered_at_utc,
                "indexed_at_utc": rec.indexed_at_utc,
                "eligible_at_cutoff": not is_delayed,
                "line_total_cents": line_cents,
                "cost_status": cost_status,
                "payload_sha256": digest,
                "outcome_kind": getattr(rec, "outcome_kind", "REALIZED_MOVEMENT"),
            }
        )

        if is_delayed:
            delayed_postings.append(
                {
                    "record_type": rec_type,
                    "source_id": src_id,
                    "revision": rev,
                    "delivered_at_utc": rec.delivered_at_utc,
                    "indexed_at_utc": rec.indexed_at_utc,
                    "cutoff_utc": cutoff_utc,
                }
            )
            issues.append(f"DELAYED_POSTING_AFTER_CUTOFF:{rec_type}:{src_id}:r{rev}")
            _rec_is_f = _is_forecast_outcome(rec)
            _cross_late = False
            if isinstance(rec, D07CommercialJoinRecord) and rec.supersedes_id is not None:
                _pk = (rec.record_type, rec.supersedes_id, int(rec.supersedes_revision))
                _par = seen_by_key.get(_pk, (None, None))[1]
                if _par is not None and _is_forecast_outcome(_par) != _rec_is_f:
                    _cross_late = True
            _record_diff(
                ProvisionalDifference(
                    item_id=f"PROV-LATE-{src_id}-R{rev}",
                    record_type=rec_type,
                    source_id=src_id,
                    revision=rev,
                    reason_code="DELAYED_POSTING_AFTER_CUTOFF",
                    detail=f"Posting arrived after cutoff {cutoff_utc}; excluded from active close balance",
                    expected_cents=None,
                    observed_cents=line_cents,
                ),
                is_forecast=_rec_is_f,
                affects_both=_cross_late,
            )
            continue

        if not receipt_ok:
            missing_receipts.append(
                {
                    "record_type": rec_type,
                    "source_id": src_id,
                    "revision": rev,
                    "receipt_id": rec.receipt_id,
                }
            )
            issues.append(f"MISSING_RECEIPT:{rec_type}:{src_id}:r{rev}")
            _rec_is_f = _is_forecast_outcome(rec)
            _cross_miss = False
            if isinstance(rec, D07CommercialJoinRecord) and rec.supersedes_id is not None:
                _pk = (rec.record_type, rec.supersedes_id, int(rec.supersedes_revision))
                _par = seen_by_key.get(_pk, (None, None))[1]
                if _par is not None and _is_forecast_outcome(_par) != _rec_is_f:
                    _cross_miss = True
            _record_diff(
                ProvisionalDifference(
                    item_id=f"PROV-RCPT-{src_id}-R{rev}",
                    record_type=rec_type,
                    source_id=src_id,
                    revision=rev,
                    reason_code="MISSING_RECEIPT",
                    detail=f"Receipt missing or unlinked for ({rec_type}, {src_id}, {rev})",
                    expected_cents=None,
                    observed_cents=line_cents,
                ),
                is_forecast=_rec_is_f,
                affects_both=_cross_miss,
            )
            continue

        eligible_by_key[key] = rec

    superseded_keys: set[tuple[str, str, int]] = set()
    excluded_keys: set[tuple[str, str, int]] = set(conflicted_keys)

    def _resolve_supersession_for_type(target_type: str) -> None:
        children_by_parent: dict[tuple[str, str, int], list[tuple[str, str, int]]] = {}
        parent_of: dict[tuple[str, str, int], tuple[str, str, int]] = {}
        for key, rec in eligible_by_key.items():
            if key[0] != target_type or key in excluded_keys or rec.supersedes_id is None:
                continue
            parent_key = (rec.record_type, rec.supersedes_id, int(rec.supersedes_revision))
            if parent_key in conflicted_keys:
                issues.append(
                    f"INVALID_SUPERSESSION_CONFLICTED_PARENT:{key[0]}:{key[1]}:r{key[2]}->{parent_key[1]}:r{parent_key[2]}"
                )
                excluded_keys.add(key)
                _f_rec = _is_forecast_outcome(rec)
                _f_par = (
                    _is_forecast_outcome(seen_by_key[parent_key][1])
                    if parent_key in seen_by_key
                    else None
                )
                _record_diff(
                    ProvisionalDifference(
                        item_id=f"PROV-SUP-CONF-{key[1]}-R{key[2]}",
                        record_type=key[0],
                        source_id=key[1],
                        revision=key[2],
                        reason_code="INVALID_SUPERSESSION_CONFLICTED_PARENT",
                        detail=f"Cannot supersede conflicted parent ({parent_key[0]}, {parent_key[1]}, r{parent_key[2]})",
                        expected_cents=None,
                        observed_cents=None,
                    ),
                    is_forecast=(_f_rec and _f_par is True),
                    affects_both=(_f_par is None or _f_rec != _f_par),
                )
                continue
            if parent_key not in eligible_by_key:
                issues.append(
                    f"INVALID_SUPERSESSION_MISSING_PARENT:{key[0]}:{key[1]}:r{key[2]}->{parent_key[1]}:r{parent_key[2]}"
                )
                excluded_keys.add(key)
                _record_diff(
                    ProvisionalDifference(
                        item_id=f"PROV-SUP-MISS-{key[1]}-R{key[2]}",
                        record_type=key[0],
                        source_id=key[1],
                        revision=key[2],
                        reason_code="INVALID_SUPERSESSION_MISSING_PARENT",
                        detail=f"Supersedes missing or ineligible parent ({parent_key[0]}, {parent_key[1]}, r{parent_key[2]})",
                        expected_cents=None,
                        observed_cents=None,
                    ),
                    is_forecast=_is_forecast_outcome(rec),
                )
                continue
            parent_rec = eligible_by_key[parent_key]
            if parent_rec.branch_id != rec.branch_id:
                issues.append(
                    f"INVALID_SUPERSESSION_CROSS_BRANCH:{key[0]}:{key[1]}:r{key[2]}->{parent_key[1]}:r{parent_key[2]}"
                )
                excluded_keys.add(key)
                _fb1 = _is_forecast_outcome(rec)
                _fb2 = _is_forecast_outcome(parent_rec)
                _record_diff(
                    ProvisionalDifference(
                        item_id=f"PROV-SUP-BR-{key[1]}-R{key[2]}",
                        record_type=key[0],
                        source_id=key[1],
                        revision=key[2],
                        reason_code="INVALID_SUPERSESSION_CROSS_BRANCH",
                        detail=f"Cannot supersede across branches ({rec.branch_id!r} -> {parent_rec.branch_id!r})",
                        expected_cents=None,
                        observed_cents=None,
                    ),
                    is_forecast=(_fb1 and _fb2),
                    affects_both=(_fb1 != _fb2),
                )
                continue
            parent_kind = getattr(parent_rec, "outcome_kind", "REALIZED_MOVEMENT")
            child_kind = getattr(rec, "outcome_kind", "REALIZED_MOVEMENT")
            if parent_kind != child_kind:
                issues.append(
                    f"INVALID_SUPERSESSION_CROSS_OUTCOME:{key[0]}:{key[1]}:r{key[2]}->{parent_key[1]}:r{parent_key[2]}"
                )
                excluded_keys.add(key)
                _record_diff(
                    ProvisionalDifference(
                        item_id=f"PROV-SUP-KIND-{key[1]}-R{key[2]}",
                        record_type=key[0],
                        source_id=key[1],
                        revision=key[2],
                        reason_code="INVALID_SUPERSESSION_CROSS_OUTCOME",
                        detail=f"Cannot supersede across outcome kinds ({child_kind} -> {parent_kind})",
                        expected_cents=None,
                        observed_cents=None,
                    ),
                    is_forecast=False,
                    affects_both=True,
                )
                continue
            parent_of[key] = parent_key
            children_by_parent.setdefault(parent_key, []).append(key)

        cycle_keys: set[tuple[str, str, int]] = set()
        for start in sorted(parent_of):
            if start in cycle_keys:
                continue
            path: list[tuple[str, str, int]] = []
            pos: dict[tuple[str, str, int], int] = {}
            cur: tuple[str, str, int] | None = start
            while cur is not None and cur in parent_of:
                if cur in pos:
                    cycle_keys.update(path[pos[cur] :])
                    break
                pos[cur] = len(path)
                path.append(cur)
                cur = parent_of.get(cur)
        for ckey in sorted(cycle_keys):
            excluded_keys.add(ckey)
            issues.append(f"INVALID_SUPERSESSION_CYCLE:{ckey[0]}:{ckey[1]}:r{ckey[2]}")
            _record_diff(
                ProvisionalDifference(
                    item_id=f"PROV-SUP-CYC-{ckey[1]}-R{ckey[2]}",
                    record_type=ckey[0],
                    source_id=ckey[1],
                    revision=ckey[2],
                    reason_code="INVALID_SUPERSESSION_CYCLE",
                    detail=f"Supersession cycle includes ({ckey[0]}, {ckey[1]}, r{ckey[2]})",
                    expected_cents=None,
                    observed_cents=None,
                ),
                is_forecast=_is_forecast_outcome(eligible_by_key[ckey]),
            )
        forked_parents: list[tuple[str, str, int]] = []
        for parent_key, children in sorted(children_by_parent.items()):
            if parent_key in cycle_keys or parent_key in conflicted_keys:
                continue
            valid_children = [c for c in children if c not in cycle_keys]
            if len(valid_children) > 1:
                forked_parents.append(parent_key)
                excluded_keys.add(parent_key)
                issues.append(
                    f"INVALID_SUPERSESSION_FORK:{parent_key[0]}:{parent_key[1]}:r{parent_key[2]}"
                )
                _record_diff(
                    ProvisionalDifference(
                        item_id=f"PROV-SUP-FORK-P-{parent_key[1]}-R{parent_key[2]}",
                        record_type=parent_key[0],
                        source_id=parent_key[1],
                        revision=parent_key[2],
                        reason_code="INVALID_SUPERSESSION_FORK",
                        detail=f"Supersession parent ({parent_key[0]}, {parent_key[1]}, r{parent_key[2]}) has competing children; excluded from totals",
                        expected_cents=None,
                        observed_cents=None,
                    ),
                    is_forecast=_is_forecast_outcome(eligible_by_key[parent_key]),
                )
                for child_key in sorted(valid_children):
                    excluded_keys.add(child_key)
                    _record_diff(
                        ProvisionalDifference(
                            item_id=f"PROV-SUP-FORK-{child_key[1]}-R{child_key[2]}",
                            record_type=child_key[0],
                            source_id=child_key[1],
                            revision=child_key[2],
                            reason_code="INVALID_SUPERSESSION_FORK",
                            detail=f"Competing supersession child of ({parent_key[0]}, {parent_key[1]}, r{parent_key[2]}); excluded from totals",
                            expected_cents=None,
                            observed_cents=None,
                        ),
                        is_forecast=_is_forecast_outcome(eligible_by_key[child_key]),
                    )
        # Quarantine ancestors of forked parents upward so previously superseded revisions never resurrect.
        for fp in forked_parents:
            anc = parent_of.get(fp)
            seen_anc: set[tuple[str, str, int]] = set()
            while anc is not None and anc not in seen_anc:
                seen_anc.add(anc)
                if anc not in excluded_keys:
                    excluded_keys.add(anc)
                    issues.append(
                        f"INVALID_SUPERSESSION_FORK_ANCESTOR:{anc[0]}:{anc[1]}:r{anc[2]}"
                    )
                    _record_diff(
                        ProvisionalDifference(
                            item_id=f"PROV-SUP-FORKANC-{anc[1]}-R{anc[2]}",
                            record_type=anc[0],
                            source_id=anc[1],
                            revision=anc[2],
                            reason_code="INVALID_SUPERSESSION_FORK_ANCESTOR",
                            detail=f"Ancestor of forked supersession node ({fp[0]}, {fp[1]}, r{fp[2]}); excluded so superseded revision cannot resurrect",
                            expected_cents=None,
                            observed_cents=None,
                        ),
                        is_forecast=(
                            anc in eligible_by_key
                            and _is_forecast_outcome(eligible_by_key[anc])
                        ),
                        affects_both=(anc not in eligible_by_key),
                    )
                anc = parent_of.get(anc)
        changed = True
        while changed:
            changed = False
            for child_key, parent_key in sorted(parent_of.items()):
                if parent_key in excluded_keys and child_key not in excluded_keys:
                    excluded_keys.add(child_key)
                    issues.append(
                        f"INVALID_SUPERSESSION_EXCLUDED_ANCESTOR:{child_key[0]}:{child_key[1]}:r{child_key[2]}->{parent_key[1]}:r{parent_key[2]}"
                    )
                    _record_diff(
                        ProvisionalDifference(
                            item_id=f"PROV-SUP-ANC-{child_key[1]}-R{child_key[2]}",
                            record_type=child_key[0],
                            source_id=child_key[1],
                            revision=child_key[2],
                            reason_code="INVALID_SUPERSESSION_EXCLUDED_ANCESTOR",
                            detail=f"Descends from quarantined parent ({parent_key[0]}, {parent_key[1]}, r{parent_key[2]}); excluded from totals",
                            expected_cents=None,
                            observed_cents=None,
                        ),
                        is_forecast=_is_forecast_outcome(eligible_by_key[child_key]),
                    )
                    changed = True
        for parent_key, children in sorted(children_by_parent.items()):
            if parent_key in cycle_keys or parent_key in conflicted_keys or parent_key in excluded_keys:
                continue
            if any(c not in excluded_keys for c in children):
                superseded_keys.add(parent_key)

    # Phase 1: resolve D01 supersession so quarantined D01s are already in excluded_keys.
    _resolve_supersession_for_type("D01_MOVEMENT")

    # Phase 2: validate D07.movement_id -> D01_MOVEMENT against non-excluded D01 records.
    for key, rec in list(eligible_by_key.items()):
        if key in excluded_keys or not isinstance(rec, D07CommercialJoinRecord) or rec.movement_id is None:
            continue
        d07_del = parse_utc_strict(rec.delivered_at_utc)
        matching_d01 = [
            cand
            for ckey, cand in eligible_by_key.items()
            if ckey[0] == "D01_MOVEMENT"
            and ckey not in excluded_keys
            and ckey[1] == rec.movement_id
            and cand.branch_id == rec.branch_id
            and parse_utc_strict(cand.delivered_at_utc) <= d07_del
        ]
        if not matching_d01:
            issues.append(f"INVALID_MOVEMENT_JOIN:{key[0]}:{key[1]}:r{key[2]}")
            excluded_keys.add(key)
            _rec_is_f = _is_forecast_outcome(rec)
            _cross_join = False
            if rec.supersedes_id is not None:
                _pk = (rec.record_type, rec.supersedes_id, int(rec.supersedes_revision))
                _par = seen_by_key.get(_pk, (None, None))[1]
                if _par is not None and _is_forecast_outcome(_par) != _rec_is_f:
                    _cross_join = True
            _record_diff(
                ProvisionalDifference(
                    item_id=f"PROV-JOIN-{key[1]}-R{key[2]}",
                    record_type=key[0],
                    source_id=key[1],
                    revision=key[2],
                    reason_code="INVALID_MOVEMENT_JOIN",
                    detail=(
                        f"D07 record {key[1]} r{key[2]} references movement_id={rec.movement_id!r} "
                        f"with no eligible same-branch causal D01_MOVEMENT on branch {rec.branch_id!r}"
                    ),
                    expected_cents=None,
                    observed_cents=None,
                ),
                is_forecast=_rec_is_f,
                affects_both=_cross_join,
            )

    # Phase 3: resolve D07 supersession (invalid-join D07 children are already excluded).
    _resolve_supersession_for_type("D07_COMMERCIAL_JOIN")

    active_realized: list[dict[str, Any]] = []
    active_forecasts: list[dict[str, Any]] = []
    realized_values: list[int | None] = []
    forecast_values: list[int | None] = []

    for key in sorted(eligible_by_key):
        if key in superseded_keys or key in excluded_keys:
            continue
        rec = eligible_by_key[key]
        line_cents, cost_status = compute_line_total_cents(
            rec.quantity_num, rec.quantity_den, rec.unit_cost_cents
        )
        entry = {
            "record_type": key[0],
            "source_id": key[1],
            "revision": key[2],
            "release_id": rec.release_id,
            "receipt_id": rec.receipt_id,
            "line_total_cents": line_cents,
            "cost_status": cost_status,
            "outcome_kind": getattr(rec, "outcome_kind", "REALIZED_MOVEMENT"),
            "payload_sha256": rec.payload_sha256(),
        }
        if isinstance(rec, D07CommercialJoinRecord) and rec.outcome_kind == "FORECAST_PROBABILITY":
            active_forecasts.append(entry)
            forecast_values.append(line_cents)
            if cost_status == "UNKNOWN_COST":
                issues.append(f"UNKNOWN_COST_FORECAST:{key[0]}:{key[1]}:r{key[2]}")
                _record_diff(
                    ProvisionalDifference(
                        item_id=f"PROV-FCOST-{key[1]}-R{key[2]}",
                        record_type=key[0],
                        source_id=key[1],
                        revision=key[2],
                        reason_code="UNKNOWN_COST_FORECAST",
                        detail=f"Unit cost missing for forecast ({key[0]}, {key[1]}, {key[2]}); kept as None, never zero",
                        expected_cents=None,
                        observed_cents=None,
                    ),
                    is_forecast=True,
                )
            continue

        active_realized.append(entry)
        realized_values.append(line_cents)
        if cost_status == "UNKNOWN_COST":
            issues.append(f"UNKNOWN_COST:{key[0]}:{key[1]}:r{key[2]}")
            _record_diff(
                ProvisionalDifference(
                    item_id=f"PROV-COST-{key[1]}-R{key[2]}",
                    record_type=key[0],
                    source_id=key[1],
                    revision=key[2],
                    reason_code="UNKNOWN_COST",
                    detail=f"Unit cost missing for ({key[0]}, {key[1]}, {key[2]}); kept as None, never zero",
                    expected_cents=None,
                    observed_cents=None,
                ),
                is_forecast=False,
            )

    # Also guard reverse input order where any child (including delayed or missing-receipt) precedes its opposite-outcome parent.
    for rec in records:
        if isinstance(rec, D07CommercialJoinRecord) and rec.supersedes_id is not None:
            _pk = (rec.record_type, rec.supersedes_id, int(rec.supersedes_revision))
            _par = seen_by_key.get(_pk, (None, None))[1]
            if _par is not None and _is_forecast_outcome(_par) != _is_forecast_outcome(rec):
                has_realized_provisional = True
                has_forecast_provisional = True

    realized_summary = summarize_cent_totals(realized_values)
    forecast_summary = summarize_cent_totals(forecast_values)
    reconciled = (
        not issues
        and not provisional_differences
        and realized_summary["reconciled_cost_complete"]
        and forecast_summary["reconciled_cost_complete"]
    )
    settled_total_cents = (
        realized_summary["settled_total_cents"]
        if (not has_realized_provisional and realized_summary["reconciled_cost_complete"])
        else None
    )
    return {
        "cutoff_utc": cutoff_utc,
        "status": "RECONCILED" if reconciled else "FAIL_CLOSED",
        "reconciled": reconciled,
        "owner_confirmation_status": OWNER_STATUS_PENDING,
        "active_realized_transactions": active_realized,
        "active_forecast_transactions": active_forecasts,
        "history_transactions": history_entries,
        "superseded_keys": [
            {"record_type": k[0], "source_id": k[1], "revision": k[2]}
            for k in sorted(superseded_keys)
        ],
        "duplicate_events": duplicate_events,
        "delayed_postings": delayed_postings,
        "missing_receipts": missing_receipts,
        "issues": issues,
        "provisional_differences": [asdict(p) for p in provisional_differences],
        "settled_total_cents": settled_total_cents,
        "known_realized_subtotal_cents": realized_summary["known_subtotal_cents"],
        "unknown_cost_line_count": realized_summary["unknown_cost_line_count"],
        "forecast_total_cents": (
            forecast_summary["settled_total_cents"]
            if (not has_forecast_provisional and forecast_summary["reconciled_cost_complete"])
            else None
        ),
        "forecast_unknown_cost_line_count": forecast_summary["unknown_cost_line_count"],
    }


def check_control_volume_balance(
    debit_kg: float,
    credit_kg: float,
    transit_delta_kg: float,
    loss_kg: float,
    *,
    throughput_kg: float | None = None,
) -> dict[str, Any]:
    """V05 paired transfer mass conservation check with ``1e-9 * max(1.0, kg)`` tolerance."""
    d_kg = require_strict_finite_real("debit_kg", debit_kg, min_value=0.0)
    c_kg = require_strict_finite_real("credit_kg", credit_kg, min_value=0.0)
    t_kg = require_strict_finite_real("transit_delta_kg", transit_delta_kg)
    l_kg = require_strict_finite_real("loss_kg", loss_kg, min_value=0.0)
    if throughput_kg is None:
        scale_raw = _nan_propagating_max(abs(d_kg), abs(c_kg))
    else:
        scale_raw = abs(require_strict_finite_real("throughput_kg", throughput_kg, min_value=0.0))
    scale = _nan_propagating_max(1.0, scale_raw)
    residual_kg = d_kg - (c_kg + t_kg + l_kg)
    tolerance_kg = 1e-9 * scale
    balanced = (
        math.isfinite(residual_kg)
        and math.isfinite(tolerance_kg)
        and check_paired_transfer_tolerance(residual_kg, scale)
    )
    return {
        "balanced": balanced,
        "debit_kg": d_kg,
        "credit_kg": c_kg,
        "transit_delta_kg": t_kg,
        "loss_kg": l_kg,
        "throughput_kg": scale,
        "residual_kg": residual_kg,
        "abs_residual_kg": abs(residual_kg),
        "tolerance_kg": tolerance_kg,
    }


def check_paired_transfer_tolerance(residual_kg: float, throughput_kg: float) -> bool:
    """Pure-Python V05 tolerance predicate suitable for CrossHair verification."""
    res = require_strict_finite_real("residual_kg", residual_kg)
    tp = require_strict_finite_real("throughput_kg", throughput_kg, min_value=0.0)
    scale = _nan_propagating_max(1.0, tp)
    return abs(res) <= 1e-9 * scale


@dataclass(frozen=True)
class TransferLeg:
    """One paired transfer leg used by the V05 atomic batch check."""

    leg_id: str
    movement_id: str
    from_node: str
    to_node: str
    debit_kg: float
    credit_kg: float
    transit_delta_kg: float
    loss_kg: float
    sulfur_in_wt_pct: float
    sulfur_out_wt_pct: float
    destination_capacity_kg: float | None = None
    transit_delayed: bool = False
    diverted_to: str | None = None
    force_failure: str | None = None

    def __post_init__(self) -> None:
        for fname in ("leg_id", "movement_id", "from_node", "to_node"):
            require_non_empty_str(fname, getattr(self, fname))
        for node_field in ("from_node", "to_node"):
            node_val = getattr(self, node_field)
            if node_val.strip().startswith("IN_TRANSIT:"):
                raise ValueError(
                    f"TransferLeg.{node_field} cannot use reserved 'IN_TRANSIT:' prefix: {node_val!r}"
                )
        require_strict_finite_real("debit_kg", self.debit_kg, min_value=0.0)
        require_strict_finite_real("credit_kg", self.credit_kg, min_value=0.0)
        require_strict_finite_real("transit_delta_kg", self.transit_delta_kg)
        require_strict_finite_real("loss_kg", self.loss_kg, min_value=0.0)
        require_strict_finite_real("sulfur_in_wt_pct", self.sulfur_in_wt_pct, min_value=0.0, max_value=100.0)
        require_strict_finite_real("sulfur_out_wt_pct", self.sulfur_out_wt_pct, min_value=0.0, max_value=100.0)
        if self.destination_capacity_kg is not None:
            require_strict_finite_real(
                "destination_capacity_kg", self.destination_capacity_kg, min_value=0.0
            )
        if not isinstance(self.transit_delayed, bool):
            raise ValueError("transit_delayed must be a bool")
        if self.diverted_to is not None:
            require_non_empty_str("diverted_to", self.diverted_to)
            if self.diverted_to.strip().startswith("IN_TRANSIT:"):
                raise ValueError(
                    f"TransferLeg.diverted_to cannot use reserved 'IN_TRANSIT:' prefix: {self.diverted_to!r}"
                )


def apply_paired_transfer_batch(
    initial_balances_kg: Mapping[str, float],
    legs: Sequence[TransferLeg],
) -> dict[str, Any]:
    """Execute paired transfer legs atomically; roll back all legs on any failure."""
    snapshot = {
        require_non_empty_str("node", node): require_strict_finite_real(f"balance[{node}]", bal, min_value=0.0)
        for node, bal in initial_balances_kg.items()
    }
    working = dict(snapshot)
    leg_checks: list[dict[str, Any]] = []
    diverted_movements: list[dict[str, str]] = []
    in_transit_movements: list[dict[str, Any]] = []
    committed_legs: list[str] = []

    def _rollback(failed_leg_id: str, reason: str) -> dict[str, Any]:
        return {
            "committed": False,
            "failed_leg_id": failed_leg_id,
            "failure_reason": reason,
            "final_balances_kg": dict(snapshot),
            "committed_legs": [],
            "rolled_back_legs": [leg.leg_id for leg in legs],
            "diverted_movements": [],
            "in_transit_movements": [],
            "leg_checks": leg_checks,
        }

    for leg in legs:
        if leg.force_failure:
            leg_checks.append({"leg_id": leg.leg_id, "ok": False, "reason": leg.force_failure})
            return _rollback(leg.leg_id, leg.force_failure)

        in_throughput_kg = leg.debit_kg + max(0.0, -leg.transit_delta_kg)
        out_throughput_kg = leg.credit_kg + max(0.0, leg.transit_delta_kg) + leg.loss_kg
        leg_throughput_kg = _nan_propagating_max(in_throughput_kg, out_throughput_kg)
        bal_chk = check_control_volume_balance(
            leg.debit_kg,
            leg.credit_kg,
            leg.transit_delta_kg,
            leg.loss_kg,
            throughput_kg=leg_throughput_kg,
        )
        if not bal_chk["balanced"]:
            leg_checks.append(
                {"leg_id": leg.leg_id, "ok": False, "reason": "MASS_BALANCE_VIOLATION", "balance": bal_chk}
            )
            return _rollback(leg.leg_id, "MASS_BALANCE_VIOLATION")

        if leg.transit_delta_kg >= 0.0:
            sulfur_in_kg = leg.debit_kg * (leg.sulfur_in_wt_pct / 100.0)
            sulfur_out_kg = (leg.credit_kg + leg.transit_delta_kg + leg.loss_kg) * (
                leg.sulfur_out_wt_pct / 100.0
            )
        else:
            sulfur_in_kg = (leg.debit_kg + (-leg.transit_delta_kg)) * (
                leg.sulfur_in_wt_pct / 100.0
            )
            sulfur_out_kg = (leg.credit_kg + leg.loss_kg) * (leg.sulfur_out_wt_pct / 100.0)
        s_tol = 1e-9 * _nan_propagating_max(1.0, leg_throughput_kg)
        if abs(sulfur_in_kg - sulfur_out_kg) > s_tol:
            leg_checks.append(
                {
                    "leg_id": leg.leg_id,
                    "ok": False,
                    "reason": "SULFUR_CONSERVATION_VIOLATION",
                    "sulfur_in_kg": sulfur_in_kg,
                    "sulfur_out_kg": sulfur_out_kg,
                    "tolerance_kg": s_tol,
                }
            )
            return _rollback(leg.leg_id, "SULFUR_CONSERVATION_VIOLATION")

        in_transit_node = f"IN_TRANSIT:{leg.movement_id}"
        projected_transit_kg = working.get(in_transit_node, 0.0) + leg.transit_delta_kg
        if projected_transit_kg < -1e-9:
            leg_checks.append(
                {
                    "leg_id": leg.leg_id,
                    "ok": False,
                    "reason": "NEGATIVE_IN_TRANSIT_BALANCE",
                    "projected_transit_kg": projected_transit_kg,
                }
            )
            return _rollback(leg.leg_id, "NEGATIVE_IN_TRANSIT_BALANCE")

        src_bal = working.get(leg.from_node, 0.0)
        if src_bal + 1e-9 < leg.debit_kg:
            leg_checks.append({"leg_id": leg.leg_id, "ok": False, "reason": "INSUFFICIENT_SOURCE_STOCK"})
            return _rollback(leg.leg_id, "INSUFFICIENT_SOURCE_STOCK")

        # Debit source BEFORE reading destination balance so self-transfers
        # (from_node == dest_node) conserve mass and preserve losses.
        working[leg.from_node] = max(0.0, src_bal - leg.debit_kg)
        dest_node = leg.diverted_to if leg.diverted_to is not None else leg.to_node
        dest_bal = working.get(dest_node, 0.0)
        if (
            leg.destination_capacity_kg is not None
            and dest_bal + leg.credit_kg > leg.destination_capacity_kg + 1e-9
        ):
            leg_checks.append(
                {
                    "leg_id": leg.leg_id,
                    "ok": False,
                    "reason": "DESTINATION_CAPACITY_EXCEEDED",
                    "destination": dest_node,
                    "projected_kg": dest_bal + leg.credit_kg,
                    "capacity_kg": leg.destination_capacity_kg,
                }
            )
            return _rollback(leg.leg_id, "DESTINATION_CAPACITY_EXCEEDED")

        if leg.transit_delayed:
            if leg.credit_kg > 0.0:
                working[dest_node] = dest_bal + leg.credit_kg
            working[in_transit_node] = max(0.0, projected_transit_kg)
            in_transit_movements.append(
                {"leg_id": leg.leg_id, "movement_id": leg.movement_id, "transit_delta_kg": leg.transit_delta_kg}
            )
        else:
            working[dest_node] = dest_bal + leg.credit_kg
            if leg.transit_delta_kg != 0.0:
                working[in_transit_node] = max(0.0, projected_transit_kg)

        if leg.diverted_to is not None:
            diverted_movements.append(
                {
                    "leg_id": leg.leg_id,
                    "movement_id": leg.movement_id,
                    "planned_to": leg.to_node,
                    "diverted_to": leg.diverted_to,
                }
            )

        committed_legs.append(leg.leg_id)
        leg_checks.append({"leg_id": leg.leg_id, "ok": True, "destination": dest_node, "balance": bal_chk})

    return {
        "committed": True,
        "failed_leg_id": None,
        "failure_reason": None,
        "final_balances_kg": working,
        "committed_legs": committed_legs,
        "rolled_back_legs": [],
        "diverted_movements": diverted_movements,
        "in_transit_movements": in_transit_movements,
        "leg_checks": leg_checks,
    }


def _usd_to_cents_exact(value: float) -> int:
    """Convert a finite USD amount to exact integer cents without binary float drift."""
    fval = require_strict_finite_real("usd_amount", value)
    return int(round(Fraction(str(fval)) * 100))


def run_j26_v06_ledger_check() -> dict[str, Any]:
    """V06 PO-12b check calling existing planning_lp and backcasting lazily.

    Does NOT duplicate margin-bridge math; asserts zero infeasible
    recommendations, separate calibration attribution on the demo case, and
    exact integer-cent currency reconciliation.
    """
    from intelligence.optimization.backcasting import (
        evaluate_lp_setpoints_in_wp1_physics,
        run_uc3_three_way_backcast,
    )
    from intelligence.optimization.planning_lp import PlanningLPInputs, solve_planning_lp

    # 1. 36k under 30k K-201 derate must be rejected as infeasible.
    p_36k = PlanningLPInputs(
        case_id="J26-36K-UNDER-30K",
        branch_id="scn-a-baseline",
        hcu_max_bpd=30000.0,
        fixed_hcu_bpd=36000.0,
    )
    r_36k = solve_planning_lp(p_36k)

    # 2. H2CONT 75 t/d edge: uncalibrated LP over-requests ~0.2 bbl/d above WP-1 max;
    #    forced 26,000 bbl/d is LP-infeasible; both are blocked from recommendation.
    p_h2_edge = PlanningLPInputs(
        case_id="J26-H2CONT-75",
        branch_id="scn-a-h2cont",
        hcu_max_bpd=30000.0,
        h2_hcu_headroom_t_per_day=75.0,
    )
    r_h2_edge = solve_planning_lp(p_h2_edge)
    chk_h2_edge = evaluate_lp_setpoints_in_wp1_physics(
        r_h2_edge, p_h2_edge, compressor_circ_fraction=0.75, h2_allocable_t_per_day=75.0
    )
    p_h2_over = replace(p_h2_edge, case_id="J26-H2CONT-75-OVER", fixed_hcu_bpd=26000.0)
    r_h2_over = solve_planning_lp(p_h2_over)

    # 3. June summer CBOB RVP cap (7.80 psi): linear LP passes while Chevron RVP fails.
    p_rvp = PlanningLPInputs(
        case_id="J26-SUMMER-RVP-780",
        branch_id="ops-2026-06",
        hcu_max_bpd=30000.0,
        bob_rvp_max_psi=7.80,
        butane_max_vol_frac=0.06,
    )
    r_rvp = solve_planning_lp(p_rvp)
    chk_rvp = evaluate_lp_setpoints_in_wp1_physics(
        r_rvp, p_rvp, compressor_circ_fraction=0.75, rvp_cap_psi=7.80
    )

    # 4. Demo case unchanged calibration check via existing backcasting bridge.
    plan = PlanningLPInputs(
        case_id="SCN-A-T125", branch_id="scn-a-baseline", hcu_max_bpd=30000.0
    )
    alt = replace(
        plan,
        case_id="SCN-A-UC3-ALT",
        branch_id="scn-a-alt",
        delta_hcu_ulsd_yield_vol=0.012,
        butane_max_vol_frac=0.034,
        price_ulsd=106.0,
    )
    bc = run_uc3_three_way_backcast(
        plan,
        0.442,
        0.034,
        alt,
        assumed_delta_usd_per_day=-125000.0,
        compressor_circ_fraction=0.75,
        rvp_cap_psi=9.0,
    )

    plan_cents = _usd_to_cents_exact(bc["pi_orig_plan_usd_per_day"])
    recal_cents = _usd_to_cents_exact(bc["pi_recal_plan_usd_per_day"])
    cal_cents = _usd_to_cents_exact(bc["lp_calibration_effect_usd_per_day"])
    op_cents = _usd_to_cents_exact(bc["operating_difference_usd_per_day"])
    res_cents = _usd_to_cents_exact(bc["execution_and_exogenous_residual_usd_per_day"])
    total_cents = _usd_to_cents_exact(bc["total_delta_usd_per_day"])
    quote_cents = _usd_to_cents_exact(bc["quote_effect_usd_per_day"])
    cent_identity_residual = (cal_cents + op_cents + res_cents) - total_cents

    zero_infeasible_recommended = (
        r_36k["feasibility_status"] != "FEASIBLE"
        and r_h2_over["feasibility_status"] != "FEASIBLE"
        and not chk_h2_edge["closed_loop_feasible"]
        and not chk_rvp["closed_loop_feasible"]
        and bc["schedule_recommended"] is False
    )
    calibration_separated = (
        recal_cents != plan_cents
        and cal_cents != 0
        and bc["po12b_nonzero_calibration_proven"] is True
        and bc["recal_closed_loop"]["closed_loop_feasible"] is True
    )
    return {
        "check_id": "V06-PO12B-JUNE-2026",
        "zero_infeasible_recommended": zero_infeasible_recommended,
        "calibration_separated": calibration_separated,
        "cent_identity_residual": cent_identity_residual,
        "currency_reconciled_exact_cents": cent_identity_residual == 0,
        "cases": {
            "36k_under_30k": {
                "lp_status": r_36k["feasibility_status"],
                "recommended": False,
            },
            "h2cont_75_edge": {
                "lp_status": r_h2_edge["feasibility_status"],
                "lp_hcu_feed_bpd": r_h2_edge["setpoints"]["hcu_feed_bpd"],
                "wp1_max_feed_bpd": chk_h2_edge["hcu_mechanistic_max_feed_bpd"],
                "wp1_closed_loop_feasible": chk_h2_edge["closed_loop_feasible"],
                "wp1_violations": chk_h2_edge["violations"],
                "forced_26k_lp_status": r_h2_over["feasibility_status"],
                "recommended": False,
            },
            "summer_chevron_rvp_780": {
                "lp_status": r_rvp["feasibility_status"],
                "linear_rvp_psi": chk_rvp["linear_rvp_psi"],
                "chevron_rvp_psi": chk_rvp["chevron_rvp_psi"],
                "wp1_closed_loop_feasible": chk_rvp["closed_loop_feasible"],
                "wp1_violations": chk_rvp["violations"],
                "recommended": False,
            },
            "demo_backcast_unchanged_calibration": {
                "comparison_status": bc["comparison_status"],
                "schedule_recommended": bc["schedule_recommended"],
                "orig_closed_loop_feasible": bc["orig_closed_loop"]["closed_loop_feasible"],
                "recal_closed_loop_feasible": bc["recal_closed_loop"]["closed_loop_feasible"],
                "po12b_nonzero_calibration_proven": bc["po12b_nonzero_calibration_proven"],
                "pi_orig_plan_cents": plan_cents,
                "pi_recal_plan_cents": recal_cents,
                "lp_calibration_effect_cents": cal_cents,
                "operating_difference_cents": op_cents,
                "execution_residual_cents": res_cents,
                "total_delta_cents": total_cents,
                "quote_effect_cents": quote_cents,
                "cent_identity_residual": cent_identity_residual,
            },
        },
    }


def _build_june_2026_source_records() -> tuple[
    list[D01MovementRecord],
    list[D07CommercialJoinRecord],
    list[D08UtilityCostFactorRecord],
    set[str],
]:
    """Build deterministic June 2026 (M12) D01, D07, and D08 records using existing IDs."""
    d01_records = [
        D01MovementRecord(
            lot_id="LOT-44",
            movement_id="S2-M1",
            sample_id="S2-SMP-1",
            disposition_id="DISP-S2-RECEIPT-HOLD",
            revision=1,
            recipient_role="Supply Planner",
            recipient_id="planner_1",
            receipt_id="RCPT-S2-M1-R1",
            effective_at_utc="2026-06-15T08:00:00Z",
            recorded_at_utc="2026-06-15T08:05:00Z",
            published_at_utc="2026-06-15T08:05:00Z",
            delivered_at_utc="2026-06-15T08:10:00Z",
            indexed_at_utc="2026-06-15T08:11:00Z",
            source_system="logistics_sqlite",
            branch_id="scn-b-s2",
            time_zone="UTC",
            unit="NET_STD_BBL_60F",
            provenance_class="SYNTHETIC",
            quantity_num=500,
            quantity_den=1,
            unit_cost_cents=7050,
            release_id=None,
        ),
        D01MovementRecord(
            lot_id="LOT-44",
            movement_id="S2-M1",
            sample_id="S2-SMP-2",
            disposition_id="DISP-S2-2",
            revision=2,
            recipient_role="Supply Planner",
            recipient_id="planner_1",
            receipt_id="RCPT-S2-M1-R2",
            effective_at_utc="2026-06-15T08:00:00Z",
            recorded_at_utc="2026-06-15T13:05:00Z",
            published_at_utc="2026-06-15T13:10:00Z",
            delivered_at_utc="2026-06-15T13:15:00Z",
            indexed_at_utc="2026-06-15T13:16:00Z",
            source_system="logistics_sqlite",
            branch_id="scn-b-s2",
            time_zone="UTC",
            unit="NET_STD_BBL_60F",
            provenance_class="SYNTHETIC",
            quantity_num=500,
            quantity_den=1,
            unit_cost_cents=7050,
            release_id="REL-S2-L2",
            supersedes_id="S2-M1",
            supersedes_revision=1,
        ),
        D01MovementRecord(
            lot_id="LOT-M12-ULSD-01",
            movement_id="M12-MV-ULSD-01",
            sample_id="SMP-M12-ULSD-01",
            disposition_id="DISP-M12-ULSD-01",
            revision=1,
            recipient_role="Supply Planner",
            recipient_id="planner_1",
            receipt_id="RCPT-M12-MV-ULSD-01",
            effective_at_utc="2026-06-15T10:00:00Z",
            recorded_at_utc="2026-06-15T10:15:00Z",
            published_at_utc="2026-06-15T10:30:00Z",
            delivered_at_utc="2026-06-15T11:00:00Z",
            indexed_at_utc="2026-06-15T11:01:00Z",
            source_system="logistics_sqlite",
            branch_id="ops-2026-06",
            time_zone="UTC",
            unit="NET_STD_BBL_60F",
            provenance_class="SYNTHETIC",
            quantity_num=1500,
            quantity_den=1,
            unit_cost_cents=7050,
            release_id="ART-SCNA-09-MEMO",
        ),
        D01MovementRecord(
            lot_id="LOT-M12-UNPRICED",
            movement_id="M12-ADJ-01",
            sample_id="SMP-M12-01",
            disposition_id="DISP-M12-01",
            revision=1,
            recipient_role="Finance Analyst",
            recipient_id="finance_1",
            receipt_id="RCPT-M12-ADJ-01",
            effective_at_utc="2026-06-28T16:00:00Z",
            recorded_at_utc="2026-07-01T14:50:00Z",
            published_at_utc="2026-07-01T15:00:00Z",
            delivered_at_utc="2026-07-01T15:05:00Z",
            indexed_at_utc="2026-07-01T15:06:00Z",
            source_system="erp_staging",
            branch_id="ops-2026-06",
            time_zone="UTC",
            unit="NET_STD_BBL_60F",
            provenance_class="ESTIMATED",
            quantity_num=125,
            quantity_den=1,
            unit_cost_cents=None,
            release_id="ART-M12-07-VOTRK",
        ),
    ]

    d07_records = [
        D07CommercialJoinRecord(
            nomination_id="NOM-M12-ULSD-01",
            confirmed_delivery_id="CDEL-M12-ULSD-01",
            time_window_start_utc="2026-06-15T00:00:00Z",
            time_window_end_utc="2026-06-16T00:00:00Z",
            eligible_stock_id="TK-301",
            substitution_id=None,
            service_shortfall_bbl=0.0,
            benchmark_price_cents_per_bbl=10400,
            settlement_id="SETTLE-M12-01",
            invoice_id="INV-M12-ULSD-01",
            posting_revision=1,
            outcome_kind="REALIZED_OUTCOME",
            receipt_id="RCPT-INV-M12-01",
            recorded_at_utc="2026-06-16T02:00:00Z",
            published_at_utc="2026-06-16T02:10:00Z",
            delivered_at_utc="2026-06-16T02:20:00Z",
            indexed_at_utc="2026-06-16T02:21:00Z",
            quantity_num=1500,
            quantity_den=1,
            release_id="ART-SCNA-09-MEMO",
            movement_id="M12-MV-ULSD-01",
        ),
        D07CommercialJoinRecord(
            nomination_id="NOM-M12-H2CONT-FCST",
            confirmed_delivery_id="CDEL-M12-H2CONT-FCST",
            time_window_start_utc="2026-06-15T14:00:00Z",
            time_window_end_utc="2026-06-16T14:00:00Z",
            eligible_stock_id="TK-301",
            substitution_id="SUB-24K-PROTECT",
            service_shortfall_bbl=125.0,
            benchmark_price_cents_per_bbl=10600,
            settlement_id="SETTLE-M12-FCST-01",
            invoice_id="FCST-M12-H2CONT-01",
            posting_revision=1,
            outcome_kind="FORECAST_PROBABILITY",
            receipt_id="RCPT-FCST-M12-01",
            recorded_at_utc="2026-06-15T14:30:00Z",
            published_at_utc="2026-06-15T14:35:00Z",
            delivered_at_utc="2026-06-15T14:40:00Z",
            indexed_at_utc="2026-06-15T14:41:00Z",
            quantity_num=125,
            quantity_den=1,
            release_id="SCN-A-H2CONT",
            movement_id=None,
        ),
    ]

    d08_records = [
        D08UtilityCostFactorRecord(
            factor_id="UTIL-M12-H2-HEADER",
            period_code=JUNE_2026_PERIOD_CODE,
            period_ym=JUNE_2026_YM,
            revision=1,
            effective_at_utc="2026-06-01T00:00:00Z",
            recorded_at_utc="2026-06-01T01:00:00Z",
            published_at_utc="2026-06-01T02:00:00Z",
            utility_name="H2_ALLOCABLE",
            specific_factor_value=2.8907,
            specific_factor_basis="t_H2/kbbl_VGO",
            specific_factor_provenance="DERIVED",
            fuel_energy_content_mmbtu_per_unit=5.61,
            fuel_energy_provenance="ESTIMATED",
            purchased_qty=125.0,
            purchased_unit="t",
            purchased_price_cents_per_unit=165000,
            purchased_provenance="SCENARIO_ASSUMPTION",
            sulfur_recovery_wt_pct=99.2,
            sulfur_recovery_provenance="SYNTHETIC",
            residual_stream_kg=420.0,
            residual_stream_basis="BOUNDED_ASSUMPTION",
            residual_stream_provenance="ESTIMATED",
            availability_calendar_hours=720.0,
            availability_provenance="SYNTHETIC",
            opening_stock_qty=230000.0,
            opening_stock_unit="NET_STD_BBL_60F",
            opening_stock_provenance="SYNTHETIC",
        )
    ]

    expected_receipts = {r.receipt_id for r in d01_records if r.receipt_id} | {
        r.receipt_id for r in d07_records if r.receipt_id
    }
    return d01_records, d07_records, d08_records, expected_receipts


def load_monthly_operating_calendar() -> tuple[dict[str, Any], ...]:
    """Read MONTHLY_OPERATING_CALENDAR from ppc018_world_alignment.py via stdlib AST.

    Avoids pulling in scipy (via wm3_plantwide_aging) when verifying calendar
    anchors inside the pure-Python ledger and lean CI test runner.
    """
    alignment_path = (
        Path(__file__).resolve().parents[1] / "generators" / "ppc018_world_alignment.py"
    )
    tree = ast.parse(alignment_path.read_text(encoding="utf-8"), filename=str(alignment_path))
    for node in tree.body:
        target_name = None
        value_node = None
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            target_name = node.target.id
            value_node = node.value
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            target_name = node.targets[0].id
            value_node = node.value
        if target_name == "MONTHLY_OPERATING_CALENDAR" and value_node is not None:
            data = ast.literal_eval(value_node)
            if not isinstance(data, tuple):
                raise ValueError("MONTHLY_OPERATING_CALENDAR must be a tuple")
            return data
    raise ValueError(f"MONTHLY_OPERATING_CALENDAR not found in {alignment_path}")


def _resolve_checked_revision(
    override: str | None = None,
    *,
    dirty_override: bool | None = None,
) -> tuple[str, bool | None]:
    import re
    import subprocess

    repo = Path(__file__).resolve().parents[1]
    if dirty_override is not None and not isinstance(dirty_override, bool):
        raise ValueError(f"checked_revision_dirty must be bool or None, got {dirty_override!r}")
    if override is None and dirty_override is not None:
        raise ValueError("checked_revision_dirty requires an explicit checked_revision SHA")
    if override is not None:
        sha = require_non_empty_str("checked_revision", override)
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise ValueError(f"checked_revision must be a 40-hex commit SHA, got {override!r}")
        return sha, dirty_override
    try:
        sha = subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise RuntimeError(f"Unexpected git rev-parse HEAD output: {sha!r}")
        status_out = subprocess.check_output(
            ["git", "-C", str(repo), "status", "--porcelain"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
        return sha, bool(status_out.strip())
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"Failed to resolve checked_revision from git: {exc}") from exc


def build_june_2026_ledger_export(
    *,
    cutoff_utc: str = "2026-07-02T23:59:59Z",
    checked_revision: str | None = None,
    checked_revision_dirty: bool | None = None,
) -> dict[str, Any]:
    """Build the read-only, SHA-256-digested June 2026 (M12) movement & finance ledger."""
    from generators import equations as eq

    cutoff_dt = parse_utc_strict(cutoff_utc)
    rev_sha, rev_dirty = _resolve_checked_revision(
        checked_revision, dirty_override=checked_revision_dirty
    )
    cal_by_code = {m["code"]: m for m in load_monthly_operating_calendar()}
    m06_entry = cal_by_code[FORBIDDEN_DECEMBER_CODE]
    m12_entry = cal_by_code[JUNE_2026_PERIOD_CODE]
    if m06_entry["ym"] != FORBIDDEN_DECEMBER_YM or m12_entry["ym"] != JUNE_2026_YM:
        raise ValueError(
            f"Unexpected calendar mapping: M06={m06_entry['ym']}, M12={m12_entry['ym']}"
        )

    d01_records, d07_records, d08_records, _ = _build_june_2026_source_records()
    # One shared cutoff predicate for EVERY exported array, rebuild input, and summary field (no future leaks).
    visible_d01 = [r for r in d01_records if _is_visible_at_cutoff(r, cutoff_dt)]
    visible_d07 = [r for r in d07_records if _is_visible_at_cutoff(r, cutoff_dt)]
    visible_d08 = [r for r in d08_records if _is_visible_at_cutoff(r, cutoff_dt)]
    visible_expected_receipts = {r.receipt_id for r in visible_d01 if r.receipt_id} | {
        r.receipt_id for r in visible_d07 if r.receipt_id
    }
    visible_d01_by_key: dict[tuple[str, str], list[D01MovementRecord]] = {}
    for r in visible_d01:
        visible_d01_by_key.setdefault((r.movement_id, r.branch_id), []).append(r)

    movement_commercial_joins: list[dict[str, Any]] = []
    joined_movement_keys: set[tuple[str, str]] = set()
    for d07 in visible_d07:
        if d07.movement_id is None:
            continue
        mv_key = (d07.movement_id, d07.branch_id)
        linked_d01 = sorted(
            (
                r
                for r in visible_d01_by_key.get(mv_key, [])
                if parse_utc_strict(r.delivered_at_utc) <= parse_utc_strict(d07.delivered_at_utc)
            ),
            key=lambda r: r.revision,
        )
        if not linked_d01:
            raise ValueError(
                f"D07 record {d07.nomination_id!r} references missing/incompatible movement_id {d07.movement_id!r}"
            )
        joined_movement_keys.add(mv_key)
        movement_commercial_joins.append(
            {
                "movement_id": d07.movement_id,
                "branch_id": d07.branch_id,
                "join_status": "JOINED_D07",
                "d01_revisions": [r.revision for r in linked_d01],
                "d01_release_ids": [r.release_id for r in linked_d01],
                "d01_lot_ids": sorted({r.lot_id for r in linked_d01}),
                "d01_receipt_ids": [r.receipt_id for r in linked_d01],
                "d01_sample_ids": [r.sample_id for r in linked_d01],
                "d01_disposition_ids": [r.disposition_id for r in linked_d01],
                "nomination_id": d07.nomination_id,
                "confirmed_delivery_id": d07.confirmed_delivery_id,
                "eligible_stock_id": d07.eligible_stock_id,
                "settlement_id": d07.settlement_id,
                "invoice_id": d07.invoice_id,
                "posting_revision": d07.posting_revision,
                "outcome_kind": d07.outcome_kind,
                "provenance_class": d07.provenance_class,
                "join_note": None,
            }
        )

    # Every visible physical D01 movement gets an explicit row in movement_commercial_joins
    # using exact original IDs/versions without inventing fake commercial invoices.
    for mv_key in sorted(visible_d01_by_key):
        if mv_key in joined_movement_keys:
            continue
        movement_id, branch_id = mv_key
        rows = sorted(visible_d01_by_key[mv_key], key=lambda r: r.revision)
        latest = rows[-1]
        is_s2_receipt = movement_id == "S2-M1" and branch_id == "scn-b-s2"
        movement_commercial_joins.append(
            {
                "movement_id": movement_id,
                "branch_id": branch_id,
                "join_status": (
                    "INTERNAL_RECEIPT_NO_D07_INVOICE"
                    if is_s2_receipt
                    else "UNMATCHED_NO_D07_COMMERCIAL_RECORD"
                ),
                "d01_revisions": [r.revision for r in rows],
                "d01_release_ids": [r.release_id for r in rows],
                "d01_lot_ids": sorted({r.lot_id for r in rows}),
                "d01_receipt_ids": [r.receipt_id for r in rows],
                "d01_sample_ids": [r.sample_id for r in rows],
                "d01_disposition_ids": [r.disposition_id for r in rows],
                "nomination_id": None,
                "confirmed_delivery_id": None,
                "eligible_stock_id": None,
                "settlement_id": None,
                "invoice_id": None,
                "posting_revision": None,
                "outcome_kind": "REALIZED_MOVEMENT",
                "provenance_class": latest.provenance_class,
                "join_note": (
                    "Segregated crude receipt into TK-101H; no customer invoice or settlement is visible at this cutoff."
                    if is_s2_receipt
                    else "No matching D07 commercial record is visible at this cutoff."
                ),
            }
        )
    movement_commercial_joins.sort(
        key=lambda j: (j["movement_id"], j["branch_id"], j["invoice_id"] or "")
    )
    rebuild = rebuild_ledger_from_transactions(
        [*visible_d01, *visible_d07],
        cutoff_utc=cutoff_utc,
        expected_receipt_ids=visible_expected_receipts,
    )

    # Derive visibility flags from cutoff-filtered lists and canonical publication timestamps.
    visible_d01_ids = {(r.movement_id, r.revision) for r in visible_d01}
    s2_m1_visible = ("S2-M1", 1) in visible_d01_ids
    # Canonical D+7 UC-3 backcast (ART-SCNA-25-BC-PDF): published/delivered 15:00Z, indexed 15:01Z (60s lag).
    from types import SimpleNamespace

    _backcast_artifact_ts = SimpleNamespace(
        published_at_utc="2026-06-22T15:00:00Z",
        delivered_at_utc="2026-06-22T15:00:00Z",
        indexed_at_utc="2026-06-22T15:01:00Z",
    )
    backcast_visible = _is_visible_at_cutoff(_backcast_artifact_ts, cutoff_dt)
    v05_passing: dict[str, Any] | None = None
    v05_rollback: dict[str, Any] | None = None
    if s2_m1_visible:
        # Canonical Scenario B LOT-44 S2-M1 receipt into TK-101H: EQ-01 mass for 500 bbl at SG 0.871.
        s2_m1_mass_kg = round(eq.volume_bbl_to_mass_kg(500.0, 0.871), 2)
        v05_passing = apply_paired_transfer_batch(
            {"OFFSITE_CRUDE_RECEIPT": 100000.0, "TK-101H": 50000.0},
            [
                TransferLeg(
                    leg_id="LEG-S2-M1",
                    movement_id="S2-M1",
                    from_node="OFFSITE_CRUDE_RECEIPT",
                    to_node="TK-101H",
                    debit_kg=s2_m1_mass_kg,
                    credit_kg=s2_m1_mass_kg,
                    transit_delta_kg=0.0,
                    loss_kg=0.0,
                    sulfur_in_wt_pct=1.45,
                    sulfur_out_wt_pct=1.45,
                    destination_capacity_kg=200000.0,
                )
            ],
        )
        v05_rollback = apply_paired_transfer_batch(
            {"TK-101H": 100000.0, "TK-102": 50000.0},
            [
                TransferLeg(
                    leg_id="LEG-1-OK",
                    movement_id="S2-M1-A",
                    from_node="TK-101H",
                    to_node="TK-102",
                    debit_kg=10000.0,
                    credit_kg=10000.0,
                    transit_delta_kg=0.0,
                    loss_kg=0.0,
                    sulfur_in_wt_pct=1.45,
                    sulfur_out_wt_pct=1.45,
                ),
                TransferLeg(
                    leg_id="LEG-2-FAIL",
                    movement_id="S2-M1-B",
                    from_node="TK-101H",
                    to_node="TK-102",
                    debit_kg=5000.0,
                    credit_kg=5000.0,
                    transit_delta_kg=0.0,
                    loss_kg=0.0,
                    sulfur_in_wt_pct=1.45,
                    sulfur_out_wt_pct=1.45,
                    force_failure="SIMULATED_SECOND_LEG_COMMIT_ERROR",
                ),
            ],
        )
    v06: dict[str, Any] | None = run_j26_v06_ledger_check() if backcast_visible else None

    # Build cutoff-scoped anchors and summary labels strictly from visible records (zero future leaks).
    visible_releases = sorted({r.release_id for r in [*visible_d01, *visible_d07] if r.release_id})
    visible_scna_arts = [rid for rid in ("ART-SCNA-09-MEMO",) if rid in visible_releases]
    visible_scnb_rels = [
        rid for rid in ("REL-S2-P1", "S2-L1", "REL-S2-L1", "S2-P2", "S2-L2", "REL-S2-L2") if rid in visible_releases
    ]
    visible_m12_arts = [rid for rid in ("ART-M12-07-VOTRK",) if rid in visible_releases]
    has_m12_adj = ("M12-ADJ-01", 1) in visible_d01_ids
    first_failing = (
        {
            "id": "M12-ADJ-01",
            "reason": "UNKNOWN_COST",
            "detail": "Unit cost is None on M12-ADJ-01; ledger keeps settled_total_cents=None and reconciled=False",
        }
        if has_m12_adj
        else None
    )
    first_joined = next(
        (
            j
            for j in movement_commercial_joins
            if j["join_status"] == "JOINED_D07"
            and j["outcome_kind"] == "REALIZED_OUTCOME"
            and j["invoice_id"] is not None
        ),
        None,
    )
    active_d01 = [
        t
        for t in rebuild["active_realized_transactions"]
        if t["record_type"] == "D01_MOVEMENT"
    ]
    if first_joined is not None:
        passing_id = (
            f"{first_joined['movement_id']}-R{first_joined['d01_revisions'][-1]}"
            f"+{first_joined['invoice_id']}"
        )
    elif active_d01:
        latest_active = max(active_d01, key=lambda t: (t["revision"], t["source_id"]))
        passing_id = f"{latest_active['source_id']}-R{latest_active['revision']}"
    elif visible_d01:
        latest_visible = max(visible_d01, key=lambda r: (r.revision, r.movement_id))
        passing_id = f"{latest_visible.movement_id}-R{latest_visible.revision}"
    else:
        passing_id = "NONE_VISIBLE_AT_CUTOFF"

    body: dict[str, Any] = {
        "export_schema": "ppc-j26-june-ledger-v1",
        "read_only": True,
        "checked_revision": rev_sha,
        "checked_revision_dirty": rev_dirty,
        "period_anchor": {
            "period_code": JUNE_2026_PERIOD_CODE,
            "period_ym": JUNE_2026_YM,
            "season": m12_entry["season"],
            "theme": m12_entry["theme"] if has_m12_adj else "June 2026 (M12)",
            "calendar_trap_guard": {
                "m06_actual_ym": m06_entry["ym"],
                "m12_actual_ym": m12_entry["ym"],
            },
        },
        "scenario_anchors": {
            "SCN-A": {"event_date": "2026-06-15" if visible_scna_arts else None, "artifacts": visible_scna_arts},
            "SCN-B": {
                "event_date": "2026-06-15" if s2_m1_visible else None,
                "releases": visible_scnb_rels,
                "artifacts": ["ART-SCNB-01-RCPT"] if s2_m1_visible else [],
            },
            "M12": {"artifacts": visible_m12_arts},
        },
        "owner_confirmation_status": OWNER_STATUS_PENDING,
        "cutoff_utc": cutoff_utc,
        "d01_movements": [asdict(r) for r in visible_d01],
        "d07_commercial_joins": [asdict(r) for r in visible_d07],
        "movement_commercial_joins": movement_commercial_joins,
        "d08_utility_cost_factors": [asdict(r) for r in visible_d08],
        "transaction_once_rebuild": rebuild,
        "unmatched_and_provisional": rebuild["provisional_differences"],
        "first_failing_example": first_failing,
        "passing_control": {
            "id": passing_id,
            "v05_committed": v05_passing["committed"] if v05_passing is not None else None,
            "v05_second_leg_rolled_back": (not v05_rollback["committed"]) if v05_rollback is not None else None,
            "v06_zero_infeasible_recommended": v06["zero_infeasible_recommended"] if v06 is not None else None,
            "v06_currency_reconciled_exact_cents": v06["currency_reconciled_exact_cents"] if v06 is not None else None,
        },
        "v05_checks": (
            {"passing_batch": v05_passing, "rollback_batch": v05_rollback}
            if v05_passing is not None
            else None
        ),
        "v06_checks": v06,
    }
    body["export_sha256"] = canonical_json_sha256(body)
    return body
