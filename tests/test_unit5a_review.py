"""The same published decision must survive a change of reader or delivery date."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from generators.unit5a_observable_query import Unit5AObservableReader, issue_principal_session_token
from generators.unit5a_v2_domain_bundle import TIMELINE_MONTHS, build_unit5a_v2_bundle, verify_unit5a_v2_bundle


class TestReviewEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        td = tempfile.TemporaryDirectory(prefix="u5a-evidence-")
        cls.addClassCleanup(td.cleanup)
        cls.bundle = Path(td.name)
        build_unit5a_v2_bundle(cls.bundle)
        cls.raw = verify_unit5a_v2_bundle(cls.bundle)["verified_docs"]
        cls.erp = cls.raw["erp/unit5a-erpnext-projection.json"]
        cls.schedule = cls.raw["schedule/unit5a-p6-baseline.json"]
        cls.reader = Unit5AObservableReader(cls.bundle, session_secret=td.name)
        cls.tokens = {
            role: issue_principal_session_token("principal-" + principal, secret=td.name)
            for role, principal in [("Planner", "tar-planner"), ("Contractor Reviewer", "contractor-mech")]
        }

    def rows(self, dataset="erp", cutoff="2028-04-01T00:00:00Z", role="Planner"):
        return self.reader.query(
            session_token=self.tokens[role], requested_role=role, schema="evidence",
            unit_id="5A", dataset=dataset, as_of_utc=cutoff,
        )

    def evidence(self, **kw):
        return {r["kind"]: r for r in self.rows(**kw) if r["_section"] == "review_records"}

    def test_calendar_is_not_a_freeze_or_an_early_schedule(self):
        jan = "2028-01-01T00:00:00Z"
        event = self.evidence(cutoff=jan)["calendar"]
        self.assertEqual(event["event_id"], "TAR-5A-2028")
        self.assertEqual(event["supersedes"]["planned_start"], "2028-10-01")
        self.assertEqual(event["freeze_target_utc"], "2028-03-15T23:59:59Z")
        self.assertIsNone(event["actual_freeze_utc"])
        self.assertNotIn("work_order", self.evidence(cutoff=jan))
        self.assertEqual(["economics"], [r["_section"] for r in self.rows("schedule", jan)])
        self.assertNotIn("header", {r["_section"] for r in self.rows("schedule", "2028-03-14T23:59:59Z")})
        for role in self.tokens:
            rows = self.rows("schedule", "2028-03-15T00:00:00Z", role)
            header, = [r for r in rows if r["_section"] == "header"]
            for key in ("baseline_id", "window_start_utc", "window_end_utc", "data_date_utc",
                        "calendars", "total_shifts", "shift_hours"):
                self.assertEqual(header[key], self.schedule[key])
            for key in ("window_start_utc", "window_end_utc", "calendar_id", "event_id"):
                self.assertEqual(event[key], header[key])
            self.assertNotIn("economics", header)
            self.assertNotIn("activities", header)
            self.assertEqual(sum(r["_section"] == "activities" for r in rows), 26)
        self.assertEqual(event["window_start_utc"], "2028-05-01T06:00:00Z")
        self.assertEqual(event["window_end_utc"], "2028-05-29T06:00:00Z")

    def test_cutoffs_do_not_disclose_a_future_review_or_grant_new_access(self):
        self.assertTrue(self.erp["review_records"])
        self.assertEqual({}, self.evidence(role="Contractor Reviewer"))
        self.assertNotIn("economics", {r["_section"] for r in self.rows("schedule", role="Contractor Reviewer")})
        for record in self.erp["review_records"]:
            with self.subTest(kind=record["kind"]):
                published = datetime.fromisoformat(record["published_at_utc"].replace("Z", "+00:00"))
                prior = (published - timedelta(seconds=1)).isoformat()
                self.assertNotIn(record["kind"], self.evidence(cutoff=prior))
                copy = self.evidence(cutoff=published.isoformat())[record["kind"]]
                self.assertEqual(copy, {**record, "_section": "review_records"})
                copy.clear()
                self.assertEqual(self.evidence()[record["kind"]]["provenance"], "SYNTHETIC")

    def test_scope_preserves_the_obligation_and_two_independent_cost_bases(self):
        records = self.evidence()
        repairs = records["repairs"]["entries"]
        self.assertEqual(len(repairs), 8)
        self.assertTrue(all(r["closed_by"] is None and r["installed_date"] is None for r in repairs))
        repair = next(r for r in repairs if r["repair_id"] == "TR-510-03")
        self.assertEqual((repair["request_id"], repair["page"]), ("WR-5A-0016", 1))
        self.assertEqual(records["repairs"]["source_id"], "DOC-PDF-04")
        challenge = records["challenge"]
        self.assertEqual((challenge["source_id"], challenge["page"]), ("DOC-PDF-02", 3))
        self.assertEqual(challenge["request_id"], "WR-5A-0171")
        self.assertIsNone(challenge["decision"])
        board = records["board"]
        self.assertEqual(board["source_id"], "DOC-PDF-05")
        pairs = {frozenset(d["request_ids"]) for d in board["duplicates"]}
        self.assertEqual(len(pairs), 9)
        self.assertIn(frozenset(("WR-5A-0020", "WR-5A-0016")), pairs)
        self.assertEqual(len(board["allocations"]), 16)
        self.assertEqual(sum(s["hours"] for s in board["allocations"]), 15704)
        self.assertEqual(sum(s["cost_usd"] for s in board["allocations"]), 3516800)
        self.assertEqual(board["worked_example"]["status"], "illustration_only")
        self.assertNotIn("board", self.evidence(cutoff="2027-11-05T18:59:59Z"))
        self.assertNotIn("challenge", self.evidence(cutoff="2027-09-17T16:29:59Z"))

    def test_issued_order_is_distinct_from_reservations_and_turnaround_outcomes(self):
        records = self.evidence()
        order = records["work_order"]
        self.assertEqual(order["equipment_tag"], "E-5101B")
        self.assertEqual(order["revision_id"], "WP-5A-E5101B-REV1")
        self.assertNotIn(order["record_id"], {r["erp_wo_id"] for r in self.erp["shadow_work_orders"]})
        self.assertEqual(order["request_ids"], ["WR-5A-0147"])
        self.assertEqual(order["drawing"], {"sheet": "510-PID-002", "revision": "1"})
        self.assertEqual(order["finding"]["actual_id"], "ACT-2025-04")
        self.assertIn(order["finding"]["step_id"], {s["step_id"] for s in order["steps"]})
        self.assertIsNone(order["finding"]["comparable_outcome_id"])
        self.assertEqual({x["activity_id"] for x in records["assignments"]["links"]},
                         {"ACT-5A-130", "ACT-5A-140", "ACT-5A-160"})
        by_order = {b["po_number"]: b for b in records["materials"]["lines"]}
        required = by_order["PO-REF-A-2027-0104"]
        optional = by_order["PO-REF-A-2028-0149"]
        self.assertEqual((required["required"], required["staged_qty"]), (True, 0))
        self.assertEqual((optional["required"], optional["staged_qty"]), (False, 1))
        self.assertEqual(required["need_at_utc"], "2028-05-17T06:00:00Z")
        self.assertNotIn("materials", self.evidence(cutoff="2028-03-19T23:59:59Z"))
        self.assertNotIn("assignments", self.evidence(cutoff="2028-03-01T00:00:00Z"))

    def test_shift_review_is_planning_only_and_keeps_its_geographic_extent(self):
        rows = self.rows("schedule")
        zone = next(r for r in rows if r.get("object_id") == "RT-ZONE-5A-01")
        self.assertEqual(zone["affected_areas"], ["510-C", "510-D"])
        self.assertEqual((zone["active_start_shift"], zone["active_end_shift"]), (24, 28))
        review, = [r for r in rows if r["_section"] == "shift_reviews"]
        self.assertEqual(review["resource_id"], zone["object_id"])
        self.assertEqual(review["baseline_id"], self.schedule["baseline_id"])
        self.assertEqual(review["status"], "review_required")
        self.assertEqual(review["route"]["activity_ids"], ["ACT-5A-130", "ACT-5A-160"])
        self.assertIsNone(review["clearance"])
        self.assertEqual(review["route"]["geometry"]["status"], "unverified")
        self.assertIsNone(review["route"]["geometry"]["clearance_envelope"])
        self.assertEqual(set(review["reviewers"]), {"Area Operations Authority", "Process Safety Lead"})

    def test_drills_stay_outside_intake_and_have_no_visible_answers(self):
        drills = self.evidence()["drills"]
        setup = drills["setup"]
        self.assertEqual(len(setup["users"]), 2)
        self.assertTrue(all(not u["id"].startswith("WR-") and not u["mandatory"] for u in setup["users"]))
        self.assertEqual(setup["hours"] * setup["rate_usd_h"], setup["cost_usd"])
        self.assertGreaterEqual(len(drills["tag_cases"]), 4)
        for case in drills["tag_cases"]:
            self.assertEqual(set(case), {"id", "title", "equipment_text", "area"})

    def test_invalid_references_are_rejected_even_with_recomputed_file_hashes(self):
        def record(doc, kind):
            return next(r for r in doc["review_records"] if r["kind"] == kind)

        from generators.unit5a_review import validate_review
        from generators.unit5a_v2_domain_bundle import build_unit5a_equipment_master
        master = build_unit5a_equipment_master()
        for prefix, problem, mutate in [
            ("erp", "drawing", lambda d: record(d, "work_order")["drawing"].update(sheet="510-PID-999")),
            ("erp", "material status", lambda d: record(d, "materials")["lines"][0].update(staged_qty=9)),
            ("erp", "activity scope", lambda d: record(d, "assignments")["links"][0].update(activity_id="ACT-5A-200")),
            ("erp", None, lambda d: record(d, "board")["allowed_roles"].append("Contractor Reviewer")),
            ("schedule", "exclusion review", lambda d: next(o for o in d["logistics_objects"]
             if o["object_id"] == "RT-ZONE-5A-01").update(affected_areas=["510-A"])),
            ("schedule", "calendar", lambda d: d.update(window_end_utc="2028-05-11T00:00:00Z")),
        ]:
            with self.subTest(layer=prefix, mutation=mutate), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                manifest = json.loads((self.bundle / "bundle_manifest.json").read_text())
                for entry in manifest["files"]:
                    path = root / entry["path"]
                    path.parent.mkdir(exist_ok=True)
                    doc = deepcopy(self.raw[entry["path"]])
                    if entry["path"].startswith(prefix + "/"):
                        mutate(doc)
                        if problem is not None:
                            with self.assertRaisesRegex(ValueError, problem):
                                validate_review(doc if prefix == "erp" else self.erp,
                                                doc if prefix == "schedule" else self.schedule,
                                                self.raw["people/unit5a-epg-roles.json"], master)
                    raw = (json.dumps(doc, sort_keys=True, indent=2) + "\n").encode()
                    path.write_bytes(raw)
                    entry.update(sha256=hashlib.sha256(raw).hexdigest(), byte_size=len(raw))
                (root / "bundle_manifest.json").write_text(json.dumps(manifest))
                with self.assertRaisesRegex(ValueError, "issued evidence revision"):
                    verify_unit5a_v2_bundle(root)

    def test_planning_allowances_use_hours_not_daily_positions(self):
        estimates = self.evidence()["estimate_basis"]
        self.assertEqual(estimates["currency"], "USD")
        self.assertEqual(estimates["budget_usd"], 22000000)
        self.assertEqual(len(estimates["crafts"]), 8)
        by_craft = {r["craft"]: r for r in estimates["crafts"]}
        self.assertEqual(by_craft["scaffolder"]["event_hours"], 6500)
        self.assertEqual(by_craft["scaffolder"]["rate_usd_h"], 195)
        self.assertIsNone(by_craft["crane_rigging"]["daily_trade"])
        self.assertIsNone(estimates["productive_hours_per_person"])
        self.assertEqual(estimates["authority"], "planning_only")
        self.assertTrue(all(x["daily_trade"] is None or x["daily_trade"] in
                            self.raw["people/unit5a-epg-roles.json"]["craft_daily_caps"]
                            for x in by_craft.values()))

    def test_calendar_and_scope_mismatches_stay_visible(self):
        rows = self.rows("schedule")
        disputed = {r["activity_id"]: r["boundary_review"] for r in rows if "boundary_review" in r}
        self.assertEqual(set(disputed), {"ACT-5A-040", "ACT-5A-050", "ACT-5A-060"})
        self.assertEqual(disputed["ACT-5A-040"]["register_scope"], "Recycle gas")
        self.assertEqual({r["status"] for r in disputed.values()}, {"reconcile_before_use"})
        self.assertEqual(len(TIMELINE_MONTHS), 13)
        for month, entry in enumerate(TIMELINE_MONTHS):
            cutoff = entry["timestamp_utc"]
            records = self.evidence(cutoff=cutoff)
            sections = {r["_section"] for r in self.rows("schedule", cutoff)}
            self.assertEqual("header" in sections, month == 12)
            self.assertEqual("activities" in sections, month == 12)
            self.assertEqual("shift_reviews" in sections, month == 12)
            self.assertEqual("work_order" in records, month >= 10)
            self.assertEqual("board" in records, month >= 8)
            self.assertEqual("challenge" in records, month >= 6)

    def test_issued_evidence_can_be_verified_without_the_world_model(self):
        from unittest.mock import patch
        pin = hashlib.sha256((self.bundle / "bundle_manifest.json").read_bytes()).hexdigest()
        with patch("generators.unit5a_v2_domain_bundle.build_unit5a_equipment_master",
                   side_effect=FileNotFoundError("producer only")):
            offline = verify_unit5a_v2_bundle(
                self.bundle, expected_manifest_sha256=pin, scan_hidden_canaries=False,
            )
            self.assertEqual(offline["verified_docs"], self.raw)

    def test_stripping_evidence_cannot_downgrade_an_issued_projection(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest = json.loads((self.bundle / "bundle_manifest.json").read_text())
            manifest.pop("evidence_revision")
            for entry in manifest["files"]:
                path = root / entry["path"]
                path.parent.mkdir(exist_ok=True)
                doc = deepcopy(self.raw[entry["path"]])
                for key in ("evidence_revision", "review_records", "shift_reviews"):
                    doc.pop(key, None)
                if "activities" in doc:
                    doc["activities"][0]["published_at_utc"] = "2027-01-01T00:00:00Z"
                raw = json.dumps(doc, indent=2, sort_keys=True).encode() + b"\n"
                path.write_bytes(raw)
                entry.update(sha256=hashlib.sha256(raw).hexdigest(), byte_size=len(raw))
            (root / "bundle_manifest.json").write_text(json.dumps(manifest))
            with self.assertRaises(ValueError):
                Unit5AObservableReader(root, session_secret=td)

    def test_planning_authority_spare_and_actual_scope(self):
        from generators.unit5a_review import validate_review
        from generators.unit5a_v2_domain_bundle import build_unit5a_equipment_master
        people = self.raw["people/unit5a-epg-roles.json"]
        order = self.evidence()["work_order"]
        approver, = [p for p in people["authorities"] if p.get("can_approve_planning_order")]
        self.assertEqual(order["approved_by"], approver["display_name"])
        self.assertEqual(order["approval_role"], "TAR Manager")
        self.assertLessEqual(people["published_at_utc"], order["approved_at_utc"])
        self.assertLessEqual(order["approved_at_utc"], order["published_at_utc"])
        self.assertIsNone(order["release_authority"])
        requirement = order["spare_requirement"]
        self.assertEqual(requirement["use"], "availability_only")
        self.assertIsNone(requirement["installation_disposition_id"])
        self.assertEqual(requirement["step_id"], "S30")
        spare = self.evidence()["materials"]["lines"][0]
        self.assertEqual(spare["basis_id"], requirement["id"])
        self.assertEqual(spare["item_code"], requirement["item_code"])
        self.assertEqual(self.evidence()["assignments"]["links"][1]["method_review"]["status"], "unresolved")
        broken = deepcopy(people)
        broken["authorities"] = [p for p in people["authorities"] if p != approver]
        with self.assertRaises(ValueError):
            validate_review(self.erp, self.schedule, broken, build_unit5a_equipment_master())

    def test_review_and_actual_intersections_are_distinct_from_contingent_transfers(self):
        from generators.unit5a_review import validate_review
        from generators.unit5a_v2_domain_bundle import build_unit5a_equipment_master
        r, = self.schedule["shift_reviews"]
        self.assertEqual((r["start_shift"], r["end_shift"], r["affected_areas"]), (24, 28, ["510-C", "510-D"]))
        self.assertEqual(r["calendar_id"], self.schedule["calendar_id"])
        self.assertEqual(r["activity_calendar_id"], "CAL-5A-NIGHT-RT")
        self.assertEqual(r["active_shifts"], [24, 26, 28])
        self.assertEqual([(a["activity_id"], a["start_shift"], a["end_shift"], a["permit_ids"])
                          for a in r["overlaps"]], [
            ("ACT-5A-140", 24, 28, ["PTW-5A-001"]), ("ACT-5A-150", 24, 24, []),
            ("ACT-5A-180", 24, 28, ["PTW-5A-005"]),
        ])
        self.assertEqual(r["route"]["overlapping_activity_ids"], [])
        self.assertEqual(r["route"]["next_transfer_shift"], 33)
        self.assertEqual(r["expires_at_utc"], "2028-05-15T06:00:00Z")
        edited = deepcopy(self.schedule)
        next(a for a in edited["activities"] if a["activity_id"] == "ACT-5A-150")["current_finish_shift"] = 25
        with self.assertRaisesRegex(ValueError, "overlap"):
            validate_review(self.erp, edited, self.raw["people/unit5a-epg-roles.json"], build_unit5a_equipment_master())

    def test_independent_workshop_limits_allow_a_craft_overrun(self):
        basis = self.evidence()["estimate_basis"]
        self.assertEqual(basis["capacity_basis"], "workshop_stress_test")
        hours = {craft["craft"]: craft["event_hours"] for craft in basis["crafts"]}
        self.assertEqual(sum(hours.values()), 50000)
        self.assertEqual(sum(r["event_hours"] * r["rate_usd_h"] for r in basis["crafts"]), 11802500)
        setups = self.evidence()["board"]["allocations"]
        for kind, trade, excess in [("scaffold", "scaffolder", 620), ("access", "crane_rigging", 1440)]:
            self.assertEqual(sum(a["hours"] for a in setups if a["kind"] == kind) - hours[trade], excess)
