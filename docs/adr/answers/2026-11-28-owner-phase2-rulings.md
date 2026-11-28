# Owner Rulings: Phase 2 Execution — Volume R4 Drill, Live-Stack R5, Persistent R2, Standing Repo Visibility, and Portable macOS/Windows Docker (2026-11-28)

Recorded verbatim from Hamid Adesokan via a local Lavish Editor review session on `2026-11-28` (`23:13 UTC` to `23:18 UTC`).

## Questions presented

1. **`D1` (`R4` / `WP-4B` backup drill scope and sign-off):** (A, recommended) Build and run the full Slice 1 volume-level WAL, binlog, and Litestream backup and restore drill on local Docker Compose + R2 before owner `R4` sign-off; or (B) sign `R4` as `QUALIFIED_PROVISIONAL` on current PR #50 table/branch evidence and defer volume WAL/binlog to `exe.dev`.
2. **`D2` (Closing `R5` / `WP-5`, `WP-5B`, `WP-6`):** (A, recommended) Wire and run Scenario A and Scenario B end to end on live local Docker Compose stores + persistent Cloudflare R2 `delta/` tables + unrun `DEV-R5-06` adverse cases; or (B) record an owner ADR accepting the in-process plus separate live-drills envelope for Slice 1 `R5`.
3. **`D3` (Databricks volume quota and persistent R2 writes for `WP-8A` / `WP-8B`):** (A, recommended) Clear 5+ unused Databricks volumes so `WP-8A` uses Unity Catalog Volume `read_files` and authorize persistent R2 writes (`delta/` and `exports/world_bundle/observable/` in `pearland-petroleum-corp`; `evaluation/hidden/world_bundle/` in `pearland-petroleum-hidden`); or (B) keep Databricks volumes untouched (stay on `<= 1,000`-row fallback) while authorizing persistent R2 writes.
4. **`D4` (Repository visibility and `WP-7` / ontology hold):** (A, recommended) Keep `aadehamid/pearland-petroleum-corporation` `PUBLIC` for the next autonomous run and keep `WP-7` / `ds-business-process/1.0` ontology binding on hold; or (B) switch back to `PRIVATE` now / pause until ontology is ready.

## Verbatim owner replies (Hamid Adesokan, 2026-11-28)

### 1. Tracked batch submission (`23:13 UTC`)

> - **D1:** `D1-A: Build and run full Slice 1 volume WAL/binlog/Litestream R2 drill before R4 sign-off` | Note: `sounds good`
> - **D2:** `D2-A: Wire and run Scenario A and B end-to-end on live local Docker Compose stores + persistent R2 delta/ tables + DEV-R5-06 adverse cases`
> - **D3:** `D3-A: I will clear 5+ unused Databricks volumes so WP-8A uses UC Volume read_files; authorize persistent R2 delta/ and world_bundle/ writes` [`Authorize persistent delta/ and exports/world_bundle/observable/ in pearland-petroleum-corp`, `Authorize persistent evaluation/hidden/world_bundle/ in pearland-petroleum-hidden`] | Note: `What volume do you suggest we delete. Let me know before we actually go ahead to delete them.`
> - **D4:** `D4-A: Keep repo PUBLIC for the next autonomous run and keep WP-7 / ontology on hold` | Note: `yes this is the approach. go ahead. you dont have to ask to switch to public again. Do it when it i s needed and switch back to private at the end of a section`

### 2. Freeform portability requirement (`23:15 UTC`)

> By the way the doecker setup must work on any machine, including a windows l;aptop until we really need a hosting system. I plan to take this from my Mac to actually use from my work windows laptop once we are done here.

### 3. Live Databricks volume-quota check and go-ahead confirmation (`23:18 UTC`)

Read-only inspection of `databricks resource-quotas list-quotas` and `system.information_schema.volumes` confirmed the metastore `volume-quota` had already dropped from `54 / 50` to `21 / 50` (`29` free slots, with only two user volumes active outside Databricks system/samples volumes). Zero Databricks volumes needed deletion.

Owner confirmation via Lavish Editor (`23:18 UTC`):

> Confirmation after D3 check: Proceed now with D1-A, D2-A, D3-A (0 volumes deleted), D4-A
