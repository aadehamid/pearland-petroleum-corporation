# PPC-PLAN-002: Scoped WP-7 kickoff plan draft

> **Hold notice (ADR-0069 and ADR-0076 D-11):** `WP-7` remains held untouched under [ADR-0069](../../adr/0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md) (`KEEP_WP7_HELD`) and [ADR-0068](../../adr/0068-phase2-live-stack-r5-and-wp8b-provisional-standin-ruling.md) Condition 13. This `PROPOSED` kickoff plan authorizes no `WP-7` code, no staged application containers, no cloud VM provisioning, no upstream adapter promotion, and no `R6` qualification claim. Execution opens only after Hamid Adesokan approves a separate kickoff ADR.

| Control | Value |
|---|---|
| ID / status | `PPC-PLAN-002` / `PROPOSED` draft (`v0.1.0`, `2026-11-29`) awaiting owner kickoff review |
| Authorizing directive | [ADR-0076](../../adr/0076-owner-post-wm3-rulings-po18-po19-e7-equinor-c7-c8-and-wp7-plan.md) `D-11` (`Option A`) |
| Governing baseline | [PPC-PLAN-001](PPC-PLAN-001_Implementation_Work_Packages_and_Readiness.md) §3 (`WP-7`), [SCENARIO-001](../07-scenarios-verification/PPC-SCENARIO-001_Golden_Enterprise_Scenarios.md) §4, [VERIFY-001](../07-scenarios-verification/PPC-VERIFY-001_Verification_and_Release_Qualification.md), [PLATFORM-001](../06-platform-operations/PPC-PLATFORM-001_Infrastructure_Security_and_Operations.md), [PPC-REVIEW-003](../independent-review/PPC-REVIEW-003_System_and_Decision_Register.md), [ADR-0042](../../adr/0042-provisional-adapters-for-upstream-repositories.md), [ADR-0047](../../adr/0047-slice1-active-core-vs-staged-apps.md), [ADR-0055](../../adr/0055-slice1-hosting-observability-postgres-workflow-and-databricks-sync.md), [ADR-0062](../../adr/0062-po12a-signoff-openrouter-endpoint-and-local-hosting.md), [ADR-0068](../../adr/0068-phase2-live-stack-r5-and-wp8b-provisional-standin-ruling.md), [ADR-0069](../../adr/0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md) |
| Inspected repository baseline | `main` at `c4cf1e7` (after PRs `#78`, `#79`, and `#80` completed `ADR-0076` `D-07` through `D-10`) |

## 1. Purpose and non-authorization boundary

`WP-7` is the final work package in [PPC-PLAN-001](PPC-PLAN-001_Implementation_Work_Packages_and_Readiness.md) (`PPC-014` Phases 11 and 12, readiness gate `R6`). It covers four efforts: adopting approved upstream releases, running Scenario C (`UC-5` Gulf Coast hurricane disruption and `UC-4` interactive economic mode swing) with blind agent evaluation (`PPC-016`), standing up staged enterprise applications and Langfuse v3, and earning a full `QUALIFIED` verdict across `UC-1` through `UC-6`.

Bundling all four efforts into one milestone would stall work on external repository releases and force early cloud spend. This draft splits `WP-7` into four bounded sub-tracks (`WP-7A` through `WP-7D`). It checks each prerequisite against `main @ c4cf1e7`, states hardware and qualification limits plainly, and puts five owner kickoff decisions (`D-12` through `D-16`) before Hamid Adesokan.

This document changes no gate status:

1. `WP-7` stays `NOT_STARTED` and held under [ADR-0069](../../adr/0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md) and [ADR-0068](../../adr/0068-phase2-live-stack-r5-and-wp8b-provisional-standin-ruling.md) Condition 13.
2. `ADR-0069`, Slice 1 `fixtures/golden/refinery_a_ot_tags.yaml`, `evaluations/world_export_bundle_v1.py`, and historical `R4`/`R5` closure artifacts stay byte-identical.
3. `WM-3` stays at `MODEL_VERIFIED_AWAITING_FORMAL_E7_PANEL` (`wm3_promoted: false`, `E7` `planned`) under [ADR-0076](../../adr/0076-owner-post-wm3-rulings-po18-po19-e7-equinor-c7-c8-and-wp7-plan.md) `D-09` until a private non-public historian archive and a `>= 3`-reviewer human blind panel complete.

## 2. Verified starting state on main

Every Slice 1 prerequisite for `WP-7` (`WP-5B`, `WP-6`, `WP-8A`, `WP-8B`) and every post-`WM-3` ruling (`D-07` through `D-10`) has merged on `main`:

| Area | Current verified state (`main @ c4cf1e7`) | Governing record | Remaining limit for `WP-7` / `R6` |
|---|---|---|---|
| Slice 1 gates (`R4`, `R5`, `WP-5`, `WP-5B`, `WP-6`, `WP-8A`, `WP-8B`) | Closed at `QUALIFIED_PROVISIONAL`. Live 7-service Docker Compose `DEV-R5-06` passed at `1,580.33 / 8,192 MiB` RAM (PR `#76`). `evaluations/world_export_bundle_v2.py` added value-based leak scanning, salted hidden-eval tokens, and per-cutoff Delta `_delta_log/` delivery in R2 (PR `#75`). | [ADR-0068](../../adr/0068-phase2-live-stack-r5-and-wp8b-provisional-standin-ruling.md), [ADR-0069](../../adr/0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md), [ADR-0074](../../adr/0074-owner-morning-review-ratification-d3-po16-e7-r2-and-live-dev-r5-06.md) | Capped at `QUALIFIED_PROVISIONAL` while upstream adapters remain `PROVISIONAL_COMMIT_PIN`. `ADR-0068` Conditions 10, 11, and 12 still await formal closure on a live `WP-7` bundle. |
| World Model Hardening (`WM-1`, `WM-2`, `WM-3`) | `WM-1` and `WM-2` promoted. `PO-18` (PR `#78`) and `PO-19` at Quint `max-steps=12` (PR `#79`) are `accepted with conditions`. `WM-3` uses live R2-pinned Equinor `OBSERVED` assays (`cff746cb...`) with formal `C7`/`C8` registered in [PPC-REVIEW-004](../independent-review/PPC-REVIEW-004_Proof_Obligation_and_Validation_Register.md) `v1.12.0` (PR `#80`). | [ADR-0072](../../adr/0072-wm1-gate-promotion-and-po13-po15-acceptance.md), [ADR-0075](../../adr/0075-wm2-gate-promotion-po16-acceptance-and-wm3-unlock.md), [ADR-0076](../../adr/0076-owner-post-wm3-rulings-po18-po19-e7-equinor-c7-c8-and-wp7-plan.md) | `WM-3` stays `MODEL_VERIFIED_AWAITING_FORMAL_E7_PANEL` (`wm3_promoted: false`) under `D-09` until a private historian archive and `>= 3`-reviewer human blind panel run. |
| Hosting and LLM endpoints | Local Mac/Windows Docker Compose (`infra/docker-compose.yml`, container limit sum `7,936 MB <= 8,192 MiB`) at `$0` extra cloud spend. Existing `$15/month` `exe.dev` Personal plan (`4 GB` shared) untouched; Personal tiers scale to `8 GB` (`$35/month`) and `16 GB` (`$75/month`). Two-bucket R2 split (`pearland-petroleum-corp` and `pearland-petroleum-hidden`) live. OpenRouter `thinkingmachines/inkling-small` and optional `perplexity/pplx-decider-v1.3:free` authorized. | [ADR-0057](../../adr/0057-two-bucket-r2-hidden-isolation-and-legacy-bucket-retirement.md), [ADR-0062](../../adr/0062-po12a-signoff-openrouter-endpoint-and-local-hosting.md), [ADR-0063](../../adr/0063-fullstack-fastapi-template-perplexity-decider-and-claude-fable-reviewer.md), [ADR-0067](../../adr/0067-phase2-volume-r4-live-r5-r2-persistence-visibility-and-portable-docker.md) | ClickHouse-backed Langfuse v3 (`5.0-6.0 GB` RAM floor) plus staged enterprise apps exceeds both the `8,192 MiB` local portable budget and the `16 GB` (`$75/month`) `exe.dev` ceiling if run simultaneously. |
| Upstream adapters (`semantic/adapters/*.adapter.json`) | All four remain `PROVISIONAL_COMMIT_PIN` (`approved_upstream_release: null`): `EPM` (`511a9e8d`), `ICE` (`1467e92`), `EDI` (`12a4a6a`), `ECE` (`750b398`). | [ADR-0042](../../adr/0042-provisional-adapters-for-upstream-repositories.md), [ADR-0068](../../adr/0068-phase2-live-stack-r5-and-wp8b-provisional-standin-ruling.md) Condition 10, `schemas/world_export_bundle.schema.json` | Full `QUALIFIED` (`R6`) requires `maturity_status: "APPROVED_UPSTREAM_RELEASE"` on every entry in `upstream_adapter_pins`. |

### 2.1 Open upstream release dependencies and EDI scope

Per [VERIFY-001 §3](../07-scenarios-verification/PPC-VERIFY-001_Verification_and_Release_Qualification.md#3-release-gate-and-open-decisions), PPC separates `QUALIFIED_PROVISIONAL` from full `QUALIFIED`. `PPC-PLAN-001` §3 and `VERIFY-001` §3 name `DS_Business_Process`, `ICE`, and `ECE` as the three pending semantic, mapping, and evidence releases, while `schemas/world_export_bundle.schema.json` requires every entry in `upstream_adapter_pins` (all four adapters, including `EDI`) to carry `maturity_status: "APPROVED_UPSTREAM_RELEASE"` for `QUALIFIED`.

Inspecting `semantic/adapters/*.adapter.json` confirms the exact release boundary for all four upstream repositories:

1. **EPM (`aadehamid/enterprise-performance-model`, pinned `511a9e8d`):** Needs the `ds-business-process/1.0` generalized downstream process ontology release (separate upstream track from `kpi-store/1.2`).
2. **ICE (`aadehamid/industrial-context-engineering`, pinned `1467e92`):** Needs the declarative tag-to-ISA-95 mapping YAML contract release and Sparkplug B UNS publication contract release.
3. **ECE (`aadehamid/enterprise-context-engineering`, pinned `750b398`):** Needs the published reusable JSON Schema package for evidence, claims, and decision dossiers.
4. **EDI (`aadehamid/engineering-drawing-intelligence`, pinned `12a4a6a`):** Structured DEXPI `schemas/canonical-world.schema.json` already passes JSON Schema validation. For `R6`, `EDI` only needs a tagged upstream release of its structured DEXPI contract (`APPROVED_UPSTREAM_RELEASE`) so `upstream_adapter_pins` satisfies `world_export_bundle.schema.json`; flat-drawing PDF/CAD extraction (`GAP-005`) stays out of `R6` scope unless separately authorized.

## 3. Proposed four-track WP-7 breakdown

Splitting `WP-7` into four sub-tracks separates local engineering work PPC can start right away from work gated on external repository releases or cloud VM spend.

```mermaid
flowchart LR
    S1["Closed Slice 1\nR4/R5/WP-8B (ADR-0069)\n+ WM-1/2 & D-07..D-10"] --> D12{"Owner Kickoff\nADR (D-12..D-16)"}
    D12 --> WP7B["WP-7B: Scenario C Hurricane\n(UC-5, UC-4, NOAA, PyMC)\n+ Blind ECE Eval & Cond. 11/12"]
    D12 --> WP7C["WP-7C: Staged Apps, UC-4 BI\n& Langfuse v3 (Compose profiles\nor expanded cloud hosting)"]
    UP["Upstream Releases\n(ds-business-process/1.0,\nICE, ECE, EDI structured DEXPI)"] --> WP7A["WP-7A: Upstream Release Adoption\n& EPM Conformance (PPC-017)"]
    WP7B --> WP7D["WP-7D: R6 Qualification\n6-family VERIFY-001 + Owner Sign-off"]
    WP7C --> WP7D
    WP7A --> WP7D
    E7["Separate Track (D-09):\nWM-3 Private Archive + Human E7"] -. "independent unless\ncoupled by D-16" .-> WP7D
```

### WP-7A: Upstream release adoption and EPM process conformance

- **Objective:** Replace `PROVISIONAL_COMMIT_PIN` manifests in `semantic/adapters/{epm,ice,edi,ece}.adapter.json` with `APPROVED_UPSTREAM_RELEASE` pins, bind generalized `ds-business-process/1.0` IRIs (`ADR-0044`, `PPC-017`), and upgrade `WP-8B`/`v2` sister-repo checks from smoke level to machine-readable contract validation (`ADR-0068` Condition 10).
- **Predecessors:** Published upstream releases from EPM (`ds-business-process/1.0`), ICE (tag/UNS contracts), ECE (evidence schemas), and EDI (tagged structured-DEXPI contract release; `GAP-005` flat-drawing extraction remains out of `R6` scope).
- **Repository paths:** `semantic/adapters/`, `semantic/ontology/`, `semantic/shapes/`, `semantic/mappings/epm_kpi_bindings.yaml`, `evaluations/world_export_bundle_v2.py`, `tests/`.
- **Verification and exit:** `pyshacl` and competency queries pass against released `ds-business-process/1.0` IRIs; EPM process-conformance evaluation (`PPC-017`) passes; all four adapters record `maturity_status: "APPROVED_UPSTREAM_RELEASE"` and a non-null `approved_upstream_release`.
- **Qualification ceiling:** Until `WP-7A` finishes, any completed `WP-7B` or `WP-7C` milestone remains capped at `QUALIFIED_PROVISIONAL`.

### WP-7B: Scenario C hurricane regression (`UC-5`, `UC-4`) and blind ECE evaluation

- **Objective:** Deliver the `UC-5` Gulf Coast hurricane scenario ([SCENARIO-001 §4](../07-scenarios-verification/PPC-SCENARIO-001_Golden_Enterprise_Scenarios.md#4-hurricane-regression-and-qualification)), `UC-4` interactive economic mode-swing investigation in the FastAPI/React + Relate WASM workspace, and blind agent evaluation (`PPC-016`) on the existing local Docker Compose + R2 stack (`$0` extra cloud spend). This track also closes `ADR-0068` Conditions 11 and 12 on a live Scenario C bundle.
- **Concrete scope:**
  1. **Pinned `OBSERVED` NOAA/NHC hurricane vintage:** Ingest one historical Gulf Coast hurricane advisory sequence and EIA Gulf Coast market context into `pearland-petroleum-corp` R2 (`raw/external/noaa/vintage=.../`) with SHA-256 pins and secret-free manifest metadata in `fixtures/golden/`. Fictional Refinery A unit curtailments, terminal stockouts, and customer margin losses stay tagged `SYNTHETIC` or `ESTIMATED`.
  2. **Probabilistic capacity-loss and commercial cascade (`UC-5` and `UC-4`):** Implement a pinned-seed `PyMC` disruption model (`PPC-011`, `PPC-PLAN-001 §3`) mapping NOAA advisory intensity, rainfall-flooding exposure, and storm-surge probabilities to Refinery A unit availability, ULSD output, `TERM-01`..`TERM-03` inventory, customer OTIF, and Margin-at-Risk. Feed supply alternatives through the Pyomo Planning LP (`EQ-09`), expose `UC-4` mode-swing comparisons and KPI decompositions in `apps/web/`, enforce policy-gated human approval (`ADR-0056`), and capture isolated branch outcomes and learning cases.
  3. **Blind ECE agent evaluation (`PPC-016` and `ADR-0068` Condition 11 closure):** Reuse the value-based leak scanner and 256-bit CSPRNG-salted scoring tokens (`generate_salted_hidden_eval_context`) already built in `evaluations/world_export_bundle_v2.py` (PR `#75`). Wire them into a live Scenario C blind agent evaluation against `pearland-petroleum-hidden` using recorded and live OpenRouter runs, scoring zero hidden-truth leakage, zero temporal leakage, and claim-level provenance coverage to formally close Condition 11.
  4. **Per-cutoff analytical delivery (`ADR-0068` Condition 12 closure):** Reuse the PR `#75` per-cutoff Delta `_delta_log/` exporter in `evaluations/world_export_bundle_v2.py` across Scenario C cutoffs (`pre-advisory`, `landfall-48h`, `post-landfall`) for both Delta tables and EPM KPI fixtures.
- **Predecessors:** Owner kickoff ADR (`D-12`, `D-14`). Does not require `ds-business-process/1.0` or cloud VM expansion to begin.
- **Repository paths:** `generators/`, `intelligence/optimization/`, `evaluations/`, `api/`, `apps/web/`, `fixtures/golden/`, `tests/`, `docs/enterprise-architecture/independent-review/`.
- **Verification and exit:** Frozen `SCN-C` manifest plus independent external oracle; deterministic replay on pinned seed; passing adverse battery (stale advisory, conflicting terminal nomination, `PROHIBITED` emergency override, cross-cutoff leak probe, live value-based leak scan); zero hidden-truth or temporal leaks.

### WP-7C: Staged enterprise applications, `UC-4` BI scorecards, Langfuse v3, and hosting

- **Objective:** Stand up the staged baseline components deferred by [ADR-0047](../../adr/0047-slice1-active-core-vs-staged-apps.md) and [ADR-0055](../../adr/0055-slice1-hosting-observability-postgres-workflow-and-databricks-sync.md) (`PPC-REVIEW-003 §1-2`), including `UC-4` multi-KPI Superset scorecards, without breaking the portable `8,192 MiB` Slice 1 Docker Compose default (`ADR-0067`).
- **Staged component footprint and RAM profile:**

| Staged component | Baseline authority | Role in `WP-7` | RAM floor & class | Sizing basis / operational risk |
|---|---|---|---|---|
| Self-hosted Langfuse v3 (web + worker + ClickHouse + Redis) | `ADR-0048`, `ADR-0055` | Full LLM trace, prompt, and `PPC-016` evaluation UI beyond R2 OTLP JSON | `5.0-6.0 GB` (cited, `PPC-REVIEW-003 §2`) | High: single largest RAM driver; cannot fit inside `8,192 MiB` beside Slice 1 core |
| Grafana OSS | `PPC-009`, `ADR-0047` | Operational metrics, OT lag, and pipeline health dashboards | `0.3-0.5 GB` (`ESTIMATED`) | Low: single Go binary with SQLite/Postgres metadata |
| Apache Superset | `ADR-013`, `ADR-0047` | `UC-4` multi-KPI BI scorecards reading governed DuckDB/Delta views only | `1.0-1.5 GB` (`ESTIMATED`) | Moderate: Python web workers plus metadata DB and Redis cache |
| OpenMetadata | `ADR-007`, `ADR-0047` | Catalog wired to Great Expectations and OpenLineage manifests | `2.5-3.5 GB` (`ESTIMATED`) | High: JVM server plus required Elasticsearch/OpenSearch index backend |
| Twenty CRM | `ADR-022`, `ADR-0047` | Commercial customer accounts and O2C contract engagement surface | `0.8-1.2 GB` (`ESTIMATED`) | Moderate: Node/NestJS server plus worker processes |
| ERPNext | `ADR-023`, `ADR-0047` | O2C invoicing, settlement, and receivables posting | `2.0-3.0 GB` (`ESTIMATED`) | High: Frappe web/worker stack plus MariaDB and Redis |
| Optional Kafka + Debezium CDC benchmark | `ADR-015`, `ADR-016`, `ADR-0046` | Opt-in IT transport swap benchmark against NATS JetStream + outboxes | `1.5-2.5 GB` (`ESTIMATED`) | Moderate: KRaft broker plus JVM Kafka Connect; NATS + outboxes already pass Slice 1 crash drills and Quint CI (`PO-03` stays `planned` in `PPC-REVIEW-004` pending register acceptance) |

- **Combined memory budget:** Running all six staged applications (`ESTIMATED 11.6-15.7 GB` combined, including ClickHouse Langfuse v3) alongside the Slice 1 core (`8.4-9.9 GB` per `PPC-REVIEW-003 §2`) totals `20.0-25.6 GB` active RAM. That exceeds both the `8,192 MiB` local portable Compose cap (currently `7,936 MB` limit sum) and `exe.dev`'s `16 GB` (`$75/month`) top Personal tier (`ADR-0062`). Putting staged components behind opt-in Compose profiles (`--profile observability`, `--profile bi`, `--profile o2c`) preserves the default `<= 8,192 MiB` Slice 1 profile on local machines.
- **Hosting and footprint options (`D-13`):**
  1. **Local Compose opt-in profiles, lean staged subset (`$0` extra cloud spend):** Keep default `infra/docker-compose.yml` unchanged (`7,936 MB <= 8,192 MiB`). Add opt-in profiles for Grafana OSS, Superset, and ClickHouse Langfuse v3 (requiring `>= 16 GB` host RAM when Langfuse v3 runs beside Slice 1 stores). Defer Twenty CRM, ERPNext, and OpenMetadata until an O2C demo or cloud hosting budget is approved.
  2. **Expanded cloud hosting for all six staged apps:** Either (a) upgrade `exe.dev` to `16 GB` (`$75/month`, `ADR-0062`) using mutually exclusive Compose profiles so no two heavy stacks run together, or (b) provision a `24-32 GB` multi-VM or external cloud VPS host (exact provider pricing verified before provisioning) if all six apps must stay live simultaneously.
  3. **Retire staged apps for `R6`:** Keep the lean Slice 1 stack (FastAPI + React + Relate WASM + hourly R2 OTel JSON) through `R6` and amend `ADR-0047` and `ADR-0055`.

### WP-7D: Full R6 qualification and owner sign-off

- **Objective:** Execute all six [VERIFY-001 §2](../07-scenarios-verification/PPC-VERIFY-001_Verification_and_Release_Qualification.md#2-minimum-independent-challenges) independent challenge families across `UC-1` through `UC-6`, compile digest-verified `R6` `RunEvidence`, obtain an independent reviewer verdict (Claude Fable 5.2), and present the `R6` release package for Hamid Adesokan's owner-approved PR sign-off.
- **Fail-closed exit rule:**
  - `R6` emits **`QUALIFIED`** if and only if all six `VERIFY-001` families pass, zero hidden-truth or temporal leaks occur, `ADR-0068` Conditions 10, 11, and 12 are closed, and all four upstream adapters (`EPM` `ds-business-process/1.0`, `ICE`, `ECE`, and `EDI` structured-DEXPI release) carry `maturity_status: "APPROVED_UPSTREAM_RELEASE"`.
  - If `WP-7B` (and optional `WP-7C`) finish before all four upstream releases land, the builder emits **`QUALIFIED_PROVISIONAL`** and blocks any `QUALIFIED` claim mechanically in CI.

## 4. Phased pull request sequence

Every pull request follows `way-of-working` full path (`scripts/check.sh`, `scripts/check_quint.sh` when state machines change, independent Claude Fable 5.2 pre-push review, CI + Cursor Automation review, and zero edits to frozen Slice 1 files).

| Phase PR | Track | Deliverable | Gate / verification |
|---|---|---|---|
| `PR-7.0` | Governance | Record owner kickoff ADR (`D-12` through `D-16`) in `docs/adr/answers/` and `docs/adr/0077-...`. Follow the `ADR-0076` convention: keep `ADR-0069` byte-identical (no `amends: ADR-0069` edge) and amend `ADR-0068` Condition 13 (and `ADR-0064`) to lift the hold only for owner-approved sub-tracks. | `scripts/adr_graph.py`, `check_package.py`, frozen-file SHA-256 check, verbatim owner answers |
| `PR-7.1` | `WP-7B` | Pinned `OBSERVED` NOAA/NHC hurricane vintage ingest to `pearland-petroleum-corp` R2 (`raw/external/noaa/`), frozen `SCN-C` manifest, and independent external oracle | SHA-256 R2 round-trip check, `OBSERVED` vs `SYNTHETIC` provenance tests |
| `PR-7.2` | `WP-7B` | `PyMC` probabilistic disruption model (intensity, rainfall-flooding, and surge inputs), Scenario C vertical slice (`UC-5` + `UC-4` workspace mode-swing view -> Pyomo `EQ-09` -> policy gate -> branch replay), and per-cutoff Delta/EPM delivery (`Condition 12` closure via `world_export_bundle_v2.py`) | Pinned-seed replay tests, adverse battery, `scripts/check.sh` |
| `PR-7.3` | `WP-7B` | Blind ECE agent evaluation harness (`PPC-016`) reusing `world_export_bundle_v2.py`'s value-based leak scanner and 256-bit CSPRNG-salted scoring tokens against `pearland-petroleum-hidden` to formally close `Condition 11` | Live two-bucket R2 HTTP 403 + zero value-leak scan + recorded and live OpenRouter scoring tests |
| `PR-7.4` | `WP-7C` | Opt-in observability/BI Compose profiles (`Grafana OSS`, `Apache Superset` for `UC-4` scorecards, `ClickHouse Langfuse v3`) per `D-13`, keeping default Slice 1 profile `<= 8,192 MiB` | Live Compose startup, OTLP-to-Langfuse trace redaction test, default memory-cap verification |
| `PR-7.5` | `WP-7C` (if approved) | Staged O2C/catalog profiles (`Twenty CRM`, `ERPNext`, `OpenMetadata`), expanded cloud VM manifests (`16 GB` profiled or `24-32 GB` full), and optional Kafka/Debezium benchmark per `D-13` and `D-15` | Per-store backup/restore parity, memory ceiling check |
| `PR-7.6` | `WP-7A` | Adopt `APPROVED_UPSTREAM_RELEASE` pins (`ds-business-process/1.0`, `ICE`, `ECE`, `EDI` structured DEXPI), run EPM process-conformance evaluation (`PPC-017`), and upgrade `WorldExportBundle` checks to contract validation (`Condition 10` closure) | `pyshacl`, EPM competency queries, contract schema tests across all four adapters |
| `PR-7.7` | `WP-7D` | Full 6-family `VERIFY-001` `R6` `RunEvidence`, new independent Claude Fable 5.2 qualification report (`PPC-REVIEW-008`), and owner `R6` sign-off PR | Fail-closed `R6` builder, digest verification, owner PR signature |

## 5. Risks, failure modes, and invariants

| Risk or failure mode | Why it matters | Concrete mitigation |
|---|---|---|
| **RAM and cloud cost overrun in `WP-7C`** | Running all six staged apps (`ESTIMATED 11.6-15.7 GB`) beside Slice 1 stores (`8.4-9.9 GB`) totals `20.0-25.6 GB`, exceeding both the `8,192 MiB` local cap and `exe.dev`'s `16 GB` (`$75/month`) top Personal tier | Gate staged apps behind opt-in Compose profiles; pick lean local profiles vs expanded cloud budget explicitly in `D-13` before adding any container |
| **Premature `QUALIFIED` claim** | Running Scenario C while any entry in `upstream_adapter_pins` remains `PROVISIONAL_COMMIT_PIN` violates `VERIFY-001 §3` and `world_export_bundle.schema.json` | Make the `R6` builder inspect all four `semantic/adapters/*.adapter.json` files and fail closed to `QUALIFIED_PROVISIONAL` unless every adapter is `APPROVED_UPSTREAM_RELEASE` |
| **Secret-key leakage in blind `PPC-016` evaluation** | Public repo fixtures can be reproduced from code, so HTTP 403 alone proves only the R2 credential boundary (`ADR-0068` Condition 11) | Reuse `world_export_bundle_v2.py`'s 256-bit salted scoring tokens in `pearland-petroleum-hidden` and run its value-based and Parquet binary leak scans over every `observable/` artifact |
| **Accidental mutation of frozen Slice 1 or `WM-3` gates** | Editing `ADR-0069`, `refinery_a_ot_tags.yaml`, `world_export_bundle_v1.py`, or historical R4/R5 closure records breaks signed digests; bundling `WM-3` promotion without human `E7` violates `D-09` | Keep CI SHA-256 locks active on every PR; keep `WM-3` `E7` human blind panel independent unless `D-16` couples them |
| **Non-deterministic `PyMC` MCMC sampling** | Unseeded MCMC draws break reproducible `RunEvidence` and branch comparisons | Pin `PyMC` version, PRNG seed, sampler config, and environment digest in the `SCN-C` manifest; test posterior summary tolerances explicitly |

## 6. Owner kickoff decisions required (D-12 through D-16)

Before any `WP-7` PR opens, Hamid Adesokan's rulings on five mutually exclusive decisions are needed. These five choices will appear as interactive decision cards on the accompanying local Lavish review board (`ppc-wp7-kickoff-plan-review.html`, kept outside Git).

| ID | Decision scope | Option A (recommended) | Option B | Option C |
|---|---|---|---|---|
| `D-12` | **Kickoff timing and sub-tracks to open now** (timing only) | **Phased kickoff, `WP-7B` only now:** Release `ADR-0068` Condition 13 for `WP-7B` (`SCN-C` Hurricane, `UC-4`/`UC-5`, blind ECE eval, Conditions 11 and 12, capped at `QUALIFIED_PROVISIONAL`). Keep `WP-7C` held until `WP-7B` finishes and keep `WP-7A` waiting on upstream releases. | **Keep all of `WP-7` held:** Leave every `WP-7` track untouched until `ds-business-process/1.0`, ICE, ECE, and EDI structured-DEXPI releases publish, then open all tracks together toward `QUALIFIED`. | **Open `WP-7B` and `WP-7C` now:** Release Condition 13 for both `WP-7B` and `WP-7C` immediately (using the footprint selected in `D-13`), adopting `WP-7A` as upstream releases publish. |
| `D-13` | **Staged application footprint and hosting when `WP-7C` runs** (footprint and budget only) | **Local Compose opt-in profiles, lean staged subset (`$0` extra cloud spend):** Keep default `infra/docker-compose.yml` `<= 8,192 MiB`. Add opt-in profiles for Grafana OSS, Superset, and ClickHouse Langfuse v3 (requires `>= 16 GB` host RAM when Langfuse v3 runs beside Slice 1 stores). Defer Twenty CRM, ERPNext, and OpenMetadata until an O2C demo or cloud budget is approved. | **Expanded cloud hosting for all six staged apps:** Provision either `exe.dev` `16 GB` (`$75/month`, `ADR-0062`) with mutually exclusive Compose profiles, or a `24-32 GB` multi-VM / external cloud VPS (pricing verified before provisioning) to run all six apps (`20.0-25.6 GB` active floor with Slice 1 stores) concurrently. | **Retire staged apps for `R6`:** Keep the lean Slice 1 stack (FastAPI + React + Relate WASM + R2 OTel JSON) through `R6` and amend `ADR-0047` and `ADR-0055`. |
| `D-14` | **Pinned `OBSERVED` NOAA/NHC hurricane vintage (`SCENARIO-001 §4`)** | **Hurricane Harvey (August 2017, middle Texas coast landfall near Rockport; extreme Houston-Pearland rainfall flooding):** Direct regional fit to Pearland Petroleum Corporation and EIA Gulf Coast refinery utilization drop; `PyMC` model includes rainfall-flooding exposure alongside wind and surge. | **Hurricane Laura (August 2020, Sabine-Neches / Lake Charles corridor):** Fast-intensifying Category 4 Gulf Coast landfall stressing short-horizon wind/surge shutdown and restart planning. | **Defer selection:** Keep NOAA hurricane vintage unpinned until `PR-7.1` begins. |
| `D-15` | **Optional Kafka + Debezium CDC IT transport swap (`ADR-015`, `ADR-016`, `ADR-0046`)** | **Keep NATS JetStream + transactional outboxes:** Skip the optional Kafka/Debezium swap through `R6`, retaining the path already tested in Slice 1 crash drills and Quint CI (`PO-03` still `planned` in `PPC-REVIEW-004`) and saving `ESTIMATED 1.5-2.5 GB` RAM. | **Run bounded Kafka + Debezium benchmark in `WP-7C`:** Add an opt-in benchmark profile comparing Kafka/Debezium against NATS JetStream on Scenario C. | *(No third option)* |
| `D-16` | **Coupling between `WP-7` (`R6`) and `WM-3` human `E7` blind panel (`D-09`)** | **Keep tracks independent:** Run `WP-7` and `R6` on the promoted Slice 1 + `WM-2` baseline while `WM-3` promotion waits independently for the private historian archive and `>= 3`-reviewer human `E7` panel (`ADR-0076` `D-09`). | **Gate `R6` on `WM-3` promotion:** Hold `R6` closure until the `WM-3` human `E7` blind panel also completes and promotes `WM-3`. | *(No third option)* |
