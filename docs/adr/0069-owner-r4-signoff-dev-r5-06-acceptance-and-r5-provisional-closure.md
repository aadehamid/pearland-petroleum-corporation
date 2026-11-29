---
status: Decided
date: 2026-11-29
amends: ADR-0064, ADR-0067, ADR-0068
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-11-29-owner-r4-r5-closure-rulings.md
---

# ADR-0069: Owner `R4` gate sign-off, in-process `DEV-R5-06` acceptance, `R5` `QUALIFIED_PROVISIONAL` closure, and continued `WP-7` hold

## Context

Phase 2 delivered five merged pull requests on `main` (`40c93bd`):

- PR #54 (`0a4aab5`): [ADR-0067](0067-phase2-volume-r4-live-r5-r2-persistence-visibility-and-portable-docker.md) and the portable macOS/Windows Docker workspace (`7,936 MB <= 8,192 MB`).
- PR #55 (`4c786e8`): Full local Docker Compose volume WAL (PostgreSQL 17 `archive_mode` + `pg_basebackup` PITR), MySQL 8.4 ROW binlog PITR, crash-safe Litestream `v0.3.13` SQLite WAL (`1.364 s` RPO after abrupt `docker kill`), and offline Neo4j `5.26.33` R2 drill (`72.096 s <= 3,600 s`, `7.6 MB <= 5 GB`, `3/3` HTTP 403) in `fixtures/golden/wp4b_local_compose_qualification_evidence.json` (`87242a6e…7cf1`, held in `DRAFT` exclusively for owner sign-off).
- PR #56 (`35d12f9`): Live-stack Scenario A and Scenario B positive/duplicate paths across all seven local Docker Compose services/runtimes, all five `DEV-R5-06` adverse/shift cases executed in-process, and persistent `WP-5` R2 Delta v3 (`s3://pearland-petroleum-corp/delta/kpi_store/slice1_gold_kpi_facts`).
- PR #57 (`97ec4fc`): `WP-8A` closed via Dagster and primary Databricks Free Edition Unity Catalog Volume Files API + `read_files` (`0` drift, `0` cleanup errors, KPI SHA-256 `bc002419…4e09`).
- PR #58 (`40c93bd`): `WP-8B` provisionally certified (`QUALIFIED_PROVISIONAL`) on two live Cloudflare R2 buckets with 3 HTTP 403 checks, 13/13 pinned-commit smoke checks, cutoff-split Scenario B dossiers, hardened Parquet leak scanner (`0` findings on all 13 live observable objects), and Claude Fable 5.2's stand-in ruling ([ADR-0068](0068-phase2-live-stack-r5-and-wp8b-provisional-standin-ruling.md), [PPC-REVIEW-007](../enterprise-architecture/independent-review/PPC-REVIEW-007_Phase2_LiveStack_R5_WP8A_WP8B_Qualification_Report.md)).

Under [ADR-0064](0064-r4-live-r2-r5-standin-databricks-wp8a-and-quint-ci.md) and [ADR-0068](0068-phase2-live-stack-r5-and-wp8b-provisional-standin-ruling.md) Conditions 8 and 9, `R5` stayed open (`r5_gate_closed: false`) strictly awaiting two owner-only rulings from Hamid Adesokan: final `R4` (`WP-4B`) sign-off and disposition of in-process `DEV-R5-06`.

## Decision

On `2026-11-29`, Hamid Adesokan issued three formal owner rulings (producing the resulting `R5` closure below), recorded verbatim in [2026-11-29-owner-r4-r5-closure-rulings.md](answers/2026-11-29-owner-r4-r5-closure-rulings.md):

1. **`R4` (`WP-4B`) gate sign-off (`APPROVE_R4`):** Approves the `WP-4B` live volume WAL, MySQL binlog PITR, crash-safe Litestream `v0.3.13`, and offline Neo4j R2 recovery drill (`fixtures/golden/wp4b_local_compose_qualification_evidence.json`, digest `87242a6ebc1c355e0373cf9a968a6deea936a2de53dd9973496fb78d66367cf1`) and **closes the `R4` gate** at `QUALIFIED_PROVISIONAL` (`r4_gate_closed: true`). This satisfies [ADR-0068](0068-phase2-live-stack-r5-and-wp8b-provisional-standin-ruling.md) Condition 8 (`DEV-R5-01`).
2. **`DEV-R5-06` scope acceptance (`ACCEPT_IN_PROCESS_CLOSE_R5`):** Accepts the five passing in-process `DEV-R5-06` adverse and 6-hour shift cases (`fixtures/golden/live_slice1_r5_execution_evidence.json`, digest `71600a8662742bec71500e443ddc907d21c535995cf33aefea9d80fa9e53b836`), paired with live Docker Compose Scenario A and B execution, as satisfying [ADR-0067](0067-phase2-volume-r4-live-r5-r2-persistence-visibility-and-portable-docker.md) `D2-A`. This satisfies [ADR-0068](0068-phase2-live-stack-r5-and-wp8b-provisional-standin-ruling.md) Condition 9 (`DEV-R5-06`).
3. **`R5` (`WP-5`, `WP-5B`, `WP-6`) provisional closure:** With both `ADR-0068` owner blockers (Conditions 8 and 9) now closed by Hamid Adesokan alongside Claude Fable 5.2's verified stand-in review ([PPC-REVIEW-007](../enterprise-architecture/independent-review/PPC-REVIEW-007_Phase2_LiveStack_R5_WP8A_WP8B_Qualification_Report.md)), the **Slice 1 `R5` gate is formally CLOSED at `QUALIFIED_PROVISIONAL`** (`r5_gate_closed: true`), bound cryptographically in `fixtures/golden/r4_r5_owner_closure_record.json`.
4. **Continued `WP-7` hold (`KEEP_WP7_HELD`):** `WP-7` and specialized `ds-business-process/1.0` ontology binding remain held untouched until Hamid Adesokan releases the specialized ontology.

## Preserved historical lineage and open post-Slice-1 conditions

- **Zero historical mutation:** `fixtures/golden/wp4b_local_compose_qualification_evidence.json` (`87242a6e…7cf1`) and `fixtures/golden/r5_phase2_live_stack_run_evidence.json` (`0eded4bd…fb7a`) remain preserved byte-identical so every digest pinned in `PPC-REVIEW-007` stays intact. The additive, digest-verified attestation `fixtures/golden/r4_r5_owner_closure_record.json` carries out the owner-approved promotion of `WP-4B` (`R4`) out of `DRAFT` to `QUALIFIED_PROVISIONAL` alongside formal `R5` gate closure.
- **Retained post-Slice-1 conditions (`ADR-0068` Conditions 10–13 and `DEV-R5-05`):** Slice 1 remains capped at **`QUALIFIED_PROVISIONAL`** (never full `QUALIFIED`) while all four upstream adapters (`EPM`, `ICE`, `EDI`, `ECE`) remain `PROVISIONAL_COMMIT_PIN` ([ADR-0042](0042-provisional-adapters-for-upstream-repositories.md)). Conditions 10 (smoke-level EPM/ICE/ECE checks), 11 (value-based leak checks and non-reproducible hidden content before secret evaluations), 12 (per-cutoff Delta/EPM delivery before cutoff-scoped external handoff), and 13 (`WP-7` hold) remain active for future phases.

## Considered options

- Editing `wp4b_local_compose_qualification_evidence.json` and `r5_phase2_live_stack_run_evidence.json` in place to carry out the promotion out of `DRAFT` (not chosen: mutating reviewed evidence files invalidates digests pinned in `PPC-REVIEW-007`; the additive cryptographic closure attestation carries out the promotion while preserving full audit lineage).
- Running `DEV-R5-06` against live Compose stores before closing `R5` (not chosen: Hamid Adesokan explicitly accepted the five passing in-process cases paired with live Compose Scenario A & B execution).

## Consequences

- `R4` (`WP-4B`), `R5` (`WP-5`, `WP-5B`, `WP-6`), `WP-8A`, and `WP-8B` reach a clean Slice 1 **`QUALIFIED_PROVISIONAL`** milestone boundary, verified mechanically in CI by `tests/test_r4_r5_owner_closure.py`.
- `WP-7` stays untouched, and any subsequent world-model hardening (e.g., L3–L5 realism skin, isolated SIS C&E matrix, or targeted dynamic unit physics) begins cleanly on top of closed Slice 1.

## Post-review amendment note (2026-11-29)

- **Amended by [ADR-0074](0074-owner-morning-review-ratification-d3-po16-e7-r2-and-live-dev-r5-06.md) (2026-11-29, Owner Hamid Adesokan):** Under Decision `D-06`, Hamid Adesokan directed executing the five `DEV-R5-06` adverse and shift cases against the live 7-service Docker Compose stores and recording that live-store evidence additively while preserving historical Slice 1 evidence files byte-identical. `WP-7` stays held.
