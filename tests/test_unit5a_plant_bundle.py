#!/usr/bin/env python3
"""Step 2 tests: PPC Unit 5A `plant/` bundle determinism, DEXPI 2.0.1 inventory, and EDI proof."""
from __future__ import annotations

from collections import Counter
import copy
import json
from pathlib import Path
import tempfile
import unittest
import warnings

warnings.filterwarnings("ignore", category=DeprecationWarning)

from pydexpi.loaders import DexpiXmlSerializer
from pydexpi.toolkits.model_toolkit import get_all_instances_in_model

from evaluations.unit5a_edi_proof import (
    DEFAULT_EVIDENCE_PATH,
    REQUIRED_OT_BACKED_INSTRUMENTS,
    _check_zero_cfg0_tag_collisions,
    _scan_plant_directory_for_leaks,
    project_unit5a_plant_to_edi_canonical_world,
    run_unit5a_plant_and_edi_proof,
    verify_committed_evidence,
)
from evaluations.wp7a_sibling_runtime_interop import discover_sibling_repos
from generators.unit5a_dexpi_builder import UNIT5A_SHEETS, build_unit5a_plant_slice

MAJOR_DEXPI_CLASSES = (
    "LiquidFilter",
    "PressureVessel",
    "CentrifugalPump",
    "TubularHeatExchanger",
    "Furnace",
    "HeatExchanger",
    "ProcessColumn",
    "CentrifugalCompressor",
    "SteamTurbine",
    "ReciprocatingCompressor",
)


class TestUnit5APlantBundleAndEDIProof(unittest.TestCase):
    def test_plant_slice_deterministic_digests_and_exact_xml_inventory(self):
        with tempfile.TemporaryDirectory() as td1, tempfile.TemporaryDirectory() as td2:
            p1 = Path(td1) / "plant"
            p2 = Path(td2) / "plant"
            r1 = build_unit5a_plant_slice(p1)
            r2 = build_unit5a_plant_slice(p2)
            self.assertEqual(r1["files"], r2["files"])
            self.assertEqual(
                r1["counts"],
                {
                    "major_equipment": 32,
                    "psvs": 30,
                    "valves": 120,
                    "instruments": 143,
                    "piping_segments": 64,
                    "xml_sheets": 5,
                },
            )

            ser = DexpiXmlSerializer()
            cls_counts: Counter[str] = Counter()
            for sheet_no in UNIT5A_SHEETS:
                model = ser.load(p1 / "dexpi", sheet_no)
                for obj in get_all_instances_in_model(model):
                    cls_counts[type(obj).__name__] += 1

            self.assertEqual(sum(cls_counts[c] for c in MAJOR_DEXPI_CLASSES), 32)
            self.assertEqual(cls_counts["ProcessNozzle"], 84)
            self.assertEqual(cls_counts["PipingNetworkSegment"], 78)
            self.assertEqual(cls_counts["GateValve"] + cls_counts["GlobeValve"], 43)
            self.assertEqual(
                cls_counts["FlowInPipeOffPageConnector"] + cls_counts["FlowOutPipeOffPageConnector"],
                27,
            )
            self.assertEqual(cls_counts["ProcessInstrumentationFunction"], 143)
            self.assertEqual(cls_counts["ProcessInstrumentationFunctionLabel"], 143)
            self.assertEqual(cls_counts["SpringLoadedAngleGlobeSafetyValve"], 30)
            self.assertEqual(cls_counts["SafetyValveOrFittingLabel"], 30)

            master = json.loads((p1 / "equipment-master.json").read_text(encoding="utf-8"))
            eq_by_tag = {e["tag"]: e for e in master["major_equipment"]}
            inst_by_tag = {i["tag"]: i for i in master["instruments"]}
            self.assertEqual(len(inst_by_tag), 143)
            self.assertIn("LT-5302", inst_by_tag)
            for tag in REQUIRED_OT_BACKED_INSTRUMENTS:
                self.assertIn(tag, inst_by_tag)
            self.assertEqual(inst_by_tag["FI-5101"]["unit"], "t/day")
            self.assertEqual(inst_by_tag["AI-5102"]["unit"], "ppmw")
            self.assertEqual(inst_by_tag["AIC-5102"]["unit"], "pct")
            self.assertEqual(inst_by_tag["LT-5302"]["unit"], "pct")
            for inst in master["instruments"]:
                self.assertTrue(isinstance(inst["unit"], str) and inst["unit"].strip())
                self.assertEqual(inst["measures_tag"], inst["parent_tag"])
                self.assertIn(inst["parent_tag"], eq_by_tag)
                self.assertEqual(inst["sheet"], eq_by_tag[inst["parent_tag"]]["sheet"])

    def test_zero_cfg0_tag_collisions_and_zero_observable_leaks(self):
        # Enforce ADR-0081 standalone boundary: Unit 5A plant modules must not import ppc018_* generators
        for rel in ("generators/unit5a_plant_spec.py", "generators/unit5a_dexpi_builder.py"):
            src = (Path(__file__).resolve().parents[1] / rel).read_text(encoding="utf-8")
            self.assertNotIn("ppc018_", src, f"{rel} must stay standalone outside PPC-018 generators")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "plant"
            build_unit5a_plant_slice(p)
            coll = _check_zero_cfg0_tag_collisions(p)
            self.assertTrue(coll["zero_collisions"], f"Collisions: {coll['collisions']}")
            self.assertEqual(coll["collisions"], [])
            leaks = _scan_plant_directory_for_leaks(p)
            self.assertEqual(leaks["scanned_files"], 8)
            self.assertEqual(leaks["leaks"], 0)

    def test_battery_limit_stream_map_and_process_basis_alignment(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "plant"
            build_unit5a_plant_slice(p)
            bmap = json.loads((p / "battery-limit-stream-map.json").read_text(encoding="utf-8"))
            ext = {c["opc_number"]: c for c in bmap["external_process_connectors"]}
            self.assertEqual(set(ext), {"OPC-11", "OPC-12", "OPC-43", "OPC-52", "OPC-53"})
            self.assertEqual(ext["OPC-11"]["design_basis_stream_id"], "STR-CDU-DIST-DHT")
            self.assertEqual(ext["OPC-12"]["design_basis_stream_id"], "STR-FCC-LCO-DHT")
            self.assertIsNone(ext["OPC-43"]["design_basis_stream_id"])
            self.assertEqual(ext["OPC-43"]["ot_tag"], "REFA.DHT.FI_5101.PV")
            self.assertEqual(ext["OPC-52"]["design_basis_stream_id"], "STR-HT-SOURGAS-SRU")
            self.assertEqual(ext["OPC-53"]["design_basis_stream_id"], "STR-DHT-DIST-BL")

            headers = {h["header_id"] for h in bmap["utility_headers"]}
            self.assertEqual(headers, {"CW-SUPPLY", "CW-RETURN", "STEAM-HDR", "UTILITIES", "WW-HEADER"})
            internal = {c["opc_number"] for c in bmap["internal_cross_sheet_connectors"]}
            self.assertIn("OPC-21", internal)
            self.assertTrue(internal.isdisjoint(set(ext)))

            pb = json.loads((p / "process-basis.json").read_text(encoding="utf-8"))
            self.assertEqual(pb["feed"]["capacity_bbl_day"], 60000.0)
            self.assertEqual(pb["hydrogen"]["ot_tag"], "REFA.DHT.FI_5101.PV")
            self.assertEqual(pb["products"]["ulsd"]["sulfur_ppmw"], 9.2)
            self.assertEqual(pb["catalyst_aging"]["current_wabt_c"], 382.1)
            self.assertEqual(pb["lpo_economics"]["ppc_lp_lpo_usd_per_day"], 1_979_059)

    def test_edi_canonical_world_projection_schema_and_fail_closed_parity(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "plant"
            build_unit5a_plant_slice(p)
            world, register, summary = project_unit5a_plant_to_edi_canonical_world(p)
            self.assertEqual(len(register), 143)
            self.assertEqual(summary["projected_instrument_parent_edges"], 143)

            nodes = world["nodes"].values()
            inst_nodes = [n for n in nodes if n["class"] == "instrument"]
            rv_nodes = [n for n in nodes if n["class"] == "valve" and n.get("role") == "relief_valve"]
            eq_nodes = [n for n in nodes if n["class"] == "equipment"]
            self.assertEqual(len(inst_nodes), 143)
            self.assertEqual(len(rv_nodes), 30)
            self.assertEqual(len(eq_nodes), 32)
            inst_tags = {n["tag"] for n in inst_nodes}
            for req in REQUIRED_OT_BACKED_INSTRUMENTS:
                self.assertIn(req, inst_tags)

            # Fail-closed tamper: mutating parent_tag in equipment-master.json must break XML parity
            master_path = p / "equipment-master.json"
            tampered = json.loads(master_path.read_text(encoding="utf-8"))
            tampered["instruments"][0]["parent_tag"] = "R-5101"
            master_path.write_text(json.dumps(tampered), encoding="utf-8")
            with self.assertRaises(ValueError):
                project_unit5a_plant_to_edi_canonical_world(p)

    def test_committed_edi_proof_evidence_integrity_and_live_edi_execution(self):
        ev = verify_committed_evidence(DEFAULT_EVIDENCE_PATH)
        self.assertTrue(ev["passed"])
        self.assertEqual(ev["edi_controlled_publication_proof"]["mandatory_findings_count"], 0)
        self.assertEqual(ev["edi_controlled_publication_proof"]["instrument_node_count"], 143)
        self.assertEqual(ev["edi_controlled_publication_proof"]["relief_valve_node_count"], 30)

        # Fail-closed tamper check on committed evidence digest
        with tempfile.TemporaryDirectory() as td:
            bad_path = Path(td) / "bad_evidence.json"
            bad_ev = copy.deepcopy(ev)
            bad_ev["edi_controlled_publication_proof"]["mandatory_findings_count"] = 1
            bad_path.write_text(json.dumps(bad_ev), encoding="utf-8")
            with self.assertRaises(ValueError):
                verify_committed_evidence(bad_path)

        # Run live EDI controlled_publication proof whenever sibling EDI repo is present locally
        found_siblings, _unavail = discover_sibling_repos()
        if "edi" in found_siblings:
            live = run_unit5a_plant_and_edi_proof(edi_repo_dir=found_siblings["edi"])
            self.assertTrue(live["passed"])
            self.assertEqual(live["plant_file_digests"], ev["plant_file_digests"])
            self.assertEqual(live["edi_controlled_publication_proof"]["mandatory_findings_count"], 0)
            self.assertEqual(live["edi_controlled_publication_proof"]["instrument_node_count"], 143)
            self.assertEqual(live["edi_controlled_publication_proof"]["relief_valve_node_count"], 30)
            self.assertTrue(all(live["edi_controlled_publication_proof"]["negative_controls"].values()))


if __name__ == "__main__":
    unittest.main()
