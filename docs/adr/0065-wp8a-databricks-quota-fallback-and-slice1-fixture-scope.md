---
status: Decided
date: 2026-11-28
amends: ADR-0055
authority: Owner-delegated stand-in (Claude Fable 5.2)
source_answers: docs/adr/answers/2026-11-28-claude-fable-wp8a-standin.md
---

# ADR-0065: `WP-8A` Databricks volume-quota fallback and Slice 1 synthetic fixture parity scope

## Context

While running live `WP-8A` DuckDB-vs-Databricks Free Edition KPI parity under [ADR-0055](0055-slice1-hosting-observability-postgres-workflow-and-databricks-sync.md) (`G2-a`) and [ADR-0064](0064-r4-live-r2-r5-standin-databricks-wp8a-and-quint-ci.md), two narrow engineering issues surfaced:

1. `CREATE VOLUME IF NOT EXISTS workspace.ppc_wp8a_parity.staging` failed with `QUOTA_EXCEEDED.UC_RESOURCE_QUOTA_EXCEEDED` because the owner's Databricks Free Edition metastore currently holds 54 Unity Catalog volumes against the 50-volume Free Edition limit. Under [ADR-0059](0059-overnight-night-run-delegation-and-standin-authority.md), an agent must never delete remote owner data.
2. `PPC-PLAN-001` names pinned R2 Delta Gold/KPI tables from `WP-5` as `WP-8A` inputs, whereas the live `pearland-petroleum-corp` R2 bucket does not yet contain persistent `delta/` tables because `WP-5` runs as an in-process vertical slice.

Under [ADR-0059](0059-overnight-night-run-delegation-and-standin-authority.md) and [ADR-0063](0063-fullstack-fastapi-template-perplexity-decider-and-claude-fable-reviewer.md), Claude Fable 5.2 on high effort issued an owner-delegated engineering stand-in ruling saved verbatim in [2026-11-28-claude-fable-wp8a-standin.md](answers/2026-11-28-claude-fable-wp8a-standin.md).

## Decision

Claude Fable 5.2, acting as owner-delegated engineering stand-in, ruled **Option A** on both items with mandatory conditions:

1. **Copy mechanism fallback (`ADR-0055` `G2-a`):**
   - The Unity Catalog Volume Files API with `read_files` remains the primary copy mechanism.
   - Parameterized multi-row `INSERT INTO ... USING DELTA` into a workspace-managed Delta table is the authorized fallback **only** when `CREATE VOLUME` fails with `QUOTA_EXCEEDED` or `UC_RESOURCE_QUOTA_EXCEEDED`. Any other error fails the run.
   - Fallback rows must come exclusively from the Parquet file exported by DuckDB from the R2 Delta table, never from in-memory rows.
   - The evidence records the mechanism used, the exported Parquet SHA-256, and the row count loaded into Databricks, failing the run if the loaded count differs from the exported count.
   - The fallback enforces a hard row cap of `1,000` rows and fails above that cap; full `WP-5` Gold/KPI tables require the primary mechanism or a new ruling.
   - The run touches nothing outside `workspace.ppc_wp8a_parity`, drops only objects it created, never uses `CASCADE`, and uses no paid Databricks tier.
   - The handoff report notifies Hamid Adesokan of the 54/50 Databricks volume quota; only the owner decides whether to delete existing volumes.

2. **`WP-8A` input dataset scope and exit status:**
   - The live parity run may publish deterministic Slice 1 observable Scenario A fixture rows to `pearland-petroleum-corp` under `_probe/wp8a_parity_<run_tag>/` via `delta-rs` (`aws_conditional_put="etag"`), sync them into Databricks Free Edition, and clean up only that run's prefix.
   - This fixture parity run **does not close `WP-8A`**. `PARITY_PASSED` applies strictly to the synthetic fixture.
   - The evidence records `input_source_scope: SLICE1_OBSERVABLE_SYNTHETIC_FIXTURE_PENDING_PERSISTENT_WP5_DELTA_EXPORT`, `wp8a_exit_criterion_met: false`, and whether Dagster launched the run (`launched_by`).
   - Hard-coded input rows are classed `SYNTHETIC`; recomputed values are classed `DERIVED` from `SYNTHETIC` inputs. Input rows contain observable values only and read nothing from the canonical world or hidden bucket.
   - `PPC-PLAN-001` records a dated note stating that the fixture run does not satisfy `WP-8A` exit, and no document (including a `WP-8B` certification) may cite the fixture run as `WP-8A` exit.
   - **Tracked follow-up:** Publish persistent version-pinned `WP-5` Delta Gold/KPI tables to R2 and execute a Dagster-launched `WP-8A` rerun (`wp8a_databricks_kpi_parity_job` with `ppc/delta_table` run tags) over those tables to close `WP-8A`.

## Considered options

- Blocking `WP-8A` live verification until the owner manually deletes five or more existing Databricks volumes (not chosen; deleting remote owner data stays with the owner, and parameterized `USING DELTA` ingest from R2-exported Parquet satisfies `ADR-0055` `G2-a` within the 1,000-row cap).
- Publishing ad-hoc permanent `delta/` tables to R2 during `WP-8A` (not chosen; persistent `WP-5` Delta publication belongs to `WP-5` and is tracked separately).

## Consequences

- [ADR-0055](0055-slice1-hosting-observability-postgres-workflow-and-databricks-sync.md) (`G2-a`) is amended to authorize the bounded (`<= 1,000` rows) parameterized `USING DELTA` fallback strictly on `QUOTA_EXCEEDED` / `UC_RESOURCE_QUOTA_EXCEEDED` while preserving UC Volume `read_files` as the primary path and Dagster launch as the `WP-8A` exit requirement.
- `lakehouse/delta/databricks_sync.py` and `integration/dagster/wp8a_databricks_assets.py` enforce the error-code gate, Parquet-only fallback source, row-count verification, 1,000-row cap, run-scoped Databricks objects without `CASCADE`, Dagster job run tags (`ppc/delta_table`), and honest `wp8a_exit_criterion_met: false` reporting.
- `PPC-PLAN-001` carries a dated note recording the open `WP-8A` follow-up so `WP-8B` and `R5` reports never overclaim `WP-8A` exit.
