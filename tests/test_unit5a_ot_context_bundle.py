"""Tests for ADR-0081 Step 3: Unit 5A `ot/`, `context/`, `bundle_manifest.json`, ICE v1.2.0, and ECE v1.0.0 proofs."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
import unittest
import zipfile
import zlib

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject
import yaml

from evaluations.unit5a_bundle_proof import (
    DEFAULT_EVIDENCE_PATH,
    discover_tar_repo,
    run_unit5a_full_bundle_proof,
    verify_committed_evidence,
)
from evaluations.wp7a_sibling_runtime_interop import discover_sibling_repos
from generators.unit5a_dexpi_builder import build_unit5a_plant_slice
from generators.unit5a_ot_context_bundle import (
    STANDARD_R2_ENV_PATH,
    _scan_unit5a_file_for_leaks,
    project_native_observation_for_ice,
    write_unit5a_ot_slice,
)
from generators.unit5a_plant_spec import build_unit5a_equipment_master


class TestUnit5AOtContextBundleAndProofs(unittest.TestCase):
    def test_ice_mapping_covers_all_143_pid_instruments_and_many_to_one_aic5102(self):
        with tempfile.TemporaryDirectory(prefix="u5a-ot-test-") as td:
            td_path = Path(td)
            p_dir = td_path / "plant"
            o_dir1 = td_path / "ot1"
            o_dir2 = td_path / "ot2"
            build_unit5a_plant_slice(p_dir)
            r1 = write_unit5a_ot_slice(p_dir, o_dir1)
            r2 = write_unit5a_ot_slice(p_dir, o_dir2)
            self.assertEqual(r1["files"], r2["files"])

            mapping_doc = yaml.safe_load((o_dir1 / "unit5a-ice-mapping.yaml").read_text(encoding="utf-8"))
            self.assertEqual(mapping_doc["schema_version"], "1.0.0")
            self.assertEqual(mapping_doc["contract_release"], "mapping-contracts-v1.2.0")

            metrics = mapping_doc["metrics"]
            self.assertEqual(len(metrics), 144)

            master = build_unit5a_equipment_master()
            expected_inst_tags = {i["tag"] for i in master["instruments"]}
            mapped_drawing_tags = {m["drawing_tag"] for m in metrics}
            self.assertEqual(mapped_drawing_tags, expected_inst_tags)
            self.assertEqual(len(mapped_drawing_tags), 143)

            # Every single metric must be drawing-backed and have a unique (equipment_id, sparkplug_metric_path)
            uns_keys = {(m["equipment_id"], m["sparkplug_metric_path"]) for m in metrics}
            self.assertEqual(len(uns_keys), 144)
            for m in metrics:
                self.assertEqual(m["drawing_provenance"], "drawing")
                self.assertEqual(m["enterprise"], "pearland-petroleum")
                self.assertEqual(m["area"], "area-hydrotreating")
                self.assertEqual(m["production_unit"], "dht-5a")
                self.assertEqual(len(m["sites"]), 1)
                site = m["sites"][0]
                self.assertEqual(site["plc_vendor"], "opc-ua")
                self.assertEqual(site["raw_representation"], "eu_float")
                self.assertIsNone(site["scale"])

            by_plc = {m["sites"][0]["plc_tag"]: m for m in metrics}
            # Frozen PPC Unit 5A OT tags
            self.assertEqual(by_plc["REFA.DHT.FI_5101.PV"]["drawing_tag"], "FI-5101")
            self.assertEqual(by_plc["REFA.DHT.FI_5101.PV"]["sites"][0]["source_unit"], "L71")
            self.assertEqual(by_plc["REFA.DHT.FI_5101.PV"]["unit"], "KGS")

            self.assertEqual(by_plc["REFA.DHT.AI_5102.PV"]["drawing_tag"], "AI-5102")
            self.assertEqual(by_plc["REFA.DHT.AI_5102.PV"]["sites"][0]["source_unit"], "P1")
            self.assertEqual(by_plc["REFA.DHT.AI_5102.PV"]["unit"], "P1")
            self.assertIn("1e-4", by_plc["REFA.DHT.AI_5102.PV"]["governance"]["definition"])

            # AIC-5102 many-to-one: .SP stays ppmw (projected P1 * 1e-4), .OP stays pct (P1)
            aic_sp = by_plc["REFA.DHT.AIC_5102.SP"]
            aic_op = by_plc["REFA.DHT.AIC_5102.OP"]
            self.assertEqual(aic_sp["drawing_tag"], "AIC-5102")
            self.assertEqual(aic_op["drawing_tag"], "AIC-5102")
            self.assertNotEqual(aic_sp["friendly_name"], aic_op["friendly_name"])
            self.assertNotEqual(aic_sp["sparkplug_metric_path"], aic_op["sparkplug_metric_path"])
            self.assertIn("ppmw", aic_sp["governance"]["definition"])
            self.assertIn("1e-4", aic_sp["governance"]["definition"])
            self.assertIn("Native unit pct", aic_op["governance"]["definition"])
            self.assertNotIn("1e-4", aic_op["governance"]["definition"])

            # Verify executable PPC pre-ICE projection helper on native units
            val_ai, unit_ai = project_native_observation_for_ice("REFA.DHT.AI_5102.PV", 9.2, "ppmw")
            self.assertAlmostEqual(val_ai, 0.00092, places=9)
            self.assertEqual(unit_ai, "P1")
            val_sp, unit_sp = project_native_observation_for_ice("REFA.DHT.AIC_5102.SP", 10.0, "ppmw")
            self.assertAlmostEqual(val_sp, 0.001, places=9)
            self.assertEqual(unit_sp, "P1")
            val_op, unit_op = project_native_observation_for_ice("REFA.DHT.AIC_5102.OP", 62.5, "pct")
            self.assertAlmostEqual(val_op, 62.5, places=9)
            self.assertEqual(unit_op, "P1")
            val_fi, unit_fi = project_native_observation_for_ice("REFA.DHT.FI_5101.PV", 40.0, "t/day")
            self.assertAlmostEqual(val_fi, 40.0, places=9)
            self.assertEqual(unit_fi, "L71")

    def test_container_leak_scanner_catches_flatedecode_pdf_stream_and_docx_zip_marker(self):
        probe_marker = "SYNTH_PROBE_HIDDEN_LEAK_TOKEN_99182"
        with tempfile.TemporaryDirectory(prefix="u5a-leak-neg-") as td:
            td_path = Path(td)
            # 1) Plant marker inside a FlateDecode-compressed non-page PDF StreamObject
            pdf_path = td_path / "planted_stream.pdf"
            writer = PdfWriter()
            writer.add_blank_page(width=200, height=200)
            hidden_stream = DecodedStreamObject()
            hidden_stream.set_data(f"non-page hidden stream {probe_marker}".encode("utf-8"))
            hidden_stream[NameObject("/Filter")] = NameObject("/FlateDecode")
            hidden_stream._data = zlib.compress(f"non-page hidden stream {probe_marker}".encode("utf-8"))
            ref = writer._add_object(hidden_stream)
            writer._root_object[NameObject("/HiddenAuditStream")] = ref
            with pdf_path.open("wb") as fh:
                writer.write(fh)
            pdf_hits, pdf_mode = _scan_unit5a_file_for_leaks(pdf_path, markers=(probe_marker,))
            self.assertEqual(pdf_mode, "decompressed_container_v2")
            self.assertIn(probe_marker, pdf_hits)

            # 2) Plant plain AND base64-encoded markers inside compressed DOCX ZIP XML attributes
            import base64

            b64_marker = base64.b64encode(probe_marker.encode("utf-8")).decode("ascii")
            docx_path = td_path / "planted_attr.docx"
            with zipfile.ZipFile(docx_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(
                    "word/document.xml",
                    f'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" custom="{b64_marker}"><w:body/></w:document>',
                )
            docx_hits, docx_mode = _scan_unit5a_file_for_leaks(docx_path, markers=(probe_marker,))
            self.assertEqual(docx_mode, "decompressed_container_v2")
            self.assertIn(probe_marker, docx_hits)

    def test_committed_step3_evidence_integrity_crosswalk_and_tamper_rejection(self):
        ev = verify_committed_evidence(DEFAULT_EVIDENCE_PATH)
        self.assertTrue(ev["passed"])
        self.assertEqual(ev["timestamp_basis"], "logical")
        self.assertEqual(ev["zero_leak_scan"]["leaks"], 0)
        self.assertEqual(ev["slice_counts"]["total_files"], 30)
        self.assertEqual(ev["slice_counts"]["plant_files"], 8)
        self.assertEqual(ev["slice_counts"]["ot_files"], 1)
        self.assertEqual(ev["slice_counts"]["context_files"], 21)

        # Verify ECE decision -> P&ID & OT crosswalk resolves cleanly against plant master
        master = build_unit5a_equipment_master()
        valid_eq = {e["tag"] for e in master["major_equipment"]}
        valid_inst = {i["tag"] for i in master["instruments"]}
        valid_psv = {p["tag"] for p in master["psvs"]}
        valid_sheets = {f"510-PID-{i:03d}" for i in range(1, 6)}

        crosswalk = ev["context_summary"]["decision_to_pid_crosswalk"]
        for dec_id in (
            "TAR-5A-2025-LOOKBACK",
            "DEC-PPC-M11",
            "TAR-5A-2028-FREEZE",
            "TAR-5A-2028-POST-FREEZE-CR",
        ):
            self.assertIn(dec_id, crosswalk)
            entry = crosswalk[dec_id]
            self.assertTrue(entry["artifact_ids"])
            self.assertTrue(entry["pid_sheets"])
            self.assertTrue(set(entry["pid_sheets"]).issubset(valid_sheets))
            self.assertTrue(set(entry["equipment_tags"]).issubset(valid_eq))
            self.assertTrue(set(entry["instrument_tags"]).issubset(valid_inst))
            self.assertTrue(set(entry["psv_tags"]).issubset(valid_psv))

        # DEC-PPC-M11 must span 9 artifacts; TAR-5A-2028-FREEZE spans 17 pre-freeze artifacts (excluding DOC-EML-01)
        self.assertEqual(len(crosswalk["DEC-PPC-M11"]["artifact_ids"]), 9)
        self.assertIn("REFA.DHT.FI_5101.PV", crosswalk["DEC-PPC-M11"]["ot_tags"])
        self.assertEqual(len(crosswalk["TAR-5A-2028-FREEZE"]["artifact_ids"]), 17)
        self.assertNotIn("DOC-EML-01", crosswalk["TAR-5A-2028-FREEZE"]["artifact_ids"])
        self.assertEqual(crosswalk["TAR-5A-2028-POST-FREEZE-CR"]["artifact_ids"], ["DOC-EML-01"])
        self.assertIn("R-5101", crosswalk["DEC-PPC-M11"]["equipment_tags"])
        self.assertIn("FI-5101", crosswalk["DEC-PPC-M11"]["instrument_tags"])

        # Verify exact two-way equipment-to-envelope parity across ALL 18 documents in CI (Stage 1, 2, 3)
        from generators.unit5a_ot_context_bundle import (
            PINNED_TAR_DOCUMENTS_INDEX_SHA256,
            PINNED_TAR_STAGE1_STAGE3_SHA256,
            resolve_tar_document_file,
            validate_isolation_envelopes_for_equipment,
        )

        self.assertEqual(ev["source_input_digests"]["tar_documents_index_sha256"], PINNED_TAR_DOCUMENTS_INDEX_SHA256)
        per_doc_env = ev["context_summary"]["per_document_envelope_bindings"]
        self.assertEqual(len(per_doc_env), 18)
        for doc_id, row in sorted(per_doc_env.items()):
            validate_isolation_envelopes_for_equipment(
                doc_id=doc_id,
                equipment_tags=row["equipment_tags"],
                declared_envelopes=row["isolation_envelopes"],
            )
        # Negative controls: missing envelope, extra unbacked envelope, and unknown/misspelled tag must raise ValueError
        with self.assertRaisesRegex(ValueError, "missing envelopes"):
            validate_isolation_envelopes_for_equipment(
                doc_id="DOC-NEG-MISSING",
                equipment_tags=["K-5101"],
                declared_envelopes=["ENV-510-04"],
            )
        with self.assertRaisesRegex(ValueError, "extra envelopes"):
            validate_isolation_envelopes_for_equipment(
                doc_id="DOC-NEG-EXTRA",
                equipment_tags=["K-5101"],
                declared_envelopes=["ENV-510-03", "ENV-510-04"],
            )
        with self.assertRaisesRegex(ValueError, "unknown equipment tag"):
            validate_isolation_envelopes_for_equipment(
                doc_id="DOC-NEG-UNKNOWN",
                equipment_tags=["K-5101 "],
                declared_envelopes=[],
            )

        # Verify resolve_tar_document_file supports post-Step-5a vendored layout and fails closed when missing
        with tempfile.TemporaryDirectory(prefix="u5a-tar-layout-") as td:
            root = Path(td)
            scen_docs = root / "data" / "scenario" / "documents"
            up_docs = root / "data" / "upstream" / "unit5a-v1" / "context" / "documents"
            scen_docs.mkdir(parents=True)
            up_docs.mkdir(parents=True)
            sample = up_docs / "email-02-k5101-dry-gas-seal-late-add.eml"
            sample.write_text("synthetic", encoding="utf-8")
            self.assertEqual(resolve_tar_document_file(scen_docs, sample.name), sample.resolve())
            with self.assertRaises(FileNotFoundError):
                resolve_tar_document_file(scen_docs, "missing.eml")
        self.assertEqual(len(PINNED_TAR_STAGE1_STAGE3_SHA256), 10)
        from generators.unit5a_ot_context_bundle import TAR_STAGE1_STAGE3_SPECS

        eml02_note = TAR_STAGE1_STAGE3_SPECS["DOC-EML-02"]["crosswalk_note"]
        self.assertIn("vent filter skid", eml02_note.lower())
        self.assertIn("290", eml02_note)
        self.assertIn("68,150", eml02_note)
        self.assertNotIn("cartridge", eml02_note.lower())

        # Fail-closed tamper check on committed evidence digest
        with tempfile.TemporaryDirectory(prefix="u5a-bad-ev-") as td:
            bad_path = Path(td) / "bad.json"
            bad = copy.deepcopy(ev)
            bad["ece_live_proof"]["june_2026_cutoff"]["admitted_evidence_count"] = 10
            bad_path.write_text(json.dumps(bad), encoding="utf-8")
            with self.assertRaises(ValueError):
                verify_committed_evidence(bad_path)

    def test_live_full_bundle_ice_and_ece_when_siblings_and_r2_available(self):
        found_siblings, _ = discover_sibling_repos()
        tar_dir = discover_tar_repo()
        if not (
            "ice" in found_siblings
            and "ece" in found_siblings
            and tar_dir is not None
            and STANDARD_R2_ENV_PATH.is_file()
        ):
            self.skipTest("Live Step 3 proof requires sibling ICE/ECE/TAR repos and observable R2 env")

        ev = verify_committed_evidence(DEFAULT_EVIDENCE_PATH)
        with tempfile.TemporaryDirectory(prefix="u5a-cr5a007-") as td:
            out_dir = Path(td) / "unit5a-v1"
            live = run_unit5a_full_bundle_proof(
                ice_repo_dir=found_siblings["ice"],
                ece_repo_dir=found_siblings["ece"],
                tar_repo_dir=tar_dir,
                r2_env_path=STANDARD_R2_ENV_PATH,
                export_bundle_dir=out_dir,
            )
            self.assertTrue(live["passed"])
            self.assertEqual(live["bundle_files"], ev["bundle_files"])
            self.assertEqual(live["zero_leak_scan"]["leaks"], 0)
            self.assertEqual(live["ice_live_proof"]["mapped_metrics_count"], 144)
            self.assertEqual(live["ice_live_proof"]["unique_drawing_tags_count"], 143)
            self.assertEqual(live["ice_live_proof"]["retained_uns_topics_count"], 144)
            self.assertEqual(live["ece_live_proof"]["june_2026_cutoff"]["admitted_evidence_count"], 9)
            self.assertEqual(live["ece_live_proof"]["march_2028_cutoff"]["admitted_evidence_count"], 18)

            # Verify DOC-EML-02 semantic parity against CR-5A-007 (290 h, $68,150, vent filter skid; no stale 320 h / cartridge)
            cw = json.loads((out_dir / "context" / "timeline-crosswalk.json").read_text(encoding="utf-8"))
            ev_items = json.loads((out_dir / "context" / "evidence-items.json").read_text(encoding="utf-8"))
            eml02_cw = next(d for d in cw["documents"] if d["artifact_id"] == "DOC-EML-02")
            eml02_ev = next(e for e in ev_items if e["artifact_id"] == "DOC-EML-02")
            for text in (eml02_cw["title"], eml02_cw["summary"], eml02_cw["crosswalk_note"], eml02_ev["claim_text"]):
                self.assertIn("vent filter skid", text.lower())
                self.assertNotIn("cartridge", text.lower())
                self.assertNotIn("320", text)
            for text in (eml02_cw["summary"], eml02_cw["crosswalk_note"], eml02_ev["claim_text"]):
                self.assertIn("290", text)
                self.assertIn("68,150", text)


if __name__ == "__main__":
    unittest.main()
