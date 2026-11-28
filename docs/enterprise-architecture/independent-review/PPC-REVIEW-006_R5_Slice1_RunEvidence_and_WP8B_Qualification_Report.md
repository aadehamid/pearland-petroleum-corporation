# PPC-REVIEW-006 — R5 Slice 1 RunEvidence and WP-8B Qualification Report

| Document control | Value |
|---|---|
| Document ID | `PPC-REVIEW-006` |
| Status | `APPROVED_PROVISIONAL_WITH_CONDITIONS` (Owner Stand-In Ruling, 2026-11-28; `r5_gate_closed: false`) |
| Report date | `2026-11-28` |
| Reviewed draft commit and digest | `ec2f58d` (`r5_slice1_run_evidence.json` SHA-256 `d735098a632d4bf5a122ffe0479e44142888ad3c20086686a4b57e4f39185002`) |
| Final evidence commit and digest | `aaa12d308d2168ee8dfddbc6c335572120f1881f` (generated from clean code commit `04cb6f381de5ab6c2b0d4658e28fbf094e4ef601`; `r5_slice1_run_evidence.json` SHA-256 `e82b1146cff3856e3d60bda8825fc64b8cea8c5113adf6eab13b6e9bd3a1333a`) |
| Approved envelope | `IN_PROCESS_VERTICAL_SLICE_PLUS_SEPARATE_LIVE_DRILLS` |
| Stand-in reviewer | Claude Fable 5.2 (`claude -p --model fable --effort high --permission-mode plan --strict-mcp-config --mcp-config '{"mcpServers":{}}'`) |
| Verbatim review record | [2026-11-28-claude-fable-r5-standin-review.md](../../adr/answers/2026-11-28-claude-fable-r5-standin-review.md) |
| Governing decisions | [ADR-0059](../../adr/0059-overnight-night-run-delegation-and-standin-authority.md), [ADR-0062](../../adr/0062-po12a-signoff-openrouter-endpoint-and-local-hosting.md), [ADR-0063](../../adr/0063-fullstack-fastapi-template-perplexity-decider-and-claude-fable-reviewer.md), [ADR-0064](../../adr/0064-r4-live-r2-r5-standin-databricks-wp8a-and-quint-ci.md), [ADR-0065](../../adr/0065-wp8a-databricks-quota-fallback-and-slice1-fixture-scope.md), [ADR-0066](../../adr/0066-r5-slice1-provisional-run-evidence-standin-ruling.md) |
| Evidence files | [r5_slice1_run_evidence.json](../../../fixtures/golden/r5_slice1_run_evidence.json), [wp8b_world_export_bundle_v1_manifest.json](../../../fixtures/golden/wp8b_world_export_bundle_v1_manifest.json), [wp8b_sister_repo_smoke_evidence.json](../../../fixtures/golden/wp8b_sister_repo_smoke_evidence.json), [wp4b_local_compose_qualification_evidence.json](../../../fixtures/golden/wp4b_local_compose_qualification_evidence.json), [wp8a_live_databricks_parity_evidence.json](../../../fixtures/golden/wp8a_live_databricks_parity_evidence.json) |
| Provenance class | `DERIVED` from `SYNTHETIC` Slice 1 fixtures and separately executed local and cloud drills. Pearland Petroleum Corporation is fictional. |

## 1. Verdict

Claude Fable 5.2, acting as owner-delegated stand-in on high effort under [ADR-0064](../../adr/0064-r4-live-r2-r5-standin-databricks-wp8a-and-quint-ci.md) Decision 2, issued **`APPROVED_PROVISIONAL_WITH_CONDITIONS`** for the Slice 1 `R5` `RunEvidence` package at `2026-11-28T21:13:52Z`.

The stand-in ruling approves the package as a true and reproducible record for one named envelope only (`IN_PROCESS_VERTICAL_SLICE_PLUS_SEPARATE_LIVE_DRILLS`): the deterministic in-process Scenario A (`WP-5`) and Scenario B (`WP-6`) vertical slices, plus the separately executed live drills referenced in the manifest (`WP-4B`, `WP-5B`, `WP-8A`, and `Quint` CI). This ruling does not close the `R5` gate defined in [PPC-PLAN-001](../08-implementation/PPC-PLAN-001_Implementation_Work_Packages_and_Readiness.md) (`r5_gate_closed: false`), does not approve `R4`, does not close `WP-8A`, and does not certify `WP-8B`. Hamid Adesokan may reverse this stand-in ruling at any time under [ADR-0059](../../adr/0059-overnight-night-run-delegation-and-standin-authority.md).

## 2. Independent reproduction and digest lineage

Claude Fable 5.2 ran an independent read-only reproduction at commit `ec2f58d` under Python `3.12.13`, `numpy 2.5.5`, and `duckdb 2.0.1` using the launcher command `claude -p --model fable --effort high --permission-mode plan --strict-mcp-config --mcp-config '{"mcpServers":{}}'`. Every scenario, bundle, fixture, and benchmark digest matched bit-for-bit across repeated runs.

| Artifact or check | Reviewed draft (`ec2f58d`) | Final record (`aaa12d3`, from clean code commit `04cb6f3`) | Independent check |
|---|---|---|---|
| `r5_slice1_run_evidence.json` SHA-256 | `d735098a632d4bf5a122ffe0479e44142888ad3c20086686a4b57e4f39185002` | `e82b1146cff3856e3d60bda8825fc64b8cea8c5113adf6eab13b6e9bd3a1333a` | Rebuilt from clean tree after Conditions 1–3 |
| `wp8b_world_export_bundle_v1_manifest.json` canonical SHA-256 | `c78be8a008890a43f13806162beaa24dc6d1317a4d857fdb36b72ea596f4d744` | `c78be8a008890a43f13806162beaa24dc6d1317a4d857fdb36b72ea596f4d744` | Bit-identical across repeated assemblies |
| `wp8b_sister_repo_smoke_evidence.json` SHA-256 | `4369a02248a0df1eaf3c5084924c6598399db5ffc6405468430af4c898539069` | `648be6601da9036a2e3fef27d2ce610bc6d00ccfef43f5e172d75d4ce309a863` | Regenerated with `git --no-optional-locks` and declared ICE artifact check |
| `run_scenario_a_walkthrough` evidence SHA-256 | `a40d4c3d01efcd7426cfd3e1b7843e36bd405d304cca168271ba4b75f84017f4` | `a40d4c3d01efcd7426cfd3e1b7843e36bd405d304cca168271ba4b75f84017f4` | Identical across two independent runs |
| `run_scenario_b_walkthrough` evidence SHA-256 | `4e95eee45b8ac62aedbc1efef7e135a94cb3bd26144e959ab37918461b739e45` | `4e95eee45b8ac62aedbc1efef7e135a94cb3bd26144e959ab37918461b739e45` | Identical across two independent runs |
| `fixture_digest` | `94b13c258d16ad3737339aa3ddef7dcf8ccde381bed36c1fea8f38bf03492b9d` | `94b13c258d16ad3737339aa3ddef7dcf8ccde381bed36c1fea8f38bf03492b9d` | Unchanged |
| `run_eng_v07_mode_benchmark` (`PO-12a`, [ADR-0062](../../adr/0062-po12a-signoff-openrouter-endpoint-and-local-hosting.md)) | `all_holdout_gates_pass: true`, max relative residual `5.47e-16` | Identical | Recomputed deterministically (`po12a_plant_c5_gain_band_pass` remains `false`, superseded by the restated plant C3+ band in `ADR-0062`) |
| `wp4b_local_compose_qualification_evidence.json` SHA-256 | `b5367c5c27dd7de8f55780b9631f5d61ce90f2650cc39abb92e4ca5e30633ecf` | Identical | Self-digest verified; stays `DRAFT` pending owner `R4` sign-off |
| `wp8a_live_databricks_parity_evidence.json` SHA-256 | `77aaa72e7a0bc42e0bf5955a925e2cd1ef0c0af754699327fa1662b53217970a` | Identical | Self-digest verified; `wp8a_exit_criterion_met: false` |
| `WorldExportBundle` leak audit SHA-256 | `890b471c6b2ebe3f0f1c4780b1f02a7794f27fda18599994614974e5c02c3b04` | Identical | `PASSED`, `0` hidden fields found; negative plain/base64/gzip injections failed audit |

Per Condition 4 of [ADR-0066](../../adr/0066-r5-slice1-provisional-run-evidence-standin-ruling.md), the final `r5_slice1_run_evidence.json` stored in commit `aaa12d3` (`e82b1146…333a`, generated from clean code commit `04cb6f3`) differs from the reviewed draft (`d735098a…5002`) only in the recorded stand-in decision, review record path, timestamps, `code_config_model_digests.git_commit` (`04cb6f3`), the fields added for Conditions 1 through 3, and the two non-blocking cleanup fields (`command` path placeholder and regenerated `wp8b_sister_repo_smoke_sha256`). Every scenario, bundle, fixture, and benchmark value stayed identical.

## 3. Honesty boundaries verified

| Governance boundary | Status in this package |
|---|---|
| `R4` (`WP-4B`) sign-off stays with Hamid Adesokan ([ADR-0064](../../adr/0064-r4-live-r2-r5-standin-databricks-wp8a-and-quint-ci.md)) | Preserved. `wp4b_local_compose_qualification_evidence.json` stays `DRAFT` (`LIVE_R2_DRILL_VERIFIED_PENDING_SLICE1_VOLUME_WAL_AND_OWNER_SIGN_OFF`), and `r5_slice1_run_evidence.json` records `owner_signoff_required: true`. Claude Fable 5.2 did not approve `R4`. |
| `WP-8A` fixture parity is not cited as `WP-8A` exit ([ADR-0065](../../adr/0065-wp8a-databricks-quota-fallback-and-slice1-fixture-scope.md)) | Preserved. Both `wp8a_live_databricks_parity_evidence.json` and `r5_slice1_run_evidence.json` record `wp8a_exit_criterion_met: false` and `DEV-R5-02`. |
| `WP-7` and `ds-business-process/1.0` stay held ([ADR-0064](../../adr/0064-r4-live-r2-r5-standin-databricks-wp8a-and-quint-ci.md)) | Preserved. Zero `WP-7` or process-ontology binding code was added. |
| Provisional upstream adapters cap verdict at `QUALIFIED_PROVISIONAL` ([PPC-VERIFY-001](../07-scenarios-verification/PPC-VERIFY-001_Verification_and_Release_Qualification.md)) | Preserved. All four adapters (`EPM`, `ICE`, `EDI`, `ECE`) remain `PROVISIONAL_COMMIT_PIN`. |

## 4. Mandatory conditions and disposition status

### Pre-merge conditions (code/ADR changes in `04cb6f3`; regenerated approved evidence committed in `aaa12d3`)

1. **Envelope and Scenario A `DRAFT` preservation:** `actual_output.wp5_scenario_a` carries Scenario A's `qualification_verdict: "DRAFT"` and `qualification_note` verbatim, and the manifest sets `qualification_envelope: "IN_PROCESS_VERTICAL_SLICE_PLUS_SEPARATE_LIVE_DRILLS"` and `r5_gate_closed: false`.
2. **Adverse-case gating:** `_evaluate_scenario_a_gate` and `_evaluate_scenario_b_gate` gate `status` and both scenario log lines on every positive and adverse result, verified by regression unit tests covering all six degraded mutations tested by the reviewer.
3. **Unexercised plan cases (`DEV-R5-06`):** `r5_slice1_run_evidence.json` explicitly lists the unrun `PPC-PLAN-001` items: missing EDI adoption, unavailable downstream finance, the 6-hour shift baseline, Crash Point 2 occurring only in the separate `WP-4B` drill, and Scenario A duplicate delivery without crash injection.
4. **Clean regeneration and exact digest traceability:** Regenerated from clean commit `04cb6f3` with `decision: "APPROVED_PROVISIONAL_WITH_CONDITIONS"`, `decision_timestamp_utc: "2026-11-28T21:13:52Z"`, and `review_record_path` pointing to this report, with all scenario, bundle, fixture, and benchmark values verified unchanged.

### Open post-merge conditions (tracked in `r5_slice1_run_evidence.json`, `ADR-0066`, and `PPC-PLAN-001`)

5. **`R5` stays open while `R4` is unsigned:** Only Hamid Adesokan signs `R4` (`WP-4B`), including deciding when to run Slice 1 volume-level WAL/binlog/Litestream testing.
6. **Live-stack `WP-5` and `WP-6` execution or owner waiver:** Scenario A and Scenario B have not executed end to end through live Docker Compose stores and Cloudflare R2. Closing `R5` requires either running both slices on the live stack or an owner ADR accepting the in-process envelope. Until then, no document may claim Slice 1 ran end to end on the live stack.
7. **`WP-8A` open, `WP-8B` uncertified, `WP-7` held:** `WP-8A` awaits persistent version-pinned `WP-5` Delta tables on R2 and a Dagster-launched rerun (plus Hamid Adesokan's decision on the 54/50 Databricks Unity Catalog volume quota); `WP-8B` awaits `WP-8A` closure and the handoff fixes listed in Section 5; `WP-7` awaits Hamid Adesokan's specialized ontology.
8. **Stand-in record:** Claude Fable 5.2's verbatim review is archived in [2026-11-28-claude-fable-r5-standin-review.md](../../adr/answers/2026-11-28-claude-fable-r5-standin-review.md) and formalized in [ADR-0066](../../adr/0066-r5-slice1-provisional-run-evidence-standin-ruling.md).

## 5. `WP-8B` bundle and sister-repository smoke assessment

`fixtures/golden/wp8b_world_export_bundle_v1_manifest.json` validates against `schemas/world_export_bundle.schema.json` with zero errors and passes `audit_observable_for_hidden_leaks` (`0` hidden fields across all eight observable payloads and the observable manifest section). The read-only EDI smoke check validated the projected Refinery A `CFG-0` graph (40 nodes, 6 flow edges) against EDI's `schemas/canonical-world.schema.json` at both local HEAD (`0757da0`) and pinned commit `12a4a6a`, and failed on six negative mutations tested by the reviewer.

The bundle is **not yet certified**, and `WP-8B` remains open because of six explicit limits recorded in `DEV-R5-03`:

- `hidden_truth` references bind to small in-process summary descriptors (369 and 209 bytes), not full uploaded world snapshots or scoring keys.
- No `exports/world_bundle/observable/` or `evaluation/hidden/` artifacts have been uploaded to Cloudflare R2.
- `delta_tables` currently holds `delta_kpi_facts.json` rather than a published Delta Lake table.
- `ece_scenario_b_dossier.json` combines the `10:00` (`S2-D1`) view and the `13:15` (`S2-L2`) restated view in one file; split the dossier by cutoff before external handoff so an as-of `10:00` consumer never receives later restatement rows.
- The EPM, ICE, and ECE smoke checks verify artifact existence and basic structural invariants rather than deep upstream parsers.
- The smoke script inspected each local sister repository's `HEAD` (`aligned_main_commit`) rather than `pinned_commit`; 11 of 13 consumed artifacts are identical at the pin, while ICE `docs/LSC-002_Domain_Model.md` and ECE `docs/architecture/epm-ece-ppc-operating-model.md` differ between the pin and `HEAD`. Before `WP-8B` certification, either re-pin the adapters or check out and read artifacts directly at `pinned_commit`.
