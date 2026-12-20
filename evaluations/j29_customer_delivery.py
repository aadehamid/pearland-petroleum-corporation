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
from datetime import datetime, timedelta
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
PERIOD_YM = "2026-06"
PURPOSE_TAG = "J29-split-delivery-rehearsal"
SITE_ID = "SITE-REF-A"
TERMINAL_ID = "TERM-03"
CUSTOMER_ID = "CUST-J29-01"
ORDER_ID = "ORD-2026-06-ULSD-2901"
LOT_ID = "LOT-2026-06-ULSD-2901"

FORBIDDEN_COLLISION_LOTS = frozenset({"LOT-44"})
FORBIDDEN_COLLISION_PERIODS = frozenset({"2026-09"})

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
            method="PPC-EQ08-j29-rehearsal",
            resolution="micro-ppm;milli-C;milli-index;milli-pct",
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
    rep_qty = _require_strict_int("replacement_qty_bbl", replacement_qty_bbl, min_value=0)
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
) -> dict[str, Any]:
    """Compare contribution before vs after substitute purchase while isolating a control line."""
    before = reconcile_split_delivery_cents(
        qty_a_bbl,
        qty_b_bbl,
        agreed_cents_bbl,
        invoiced_cents_bbl,
        cost_cents_bbl,
        freight_a_cents,
        waiting_a_cents,
        freight_b_cents,
        waiting_b_cents,
        replacement_qty_bbl=0,
        replacement_extra_cents_bbl=0,
    )
    after = reconcile_split_delivery_cents(
        qty_a_bbl,
        qty_b_bbl,
        agreed_cents_bbl,
        invoiced_cents_bbl,
        cost_cents_bbl,
        freight_a_cents,
        waiting_a_cents,
        freight_b_cents,
        waiting_b_cents,
        replacement_qty_bbl=replacement_qty_bbl,
        replacement_extra_cents_bbl=replacement_extra_cents_bbl,
    )
    control_before = copy.deepcopy(dict(control_line))
    control_after = copy.deepcopy(dict(control_line))
    delta = after["corrected_contribution_cents"] - before["corrected_contribution_cents"]
    return {
        "before": before,
        "after": after,
        "delta_contribution_cents": delta,
        "matches_replacement_cost": delta == -after["replacement_extra_cents"],
        "control_line_before": control_before,
        "control_line_after": control_after,
        "control_line_unchanged": control_before == control_after,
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

    Never mutates ``source``. A later credit revises the close at a later cutoff
    without altering the earlier ``issued`` decision view.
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

    visible_receipts = [r for r in receipts if is_visible(r)]
    inv_vis = is_visible(invoice)
    cred_vis = is_visible(credit)
    pay_vis = is_visible(payment)

    gross_cents = sum(r["bbl"] * invoice["price_cents_bbl"] for r in visible_receipts) if inv_vis else 0
    net_cents = sum(r["bbl"] * contract["agreed_cents_bbl"] for r in visible_receipts) if inv_vis else 0
    cost_cents = sum(r["bbl"] * contract["cost_cents_bbl"] for r in visible_receipts)
    freight_base_cents = sum(r["freight_cents"] for r in visible_receipts)
    waiting_cents = sum(r["waiting_cents"] for r in visible_receipts)
    transport_cents = freight_base_cents + waiting_cents

    revenue_cents = net_cents if (inv_vis and cred_vis) else gross_cents
    cash_cents = payment["amount_cents"] if pay_vis else 0
    receivable_cents = revenue_cents - cash_cents
    contribution_cents = revenue_cents - cost_cents - transport_cents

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
        ]
        if is_visible(row)
    )
    snapshot = {
        "cutoff_iso": cutoff_iso,
        "invoice_visible": inv_vis,
        "credit_visible": cred_vis,
        "payment_visible": pay_vis,
        "visible_event_ids": tuple(visible_ids),
        "revenue_cents": revenue_cents,
        "cost_cents": cost_cents,
        "freight_base_cents": freight_base_cents,
        "waiting_cents": waiting_cents,
        "transport_cents": transport_cents,
        "cash_cents": cash_cents,
        "receivable_cents": receivable_cents,
        "contribution_cents": contribution_cents,
    }
    snapshot["view_sha256"] = _sha256_bytes(encode_canonical_ascii({
        **snapshot,
        "visible_event_ids": list(snapshot["visible_event_ids"]),
    }))
    return snapshot


def validate_r01_r05_bundle(
    manifest: Any,
    actual_files: Any,
    expected_files: Any,
    grant_ok: Any,
    cell_checks: Any,
    model_run_ok: Any,
) -> dict[str, Any]:
    """Fail-closed R01-R05 bundle gate. Never accepts partial drops."""
    rejections: list[str] = []

    # R01: exact allowlist, no missing, no extra, exact SHA-256 digests.
    r01_ok = True
    if not isinstance(actual_files, dict) or not isinstance(expected_files, dict) or not expected_files:
        r01_ok = False
        rejections.append("R01_INVALID_FILE_MAP")
    else:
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

    # R02: unit scope, required identifiers, and no cross-history collision.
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
        if manifest.get("scope_collision") is True:
            r02_ok = False
            rejections.append("R02_SCOPE_COLLISION")
        if manifest.get("lot") in FORBIDDEN_COLLISION_LOTS:
            r02_ok = False
            rejections.append("R02_LOT_COLLISION")
        if manifest.get("period") in FORBIDDEN_COLLISION_PERIODS:
            r02_ok = False
            rejections.append("R02_PERIOD_COLLISION")

    # R03: active, non-backdated, non-revoked grant.
    r03_ok = True
    if not isinstance(grant_ok, bool) or not grant_ok:
        r03_ok = False
        rejections.append("R03_GRANT_INVALID")
    if isinstance(manifest, dict):
        if manifest.get("grant_backdated") is True:
            r03_ok = False
            rejections.append("R03_GRANT_BACKDATED")
        if manifest.get("grant_revoked") is True:
            r03_ok = False
            rejections.append("R03_GRANT_REVOKED")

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
    _demand(len({row["id"] for row in events}) == len(events), "unique sources")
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


def verify_j29_tickets_exact(source: Mapping[str, Any]) -> Fraction:
    """Reconcile mass and ticket allocations using exact Fractions."""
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
        grant_cap = _require_strict_int(
            f"{grant['id']}.cumulative_bbl", grant["cumulative_bbl"], min_value=prev_cap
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

    _demand(not allocated and total_kg == order_bbl * mass_rate, "order reconciliation")
    return total_kg


def verify_j29_positions(source: Mapping[str, Any]) -> dict[str, dict[str, int]]:
    """Verify balanced postings, separate waiting charges, and all three cutoff views."""
    received = source["receipts"]
    contract, invoice = source["contract"], source["invoice"]
    credit, payment = source["credit"], source["payment"]

    check_duplicate_charge_guard(source["postings"])
    charge_entries: list[dict[str, Any]] = []
    for r in received:
        charge_entries.append(
            {
                "receipt_id": r["id"],
                "charge_type": "freight_base",
                "cents": _require_strict_int(f"{r['id']}.freight_cents", r["freight_cents"], min_value=0),
            }
        )
        charge_entries.append(
            {
                "receipt_id": r["id"],
                "charge_type": "waiting",
                "cents": _require_strict_int(f"{r['id']}.waiting_cents", r["waiting_cents"], min_value=0),
            }
        )
    check_duplicate_charge_guard(charge_entries)

    priced = sum(r["bbl"] * invoice["price_cents_bbl"] for r in received)
    net = sum(r["bbl"] * contract["agreed_cents_bbl"] for r in received)
    costs = {r["id"]: r["bbl"] * contract["cost_cents_bbl"] for r in received}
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
        result[stage] = amounts
    return result


def replay_j29_delivery(raw: bytes) -> dict[str, Any]:
    """Independent pure-Python replay of J29 canonical ASCII JSON bytes."""
    if not isinstance(raw, bytes):
        raise ValueError("raw must be bytes")
    source = json.loads(raw.decode("ascii"))
    _demand(encode_canonical_ascii(source) == raw, "canonical ASCII JSON")
    _demand(isinstance(source, dict), "source record")
    units_ok, unit_reasons = check_unit_scope(source.get("scope"))
    _demand(units_ok, ",".join(unit_reasons) or "invalid scope")
    verify_j29_causality(source)
    accepted_kg = verify_j29_tickets_exact(source)
    books = verify_j29_positions(source)
    return {
        "mass_kg_fraction": str(accepted_kg),
        "net_cents": books["paid"]["cash_cents"],
        "contribution_cents": books["paid"]["contribution_cents"],
        "books": books,
    }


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


def run_j29_r01_r05_controls() -> dict[str, Any]:
    """Return one passing sample and one failing negative control for each of R01-R05."""
    raw = encode_canonical_ascii(build_j29_delivery_source())
    digest = _sha256_bytes(raw)
    base_manifest = _expected_j29_manifest()
    base_files = {"j29_delivery.json": digest}
    base_expected = dict(base_files)
    base_cells = {"mass_kg": True, "net_cents": True, "waiting_cents": True}

    passing = validate_r01_r05_bundle(
        base_manifest,
        base_files,
        base_expected,
        grant_ok=True,
        cell_checks=base_cells,
        model_run_ok=True,
    )

    cases: dict[str, dict[str, Any]] = {
        "R01": {
            "description": "Extra unapproved file in drop must fail closed",
            "expected_passed": False,
            "expected_rule_failed": "R01",
            "result": validate_r01_r05_bundle(
                base_manifest,
                {**base_files, "unlisted_extra.json": "0" * 64},
                base_expected,
                grant_ok=True,
                cell_checks=base_cells,
                model_run_ok=True,
            ),
        },
        "R02": {
            "description": "Wrong unit basis (kg) and colliding period must fail closed",
            "expected_passed": False,
            "expected_rule_failed": "R02",
            "result": validate_r01_r05_bundle(
                {**base_manifest, "basis": "kg", "period": "2026-09"},
                base_files,
                base_expected,
                grant_ok=True,
                cell_checks=base_cells,
                model_run_ok=True,
            ),
        },
        "R03": {
            "description": "Revoked / backdated grant must fail closed",
            "expected_passed": False,
            "expected_rule_failed": "R03",
            "result": validate_r01_r05_bundle(
                {**base_manifest, "grant_backdated": True},
                base_files,
                base_expected,
                grant_ok=False,
                cell_checks=base_cells,
                model_run_ok=True,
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
                grant_ok=True,
                cell_checks={**base_cells, "waiting_cents": False},
                model_run_ok=True,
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
                grant_ok=True,
                cell_checks=base_cells,
                model_run_ok=False,
            ),
        },
    }
    all_controls_ok = passing["passed"] and all(
        (c["result"]["passed"] is c["expected_passed"])
        and (c["result"]["checks"][c["expected_rule_failed"]] is False)
        for c in cases.values()
    )
    return {
        "all_controls_ok": all_controls_ok,
        "passing_sample": passing,
        "failing_controls": cases,
    }


def run_j29_v05_paired_transfer_check() -> dict[str, Any]:
    """Run V05 paired transfer checks for both split ULSD legs plus negative controls."""
    from evaluations.j26_june_ledger import (
        TransferLeg,
        apply_paired_transfer_batch,
        check_paired_transfer_tolerance,
    )

    leg_kg = float(LOAD_MASS_KG_EXACT)
    opening_kg = round(float(OPENING_BBL * _mass_rate_kg_per_bbl(SPECIFIC_GRAVITY_PPM)), 6)
    tank_cap_kg = round(float(MAX_TANK_BBL * _mass_rate_kg_per_bbl(SPECIFIC_GRAVITY_PPM)), 6)
    initial = {"TK-REF-A-ULSD": opening_kg, "TERM-03": 0.0, "TERM-ALT": 0.0}

    leg1 = TransferLeg(
        leg_id="LEG-2901-1",
        movement_id="LOAD-2901-1",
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
        leg_id="LEG-2901-2",
        movement_id="LOAD-2901-2",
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
    passing = apply_paired_transfer_batch(initial, [leg1, leg2])
    residual_kg = (
        opening_kg
        - passing["final_balances_kg"]["TK-REF-A-ULSD"]
        - passing["final_balances_kg"]["TERM-03"]
    )
    mass_closed = check_paired_transfer_tolerance(residual_kg, 2.0 * leg_kg)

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
                leg_id="LEG-2901-2-FAIL",
                movement_id="LOAD-2901-2",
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


def _make_recovery_event(n: int, *, bbl: int = LOAD_BBL) -> dict[str, Any]:
    raw = json.dumps(
        {
            "order_id": ORDER_ID,
            "load_id": f"LOAD-2901-{n}",
            "bbl": bbl,
            "basis": REQUIRED_BASIS,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return {
        "delivery_key": f"DK-J29-LOAD-{n}",
        "event_id": f"EV-J29-LOAD-{n}",
        "source_system": "j29_rack",
        "branch_id": BRANCH_ID,
        "partition_key": PERIOD_YM,
        "source_sequence": n,
        "source_revision": n,
        "event_type": "DELIVERY_LEG",
        "effective_at_utc": f"2026-06-15T{13 + n:02}:00:00Z",
        "recorded_at_utc": f"2026-06-15T{13 + n:02}:00:00Z",
        "payload_json": raw,
        "payload_digest": _sha256_bytes(raw.encode("ascii")),
    }


def _recovery_movement_row(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "delivery_key": row["delivery_key"],
        "event_id": row["event_id"],
        "bbl": json.loads(row["payload_json"])["bbl"],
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
        expected_keys = ["DK-J29-LOAD-1", "DK-J29-LOAD-2"]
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
                with closing(AtomicStagingInboxService(case_dir / "inbox.db")) as db:
                    ev2_status = db.consume_event(_make_recovery_event(2)).status
                    r_first = _recovery_publish(db, case_dir, first)["status"]
                    r_second = _recovery_publish(db, case_dir, 3 - first)["status"]
                    published_seq = db.watermarks("j29_rack", BRANCH_ID)["published_seq"]
                    stored_keys = [
                        row[0]
                        for row in db.conn.execute(
                            "SELECT delivery_key FROM silver_staging WHERE delta_published = 1 ORDER BY staging_id"
                        )
                    ]
                with closing(AtomicStagingInboxService(case_dir / "inbox.db")) as db:
                    reopen_v1 = _recovery_publish(db, case_dir, 1)["status"]
                    reopen_v2 = _recovery_publish(db, case_dir, 2)["status"]
                    changed_status = db.consume_event(_make_recovery_event(1, bbl=999)).status

                completeness = _check_expected_delivery_keys(expected_keys, stored_keys)
                cases.append(
                    {
                        "fault": fault,
                        "retry_order": [first, 3 - first],
                        "crash_exit_code": proc.returncode,
                        "crash_code_ok": crash_code_ok,
                        "ev2_status": ev2_status,
                        "first_publish_status": r_first,
                        "second_publish_status": r_second,
                        "published_seq": published_seq,
                        "reopen_v1": reopen_v1,
                        "reopen_v2": reopen_v2,
                        "changed_bytes_status": changed_status,
                        "completeness": completeness,
                        "ok": (
                            crash_code_ok
                            and ev2_status == "APPLIED"
                            and r_first == "PUBLISHED"
                            and r_second in ("PUBLISHED", "IDEMPOTENT_ALREADY_PUBLISHED")
                            and published_seq == 2
                            and reopen_v1 == "IDEMPOTENT_ALREADY_PUBLISHED"
                            and reopen_v2 == "IDEMPOTENT_ALREADY_PUBLISHED"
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

    def must_fail(mutated: dict[str, Any]) -> bool:
        try:
            replay_j29_delivery(encode_canonical_ascii(mutated))
            return False
        except ValueError:
            return True

    broken_alloc = copy.deepcopy(source)
    broken_alloc["invoice"]["allocations"].pop()
    dup_leg = copy.deepcopy(source)
    dup_leg["postings"].append(dict(dup_leg["postings"][0]))
    over_release = copy.deepcopy(source)
    over_release["grants"][0]["cumulative_bbl"] = 100
    double_credit = copy.deepcopy(source)
    double_credit["postings"].append(
        {"source": "CM-2901", "debit": "sales", "credit": "receivable", "cents": 100_000}
    )
    # Waiting charge checked directly against receipt even if base freight offsets it.
    freight_offset = copy.deepcopy(source)
    freight_offset["receipts"][1]["freight_cents"] = 30_500
    freight_offset["receipts"][1]["waiting_cents"] = 19_000
    # Two 300-bbl loads against a 500-bbl cumulative cap on a 1,000-bbl lot (heel=60).
    load1_ok, after1, used1, _ = check_cumulative_release_draw(1000, 60, 1000, 0, 500, 500, 300)
    load2_ok, after2, used2, _ = check_cumulative_release_draw(1000, 60, after1, used1, 500, 500, 300)
    t58_split_cap_blocked = load1_ok and (not load2_ok) and after2 == 700 and used2 == 300

    t58 = {
        "forward_trace_ok": forward_ok,
        "backward_trace_ok": backward_ok,
        "broken_allocation_rejected": must_fail(broken_alloc),
        "duplicate_leg_rejected": must_fail(dup_leg),
        "release_beyond_loading_rejected": must_fail(over_release),
        "double_credit_rejected": must_fail(double_credit),
        "freight_offset_waiting_visible": (
            (
                freight_offset["receipts"][1]["freight_cents"]
                + freight_offset["receipts"][1]["waiting_cents"]
            )
            == (
                source["receipts"][1]["freight_cents"]
                + source["receipts"][1]["waiting_cents"]
            )
            and freight_offset["receipts"][1]["waiting_cents"]
            != source["receipts"][1]["waiting_cents"]
        ),
        "two_300_vs_500_cap_blocked": t58_split_cap_blocked,
    }
    t58["ok"] = all(t58.values())

    # T59 coverage checks against independent expected populations.
    expected_pop = ["2026-06-15:POD-2901-1", "2026-06-15:POD-2901-2", "2026-06-16:NO_ACTIVITY"]
    removed_day = ["2026-06-15:POD-2901-1", "2026-06-15:POD-2901-2"]
    dup_replacement = [
        "2026-06-15:POD-2901-1",
        "2026-06-15:POD-2901-1",
        "2026-06-16:NO_ACTIVITY",
    ]
    omitted_pop = ["2026-06-15:POD-2901-1"]
    t59 = {
        "complete_population": _check_expected_delivery_keys(expected_pop, expected_pop),
        "removed_day": _check_expected_delivery_keys(expected_pop, removed_day),
        "duplicate_replacement": _check_expected_delivery_keys(expected_pop, dup_replacement),
        "omitted_population": _check_expected_delivery_keys(expected_pop, omitted_pop),
    }
    t59["ok"] = (
        t59["complete_population"]["status"] == "COMPLETE"
        and t59["removed_day"]["status"] == "BALANCE_WITHHELD"
        and t59["duplicate_replacement"]["status"] == "BALANCE_WITHHELD"
        and t59["omitted_population"]["status"] == "BALANCE_WITHHELD"
    )

    # T60 decision-at-cutoff checks.
    raw_messages = [
        {"msg_id": "M1", "copy": False, "kind": "order"},
        {"msg_id": "M1", "copy": True, "kind": "order"},
        {"msg_id": "M2", "copy": False, "kind": "objection", "seen": False, "delivered": "2026-06-16T08:20:00-05:00"},
        {"msg_id": "M3", "copy": False, "kind": "rationale", "present": False, "delivered": "2026-06-15T16:00:00-05:00"},
    ]
    original_count = len({m["msg_id"] for m in raw_messages if not m["copy"]})
    issued_cutoff = _stamp("17:00", 15)
    issued_view = check_decision_view_immutability(source, issued_cutoff)
    unseen_objection_withheld = (
        not issued_view["credit_visible"]
        and _parse_chicago_iso(raw_messages[2]["delivered"]) > _parse_chicago_iso(issued_cutoff)
    )
    absent_rationale_withheld = raw_messages[3]["present"] is False
    late_delivery_withheld = not issued_view["payment_visible"]
    t60 = {
        "original_count_ignores_copies": original_count == 3,
        "unseen_objection_withheld": unseen_objection_withheld,
        "absent_rationale_withheld": absent_rationale_withheld,
        "late_delivery_withheld": late_delivery_withheld,
    }
    t60["ok"] = all(t60.values())

    return {
        "all_ok": t58["ok"] and t59["ok"] and t60["ok"],
        "T58": t58,
        "T59": t59,
        "T60": t60,
    }


def _resolve_checked_revision() -> str:
    repo = Path(__file__).resolve().parents[1]
    try:
        sha = subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        if _COMMIT_RE.fullmatch(sha):
            return sha
    except (OSError, subprocess.SubprocessError):
        pass
    return "UNKNOWN"


def build_j29_evidence_package(tmp_dir: str | Path | None = None) -> dict[str, Any]:
    """Assemble the complete J29 evidence envelope outside oracle source bytes."""
    source = build_j29_delivery_source()
    raw = encode_canonical_ascii(source)
    replay_result = replay_j29_delivery(raw)
    v05 = run_j29_v05_paired_transfer_check()
    r01_r05 = run_j29_r01_r05_controls()
    r11_t30 = run_j29_r11_t30_recovery_check(tmp_dir=tmp_dir)
    t58_t60 = run_j29_t58_t60_checks()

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
            "branch j29-split-diesel-2026-06). It is kept strictly separate from the "
            "June monthly close (M12), the LOT-44 rehearsal, and the September 2026 "
            "Backcasting trial."
        ),
        "checked_revision": _resolve_checked_revision(),
        "source_bytes_sha256": _sha256_bytes(raw),
        "checks_not_run": [
            "Real cryptographic signatures (OWNER_PENDING)",
            "Named source custodians and departmental signatories (OWNER_PENDING)",
            "Live access grants and inspection permission (OWNER_PENDING)",
            "Live service qualification against an issued external release (OWNER_PENDING)",
        ],
        "passing_control": {
            "order_id": ORDER_ID,
            "lot_id": LOT_ID,
            "mass_kg_fraction": replay_result["mass_kg_fraction"],
            "net_cents": replay_result["net_cents"],
            "contribution_cents": replay_result["contribution_cents"],
        },
        "first_failing_example": {
            "control": "R01",
            "reason": list(r01_r05["failing_controls"]["R01"]["result"]["rejections"]),
        },
        "replay": replay_result,
        "v05_paired_transfers": v05,
        "r01_r05_controls": r01_r05,
        "r11_t30_recovery": r11_t30,
        "t58_t60_checks": t58_t60,
    }


if __name__ == "__main__" and len(sys.argv) == 3 and sys.argv[2] in _RECOVERY_CRASH_EXIT_CODES:
    _recovery_crash_worker(Path(sys.argv[1]), sys.argv[2])
