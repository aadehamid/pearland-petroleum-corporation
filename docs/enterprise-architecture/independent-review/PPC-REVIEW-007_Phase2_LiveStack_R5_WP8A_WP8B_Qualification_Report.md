# PPC-REVIEW-007 — Phase 2 Live-Stack R5, WP-8A Closure, and WP-8B Qualification Report

| Document control | Value |
|---|---|
| Document ID | `PPC-REVIEW-007` |
| Status | `APPROVED_PROVISIONAL_WITH_CONDITIONS` (Owner Stand-In Ruling, 2026-11-29; `r5_gate_closed: false`) |
| Report date | `2026-11-29` |
| Reviewed draft commit and digest | `6e714edfae75b0e084bf71353a4cbcc425b3877c` (`r5_phase2_live_stack_run_evidence.json` SHA-256 `3763389fa64fd81e965f468d21572fd18ba69052649151e61cf8169bfecd8f7d`) |
| Approved envelope | `LIVE_LOCAL_DOCKER_COMPOSE_END_TO_END_AND_CLOUDFLARE_R2_PERSISTENT` (live Compose positive/duplicate paths + in-process `DEV-R5-06`) |
| Stand-in reviewer | Claude Fable 5.2 (`claude -p --model fable --effort high --permission-mode plan --strict-mcp-config --mcp-config '{"mcpServers":{}}'`) |
| Verbatim review record | [2026-11-29-claude-fable-phase2-r5-wp8b-review.md](../../adr/answers/2026-11-29-claude-fable-phase2-r5-wp8b-review.md) |
| Governing decisions | [ADR-0059](../../adr/0059-overnight-night-run-delegation-and-standin-authority.md), [ADR-0062](../../adr/0062-po12a-signoff-openrouter-endpoint-and-local-hosting.md), [ADR-0064](../../adr/0064-r4-live-r2-r5-standin-databricks-wp8a-and-quint-ci.md), [ADR-0065](../../adr/0065-wp8a-databricks-quota-fallback-and-slice1-fixture-scope.md), [ADR-0066](../../adr/0066-r5-slice1-provisional-run-evidence-standin-ruling.md), [ADR-0067](../../adr/0067-phase2-volume-r4-live-r5-r2-persistence-visibility-and-portable-docker.md), [ADR-0068](../../adr/0068-phase2-live-stack-r5-and-wp8b-provisional-standin-ruling.md) |
| Phase 2 evidence files | [r5_phase2_live_stack_run_evidence.json](../../../fixtures/golden/r5_phase2_live_stack_run_evidence.json), [wp8b_phase2_world_export_bundle_v1_manifest.json](../../../fixtures/golden/wp8b_phase2_world_export_bundle_v1_manifest.json), [wp8b_phase2_sister_repo_smoke_evidence.json](../../../fixtures/golden/wp8b_phase2_sister_repo_smoke_evidence.json), [wp8b_phase2_r2_two_bucket_upload_evidence.json](../../../fixtures/golden/wp8b_phase2_r2_two_bucket_upload_evidence.json), [wp4b_local_compose_qualification_evidence.json](../../../fixtures/golden/wp4b_local_compose_qualification_evidence.json), [live_slice1_r5_execution_evidence.json](../../../fixtures/golden/live_slice1_r5_execution_evidence.json), [wp8a_persistent_wp5_dagster_parity_evidence.json](../../../fixtures/golden/wp8a_persistent_wp5_dagster_parity_evidence.json) |
| Provenance class | `DERIVED` from `SYNTHETIC` Slice 1 fixtures and live local Docker Compose, Cloudflare R2, and Databricks Free Edition runs. Pearland Petroleum Corporation is fictional. |

## 1. Verdict

Claude Fable 5.2, acting as owner-delegated stand-in on high effort under [ADR-0059](../../adr/0059-overnight-night-run-delegation-and-standin-authority.md), [ADR-0064](../../adr/0064-r4-live-r2-r5-standin-databricks-wp8a-and-quint-ci.md), and [ADR-0067](../../adr/0067-phase2-volume-r4-live-r5-r2-persistence-visibility-and-portable-docker.md), issued **`APPROVED_PROVISIONAL_WITH_CONDITIONS`** at `2026-11-29T02:02:00Z`.

Once pre-merge conditions 1 through 7 are satisfied (verified below), this stand-in ruling covers two deliverables:

1. **Phase 2 live-stack `R5` `RunEvidence`** (`fixtures/golden/r5_phase2_live_stack_run_evidence.json`) as a true and reproducible record for the envelope `LIVE_LOCAL_DOCKER_COMPOSE_END_TO_END_AND_CLOUDFLARE_R2_PERSISTENT` (Scenario A and Scenario B positive and duplicate paths across the live local Docker Compose stack and persistent Cloudflare R2 Delta v3, plus the five `DEV-R5-06` adverse and shift cases executed in-process).
2. **`WP-8B` `WorldExportBundle` v1 provisional certification** (`PPC-BUNDLE-V1-SLICE1-PHASE2-20261129`) at **`QUALIFIED_PROVISIONAL`** for Slice 1, subject to the explicit limits in open post-merge conditions 10–12.

This stand-in ruling **does not close the `R5` gate** (`r5_gate_closed: false`), **does not approve `R4`** (owner sign-off stays exclusively with Hamid Adesokan), **does not close `DEV-R5-06`**, and **does not release `WP-7`**. Hamid Adesokan may reverse this ruling at any time under [ADR-0059](../../adr/0059-overnight-night-run-delegation-and-standin-authority.md).

## 2. Digest lineage and Phase 1 preservation

All four untouched Phase 1 [PPC-REVIEW-006](PPC-REVIEW-006_R5_Slice1_RunEvidence_and_WP8B_Qualification_Report.md) evidence files (`r5_slice1_run_evidence.json`, `wp8b_world_export_bundle_v1_manifest.json`, `wp8b_sister_repo_smoke_evidence.json`, and `wp8a_live_databricks_parity_evidence.json`) remain preserved byte-identical on `main`. The fifth Phase 1 reference (`wp4b_local_compose_qualification_evidence.json`) was updated in PR #55 (`03155fd`) from the Phase 1 table/branch drill (`b5367c5c…3ecf`, retained in Git history at `aaa12d3`) to the Phase 2 full volume WAL, MySQL binlog PITR, and crash-safe Litestream `v0.3.13` R2 drill (`87242a6e…7cf1`).

| Artifact | SHA-256 | Lineage & independent check |
|---|---|---|
| `wp8b_phase2_world_export_bundle_v1_manifest.json` (canonical) | `d3ee22ed336e61daf620e416dc50b19f7e973f9a326aaa4fe6942aa32c2cb0b3` | Preserved byte-identical across review and regeneration |
| `wp8b_phase2_sister_repo_smoke_evidence.json` | `332b7c1ec2b01682b2e14cb6d6ef49dc2ee1d8ba2cdaf6f2b3f12ff66a68a6f8` | Preserved byte-identical; all 13 artifacts verified at `pinned_commit` |
| `wp8b_phase2_r2_two_bucket_upload_evidence.json` | `0c4be0c7a5b321d8f9b979086e6eb5b356732eeb97ac3b105fc5b93444a251ad` | Preserved byte-identical; 13 observable + 2 hidden readbacks + 3 HTTP 403 checks |
| Fixed Parquet leak scanner read-only R2 re-scan (`13` objects) | `3b9e9d708c47c50dcf98ba6cd91d074a67ba4a6a21c3ea3b09b2aeecfd6a8cd1` | `PASSED` (`0` findings) at `2026-11-29T02:05:12Z` on all 13 live R2 objects |
| Hidden canonical world snapshot (`60,380` bytes) | `dab64f1e1000f5beb5ba2e648b0703ebf9bd5c159c7f4b89a384f6114a5975df` | Uploaded strictly to `pearland-petroleum-hidden`; never committed to Git |
| Hidden evaluation scoring keys (`5,994` bytes) | `b9a4e547277a3920d99fa7b91ee93998f9b750888ea1d5f70107bdd8140f7a8c` | Uploaded strictly to `pearland-petroleum-hidden`; never committed to Git |
| Recomputed `WP-5` KPIs (`10` rows) | `bc002419b04c17974117ad350a0c3ded9c3a57b2fe224787fd43ec3f02234e09` | Bit-identical across PR #56 (`WP-5`), PR #57 (`WP-8A`), and PR #58 (`WP-8B` Delta) |
| `wp4b_local_compose_qualification_evidence.json` (PR #55) | `87242a6ebc1c355e0373cf9a968a6deea936a2de53dd9973496fb78d66367cf1` | Volume WAL/binlog/Litestream R2 drill (`72.096 s`, `8.0 MB`); stays `DRAFT` |
| `live_slice1_r5_execution_evidence.json` (PR #56) | `71600a8662742bec71500e443ddc907d21c535995cf33aefea9d80fa9e53b836` | Live Compose Scenario A & B + persistent `WP-5` Delta v3 + in-process `DEV-R5-06` |
| `wp8a_persistent_wp5_dagster_parity_evidence.json` (PR #57) | `671a5562c9d0a7a6f6d9999f3d8e4e29248dc6638ea4db98017f3438393aec6c` | `WP-8A` closed via Dagster + primary Databricks UC Volume (`0` drift, `0` cleanup errors) |

## 3. Resolution of pre-merge conditions (1–7)

1. **Inaccurate statements corrected (F1):** `DEV-R5-01` reads `wp4b["total_drill_elapsed_seconds"]` (`72.096 s <= 3600 s`) and `wp4b["r2_live_backup_restore"]["total_compressed_backup_mb"]` (`8.0 MB <= 5 GB`) dynamically; `DEV-R5-02` drops the unbacked volume-quota count; `DEV-R5-04` lists all 7 live local Docker Compose services and runtimes matching the list.
2. **`DEV-R5-06` scope made explicit (F2):** `DEV-R5-06` moved from `closed_phase1_deviations` into open `deviations` (`IN_PROCESS_PENDING_LIVE_OR_OWNER_ACCEPTANCE`), and `live_stack_scenario_a_and_b_and_dev_r5_06` carries `"dev_r5_06_execution_scope": "IN_PROCESS_OFFLINE_CI_SAFE"`.
3. **Scenario B `payload` key presence enforced (F3):** `_evaluate_scenario_b_gate` requires `"payload" in unauth and unauth["payload"] is None`, covered by a regression test in `tests/test_wp8b_r5_qualification.py`.
4. **Cross-artifact consistency enforced fail-closed (F4):** `_validate_wp8b_bundle_consistency` recomputes summary flags from per-check details (isolation HTTP 403 list `>= 3`, manifest digest binding, leak-audit binding, per-repo smoke status, adapter pin parity, and every observable/hidden upload digest), `--reuse-wp8b-artifacts` validates schema and cross-digests, and `tests/test_wp8b_phase2_certification.py` verifies all seven mutations return `FAILED`.
5. **Parquet leak scanner hardened and re-run read-only (F5):** `_decode_parquet_payload` scans `parquet_created_by` and returns intact binary cell buffers (`binary`, `large_binary`, `fixed_size_binary`) for recursive gzip/zlib/UTF-16/UTF-32/base64/hex scanning alongside raw archive probes; all six F5 cases are covered in `tests/test_wp8_parity_and_bundle.py`, and the fixed scanner re-scanned all 13 live uploaded observable objects on `pearland-petroleum-corp` read-only with `0` findings (`audit_sha256: 3b9e9d708c47c50dcf98ba6cd91d074a67ba4a6a21c3ea3b09b2aeecfd6a8cd1`).
6. **Scenario A `DRAFT` verdict and in-process gate scope preserved (F6):** `actual_output.wp5_scenario_a_deterministic_gate` carries Scenario A's `qualification_verdict: "DRAFT"` and `qualification_note`, and both deterministic gates state `"gate_scope": "IN_PROCESS_DETERMINISTIC_WALKTHROUGH"`.
7. **Clean regeneration of `r5_phase2_live_stack_run_evidence.json`:** Regenerated from a clean commit with `--reuse-wp8b-artifacts`, `decision: "APPROVED_PROVISIONAL_WITH_CONDITIONS"`, `ruling_adr: "ADR-0068"`, and `review_record_path` pointing here while keeping the three reviewed `WP-8B` evidence files byte-identical.

## 4. Open post-merge conditions (8–14)

- **Condition 8 (`DEV-R5-01`):** `R5` stays open (`r5_gate_closed: false`) until Hamid Adesokan signs `R4` (`WP-4B`).
- **Condition 9 (`DEV-R5-06`):** `DEV-R5-06` stays open until either the five adverse and shift cases execute against live Docker Compose stores or Hamid Adesokan records that the in-process run satisfies [ADR-0067](../../adr/0067-phase2-volume-r4-live-r5-r2-persistence-visibility-and-portable-docker.md) `D2-A`.
- **Condition 10 (`DEV-R5-05` / F7):** EPM, ICE, and ECE checks remain smoke-level until those repositories publish machine-readable contracts; `WP-8B` stays capped at `QUALIFIED_PROVISIONAL`.
- **Condition 11 (F8):** HTTP 403 proves the two-bucket R2 credential boundary, not that committed-repo-reproducible scoring content is secret; value-based leak detection and non-reproducible hidden content are required before blind secret evaluations.
- **Condition 12 (F9):** Cutoff splitting currently covers the Scenario B ECE dossiers (`10:00` vs `13:15`); per-cutoff delivery for the observable Delta table and EPM KPI fixture must be defined before cutoff-scoped external handoff.
- **Condition 13:** `WP-7` and specialized `ds-business-process/1.0` ontology binding remain held untouched.
- **Condition 14:** The verbatim review is archived in [2026-11-29-claude-fable-phase2-r5-wp8b-review.md](../../adr/answers/2026-11-29-claude-fable-phase2-r5-wp8b-review.md), formalized in [ADR-0068](../../adr/0068-phase2-live-stack-r5-and-wp8b-provisional-standin-ruling.md), and noted in [PPC-PLAN-001](../08-implementation/PPC-PLAN-001_Implementation_Work_Packages_and_Readiness.md). Hamid Adesokan may reverse this stand-in ruling at any time under [ADR-0059](../../adr/0059-overnight-night-run-delegation-and-standin-authority.md).
