# Owner-Delegated Stand-In Review: R5 Slice 1 RunEvidence and WP-8B Assessment (2026-11-28)

Recorded verbatim from Claude Fable 5.2 invoked via:

```bash
claude -p --model fable --effort high --permission-mode plan --strict-mcp-config --mcp-config '{"mcpServers":{}}' -- "<review prompt>"
```

Acting as owner-delegated independent stand-in reviewer for the formal `R5` (`WP-5`, `WP-5B`, `WP-6`) `QUALIFIED_PROVISIONAL` `RunEvidence` package under [ADR-0059](../0059-overnight-night-run-delegation-and-standin-authority.md), [ADR-0063](../0063-fullstack-fastapi-template-perplexity-decider-and-claude-fable-reviewer.md), and [ADR-0064](../0064-r4-live-r2-r5-standin-databricks-wp8a-and-quint-ci.md) Decision 2 (`"2. Please go ahead. Pass to Claude Fable 5.2 to review , critique or approve"`). Completed at `2026-11-28T21:13:52Z` against commit `ec2f58d` (`r5_slice1_run_evidence.json` digest `d735098a632d4bf5a122ffe0479e44142888ad3c20086686a4b57e4f39185002`).

## Verbatim stand-in review and ruling (Claude Fable 5.2, 2026-11-28)

> # R5 stand-in review and PR review: `feat/wp8b-and-r5-run-evidence` at `ec2f58d`
>
> ## Section 1: R5 stand-in disposition
>
> **Disposition: `APPROVED_PROVISIONAL_WITH_CONDITIONS`**
>
> I approve the R5 `RunEvidence` package (`evidence_sha256` `d735098a632d4bf5a122ffe0479e44142888ad3c20086686a4b57e4f39185002`) as a true and reproducible record. The `QUALIFIED_PROVISIONAL` verdict I approve covers one envelope only: the deterministic in-process Scenario A and Scenario B slices, plus the separately run live drills the package references. It does not close the R5 gate as `PPC-PLAN-001` defines it, and it does not approve R4.
>
> ### Rationale
>
> - **Reproduction is exact.** Every digest in the package reproduces, and both scenario runs are deterministic across two runs each.
> - **The honesty boundaries hold.** Details are in the boundary table below.
> - **The package overstates its envelope in three ways.** These are why conditions apply.
>   - Scenario A's own evidence carries `qualification_verdict: "DRAFT"`. Its note says promotion needs a live run (`evaluations/scenario_a_slice.py:506-510`). The R5 builder copies 17 Scenario A fields and leaves both of these out.
>   - `PPC-PLAN-001` requires WP-5 to run the chain on local Docker Compose plus R2, and lists R4 as a passed predecessor. Neither is true yet. No ADR accepts the in-process envelope as the R5 basis.
>   - The `status` field does not depend on most of the adverse results the package reports (blocker 1 in Section 3).
>
> ### Independent reproduction
>
> I ran everything in memory at `ec2f58d` with Python 3.12.13, numpy 2.5.5 and duckdb 2.0.1, the same versions the evidence records.
>
> | Item | Committed | Reproduced |
> |---|---|---|
> | `run_scenario_a_walkthrough` evidence digest, two runs | `a40d4c3d…17f4` | identical both runs |
> | `run_scenario_b_walkthrough` evidence digest, two runs | `4e95eee4…9e45` | identical both runs |
> | `run_eng_v07_mode_benchmark`, six reported fields | all pass, max relative residual `5.47e-16` | identical, deterministic |
> | `assemble_slice1_world_export_bundle`, whole manifest | canonical digest `c78be8a0…d744` | equal to the committed file, two assemblies |
> | R5 evidence rebuilt from fresh runs | `d735098a…5002` | identical, no differing keys |
> | Self-digests of R5, smoke, WP-4B and WP-8A evidence | recorded | all recompute |
> | Seven file digests, five Quint digests, `fixture_digest` | recorded | all match |
>
> ### Honesty boundaries
>
> | Boundary | Result |
> |---|---|
> | R4 stays with the owner | Holds. The WP-4B evidence reads `DRAFT` with `LIVE_R2_DRILL_VERIFIED_PENDING_SLICE1_VOLUME_WAL_AND_OWNER_SIGN_OFF`. R5 copies it as `DRAFT` with `owner_signoff_required: true`. I do not approve R4. |
> | WP-8A fixture parity is not cited as WP-8A exit | Holds. `wp8a_exit_criterion_met` is `false` in the source evidence and in R5. `DEV-R5-02` says so. |
> | WP-7 and `ds-business-process/1.0` untouched | Holds. The diff is six files, none in WP-7, ontology or ADR paths. The smoke run only hashes the EPM file marked `PENDING_UPSTREAM_RELEASE`. |
> | Verdict capped at `QUALIFIED_PROVISIONAL` | Holds. All four adapters are `PROVISIONAL_COMMIT_PIN`. The bundle schema rejected my test manifest that claimed `QUALIFIED` with provisional pins. |
>
> ### Mandatory conditions
>
> Conditions 1 to 4 apply before anyone records this disposition in the evidence file and merges.
>
> 1. Add Scenario A's `qualification_verdict` and `qualification_note` to the R5 evidence. Add a field that names the envelope, so the verdict cannot be read as a live-stack result.
> 2. Make `status` depend on every adverse result the evidence reports, and derive the two scenario log lines from those checks.
> 3. Add a deviation that lists the adverse cases in `PPC-PLAN-001` (WP-5 task 3, WP-6 task 2) that the slices do not run.
>    - I found no test for missing EDI adoption or for unavailable downstream finance.
>    - The 6-hour shift baseline is not run.
>    - Crash point 2 appears only in the WP-4B drill.
>    - Scenario A's duplicate delivery has no crash injection.
> 4. Regenerate the evidence from a clean tree with `decision` set to `APPROVED_PROVISIONAL_WITH_CONDITIONS` and `review_record_path` set to PPC-REVIEW-006.
>    - PPC-REVIEW-006 must record the reviewed digest `d735098a…5002` and the final digest.
>    - The two files may differ only in the decision, the record path, the timestamps, the git commit, and the fields from conditions 1 to 3.
>    - The scenario, bundle, fixture and benchmark values must stay identical.
>
> Conditions 5 to 8 stay open after merge and must stay visible in the deviations and in a dated `PPC-PLAN-001` note.
>
> 5. R5 does not count as closed while R4 is unsigned. Only Hamid Adesokan signs R4.
> 6. Scenario A and B have not run through the live Compose stores and R2. Either run them there, or the owner records an ADR that accepts the in-process envelope. Changing the WP-5 objective is an owner decision, so I do not waive it. Until then, no document may say Slice 1 ran end to end on the live stack.
> 7. WP-8A stays open, WP-8B stays uncertified, and WP-7 stays held.
> 8. Save this ruling verbatim under `docs/adr/answers/` and record it in an ADR marked as an owner-delegated stand-in ruling, as ADR-0059 requires. The owner can reverse it.
>
> ADR-0064 asks for this review at high effort. I cannot read my own effort setting from inside the session. PPC-REVIEW-006 should record the flag the launcher used.
>
> ## Section 2: WP-8B bundle and sister-repo smoke assessment
>
> The bundle is assembled, schema-valid and leak-free. It is not certified, and WP-8B is not closed.
>
> ### Schema
>
> The committed manifest validates against `schemas/world_export_bundle.schema.json` with zero errors, format checks included. The schema rejected my two negative tests: a `QUALIFIED` verdict with provisional pins, and the hidden bucket named in `observable`.
>
> ### Leak audit
>
> The repository auditor returns `PASSED` with zero findings and reproduces digest `890b471c…3b04`.
>
> I also ran my own scan over all eight observable payloads and the manifest's observable section. It checked the nine forbidden markers, 14 further words such as `oracle`, `seed`, `secret` and `token`, the three digests used in the hidden descriptors, and email addresses. It found nothing.
>
> The auditor is not vacuous. It returned `FAILED` when I injected a marker as plain text, as base64 and as gzip.
>
> ### Limits on what the audit proves
>
> - **Hidden references are placeholders.** The two `hidden_truth` entries are digests of small descriptors built in process (369 and 209 bytes). They are not digests of a real world snapshot or scoring key.
> - **Nothing was uploaded to either bucket.** The audit proves separation in the manifest and the in-memory payloads, not in R2.
> - **`delta_tables` holds a JSON file,** `delta_kpi_facts.json`, not a Delta table.
> - **The Scenario B dossier mixes two cutoffs.** One Planner file holds the 10:00 decision view and the 13:15 restated view. A consumer that needs strict as-of 10:00 gets `S2-P2` and `S2-L2` in the same file. Split it by cutoff before handoff.
>
> ### Smoke scope
>
> The smoke run is read-only and uses only the in-memory observable payloads.
>
> - **The EDI check is real.** I validated the CFG-0 projection against the EDI schema taken from the pinned commit `12a4a6a`. It passed, and six negative mutations failed.
> - **The EPM, ICE and ECE checks are weak.** They test file presence, substrings such as `"KPI"` and `"PPC"`, and PPC's own payload values. They would pass against almost any upstream content.
> - **The run read each sister repository's local HEAD, not the pinned commit.** All four HEADs equal `aligned_main_commit`, and each pin is an ancestor.
>   - 11 of the 13 hashed artifacts are identical at the pin.
>   - Two differ: ICE `docs/LSC-002_Domain_Model.md` and ECE `docs/architecture/epm-ece-ppc-operating-model.md`.
>   - The evidence records both commits, so it is accurate. The bundle's `upstream_adapter_pins` still names commits the smoke run did not read.
> - **Before WP-8B certification,** re-pin the adapters or read the artifacts from the pinned commits.
>
> ### WP-8A and R2 boundary
>
> The boundary is open and stated. The smoke note and `DEV-R5-03` both say closure waits on WP-8A over persistent WP-5 Delta tables and on the R2 upload.
>
> The manifest's own `qualification_verdict: QUALIFIED_PROVISIONAL` comes only from the leak audit and the pins. It does not mean WP-8B exit. The module docstring calls the work "Certification" and should not.
>
> ## Section 3: Code and evidence review
>
> I ran only `tests/test_wp8b_r5_qualification.py`, not the full `scripts/check.sh`. Two tests pass and one fails.
>
> ### Blockers
>
> 1. **`status` can report a pass with failed adverse results** (`evaluations/wp8b_and_r5_qualification.py:754-764`, `792-793`).
>    - I fed the builder evidence with six degraded values: forged agent authorization `AUTHORIZED`, the 30,001 probe feasible, OT visible at 08:15, unauthorized view `RESOLVED`, a 123 kg tank residual, and a duplicate `APPLIED`.
>    - It returned `PASSED_INTERNAL_R5_CHECKS`, and both scenario log lines read `PASSED` because they are literals.
>    - The committed values are correct, so the record is true. The gate would not catch a regression.
> 2. **The Scenario A `DRAFT` label is omitted** (`:608-626`). See condition 1.
> 3. **`scripts/check.sh` fails at HEAD.** `tests/test_wp8b_r5_qualification.py:125` requires a decision other than `PENDING_CLAUDE_FABLE_5_2_REVIEW`, and the committed file still has it.
>    - This clears when condition 4 is done.
>    - Tighten the assertion to the exact decision string and a non-null `review_record_path`.
> 4. **The deviations list omits the adverse cases that were not run.** See condition 3.
>
> ### Non-blocking notes
>
> - R5 leaves out `po12a_plant_c5_gain_band_pass`, which is `false`. ADR-0062 replaced that band with the plant C3+ band, so `all_holdout_gates_pass: true` is correct. Record the flag with the ADR-0062 reference for completeness.
> - `decision_timestamp_utc` is set when the file is generated, before any decision exists.
> - Line 805 writes `wp8a_exit_criterion_met=false` as a literal instead of reading the source evidence.
> - The recorded `command` uses `--projects-root ..`. That resolves only from a checkout whose parent holds the sister repositories. It does not from this worktree.
> - `_git_head_state` runs `git status` inside the sister repositories, which can rewrite their index. Use `--no-optional-locks`. The dirty flag it returns for them is discarded. EDI currently has a modified `scripts/hooks/pre-push`, which is not a consumed artifact.
> - The ICE check reads `docs/LSC-004_Level_0_Contract.md`, which the ICE adapter does not declare.
> - The bundle schema does not reject a hidden path inside an observable artifact `path`. The auditor does catch it. The schema is unchanged from `main`.
> - `re` and `sys` are imported and unused (`:21`, `:23`).
>
> I made no file changes. The worktree is clean at `ec2f58d`. The scenario runs used only their own self-deleting temporary directories.
