#!/usr/bin/env python3
"""J10 / Issue #131: Validate PPC evidence claims against source cells before ECE handoff.

Pure-Python, stdlib-only top-level validator (plus stdlib-only
`lakehouse.delta.reader_as_of.parse_utc_timestamp` and `evaluations.j09_lot44_timeline`)
so CrossHair can import and check this module directly with `--no-project --python 3.12`.

Heavy PPC-018 catalog and XLSX rendering imports (`generators.ppc018_*`, `openpyxl`)
stay lazy inside offline fixture-building helpers so zero R2 calls are required and
CrossHair startup stays fast.

Scope notes:
- R2-published PPC-018 corpus artifacts carry Kimi-authored prose. Offline builds in
  this module use `generators.ppc018_kimi_author.build_deterministic_ci_narrative`
  over the exact same catalog structured facts and `Variance_Calc` numeric cells.
- D09 rights-cleared E7 references are out of scope for J10.
"""
from __future__ import annotations

from datetime import datetime
import io
import math
import re
from types import MappingProxyType
from typing import Any, Mapping, Sequence

from evaluations.j09_lot44_timeline import (
    _has_monotonic_lifecycle,
    _is_finite_real,
    _parse_utc_or_none,
)
from lakehouse.delta.reader_as_of import parse_utc_timestamp

J10_DEFAULT_CUTOFF_UTC = "2026-07-16T00:00:00Z"
J10_JUNE_ARTIFACT_ID = "ART-M12-07-VOTRK"

REQUIRED_COMPARED_FIELDS: tuple[str, ...] = (
    "evidence_id",
    "artifact_id",
    "source_version",
    "locator",
    "period",
    "unit",
    "sign",
    "value",
    "recorded_at_utc",
    "published_at_utc",
    "delivered_at_utc",
    "indexed_at_utc",
    "claim_kind",
)

LIFECYCLE_TIMESTAMP_FIELDS: tuple[str, ...] = (
    "recorded_at_utc",
    "published_at_utc",
    "delivered_at_utc",
    "indexed_at_utc",
)

_IDENTITY_STRING_FIELDS: tuple[str, ...] = (
    "evidence_id",
    "artifact_id",
    "source_version",
    "locator",
    "period",
    "unit",
    "claim_kind",
)

VALID_SIGNS: frozenset[str] = frozenset({"+", "-"})
VALID_CLAIM_KINDS: frozenset[str] = frozenset({"numeric", "unknown", "disputed", "motive"})
PUBLIC_CLAIM_FIELDS: tuple[str, ...] = (
    *REQUIRED_COMPARED_FIELDS,
    "claim_status",
    "justification",
    "statement",
    "claim_text",
    "rationale",
    "summary",
    "conflict_artifact_id",
    "conflict_note",
    "conflict_counterpart",
    "disputed_sides",
)
_PUBLIC_SIDE_FIELDS: frozenset[str] = frozenset(
    {
        "source_id",
        "artifact_id",
        "source_version",
        "locator",
        "period",
        "value",
        "sign",
        "unit",
        "note",
        "provenance",
    }
)

R2_VS_OFFLINE_PROSE_NOTE = (
    "Published R2 PPC-018 artifacts contain Kimi-authored prose; offline J10 fixtures "
    "render identical Variance_Calc numeric cells with build_deterministic_ci_narrative "
    "and zero R2 network calls."
)
D09_OUT_OF_SCOPE_NOTE = "D09 rights-cleared E7 references are out of scope for J10."

_MOTIVE_TEXT_FIELDS: tuple[str, ...] = (
    "statement",
    "claim_text",
    "rationale",
    "justification",
    "summary",
    "conflict_note",
)

_MOTIVE_PATTERN = re.compile(
    r"\b("
    r"intentionally|deliberately|willfully|knowingly|"
    r"conceal(?:s|ed|ing)?|cover(?:s|ed|ing)?\s+up|"
    r"hid(?:e|es|den|ing)?\s+(?:(?:the|a|this|that|margin|cost|volume|loss)\s+){0,2}"
    r"(?:agenda|intent|motive|variance|loss|numbers|figures|result|results)|"
    r"(?:ulterior|hidden|improper|self-serving)\s+motive|"
    r"motive\s+(?:was|is|to)\b|"
    r"sabotage(?:s|d)?|bad\s+faith|"
    r"manipulat(?:e|es|ed|ing)\s+(?:to|the\s+numbers|figures)|"
    r"tried\s+to\s+mislead|wanted\s+to\s+hide|meant\s+to\s+deceive|"
    r"in\s+order\s+to\s+(?:hide|conceal|deceive|mislead|inflate|suppress)"
    r")\b",
    re.IGNORECASE,
)

_LINEAR_UNIT_FACTORS: Mapping[tuple[str, str], float] = MappingProxyType(
    {
        ("bbl", "gal"): 42.0,
        ("gal", "bbl"): 1.0 / 42.0,
        ("USD/day", "kUSD/day"): 1.0 / 1000.0,
        ("kUSD/day", "USD/day"): 1000.0,
        ("wt%", "ppmw"): 10000.0,
        ("ppmw", "wt%"): 1.0 / 10000.0,
        ("t/day", "kg/day"): 1000.0,
        ("kg/day", "t/day"): 1.0 / 1000.0,
        ("psi", "kPa"): 6.894757293168,
        ("kPa", "psi"): 1.0 / 6.894757293168,
    }
)


def extract_exact_sign(value: Any) -> str | None:
    """Return `+` or `-` using IEEE-754 sign bit (so `+0.0` != `-0.0`); fail closed on bad input."""
    if not _is_finite_real(value):
        return None
    fval = float(value)
    return "-" if math.copysign(1.0, fval) < 0.0 else "+"


def _find_motive_in_value(value: Any, path: str) -> str | None:
    if isinstance(value, str):
        match = _MOTIVE_PATTERN.search(value)
        if match is not None:
            return f"motive_language:{path}:{match.group(0).lower()}"
        return None
    if isinstance(value, Mapping):
        for k, v in value.items():
            found = _find_motive_in_value(v, f"{path}.{k}")
            if found is not None:
                return found
        return None
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        for idx, item in enumerate(value):
            found = _find_motive_in_value(item, f"{path}[{idx}]")
            if found is not None:
                return found
        return None
    return None


def classify_motive_claim(claim: Mapping[str, Any]) -> dict[str, Any]:
    """Identify motive/intent claims that numeric spreadsheet cells cannot support."""
    if not isinstance(claim, Mapping):
        return {"is_motive": False, "reason": None}
    if claim.get("claim_kind") == "motive":
        return {"is_motive": True, "reason": "claim_kind_motive"}
    for field in _MOTIVE_TEXT_FIELDS:
        found = _find_motive_in_value(claim.get(field), field)
        if found is not None:
            return {"is_motive": True, "reason": found}
    for nested_field in ("conflict_counterpart", "disputed_sides"):
        raw = claim.get(nested_field)
        if raw is not None:
            found = _find_motive_in_value(raw, nested_field)
            if found is not None:
                return {"is_motive": True, "reason": found}
    return {"is_motive": False, "reason": None}


def convert_unit_value(value: float, from_unit: str, to_unit: str) -> float:
    """Convert a finite numeric value using a declared exact unit conversion; fail closed otherwise."""
    if not _is_finite_real(value):
        raise ValueError(f"Non-finite or invalid numeric value: {value!r}")
    if not isinstance(from_unit, str) or not isinstance(to_unit, str):
        raise ValueError("Units must be strings")
    fval = float(value)
    if from_unit == to_unit:
        return fval
    if (from_unit, to_unit) == ("deg C", "deg F"):
        out = fval * 9.0 / 5.0 + 32.0
    elif (from_unit, to_unit) == ("deg F", "deg C"):
        out = (fval - 32.0) * 5.0 / 9.0
    elif (from_unit, to_unit) in _LINEAR_UNIT_FACTORS:
        out = fval * _LINEAR_UNIT_FACTORS[(from_unit, to_unit)]
    else:
        raise ValueError(f"No declared unit conversion from {from_unit!r} to {to_unit!r}")
    if not math.isfinite(out):
        raise ValueError(f"Converted value overflowed for {value!r} {from_unit} -> {to_unit}")
    return out


def _is_nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _reject_result(
    field_errors: dict[str, str],
    gate_errors: list[str],
    motive_check: dict[str, Any],
) -> dict[str, Any]:
    return {
        "accepted": False,
        "status": "REJECTED",
        "field_errors": field_errors,
        "gate_errors": gate_errors,
        "disputed_sides": None,
        "motive_check": motive_check,
    }


def _check_v02_gates(
    *,
    authorized: bool,
    has_receipt: bool,
    channel_matches: bool,
    purpose_matches: bool,
    withdrawn: bool,
    interval_overlaps: bool,
) -> list[str]:
    errors: list[str] = []
    if authorized is not True:
        errors.append("unauthorized")
    if has_receipt is not True:
        errors.append("missing_receipt")
    if channel_matches is not True:
        errors.append("channel_mismatch")
    if purpose_matches is not True:
        errors.append("purpose_mismatch")
    if withdrawn is not False:
        errors.append("withdrawn")
    if interval_overlaps is not False:
        errors.append("interval_overlap")
    return errors


def _validate_timestamps(
    claim: Mapping[str, Any],
    source_cell: Mapping[str, Any],
    cutoff_dt: datetime,
    field_errors: dict[str, str],
    gate_errors: list[str],
) -> None:
    parsed_src: dict[str, datetime] = {}
    for field in LIFECYCLE_TIMESTAMP_FIELDS:
        dt = _parse_utc_or_none(source_cell.get(field))
        if dt is None:
            field_errors[field] = "source_invalid_utc"
        elif dt > cutoff_dt:
            field_errors[field] = "source_post_cutoff"
        else:
            parsed_src[field] = dt

    if len(parsed_src) == 4 and not _has_monotonic_lifecycle(
        parsed_src["recorded_at_utc"],
        parsed_src["published_at_utc"],
        parsed_src["delivered_at_utc"],
        parsed_src["indexed_at_utc"],
    ):
        gate_errors.append("source_non_monotonic_lifecycle")

    parsed_claim: dict[str, datetime] = {}
    for field in LIFECYCLE_TIMESTAMP_FIELDS:
        if field not in claim or claim.get(field) is None:
            field_errors.setdefault(field, "missing")
            continue
        dt = _parse_utc_or_none(claim.get(field))
        if dt is None:
            field_errors.setdefault(field, "invalid_utc")
            continue
        if dt > cutoff_dt:
            field_errors.setdefault(field, "post_cutoff")
            continue
        parsed_claim[field] = dt
        src_dt = parsed_src.get(field)
        if src_dt is not None and dt != src_dt:
            field_errors.setdefault(field, "mismatch")

    if len(parsed_claim) == 4 and not _has_monotonic_lifecycle(
        parsed_claim["recorded_at_utc"],
        parsed_claim["published_at_utc"],
        parsed_claim["delivered_at_utc"],
        parsed_claim["indexed_at_utc"],
    ):
        gate_errors.append("non_monotonic_lifecycle")


def _compare_identity_strings(
    claim: Mapping[str, Any],
    source_cell: Mapping[str, Any],
    field_errors: dict[str, str],
    *,
    skip_fields: frozenset[str] = frozenset(),
) -> None:
    for field in _IDENTITY_STRING_FIELDS:
        if field in skip_fields:
            continue
        src_val = source_cell.get(field)
        if not _is_nonempty_str(src_val):
            field_errors[field] = "source_missing_or_invalid"
            continue
        if field not in claim or claim.get(field) is None:
            field_errors[field] = "missing"
            continue
        claim_val = claim.get(field)
        if not _is_nonempty_str(claim_val):
            field_errors[field] = "invalid_type_or_empty"
            continue
        if claim_val != src_val:
            field_errors[field] = f"mismatch:{claim_val!r}!={src_val!r}"


def _compare_sign_and_value(
    claim: Mapping[str, Any],
    source_cell: Mapping[str, Any],
    field_errors: dict[str, str],
) -> None:
    src_sign = source_cell.get("sign")
    src_val = source_cell.get("value")
    src_sign_ok = isinstance(src_sign, str) and src_sign in VALID_SIGNS
    src_val_ok = _is_finite_real(src_val)
    src_derived_sign = extract_exact_sign(src_val) if src_val_ok else None

    if not src_sign_ok:
        field_errors["sign"] = "source_invalid_sign"
    if not src_val_ok:
        field_errors["value"] = "source_invalid_numeric"
    elif src_sign_ok and src_derived_sign != src_sign:
        field_errors["sign"] = "source_sign_value_inconsistent"

    # Independent `sign` check (guard isinstance before set lookup for unhashable input)
    if "sign" not in claim or claim.get("sign") is None:
        field_errors.setdefault("sign", "missing")
    else:
        claim_sign = claim.get("sign")
        if not isinstance(claim_sign, str) or claim_sign not in VALID_SIGNS:
            field_errors.setdefault("sign", "invalid_sign")
        elif src_sign_ok and claim_sign != src_sign:
            field_errors.setdefault("sign", f"mismatch:{claim_sign!r}!={src_sign!r}")

    # Independent `value` check (plus exact IEEE-754 sign bit check on value itself)
    if "value" not in claim or claim.get("value") is None:
        field_errors.setdefault("value", "missing")
        return
    claim_val = claim.get("value")
    if not _is_finite_real(claim_val):
        field_errors.setdefault("value", "invalid_numeric")
        return

    claim_f = float(claim_val)
    claim_derived_sign = extract_exact_sign(claim_f)
    if src_sign_ok and claim_derived_sign != src_sign:
        field_errors.setdefault("sign", f"value_sign_mismatch:{claim_derived_sign!r}!={src_sign!r}")
        field_errors.setdefault("value", "sign_reversal")
        return
    if src_val_ok:
        src_f = float(src_val)
        if claim_f != src_f:
            field_errors.setdefault("value", f"mismatch:{claim_f!r}!={src_f!r}")


def _has_nonempty_side_value(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict, set, frozenset)):
        return bool(value)
    return True


def _canonical_side_value(key: str, value: Any) -> Any:
    if key == "value" and _is_finite_real(value):
        return ("float", extract_exact_sign(value), float(value))
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, Mapping):
        return tuple(
            sorted(
                (str(k), _canonical_side_value(str(k), v))
                for k, v in value.items()
                if _has_nonempty_side_value(v)
            )
        )
    if isinstance(value, (list, tuple)):
        return tuple(_canonical_side_value(key, item) for item in value)
    return value


def _canonical_side_identity(side: Mapping[str, Any]) -> tuple[tuple[str, Any], ...]:
    items = []
    for k, v in side.items():
        ks = str(k)
        if ks == "provenance" or not _has_nonempty_side_value(v):
            continue
        items.append((ks, _canonical_side_value(ks, v)))
    items.sort(key=lambda pair: pair[0])
    return tuple(items)


def _entry_preserves_source_cell(side: Mapping[str, Any], source_cell: Mapping[str, Any]) -> bool:
    if side.get("source_id") != source_cell.get("artifact_id"):
        return False
    src_loc = source_cell.get("locator")
    if src_loc is not None and side.get("locator") != src_loc:
        return False
    src_unit = source_cell.get("unit")
    if src_unit is not None and side.get("unit") != src_unit:
        return False
    if "sign" in side:
        side_sign = side.get("sign")
        if not isinstance(side_sign, str) or side_sign not in VALID_SIGNS:
            return False
        if side_sign != source_cell.get("sign"):
            return False
    src_val = source_cell.get("value")
    if src_val is not None:
        if not _is_finite_real(src_val):
            return False
        side_val = side.get("value")
        if not _is_finite_real(side_val):
            return False
        if float(side_val) != float(src_val):
            return False
        if extract_exact_sign(side_val) != extract_exact_sign(src_val):
            return False
    return True


def _extract_disputed_sides(
    claim: Mapping[str, Any],
    source_cell: Mapping[str, Any],
) -> tuple[dict[str, Any], ...] | None:
    raw_sides = claim.get("disputed_sides")
    if raw_sides is not None:
        if not isinstance(raw_sides, Sequence) or isinstance(raw_sides, (str, bytes)) or len(raw_sides) < 2:
            return None
        normalized: list[dict[str, Any]] = []
        for entry in raw_sides:
            if not isinstance(entry, Mapping):
                return None
            if not any(_has_nonempty_side_value(v) for v in entry.values()):
                return None
            normalized.append(dict(entry))
        first_id = _canonical_side_identity(normalized[0])
        if all(_canonical_side_identity(side) == first_id for side in normalized[1:]):
            return None
        if not any(_entry_preserves_source_cell(side, source_cell) for side in normalized):
            return None
        return tuple(normalized)

    side_a = {
        "source_id": source_cell.get("artifact_id"),
        "locator": source_cell.get("locator"),
        "value": source_cell.get("value"),
        "unit": source_cell.get("unit"),
        "provenance": "primary_source_cell",
    }
    counterpart = claim.get("conflict_counterpart")
    if counterpart is not None:
        if not isinstance(counterpart, Mapping):
            return None
        if not any(_has_nonempty_side_value(v) for v in counterpart.values()):
            return None
        side_b = dict(counterpart)
        if _canonical_side_identity(side_b) == _canonical_side_identity(side_a):
            return None
    else:
        side_b = {
            "source_id": claim.get("conflict_artifact_id") or "unspecified_counterpart",
            "note": claim.get("conflict_note") or "Unresolved conflicting evidence reported.",
            "provenance": "conflicting_source",
        }
    return (side_a, side_b)


def _is_valid_claim_kind(value: Any) -> bool:
    return isinstance(value, str) and value in VALID_CLAIM_KINDS


def validate_claim_against_source_cell(
    claim: Mapping[str, Any],
    source_cell: Mapping[str, Any],
    *,
    cutoff_utc: str,
    authorized: bool,
    has_receipt: bool,
    channel_matches: bool,
    purpose_matches: bool = True,
    withdrawn: bool = False,
    has_conflict: bool = False,
    interval_overlaps: bool = False,
) -> dict[str, Any]:
    """Validate a candidate evidence claim against one canonical source cell.

    Compares all 13 fields independently, enforces strict UTC parsing and monotonic
    lifecycle ordering (`recorded <= published <= delivered <= indexed <= cutoff`),
    applies V02 access/denial gates (denial wins), supports justified `UNKNOWN`,
    preserves both sides of `DISPUTED` evidence without selecting a winner (including
    when `claim_status == "UNKNOWN"`), rejects non-bool `has_conflict`, validates
    `claim_kind` against `VALID_CLAIM_KINDS`, and rejects motive/intent claims even
    when numeric citations match.
    """
    field_errors: dict[str, str] = {}
    gate_errors = _check_v02_gates(
        authorized=authorized,
        has_receipt=has_receipt,
        channel_matches=channel_matches,
        purpose_matches=purpose_matches,
        withdrawn=withdrawn,
        interval_overlaps=interval_overlaps,
    )
    if not isinstance(has_conflict, bool):
        gate_errors.append("invalid_has_conflict")
    motive_check = classify_motive_claim(claim)

    if not isinstance(claim, Mapping):
        gate_errors.append("claim_not_mapping")
        return _reject_result(field_errors, gate_errors, motive_check)
    if not isinstance(source_cell, Mapping):
        gate_errors.append("source_cell_not_mapping")
        return _reject_result(field_errors, gate_errors, motive_check)

    cutoff_dt = _parse_utc_or_none(cutoff_utc)
    if cutoff_dt is None:
        gate_errors.append("invalid_cutoff_utc")
        return _reject_result(field_errors, gate_errors, motive_check)

    if motive_check["is_motive"]:
        gate_errors.append("motive_claim_unsupported_by_numeric_cell")
        field_errors["claim_kind"] = motive_check["reason"] or "motive_claim_unsupported"

    _validate_timestamps(claim, source_cell, cutoff_dt, field_errors, gate_errors)

    claim_status = claim.get("claim_status")
    claim_kind = claim.get("claim_kind")
    src_claim_kind = source_cell.get("claim_kind")

    if not _is_valid_claim_kind(src_claim_kind):
        field_errors.setdefault("claim_kind", f"source_invalid_claim_kind:{src_claim_kind!r}")
    elif src_claim_kind == "motive":
        field_errors.setdefault("claim_kind", "source_invalid_claim_kind:'motive'")
    if claim_kind is None:
        field_errors.setdefault("claim_kind", "missing")
    elif not _is_valid_claim_kind(claim_kind):
        field_errors.setdefault("claim_kind", f"invalid_claim_kind:{claim_kind!r}")

    # Conflict preservation takes precedence over UNKNOWN so contradictions are never dropped.
    if has_conflict is True:
        _compare_identity_strings(
            claim,
            source_cell,
            field_errors,
            skip_fields=frozenset({"claim_kind"}),
        )
        if claim_status == "UNKNOWN":
            if claim_kind != "unknown":
                field_errors.setdefault("claim_kind", f"expected_unknown_got:{claim_kind!r}")
            if not _is_nonempty_str(claim.get("justification")):
                gate_errors.append("unjustified_unknown")
            if claim.get("value") is not None or claim.get("sign") is not None:
                gate_errors.append("unknown_asserts_numeric_value")
        else:
            if claim_kind not in ("numeric", "disputed"):
                field_errors.setdefault("claim_kind", f"invalid_disputed_claim_kind:{claim_kind!r}")
            _compare_sign_and_value(claim, source_cell, field_errors)

        disputed_sides = _extract_disputed_sides(claim, source_cell)
        if disputed_sides is None:
            gate_errors.append("invalid_disputed_sides")

        if gate_errors or field_errors:
            return _reject_result(field_errors, gate_errors, motive_check)
        return {
            "accepted": False,
            "status": "DISPUTED",
            "field_errors": {},
            "gate_errors": [],
            "disputed_sides": disputed_sides,
            "motive_check": motive_check,
        }

    # Justified UNKNOWN branch: accepts explicit lack of value when justified and non-contradictory.
    if claim_status == "UNKNOWN":
        _compare_identity_strings(
            claim,
            source_cell,
            field_errors,
            skip_fields=frozenset({"claim_kind"}),
        )
        if claim_kind != "unknown":
            field_errors.setdefault("claim_kind", f"expected_unknown_got:{claim_kind!r}")
        if not _is_nonempty_str(claim.get("justification")):
            gate_errors.append("unjustified_unknown")
        if claim.get("value") is not None or claim.get("sign") is not None:
            gate_errors.append("unknown_asserts_numeric_value")
        if gate_errors or field_errors:
            return _reject_result(field_errors, gate_errors, motive_check)
        return {
            "accepted": True,
            "status": "UNKNOWN_JUSTIFIED",
            "field_errors": {},
            "gate_errors": [],
            "disputed_sides": None,
            "motive_check": motive_check,
        }

    # Standard numeric comparison across all 13 fields independently.
    _compare_identity_strings(claim, source_cell, field_errors)
    if _is_valid_claim_kind(src_claim_kind) and src_claim_kind != "numeric":
        field_errors.setdefault("claim_kind", f"expected_numeric_source_got:{src_claim_kind!r}")
    if _is_valid_claim_kind(claim_kind) and claim_kind != "numeric":
        field_errors.setdefault("claim_kind", f"expected_numeric_got:{claim_kind!r}")

    _compare_sign_and_value(claim, source_cell, field_errors)

    if gate_errors or field_errors:
        return _reject_result(field_errors, gate_errors, motive_check)

    return {
        "accepted": True,
        "status": "VALID",
        "field_errors": {},
        "gate_errors": [],
        "disputed_sides": None,
        "motive_check": motive_check,
    }


def build_j10_tracker_cell_records() -> list[dict[str, Any]]:
    """Build the 84 canonical Variance_Calc row records across all 12 monthly VOTRK workbooks.

    Uses lazy imports of PPC-018 catalog generators so top-level module imports remain
    stdlib-only and execution runs 100% offline with zero R2 calls.
    """
    from generators.ppc018_corpus_catalog import build_corpus_catalog
    from generators.ppc018_native_renderers import _build_variance_pairs
    from generators.ppc018_world_alignment import build_world_alignment_snapshot

    snapshot = build_world_alignment_snapshot()
    obs_catalog = build_corpus_catalog(snapshot)["observable_catalog"]
    source_version = (
        f"ppc018-v{obs_catalog['corpus_version']}@"
        f"{obs_catalog['alignment_digest_sha256'][:12]}"
    )

    votrks = [
        d for d in obs_catalog["documents"] if d["artifact_type"] == "value_opportunity_tracker"
    ]
    votrks.sort(key=lambda d: str(d["artifact_id"]))

    records: list[dict[str, Any]] = []
    for doc in votrks:
        art_id = str(doc["artifact_id"])
        facts = doc["knowledge_state"]["structured_facts"]
        period = str(facts["month"])
        ts = doc["timestamps"]
        pairs = _build_variance_pairs(facts)
        for row_idx, (label, observed_val, ref_val, unit) in enumerate(pairs, start=2):
            obs_f = float(observed_val)
            sign = extract_exact_sign(obs_f)
            if sign is None:
                raise ValueError(f"Non-finite Variance_Calc value in {art_id}!B{row_idx}: {observed_val!r}")
            evidence_id = f"EV-{art_id}-VC-B{row_idx}"
            locator = f"Variance_Calc!B{row_idx}"
            core_fields = {
                "evidence_id": evidence_id,
                "artifact_id": art_id,
                "source_version": source_version,
                "locator": locator,
                "period": period,
                "unit": str(unit),
                "sign": sign,
                "value": obs_f,
                "recorded_at_utc": str(ts["recorded_at"]),
                "published_at_utc": str(ts["published_at"]),
                "delivered_at_utc": str(ts["delivered_at"]),
                "indexed_at_utc": str(ts["ingested_at"]),
                "claim_kind": "numeric",
            }
            source_cell = dict(
                core_fields,
                metric_label=label,
                reference_value=float(ref_val),
                delta_value=obs_f - float(ref_val),
                artifact_type=doc["artifact_type"],
                file_format=doc["file_format"],
                decision_ids=tuple(doc["decision_ids"]),
                provenance_class="SYNTHETIC",
                text_basis="offline_deterministic_ci_narrative",
            )
            public_claim = dict(core_fields, claim_status="ASSERTED")
            expected = {
                "expected_status": "VALID",
                "expected_accepted": True,
                "expected_value": obs_f,
                "expected_sign": sign,
                "expected_unit": str(unit),
                "expected_period": period,
                "expected_locator": locator,
            }
            records.append(
                {
                    "evidence_id": evidence_id,
                    "artifact_id": art_id,
                    "locator": locator,
                    "period": period,
                    "source_cell": source_cell,
                    "public_claim": public_claim,
                    "expected": expected,
                }
            )
    return records


def _mutate_single_field(field: str, value: Any) -> Any:
    if field == "evidence_id":
        return f"{value}-INVALID"
    if field == "artifact_id":
        return f"{value}-BAD"
    if field == "source_version":
        return f"{value}-stale"
    if field == "locator":
        return "Variance_Calc!B99"
    if field == "period":
        return "1999-01" if value != "1999-01" else "1999-02"
    if field == "unit":
        return "INVALID_UNIT" if value != "INVALID_UNIT" else "bar"
    if field == "sign":
        return "-" if value == "+" else "+"
    if field == "value":
        return float(value) + 1.0
    if field == "recorded_at_utc":
        return "2026-07-02T15:00:00Z" if value != "2026-07-02T15:00:00Z" else "2026-07-03T15:00:00Z"
    if field == "published_at_utc":
        return "2026-07-02T15:05:00Z" if value != "2026-07-02T15:05:00Z" else "2026-07-03T15:05:00Z"
    if field == "delivered_at_utc":
        return "2026-07-02T15:10:00Z" if value != "2026-07-02T15:10:00Z" else "2026-07-03T15:10:00Z"
    if field == "indexed_at_utc":
        return "2026-07-02T15:15:00Z" if value != "2026-07-02T15:15:00Z" else "2026-07-03T15:15:00Z"
    if field == "claim_kind":
        return "motive"
    raise ValueError(f"Unsupported field for mutation: {field!r}")


def generate_j10_mutations(cell_record: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Generate 26 deterministic negative probes (13 fields x {mutation, omission}) for one record."""
    base_claim = dict(cell_record["public_claim"])
    evidence_id = str(base_claim["evidence_id"])
    probes: list[dict[str, Any]] = []
    for field in REQUIRED_COMPARED_FIELDS:
        mutated = dict(base_claim)
        mutated[field] = _mutate_single_field(field, base_claim[field])
        probes.append(
            {
                "probe_id": f"{evidence_id}:{field}:mutation",
                "evidence_id": evidence_id,
                "field": field,
                "mode": "mutation",
                "mutated_claim": mutated,
                "expected_status": "REJECTED",
                "expected_accepted": False,
            }
        )
        omitted = dict(base_claim)
        omitted.pop(field, None)
        probes.append(
            {
                "probe_id": f"{evidence_id}:{field}:omission",
                "evidence_id": evidence_id,
                "field": field,
                "mode": "omission",
                "mutated_claim": omitted,
                "expected_status": "REJECTED",
                "expected_accepted": False,
            }
        )
    return probes


def _record_visible_at_cutoff(record: Mapping[str, Any], cutoff_dt: datetime) -> bool:
    parsed: dict[str, datetime] = {}
    src = record.get("source_cell")
    if not isinstance(src, Mapping):
        return False
    for field in LIFECYCLE_TIMESTAMP_FIELDS:
        dt = _parse_utc_or_none(src.get(field))
        if dt is None or dt > cutoff_dt:
            return False
        parsed[field] = dt
    return _has_monotonic_lifecycle(
        parsed["recorded_at_utc"],
        parsed["published_at_utc"],
        parsed["delivered_at_utc"],
        parsed["indexed_at_utc"],
    )


def _scrub_nested_public_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _scrub_nested_public_value(v) for k, v in value.items() if k in _PUBLIC_SIDE_FIELDS}
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return [_scrub_nested_public_value(item) for item in value]
    return value


def _scrub_public_side(side: Mapping[str, Any]) -> dict[str, Any]:
    return {k: _scrub_nested_public_value(v) for k, v in side.items() if k in _PUBLIC_SIDE_FIELDS}


def _public_claim_copy(raw_claim: Mapping[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for key in PUBLIC_CLAIM_FIELDS:
        if key not in raw_claim:
            continue
        val = raw_claim[key]
        if key == "conflict_counterpart" and isinstance(val, Mapping):
            clean[key] = _scrub_public_side(val)
        elif key == "disputed_sides" and isinstance(val, Sequence) and not isinstance(val, (str, bytes)):
            clean[key] = [
                _scrub_public_side(item) if isinstance(item, Mapping) else item
                for item in val
            ]
        else:
            clean[key] = val
    return clean


def _extract_consistent_evidence_id(record: Mapping[str, Any]) -> str | None:
    if not isinstance(record, Mapping):
        return None
    raw_claim = record.get("public_claim")
    src = record.get("source_cell")
    if not isinstance(raw_claim, Mapping) or not isinstance(src, Mapping):
        return None
    wrapper_id = record.get("evidence_id")
    claim_id = raw_claim.get("evidence_id")
    src_id = src.get("evidence_id")
    if not (_is_nonempty_str(wrapper_id) and _is_nonempty_str(claim_id) and _is_nonempty_str(src_id)):
        return None
    if not (wrapper_id == claim_id == src_id):
        return None
    return wrapper_id


def render_j10_packet(
    records: Sequence[Mapping[str, Any]] | None = None,
    *,
    cutoff_utc: str = J10_DEFAULT_CUTOFF_UTC,
) -> dict[str, Any]:
    """Return strictly separated public `input_packet` (zero expected answers) and `scoring_key`.

    Filters records strictly to `cutoff_utc`, requires consistent wrapper/claim/source
    `evidence_id` values, restricts public claim dicts (including nested conflict objects)
    to `PUBLIC_CLAIM_FIELDS`, and rejects duplicate `evidence_id` values.
    """
    cutoff_dt = parse_utc_timestamp(cutoff_utc)
    resolved = build_j10_tracker_cell_records() if records is None else list(records)

    seen_ids: set[str] = set()
    public_claims: list[dict[str, Any]] = []
    scoring_entries: dict[str, dict[str, Any]] = {}
    for rec in resolved:
        ev_id = _extract_consistent_evidence_id(rec)
        if ev_id is None:
            raise ValueError("Inconsistent or missing evidence_id across wrapper, public_claim, and source_cell")
        if ev_id in seen_ids:
            raise ValueError(f"Duplicate evidence_id in J10 packet: {ev_id}")
        seen_ids.add(ev_id)
        if not _record_visible_at_cutoff(rec, cutoff_dt):
            continue
        public_claims.append(_public_claim_copy(rec["public_claim"]))
        scoring_entries[ev_id] = {
            "expected": dict(rec["expected"]),
            "source_cell": dict(rec["source_cell"]),
            "mutation_count": len(REQUIRED_COMPARED_FIELDS) * 2,
        }

    input_packet = {
        "packet_id": "J10-VOTRK-PUBLIC-INPUT",
        "cutoff_utc": cutoff_utc,
        "claim_count": len(public_claims),
        "compared_fields": REQUIRED_COMPARED_FIELDS,
        "provenance_note": R2_VS_OFFLINE_PROSE_NOTE,
        "scope_note": D09_OUT_OF_SCOPE_NOTE,
        "claims": public_claims,
    }
    scoring_key = {
        "key_id": "J10-VOTRK-SCORING-KEY",
        "cutoff_utc": cutoff_utc,
        "record_count": len(scoring_entries),
        "total_mutation_probes": len(scoring_entries) * len(REQUIRED_COMPARED_FIELDS) * 2,
        "entries": scoring_entries,
    }
    return {"input_packet": input_packet, "scoring_key": scoring_key}


def filter_eligible_public_records(
    records: Sequence[Mapping[str, Any]],
    *,
    cutoff_utc: str,
    authorized_ids: frozenset[str],
    receipt_ids: frozenset[str],
    channel_ok_ids: frozenset[str],
    purpose_ok_ids: frozenset[str],
    withdrawn_ids: frozenset[str] = frozenset(),
    overlap_ids: frozenset[str] = frozenset(),
) -> tuple[dict[str, Any], ...]:
    """Return only eligible public claim dicts passing V02 gates, ID consistency, and cutoff checks."""
    out: list[dict[str, Any]] = []
    for rec in records:
        ev_id = _extract_consistent_evidence_id(rec)
        if ev_id is None:
            continue
        res = validate_claim_against_source_cell(
            rec["public_claim"],
            rec["source_cell"],
            cutoff_utc=cutoff_utc,
            authorized=ev_id in authorized_ids,
            has_receipt=ev_id in receipt_ids,
            channel_matches=ev_id in channel_ok_ids,
            purpose_matches=ev_id in purpose_ok_ids,
            withdrawn=ev_id in withdrawn_ids,
            interval_overlaps=ev_id in overlap_ids,
        )
        if res["accepted"]:
            out.append(_public_claim_copy(rec["public_claim"]))
    return tuple(out)


def render_tracker_xlsx_bytes(artifact_id: str = J10_JUNE_ARTIFACT_ID) -> tuple[dict[str, Any], bytes]:
    """Render one VOTRK workbook offline using deterministic CI prose (zero R2 calls)."""
    from generators.ppc018_corpus_catalog import build_corpus_catalog
    from generators.ppc018_kimi_author import build_deterministic_ci_narrative
    from generators.ppc018_native_renderers import render_native_artifact
    from generators.ppc018_world_alignment import build_world_alignment_snapshot

    snapshot = build_world_alignment_snapshot()
    obs_catalog = build_corpus_catalog(snapshot)["observable_catalog"]
    doc = next(d for d in obs_catalog["documents"] if d["artifact_id"] == artifact_id)
    narrative = build_deterministic_ci_narrative(doc)
    raw_bytes = render_native_artifact(doc, narrative, obs_catalog["alignment_digest_sha256"])
    return doc, raw_bytes


def read_variance_calc_cells(raw_xlsx_bytes: bytes) -> dict[str, dict[str, Any]]:
    """Extract `Variance_Calc!B{r}` values and units from rendered XLSX bytes."""
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(raw_xlsx_bytes), data_only=False)
    ws = wb["Variance_Calc"]
    cells: dict[str, dict[str, Any]] = {}
    for row_idx in range(2, ws.max_row + 1):
        label = ws.cell(row=row_idx, column=1).value
        observed = ws.cell(row=row_idx, column=2).value
        ref = ws.cell(row=row_idx, column=3).value
        unit = ws.cell(row=row_idx, column=6).value
        if label is None:
            continue
        cells[f"Variance_Calc!B{row_idx}"] = {
            "metric_label": str(label),
            "value": float(observed),
            "reference_value": float(ref),
            "unit": str(unit),
        }
    return cells
