"""Execute the World Model v2 Branch runtime negative controls (issue 267).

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

from scripts import wm2_04_mutation_controls as controls
from scripts.wm2_mutation_controls import run_control

# The five changes issue 267 names come first: a journal one cent out of balance, an unknown cost
# counted as zero, a jump over tolerance at a change of tier, a dropped restore tail and a write by
# a domain that is not the writer. The rest guard a rule no other control covers.
REQUIRED = {
    "one-cent-imbalance-closes", "unknown-cost-counts-as-zero", "tier-jump-over-tolerance-accepted",
    "dropped-restore-tail-accepted", "non-writer-mutation-kept", "close-gate-forgets-the-unknown-costs",
    "movement-takes-the-name-of-an-entry", "direct-entry-takes-the-name-of-a-movement", "planned-entry-not-checked",
    "half-rounds-up", "hold-of-an-earlier-period-forgotten", "period-closes-out-of-order",
    "receivable-left-out-of-the-exposure", "customer-without-a-limit-is-allowed", "override-ceiling-ignored",
    "override-counts-at-its-end", "any-domain-sends-any-command", "envelope-takes-extra-fields",
    "gate-takes-another-kind-of-record", "same-command-applies-twice", "other-content-replaces-the-first",
    "failed-handler-keeps-its-changes", "half-restored-branch-goes-on", "truthy-answer-opens-a-gate",
    "gate-without-an-authorizer-is-open", "authorizer-that-fails-opens-the-gate", "authorizer-changes-state",
    "authorizer-edits-the-command", "command-log-of-another-branch-restored", "standard-work-in-the-rush-lane",
    "rush-work-interrupts", "interrupted-work-starts-over", "timeout-leaves-no-event",
    "patience-ends-one-instant-late", "missed-window-reported-late", "whole-wait-is-chargeable",
    "interrupted-work-runs-out-of-patience", "interrupted-work-misses-its-window", "served-time-counts-as-a-wait",
    "wait-charged-twice", "wait-not-compared-with-the-events", "started-work-that-left-not-reported",
    "escalation-repeats", "permit-lead-ignored", "daily-cap-ignored", "queue-order-by-arrival-only",
    "tail-of-another-content-accepted", "row-overtakes-a-waiting-row", "fatal-error-retried-forever",
    "answer-without-a-posting-id-is-posted", "key-reused-for-another-payload", "edited-payload-keeps-the-chain",
    "missing-row-keeps-the-chain", "refused-group-keeps-its-first-rows", "tank-moves-while-the-total-holds",
    "handoff-record-not-enforced", "failed-handoff-keeps-the-new-tier", "stopped-branch-goes-on",
    "input-due-now-hides-the-next-one", "missing-side-is-not-evaluated", "unmodeled-quantity-passes",
    "ledger-moves-by-a-cent-at-a-handoff", "pending-state-changes-at-a-handoff", "energy-tolerance-loosened",
    "scenario-window-closed-interval", "clock-stops-at-a-boundary-in-the-past", "grid-relative-to-now",
    "negative-residual-passes", "record-without-a-status-passes", "tank-step-not-checked",
    "any-domain-takes-any-part", "release-outside-its-schema-clears-a-lot",
    "release-under-another-identifier-clears-a-lot", "issuer-without-the-role-clears-a-lot",
    "absent-holder-issues-a-release", "hold-cleared-without-a-second-check", "unknown-lot-is-released",
    "swapped-part-passes-the-manifest", "edited-manifest-accepted", "restore-with-another-workforce-slice",
    "runtime-restores-onto-a-shorter-outbox", "tier-d-window-outside-a-scenario", "host-randomness-imported",
    "start-allowed-at-the-end-of-its-window", "entry-without-its-outbox-row", "finance-entry-without-its-outbox-row",
    "row-that-cannot-be-written-is-forgotten", "failed-rollback-goes-on", "entry-without-a-row-is-sealed",
    "row-of-another-entry-accepted", "sealed-outbox-not-compared-with-the-journal", "sealed-outbox-of-another-branch",
    "interval-state-of-another-instant-taken", "parts-of-two-instants-sealed", "fork-shares-the-workforce-slice",
    "clocks-not-compared-when-a-branch-is-built", "paired-transfer-state-of-another-instant-taken",
    "paired-transfer-clock-left-behind", "branch-goes-past-product-in-transit", "branch-goes-on-with-two-clocks",
    "inherited-entry-refused-on-a-fork", "kernel-of-another-branch-put-back",
    "paired-transfer-state-of-another-branch-put-back", "note-of-no-event-type-put-back",
    "note-of-no-instant-put-back", "broken-restatement-sealed", "broken-restatement-restored",
    "rows-of-another-run-before-the-rows-that-stay", "held-movement-without-an-origin-restored",
    "held-movement-before-the-first-period-restored", "held-issue-of-more-than-was-on-hand-restored",
    "two-overrides-under-one-identifier-restored",
    "correction-changes-the-order", "superseded-input-comes-back", "fork-writes-its-outbox-before-its-parts",
    "fork-mixes-the-parts-of-two-branches", "checkpoint-restored-at-another-instant",
    "restatement-keeps-the-original-input", "closed-period-takes-a-movement", "snapshot-closed-over-an-unknown-cost",
    "snapshot-without-a-hold", "request-missing-from-the-requests-a-step-reads",
    "request-no-step-reads-is-not-reported", "request-that-left-is-read-at-every-step", "posted-row-sent-again",
    "sealed-record-is-not-canonical", "smt-one-cent-imbalance-closes", "crosshair-half-rounds-up",
    "crosshair-close-gate-forgets-the-unknown-costs", "crosshair-one-cent-imbalance-closes",
    "crosshair-non-writer-may-write", "crosshair-any-domain-sends-any-command",
    "crosshair-tier-jump-over-tolerance-accepted", "crosshair-ledger-moves-by-a-cent-at-a-handoff",
    "crosshair-clock-stops-at-a-boundary-in-the-past", "crosshair-rush-work-interrupts",
    "stand-in-loses-their-own-role", "retired-correction-keeps-a-place", "companion-of-another-branch-forked",
    "queue-takes-the-snapshot-of-another-branch", "command-moves-the-queue-off-the-clock",
    "backdated-command-uses-an-ended-release", "queue-ahead-of-the-kernel-sealed", "row-delivered-without-its-entry",
    "other-entry-posted-before-the-replay", "rollback-deletes-rows-to-post-again", "entry-stays-without-its-row",
    "undo-point-shares-the-waiting-movements", "forged-entry-of-an-unknown-cost", "forged-reversal-restored",
    "forged-credit-decision-restored", "boolean-taken-as-one-cent",
}
NAMED_BY_THE_TICKET = (
    "one-cent-imbalance-closes", "unknown-cost-counts-as-zero", "tier-jump-over-tolerance-accepted",
    "dropped-restore-tail-accepted", "non-writer-mutation-kept",
)


class NegativeControls(unittest.TestCase):
    def test_every_control_fails_when_changed_and_passes_when_restored(self):
        names = [control.name for control in controls.CONTROLS]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(REQUIRED, set(names))
        self.assertEqual(tuple(names[:5]), NAMED_BY_THE_TICKET)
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

    def test_a_control_that_proves_nothing_is_reported_on_this_copy_too(self):
        first = controls.CONTROLS[0]
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp)
            controls.make_copy(copy)
            self.assertRegex(run_control(replace(first, old="this text is not in the file"), copy), "found 0")
            same = replace(first, old='UNKNOWN_COST = "UNKNOWN_COST"', new='UNKNOWN_COST = "UNKNOWN_COST"  # same value')
            self.assertRegex(run_control(same, copy), r"did not fail by assertion on the changed copy \(exit 0\)")
            other = replace(first, expect="text the failing run never prints")
            self.assertRegex(run_control(other, copy), "does not print 'text the failing run never prints'")
            self.assertEqual(run_control(first, copy), "")


if __name__ == "__main__":
    unittest.main()
