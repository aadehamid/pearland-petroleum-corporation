# Owner-Delegated Stand-In Ruling: WP-8A Databricks Volume Quota Fallback and Input Scope (2026-11-28)

Recorded verbatim from Claude Fable 5.2 (`claude -p --model fable --effort high --permission-mode plan`) acting as owner-delegated engineering stand-in under [ADR-0059](../0059-overnight-night-run-delegation-and-standin-authority.md) and [ADR-0063](../0063-fullstack-fastapi-template-perplexity-decider-and-claude-fable-reviewer.md) during the autonomous `/goal` run authorized by Hamid Adesokan in [ADR-0064](../0064-r4-live-r2-r5-standin-databricks-wp8a-and-quint-ci.md).

## Questions submitted

1. **`ADR-0055` `G2-a` copy mechanism fallback:** Live execution against Hamid's Databricks Free Edition workspace (warehouse `9aae1298333b43b0`, catalog `workspace`, isolated schema `ppc_wp8a_parity`) hit `QUOTA_EXCEEDED.UC_RESOURCE_QUOTA_EXCEEDED` (metastore holds 54 volumes against the 50-volume Free Edition limit). We must not delete Hamid's existing volumes. Options: (A, recommended) keep UC Volume Files API + `read_files` as the primary mechanism when quota allows, and authorize parameterized multi-row `INSERT INTO ... USING DELTA` from the DuckDB-exported R2 Delta Parquet file as the documented fallback when Free Edition returns `QUOTA_EXCEEDED` / `UC_RESOURCE_QUOTA_EXCEEDED`; or (B) block `WP-8A` until Hamid manually deletes 5+ volumes from his Databricks account.
2. **`WP-8A` input dataset scope:** `PPC-PLAN-001` `WP-8A` names pinned R2 Delta Gold/KPI tables from `WP-5`, whereas the live `pearland-petroleum-corp` R2 bucket currently holds no persistent `delta/` tables (`WP-5` currently runs as an in-process vertical slice). Options: (A, recommended) authorize running `WP-8A` live DuckDB-vs-Databricks parity by publishing deterministic Slice 1 observable Scenario A KPI input rows via `delta-rs` with `aws_conditional_put="etag"` to R2 under `_probe/`, syncing to Databricks Free Edition, and recording `input_source_scope` honestly as `SLICE1_OBSERVABLE_SYNTHETIC_FIXTURE_PENDING_PERSISTENT_WP5_DELTA_EXPORT`; or (B) publish permanent `delta/` tables to R2 first.

## Verbatim stand-in ruling (Claude Fable 5.2, 2026-11-28)

> I have read the ADRs and the branch, and my ruling is option A on both items, with the conditions below. I made no changes.
>
> ## Authority
>
> Both items are engineering choices that ADR-0063 passes to the stand-in. Option B of item 1 means deleting Hamid's Databricks volumes. Deleting remote data is a stop condition in ADR-0059, so that choice stays with Hamid.
>
> ## Item 1: copy mechanism fallback
>
> Ruling: A. The UC Volume Files API with `read_files` stays the primary mechanism. The parameterized multi-row `INSERT` into a managed Delta table is the authorized fallback when `CREATE VOLUME` returns `QUOTA_EXCEEDED` or `UC_RESOURCE_QUOTA_EXCEEDED`.
>
> Rationale: ADR-0055 G2-a says to stop only if no mechanism works. The WP-0 probe's mechanism still works. The block is the account's volume count, which you report as 54 against a limit of 50. The fallback still writes a workspace-managed Delta table from rows that passed through R2, so it meets G2-a.
>
> Mandatory conditions:
>
> 1. The fallback runs only on those two error codes. Any other error fails the run.
> 2. The fallback rows come from the Parquet file that DuckDB exported from the R2 Delta table. They never come from the in-memory rows.
> 3. The evidence records the mechanism used, the Parquet SHA-256, and the row count loaded into Databricks. The run fails if that count differs from the exported count.
> 4. The code sets a row cap of 1,000 for the fallback and fails above it. Full WP-5 Gold/KPI tables need the primary mechanism or a new ruling.
> 5. The run touches nothing outside `workspace.ppc_wp8a_parity`. Cleanup drops only objects the run created and never uses `CASCADE`.
> 6. No paid Databricks tier is used.
> 7. The morning log tells Hamid about the volume quota. Only Hamid decides whether to delete volumes.
>
> ## Item 2: input dataset scope
>
> Ruling: A. The live parity run may use the deterministic Slice 1 Scenario A fixture rows published to R2 under `_probe/`. It does not close WP-8A.
>
> Rationale: the fixture run proves two things. The recompute SQL gives the same values, NULL handling and threshold statuses in both engines, and the copy path works live. It does not prove parity over WP-5 output, which is what PPC-PLAN-001 names as the WP-8A input. Publishing permanent `delta/` tables is WP-5 work and should not be rushed to unblock this run.
>
> Mandatory conditions:
>
> 1. The evidence carries `input_source_scope: SLICE1_OBSERVABLE_SYNTHETIC_FIXTURE_PENDING_PERSISTENT_WP5_DELTA_EXPORT`.
> 2. The evidence states that the WP-8A exit criterion is not met. `PARITY_PASSED` applies to the fixture only.
> 3. PPC-PLAN-001 gets a dated note saying the same. No document, including a WP-8B certification, cites this run as WP-8A exit.
> 4. The hard-coded input rows are classed `SYNTHETIC`, not `DERIVED` as they are now. Recomputed values are `DERIVED` from `SYNTHETIC` inputs.
> 5. The rows hold observable values only. The run reads nothing from the canonical world or the hidden bucket.
> 6. R2 writes go only to `_probe/wp8a_parity_<run_tag>/` in the standard bucket. Cleanup deletes only that run's prefix.
> 7. The evidence records whether Dagster launched the run. The run that closes WP-8A must be launched by Dagster, as G2-a requires.
> 8. A tracked follow-up covers the persistent WP-5 Delta export. A rerun on those tables, pinned by table version, closes WP-8A.
>
> ## Existing evidence on the branch
>
> The fallback code and the evidence file were committed before this ruling (`14edb58`, `ed2d123`, `2441045`). `fixtures/golden/wp8a_live_databricks_parity_evidence.json` has no `input_source_scope` field, no exit-criterion field and no launcher record. Rerun after the conditions are in the code, and replace that file before the pull request opens.
