---
status: Decided
date: 2026-11-28
amends: none
authority: Owner-delegated stand-in (Claude Fable 5.2, under ADR-0059 and ADR-0064)
source_answers: docs/adr/answers/2026-11-28-claude-fable-r5-standin-review.md
---

# ADR-0066: `R5` Slice 1 provisional `RunEvidence` stand-in ruling (`APPROVED_PROVISIONAL_WITH_CONDITIONS`)

## Context

Under [ADR-0064](0064-r4-live-r2-r5-standin-databricks-wp8a-and-quint-ci.md) Decision 2, Hamid Adesokan instructed the team to compile the formal digest-bearing `R5` (`WP-5`, `WP-5B`, `WP-6`) `QUALIFIED_PROVISIONAL` `RunEvidence` package and pass it to Claude Fable 5.2 on high effort to review, critique, or approve as owner stand-in while keeping final `R4` gate sign-off with the owner and keeping `WP-7` on hold.

On `2026-11-28`, Claude Fable 5.2 (`claude -p --model fable --effort high --permission-mode plan`) independently reproduced the Scenario A walkthrough (`WP-5`), Scenario B walkthrough (`WP-6`), restated `PO-12a` benchmark (`WP-1`), `WorldExportBundle` v1 assembly and leak audit (`WP-8B`), and EDI canonical-world schema validation against commit `ec2f58d` (`r5_slice1_run_evidence.json` digest `d735098a632d4bf5a122ffe0479e44142888ad3c20086686a4b57e4f39185002`). Its verbatim review is saved in [2026-11-28-claude-fable-r5-standin-review.md](answers/2026-11-28-claude-fable-r5-standin-review.md).

## Decision

Claude Fable 5.2, acting as owner-delegated stand-in under [ADR-0059](0059-overnight-night-run-delegation-and-standin-authority.md) and [ADR-0064](0064-r4-live-r2-r5-standin-databricks-wp8a-and-quint-ci.md), ruled **`APPROVED_PROVISIONAL_WITH_CONDITIONS`** for the `R5` `RunEvidence` package covering one explicit envelope only (`IN_PROCESS_VERTICAL_SLICE_PLUS_SEPARATE_LIVE_DRILLS`: deterministic in-process Scenario A and Scenario B slices plus separately executed live drills).

This stand-in ruling **does not close the `R5` gate** as defined in `PPC-PLAN-001` (`r5_gate_closed: false`), **does not approve `R4`**, and may be reversed by Hamid Adesokan at any time per [ADR-0059](0059-overnight-night-run-delegation-and-standin-authority.md).

### Pre-merge conditions (satisfied before PR merge)

1. Preserve Scenario A's `qualification_verdict` (`DRAFT`) and `qualification_note` in `r5_slice1_run_evidence.json` and declare the explicit `qualification_envelope` (`IN_PROCESS_VERTICAL_SLICE_PLUS_SEPARATE_LIVE_DRILLS`) and `r5_gate_closed: false`.
2. Gate `status` and both scenario log lines (`scenario_a_slice`, `scenario_b_slice`) on every positive and adverse result reported in `actual_output`, verified by regression unit tests.
3. Add deviation `DEV-R5-06` listing the `PPC-PLAN-001` adverse and shift cases not exercised by the in-process slices (missing EDI adoption, unavailable downstream finance, 6-hour shift baseline, Crash Point 2 isolated to the `WP-4B` drill, and Scenario A duplicate delivery without crash injection).
4. Regenerate `fixtures/golden/r5_slice1_run_evidence.json` from a clean tree with `decision: APPROVED_PROVISIONAL_WITH_CONDITIONS` and `review_record_path` pointing to `PPC-REVIEW-006`, keeping all scenario, bundle, fixture, and benchmark values identical to the reviewed commit (`d735098a632d4bf5a122ffe0479e44142888ad3c20086686a4b57e4f39185002`).

### Open post-merge conditions (kept visible in `r5_slice1_run_evidence.json` deviations, `PPC-REVIEW-006`, and `PPC-PLAN-001`)

5. **`R5` stays open while `R4` is unsigned:** Only Hamid Adesokan signs `R4` (`WP-4B`).
6. **Live-stack `WP-5` / `WP-6` gap:** Scenario A and Scenario B have not executed end to end through the live Docker Compose stores and Cloudflare R2. Closing `R5` requires either running both slices on the live stack or an owner ADR accepting the in-process envelope; until then, no document may claim Slice 1 ran end to end on the live stack.
7. **`WP-8A`, `WP-8B`, and `WP-7` stay open/held:** `WP-8A` stays open per [ADR-0065](0065-wp8a-databricks-quota-fallback-and-slice1-fixture-scope.md); `WP-8B` stays uncertified (pending `WP-8A` over persistent `WP-5` Delta tables, Scenario B cutoff-split dossiers, pinned-commit adapter alignment, and separate-bucket R2 upload); `WP-7` and `ds-business-process/1.0` stay held per [ADR-0064](0064-r4-live-r2-r5-standin-databricks-wp8a-and-quint-ci.md).
8. **Verbatim record and stand-in ADR:** The review is preserved verbatim in [2026-11-28-claude-fable-r5-standin-review.md](answers/2026-11-28-claude-fable-r5-standin-review.md) and recorded here as an owner-delegated stand-in ADR subject to owner reversal.

## Considered options

- Approving full `R5` gate closure on in-process vertical slices alone (rejected; changing `WP-5`'s live-stack objective or waiving unsigned `R4` requires an explicit owner decision).
- Holding the entire `RunEvidence` record until live-stack `WP-5` and `WP-4B` owner sign-off complete (not chosen; every digest reproduces bit-for-bit, so recording conditional provisional approval for the named envelope preserves verified progress while keeping every remaining gate explicit).

## Consequences

- `fixtures/golden/r5_slice1_run_evidence.json` and [PPC-REVIEW-006](../enterprise-architecture/independent-review/PPC-REVIEW-006_R5_Slice1_RunEvidence_and_WP8B_Qualification_Report.md) record `APPROVED_PROVISIONAL_WITH_CONDITIONS` with `r5_gate_closed: false` and explicit envelope `IN_PROCESS_VERTICAL_SLICE_PLUS_SEPARATE_LIVE_DRILLS`.
- `PPC-PLAN-001` records a dated status note under `WP-5` / `WP-6` preserving open conditions 5 through 8.
- No document cites `WP-8B` as certified or `WP-8A` as closed.
