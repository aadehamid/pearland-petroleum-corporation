---
status: Decided
date: 2026-11-29
amends: none
authority: Owner-delegated stand-in (Claude Fable 5.2, under ADR-0059 and ADR-0063)
source_answers: docs/adr/answers/2026-11-29-claude-fable-wm2-gate-standin.md
---

# ADR-0073: `WM-2` gate held, Condition 2.3 & Condition 1.1 register updates, and `PO-16`..`PO-18` status

## Context

Under [ADR-0070](0070-world-model-hardening-realism-skin-dynamic-fcc-and-assurance.md), [ADR-0071](0071-world-model-hardening-po13-po20-levels-a-e-tolerances-and-v2-tag-boundary.md), and [ADR-0072](0072-wm1-gate-promotion-and-po13-po15-acceptance.md), `WM-2` requires primary-source re-confirmation (`Condition 2.3`), `PO-16`..`PO-18` row re-confirmation (`Condition 1.1`), and registration of the `PO-17` operating grid ahead of the first `WM-2` implementation pull request, and `WM-3` requires `PO-19`/`PO-20` re-confirmation (`Condition 1.1`) and `E7` blind-panel protocol registration ahead of `WM-3`. On `2026-11-29`, Hamid Adesokan authorized an overnight `/goal` run under [ADR-0059](0059-overnight-night-run-delegation-and-standin-authority.md) and [ADR-0063](0063-fullstack-fastapi-template-perplexity-decider-and-claude-fable-reviewer.md) ("I am about to head to bed. What can you work on as a goal without waiting for me. Can you push through yourself using Fable 5.2 as me" / "/goal go ahead on all of it"). Claude Fable 5.2 reviewed the initial `WM-2` candidate worktree and issued a binding reversible stand-in ruling.

## Decision (Owner-delegated stand-in ruling — Claude Fable 5.2, reversible)

The verbatim ruling is preserved in [2026-11-29-claude-fable-wm2-gate-standin.md](answers/2026-11-29-claude-fable-wm2-gate-standin.md). Key rulings:

1. **`WM-2` gate is `HELD` (not promoted):** `D3` gradient boosting scored median `0.6300` against the owner-approved threshold `< 0.60` (even though the disjoint real-vs-real `CEP-FCC-Benchmark` control scored `0.6278`), and no `WM-2` Level E report exists yet. Under `ADR-0071` Condition 2.9 and `ADR-0063`, `< 0.60` is NOT loosened and the skin is NOT tuned further against the benchmark test set.
2. **Register PR lands first (`PPC-REVIEW-004` v1.4.0):** Merge Condition 2.3 primary-source re-confirmation (`B3`, `C5`, `D1`, `D2` against APMonitor FCC and MIT `CEP-FCC-Benchmark` commit `e93bf3da`), Condition 1.1 re-confirmation of `PO-16`..`PO-18`, the exact 243-point `PO-17` operating grid, and `WM-3` non-model preparation (`Condition 1.1` re-confirmation of `PO-19`/`PO-20` plus `E7` blind-panel protocol and sample size) before the `WM-2` code pull request.
3. **Authorized now under this ruling:**
   - Close Section B findings and merge the `WM-2` code pull request once Claude Fable re-review returns `READY` and CI (`Levels A–C`) is green, keeping `all_wm2_gates_strict_passed: false` (a code merge is not the `WM-2` exit gate).
   - Execute `WM-3` formal preparation with **zero `WM-3` model code**: re-confirm `PO-19` and `PO-20`, register the `E7` panel protocol and sample size, and write the `WM-3` checks.

   *Note: unrelated post-Slice-1 items outside `WM-2`/`WM-3` — such as `ADR-0068` Conditions 11–12 leak detection and per-cutoff delivery, and `apps/web/` observable telemetry views — proceed under their own governing ADRs, not under this `WM-2` gate ruling.*
4. **Not authorized:** Opening the first `WM-3` model implementation pull request. That waits for `WM-2` gate closure or Hamid Adesokan's owner ruling.
5. **`PPC-REVIEW-004` proof-obligation status:**
   - `PO-16` stays `planned` (requires MMS on the production FCC residual, or an owner register amendment if the riser stays lumped).
   - `PO-17` stays `planned` in `v1.4.0`, and automatically advances to `accepted with conditions (2026-11-29, owner-delegated stand-in, ADR-0073, reversible; owner confirmation pending)` with no further ruling once Finding 4 is closed (including `Condition 17.1`: computing structural rank with `sprank`, or amending the cell), re-review returns `READY`, and CI is green.
   - `PO-18` stays `planned` until `dReal4` returns `unsat` at $\delta \le 10^{-3}$ on the model's own expressions.

## Items flagged for Hamid Adesokan's morning review

All seven items from Claude Fable 5.2's ruling are surfaced for Hamid Adesokan's review:

1. **`D3` gradient boosting (`0.6300` vs `0.60`, real-vs-real control `0.6278`):** Stand-in recommends keeping `0.60` and registering a control over at least five disjoint real pairs before deciding whether to amend the registered `D3` statistic.
2. **Model scope against `ADR-0070` Tier 2:** Reduced-order DAE scope vs full 1D axial riser / 2-region regenerator / trayed fractionator / compressor surge curve.
3. **Skin calibration (`cal_v30`):** Tuned constants originally sat outside `evaluation/hidden/refinery_a_realism_priors_v2.yaml` and were fitted to the same segments that `D2` and `D3` test; moving them to the hidden priors YAML addresses the boundary finding, while held-out calibration remains an owner review item.
4. **`PO-18` `dReal4` execution:** `dReal4` is pending.
5. **`D2` seed spread:** Seed `2026112904` failed alone (`0.775` fraction of tag-band cells within `0.5` decade vs `0.80`), while the 5-seed median (`0.875` fraction within `0.5` decade, worst-cell `0.7665` decade vs `1.0`) passed under Condition 2.8.
6. **Blinded evaluation pack & public CI visibility:** Both the benchmark slice and answer key were committed while the repo is temporarily `PUBLIC` during CI (`ADR-0067`); the repo must return to `PRIVATE`, and moving answer keys to the `pearland-petroleum-hidden` R2 bucket (`ADR-0057`) is flagged.
7. **Authority scope:** No owner text names the `WM-2` gate explicitly, and the flagged items in `ADR-0071` and `ADR-0072` remain open for owner confirmation.

## Consequences

- `PPC-REVIEW-004` advances to `1.4.0` ahead of the `WM-2` code PR (`ADR-0072` Decision 3 satisfied).
- `WM-2` code work continues toward a clean `READY` merge under `Levels A–C` CI gating while `WM-3` model code remains strictly held behind the `WM-2` gate.

## Post-review amendment note (2026-11-29)

- **Ratified and amended by [ADR-0074](0074-owner-morning-review-ratification-d3-po16-e7-r2-and-live-dev-r5-06.md) (2026-11-29, Owner Hamid Adesokan):** Hamid Adesokan confirmed `ADR-0073` as written (`D-01`, ratifying `PO-17` conditional acceptance), amended `D3` to `AUC <= max(0.60, real-vs-real disjoint control)` and authorized `WM-2` promotion and `WM-3` model code unlock once the 30-day `WM-2` Level E run passes (`D-02`), amended `PO-16` to lumped-riser time MMS and scheduled a `dReal4` container run for `PO-18` (`D-03`), and authorized uploading the held-out `E7` blind pack and salted answer keys to `pearland-petroleum-hidden` R2 (`D-04`).
- **Amended by [ADR-0075](0075-wm2-gate-promotion-po16-acceptance-and-wm3-unlock.md) (2026-11-29, authorized by Owner Hamid Adesokan via `ADR-0074`):** Lifts the `WM-2` hold and unlocks `WM-3` model code after 30-day x 5-seed `WM-2` Level A to E evidence passed, and advances `PO-16` to `accepted with conditions`.
- **Amended by [ADR-0076](0076-owner-post-wm3-rulings-po18-po19-e7-equinor-c7-c8-and-wp7-plan.md) (2026-11-29, Owner Hamid Adesokan):** Advances `PO-18` from `planned` to `accepted with conditions` under standalone Rachford-Rice flash scope (`D-07`) and directs `PO-19` `max-steps = 12` acceptance (`D-08`).
