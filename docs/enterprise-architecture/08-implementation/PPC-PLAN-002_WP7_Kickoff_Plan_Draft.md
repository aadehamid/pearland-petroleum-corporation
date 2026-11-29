# PPC-PLAN-002: Scoped WP-7 kickoff plan draft

> **Hold notice (ADR-0069 and ADR-0076 D-11):** `WP-7` remains held untouched under [ADR-0069](../../adr/0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md) (`KEEP_WP7_HELD`). This `PROPOSED` kickoff plan authorizes no `WP-7` code, no staged application containers, no cloud VM provisioning, no upstream adapter promotion, and no `R6` qualification claim. Execution opens only after Hamid Adesokan approves a separate kickoff ADR.

| Control | Value |
|---|---|
| ID / status | `PPC-PLAN-002` / `PROPOSED` draft (`v0.1.0`, `2026-11-29`) awaiting owner kickoff review |
| Authorizing directive | [ADR-0076](../../adr/0076-owner-post-wm3-rulings-po18-po19-e7-equinor-c7-c8-and-wp7-plan.md) `D-11` (`Option A`) |
| Governing baseline | [PPC-PLAN-001](PPC-PLAN-001_Implementation_Work_Packages_and_Readiness.md) §3 (`WP-7`), [SCENARIO-001](../07-scenarios-verification/PPC-SCENARIO-001_Golden_Enterprise_Scenarios.md) §4, [VERIFY-001](../07-scenarios-verification/PPC-VERIFY-001_Verification_and_Release_Qualification.md), [PLATFORM-001](../06-platform-operations/PPC-PLATFORM-001_Infrastructure_Security_and_Operations.md), [PPC-REVIEW-003](../independent-review/PPC-REVIEW-003_System_and_Decision_Register.md), [ADR-0042](../../adr/0042-provisional-adapters-for-upstream-repositories.md), [ADR-0047](../../adr/0047-slice1-active-core-vs-staged-apps.md), [ADR-0055](../../adr/0055-slice1-hosting-observability-postgres-workflow-and-databricks-sync.md), [ADR-0062](../../adr/0062-po12a-signoff-openrouter-endpoint-and-local-hosting.md), [ADR-0068](../../adr/0068-phase2-live-stack-r5-and-wp8b-provisional-standin-ruling.md), [ADR-0069](../../adr/0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md) |
| Inspected repository baseline | `main` at `c4cf1e7` (after PRs `#78`, `#79`, and `#80` completed `ADR-0076` `D-07` through `D-10`) |

## 1. Purpose and non-authorization boundary

`WP-7` is the final work package in [PPC-PLAN-001](PPC-PLAN-001_Implementation_Work_Packages_and_Readiness.md) (`PPC-014` Phases 11 and 12, readiness gate `R6`). It combines four distinct efforts: adopting approved upstream releases (`ds-business-process/1.0`, ICE, EDI, and ECE), running Scenario C (Gulf Coast hurricane disruption, `UC-5`) with blind agent evaluation (`PPC-016`), standing up staged enterprise applications and ClickHouse-backed Langfuse v3, and earning a full `QUALIFIED` release verdict across `UC-1` through `UC-6`.

Bundling all four efforts into one upfront milestone would block engineering progress on external repository releases and force premature cloud hosting spend. This draft splits `WP-7` into four bounded sub-tracks (`WP-7A` through `WP-7D`), maps every prerequisite against verified repository state on `main @ c4cf1e7`, states exact hardware and qualification limits, and puts five owner kickoff choices (`D-12` through `D-16`) in front of Hamid Adesokan.

This document changes no gate status:

1. `WP-7` stays `NOT_STARTED` and held under [ADR-0069](../../adr/0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md).
2. `ADR-0069`, Slice 1 `fixtures/golden/refinery_a_ot_tags.yaml`, `evaluations/world_export_bundle_v1.py`, and historical `R4`/`R5` closure artifacts stay byte-identical.
3. `WM-3` stays at `MODEL_VERIFIED_AWAITING_FORMAL_E7_PANEL` (`wm3_promoted: false`, `E7` `planned`) under [ADR-0076](../../adr/0076-owner-post-wm3-rulings-po18-po19-e7-equinor-c7-c8-and-wp7-plan.md) `D-09` until a private non-public historian archive and a `>= 3`-reviewer human blind panel complete.

## 2. Verified starting state on main

Every Slice 1 prerequisite for `WP-7` (`WP-5B`, `WP-6`, `WP-8A`, `WP-8B`) and every post-`WM-3` housekeeping ruling (`D-07` through `D-10`) has merged on `main`:

| Area | Current verified state (`main @ c4cf1e7`) | Governing record | Remaining limit for `WP-7` / `R6` |
|---|---|---|---|
| Slice 1 gates (`R4`, `R5`, `WP-5`, `WP-5B`, `WP-6`, `WP-8A`, `WP-8B`) | Closed at `QUALIFIED_PROVISIONAL`; live 7-service Docker Compose `DEV-R5-06` passed at `1,580.33 / 8,192 MiB` RAM (PR `#76`); `world_export_bundle_v2.py` calibrated with per-cutoff Delta `_delta_log/` in R2 (PR `#75`) | [ADR-0068](../../adr/0068-phase2-live-stack-r5-and-wp8b-provisional-standin-ruling.md), [ADR-0069](../../adr/0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md), [ADR-0074](../../adr/0074-owner-morning-review-ratification-d3-po16-e7-r2-and-live-dev-r5-06.md) | Capped at `QUALIFIED_PROVISIONAL` until all four upstream adapters move off `PROVISIONAL_COMMIT_PIN`; `ADR-0068` Conditions 10, 11, and 12 stay open for `WP-7` |
| World Model Hardening (`WM-1`, `WM-2`, `WM-3`) | `WM-1` and `WM-2` promoted; `PO-18` (PR `#78`) and `PO-19` at Quint `max-steps=12` (PR `#79`) are `accepted with conditions`; `WM-3` uses live R2-pinned Equinor `OBSERVED` assays (`cff746cb...`) with formal `C7`/`C8` registered in [PPC-REVIEW-004](../independent-review/PPC-REVIEW-004_Proof_Obligation_and_Validation_Register.md) `v1.12.0` (PR `#80`) | [ADR-0072](../../adr/0072-wm1-gate-promotion-and-po13-po15-acceptance.md), [ADR-0075](../../adr/0075-wm2-gate-promotion-po16-acceptance-and-wm3-unlock.md), [ADR-0076](../../adr/0076-owner-post-wm3-rulings-po18-po19-e7-equinor-c7-c8-and-wp7-plan.md) | `WM-3` stays `MODEL_VERIFIED_AWAITING_FORMAL_E7_PANEL` (`wm3_promoted: false`) under `D-09` until a private historian archive and `>= 3`-reviewer human blind panel run |
| Hosting and LLM endpoints | Local Mac Docker Compose (`infra/docker-compose.yml`, `8,192 MiB` budget) at `$0` extra cloud spend; existing `$15/month` `exe.dev` plan untouched; Cloudflare R2 two-bucket split (`pearland-petroleum-corp` and `pearland-petroleum-hidden`) live; OpenRouter `thinkingmachines/inkling-small` and optional `perplexity/pplx-decider-v1.3:free` authorized | [ADR-0057](../../adr/0057-two-bucket-r2-hidden-isolation-and-legacy-bucket-retirement.md), [ADR-0062](../../adr/0062-po12a-signoff-openrouter-endpoint-and-local-hosting.md), [ADR-0063](../../adr/0063-fullstack-fastapi-template-perplexity-decider-and-claude-fable-reviewer.md), [ADR-0067](../../adr/0067-phase2-volume-r4-live-r5-r2-persistence-visibility-and-portable-docker.md) | Adding ClickHouse-backed Langfuse v3 (`5.0-6.0 GB` RAM floor) plus staged enterprise apps exceeds the `8,192 MiB` local portable budget and the `12 GB` Slice 1 VM target |
| Upstream adapters (`semantic/adapters/*.adapter.json`) | All four remain `PROVISIONAL_COMMIT_PIN` (`approved_upstream_release: null`): `EPM` (`511a9e8d`), `ICE` (`1467e92`), `EDI` (`12a4a6a`), `ECE` (`750b398`) | [ADR-0042](../../adr/0042-provisional-adapters-for-upstream-repositories.md), [ADR-0068](../../adr/0068-phase2-live-stack-r5-and-wp8b-provisional-standin-ruling.md) Condition 10 | Full `QUALIFIED` (`R6`) requires approved releases for `ds-business-process/1.0`, ICE tag/UNS mappings, and ECE evidence schemas (plus EDI `GAP-005` where required) |

### 2.1 Open upstream release dependencies

Per [VERIFY-001 §3](../07-scenarios-verification/PPC-VERIFY-001_Verification_and_Release_Qualification.md#3-release-gate-and-open-decisions), PPC distinguishes `QUALIFIED_PROVISIONAL` from full `QUALIFIED`. Inspecting `semantic/adapters/*.adapter.json` confirms four open upstream items:

1. **EPM (`aadehamid/enterprise-performance-model`, pinned `511a9e8d`):** Needs the `ds-business-process/1.0` generalized downstream process ontology release (separate upstream track from `kpi-store/1.2`).
2. **ICE (`aadehamid/industrial-context-engineering`, pinned `1467e92`):** Needs the declarative tag-to-ISA-95 mapping YAML contract release and Sparkplug B UNS publication contract release.
3. **ECE (`aadehamid/enterprise-context-engineering`, pinned `750b398`):** Needs the published reusable JSON Schema package for evidence, claims, and decision dossiers.
4. **EDI (`aadehamid/engineering-drawing-intelligence`, pinned `12a4a6a`):** Structured DEXPI `schemas/canonical-world.schema.json` already passes JSON Schema validation; flat-drawing PDF/CAD extraction (`GAP-005`) remains a pending upstream release.

## 3. Proposed four-track WP-7 breakdown

Splitting `WP-7` into four bounded sub-tracks separates work PPC can complete locally right away from work gated on external repo releases or cloud VM expansion.

```mermaid
flowchart LR
    S1["Closed Slice 1\nR4/R5/WP-8B (ADR-0069)\n+ WM-1/2 & D-07..D-10"] --> D12{"Owner Kickoff\nADR (D-12..D-16)"}
    D12 --> WP7B["WP-7B: Scenario C Hurricane\n(UC-5, NOAA, PyMC)\n+ Blind ECE Eval & Cond. 11/12"]
    D12 --> WP7C["WP-7C: Staged Apps & Langfuse v3\n(Compose profiles or 16 GB\ntwo-VM exe.dev)"]
    UP["Upstream Releases\n(ds-business-process/1.0,\nICE, ECE, EDI)"] --> WP7A["WP-7A: Upstream Release Adoption\n& EPM Conformance (PPC-017)"]
    WP7B --> WP7D["WP-7D: R6 Qualification\n6-family VERIFY-001 + Owner Sign-off"]
    WP7C --> WP7D
    WP7A --> WP7D
    E7["Separate Track (D-09):\nWM-3 Private Archive + Human E7"] -. "independent unless\ncoupled by D-16" .-> WP7D
```

### WP-7A: Upstream release adoption and EPM process conformance

- **Objective:** Replace `PROVISIONAL_COMMIT_PIN` manifests in `semantic/adapters/{epm,ice,edi,ece}.adapter.json` with approved upstream release pins, bind generalized `ds-business-process/1.0` IRIs (`ADR-0044`, `PPC-017`), and upgrade `WP-8B`/`v2` sister-repo checks from smoke level to machine-readable contract validation (`ADR-0068` Condition 10).
- **Predecessors:** Published upstream releases from EPM (`ds-business-process/1.0`), ICE, and ECE (and EDI `GAP-005` if included in `R6` scope).
- **Repository paths:** `semantic/adapters/`, `semantic/ontology/`, `semantic/shapes/`, `semantic/mappings/epm_kpi_bindings.yaml`, `evaluations/world_export_bundle_v2.py`, `tests/`.
- **Verification and exit:** `pyshacl` and competency queries pass against released `ds-business-process/1.0` IRIs; EPM process-conformance evaluation (`PPC-017`) passes; every adopted adapter records `maturity_status: "APPROVED_RELEASE"` and a non-null `approved_upstream_release`.
- **Qualification ceiling:** Until `WP-7A` finishes, any completed `WP-7B` or `WP-7C` milestone remains capped at `QUALIFIED_PROVISIONAL`.

### WP-7B: Scenario C Gulf Coast hurricane regression and blind ECE evaluation

- **Objective:** Deliver the complete `UC-5` Gulf Coast hurricane scenario ([SCENARIO-001 §4](../07-scenarios-verification/PPC-SCENARIO-001_Golden_Enterprise_Scenarios.md#4-hurricane-regression-and-qualification)) and blind agent evaluation harness (`PPC-016`) on the existing local Docker Compose + R2 stack (`$0` extra cloud cost), closing `ADR-0068` Conditions 11 and 12 in the process.
- **Concrete scope:**
  1. **Pinned `OBSERVED` NOAA/NHC hurricane vintage:** Ingest one historical Gulf Coast hurricane advisory sequence and EIA Gulf Coast market context into `pearland-petroleum-corp` R2 (`raw/external/noaa/vintage=.../`) with SHA-256 pins and secret-free manifest metadata in `fixtures/golden/`. All fictional Refinery A unit curtailments, terminal stockouts, and customer margin losses stay strictly tagged `SYNTHETIC` or `ESTIMATED`.
  2. **Probabilistic capacity-loss and commercial cascade:** Implement a pinned-seed `PyMC` probabilistic disruption model (`PPC-011`, `PPC-PLAN-001 §3`) mapping NOAA advisory intensity and surge probabilities to Refinery A unit availability, ULSD output, `TERM-01`..`TERM-03` terminal inventory, customer OTIF, and Margin-at-Risk; feed alternatives through the Pyomo Planning LP (`EQ-09`), policy-gated human approval (`ADR-0056`), child branch execution, and learning-case capture.
  3. **Hardened blind ECE agent evaluation (`PPC-016` and `ADR-0068` Condition 11):** Run recorded-response and live OpenRouter agent evaluations against hidden ground truth stored strictly in `pearland-petroleum-hidden` using non-reproducible per-run secret scoring tokens and value-based leak detection (closing Condition 11's distinction between R2 credential boundaries and secret content). Score zero hidden-truth leakage, zero temporal leakage, and claim-level provenance coverage.
  4. **Per-cutoff analytical delivery (`ADR-0068` Condition 12):** Extend the PR `#75` per-cutoff Delta `_delta_log/` pattern in `world_export_bundle_v2.py` to cover Scenario C cutoff cuts (`pre-advisory`, `landfall-48h`, `post-landfall`) for both Delta tables and EPM KPI fixtures.
- **Predecessors:** Owner kickoff ADR (`D-12`, `D-14`). Does **not** require `ds-business-process/1.0` or cloud VM expansion to begin.
- **Repository paths:** `generators/`, `intelligence/optimization/`, `evaluations/`, `fixtures/golden/`, `tests/`, `docs/enterprise-architecture/independent-review/`.
- **Verification and exit:** Frozen `SCN-C` manifest + external independent oracle; deterministic replay on pinned seed; passing adverse battery (stale advisory, conflicting terminal nomination, `PROHIBITED` emergency override, cross-cutoff leak probe, hidden-truth secret-token leak scan); zero hidden-truth or temporal leaks.

### WP-7C: Staged enterprise applications, Langfuse v3, and hosting topology

- **Objective:** Stand up the staged baseline components deferred by [ADR-0047](../../adr/0047-slice1-active-core-vs-staged-apps.md) and [ADR-0055](../../adr/0055-slice1-hosting-observability-postgres-workflow-and-databricks-sync.md) (`PPC-REVIEW-003 §1-2`) without breaking the portable `8,192 MiB` Slice 1 Docker Compose profile (`ADR-0067`).
- **Staged component footprint and RAM profile:**

| Staged component | Baseline authority | Role in `WP-7` | Estimated RAM floor | Operational risk if always-on |
|---|---|---|---|---|
| Self-hosted Langfuse v3 (web + worker + ClickHouse + Redis) | `ADR-0048`, `ADR-0055` | Full LLM trace, prompt, and `PPC-016` agent evaluation UI replacing R2-only OTLP JSON | `5.0-6.0 GB` | High: single largest RAM driver; cannot fit inside `8,192 MiB` alongside core stores |
| Grafana OSS | `PPC-009`, `ADR-0047` | Operational metrics, OT lag, and pipeline health dashboards | `0.3-0.5 GB` | Low |
| Apache Superset | `ADR-013`, `ADR-0047` | Multi-KPI BI scorecards reading governed DuckDB/Delta views only | `1.0-1.5 GB` | Moderate |
| OpenMetadata | `ADR-007`, `ADR-0047` | Catalog wired to Great Expectations and OpenLineage manifests (requires search backend) | `2.5-3.5 GB` | High: JVM/search overhead adds heavy baseline RAM |
| Twenty CRM | `ADR-022`, `ADR-0047` | Commercial customer accounts and O2C contract engagement surface | `0.8-1.2 GB` | Moderate |
| ERPNext | `ADR-023`, `ADR-0047` | O2C invoicing, settlement, and receivables posting (MariaDB + Redis + Frappe workers) | `2.0-3.0 GB` | High: heavyweight stack and complex migration maintenance |
| Optional Kafka + Debezium CDC benchmark | `ADR-015`, `ADR-016`, `ADR-0046` | Opt-in IT transport swap comparison against NATS JetStream + outboxes | `1.5-2.5 GB` | Moderate; NATS JetStream + outboxes already proved `PO-03` |

- **Sizing reality check:** Turning on all six staged applications plus the Slice 1 core (`8.4-9.9 GB` per `PPC-REVIEW-003 §2`) simultaneously requires `20-25 GB` total RAM, which exceeds even a single `16 GB` two-VM split unless components are grouped into opt-in Compose profiles or trimmed by owner decision (`D-13`). Keeping Slice 1's `infra/docker-compose.yml` default profile unchanged (`<= 8,192 MiB`) and placing staged components in opt-in Compose profiles (`--profile observability`, `--profile bi`, `--profile o2c`) prevents regression on local macOS/Windows machines.
- **Hosting options (`D-13`):**
  1. **Local Compose profiles + lean staged subset (`$0` extra cloud cost):** Add opt-in profiles for Grafana OSS, Superset, and ClickHouse-backed Langfuse v3 (started only when evaluating traces or scorecards); keep Twenty CRM, ERPNext, and OpenMetadata deferred until an O2C demo or paid VM expansion is needed.
  2. **Full `ADR-0055` 16 GB+ two-VM `exe.dev` split:** Expand beyond the existing `$15/month` `exe.dev` allowance (`ADR-0062`) into VM A (core stores) and VM B (staged apps + Langfuse v3), with Compose profiles preventing OOM.
  3. **Lean core through `R6`:** Retain FastAPI + React + Relate WASM + hourly OTel JSON to R2 through `R6` and amend `ADR-0047`/`ADR-0055` to retire the staged application footprint.

### WP-7D: Full R6 qualification and owner sign-off

- **Objective:** Execute all six [VERIFY-001 §2](../07-scenarios-verification/PPC-VERIFY-001_Verification_and_Release_Qualification.md#2-minimum-independent-challenges) independent challenge families across `UC-1` through `UC-6`, compile digest-verified `R6` `RunEvidence`, obtain an independent reviewer verdict (Claude Fable 5.2), and present the `R6` release package for Hamid Adesokan's owner-approved PR sign-off.
- **Exit rule (strictly fail-closed):**
  - `R6` emits **`QUALIFIED`** if and only if all six `VERIFY-001` families pass, zero hidden-truth or temporal leaks occur, `ADR-0068` Conditions 10, 11, and 12 are closed, and **every** required upstream adapter (`EPM` `ds-business-process/1.0`, `ICE`, `ECE`, and `EDI` per scope) carries `maturity_status: "APPROVED_RELEASE"`.
  - If `WP-7B` (and optional `WP-7C`) finish before all upstream releases land, the builder must emit **`QUALIFIED_PROVISIONAL`** and block any `QUALIFIED` claim mechanically in CI.

## 4. Phased pull request sequence

Every pull request below follows the repository's `way-of-working` full path (`scripts/check.sh`, `scripts/check_quint.sh` when state machines change, independent Claude Fable 5.2 review before every push, CI + Cursor Automation review, and zero edits to frozen Slice 1 files).

| Phase PR | Track | Deliverable | Gate / verification |
|---|---|---|---|
| `PR-7.0` | Governance | Record owner kickoff ADR (`D-12` through `D-16`) in `docs/adr/answers/` and `docs/adr/0077-...`, lifting the `ADR-0069` hold only for approved sub-tracks | `scripts/adr_graph.py`, `check_package.py`, owner verbatim answers |
| `PR-7.1` | `WP-7B` | Pinned `OBSERVED` NOAA/NHC hurricane vintage ingest to `pearland-petroleum-corp` R2 (`raw/external/noaa/`), frozen `SCN-C` manifest, and independent external oracle | SHA-256 R2 round-trip check, `OBSERVED` vs `SYNTHETIC` provenance tests |
| `PR-7.2` | `WP-7B` | `PyMC` probabilistic capacity-loss model, Scenario C vertical slice (curtailment -> terminal stock -> OTIF/Margin-at-Risk -> Pyomo `EQ-09` -> policy gate -> branch replay), and per-cutoff Delta/EPM delivery (`Condition 12`) | Pinned-seed replay tests, adverse battery, `scripts/check.sh` |
| `PR-7.3` | `WP-7B` | Blind ECE agent evaluation harness (`PPC-016`), non-reproducible hidden scoring keys in `pearland-petroleum-hidden`, and value-based + Parquet binary leak scanner (`Condition 11`) | Live two-bucket R2 HTTP 403 + zero value-leak scan + recorded and live OpenRouter scoring tests |
| `PR-7.4` | `WP-7C` | Opt-in observability/BI Compose profiles (`Grafana OSS`, `Apache Superset`, `ClickHouse Langfuse v3`) per `D-13` decision, verifying default Slice 1 profile stays `<= 8,192 MiB` | Live Compose startup, OTLP-to-Langfuse trace redaction test, memory cap verification |
| `PR-7.5` | `WP-7C` (if approved) | Staged O2C/catalog profiles (`Twenty CRM`, `ERPNext`, `OpenMetadata`) and/or `16 GB` two-VM `exe.dev` manifests + optional Kafka/Debezium benchmark per `D-13` and `D-15` | Per-store backup/restore parity, memory ceiling check |
| `PR-7.6` | `WP-7A` | Upstream release adoption (`ds-business-process/1.0`, `ICE`, `ECE`, `EDI`), EPM process-conformance evaluation (`PPC-017`), and contract-level `WorldExportBundle` checks (`Condition 10`) | `pyshacl`, EPM competency queries, contract schema tests across all four upstream repos |
| `PR-7.7` | `WP-7D` | Full 6-family `VERIFY-001` `R6` `RunEvidence`, new independent Claude Fable 5.2 qualification report (`PPC-REVIEW-008`), and owner `R6` sign-off PR | Fail-closed `R6` builder, digest verification, owner PR signature |

## 5. Risks, failure modes, and invariants

| Risk or failure mode | Why it matters | Concrete mitigation |
|---|---|---|
| **RAM and cloud cost blow-up in `WP-7C`** | Running ClickHouse Langfuse v3 (`5-6 GB`), OpenMetadata (`2.5-3.5 GB`), ERPNext (`2-3 GB`), Superset (`1-1.5 GB`), and Twenty (`0.8-1.2 GB`) alongside Slice 1 stores (`8.4-9.9 GB`) totals `20-25 GB` and breaks both local Docker and a naive 16 GB split | Gate staged apps behind opt-in Compose profiles; choose lean vs full footprint explicitly in `D-13` before adding any container |
| **Premature `QUALIFIED` claim** | Running Scenario C while `EPM`, `ICE`, `EDI`, or `ECE` still uses `PROVISIONAL_COMMIT_PIN` violates `VERIFY-001 §3` | Make the `R6` evidence builder inspect `semantic/adapters/*.adapter.json` and fail closed to `QUALIFIED_PROVISIONAL` if any adapter lacks `APPROVED_RELEASE` |
| **Secret-key leakage in blind `PPC-016` evaluation** | Public repo fixtures can be reproduced from code, so HTTP 403 alone does not prove secret scoring keys stay hidden (`ADR-0068` Condition 11) | Generate non-reproducible per-run hidden keys strictly in `pearland-petroleum-hidden` and run value-based plus Parquet binary leak scans over every `observable/` artifact |
| **Accidental mutation of frozen Slice 1 or `WM-3` gates** | Mutating `ADR-0069`, `refinery_a_ot_tags.yaml`, `world_export_bundle_v1.py`, or historical R4/R5 closure records invalidates signed digests; bundling `WM-3` promotion without human `E7` violates `D-09` | Keep CI SHA-256 locks active on every PR; keep `WM-3` `E7` human blind panel independent unless `D-16` explicitly couples them |
| **Non-deterministic `PyMC` MCMC sampling** | Unseeded MCMC draws break reproducible `RunEvidence` and diff comparisons | Pin `PyMC` version, PRNG seed, sampler config, and environment digest in the `SCN-C` manifest; test posterior summary tolerances explicitly |

## 6. Owner kickoff decisions required (D-12 through D-16)

Before any `WP-7` PR opens, Hamid Adesokan's rulings on five decisions are needed. These five choices appear as interactive decision cards on the accompanying local Lavish review board (`ppc-wp7-kickoff-plan-review.html`, kept outside Git).

| ID | Decision question | Option A (recommended) | Option B | Option C |
|---|---|---|---|---|
| `D-12` | **`WP-7` kickoff timing and scope** | **Phased kickoff starting with `WP-7B` locally:** Lift the hold for `WP-7B` (Scenario C Hurricane + PyMC + blind ECE evaluation + Conditions 11 and 12) on local Docker Compose at `$0` extra cloud cost (capped at `QUALIFIED_PROVISIONAL`); keep `WP-7A` waiting on upstream releases and gate `WP-7C` on `D-13` | **Keep all of `WP-7` held:** Keep every track held under `ADR-0069` until `ds-business-process/1.0`, ICE, and ECE releases publish, then start all tracks together toward full `QUALIFIED` | **Full `WP-7` kickoff now:** Lift the hold across `WP-7B` and `WP-7C` (including staged apps and cloud VM expansion) immediately, adopting `WP-7A` as upstream releases land |
| `D-13` | **Staged enterprise apps and hosting topology (`WP-7C`)** | **Local Compose profiles, lean staged subset (`$0` extra cloud spend):** Keep default Slice 1 Compose `<= 8,192 MiB`; add opt-in profiles for Grafana OSS, Apache Superset, and ClickHouse Langfuse v3; defer Twenty CRM, ERPNext, and OpenMetadata until an O2C demo or cloud VM budget is approved | **Full `ADR-0055` 16 GB+ two-VM `exe.dev` stack:** Provision expanded `exe.dev` VMs beyond the existing `$15/month` plan and deploy all six staged apps (`Twenty`, `ERPNext`, `OpenMetadata`, `Superset`, `Grafana`, `Langfuse v3`) | **Keep lean Slice 1 stack through `R6`:** Skip all staged apps, retain FastAPI + React + Relate WASM + R2 OTel JSON through Scenario C and `R6`, and amend `ADR-0047`/`ADR-0055` |
| `D-14` | **Pinned `OBSERVED` NOAA/NHC hurricane vintage (`SCENARIO-001 §4`)** | **Hurricane Harvey (August 2017, Upper Texas Coast / Houston-Pearland corridor):** Direct geographical fit to Pearland Petroleum Corporation with rich public NOAA/NHC advisories and EIA Gulf Coast refinery utilization data | **Hurricane Laura (August 2020, Sabine-Neches / Lake Charles corridor):** Rapid Category 4 Gulf Coast intensification stressing short-horizon shutdown/restart planning | **Defer selection:** Leave NOAA hurricane vintage unpinned until `PR-7.1` begins |
| `D-15` | **Optional Kafka + Debezium CDC IT transport swap (`ADR-015`, `ADR-016`, `ADR-0046`)** | **Keep NATS JetStream + transactional outboxes:** Skip the optional Kafka/Debezium swap through `R6`, preserving the `PO-03`-proved path and saving `1.5-2.5 GB` RAM | **Run bounded Kafka + Debezium benchmark in `WP-7C`:** Add an opt-in benchmark profile comparing Kafka/Debezium against NATS JetStream on Scenario C | *(No third option)* |
| `D-16` | **Coupling between `WP-7` (`R6`) and `WM-3` human `E7` blind panel (`D-09`)** | **Keep tracks independent:** Run `WP-7` and `R6` on the promoted Slice 1 + `WM-2` baseline while `WM-3` promotion waits independently for the private historian archive and `>= 3`-reviewer human `E7` panel (`ADR-0076` `D-09`) | **Gate `R6` on `WM-3` promotion:** Hold `R6` closure until both the `WM-3` human `E7` blind panel and all four upstream releases complete | *(No third option)* |
