#!/usr/bin/env python3
"""Conserved crude-switch outlet mixture, PO-19 labelled graph verifier (V16), and V21 flash gate (J23).

Companion module to `generators/wm3_plantwide_aging.py` (kept byte-identical because its SHA-256 is
pinned in `fixtures/golden/wm3_plantwide_validation_evidence.json` and AST-parsed by
`generators/unit5a_plant_spec.py`).

Pure-Python stdlib-only at module import time so CrossHair (ADR-0090) and standalone callers can
import contracts without pulling in `numpy`, `scipy`, `thermo`, or `openpyxl`. Runtime helpers
lazy-import `generators.wm3_plantwide_aging` and read golden fixtures read-only.
"""
from __future__ import annotations

from collections import deque
from dataclasses import asdict
from datetime import datetime
import json
import math
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_EQUINOR_VINTAGE_PATH = REPO_ROOT / "fixtures" / "golden" / "equinor_crude_assays_vintage.json"
DEFAULT_WM3_EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "wm3_plantwide_validation_evidence.json"

MAX_EXACT_INT: int = 1 << 53
# Locked registered C7/C8 limits (evaluations/wm3_acceptance_checks.py, evaluations/wm3_validation.py,
# generators/wm3_plantwide_aging.py TabulatedPengRobinsonThermo.__init__)
C7_MAX_REL_TOL: float = 1e-9
C7_MAX_SULFUR_STEP_WT_PCT_PER_MIN: float = 0.03
C7_MAX_API_STEP_PER_MIN: float = 0.15
C7_FINAL_SULFUR_TOL_WT_PCT: float = 0.02
C7_FINAL_API_TOL: float = 0.10
C8_MIN_GRID_DIM: int = 5
C8_ACCURACY_LIMITS: dict[str, float] = {
    "max_vf_abs_error": 0.05,
    "max_enthalpy_span_error": 0.01,
    "median_density_rel_error": 0.01,
    "p95_density_rel_error": 0.06,
    "max_density_rel_error_at_bubble_knee": 0.35,
}
VALID_PROVENANCE_CLASSES: frozenset[str] = frozenset(
    {"OBSERVED", "DERIVED", "ESTIMATED", "SYNTHETIC", "SCENARIO_ASSUMPTION"}
)
_STRICT_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$")


def _validate_strict_utc_iso(value: Any, name: str) -> str:
    if not isinstance(value, str) or not _STRICT_UTC_RE.match(value):
        raise ValueError(f"{name} must be a strict UTC ISO-8601 timestamp ending in Z, got {value!r}")
    iso_body = value[:-1] + "+00:00"
    try:
        datetime.fromisoformat(iso_body)
    except ValueError as exc:
        raise ValueError(f"{name} is not a valid calendar timestamp: {value!r}") from exc
    return value
ELEMENTS_CHSNO: tuple[str, ...] = ("mass", "C", "H", "S", "N", "O")
PO19_SWITCH_STATES: tuple[str, ...] = ("IDLE", "LINED_UP", "OVERLAP_OPEN", "COMPLETE", "ABORTED")
PO19_ACTIVE_SWITCH_STATES: frozenset[str] = frozenset({"LINED_UP", "OVERLAP_OPEN"})
PO19_TERMINAL_SWITCH_STATES: frozenset[str] = frozenset({"COMPLETE", "ABORTED"})
PO19_MAX_SWITCH_STEPS: int = 4
PO19_QUINT_MAX_STEPS: int = 12
PO19_BASELINE_COUNTS: dict[str, int] = {
    "states": 80,
    "transitions": 308,
    "refusals": 1292,
    "actions": 20,
    "max_depth": 11,
}

# Canonical labels for all 20 actions in `verification/quint/po19_tank_cert_and_crude_switch.qnt`
PO19_ACTION_LABELS: tuple[str, ...] = (
    "t1_start_receive",
    "t1_finish_receive",
    "t1_take_sample",
    "t1_assay_result(true)",
    "t1_assay_result(false)",
    "t2_start_receive",
    "t2_finish_receive",
    "t2_take_sample",
    "t2_assay_result(true)",
    "t2_assay_result(false)",
    "toggle_t1_dispatch(true)",
    "toggle_t1_dispatch(false)",
    "toggle_t2_dispatch(true)",
    "toggle_t2_dispatch(false)",
    "line_up_switch_1_to_2",
    "line_up_switch_2_to_1",
    "switch_equalize_hold",
    "open_incoming_overlap",
    "complete_switch",
    "abort_switch",
)

# Canonical 7-cut CDU names matching `generators.equinor_assay_ingest.CDU_CUT_MAP`
CDU_CUT_NAMES: tuple[str, ...] = (
    "LPG",
    "LSR",
    "HEAVY_NAPHTHA",
    "KEROSENE",
    "AGO",
    "VGO",
    "VACUUM_RESIDUE",
)

EXACT_MISSINGNESS_TOKENS: frozenset[str] = frozenset({"-", "N/A", "n/a", ""})


class OutletMixtureMismatchError(ValueError):
    """Raised fail-closed when downstream consumers disagree on the conserved outlet mixture."""

    def __init__(self, message: str, *, mismatches: list[dict[str, Any]] | None = None) -> None:
        super().__init__(message)
        self.mismatches = list(mismatches or [])


# ---------------------------------------------------------------------------
# 1. Strict finite-real validation helpers (pure Python, ADR-0090)
# ---------------------------------------------------------------------------


def require_finite_real(value: Any, name: str = "value") -> float:
    """Validate and return a finite float; reject bool, non-numeric, NaN, Inf, and |int| > 2^53."""
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a real number, not bool")
    if isinstance(value, int):
        if abs(value) > MAX_EXACT_INT:
            raise ValueError(f"{name} integer magnitude exceeds 2^53 exact float range: {value}")
        f = float(value)
    elif isinstance(value, float):
        f = value
    else:
        raise ValueError(f"{name} must be int or float, got {type(value).__name__}")
    if not math.isfinite(f):
        raise ValueError(f"{name} must be finite")
    return f


def require_unit_fraction(value: Any, name: str = "fraction") -> float:
    """Validate a finite real fraction strictly within [0.0, 1.0]."""
    f = require_finite_real(value, name)
    if f < 0.0 or f > 1.0:
        raise ValueError(f"{name} must be in [0.0, 1.0]")
    return f


def require_positive_real(value: Any, name: str = "value") -> float:
    """Validate a finite real value strictly greater than 0.0."""
    f = require_finite_real(value, name)
    if f <= 0.0:
        raise ValueError(f"{name} must be > 0.0")
    return f


def require_exact_int(value: Any, name: str = "value") -> int:
    """Validate an exact integer (rejecting bool and floats)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be int (not bool), got {type(value).__name__}")
    return value


# ---------------------------------------------------------------------------
# 2. Analytical CSTR outlet mixture step & conserved blend helpers
# ---------------------------------------------------------------------------


def cstr_outlet_fraction_step(
    f_to_prev: float,
    alpha: float,
    *,
    dt_min: float = 1.0,
    tau_min: float = 45.0,
) -> float:
    """Compute step-averaged outlet incoming-assay fraction over one CSTR step.

    For a well-mixed header with residence time `tau_min` and constant feed fraction `alpha` over
    `dt_min`:
        f_to_out = alpha + (f_to_prev - alpha) * ((1 - exp(-dt_min / tau_min)) / (dt_min / tau_min))

    Equivalently, a convex combination `(1 - r) * alpha + r * f_to_prev` with `r in (0, 1)`.
    """
    f_prev = require_unit_fraction(f_to_prev, "f_to_prev")
    a = require_unit_fraction(alpha, "alpha")
    dt = require_positive_real(dt_min, "dt_min")
    tau = require_positive_real(tau_min, "tau_min")
    x = dt / tau
    # Use -expm1(-x)/x for precision at small x; clamp to (0, 1) against sub-ulp rounding
    r = 1.0 if x < 1e-15 else min(1.0, max(0.0, -math.expm1(-x) / x))
    val = a + r * (f_prev - a)
    lo = min(f_prev, a)
    hi = max(f_prev, a)
    return min(hi, max(lo, val))


def _cstr_outlet_integral_mass(m_prev: float, m_eq: float, x: float) -> float:
    """Exact non-negative CSTR outlet mass integral over dt (x = dt / tau) without cancellation."""
    if x < 1e-6:
        # Taylor series for x - (1 - exp(-x)) and (1 - exp(-x)); omitted O(x^6) < 1e-36
        x2 = x * x
        x_minus_omd = x2 * (0.5 + x * (-1.0 / 6.0 + x * (1.0 / 24.0 + x * (-1.0 / 120.0 + x / 720.0))))
        omd = x * (1.0 + x * (-0.5 + x * (1.0 / 6.0 + x * (-1.0 / 24.0 + x * (1.0 / 120.0 - x / 720.0)))))
    else:
        omd = -math.expm1(-x)
        x_minus_omd = max(0.0, x - omd)
    return m_eq * x_minus_omd + m_prev * omd


def cstr_outlet_step_fractions(
    m_from_kg: float,
    m_to_kg: float,
    m_dot_kg_per_min: float,
    holdup_mass_kg: float,
    alpha: float,
    *,
    dt_min: float = 1.0,
) -> dict[str, float]:
    """Advance per-assay header mass inventory analytically and return conserved outlet fractions."""
    mf = require_finite_real(m_from_kg, "m_from_kg")
    mt = require_finite_real(m_to_kg, "m_to_kg")
    mdot = require_positive_real(m_dot_kg_per_min, "m_dot_kg_per_min")
    holdup = require_positive_real(holdup_mass_kg, "holdup_mass_kg")
    a = require_unit_fraction(alpha, "alpha")
    dt = require_positive_real(dt_min, "dt_min")
    if mf < 0.0 or mt < 0.0:
        raise ValueError(f"Per-assay header masses must be non-negative: from={mf}, to={mt}")
    m_sum = mf + mt
    if abs(m_sum - holdup) > 1e-6 * holdup:
        raise ValueError(f"Header per-assay mass sum ({m_sum}) disagrees with holdup_mass_kg ({holdup})")

    tau_min = holdup / mdot
    if not math.isfinite(tau_min) or tau_min <= 0.0:
        raise ValueError("Computed CSTR residence time tau_min must be finite and > 0.0")
    x = dt / tau_min
    if not math.isfinite(x) or x < 0.0:
        raise ValueError("Computed CSTR step ratio dt/tau_min must be finite and >= 0.0")
    in_from_kg = mdot * dt * (1.0 - a)
    in_to_kg = mdot * dt * a
    if x == 0.0:
        # Exact x -> 0+ physical limit when dt / tau underflows to 0.0: outlet fraction equals header holdup fraction.
        f_from_hdr = mf / m_sum
        f_to_hdr = mt / m_sum
        out_total = mdot * dt
        out_from_kg = out_total * f_from_hdr
        out_to_kg = out_total * f_to_hdr
        m_from_next = max(0.0, mf + (in_from_kg - out_from_kg))
        m_to_next = max(0.0, mt + (in_to_kg - out_to_kg))
    else:
        one_minus_decay = -math.expm1(-x)
        eq_from_kg = holdup * (1.0 - a)
        eq_to_kg = holdup * a
        dm_from = (eq_from_kg - mf) * one_minus_decay
        dm_to = (eq_to_kg - mt) * one_minus_decay
        out_from_kg = _cstr_outlet_integral_mass(mf, eq_from_kg, x)
        out_to_kg = _cstr_outlet_integral_mass(mt, eq_to_kg, x)
        m_from_next = max(0.0, mf + dm_from)
        m_to_next = max(0.0, mt + dm_to)

    for nm, val in (
        ("in_from_kg", in_from_kg),
        ("in_to_kg", in_to_kg),
        ("out_from_kg", out_from_kg),
        ("out_to_kg", out_to_kg),
        ("m_from_next", m_from_next),
        ("m_to_next", m_to_next),
    ):
        if not math.isfinite(val):
            raise ValueError(f"Non-finite CSTR mass quantity: {nm}")
    if out_from_kg < 0.0 or out_to_kg < 0.0:
        raise ValueError(f"Negative CSTR outlet mass: from={out_from_kg}, to={out_to_kg}")

    out_total_kg = out_from_kg + out_to_kg
    if not math.isfinite(out_total_kg) or out_total_kg <= 0.0:
        raise ValueError("CSTR outlet mass must be finite and > 0.0")
    f_to_out = out_to_kg / out_total_kg
    f_from_out = out_from_kg / out_total_kg
    if not (math.isfinite(f_to_out) and math.isfinite(f_from_out)):
        raise ValueError("Computed outlet fractions must be finite")
    # Guard tiny float overshoot only at machine-epsilon scale
    if f_to_out < -1e-15 or f_to_out > 1.0 + 1e-15:
        raise ValueError("Computed f_to_out fraction out of bounds")
    if f_from_out < -1e-15 or f_from_out > 1.0 + 1e-15:
        raise ValueError("Computed f_from_out fraction out of bounds")
    f_to_out = min(1.0, max(0.0, f_to_out))
    f_from_out = min(1.0, max(0.0, f_from_out))

    m_next_total = m_from_next + m_to_next
    if not math.isfinite(m_next_total) or m_next_total <= 0.0:
        raise ValueError("Next header mass must be finite and > 0.0")
    f_to_holdup_end = m_to_next / m_next_total
    if not math.isfinite(f_to_holdup_end):
        raise ValueError("Computed end-of-step holdup fraction must be finite")

    return {
        "in_from_kg": in_from_kg,
        "in_to_kg": in_to_kg,
        "out_from_kg": out_from_kg,
        "out_to_kg": out_to_kg,
        "out_total_kg": out_total_kg,
        "m_from_next_kg": m_from_next,
        "m_to_next_kg": m_to_next,
        "f_from_out": f_from_out,
        "f_to_out": f_to_out,
        "f_to_holdup_end": f_to_holdup_end,
        "tau_min": tau_min,
        "schedule_alpha": a,
    }


def blend_cut_yields(
    from_yields: Sequence[float],
    to_yields: Sequence[float],
    f_to_out: float,
) -> tuple[float, ...]:
    """Blend two normalized cut-yield vectors using the exact conserved outlet fraction."""
    f = require_unit_fraction(f_to_out, "f_to_out")
    if (
        isinstance(from_yields, (str, bytes, bytearray, memoryview, Mapping))
        or isinstance(to_yields, (str, bytes, bytearray, memoryview, Mapping))
        or not isinstance(from_yields, Sequence)
        or not isinstance(to_yields, Sequence)
    ):
        raise ValueError("from_yields and to_yields must be non-byte sequences")
    if len(from_yields) != len(to_yields) or not from_yields:
        raise ValueError("from_yields and to_yields must be equal-length non-empty sequences")
    ys0 = [require_unit_fraction(y, f"from_yields[{i}]") for i, y in enumerate(from_yields)]
    ys1 = [require_unit_fraction(y, f"to_yields[{i}]") for i, y in enumerate(to_yields)]
    if abs(sum(ys0) - 1.0) > 1e-9:
        raise ValueError(f"from_yields must sum to 1.0, got {sum(ys0)}")
    if abs(sum(ys1) - 1.0) > 1e-9:
        raise ValueError(f"to_yields must sum to 1.0, got {sum(ys1)}")
    one_minus_f = 1.0 - f
    blended = tuple(one_minus_f * y0 + f * y1 for y0, y1 in zip(ys0, ys1))
    return blended


# ---------------------------------------------------------------------------
# 3. D03 assay metadata & explicit missingness preservation
# ---------------------------------------------------------------------------


def is_missingness_token(raw_value: Any) -> bool:
    """Return True for explicit assay missingness or detection-limit tokens."""
    if raw_value is None:
        return True
    if not isinstance(raw_value, str):
        return False
    token = raw_value.strip()
    if token in EXACT_MISSINGNESS_TOKENS:
        return True
    if token.startswith("<"):
        rest = token[1:].strip()
        if not rest:
            return True
        if rest.lower() == "limit":
            return True
        try:
            return math.isfinite(float(rest))
        except ValueError:
            return False
    return False


def build_d03_assay_record(
    raw_assay_entry: Mapping[str, Any],
    *,
    assay_revision: int = 1,
    received_at_utc: str,
    received_at_provenance_class: str = "SCENARIO_ASSUMPTION",
    custody: str,
    retest_reason: str | None = None,
    raw_missing_tokens: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Attach D03 native boiling intervals, coverage, limits, uncertainty, and missingness."""
    rev = require_exact_int(assay_revision, "assay_revision")
    if rev < 1:
        raise ValueError(f"assay_revision must be >= 1, got {rev}")
    _validate_strict_utc_iso(received_at_utc, "received_at_utc")
    if received_at_provenance_class not in VALID_PROVENANCE_CLASSES:
        raise ValueError(
            f"received_at_provenance_class must be one of {sorted(VALID_PROVENANCE_CLASSES)}, "
            f"got {received_at_provenance_class!r}"
        )
    if not isinstance(custody, str) or not custody.strip():
        raise ValueError("custody must be a non-empty string")
    raw_prov = raw_assay_entry.get("provenance_class")
    if not isinstance(raw_prov, str) or raw_prov not in VALID_PROVENANCE_CLASSES:
        raise ValueError(
            f"raw_assay_entry['provenance_class'] is required and must be one of "
            f"{sorted(VALID_PROVENANCE_CLASSES)}, got {raw_prov!r}"
        )

    cuts = list(raw_assay_entry.get("observed_tbp_cuts") or [])
    native_intervals: list[dict[str, Any]] = []
    s_obs = 0
    n_obs = 0
    h_obs = 0
    missingness_records: list[dict[str, Any]] = []
    reporting_limits: dict[str, str] = {}

    for cut in cuts:
        lbl = str(cut.get("cut_label", ""))
        s_val = cut.get("sulphur_wt_pct")
        n_val = cut.get("nitrogen_ppm")
        h_val = cut.get("hydrogen_wt_pct")
        if s_val is not None:
            s_obs += 1
        else:
            missingness_records.append(
                {
                    "field": f"observed_tbp_cuts.{lbl}.sulphur_wt_pct",
                    "raw_token": "",
                    "reason": "unreported in Equinor Summary cut table",
                    "status": "MISSING_NOT_ZERO",
                }
            )
        if n_val is not None:
            n_obs += 1
        else:
            missingness_records.append(
                {
                    "field": f"observed_tbp_cuts.{lbl}.nitrogen_ppm",
                    "raw_token": "",
                    "reason": "unreported in Equinor Summary cut table",
                    "status": "MISSING_NOT_ZERO",
                }
            )
        if h_val is not None:
            h_obs += 1
        else:
            if lbl == "IBP-C4":
                reason = "light ends C1-C4 derived from molecular composition"
                status = "DERIVED_OR_ESTIMATED"
            elif lbl == "550-FBP":
                reason = "vacuum residue 550-FBP hydrogen estimated from observed VGO H vs density"
                status = "DERIVED_OR_ESTIMATED"
            else:
                reason = "unreported in Equinor Summary cut table"
                status = "MISSING_NOT_ZERO"
            missingness_records.append(
                {
                    "field": f"observed_tbp_cuts.{lbl}.hydrogen_wt_pct",
                    "raw_token": "",
                    "reason": reason,
                    "status": status,
                }
            )
        native_intervals.append(
            {
                "cut_label": lbl,
                "start_c": str(cut.get("start_c", "")),
                "end_c": str(cut.get("end_c", "")),
                "yield_wt_pct": cut.get("yield_wt_pct"),
                "density_15c_g_cc": cut.get("density_15c_g_cc"),
                "api_gravity": cut.get("api_gravity"),
                "uopk": cut.get("uopk"),
                "sulphur_wt_pct": s_val,
                "nitrogen_ppm": n_val,
                "hydrogen_wt_pct": h_val,
            }
        )

    obs_props = dict(raw_assay_entry.get("observed_properties") or {})
    field_prov = dict(raw_assay_entry.get("field_provenance") or {})
    if obs_props.get("total_acid_number_mg_koh_g") is None:
        o_prov = str(field_prov.get("o_wt_frac", ""))
        raw_tan_token = ""
        if "reported as '-'" in o_prov:
            raw_tan_token = "-"
        elif "unreported (" in o_prov:
            start = o_prov.find("unreported (") + len("unreported (")
            end = o_prov.find(")", start)
            if end > start:
                extracted = o_prov[start:end].strip().strip("'\"")
                if is_missingness_token(extracted):
                    raw_tan_token = extracted
        tan_status = "BELOW_LIMIT" if raw_tan_token.strip().startswith("<") else "MISSING_NOT_ZERO"
        reporting_limits["total_acid_number_mg_koh_g"] = raw_tan_token
        missingness_records.append(
            {
                "field": "observed_properties.total_acid_number_mg_koh_g",
                "raw_token": raw_tan_token,
                "reason": o_prov or "TAN unreported in Equinor Summary",
                "status": tan_status,
            }
        )

    if raw_missing_tokens:
        for field_name, token_raw in sorted(raw_missing_tokens.items()):
            token_str = "" if token_raw is None else str(token_raw)
            if is_missingness_token(token_str):
                reporting_limits[field_name] = token_str
                missingness_records.append(
                    {
                        "field": field_name,
                        "raw_token": token_str,
                        "reason": "explicit missingness or below-limit token preserved verbatim",
                        "status": "BELOW_LIMIT" if token_str.strip().startswith("<") else "MISSING_NOT_ZERO",
                    }
                )

    derived = dict(raw_assay_entry.get("derived_wm3_assay") or {})
    metadata = dict(raw_assay_entry.get("metadata") or {})
    return {
        "assay_id": str(raw_assay_entry.get("assay_id", derived.get("assay_id", ""))),
        "assay_revision": rev,
        "provenance_class": raw_prov,
        "reference": str(metadata.get("reference", "")),
        "raw_xlsx_sha256": str(raw_assay_entry.get("raw_xlsx_sha256", "")),
        "native_boiling_intervals": native_intervals,
        "mass_yield_sum_wt_pct": obs_props.get("total_13_cut_yield_wt_pct"),
        "coverage": {
            "total_cuts": len(cuts),
            "sulphur_cuts_observed": s_obs,
            "nitrogen_cuts_observed": n_obs,
            "hydrogen_cuts_observed": h_obs,
        },
        "method_and_basis": {
            "source_sheet": "Equinor Summary TBP",
            "yield_basis": "wt_pct",
            "sulphur_basis": "wt_pct",
            "nitrogen_basis": "ppmw",
            "hydrogen_basis": "wt_pct",
            "density_basis": "g/cc @ 15C (60/60 F mixing via 1/SG)",
            "tan_basis": "mgKOH/g",
            "provenance_class": "OBSERVED",
        },
        "reporting_limits": reporting_limits,
        "uncertainty": {
            "provenance_class": "SCENARIO_ASSUMPTION",
            "note": "Equinor Summary omits lab repeatability; values use nominal ASTM placeholder bands.",
            "sulfur_rel_1sigma": 0.02,
            "api_abs_1sigma": 0.10,
            "cut_yield_wt_pct_1sigma": 0.25,
        },
        "received_at_utc": received_at_utc,
        "received_at_provenance_class": received_at_provenance_class,
        "custody": custody,
        "retest_reason": retest_reason,
        "missingness_records": missingness_records,
        "estimated_flags": {
            "o_wt_frac": "ESTIMATED",
            "o_provenance": str(field_prov.get("o_wt_frac", "")),
            "vr_550_fbp_h_wt_pct": "ESTIMATED",
            "vr_550_fbp_estimated_h_wt_pct": derived.get("vr_550_fbp_estimated_h_wt_pct"),
            "vr_550_fbp_h_clamped": bool(derived.get("vr_550_fbp_h_clamped", False)),
        },
    }


# ---------------------------------------------------------------------------
# 4. Downstream outlet mixture consistency gate (rel_tol = 1e-9)
# ---------------------------------------------------------------------------


def _rel_diff_exceeds(actual: float, expected: float, rel_tol: float) -> bool:
    denom = max(abs(expected), 1e-12)
    return abs(actual - expected) > rel_tol * denom


def check_outlet_mixture_consistent(
    canonical: Mapping[str, Any],
    consumers: Sequence[Mapping[str, Any]],
    *,
    rel_tol: float = 1e-9,
) -> dict[str, Any]:
    """Compare every downstream consumer against the canonical outlet mixture vector."""
    tol = require_finite_real(rel_tol, "rel_tol")
    if tol < 0.0:
        raise ValueError("rel_tol must be >= 0.0")

    canon_f_to = require_unit_fraction(canonical["f_to_out"], "canonical.f_to_out")
    canon_f_from = (
        require_unit_fraction(canonical["f_from_out"], "canonical.f_from_out")
        if "f_from_out" in canonical
        else 1.0 - canon_f_to
    )
    if abs(canon_f_to + canon_f_from - 1.0) > 1e-9:
        raise ValueError(
            f"canonical outlet fractions must sum to 1.0 within 1e-9: "
            f"f_to_out={canon_f_to}, f_from_out={canon_f_from}"
        )
    require_f_from = "f_from_out" in canonical
    canon_cuts_raw = canonical.get("cut_yields_wt_frac")
    canon_cuts: tuple[float, ...] | None = None
    if canon_cuts_raw is not None:
        if isinstance(canon_cuts_raw, (str, bytes, bytearray, memoryview, Mapping)) or not isinstance(canon_cuts_raw, Sequence):
            raise ValueError("canonical.cut_yields_wt_frac must be a non-empty sequence")
        canon_cuts = tuple(
            require_unit_fraction(y, f"canonical.cut_yields_wt_frac[{i}]")
            for i, y in enumerate(canon_cuts_raw)
        )
        if not canon_cuts or abs(sum(canon_cuts) - 1.0) > 1e-6:
            raise ValueError(
                f"canonical.cut_yields_wt_frac must be non-empty and sum to 1.0 within 1e-6, got {canon_cuts}"
            )
    cut_consumers = frozenset(canonical.get("cut_consumers") or ("CDU-100",))
    required_consumers = frozenset(canonical.get("required_consumers") or ())
    expected_destinations: Mapping[str, str] = dict(canonical.get("expected_destinations") or {})
    canon_quality = canonical.get("quality_status")
    canon_revisions = canonical.get("assay_revisions")
    if canon_revisions is not None:
        if not isinstance(canon_revisions, Mapping):
            raise ValueError("canonical.assay_revisions must be a mapping")
        for ck, cv in canon_revisions.items():
            if type(cv) is not int or cv < 1:
                raise ValueError(f"canonical.assay_revisions[{ck!r}] must be an exact int >= 1, got {cv!r}")
    canon_s_wt_pct: float | None = (
        require_finite_real(canonical["s_out_wt_pct"], "canonical.s_out_wt_pct")
        if "s_out_wt_pct" in canonical and canonical["s_out_wt_pct"] is not None
        else None
    )
    canon_v_spec: float | None = (
        require_finite_real(canonical["v_spec_out"], "canonical.v_spec_out")
        if "v_spec_out" in canonical and canonical["v_spec_out"] is not None
        else None
    )
    canon_vgo_mass: float | None = (
        require_positive_real(canonical["vgo_mass_kg"], "canonical.vgo_mass_kg")
        if "vgo_mass_kg" in canonical and canonical["vgo_mass_kg"] is not None
        else None
    )

    mismatches: list[dict[str, Any]] = []
    max_rel_diff = 0.0

    def _track_rel(
        consumer_name: str,
        field_name: str,
        actual_val: Any,
        expected_val: float,
        *,
        unit_fraction: bool = False,
    ) -> None:
        nonlocal max_rel_diff
        try:
            a = (
                require_unit_fraction(actual_val, f"{consumer_name}.{field_name}")
                if unit_fraction
                else require_finite_real(actual_val, f"{consumer_name}.{field_name}")
            )
        except ValueError as exc:
            mismatches.append(
                {
                    "consumer": consumer_name,
                    "field": field_name,
                    "reason": str(exc),
                    "actual": actual_val,
                    "expected": expected_val,
                }
            )
            return
        rel = abs(a - expected_val) / max(abs(expected_val), 1e-12)
        if rel > max_rel_diff:
            max_rel_diff = rel
        if _rel_diff_exceeds(a, expected_val, tol):
            mismatches.append(
                {
                    "consumer": consumer_name,
                    "field": field_name,
                    "reason": "RELATIVE_TOLERANCE_EXCEEDED",
                    "actual": a,
                    "expected": expected_val,
                    "rel_diff": rel,
                    "rel_tol": tol,
                }
            )

    if not consumers:
        mismatches.append({"consumer": "<none>", "field": "consumers", "reason": "EMPTY_CONSUMERS"})

    seen_names: set[str] = set()
    vgo_dest_mass_sum = 0.0
    vgo_dest_mass_seen = 0
    vgo_dest_mass_bad = False

    for consumer in consumers:
        name = str(consumer.get("consumer", "<unnamed>"))
        if name in seen_names:
            mismatches.append(
                {
                    "consumer": name,
                    "field": "consumer",
                    "reason": "DUPLICATE_CONSUMER",
                }
            )
        seen_names.add(name)
        if "f_to_out" not in consumer:
            mismatches.append({"consumer": name, "field": "f_to_out", "reason": "MISSING_FIELD"})
        else:
            _track_rel(name, "f_to_out", consumer["f_to_out"], canon_f_to, unit_fraction=True)

        if "f_from_out" in consumer:
            _track_rel(name, "f_from_out", consumer["f_from_out"], canon_f_from, unit_fraction=True)
        elif require_f_from:
            mismatches.append({"consumer": name, "field": "f_from_out", "reason": "MISSING_FIELD"})

        if canon_cuts is not None:
            if "cut_yields_wt_frac" in consumer:
                got_cuts = consumer["cut_yields_wt_frac"]
                if isinstance(got_cuts, (str, bytes, bytearray, memoryview, Mapping)) or not isinstance(got_cuts, Sequence):
                    mismatches.append(
                        {
                            "consumer": name,
                            "field": "cut_yields_wt_frac",
                            "reason": "INVALID_SEQUENCE",
                            "actual": type(got_cuts).__name__,
                        }
                    )
                elif len(got_cuts) != len(canon_cuts):
                    mismatches.append(
                        {
                            "consumer": name,
                            "field": "cut_yields_wt_frac",
                            "reason": "LENGTH_MISMATCH",
                            "actual": len(got_cuts),
                            "expected": len(canon_cuts),
                        }
                    )
                else:
                    for idx, (a_cut, e_cut) in enumerate(zip(got_cuts, canon_cuts)):
                        cut_name = CDU_CUT_NAMES[idx] if idx < len(CDU_CUT_NAMES) else str(idx)
                        _track_rel(name, f"cut_yields_wt_frac.{cut_name}", a_cut, e_cut, unit_fraction=True)
            elif name in cut_consumers:
                mismatches.append({"consumer": name, "field": "cut_yields_wt_frac", "reason": "MISSING_FIELD"})

        if name in expected_destinations:
            got_dest = consumer.get("destination")
            exp_dest = expected_destinations[name]
            if got_dest != exp_dest:
                mismatches.append(
                    {
                        "consumer": name,
                        "field": "destination",
                        "reason": "DESTINATION_MISMATCH",
                        "actual": got_dest,
                        "expected": exp_dest,
                    }
                )
            if "feed_mass_kg" in consumer:
                try:
                    fm = require_finite_real(consumer["feed_mass_kg"], f"{name}.feed_mass_kg")
                    if fm < 0.0:
                        raise ValueError(f"{name}.feed_mass_kg must be >= 0.0")
                    vgo_dest_mass_sum += fm
                    vgo_dest_mass_seen += 1
                except ValueError as exc:
                    vgo_dest_mass_bad = True
                    mismatches.append(
                        {
                            "consumer": name,
                            "field": "feed_mass_kg",
                            "reason": str(exc),
                            "actual": consumer["feed_mass_kg"],
                        }
                    )
            elif canon_vgo_mass is not None:
                vgo_dest_mass_bad = True
                mismatches.append({"consumer": name, "field": "feed_mass_kg", "reason": "MISSING_FIELD"})

        if canon_quality is not None:
            if "quality_status" not in consumer:
                mismatches.append({"consumer": name, "field": "quality_status", "reason": "MISSING_FIELD"})
            elif consumer["quality_status"] != canon_quality:
                mismatches.append(
                    {
                        "consumer": name,
                        "field": "quality_status",
                        "reason": "QUALITY_STATUS_MISMATCH",
                        "actual": consumer["quality_status"],
                        "expected": canon_quality,
                    }
                )

        if canon_revisions is not None:
            if "assay_revisions" not in consumer:
                mismatches.append({"consumer": name, "field": "assay_revisions", "reason": "MISSING_FIELD"})
            elif not isinstance(consumer["assay_revisions"], Mapping) or not isinstance(canon_revisions, Mapping):
                mismatches.append(
                    {
                        "consumer": name,
                        "field": "assay_revisions",
                        "reason": "INVALID_MAPPING",
                        "actual": type(consumer["assay_revisions"]).__name__,
                    }
                )
            else:
                got_revs = dict(consumer["assay_revisions"])
                exp_revs = dict(canon_revisions)
                revs_strict_ok = (
                    got_revs.keys() == exp_revs.keys()
                    and all(
                        type(got_revs[k]) is int
                        and got_revs[k] >= 1
                        and type(exp_revs[k]) is int
                        and exp_revs[k] >= 1
                        and got_revs[k] == exp_revs[k]
                        for k in exp_revs
                    )
                )
                if not revs_strict_ok:
                    mismatches.append(
                        {
                            "consumer": name,
                            "field": "assay_revisions",
                            "reason": "ASSAY_REVISION_MISMATCH",
                            "actual": got_revs,
                            "expected": exp_revs,
                        }
                    )

        if canon_s_wt_pct is not None:
            if "s_out_wt_pct" not in consumer:
                mismatches.append({"consumer": name, "field": "s_out_wt_pct", "reason": "MISSING_FIELD"})
            else:
                _track_rel(name, "s_out_wt_pct", consumer["s_out_wt_pct"], canon_s_wt_pct)

        if canon_v_spec is not None:
            if "v_spec_out" not in consumer:
                mismatches.append({"consumer": name, "field": "v_spec_out", "reason": "MISSING_FIELD"})
            else:
                _track_rel(name, "v_spec_out", consumer["v_spec_out"], canon_v_spec)

    # Require every expected destination consumer to be present (fail closed on drop/rename)
    for exp_name in sorted(expected_destinations):
        if exp_name not in seen_names:
            mismatches.append(
                {
                    "consumer": exp_name,
                    "field": "destination",
                    "reason": "MISSING_DESTINATION_CONSUMER",
                    "expected": expected_destinations[exp_name],
                }
            )

    # Require every cut consumer (when cut yields defined) and every declared required consumer
    must_exist = set(required_consumers)
    if canon_cuts is not None:
        must_exist.update(cut_consumers)
    for req_name in sorted(must_exist):
        if req_name not in seen_names and req_name not in expected_destinations:
            mismatches.append(
                {
                    "consumer": req_name,
                    "field": "consumer",
                    "reason": "MISSING_REQUIRED_CONSUMER",
                }
            )

    if (
        canon_vgo_mass is not None
        and expected_destinations
        and not vgo_dest_mass_bad
        and vgo_dest_mass_seen >= len(expected_destinations)
    ):
        _track_rel("VGO_SPLIT", "feed_mass_kg_sum", vgo_dest_mass_sum, canon_vgo_mass)

    return {
        "passed": len(mismatches) == 0,
        "consumer_count": len(consumers),
        "rel_tol": tol,
        "max_rel_diff": max_rel_diff,
        "mismatches": mismatches,
    }


def assert_outlet_mixture_consistent(
    canonical: Mapping[str, Any],
    consumers: Sequence[Mapping[str, Any]],
    *,
    rel_tol: float = 1e-9,
) -> dict[str, Any]:
    """Assert downstream consumers match the canonical outlet mixture vector within `rel_tol`."""
    report = check_outlet_mixture_consistent(canonical, consumers, rel_tol=rel_tol)
    if not report["passed"]:
        first = report["mismatches"][0]
        raise OutletMixtureMismatchError(
            f"Outlet mixture mismatch in {first['consumer']}.{first['field']}: {first['reason']} "
            f"(actual={first.get('actual')!r}, expected={first.get('expected')!r})",
            mismatches=report["mismatches"],
        )
    return report


# ---------------------------------------------------------------------------
# 5. PO-19 labelled transition graph verifier (V16)
# ---------------------------------------------------------------------------


def check_po19_switch_age_bound(
    switch_state: str,
    switch_age: int,
    max_switch_steps: int = PO19_MAX_SWITCH_STEPS,
) -> bool:
    """Pure guard verifying PO-19 bounded switch completion or abort."""
    if not isinstance(switch_state, str) or switch_state not in PO19_SWITCH_STATES:
        raise ValueError(f"Unknown PO-19 switch_state: {switch_state!r}")
    age = require_exact_int(switch_age, "switch_age")
    limit = require_exact_int(max_switch_steps, "max_switch_steps")
    if limit < 3:
        raise ValueError(f"max_switch_steps must be >= 3, got {limit}")
    if age < 0 or age > limit:
        return False
    if switch_state == "LINED_UP" and age > limit - 2:
        return False
    if switch_state == "OVERLAP_OPEN" and age > limit - 1:
        return False
    if age == limit and switch_state not in PO19_TERMINAL_SWITCH_STATES:
        return False
    return True


def _po19_state_key(st: Any) -> tuple[Any, ...]:
    return (
        st.t1_state,
        st.t1_certified,
        st.t1_receiving,
        st.t1_valve_open,
        st.t1_dispatch_open,
        st.t2_state,
        st.t2_certified,
        st.t2_receiving,
        st.t2_valve_open,
        st.t2_dispatch_open,
        st.cdu_running,
        st.switch_state,
        st.switch_from,
        st.switch_to,
        st.active_switches,
        st.switch_age,
    )


def _po19_dispatch_action(sm: Any, action_label: str) -> None:
    if action_label == "t1_start_receive":
        sm.start_receive(1)
    elif action_label == "t1_finish_receive":
        sm.finish_receive(1)
    elif action_label == "t1_take_sample":
        sm.take_sample(1)
    elif action_label == "t1_assay_result(true)":
        sm.assay_result(1, pass_spec=True)
    elif action_label == "t1_assay_result(false)":
        sm.assay_result(1, pass_spec=False)
    elif action_label == "t2_start_receive":
        sm.start_receive(2)
    elif action_label == "t2_finish_receive":
        sm.finish_receive(2)
    elif action_label == "t2_take_sample":
        sm.take_sample(2)
    elif action_label == "t2_assay_result(true)":
        sm.assay_result(2, pass_spec=True)
    elif action_label == "t2_assay_result(false)":
        sm.assay_result(2, pass_spec=False)
    elif action_label == "toggle_t1_dispatch(true)":
        sm.toggle_dispatch(1, open_req=True)
    elif action_label == "toggle_t1_dispatch(false)":
        sm.toggle_dispatch(1, open_req=False)
    elif action_label == "toggle_t2_dispatch(true)":
        sm.toggle_dispatch(2, open_req=True)
    elif action_label == "toggle_t2_dispatch(false)":
        sm.toggle_dispatch(2, open_req=False)
    elif action_label == "line_up_switch_1_to_2":
        sm.line_up_switch(from_tank=1, to_tank=2)
    elif action_label == "line_up_switch_2_to_1":
        sm.line_up_switch(from_tank=2, to_tank=1)
    elif action_label == "switch_equalize_hold":
        sm.switch_equalize_hold()
    elif action_label == "open_incoming_overlap":
        sm.open_incoming_overlap()
    elif action_label == "complete_switch":
        sm.complete_switch()
    elif action_label == "abort_switch":
        sm.abort_switch()
    else:
        raise ValueError(f"Unknown PO-19 action label: {action_label!r}")


def _refusal_reason_code(msg: str) -> str:
    low = msg.lower()
    if "already active" in low:
        return "DOUBLE_SWITCH_REFUSED"
    if "during active switch" in low:
        return "ACTIVE_SWITCH_LOCK"
    if "abort_switch requires" in low:
        return "NO_ACTIVE_SWITCH_TO_ABORT"
    if "open_incoming_overlap requires" in low:
        return "NOT_IN_LINED_UP_OR_BUDGET"
    if "complete_switch requires" in low:
        return "NOT_IN_OVERLAP_OPEN_OR_BUDGET"
    if "bounded liveness" in low:
        return "AGE_BOUND_EXCEEDED"
    if "cannot start receive" in low:
        return "CANNOT_START_RECEIVE"
    if "must be certified, not receiving" in low:
        return "UNCERTIFIED_OR_BUSY_TANK"
    if "must be certified to dispatch" in low:
        return "UNCERTIFIED_DISPATCH_REFUSED"
    if "must be actively feeding" in low:
        return "OUTGOING_NOT_FEEDING"
    if "cannot toggle dispatch while receiving" in low:
        return "RECEIVING_DISPATCH_CONFLICT"
    if "must be receiving" in low:
        return "NOT_RECEIVING"
    if "must be settling" in low:
        return "NOT_SETTLING"
    if "must be sampled" in low:
        return "NOT_SAMPLED"
    return "GUARD_REFUSED"


def find_active_cycles(
    edges: Mapping[tuple[tuple[Any, ...], str], tuple[str, Any]],
) -> list[list[tuple[Any, ...]]]:
    """Find directed cycles staying within active switch states (`LINED_UP` / `OVERLAP_OPEN`)."""
    adj: dict[tuple[Any, ...], list[tuple[Any, ...]]] = {}
    for (src, _label), (status, target) in edges.items():
        if status != "OK":
            continue
        if src[11] in PO19_ACTIVE_SWITCH_STATES and target[11] in PO19_ACTIVE_SWITCH_STATES:
            adj.setdefault(src, []).append(target)

    cycles: list[list[tuple[Any, ...]]] = []
    color: dict[tuple[Any, ...], int] = {}  # 0=unvisited, 1=visiting, 2=done
    stack: list[tuple[Any, ...]] = []

    def _dfs(node: tuple[Any, ...]) -> None:
        color[node] = 1
        stack.append(node)
        for nxt in adj.get(node, ()):
            c = color.get(nxt, 0)
            if c == 1:
                idx = stack.index(nxt)
                cycles.append(list(stack[idx:]) + [nxt])
            elif c == 0:
                _dfs(nxt)
        stack.pop()
        color[node] = 2

    for node in sorted(adj):
        if color.get(node, 0) == 0:
            _dfs(node)
    return cycles


def build_po19_labelled_graph() -> dict[str, Any]:
    """Exhaustive BFS over `PO19TankCertAndCrudeSwitchSM` from both permitted initial feeders."""
    from generators.wm3_plantwide_aging import (
        PO19SafetyViolation,
        PO19State,
        PO19TankCertAndCrudeSwitchSM,
    )

    visited: set[tuple[Any, ...]] = set()
    depth_by_state: dict[tuple[Any, ...], int] = {}
    queue: deque[tuple[Any, ...]] = deque()
    edges: dict[tuple[tuple[Any, ...], str], tuple[str, Any]] = {}
    transitions = 0
    refusals = 0
    invariants_held = True
    age_bound_violations: list[tuple[Any, ...]] = []

    for init_feeder in (1, 2):
        sm0 = PO19TankCertAndCrudeSwitchSM(initial_feeder=init_feeder)
        k0 = _po19_state_key(sm0.state)
        if k0 not in visited:
            visited.add(k0)
            depth_by_state[k0] = 0
            queue.append(k0)

    def _key_to_state(key: tuple[Any, ...]) -> Any:
        return PO19State(
            t1_state=key[0],
            t1_certified=key[1],
            t1_receiving=key[2],
            t1_valve_open=key[3],
            t1_dispatch_open=key[4],
            t2_state=key[5],
            t2_certified=key[6],
            t2_receiving=key[7],
            t2_valve_open=key[8],
            t2_dispatch_open=key[9],
            cdu_running=key[10],
            switch_state=key[11],
            switch_from=key[12],
            switch_to=key[13],
            active_switches=key[14],
            switch_age=key[15],
        )

    while queue:
        cur_key = queue.popleft()
        cur_depth = depth_by_state[cur_key]
        if not check_po19_switch_age_bound(cur_key[11], cur_key[15]):
            age_bound_violations.append(cur_key)

        sm_probe = PO19TankCertAndCrudeSwitchSM(initial_feeder=1)
        sm_probe.state = _key_to_state(cur_key)
        if not all(sm_probe.check_invariants().values()):
            invariants_held = False

        for label in PO19_ACTION_LABELS:
            sm_step = PO19TankCertAndCrudeSwitchSM(initial_feeder=1)
            sm_step.state = _key_to_state(cur_key)
            before = asdict(sm_step.state)
            try:
                _po19_dispatch_action(sm_step, label)
            except PO19SafetyViolation as exc:
                if asdict(sm_step.state) != before:
                    raise RuntimeError(f"Refused PO-19 action {label} mutated state from {cur_key}") from exc
                edges[(cur_key, label)] = ("REFUSED", _refusal_reason_code(str(exc)))
                refusals += 1
                continue

            if not all(sm_step.check_invariants().values()):
                invariants_held = False
            next_key = _po19_state_key(sm_step.state)
            edges[(cur_key, label)] = ("OK", next_key)
            transitions += 1
            if next_key not in visited:
                visited.add(next_key)
                depth_by_state[next_key] = cur_depth + 1
                queue.append(next_key)

    depth_counts: dict[int, int] = {}
    for d in depth_by_state.values():
        depth_counts[d] = depth_counts.get(d, 0) + 1
    max_depth = max(depth_by_state.values()) if depth_by_state else 0
    active_cycles = find_active_cycles(edges)
    terminal_by_age_4 = all(
        check_po19_switch_age_bound(k[11], k[15]) for k in visited
    ) and not any(k[15] >= PO19_MAX_SWITCH_STEPS and k[11] not in PO19_TERMINAL_SWITCH_STATES for k in visited)

    return {
        "states": sorted(visited),
        "state_count": len(visited),
        "transition_count": transitions,
        "refusal_count": refusals,
        "action_count": len(PO19_ACTION_LABELS),
        "depth_by_state": depth_by_state,
        "depth_counts": dict(sorted(depth_counts.items())),
        "max_depth": max_depth,
        "quint_max_steps_bound": PO19_QUINT_MAX_STEPS,
        "max_depth_within_bound": max_depth <= PO19_QUINT_MAX_STEPS,
        "terminal_by_age_4": terminal_by_age_4,
        "age_bound_violations": age_bound_violations,
        "active_cycles": active_cycles,
        "invariants_held": invariants_held,
        "edges": edges,
    }


def _po19_independent_step(key: tuple[Any, ...], action_label: str) -> tuple[str, Any]:
    """Independent pure-tuple implementation of all 20 Quint PO-19 action rules."""
    (
        t1_state, t1_cert, t1_recv, t1_valve, t1_disp,
        t2_state, t2_cert, t2_recv, t2_valve, t2_disp,
        cdu_run, sw_state, sw_from, sw_to, active_sw, sw_age,
    ) = key
    active = sw_state in PO19_ACTIVE_SWITCH_STATES

    def _pack(
        t1s=t1_state, t1c=t1_cert, t1r=t1_recv, t1v=t1_valve, t1d=t1_disp,
        t2s=t2_state, t2c=t2_cert, t2r=t2_recv, t2v=t2_valve, t2d=t2_disp,
        cr=cdu_run, ss=sw_state, sf=sw_from, st=sw_to, act=active_sw, age=sw_age,
    ) -> tuple[str, tuple[Any, ...]]:
        return ("OK", (t1s, t1c, t1r, t1v, t1d, t2s, t2c, t2r, t2v, t2d, cr, ss, sf, st, act, age))

    if action_label == "t1_start_receive":
        if active:
            return ("REFUSED", "ACTIVE_SWITCH_LOCK")
        if t1_valve or t1_disp or t1_state in ("FEEDING", "RECEIVING"):
            return ("REFUSED", "CANNOT_START_RECEIVE")
        return _pack(t1s="RECEIVING", t1c=False, t1r=True, t1v=False, t1d=False)
    if action_label == "t1_finish_receive":
        if active:
            return ("REFUSED", "ACTIVE_SWITCH_LOCK")
        if t1_state != "RECEIVING":
            return ("REFUSED", "NOT_RECEIVING")
        return _pack(t1s="SETTLING", t1c=False, t1r=False)
    if action_label == "t1_take_sample":
        if active:
            return ("REFUSED", "ACTIVE_SWITCH_LOCK")
        if t1_state != "SETTLING":
            return ("REFUSED", "NOT_SETTLING")
        return _pack(t1s="SAMPLED")
    if action_label in ("t1_assay_result(true)", "t1_assay_result(false)"):
        if active:
            return ("REFUSED", "ACTIVE_SWITCH_LOCK")
        if t1_state not in ("SAMPLED", "QUALITY_HOLD"):
            return ("REFUSED", "NOT_SAMPLED")
        passed = action_label == "t1_assay_result(true)"
        return _pack(t1s="CERTIFIED" if passed else "QUALITY_HOLD", t1c=passed)
    if action_label == "t2_start_receive":
        if active:
            return ("REFUSED", "ACTIVE_SWITCH_LOCK")
        if t2_valve or t2_disp or t2_state in ("FEEDING", "RECEIVING"):
            return ("REFUSED", "CANNOT_START_RECEIVE")
        return _pack(t2s="RECEIVING", t2c=False, t2r=True, t2v=False, t2d=False)
    if action_label == "t2_finish_receive":
        if active:
            return ("REFUSED", "ACTIVE_SWITCH_LOCK")
        if t2_state != "RECEIVING":
            return ("REFUSED", "NOT_RECEIVING")
        return _pack(t2s="SETTLING", t2c=False, t2r=False)
    if action_label == "t2_take_sample":
        if active:
            return ("REFUSED", "ACTIVE_SWITCH_LOCK")
        if t2_state != "SETTLING":
            return ("REFUSED", "NOT_SETTLING")
        return _pack(t2s="SAMPLED")
    if action_label in ("t2_assay_result(true)", "t2_assay_result(false)"):
        if active:
            return ("REFUSED", "ACTIVE_SWITCH_LOCK")
        if t2_state not in ("SAMPLED", "QUALITY_HOLD"):
            return ("REFUSED", "NOT_SAMPLED")
        passed = action_label == "t2_assay_result(true)"
        return _pack(t2s="CERTIFIED" if passed else "QUALITY_HOLD", t2c=passed)
    if action_label in ("toggle_t1_dispatch(true)", "toggle_t1_dispatch(false)"):
        if active:
            return ("REFUSED", "ACTIVE_SWITCH_LOCK")
        if t1_recv:
            return ("REFUSED", "RECEIVING_DISPATCH_CONFLICT")
        open_req = action_label == "toggle_t1_dispatch(true)"
        if open_req and not (t1_cert and t1_state == "CERTIFIED"):
            return ("REFUSED", "UNCERTIFIED_DISPATCH_REFUSED")
        return _pack(t1d=open_req)
    if action_label in ("toggle_t2_dispatch(true)", "toggle_t2_dispatch(false)"):
        if active:
            return ("REFUSED", "ACTIVE_SWITCH_LOCK")
        if t2_recv:
            return ("REFUSED", "RECEIVING_DISPATCH_CONFLICT")
        open_req = action_label == "toggle_t2_dispatch(true)"
        if open_req and not (t2_cert and t2_state == "CERTIFIED"):
            return ("REFUSED", "UNCERTIFIED_DISPATCH_REFUSED")
        return _pack(t2d=open_req)
    if action_label == "line_up_switch_1_to_2":
        if active or active_sw != 0:
            return ("REFUSED", "DOUBLE_SWITCH_REFUSED")
        if not (t1_state == "FEEDING" and t1_valve):
            return ("REFUSED", "OUTGOING_NOT_FEEDING")
        if not (t2_cert and t2_state == "CERTIFIED" and not t2_recv and not t2_disp):
            return ("REFUSED", "UNCERTIFIED_OR_BUSY_TANK")
        return _pack(ss="LINED_UP", sf=1, st=2, act=active_sw + 1, age=1)
    if action_label == "line_up_switch_2_to_1":
        if active or active_sw != 0:
            return ("REFUSED", "DOUBLE_SWITCH_REFUSED")
        if not (t2_state == "FEEDING" and t2_valve):
            return ("REFUSED", "OUTGOING_NOT_FEEDING")
        if not (t1_cert and t1_state == "CERTIFIED" and not t1_recv and not t1_disp):
            return ("REFUSED", "UNCERTIFIED_OR_BUSY_TANK")
        return _pack(ss="LINED_UP", sf=2, st=1, act=active_sw + 1, age=1)
    if action_label == "switch_equalize_hold":
        ok = (
            (sw_state == "LINED_UP" and sw_age < PO19_MAX_SWITCH_STEPS - 2)
            or (sw_state == "OVERLAP_OPEN" and sw_age < PO19_MAX_SWITCH_STEPS - 1)
        )
        if not ok:
            return ("REFUSED", "AGE_BOUND_EXCEEDED")
        return _pack(age=sw_age + 1)
    if action_label == "open_incoming_overlap":
        if not (sw_state == "LINED_UP" and sw_age < PO19_MAX_SWITCH_STEPS - 1):
            return ("REFUSED", "NOT_IN_LINED_UP_OR_BUDGET")
        return _pack(
            t1v=True if sw_to == 1 else t1_valve,
            t2v=True if sw_to == 2 else t2_valve,
            t1s="FEEDING" if sw_to == 1 else t1_state,
            t2s="FEEDING" if sw_to == 2 else t2_state,
            ss="OVERLAP_OPEN",
            age=sw_age + 1,
        )
    if action_label == "complete_switch":
        if not (sw_state == "OVERLAP_OPEN" and sw_age < PO19_MAX_SWITCH_STEPS and t1_valve and t2_valve):
            return ("REFUSED", "NOT_IN_OVERLAP_OPEN_OR_BUDGET")
        return _pack(
            t1v=False if sw_from == 1 else True,
            t2v=False if sw_from == 2 else True,
            t1s="CERTIFIED" if sw_from == 1 else "FEEDING",
            t2s="CERTIFIED" if sw_from == 2 else "FEEDING",
            ss="COMPLETE",
            sf=0,
            st=0,
            act=active_sw - 1,
            age=sw_age + 1,
        )
    if action_label == "abort_switch":
        if not (active and sw_age < PO19_MAX_SWITCH_STEPS):
            return ("REFUSED", "NO_ACTIVE_SWITCH_TO_ABORT")
        return _pack(
            t1v=(sw_from == 1),
            t2v=(sw_from == 2),
            t1s="FEEDING" if sw_from == 1 else "CERTIFIED",
            t2s="FEEDING" if sw_from == 2 else "CERTIFIED",
            ss="ABORTED",
            sf=0,
            st=0,
            act=active_sw - 1,
            age=sw_age + 1,
        )
    raise ValueError(f"Unknown PO-19 action label: {action_label!r}")


def build_po19_independent_labelled_graph() -> dict[str, Any]:
    """Independent BFS over the pure-tuple Quint PO-19 transition rules."""
    starts = (
        ("FEEDING", True, False, True, False, "RECEIVING", False, True, False, False, True, "IDLE", 0, 0, 0, 0),
        ("RECEIVING", False, True, False, False, "FEEDING", True, False, True, False, True, "IDLE", 0, 0, 0, 0),
    )
    visited: set[tuple[Any, ...]] = set(starts)
    depth_by_state: dict[tuple[Any, ...], int] = {s: 0 for s in starts}
    queue: deque[tuple[Any, ...]] = deque(starts)
    edges: dict[tuple[tuple[Any, ...], str], tuple[str, Any]] = {}
    transitions = 0
    refusals = 0

    while queue:
        cur = queue.popleft()
        cur_d = depth_by_state[cur]
        for label in PO19_ACTION_LABELS:
            res = _po19_independent_step(cur, label)
            edges[(cur, label)] = res
            if res[0] == "OK":
                transitions += 1
                nxt = res[1]
                if nxt not in visited:
                    visited.add(nxt)
                    depth_by_state[nxt] = cur_d + 1
                    queue.append(nxt)
            else:
                refusals += 1

    def _state_satisfies_invariants(k: tuple[Any, ...]) -> bool:
        (
            t1s, t1c, t1r, t1v, t1d,
            t2s, t2c, t2r, t2v, t2d,
            cr, ss, sf, st, act, age,
        ) = k
        no_uncert = (
            (not (t1v or t1d or t1s == "FEEDING") or t1c)
            and (not (t2v or t2d or t2s == "FEEDING") or t2c)
        )
        cdu_open = (not cr) or (t1v or t2v)
        active = ss in PO19_ACTIVE_SWITCH_STATES
        one_switch = (
            0 <= act <= 1
            and ((not active) or (act == 1 and sf != st and sf != 0 and st != 0))
            and (active or (act == 0 and sf == 0 and st == 0))
        )
        no_recv_feed = (not (t1r and (t1v or t1d))) and (not (t2r and (t2v or t2d)))
        bounded = check_po19_switch_age_bound(ss, age)
        return no_uncert and cdu_open and one_switch and no_recv_feed and bounded

    depth_counts: dict[int, int] = {}
    for d in depth_by_state.values():
        depth_counts[d] = depth_counts.get(d, 0) + 1
    max_depth = max(depth_by_state.values()) if depth_by_state else 0
    return {
        "states": sorted(visited),
        "state_count": len(visited),
        "transition_count": transitions,
        "refusal_count": refusals,
        "action_count": len(PO19_ACTION_LABELS),
        "depth_by_state": depth_by_state,
        "depth_counts": dict(sorted(depth_counts.items())),
        "max_depth": max_depth,
        "quint_max_steps_bound": PO19_QUINT_MAX_STEPS,
        "max_depth_within_bound": max_depth <= PO19_QUINT_MAX_STEPS,
        "terminal_by_age_4": all(check_po19_switch_age_bound(k[11], k[15]) for k in visited),
        "active_cycles": find_active_cycles(edges),
        "invariants_held": all(_state_satisfies_invariants(k) for k in visited),
        "edges": edges,
    }


def compare_labelled_edge_maps(
    expected_edges: Mapping[Any, Any],
    candidate_edges: Mapping[Any, Any],
) -> bool:
    """Return True iff both labelled edge maps agree on every key and target value."""
    if len(expected_edges) != len(candidate_edges):
        return False
    for k, v in expected_edges.items():
        if k not in candidate_edges or candidate_edges[k] != v:
            return False
    return True


def diff_po19_labelled_graphs(
    expected: Mapping[str, Any],
    candidate: Mapping[str, Any],
) -> dict[str, Any]:
    """Compare two PO-19 labelled graphs by state, action label, cycles, and age bound."""
    exp_states = set(expected["states"])
    cand_states = set(candidate["states"])
    exp_edges: Mapping[tuple[tuple[Any, ...], str], tuple[str, Any]] = expected["edges"]
    cand_edges: Mapping[tuple[tuple[Any, ...], str], tuple[str, Any]] = candidate["edges"]

    swapped_successors: list[dict[str, Any]] = []
    newly_permitted_forbidden: list[dict[str, Any]] = []
    missing_refusals: list[dict[str, Any]] = []
    unexpected_refusals: list[dict[str, Any]] = []
    refusal_reason_mismatches: list[dict[str, Any]] = []
    invalid_edge_statuses: list[dict[str, Any]] = []
    missing_edges: list[tuple[tuple[Any, ...], str]] = []
    extra_edges: list[tuple[tuple[Any, ...], str]] = []

    for edge_key, exp_val in exp_edges.items():
        if edge_key not in cand_edges:
            if exp_val[0] == "REFUSED":
                missing_refusals.append({"state": edge_key[0], "action": edge_key[1], "expected": exp_val})
            else:
                missing_edges.append(edge_key)
            continue
        cand_val = cand_edges[edge_key]
        if cand_val[0] not in ("OK", "REFUSED"):
            invalid_edge_statuses.append(
                {
                    "state": edge_key[0],
                    "action": edge_key[1],
                    "expected_status": exp_val[0],
                    "candidate_status": cand_val[0],
                }
            )
            continue
        if exp_val[0] == "OK" and cand_val[0] == "OK":
            if exp_val[1] != cand_val[1]:
                swapped_successors.append(
                    {
                        "state": edge_key[0],
                        "action": edge_key[1],
                        "expected_next": exp_val[1],
                        "candidate_next": cand_val[1],
                    }
                )
        elif exp_val[0] == "REFUSED" and cand_val[0] == "OK":
            newly_permitted_forbidden.append(
                {
                    "state": edge_key[0],
                    "action": edge_key[1],
                    "expected_refusal": exp_val[1],
                    "candidate_next": cand_val[1],
                }
            )
        elif exp_val[0] == "OK" and cand_val[0] == "REFUSED":
            unexpected_refusals.append(
                {
                    "state": edge_key[0],
                    "action": edge_key[1],
                    "expected_next": exp_val[1],
                    "candidate_refusal": cand_val[1],
                }
            )
        elif exp_val[0] == cand_val[0] and exp_val[1] != cand_val[1]:
            refusal_reason_mismatches.append(
                {
                    "state": edge_key[0],
                    "action": edge_key[1],
                    "expected_reason": exp_val[1],
                    "candidate_reason": cand_val[1],
                }
            )

    for edge_key, cand_val in cand_edges.items():
        if edge_key not in exp_edges:
            extra_edges.append(edge_key)
            if cand_val[0] not in ("OK", "REFUSED"):
                invalid_edge_statuses.append(
                    {
                        "state": edge_key[0],
                        "action": edge_key[1],
                        "expected_status": None,
                        "candidate_status": cand_val[0],
                    }
                )

    cand_active_cycles = find_active_cycles(cand_edges)
    age_bound_violations = [
        k for k in cand_states if not check_po19_switch_age_bound(k[11], k[15])
    ]
    edge_maps_identical = compare_labelled_edge_maps(exp_edges, cand_edges)
    invariants_held_ok = (
        expected.get("invariants_held") is True
        and candidate.get("invariants_held") is True
    )
    exp_md = expected.get("max_depth")
    cand_md = candidate.get("max_depth")
    max_depth_ok = (
        type(exp_md) is int
        and type(cand_md) is int
        and exp_md >= 0
        and exp_md == cand_md
    )
    exp_ok_cnt = sum(1 for v in exp_edges.values() if v[0] == "OK")
    exp_ref_actual = sum(1 for v in exp_edges.values() if v[0] == "REFUSED")
    cand_ok_cnt = sum(1 for v in cand_edges.values() if v[0] == "OK")
    cand_ref_actual = sum(1 for v in cand_edges.values() if v[0] == "REFUSED")
    exp_state_cnt = expected.get("state_count")
    cand_state_cnt = candidate.get("state_count")
    exp_tr_cnt = expected.get("transition_count")
    cand_tr_cnt = candidate.get("transition_count")
    exp_ref_cnt = expected.get("refusal_count")
    cand_ref_cnt = candidate.get("refusal_count")
    counts_match = (
        len(exp_states) == len(cand_states)
        and len(exp_edges) == exp_ok_cnt + exp_ref_actual
        and len(cand_edges) == cand_ok_cnt + cand_ref_actual
        and type(exp_state_cnt) is int
        and type(cand_state_cnt) is int
        and exp_state_cnt == cand_state_cnt == len(exp_states)
        and type(exp_tr_cnt) is int
        and type(cand_tr_cnt) is int
        and exp_tr_cnt == cand_tr_cnt == exp_ok_cnt == cand_ok_cnt
        and type(exp_ref_cnt) is int
        and type(cand_ref_cnt) is int
        and exp_ref_cnt == cand_ref_cnt == exp_ref_actual == cand_ref_actual
    )
    differences = {
        "added_states": sorted(cand_states - exp_states),
        "removed_states": sorted(exp_states - cand_states),
        "swapped_successors": swapped_successors,
        "newly_permitted_forbidden_actions": newly_permitted_forbidden,
        "missing_refusals": missing_refusals,
        "unexpected_refusals": unexpected_refusals,
        "refusal_reason_mismatches": refusal_reason_mismatches,
        "invalid_edge_statuses": invalid_edge_statuses,
        "missing_edges": missing_edges,
        "extra_edges": extra_edges,
        "active_cycles": cand_active_cycles,
        "age_bound_violations": sorted(age_bound_violations),
    }
    passed = (
        all(len(v) == 0 for v in differences.values())
        and counts_match
        and edge_maps_identical
        and invariants_held_ok
        and max_depth_ok
    )
    return {
        "passed": passed,
        "counts_match": counts_match,
        "edge_maps_identical": edge_maps_identical,
        "invariants_held_ok": invariants_held_ok,
        "max_depth_ok": max_depth_ok,
        "differences": differences,
    }


# ---------------------------------------------------------------------------
# 6. V21 boundary flash decision helper & registered C7/C8 limits
# ---------------------------------------------------------------------------


def select_flash_mode(
    t_k: float,
    p_pa: float,
    *,
    t_min_k: float = 360.0,
    t_max_k: float = 640.0,
    p_min_pa: float = 1.0e5,
    p_max_pa: float = 25.0e5,
    phase_distance: float | None = None,
    boundary_margin: float = 0.05,
) -> dict[str, Any]:
    """Select direct Peng-Robinson flash vs table lookup with explicit extrapolation flags."""
    t = require_positive_real(t_k, "t_k")
    p = require_positive_real(p_pa, "p_pa")
    t_lo = require_positive_real(t_min_k, "t_min_k")
    t_hi = require_positive_real(t_max_k, "t_max_k")
    p_lo = require_positive_real(p_min_pa, "p_min_pa")
    p_hi = require_positive_real(p_max_pa, "p_max_pa")
    margin = require_finite_real(boundary_margin, "boundary_margin")
    if t_hi <= t_lo:
        raise ValueError("t_max_k must exceed t_min_k")
    if p_hi <= p_lo:
        raise ValueError("p_max_pa must exceed p_min_pa")
    if margin < 0.0:
        raise ValueError("boundary_margin must be >= 0.0")

    dist: float | None = None
    if phase_distance is not None:
        dist = require_finite_real(phase_distance, "phase_distance")
        if dist < 0.0:
            raise ValueError("phase_distance must be >= 0.0")

    reasons: list[str] = []
    if t < t_lo:
        reasons.append("T_BELOW_TABLE_MIN")
    elif t > t_hi:
        reasons.append("T_ABOVE_TABLE_MAX")
    if p < p_lo:
        reasons.append("P_BELOW_TABLE_MIN")
    elif p > p_hi:
        reasons.append("P_ABOVE_TABLE_MAX")

    extrapolated = bool(reasons)
    near_phase_boundary = dist is not None and dist <= margin
    if near_phase_boundary:
        reasons.append("NEAR_PHASE_BOUNDARY")
    use_direct_flash = extrapolated or near_phase_boundary
    if not reasons:
        reasons.append("IN_TABLE_INTERIOR")

    return {
        "t_k": t,
        "p_pa": p,
        "extrapolated": extrapolated,
        "near_phase_boundary": near_phase_boundary,
        "use_direct_flash": use_direct_flash,
        "mode": "DIRECT_FLASH" if use_direct_flash else "TABULATED_LOOKUP",
        "phase_distance": dist,
        "boundary_margin": margin,
        "reason_codes": tuple(reasons),
    }


def verify_flash_decision_enforced(decision: Mapping[str, Any], executed_mode: str) -> bool:
    """Return False if a required direct-flash decision was bypassed; reject inconsistent dicts."""
    if executed_mode not in ("DIRECT_FLASH", "TABULATED_LOOKUP"):
        raise ValueError(f"Unknown executed_mode: {executed_mode!r}")
    if "use_direct_flash" not in decision or not isinstance(decision["use_direct_flash"], bool):
        raise ValueError("decision['use_direct_flash'] must be an explicit bool")
    use_direct = decision["use_direct_flash"]
    if "extrapolated" in decision and not isinstance(decision["extrapolated"], bool):
        raise ValueError("decision['extrapolated'] must be an explicit bool")
    if "near_phase_boundary" in decision and not isinstance(decision["near_phase_boundary"], bool):
        raise ValueError("decision['near_phase_boundary'] must be an explicit bool")
    extrap = decision.get("extrapolated")
    near_bnd = decision.get("near_phase_boundary")
    expected_mode = "DIRECT_FLASH" if use_direct else "TABULATED_LOOKUP"
    if "mode" in decision and decision["mode"] != expected_mode:
        raise ValueError(
            f"Inconsistent flash decision: mode={decision['mode']!r} conflicts with use_direct_flash={use_direct!r}"
        )
    if (extrap is True or near_bnd is True) and not use_direct:
        raise ValueError("Inconsistent flash decision: flags require use_direct_flash=True")
    if use_direct and executed_mode != "DIRECT_FLASH":
        return False
    return True


def _require_strict_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be an explicit bool, got {value!r}")
    return value


def load_registered_c7_c8_limits(
    evidence_path: Path = DEFAULT_WM3_EVIDENCE_PATH,
    *,
    verify_digest: bool = True,
) -> dict[str, Any]:
    """Read-only loader of registered C7/C8 limits from the pinned WM-3 evidence JSON."""
    raw = json.loads(evidence_path.read_text(encoding="utf-8"))
    if verify_digest:
        from generators.equinor_assay_ingest import canonical_json_sha256

        expected_digest = raw.get("evidence_digest_sha256")
        computed_digest = canonical_json_sha256(raw, exclude_key="evidence_digest_sha256")
        if expected_digest != computed_digest:
            raise ValueError(
                f"WM-3 evidence digest mismatch at {evidence_path}: "
                f"expected {expected_digest!r}, got {computed_digest!r}"
            )
    c7 = raw["holdout_sgc_crude_switch_transient"]
    c8 = raw["tabulated_peng_robinson_thermo"]
    c7_bounds = c8["bounds"]
    if not isinstance(c7_bounds, Mapping):
        raise ValueError("c8.bounds must be a mapping")
    for b_key in ("t_min_k", "t_max_k", "p_min_pa", "p_max_pa"):
        require_positive_real(c7_bounds.get(b_key), f"c8.bounds.{b_key}")
    if c7_bounds["t_max_k"] <= c7_bounds["t_min_k"] or c7_bounds["p_max_pa"] <= c7_bounds["p_min_pa"]:
        raise ValueError(f"Invalid c8.bounds ordering: {c7_bounds!r}")
    c8_grid = c8["grid_shape"]
    if isinstance(c8_grid, (str, bytes, bytearray, memoryview, Mapping)) or not isinstance(c8_grid, Sequence) or len(c8_grid) != 2:
        raise ValueError(f"c8.grid_shape must be a 2-element sequence of ints >= {C8_MIN_GRID_DIM}, got {c8_grid!r}")
    c8_grid_ints: list[int] = []
    for gi, gv in enumerate(c8_grid):
        g_int = require_exact_int(gv, f"c8.grid_shape[{gi}]")
        if g_int < C8_MIN_GRID_DIM:
            raise ValueError(f"c8.grid_shape[{gi}] must be >= {C8_MIN_GRID_DIM}, got {g_int!r}")
        c8_grid_ints.append(g_int)
    c7_dur = require_exact_int(c7["duration_minutes"], "c7.duration_minutes")
    if c7_dur <= 0:
        raise ValueError(f"c7.duration_minutes must be > 0, got {c7_dur}")
    c8_centers = require_exact_int(c8["all_cell_centers_tested"], "c8.all_cell_centers_tested")
    expected_centers = (c8_grid_ints[0] - 1) * (c8_grid_ints[1] - 1)
    if c8_centers != expected_centers:
        raise ValueError(
            f"c8.all_cell_centers_tested ({c8_centers}) must equal "
            f"(n_t - 1) * (n_p - 1) = {expected_centers} for grid_shape={c8_grid_ints}"
        )
    c7_check = c7["chsno_balance_check"]
    c7_windows = require_exact_int(c7_check.get("windows_checked"), "c7.chsno_balance_check.windows_checked")
    if c7_windows < 1:
        raise ValueError(f"c7.chsno_balance_check.windows_checked must be >= 1, got {c7_windows}")
    c7_errors = c7_check.get("errors")
    if not isinstance(c7_errors, list) or len(c7_errors) != 0:
        raise ValueError(f"c7.chsno_balance_check.errors must be an empty list, got {c7_errors!r}")
    c7_tol = require_finite_real(c7_check["rel_tol"], "c7.chsno_balance_check.rel_tol")
    if c7_tol < 0.0 or c7_tol > C7_MAX_REL_TOL:
        raise ValueError(
            f"c7.chsno_balance_check.rel_tol ({c7_tol}) must be in [0.0, {C7_MAX_REL_TOL}]"
        )
    c7_res_map = c7_check["max_rel_residual_by_species"]
    if not isinstance(c7_res_map, Mapping) or set(c7_res_map) != set(ELEMENTS_CHSNO):
        raise ValueError(f"c7.chsno_balance_check.max_rel_residual_by_species must cover {ELEMENTS_CHSNO}")
    for sp, rv in c7_res_map.items():
        r_val = require_finite_real(rv, f"c7.chsno_max_rel_residuals.{sp}")
        if r_val < 0.0 or r_val > c7_tol:
            raise ValueError(f"c7 residual for {sp} ({r_val}) out of [0, {c7_tol}]")
    c7_max_s_step = require_finite_real(
        c7.get("max_sulfur_step_wt_pct_per_min"), "c7.max_sulfur_step_wt_pct_per_min"
    )
    if c7_max_s_step < 0.0 or c7_max_s_step > C7_MAX_SULFUR_STEP_WT_PCT_PER_MIN:
        raise ValueError(
            f"c7.max_sulfur_step_wt_pct_per_min ({c7_max_s_step}) must be in "
            f"[0.0, {C7_MAX_SULFUR_STEP_WT_PCT_PER_MIN}]"
        )
    c7_max_api_step = require_finite_real(
        c7.get("max_api_step_per_min"), "c7.max_api_step_per_min"
    )
    if c7_max_api_step < 0.0 or c7_max_api_step > C7_MAX_API_STEP_PER_MIN:
        raise ValueError(
            f"c7.max_api_step_per_min ({c7_max_api_step}) must be in [0.0, {C7_MAX_API_STEP_PER_MIN}]"
        )
    c7_final_s = require_finite_real(c7.get("final_sulfur_wt_pct"), "c7.final_sulfur_wt_pct")
    c7_target_s = require_finite_real(c7.get("target_sgc_sulfur_wt_pct"), "c7.target_sgc_sulfur_wt_pct")
    if abs(c7_final_s - c7_target_s) > C7_FINAL_SULFUR_TOL_WT_PCT:
        raise ValueError(
            f"|c7.final_sulfur_wt_pct - c7.target_sgc_sulfur_wt_pct| "
            f"({abs(c7_final_s - c7_target_s)}) exceeds {C7_FINAL_SULFUR_TOL_WT_PCT}"
        )
    c7_final_api = require_finite_real(c7.get("final_api_gravity"), "c7.final_api_gravity")
    c7_target_api = require_finite_real(c7.get("target_sgc_api_gravity"), "c7.target_sgc_api_gravity")
    if abs(c7_final_api - c7_target_api) > C7_FINAL_API_TOL:
        raise ValueError(
            f"|c7.final_api_gravity - c7.target_sgc_api_gravity| "
            f"({abs(c7_final_api - c7_target_api)}) exceeds {C7_FINAL_API_TOL}"
        )
    c8_metrics: dict[str, float] = {}
    for m_key, m_limit in C8_ACCURACY_LIMITS.items():
        m_val = require_finite_real(c8[m_key], f"c8.{m_key}")
        if m_val < 0.0 or m_val > m_limit:
            raise ValueError(f"c8.{m_key} ({m_val}) must be in [0.0, {m_limit}]")
        c8_metrics[m_key] = m_val
    return {
        "evidence_id": raw["evidence_id"],
        "evidence_digest_sha256": raw["evidence_digest_sha256"],
        "c7": {
            "register_rule": c7["register_rule"],
            "validation_tier": c7["validation_tier"],
            "passed": _require_strict_bool(c7["passed"], "c7.passed"),
            "duration_minutes": c7_dur,
            "chsno_balance_passed": _require_strict_bool(
                c7_check["passed"], "c7.chsno_balance_check.passed"
            ),
            "windows_checked": c7_windows,
            "chsno_errors": list(c7_errors),
            "chsno_rel_tol": c7_tol,
            "chsno_max_rel_residuals": dict(c7_res_map),
            "sulfur_monotone_non_decreasing": _require_strict_bool(
                c7["sulfur_monotone_non_decreasing"], "c7.sulfur_monotone_non_decreasing"
            ),
            "api_monotone_non_increasing": _require_strict_bool(
                c7["api_monotone_non_increasing"], "c7.api_monotone_non_increasing"
            ),
            "max_sulfur_step_wt_pct_per_min": c7_max_s_step,
            "max_api_step_per_min": c7_max_api_step,
            "final_sulfur_wt_pct": c7_final_s,
            "final_api_gravity": c7_final_api,
            "target_sgc_api_gravity": c7_target_api,
            "target_sgc_sulfur_wt_pct": c7_target_s,
        },
        "c8": {
            "register_rule": c8["register_rule"],
            "validation_tier": c8["validation_tier"],
            "passed": _require_strict_bool(c8["passed"], "c8.passed"),
            "bounds": dict(c8["bounds"]),
            "grid_shape": c8_grid_ints,
            "all_cell_centers_tested": c8_centers,
            "max_vf_abs_error": c8_metrics["max_vf_abs_error"],
            "max_enthalpy_span_error": c8_metrics["max_enthalpy_span_error"],
            "median_density_rel_error": c8_metrics["median_density_rel_error"],
            "p95_density_rel_error": c8_metrics["p95_density_rel_error"],
            "max_density_rel_error_at_bubble_knee": c8_metrics["max_density_rel_error_at_bubble_knee"],
            "non_finite_refused": _require_strict_bool(c8["non_finite_refused"], "c8.non_finite_refused"),
            "out_of_box_t_refused": _require_strict_bool(c8["out_of_box_t_refused"], "c8.out_of_box_t_refused"),
            "out_of_box_p_refused": _require_strict_bool(c8["out_of_box_p_refused"], "c8.out_of_box_p_refused"),
            "vf_monotone_in_T": _require_strict_bool(c8["vf_monotone_in_T"], "c8.vf_monotone_in_T"),
            "vf_monotone_in_P": _require_strict_bool(c8["vf_monotone_in_P"], "c8.vf_monotone_in_P"),
        },
    }


# ---------------------------------------------------------------------------
# 7. 720-minute conserved-mixture replay from both permitted starts
# ---------------------------------------------------------------------------


def replay_crude_switch_mixture(
    *,
    initial_feeder: int = 1,
    duration_minutes: int = 720,
    ramp_start_min: int = 120,
    ramp_duration_min: int = 60,
    header_tau_min: float = 45.0,
    nominal_charge_bbl_per_day: float = 180_000.0,
    use_conserved_outlet: bool = True,
    inject_fault: str | None = None,
    rel_tol: float = 1e-9,
    vintage_path: Path = DEFAULT_EQUINOR_VINTAGE_PATH,
    evidence_path: Path = DEFAULT_WM3_EVIDENCE_PATH,
    verify_manifest: bool = True,
) -> dict[str, Any]:
    """Replay the 720-minute Mars/Bakken -> SGC crude switch tracking conserved outlet mixture.

    When `use_conserved_outlet=False`, replays the legacy scheduled-grade bug (feeding `alpha`
    instead of `f_to_out` to downstream cut yields and consumers) so minute 180 reproduces the
    exact VR discrepancy (~0.064109).
    """
    from generators.equinor_assay_ingest import canonical_json_sha256
    from generators.wm3_plantwide_aging import (
        PO19TankCertAndCrudeSwitchSM,
        _sum_streams,
        bbl_to_mass_kg,
        blend_assays_by_mass,
        compute_cdu_independent_product_streams,
        load_equinor_observed_assays,
    )

    init_f = require_exact_int(initial_feeder, "initial_feeder")
    if init_f not in (1, 2):
        raise ValueError(f"initial_feeder must be 1 or 2, got {initial_feeder!r}")
    initial_feeder = init_f
    dur = require_exact_int(duration_minutes, "duration_minutes")
    r_start = require_exact_int(ramp_start_min, "ramp_start_min")
    r_dur = require_exact_int(ramp_duration_min, "ramp_duration_min")
    nominal_charge_bbl_per_day = require_positive_real(nominal_charge_bbl_per_day, "nominal_charge_bbl_per_day")
    if not (0 < r_start < r_start + r_dur < dur):
        raise ValueError("Invalid transient ramp schedule")
    tau = require_positive_real(header_tau_min, "header_tau_min")
    valid_faults = (None, "corrupt_cut", "swap_destinations", "alter_quality_status", "bypass_direct_flash")
    if inject_fault not in valid_faults:
        raise ValueError(f"Unknown inject_fault: {inject_fault!r}")

    raw_vintage = json.loads(vintage_path.read_text(encoding="utf-8"))
    c7_c8 = load_registered_c7_c8_limits(evidence_path=evidence_path, verify_digest=verify_manifest)
    if not (
        c7_c8["c7"]["passed"]
        and c7_c8["c7"]["chsno_balance_passed"]
        and c7_c8["c7"]["sulfur_monotone_non_decreasing"]
        and c7_c8["c7"]["api_monotone_non_increasing"]
        and c7_c8["c8"]["passed"]
        and c7_c8["c8"]["non_finite_refused"]
        and c7_c8["c8"]["out_of_box_t_refused"]
        and c7_c8["c8"]["out_of_box_p_refused"]
        and c7_c8["c8"]["vf_monotone_in_T"]
        and c7_c8["c8"]["vf_monotone_in_P"]
    ):
        raise ValueError(
            f"Registered WM-3 C7/C8 limits and refusal guards must all pass before replay: "
            f"c7={c7_c8['c7']['passed']!r}, chsno={c7_c8['c7']['chsno_balance_passed']!r}, "
            f"c8={c7_c8['c8']['passed']!r}"
        )
    c8_bounds = c7_c8["c8"]["bounds"]
    probe_minute = r_start + r_dur
    if verify_manifest:
        expected_sha = raw_vintage.get("manifest_sha256")
        computed_sha = canonical_json_sha256(raw_vintage, exclude_key="manifest_sha256")
        if expected_sha != computed_sha:
            raise ValueError(
                f"Equinor vintage manifest SHA-256 mismatch at {vintage_path}: "
                f"expected {expected_sha!r}, got {computed_sha!r}"
            )
    assays = load_equinor_observed_assays(vintage_path)

    from_tank = initial_feeder
    to_tank = 2 if initial_feeder == 1 else 1
    from_assay = blend_assays_by_mass([(assays["mars"], 0.5), (assays["bakken"], 0.5)])
    to_assay = assays["southern_green_canyon"]

    raw_assays = dict(raw_vintage["assays"])
    # Synthetic fixture receipt timestamps strictly >= Equinor issue_date
    d03_mars = build_d03_assay_record(
        raw_assays["mars"],
        assay_revision=1,
        received_at_utc="2025-04-29T00:00:00Z",
        received_at_provenance_class="SCENARIO_ASSUMPTION",
        custody="EQUINOR-PUBLIC-VINTAGE",
        retest_reason=None,
    )
    d03_bakken = build_d03_assay_record(
        raw_assays["bakken"],
        assay_revision=1,
        received_at_utc="2022-10-26T00:00:00Z",
        received_at_provenance_class="SCENARIO_ASSUMPTION",
        custody="EQUINOR-PUBLIC-VINTAGE",
        retest_reason=None,
    )
    d03_sgc = build_d03_assay_record(
        raw_assays["southern_green_canyon"],
        assay_revision=1,
        received_at_utc="2025-09-12T00:00:00Z",
        received_at_provenance_class="SCENARIO_ASSUMPTION",
        custody="EQUINOR-PUBLIC-VINTAGE",
        retest_reason=None,
    )
    duration_minutes = dur
    ramp_start_min = r_start
    ramp_duration_min = r_dur
    assay_revisions = {
        d03_mars["assay_id"]: d03_mars["assay_revision"],
        d03_bakken["assay_id"]: d03_bakken["assay_revision"],
        d03_sgc["assay_id"]: d03_sgc["assay_revision"],
    }

    po19 = PO19TankCertAndCrudeSwitchSM(initial_feeder=initial_feeder)
    po19.finish_receive(to_tank)
    po19.take_sample(to_tank)
    po19.assay_result(to_tank, pass_spec=True)

    m_dot_kg_per_min = bbl_to_mass_kg(nominal_charge_bbl_per_day, from_assay.sg_60_60) / 1440.0
    holdup_mass_kg = m_dot_kg_per_min * tau
    m_holdup = {sp: holdup_mass_kg * from_assay.element_vector[sp] for sp in ELEMENTS_CHSNO}
    m_holdup_init = dict(m_holdup)
    m_holdup_delta = {sp: 0.0 for sp in ELEMENTS_CHSNO}
    m_from_kg = holdup_mass_kg
    m_to_kg = 0.0

    in_tot = {sp: 0.0 for sp in ELEMENTS_CHSNO}
    out_tot = {sp: 0.0 for sp in ELEMENTS_CHSNO}

    decay = math.exp(-1.0 / tau)
    one_minus_decay = -math.expm1(-1.0 / tau)

    window_start = max(0, ramp_start_min - 1)
    window_end = min(duration_minutes - 1, ramp_start_min + ramp_duration_min + 60)
    window_trace: list[dict[str, Any]] = []
    minute_180_record: dict[str, Any] | None = None
    probe_record: dict[str, Any] | None = None
    all_window_consistent = True

    s_out_series: list[float] = []
    api_out_series: list[float] = []

    for minute in range(duration_minutes):
        if minute == ramp_start_min - 1:
            po19.line_up_switch(from_tank=from_tank, to_tank=to_tank)
        if minute == ramp_start_min:
            po19.open_incoming_overlap()
        if minute == ramp_start_min + ramp_duration_min:
            po19.complete_switch()

        if minute < ramp_start_min:
            schedule_alpha = 0.0
        elif minute < ramp_start_min + ramp_duration_min:
            u = (minute - ramp_start_min + 0.5) / ramp_duration_min
            schedule_alpha = 0.5 * (1.0 - math.cos(math.pi * u))
        else:
            schedule_alpha = 1.0

        inv_step = cstr_outlet_step_fractions(
            m_from_kg,
            m_to_kg,
            m_dot_kg_per_min,
            holdup_mass_kg,
            schedule_alpha,
            dt_min=1.0,
        )
        m_from_kg = inv_step["m_from_next_kg"]
        m_to_kg = inv_step["m_to_next_kg"]
        f_to_out = inv_step["f_to_out"]
        f_from_out = inv_step["f_from_out"]

        x_step = 1.0 / tau
        header_out_sp: dict[str, float] = {}
        for sp in ELEMENTS_CHSNO:
            w_in = (1.0 - schedule_alpha) * from_assay.element_vector[sp] + schedule_alpha * to_assay.element_vector[sp]
            m_in_step = m_dot_kg_per_min * w_in
            m_eq = holdup_mass_kg * w_in
            m_prev = m_holdup[sp]
            if x_step == 0.0:
                # Exact x -> 0+ physical limit when 1/tau underflows to 0.0
                header_out_sp[sp] = m_dot_kg_per_min * (m_prev / holdup_mass_kg)
                dm_sp = m_in_step - header_out_sp[sp]
            else:
                # Compute outlet mass independently via the analytical CSTR integral (never m_in_step - dm_sp)
                header_out_sp[sp] = _cstr_outlet_integral_mass(m_prev, m_eq, x_step)
                dm_sp = (m_eq - m_prev) * one_minus_decay
            m_holdup_delta[sp] += dm_sp
            m_holdup_raw = m_holdup_init[sp] + m_holdup_delta[sp]
            if m_holdup_raw < 0.0:
                # Exact zero-cancellation assignment: clamped inventory is 0.0, so net change is -m_holdup_init
                m_holdup_delta[sp] = -m_holdup_init[sp]
                m_holdup[sp] = 0.0
            else:
                m_holdup[sp] = m_holdup_raw
            in_tot[sp] += m_in_step

        s_out_wt_pct = 100.0 * header_out_sp["S"] / header_out_sp["mass"]
        s_holdup_wt_pct = 100.0 * m_holdup["S"] / m_holdup["mass"]
        v_spec_out = (f_from_out / from_assay.sg_60_60) + (f_to_out / to_assay.sg_60_60)
        sg_out = 1.0 / v_spec_out
        api_out = (141.5 / sg_out) - 131.5

        s_out_series.append(s_out_wt_pct)
        api_out_series.append(api_out)

        # Conserved outlet fraction drives ALL downstream consumers; legacy baseline injects `schedule_alpha`
        f_mix = f_to_out if use_conserved_outlet else schedule_alpha
        blend_cuts = blend_cut_yields(from_assay.cut_yields_wt_frac, to_assay.cut_yields_wt_frac, f_mix)
        cdu_streams = compute_cdu_independent_product_streams(header_out_sp, blend_cuts)
        step_out_sp = _sum_streams(cdu_streams)
        for sp in ELEMENTS_CHSNO:
            out_tot[sp] += step_out_sp[sp]

        if window_start <= minute <= window_end:
            canonical_cuts = blend_cut_yields(from_assay.cut_yields_wt_frac, to_assay.cut_yields_wt_frac, f_to_out)
            canonical_v_spec = (f_from_out / from_assay.sg_60_60) + (f_to_out / to_assay.sg_60_60)
            canonical_s_wt_pct = 100.0 * (f_from_out * from_assay.s_wt_frac + f_to_out * to_assay.s_wt_frac)
            quality_status = "CERTIFIED_MIXED_OUTLET"
            expected_destinations = {
                "FCC-4A": "FCC-4A",
                "HCU-4B": "HCU-4B",
            }
            cdu_cuts_for_consumer = list(blend_cuts)
            fcc_dest = "FCC-4A"
            hcu_dest = "HCU-4B"
            consumer_quality = quality_status
            phase_dist_probe = 0.02 if minute == probe_minute else 0.20
            flash_decision = select_flash_mode(
                560.0,
                12.0e5,
                t_min_k=c8_bounds["t_min_k"],
                t_max_k=c8_bounds["t_max_k"],
                p_min_pa=c8_bounds["p_min_pa"],
                p_max_pa=c8_bounds["p_max_pa"],
                phase_distance=phase_dist_probe,
            )
            executed_flash_mode = flash_decision["mode"]

            if minute == probe_minute and inject_fault == "corrupt_cut":
                # Keep sum == 1.0 and len == 7 while corrupting VACUUM_RESIDUE and AGO
                cdu_cuts_for_consumer[4] -= 0.01
                cdu_cuts_for_consumer[6] += 0.01
            elif minute == probe_minute and inject_fault == "swap_destinations":
                # Keep destination count == 2 while swapping FCC-4A and HCU-4B
                fcc_dest = "HCU-4B"
                hcu_dest = "FCC-4A"
            elif minute == probe_minute and inject_fault == "alter_quality_status":
                consumer_quality = "QUALITY_HOLD"
            elif minute == probe_minute and inject_fault == "bypass_direct_flash":
                executed_flash_mode = "TABULATED_LOOKUP"

            v_spec_downstream = ((1.0 - f_mix) / from_assay.sg_60_60) + (f_mix / to_assay.sg_60_60)
            s_wt_pct_downstream = 100.0 * ((1.0 - f_mix) * from_assay.s_wt_frac + f_mix * to_assay.s_wt_frac)
            vgo_mass_kg = cdu_streams["VGO"]["mass"]
            consumers = [
                {
                    "consumer": "CDU-100",
                    "f_to_out": f_mix,
                    "f_from_out": 1.0 - f_mix,
                    "cut_yields_wt_frac": cdu_cuts_for_consumer,
                    "v_spec_out": v_spec_downstream,
                    "s_out_wt_pct": s_wt_pct_downstream,
                    "quality_status": quality_status,
                    "assay_revisions": assay_revisions,
                    "schedule_alpha": schedule_alpha,
                },
                {
                    "consumer": "TREATMENT",
                    "f_to_out": f_mix,
                    "f_from_out": 1.0 - f_mix,
                    "v_spec_out": v_spec_downstream,
                    "s_out_wt_pct": s_wt_pct_downstream,
                    "quality_status": quality_status,
                    "assay_revisions": assay_revisions,
                    "schedule_alpha": schedule_alpha,
                },
                {
                    "consumer": "FCC-4A",
                    "f_to_out": f_mix,
                    "f_from_out": 1.0 - f_mix,
                    "destination": fcc_dest,
                    "feed_mass_kg": 0.375 * vgo_mass_kg,
                    "v_spec_out": v_spec_downstream,
                    "s_out_wt_pct": s_wt_pct_downstream,
                    "quality_status": quality_status,
                    "assay_revisions": assay_revisions,
                },
                {
                    "consumer": "HCU-4B",
                    "f_to_out": f_mix,
                    "f_from_out": 1.0 - f_mix,
                    "destination": hcu_dest,
                    "feed_mass_kg": 0.625 * vgo_mass_kg,
                    "v_spec_out": v_spec_downstream,
                    "s_out_wt_pct": s_wt_pct_downstream,
                    "quality_status": quality_status,
                    "assay_revisions": assay_revisions,
                },
                {
                    "consumer": "FLASH-ZONE",
                    "f_to_out": f_mix,
                    "f_from_out": 1.0 - f_mix,
                    "v_spec_out": v_spec_downstream,
                    "s_out_wt_pct": s_wt_pct_downstream,
                    "flash_decision": flash_decision,
                    "executed_flash_mode": executed_flash_mode,
                    "quality_status": quality_status,
                    "assay_revisions": assay_revisions,
                },
                {
                    "consumer": "QUALITY-ELIGIBILITY",
                    "f_to_out": f_mix,
                    "f_from_out": 1.0 - f_mix,
                    "v_spec_out": v_spec_downstream,
                    "s_out_wt_pct": s_wt_pct_downstream,
                    "quality_status": consumer_quality,
                    "assay_revisions": assay_revisions,
                    "schedule_alpha": schedule_alpha,
                },
            ]
            canonical = {
                "f_to_out": f_to_out,
                "f_from_out": f_from_out,
                "cut_yields_wt_frac": canonical_cuts,
                "cut_consumers": ("CDU-100",),
                "required_consumers": (
                    "CDU-100",
                    "TREATMENT",
                    "FCC-4A",
                    "HCU-4B",
                    "FLASH-ZONE",
                    "QUALITY-ELIGIBILITY",
                ),
                "v_spec_out": canonical_v_spec,
                "s_out_wt_pct": canonical_s_wt_pct,
                "vgo_mass_kg": header_out_sp["mass"] * canonical_cuts[5],
                "quality_status": quality_status,
                "expected_destinations": expected_destinations,
                "assay_revisions": assay_revisions,
            }
            consistency = check_outlet_mixture_consistent(canonical, consumers, rel_tol=rel_tol)
            flash_enforced = verify_flash_decision_enforced(flash_decision, executed_flash_mode)
            if not (consistency["passed"] and flash_enforced):
                all_window_consistent = False

            vr_scheduled = (
                (1.0 - schedule_alpha) * from_assay.cut_yields_wt_frac[6]
                + schedule_alpha * to_assay.cut_yields_wt_frac[6]
            )
            vr_mixed = canonical_cuts[6]
            step_rec = {
                "minute": minute,
                "schedule_alpha": schedule_alpha,
                "f_to_out": f_to_out,
                "f_from_out": f_from_out,
                "f_to_holdup_end": inv_step["f_to_holdup_end"],
                "out_from_kg": inv_step["out_from_kg"],
                "out_to_kg": inv_step["out_to_kg"],
                "s_out_wt_pct": s_out_wt_pct,
                "s_holdup_wt_pct": s_holdup_wt_pct,
                "api_out": api_out,
                "v_spec_out": v_spec_out,
                "vr_scheduled": vr_scheduled,
                "vr_mixed": vr_mixed,
                "vr_delta_scheduled_minus_mixed": vr_scheduled - vr_mixed,
                "provenance_class": "DERIVED",
                "assay_provenance_class": "OBSERVED",
                "assay_revisions": assay_revisions,
                "d03_estimated_flags": {
                    "mars": d03_mars["estimated_flags"],
                    "bakken": d03_bakken["estimated_flags"],
                    "southern_green_canyon": d03_sgc["estimated_flags"],
                },
                "po19_switch_state": po19.state.switch_state,
                "po19_switch_age": po19.state.switch_age,
                "consumers": consumers,
                "canonical": canonical,
                "consistency": consistency,
                "flash_decision": flash_decision,
                "executed_flash_mode": executed_flash_mode,
                "flash_enforced": flash_enforced,
            }
            window_trace.append(step_rec)
            if minute == 180:
                minute_180_record = step_rec
            if minute == probe_minute:
                probe_record = step_rec

    accum_tot = dict(m_holdup_delta)
    max_rel_residual_by_species: dict[str, float] = {}
    for sp in ELEMENTS_CHSNO:
        denom = max(abs(in_tot[sp]), 1e-12)
        max_rel_residual_by_species[sp] = abs((in_tot[sp] - out_tot[sp]) - accum_tot[sp]) / denom

    s_monotone = all(s_out_series[i + 1] >= s_out_series[i] - 1e-12 for i in range(len(s_out_series) - 1))
    api_monotone = all(api_out_series[i + 1] <= api_out_series[i] + 1e-12 for i in range(len(api_out_series) - 1))

    return {
        "initial_feeder": initial_feeder,
        "from_tank": from_tank,
        "to_tank": to_tank,
        "use_conserved_outlet": use_conserved_outlet,
        "inject_fault": inject_fault,
        "duration_minutes": duration_minutes,
        "window_range": [window_start, window_end],
        "window_trace": window_trace,
        "probe_minute": probe_minute,
        "probe_record": probe_record,
        "minute_180": minute_180_record,
        "all_window_consistent": all_window_consistent,
        "chsno_max_rel_residual_by_species": max_rel_residual_by_species,
        "chsno_closed_within_1e9": all(v <= 1e-9 for v in max_rel_residual_by_species.values()),
        "sulfur_out_monotone_non_decreasing": s_monotone,
        "api_out_monotone_non_increasing": api_monotone,
        "po19_final_state": asdict(po19.state),
        "po19_history": list(po19.history),
        "po19_invariants": po19.check_invariants(),
        "assay_revisions": assay_revisions,
        "d03_records": {
            "mars": d03_mars,
            "bakken": d03_bakken,
            "southern_green_canyon": d03_sgc,
        },
    }


def _mutate_po19_graph_swap_successors(graph: Mapping[str, Any]) -> dict[str, Any]:
    """Swap targets of two OK transitions with identical aggregate counts."""
    edges = dict(graph["edges"])
    ok_keys = sorted(k for k, v in edges.items() if v[0] == "OK")
    pair = None
    for i, k1 in enumerate(ok_keys):
        t1 = edges[k1][1]
        for k2 in ok_keys[i + 1 :]:
            t2 = edges[k2][1]
            if t1 != t2:
                pair = (k1, k2)
                break
        if pair is not None:
            break
    if pair is None:
        raise RuntimeError("Could not find two distinct OK edges to swap")
    k1, k2 = pair
    v1, v2 = edges[k1], edges[k2]
    edges[k1] = v2
    edges[k2] = v1
    return {**graph, "edges": edges}


def _mutate_po19_graph_permit_forbidden(graph: Mapping[str, Any]) -> dict[str, Any]:
    """Flip one REFUSED action into OK pointing to an existing reachable state."""
    edges = dict(graph["edges"])
    refused_key = next(k for k in sorted(edges) if edges[k][0] == "REFUSED")
    target = graph["states"][0]
    edges[refused_key] = ("OK", target)
    return {
        **graph,
        "edges": edges,
        "transition_count": graph["transition_count"] + 1,
        "refusal_count": graph["refusal_count"] - 1,
    }


def _mutate_po19_graph_add_active_cycle(graph: Mapping[str, Any]) -> dict[str, Any]:
    """Introduce a self-loop on an active `LINED_UP` state via `switch_equalize_hold`."""
    edges = dict(graph["edges"])
    active_key = next(
        k
        for k in sorted(edges)
        if k[0][11] == "LINED_UP" and k[1] == "switch_equalize_hold" and edges[k][0] == "OK"
    )
    edges[active_key] = ("OK", active_key[0])
    return {**graph, "edges": edges}


def run_j23_verification_bundle() -> dict[str, Any]:
    """Run baseline failing replay, both passing controls, PO-19 graph, and mutation checks."""
    baseline = replay_crude_switch_mixture(initial_feeder=1, use_conserved_outlet=False)
    control_1 = replay_crude_switch_mixture(initial_feeder=1, use_conserved_outlet=True)
    control_2 = replay_crude_switch_mixture(initial_feeder=2, use_conserved_outlet=True)

    mut_cut = replay_crude_switch_mixture(initial_feeder=1, use_conserved_outlet=True, inject_fault="corrupt_cut")
    mut_dest = replay_crude_switch_mixture(initial_feeder=1, use_conserved_outlet=True, inject_fault="swap_destinations")
    mut_qual = replay_crude_switch_mixture(initial_feeder=1, use_conserved_outlet=True, inject_fault="alter_quality_status")
    mut_flash = replay_crude_switch_mixture(initial_feeder=1, use_conserved_outlet=True, inject_fault="bypass_direct_flash")

    graph = build_po19_labelled_graph()
    indep_graph = build_po19_independent_labelled_graph()
    diff_indep = diff_po19_labelled_graphs(indep_graph, graph)
    diff_swap = diff_po19_labelled_graphs(graph, _mutate_po19_graph_swap_successors(graph))
    diff_forb = diff_po19_labelled_graphs(graph, _mutate_po19_graph_permit_forbidden(graph))
    diff_cyc = diff_po19_labelled_graphs(graph, _mutate_po19_graph_add_active_cycle(graph))
    bogus_edges = dict(graph["edges"])
    sample_edge_k = next(iter(sorted(bogus_edges)))
    bogus_edges[sample_edge_k] = ("BOGUS", bogus_edges[sample_edge_k][1])
    diff_bogus = diff_po19_labelled_graphs(graph, {**graph, "edges": bogus_edges})

    c7_c8 = load_registered_c7_c8_limits()
    return {
        "first_failing_example": {
            "minute": 180,
            "schedule_alpha": baseline["minute_180"]["schedule_alpha"],
            "f_to_out": baseline["minute_180"]["f_to_out"],
            "s_out_wt_pct": baseline["minute_180"]["s_out_wt_pct"],
            "s_holdup_wt_pct": baseline["minute_180"]["s_holdup_wt_pct"],
            "vr_scheduled": baseline["minute_180"]["vr_scheduled"],
            "vr_mixed": baseline["minute_180"]["vr_mixed"],
            "vr_delta": baseline["minute_180"]["vr_delta_scheduled_minus_mixed"],
            "consistency_passed": baseline["minute_180"]["consistency"]["passed"],
            "mismatch_count": len(baseline["minute_180"]["consistency"]["mismatches"]),
        },
        "passing_controls": {
            "initial_feeder_1": {
                "all_window_consistent": control_1["all_window_consistent"],
                "max_rel_diff_min180": control_1["minute_180"]["consistency"]["max_rel_diff"],
                "chsno_closed_within_1e9": control_1["chsno_closed_within_1e9"],
                "sulfur_out_monotone": control_1["sulfur_out_monotone_non_decreasing"],
                "api_out_monotone": control_1["api_out_monotone_non_increasing"],
            },
            "initial_feeder_2": {
                "all_window_consistent": control_2["all_window_consistent"],
                "max_rel_diff_min180": control_2["minute_180"]["consistency"]["max_rel_diff"],
                "chsno_closed_within_1e9": control_2["chsno_closed_within_1e9"],
                "sulfur_out_monotone": control_2["sulfur_out_monotone_non_decreasing"],
                "api_out_monotone": control_2["api_out_monotone_non_increasing"],
            },
        },
        "po19_labelled_graph": {
            "state_count": graph["state_count"],
            "transition_count": graph["transition_count"],
            "refusal_count": graph["refusal_count"],
            "depth_counts": graph["depth_counts"],
            "max_depth": graph["max_depth"],
            "terminal_by_age_4": graph["terminal_by_age_4"],
            "active_cycle_count": len(graph["active_cycles"]),
            "invariants_held": graph["invariants_held"],
            "independent_quint_rules_match": diff_indep["passed"],
        },
        "mutation_checks": {
            "corrupt_cut_detected": not mut_cut["minute_180"]["consistency"]["passed"],
            "swap_destinations_detected": not mut_dest["minute_180"]["consistency"]["passed"],
            "alter_quality_status_detected": not mut_qual["minute_180"]["consistency"]["passed"],
            "bypass_direct_flash_detected": not mut_flash["minute_180"]["flash_enforced"],
            "po19_swapped_successors_detected": (not diff_swap["passed"]) and bool(diff_swap["differences"]["swapped_successors"]),
            "po19_permitted_forbidden_detected": (not diff_forb["passed"]) and bool(diff_forb["differences"]["newly_permitted_forbidden_actions"]),
            "po19_active_cycle_detected": (not diff_cyc["passed"]) and bool(diff_cyc["differences"]["active_cycles"]),
            "po19_bogus_status_detected": (not diff_bogus["passed"]) and bool(diff_bogus["differences"]["invalid_edge_statuses"]),
        },
        "c7_c8_limits": c7_c8,
    }
