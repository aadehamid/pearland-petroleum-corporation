"""Tests for ADR-0083 Unit 5A `unit5a-v2/` domain bundle extension and INFO-001 observable query guard."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from generators.unit5a_observable_query import (
    ObservableAccessError,
    Unit5AObservableReader,
    issue_principal_session_token,
)
from generators.unit5a_plant_spec import build_unit5a_equipment_master
from generators.unit5a_v2_domain_bundle import (
    UNIT5A_LP_DAILY_MARGIN_USD,
    build_unit5a_v2_bundle,
    verify_unit5a_v2_bundle,
)

TEST_SESSION_SECRET = "synthetic-ppc-unit5a-session-secret-for-tests"


class TestUnit5AV2DomainBundle(unittest.TestCase):
    def test_deterministic_bundle_build_manifest_pin_and_offline_mode(self):
        with tempfile.TemporaryDirectory(prefix="u5a-v2-det-") as td:
            out1 = Path(td) / "b1"
            out2 = Path(td) / "b2"
            m1 = build_unit5a_v2_bundle(out1)
            m2 = build_unit5a_v2_bundle(out2)

            self.assertEqual(m1["schema_version"], "2.0.0")
            self.assertEqual(m1["provenance"], "SYNTHETIC")
            self.assertEqual(m1["timestamp_basis"], "logical")
            self.assertEqual(m1["root_world_model_adr"], "ADR-0082")
            self.assertEqual(m1["bundle_contract_adr"], "ADR-0083")
            self.assertEqual(m1["zero_leak_receipt"]["leaks"], 0)
            self.assertEqual(m1["files"], m2["files"])
            self.assertEqual(len(m1["files"]), 4)

            check = verify_unit5a_v2_bundle(out1)
            self.assertTrue(check["passed"])
            self.assertEqual(check["verified_files"], 4)
            self.assertEqual(check["scan_mode"], "hidden_canaries_v2")

            # Offline consumer mode (scan_hidden_canaries=False) MUST fail closed without a manifest pin
            with self.assertRaises(ValueError):
                verify_unit5a_v2_bundle(out1, scan_hidden_canaries=False)

            # Offline consumer mode with manifest pin must NOT require hidden PPC files
            with mock.patch(
                "generators.unit5a_v2_domain_bundle.v2_forbidden_observable_markers",
                side_effect=FileNotFoundError("no hidden fixtures on downstream install"),
            ):
                offline_check = verify_unit5a_v2_bundle(
                    out1,
                    expected_manifest_sha256=check["manifest_sha256"],
                    scan_hidden_canaries=False,
                )
                self.assertTrue(offline_check["passed"])
                self.assertEqual(offline_check["scan_mode"], "observable_only_offline")

            with self.assertRaises(ValueError):
                verify_unit5a_v2_bundle(out1, expected_manifest_sha256="0" * 64)

            # Tamper detection on payload fails closed
            ot_path = out1 / "ot" / "unit5a-iow-telemetry-t12-t0.json"
            ot_path.write_text(ot_path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                verify_unit5a_v2_bundle(out1)

    def test_verify_rejects_empty_manifest_missing_slice_manifest_leak_and_cross_unit(self):
        with tempfile.TemporaryDirectory(prefix="u5a-v2-neg-") as td:
            b_empty = Path(td) / "empty"
            build_unit5a_v2_bundle(b_empty)
            m_empty = json.loads((b_empty / "bundle_manifest.json").read_text(encoding="utf-8"))
            m_empty["files"] = []
            (b_empty / "bundle_manifest.json").write_text(json.dumps(m_empty), encoding="utf-8")
            with self.assertRaises(ValueError):
                verify_unit5a_v2_bundle(b_empty)

            b_miss = Path(td) / "miss"
            build_unit5a_v2_bundle(b_miss)
            m_miss = json.loads((b_miss / "bundle_manifest.json").read_text(encoding="utf-8"))
            m_miss["files"] = m_miss["files"][:3]
            (b_miss / "bundle_manifest.json").write_text(json.dumps(m_miss), encoding="utf-8")
            with self.assertRaises(ValueError):
                verify_unit5a_v2_bundle(b_miss)

            b_unit = Path(td) / "crossunit"
            build_unit5a_v2_bundle(b_unit)
            people_path = b_unit / "people" / "unit5a-epg-roles.json"
            people_doc = json.loads(people_path.read_text(encoding="utf-8"))
            people_doc["unit_id"] = "4A"
            raw = (json.dumps(people_doc, indent=2, sort_keys=True) + "\n").encode("utf-8")
            people_path.write_bytes(raw)
            m_unit = json.loads((b_unit / "bundle_manifest.json").read_text(encoding="utf-8"))
            for e in m_unit["files"]:
                if e["path"] == "people/unit5a-epg-roles.json":
                    e["sha256"] = hashlib.sha256(raw).hexdigest()
                    e["byte_size"] = len(raw)
            (b_unit / "bundle_manifest.json").write_text(json.dumps(m_unit), encoding="utf-8")
            with self.assertRaises(ValueError):
                verify_unit5a_v2_bundle(b_unit)

            b_mleak = Path(td) / "mleak"
            build_unit5a_v2_bundle(b_mleak)
            m_leak = json.loads((b_mleak / "bundle_manifest.json").read_text(encoding="utf-8"))
            m_leak["notes"] = "pearland-petroleum-hidden/key.json"
            (b_mleak / "bundle_manifest.json").write_text(json.dumps(m_leak), encoding="utf-8")
            with self.assertRaises(ValueError):
                verify_unit5a_v2_bundle(b_mleak)

    def test_ot_slice_grounded_in_wm3_physics_and_canonical_instrument_ranges(self):
        master = build_unit5a_equipment_master()
        valid_eq = {e["tag"]: e for e in master["major_equipment"]}
        inst_by_tag = {i["tag"]: i for i in master["instruments"]}

        with tempfile.TemporaryDirectory(prefix="u5a-v2-ot-") as td:
            out = Path(td) / "v2"
            build_unit5a_v2_bundle(out)
            ot_doc = json.loads((out / "ot" / "unit5a-iow-telemetry-t12-t0.json").read_text(encoding="utf-8"))

            self.assertEqual(ot_doc["unit_id"], "5A")
            self.assertEqual(ot_doc["advisory_role"], "operating_context_only")
            self.assertEqual(len(ot_doc["timeline_months"]), 13)

            wabt_series = [s for s in ot_doc["asset_streams"] if s["equipment_tag"] == "R-5102"][0]["points"]
            wabts = [pt["value"] for pt in wabt_series]
            self.assertGreaterEqual(wabts[0], 335.0)
            self.assertLessEqual(wabts[-1], 385.0)
            self.assertTrue(all(b >= a for a, b in zip(wabts, wabts[1:])))
            self.assertGreater(wabts[-1], 380.0)

            for stream in ot_doc["asset_streams"]:
                self.assertIn(stream["equipment_tag"], valid_eq)
                eq = valid_eq[stream["equipment_tag"]]
                inst = inst_by_tag[stream["instrument_tag"]]
                self.assertEqual(inst["parent_tag"], stream["equipment_tag"])
                self.assertEqual(inst["unit"], stream["unit"])
                r_low, r_high = float(inst["range"][0]), float(inst["range"][1])
                self.assertEqual(stream["instrument_range"], [r_low, r_high])
                for lim_val in stream["limits"].values():
                    self.assertGreaterEqual(lim_val, r_low)
                    self.assertLessEqual(lim_val, r_high)
                for pt in stream["points"]:
                    self.assertGreaterEqual(pt["value"], r_low)
                    self.assertLessEqual(pt["value"], r_high)
                    if stream["unit"] == "bar":
                        self.assertLessEqual(pt["value"], float(eq["design_pressure_barg"]))
                    elif stream["unit"] == "degC":
                        self.assertLessEqual(pt["value"], float(eq["design_temp_c"]))
                if stream["nii_eligible_operating_context"]:
                    basis = float(eq["operating_pressure_barg"]) if stream["unit"] == "bar" else float(eq["operating_temp_c"])
                    for pt in stream["points"]:
                        self.assertAlmostEqual(pt["value"], basis, delta=max(1.0, basis * 0.05))
                    self.assertGreater(stream["limits"]["informational"], basis)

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
            self.assertTrue(any(po["lead_time_weeks"] >= 40 for po in erp["purchase_orders"]))
            self.assertGreaterEqual(len(erp["shadow_work_orders"]), 3)
            self.assertGreaterEqual(len(erp["historical_actuals_2025"]), 15)
            self.assertTrue(all(a.get("requirement_ref") == "31-n6" for a in erp["historical_actuals_2025"]))
            for po in erp["purchase_orders"]:
                if po["status"] == "On Hand":
                    self.assertNotEqual(po["promised_eta_utc"], po["lifecycle_events"][-1]["published_at_utc"])

            sched = json.loads((out / "schedule" / "unit5a-p6-baseline.json").read_text(encoding="utf-8"))
            self.assertAlmostEqual(
                sched["economics"]["lp_daily_outage_margin_usd"], UNIT5A_LP_DAILY_MARGIN_USD, places=2
            )
            self.assertEqual(sched["economics"]["planned_duration_days"], 28)
            activity_ids = {act["activity_id"] for act in sched["activities"]}
            for act in sched["activities"]:
                self.assertTrue(set(act["equipment_tags"]).issubset(valid_eq))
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
        self.reader = Unit5AObservableReader(self.bundle_dir, session_secret=TEST_SESSION_SECRET)
        self.planner_tok = issue_principal_session_token("principal-tar-planner", secret=TEST_SESSION_SECRET)
        self.manager_tok = issue_principal_session_token("principal-tar-manager", secret=TEST_SESSION_SECRET)
        self.contractor_tok = issue_principal_session_token("principal-contractor-mech", secret=TEST_SESSION_SECRET)

    def tearDown(self):
        self._td.cleanup()

    def test_allows_authenticated_unit5a_reads_within_cutoff(self):
        ot_rows = self.reader.query(
            session_token=self.planner_tok,
            requested_role="Planner",
            schema="historian",
            unit_id="5A",
            dataset="ot",
            as_of_utc="2028-04-01T23:59:59Z",
        )
        self.assertGreater(len(ot_rows), 0)
        erp_rows = self.reader.query(
            session_token=self.manager_tok,
            requested_role="TAR Manager",
            schema="evidence",
            unit_id="5A",
            dataset="erp",
            as_of_utc="2028-04-01T23:59:59Z",
        )
        self.assertGreater(len(erp_rows), 0)

    def test_rejects_out_of_scope_postgres_schemas_and_units(self):
        for forbidden_schema in ("workflow_state", "ctrm", "dagster", "silver_staging", "workflow_state.users"):
            with self.assertRaises(ObservableAccessError):
                self.reader.query(
                    session_token=self.planner_tok,
                    requested_role="Planner",
                    schema=forbidden_schema,
                    unit_id="5A",
                    dataset="ot",
                    as_of_utc="2028-04-01T23:59:59Z",
                )
        for forbidden_unit in ("4A", "4B", "1A", "ALL"):
            with self.assertRaises(ObservableAccessError):
                self.reader.query(
                    session_token=self.planner_tok,
                    requested_role="Planner",
                    schema="historian",
                    unit_id=forbidden_unit,
                    dataset="ot",
                    as_of_utc="2028-04-01T23:59:59Z",
                )

    def test_enforces_signed_session_and_blocks_forged_identity_or_contractor_escalation(self):
        # Forged / wrong-secret token rejected even for a known internal principal
        forged_tok = issue_principal_session_token("principal-tar-planner", secret="wrong-secret")
        with self.assertRaises(ObservableAccessError):
            self.reader.query(
                session_token=forged_tok,
                requested_role="Planner",
                schema="historian",
                unit_id="5A",
                dataset="ot",
                as_of_utc="2028-04-01T23:59:59Z",
            )
        # Signed-in contractor tampering with principal prefix fails HMAC verification
        tampered_tok = "principal-tar-planner:" + self.contractor_tok.split(":", 1)[1]
        with self.assertRaises(ObservableAccessError):
            self.reader.query(
                session_token=tampered_tok,
                requested_role="Planner",
                schema="historian",
                unit_id="5A",
                dataset="ot",
                as_of_utc="2028-04-01T23:59:59Z",
            )
        # Signed-in contractor requesting internal Planner role is denied
        with self.assertRaises(ObservableAccessError):
            self.reader.query(
                session_token=self.contractor_tok,
                requested_role="Planner",
                schema="historian",
                unit_id="5A",
                dataset="ot",
                as_of_utc="2028-04-01T23:59:59Z",
            )
        # Contractor using its granted Contractor Reviewer role sees schedule but NOT internal ERP or economics
        contractor_erp = self.reader.query(
            session_token=self.contractor_tok,
            requested_role="Contractor Reviewer",
            schema="evidence",
            unit_id="5A",
            dataset="erp",
            as_of_utc="2028-04-01T23:59:59Z",
        )
        self.assertEqual(contractor_erp, [])
        contractor_sched = self.reader.query(
            session_token=self.contractor_tok,
            requested_role="Contractor Reviewer",
            schema="evidence",
            unit_id="5A",
            dataset="schedule",
            as_of_utc="2028-04-01T23:59:59Z",
        )
        self.assertGreater(len(contractor_sched), 0)
        self.assertTrue(all(r["_section"] != "economics" for r in contractor_sched))

    def test_erp_po_replay_resolves_lifecycle_events_strictly_at_cutoff(self):
        # PO-REF-A-2027-0108 ordered 2027-06-01Z, received/kitted 2028-03-22Z
        at_order = self.reader.query(
            session_token=self.manager_tok,
            requested_role="TAR Manager",
            schema="evidence",
            unit_id="5A",
            dataset="erp",
            as_of_utc="2027-06-01T00:00:00Z",
        )
        po_at_order = [r for r in at_order if r.get("po_number") == "PO-REF-A-2027-0108"][0]
        self.assertEqual(po_at_order["status"], "Ordered")
        self.assertEqual(po_at_order["kitting_status"], "Not Kitted")
        self.assertEqual(len(po_at_order["lifecycle_events"]), 1)

        after_receipt = self.reader.query(
            session_token=self.manager_tok,
            requested_role="TAR Manager",
            schema="evidence",
            unit_id="5A",
            dataset="erp",
            as_of_utc="2028-03-22T00:00:00Z",
        )
        po_after = [r for r in after_receipt if r.get("po_number") == "PO-REF-A-2027-0108"][0]
        self.assertEqual(po_after["status"], "On Hand")
        self.assertEqual(po_after["kitting_status"], "Kitted")
        self.assertEqual(len(po_after["lifecycle_events"]), 2)

    def test_cutoff_invariance_no_future_totals_leaked_into_earlier_replays(self):
        early = self.reader.query(
            session_token=self.planner_tok,
            requested_role="Planner",
            schema="historian",
            unit_id="5A",
            dataset="ot",
            as_of_utc="2027-04-01T00:00:00Z",
        )
        self.assertGreater(len(early), 0)
        for stream in early:
            self.assertNotIn("cumulative_excursion_hours_t12_t0", stream)
            self.assertNotIn("recommended_scope_action", stream)
            self.assertEqual(len(stream["points"]), 1)
            self.assertEqual(stream["cumulative_excursion_hours_as_of"], 0)

        with tempfile.TemporaryDirectory(prefix="u5a-obs-inv-") as td2:
            b2 = Path(td2) / "unit5a-v2"
            build_unit5a_v2_bundle(b2)
            ot_p = b2 / "ot" / "unit5a-iow-telemetry-t12-t0.json"
            ot_doc = json.loads(ot_p.read_text(encoding="utf-8"))
            for s in ot_doc["asset_streams"]:
                s["points"][-1]["monthly_excursion_hours"] = 999
                s["cumulative_excursion_hours_t12_t0"] = 9999
            raw = (json.dumps(ot_doc, indent=2, sort_keys=True) + "\n").encode("utf-8")
            ot_p.write_bytes(raw)
            m_p = b2 / "bundle_manifest.json"
            m_doc = json.loads(m_p.read_text(encoding="utf-8"))
            for e in m_doc["files"]:
                if e["path"] == "ot/unit5a-iow-telemetry-t12-t0.json":
                    e["sha256"] = hashlib.sha256(raw).hexdigest()
                    e["byte_size"] = len(raw)
            m_p.write_text(json.dumps(m_doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            reader2 = Unit5AObservableReader(b2, session_secret=TEST_SESSION_SECRET)
            early2 = reader2.query(
                session_token=self.planner_tok,
                requested_role="Planner",
                schema="historian",
                unit_id="5A",
                dataset="ot",
                as_of_utc="2027-04-01T00:00:00Z",
            )
            self.assertEqual(early, early2)

    def test_no_toctou_disk_swap_and_schema_dataset_pairing(self):
        with self.assertRaises(ObservableAccessError):
            self.reader.query(
                session_token=self.planner_tok,
                requested_role="Planner",
                schema="evidence",
                unit_id="5A",
                dataset="ot",
                as_of_utc="2028-04-01T23:59:59Z",
            )
        before = self.reader.query(
            session_token=self.planner_tok,
            requested_role="Planner",
            schema="evidence",
            unit_id="5A",
            dataset="people",
            as_of_utc="2028-04-01T23:59:59Z",
        )
        (self.bundle_dir / "people" / "unit5a-epg-roles.json").write_text('{"tampered": true}', encoding="utf-8")
        after = self.reader.query(
            session_token=self.planner_tok,
            requested_role="Planner",
            schema="evidence",
            unit_id="5A",
            dataset="people",
            as_of_utc="2028-04-01T23:59:59Z",
        )
        self.assertEqual(before, after)
        with self.assertRaises(ValueError):
            Unit5AObservableReader(self.bundle_dir, session_secret=TEST_SESSION_SECRET)


if __name__ == "__main__":
    unittest.main()
