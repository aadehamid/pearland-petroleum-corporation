# Owner Answers — R4 Live R2 Backups, R5 Stand-In Review, Databricks WP-8A, Quint CI, and Ontology Hold (2026-11-28)

This file records the six open owner decision items presented to Hamid Adesokan on 2026-11-28 at 13:01 CST (with local `file://` links stripped to plain file names) and his verbatim replies at 13:04 CST and 13:08 CST.

## 1. Six decision items presented (13:01 CST, verbatim with `file://` links stripped)

> 1. **Closing the `R4` backup and recovery gate.** The local Docker Compose drill in wp4b_live_chaos_drill.py passed in 3.89 seconds and stays `DRAFT` in wp4b_local_compose_qualification_evidence.json. Closing `R4` requires live Cloudflare R2 backups (Postgres WAL, MySQL binlog, Litestream, and `neo4j-admin dump`) at Slice 1 volumes plus an owner-approved pull request signing the evidence. Tell me whether you want to wire live R2 backup and restore drills next or keep `R4` at local smoke status for now.
> 2. **Formal `QUALIFIED_PROVISIONAL` sign-off on Slice 1 (`WP-5`, `WP-5B`, `WP-6`).** Under PPC-PLAN-001, `R5` requires an owner-approved pull request over signed `RunEvidence` manifests. Tell me if you want me to assemble the formal `RunEvidence` sign-off package for your review after live R2 backup wiring.
> 3. **Live Databricks Free Edition sync (`WP-8A`).** Our DuckDB-vs-Databricks parity harness is built and tested in-process, but the live Dagster sync job against your Databricks Free Edition workspace is untouched. Tell me whether to wire live Databricks Free Edition sync next or keep `WP-8A` offline.
> 4. **Adding a Quint runner to CI.** Our formal specs exist under `verification/quint/` alongside Python, Z3, and Hypothesis proof tests, but GitHub Actions does not yet run `quint` (Apalache or TLC). Tell me whether you want to add a Quint job to .github/workflows/ci.yml.
> 5. **Specialized ontology integration and `WP-7` scope.** Your specialized `ds-business-process/1.0` ontology plugs in at `WP-7`, which also covers the NOAA hurricane regression (`UC-5`), blind agent evaluation, and staged apps (Twenty CRM, ERPNext, OpenMetadata, Superset, Grafana, Langfuse v3). Tell me when your ontology package is ready to bind and whether you want `WP-7` started in parts (for example, NOAA hurricane regression before staged apps).
> 6. **Remote hosting versus staying local.** Per ADR-0062, Slice 1 runs locally on Mac Docker Compose for `$0` extra spend while your `$15/month` `exe.dev` plan stays untouched. Keep local Docker Compose until you want an always-on remote deployment, or tell me if you want to budget a larger host later.

## 2. Owner verbatim reply (13:04 CST)

> 1. yes go ahead
> 2. Please go ahead. Pass to Claude Fable 5.2 to review , critique or approve
> 3. Please go ahead
> 4. Please go ahead. It is okay to witch the repo to public while the goal is being worked on
> 5. The ontology is not read. It is still being worked on
> 6. that is correct
>
> is there anything you need from me to let you continue to work autonomously instead of stopping interminently

## 3. Autonomous execution authorization (13:08 CST, verbatim)

> /goal continue to work until we reach our definition of done
