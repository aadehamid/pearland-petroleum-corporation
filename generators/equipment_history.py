"""Versioned equipment and catalyst history ledger across restarts and month boundaries (J24, #144).

Pure-Python stdlib-only module implementing proposed PO-21 / V14 state-history guarantees:
- Strict numeric validation rejecting bool, NaN, Inf, and |int| > 2**53.
- Strict UTC timestamp parsing rejecting naive datetimes, non-UTC offsets, fold=1,
  and sub-microsecond precision loss.
- Exact calendar-interval hours ({672, 696, 720, 744}) with no fixed 30 d / 720 h / 730 h months.
- Read-only drift audits against frozen Unit 5A and PPC-018 generators (no writes to frozen files).
- Immutable, restartable equipment/catalyst ledger keyed by (unit_id, campaign_id, equipment_id).
- Separate advance, exchanger-cleaning, and catalyst-replacement/regeneration operations.
- Single-producer-per-quantity-per-interval registry over half-open [start, end) intervals.
- Canonical JSON checkpoint codec with SHA-256 verification and strict corruption rejection.
- D05 record fields with explicit provenance classification on every field.

Zero runtime dependencies beyond the Python standard library.
"""
from __future__ import annotations

import ast
import calendar
import copy
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

LEDGER_SCHEMA_VERSION = "ppc.equipment_history.v1"
MAX_EXACT_INT = 1 << 53
PROVENANCE_CLASSES: frozenset[str] = frozenset(
    {"OBSERVED", "DERIVED", "ESTIMATED", "SYNTHETIC", "SCENARIO_ASSUMPTION"}
)
D05_REQUIRED_FIELDS: tuple[str, ...] = (
    "campaign_id",
    "on_stream_hours",
    "event_intervals",
    "limit_revision",
    "missing_data_duration_h",
    "calibration_ref",
    "measurement_uncertainty",
    "finding_ref",
    "disposition",
    "changed_scope",
    "post_work_outcome",
)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_YM_RE = re.compile(r"^([0-9]{4})-([0-9]{2})$")
_UTC_STR_RE = re.compile(
    r"^([0-9]{4})-([0-9]{2})-([0-9]{2})[T ]([0-9]{2}):([0-9]{2}):([0-9]{2})"
    r"(?:\.([0-9]{1,6}))?(Z|[+-]00:?00)$"
)
HistoryKey = tuple[str, str, str]  # (unit_id, campaign_id, equipment_id)

_REPO_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# Strict numeric, identity, and UTC timestamp helpers
# ---------------------------------------------------------------------------


def require_exact_int(value: Any, name: str = "value") -> int:
    """Accept only non-bool ints representable without IEEE-754 precision loss."""
    if isinstance(value, bool) or type(value) is not int:
        raise ValueError(f"{name} must be a non-bool int, got {type(value).__name__}")
    if abs(value) > MAX_EXACT_INT:
        raise ValueError(f"{name} exceeds exact integer bound +/-2**53")
    return value


def require_finite_number(value: Any, name: str = "value") -> float:
    """Accept only finite non-bool int/float values within exact integer range."""
    if isinstance(value, bool) or type(value) not in (int, float):
        raise ValueError(f"{name} must be a finite non-bool number, got {type(value).__name__}")
    if type(value) is int and abs(value) > MAX_EXACT_INT:
        raise ValueError(f"{name} exceeds exact integer bound +/-2**53")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{name} must be finite")
    # IEEE-754: adding +0.0 canonicalizes -0.0 to +0.0 branch-free (keeps CrossHair Z3 fast).
    return out + 0.0


def require_nonneg_number(value: Any, name: str = "value") -> float:
    out = require_finite_number(value, name)
    if out < 0.0:
        raise ValueError(f"{name} must be non-negative")
    return out


def require_positive_number(value: Any, name: str = "value") -> float:
    out = require_finite_number(value, name)
    if out <= 0.0:
        raise ValueError(f"{name} must be positive")
    return out


def require_identity(value: Any, name: str = "identity") -> str:
    """Require a nonempty, unpadded Unicode scalar string."""
    if type(value) is not str or not value or value != value.strip():
        raise ValueError(f"{name} must be a nonempty unpadded string")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError(f"{name} must contain only valid Unicode scalar values") from exc
    return value


def require_provenance_class(value: Any, name: str = "provenance_class") -> str:
    if type(value) is not str or value not in PROVENANCE_CLASSES:
        raise ValueError(
            f"{name} must be one of {sorted(PROVENANCE_CLASSES)}, got {value!r}"
        )
    return value


def parse_strict_utc(value: str | datetime, name: str = "timestamp") -> datetime:
    """Parse a strict UTC instant, rejecting naive, non-UTC, fold=1, and >6 fractional digits."""
    if isinstance(value, datetime):
        if type(value) is not datetime:
            raise ValueError(f"{name} must be an exact datetime instance")
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError(f"{name} must be timezone-aware UTC")
        if value.tzinfo.utcoffset(None) != timedelta(0):
            raise ValueError(f"{name} must use a fixed zero-offset UTC tzinfo")
        if value.fold != 0:
            raise ValueError(f"{name} must not have fold==1")
        return value.astimezone(timezone.utc)
    if type(value) is not str:
        raise ValueError(f"{name} must be a UTC ISO-8601 string or datetime")
    m = _UTC_STR_RE.fullmatch(value)
    if not m:
        raise ValueError(
            f"{name} must be a strict UTC ISO-8601 timestamp with at most 6 fractional digits: {value!r}"
        )
    year, month, day, hour, minute, second = (int(m.group(i)) for i in range(1, 7))
    frac = m.group(7)
    micro = int(frac.ljust(6, "0")) if frac is not None else 0
    try:
        return datetime(year, month, day, hour, minute, second, micro, tzinfo=timezone.utc)
    except ValueError as exc:
        raise ValueError(f"{name} is not a valid UTC calendar instant: {value!r}") from exc


def format_canonical_utc(value: str | datetime, name: str = "timestamp") -> str:
    """Normalize a strict UTC instant to canonical ISO-8601 Z format."""
    dt = parse_strict_utc(value, name)
    base = (
        f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}"
        f"T{dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}"
    )
    if dt.microsecond == 0:
        return f"{base}Z"
    frac = f"{dt.microsecond:06d}".rstrip("0")
    return f"{base}.{frac}Z"


def _validate_json_values(obj: Any, name: str = "value") -> None:
    """Recursively reject non-finite floats, |int| > 2**53, and non-JSON types."""
    if obj is None or type(obj) is bool or type(obj) is str:
        return
    if type(obj) is int:
        require_exact_int(obj, name)
        return
    if type(obj) is float:
        require_finite_number(obj, name)
        if obj == 0.0 and math.copysign(1.0, obj) < 0.0:
            raise ValueError(f"{name} must not be negative zero (-0.0)")
        return
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            if type(k) is not str:
                raise ValueError(f"{name} keys must be strings")
            _validate_json_values(v, f"{name}.{k}")
        return
    if isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            _validate_json_values(v, f"{name}[{i}]")
        return
    raise ValueError(f"{name} contains unsupported JSON type: {type(obj).__name__}")


def _canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(
        obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# Pure numeric transition helpers (directly verified by CrossHair)
# ---------------------------------------------------------------------------


def compute_cleaned_rf(rf_m2_k_w: float, recovery_fraction: float) -> float:
    """Return post-cleaning fouling resistance for 0 < recovery_fraction <= 1."""
    rf0 = require_nonneg_number(rf_m2_k_w, "rf_m2_k_w")
    rec = require_finite_number(recovery_fraction, "recovery_fraction")
    if rec <= 0.0 or rec > 1.0:
        raise ValueError("recovery_fraction must be in (0, 1]")
    if rec == 1.0:
        return 0.0
    rf1 = rf0 * (1.0 - rec)
    if not math.isfinite(rf1) or rf1 < 0.0:
        raise ValueError("Cleaned fouling resistance is invalid")
    return 0.0 if rf1 == 0.0 else rf1


def compute_post_replacement_hours(
    prior_cumulative_hours: float,
    interval_hours: float,
) -> tuple[float, float]:
    """Return (new_campaign_hours, new_cumulative_hours) after catalyst replacement."""
    prior = require_nonneg_number(prior_cumulative_hours, "prior_cumulative_hours")
    dt = require_nonneg_number(interval_hours, "interval_hours")
    total = prior + dt
    if not math.isfinite(total) or total < prior or total < dt:
        raise ValueError("Cumulative operating hours overflow or non-monotonic")
    return (0.0, 0.0 if total == 0.0 else total)


# ---------------------------------------------------------------------------
# Exact calendar-interval helpers (no fixed 30 d / 720 h / 730 h months)
# ---------------------------------------------------------------------------


def calendar_month_hours(year: int, month: int) -> int:
    """Return exact hours in the given Gregorian calendar month ({672, 696, 720, 744})."""
    y = require_exact_int(year, "year")
    m = require_exact_int(month, "month")
    if not (1 <= y <= 9999):
        raise ValueError("year must be in [1, 9999]")
    if not (1 <= m <= 12):
        raise ValueError("month must be in [1, 12]")
    days = calendar.monthrange(y, m)[1]
    return days * 24


def _parse_ym(ym: str) -> tuple[int, int]:
    if type(ym) is not str:
        raise ValueError(f"ym must be a 'YYYY-MM' string, got {type(ym).__name__}")
    m = _YM_RE.fullmatch(ym)
    if not m:
        raise ValueError(f"ym must match 'YYYY-MM', got {ym!r}")
    year, month = int(m.group(1)), int(m.group(2))
    if not (1 <= year <= 9999) or not (1 <= month <= 12):
        raise ValueError(f"ym out of range: {ym!r}")
    return year, month


def exact_interval_hours(start_utc: str | datetime, end_utc: str | datetime) -> float:
    """Return exact elapsed UTC hours for a strict interval with end_utc > start_utc."""
    s = parse_strict_utc(start_utc, "start_utc")
    e = parse_strict_utc(end_utc, "end_utc")
    if e <= s:
        raise ValueError(f"end_utc ({e.isoformat()}) must be after start_utc ({s.isoformat()})")
    return (e - s).total_seconds() / 3600.0


def validate_monthly_step_hours(ym: str, claimed_hours: float) -> int:
    """Reject fixed 720/730 h approximations when they differ from the exact month length."""
    year, month = _parse_ym(ym)
    expected = calendar_month_hours(year, month)
    claimed = require_finite_number(claimed_hours, "claimed_hours")
    if claimed != float(expected):
        raise ValueError(
            f"Monthly step hours for {ym} must equal exact calendar hours {expected}, got {claimed}"
        )
    return expected


def month_boundary_schedule(start_ym: str, count: int) -> tuple[dict[str, Any], ...]:
    """Build contiguous UTC month boundaries and verify summed hours match exact elapsed UTC."""
    year, month = _parse_ym(start_ym)
    n = require_exact_int(count, "count")
    if n < 1:
        raise ValueError(f"count must be >= 1, got {n}")
    entries: list[dict[str, Any]] = []
    cur_y, cur_m = year, month
    for idx in range(n):
        hours = calendar_month_hours(cur_y, cur_m)
        days = hours // 24
        next_y, next_m = (cur_y + 1, 1) if cur_m == 12 else (cur_y, cur_m + 1)
        if next_y > 9999:
            raise ValueError(f"Month schedule exceeds year 9999 after {cur_y:04d}-{cur_m:02d}")
        start_s = f"{cur_y:04d}-{cur_m:02d}-01T00:00:00Z"
        end_s = f"{next_y:04d}-{next_m:02d}-01T00:00:00Z"
        entries.append(
            {
                "index": idx,
                "ym": f"{cur_y:04d}-{cur_m:02d}",
                "start_utc": start_s,
                "end_utc": end_s,
                "days": days,
                "hours": hours,
            }
        )
        cur_y, cur_m = next_y, next_m
    summed = sum(item["hours"] for item in entries)
    elapsed = exact_interval_hours(entries[0]["start_utc"], entries[-1]["end_utc"])
    if float(summed) != elapsed:
        raise ValueError(f"Month schedule sum {summed} != exact elapsed hours {elapsed}")
    return tuple(entries)


# ---------------------------------------------------------------------------
# Single-producer-per-quantity-per-interval registry
# ---------------------------------------------------------------------------


def intervals_overlap(
    s1: int | float,
    e1: int | float,
    s2: int | float,
    e2: int | float,
) -> bool:
    """Return True iff half-open intervals [s1, e1) and [s2, e2) overlap."""
    if (
        type(s1) is int
        and type(e1) is int
        and type(s2) is int
        and type(e2) is int
        and not any(isinstance(v, bool) for v in (s1, e1, s2, e2))
    ):
        a1 = require_exact_int(s1, "s1")
        b1 = require_exact_int(e1, "e1")
        a2 = require_exact_int(s2, "s2")
        b2 = require_exact_int(e2, "e2")
    else:
        a1 = require_finite_number(s1, "s1")
        b1 = require_finite_number(e1, "e1")
        a2 = require_finite_number(s2, "s2")
        b2 = require_finite_number(e2, "e2")
    if b1 <= a1:
        raise ValueError("Interval 1 must satisfy e1 > s1")
    if b2 <= a2:
        raise ValueError("Interval 2 must satisfy e2 > s2")
    return a1 < b2 and a2 < b1


def classify_producer_write(same_producer: bool, same_payload: bool) -> str:
    """Accept an overlapping write as idempotent iff both producer and payload match."""
    if type(same_producer) is not bool or type(same_payload) is not bool:
        raise ValueError("same_producer and same_payload must be strict booleans")
    if same_producer and same_payload:
        return "ACCEPT_IDEMPOTENT"
    return "REJECT_CONFLICT"


@dataclass(frozen=True)
class ProducerWriteRecord:
    unit_id: str
    campaign_id: str
    equipment_id: str
    quantity: str
    producer_id: str
    start_utc: str
    end_utc: str
    payload_digest: str
    provenance_class: str = "SYNTHETIC"

    def __post_init__(self) -> None:
        require_identity(self.unit_id, "unit_id")
        require_identity(self.campaign_id, "campaign_id")
        require_identity(self.equipment_id, "equipment_id")
        require_identity(self.quantity, "quantity")
        require_identity(self.producer_id, "producer_id")
        s_norm = format_canonical_utc(self.start_utc, "start_utc")
        e_norm = format_canonical_utc(self.end_utc, "end_utc")
        if parse_strict_utc(e_norm) <= parse_strict_utc(s_norm):
            raise ValueError("ProducerWriteRecord end_utc must be after start_utc")
        object.__setattr__(self, "start_utc", s_norm)
        object.__setattr__(self, "end_utc", e_norm)
        if type(self.payload_digest) is not str or not _SHA256_RE.fullmatch(self.payload_digest):
            raise ValueError("payload_digest must be a 64-character lowercase SHA-256 hex digest")
        require_provenance_class(self.provenance_class)

    def to_dict(self) -> dict[str, Any]:
        return {
            "unit_id": self.unit_id,
            "campaign_id": self.campaign_id,
            "equipment_id": self.equipment_id,
            "quantity": self.quantity,
            "producer_id": self.producer_id,
            "start_utc": self.start_utc,
            "end_utc": self.end_utc,
            "payload_digest": self.payload_digest,
            "provenance_class": self.provenance_class,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "ProducerWriteRecord":
        if not isinstance(raw, Mapping):
            raise ValueError("ProducerWriteRecord must be a mapping")
        expected_keys = {
            "unit_id",
            "campaign_id",
            "equipment_id",
            "quantity",
            "producer_id",
            "start_utc",
            "end_utc",
            "payload_digest",
            "provenance_class",
        }
        if set(raw.keys()) != expected_keys:
            raise ValueError(f"ProducerWriteRecord keys mismatch: {sorted(raw.keys())}")
        return cls(
            unit_id=raw["unit_id"],
            campaign_id=raw["campaign_id"],
            equipment_id=raw["equipment_id"],
            quantity=raw["quantity"],
            producer_id=raw["producer_id"],
            start_utc=raw["start_utc"],
            end_utc=raw["end_utc"],
            payload_digest=raw["payload_digest"],
            provenance_class=raw["provenance_class"],
        )


def check_producer_write(
    existing: Sequence[ProducerWriteRecord],
    candidate: ProducerWriteRecord,
) -> str:
    """Validate candidate against existing writes scoped by (unit_id, campaign_id, equipment_id, quantity)."""
    c_start = parse_strict_utc(candidate.start_utc)
    c_end = parse_strict_utc(candidate.end_utc)
    matched_idempotent = False
    for rec in existing:
        if (
            rec.unit_id != candidate.unit_id
            or rec.campaign_id != candidate.campaign_id
            or rec.equipment_id != candidate.equipment_id
            or rec.quantity != candidate.quantity
        ):
            continue
        r_start = parse_strict_utc(rec.start_utc)
        r_end = parse_strict_utc(rec.end_utc)
        if not (c_start < r_end and r_start < c_end):
            continue
        exact_same_interval = c_start == r_start and c_end == r_end
        same_producer = rec.producer_id == candidate.producer_id
        same_payload = rec.payload_digest == candidate.payload_digest
        same_provenance = rec.provenance_class == candidate.provenance_class
        if (
            exact_same_interval
            and same_provenance
            and classify_producer_write(same_producer, same_payload) == "ACCEPT_IDEMPOTENT"
        ):
            matched_idempotent = True
            continue
        raise ValueError(
            f"Producer write conflict for "
            f"({candidate.unit_id}, {candidate.campaign_id}, {candidate.equipment_id}, {candidate.quantity}) "
            f"in [{candidate.start_utc}, {candidate.end_utc}): existing producer "
            f"{rec.producer_id!r} in [{rec.start_utc}, {rec.end_utc}), "
            f"candidate producer {candidate.producer_id!r}"
        )
    return "ACCEPT_IDEMPOTENT" if matched_idempotent else "ACCEPT_NEW"


# ---------------------------------------------------------------------------
# D05 record fields with explicit provenance
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProvenanceField:
    value: Any
    provenance_class: str

    def __post_init__(self) -> None:
        require_provenance_class(self.provenance_class)
        _validate_json_values(self.value, "ProvenanceField.value")
        object.__setattr__(self, "value", copy.deepcopy(self.value))

    def to_dict(self) -> dict[str, Any]:
        return {
            "value": copy.deepcopy(self.value),
            "provenance_class": self.provenance_class,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any], name: str = "field") -> "ProvenanceField":
        if not isinstance(raw, Mapping) or set(raw.keys()) != {"value", "provenance_class"}:
            raise ValueError(f"D05 field {name!r} must have exact keys value and provenance_class")
        return cls(value=raw["value"], provenance_class=raw["provenance_class"])


def _validate_event_intervals(value: Any) -> tuple[dict[str, str], ...]:
    if not isinstance(value, (list, tuple)):
        raise ValueError("event_intervals must be a list or tuple")
    cleaned: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise ValueError("Each event_interval must be a mapping")
        if set(item.keys()) != {"start_utc", "end_utc", "event_type"}:
            raise ValueError(f"event_interval keys mismatch: {sorted(item.keys())}")
        s_norm = format_canonical_utc(item["start_utc"], "event_interval.start_utc")
        e_norm = format_canonical_utc(item["end_utc"], "event_interval.end_utc")
        if parse_strict_utc(e_norm) <= parse_strict_utc(s_norm):
            raise ValueError("event_interval end_utc must be after start_utc")
        ev_type = require_identity(item["event_type"], "event_interval.event_type")
        cleaned.append({"start_utc": s_norm, "end_utc": e_norm, "event_type": ev_type})
    return tuple(cleaned)


@dataclass(frozen=True)
class D05Record:
    """D05 source-record bundle with provenance_class on every field."""

    campaign_id: ProvenanceField
    on_stream_hours: ProvenanceField
    event_intervals: ProvenanceField
    limit_revision: ProvenanceField
    missing_data_duration_h: ProvenanceField
    calibration_ref: ProvenanceField
    measurement_uncertainty: ProvenanceField
    finding_ref: ProvenanceField
    disposition: ProvenanceField
    changed_scope: ProvenanceField
    post_work_outcome: ProvenanceField

    def __post_init__(self) -> None:
        for fname in D05_REQUIRED_FIELDS:
            field_val = getattr(self, fname)
            if not isinstance(field_val, ProvenanceField):
                raise ValueError(f"D05 field {fname!r} must be a ProvenanceField")
        require_identity(self.campaign_id.value, "d05.campaign_id")
        object.__setattr__(
            self,
            "on_stream_hours",
            ProvenanceField(
                require_nonneg_number(self.on_stream_hours.value, "d05.on_stream_hours"),
                self.on_stream_hours.provenance_class,
            ),
        )
        normalized_intervals = _validate_event_intervals(self.event_intervals.value)
        object.__setattr__(
            self,
            "event_intervals",
            ProvenanceField(list(normalized_intervals), self.event_intervals.provenance_class),
        )
        require_identity(self.limit_revision.value, "d05.limit_revision")
        object.__setattr__(
            self,
            "missing_data_duration_h",
            ProvenanceField(
                require_nonneg_number(
                    self.missing_data_duration_h.value, "d05.missing_data_duration_h"
                ),
                self.missing_data_duration_h.provenance_class,
            ),
        )
        require_identity(self.calibration_ref.value, "d05.calibration_ref")
        object.__setattr__(
            self,
            "measurement_uncertainty",
            ProvenanceField(
                require_nonneg_number(
                    self.measurement_uncertainty.value, "d05.measurement_uncertainty"
                ),
                self.measurement_uncertainty.provenance_class,
            ),
        )
        require_identity(self.finding_ref.value, "d05.finding_ref")
        require_identity(self.disposition.value, "d05.disposition")
        require_identity(self.changed_scope.value, "d05.changed_scope")
        require_identity(self.post_work_outcome.value, "d05.post_work_outcome")

    def to_dict(self) -> dict[str, Any]:
        return {fname: getattr(self, fname).to_dict() for fname in D05_REQUIRED_FIELDS}

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "D05Record":
        if not isinstance(raw, Mapping):
            raise ValueError("D05Record must be a mapping")
        if set(raw.keys()) != set(D05_REQUIRED_FIELDS):
            missing = sorted(set(D05_REQUIRED_FIELDS) - set(raw.keys()))
            extra = sorted(set(raw.keys()) - set(D05_REQUIRED_FIELDS))
            raise ValueError(f"D05Record keys mismatch: missing={missing}, extra={extra}")
        kwargs = {fname: ProvenanceField.from_dict(raw[fname], fname) for fname in D05_REQUIRED_FIELDS}
        return cls(**kwargs)


# ---------------------------------------------------------------------------
# Versioned equipment / catalyst state and immutable ledger
# ---------------------------------------------------------------------------

_OPTIONAL_NUMERIC_FIELDS = (
    "rf_m2_k_w",
    "wabt_c",
    "sor_wabt_c",
    "eor_wabt_c",
    "ni_ppmw",
    "v_ppmw",
    "activity",
    "ecat_age_hours",
)


@dataclass(frozen=True)
class EquipmentState:
    state_id: str
    equipment_id: str
    unit_id: str
    campaign_id: str
    stream_id: str
    campaign_index: int
    campaign_hours: float
    cumulative_operating_hours: float
    as_of_utc: str
    producer_id: str
    parent_checkpoint_digest: str | None = None
    rf_m2_k_w: float | None = None
    wabt_c: float | None = None
    sor_wabt_c: float | None = None
    eor_wabt_c: float | None = None
    ni_ppmw: float | None = None
    v_ppmw: float | None = None
    activity: float | None = None
    ecat_age_hours: float | None = None
    provenance_class: str = "SYNTHETIC"
    d05_record: D05Record | None = None

    def __post_init__(self) -> None:
        require_identity(self.state_id, "state_id")
        require_identity(self.equipment_id, "equipment_id")
        require_identity(self.unit_id, "unit_id")
        require_identity(self.campaign_id, "campaign_id")
        require_identity(self.stream_id, "stream_id")
        c_idx = require_exact_int(self.campaign_index, "campaign_index")
        if c_idx < 1:
            raise ValueError(f"campaign_index must be >= 1, got {c_idx}")
        c_hrs = require_nonneg_number(self.campaign_hours, "campaign_hours")
        cum_hrs = require_nonneg_number(self.cumulative_operating_hours, "cumulative_operating_hours")
        if cum_hrs < c_hrs:
            raise ValueError(
                f"cumulative_operating_hours ({cum_hrs}) cannot be less than campaign_hours ({c_hrs})"
            )
        object.__setattr__(self, "campaign_hours", c_hrs)
        object.__setattr__(self, "cumulative_operating_hours", cum_hrs)
        object.__setattr__(self, "as_of_utc", format_canonical_utc(self.as_of_utc, "as_of_utc"))
        require_identity(self.producer_id, "producer_id")
        if self.parent_checkpoint_digest is not None:
            if (
                type(self.parent_checkpoint_digest) is not str
                or not _SHA256_RE.fullmatch(self.parent_checkpoint_digest)
            ):
                raise ValueError("parent_checkpoint_digest must be None or a 64-char lowercase SHA-256 hex")
        for fname in _OPTIONAL_NUMERIC_FIELDS:
            val = getattr(self, fname)
            if val is not None:
                if fname in ("rf_m2_k_w", "ni_ppmw", "v_ppmw", "ecat_age_hours"):
                    object.__setattr__(self, fname, require_nonneg_number(val, fname))
                elif fname == "activity":
                    act = require_finite_number(val, fname)
                    if act <= 0.0 or act > 1.0:
                        raise ValueError(f"activity must be in (0, 1], got {act}")
                    object.__setattr__(self, fname, act)
                else:
                    object.__setattr__(self, fname, require_finite_number(val, fname))
        if self.sor_wabt_c is not None and self.eor_wabt_c is not None:
            if self.eor_wabt_c <= self.sor_wabt_c:
                raise ValueError("eor_wabt_c must exceed sor_wabt_c")
            if self.wabt_c is not None and not (self.sor_wabt_c <= self.wabt_c <= self.eor_wabt_c):
                raise ValueError(
                    f"wabt_c ({self.wabt_c}) must lie within [{self.sor_wabt_c}, {self.eor_wabt_c}]"
                )
        require_provenance_class(self.provenance_class)
        if self.d05_record is not None and not isinstance(self.d05_record, D05Record):
            raise ValueError("d05_record must be None or a D05Record")

    @property
    def key(self) -> HistoryKey:
        return (self.unit_id, self.campaign_id, self.equipment_id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "state_id": self.state_id,
            "equipment_id": self.equipment_id,
            "unit_id": self.unit_id,
            "campaign_id": self.campaign_id,
            "stream_id": self.stream_id,
            "campaign_index": self.campaign_index,
            "campaign_hours": self.campaign_hours,
            "cumulative_operating_hours": self.cumulative_operating_hours,
            "as_of_utc": self.as_of_utc,
            "producer_id": self.producer_id,
            "parent_checkpoint_digest": self.parent_checkpoint_digest,
            "rf_m2_k_w": self.rf_m2_k_w,
            "wabt_c": self.wabt_c,
            "sor_wabt_c": self.sor_wabt_c,
            "eor_wabt_c": self.eor_wabt_c,
            "ni_ppmw": self.ni_ppmw,
            "v_ppmw": self.v_ppmw,
            "activity": self.activity,
            "ecat_age_hours": self.ecat_age_hours,
            "provenance_class": self.provenance_class,
            "d05_record": self.d05_record.to_dict() if self.d05_record is not None else None,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "EquipmentState":
        if not isinstance(raw, Mapping):
            raise ValueError("EquipmentState must be a mapping")
        expected_keys = {
            "state_id",
            "equipment_id",
            "unit_id",
            "campaign_id",
            "stream_id",
            "campaign_index",
            "campaign_hours",
            "cumulative_operating_hours",
            "as_of_utc",
            "producer_id",
            "parent_checkpoint_digest",
            "rf_m2_k_w",
            "wabt_c",
            "sor_wabt_c",
            "eor_wabt_c",
            "ni_ppmw",
            "v_ppmw",
            "activity",
            "ecat_age_hours",
            "provenance_class",
            "d05_record",
        }
        if set(raw.keys()) != expected_keys:
            raise ValueError(f"EquipmentState keys mismatch: {sorted(raw.keys())}")
        _validate_json_values(raw, "EquipmentState")
        d05_raw = raw["d05_record"]
        d05 = D05Record.from_dict(d05_raw) if d05_raw is not None else None
        return cls(
            state_id=raw["state_id"],
            equipment_id=raw["equipment_id"],
            unit_id=raw["unit_id"],
            campaign_id=raw["campaign_id"],
            stream_id=raw["stream_id"],
            campaign_index=raw["campaign_index"],
            campaign_hours=raw["campaign_hours"],
            cumulative_operating_hours=raw["cumulative_operating_hours"],
            as_of_utc=raw["as_of_utc"],
            producer_id=raw["producer_id"],
            parent_checkpoint_digest=raw["parent_checkpoint_digest"],
            rf_m2_k_w=raw["rf_m2_k_w"],
            wabt_c=raw["wabt_c"],
            sor_wabt_c=raw["sor_wabt_c"],
            eor_wabt_c=raw["eor_wabt_c"],
            ni_ppmw=raw["ni_ppmw"],
            v_ppmw=raw["v_ppmw"],
            activity=raw["activity"],
            ecat_age_hours=raw["ecat_age_hours"],
            provenance_class=raw["provenance_class"],
            d05_record=d05,
        )


def assert_no_silent_age_reset(
    previous: EquipmentState,
    candidate: EquipmentState,
    *,
    allow_rf_decrease: bool = False,
) -> None:
    """Reject any transition that decreases operating hours or campaign_index without replacement."""
    if candidate.key != previous.key:
        raise ValueError(f"Equipment identity mismatch: {previous.key} != {candidate.key}")
    if candidate.campaign_index < previous.campaign_index:
        raise ValueError("Silent campaign_index regression rejected")
    if candidate.campaign_hours < previous.campaign_hours:
        raise ValueError(
            f"Silent campaign_hours reset rejected for {previous.equipment_id}: "
            f"{previous.campaign_hours} -> {candidate.campaign_hours}"
        )
    if candidate.cumulative_operating_hours < previous.cumulative_operating_hours:
        raise ValueError(
            f"Silent cumulative_operating_hours reset rejected for {previous.equipment_id}: "
            f"{previous.cumulative_operating_hours} -> {candidate.cumulative_operating_hours}"
        )
    if (previous.ecat_age_hours is not None) != (candidate.ecat_age_hours is not None):
        raise ValueError(
            f"Silent ecat_age_hours erasure/addition rejected for {previous.equipment_id}: "
            f"{previous.ecat_age_hours} -> {candidate.ecat_age_hours}"
        )
    if (
        previous.ecat_age_hours is not None
        and candidate.ecat_age_hours is not None
        and candidate.ecat_age_hours < previous.ecat_age_hours
    ):
        raise ValueError(
            f"Silent ecat_age_hours reset rejected for {previous.equipment_id}: "
            f"{previous.ecat_age_hours} -> {candidate.ecat_age_hours}"
        )
    if (previous.rf_m2_k_w is not None) != (candidate.rf_m2_k_w is not None):
        raise ValueError(
            f"Silent rf_m2_k_w erasure/addition rejected for {previous.equipment_id}: "
            f"{previous.rf_m2_k_w} -> {candidate.rf_m2_k_w}"
        )
    if (
        not allow_rf_decrease
        and previous.rf_m2_k_w is not None
        and candidate.rf_m2_k_w is not None
        and candidate.rf_m2_k_w < previous.rf_m2_k_w
    ):
        raise ValueError(
            f"Silent exchanger fouling decrease rejected for {previous.equipment_id} "
            f"(use clean_exchanger): {previous.rf_m2_k_w} -> {candidate.rf_m2_k_w}"
        )
    if (previous.wabt_c is not None) != (candidate.wabt_c is not None):
        raise ValueError(
            f"Silent wabt_c erasure/addition rejected for {previous.equipment_id}: "
            f"{previous.wabt_c} -> {candidate.wabt_c}"
        )
    if (
        previous.wabt_c is not None
        and candidate.wabt_c is not None
        and candidate.wabt_c < previous.wabt_c
    ):
        raise ValueError(
            f"Silent WABT reset rejected for {previous.equipment_id} "
            f"(use replace_catalyst_or_regenerate): {previous.wabt_c} -> {candidate.wabt_c}"
        )
    if candidate.sor_wabt_c != previous.sor_wabt_c or candidate.eor_wabt_c != previous.eor_wabt_c:
        raise ValueError(
            f"Mid-campaign SOR/EOR limit mutation rejected for {previous.equipment_id}: "
            f"({previous.sor_wabt_c}, {previous.eor_wabt_c}) -> ({candidate.sor_wabt_c}, {candidate.eor_wabt_c})"
        )
    for tracked in ("ni_ppmw", "v_ppmw", "activity"):
        if (getattr(previous, tracked) is not None) != (getattr(candidate, tracked) is not None):
            raise ValueError(
                f"Silent {tracked} erasure/addition rejected for {previous.equipment_id}: "
                f"{getattr(previous, tracked)} -> {getattr(candidate, tracked)}"
            )


@dataclass(frozen=True)
class ArchivedRecord:
    archive_id: str
    reason: str
    archived_at_utc: str
    producer_id: str
    snapshot: EquipmentState
    details: dict[str, Any]

    def __post_init__(self) -> None:
        require_identity(self.archive_id, "archive_id")
        if self.reason not in ("CLEANING", "REPLACEMENT_OR_REGENERATION"):
            raise ValueError(f"Invalid archive reason: {self.reason!r}")
        object.__setattr__(
            self, "archived_at_utc", format_canonical_utc(self.archived_at_utc, "archived_at_utc")
        )
        require_identity(self.producer_id, "producer_id")
        if not isinstance(self.snapshot, EquipmentState):
            raise ValueError("snapshot must be an EquipmentState")
        if not isinstance(self.details, Mapping):
            raise ValueError("details must be a mapping")
        details_copy = copy.deepcopy(dict(self.details))
        _validate_json_values(details_copy, "archived.details")
        _canonical_json_bytes(details_copy)
        object.__setattr__(self, "details", details_copy)

    def to_dict(self) -> dict[str, Any]:
        return {
            "archive_id": self.archive_id,
            "reason": self.reason,
            "archived_at_utc": self.archived_at_utc,
            "producer_id": self.producer_id,
            "snapshot": self.snapshot.to_dict(),
            "details": copy.deepcopy(self.details),
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "ArchivedRecord":
        if not isinstance(raw, Mapping):
            raise ValueError("ArchivedRecord must be a mapping")
        expected_keys = {
            "archive_id",
            "reason",
            "archived_at_utc",
            "producer_id",
            "snapshot",
            "details",
        }
        if set(raw.keys()) != expected_keys:
            raise ValueError(f"ArchivedRecord keys mismatch: {sorted(raw.keys())}")
        if not isinstance(raw["details"], Mapping):
            raise ValueError("ArchivedRecord details must be a mapping")
        return cls(
            archive_id=raw["archive_id"],
            reason=raw["reason"],
            archived_at_utc=raw["archived_at_utc"],
            producer_id=raw["producer_id"],
            snapshot=EquipmentState.from_dict(raw["snapshot"]),
            details=copy.deepcopy(dict(raw["details"])),
        )


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"Duplicate JSON key rejected: {k!r}")
        out[k] = v
    return out


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"Non-finite JSON constant rejected: {token!r}")


_MUTABLE_QUANTITY_FIELDS = frozenset(
    {"rf_m2_k_w", "wabt_c", "ni_ppmw", "v_ppmw", "activity"}
)
_CATALYST_STATE_FIELDS: tuple[str, ...] = (
    "wabt_c",
    "activity",
    "ni_ppmw",
    "v_ppmw",
    "ecat_age_hours",
)
_CLEAN_DETAILS_KEYS = frozenset(
    {"recovery_fraction", "rf_before_m2_k_w", "rf_after_m2_k_w", "provenance_class"}
)
_REPLACE_DETAILS_KEYS = frozenset(
    {
        "prior_campaign_index",
        "prior_campaign_hours",
        "preserved_cumulative_operating_hours",
        "provenance_class",
    }
)


def _require_strict_float(value: Any, name: str) -> float:
    if type(value) is not float or not math.isfinite(value):
        raise ValueError(f"{name} must be a strict finite float, got {value!r} ({type(value).__name__})")
    if value == 0.0 and math.copysign(1.0, value) < 0.0:
        raise ValueError(f"{name} must not be negative zero (-0.0)")
    return value


def _strict_value_equal(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if type(a) is not type(b):
        return False
    if type(a) is float and a == 0.0 and b == 0.0:
        return math.copysign(1.0, a) == math.copysign(1.0, b)
    return a == b


def _validate_clean_archive_record(rec: ArchivedRecord, ev: Mapping[str, Any]) -> None:
    if rec.snapshot.rf_m2_k_w is None:
        raise ValueError(f"CLEAN_EXCHANGER snapshot {rec.archive_id!r} must have strict float rf_m2_k_w")
    _require_canonical_nonneg_float(rec.snapshot.rf_m2_k_w, f"{rec.archive_id}.snapshot.rf_m2_k_w")
    if set(rec.details.keys()) != _CLEAN_DETAILS_KEYS:
        raise ValueError(
            f"CLEAN_EXCHANGER archive {rec.archive_id!r} details keys mismatch: {sorted(rec.details.keys())}"
        )
    rec_frac = _require_canonical_nonneg_float(
        rec.details["recovery_fraction"], f"{rec.archive_id}.recovery_fraction"
    )
    if rec_frac <= 0.0 or rec_frac > 1.0:
        raise ValueError(f"CLEAN_EXCHANGER archive {rec.archive_id!r} invalid recovery_fraction: {rec_frac}")
    rf_before = _require_canonical_nonneg_float(
        rec.details["rf_before_m2_k_w"], f"{rec.archive_id}.rf_before_m2_k_w"
    )
    rf_after = _require_canonical_nonneg_float(
        rec.details["rf_after_m2_k_w"], f"{rec.archive_id}.rf_after_m2_k_w"
    )
    if not _strict_value_equal(rf_before, rec.snapshot.rf_m2_k_w):
        raise ValueError(f"CLEAN_EXCHANGER archive {rec.archive_id!r} rf_before_m2_k_w mismatch")
    expected_after = compute_cleaned_rf(rec.snapshot.rf_m2_k_w, rec_frac)
    if not _strict_value_equal(rf_after, expected_after):
        raise ValueError(
            f"CLEAN_EXCHANGER archive {rec.archive_id!r} rf_after_m2_k_w mismatch: {rf_after!r} != {expected_after!r}"
        )
    if rec.details["provenance_class"] != ev.get("provenance_class"):
        raise ValueError(f"CLEAN_EXCHANGER archive {rec.archive_id!r} provenance_class mismatch")


def _validate_replace_archive_record(rec: ArchivedRecord, ev: Mapping[str, Any]) -> None:
    if all(getattr(rec.snapshot, f) is None for f in _CATALYST_STATE_FIELDS):
        raise ValueError(
            f"REPLACE_CATALYST_OR_REGENERATE snapshot {rec.archive_id!r} tracks no catalyst state"
        )
    if set(rec.details.keys()) != _REPLACE_DETAILS_KEYS:
        raise ValueError(
            f"REPLACE_CATALYST_OR_REGENERATE archive {rec.archive_id!r} details keys mismatch: {sorted(rec.details.keys())}"
        )
    prior_idx = rec.details["prior_campaign_index"]
    if isinstance(prior_idx, bool) or type(prior_idx) is not int:
        raise ValueError(f"REPLACE_CATALYST_OR_REGENERATE archive {rec.archive_id!r} prior_campaign_index must be int")
    if prior_idx != rec.snapshot.campaign_index or prior_idx != ev.get("prior_campaign_index"):
        raise ValueError(f"REPLACE_CATALYST_OR_REGENERATE archive {rec.archive_id!r} prior_campaign_index mismatch")
    prior_h = _require_canonical_nonneg_float(
        rec.details["prior_campaign_hours"], f"{rec.archive_id}.prior_campaign_hours"
    )
    if not _strict_value_equal(prior_h, rec.snapshot.campaign_hours):
        raise ValueError(f"REPLACE_CATALYST_OR_REGENERATE archive {rec.archive_id!r} prior_campaign_hours mismatch")
    pres_cum = _require_canonical_nonneg_float(
        rec.details["preserved_cumulative_operating_hours"],
        f"{rec.archive_id}.preserved_cumulative_operating_hours",
    )
    if not _strict_value_equal(pres_cum, rec.snapshot.cumulative_operating_hours):
        raise ValueError(
            f"REPLACE_CATALYST_OR_REGENERATE archive {rec.archive_id!r} preserved_cumulative_operating_hours mismatch"
        )
    if rec.details["provenance_class"] != ev.get("provenance_class"):
        raise ValueError(f"REPLACE_CATALYST_OR_REGENERATE archive {rec.archive_id!r} provenance_class mismatch")


def _verify_state_against_tracker(
    k: HistoryKey,
    st: EquipmentState,
    tracker: Mapping[str, Any],
    *,
    label: str,
) -> None:
    """Verify an EquipmentState (archive snapshot or final state) against its per-key tracker."""
    prev_ev = tracker["prev_ev"]
    expected_as_of = prev_ev["end_utc"] if prev_ev["action"] == "ADVANCE_INTERVAL" else prev_ev["as_of_utc"]
    if (
        st.state_id != prev_ev["state_id"]
        or st.as_of_utc != expected_as_of
        or st.producer_id != prev_ev["producer_id"]
        or st.provenance_class != prev_ev["provenance_class"]
        or (prev_ev["action"] != "REGISTER" and st.parent_checkpoint_digest != prev_ev["parent_checkpoint_digest"])
    ):
        raise ValueError(f"{label} {k} disagrees with lineage event {prev_ev['state_id']!r}")
    if st.campaign_index != tracker["campaign_index"]:
        raise ValueError(
            f"{label} {k} campaign_index {st.campaign_index} disagrees with tracked {tracker['campaign_index']}"
        )
    if _d05_digest(st.d05_record) != tracker["d05_digest"]:
        raise ValueError(f"{label} {k} d05_record digest disagrees with lineage history")
    last_arch = tracker["last_archive_snapshot"]
    if last_arch is not None:
        for unchanged in ("stream_id", "sor_wabt_c", "eor_wabt_c"):
            if not _strict_value_equal(getattr(st, unchanged), getattr(last_arch, unchanged)):
                raise ValueError(f"{label} {k}.{unchanged} mutated since prior archive")
        for tracked_opt in ("rf_m2_k_w", "wabt_c", "activity", "ni_ppmw", "v_ppmw", "ecat_age_hours"):
            if (getattr(st, tracked_opt) is None) != (getattr(last_arch, tracked_opt) is None):
                raise ValueError(f"{label} {k}.{tracked_opt} tracking flipped since prior archive")
    for q, w in tracker["writes"].items():
        st_val = getattr(st, q)
        exp_dig = _sha256_hex(
            _canonical_json_bytes(
                {
                    "unit_id": st.unit_id,
                    "campaign_id": st.campaign_id,
                    "equipment_id": st.equipment_id,
                    "quantity": q,
                    "value": st_val,
                }
            )
        )
        if w.payload_digest != exp_dig:
            raise ValueError(
                f"{label} {k}.{q}={st_val!r} disagrees with producer_writes payload_digest "
                f"from [{w.start_utc}, {w.end_utc})"
            )
    for field_name, expected_val in tracker["exact_fields"].items():
        actual_val = getattr(st, field_name)
        if not _strict_value_equal(actual_val, expected_val):
            raise ValueError(
                f"{label} {k}.{field_name}={actual_val!r} disagrees with carried-forward "
                f"archive value {expected_val!r}"
            )
    rf_floor = tracker["rf_min_floor"]
    if rf_floor is not None and (st.rf_m2_k_w is None or st.rf_m2_k_w < rf_floor):
        raise ValueError(
            f"{label} {k}.rf_m2_k_w={st.rf_m2_k_w!r} fell below post-archive floor {rf_floor!r}"
        )
    wabt_floor = tracker["wabt_floor"]
    if wabt_floor is not None and st.wabt_c is not None and st.wabt_c < wabt_floor:
        raise ValueError(
            f"{label} {k}.wabt_c={st.wabt_c!r} decreased below prior campaign floor {wabt_floor!r}"
        )
    if tracker["has_anchor"]:
        exp_cum = tracker["anchor_cum"]
        if not _strict_value_equal(st.cumulative_operating_hours, exp_cum):
            raise ValueError(
                f"{label} {k}.cumulative_operating_hours={st.cumulative_operating_hours!r} "
                f"disagrees with exact expected {exp_cum!r}"
            )
        exp_camp = tracker["anchor_camp"]
        if not _strict_value_equal(st.campaign_hours, exp_camp):
            raise ValueError(
                f"{label} {k}.campaign_hours={st.campaign_hours!r} disagrees with exact expected {exp_camp!r}"
            )
        anchor_ecat = tracker["anchor_ecat"]
        if anchor_ecat is not None and not _strict_value_equal(st.ecat_age_hours, anchor_ecat):
            raise ValueError(
                f"{label} {k}.ecat_age_hours={st.ecat_age_hours!r} disagrees with exact expected {anchor_ecat!r}"
            )
    else:
        accum = tracker["accum_on_h"]
        if st.cumulative_operating_hours < accum:
            raise ValueError(
                f"{label} {k}.cumulative_operating_hours={st.cumulative_operating_hours!r} "
                f"is less than accumulated on_stream_hours={accum!r}"
            )
        if st.campaign_hours < accum:
            raise ValueError(
                f"{label} {k}.campaign_hours={st.campaign_hours!r} "
                f"is less than accumulated on_stream_hours={accum!r}"
            )
        if st.ecat_age_hours is not None and st.ecat_age_hours < accum:
            raise ValueError(
                f"{label} {k}.ecat_age_hours={st.ecat_age_hours!r} "
                f"is less than accumulated on_stream_hours={accum!r}"
            )


def _d05_digest(d05_record: D05Record | None) -> str | None:
    if d05_record is None:
        return None
    if not isinstance(d05_record, D05Record):
        raise ValueError("d05_record must be None or a D05Record")
    return _sha256_hex(_canonical_json_bytes(d05_record.to_dict()))


def _state_id_for(key: HistoryKey, action: str, seq: int, as_of_utc: str) -> str:
    payload = _canonical_json_bytes({"key": list(key), "action": action, "seq": seq, "as_of_utc": as_of_utc})
    return f"st-{_sha256_hex(payload)[:16]}"


@dataclass(frozen=True)
class EquipmentHistoryLedger:
    """Immutable, restartable equipment and catalyst history ledger (V14 / proposed PO-21)."""

    states: tuple[tuple[HistoryKey, EquipmentState], ...] = ()
    producer_writes: tuple[ProducerWriteRecord, ...] = ()
    archived_snapshots: tuple[ArchivedRecord, ...] = ()
    archived_campaigns: tuple[ArchivedRecord, ...] = ()
    lineage_events: tuple[dict[str, Any], ...] = ()
    schema_version: str = LEDGER_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema_version != LEDGER_SCHEMA_VERSION:
            raise ValueError(f"Unsupported schema_version: {self.schema_version!r}")
        # Materialize and freeze every collection field so iterators cannot exhaust and lists cannot alias.
        states_list: list[tuple[HistoryKey, EquipmentState]] = []
        seen: set[HistoryKey] = set()
        for entry in self.states:
            if not isinstance(entry, (tuple, list)) or len(entry) != 2:
                raise ValueError(f"Ledger state entry must be a (key, state) pair, got {entry!r}")
            key, state = entry
            if not isinstance(state, EquipmentState) or key != state.key:
                raise ValueError(f"Ledger state key mismatch: {key} vs {getattr(state, 'key', None)}")
            if key in seen:
                raise ValueError(f"Duplicate ledger key: {key}")
            seen.add(key)
            states_list.append((key, state))
        checked_writes: list[ProducerWriteRecord] = []
        for wr in self.producer_writes:
            if not isinstance(wr, ProducerWriteRecord):
                raise ValueError(f"Ledger producer_writes must contain ProducerWriteRecord, got {type(wr).__name__}")
            if check_producer_write(checked_writes, wr) != "ACCEPT_NEW":
                raise ValueError(f"Duplicate or conflicting producer write in ledger: {wr.quantity}")
            checked_writes.append(wr)
        arch_snaps_t = tuple(self.archived_snapshots)
        arch_camps_t = tuple(self.archived_campaigns)
        seen_archive_ids: set[str] = set()
        for a in arch_snaps_t:
            if not isinstance(a, ArchivedRecord) or a.reason != "CLEANING":
                raise ValueError(f"archived_snapshots must contain ArchivedRecord(reason='CLEANING'), got {a!r}")
            if a.archive_id in seen_archive_ids:
                raise ValueError(f"Duplicate archive_id: {a.archive_id!r}")
            seen_archive_ids.add(a.archive_id)
        for a in arch_camps_t:
            if not isinstance(a, ArchivedRecord) or a.reason != "REPLACEMENT_OR_REGENERATION":
                raise ValueError(
                    f"archived_campaigns must contain ArchivedRecord(reason='REPLACEMENT_OR_REGENERATION'), got {a!r}"
                )
            if a.archive_id in seen_archive_ids:
                raise ValueError(f"Duplicate archive_id: {a.archive_id!r}")
            seen_archive_ids.add(a.archive_id)
        copied_events: list[dict[str, Any]] = []
        for idx, ev in enumerate(self.lineage_events):
            if not isinstance(ev, Mapping):
                raise ValueError(f"Lineage event {idx} must be a mapping")
            copied_events.append(copy.deepcopy(dict(ev)))
        _validate_lineage_events(copied_events)
        # Cross-table integrity: single cohesive per-key forward state-machine pass.
        snap_by_id = {a.archive_id: a for a in arch_snaps_t}
        camp_by_id = {a.archive_id: a for a in arch_camps_t}
        used_snap_ids: set[str] = set()
        used_camp_ids: set[str] = set()
        adv_events_by_slot: dict[tuple[HistoryKey, str, str], dict[str, Any]] = {}
        state_by_key = {k: s for k, s in states_list}
        for ev in copied_events:
            ev_key = tuple(ev["key"])
            if ev_key not in state_by_key:
                raise ValueError(f"Orphan lineage event for unknown state key: {ev_key}")
            if ev["action"] == "ADVANCE_INTERVAL":
                slot = (ev_key, str(ev["start_utc"]), str(ev["end_utc"]))
                if slot in adv_events_by_slot:
                    raise ValueError(f"Duplicate ADVANCE_INTERVAL lineage slot: {slot}")
                adv_events_by_slot[slot] = ev

        writes_by_slot: dict[tuple[HistoryKey, str, str], list[ProducerWriteRecord]] = {}
        for w in checked_writes:
            w_slot = ((w.unit_id, w.campaign_id, w.equipment_id), w.start_utc, w.end_utc)
            if w_slot not in adv_events_by_slot:
                raise ValueError(f"Orphan ProducerWriteRecord with no ADVANCE_INTERVAL event: {w_slot}")
            ev = adv_events_by_slot[w_slot]
            if w.producer_id != ev["producer_id"] or w.provenance_class != ev["provenance_class"]:
                raise ValueError(f"producer_writes/lineage mismatch for {w_slot}")
            writes_by_slot.setdefault(w_slot, []).append(w)

        for slot, ev in adv_events_by_slot.items():
            ev_writes = writes_by_slot.get(slot, [])
            quantities = {w.quantity for w in ev_writes}
            st = state_by_key[slot[0]]
            required_qs = {"campaign_hours", "cumulative_operating_hours"}
            if st.ecat_age_hours is not None:
                required_qs.add("ecat_age_hours")
            allowed_qs = required_qs | {f for f in _MUTABLE_QUANTITY_FIELDS if getattr(st, f) is not None}
            if not required_qs.issubset(quantities) or not quantities.issubset(allowed_qs):
                raise ValueError(
                    f"ADVANCE_INTERVAL {slot} invalid producer_writes quantities: "
                    f"required={sorted(required_qs)}, allowed={sorted(allowed_qs)}, got={sorted(quantities)}"
                )

        trackers: dict[HistoryKey, dict[str, Any]] = {}
        for ev in copied_events:
            act = ev["action"]
            ev_key = tuple(ev["key"])
            if act == "REGISTER":
                if ev_key in trackers:
                    raise ValueError(f"Duplicate REGISTER lineage event for {ev_key}")
                trackers[ev_key] = {
                    "prev_ev": ev,
                    "campaign_index": ev["campaign_index"],
                    "d05_digest": ev["d05_digest"],
                    "writes": {},
                    "exact_fields": {},
                    "rf_min_floor": None,
                    "wabt_floor": None,
                    "last_archive_snapshot": None,
                    "has_anchor": False,
                    "anchor_cum": 0.0,
                    "anchor_camp": 0.0,
                    "anchor_ecat": None,
                    "accum_on_h": 0.0,
                }
                continue
            if ev_key not in trackers:
                raise ValueError(f"Lineage event {act} precedes REGISTER for {ev_key}")
            tr = trackers[ev_key]
            prev_ev = tr["prev_ev"]
            prev_end = prev_ev["end_utc"] if prev_ev["action"] == "ADVANCE_INTERVAL" else prev_ev["as_of_utc"]
            cur_time = ev["start_utc"] if act == "ADVANCE_INTERVAL" else ev["as_of_utc"]
            if act == "ADVANCE_INTERVAL" and cur_time != prev_end:
                raise ValueError(f"Non-contiguous ADVANCE_INTERVAL for {ev_key}: {cur_time!r} != {prev_end!r}")
            if act != "ADVANCE_INTERVAL" and parse_strict_utc(cur_time) < parse_strict_utc(prev_end):
                raise ValueError(f"Non-monotonic event {act} for {ev_key}: {cur_time!r} < {prev_end!r}")

            if act == "ADVANCE_INTERVAL":
                slot = (ev_key, str(ev["start_utc"]), str(ev["end_utc"]))
                on_h = ev["on_stream_hours"]
                if tr["has_anchor"]:
                    tr["anchor_cum"] += on_h
                    tr["anchor_camp"] += on_h
                    if tr["anchor_ecat"] is not None:
                        tr["anchor_ecat"] += on_h
                    expected_anchored = {
                        "cumulative_operating_hours": tr["anchor_cum"],
                        "campaign_hours": tr["anchor_camp"],
                    }
                    if tr["anchor_ecat"] is not None:
                        expected_anchored["ecat_age_hours"] = tr["anchor_ecat"]
                else:
                    tr["accum_on_h"] += on_h
                    expected_anchored = {}
                for w in writes_by_slot.get(slot, []):
                    if w.quantity in expected_anchored:
                        exp_val = expected_anchored[w.quantity]
                        exp_dig = _sha256_hex(
                            _canonical_json_bytes(
                                {
                                    "unit_id": ev_key[0],
                                    "campaign_id": ev_key[1],
                                    "equipment_id": ev_key[2],
                                    "quantity": w.quantity,
                                    "value": exp_val,
                                }
                            )
                        )
                        if w.payload_digest != exp_dig:
                            raise ValueError(
                                f"Anchored ADVANCE_INTERVAL {slot} write digest for {w.quantity} "
                                f"disagrees with expected {exp_val!r}"
                            )
                    if (
                        on_h == 0.0
                        and w.quantity in ("campaign_hours", "cumulative_operating_hours", "ecat_age_hours")
                        and w.quantity in tr["writes"]
                        and w.payload_digest != tr["writes"][w.quantity].payload_digest
                    ):
                        raise ValueError(
                            f"Offline ADVANCE_INTERVAL {slot} changed operating-hour write digest for {w.quantity}"
                        )
                    tr["writes"][w.quantity] = w
                    tr["exact_fields"].pop(w.quantity, None)
                if ev["d05_digest"] is not None:
                    tr["d05_digest"] = ev["d05_digest"]
                tr["prev_ev"] = ev
            elif act == "CLEAN_EXCHANGER":
                aid = ev["archive_id"]
                if aid not in snap_by_id or aid in used_snap_ids:
                    raise ValueError(f"CLEAN_EXCHANGER archive_id missing or reused: {aid!r}")
                rec = snap_by_id[aid]
                if (
                    rec.snapshot.key != ev_key
                    or rec.archived_at_utc != ev["as_of_utc"]
                    or rec.producer_id != ev["producer_id"]
                ):
                    raise ValueError(f"CLEAN_EXCHANGER archive metadata mismatch for {aid!r}")
                _validate_clean_archive_record(rec, ev)
                # Verify pre-clean snapshot BEFORE updating the tracker.
                _verify_state_against_tracker(ev_key, rec.snapshot, tr, label="CLEAN_EXCHANGER snapshot")
                used_snap_ids.add(aid)
                tr["writes"].pop("rf_m2_k_w", None)
                tr["exact_fields"]["rf_m2_k_w"] = rec.details["rf_after_m2_k_w"]
                for preserved in ("wabt_c", "activity", "ni_ppmw", "v_ppmw", "stream_id", "sor_wabt_c", "eor_wabt_c"):
                    tr["exact_fields"][preserved] = getattr(rec.snapshot, preserved)
                tr["rf_min_floor"] = rec.details["rf_after_m2_k_w"]
                if ev["d05_digest"] is not None:
                    tr["d05_digest"] = ev["d05_digest"]
                tr["has_anchor"] = True
                tr["anchor_cum"] = rec.snapshot.cumulative_operating_hours
                tr["anchor_camp"] = rec.snapshot.campaign_hours
                tr["anchor_ecat"] = rec.snapshot.ecat_age_hours
                tr["accum_on_h"] = 0.0
                tr["wabt_floor"] = rec.snapshot.wabt_c
                tr["last_archive_snapshot"] = rec.snapshot
                tr["prev_ev"] = ev
            elif act == "REPLACE_CATALYST_OR_REGENERATE":
                aid = ev["archive_id"]
                if aid not in camp_by_id or aid in used_camp_ids:
                    raise ValueError(
                        f"REPLACE_CATALYST_OR_REGENERATE archive_id missing or reused: {aid!r}"
                    )
                rec = camp_by_id[aid]
                if (
                    rec.snapshot.key != ev_key
                    or rec.archived_at_utc != ev["as_of_utc"]
                    or rec.producer_id != ev["producer_id"]
                    or rec.snapshot.campaign_index != ev["prior_campaign_index"]
                ):
                    raise ValueError(
                        f"REPLACE_CATALYST_OR_REGENERATE archive metadata mismatch for {aid!r}"
                    )
                _validate_replace_archive_record(rec, ev)
                # Verify pre-replacement snapshot BEFORE resetting catalyst/campaign state.
                _verify_state_against_tracker(
                    ev_key, rec.snapshot, tr, label="REPLACE_CATALYST_OR_REGENERATE snapshot"
                )
                used_camp_ids.add(aid)
                for reset_q in ("campaign_hours", "wabt_c", "activity", "ni_ppmw", "v_ppmw", "ecat_age_hours"):
                    tr["writes"].pop(reset_q, None)
                    tr["exact_fields"].pop(reset_q, None)
                for preserved in ("rf_m2_k_w", "stream_id", "sor_wabt_c", "eor_wabt_c"):
                    tr["exact_fields"][preserved] = getattr(rec.snapshot, preserved)
                if rec.snapshot.rf_m2_k_w is not None:
                    tr["rf_min_floor"] = rec.snapshot.rf_m2_k_w
                tr["campaign_index"] = ev["new_campaign_index"]
                if ev["d05_digest"] is not None:
                    tr["d05_digest"] = ev["d05_digest"]
                tr["has_anchor"] = True
                tr["anchor_cum"] = rec.snapshot.cumulative_operating_hours
                tr["anchor_camp"] = 0.0
                tr["anchor_ecat"] = 0.0 if rec.snapshot.ecat_age_hours is not None else None
                tr["accum_on_h"] = 0.0
                tr["wabt_floor"] = None
                tr["last_archive_snapshot"] = rec.snapshot
                tr["prev_ev"] = ev

        if set(state_by_key) != set(trackers):
            raise ValueError(
                f"Ledger states missing REGISTER lineage events: {sorted(set(state_by_key) - set(trackers))}"
            )
        if used_snap_ids != set(snap_by_id):
            raise ValueError(f"Orphan archived_snapshots entries: {sorted(set(snap_by_id) - used_snap_ids)}")
        if used_camp_ids != set(camp_by_id):
            raise ValueError(f"Orphan archived_campaigns entries: {sorted(set(camp_by_id) - used_camp_ids)}")

        for k, st in state_by_key.items():
            tr = trackers[k]
            _verify_state_against_tracker(k, st, tr, label="Ledger state")
            last_ev = tr["prev_ev"]
            l_act = last_ev["action"]
            if l_act == "CLEAN_EXCHANGER":
                c_rec = snap_by_id[last_ev["archive_id"]]
                for untouched in (
                    "stream_id",
                    "wabt_c",
                    "sor_wabt_c",
                    "eor_wabt_c",
                    "ni_ppmw",
                    "v_ppmw",
                    "activity",
                    "ecat_age_hours",
                ):
                    if not _strict_value_equal(getattr(st, untouched), getattr(c_rec.snapshot, untouched)):
                        raise ValueError(
                            f"Ledger state {k}.{untouched} mutated across CLEAN_EXCHANGER {c_rec.archive_id!r}"
                        )
            elif l_act == "REPLACE_CATALYST_OR_REGENERATE":
                r_rec = camp_by_id[last_ev["archive_id"]]
                for untouched in ("stream_id", "rf_m2_k_w", "sor_wabt_c", "eor_wabt_c"):
                    if not _strict_value_equal(getattr(st, untouched), getattr(r_rec.snapshot, untouched)):
                        raise ValueError(
                            f"Ledger state {k}.{untouched} mutated across replacement {r_rec.archive_id!r}"
                        )
        object.__setattr__(self, "states", tuple(states_list))
        object.__setattr__(self, "producer_writes", tuple(checked_writes))
        object.__setattr__(self, "archived_snapshots", arch_snaps_t)
        object.__setattr__(self, "archived_campaigns", arch_camps_t)
        object.__setattr__(self, "lineage_events", tuple(copied_events))

    def _state_map(self) -> dict[HistoryKey, EquipmentState]:
        return dict(self.states)

    def get_state(self, key: HistoryKey) -> EquipmentState:
        m = self._state_map()
        if key not in m:
            raise KeyError(f"Unknown history key: {key}")
        return m[key]

    def _payload_dict(self) -> dict[str, Any]:
        sorted_states = sorted(self.states, key=lambda pair: pair[0])
        return {
            "schema_version": self.schema_version,
            "states": [state.to_dict() for _, state in sorted_states],
            "producer_writes": [w.to_dict() for w in self.producer_writes],
            "archived_snapshots": [a.to_dict() for a in self.archived_snapshots],
            "archived_campaigns": [a.to_dict() for a in self.archived_campaigns],
            "lineage_events": [copy.deepcopy(dict(ev)) for ev in self.lineage_events],
        }

    def checkpoint_digest(self) -> str:
        return _sha256_hex(_canonical_json_bytes(self._payload_dict()))

    def to_checkpoint_bytes(self) -> bytes:
        payload = self._payload_dict()
        envelope = {
            "schema_version": self.schema_version,
            "payload": payload,
            "digest_sha256": _sha256_hex(_canonical_json_bytes(payload)),
        }
        return _canonical_json_bytes(envelope)

    @classmethod
    def from_checkpoint_bytes(cls, raw: bytes | str) -> "EquipmentHistoryLedger":
        if isinstance(raw, bytes):
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValueError("Checkpoint bytes are not valid UTF-8") from exc
        elif isinstance(raw, str):
            text = raw
        else:
            raise ValueError(f"Checkpoint must be bytes or str, got {type(raw).__name__}")
        try:
            envelope = json.loads(
                text,
                object_pairs_hook=_reject_duplicate_json_keys,
                parse_constant=_reject_json_constant,
            )
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid checkpoint JSON: {exc}") from exc
        if not isinstance(envelope, Mapping) or set(envelope.keys()) != {
            "schema_version",
            "payload",
            "digest_sha256",
        }:
            raise ValueError("Checkpoint envelope keys must be schema_version, payload, digest_sha256")
        if envelope["schema_version"] != LEDGER_SCHEMA_VERSION:
            raise ValueError(f"Unsupported checkpoint schema_version: {envelope['schema_version']!r}")
        claimed = envelope["digest_sha256"]
        if type(claimed) is not str or not _SHA256_RE.fullmatch(claimed):
            raise ValueError("Checkpoint digest_sha256 must be a 64-char lowercase SHA-256 hex")
        payload = envelope["payload"]
        if not isinstance(payload, Mapping):
            raise ValueError("Checkpoint payload must be a mapping")
        expected_payload_keys = {
            "schema_version",
            "states",
            "producer_writes",
            "archived_snapshots",
            "archived_campaigns",
            "lineage_events",
        }
        if set(payload.keys()) != expected_payload_keys:
            raise ValueError(f"Checkpoint payload keys mismatch: {sorted(payload.keys())}")
        if payload["schema_version"] != LEDGER_SCHEMA_VERSION:
            raise ValueError("Checkpoint payload schema_version mismatch")
        computed = _sha256_hex(_canonical_json_bytes(payload))
        if computed != claimed:
            raise ValueError(f"Checkpoint digest mismatch: claimed={claimed}, computed={computed}")

        if not isinstance(payload["states"], list):
            raise ValueError("Checkpoint states must be a list")
        states_list: list[tuple[HistoryKey, EquipmentState]] = []
        for s_raw in payload["states"]:
            st = EquipmentState.from_dict(s_raw)
            states_list.append((st.key, st))
        states_list.sort(key=lambda pair: pair[0])

        if not isinstance(payload["producer_writes"], list):
            raise ValueError("Checkpoint producer_writes must be a list")
        writes: list[ProducerWriteRecord] = []
        for w_raw in payload["producer_writes"]:
            wr = ProducerWriteRecord.from_dict(w_raw)
            status = check_producer_write(writes, wr)
            if status != "ACCEPT_NEW":
                raise ValueError(f"Duplicate producer write record rejected on load: {wr.quantity}")
            writes.append(wr)

        if not isinstance(payload["archived_snapshots"], list):
            raise ValueError("Checkpoint archived_snapshots must be a list")
        arch_snaps = tuple(ArchivedRecord.from_dict(a) for a in payload["archived_snapshots"])

        if not isinstance(payload["archived_campaigns"], list):
            raise ValueError("Checkpoint archived_campaigns must be a list")
        arch_camps = tuple(ArchivedRecord.from_dict(a) for a in payload["archived_campaigns"])

        if not isinstance(payload["lineage_events"], list):
            raise ValueError("Checkpoint lineage_events must be a list")
        lineage = tuple(payload["lineage_events"])

        reloaded = cls(
            states=tuple(states_list),
            producer_writes=tuple(writes),
            archived_snapshots=arch_snaps,
            archived_campaigns=arch_camps,
            lineage_events=lineage,
            schema_version=LEDGER_SCHEMA_VERSION,
        )
        canonical_in = _canonical_json_bytes(payload)
        canonical_out = _canonical_json_bytes(reloaded._payload_dict())
        if canonical_out != canonical_in:
            raise ValueError("Checkpoint payload is not in canonical form")
        if reloaded.checkpoint_digest() != claimed:
            raise ValueError("Reloaded checkpoint digest mismatch")
        return reloaded

    def register_equipment(self, state: EquipmentState) -> "EquipmentHistoryLedger":
        if not isinstance(state, EquipmentState):
            raise ValueError("state must be an EquipmentState")
        m = self._state_map()
        if state.key in m:
            raise ValueError(f"Equipment key already registered: {state.key}")
        new_states = tuple(sorted([*self.states, (state.key, state)], key=lambda pair: pair[0]))
        event = {
            "seq": len(self.lineage_events),
            "action": "REGISTER",
            "key": list(state.key),
            "state_id": state.state_id,
            "as_of_utc": state.as_of_utc,
            "campaign_index": state.campaign_index,
            "d05_digest": _d05_digest(state.d05_record),
            "producer_id": state.producer_id,
            "parent_checkpoint_digest": self.checkpoint_digest() if self.lineage_events else None,
            "provenance_class": state.provenance_class,
        }
        return EquipmentHistoryLedger(
            states=new_states,
            producer_writes=self.producer_writes,
            archived_snapshots=self.archived_snapshots,
            archived_campaigns=self.archived_campaigns,
            lineage_events=(*self.lineage_events, event),
            schema_version=self.schema_version,
        )

    def advance_interval(
        self,
        key: HistoryKey,
        *,
        start_utc: str | datetime,
        end_utc: str | datetime,
        producer_id: str,
        quantity_updates: Mapping[str, float] | None = None,
        on_stream_hours: float | None = None,
        provenance_class: str = "SYNTHETIC",
        d05_record: D05Record | None = None,
        allow_offline: bool = False,
    ) -> "EquipmentHistoryLedger":
        """Advance operating time and domain quantities over [start_utc, end_utc)."""
        current = self.get_state(key)
        require_identity(producer_id, "producer_id")
        require_provenance_class(provenance_class)
        if type(allow_offline) is not bool:
            raise ValueError("allow_offline must be a strict bool")
        if quantity_updates is not None and not isinstance(quantity_updates, Mapping):
            raise ValueError("quantity_updates must be a mapping or None")
        s_norm = format_canonical_utc(start_utc, "start_utc")
        e_norm = format_canonical_utc(end_utc, "end_utc")
        elapsed_h = exact_interval_hours(s_norm, e_norm)
        if on_stream_hours is None:
            on_h = elapsed_h
        else:
            on_h = require_nonneg_number(on_stream_hours, "on_stream_hours")
            if on_h > elapsed_h:
                raise ValueError(
                    f"on_stream_hours ({on_h}) exceeds elapsed UTC hours ({elapsed_h})"
                )
        if on_h == 0.0 and not allow_offline:
            raise ValueError("Zero on_stream_hours requires allow_offline=True")

        updates_in = dict(quantity_updates) if quantity_updates is not None else {}
        for q_name in updates_in:
            if q_name not in _MUTABLE_QUANTITY_FIELDS:
                raise ValueError(f"Unsupported or protected quantity update field: {q_name!r}")
        cand_d05_digest = _d05_digest(d05_record)

        # Exact idempotent retry check scoped to (unit_id, campaign_id, equipment_id).
        matching_interval_writes = [
            w for w in self.producer_writes
            if w.unit_id == current.unit_id
            and w.campaign_id == current.campaign_id
            and w.equipment_id == current.equipment_id
            and w.start_utc == s_norm
            and w.end_utc == e_norm
        ]
        if matching_interval_writes:
            writes_by_q = {w.quantity: w for w in matching_interval_writes}
            matching_events = [
                ev for ev in self.lineage_events
                if ev.get("action") == "ADVANCE_INTERVAL"
                and ev.get("key") == list(key)
                and ev.get("start_utc") == s_norm
                and ev.get("end_utc") == e_norm
            ]
            if len(matching_events) != 1:
                raise ValueError("Conflicting retry on committed interval (lineage mismatch)")
            prior_ev = matching_events[0]
            same_on_h = on_h == prior_ev.get("on_stream_hours")
            same_prov = provenance_class == prior_ev.get("provenance_class") and all(
                w.provenance_class == provenance_class for w in matching_interval_writes
            )
            same_d05 = cand_d05_digest == prior_ev.get("d05_digest")
            same_allow_offline = allow_offline is prior_ev.get("allow_offline")
            same_producer_all = prior_ev.get("producer_id") == producer_id and all(
                w.producer_id == producer_id for w in matching_interval_writes
            )
            expected_explicit = set(updates_in.keys())
            explicit_ok = all(
                q_name in writes_by_q
                and writes_by_q[q_name].payload_digest
                == _sha256_hex(
                    _canonical_json_bytes(
                        {
                            "unit_id": current.unit_id,
                            "campaign_id": current.campaign_id,
                            "equipment_id": current.equipment_id,
                            "quantity": q_name,
                            "value": require_finite_number(updates_in[q_name], q_name),
                        }
                    )
                )
                for q_name in expected_explicit
            )
            extra_auto_keys = {"campaign_hours", "cumulative_operating_hours"}
            if current.ecat_age_hours is not None:
                extra_auto_keys.add("ecat_age_hours")
            same_key_set = set(writes_by_q.keys()) == (expected_explicit | extra_auto_keys)
            if (
                same_on_h
                and same_prov
                and same_d05
                and same_allow_offline
                and same_producer_all
                and explicit_ok
                and same_key_set
            ):
                return self
            raise ValueError(
                f"Conflicting retry for ({current.unit_id}, {current.campaign_id}, {current.equipment_id}) "
                f"on [{s_norm}, {e_norm})"
            )

        # Build candidate producer-write records; operating hours always advance by on_h.
        new_writes_payload: dict[str, float] = {}
        for q_name, q_val in sorted(updates_in.items()):
            new_writes_payload[q_name] = require_finite_number(q_val, q_name)

        new_camp_h = current.campaign_hours + on_h
        new_cum_h = current.cumulative_operating_hours + on_h
        new_writes_payload["campaign_hours"] = new_camp_h
        new_writes_payload["cumulative_operating_hours"] = new_cum_h
        if current.ecat_age_hours is not None:
            new_writes_payload["ecat_age_hours"] = current.ecat_age_hours + on_h

        candidate_writes: list[ProducerWriteRecord] = []
        for q_name, q_val in sorted(new_writes_payload.items()):
            p_digest = _sha256_hex(
                _canonical_json_bytes(
                    {
                        "unit_id": current.unit_id,
                        "campaign_id": current.campaign_id,
                        "equipment_id": current.equipment_id,
                        "quantity": q_name,
                        "value": q_val,
                    }
                )
            )
            candidate_writes.append(
                ProducerWriteRecord(
                    unit_id=current.unit_id,
                    campaign_id=current.campaign_id,
                    equipment_id=current.equipment_id,
                    quantity=q_name,
                    producer_id=producer_id,
                    start_utc=s_norm,
                    end_utc=e_norm,
                    payload_digest=p_digest,
                    provenance_class=provenance_class,
                )
            )

        # Check all candidate writes against existing registry; require strictly ACCEPT_NEW.
        for wr in candidate_writes:
            status = check_producer_write(self.producer_writes, wr)
            if status != "ACCEPT_NEW":
                raise ValueError(
                    f"Unexpected overlapping write for "
                    f"({wr.unit_id}, {wr.campaign_id}, {wr.equipment_id}, {wr.quantity}) "
                    f"in [{s_norm}, {e_norm}): {status}"
                )

        if s_norm != current.as_of_utc:
            raise ValueError(
                f"Interval start_utc ({s_norm}) must match current as_of_utc ({current.as_of_utc})"
            )

        seq = len(self.lineage_events)
        parent_digest = self.checkpoint_digest()
        updated_fields: dict[str, Any] = {
            "state_id": _state_id_for(key, "ADVANCE", seq, e_norm),
            "campaign_hours": new_camp_h,
            "cumulative_operating_hours": new_cum_h,
            "as_of_utc": e_norm,
            "producer_id": producer_id,
            "parent_checkpoint_digest": parent_digest,
            "provenance_class": provenance_class,
            "d05_record": d05_record if d05_record is not None else current.d05_record,
        }
        for q_name, q_val in new_writes_payload.items():
            if q_name not in ("campaign_hours", "cumulative_operating_hours"):
                updated_fields[q_name] = q_val

        next_state = replace(current, **updated_fields)
        assert_no_silent_age_reset(current, next_state)

        m = self._state_map()
        m[key] = next_state
        new_states = tuple(sorted(m.items(), key=lambda pair: pair[0]))
        event = {
            "seq": seq,
            "action": "ADVANCE_INTERVAL",
            "key": list(key),
            "state_id": next_state.state_id,
            "start_utc": s_norm,
            "end_utc": e_norm,
            "on_stream_hours": on_h,
            "elapsed_utc_hours": elapsed_h,
            "allow_offline": allow_offline,
            "d05_digest": cand_d05_digest,
            "producer_id": producer_id,
            "parent_checkpoint_digest": parent_digest,
            "provenance_class": provenance_class,
        }
        return EquipmentHistoryLedger(
            states=new_states,
            producer_writes=(*self.producer_writes, *candidate_writes),
            archived_snapshots=self.archived_snapshots,
            archived_campaigns=self.archived_campaigns,
            lineage_events=(*self.lineage_events, event),
            schema_version=self.schema_version,
        )

    def clean_exchanger(
        self,
        key: HistoryKey,
        *,
        recovery_fraction: float,
        event_utc: str | datetime,
        producer_id: str,
        provenance_class: str = "SYNTHETIC",
        d05_record: D05Record | None = None,
    ) -> "EquipmentHistoryLedger":
        """Archive pre-clean state and reduce rf_m2_k_w ONLY on target equipment_id."""
        current = self.get_state(key)
        if current.rf_m2_k_w is None:
            raise ValueError(f"Equipment {current.equipment_id} has no fouling resistance rf_m2_k_w")
        require_identity(producer_id, "producer_id")
        require_provenance_class(provenance_class)
        ev_norm = format_canonical_utc(event_utc, "event_utc")
        if parse_strict_utc(ev_norm) < parse_strict_utc(current.as_of_utc):
            raise ValueError(f"event_utc ({ev_norm}) cannot precede as_of_utc ({current.as_of_utc})")

        new_rf = compute_cleaned_rf(current.rf_m2_k_w, recovery_fraction)
        seq = len(self.lineage_events)
        parent_digest = self.checkpoint_digest()
        archive_id = f"clean-{_sha256_hex(_canonical_json_bytes({'seq': seq, 'key': list(key), 'ev': ev_norm}))[:16]}"
        archived = ArchivedRecord(
            archive_id=archive_id,
            reason="CLEANING",
            archived_at_utc=ev_norm,
            producer_id=producer_id,
            snapshot=current,
            details={
                "recovery_fraction": float(recovery_fraction),
                "rf_before_m2_k_w": current.rf_m2_k_w,
                "rf_after_m2_k_w": new_rf,
                "provenance_class": provenance_class,
            },
        )
        next_state = replace(
            current,
            state_id=_state_id_for(key, "CLEAN", seq, ev_norm),
            rf_m2_k_w=new_rf,
            as_of_utc=ev_norm,
            producer_id=producer_id,
            parent_checkpoint_digest=parent_digest,
            provenance_class=provenance_class,
            d05_record=d05_record if d05_record is not None else current.d05_record,
        )
        assert_no_silent_age_reset(current, next_state, allow_rf_decrease=True)
        m = self._state_map()
        m[key] = next_state
        cand_d05_digest = _d05_digest(d05_record)
        event = {
            "seq": seq,
            "action": "CLEAN_EXCHANGER",
            "key": list(key),
            "state_id": next_state.state_id,
            "archive_id": archive_id,
            "as_of_utc": ev_norm,
            "d05_digest": cand_d05_digest,
            "producer_id": producer_id,
            "parent_checkpoint_digest": parent_digest,
            "provenance_class": provenance_class,
        }
        return EquipmentHistoryLedger(
            states=tuple(sorted(m.items(), key=lambda pair: pair[0])),
            producer_writes=self.producer_writes,
            archived_snapshots=(*self.archived_snapshots, archived),
            archived_campaigns=self.archived_campaigns,
            lineage_events=(*self.lineage_events, event),
            schema_version=self.schema_version,
        )

    def replace_catalyst_or_regenerate(
        self,
        key: HistoryKey,
        *,
        event_utc: str | datetime,
        producer_id: str,
        new_wabt_c: float | None = None,
        new_activity: float | None = None,
        new_ni_ppmw: float | None = None,
        new_v_ppmw: float | None = None,
        provenance_class: str = "SYNTHETIC",
        d05_record: D05Record | None = None,
    ) -> "EquipmentHistoryLedger":
        """Archive prior campaign and reset campaign_hours/catalyst state ONLY on target equipment."""
        current = self.get_state(key)
        if all(getattr(current, f) is None for f in _CATALYST_STATE_FIELDS):
            raise ValueError(f"Equipment {current.equipment_id} tracks no catalyst state for replacement/regeneration")
        for arg_name, field_name, arg_val in (
            ("new_wabt_c", "wabt_c", new_wabt_c),
            ("new_activity", "activity", new_activity),
            ("new_ni_ppmw", "ni_ppmw", new_ni_ppmw),
            ("new_v_ppmw", "v_ppmw", new_v_ppmw),
        ):
            if arg_val is not None and getattr(current, field_name) is None:
                raise ValueError(
                    f"Cannot set {arg_name} on {current.equipment_id}: untracked field {field_name} is None"
                )
        require_identity(producer_id, "producer_id")
        require_provenance_class(provenance_class)
        ev_norm = format_canonical_utc(event_utc, "event_utc")
        if parse_strict_utc(ev_norm) < parse_strict_utc(current.as_of_utc):
            raise ValueError(f"event_utc ({ev_norm}) cannot precede as_of_utc ({current.as_of_utc})")

        seq = len(self.lineage_events)
        parent_digest = self.checkpoint_digest()
        archive_id = f"camp-{_sha256_hex(_canonical_json_bytes({'seq': seq, 'key': list(key), 'idx': current.campaign_index, 'ev': ev_norm}))[:16]}"
        archived = ArchivedRecord(
            archive_id=archive_id,
            reason="REPLACEMENT_OR_REGENERATION",
            archived_at_utc=ev_norm,
            producer_id=producer_id,
            snapshot=current,
            details={
                "prior_campaign_index": current.campaign_index,
                "prior_campaign_hours": current.campaign_hours,
                "preserved_cumulative_operating_hours": current.cumulative_operating_hours,
                "provenance_class": provenance_class,
            },
        )
        new_camp_h, new_cum_h = compute_post_replacement_hours(current.cumulative_operating_hours, 0.0)
        reset_fields: dict[str, Any] = {
            "state_id": _state_id_for(key, "REPLACE", seq, ev_norm),
            "campaign_index": current.campaign_index + 1,
            "campaign_hours": new_camp_h,
            "cumulative_operating_hours": new_cum_h,
            "as_of_utc": ev_norm,
            "producer_id": producer_id,
            "parent_checkpoint_digest": parent_digest,
            "provenance_class": provenance_class,
            "d05_record": d05_record if d05_record is not None else current.d05_record,
        }
        if new_wabt_c is not None:
            reset_fields["wabt_c"] = require_finite_number(new_wabt_c, "new_wabt_c")
        elif current.wabt_c is not None and current.sor_wabt_c is not None:
            reset_fields["wabt_c"] = current.sor_wabt_c
        if new_activity is not None:
            reset_fields["activity"] = require_finite_number(new_activity, "new_activity")
        if new_ni_ppmw is not None:
            reset_fields["ni_ppmw"] = require_nonneg_number(new_ni_ppmw, "new_ni_ppmw")
        if new_v_ppmw is not None:
            reset_fields["v_ppmw"] = require_nonneg_number(new_v_ppmw, "new_v_ppmw")
        if current.ecat_age_hours is not None:
            reset_fields["ecat_age_hours"] = 0.0

        next_state = replace(current, **reset_fields)
        m = self._state_map()
        m[key] = next_state
        cand_d05_digest = _d05_digest(d05_record)
        event = {
            "seq": seq,
            "action": "REPLACE_CATALYST_OR_REGENERATE",
            "key": list(key),
            "state_id": next_state.state_id,
            "archive_id": archive_id,
            "prior_campaign_index": current.campaign_index,
            "new_campaign_index": next_state.campaign_index,
            "as_of_utc": ev_norm,
            "d05_digest": cand_d05_digest,
            "producer_id": producer_id,
            "parent_checkpoint_digest": parent_digest,
            "provenance_class": provenance_class,
        }
        return EquipmentHistoryLedger(
            states=tuple(sorted(m.items(), key=lambda pair: pair[0])),
            producer_writes=self.producer_writes,
            archived_snapshots=self.archived_snapshots,
            archived_campaigns=(*self.archived_campaigns, archived),
            lineage_events=(*self.lineage_events, event),
            schema_version=self.schema_version,
        )


_LINEAGE_EVENT_KEYS: dict[str, frozenset[str]] = {
    "REGISTER": frozenset(
        {
            "seq",
            "action",
            "key",
            "state_id",
            "as_of_utc",
            "campaign_index",
            "d05_digest",
            "producer_id",
            "parent_checkpoint_digest",
            "provenance_class",
        }
    ),
    "ADVANCE_INTERVAL": frozenset(
        {
            "seq",
            "action",
            "key",
            "state_id",
            "start_utc",
            "end_utc",
            "on_stream_hours",
            "elapsed_utc_hours",
            "allow_offline",
            "d05_digest",
            "producer_id",
            "parent_checkpoint_digest",
            "provenance_class",
        }
    ),
    "CLEAN_EXCHANGER": frozenset(
        {
            "seq",
            "action",
            "key",
            "state_id",
            "archive_id",
            "as_of_utc",
            "d05_digest",
            "producer_id",
            "parent_checkpoint_digest",
            "provenance_class",
        }
    ),
    "REPLACE_CATALYST_OR_REGENERATE": frozenset(
        {
            "seq",
            "action",
            "key",
            "state_id",
            "archive_id",
            "prior_campaign_index",
            "new_campaign_index",
            "as_of_utc",
            "d05_digest",
            "producer_id",
            "parent_checkpoint_digest",
            "provenance_class",
        }
    ),
}


def _require_canonical_nonneg_float(value: Any, name: str) -> float:
    if type(value) is not float or not math.isfinite(value) or value < 0.0:
        raise ValueError(f"{name} must be a canonical non-negative float, got {value!r}")
    if value == 0.0 and math.copysign(1.0, value) < 0.0:
        raise ValueError(f"{name} must not be negative zero (-0.0)")
    return value


def _validate_lineage_events(events: Sequence[Mapping[str, Any]]) -> None:
    for idx, ev in enumerate(events):
        if not isinstance(ev, Mapping):
            raise ValueError(f"Lineage event {idx} must be a mapping")
        _validate_json_values(ev, f"lineage_events[{idx}]")
        seq = ev.get("seq")
        if isinstance(seq, bool) or type(seq) is not int or seq != idx:
            raise ValueError(f"Lineage sequence error at index {idx}: {seq!r}")
        action = ev.get("action")
        if type(action) is not str or action not in _LINEAGE_EVENT_KEYS:
            raise ValueError(f"Unknown lineage action: {action!r}")
        expected_keys = _LINEAGE_EVENT_KEYS[action]
        if set(ev.keys()) != expected_keys:
            missing = sorted(expected_keys - set(ev.keys()))
            extra = sorted(set(ev.keys()) - expected_keys)
            raise ValueError(
                f"Lineage event {idx} ({action}) keys mismatch: missing={missing}, extra={extra}"
            )
        key = ev["key"]
        if not isinstance(key, list) or len(key) != 3:
            raise ValueError(f"Lineage event {idx} key must be a 3-item list")
        for part in key:
            require_identity(part, f"lineage_events[{idx}].key")
        require_identity(ev["state_id"], f"lineage_events[{idx}].state_id")
        require_identity(ev["producer_id"], f"lineage_events[{idx}].producer_id")
        parent_d = ev["parent_checkpoint_digest"]
        if idx == 0:
            if parent_d is not None:
                raise ValueError(f"Genesis lineage event 0 must have parent_checkpoint_digest=None, got {parent_d!r}")
        else:
            if type(parent_d) is not str or not _SHA256_RE.fullmatch(parent_d):
                raise ValueError(f"Missing or invalid parent_checkpoint_digest in lineage event {idx}")
        require_provenance_class(ev["provenance_class"])

        if action == "ADVANCE_INTERVAL":
            s_utc = ev["start_utc"]
            e_utc = ev["end_utc"]
            s_dt = parse_strict_utc(s_utc, f"lineage_events[{idx}].start_utc")
            e_dt = parse_strict_utc(e_utc, f"lineage_events[{idx}].end_utc")
            if s_utc != format_canonical_utc(s_dt) or e_utc != format_canonical_utc(e_dt):
                raise ValueError(f"Lineage event {idx} timestamps must be canonical UTC")
            if e_dt <= s_dt:
                raise ValueError(f"Lineage event {idx} end_utc must follow start_utc")
            on_h = _require_canonical_nonneg_float(
                ev["on_stream_hours"], f"lineage_events[{idx}].on_stream_hours"
            )
            el_h = _require_canonical_nonneg_float(
                ev["elapsed_utc_hours"], f"lineage_events[{idx}].elapsed_utc_hours"
            )
            if el_h <= 0.0:
                raise ValueError(f"Lineage event {idx} elapsed_utc_hours must be positive")
            if on_h > el_h:
                raise ValueError(f"Lineage event {idx} on_stream_hours exceeds elapsed_utc_hours")
            if el_h != exact_interval_hours(s_dt, e_dt):
                raise ValueError(f"Lineage event {idx} elapsed_utc_hours mismatch")
            if type(ev["allow_offline"]) is not bool:
                raise ValueError(f"Lineage event {idx} allow_offline must be bool")
            if on_h == 0.0 and ev["allow_offline"] is not True:
                raise ValueError(f"Lineage event {idx} zero on_stream_hours requires allow_offline=True")
            d05_d = ev["d05_digest"]
            if d05_d is not None and (type(d05_d) is not str or not _SHA256_RE.fullmatch(d05_d)):
                raise ValueError(f"Lineage event {idx} invalid d05_digest")
        else:
            ev_ts = ev["as_of_utc"]
            ev_dt = parse_strict_utc(ev_ts, f"lineage_events[{idx}].as_of_utc")
            if ev_ts != format_canonical_utc(ev_dt):
                raise ValueError(f"Lineage event {idx} as_of_utc must be canonical UTC")
            if action == "REGISTER":
                c_idx = require_exact_int(ev["campaign_index"], f"lineage_events[{idx}].campaign_index")
                if c_idx < 1:
                    raise ValueError(f"Lineage event {idx} campaign_index must be >= 1")
                d05_d = ev["d05_digest"]
                if d05_d is not None and (type(d05_d) is not str or not _SHA256_RE.fullmatch(d05_d)):
                    raise ValueError(f"Lineage event {idx} invalid d05_digest")
            if action in ("CLEAN_EXCHANGER", "REPLACE_CATALYST_OR_REGENERATE"):
                require_identity(ev["archive_id"], f"lineage_events[{idx}].archive_id")
                d05_d = ev["d05_digest"]
                if d05_d is not None and (type(d05_d) is not str or not _SHA256_RE.fullmatch(d05_d)):
                    raise ValueError(f"Lineage event {idx} invalid d05_digest")
            if action == "REPLACE_CATALYST_OR_REGENERATE":
                p_idx = require_exact_int(
                    ev["prior_campaign_index"], f"lineage_events[{idx}].prior_campaign_index"
                )
                n_idx = require_exact_int(
                    ev["new_campaign_index"], f"lineage_events[{idx}].new_campaign_index"
                )
                if p_idx < 1 or n_idx != p_idx + 1:
                    raise ValueError(f"Lineage event {idx} invalid campaign_index transition")


# ---------------------------------------------------------------------------
# Read-only audits of frozen generators (never modifies frozen modules)
# ---------------------------------------------------------------------------


def _extract_step_hours_calls(tree: ast.AST) -> list[float]:
    vals: list[float] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "step_hours" and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, (int, float)) and not isinstance(arg.value, bool):
                    vals.append(float(arg.value))
    return vals


def _extract_timeline_ym_list(tree: ast.AST, var_name: str, key: str) -> list[str]:
    for node in ast.walk(tree):
        target_name = None
        value_node = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            target_name, value_node = node.targets[0].id, node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            target_name, value_node = node.target.id, node.value
        if target_name == var_name and isinstance(value_node, (ast.List, ast.Tuple)):
            out: list[str] = []
            for elt in value_node.elts:
                if isinstance(elt, ast.Dict):
                    for k_node, v_node in zip(elt.keys, elt.values):
                        if (
                            isinstance(k_node, ast.Constant)
                            and k_node.value == key
                            and isinstance(v_node, ast.Constant)
                            and isinstance(v_node.value, str)
                        ):
                            out.append(v_node.value)
            return out
    return []


def audit_fixed_step_calendar_drift(repo_root: str | Path | None = None) -> dict[str, Any]:
    """Read-only AST audit comparing frozen fixed-step hours against exact UTC calendars."""
    root = Path(repo_root) if repo_root is not None else _REPO_ROOT

    u5a_path = root / "generators" / "unit5a_v2_domain_bundle.py"
    u5a_tree = ast.parse(u5a_path.read_text(encoding="utf-8"), filename=str(u5a_path))
    u5a_timestamps = _extract_timeline_ym_list(u5a_tree, "TIMELINE_MONTHS", "timestamp_utc")
    u5a_steps = _extract_step_hours_calls(u5a_tree)
    u5a_monthly_steps = [s for s in u5a_steps if 500.0 <= s <= 800.0]
    if len(set(u5a_monthly_steps)) != 1:
        raise ValueError(f"Expected one unique monthly step in unit5a_v2_domain_bundle, got {u5a_monthly_steps}")
    u5a_start = u5a_timestamps[0]
    u5a_end = u5a_timestamps[-1]
    u5a_exact_h = exact_interval_hours(u5a_start, u5a_end)
    u5a_fixed_step = u5a_monthly_steps[0]
    u5a_fixed_total = u5a_fixed_step * (len(u5a_timestamps) - 1)
    u5a_sched = month_boundary_schedule(u5a_start[:7], len(u5a_timestamps) - 1)
    expected_u5a_ts = [m["start_utc"] for m in u5a_sched] + [u5a_sched[-1]["end_utc"]]
    actual_u5a_ts = [format_canonical_utc(ts, "TIMELINE_MONTHS.timestamp_utc") for ts in u5a_timestamps]
    if actual_u5a_ts != expected_u5a_ts:
        raise ValueError(f"Non-boundary or non-contiguous unit5a_v2_domain_bundle timeline: {actual_u5a_ts} != {expected_u5a_ts}")
    u5a_mismatched = [
        {"ym": m["ym"], "exact_hours": m["hours"], "fixed_hours": u5a_fixed_step, "drift_hours": u5a_fixed_step - m["hours"]}
        for m in u5a_sched
        if float(m["hours"]) != u5a_fixed_step
    ]

    p018_path = root / "generators" / "ppc018_world_alignment.py"
    p018_tree = ast.parse(p018_path.read_text(encoding="utf-8"), filename=str(p018_path))
    p018_yms = _extract_timeline_ym_list(p018_tree, "MONTHLY_OPERATING_CALENDAR", "ym")
    p018_steps = _extract_step_hours_calls(p018_tree)
    p018_monthly_steps = [s for s in p018_steps if 500.0 <= s <= 800.0]
    if len(set(p018_monthly_steps)) != 1:
        raise ValueError(f"Expected one unique monthly step in ppc018_world_alignment, got {p018_monthly_steps}")
    p018_sched = month_boundary_schedule(p018_yms[0], len(p018_yms))
    if p018_yms != [m["ym"] for m in p018_sched]:
        raise ValueError(
            f"Non-contiguous ppc018_world_alignment calendar: {p018_yms} != {[m['ym'] for m in p018_sched]}"
        )
    p018_exact_h = exact_interval_hours(p018_sched[0]["start_utc"], p018_sched[-1]["end_utc"])
    p018_fixed_step = p018_monthly_steps[0]
    p018_fixed_total = p018_fixed_step * len(p018_yms)
    p018_mismatched = [
        {"ym": m["ym"], "exact_hours": m["hours"], "fixed_hours": p018_fixed_step, "drift_hours": p018_fixed_step - m["hours"]}
        for m in p018_sched
        if float(m["hours"]) != p018_fixed_step
    ]

    return {
        "audit_mode": "READ_ONLY",
        "provenance_class": "DERIVED",
        "unit5a_v2_domain_bundle": {
            "path": "generators/unit5a_v2_domain_bundle.py",
            "start_utc": u5a_start,
            "end_utc": u5a_end,
            "month_count": len(u5a_timestamps) - 1,
            "fixed_step_hours": u5a_fixed_step,
            "fixed_total_hours": u5a_fixed_total,
            "exact_total_hours": u5a_exact_h,
            "total_drift_hours": u5a_fixed_total - u5a_exact_h,
            "mismatched_months": u5a_mismatched,
        },
        "ppc018_world_alignment": {
            "path": "generators/ppc018_world_alignment.py",
            "start_ym": p018_yms[0],
            "end_ym": p018_yms[-1],
            "month_count": len(p018_yms),
            "fixed_step_hours": p018_fixed_step,
            "fixed_total_hours": p018_fixed_total,
            "exact_total_hours": p018_exact_h,
            "total_drift_hours": p018_fixed_total - p018_exact_h,
            "mismatched_months": p018_mismatched,
        },
    }


def _extract_wabt_sulfur_sensitivities(tree: ast.AST) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "HydroprocessingWABTConfig":
            for stmt in node.body:
                if (
                    isinstance(stmt, ast.AnnAssign)
                    and isinstance(stmt.target, ast.Name)
                    and stmt.target.id == "sulfur_sensitivity"
                    and isinstance(stmt.value, ast.Constant)
                ):
                    hits.append({"context": "class_default", "unit_id": "default", "value": float(stmt.value.value)})
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "HydroprocessingWABTConfig":
            kw = {k.arg: k.value for k in node.keywords if k.arg}
            unit_val = kw["unit_id"].value if "unit_id" in kw and isinstance(kw["unit_id"], ast.Constant) else None
            sens_val = (
                float(kw["sulfur_sensitivity"].value)
                if "sulfur_sensitivity" in kw and isinstance(kw["sulfur_sensitivity"], ast.Constant)
                else None
            )
            hits.append({"context": "instantiation", "unit_id": unit_val, "value": sens_val})
    return hits


def audit_unit5a_history_separation(repo_root: str | Path | None = None) -> dict[str, Any]:
    """Flag conflated Unit 5A configs across frozen generators without approving lineage merging."""
    root = Path(repo_root) if repo_root is not None else _REPO_ROOT
    drift = audit_fixed_step_calendar_drift(root)

    wm3_src = (root / "generators" / "wm3_plantwide_aging.py").read_text(encoding="utf-8")
    p018_src = (root / "generators" / "ppc018_world_alignment.py").read_text(encoding="utf-8")
    u5a_src = (root / "generators" / "unit5a_v2_domain_bundle.py").read_text(encoding="utf-8")

    wm3_hits = _extract_wabt_sulfur_sensitivities(ast.parse(wm3_src))
    p018_hits = _extract_wabt_sulfur_sensitivities(ast.parse(p018_src))
    u5a_hits = _extract_wabt_sulfur_sensitivities(ast.parse(u5a_src))

    default_sens = next(h["value"] for h in wm3_hits if h["context"] == "class_default")
    wm3_5a_sens = next(h["value"] for h in wm3_hits if h["context"] == "instantiation" and h["unit_id"] == "5A")
    u5a_5a_sens = next(h["value"] for h in u5a_hits if h["context"] == "instantiation" and h["unit_id"] == "5A")
    p018_5a_raw = next(h["value"] for h in p018_hits if h["context"] == "instantiation" and h["unit_id"] == "5A")
    p018_5a_effective = default_sens if p018_5a_raw is None else p018_5a_raw

    r5101_flat_offset_c: float | None = None
    for node in ast.walk(ast.parse(u5a_src)):
        if (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "r5101_wabt" for t in node.targets)
        ):
            for sub in ast.walk(node.value):
                if (
                    isinstance(sub, ast.BinOp)
                    and isinstance(sub.op, ast.Sub)
                    and isinstance(sub.right, ast.Constant)
                    and isinstance(sub.right.value, (int, float))
                    and not isinstance(sub.right.value, bool)
                ):
                    r5101_flat_offset_c = -float(sub.right.value)
                    break
            break

    flags: list[str] = []
    if p018_5a_effective != u5a_5a_sens:
        flags.append(
            f"sulfur_sensitivity_mismatch: ppc018 uses default {p018_5a_effective} while unit5a_v2 and wm3-180d use {u5a_5a_sens}"
        )
    if r5101_flat_offset_c is not None:
        flags.append(
            f"r5101_flat_offset_approximation: unit5a_v2 derives R-5101 as max(335.0, R-5102 {r5101_flat_offset_c} C)"
        )
    if drift["ppc018_world_alignment"]["fixed_step_hours"] != drift["unit5a_v2_domain_bundle"]["fixed_step_hours"]:
        flags.append(
            f"fixed_step_mismatch: ppc018 uses {drift['ppc018_world_alignment']['fixed_step_hours']} h while unit5a_v2 uses {drift['unit5a_v2_domain_bundle']['fixed_step_hours']} h"
        )
    if drift["ppc018_world_alignment"]["total_drift_hours"] != 0.0:
        flags.append(
            f"ppc018_calendar_drift: {drift['ppc018_world_alignment']['fixed_total_hours']} h vs {drift['ppc018_world_alignment']['exact_total_hours']} h exact"
        )
    if drift["unit5a_v2_domain_bundle"]["total_drift_hours"] != 0.0:
        flags.append(
            f"unit5a_v2_calendar_drift: {drift['unit5a_v2_domain_bundle']['fixed_total_hours']} h vs {drift['unit5a_v2_domain_bundle']['exact_total_hours']} h exact"
        )

    return {
        "audit_mode": "READ_ONLY",
        "provenance_class": "DERIVED",
        "status": "SEPARATE_HISTORIES_REQUIRED",
        "lineage_merge_approved": False,
        "isolated_campaign_keys": [
            ("5A", "wm3-180d", "R-5102"),
            ("5A", "ppc018-2025-2026", "R-5102"),
            ("5A", "unit5a-v2-2027-2028", "R-5102"),
            ("5A", "unit5a-v2-2027-2028", "R-5101"),
        ],
        "sulfur_sensitivity": {
            "HydroprocessingWABTConfig_default": default_sens,
            "wm3_plantwide_campaign_5A": wm3_5a_sens,
            "ppc018_world_alignment_5A_effective": p018_5a_effective,
            "unit5a_v2_domain_bundle_5A": u5a_5a_sens,
        },
        "r5101_flat_offset_c": r5101_flat_offset_c,
        "fixed_step_hours": {
            "ppc018_world_alignment": drift["ppc018_world_alignment"]["fixed_step_hours"],
            "unit5a_v2_domain_bundle": drift["unit5a_v2_domain_bundle"]["fixed_step_hours"],
        },
        "flags": flags,
    }
