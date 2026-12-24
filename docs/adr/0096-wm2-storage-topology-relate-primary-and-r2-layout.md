---
status: Decided
date: 2026-12-23
amends: ADR-0044, ADR-0080
extends: ADR-0045, ADR-0051, ADR-0052, ADR-0053, ADR-0055, ADR-0057, ADR-0063, ADR-0067, ADR-0082
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-23-world-model-v2-wayfinder-213.md
---

# ADR-0096. World Model v2 storage topology, Relate primary graph, and additive R2 layout

## Context

`ADR-0044` set Neo4j Community as the primary runtime serving graph, and `ADR-0080` configured OpenMetadata, Twenty CRM, and ERPNext as opt-in local Compose profiles. For PPC v2, the owner required those three enterprise apps to run always-on in the shared topology, promoted Relate v1.4.0 (with `@relate/relate-wasm`) to a first-class graph engine, preserved laptop headroom by splitting compute across `omarchy-taekwondo.exe.xyz` and a dedicated native `exe.dev` PPC VM, and banned new v2 **Hidden Truth** files from Git. Wayfinder ticket [#227](https://github.com/aadehamid/pearland-petroleum-corporation/issues/227) resolved the storage and distribution topology.

## Decision

Summarizes the decisions whose accepted options and owner replies are saved verbatim in [answers/2026-12-23-world-model-v2-wayfinder-213.md](answers/2026-12-23-world-model-v2-wayfinder-213.md) (from [#227](https://github.com/aadehamid/pearland-petroleum-corporation/issues/227), owner confirmed Round 2 with `"yes to all"` plus the Relate WASM note):

- Amend `ADR-0080` so OpenMetadata (`3.58 GiB`), Twenty CRM (`1.79 GiB`), and ERPNext (`3.33 GiB`) are required, always-on components in the shared PPC topology on `omarchy-taekwondo.exe.xyz` (capped at roughly `8.7` to `10 GiB` so laptop work keeps roughly `14` to `15 GiB` RAM and more than `300 GB` disk free). Run decoupled core and data services (`workspace` API, PostgreSQL/TimescaleDB, NATS, Mosquitto, OTel collector, read-only Relate Bolt replica; roughly `3.7` to `4.8 GiB`) on a dedicated native `exe.dev` PPC VM (`4 GB` vs `8 GB` tier deferred to benchmarking). Keep observability and BI (`+5.06 GiB`) optional. Keep offline CI and 4 GB sibling VMs on pinned R2 observable projections (`ADR-0082`).
- Keep SQLite WAL plus canonical SHA-256 JSON manifests as authority for Canonical World simulation runs, deterministic seeds, composite `Branch` checkpoints, the double-entry subledger, and outbox/inbox tables. Reserve PostgreSQL 17 for live multi-user services (`workflow_state`, RBAC, approvals, LangGraph checkpoints).
- Standardize analytical tables, Data Products, and KPIs on Delta Lake on Cloudflare R2 (`aws_conditional_put="etag"`) queried read-only by DuckDB (`ADR-0045`), keeping Iceberg and DuckLake out of v2. Persist 36-month historical OT archives in Parquet/Delta on R2, load active/live windows into TimescaleDB hypertables, and reserve NATS JetStream and Mosquitto Sparkplug B for live headless `Branch` streaming only.
- Amend `ADR-0044` to promote **Relate v1.4.0** (portable `.rl` snapshots in R2, single-writer ingestion, `--read-only` Bolt replicas, built-in hybrid indexes, and `@relate/relate-wasm` for web/app exposure) to primary LPG/hybrid serving graph. Keep Git Turtle plus `pyshacl` as formal ontology source of truth (with RDF-to-LPG loss reports), use embedded Oxigraph for RDF/SPARQL (no JVM Fuseki), store `IDENTITY_STEWARD` crosswalks as Git-reviewed YAML/CSV seeds compiled to Delta/Parquet, and keep Neo4j 5.26 strictly as an optional compatibility projection.
- Extend `ADR-0057` with additive v2 prefixes under `pearland-petroleum-corp` (`raw/documents/sha256/<ab>/<sha256>`, `cache/kimi_v2/`, `delta/v2/{development,validation,r25_holdout}/`, `graph/v2/{rdf,relate,crosswalks}/`, `exports/world_bundle/v2/observable/<bundle_version>/`, `backups/v2/{sqlite,postgres,mariadb,mysql,relate}/`) and `pearland-petroleum-hidden` (`evaluation/hidden/v2/{world_version=.../,priors/,scoring_keys/,cache/kimi_v2/,world_bundle/<bundle_version>/}`). Ban new v2 **Hidden Truth** files from Git and keep `pearland-petroleum-hidden` credentials off any shared viewer host.
- Back up every stateful store to R2 (excluding disposable search/vector/full-text indexes), raising `RECOVERY_GAP` on missing restore tails. Distribute `WorldExportBundle` v2 primarily through R2 plus authenticated live PPC endpoints, with one port interface per storage layer matching real enterprise equivalents.

## Consequences

- `ADR-0044` and `ADR-0080` are amended; `ADR-0045`, `ADR-0051`, `ADR-0052`, `ADR-0053`, `ADR-0055`, `ADR-0057`, `ADR-0063`, `ADR-0067`, and `ADR-0082` are extended.
- VM provisioning, tier benchmarking (`4 GB` vs `8 GB`), and prefix-map updates are tracked in specification [#257](https://github.com/aadehamid/pearland-petroleum-corporation/issues/257).
