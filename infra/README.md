# PPC Local Docker Compose Guide (macOS and Windows)

`infra/docker-compose.yml` runs the Pearland Petroleum Corporation Slice 1 stack locally on macOS Apple Silicon, Windows x86_64 laptops (Docker Desktop with WSL 2), and Linux at zero hosting cost ([ADR-0062](../docs/adr/0062-po12a-signoff-openrouter-endpoint-and-local-hosting.md), [ADR-0067](../docs/adr/0067-phase2-volume-r4-live-r5-r2-persistence-visibility-and-portable-docker.md)).

## Portability guarantees

- Every service image supports both `linux/amd64` and `linux/arm64` with zero hardcoded `platform:` overrides.
- All stateful data lives in Docker named volumes, and all mounted configs use relative `./` paths.
- `.gitattributes` enforces `LF` line endings for `.sql`, `.conf`, `.yml`, `.sh`, and `Dockerfile*` so Windows Git checkouts do not break Linux container startup.
- Every published port binds strictly to loopback (`127.0.0.1`) and accepts an override in `infra/.env`.

## Quickstart (macOS or Linux)

1. Copy the placeholder environment file and set `PPC_FIXTURE_PASSWORD` (at least 8 characters) in `infra/.env`:

```bash
cp infra/.env.example infra/.env
```

2. Start all stores and the containerized FastAPI + React workspace:

```bash
docker compose -f infra/docker-compose.yml --profile all up -d --build
```

3. Seed the eight local Slice 1 RBAC accounts into PostgreSQL using the `PPC_FIXTURE_PASSWORD` value from `infra/.env` (app startup never overwrites PostgreSQL account hashes):

```bash
docker compose -f infra/docker-compose.yml exec workspace python3 -m api.seed_users --dsn-env PPC_POSTGRES_DSN
```

4. Open the workspace at `http://127.0.0.1:8000` (health check at `http://127.0.0.1:8000/api/v1/utils/health-check`) and sign in with any seeded account (for example `planner_1`).

5. Stop and remove containers (add `-v` only when you want to wipe local named volumes):

```bash
docker compose -f infra/docker-compose.yml --profile all down
```

## Quickstart (Windows PowerShell + Docker Desktop / WSL 2)

1. Enable the WSL 2 backend in Docker Desktop and clone the repository (`.gitattributes` keeps container files on `LF`).
2. Copy the placeholder environment file in PowerShell and set `PPC_FIXTURE_PASSWORD` (at least 8 characters) in `infra\.env`:

```powershell
Copy-Item infra\.env.example infra\.env
```

3. Start the stack:

```powershell
docker compose -f infra/docker-compose.yml --profile all up -d --build
```

4. Seed the eight local RBAC accounts into PostgreSQL using `PPC_FIXTURE_PASSWORD` from `infra\.env`:

```powershell
docker compose -f infra/docker-compose.yml exec workspace python3 -m api.seed_users --dsn-env PPC_POSTGRES_DSN
```

5. Open `http://127.0.0.1:8000` in your browser and sign in with `planner_1` and the password set in `PPC_FIXTURE_PASSWORD`.
6. Keep external Cloudflare R2 credentials outside Git at `%USERPROFILE%\.config\ppc\r2-standard.env` and `%USERPROFILE%\.config\ppc\r2-hidden.env` (never inside `infra/.env`).

## Profiles

- `--profile stores`: PostgreSQL 17 (TimescaleDB + pgvector), MySQL 8.4, Neo4j 5.26.33 Community, and NATS JetStream.
- `--profile apps`: Mosquitto MQTT broker, OpenTelemetry Collector, and the containerized FastAPI + React `workspace` service. Run `--profile stores` first (or use `--profile all`) because `workspace` connects to PostgreSQL at startup.
- `--profile all`: all seven services (`7,936 MB` combined memory cap).

## Opt-in WP-7C local observability and BI profiles (`ADR-0077` `D-13` Option A)

`infra/docker-compose.wp7c.yml` adds opt-in local profiles without modifying the default Slice 1 Compose stack (`infra/docker-compose.yml` stays at 7 services and `7,936 MiB <= 8,192 MiB`). None of the WP-7C services are included in `stores`, `apps`, or `all`.

- `--profile observability`: Grafana OSS (`127.0.0.1:3000`, using dedicated read-only role `PPC_GRAFANA_PG_USER`), ClickHouse (`127.0.0.1:8123`, `CLICKHOUSE_CLUSTER_ENABLED=false`), Redis, MinIO (`127.0.0.1:9000` with `langfuse` bucket init), Langfuse v3 web (`127.0.0.1:3001`) and worker (isolated `langfuse` Postgres DB), and a redacting OpenTelemetry Collector (`infra/otel/otel-collector-wp7c-config.yaml`, key deletion + OTTL value scrubbing + Basic auth to Langfuse).
- `--profile bi`: Apache Superset (`127.0.0.1:8088`, built via `infra/superset/Dockerfile.superset` with `duckdb-engine`) mounting governed read-only DuckDB `UC-4` scorecard views materialized by `lakehouse/build_governed_uc4_duckdb.py` (`infra/superset/uc4_scorecards_views.sql`).
- See `infra/wp7c.env.example` for all opt-in WP-7C environment variables.

Example usage:

```bash
docker compose -f infra/docker-compose.yml -f infra/docker-compose.wp7c.yml --profile stores --profile observability up -d
docker compose -f infra/docker-compose.yml -f infra/docker-compose.wp7c.yml --profile bi up -d
```
