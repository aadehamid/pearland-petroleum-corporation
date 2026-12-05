"""Pearland Petroleum Corporation Refinery A Unit 5A (510-series) canonical plant master, battery limits, and process basis.

Standalone Unit 5A module outside PPC-018 generators (ADR-0081).
Reads PPC canonical fixtures (`refinery_a_design_basis.yaml`, `refinery_a_ot_tags_v2.yaml`,
and `generators/wm3_plantwide_aging.py`) read-only without modifying frozen artifacts.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import yaml

from generators.equations import hcu_polytropic_head_j_kg

REPO_ROOT = Path(__file__).resolve().parents[1]
DESIGN_BASIS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_design_basis.yaml"
OT_TAGS_V2_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_ot_tags_v2.yaml"
CFG0_TOPOLOGY_PATH = REPO_ROOT / "fixtures" / "golden" / "cfg0_dexpi_topology.json"
WM3_AGING_PATH = REPO_ROOT / "generators" / "wm3_plantwide_aging.py"

RHO_W_60F = 999.016
C_BBL_M3 = 0.158987294928
MW_S = 32.065
MW_H2S = 34.0809
R_UNIVERSAL = 8.314462618

SHACL_CLASS_MAP: dict[str, str] = {
    "filter": "Filter",
    "vessel": "Vessel",
    "pump": "RotatingEquipment",
    "reactor": "Reactor",
    "exchanger": "Exchanger",
    "heater": "FiredHeater",
    "air_cooler": "AirCooler",
    "column": "Column",
    "compressor": "RotatingEquipment",
    "turbine": "RotatingEquipment",
}

# Engineering unit rule locked by ADR-0081 Decision 3.
# Native ppmw is preserved in equipment-master.json, process-basis.json, and refinery_a_ot_tags_v2.yaml.
INSTRUMENT_UNIT_BY_TYPE: dict[str, str] = {
    "PT": "bar",
    "TT": "degC",
    "FT": "bbl/h",
    "LT": "pct",
    "AT": "ppmw",
    "FI": "t/day",
    "AI": "ppmw",
    "AIC": "pct",
}

# Default engineering ranges by instrument type (SYNTHETIC) for EDI instrumentation register completeness.
INSTRUMENT_DEFAULT_RANGE_BY_TYPE: dict[str, list[float]] = {
    "PT": [0.0, 125.0],
    "TT": [0.0, 450.0],
    "FT": [0.0, 3000.0],
    "LT": [0.0, 100.0],
    "AT": [0.0, 30.0],
}

# (tag, description, equipment_class, area, sheet, p_op, p_des, t_op, t_des, suct_bv, disch_bv)
MAJOR_SPECS: list[tuple[str, str, str, str, str, float, float, float, float, str | None, str | None]] = [
    ("FL-5101A", "Feed filter A", "filter", "510-A", "510-PID-001", 5.5, 10.0, 60.0, 120.0, None, None),
    ("FL-5101B", "Feed filter B", "filter", "510-A", "510-PID-001", 5.5, 10.0, 60.0, 120.0, None, None),
    ("D-5101", "Feed surge drum", "vessel", "510-A", "510-PID-001", 4.5, 9.0, 62.0, 120.0, None, None),
    ("P-5101A", "Charge pump A (north)", "pump", "510-A", "510-PID-001", 98.5, 120.0, 62.0, 130.0, "HV-5117", "HV-5121"),
    ("P-5101B", "Charge pump B (south)", "pump", "510-A", "510-PID-001", 98.5, 120.0, 62.0, 130.0, "HV-5118", "HV-5122"),
    ("R-5101", "Guard reactor", "reactor", "510-B", "510-PID-002", 92.0, 118.0, 346.0, 440.0, None, None),
    ("R-5102", "Main reactor, two beds with quench", "reactor", "510-B", "510-PID-002", 89.0, 118.0, 374.0, 440.0, None, None),
    ("E-5101A", "Feed/effluent exchanger shell 1 of 3", "exchanger", "510-C", "510-PID-002", 95.0, 120.0, 237.0, 430.0, None, None),
    ("E-5101B", "Feed/effluent exchanger shell 2 of 3", "exchanger", "510-C", "510-PID-002", 94.0, 120.0, 306.0, 430.0, None, None),
    ("E-5101C", "Feed/effluent exchanger shell 3 of 3", "exchanger", "510-C", "510-PID-002", 93.0, 120.0, 374.0, 430.0, None, None),
    ("E-5102", "Effluent trim cooler", "exchanger", "510-C", "510-PID-003", 82.0, 105.0, 110.0, 180.0, None, None),
    ("E-5104", "Product cooler", "exchanger", "510-C", "510-PID-005", 12.0, 20.0, 185.0, 240.0, None, None),
    ("H-5101", "Charge heater, two passes", "heater", "510-D", "510-PID-002", 94.0, 125.0, 332.0, 450.0, None, None),
    ("A-5101", "Effluent air cooler, 4 bays", "air_cooler", "510-E", "510-PID-003", 84.0, 108.0, 169.0, 230.0, None, None),
    ("D-5102", "Cold high-pressure separator", "vessel", "510-E", "510-PID-003", 80.0, 102.0, 50.0, 110.0, None, None),
    ("D-5103", "Low-pressure separator", "vessel", "510-E", "510-PID-003", 14.0, 22.0, 52.0, 110.0, None, None),
    ("P-5104A", "Wash water pump A", "pump", "510-E", "510-PID-003", 86.0, 108.0, 45.0, 100.0, "HV-5183", "HV-5184"),
    ("P-5104B", "Wash water pump B", "pump", "510-E", "510-PID-003", 86.0, 108.0, 45.0, 100.0, "HV-5185", "HV-5186"),
    ("D-5104", "Recycle gas knockout drum", "vessel", "510-F", "510-PID-004", 75.0, 96.0, 48.0, 100.0, None, None),
    ("C-5102", "Recycle gas amine scrubber", "column", "510-F", "510-PID-004", 76.0, 98.0, 50.0, 110.0, None, None),
    ("K-5101", "Recycle gas compressor, centrifugal", "compressor", "510-F", "510-PID-004", 96.0, 118.0, 72.0, 130.0, "HV-5155", "HV-5156"),
    ("KT-5101", "Steam turbine driver for K-5101", "turbine", "510-F", "510-PID-004", 42.0, 52.0, 385.0, 440.0, None, None),
    ("D-5106", "Makeup gas knockout drum", "vessel", "510-F", "510-PID-004", 22.0, 32.0, 40.0, 100.0, None, None),
    ("K-5102A", "Makeup hydrogen compressor A, reciprocating", "compressor", "510-F", "510-PID-004", 96.0, 118.0, 95.0, 160.0, "HV-5173", "HV-5174"),
    ("K-5102B", "Makeup hydrogen compressor B, reciprocating", "compressor", "510-F", "510-PID-004", 96.0, 118.0, 95.0, 160.0, "HV-5175", "HV-5176"),
    ("C-5101", "Product stripper, 30 trays", "column", "510-G", "510-PID-005", 8.5, 15.0, 235.0, 290.0, None, None),
    ("E-5103", "Stripper overhead condenser", "exchanger", "510-G", "510-PID-005", 8.0, 15.0, 145.0, 200.0, None, None),
    ("D-5105", "Stripper overhead drum", "vessel", "510-G", "510-PID-005", 7.5, 15.0, 48.0, 110.0, None, None),
    ("P-5102A", "Stripper reflux pump A", "pump", "510-G", "510-PID-005", 14.0, 22.0, 48.0, 110.0, "HV-5195", "HV-5196"),
    ("P-5102B", "Stripper reflux pump B", "pump", "510-G", "510-PID-005", 14.0, 22.0, 48.0, 110.0, "HV-5197", "HV-5198"),
    ("P-5103A", "Stripper bottoms pump A", "pump", "510-G", "510-PID-005", 16.0, 24.0, 230.0, 285.0, "HV-5199", "HV-5200"),
    ("P-5103B", "Stripper bottoms pump B", "pump", "510-G", "510-PID-005", 16.0, 24.0, 230.0, 285.0, "HV-5201", "HV-5202"),
]

PSV_TARGETS: list[tuple[str, str, str, str]] = [
    ("PSV-5101", "D-5101", "F", "Feed surge drum primary relief"),
    ("PSV-5102", "R-5101", "H", "Guard reactor inlet relief"),
    ("PSV-5103", "R-5102", "J", "Main reactor primary relief"),
    ("PSV-5104", "D-5102", "H", "HP separator relief valve A side (south) on nozzle N7"),
    ("PSV-5105", "D-5102", "H", "HP separator relief valve B side (north) on nozzle N8"),
    ("PSV-5106", "E-5101A", "F", "E-5101A shell-side thermal/blocked outlet relief"),
    ("PSV-5107", "E-5101B", "F", "E-5101B shell-side thermal/blocked outlet relief"),
    ("PSV-5108", "E-5101C", "F", "E-5101C shell-side thermal/blocked outlet relief"),
    ("PSV-5109", "E-5102", "E", "Effluent trim cooler shell relief"),
    ("PSV-5110", "E-5104", "E", "Product cooler shell relief"),
    ("PSV-5111", "D-5103", "G", "LP separator primary relief"),
    ("PSV-5112", "D-5104", "H", "Recycle gas KO drum primary relief"),
    ("PSV-5113", "C-5102", "J", "Amine scrubber overhead relief"),
    ("PSV-5114", "D-5106", "G", "Makeup gas KO drum relief"),
    ("PSV-5115", "C-5101", "K", "Product stripper overhead primary relief A"),
    ("PSV-5116", "C-5101", "K", "Product stripper overhead spare relief B"),
    ("PSV-5117", "E-5103", "F", "Stripper overhead condenser shell relief"),
    ("PSV-5118", "D-5105", "G", "Stripper overhead drum primary relief"),
    ("PSV-5119", "H-5101", "F", "Charge heater pass 1 thermal relief"),
    ("PSV-5120", "H-5101", "F", "Charge heater pass 2 thermal relief"),
    ("PSV-5121", "A-5101", "G", "Effluent air cooler inlet header relief"),
    ("PSV-5122", "K-5101", "H", "Recycle gas compressor discharge relief"),
    ("PSV-5123", "K-5102A", "F", "Makeup compressor A 2nd stage discharge relief"),
    ("PSV-5124", "K-5102B", "F", "Makeup compressor B 2nd stage discharge relief"),
    ("PSV-5125", "FL-5101A", "D", "Feed filter A thermal relief"),
    ("PSV-5126", "FL-5101B", "D", "Feed filter B thermal relief"),
    ("PSV-5127", "P-5101A", "D", "Charge pump A discharge thermal relief"),
    ("PSV-5128", "P-5101B", "D", "Charge pump B discharge thermal relief"),
    ("PSV-5129", "R-5102", "J", "Main reactor spare relief B"),
    ("PSV-5130", "E-5101C", "E", "E-5101C tube-side blocked-in relief"),
]

# 112 block valves partitioned across ENV-510-01..06 (14, 38, 16, 12, 10, 22)
ENVELOPE_BLOCK_VALVE_SPECS: list[tuple[str, list[tuple[str, str, str]]]] = [
    (
        "ENV-510-01",
        [
            ("HV-5111", "FL-5101A", "Feed battery-limit inlet block valve"),
            ("HV-5112", "FL-5101A", "Filter FL-5101A inlet block valve"),
            ("HV-5113", "FL-5101A", "Filter FL-5101A outlet block valve"),
            ("HV-5114", "FL-5101B", "Filter FL-5101B inlet block valve"),
            ("HV-5116", "FL-5101B", "Filter FL-5101B outlet block valve"),
            ("HV-5117", "P-5101A", "Charge pump P-5101A suction block valve"),
            ("HV-5118", "P-5101B", "Charge pump P-5101B suction block valve"),
            ("HV-5119", "D-5101", "Feed surge drum D-5101 drain block valve"),
            ("HV-5120", "D-5101", "Feed surge drum D-5101 N2 blanket block valve"),
            ("HV-5110", "D-5101", "Feed surge drum D-5101 vent block valve"),
            ("XV-5111", "D-5101", "Feed battery-limit emergency shutdown valve"),
            ("XV-5112", "D-5101", "Feed surge drum outlet ESD valve"),
            ("XV-5113", "P-5101A", "Charge pump A suction remote isolation valve"),
            ("XV-5114", "P-5101B", "Charge pump B suction remote isolation valve"),
        ],
    ),
    (
        "ENV-510-02",
        [
            ("HV-5101", "E-5101A", "Combined feed inlet block valve"),
            ("HV-5102", "E-5101A", "Reactor effluent outlet block valve to A-5101"),
            ("HV-5103", "E-5101A", "Recycle gas to combined feed block valve"),
            ("HV-5115", "R-5102", "Interbed quench gas block valve"),
            ("XV-5210", "R-5101", "Reactor inlet emergency isolation valve"),
            ("HV-5121", "P-5101A", "Charge pump P-5101A discharge block valve"),
            ("HV-5122", "P-5101B", "Charge pump P-5101B discharge block valve"),
            ("HV-5123", "E-5101A", "E-5101A tube drain block valve"),
            ("HV-5124", "E-5101A", "E-5101A shell vent block valve"),
            ("HV-5125", "E-5101B", "E-5101B tube drain block valve"),
            ("HV-5126", "E-5101B", "E-5101B shell vent block valve"),
            ("HV-5127", "E-5101C", "E-5101C tube drain block valve"),
            ("HV-5128", "E-5101C", "E-5101C shell vent block valve"),
            ("HV-5129", "H-5101", "Charge heater pass 1 inlet block valve"),
            ("HV-5130", "H-5101", "Charge heater pass 2 inlet block valve"),
            ("HV-5131", "H-5101", "Charge heater pass 1 outlet block valve"),
            ("HV-5132", "H-5101", "Charge heater pass 2 outlet block valve"),
            ("HV-5133", "H-5101", "Charge heater steam decoke tie-in block valve"),
            ("HV-5134", "R-5101", "Guard reactor N2 purge inlet block valve"),
            ("HV-5135", "R-5101", "Guard reactor catalyst dump isolation valve"),
            ("HV-5136", "R-5102", "Main reactor N2 purge inlet block valve"),
            ("HV-5137", "R-5102", "Main reactor flare depressuring block valve"),
            ("HV-5138", "A-5101", "Wash water injection check/block valve at A-5101"),
            ("HV-5139", "A-5101", "Air cooler bay 1-2 header isolation valve"),
            ("HV-5140", "A-5101", "Air cooler bay 3-4 header isolation valve"),
            ("HV-5141", "E-5102", "Trim cooler process inlet block valve"),
            ("HV-5142", "E-5102", "Trim cooler process outlet block valve"),
            ("HV-5143", "D-5102", "HP separator overhead gas outlet block valve"),
            ("HV-5144", "D-5102", "HP separator hydrocarbon liquid outlet block valve"),
            ("XV-5201", "D-5102", "HP separator sour water boot ESD valve"),
            ("XV-5202", "D-5102", "HP separator depressuring blowdown valve"),
            ("XV-5203", "R-5102", "HP loop emergency depressuring valve A"),
            ("XV-5204", "R-5102", "HP loop emergency depressuring valve B"),
            ("XV-5205", "H-5101", "Charge heater fuel gas trip isolation valve"),
            ("XV-5206", "E-5101C", "Reactor effluent high-pressure isolation valve"),
            ("XV-5207", "A-5101", "Wash water injection shutdown block valve"),
            ("XV-5208", "D-5102", "HP separator liquid letdown ESD valve"),
            ("XV-5209", "D-5102", "HP separator vapor outlet ESD valve"),
        ],
    ),
    (
        "ENV-510-03",
        [
            ("HV-5151", "C-5102", "Amine scrubber sour gas inlet block valve"),
            ("HV-5152", "C-5102", "Lean amine inlet block valve"),
            ("HV-5153", "C-5102", "Rich amine outlet block valve"),
            ("HV-5154", "D-5104", "Recycle gas KO drum inlet block valve"),
            ("HV-5155", "K-5101", "Recycle gas compressor K-5101 suction block valve"),
            ("HV-5156", "K-5101", "Recycle gas compressor K-5101 discharge block valve"),
            ("HV-5157", "K-5101", "K-5101 spillback bypass block valve"),
            ("HV-5158", "K-5101", "K-5101 dry gas seal N2 supply block valve"),
            ("HV-5159", "D-5104", "Recycle gas KO drum liquid drain block valve"),
            ("HV-5160", "C-5102", "Amine scrubber water wash inlet block valve"),
            ("HV-5161", "C-5102", "Amine scrubber flare vent block valve"),
            ("HV-5162", "K-5101", "K-5101 casing vent to flare block valve"),
            ("XV-5221", "C-5102", "Amine scrubber overhead ESD valve"),
            ("XV-5222", "K-5101", "K-5101 suction emergency shutdown valve"),
            ("XV-5223", "K-5101", "K-5101 discharge emergency shutdown valve"),
            ("XV-5224", "K-5101", "K-5101 blowdown to flare ESD valve"),
        ],
    ),
    (
        "ENV-510-04",
        [
            ("HV-5171", "D-5106", "Makeup H2 battery-limit inlet block valve"),
            ("HV-5172", "D-5106", "Makeup gas KO drum drain block valve"),
            ("HV-5173", "K-5102A", "Makeup compressor K-5102A suction block valve"),
            ("HV-5174", "K-5102A", "Makeup compressor K-5102A discharge block valve"),
            ("HV-5175", "K-5102B", "Makeup compressor K-5102B suction block valve"),
            ("HV-5176", "K-5102B", "Makeup compressor K-5102B discharge block valve"),
            ("HV-5177", "K-5102A", "K-5102A interstage cooler vent block valve"),
            ("HV-5178", "K-5102B", "K-5102B interstage cooler vent block valve"),
            ("XV-5231", "D-5106", "Makeup H2 header ESD isolation valve"),
            ("XV-5232", "K-5102A", "K-5102A discharge check/ESD block valve"),
            ("XV-5233", "K-5102B", "K-5102B discharge check/ESD block valve"),
            ("XV-5234", "D-5106", "Makeup gas loop flare blowdown valve"),
        ],
    ),
    (
        "ENV-510-05",
        [
            ("HV-5181", "D-5103", "LP separator feed inlet block valve"),
            ("HV-5182", "D-5103", "LP separator offgas outlet block valve"),
            ("HV-5183", "P-5104A", "Wash water pump P-5104A suction block valve"),
            ("HV-5184", "P-5104A", "Wash water pump P-5104A discharge block valve"),
            ("HV-5185", "P-5104B", "Wash water pump P-5104B suction block valve"),
            ("HV-5186", "P-5104B", "Wash water pump P-5104B discharge block valve"),
            ("HV-5187", "D-5103", "LP separator hydrocarbon outlet block valve"),
            ("HV-5188", "D-5103", "LP separator sour water drain block valve"),
            ("XV-5241", "D-5103", "LP separator offgas to fuel gas ESD valve"),
            ("XV-5242", "D-5103", "LP separator liquid to stripper ESD valve"),
        ],
    ),
    (
        "ENV-510-06",
        [
            ("HV-5191", "C-5101", "Stripper C-5101 feed inlet block valve"),
            ("HV-5192", "C-5101", "Stripper C-5101 stripping steam block valve"),
            ("HV-5193", "E-5103", "Overhead condenser process inlet block valve"),
            ("HV-5194", "D-5105", "Overhead drum offgas outlet block valve"),
            ("HV-5195", "P-5102A", "Reflux pump P-5102A suction block valve"),
            ("HV-5196", "P-5102A", "Reflux pump P-5102A discharge block valve"),
            ("HV-5197", "P-5102B", "Reflux pump P-5102B suction block valve"),
            ("HV-5198", "P-5102B", "Reflux pump P-5102B discharge block valve"),
            ("HV-5199", "P-5103A", "Bottoms pump P-5103A suction block valve"),
            ("HV-5200", "P-5103A", "Bottoms pump P-5103A discharge block valve"),
            ("HV-5201", "P-5103B", "Bottoms pump P-5103B suction block valve"),
            ("HV-5202", "P-5103B", "Bottoms pump P-5103B discharge block valve"),
            ("HV-5203", "E-5104", "Product cooler ULSD inlet block valve"),
            ("HV-5204", "E-5104", "Product cooler ULSD battery-limit outlet block valve"),
            ("HV-5205", "D-5105", "Wild naphtha product outlet block valve"),
            ("HV-5206", "D-5105", "Overhead drum sour water boot block valve"),
            ("XV-5251", "C-5101", "Stripper feed ESD isolation valve"),
            ("XV-5252", "C-5101", "Stripper steam inlet ESD valve"),
            ("XV-5253", "D-5105", "Stripper overhead flare vent ESD valve"),
            ("XV-5254", "P-5103A", "Bottoms pump A suction remote isolation valve"),
            ("XV-5255", "P-5103B", "Bottoms pump B suction remote isolation valve"),
            ("XV-5256", "E-5104", "ULSD product battery-limit ESD valve"),
        ],
    ),
]

CONTROL_VALVE_SPECS: list[tuple[str, str, str]] = [
    ("FV-5111", "H-5101", "Charge heater pass 1 flow control valve"),
    ("FV-5112", "H-5101", "Charge heater pass 2 flow control valve"),
    ("FV-5115", "R-5102", "Main reactor interbed quench flow control valve"),
    ("LV-5121", "D-5101", "Feed surge drum level control valve"),
    ("LV-5131", "D-5102", "HP separator liquid letdown level control valve"),
    ("PV-5121", "D-5102", "HP loop pressure control valve to flare"),
    ("PV-5141", "D-5103", "LP separator offgas pressure control valve"),
    ("FV-5151", "C-5101", "Product stripper reflux flow control valve"),
]

PID002_LINE_SPECS: list[tuple[str, str, int, str, str]] = [
    ('8"-P-5101-15A1', "HC", 8, "E-5101A", "Combined feed inlet to E-5101A"),
    ('6"-G-5102-15A1', "H2", 6, "E-5101A", "Recycle gas to combined feed"),
    ('8"-P-5103-15A1', "HC", 8, "E-5101B", "Feed train E-5101A to E-5101B"),
    ('8"-P-5104-15A1', "HC", 8, "E-5101C", "Feed train E-5101B to E-5101C"),
    ('8"-P-5105-15A1', "HC", 8, "H-5101", "Feed from E-5101C to H-5101 pass 1"),
    ('6"-P-5106-15A1', "HC", 6, "H-5101", "Feed branch to H-5101 pass 2"),
    ('8"-P-5107-15A1', "HC", 8, "R-5101", "Heater outlet to guard reactor R-5101"),
    ('6"-P-5108-15A1', "HC", 6, "H-5101", "Heater pass 2 outlet to transfer header"),
    ('10"-P-5109-15A1', "HC", 10, "R-5102", "Guard reactor R-5101 to main reactor R-5102"),
    ('3"-G-5110-15A1', "H2", 3, "R-5102", "Interbed quench gas to R-5102 nozzle N2"),
    ('10"-P-5111-15A1', "HC", 10, "E-5101C", "Main reactor R-5102 effluent to E-5101C shell"),
    ('10"-P-5112-15A1', "HC", 10, "E-5101B", "Effluent E-5101C shell to E-5101B shell"),
    ('10"-P-5113-15A1', "HC", 10, "E-5101A", "Effluent E-5101B shell to E-5101A shell"),
    ('10"-P-5114-15A1', "HC", 10, "E-5101A", "Effluent from E-5101A shell to A-5101"),
]


def _load_ot_v2_u5a_tags(ot_tags_v2_path: Path = OT_TAGS_V2_PATH) -> dict[str, dict[str, Any]]:
    doc = yaml.safe_load(ot_tags_v2_path.read_text(encoding="utf-8"))
    return {
        str(t["tag_id"]): dict(t)
        for t in doc.get("tags", [])
        if str(t.get("tag_id", "")).startswith("REFA.DHT.")
    }


def _extract_wm3_u5a_wabt_params(wm3_path: Path = WM3_AGING_PATH) -> dict[str, Any]:
    """Read live unit_id='5A' HydroprocessingWABTConfig kwargs from wm3_plantwide_aging.py AST."""
    tree = ast.parse(wm3_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "HydroprocessingWABTConfig":
            kwargs = {kw.arg: ast.literal_eval(kw.value) for kw in node.keywords if kw.arg}
            if kwargs.get("unit_id") == "5A":
                return kwargs
    raise ValueError("Could not find unit_id='5A' HydroprocessingWABTConfig in wm3_plantwide_aging.py")


# Explicit 140 pre-existing Unit 5A instruments imported verbatim from public
# aadehamid/tar-twin-frozen-worklist-demo@600a75cf51c33be71ad3b5b91c8e4bee5a33fa8b
# data/scenario/equipment-master.json (git blob 80362add1403e92e752d30652ba463acecb37452).
# TAR's original jobs/scenario/plant_spec.py (git blob 5dfff7790d6a23741983e8ef1e279712c92b8970)
# generated LT-5302 plus these 139 round-robin transmitters across the 32 major equipment items.
# ADR-0081 Decision 3 preserves all 140 pre-existing TAR instrument tags verbatim (keeping TAR's
# frozen worklist, answer key, and text-to-Cypher queries such as LT-5302 and PT-5110 compatible)
# and adds FI-5101, AI-5102, and AIC-5102 (143 instruments total) plus engineering units on every row.
TAR_EXISTING_140_INSTRUMENTS: tuple[tuple[str, str, str, str, str], ...] = (
    ('LT-5302', 'LT', 'D-5102', '510-PID-003', 'HP separator D-5102 hydrocarbon/water interface level transmitter'),
    ('PT-5101', 'PT', 'FL-5101A', '510-PID-001', 'FL-5101A pressure transmitter'),
    ('TT-5201', 'TT', 'FL-5101B', '510-PID-001', 'FL-5101B temperature transmitter'),
    ('FT-5401', 'FT', 'D-5101', '510-PID-001', 'D-5101 flow transmitter'),
    ('LT-5303', 'LT', 'P-5101A', '510-PID-001', 'P-5101A level transmitter'),
    ('AT-5501', 'AT', 'P-5101B', '510-PID-001', 'P-5101B process analyzer'),
    ('PT-5102', 'PT', 'R-5101', '510-PID-002', 'R-5101 pressure transmitter'),
    ('TT-5202', 'TT', 'R-5102', '510-PID-002', 'R-5102 temperature transmitter'),
    ('FT-5402', 'FT', 'E-5101A', '510-PID-002', 'E-5101A flow transmitter'),
    ('LT-5304', 'LT', 'E-5101B', '510-PID-002', 'E-5101B level transmitter'),
    ('AT-5502', 'AT', 'E-5101C', '510-PID-002', 'E-5101C process analyzer'),
    ('PT-5103', 'PT', 'E-5102', '510-PID-003', 'E-5102 pressure transmitter'),
    ('TT-5203', 'TT', 'E-5104', '510-PID-005', 'E-5104 temperature transmitter'),
    ('FT-5403', 'FT', 'H-5101', '510-PID-002', 'H-5101 flow transmitter'),
    ('LT-5305', 'LT', 'A-5101', '510-PID-003', 'A-5101 level transmitter'),
    ('AT-5503', 'AT', 'D-5102', '510-PID-003', 'D-5102 process analyzer'),
    ('PT-5104', 'PT', 'D-5103', '510-PID-003', 'D-5103 pressure transmitter'),
    ('TT-5204', 'TT', 'P-5104A', '510-PID-003', 'P-5104A temperature transmitter'),
    ('FT-5404', 'FT', 'P-5104B', '510-PID-003', 'P-5104B flow transmitter'),
    ('LT-5306', 'LT', 'D-5104', '510-PID-004', 'D-5104 level transmitter'),
    ('AT-5504', 'AT', 'C-5102', '510-PID-004', 'C-5102 process analyzer'),
    ('PT-5105', 'PT', 'K-5101', '510-PID-004', 'K-5101 pressure transmitter'),
    ('TT-5205', 'TT', 'KT-5101', '510-PID-004', 'KT-5101 temperature transmitter'),
    ('FT-5405', 'FT', 'D-5106', '510-PID-004', 'D-5106 flow transmitter'),
    ('LT-5307', 'LT', 'K-5102A', '510-PID-004', 'K-5102A level transmitter'),
    ('AT-5505', 'AT', 'K-5102B', '510-PID-004', 'K-5102B process analyzer'),
    ('PT-5106', 'PT', 'C-5101', '510-PID-005', 'C-5101 pressure transmitter'),
    ('TT-5206', 'TT', 'E-5103', '510-PID-005', 'E-5103 temperature transmitter'),
    ('FT-5406', 'FT', 'D-5105', '510-PID-005', 'D-5105 flow transmitter'),
    ('LT-5308', 'LT', 'P-5102A', '510-PID-005', 'P-5102A level transmitter'),
    ('AT-5506', 'AT', 'P-5102B', '510-PID-005', 'P-5102B process analyzer'),
    ('PT-5107', 'PT', 'P-5103A', '510-PID-005', 'P-5103A pressure transmitter'),
    ('TT-5207', 'TT', 'P-5103B', '510-PID-005', 'P-5103B temperature transmitter'),
    ('FT-5407', 'FT', 'FL-5101A', '510-PID-001', 'FL-5101A flow transmitter'),
    ('LT-5309', 'LT', 'FL-5101B', '510-PID-001', 'FL-5101B level transmitter'),
    ('AT-5507', 'AT', 'D-5101', '510-PID-001', 'D-5101 process analyzer'),
    ('PT-5108', 'PT', 'P-5101A', '510-PID-001', 'P-5101A pressure transmitter'),
    ('TT-5208', 'TT', 'P-5101B', '510-PID-001', 'P-5101B temperature transmitter'),
    ('FT-5408', 'FT', 'R-5101', '510-PID-002', 'R-5101 flow transmitter'),
    ('LT-5310', 'LT', 'R-5102', '510-PID-002', 'R-5102 level transmitter'),
    ('AT-5508', 'AT', 'E-5101A', '510-PID-002', 'E-5101A process analyzer'),
    ('PT-5109', 'PT', 'E-5101B', '510-PID-002', 'E-5101B pressure transmitter'),
    ('TT-5209', 'TT', 'E-5101C', '510-PID-002', 'E-5101C temperature transmitter'),
    ('FT-5409', 'FT', 'E-5102', '510-PID-003', 'E-5102 flow transmitter'),
    ('LT-5311', 'LT', 'E-5104', '510-PID-005', 'E-5104 level transmitter'),
    ('AT-5509', 'AT', 'H-5101', '510-PID-002', 'H-5101 process analyzer'),
    ('PT-5110', 'PT', 'A-5101', '510-PID-003', 'A-5101 pressure transmitter'),
    ('TT-5210', 'TT', 'D-5102', '510-PID-003', 'D-5102 temperature transmitter'),
    ('FT-5410', 'FT', 'D-5103', '510-PID-003', 'D-5103 flow transmitter'),
    ('LT-5312', 'LT', 'P-5104A', '510-PID-003', 'P-5104A level transmitter'),
    ('AT-5510', 'AT', 'P-5104B', '510-PID-003', 'P-5104B process analyzer'),
    ('PT-5111', 'PT', 'D-5104', '510-PID-004', 'D-5104 pressure transmitter'),
    ('TT-5211', 'TT', 'C-5102', '510-PID-004', 'C-5102 temperature transmitter'),
    ('FT-5411', 'FT', 'K-5101', '510-PID-004', 'K-5101 flow transmitter'),
    ('LT-5313', 'LT', 'KT-5101', '510-PID-004', 'KT-5101 level transmitter'),
    ('AT-5511', 'AT', 'D-5106', '510-PID-004', 'D-5106 process analyzer'),
    ('PT-5112', 'PT', 'K-5102A', '510-PID-004', 'K-5102A pressure transmitter'),
    ('TT-5212', 'TT', 'K-5102B', '510-PID-004', 'K-5102B temperature transmitter'),
    ('FT-5412', 'FT', 'C-5101', '510-PID-005', 'C-5101 flow transmitter'),
    ('LT-5314', 'LT', 'E-5103', '510-PID-005', 'E-5103 level transmitter'),
    ('AT-5512', 'AT', 'D-5105', '510-PID-005', 'D-5105 process analyzer'),
    ('PT-5113', 'PT', 'P-5102A', '510-PID-005', 'P-5102A pressure transmitter'),
    ('TT-5213', 'TT', 'P-5102B', '510-PID-005', 'P-5102B temperature transmitter'),
    ('FT-5413', 'FT', 'P-5103A', '510-PID-005', 'P-5103A flow transmitter'),
    ('LT-5315', 'LT', 'P-5103B', '510-PID-005', 'P-5103B level transmitter'),
    ('AT-5513', 'AT', 'FL-5101A', '510-PID-001', 'FL-5101A process analyzer'),
    ('PT-5114', 'PT', 'FL-5101B', '510-PID-001', 'FL-5101B pressure transmitter'),
    ('TT-5214', 'TT', 'D-5101', '510-PID-001', 'D-5101 temperature transmitter'),
    ('FT-5414', 'FT', 'P-5101A', '510-PID-001', 'P-5101A flow transmitter'),
    ('LT-5316', 'LT', 'P-5101B', '510-PID-001', 'P-5101B level transmitter'),
    ('AT-5514', 'AT', 'R-5101', '510-PID-002', 'R-5101 process analyzer'),
    ('PT-5115', 'PT', 'R-5102', '510-PID-002', 'R-5102 pressure transmitter'),
    ('TT-5215', 'TT', 'E-5101A', '510-PID-002', 'E-5101A temperature transmitter'),
    ('FT-5415', 'FT', 'E-5101B', '510-PID-002', 'E-5101B flow transmitter'),
    ('LT-5317', 'LT', 'E-5101C', '510-PID-002', 'E-5101C level transmitter'),
    ('AT-5515', 'AT', 'E-5102', '510-PID-003', 'E-5102 process analyzer'),
    ('PT-5116', 'PT', 'E-5104', '510-PID-005', 'E-5104 pressure transmitter'),
    ('TT-5216', 'TT', 'H-5101', '510-PID-002', 'H-5101 temperature transmitter'),
    ('FT-5416', 'FT', 'A-5101', '510-PID-003', 'A-5101 flow transmitter'),
    ('LT-5318', 'LT', 'D-5102', '510-PID-003', 'D-5102 level transmitter'),
    ('AT-5516', 'AT', 'D-5103', '510-PID-003', 'D-5103 process analyzer'),
    ('PT-5117', 'PT', 'P-5104A', '510-PID-003', 'P-5104A pressure transmitter'),
    ('TT-5217', 'TT', 'P-5104B', '510-PID-003', 'P-5104B temperature transmitter'),
    ('FT-5417', 'FT', 'D-5104', '510-PID-004', 'D-5104 flow transmitter'),
    ('LT-5319', 'LT', 'C-5102', '510-PID-004', 'C-5102 level transmitter'),
    ('AT-5517', 'AT', 'K-5101', '510-PID-004', 'K-5101 process analyzer'),
    ('PT-5118', 'PT', 'KT-5101', '510-PID-004', 'KT-5101 pressure transmitter'),
    ('TT-5218', 'TT', 'D-5106', '510-PID-004', 'D-5106 temperature transmitter'),
    ('FT-5418', 'FT', 'K-5102A', '510-PID-004', 'K-5102A flow transmitter'),
    ('LT-5320', 'LT', 'K-5102B', '510-PID-004', 'K-5102B level transmitter'),
    ('AT-5518', 'AT', 'C-5101', '510-PID-005', 'C-5101 process analyzer'),
    ('PT-5119', 'PT', 'E-5103', '510-PID-005', 'E-5103 pressure transmitter'),
    ('TT-5219', 'TT', 'D-5105', '510-PID-005', 'D-5105 temperature transmitter'),
    ('FT-5419', 'FT', 'P-5102A', '510-PID-005', 'P-5102A flow transmitter'),
    ('LT-5321', 'LT', 'P-5102B', '510-PID-005', 'P-5102B level transmitter'),
    ('AT-5519', 'AT', 'P-5103A', '510-PID-005', 'P-5103A process analyzer'),
    ('PT-5120', 'PT', 'P-5103B', '510-PID-005', 'P-5103B pressure transmitter'),
    ('TT-5220', 'TT', 'FL-5101A', '510-PID-001', 'FL-5101A temperature transmitter'),
    ('FT-5420', 'FT', 'FL-5101B', '510-PID-001', 'FL-5101B flow transmitter'),
    ('LT-5322', 'LT', 'D-5101', '510-PID-001', 'D-5101 level transmitter'),
    ('AT-5520', 'AT', 'P-5101A', '510-PID-001', 'P-5101A process analyzer'),
    ('PT-5121', 'PT', 'P-5101B', '510-PID-001', 'P-5101B pressure transmitter'),
    ('TT-5221', 'TT', 'R-5101', '510-PID-002', 'R-5101 temperature transmitter'),
    ('FT-5421', 'FT', 'R-5102', '510-PID-002', 'R-5102 flow transmitter'),
    ('LT-5323', 'LT', 'E-5101A', '510-PID-002', 'E-5101A level transmitter'),
    ('AT-5521', 'AT', 'E-5101B', '510-PID-002', 'E-5101B process analyzer'),
    ('PT-5122', 'PT', 'E-5101C', '510-PID-002', 'E-5101C pressure transmitter'),
    ('TT-5222', 'TT', 'E-5102', '510-PID-003', 'E-5102 temperature transmitter'),
    ('FT-5422', 'FT', 'E-5104', '510-PID-005', 'E-5104 flow transmitter'),
    ('LT-5324', 'LT', 'H-5101', '510-PID-002', 'H-5101 level transmitter'),
    ('AT-5522', 'AT', 'A-5101', '510-PID-003', 'A-5101 process analyzer'),
    ('PT-5123', 'PT', 'D-5102', '510-PID-003', 'D-5102 pressure transmitter'),
    ('TT-5223', 'TT', 'D-5103', '510-PID-003', 'D-5103 temperature transmitter'),
    ('FT-5423', 'FT', 'P-5104A', '510-PID-003', 'P-5104A flow transmitter'),
    ('LT-5325', 'LT', 'P-5104B', '510-PID-003', 'P-5104B level transmitter'),
    ('AT-5523', 'AT', 'D-5104', '510-PID-004', 'D-5104 process analyzer'),
    ('PT-5124', 'PT', 'C-5102', '510-PID-004', 'C-5102 pressure transmitter'),
    ('TT-5224', 'TT', 'K-5101', '510-PID-004', 'K-5101 temperature transmitter'),
    ('FT-5424', 'FT', 'KT-5101', '510-PID-004', 'KT-5101 flow transmitter'),
    ('LT-5326', 'LT', 'D-5106', '510-PID-004', 'D-5106 level transmitter'),
    ('AT-5524', 'AT', 'K-5102A', '510-PID-004', 'K-5102A process analyzer'),
    ('PT-5125', 'PT', 'K-5102B', '510-PID-004', 'K-5102B pressure transmitter'),
    ('TT-5225', 'TT', 'C-5101', '510-PID-005', 'C-5101 temperature transmitter'),
    ('FT-5425', 'FT', 'E-5103', '510-PID-005', 'E-5103 flow transmitter'),
    ('LT-5327', 'LT', 'D-5105', '510-PID-005', 'D-5105 level transmitter'),
    ('AT-5525', 'AT', 'P-5102A', '510-PID-005', 'P-5102A process analyzer'),
    ('PT-5126', 'PT', 'P-5102B', '510-PID-005', 'P-5102B pressure transmitter'),
    ('TT-5226', 'TT', 'P-5103A', '510-PID-005', 'P-5103A temperature transmitter'),
    ('FT-5426', 'FT', 'P-5103B', '510-PID-005', 'P-5103B flow transmitter'),
    ('LT-5328', 'LT', 'FL-5101A', '510-PID-001', 'FL-5101A level transmitter'),
    ('AT-5526', 'AT', 'FL-5101B', '510-PID-001', 'FL-5101B process analyzer'),
    ('PT-5127', 'PT', 'D-5101', '510-PID-001', 'D-5101 pressure transmitter'),
    ('TT-5227', 'TT', 'P-5101A', '510-PID-001', 'P-5101A temperature transmitter'),
    ('FT-5427', 'FT', 'P-5101B', '510-PID-001', 'P-5101B flow transmitter'),
    ('LT-5329', 'LT', 'R-5101', '510-PID-002', 'R-5101 level transmitter'),
    ('AT-5527', 'AT', 'R-5102', '510-PID-002', 'R-5102 process analyzer'),
    ('PT-5128', 'PT', 'E-5101A', '510-PID-002', 'E-5101A pressure transmitter'),
    ('TT-5228', 'TT', 'E-5101B', '510-PID-002', 'E-5101B temperature transmitter'),
    ('FT-5428', 'FT', 'E-5101C', '510-PID-002', 'E-5101C flow transmitter'),
    ('LT-5330', 'LT', 'E-5102', '510-PID-003', 'E-5102 level transmitter'),
)

# All 63 DEXPI XML PipingNetworkSystem line numbers across 510-PID-001..005 plus the 7 off-sheet
# TAR work-request inspection/clamp circuits referenced in public
# aadehamid/tar-twin-frozen-worklist-demo@600a75cf51c33be71ad3b5b91c8e4bee5a33fa8b
# data/scenario/work-requests.json (git blob 93c61da6fbe309ba70eca68b79a926919c33cc0b) and
# data/scenario/answer-key.json (git blob 8c12b99e769bee95508711d226e66c86c0215724):
#   510-P-0412 -> WR-5A-0157 (2025 lookback clamp TR-510-01 permanent spool replacement)
#   510-P-0401..510-P-0406 -> WR-5A-0174..WR-5A-0179 (UT thickness survey and CUI strip #16..#21)
# Those 7 off-sheet isometric/CUI inspection circuits are preserved alongside the 63 DEXPI XML
# PipingNetworkSystem chains (510-PID-001.xml..005.xml remain locked at 63 systems / 78 segments
# per ADR-0081 Decision 3) = 70 explicit piping segments total.
UNIT5A_PIPING_SEGMENT_SPECS: tuple[tuple[str, str, str, int, str, str, str], ...] = (
    ('510-P-0412', 'HC', '15A1', 10, 'E-5101C', '510-PID-002', 'Reactor effluent high-temperature transfer line near E-5101C (TAR WR-5A-0157 clamp TR-510-01)'),
    ('510-P-0401', 'HC', '3A1', 6, 'FL-5101A', '510-PID-001', 'Feed filter FL-5101A piping CUI/UT inspection circuit (TAR WR-5A-0174)'),
    ('510-P-0402', 'HC', '3A1', 6, 'FL-5101B', '510-PID-001', 'Feed filter FL-5101B piping CUI/UT inspection circuit (TAR WR-5A-0175)'),
    ('510-P-0403', 'HC', '3A1', 6, 'D-5101', '510-PID-001', 'Feed surge drum D-5101 piping CUI/UT inspection circuit (TAR WR-5A-0176)'),
    ('510-P-0404', 'HC', '15A1', 8, 'P-5101A', '510-PID-001', 'Charge pump P-5101A discharge piping CUI/UT inspection circuit (TAR WR-5A-0177)'),
    ('510-P-0405', 'HC', '15A1', 8, 'P-5101B', '510-PID-001', 'Charge pump P-5101B discharge piping CUI/UT inspection circuit (TAR WR-5A-0178)'),
    ('510-P-0406', 'HC', '15A1', 8, 'R-5101', '510-PID-002', 'Guard reactor R-5101 inlet piping CUI/UT inspection circuit (TAR WR-5A-0179)'),
    ('8"-P-1001-3A1', 'HC', '3A1', 8, 'FL-5101A', '510-PID-001', '510-PID-001 process line 8"-P-1001-3A1 (L101) at FL-5101A'),
    ('8"-P-1002-3A1', 'HC', '3A1', 8, 'FL-5101A', '510-PID-001', '510-PID-001 process line 8"-P-1002-3A1 (L102) at FL-5101A'),
    ('8"-P-1003-3A1', 'HC', '3A1', 8, 'FL-5101B', '510-PID-001', '510-PID-001 process line 8"-P-1003-3A1 (L103) at FL-5101B'),
    ('8"-P-1004-3A1', 'HC', '3A1', 8, 'FL-5101B', '510-PID-001', '510-PID-001 process line 8"-P-1004-3A1 (L104) at FL-5101B'),
    ('8"-P-1005-3A1', 'HC', '3A1', 8, 'D-5101', '510-PID-001', '510-PID-001 process line 8"-P-1005-3A1 (L105) at D-5101'),
    ('8"-P-1007-3A1', 'HC', '3A1', 8, 'P-5101B', '510-PID-001', '510-PID-001 process line 8"-P-1007-3A1 (L107) at P-5101B'),
    ('8"-P-1006-15A1', 'HC', '15A1', 8, 'P-5101A', '510-PID-001', '510-PID-001 process line 8"-P-1006-15A1 (L106) at P-5101A'),
    ('8"-P-1008-15A1', 'HC', '15A1', 8, 'P-5101B', '510-PID-001', '510-PID-001 process line 8"-P-1008-15A1 (L108) at P-5101B'),
    ('8"-P-5101-15A1', 'HC', '15A1', 8, 'E-5101A', '510-PID-002', 'Combined feed inlet to E-5101A'),
    ('6"-G-5102-15A1', 'H2', '15A1', 6, 'E-5101A', '510-PID-002', 'Recycle gas to combined feed'),
    ('8"-P-5103-15A1', 'HC', '15A1', 8, 'E-5101B', '510-PID-002', 'Feed train E-5101A to E-5101B'),
    ('8"-P-5104-15A1', 'HC', '15A1', 8, 'E-5101C', '510-PID-002', 'Feed train E-5101B to E-5101C'),
    ('8"-P-5105-15A1', 'HC', '15A1', 8, 'H-5101', '510-PID-002', 'Feed from E-5101C to H-5101 pass 1'),
    ('6"-P-5106-15A1', 'HC', '15A1', 6, 'H-5101', '510-PID-002', 'Feed branch to H-5101 pass 2'),
    ('8"-P-5107-15A1', 'HC', '15A1', 8, 'R-5101', '510-PID-002', 'Heater outlet to guard reactor R-5101'),
    ('6"-P-5108-15A1', 'HC', '15A1', 6, 'H-5101', '510-PID-002', 'Heater pass 2 outlet to transfer header'),
    ('10"-P-5109-15A1', 'HC', '15A1', 10, 'R-5102', '510-PID-002', 'Guard reactor R-5101 to main reactor R-5102'),
    ('3"-G-5110-15A1', 'H2', '15A1', 3, 'R-5102', '510-PID-002', 'Interbed quench gas to R-5102 nozzle N2'),
    ('10"-P-5111-15A1', 'HC', '15A1', 10, 'E-5101C', '510-PID-002', 'Main reactor R-5102 effluent to E-5101C shell'),
    ('10"-P-5112-15A1', 'HC', '15A1', 10, 'E-5101B', '510-PID-002', 'Effluent E-5101C shell to E-5101B shell'),
    ('10"-P-5113-15A1', 'HC', '15A1', 10, 'E-5101A', '510-PID-002', 'Effluent E-5101B shell to E-5101A shell'),
    ('10"-P-5114-15A1', 'HC', '15A1', 10, 'E-5101A', '510-PID-002', 'Effluent from E-5101A shell to A-5101'),
    ('10"-P-3001-15A1', 'HC', '15A1', 10, 'A-5101', '510-PID-003', '510-PID-003 process line 10"-P-3001-15A1 (L301) at A-5101'),
    ('10"-P-3002-15A1', 'HC', '15A1', 10, 'A-5101', '510-PID-003', '510-PID-003 process line 10"-P-3002-15A1 (L302) at A-5101'),
    ('10"-P-3003-15A1', 'HC', '15A1', 10, 'E-5102', '510-PID-003', '510-PID-003 process line 10"-P-3003-15A1 (L303) at E-5102'),
    ('6"-W-3011-1A1', 'CW', '1A1', 6, 'E-5102', '510-PID-003', '510-PID-003 process line 6"-W-3011-1A1 (L311) at E-5102'),
    ('6"-W-3012-1A1', 'CW', '1A1', 6, 'E-5102', '510-PID-003', '510-PID-003 process line 6"-W-3012-1A1 (L312) at E-5102'),
    ('8"-G-3004-15A1', 'H2', '15A1', 8, 'D-5102', '510-PID-003', '510-PID-003 process line 8"-G-3004-15A1 (L304) at D-5102'),
    ('8"-P-3005-3A1', 'HC', '3A1', 8, 'D-5102', '510-PID-003', '510-PID-003 process line 8"-P-3005-3A1 (L305) at D-5102'),
    ('8"-P-3006-3A1', 'HC', '3A1', 8, 'D-5103', '510-PID-003', '510-PID-003 process line 8"-P-3006-3A1 (L306) at D-5103'),
    ('3"-W-3007-15A1', 'WW', '15A1', 3, 'P-5104A', '510-PID-003', '510-PID-003 process line 3"-W-3007-15A1 (L307) at P-5104A'),
    ('3"-W-3009-15A1', 'WW', '15A1', 3, 'P-5104B', '510-PID-003', '510-PID-003 process line 3"-W-3009-15A1 (L309) at P-5104B'),
    ('3"-W-3008-15A1', 'WW', '15A1', 3, 'P-5104A', '510-PID-003', '510-PID-003 process line 3"-W-3008-15A1 (L308) at P-5104A'),
    ('3"-W-3010-15A1', 'WW', '15A1', 3, 'P-5104B', '510-PID-003', '510-PID-003 process line 3"-W-3010-15A1 (L310) at P-5104B'),
    ('8"-G-4001-15A1', 'H2', '15A1', 8, 'C-5102', '510-PID-004', '510-PID-004 process line 8"-G-4001-15A1 (L401) at C-5102'),
    ('8"-G-4002-15A1', 'H2', '15A1', 8, 'C-5102', '510-PID-004', '510-PID-004 process line 8"-G-4002-15A1 (L402) at C-5102'),
    ('8"-G-4003-15A1', 'H2', '15A1', 8, 'D-5104', '510-PID-004', '510-PID-004 process line 8"-G-4003-15A1 (L403) at D-5104'),
    ('8"-G-4004-15A1', 'H2', '15A1', 8, 'K-5101', '510-PID-004', '510-PID-004 process line 8"-G-4004-15A1 (L404) at K-5101'),
    ('3"-G-4012-15A1', 'H2', '15A1', 3, 'D-5104', '510-PID-004', '510-PID-004 process line 3"-G-4012-15A1 (L412) at D-5104'),
    ('6"-S-4005-6A1', 'STM', '6A1', 6, 'KT-5101', '510-PID-004', '510-PID-004 process line 6"-S-4005-6A1 (L405) at KT-5101'),
    ('8"-S-4006-3A1', 'STM', '3A1', 8, 'KT-5101', '510-PID-004', '510-PID-004 process line 8"-S-4006-3A1 (L406) at KT-5101'),
    ('6"-G-4007-6A1', 'H2', '6A1', 6, 'D-5106', '510-PID-004', '510-PID-004 process line 6"-G-4007-6A1 (L407) at D-5106'),
    ('6"-G-4008-6A1', 'H2', '6A1', 6, 'D-5106', '510-PID-004', '510-PID-004 process line 6"-G-4008-6A1 (L408) at D-5106'),
    ('6"-G-4010-6A1', 'H2', '6A1', 6, 'K-5102B', '510-PID-004', '510-PID-004 process line 6"-G-4010-6A1 (L410) at K-5102B'),
    ('4"-G-4009-15A1', 'H2', '15A1', 4, 'K-5102A', '510-PID-004', '510-PID-004 process line 4"-G-4009-15A1 (L409) at K-5102A'),
    ('4"-G-4011-15A1', 'H2', '15A1', 4, 'K-5102B', '510-PID-004', '510-PID-004 process line 4"-G-4011-15A1 (L411) at K-5102B'),
    ('8"-P-5001-3A1', 'HC', '3A1', 8, 'C-5101', '510-PID-005', '510-PID-005 process line 8"-P-5001-3A1 (L501) at C-5101'),
    ('8"-P-5002-3A1', 'HC', '3A1', 8, 'C-5101', '510-PID-005', '510-PID-005 process line 8"-P-5002-3A1 (L502) at C-5101'),
    ('8"-P-5003-3A1', 'HC', '3A1', 8, 'E-5103', '510-PID-005', '510-PID-005 process line 8"-P-5003-3A1 (L503) at E-5103'),
    ('6"-P-5004-3A1', 'HC', '3A1', 6, 'D-5105', '510-PID-005', '510-PID-005 process line 6"-P-5004-3A1 (L504) at D-5105'),
    ('6"-W-5015-1A1', 'CW', '1A1', 6, 'E-5103', '510-PID-005', '510-PID-005 process line 6"-W-5015-1A1 (L515) at E-5103'),
    ('6"-W-5016-1A1', 'CW', '1A1', 6, 'E-5103', '510-PID-005', '510-PID-005 process line 6"-W-5016-1A1 (L516) at E-5103'),
    ('4"-P-5005-3A1', 'HC', '3A1', 4, 'D-5105', '510-PID-005', '510-PID-005 process line 4"-P-5005-3A1 (L505) at D-5105'),
    ('4"-P-5013-3A1', 'HC', '3A1', 4, 'P-5102B', '510-PID-005', '510-PID-005 process line 4"-P-5013-3A1 (L513) at P-5102B'),
    ('4"-P-5006-3A1', 'HC', '3A1', 4, 'P-5102A', '510-PID-005', '510-PID-005 process line 4"-P-5006-3A1 (L506) at P-5102A'),
    ('4"-P-5014-3A1', 'HC', '3A1', 4, 'P-5102B', '510-PID-005', '510-PID-005 process line 4"-P-5014-3A1 (L514) at P-5102B'),
    ('8"-P-5008-3A1', 'HC', '3A1', 8, 'C-5101', '510-PID-005', '510-PID-005 process line 8"-P-5008-3A1 (L508) at C-5101'),
    ('8"-P-5010-3A1', 'HC', '3A1', 8, 'P-5103B', '510-PID-005', '510-PID-005 process line 8"-P-5010-3A1 (L510) at P-5103B'),
    ('8"-P-5009-3A1', 'HC', '3A1', 8, 'P-5103A', '510-PID-005', '510-PID-005 process line 8"-P-5009-3A1 (L509) at P-5103A'),
    ('8"-P-5011-3A1', 'HC', '3A1', 8, 'P-5103B', '510-PID-005', '510-PID-005 process line 8"-P-5011-3A1 (L511) at P-5103B'),
    ('8"-P-5012-3A1', 'HC', '3A1', 8, 'E-5104', '510-PID-005', '510-PID-005 process line 8"-P-5012-3A1 (L512) at E-5104'),
    ('6"-W-5017-1A1', 'CW', '1A1', 6, 'E-5104', '510-PID-005', '510-PID-005 process line 6"-W-5017-1A1 (L517) at E-5104'),
    ('6"-W-5018-1A1', 'CW', '1A1', 6, 'E-5104', '510-PID-005', '510-PID-005 process line 6"-W-5018-1A1 (L518) at E-5104'),
)


def build_unit5a_equipment_master(
    *,
    ot_tags_v2_path: Path = OT_TAGS_V2_PATH,
) -> dict[str, Any]:
    """Build canonical Unit 5A equipment-master.json (32 major, 30 PSVs, 120 valves, 143 instruments, 64 piping)."""
    u5a_ot = _load_ot_v2_u5a_tags(ot_tags_v2_path)
    required_ot = {
        "REFA.DHT.FI_5101.PV",
        "REFA.DHT.AI_5102.PV",
        "REFA.DHT.AIC_5102.SP",
        "REFA.DHT.AIC_5102.OP",
    }
    missing_ot = sorted(required_ot - set(u5a_ot))
    if missing_ot:
        raise ValueError(f"Missing required Unit 5A OT tags in {ot_tags_v2_path}: {missing_ot}")

    major_equipment: list[dict[str, Any]] = []
    for tag, desc, cls, area, sheet, p_op, p_des, t_op, t_des, sbv, dbv in MAJOR_SPECS:
        major_equipment.append(
            {
                "tag": tag,
                "description": desc,
                "equipment_class": cls,
                "shacl_class": SHACL_CLASS_MAP[cls],
                "area": area,
                "sheet": sheet,
                "functional_location": f"REFA-U5A-{area}-{tag}",
                "operating_pressure_barg": p_op,
                "design_pressure_barg": p_des,
                "operating_temp_c": t_op,
                "design_temp_c": t_des,
                "suction_block_valve": sbv,
                "discharge_block_valve": dbv,
            }
        )
    major_by_tag = {e["tag"]: e for e in major_equipment}

    psvs: list[dict[str, Any]] = []
    for ptag, eq_tag, orifice, note in PSV_TARGETS:
        eq = major_by_tag[eq_tag]
        p_set = round(
            min(
                eq["design_pressure_barg"],
                max(eq["operating_pressure_barg"] * 1.06, eq["design_pressure_barg"] * 0.96),
            ),
            1,
        )
        psvs.append(
            {
                "tag": ptag,
                "description": note,
                "protects_tag": eq_tag,
                "area": eq["area"],
                "sheet": eq["sheet"],
                "functional_location": f"REFA-U5A-{eq['area']}-{ptag}",
                "set_pressure_barg": p_set,
                "orifice_letter": orifice,
                "side_note": note,
            }
        )

    valves: list[dict[str, Any]] = []
    for _env_id, bv_list in ENVELOPE_BLOCK_VALVE_SPECS:
        for vtag, parent_tag, desc in bv_list:
            eq = major_by_tag[parent_tag]
            valves.append(
                {
                    "tag": vtag,
                    "description": desc,
                    "valve_type": "gate" if vtag.startswith("HV-") else "ball",
                    "role": "block",
                    "area": eq["area"],
                    "sheet": eq["sheet"],
                    "parent_equipment": parent_tag,
                    "functional_location": f"REFA-U5A-{eq['area']}-{vtag}",
                }
            )
    for vtag, parent_tag, desc in CONTROL_VALVE_SPECS:
        eq = major_by_tag[parent_tag]
        valves.append(
            {
                "tag": vtag,
                "description": desc,
                "valve_type": "globe",
                "role": "control",
                "area": eq["area"],
                "sheet": eq["sheet"],
                "parent_equipment": parent_tag,
                "functional_location": f"REFA-U5A-{eq['area']}-{vtag}",
            }
        )

    # Preserve all 140 existing TAR instrument tags explicitly (zero length padding), adding unit and parent_tag
    instruments: list[dict[str, Any]] = []
    for tag, itype, measures_tag, sheet, desc in TAR_EXISTING_140_INSTRUMENTS:
        eq = major_by_tag[measures_tag]
        if eq["sheet"] != sheet:
            raise ValueError(f"Instrument {tag!r} sheet {sheet!r} != parent {measures_tag!r} sheet {eq['sheet']!r}")
        instruments.append(
            {
                "tag": tag,
                "description": desc,
                "instrument_type": itype,
                "unit": INSTRUMENT_UNIT_BY_TYPE[itype],
                "range": list(INSTRUMENT_DEFAULT_RANGE_BY_TYPE[itype]),
                "measures_tag": measures_tag,
                "parent_tag": measures_tag,
                "area": eq["area"],
                "sheet": sheet,
                "functional_location": f"REFA-U5A-{eq['area']}-{tag}",
                "ot_tags": [],
            }
        )

    # Add the 3 PPC OT-backed instruments (FI-5101, AI-5102, AIC-5102) bringing total to 143
    fi_meta = u5a_ot["REFA.DHT.FI_5101.PV"]
    ai_meta = u5a_ot["REFA.DHT.AI_5102.PV"]
    aic_op_meta = u5a_ot["REFA.DHT.AIC_5102.OP"]
    ot_backed_specs = [
        (
            "FI-5101",
            "Unit 5A makeup hydrogen feed flow indicator (REFA.DHT.FI_5101.PV)",
            "FI",
            str(fi_meta["native_unit"]),
            [float(x) for x in fi_meta["eu_range"]],
            "D-5106",
            ["REFA.DHT.FI_5101.PV"],
        ),
        (
            "AI-5102",
            "Unit 5A ULSD product sulfur analyzer indicator (REFA.DHT.AI_5102.PV)",
            "AI",
            str(ai_meta["native_unit"]),
            [float(x) for x in ai_meta["eu_range"]],
            "E-5104",
            ["REFA.DHT.AI_5102.PV"],
        ),
        (
            "AIC-5102",
            "Unit 5A ULSD product sulfur analyzer controller (REFA.DHT.AIC_5102.SP [ppmw] / .OP [pct])",
            "AIC",
            str(aic_op_meta["native_unit"]),
            [float(x) for x in aic_op_meta["eu_range"]],
            "E-5104",
            ["REFA.DHT.AIC_5102.SP", "REFA.DHT.AIC_5102.OP"],
        ),
    ]
    for tag, desc, itype, unit, eu_range, parent_tag, ot_tags in ot_backed_specs:
        eq = major_by_tag[parent_tag]
        if unit != INSTRUMENT_UNIT_BY_TYPE[itype]:
            raise ValueError(f"OT unit mismatch for {tag}: {unit!r} != {INSTRUMENT_UNIT_BY_TYPE[itype]!r}")
        instruments.append(
            {
                "tag": tag,
                "description": desc,
                "instrument_type": itype,
                "unit": unit,
                "range": eu_range,
                "measures_tag": parent_tag,
                "parent_tag": parent_tag,
                "area": eq["area"],
                "sheet": eq["sheet"],
                "functional_location": f"REFA-U5A-{eq['area']}-{tag}",
                "ot_tags": ot_tags,
            }
        )

    # Explicit unified piping inventory: all 63 DEXPI XML PipingNetworkSystem lines across
    # 510-PID-001..005 plus the 7 TAR work-request inspection/clamp lines (zero length padding).
    piping_segments: list[dict[str, Any]] = []
    for lno, fluid, pclass, sz, parent, sheet, desc in UNIT5A_PIPING_SEGMENT_SPECS:
        eq = major_by_tag[parent]
        piping_segments.append(
            {
                "line_number": lno,
                "description": desc,
                "fluid_code": fluid,
                "piping_class": pclass,
                "size_in": sz,
                "area": eq["area"],
                "sheet": sheet,
                "parent_equipment": parent,
            }
        )

    inactive = [
        {
            "tag": "E-4101B",
            "unit": "4A",
            "status": "other_unit",
            "description": "Unit 4A FCC slurry feed/effluent exchanger B (neighboring Pearland Refinery A unit)",
            "intended_unit5a_tag": "E-5101B",
        },
        {
            "tag": "K-201",
            "unit": "4B",
            "status": "other_unit",
            "description": "Unit 4B Hydrocracker recycle gas compressor (neighboring Pearland Refinery A unit)",
            "intended_unit5a_tag": "K-5101",
        },
        {
            "tag": "P-5301A",
            "unit": "5C",
            "status": "other_unit",
            "description": "Unit 5C Catalytic Reformer charge pump A (neighboring Pearland Refinery A unit)",
            "intended_unit5a_tag": "P-5101A",
        },
        {
            "tag": "PSV-5099",
            "unit": "5A",
            "status": "retired",
            "description": "Retired legacy relief valve on D-5102 (replaced by PSV-5104)",
            "intended_unit5a_tag": "PSV-5104",
        },
        {
            "tag": "E-5099",
            "unit": "5A",
            "status": "retired",
            "description": "Retired legacy product cooler (replaced by E-5104)",
            "intended_unit5a_tag": "E-5104",
        },
    ]

    return {
        "unit": "Unit 5A Diesel Hydrotreater",
        "unit_id": "5A",
        "facility_id": "SITE-REF-A",
        "site": "Pearland Refinery A (SITE-REF-A, synthetic)",
        "provenance": "SYNTHETIC",
        "major_equipment": major_equipment,
        "psvs": psvs,
        "valves": valves,
        "instruments": instruments,
        "piping_segments": piping_segments,
        "inactive_or_external_tags": inactive,
    }


def build_unit5a_battery_limit_stream_map(
    *,
    design_basis_path: Path = DESIGN_BASIS_PATH,
) -> dict[str, Any]:
    """Map external process OPCs to PPC design-basis streams and enumerate utility headers."""
    basis = yaml.safe_load(design_basis_path.read_text(encoding="utf-8"))
    streams_by_id = {str(s["id"]): s for s in basis.get("streams", [])}

    for required in ("STR-CDU-DIST-DHT", "STR-FCC-LCO-DHT", "STR-HT-SOURGAS-SRU", "STR-DHT-DIST-BL"):
        if required not in streams_by_id:
            raise ValueError(f"Expected stream {required} missing from {design_basis_path}")

    external_process_connectors = [
        {
            "opc_number": "OPC-11",
            "sheet": "510-PID-001",
            "direction": "in",
            "drawing_ref": "UNIT-1A-CDU",
            "description": "SRGO FEED FROM CDU 1A/1B",
            "design_basis_stream_id": "STR-CDU-DIST-DHT",
            "source_unit_id": str(streams_by_id["STR-CDU-DIST-DHT"]["source"]),
            "destination_unit_id": str(streams_by_id["STR-CDU-DIST-DHT"]["destination"]),
            "ot_tag": None,
        },
        {
            "opc_number": "OPC-12",
            "sheet": "510-PID-001",
            "direction": "in",
            "drawing_ref": "UNIT-4A-FCC",
            "description": "LCO FEED FROM FCC 4A",
            "design_basis_stream_id": "STR-FCC-LCO-DHT",
            "source_unit_id": str(streams_by_id["STR-FCC-LCO-DHT"]["source"]),
            "destination_unit_id": str(streams_by_id["STR-FCC-LCO-DHT"]["destination"]),
            "ot_tag": None,
        },
        {
            "opc_number": "OPC-43",
            "sheet": "510-PID-004",
            "direction": "in",
            "drawing_ref": "UNIT-6-SMR",
            "description": "MAKEUP H2 FROM SMR UNIT 6",
            "design_basis_stream_id": None,
            "source_unit_id": "6",
            "destination_unit_id": "5A",
            "ot_tag": "REFA.DHT.FI_5101.PV",
            "note": (
                "Mapped by OT tag REFA.DHT.FI_5101.PV; fixtures/golden/refinery_a_design_basis.yaml "
                "has no STR-* row for Unit 5A hydrogen supply (EQ-07 lives in the world kernel)."
            ),
        },
        {
            "opc_number": "OPC-52",
            "sheet": "510-PID-005",
            "direction": "out",
            "drawing_ref": "UNIT-9-SRU",
            "description": "SOUR OFFGAS & WILD NAPHTHA",
            "design_basis_stream_id": "STR-HT-SOURGAS-SRU",
            "source_unit_id": str(streams_by_id["STR-HT-SOURGAS-SRU"]["source"]),
            "destination_unit_id": str(streams_by_id["STR-HT-SOURGAS-SRU"]["destination"]),
            "ot_tag": None,
        },
        {
            "opc_number": "OPC-53",
            "sheet": "510-PID-005",
            "direction": "out",
            "drawing_ref": "ULSD-TANKS",
            "description": "ULSD PRODUCT TO SITE-REF-A TANKS",
            "design_basis_stream_id": "STR-DHT-DIST-BL",
            "source_unit_id": str(streams_by_id["STR-DHT-DIST-BL"]["source"]),
            "destination_unit_id": str(streams_by_id["STR-DHT-DIST-BL"]["destination"]),
            "ot_tag": "REFA.DHT.AI_5102.PV",
        },
    ]

    utility_headers = [
        {
            "header_id": "CW-SUPPLY",
            "service": "Cooling water supply",
            "connectors": [
                {"opc_number": "OPC-37", "sheet": "510-PID-003", "direction": "in", "equipment_tag": "E-5102"},
                {"opc_number": "OPC-57", "sheet": "510-PID-005", "direction": "in", "equipment_tag": "E-5103"},
                {"opc_number": "OPC-59", "sheet": "510-PID-005", "direction": "in", "equipment_tag": "E-5104"},
            ],
        },
        {
            "header_id": "CW-RETURN",
            "service": "Cooling water return",
            "connectors": [
                {"opc_number": "OPC-38", "sheet": "510-PID-003", "direction": "out", "equipment_tag": "E-5102"},
                {"opc_number": "OPC-58", "sheet": "510-PID-005", "direction": "out", "equipment_tag": "E-5103"},
                {"opc_number": "OPC-60", "sheet": "510-PID-005", "direction": "out", "equipment_tag": "E-5104"},
            ],
        },
        {
            "header_id": "STEAM-HDR",
            "service": "HP/MP steam supply and exhaust",
            "connectors": [
                {"opc_number": "OPC-46", "sheet": "510-PID-004", "direction": "in", "equipment_tag": "KT-5101"},
                {"opc_number": "OPC-47", "sheet": "510-PID-004", "direction": "out", "equipment_tag": "KT-5101"},
            ],
        },
        {
            "header_id": "UTILITIES",
            "service": "Wash water supply",
            "connectors": [
                {"opc_number": "OPC-34", "sheet": "510-PID-003", "direction": "in", "equipment_tag": "P-5104A"},
            ],
        },
        {
            "header_id": "WW-HEADER",
            "service": "Wash water injection header",
            "connectors": [
                {"opc_number": "OPC-36", "sheet": "510-PID-003", "direction": "out", "equipment_tag": "P-5104A"},
            ],
        },
    ]

    internal_cross_sheet_connectors = [
        {"opc_number": "OPC-21", "from_sheet": "510-PID-001", "to_sheet": "510-PID-002", "description": "FEED FROM P-5101A/B DISCHARGE"},
        {"opc_number": "OPC-22", "from_sheet": "510-PID-004", "to_sheet": "510-PID-002", "description": "RECYCLE GAS FROM K-5101"},
        {"opc_number": "OPC-23", "from_sheet": "510-PID-004", "to_sheet": "510-PID-002", "description": "QUENCH GAS FROM K-5101"},
        {"opc_number": "OPC-24", "from_sheet": "510-PID-002", "to_sheet": "510-PID-003", "description": "REACTOR EFFLUENT TO A-5101"},
        {"opc_number": "OPC-32", "from_sheet": "510-PID-003", "to_sheet": "510-PID-004", "description": "HP GAS TO C-5102"},
        {"opc_number": "OPC-33", "from_sheet": "510-PID-003", "to_sheet": "510-PID-005", "description": "LP LIQUID TO C-5101"},
    ]

    return {
        "schema_version": "1.0.0",
        "facility_id": "SITE-REF-A",
        "unit_id": "5A",
        "provenance": "SYNTHETIC",
        "design_basis_source": "fixtures/golden/refinery_a_design_basis.yaml",
        "external_process_connectors": external_process_connectors,
        "utility_headers": utility_headers,
        "internal_cross_sheet_connectors": internal_cross_sheet_connectors,
    }


def build_unit5a_process_basis(
    *,
    design_basis_path: Path = DESIGN_BASIS_PATH,
    ot_tags_v2_path: Path = OT_TAGS_V2_PATH,
    wm3_path: Path = WM3_AGING_PATH,
) -> dict[str, Any]:
    """Build Unit 5A process-basis.json grounded in PPC design basis, OT v2 tags, and WM-3 aging."""
    basis = yaml.safe_load(design_basis_path.read_text(encoding="utf-8"))
    units_by_id = {str(u["id"]): u for u in basis["units"]}
    u5a = units_by_id["5A"]
    sru = units_by_id["9"]
    u5a_ot = _load_ot_v2_u5a_tags(ot_tags_v2_path)
    fi_5101 = u5a_ot["REFA.DHT.FI_5101.PV"]
    wabt_cfg = _extract_wm3_u5a_wabt_params(wm3_path)

    capacity_bbl_day = float(u5a["capacity_bbl_per_day"])
    rate_bbl_day = 42_000.0
    api_feed = 33.8
    sg_feed = 141.5 / (api_feed + 131.5)
    rho_feed = sg_feed * RHO_W_60F
    m_feed_t_day = rate_bbl_day * C_BBL_M3 * rho_feed / 1000.0
    sr_wt = 0.85
    lco_wt = 0.15
    s_feed_wt = 0.0135

    c_h2_sr = float(u5a["h2_uptake_sr_wt_frac"])
    c_h2_lco = float(u5a["h2_uptake_lco_wt_frac"])
    c_h2_blend = sr_wt * c_h2_sr + lco_wt * c_h2_lco
    chem_h2_t_day = m_feed_t_day * c_h2_blend
    purge_h2_t_day = m_feed_t_day * 0.0012
    makeup_h2_t_day = chem_h2_t_day + purge_h2_t_day

    total_in_t_day = m_feed_t_day + makeup_h2_t_day
    m_ulsd_t_day = round(m_feed_t_day * 0.9625, 6)
    ulsd_sulfur_ppmw = 9.2
    api_ulsd = 36.4
    sg_ulsd = 141.5 / (api_ulsd + 131.5)

    s_in_t_day = m_feed_t_day * s_feed_wt
    s_ulsd_t_day = m_ulsd_t_day * (ulsd_sulfur_ppmw * 1e-6)
    s_h2s_t_day = s_in_t_day - s_ulsd_t_day
    h2s_t_day = s_h2s_t_day * (MW_H2S / MW_S)

    m_wild_naphtha_t_day = round(m_feed_t_day * 0.0165, 6)
    m_sour_offgas_t_day = total_in_t_day - m_ulsd_t_day - m_wild_naphtha_t_day

    sor_wabt_c = float(wabt_cfg["sor_wabt_c"])
    eor_wabt_c = float(wabt_cfg["eor_wabt_c"])
    base_aging = float(wabt_cfg["base_aging_c_per_1000h"])
    ref_sulfur_pct = float(wabt_cfg["ref_sulfur_wt_pct"])
    sulfur_sens = float(wabt_cfg["sulfur_sensitivity"])
    eff_aging = base_aging * (1.0 + sulfur_sens * ((s_feed_wt * 100.0 - ref_sulfur_pct) / ref_sulfur_pct))
    current_run_hours = 26_700
    current_wabt_c = round(sor_wabt_c + (current_run_hours / 1000.0) * eff_aging, 2)
    cycle_at_ref = round(((eor_wabt_c - sor_wabt_c) / base_aging) * 1000.0)
    remaining_hours = max(0, round(((eor_wabt_c - current_wabt_c) / eff_aging) * 1000.0))

    m_feed_kg_s = m_feed_t_day * 1000.0 / 86_400.0
    m_comp = 4.85
    proc_cp = 2.75
    quench_cp = 11.4
    quench_t = 52.0
    b1_out = 368.0
    b2_in = 352.0
    lhs_factor = proc_cp * (b1_out - b2_in)
    rhs_factor = quench_cp * (b2_in - quench_t)
    quench_mass = ((m_feed_kg_s + m_comp) * lhs_factor) / (rhs_factor + lhs_factor)
    recycle_to_feed_kg_s = m_comp - quench_mass
    m_tube = m_feed_kg_s + recycle_to_feed_kg_s
    m_shell = m_tube + quench_mass

    cp_tube = 2.65
    cp_shell = 2.75
    dt_tube = 72.0
    duty_mw = m_tube * cp_tube * dt_tube / 1000.0
    dt_shell = (duty_mw * 1000.0) / (m_shell * cp_shell)
    shell_in_c = 374.0
    shell_mid_bc = shell_in_c - dt_shell
    shell_mid_ab = shell_mid_bc - dt_shell
    shell_out_a = shell_mid_ab - dt_shell

    vol_flow_m3_s = rate_bbl_day * C_BBL_M3 / 86_400.0
    p_suct = 4.5
    p_disch = 98.5
    eta_h = 0.76
    w_pump_kw = (vol_flow_m3_s * (p_disch - p_suct) * 1e5) / (eta_h * 1000.0)

    k_suct = 74.0
    k_disch = 96.0
    k_t1_c = 48.0
    k_mw = 5.2
    gamma_k = 1.36
    z_avg = 1.035
    eta_p = 0.79
    eta_m = 0.97
    p1_abs = k_suct + 1.01325
    p2_abs = k_disch + 1.01325
    t1_k = k_t1_c + 273.15
    # Reuse PPC EQ-05 (GPSA §13): H_p = int(v dp) = eta_p * delta_h_actual,
    # so gas power is m * H_p / eta_p and shaft power is m * H_p / (eta_p * eta_m).
    hp_j_kg = hcu_polytropic_head_j_kg(
        p1_bar=p1_abs,
        p2_bar=p2_abs,
        t1_k=t1_k,
        mw_gas_kg_kmol=k_mw,
        z_avg=z_avg,
        k_gamma=gamma_k,
        eta_p=eta_p,
    )
    w_comp_kw = (m_comp * hp_j_kg) / (eta_p * eta_m * 1000.0)

    return {
        "event_id": "TAR-5A-2028",
        "facility_id": "SITE-REF-A",
        "unit_id": "5A",
        "unit": "Unit 5A Diesel Hydrotreater",
        "provenance": "SYNTHETIC",
        "feed": {
            "capacity_bbl_day": capacity_bbl_day,
            "rate_bbl_day": rate_bbl_day,
            "api_gravity": api_feed,
            "sg_60_60": round(sg_feed, 6),
            "rho_ref_kg_m3": round(rho_feed, 3),
            "mass_rate_t_day": round(m_feed_t_day, 6),
            "mass_rate_kg_s": round(m_feed_kg_s, 6),
            "sr_wt_fraction": sr_wt,
            "lco_wt_fraction": lco_wt,
            "sulfur_wt_fraction": s_feed_wt,
        },
        "hydrogen": {
            "ot_tag": "REFA.DHT.FI_5101.PV",
            "ot_eu_range_t_day": [float(x) for x in fi_5101["eu_range"]],
            "c_h2_sr_wt_fraction": c_h2_sr,
            "c_h2_lco_wt_fraction": c_h2_lco,
            "chemical_h2_t_day": round(chem_h2_t_day, 6),
            "purge_and_dissolved_h2_t_day": round(purge_h2_t_day, 6),
            "makeup_h2_t_day": round(makeup_h2_t_day, 6),
            "recycle_gas_h2_mol_fraction": 0.85,
            "recycle_to_feed_kg_s": round(recycle_to_feed_kg_s, 6),
            "recycle_to_quench_kg_s": round(quench_mass, 6),
        },
        "catalyst_aging": {
            "model_id": "WM-3",
            "unit_id": "5A",
            "sor_wabt_c": sor_wabt_c,
            "eor_wabt_c": eor_wabt_c,
            "base_aging_c_per_1000h": base_aging,
            "ref_sulfur_wt_pct": ref_sulfur_pct,
            "sulfur_sensitivity": sulfur_sens,
            "current_run_hours": current_run_hours,
            "current_wabt_c": current_wabt_c,
            "cycle_length_hours_at_ref": cycle_at_ref,
            "remaining_run_hours": remaining_hours,
        },
        "lpo_economics": {
            "ppc_lp_baseline_margin_usd_day": 2_386_300,
            "ppc_lp_u5a_outage_margin_usd_day": 407_240,
            "ppc_lp_lpo_usd_per_day": 1_979_059,
            "workshop_default_lpo_usd_per_day": 2_000_000,
            "planned_duration_days": 28,
            "planned_outage_lpo_usd": 1_979_059 * 28,
            "lp_basis_note": (
                "Computed read-only via PPC Pyomo + HiGHS planning LP (baseline 190k BPSD CDU at "
                "$2,386,300/day vs Unit 5A offline capping ULSD to HCU-only 17,200 BPSD at $407,240/day)."
            ),
        },
        "products": {
            "ulsd": {
                "mass_rate_t_day": m_ulsd_t_day,
                "api_gravity": api_ulsd,
                "sg_60_60": round(sg_ulsd, 6),
                "sulfur_ppmw": ulsd_sulfur_ppmw,
                "flash_point_c": 64.5,
                "cetane_number": 47.2,
            },
            "wild_naphtha": {
                "mass_rate_t_day": m_wild_naphtha_t_day,
            },
            "sour_offgas": {
                "mass_rate_t_day": round(m_sour_offgas_t_day, 6),
                "h2s_t_day": round(h2s_t_day, 6),
                "sru_unit": "Unit 9 SRU",
                "sru_capacity_t_day": float(sru["sru_capacity_t_per_day"]),
            },
        },
        "feed_effluent_exchangers": [
            {
                "tag": "E-5101A",
                "tube_mass_kg_s": round(m_tube, 6),
                "tube_cp_kj_kg_k": cp_tube,
                "tube_in_c": 62.0,
                "tube_out_c": 134.0,
                "shell_mass_kg_s": round(m_shell, 6),
                "shell_cp_kj_kg_k": cp_shell,
                "shell_in_c": round(shell_mid_ab, 4),
                "shell_out_c": round(shell_out_a, 4),
                "duty_mw": round(duty_mw, 4),
            },
            {
                "tag": "E-5101B",
                "tube_mass_kg_s": round(m_tube, 6),
                "tube_cp_kj_kg_k": cp_tube,
                "tube_in_c": 134.0,
                "tube_out_c": 206.0,
                "shell_mass_kg_s": round(m_shell, 6),
                "shell_cp_kj_kg_k": cp_shell,
                "shell_in_c": round(shell_mid_bc, 4),
                "shell_out_c": round(shell_mid_ab, 4),
                "duty_mw": round(duty_mw, 4),
            },
            {
                "tag": "E-5101C",
                "tube_mass_kg_s": round(m_tube, 6),
                "tube_cp_kj_kg_k": cp_tube,
                "tube_in_c": 206.0,
                "tube_out_c": 278.0,
                "shell_mass_kg_s": round(m_shell, 6),
                "shell_cp_kj_kg_k": cp_shell,
                "shell_in_c": round(shell_in_c, 4),
                "shell_out_c": round(shell_mid_bc, 4),
                "duty_mw": round(duty_mw, 4),
            },
        ],
        "reactors": {
            "r5101_in_c": 332.0,
            "r5101_out_c": 346.0,
            "r5102_bed1_in_c": 346.0,
            "r5102_bed1_out_c": b1_out,
            "r5102_bed2_in_c": b2_in,
            "r5102_bed2_out_c": 374.0,
            "bed1_out_mass_kg_s": round(m_tube, 6),
            "process_cp_kj_kg_k": proc_cp,
            "quench_mass_kg_s": round(quench_mass, 6),
            "quench_cp_kj_kg_k": quench_cp,
            "quench_temp_c": quench_t,
        },
        "charge_pump": {
            "tags": ["P-5101A", "P-5101B"],
            "suction_barg": p_suct,
            "discharge_barg": p_disch,
            "vol_flow_m3_s": round(vol_flow_m3_s, 6),
            "hydraulic_efficiency": eta_h,
            "shaft_power_kw": round(w_pump_kw, 3),
        },
        "recycle_compressor": {
            "tag": "K-5101",
            "suction_barg": k_suct,
            "discharge_barg": k_disch,
            "suction_temp_c": k_t1_c,
            "gas_mw_g_mol": k_mw,
            "gamma_k": gamma_k,
            "z_avg": z_avg,
            "polytropic_efficiency": eta_p,
            "mechanical_efficiency": eta_m,
            "mass_flow_kg_s": m_comp,
            "polytropic_head_kj_kg": round(hp_j_kg / 1000.0, 4),
            "shaft_power_kw": round(w_comp_kw, 3),
        },
    }


def collect_cfg0_reserved_tags(
    *,
    cfg0_path: Path = CFG0_TOPOLOGY_PATH,
    design_basis_path: Path = DESIGN_BASIS_PATH,
) -> set[str]:
    """Return existing Refinery A plantwide tags outside Unit 5A to check for zero collisions."""
    cfg0 = json.loads(cfg0_path.read_text(encoding="utf-8"))
    basis = yaml.safe_load(design_basis_path.read_text(encoding="utf-8"))
    reserved: set[str] = set()
    for eq in cfg0.get("equipment", []):
        tag = str(eq.get("tag", "")).strip()
        if tag and tag != "5A":
            reserved.add(tag)
    for p in basis.get("pumps", []):
        pid = str(p.get("id", "")).strip()
        if pid:
            reserved.add(pid)
    for u in basis.get("units", []):
        rc = str(u.get("recycle_compressor_id", "") or "").strip()
        if rc:
            reserved.add(rc)
    return reserved
