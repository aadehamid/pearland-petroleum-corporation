"""Independent crude inlet mass and elemental reconciliation (PPC issue #136 / J15).

Pure-Python standard-library module so CrossHair symbolic checks can import it directly.
Separates immutable bulk assay snapshots from cut-level calculations, tracks element
conservation across donor transfers, enforces holdout exclusion from calibration, and
preserves D03 reporting-limit and missingness metadata.
"""
from __future__ import annotations

from dataclasses import dataclass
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
D03_CUT_PROPERTIES: tuple[str, ...] = ("sulphur_wt_pct", "nitrogen_ppm", "hydrogen_wt_pct")

_BELOW_LIMIT_RE = re.compile(r"^<\s*([0-9]+(?:\.[0-9]+)?)$")
_ENDPOINT_RANKS: dict[str, tuple[int, float]] = {
    "IBP": (0, 0.0),
    "C4": (1, 0.0),
    "C5": (2, 0.0),
    "FBP": (4, 0.0),
}
_WATER_DENSITY_KG_M3 = 1000.0


def _require_non_bool_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite real number, got {value!r}")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return out


def _require_non_empty_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string, got {value!r}")
    return value.strip()


def _parse_cut_endpoint(raw: Any) -> tuple[int, float]:
    if isinstance(raw, bool):
        raise ValueError(f"Cut endpoint cannot be bool: {raw!r}")
    if isinstance(raw, (int, float)):
        num = float(raw)
        if not math.isfinite(num):
            raise ValueError(f"Cut endpoint must be finite: {raw!r}")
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


def _freeze_mapping(mapping: Mapping[str, Any]) -> Mapping[str, Any]:
    return MappingProxyType({str(k): v for k, v in mapping.items()})


def _freeze_json_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({str(k): _freeze_json_value(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_json_value(v) for v in value)
    return value


def _thaw_for_digest(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _thaw_for_digest(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_thaw_for_digest(v) for v in value]
    return value


def _canonical_sha256(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(_thaw_for_digest(payload), sort_keys=True, separators=(",", ":")).encode("utf-8")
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
    if not native_intervals:
        raise ValueError("native_intervals must be non-empty")
    seen_labels: set[str] = set()
    parsed: list[tuple[tuple[int, float], tuple[int, float], str, str, str]] = []
    for item in native_intervals:
        if len(item) != 3:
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
    clean_id = _require_non_empty_str(assay_id, "assay_id")
    clean_ver = _require_non_empty_str(assay_version, "assay_version")
    clean_role = _require_non_empty_str(split_role, "split_role").upper()
    if clean_role not in VALID_SPLIT_ROLES:
        raise ValueError(f"split_role must be one of {sorted(VALID_SPLIT_ROLES)}, got {split_role!r}")
    if mass_basis != REQUIRED_MASS_BASIS:
        raise ValueError(f"mass_basis must be {REQUIRED_MASS_BASIS!r}, got {mass_basis!r}")
    if not isinstance(bulk_measured, Mapping) or not bulk_measured:
        raise ValueError("bulk_measured must be a non-empty mapping")

    frozen_bulk: dict[str, float] = {}
    for k, v in bulk_measured.items():
        key = _require_non_empty_str(k, "bulk_measured key")
        frozen_bulk[key] = _require_non_bool_number(v, f"bulk_measured[{key!r}]")

    frozen_intervals = _validate_non_overlapping_intervals(native_intervals)

    if not cut_rows:
        raise ValueError("cut_rows must be non-empty")
    frozen_cuts: list[Mapping[str, Any]] = []
    cut_labels: set[str] = set()
    for idx, row in enumerate(cut_rows):
        if not isinstance(row, Mapping):
            raise ValueError(f"cut_rows[{idx}] must be a mapping")
        lbl = _require_non_empty_str(row.get("cut_label"), f"cut_rows[{idx}].cut_label")
        if lbl in cut_labels:
            raise ValueError(f"Duplicate cut row label: {lbl!r}")
        cut_labels.add(lbl)
        copied: dict[str, Any] = {}
        for rk, rv in row.items():
            if rv is None or isinstance(rv, str):
                copied[str(rk)] = rv
            else:
                copied[str(rk)] = _require_non_bool_number(rv, f"cut_rows[{lbl!r}][{rk!r}]")
        frozen_cuts.append(_freeze_mapping(copied))

    interval_labels = {item[0] for item in frozen_intervals}
    if cut_labels != interval_labels:
        raise ValueError(
            f"cut_rows labels ({sorted(cut_labels)}) must match native_intervals ({sorted(interval_labels)})"
        )

    if not isinstance(field_provenance, Mapping) or not field_provenance:
        raise ValueError("field_provenance must be a non-empty mapping")
    frozen_prov = _freeze_mapping(
        {str(k): _validate_provenance_label(str(k), v) for k, v in field_provenance.items()}
    )

    frozen_methods = _freeze_mapping(method_by_property or {})
    frozen_limits = _freeze_json_value(reporting_limits or {})
    frozen_unc = _freeze_json_value(uncertainty or {})
    frozen_miss = tuple(_freeze_json_value(rec) for rec in (missingness_records or ()))
    frozen_cov_dict: dict[str, float] = {}
    for ck, cv in (coverage_wt_pct or {}).items():
        pct = _require_non_bool_number(cv, f"coverage_wt_pct[{ck!r}]")
        if pct < 0.0 or pct > 100.0:
            raise ValueError(f"coverage_wt_pct[{ck!r}]={pct} outside [0, 100]")
        frozen_cov_dict[str(ck)] = pct
    frozen_cov = _freeze_mapping(frozen_cov_dict)

    digest_payload = {
        "assay_id": clean_id,
        "assay_version": clean_ver,
        "split_role": clean_role,
        "mass_basis": REQUIRED_MASS_BASIS,
        "bulk_measured": frozen_bulk,
        "native_intervals": frozen_intervals,
        "cut_rows": tuple(frozen_cuts),
        "field_provenance": frozen_prov,
        "method_by_property": frozen_methods,
        "reporting_limits": frozen_limits,
        "uncertainty": frozen_unc,
        "sample_time_utc": sample_time_utc,
        "assay_time_utc": assay_time_utc,
        "issue_time_utc": issue_time_utc,
        "received_at_utc": received_at_utc,
        "custody": custody,
        "retest_reason": retest_reason,
        "missingness_records": frozen_miss,
        "coverage_wt_pct": frozen_cov,
    }
    digest = _canonical_sha256(digest_payload)
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError(f"Snapshot SHA-256 mismatch: expected {expected_sha256}, computed {digest}")

    return FrozenCrudeAssaySnapshot(
        assay_id=clean_id,
        assay_version=clean_ver,
        content_sha256=digest,
        split_role=clean_role,
        mass_basis=REQUIRED_MASS_BASIS,
        bulk_measured=_freeze_mapping(frozen_bulk),
        native_intervals=frozen_intervals,
        cut_rows=tuple(frozen_cuts),
        field_provenance=frozen_prov,
        method_by_property=frozen_methods,
        reporting_limits=frozen_limits,
        uncertainty=frozen_unc,
        sample_time_utc=sample_time_utc,
        assay_time_utc=assay_time_utc,
        issue_time_utc=issue_time_utc,
        received_at_utc=received_at_utc,
        custody=custody,
        retest_reason=retest_reason,
        missingness_records=frozen_miss,
        coverage_wt_pct=frozen_cov,
    )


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
    donor_sg: float | None = None,
    donor_inlet_limit_kg: float | None = None,
) -> dict[str, Any]:
    """Move mass and all present elements together from donor to receiver.

    `donor_inlet_limit_kg` bounds the outgoing transfer to the donor's actual inlet mass
    to prevent chained receive-then-over-export transfers.
    """
    mass = _require_non_bool_number(donor_mass_kg, "donor_mass_kg")
    xfer = _require_non_bool_number(transfer_kg, "transfer_kg")
    limit = mass if donor_inlet_limit_kg is None else _require_non_bool_number(
        donor_inlet_limit_kg, "donor_inlet_limit_kg"
    )
    validate_donor_transfer(mass, xfer)
    validate_donor_transfer(limit, xfer)

    if not isinstance(donor_elements, Mapping) or not donor_elements:
        raise ValueError("donor_elements must be a non-empty mapping")

    cleaned_elements: dict[str, float] = {}
    for el, val in donor_elements.items():
        el_key = _require_non_empty_str(el, "element").upper()
        el_mass = _require_non_bool_number(val, f"donor_elements[{el_key!r}]")
        if el_mass < 0.0:
            raise ValueError(f"donor_elements[{el_key!r}] must be non-negative, got {el_mass}")
        cleaned_elements[el_key] = el_mass

    element_sum = sum(cleaned_elements.values())
    if element_sum > mass + 1e-9 * max(1.0, mass):
        raise ValueError(
            f"Sum of donor element masses ({element_sum}) exceeds donor_mass_kg ({mass})"
        )

    frac = 0.0 if mass == 0.0 else xfer / mass
    transferred_elements: dict[str, float] = {}
    remaining_elements: dict[str, float] = {}
    for el_key, el_mass in cleaned_elements.items():
        moved = el_mass * frac
        transferred_elements[el_key] = moved
        remaining_elements[el_key] = el_mass - moved

    volume_m3: float | None = None
    if donor_sg is not None:
        sg = _require_non_bool_number(donor_sg, "donor_sg")
        if sg <= 0.0:
            raise ValueError(f"donor_sg must be positive, got {sg}")
        volume_m3 = xfer / (sg * _WATER_DENSITY_KG_M3)

    return {
        "transfer_kg": xfer,
        "transfer_frac": frac,
        "remaining_donor_mass_kg": mass - xfer,
        "donor_inlet_limit_kg": limit,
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
    if "mass_kg" in cut and cut["mass_kg"] is not None:
        m = _require_non_bool_number(cut["mass_kg"], "cut.mass_kg")
    elif "yield_wt_frac" in cut and cut["yield_wt_frac"] is not None:
        m = _require_non_bool_number(cut["yield_wt_frac"], "cut.yield_wt_frac") * inlet_mass_kg
    elif "yield_wt_pct" in cut and cut["yield_wt_pct"] is not None:
        m = (_require_non_bool_number(cut["yield_wt_pct"], "cut.yield_wt_pct") / 100.0) * inlet_mass_kg
    else:
        raise ValueError(f"Cut row missing mass_kg/yield_wt_frac/yield_wt_pct: {cut!r}")
    if m < 0.0:
        raise ValueError(f"Cut mass must be non-negative, got {m}")
    return m


def _cut_element_wt_frac(cut: Mapping[str, Any], element: str) -> float:
    elem_map = cut.get("element_wt_frac")
    if isinstance(elem_map, Mapping) and element in elem_map and elem_map[element] is not None:
        return _require_non_bool_number(elem_map[element], f"cut.element_wt_frac[{element!r}]")
    lower = element.lower()
    frac_key = f"{lower}_wt_frac"
    if frac_key in cut and cut[frac_key] is not None:
        return _require_non_bool_number(cut[frac_key], f"cut.{frac_key}")
    if element == "S":
        for pct_key in ("sulfur_wt_pct", "sulphur_wt_pct"):
            if pct_key in cut and cut[pct_key] is not None:
                return _require_non_bool_number(cut[pct_key], f"cut.{pct_key}") / 100.0
    if element == "N":
        for ppm_key in ("nitrogen_ppm", "n_ppmw"):
            if ppm_key in cut and cut[ppm_key] is not None:
                return _require_non_bool_number(cut[ppm_key], f"cut.{ppm_key}") / 1_000_000.0
    if element == "H" and "hydrogen_wt_pct" in cut and cut["hydrogen_wt_pct"] is not None:
        return _require_non_bool_number(cut["hydrogen_wt_pct"], "cut.hydrogen_wt_pct") / 100.0
    raise ValueError(f"Cut row missing element fraction for {element!r}: {cut!r}")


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
    if not cut_rows:
        raise ValueError("cut_rows must be non-empty")

    cut_masses = [_cut_mass_kg(row, inlet) for row in cut_rows]
    cuts_total_kg = sum(cut_masses)
    total_out_kg = cuts_total_kg + loss
    mass_residual_kg = total_out_kg - inlet
    discrepancy_reasons: list[str] = []
    if abs(mass_residual_kg) > m_tol * inlet:
        discrepancy_reasons.append(
            f"mass_residual_kg={mass_residual_kg:.6f} exceeds tol={m_tol * inlet:.6f}"
        )

    bulk_el_kg: dict[str, float] = {}
    cuts_el_kg: dict[str, float] = {}
    loss_el_kg: dict[str, float] = {}
    el_residuals_kg: dict[str, float] = {}
    el_delta_wt_frac: dict[str, float] = {}

    loss_fracs = {str(k).upper(): v for k, v in (loss_element_wt_frac or {}).items()}
    for raw_el, raw_frac in bulk_element_wt_frac.items():
        el = _require_non_empty_str(raw_el, "element").upper()
        b_frac = _require_non_bool_number(raw_frac, f"bulk_element_wt_frac[{el!r}]")
        if b_frac < 0.0 or b_frac > 1.0:
            raise ValueError(f"bulk_element_wt_frac[{el!r}] must lie in [0, 1], got {b_frac}")
        b_kg = inlet * b_frac
        c_kg = sum(m * _cut_element_wt_frac(row, el) for m, row in zip(cut_masses, cut_rows))
        l_frac = _require_non_bool_number(loss_fracs.get(el, 0.0), f"loss_element_wt_frac[{el!r}]")
        if l_frac < 0.0 or l_frac > 1.0:
            raise ValueError(f"loss_element_wt_frac[{el!r}] must lie in [0, 1], got {l_frac}")
        l_kg = loss * l_frac
        res_kg = (c_kg + l_kg) - b_kg
        out_frac = (c_kg + l_kg) / inlet
        delta_frac = out_frac - b_frac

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
    """Reject any calibration set that contains a holdout assay ID or HOLDOUT split_role."""
    blocked = {_require_non_empty_str(hid, "holdout_id") for hid in holdout_ids}
    offenders: list[str] = []
    for item in assays:
        if isinstance(item, FrozenCrudeAssaySnapshot):
            aid = item.assay_id
            role = item.split_role
        elif isinstance(item, Mapping):
            aid = _require_non_empty_str(item.get("assay_id"), "assay_id")
            role = str(item.get("split_role", "CALIBRATION")).strip().upper()
        else:
            aid = _require_non_empty_str(item, "assay_id")
            role = "CALIBRATION"
        if aid in blocked or role == "HOLDOUT":
            offenders.append(aid)
    if offenders:
        raise ValueError(f"Holdout assay(s) forbidden in calibration set: {sorted(set(offenders))}")


def classify_missing_token(raw: Any) -> str:
    """Classify an assay cell token without discarding reporting-limit or missingness semantics."""
    if raw is None:
        return "MISSING_EMPTY"
    if isinstance(raw, bool):
        raise ValueError(f"Boolean is not a valid assay value token: {raw!r}")
    if isinstance(raw, (int, float)):
        if not math.isfinite(float(raw)):
            raise ValueError(f"Non-finite numeric assay token: {raw!r}")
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
    if _BELOW_LIMIT_RE.match(token):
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
    val = float(match.group(1))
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
    if not cuts:
        raise ValueError("cuts must be non-empty")

    yields: list[float] = []
    labels: list[str] = []
    for idx, cut in enumerate(cuts):
        lbl = _require_non_empty_str(cut.get("cut_label"), f"cuts[{idx}].cut_label")
        y = _require_non_bool_number(cut.get("yield_wt_pct"), f"cuts[{lbl!r}].yield_wt_pct")
        if y < 0.0:
            raise ValueError(f"cuts[{lbl!r}].yield_wt_pct must be non-negative, got {y}")
        labels.append(lbl)
        yields.append(y)

    total_yield = sum(yields)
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
        covered_yield = 0.0
        for lbl, y, cut in zip(labels, yields, cuts):
            val = cut.get(prop)
            if val is not None:
                _require_non_bool_number(val, f"cuts[{lbl!r}].{prop}")
                covered_yield += y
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
        coverage_wt_pct[prop] = compute_weighted_coverage_pct(total_yield, covered_yield)

    return {
        "total_yield_wt_pct": total_yield,
        "coverage_wt_pct": coverage_wt_pct,
        "missingness_records": missingness_records,
    }
