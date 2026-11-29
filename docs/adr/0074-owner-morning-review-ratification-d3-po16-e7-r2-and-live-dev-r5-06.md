---
status: Decided
date: 2026-11-29
amends: ADR-0070, ADR-0071, ADR-0073
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-11-29-owner-morning-review-rulings.md
---

# ADR-0074: Owner ratification of ADR-0071 to ADR-0073, relative D3 ceiling, lumped-riser PO-16, E7 R2 pack, Delta cutoff R2 rollout, and live Compose DEV-R5-06

## Context

On `2026-11-29`, the overnight World Model Hardening run landed PRs `#61` and `#63` to `#70` on `main` (`9df5895`). Three reversible stand-in rulings by Claude Fable 5.2 under [ADR-0059](0059-overnight-night-run-delegation-and-standin-authority.md) and [ADR-0063](0063-fullstack-fastapi-template-perplexity-decider-and-claude-fable-reviewer.md) were placed before Hamid Adesokan for morning review: [ADR-0071](0071-world-model-hardening-po13-po20-levels-a-e-tolerances-and-v2-tag-boundary.md), [ADR-0072](0072-wm1-gate-promotion-and-po13-po15-acceptance.md), and [ADR-0073](0073-wm2-gate-held-po16-po18-status-and-condition-2-3-reconfirmation.md).

In `fixtures/golden/wm2_fcc_validation_evidence.json` (PR `#67`, `ebf02ce`), the merged dynamic FCC model passed `B3`, `C5`, `C6`, `D2` (5-seed median), and `D3` logistic regression (`0.5448 < 0.60`), and scored `0.6089` median AUC on `D3` gradient boosting, which is `0.0189` below the disjoint real-vs-real MIT `CEP-FCC-Benchmark` control (`0.6278`), with skin-off power `0.9121` (LR) and `0.9984` (GB). Because `ADR-0071` Condition 2.9 forbids a code PR from loosening a threshold it fails, the `WM-2` gate stayed held pending an owner register amendment.

Disclosure presented on the morning review board (from Claude Fable 5.2 Round 3 on PR `#67`): the `0.6300` gradient-boosting median quoted in `ADR-0073` came from the earlier Round 1 candidate (and would exceed the `0.6278` real-vs-real control), whereas `fixtures/golden/wm2_fcc_validation_evidence.json` (`0.6089`) governs for the merged code. Because Round 1 prior constants were not committed before migration into `evaluation/hidden/refinery_a_realism_priors_v2.yaml`, zero prior retuning is asserted rather than diff-verified, and the shift from `0.6300` to `0.6089` was not ablated across exact `Fraction` stoichiometry plus scaled thermal capacitances, default `LogisticRegression(max_iter=100)`, and renaming the RNG stream label to `wm2:fcc:campaign_v1`.

Before acting on the R2 rulings, the agent re-read live external state on `2026-11-29`:
- `cf auth whoami` reported `"authenticated": true` and `"tokenValid": true` with `workers-r2.read`, `workers-r2.write`, `workers-r2-bucket-item.read`, and `workers-r2-bucket-item.write` scopes.
- `cf r2 buckets list` returned two buckets: `pearland-petroleum-corp` and `pearland-petroleum-hidden`.
- `docker info --format '{{.ServerVersion}}'` returned `29.8.2`.

Agent note on `D-06` and [ADR-0069](0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md): the Lavish review board card for `D-06` framed `R4`, `R5`, and `DEV-R5-06` as gates that "stayed untouched overnight" and offered the option "before drafting R5 closure." In fact, `ADR-0069` had already closed `R4` and `R5` at `QUALIFIED_PROVISIONAL` (`r4_gate_closed: true`, `r5_gate_closed: true` in `fixtures/golden/r4_r5_owner_closure_record.json`) using the in-process `DEV-R5-06` evidence, and `r4_r5_owner_closure_record.json` pins `0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md` by SHA-256 (`6b3cfd488e60e003d10206594a576c7c234a994a2a9e6590b7ce0d0ef382f3e4`). Therefore `0069-*.md` stays byte-identical and `ADR-0069` keeps status `Decided` (no `amends: ADR-0069` edge in this record) because `D-06` did not alter `ADR-0069`'s recorded closure. Until the live Docker Compose `DEV-R5-06` run lands, `r4_r5_owner_closure_record.json` (`r5_gate_closed: true` at `QUALIFIED_PROVISIONAL`) remains unchanged; whether `R5` should stay closed-provisional or temporarily reopen pending that live run was not decided by `D-06` and is flagged for owner confirmation. Under `ADR-0069`'s existing non-mutation guardrail, the follow-up live-store evidence will be added as a new additive record without mutating historical Slice 1 evidence files. `WP-7` was not released by `D-06` and stays held.

## Decision

On `2026-11-29`, Hamid Adesokan recorded six owner decisions via the Lavish review board (`ppc-owner-morning-review.html`) and a follow-up execution instruction, preserved verbatim in [2026-11-29-owner-morning-review-rulings.md](answers/2026-11-29-owner-morning-review-rulings.md):

1. **D-01 (Stand-in ADRs ratified):**
   > Confirm all three ADRs (ADR-0071, ADR-0072, ADR-0073) as written

   Option text accepted: "Ratify ADR-0071, keep WM-1 promoted with PO-13 to PO-15 accepted with conditions, and keep PO-17 accepted with conditions under ADR-0073."

2. **D-02 (Relative D3 ceiling, WM-2 Level E, and WM-3 unlock):**
   > Option A: Amend D3 to relative ceiling (<= real-vs-real control), keep D2 5-seed median rule, run WM-2 Level E, and unlock WM-3 once Level E passes

   Option text accepted: "Amend PPC-REVIEW-004 so D3 requires synthetic AUC <= max(0.60, real-vs-real control), keep Condition 2.8 (5-seed median) for D2, run a 30-day WM-2 Level E report, and unlock WM-3 model code once Level E passes."

3. **D-03 (PO-16 lumped-riser time MMS and PO-18 dReal4 container):**
   > Amend PO-16 to accept lumped-riser time MMS and schedule a dReal4 container run for PO-18

   Option text accepted: "Update PPC-REVIEW-004 so PO-16 matches the lumped FCC DAE, and run PO-18 inside a dedicated dReal4 container."

4. **D-04 (E7 held-out blind pack and R2 answer keys):**
   > Prepare held-out real segments and upload salted answer keys to pearland-petroleum-hidden R2 next

   Option text accepted: "Package a fresh non-committed E7 pack in private R2 so engineer review can start once WM-2 is ready."

5. **D-05 (ADR-0068 Conditions 11 and 12 calibration and Delta cutoffs in live R2):**
   > Calibrate at 43,000-row scale and switch to Delta _delta_log/ cutoff directories before live R2 re-upload

   Option text accepted: "Emit Delta transaction logs per cutoff so downstream Lakehouse readers consume native Delta tables."

6. **D-06 (Live Docker Compose DEV-R5-06):**
   > Run DEV-R5-06 against live Docker Compose stores before closing R5

   Option text accepted: "Execute the adverse and shift check against the 7-service Compose stack before drafting R5 closure."

7. **Follow-up execution scope (verbatim):**
   > /goal continue going on all 6, including including WM-2 promotion), and  also start implementing WM-3 model code right after WM-2 unlocks
   > push to directly to pearland-petroleum-hidden and the Phase 2 R2 bucket if cf auth works
   >
   > Also i made changes to way of wroking. There are now tow options for how to see a PR though. Take a look at it

Details not addressed by these rulings remain unchanged: `WP-7` (`ds-business-process/1.0`) stays held, and Slice 1 golden evidence files and `fixtures/golden/refinery_a_ot_tags.yaml` stay byte-identical.

## Considered options

- **D-01:** Confirming only `ADR-0071` and `ADR-0072` while reversing `ADR-0073`, or reversing a specific stand-in ADR (not chosen).
- **D-02:** Keeping the absolute `< 0.60` gradient-boosting ceiling while deepening FCC physics first, or keeping `WM-2` held pending an ablation of Round 1 vs PR `#67` (not chosen).
- **D-03:** Building a 1D axial riser PDE discretization for `PO-16`, or leaving both `PO-16` and `PO-18` planned until after `WM-3` (not chosen).
- **D-04:** Deferring the `E7` blind evaluation panel until `WM-3` finishes (not chosen).
- **D-05:** Using flat per-cutoff Parquet files for live R2, or keeping `evaluations/world_export_bundle_v2.py` offline until a later `WP-8B` v2 release (not chosen).
- **D-06:** Keeping the in-process `DEV-R5-06` disposition without a live Docker Compose run, or parking `R4`, `R5`, `DEV-R5-06`, and `WP-7` during `WM-2`/`WM-3` work (not chosen).

## Evidence

- Verbatim owner submission and option text: [2026-11-29-owner-morning-review-rulings.md](answers/2026-11-29-owner-morning-review-rulings.md).
- Merged `WM-2` evidence: `fixtures/golden/wm2_fcc_validation_evidence.json` (PR `#67`, `ebf02ce`).
- External tool state checked on `2026-11-29`: `cf auth whoami` (`tokenValid: true`), `cf r2 buckets list` (`pearland-petroleum-corp`, `pearland-petroleum-hidden`), `docker info --format '{{.ServerVersion}}'` (`29.8.2`).

## Consequences

- [PPC-REVIEW-004](../enterprise-architecture/independent-review/PPC-REVIEW-004_Proof_Obligation_and_Validation_Register.md) advances to `v1.5.0`:
  - `PO-13`, `PO-14`, `PO-15`, and `PO-17` record owner ratification (`ADR-0074`), removing the "reversible; owner confirmation pending" qualifier.
  - `D3` (table row and Condition 2.5) is amended from absolute `AUC < 0.60` to `AUC <= max(0.60, real-vs-real disjoint control)` while keeping the `>= 0.90` skin-off power check and Condition 2.8 5-seed median rule.
  - `PO-16` is amended from 1D axial spatial-grid MMS to lumped-riser production-DAE time MMS (keeping status `planned` in `v1.5.0` until `generators/fcc_dynamic_dae.py` and `WM-2` Level E evidence are synced in the follow-up `WM-2` PR).
- Follow-up PRs execute in order: `WM-2` Level E validation and `WM-2` promotion (`D-02`), `PO-18` `dReal4` container verification (`D-03`), `E7` held-out blind pack build and R2 upload (`D-04`), `world_export_bundle_v2.py` 43,000-row calibration and Delta `_delta_log/` cutoff R2 rollout (`D-05`), live Docker Compose `DEV-R5-06` verification (`D-06`), and `WM-3` plantwide slow-transient and hold-out crude-switch model code once `WM-2` unlocks.

## Post-review extension note (2026-11-29)

- **Extended by [ADR-0075](0075-wm2-gate-promotion-po16-acceptance-and-wm3-unlock.md) (2026-11-29):** Records passing 30-day x 5-seed `WM-2` Level A to E evidence, promotes the `WM-2` gate, advances `PO-16` to `accepted with conditions`, and unlocks `WM-3` model implementation.
- **Extended by [ADR-0076](0076-owner-post-wm3-rulings-po18-po19-e7-equinor-c7-c8-and-wp7-plan.md) (2026-11-29, Owner Hamid Adesokan):** Records follow-up post-`WM-3` owner rulings `D-07` through `D-11` (`PO-18` conditional acceptance, `PO-19` `max-steps = 12`, `WM-3` `E7` hold, primary Equinor assays with `C7`/`C8`, and scoped `WP-7` kickoff plan).
