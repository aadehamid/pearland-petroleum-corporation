"""CrossHair symbolic contract checks for J09 LOT-44 timeline helpers (Issue #130).

Each property isolates one or two symbolic arguments so CrossHair explores branches
thoroughly within `--per_condition_timeout=10`.

Run via:
    PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 \
        --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
        python -m crosshair check --per_condition_timeout=10 verification.crosshair.check_j09_timeline

Zero counterexamples is not a formal proof; Z3, dReal4, Quint/Apalache, and Hypothesis remain
the primary verification tools under ADR-0050.
"""
from __future__ import annotations

import math

from evaluations.scenario_b_movement import same_quantity, standard_volume
from evaluations.j09_lot44_timeline import (
    compute_lot_cover,
    is_document_visible_as_of,
    matches_volume,
    resolve_movement_receipt_visibility,
)
from lakehouse.delta.reader_as_of import parse_utc_timestamp

_DOC_PDF_1 = {
    "effective_at_utc": "2026-06-15T08:00:00Z",
    "recorded_at_utc": "2026-06-15T13:05:00Z",
    "published_at_utc": "2026-06-15T13:10:00Z",
    "delivered_at_utc": "2026-06-15T13:15:00Z",
    "indexed_at_utc": "2026-06-15T13:16:00Z",
}


def prop_receipt_quantity_boundary(requested: int, source: int) -> bool:
    """
    post: _ == (requested == 500 and source == 500)
    """
    return matches_volume(requested, source)


def prop_receipt_quantity_float_boundary(requested: float, source: float) -> bool:
    """
    post: _ == (requested == 500.0 and source == 500.0)
    """
    return matches_volume(requested, source)


def prop_correction_preserves_receipt_boundary(proposed: float) -> bool:
    """
    post: _ == (proposed == 500.0)
    """
    return same_quantity(proposed, 500.0)


def prop_sub_barrel_excess_boundary(proposed: float) -> bool:
    """
    pre: 500.0 < proposed < 501.0
    post: _
    """
    return (not same_quantity(proposed, 500.0)
            and not matches_volume(proposed, 500.0)
            and not matches_volume(500.0, proposed))


def prop_standard_volume_boundary(units: str, basis: str) -> bool:
    """
    post: _ == (units == "bbl_60F" and basis == "NET_STD_BBL_60F")
    """
    return standard_volume(units, basis, 60.0, 14.696)


def prop_reference_conditions_boundary(temp: float, pressure: float) -> bool:
    """
    post: _ == (temp == 60.0 and pressure == 14.696)
    """
    return standard_volume("bbl_60F", "NET_STD_BBL_60F", temp, pressure)


def prop_movement_receipt_requires_receipt_and_channel(has_receipt: bool, channel_matches: bool) -> bool:
    """
    post: __return__
    """
    status = resolve_movement_receipt_visibility(
        "2026-06-15T08:05:00Z",
        "2026-06-15T08:07:00Z",
        has_receipt=has_receipt,
        channel_matches=channel_matches,
    )
    expected = "RESOLVED" if (has_receipt is True and channel_matches is True) else "UNRESOLVED"
    return status == expected


def prop_movement_receipt_minute_boundary(cutoff_minute: int) -> bool:
    """
    pre: 0 <= cutoff_minute <= 59
    post: __return__
    """
    cutoff = f"2026-06-15T08:{cutoff_minute:02d}:00Z"
    status = resolve_movement_receipt_visibility(
        "2026-06-15T08:05:00Z",
        cutoff,
        has_receipt=True,
        channel_matches=True,
    )
    expected = "RESOLVED" if cutoff_minute >= 5 else "UNRESOLVED"
    return status == expected


def prop_movement_receipt_rejects_bad_timestamp(ts: str) -> bool:
    """
    pre: isinstance(ts, str)
    post: __return__
    """
    status = resolve_movement_receipt_visibility(
        ts,
        "2026-06-15T08:07:00Z",
        has_receipt=True,
        channel_matches=True,
    )
    if status == "RESOLVED":
        try:
            dt = parse_utc_timestamp(ts)
            cutoff = parse_utc_timestamp("2026-06-15T08:07:00Z")
        except ValueError:
            return False
        return dt <= cutoff
    return True


def prop_doc_visible_requires_receipt_and_auth(has_receipt: bool, authorized: bool) -> bool:
    """
    post: __return__
    """
    vis = is_document_visible_as_of(
        _DOC_PDF_1,
        "2026-06-15T13:16:00Z",
        require_indexed=True,
        has_receipt=has_receipt,
        authorized=authorized,
    )
    return vis == (has_receipt is True and authorized is True)


def prop_doc_visible_enforces_monotonic_lifecycle(pub_min: int) -> bool:
    """
    pre: 0 <= pub_min <= 25
    post: __return__
    """
    doc = {
        "effective_at_utc": "2026-06-15T08:00:00Z",
        "recorded_at_utc": "2026-06-15T13:05:00Z",
        "published_at_utc": f"2026-06-15T13:{pub_min:02d}:00Z",
        "delivered_at_utc": "2026-06-15T13:15:00Z",
        "indexed_at_utc": "2026-06-15T13:16:00Z",
    }
    vis = is_document_visible_as_of(doc, "2026-06-15T13:16:00Z", require_indexed=True)
    return vis == (5 <= pub_min <= 15)


def prop_doc_visible_enforces_indexed_after_delivered(idx_min: int) -> bool:
    """
    pre: 0 <= idx_min <= 25
    post: __return__
    """
    doc = {
        "effective_at_utc": "2026-06-15T08:00:00Z",
        "recorded_at_utc": "2026-06-15T13:05:00Z",
        "published_at_utc": "2026-06-15T13:10:00Z",
        "delivered_at_utc": "2026-06-15T13:15:00Z",
        "indexed_at_utc": f"2026-06-15T13:{idx_min:02d}:00Z",
    }
    vis = is_document_visible_as_of(doc, "2026-06-15T13:20:00Z", require_indexed=True)
    return vis == (16 <= idx_min <= 20)


def prop_doc_search_delay_seconds_boundary(lag: int) -> bool:
    """
    pre: 0 <= lag <= 60
    post: _ == (lag == 60)
    """
    at = "13:16:00" if lag == 60 else f"13:15:{lag:02d}"
    doc = dict(_DOC_PDF_1, indexed_at_utc=f"2026-06-15T{at}Z")
    return is_document_visible_as_of(doc, "2026-06-15T13:16:00Z", require_indexed=True)


def prop_doc_visible_indexed_minute_boundary(cutoff_minute: int) -> bool:
    """
    pre: 0 <= cutoff_minute <= 59
    post: __return__
    """
    cutoff = f"2026-06-15T13:{cutoff_minute:02d}:00Z"
    vis = is_document_visible_as_of(_DOC_PDF_1, cutoff, require_indexed=True)
    return vis == (cutoff_minute >= 16)


def prop_doc_visible_unindexed_minute_boundary(cutoff_minute: int) -> bool:
    """
    pre: 0 <= cutoff_minute <= 59
    post: __return__
    """
    cutoff = f"2026-06-15T13:{cutoff_minute:02d}:00Z"
    vis = is_document_visible_as_of(_DOC_PDF_1, cutoff, require_indexed=False)
    return vis == (cutoff_minute >= 15)


def prop_doc_visible_rejects_bad_indexed_ts(indexed_ts: str) -> bool:
    """
    pre: isinstance(indexed_ts, str)
    post: __return__
    """
    doc = dict(_DOC_PDF_1, indexed_at_utc=indexed_ts)
    vis = is_document_visible_as_of(doc, "2026-06-15T13:16:00Z", require_indexed=True)
    if vis:
        try:
            dt = parse_utc_timestamp(indexed_ts)
            cutoff = parse_utc_timestamp("2026-06-15T13:16:00Z")
        except ValueError:
            return False
        # This cutoff is exactly one minute after delivery, so only equality works.
        return dt == cutoff
    return True


def prop_compute_lot_cover_finite_nonnegative(usable_bbl: float, nominal_bpd: float) -> bool:
    """
    post: __return__
    """
    days, minutes = compute_lot_cover(usable_bbl, nominal_bpd)
    if not (math.isfinite(days) and math.isfinite(minutes) and days >= 0.0 and minutes >= 0.0):
        return False
    invalid = (
        not math.isfinite(usable_bbl)
        or not math.isfinite(nominal_bpd)
        or usable_bbl < 0.0
        or nominal_bpd <= 0.0
    )
    if invalid or usable_bbl == 0.0:
        return days == 0.0 and minutes == 0.0
    exp_days = usable_bbl / nominal_bpd
    exp_minutes = exp_days * 1440.0
    if not (math.isfinite(exp_days) and math.isfinite(exp_minutes)):
        return days == 0.0 and minutes == 0.0
    return days == exp_days and minutes == exp_minutes


def prop_compute_lot_cover_positive_exact(usable_int: int) -> bool:
    """
    pre: 1 <= usable_int <= 1000000
    post: __return__
    """
    days, minutes = compute_lot_cover(float(usable_int), 180000.0)
    exp_days = float(usable_int) / 180000.0
    exp_minutes = exp_days * 1440.0
    return days == exp_days and minutes == exp_minutes


def prop_compute_lot_cover_rejects_bool_and_huge_int(flag: bool) -> bool:
    """
    post: __return__
    """
    return (
        compute_lot_cover(flag, 180000.0) == (0.0, 0.0)
        and compute_lot_cover(500.0, flag) == (0.0, 0.0)
        and compute_lot_cover(2**53 + 1, 180000.0) == (0.0, 0.0)
        and compute_lot_cover(500.0, 2**53 + 1) == (0.0, 0.0)
    )


def prop_compute_lot_cover_zero_usable_is_zero(nominal_bpd: float) -> bool:
    """
    post: __return__
    """
    return compute_lot_cover(0.0, nominal_bpd) == (0.0, 0.0)
