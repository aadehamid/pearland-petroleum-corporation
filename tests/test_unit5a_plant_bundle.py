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
from pydexpi.validation import validate as pydexpi_validate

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
                    "piping_segments": 70,
                    "xml_sheets": 5,
                },
            )

            ser = DexpiXmlSerializer()
            cls_counts: Counter[str] = Counter()
            process_seg_count = 0
            relief_seg_count = 0
            for sheet_no in UNIT5A_SHEETS:
                model = ser.load(p1 / "dexpi", sheet_no)
                issues = pydexpi_validate(model)
                self.assertEqual(
                    issues,
                    [],
                    f"pydexpi.validation.validate({sheet_no}) reported issues: "
                    f"{[(i.level_of_recommendation, i.short_description) for i in issues]}",
                )
                for obj in get_all_instances_in_model(model):
                    cname = type(obj).__name__
                    cls_counts[cname] += 1
                    if cname == "PipingNetworkSegment":
                        if str(getattr(obj, "segmentNumber", "") or "").startswith("REL-"):
                            relief_seg_count += 1
                        else:
                            process_seg_count += 1

            self.assertEqual(sum(cls_counts[c] for c in MAJOR_DEXPI_CLASSES), 32)
            self.assertEqual(cls_counts["ProcessNozzle"], 84)
            self.assertEqual(process_seg_count, 78)
            self.assertEqual(relief_seg_count, 30)
            self.assertEqual(cls_counts["PipingNetworkSegment"], 108)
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

            # Pin 100% parity with TAR's 140 pre-existing instruments in public
            # aadehamid/tar-twin-frozen-worklist-demo@600a75cf51c33be71ad3b5b91c8e4bee5a33fa8b
            # data/scenario/equipment-master.json (git blob 80362add1403e92e752d30652ba463acecb37452).
            # Both the sorted 4-tuple and ordered 6-tuple (including descriptions and areas) match
            # TAR's committed equipment-master.json byte for byte.
            import hashlib

            pre_existing_rows = [
                i
                for i in master["instruments"]
                if i["tag"] not in set(REQUIRED_OT_BACKED_INSTRUMENTS)
            ]
            pre_existing_inst = sorted(
                (i["tag"], i["instrument_type"], i["measures_tag"], i["sheet"])
                for i in pre_existing_rows
            )
            pre_existing_full = [
                (i["tag"], i["description"], i["instrument_type"], i["measures_tag"], i["area"], i["sheet"])
                for i in pre_existing_rows
            ]
            self.assertEqual(len(pre_existing_inst), 140)
            self.assertEqual(
                hashlib.sha256(json.dumps(pre_existing_inst).encode()).hexdigest(),
                "f76da02c29ac317315aa95c0423a4c73a933140ea5de87d36d5c8d461dbe15d4",
            )
            self.assertEqual(
                hashlib.sha256(json.dumps(pre_existing_full).encode()).hexdigest(),
                "54c17cb49108f8e7941d4e4e683d822a4efda7c48eafbfcc0a0e4518d0ee1c43",
            )
            pipe_lines = [p["line_number"] for p in master["piping_segments"]]
            self.assertEqual(len(pipe_lines), 70)
            self.assertEqual(len(set(pipe_lines)), 70)
            # Every off-sheet TAR work-request inspection/clamp line (WR-5A-0157, WR-5A-0174..0179)
            # and every XML PipingNetworkSystem line must be present (7 off-sheet + 63 XML = 70)
            off_sheet_tar_lines = {"510-P-0401", "510-P-0402", "510-P-0403", "510-P-0404", "510-P-0405", "510-P-0406", "510-P-0412"}
            for req_line in off_sheet_tar_lines:
                self.assertIn(req_line, pipe_lines)
            for sample_xml_line in ('8"-P-1001-3A1', '8"-P-5101-15A1', '10"-P-3001-15A1', '8"-G-4001-15A1', '8"-P-5001-3A1'):
                self.assertIn(sample_xml_line, pipe_lines)
            for inst in master["instruments"]:
                self.assertTrue(isinstance(inst["unit"], str) and inst["unit"].strip())
                self.assertEqual(inst["measures_tag"], inst["parent_tag"])
                self.assertIn(inst["parent_tag"], eq_by_tag)
                self.assertEqual(inst["sheet"], eq_by_tag[inst["parent_tag"]]["sheet"])
            self.assertEqual(inst_by_tag["AIC-5102"]["setpoint_unit"], "ppmw")
            self.assertEqual(inst_by_tag["AIC-5102"]["setpoint_range"], [0.0, 30.0])
            for sec in ("major_equipment", "psvs", "valves", "instruments", "piping_segments"):
                for row in master[sec]:
                    self.assertEqual(row.get("status"), "active", f"{sec} row missing status='active'")
                    self.assertEqual(row.get("provenance"), "SYNTHETIC", f"{sec} row missing provenance='SYNTHETIC'")
            for row in master["inactive_or_external_tags"]:
                self.assertEqual(row.get("provenance"), "SYNTHETIC")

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
            self.assertGreaterEqual(coll["xml_line_number_count"], 50)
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

            # Verify derived thermal, pump, and EQ-05 polytropic compressor physics
            self.assertEqual(len(pb["feed_effluent_exchangers"]), 3)
            for exch in pb["feed_effluent_exchangers"]:
                self.assertAlmostEqual(exch["duty_mw"], 13.3639, places=4)
            self.assertAlmostEqual(pb["charge_pump"]["shaft_power_kw"], 955.899, places=3)

            rc = pb["recycle_compressor"]
            self.assertAlmostEqual(rc["polytropic_head_kj_kg"], 142.7473, places=4)
            self.assertAlmostEqual(rc["shaft_power_kw"], 903.464, places=3)
            # Thermodynamic identity (EQ-05 / GPSA §13): H_p = eta_p * delta_h_actual = eta_p * c_p * (T2 - T1)
            r_specific_kj = 8.314462618 / rc["gas_mw_g_mol"]
            cp_kj = rc["z_avg"] * r_specific_kj * (rc["gamma_k"] / (rc["gamma_k"] - 1.0))
            n_exp = (rc["gamma_k"] / (rc["gamma_k"] - 1.0)) * rc["polytropic_efficiency"]
            t1_k = rc["suction_temp_c"] + 273.15
            p1_abs = rc["suction_barg"] + 1.01325
            p2_abs = rc["discharge_barg"] + 1.01325
            t2_k = t1_k * ((p2_abs / p1_abs) ** (1.0 / n_exp))
            expected_gas_kw = rc["mass_flow_kg_s"] * cp_kj * (t2_k - t1_k)
            expected_shaft_kw = expected_gas_kw / rc["mechanical_efficiency"]
            self.assertAlmostEqual(rc["shaft_power_kw"], expected_shaft_kw, places=2)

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

            # Verify transitive tee->tee piping resolves cleanly on 510-PID-004 (T401->T402, T404->T402)
            flow_edges = {(u, v) for u, v in world["edges"]["FLOW"]}
            cp4opc22_in = {u for u, v in flow_edges if v == "CP4OPC22"}
            hv5156_out = {v for u, v in flow_edges if u == "VLHV5156"}
            hv5174_out = {v for u, v in flow_edges if u == "VLHV5174"}
            hv5176_out = {v for u, v in flow_edges if u == "VLHV5176"}
            self.assertTrue(cp4opc22_in, "CP4OPC22 must receive FLOW edges across T401->T402 and T404->T402")
            self.assertIn("CP4OPC22", hv5156_out)
            self.assertIn("CP4OPC22", hv5174_out)
            self.assertIn("CP4OPC22", hv5176_out)
            self.assertIn("VLHV5156", cp4opc22_in)
            self.assertIn("VLHV5174", cp4opc22_in)
            self.assertIn("VLHV5176", cp4opc22_in)

            # Fail-closed host-system check: moving PSV-5101 (protects D-5101) onto a
            # PipingNetworkSystem not connected to D-5101 (L101_sys -> FL-5101A) must raise
            pid001_path = p / "dexpi" / "510-PID-001.xml"
            orig_pid001 = pid001_path.read_text(encoding="utf-8")
            m1 = DexpiXmlSerializer().load(p / "dexpi", "510-PID-001")
            l101_sys = next(s for s in m1.conceptualModel.pipingNetworkSystems if s.id == "L101_sys")
            moved_seg = None
            for sys_obj in m1.conceptualModel.pipingNetworkSystems:
                for idx, seg_obj in enumerate(list(sys_obj.segments)):
                    if str(getattr(seg_obj, "segmentNumber", "") or "") == "REL-PSV-5101":
                        moved_seg = sys_obj.segments.pop(idx)
                        break
                if moved_seg is not None:
                    break
            self.assertIsNotNone(moved_seg)
            l101_sys.segments.append(moved_seg)
            DexpiXmlSerializer().save(m1, p / "dexpi", "510-PID-001")
            with self.assertRaisesRegex(ValueError, "host PipingNetworkSystem"):
                project_unit5a_plant_to_edi_canonical_world(p)
            pid001_path.write_text(orig_pid001, encoding="utf-8")

            # Fail-closed XML PSV setPressureHigh parity check against equipment-master.json
            m1_sp = DexpiXmlSerializer().load(p / "dexpi", "510-PID-001")
            for obj in get_all_instances_in_model(m1_sp):
                if getattr(obj, "positionNumber", None) == "PSV-5101" and obj.setPressureHigh is not None:
                    obj.setPressureHigh.value = 1.0
                    break
            DexpiXmlSerializer().save(m1_sp, p / "dexpi", "510-PID-001")
            with self.assertRaisesRegex(ValueError, "setPressureHigh"):
                project_unit5a_plant_to_edi_canonical_world(p)
            pid001_path.write_text(orig_pid001, encoding="utf-8")

            # Fail-closed ASME VIII check: lowering E-5101A Shell side chamber MAWP below PSV-5106 (115.2 barg) must raise
            pid002_path = p / "dexpi" / "510-PID-002.xml"
            orig_pid002 = pid002_path.read_text(encoding="utf-8")
            import re as _re

            shell_pat = _re.compile(
                r'(<Object id="E_5101A_CH_Shell_side".*?<Data property="UpperLimitDesignPressure">.*?<Double>)120\.0(</Double>)',
                _re.DOTALL,
            )
            tampered_pid002, n_sub = shell_pat.subn(r"\g<1>110.0\2", orig_pid002, count=1)
            self.assertEqual(n_sub, 1)
            pid002_path.write_text(tampered_pid002, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "ASME VIII violation"):
                project_unit5a_plant_to_edi_canonical_world(p)
            pid002_path.write_text(orig_pid002, encoding="utf-8")

            # Fail-closed tamper: mutating parent_tag in equipment-master.json must break XML parity
            master_path = p / "equipment-master.json"
            orig_master_text = master_path.read_text(encoding="utf-8")
            tampered = json.loads(orig_master_text)
            tampered["instruments"][0]["parent_tag"] = "R-5101"
            master_path.write_text(json.dumps(tampered), encoding="utf-8")
            with self.assertRaises(ValueError):
                project_unit5a_plant_to_edi_canonical_world(p)

            # Fail-closed tamper: mutating major equipment design envelope must break XML chamber parity
            tampered_eq = json.loads(orig_master_text)
            tampered_eq["major_equipment"][0]["design_pressure_barg"] = 999.0
            master_path.write_text(json.dumps(tampered_eq), encoding="utf-8")
            with self.assertRaises(ValueError):
                project_unit5a_plant_to_edi_canonical_world(p)

            # Fail-closed guard: PSV protecting an equipment item with no piping segment on sheet must raise ValueError
            from generators.unit5a_dexpi_builder import _build_generic_sheet, _sheet_definitions

            s1 = _sheet_definitions()["510-PID-001"]
            with self.assertRaises(ValueError):
                _build_generic_sheet(
                    sheet_no="510-PID-001",
                    sheet_idx="1",
                    title="Feed section",
                    equipment_defs=s1["equipment_defs"],
                    valve_defs=s1["valve_defs"],
                    opc_defs=s1["opc_defs"],
                    tee_defs={},
                    tee_nodes={},
                    line_defs=[],
                    sheet_instruments=[],
                    sheet_psvs=[
                        {
                            "tag": "PSV-TEST-01",
                            "protects_tag": "D-5101",
                            "set_pressure_barg": 10.0,
                            "sheet": "510-PID-001",
                        }
                    ],
                )

    def test_committed_edi_proof_evidence_integrity(self):
        ev = verify_committed_evidence(DEFAULT_EVIDENCE_PATH)
        self.assertTrue(ev["passed"])
        self.assertEqual(ev["edi_controlled_publication_proof"]["mandatory_findings_count"], 0)
        self.assertEqual(ev["edi_controlled_publication_proof"]["instrument_node_count"], 143)
        self.assertEqual(ev["edi_controlled_publication_proof"]["relief_valve_node_count"], 30)
        self.assertEqual(ev["edi_controlled_publication_proof"]["instrument_parent_edge_count"], 143)

        # Unconditionally verify a fresh plant/ build matches committed plant_file_digests (CI-safe)
        with tempfile.TemporaryDirectory() as td:
            fresh_build = build_unit5a_plant_slice(Path(td) / "plant")
            self.assertEqual(fresh_build["files"], ev["plant_file_digests"])

        # Fail-closed tamper check on committed evidence digest
        with tempfile.TemporaryDirectory() as td:
            bad_path = Path(td) / "bad_evidence.json"
            bad_ev = copy.deepcopy(ev)
            bad_ev["edi_controlled_publication_proof"]["mandatory_findings_count"] = 1
            bad_path.write_text(json.dumps(bad_ev), encoding="utf-8")
            with self.assertRaises(ValueError):
                verify_committed_evidence(bad_path)

    def test_live_edi_execution_when_sibling_available(self):
        found_siblings, _unavail = discover_sibling_repos()
        if "edi" not in found_siblings:
            self.skipTest("The local EDI repository is unavailable")
        ev = verify_committed_evidence(DEFAULT_EVIDENCE_PATH)
        live = run_unit5a_plant_and_edi_proof(edi_repo_dir=found_siblings["edi"])
        self.assertTrue(live["passed"])
        self.assertEqual(live["plant_file_digests"], ev["plant_file_digests"])
        self.assertEqual(live["edi_controlled_publication_proof"]["mandatory_findings_count"], 0)
        self.assertEqual(live["edi_controlled_publication_proof"]["instrument_node_count"], 143)
        self.assertEqual(live["edi_controlled_publication_proof"]["relief_valve_node_count"], 30)
        self.assertEqual(live["edi_controlled_publication_proof"]["instrument_parent_edge_count"], 143)
        self.assertTrue(all(live["edi_controlled_publication_proof"]["negative_controls"].values()))


if __name__ == "__main__":
    unittest.main()
