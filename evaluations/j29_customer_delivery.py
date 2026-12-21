#!/usr/bin/env python3
"""J29 (#148): Pure-stdlib closed schema, builders, settlement, and replay.

Contains strictly Python standard-library imports so Backcasting pins one small
auditable module and CrossHair checks contracts symbolically without loading
runtime or lakehouse dependencies. Non-stdlib orchestration (V05, SQLite/Delta
recovery, R01-R05 controls, T58-T60 checks, and evidence packaging) lives in
``evaluations/j29_harness.py``.

Scope boundary:
- Supplies ONE complete, independently replayable split Refinery A diesel
  customer delivery in June 2026 tagged ``SCENARIO_ASSUMPTION``.
- Kept strictly distinct from the June monthly close (M12), the LOT-44
  rehearsal, the Backcasting September 2026 trial, and ``CUST-07``.
- Governance sign-offs remain explicitly ``OWNER_PENDING`` and
  ``UNSIGNED_SYNTHETIC_OWNER_PENDING``. No signatures, custodians, signatories,
  access grants, or inspection permissions are fabricated.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import copy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from fractions import Fraction
import hashlib
import json
import re
from types import MappingProxyType
from typing import Any
from zoneinfo import ZoneInfo

MAX_SAFE_INT = 1 << 53
REQUIRED_BASIS = "bbl_60F_14.696psia"
REQUIRED_CURRENCY = "USD-cent"
CHICAGO_TZ = ZoneInfo("America/Chicago")

CLASSIFICATION = "SCENARIO_ASSUMPTION"
APPROVAL_STATUS = "UNSIGNED_SYNTHETIC_OWNER_PENDING"
OWNER_PENDING = "OWNER_PENDING"

CONTRACT_ID = "PPC-J29-CONTRACT-V1"
WORLD_ID = "PPC-WORLD-V1"
BRANCH_ID = "j29-split-diesel-2026-06"
SHORT_BRANCH_ID = "j29-split-diesel-short-2026-06"
PERIOD_YM = "2026-06"
PURPOSE_TAG = "J29-split-delivery-rehearsal"
SITE_ID = "SITE-REF-A"
TERMINAL_ID = "TERM-03"
CUSTOMER_ID = "CUST-J29-01"
ORDER_ID = "ORD-2026-06-ULSD-2901"
LOT_ID = "LOT-2026-06-ULSD-2901"
EXPECTED_ASSAY_RESOLUTION = "micro-ppm;milli-C;milli-index;milli-pct"
EXPECTED_ASSAY_METHOD = "PPC-EQ08-j29-rehearsal"
EXPECTED_CONTRACT_TITLE = "accepted"
EXPECTED_SCHEDULE_AUTHORITY = "rack-scheduler"

FORBIDDEN_COLLISION_LOTS = frozenset({"LOT-44"})
FORBIDDEN_COLLISION_CUSTOMERS = frozenset({"CUST-07"})
FORBIDDEN_COLLISION_PERIODS = frozenset({"2026-09", "2025-12"})
FORBIDDEN_COLLISION_BRANCHES = frozenset({"ops-2026-06", "scn-b-s2"})

SCOPE_FIELDS: tuple[str, ...] = (
    "contract",
    "classification",
    "world",
    "site",
    "branch",
    "period",
    "purpose",
    "order",
    "commodity",
    "terminal",
    "customer",
    "basis",
    "currency",
)

_PERIOD_YM_RE = re.compile(r"^[0-9]{4}-(0[1-9]|1[0-2])$", re.ASCII)
ALLOWED_T60_KINDS = frozenset(
    {"order", "objection", "rationale", "proposal", "notice", "receipt", "amendment", "payment"}
)

# ULSD quality limits (micro-ppmw / milli-C / milli-cetane).
ULSD_MAX_SULFUR_MICRO_PPMW = 15_000_000
ULSD_MIN_FLASH_MC = 52_000
ULSD_MIN_CETANE_MILLI = 40_000
ULSD_MIN_CETANE_INDEX_MILLI = 40_000
ULSD_MAX_AROMATICS_WITHOUT_INDEX_MILLI_PCT = 35_000
ULSD_MAX_AROMATICS_MILLI_PCT = 100_000

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
_UTC_STR_RE = re.compile(
    r"^([0-9]{4})-([0-9]{2})-([0-9]{2})[T ]([0-9]{2}):([0-9]{2}):([0-9]{2})"
    r"(?:\.([0-9]{1,6}))?(Z|[+-]00:?00)$"
)

# Physical parameters anchored to refinery_a_design_basis.yaml TERM-03.
OPENING_BBL = 1_200
HEEL_BBL = 80
MAX_TANK_BBL = 140_000
MAX_BBL_HOUR = 400
MIN_TRANSIT_MINUTES = 45
SPECIFIC_GRAVITY_PPM = 840_000
LOAD_BBL = 200
TRUCK_CAPACITY_BBL = 220
TRUCK_PAYLOAD_KG = 29_000
ORDER_BBL = 400

# Commercial parameters (integer US cents).
AGREED_CENTS_BBL = 10_500
INVOICED_CENTS_BBL = 10_750
COST_CENTS_BBL = 8_900
SHORTFALL_PENALTY_CENTS_BBL = 650  # Matches CUST-07 $6.50/bbl rate; SCENARIO_ASSUMPTION.
FREIGHT_LOAD_1_CENTS = 40_000
WAITING_LOAD_1_CENTS = 0
FREIGHT_LOAD_2_CENTS = 40_000
WAITING_LOAD_2_CENTS = 9_500

# Exact terminating decimal mass for 200 bbl ULSD at SG 0.840000:
# 200 * 42 * 231 * (0.0254)**3 * 999.016 * 0.840
LOAD_MASS_KG_EXACT = "26683.583040204862464"

# Closed key schemas for every record inside a J29 payload (extra keys forbidden).
_EVENT_KEYS = frozenset({"id", "at", "recorded", "delivered"})
_TOP_KEYS = frozenset({
    "scope", "contract", "rack", "schedule", "lab_order", "pending",
    "proposal", "assays", "grants", "loads", "receipts", "invoice",
    "dispute", "credit", "payment", "postings", "positions",
})
_SCOPE_KEYS = frozenset(SCOPE_FIELDS)
_CONTRACT_KEYS = _EVENT_KEYS | frozenset({
    "due", "bbl", "agreed_cents_bbl", "cost_cents_bbl",
    "planned_freight_cents", "shortfall_penalty_cents_bbl", "title", "seller",
})
_RACK_KEYS = _EVENT_KEYS | frozenset({
    "lot", "opening_bbl", "min_bbl", "max_bbl", "max_bbl_hour",
    "min_transit_minutes", "specific_gravity_ppm", "cloud_limit_mc",
})
_SCHEDULE_KEYS = _EVENT_KEYS | frozenset({
    "order", "replaces", "authority", "state", "first_bbl", "second_bbl",
    "first_slot", "second_slot", "requires_clearance",
})
_LAB_ORDER_KEYS = _EVENT_KEYS | frozenset({"lot", "due", "request"})
_PENDING_KEYS = _EVENT_KEYS | frozenset({"request_id", "status"})
_PROPOSAL_KEYS = _EVENT_KEYS | frozenset({
    "order", "status", "prior", "notice", "retry", "conditional",
})
_ASSAY_KEYS = _EVENT_KEYS | frozenset({
    "lot", "sampled", "expected", "sulfur_micro_ppmw", "flash_mc",
    "cetane_milli", "index_milli", "aromatics_milli_pct", "cloud_mc",
    "untreated_lco", "method", "resolution",
})
_GRANT_KEYS = _EVENT_KEYS | frozenset({
    "lot", "order", "sample", "replaces", "authority",
    "valid_from", "valid_until", "cumulative_bbl",
})
_LOAD_KEYS = _EVENT_KEYS | frozenset({
    "order", "lot", "truck", "slot", "capacity_bbl", "payload_kg",
    "start", "schedule", "grant", "bbl", "remaining_bbl", "loaded_mass_kg",
})
_RECEIPT_KEYS = _EVENT_KEYS | frozenset({
    "load", "order", "customer", "bbl", "accepted_mass_kg",
    "freight_cents", "waiting_cents", "status",
})
_ALLOC_KEYS = frozenset({"receipt", "bbl", "cost_cents", "revenue_cents"})
_INVOICE_KEYS = _EVENT_KEYS | frozenset({
    "customer", "order", "price_cents_bbl", "total_cents", "allocations",
})
_DISPUTE_KEYS = _EVENT_KEYS | frozenset({"invoice", "reason", "contested_cents"})
_CREDIT_KEYS = _EVENT_KEYS | frozenset({"dispute", "invoice", "amount_cents", "effective"})
_PAYMENT_KEYS = _EVENT_KEYS | frozenset({"invoice", "credit", "customer", "amount_cents"})
_POSTING_KEYS = frozenset({"source", "debit", "credit", "cents"})
_POSITION_KEYS = _EVENT_KEYS | frozenset({
    "revision", "previous", "revenue_cents", "cost_cents", "freight_cents",
    "receivable_cents", "cash_cents", "contribution_cents",
})

_STRICT_NUMERIC_KEYS = frozenset({
    "opening_bbl", "min_bbl", "max_bbl", "max_bbl_hour", "min_transit_minutes",
    "specific_gravity_ppm", "cloud_limit_mc", "bbl", "agreed_cents_bbl",
    "cost_cents_bbl", "planned_freight_cents", "shortfall_penalty_cents_bbl",
    "waiting_rate_cents", "first_bbl", "second_bbl", "cumulative_bbl", "slot",
    "capacity_bbl", "payload_kg", "remaining_bbl", "freight_cents",
    "waiting_cents", "price_cents_bbl", "total_cents", "cost_cents",
    "revenue_cents", "contested_cents", "amount_cents", "receivable_cents",
    "cash_cents", "contribution_cents", "sulfur_micro_ppmw", "flash_mc",
    "cetane_milli", "index_milli", "aromatics_milli_pct", "cloud_mc", "cents",
})


def _demand(condition: bool, rule: str) -> None:
    if not condition:
        raise ValueError(f"J29 independent check failed: {rule}")


def _require_strict_int(
    name: str,
    value: Any,
    *,
    min_value: int | None = None,
    max_value: int | None = None,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be a strict int (not bool), got {value!r}")
    if value > MAX_SAFE_INT or value < -MAX_SAFE_INT:
        raise ValueError(f"{name} exceeds exact safe integer range (+/-2^53)")
    if min_value is not None and value < min_value:
        raise ValueError(f"{name} must be >= {min_value}")
    if max_value is not None and value > max_value:
        raise ValueError(f"{name} must be <= {max_value}")
    return value


def _require_exact_non_empty_str(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{name} must be a non-empty string with no surrounding whitespace")
    return value


def _require_closed_keys(label: str, mapping: Any, expected: frozenset[str]) -> Mapping[str, Any]:
    if not isinstance(mapping, Mapping):
        raise ValueError(f"{label} must be a mapping")
    for mk in mapping:
        if not isinstance(mk, str):
            raise ValueError(f"{label} keys must be strings, got {type(mk).__name__}")
    actual = frozenset(mapping.keys())
    extra = sorted(actual - expected)
    missing = sorted(expected - actual)
    if extra:
        raise ValueError(f"{label} has unexpected extra keys: {extra}")
    if missing:
        raise ValueError(f"{label} is missing required keys: {missing}")
    return mapping


def _safe_mul_int(name: str, a: int, b: int) -> int:
    product = a * b
    if product > MAX_SAFE_INT or product < -MAX_SAFE_INT:
        raise ValueError(f"{name} exceeds exact safe integer range (+/-2^53)")
    return product


def _safe_add_int(name: str, a: int, b: int) -> int:
    total = a + b
    if total > MAX_SAFE_INT or total < -MAX_SAFE_INT:
        raise ValueError(f"{name} exceeds exact safe integer range (+/-2^53)")
    return total


def _mass_rate_kg_per_bbl(specific_gravity_ppm: int) -> Fraction:
    sg_ppm = _require_strict_int(
        "specific_gravity_ppm", specific_gravity_ppm, min_value=1, max_value=2_000_000
    )
    bbl_m3 = 42 * 231 * Fraction(254, 10_000) ** 3
    return bbl_m3 * Fraction(999_016, 1000) * Fraction(sg_ppm, 10**6)


def _exact_decimal_from_fraction(value: Fraction) -> str:
    denom = value.denominator
    p2 = 0
    p5 = 0
    while denom % 2 == 0:
        denom //= 2
        p2 += 1
    while denom % 5 == 0:
        denom //= 5
        p5 += 1
    if denom != 1:
        raise ValueError(f"Fraction does not have a terminating decimal expansion: {value}")
    scale = p2 if p2 >= p5 else p5
    scaled = value.numerator * (2 ** (scale - p2)) * (5 ** (scale - p5))
    sign = "-" if scaled < 0 else ""
    digits = str(abs(scaled))
    if scale == 0:
        return sign + digits
    digits = digits.zfill(scale + 1)
    return sign + (digits[:-scale] + "." + digits[-scale:]).rstrip("0").rstrip(".")


def _parse_chicago_iso(value: Any, name: str = "timestamp") -> datetime:
    text = _require_exact_non_empty_str(name, value)
    try:
        instant = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{name} is not valid ISO-8601: {text!r}") from exc
    if instant.tzinfo is None or instant.fold != 0:
        raise ValueError(f"{name} must be timezone-aware with fold==0: {text!r}")
    if instant.astimezone(CHICAGO_TZ).isoformat() != text:
        raise ValueError(f"{name} must use canonical America/Chicago ISO format: {text!r}")
    return instant


def parse_strict_utc(value: str | datetime, name: str = "timestamp") -> datetime:
    """Parse a strict UTC instant with at most 6 fractional digits (matching J24)."""
    if isinstance(value, datetime):
        if type(value) is not datetime:
            raise ValueError(f"{name} must be an exact datetime instance")
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError(f"{name} must be timezone-aware UTC")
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
    """Normalize a timezone-aware instant to canonical UTC ISO-8601 Z (strips trailing frac zeros)."""
    if isinstance(value, datetime):
        if type(value) is not datetime or value.tzinfo is None or value.fold != 0:
            raise ValueError(f"{name} must be a timezone-aware datetime with fold==0")
        dt = value.astimezone(timezone.utc)
    else:
        dt = parse_strict_utc(value, name)
    base = (
        f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}"
        f"T{dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}"
    )
    if dt.microsecond == 0:
        return f"{base}Z"
    frac = f"{dt.microsecond:06d}".rstrip("0")
    return f"{base}.{frac}Z"


def _stamp(hm: str, day: int = 15) -> str:
    return f"2026-06-{day:02}T{hm}:00-05:00"


def _event(key: str, hm: str, day: int = 15, lag: int = 0, **data: Any) -> dict[str, Any]:
    at = _stamp(hm, day)
    delivered = (datetime.fromisoformat(at) + timedelta(minutes=lag)).isoformat()
    return {"id": key, "at": at, "recorded": at, "delivered": delivered, **data}


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def encode_canonical_ascii(payload: Any) -> bytes:
    """Encode payload as strict canonical ASCII JSON matching oracle.py byte-for-byte."""
    text = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        ensure_ascii=True,
    )
    return text.encode("ascii")


def _is_safe_relative_filename(name: Any) -> bool:
    if not isinstance(name, str) or not name or name != name.strip():
        return False
    if "\x00" in name or "\\" in name or name.startswith("/"):
        return False
    if re.match(r"^[A-Za-z]:", name):
        return False
    segments = name.split("/")
    return bool(segments) and all(part not in ("", ".", "..") for part in segments)


def _canonical_value(label: str, v: Any, key: str | None = None) -> Any:
    if isinstance(v, float):
        raise ValueError(f"{label} float forbidden in J29 payload")
    if isinstance(v, bool):
        if key in _STRICT_NUMERIC_KEYS:
            raise ValueError(f"{label} must be strict int, got bool")
        return v
    if isinstance(v, int):
        return _require_strict_int(label, v)
    if isinstance(v, Mapping):
        out: dict[str, Any] = {}
        for mk, mv in v.items():
            if not isinstance(mk, str):
                raise ValueError(f"{label} mapping keys must be strings, got {type(mk).__name__}")
            out[mk] = _canonical_value(f"{label}.{mk}", mv, mk)
        return out
    if isinstance(v, (list, tuple)):
        return [_canonical_value(f"{label}[{idx}]", item) for idx, item in enumerate(v)]
    if v is not None and not isinstance(v, str):
        raise ValueError(f"{label} unsupported value type: {type(v).__name__}")
    return v


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    return value


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _thaw(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return value if value is None or type(value) in (str, int, bool) else copy.deepcopy(value)


@dataclass(frozen=True)
class J29Source:
    """Deeply immutable, closed-schema validated J29 delivery payload."""

    _data: Mapping[str, Any]

    @property
    def canonical_sha256(self) -> str:
        return _sha256_bytes(encode_canonical_ascii(_thaw(self._data)))

    @property
    def scope(self) -> dict[str, str]:
        return dict(self._data["scope"])

    def to_dict(self) -> dict[str, Any]:
        return _thaw(self._data)

    def canonical_bytes(self) -> bytes:
        return encode_canonical_ascii(_thaw(self._data))

    def __getitem__(self, key: str) -> Any:
        return _thaw(self._data[key])


def require_j29_source(source: Any) -> J29Source:
    """Reject unvalidated raw dicts; callers must parse once through parse_j29_source()."""
    if not isinstance(source, J29Source):
        raise ValueError(
            "expected validated J29Source; call parse_j29_source() first"
        )
    return source


def check_scope_compatibility(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    *,
    allow_different_branch: bool = False,
) -> tuple[bool, tuple[str, ...]]:
    """Enforce exact equality across all 13 scope fields."""
    if not isinstance(left, Mapping) or not isinstance(right, Mapping):
        return False, ("SCOPE_NOT_MAPPING",)
    mismatches: list[str] = []
    for field in SCOPE_FIELDS:
        if allow_different_branch and field == "branch":
            continue
        lv = left.get(field)
        rv = right.get(field)
        if not isinstance(lv, str) or not lv or lv != lv.strip():
            mismatches.append(f"LEFT_INVALID_{field.upper()}")
            continue
        if not isinstance(rv, str) or not rv or rv != rv.strip():
            mismatches.append(f"RIGHT_INVALID_{field.upper()}")
            continue
        if lv != rv:
            mismatches.append(f"MISMATCH_{field.upper()}")
    return (not mismatches), tuple(mismatches)


def _check_closed_schema(raw_source: Any) -> dict[str, Any]:
    """Validate closed key sets and strict primitive types across the entire payload."""
    _require_closed_keys("source", raw_source, _TOP_KEYS)
    cleaned: dict[str, Any] = _canonical_value("source", raw_source)

    _require_closed_keys("scope", cleaned["scope"], _SCOPE_KEYS)
    _require_closed_keys("contract", cleaned["contract"], _CONTRACT_KEYS)
    _require_closed_keys("rack", cleaned["rack"], _RACK_KEYS)
    _require_closed_keys("lab_order", cleaned["lab_order"], _LAB_ORDER_KEYS)
    _require_closed_keys("pending", cleaned["pending"], _PENDING_KEYS)
    _require_closed_keys("proposal", cleaned["proposal"], _PROPOSAL_KEYS)
    _require_closed_keys("invoice", cleaned["invoice"], _INVOICE_KEYS)
    _require_closed_keys("dispute", cleaned["dispute"], _DISPUTE_KEYS)
    _require_closed_keys("credit", cleaned["credit"], _CREDIT_KEYS)
    _require_closed_keys("payment", cleaned["payment"], _PAYMENT_KEYS)

    for group, expected_keys, exact_len in (
        ("schedule", _SCHEDULE_KEYS, 2),
        ("assays", _ASSAY_KEYS, 2),
        ("grants", _GRANT_KEYS, 2),
        ("loads", _LOAD_KEYS, 2),
        ("receipts", _RECEIPT_KEYS, 2),
        ("positions", _POSITION_KEYS, 3),
    ):
        rows = cleaned[group]
        if not isinstance(rows, list) or len(rows) != exact_len:
            raise ValueError(f"{group} must be a list of length {exact_len}")
        for idx, row in enumerate(rows):
            _require_closed_keys(f"{group}[{idx}]", row, expected_keys)

    allocs = cleaned["invoice"]["allocations"]
    if not isinstance(allocs, list) or not allocs:
        raise ValueError("invoice.allocations must be a non-empty list")
    for idx, row in enumerate(allocs):
        _require_closed_keys(f"invoice.allocations[{idx}]", row, _ALLOC_KEYS)

    postings = cleaned["postings"]
    if not isinstance(postings, list) or not postings:
        raise ValueError("postings must be a non-empty list")
    for idx, row in enumerate(postings):
        _require_closed_keys(f"postings[{idx}]", row, _POSTING_KEYS)

    return cleaned


def _check_ulsd_assay_specs(assay: Mapping[str, Any], cloud_limit_mc: int) -> None:
    aid = assay.get("id", "?")
    _require_strict_int(
        f"{aid}.sulfur_micro_ppmw",
        assay.get("sulfur_micro_ppmw"),
        min_value=0,
        max_value=ULSD_MAX_SULFUR_MICRO_PPMW,
    )
    _require_strict_int(f"{aid}.flash_mc", assay.get("flash_mc"), min_value=ULSD_MIN_FLASH_MC)
    _require_strict_int(f"{aid}.cetane_milli", assay.get("cetane_milli"), min_value=ULSD_MIN_CETANE_MILLI)
    _require_strict_int(f"{aid}.cloud_mc", assay.get("cloud_mc"), max_value=cloud_limit_mc)
    index_milli = _require_strict_int(f"{aid}.index_milli", assay.get("index_milli"), min_value=0)
    aromatics_milli_pct = _require_strict_int(
        f"{aid}.aromatics_milli_pct",
        assay.get("aromatics_milli_pct"),
        min_value=0,
        max_value=ULSD_MAX_AROMATICS_MILLI_PCT,
    )
    _demand(
        index_milli >= ULSD_MIN_CETANE_INDEX_MILLI
        or aromatics_milli_pct <= ULSD_MAX_AROMATICS_WITHOUT_INDEX_MILLI_PCT,
        f"cetane index / aromatics rule violated on {aid}",
    )
    untreated = assay.get("untreated_lco")
    _demand(isinstance(untreated, bool) and untreated is False, f"untreated_lco violation on {aid}")
    _demand(
        _require_exact_non_empty_str(f"{aid}.resolution", assay.get("resolution")) == EXPECTED_ASSAY_RESOLUTION,
        f"assay resolution mismatch on {aid}",
    )
    _demand(
        _require_exact_non_empty_str(f"{aid}.method", assay.get("method")) == EXPECTED_ASSAY_METHOD,
        f"assay method mismatch on {aid}",
    )


def _verify_quality_and_identity_raw(source: Mapping[str, Any]) -> None:
    scope = source["scope"]
    units_ok, unit_reasons = check_unit_scope(scope)
    _demand(units_ok, ",".join(unit_reasons) or "invalid scope")
    for field in SCOPE_FIELDS:
        _require_exact_non_empty_str(f"scope.{field}", scope.get(field))
    _demand(scope["classification"] == CLASSIFICATION, "classification must be SCENARIO_ASSUMPTION")
    _demand(scope["commodity"] == "ULSD", "scope.commodity must be ULSD")
    _demand(scope["customer"].strip().upper() not in FORBIDDEN_COLLISION_CUSTOMERS, "customer collision with CUST-07")
    _demand(scope["order"] == _require_exact_non_empty_str("contract.id", source["contract"]["id"]), "scope.order must match contract.id")
    _demand(scope["site"] == _require_exact_non_empty_str("contract.seller", source["contract"]["seller"]), "scope.site must match contract.seller")
    _demand(_require_exact_non_empty_str("contract.title", source["contract"]["title"]) == EXPECTED_CONTRACT_TITLE, "contract identity or status invalid")
    penalty = _require_strict_int(
        "contract.shortfall_penalty_cents_bbl",
        source["contract"]["shortfall_penalty_cents_bbl"],
        min_value=0,
    )
    _demand(penalty == SHORTFALL_PENALTY_CENTS_BBL, "contract.shortfall_penalty_cents_bbl mismatch")

    period = scope["period"]
    _demand(bool(_PERIOD_YM_RE.fullmatch(period)), "scope.period must be exact YYYY-MM")
    _demand(period not in FORBIDDEN_COLLISION_PERIODS, "period collision with 2026-09 or 2025-12")
    _demand(scope["branch"].strip().lower() not in FORBIDDEN_COLLISION_BRANCHES, "branch collision with M12 or Scenario B")

    # Source state invariants required by PPC-J29-Hardening-Spec.
    _demand(source["proposal"]["status"] == "proposed", "proposal.status must be 'proposed'")
    _demand(isinstance(source["proposal"]["conditional"], bool) and source["proposal"]["conditional"] is True, "proposal.conditional must be True")
    _demand(source["pending"]["status"] == "pending", "pending.status must be 'pending'")
    _demand(source["lab_order"]["request"] == "confirmatory", "lab_order.request must be 'confirmatory'")
    _demand(source["dispute"]["reason"] == "price", "dispute.reason must be 'price'")

    # Bind every event timestamp strictly to scope.period (America/Chicago).
    period_checks: list[tuple[str, Any]] = []
    for key in ("contract", "rack", "lab_order", "pending", "proposal", "invoice", "dispute", "credit", "payment"):
        row = source[key]
        rid = row["id"]
        for ts_field in ("at", "recorded", "delivered"):
            period_checks.append((f"{rid}.{ts_field}", row[ts_field]))
    period_checks.extend([
        ("contract.due", source["contract"]["due"]),
        ("lab_order.due", source["lab_order"]["due"]),
        ("proposal.retry", source["proposal"]["retry"]),
        ("credit.effective", source["credit"]["effective"]),
    ])
    for group in ("assays", "schedule", "grants", "loads", "receipts", "positions"):
        extra_ts = {
            "grants": ("valid_from", "valid_until"),
            "loads": ("start",),
            "schedule": ("first_slot", "second_slot"),
            "assays": ("sampled", "expected"),
        }.get(group, ())
        for row in source[group]:
            rid = row["id"]
            for ts_field in ("at", "recorded", "delivered", *extra_ts):
                period_checks.append((f"{rid}.{ts_field}", row[ts_field]))
    for ts_name, ts_val in period_checks:
        ts_dt = _parse_chicago_iso(ts_val, ts_name)
        _demand(ts_dt.strftime("%Y-%m") == period, f"{ts_name} month must match scope.period ({period})")

    rack = source["rack"]
    expected_lot = _require_exact_non_empty_str("rack.lot", rack["lot"])
    _demand(expected_lot.strip().upper() not in FORBIDDEN_COLLISION_LOTS, "lot collision with LOT-44")
    _demand(_require_exact_non_empty_str("lab_order.lot", source["lab_order"]["lot"]) == expected_lot, "lab_order lot mismatch")
    cloud_limit_mc = _require_strict_int("rack.cloud_limit_mc", rack["cloud_limit_mc"])
    for assay in source["assays"]:
        aid = assay["id"]
        _demand(_require_exact_non_empty_str(f"{aid}.lot", assay["lot"]) == expected_lot, f"assay lot mismatch on {aid}")
        _check_ulsd_assay_specs(assay, cloud_limit_mc)

    for grant in source["grants"]:
        gid = grant["id"]
        _demand(_require_exact_non_empty_str(f"{gid}.lot", grant["lot"]) == expected_lot, f"grant lot mismatch on {gid}")
        _demand(_require_exact_non_empty_str(f"{gid}.authority", grant["authority"]) == "laboratory-release", f"grant authority mismatch on {gid}")

    loads = source["loads"]
    _demand(len(loads) == 2, "expected exactly 2 loads for split delivery")
    seen_trucks: set[str] = set()
    for idx, load in enumerate(loads):
        lid = _require_exact_non_empty_str(f"loads[{idx}].id", load["id"])
        _demand(_require_strict_int(f"{lid}.slot", load["slot"], min_value=1) == idx + 1, f"invalid slot sequence on {lid}")
        _demand(_require_exact_non_empty_str(f"{lid}.lot", load["lot"]) == expected_lot, f"load lot mismatch on {lid}")
        truck_id = _require_exact_non_empty_str(f"{lid}.truck", load["truck"])
        _demand(truck_id not in seen_trucks, f"duplicate truck id on {lid}")
        seen_trucks.add(truck_id)

    # Two-step clearance (Q9): grant[0] covers load[0] only, not load[0] + load[1].
    load0_bbl = _require_strict_int("loads[0].bbl", loads[0]["bbl"], min_value=1)
    load1_bbl = _require_strict_int("loads[1].bbl", loads[1]["bbl"], min_value=1)
    grant0_cap = _require_strict_int("grants[0].cumulative_bbl", source["grants"][0]["cumulative_bbl"], min_value=1)
    _demand(
        load0_bbl <= grant0_cap < load0_bbl + load1_bbl,
        "two-step clearance violated: grant[0].cumulative_bbl must satisfy load[0].bbl <= cap < load[0].bbl + load[1].bbl",
    )

    for sched in source["schedule"]:
        sid = _require_exact_non_empty_str("schedule.id", sched["id"])
        _demand(_require_exact_non_empty_str(f"{sid}.state", sched["state"]) == "issued", f"schedule state not issued on {sid}")
        _demand(_require_exact_non_empty_str(f"{sid}.authority", sched["authority"]) == EXPECTED_SCHEDULE_AUTHORITY, f"schedule authority mismatch on {sid}")
        _demand(sched["requires_clearance"] is True, f"schedule requires_clearance must be True on {sid}")
        _demand(
            _require_strict_int(f"{sid}.first_bbl", sched["first_bbl"], min_value=1) == load0_bbl
            and _require_strict_int(f"{sid}.second_bbl", sched["second_bbl"], min_value=1) == load1_bbl,
            f"schedule quantities mismatch loads on {sid}",
        )

    expected_customer = scope["customer"]
    for receipt in source["receipts"]:
        rid = receipt["id"]
        _demand(_require_exact_non_empty_str(f"{rid}.status", receipt["status"]) == "accepted", f"receipt not accepted on {rid}")
        _demand(_require_exact_non_empty_str(f"{rid}.customer", receipt["customer"]) == expected_customer, f"receipt customer mismatch on {rid}")
    _demand(_require_exact_non_empty_str("invoice.customer", source["invoice"]["customer"]) == expected_customer, "invoice customer mismatch")
    _demand(_require_exact_non_empty_str("payment.customer", source["payment"]["customer"]) == expected_customer, "payment customer mismatch")


def _verify_causality_raw(source: Mapping[str, Any]) -> None:
    order, rack = source["contract"], source["rack"]
    request, notice, proposal = source["lab_order"], source["pending"], source["proposal"]
    bill, dispute, credit, payment = source["invoice"], source["dispute"], source["credit"], source["payment"]
    first, revised = source["schedule"]
    grant1, grant2 = source["grants"]
    issued, amended, paid = source["positions"]
    events = [
        order, rack, request, notice, proposal, bill, dispute, credit, payment,
        first, revised, grant1, grant2, issued, amended, paid,
        *source["assays"], *source["loads"], *source["receipts"],
    ]
    event_ids = [_require_exact_non_empty_str(f"event[{idx}].id", row["id"]) for idx, row in enumerate(events)]
    _demand(len(set(event_ids)) == len(event_ids), "unique sources")
    for row in events:
        at = _parse_chicago_iso(row["at"], f"{row['id']}.at")
        rec = _parse_chicago_iso(row["recorded"], f"{row['id']}.recorded")
        dlv = _parse_chicago_iso(row["delivered"], f"{row['id']}.delivered")
        _demand(at <= rec <= dlv, "source clocks")

    def link(parent: Mapping[str, Any], action: Mapping[str, Any], field: str | None = None, when: str = "at") -> None:
        if field is not None:
            _demand(action[field] == parent["id"], f"wrong {field} on {action['id']}")
        _demand(_parse_chicago_iso(parent["delivered"]) <= _parse_chicago_iso(action[when]), f"{parent['id']} before {action['id']}")

    link(rack, source["loads"][0], when="start")
    _demand(_parse_chicago_iso(request["delivered"]) <= _parse_chicago_iso(request["due"]), "LAB-REQ received after due time")
    link(request, notice, "request_id")
    link(request, source["assays"][1], when="sampled")
    link(notice, proposal, "notice")
    link(first, proposal, "prior")
    link(first, revised, "replaces")
    link(proposal, revised)
    link(source["loads"][0], revised)
    link(grant1, grant2, "replaces")
    _demand(first["replaces"] is None and grant1["replaces"] is None, "original authority")
    _demand(_parse_chicago_iso(grant1["valid_until"]) == _parse_chicago_iso(grant2["valid_from"]), "grant handoff")
    _demand(proposal["retry"] == revised["second_slot"], "proposed slot")
    _demand(request["due"] == source["assays"][1]["expected"], "lab deadline")
    _demand(_parse_chicago_iso(request["due"]) <= _parse_chicago_iso(notice["at"]), "premature pending notice")
    for row in (first, revised, proposal, grant1, grant2, bill, *source["loads"], *source["receipts"]):
        link(order, row, "order")
    for parent, action, field in (
        (bill, dispute, "invoice"),
        (bill, credit, "invoice"),
        (dispute, credit, "dispute"),
        (bill, payment, "invoice"),
        (credit, payment, "credit"),
        (issued, amended, "previous"),
        (amended, paid, "previous"),
    ):
        link(parent, action, field)
    _demand(issued["previous"] is None, "original position")
    for receipt in source["receipts"]:
        _demand(_parse_chicago_iso(receipt["delivered"]) < _parse_chicago_iso(bill["at"]), "receipt before invoice")
    for before, after in (
        (bill, issued), (issued, dispute), (dispute, credit),
        (credit, amended), (amended, payment), (payment, paid),
    ):
        _demand(_parse_chicago_iso(before["delivered"]) < _parse_chicago_iso(after["at"]), f"{before['id']} before {after['id']}")
    for sample, grant, plan, load, receipt in zip(
        source["assays"], source["grants"], source["schedule"], source["loads"], source["receipts"], strict=True
    ):
        link(rack, sample, when="sampled")
        taken = _parse_chicago_iso(sample["sampled"])
        _demand(taken <= _parse_chicago_iso(sample["at"]), f"{sample['id']} sample after result")
        _demand(taken <= _parse_chicago_iso(sample["expected"]), f"{sample['id']} sample after expected time")
        link(sample, grant, "sample")
        link(grant, load, "grant", "start")
        link(plan, load, "schedule", "start")
        link(load, receipt, "load")
        _demand(
            _parse_chicago_iso(grant["at"])
            <= _parse_chicago_iso(grant["valid_from"])
            <= _parse_chicago_iso(load["start"])
            < _parse_chicago_iso(load["at"])
            <= _parse_chicago_iso(grant["valid_until"]),
            "whole loading interval",
        )

    load1, load2 = source["loads"]
    receipt1, receipt2 = source["receipts"]
    _demand(
        first["first_slot"] == revised["first_slot"] == load1["start"]
        and load2["start"] == revised["second_slot"]
        and _parse_chicago_iso(revised["delivered"]) < _parse_chicago_iso(first["second_slot"]) < _parse_chicago_iso(load2["start"]),
        "slot succession",
    )
    _demand(
        _parse_chicago_iso(request["due"]) < _parse_chicago_iso(revised["at"])
        and _parse_chicago_iso(grant1["valid_from"]) <= _parse_chicago_iso(first["second_slot"]) < _parse_chicago_iso(grant1["valid_until"])
        and _parse_chicago_iso(first["second_slot"]) < _parse_chicago_iso(source["assays"][1]["at"]),
        "pending at original slot",
    )
    _demand(_parse_chicago_iso(receipt1["at"]) <= _parse_chicago_iso(order["due"]) < _parse_chicago_iso(receipt2["at"]), "missed delivery")
    _demand(_parse_chicago_iso(bill["at"]) <= _parse_chicago_iso(credit["effective"]) <= _parse_chicago_iso(credit["at"]), "credit date")


def parse_j29_source(payload: Any) -> J29Source:
    """Parse and validate a raw J29 payload once into a deeply immutable J29Source."""
    cleaned = _check_closed_schema(payload)
    _verify_quality_and_identity_raw(cleaned)
    _verify_causality_raw(cleaned)
    for idx, pos in enumerate(cleaned["positions"]):
        _require_exact_non_empty_str(f"positions[{idx}].id", pos["id"])
    for idx, posting in enumerate(cleaned["postings"]):
        for field in ("source", "debit", "credit"):
            _require_exact_non_empty_str(f"postings[{idx}].{field}", posting[field])
    return J29Source(_data=_freeze(cleaned))


def verify_j29_quality_and_identity(source: J29Source) -> None:
    """Verify quality and identity on a validated J29Source (rejects raw dicts)."""
    _verify_quality_and_identity_raw(require_j29_source(source)._data)


def verify_j29_causality(source: J29Source) -> None:
    """Verify event uniqueness, Chicago clocks, and causal links on a validated J29Source."""
    _verify_causality_raw(require_j29_source(source)._data)


def build_j29_delivery_source() -> dict[str, Any]:
    """Build one deterministic, synthetic June 2026 split ULSD delivery record."""
    mass_rate = _mass_rate_kg_per_bbl(SPECIFIC_GRAVITY_PPM)
    exact_load_mass = _exact_decimal_from_fraction(LOAD_BBL * mass_rate)
    if exact_load_mass != LOAD_MASS_KG_EXACT:
        raise AssertionError("Exact mass constant drift detected")

    load_cost_cents = LOAD_BBL * COST_CENTS_BBL
    load_invoiced_cents = LOAD_BBL * INVOICED_CENTS_BBL
    gross_cents = ORDER_BBL * INVOICED_CENTS_BBL
    net_cents = ORDER_BBL * AGREED_CENTS_BBL
    credit_cents = gross_cents - net_cents
    total_cost_cents = ORDER_BBL * COST_CENTS_BBL
    transport_1_cents = FREIGHT_LOAD_1_CENTS + WAITING_LOAD_1_CENTS
    transport_2_cents = FREIGHT_LOAD_2_CENTS + WAITING_LOAD_2_CENTS
    total_transport_cents = transport_1_cents + transport_2_cents
    planned_freight_cents = FREIGHT_LOAD_1_CENTS + FREIGHT_LOAD_2_CENTS

    def sample(key: str, sampled: str, expected: str, result: str, sulfur: int) -> dict[str, Any]:
        return _event(
            key, result, lag=2, lot=LOT_ID, sampled=_stamp(sampled), expected=_stamp(expected),
            sulfur_micro_ppmw=sulfur, flash_mc=61_800, cetane_milli=48_600, index_milli=45_600,
            aromatics_milli_pct=28_000, cloud_mc=-8_000, untreated_lco=False,
            method=EXPECTED_ASSAY_METHOD, resolution=EXPECTED_ASSAY_RESOLUTION,
        )

    def grant(key: str, at: str, end: str, result: str, cap_bbl: int, previous: str | None = None) -> dict[str, Any]:
        return _event(
            key, at, lot=LOT_ID, order=ORDER_ID, sample=result, replaces=previous,
            authority="laboratory-release", valid_from=_stamp(at), valid_until=_stamp(end),
            cumulative_bbl=cap_bbl,
        )

    def schedule_item(key: str, hm: str, second_slot: str, previous: str | None = None) -> dict[str, Any]:
        return _event(
            key, hm, order=ORDER_ID, replaces=previous, authority="rack-scheduler", state="issued",
            first_bbl=LOAD_BBL, second_bbl=LOAD_BBL, first_slot=_stamp("08:30"),
            second_slot=_stamp(second_slot), requires_clearance=True,
        )

    def load_row(n: int, start: str, finish: str, remaining_bbl: int) -> dict[str, Any]:
        return _event(
            f"LOAD-2901-{n}", finish, order=ORDER_ID, lot=LOT_ID, truck=f"TRUCK-{290 + n}", slot=n,
            capacity_bbl=TRUCK_CAPACITY_BBL, payload_kg=TRUCK_PAYLOAD_KG, start=_stamp(start),
            schedule=f"PLAN-2901-{n}", grant=f"GRANT-2901-{n}", bbl=LOAD_BBL,
            remaining_bbl=remaining_bbl, loaded_mass_kg=exact_load_mass,
        )

    def receipt_row(n: int, accepted: str, freight_cents: int, waiting_cents: int) -> dict[str, Any]:
        return _event(
            f"POD-2901-{n}", accepted, load=f"LOAD-2901-{n}", order=ORDER_ID, customer=CUSTOMER_ID,
            bbl=LOAD_BBL, accepted_mass_kg=exact_load_mass, freight_cents=freight_cents,
            waiting_cents=waiting_cents, status="accepted",
        )

    def position(n: int, day: int, revision: str, revenue_cents: int, receivable_cents: int, cash_cents: int) -> dict[str, Any]:
        return _event(
            f"BOOK-2901-{n}", "17:00", day, revision=revision,
            previous=None if n == 1 else f"BOOK-2901-{n - 1}",
            revenue_cents=revenue_cents, cost_cents=total_cost_cents, freight_cents=total_transport_cents,
            receivable_cents=receivable_cents, cash_cents=cash_cents,
            contribution_cents=revenue_cents - total_cost_cents - total_transport_cents,
        )

    postings = [
        {"source": src, "debit": dr, "credit": cr, "cents": cents}
        for src, dr, cr, cents in (
            ("POD-2901-1", "cost", "inventory", load_cost_cents),
            ("POD-2901-1", "freight", "payable", transport_1_cents),
            ("POD-2901-2", "cost", "inventory", load_cost_cents),
            ("POD-2901-2", "freight", "payable", transport_2_cents),
            ("INV-2901", "receivable", "sales", gross_cents),
            ("CM-2901", "sales", "receivable", credit_cents),
            ("PAY-2901", "cash", "receivable", net_cents),
        )
    ]

    return {
        "scope": {
            "contract": CONTRACT_ID, "classification": CLASSIFICATION, "world": WORLD_ID,
            "site": SITE_ID, "branch": BRANCH_ID, "period": PERIOD_YM, "purpose": PURPOSE_TAG,
            "order": ORDER_ID, "commodity": "ULSD", "terminal": TERMINAL_ID,
            "customer": CUSTOMER_ID, "basis": REQUIRED_BASIS, "currency": REQUIRED_CURRENCY,
        },
        "contract": _event(
            ORDER_ID, "15:30", 14, due=_stamp("11:30"), bbl=ORDER_BBL,
            agreed_cents_bbl=AGREED_CENTS_BBL, cost_cents_bbl=COST_CENTS_BBL,
            planned_freight_cents=planned_freight_cents,
            shortfall_penalty_cents_bbl=SHORTFALL_PENALTY_CENTS_BBL,
            title="accepted", seller=SITE_ID,
        ),
        "rack": _event(
            "RACK-OPEN-2901", "06:00", lot=LOT_ID, opening_bbl=OPENING_BBL, min_bbl=HEEL_BBL,
            max_bbl=MAX_TANK_BBL, max_bbl_hour=MAX_BBL_HOUR, min_transit_minutes=MIN_TRANSIT_MINUTES,
            specific_gravity_ppm=SPECIFIC_GRAVITY_PPM, cloud_limit_mc=-5_000,
        ),
        "schedule": [
            schedule_item("PLAN-2901-1", "06:30", "09:15"),
            schedule_item("PLAN-2901-2", "09:10", "11:00", "PLAN-2901-1"),
        ],
        "lab_order": _event("LAB-REQ-2901", "06:38", lot=LOT_ID, due=_stamp("09:00"), request="confirmatory"),
        "pending": _event("PENDING-2901", "09:02", request_id="LAB-REQ-2901", status="pending"),
        "proposal": _event(
            "RETRY-2901", "09:06", order=ORDER_ID, status="proposed", prior="PLAN-2901-1",
            notice="PENDING-2901", retry=_stamp("11:00"), conditional=True,
        ),
        "assays": [
            sample("LAB-2901-1", "07:00", "08:05", "08:02", 12_105_000),
            sample("LAB-2901-2", "08:25", "09:00", "10:38", 12_137_000),
        ],
        "grants": [
            grant("GRANT-2901-1", "08:15", "10:45", "LAB-2901-1", 220),
            grant("GRANT-2901-2", "10:45", "18:00", "LAB-2901-2", ORDER_BBL, "GRANT-2901-1"),
        ],
        "loads": [
            load_row(1, "08:30", "09:00", OPENING_BBL - LOAD_BBL),
            load_row(2, "11:00", "11:30", OPENING_BBL - ORDER_BBL),
        ],
        "receipts": [
            receipt_row(1, "10:00", FREIGHT_LOAD_1_CENTS, WAITING_LOAD_1_CENTS),
            receipt_row(2, "12:30", FREIGHT_LOAD_2_CENTS, WAITING_LOAD_2_CENTS),
        ],
        "invoice": _event(
            "INV-2901", "14:00", customer=CUSTOMER_ID, order=ORDER_ID,
            price_cents_bbl=INVOICED_CENTS_BBL, total_cents=gross_cents,
            allocations=[
                {"receipt": f"POD-2901-{n}", "bbl": LOAD_BBL, "cost_cents": load_cost_cents, "revenue_cents": load_invoiced_cents}
                for n in (1, 2)
            ],
        ),
        "dispute": _event("DISP-2901", "08:20", 16, invoice="INV-2901", reason="price", contested_cents=credit_cents),
        "credit": _event("CM-2901", "10:00", 17, dispute="DISP-2901", invoice="INV-2901", amount_cents=credit_cents, effective=_stamp("14:00")),
        "payment": _event("PAY-2901", "13:10", 21, invoice="INV-2901", credit="CM-2901", customer=CUSTOMER_ID, amount_cents=net_cents),
        "postings": postings,
        "positions": [
            position(1, 15, "issued", gross_cents, gross_cents, 0),
            position(2, 17, "corrected", net_cents, net_cents, 0),
            position(3, 21, "paid", net_cents, 0, net_cents),
        ],
    }


def _build_j29_short_delivery_source(second_load_bbl: int = 120) -> dict[str, Any]:
    """Build a deterministic short-delivery variant of J29 (default 200 + 120 = 320 of 400 bbl)."""
    short_bbl = _require_strict_int("second_load_bbl", second_load_bbl, min_value=1, max_value=ORDER_BBL - LOAD_BBL)
    source = copy.deepcopy(build_j29_delivery_source())
    mass_rate = _mass_rate_kg_per_bbl(SPECIFIC_GRAVITY_PPM)
    short_mass = _exact_decimal_from_fraction(short_bbl * mass_rate)
    contract_bbl = source["contract"]["bbl"]
    planned_freight = source["contract"]["planned_freight_cents"]
    short_freight = (planned_freight * short_bbl) // contract_bbl
    if short_freight * contract_bbl != planned_freight * short_bbl:
        raise ValueError("second_load_bbl must yield exact proportional integer-cent base freight")
    short_cost = short_bbl * COST_CENTS_BBL
    short_invoiced = short_bbl * INVOICED_CENTS_BBL

    source["scope"]["branch"] = SHORT_BRANCH_ID
    source["schedule"][0]["id"] = "PLAN-2901-S1"
    source["schedule"][0]["second_bbl"] = short_bbl
    source["schedule"][1]["id"] = "PLAN-2901-S2"
    source["schedule"][1]["replaces"] = "PLAN-2901-S1"
    source["schedule"][1]["second_bbl"] = short_bbl
    source["proposal"]["id"] = "PROP-2901-S"
    source["proposal"]["prior"] = "PLAN-2901-S1"
    source["grants"][0]["id"] = "GRANT-2901-S1"
    # Guard Q9 two-step clearance when second_load_bbl <= 20.
    source["grants"][0]["cumulative_bbl"] = min(220, LOAD_BBL + short_bbl - 1)
    source["grants"][1]["id"] = "GRANT-2901-S2"
    source["grants"][1]["replaces"] = "GRANT-2901-S1"
    source["loads"][0]["id"] = "LOAD-2901-S1"
    source["loads"][0]["schedule"] = "PLAN-2901-S1"
    source["loads"][0]["grant"] = "GRANT-2901-S1"
    source["loads"][1]["id"] = "LOAD-2901-S2"
    source["loads"][1]["schedule"] = "PLAN-2901-S2"
    source["loads"][1]["grant"] = "GRANT-2901-S2"
    source["loads"][1]["bbl"] = short_bbl
    source["loads"][1]["remaining_bbl"] = OPENING_BBL - LOAD_BBL - short_bbl
    source["loads"][1]["loaded_mass_kg"] = short_mass
    source["receipts"][0]["id"] = "POD-2901-S1"
    source["receipts"][0]["load"] = "LOAD-2901-S1"
    source["receipts"][1]["id"] = "POD-2901-S2"
    source["receipts"][1]["load"] = "LOAD-2901-S2"
    source["receipts"][1]["bbl"] = short_bbl
    source["receipts"][1]["accepted_mass_kg"] = short_mass
    source["receipts"][1]["freight_cents"] = short_freight
    source["invoice"]["id"] = "INV-2901-S"
    source["invoice"]["allocations"][0]["receipt"] = "POD-2901-S1"
    source["invoice"]["allocations"][1]["receipt"] = "POD-2901-S2"
    source["invoice"]["allocations"][1]["bbl"] = short_bbl
    source["invoice"]["allocations"][1]["cost_cents"] = short_cost
    source["invoice"]["allocations"][1]["revenue_cents"] = short_invoiced
    total_delivered_bbl = LOAD_BBL + short_bbl
    gross_cents = total_delivered_bbl * INVOICED_CENTS_BBL
    net_cents = total_delivered_bbl * AGREED_CENTS_BBL
    credit_cents = gross_cents - net_cents
    source["invoice"]["total_cents"] = gross_cents
    source["dispute"]["id"] = "DISP-2901-S"
    source["dispute"]["invoice"] = "INV-2901-S"
    source["dispute"]["contested_cents"] = credit_cents
    source["credit"]["id"] = "CM-2901-S"
    source["credit"]["dispute"] = "DISP-2901-S"
    source["credit"]["invoice"] = "INV-2901-S"
    source["credit"]["amount_cents"] = credit_cents
    source["payment"]["id"] = "PAY-2901-S"
    source["payment"]["invoice"] = "INV-2901-S"
    source["payment"]["credit"] = "CM-2901-S"
    source["payment"]["amount_cents"] = net_cents
    source["positions"][0]["id"] = "POS-2901-S1"
    source["positions"][1]["id"] = "POS-2901-S2"
    source["positions"][1]["previous"] = "POS-2901-S1"
    source["positions"][2]["id"] = "POS-2901-S3"
    source["positions"][2]["previous"] = "POS-2901-S2"
    source["postings"] = [
        {"source": src, "debit": dr, "credit": cr, "cents": cents}
        for src, dr, cr, cents in (
            ("POD-2901-S1", "cost", "inventory", LOAD_BBL * COST_CENTS_BBL),
            ("POD-2901-S1", "freight", "payable", FREIGHT_LOAD_1_CENTS + WAITING_LOAD_1_CENTS),
            ("POD-2901-S2", "cost", "inventory", short_cost),
            ("POD-2901-S2", "freight", "payable", short_freight + WAITING_LOAD_2_CENTS),
            ("INV-2901-S", "receivable", "sales", gross_cents),
            ("CM-2901-S", "sales", "receivable", credit_cents),
            ("PAY-2901-S", "cash", "receivable", net_cents),
        )
    ]
    total_cost_cents = LOAD_BBL * COST_CENTS_BBL + short_cost
    total_transport_cents = FREIGHT_LOAD_1_CENTS + WAITING_LOAD_1_CENTS + short_freight + WAITING_LOAD_2_CENTS
    for pos, revenue_cents, receivable_cents, cash_cents in zip(
        source["positions"],
        (gross_cents, net_cents, net_cents),
        (gross_cents, net_cents, 0),
        (0, 0, net_cents),
        strict=True,
    ):
        pos["revenue_cents"] = revenue_cents
        pos["cost_cents"] = total_cost_cents
        pos["freight_cents"] = total_transport_cents
        pos["receivable_cents"] = receivable_cents
        pos["cash_cents"] = cash_cents
        pos["contribution_cents"] = revenue_cents - total_cost_cents - total_transport_cents
    return source


def check_unit_scope(scope: Any) -> tuple[bool, tuple[str, ...]]:
    """Verify exact standard-barrel basis and integer US-cent currency without mutation."""
    reasons: list[str] = []
    if not isinstance(scope, Mapping):
        return False, ("SCOPE_NOT_DICT",)
    basis = scope.get("basis")
    if not isinstance(basis, str) or basis != REQUIRED_BASIS:
        reasons.append("INVALID_BASIS")
    currency = scope.get("currency")
    if not isinstance(currency, str) or currency != REQUIRED_CURRENCY:
        reasons.append("INVALID_CURRENCY")
    if reasons:
        return False, tuple(reasons)
    return True, ()


def check_cumulative_release_draw(
    opening_bbl: int,
    heel_bbl: int,
    stock_bbl: int,
    used_bbl: int,
    old_cap_bbl: int,
    new_cap_bbl: int,
    request_bbl: int,
) -> tuple[bool, int, int, int]:
    """Validate one whole-barrel draw under a cumulative grant and replacement."""
    opening = _require_strict_int("opening_bbl", opening_bbl, min_value=0)
    heel = _require_strict_int("heel_bbl", heel_bbl, min_value=0)
    stock = _require_strict_int("stock_bbl", stock_bbl, min_value=heel)
    used = _require_strict_int("used_bbl", used_bbl, min_value=0)
    old_cap = _require_strict_int("old_cap_bbl", old_cap_bbl, min_value=used)
    new_cap = _require_strict_int("new_cap_bbl", new_cap_bbl, min_value=old_cap, max_value=opening)
    request = _require_strict_int("request_bbl", request_bbl, min_value=1)
    if stock + used != opening:
        raise ValueError("stock_bbl + used_bbl must equal opening_bbl")
    stock_headroom = stock - heel
    cap_headroom = new_cap - used
    headroom = stock_headroom if stock_headroom < cap_headroom else cap_headroom
    allowed = request <= headroom
    moved = request if allowed else 0
    return allowed, stock - moved, used + moved, new_cap - (used + moved)


def reconcile_split_delivery_cents(
    qty_a_bbl: int,
    qty_b_bbl: int,
    agreed_cents_bbl: int,
    invoiced_cents_bbl: int,
    cost_cents_bbl: int,
    freight_a_cents: int,
    waiting_a_cents: int,
    freight_b_cents: int,
    waiting_b_cents: int,
    replacement_qty_bbl: int = 0,
    replacement_extra_cents_bbl: int = 0,
) -> dict[str, int]:
    """Reconcile a two-load split delivery in exact integer cents, each cost once."""
    qa = _require_strict_int("qty_a_bbl", qty_a_bbl, min_value=0)
    qb = _require_strict_int("qty_b_bbl", qty_b_bbl, min_value=0)
    agreed = _require_strict_int("agreed_cents_bbl", agreed_cents_bbl, min_value=0)
    invoiced = _require_strict_int("invoiced_cents_bbl", invoiced_cents_bbl, min_value=agreed)
    cost_rate = _require_strict_int("cost_cents_bbl", cost_cents_bbl, min_value=0)
    fa = _require_strict_int("freight_a_cents", freight_a_cents, min_value=0)
    wa = _require_strict_int("waiting_a_cents", waiting_a_cents, min_value=0)
    fb = _require_strict_int("freight_b_cents", freight_b_cents, min_value=0)
    wb = _require_strict_int("waiting_b_cents", waiting_b_cents, min_value=0)
    rep_qty = _require_strict_int("replacement_qty_bbl", replacement_qty_bbl, min_value=0, max_value=qa + qb)
    rep_extra = _require_strict_int("replacement_extra_cents_bbl", replacement_extra_cents_bbl, min_value=0)

    total_qty = _safe_add_int("total_qty_bbl", qa, qb)
    gross_revenue = _safe_mul_int("gross_revenue_cents", total_qty, invoiced)
    net_revenue = _safe_mul_int("net_revenue_cents", total_qty, agreed)
    credit_cents = _safe_add_int("credit_cents", gross_revenue, -net_revenue)
    cost_cents = _safe_mul_int("cost_cents", total_qty, cost_rate)
    transport_total = _safe_add_int(
        "transport_total_cents",
        _safe_add_int("transport_a_cents", fa, wa),
        _safe_add_int("transport_b_cents", fb, wb),
    )
    waiting_total = _safe_add_int("waiting_total_cents", wa, wb)
    freight_base_total = _safe_add_int("freight_base_total_cents", fa, fb)
    replacement_extra = _safe_mul_int("replacement_extra_cents", rep_qty, rep_extra)

    issued_contribution = _safe_add_int(
        "issued_contribution_cents",
        _safe_add_int("issued_margin_cents", gross_revenue, -cost_cents),
        -transport_total,
    )
    corrected_contribution = _safe_add_int(
        "corrected_contribution_cents",
        _safe_add_int(
            "corrected_margin_before_replacement_cents",
            _safe_add_int("corrected_margin_cents", net_revenue, -cost_cents),
            -transport_total,
        ),
        -replacement_extra,
    )
    return {
        "total_qty_bbl": total_qty,
        "gross_revenue_cents": gross_revenue,
        "credit_cents": credit_cents,
        "net_revenue_cents": net_revenue,
        "cost_cents": cost_cents,
        "freight_base_cents": freight_base_total,
        "waiting_cents": waiting_total,
        "transport_total_cents": transport_total,
        "replacement_extra_cents": replacement_extra,
        "issued_contribution_cents": issued_contribution,
        "corrected_contribution_cents": corrected_contribution,
    }


def _reconcile_order_lines(
    lines: Sequence[Mapping[str, Any]],
    *,
    late_order_id: str | None = None,
    replacement_qty_bbl: int = 0,
    replacement_extra_cents_bbl: int = 0,
) -> dict[str, dict[str, int]]:
    results: dict[str, dict[str, int]] = {}
    for line in lines:
        if not isinstance(line, Mapping):
            raise ValueError("order line must be a mapping")
        oid = _require_exact_non_empty_str("line.order_id", line.get("order_id"))
        if oid in results:
            raise ValueError(f"Duplicate order_id in line batch: {oid!r}")
        is_late = late_order_id is not None and oid == late_order_id
        results[oid] = reconcile_split_delivery_cents(
            line["qty_a_bbl"], line["qty_b_bbl"], line["agreed_cents_bbl"],
            line["invoiced_cents_bbl"], line["cost_cents_bbl"], line["freight_a_cents"],
            line["waiting_a_cents"], line["freight_b_cents"], line["waiting_b_cents"],
            replacement_qty_bbl=replacement_qty_bbl if is_late else 0,
            replacement_extra_cents_bbl=replacement_extra_cents_bbl if is_late else 0,
        )
    return results


def reconcile_partial_service_order(
    contract_bbl: int,
    own_delivered_bbl: int,
    replacement_qty_bbl: int,
    agreed_cents_bbl: int,
    cost_cents_bbl: int,
    freight_cents: int,
    waiting_cents: int,
    shortfall_penalty_cents_bbl: int = 0,
    replacement_extra_cents_bbl: int = 0,
) -> dict[str, Any]:
    """Reconcile partial service and optional substitute-purchase fulfillment in exact cents."""
    c_bbl = _require_strict_int("contract_bbl", contract_bbl, min_value=1)
    own_bbl = _require_strict_int("own_delivered_bbl", own_delivered_bbl, min_value=0, max_value=c_bbl)
    initial_shortfall_bbl = _safe_add_int("initial_shortfall_bbl", c_bbl, -own_bbl)
    rep_bbl = _require_strict_int("replacement_qty_bbl", replacement_qty_bbl, min_value=0, max_value=initial_shortfall_bbl)
    agreed = _require_strict_int("agreed_cents_bbl", agreed_cents_bbl, min_value=0)
    cost_rate = _require_strict_int("cost_cents_bbl", cost_cents_bbl, min_value=0)
    freight = _require_strict_int("freight_cents", freight_cents, min_value=0)
    waiting = _require_strict_int("waiting_cents", waiting_cents, min_value=0)
    penalty_rate = _require_strict_int("shortfall_penalty_cents_bbl", shortfall_penalty_cents_bbl, min_value=0)
    rep_extra_rate = _require_strict_int("replacement_extra_cents_bbl", replacement_extra_cents_bbl, min_value=0)

    fulfilled_bbl = _safe_add_int("fulfilled_qty_bbl", own_bbl, rep_bbl)
    remaining_shortfall_bbl = _safe_add_int("remaining_shortfall_bbl", c_bbl, -fulfilled_bbl)
    revenue_cents = _safe_mul_int("revenue_cents", fulfilled_bbl, agreed)
    own_cost_cents = _safe_mul_int("own_cost_cents", own_bbl, cost_rate)
    replacement_extra_cents = _safe_mul_int("replacement_extra_cents", rep_bbl, rep_extra_rate)
    replacement_base_cost_cents = _safe_mul_int("replacement_base_cost_cents", rep_bbl, cost_rate)
    cost_cents = _safe_add_int(
        "cost_cents",
        own_cost_cents,
        _safe_add_int("replacement_cost_cents", replacement_base_cost_cents, replacement_extra_cents),
    )
    transport_total_cents = _safe_add_int("transport_total_cents", freight, waiting)
    shortfall_penalty_cents = _safe_mul_int("shortfall_penalty_cents", remaining_shortfall_bbl, penalty_rate)
    contribution_cents = _safe_add_int(
        "contribution_cents",
        _safe_add_int(
            "margin_after_transport_cents",
            _safe_add_int("gross_margin_cents", revenue_cents, -cost_cents),
            -transport_total_cents,
        ),
        -shortfall_penalty_cents,
    )
    return {
        "contract_bbl": c_bbl,
        "own_delivered_bbl": own_bbl,
        "initial_shortfall_bbl": initial_shortfall_bbl,
        "replacement_qty_bbl": rep_bbl,
        "fulfilled_qty_bbl": fulfilled_bbl,
        "remaining_shortfall_bbl": remaining_shortfall_bbl,
        "service_restored": remaining_shortfall_bbl == 0,
        "revenue_cents": revenue_cents,
        "cost_cents": cost_cents,
        "freight_cents": freight,
        "waiting_cents": waiting,
        "transport_total_cents": transport_total_cents,
        "replacement_extra_cents": replacement_extra_cents,
        "shortfall_penalty_cents": shortfall_penalty_cents,
        "contribution_cents": contribution_cents,
    }


def compare_before_after_replacement(
    *,
    qty_a_bbl: int,
    qty_b_bbl: int,
    agreed_cents_bbl: int,
    invoiced_cents_bbl: int,
    cost_cents_bbl: int,
    freight_a_cents: int,
    waiting_a_cents: int,
    freight_b_cents: int,
    waiting_b_cents: int,
    replacement_qty_bbl: int,
    replacement_extra_cents_bbl: int,
    control_line: Mapping[str, Any],
    target_order_id: str = ORDER_ID,
    contract_bbl: int | None = None,
    shortfall_penalty_cents_bbl: int = 0,
) -> dict[str, Any]:
    """Compare contribution before vs after substitute purchase via per-line reconciliation."""
    if not isinstance(control_line, Mapping):
        raise ValueError("control_line must be a mapping")
    target_id = _require_exact_non_empty_str("target_order_id", target_order_id)
    control_id = _require_exact_non_empty_str("control_line.order_id", control_line.get("order_id"))
    if control_id == target_id:
        raise ValueError("control_line.order_id must differ from target_order_id")

    control_snapshot = copy.deepcopy(dict(control_line))
    independent_control = _reconcile_order_lines([control_snapshot], late_order_id=None)[control_id]
    penalty_rate = _require_strict_int("shortfall_penalty_cents_bbl", shortfall_penalty_cents_bbl, min_value=0)
    if contract_bbl is None and penalty_rate != 0:
        raise ValueError("shortfall_penalty_cents_bbl requires contract_bbl")

    if contract_bbl is not None:
        qa = _require_strict_int("qty_a_bbl", qty_a_bbl, min_value=0)
        qb = _require_strict_int("qty_b_bbl", qty_b_bbl, min_value=0)
        own_bbl = _safe_add_int("own_delivered_bbl", qa, qb)
        freight_total = _safe_add_int(
            "freight_cents",
            _require_strict_int("freight_a_cents", freight_a_cents, min_value=0),
            _require_strict_int("freight_b_cents", freight_b_cents, min_value=0),
        )
        waiting_total = _safe_add_int(
            "waiting_cents",
            _require_strict_int("waiting_a_cents", waiting_a_cents, min_value=0),
            _require_strict_int("waiting_b_cents", waiting_b_cents, min_value=0),
        )
        agreed = _require_strict_int("agreed_cents_bbl", agreed_cents_bbl, min_value=0)
        _require_strict_int("invoiced_cents_bbl", invoiced_cents_bbl, min_value=agreed)
        cost_rate = _require_strict_int("cost_cents_bbl", cost_cents_bbl, min_value=0)
        rep_extra_rate = _require_strict_int("replacement_extra_cents_bbl", replacement_extra_cents_bbl, min_value=0)
        common = dict(
            contract_bbl=contract_bbl, own_delivered_bbl=own_bbl, agreed_cents_bbl=agreed,
            cost_cents_bbl=cost_rate, freight_cents=freight_total, waiting_cents=waiting_total,
            shortfall_penalty_cents_bbl=penalty_rate, replacement_extra_cents_bbl=rep_extra_rate,
        )
        before = reconcile_partial_service_order(**common, replacement_qty_bbl=0)
        after = reconcile_partial_service_order(**common, replacement_qty_bbl=replacement_qty_bbl)
        control_before = _reconcile_order_lines([control_snapshot], late_order_id=None)[control_id]
        control_after = _reconcile_order_lines(
            [control_snapshot], late_order_id=target_id,
            replacement_qty_bbl=replacement_qty_bbl, replacement_extra_cents_bbl=rep_extra_rate,
        )[control_id]
        delta_contrib = after["contribution_cents"] - before["contribution_cents"]
        avoided_penalty = before["shortfall_penalty_cents"] - after["shortfall_penalty_cents"]
        expected_delta = _safe_mul_int(
            "expected_delta_contribution_cents",
            after["replacement_qty_bbl"],
            agreed - cost_rate - rep_extra_rate + penalty_rate,
        )
        return {
            "before": before,
            "after": after,
            "delta_fulfilled_bbl": after["fulfilled_qty_bbl"] - before["fulfilled_qty_bbl"],
            "delta_shortfall_bbl": after["remaining_shortfall_bbl"] - before["remaining_shortfall_bbl"],
            "service_restored_after": after["service_restored"],
            "delta_contribution_cents": delta_contrib,
            "premium_less_penalty_cents": after["replacement_extra_cents"] - avoided_penalty,
            "net_restoration_cost_cents": (after["revenue_cents"] - before["revenue_cents"]) - delta_contrib,
            "matches_exact_restoration_bridge": delta_contrib == expected_delta,
            "control_line_before": control_before,
            "control_line_after": control_after,
            "control_line_unchanged": control_before == control_after == independent_control,
        }

    target_line = {
        "order_id": target_id, "qty_a_bbl": qty_a_bbl, "qty_b_bbl": qty_b_bbl,
        "agreed_cents_bbl": agreed_cents_bbl, "invoiced_cents_bbl": invoiced_cents_bbl,
        "cost_cents_bbl": cost_cents_bbl, "freight_a_cents": freight_a_cents,
        "waiting_a_cents": waiting_a_cents, "freight_b_cents": freight_b_cents,
        "waiting_b_cents": waiting_b_cents,
    }
    batch = [target_line, control_snapshot]
    baseline = _reconcile_order_lines(batch, late_order_id=None)
    updated = _reconcile_order_lines(
        batch, late_order_id=target_id,
        replacement_qty_bbl=replacement_qty_bbl,
        replacement_extra_cents_bbl=replacement_extra_cents_bbl,
    )
    before, after = baseline[target_id], updated[target_id]
    control_before, control_after = baseline[control_id], updated[control_id]
    delta = after["corrected_contribution_cents"] - before["corrected_contribution_cents"]
    return {
        "before": before,
        "after": after,
        "delta_contribution_cents": delta,
        "matches_replacement_cost": delta == -after["replacement_extra_cents"],
        "control_line_before": control_before,
        "control_line_after": control_after,
        "control_line_unchanged": control_before == control_after == independent_control,
    }


def check_duplicate_charge_guard(entries: Sequence[Mapping[str, Any]]) -> bool:
    """Reject duplicate posting keys or duplicate receipt charge-type allocations."""
    if isinstance(entries, (str, bytes)) or not isinstance(entries, Sequence):
        raise ValueError("entries must be a sequence of mappings")
    seen: set[tuple[str, ...]] = set()
    for idx, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            raise ValueError(f"entries[{idx}] must be a mapping")
        if "cents" in entry:
            _require_strict_int(f"entries[{idx}].cents", entry["cents"], min_value=0)
        keys_to_check: list[tuple[str, ...]] = []
        if "source" in entry or "debit" in entry or "credit" in entry:
            keys_to_check.append((
                "posting",
                _require_exact_non_empty_str(f"entries[{idx}].source", entry.get("source")),
                _require_exact_non_empty_str(f"entries[{idx}].debit", entry.get("debit")),
                _require_exact_non_empty_str(f"entries[{idx}].credit", entry.get("credit")),
            ))
        if "receipt_id" in entry or "charge_type" in entry:
            keys_to_check.append((
                "charge",
                _require_exact_non_empty_str(f"entries[{idx}].receipt_id", entry.get("receipt_id")),
                _require_exact_non_empty_str(f"entries[{idx}].charge_type", entry.get("charge_type")),
            ))
        if not keys_to_check:
            raise ValueError(f"entries[{idx}] must specify (source, debit, credit) or (receipt_id, charge_type)")
        for key in keys_to_check:
            if key in seen:
                raise ValueError(f"Duplicate entry rejected: {key!r}")
            seen.add(key)
    return True


def check_decision_view_immutability(source: J29Source, cutoff_iso: str) -> dict[str, Any]:
    """Reconstruct the decision view strictly from events delivered before cutoff_iso.

    Requires a validated ``J29Source`` so unvalidated raw dicts cannot bypass
    source-clock and state checks.
    """
    data = require_j29_source(source)._data
    cutoff = _parse_chicago_iso(cutoff_iso, "cutoff_iso")

    def is_visible(row: Mapping[str, Any]) -> bool:
        return _parse_chicago_iso(row["delivered"], f"{row['id']}.delivered") < cutoff

    contract, receipts = data["contract"], data["receipts"]
    invoice, credit, payment = data["invoice"], data["credit"], data["payment"]
    contract_vis = is_visible(contract)
    visible_receipts = [r for r in receipts if is_visible(r)]
    inv_vis, cred_vis, pay_vis = is_visible(invoice), is_visible(credit), is_visible(payment)

    all_rows = [
        data["contract"], data["rack"], data["lab_order"], data["pending"], data["proposal"],
        data["invoice"], data["dispute"], data["credit"], data["payment"],
        *data["schedule"], *data["assays"], *data["grants"],
        *data["loads"], *data["receipts"], *data["positions"],
    ]
    visible_ids = sorted(row["id"] for row in all_rows if is_visible(row))
    visible_authorities = {
        key: _thaw(data[key])
        for key in ("contract", "rack", "lab_order", "pending", "proposal", "invoice", "dispute", "credit", "payment")
        if is_visible(data[key])
    }
    for group in ("assays", "schedule", "grants", "loads", "receipts", "positions"):
        visible_authorities[group] = [_thaw(row) for row in data[group] if is_visible(row)]

    if not contract_vis:
        snapshot: dict[str, Any] = {
            "cutoff_iso": cutoff_iso,
            "scope": _thaw(data["scope"]),
            "contract_visible": False,
            "invoice_visible": inv_vis,
            "credit_visible": cred_vis,
            "payment_visible": pay_vis,
            "visible_event_ids": tuple(visible_ids),
            "visible_authorities": visible_authorities,
            "revenue_cents": None, "cost_cents": None, "freight_base_cents": None,
            "waiting_cents": None, "transport_cents": None, "cash_cents": None,
            "receivable_cents": None, "contribution_cents": None,
        }
        snapshot["view_sha256"] = _sha256_bytes(encode_canonical_ascii({**snapshot, "visible_event_ids": list(snapshot["visible_event_ids"])}))
        return snapshot

    cost_rate = contract["cost_cents_bbl"]
    inv_rate = invoice["price_cents_bbl"] if inv_vis else 0
    freight_base_cents = sum(r["freight_cents"] for r in visible_receipts)
    waiting_cents = sum(r["waiting_cents"] for r in visible_receipts)
    cost_cents = sum(r["bbl"] * cost_rate for r in visible_receipts)
    gross_cents = sum(r["bbl"] * inv_rate for r in visible_receipts) if inv_vis else 0
    transport_cents = _safe_add_int("transport_cents", freight_base_cents, waiting_cents)
    if inv_vis and cred_vis:
        credit_cents = _require_strict_int("credit.amount_cents", credit["amount_cents"], min_value=0, max_value=gross_cents)
        revenue_cents = _safe_add_int("revenue_cents", gross_cents, -credit_cents)
    else:
        revenue_cents = gross_cents
    cash_cents = payment["amount_cents"] if pay_vis else 0
    receivable_cents = _safe_add_int("receivable_cents", revenue_cents, -cash_cents)
    contribution_cents = _safe_add_int(
        "contribution_cents",
        _safe_add_int("margin_cents", revenue_cents, -cost_cents),
        -transport_cents,
    )
    snapshot = {
        "cutoff_iso": cutoff_iso,
        "scope": _thaw(data["scope"]),
        "contract_visible": True,
        "invoice_visible": inv_vis,
        "credit_visible": cred_vis,
        "payment_visible": pay_vis,
        "visible_event_ids": tuple(visible_ids),
        "visible_authorities": visible_authorities,
        "revenue_cents": revenue_cents, "cost_cents": cost_cents,
        "freight_base_cents": freight_base_cents, "waiting_cents": waiting_cents,
        "transport_cents": transport_cents, "cash_cents": cash_cents,
        "receivable_cents": receivable_cents, "contribution_cents": contribution_cents,
    }
    snapshot["view_sha256"] = _sha256_bytes(encode_canonical_ascii({**snapshot, "visible_event_ids": list(snapshot["visible_event_ids"])}))
    return snapshot


def validate_r01_r05_bundle(
    manifest: Any,
    actual_files: Any,
    expected_files: Any,
    grant_ok: Any,
    cell_checks: Any,
    model_run_ok: Any,
    *,
    expected_scope: Mapping[str, Any] | None = None,
    expected_lot: str | None = None,
) -> dict[str, Any]:
    """Fail-closed R01-R05 bundle gate. Never accepts partial drops."""
    rejections: list[str] = []

    r01_ok = True
    if not isinstance(actual_files, dict) or not isinstance(expected_files, dict) or not expected_files:
        r01_ok = False
        rejections.append("R01_INVALID_FILE_MAP")
    else:
        for side, mapping in (("expected", expected_files), ("actual", actual_files)):
            for fname in sorted(mapping.keys(), key=repr):
                if not _is_safe_relative_filename(fname):
                    r01_ok = False
                    rejections.append(f"R01_UNSAFE_FILENAME:{side}")
        if r01_ok:
            actual_keys, expected_keys = set(actual_files.keys()), set(expected_files.keys())
            if actual_keys - expected_keys:
                r01_ok = False
                rejections.append("R01_EXTRA_FILE")
            if expected_keys - actual_keys:
                r01_ok = False
                rejections.append("R01_MISSING_FILE")
            for name in sorted(expected_keys & actual_keys):
                exp_dig, act_dig = expected_files[name], actual_files[name]
                if not (isinstance(exp_dig, str) and isinstance(act_dig, str) and _SHA256_RE.fullmatch(exp_dig) and _SHA256_RE.fullmatch(act_dig) and act_dig == exp_dig):
                    r01_ok = False
                    rejections.append(f"R01_DIGEST_MISMATCH:{name}")

    r02_ok = True
    if not isinstance(manifest, dict):
        r02_ok = False
        rejections.append("R02_MANIFEST_NOT_DICT")
    else:
        units_ok, unit_reasons = check_unit_scope(manifest)
        if not units_ok:
            r02_ok = False
            rejections.extend(f"R02_{reason}" for reason in unit_reasons)
        for field in ("world", "branch", "period", "order", "lot", "classification"):
            val = manifest.get(field)
            if not isinstance(val, str) or not val or val != val.strip():
                r02_ok = False
                rejections.append(f"R02_MISSING_{field.upper()}")
        if manifest.get("classification") != CLASSIFICATION:
            r02_ok = False
            rejections.append("R02_CLASSIFICATION_MISMATCH")
        if "scope_collision" in manifest:
            sc_val = manifest["scope_collision"]
            if not isinstance(sc_val, bool):
                r02_ok = False
                rejections.append("R02_INVALID_SCOPE_COLLISION_FLAG")
            elif sc_val:
                r02_ok = False
                rejections.append("R02_SCOPE_COLLISION")
        lot_val = manifest.get("lot")
        if isinstance(lot_val, str) and lot_val.strip().upper() in FORBIDDEN_COLLISION_LOTS:
            r02_ok = False
            rejections.append("R02_LOT_COLLISION")
        cust_val = manifest.get("customer")
        if isinstance(cust_val, str) and cust_val.strip().upper() in FORBIDDEN_COLLISION_CUSTOMERS:
            r02_ok = False
            rejections.append("R02_CUSTOMER_COLLISION")
        branch_val = manifest.get("branch")
        if isinstance(branch_val, str) and branch_val.strip().lower() in FORBIDDEN_COLLISION_BRANCHES:
            r02_ok = False
            rejections.append("R02_BRANCH_COLLISION")
        period_val = manifest.get("period")
        if not isinstance(period_val, str) or not _PERIOD_YM_RE.fullmatch(period_val) or period_val in FORBIDDEN_COLLISION_PERIODS:
            r02_ok = False
            rejections.append("R02_PERIOD_COLLISION")
        if expected_scope is None:
            r02_ok = False
            rejections.append("R02_MISSING_EXPECTED_SCOPE")
        elif not isinstance(expected_scope, Mapping):
            r02_ok = False
            rejections.append("R02_INVALID_EXPECTED_SCOPE")
        else:
            for field in SCOPE_FIELDS:
                if field not in expected_scope:
                    r02_ok = False
                    rejections.append(f"R02_MISSING_EXPECTED_SCOPE_{field.upper()}")
                elif manifest.get(field) != expected_scope.get(field):
                    r02_ok = False
                    rejections.append(f"R02_SCOPE_MISMATCH_{field.upper()}")
        if expected_lot is None:
            r02_ok = False
            rejections.append("R02_MISSING_EXPECTED_LOT")
        elif not isinstance(expected_lot, str) or not expected_lot or expected_lot != expected_lot.strip():
            r02_ok = False
            rejections.append("R02_INVALID_EXPECTED_LOT")
        elif manifest.get("lot") != expected_lot:
            r02_ok = False
            rejections.append("R02_SCOPE_MISMATCH_LOT")

    r03_ok = isinstance(grant_ok, bool) and grant_ok
    if not r03_ok:
        rejections.append("R03_GRANT_INVALID")
    if isinstance(manifest, dict):
        for flag_name, code in (("grant_backdated", "R03_GRANT_BACKDATED"), ("grant_revoked", "R03_GRANT_REVOKED")):
            if flag_name in manifest:
                fval = manifest[flag_name]
                if not isinstance(fval, bool):
                    r03_ok = False
                    rejections.append(f"R03_INVALID_{flag_name.upper()}")
                elif fval:
                    r03_ok = False
                    rejections.append(code)

    if isinstance(cell_checks, Mapping):
        values = list(cell_checks.values())
    elif isinstance(cell_checks, Sequence) and not isinstance(cell_checks, (str, bytes)):
        values = list(cell_checks)
    else:
        values = []
    r04_ok = bool(values) and all(isinstance(v, bool) and v for v in values)
    if not values:
        rejections.append("R04_EMPTY_CELL_CHECKS")
    elif not r04_ok:
        rejections.append("R04_CELL_VALUE_MISMATCH")

    r05_ok = isinstance(model_run_ok, bool) and model_run_ok
    if not r05_ok:
        rejections.append("R05_MODEL_RUN_MISMATCH")

    checks = {"R01": r01_ok, "R02": r02_ok, "R03": r03_ok, "R04": r04_ok, "R05": r05_ok}
    return {"passed": all(checks.values()) and not rejections, "checks": checks, "rejections": tuple(rejections)}


def verify_j29_tickets_exact(source: J29Source, *, allow_partial: bool = False) -> Fraction:
    """Reconcile mass and ticket allocations on a validated J29Source using exact Fractions."""
    if not isinstance(allow_partial, bool):
        raise ValueError(f"allow_partial must be a strict bool, got {allow_partial!r}")
    data = require_j29_source(source)._data
    rack, order, bill = data["rack"], data["contract"], data["invoice"]
    opening_bbl = _require_strict_int("rack.opening_bbl", rack["opening_bbl"], min_value=0)
    min_bbl = _require_strict_int("rack.min_bbl", rack["min_bbl"], min_value=0)
    max_bbl = _require_strict_int("rack.max_bbl", rack["max_bbl"], min_value=opening_bbl)
    _demand(min_bbl <= opening_bbl <= max_bbl, "opening stock")
    max_rate = _require_strict_int("rack.max_bbl_hour", rack["max_bbl_hour"], min_value=1)
    min_transit = _require_strict_int("rack.min_transit_minutes", rack["min_transit_minutes"], min_value=1)
    order_bbl = _require_strict_int("contract.bbl", order["bbl"], min_value=1)
    cost_rate = _require_strict_int("contract.cost_cents_bbl", order["cost_cents_bbl"], min_value=0)
    price_rate = _require_strict_int("invoice.price_cents_bbl", bill["price_cents_bbl"], min_value=0)
    mass_rate = _mass_rate_kg_per_bbl(rack["specific_gravity_ppm"])

    allocated: dict[str, Mapping[str, Any]] = {}
    for row in bill["allocations"]:
        rid = _require_exact_non_empty_str("allocation.receipt", row["receipt"])
        _demand(rid not in allocated, "duplicate allocation")
        allocated[rid] = row

    total_kg = Fraction(0)
    used_bbl = 0
    prev_cap = 0
    for grant, load, receipt in zip(data["grants"], data["loads"], data["receipts"], strict=True):
        amount = _require_strict_int(f"{load['id']}.bbl", load["bbl"], min_value=1)
        receipt_bbl = _require_strict_int(f"{receipt['id']}.bbl", receipt["bbl"], min_value=1)
        cap_bbl = _require_strict_int(f"{load['id']}.capacity_bbl", load["capacity_bbl"], min_value=1)
        payload_kg = _require_strict_int(f"{load['id']}.payload_kg", load["payload_kg"], min_value=1)
        grant_cap = _require_strict_int(
            f"{grant['id']}.cumulative_bbl", grant["cumulative_bbl"],
            min_value=prev_cap, max_value=min(order_bbl, opening_bbl - min_bbl),
        )
        remaining_bbl = _require_strict_int(f"{load['id']}.remaining_bbl", load["remaining_bbl"], min_value=min_bbl)
        kg = amount * mass_rate
        total_kg += kg
        start, end, arrival = _parse_chicago_iso(load["start"]), _parse_chicago_iso(load["at"]), _parse_chicago_iso(receipt["at"])
        _demand(
            amount <= cap_bbl and kg <= payload_kg
            and (end - start).total_seconds() * max_rate >= 3600 * amount
            and (arrival - end).total_seconds() >= 60 * min_transit,
            "truck, bay or travel limit",
        )
        _demand(
            amount == receipt_bbl
            and Fraction(_require_exact_non_empty_str(f"{load['id']}.loaded_mass_kg", load["loaded_mass_kg"]))
            == kg
            == Fraction(_require_exact_non_empty_str(f"{receipt['id']}.accepted_mass_kg", receipt["accepted_mass_kg"])),
            "ticket mass",
        )
        allowed, after_stock, new_used, _headroom = check_cumulative_release_draw(
            opening_bbl, min_bbl, opening_bbl - used_bbl, used_bbl, prev_cap, grant_cap, amount,
        )
        _demand(allowed and after_stock == remaining_bbl, "prior draws and remaining stock")
        used_bbl, prev_cap = new_used, grant_cap
        item = allocated.pop(receipt["id"], None)
        _demand(item is not None, "missing allocation")
        assert item is not None
        _demand(
            _require_strict_int("item.bbl", item["bbl"], min_value=1) == amount
            and _require_strict_int("item.cost_cents", item["cost_cents"], min_value=0) == amount * cost_rate
            and _require_strict_int("item.revenue_cents", item["revenue_cents"], min_value=0) == amount * price_rate,
            "ticket allocation",
        )

    if allow_partial:
        _demand(not allocated, "order reconciliation")
        _demand(total_kg > 0 and total_kg <= order_bbl * mass_rate, "partial delivery exceeds contract or is empty")
        _demand(total_kg % mass_rate == 0, "partial delivery must be exact whole barrels")
    else:
        _demand(not allocated and total_kg == order_bbl * mass_rate, "order reconciliation")
    return total_kg


def verify_j29_positions(source: J29Source, *, allow_partial: bool = False) -> dict[str, dict[str, int]]:
    """Verify balanced postings, separate waiting charges, and all three cutoff views."""
    if not isinstance(allow_partial, bool):
        raise ValueError(f"allow_partial must be a strict bool, got {allow_partial!r}")
    parsed = require_j29_source(source)
    data = parsed._data
    received = data["receipts"]
    contract, invoice, credit, payment = data["contract"], data["invoice"], data["credit"], data["payment"]
    planned_freight_cents = contract["planned_freight_cents"]
    contract_bbl = contract["bbl"]
    due_at = _parse_chicago_iso(contract["due"], "contract.due")
    check_duplicate_charge_guard(data["postings"])
    charge_entries: list[dict[str, Any]] = []
    base_freight_total = 0
    delivered_bbl_total = 0
    for r in received:
        rbbl, rf, rw = r["bbl"], r["freight_cents"], r["waiting_cents"]
        receipt_at = _parse_chicago_iso(r["at"], f"{r['id']}.at")
        if receipt_at <= due_at:
            _demand(rw == 0, f"on-time receipt {r['id']} must not carry waiting_cents")
        else:
            _demand(rw > 0, f"delayed receipt {r['id']} must carry waiting_cents > 0")
        _demand(rf * contract_bbl == planned_freight_cents * rbbl, f"receipt {r['id']} base freight does not match proportional planned_freight_cents")
        base_freight_total = _safe_add_int("base_freight_total", base_freight_total, rf)
        delivered_bbl_total = _safe_add_int("delivered_bbl_total", delivered_bbl_total, rbbl)
        charge_entries.append({"receipt_id": r["id"], "charge_type": "freight_base", "cents": rf})
        charge_entries.append({"receipt_id": r["id"], "charge_type": "waiting", "cents": rw})
    check_duplicate_charge_guard(charge_entries)
    if allow_partial:
        _demand(0 < delivered_bbl_total <= contract_bbl, "partial delivered barrels out of range")
    else:
        _demand(delivered_bbl_total == contract_bbl, "full delivery barrels mismatch")
        _demand(base_freight_total == planned_freight_cents, "base freight total must equal contract.planned_freight_cents (waiting cannot hide inside base freight)")

    agreed_rate, cost_rate, price_rate = contract["agreed_cents_bbl"], contract["cost_cents_bbl"], invoice["price_cents_bbl"]
    priced = sum(r["bbl"] * price_rate for r in received)
    net = sum(r["bbl"] * agreed_rate for r in received)
    _demand(
        priced == invoice["total_cents"]
        and data["dispute"]["contested_cents"] == credit["amount_cents"] == priced - net
        and payment["amount_cents"] == net,
        "gross to net",
    )
    legs: dict[tuple[str, str, str], int] = {
        (invoice["id"], "receivable", "sales"): priced,
        (credit["id"], "sales", "receivable"): priced - net,
        (payment["id"], "cash", "receivable"): net,
    }
    for receipt in received:
        legs[(receipt["id"], "cost", "inventory")] = receipt["bbl"] * cost_rate
        legs[(receipt["id"], "freight", "payable")] = receipt["freight_cents"] + receipt["waiting_cents"]
    for posting in data["postings"]:
        _demand(legs.pop((posting["source"], posting["debit"], posting["credit"]), None) == posting["cents"], "source account pair")
    _demand(not legs, "missing transaction")

    result: dict[str, dict[str, int]] = {}
    for position, stage in zip(data["positions"], ("issued", "corrected", "paid"), strict=True):
        view = check_decision_view_immutability(parsed, position["at"])
        _demand(
            position["revision"] == stage and view["invoice_visible"]
            and view["credit_visible"] == (stage != "issued")
            and view["payment_visible"] == (stage == "paid"),
            "cutoff population",
        )
        amounts = {
            "revenue_cents": view["revenue_cents"],
            "cost_cents": view["cost_cents"],
            "freight_cents": view["transport_cents"],
            "cash_cents": view["cash_cents"],
            "receivable_cents": view["receivable_cents"],
            "contribution_cents": view["contribution_cents"],
        }
        _demand(all(_require_strict_int(f"{stage}.{k}", position[k]) == v for k, v in amounts.items()), f"book {stage}")
        result[stage] = {**amounts, "base_freight_cents": view["freight_base_cents"], "waiting_cents": view["waiting_cents"]}
    return result


def replay_j29_delivery(raw: bytes) -> dict[str, Any]:
    """Independent pure-stdlib replay of J29 canonical ASCII JSON bytes."""
    if not isinstance(raw, bytes):
        raise ValueError("raw must be bytes")
    source = json.loads(raw.decode("ascii"))
    _demand(encode_canonical_ascii(source) == raw, "canonical ASCII JSON")
    parsed = parse_j29_source(source)
    accepted_kg = verify_j29_tickets_exact(parsed)
    books = verify_j29_positions(parsed)
    return {
        "mass_kg_fraction": str(accepted_kg),
        "net_cents": books["paid"]["cash_cents"],
        "contribution_cents": books["paid"]["contribution_cents"],
        "books": books,
    }


def replay_j29_partial_service(raw: bytes) -> dict[str, Any]:
    """Replay a canonical J29 partial-service payload without weakening full-delivery replay."""
    if not isinstance(raw, bytes):
        raise ValueError("raw must be bytes")
    source = json.loads(raw.decode("ascii"))
    _demand(encode_canonical_ascii(source) == raw, "canonical ASCII JSON")
    parsed = parse_j29_source(source)
    delivered_kg = verify_j29_tickets_exact(parsed, allow_partial=True)
    books = verify_j29_positions(parsed, allow_partial=True)

    rack, contract = parsed._data["rack"], parsed._data["contract"]
    mass_rate = _mass_rate_kg_per_bbl(rack["specific_gravity_ppm"])
    contract_bbl = contract["bbl"]
    delivered_bbl = int(delivered_kg // mass_rate)
    shortfall_bbl = _safe_add_int("shortfall_bbl", contract_bbl, -delivered_bbl)
    paid_book = books["paid"]
    return {
        "contract_bbl": contract_bbl,
        "delivered_bbl": delivered_bbl,
        "shortfall_bbl": shortfall_bbl,
        "service_complete": shortfall_bbl == 0,
        "delivered_kg_fraction": str(delivered_kg),
        "remaining_contract_kg_fraction": str(shortfall_bbl * mass_rate),
        "mass_rate_kg_per_bbl": str(mass_rate),
        "delivered_base_freight_cents": paid_book["base_freight_cents"],
        "waiting_cents": paid_book["waiting_cents"],
        "transport_total_cents": paid_book["freight_cents"],
        "delivered_revenue_cents": paid_book["revenue_cents"],
        "delivered_cost_cents": paid_book["cost_cents"],
        "books": books,
        "classification": CLASSIFICATION,
    }
