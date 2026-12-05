---
status: Decided
date: 2026-11-28
amends: ADR-0062, ADR-0064
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-11-28-owner-phase2-rulings.md
---

# ADR-0067: Full volume R4 drill, live-stack R5, persistent R2 publication, standing repo visibility authority, and cross-platform macOS/Windows Docker portability

## Context

After PRs #49 through #53 landed `ADR-0064`, Quint CI, live Cloudflare R2 `WP-4B` table/branch backup drills, `B14` PostgreSQL Argon2id RBAC, `ADR-0065` live Databricks Free Edition fixture parity, and `ADR-0066` / `PPC-REVIEW-006` (`APPROVED_PROVISIONAL_WITH_CONDITIONS` for the in-process plus separate live-drills envelope), four owner decisions remained open before closing `R4`, `R5`, `WP-8A`, and `WP-8B`.

On `2026-11-28`, Hamid Adesokan reviewed those four decisions in Lavish Editor, recorded rulings `D1-A`, `D2-A`, `D3-A`, and `D4-A`, added a cross-platform macOS and Windows laptop Docker portability requirement (`D5`), and confirmed go-ahead after a read-only Databricks quota check showed `volume-quota` at `21 / 50` (`29` free slots, requiring zero volume deletions). All owner replies are saved verbatim in [2026-11-28-owner-phase2-rulings.md](answers/2026-11-28-owner-phase2-rulings.md).

## Decision

Hamid Adesokan decided five items:

1. **Full Slice 1 volume-level `R4` drill before sign-off (`D1-A`):** Build and run the full Slice 1 volume-level PostgreSQL WAL archiving/restore, MySQL row-binlog point-in-time replay, Litestream-compatible SQLite WAL backup/restore, and offline `neo4j-admin` dump/load drill against live Cloudflare R2 on local Docker Compose before presenting final `R4` evidence for owner sign-off.
2. **Live-stack `WP-5` and `WP-6` execution to close `R5` (`D2-A`):** Wire and run Scenario A and Scenario B end to end against the live local Docker Compose stores (PostgreSQL, MySQL, Neo4j, Mosquitto, NATS JetStream, OpenTelemetry Collector) and persistent Cloudflare R2 `delta/` tables, including the unrun `DEV-R5-06` adverse and shift cases (missing EDI adoption, unavailable downstream finance, 6-hour shift baseline, Crash Point 2 inside Scenario A/B, and crash injection on Scenario A duplicate delivery), then pass fresh `R5` `RunEvidence` to Claude Fable 5.2 on high effort.
3. **Persistent Cloudflare R2 writes and primary Databricks UC Volume `read_files` (`D3-A`):**
   - Authorize persistent (non-`_probe/`) Slice 1 writes to `delta/` and `exports/world_bundle/observable/` in `pearland-petroleum-corp` and `evaluation/hidden/world_bundle/` in `pearland-petroleum-hidden` (strictly under each bucket's separate credential boundary).
   - Delete **zero** existing Databricks volumes (`databricks resource-quotas list-quotas` verified `21 / 50` metastore `volume-quota` with `29` free slots). Close `WP-8A` via a Dagster-launched run over persistent version-pinned `WP-5` Delta tables using the primary Unity Catalog Volume Files API + `read_files` path, and certify `WP-8B` with cutoff-split Scenario B dossiers, pinned-commit sister-repo smoke checks, and separate-bucket R2 uploads.
4. **Standing repository visibility authority and `WP-7` hold (`D4-A`):** Grant standing authority to switch `aadehamid/pearland-petroleum-corporation` to `PUBLIC` when it is needed without asking again, and switch it back to `PRIVATE` at the end of a section. Keep `WP-7` and specialized `ds-business-process/1.0` ontology binding on hold until the owner's ontology is ready.
5. **Cross-platform macOS and Windows laptop Docker portability (`D5`):** Amend local qualification hosting ([ADR-0062](0062-po12a-signoff-openrouter-endpoint-and-local-hosting.md)) so the Docker setup works on any machine, including both macOS and a Windows laptop, until a remote hosting system is needed.

## Considered options

- Signing `R4` early on table-scoped drills and accepting the in-process `R5` envelope via waiver (`D1-B`, `D2-B`; not chosen — owner chose full live-stack and volume-level verification).
- Deleting existing Databricks volumes before inspecting live quota (`D3`; not chosen — read-only inspection confirmed `21 / 50` slots used, so zero deletions are needed).
- Keeping Docker Compose macOS-only (`D5`; not chosen — owner plans to run PPC on a Windows work laptop as well as macOS).

## Evidence

- Verbatim owner rulings and confirmation: [2026-11-28-owner-phase2-rulings.md](answers/2026-11-28-owner-phase2-rulings.md).
- Read-only Databricks quota verification (`2026-11-28`): `databricks resource-quotas list-quotas` reported metastore `volume-quota` `21 / 50`; `system.information_schema.volumes` showed 5 visible volumes (2 user, 3 system/samples).

## Consequences

- [ADR-0062](0062-po12a-signoff-openrouter-endpoint-and-local-hosting.md) is amended to expand local Docker Compose hosting from Mac-only to cross-platform macOS and Windows laptop portability, implemented via multi-architecture (`linux/amd64` + `linux/arm64`) images with no `platform:` locks, named Docker volumes and relative `./` mounts, `.gitattributes` `LF` line endings, `.dockerignore` recursive secret exclusions, `infra/Dockerfile.workspace`, and the containerized `workspace` service (`127.0.0.1:${PPC_WEB_PORT:-8000}:8000`, `mem_limit: 512m`) in `infra/docker-compose.yml`.
- [ADR-0064](0064-r4-live-r2-r5-standin-databricks-wp8a-and-quint-ci.md) is amended to authorize full volume WAL/binlog/Litestream `WP-4B` drills before owner `R4` sign-off, live-stack `WP-5`/`WP-6` execution with `DEV-R5-06` adverse cases, persistent two-bucket R2 writes for Slice 1, and standing repository `PUBLIC`/`PRIVATE` visibility switching (returning to `PRIVATE` at the end of a section) while preserving the `WP-7` / ontology hold and owner-reserved `R4` sign-off.

## Post-review amendment note (2026-11-29)

- **Extended by [ADR-0070](0070-world-model-hardening-realism-skin-dynamic-fcc-and-assurance.md) (2026-11-29):** Preserves the `8,192 MB` portable Docker Compose RAM cap (`7,936 MB` verified) by implementing `WM-1` Exception + Swinging Door Trending historian archives inside existing PostgreSQL 17 and Cloudflare R2 Delta/Parquet with zero new Compose containers.
- **Amended by [ADR-0077](0077-owner-wp7-kickoff-rulings-d12-through-d17.md) (2026-11-29):** Lifts the `WP-7` hold selectively for `WP-7B` (`PR-7.1` through `PR-7.3`) and pre-authorizes `PR-7.4` (`WP-7C` opt-in local Compose profiles keeping the default Slice 1 profile `<= 8,192 MiB`) once `PR-7.3` merges green, while keeping `WP-7A` held for upstream releases.
- **Extended by [ADR-0082](0082-ppc-root-world-model-sibling-coherence-and-visibility.md) (2026-12-05):** Confirms that `aadehamid/pearland-petroleum-corporation` may be switched to `PUBLIC` during `/goal` work after a pre-public audit while retaining `ADR-0067`'s return-to-`PRIVATE` rule at the end of a section and keeping active blind keys in `pearland-petroleum-hidden` restricted.
