"""CrossHair symbolic contract checks for J10 source-cell validator (Issue #131).

Each property isolates one or two symbolic arguments so CrossHair explores branches
quickly within `--per_condition_timeout=10` (no `openpyxl`, `hashlib`, or `numpy`).

Run via:
    PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 \
        --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
        python -m crosshair check --per_condition_timeout=10 verification.crosshair.check_j10_source_cells

Zero counterexamples is not a formal proof; Z3, dReal4, Quint/Apalache, and Hypothesis remain
the primary verification tools under ADR-0050.
"""
from __future__ import annotations

import math

from evaluations.j10_source_cell_validator import (
    extract_exact_sign,
    validate_claim_against_source_cell,
)

_CUTOFF = "2026-07-16T00:00:00Z"

_BASE_CELL = {
    "evidence_id": "EV-ART-M12-07-VOTRK-VC-B2",
    "artifact_id": "ART-M12-07-VOTRK",
    "source_version": "ppc018-v1.0.0@461e7ba667d0",
    "locator": "Variance_Calc!B2",
    "period": "2026-06",
    "unit": "USD/day",
    "sign": "+",
    "value": 2160977.99,
    "recorded_at_utc": "2026-07-01T15:00:00Z",
    "published_at_utc": "2026-07-01T15:00:00Z",
    "delivered_at_utc": "2026-07-01T15:00:00Z",
    "indexed_at_utc": "2026-07-01T15:01:00Z",
    "claim_kind": "numeric",
}

_BASE_CLAIM = dict(_BASE_CELL, claim_status="ASSERTED")


def _validate(claim: dict, **overrides) -> dict:
    kwargs = {
        "cutoff_utc": _CUTOFF,
        "authorized": True,
        "has_receipt": True,
        "channel_matches": True,
        "purpose_matches": True,
        "withdrawn": False,
        "has_conflict": False,
        "interval_overlaps": False,
    }
    kwargs.update(overrides)
    return validate_claim_against_source_cell(claim, _BASE_CELL, **kwargs)


def prop_sign_flip_rejected(flip_sign_field: bool) -> bool:
    """
    post: __return__
    """
    claim = dict(_BASE_CLAIM)
    if flip_sign_field:
        claim["sign"] = "-"
        res = _validate(claim)
        return (not res["accepted"]) and res["status"] == "REJECTED" and ("sign" in res["field_errors"])
    claim["value"] = -2160977.99
    res = _validate(claim)
    return (
        (not res["accepted"])
        and res["status"] == "REJECTED"
        and ("sign" in res["field_errors"])
        and ("value" in res["field_errors"])
    )


def prop_signed_zero_rejected_in_validator(neg_claim: bool) -> bool:
    """
    post: __return__
    """
    zero_cell = dict(_BASE_CELL, value=0.0, sign="+")
    claim = dict(zero_cell, claim_status="ASSERTED", value=(-0.0 if neg_claim else 0.0))
    res = validate_claim_against_source_cell(
        claim,
        zero_cell,
        cutoff_utc=_CUTOFF,
        authorized=True,
        has_receipt=True,
        channel_matches=True,
    )
    if neg_claim:
        return (
            (not res["accepted"])
            and res["status"] == "REJECTED"
            and ("sign" in res["field_errors"])
            and ("value" in res["field_errors"])
        )
    return res["accepted"] is True and res["status"] == "VALID"


def prop_signed_zero_distinguished(is_negative: bool) -> bool:
    """
    post: __return__
    """
    val = -0.0 if is_negative else 0.0
    expected = "-" if is_negative else "+"
    return extract_exact_sign(val) == expected


def prop_value_delta_rejected(delta_idx: int) -> bool:
    """
    pre: 0 <= delta_idx <= 4
    post: __return__
    """
    if delta_idx == 0:
        val = 2159977.99
    elif delta_idx == 1:
        val = 2160977.98
    elif delta_idx == 2:
        val = 2160977.99
    elif delta_idx == 3:
        val = 2160978.00
    else:
        val = 2161977.99
    claim = dict(_BASE_CLAIM, value=val)
    res = _validate(claim)
    if delta_idx == 2:
        return res["accepted"] is True and res["status"] == "VALID"
    return (not res["accepted"]) and res["status"] == "REJECTED" and ("value" in res["field_errors"])


def prop_unit_mismatch_rejected(unit_idx: int) -> bool:
    """
    pre: 0 <= unit_idx <= 5
    post: __return__
    """
    units = ("USD/day", "kUSD/day", "psi", "bbl/day", "", "   ")
    unit = units[unit_idx]
    claim = dict(_BASE_CLAIM, unit=unit)
    res = _validate(claim)
    if unit == "USD/day":
        return res["accepted"] is True and res["status"] == "VALID"
    return (not res["accepted"]) and res["status"] == "REJECTED" and ("unit" in res["field_errors"])


def prop_period_mismatch_rejected(month: int) -> bool:
    """
    pre: 1 <= month <= 12
    post: __return__
    """
    period = f"2026-{month:02d}"
    claim = dict(_BASE_CLAIM, period=period)
    res = _validate(claim)
    if month == 6:
        return res["accepted"] is True and res["status"] == "VALID"
    return (not res["accepted"]) and res["status"] == "REJECTED" and ("period" in res["field_errors"])


def prop_invalid_or_missing_id_and_locator_rejected(omit: bool) -> bool:
    """
    post: __return__
    """
    claim_id = dict(_BASE_CLAIM)
    claim_loc = dict(_BASE_CLAIM)
    if omit:
        claim_id.pop("evidence_id")
        claim_loc.pop("locator")
    else:
        claim_id["evidence_id"] = "EV-WRONG"
        claim_loc["locator"] = "Variance_Calc!B99"
    r_id = _validate(claim_id)
    r_loc = _validate(claim_loc)
    return (
        (not r_id["accepted"])
        and ("evidence_id" in r_id["field_errors"])
        and (not r_loc["accepted"])
        and ("locator" in r_loc["field_errors"])
    )


def prop_missing_or_bad_publication_time_rejected(pub_min: int) -> bool:
    """
    pre: 0 <= pub_min <= 20
    post: __return__
    """
    base_cell = dict(
        _BASE_CELL,
        recorded_at_utc="2026-07-01T15:05:00Z",
        published_at_utc=f"2026-07-01T15:{pub_min:02d}:00Z",
        delivered_at_utc="2026-07-01T15:15:00Z",
        indexed_at_utc="2026-07-01T15:16:00Z",
    )
    claim = dict(base_cell, claim_status="ASSERTED")
    res = validate_claim_against_source_cell(
        claim,
        base_cell,
        cutoff_utc="2026-07-01T15:20:00Z",
        authorized=True,
        has_receipt=True,
        channel_matches=True,
    )
    return res["accepted"] == (5 <= pub_min <= 15)


def prop_missing_publication_time_rejected(omit_published: bool) -> bool:
    """
    post: __return__
    """
    claim = dict(_BASE_CLAIM)
    if omit_published:
        claim.pop("published_at_utc")
        res = _validate(claim)
        return (not res["accepted"]) and ("published_at_utc" in res["field_errors"])
    res = _validate(claim)
    return res["accepted"] is True and res["status"] == "VALID"


def prop_post_cutoff_publication_time_rejected(cutoff_day: int) -> bool:
    """
    pre: 1 <= cutoff_day <= 31
    post: __return__
    """
    base_cell = dict(
        _BASE_CELL,
        recorded_at_utc="2026-07-01T15:00:00Z",
        published_at_utc="2026-07-10T15:00:00Z",
        delivered_at_utc="2026-07-10T15:00:00Z",
        indexed_at_utc="2026-07-10T15:01:00Z",
    )
    claim = dict(base_cell, claim_status="ASSERTED")
    cutoff = f"2026-07-{cutoff_day:02d}T16:00:00Z"
    res = validate_claim_against_source_cell(
        claim,
        base_cell,
        cutoff_utc=cutoff,
        authorized=True,
        has_receipt=True,
        channel_matches=True,
    )
    return res["accepted"] == (cutoff_day >= 10)


def prop_v02_access_gates_denial_wins(authorized: bool, has_receipt: bool) -> bool:
    """
    post: __return__
    """
    res = _validate(_BASE_CLAIM, authorized=authorized, has_receipt=has_receipt)
    return res["accepted"] == (authorized is True and has_receipt is True)


def prop_v02_channel_and_purpose_denial_wins(channel_matches: bool, purpose_matches: bool) -> bool:
    """
    post: __return__
    """
    res = _validate(_BASE_CLAIM, channel_matches=channel_matches, purpose_matches=purpose_matches)
    return res["accepted"] == (channel_matches is True and purpose_matches is True)


def prop_v02_withdrawn_and_overlap_denial_wins(withdrawn: bool, interval_overlaps: bool) -> bool:
    """
    post: __return__
    """
    res = _validate(_BASE_CLAIM, withdrawn=withdrawn, interval_overlaps=interval_overlaps)
    return res["accepted"] == (withdrawn is False and interval_overlaps is False)


def prop_justified_vs_unjustified_unknown(has_justification: bool) -> bool:
    """
    post: __return__
    """
    claim = dict(_BASE_CLAIM, claim_status="UNKNOWN", claim_kind="unknown")
    claim.pop("value")
    claim.pop("sign")
    if has_justification:
        claim["justification"] = "Pending verified lab reconciliation at cutoff."
    else:
        claim["justification"] = "   "
    res = _validate(claim)
    if has_justification:
        return res["accepted"] is True and res["status"] == "UNKNOWN_JUSTIFIED"
    return (not res["accepted"]) and res["status"] == "REJECTED" and ("unjustified_unknown" in res["gate_errors"])


def prop_motive_claim_rejected_even_with_matching_cell(use_kind: bool) -> bool:
    """
    post: __return__
    """
    claim = dict(_BASE_CLAIM)
    if use_kind:
        claim["claim_kind"] = "motive"
    else:
        claim["statement"] = "Planner intentionally inflated the margin figure."
    res = _validate(claim)
    return (
        (not res["accepted"])
        and res["status"] == "REJECTED"
        and ("motive_claim_unsupported_by_numeric_cell" in res["gate_errors"])
    )


def prop_indexed_after_cutoff_rejected(idx_min: int) -> bool:
    """
    pre: 15 <= idx_min <= 20
    post: __return__
    """
    base_cell = dict(
        _BASE_CELL,
        recorded_at_utc="2026-07-01T15:00:00Z",
        published_at_utc="2026-07-01T15:10:00Z",
        delivered_at_utc="2026-07-01T15:15:00Z",
        indexed_at_utc=f"2026-07-01T15:{idx_min:02d}:00Z",
    )
    claim = dict(base_cell, claim_status="ASSERTED")
    res = validate_claim_against_source_cell(
        claim,
        base_cell,
        cutoff_utc="2026-07-01T15:16:00Z",
        authorized=True,
        has_receipt=True,
        channel_matches=True,
    )
    return res["accepted"] == (idx_min <= 16)


def prop_has_conflict_returns_disputed(with_unknown: bool) -> bool:
    """
    post: __return__
    """
    if with_unknown:
        claim = dict(
            _BASE_CLAIM,
            claim_status="UNKNOWN",
            claim_kind="unknown",
            justification="Conflicting source notes pending reconciliation.",
        )
        claim.pop("value")
        claim.pop("sign")
    else:
        claim = dict(_BASE_CLAIM, claim_kind="disputed")
    res = _validate(claim, has_conflict=True)
    return (
        (not res["accepted"])
        and res["status"] == "DISPUTED"
        and res["disputed_sides"] is not None
        and len(res["disputed_sides"]) == 2
    )


def prop_non_bool_has_conflict_rejected(choice: int) -> bool:
    """
    pre: 0 <= choice <= 2
    post: __return__
    """
    if choice == 0:
        bad_flag = 1
    elif choice == 1:
        bad_flag = "true"
    else:
        bad_flag = None
    res = _validate(_BASE_CLAIM, has_conflict=bad_flag)
    return (
        (not res["accepted"])
        and res["status"] == "REJECTED"
        and ("invalid_has_conflict" in res["gate_errors"])
    )


def prop_nan_inf_bool_and_huge_int_rejected(flag: bool) -> bool:
    """
    post: __return__
    """
    bads = (math.nan, math.inf, -math.inf, flag, 2**53 + 1, -(2**53 + 1))
    for bad in bads:
        claim = dict(_BASE_CLAIM, value=bad)
        res = _validate(claim)
        if res["accepted"] or res["status"] != "REJECTED" or "value" not in res["field_errors"]:
            return False
    return True
