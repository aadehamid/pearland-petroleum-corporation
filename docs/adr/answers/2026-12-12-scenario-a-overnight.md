# Owner approval for the December 12 Scenario A run

The owner asked about overnight work and approved the written brief below. The brief keeps its original draft heading. The reply that follows it gives the approval. Times in this record use UTC.

## Brief presented to the owner

The text between the fences preserves the original bytes, including the final newline. Its SHA-256 is `b39e75f591ff2e2db29a10b9458b767595f932f28554087637b7ac48b473b693`.

````markdown
# PPC overnight brief for December 12, 2026

**Draft for approval. No run has started.**

The owner asked, "what oart if the recommendation can you wirk on overnight?" The review instruction remains in force. "Work read-only first. Do not modify code or documents until I approve a specific finding and fix."

## Proposed scope

Allow one agent about six elapsed hours from approval to establish the J01 baseline and fix C1 through J02 in PPC. Make the 08:16 planner view safe for a blind decision. Keep the completed Scenario A dossier intact for retrospective audit. If time permits, prepare the two J04 recovery tests in an isolated copy. Reserve changes to the delivery code for separate approval.

Permission, goal and delegated decisions await the owner's reply. Save the exact reply with this brief. Approval would authorize the PPC decision record, code, tests and required documentation for the stated scope, normal pushes to this repository, review and merge through its pull request process. It would allow reversible implementation choices within these limits. It would grant no authority over another run.

## Work order and evidence

1. **J01. Establish the baseline.** Record the reviewed and current commits, release manifests, frozen hashes and exceptions. Reproduce C1, C2 and C3 with isolated synthetic inputs. Use only a read-only TAR snapshot for C2. Check that a changed byte and an unlisted file fail the integrity check on disposable copies. Preserve the three results, including any mismatch with the original review. If a failure has already been fixed, identify the commit and show the passing regression test. Do not duplicate the fix.
2. **J02. Separate decision and audit views.** Show a failing test for the 08:16 view before changing the reader. Exclude the completed dossier from pre-decision selection. Use released facts eligible for that role, branch and cutoff. Derived facts must wait for every required input and their own release. If evidence is missing, withhold the unsupported result.
3. **Prove the change.** Independently change the 08:40 execution and June 22 calibration. The earlier response must stay byte-identical, including metadata, identifiers, counts, search results and chart data. Change an eligible earlier input and show the correct response changes. An authorized later reader must still retrieve the original signed dossier. Its recorded SHA-256 is `16d882f9782285d09cea1a6d07cc83fd8bff02c1df9b46e88bca96f57e16bd5b`. Keep ADR-0069, signed evidence, release pins and prior qualification unchanged.
4. **J04 if time permits.** In a temporary Delta table, interrupt publication before the write and after commit but before acknowledgement. Interleave a second movement, retry the first and compare the two expected keys and contents with committed rows and receipts. Save the failing or passing results outside the repository. This does not close C3.

## How to run and review

Target the PPC repository only, `aadehamid/pearland-petroleum-corporation`, remote `origin`, default branch `main`. The reviewed PPC commit is `adef80be`. The TAR reference is `8410993`. Recheck both at kickoff. The original observations are in `~/Downloads/ppc-world-model-review-evidence.zip` under `probes/dossier.log`, `probes/tarcase.log` and `probes/po03.log`.

Use a separate working tree. Respect [PPC PR 118](https://github.com/aadehamid/pearland-petroleum-corporation/pull/118), [TAR PR 75](https://github.com/aadehamid/tar-twin-frozen-worklist-demo/pull/75) and the separate Unit 5A work. Leave those branches and their reviewers with their current owner. If shared records or review rules prevent a new change, continue the isolated evidence work and record the delay.

After approval, follow PPC's current AGENTS.md, REVIEW_STANDARDS.md and README source precedence. Record this run's delegation in its own indexed architecture decision and pull request before relying on it. For open choices use approved decisions, project records, registered sources and then narrowly scoped public research. Keep the incomplete ontology outside the run. Use ADR-0063 and any applicable amendments for engineering review. Do not transfer another run's reviewer assignments. Use the way-of-working reviewer table and its 20-minute Cursor window, with Pi as the prescribed fallback. Verify availability before the first review.

Run the Scenario A, workspace, WP-8B, evidence and owner-closure tests. Run the decision and physical graph checks, update the required build log and regenerate affected documents in PPC's prescribed order. Run `scripts/check.sh` before each push and `scripts/check_quint.sh` for the formal checks. Record skips separately. Merge only after the required checks, CI, independent review and current merge verdict pass on the exact candidate, with distinct review tools. A pending review stays pending.

## Limits and morning report

Stop the affected action on an unresolved owner decision, unavailable required review, conflicting work, failed gate, irreversible external change or need for new authority. No deployments, spending, external data publication, changes to frozen bundles, ontology use, CAD or OCR installation, or TAR edits. Continue independent work that fits the brief.

Write `morning-log.md` next to this brief. At the six-hour checkpoint report each item as met, blocked or deferred, with commands, exit status, hashes, before-and-after results, decisions, PR links and outstanding reviews. Separate active agent time, test time and waiting time. Continue to track any open PR owned by this run under the normal review rules. Only merged changes count as shipped. Retain the evidence needed to reproduce results and list its location and cleanup steps. The owner has no routine follow-up unless an unresolved decision remains.
````

## Owner reply on December 12, 2026 at 07:24:08 UTC

> i approve the i lvwrnight brief. anything else?
