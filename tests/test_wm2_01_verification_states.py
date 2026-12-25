"""INCONCLUSIVE, TIMEOUT and UNSUPPORTED in ppc-verification/1 (issue 264, ADR-0098).

Property ``WM2-VER-01``: each of the three results stays distinct in the report, is never
accepted, and keeps every gate that holds one from passing.
"""
from __future__ import annotations

import io
import itertools
import json
import os
from contextlib import redirect_stdout
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from scripts import quint_checks as quint
from scripts import verification_report as report

BLOCKING = ("INCONCLUSIVE", "TIMEOUT", "UNSUPPORTED")


def expected_outcome(rejected, blocked, missing, exit_code, is_stale, omitted):
    """The gate rule written as a table, independent of the code under test."""
    if is_stale:
        return "stale"
    if rejected > 0:
        return "failed"
    if blocked > 0:
        return "INCONCLUSIVE"
    if exit_code != 0 or missing > 0:
        return "failed"
    return "passed with omissions" if omitted else "passed"


class GateOutcome(unittest.TestCase):
    def test_the_gate_rule_on_every_small_input(self):
        counts = (0, 1, 2)
        for case in itertools.product(counts, counts, counts, (0, 1, 79), (False, True), (False, True)):
            with self.subTest(case=case):
                outcome = report.gate_outcome(*case)
                self.assertEqual(outcome, expected_outcome(*case))
                if case[1]:
                    self.assertNotIn(outcome, {"passed", "passed with omissions"})

    def test_a_blocking_row_is_never_accepted(self):
        self.assertEqual(report.BLOCKING, frozenset(BLOCKING))
        keys = ("kernel", "crosshair", "dreal", "unit5a-edi-live", "po-audit-archive", "po03_mutant_order")
        for status, key, gate in itertools.product(BLOCKING, keys, ("checks", "quint")):
            row = {"status": status, "reason": "The search did not finish", "input_sha256": {}}
            self.assertFalse(report.accepted(gate, key, row), (status, key, gate))


class ReportStates(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(report, "ROOT", self.root))
        self.enterContext(patch.dict(os.environ, {"GITHUB_ACTIONS": "false"}))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.object(report, "git", side_effect=self.git))
        self.enterContext(patch.object(report, "tree_digest", return_value="d" * 64))
        (self.root / "model").write_bytes(b"first")

    def git(self, *args):
        if "--git-path" in args:
            return str(self.root / "runs")
        return "a" * 40 if "HEAD" in args else ""

    def store(self, path, key, status, reason="The search did not finish"):
        report.record(path, key, status=status, tool="Python", version="3.12",
                      command=["python3", "-m", "unittest"], inputs=report.input_hashes(["model"]),
                      started_ns=time.monotonic_ns(), reason=reason)

    def test_each_result_stays_distinct_and_fails_the_gate(self):
        for status in BLOCKING:
            with self.subTest(status=status):
                path = report.start("checks", ["first", "second"])
                self.store(path, "first", "passed", "")
                self.store(path, "second", status)
                self.assertNotEqual(report.finish(path, 0), 0)
                saved = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(saved["status"], "INCONCLUSIVE")
                self.assertEqual(saved["results"]["second"]["status"], status)
                self.assertEqual(saved["blocked_claims"], {"second": status})
                text = report.summary(saved)
                self.assertIn(f"| second | {status} |", text)
                self.assertIn("| first | passed |", text)
                self.assertIn(f"- second · {status}", text)
                self.assertIn("supports no claim", text)
                again = report.read_saved(path)
                self.assertEqual(again["recorded_status"], "INCONCLUSIVE")
                self.assertEqual(again["results"]["second"]["recorded_status"], status)

    def test_a_failure_outranks_an_unfinished_check_and_keeps_both_rows(self):
        path = report.start("checks", ["first", "second"])
        self.store(path, "first", "failed")
        self.store(path, "second", "TIMEOUT")
        self.assertNotEqual(report.finish(path, 0), 0)
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "failed")
        self.assertEqual(saved["blocked_claims"], {"second": "TIMEOUT"})

    def test_a_clean_run_has_no_open_claims(self):
        path = report.start("checks", ["first"])
        self.store(path, "first", "passed", "")
        self.assertEqual(report.finish(path, 0), 0)
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((saved["status"], saved["blocked_claims"]), ("passed", {}))
        self.assertNotIn("supports no claim", report.summary(saved))

    def test_an_unfinished_check_needs_a_reason(self):
        for status in BLOCKING:
            path = report.start("checks", ["first"])
            with self.subTest(status=status), self.assertRaisesRegex(ValueError, "needs a reason"):
                self.store(path, "first", status, "")

    def test_an_optional_check_cannot_use_an_unfinished_result_as_a_skip(self):
        path = report.start("checks", ["dreal"])
        self.store(path, "dreal", "UNSUPPORTED", "The solver cannot express this query")
        self.assertNotEqual(report.finish(path, 0), 0)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["status"], "INCONCLUSIVE")


class QuintTimeout(unittest.TestCase):
    def test_a_solver_time_limit_is_recorded_as_timeout(self):
        label = next(iter(quint.MODELS))
        for raised, expected in ((subprocess.TimeoutExpired(["quint"], 600), "TIMEOUT"),
                                 (subprocess.CalledProcessError(2, ["quint"]), "failed")):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as work, \
                    patch.object(quint.subprocess, "run", side_effect=raised), \
                    patch.object(quint.evidence, "record") as record:
                with self.assertRaises(subprocess.SubprocessError):
                    quint.run_case(Path(work) / "run.json", Path(work), ["quint"], quint.QUINT_VERSION, label, 8)
                self.assertEqual(record.call_count, 1)
                self.assertEqual(record.call_args.kwargs["status"], expected)
                self.assertTrue(record.call_args.kwargs["reason"])


if __name__ == "__main__":
    unittest.main()
