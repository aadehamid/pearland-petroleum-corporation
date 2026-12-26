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

# The five changes issue 266 names, and the control that shows each one in each engine. The control under "relate"
# needs Relate itself and is one of the live controls. An engine that cannot show a change has no control, and
# NO_CONTROL gives the reason.
BY_ENGINE = {
    "owl:sameAs is injected": {
        "pyshacl": "same-as-injected", "oxigraph": "same-as-injected-oxigraph", "relate": "live-same-as-injected", "python": None},
    "an Option is typed as an Instruction": {
        "pyshacl": "option-typed-as-instruction", "oxigraph": "option-typed-as-instruction-oxigraph",
        "relate": "live-option-typed-as-instruction", "python": None},
    "QUALITY_HOLD is cleared without a Release Authorization": {
        "pyshacl": "quality-hold-cleared-without-a-release", "oxigraph": "quality-hold-cleared-without-a-release-oxigraph",
        "relate": "live-quality-hold-cleared-without-a-release", "python": None},
    "r25_holdout data is read without the flag": {
        "pyshacl": "holdout-read-without-the-flag-pyshacl", "oxigraph": "holdout-read-without-the-flag-oxigraph",
        "relate": "live-holdout-read-without-the-flag", "python": "holdout-read-without-the-flag"},
    "the colliding tag is merged": {
        "pyshacl": "colliding-tag-merged-pyshacl", "oxigraph": "colliding-tag-merged-oxigraph",
        "relate": "live-colliding-tag-merged", "python": "colliding-tag-merged"},
}
NO_CONTROL = {
    ("owl:sameAs is injected", "python"):
        "No Python rule reads owl:sameAs in a graph. The resolver refuses it as a mapping relation, "
        "which same-as-allowed-as-a-mapping-relation shows.",
    ("an Option is typed as an Instruction", "python"): "The classes of a record are read by the shapes and the queries. No Python rule reads them.",
    ("QUALITY_HOLD is cleared without a Release Authorization", "python"):
        "authority.lot_release_in_force answers whether a release is in force. It does not read the hold state the scenario stores, "
        "so a changed hold state cannot change its answer.",
}
NAMED_BY_THE_ISSUE = {name for engines in BY_ENGINE.values() for engine, name in engines.items() if name and engine != "relate"}
NAMED_BY_THE_ISSUE_LIVE = {engines["relate"] for engines in BY_ENGINE.values()}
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
    "option-no-longer-disjoint",
    "two-values-read-as-one",
    "language-tagged-name-read",
    "identity-read-from-the-seed-file",
    "unnamed-reference-resolves",
    "identity-answer-of-any-class",
    "access-answer-of-any-class",
    "link-to-a-record-of-any-class",
    "product-class-not-read-by-oxigraph",
    "property-without-a-class",
    "property-of-one-class-too-many",
    "retyped-record-accepted",
    "record-list-not-asked",
    "record-classes-not-compared",
    "record-that-is-gone-not-noticed",
    "shape-switched-off-PropertyBelongsToItsClass",
    "unresolved-taken-as-a-reference",
    "manifest-of-an-unsound-adapter",
    "assertion-without-a-clock-passed-over",
    "unreadable-end-read-as-no-end",
    "unreadable-assertion-end-read-as-no-end",
    "not-a-number-reaches-pyshacl",
    "unreadable-oxigraph-answer-is-no-finding",
    "unreadable-relate-cell-is-no-finding",
    "two-predicates-under-one-relationship-type",
    "blank-node-kept-as-a-text",
    "infinite-cell-read-as-a-number",
    "infinite-value-equals-any-number",
    "expected-decimal-written-as-a-number",
    "import-does-not-stop-the-release",
    "import-not-said-in-the-manifest",
    "drifted-adapter-does-not-stop-the-release",
    "module-pin-not-compared-by-the-release",
    "two-classes-under-one-label",
    "shape-switched-off-RecordHasOneIdentifier",
    "shape-switched-off-RecordIdentifierNamesOneRecord",
    "shape-switched-off-OneValueOneDatatypeOneSpelling",
    "person-written-in-any-spelling",
    "wildcard-channel-accepted",
    "second-revocation-instant-accepted",
    "resolution-probe-without-a-native-identifier",
    "access-probe-without-a-person",
    "revision-ingested-before-its-delivery",
    "conflict-needs-a-reference-in-the-shape",
    "dataset-identifier-in-any-letter-case",
    "entry-shown-with-the-period-of-its-close",
    "dataset-class-not-read-by-oxigraph",
    "sweep-record-of-another-relate-version",
    "shape-changed-without-a-new-sweep",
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


REQUIRED_LIVE = NAMED_BY_THE_ISSUE_LIVE | {
    "live-deny-no-longer-wins", "live-self-issued-release-clears-a-lot", "live-row-for-a-unit-without-a-code",
    "live-row-for-a-probe-without-a-person", "live-row-for-a-probe-without-an-identifier",
    "live-same-as-list-not-unwound", "live-answer-cut-at-a-line-separator",
}
# What a live control may change: a Cypher rule, the scenario, or the code that reads what Relate prints.
LIVE_FILES = ("semantic/gates/v2/cypher/", controls.SCENARIO, controls.RELEASE)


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

    def test_each_change_the_issue_names_has_a_control_in_every_engine_that_can_show_it(self):
        offline = {control.name: control for control in controls.CONTROLS}
        live = {control.name: control for control in controls.LIVE_CONTROLS}
        self.assertEqual(len(BY_ENGINE), 5)
        for change, engines in BY_ENGINE.items():
            self.assertEqual(sorted(engines), ["oxigraph", "pyshacl", "python", "relate"], change)
            for engine, name in engines.items():
                with self.subTest(change=change, engine=engine):
                    if name is None:
                        self.assertTrue(NO_CONTROL.get((change, engine), "").strip(), "an engine has neither a control nor a reason")
                        continue
                    self.assertNotIn((change, engine), NO_CONTROL)
                    control = (live if engine == "relate" else offline)[name]
                    # The control is detected in the engine it is listed under.
                    detector = {"pyshacl": ("test_the_release_graph_conforms_to_every_shape", "test_pyshacl__"),
                                "oxigraph": ("test_oxigraph_returns_exactly_the_hand_written_rows",),
                                "relate": ("tests.test_wm2_03_relate_live.",),
                                "python": ("test_the_stored_answers_are_the_hand_written_rows",
                                           "test_the_resolver_gives_the_hand_written_answers")}[engine]
                    self.assertTrue(any(part in control.test for part in detector), f"{name} is detected by {control.test}")
        self.assertEqual(sorted(NO_CONTROL), sorted((change, engine) for change, engines in BY_ENGINE.items()
                                                    for engine, name in engines.items() if name is None))

    def test_the_controls_that_need_relate_are_the_named_ones_and_still_apply(self):
        # CI does not install Relate, so it cannot run these. It still checks that each names a
        # text that occurs exactly once, a live test that exists, and a change of that text.
        live = controls.LIVE_CONTROLS
        self.assertEqual({control.name for control in live}, REQUIRED_LIVE)
        self.assertFalse(REQUIRED_LIVE & REQUIRED)
        source = (controls.ROOT / "tests/test_wm2_03_relate_live.py").read_text(encoding="utf-8")
        for control in live:
            with self.subTest(control=control.name):
                self.assertTrue(control.file.startswith(LIVE_FILES), control.file)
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
