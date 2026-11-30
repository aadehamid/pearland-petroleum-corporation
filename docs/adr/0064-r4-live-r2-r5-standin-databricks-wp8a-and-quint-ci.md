---
status: Decided
date: 2026-11-28
amends: ADR-0050, ADR-0055, ADR-0059
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-11-28-owner-r4-r5-databricks-quint-rulings.md
---

# ADR-0064: Live R2 backup drills (`WP-4B`), Claude Fable 5.2 stand-in review for `R5`, live Databricks Free Edition sync (`WP-8A`), Quint CI runner, and `WP-7` ontology hold

## Context

After PRs #46 through #48 landed the FastAPI workspace backend, the `apps/web/` React, Plotly, and `@relate/relate-wasm` frontend, and the local Docker Compose `WP-4B` smoke and Neo4j parity drill on `main` (`a4a801c`), six owner decisions remained open under [ADR-0050](0050-formal-verification-and-benchmark-stack.md), [ADR-0055](0055-slice1-hosting-observability-postgres-workflow-and-databricks-sync.md), [ADR-0059](0059-overnight-night-run-delegation-and-standin-authority.md), [ADR-0062](0062-po12a-signoff-openrouter-endpoint-and-local-hosting.md), and [ADR-0063](0063-fullstack-fastapi-template-perplexity-decider-and-claude-fable-reviewer.md).

On 2026-11-28, the owner resolved all six items verbatim in [docs/adr/answers/2026-11-28-owner-r4-r5-databricks-quint-rulings.md](answers/2026-11-28-owner-r4-r5-databricks-quint-rulings.md) and authorized continuous `/goal` execution through the agreed definition of done.

## Decision

The owner (Hamid Adesokan) recorded verbatim replies on 2026-11-28 at 13:04 CST:

> 1. yes go ahead
> 2. Please go ahead. Pass to Claude Fable 5.2 to review , critique or approve
> 3. Please go ahead
> 4. Please go ahead. It is okay to witch the repo to public while the goal is being worked on
> 5. The ontology is not read. It is still being worked on
> 6. that is correct

Accordingly:

1. **`WP-4B` live Cloudflare R2 backup and restore drills:** Wire live Cloudflare R2 backup and restore verification across PostgreSQL, MySQL, SQLite, and Neo4j (using the separate non-hidden standard bucket credentials in `~/.config/ppc/r2-standard.env` plus negative denial against `pearland-petroleum-hidden`), pin the Neo4j image version, and close the four follow-up notes from PR #48. Final `R4` gate closure still requires an owner-approved pull request signing the evidence.
2. **Slice 1 `R5` (`WP-5`, `WP-5B`, `WP-6`) formal `RunEvidence` sign-off package:** Assemble the formal digest-bearing `R5` `QUALIFIED_PROVISIONAL` `RunEvidence` sign-off package for Slice 1 (`WP-5`, `WP-5B`, `WP-6`) and pass it to Claude Fable 5.2 on high effort to review, critique, or approve as owner stand-in (with Codex GPT 6.2 Astra as fallback if Claude Fable 5.2 is unavailable per [ADR-0063](0063-fullstack-fastapi-template-perplexity-decider-and-claude-fable-reviewer.md)).
3. **Live Databricks Free Edition sync (`WP-8A`):** Build and run the Dagster-backed live sync and DuckDB-vs-Databricks KPI parity check against the owner's Databricks Free Edition Serverless SQL Warehouse inside an isolated `ppc_wp8a_parity` schema without modifying any unrelated tables.
4. **Quint CI verification runner:** Add a dedicated Quint formal verification job (`quint typecheck` and `quint verify` with Apalache bounded model checking across `verification/quint/**/*.qnt`) to `.github/workflows/ci.yml` and a shared runner script (`scripts/check_quint.sh`). Repository visibility is already `PUBLIC` (`aadehamid/pearland-petroleum-corporation`), requiring no visibility change.
5. **Hold `WP-7` and specialized `ds-business-process/1.0` ontology binding:** Keep `WP-7` (including the NOAA hurricane regression, staged enterprise applications, and generalized/specialized process ontology binding) untouched until the owner completes the specialized ontology.
6. **Local Docker Compose hosting:** Continue running Slice 1 qualification on local Mac Docker Compose at `$0` extra spend while leaving the owner's existing `$15/month` `exe.dev` plan untouched per [ADR-0062](0062-po12a-signoff-openrouter-endpoint-and-local-hosting.md).

## Considered options

- Keeping `WP-4B` at local-only smoke evidence, leaving `WP-8A` offline, and deferring CI execution of `verification/quint/*.qnt` (not chosen; owner authorized all three tracks).
- Starting `WP-7` before the specialized `ds-business-process/1.0` ontology is ready (not chosen; owner confirmed the ontology is still being worked on).
- Upgrading `exe.dev` or provisioning a paid remote VM during qualification (not chosen; owner confirmed staying on local Docker Compose at `$0` extra spend).

## Evidence

- External tool and credential checks on 2026-11-28 (key names only; zero secret values read into repo or logs):
  - `~/.config/ppc/r2-standard.env` and `~/.config/ppc/r2-hidden.env` present locally.
  - `/opt/homebrew/bin/databricks` authenticated (`databricks current-user me`) with Serverless SQL Warehouse `9aae1298333b43b0`.
  - `gh repo view aadehamid/pearland-petroleum-corporation --json visibility,isPrivate`: already `PUBLIC`.
  - `@informalsystems/quint` `0.35.0` (bundling Apalache `0.62.4`) verified locally on OpenJDK `24.0.2` against all five `verification/quint/*.qnt` modules; GitHub Actions CI runs the same pinned Quint CLI on Temurin Java 21.
  - All five sister repositories (`enterprise-performance-model`, `downstream_oil_and_gas_ontology_release`, `industrial-context-engineering`, `engineering-drawing-intelligence`, `enterprise-context-engineering`) present locally under `~/Dropbox/1_PROJECTS/`.

## Consequences

- [ADR-0050](0050-formal-verification-and-benchmark-stack.md) is amended to promote `verification/quint/` (`PO-01`, `PO-03`, `PO-08`, `PO-09`, `PO-10`) from planned CI execution to an active GitHub Actions CI gate (`quint typecheck` and `quint verify` via `scripts/check_quint.sh`).
- [ADR-0055](0055-slice1-hosting-observability-postgres-workflow-and-databricks-sync.md) is amended so the `WP-8A` Dagster Databricks Free Edition sync runs from the local qualification host (matching [ADR-0062](0062-po12a-signoff-openrouter-endpoint-and-local-hosting.md) local hosting) into an isolated `ppc_wp8a_parity` schema while keeping remote `exe.dev` untouched, and `WP-4B` wires live Cloudflare R2 backup and restore verification (with final `R4` gate sign-off kept with the owner).
- [ADR-0059](0059-overnight-night-run-delegation-and-standin-authority.md) is amended to authorize Claude Fable 5.2 on high effort to review, critique, or approve the formal `R5` (`WP-5`, `WP-5B`, `WP-6`) `QUALIFIED_PROVISIONAL` `RunEvidence` sign-off package on the owner's behalf, while keeping `R4` gate sign-off with Hamid Adesokan and holding `WP-7` and `ds-business-process/1.0` ontology binding until the owner delivers the ontology.
- [ADR-0062](0062-po12a-signoff-openrouter-endpoint-and-local-hosting.md) and [ADR-0063](0063-fullstack-fastapi-template-perplexity-decider-and-claude-fable-reviewer.md) are clarified: local Docker Compose remains the `$0` qualification host, the previously open items from `ADR-0062` (live Databricks Free Edition `WP-8A` sync, Quint CI runner, and `WP-7` hold) are resolved, and Claude Fable 5.2's high-effort stand-in scope includes reviewing, critiquing, or approving the `R5` (`WP-5`, `WP-5B`, `WP-6`) `RunEvidence` sign-off package.

## Amendment notes (2026-11-28 and 2026-11-29)

- Amended by [ADR-0067](0067-phase2-volume-r4-live-r5-r2-persistence-visibility-and-portable-docker.md) (`2026-11-28`): authorizes full Slice 1 volume WAL/binlog/Litestream `WP-4B` drills before owner `R4` sign-off, live-stack `WP-5`/`WP-6` execution with `DEV-R5-06` adverse cases, persistent two-bucket R2 writes for Slice 1, standing repository visibility switching (`PUBLIC` when needed and back to `PRIVATE` at the end of a section), and cross-platform macOS/Windows Docker portability while keeping `WP-7` held.
- Amended by [ADR-0077](0077-owner-wp7-kickoff-rulings-d12-through-d17.md) (`2026-11-29`, `D-12` through `D-17`): lifts the `WP-7` hold selectively for `WP-7B` (`PR-7.1` through `PR-7.3`, Hurricane Harvey Scenario C + blind ECE eval, capped at `QUALIFIED_PROVISIONAL`) and pre-authorizes `PR-7.4` (`WP-7C` opt-in local Compose profiles per `D-13` Option A) once `PR-7.3` merges green, while keeping `WP-7A` (`ds-business-process/1.0` and sibling-repo releases) held until released.
