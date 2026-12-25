"""Execute the World Model v2 calendar and authority negative controls (issue 265).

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

from scripts import wm2_02_mutation_controls as controls
from scripts.wm2_mutation_controls import run_control

# The changes issue 265 names, and the ones that guard a rule no other control covers.
REQUIRED = {
    "allow-wins-over-deny", "default-allow", "expired-grant-accepted", "revoked-grant-accepted",
    "backdated-grant-accepted", "retroactive-revocation", "session-cutoff-ignored",
    "proposer-approves-own-action", "agent-approves", "one-authority-replaces-another",
    "any-record-releases-a-lot", "draft-permit-clears-work", "write-back-at-level-two",
    "recycled-login-resolves-in-the-gap", "comma-joined-roles-accepted", "reading-counts-as-reliance",
    "naive-local-hourly-rollup", "night-shift-always-twelve-hours", "business-day-fixed-utc-offset",
    "spur-outside-the-tank-ledger", "spur-undersized-pump", "owner-pending-governance-overwritable",
    "authority-records-interchangeable", "contractor-deny-removed", "slice-drifts-from-its-generator",
    "vacant-seat-filled-by-an-outsider", "crosshair-allow-wins-over-deny", "crosshair-expired-grant-accepted",
    "crosshair-retroactive-revocation", "crosshair-proposer-approves-own-action",
    "crosshair-write-back-at-level-two", "crosshair-wall-clock-hour-bucket",
    # One control for each guard the independent review of issue 265 asked for.
    "self-issued-release-clears-a-lot", "self-issued-permit-covers-work", "release-clears-another-disposition",
    "permit-covers-another-work-order", "text-passes-as-human-approval", "deny-evaded-by-another-spelling",
    "blank-requester-gets-a-role-grant", "re-read-hides-the-first-read", "approval-without-reliance",
    "override-of-any-record", "delegate-who-left-decides", "delegation-of-another-role-s-policy",
    "wrong-role-approval-allowed", "non-human-on-the-route-approves", "attempt-kinds-drift",
    "login-two-people-claim-is-listed", "one-identifier-two-names", "day-without-bounds-returned",
    # One control for each guard the second independent review of issue 265 asked for.
    "role-deny-evaded-by-another-spelling", "wildcard-matches-a-blank-request", "record-without-an-end-is-open-ended",
    "record-without-a-revocation-is-unrevoked", "text-passes-as-nothing-denies", "text-passes-as-something-allows",
    "text-passes-as-issuer-roles", "release-without-a-disposition-clears-a-blank-request", "text-passes-as-permit-issuer-roles",
    "text-passes-as-an-authority", "text-stops-the-approval-clock", "text-passes-as-the-delegator-holding-the-seat",
    "text-passes-as-a-list-of-policies", "late-reliance-counts-as-relied-on", "late-reliance-not-reported",
    "another-spelling-is-another-person-in-a-history", "text-passes-as-a-role-catalog", "approver-in-another-spelling-is-another-person",
    "unknown-seat-taken-for-the-top-seat", "object-in-a-name-field-accepted", "mapping-in-the-place-of-a-name-list-accepted",
    "review-lane-role-not-checked",
    # One control for each guard the third independent review of issue 265 asked for.
    "reliance-of-another-person-counts-for-the-decider", "unread-reliance-counts-as-relied-on", "reliance-of-an-outsider-counts",
    "reliance-of-two-decisions-is-mixed", "revocable-read-by-truthiness",
    "lacks-a-clock-reads-revocable-by-truthiness", "text-passes-as-the-eligible-people",
    "principal-list-shape-not-reported", "padded-request-matches-the-wildcard", "nameless-assignment-is-acted-for",
    "nameless-policy-is-acted-under", "non-whole-instant-lies-in-an-interval", "grant-with-a-non-whole-clock-counts",
    "session-with-a-non-whole-clock-works", "cutoff-that-is-no-instant-is-rounded-to-the-session", "approval-clock-takes-a-non-number",
    "blank-handle-resolves", "mapping-to-nobody-resolves", "unhashable-entry-stops-the-scope-check",
    "tuple-in-a-view-is-not-walked",
    # Controls for the gaps of the same kind that the sweep after that review closed.
    "another-letter-case-misses-the-deny", "padded-deny-binds-nothing", "request-for-everything-is-allowed",
    "role-in-another-letter-case-misses-the-deny", "nameless-role-entry-passed-over", "cutoff-that-is-no-number-is-replaced",
    "revocation-clock-that-is-no-number-is-replaced", "release-issued-in-no-role-clears-a-lot", "permit-issued-in-no-role-covers-work",
    "nameless-decision-relied-on-evidence", "nameless-evidence-was-relied-on",
    # One control for each guard the fourth independent review of issue 265 asked for.
    "eligible-named-after-the-decision-counts", "two-deciders-at-one-instant-share-their-reliance",
    "decision-without-an-outcome-relied-on-evidence", "read-receipt-for-no-revision-stops-the-check",
    "padded-wildcard-deny-binds-nothing", "padded-role-deny-binds-nobody", "allow-not-written-cleanly-opens-access",
    "boolean-passes-as-an-hour",
    # One control for each guard the fifth independent review of issue 265 asked for.
    "deny-for-a-respelled-kind-of-principal-binds-nobody", "allow-for-a-respelled-kind-of-principal-opens-access",
    "deny-of-a-respelled-record-kind-binds-nothing", "allow-of-a-respelled-record-kind-opens-access",
    "incomplete-deny-binds-nothing", "incomplete-allow-opens-access", "deny-without-its-revocation-field-binds-nothing",
    "decision-under-another-spelling-is-passed-over",
    "respelled-system-mapping-does-not-collide", "respelled-system-mapping-resolves-by-itself",
    "mapping-without-a-clock-does-not-collide",
    "assignment-needs-a-revocation-field",
    "boolean-passes-as-an-instant-of-a-bucket", "boolean-is-added-up-in-an-hourly-rollup",
    "boolean-is-added-up-in-a-business-day-rollup", "fraction-is-added-up-in-a-rollup",
    "boolean-passes-as-a-volume", "nan-passes-as-a-volume",
    # The gate the eighth independent review of issue 265 led to, and the validation rules behind it.
    "question-reads-a-slice-the-validation-refuses", "one-question-skips-the-gate", "one-view-skips-the-gate",
    "answer-shares-the-slice-of-the-caller", "key-changed-by-json-text", "key-that-is-no-text-accepted",
    "question-can-be-unwrapped", "kept-slice-is-not-checked-again", "failed-question-leaves-its-slice-trusted",
    "slice-schema-is-not-checked", "holder-delegates-to-themselves",
    "assignment-of-an-unknown-person", "assignment-of-an-unknown-seat", "login-of-an-unknown-person",
    "grant-for-an-unknown-principal", "seat-under-the-name-of-another-role", "policy-under-the-name-of-another-role",
    "identifier-listed-twice", "two-holders-of-one-seat", "second-holder-after-an-open-end-is-not-seen",
    "unknown-seat-taken-for-a-vacant-seat", "holder-of-an-unknown-assignment-is-present",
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
            same = replace(first, old='ALLOW = "ALLOW"', new='ALLOW = "ALLOW"  # same value')
            self.assertRegex(run_control(same, copy), r"did not fail by assertion on the changed copy \(exit 0\)")
            other = replace(first, expect="text the failing run never prints")
            self.assertRegex(run_control(other, copy), "does not print 'text the failing run never prints'")
            self.assertEqual(run_control(first, copy), "")


if __name__ == "__main__":
    unittest.main()
