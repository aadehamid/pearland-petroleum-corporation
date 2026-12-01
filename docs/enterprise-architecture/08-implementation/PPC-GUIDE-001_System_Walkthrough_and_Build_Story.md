# PPC-GUIDE-001: System walkthrough and build story

| Control | Value |
|---|---|
| Artifact ID | `PPC-GUIDE-001` |
| Status | `LIVING` (updated whenever a pull request adds a system layer, capability, scenario, or milestone) |
| Audience | Newcomers, executives, and engineers who want to understand how Pearland Petroleum Corporation works and how it was built |
| Purpose | Plain-language architecture walkthrough and deck source document |
| Authoritative companions | [PPC-LOG-001](PPC-LOG-001_Program_Build_and_Decision_Log.md) (PR, ADR, and SHA-256 ledger), [PPC-REVIEW-008](../independent-review/PPC-REVIEW-008_Refinery_A_World_Model_Compendium.html) (refinery equations and proofs), [PPC-PLAN-001](PPC-PLAN-001_Implementation_Work_Packages_and_Readiness.md) (work packages), [GLOSSARY.md](../../../GLOSSARY.md) |

Pearland Petroleum Corporation (PPC) is a fictional North American downstream oil and gas company. Every internal refinery capacity, tank, terminal, customer, and scenario impact in this guide is synthetic (`SYNTHETIC`), derived (`DERIVED`), estimated (`ESTIMATED`), or a scenario assumption (`SCENARIO_ASSUMPTION`). Only pinned public datasets from agencies such as NOAA, EIA, EPA, PHMSA, and Equinor are observed facts (`OBSERVED`).

## 1. Why PPC exists

A single event in a real oil refinery does not stay inside one spreadsheet or one database. A compressor slowdown, a failed lab sample, or a Gulf Coast hurricane moves through physical equipment, plant sensors, engineering drawings, operational databases, planning models, customer contracts, enterprise KPIs, and human approval queues.

Most analytics demos test one tool at a time against clean, static tables. That hides the real problems that break enterprise systems: delayed measurements, out-of-order lab corrections, duplicate network messages, incomplete data at decision time, and conflicting KPI definitions.

PPC solves this by acting as an executable synthetic enterprise laboratory. It models a fictional `180,000 bbl/day` Gulf Coast refinery (`SITE-REF-A`, Pearland Refinery A), 13 storage tanks, 3 regional product terminals (`TERM-01` Houston Ship Channel, `TERM-02` Beaumont, and `TERM-03` Pasadena), and 12 commercial customers. Every system in PPC answers one central question. "An event occurred. What changed, what performance is at risk, why did it happen, what should PPC do, and what can PPC learn from the outcome?"

PPC connects five repositories so that reusable tools stay separate from company-specific data.

```mermaid
flowchart LR
    EPM["EPM (enterprise-performance-model)\nBusiness processes, KPIs, ontology"] --> PPC["PPC (pearland-petroleum-corporation)\nPrivate executable enterprise"]
    ICE["ICE (industrial-context-engineering)\nOT tag mapping, Sparkplug B, UNS"] --> PPC
    EDI["EDI (engineering-drawing-intelligence)\nEngineering drawings, DEXPI graph"] --> PPC
    ECE["ECE (enterprise-context-engineering)\nEvidence, dossiers, blind scoring"] --> PPC
    PPC -. "Read-only Unit 5A contract" .-> TAR["tar-twin-frozen-worklist-demo\nPublic Unit 5A turnaround twin"]
```

Each sibling repository owns one reusable discipline. `EPM` defines what downstream business processes and KPIs mean. `ICE` maps raw plant tags into standardized operational technology (OT) telemetry over MQTT Sparkplug B and an ISA-95 Unified Namespace (UNS). `EDI` turns structured engineering drawings (`DEXPI`) into a versioned equipment topology graph. `ECE` packages time-bounded evidence into decision dossiers and scores AI answers without leaking future or hidden facts. `PPC` is the private integration environment that runs all four against one coherent synthetic refinery. A separate public demo, `tar-twin-frozen-worklist-demo`, aligns read-only to PPC Refinery A Unit `5A` without receiving private PPC data.

## 2. How the system works end to end

PPC separates **hidden canonical truth** from the **observable enterprise**. A physical simulation kernel computes what actually happens inside the refinery minute by minute and stores canonical truth inside a restricted Cloudflare R2 bucket (`pearland-petroleum-hidden`). Operational databases, industrial sensors, integration pipelines, planning models, and AI agents never read that hidden bucket. They see only the delayed, noisy, permission-filtered records that real company systems produce.

```mermaid
flowchart TD
    L1["1. Canonical Refinery A Physics Kernel\n(1-min mass balance, dynamic FCC, aging; hidden truth in restricted R2)"]
    L2["2. Operational Source Systems and OT Plane\n(SQLite LIMS, Postgres CTRM, MySQL Logistics, OPC UA, Sparkplug B, ICE)"]
    L3["3. Engineering Topology and Reliable Integration\n(EDI CFG-0 graph, transactional outboxes, NATS JetStream, atomic inbox)"]
    L4["4. Governed Lakehouse and Knowledge Graph\n(Delta Lake on R2, DuckDB, Databricks parity, Git Turtle/SHACL, Neo4j)"]
    L5["5. Optimization and Probabilistic Intelligence\n(Pyomo + HiGHS Planning LP, IPOPT checks, PyMC hurricane loss model)"]
    L6["6. Decision Context, Policy Gate, and Agents\n(ECE dossiers, reader-as-of cutoffs, Postgres ACID approvals, LangGraph)"]
    L7["7. Workspace UI and Observability\n(React + Plotly + browser Relate WASM, opt-in Grafana, Superset, Langfuse)"]

    L1 --> L2
    L2 --> L3
    L3 --> L4
    L4 --> L5
    L4 --> L6
    L5 --> L6
    L6 --> L7
```

Data moves upward through seven layers, and every boundary enforces a clear contract.

1. The physics kernel advances tanks, process units, blending pools, and commercial commitments in one-minute steps, splitting any step exactly when a tank hits its minimum or maximum working limit.
2. Source systems materialize realistic, imperfect records from those transitions, including unit mismatches, sensor noise, deadbands, alarm bursts, and lab delays.
3. Transactional outboxes and NATS JetStream move IT events into an atomic PostgreSQL staging inbox so a crash or retry never double-counts a barrel. `ICE` harmonizes OT tags into canonical engineering units, and `EDI` governs the plant equipment graph.
4. `delta-rs` publishes Silver and Gold Delta Lake tables onto Cloudflare R2 with optimistic locking. DuckDB reads those tables directly, Databricks Free Edition verifies cross-engine KPI parity, and validated RDF graphs load into Neo4j Community.
5. Optimization and risk models turn governed data into decisions. A deliberately simplified linear program (`Pyomo + HiGHS` Planning LP) recommends operating setpoints, while a `PyMC` probabilistic model estimates storm capacity loss.
6. `ECE` enforces strict reader-as-of cutoffs so any agent or person sees only evidence published and delivered to their role before the decision timestamp. Any proposed operational action passes through a PostgreSQL ACID policy engine that blocks prohibited actions and requires human sign-off above numeric financial or volume thresholds.
7. Operators, planners, and auditors inspect telemetry, exposure graphs, scenario branches, and approval queues in a single FastAPI and React workspace (`apps/web/`) with an embedded browser graph engine (`@relate/relate-wasm`), backed by opt-in Grafana, Apache Superset, and Langfuse v3 profiles.

## 3. How we built PPC up, wave by wave

Rather than building every enterprise app at once, we built PPC in seven additive waves. Each wave closed its own automated tests and formal checks before the next wave began. Exact pull request numbers, ADRs, and SHA-256 digests live in [PPC-LOG-001](PPC-LOG-001_Program_Build_and_Decision_Log.md).

### Wave 1: Governance, contracts, and consistency guardrails

We started by locking the architecture rules and data contracts before writing simulator code. We defined 13 JSON Schemas and the numeric policy threshold table (`schemas/`), pinned the four upstream sibling repos with provisional adapters, and split Cloudflare R2 into a standard operational bucket (`pearland-petroleum-corp`) and a restricted hidden-truth bucket (`pearland-petroleum-hidden`).

To prevent documentation and code from drifting apart, we added three automated tools to `scripts/check.sh`. `check_package.py` verifies architecture links and requirements, `scripts/adr_graph.py` tracks decision lineage across Architecture Decision Records (ADRs), and `scripts/physical_graph.py` checks that units, tanks, streams, pumps, tags, and KPIs agree across YAML, code, and docs. We also wired a shared Relate graph memory (`scripts/memory.sh`) so every coding agent shares verified findings across sessions.

### Wave 2: First-principles Refinery A world kernel

Next we built the deterministic Refinery A physical and commercial kernel (`generators/equations.py` and `generators/world_kernel.py`). The flowsheet (`fixtures/golden/refinery_a_design_basis.yaml`) connects a `180,000 bbl/day` crude distillation complex (`CDU/VDU`), a `30,000 bbl/day` Fluid Catalytic Cracker (`Unit 4A`), a `40,000 bbl/day` Hydrocracker (`Unit 4B` with recycle compressor `K-201`), a `60,000 bbl/day` Diesel Hydrotreater (`Unit 5A`), a `18,000 bbl/day` FCC Naphtha Hydrotreater (`Unit 5B`), a `30,000 bbl/day` Catalytic Reformer (`Unit 5C`), a `36,000 bbl/day` Naphtha Hydrotreater (`Unit 5D`), an SMR and shared hydrogen/utilities header (`Unit 6`), and a `250 t/day` Sulfur Recovery Unit (`Unit 9`).

Product blending (`EQ-08`) computes nonlinear properties including Chevron vapor pressure, RT-70 octane, flash point, cloud point, and cetane, holding lots in `QUALITY_HOLD` until every specification passes. Checkpoints and forked scenario branches use semantic-keyed random streams so testing a child intervention never alters the parent timeline. An independent process benchmark (`PO-12a`) confirmed volumetric gain, hydrogen uptake, and yield envelopes against published refining references.

### Wave 3: Operational sources, reliable integration, and governed lakehouse

With a working physical plant, we built the enterprise information technology (IT) and OT systems around it. Separate source materializers write into SQLite (refinery operations and laboratory information management, LIMS), PostgreSQL (commodity trading and risk management, CTRM), MySQL (logistics), and OT telemetry (`OPC UA`, Sparkplug B, TimescaleDB). An atomic outbox, NATS JetStream, and Postgres staging inbox (`integration/outbox_inbox_service.py`) guarantee that crashing before acknowledgment or mid-Delta commit never duplicates a movement.

We published versioned Delta Lake tables onto Cloudflare R2, wired DuckDB read-only views and Neo4j RDF projections, and ran a live backup and restore drill across PostgreSQL WAL, MySQL binlogs, Litestream SQLite (`1.364 s` recovery point objective, RPO), and Neo4j (`72.096 s` restore, well under the 1-hour recovery time objective, RTO). We then ran a Dagster sync job copying persistent R2 Delta KPI tables into Databricks Free Edition and verified zero row-level KPI drift against DuckDB.

### Wave 4: Planning optimization, policy-gated agents, and browser workspace

Real refinery planners do not optimize with an exact copy of the plant. We built a deliberately reduced linear Planning LP (`intelligence/optimization/planning_lp.py`, using `Pyomo + HiGHS` with `IPOPT` nonlinear checks) that uses linear yield vectors and lagged assays. Comparing its recommendations against the nonlinear world kernel produces measurable calibration error for `UC-3` backcasting (`PO-12b`) and confirms that recommended schedules remain physically feasible.

On top of the governed data and LP engine, we built the FastAPI backend (`api/`) with Argon2id password hashing and role-based access control, a PostgreSQL ACID policy engine (`policy/`) enforcing `ADR-0056` approval tiers (`AUTO_EXECUTE`, Tier 1, Tier 2, `ESCALATE`, and `PROHIBITED -> DENIED`), LangGraph agent workflows (`automation/`, supporting recorded offline tests and live OpenRouter models), and the React, Plotly, and `@relate/relate-wasm` web workspace (`apps/web/`). The browser graph explorer receives only server-filtered graph packages so unauthorized edges never reach the browser.

### Wave 5: World model hardening (`WM-1`, `WM-2`, `WM-3`)

Slice 1 proved the end-to-end enterprise stack, and we then hardened the refinery simulator in three additive tiers while keeping every frozen Slice 1 file untouched.

| Hardening tier | What it added to PPC | Key verification evidence |
|---|---|---|
| `WM-1` (Realism skin and SIS) | Hidden per-tag sensor noise, bias, drift, valve stiction, velocity PID loops, Swinging Door Trending (SDT) historian compression, ISA-18.2 alarms, ASTM lab scatter, and an isolated IEC 61511 Safety Instrumented System (2oo3 voting) | Canonical kernel digests stay bit-identical with skin on or off (`PO-13`); 2oo3 SIS voting proved in Z3 and Quint (`PO-14`); Sparkplug/OPC UA sequence invariants proved (`PO-15`) |
| `WM-2` (Dynamic FCC DAE) | Dynamic differential-algebraic equation (DAE) FCC riser, stripper, regenerator, and fractionator model (`CasADi + SUNDIALS IDAS`) with elemental stoichiometry guard | Tolerance-refinement Method of Manufactured Solutions (`PO-16`), Jacobian index-1 singular value decomposition across 243+ grid points (`PO-17`), `dReal4` nonlinear bounds (`PO-18`), and statistical validation against public MIT `CEP-FCC-Benchmark` |
| `WM-3` (Plantwide aging and real assays) | Ebert-Panchal crude preheat fouling, hydrotreater and HCU catalyst weighted average bed temperature (WABT) aging, FCC catalyst metals decay, tabulated Peng-Robinson thermodynamics (`C8`), and pinned `OBSERVED` Equinor crude assays (`C7`) | Quint Apalache `PO-19` crude-switch liveness (80 reachable states), `<= 8.33e-15` element closure on hold-out Southern Green Canyon switch, and `3 / 10` (`30.0%`) owner blind Turing test (`ADR-0078`) |

### Wave 6: Hurricane Harvey Scenario C, blind evaluation, and opt-in observability

We ingested seven real `OBSERVED` August 2017 Hurricane Harvey NOAA/NHC advisories and EIA Gulf Coast refinery utilization datasets into Cloudflare R2, and paired them with a pinned-seed `PyMC` probabilistic model mapping rainfall flooding, wind, and storm surge to fictional Refinery A capacity loss, terminal inventory, customer OTIF (on-time in-full delivery), and Margin-at-Risk.

We also built the blind `PPC-016` agent evaluation harness (`evaluations/wp7b_blind_ece_eval.py`) using 256-bit salted hidden scoring tokens and value-based leak scanning across Parquet, JSON, CSV, and Delta logs, and added opt-in local Docker Compose profiles (`infra/docker-compose.wp7c.yml`) for Grafana OSS, Apache Superset (`UC-4` DuckDB scorecards), and ClickHouse Langfuse v3 with OTLP trace redaction. Keeping those profiles opt-in preserves the default Slice 1 local memory cap (`<= 8,192 MiB`) at zero extra cloud cost.

### Wave 7: Approved sibling contracts, live runtime interoperability, and Unit 5A turnaround alignment

Three of the four upstream sibling repositories (`EDI`, `ECE`, and `ICE`) published approved contract releases, and PPC adopted all three (`structured-dexpi-v1.0.0`, `ece-contracts-v1.0.0`, and `ice-contracts-v1.2.0` mapping all `22 / 22` Refinery A OT tags across 13 UNECE units).

In PR `#96`, we went beyond JSON Schema validation and added a private live runtime interoperability harness (`evaluations/wp7a_sibling_runtime_interop.py`). It extracts pinned sibling commits read-only via `git archive`, scans the exact bytes leaving PPC for hidden markers (raw bytes plus decoded JSON strings and keys), and runs all three real sibling runtimes. `ICE` runs over a live Mosquitto MQTT broker across all 22 tags (verifying broker-fired Last Will and Testament `NDEATH` on abrupt disconnect, reconnect `bdSeq` increment, and 22 retained ISA-95 UNS topics). `ECE` runs its CLI evaluator across five Scenario B and Scenario C cutoffs. `EDI` runs its M2 controlled publication ledger with role separation, bitemporal queries, and audited rollback on `CFG-0`. All 10 negative mutations failed closed with zero observable leaks.

In parallel, `ADR-0079` aligned the public `tar-twin-frozen-worklist-demo` (`TAR-5A-2028`) read-only to PPC Refinery A Unit `5A` Diesel Hydrotreater (`60,000` barrels per stream day, `WM-3` WABT aging approaching `385 C` end-of-run, and a `$1,979,059/day` Pyomo LP ULSD-cap outage proxy) with automated CI checks preventing tag collisions or private-data leaks.

## 4. Three end-to-end stories that show PPC in action

When presenting PPC to someone new, walking through the three golden scenarios makes the architecture concrete. Every scenario ties physical plant behavior to commercial exposure, governed data cutoffs, and human-approved action.

### Scenario A: Hydrocracker compressor derate (`UC-1` and `UC-3`)

At `08:10 UTC`, Unit `4B` Hydrocracker recycle compressor `K-201` suffers a speed restriction that caps feed at `30,000 bbl/day` against the `36,000 bbl/day` plan (`6,000 bbl/day` shortfall). OT publishes the telemetry tag through `ICE`, `EDI` topology links `K-201` to Unit `4B` and downstream ULSD blending, and Neo4j identifies potentially exposed customer contracts.

The Planning LP recommends a feasible operating adjustment, and an infeasible `30,001 bbl/day` command is rejected. A planner compares baseline and intervention branches in `apps/web/`, and the policy gate blocks execution without proper role approval. Afterward, `UC-3` backcasting compares the original LP plan, a recalibrated LP plan, and actual world outcomes so PPC separates model-calibration error from execution variance.

### Scenario B: Crude-quality rejection and delayed lab correction (`UC-2`)

On `2026-06-15`, a `500 bbl` synthetic test crude lot (`LOT-44`) arrives in segregated holding tank `TK-101H` (`S2-M1`). A failed lab assay (`S2-P1`, delivered at `09:30`) places the lot in `QUALITY_HOLD`, and analytical release `S2-L1` (`09:50`) reports `0.0 days` of `Inventory Days of Cover` from that lot. At `10:00`, the planner records decision dossier `S2-D1`.

Three hours later, a corrected passing lab assay (`S2-P2`, delivered at `13:00`) releases the lot, and restated release `S2-L2` (`13:15`) updates `Inventory Days of Cover`. This scenario proves two enterprise invariants at once. A duplicate `S2-M1` ticket never adds a second `500 bbl`, and replaying the `10:00` decision `S2-D1` later still sees only `S2-P1` and `S2-L1` with zero leakage of the `13:00` correction.

### Scenario C: Hurricane Harvey Gulf Coast disruption (`UC-5` and `UC-4`)

Using real `OBSERVED` August 2017 NOAA/NHC Hurricane Harvey advisories and EIA PADD 3 refinery data, PPC steps across three cutoffs (`2017-08-24`, `2017-08-26`, and `2017-08-31`). The `PyMC` disruption model translates storm wind, rainfall flooding, and surge into Refinery A curtailment (`66,600 bbl/day` `Unplanned Capacity Loss` in the median flood realization and `75,000 bbl/day` at severe flood minimum turndown).

PPC propagates that curtailment into ULSD tank draws, terminal rack holds (`TERM-03`), customer OTIF drops, and Margin-at-Risk, then evaluates `UC-4` economic mode swings in the workspace UI. Blind `ECE` evaluation scores answering claims at each cutoff against salted hidden keys and confirms `1.0` claim provenance with zero temporal or hidden-truth leaks.

## 5. How we know the system is trustworthy

PPC does not rely on visual inspection or one-off demos to claim correctness. Four separate assurance layers run continuously, with full mathematical detail in [PPC-REVIEW-008](../independent-review/PPC-REVIEW-008_Refinery_A_World_Model_Compendium.html) and [PPC-REVIEW-004](../independent-review/PPC-REVIEW-004_Proof_Obligation_and_Validation_Register.md).

| Assurance layer | Tooling in PPC | What it proves |
|---|---|---|
| Discrete state and protocol safety | Quint (Apalache bounded model checker) | Crash-safe retry idempotency (`PO-03`), reader-as-of non-interference (`PO-08`), branch isolation (`PO-09`), exact-payload action approval (`PO-10`), SIS trips (`PO-14`), Sparkplug sessions (`PO-15`), crude switches (`PO-19`) |
| Exact algebraic conservation | Python, `z3-solver`, Hypothesis, `dReal4` | Zero intermediate tank overflows (`PO-01`), mass and element closure (`PO-02`), no double-allocated hydrogen (`PO-04`), monotonic compressor bounds (`PO-05`), blend validity (`PO-07`), nonlinear Arrhenius and flash bounds (`PO-18`) |
| Numerical convergence and cross-engine parity | Time-step refinement, manufactured-solution checks, singular value decomposition, DuckDB vs Databricks | Stable integration across `60 s / 10 s / 1 s` steps and daylight saving time transitions (`PO-11`), DAE index-1 conditioning (`PO-16`, `PO-17`), zero DuckDB vs Databricks KPI drift |
| Empirical realism and anti-leak governance | Published benchmarks, MIT `CEP-FCC-Benchmark`, blind Turing test, value-based leak scan | Realistic yields (`PO-12a`), non-zero LP calibration attribution (`PO-12b`), realistic FCC spectra and `30.0%` blind Turing score (`ADR-0078`), HTTP `403` isolation and zero value leaks between hidden and observable buckets |

Every active proof obligation (`PO-01` through `PO-19`, including `PO-12a` and `PO-12b`) is owner-accepted or accepted with conditions (`20 / 21`, with only the non-triggered fast-surrogate obligation `PO-20` remaining `planned`). All six `PPC-VERIFY-001` qualification families pass in `evaluations/r6_qualification.py`.

## 6. Where PPC stands today and what comes next

Today, PPC passes every local and CI verification gate across `UC-1` through `UC-6` and holds `QUALIFIED_PROVISIONAL` status. Three of four upstream sibling contracts (`EDI`, `ECE`, `ICE`) are approved and live-verified at runtime.

One external milestone remains before PPC lifts from `QUALIFIED_PROVISIONAL` to full `QUALIFIED`. That milestone is completing and publishing the owner-built generalized downstream business-process ontology (`ds-business-process/1.0`) in `enterprise-performance-model` (`EPM`). Once `EPM` releases that ontology, `WP-7A` will adopt it in `semantic/adapters/epm.adapter.json`, run full `PPC-017` process-conformance checks, and execute `WP-7D` (`PR-7.7`) to produce the final `R6` qualification report (`PPC-REVIEW-009`).

Independent future tracks that can proceed either before or after `R6` include expanding the unstructured `PPC-018` enterprise evidence corpus and browser search, adding Playwright browser E2E tests for `apps/web/`, running a multi-reviewer human `E7` blind panel over a private historian archive when available, enabling optional `WP-7C` staged enterprise apps (`OpenMetadata`, `Twenty CRM`, `ERPNext`), and starting post-`R6` higher-fidelity physics or `Refinery B` multi-refinery expansion.

## 7. Deck outline and standing update rule

When building the newcomer presentation deck from this guide, each section maps cleanly to a slide group.

| Slide group | Source section | Core takeaway for the audience |
|---|---|---|
| Slides 1 to 2: The problem and five-repo design | Section 1 | Why enterprises need an executable synthetic laboratory and how `EPM`, `ICE`, `EDI`, `ECE`, and `PPC` divide responsibility |
| Slides 3 to 4: Seven-layer architecture and hidden-truth wall | Section 2 | How data flows from physics to UI while keeping canonical truth isolated from operational pipelines and AI agents |
| Slides 5 to 6: How we built PPC up in seven waves | Section 3 | Progressive construction from contracts and physics to lakehouse, optimization, hardened world model, and live sibling runtimes |
| Slides 7 to 8: Three worked enterprise scenarios | Section 4 | Concrete walkthroughs of Scenario A (derate + backcasting), Scenario B (delayed lab correction), and Scenario C (Hurricane Harvey) |
| Slide 9: Why you can trust the numbers | Section 5 | Four formal and empirical assurance layers, 6 of 6 verification families passing, and zero-leak proof |
| Slide 10: Current status and road to full qualification | Section 6 | Everything working today (`QUALIFIED_PROVISIONAL`), how `EPM` (`ds-business-process/1.0`) completes `R6`, and what comes next |

Whenever a pull request adds a new system layer, capability, scenario, sibling integration, or milestone, update the relevant wave or status section in this guide alongside [PPC-LOG-001](PPC-LOG-001_Program_Build_and_Decision_Log.md). Small bug-fix or refactor pull requests that do not change how the system works do not need to edit this guide.
