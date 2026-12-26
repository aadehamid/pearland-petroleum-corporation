"""The negative controls of the Kimi author run, and each change that issue 269 names has one."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import subprocess
import tempfile
import unittest

from scripts import wm2_06_mutation_controls as controls
from scripts.wm2_mutation_controls import run_control

NAMED_BY_THE_ISSUE = {
    "future-token-accepted", "changed-digit-accepted", "thinking-text-accepted", "another-model-accepted",
    "missing-provenance-accepted", "rate-limit-changes-the-prompt",
}
REQUIRED = NAMED_BY_THE_ISSUE | {
    "future-number-accepted", "fallback-accepted", "other-effort-in-the-header", "other-effort-not-refused",
    "other-model-not-refused", "unrecorded-effort-accepted", "usage-record-model-not-read", "api-key-in-the-environment", "api-key-in-the-settings", "no-subscription-login", "another-service",
    "kind-of-thinking-not-kept", "nested-quotation-not-seen", "words-after-a-quotation-hidden", "sentence-after-a-quotation-not-split",
    "field-name-before-a-draft-counted", "any-label-hides-its-line", "marks-hide-a-word-of-the-task",
    "kind-of-thinking-of-the-ledger-not-kept", "kind-of-thinking-not-in-the-receipt",
    "reason-of-a-retry-not-kept", "session-name-cut-by-the-cli", "replying-model-not-read", "quoted-draft-counted-as-thinking", "open-quotation-hides-thinking",
    "quoted-line-about-the-task-passes", "login-checked-once", "another-settings-folder", "payment-is-retried", "output-not-capped",
    "output-cap-over-the-allowance", "cap-checked-after-the-call", "calls-in-flight-not-counted", "full-cap-raised",
    "chunk-allowance-ignored", "late-call-allowed", "thinking-tokens-not-estimated", "resumed-run-forgets-its-cost",
    "cut-off-call-is-free", "timeout-is-free", "raising-transport-is-free", "artifact-cap-ignored",
    "more-workers-without-the-flag", "fifth-retry-allowed", "retry-after-ignored", "exhausted-window-is-retried",
    "fourth-content-attempt", "partial-entry-left-behind", "guards-shown-to-the-model", "two-cutoffs-in-one-prompt",
    "uncited-fact-accepted", "called-under-ci", "called-without-the-switch", "tools-left-on", "cli-retries-by-itself",
    "cached-tokens-counted-twice", "half-read-tokens-taken-as-measured", "session-left-behind",
    "changed-facts-reuse-the-entry", "hand-edited-entry-accepted", "cache-in-a-tracked-folder",
    "hidden-marker-in-the-open-cache", "hidden-ledger-in-the-open-cache", "ledger-names-an-unknown-artifact",
    "cache-sent-to-the-other-bucket", "upload-not-read-back", "estimated-tokens-open-the-bulk-run",
    "unknown-gate-taken-as-passed", "projection-over-the-cap-accepted", "projection-rounded-down",
    "retries-of-half-the-chunks-accepted", "retry-note-repeats-a-secret", "message-names-the-token", "batch-key-not-checked",
    "sign-ignored", "exponent-ignored", "other-digits-accepted", "unknown-identifier-accepted", "text-fact-not-looked-for",
    "shape-not-checked", "thinking-behind-an-escape", "short-planning-line-accepted", "prompt-words-accepted",
    "unrecorded-model-in-the-header", "later-line-hides-another-model", "missing-model-overlooked",
    "cut-off-charge-over-the-reservation", "part-of-the-tokens-taken-as-all", "failed-call-that-ran-is-free",
    "two-processes-in-one-run", "incomplete-ledger-accepted", "failed-reservation-stays-open",
    "stop-between-check-and-reservation", "lasting-failure-stops-one-chunk", "failures-counted-per-chunk",
    "marker-behind-an-escape", "entry-without-a-field-accepted", "cache-follows-a-link", "ledger-in-the-open-cache-by-hand",
    "gaps-of-the-pilot-ignored", "ledger-call-not-judged", "unmeasured-time-accepted", "stopped-ledger-reported-as-complete",
    "hidden-context-checked-too-late",
    "text-around-the-object-accepted",
    "key-given-twice-accepted", "cost-of-a-cut-off-call-not-kept", "failed-call-recorded-as-an-answer", "retried-call-closes-the-gate",
    "refused-answer-not-recorded", "tag-with-digits-first-not-seen", "dots-of-a-tag-ignored", "sign-of-a-text-fact-ignored",
    "paid-refusals-not-counted", "refusal-hidden-by-an-earlier-stop", "report-repeats-a-secret-of-a-sibling",
    "unreadable-entry-stops-the-run", "linked-entry-read", "linked-entry-sent", "version-not-checked-before-paying",
    "receipt-written-after-the-run-is-let-go",
    "small-number-read-as-a-tag", "digit-that-nobody-reads", "part-of-a-number-cited", "sign-word-with-two-spaces-ignored",
    "end-of-a-tag-dropped", "unit-with-a-letter-not-a-tag", "field-nobody-asked-for-accepted",
    "refusal-hidden-by-the-fifth-failure", "reason-on-the-other-output-ignored", "answer-read-as-a-reason",
    "minus-before-a-word-dropped", "sign-after-an-underscore-dropped", "part-of-a-second-dropped",
    "invisible-character-accepted",
    "sign-word-after-an-underscore-dropped", "mark-between-sign-and-number-hides-the-sign", "field-reads-on-into-the-next",
    "answer-out-of-form-not-counted", "text-around-the-object-not-counted", "ledger-out-of-form-not-counted",
    "key-inside-an-entry-not-seen", "object-in-place-of-a-text-not-seen", "answers-out-of-form-pass-the-gate",
    "list-in-place-of-a-text-not-seen", "text-in-place-of-a-list-not-seen", "ledger-lists-out-of-form",
    "prompt-name-between-marks-not-seen", "planning-between-marks-not-seen",
    "line-without-words-counted", "mark-hides-a-future-token", "tag-hides-a-future-token",
    "mark-hides-a-hidden-marker", "fact-put-together-from-two-fields", "thinking-in-a-broken-object-not-seen",
    "markup-accepted", "underscore-around-a-word-accepted", "comparison-taken-for-a-tag",
    "future-token-put-together-from-two-fields", "comma-hides-a-future-token", "tag-hides-a-copied-line",
    "mark-inside-a-prompt-name-not-seen",
}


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
                if not control.crosshair:
                    self.assertNotIn(control.expect, restored.split("\n\n", 1)[1], control.name)
        self.assertEqual(saved, sorted(f"{name}.{stage}.log" for name in names for stage in ("changed", "restored")))
        for name, problem in results.items():
            with self.subTest(control=name):
                self.assertEqual(problem, "")
        self.assertEqual(subprocess.check_output(["git", "status", "--porcelain"], cwd=controls.ROOT), before)

    def test_a_control_that_proves_nothing_is_reported_on_this_copy_too(self):
        first = controls.CONTROLS[0]
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp)
            controls.make_copy(copy)
            self.assertRegex(run_control(replace(first, old="this text is not in the file"), copy), "found 0")
            same = replace(first, new=first.old + "  # same rule")
            self.assertRegex(run_control(same, copy), r"did not fail by assertion on the changed copy \(exit 0\)")
            other = replace(first, expect="text the failing run never prints")
            self.assertRegex(run_control(other, copy), "does not print 'text the failing run never prints'")
            self.assertEqual(run_control(first, copy), "")


if __name__ == "__main__":
    unittest.main()
