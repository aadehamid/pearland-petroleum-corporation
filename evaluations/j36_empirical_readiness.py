#!/usr/bin/env python3
"""J36 / Issue #154: PO-12a / E7 empirical-review readiness package.

Prepares the existing five PO-12a benchmark cases, restated ADR-0062 acceptance rules,
the single narrow high-severity FCC gas exception, D03 Equinor cut-level completeness
audit, D09 claim-label rules, missing primary references, and E7 / Turing separation
for independent review.

This module is strictly read-only and never promotes PO-12a or E7. It never reads
`evaluation/hidden/*` files, never fabricates missing textbook editions or reviewer
records, and keeps top-level imports stdlib-only so CrossHair can check its pure
contract functions directly under `--no-project --python 3.12`.
"""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any

from lakehouse.delta.reader_as_of import parse_utc_timestamp

REPO_ROOT = Path(__file__).resolve().parent.parent

READINESS_PACKAGE_STATUS = "PREPARED_FOR_INDEPENDENT_REVIEW"
FORMAL_E7_STATUS = "OPEN_AWAITING_PRIVATE_HISTORIAN_AND_3_REVIEWERS"

PO12A_TOTAL_CRUDE_BBL_PER_DAY = 180_000.0
PO12A_HIGH_SEVERITY_MODE = "holdout_light_sweet_high_severity_fcc"
PO12A_HIGH_SEVERITY_FCC_T_RXR_C = 532.0
PO12A_HIGH_SEVERITY_FCC_CAT_TO_OIL = 7.0
PO12A_GAS_NOMINAL_LOW_WT_PCT = 16.0
PO12A_GAS_NOMINAL_HIGH_WT_PCT = 22.0
PO12A_GAS_EXCEPTION_VALUE_WT_PCT = 22.09
PO12A_GAS_EXCEPTION_LOW_WT_PCT = 21.94
PO12A_GAS_EXCEPTION_HIGH_WT_PCT = 22.24

FORMAL_E7_MIN_REVIEWERS = 3
FORMAL_E7_HIDDEN_BUCKET = "pearland-petroleum-hidden"
FORMAL_E7_HIDDEN_PREFIX = "evaluation/hidden/"

D09_ALLOWED_CLAIM_LABELS: frozenset[str] = frozenset(
    {"supported", "contradicted", "stale", "unknown"}
)

D03_REQUIRED_FIELDS: tuple[str, ...] = (
    "native_boiling_interval",
    "mass_yield",
    "s_n_h_coverage",
    "method_and_basis",
    "reporting_limit",
    "uncertainty",
    "receipt_times",
    "custody",
    "retest_reason",
    "explicit_missingness",
)

D03_MISSING_EQUINOR_VINTAGE_METADATA: tuple[str, ...] = (
    "method_and_basis",
    "reporting_limit",
    "uncertainty",
    "receipt_times",
    "custody",
    "retest_reason",
    "explicit_missingness",
)

_MAX_EXACT_IEEE754_INT = 1 << 53

_LEGACY_FLAGGED_PATH = "evaluation/hidden/wm2_blind_eval_answer_key.json"
_LEGACY_FLAGGED_CITATION = "ADR-0082:48"
_LEGACY_FLAGGED_PATH_RE = re.compile(r"legacy_flagged_tracked_files\[\d+\]\.flagged_path")

_COMMON_FORBIDDEN_SUBSTRINGS: tuple[str, ...] = (
    "seed_salt",
    "row_offset",
    "benchmark_row_start",
    "benchmark_row_end",
    "salt_hex",
    "derived_seed",
    "ground_truth_label",
    "ppc-hidden-scorekey-",
    "ppc_hidden_wm2_blind_eval_key_do_not_export",
    "ppc_hidden_e7_blind_panel_answer_key_do_not_export",
    "ppc_hidden_wm3_turing_answer_key_do_not_export",
    "blind_eval_key",
    "salted_hidden_eval_context",
    "heldout_segment_index",
    "synthetic_index",
    "hidden_canary",
    "root_seed_secret",
    "hidden_scoring_key",
    "real_cep_fcc",
    "synthetic_ppc_wm2",
    "synthetic_wm3",
    "realism_prior",
)

_FORBIDDEN_KEY_SUBSTRINGS: tuple[str, ...] = (
    "answer_key",
    *_COMMON_FORBIDDEN_SUBSTRINGS,
)

_FORBIDDEN_VALUE_SUBSTRINGS: tuple[str, ...] = _COMMON_FORBIDDEN_SUBSTRINGS

PO12A_BENCHMARK_CASES: tuple[dict[str, Any], ...] = (
    {
        "mode_name": "train_nominal_design_blend",
        "set": "training",
        "total_crude_bbl_per_day": 180_000.0,
        "crude_charge_bbl_per_day": {"light": 54_000, "medium": 90_000, "heavy": 36_000},
        "recycle_compressor_pct": 100.0,
        "smr_h2_t_per_day": 107.0,
        "fcc_t_rxr_c": 525.0,
        "fcc_cat_to_oil": 6.5,
        "gas_yield_wt_pct_review005": 20.58,
        "gas_yield_exception_applies": False,
        "plant_c3_plus_gain_pct_review005": 3.8273,
        "plant_c5_plus_gain_pct_review005": -4.1693,
        "hcu_c5_plus_gain_pct_review005": 8.4442,
        "hcu_h2_uptake_scf_per_bbl_review005": 1259.5924,
    },
    {
        "mode_name": "train_uc1_compressor_derate_75pct",
        "set": "training",
        "total_crude_bbl_per_day": 180_000.0,
        "crude_charge_bbl_per_day": {"light": 54_000, "medium": 90_000, "heavy": 36_000},
        "recycle_compressor_pct": 75.0,
        "smr_h2_t_per_day": 107.0,
        "fcc_t_rxr_c": 525.0,
        "fcc_cat_to_oil": 6.5,
        "gas_yield_wt_pct_review005": 20.58,
        "gas_yield_exception_applies": False,
        "plant_c3_plus_gain_pct_review005": 3.4670,
        "plant_c5_plus_gain_pct_review005": -4.3799,
        "hcu_c5_plus_gain_pct_review005": 8.4442,
        "hcu_h2_uptake_scf_per_bbl_review005": 1259.5924,
    },
    {
        "mode_name": "holdout_uc4_heavy_sour_swing",
        "set": "holdout",
        "total_crude_bbl_per_day": 180_000.0,
        "crude_charge_bbl_per_day": {"light": 36_000, "medium": 72_000, "heavy": 72_000},
        "recycle_compressor_pct": 100.0,
        "smr_h2_t_per_day": 115.0,
        "fcc_t_rxr_c": 525.0,
        "fcc_cat_to_oil": 6.5,
        "gas_yield_wt_pct_review005": 20.58,
        "gas_yield_exception_applies": False,
        "plant_c3_plus_gain_pct_review005": 3.9903,
        "plant_c5_plus_gain_pct_review005": -3.4839,
        "hcu_c5_plus_gain_pct_review005": 8.1895,
        "hcu_h2_uptake_scf_per_bbl_review005": 1259.2304,
    },
    {
        "mode_name": "holdout_light_sweet_high_severity_fcc",
        "set": "holdout",
        "total_crude_bbl_per_day": 180_000.0,
        "crude_charge_bbl_per_day": {"light": 90_000, "medium": 72_000, "heavy": 18_000},
        "recycle_compressor_pct": 100.0,
        "smr_h2_t_per_day": 107.0,
        "fcc_t_rxr_c": 532.0,
        "fcc_cat_to_oil": 7.0,
        "gas_yield_wt_pct_review005": 22.09,
        "gas_yield_exception_applies": True,
        "plant_c3_plus_gain_pct_review005": 3.5682,
        "plant_c5_plus_gain_pct_review005": -4.9808,
        "hcu_c5_plus_gain_pct_review005": 8.6364,
        "hcu_h2_uptake_scf_per_bbl_review005": 1258.0075,
    },
    {
        "mode_name": "holdout_uc2_smr_h2_constrained",
        "set": "holdout",
        "total_crude_bbl_per_day": 180_000.0,
        "crude_charge_bbl_per_day": {"light": 54_000, "medium": 90_000, "heavy": 36_000},
        "recycle_compressor_pct": 75.0,
        "smr_h2_t_per_day": 60.0,
        "fcc_t_rxr_c": 525.0,
        "fcc_cat_to_oil": 6.5,
        "gas_yield_wt_pct_review005": 20.58,
        "gas_yield_exception_applies": False,
        "plant_c3_plus_gain_pct_review005": 3.0028,
        "plant_c5_plus_gain_pct_review005": -4.6515,
        "hcu_c5_plus_gain_pct_review005": 8.4442,
        "hcu_h2_uptake_scf_per_bbl_review005": 1259.5924,
    },
)


def _require_strict_real(value: Any, name: str) -> float:
    """Return float(value) or raise ValueError for bool, NaN, Inf, non-real, or |int| > 2**53."""
    if isinstance(value, bool):
        raise ValueError(f"{name} must not be bool")
    if isinstance(value, int):
        if abs(value) > _MAX_EXACT_IEEE754_INT:
            raise ValueError(f"{name} integer exceeds exact IEEE-754 float64 range")
        return float(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{name} must be finite")
        return value
    raise ValueError(f"{name} must be int or float")


def _require_strict_int(value: Any, name: str) -> int:
    """Return int value or raise ValueError for bool, non-int, or |int| > 2**53."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be a non-bool int")
    if abs(value) > _MAX_EXACT_IEEE754_INT:
        raise ValueError(f"{name} exceeds exact IEEE-754 integer range")
    return value


def _require_strict_bool(value: Any, name: str) -> bool:
    """Return exact bool or raise ValueError."""
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be bool")
    return value


def _require_nonempty_str(value: Any, name: str) -> str:
    """Return non-empty stripped string validity check (original value) or raise ValueError."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def check_po12a_denominator(total_crude_bbl: float) -> bool:
    """V25 gate: accept only the exact approved 180,000.0 bbl/day PO-12a basis."""
    denom = _require_strict_real(total_crude_bbl, "total_crude_bbl")
    if denom <= 0.0:
        raise ValueError("total_crude_bbl must be strictly positive")
    return denom == PO12A_TOTAL_CRUDE_BBL_PER_DAY


def check_po12a_gas_yield_envelope(
    mode_name: str,
    fcc_t_rxr_c: float,
    fcc_cat_to_oil: float,
    gas_wt_pct: float,
) -> bool:
    """V25 gate: restrict the 22.09 wt% FCC gas exception to the single approved holdout."""
    _require_nonempty_str(mode_name, "mode_name")
    temp_c = _require_strict_real(fcc_t_rxr_c, "fcc_t_rxr_c")
    cto = _require_strict_real(fcc_cat_to_oil, "fcc_cat_to_oil")
    gas = _require_strict_real(gas_wt_pct, "gas_wt_pct")

    if temp_c <= 0.0:
        raise ValueError("fcc_t_rxr_c must be strictly positive")
    if cto <= 0.0:
        raise ValueError("fcc_cat_to_oil must be strictly positive")
    if gas < 0.0 or gas > 100.0:
        raise ValueError("gas_wt_pct must be within [0.0, 100.0]")

    if (
        mode_name == PO12A_HIGH_SEVERITY_MODE
        and temp_c == PO12A_HIGH_SEVERITY_FCC_T_RXR_C
        and cto == PO12A_HIGH_SEVERITY_FCC_CAT_TO_OIL
    ):
        return PO12A_GAS_EXCEPTION_LOW_WT_PCT <= gas <= PO12A_GAS_EXCEPTION_HIGH_WT_PCT
    return PO12A_GAS_NOMINAL_LOW_WT_PCT <= gas <= PO12A_GAS_NOMINAL_HIGH_WT_PCT


def check_formal_e7_eligibility(
    *,
    source_archive_public: bool,
    labelled_normal_operation: bool,
    reviewer_count: int,
    author_overlap: bool,
    bucket_name: str,
    key_prefix: str,
    has_secret_or_seed_marker: bool,
) -> dict[str, Any]:
    """V25 gate: fail-closed eligibility check for formal private multi-reviewer E7."""
    is_public = _require_strict_bool(source_archive_public, "source_archive_public")
    is_labelled = _require_strict_bool(labelled_normal_operation, "labelled_normal_operation")
    rev_count = _require_strict_int(reviewer_count, "reviewer_count")
    has_overlap = _require_strict_bool(author_overlap, "author_overlap")
    has_secret = _require_strict_bool(has_secret_or_seed_marker, "has_secret_or_seed_marker")
    if not isinstance(bucket_name, str):
        raise ValueError("bucket_name must be str")
    if not isinstance(key_prefix, str):
        raise ValueError("key_prefix must be str")
    if rev_count < 0:
        raise ValueError("reviewer_count must be non-negative")

    reasons: list[str] = []
    if is_public:
        reasons.append("PUBLIC_SOURCE_ARCHIVE")
    if not is_labelled:
        reasons.append("MISSING_LABELLED_NORMAL_OPERATION")
    if rev_count < FORMAL_E7_MIN_REVIEWERS:
        reasons.append("INSUFFICIENT_REVIEWERS")
    if has_overlap:
        reasons.append("AUTHOR_REVIEWER_OVERLAP")
    if bucket_name != FORMAL_E7_HIDDEN_BUCKET:
        reasons.append("WRONG_BUCKET")
    if ".." in key_prefix or "\\" in key_prefix:
        reasons.append("INVALID_KEY_PREFIX")
    elif not key_prefix.startswith(FORMAL_E7_HIDDEN_PREFIX):
        reasons.append("WRONG_KEY_PREFIX")
    if has_secret:
        reasons.append("SECRET_OR_SEED_MARKER_PRESENT")

    return {
        "formal_e7_eligible": len(reasons) == 0,
        "open_reason_codes": reasons,
        "required_bucket": FORMAL_E7_HIDDEN_BUCKET,
        "required_key_prefix": FORMAL_E7_HIDDEN_PREFIX,
        "min_reviewers": FORMAL_E7_MIN_REVIEWERS,
        "checked_reviewer_count": rev_count,
        "staging_public_pack_separated": True,
        "single_reviewer_turing_separated": True,
    }


def _is_field_present(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, Mapping):
        return len(value) > 0
    if isinstance(value, (list, tuple)):
        return len(value) > 0
    if isinstance(value, bool):
        return True
    if isinstance(value, (int, float)):
        try:
            _require_strict_real(value, "field")
        except ValueError:
            return False
        return True
    return False


def validate_d03_cut_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one D03 cut record without backfilling or fabricating missing fields."""
    if not isinstance(record, Mapping):
        raise ValueError("D03 cut record must be a mapping")

    cut_label = record.get("cut_label")
    is_vr_550_fbp = (cut_label == "550-FBP") or (record.get("is_vr_550_fbp") is True)

    field_status: dict[str, str] = {}
    missing_fields: list[str] = []
    violations: list[str] = []

    for field in D03_REQUIRED_FIELDS:
        raw = record.get(field)

        # Validate mass_yield strictly before generic presence checks so NaN/Inf/bool/huge int
        # report INVALID rather than MISSING.
        if field == "mass_yield":
            if raw is None:
                field_status[field] = "MISSING"
                missing_fields.append(field)
                continue
            try:
                mass_yield = _require_strict_real(raw, "mass_yield")
            except ValueError:
                field_status[field] = "INVALID"
                violations.append("INVALID_MASS_YIELD")
                continue
            if mass_yield < 0.0 or mass_yield > 100.0:
                field_status[field] = "INVALID"
                violations.append("MASS_YIELD_OUT_OF_RANGE")
                continue
            field_status[field] = "PRESENT"
            continue

        if not _is_field_present(raw):
            field_status[field] = "MISSING"
            missing_fields.append(field)
            continue

        if field == "native_boiling_interval":
            if not isinstance(raw, Mapping) or "start_c" not in raw or "end_c" not in raw:
                field_status[field] = "INVALID"
                violations.append("INVALID_NATIVE_BOILING_INTERVAL")
                continue
            if raw.get("start_c") is None or raw.get("end_c") is None:
                field_status[field] = "MISSING"
                missing_fields.append(field)
                continue
            try:
                start_c = _require_strict_real(raw["start_c"], "native_boiling_interval.start_c")
                end_c = _require_strict_real(raw["end_c"], "native_boiling_interval.end_c")
            except ValueError:
                field_status[field] = "INVALID"
                violations.append("INVALID_NATIVE_BOILING_INTERVAL")
                continue
            if start_c > end_c:
                field_status[field] = "INVALID"
                violations.append("INVALID_NATIVE_BOILING_INTERVAL")
                continue

        if field == "s_n_h_coverage":
            if not isinstance(raw, Mapping) or not {"S", "N", "H"}.issubset(set(raw.keys())):
                field_status[field] = "MISSING"
                missing_fields.append(field)
                continue
            nested_missing = False
            nested_invalid = False
            for elem in ("S", "N", "H"):
                elem_val = raw.get(elem)
                if elem_val is None:
                    nested_missing = True
                elif not isinstance(elem_val, str) or not elem_val.strip():
                    nested_invalid = True
            if nested_invalid:
                field_status[field] = "INVALID"
                violations.append("INVALID_S_N_H_COVERAGE")
                continue
            if nested_missing:
                field_status[field] = "MISSING"
                missing_fields.append(field)
                continue
            if is_vr_550_fbp and raw.get("H") != "ESTIMATED":
                field_status[field] = "INVALID"
                violations.append("VR_550_FBP_COVERAGE_H_MUST_BE_ESTIMATED")
                continue

        if field == "receipt_times":
            if not isinstance(raw, Mapping) or len(raw) == 0:
                field_status[field] = "INVALID"
                violations.append("INVALID_RECEIPT_TIMES")
                continue
            bad_ts = False
            missing_ts = False
            for ts_val in raw.values():
                if ts_val is None:
                    missing_ts = True
                    continue
                if not isinstance(ts_val, str) or not ts_val.strip():
                    bad_ts = True
                    continue
                try:
                    parse_utc_timestamp(ts_val)
                except ValueError:
                    bad_ts = True
            if bad_ts:
                field_status[field] = "INVALID"
                violations.append("INVALID_RECEIPT_TIMES")
                continue
            if missing_ts:
                field_status[field] = "MISSING"
                missing_fields.append(field)
                continue

        field_status[field] = "PRESENT"

    # Oxygen provenance MUST be ESTIMATED whenever checked.
    oxygen_prov = record.get("oxygen_provenance")
    if oxygen_prov is None:
        oxygen_status = "MISSING"
        missing_fields.append("oxygen_provenance")
    elif oxygen_prov == "ESTIMATED":
        oxygen_status = "ESTIMATED"
    else:
        oxygen_status = "INVALID"
        violations.append("OXYGEN_MUST_BE_ESTIMATED")

    # Residual 550-FBP VR hydrogen provenance MUST be ESTIMATED.
    if is_vr_550_fbp:
        vr_h_prov = record.get("vr_hydrogen_provenance", record.get("hydrogen_provenance"))
        if vr_h_prov is None:
            vr_h_status = "MISSING"
            missing_fields.append("vr_hydrogen_provenance")
        elif vr_h_prov == "ESTIMATED":
            vr_h_status = "ESTIMATED"
        else:
            vr_h_status = "INVALID"
            violations.append("VR_550_FBP_HYDROGEN_MUST_BE_ESTIMATED")
    else:
        vr_h_status = "NOT_APPLICABLE"

    return {
        "cut_label": cut_label if isinstance(cut_label, str) else None,
        "complete": (len(missing_fields) == 0 and len(violations) == 0),
        "field_status": field_status,
        "missing_fields": missing_fields,
        "violations": violations,
        "oxygen_provenance_status": oxygen_status,
        "vr_hydrogen_provenance_status": vr_h_status,
    }


def validate_d09_claim(claim: Mapping[str, Any]) -> bool:
    """Validate a D09 evidence claim record and its formal-E7 promotion constraints."""
    if not isinstance(claim, Mapping):
        raise ValueError("D09 claim must be a mapping")

    label = claim.get("label")
    if not isinstance(label, str) or (
        label != "supported"
        and label != "contradicted"
        and label != "stale"
        and label != "unknown"
    ):
        return False

    for meta_key in ("reviewer_id", "reviewer_kind", "reviewed_at_utc"):
        val = claim.get(meta_key)
        if not isinstance(val, str) or not val.strip():
            return False

    try:
        parse_utc_timestamp(claim["reviewed_at_utc"])
    except ValueError:
        return False

    if "author_overlap" in claim:
        if not isinstance(claim["author_overlap"], bool) or claim["author_overlap"]:
            return False

    if claim.get("grants_formal_e7", False) is True:
        if label != "supported":
            return False
        if claim.get("private_rights_cleared_normal_op_ref") is not True:
            return False
        if claim.get("source_archive_public") is not False:
            return False
        if claim.get("author_overlap") is not False:
            return False
        try:
            rev_count = _require_strict_int(claim.get("reviewer_count"), "reviewer_count")
        except ValueError:
            return False
        if rev_count < FORMAL_E7_MIN_REVIEWERS:
            return False
    elif "grants_formal_e7" in claim and not isinstance(claim["grants_formal_e7"], bool):
        return False

    return True


def scan_j36_readiness_payload(payload: Any) -> list[str]:
    """Scan an emitted readiness payload for holdout, answer-key, seed, or offset leaks."""
    findings: list[str] = []

    def _walk(node: Any, path: str) -> None:
        if isinstance(node, Mapping):
            for k, v in node.items():
                key_str = str(k)
                key_lower = key_str.lower()
                child_path = f"{path}.{key_str}" if path else key_str
                for marker in _FORBIDDEN_KEY_SUBSTRINGS:
                    if marker in key_lower:
                        findings.append(f"forbidden key marker {marker!r} at {child_path}")
                _walk(v, child_path)
        elif isinstance(node, (list, tuple, set, frozenset)):
            for idx, item in enumerate(node):
                _walk(item, f"{path}[{idx}]")
        elif isinstance(node, (bytes, bytearray)):
            _walk(bytes(node).decode("utf-8", errors="replace"), path)
        elif isinstance(node, str):
            val_lower = node.lower()
            for marker in _FORBIDDEN_VALUE_SUBSTRINGS:
                if marker in val_lower:
                    findings.append(f"forbidden value marker {marker!r} at {path}")
            if "answer_key" in val_lower:
                allowed_ref = (
                    node == _LEGACY_FLAGGED_PATH
                    and bool(_LEGACY_FLAGGED_PATH_RE.fullmatch(path))
                )
                if not allowed_ref:
                    findings.append(f"forbidden value marker 'answer_key' at {path}")

    _walk(payload, "")
    return findings


def _audit_equinor_d03_vintage(vintage_path: Path) -> dict[str, Any]:
    raw = json.loads(vintage_path.read_text(encoding="utf-8"))
    assays = raw.get("assays", {})
    crude_audits: dict[str, Any] = {}
    for crude_key, assay in sorted(assays.items()):
        cuts = assay.get("observed_tbp_cuts", [])
        null_counts: dict[str, int] = {}
        null_cut_labels: dict[str, list[str]] = {}
        for cut in cuts:
            label = str(cut.get("cut_label", "UNKNOWN"))
            for field, val in sorted(cut.items()):
                if val is None:
                    null_counts[field] = null_counts.get(field, 0) + 1
                    null_cut_labels.setdefault(field, []).append(label)
        obs_props = assay.get("observed_properties", {})
        field_prov = assay.get("field_provenance", {})
        crude_audits[crude_key] = {
            "assay_id": assay.get("assay_id"),
            "raw_xlsx_sha256": assay.get("raw_xlsx_sha256"),
            "cut_count": len(cuts),
            "total_13_cut_yield_wt_pct": obs_props.get("total_13_cut_yield_wt_pct"),
            "tan_mg_koh_g_missing": obs_props.get("total_acid_number_mg_koh_g") is None,
            "cut_null_counts": dict(sorted(null_counts.items())),
            "cut_null_labels": dict(sorted(null_cut_labels.items())),
            "missing_d03_metadata_fields": list(D03_MISSING_EQUINOR_VINTAGE_METADATA),
            "oxygen_provenance": field_prov.get("o_wt_frac"),
            "oxygen_marked_estimated": str(field_prov.get("o_wt_frac", "")).startswith("ESTIMATED"),
            "whole_crude_hydrogen_provenance": field_prov.get("h_wt_frac"),
            "vr_550_fbp_h_marked_estimated": (
                "ESTIMATED 550-FBP VR H" in str(field_prov.get("h_wt_frac", ""))
            ),
            "d03_complete": False,
        }
    return {
        "source_path": "fixtures/golden/equinor_crude_assays_vintage.json",
        "manifest_sha256": raw.get("manifest_sha256"),
        "vintage": raw.get("vintage"),
        "provenance_class": raw.get("provenance_class"),
        "crude_count": len(crude_audits),
        "crudes": crude_audits,
        "missing_d03_metadata_fields": list(D03_MISSING_EQUINOR_VINTAGE_METADATA),
        "backfill_performed": False,
    }


def _resolve_checked_revision(repo_root: Path) -> str:
    import subprocess

    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except OSError:
        pass
    return "UNKNOWN"


def build_j36_readiness_package(
    *,
    checked_revision: str | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Build the read-only, SHA-256-digested J36 empirical-review readiness package."""
    root = repo_root if repo_root is not None else REPO_ROOT
    revision = (
        checked_revision
        if checked_revision is not None
        else _resolve_checked_revision(root)
    )
    _require_nonempty_str(revision, "checked_revision")

    # Read-only golden JSON inspection (never reads evaluation/hidden/*).
    equinor_audit = _audit_equinor_d03_vintage(
        root / "fixtures" / "golden" / "equinor_crude_assays_vintage.json"
    )
    wm2_e7 = json.loads(
        (root / "fixtures" / "golden" / "wm2_e7_r2_publication_evidence.json").read_text(
            encoding="utf-8"
        )
    )
    wm3_turing = json.loads(
        (root / "fixtures" / "golden" / "wm3_blind_turing_attestation.json").read_text(
            encoding="utf-8"
        )
    )
    wm3_val = json.loads(
        (root / "fixtures" / "golden" / "wm3_plantwide_validation_evidence.json").read_text(
            encoding="utf-8"
        )
    )

    disc = wm2_e7.get("source_archive_disclosure", {})
    formal_e7_check = check_formal_e7_eligibility(
        source_archive_public=bool(disc.get("upstream_archive_public_mit", True)),
        labelled_normal_operation=False,
        reviewer_count=0,
        author_overlap=False,
        bucket_name=str(wm2_e7.get("hidden_answer_key_r2_publication", {}).get("bucket", "")),
        key_prefix=str(wm2_e7.get("e7_protocol_template", {}).get("answer_key_prefix", "")),
        has_secret_or_seed_marker=False,
    )

    package: dict[str, Any] = {
        "package_id": "PPC-J36-EMPIRICAL-READINESS",
        "issue_number": 154,
        "schema_version": "1.0.0",
        "provenance_class": "DERIVED",
        "checked_revision": revision,
        "package_status": READINESS_PACKAGE_STATUS,
        "self_promoted_po12a": False,
        "self_promoted_e7": False,
        "po12a_benchmark": {
            "provenance_class": "SYNTHETIC",
            "source_report": (
                "docs/enterprise-architecture/independent-review/"
                "PPC-REVIEW-005_PO-12a_Refinery_A_Empirical_Plausibility_Benchmark_Report.md"
            ),
            "governing_adr": "ADR-0062",
            "case_count": len(PO12A_BENCHMARK_CASES),
            "approved_total_crude_bbl_per_day": PO12A_TOTAL_CRUDE_BBL_PER_DAY,
            "restated_acceptance_rules": {
                "plant_c3_plus_volumetric_gain_pct": [2.5, 4.5],
                "hcu_c5_plus_volumetric_gain_pct": [4.0, 10.0],
                "hcu_h2_uptake_scf_per_bbl": [1000.0, 2500.0],
                "fcc_conversion_wt_pct": [70.0, 78.0],
                "fcc_naphtha_wt_pct": [44.0, 52.0],
                "fcc_gas_nominal_wt_pct": [
                    PO12A_GAS_NOMINAL_LOW_WT_PCT,
                    PO12A_GAS_NOMINAL_HIGH_WT_PCT,
                ],
                "fcc_lco_wt_pct": [14.0, 20.0],
                "fcc_slurry_wt_pct": [5.0, 9.0],
                "fcc_coke_wt_pct": [4.5, 6.5],
                "max_relative_residual_tolerance": 1e-9,
                "original_pre_adr0062_plant_c5_plus_band_pct": [4.0, 10.0],
            },
            "single_approved_exception": {
                "mode_name": PO12A_HIGH_SEVERITY_MODE,
                "fcc_t_rxr_c": PO12A_HIGH_SEVERITY_FCC_T_RXR_C,
                "fcc_cat_to_oil": PO12A_HIGH_SEVERITY_FCC_CAT_TO_OIL,
                "observed_gas_wt_pct": PO12A_GAS_EXCEPTION_VALUE_WT_PCT,
                "regression_envelope_wt_pct": [
                    PO12A_GAS_EXCEPTION_LOW_WT_PCT,
                    PO12A_GAS_EXCEPTION_HIGH_WT_PCT,
                ],
                "decision_basis": "ADR-0062 Decision 2 Option 1",
                "generalization_permitted": False,
            },
            "cases": [dict(c) for c in PO12A_BENCHMARK_CASES],
        },
        "missing_references_and_reviewer_notes": [
            {
                "reference": "Gary-Handwerk",
                "status": "MISSING",
                "detail": "Primary edition is not pinned in the repository and was not cross-checked.",
            },
            {
                "reference": "Maples",
                "status": "MISSING",
                "detail": "Primary edition is not pinned in the repository and was not cross-checked.",
            },
            {
                "reference": "GPSA",
                "status": "MISSING",
                "detail": "Primary edition is not pinned in the repository and was not cross-checked.",
            },
            {
                "reference": "EIA PADD 3 processing gain",
                "status": "GLOSSARY_ONLY",
                "detail": (
                    "Only the glossary definition was checked in PPC-REVIEW-005; "
                    "product-level EIA inclusions were not cross-checked."
                ),
            },
            {
                "reference": "PPC-REVIEW-005 reviewer qualification",
                "status": "AI_REVIEWER_ONLY",
                "detail": (
                    "PPC-REVIEW-005 was authored by AI model Claude Fable 5.2, not a human "
                    "process engineer. ADR-0062 conditionally accepted it for v1 synthetic "
                    "qualification only."
                ),
            },
        ],
        "e7_and_turing_separation": {
            "formal_e7_status": FORMAL_E7_STATUS,
            "formal_e7_eligibility_check": formal_e7_check,
            "staging_public_pack": {
                "panel_id": wm2_e7.get("panel_id"),
                "panel_stage": disc.get("panel_stage"),
                "source_evidence_path": "fixtures/golden/wm2_e7_r2_publication_evidence.json",
                "evidence_digest_sha256": wm2_e7.get("evidence_digest_sha256"),
                "upstream_archive_public_mit": bool(disc.get("upstream_archive_public_mit")),
                "formal_reviewer_count": 0,
                "formal_e7_protocol_qualified": bool(disc.get("formal_e7_protocol_qualified")),
                "formal_e7_panel_executed": bool(disc.get("formal_e7_panel_executed")),
                "blocking_protocol_gaps": list(disc.get("blocking_protocol_gaps", [])),
            },
            "single_reviewer_turing": {
                "panel_id": wm3_turing.get("panel_id"),
                "attestation_panel_stage": wm3_turing.get("panel_stage"),
                "wm3_gate_status": wm3_val.get("wm3_gate_status"),
                "wm3_provisional_promotion_adr": wm3_val.get("wm3_provisional_promotion_adr"),
                "source_attestation_path": "fixtures/golden/wm3_blind_turing_attestation.json",
                "evidence_digest_sha256": wm3_turing.get("evidence_digest_sha256"),
                "reviewer_count": 1,
                "formal_e7_protocol_qualified": bool(
                    wm3_turing.get("formal_e7_protocol_qualified", False)
                ),
                "formal_e7_blind_panel_executed": bool(
                    wm3_val.get("formal_e7_blind_panel_executed", False)
                ),
            },
        },
        "d03_equinor_audit": equinor_audit,
        "d09_claim_rules": {
            "allowed_labels": sorted(D09_ALLOWED_CLAIM_LABELS),
            "requires_independent_reviewer_metadata": [
                "reviewer_id",
                "reviewer_kind",
                "reviewed_at_utc",
            ],
            "formal_e7_requires_private_rights_cleared_normal_op_ref": True,
        },
        "legacy_flagged_tracked_files": [
            {
                "flagged_path": _LEGACY_FLAGGED_PATH,
                "citation": _LEGACY_FLAGGED_CITATION,
                "contents_read": False,
                "status": "FLAGGED_LEGACY_TRACKED_FILE_NOT_USED_FOR_ACTIVE_SCORING",
            }
        ],
        "checks_not_run": [
            "Live >= 3-reviewer human blind panel over a private non-public plant historian archive (NOT_RUN).",
            "Live Cloudflare R2 bucket and HTTP 403 credential-boundary check (NOT_RUN in offline builder).",
            "Cross-check against unpinned primary editions of Gary-Handwerk, Maples, and GPSA (NOT_RUN).",
            "Full EIA PADD 3 product-inclusion check beyond glossary definition (NOT_RUN).",
            "Inspection of evaluation/hidden/* file contents (deliberately excluded; NOT_RUN).",
        ],
    }

    leaks = scan_j36_readiness_payload(package)
    if leaks:
        raise ValueError(f"J36 readiness package failed leak scan: {leaks}")

    canonical = json.dumps(package, sort_keys=True, separators=(",", ":")).encode("utf-8")
    package["package_digest_sha256"] = hashlib.sha256(canonical).hexdigest()
    return package
