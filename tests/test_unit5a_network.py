"""Check a PPC planning assumption against both time frames of the sealed issue."""
from __future__ import annotations

import json
import tempfile
import unittest
from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from generators.unit5a_cpm import simulate, solve
from generators.unit5a_network import publish
from generators.unit5a_network_access import (
    read_offline_network,
    require_network_access,
    validate,
)
from generators.unit5a_v2_domain_bundle import build_unit5a_v2_bundle

PLANNER = ("principal-tar-planner", "Planner")
CUT = datetime(2028, 3, 15, tzinfo=UTC)


class TestNetwork(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.source = Path(tmp.name) / "v2"
        cls.path = Path(tmp.name) / "network.json"
        cls.history = build_unit5a_v2_bundle(cls.source)["access_history"]
        cls.pin = publish(cls.source, cls.path)
        cls.doc = json.loads(cls.path.read_bytes())
        cls.plan = json.loads((cls.source / "schedule/unit5a-p6-baseline.json").read_bytes())
        cls.rows = cls.plan["activities"]
        cls.people = json.loads((cls.source / "people/unit5a-epg-roles.json").read_bytes())

    def read(self, path=None, role="Planner", cutoff=CUT):
        return read_offline_network(path or self.path, expected_sha256=self.pin, source=self.source,
                            role=role, cutoff=cutoff)

    def test_one_release_and_no_overwrite(self):
        self.assertEqual(sha256(self.path.read_bytes()).hexdigest(), self.pin)
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "issue.json"
            self.assertEqual(publish(self.source, out), self.pin)
            self.assertEqual(self.path.read_bytes(), out.read_bytes())
            with self.assertRaises(FileExistsError):
                publish(self.source, out)
            out.write_bytes(out.read_bytes() + b" ")
            with self.assertRaises(ValueError):
                self.read(out)
        with self.assertRaises(ValueError):
            publish(self.source, self.source / "test.json")

    def test_all_three_receipts_are_required(self):
        with self.assertRaises(PermissionError):
            self.read(cutoff=datetime(2028, 3, 14, 23, 59, 59, tzinfo=UTC))
        with self.assertRaises(PermissionError):
            self.read(role="unissued")
        for key in ("network", "people", "schedule"):
            doc, history = deepcopy(self.doc), deepcopy(self.history)
            del (doc if key == "network" else history)["deliveries"][key]
            with self.subTest(key=key), self.assertRaises(PermissionError):
                require_network_access(doc, history, *PLANNER, CUT)
        visible = self.read(role="Contractor Reviewer")
        self.assertEqual(visible, self.read())
        for name in ("deliveries", "margin", "display_name", "receipt_id", "principal-", "lp_daily"):
            self.assertNotIn(name, json.dumps(visible))

    def test_replay_and_latest_starts_are_independent_of_reported_float(self):
        network = self.read()
        self.assertEqual(network["classification"], "SCENARIO_ASSUMPTION")
        self.assertIsNone(network["release_authority"])
        self.assertEqual(len(network["tasks"]), 26)
        for basis in ("baseline", "current"):
            plan = solve(network, self.plan, basis=basis)
            self.assertEqual(len(plan), 26)
            for row in self.rows:
                key = row["activity_id"]
                slot = plan[key]
                self.assertEqual((slot.first, slot.last),
                                 (row[basis + "_start_shift"], row[basis + "_finish_shift"]), key)
                self.assertEqual(set(slot.load.values()), {row["headcount_per_shift"]})
                self.assertEqual(slot.float_shifts == 0, row["is_critical"], key)
                # A forward-only perturbation tests the backward pass, including nights.
                for increment in (0, 1):
                    trial = simulate(network, self.plan, basis=basis, delay=(key, slot.float_shifts + increment)).windows
                    self.assertEqual(trial["ACT-5A-260"].last > 56, bool(increment), key)
            self.assertEqual(list(plan["ACT-5A-210"].load), [24, 26, 28])
            if basis == "current":
                self.assertEqual(plan["ACT-5A-140"].float_shifts, 5)
        self.assertEqual(next(r for r in self.rows if r["activity_id"] == "ACT-5A-140")["total_float_hours"], 12)

    def test_conditional_delays(self):
        absorbed = simulate(self.doc, self.plan, delay=("ACT-5A-140", 2)).windows
        self.assertEqual(absorbed["ACT-5A-160"].last, 42)
        self.assertEqual(absorbed["ACT-5A-260"].last, 56)
        moved = simulate(self.doc, self.plan, delay=("ACT-5A-100", 2)).windows
        self.assertEqual(moved["ACT-5A-260"].last, 58)
        night = simulate(self.doc, self.plan, delay=("ACT-5A-210", 1)).windows
        self.assertEqual(list(night["ACT-5A-210"].load), [26, 28, 30])
        with self.assertRaises(ValueError):
            solve(self.doc, {**self.plan, "activities": self.rows[:-1]})
        for delay in (("unissued", 1), ("ACT-5A-100", -1), ("ACT-5A-100", 1.5)):
            with self.assertRaises(ValueError):
                simulate(self.doc, self.plan, delay=delay)

    def test_reduced_coverage_moves_partial_and_full_handoffs(self):
        key = "ACT-5A-080"
        for rotation, finish in (("day", 57), ("night", 57), ("both", 58)):
            trial = simulate(self.doc, self.plan, loss=(key, 2, rotation)).windows
            self.assertEqual(sum(trial[key].load.values()), 80)
            self.assertEqual(trial["ACT-5A-260"].last, finish)
            if rotation == "both":
                self.assertEqual(trial[key].last, 15)
                self.assertEqual(trial["ACT-5A-100"].first, 10)
                self.assertEqual(trial["ACT-5A-130"].first, 16)
        for case in ((key, 4, "both"), (key, 6, "day"), (key, -1, "both"),
                     (key, 1, "all"), ("ACT-5A-100", 1, "both")):
            with self.assertRaises(ValueError):
                simulate(self.doc, self.plan, loss=case)

    def test_invalid_authored_inputs_fail_before_publication(self):
        def edits(doc):
            return (
                (doc["tasks"][0], "calendar_id", "absent"),
                (doc["tasks"][0], "resources", ["unissued"]),
                (doc["tasks"][0], "activity_id", "ACT-5A-020"),
                (doc["tasks"][0]["assignments"][0], "people", 1),
                (doc["tasks"][0]["assignments"][0], "trade", "welder"),
                (doc["tasks"][0]["assignments"][0], "rotation", "night"),
                (doc["tasks"][0]["assignments"][0], "crew_id", doc["tasks"][1]["assignments"][0]["crew_id"]),
                (doc["links"][0], "kind", "FF"),
                (doc["links"][0], "lag", -1),
                (doc["links"][0], "lag", 3),
                (doc["links"][0], "reason", ""),
                (doc["links"][0], "predecessor", "ACT-5A-260"),
                (doc["links"][0], "successor", "ACT-5A-999"),
                (doc, "tasks", doc["tasks"][:-1]),
                (doc, "links", doc["links"][:-1]),
                (doc, "links", doc["links"] + [doc["links"][0]]),
                (doc, "baseline_id", "wrong-event"),
                (doc, "published_at_utc", "2027-01-01T00:00:00Z"),
                (doc, "owner_role", "Unknown"),
                (doc, "release_authority", "auto"),
            )
        for index in range(len(edits(self.doc))):
            doc = deepcopy(self.doc)
            obj, field, value = edits(doc)[index]
            obj[field] = value
            with self.subTest(index=index, field=field), self.assertRaises(ValueError):
                validate(doc, self.plan, self.people)

    def test_sealed_inputs_are_checked_on_read(self):
        from shutil import copytree
        with tempfile.TemporaryDirectory() as td:
            source = copytree(self.source, Path(td) / "plan")
            for target in ("bundle_manifest.json", "schedule/unit5a-p6-baseline.json",
                           "erp/unit5a-erpnext-projection.json", "ot/unit5a-iow-telemetry-t12-t0.json",
                           "people/unit5a-epg-roles.json"):
                good = (source / target).read_bytes()
                (source / target).write_bytes(good + b" ")
                with self.subTest(target=target), self.assertRaises(ValueError):
                    read_offline_network(self.path, expected_sha256=self.pin, source=source,
                                  role=PLANNER[1], cutoff=CUT)
                (source / target).unlink()
                with self.subTest(missing=target), self.assertRaises(ValueError):
                    read_offline_network(self.path, expected_sha256=self.pin, source=source,
                                  role=PLANNER[1], cutoff=CUT)
                (source / target).write_bytes(good)

    def test_rehash_does_not_authorize_an_alternate_issue(self):
        def wrong_crew(d):
            d["tasks"][20]["assignments"][0]["rotation"] = "day"

        def forged_receipt(d):
            entry = d["deliveries"]["network"][d["published_at_utc"]]["receipts"]["Planner"]
            entry["available_at_utc"] = "2028-03-14T00:00:00Z"

        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "other.json"
            for mutate in (wrong_crew, forged_receipt, lambda d: d["links"].pop(),
                           lambda d: d["tasks"].pop(), lambda d: d["coverage_gaps"].clear(),
                           lambda d: d.update(id="OTHER"), lambda d: d.update(release_authority="auto")):
                doc = deepcopy(self.doc)
                mutate(doc)
                out.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")
                pin = sha256(out.read_bytes()).hexdigest()
                with self.subTest(pin=pin), self.assertRaises(ValueError):
                    read_offline_network(out, expected_sha256=pin, source=self.source,
                                 role=PLANNER[1], cutoff=CUT)

    def test_new_source_hashes_cannot_substitute_a_different_grant_history(self):
        from shutil import copytree
        with tempfile.TemporaryDirectory() as td:
            source = copytree(self.source, Path(td) / "replacement")
            manifest = source / "bundle_manifest.json"
            data = json.loads(manifest.read_bytes())
            data["access_history"]["grants"]["caller"] = data["access_history"]["grants"][PLANNER[0]]
            manifest.write_text(json.dumps(data))
            doc = {**self.doc, "source_manifest_sha256": sha256(manifest.read_bytes()).hexdigest()}
            path = Path(td) / "replacement.json"
            path.write_text(json.dumps(doc))
            for changed, pin in ((self.path, self.pin), (path, sha256(path.read_bytes()).hexdigest())):
                with self.assertRaises(ValueError):
                    read_offline_network(changed, expected_sha256=pin, source=source,
                                 role="Planner", cutoff=CUT)

    def test_trial_includes_missed_windows_and_operations_reviews(self):
        trial = simulate(self.doc, self.plan, loss=("ACT-5A-080", 2, "both"))
        conflicts = {(r["id"], r["activity_id"]): r["shifts"] for r in trial.holds if not r["existing"]}
        self.assertEqual(conflicts["PTW-5A-004", "ACT-5A-100"], [23, 24])
        self.assertEqual(conflicts["PTW-5A-003", "ACT-5A-130"], [20, 21, 22, 23, 24])
        self.assertEqual(conflicts["PATH-5A-01", "ACT-5A-130"], [24])
        self.assertEqual(conflicts["CR-5A-01", "ACT-5A-160"], [45])
        self.assertEqual(conflicts["LAY-5A-01", "ACT-5A-160"], [43, 44, 45])
        for identifier in ("PTW-5A-002", "RT-ZONE-5A-01", "SIMOPS-5A-01"):
            self.assertEqual(conflicts[identifier, "ACT-5A-210"], [30, 32, 34])
        night = simulate(self.doc, self.plan, delay=("ACT-5A-210", 1))
        self.assertTrue(any(h["id"] == "SIMOPS-5A-01" and h["shifts"] == [30]
                            and "2028-05-15" in h["reason"] for h in night.holds))
        self.assertTrue(all(h["reviewer"] for h in trial.holds))
        with self.assertRaises(ValueError):
            simulate(self.doc, {**self.plan, "permits": []}, delay=("ACT-5A-210", 1))

    def test_staffing_gaps_are_visible_without_postulating_more_people(self):
        from generators.unit5a_cpm import capacity_gaps
        demand = {}
        for row in self.rows:
            active = (self.plan["shift_reviews"][0]["active_shifts"] if row["activity_id"] == "ACT-5A-210"
                      else range(row["current_start_shift"], row["current_finish_shift"] + 1))
            for shift in active:
                key = (shift + 1) // 2, row["primary_craft"]
                demand[key] = demand.get(key, 0) + row["headcount_per_shift"]
        caps = self.people["craft_daily_caps"]
        expected = {(day, name): count - caps[name] for (day, name), count in demand.items() if count > caps[name]}
        published = self.read()["coverage_gaps"]
        self.assertEqual({(r["day"], r["trade"]): r["unfilled"] for r in published}, expected)
        self.assertTrue(expected)
        self.assertEqual(len(published), len(expected))
        trial = simulate(self.doc, self.plan, delay=("ACT-5A-100", 2)).windows
        self.assertTrue(all(row["day"] <= 28 for row in capacity_gaps(trial, self.rows, caps, 56)))
        changed = deepcopy(self.doc)
        changed["coverage_gaps"] = []
        with self.assertRaises(ValueError):
            validate(changed, self.plan, self.people)

    def test_no_artificial_shift_on_the_other_rotation(self):
        key = "ACT-5A-080"
        result = simulate(self.doc, self.plan, loss=(key, 4, "night")).windows
        self.assertEqual(list(result[key].load), [7, 9, 11, 13, 15])
        self.assertEqual(result["ACT-5A-100"].first, 10)
        changed = deepcopy(self.doc)
        link = next(r for r in changed["links"] if r.get("required_person_shifts"))
        link["required_person_shifts"] = 200
        with self.assertRaises(ValueError):
            validate(changed, self.plan, self.people)

    def test_change_is_bound_to_the_issued_network_and_schedule(self):
        altered = deepcopy(self.plan)
        altered["activities"][9]["current_finish_shift"] += 4
        with self.assertRaises(ValueError):
            solve(self.doc, altered)
        for field, value in (("area", "510-A"), ("primary_craft", "inspector")):
            altered = deepcopy(self.plan)
            altered["activities"][14][field] = value
            with self.assertRaises(ValueError):
                simulate(self.doc, altered, delay=("ACT-5A-150", 2))
        doc = deepcopy(self.doc)
        doc["links"] = [r for r in doc["links"] if r["successor"] != "ACT-5A-100" or r["kind"] != "SS"]
        with self.assertRaises(ValueError):
            simulate(doc, self.plan, loss=("ACT-5A-080", 2, "both"))

    def test_new_area_overlaps_are_visible_even_with_spare_float(self):
        for task, slip, added in [("ACT-5A-150", 2, [25, 26]), ("ACT-5A-170", 3, [24])]:
            changed = simulate(self.doc, self.plan, delay=(task, slip))
            holds = [h for h in changed.holds if h["id"] == "SIMOPS-5A-01" and h["activity_id"] == task
                     and not h["existing"]]
            with self.subTest(task=task):
                self.assertEqual([h["shifts"] for h in holds], [added])
                self.assertEqual(holds[0]["reviewer"], "Area Operations Authority")

    def test_capacity_comparison_and_late_work_include_all_trades(self):
        changed = simulate(self.doc, self.plan, delay=("ACT-5A-250", 6))
        late = {h["activity_id"]: h["shifts"] for h in changed.holds if h["id"] == self.plan["baseline_id"]}
        self.assertEqual(late["ACT-5A-250"], [57, 58, 59])
        self.assertEqual(late["ACT-5A-260"], [60, 61, 62])
        moved = simulate(self.doc, self.plan, delay=("ACT-5A-100", 2))
        previous = {(r["day"], r["trade"]): r["unfilled"] for r in self.doc["coverage_gaps"]}
        self.assertTrue(any(g["change"] > 0 for g in moved.coverage_gaps))
        for g in moved.coverage_gaps:
            self.assertEqual(g["unfilled"] - g["change"], previous.get((g["day"], g["trade"]), 0))
            self.assertGreaterEqual(g["unfilled"], 0)

    def test_covered_work_stays_in_the_isolation_review(self):
        for change in ({"delay": ("ACT-5A-100", 2)}, {"loss": ("ACT-5A-080", 2, "both")}):
            trial = simulate(self.doc, self.plan, **change)
            holds = [h for h in trial.holds if h["id"] == "LOTO-5A-ENV02"]
            self.assertEqual([(h["activity_id"], h["shifts"], h["reviewer"]) for h in holds],
                             [("ACT-5A-250", [54, 55], "Area Operations Authority")])
        trial = simulate(self.doc, self.plan, delay=("ACT-5A-100", 10))
        self.assertEqual({h["activity_id"] for h in trial.holds if h["id"] == "LOTO-5A-ENV02"},
                         {"ACT-5A-120", "ACT-5A-240", "ACT-5A-250"})

    def test_staffing_report_retains_cleared_shortages(self):
        trial = simulate(self.doc, self.plan, delay=("ACT-5A-180", 3))
        cleared = {g["day"]: (g["demand"], g["unfilled"], g["change"])
                   for g in trial.coverage_gaps if g["trade"] == "welder" and not g["unfilled"]}
        self.assertEqual(cleared, {11: (28, 0, -2), 12: (28, 0, -16)})
        baseline = simulate(self.doc, self.plan, basis="baseline")
        self.assertFalse(any(g["change"] for g in baseline.coverage_gaps))

    def test_moving_dates_never_closes_a_review(self):
        for task, slip, record, issued, now in (
            ("ACT-5A-020", 2, "ACT-5A-010", [3, 4], []),
            ("ACT-5A-020", 1, "ACT-5A-010", [3, 4], [4]),
            ("ACT-5A-150", 20, "SIMOPS-5A-01", [24], []),
        ):
            with self.subTest(task=task, slip=slip):
                trial = simulate(self.doc, self.plan, delay=(task, slip))
                retained = [h for h in trial.holds
                            if h["id"] == record and h["activity_id"] == task and h["existing"]]
                self.assertEqual(len(retained), 1)
                self.assertEqual((retained[0]["issued_shifts"], retained[0]["shifts"]), (issued, now))

    def test_issued_overlaps_and_sweep_conflicts_are_holds(self):
        trial = simulate(self.doc, self.plan)
        affected = {h["activity_id"]: h["shifts"] for h in trial.holds if h["id"] == "ACT-5A-010"}
        self.assertEqual(affected, {"ACT-5A-020": [3, 4], "ACT-5A-030": [4], "ACT-5A-040": [4]})
        overlaps = {h["activity_id"] for h in trial.holds if h["id"] == "SIMOPS-5A-01"}
        self.assertEqual(overlaps, {"ACT-5A-140", "ACT-5A-150", "ACT-5A-180", "ACT-5A-210"})

    def test_radiography_owners_and_issued_review_survive_an_expiry(self):
        key = "ACT-5A-210"
        expected = ["Area Operations Authority", "Process Safety Lead"]
        for trial, scheduled, expired in (
            (simulate(self.doc, self.plan), [24, 26, 28], []),
            (simulate(self.doc, self.plan, delay=(key, 1)), [26, 28], [30]),
            (simulate(self.doc, self.plan, loss=("ACT-5A-080", 2, "both")), [], [30, 32, 34]),
        ):
            with self.subTest(expired=expired):
                pending = [h for h in trial.holds if h["id"] == "SIMOPS-5A-01"]
                own = [h for h in pending if h["activity_id"] == key]
                existing, = [h for h in own if h["existing"]]
                self.assertEqual(existing["issued_shifts"], [24, 26, 28])
                self.assertEqual(existing["shifts"], scheduled)
                self.assertIn("24 to 28", existing["reason"])
                self.assertIn("no clearance", existing["reason"].lower())
                self.assertEqual([h["shifts"] for h in own if not h["existing"]], [expired] if expired else [])
                for item in pending:
                    self.assertEqual(item["reviewers"], expected)
                    self.assertEqual(item["reviewer"], "Area Operations Authority")

    def test_online_query_verifies_the_session_and_grants(self):
        from generators.unit5a_observable_query import (
            ObservableAccessError,
            Unit5AObservableReader,
            issue_principal_session_token,
        )
        identity = PLANNER[0]
        secret = self.source.parent.name
        reader = Unit5AObservableReader(self.source, session_secret=secret)
        valid = issue_principal_session_token(identity, secret=secret)
        args = {"path": self.path, "expected_sha256": self.pin, "requested_role": "Planner", "as_of_utc": CUT.isoformat()}
        self.assertEqual(reader.read_network(**args, session_token=valid), self.read())
        for token in (identity, valid + "0", issue_principal_session_token(identity, secret=secret + "x")):
            with self.subTest(token=token[-3:]), self.assertRaises(ObservableAccessError):
                reader.read_network(**args, session_token=token)
        revoked = Unit5AObservableReader(self.source, session_secret=secret, principal_grants={})
        with self.assertRaises(ObservableAccessError):
            revoked.read_network(**args, session_token=valid)
        with self.assertRaises(ObservableAccessError):
            reader.read_network(**{**args, "requested_role": "TAR Manager"}, session_token=valid)
