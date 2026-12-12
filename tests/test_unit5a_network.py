"""Check a PPC planning assumption against both time frames of the sealed issue."""
from __future__ import annotations

import json
import tempfile
import unittest
from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from generators.unit5a_cpm import solve
from generators.unit5a_network import publish, validate
from generators.unit5a_network_access import read_network, require_network_access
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

    def read(self, path=None, identity=PLANNER, cutoff=CUT):
        return read_network(path or self.path, expected_sha256=self.pin, source=self.source,
                            principal=identity[0], role=identity[1], cutoff=cutoff)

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
            self.read(identity=(PLANNER[0], "TAR Manager"))
        for key in ("network", "people", "schedule"):
            doc, history = deepcopy(self.doc), deepcopy(self.history)
            del (doc if key == "network" else history)["deliveries"][key]
            with self.subTest(key=key), self.assertRaises(PermissionError):
                require_network_access(doc, history, *PLANNER, CUT)
        visible = self.read(identity=("principal-contractor-mech", "Contractor Reviewer"))
        self.assertEqual(visible, self.read())
        for name in ("deliveries", "margin", "display_name", "receipt_id", "principal-", "lp_daily"):
            self.assertNotIn(name, json.dumps(visible))

    def test_replay_and_latest_starts_are_independent_of_reported_float(self):
        network = self.read()
        self.assertEqual(network["classification"], "SCENARIO_ASSUMPTION")
        self.assertIsNone(network["release_authority"])
        self.assertEqual(len(network["tasks"]), 26)
        for basis in ("baseline", "current"):
            plan = solve(network, self.rows, basis=basis)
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
                    trial = solve(network, self.rows, basis=basis, delay=(key, slot.float_shifts + increment))
                    self.assertEqual(trial["ACT-5A-260"].last > 56, bool(increment), key)
            self.assertEqual(list(plan["ACT-5A-210"].load), [24, 26, 28])
            if basis == "current":
                self.assertEqual(plan["ACT-5A-140"].float_shifts, 5)
        self.assertEqual(next(r for r in self.rows if r["activity_id"] == "ACT-5A-140")["total_float_hours"], 12)

    def test_conditional_delays(self):
        absorbed = solve(self.doc, self.rows, delay=("ACT-5A-140", 2))
        self.assertEqual(absorbed["ACT-5A-160"].last, 42)
        self.assertEqual(absorbed["ACT-5A-260"].last, 56)
        moved = solve(self.doc, self.rows, delay=("ACT-5A-100", 2))
        self.assertEqual(moved["ACT-5A-260"].last, 58)
        night = solve(self.doc, self.rows, delay=("ACT-5A-210", 1))
        self.assertEqual(list(night["ACT-5A-210"].load), [26, 28, 30])
        with self.assertRaises(ValueError):
            solve(self.doc, self.rows[:-1])
        for delay in (("unissued", 1), ("ACT-5A-100", -1), ("ACT-5A-100", 1.5)):
            with self.assertRaises(ValueError):
                solve(self.doc, self.rows, delay=delay)

    def test_reduced_coverage_moves_partial_and_full_handoffs(self):
        key = "ACT-5A-080"
        for rotation, finish in (("day", 57), ("night", 57), ("both", 58)):
            trial = solve(self.doc, self.rows, loss=(key, 2, rotation))
            self.assertEqual(sum(trial[key].load.values()), 80)
            self.assertEqual(trial["ACT-5A-260"].last, finish)
            if rotation == "both":
                self.assertEqual(trial[key].last, 15)
                self.assertEqual(trial["ACT-5A-100"].first, 10)
                self.assertEqual(trial["ACT-5A-130"].first, 16)
        for case in ((key, 4, "both"), (key, 6, "day"), (key, -1, "both"),
                     (key, 1, "all"), ("ACT-5A-100", 1, "both")):
            with self.assertRaises(ValueError):
                solve(self.doc, self.rows, loss=case)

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
                           "people/unit5a-epg-roles.json"):
                good = (source / target).read_bytes()
                (source / target).write_bytes(good + b" ")
                with self.subTest(target=target), self.assertRaises(ValueError):
                    read_network(self.path, expected_sha256=self.pin, source=source,
                                 principal=PLANNER[0], role=PLANNER[1], cutoff=CUT)
                (source / target).write_bytes(good)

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
        trial = solve(self.doc, self.rows, delay=("ACT-5A-100", 2))
        self.assertTrue(all(row["day"] <= 28 for row in capacity_gaps(trial, self.rows, caps, 56)))
        changed = deepcopy(self.doc)
        changed["coverage_gaps"] = []
        with self.assertRaises(ValueError):
            validate(changed, self.plan, self.people)

    def test_no_artificial_shift_on_the_other_rotation(self):
        key = "ACT-5A-080"
        result = solve(self.doc, self.rows, loss=(key, 4, "night"))
        self.assertEqual(list(result[key].load), [7, 9, 11, 13, 15])
        self.assertEqual(result["ACT-5A-100"].first, 10)
        changed = deepcopy(self.doc)
        link = next(r for r in changed["links"] if r.get("required_person_shifts"))
        link["required_person_shifts"] = 200
        with self.assertRaises(ValueError):
            validate(changed, self.plan, self.people)
