"""Execute the World Model v2 negative controls (issue 264).

Each control must make its test fail on a changed copy and pass again after the change is
undone, and the failing run must print the text that ties it to the control's claim. The
runner itself is checked with controls that must be reported as faulty.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import wm2_mutation_controls as controls
from verification.crosshair import report

REQUIRED = {
    "cutoff-strict-comparison", "fold-dropped", "offset-check-dropped", "hidden-prefix-moved",
    "unknown-key-injected", "additional-properties-leak", "timeout-accepted-as-pass",
    "unfinished-check-passes-gate", "crosshair-cutoff-strict-comparison",
    "crosshair-hidden-prefix-rule-widened", "crosshair-unfinished-check-passes-gate",
    "parser-accepts-naive-timestamp", "naive-timestamp-accepted", "pattern-accepts-trailing-newline",
    "source-revision-keys-open", "uncovered-instant-accepted", "self-approval-allowed",
    "self-approval-by-letter-case", "denied-authorization-binds", "prohibited-proposal-approvable",
    "saved-unfinished-row-reported-stale", "quint-timeout-recorded-as-failure",
    "replay-timeout-recorded-as-failure", "skipped-second-test-accepted", "denial-reason-optional",
    "replay-script-time-limit-recorded-as-failure", "replay-script-hides-its-time-limit",
}


class NegativeControls(unittest.TestCase):
    def test_every_control_fails_when_changed_and_passes_when_restored(self):
        names = [control.name for control in controls.CONTROLS]
        self.assertEqual(len(names), len(set(names)))
        self.assertLessEqual(REQUIRED, set(names))
        self.assertTrue(all(control.expect.strip() for control in controls.CONTROLS))
        before = subprocess.check_output(["git", "status", "--porcelain"], cwd=controls.ROOT)
        with tempfile.TemporaryDirectory() as logs:
            results = controls.run_all(evidence=Path(logs))
            saved = sorted(path.name for path in Path(logs).iterdir())
            for name in names:
                changed = (Path(logs) / f"{name}.changed.log").read_text(encoding="utf-8")
                restored = (Path(logs) / f"{name}.restored.log").read_text(encoding="utf-8")
                self.assertIn("outcome code: 3 ", changed, name)
                self.assertIn("outcome code: 0 ", restored, name)
                expect = next(control.expect for control in controls.CONTROLS if control.name == name)
                self.assertIn(expect, changed, name)
                self.assertNotIn(expect, restored.split("\n\n", 1)[1], name)
        self.assertEqual(saved, sorted(f"{name}.{stage}.log" for name in names for stage in ("changed", "restored")))
        self.assertEqual(set(results), set(names))
        for name, problem in results.items():
            with self.subTest(control=name):
                self.assertEqual(problem, "")
        self.assertEqual(subprocess.check_output(["git", "status", "--porcelain"], cwd=controls.ROOT), before)

    def test_the_runner_reports_a_control_that_proves_nothing(self):
        first = controls.CONTROLS[0]
        faulty = {
            "found 0": replace(first, old="this text is not in the file"),
            # A change that alters no behaviour leaves the test passing.
            r"did not fail by assertion on the changed copy \(exit 0\)":
                replace(first, old='VISIBLE = "VISIBLE"', new='VISIBLE = "VISIBLE"  # same value'),
            # A change that breaks the syntax stops the test from running, which is not a failed assertion.
            r"did not fail by assertion on the changed copy \(exit [14]\)":
                replace(first, new="return ingested_micros <= cutoff_micros +"),
            # A test that fails for a reason other than the control's claim does not count.
            "does not print 'text the failing run never prints'":
                replace(first, expect="text the failing run never prints"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp)
            controls.make_copy(copy)
            for message, control in faulty.items():
                with self.subTest(expected=message):
                    self.assertRegex(controls.run_control(control, copy), message)
            self.assertEqual(controls.run_control(first, copy), "")
            symbolic = next(control for control in controls.CONTROLS if control.crosshair)
            # CrossHair confirms every condition when the change alters no behaviour.
            same = replace(symbolic, old='VISIBLE = "VISIBLE"', new='VISIBLE = "VISIBLE"  # same value')
            self.assertRegex(controls.run_control(same, copy), r"changed copy \(exit 0\)")
            # A counterexample for another property does not count for the named one.
            other = replace(symbolic, test="prop_fall_back_fold_boundary")
            self.assertRegex(controls.run_control(other, copy), r"changed copy \(exit 4\)")

    def crosshair_arguments(self, copy: Path, module: str) -> list[str]:
        """The command the runner starts for the module, without starting it."""
        unfinished = subprocess.CompletedProcess([], 0, b"", b"")
        with patch.object(controls.subprocess, "run", return_value=unfinished) as run:
            self.assertEqual(controls.run_crosshair(copy, module, "prop")[0], controls.DID_NOT_RUN)
        return run.call_args.args[0]

    def test_crosshair_gets_the_time_that_the_gate_gives_the_module(self):
        gate = {spec.stem: spec.timeout for spec in report.load_inventory() if spec.stem.startswith("check_wm2_")}
        self.assertGreater(len(set(gate.values())), 1, "one limit for all proves nothing")
        for module, timeout in gate.items():
            with self.subTest(module=module):
                self.assertIn(f"--per_condition_timeout={timeout}", self.crosshair_arguments(controls.ROOT, module))

    def test_the_time_comes_from_the_copy_and_is_a_positive_whole_number(self):
        with tempfile.TemporaryDirectory() as tmp:
            contracts = Path(tmp) / "verification/crosshair/contracts.toml"
            contracts.parent.mkdir(parents=True)
            contracts.write_text("[check_wm2_runtime]\ntimeout = 7\n", encoding="utf-8")
            self.assertIn("--per_condition_timeout=7", self.crosshair_arguments(Path(tmp), "check_wm2_runtime"))
            for text in ("[check_wm2_runtime]\n", "check_wm2_runtime = 60\n", "[check_other]\ntimeout = 60\n",
                         *(f"[check_wm2_runtime]\ntimeout = {value}\n" for value in ("0", "-5", "true", "60.0", '"60"'))):
                with self.subTest(contracts=text), self.assertRaisesRegex(ValueError, "invalid timeout for check_wm2_runtime"):
                    contracts.write_text(text, encoding="utf-8")
                    controls.crosshair_timeout(Path(tmp), "check_wm2_runtime")


if __name__ == "__main__":
    unittest.main()
