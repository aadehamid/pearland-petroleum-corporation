"""Check the offline staffing comparison against the sealed issue and an independent Z3 model."""

import hashlib
import json
import math
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import z3
from ortools.sat.python import cp_model

from generators.unit5a_cpm import Window, simulate
from generators.unit5a_network import publish
from generators.unit5a_network_access import read_offline_network, read_offline_trial
from generators.unit5a_v2_domain_bundle import build_unit5a_v2_bundle
from intelligence.optimization import unit5a_schedule as tool

CUTOFF = datetime(2028, 3, 15, tzinfo=UTC)


class TestScheduleTool(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.source = Path(tmp.name) / "v2"
        cls.path = Path(tmp.name) / "network.json"
        build_unit5a_v2_bundle(cls.source)
        cls.pin = publish(cls.source, cls.path)
        cls.network, cls.plan = read_offline_trial(cls.path, source=cls.source, cutoff=CUTOFF)
        cls.issued = simulate(cls.network, cls.plan)
        cls.report = tool.compare(cls.source, cls.path, cutoff=CUTOFF)

    def starts(self):
        return {k: w.first for k, w in self.issued.windows.items()}

    def test_replay_is_deterministic_and_remains_a_trial(self):
        result = tool.compare(self.source, self.path, cutoff=CUTOFF)
        self.assertEqual(result, self.report)
        self.assertEqual(result["decision"], "REVIEW_REQUIRED")
        self.assertIsNone(result["release_authority"])
        self.assertEqual(result["classification"], "SCENARIO_ASSUMPTION")
        self.assertEqual(result["calculation"], "DERIVED")
        self.assertEqual(result["solver"]["name"], "OR-Tools CP-SAT")
        self.assertEqual(result["solver"]["version"], "9.15.6755")
        self.assertEqual(result["inputs"]["network_sha256"], self.pin)
        self.assertEqual(result["inputs"]["trial_input_sha256"], self.network["trial_input_sha256"])
        self.assertEqual(result["full_coverage_in_scope"], "INFEASIBLE")
        self.assertEqual(result["objective_status"], "OPTIMAL")
        self.assertEqual(result["issued_uncovered_person_shifts"], 722)
        self.assertEqual(result["candidate_uncovered_person_shifts"], 628)
        digest = result.pop("output_sha256")
        raw = json.dumps(result, separators=(",", ":"), sort_keys=True).encode()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), digest)
        for field in (
            "access_history",
            "offline_principals",
            "deliveries",
            "economics",
            "allowed_roles",
        ):
            self.assertNotIn(f'"{field}"', raw.decode())
        # The offline schedule reader must not widen the existing network projection.
        old = read_offline_network(
            self.path,
            expected_sha256=self.pin,
            source=self.source,
            role="Planner",
            cutoff=CUTOFF,
        )
        self.assertEqual(self.network, old)
        self.assertNotIn("activities", old)
        self.assertNotIn("economics", self.plan)

    def test_complete_winner_replays_all_work_and_holds(self):
        starts = self.starts()
        picked = {m["activity_id"]: m["candidate_shifts"][0] for m in self.report["changes"]}
        self.assertEqual(picked, {"ACT-5A-160": 35, "ACT-5A-220": 23})
        trial = simulate(self.network, self.plan, starts=starts | picked)
        self.assertEqual(trial.holds, self.issued.holds)
        self.assertEqual(trial.holds, self.report["open_reviews"])
        self.assertEqual(len(trial.holds), 10)
        self.assertEqual(trial.windows[self.network["handback_activity"]].last, 56)
        self.assertEqual(sum(sum(w.load.values()) for w in trial.windows.values()), 3644)
        for k, w in trial.windows.items():
            self.assertEqual(list(w.load.values()), list(self.issued.windows[k].load.values()))
        self.assertEqual(self.report["coverage_gaps"], trial.coverage_gaps)
        self.assertTrue(all(g["change"] <= 0 for g in trial.coverage_gaps))
        self.assertEqual({g["trade"] for g in trial.coverage_gaps if g["change"]}, {"boilermaker"})
        self.assertEqual(sum(g["change"] for g in trial.coverage_gaps), -94)
        self.assertEqual(sum(g["unfilled"] > 0 for g in trial.coverage_gaps), 19)

    def test_fixed_work_explains_why_full_coverage_is_impossible(self):
        result = self.report
        gaps = result["gaps_from_fixed_work_alone"]
        self.assertEqual(gaps[0], {"day": 1, "trade": "operator", "cap": 24, "demand": 28, "unfilled": 4})
        final = {(r["day"], r["trade"]): r["unfilled"] for r in result["coverage_gaps"]}
        for gap in gaps:
            self.assertLessEqual(gap["unfilled"], final[gap["day"], gap["trade"]])
        issued = tool.compare(self.source, self.path, cutoff=CUTOFF, max_moves=0)
        self.assertEqual(sum(g["unfilled"] for g in issued["gaps_from_fixed_work_alone"]), 722)
        central = CUTOFF.astimezone(timezone(timedelta(hours=-5)))
        self.assertEqual(tool.compare(self.source, self.path, cutoff=central), result)

    def test_replay_rejects_new_scaffold_sharing_even_when_the_holds_match(self):
        # All daily gaps pass and the total improves. Only a new scaffold overlap blocks this choice.
        starts = self.starts() | {"ACT-5A-090": 9, "ACT-5A-160": 35, "ACT-5A-220": 23}
        trial = simulate(self.network, self.plan, starts=starts)
        self.assertEqual(trial.holds, self.issued.holds)
        self.assertTrue(all(row["change"] <= 0 for row in trial.coverage_gaps))
        self.assertEqual(sum(row["unfilled"] for row in trial.coverage_gaps), 646)
        added = tool._shared_resources(self.network, trial) - tool._shared_resources(
            self.network, self.issued
        )
        self.assertEqual(added, {("SCF-5A-01", 20, "ACT-5A-090")})
        with (
            patch.object(tool, "_select", side_effect=[None, (starts, 646)]),
            self.assertRaisesRegex(ValueError, "shared resource"),
        ):
            tool.compare(self.source, self.path, cutoff=CUTOFF)

    def test_replay_rejects_a_lower_total_when_one_daily_gap_increases(self):
        starts = self.starts() | {"ACT-5A-220": 23}
        trial = simulate(self.network, self.plan, starts=starts)
        self.assertEqual(trial.holds, self.issued.holds)
        self.assertFalse(
            tool._shared_resources(self.network, trial) - tool._shared_resources(self.network, self.issued)
        )
        self.assertEqual(sum(row["unfilled"] for row in trial.coverage_gaps), 652)
        increases = [
            (row["trade"], row["day"], row["change"], row["unfilled"])
            for row in trial.coverage_gaps if row["change"] > 0
        ]
        self.assertEqual(increases, [("boilermaker", 17, 20, 24)])
        with (
            patch.object(tool, "_select", side_effect=[None, (starts, 652)]),
            self.assertRaisesRegex(ValueError, "shortfall"),
        ):
            tool.compare(self.source, self.path, cutoff=CUTOFF, max_moves=1)

    def test_fewer_changes_take_priority_over_shorter_delay(self):
        # Move x by six shifts or both y and z by two each. Both plans cover the work.
        choices = {
            key: {s: Window({s: n}, ()) for s in (1, later)}
            for key, n, later in (("x", 2, 7), ("y", 1, 3), ("z", 1, 3))
        }
        plan = tool._select(
            choices, dict.fromkeys(choices, "crew"), {"crew": 2}, [], 2,
            {k: [] for k in choices}, hard_caps=True,
        )
        self.assertEqual(plan, ({"x": 7, "y": 1, "z": 1}, 0))

    def test_solver_skips_the_first_open_day_if_it_would_add_a_resource_conflict(self):
        # x and z overload day one. y uses the same lift as x on day two.
        choices = {
            k: {i: Window({i: 1}, ()) for i in shifts}
            for k, shifts in {"x": [1, 3, 5], "y": [3], "z": [1]}.items()
        }
        args = (choices, {"x": "a", "y": "b", "z": "a"}, {"a": 1, "b": 1}, [], 1)
        lift = {"x": ["lift"], "y": ["lift"], "z": []}
        free, _ = tool._select(*args, lift | {"y": []}, hard_caps=True)
        shared, _ = tool._select(*args, lift, hard_caps=True)
        self.assertEqual((free["x"], shared["x"]), (3, 5))
        del choices["x"][5]
        self.assertIsNone(tool._select(*args, lift, hard_caps=True))

    def test_move_budget_can_change_which_start_is_best(self):
        for limit, gap, shifts in ((0, 722, []), (1, 662, [20]), (2, 628, [35, 23])):
            result = tool.compare(self.source, self.path, cutoff=CUTOFF, max_moves=limit)
            self.assertEqual(result["candidate_uncovered_person_shifts"], gap)
            self.assertEqual([m["candidate_shifts"][0] for m in result["changes"]], shifts)
            self.assertNotEqual(result["input_sha256"], self.report["input_sha256"])
        for bad in (-1, True, 1.5, 27):
            with self.assertRaises(ValueError):
                tool.compare(self.source, self.path, cutoff=CUTOFF, max_moves=bad)

    def test_bad_source_or_early_cutoff_never_reaches_solver(self):
        with patch.object(tool, "_select") as solve:
            with self.assertRaises(PermissionError):
                tool.compare(self.source, self.path, cutoff=CUTOFF - timedelta(microseconds=1))
            with self.assertRaises(ValueError):
                tool.compare(self.source, self.path, cutoff=CUTOFF.replace(tzinfo=None))
            with tempfile.TemporaryDirectory() as tmp:
                changed = Path(tmp) / "network.json"
                changed.write_bytes(self.path.read_bytes() + b" ")
                with self.assertRaises(ValueError):
                    tool.compare(self.source, changed, cutoff=CUTOFF)
            solve.assert_not_called()

    def test_combined_replay_rejects_missing_jobs_and_dependency_or_calendar_violations(
        self,
    ):
        starts = self.starts()
        for invalid in (
            {},
            starts | {"extra": 1},
            starts | {"ACT-5A-010": True},
            starts | {"ACT-5A-210": 25},
            starts | {"ACT-5A-260": 53},
            starts | {self.network["handback_activity"]: 58},
            starts | {"ACT-5A-080": 9},
            starts | {"ACT-5A-160": 32},
        ):
            with self.subTest(starts=invalid), self.assertRaises(ValueError):
                simulate(self.network, self.plan, starts=invalid)
        for option in (
            {"basis": "baseline"},
            {"delay": ("ACT-5A-220", 1)},
            {"loss": ("ACT-5A-080", 1, "night")},
        ):
            with self.assertRaises(ValueError):
                simulate(self.network, self.plan, starts=starts, **option)

    def test_solver_output_must_pass_the_full_replay(self):
        for proposed, score, limit, reason in (
            (self.starts(), 721, 0, "shortfall"),
            (self.starts() | {"ACT-5A-210": 26}, 722, 1, "unavailable shift"),
            (self.starts() | {"ACT-5A-220": 20}, 662, 0, "permitted number of changes"),
        ):
            with (
                self.subTest(reason=reason),
                patch.object(tool, "_select", side_effect=[None, (proposed, score)]),
                self.assertRaisesRegex(ValueError, reason),
            ):
                tool.compare(self.source, self.path, cutoff=CUTOFF, max_moves=limit)

    def test_inconsistent_coverage_status_is_an_error(self):
        for responses in ([(self.starts(), 722)], [None, None]):
            with (
                patch.object(tool, "_select", side_effect=responses),
                self.assertRaises(RuntimeError),
            ):
                tool.compare(self.source, self.path, cutoff=CUTOFF)

    def test_feasible_control_and_solver_limits(self):
        args = ({"x": {1: Window({1: 1}, ())}}, {"x": "crew"}, {"crew": 1}, [], 0, {"x": []})
        self.assertEqual(tool._select(*args, hard_caps=True), ({"x": 1}, 0))
        for status in (cp_model.UNKNOWN, cp_model.FEASIBLE, cp_model.MODEL_INVALID):
            with (
                patch.object(cp_model.CpSolver, "solve", return_value=status),
                self.assertRaises(RuntimeError),
            ):
                tool._select(*args, hard_caps=False)

    def test_demo_matches_sealed_inputs_and_forwards_the_move_limit(self):
        for limit in (None, 1):
            argv = ["schedule", "--demo", "--cutoff", "2028-03-15T00:00:00Z"]
            if limit is not None:
                argv.extend(["--max-moves", str(limit)])
            out = StringIO()
            with self.subTest(limit=limit), patch("sys.argv", argv), redirect_stdout(out):
                tool.main()
                expected = tool.compare(self.source, self.path, cutoff=CUTOFF, max_moves=limit)
                self.assertEqual(json.loads(out.getvalue()), expected)

    def test_cli_can_read_only_a_sealed_issue(self):
        argv = ["schedule", "--source", str(self.source), "--network", str(self.path)]
        out = StringIO()
        with (
            patch("sys.argv", argv + ["--cutoff", "2028-03-15T00:00:00Z"]),
            redirect_stdout(out),
        ):
            tool.main()
        self.assertEqual(json.loads(out.getvalue()), self.report)
        for extra in (
            [],
            ["--cutoff", "2028-03-15"],
            ["--cutoff", "2028-03-14T23:59:59Z"],
            ["--demo", "--cutoff", "2028-03-15T00:00:00Z"],
        ):
            out = StringIO()
            with (
                patch("sys.argv", argv + extra),
                redirect_stdout(out),
                redirect_stderr(StringIO()),
                self.assertRaises(SystemExit) as failure,
            ):
                tool.main()
            self.assertNotEqual(failure.exception.code, 0)
            self.assertFalse(out.getvalue())

    def test_z3_finds_no_better_staffing_count_or_tie_break_in_the_same_finite_domain(
        self,
    ):
        # Rebuild trade demand from the schedule, without CP-SAT variables or its objective weights.
        domain = self.report["inputs"]["allowed_starts"]
        expected = {
            90: (8, 34),
            160: (33, 35),
            190: (10, 27),
            220: (14, 33),
            230: (16, 21),
        }
        self.assertEqual(
            domain,
            {f"ACT-5A-{k:03}": list(range(a, b + 1)) for k, (a, b) in expected.items()},
        )
        self.assertEqual(math.prod(map(len, domain.values())), 174960)
        test = z3.Solver()
        test.set(timeout=30000)
        starts = {k: z3.Int(k) for k in domain}
        for k, options in domain.items():
            test.add(z3.Or([starts[k] == start for start in options]))
        prior = {(g["day"], g["trade"]): g["unfilled"] for g in self.network["coverage_gaps"]}
        gaps = []
        for day in range(1, 29):
            for trade, cap in self.network["daily_limits"].items():
                load = []
                for row in self.plan["activities"]:
                    if row["primary_craft"] != trade:
                        continue
                    key = row["activity_id"]
                    baseline = row["current_start_shift"]
                    for shift, n in self.issued.windows[key].load.items():
                        if key in starts:
                            proposed = starts[key] + shift - baseline
                            load.append(
                                z3.If(
                                    z3.Or(proposed == 2 * day - 1, proposed == 2 * day),
                                    n,
                                    0,
                                )
                            )
                        elif (shift + 1) // 2 == day:
                            load.append(n)
                excess = sum(load) - cap
                test.add(excess <= prior.get((day, trade), 0))
                gaps.append(z3.If(excess > 0, excess, 0))
        total = z3.Sum(gaps)
        original = self.starts()
        moves = z3.Sum([z3.If(t == original[k], 0, 1) for k, t in starts.items()])
        delay = z3.Sum([t - original[k] for k, t in starts.items()])
        # The unrestricted optimum uses two moves. It also covers every limit of two or more.
        for limit, expected_rank in ((0, (722, 0, 0)), (1, (662, 1, 6)), (None, (628, 2, 11))):
            with self.subTest(limit=limit):
                report = tool.compare(self.source, self.path, cutoff=CUTOFF, max_moves=limit)
                gap = report["candidate_uncovered_person_shifts"]
                count = len(report["changes"])
                elapsed = report["total_start_delay_shifts"]
                self.assertEqual((gap, count, elapsed), expected_rank)
                fixed = original | {m["activity_id"]: m["candidate_shifts"][0] for m in report["changes"]}
                budget = moves <= (len(starts) if limit is None else limit)
                same = z3.And([t == fixed[k] for k, t in starts.items()])
                rank = z3.And(total == gap, moves == count, delay == elapsed)
                self.assertEqual(test.check(budget, rank, same), z3.sat)
                self.assertEqual(test.check(budget, total < gap), z3.unsat)
                self.assertEqual(test.check(budget, total == gap, moves < count), z3.unsat)
                self.assertEqual(test.check(budget, total == gap, moves == count, delay < elapsed), z3.unsat)
                self.assertEqual(test.check(budget, rank, z3.Not(same)), z3.unsat)
