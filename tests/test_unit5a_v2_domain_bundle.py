"""Tests for ADR-0082 Unit 5A `unit5a-v2/` domain bundle extension and INFO-001 observable query guard."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from generators.unit5a_observable_query import (
    ObservableAccessError,
    Unit5AObservableReader,
)
from generators.unit5a_plant_spec import build_unit5a_equipment_master
from generators.unit5a_v2_domain_bundle import (
    UNIT5A_LP_DAILY_MARGIN_USD,
    build_unit5a_v2_bundle,
    verify_unit5a_v2_bundle,
)


class TestUnit5AV2DomainBundle(unittest.TestCase):
    def test_deterministic_bundle_build_and_manifest_integrity(self):
        with tempfile.TemporaryDirectory(prefix="u5a-v2-det-") as td:
            out1 = Path(td) / "b1"
            out2 = Path(td) / "b2"
            m1 = build_unit5a_v2_bundle(out1)
            m2 = build_unit5a_v2_bundle(out2)

            self.assertEqual(m1["schema_version"], "2.0.0")
            self.assertEqual(m1["provenance"], "SYNTHETIC")
            self.assertEqual(m1["timestamp_basis"], "logical")
            self.assertEqual(m1["root_world_model_adr"], "ADR-0082")
            self.assertEqual(m1["zero_leak_receipt"]["leaks"], 0)
            self.assertEqual(m1["files"], m2["files"])
            self.assertEqual(len(m1["files"]), 4)

            check = verify_unit5a_v2_bundle(out1)
            self.assertTrue(check["passed"])
            self.assertEqual(check["verified_files"], 4)

            # Tamper detection must fail closed
            ot_path = out1 / "ot" / "unit5a-iow-telemetry-t12-t0.json"
            ot_path.write_text(ot_path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                verify_unit5a_v2_bundle(out1)

    def test_ot_slice_grounded_in_wm3_physics_and_canonical_tags(self):
        master = build_unit5a_equipment_master()
        valid_eq = {e["tag"] for e in master["major_equipment"]}
        valid_inst = {i["tag"] for i in master["instruments"]}

        with tempfile.TemporaryDirectory(prefix="u5a-v2-ot-") as td:
            out = Path(td) / "v2"
            build_unit5a_v2_bundle(out)
            ot_doc = json.loads((out / "ot" / "unit5a-iow-telemetry-t12-t0.json").read_text(encoding="utf-8"))

            self.assertEqual(ot_doc["unit_id"], "5A")
            self.assertEqual(ot_doc["advisory_role"], "operating_context_only")
            self.assertEqual(ot_doc["provenance"], "SYNTHETIC")
            self.assertEqual(len(ot_doc["timeline_months"]), 13)
            self.assertEqual(ot_doc["timeline_months"][0]["label"], "T-12")
            self.assertEqual(ot_doc["timeline_months"][-1]["label"], "T-0")

            # Verify WM-3 reactor WABT aging is monotonic and stays within [335.0, 385.0] C
            wabt_series = [s for s in ot_doc["asset_streams"] if s["equipment_tag"] == "R-5102"][0]["points"]
            wabts = [pt["value"] for pt in wabt_series]
            self.assertGreaterEqual(wabts[0], 335.0)
            self.assertLessEqual(wabts[-1], 385.0)
            self.assertTrue(all(b >= a for a, b in zip(wabts, wabts[1:])))
            self.assertGreater(wabts[-1], 380.0)

            # Every asset stream and IOW limit must reference canonical Unit 5A tags
            for stream in ot_doc["asset_streams"]:
                self.assertIn(stream["equipment_tag"], valid_eq)
                self.assertIn(stream["instrument_tag"], valid_inst)
                self.assertTrue(stream["opc_ua_tag"].startswith("REFA.DHT."))
                self.assertIn(stream["iow_tier"], {"critical", "standard", "informational"})
                self.assertEqual(len(stream["points"]), 13)

            # At least two clean vessels eligible for HOIS-RP-103 / API 580 NII screening
            nii_candidates = [s for s in ot_doc["asset_streams"] if s["nii_eligible_operating_context"]]
            self.assertGreaterEqual(len(nii_candidates), 2)

    def test_erp_schedule_and_people_slices_grounding_and_economics(self):
        master = build_unit5a_equipment_master()
        valid_eq = {e["tag"] for e in master["major_equipment"]}

        with tempfile.TemporaryDirectory(prefix="u5a-v2-domains-") as td:
            out = Path(td) / "v2"
            build_unit5a_v2_bundle(out)

            erp = json.loads((out / "erp" / "unit5a-erpnext-projection.json").read_text(encoding="utf-8"))
            self.assertEqual(erp["site_code"], "SITE-REF-A")
            self.assertEqual(erp["erp_system"], "ERPNext v15.58.0")
            self.assertGreaterEqual(len(erp["items"]), 12)
            self.assertTrue(all(it["item_code"].startswith("REFA-U5A-") for it in erp["items"]))
            self.assertTrue(all(po["equipment_tag"] in valid_eq for po in erp["purchase_orders"]))
            # Must contain long-lead (>= 40 weeks) and shadow-scope ERP work orders
            self.assertTrue(any(po["lead_time_weeks"] >= 40 for po in erp["purchase_orders"]))
            self.assertGreaterEqual(len(erp["shadow_work_orders"]), 3)
            self.assertGreaterEqual(len(erp["historical_actuals_2025"]), 15)
            self.assertTrue(
                all(wo["equipment_tag"] in valid_eq for wo in erp["shadow_work_orders"])
            )

            sched = json.loads((out / "schedule" / "unit5a-p6-baseline.json").read_text(encoding="utf-8"))
            self.assertAlmostEqual(sched["economics"]["lp_daily_outage_margin_usd"], UNIT5A_LP_DAILY_MARGIN_USD, places=2)
            self.assertEqual(sched["economics"]["planned_duration_days"], 28)
            self.assertGreaterEqual(len(sched["activities"]), 24)
            self.assertGreaterEqual(len(sched["logistics_objects"]), 4)
            self.assertGreaterEqual(len(sched["permits"]), 6)
            for act in sched["activities"]:
                self.assertTrue(set(act["equipment_tags"]).issubset(valid_eq))
            activity_ids = {act["activity_id"] for act in sched["activities"]}
            for permit in sched["permits"]:
                self.assertIn(permit["equipment_tag"], valid_eq)
                self.assertIn(permit["activity_id"], activity_ids)

            people = json.loads((out / "people" / "unit5a-epg-roles.json").read_text(encoding="utf-8"))
            self.assertGreaterEqual(len(people["authorities"]), 6)
            self.assertGreaterEqual(len(people["contractors"]), 3)
            self.assertIn("boilermaker", people["craft_daily_caps"])

    def test_verify_rejects_planted_hidden_leak_marker(self):
        with tempfile.TemporaryDirectory(prefix="u5a-v2-leak-") as td:
            out = Path(td) / "v2"
            build_unit5a_v2_bundle(out)
            people_path = out / "people" / "unit5a-epg-roles.json"
            payload = json.loads(people_path.read_text(encoding="utf-8"))
            payload["leaked_ref"] = "pearland-petroleum-hidden/secret.json"
            raw = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
            people_path.write_bytes(raw)
            # Even if an attacker recomputes the manifest digest, zero-leak scan must still reject
            import hashlib
            manifest_path = out / "bundle_manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            for entry in manifest["files"]:
                if entry["path"] == "people/unit5a-epg-roles.json":
                    entry["sha256"] = hashlib.sha256(raw).hexdigest()
                    entry["byte_size"] = len(raw)
            manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                verify_unit5a_v2_bundle(out)


class TestUnit5AObservableQueryGuard(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="u5a-obs-guard-")
        self.bundle_dir = Path(self._td.name) / "unit5a-v2"
        build_unit5a_v2_bundle(self.bundle_dir)
        self.reader = Unit5AObservableReader(self.bundle_dir)

    def tearDown(self):
        self._td.cleanup()

    def test_allows_authorized_unit5a_reads_within_cutoff(self):
        ot_rows = self.reader.query(
            schema="historian",
            unit_id="5A",
            dataset="ot",
            reader_role="Planner",
            as_of_utc="2028-04-01T23:59:59Z",
        )
        self.assertGreater(len(ot_rows), 0)
        erp_rows = self.reader.query(
            schema="evidence",
            unit_id="5A",
            dataset="erp",
            reader_role="TAR Manager",
            as_of_utc="2028-04-01T23:59:59Z",
        )
        self.assertGreater(len(erp_rows), 0)

    def test_rejects_out_of_scope_postgres_schemas_and_tables(self):
        for forbidden_schema in ("workflow_state", "ctrm", "dagster", "silver_staging", "workflow_state.users"):
            with self.subTest(schema=forbidden_schema):
                with self.assertRaises(ObservableAccessError):
                    self.reader.query(
                        schema=forbidden_schema,
                        unit_id="5A",
                        dataset="ot",
                        reader_role="Planner",
                        as_of_utc="2028-04-01T23:59:59Z",
                    )

    def test_rejects_out_of_scope_refinery_units(self):
        for forbidden_unit in ("4A", "4B", "1A", "2A", "ALL"):
            with self.subTest(unit_id=forbidden_unit):
                with self.assertRaises(ObservableAccessError):
                    self.reader.query(
                        schema="historian",
                        unit_id=forbidden_unit,
                        dataset="ot",
                        reader_role="Planner",
                        as_of_utc="2028-04-01T23:59:59Z",
                    )

    def test_enforces_info001_wrong_role_and_restricted_contractor_role(self):
        with self.assertRaises(ObservableAccessError):
            self.reader.query(
                schema="historian",
                unit_id="5A",
                dataset="ot",
                reader_role="ExternalUnauthenticatedGuest",
                as_of_utc="2028-04-01T23:59:59Z",
            )
        # Contractor Reviewer is allowed on schedule/people public scopes but NOT on internal LP margin / ERP PO pricing
        contractor_erp = self.reader.query(
            schema="evidence",
            unit_id="5A",
            dataset="erp",
            reader_role="Contractor Reviewer",
            as_of_utc="2028-04-01T23:59:59Z",
        )
        self.assertEqual(contractor_erp, [])

    def test_enforces_info001_as_of_cutoff_strictly(self):
        # At T-6 (2027-10-15Z), only telemetry published <= 2027-10-15Z is visible; T-0 (2028-04-01Z) is blocked
        mid_rows = self.reader.query(
            schema="historian",
            unit_id="5A",
            dataset="ot",
            reader_role="Planner",
            as_of_utc="2027-10-15T00:00:00Z",
        )
        self.assertGreater(len(mid_rows), 0)
        for stream in mid_rows:
            for pt in stream["points"]:
                self.assertLessEqual(pt["published_at_utc"], "2027-10-15T00:00:00Z")
        # Before T-12 (2027-03-01Z), zero v2 points are visible
        early_rows = self.reader.query(
            schema="historian",
            unit_id="5A",
            dataset="ot",
            reader_role="Planner",
            as_of_utc="2027-03-01T00:00:00Z",
        )
        self.assertEqual(early_rows, [])

    def test_enforces_schema_dataset_pairing_and_manifest_integrity(self):
        with self.assertRaises(ObservableAccessError):
            self.reader.query(
                schema="evidence",
                unit_id="5A",
                dataset="ot",
                reader_role="Planner",
                as_of_utc="2028-04-01T23:59:59Z",
            )
        with self.assertRaises(ObservableAccessError):
            self.reader.query(
                schema="historian",
                unit_id="5A",
                dataset="erp",
                reader_role="Planner",
                as_of_utc="2028-04-01T23:59:59Z",
            )
        # Tampered manifest or slice fails closed on reader initialization
        (self.bundle_dir / "people" / "unit5a-epg-roles.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            Unit5AObservableReader(self.bundle_dir)


if __name__ == "__main__":
    unittest.main()
