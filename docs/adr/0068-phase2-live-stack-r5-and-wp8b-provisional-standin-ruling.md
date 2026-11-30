---
status: Decided
date: 2026-11-29
amends: ADR-0066
authority: Owner-delegated stand-in (Claude Fable 5.2, under ADR-0059, ADR-0064, and ADR-0067)
source_answers: docs/adr/answers/2026-11-29-claude-fable-phase2-r5-wp8b-review.md
---

# ADR-0068: Phase 2 live-stack `R5` and `WP-8B` provisional stand-in ruling (`APPROVED_PROVISIONAL_WITH_CONDITIONS`)

## Context

Under [ADR-0064](0064-r4-live-r2-r5-standin-databricks-wp8a-and-quint-ci.md) Decision 2 and [ADR-0067](0067-phase2-volume-r4-live-r5-r2-persistence-visibility-and-portable-docker.md) (`D2-A`, `D3-A`), the team executed the Phase 2 live-stack drills across PRs #55–#57 (`WP-4B` volume WAL/binlog/Litestream R2 drill, live-stack Scenario A & B plus in-process `DEV-R5-06` and persistent `WP-5` R2 Delta v3, and Dagster + primary Databricks Unity Catalog Volume `WP-8A` closure) and compiled the Phase 2 two-bucket R2 `WP-8B` bundle and live-stack `R5` `RunEvidence` package at commit `6e714ed` (`r5_phase2_live_stack_run_evidence.json` draft digest `3763389fa64fd81e965f468d21572fd18ba69052649151e61cf8169bfecd8f7d`).

On `2026-11-29` (`01:52Z` to `02:02Z`), Claude Fable 5.2 (`claude -p --model fable --effort high --permission-mode plan`) independently reproduced the offline Phase 2 bundle assembly, pinned-commit sister-repo smoke checks (13/13 artifacts), cross-digest bindings across PRs #55–#58, Parquet leak scanner injections, Scenario A/B gate mutations, and Phase 2 `R5` builder mutations. Its verbatim review is archived in [2026-11-29-claude-fable-phase2-r5-wp8b-review.md](answers/2026-11-29-claude-fable-phase2-r5-wp8b-review.md).

## Decision

Claude Fable 5.2, acting as owner-delegated stand-in under [ADR-0059](0059-overnight-night-run-delegation-and-standin-authority.md), [ADR-0064](0064-r4-live-r2-r5-standin-databricks-wp8a-and-quint-ci.md), and [ADR-0067](0067-phase2-volume-r4-live-r5-r2-persistence-visibility-and-portable-docker.md), amends [ADR-0066](0066-r5-slice1-provisional-run-evidence-standin-ruling.md) and rules **`APPROVED_PROVISIONAL_WITH_CONDITIONS`** covering:

1. **Phase 2 live-stack `R5` `RunEvidence`** (`fixtures/golden/r5_phase2_live_stack_run_evidence.json`) as a true and reproducible record for the envelope `LIVE_LOCAL_DOCKER_COMPOSE_END_TO_END_AND_CLOUDFLARE_R2_PERSISTENT` (Scenario A and Scenario B positive and duplicate paths on the live local Docker Compose stack and persistent Cloudflare R2 Delta v3, plus the five `DEV-R5-06` adverse and shift cases executed in-process).
2. **`WP-8B` `WorldExportBundle` v1 provisional certification** (`PPC-BUNDLE-V1-SLICE1-PHASE2-20261129`) at `QUALIFIED_PROVISIONAL` for Slice 1, bounded by the explicit scope limits in post-merge conditions 10–12.

This stand-in ruling **does not close the `R5` gate** (`r5_gate_closed: false`), **does not sign `R4`** (owner sign-off stays exclusively with Hamid Adesokan), **does not close `DEV-R5-06`**, and **does not release `WP-7`**. Hamid Adesokan may reverse this stand-in ruling at any time under [ADR-0059](0059-overnight-night-run-delegation-and-standin-authority.md).

### Pre-merge conditions (all 7 satisfied before PR #58 merge)

1. Correct the three inaccurate strings in `evaluations/wp8b_phase2_certification.py` (take `WP-4B` elapsed seconds from `wp4b_local_compose_qualification_evidence.json`, remove the unbacked volume-quota figure, and match the live Compose service count to its list).
2. Record that the five `DEV-R5-06` cases ran in-process, move `DEV-R5-06` from `closed_phase1_deviations` to open `deviations`, and annotate the `live_stack_scenario_a_and_b_and_dev_r5_06` labels accordingly.
3. Require `unauthorized_view.payload` to be present as a key and `null` in `_evaluate_scenario_b_gate`, with a regression unit test.
4. Make `build_phase2_live_r5_run_evidence` fail closed (`FAILED`) on all seven cross-artifact consistency mutations (recomputing summary flags from per-check records and verifying manifest digests on `--reuse-wp8b-artifacts`), with regression tests for all seven.
5. Fix the two Apache Parquet leak scanner causes in `evaluations/world_export_bundle_v1.py` (intact binary cell scanning and footer `created_by` + raw-layer scanning), add regression tests for all six cases, and run the fixed scanner read-only over all 13 uploaded observable R2 objects (`0` findings, `audit_sha256: 3b9e9d708c47c50dcf98ba6cd91d074a67ba4a6a21c3ea3b09b2aeecfd6a8cd1`).
6. Carry Scenario A's `qualification_verdict: "DRAFT"` and `qualification_note` in the Phase 2 `R5` record and state that the two deterministic scenario gates run on the in-process walkthroughs.
7. Regenerate only `fixtures/golden/r5_phase2_live_stack_run_evidence.json` from a clean tree with `decision: "APPROVED_PROVISIONAL_WITH_CONDITIONS"`, `review_record_path` pointing to `PPC-REVIEW-007`, and `ruling_adr: "ADR-0068"`, keeping the three reviewed `WP-8B` evidence files byte-identical (`d3ee22ed…b0b3`, `332b7c1e…a6f8`, `0c4be0c7…51ad`), confirming the PR number, and passing `scripts/check.sh`.

### Open post-merge conditions (preserved in `r5_phase2_live_stack_run_evidence.json`, `PPC-REVIEW-007`, and `PPC-PLAN-001`)

8. **`R5` stays open until Hamid Adesokan signs `R4`:** This stand-in ruling does not approve `R4`.
9. **`DEV-R5-06` stays open:** Either run the five adverse and shift cases against the live Docker Compose stores, or obtain Hamid Adesokan's decision that the in-process run satisfies `ADR-0067` `D2-A`.
10. **Smoke-level upstream checks cap `WP-8B` at `QUALIFIED_PROVISIONAL`:** EPM, ICE, and ECE checks remain smoke-level until those repositories publish machine-readable contracts; no document may describe them as deep upstream contract checks.
11. **Credential-boundary vs secret-content distinction:** Before any evaluation relying on secret scoring keys, add value-based leak detection and hidden content not reproducible from the repository; until then, describe HTTP 403 results strictly as proof of the R2 credential boundary.
12. **Per-cutoff delivery beyond dossiers:** Before external handoff to a cutoff-scoped consumer, define per-cutoff delivery for the observable Delta table and EPM KPI fixture (currently split by cutoff only in the Scenario B ECE dossiers).
13. **`WP-7` stays held:** `WP-7` and specialized `ds-business-process/1.0` ontology binding remain untouched per [ADR-0064](0064-r4-live-r2-r5-standin-databricks-wp8a-and-quint-ci.md) and [ADR-0067](0067-phase2-volume-r4-live-r5-r2-persistence-visibility-and-portable-docker.md).
14. **Verbatim record and reversal authority:** Archive the review verbatim in [2026-11-29-claude-fable-phase2-r5-wp8b-review.md](answers/2026-11-29-claude-fable-phase2-r5-wp8b-review.md), formalize it in [PPC-REVIEW-007](../enterprise-architecture/independent-review/PPC-REVIEW-007_Phase2_LiveStack_R5_WP8A_WP8B_Qualification_Report.md) and this stand-in ADR, and add dated status notes in `PPC-PLAN-001`. Hamid Adesokan may reverse this ruling at any time under [ADR-0059](0059-overnight-night-run-delegation-and-standin-authority.md).

## Considered options

- Closing `R5` or waiving `DEV-R5-06` live execution by stand-in ruling (rejected: `R4` sign-off and waiving `ADR-0067` `D2-A` belong exclusively to Hamid Adesokan).
- Holding Phase 2 `WP-8B` and `R5` certification entirely (not chosen: all digests reproduce bit-for-bit, `WP-8A` closed in PR #57, two-bucket R2 upload and HTTP 403 credential isolation are verified, and every remaining limit is documented explicitly in Conditions 8–14).

## Consequences

- `fixtures/golden/r5_phase2_live_stack_run_evidence.json` and [PPC-REVIEW-007](../enterprise-architecture/independent-review/PPC-REVIEW-007_Phase2_LiveStack_R5_WP8A_WP8B_Qualification_Report.md) record `APPROVED_PROVISIONAL_WITH_CONDITIONS` with `r5_gate_closed: false` and explicit envelope `LIVE_LOCAL_DOCKER_COMPOSE_END_TO_END_AND_CLOUDFLARE_R2_PERSISTENT`.
- `WorldExportBundle` `PPC-BUNDLE-V1-SLICE1-PHASE2-20261129` is certified at `QUALIFIED_PROVISIONAL` within Conditions 10–12.
- All four untouched Phase 1 `PPC-REVIEW-006` evidence files stay intact; PR #55's `WP-4B` update lineage is documented in `PPC-REVIEW-007`.

## Amendment note (2026-11-29)

- Amended by [ADR-0077](0077-owner-wp7-kickoff-rulings-d12-through-d17.md) (`D-12` through `D-17`): selectively releases Condition 13 (`WP-7` hold) for `WP-7B` (`PR-7.1` through `PR-7.3`) and pre-authorizes `PR-7.4` (`WP-7C` opt-in local Compose profiles per `D-13` Option A) once `PR-7.3` merges green, while keeping Condition 10 (`QUALIFIED_PROVISIONAL` ceiling until upstream releases land) in force and `WP-7A` held.
- Condition 12 closed (`WP-7B` `PR-7.2`): per-cutoff native Delta Lake (`_delta_log/`) tables and `epm_kpi_fixture.json` across Scenario C cutoffs (`pre_advisory`, `landfall_48h`, `post_landfall`) were exported via `evaluations/world_export_bundle_v2.py`, verified fail-closed, uploaded with SHA-256 round-trip verification to `pearland-petroleum-corp` R2, and recorded in `fixtures/golden/wp7b_scenario_c_evidence.json`.
- Condition 11 closed (`WP-7B` `PR-7.3`): blind ECE agent evaluation (`PPC-016`) generated a 256-bit OS CSPRNG-salted hidden scoring key (`reproducible_from_repo_only: false`) stored exclusively in `pearland-petroleum-hidden` R2 with live `r2-standard.env` HTTP `403 AccessDenied` proof, verified `0` leaks across value-based, affine-series, Parquet binary, and secret-token scans plus positive-control leak probes, and passed both recorded and live OpenRouter (`thinkingmachines/inkling-small`) runs with `100.0%` claim provenance coverage and `0` temporal future leaks (`fixtures/golden/wp7b_blind_ece_eval_evidence.json`).
