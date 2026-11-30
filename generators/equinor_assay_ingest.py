#!/usr/bin/env python3
"""Public Equinor Crude Assay Ingestion & Pinned OBSERVED Vintage Builder (ADR-0070, ADR-0076 D-10).

Downloads, parses, and pins official public Equinor Excel crude oil assays
(Mars, Bakken, and Southern Green Canyon Blend) from https://www.equinor.com/energy/crude-oil-assays
as secret-free OBSERVED vintages, optionally uploading the raw Excel artifacts and
manifest to the operational Cloudflare R2 bucket (`pearland-petroleum-corp`) via `cf`.

Provenance discipline (AGENTS.md):
- Directly parsed Equinor Summary sheet fields (API gravity, density @ 15 C, total sulfur,
  total nitrogen, micro carbon residue / CCR, Ni, V, TAN, RVP, C1-C4 molecules, and all 13
  non-overlapping atmospheric + vacuum TBP cut yields/properties) are classed `OBSERVED`.
- 7-cut CDU aggregation (`LPG`, `LSR`, `HEAVY_NAPHTHA`, `KEROSENE`, `AGO`, `VGO`,
  `VACUUM_RESIDUE`), stoichiometric IBP-C4 hydrogen, whole-crude hydrogen aggregation,
  elemental carbon closure `C = 1 - (H + S + N + O)`, and MCR-based fouling multiplier are
  classed `DERIVED`.
- Vacuum-residue (`550-FBP`) hydrogen (not tabulated in Equinor Summary) and elemental oxygen
  (estimated from observed TAN with a petroleum floor) are explicitly classed `ESTIMATED`.

Hidden-truth bucket `pearland-petroleum-hidden` is refused fail-closed (`ADR-0057`).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
import math
from pathlib import Path
import subprocess
import tempfile
from typing import Any, Callable, Mapping, Sequence
import urllib.request
import warnings

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_VINTAGE_PATH = REPO_ROOT / "fixtures" / "golden" / "equinor_crude_assays_vintage.json"
DEFAULT_OPERATIONAL_BUCKET = "pearland-petroleum-corp"
ALLOWED_OPERATIONAL_BUCKETS: frozenset[str] = frozenset({DEFAULT_OPERATIONAL_BUCKET})
EQUINOR_PORTAL_URL = "https://www.equinor.com/energy/crude-oil-assays"
GENERATOR_VERSION = "wm3-equinor-assay-ingest-1.1.0"

XLSX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# Official public Equinor Excel assay catalog (verified & SHA-256 pinned 2026-11-29 from EQUINOR_PORTAL_URL)
EQUINOR_ASSAY_CATALOG: tuple[dict[str, str], ...] = (
    {
        "assay_key": "bakken",
        "assay_id": "EQUINOR-OBSERVED-BAKKEN202207",
        "expected_reference": "BAKKEN202207",
        "expected_sha256": "49247f58e4e0241420f221dffa2cc4b6a382db52fdfe25959c82f3fe434d7de9",
        "original_filename": "BAKKEN 2022 07.xlsx",
        "r2_filename": "BAKKEN_2022_07.xlsx",
        "source_url": "https://cdn.sanity.io/files/h61q9gi9/global/5cf361b269686540aa6aff136f19a0262bb2e266.xlsx",
    },
    {
        "assay_key": "mars",
        "assay_id": "EQUINOR-OBSERVED-MARS202503",
        "expected_reference": "MARS202503",
        "expected_sha256": "d1bc26ce7b3df083fc13f43c0baec41f86a9b620c9c4bb624c73d5a580e35bd9",
        "original_filename": "MARS 2025 03.xlsx",
        "r2_filename": "MARS_2025_03.xlsx",
        "source_url": "https://cdn.sanity.io/files/h61q9gi9/global/f0f400e1edbc35ff1cee02febe2446969469f2cf.xlsx",
    },
    {
        "assay_key": "southern_green_canyon",
        "assay_id": "EQUINOR-OBSERVED-SOUTHERNGREENCANYON202508",
        "expected_reference": "SOUTHERNGREENCANYON202508",
        "expected_sha256": "33f33676e06d2f55a816f1194c14f555de3a503f1d43ff940a6c46485607e06a",
        "original_filename": "SOUTHERN GREEN CANYON 2025 08.xlsx",
        "r2_filename": "SOUTHERN_GREEN_CANYON_2025_08.xlsx",
        "source_url": "https://cdn.sanity.io/files/h61q9gi9/global/e1e1bda09e55f7afdd209516d399fe0b546b4cd1.xlsx",
    },
)

# Exact stoichiometric hydrogen mass fractions for light alkanes (IUPAC atomic weights)
_H_WT_FRAC_CH4_C2H6_AVG: float = 0.2250  # midpoint between CH4 (0.2513) and C2H6 (0.2011)
_H_WT_FRAC_C3H8: float = (8.0 * 1.00794) / (3.0 * 12.0107 + 8.0 * 1.00794)
_H_WT_FRAC_C4H10: float = (10.0 * 1.00794) / (4.0 * 12.0107 + 10.0 * 1.00794)
# Stoichiometric carboxylic-acid (-COOH) oxygen mass fraction per 1 mg KOH/g TAN: (2 * MW_O / MW_KOH) * 1e-3
_O_WT_FRAC_PER_TAN_MG_KOH_G: float = (2.0 * 15.9994 / 56.1056) * 1e-3
_O_NON_ACIDIC_BASELINE_WT_FRAC: float = 0.0015  # Low-TAN non-acidic petroleum O floor (Speight 2014 range 0.05-1.5 wt%)

# 13 non-overlapping Equinor Summary TBP cut definitions (excluding col 13 which is 370-FBP atmospheric resid)
EXPECTED_TBP_CUTS: tuple[tuple[int, str, str, str], ...] = (
    (4, "IBP-C4", "IBP", "C4"),
    (5, "C5-65", "C5", "65"),
    (6, "65-100", "65", "100"),
    (7, "100-150", "100", "150"),
    (8, "150-200", "150", "200"),
    (9, "200-250", "200", "250"),
    (10, "250-300", "250", "300"),
    (11, "300-350", "300", "350"),
    (12, "350-370", "350", "370"),
    (14, "370-450", "370", "450"),
    (15, "450-500", "450", "500"),
    (16, "500-550", "500", "550"),
    (17, "550-FBP", "550", "FBP"),
)

# Mapping from the 13 observed Equinor TBP cuts into Refinery A's 7 CDU cuts
CDU_CUT_MAP: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("LPG", ("IBP-C4",)),
    ("LSR", ("C5-65", "65-100")),
    ("HEAVY_NAPHTHA", ("100-150", "150-200")),
    ("KEROSENE", ("200-250",)),
    ("AGO", ("250-300", "300-350", "350-370")),
    ("VGO", ("370-450", "450-500", "500-550")),
    ("VACUUM_RESIDUE", ("550-FBP",)),
)


def canonical_json_sha256(obj: Mapping[str, Any], *, exclude_key: str | None = None) -> str:
    """Compute canonical sorted-key compact JSON SHA-256 digest."""
    payload = {k: v for k, v in obj.items() if k != exclude_key} if exclude_key else obj
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _norm_label(val: Any) -> str:
    return " ".join(str(val or "").strip().split())


def _extract_col_map(ws: Any, key_col: int, val_col: int, r_min: int, r_max: int, *, strip_colon: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for r in range(r_min, min(r_max, ws.max_row) + 1):
        lbl = _norm_label(ws.cell(r, key_col).value)
        if not lbl:
            continue
        if strip_colon:
            lbl = lbl.rstrip(":")
        out[lbl.lower()] = ws.cell(r, val_col).value
    return out


def _as_optional_float(val: Any) -> float | None:
    if val is None:
        return None
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        f = float(val)
    else:
        s = str(val).strip()
        if s in ("", "-", "N/A", "n/a", "<0.1"):
            return None
        try:
            f = float(s)
        except ValueError as exc:
            raise ValueError(f"Could not parse numeric Equinor cell {val!r}") from exc
    if not math.isfinite(f):
        raise ValueError(f"Non-finite numeric value in Equinor assay: {val!r}")
    return f


def _require_float(val: Any, field_name: str, *, min_val: float | None = None, max_val: float | None = None) -> float:
    f = _as_optional_float(val)
    if f is None:
        raise ValueError(f"Required numeric field {field_name!r} missing or non-numeric in Equinor assay")
    if min_val is not None and f < min_val:
        raise ValueError(f"Field {field_name!r}={f} below minimum {min_val}")
    if max_val is not None and f > max_val:
        raise ValueError(f"Field {field_name!r}={f} above maximum {max_val}")
    return f


def _find_row_by_col_label(ws: Any, col: int, target_label: str, r_min: int, r_max: int) -> int:
    target = target_label.lower()
    for r in range(r_min, min(r_max, ws.max_row) + 1):
        if _norm_label(ws.cell(r, col).value).lower() == target:
            return r
    raise ValueError(f"Missing expected label {target_label!r} in column {col} (rows {r_min}..{r_max})")


def parse_equinor_assay_xlsx(
    xlsx_bytes: bytes,
    *,
    assay_id: str,
    expected_reference: str | None = None,
) -> dict[str, Any]:
    """Parse an Equinor `Summary` Excel crude assay into OBSERVED + DERIVED/ESTIMATED WM-3 fields."""
    import openpyxl

    if not xlsx_bytes:
        raise ValueError("Empty Equinor Excel payload")
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=True)
    if "Summary" not in wb.sheetnames:
        raise ValueError(f"Equinor workbook missing 'Summary' sheet (found {wb.sheetnames})")
    ws = wb["Summary"]

    # 1. General information block (cols 2 -> 3, rows 14..29)
    meta_rows = {k: _norm_label(v) for k, v in _extract_col_map(ws, 2, 3, 14, 29, strip_colon=True).items()}
    name = meta_rows.get("name", "")
    reference = meta_rows.get("reference", "")
    traded_crude = meta_rows.get("traded crude", "")
    origin = meta_rows.get("origin", "")
    sample_date = meta_rows.get("sample date", "")
    assay_date = meta_rows.get("assay date", "")
    issue_date = meta_rows.get("issue date", "")
    if not name or not reference:
        raise ValueError(f"Equinor Summary missing Name or Reference (meta={meta_rows})")
    if expected_reference and reference != expected_reference:
        raise ValueError(f"Equinor reference mismatch: expected {expected_reference!r}, got {reference!r}")

    # 2. Whole-crude properties block (cols 13 -> 17, rows 14..30)
    wc_rows = _extract_col_map(ws, 13, 17, 14, 30)
    density_15c = _require_float(wc_rows.get("density @ 15°c (g/cc)"), "density_15c_g_cc", min_val=0.65, max_val=1.10)
    api_gravity = _require_float(wc_rows.get("api gravity"), "api_gravity", min_val=5.0, max_val=70.0)
    total_sulphur_wt_pct = _require_float(wc_rows.get("total sulphur (% wt)"), "total_sulphur_wt_pct", min_val=0.0, max_val=10.0)
    total_nitrogen_ppm = _require_float(wc_rows.get("total nitrogen (ppm)"), "total_nitrogen_ppm", min_val=0.0, max_val=20000.0)
    nickel_ppm = _require_float(wc_rows.get("nickel (ppm)"), "nickel_ppm", min_val=0.0, max_val=500.0)
    vanadium_ppm = _require_float(wc_rows.get("vanadium (ppm)"), "vanadium_ppm", min_val=0.0, max_val=2000.0)
    pour_point_c = _as_optional_float(wc_rows.get("pour point (°c)"))
    visc_20c = _as_optional_float(wc_rows.get("viscosity @ 20°c (cst)"))
    visc_40c = _as_optional_float(wc_rows.get("viscosity @ 40°c (cst)"))
    raw_tan_val = wc_rows.get("total acid number (mgkoh/g)")
    tan_mg_koh_g = _as_optional_float(raw_tan_val)
    mercaptan_s_ppm = _as_optional_float(wc_rows.get("mercaptan sulphur (ppm)"))
    h2s_ppm = _as_optional_float(wc_rows.get("hydrogen sulphide (ppm)"))
    rvp_psi = _as_optional_float(wc_rows.get("reid vapour pressure (psi)"))

    # 3. Light molecules block (cols 8 -> 12, rows 14..29)
    mol_rows = {k: _as_optional_float(v) for k, v in _extract_col_map(ws, 8, 12, 14, 29).items()}
    c1_c2_wt_pct = _require_float(mol_rows.get("methane + ethane"), "methane + ethane", min_val=0.0, max_val=5.0)
    c3_wt_pct = _require_float(mol_rows.get("propane"), "propane", min_val=0.0, max_val=10.0)
    ic4_wt_pct = _require_float(mol_rows.get("isobutane"), "isobutane", min_val=0.0, max_val=10.0)
    nc4_wt_pct = _require_float(mol_rows.get("n-butane"), "n-butane", min_val=0.0, max_val=15.0)

    # 4. Cut data table (rows 32..94)
    r_start = _find_row_by_col_label(ws, 2, "Start (°C)", 32, 42)
    r_end = _find_row_by_col_label(ws, 2, "End (°C)", 33, 43)
    r_yield = _find_row_by_col_label(ws, 2, "Yield (% wt)", 36, 46)
    r_dens = _find_row_by_col_label(ws, 2, "Density @ 15°C (g/cc)", 38, 48)
    r_api = _find_row_by_col_label(ws, 2, "API Gravity", 39, 49)
    r_uopk = _find_row_by_col_label(ws, 2, "UOPK", 40, 50)
    r_s = _find_row_by_col_label(ws, 2, "Total Sulphur (% wt)", 44, 54)
    r_n = _find_row_by_col_label(ws, 2, "Total Nitrogen (ppm)", 46, 56)
    r_h = _find_row_by_col_label(ws, 2, "Hydrogen (% wt)", 70, 82)
    r_mcr = _find_row_by_col_label(ws, 2, "Micro Carbon Residue (% wt)", 76, 88)
    r_rcr = _find_row_by_col_label(ws, 2, "Rams. Carbon Residue (% wt)", 77, 89)

    mcr_wt_pct = _require_float(ws.cell(r_mcr, 3).value, "micro_carbon_residue_wt_pct", min_val=0.0, max_val=30.0)
    rcr_wt_pct = _as_optional_float(ws.cell(r_rcr, 3).value)

    observed_cuts: list[dict[str, Any]] = []
    cut_by_label: dict[str, dict[str, Any]] = {}
    for col, cut_label, exp_start, exp_end in EXPECTED_TBP_CUTS:
        got_start = _norm_label(ws.cell(r_start, col).value)
        got_end = _norm_label(ws.cell(r_end, col).value)
        if got_start != exp_start or got_end != exp_end:
            raise ValueError(
                f"Equinor cut header mismatch at col {col}: expected {exp_start}-{exp_end}, got {got_start}-{got_end}"
            )
        y_wt = _require_float(ws.cell(r_yield, col).value, f"cut_{cut_label}_yield_wt_pct", min_val=0.0, max_val=100.0)
        rec = {
            "cut_label": cut_label,
            "start_c": got_start,
            "end_c": got_end,
            "yield_wt_pct": round(y_wt, 6),
            "density_15c_g_cc": _as_optional_float(ws.cell(r_dens, col).value),
            "api_gravity": _as_optional_float(ws.cell(r_api, col).value),
            "uopk": _as_optional_float(ws.cell(r_uopk, col).value),
            "sulphur_wt_pct": _as_optional_float(ws.cell(r_s, col).value),
            "nitrogen_ppm": _as_optional_float(ws.cell(r_n, col).value),
            "hydrogen_wt_pct": _as_optional_float(ws.cell(r_h, col).value),
        }
        observed_cuts.append(rec)
        cut_by_label[cut_label] = rec

    total_cut_yield_wt_pct = sum(c["yield_wt_pct"] for c in observed_cuts)
    if abs(total_cut_yield_wt_pct - 100.0) > 1e-3:
        raise ValueError(f"Equinor 13-cut yield sum={total_cut_yield_wt_pct:.6f}% != 100.0%")

    # Also cross-check atmospheric resid col 13 (370-FBP) == sum of vacuum cuts (370-450..550-FBP)
    atm_res_wt_pct = _require_float(ws.cell(r_yield, 13).value, "atm_resid_370_fbp_yield_wt_pct", min_val=0.0, max_val=100.0)
    vac_sum_wt_pct = sum(cut_by_label[lbl]["yield_wt_pct"] for lbl in ("370-450", "450-500", "500-550", "550-FBP"))
    if abs(atm_res_wt_pct - vac_sum_wt_pct) > 1e-3:
        raise ValueError(f"Atmospheric resid ({atm_res_wt_pct:.6f}%) != vacuum cut sum ({vac_sum_wt_pct:.6f}%)")

    # 5. Aggregate 13 OBSERVED TBP cuts into Refinery A's 7 CDU cuts (exact zero-loss closure)
    raw_7 = [sum(cut_by_label[lbl]["yield_wt_pct"] for lbl in members) / total_cut_yield_wt_pct for _, members in CDU_CUT_MAP]
    raw_7_rounded = [round(x, 8) for x in raw_7[:-1]]
    raw_7_rounded.append(round(1.0 - sum(raw_7_rounded), 8))
    cdu_7_cuts = {name: val for (name, _), val in zip(CDU_CUT_MAP, raw_7_rounded)}

    # 6. Derive whole-crude hydrogen from observed cut H% (11 cuts), observed C1-C4 molecules (IBP-C4),
    #    and VGO H-vs-density linear extrapolation for 550-FBP vacuum residue H%
    lpg_mol_sum = c1_c2_wt_pct + c3_wt_pct + ic4_wt_pct + nc4_wt_pct
    if lpg_mol_sum <= 0.0:
        raise ValueError("Sum of C1-C4 light molecules must be positive")
    h_ibp_c4_wt_pct = 100.0 * (
        c1_c2_wt_pct * _H_WT_FRAC_CH4_C2H6_AVG
        + c3_wt_pct * _H_WT_FRAC_C3H8
        + (ic4_wt_pct + nc4_wt_pct) * _H_WT_FRAC_C4H10
    ) / lpg_mol_sum

    vr_cut = cut_by_label["550-FBP"]
    vr_rho = _require_float(vr_cut["density_15c_g_cc"], "550-FBP_density_15c_g_cc", min_val=0.85, max_val=1.20)
    # Extrapolate 550-FBP vacuum-residue H wt% from this workbook's own OBSERVED VGO cuts (370-450, 450-500, 500-550)
    vgo_pts = [
        (
            _require_float(cut_by_label[lbl]["density_15c_g_cc"], f"cut_{lbl}_density_15c_g_cc", min_val=0.75, max_val=1.15),
            _require_float(cut_by_label[lbl]["hydrogen_wt_pct"], f"cut_{lbl}_hydrogen_wt_pct", min_val=8.0, max_val=18.0),
        )
        for lbl in ("370-450", "450-500", "500-550")
    ]
    mean_rho = sum(r for r, _ in vgo_pts) / len(vgo_pts)
    mean_h = sum(h for _, h in vgo_pts) / len(vgo_pts)
    denom_rho = sum((r - mean_rho) ** 2 for r, _ in vgo_pts)
    if denom_rho <= 1e-12:
        raise ValueError("Degenerate observed VGO cut densities; cannot extrapolate 550-FBP hydrogen")
    vgo_h_slope = sum((r - mean_rho) * (h - mean_h) for r, h in vgo_pts) / denom_rho
    h_vr_unclamped_wt_pct = mean_h + vgo_h_slope * (vr_rho - mean_rho)
    vr_h_clamped = not (8.0 <= h_vr_unclamped_wt_pct <= 12.5)
    h_vr_est_wt_pct = max(8.0, min(12.5, h_vr_unclamped_wt_pct))
    if vr_h_clamped:
        warnings.warn(
            f"Equinor {assay_id}: extrapolated 550-FBP VR H={h_vr_unclamped_wt_pct:.4f} wt% clamped to {h_vr_est_wt_pct:.4f} wt%",
            RuntimeWarning,
            stacklevel=2,
        )

    h_mass_weighted = 0.0
    for rec in observed_cuts:
        w = rec["yield_wt_pct"] / total_cut_yield_wt_pct
        if rec["cut_label"] == "IBP-C4":
            h_cut = h_ibp_c4_wt_pct
        elif rec["cut_label"] == "550-FBP":
            h_cut = h_vr_est_wt_pct
        else:
            h_cut = _require_float(rec["hydrogen_wt_pct"], f"cut_{rec['cut_label']}_hydrogen_wt_pct", min_val=8.0, max_val=20.0)
        h_mass_weighted += w * (h_cut / 100.0)

    s_wt_frac = round(total_sulphur_wt_pct / 100.0, 8)
    n_wt_frac = round(total_nitrogen_ppm / 1_000_000.0, 8)
    h_wt_frac = round(h_mass_weighted, 8)
    # Elemental oxygen is not reported in Equinor assays: use non-acidic petroleum O floor plus
    # stoichiometric carboxylic-acid O from observed TAN when present (ESTIMATED)
    if tan_mg_koh_g is None:
        o_wt_frac = _O_NON_ACIDIC_BASELINE_WT_FRAC
        raw_tan_str = "" if raw_tan_val is None else str(raw_tan_val).strip()
        if raw_tan_str == "-":
            tan_reason = "whole-crude TAN reported as '-' in Equinor Summary"
        elif not raw_tan_str:
            tan_reason = "whole-crude TAN missing/empty in Equinor Summary"
        else:
            tan_reason = f"whole-crude TAN unreported ({raw_tan_str!r}) in Equinor Summary"
        o_provenance = f"ESTIMATED (0.0015 wt-frac non-acidic petroleum O baseline; {tan_reason})"
    else:
        o_wt_frac = round(
            min(0.0050, max(_O_NON_ACIDIC_BASELINE_WT_FRAC, _O_NON_ACIDIC_BASELINE_WT_FRAC + _O_WT_FRAC_PER_TAN_MG_KOH_G * max(0.0, tan_mg_koh_g))),
            8,
        )
        o_provenance = (
            "ESTIMATED (0.0015 wt-frac non-acidic petroleum O baseline + stoichiometric -COOH oxygen from OBSERVED TAN)"
        )
    c_wt_frac = round(1.0 - (h_wt_frac + s_wt_frac + n_wt_frac + o_wt_frac), 8)
    if c_wt_frac <= 0.70 or c_wt_frac >= 0.95:
        raise ValueError(f"Derived carbon fraction out of physical crude range: {c_wt_frac}")

    # Fouling propensity multiplier derived monotonically from observed MCR/CCR wt% (DERIVED)
    fouling_multiplier = round(0.75 + 0.065 * mcr_wt_pct, 4)

    return {
        "assay_id": assay_id,
        "provenance_class": "OBSERVED",
        "metadata": {
            "name": name,
            "reference": reference,
            "traded_crude": traded_crude,
            "origin": origin,
            "sample_date": sample_date,
            "assay_date": assay_date,
            "issue_date": issue_date,
        },
        "observed_properties": {
            "density_15c_g_cc": round(density_15c, 6),
            "api_gravity": round(api_gravity, 6),
            "total_sulphur_wt_pct": round(total_sulphur_wt_pct, 6),
            "total_nitrogen_ppm": round(total_nitrogen_ppm, 4),
            "micro_carbon_residue_wt_pct": round(mcr_wt_pct, 6),
            "ramsbottom_carbon_residue_wt_pct": round(rcr_wt_pct, 6) if rcr_wt_pct is not None else None,
            "nickel_ppm": round(nickel_ppm, 6),
            "vanadium_ppm": round(vanadium_ppm, 6),
            "pour_point_c": round(pour_point_c, 4) if pour_point_c is not None else None,
            "viscosity_20c_cst": round(visc_20c, 6) if visc_20c is not None else None,
            "viscosity_40c_cst": round(visc_40c, 6) if visc_40c is not None else None,
            "total_acid_number_mg_koh_g": round(tan_mg_koh_g, 6) if tan_mg_koh_g is not None else None,
            "mercaptan_sulphur_ppm": round(mercaptan_s_ppm, 4) if mercaptan_s_ppm is not None else None,
            "hydrogen_sulphide_ppm": round(h2s_ppm, 4) if h2s_ppm is not None else None,
            "reid_vapour_pressure_psi": round(rvp_psi, 4) if rvp_psi is not None else None,
            "light_molecules_wt_pct": {
                "methane_plus_ethane": round(c1_c2_wt_pct, 6),
                "propane": round(c3_wt_pct, 6),
                "isobutane": round(ic4_wt_pct, 6),
                "n_butane": round(nc4_wt_pct, 6),
            },
            "atm_resid_370_fbp_yield_wt_pct": round(atm_res_wt_pct, 6),
            "total_13_cut_yield_wt_pct": round(total_cut_yield_wt_pct, 6),
        },
        "observed_tbp_cuts": observed_cuts,
        "derived_wm3_assay": {
            "assay_id": assay_id,
            "name": f"Equinor {traded_crude or name} ({reference})",
            "api_gravity": round(api_gravity, 6),
            "c_wt_frac": c_wt_frac,
            "h_wt_frac": h_wt_frac,
            "s_wt_frac": s_wt_frac,
            "n_wt_frac": n_wt_frac,
            "o_wt_frac": o_wt_frac,
            "ccr_wt_pct": round(mcr_wt_pct, 6),
            "ni_ppmw": round(nickel_ppm, 6),
            "v_ppmw": round(vanadium_ppm, 6),
            "cut_yields_wt_frac": [cdu_7_cuts[k] for k, _ in CDU_CUT_MAP],
            "cut_yields_by_name": cdu_7_cuts,
            "fouling_multiplier": fouling_multiplier,
            "ibp_c4_derived_h_wt_pct": round(h_ibp_c4_wt_pct, 6),
            "vgo_observed_h_vs_density_slope": round(vgo_h_slope, 4),
            "vr_550_fbp_estimated_h_wt_pct": round(h_vr_est_wt_pct, 6),
            "vr_550_fbp_h_clamped": vr_h_clamped,
        },
        "field_provenance": {
            "api_gravity": "OBSERVED",
            "density_15c_g_cc": "OBSERVED",
            "s_wt_frac": "OBSERVED",
            "n_wt_frac": "OBSERVED",
            "ccr_wt_pct": "OBSERVED (Micro Carbon Residue wt%)",
            "ni_ppmw": "OBSERVED",
            "v_ppmw": "OBSERVED",
            "observed_tbp_cuts": "OBSERVED",
            "cut_yields_wt_frac": "DERIVED (exact zero-loss aggregation of 13 OBSERVED TBP cuts)",
            "h_wt_frac": "DERIVED (11 OBSERVED cut H wt% + DERIVED IBP-C4 stoichiometry + ESTIMATED 550-FBP VR H via linear extrapolation of OBSERVED 370-550 VGO H vs density)",
            "o_wt_frac": o_provenance,
            "c_wt_frac": "DERIVED (exact elemental closure 1 - (H + S + N + O))",
            "fouling_multiplier": "DERIVED (0.75 + 0.065 * OBSERVED MCR wt%)",
        },
    }


def default_http_get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "PearlandPetroleumCorp-WM3-Ingest/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


def _cf_r2_put(bucket: str, key: str, data: bytes, content_type: str) -> dict[str, Any]:
    with tempfile.NamedTemporaryFile(prefix="ppc-equinor-r2-", delete=True) as tf:
        tf.write(data)
        tf.flush()
        proc = subprocess.run(
            [
                "cf",
                "-q",
                "r2",
                "objects",
                "put",
                key,
                "--bucket-name",
                bucket,
                "--file",
                tf.name,
                "--content-type",
                content_type,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
    if proc.returncode != 0:
        raise RuntimeError(f"cf r2 objects put failed for {bucket}/{key}: {proc.stderr.strip()}")
    return json.loads(proc.stdout) if proc.stdout.strip() else {}


def _cf_r2_get_sha256(bucket: str, key: str) -> tuple[str, int]:
    proc = subprocess.run(
        ["cf", "-q", "r2", "objects", "get", key, "--bucket-name", bucket],
        capture_output=True,
        check=False,
        timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"cf r2 objects get failed for {bucket}/{key}: {proc.stderr.decode('utf-8', 'replace').strip()}")
    return hashlib.sha256(proc.stdout).hexdigest(), len(proc.stdout)


def ingest_equinor_assays(
    *,
    vintage: str = "2026-11-29",
    catalog: Sequence[Mapping[str, str]] = EQUINOR_ASSAY_CATALOG,
    http_get: Callable[[str], bytes] = default_http_get,
    upload_fn: Callable[[str, str, bytes, str], tuple[str | None, bool]] | None = None,
    target_bucket: str = DEFAULT_OPERATIONAL_BUCKET,
    output_path: Path | None = None,
    captured_at_utc: str | None = None,
) -> dict[str, Any]:
    """Fetch, parse, verify, optionally upload to R2, and write pinned OBSERVED vintage metadata."""
    if target_bucket not in ALLOWED_OPERATIONAL_BUCKETS:
        raise ValueError(
            f"Refusing to upload public OBSERVED Equinor assays to non-allowlisted bucket {target_bucket!r}; "
            f"allowed={sorted(ALLOWED_OPERATIONAL_BUCKETS)} (ADR-0057)"
        )
    if upload_fn is None and output_path is not None and output_path.resolve() == DEFAULT_VINTAGE_PATH.resolve():
        raise ValueError(
            f"Refusing to overwrite committed golden fixture {DEFAULT_VINTAGE_PATH} on dry run (upload_fn=None)"
        )

    # Phase 1: Fetch, verify pinned SHA-256 fail-closed, and parse ALL workbooks before any R2 upload
    staged: list[tuple[Mapping[str, str], bytes, str, dict[str, Any]]] = []
    for item in catalog:
        expected_sha = str(item.get("expected_sha256") or "").strip().lower()
        if len(expected_sha) != 64 or any(c not in "0123456789abcdef" for c in expected_sha):
            raise ValueError(
                f"Equinor catalog entry {item.get('original_filename')!r} missing valid 64-hex expected_sha256 pin"
            )
        raw_bytes = http_get(item["source_url"])
        raw_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        if raw_sha256 != expected_sha:
            raise ValueError(
                f"Equinor file {item['original_filename']!r} SHA-256 mismatch: "
                f"expected {expected_sha}, got {raw_sha256}"
            )
        parsed = parse_equinor_assay_xlsx(
            raw_bytes,
            assay_id=item["assay_id"],
            expected_reference=item.get("expected_reference"),
        )
        staged.append((item, raw_bytes, raw_sha256, parsed))

    # Phase 2: Upload staged raw workbooks (when upload_fn is provided) and assemble manifest
    assays_by_key: dict[str, Any] = {}
    objects: list[dict[str, Any]] = []
    for item, raw_bytes, raw_sha256, parsed in staged:
        r2_key = f"raw/external/equinor/vintage={vintage}/{item['r2_filename']}"
        etag: str | None = None
        roundtrip_ok = False
        uploaded = upload_fn is not None
        if upload_fn is not None:
            etag, roundtrip_ok = upload_fn(target_bucket, r2_key, raw_bytes, XLSX_CONTENT_TYPE)
            if not roundtrip_ok:
                raise RuntimeError(f"R2 round-trip SHA-256 verification failed for {target_bucket}/{r2_key}")

        parsed["source_url"] = item["source_url"]
        parsed["original_filename"] = item["original_filename"]
        parsed["raw_xlsx_sha256"] = raw_sha256
        parsed["byte_length"] = len(raw_bytes)
        parsed["r2_key"] = r2_key
        parsed["uploaded"] = uploaded
        parsed["r2_etag"] = etag
        parsed["roundtrip_sha256_verified"] = roundtrip_ok

        assays_by_key[item["assay_key"]] = parsed
        objects.append(
            {
                "assay_key": item["assay_key"],
                "assay_id": item["assay_id"],
                "original_filename": item["original_filename"],
                "source_url": item["source_url"],
                "r2_key": r2_key,
                "content_type": XLSX_CONTENT_TYPE,
                "byte_length": len(raw_bytes),
                "sha256": raw_sha256,
                "uploaded": uploaded,
                "r2_etag": etag,
                "roundtrip_sha256_verified": roundtrip_ok,
            }
        )

    manifest: dict[str, Any] = {
        "schema_version": "1.0.0",
        "generator_version": GENERATOR_VERSION,
        "code_file": "generators/equinor_assay_ingest.py",
        "manifest_kind": "PPC-WM3-EQUINOR-CRUDE-ASSAYS-VINTAGE",
        "provenance_class": "OBSERVED",
        "governing_adrs": ["ADR-0051", "ADR-0057", "ADR-0070", "ADR-0076"],
        "source_portal_url": EQUINOR_PORTAL_URL,
        "vintage": vintage,
        "captured_at_utc": captured_at_utc or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "upload_status": "UPLOADED_TO_R2" if upload_fn is not None else "LOCAL_DRY_RUN_NOT_UPLOADED",
        "r2_bucket": target_bucket if upload_fn is not None else None,
        "target_r2_bucket": target_bucket,
        "manifest_r2_key": f"manifests/ingestion/equinor_crude_assays_vintage_{vintage}.json",
        "objects": objects,
        "assays": assays_by_key,
    }
    manifest["manifest_sha256"] = canonical_json_sha256(manifest)
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")

    if upload_fn is not None:
        _m_etag, m_ok = upload_fn(target_bucket, manifest["manifest_r2_key"], manifest_bytes, "application/json")
        if not m_ok:
            raise RuntimeError(f"R2 round-trip verification failed for manifest {manifest['manifest_r2_key']}")

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(manifest_bytes)
    return manifest


def _live_cf_upload_and_verify(bucket: str, key: str, data: bytes, content_type: str) -> tuple[str | None, bool]:
    put_res = _cf_r2_put(bucket, key, data, content_type)
    etag = put_res.get("etag") or put_res.get("ETag")
    got_sha, got_len = _cf_r2_get_sha256(bucket, key)
    want_sha = hashlib.sha256(data).hexdigest()
    return (str(etag) if etag is not None else None), (got_sha == want_sha and got_len == len(data))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ingest public Equinor Mars, Bakken, and SGC crude assays.")
    parser.add_argument("--vintage", default="2026-11-29", help="Vintage date (YYYY-MM-DD)")
    parser.add_argument("--bucket", default=DEFAULT_OPERATIONAL_BUCKET, help="Target operational R2 bucket")
    parser.add_argument("--no-upload", action="store_true", help="Parse and write local manifest without uploading to R2")
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output manifest JSON path (defaults to golden fixture on upload; omitted on --no-upload unless specified)",
    )
    args = parser.parse_args(argv)

    out_path = args.output if args.output is not None else (None if args.no_upload else DEFAULT_VINTAGE_PATH)
    manifest = ingest_equinor_assays(
        vintage=args.vintage,
        upload_fn=None if args.no_upload else _live_cf_upload_and_verify,
        target_bucket=args.bucket,
        output_path=out_path,
    )
    print(
        f"Equinor assays ingested ({manifest['upload_status']}): "
        f"count={len(manifest['assays'])} bucket={manifest['r2_bucket']} "
        f"sha256={manifest['manifest_sha256']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
