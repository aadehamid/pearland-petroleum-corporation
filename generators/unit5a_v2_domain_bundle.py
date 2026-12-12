#!/usr/bin/env python3
"""PPC Unit 5A `unit5a-v2/` domain bundle generator (ADR-0083, extending ADR-0081/ADR-0082).

Extends the `ADR-0081` `unit5a-v1/` bundle additively without touching any frozen
`ADR-0069` file, `fixtures/golden/refinery_a_design_basis.yaml`, or `PPC-018` catalog.

Produces four deterministic observable SYNTHETIC slices rooted in PPC physics (`WM-3`),
ERPNext v15.58.0 (`ADR-0080`), LP economics (`$1,979,059.40/day`), and Unit 5A canonical
plant topology (`generators/unit5a_plant_spec.py`).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any

from evaluations.v2_boundary_audit import scan_observable_bytes_v2, v2_forbidden_observable_markers
from generators.unit5a_plant_spec import build_unit5a_equipment_master
from generators.unit5a_access import CONTEXT, ERP_SECTIONS, SCHEDULE_SECTIONS, receipt_id
from generators.unit5a_review import (
    CALENDAR, DATA_DATE, MANAGER, MANAGER_NAME, REVISION, RT_CALENDAR, SHIFT_HOURS,
    enrich_schedule, review_records, validate_review,
)
from generators.wm3_plantwide_aging import HydroprocessingWABTAgingModel, HydroprocessingWABTConfig

UNIT5A_LP_DAILY_MARGIN_USD: float = 1_979_059.40
UNIT5A_PLANNED_DURATION_DAYS: int = 28
UNIT5A_V2_SCHEMA_VERSION: str = "2.0.0"

OBSERVABLE_ONLY_FORBIDDEN_TOKENS: tuple[str, ...] = (
    "pearland-petroleum-hidden",
    "r2-hidden",
    "evaluation/hidden",
    "hidden_evaluation_ledger",
    "hidden_truth",
    "secret_vp_counterparty",
)

EXPECTED_UNIT5A_V2_FILES: tuple[str, ...] = (
    "erp/unit5a-erpnext-projection.json",
    "ot/unit5a-iow-telemetry-t12-t0.json",
    "people/unit5a-epg-roles.json",
    "schedule/unit5a-p6-baseline.json",
)

# Published planning inputs. Verify these without the producer's private fixtures.
_PRE_REVIEW_MANIFEST = "a58b63c9e0a8b6cc836d9f5032b16379c1ea04129691c5bb748c4b239d48df4c"
_ISSUED_HISTORY = "46e4024202e6faf976d808fea0bcc92eaf64e6a420a633e47e86ef6a2f183f28"
_ISSUED_PLANNING_FILES = {
    "erp/unit5a-erpnext-projection.json": "115885464601acc60048d9bdd964bb4b6b183fb5c5219e56b184ca512f680801",
    "people/unit5a-epg-roles.json": "b04df3860b3657117a0daded37426bd6d0eee07f330bd36f94acb4e75388337c",
    "schedule/unit5a-p6-baseline.json": "59b8c56d13595c2c756e2f62a278cc94f45687fb3662753352104b8387540d88"
}

INTERNAL_ALLOWED_ROLES: list[str] = [
    "Planner",
    "Operator",
    "Shift Supervisor",
    "Risk Analyst",
    "Auditor",
    "TAR Manager",
]
SHARED_CONTRACTOR_ROLES: list[str] = [
    *INTERNAL_ALLOWED_ROLES,
    "Contractor Reviewer",
]

TIMELINE_MONTHS: list[dict[str, str]] = [
    {"index": "0", "label": "T-12", "timestamp_utc": "2027-04-01T00:00:00Z"},
    {"index": "1", "label": "T-11", "timestamp_utc": "2027-05-01T00:00:00Z"},
    {"index": "2", "label": "T-10", "timestamp_utc": "2027-06-01T00:00:00Z"},
    {"index": "3", "label": "T-9", "timestamp_utc": "2027-07-01T00:00:00Z"},
    {"index": "4", "label": "T-8", "timestamp_utc": "2027-08-01T00:00:00Z"},
    {"index": "5", "label": "T-7", "timestamp_utc": "2027-09-01T00:00:00Z"},
    {"index": "6", "label": "T-6", "timestamp_utc": "2027-10-01T00:00:00Z"},
    {"index": "7", "label": "T-5", "timestamp_utc": "2027-11-01T00:00:00Z"},
    {"index": "8", "label": "T-4", "timestamp_utc": "2027-12-01T00:00:00Z"},
    {"index": "9", "label": "T-3", "timestamp_utc": "2028-01-01T00:00:00Z"},
    {"index": "10", "label": "T-2", "timestamp_utc": "2028-02-01T00:00:00Z"},
    {"index": "11", "label": "T-1", "timestamp_utc": "2028-03-01T00:00:00Z"},
    {"index": "12", "label": "T-0", "timestamp_utc": "2028-04-01T00:00:00Z"},
]


def _canonical_json(payload: Any) -> str:
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True) + "\n"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _opc_tag_for(instrument_tag: str, suffix: str = "PV") -> str:
    return f"REFA.DHT.{instrument_tag.replace('-', '_')}.{suffix}"


def _build_wm3_wabt_trajectory() -> list[float]:
    """Run PPC's canonical WM-3 HydroprocessingWABTAgingModel for Unit 5A from T-12 to T-0."""
    model = HydroprocessingWABTAgingModel(
        HydroprocessingWABTConfig(
            unit_id="5A",
            sor_wabt_c=335.0,
            eor_wabt_c=385.0,
            base_aging_c_per_1000h=1.80,
            ref_sulfur_wt_pct=1.50,
            sulfur_sensitivity=0.20,
        )
    )
    model.step_hours(17_500.0, feed_sulfur_wt_pct=1.50, lhsv_ratio=1.0)
    values = [round(model.state.wabt_c, 2)]
    feed_sulfurs = [1.50, 1.52, 1.55, 1.54, 1.58, 1.62, 1.66, 1.70, 1.78, 1.84, 1.90, 1.95]
    for s_wt in feed_sulfurs:
        model.step_hours(730.0, feed_sulfur_wt_pct=s_wt, lhsv_ratio=1.02)
        values.append(round(model.state.wabt_c, 2))
    return values


def build_ot_iow_slice(master: dict[str, Any]) -> dict[str, Any]:
    """Build T-12 to T-0 Unit 5A telemetry rollups and API RP 584 IOW exceedance records."""
    valid_eq = {e["tag"] for e in master["major_equipment"]}
    inst_by_tag = {i["tag"]: i for i in master["instruments"]}
    r5102_wabt = _build_wm3_wabt_trajectory()
    r5101_wabt = [round(max(335.0, v - 6.8), 2) for v in r5102_wabt]
    # Heater process coil outlet temp tracks WM-3 WABT + 12.5 C approach + fouling duty drift, strictly <= 450 C
    h5101_cot = [round(v + 12.5 + 0.45 * idx, 2) for idx, v in enumerate(r5102_wabt)]

    stream_specs: list[dict[str, Any]] = [
        {
            "stream_id": "IOW-5A-R5102-WABT",
            "equipment_tag": "R-5102",
            "instrument_tag": "TT-5202",
            "metric_name": "Main Reactor WABT",
            "unit": "degC",
            "iow_tier": "critical",
            "damage_mechanism": "API 571 Catalyst Deactivation & High-Temp H2 Attack (HTHA)",
            "limits": {"informational": 374.0, "standard": 380.0, "critical": 384.0},
            "values": r5102_wabt,
            "excursion_hours_per_month": [0, 0, 0, 0, 0, 0, 0, 6, 18, 42, 86, 134, 196],
            "intrusive_required_regardless_of_iow": True,
            "nii_rationale": "Catalyst dump/reload and hot-wall HTHA inspection require intrusive entry.",
            "recommended_scope_action": "Retain full catalyst reload and internal ultrasonic shear-wave inspection.",
            "physics_source": "WM-3 HydroprocessingWABTAgingModel (unit_id=5A, EOR=385.0 C)",
        },
        {
            "stream_id": "IOW-5A-R5101-WABT",
            "equipment_tag": "R-5101",
            "instrument_tag": "TT-5221",
            "metric_name": "Guard Reactor WABT",
            "unit": "degC",
            "iow_tier": "standard",
            "damage_mechanism": "API 571 Guard Bed Fouling & Pressure Drop Rise",
            "limits": {"informational": 366.0, "standard": 372.0, "critical": 378.0},
            "values": r5101_wabt,
            "excursion_hours_per_month": [0, 0, 0, 0, 0, 0, 4, 12, 24, 38, 60, 88, 112],
            "intrusive_required_regardless_of_iow": True,
            "nii_rationale": "Top-bed crusting and grading replacement require intrusive catalyst unload.",
            "recommended_scope_action": "Keep guard bed catalyst skim/reload in frozen scope.",
            "physics_source": "WM-3 HydroprocessingWABTAgingModel (unit_id=5A offset -6.8 C)",
        },
        {
            "stream_id": "IOW-5A-H5101-COT",
            "equipment_tag": "H-5101",
            "instrument_tag": "TT-5216",
            "metric_name": "Charge Heater Coil Outlet Temperature",
            "unit": "degC",
            "iow_tier": "critical",
            "damage_mechanism": "API 571 High-Temperature Sulfidation & Radiant Coil Coke Creep",
            "limits": {"informational": 386.0, "standard": 394.0, "critical": 400.0},
            "values": h5101_cot,
            "excursion_hours_per_month": [0, 0, 0, 0, 0, 4, 10, 18, 34, 58, 92, 148, 210],
            "intrusive_required_regardless_of_iow": True,
            "nii_rationale": "Critical coil outlet IOW exceedances require radiant pass smart-pigging and UT thickness.",
            "recommended_scope_action": "Escalate H-5101 radiant pass inspection and reserve P91 return-bend kit.",
            "physics_source": "WM-3 Unit 5A WABT + 12.5 C heater approach and end-of-run firing drift (TT-5216 0-450 C)",
        },
        {
            "stream_id": "IOW-5A-E5101B-PRESS",
            "equipment_tag": "E-5101B",
            "instrument_tag": "PT-5109",
            "metric_name": "Feed/Effluent Exchanger Shell Inlet Pressure",
            "unit": "bar",
            "iow_tier": "critical",
            "damage_mechanism": "API 571 Ammonium Bisulfide (NH4HS) Fouling & Erosion-Corrosion",
            "limits": {"informational": 98.0, "standard": 103.0, "critical": 107.0},
            "values": [94.2, 94.8, 95.6, 96.5, 97.4, 98.8, 100.2, 101.8, 103.4, 105.0, 106.5, 108.1, 109.4],
            "excursion_hours_per_month": [0, 0, 0, 0, 0, 8, 16, 30, 52, 84, 128, 174, 238],
            "intrusive_required_regardless_of_iow": True,
            "nii_rationale": "Severe fouling back-pressure rise above 94 barg operating basis requires full bundle pull and hydroblast.",
            "recommended_scope_action": "Prioritize E-5101B bundle pull; stage replacement tube bundle kit.",
            "physics_source": "Unit 5A NH4HS fouling back-pressure curve on E-5101B (p_op=94.0 barg, p_des=120.0 barg)",
        },
        {
            "stream_id": "IOW-5A-E5101A-OUT",
            "equipment_tag": "E-5101A",
            "instrument_tag": "TT-5215",
            "metric_name": "Feed/Effluent Shell 1 Approach Temperature Drift",
            "unit": "degC",
            "iow_tier": "standard",
            "damage_mechanism": "API 571 Preheat Train Fouling",
            "limits": {"informational": 245.0, "standard": 255.0, "critical": 265.0},
            "values": [236.0, 237.5, 239.0, 241.0, 243.0, 245.5, 248.0, 250.5, 253.0, 255.8, 258.1, 260.4, 262.0],
            "excursion_hours_per_month": [0, 0, 0, 0, 0, 2, 6, 12, 22, 38, 54, 70, 88],
            "intrusive_required_regardless_of_iow": True,
            "nii_rationale": "Bundled with E-5101B/C scaffold and isolation envelope ENV-510-02.",
            "recommended_scope_action": "Keep mechanical cleaning in shared E-5101A/B/C bundle cluster.",
            "physics_source": "Unit 5A preheat approach balance",
        },
        {
            "stream_id": "IOW-5A-C5101-CL",
            "equipment_tag": "C-5101",
            "instrument_tag": "AT-5518",
            "metric_name": "Stripper Overhead Chloride / HCl Dew-Point Index",
            "unit": "ppmw",
            "iow_tier": "standard",
            "damage_mechanism": "API 571 Hydrochloric Acid (HCl) Dew-Point Corrosion",
            "limits": {"informational": 14.0, "standard": 20.0, "critical": 25.0},
            "values": [8.5, 9.2, 10.1, 11.4, 12.6, 14.2, 15.8, 17.5, 19.6, 21.8, 23.7, 25.4, 26.8],
            "excursion_hours_per_month": [0, 0, 0, 0, 0, 4, 10, 18, 28, 44, 66, 92, 120],
            "intrusive_required_regardless_of_iow": True,
            "nii_rationale": "Overhead chloride spikes exceed standard and critical IOW; top-tray visual + UT required.",
            "recommended_scope_action": "Retain top-tray corrosion inspection and E-5103 overhead condenser check.",
            "physics_source": "Unit 5A stripper overhead wash-water chloride balance (AT-5518 0-30 ppmw)",
        },
        {
            "stream_id": "IOW-5A-E5104-SULFUR",
            "equipment_tag": "E-5104",
            "instrument_tag": "AI-5102",
            "metric_name": "ULSD Product Sulfur Slip",
            "unit": "ppmw",
            "iow_tier": "informational",
            "damage_mechanism": "Product Spec Margin Erosion (ULSD 10 ppmw cap)",
            "limits": {"informational": 8.0, "standard": 9.5, "critical": 11.0},
            "values": [5.2, 5.4, 5.6, 5.9, 6.2, 6.6, 7.1, 7.6, 8.2, 8.8, 9.3, 9.7, 10.1],
            "excursion_hours_per_month": [0, 0, 0, 0, 0, 0, 0, 0, 12, 26, 44, 68, 96],
            "intrusive_required_regardless_of_iow": True,
            "nii_rationale": "Tracks R-5102 EOR sulfur breakthrough governing turnaround timing.",
            "recommended_scope_action": "Use as operating context confirming TAR-5A-2028 catalyst turnaround date.",
            "physics_source": "Frozen PPC tag REFA.DHT.AI_5102.PV coupled to WM-3 WABT",
        },
        {
            "stream_id": "IOW-5A-K5101-TEMP",
            "equipment_tag": "K-5101",
            "instrument_tag": "TT-5224",
            "metric_name": "Recycle Compressor Bearing Temperature Drift",
            "unit": "degC",
            "iow_tier": "standard",
            "damage_mechanism": "API 617 Rotor Fouling & Dry Gas Seal Wear",
            "limits": {"informational": 78.0, "standard": 85.0, "critical": 94.0},
            "values": [71.0, 71.5, 72.2, 73.0, 74.1, 75.5, 77.2, 79.0, 81.4, 83.8, 86.2, 88.5, 90.4],
            "excursion_hours_per_month": [0, 0, 0, 0, 0, 0, 0, 8, 16, 28, 48, 72, 104],
            "intrusive_required_regardless_of_iow": True,
            "nii_rationale": "Bearing temp drift warrants dry gas seal cartridge swap and alignment check.",
            "recommended_scope_action": "Confirm REFA-U5A-MAT-003 dry gas seal cartridge is on site before freeze.",
            "physics_source": "Unit 5A recycle hydrogen loop compressor thermal profile",
        },
        {
            "stream_id": "IOW-5A-D5104-CLEAN",
            "equipment_tag": "D-5104",
            "instrument_tag": "PT-5111",
            "metric_name": "Recycle Gas KO Drum Operating Pressure Stability",
            "unit": "bar",
            "iow_tier": "informational",
            "damage_mechanism": "Low-Corrosion Sweet/Amine-Scrubbed Gas Service",
            "limits": {"informational": 82.0, "standard": 86.0, "critical": 91.0},
            "values": [74.9, 75.1, 74.8, 75.0, 75.2, 74.9, 75.1, 75.3, 74.8, 75.0, 75.2, 74.9, 75.1],
            "excursion_hours_per_month": [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
            "intrusive_required_regardless_of_iow": False,
            "nii_rationale": "Zero IOW excursions across T-12 to T-0 around 75.0 barg operating basis; strong HOIS-RP-103 / API 580 NII candidate to avoid confined-space entry.",
            "recommended_scope_action": "Flag for Lead Inspection Engineer NII review (external PAUT/TOFD in lieu of vessel entry).",
            "physics_source": "Unit 5A clean gas KO drum historian rollup (p_op=75.0 barg, p_des=96.0 barg)",
        },
        {
            "stream_id": "IOW-5A-D5105-CLEAN",
            "equipment_tag": "D-5105",
            "instrument_tag": "TT-5219",
            "metric_name": "Stripper Overhead Drum Temperature Stability",
            "unit": "degC",
            "iow_tier": "informational",
            "damage_mechanism": "Mild Overhead Hydrocarbon Service",
            "limits": {"informational": 65.0, "standard": 75.0, "critical": 85.0},
            "values": [48.1, 47.9, 48.3, 48.0, 47.8, 48.4, 48.2, 48.0, 48.3, 48.1, 47.9, 48.2, 48.0],
            "excursion_hours_per_month": [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
            "intrusive_required_regardless_of_iow": False,
            "nii_rationale": "Zero IOW excursions and stable operating window around 48.0 C across T-12 to T-0; candidate for HOIS-RP-103 NII screening.",
            "recommended_scope_action": "Flag for Lead Inspection Engineer NII review; keep final inspection method authority with RBI engineer.",
            "physics_source": "Unit 5A stripper overhead drum historian rollup (t_op=48.0 C, t_des=110.0 C)",
        },
        {
            "stream_id": "IOW-5A-D5106-CLEAN",
            "equipment_tag": "D-5106",
            "instrument_tag": "TT-5218",
            "metric_name": "Makeup H2 KO Drum Temperature Stability",
            "unit": "degC",
            "iow_tier": "informational",
            "damage_mechanism": "Clean Makeup Hydrogen Service",
            "limits": {"informational": 55.0, "standard": 65.0, "critical": 75.0},
            "values": [40.0, 40.2, 40.1, 39.9, 40.3, 40.0, 40.2, 40.1, 40.0, 40.2, 40.1, 39.9, 40.1],
            "excursion_hours_per_month": [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
            "intrusive_required_regardless_of_iow": False,
            "nii_rationale": "Zero IOW excursions around 40.0 C in clean hydrogen service; candidate for HOIS-RP-103 external NII screening.",
            "recommended_scope_action": "Flag for Lead Inspection Engineer NII review to cut confined-space entry risk.",
            "physics_source": "Unit 5A makeup H2 KO drum historian rollup (t_op=40.0 C, t_des=100.0 C)",
        },
    ]

    asset_streams: list[dict[str, Any]] = []
    for spec in stream_specs:
        eq_tag = spec["equipment_tag"]
        inst_tag = spec["instrument_tag"]
        if eq_tag not in valid_eq:
            raise ValueError(f"Unknown Unit 5A equipment tag in OT slice: {eq_tag}")
        inst = inst_by_tag.get(inst_tag)
        if inst is None:
            raise ValueError(f"Unknown Unit 5A instrument tag in OT slice: {inst_tag}")
        if inst.get("parent_tag") != eq_tag:
            raise ValueError(
                f"Instrument {inst_tag} parent_tag {inst.get('parent_tag')!r} != stream equipment_tag {eq_tag!r}"
            )
        if inst.get("unit") != spec["unit"]:
            raise ValueError(
                f"Instrument {inst_tag} unit {inst.get('unit')!r} != stream unit {spec['unit']!r}"
            )
        rng = inst.get("range")
        if not (isinstance(rng, list) and len(rng) == 2):
            raise ValueError(f"Instrument {inst_tag} missing canonical [low, high] range")
        r_low, r_high = float(rng[0]), float(rng[1])
        for lim_name, lim_val in spec["limits"].items():
            if not (r_low <= float(lim_val) <= r_high):
                raise ValueError(
                    f"Stream {spec['stream_id']} limit {lim_name}={lim_val} outside {inst_tag} range [{r_low}, {r_high}]"
                )

        cumulative_hours = 0
        points: list[dict[str, Any]] = []
        for idx, month in enumerate(TIMELINE_MONTHS):
            val = float(spec["values"][idx])
            if not (r_low <= val <= r_high):
                raise ValueError(
                    f"Stream {spec['stream_id']} value {val} at {month['label']} outside {inst_tag} range [{r_low}, {r_high}]"
                )
            ex_h = int(spec["excursion_hours_per_month"][idx])
            cumulative_hours += ex_h
            limits = spec["limits"]
            if val >= limits["critical"]:
                status = "critical_exceedance"
            elif val >= limits["standard"]:
                status = "standard_exceedance"
            elif val >= limits["informational"]:
                status = "informational_alert"
            else:
                status = "normal"
            points.append(
                {
                    "month_label": month["label"],
                    "timestamp_utc": month["timestamp_utc"],
                    "published_at_utc": month["timestamp_utc"],
                    "value": val,
                    "monthly_excursion_hours": ex_h,
                    "cumulative_excursion_hours": cumulative_hours,
                    "iow_status": status,
                }
            )
        nii_eligible = (not spec["intrusive_required_regardless_of_iow"]) and (cumulative_hours == 0)
        asset_streams.append(
            {
                "stream_id": spec["stream_id"],
                "equipment_tag": eq_tag,
                "instrument_tag": inst_tag,
                "instrument_range": [r_low, r_high],
                "opc_ua_tag": _opc_tag_for(inst_tag),
                "metric_name": spec["metric_name"],
                "unit": spec["unit"],
                "iow_tier": spec["iow_tier"],
                "damage_mechanism": spec["damage_mechanism"],
                "limits": spec["limits"],
                "intrusive_required_regardless_of_iow": spec["intrusive_required_regardless_of_iow"],
                "cumulative_excursion_hours_t12_t0": cumulative_hours,
                "nii_eligible_operating_context": nii_eligible,
                "nii_rationale": spec["nii_rationale"],
                "recommended_scope_action": spec["recommended_scope_action"],
                "assessment_published_at_utc": TIMELINE_MONTHS[-1]["timestamp_utc"],
                "physics_source": spec["physics_source"],
                "allowed_roles": INTERNAL_ALLOWED_ROLES,
                "published_at_utc": TIMELINE_MONTHS[0]["timestamp_utc"],
                "points": points,
            }
        )

    return {
        "schema_version": UNIT5A_V2_SCHEMA_VERSION,
        "unit_id": "5A",
        "site_code": "SITE-REF-A",
        "provenance": "SYNTHETIC",
        "timestamp_basis": "logical",
        "advisory_role": "operating_context_only",
        "safety_boundary_note": (
            "Telemetry and API RP 584 IOW rollups provide operating context only. "
            "Human RBI, corrosion, and operations authorities retain final scope and inspection approval."
        ),
        "timeline_months": TIMELINE_MONTHS,
        "asset_streams": asset_streams,
    }


def build_erp_projection_slice(master: dict[str, Any]) -> dict[str, Any]:
    """Build ERPNext v15.58.0 SITE-REF-A Unit 5A materials, POs, shadow WOs, and 2025 actuals."""
    valid_eq = {e["tag"] for e in master["major_equipment"]}

    items = [
        {"item_code": "REFA-U5A-MAT-001", "item_name": "CoMo/NiMo Hydrotreating Catalyst Charge (R-5101/R-5102)", "item_group": "Unit 5A Long-Lead", "stock_uom": "m3", "equipment_tag": "R-5102", "standard_lead_weeks": 46, "unit_cost_usd": 420000.0},
        {"item_code": "REFA-U5A-MAT-002", "item_name": "E-5101B Alloy 825 Replacement Tube Bundle", "item_group": "Unit 5A Long-Lead", "stock_uom": "ea", "equipment_tag": "E-5101B", "standard_lead_weeks": 48, "unit_cost_usd": 385000.0},
        {"item_code": "REFA-U5A-MAT-003", "item_name": "K-5101 Tandem Dry Gas Seal Cartridge", "item_group": "Unit 5A Long-Lead", "stock_uom": "ea", "equipment_tag": "K-5101", "standard_lead_weeks": 42, "unit_cost_usd": 195000.0},
        {"item_code": "REFA-U5A-MAT-004", "item_name": "H-5101 Radiant Coil P91 Return-Bend Kit", "item_group": "Unit 5A Long-Lead", "stock_uom": "kit", "equipment_tag": "H-5101", "standard_lead_weeks": 44, "unit_cost_usd": 148000.0},
        {"item_code": "REFA-U5A-MAT-005", "item_name": "E-5101A/B/C Spiral-Wound Inconel 625 Gasket Kit", "item_group": "Unit 5A Turnaround Spares", "stock_uom": "kit", "equipment_tag": "E-5101A", "standard_lead_weeks": 16, "unit_cost_usd": 24500.0},
        {"item_code": "REFA-U5A-MAT-006", "item_name": "C-5101 Top 6 Trays Monel 400 Valve Deck Kit", "item_group": "Unit 5A Long-Lead", "stock_uom": "kit", "equipment_tag": "C-5101", "standard_lead_weeks": 36, "unit_cost_usd": 112000.0},
        {"item_code": "REFA-U5A-MAT-007", "item_name": "R-5101/R-5102 Reactor Quench Distributor Internals", "item_group": "Unit 5A Long-Lead", "stock_uom": "set", "equipment_tag": "R-5101", "standard_lead_weeks": 40, "unit_cost_usd": 164000.0},
        {"item_code": "REFA-U5A-MAT-008", "item_name": "Unit 5A ASME PCC-1 B7/2H Stud Bolt Master Pack", "item_group": "Unit 5A Turnaround Spares", "stock_uom": "pack", "equipment_tag": "E-5101C", "standard_lead_weeks": 10, "unit_cost_usd": 31000.0},
        {"item_code": "REFA-U5A-MAT-009", "item_name": "Unit 5A PSV Soft-Goods & Nozzle Lap Kit (30 PSVs)", "item_group": "Unit 5A Safety Relief", "stock_uom": "kit", "equipment_tag": "R-5102", "standard_lead_weeks": 14, "unit_cost_usd": 42000.0},
        {"item_code": "REFA-U5A-MAT-010", "item_name": "E-5103 Overhead Condenser Titanium Tube Plug Kit", "item_group": "Unit 5A Turnaround Spares", "stock_uom": "kit", "equipment_tag": "E-5103", "standard_lead_weeks": 12, "unit_cost_usd": 18500.0},
        {"item_code": "REFA-U5A-MAT-011", "item_name": "P-5101A/B High-Pressure API 682 Mechanical Seal Kit", "item_group": "Unit 5A Rotating", "stock_uom": "kit", "equipment_tag": "P-5101A", "standard_lead_weeks": 18, "unit_cost_usd": 34000.0},
        {"item_code": "REFA-U5A-MAT-012", "item_name": "If-Found Weld-Overlay & Alloy Patch Kit (H-5101/E-5101B)", "item_group": "Unit 5A Discovery Kits", "stock_uom": "kit", "equipment_tag": "E-5101B", "standard_lead_weeks": 20, "unit_cost_usd": 52000.0},
    ]

    # Contractual promised_eta_utc is fixed at PO issue and kept independent of later actual receipt timestamp
    purchase_orders_raw = [
        ("PO-REF-A-2027-0101", "REFA-U5A-MAT-001", "R-5102", "Gulf Catalyst Corp (Synthetic)", "2027-05-12T00:00:00Z", "2028-04-05T00:00:00Z", 46, "In Transit", "Laydown Yard 5A - REF-A", "Partial", "2028-02-15T00:00:00Z"),
        ("PO-REF-A-2027-0104", "REFA-U5A-MAT-002", "E-5101B", "Brazos Heat Transfer Fabrication (Synthetic)", "2027-06-20T00:00:00Z", "2028-05-14T00:00:00Z", 48, "At Risk", "Laydown Yard 5A - REF-A", "Backordered", "2028-02-20T00:00:00Z"),
        ("PO-REF-A-2027-0108", "REFA-U5A-MAT-003", "K-5101", "Sabine Turbomachinery Seals (Synthetic)", "2027-06-01T00:00:00Z", "2028-03-19T00:00:00Z", 42, "On Hand", "Stores - REF-A", "Kitted", "2028-03-22T00:00:00Z"),
        ("PO-REF-A-2027-0115", "REFA-U5A-MAT-004", "H-5101", "PADD-3 Alloy Piping Works (Synthetic)", "2027-08-05T00:00:00Z", "2028-06-02T00:00:00Z", 44, "At Risk", "Laydown Yard 5A - REF-A", "Backordered", "2028-02-25T00:00:00Z"),
        ("PO-REF-A-2027-0122", "REFA-U5A-MAT-005", "E-5101A", "Coastal Flange & Sealing (Synthetic)", "2027-10-15T00:00:00Z", "2028-02-05T00:00:00Z", 16, "On Hand", "Stores - REF-A", "Kitted", "2028-02-10T00:00:00Z"),
        ("PO-REF-A-2027-0129", "REFA-U5A-MAT-006", "C-5101", "Galveston Mass Transfer Internals (Synthetic)", "2027-07-18T00:00:00Z", "2028-03-28T00:00:00Z", 36, "In Transit", "Laydown Yard 5A - REF-A", "Substitution Pending", "2028-02-25T00:00:00Z"),
        ("PO-REF-A-2027-0133", "REFA-U5A-MAT-007", "R-5101", "Gulf Catalyst Corp (Synthetic)", "2027-06-14T00:00:00Z", "2028-03-14T00:00:00Z", 40, "On Hand", "Stores - REF-A", "Kitted", "2028-03-18T00:00:00Z"),
        ("PO-REF-A-2028-0141", "REFA-U5A-MAT-008", "E-5101C", "Texas Fastener Supply (Synthetic)", "2028-01-04T00:00:00Z", "2028-03-12T00:00:00Z", 10, "On Hand", "Stores - REF-A", "Kitted", "2028-03-14T00:00:00Z"),
        ("PO-REF-A-2028-0145", "REFA-U5A-MAT-009", "R-5102", "PADD-3 Relief Valve Services (Synthetic)", "2027-12-08T00:00:00Z", "2028-03-13T00:00:00Z", 14, "On Hand", "Stores - REF-A", "Kitted", "2028-03-15T00:00:00Z"),
        ("PO-REF-A-2028-0149", "REFA-U5A-MAT-012", "E-5101B", "Brazos Heat Transfer Fabrication (Synthetic)", "2027-11-01T00:00:00Z", "2028-03-17T00:00:00Z", 20, "On Hand", "Laydown Yard 5A - REF-A", "Kitted", "2028-03-20T00:00:00Z"),
    ]
    purchase_orders = []
    for row in purchase_orders_raw:
        po_num, item_code, eq_tag, supplier, ordered_at, eta_at, lead_w, final_status, wh, final_kit, status_at = row
        purchase_orders.append(
            {
                "po_number": po_num,
                "item_code": item_code,
                "equipment_tag": eq_tag,
                "supplier": supplier,
                "ordered_at_utc": ordered_at,
                "promised_eta_utc": eta_at,
                "lead_time_weeks": lead_w,
                "status": final_status,
                "warehouse": wh,
                "kitting_status": final_kit,
                "published_at_utc": ordered_at,
                "status_published_at_utc": status_at,
                "lifecycle_events": [
                    {
                        "event_type": "po_issued",
                        "status": "Ordered",
                        "kitting_status": "Not Kitted",
                        "published_at_utc": ordered_at,
                    },
                    {
                        "event_type": "fulfillment_update",
                        "status": final_status,
                        "kitting_status": final_kit,
                        "published_at_utc": status_at,
                    },
                ],
                "allowed_roles": INTERNAL_ALLOWED_ROLES,
            }
        )

    substitutions = [
        {
            "substitution_id": "SUB-5A-001",
            "po_number": "PO-REF-A-2027-0129",
            "item_code": "REFA-U5A-MAT-006",
            "equipment_tag": "C-5101",
            "proposed_material": "Alloy 400 alternate heat lot with Duplex 2205 valve caps",
            "kind": "technical",
            "engineering_review_required": True,
            "metallurgy_signoff_status": "pending",
            "published_at_utc": "2028-02-25T00:00:00Z",
            "allowed_roles": INTERNAL_ALLOWED_ROLES,
        },
        {
            "substitution_id": "SUB-5A-002",
            "po_number": "PO-REF-A-2028-0141",
            "item_code": "REFA-U5A-MAT-008",
            "equipment_tag": "E-5101C",
            "proposed_material": "Equivalent ASTM A193 Gr B7 PTFE-coated stud pack from secondary warehouse",
            "kind": "commercial_like_for_like",
            "engineering_review_required": False,
            "metallurgy_signoff_status": "not_required",
            "published_at_utc": "2028-02-28T00:00:00Z",
            "allowed_roles": INTERNAL_ALLOWED_ROLES,
        },
    ]

    shadow_work_orders = [
        {
            "erp_wo_id": "MFG-WO-2028-5101",
            "equipment_tag": "E-5101B",
            "title": "Routine maintenance reservation: E-5101B shell drain nozzle flange replacement during unit outage",
            "origin_channel": "erpnext_routine_maintenance",
            "estimated_hours": 140.0,
            "estimated_cost_usd": 38500.0,
            "material_reserved_code": "REFA-U5A-MAT-005",
            "planned_window": "2028-05-06..2028-05-08",
            "impactweb_request_id": None,
            "published_at_utc": "2028-03-22T00:00:00Z",
            "allowed_roles": INTERNAL_ALLOWED_ROLES,
        },
        {
            "erp_wo_id": "MFG-WO-2028-5104",
            "equipment_tag": "P-5102A",
            "title": "Unregistered mechanical seal upgrade + baseplate regrout staged against TAR outage window",
            "origin_channel": "erpnext_material_reservation",
            "estimated_hours": 96.0,
            "estimated_cost_usd": 29400.0,
            "material_reserved_code": "REFA-U5A-MAT-011",
            "planned_window": "2028-05-10..2028-05-12",
            "impactweb_request_id": None,
            "published_at_utc": "2028-03-24T00:00:00Z",
            "allowed_roles": INTERNAL_ALLOWED_ROLES,
        },
        {
            "erp_wo_id": "MFG-WO-2028-5109",
            "equipment_tag": "C-5101",
            "title": "Reliability engineering tie-in for overhead corrosion probe quill during TAR blinding",
            "origin_channel": "erpnext_engineering_wo",
            "estimated_hours": 115.0,
            "estimated_cost_usd": 34200.0,
            "material_reserved_code": "REFA-U5A-MAT-006",
            "planned_window": "2028-05-08..2028-05-10",
            "impactweb_request_id": None,
            "published_at_utc": "2028-03-26T00:00:00Z",
            "allowed_roles": INTERNAL_ALLOWED_ROLES,
        },
        {
            "erp_wo_id": "MFG-WO-2028-5112",
            "equipment_tag": "K-5102A",
            "title": "Reciprocating valve plate & packing overhaul booked on routine cost center for May outage",
            "origin_channel": "erpnext_routine_maintenance",
            "estimated_hours": 168.0,
            "estimated_cost_usd": 47800.0,
            "material_reserved_code": "REFA-U5A-MAT-008",
            "planned_window": "2028-05-11..2028-05-14",
            "impactweb_request_id": None,
            "published_at_utc": "2028-03-28T00:00:00Z",
            "allowed_roles": INTERNAL_ALLOWED_ROLES,
        },
    ]

    actuals_specs = [
        ("ACT-2025-01", "R-5101", "reactor", "Base", "PLU", 620.0, 685.0, 168000.0, 189000.0, "catalyst_crusting_delay", {"boilermaker": 420.0, "pipefitter": 145.0, "inspector": 120.0}, False),
        ("ACT-2025-02", "R-5102", "reactor", "Base", "PLU", 1240.0, 1460.0, 340000.0, 412000.0, "discovery_quench_tray_distortion", {"boilermaker": 880.0, "welder": 240.0, "pipefitter": 190.0, "inspector": 150.0}, False),
        ("ACT-2025-03", "E-5101A", "exchanger", "Base", "FOU", 310.0, 340.0, 82000.0, 91500.0, "hydroblast_repass", {"boilermaker": 210.0, "pipefitter": 90.0, "scaffolder": 40.0}, False),
        ("ACT-2025-04", "E-5101B", "exchanger", "Discovery", "COR", 320.0, 590.0, 88000.0, 196000.0, "discovery_tube_baffle_corrosion", {"boilermaker": 310.0, "welder": 160.0, "inspector": 70.0, "scaffolder": 50.0}, False),
        ("ACT-2025-05", "E-5101C", "exchanger", "Base", "FOU", 290.0, 305.0, 76000.0, 81000.0, "within_norm", {"boilermaker": 190.0, "pipefitter": 80.0, "scaffolder": 35.0}, False),
        ("ACT-2025-06", "E-5102", "exchanger", "Base", "FOU", 220.0, 210.0, 58000.0, 55400.0, "within_norm", {"boilermaker": 130.0, "pipefitter": 55.0, "inspector": 25.0}, False),
        ("ACT-2025-07", "E-5103", "exchanger", "Discovery", "COR", 240.0, 410.0, 64000.0, 128000.0, "discovery_hcl_tube_pitting", {"boilermaker": 220.0, "welder": 110.0, "inspector": 80.0}, False),
        ("ACT-2025-08", "E-5104", "exchanger", "Base", "NOF", 180.0, 175.0, 46000.0, 44800.0, "no_defect_found_rbws_candidate", {"boilermaker": 110.0, "pipefitter": 45.0, "inspector": 20.0}, True),
        ("ACT-2025-09", "H-5101", "heater", "Discovery", "OHT", 540.0, 825.0, 155000.0, 268000.0, "discovery_radiant_coil_bulge", {"boilermaker": 360.0, "welder": 290.0, "inspector": 115.0, "scaffolder": 60.0}, False),
        ("ACT-2025-10", "C-5101", "column", "Emergent", "COR", 480.0, 640.0, 132000.0, 184000.0, "top_tray_corroded_valves", {"boilermaker": 390.0, "welder": 140.0, "inspector": 70.0, "scaffolder": 40.0}, False),
        ("ACT-2025-11", "C-5102", "column", "Base", "FOU", 260.0, 275.0, 71000.0, 75800.0, "within_norm", {"boilermaker": 180.0, "pipefitter": 60.0, "inspector": 35.0}, False),
        ("ACT-2025-12", "K-5101", "compressor", "Base", "VIB", 420.0, 485.0, 128000.0, 152000.0, "seal_cavity_alignment", {"millwright": 320.0, "e_and_i": 95.0, "inspector": 70.0}, False),
        ("ACT-2025-13", "KT-5101", "turbine", "Base", "VIB", 280.0, 295.0, 82000.0, 87000.0, "within_norm", {"millwright": 210.0, "e_and_i": 85.0}, False),
        ("ACT-2025-14", "D-5102", "vessel", "Base", "COR", 190.0, 225.0, 51000.0, 61500.0, "boot_weld_repair", {"boilermaker": 135.0, "welder": 50.0, "inspector": 40.0}, False),
        ("ACT-2025-15", "D-5104", "vessel", "Base", "NOF", 150.0, 145.0, 39000.0, 37800.0, "no_defect_found_rbws_candidate", {"boilermaker": 95.0, "inspector": 30.0, "scaffolder": 20.0}, True),
        ("ACT-2025-16", "D-5105", "vessel", "Base", "NOF", 140.0, 138.0, 36500.0, 35900.0, "no_defect_found_rbws_candidate", {"boilermaker": 88.0, "inspector": 30.0, "scaffolder": 20.0}, True),
        ("ACT-2025-17", "D-5106", "vessel", "Base", "NOF", 130.0, 126.0, 34000.0, 33100.0, "no_defect_found_rbws_candidate", {"boilermaker": 80.0, "inspector": 26.0, "scaffolder": 20.0}, True),
        ("ACT-2025-18", "A-5101", "air_cooler", "Emergent", "ELP", 260.0, 355.0, 69000.0, 98500.0, "header_box_gasket_leak", {"boilermaker": 195.0, "pipefitter": 95.0, "scaffolder": 65.0}, False),
        ("ACT-2025-19", "P-5101A", "pump", "Base", "ELP", 145.0, 160.0, 41000.0, 45600.0, "seal_flush_tubing", {"millwright": 105.0, "pipefitter": 55.0}, False),
        ("ACT-2025-20", "K-5102A", "compressor", "Base", "VIB", 210.0, 235.0, 62000.0, 69800.0, "rider_band_wear", {"millwright": 175.0, "e_and_i": 60.0}, False),
    ]
    historical_actuals_2025 = [
        {
            "actual_id": row[0],
            "cycle_id": "TAR-5A-2025",
            "requirement_ref": "31-n6",
            "equipment_tag": row[1],
            "equipment_class": row[2],
            "scope_bucket": row[3],
            "iso14224_failure_mode": row[4],
            "planned_hours": row[5],
            "actual_hours": row[6],
            "planned_cost_usd": row[7],
            "actual_cost_usd": row[8],
            "variance_cause": row[9],
            "craft_actual_hours": row[10],
            "no_defect_found": row[11],
            "published_at_utc": "2025-05-15T15:00:00Z",
            "allowed_roles": INTERNAL_ALLOWED_ROLES,
        }
        for row in actuals_specs
    ]

    for collection, key in (
        (items, "equipment_tag"),
        (purchase_orders, "equipment_tag"),
        (substitutions, "equipment_tag"),
        (shadow_work_orders, "equipment_tag"),
        (historical_actuals_2025, "equipment_tag"),
    ):
        for rec in collection:
            if rec[key] not in valid_eq:
                raise ValueError(f"Invalid Unit 5A tag {rec[key]!r} in ERP projection")

    return {
        "schema_version": UNIT5A_V2_SCHEMA_VERSION,
        "site_code": "SITE-REF-A",
        "unit_id": "5A",
        "erp_system": "ERPNext v15.58.0",
        "provenance": "SYNTHETIC",
        "timestamp_basis": "logical",
        "items": items,
        "purchase_orders": purchase_orders,
        "substitutions": substitutions,
        "shadow_work_orders": shadow_work_orders,
        "historical_actuals_2025": historical_actuals_2025,
        "evidence_revision": REVISION,
        "review_records": review_records(master, purchase_orders, items),
    }


def build_p6_schedule_slice(master: dict[str, Any]) -> dict[str, Any]:
    """Build Primavera P6-shaped baseline schedule, 4D logistics objects, and e-PTW permits."""
    valid_eq = {e["tag"] for e in master["major_equipment"]}

    activities_raw = [
        ("ACT-5A-010", "Unit 5A Hydrocarbon Sweep, Steam-Out & Depressurize", "510-B", ["R-5101", "R-5102"], 1, 4, 1, 4, 0, True, "operator", 14, 0.0, ["confined_space"]),
        ("ACT-5A-020", "Install Isolation Blinds ENV-510-01 Feed Surge", "510-A", ["D-5101", "FL-5101A", "FL-5101B", "P-5101A", "P-5101B"], 3, 6, 3, 6, 24, False, "pipefitter", 12, 3.0, ["loto"]),
        ("ACT-5A-030", "Install Isolation Blinds ENV-510-02 Reactor & Feed/Effluent", "510-B", ["R-5101", "R-5102", "E-5101A", "E-5101B", "E-5101C"], 4, 7, 4, 7, 0, True, "pipefitter", 18, 6.0, ["loto"]),
        ("ACT-5A-040", "Install Isolation Blinds ENV-510-03 Charge Heater", "510-D", ["H-5101"], 4, 7, 4, 8, 12, False, "pipefitter", 10, 4.0, ["loto"]),
        ("ACT-5A-050", "Install Isolation Blinds ENV-510-04 Cold HP Separator & Air Cooler", "510-E", ["A-5101", "D-5102", "D-5103"], 5, 8, 5, 8, 36, False, "pipefitter", 10, 8.0, ["loto"]),
        ("ACT-5A-060", "Install Isolation Blinds ENV-510-05 Recycle H2 Compression", "510-F", ["D-5104", "C-5102", "K-5101", "D-5106"], 5, 8, 5, 8, 24, False, "pipefitter", 12, 4.0, ["loto"]),
        ("ACT-5A-070", "Install Isolation Blinds ENV-510-06 Product Stripper", "510-G", ["C-5101", "E-5103", "D-5105", "E-5104"], 5, 8, 5, 8, 36, False, "pipefitter", 12, 6.0, ["loto"]),
        ("ACT-5A-080", "Erect Shared Scaffold Complex Area 510-B/C", "510-C", ["E-5101A", "E-5101B", "E-5101C", "R-5101"], 6, 10, 6, 10, 0, True, "scaffolder", 16, 12.0, ["work_at_height"]),
        ("ACT-5A-090", "R-5101 Guard Reactor Catalyst Unload & Screen", "510-B", ["R-5101"], 8, 18, 8, 19, 12, False, "boilermaker", 18, 14.0, ["confined_space", "inert_entry"]),
        ("ACT-5A-100", "R-5102 Main Reactor Inert Catalyst Dump (Critical Path)", "510-B", ["R-5102"], 8, 22, 8, 22, 0, True, "boilermaker", 24, 18.0, ["confined_space", "inert_entry"]),
        ("ACT-5A-110", "R-5102 Internal HTHA UT Inspection & Quench Tray Repair", "510-B", ["R-5102"], 23, 30, 23, 31, 0, True, "inspector", 14, 18.0, ["confined_space", "hot_work"]),
        ("ACT-5A-120", "R-5102 Dense-Load Catalyst Reload & Head Closure", "510-B", ["R-5102"], 31, 44, 32, 45, 0, True, "boilermaker", 24, 18.0, ["confined_space", "heavy_lift"]),
        ("ACT-5A-130", "E-5101B Tube Bundle Pull via 300T Crane CR-5A-01", "510-C", ["E-5101B"], 11, 18, 11, 19, 12, False, "boilermaker", 16, 10.0, ["heavy_lift"]),
        ("ACT-5A-140", "E-5101B Hydroblast, IRIS Inspection & Weld Overlay", "510-C", ["E-5101B"], 19, 30, 20, 32, 12, False, "welder", 14, 2.0, ["hot_work"]),
        ("ACT-5A-150", "E-5101A/C Hydroblast & Re-Gasket Cluster", "510-C", ["E-5101A", "E-5101C"], 12, 24, 12, 24, 24, False, "boilermaker", 16, 10.0, ["work_at_height"]),
        ("ACT-5A-160", "E-5101B Bundle Re-Insertion & ASME PCC-1 Bolt-Up", "510-C", ["E-5101B"], 31, 38, 33, 40, 12, False, "boilermaker", 16, 10.0, ["heavy_lift", "hydrotest"]),
        ("ACT-5A-170", "H-5101 Charge Heater Decoke & Smart-Pig UT", "510-D", ["H-5101"], 9, 20, 9, 21, 12, False, "inspector", 12, 8.0, ["confined_space"]),
        ("ACT-5A-180", "H-5101 Radiant Pass P91 Weld Repair & Radiography", "510-D", ["H-5101"], 21, 34, 22, 35, 12, False, "welder", 14, 8.0, ["hot_work", "radiography"]),
        ("ACT-5A-190", "K-5101 Dry Gas Seal Cartridge Swap & Rotor Check", "510-F", ["K-5101", "KT-5101"], 10, 28, 10, 28, 24, False, "millwright", 12, 4.0, ["heavy_lift"]),
        ("ACT-5A-200", "C-5101 Top-Tray Monel Deck Replacement & Overhead Welding", "510-G", ["C-5101", "E-5103"], 12, 32, 12, 33, 18, False, "boilermaker", 16, 20.0, ["confined_space", "hot_work"]),
        ("ACT-5A-210", "Night-Shift Radiography Sweep Area 510-C/D Weld Closures", "510-C", ["E-5101B", "H-5101"], 24, 28, 24, 28, 24, False, "inspector", 6, 6.0, ["radiography"]),
        ("ACT-5A-220", "A-5101 Fin-Fan Cleaning & Header Box Re-Gasket", "510-E", ["A-5101", "D-5102"], 14, 26, 14, 26, 48, False, "boilermaker", 10, 14.0, ["work_at_height"]),
        ("ACT-5A-230", "30-PSV Bench Recertification & Reinstall Campaign", "510-B", ["R-5101", "R-5102", "C-5101", "D-5102"], 16, 40, 16, 40, 24, False, "pipefitter", 10, 12.0, ["work_at_height"]),
        ("ACT-5A-240", "Mechanical Completion Walkdowns & Punchlist Closure", "510-B", ["R-5102", "E-5101B", "H-5101", "C-5101", "K-5101"], 45, 48, 46, 49, 0, True, "inspector", 14, 6.0, ["hydrotest"]),
        ("ACT-5A-250", "Blind Removal, N2 Purge & Tightness Test", "510-B", ["R-5101", "R-5102", "E-5101B", "H-5101", "C-5101"], 49, 52, 50, 53, 0, True, "pipefitter", 20, 6.0, ["loto", "hydrotest"]),
        ("ACT-5A-260", "PSSR Evidence Verification & Operations Handback", "510-B", ["R-5101", "R-5102", "E-5101A", "E-5101B", "H-5101", "C-5101", "K-5101"], 53, 56, 54, 56, 0, True, "operator", 12, 0.0, ["pssr"]),
    ]

    activities = []
    for row in activities_raw:
        if not set(row[3]).issubset(valid_eq):
            raise ValueError(f"Invalid equipment tag in P6 activity {row[0]}")
        activities.append(
            {
                "activity_id": row[0],
                "name": row[1],
                "area": row[2],
                "equipment_tags": row[3],
                "baseline_start_shift": row[4],
                "baseline_finish_shift": row[5],
                "current_start_shift": row[6],
                "current_finish_shift": row[7],
                "total_float_hours": row[8],
                "is_critical": row[9],
                "primary_craft": row[10],
                "headcount_per_shift": row[11],
                "elevation_m": row[12],
                "hazard_flags": row[13],
                "published_at_utc": DATA_DATE,
                "allowed_roles": SHARED_CONTRACTOR_ROLES,
            }
        )

    logistics_objects = [
        {"object_id": "CR-5A-01", "type": "crane", "name": "300T Mobile Lattice Crane (Area 510-B/C)", "area": "510-C", "x": 380, "y": 290, "radius_m": 28.0, "active_start_shift": 11, "active_end_shift": 44, "hazard_type": "heavy_lift", "allowed_roles": SHARED_CONTRACTOR_ROLES, "published_at_utc": DATA_DATE},
        {"object_id": "CR-5A-02", "type": "crane", "name": "150T Hydraulic Crane (Area 510-G Stripper)", "area": "510-G", "x": 760, "y": 240, "radius_m": 22.0, "active_start_shift": 12, "active_end_shift": 34, "hazard_type": "heavy_lift", "allowed_roles": SHARED_CONTRACTOR_ROLES, "published_at_utc": DATA_DATE},
        {"object_id": "RT-ZONE-5A-01", "type": "radiography_exclusion", "name": "Gamma Radiography Exclusion Perimeter 510-C/D", "area": "510-C", "x": 420, "y": 360, "radius_m": 35.0, "active_start_shift": 24, "active_end_shift": 28, "hazard_type": "radiography", "allowed_roles": SHARED_CONTRACTOR_ROLES, "published_at_utc": DATA_DATE},
        {"object_id": "LAY-5A-01", "type": "laydown", "name": "Exchanger Bundle Cleaning & Staging Pad", "area": "510-C", "x": 310, "y": 410, "radius_m": 20.0, "active_start_shift": 10, "active_end_shift": 42, "hazard_type": "congestion", "allowed_roles": SHARED_CONTRACTOR_ROLES, "published_at_utc": DATA_DATE},
        {"object_id": "SCF-5A-01", "type": "scaffold", "name": "Multi-Level Scaffold Deck Area 510-B/C", "area": "510-C", "x": 365, "y": 270, "radius_m": 16.0, "active_start_shift": 6, "active_end_shift": 48, "hazard_type": "work_at_height", "allowed_roles": SHARED_CONTRACTOR_ROLES, "published_at_utc": DATA_DATE},
    ]

    permits = [
        {"permit_id": "PTW-5A-001", "permit_type": "hot_work", "activity_id": "ACT-5A-140", "area": "510-C", "equipment_tag": "E-5101B", "start_shift": 20, "end_shift": 32, "elevation_m": 2.0, "status": "draft_planned", "issuer_role": "Area Operations Authority", "allowed_roles": SHARED_CONTRACTOR_ROLES, "published_at_utc": DATA_DATE},
        {"permit_id": "PTW-5A-002", "permit_type": "radiography", "activity_id": "ACT-5A-210", "area": "510-C", "equipment_tag": "E-5101B", "start_shift": 24, "end_shift": 28, "elevation_m": 6.0, "status": "draft_planned", "issuer_role": "Process Safety Lead", "allowed_roles": SHARED_CONTRACTOR_ROLES, "published_at_utc": DATA_DATE},
        {"permit_id": "PTW-5A-003", "permit_type": "heavy_lift", "activity_id": "ACT-5A-130", "area": "510-C", "equipment_tag": "E-5101B", "start_shift": 11, "end_shift": 19, "elevation_m": 10.0, "status": "draft_planned", "issuer_role": "Area Operations Authority", "allowed_roles": SHARED_CONTRACTOR_ROLES, "published_at_utc": DATA_DATE},
        {"permit_id": "PTW-5A-004", "permit_type": "confined_space", "activity_id": "ACT-5A-100", "area": "510-B", "equipment_tag": "R-5102", "start_shift": 8, "end_shift": 22, "elevation_m": 18.0, "status": "draft_planned", "issuer_role": "Area Operations Authority", "allowed_roles": SHARED_CONTRACTOR_ROLES, "published_at_utc": DATA_DATE},
        {"permit_id": "PTW-5A-005", "permit_type": "hot_work", "activity_id": "ACT-5A-180", "area": "510-D", "equipment_tag": "H-5101", "start_shift": 22, "end_shift": 35, "elevation_m": 8.0, "status": "draft_planned", "issuer_role": "Area Operations Authority", "allowed_roles": SHARED_CONTRACTOR_ROLES, "published_at_utc": DATA_DATE},
        {"permit_id": "PTW-5A-006", "permit_type": "confined_space", "activity_id": "ACT-5A-200", "area": "510-G", "equipment_tag": "C-5101", "start_shift": 12, "end_shift": 33, "elevation_m": 20.0, "status": "draft_planned", "issuer_role": "Area Operations Authority", "allowed_roles": SHARED_CONTRACTOR_ROLES, "published_at_utc": DATA_DATE},
        {"permit_id": "LOTO-5A-ENV02", "permit_type": "loto_isolation", "activity_id": "ACT-5A-030", "area": "510-B", "equipment_tag": "R-5102", "start_shift": 4, "end_shift": 53, "elevation_m": 6.0, "status": "draft_planned", "issuer_role": "Area Operations Authority", "allowed_roles": SHARED_CONTRACTOR_ROLES, "published_at_utc": DATA_DATE},
    ]

    schedule = {
        "schema_version": UNIT5A_V2_SCHEMA_VERSION,
        "unit_id": "5A",
        "site_code": "SITE-REF-A",
        "total_shifts": 56,
        "shift_hours": SHIFT_HOURS,
        "provenance": "SYNTHETIC",
        "timestamp_basis": "logical",
        "calendars": [
            {"calendar_id": CALENDAR, "description": "24/7 turnaround 2x12h shift calendar", "shifts_per_day": 2},
            {"calendar_id": RT_CALENDAR, "description": "Night-shift radiography clearance window (18:00-06:00)", "shifts_per_day": 1},
        ],
        "economics": {
            "lp_daily_outage_margin_usd": UNIT5A_LP_DAILY_MARGIN_USD,
            "planned_duration_days": UNIT5A_PLANNED_DURATION_DAYS,
            "planned_total_lpo_usd": round(UNIT5A_LP_DAILY_MARGIN_USD * UNIT5A_PLANNED_DURATION_DAYS, 2),
            "source_artifact": "ART-U5A-03-XLSX (PPC ADR-0079 Pyomo LP)",
            "allowed_roles": INTERNAL_ALLOWED_ROLES,
            "published_at_utc": "2026-06-05T00:00:00Z",
        },
        "activities": activities,
        "logistics_objects": logistics_objects,
        "permits": permits,
    }
    enrich_schedule(schedule, SHARED_CONTRACTOR_ROLES)
    return schedule


def build_people_roles_slice() -> dict[str, Any]:
    """Build EPG-aligned synthetic site authorities, craft caps, and contractor lanes."""
    return {
        "schema_version": UNIT5A_V2_SCHEMA_VERSION,
        "unit_id": "5A",
        "site_code": "SITE-REF-A",
        "provenance": "SYNTHETIC",
        "timestamp_basis": "logical",
        "published_at_utc": "2028-01-15T00:00:00Z",
        "allowed_roles": SHARED_CONTRACTOR_ROLES,
        "authorities": [
            {"role": MANAGER, "display_name": MANAGER_NAME, "can_approve_planning_order": True,
             "authority_scope": "Planning order preparation, frozen list governance, DRB chair, cut-line sign-off"},
            {"role": "Area Operations Authority", "display_name": "Marcus Cole (Synthetic)", "authority_scope": "LOTO/blind sign-off, SIMOPS clearance, PSSR startup acceptance"},
            {"role": "Process Safety Lead", "display_name": "Priya Nair (Synthetic)", "authority_scope": "OSHA 1910.119(l) MOC screening, radiography clearance, deferral risk review"},
            {"role": "Lead Inspection Engineer", "display_name": "David Okafor (Synthetic)", "authority_scope": "API 580/584 RBI basis, HOIS-RP-103 NII approval, API 579 FFS disposition"},
            {"role": "Materials & Logistics Lead", "display_name": "Hannah Lind (Synthetic)", "authority_scope": "ERPNext PO tracking, long-lead kitting, Cold Eyes material gate"},
            {"role": "Lead Scheduler", "display_name": "Carlos Mendez (Synthetic)", "authority_scope": "Primavera P6 baseline control, critical-path float, 4D shift deconfliction"},
            {"role": "Finance Controller", "display_name": "Rachel Cho (Synthetic)", "authority_scope": "EPM-aligned ValueClaim validation and cost variance sign-off"},
        ],
        "contractors": [
            {
                "contractor_id": "CONT-5A-MECH",
                "name": "Gulf Coast Mechanical Services (Synthetic)",
                "assigned_areas": ["510-A", "510-C", "510-D", "510-E", "510-G"],
                "disciplines": ["boilermaker", "pipefitter", "welder", "scaffolder"],
                "review_lane_role": "Contractor Reviewer",
                "allowed_actions": ["comment", "acknowledge_revision", "flag_field_constraint"],
            },
            {
                "contractor_id": "CONT-5A-CAT",
                "name": "Bayou Specialty Catalysts (Synthetic)",
                "assigned_areas": ["510-B"],
                "disciplines": ["boilermaker", "inert_entry"],
                "review_lane_role": "Contractor Reviewer",
                "allowed_actions": ["comment", "acknowledge_revision", "flag_field_constraint"],
            },
            {
                "contractor_id": "CONT-5A-NDE",
                "name": "PADD-3 NDE & Rotating Services (Synthetic)",
                "assigned_areas": ["510-B", "510-C", "510-D", "510-F", "510-G"],
                "disciplines": ["inspector", "millwright", "e_and_i"],
                "review_lane_role": "Contractor Reviewer",
                "allowed_actions": ["comment", "acknowledge_revision", "flag_field_constraint"],
            },
        ],
        "craft_daily_caps": {
            "boilermaker": 92,
            "pipefitter": 64,
            "welder": 40,
            "millwright": 26,
            "e_and_i": 24,
            "scaffolder": 38,
            "inspector": 28,
            "operator": 24,
        },
    }


# Replay identities belong to this synthetic release. They convey no plant access.
_REPLAY_PRINCIPALS = {
    "Planner": "principal-tar-planner", "TAR Manager": "principal-tar-manager",
    "Operator": "principal-ops-authority", "Shift Supervisor": "principal-ops-authority",
    "Risk Analyst": "principal-risk-auditor", "Auditor": "principal-risk-auditor",
    "Contractor Reviewer": "principal-contractor-mech",
}


def record_delivery(batches: dict, dataset: str, stamp: str, roles: list[str]) -> None:
    """Record each eligible role's immediate receipt when the replay issues a batch."""
    batch = batches.setdefault(stamp, {"source_recorded_at_utc": stamp, "receipts": {}})
    for recipient in roles:
        if recipient not in batch["receipts"]:
            batch["receipts"][recipient] = {
                "receipt_id": receipt_id(dataset, stamp, recipient), "available_at_utc": stamp,
            }


def _access_history(slices: dict[str, dict]) -> dict:
    """Issue the rehearsal's delivery register. Never recreate it in the query path."""
    grants: dict[str, list] = {}
    # The synthetic replay opens at midnight on the date of the first recorded lesson.
    start = "2025-05-15T00:00:00Z"
    for role, principal in _REPLAY_PRINCIPALS.items():
        grants.setdefault(principal, []).append({
            "role": role, "recorded_at_utc": start, "start_utc": start, "end_utc": None, "effect": "allow",
        })
    grants["principal-tar-manager"].append(dict(grants["principal-tar-planner"][0]))
    deliveries: dict[str, dict] = {}
    for path, doc in slices.items():
        dataset = path.split("/")[0]
        deliveries[dataset] = batches = {}

        if dataset in {"people", "schedule"}:
            record_delivery(batches, dataset, doc["published_at_utc"], doc["allowed_roles"])
        if dataset == "schedule":
            record_delivery(batches, dataset, doc["economics"]["published_at_utc"], doc["economics"]["allowed_roles"])
        for section in ("asset_streams", "purchase_orders", *ERP_SECTIONS, *SCHEDULE_SECTIONS):
            for record in doc.get(section, []):
                roles = record["allowed_roles"]
                record_delivery(batches, dataset, record["published_at_utc"], roles)
                if section == "asset_streams":
                    record_delivery(batches, dataset, record["assessment_published_at_utc"], roles)
                for event in record.get("points", []) + record.get("lifecycle_events", []):
                    record_delivery(batches, dataset, event["published_at_utc"], roles)

    return {"context": dict(CONTEXT), "offline_principals": dict(_REPLAY_PRINCIPALS),
            "grants": grants, "deliveries": deliveries}



def build_unit5a_v2_bundle(output_dir: Path) -> dict[str, Any]:
    """Write all `unit5a-v2/` domain slices and `bundle_manifest.json`, with zero-leak scan."""
    output_dir.mkdir(parents=True, exist_ok=True)
    master = build_unit5a_equipment_master()

    slices: dict[str, dict[str, Any]] = {
        "ot/unit5a-iow-telemetry-t12-t0.json": build_ot_iow_slice(master),
        "erp/unit5a-erpnext-projection.json": build_erp_projection_slice(master),
        "schedule/unit5a-p6-baseline.json": build_p6_schedule_slice(master),
        "people/unit5a-epg-roles.json": build_people_roles_slice(),
    }

    validate_review(slices["erp/unit5a-erpnext-projection.json"], slices["schedule/unit5a-p6-baseline.json"],
                    slices["people/unit5a-epg-roles.json"], master)
    markers = v2_forbidden_observable_markers()
    file_entries: list[dict[str, Any]] = []
    total_leaks = 0
    for rel_path in EXPECTED_UNIT5A_V2_FILES:
        payload = slices[rel_path]
        target = output_dir / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = _canonical_json(payload).encode("utf-8")
        hits = scan_observable_bytes_v2(raw, markers=markers)
        if hits:
            total_leaks += len(hits)
            raise ValueError(f"Zero-leak scan failed for {rel_path}: {hits[:3]}")
        target.write_bytes(raw)
        file_entries.append(
            {
                "path": rel_path,
                "sha256": _sha256_bytes(raw),
                "byte_size": len(raw),
            }
        )

    manifest = {
        "schema_version": UNIT5A_V2_SCHEMA_VERSION,
        "bundle_id": "unit5a-v2",
        "evidence_revision": REVISION,
        "unit_id": "5A",
        "site_code": "SITE-REF-A",
        "provenance": "SYNTHETIC",
        "timestamp_basis": "logical",
        "unit5a_v1_parent_contract": "ADR-0081",
        "root_world_model_adr": "ADR-0082",
        "bundle_contract_adr": "ADR-0083",
        "zero_leak_receipt": {
            "scanner": "scan_observable_bytes_v2",
            "leaks": total_leaks,
            "files_scanned": len(file_entries) + 1,
        },
        "access_history": _access_history(slices),
        "files": file_entries,
    }
    manifest_bytes = _canonical_json(manifest).encode("utf-8")
    manifest_hits = scan_observable_bytes_v2(manifest_bytes, markers=markers)
    if manifest_hits:
        raise ValueError(f"Zero-leak scan failed for bundle_manifest.json: {manifest_hits[:3]}")
    (output_dir / "bundle_manifest.json").write_bytes(manifest_bytes)
    return manifest


def _scan_bytes_for_leaks(raw: bytes, *, scan_hidden_canaries: bool) -> list[str]:
    markers = v2_forbidden_observable_markers() if scan_hidden_canaries else OBSERVABLE_ONLY_FORBIDDEN_TOKENS
    return scan_observable_bytes_v2(raw, markers=markers)


def verify_unit5a_v2_bundle(
    bundle_dir: Path,
    *,
    expected_manifest_sha256: str | None = None,
    scan_hidden_canaries: bool = True,
) -> dict[str, Any]:
    """Verify exact file set, SHA-256 digests, zero leaks, and Unit 5A scope; return verified docs.

    Set `scan_hidden_canaries=True` on the PPC producer side to scan against full hidden canaries,
    or `scan_hidden_canaries=False` on offline downstream consumers (such as TAR) that hold only
    observable artifacts; offline mode requires an explicit `expected_manifest_sha256` pin and still
    runs `scan_observable_bytes_v2` against `OBSERVABLE_ONLY_FORBIDDEN_TOKENS`.
    """
    if not scan_hidden_canaries and not expected_manifest_sha256:
        raise ValueError("Offline mode (scan_hidden_canaries=False) requires an explicit expected_manifest_sha256 pin")
    manifest_path = bundle_dir / "bundle_manifest.json"
    if not manifest_path.is_file():
        raise ValueError(f"Missing bundle_manifest.json in {bundle_dir}")
    manifest_bytes = manifest_path.read_bytes()
    manifest_sha256 = _sha256_bytes(manifest_bytes)
    if expected_manifest_sha256 is not None and manifest_sha256 != expected_manifest_sha256:
        raise ValueError(
            f"Manifest SHA-256 mismatch: expected {expected_manifest_sha256}, got {manifest_sha256}"
        )

    manifest_hits = _scan_bytes_for_leaks(manifest_bytes, scan_hidden_canaries=scan_hidden_canaries)
    if manifest_hits:
        raise ValueError(f"Hidden leak marker detected in bundle_manifest.json: {manifest_hits[:3]}")

    manifest = json.loads(manifest_bytes.decode("utf-8"))
    if manifest.get("schema_version") != UNIT5A_V2_SCHEMA_VERSION:
        raise ValueError(f"Unexpected schema_version: {manifest.get('schema_version')!r}")
    if manifest.get("provenance") != "SYNTHETIC":
        raise ValueError(f"Unexpected provenance: {manifest.get('provenance')!r}")
    if manifest.get("unit_id") != "5A":
        raise ValueError(f"Unexpected manifest unit_id: {manifest.get('unit_id')!r}")

    entries = manifest.get("files")
    if not isinstance(entries, list):
        raise ValueError("Manifest 'files' must be a list")
    declared_paths = tuple(sorted(str(e.get("path", "")) for e in entries if isinstance(e, dict)))
    if declared_paths != EXPECTED_UNIT5A_V2_FILES:
        raise ValueError(
            f"Manifest file set mismatch: expected {EXPECTED_UNIT5A_V2_FILES}, got {declared_paths}"
        )

    verified_docs: dict[str, dict[str, Any]] = {}
    for entry in entries:
        rel_path = str(entry["path"])
        target = (bundle_dir / rel_path).resolve()
        if not target.is_relative_to(bundle_dir.resolve()):
            raise ValueError(f"Path traversal outside bundle_dir: {rel_path}")
        if not target.is_file():
            raise ValueError(f"Missing declared bundle file: {rel_path}")
        raw = target.read_bytes()
        digest = _sha256_bytes(raw)
        if digest != entry["sha256"]:
            raise ValueError(
                f"SHA-256 mismatch for {rel_path}: expected {entry['sha256']}, got {digest}"
            )
        if len(raw) != entry["byte_size"]:
            raise ValueError(f"Byte-size mismatch for {rel_path}")
        hits = _scan_bytes_for_leaks(raw, scan_hidden_canaries=scan_hidden_canaries)
        if hits:
            raise ValueError(f"Hidden leak marker detected in {rel_path}: {hits[:3]}")
        parsed = json.loads(raw.decode("utf-8"))
        if parsed.get("unit_id") != "5A":
            raise ValueError(f"Cross-unit payload rejected in {rel_path}: unit_id={parsed.get('unit_id')!r}")
        if parsed.get("provenance") != "SYNTHETIC":
            raise ValueError(f"Unexpected payload provenance in {rel_path}: {parsed.get('provenance')!r}")
        if parsed.get("schema_version") != UNIT5A_V2_SCHEMA_VERSION:
            raise ValueError(f"Unexpected payload schema_version in {rel_path}")
        verified_docs[rel_path] = parsed

    # The old release predates these records. Only its exact published bytes
    # may omit the revision. Future OT samples do not change a planning issue.
    if manifest_sha256 != _PRE_REVIEW_MANIFEST:
        if (manifest.get("bundle_id") != "unit5a-v2" or manifest.get("evidence_revision") != REVISION
                or any(entry["sha256"] != _ISSUED_PLANNING_FILES[entry["path"]]
                       for entry in entries if entry["path"] in _ISSUED_PLANNING_FILES)):
            raise ValueError("Unit 5A projections differ from the issued evidence revision")
        history = manifest.get("access_history")
        if _sha256_bytes(_canonical_json(history).encode()) != _ISSUED_HISTORY:
            raise ValueError("Unit 5A delivery or grant history differs from the issued register")

    return {
        "passed": True,
        "verified_files": len(verified_docs),
        "bundle_id": manifest["bundle_id"],
        "manifest_sha256": manifest_sha256,
        "scan_mode": "hidden_canaries_v2" if scan_hidden_canaries else "observable_only_offline",
        "verified_docs": verified_docs,
        "access_history": manifest.get("access_history", {}),
        "verified_at_utc": datetime.now(timezone.utc).isoformat(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build or verify PPC Unit 5A unit5a-v2/ domain bundle.")
    parser.add_argument("--output-dir", type=Path, required=True, help="Target unit5a-v2/ directory")
    parser.add_argument("--verify-only", action="store_true", help="Verify an existing unit5a-v2/ directory")
    args = parser.parse_args(argv)
    if args.verify_only:
        res = verify_unit5a_v2_bundle(args.output_dir)
        summary = {k: v for k, v in res.items() if k != "verified_docs"}
        print(json.dumps(summary, indent=2))
    else:
        manifest = build_unit5a_v2_bundle(args.output_dir)
        res = verify_unit5a_v2_bundle(args.output_dir)
        summary = {k: v for k, v in res.items() if k != "verified_docs"}
        print(json.dumps({"manifest_files": len(manifest["files"]), "verify": summary}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
