---
status: Decided
date: 2026-11-29
amends: none
authority: Owner-delegated stand-in (Claude Fable 5.2, under ADR-0059 and ADR-0063)
source_answers: docs/adr/answers/2026-11-29-claude-fable-wm-tolerances-standin.md
---

# ADR-0071: Planned `PO-13`..`PO-20` register entries, `Levels A–E` starting tolerances, and `v2` observable/hidden tag boundary

## Context

[ADR-0070](0070-world-model-hardening-realism-skin-dynamic-fcc-and-assurance.md) approved the three-tier post-Slice-1 world-model hardening program (`WM-1` through `WM-3`) and required two items before `WM-1` implementation code starts: registering planned `PO-*` obligations in [PPC-REVIEW-004](../enterprise-architecture/independent-review/PPC-REVIEW-004_Proof_Obligation_and_Validation_Register.md) per [ADR-0050](0050-formal-verification-and-benchmark-stack.md), and proposing concrete `Levels A–E` starting tolerances. On `2026-11-29`, Hamid Adesokan authorized an overnight `/goal` run delegating engineering stand-in decisions to Claude Fable 5.2 under [ADR-0059](0059-overnight-night-run-delegation-and-standin-authority.md) and [ADR-0063](0063-fullstack-fastapi-template-perplexity-decider-and-claude-fable-reviewer.md).

## Decision (Owner-delegated stand-in ruling — Claude Fable 5.2, reversible)

Acting under `ADR-0059` and `ADR-0063`, Claude Fable 5.2 issued **`APPROVED_WITH_CONDITIONS`** (recorded verbatim in [2026-11-29-claude-fable-wm-tolerances-standin.md](answers/2026-11-29-claude-fable-wm-tolerances-standin.md)), without altering any owner text or owner-approved numbers from `ADR-0070`:

1. **Planned proof obligations `PO-13` through `PO-20` (Ruling 1):** Append eight `planned` rows to `PPC-REVIEW-004 §2` (raising version to `1.2.0`, leaving `PO-01`..`PO-12b` untouched, and excluding `FV6`/`FV7`): `PO-13` (`WM-1`/`FV1` realism skin non-mutation & skin invariants), `PO-14` (`WM-1`/`FV5` isolated SIS 2oo3 voting, C&E matrix, and trip sequences in Z3 + Quint), `PO-15` (`WM-1`/`FV10` Sparkplug B / OPC UA session & quality state machine), `PO-16` (`WM-2`/`FV2` MMS convergence order), `PO-17` (`WM-2`/`FV3` DAE index-1 Jacobian across operating grid), `PO-18` (`WM-2`/`FV4` `dReal4` nonlinear Arrhenius/flash bounds), `PO-19` (`WM-3`/`FV8` Quint tank certification & crude-switch safety/liveness), and `PO-20` (`WM-3`/`FV9` optional fast-surrogate output bounds). Every row keeps a mutant/counterexample check, and `scripts/check_quint.sh` must run each new Quint spec at its declared required depth or deeper (never below 8).
2. **`Levels A–E` starting tolerances (Ruling 2):** Record starting thresholds `A1`–`A8`, `B1`–`B3`, `C1`–`C6`, `D1`–`D3`, and `E1`–`E7` plus Conditions `2.1`–`2.9` in `PPC-REVIEW-004 §5`. CI gates on `Levels A–C`; versioned validation reports run `Level E` (`WM-1` on, with `E2` gated only when a console has at least 150 configured alarms and reported below that count), add `Level D` (`WM-2`, 5-fold contiguous-block `C2ST AUC < 0.60` plus power check `>= 0.90` on skin-off data), and add `E7` blind engineer review (`WM-3`, `<= 60` percent detection) across 30 simulated days and 5 pre-registered seeds. No PR may loosen a threshold it is the first to fail; `WM-2` rows and `B3`/`C5`/`D1`/`D2` are re-confirmed against APMonitor and `CEP-FCC-Benchmark` before `WM-2` implementation starts.
3. **`v2` observable/hidden tag boundary (Ruling 3):** Keep Slice 1 `fixtures/golden/refinery_a_ot_tags.yaml` byte-identical (pinned SHA-256 `80579952798a6103d3d74afcd873a24d1fb0e66aae91875a05bd68179c567cb4`). Add observable `fixtures/golden/refinery_a_ot_tags_v2.yaml` (`schema_version: "2.0.0"`, closed allowed key list covering v1 keys, historian compression, and alarms; all 22 v1 tags identical on every v1 key; `E4` configured alarm mix checked statically) paired with hidden `evaluation/hidden/refinery_a_realism_priors_v2.yaml` (all imperfection recipes with provenance class, source, and canary string). Enforce four mechanical checks against leaking realism priors into `observable/` without mutating Slice 1 `FORBIDDEN_OBSERVABLE_MARKERS`, and document `evaluation/` vs. `evaluations/` in `README.md`.

## Items flagged for owner review

Per Claude Fable 5.2's ruling, three items are surfaced for Hamid Adesokan's morning review (all reversible):

1. **Console alarm count threshold for `E2`:** `E2` (`0.5–2` alarms/10 min per console) is gated only when a console has `>= 150` configured alarms; below that count the report prints the rate and gates `E3` and `E4`.
2. **Repository visibility while `evaluation/hidden/refinery_a_realism_priors_v2.yaml` is committed:** While the repo is temporarily `PUBLIC` during CI sections (`ADR-0067`), committed hidden priors are visible in Git (the export boundary still blocks them from `observable/`); if Hamid wants priors private at all times, they can later move to the hidden R2 bucket.
3. **`WM-2` source re-confirmation (`Condition 2.3`):** `B3`, `C5`, `D1`, and `D2` are starting values to be re-confirmed against the APMonitor FCC and `CEP-FCC-Benchmark` sources before `WM-2` code begins.

## Consequences

- `PPC-REVIEW-004` advances to version `1.2.0` with `PO-13`..`PO-20` (`planned`) and `Levels A–E` starting thresholds, unblocking `WM-1` implementation cleanly.
- `fixtures/golden/refinery_a_ot_tags.yaml` and all Slice 1 bundles and tests remain untouched and byte-identical.

## Post-review amendment note (2026-11-29)

- **Ratified and amended by [ADR-0074](0074-owner-morning-review-ratification-d3-po16-e7-r2-and-live-dev-r5-06.md) (2026-11-29, Owner Hamid Adesokan):** Hamid Adesokan confirmed `ADR-0071` as written (`D-01`), amended `D3` (Condition 2.5) to `AUC <= max(0.60, real-vs-real disjoint control)` while keeping Condition 2.8 5-seed median gating (`D-02`), and amended `PO-16` to accept lumped-riser production-DAE time MMS (`D-03`).
- **Amended by [ADR-0076](0076-owner-post-wm3-rulings-po18-po19-e7-equinor-c7-c8-and-wp7-plan.md) (2026-11-29, Owner Hamid Adesokan):** Accepts standalone Rachford-Rice flash scope for `PO-18` (`D-07`), directs `PO-19` `max-steps = 12` acceptance (`D-08`), keeps `E7` `planned` pending a private historian archive (`D-09`), and authorizes formal `WM-3` Level C rows `C7` and `C8` in `PPC-REVIEW-004` (`D-10`).
