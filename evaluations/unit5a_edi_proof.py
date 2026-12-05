#!/usr/bin/env python3
"""Step 2: PPC Unit 5A `plant/`-to-EDI canonical-world projector and live `controlled_publication.py` proof.

Projects the deterministic PPC Unit 5A `plant/` slice (`plant/dexpi/510-PID-001.xml..005.xml` +
`plant/equipment-master.json`) onto unchanged EDI `structured-dexpi-v1.0.0` `canonical-world.schema.json`:
  - `ProcessInstrumentationFunction` -> `class: "instrument"` with `INSTRUMENT_PARENT` edges (143 nodes)
  - `SpringLoadedAngleGlobeSafetyValve` -> `class: "valve"` with `role: "relief_valve"` (30 nodes)
  - Major equipment -> `class: "equipment"` (32 nodes)
  - Primary XML process valves -> `class: "valve"` (43 nodes)
  - Off-page connectors -> `class: "connection_point"` (27 nodes)

Validates strictly against `semantic/adapters/contracts/edi/canonical-world.schema.json`
(`Draft202012Validator`), scans all outbound bytes with `scan_observable_bytes_v2` (`leaks == 0`),
and executes EDI `scripts/controlled_publication.py` (`82194bba...`, read-only via `git archive`)
confirming zero `SCN-005` / `SCN-008` mandatory findings plus 3 fail-closed negative controls.
"""
from __future__ import annotations

import argparse
from collections import defaultdict, deque
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any, Mapping
import warnings

warnings.filterwarnings("ignore", category=DeprecationWarning)

from jsonschema import Draft202012Validator
from pydexpi.loaders import DexpiXmlSerializer
from pydexpi.pydexpi_classes import SpringLoadedAngleGlobeSafetyValve
from pydexpi.toolkits.model_toolkit import get_all_instances_in_model

from evaluations.v2_boundary_audit import scan_observable_bytes_v2, v2_forbidden_observable_markers
from evaluations.wp7a_sibling_runtime_interop import (
    EDI_RUNTIME_COMMIT,
    SUBPROCESS_TIMEOUT_SECONDS,
    canonical_json_sha256,
    discover_sibling_repos,
    extract_pinned_commit,
)
from generators.unit5a_dexpi_builder import UNIT5A_SHEETS, build_unit5a_plant_slice
from generators.unit5a_plant_spec import collect_cfg0_reserved_tags

REPO_ROOT = Path(__file__).resolve().parents[1]
EDI_CANONICAL_WORLD_SCHEMA_PATH = (
    REPO_ROOT / "semantic" / "adapters" / "contracts" / "edi" / "canonical-world.schema.json"
)
DEFAULT_EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "unit5a_plant_edi_proof_evidence.json"

REQUIRED_OT_BACKED_INSTRUMENTS: tuple[str, ...] = ("FI-5101", "AI-5102", "AIC-5102")


def _alias(prefix: str, raw: str) -> str:
    cleaned = re.sub(r"[^A-Z0-9]", "", raw.upper())
    out = f"{prefix}{cleaned}"
    if not re.fullmatch(r"[A-Z][A-Z0-9]*", out):
        raise ValueError(f"Invalid EDI alias generated from ({prefix!r}, {raw!r}): {out!r}")
    return out


def _parse_device_info(device_info: str) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for part in (device_info or "").split(";"):
        part = part.strip()
        if "=" in part:
            k, v = part.split("=", 1)
            parsed[k.strip()] = v.strip()
    return parsed


def project_unit5a_plant_to_edi_canonical_world(
    plant_dir: Path,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """Project `plant/` DEXPI XMLs and `equipment-master.json` onto EDI `canonical-world.schema.json`.

    Returns `(canonical_world_doc, instrumentation_register, xml_inventory_summary)`.
    Raises `ValueError` if XML sheets and `equipment-master.json` disagree on any equipment,
    instrument, or PSV tag, unit, parent, or sheet ownership.
    """
    dexpi_dir = plant_dir / "dexpi"
    master = json.loads((plant_dir / "equipment-master.json").read_text(encoding="utf-8"))

    eq_master_by_tag = {str(e["tag"]): e for e in master["major_equipment"]}
    inst_master_by_tag = {str(i["tag"]): i for i in master["instruments"]}
    psv_master_by_tag = {str(p["tag"]): p for p in master["psvs"]}
    pipe_master_by_line = {str(p["line_number"]): p for p in master["piping_segments"]}

    serializer = DexpiXmlSerializer()

    nodes: dict[str, dict[str, Any]] = {}
    flow_edges: set[tuple[str, str]] = set()
    inst_parent_edges: set[tuple[str, str]] = set()
    cross_sheet_edges: set[tuple[str, str]] = set()

    xml_eq_tags: dict[str, str] = {}
    xml_eq_chambers_p: dict[str, dict[str, float]] = {}
    xml_valve_tags: dict[str, str] = {}
    xml_psv_tags: dict[str, dict[str, Any]] = {}
    xml_inst_tags: dict[str, dict[str, Any]] = {}
    xml_nozzle_count = 0
    xml_process_segment_count = 0
    xml_psv_relief_segment_count = 0
    xml_piping_segment_total = 0
    xml_opc_records: list[dict[str, str]] = []

    for sheet_idx, sheet_no in enumerate(UNIT5A_SHEETS, start=1):
        sheet_alias = _alias("PID", sheet_no)
        nodes[sheet_alias] = {"class": "drawing", "name": sheet_no}

        model = serializer.load(dexpi_dir, sheet_no)
        objs = list(get_all_instances_in_model(model))
        item_alias: dict[int, str] = {}
        tee_ids: set[int] = set()

        for obj in objs:
            cname = type(obj).__name__
            if cname == "ProcessNozzle":
                xml_nozzle_count += 1
            elif cname == "PipingNetworkSystem":
                line_num = str(getattr(obj, "lineNumber", "") or "")
                if not line_num or line_num not in pipe_master_by_line:
                    raise ValueError(
                        f"XML PipingNetworkSystem lineNumber {line_num!r} on {sheet_no} missing from equipment-master.json"
                    )
                if pipe_master_by_line[line_num]["sheet"] != sheet_no:
                    raise ValueError(
                        f"XML PipingNetworkSystem lineNumber {line_num!r} on {sheet_no} disagrees with master sheet "
                        f"{pipe_master_by_line[line_num]['sheet']!r}"
                    )
            elif cname == "PipingNetworkSegment":
                xml_piping_segment_total += 1
                seg_num = str(getattr(obj, "segmentNumber", "") or "")
                if seg_num.startswith("REL-"):
                    xml_psv_relief_segment_count += 1
                else:
                    xml_process_segment_count += 1
            elif cname == "PipeTee":
                tee_ids.add(id(obj))
            elif hasattr(obj, "tagName") and obj.tagName:
                tag = str(obj.tagName)
                if tag not in eq_master_by_tag:
                    raise ValueError(f"XML equipment {tag!r} missing from equipment-master.json")
                eq_meta = eq_master_by_tag[tag]
                if eq_meta["sheet"] != sheet_no:
                    raise ValueError(f"XML equipment {tag!r} on {sheet_no} disagrees with master sheet")
                chambers = list(getattr(obj, "chambers", None) or [])
                if not chambers:
                    raise ValueError(f"XML equipment {tag!r} on {sheet_no} has no Chamber design metadata")
                chamber_p_by_name: dict[str, float] = {}
                chamber_ts: list[float] = []
                for idx, c in enumerate(chambers, start=1):
                    cname_key = str(getattr(c, "subTagName", None) or getattr(c, "name", None) or f"Chamber-{idx}")
                    if not c.upperLimitDesignPressure or not c.upperLimitDesignTemperature:
                        raise ValueError(
                            f"XML equipment {tag!r} chamber {cname_key!r} on {sheet_no} lacks "
                            "upperLimitDesignPressure or upperLimitDesignTemperature"
                        )
                    chamber_p_by_name[cname_key] = float(c.upperLimitDesignPressure.value)
                    chamber_ts.append(float(c.upperLimitDesignTemperature.value))
                max_p = max(chamber_p_by_name.values())
                max_t = max(chamber_ts)
                if max_p != float(eq_meta["design_pressure_barg"]) or max_t != float(eq_meta["design_temp_c"]):
                    raise ValueError(
                        f"XML equipment {tag!r} chamber envelope ({max_p} bar, {max_t} C) disagrees with "
                        f"equipment-master.json ({eq_meta['design_pressure_barg']} barg, {eq_meta['design_temp_c']} C)"
                    )
                eq_alias = _alias("EQ", tag)
                xml_eq_tags[tag] = sheet_no
                xml_eq_chambers_p[tag] = chamber_p_by_name
                item_alias[id(obj)] = eq_alias
                for nz in getattr(obj, "nozzles", None) or []:
                    item_alias[id(nz)] = eq_alias
                nodes[eq_alias] = {
                    "class": "equipment",
                    "role": str(eq_master_by_tag[tag]["equipment_class"]),
                    "tag": tag,
                    "sheet": sheet_alias,
                    "attributes": {
                        "area": str(eq_master_by_tag[tag]["area"]),
                        "dexpi_class": cname,
                    },
                }
            elif hasattr(obj, "pipingComponentName") and obj.pipingComponentName:
                vtag = str(obj.pipingComponentName)
                v_alias = _alias("VL", vtag)
                xml_valve_tags[vtag] = sheet_no
                item_alias[id(obj)] = v_alias
                nodes[v_alias] = {
                    "class": "valve",
                    "role": "control_valve" if cname == "GlobeValve" else "isolation_valve",
                    "tag": vtag,
                    "sheet": sheet_alias,
                    "attributes": {"dexpi_class": cname},
                }
            elif isinstance(obj, SpringLoadedAngleGlobeSafetyValve):
                ptag = str(obj.positionNumber or "")
                protects = str(obj.locationRegistrationNumber or "")
                if ptag not in psv_master_by_tag:
                    raise ValueError(f"XML PSV {ptag!r} missing from equipment-master.json")
                psv_meta = psv_master_by_tag[ptag]
                if psv_meta["sheet"] != sheet_no or psv_meta["protects_tag"] != protects:
                    raise ValueError(f"XML PSV {ptag!r} disagrees with equipment-master.json")
                if obj.setPressureHigh is None:
                    raise ValueError(f"XML PSV {ptag!r} on {sheet_no} lacks setPressureHigh")
                set_p = float(obj.setPressureHigh.value)
                master_set_p = float(psv_meta["set_pressure_barg"])
                if abs(set_p - master_set_p) > 1e-6:
                    raise ValueError(
                        f"XML PSV {ptag!r} setPressureHigh ({set_p} bar) disagrees with "
                        f"equipment-master.json set_pressure_barg ({master_set_p} barg)"
                    )
                rv_alias = _alias("RV", ptag)
                xml_psv_tags[ptag] = {"sheet": sheet_no, "protects_tag": protects, "set_pressure_barg": set_p}
                nodes[rv_alias] = {
                    "class": "valve",
                    "role": "relief_valve",
                    "tag": ptag,
                    "sheet": sheet_alias,
                    "attributes": {
                        "protects_tag": protects,
                        "set_pressure_barg": set_p,
                        "dexpi_class": cname,
                    },
                }
            elif cname == "ProcessInstrumentationFunction":
                itag = str(obj.processInstrumentationFunctions or "")
                if itag not in inst_master_by_tag:
                    raise ValueError(f"XML instrument {itag!r} missing from equipment-master.json")
                inst_meta = inst_master_by_tag[itag]
                info = _parse_device_info(str(obj.deviceInformation or ""))
                if inst_meta["sheet"] != sheet_no:
                    raise ValueError(f"XML instrument {itag!r} on {sheet_no} disagrees with master sheet {inst_meta['sheet']}")
                if info.get("unit") != inst_meta["unit"] or info.get("parent_tag") != inst_meta["parent_tag"]:
                    raise ValueError(f"XML instrument {itag!r} metadata {info} disagrees with equipment-master.json")
                in_alias = _alias("IN", itag)
                xml_inst_tags[itag] = {
                    "sheet": sheet_no,
                    "unit": str(inst_meta["unit"]),
                    "parent_tag": str(inst_meta["parent_tag"]),
                    "measures_tag": str(inst_meta["measures_tag"]),
                }
                nodes[in_alias] = {
                    "class": "instrument",
                    "role": str(inst_meta["instrument_type"]).lower(),
                    "tag": itag,
                    "sheet": sheet_alias,
                    "attributes": {
                        "unit": str(inst_meta["unit"]),
                        "parent_tag": str(inst_meta["parent_tag"]),
                        "measures_tag": str(inst_meta["measures_tag"]),
                        "dexpi_class": cname,
                    },
                }
            elif hasattr(obj, "pipeConnectorNumber") and obj.pipeConnectorNumber:
                num = str(obj.pipeConnectorNumber)
                direction = "in" if "In" in cname else "out"
                ref = str(getattr(obj.connectorReference, "referencedDrawingNumber", "") or "")
                cp_alias = _alias(f"CP{sheet_idx}", num)
                item_alias[id(obj)] = cp_alias
                xml_opc_records.append(
                    {
                        "alias": cp_alias,
                        "sheet": sheet_no,
                        "number": num,
                        "direction": direction,
                        "ref_sheet": ref,
                    }
                )
                nodes[cp_alias] = {
                    "class": "connection_point",
                    "role": f"off_page_{direction}",
                    "sheet": sheet_alias,
                    "attributes": {
                        "opc_number": num,
                        "ref_drawing": ref,
                    },
                }

        # Verify each single-item PSV segment sits inside a host PipingNetworkSystem
        # whose process segments connect to the PSV's protected equipment, and no process
        # segment contains an unconnected PSV.
        nozzle_owner_tag: dict[int, str] = {}
        for obj in objs:
            if hasattr(obj, "tagName") and obj.tagName:
                for nz in getattr(obj, "nozzles", None) or []:
                    nozzle_owner_tag[id(nz)] = str(obj.tagName)
        for pns in getattr(model.conceptualModel, "pipingNetworkSystems", None) or []:
            sys_eq_tags: set[str] = set()
            for seg in getattr(pns, "segments", None) or []:
                snum = str(getattr(seg, "segmentNumber", "") or "")
                if snum.startswith("REL-"):
                    continue
                for it in getattr(seg, "items", None) or []:
                    if isinstance(it, SpringLoadedAngleGlobeSafetyValve):
                        raise ValueError(
                            f"Process segment {seg.id!r} on {sheet_no} must not contain PSV {it.positionNumber!r}"
                        )
                for end_obj in (getattr(seg, "sourceItem", None), getattr(seg, "targetItem", None)):
                    if end_obj is not None and id(end_obj) in nozzle_owner_tag:
                        sys_eq_tags.add(nozzle_owner_tag[id(end_obj)])
                for conn in getattr(seg, "connections", None) or []:
                    for end_obj in (getattr(conn, "sourceItem", None), getattr(conn, "targetItem", None)):
                        if end_obj is not None and id(end_obj) in nozzle_owner_tag:
                            sys_eq_tags.add(nozzle_owner_tag[id(end_obj)])
            for seg in getattr(pns, "segments", None) or []:
                snum = str(getattr(seg, "segmentNumber", "") or "")
                if not snum.startswith("REL-"):
                    continue
                seg_items = list(getattr(seg, "items", None) or [])
                if len(seg_items) != 1 or not isinstance(seg_items[0], SpringLoadedAngleGlobeSafetyValve):
                    raise ValueError(
                        f"Relief segment {seg.id!r} ({snum}) on {sheet_no} must contain exactly one PSV item"
                    )
                psv_item = seg_items[0]
                ptag = str(psv_item.positionNumber or "")
                protects = str(psv_item.locationRegistrationNumber or "")
                if snum != f"REL-{ptag}":
                    raise ValueError(
                        f"Relief segment {seg.id!r} segmentNumber {snum!r} disagrees with PSV tag {ptag!r}"
                    )
                if seg.sourceItem is not psv_item or seg.targetItem is not psv_item:
                    raise ValueError(
                        f"Relief segment {seg.id!r} for {ptag!r} must pin sourceItem and targetItem to the PSV"
                    )
                if protects not in sys_eq_tags:
                    raise ValueError(
                        f"PSV {ptag!r} relief segment {seg.id!r} on {sheet_no} sits in host PipingNetworkSystem "
                        f"{pns.lineNumber!r} connected to {sorted(sys_eq_tags)}, not protected equipment {protects!r}"
                    )

        # Resolve piping FLOW edges transparently through arbitrary PipeTee chains (including tee->tee)
        raw_links: list[tuple[int, int]] = []
        for obj in objs:
            if type(obj).__name__ == "PipingNetworkSegment":
                for conn in obj.connections:
                    raw_links.append((id(conn.sourceItem), id(conn.targetItem)))
        tee_in: dict[int, list[str]] = defaultdict(list)
        tee_out: dict[int, list[str]] = defaultdict(list)
        tee_adj: dict[int, set[int]] = defaultdict(set)
        for src_id, dst_id in raw_links:
            src_a = item_alias.get(src_id)
            dst_a = item_alias.get(dst_id)
            if src_a and dst_a and src_a != dst_a:
                flow_edges.add((src_a, dst_a))
            elif src_a and dst_id in tee_ids:
                tee_in[dst_id].append(src_a)
            elif src_id in tee_ids and dst_a:
                tee_out[src_id].append(dst_a)
            elif src_id in tee_ids and dst_id in tee_ids and src_id != dst_id:
                tee_adj[src_id].add(dst_id)
        for start_tid, sources in tee_in.items():
            visited: set[int] = {start_tid}
            q: deque[int] = deque([start_tid])
            reachable_outs: set[str] = set()
            while q:
                cur_tid = q.popleft()
                reachable_outs.update(tee_out.get(cur_tid, ()))
                for nxt_tid in tee_adj.get(cur_tid, ()):
                    if nxt_tid not in visited:
                        visited.add(nxt_tid)
                        q.append(nxt_tid)
            for src_a in sources:
                for dst_a in reachable_outs:
                    if src_a != dst_a:
                        flow_edges.add((src_a, dst_a))

    # Verify complete XML <-> equipment-master parity and ASME VIII PSV set-pressure <= chamber MAWP
    if set(xml_eq_tags) != set(eq_master_by_tag):
        raise ValueError(f"Equipment XML/master mismatch: {len(xml_eq_tags)} vs {len(eq_master_by_tag)}")
    if set(xml_inst_tags) != set(inst_master_by_tag):
        raise ValueError(f"Instrument XML/master mismatch: {len(xml_inst_tags)} vs {len(inst_master_by_tag)}")
    if set(xml_psv_tags) != set(psv_master_by_tag):
        raise ValueError(f"PSV XML/master mismatch: {len(xml_psv_tags)} vs {len(psv_master_by_tag)}")
    for ptag, pinfo in xml_psv_tags.items():
        protects = str(pinfo["protects_tag"])
        set_p = float(pinfo["set_pressure_barg"])
        chambers_p = xml_eq_chambers_p.get(protects, {})
        if not chambers_p:
            raise ValueError(f"PSV {ptag!r} protected equipment {protects!r} has no XML chamber design pressure")
        desc_l = str(psv_master_by_tag[ptag].get("description", "")).lower()
        target_mawp: float | None = None
        if len(chambers_p) == 1:
            target_mawp = next(iter(chambers_p.values()))
        else:
            for cname_key, c_mawp in chambers_p.items():
                ck = cname_key.lower()
                if (
                    ("shell" in desc_l and "shell" in ck)
                    or ("tube" in desc_l and "tube" in ck)
                    or ("pass 1" in desc_l and "pass 1" in ck)
                    or ("pass 2" in desc_l and "pass 2" in ck)
                ):
                    target_mawp = c_mawp
                    break
            if target_mawp is None:
                target_mawp = min(chambers_p.values())
        if set_p > target_mawp:
            raise ValueError(
                f"ASME VIII violation: PSV {ptag!r} set pressure {set_p} barg exceeds "
                f"protected equipment {protects!r} XML chamber design pressure {target_mawp} bar ({chambers_p})"
            )

    # Emit INSTRUMENT_PARENT edges for all 143 instruments + build EDI instrumentation register
    instrumentation_register: list[dict[str, Any]] = []
    for inst in master["instruments"]:
        itag = str(inst["tag"])
        parent_tag = str(inst["parent_tag"])
        unit = str(inst["unit"])
        inst_alias = _alias("IN", itag)
        parent_alias = _alias("EQ", parent_tag)
        if parent_alias not in nodes:
            raise ValueError(f"Instrument {itag} parent {parent_tag} missing from projected nodes")
        inst_parent_edges.add((inst_alias, parent_alias))
        eu_range = inst.get("range")
        range_str = f"{eu_range[0]}..{eu_range[1]} {unit}" if isinstance(eu_range, list) and len(eu_range) == 2 else None
        instrumentation_register.append(
            {
                "instrument_tag": itag,
                "unit": unit,
                "parent_tag": parent_tag,
                "measures_tag": str(inst["measures_tag"]),
                "sheet": str(inst["sheet"]),
                "range": range_str,
            }
        )

    # Emit CROSS_SHEET_REFERENCE edges for internal cross-sheet OPC pairs
    out_by_pair: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    in_by_pair: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    for rec in xml_opc_records:
        if rec["ref_sheet"] in UNIT5A_SHEETS:
            if rec["direction"] == "out":
                out_by_pair[(rec["sheet"], rec["ref_sheet"], rec["number"])].append(rec["alias"])
            else:
                in_by_pair[(rec["ref_sheet"], rec["sheet"], rec["number"])].append(rec["alias"])
    for pair_key, out_aliases in sorted(out_by_pair.items()):
        for oa in out_aliases:
            for ia in in_by_pair.get(pair_key, ()):
                cross_sheet_edges.add((oa, ia))

    canonical_world: dict[str, Any] = {
        "schema_version": 1,
        "world": "refinery-a-unit5a-v1",
        "tag_context": "SITE-REF-A:5A",
        "nodes": dict(sorted(nodes.items())),
        "edges": {
            "FLOW": [list(e) for e in sorted(flow_edges)],
            "INSTRUMENT_PARENT": [list(e) for e in sorted(inst_parent_edges)],
            "CROSS_SHEET_REFERENCE": [list(e) for e in sorted(cross_sheet_edges)],
        },
        "revisions": {
            "V1": {
                "base": None,
                "moc": "MOC-PPC-U5A-V1",
            }
        },
    }

    # Strictly validate against pinned structured-dexpi-v1.0.0 canonical-world.schema.json
    schema = json.loads(EDI_CANONICAL_WORLD_SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema)
    schema_errors = sorted(validator.iter_errors(canonical_world), key=lambda e: list(e.path))
    if schema_errors:
        detail = "; ".join(f"{list(e.path)}: {e.message}" for e in schema_errors[:5])
        raise ValueError(f"Projected Unit 5A world failed canonical-world.schema.json: {detail}")

    summary = {
        "xml_sheets": len(UNIT5A_SHEETS),
        "xml_major_equipment": len(xml_eq_tags),
        "xml_nozzles": xml_nozzle_count,
        "xml_piping_segments_total": xml_piping_segment_total,
        "xml_process_piping_segments": xml_process_segment_count,
        "xml_psv_relief_segments": xml_psv_relief_segment_count,
        "xml_primary_valves": len(xml_valve_tags),
        "xml_off_page_connectors": len(xml_opc_records),
        "xml_instruments": len(xml_inst_tags),
        "xml_psvs": len(xml_psv_tags),
        "projected_nodes": len(canonical_world["nodes"]),
        "projected_flow_edges": len(canonical_world["edges"]["FLOW"]),
        "projected_instrument_parent_edges": len(canonical_world["edges"]["INSTRUMENT_PARENT"]),
        "projected_cross_sheet_edges": len(canonical_world["edges"]["CROSS_SHEET_REFERENCE"]),
    }
    return canonical_world, instrumentation_register, summary


def _scan_plant_directory_for_leaks(plant_dir: Path) -> dict[str, Any]:
    markers = v2_forbidden_observable_markers()
    hits: list[dict[str, Any]] = []
    scanned_files = 0
    for path in sorted(plant_dir.rglob("*")):
        if not path.is_file():
            continue
        scanned_files += 1
        found = scan_observable_bytes_v2(path.read_bytes(), markers=markers)
        if found:
            hits.append({"file": path.relative_to(plant_dir).as_posix(), "markers": found})
    return {
        "scanned_files": scanned_files,
        "leaks": len(hits),
        "hits": hits,
    }


def _check_zero_cfg0_tag_collisions(plant_dir: Path) -> dict[str, Any]:
    master = json.loads((plant_dir / "equipment-master.json").read_text(encoding="utf-8"))
    reserved = collect_cfg0_reserved_tags()
    u5a_active_tags: set[str] = set()
    for section, key in (
        ("major_equipment", "tag"),
        ("psvs", "tag"),
        ("valves", "tag"),
        ("instruments", "tag"),
        ("piping_segments", "line_number"),
    ):
        for row in master[section]:
            u5a_active_tags.add(str(row[key]))

    # Also include every PipingNetworkSystem lineNumber emitted across all 5 DEXPI XML sheets
    dexpi_dir = plant_dir / "dexpi"
    serializer = DexpiXmlSerializer()
    xml_line_numbers: set[str] = set()
    for sheet_no in UNIT5A_SHEETS:
        model = serializer.load(dexpi_dir, sheet_no)
        for obj in get_all_instances_in_model(model):
            if type(obj).__name__ == "PipingNetworkSystem":
                line_num = getattr(obj, "lineNumber", None)
                if line_num:
                    xml_line_numbers.add(str(line_num))
    u5a_active_tags.update(xml_line_numbers)

    collisions = sorted(u5a_active_tags & reserved)
    return {
        "unit5a_active_tag_count": len(u5a_active_tags),
        "xml_line_number_count": len(xml_line_numbers),
        "cfg0_reserved_tag_count": len(reserved),
        "collisions": collisions,
        "zero_collisions": len(collisions) == 0,
    }


def run_live_edi_controlled_publication(
    canonical_world: Mapping[str, Any],
    instrumentation_register: list[dict[str, Any]],
    *,
    edi_repo_dir: Path,
) -> dict[str, Any]:
    """Execute pinned EDI `scripts/controlled_publication.py` on projected Unit 5A plant world."""
    world_bytes = json.dumps(canonical_world, sort_keys=True, indent=2).encode("utf-8")
    reg_bytes = json.dumps(instrumentation_register, sort_keys=True, indent=2).encode("utf-8")
    markers = v2_forbidden_observable_markers()
    if scan_observable_bytes_v2(world_bytes, markers=markers) or scan_observable_bytes_v2(reg_bytes, markers=markers):
        raise ValueError("Outbound EDI payload failed scan_observable_bytes_v2 zero-leak gate")

    runner_script = r'''
import copy
import json
import sys
from pathlib import Path

import controlled_publication as cp

world_path = Path(sys.argv[1])
reg_path = Path(sys.argv[2])
ledger_path = Path(sys.argv[3])

world_doc = cp.load_canonical_world(world_path)
register = json.loads(reg_path.read_text(encoding="utf-8"))
ledger = cp.PublicationLedger(ledger_path)

# 1. Materialize graph and validate SCN-005 & SCN-008 against full 143-row instrumentation register
graph = cp.canonical_world_to_graph(world_doc, revision="V1", source_revision="PPC-U5A-V1")
val_result = cp.validate_candidate_graph(graph, instrumentation_register=register)

# 2. Ingest through controlled_publication.py ingest_canonical_world
act = cp.ingest_canonical_world(
    ledger,
    world_path,
    revision="V1",
    event_id="EVT-PPC-U5A-V1-001",
    sequence=1,
    expected_base_publication_id=None,
    actor_role=cp.PUBLISHER_ROLE,
    engineering_decision="approved",
    approval_ref="APR-PPC-U5A-V1-001",
    moc_ref="MOC-PPC-U5A-V1",
    source_revision="PPC-U5A-V1",
    now="2026-12-04T00:00:00Z",
    effective_from="2026-12-04T00:00:00Z",
)
snap = ledger.get_snapshot(act["snapshot_id"])
ingested_graph = snap["graph"]

instrument_nodes = [n for n in ingested_graph["nodes"] if n.get("kind") == "instrument"]
instrument_tags = sorted(str(n.get("tag")) for n in instrument_nodes)
relief_valve_nodes = [
    n for n in ingested_graph["nodes"]
    if n.get("kind") == "valve"
    and any(ev.get("role") == "relief_valve" for ev in (n.get("evidence") or []))
]
equipment_nodes = [n for n in ingested_graph["nodes"] if n.get("kind") == "equipment"]
inst_parent_edges = [e for e in ingested_graph["edges"] if e.get("kind") == "INSTRUMENT_PARENT"]

# 3. Fail-closed negative controls (SCN-005 missing unit, SCN-008 parent conflict, SCN-005 duplicate tag)
neg_missing_unit = False
bad_reg_unit = copy.deepcopy(register)
for row in bad_reg_unit:
    if row["instrument_tag"] == "FI-5101":
        row["unit"] = ""
        break
try:
    cp.validate_candidate_graph(graph, instrumentation_register=bad_reg_unit)
except cp.CandidateValidationError as exc:
    neg_missing_unit = any(f.get("code") == "MISSING_MANDATORY_INSTRUMENT_UNIT" for f in exc.findings)

neg_parent_conflict = False
bad_reg_parent = copy.deepcopy(register)
for row in bad_reg_parent:
    if row["instrument_tag"] == "AI-5102":
        row["parent_tag"] = "R-5101"
        break
try:
    cp.validate_candidate_graph(graph, instrumentation_register=bad_reg_parent)
except cp.CandidateValidationError as exc:
    neg_parent_conflict = any(f.get("code") == "INSTRUMENT_PARENT_CONFLICT" for f in exc.findings)

neg_dup_tag = False
bad_graph = copy.deepcopy(graph)
bad_graph["nodes"].append(
    {
        "id": "world:refinery-a-unit5a-v1:INFI5101DUP",
        "kind": "instrument",
        "tag": "FI-5101",
        "evidence": [{"world": "refinery-a-unit5a-v1", "revision": "V1", "alias": "INFI5101DUP"}],
    }
)
try:
    cp.validate_candidate_graph(bad_graph, instrumentation_register=register)
except cp.CandidateValidationError as exc:
    neg_dup_tag = any(f.get("code") == "DUPLICATE_TAG" for f in exc.findings)

out = {
    "publication_id": act["publication_id"],
    "snapshot_id": act["snapshot_id"],
    "mandatory_pass": bool(val_result["mandatory_pass"]),
    "mandatory_findings_count": len(val_result["findings"]),
    "gaps_count": len(val_result["gaps"]),
    "ingested_node_count": len(ingested_graph["nodes"]),
    "ingested_edge_count": len(ingested_graph["edges"]),
    "equipment_node_count": len(equipment_nodes),
    "instrument_node_count": len(instrument_nodes),
    "relief_valve_node_count": len(relief_valve_nodes),
    "instrument_parent_edge_count": len(inst_parent_edges),
    "required_ot_instruments_present": {
        tag: (tag in instrument_tags) for tag in ("FI-5101", "AI-5102", "AIC-5102")
    },
    "negative_controls": {
        "scn005_missing_instrument_unit_rejected": neg_missing_unit,
        "scn008_instrument_parent_conflict_rejected": neg_parent_conflict,
        "scn005_duplicate_tag_rejected": neg_dup_tag,
    },
}
print(json.dumps(out, sort_keys=True))
'''

    with tempfile.TemporaryDirectory(prefix="ppc-u5a-edi-proof-") as td:
        tmp_path = Path(td)
        extracted_edi = extract_pinned_commit(edi_repo_dir, EDI_RUNTIME_COMMIT, tmp_path / "edi")
        world_path = tmp_path / "unit5a_canonical_world.json"
        reg_path = tmp_path / "unit5a_instrumentation_register.json"
        ledger_path = tmp_path / "edi_ledger.json"
        world_path.write_bytes(world_bytes)
        reg_path.write_bytes(reg_bytes)

        env = dict(os.environ)
        env["PYTHONPATH"] = str(extracted_edi / "scripts")
        proc = subprocess.run(
            [sys.executable, "-c", runner_script, str(world_path), str(reg_path), str(ledger_path)],
            capture_output=True,
            text=True,
            env=env,
            timeout=SUBPROCESS_TIMEOUT_SECONDS,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"EDI controlled_publication proof failed (rc={proc.returncode}):\n"
                f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            )
        return json.loads(proc.stdout)


def run_unit5a_plant_and_edi_proof(
    *,
    edi_repo_dir: Path | None = None,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Build `plant/` twice (determinism check), verify zero collisions/leaks, and run live EDI proof."""
    if edi_repo_dir is not None:
        resolved_edi = edi_repo_dir
    else:
        found_siblings, unavailable = discover_sibling_repos()
        resolved_edi = found_siblings.get("edi")
        if resolved_edi is None:
            raise RuntimeError(f"EDI sibling repository not found locally: {unavailable.get('edi')}")

    with tempfile.TemporaryDirectory(prefix="ppc-u5a-plant-1-") as td1, tempfile.TemporaryDirectory(
        prefix="ppc-u5a-plant-2-"
    ) as td2:
        p1 = Path(td1) / "plant"
        p2 = Path(td2) / "plant"
        build1 = build_unit5a_plant_slice(p1)
        build2 = build_unit5a_plant_slice(p2)
        deterministic = build1["files"] == build2["files"]
        if not deterministic:
            raise RuntimeError("Unit 5A plant slice build was non-deterministic across two runs")

        collision_report = _check_zero_cfg0_tag_collisions(p1)
        if not collision_report["zero_collisions"]:
            raise RuntimeError(f"CFG-0 tag collisions detected: {collision_report['collisions']}")

        leak_report = _scan_plant_directory_for_leaks(p1)
        if leak_report["leaks"] != 0:
            raise RuntimeError(f"Observable leak check failed on plant/: {leak_report['hits']}")

        canonical_world, register, xml_summary = project_unit5a_plant_to_edi_canonical_world(p1)
        edi_result = run_live_edi_controlled_publication(
            canonical_world,
            register,
            edi_repo_dir=resolved_edi,
        )

    evidence: dict[str, Any] = {
        "schema_version": "1.0.0",
        "governing_adrs": ["ADR-0057", "ADR-0079", "ADR-0081"],
        "provenance_class": "DERIVED",
        "edi_contract_release": "structured-dexpi-v1.0.0",
        "edi_runtime_commit": EDI_RUNTIME_COMMIT,
        "pydexpi_pin": "pydexpi==2.1.0",
        "deterministic_build_verified": deterministic,
        "plant_file_digests": build1["files"],
        "xml_inventory": xml_summary,
        "cfg0_collision_check": collision_report,
        "observable_leak_scan": {
            "scanner": "scan_observable_bytes_v2",
            "scanned_files": leak_report["scanned_files"],
            "leaks": leak_report["leaks"],
        },
        "edi_controlled_publication_proof": edi_result,
        "passed": bool(
            deterministic
            and collision_report["zero_collisions"]
            and leak_report["leaks"] == 0
            and edi_result["mandatory_pass"]
            and edi_result["mandatory_findings_count"] == 0
            and edi_result["gaps_count"] == 0
            and edi_result["instrument_node_count"] == 143
            and edi_result["relief_valve_node_count"] == 30
            and all(edi_result["required_ot_instruments_present"].values())
            and all(edi_result["negative_controls"].values())
        ),
    }
    evidence["evidence_sha256"] = canonical_json_sha256(evidence, exclude_key="evidence_sha256")

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return evidence


def verify_committed_evidence(evidence_path: Path = DEFAULT_EVIDENCE_PATH) -> dict[str, Any]:
    """Fail-closed verification of committed Step 2 plant & EDI proof evidence (CI-safe)."""
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    expected_sha = canonical_json_sha256(evidence, exclude_key="evidence_sha256")
    if evidence.get("evidence_sha256") != expected_sha:
        raise ValueError(f"Evidence digest mismatch in {evidence_path}: {evidence.get('evidence_sha256')} != {expected_sha}")
    if not evidence.get("passed"):
        raise ValueError("Committed Step 2 EDI proof evidence has passed != true")
    if not evidence.get("deterministic_build_verified"):
        raise ValueError("Committed Step 2 evidence does not attest deterministic build")
    if not evidence.get("cfg0_collision_check", {}).get("zero_collisions"):
        raise ValueError("Committed Step 2 evidence reports CFG-0 tag collisions")
    xml_inv = evidence.get("xml_inventory", {})
    expected_xml = {
        "xml_sheets": 5,
        "xml_major_equipment": 32,
        "xml_nozzles": 84,
        "xml_piping_segments_total": 108,
        "xml_process_piping_segments": 78,
        "xml_psv_relief_segments": 30,
        "xml_primary_valves": 43,
        "xml_off_page_connectors": 27,
        "xml_instruments": 143,
        "xml_psvs": 30,
    }
    for k, v in expected_xml.items():
        if xml_inv.get(k) != v:
            raise ValueError(f"Committed Step 2 XML inventory {k}={xml_inv.get(k)!r} != {v}")
    edi = evidence["edi_controlled_publication_proof"]
    if edi["mandatory_findings_count"] != 0 or edi["gaps_count"] != 0:
        raise ValueError("EDI proof must have zero SCN-005/SCN-008 findings and zero gaps")
    if edi["instrument_node_count"] != 143 or edi["relief_valve_node_count"] != 30:
        raise ValueError("EDI proof node counts out of contract")
    if edi.get("instrument_parent_edge_count") != 143:
        raise ValueError(
            f"EDI proof instrument_parent_edge_count={edi.get('instrument_parent_edge_count')!r} != 143"
        )
    if xml_inv.get("projected_instrument_parent_edges") != 143:
        raise ValueError(
            f"Projected XML instrument_parent_edges={xml_inv.get('projected_instrument_parent_edges')!r} != 143"
        )
    if not all(edi["required_ot_instruments_present"].get(t) for t in REQUIRED_OT_BACKED_INSTRUMENTS):
        raise ValueError("Required OT-backed instruments missing from EDI graph")
    if not all(edi["negative_controls"].values()):
        raise ValueError("One or more EDI fail-closed negative controls did not pass")
    if evidence["observable_leak_scan"]["leaks"] != 0:
        raise ValueError("Observable leak scan reported leaks != 0")
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser(description="Run PPC Unit 5A plant bundle & live EDI proof (Step 2).")
    parser.add_argument("--write", action="store_true", help=f"Write evidence JSON to {DEFAULT_EVIDENCE_PATH}")
    parser.add_argument("--check", action="store_true", help="Verify committed evidence JSON")
    args = parser.parse_args()

    if args.check:
        ev = verify_committed_evidence()
        print(f"ok  {DEFAULT_EVIDENCE_PATH.name} ({ev['evidence_sha256'][:12]}) passed")
        return 0

    out = DEFAULT_EVIDENCE_PATH if args.write else None
    ev = run_unit5a_plant_and_edi_proof(output_path=out)
    print(json.dumps(ev, indent=2, sort_keys=True))
    return 0 if ev["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
