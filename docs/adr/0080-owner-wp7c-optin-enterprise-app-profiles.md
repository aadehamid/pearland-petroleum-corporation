---
status: Decided
date: 2026-12-02
amends: ADR-0047, ADR-0077
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-01-owner-wp7c-enterprise-apps-and-tracks.md
---

# ADR-0080: WP-7C Opt-In Local Docker Compose Profiles for OpenMetadata, Twenty CRM, and ERPNext

## Context

[ADR-0047](0047-slice1-active-core-vs-staged-apps.md) locked the lean Slice 1 active core (`<= 8,192 MiB`) and staged Apache Superset, Grafana OSS, Langfuse v3, OpenMetadata (`ADR-007`), Twenty CRM (`ADR-022`), and ERPNext (`ADR-023`) to later scenarios. [ADR-0077](0077-owner-wp7-kickoff-rulings-d12-through-d17.md) (`D-13` Option A) then authorized `PR-7.4` to add opt-in local Docker Compose profiles in `infra/docker-compose.wp7c.yml` for Grafana OSS, ClickHouse-backed Langfuse v3 (`observability` profile), and Apache Superset (`bi` profile) at `$0` extra cloud spend while keeping Twenty CRM, ERPNext, and OpenMetadata deferred.

With `WP-7B`, `PR-7.4`, `PR-7.5`, and `PPC-018` landed on `main`, the remaining three staged enterprise applications still lacked a tested, portable local Compose overlay. Adding them in a separate opt-in overlay preserves the `7,936 MiB <= 8,192 MiB` Slice 1 core and the `PR-7.4` `observability` and `bi` profiles without extra cloud spend.

Note on [ADR-0069](0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md): This record keeps `ADR-0069` byte-identical (`SHA-256 6b3cfd488e60e003d10206594a576c7c234a994a2a9e6590b7ce0d0ef382f3e4`) and carries no `amends: ADR-0069` edge.

## Decision

On `2026-12-01`/`2026-12-02`, owner Hamid Adesokan authorized systematically implementing all remaining follow-up tracks, including opt-in local Docker Compose profiles for OpenMetadata, Twenty CRM, and ERPNext, preserved verbatim in [2026-12-01-owner-wp7c-enterprise-apps-and-tracks.md](answers/2026-12-01-owner-wp7c-enterprise-apps-and-tracks.md):

1. **Dedicated opt-in enterprise Compose overlay (`infra/docker-compose.wp7c-enterprise.yml`):**
   - Keep default `infra/docker-compose.yml` untouched (`7` services, `7,936 MiB <= 8,192 MiB`) and keep `infra/docker-compose.wp7c.yml` (`observability` and `bi` profiles) untouched.
   - Add three mutually independent opt-in Compose profiles in `infra/docker-compose.wp7c-enterprise.yml` at `$0` extra cloud spend:
     - `catalog`: OpenMetadata `1.6.0` (`openmetadata-server`, `openmetadata-migrate`), OpenSearch `2.17.1` (`openmetadata-opensearch`), and dedicated MySQL `8.4` (`openmetadata-mysql`) for observable metadata catalog and lineage (`3,584 MiB` steady-state, `4,352 MiB` peak during migration).
     - `crm`: Twenty CRM `v1.0` (`twenty-server`, `twenty-worker`), dedicated PostgreSQL `16-alpine` (`twenty-db`), and dedicated Redis `7-alpine` (`twenty-redis`) for Refinery A commercial account and customer relationship workflows (`1,792 MiB` steady-state).
     - `erp`: ERPNext `v15.58.0` (multi-arch `linux/amd64` + `linux/arm64`, upgraded from amd64-only `v15.48.2` during local live-boot verification to preserve `ADR-0067` portability without `platform:` locks; `erpnext-configurator`, `erpnext-create-site`, `erpnext-backend`, `erpnext-websocket`, `erpnext-queue-short`, `erpnext-queue-long`, `erpnext-scheduler`, `erpnext-frontend`), dedicated MariaDB `10.6` (`erpnext-db`), and dedicated Redis cache/queue (`erpnext-redis-cache`, `erpnext-redis-queue`) for order-to-cash, procurement, and maintenance work-order workflows (`3,328 MiB` steady-state, `4,096 MiB` peak during one-shot configuration and site bootstrap).

2. **Portability, loopback isolation, and zero hidden-truth leakage (`ADR-0067`):**
   - Every published host port binds to `127.0.0.1` with an overrideable `PPC_*_PORT` variable and collides with zero host ports across `docker-compose.yml` and `docker-compose.wp7c.yml`: OpenMetadata UI `8585` / admin `8586` / OpenSearch `9200`, Twenty CRM `3002`, and ERPNext frontend `8080`.
   - Zero services appear in `all`, `stores`, `apps`, `observability`, or `bi`.
   - Zero hardcoded `platform:` locks, zero absolute host bind paths, explicit `mem_limit` caps on every service, and non-secret `*_change_me` local-only defaults with zero hidden-bucket (`pearland-petroleum-hidden`) credentials or references.

3. **Observable domain boundary and verification scope:**
   - When an operator boots a profile locally, OpenMetadata (`catalog`) is restricted to observable Refinery A data products and frozen OT tags (`fixtures/golden/refinery_a_ot_tags.yaml`), Twenty CRM (`crm`) to the `12` fictional Refinery A wholesale customers (`fixtures/golden/refinery_a_design_basis.yaml`, `SYNTHETIC`), and ERPNext (`erp`) to observable Refinery A commercial and maintenance entities (`SITE-REF-A`, `ADR-0079` Unit `5A` `REFA-U5A-*`, `SYNTHETIC`), never `pearland-petroleum-hidden`.
   - Automated CI verification (`evaluations/wp7c_enterprise_apps_verify.py` and `tests/test_wp7c_enterprise_profiles.py`) checks Compose YAML invariants, `docker compose config` rendering across all six profiles, canonical PPC observable source counts, and SHA-256 digest integrity of recorded local-run evidence (`fixtures/golden/wp7c_enterprise_apps_evidence.json`). Static CI verification keeps `runtime_container_boot_verified: false` (since CI does not boot the enterprise containers) and `live_connector_ingestion_verified: false` (since live local REST API seeding is recorded separately from scheduled external connector ingestion).

## Considered options

- Keeping OpenMetadata, Twenty CRM, and ERPNext deferred without a local Compose overlay (not chosen after owner authorization to complete the remaining tracks).
- Folding the three enterprise applications into `infra/docker-compose.yml` or `infra/docker-compose.wp7c.yml` (rejected because it would violate the `<= 8,192 MiB` Slice 1 core invariant or bloat the existing `observability` and `bi` profiles).
- Provisioning a larger cloud VM (`24-32 GB`) to run all six staged apps concurrently (rejected to keep `$0` extra cloud spend).

## Evidence

- Verbatim owner authorization: [2026-12-01-owner-wp7c-enterprise-apps-and-tracks.md](answers/2026-12-01-owner-wp7c-enterprise-apps-and-tracks.md).
- Compose overlay and verifier: `infra/docker-compose.wp7c-enterprise.yml`, `evaluations/wp7c_enterprise_apps_verify.py`, and `tests/test_wp7c_enterprise_profiles.py`.

## Consequences

- [ADR-0047](0047-slice1-active-core-vs-staged-apps.md) and [ADR-0077](0077-owner-wp7-kickoff-rulings-d12-through-d17.md) (`D-13`) are amended to move OpenMetadata (`catalog`), Twenty CRM (`crm`), and ERPNext (`erp`) from deferred status to opt-in local Docker Compose profiles in `infra/docker-compose.wp7c-enterprise.yml` at `$0` extra cloud spend.
- Default `infra/docker-compose.yml` (`7,936 MiB <= 8,192 MiB`) and `infra/docker-compose.wp7c.yml` (`observability` and `bi`) remain untouched.
- `tests/test_wp7c_enterprise_profiles.py` runs in `scripts/check.sh` and enforces profile isolation, `docker compose config` rendering, global loopback port uniqueness across all three Compose files, `ADR-0067` portability, and zero hidden-bucket leakage.
- **2026-12-05 note (extended by [ADR-0082](0082-ppc-root-world-model-sibling-coherence-and-visibility.md)):** PPC's opt-in local enterprise profiles (including `ERPNext v15.58.0` on port `8080`) serve as shared live operational backends for sibling capability demos locally, paired with PPC-generated observable projections for resource-constrained deployments.
