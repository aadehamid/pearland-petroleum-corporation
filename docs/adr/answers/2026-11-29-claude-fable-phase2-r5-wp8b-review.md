# Stand-in review of the Phase 2 `WP-8B` certification and live-stack `R5` `RunEvidence`

My verdict is `APPROVED_PROVISIONAL_WITH_CONDITIONS`. The package reproduces and its digests agree, but seven pre-merge conditions must be met before the approval takes effect. `r5_gate_closed` stays `false`, I do not sign `R4`, and `WP-7` stays held.

| Review record | Value |
|---|---|
| Reviewer | Claude Fable 5.2, owner-delegated stand-in under `ADR-0059`, `ADR-0064` and `ADR-0067` (`D2-A`, `D3-A`) |
| Reviewed commit | `6e714edfae75b0e084bf71353a4cbcc425b3877c` on `feat/wp8b-r2-certify-and-live-r5`, against `main` at `97ec4fc` |
| Evidence code commit | `92c99edc9c380a219ac22afcb4dde0df4b941ef5`, tracked tree clean in all three evidence files that record it |
| Review time | `2026-11-29T01:52Z` to `2026-11-29T02:02Z` |
| Provenance | `DERIVED` from `SYNTHETIC` Slice 1 fixtures. Pearland Petroleum Corporation is fictional. |

## 1. Scope and method

I read `ADR-0066`, `ADR-0067`, `ADR-0059`, `ADR-0064`, `PPC-REVIEW-006`, `REVIEW_STANDARDS.md`, the full `git diff main..HEAD` (11 files, 2,463 insertions, 18 deletions) and the four Phase 2 evidence files. I also read the three evidence files from PRs #55, #56 and #57 that the `R5` record cites.

I ran every reproduction with the repository read-only. My scripts and their output are outside the repository in `/tmp/ppc-standin-review-vQJBF8/`. The working tree was clean and `HEAD` was unchanged when I finished.

I did not do four things:

- I did not read any credential file.
- I did not contact Cloudflare R2, Databricks or Docker. The live facts rest on the committed evidence, its digests and my reading of the code. These facts are the 15 uploads, the readbacks, the three HTTP 403 responses, the Delta version 3 files and the live-stack run.
- I did not run the full `scripts/check.sh`. I ran the three suites that cover this change.
- I did not re-review PRs #55, #56 and #57, except where this package depends on a fact from them.

## 2. Reproduction results

| Check | Result |
|---|---|
| Unit suites | `tests/test_wp8b_phase2_certification.py` 2 of 2 pass. `tests/test_wp8b_r5_qualification.py` 4 of 4 pass. `tests/test_wp8_parity_and_bundle.py` 5 of 5 pass. |
| Self-digests | All 9 evidence files with an `evidence_sha256` field recompute to the recorded value. |
| Cross-digests | All 21 bindings I checked hold. They are listed in section 6. |
| Rebuild of the `R5` record | I rebuilt it from the committed inputs with the recorded commit and timestamp. The result is `3763389f…8f7d`, identical to the committed file. |
| Offline bundle assembly, run twice | Verdict `QUALIFIED_PROVISIONAL`, leak audit `PASSED` with 0 findings, audit digest `b627646d…7450` equal to the committed manifest. |
| Observable payloads | 8 of 13 reproduce bit-for-bit offline. The other 5 are the Delta files written on R2, which cannot be rebuilt offline. |
| Hidden payloads | Both reproduce bit-for-bit offline: `dab64f1e…75df` (60,380 bytes) and `b9a4e547…7a8c` (5,994 bytes). |
| KPI digest | An offline Delta table (version 0, 10 rows, read with `deltalake`) recomputes to `bc002419…4e09`. The live `WP-5` run, the `WP-8A` parity run and the exported R2 table record the same value. |
| Scenario digests | Scenario A `a40d4c3d…17f4` and Scenario B `4e95eee4…9e45`, both equal to `PPC-REVIEW-006`. `fixture_digest` `94b13c25…2b9d` is unchanged. |
| Pinned-commit smoke checks | All four pass. All 13 artifact digests equal the committed evidence and an independent `git show <pin>:<path>`. |
| Leak scanner injections | 36 hidden-marker injections. 30 failed the audit as required. 6 passed the audit (finding F5). Three clean Parquet files passed. |
| Scenario gate sweep | 42 gated keys, four mutations each. One mutation still passes (finding F3). |
| Record builder mutations | 12 mutations. 5 set `status` to `FAILED`. 7 kept the passing status (finding F4). |
| Secret scan | No email address, URL, endpoint host, token or account identifier in the four evidence files or the hidden payloads. |

## 3. The four verification items

### 3.1 Phase 1 evidence files

This branch changes no Phase 1 file. `git diff main..HEAD` touches no file under `docs/` and none of the five `PPC-REVIEW-006` evidence files.

Four of the five still match the digests in `PPC-REVIEW-006`: `r5_slice1_run_evidence.json` (`e82b1146…333a`), the Phase 1 bundle manifest (`c78be8a0…d744`), the Phase 1 smoke evidence (`648be660…a863`) and `wp8a_live_databricks_parity_evidence.json` (`77aaa72e…970a`).

The fifth, `wp4b_local_compose_qualification_evidence.json`, changed on `main` in PR #55 (commit `03155fd`). Its digest is now `87242a6e…7cf1`. The Phase 1 `R5` record still cites `b5367c5c…3ecf`, which exists only in Git history at `aaa12d3`. This branch did not cause that change. `PPC-REVIEW-007` should state the lineage.

### 3.2 The six `WP-8B` gaps from `PPC-REVIEW-006` section 5

| Gap | Status | Basis |
|---|---|---|
| Real Delta table | Closed | The manifest lists four `_delta_log` commit files (versions 0 to 3) and one Snappy Parquet file of 6,084 bytes. The R2 evidence records a DuckDB `delta_scan` of 10 rows with the matching KPI digest. I did not fetch the R2 files. |
| Scenario B dossiers split at 10:00 and 13:15 | Closed for the dossiers | The 10:00 dossier contains none of `S2-P2`, `S2-L2`, `13:05`, `13:12`, `13:15`. A poisoned input makes the builder raise an error. See finding F9 for the rest of the bundle. |
| 13 of 13 artifacts read at `pinned_commit` | Closed | All four pins differ from the local `HEAD` of their repository. The two artifacts that `PPC-REVIEW-006` named as changed (ICE `docs/LSC-002_Domain_Model.md`, ECE `docs/architecture/epm-ece-ppc-operating-model.md`) differ at `HEAD` and match at the pin. This proves the read is at the pin. |
| Deeper EPM, ICE, EDI and ECE checks | Closed for EDI, partly closed for EPM, ICE and ECE | See finding F7. |
| Full hidden payloads on `pearland-petroleum-hidden` | Closed, with a caveat | The payloads grew from 369 and 209 bytes to 60,380 and 5,994 bytes. See finding F8. |
| Live two-bucket upload and HTTP 403 isolation | Closed on the evidence | The evidence records 13 observable objects, 2 hidden objects and three `AccessDenied` responses (two `GetObject`, one `ListObjectsV2`). All 15 keys, digests and sizes equal the manifest. I did not re-run it. |

### 3.3 Permissive defaults in the scenario gates

The change removes all seven explicit defaults. In `_evaluate_scenario_a_gate` these were `checkpoint_immutable`, `otel_restricted_redacted` and `guest_card_count`. In `_evaluate_scenario_b_gate` these were `pre_receipt_0925.release_status`, `decision_s2_d1_1000.status`, `restated_1315.status` and `unauthorized_view.release_status`. Three `bool(...)` checks became `is True`. Two new `release_status` checks were added.

One implicit default remains. See finding F3.

### 3.4 Honesty boundaries

| Boundary | Result |
|---|---|
| `R4` sign-off stays with Hamid Adesokan | Holds. The builder hardcodes `r5_gate_closed: false`. The record keeps `DEV-R5-01` open, the `WP-4B` verdict `DRAFT` and `owner_signoff_required: true`. Every mutation I ran left `r5_gate_closed` at `false`. |
| `WP-7` stays held | Holds. The diff adds no `WP-7` or `ds-business-process/1.0` code. |
| Provisional adapters cap the verdict | Holds. All four adapters are `PROVISIONAL_COMMIT_PIN`. A manifest verdict of `QUALIFIED` makes the builder return `FAILED`. |
| Zero secrets, emails and endpoints | Holds. The only matches were key names in code and the file name `po10_policy_authorization.qnt`. |
| True statements in the record | Does not fully hold. See findings F1, F2 and F6. |

## 4. Findings

**F1. Three statements in the `R5` record are wrong or unsupported.** Each is a hardcoded string in `evaluations/wp8b_phase2_certification.py`.

- `DEV-R5-01` (line 1054) says the drill took "< 68 s". The `WP-4B` evidence records `total_drill_elapsed_seconds: 72.096`.
- `DEV-R5-02` (line 1079) says "36/50 volume quota unchanged". No evidence file records a quota figure. `ADR-0067` records `21 / 50`.
- `DEV-R5-04` (line 1102) says "all 6 live Docker Compose stores" and then lists seven names.

**F2. The record closes `DEV-R5-06` under a live-stack label, but the five cases ran in-process.** The docstring of `run_dev_r5_06_adverse_and_shift_suite` (`evaluations/live_slice1_runner.py:303`) says "offline and CI-safe". The suite uses SQLite files and local Delta directories in a temporary directory. The live run calls the suite at line 1186 and has no crash injection of its own. The record reports the result under `live_stack_scenario_a_and_b_and_dev_r5_06`, inside the envelope `LIVE_LOCAL_DOCKER_COMPOSE_END_TO_END_AND_CLOUDFLARE_R2_PERSISTENT`.

`ADR-0067` `D2-A` asks for Scenario A and Scenario B on the live stores "including the unrun `DEV-R5-06` adverse and shift cases". In the same ruling the owner rejected an in-process waiver (`D2-B`). I will not decide for the owner that an in-process run meets `D2-A`.

**F3. One scenario gate path still passes on missing evidence.** `unauth.get("payload") is None` (`evaluations/wp8b_and_r5_qualification.py:612`) is true when the `payload` key is absent. Removing `unauthorized_view.payload` from Scenario B evidence leaves the gate passing.

**F4. The record builder does not check that its three `WP-8B` inputs describe the same bundle.** The committed files are consistent, and I checked each binding. The code and the tests do not enforce it. These seven mutations kept `status` at `PASSED_PHASE2_LIVE_R5_WP8A_WP8B_CHECKS`:

- An isolation check with HTTP 200 while the summary flag stays `true`.
- An empty isolation check list.
- R2 evidence that cites a different manifest digest.
- Smoke evidence that cites a different leak audit digest.
- A smoke check with status `FAILED` while the summary flag stays `true`.
- Manifest pins that differ from the adapter manifests.
- A manifest hidden reference that differs from the uploaded object.

The `--reuse-wp8b-artifacts` path also loads the manifest with no digest check.

**F5. The Parquet leak scanner passes six encoded-marker cases.** The six are:

- gzip of the marker in a `binary` cell.
- zlib of the marker in a `binary` cell.
- gzip in a `large_binary` cell.
- gzip in a `fixed_size_binary` cell.
- A UTF-16 marker in a `binary` cell under Zstandard page compression.
- A base64 marker in the footer `created_by` field.

There are two causes in `evaluations/world_export_bundle_v1.py`. Line 361 renders byte values with `default=str`, which destroys the bytes. Line 383 returns as soon as the Parquet decode succeeds, so the gzip, base64 and hex layers never run on the raw file.

The committed bundle is not affected. Its one Parquet file has only `string` and `double` columns.

**F6. The Phase 2 record drops Scenario A's `DRAFT` verdict.** `ADR-0066` condition 1 required the `R5` record to carry Scenario A's `qualification_verdict: "DRAFT"` and `qualification_note`. The Scenario A evidence still has both. The Phase 2 record reports only `passed: true` and a digest.

The strict gates run on the in-process walkthroughs. The record accepts the live-stack result through five fields of the PR #56 evidence. The record should say so.

**F7. For EPM, ICE and ECE the upstream side of the check is still existence and substring.**

- EPM. The check looks for the words "KPI", "Operational" and "Market" and for at least one portfolio segment. It checks the five fixture KPI names against PPC's own `semantic/mappings/epm_kpi_bindings.yaml`. None of the five names appears in the three EPM artifacts that the check consumes at the pin.
- ICE. The check requires two files to be non-empty. The tag pattern `_ICE_TAG_RE` is defined in PPC. The field name `all_tags_match_isa95_pattern` claims more than the check does.
- ECE. The check requires the substring "PPC" and two non-empty files.
- EDI. This check is real. The projected graph (40 nodes, 6 flow edges) validates against the pinned schema, and one negative mutation fails.

The new depth is on PPC's own payloads. That is acceptable under the provisional ceiling, because the upstream repositories publish no machine-readable contract for these three.

**F8. The HTTP 403 result proves the credential boundary, not that the content is secret.**

- I rebuilt both hidden payloads bit-for-bit from the repository with no credentials.
- In the scoring keys, 12 of 14 string-valued expected answers also appear in the observable payloads.
- The hidden `wp5_gold_kpi_reference_rows` are identical to the observable `epm_slice1_kpi_fixtures.json` rows.
- The leak audit searches for nine marker strings. It does not compare values.

**F9. The cutoff split covers the dossiers only.** The observable Delta table and `epm_slice1_kpi_fixtures.json` both carry the `S2-L2` row effective at `13:05`. The manifest has no cutoff field per artifact. A consumer scoped to 10:00 who receives the whole observable prefix receives the restatement row.

**F10. Three smaller notes.**

- The record cites `closed_in_pr: "#58"`, and no PR is open yet. The repository has 57 pull requests, so 58 is the next number only if nothing else is opened first.
- The `WP-8A` closure rests on `dagster_execution_mode: in_process_ephemeral_instance` with `dagster_coordinator_enforced: false`. The record carries both fields openly.
- The bundle `branch_id` is `scn-a-baseline`, although the bundle also holds Scenario B content on `scn-b-s2`.

## 5. Conditions

### Pre-merge conditions

1. Correct the three statements in F1. Take the elapsed time from the `WP-4B` evidence. Remove the quota figure or cite evidence for it. Make the store count match the list.
2. Record that the five `DEV-R5-06` cases ran in-process. Move `DEV-R5-06` from `closed_phase1_deviations` to `deviations` with that narrowed scope, and annotate the `live_stack_…_and_dev_r5_06` labels.
3. Make the Scenario B gate require the `payload` key to be present and `null`. Add a regression test that removes the key.
4. Make the record builder return `FAILED` for each of the seven mutations in F4. Recompute the summary flags from the per-check details. Verify the manifest digest on the `--reuse-wp8b-artifacts` path. Add a regression test for each.
5. Fix the two scanner causes in F5 and add regression tests for the six cases. Then run the fixed scanner over the 13 uploaded observable objects with read-only access and record the result.
6. Carry Scenario A's `qualification_verdict` and `qualification_note` in the Phase 2 record, and state that the two scenario gates run on the in-process walkthroughs.
7. Regenerate only `r5_phase2_live_stack_run_evidence.json`, from a clean tree, with these properties:
   - `decision: "APPROVED_PROVISIONAL_WITH_CONDITIONS"`.
   - `review_record_path` points to `PPC-REVIEW-007`.
   - `ruling_adr: "ADR-0068"`.
   - The three `WP-8B` evidence files stay byte-identical: manifest `d3ee22ed…b0b3`, smoke `332b7c1e…a6f8`, R2 upload `0c4be0c7…51ad`.
   - The PR number is confirmed.
   - `scripts/check.sh` passes.

If a condition cannot be met, the verdict is `HOLD` until the owner or the stand-in rules again.

### Open post-merge conditions

8. `R5` stays open until Hamid Adesokan signs `R4`. This review does not approve `R4`.
9. `DEV-R5-06` stays open until one of two things happens. Either the five cases run against the live Docker Compose stores, or Hamid Adesokan records that the in-process run meets `ADR-0067` `D2-A`.
10. The EPM, ICE and ECE checks stay smoke-level until those repositories release machine-readable contracts. No document may describe them as deep contract checks. `WP-8B` stays capped at `QUALIFIED_PROVISIONAL`.
11. Before any evaluation that depends on secret scoring keys, add a value-based leak check and hidden content that the repository cannot reproduce. Until then, documents describe the HTTP 403 result as proof of the credential boundary.
12. Before external handoff to a cutoff-scoped consumer, define per-cutoff delivery for the Delta table and the EPM KPI fixture.
13. `WP-7` and the `ds-business-process/1.0` binding stay held.
14. Archive this review verbatim. Formalize it in `PPC-REVIEW-007` and stand-in `ADR-0068`, with a dated status note in `PPC-PLAN-001`. Hamid Adesokan may reverse it at any time under `ADR-0059`.

## 6. Digest lineage for `PPC-REVIEW-007`

| Artifact | SHA-256 at `6e714ed` | Check |
|---|---|---|
| `r5_phase2_live_stack_run_evidence.json` (`evidence_sha256`) | `3763389fa64fd81e965f468d21572fd18ba69052649151e61cf8169bfecd8f7d` | Rebuilt bit-for-bit. Condition 7 replaces it. |
| `wp8b_phase2_world_export_bundle_v1_manifest.json` (canonical) | `d3ee22ed336e61daf620e416dc50b19f7e973f9a326aaa4fe6942aa32c2cb0b3` | Equal in the R2 evidence and the `R5` record. |
| `wp8b_phase2_sister_repo_smoke_evidence.json` | `332b7c1ec2b01682b2e14cb6d6ef49dc2ee1d8ba2cdaf6f2b3f12ff66a68a6f8` | Self-digest holds. All 13 artifact digests reproduced. |
| `wp8b_phase2_r2_two_bucket_upload_evidence.json` | `0c4be0c7a5b321d8f9b979086e6eb5b356732eeb97ac3b105fc5b93444a251ad` | Self-digest holds. Not re-executed. |
| Leak audit | `b627646dbdf9283f5516c826879f8ac436a7b2e7a339993e47d30d7affe27450` | Reproduced offline. |
| Hidden canonical world snapshot | `dab64f1e1000f5beb5ba2e648b0703ebf9bd5c159c7f4b89a384f6114a5975df` | Reproduced offline. |
| Hidden evaluation scoring keys | `b9a4e547277a3920d99fa7b91ee93998f9b750888ea1d5f70107bdd8140f7a8c` | Reproduced offline. |
| Recomputed `WP-5` KPIs | `bc002419b04c17974117ad350a0c3ded9c3a57b2fe224787fd43ec3f02234e09` | Reproduced offline. Equal across PRs #56, #57 and this package. |
| `live_slice1_r5_execution_evidence.json` (PR #56) | `71600a8662742bec71500e443ddc907d21c535995cf33aefea9d80fa9e53b836` | Self-digest holds. |
| `wp8a_persistent_wp5_dagster_parity_evidence.json` (PR #57) | `671a5562c9d0a7a6f6d9999f3d8e4e29248dc6638ea4db98017f3438393aec6c` | Self-digest holds. |
| `wp4b_local_compose_qualification_evidence.json` (PR #55) | `87242a6ebc1c355e0373cf9a968a6deea936a2de53dd9973496fb78d66367cf1` | Self-digest holds. |

The cross-digest checks also confirmed three more things. The design basis, `CFG-0` topology, OT tags, oracle, policy thresholds, bundle schema and EPM bindings file digests equal the files on disk. All five Quint specification digests equal the files. All three Phase 2 evidence files record the same code commit.

## 7. Stand-in verdict

**`APPROVED_PROVISIONAL_WITH_CONDITIONS`.**

The approval takes effect when pre-merge conditions 1 to 7 are met. It then covers two things:

- The Phase 2 `R5` `RunEvidence` is a true record for the envelope `LIVE_LOCAL_DOCKER_COMPOSE_END_TO_END_AND_CLOUDFLARE_R2_PERSISTENT`. That envelope means Scenario A and Scenario B positive and duplicate paths on the live stack, plus the five `DEV-R5-06` cases in-process.
- `WorldExportBundle` `PPC-BUNDLE-V1-SLICE1-PHASE2-20261129` is certified at `QUALIFIED_PROVISIONAL` for Slice 1, within the limits in findings F7, F8 and F9.

The approval does not close the `R5` gate, does not sign `R4`, does not close `DEV-R5-06` and does not release `WP-7`.

I saved nothing to the shared project memory, and I wrote no plan file, because this session was read-only.
