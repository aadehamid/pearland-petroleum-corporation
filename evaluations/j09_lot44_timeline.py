#!/usr/bin/env python3
"""J09 / Issue #130: LOT-44 movement, release, and restated document timeline replay.

Provides pure-Python, stdlib-only top-level helpers for reconstructing the canonical
Scenario B (`LOT-44`, `TK-101H`, `scn-b-s2`) evidence timeline across:
- `S2-M1` with recipient- and channel-scoped delivery receipts:
  - `Planner` / `erp-feed` at `2026-06-15T08:05:00Z` (matching `world_export_bundle_v2.py`)
  - `Analyst` / `ece-interop` at `2026-06-15T08:10:00Z` (matching `wp7a_sibling_runtime_interop.py`)
  - `Operator` / `workspace` with no receipt (fails closed as `UNRESOLVED`)
- `S2-P1`, `S2-L1`, `S2-P2`, `S2-L2` from Scenario B (`evaluations/scenario_b_slice.py`)
- Restated document `S2-DOC-PDF-1` (`effective=08:00Z`, `recorded=13:05Z`,
  `published=13:10Z`, `delivered=13:15Z`, `indexed=13:16Z`)

The timeline, equation constants and timestamp parser need only the standard library
so CrossHair can import and check this module directly with `--no-project --python 3.12`.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import math
from types import MappingProxyType
from typing import Any, Iterable, Mapping, Sequence

from evaluations.scenario_b_movement import (
    BRANCH as J09_BRANCH_ID, LOT as J09_LOT_ID, MOVEMENT as J09_MOVEMENT_ID,
    QUANTITY_BBL as J09_PHYSICAL_BBL, TANK as J09_TANK_ID, VOLUME as J09_VOLUME,
    NOMINAL_CRUDE_BPD as J09_NOMINAL_CRUDE_BPD, ece_movement, erp_movement, same_quantity, supported_measurement,
)
from generators.equations import _is_finite_real
from lakehouse.delta.reader_as_of import parse_utc_timestamp

MINUTES_PER_DAY = 1440.0

J09_MOVEMENT_SUBJECT_KEY = "movement:TK-101H:LOT-44:S2-M1"
J09_ASSAY_SUBJECT_KEY = "assay:TK-101H:LOT-44"
J09_RELEASE_SUBJECT_KEY = "release:TK-101H:LOT-44"
J09_DOCUMENT_SUBJECT_KEY = "document:TK-101H:LOT-44:S2-DOC-PDF-1"

REQUIRED_D01_FIELDS: tuple[str, ...] = (
    "lot_id",
    "movement_id",
    "sample_id",
    "disposition_id",
    "revision_ordinal",
    "recipient_role",
    "channel",
    "receipt_id",
    "effective_at_utc",
    "recorded_at_utc",
    "published_at_utc",
    "delivered_at_utc",
    "indexed_at_utc",
    "source",
    "branch_id",
    "time_zone",
    "units",
)

_DOCUMENT_REQUIRED_INSTANTS: tuple[str, ...] = (
    "effective_at_utc",
    "recorded_at_utc",
    "published_at_utc",
    "delivered_at_utc",
)


def _parse_utc_or_none(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return parse_utc_timestamp(value)
    except ValueError:
        return None


def resolve_movement_receipt_visibility(
    delivered_at_utc: str | None,
    cutoff_utc: str,
    *,
    has_receipt: bool,
    channel_matches: bool,
) -> str:
    """Return `RESOLVED` iff receipt exists, channel matches, and valid UTC delivery <= cutoff."""
    if has_receipt is not True or channel_matches is not True:
        return "UNRESOLVED"
    return _receipt_status(_parse_utc_or_none(delivered_at_utc), _parse_utc_or_none(cutoff_utc))


def _receipt_status(delivered_dt: datetime | None, cutoff_dt: datetime | None) -> str:
    if delivered_dt is None or cutoff_dt is None:
        return "UNRESOLVED"
    return "RESOLVED" if delivered_dt <= cutoff_dt else "UNRESOLVED"


def _has_monotonic_lifecycle(
    recorded_dt: datetime,
    published_dt: datetime,
    delivered_dt: datetime,
    indexed_dt: datetime | None,
) -> bool:
    if not (recorded_dt <= published_dt <= delivered_dt):
        return False
    if indexed_dt is not None and delivered_dt > indexed_dt:
        return False
    return True


def is_document_visible_as_of(
    record: Mapping[str, Any],
    cutoff_utc: str,
    *,
    require_indexed: bool = True,
    has_receipt: bool = True,
    authorized: bool = True,
) -> bool:
    """Require a receipt and an ordered lifecycle. Search trails delivery by at least one minute."""
    if (
        not isinstance(record, Mapping)
        or not isinstance(require_indexed, bool)
        or has_receipt is not True
        or authorized is not True
    ):
        return False

    cutoff_dt = _parse_utc_or_none(cutoff_utc)
    if cutoff_dt is None:
        return False

    parsed: dict[str, datetime] = {}
    for field in _DOCUMENT_REQUIRED_INSTANTS:
        dt = _parse_utc_or_none(record.get(field))
        if dt is None or dt > cutoff_dt:
            return False
        parsed[field] = dt

    raw_indexed = record.get("indexed_at_utc")
    indexed_dt: datetime | None = None
    if require_indexed:
        indexed_dt = _parse_utc_or_none(raw_indexed)
        if indexed_dt is None or indexed_dt > cutoff_dt:
            return False
        if indexed_dt - parsed["delivered_at_utc"] < timedelta(minutes=1):
            return False
    elif raw_indexed is not None:
        indexed_dt = _parse_utc_or_none(raw_indexed)
        if indexed_dt is None:
            return False

    return _has_monotonic_lifecycle(
        parsed["recorded_at_utc"],
        parsed["published_at_utc"],
        parsed["delivered_at_utc"],
        indexed_dt,
    )


def compute_lot_cover(usable_bbl: float, nominal_bpd: float) -> tuple[float, float]:
    """Compute exact `(cover_days, cover_minutes)`, failing closed to `(0.0, 0.0)` on bad input."""
    if not _is_finite_real(usable_bbl) or not _is_finite_real(nominal_bpd):
        return (0.0, 0.0)
    usable = float(usable_bbl)
    denom = float(nominal_bpd)
    if usable < 0.0 or denom <= 0.0:
        return (0.0, 0.0)
    if usable == 0.0:
        return (0.0, 0.0)
    try:
        cover_days = usable / denom
        cover_minutes = cover_days * MINUTES_PER_DAY
    except (OverflowError, ZeroDivisionError, ValueError, TypeError):
        return (0.0, 0.0)
    if not math.isfinite(cover_days) or not math.isfinite(cover_minutes):
        return (0.0, 0.0)
    if cover_days < 0.0 or cover_minutes < 0.0:
        return (0.0, 0.0)
    return (cover_days, cover_minutes)


def _record_is_visible(record: Mapping[str, Any], cutoff_dt: datetime) -> bool:
    parsed: dict[str, datetime] = {}
    for field in (*_DOCUMENT_REQUIRED_INSTANTS, "indexed_at_utc"):
        dt = _parse_utc_or_none(record.get(field))
        if dt is None or dt > cutoff_dt:
            return False
        parsed[field] = dt
    return _has_monotonic_lifecycle(
        parsed["recorded_at_utc"],
        parsed["published_at_utc"],
        parsed["delivered_at_utc"],
        parsed["indexed_at_utc"],
    )


def _freeze_record(record: Mapping[str, Any]) -> Mapping[str, Any]:
    return MappingProxyType(dict(record))


def _receipt(movement: dict[str, Any], amount: str, role: str, channel: str,
             receipt_id: str, source: str) -> dict[str, Any]:
    # The export supplies the measurement and delivery time. Roles, channel
    # assignments and receipt identifiers belong to this synthetic exercise.
    fields = movement.copy()
    fields.pop("event_type", None)
    fields["physical_bbl"] = fields.pop(amount)
    return {
        **fields,
        "record_id": f"{J09_MOVEMENT_ID}@{channel}",
        "source_id": J09_MOVEMENT_ID,
        "record_type": "MOVEMENT_RECEIPT",
        "subject_key": J09_MOVEMENT_SUBJECT_KEY,
        "sample_id": "S2-SMP-1",
        "disposition_id": "DISP-S2-RECEIPT-HOLD",
        "revision_ordinal": 1,
        "recipient_role": role,
        "channel": channel,
        "receipt_id": receipt_id,
        "indexed_at_utc": fields["delivered_at_utc"],
        "source": source,
        "time_zone": "UTC",
    }


def build_j09_lot44_timeline_records() -> dict[str, Any]:
    """Build canonical D01-attributed J09 timeline records and movement receipt rows for LOT-44."""
    s2_m1_erp = _receipt(erp_movement(), "receipt_bbl", "Planner", "erp-feed",
                         "S2-M1-RCPT-ERP-01", "evaluations/world_export_bundle_v2.py")
    s2_m1_ece = _receipt(ece_movement(), "volume_bbl", "Analyst", "ece-interop",
                         "S2-M1-RCPT-ECE-01", "evaluations/wp7a_sibling_runtime_interop.py")
    s2_p1 = {
        "record_id": "S2-P1",
        "source_id": "S2-P1",
        "record_type": "ASSAY_PUBLICATION",
        "subject_key": J09_ASSAY_SUBJECT_KEY,
        "lot_id": J09_LOT_ID,
        "movement_id": J09_MOVEMENT_ID,
        "sample_id": "S2-SMP-1",
        "disposition_id": "DISP-S2-1",
        "revision_ordinal": 1,
        "recipient_role": "Planner",
        "channel": "workspace",
        "receipt_id": "S2-R1",
        "effective_at_utc": "2026-06-15T08:00:00Z",
        "recorded_at_utc": "2026-06-15T09:00:00Z",
        "published_at_utc": "2026-06-15T09:20:00Z",
        "delivered_at_utc": "2026-06-15T09:30:00Z",
        "indexed_at_utc": "2026-06-15T09:30:00Z",
        "source": "evaluations/scenario_b_slice.py",
        "branch_id": J09_BRANCH_ID,
        "time_zone": "UTC",
        "units": "wt%",
        "disposition_status": "QUALITY_HOLD",
        "tank_id": J09_TANK_ID,
        "provenance_class": "SYNTHETIC",
    }
    s2_l1 = {
        "record_id": "S2-L1",
        "source_id": "S2-L1",
        "record_type": "ANALYTICAL_RELEASE",
        "subject_key": J09_RELEASE_SUBJECT_KEY,
        "lot_id": J09_LOT_ID,
        "movement_id": J09_MOVEMENT_ID,
        "sample_id": "S2-SMP-1",
        "disposition_id": "DISP-S2-1",
        "revision_ordinal": 1,
        "recipient_role": "Planner",
        "channel": "workspace",
        "receipt_id": "S2-L1-RCPT",
        "effective_at_utc": "2026-06-15T09:40:00Z",
        "recorded_at_utc": "2026-06-15T09:40:00Z",
        "published_at_utc": "2026-06-15T09:45:00Z",
        "delivered_at_utc": "2026-06-15T09:50:00Z",
        "indexed_at_utc": "2026-06-15T09:50:00Z",
        "source": "evaluations/scenario_b_slice.py",
        "branch_id": J09_BRANCH_ID,
        "time_zone": "UTC",
        "units": "days",
        "disposition_status": "QUALITY_HOLD",
        "tank_id": J09_TANK_ID,
        "provenance_class": "DERIVED",
    }
    s2_p2 = {
        "record_id": "S2-P2",
        "source_id": "S2-P2",
        "record_type": "ASSAY_PUBLICATION",
        "subject_key": J09_ASSAY_SUBJECT_KEY,
        "lot_id": J09_LOT_ID,
        "movement_id": J09_MOVEMENT_ID,
        "sample_id": "S2-SMP-2",
        "disposition_id": "DISP-S2-2",
        "revision_ordinal": 2,
        "recipient_role": "Planner",
        "channel": "workspace",
        "receipt_id": "S2-R2",
        "effective_at_utc": "2026-06-15T08:00:00Z",
        "recorded_at_utc": "2026-06-15T12:00:00Z",
        "published_at_utc": "2026-06-15T12:30:00Z",
        "delivered_at_utc": "2026-06-15T13:00:00Z",
        "indexed_at_utc": "2026-06-15T13:00:00Z",
        "source": "evaluations/scenario_b_slice.py",
        "branch_id": J09_BRANCH_ID,
        "time_zone": "UTC",
        "units": "wt%",
        "disposition_status": "RELEASE",
        "supersedes": "S2-P1",
        "tank_id": J09_TANK_ID,
        "provenance_class": "SYNTHETIC",
    }
    s2_l2 = {
        "record_id": "S2-L2",
        "source_id": "S2-L2",
        "record_type": "ANALYTICAL_RELEASE",
        "subject_key": J09_RELEASE_SUBJECT_KEY,
        "lot_id": J09_LOT_ID,
        "movement_id": J09_MOVEMENT_ID,
        "sample_id": "S2-SMP-2",
        "disposition_id": "DISP-S2-2",
        "revision_ordinal": 2,
        "recipient_role": "Planner",
        "channel": "workspace",
        "receipt_id": "S2-L2-RCPT",
        "effective_at_utc": "2026-06-15T13:05:00Z",
        "recorded_at_utc": "2026-06-15T13:05:00Z",
        "published_at_utc": "2026-06-15T13:10:00Z",
        "delivered_at_utc": "2026-06-15T13:15:00Z",
        "indexed_at_utc": "2026-06-15T13:15:00Z",
        "source": "evaluations/scenario_b_slice.py",
        "branch_id": J09_BRANCH_ID,
        "time_zone": "UTC",
        "units": "days",
        "disposition_status": "RELEASE",
        "supersedes": "S2-L1",
        "tank_id": J09_TANK_ID,
        "provenance_class": "DERIVED",
    }
    s2_doc_pdf_1 = {
        "record_id": "S2-DOC-PDF-1",
        "source_id": "S2-DOC-PDF-1",
        "record_type": "RESTATED_DOCUMENT",
        "subject_key": J09_DOCUMENT_SUBJECT_KEY,
        "lot_id": J09_LOT_ID,
        "movement_id": J09_MOVEMENT_ID,
        "sample_id": "S2-SMP-2",
        "disposition_id": "DISP-S2-2",
        "revision_ordinal": 2,
        "recipient_role": "Planner",
        "channel": "workspace",
        "receipt_id": "S2-DOC-PDF-1-RCPT",
        "effective_at_utc": "2026-06-15T08:00:00Z",
        "recorded_at_utc": "2026-06-15T13:05:00Z",
        "published_at_utc": "2026-06-15T13:10:00Z",
        "delivered_at_utc": "2026-06-15T13:15:00Z",
        "indexed_at_utc": "2026-06-15T13:16:00Z",
        "source": "synthetic-document-store/S2-DOC-PDF-1.pdf",
        "branch_id": J09_BRANCH_ID,
        "time_zone": "UTC",
        "units": "document",
        "tank_id": J09_TANK_ID,
        "provenance_class": "SYNTHETIC",
    }

    movement_receipts = [
        dict(s2_m1_erp, has_receipt=True, channel_matches=True),
        dict(s2_m1_ece, has_receipt=True, channel_matches=True),
        {
            "movement_id": J09_MOVEMENT_ID,
            "lot_id": J09_LOT_ID,
            "recipient_role": "Operator",
            "channel": "workspace",
            "receipt_id": None,
            "delivered_at_utc": None,
            "has_receipt": False,
            "channel_matches": False,
            "source": "evaluations/j09_lot44_timeline.py",
        },
    ]

    return {
        "branch_id": J09_BRANCH_ID,
        "lot_id": J09_LOT_ID,
        "movement_id": J09_MOVEMENT_ID,
        "physical_bbl": J09_PHYSICAL_BBL,
        "nominal_bpd": J09_NOMINAL_CRUDE_BPD,
        "records": [s2_m1_erp, s2_m1_ece, s2_p1, s2_l1, s2_p2, s2_l2, s2_doc_pdf_1],
        "movement_receipts": movement_receipts,
        "document_record": s2_doc_pdf_1,
    }


def _gate_usable_bbl(gate: Mapping[str, Any] | None) -> float:
    if not isinstance(gate, Mapping):
        return 0.0
    if gate.get("disposition") != "RELEASE" or gate.get("passed") is not True:
        return 0.0
    if any(gate.get(field, value) != value for field, value in J09_VOLUME.items()):
        return 0.0
    raw = gate.get("usable_bbl", 0.0)
    if not _is_finite_real(raw) or float(raw) < 0.0:
        return 0.0
    return float(raw)


def _matched_delivery(
    entry: Mapping[str, Any], source: Mapping[str, Any], *, movement: bool = False,
) -> datetime | None:
    # Delivery and indexing can be delayed. Check volume separately so a bad
    # measurement basis holds the lot without erasing the physical receipt.
    for field, value in source.items():
        if field in ("delivered_at_utc", "indexed_at_utc") or (movement and field in J09_VOLUME):
            continue
        if type(entry.get(field)) is not type(value) or entry[field] != value:
            return None
    actual = _parse_utc_or_none(entry.get("delivered_at_utc"))
    earliest = parse_utc_timestamp(source["delivered_at_utc"])
    return actual if actual is not None and actual >= earliest else None


def _movement_deliveries(
    receipts: Sequence[Mapping[str, Any]], records: Mapping[str, Mapping[str, Any]],
) -> tuple[dict[str, datetime | None], str]:
    deliveries: dict[str, datetime | None] = {}
    receipt_basis = ""
    for entry in receipts:
        channel = entry.get("channel")
        key = f"{entry.get('recipient_role')}:{channel}"
        if key in deliveries:
            raise ValueError(f"Duplicate movement receipt entry for {key}")
        source = records.get(f"{J09_MOVEMENT_ID}@{channel}")
        valid = entry.get("has_receipt") is True and entry.get("channel_matches") is True
        deliveries[key] = _matched_delivery(entry, source, movement=True) if valid and source else None
        if key == "Planner:erp-feed" and deliveries[key] is not None and source is not None:
            if all(supported_measurement(row, "physical_bbl") for row in (source, entry)):
                receipt_basis = entry["quantity_basis"]
    return deliveries, receipt_basis


def matches_volume(requested: float, source: float) -> bool:
    return same_quantity(requested, source) and source == J09_PHYSICAL_BBL


_S2_P2_OVERRIDE_TIME_FIELDS: tuple[str, ...] = (
    "assay_time_utc",
    "disposition_time_utc",
)
_S2_L2_OVERRIDE_TIME_FIELDS: tuple[str, ...] = (
    "assay_time_utc",
    "disposition_time_utc",
    "release_time_utc",
    "as_of_utc",
)


def _override_times_visible(
    overrides: Mapping[str, Any] | None,
    fields: Sequence[str],
    cutoff_dt: datetime,
) -> bool:
    if not overrides:
        return True
    for field in fields:
        if field in overrides:
            dt = _parse_utc_or_none(overrides[field])
            if dt is None or dt > cutoff_dt:
                return False
    return True


def replay_j09_lot44_timeline(
    cutoffs_utc: Iterable[str],
    *,
    lot_gates: Mapping[str, Mapping[str, Any]] | None = None,
    movement_receipts: Sequence[Mapping[str, Any]] | None = None,
    doc_record: Mapping[str, Any] | None = None,
    s2_p2_overrides: dict[str, Any] | None = None,
    physical_bbl: float = J09_PHYSICAL_BBL,
    nominal_bpd: float = J09_NOMINAL_CRUDE_BPD,
    require_indexed: bool = True,
    doc_has_receipt: bool = True,
    doc_authorized: bool = True,
) -> Mapping[str, Mapping[str, Any]]:
    """Replay the LOT-44 timeline independently at each cutoff and return immutable keyed views."""
    bundle = build_j09_lot44_timeline_records()
    base_records = tuple(_freeze_record(r) for r in bundle["records"])
    resolved_receipts = tuple(
        _freeze_record(r)
        for r in (bundle["movement_receipts"] if movement_receipts is None else movement_receipts)
    )
    resolved_doc = _freeze_record(bundle["document_record"] if doc_record is None else doc_record)

    records_by_id: dict[str, Mapping[str, Any]] = {
        str(r["record_id"]): r for r in base_records
    }

    source_volume = records_by_id[f"{J09_MOVEMENT_ID}@erp-feed"]["physical_bbl"]
    if not matches_volume(physical_bbl, source_volume):
        raise ValueError("J09 physical volume must match the recorded 500-barrel receipt")
    deliveries, receipt_basis = _movement_deliveries(resolved_receipts, records_by_id)
    from evaluations.scenario_b_slice import evaluate_scenario_b_lot_gates

    l1, l2, _, _ = evaluate_scenario_b_lot_gates(
        physical_bbl,
        nominal_crude_bpd=nominal_bpd,
        receipt_basis=receipt_basis,
        s2_p2_overrides=s2_p2_overrides,
    )
    usable = {"S2-L1": _gate_usable_bbl(l1), "S2-L2": _gate_usable_bbl(l2)}
    if lot_gates is not None:
        # A supplied result can veto a release, never grant or enlarge one.
        for sid in usable:
            if _gate_usable_bbl(lot_gates.get(sid)) != usable[sid]:
                usable[sid] = 0.0

    source_doc = records_by_id["S2-DOC-PDF-1"]
    doc_matches = _matched_delivery(resolved_doc, source_doc) is not None

    l2_nominal_bpd = nominal_bpd
    if s2_p2_overrides and "basis_denominator" in s2_p2_overrides:
        l2_nominal_bpd = s2_p2_overrides["basis_denominator"]

    views: dict[str, Mapping[str, Any]] = {}
    ordered_ids = ("S2-P1", "S2-L1", "S2-P2", "S2-L2")

    for cutoff_utc in cutoffs_utc:
        cutoff_dt = parse_utc_timestamp(cutoff_utc)
        movement_visibility = {key: _receipt_status(dt, cutoff_dt) for key, dt in deliveries.items()}
        m1_visible = movement_visibility.get("Planner:erp-feed") == "RESOLVED"

        visible_ids: list[str] = []
        if m1_visible:
            visible_ids.append(J09_MOVEMENT_ID)

        for sid in ordered_ids:
            if sid == "S2-P2" and not _override_times_visible(
                s2_p2_overrides, _S2_P2_OVERRIDE_TIME_FIELDS, cutoff_dt
            ):
                continue
            if sid == "S2-L2" and not _override_times_visible(
                s2_p2_overrides, _S2_L2_OVERRIDE_TIME_FIELDS, cutoff_dt
            ):
                continue
            if _record_is_visible(records_by_id[sid], cutoff_dt):
                visible_ids.append(sid)

        pdf_visible = doc_matches and is_document_visible_as_of(
            resolved_doc,
            cutoff_utc,
            require_indexed=require_indexed,
            has_receipt=doc_has_receipt,
            authorized=doc_authorized,
        )
        eff_physical = float(source_volume) if m1_visible else 0.0

        if "S2-L2" in visible_ids and eff_physical > 0.0:
            eff_usable = usable["S2-L2"]
            cover_denom = l2_nominal_bpd
        elif "S2-L1" in visible_ids and eff_physical > 0.0:
            eff_usable = usable["S2-L1"]
            cover_denom = nominal_bpd
        else:
            eff_usable = 0.0
            cover_denom = nominal_bpd

        if pdf_visible:
            visible_ids.append(source_doc["source_id"])
        if eff_usable > eff_physical:
            eff_usable = 0.0

        cover_days, cover_minutes = compute_lot_cover(eff_usable, cover_denom)
        if eff_usable > 0.0 and cover_days == 0.0 and cover_minutes == 0.0:
            eff_usable = 0.0

        views[cutoff_utc] = MappingProxyType(
            {
                "physical_bbl": eff_physical,
                "usable_bbl": eff_usable,
                "cover_days": cover_days,
                "cover_minutes": cover_minutes,
                "visible_source_ids": tuple(visible_ids),
                "pdf_visible": pdf_visible,
                "movement_visibility_by_recipient": MappingProxyType(movement_visibility),
            }
        )

    return MappingProxyType(views)
