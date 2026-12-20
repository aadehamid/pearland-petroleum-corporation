#!/usr/bin/env python3
"""J29 (#148): Link one customer order to physical delivery and corrected settlement.

Pure-Python stdlib only at module top level so CrossHair can import and verify
contracts symbolically without loading numpy, pyomo, sqlite3, or deltalake.
Runtime evidence helpers lazily import ``evaluations.j26_june_ledger``,
``integration.outbox_inbox_service``, and ``lakehouse.delta.publisher``.

Scope boundary:
- Supplies ONE complete, independently replayable split Refinery A diesel
  customer delivery in June 2026 tagged ``SCENARIO_ASSUMPTION``.
- Kept strictly distinct from the June monthly close (M12), the LOT-44
  rehearsal, and the Backcasting September 2026 trial.
- Governance sign-offs remain explicitly ``OWNER_PENDING`` and
  ``UNSIGNED_SYNTHETIC_OWNER_PENDING``. No signatures, custodians, signatories,
  access grants, or inspection permissions are fabricated.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import copy
from datetime import datetime, timedelta, timezone
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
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
FORBIDDEN_COLLISION_PERIODS = frozenset({"2026-09", "2025-12"})
FORBIDDEN_COLLISION_BRANCHES = frozenset({"ops-2026-06", "scn-b-s2"})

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

# Physical parameters (exact integer counts / ppm / milli units).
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
FREIGHT_LOAD_1_CENTS = 40_000
WAITING_LOAD_1_CENTS = 0
FREIGHT_LOAD_2_CENTS = 40_000
WAITING_LOAD_2_CENTS = 9_500

# Exact terminating decimal mass for 200 bbl ULSD at SG 0.840000:
# 200 * 42 * 231 * (0.0254)**3 * 999.016 * 0.840
LOAD_MASS_KG_EXACT = "26683.583040204862464"

_RECOVERY_CRASH_EXIT_CODES = {
    "inject_crash_after_pin_before_sink": 81,
    "inject_crash_after_sink_before_mark": 82,
}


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
    if instant.tzinfo is None or instant.astimezone(CHICAGO_TZ).isoformat() != text:
        raise ValueError(f"{name} must use canonical America/Chicago ISO format: {text!r}")
    return instant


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


def build_j29_delivery_source() -> dict[str, Any]:
    """Build one deterministic, synthetic June 2026 split ULSD delivery record.

    Compatible unchanged with ``downstream-backcasting/verification/oracle.py::replay``.
    Contains zero fabricated signatures, custodians, signatories, or access grants.
    """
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
            key,
            result,
            lag=2,
            lot=LOT_ID,
            sampled=_stamp(sampled),
            expected=_stamp(expected),
            sulfur_micro_ppmw=sulfur,
            flash_mc=61_800,
            cetane_milli=48_600,
            index_milli=45_600,
            aromatics_milli_pct=28_000,
            cloud_mc=-8_000,
            untreated_lco=False,
            method=EXPECTED_ASSAY_METHOD,
            resolution=EXPECTED_ASSAY_RESOLUTION,
        )

    def grant(
        key: str,
        at: str,
        end: str,
        result: str,
        cap_bbl: int,
        previous: str | None = None,
    ) -> dict[str, Any]:
        return _event(
            key,
            at,
            lot=LOT_ID,
            order=ORDER_ID,
            sample=result,
            replaces=previous,
            authority="laboratory-release",
            valid_from=_stamp(at),
            valid_until=_stamp(end),
            cumulative_bbl=cap_bbl,
        )

    def schedule_item(
        key: str,
        hm: str,
        second_slot: str,
        previous: str | None = None,
    ) -> dict[str, Any]:
        return _event(
            key,
            hm,
            order=ORDER_ID,
            replaces=previous,
            authority="rack-scheduler",
            state="issued",
            first_bbl=LOAD_BBL,
            second_bbl=LOAD_BBL,
            first_slot=_stamp("08:30"),
            second_slot=_stamp(second_slot),
            requires_clearance=True,
        )

    def load_row(n: int, start: str, finish: str, remaining_bbl: int) -> dict[str, Any]:
        return _event(
            f"LOAD-2901-{n}",
            finish,
            order=ORDER_ID,
            lot=LOT_ID,
            truck=f"TRUCK-{290 + n}",
            slot=n,
            capacity_bbl=TRUCK_CAPACITY_BBL,
            payload_kg=TRUCK_PAYLOAD_KG,
            start=_stamp(start),
            schedule=f"PLAN-2901-{n}",
            grant=f"GRANT-2901-{n}",
            bbl=LOAD_BBL,
            remaining_bbl=remaining_bbl,
            loaded_mass_kg=exact_load_mass,
        )

    def receipt_row(n: int, accepted: str, freight_cents: int, waiting_cents: int) -> dict[str, Any]:
        return _event(
            f"POD-2901-{n}",
            accepted,
            load=f"LOAD-2901-{n}",
            order=ORDER_ID,
            customer=CUSTOMER_ID,
            bbl=LOAD_BBL,
            accepted_mass_kg=exact_load_mass,
            freight_cents=freight_cents,
            waiting_cents=waiting_cents,
            status="accepted",
        )

    def position(
        n: int,
        day: int,
        revision: str,
        revenue_cents: int,
        receivable_cents: int,
        cash_cents: int,
    ) -> dict[str, Any]:
        return _event(
            f"BOOK-2901-{n}",
            "17:00",
            day,
            revision=revision,
            previous=None if n == 1 else f"BOOK-2901-{n - 1}",
            revenue_cents=revenue_cents,
            cost_cents=total_cost_cents,
            freight_cents=total_transport_cents,
            receivable_cents=receivable_cents,
            cash_cents=cash_cents,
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
            "contract": CONTRACT_ID,
            "classification": CLASSIFICATION,
            "world": WORLD_ID,
            "site": SITE_ID,
            "branch": BRANCH_ID,
            "period": PERIOD_YM,
            "purpose": PURPOSE_TAG,
            "order": ORDER_ID,
            "commodity": "ULSD",
            "terminal": TERMINAL_ID,
            "customer": CUSTOMER_ID,
            "basis": REQUIRED_BASIS,
            "currency": REQUIRED_CURRENCY,
        },
        "contract": _event(
            ORDER_ID,
            "15:30",
            14,
            due=_stamp("11:30"),
            bbl=ORDER_BBL,
            agreed_cents_bbl=AGREED_CENTS_BBL,
            cost_cents_bbl=COST_CENTS_BBL,
            planned_freight_cents=planned_freight_cents,
            title="accepted",
            seller=SITE_ID,
        ),
        "rack": _event(
            "RACK-OPEN-2901",
            "06:00",
            lot=LOT_ID,
            opening_bbl=OPENING_BBL,
            min_bbl=HEEL_BBL,
            max_bbl=MAX_TANK_BBL,
            max_bbl_hour=MAX_BBL_HOUR,
            min_transit_minutes=MIN_TRANSIT_MINUTES,
            specific_gravity_ppm=SPECIFIC_GRAVITY_PPM,
            cloud_limit_mc=-5_000,
        ),
        "schedule": [
            schedule_item("PLAN-2901-1", "06:30", "09:15"),
            schedule_item("PLAN-2901-2", "09:10", "11:00", "PLAN-2901-1"),
        ],
        "lab_order": _event(
            "LAB-REQ-2901",
            "06:38",
            lot=LOT_ID,
            due=_stamp("09:00"),
            request="confirmatory",
        ),
        "pending": _event(
            "PENDING-2901",
            "09:02",
            request_id="LAB-REQ-2901",
            status="pending",
        ),
        "proposal": _event(
            "RETRY-2901",
            "09:06",
            order=ORDER_ID,
            status="proposed",
            prior="PLAN-2901-1",
            notice="PENDING-2901",
            retry=_stamp("11:00"),
            conditional=True,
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
            "INV-2901",
            "14:00",
            customer=CUSTOMER_ID,
            order=ORDER_ID,
            price_cents_bbl=INVOICED_CENTS_BBL,
            total_cents=gross_cents,
            allocations=[
                {
                    "receipt": f"POD-2901-{n}",
                    "bbl": LOAD_BBL,
                    "cost_cents": load_cost_cents,
                    "revenue_cents": load_invoiced_cents,
                }
                for n in (1, 2)
            ],
        ),
        "dispute": _event(
            "DISP-2901",
            "08:20",
            16,
            invoice="INV-2901",
            reason="price",
            contested_cents=credit_cents,
        ),
        "credit": _event(
            "CM-2901",
            "10:00",
            17,
            dispute="DISP-2901",
            invoice="INV-2901",
            amount_cents=credit_cents,
            effective=_stamp("14:00"),
        ),
        "payment": _event(
            "PAY-2901",
            "13:10",
            21,
            invoice="INV-2901",
            credit="CM-2901",
            customer=CUSTOMER_ID,
            amount_cents=net_cents,
        ),
        "postings": postings,
        "positions": [
            position(1, 15, "issued", gross_cents, gross_cents, 0),
            position(2, 17, "corrected", net_cents, net_cents, 0),
            position(3, 21, "paid", net_cents, 0, net_cents),
        ],
    }


def check_unit_scope(scope: Any) -> tuple[bool, tuple[str, ...]]:
    """Verify exact standard-barrel basis and integer US-cent currency without mutation."""
    reasons: list[str] = []
    if not isinstance(scope, dict):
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
    """Validate one whole-barrel draw under a cumulative grant and replacement.

    A replacement grant raises the cumulative cap from ``old_cap_bbl`` to
    ``new_cap_bbl`` without replenishing already-drawn ``used_bbl``.
    Returns ``(allowed, after_stock, new_used, headroom_left)``.
    """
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
    after_stock = stock - moved
    new_used = used + moved
    headroom_left = new_cap - new_used
    return allowed, after_stock, new_used, headroom_left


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
    rep_qty = _require_strict_int(
        "replacement_qty_bbl", replacement_qty_bbl, min_value=0, max_value=qa + qb
    )
    rep_extra = _require_strict_int(
        "replacement_extra_cents_bbl", replacement_extra_cents_bbl, min_value=0
    )

    total_qty = _safe_add_int("total_qty_bbl", qa, qb)
    gross_revenue = _safe_mul_int("gross_revenue_cents", total_qty, invoiced)
    net_revenue = _safe_mul_int("net_revenue_cents", total_qty, agreed)
    credit_cents = _safe_add_int("credit_cents", gross_revenue, -net_revenue)
    cost_cents = _safe_mul_int("cost_cents", total_qty, cost_rate)
    transport_a = _safe_add_int("transport_a_cents", fa, wa)
    transport_b = _safe_add_int("transport_b_cents", fb, wb)
    transport_total = _safe_add_int("transport_total_cents", transport_a, transport_b)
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
    """Reconcile multiple independent order lines; replacement hits only ``late_order_id``."""
    results: dict[str, dict[str, int]] = {}
    for line in lines:
        if not isinstance(line, Mapping):
            raise ValueError("order line must be a mapping")
        oid = _require_exact_non_empty_str("line.order_id", line.get("order_id"))
        if oid in results:
            raise ValueError(f"Duplicate order_id in line batch: {oid!r}")
        is_late = late_order_id is not None and oid == late_order_id
        results[oid] = reconcile_split_delivery_cents(
            line["qty_a_bbl"],
            line["qty_b_bbl"],
            line["agreed_cents_bbl"],
            line["invoiced_cents_bbl"],
            line["cost_cents_bbl"],
            line["freight_a_cents"],
            line["waiting_a_cents"],
            line["freight_b_cents"],
            line["waiting_b_cents"],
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
    """Reconcile partial service and optional substitute-purchase fulfillment in exact cents.

    ``cost_cents`` includes ``replacement_extra_cents`` (total cost for own
    delivered barrels plus substitute barrels). Any incremental substitute
    delivery freight is folded into ``replacement_extra_cents_bbl`` so each
    cost appears once in ``contribution_cents``.
    """
    c_bbl = _require_strict_int("contract_bbl", contract_bbl, min_value=1)
    own_bbl = _require_strict_int("own_delivered_bbl", own_delivered_bbl, min_value=0, max_value=c_bbl)
    initial_shortfall_bbl = _safe_add_int("initial_shortfall_bbl", c_bbl, -own_bbl)
    rep_bbl = _require_strict_int(
        "replacement_qty_bbl", replacement_qty_bbl, min_value=0, max_value=initial_shortfall_bbl
    )
    agreed = _require_strict_int("agreed_cents_bbl", agreed_cents_bbl, min_value=0)
    cost_rate = _require_strict_int("cost_cents_bbl", cost_cents_bbl, min_value=0)
    freight = _require_strict_int("freight_cents", freight_cents, min_value=0)
    waiting = _require_strict_int("waiting_cents", waiting_cents, min_value=0)
    penalty_rate = _require_strict_int(
        "shortfall_penalty_cents_bbl", shortfall_penalty_cents_bbl, min_value=0
    )
    rep_extra_rate = _require_strict_int(
        "replacement_extra_cents_bbl", replacement_extra_cents_bbl, min_value=0
    )

    fulfilled_bbl = _safe_add_int("fulfilled_qty_bbl", own_bbl, rep_bbl)
    remaining_shortfall_bbl = _safe_add_int("remaining_shortfall_bbl", c_bbl, -fulfilled_bbl)
    service_restored = remaining_shortfall_bbl == 0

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
    shortfall_penalty_cents = _safe_mul_int(
        "shortfall_penalty_cents", remaining_shortfall_bbl, penalty_rate
    )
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
        "service_restored": service_restored,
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
    """Compare contribution before vs after substitute purchase via per-line reconciliation.

    When ``contract_bbl`` is provided, evaluates partial-service fulfillment
    restoration using ``reconcile_partial_service_order`` while keeping
    ``control_line`` isolated. When omitted, preserves full-delivery comparison.
    """
    if not isinstance(control_line, Mapping):
        raise ValueError("control_line must be a mapping")
    target_id = _require_exact_non_empty_str("target_order_id", target_order_id)
    control_id = _require_exact_non_empty_str("control_line.order_id", control_line.get("order_id"))
    if control_id == target_id:
        raise ValueError("control_line.order_id must differ from target_order_id")

    control_snapshot = copy.deepcopy(dict(control_line))
    independent_control = _reconcile_order_lines([control_snapshot], late_order_id=None)[control_id]
    penalty_rate = _require_strict_int(
        "shortfall_penalty_cents_bbl", shortfall_penalty_cents_bbl, min_value=0
    )

    if contract_bbl is None and penalty_rate != 0:
        raise ValueError("shortfall_penalty_cents_bbl requires contract_bbl")

    if contract_bbl is not None:
        qa = _require_strict_int("qty_a_bbl", qty_a_bbl, min_value=0)
        qb = _require_strict_int("qty_b_bbl", qty_b_bbl, min_value=0)
        own_bbl = _safe_add_int("own_delivered_bbl", qa, qb)
        fa = _require_strict_int("freight_a_cents", freight_a_cents, min_value=0)
        fb = _require_strict_int("freight_b_cents", freight_b_cents, min_value=0)
        wa = _require_strict_int("waiting_a_cents", waiting_a_cents, min_value=0)
        wb = _require_strict_int("waiting_b_cents", waiting_b_cents, min_value=0)
        freight_total = _safe_add_int("freight_cents", fa, fb)
        waiting_total = _safe_add_int("waiting_cents", wa, wb)
        agreed = _require_strict_int("agreed_cents_bbl", agreed_cents_bbl, min_value=0)
        _require_strict_int("invoiced_cents_bbl", invoiced_cents_bbl, min_value=agreed)
        cost_rate = _require_strict_int("cost_cents_bbl", cost_cents_bbl, min_value=0)
        rep_extra_rate = _require_strict_int(
            "replacement_extra_cents_bbl", replacement_extra_cents_bbl, min_value=0
        )
        before = reconcile_partial_service_order(
            contract_bbl=contract_bbl,
            own_delivered_bbl=own_bbl,
            replacement_qty_bbl=0,
            agreed_cents_bbl=agreed,
            cost_cents_bbl=cost_rate,
            freight_cents=freight_total,
            waiting_cents=waiting_total,
            shortfall_penalty_cents_bbl=penalty_rate,
            replacement_extra_cents_bbl=rep_extra_rate,
        )
        after = reconcile_partial_service_order(
            contract_bbl=contract_bbl,
            own_delivered_bbl=own_bbl,
            replacement_qty_bbl=replacement_qty_bbl,
            agreed_cents_bbl=agreed,
            cost_cents_bbl=cost_rate,
            freight_cents=freight_total,
            waiting_cents=waiting_total,
            shortfall_penalty_cents_bbl=penalty_rate,
            replacement_extra_cents_bbl=rep_extra_rate,
        )
        control_before = _reconcile_order_lines([control_snapshot], late_order_id=None)[control_id]
        control_after = _reconcile_order_lines(
            [control_snapshot],
            late_order_id=target_id,
            replacement_qty_bbl=replacement_qty_bbl,
            replacement_extra_cents_bbl=rep_extra_rate,
        )[control_id]
        delta_contrib = after["contribution_cents"] - before["contribution_cents"]
        delta_fulfilled = after["fulfilled_qty_bbl"] - before["fulfilled_qty_bbl"]
        delta_shortfall = after["remaining_shortfall_bbl"] - before["remaining_shortfall_bbl"]
        avoided_penalty = before["shortfall_penalty_cents"] - after["shortfall_penalty_cents"]
        premium_less_penalty = after["replacement_extra_cents"] - avoided_penalty
        revenue_delta = after["revenue_cents"] - before["revenue_cents"]
        total_net_restoration_cost = revenue_delta - delta_contrib
        per_bbl_bridge = agreed - cost_rate - rep_extra_rate + penalty_rate
        expected_delta = _safe_mul_int(
            "expected_delta_contribution_cents", after["replacement_qty_bbl"], per_bbl_bridge
        )
        return {
            "before": before,
            "after": after,
            "delta_fulfilled_bbl": delta_fulfilled,
            "delta_shortfall_bbl": delta_shortfall,
            "service_restored_after": after["service_restored"],
            "delta_contribution_cents": delta_contrib,
            "premium_less_penalty_cents": premium_less_penalty,
            "net_restoration_cost_cents": total_net_restoration_cost,
            "matches_exact_restoration_bridge": delta_contrib == expected_delta,
            "control_line_before": control_before,
            "control_line_after": control_after,
            "control_line_unchanged": (
                control_before == control_after == independent_control
            ),
        }

    target_line = {
        "order_id": target_id,
        "qty_a_bbl": qty_a_bbl,
        "qty_b_bbl": qty_b_bbl,
        "agreed_cents_bbl": agreed_cents_bbl,
        "invoiced_cents_bbl": invoiced_cents_bbl,
        "cost_cents_bbl": cost_cents_bbl,
        "freight_a_cents": freight_a_cents,
        "waiting_a_cents": waiting_a_cents,
        "freight_b_cents": freight_b_cents,
        "waiting_b_cents": waiting_b_cents,
    }
    batch = [target_line, control_snapshot]

    baseline = _reconcile_order_lines(batch, late_order_id=None)
    updated = _reconcile_order_lines(
        batch,
        late_order_id=target_id,
        replacement_qty_bbl=replacement_qty_bbl,
        replacement_extra_cents_bbl=replacement_extra_cents_bbl,
    )

    before = baseline[target_id]
    after = updated[target_id]
    control_before = baseline[control_id]
    control_after = updated[control_id]
    delta = after["corrected_contribution_cents"] - before["corrected_contribution_cents"]
    return {
        "before": before,
        "after": after,
        "delta_contribution_cents": delta,
        "matches_replacement_cost": delta == -after["replacement_extra_cents"],
        "control_line_before": control_before,
        "control_line_after": control_after,
        "control_line_unchanged": (
            control_before == control_after == independent_control
        ),
    }


def check_duplicate_charge_guard(entries: Sequence[Mapping[str, Any]]) -> bool:
    """Reject duplicate posting keys or duplicate receipt charge-type allocations."""
    if isinstance(entries, (str, bytes)) or not isinstance(entries, Sequence):
        raise ValueError("entries must be a sequence of mappings")
    seen: set[tuple[str, str, str, str] | tuple[str, str, str]] = set()
    for idx, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            raise ValueError(f"entries[{idx}] must be a mapping")
        if "cents" in entry:
            _require_strict_int(f"entries[{idx}].cents", entry["cents"], min_value=0)
        keys_to_check: list[tuple[str, str, str, str] | tuple[str, str, str]] = []
        if "source" in entry or "debit" in entry or "credit" in entry:
            keys_to_check.append(
                (
                    "posting",
                    _require_exact_non_empty_str(f"entries[{idx}].source", entry.get("source")),
                    _require_exact_non_empty_str(f"entries[{idx}].debit", entry.get("debit")),
                    _require_exact_non_empty_str(f"entries[{idx}].credit", entry.get("credit")),
                )
            )
        if "receipt_id" in entry or "charge_type" in entry:
            keys_to_check.append(
                (
                    "charge",
                    _require_exact_non_empty_str(
                        f"entries[{idx}].receipt_id", entry.get("receipt_id")
                    ),
                    _require_exact_non_empty_str(
                        f"entries[{idx}].charge_type", entry.get("charge_type")
                    ),
                )
            )
        if not keys_to_check:
            raise ValueError(
                f"entries[{idx}] must specify (source, debit, credit) or (receipt_id, charge_type)"
            )
        for key in keys_to_check:
            if key in seen:
                raise ValueError(f"Duplicate entry rejected: {key!r}")
            seen.add(key)
    return True


def check_decision_view_immutability(
    source: Mapping[str, Any],
    cutoff_iso: str,
) -> dict[str, Any]:
    """Reconstruct the decision view strictly from events delivered before ``cutoff_iso``.

    Never mutates ``source``. Uses ``credit["amount_cents"]`` directly once the
    credit is visible, validates numeric fields strictly, and never reads
    contract pricing terms before the contract itself is delivered.
    """
    if not isinstance(source, Mapping):
        raise ValueError("source must be a mapping")
    cutoff = _parse_chicago_iso(cutoff_iso, "cutoff_iso")

    def is_visible(row: Mapping[str, Any]) -> bool:
        return _parse_chicago_iso(row["delivered"], f"{row.get('id', '?')}.delivered") < cutoff

    contract = source["contract"]
    receipts = source["receipts"]
    invoice = source["invoice"]
    credit = source["credit"]
    payment = source["payment"]

    contract_vis = is_visible(contract)
    visible_receipts = [r for r in receipts if is_visible(r)]
    inv_vis = is_visible(invoice)
    cred_vis = is_visible(credit)
    pay_vis = is_visible(payment)

    visible_ids = sorted(
        row["id"]
        for row in [
            source["contract"],
            source["rack"],
            source["lab_order"],
            source["pending"],
            source["proposal"],
            source["invoice"],
            source["dispute"],
            source["credit"],
            source["payment"],
            *source["schedule"],
            *source["assays"],
            *source["grants"],
            *source["loads"],
            *source["receipts"],
            *source["positions"],
        ]
        if is_visible(row)
    )

    _strict_numeric_keys = frozenset({
        "opening_bbl", "min_bbl", "max_bbl", "max_bbl_hour", "min_transit_minutes",
        "specific_gravity_ppm", "cloud_limit_mc", "bbl", "agreed_cents_bbl",
        "cost_cents_bbl", "planned_freight_cents", "waiting_rate_cents", "first_bbl",
        "second_bbl", "cumulative_bbl", "slot", "capacity_bbl", "payload_kg",
        "remaining_bbl", "freight_cents", "waiting_cents", "price_cents_bbl",
        "total_cents", "cost_cents", "revenue_cents", "contested_cents", "amount_cents",
        "receivable_cents", "cash_cents", "contribution_cents", "sulfur_micro_ppmw",
        "flash_mc", "cetane_milli", "index_milli", "aromatics_milli_pct", "cloud_mc",
    })

    def _canonical_value(label: str, v: Any, key: str | None = None) -> Any:
        if isinstance(v, float):
            raise ValueError(f"{label} float forbidden in decision view")
        if isinstance(v, bool):
            if key in _strict_numeric_keys:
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
        return copy.deepcopy(v)

    visible_authorities = {
        key: _canonical_value(key, source[key])
        for key in ("contract", "rack", "lab_order", "pending", "proposal", "invoice", "dispute", "credit", "payment")
        if is_visible(source[key])
    }
    for group in ("assays", "schedule", "grants", "loads", "receipts", "positions"):
        visible_authorities[group] = [
            _canonical_value(f"{group}[{idx}]", row)
            for idx, row in enumerate(source[group])
            if is_visible(row)
        ]

    if not contract_vis:
        snapshot: dict[str, Any] = {
            "cutoff_iso": cutoff_iso,
            "contract_visible": False,
            "invoice_visible": inv_vis,
            "credit_visible": cred_vis,
            "payment_visible": pay_vis,
            "visible_event_ids": tuple(visible_ids),
            "visible_authorities": visible_authorities,
            "revenue_cents": None,
            "cost_cents": None,
            "freight_base_cents": None,
            "waiting_cents": None,
            "transport_cents": None,
            "cash_cents": None,
            "receivable_cents": None,
            "contribution_cents": None,
        }
        snapshot["view_sha256"] = _sha256_bytes(
            encode_canonical_ascii(
                {**snapshot, "visible_event_ids": list(snapshot["visible_event_ids"])}
            )
        )
        return snapshot

    _require_strict_int("contract.agreed_cents_bbl", contract["agreed_cents_bbl"], min_value=0)
    cost_rate = _require_strict_int("contract.cost_cents_bbl", contract["cost_cents_bbl"], min_value=0)

    freight_base_cents = 0
    waiting_cents = 0
    cost_cents = 0
    gross_cents = 0
    inv_rate = (
        _require_strict_int("invoice.price_cents_bbl", invoice["price_cents_bbl"], min_value=0)
        if inv_vis
        else 0
    )
    for r in visible_receipts:
        rid = r.get("id", "?")
        rbbl = _require_strict_int(f"{rid}.bbl", r["bbl"], min_value=0)
        rfreight = _require_strict_int(f"{rid}.freight_cents", r["freight_cents"], min_value=0)
        rwait = _require_strict_int(f"{rid}.waiting_cents", r["waiting_cents"], min_value=0)
        freight_base_cents = _safe_add_int("freight_base_cents", freight_base_cents, rfreight)
        waiting_cents = _safe_add_int("waiting_cents", waiting_cents, rwait)
        cost_cents = _safe_add_int(
            "cost_cents", cost_cents, _safe_mul_int(f"{rid}.cost_cents", rbbl, cost_rate)
        )
        if inv_vis:
            gross_cents = _safe_add_int(
                "gross_cents", gross_cents, _safe_mul_int(f"{rid}.gross_cents", rbbl, inv_rate)
            )

    transport_cents = _safe_add_int("transport_cents", freight_base_cents, waiting_cents)
    if inv_vis and cred_vis:
        credit_cents = _require_strict_int(
            "credit.amount_cents", credit["amount_cents"], min_value=0, max_value=gross_cents
        )
        revenue_cents = _safe_add_int("revenue_cents", gross_cents, -credit_cents)
    else:
        revenue_cents = gross_cents
    cash_cents = (
        _require_strict_int("payment.amount_cents", payment["amount_cents"], min_value=0)
        if pay_vis
        else 0
    )
    receivable_cents = _safe_add_int("receivable_cents", revenue_cents, -cash_cents)
    contribution_cents = _safe_add_int(
        "contribution_cents",
        _safe_add_int("margin_cents", revenue_cents, -cost_cents),
        -transport_cents,
    )

    snapshot = {
        "cutoff_iso": cutoff_iso,
        "contract_visible": True,
        "invoice_visible": inv_vis,
        "credit_visible": cred_vis,
        "payment_visible": pay_vis,
        "visible_event_ids": tuple(visible_ids),
        "visible_authorities": visible_authorities,
        "revenue_cents": revenue_cents,
        "cost_cents": cost_cents,
        "freight_base_cents": freight_base_cents,
        "waiting_cents": waiting_cents,
        "transport_cents": transport_cents,
        "cash_cents": cash_cents,
        "receivable_cents": receivable_cents,
        "contribution_cents": contribution_cents,
    }
    snapshot["view_sha256"] = _sha256_bytes(
        encode_canonical_ascii(
            {**snapshot, "visible_event_ids": list(snapshot["visible_event_ids"])}
        )
    )
    return snapshot


def _is_safe_relative_filename(name: Any) -> bool:
    if not isinstance(name, str) or not name or name != name.strip():
        return False
    if "\x00" in name or "\\" in name or name.startswith("/"):
        return False
    if re.match(r"^[A-Za-z]:", name):
        return False
    segments = name.split("/")
    return bool(segments) and all(part not in ("", ".", "..") for part in segments)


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

    # R01: exact allowlist, safe relative filenames, no missing/extra, exact SHA-256 digests.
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
            actual_keys = set(actual_files.keys())
            expected_keys = set(expected_files.keys())
            if actual_keys - expected_keys:
                r01_ok = False
                rejections.append("R01_EXTRA_FILE")
            if expected_keys - actual_keys:
                r01_ok = False
                rejections.append("R01_MISSING_FILE")
            for name in sorted(expected_keys & actual_keys):
                exp_dig = expected_files[name]
                act_dig = actual_files[name]
                if (
                    not isinstance(exp_dig, str)
                    or not isinstance(act_dig, str)
                    or not _SHA256_RE.fullmatch(exp_dig)
                    or not _SHA256_RE.fullmatch(act_dig)
                    or act_dig != exp_dig
                ):
                    r01_ok = False
                    rejections.append(f"R01_DIGEST_MISMATCH:{name}")

    # R02: unit scope, required identifiers, strict bool flags, and no cross-history collision.
    r02_ok = True
    if not isinstance(manifest, dict):
        r02_ok = False
        rejections.append("R02_MANIFEST_NOT_DICT")
    else:
        units_ok, unit_reasons = check_unit_scope(manifest)
        if not units_ok:
            r02_ok = False
            for reason in unit_reasons:
                rejections.append(f"R02_{reason}")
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
        branch_val = manifest.get("branch")
        if (
            isinstance(branch_val, str)
            and branch_val.strip().lower() in FORBIDDEN_COLLISION_BRANCHES
        ):
            r02_ok = False
            rejections.append("R02_BRANCH_COLLISION")
        period_val = manifest.get("period")
        if (
            not isinstance(period_val, str)
            or not _PERIOD_YM_RE.fullmatch(period_val)
            or period_val in FORBIDDEN_COLLISION_PERIODS
        ):
            r02_ok = False
            rejections.append("R02_PERIOD_COLLISION")
        if expected_scope is not None:
            if not isinstance(expected_scope, Mapping):
                r02_ok = False
                rejections.append("R02_INVALID_EXPECTED_SCOPE")
            else:
                for field in ("world", "branch", "period", "order", "classification"):
                    if manifest.get(field) != expected_scope.get(field):
                        r02_ok = False
                        rejections.append(f"R02_SCOPE_MISMATCH_{field.upper()}")
        if expected_lot is not None and manifest.get("lot") != expected_lot:
            r02_ok = False
            rejections.append("R02_SCOPE_MISMATCH_LOT")

    # R03: active, non-backdated, non-revoked grant with strict bool flags.
    r03_ok = True
    if not isinstance(grant_ok, bool) or not grant_ok:
        r03_ok = False
        rejections.append("R03_GRANT_INVALID")
    if isinstance(manifest, dict):
        for flag_name, code in (
            ("grant_backdated", "R03_GRANT_BACKDATED"),
            ("grant_revoked", "R03_GRANT_REVOKED"),
        ):
            if flag_name in manifest:
                fval = manifest[flag_name]
                if not isinstance(fval, bool):
                    r03_ok = False
                    rejections.append(f"R03_INVALID_{flag_name.upper()}")
                elif fval:
                    r03_ok = False
                    rejections.append(code)

    # R04: every cell citation/value check must be a strict bool True.
    r04_ok = True
    if isinstance(cell_checks, Mapping):
        values = list(cell_checks.values())
    elif isinstance(cell_checks, Sequence) and not isinstance(cell_checks, (str, bytes)):
        values = list(cell_checks)
    else:
        values = []
    if not values:
        r04_ok = False
        rejections.append("R04_EMPTY_CELL_CHECKS")
    elif not all(isinstance(v, bool) and v for v in values):
        r04_ok = False
        rejections.append("R04_CELL_VALUE_MISMATCH")

    # R05: reproducible model run check must be strict bool True.
    r05_ok = isinstance(model_run_ok, bool) and model_run_ok
    if not r05_ok:
        rejections.append("R05_MODEL_RUN_MISMATCH")

    checks = {
        "R01": r01_ok,
        "R02": r02_ok,
        "R03": r03_ok,
        "R04": r04_ok,
        "R05": r05_ok,
    }
    return {
        "passed": all(checks.values()) and not rejections,
        "checks": checks,
        "rejections": tuple(rejections),
    }


def _check_ulsd_assay_specs(assay: Mapping[str, Any], cloud_limit_mc: int) -> None:
    aid = assay.get("id", "?")
    _require_strict_int(
        f"{aid}.sulfur_micro_ppmw",
        assay.get("sulfur_micro_ppmw"),
        min_value=0,
        max_value=ULSD_MAX_SULFUR_MICRO_PPMW,
    )
    _require_strict_int(
        f"{aid}.flash_mc", assay.get("flash_mc"), min_value=ULSD_MIN_FLASH_MC
    )
    _require_strict_int(
        f"{aid}.cetane_milli", assay.get("cetane_milli"), min_value=ULSD_MIN_CETANE_MILLI
    )
    _require_strict_int(
        f"{aid}.cloud_mc", assay.get("cloud_mc"), max_value=cloud_limit_mc
    )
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
    resolution = _require_exact_non_empty_str(f"{aid}.resolution", assay.get("resolution"))
    _demand(
        resolution == EXPECTED_ASSAY_RESOLUTION,
        f"assay resolution mismatch on {aid}",
    )
    method = _require_exact_non_empty_str(f"{aid}.method", assay.get("method"))
    _demand(
        method == EXPECTED_ASSAY_METHOD,
        f"assay method mismatch on {aid}",
    )


def verify_j29_quality_and_identity(source: Mapping[str, Any]) -> None:
    """Validate ULSD quality specs, lot/customer identity, receipt status, and history isolation."""
    scope = source.get("scope")
    units_ok, unit_reasons = check_unit_scope(scope)
    _demand(units_ok, ",".join(unit_reasons) or "invalid scope")
    assert isinstance(scope, dict)
    for field in ("world", "branch", "period", "order", "customer", "site", "terminal", "commodity", "classification"):
        _require_exact_non_empty_str(f"scope.{field}", scope.get(field))
    _demand(scope["classification"] == CLASSIFICATION, "classification must be SCENARIO_ASSUMPTION")
    _demand(scope["commodity"] == "ULSD", "scope.commodity must be ULSD")
    _demand(
        scope["order"] == _require_exact_non_empty_str("contract.id", source["contract"].get("id")),
        "scope.order must match contract.id",
    )
    _demand(
        scope["site"] == _require_exact_non_empty_str("contract.seller", source["contract"].get("seller")),
        "scope.site must match contract.seller",
    )
    contract_title = _require_exact_non_empty_str("contract.title", source["contract"].get("title"))
    _demand(
        contract_title == EXPECTED_CONTRACT_TITLE,
        "contract identity or status invalid",
    )
    period = scope["period"]
    _demand(
        bool(_PERIOD_YM_RE.fullmatch(period)),
        "scope.period must be exact YYYY-MM",
    )
    _demand(
        period not in FORBIDDEN_COLLISION_PERIODS,
        "period collision with 2026-09 or 2025-12",
    )
    _demand(
        scope["branch"].strip().lower() not in FORBIDDEN_COLLISION_BRANCHES,
        "branch collision with M12 or Scenario B",
    )
    # Bind every event timestamp strictly to scope.period (America/Chicago).
    period_checks: list[tuple[str, Any]] = []
    for key in (
        "contract",
        "rack",
        "lab_order",
        "pending",
        "proposal",
        "invoice",
        "dispute",
        "credit",
        "payment",
    ):
        row = source[key]
        rid = row.get("id", key)
        for ts_field in ("at", "recorded", "delivered"):
            period_checks.append((f"{rid}.{ts_field}", row.get(ts_field)))
    period_checks.extend(
        [
            ("contract.due", source["contract"].get("due")),
            ("lab_order.due", source["lab_order"].get("due")),
            ("proposal.retry", source["proposal"].get("retry")),
            ("credit.effective", source["credit"].get("effective")),
        ]
    )
    for group in ("assays", "schedule", "grants", "loads", "receipts", "positions"):
        for row in source[group]:
            rid = row.get("id", group)
            for ts_field in ("at", "recorded", "delivered"):
                period_checks.append((f"{rid}.{ts_field}", row.get(ts_field)))
            if group == "grants":
                for ts_field in ("valid_from", "valid_until"):
                    period_checks.append((f"{rid}.{ts_field}", row.get(ts_field)))
            elif group == "loads":
                period_checks.append((f"{rid}.start", row.get("start")))
            elif group == "schedule":
                for ts_field in ("first_slot", "second_slot"):
                    period_checks.append((f"{rid}.{ts_field}", row.get(ts_field)))
            elif group == "assays":
                for ts_field in ("sampled", "expected"):
                    period_checks.append((f"{rid}.{ts_field}", row.get(ts_field)))
    for ts_name, ts_val in period_checks:
        ts_dt = _parse_chicago_iso(ts_val, ts_name)
        _demand(
            ts_dt.strftime("%Y-%m") == period,
            f"{ts_name} month must match scope.period ({period})",
        )

    rack = source["rack"]
    expected_lot = _require_exact_non_empty_str("rack.lot", rack.get("lot"))
    _demand(
        expected_lot.strip().upper() not in FORBIDDEN_COLLISION_LOTS,
        "lot collision with LOT-44",
    )
    _demand(
        _require_exact_non_empty_str("lab_order.lot", source["lab_order"].get("lot")) == expected_lot,
        "lab_order lot mismatch",
    )
    cloud_limit_mc = _require_strict_int("rack.cloud_limit_mc", rack.get("cloud_limit_mc"))
    for assay in source["assays"]:
        aid = assay.get("id", "?")
        _demand(
            _require_exact_non_empty_str(f"{aid}.lot", assay.get("lot")) == expected_lot,
            f"assay lot mismatch on {aid}",
        )
        _check_ulsd_assay_specs(assay, cloud_limit_mc)

    for grant in source["grants"]:
        gid = grant.get("id", "?")
        _demand(
            _require_exact_non_empty_str(f"{gid}.lot", grant.get("lot")) == expected_lot,
            f"grant lot mismatch on {gid}",
        )
        _demand(
            _require_exact_non_empty_str(f"{gid}.authority", grant.get("authority"))
            == "laboratory-release",
            f"grant authority mismatch on {gid}",
        )
    loads = source["loads"]
    _demand(len(loads) >= 2, "expected at least 2 loads for split delivery")
    seen_trucks: set[str] = set()
    for idx, load in enumerate(loads):
        lid = _require_exact_non_empty_str(f"loads[{idx}].id", load.get("id"))
        _demand(
            _require_exact_non_empty_str(f"{lid}.lot", load.get("lot")) == expected_lot,
            f"load lot mismatch on {lid}",
        )
        truck_id = _require_exact_non_empty_str(f"{lid}.truck", load.get("truck"))
        _demand(truck_id not in seen_trucks, f"duplicate truck id on {lid}")
        seen_trucks.add(truck_id)
    load0_id = _require_exact_non_empty_str("loads[0].id", loads[0].get("id"))
    load1_id = _require_exact_non_empty_str("loads[1].id", loads[1].get("id"))
    for sched in source["schedule"]:
        sid = _require_exact_non_empty_str("schedule.id", sched.get("id"))
        _demand(
            _require_exact_non_empty_str(f"{sid}.state", sched.get("state")) == "issued",
            f"schedule state not issued on {sid}",
        )
        _demand(
            _require_exact_non_empty_str(f"{sid}.authority", sched.get("authority"))
            == EXPECTED_SCHEDULE_AUTHORITY,
            f"schedule authority mismatch on {sid}",
        )
        _demand(
            sched.get("requires_clearance") is True,
            f"schedule requires_clearance must be True on {sid}",
        )
        _demand(
            _require_strict_int(f"{sid}.first_bbl", sched.get("first_bbl"), min_value=1)
            == _require_strict_int(f"{load0_id}.bbl", loads[0].get("bbl"), min_value=1)
            and _require_strict_int(f"{sid}.second_bbl", sched.get("second_bbl"), min_value=1)
            == _require_strict_int(f"{load1_id}.bbl", loads[1].get("bbl"), min_value=1),
            f"schedule quantities mismatch loads on {sid}",
        )

    expected_customer = scope["customer"]
    for receipt in source["receipts"]:
        rid = receipt.get("id", "?")
        _demand(
            _require_exact_non_empty_str(f"{rid}.status", receipt.get("status")) == "accepted",
            f"receipt not accepted on {rid}",
        )
        _demand(
            _require_exact_non_empty_str(f"{rid}.customer", receipt.get("customer"))
            == expected_customer,
            f"receipt customer mismatch on {rid}",
        )
    _demand(
        _require_exact_non_empty_str("invoice.customer", source["invoice"].get("customer"))
        == expected_customer,
        "invoice customer mismatch",
    )
    _demand(
        _require_exact_non_empty_str("payment.customer", source["payment"].get("customer"))
        == expected_customer,
        "payment customer mismatch",
    )


def _demand(condition: bool, rule: str) -> None:
    if not condition:
        raise ValueError(f"J29 independent check failed: {rule}")


def verify_j29_causality(source: Mapping[str, Any]) -> None:
    """Independently verify event uniqueness, Chicago clocks, and causal links."""
    order, rack = source["contract"], source["rack"]
    request, notice, proposal = source["lab_order"], source["pending"], source["proposal"]
    bill, dispute, credit, payment = (
        source["invoice"],
        source["dispute"],
        source["credit"],
        source["payment"],
    )
    first, revised = source["schedule"]
    grant1, grant2 = source["grants"]
    issued, amended, paid = source["positions"]
    events = [
        order,
        rack,
        request,
        notice,
        proposal,
        bill,
        dispute,
        credit,
        payment,
        first,
        revised,
        grant1,
        grant2,
        issued,
        amended,
        paid,
        *source["assays"],
        *source["loads"],
        *source["receipts"],
    ]
    event_ids = [
        _require_exact_non_empty_str(f"event[{idx}].id", row.get("id"))
        for idx, row in enumerate(events)
    ]
    _demand(len(set(event_ids)) == len(event_ids), "unique sources")
    for row in events:
        at = _parse_chicago_iso(row["at"], f"{row['id']}.at")
        rec = _parse_chicago_iso(row["recorded"], f"{row['id']}.recorded")
        dlv = _parse_chicago_iso(row["delivered"], f"{row['id']}.delivered")
        _demand(at <= rec <= dlv, "source clocks")

    def link(
        parent: Mapping[str, Any],
        action: Mapping[str, Any],
        field: str | None = None,
        when: str = "at",
    ) -> None:
        if field is not None:
            _demand(action[field] == parent["id"], f"wrong {field} on {action['id']}")
        _demand(
            _parse_chicago_iso(parent["delivered"]) <= _parse_chicago_iso(action[when]),
            f"{parent['id']} before {action['id']}",
        )

    link(rack, source["loads"][0], when="start")
    _demand(
        _parse_chicago_iso(request["delivered"]) <= _parse_chicago_iso(request["due"]),
        "LAB-REQ received after due time",
    )
    link(request, notice, "request_id")
    link(request, source["assays"][1], when="sampled")
    link(notice, proposal, "notice")
    link(first, proposal, "prior")
    link(first, revised, "replaces")
    link(proposal, revised)
    link(source["loads"][0], revised)
    link(grant1, grant2, "replaces")
    _demand(first["replaces"] is None and grant1["replaces"] is None, "original authority")
    _demand(
        _parse_chicago_iso(grant1["valid_until"]) == _parse_chicago_iso(grant2["valid_from"]),
        "grant handoff",
    )
    _demand(proposal["retry"] == revised["second_slot"], "proposed slot")
    _demand(request["due"] == source["assays"][1]["expected"], "lab deadline")
    _demand(
        _parse_chicago_iso(request["due"]) <= _parse_chicago_iso(notice["at"]),
        "premature pending notice",
    )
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
        _demand(
            _parse_chicago_iso(receipt["delivered"]) < _parse_chicago_iso(bill["at"]),
            "receipt before invoice",
        )
    for before, after in (
        (bill, issued),
        (issued, dispute),
        (dispute, credit),
        (credit, amended),
        (amended, payment),
        (payment, paid),
    ):
        _demand(
            _parse_chicago_iso(before["delivered"]) < _parse_chicago_iso(after["at"]),
            f"{before['id']} before {after['id']}",
        )
    for sample, grant, plan, load, receipt in zip(
        source["assays"],
        source["grants"],
        source["schedule"],
        source["loads"],
        source["receipts"],
        strict=True,
    ):
        link(rack, sample, when="sampled")
        taken = _parse_chicago_iso(sample["sampled"])
        _demand(taken <= _parse_chicago_iso(sample["at"]), f"{sample['id']} sample after result")
        _demand(
            taken <= _parse_chicago_iso(sample["expected"]),
            f"{sample['id']} sample after expected time",
        )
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
        and _parse_chicago_iso(revised["delivered"])
        < _parse_chicago_iso(first["second_slot"])
        < _parse_chicago_iso(load2["start"]),
        "slot succession",
    )
    _demand(
        _parse_chicago_iso(request["due"]) < _parse_chicago_iso(revised["at"])
        and _parse_chicago_iso(grant1["valid_from"])
        <= _parse_chicago_iso(first["second_slot"])
        < _parse_chicago_iso(grant1["valid_until"])
        and _parse_chicago_iso(first["second_slot"]) < _parse_chicago_iso(source["assays"][1]["at"]),
        "pending at original slot",
    )
    _demand(
        _parse_chicago_iso(receipt1["at"])
        <= _parse_chicago_iso(order["due"])
        < _parse_chicago_iso(receipt2["at"]),
        "missed delivery",
    )
    _demand(
        _parse_chicago_iso(bill["at"])
        <= _parse_chicago_iso(credit["effective"])
        <= _parse_chicago_iso(credit["at"]),
        "credit date",
    )


def verify_j29_tickets_exact(
    source: Mapping[str, Any],
    *,
    allow_partial: bool = False,
) -> Fraction:
    """Reconcile mass and ticket allocations using exact Fractions."""
    if not isinstance(allow_partial, bool):
        raise ValueError(f"allow_partial must be a strict bool, got {allow_partial!r}")
    rack, order, bill = source["rack"], source["contract"], source["invoice"]
    opening_bbl = _require_strict_int("rack.opening_bbl", rack["opening_bbl"], min_value=0)
    min_bbl = _require_strict_int("rack.min_bbl", rack["min_bbl"], min_value=0)
    max_bbl = _require_strict_int("rack.max_bbl", rack["max_bbl"], min_value=opening_bbl)
    _demand(min_bbl <= opening_bbl <= max_bbl, "opening stock")
    max_rate = _require_strict_int("rack.max_bbl_hour", rack["max_bbl_hour"], min_value=1)
    min_transit = _require_strict_int(
        "rack.min_transit_minutes", rack["min_transit_minutes"], min_value=1
    )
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
    for grant, load, receipt in zip(
        source["grants"], source["loads"], source["receipts"], strict=True
    ):
        amount = _require_strict_int(f"{load['id']}.bbl", load["bbl"], min_value=1)
        receipt_bbl = _require_strict_int(f"{receipt['id']}.bbl", receipt["bbl"], min_value=1)
        cap_bbl = _require_strict_int(f"{load['id']}.capacity_bbl", load["capacity_bbl"], min_value=1)
        payload_kg = _require_strict_int(f"{load['id']}.payload_kg", load["payload_kg"], min_value=1)
        max_grant_cap = min(order_bbl, opening_bbl - min_bbl)
        grant_cap = _require_strict_int(
            f"{grant['id']}.cumulative_bbl",
            grant["cumulative_bbl"],
            min_value=prev_cap,
            max_value=max_grant_cap,
        )
        remaining_bbl = _require_strict_int(
            f"{load['id']}.remaining_bbl", load["remaining_bbl"], min_value=min_bbl
        )
        kg = amount * mass_rate
        total_kg += kg
        start = _parse_chicago_iso(load["start"])
        end = _parse_chicago_iso(load["at"])
        arrival = _parse_chicago_iso(receipt["at"])
        _demand(
            amount <= cap_bbl
            and kg <= payload_kg
            and (end - start).total_seconds() * max_rate >= 3600 * amount
            and (arrival - end).total_seconds() >= 60 * min_transit,
            "truck, bay or travel limit",
        )
        loaded_mass_text = _require_exact_non_empty_str(
            f"{load['id']}.loaded_mass_kg", load["loaded_mass_kg"]
        )
        accepted_mass_text = _require_exact_non_empty_str(
            f"{receipt['id']}.accepted_mass_kg", receipt["accepted_mass_kg"]
        )
        _demand(
            amount == receipt_bbl
            and Fraction(loaded_mass_text) == kg == Fraction(accepted_mass_text),
            "ticket mass",
        )
        allowed, after_stock, new_used, _headroom = check_cumulative_release_draw(
            opening_bbl,
            min_bbl,
            opening_bbl - used_bbl,
            used_bbl,
            prev_cap,
            grant_cap,
            amount,
        )
        _demand(allowed and after_stock == remaining_bbl, "prior draws and remaining stock")
        used_bbl = new_used
        prev_cap = grant_cap

        item = allocated.pop(receipt["id"], None)
        _demand(item is not None, "missing allocation")
        assert item is not None
        _demand(
            _require_strict_int("item.bbl", item["bbl"], min_value=1) == amount
            and _require_strict_int("item.cost_cents", item["cost_cents"], min_value=0)
            == amount * cost_rate
            and _require_strict_int("item.revenue_cents", item["revenue_cents"], min_value=0)
            == amount * price_rate,
            "ticket allocation",
        )

    if allow_partial:
        _demand(not allocated, "order reconciliation")
        _demand(
            total_kg > 0 and total_kg <= order_bbl * mass_rate,
            "partial delivery exceeds contract or is empty",
        )
        _demand(
            total_kg % mass_rate == 0,
            "partial delivery must be exact whole barrels",
        )
    else:
        _demand(not allocated and total_kg == order_bbl * mass_rate, "order reconciliation")
    return total_kg


def verify_j29_positions(
    source: Mapping[str, Any],
    *,
    allow_partial: bool = False,
) -> dict[str, dict[str, int]]:
    """Verify balanced postings, separate waiting charges, and all three cutoff views."""
    if not isinstance(allow_partial, bool):
        raise ValueError(f"allow_partial must be a strict bool, got {allow_partial!r}")
    received = source["receipts"]
    contract, invoice = source["contract"], source["invoice"]
    credit, payment = source["credit"], source["payment"]

    planned_freight_cents = _require_strict_int(
        "contract.planned_freight_cents", contract["planned_freight_cents"], min_value=0
    )
    contract_bbl = _require_strict_int("contract.bbl", contract["bbl"], min_value=1)
    due_at = _parse_chicago_iso(contract["due"], "contract.due")
    check_duplicate_charge_guard(source["postings"])
    charge_entries: list[dict[str, Any]] = []
    base_freight_total = 0
    delivered_bbl_total = 0
    for r in received:
        rbbl = _require_strict_int(f"{r['id']}.bbl", r["bbl"], min_value=1)
        rf = _require_strict_int(f"{r['id']}.freight_cents", r["freight_cents"], min_value=0)
        rw = _require_strict_int(f"{r['id']}.waiting_cents", r["waiting_cents"], min_value=0)
        receipt_at = _parse_chicago_iso(r["at"], f"{r['id']}.at")
        if receipt_at <= due_at:
            _demand(rw == 0, f"on-time receipt {r['id']} must not carry waiting_cents")
        else:
            _demand(rw > 0, f"delayed receipt {r['id']} must carry waiting_cents > 0")
        _demand(
            rf * contract_bbl == planned_freight_cents * rbbl,
            f"receipt {r['id']} base freight does not match proportional planned_freight_cents",
        )
        base_freight_total = _safe_add_int("base_freight_total", base_freight_total, rf)
        delivered_bbl_total = _safe_add_int("delivered_bbl_total", delivered_bbl_total, rbbl)
        charge_entries.append(
            {"receipt_id": r["id"], "charge_type": "freight_base", "cents": rf}
        )
        charge_entries.append(
            {"receipt_id": r["id"], "charge_type": "waiting", "cents": rw}
        )
    check_duplicate_charge_guard(charge_entries)
    if allow_partial:
        _demand(
            0 < delivered_bbl_total <= contract_bbl,
            "partial delivered barrels out of range",
        )
    else:
        _demand(delivered_bbl_total == contract_bbl, "full delivery barrels mismatch")
        _demand(
            base_freight_total == planned_freight_cents,
            "base freight total must equal contract.planned_freight_cents (waiting cannot hide inside base freight)",
        )

    agreed_rate = _require_strict_int("contract.agreed_cents_bbl", contract["agreed_cents_bbl"], min_value=0)
    cost_rate = _require_strict_int("contract.cost_cents_bbl", contract["cost_cents_bbl"], min_value=0)
    price_rate = _require_strict_int("invoice.price_cents_bbl", invoice["price_cents_bbl"], min_value=0)
    priced = sum(_require_strict_int(f"{r['id']}.bbl", r["bbl"], min_value=1) * price_rate for r in received)
    net = sum(r["bbl"] * agreed_rate for r in received)
    costs = {r["id"]: r["bbl"] * cost_rate for r in received}
    freight = {r["id"]: r["freight_cents"] + r["waiting_cents"] for r in received}
    _demand(
        priced == _require_strict_int("invoice.total_cents", invoice["total_cents"], min_value=0)
        and _require_strict_int("dispute.contested_cents", source["dispute"]["contested_cents"], min_value=0)
        == _require_strict_int("credit.amount_cents", credit["amount_cents"], min_value=0)
        == priced - net
        and _require_strict_int("payment.amount_cents", payment["amount_cents"], min_value=0) == net,
        "gross to net",
    )

    legs: dict[tuple[str, str, str], int] = {
        (invoice["id"], "receivable", "sales"): priced,
        (credit["id"], "sales", "receivable"): priced - net,
        (payment["id"], "cash", "receivable"): net,
    }
    for receipt in received:
        key = receipt["id"]
        legs[(key, "cost", "inventory")] = costs[key]
        legs[(key, "freight", "payable")] = freight[key]
    for posting in source["postings"]:
        pkey = (posting["source"], posting["debit"], posting["credit"])
        _demand(
            legs.pop(pkey, None) == _require_strict_int("posting.cents", posting["cents"], min_value=0),
            "source account pair",
        )
    _demand(not legs, "missing transaction")

    result: dict[str, dict[str, int]] = {}
    for position, stage in zip(source["positions"], ("issued", "corrected", "paid"), strict=True):
        view = check_decision_view_immutability(source, position["at"])
        _demand(
            position["revision"] == stage
            and view["invoice_visible"]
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
        _demand(
            all(
                _require_strict_int(f"{stage}.{k}", position[k]) == v
                for k, v in amounts.items()
            ),
            f"book {stage}",
        )
        result[stage] = {
            **amounts,
            "base_freight_cents": view["freight_base_cents"],
            "waiting_cents": view["waiting_cents"],
        }
    return result


def replay_j29_delivery(raw: bytes) -> dict[str, Any]:
    """Independent pure-Python replay of J29 canonical ASCII JSON bytes."""
    if not isinstance(raw, bytes):
        raise ValueError("raw must be bytes")
    source = json.loads(raw.decode("ascii"))
    _demand(encode_canonical_ascii(source) == raw, "canonical ASCII JSON")
    _demand(isinstance(source, dict), "source record")
    verify_j29_quality_and_identity(source)
    verify_j29_causality(source)
    accepted_kg = verify_j29_tickets_exact(source)
    books = verify_j29_positions(source)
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
    _demand(isinstance(source, dict), "source record")
    verify_j29_quality_and_identity(source)
    verify_j29_causality(source)
    delivered_kg = verify_j29_tickets_exact(source, allow_partial=True)
    books = verify_j29_positions(source, allow_partial=True)

    rack, contract = source["rack"], source["contract"]
    mass_rate = _mass_rate_kg_per_bbl(rack["specific_gravity_ppm"])
    contract_bbl = _require_strict_int("contract.bbl", contract["bbl"], min_value=1)
    delivered_bbl = int(delivered_kg // mass_rate)
    shortfall_bbl = _safe_add_int("shortfall_bbl", contract_bbl, -delivered_bbl)
    remaining_kg = shortfall_bbl * mass_rate
    paid_book = books["paid"]
    return {
        "contract_bbl": contract_bbl,
        "delivered_bbl": delivered_bbl,
        "shortfall_bbl": shortfall_bbl,
        "service_complete": shortfall_bbl == 0,
        "delivered_kg_fraction": str(delivered_kg),
        "remaining_contract_kg_fraction": str(remaining_kg),
        "mass_rate_kg_per_bbl": str(mass_rate),
        "delivered_base_freight_cents": paid_book["base_freight_cents"],
        "waiting_cents": paid_book["waiting_cents"],
        "transport_total_cents": paid_book["freight_cents"],
        "delivered_revenue_cents": paid_book["revenue_cents"],
        "delivered_cost_cents": paid_book["cost_cents"],
        "books": books,
        "classification": CLASSIFICATION,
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
    total_transport_cents = (
        FREIGHT_LOAD_1_CENTS + WAITING_LOAD_1_CENTS + short_freight + WAITING_LOAD_2_CENTS
    )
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


def _expected_j29_manifest() -> dict[str, Any]:
    return {
        "basis": REQUIRED_BASIS,
        "currency": REQUIRED_CURRENCY,
        "world": WORLD_ID,
        "branch": BRANCH_ID,
        "period": PERIOD_YM,
        "order": ORDER_ID,
        "lot": LOT_ID,
        "classification": CLASSIFICATION,
        "scope_collision": False,
        "grant_backdated": False,
        "grant_revoked": False,
    }


def _verify_grant_chain_ok(source: Any) -> bool:
    """Derive grant validity directly from cumulative draw math, linkage, and delivery times."""
    try:
        if not isinstance(source, Mapping):
            return False
        grants = source["grants"]
        loads = source["loads"]
        assays = source["assays"]
        rack = source["rack"]
        contract = source["contract"]
        if (
            not isinstance(grants, (list, tuple))
            or not isinstance(loads, (list, tuple))
            or not isinstance(assays, (list, tuple))
            or not isinstance(rack, Mapping)
            or not isinstance(contract, Mapping)
        ):
            return False
        if not grants or not loads or len(grants) != len(loads):
            return False

        rack_id = _require_exact_non_empty_str("rack.id", rack.get("id"))
        rack_lot = _require_exact_non_empty_str("rack.lot", rack.get("lot"))
        contract_id = _require_exact_non_empty_str("contract.id", contract.get("id"))
        contract_bbl = _require_strict_int("contract.bbl", contract.get("bbl"), min_value=1)
        all_ids: set[str] = {contract_id}
        if rack_id in all_ids:
            return False
        all_ids.add(rack_id)
        contract_at = _parse_chicago_iso(contract["at"])
        contract_recorded = _parse_chicago_iso(contract["recorded"])
        contract_delivered = _parse_chicago_iso(contract["delivered"])
        if not (contract_at <= contract_recorded <= contract_delivered):
            return False
        scope = source.get("scope")
        if not isinstance(scope, Mapping):
            return False
        if _require_exact_non_empty_str("scope.order", scope.get("order")) != contract_id:
            return False

        opening = _require_strict_int("rack.opening_bbl", rack["opening_bbl"], min_value=0)
        heel = _require_strict_int("rack.min_bbl", rack["min_bbl"], min_value=0)
        max_bbl = _require_strict_int("rack.max_bbl", rack["max_bbl"], min_value=opening)
        if not (heel <= opening <= max_bbl):
            return False
        cloud_limit_mc = _require_strict_int("rack.cloud_limit_mc", rack["cloud_limit_mc"])
        rack_at = _parse_chicago_iso(rack["at"])
        rack_recorded = _parse_chicago_iso(rack["recorded"])
        rack_delivered = _parse_chicago_iso(rack["delivered"])
        if not (rack_at <= rack_recorded <= rack_delivered):
            return False

        assays_by_id: dict[str, Mapping[str, Any]] = {}
        for assay in assays:
            if not isinstance(assay, Mapping):
                return False
            aid = _require_exact_non_empty_str("assay.id", assay.get("id"))
            if aid in all_ids:
                return False
            all_ids.add(aid)
            assays_by_id[aid] = assay

        used = 0
        prev_cap = 0
        prev_grant: Mapping[str, Any] | None = None
        seen_sample_ids: set[str] = set()
        for grant, load in zip(grants, loads, strict=True):
            if not isinstance(grant, Mapping) or not isinstance(load, Mapping):
                return False
            gid = _require_exact_non_empty_str("grant.id", grant.get("id"))
            if gid in all_ids:
                return False
            if grant.get("replaces") == gid:
                return False
            all_ids.add(gid)

            lid = _require_exact_non_empty_str("load.id", load.get("id"))
            if lid in all_ids:
                return False
            all_ids.add(lid)

            if load.get("grant") != gid:
                return False
            if _require_exact_non_empty_str("grant.authority", grant.get("authority")) != "laboratory-release":
                return False
            g_lot = _require_exact_non_empty_str("grant.lot", grant.get("lot"))
            l_lot = _require_exact_non_empty_str("load.lot", load.get("lot"))
            if not (g_lot == l_lot == rack_lot):
                return False
            g_order = _require_exact_non_empty_str("grant.order", grant.get("order"))
            l_order = _require_exact_non_empty_str("load.order", load.get("order"))
            if not (g_order == l_order == contract_id):
                return False

            sample_id = _require_exact_non_empty_str("grant.sample", grant.get("sample"))
            if sample_id in seen_sample_ids:
                return False
            seen_sample_ids.add(sample_id)
            assay = assays_by_id.get(sample_id)
            if assay is None:
                return False
            a_lot = _require_exact_non_empty_str("assay.lot", assay.get("lot"))
            if a_lot != rack_lot:
                return False
            _check_ulsd_assay_specs(assay, cloud_limit_mc)
            assay_sampled = _parse_chicago_iso(assay["sampled"])
            assay_at = _parse_chicago_iso(assay["at"])
            assay_recorded = _parse_chicago_iso(assay["recorded"])
            assay_delivered = _parse_chicago_iso(assay["delivered"])
            if not (rack_delivered <= assay_sampled <= assay_at <= assay_recorded <= assay_delivered):
                return False

            g_at = _parse_chicago_iso(grant["at"])
            g_rec = _parse_chicago_iso(grant["recorded"])
            g_del = _parse_chicago_iso(grant["delivered"])
            g_from = _parse_chicago_iso(grant["valid_from"])
            g_until = _parse_chicago_iso(grant["valid_until"])
            l_start = _parse_chicago_iso(load["start"])
            l_at = _parse_chicago_iso(load["at"])
            l_rec = _parse_chicago_iso(load["recorded"])
            l_del = _parse_chicago_iso(load["delivered"])
            if not (rack_delivered <= l_start and l_at <= l_rec <= l_del):
                return False

            if assay_delivered > g_at or contract_delivered > g_at:
                return False

            if prev_grant is not None:
                if grant.get("replaces") != prev_grant["id"]:
                    return False
                if _parse_chicago_iso(prev_grant["delivered"]) > g_at:
                    return False
                if _parse_chicago_iso(prev_grant["valid_until"]) != g_from:
                    return False
            elif grant.get("replaces") is not None:
                return False

            if not (g_at <= g_rec <= g_del <= l_start):
                return False
            if not (g_at <= g_from <= l_start < l_at <= g_until):
                return False

            max_grant_cap = min(contract_bbl, opening - heel)
            g_cap = _require_strict_int(
                "grant.cumulative_bbl",
                grant["cumulative_bbl"],
                min_value=prev_cap,
                max_value=max_grant_cap,
            )
            l_bbl = _require_strict_int("load.bbl", load["bbl"], min_value=1)
            l_rem = _require_strict_int("load.remaining_bbl", load["remaining_bbl"], min_value=heel)
            allowed, after_stock, new_used, _left = check_cumulative_release_draw(
                opening, heel, opening - used, used, prev_cap, g_cap, l_bbl
            )
            if not allowed or after_stock != l_rem or new_used > contract_bbl:
                return False
            used = new_used
            prev_cap = g_cap
            prev_grant = grant
        return True
    except (ValueError, TypeError, KeyError, AttributeError):
        return False


def run_j29_r01_r05_controls() -> dict[str, Any]:
    """Return one passing sample and one failing negative control for each of R01-R05."""
    source_a = build_j29_delivery_source()
    source_b = build_j29_delivery_source()
    raw_a = encode_canonical_ascii(source_a)
    raw_b = encode_canonical_ascii(source_b)
    digest_a = _sha256_bytes(raw_a)
    digest_b = _sha256_bytes(raw_b)
    replay_a = replay_j29_delivery(raw_a)
    replay_b = replay_j29_delivery(raw_b)

    base_manifest = _expected_j29_manifest()
    base_files = {"j29_delivery.json": digest_a}
    base_expected = dict(base_files)

    expected_mass = str(ORDER_BBL * _mass_rate_kg_per_bbl(SPECIFIC_GRAVITY_PPM))
    expected_net = ORDER_BBL * AGREED_CENTS_BBL
    expected_waiting = WAITING_LOAD_1_CENTS + WAITING_LOAD_2_CENTS

    base_grant_ok = _verify_grant_chain_ok(source_a)
    base_cells = {
        "mass_kg": replay_a["mass_kg_fraction"] == expected_mass,
        "net_cents": replay_a["net_cents"] == expected_net,
        "waiting_cents": replay_a["books"]["paid"]["waiting_cents"] == expected_waiting,
    }
    base_model_ok = (digest_a == digest_b) and (replay_a == replay_b)

    passing = validate_r01_r05_bundle(
        base_manifest,
        base_files,
        base_expected,
        grant_ok=base_grant_ok,
        cell_checks=base_cells,
        model_run_ok=base_model_ok,
        expected_scope=source_a["scope"],
        expected_lot=source_a["rack"]["lot"],
    )

    shrunk_grant_source = copy.deepcopy(source_a)
    shrunk_grant_source["grants"][1]["cumulative_bbl"] = ORDER_BBL - 1
    bad_grant_ok = _verify_grant_chain_ok(shrunk_grant_source)

    bad_cells = {
        "mass_kg": replay_a["mass_kg_fraction"] == expected_mass,
        "net_cents": replay_a["net_cents"] == expected_net,
        "waiting_cents": replay_a["books"]["paid"]["waiting_cents"] == expected_waiting + 1,
    }
    bad_model_ok = (digest_a == _sha256_bytes(b"altered-replay")) and (replay_a == replay_b)

    cases: dict[str, dict[str, Any]] = {
        "R01": {
            "description": "Extra unapproved file in drop must fail closed",
            "expected_passed": False,
            "expected_rule_failed": "R01",
            "result": validate_r01_r05_bundle(
                base_manifest,
                {**base_files, "unlisted_extra.json": "0" * 64},
                base_expected,
                grant_ok=base_grant_ok,
                cell_checks=base_cells,
                model_run_ok=base_model_ok,
                expected_scope=source_a["scope"],
                expected_lot=source_a["rack"]["lot"],
            ),
        },
        "R02": {
            "description": "Wrong unit basis (kg), colliding period, or unrelated manifest must fail closed",
            "expected_passed": False,
            "expected_rule_failed": "R02",
            "result": validate_r01_r05_bundle(
                {**base_manifest, "basis": "kg", "period": "2026-09"},
                base_files,
                base_expected,
                grant_ok=base_grant_ok,
                cell_checks=base_cells,
                model_run_ok=base_model_ok,
                expected_scope=source_a["scope"],
                expected_lot=source_a["rack"]["lot"],
            ),
        },
        "R03": {
            "description": "Shrunk cumulative grant cap must fail closed without relying on backdated flag",
            "expected_passed": False,
            "expected_rule_failed": "R03",
            "result": validate_r01_r05_bundle(
                {**base_manifest, "grant_backdated": False},
                base_files,
                base_expected,
                grant_ok=bad_grant_ok,
                cell_checks=base_cells,
                model_run_ok=base_model_ok,
                expected_scope=source_a["scope"],
                expected_lot=source_a["rack"]["lot"],
            ),
        },
        "R04": {
            "description": "Mismatched cell citation/value must fail closed",
            "expected_passed": False,
            "expected_rule_failed": "R04",
            "result": validate_r01_r05_bundle(
                base_manifest,
                base_files,
                base_expected,
                grant_ok=base_grant_ok,
                cell_checks=bad_cells,
                model_run_ok=base_model_ok,
                expected_scope=source_a["scope"],
                expected_lot=source_a["rack"]["lot"],
            ),
        },
        "R05": {
            "description": "Failed model run reproducibility must fail closed",
            "expected_passed": False,
            "expected_rule_failed": "R05",
            "result": validate_r01_r05_bundle(
                base_manifest,
                base_files,
                base_expected,
                grant_ok=base_grant_ok,
                cell_checks=base_cells,
                model_run_ok=bad_model_ok,
                expected_scope=source_a["scope"],
                expected_lot=source_a["rack"]["lot"],
            ),
        },
    }
    unrelated_manifest = {
        **base_manifest,
        "world": "WORLD-X",
        "period": "2026-05",
        "branch": "BRANCH-X",
        "order": "ORDER-X",
    }
    unrelated_result = validate_r01_r05_bundle(
        unrelated_manifest,
        base_files,
        base_expected,
        grant_ok=base_grant_ok,
        cell_checks=base_cells,
        model_run_ok=base_model_ok,
        expected_scope=source_a["scope"],
        expected_lot=source_a["rack"]["lot"],
    )
    all_controls_ok = (
        passing["passed"]
        and (not unrelated_result["passed"])
        and (unrelated_result["checks"]["R02"] is False)
        and all(
            (c["result"]["passed"] is c["expected_passed"])
            and (c["result"]["checks"][c["expected_rule_failed"]] is False)
            for c in cases.values()
        )
    )
    return {
        "all_controls_ok": all_controls_ok,
        "rehearsal_note": (
            "Synthetic June rehearsal checks bound to source scope. Full signed "
            "exchange agreement evidence (R01-R05) remains OWNER_PENDING."
        ),
        "passing_sample": passing,
        "unrelated_manifest_rejected": not unrelated_result["passed"],
        "unrelated_manifest_result": unrelated_result,
        "failing_controls": cases,
    }


def run_j29_v05_paired_transfer_check() -> dict[str, Any]:
    """Run V05 paired transfer checks for both split ULSD legs plus negative controls."""
    from evaluations.j26_june_ledger import (
        TransferLeg,
        apply_paired_transfer_batch,
        check_paired_transfer_tolerance,
    )

    source = build_j29_delivery_source()
    leg_kg = float(LOAD_MASS_KG_EXACT)
    opening_kg = round(float(OPENING_BBL * _mass_rate_kg_per_bbl(SPECIFIC_GRAVITY_PPM)), 6)
    tank_cap_kg = round(float(MAX_TANK_BBL * _mass_rate_kg_per_bbl(SPECIFIC_GRAVITY_PPM)), 6)
    initial = {
        "TK-REF-A-ULSD": opening_kg,
        "TERM-03": 0.0,
        "TERM-ALT": 0.0,
        CUSTOMER_ID: 0.0,
    }

    # Replenishment legs (refinery tank -> distribution rack TERM-03) have distinct IDs
    # from customer dispatch legs (TERM-03 -> CUSTOMER_ID).
    leg1 = TransferLeg(
        leg_id="LEG-REPL-2901-1",
        movement_id="REPL-2901-1",
        from_node="TK-REF-A-ULSD",
        to_node="TERM-03",
        debit_kg=leg_kg,
        credit_kg=leg_kg,
        transit_delta_kg=0.0,
        loss_kg=0.0,
        sulfur_in_wt_pct=0.0012105,
        sulfur_out_wt_pct=0.0012105,
        destination_capacity_kg=tank_cap_kg,
    )
    leg2 = TransferLeg(
        leg_id="LEG-REPL-2901-2",
        movement_id="REPL-2901-2",
        from_node="TK-REF-A-ULSD",
        to_node="TERM-03",
        debit_kg=leg_kg,
        credit_kg=leg_kg,
        transit_delta_kg=0.0,
        loss_kg=0.0,
        sulfur_in_wt_pct=0.0012137,
        sulfur_out_wt_pct=0.0012137,
        destination_capacity_kg=tank_cap_kg,
    )
    dispatch_leg1 = TransferLeg(
        leg_id="LEG-DISP-2901-1",
        movement_id=source["loads"][0]["id"],
        from_node="TERM-03",
        to_node=CUSTOMER_ID,
        debit_kg=leg_kg,
        credit_kg=leg_kg,
        transit_delta_kg=0.0,
        loss_kg=0.0,
        sulfur_in_wt_pct=0.0012105,
        sulfur_out_wt_pct=0.0012105,
        destination_capacity_kg=tank_cap_kg,
    )
    dispatch_leg2 = TransferLeg(
        leg_id="LEG-DISP-2901-2",
        movement_id=source["loads"][1]["id"],
        from_node="TERM-03",
        to_node=CUSTOMER_ID,
        debit_kg=leg_kg,
        credit_kg=leg_kg,
        transit_delta_kg=0.0,
        loss_kg=0.0,
        sulfur_in_wt_pct=0.0012137,
        sulfur_out_wt_pct=0.0012137,
        destination_capacity_kg=tank_cap_kg,
    )
    passing = apply_paired_transfer_batch(initial, [leg1, leg2, dispatch_leg1, dispatch_leg2])
    residual_kg = (
        opening_kg
        - passing["final_balances_kg"]["TK-REF-A-ULSD"]
        - passing["final_balances_kg"]["TERM-03"]
        - passing["final_balances_kg"][CUSTOMER_ID]
    )
    customer_legs_closed = (
        passing["final_balances_kg"]["TERM-03"] == 0.0
        and check_paired_transfer_tolerance(
            passing["final_balances_kg"][CUSTOMER_ID] - 2.0 * leg_kg, 2.0 * leg_kg
        )
    )
    leg_timestamps = [
        {
            "movement_id": load["id"],
            "receipt_id": receipt["id"],
            "grant_valid_from_utc": _parse_chicago_iso(grant["valid_from"]).astimezone(timezone.utc).isoformat(),
            "start_utc": _parse_chicago_iso(load["start"]).astimezone(timezone.utc).isoformat(),
            "load_finish_utc": _parse_chicago_iso(load["at"]).astimezone(timezone.utc).isoformat(),
            "grant_valid_until_utc": _parse_chicago_iso(grant["valid_until"]).astimezone(timezone.utc).isoformat(),
            "receipt_at_utc": _parse_chicago_iso(receipt["at"]).astimezone(timezone.utc).isoformat(),
        }
        for grant, load, receipt in zip(source["grants"], source["loads"], source["receipts"], strict=True)
    ]
    timestamps_valid = all(
        datetime.fromisoformat(row["grant_valid_from_utc"])
        <= datetime.fromisoformat(row["start_utc"])
        < datetime.fromisoformat(row["load_finish_utc"])
        <= datetime.fromisoformat(row["grant_valid_until_utc"])
        and datetime.fromisoformat(row["load_finish_utc"])
        < datetime.fromisoformat(row["receipt_at_utc"])
        for row in leg_timestamps
    )
    mass_closed = (
        check_paired_transfer_tolerance(residual_kg, 2.0 * leg_kg)
        and customer_legs_closed
        and timestamps_valid
    )

    over_source = apply_paired_transfer_batch(
        {"TK-REF-A-ULSD": leg_kg - 100.0, "TERM-03": 0.0},
        [leg1],
    )
    over_dest = apply_paired_transfer_batch(
        {"TK-REF-A-ULSD": opening_kg, "TERM-03": 0.0},
        [
            TransferLeg(
                leg_id="LEG-OVER-DEST",
                movement_id="MV-OVER-DEST",
                from_node="TK-REF-A-ULSD",
                to_node="TERM-03",
                debit_kg=leg_kg,
                credit_kg=leg_kg,
                transit_delta_kg=0.0,
                loss_kg=0.0,
                sulfur_in_wt_pct=0.00121,
                sulfur_out_wt_pct=0.00121,
                destination_capacity_kg=leg_kg - 10.0,
            )
        ],
    )
    delayed = apply_paired_transfer_batch(
        {"TK-REF-A-ULSD": opening_kg, "TERM-03": 0.0},
        [
            TransferLeg(
                leg_id="LEG-DELAYED",
                movement_id="MV-DELAYED",
                from_node="TK-REF-A-ULSD",
                to_node="TERM-03",
                debit_kg=leg_kg,
                credit_kg=0.0,
                transit_delta_kg=leg_kg,
                loss_kg=0.0,
                sulfur_in_wt_pct=0.00121,
                sulfur_out_wt_pct=0.00121,
                transit_delayed=True,
            )
        ],
    )
    diverted = apply_paired_transfer_batch(
        initial,
        [
            TransferLeg(
                leg_id="LEG-DIVERTED",
                movement_id="MV-DIVERTED",
                from_node="TK-REF-A-ULSD",
                to_node="TERM-03",
                debit_kg=leg_kg,
                credit_kg=leg_kg,
                transit_delta_kg=0.0,
                loss_kg=0.0,
                sulfur_in_wt_pct=0.00121,
                sulfur_out_wt_pct=0.00121,
                diverted_to="TERM-ALT",
            )
        ],
    )
    sulfur_shift = apply_paired_transfer_batch(
        initial,
        [
            TransferLeg(
                leg_id="LEG-SULFUR-SHIFT",
                movement_id="MV-SULFUR",
                from_node="TK-REF-A-ULSD",
                to_node="TERM-03",
                debit_kg=leg_kg,
                credit_kg=leg_kg,
                transit_delta_kg=0.0,
                loss_kg=0.0,
                sulfur_in_wt_pct=0.00121,
                sulfur_out_wt_pct=0.00950,
            )
        ],
    )
    rollback = apply_paired_transfer_batch(
        initial,
        [
            leg1,
            TransferLeg(
                leg_id="LEG-REPL-2901-2-FAIL",
                movement_id="REPL-2901-2",
                from_node="TK-REF-A-ULSD",
                to_node="TERM-03",
                debit_kg=leg_kg,
                credit_kg=leg_kg,
                transit_delta_kg=0.0,
                loss_kg=0.0,
                sulfur_in_wt_pct=0.0012137,
                sulfur_out_wt_pct=0.0012137,
                force_failure="SIMULATED_SECOND_LEG_FAILURE",
            ),
        ],
    )

    all_ok = (
        passing["committed"]
        and mass_closed
        and not over_source["committed"]
        and over_source["failure_reason"] == "INSUFFICIENT_SOURCE_STOCK"
        and not over_dest["committed"]
        and over_dest["failure_reason"] == "DESTINATION_CAPACITY_EXCEEDED"
        and delayed["committed"]
        and len(delayed["in_transit_movements"]) == 1
        and delayed["final_balances_kg"].get("IN_TRANSIT:MV-DELAYED") == leg_kg
        and diverted["committed"]
        and len(diverted["diverted_movements"]) == 1
        and diverted["final_balances_kg"]["TERM-ALT"] == leg_kg
        and not sulfur_shift["committed"]
        and sulfur_shift["failure_reason"] == "SULFUR_CONSERVATION_VIOLATION"
        and not rollback["committed"]
        and rollback["final_balances_kg"] == initial
    )
    return {
        "all_ok": all_ok,
        "passing_batch": passing,
        "mass_closed": mass_closed,
        "customer_legs_closed": customer_legs_closed,
        "customer_leg_timestamps_utc": leg_timestamps,
        "residual_kg": residual_kg,
        "negative_controls": {
            "over_source": over_source,
            "over_dest": over_dest,
            "delayed_leg": delayed,
            "diverted_leg": diverted,
            "sulfur_shift": sulfur_shift,
            "atomic_rollback": rollback,
        },
    }


def _make_recovery_event(
    n: int,
    *,
    bbl: int | None = None,
    source: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    ref_source = build_j29_delivery_source() if source is None else source
    load = ref_source["loads"][n - 1]
    event_bbl = load["bbl"] if bbl is None else bbl
    effective_utc = (
        _parse_chicago_iso(load["at"], f"{load['id']}.at")
        .astimezone(timezone.utc)
        .strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    recorded_utc = (
        _parse_chicago_iso(load["recorded"], f"{load['id']}.recorded")
        .astimezone(timezone.utc)
        .strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    raw = json.dumps(
        {
            "order_id": ref_source["contract"]["id"],
            "load_id": load["id"],
            "bbl": event_bbl,
            "basis": REQUIRED_BASIS,
            "provenance_class": CLASSIFICATION,
            "effective_at_utc": effective_utc,
            "recorded_at_utc": recorded_utc,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return {
        "delivery_key": f"DK-J29-LOAD-{n}",
        "event_id": f"EV-J29-LOAD-{n}",
        "source_system": "j29_rack",
        "branch_id": ref_source["scope"]["branch"],
        "partition_key": ref_source["scope"]["period"],
        "source_sequence": n,
        "source_revision": n,
        "event_type": "DELIVERY_LEG",
        "effective_at_utc": effective_utc,
        "recorded_at_utc": recorded_utc,
        "provenance_class": CLASSIFICATION,
        "payload_json": raw,
        "payload_digest": _sha256_bytes(raw.encode("ascii")),
    }


def _recovery_movement_row(row: Mapping[str, Any]) -> dict[str, Any]:
    parsed = json.loads(row["payload_json"])
    return {
        "delivery_key": row["delivery_key"],
        "event_id": row["event_id"],
        "bbl": parsed["bbl"],
        "effective_at_utc": row["effective_at_utc"],
        "recorded_at_utc": row["recorded_at_utc"],
        "provenance_class": parsed["provenance_class"],
        "payload_json": row["payload_json"],
        "payload_digest": row["payload_digest"],
    }


def _recovery_publish(db: Any, root: Path, version: int, **options: Any) -> dict[str, Any]:
    from lakehouse.delta.publisher import write_delta_table_idempotent

    def sink(
        *,
        table_name: str,
        rows: Sequence[Mapping[str, Any]],
        txn_app_id: str,
        txn_version: int,
    ) -> dict[str, Any]:
        return write_delta_table_idempotent(
            root / table_name,
            [_recovery_movement_row(r) for r in rows],
            txn_app_id=txn_app_id,
            txn_version=txn_version,
        )

    return db.publish_staging_to_delta_idempotent(
        txn_app_id="J29-APP",
        txn_version=version,
        table_name="j29_movements",
        source_system="j29_rack",
        branch_id=BRANCH_ID,
        sink_commit_fn=sink,
        **options,
    )


def _recovery_crash_worker(root: Path, fault: str) -> None:
    from integration.outbox_inbox_service import AtomicStagingInboxService

    db = AtomicStagingInboxService(root / "inbox.db")
    try:
        if db.consume_event(_make_recovery_event(1)).status != "APPLIED":
            raise AssertionError("First J29 leg did not reach inbox")
        try:
            _recovery_publish(db, root, 1, **{fault: True})
        except RuntimeError as exc:
            if (
                fault == "inject_crash_after_pin_before_sink"
                and str(exc) == "INJECTED_CRASH_AFTER_PIN_BEFORE_SINK"
            ):
                os._exit(_RECOVERY_CRASH_EXIT_CODES[fault])
            if (
                fault == "inject_crash_after_sink_before_mark"
                and str(exc) == "INJECTED_CRASH_POINT_2_BEFORE_STAGING_MARK"
            ):
                os._exit(_RECOVERY_CRASH_EXIT_CODES[fault])
            raise
    finally:
        db.close()
    raise AssertionError("Requested crash point was not reached")


def _check_expected_delivery_keys(
    expected_keys: Sequence[str],
    observed_keys: Sequence[str],
) -> dict[str, Any]:
    if not expected_keys:
        return {
            "status": "UNKNOWN",
            "missing_keys": [],
            "extra_keys": sorted(set(observed_keys)),
            "duplicate_keys": sorted(
                k for k in set(observed_keys) if observed_keys.count(k) > 1
            ),
        }
    exp_set = set(expected_keys)
    obs_set = set(observed_keys)
    missing = sorted(exp_set - obs_set)
    extra = sorted(obs_set - exp_set)
    duplicates = sorted(k for k in obs_set if observed_keys.count(k) > 1)
    if missing or extra or duplicates:
        return {
            "status": "BALANCE_WITHHELD",
            "missing_keys": missing,
            "extra_keys": extra,
            "duplicate_keys": duplicates,
        }
    return {
        "status": "COMPLETE",
        "missing_keys": [],
        "extra_keys": [],
        "duplicate_keys": [],
    }


def _inspect_delta_prefix(
    table_dir: Path,
    *,
    expected_log_count: int,
    expected_rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    from deltalake import DeltaTable

    log_dir = table_dir / "_delta_log"
    logs = sorted(log_dir.glob("*.json")) if log_dir.exists() else []
    if len(logs) != expected_log_count:
        return {
            "ok": False,
            "log_count": len(logs),
            "expected_log_count": expected_log_count,
            "reason": "LOG_COUNT_MISMATCH",
        }
    markers: list[list[tuple[str, int]]] = []
    for idx, log_file in enumerate(logs, 1):
        records = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
        txn_markers = [(a["txn"]["appId"], a["txn"]["version"]) for a in records if "txn" in a]
        if txn_markers != [("J29-APP", idx)]:
            return {
                "ok": False,
                "log_count": len(logs),
                "markers": txn_markers,
                "expected_marker": [("J29-APP", idx)],
                "reason": "TXN_MARKER_MISMATCH",
            }
        markers.append(txn_markers)
    if expected_log_count == 0:
        return {"ok": True, "log_count": 0, "markers": [], "row_count": 0}
    snapshot = DeltaTable(str(table_dir), version=expected_log_count - 1)
    actual_rows = snapshot.to_pyarrow_table(engine="datafusion").to_pylist()
    actual_keys = [r["delivery_key"] for r in actual_rows]
    if len(actual_keys) != len(set(actual_keys)):
        return {"ok": False, "reason": "DUPLICATE_DELTA_ROWS", "delivery_keys": actual_keys}
    sort_key = lambda r: r["delivery_key"]
    expected_sorted = sorted(expected_rows, key=sort_key)
    actual_sorted = sorted(actual_rows, key=sort_key)
    rows_match = actual_sorted == expected_sorted
    provenance_ok = all(r.get("provenance_class") == CLASSIFICATION for r in actual_sorted)
    return {
        "ok": rows_match and provenance_ok,
        "log_count": len(logs),
        "markers": markers,
        "row_count": len(actual_rows),
        "rows_match": rows_match,
        "provenance_ok": provenance_ok,
    }


def run_j29_r11_t30_recovery_check(tmp_dir: str | Path | None = None) -> dict[str, Any]:
    """Run real SQLite + Delta recovery checks (R11/T30) with subprocess crash windows."""
    from contextlib import closing
    from integration.outbox_inbox_service import AtomicStagingInboxService

    repo_root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_root) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )

    def execute_in(base: Path) -> dict[str, Any]:
        cases: list[dict[str, Any]] = []
        source = build_j29_delivery_source()
        expected_keys = ["DK-J29-LOAD-1", "DK-J29-LOAD-2"]
        expected_order_clocks = [
            (
                _parse_chicago_iso(load["at"]).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                _parse_chicago_iso(load["recorded"]).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            )
            for load in source["loads"]
        ]
        load2_after_grant2 = (
            _parse_chicago_iso(source["loads"][1]["at"])
            >= _parse_chicago_iso(source["grants"][1]["valid_from"])
        )
        expected_ev1_row = _recovery_movement_row(_make_recovery_event(1, source=source))
        expected_both_rows = [
            expected_ev1_row,
            _recovery_movement_row(_make_recovery_event(2, source=source)),
        ]
        for fault, expected_code in _RECOVERY_CRASH_EXIT_CODES.items():
            for first in (1, 2):
                case_dir = base / f"{fault}_first_{first}"
                case_dir.mkdir(parents=True, exist_ok=True)
                proc = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "evaluations.j29_customer_delivery",
                        str(case_dir),
                        fault,
                    ],
                    cwd=str(repo_root),
                    env=env,
                    timeout=90,
                    check=False,
                )
                crash_code_ok = proc.returncode == expected_code
                table_dir = case_dir / "j29_movements"
                pre_retry_logs = int(expected_code == 82)
                delta_pre = _inspect_delta_prefix(
                    table_dir,
                    expected_log_count=pre_retry_logs,
                    expected_rows=[expected_ev1_row] if pre_retry_logs else [],
                )
                with closing(AtomicStagingInboxService(case_dir / "inbox.db")) as db:
                    ev2_status = db.consume_event(_make_recovery_event(2, source=source)).status
                    r_first = _recovery_publish(db, case_dir, first)["status"]
                    seq_after_first = db.watermarks("j29_rack", BRANCH_ID)["published_seq"]
                    first_expected_logs = 2 if first == 2 else max(pre_retry_logs, 1)
                    delta_after_first = _inspect_delta_prefix(
                        table_dir,
                        expected_log_count=first_expected_logs,
                        expected_rows=(
                            expected_both_rows if first_expected_logs == 2 else [expected_ev1_row]
                        ),
                    )
                    r_second = _recovery_publish(db, case_dir, 3 - first)["status"]
                    published_seq = db.watermarks("j29_rack", BRANCH_ID)["published_seq"]
                    staged_rows = list(
                        db.conn.execute(
                            "SELECT delivery_key, provenance_class, effective_at_utc, recorded_at_utc "
                            "FROM silver_staging WHERE delta_published = 1 ORDER BY staging_id"
                        )
                    )
                    stored_keys = [row[0] for row in staged_rows]
                    staged_prov_ok = all(row[1] == CLASSIFICATION for row in staged_rows)
                    staged_clocks_ok = (
                        [(row[2], row[3]) for row in staged_rows] == expected_order_clocks
                        and load2_after_grant2
                    )
                delta_post = _inspect_delta_prefix(
                    table_dir,
                    expected_log_count=2,
                    expected_rows=expected_both_rows,
                )
                with closing(AtomicStagingInboxService(case_dir / "inbox.db")) as db:
                    reopen_v1 = _recovery_publish(db, case_dir, 1)["status"]
                    reopen_v2 = _recovery_publish(db, case_dir, 2)["status"]
                    changed_status = db.consume_event(_make_recovery_event(1, bbl=999)).status
                delta_reopen = _inspect_delta_prefix(
                    table_dir,
                    expected_log_count=2,
                    expected_rows=expected_both_rows,
                )

                completeness = _check_expected_delivery_keys(expected_keys, stored_keys)
                cases.append(
                    {
                        "fault": fault,
                        "retry_order": [first, 3 - first],
                        "crash_exit_code": proc.returncode,
                        "crash_code_ok": crash_code_ok,
                        "ev2_status": ev2_status,
                        "first_publish_status": r_first,
                        "seq_after_first": seq_after_first,
                        "delta_after_first": delta_after_first,
                        "second_publish_status": r_second,
                        "published_seq": published_seq,
                        "staged_provenance_ok": staged_prov_ok,
                        "staged_clocks_ok": staged_clocks_ok,
                        "delta_pre_retry": delta_pre,
                        "delta_post_retry": delta_post,
                        "delta_after_reopen": delta_reopen,
                        "reopen_v1": reopen_v1,
                        "reopen_v2": reopen_v2,
                        "changed_bytes_status": changed_status,
                        "completeness": completeness,
                        "ok": (
                            crash_code_ok
                            and delta_pre["ok"]
                            and ev2_status == "APPLIED"
                            and r_first == "PUBLISHED"
                            and seq_after_first == first
                            and delta_after_first["ok"]
                            and r_second == (
                                "PUBLISHED" if first == 1 else "IDEMPOTENT_ALREADY_PUBLISHED"
                            )
                            and published_seq == 2
                            and staged_prov_ok
                            and staged_clocks_ok
                            and delta_post["ok"]
                            and reopen_v1 == "IDEMPOTENT_ALREADY_PUBLISHED"
                            and reopen_v2 == "IDEMPOTENT_ALREADY_PUBLISHED"
                            and delta_reopen["ok"]
                            and changed_status == "CONFLICT_QUARANTINED"
                            and completeness["status"] == "COMPLETE"
                        ),
                    }
                )

        # Missing expected leg check (T30 / T59).
        missing_dir = base / "missing_leg_case"
        missing_dir.mkdir(parents=True, exist_ok=True)
        with closing(AtomicStagingInboxService(missing_dir / "inbox.db")) as db:
            db.consume_event(_make_recovery_event(1))
            _recovery_publish(db, missing_dir, 1)
            stored_only_one = [
                row[0]
                for row in db.conn.execute(
                    "SELECT delivery_key FROM silver_staging WHERE delta_published = 1 ORDER BY staging_id"
                )
            ]
        missing_leg_check = _check_expected_delivery_keys(expected_keys, stored_only_one)
        missing_ok = (
            missing_leg_check["status"] == "BALANCE_WITHHELD"
            and missing_leg_check["missing_keys"] == ["DK-J29-LOAD-2"]
        )
        return {
            "all_ok": all(c["ok"] for c in cases) and missing_ok,
            "cases": cases,
            "missing_leg_check": missing_leg_check,
        }

    if tmp_dir is None:
        with tempfile.TemporaryDirectory(prefix="ppc-j29-rec-") as tmp:
            return execute_in(Path(tmp))
    base_path = Path(tmp_dir)
    base_path.mkdir(parents=True, exist_ok=True)
    return execute_in(base_path)


def evaluate_t60_decision_view(
    messages: Sequence[Mapping[str, Any]],
    source: Mapping[str, Any],
    cutoff_iso: str,
) -> dict[str, Any]:
    """Evaluate T60 decision-at-cutoff completeness from raw messages and source records."""
    cutoff = _parse_chicago_iso(cutoff_iso, "cutoff_iso")
    seen_originals: dict[str, Mapping[str, Any]] = {}
    ignored_copies = 0
    for msg in messages:
        if not isinstance(msg, Mapping):
            raise ValueError("T60 message must be a mapping")
        mid = _require_exact_non_empty_str("msg.msg_id", msg.get("msg_id"))
        is_copy = msg.get("is_copy")
        if not isinstance(is_copy, bool):
            raise ValueError(f"msg.is_copy must be a strict bool on {mid}")
        if is_copy:
            ignored_copies += 1
            continue
        if mid in seen_originals:
            raise ValueError(f"Duplicate original msg_id rejected: {mid!r}")
        seen_originals[mid] = msg

    visible_originals: list[str] = []
    late_messages: list[str] = []
    late_objections: list[str] = []
    unseen_objections: list[str] = []
    absent_rationales: list[str] = []
    proposed_instructions: list[str] = []
    has_visible_rationale = False

    for mid, msg in sorted(seen_originals.items()):
        kind = _require_exact_non_empty_str(f"{mid}.kind", msg.get("kind"))
        if kind not in ALLOWED_T60_KINDS:
            raise ValueError(f"Invalid T60 message kind on {mid}: {kind!r}")
        delivered_raw = msg.get("delivered")
        is_before_cutoff = (
            delivered_raw is not None
            and _parse_chicago_iso(delivered_raw, f"{mid}.delivered") < cutoff
        )
        if not is_before_cutoff:
            late_messages.append(mid)
            if kind == "objection":
                # Keep post-cutoff review findings separate so they never mutate
                # the earlier decision view or reliance_complete retroactively.
                late_objections.append(mid)
            continue
        if kind == "objection" and msg.get("seen") is not True:
            unseen_objections.append(mid)
            continue
        if kind == "rationale":
            rationale_text = msg.get("rationale_text")
            if (
                msg.get("present") is not True
                or msg.get("seen") is not True
                or not (isinstance(rationale_text, str) and rationale_text.strip())
            ):
                absent_rationales.append(mid)
                continue
            has_visible_rationale = True
        if kind == "proposal":
            proposed_instructions.append(mid)
            continue
        visible_originals.append(mid)

    decision_view = check_decision_view_immutability(source, cutoff_iso)
    return {
        "cutoff_iso": cutoff_iso,
        "original_count": len(seen_originals),
        "ignored_copies": ignored_copies,
        "visible_originals": tuple(visible_originals),
        "late_messages": tuple(late_messages),
        "late_objections": tuple(late_objections),
        "unseen_objections": tuple(unseen_objections),
        "absent_rationales": tuple(absent_rationales),
        "proposed_instructions": tuple(proposed_instructions),
        "has_visible_rationale": has_visible_rationale,
        "reliance_complete": (
            has_visible_rationale and (not unseen_objections) and (not absent_rationales)
        ),
        "decision_view": decision_view,
    }


def run_j29_t58_t60_checks() -> dict[str, Any]:
    """Run T58 (trace/money), T59 (coverage), and T60 (decision-at-cutoff) checks."""
    source = build_j29_delivery_source()
    order_id = source["contract"]["id"]
    grant_ids = {g["id"] for g in source["grants"]}
    load_ids = {l["id"] for l in source["loads"]}
    receipt_ids = {r["id"] for r in source["receipts"]}
    invoice_id = source["invoice"]["id"]
    credit_id = source["credit"]["id"]

    # T58 forward & backward link verification.
    forward_ok = (
        all(g["order"] == order_id for g in source["grants"])
        and all(l["order"] == order_id and l["grant"] in grant_ids for l in source["loads"])
        and all(r["order"] == order_id and r["load"] in load_ids for r in source["receipts"])
        and source["invoice"]["order"] == order_id
        and {a["receipt"] for a in source["invoice"]["allocations"]} == receipt_ids
        and source["credit"]["invoice"] == invoice_id
        and source["payment"]["invoice"] == invoice_id
        and source["payment"]["credit"] == credit_id
    )
    backward_ok = (
        source["payment"]["credit"] == credit_id
        and source["credit"]["dispute"] == source["dispute"]["id"]
        and source["dispute"]["invoice"] == invoice_id
        and all(
            any(r["id"] == a["receipt"] and r["load"] in load_ids for r in source["receipts"])
            for a in source["invoice"]["allocations"]
        )
    )

    def must_pass_replay(candidate: dict[str, Any]) -> bool:
        try:
            replay_j29_delivery(encode_canonical_ascii(candidate))
            return True
        except ValueError:
            return False

    def must_fail(mutated: dict[str, Any], expected_error: str) -> bool:
        try:
            replay_j29_delivery(encode_canonical_ascii(mutated))
            return False
        except ValueError as exc:
            return expected_error in str(exc)

    baseline_ok = must_pass_replay(source)
    broken_alloc = copy.deepcopy(source)
    broken_alloc["invoice"]["allocations"].pop()
    dup_posting = copy.deepcopy(source)
    dup_posting["postings"].append(dict(dup_posting["postings"][0]))
    dup_delivery_leg = copy.deepcopy(source)
    dup_leg_copy = dict(dup_delivery_leg["loads"][0])
    dup_leg_copy["truck"] = "TRUCK-299"
    dup_delivery_leg["loads"].append(dup_leg_copy)
    over_release = copy.deepcopy(source)
    over_release["grants"][1]["cumulative_bbl"] = ORDER_BBL + 1
    double_credit = copy.deepcopy(source)
    double_credit["postings"].append(
        {"source": "CM-2901", "debit": "sales", "credit": "receivable", "cents": 100_000}
    )
    # Shifting waiting cents into base freight while keeping total transport identical MUST fail replay.
    freight_offset_into_base = copy.deepcopy(source)
    freight_offset_into_base["receipts"][1]["freight_cents"] = 49_500
    freight_offset_into_base["receipts"][1]["waiting_cents"] = 0
    # Shifting base freight into waiting cents MUST also fail replay.
    freight_offset_into_waiting = copy.deepcopy(source)
    freight_offset_into_waiting["receipts"][1]["freight_cents"] = 30_500
    freight_offset_into_waiting["receipts"][1]["waiting_cents"] = 19_000
    # Two 300-bbl loads against a 500-bbl cumulative cap on a 1,000-bbl lot (heel=60).
    load1_ok, after1, used1, _ = check_cumulative_release_draw(1000, 60, 1000, 0, 500, 500, 300)
    load2_ok, after2, used2, _ = check_cumulative_release_draw(1000, 60, after1, used1, 500, 500, 300)
    t58_split_cap_blocked = load1_ok and (not load2_ok) and after2 == 700 and used2 == 300

    t58 = {
        "baseline_ok": baseline_ok,
        "forward_trace_ok": forward_ok,
        "backward_trace_ok": backward_ok,
        "broken_allocation_rejected": baseline_ok and must_fail(broken_alloc, "missing allocation"),
        "duplicate_posting_rejected": (
            baseline_ok and must_fail(dup_posting, "('posting', 'POD-2901-1'")
        ),
        "duplicate_leg_rejected": (
            baseline_ok and must_fail(dup_delivery_leg, "unique sources")
        ),
        "release_beyond_loading_rejected": (
            baseline_ok and must_fail(over_release, "cumulative_bbl must be <=")
        ),
        "double_credit_rejected": (
            baseline_ok and must_fail(double_credit, "('posting', 'CM-2901'")
        ),
        "waiting_hidden_in_base_freight_rejected": (
            baseline_ok and must_fail(freight_offset_into_base, "must carry waiting_cents > 0")
        ),
        "base_freight_shifted_to_waiting_rejected": (
            baseline_ok
            and must_fail(freight_offset_into_waiting, "base freight does not match proportional")
        ),
        "two_300_vs_500_cap_blocked": t58_split_cap_blocked,
    }
    t58["ok"] = all(t58.values())

    # T59 coverage checks against an independent expected population and observed
    # keys extracted from actual source receipts plus explicit NO_ACTIVITY confirmation records.
    expected_pop = ["2026-06-15:POD-2901-1", "2026-06-15:POD-2901-2", "2026-06-16:NO_ACTIVITY"]
    inactive_confirmations = [
        {"date": "2026-06-16", "status": "NO_ACTIVITY", "source": "synthetic-rehearsal-log"}
    ]
    observed_pop = [
        f"{_parse_chicago_iso(r['at']).strftime('%Y-%m-%d')}:{r['id']}"
        for r in source["receipts"]
    ] + [f"{c['date']}:{c['status']}" for c in inactive_confirmations if c["status"] == "NO_ACTIVITY"]
    removed_day = [
        f"{_parse_chicago_iso(r['at']).strftime('%Y-%m-%d')}:{r['id']}"
        for r in source["receipts"]
    ]
    dup_replacement = [
        observed_pop[0],
        observed_pop[0],
        *[f"{c['date']}:{c['status']}" for c in inactive_confirmations if c["status"] == "NO_ACTIVITY"],
    ]
    omitted_pop = [observed_pop[0]]
    t59 = {
        "complete_population": _check_expected_delivery_keys(expected_pop, observed_pop),
        "missing_expectation": _check_expected_delivery_keys([], []),
        "removed_day": _check_expected_delivery_keys(expected_pop, removed_day),
        "duplicate_replacement": _check_expected_delivery_keys(expected_pop, dup_replacement),
        "omitted_population": _check_expected_delivery_keys(expected_pop, omitted_pop),
    }
    t59["ok"] = (
        t59["complete_population"]["status"] == "COMPLETE"
        and t59["missing_expectation"]["status"] == "UNKNOWN"
        and t59["removed_day"]["status"] == "BALANCE_WITHHELD"
        and t59["duplicate_replacement"]["status"] == "BALANCE_WITHHELD"
        and t59["omitted_population"]["status"] == "BALANCE_WITHHELD"
    )

    # T60 decision-at-cutoff evaluated through evaluate_t60_decision_view.
    raw_messages = [
        {
            "msg_id": "M1",
            "is_copy": False,
            "kind": "order",
            "delivered": _stamp("15:30", 14),
            "seen": True,
        },
        {
            "msg_id": "M1",
            "is_copy": True,
            "kind": "order",
            "delivered": _stamp("15:31", 14),
            "seen": True,
        },
        {
            "msg_id": "M2",
            "is_copy": False,
            "kind": "objection",
            "delivered": _stamp("08:20", 16),
            "seen": False,
        },
        {
            "msg_id": "M3",
            "is_copy": False,
            "kind": "rationale",
            "delivered": _stamp("16:00", 15),
            "present": False,
            "seen": False,
            "rationale_text": "",
        },
        {
            "msg_id": "M4",
            "is_copy": False,
            "kind": "proposal",
            "delivered": _stamp("09:06", 15),
            "seen": True,
        },
        {
            "msg_id": "M5",
            "is_copy": False,
            "kind": "payment",
            "delivered": _stamp("13:10", 21),
            "seen": True,
        },
    ]
    issued_eval = evaluate_t60_decision_view(raw_messages, source, _stamp("17:00", 15))
    without_future = evaluate_t60_decision_view(
        [m for m in raw_messages if m["msg_id"] not in ("M2", "M5")],
        source,
        _stamp("17:00", 15),
    )
    t60 = {
        "original_count_ignores_copies": (
            issued_eval["original_count"] == 5 and issued_eval["ignored_copies"] == 1
        ),
        "late_objection_separated": (
            "M2" in issued_eval["late_objections"]
            and "M2" not in issued_eval["unseen_objections"]
            and not issued_eval["decision_view"]["credit_visible"]
        ),
        "future_does_not_change_earlier_reliance": (
            issued_eval["reliance_complete"] == without_future["reliance_complete"]
            and issued_eval["decision_view"] == without_future["decision_view"]
        ),
        "absent_rationale_withheld": "M3" in issued_eval["absent_rationales"],
        "proposal_not_executed_authority": (
            "M4" in issued_eval["proposed_instructions"]
            and "M4" not in issued_eval["visible_originals"]
        ),
        "late_delivery_withheld": (
            "M5" in issued_eval["late_messages"]
            and not issued_eval["decision_view"]["payment_visible"]
        ),
        "reliance_flagged_incomplete": issued_eval["reliance_complete"] is False,
        "evaluation": issued_eval,
    }
    t60["ok"] = all(v for k, v in t60.items() if k != "evaluation")

    return {
        "all_ok": t58["ok"] and t59["ok"] and t60["ok"],
        "T58": t58,
        "T59": t59,
        "T60": t60,
    }


def _resolve_checked_revision() -> tuple[str, bool]:
    repo = Path(__file__).resolve().parents[1]
    try:
        sha = subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        if not _COMMIT_RE.fullmatch(sha):
            raise RuntimeError(f"Unexpected git rev-parse HEAD output: {sha!r}")
        status_out = subprocess.check_output(
            ["git", "-C", str(repo), "status", "--porcelain"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
        return sha, bool(status_out.strip())
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"Failed to resolve checked_revision from git: {exc}") from exc


def build_j29_evidence_package(tmp_dir: str | Path | None = None) -> dict[str, Any]:
    """Assemble the complete J29 evidence envelope outside oracle source bytes."""
    rev_sha, rev_dirty = _resolve_checked_revision()
    source = build_j29_delivery_source()
    raw = encode_canonical_ascii(source)
    replay_result = replay_j29_delivery(raw)
    v05 = run_j29_v05_paired_transfer_check()
    r01_r05 = run_j29_r01_r05_controls()
    r11_t30 = run_j29_r11_t30_recovery_check(tmp_dir=tmp_dir)
    t58_t60 = run_j29_t58_t60_checks()
    short_source = _build_j29_short_delivery_source(120)
    short_raw = encode_canonical_ascii(short_source)
    short_delivery_replay = replay_j29_partial_service(short_raw)
    r_a, r_b = short_source["receipts"]
    short_terms = {
        "qty_a_bbl": r_a["bbl"],
        "qty_b_bbl": r_b["bbl"],
        "agreed_cents_bbl": short_source["contract"]["agreed_cents_bbl"],
        "invoiced_cents_bbl": short_source["invoice"]["price_cents_bbl"],
        "cost_cents_bbl": short_source["contract"]["cost_cents_bbl"],
        "freight_a_cents": r_a["freight_cents"],
        "waiting_a_cents": r_a["waiting_cents"],
        "freight_b_cents": r_b["freight_cents"],
        "waiting_b_cents": r_b["waiting_cents"],
        "replacement_extra_cents_bbl": 500,
        "contract_bbl": short_source["contract"]["bbl"],
        "shortfall_penalty_cents_bbl": 650,
    }
    control_line = {
        "order_id": "ORD-CONTROL-2902",
        "qty_a_bbl": 100,
        "qty_b_bbl": 50,
        "agreed_cents_bbl": 10_400,
        "invoiced_cents_bbl": 10_400,
        "cost_cents_bbl": 8_900,
        "freight_a_cents": 20_000,
        "waiting_a_cents": 0,
        "freight_b_cents": 10_000,
        "waiting_b_cents": 0,
    }
    shared_backcasting_control = {
        "order_id": "ORD-CTRL-01",
        "qty_a_bbl": 100,
        "qty_b_bbl": 100,
        "agreed_cents_bbl": 10_000,
        "invoiced_cents_bbl": 10_000,
        "cost_cents_bbl": 8_500,
        "freight_a_cents": 10_000,
        "waiting_a_cents": 0,
        "freight_b_cents": 10_000,
        "waiting_b_cents": 0,
    }
    full_restoration = compare_before_after_replacement(
        **short_terms,
        replacement_qty_bbl=80,
        control_line=control_line,
    )
    partial_restoration = compare_before_after_replacement(
        **short_terms,
        replacement_qty_bbl=50,
        control_line=control_line,
    )
    shared_control_isolated = compare_before_after_replacement(
        **short_terms,
        replacement_qty_bbl=80,
        control_line=shared_backcasting_control,
    )
    shared_control_check = {
        "order_id": "ORD-CTRL-01",
        "control_line_unchanged": shared_control_isolated["control_line_unchanged"],
        **shared_control_isolated["control_line_after"],
    }
    short_source_sha = _sha256_bytes(short_raw)

    def _substitute_record(tag: str, qty: int, result: dict[str, Any]) -> dict[str, Any]:
        penalty_posted = result["after"]["shortfall_penalty_cents"]
        sub_base_cost = qty * short_terms["cost_cents_bbl"]
        sub_extra_cost = qty * short_terms["replacement_extra_cents_bbl"]
        return {
            "record_id": f"SUB-2901-{tag}",
            "order_id": ORDER_ID,
            "prior_close_id": short_source["positions"][-1]["id"],
            "short_source_bytes_sha256": short_source_sha,
            "classification": CLASSIFICATION,
            "approval_status": APPROVAL_STATUS,
            "branch": f"j29-split-diesel-short-sub{tag}-2026-06",
            "purchase_order_id": f"PO-SUB-2901-{tag}",
            "supplier_lot_id": f"LOT-SUB-2901-{tag}",
            "assay_clearance_id": f"LAB-SUB-2901-{tag}",
            "receipt_id": f"POD-SUB-2901-{tag}",
            "penalty_posting_id": f"PEN-2901-{tag}" if penalty_posted > 0 else None,
            "revised_close_id": f"POS-SUB-2901-{tag}",
            "replacement_qty_bbl": qty,
            "unit_base_cost_cents": short_terms["cost_cents_bbl"],
            "unit_extra_cents": short_terms["replacement_extra_cents_bbl"],
            "penalty_cents_posted": penalty_posted,
            "total_added_cost_less_penalty_cents": result["net_restoration_cost_cents"],
            "premium_less_penalty_cents": result["premium_less_penalty_cents"],
            "postings": [
                {"source": f"INV-SUB-2901-{tag}", "debit": "receivable", "credit": "sales", "cents": qty * short_terms["agreed_cents_bbl"]},
                {"source": f"POD-SUB-2901-{tag}", "debit": "cost", "credit": "payable", "cents": sub_base_cost + sub_extra_cost},
                *(
                    [{"source": f"PEN-2901-{tag}", "debit": "penalty", "credit": "payable", "cents": penalty_posted}]
                    if penalty_posted > 0
                    else []
                ),
            ],
            "revised_close_contribution_cents": result["after"]["contribution_cents"],
        }

    return {
        "issue": "J29 (#148)",
        "classification": CLASSIFICATION,
        "approval_status": APPROVAL_STATUS,
        "governance": {
            "custodians": OWNER_PENDING,
            "signatories": OWNER_PENDING,
            "release_authority": OWNER_PENDING,
            "inspection_permission": OWNER_PENDING,
            "access_grants": OWNER_PENDING,
            "signatures": OWNER_PENDING,
        },
        "distinct_histories_note": (
            "J29 uses June 2026 order ORD-2026-06-ULSD-2901 (LOT-2026-06-ULSD-2901, "
            "branch j29-split-diesel-2026-06) and short-delivery branch "
            f"{SHORT_BRANCH_ID}. Both are kept strictly separate from the "
            "June monthly close (M12), the LOT-44 rehearsal, and the September 2026 "
            "Backcasting trial."
        ),
        "history_scope_note": (
            "Synthetic June 2026 rehearsal order contains no linked historical storm "
            "weather vintage, nomination/reservation records, or contract revision "
            "history. Those records stay separate and OWNER_PENDING."
        ),
        "checked_revision": rev_sha,
        "checked_revision_dirty": rev_dirty,
        "source_bytes_sha256": _sha256_bytes(raw),
        "short_source_bytes_sha256": short_source_sha,
        "checks_not_run": [
            "Real cryptographic signatures (OWNER_PENDING)",
            "Named source custodians and departmental signatories (OWNER_PENDING)",
            "Live access grants and inspection permission (OWNER_PENDING)",
            "Live service qualification against an issued external release (OWNER_PENDING)",
            "Historical storm weather vintage, nomination, and contract revision history (OWNER_PENDING)",
        ],
        "passing_control": {
            "order_id": ORDER_ID,
            "lot_id": LOT_ID,
            "mass_kg_fraction": replay_result["mass_kg_fraction"],
            "net_cents": replay_result["net_cents"],
            "contribution_cents": replay_result["contribution_cents"],
        },
        "shared_backcasting_control": shared_control_check,
        "first_failing_example": {
            "control": "R01",
            "reason": list(r01_r05["failing_controls"]["R01"]["result"]["rejections"]),
        },
        "replay": replay_result,
        "v05_paired_transfers": v05,
        "r01_r05_controls": r01_r05,
        "r11_t30_recovery": r11_t30,
        "t58_t60_checks": t58_t60,
        "short_delivery_replay": short_delivery_replay,
        "partial_service_comparison": {
            "full_restoration": full_restoration,
            "partial_restoration": partial_restoration,
            "substitute_purchase_records": {
                "full_80_bbl": _substitute_record("80", 80, full_restoration),
                "partial_50_bbl": _substitute_record("50", 50, partial_restoration),
            },
        },
    }


if __name__ == "__main__" and len(sys.argv) == 3 and sys.argv[2] in _RECOVERY_CRASH_EXIT_CODES:
    _recovery_crash_worker(Path(sys.argv[1]), sys.argv[2])
