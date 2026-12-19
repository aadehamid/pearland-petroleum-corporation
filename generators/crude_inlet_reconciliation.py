"""Independent crude inlet mass and elemental reconciliation (PPC issue #136 / J15).

Pure-Python standard-library module so CrossHair symbolic checks can import it directly.
Separates immutable bulk assay snapshots from cut-level calculations, tracks element
conservation across donor transfers, enforces holdout exclusion from calibration, and
preserves D03 reporting-limit and missingness metadata.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import re
from types import MappingProxyType
from typing import Any, Collection, Mapping, Sequence

VALID_SPLIT_ROLES: frozenset[str] = frozenset({"CALIBRATION", "HOLDOUT"})
REQUIRED_MASS_BASIS = "MASS_WT_FRAC"
VALID_PROVENANCE_CLASSES: frozenset[str] = frozenset(
    {"OBSERVED", "DERIVED", "ESTIMATED", "SYNTHETIC", "SCENARIO_ASSUMPTION"}
)
TRACKED_ELEMENTS: tuple[str, ...] = ("C", "H", "S", "N", "O")
_TRACKED_ELEMENT_SET: frozenset[str] = frozenset(TRACKED_ELEMENTS)
D03_CUT_PROPERTIES: tuple[str, ...] = ("sulphur_wt_pct", "nitrogen_ppm", "hydrogen_wt_pct")
_D03_PROPERTY_BOUNDS: dict[str, tuple[float, float]] = {
    "sulphur_wt_pct": (0.0, 100.0),
    "nitrogen_ppm": (0.0, 1_000_000.0),
    "hydrogen_wt_pct": (0.0, 100.0),
}

_BELOW_LIMIT_RE = re.compile(
    r"^<\s*((?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)$"
)
_STRICT_UTC_RE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt ][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:[.,][0-9]{1,6})?)?"
    r"(?:Z|[+-][0-9]{2}:?[0-5][0-9])"
)
_ENDPOINT_RANKS: dict[str, tuple[int, float]] = {
    "IBP": (0, 0.0),
    "C4": (1, 0.0),
    "C5": (2, 0.0),
    "FBP": (4, 0.0),
}
# Exact reference water densities matching PPC EQ-01 / WM-3:
#   - 999.016 kg/m^3 at 60 degF for API MPMS specific gravity (sg_60_60)
#   - 1000.0 kg/m^3 for density expressed in g/cc (density_15c_g_cc)
_WATER_DENSITY_60F_KG_M3 = 999.016
_DENSITY_15C_G_CC_TO_KG_M3 = 1000.0
_ELEMENT_SUM_SLACK = 1e-12


def _require_non_bool_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite real number, got {value!r}")
    try:
        out = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} exceeds finite IEEE-754 float64 range: {value!r}") from exc
    if not math.isfinite(out):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return out


def _require_finite_result(value: float, name: str) -> float:
    if not math.isfinite(value):
        raise ValueError(f"{name} overflowed or became non-finite: {value!r}")
    return value


def _safe_fsum(values: Sequence[float] | Any, name: str) -> float:
    try:
        total = math.fsum(values)
    except OverflowError as exc:
        raise ValueError(f"{name} overflowed finite float64 range") from exc
    return _require_finite_result(total, name)


def _require_non_empty_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string, got {value!r}")
    return value.strip()


def _validate_optional_non_empty_str(value: Any, name: str) -> str | None:
    if value is None:
        return None
    return _require_non_empty_str(value, name)


def _validate_optional_utc_timestamp(value: Any, name: str) -> str | None:
    """Validate optional UTC/timezone-aware ISO-8601 timestamps matching repo convention."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{name} must be an ISO-8601 UTC timestamp string, got {value!r}")
    text = value.strip()
    if not _STRICT_UTC_RE.fullmatch(text):
        raise ValueError(
            f"{name} must be a timezone-aware ISO-8601 timestamp with at most six fractional digits, "
            f"got {value!r}"
        )
    normalized = text.replace("Z", "+00:00").replace(",", ".")
    try:
        datetime.fromisoformat(normalized).astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"{name} is not a valid UTC timestamp: {value!r}") from exc
    return text


def _parse_cut_endpoint(raw: Any) -> tuple[int, float]:
    if isinstance(raw, bool):
        raise ValueError(f"Cut endpoint cannot be bool: {raw!r}")
    if isinstance(raw, (int, float)):
        num = _require_non_bool_number(raw, "cut_endpoint")
        return (3, num)
    token = _require_non_empty_str(raw, "cut_endpoint").upper()
    if token in _ENDPOINT_RANKS:
        return _ENDPOINT_RANKS[token]
    try:
        num = float(token)
    except ValueError as exc:
        raise ValueError(f"Unrecognized cut endpoint: {raw!r}") from exc
    if not math.isfinite(num):
        raise ValueError(f"Cut endpoint must be finite: {raw!r}")
    return (3, num)


def _normalize_element_map(
    mapping: Mapping[str, Any],
    name: str,
    *,
    allowed_elements: frozenset[str] | None = None,
    check_unit_sum: bool = False,
    non_negative_only: bool = False,
) -> dict[str, float]:
    if not isinstance(mapping, Mapping):
        raise ValueError(f"{name} must be a mapping, got {type(mapping).__name__}")
    out: dict[str, float] = {}
    raw_by_norm: dict[str, Any] = {}
    for raw_k, raw_v in mapping.items():
        el = _require_non_empty_str(raw_k, f"{name} key").upper()
        if el in out:
            raise ValueError(f"{name} contains colliding element keys {raw_by_norm[el]!r} and {raw_k!r}")
        if allowed_elements is not None and el not in allowed_elements:
            raise ValueError(
                f"{name} element {el!r} is not in allowed elements {sorted(allowed_elements)}"
            )
        val = _require_non_bool_number(raw_v, f"{name}[{el!r}]")
        if non_negative_only:
            if val < 0.0:
                raise ValueError(f"{name}[{el!r}] must be non-negative, got {val}")
        elif val < 0.0 or val > 1.0:
            raise ValueError(f"{name}[{el!r}] must lie in [0, 1], got {val}")
        out[el] = val
        raw_by_norm[el] = raw_k
    if check_unit_sum and out:
        total = _safe_fsum(out.values(), f"{name} sum")
        if total > 1.0 + _ELEMENT_SUM_SLACK:
            raise ValueError(f"{name} element fractions sum to {total}, exceeding 1.0")
    return out


def _freeze_mapping_strict(mapping: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    if not isinstance(mapping, Mapping):
        raise ValueError(f"{name} must be a mapping, got {type(mapping).__name__}")
    out: dict[str, Any] = {}
    raw_by_norm: dict[str, Any] = {}
    for raw_k, v in mapping.items():
        key = _require_non_empty_str(raw_k, f"{name} key")
        if key in out:
            raise ValueError(f"{name} contains colliding keys {raw_by_norm[key]!r} and {raw_k!r}")
        out[key] = v
        raw_by_norm[key] = raw_k
    return MappingProxyType(out)


def _freeze_json_value(value: Any, name: str = "value") -> Any:
    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{name} must be finite JSON number, got {value!r}")
        return value
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        raw_by_norm: dict[str, Any] = {}
        for raw_k, v in value.items():
            key = _require_non_empty_str(raw_k, f"{name} key")
            if key in out:
                raise ValueError(
                    f"{name} contains colliding keys {raw_by_norm[key]!r} and {raw_k!r}"
                )
            out[key] = _freeze_json_value(v, f"{name}[{key!r}]")
            raw_by_norm[key] = raw_k
        return MappingProxyType(out)
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_json_value(v, f"{name}[{idx}]") for idx, v in enumerate(value))
    raise ValueError(f"{name} contains unsupported non-JSON type {type(value).__name__}")


def _thaw_for_digest(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _thaw_for_digest(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_thaw_for_digest(v) for v in value]
    return value


def _canonical_sha256(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        _thaw_for_digest(payload),
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _validate_provenance_label(field_name: str, label: Any) -> str:
    text = _require_non_empty_str(label, f"field_provenance[{field_name!r}]")
    prefix = text.split(" ", 1)[0].split("(", 1)[0].strip().upper()
    if prefix not in VALID_PROVENANCE_CLASSES:
        raise ValueError(
            f"field_provenance[{field_name!r}] must start with one of "
            f"{sorted(VALID_PROVENANCE_CLASSES)}, got {label!r}"
        )
    return text


def _validate_non_overlapping_intervals(
    native_intervals: Sequence[tuple[str, str, str]],
) -> tuple[tuple[str, str, str], ...]:
    if isinstance(native_intervals, (str, bytes, bytearray, Mapping)) or not isinstance(
        native_intervals, Sequence
    ):
        raise ValueError("native_intervals must be a sequence of (label, start, end) triples")
    if not native_intervals:
        raise ValueError("native_intervals must be non-empty")
    seen_labels: set[str] = set()
    parsed: list[tuple[tuple[int, float], tuple[int, float], str, str, str]] = []
    for item in native_intervals:
        if isinstance(item, (str, bytes, bytearray, Mapping)) or not isinstance(item, Sequence) or len(item) != 3:
            raise ValueError(f"Each native interval must be (label, start, end), got {item!r}")
        label = _require_non_empty_str(item[0], "cut_label")
        start_s = _require_non_empty_str(str(item[1]), f"{label}.start_c")
        end_s = _require_non_empty_str(str(item[2]), f"{label}.end_c")
        if label in seen_labels:
            raise ValueError(f"Duplicate cut interval label: {label!r}")
        seen_labels.add(label)
        lo = _parse_cut_endpoint(start_s)
        hi = _parse_cut_endpoint(end_s)
        if not (lo < hi):
            raise ValueError(f"Cut interval {label!r} must satisfy start < end, got {start_s!r}..{end_s!r}")
        parsed.append((lo, hi, label, start_s, end_s))
    parsed.sort(key=lambda row: (row[0], row[1]))
    for idx in range(len(parsed) - 1):
        cur_lo, cur_hi, cur_lbl, _, _ = parsed[idx]
        nxt_lo, nxt_hi, nxt_lbl, _, _ = parsed[idx + 1]
        if cur_lo < nxt_hi and nxt_lo < cur_hi:
            raise ValueError(f"Overlapping native cut intervals: {cur_lbl!r} and {nxt_lbl!r}")
    return tuple((lbl, start_s, end_s) for _, _, lbl, start_s, end_s in parsed)


def _validate_and_freeze_snapshot_fields(
    *,
    assay_id: str,
    assay_version: str,
    split_role: str,
    mass_basis: str,
    bulk_measured: Mapping[str, float],
    native_intervals: Sequence[tuple[str, str, str]],
    cut_rows: Sequence[Mapping[str, Any]],
    field_provenance: Mapping[str, str],
    method_by_property: Mapping[str, str] | None,
    reporting_limits: Mapping[str, Any] | None,
    uncertainty: Mapping[str, Any] | None,
    sample_time_utc: str | None,
    assay_time_utc: str | None,
    issue_time_utc: str | None,
    received_at_utc: str | None,
    custody: str | None,
    retest_reason: str | None,
    missingness_records: Sequence[Mapping[str, Any]] | None,
    coverage_wt_pct: Mapping[str, float] | None,
) -> tuple[dict[str, Any], str]:
    clean_id = _require_non_empty_str(assay_id, "assay_id")
    clean_ver = _require_non_empty_str(assay_version, "assay_version")
    clean_role = _require_non_empty_str(split_role, "split_role").upper()
    if clean_role not in VALID_SPLIT_ROLES:
        raise ValueError(f"split_role must be one of {sorted(VALID_SPLIT_ROLES)}, got {split_role!r}")
    if mass_basis != REQUIRED_MASS_BASIS:
        raise ValueError(f"mass_basis must be {REQUIRED_MASS_BASIS!r}, got {mass_basis!r}")
    if not isinstance(bulk_measured, Mapping) or not bulk_measured:
        raise ValueError("bulk_measured must be a non-empty mapping")

    frozen_bulk_dict: dict[str, float] = {}
    bulk_raw_keys: dict[str, Any] = {}
    for raw_k, v in bulk_measured.items():
        key = _require_non_empty_str(raw_k, "bulk_measured key")
        if key in frozen_bulk_dict:
            raise ValueError(
                f"bulk_measured contains colliding keys {bulk_raw_keys[key]!r} and {raw_k!r}"
            )
        frozen_bulk_dict[key] = _require_non_bool_number(v, f"bulk_measured[{key!r}]")
        bulk_raw_keys[key] = raw_k
    frozen_bulk = _freeze_mapping_strict(frozen_bulk_dict, "bulk_measured")

    frozen_intervals = _validate_non_overlapping_intervals(native_intervals)
    interval_by_label = {lbl: (idx, _parse_cut_endpoint(s), _parse_cut_endpoint(e)) for idx, (lbl, s, e) in enumerate(frozen_intervals)}

    if isinstance(cut_rows, (str, bytes, bytearray, Mapping)) or not isinstance(cut_rows, Sequence) or not cut_rows:
        raise ValueError("cut_rows must be a non-empty sequence of mappings")
    cuts_by_label: dict[str, Mapping[str, Any]] = {}
    for idx, row in enumerate(cut_rows):
        if not isinstance(row, Mapping):
            raise ValueError(f"cut_rows[{idx}] must be a mapping")
        norm_row: dict[str, Any] = {}
        raw_row_keys: dict[str, Any] = {}
        for rk, rv in row.items():
            key = _require_non_empty_str(rk, f"cut_rows[{idx}] key")
            if key in norm_row:
                raise ValueError(
                    f"cut_rows[{idx}] contains colliding keys {raw_row_keys[key]!r} and {rk!r}"
                )
            norm_row[key] = rv
            raw_row_keys[key] = rk
        lbl = _require_non_empty_str(norm_row.get("cut_label"), f"cut_rows[{idx}].cut_label")
        if lbl in cuts_by_label:
            raise ValueError(f"Duplicate cut row label: {lbl!r}")
        if lbl not in interval_by_label:
            raise ValueError(f"cut_rows label {lbl!r} not found in native_intervals")
        _, expected_lo, expected_hi = interval_by_label[lbl]
        if "start_c" in norm_row:
            if norm_row["start_c"] is None:
                raise ValueError(f"cut_rows[{lbl!r}].start_c cannot be None")
            row_lo = _parse_cut_endpoint(norm_row["start_c"])
            if row_lo != expected_lo:
                raise ValueError(
                    f"cut_rows[{lbl!r}].start_c ({norm_row['start_c']!r}) does not match "
                    f"native_intervals start ({expected_lo!r})"
                )
        if "end_c" in norm_row:
            if norm_row["end_c"] is None:
                raise ValueError(f"cut_rows[{lbl!r}].end_c cannot be None")
            row_hi = _parse_cut_endpoint(norm_row["end_c"])
            if row_hi != expected_hi:
                raise ValueError(
                    f"cut_rows[{lbl!r}].end_c ({norm_row['end_c']!r}) does not match "
                    f"native_intervals end ({expected_hi!r})"
                )
        copied: dict[str, Any] = {}
        for key, rv in norm_row.items():
            if key == "element_wt_frac" and rv is not None:
                norm_el = _normalize_element_map(
                    rv,
                    f"cut_rows[{lbl!r}].element_wt_frac",
                    check_unit_sum=True,
                )
                copied[key] = MappingProxyType(norm_el)
            elif key == "cut_label":
                copied[key] = lbl
            elif rv is None or isinstance(rv, str):
                copied[key] = rv
            else:
                copied[key] = _require_non_bool_number(rv, f"cut_rows[{lbl!r}][{key!r}]")
        cuts_by_label[lbl] = MappingProxyType(copied)

    interval_labels = set(interval_by_label.keys())
    cut_labels = set(cuts_by_label.keys())
    if cut_labels != interval_labels:
        raise ValueError(
            f"cut_rows labels ({sorted(cut_labels)}) must match native_intervals ({sorted(interval_labels)})"
        )
    frozen_cuts = tuple(cuts_by_label[lbl] for lbl, _, _ in frozen_intervals)

    if not isinstance(field_provenance, Mapping) or not field_provenance:
        raise ValueError("field_provenance must be a non-empty mapping")
    prov_dict: dict[str, str] = {}
    prov_raw_keys: dict[str, Any] = {}
    for raw_k, v in field_provenance.items():
        key = _require_non_empty_str(raw_k, "field_provenance key")
        if key in prov_dict:
            raise ValueError(
                f"field_provenance contains colliding keys {prov_raw_keys[key]!r} and {raw_k!r}"
            )
        prov_dict[key] = _validate_provenance_label(key, v)
        prov_raw_keys[key] = raw_k
    missing_prov = sorted(set(frozen_bulk_dict.keys()) - set(prov_dict.keys()))
    if missing_prov:
        raise ValueError(f"field_provenance missing entries for bulk_measured keys: {missing_prov}")
    frozen_prov = MappingProxyType(prov_dict)

    methods_input = {} if method_by_property is None else method_by_property
    if not isinstance(methods_input, Mapping):
        raise ValueError("method_by_property must be a mapping")
    methods_dict: dict[str, str] = {}
    methods_raw_keys: dict[str, Any] = {}
    for raw_k, v in methods_input.items():
        key = _require_non_empty_str(raw_k, "method_by_property key")
        if key in methods_dict:
            raise ValueError(
                f"method_by_property contains colliding keys {methods_raw_keys[key]!r} and {raw_k!r}"
            )
        methods_dict[key] = _require_non_empty_str(v, f"method_by_property[{key!r}]")
        methods_raw_keys[key] = raw_k
    frozen_methods = MappingProxyType(methods_dict)

    limits_input = {} if reporting_limits is None else reporting_limits
    if not isinstance(limits_input, Mapping):
        raise ValueError("reporting_limits must be a mapping")
    frozen_limits = _freeze_json_value(limits_input, "reporting_limits")

    unc_input = {} if uncertainty is None else uncertainty
    if not isinstance(unc_input, Mapping):
        raise ValueError("uncertainty must be a mapping")
    frozen_unc = _freeze_json_value(unc_input, "uncertainty")

    miss_input = () if missingness_records is None else missingness_records
    if isinstance(miss_input, (str, bytes, bytearray, Mapping)) or not isinstance(miss_input, Sequence):
        raise ValueError("missingness_records must be a sequence of mappings")
    frozen_miss_list: list[Mapping[str, Any]] = []
    for idx, rec in enumerate(miss_input):
        if not isinstance(rec, Mapping):
            raise ValueError(f"missingness_records[{idx}] must be a mapping")
        frozen_miss_list.append(_freeze_json_value(rec, f"missingness_records[{idx}]"))
    frozen_miss = tuple(frozen_miss_list)

    cov_input = {} if coverage_wt_pct is None else coverage_wt_pct
    if not isinstance(cov_input, Mapping):
        raise ValueError("coverage_wt_pct must be a mapping")
    frozen_cov_dict: dict[str, float] = {}
    cov_raw_keys: dict[str, Any] = {}
    for raw_k, cv in cov_input.items():
        key = _require_non_empty_str(raw_k, "coverage_wt_pct key")
        if key in frozen_cov_dict:
            raise ValueError(
                f"coverage_wt_pct contains colliding keys {cov_raw_keys[key]!r} and {raw_k!r}"
            )
        pct = _require_non_bool_number(cv, f"coverage_wt_pct[{key!r}]")
        if pct < 0.0 or pct > 100.0:
            raise ValueError(f"coverage_wt_pct[{key!r}]={pct} outside [0, 100]")
        frozen_cov_dict[key] = pct
        cov_raw_keys[key] = raw_k
    frozen_cov = MappingProxyType(frozen_cov_dict)

    clean_sample_utc = _validate_optional_utc_timestamp(sample_time_utc, "sample_time_utc")
    clean_assay_utc = _validate_optional_utc_timestamp(assay_time_utc, "assay_time_utc")
    clean_issue_utc = _validate_optional_utc_timestamp(issue_time_utc, "issue_time_utc")
    clean_received_utc = _validate_optional_utc_timestamp(received_at_utc, "received_at_utc")
    clean_custody = _validate_optional_non_empty_str(custody, "custody")
    clean_retest = _validate_optional_non_empty_str(retest_reason, "retest_reason")

    fields: dict[str, Any] = {
        "assay_id": clean_id,
        "assay_version": clean_ver,
        "split_role": clean_role,
        "mass_basis": REQUIRED_MASS_BASIS,
        "bulk_measured": frozen_bulk,
        "native_intervals": frozen_intervals,
        "cut_rows": frozen_cuts,
        "field_provenance": frozen_prov,
        "method_by_property": frozen_methods,
        "reporting_limits": frozen_limits,
        "uncertainty": frozen_unc,
        "sample_time_utc": clean_sample_utc,
        "assay_time_utc": clean_assay_utc,
        "issue_time_utc": clean_issue_utc,
        "received_at_utc": clean_received_utc,
        "custody": clean_custody,
        "retest_reason": clean_retest,
        "missingness_records": frozen_miss,
        "coverage_wt_pct": frozen_cov,
    }
    return fields, _canonical_sha256(fields)


@dataclass(frozen=True)
class FrozenCrudeAssaySnapshot:
    """Immutable crude assay snapshot frozen before any cut-shifting or blending calculation."""

    assay_id: str
    assay_version: str
    content_sha256: str
    split_role: str
    mass_basis: str
    bulk_measured: Mapping[str, float]
    native_intervals: tuple[tuple[str, str, str], ...]
    cut_rows: tuple[Mapping[str, Any], ...]
    field_provenance: Mapping[str, str]
    method_by_property: Mapping[str, str]
    reporting_limits: Mapping[str, Any]
    uncertainty: Mapping[str, Any]
    sample_time_utc: str | None
    assay_time_utc: str | None
    issue_time_utc: str | None
    received_at_utc: str | None
    custody: str | None
    retest_reason: str | None
    missingness_records: tuple[Mapping[str, Any], ...]
    coverage_wt_pct: Mapping[str, float]

    def __post_init__(self) -> None:
        fields, digest = _validate_and_freeze_snapshot_fields(
            assay_id=self.assay_id,
            assay_version=self.assay_version,
            split_role=self.split_role,
            mass_basis=self.mass_basis,
            bulk_measured=self.bulk_measured,
            native_intervals=self.native_intervals,
            cut_rows=self.cut_rows,
            field_provenance=self.field_provenance,
            method_by_property=self.method_by_property,
            reporting_limits=self.reporting_limits,
            uncertainty=self.uncertainty,
            sample_time_utc=self.sample_time_utc,
            assay_time_utc=self.assay_time_utc,
            issue_time_utc=self.issue_time_utc,
            received_at_utc=self.received_at_utc,
            custody=self.custody,
            retest_reason=self.retest_reason,
            missingness_records=self.missingness_records,
            coverage_wt_pct=self.coverage_wt_pct,
        )
        provided = _require_non_empty_str(self.content_sha256, "content_sha256")
        if provided != digest:
            raise ValueError(f"Snapshot SHA-256 mismatch: expected {provided}, computed {digest}")
        for attr, val in fields.items():
            object.__setattr__(self, attr, val)
        object.__setattr__(self, "content_sha256", digest)


def freeze_crude_assay_snapshot(
    *,
    assay_id: str,
    assay_version: str,
    split_role: str,
    mass_basis: str,
    bulk_measured: Mapping[str, float],
    native_intervals: Sequence[tuple[str, str, str]],
    cut_rows: Sequence[Mapping[str, Any]],
    field_provenance: Mapping[str, str],
    method_by_property: Mapping[str, str] | None = None,
    reporting_limits: Mapping[str, Any] | None = None,
    uncertainty: Mapping[str, Any] | None = None,
    sample_time_utc: str | None = None,
    assay_time_utc: str | None = None,
    issue_time_utc: str | None = None,
    received_at_utc: str | None = None,
    custody: str | None = None,
    retest_reason: str | None = None,
    missingness_records: Sequence[Mapping[str, Any]] | None = None,
    coverage_wt_pct: Mapping[str, float] | None = None,
    expected_sha256: str | None = None,
) -> FrozenCrudeAssaySnapshot:
    """Validate and freeze an assay snapshot with a SHA-256 digest before any cut shifting."""
    fields, digest = _validate_and_freeze_snapshot_fields(
        assay_id=assay_id,
        assay_version=assay_version,
        split_role=split_role,
        mass_basis=mass_basis,
        bulk_measured=bulk_measured,
        native_intervals=native_intervals,
        cut_rows=cut_rows,
        field_provenance=field_provenance,
        method_by_property=method_by_property,
        reporting_limits=reporting_limits,
        uncertainty=uncertainty,
        sample_time_utc=sample_time_utc,
        assay_time_utc=assay_time_utc,
        issue_time_utc=issue_time_utc,
        received_at_utc=received_at_utc,
        custody=custody,
        retest_reason=retest_reason,
        missingness_records=missingness_records,
        coverage_wt_pct=coverage_wt_pct,
    )
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError(f"Snapshot SHA-256 mismatch: expected {expected_sha256}, computed {digest}")
    return FrozenCrudeAssaySnapshot(content_sha256=digest, **fields)


def validate_donor_transfer(donor_inlet_kg: float, transfer_kg: float) -> bool:
    """Fail-closed check that outgoing transfer satisfies 0 <= transfer_kg <= donor_inlet_kg."""
    inlet = _require_non_bool_number(donor_inlet_kg, "donor_inlet_kg")
    xfer = _require_non_bool_number(transfer_kg, "transfer_kg")
    if inlet < 0.0:
        raise ValueError(f"donor_inlet_kg must be non-negative, got {inlet}")
    if xfer < 0.0:
        raise ValueError(f"transfer_kg must be non-negative, got {xfer}")
    if xfer > inlet:
        raise ValueError(f"transfer_kg ({xfer}) exceeds donor_inlet_kg ({inlet})")
    return True


def transfer_donor_mass_and_elements(
    donor_mass_kg: float,
    donor_elements: Mapping[str, float],
    transfer_kg: float,
    *,
    donor_sg_60_60: float | None = None,
    donor_density_15c_g_cc: float | None = None,
    donor_inlet_limit_kg: float | None = None,
) -> dict[str, Any]:
    """Move mass and tracked elements together from donor to receiver.

    `donor_inlet_limit_kg` bounds the outgoing transfer to the donor's remaining inlet mass
    to prevent chained receive-then-over-export transfers. Callers chaining sequential exports
    from the same inlet leg must pass the returned `remaining_donor_inlet_limit_kg` into the
    next call.

    Volume conversion keeps API MPMS `sg_60_60` (`999.016 kg/m^3`, matching PPC `EQ-01`/`WM-3`)
    separate from `density_15c_g_cc` (`1000.0 kg/m^3`).
    """
    mass = _require_non_bool_number(donor_mass_kg, "donor_mass_kg")
    xfer = _require_non_bool_number(transfer_kg, "transfer_kg")
    limit = mass if donor_inlet_limit_kg is None else _require_non_bool_number(
        donor_inlet_limit_kg, "donor_inlet_limit_kg"
    )
    validate_donor_transfer(mass, xfer)
    validate_donor_transfer(limit, xfer)

    if donor_sg_60_60 is not None and donor_density_15c_g_cc is not None:
        raise ValueError("Pass at most one of donor_sg_60_60 or donor_density_15c_g_cc")

    if not isinstance(donor_elements, Mapping) or not donor_elements:
        raise ValueError("donor_elements must be a non-empty mapping")

    cleaned_elements = _normalize_element_map(
        donor_elements,
        "donor_elements",
        allowed_elements=_TRACKED_ELEMENT_SET,
        non_negative_only=True,
    )

    element_sum = _safe_fsum(cleaned_elements.values(), "donor_elements sum")
    tol = _require_finite_result(1e-9 * mass, "donor element tolerance")
    if element_sum > mass and _require_finite_result(element_sum - mass, "donor element excess") > tol:
        raise ValueError(
            f"Sum of donor element masses ({element_sum}) exceeds donor_mass_kg ({mass})"
        )

    frac = 0.0 if mass == 0.0 else xfer / mass
    transferred_elements: dict[str, float] = {}
    remaining_elements: dict[str, float] = {}
    for el_key, el_mass in cleaned_elements.items():
        moved = _require_finite_result(el_mass * frac, f"transferred_elements[{el_key!r}]")
        rem = _require_finite_result(el_mass - moved, f"remaining_donor_elements[{el_key!r}]")
        transferred_elements[el_key] = moved
        remaining_elements[el_key] = rem

    volume_m3: float | None = None
    if donor_sg_60_60 is not None:
        sg = _require_non_bool_number(donor_sg_60_60, "donor_sg_60_60")
        if sg <= 0.0:
            raise ValueError(f"donor_sg_60_60 must be positive, got {sg}")
        rho_kg_m3 = _require_finite_result(sg * _WATER_DENSITY_60F_KG_M3, "donor density kg/m3")
        volume_m3 = _require_finite_result(xfer / rho_kg_m3, "transfer_volume_m3")
    elif donor_density_15c_g_cc is not None:
        rho_g_cc = _require_non_bool_number(donor_density_15c_g_cc, "donor_density_15c_g_cc")
        if rho_g_cc <= 0.0:
            raise ValueError(f"donor_density_15c_g_cc must be positive, got {rho_g_cc}")
        rho_kg_m3 = _require_finite_result(rho_g_cc * _DENSITY_15C_G_CC_TO_KG_M3, "donor density kg/m3")
        volume_m3 = _require_finite_result(xfer / rho_kg_m3, "transfer_volume_m3")

    return {
        "transfer_kg": xfer,
        "transfer_frac": frac,
        "remaining_donor_mass_kg": mass - xfer,
        "donor_inlet_limit_kg": limit,
        "remaining_donor_inlet_limit_kg": limit - xfer,
        "transferred_elements_kg": transferred_elements,
        "remaining_donor_elements_kg": remaining_elements,
        "transfer_volume_m3": volume_m3,
    }


def reconcile_bulk_sulfur_delta(
    bulk_s_wt_frac: float,
    cut_s_wt_frac: float,
    tol_wt_frac: float = 1e-6,
) -> dict[str, Any]:
    """Compare measured bulk sulfur mass fraction against cut-weighted sulfur mass fraction."""
    bulk = _require_non_bool_number(bulk_s_wt_frac, "bulk_s_wt_frac")
    cuts = _require_non_bool_number(cut_s_wt_frac, "cut_s_wt_frac")
    tol = _require_non_bool_number(tol_wt_frac, "tol_wt_frac")
    if bulk < 0.0 or bulk > 1.0:
        raise ValueError(f"bulk_s_wt_frac must lie in [0, 1], got {bulk}")
    if cuts < 0.0 or cuts > 1.0:
        raise ValueError(f"cut_s_wt_frac must lie in [0, 1], got {cuts}")
    if tol < 0.0:
        raise ValueError(f"tol_wt_frac must be non-negative, got {tol}")

    delta = cuts - bulk
    abs_delta = abs(delta)
    reconciled = abs_delta <= tol
    return {
        "reconciled": reconciled,
        "bulk_vs_cuts_discrepancy": not reconciled,
        "bulk_s_wt_frac": bulk,
        "cut_s_wt_frac": cuts,
        "delta_wt_frac": delta,
        "abs_delta_wt_frac": abs_delta,
        "tol_wt_frac": tol,
    }


def _cut_mass_kg(cut: Mapping[str, Any], inlet_mass_kg: float) -> float:
    present: list[tuple[str, float]] = []
    if "mass_kg" in cut and cut["mass_kg"] is not None:
        present.append(("mass_kg", _require_non_bool_number(cut["mass_kg"], "cut.mass_kg")))
    if "yield_wt_frac" in cut and cut["yield_wt_frac"] is not None:
        yf = _require_non_bool_number(cut["yield_wt_frac"], "cut.yield_wt_frac")
        present.append(("yield_wt_frac", _require_finite_result(yf * inlet_mass_kg, "cut mass from yield_wt_frac")))
    if "yield_wt_pct" in cut and cut["yield_wt_pct"] is not None:
        yp = _require_non_bool_number(cut["yield_wt_pct"], "cut.yield_wt_pct")
        present.append(("yield_wt_pct", _require_finite_result((yp / 100.0) * inlet_mass_kg, "cut mass from yield_wt_pct")))
    if not present:
        raise ValueError(f"Cut row missing mass_kg/yield_wt_frac/yield_wt_pct: {cut!r}")
    if len(present) > 1:
        keys = [k for k, _ in present]
        raise ValueError(f"Cut row has conflicting mass/yield keys: {keys}")
    m = present[0][1]
    if m < 0.0:
        raise ValueError(f"Cut mass must be non-negative, got {m}")
    return m


def _extract_cut_element_fractions(
    cut: Mapping[str, Any],
    *,
    required_elements: Sequence[str] = (),
) -> dict[str, float]:
    """Extract and validate all element mass fractions present on a cut row."""
    found: dict[str, list[tuple[str, float]]] = {}

    def _record(el: str, source: str, raw_val: Any, divisor: float = 1.0) -> None:
        num = _require_non_bool_number(raw_val, f"cut.{source}")
        frac = _require_finite_result(num / divisor, f"cut.{source} fraction")
        if frac < 0.0 or frac > 1.0:
            raise ValueError(
                f"cut.{source} converts to mass fraction {frac}, outside [0, 1]"
            )
        found.setdefault(el, []).append((source, frac))

    raw_elem_map = cut.get("element_wt_frac")
    if raw_elem_map is not None:
        norm_map = _normalize_element_map(raw_elem_map, "cut.element_wt_frac", check_unit_sum=True)
        for el, frac in norm_map.items():
            found.setdefault(el, []).append((f"element_wt_frac[{el!r}]", frac))

    candidate_elements = set(TRACKED_ELEMENTS) | set(required_elements)
    for el in sorted(candidate_elements):
        frac_key = f"{el.lower()}_wt_frac"
        if frac_key in cut and cut[frac_key] is not None:
            _record(el, frac_key, cut[frac_key], 1.0)
        if el == "S":
            for pct_key in ("sulfur_wt_pct", "sulphur_wt_pct"):
                if pct_key in cut and cut[pct_key] is not None:
                    _record("S", pct_key, cut[pct_key], 100.0)
        elif el == "N":
            for ppm_key in ("nitrogen_ppm", "n_ppmw"):
                if ppm_key in cut and cut[ppm_key] is not None:
                    _record("N", ppm_key, cut[ppm_key], 1_000_000.0)
        elif el == "H" and "hydrogen_wt_pct" in cut and cut["hydrogen_wt_pct"] is not None:
            _record("H", "hydrogen_wt_pct", cut["hydrogen_wt_pct"], 100.0)

    resolved: dict[str, float] = {}
    for el, entries in found.items():
        if len(entries) > 1:
            sources = [src for src, _ in entries]
            raise ValueError(f"Cut row has conflicting keys for element {el!r}: {sources}")
        resolved[el] = entries[0][1]

    if resolved:
        total = _safe_fsum(resolved.values(), "cut element fraction sum")
        if total > 1.0 + _ELEMENT_SUM_SLACK:
            raise ValueError(f"Cut element fractions sum to {total}, exceeding 1.0: {resolved!r}")

    for el in required_elements:
        if el not in resolved:
            raise ValueError(f"Cut row missing element fraction for {el!r}: {cut!r}")

    return resolved


def _cut_element_wt_frac(cut: Mapping[str, Any], element: str) -> float:
    el = _require_non_empty_str(element, "element").upper()
    return _extract_cut_element_fractions(cut, required_elements=(el,))[el]


def reconcile_crude_inlet_vs_cuts(
    *,
    inlet_mass_kg: float,
    bulk_element_wt_frac: Mapping[str, float],
    cut_rows: Sequence[Mapping[str, Any]],
    loss_mass_kg: float = 0.0,
    loss_element_wt_frac: Mapping[str, float] | None = None,
    mass_tol_frac: float = 1e-6,
    sulfur_tol_wt_frac: float = 1e-6,
    element_tol_wt_frac: float = 1e-6,
) -> dict[str, Any]:
    """Reconcile frozen measured bulk crude inlet mass and elements against cuts plus losses."""
    inlet = _require_non_bool_number(inlet_mass_kg, "inlet_mass_kg")
    loss = _require_non_bool_number(loss_mass_kg, "loss_mass_kg")
    m_tol = _require_non_bool_number(mass_tol_frac, "mass_tol_frac")
    s_tol = _require_non_bool_number(sulfur_tol_wt_frac, "sulfur_tol_wt_frac")
    e_tol = _require_non_bool_number(element_tol_wt_frac, "element_tol_wt_frac")
    if inlet <= 0.0:
        raise ValueError(f"inlet_mass_kg must be positive, got {inlet}")
    if loss < 0.0:
        raise ValueError(f"loss_mass_kg must be non-negative, got {loss}")
    if m_tol < 0.0 or s_tol < 0.0 or e_tol < 0.0:
        raise ValueError("Tolerances must be non-negative")
    if not isinstance(bulk_element_wt_frac, Mapping) or not bulk_element_wt_frac:
        raise ValueError("bulk_element_wt_frac must be a non-empty mapping")
    if isinstance(cut_rows, (str, bytes, bytearray, Mapping)) or not isinstance(cut_rows, Sequence) or not cut_rows:
        raise ValueError("cut_rows must be a non-empty sequence of mappings")

    bulk_fracs = _normalize_element_map(
        bulk_element_wt_frac,
        "bulk_element_wt_frac",
        check_unit_sum=True,
    )
    loss_fracs = (
        {}
        if loss_element_wt_frac is None
        else _normalize_element_map(
            loss_element_wt_frac,
            "loss_element_wt_frac",
            check_unit_sum=True,
        )
    )

    required_els = tuple(bulk_fracs.keys())
    cut_masses: list[float] = []
    cut_els: list[dict[str, float]] = []
    for idx, row in enumerate(cut_rows):
        if not isinstance(row, Mapping):
            raise ValueError(f"cut_rows[{idx}] must be a mapping")
        cut_masses.append(_cut_mass_kg(row, inlet))
        cut_els.append(_extract_cut_element_fractions(row, required_elements=required_els))

    cuts_total_kg = _safe_fsum(cut_masses, "cuts_total_kg")
    total_out_kg = _require_finite_result(cuts_total_kg + loss, "total_out_kg")
    mass_residual_kg = _require_finite_result(total_out_kg - inlet, "mass_residual_kg")
    mass_tol_kg = _require_finite_result(m_tol * inlet, "mass_tol_kg")

    discrepancy_reasons: list[str] = []
    if abs(mass_residual_kg) > mass_tol_kg:
        discrepancy_reasons.append(
            f"mass_residual_kg={mass_residual_kg:.6f} exceeds tol={mass_tol_kg:.6f}"
        )

    bulk_el_kg: dict[str, float] = {}
    cuts_el_kg: dict[str, float] = {}
    loss_el_kg: dict[str, float] = {}
    el_residuals_kg: dict[str, float] = {}
    el_delta_wt_frac: dict[str, float] = {}

    for el, b_frac in bulk_fracs.items():
        b_kg = _require_finite_result(inlet * b_frac, f"bulk_element_kg[{el!r}]")
        c_terms = [
            _require_finite_result(m * els[el], f"cut_element_kg[{el!r}]")
            for m, els in zip(cut_masses, cut_els)
        ]
        c_kg = _safe_fsum(c_terms, f"cuts_element_kg[{el!r}]")
        l_frac = loss_fracs.get(el, 0.0)
        l_kg = _require_finite_result(loss * l_frac, f"loss_element_kg[{el!r}]")
        out_el_kg = _require_finite_result(c_kg + l_kg, f"out_element_kg[{el!r}]")
        res_kg = _require_finite_result(out_el_kg - b_kg, f"element_residuals_kg[{el!r}]")
        out_frac = _require_finite_result(out_el_kg / inlet, f"out_element_wt_frac[{el!r}]")
        delta_frac = _require_finite_result(out_frac - b_frac, f"element_delta_wt_frac[{el!r}]")

        bulk_el_kg[el] = b_kg
        cuts_el_kg[el] = c_kg
        loss_el_kg[el] = l_kg
        el_residuals_kg[el] = res_kg
        el_delta_wt_frac[el] = delta_frac

        tol = s_tol if el == "S" else e_tol
        if abs(delta_frac) > tol:
            discrepancy_reasons.append(
                f"{el}_delta_wt_frac={delta_frac:.8f} exceeds tol={tol:.8f}"
            )

    reconciled = len(discrepancy_reasons) == 0
    return {
        "reconciled": reconciled,
        "bulk_vs_cuts_discrepancy": not reconciled,
        "inlet_mass_kg": inlet,
        "cuts_mass_kg": cuts_total_kg,
        "loss_mass_kg": loss,
        "mass_residual_kg": mass_residual_kg,
        "sulfur_residual_kg": el_residuals_kg.get("S"),
        "sulfur_delta_wt_frac": el_delta_wt_frac.get("S"),
        "bulk_element_kg": bulk_el_kg,
        "cuts_element_kg": cuts_el_kg,
        "loss_element_kg": loss_el_kg,
        "element_residuals_kg": el_residuals_kg,
        "element_delta_wt_frac": el_delta_wt_frac,
        "discrepancy_reasons": tuple(discrepancy_reasons),
    }


def assert_no_holdout_in_calibration(
    assays: Sequence[FrozenCrudeAssaySnapshot | Mapping[str, Any] | str],
    holdout_ids: Collection[str],
) -> None:
    """Reject any calibration set containing a holdout assay ID or non-CALIBRATION split_role."""
    if isinstance(holdout_ids, (str, bytes, bytearray, Mapping)) or not isinstance(
        holdout_ids, Collection
    ):
        raise ValueError("holdout_ids must be a collection of assay ID strings, not str/bytes/Mapping")
    if isinstance(assays, (str, bytes, bytearray, Mapping)) or not isinstance(assays, Sequence):
        raise ValueError("assays must be a sequence of snapshots, mappings, or ID strings, not str/bytes/Mapping")

    blocked = {_require_non_empty_str(hid, "holdout_id").casefold() for hid in holdout_ids}
    offenders: list[str] = []
    for item in assays:
        if isinstance(item, FrozenCrudeAssaySnapshot):
            aid = _require_non_empty_str(item.assay_id, "assay_id")
            role = _require_non_empty_str(item.split_role, "split_role").upper()
        elif isinstance(item, Mapping):
            aid = _require_non_empty_str(item.get("assay_id"), "assay_id")
            if "split_role" in item:
                raw_role = item["split_role"]
                if not isinstance(raw_role, str):
                    raise ValueError(
                        f"split_role must be the string 'CALIBRATION', got {raw_role!r}"
                    )
                role = raw_role.strip().upper()
            else:
                role = "CALIBRATION"
        elif isinstance(item, str):
            aid = _require_non_empty_str(item, "assay_id")
            role = "CALIBRATION"
        else:
            raise ValueError(f"Unsupported assay entry type: {type(item).__name__}")

        if aid.casefold() in blocked or role != "CALIBRATION":
            offenders.append(f"{aid} (split_role={role!r})")
    if offenders:
        raise ValueError(f"Holdout or non-calibration assay(s) forbidden in calibration set: {sorted(set(offenders))}")


def classify_missing_token(raw: Any) -> str:
    """Classify an assay cell token without discarding reporting-limit or missingness semantics."""
    if raw is None:
        return "MISSING_EMPTY"
    if isinstance(raw, bool):
        raise ValueError(f"Boolean is not a valid assay value token: {raw!r}")
    if isinstance(raw, (int, float)):
        _require_non_bool_number(raw, "assay token")
        return "PRESENT_NUMERIC"
    if not isinstance(raw, str):
        raise ValueError(f"Unsupported assay value token type: {type(raw).__name__}")
    token = raw.strip()
    if token == "":
        return "MISSING_EMPTY"
    if token == "-":
        return "NOT_REPORTED_DASH"
    if token.upper() == "N/A":
        return "NOT_AVAILABLE"
    below = _BELOW_LIMIT_RE.match(token)
    if below:
        try:
            limit_val = float(below.group(1))
        except OverflowError as exc:
            raise ValueError(f"Non-finite reporting limit token: {raw!r}") from exc
        if not math.isfinite(limit_val):
            raise ValueError(f"Non-finite reporting limit token: {raw!r}")
        return "BELOW_REPORTING_LIMIT"
    try:
        parsed = float(token)
    except ValueError as exc:
        raise ValueError(f"Unrecognized assay value token: {raw!r}") from exc
    if not math.isfinite(parsed):
        raise ValueError(f"Non-finite numeric assay token: {raw!r}")
    return "PRESENT_NUMERIC"


def _parse_reporting_limit(raw: Any) -> float | None:
    if not isinstance(raw, str):
        return None
    match = _BELOW_LIMIT_RE.match(raw.strip())
    if not match:
        return None
    try:
        val = float(match.group(1))
    except OverflowError:
        return None
    return val if math.isfinite(val) else None


def compute_weighted_coverage_pct(total_yield: float, covered_yield: float) -> float:
    """Compute yield-weighted coverage percentage bounded in [0, 100]."""
    total = _require_non_bool_number(total_yield, "total_yield")
    covered = _require_non_bool_number(covered_yield, "covered_yield")
    if total <= 0.0:
        raise ValueError(f"total_yield must be positive, got {total}")
    if covered < 0.0 or covered > total:
        raise ValueError(f"covered_yield ({covered}) must lie in [0, total_yield ({total})]")
    return (covered / total) * 100.0


def build_d03_coverage_and_missingness(
    cuts: Sequence[Mapping[str, Any]],
    *,
    raw_tokens: Mapping[tuple[str, str], Any] | Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute D03 S/N/H yield-weighted coverage percentages and explicit missingness records."""
    if isinstance(cuts, (str, bytes, bytearray, Mapping)) or not isinstance(cuts, Sequence) or not cuts:
        raise ValueError("cuts must be a non-empty sequence of mappings")

    yields: list[float] = []
    labels: list[str] = []
    seen_labels: set[str] = set()
    for idx, cut in enumerate(cuts):
        if not isinstance(cut, Mapping):
            raise ValueError(f"cuts[{idx}] must be a mapping")
        lbl = _require_non_empty_str(cut.get("cut_label"), f"cuts[{idx}].cut_label")
        if lbl in seen_labels:
            raise ValueError(f"Duplicate cut_label in cuts: {lbl!r}")
        seen_labels.add(lbl)
        y = _require_non_bool_number(cut.get("yield_wt_pct"), f"cuts[{lbl!r}].yield_wt_pct")
        if y < 0.0:
            raise ValueError(f"cuts[{lbl!r}].yield_wt_pct must be non-negative, got {y}")
        labels.append(lbl)
        yields.append(y)

    total_yield = _safe_fsum(yields, "total_yield")
    if total_yield <= 0.0:
        raise ValueError(f"Total cut yield must be positive, got {total_yield}")

    def _lookup_raw(cut_label: str, prop: str) -> Any:
        if not raw_tokens:
            return None
        if (cut_label, prop) in raw_tokens:
            return raw_tokens[(cut_label, prop)]  # type: ignore[index]
        nested = raw_tokens.get(cut_label)  # type: ignore[arg-type]
        if isinstance(nested, Mapping) and prop in nested:
            return nested[prop]
        return None

    coverage_wt_pct: dict[str, float] = {}
    missingness_records: list[dict[str, Any]] = []
    for prop in D03_CUT_PROPERTIES:
        lo, hi = _D03_PROPERTY_BOUNDS[prop]
        covered_yields: list[float] = []
        for lbl, y, cut in zip(labels, yields, cuts):
            val = cut.get(prop)
            if val is not None:
                num = _require_non_bool_number(val, f"cuts[{lbl!r}].{prop}")
                if num < lo or num > hi:
                    raise ValueError(
                        f"cuts[{lbl!r}].{prop}={num} outside physical range [{lo}, {hi}]"
                    )
                covered_yields.append(y)
            else:
                raw_tok = _lookup_raw(lbl, prop)
                kind = classify_missing_token(raw_tok)
                if kind == "PRESENT_NUMERIC":
                    raise ValueError(
                        f"cuts[{lbl!r}].{prop} is None but raw token {raw_tok!r} is numeric"
                    )
                missingness_records.append(
                    {
                        "cut_label": lbl,
                        "property": prop,
                        "raw_token": raw_tok,
                        "classification": kind,
                        "reporting_limit": _parse_reporting_limit(raw_tok),
                        "yield_wt_pct": y,
                    }
                )
        covered_yield = _safe_fsum(covered_yields, f"covered_yield[{prop!r}]")
        coverage_wt_pct[prop] = compute_weighted_coverage_pct(total_yield, covered_yield)

    return {
        "total_yield_wt_pct": total_yield,
        "coverage_wt_pct": coverage_wt_pct,
        "missingness_records": missingness_records,
    }
