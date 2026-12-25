"""Execute the World Model v2 semantic release negative controls (issue 266).

Each control must make its test fail on a changed copy and pass again after the change is
undone, and the failing run must print the text that ties it to the control's claim. The
engine is tested with faulty controls in ``tests/test_wm2_01_mutation_controls.py``.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import subprocess
import tempfile
import unittest

from scripts import wm2_03_mutation_controls as controls
from scripts.wm2_mutation_controls import run_control

# The five changes issue 266 names, each in every engine that can show it.
NAMED_BY_THE_ISSUE = {
    "same-as-injected", "same-as-injected-oxigraph", "option-typed-as-instruction", "quality-hold-cleared-without-a-release",
    "holdout-read-without-the-flag", "holdout-read-without-the-flag-oxigraph", "holdout-read-without-the-flag-pyshacl",
    "colliding-tag-merged", "colliding-tag-merged-oxigraph",
}
# The controls that guard a rule no other control covers.
REQUIRED = NAMED_BY_THE_ISSUE | {
    "cypher-rule-changed-without-a-new-relate-run",
    "broken-gate-record-of-another-relate-version",
    "scenario-names-another-issuer-role",
    "committed-loss-report-stale",
    "class-closure-left-out",
    "ontology-mixed-into-the-release-graph",
    "conflict-passed-over",
    "unaccepted-mapping-resolves",
    "near-match-taken-as-identity",
    "mapping-resolves-outside-its-validity",
    "same-as-allowed-as-a-mapping-relation",
    "option-made-a-kind-of-decision",
    "upstream-ontology-imported",
    "step-correspondence-made-functional",
    "module-pin-drifts",
    "package-index-mirror-edited",
    "v1-adapter-edited",
    "self-issued-release-passes-the-shape",
    "ended-instruction-still-valid",
    "revision-ingested-after-the-cutoff-counts",
    "allow-wins-over-deny-oxigraph",
    "revoked-release-clears-a-lot-oxigraph",
    "self-issued-release-clears-a-lot-oxigraph",
    "consuming-process-shown-as-owner",
    "ancestry-read-backward",
    "unit-conversion-inverted",
    "half-revoked-allow-still-allows",
    "relate-record-reused-for-a-changed-graph",
    "relate-record-reused-for-a-changed-query",
    "changed-graph-rides-on-the-recorded-run",
    "unprojected-statement-not-listed",
    "shape-finding-does-not-stop-the-release",
    "committed-manifest-stale",
    "fork-entry-in-the-parent-close",
    "shape-switched-off-Gate1RelianceOnRevisionAvailableAtCutoff",
    "shape-switched-off-Gate2UsedNeedsRelianceLink",
    "shape-switched-off-Gate4OptionIsNoInstruction",
    "shape-switched-off-Gate5NoSameAs",
    "shape-switched-off-Gate5CollidingIdentifierStaysUnresolved",
    "shape-switched-off-Gate7PotentialExposureHasNoAmount",
    "shape-switched-off-Gate8CloseIncludesOnlyItsOwnLine",
}


REQUIRED_LIVE = {"live-deny-no-longer-wins", "live-holdout-read-without-the-flag", "live-self-issued-release-clears-a-lot"}


class NegativeControls(unittest.TestCase):
    def test_every_control_fails_when_changed_and_passes_when_restored(self):
        names = [control.name for control in controls.CONTROLS]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(REQUIRED, set(names))
        self.assertTrue(all(control.expect.strip() for control in controls.CONTROLS))
        before = subprocess.check_output(["git", "status", "--porcelain"], cwd=controls.ROOT)
        with tempfile.TemporaryDirectory() as logs:
            results = controls.run_all(evidence=Path(logs))
            saved = sorted(path.name for path in Path(logs).iterdir())
            for control in controls.CONTROLS:
                changed = (Path(logs) / f"{control.name}.changed.log").read_text(encoding="utf-8")
                restored = (Path(logs) / f"{control.name}.restored.log").read_text(encoding="utf-8")
                self.assertIn("outcome code: 3 ", changed, control.name)
                self.assertIn("outcome code: 0 ", restored, control.name)
                self.assertIn(control.expect, changed, control.name)
                self.assertNotIn(control.expect, restored.split("\n\n", 1)[1], control.name)
        self.assertEqual(saved, sorted(f"{name}.{stage}.log" for name in names for stage in ("changed", "restored")))
        for name, problem in results.items():
            with self.subTest(control=name):
                self.assertEqual(problem, "")
        self.assertEqual(subprocess.check_output(["git", "status", "--porcelain"], cwd=controls.ROOT), before)

    def test_the_controls_that_need_relate_are_the_named_ones_and_still_apply(self):
        # CI does not install Relate, so it cannot run these. It still checks that each names a
        # Cypher rule that occurs exactly once, a live test that exists, and a change of that rule.
        live = controls.LIVE_CONTROLS
        self.assertEqual({control.name for control in live}, REQUIRED_LIVE)
        self.assertFalse(REQUIRED_LIVE & REQUIRED)
        source = (controls.ROOT / "tests/test_wm2_03_relate_live.py").read_text(encoding="utf-8")
        for control in live:
            with self.subTest(control=control.name):
                self.assertTrue(control.file.startswith("semantic/gates/v2/cypher/"), control.file)
                self.assertEqual((controls.ROOT / control.file).read_text(encoding="utf-8").count(control.old), 1)
                self.assertNotEqual(control.old, control.new)
                self.assertTrue(control.expect.strip())
                module, case, test = control.test.rsplit(".", 2)
                self.assertEqual((module, case), ("tests.test_wm2_03_relate_live", "LiveRelateTests"))
                self.assertIn(f"    def {test}(self):", source)
        self.assertIn("tests/test_wm2_03_relate_live.py", controls.COPIED)

    def test_the_v1_adapter_in_the_working_tree_is_never_changed(self):
        self.assertIn("semantic", controls.COPIED)
        edited = [control for control in controls.CONTROLS if control.file == "semantic/adapters/epm.adapter.json"]
        self.assertEqual([control.name for control in edited], ["v1-adapter-edited"])
        before = (controls.ROOT / edited[0].file).read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp)
            controls.make_copy(copy)
            self.assertEqual(run_control(edited[0], copy), "")
            self.assertEqual((copy / edited[0].file).read_bytes(), before, "the copy was not restored")
        self.assertEqual((controls.ROOT / edited[0].file).read_bytes(), before)

    def test_a_control_that_proves_nothing_is_reported_on_this_copy_too(self):
        first = controls.CONTROLS[0]
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp)
            controls.make_copy(copy)
            self.assertRegex(run_control(replace(first, old="this text is not in the file"), copy), "found 0")
            same = replace(first, new=first.old + "# a comment changes no statement\n")
            self.assertRegex(run_control(same, copy), r"did not fail by assertion on the changed copy \(exit 0\)")
            other = replace(first, expect="text the failing run never prints")
            self.assertRegex(run_control(other, copy), "does not print 'text the failing run never prints'")
            self.assertEqual(run_control(first, copy), "")


if __name__ == "__main__":
    unittest.main()
