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

import base64
import binascii
from collections import deque
from collections.abc import Mapping
import copy
import gzip
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import re
from typing import Any, NamedTuple
import unicodedata
import zlib

from generators.crude_inlet_reconciliation import (
    VALID_PROVENANCE_CLASSES,
    _parse_cut_endpoint,
)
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

# Explicit allowlist of human reviewer kinds eligible to grant formal E7
# (ADR-0076 D-09, ADR-0078, PPC-REVIEW-004 row E7).
D09_HUMAN_REVIEWER_KINDS: tuple[str, ...] = (
    "human_process_engineer",
    "independent_human_process_engineer",
    "independent_process_engineer",
    "human_panel_reviewer",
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

_LEGACY_FLAGGED_PATHS: tuple[str, ...] = (
    "evaluation/hidden/wm2_blind_eval_answer_key.json",
    "evaluation/hidden/refinery_a_realism_priors_v2.yaml",
)
_LEGACY_FLAGGED_CITATION = "ADR-0082:48"

_COMMON_FORBIDDEN_SUBSTRINGS: tuple[str, ...] = (
    "seed_salt",
    "seed_salt_hex",
    "preregistered_seed_salt_sha256",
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
    "e7_blind_eval_answer_key",
    "salted_hidden_eval_context",
    "heldout_segment_index",
    "synthetic_index",
    "hidden_canary",
    "root_seed_secret",
    "hidden_scoring_key",
    "hidden_truth",
    "canonical_world_snapshots",
    "canonical_world_truth",
    "evaluation_scoring_keys",
    "separate_credential_boundary",
    "real_cep_fcc",
    "real_cep",
    "synthetic_ppc_wm2",
    "synthetic_wm3",
    "realism_prior",
    "refinery_a_realism_priors_v2",
    "white_noise_pct_span",
    "static_bias_pct_span",
    "stiction_s_pct",
    "stiction_j_pct",
    "feature_",
)

_FORBIDDEN_KEY_SUBSTRINGS: tuple[str, ...] = (
    "answer_key",
    "evaluation/hidden",
    "pearland-petroleum-hidden",
    *_COMMON_FORBIDDEN_SUBSTRINGS,
)

_FORBIDDEN_VALUE_SUBSTRINGS: tuple[str, ...] = _COMMON_FORBIDDEN_SUBSTRINGS

_UNSCANNED_SENTINELS: frozenset[str] = frozenset(
    {
        "DECODE_DEPTH_EXCEEDED_UNSCANNED",
        "DECOMPRESSION_BUDGET_EXCEEDED_UNSCANNED",
        "DECOMPRESSION_ERROR_UNSCANNED",
    }
)

_B64_TOKEN_RE = re.compile(rb"[A-Za-z0-9+/_-]{11,}(?:={0,2})")
_HEX_TOKEN_RE = re.compile(rb"[0-9a-fA-F]{16,}")
_HEX64_RE = re.compile(r"[0-9a-f]{64}")
_MIN_ENCODED_SCAN_LEN = 11
_MIN_HEX_SCAN_LEN = 16
_COMPRESSED_MAGIC_PREFIXES: tuple[bytes, ...] = (
    b"\x1f\x8b",
    b"\x78\x01",
    b"\x78\x5e",
    b"\x78\x9c",
    b"\x78\xda",
)
_GZIP_MAGIC_PREFIXES: tuple[bytes, ...] = (b"\x1f\x8b",)
_ZLIB_MAGIC_PREFIXES: tuple[bytes, ...] = (
    b"\x1f\x8b",
    b"\x78\x01",
    b"\x78\x5e",
    b"\x78\x9c",
    b"\x78\xda",
)
# Exclude b"\x78\x5e" ("x^") from bypassing clean-text checks so ASCII math like "x^2" passes.
_NON_TEXT_MAGIC_PREFIXES: tuple[bytes, ...] = (
    b"\x1f\x8b",
    b"\x78\x01",
    b"\x78\x9c",
    b"\x78\xda",
)
_MAX_FALLBACK_DEPTH = 8
_MAX_FALLBACK_BUFFERS = 8192
_MAX_FALLBACK_BYTES = 1_048_576
_MAX_GZIP_MEMBER_STEPS = 256
_MAX_ZLIB_TEXT_SKIPS = 10_000


class _DecodedChild(NamedTuple):
    data: bytes
    is_speculative: bool
    is_partial_fragment: bool
    validated_member: bool
_D03_AUDIT_SNH_BOUNDS: dict[str, tuple[float, float]] = {
    "sulphur_wt_pct": (0.0, 100.0),
    "nitrogen_ppm": (0.0, 1_000_000.0),
    "hydrogen_wt_pct": (0.0, 100.0),
}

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


def _is_informative_metadata_value(value: Any, *, field_name: str) -> bool:
    """Validate non-null D03 metadata values, rejecting bool, blank, and None-only containers."""
    if isinstance(value, bool) or value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, int):
        return abs(value) <= _MAX_EXACT_IEEE754_INT
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, Mapping):
        if len(value) == 0:
            return False
        if field_name == "explicit_missingness" and "null_codes" in value and len(value) == 1:
            null_codes = value["null_codes"]
            if not isinstance(null_codes, Mapping):
                return False
            return all(
                isinstance(k, str)
                and bool(k.strip())
                and isinstance(v, str)
                and bool(v.strip())
                for k, v in null_codes.items()
            )
        return all(
            isinstance(k, str)
            and bool(k.strip())
            and _is_informative_metadata_value(v, field_name=field_name)
            for k, v in value.items()
        )
    if isinstance(value, (list, tuple)):
        return len(value) > 0 and all(
            _is_informative_metadata_value(item, field_name=field_name) for item in value
        )
    return False


def _validate_boiling_endpoint(raw: Any) -> tuple[int, float]:
    """Validate a real Equinor symbolic or numeric boiling endpoint using the shared helper."""
    if isinstance(raw, bool):
        raise ValueError("cut endpoint must not be bool")
    if isinstance(raw, int) and abs(raw) > _MAX_EXACT_IEEE754_INT:
        raise ValueError("cut endpoint integer exceeds exact IEEE-754 float64 range")
    return _parse_cut_endpoint(raw)


def _is_human_reviewer_kind(reviewer_kind: Any) -> bool:
    """Return True iff reviewer_kind matches an approved human E7 reviewer role."""
    return (
        reviewer_kind == "human_process_engineer"
        or reviewer_kind == "independent_human_process_engineer"
        or reviewer_kind == "independent_process_engineer"
        or reviewer_kind == "human_panel_reviewer"
    )


def validate_d03_cut_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one D03 cut record without backfilling or fabricating missing fields."""
    if not isinstance(record, Mapping):
        raise ValueError("D03 cut record must be a mapping")

    field_status: dict[str, str] = {}
    missing_fields: list[str] = []
    violations: list[str] = []

    raw_cut_label = record.get("cut_label")
    normalized_cut_label: str | None = None
    if raw_cut_label is None:
        field_status["cut_label"] = "MISSING"
        missing_fields.append("cut_label")
    elif not isinstance(raw_cut_label, str) or not raw_cut_label.strip():
        field_status["cut_label"] = "INVALID"
        violations.append("INVALID_CUT_LABEL")
    else:
        normalized_cut_label = raw_cut_label.strip()
        field_status["cut_label"] = "PRESENT"

    is_vr_550_fbp = (
        (normalized_cut_label is not None and normalized_cut_label.upper() == "550-FBP")
        or (record.get("is_vr_550_fbp") is True)
    )

    for field in D03_REQUIRED_FIELDS:
        raw = record.get(field)

        if raw is None:
            field_status[field] = "MISSING"
            missing_fields.append(field)
            continue

        if field == "mass_yield":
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

        if field == "native_boiling_interval":
            if (
                not isinstance(raw, Mapping)
                or "start_c" not in raw
                or "end_c" not in raw
            ):
                field_status[field] = "INVALID"
                violations.append("INVALID_NATIVE_BOILING_INTERVAL")
                continue
            start_raw = raw["start_c"]
            end_raw = raw["end_c"]
            start_rank: tuple[int, float] | None = None
            end_rank: tuple[int, float] | None = None
            interval_invalid = False
            if start_raw is not None:
                try:
                    start_rank = _validate_boiling_endpoint(start_raw)
                except ValueError:
                    interval_invalid = True
            if end_raw is not None:
                try:
                    end_rank = _validate_boiling_endpoint(end_raw)
                except ValueError:
                    interval_invalid = True
            if interval_invalid:
                field_status[field] = "INVALID"
                violations.append("INVALID_NATIVE_BOILING_INTERVAL")
                continue
            if start_rank is None or end_rank is None:
                field_status[field] = "MISSING"
                missing_fields.append(field)
                continue
            if start_rank >= end_rank:
                field_status[field] = "INVALID"
                violations.append("INVALID_NATIVE_BOILING_INTERVAL")
                continue
            field_status[field] = "PRESENT"
            continue

        if field == "s_n_h_coverage":
            if not isinstance(raw, Mapping) or len(raw) == 0:
                field_status[field] = "INVALID"
                violations.append("INVALID_S_N_H_COVERAGE")
                continue
            nested_missing = False
            nested_invalid = False
            for elem in ("S", "N", "H"):
                if elem not in raw or raw[elem] is None:
                    nested_missing = True
                    continue
                elem_val = raw[elem]
                if (
                    not isinstance(elem_val, str)
                    or elem_val not in VALID_PROVENANCE_CLASSES
                ):
                    nested_invalid = True
            if nested_invalid:
                field_status[field] = "INVALID"
                violations.append("INVALID_S_N_H_COVERAGE")
                continue
            if (
                is_vr_550_fbp
                and "H" in raw
                and raw["H"] is not None
                and raw["H"] != "ESTIMATED"
            ):
                field_status[field] = "INVALID"
                violations.append("VR_550_FBP_COVERAGE_H_MUST_BE_ESTIMATED")
                continue
            if nested_missing:
                field_status[field] = "MISSING"
                missing_fields.append(field)
                continue
            field_status[field] = "PRESENT"
            continue

        if field == "receipt_times":
            if not isinstance(raw, Mapping) or len(raw) == 0:
                field_status[field] = "INVALID"
                violations.append("INVALID_RECEIPT_TIMES")
                continue
            bad_ts = False
            missing_ts = False
            for ts_key, ts_val in raw.items():
                if not isinstance(ts_key, str) or not ts_key.strip():
                    bad_ts = True
                    continue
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
            continue

        if not _is_informative_metadata_value(raw, field_name=field):
            field_status[field] = "INVALID"
            violations.append(f"INVALID_{field.upper()}")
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

    # Residual 550-FBP VR hydrogen provenance MUST be ESTIMATED without conflicting keys.
    if is_vr_550_fbp:
        has_vr_key = "vr_hydrogen_provenance" in record
        has_h_key = "hydrogen_provenance" in record
        vr_val = record.get("vr_hydrogen_provenance")
        h_val = record.get("hydrogen_provenance")
        if (not has_vr_key or vr_val is None) and (not has_h_key or h_val is None):
            vr_h_status = "MISSING"
            missing_fields.append("vr_hydrogen_provenance")
        elif has_vr_key and has_h_key and vr_val != h_val:
            vr_h_status = "INVALID"
            violations.append("CONFLICTING_VR_HYDROGEN_PROVENANCE")
        else:
            chosen_prov = vr_val if has_vr_key else h_val
            if chosen_prov == "ESTIMATED":
                vr_h_status = "ESTIMATED"
            else:
                vr_h_status = "INVALID"
                violations.append("VR_550_FBP_HYDROGEN_MUST_BE_ESTIMATED")
    else:
        vr_h_status = "NOT_APPLICABLE"

    return {
        "cut_label": normalized_cut_label,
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

    if claim.get("grants_formal_e7", False) is True:
        if label != "supported":
            return False
        if not _is_human_reviewer_kind(claim.get("reviewer_kind")):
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


def _is_allowed_legacy_flagged_path(
    struct_path: tuple[tuple[str, Any], ...],
    value: str,
) -> bool:
    return (
        len(struct_path) == 3
        and struct_path[0] == ("key", "legacy_flagged_tracked_files")
        and struct_path[1][0] == "idx"
        and struct_path[2] == ("key", "flagged_path")
        and value in _LEGACY_FLAGGED_PATHS
    )


def _is_allowed_required_hidden_prefix(
    struct_path: tuple[tuple[str, Any], ...],
    value: str,
) -> bool:
    return (
        struct_path
        == (
            ("key", "e7_and_turing_separation"),
            ("key", "formal_e7_eligibility_check"),
            ("key", "required_key_prefix"),
        )
        and value == FORMAL_E7_HIDDEN_PREFIX
    )


def _is_allowed_required_hidden_bucket(
    struct_path: tuple[tuple[str, Any], ...],
    value: str,
) -> bool:
    return (
        struct_path
        == (
            ("key", "e7_and_turing_separation"),
            ("key", "formal_e7_eligibility_check"),
            ("key", "required_bucket"),
        )
        and value == FORMAL_E7_HIDDEN_BUCKET
    )


def _format_struct_path(struct_path: tuple[tuple[str, Any], ...]) -> str:
    parts: list[str] = []
    for kind, token in struct_path:
        if kind == "idx":
            if parts:
                parts[-1] = f"{parts[-1]}[{token}]"
            else:
                parts.append(f"[{token}]")
        else:
            parts.append(str(token))
    return ".".join(parts)


def _is_printable_text(text: str) -> bool:
    for idx, ch in enumerate(text):
        if ch in ("\t", "\n", "\r"):
            continue
        if idx == 0 and ch == "\ufeff":
            continue
        if unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Co", "Cn"):
            return False
    return True


def _is_clean_text_bytes(buf: bytes) -> bool:
    """Match world_export_bundle_v1._is_clean_text: strict UTF-8, BOM UTF-16/32, or Latin-1 BOM-less."""
    if len(buf) >= 4 and len(buf) % 4 == 0:
        if buf.startswith(b"\xff\xfe\x00\x00"):
            try:
                text = buf.decode("utf-32-le", errors="strict")
                if len(text) > 1 and _is_printable_text(text):
                    return True
            except UnicodeDecodeError:
                pass
        elif buf.startswith(b"\x00\x00\xfe\xff"):
            try:
                text = buf.decode("utf-32-be", errors="strict")
                if len(text) > 1 and _is_printable_text(text):
                    return True
            except UnicodeDecodeError:
                pass
        elif not buf.startswith(_COMPRESSED_MAGIC_PREFIXES):
            for enc in ("utf-32-le", "utf-32-be"):
                try:
                    text = buf.decode(enc, errors="strict")
                    if text and _is_printable_text(text) and all(ord(c) < 0x0100 for c in text):
                        return True
                except UnicodeDecodeError:
                    pass
    if len(buf) >= 2 and len(buf) % 2 == 0 and not buf.startswith(_COMPRESSED_MAGIC_PREFIXES):
        if buf.startswith(b"\xff\xfe"):
            try:
                text = buf.decode("utf-16-le", errors="strict")
                if len(text) > 1 and _is_printable_text(text):
                    return True
            except UnicodeDecodeError:
                pass
        elif buf.startswith(b"\xfe\xff"):
            try:
                text = buf.decode("utf-16-be", errors="strict")
                if len(text) > 1 and _is_printable_text(text):
                    return True
            except UnicodeDecodeError:
                pass
        else:
            for enc in ("utf-16-le", "utf-16-be"):
                try:
                    text = buf.decode(enc, errors="strict")
                    if text and _is_printable_text(text) and all(ord(c) < 0x0100 for c in text):
                        return True
                except UnicodeDecodeError:
                    pass
    try:
        if _is_printable_text(buf.decode("utf-8", errors="strict")):
            return True
    except UnicodeDecodeError:
        pass
    return False


def _recover_partial_zlib_stream(
    wbits: int,
    data: bytes | memoryview,
    remaining_budget: int,
) -> tuple[bytes, bool]:
    """Recover bytes decompressed before a corrupt CRC trailer or mid-stream zlib error."""
    if remaining_budget <= 0 or not data:
        return b"", False
    dobj = zlib.decompressobj(wbits)
    out = bytearray()
    budget_hit = False
    chunk_size = 1024
    pos = 0
    n = len(data)
    while pos < n:
        rem_cap = remaining_budget - len(out)
        if rem_cap <= 0:
            budget_hit = True
            break
        end = min(pos + chunk_size, n)
        try:
            piece = dobj.decompress(data[pos:end], rem_cap)
            if piece:
                out.extend(piece)
            if dobj.unconsumed_tail:
                budget_hit = True
                break
            if dobj.eof:
                break
            pos = end
        except zlib.error:
            dobj = zlib.decompressobj(wbits)
            out = bytearray()
            try:
                if pos > 0:
                    prefix_piece = dobj.decompress(data[:pos], remaining_budget)
                    out.extend(prefix_piece)
            except zlib.error:
                break
            for b_idx in range(pos, end):
                rem_cap = remaining_budget - len(out)
                if rem_cap <= 0:
                    budget_hit = True
                    break
                try:
                    piece = dobj.decompress(data[b_idx : b_idx + 1], rem_cap)
                    if piece:
                        out.extend(piece)
                    if dobj.unconsumed_tail:
                        budget_hit = True
                        break
                    if dobj.eof:
                        break
                except zlib.error:
                    break
            break
    try:
        rem_cap = remaining_budget - len(out)
        if rem_cap > 0 and not budget_hit:
            flushed = dobj.flush()
            if len(flushed) > rem_cap:
                budget_hit = True
                out.extend(flushed[:rem_cap])
            elif flushed:
                out.extend(flushed)
    except zlib.error:
        pass
    return bytes(out), budget_hit


def _extract_gzip_header_fields(
    buf: bytes,
    *,
    start: int = 0,
    remaining: int = _MAX_FALLBACK_BYTES,
    max_buffers: int = _MAX_FALLBACK_BUFFERS,
) -> tuple[list[tuple[bytes, bool]], bool]:
    """Extract RFC 1952 optional header fields as (field_bytes, force_speculative) pairs.

    Enforces `remaining` bytes and `max_buffers` inline to prevent quadratic allocations on
    repeated unclosed headers. For cleanly framed FEXTRA, emits each non-empty subfield payload,
    joined subfield payloads (when >1 subfield), joined SI1+SI2 IDs (non-speculative when the
    outer gzip member reaches EOF), AND the raw FEXTRA slice as speculative so nested
    headers/streams inside framing (including zero-length subfields like b"PP\\x00\\x00") are
    still scanned without false-positiving benign framing.
    """
    fields: list[tuple[bytes, bool]] = []
    budget_hit = False
    n = len(buf)
    if n - start < 10 or buf[start : start + 3] != b"\x1f\x8b\x08":
        return fields, budget_hit
    if remaining <= 0 or max_buffers <= 0:
        return fields, True

    def _emit(item: bytes, force_speculative: bool = False) -> bool:
        nonlocal remaining, budget_hit
        if not item:
            return True
        if len(fields) >= max_buffers or len(item) > remaining:
            budget_hit = True
            return False
        remaining -= len(item)
        fields.append((item, force_speculative))
        return True

    flg = buf[start + 3]
    pos = start + 10
    if flg & 0x04:  # FEXTRA
        if pos + 2 > n:
            return fields, budget_hit
        xlen = int.from_bytes(buf[pos : pos + 2], "little")
        pos += 2
        end = min(pos + xlen, n)
        if end > pos:
            fextra = buf[pos:end]
            # Unpack RFC 1952 §2.3.1.1 subfields: [SI1][SI2][LEN (LE uint16)][data].
            sf_pos = 0
            sf_len = len(fextra)
            subfields: list[bytes] = []
            si_ids: list[bytes] = []
            clean_subfields = True
            while sf_pos < sf_len:
                if sf_pos + 4 > sf_len:
                    clean_subfields = False
                    break
                si_ids.append(fextra[sf_pos : sf_pos + 2])
                sub_len = int.from_bytes(fextra[sf_pos + 2 : sf_pos + 4], "little")
                sf_data_start = sf_pos + 4
                sf_data_end = sf_data_start + sub_len
                if sf_data_end > sf_len:
                    clean_subfields = False
                    break
                if sub_len > 0:
                    subfields.append(fextra[sf_data_start:sf_data_end])
                sf_pos = sf_data_end
            if clean_subfields:
                for sf_data in subfields:
                    if not _emit(sf_data, False):
                        return fields, budget_hit
                if len(subfields) > 1 and not _emit(b"".join(subfields), False):
                    return fields, budget_hit
                if si_ids and not _emit(b"".join(si_ids), False):
                    return fields, budget_hit
                if not _emit(fextra, True):
                    return fields, budget_hit
            elif not _emit(fextra, False):
                return fields, budget_hit
        pos = end
        if pos >= n:
            return fields, budget_hit
    if flg & 0x08:  # FNAME
        nul = buf.find(b"\x00", pos)
        if nul == -1:
            if pos < n:
                if n - pos > remaining:
                    return fields, True
                if not _emit(buf[pos:], False):
                    return fields, budget_hit
            return fields, budget_hit
        if nul > pos and not _emit(buf[pos:nul], False):
            return fields, budget_hit
        pos = nul + 1
    if flg & 0x10:  # FCOMMENT
        nul = buf.find(b"\x00", pos)
        if nul == -1:
            if pos < n:
                if n - pos > remaining:
                    return fields, True
                if not _emit(buf[pos:], False):
                    return fields, budget_hit
            return fields, budget_hit
        if nul > pos and not _emit(buf[pos:nul], False):
            return fields, budget_hit
    return fields, budget_hit


def _decompress_members_fail_closed(
    buf: bytes,
    *,
    speculative: bool = False,
    remaining_bytes: int = _MAX_FALLBACK_BYTES,
    max_buffers: int = _MAX_FALLBACK_BUFFERS,
) -> tuple[list[_DecodedChild], bool, bool]:
    """Decompress concatenated gzip/zlib/raw-deflate members, skip garbage gaps, and recover partials.

    Returns (list[_DecodedChild], budget_exceeded, clean_eof).
    - Fails closed immediately (budget_exceeded=True) when remaining_bytes <= 0.
    - Uses integer offset + memoryview slicing to stay O(N) across garbage-skip loops.
    - `is_partial_fragment=True` is set only for truncated or error-recovered fragments (eof == False).
    - `validated_member=True` marks headers and decompressed bodies from a clean-EOF RFC 1952 gzip
      or RFC 1950 zlib member so they remain non-speculative even inside a speculative outer wrapper.
    """
    if remaining_bytes <= 0:
        return [], True, False
    out: list[_DecodedChild] = []
    seen_out: set[_DecodedChild] = set()
    seen_hdr_fields: set[tuple[bytes, bool, bool]] = set()
    budget_exceeded = False
    clean_eof = False
    n = len(buf)
    mv = memoryview(buf)

    def _emit_child(child: _DecodedChild) -> None:
        if child not in seen_out:
            seen_out.add(child)
            out.append(child)

    for mode, is_gzip_mode, is_zlib_mode, mode_prefixes in (
        (16 + zlib.MAX_WBITS, True, False, _GZIP_MAGIC_PREFIXES),
        (zlib.MAX_WBITS, False, True, _ZLIB_MAGIC_PREFIXES),
        (-zlib.MAX_WBITS, False, False, ()),
    ):
        is_validated_mode = is_gzip_mode or is_zlib_mode
        is_raw_probe = mode == -zlib.MAX_WBITS
        pos = 0
        members: list[tuple[bytes, bool]] = []
        had_clean_member = False
        remaining = remaining_bytes
        mode_clean = True
        steps = 0
        zlib_text_skips = 0
        next_magic_cache: dict[bytes, int] = {}

        def _next_magic(start: int, _prefixes: tuple[bytes, ...] = mode_prefixes, _cache: dict[bytes, int] = next_magic_cache) -> int | None:
            best: int | None = None
            for magic in _prefixes:
                idx = _cache.get(magic, -2)
                if idx != -1 and idx < start:
                    idx = buf.find(magic, start)
                    _cache[magic] = idx
                if idx != -1 and (best is None or idx < best):
                    best = idx
            return best
        while pos < n:
            if len(out) >= max_buffers:
                budget_exceeded = True
                mode_clean = False
                break
            is_gz_magic = is_gzip_mode and buf.startswith(b"\x1f\x8b", pos)
            is_gz_header = is_gzip_mode and buf.startswith(b"\x1f\x8b\x08", pos)
            if is_gz_magic:
                steps += 1
                if steps > _MAX_GZIP_MEMBER_STEPS:
                    budget_exceeded = True
                    mode_clean = False
                    break
            pending_hdr_fields: list[tuple[bytes, bool]] = []
            if is_gz_header:
                hdr_fields, hdr_budget = _extract_gzip_header_fields(
                    buf,
                    start=pos,
                    remaining=remaining,
                    max_buffers=max(0, max_buffers - len(out)),
                )
                for hdr_field, force_spec in hdr_fields:
                    if len(out) + len(pending_hdr_fields) >= max_buffers or len(hdr_field) > remaining:
                        budget_exceeded = True
                        mode_clean = False
                        break
                    remaining -= len(hdr_field)
                    pending_hdr_fields.append((hdr_field, force_spec))
                if hdr_budget or budget_exceeded:
                    for hdr_field, force_spec in pending_hdr_fields:
                        key = (hdr_field, speculative or force_spec, False)
                        if key not in seen_hdr_fields:
                            seen_hdr_fields.add(key)
                            out.append(_DecodedChild(hdr_field, speculative or force_spec, False, False))
                    budget_exceeded = True
                    mode_clean = False
                    break

            if remaining <= 0:
                # Never pass max_length=0 (unlimited) to zlib.decompress.
                for hdr_field, force_spec in pending_hdr_fields:
                    key = (hdr_field, speculative or force_spec, False)
                    if key not in seen_hdr_fields:
                        seen_hdr_fields.add(key)
                        out.append(_DecodedChild(hdr_field, speculative or force_spec, False, False))
                budget_exceeded = True
                mode_clean = False
                break

            decoder = zlib.decompressobj(mode)
            member_eof = False
            try:
                chunk = decoder.decompress(mv[pos:], remaining)
                if decoder.unconsumed_tail:
                    budget_exceeded = True
                    mode_clean = False
                    if chunk:
                        members.append((chunk, False))
                    for hdr_field, force_spec in pending_hdr_fields:
                        key = (hdr_field, speculative or force_spec, False)
                        if key not in seen_hdr_fields:
                            seen_hdr_fields.add(key)
                            out.append(_DecodedChild(hdr_field, speculative or force_spec, False, False))
                    break
                rem_after = remaining - len(chunk)
                if rem_after > 0:
                    flushed = decoder.flush()
                    if len(flushed) > rem_after:
                        budget_exceeded = True
                        mode_clean = False
                        chunk += flushed[:rem_after]
                    elif flushed:
                        chunk += flushed
                elif decoder.flush():
                    budget_exceeded = True
                    mode_clean = False
                member_eof = bool(decoder.eof)
            except zlib.error:
                mode_clean = False
                for hdr_field, force_spec in pending_hdr_fields:
                    key = (hdr_field, speculative or force_spec, False)
                    if key not in seen_hdr_fields:
                        seen_hdr_fields.add(key)
                        out.append(_DecodedChild(hdr_field, speculative or force_spec, False, False))
                partial, p_budget = _recover_partial_zlib_stream(mode, mv[pos:], remaining)
                if not partial and is_zlib_mode and n - pos > 2:
                    partial, skip_budget = _recover_partial_zlib_stream(
                        -zlib.MAX_WBITS,
                        mv[pos + 2 :],
                        remaining,
                    )
                    p_budget = p_budget or skip_budget
                elif not partial and is_gzip_mode and n - pos > 10:
                    partial, skip_budget = _recover_partial_zlib_stream(
                        -zlib.MAX_WBITS,
                        mv[pos + 10 :],
                        remaining,
                    )
                    p_budget = p_budget or skip_budget
                if p_budget:
                    budget_exceeded = True
                if partial:
                    members.append((partial, False))
                    remaining -= len(partial)
                next_off = _next_magic(pos + 1) if mode_prefixes else None
                if next_off is not None:
                    if remaining <= 0:
                        budget_exceeded = True
                        break
                    if not is_gzip_mode:
                        if buf[next_off : next_off + 2] == b"x^":
                            zlib_text_skips += 1
                            if zlib_text_skips > _MAX_ZLIB_TEXT_SKIPS:
                                budget_exceeded = True
                                break
                        else:
                            steps += 1
                            if steps > _MAX_GZIP_MEMBER_STEPS:
                                budget_exceeded = True
                                break
                    pos = next_off
                    continue
                break
            for hdr_field, force_spec in pending_hdr_fields:
                is_validated = member_eof and not force_spec
                hdr_spec = False if is_validated else (speculative or force_spec)
                key = (hdr_field, hdr_spec, is_validated)
                if key not in seen_hdr_fields:
                    seen_hdr_fields.add(key)
                    out.append(_DecodedChild(hdr_field, hdr_spec, False, is_validated))
            if not member_eof:
                mode_clean = False
                if chunk:
                    members.append((chunk, False))
                    remaining -= len(chunk)
                next_off = _next_magic(pos + 1) if mode_prefixes else None
                if next_off is not None:
                    if remaining <= 0:
                        budget_exceeded = True
                        break
                    if not is_gzip_mode:
                        steps += 1
                        if steps > _MAX_GZIP_MEMBER_STEPS:
                            budget_exceeded = True
                            break
                    pos = next_off
                    continue
                break
            had_clean_member = True
            if not is_gzip_mode:
                steps += 1
                if steps > _MAX_GZIP_MEMBER_STEPS:
                    budget_exceeded = True
                    mode_clean = False
                    if chunk:
                        members.append((chunk, True))
                    break
            if chunk:
                remaining -= len(chunk)
                members.append((chunk, True))
            unused_len = len(decoder.unused_data)
            if unused_len == 0:
                pos = n
                break
            consumed = (n - pos) - unused_len
            if consumed <= 0:
                mode_clean = False
                break
            pos += consumed
        if mode_clean and (
            (is_raw_probe and members)
            or (not is_raw_probe and had_clean_member)
        ):
            joined = b"".join(m for m, _ in members)
            if is_raw_probe and (len(joined) < 8 or not _is_clean_text_bytes(joined)):
                # Complete raw-deflate layer: speculative, NOT partial (must charge depth + 1).
                for mem, _ in members:
                    _emit_child(_DecodedChild(mem, True, False, False))
                if len(members) > 1:
                    _emit_child(_DecodedChild(joined, True, False, False))
                continue
            clean_eof = True
            for mem, _ in members:
                _emit_child(_DecodedChild(mem, False, False, is_validated_mode))
            if len(members) > 1:
                _emit_child(_DecodedChild(joined, False, False, is_validated_mode))
            break
        if members:
            for mem, mem_eof in members:
                mem_spec = (not is_validated_mode) or (not mem_eof)
                mem_validated = is_validated_mode and mem_eof
                _emit_child(_DecodedChild(mem, mem_spec, not mem_eof, mem_validated))
            if len(members) > 1:
                joined = b"".join(m for m, _ in members)
                all_eof = all(e for _, e in members)
                _emit_child(
                    _DecodedChild(
                        joined,
                        (not is_validated_mode) or (not all_eof),
                        not all_eof,
                        is_validated_mode and all_eof,
                    )
                )
    return out, budget_exceeded, clean_eof


def _scan_bytes_for_markers_fallback_ex(raw: bytes, markers: tuple[str, ...]) -> tuple[list[str], bool, bool]:
    """Fail-closed pure-stdlib scan returning (hits, saw_heavy_xcaret, saw_par1)."""
    queue: deque[tuple[bytes, bool, int]] = deque([(raw, False, 0)])
    seen: dict[tuple[bytes, bool], int] = {(raw, False): 0}
    # Track decoded/emitted child output bytes so a <=1 MiB root buffer gets full output budget.
    total_bytes = 0
    hits: dict[str, None] = {}
    saw_heavy_xcaret = False
    saw_par1 = False
    needles = [(m, m.lower()) for m in markers]
    if len(raw) > _MAX_FALLBACK_BYTES:
        return ["DECOMPRESSION_BUDGET_EXCEEDED_UNSCANNED"], False, False
    while queue:
        buf, speculative, depth = queue.popleft()
        if seen.get((buf, speculative), depth + 1) < depth:
            continue
        if speculative and seen.get((buf, False), depth + 1) <= depth:
            continue
        if depth > _MAX_FALLBACK_DEPTH:
            hits["DECODE_DEPTH_EXCEEDED_UNSCANNED"] = None
            continue
        if buf.count(b"\x1f\x8b") > _MAX_GZIP_MEMBER_STEPS:
            hits["DECOMPRESSION_BUDGET_EXCEEDED_UNSCANNED"] = None
            return list(hits), saw_heavy_xcaret, saw_par1
        if buf.count(b"\x78\x5e") > _MAX_GZIP_MEMBER_STEPS:
            saw_heavy_xcaret = True
        if (
            (len(buf) >= 8 and buf.startswith(b"PAR1") and buf.endswith(b"PAR1"))
            or (buf.count(b"PAR1") >= 2 and not _is_clean_text_bytes(buf))
        ):
            saw_par1 = True
        views = [
            buf.decode("utf-8", errors="replace").lower(),
            buf.decode("utf-8", errors="ignore").lower(),
        ]
        for offset in (0, 1):
            sliced = buf[offset:]
            for enc in ("utf-16-le", "utf-16-be"):
                try:
                    views.append(sliced.decode(enc, errors="ignore").lower())
                except UnicodeError:
                    pass
        for offset in range(4):
            sliced = buf[offset:]
            for enc in ("utf-32-le", "utf-32-be"):
                try:
                    views.append(sliced.decode(enc, errors="ignore").lower())
                except UnicodeError:
                    pass
        for marker, needle in needles:
            if any(needle in view for view in views):
                hits[marker] = None

        decompressed, budget_exceeded, clean_eof = _decompress_members_fail_closed(
            buf,
            speculative=speculative,
            remaining_bytes=max(0, _MAX_FALLBACK_BYTES - total_bytes),
            max_buffers=max(0, _MAX_FALLBACK_BUFFERS - len(seen)),
        )
        if budget_exceeded:
            hits["DECOMPRESSION_BUDGET_EXCEEDED_UNSCANNED"] = None
            continue
        if (not speculative) and buf and (not clean_eof) and (not _is_clean_text_bytes(buf)):
            hits["DECOMPRESSION_ERROR_UNSCANNED"] = None
        if (not speculative) and buf.startswith(_NON_TEXT_MAGIC_PREFIXES) and not clean_eof:
            hits["DECOMPRESSION_ERROR_UNSCANNED"] = None

        candidates: list[tuple[bytes, bool, bool]] = [
            (
                child.data,
                False if child.validated_member else (speculative or child.is_speculative),
                child.is_speculative and child.is_partial_fragment,
            )
            for child in decompressed
        ]

        stripped = re.sub(rb"\s+", b"", buf)
        stripped_b64_parts = [p for p in stripped.split(b"=") if len(p) >= _MIN_ENCODED_SCAN_LEN]
        b64_tokens = (
            stripped,
            *stripped_b64_parts,
            *_B64_TOKEN_RE.findall(stripped),
            *_B64_TOKEN_RE.findall(buf),
        )
        for tok in b64_tokens:
            for offset in (0, 1, 2, 3):
                sub = tok[offset:]
                if len(sub) < _MIN_ENCODED_SCAN_LEN:
                    continue
                norm = sub.replace(b"-", b"+").replace(b"_", b"/").rstrip(b"=")
                if len(norm) % 4 == 1:
                    continue
                padded = norm + b"=" * ((-len(norm)) % 4)
                try:
                    decoded = base64.b64decode(padded, validate=True)
                except (binascii.Error, ValueError):
                    continue
                if decoded and len(decoded) >= 8:
                    candidates.append((decoded, True, False))

        hex_tokens = (
            stripped,
            *_HEX_TOKEN_RE.findall(stripped),
            *_HEX_TOKEN_RE.findall(buf),
        )
        for tok in hex_tokens:
            for offset in (0, 1):
                sub = tok[offset:]
                even_len = len(sub) - (len(sub) % 2)
                if even_len < _MIN_HEX_SCAN_LEN:
                    continue
                try:
                    dec_hex = bytes.fromhex(sub[:even_len].decode("ascii"))
                except ValueError:
                    continue
                if dec_hex and len(dec_hex) >= 8:
                    candidates.append((dec_hex, True, False))

        for cand, cand_spec, zero_cost in candidates:
            next_depth = depth if zero_cost else depth + 1
            if seen.get((cand, False), next_depth + 1) <= next_depth:
                continue
            if cand_spec and seen.get((cand, True), next_depth + 1) <= next_depth:
                continue
            total_bytes += len(cand)
            if len(seen) >= _MAX_FALLBACK_BUFFERS or total_bytes > _MAX_FALLBACK_BYTES:
                hits["DECOMPRESSION_BUDGET_EXCEEDED_UNSCANNED"] = None
                return list(hits), saw_heavy_xcaret, saw_par1
            seen[(cand, cand_spec)] = next_depth
            if next_depth == depth:
                queue.appendleft((cand, cand_spec, next_depth))
            else:
                queue.append((cand, cand_spec, next_depth))
    return list(hits), saw_heavy_xcaret, saw_par1


def _scan_bytes_for_markers_fallback(raw: bytes, markers: tuple[str, ...]) -> list[str]:
    """Fail-closed pure-stdlib multi-encoding, base64 (len>=11, offsets 0..3), hex (len>=16, offsets 0..1), and archive scan."""
    hits, _, saw_par1 = _scan_bytes_for_markers_fallback_ex(raw, markers)
    if saw_par1 and "DECOMPRESSION_ERROR_UNSCANNED" not in hits:
        hits.append("DECOMPRESSION_ERROR_UNSCANNED")
    return hits


def _scan_bytes_canonical(raw: bytes, markers: tuple[str, ...]) -> list[str]:
    """Run the bounded fail-closed scanner first, then v2_boundary_audit when available."""
    hits: dict[str, None] = {}
    # Abort before frozen v1/v2 quadratic loops on budget/depth bombs or >256 x^ runs in
    # root or decoded children (fallback handles corrupt-header recovery and fails closed on PAR1).
    fb_hits, saw_heavy_xcaret, saw_par1 = _scan_bytes_for_markers_fallback_ex(raw, markers)
    for hit in fb_hits:
        hits[hit] = None
    if (
        "DECOMPRESSION_BUDGET_EXCEEDED_UNSCANNED" in hits
        or "DECODE_DEPTH_EXCEEDED_UNSCANNED" in hits
        or saw_heavy_xcaret
    ):
        if saw_par1:
            hits["DECOMPRESSION_ERROR_UNSCANNED"] = None
        return list(hits)
    try:
        from evaluations.v2_boundary_audit import scan_observable_bytes_v2
    except ImportError:
        if saw_par1:
            hits["DECOMPRESSION_ERROR_UNSCANNED"] = None
    else:
        if saw_par1 and importlib.util.find_spec("pyarrow") is None:
            hits["DECOMPRESSION_ERROR_UNSCANNED"] = None
        # Pass explicit markers so load_hidden_realism_priors_v2() is never invoked.
        for hit in scan_observable_bytes_v2(raw, markers=markers):
            hits[hit] = None
    return list(hits)


def scan_j36_readiness_payload(payload: Any) -> list[str]:
    """Scan an emitted readiness payload for holdout, answer-key, seed, offset, or encoded leaks."""
    findings: list[str] = []
    markers_with_hidden_paths = tuple(
        dict.fromkeys(
            (
                "answer_key",
                "evaluation/hidden",
                "pearland-petroleum-hidden",
                *_FORBIDDEN_VALUE_SUBSTRINGS,
            )
        )
    )

    def _record_encoded_hits(raw_bytes: bytes, formatted: str, val_lower: str | None) -> None:
        for hit in _scan_bytes_canonical(raw_bytes, markers_with_hidden_paths):
            # Never suppress fail-closed *_UNSCANNED sentinels.
            if hit in _UNSCANNED_SENTINELS:
                msg = f"forbidden unscanned sentinel {hit!r} at {formatted}"
                if msg not in findings:
                    findings.append(msg)
                continue
            if val_lower is not None and hit.lower() in val_lower:
                continue
            msg = f"forbidden encoded marker {hit!r} at {formatted}"
            if msg not in findings:
                findings.append(msg)

    def _walk(node: Any, struct_path: tuple[tuple[str, Any], ...]) -> None:
        if isinstance(node, Mapping):
            for k, v in node.items():
                if isinstance(k, (bytes, bytearray)):
                    key_raw = bytes(k)
                    key_str = key_raw.decode("utf-8", errors="replace")
                    child_path = (*struct_path, ("key", key_str))
                    formatted = _format_struct_path(child_path)
                    _record_encoded_hits(key_raw, f"key:{formatted}", None)
                else:
                    key_str = str(k)
                    key_lower = key_str.lower()
                    child_path = (*struct_path, ("key", key_str))
                    formatted = _format_struct_path(child_path)
                    for marker in _FORBIDDEN_KEY_SUBSTRINGS:
                        if marker in key_lower:
                            findings.append(f"forbidden key marker {marker!r} at {formatted}")
                    if len(key_str) >= _MIN_ENCODED_SCAN_LEN:
                        _record_encoded_hits(
                            key_str.encode("utf-8", errors="replace"),
                            f"key:{formatted}",
                            key_lower,
                        )
                _walk(v, child_path)
        elif isinstance(node, (list, tuple, set, frozenset)):
            for idx, item in enumerate(node):
                _walk(item, (*struct_path, ("idx", idx)))
        elif isinstance(node, (bytes, bytearray)):
            raw_bytes = bytes(node)
            formatted = _format_struct_path(struct_path)
            _record_encoded_hits(raw_bytes, formatted, None)
        elif isinstance(node, str):
            val_lower = node.lower()
            formatted = _format_struct_path(struct_path)
            if _is_allowed_legacy_flagged_path(struct_path, node):
                return
            for marker in _FORBIDDEN_VALUE_SUBSTRINGS:
                if marker in val_lower:
                    findings.append(f"forbidden value marker {marker!r} at {formatted}")
            if "answer_key" in val_lower:
                findings.append(f"forbidden value marker 'answer_key' at {formatted}")
            if "evaluation/hidden" in val_lower and not _is_allowed_required_hidden_prefix(
                struct_path, node
            ):
                findings.append(f"forbidden value marker 'evaluation/hidden' at {formatted}")
            if "pearland-petroleum-hidden" in val_lower and not _is_allowed_required_hidden_bucket(
                struct_path, node
            ):
                findings.append(
                    f"forbidden value marker 'pearland-petroleum-hidden' at {formatted}"
                )
            if len(node) >= _MIN_ENCODED_SCAN_LEN:
                _record_encoded_hits(
                    node.encode("utf-8", errors="replace"),
                    formatted,
                    val_lower,
                )

    _walk(payload, ())
    return findings


def _verify_canonical_sha256(
    data: Mapping[str, Any],
    digest_key: str,
    label: str,
) -> str:
    expected = data.get(digest_key)
    if not isinstance(expected, str) or not _HEX64_RE.fullmatch(expected):
        raise ValueError(f"{label} missing or invalid {digest_key}")
    body = {k: v for k, v in data.items() if k != digest_key}
    actual = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    if actual != expected:
        raise ValueError(f"{label} {digest_key} mismatch: expected {expected}, got {actual}")
    return expected


def _audit_equinor_d03_vintage(vintage_path: Path) -> dict[str, Any]:
    raw = json.loads(vintage_path.read_text(encoding="utf-8"))
    manifest_sha = _verify_canonical_sha256(
        raw, "manifest_sha256", "fixtures/golden/equinor_crude_assays_vintage.json"
    )
    assays = raw.get("assays", {})
    if not isinstance(assays, Mapping) or len(assays) == 0:
        raise ValueError("Equinor vintage JSON must contain non-empty assays mapping")

    crude_audits: dict[str, Any] = {}
    union_missing_meta: list[str] = []

    for crude_key, assay in sorted(assays.items()):
        if not isinstance(assay, Mapping):
            raise ValueError(f"Equinor assay {crude_key!r} must be a mapping")
        cuts = assay.get("observed_tbp_cuts")
        structural_issues: list[str] = []
        null_counts: dict[str, int] = {}
        null_cut_labels: dict[str, list[str]] = {}
        all_cuts_d03_complete = True

        if not isinstance(cuts, list) or len(cuts) == 0:
            structural_issues.append("MISSING_OR_EMPTY_OBSERVED_TBP_CUTS")
            cuts = []
            all_cuts_d03_complete = False

        for idx, cut in enumerate(cuts):
            if not isinstance(cut, Mapping):
                structural_issues.append(f"CUT_{idx}_NOT_MAPPING")
                all_cuts_d03_complete = False
                continue
            raw_lbl = cut.get("cut_label")
            if not isinstance(raw_lbl, str) or not raw_lbl.strip():
                structural_issues.append(f"CUT_{idx}_MISSING_LABEL")
                label = f"CUT_{idx}"
                all_cuts_d03_complete = False
            else:
                label = raw_lbl.strip()
            raw_yield = cut.get("yield_wt_pct")
            try:
                y_val = _require_strict_real(raw_yield, f"{label}.yield_wt_pct")
                if y_val < 0.0 or y_val > 100.0:
                    structural_issues.append(f"CUT_{label}_YIELD_OUT_OF_RANGE")
                    all_cuts_d03_complete = False
            except ValueError:
                structural_issues.append(f"CUT_{label}_INVALID_YIELD")
                all_cuts_d03_complete = False
            if "start_c" not in cut or "end_c" not in cut or cut["start_c"] is None or cut["end_c"] is None:
                structural_issues.append(f"CUT_{label}_MISSING_BOILING_ENDPOINTS")
                all_cuts_d03_complete = False
            else:
                try:
                    start_rank = _validate_boiling_endpoint(cut["start_c"])
                    end_rank = _validate_boiling_endpoint(cut["end_c"])
                    if start_rank >= end_rank:
                        structural_issues.append(f"CUT_{label}_NON_INCREASING_BOILING_ENDPOINTS")
                        all_cuts_d03_complete = False
                except ValueError:
                    structural_issues.append(f"CUT_{label}_INVALID_BOILING_ENDPOINTS")
                    all_cuts_d03_complete = False

            for snh_col, (snh_lo, snh_hi) in _D03_AUDIT_SNH_BOUNDS.items():
                if snh_col not in cut:
                    structural_issues.append(f"CUT_{label}_MISSING_{snh_col.upper()}")
                    all_cuts_d03_complete = False
                    continue
                snh_val = cut[snh_col]
                if snh_val is None:
                    continue
                try:
                    num = _require_strict_real(snh_val, f"{label}.{snh_col}")
                    if num < snh_lo or num > snh_hi:
                        structural_issues.append(f"CUT_{label}_OUT_OF_RANGE_{snh_col.upper()}")
                        all_cuts_d03_complete = False
                except ValueError:
                    structural_issues.append(f"CUT_{label}_INVALID_{snh_col.upper()}")
                    all_cuts_d03_complete = False

            for field, val in sorted(cut.items()):
                if val is None:
                    null_counts[field] = null_counts.get(field, 0) + 1
                    null_cut_labels.setdefault(field, []).append(label)

        raw_obs_props = assay.get("observed_properties", {})
        raw_metadata = assay.get("metadata", {})
        raw_field_prov = assay.get("field_provenance", {})
        if not isinstance(raw_obs_props, Mapping):
            structural_issues.append("INVALID_OBSERVED_PROPERTIES_NOT_MAPPING")
            obs_props: Mapping[str, Any] = {}
        else:
            obs_props = raw_obs_props
        if not isinstance(raw_metadata, Mapping):
            structural_issues.append("INVALID_METADATA_NOT_MAPPING")
            metadata: Mapping[str, Any] = {}
        else:
            metadata = raw_metadata
        if not isinstance(raw_field_prov, Mapping):
            structural_issues.append("INVALID_FIELD_PROVENANCE_NOT_MAPPING")
            field_prov: Mapping[str, Any] = {}
        else:
            field_prov = raw_field_prov

        def _is_valid_audit_meta(meta_field: str, val: Any) -> bool:
            if meta_field == "receipt_times":
                if not isinstance(val, Mapping) or len(val) == 0:
                    return False
                for ts_key, ts_val in val.items():
                    if not isinstance(ts_key, str) or not ts_key.strip():
                        return False
                    if not isinstance(ts_val, str) or not ts_val.strip():
                        return False
                    try:
                        parse_utc_timestamp(ts_val)
                    except ValueError:
                        return False
                return True
            return _is_informative_metadata_value(val, field_name=meta_field)

        # Compute missing D03 metadata dynamically across all containers without breaking early,
        # so malformed values in any container always emit INVALID_METADATA_*.
        missing_meta: list[str] = []
        for meta_field in D03_MISSING_EQUINOR_VINTAGE_METADATA:
            found = False
            saw_invalid = False
            for container in (assay, metadata, obs_props):
                if meta_field in container:
                    if _is_valid_audit_meta(meta_field, container[meta_field]):
                        found = True
                    elif container[meta_field] is not None:
                        saw_invalid = True
            if cuts:
                all_present = True
                for c in cuts:
                    if not isinstance(c, Mapping) or meta_field not in c:
                        all_present = False
                        continue
                    if not _is_valid_audit_meta(meta_field, c[meta_field]):
                        all_present = False
                        if c[meta_field] is not None:
                            saw_invalid = True
                if all_present:
                    found = True
            if saw_invalid:
                structural_issues.append(f"INVALID_METADATA_{meta_field.upper()}")
            if not found:
                missing_meta.append(meta_field)
                if meta_field not in union_missing_meta:
                    union_missing_meta.append(meta_field)

        o_prov = field_prov.get("o_wt_frac")
        h_prov = field_prov.get("h_wt_frac")
        oxygen_marked_estimated = isinstance(o_prov, str) and o_prov.startswith("ESTIMATED")
        vr_550_fbp_h_marked_estimated = (
            isinstance(h_prov, str) and "ESTIMATED 550-FBP VR H" in h_prov
        )
        has_s_n_h_nulls = any(
            null_counts.get(col, 0) > 0
            for col in ("sulphur_wt_pct", "nitrogen_ppm", "hydrogen_wt_pct")
        )
        d03_complete = (
            len(cuts) > 0
            and len(structural_issues) == 0
            and len(missing_meta) == 0
            and not has_s_n_h_nulls
            and oxygen_marked_estimated
            and vr_550_fbp_h_marked_estimated
            and all_cuts_d03_complete
        )

        crude_audits[crude_key] = {
            "assay_id": assay.get("assay_id"),
            "raw_xlsx_sha256": assay.get("raw_xlsx_sha256"),
            "cut_count": len(cuts),
            "total_13_cut_yield_wt_pct": obs_props.get("total_13_cut_yield_wt_pct"),
            "tan_mg_koh_g_missing": obs_props.get("total_acid_number_mg_koh_g") is None,
            "cut_null_counts": dict(sorted(null_counts.items())),
            "cut_null_labels": dict(sorted(null_cut_labels.items())),
            "structural_issues": structural_issues,
            "missing_d03_metadata_fields": missing_meta,
            "oxygen_provenance": o_prov,
            "oxygen_marked_estimated": oxygen_marked_estimated,
            "whole_crude_hydrogen_provenance": h_prov,
            "vr_550_fbp_h_marked_estimated": vr_550_fbp_h_marked_estimated,
            "d03_complete": d03_complete,
        }

    ordered_union_missing = [
        f for f in D03_MISSING_EQUINOR_VINTAGE_METADATA if f in union_missing_meta
    ]
    return {
        "source_path": "fixtures/golden/equinor_crude_assays_vintage.json",
        "manifest_sha256": manifest_sha,
        "vintage": raw.get("vintage"),
        "provenance_class": raw.get("provenance_class"),
        "crude_count": len(crude_audits),
        "crudes": crude_audits,
        "missing_d03_metadata_fields": ordered_union_missing,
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
    for crude_key, crude_audit in equinor_audit["crudes"].items():
        if crude_audit["structural_issues"]:
            raise ValueError(
                f"Equinor assay {crude_key!r} failed structural audit: "
                f"{crude_audit['structural_issues']}"
            )
        if not crude_audit["oxygen_marked_estimated"]:
            raise ValueError(
                f"Equinor assay {crude_key!r} o_wt_frac provenance must be marked ESTIMATED"
            )
        if not crude_audit["vr_550_fbp_h_marked_estimated"]:
            raise ValueError(
                f"Equinor assay {crude_key!r} h_wt_frac provenance must mark 550-FBP VR H ESTIMATED"
            )

    wm2_e7 = json.loads(
        (root / "fixtures" / "golden" / "wm2_e7_r2_publication_evidence.json").read_text(
            encoding="utf-8"
        )
    )
    _verify_canonical_sha256(
        wm2_e7, "evidence_digest_sha256", "fixtures/golden/wm2_e7_r2_publication_evidence.json"
    )
    wm3_turing = json.loads(
        (root / "fixtures" / "golden" / "wm3_blind_turing_attestation.json").read_text(
            encoding="utf-8"
        )
    )
    _verify_canonical_sha256(
        wm3_turing, "evidence_digest_sha256", "fixtures/golden/wm3_blind_turing_attestation.json"
    )
    wm3_val = json.loads(
        (root / "fixtures" / "golden" / "wm3_plantwide_validation_evidence.json").read_text(
            encoding="utf-8"
        )
    )
    _verify_canonical_sha256(
        wm3_val, "evidence_digest_sha256", "fixtures/golden/wm3_plantwide_validation_evidence.json"
    )

    leak_findings = wm2_e7.get("leak_scan_findings")
    has_secret_marker = (
        isinstance(leak_findings, bool)
        or not isinstance(leak_findings, int)
        or leak_findings != 0
    )

    disc = wm2_e7.get("source_archive_disclosure", {})
    if not isinstance(disc, Mapping):
        disc = {}
    raw_public_mit = disc.get("upstream_archive_public_mit")
    if raw_public_mit is not None and not isinstance(raw_public_mit, bool):
        raise ValueError(
            f"upstream_archive_public_mit must be bool when present, got {raw_public_mit!r}"
        )
    # Fail closed: treat anything other than explicit False as public.
    is_public_mit = raw_public_mit is not False
    hidden_pub = wm2_e7.get("hidden_answer_key_r2_publication")
    if not isinstance(hidden_pub, Mapping):
        raise ValueError("wm2_e7 hidden_answer_key_r2_publication must be a mapping")
    e7_tpl = wm2_e7.get("e7_protocol_template")
    if not isinstance(e7_tpl, Mapping):
        raise ValueError("wm2_e7 e7_protocol_template must be a mapping")
    formal_e7_check = check_formal_e7_eligibility(
        source_archive_public=is_public_mit,
        labelled_normal_operation=False,
        reviewer_count=0,
        author_overlap=False,
        bucket_name=str(hidden_pub.get("bucket", "")),
        key_prefix=str(e7_tpl.get("answer_key_prefix", "")),
        has_secret_or_seed_marker=has_secret_marker,
    )

    blocking_gaps = disc.get("blocking_protocol_gaps")
    if not isinstance(blocking_gaps, list):
        raise ValueError(
            f"source_archive_disclosure.blocking_protocol_gaps must be list, got {blocking_gaps!r}"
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
            "cases": copy.deepcopy(list(PO12A_BENCHMARK_CASES)),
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
                "upstream_archive_public_mit": is_public_mit,
                "formal_reviewer_count": 0,
                "formal_e7_protocol_qualified": _require_strict_bool(
                    disc.get("formal_e7_protocol_qualified"),
                    "source_archive_disclosure.formal_e7_protocol_qualified",
                ),
                "formal_e7_panel_executed": _require_strict_bool(
                    disc.get("formal_e7_panel_executed"),
                    "source_archive_disclosure.formal_e7_panel_executed",
                ),
                "blocking_protocol_gaps": list(blocking_gaps),
            },
            "single_reviewer_turing": {
                "panel_id": wm3_turing.get("panel_id"),
                "attestation_panel_stage": wm3_turing.get("panel_stage"),
                "wm3_gate_status": wm3_val.get("wm3_gate_status"),
                "wm3_provisional_promotion_adr": wm3_val.get("wm3_provisional_promotion_adr"),
                "source_attestation_path": "fixtures/golden/wm3_blind_turing_attestation.json",
                "evidence_digest_sha256": wm3_turing.get("evidence_digest_sha256"),
                "reviewer_count": 1,
                "formal_e7_protocol_qualified": _require_strict_bool(
                    wm3_turing.get("formal_e7_protocol_qualified"),
                    "wm3_blind_turing_attestation.formal_e7_protocol_qualified",
                ),
                "formal_e7_blind_panel_executed": _require_strict_bool(
                    wm3_val.get("formal_e7_blind_panel_executed"),
                    "wm3_plantwide_validation_evidence.formal_e7_blind_panel_executed",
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
                "flagged_path": path,
                "citation": _LEGACY_FLAGGED_CITATION,
                "contents_read": False,
                "status": "FLAGGED_LEGACY_TRACKED_FILE_NOT_USED_FOR_ACTIVE_SCORING",
            }
            for path in _LEGACY_FLAGGED_PATHS
        ],
        "checks_not_run": [
            "Live >= 3-reviewer human blind panel over a private non-public plant historian archive (NOT_RUN).",
            "Live Cloudflare R2 bucket and HTTP 403 credential-boundary check (NOT_RUN in offline builder).",
            "Cross-check against unpinned primary editions of Gary-Handwerk, Maples, and GPSA (NOT_RUN).",
            "Full EIA PADD 3 product-inclusion check beyond glossary definition (NOT_RUN).",
            "Inspection of private hidden-evaluation files (deliberately excluded; NOT_RUN).",
        ],
    }

    leaks = scan_j36_readiness_payload(package)
    if leaks:
        raise ValueError(f"J36 readiness package failed leak scan: {leaks}")

    canonical = json.dumps(package, sort_keys=True, separators=(",", ":")).encode("utf-8")
    package["package_digest_sha256"] = hashlib.sha256(canonical).hexdigest()
    return package
