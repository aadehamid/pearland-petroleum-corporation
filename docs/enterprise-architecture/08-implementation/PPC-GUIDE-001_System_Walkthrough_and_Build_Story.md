# PPC-GUIDE-001: System walkthrough and build story

| Control | Value |
|---|---|
| Artifact ID | `PPC-GUIDE-001` |
| Status | `LIVING` (updated whenever a pull request adds a system layer, capability, scenario, sibling integration, or milestone) |
| Audience | Newcomers, executives, and engineers who want to understand how Pearland Petroleum Corporation works and how it was built |
| Purpose | Plain-language architecture walkthrough, governing equation guide, verification summary, and deck source document |
| Authoritative companions | [PPC-LOG-001](PPC-LOG-001_Program_Build_and_Decision_Log.md) (PR, ADR, and SHA-256 ledger), [PPC-REVIEW-002](../independent-review/PPC-REVIEW-002_Governing_Refinery_Equations_and_Balances.md) (equation derivations), [PPC-REVIEW-004](../independent-review/PPC-REVIEW-004_Proof_Obligation_and_Validation_Register.md) (proof register), [PPC-REVIEW-008](../independent-review/PPC-REVIEW-008_Refinery_A_World_Model_Compendium.html) (world model compendium), [PPC-PLAN-001](PPC-PLAN-001_Implementation_Work_Packages_and_Readiness.md) (work packages), [GLOSSARY.md](../../../GLOSSARY.md) |

Pearland Petroleum Corporation (PPC) is a fictional North American downstream oil and gas company. Every internal refinery capacity, tank, terminal, customer, and scenario impact in this guide is synthetic (`SYNTHETIC`), derived (`DERIVED`), estimated (`ESTIMATED`), or a scenario assumption (`SCENARIO_ASSUMPTION`). Only pinned public datasets from agencies such as NOAA, EIA, EPA, PHMSA, and Equinor are observed facts (`OBSERVED`).

## 1. Why PPC exists

A single event in a real oil refinery does not stay inside one spreadsheet or one database. A compressor slowdown, a failed lab sample, or a Gulf Coast hurricane moves through physical equipment, plant sensors, engineering drawings, operational databases, planning models, customer contracts, enterprise KPIs, and human approval queues.

Most analytics demos test one tool at a time against clean, static tables. That hides the real problems that break enterprise systems: delayed measurements, out-of-order lab corrections, duplicate network messages, incomplete data at decision time, and conflicting KPI definitions.

PPC solves this as an executable synthetic enterprise laboratory. It models a fictional `180,000 bbl/day` Gulf Coast refinery (`SITE-REF-A`, Pearland Refinery A), 13 storage tanks, 3 regional product terminals (`TERM-01` Houston Ship Channel, `TERM-02` Beaumont, and `TERM-03` Pasadena), and 12 commercial customers. Every system in PPC answers one central question from `README.md`. "An event occurred. What changed, what performance is at risk, why, what should PPC do, and what can PPC learn from the outcome?"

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

We built PPC in seven additive waves. Each wave closed its own automated tests and formal checks before the next wave began. Exact pull request numbers, ADRs, and SHA-256 digests live in [PPC-LOG-001](PPC-LOG-001_Program_Build_and_Decision_Log.md).

### Wave 1: Governance, contracts, and consistency guardrails

We started by locking the architecture rules and data contracts before writing simulator code. We defined 13 JSON Schemas and the numeric policy threshold table (`schemas/`), pinned the four upstream sibling repos with provisional adapters, and split Cloudflare R2 into a standard operational bucket (`pearland-petroleum-corp`) and a restricted hidden-truth bucket (`pearland-petroleum-hidden`).

To prevent documentation and code from drifting apart, we added three automated tools to `scripts/check.sh`. `check_package.py` verifies architecture links and requirements, `scripts/adr_graph.py` tracks decision lineage across Architecture Decision Records (ADRs), and `scripts/physical_graph.py` checks that units, tanks, streams, pumps, tags, and KPIs agree across YAML, code, and docs. We also wired a shared Relate graph memory (`scripts/memory.sh`) so every coding agent shares verified findings across sessions.

### Wave 2: First-principles Refinery A world kernel

Next we built the deterministic Refinery A physical and commercial kernel (`generators/equations.py` and `generators/world_kernel.py`). The flowsheet (`fixtures/golden/refinery_a_design_basis.yaml`) centers on a crude distillation complex (`CDU/VDU`, `180,000 bbl/day` nominal charge and `190,000 bbl/day` maximum capacity) feeding a `30,000 bbl/day` Fluid Catalytic Cracker (`Unit 4A`) and a `40,000 bbl/day` Hydrocracker (`Unit 4B` with recycle compressor `K-201`). Supporting conversion and treating units include a `60,000 bbl/day` Diesel Hydrotreater (`Unit 5A`), an `18,000 bbl/day` FCC Naphtha Selective HDS (`Unit 5B`), a `30,000 bbl/day` Catalytic Reformer (`Unit 5C`), a `36,000 bbl/day` Naphtha Hydrotreater (`Unit 5D`), a Steam Methane Reformer (SMR) and shared hydrogen header (`Unit 6`), and a `250 t/day` Sulfur Recovery Unit (`Unit 9`).

Product blending (`EQ-08`) computes nonlinear properties including Chevron vapor pressure, RT-70 octane, flash point, cloud point, and cetane, holding lots in `QUALITY_HOLD` until every specification passes. Checkpoints and forked scenario branches use semantic-keyed random streams so testing a child intervention never alters the parent timeline. An independent process benchmark (`PO-12a`) confirmed volumetric gain, hydrogen uptake, and yield envelopes against published refining references.

### Wave 3: Operational sources, reliable integration, and governed lakehouse

With a working physical plant, we built the enterprise information technology (IT) and OT systems around it. Separate source materializers write into SQLite (refinery operations and laboratory information management, LIMS), PostgreSQL (commodity trading and risk management, CTRM), MySQL (logistics), and OT telemetry (`OPC UA`, Sparkplug B, TimescaleDB). An atomic outbox, NATS JetStream, and Postgres staging inbox (`integration/outbox_inbox_service.py`) guarantee that crashing before acknowledgment or mid-Delta commit never duplicates a movement.

We published versioned Delta Lake tables onto Cloudflare R2, wired DuckDB read-only views and Neo4j RDF projections, and ran a live backup and restore drill across PostgreSQL WAL, MySQL binlogs, Litestream SQLite (`1.364 s` recovery point objective, RPO), and Neo4j (`37.959 s` dump load inside a `72.096 s` full drill, well under the 1-hour recovery time objective, RTO). We then ran a Dagster sync job copying persistent R2 Delta KPI tables into Databricks Free Edition and verified zero row-level KPI drift against DuckDB.

### Wave 4: Planning optimization, policy-gated agents, and browser workspace

Real refinery planners do not optimize with an exact copy of the plant. We built a deliberately reduced linear Planning LP (`intelligence/optimization/planning_lp.py`, using `Pyomo + HiGHS` with `IPOPT` nonlinear checks) that uses linear yield vectors and lagged assays. Comparing its recommendations against the nonlinear world kernel produces measurable calibration error for `UC-3` backcasting (`PO-12b`) and confirms that recommended schedules remain physically feasible.

On top of the governed data and LP engine, we built the FastAPI backend (`api/`) with Argon2id password hashing and role-based access control, a PostgreSQL ACID policy engine (`policy/`) enforcing `ADR-0056` approval tiers (`AUTO_EXECUTE`, Tier 1, Tier 2, `ESCALATE`, and `PROHIBITED -> DENIED`), LangGraph agent workflows (`automation/`, supporting recorded offline tests and live OpenRouter models), and the React, Plotly, and `@relate/relate-wasm` web workspace (`apps/web/`). The browser graph explorer receives only server-filtered graph packages so unauthorized edges never reach the browser.

### Wave 5: World model hardening (`WM-1`, `WM-2`, `WM-3`)

Slice 1 proved the end-to-end enterprise stack, and we then hardened the refinery simulator in three additive tiers while keeping every frozen Slice 1 file untouched.

| Hardening tier | What it added to PPC | Key verification evidence |
|---|---|---|
| `WM-1` (Realism skin and SIS) | Hidden per-tag sensor noise, bias, random-walk drift, valve stiction, velocity PID loops, Swinging Door Trending (SDT) historian compression, ISA-18.2 alarms, ASTM lab scatter, and an isolated IEC 61511 Safety Instrumented System (2oo3 voting) | Canonical kernel digests stay bit-identical with skin on or off (`PO-13`); 2oo3 SIS voting proved in Z3 and Quint (`PO-14`); Sparkplug/OPC UA sequence invariants proved (`PO-15`) |
| `WM-2` (Dynamic FCC DAE) | Dynamic differential-algebraic equation (DAE) FCC riser, stripper, regenerator, and fractionator model (`CasADi + SUNDIALS IDAS`, 10 differential states and 8 algebraic variables) with exact rational elemental stoichiometry guard | Tolerance-refinement Method of Manufactured Solutions (`PO-16`), Jacobian index-1 singular value decomposition across 243 grid points plus 481 trajectory samples (`PO-17`), `dReal4` nonlinear bounds (`PO-18`), and statistical validation against public MIT `CEP-FCC-Benchmark` |
| `WM-3` (Plantwide aging and real assays) | Ebert-Panchal crude preheat fouling, hydrotreater and HCU catalyst weighted average bed temperature (WABT) aging, FCC equilibrium catalyst (ECAT) metals decay, tabulated Peng-Robinson thermodynamics (`C8`), and pinned `OBSERVED` Equinor crude assays (`C7`) | Quint Apalache `PO-19` crude-switch liveness (80 reachable states), `<= 8.33e-15` C/H/S/N/O closure on hold-out Southern Green Canyon switch, and `3 / 10` (`30.0%`) owner blind Turing test (`ADR-0078`) |

### Wave 6: Hurricane Harvey Scenario C, blind evaluation, and opt-in observability

We ingested seven real `OBSERVED` August 2017 Hurricane Harvey public sources (three NOAA/NHC advisories, NHC best-track, NCEI Houston Hobby daily weather, and two EIA Gulf Coast refinery series) into Cloudflare R2. We paired them with a pinned-seed `PyMC` probabilistic model mapping rainfall flooding, wind, and storm surge to fictional Refinery A capacity loss, terminal inventory, customer OTIF (on-time in-full delivery), and Margin-at-Risk.

We also built the blind `PPC-016` agent evaluation harness (`evaluations/wp7b_blind_ece_eval.py`) using 256-bit salted hidden scoring tokens and value-based leak scanning across Parquet, JSON, CSV, and Delta logs, and added opt-in local Docker Compose profiles (`infra/docker-compose.wp7c.yml`) for Grafana OSS, Apache Superset (`UC-4` DuckDB scorecards), and ClickHouse Langfuse v3 with OTLP trace redaction. Keeping those profiles opt-in preserves the default Slice 1 local memory cap (`<= 8,192 MiB`) at zero extra cloud cost.

### Wave 7: Approved sibling contracts, live runtime interoperability, and Unit 5A turnaround alignment

Three of the four upstream sibling repositories (`EDI`, `ECE`, and `ICE`) published approved contract releases, and PPC adopted all three (`structured-dexpi-v1.0.0`, `ece-contracts-v1.0.0`, and `ice-contracts-v1.2.0` mapping all `22 / 22` Refinery A OT tags across 13 UNECE units).

In PR `#96`, we went beyond JSON Schema validation and added a private live runtime interoperability harness (`evaluations/wp7a_sibling_runtime_interop.py`). It extracts pinned sibling commits read-only via `git archive`, scans the exact bytes leaving PPC for hidden markers (raw bytes plus decoded JSON strings and keys), and runs all three real sibling runtimes. `ICE` runs over a live Mosquitto MQTT broker across all 22 tags (verifying broker-fired Last Will and Testament `NDEATH` on abrupt disconnect, reconnect `bdSeq` increment, and 22 retained ISA-95 UNS topics). `ECE` runs its CLI evaluator across five Scenario B and Scenario C cutoffs. `EDI` runs its M2 controlled publication ledger with role separation, bitemporal queries, and audited rollback on `CFG-0`. All 10 negative mutations failed closed with zero observable leaks.

In parallel, `ADR-0079` aligned the public `tar-twin-frozen-worklist-demo` (`TAR-5A-2028`) read-only to PPC Refinery A Unit `5A` Diesel Hydrotreater (`60,000` barrels per stream day, `WM-3` WABT aging approaching `385 C` end-of-run, and a `$1,979,059/day` Pyomo LP ULSD-cap outage proxy) with automated CI checks preventing tag collisions or private-data leaks.

We also built and published PPC's 12-month `PPC-018` native unstructured enterprise evidence corpus (`generators/ppc018_world_alignment.py`, `generators/ppc018_corpus_catalog.py`, `generators/ppc018_kimi_author.py`, `generators/ppc018_native_renderers.py`, and `evaluations/ppc018_corpus_validator.py`). The corpus spans 12 monthly operating cycles (`2025-07` through `2026-06`), Scenarios A, B, and C, and Unit `5A` turnaround readiness across 44 cutoff-isolated batches. Kimi 3.1 Pro (`kimi-code/k3.1-pro`, `138` live calls, `0` cache hits) authored all `384` role-voiced narratives using only as-of facts for each batch.

Deterministic Python renderers converted each narrative and its structured facts into byte-reproducible workplace files: `PDF`, `PPTX`, `DOCX`, `XLSX` (`480` engineering comparison formulas plus `3` homogeneous entity summary formulas), RFC 5322 `EML`, WebVTT `.vtt` transcripts, chat `.json`, `18` offline self-contained Plotly HTML snapshots embedding `plotly.js`, `.md`, `.csv`, `.txt`, and `.json`. The validator round-trip parsed all `384 / 384` binaries, checked world-model anchors, narrative numeric grounding, and post-cutoff non-leakage, validated `ece-contracts-v1.0.0` schemas across `384` `ArtifactManifest`, `384` `EvidenceItem`, `26` pre-cutoff `observable_as_of` `DecisionDossier`, `26` `hidden_canonical` `DecisionDossier`, and `DatasetManifest` records, replayed `INFO-001` visibility over the 7 corpus publication bindings, and caught `6 / 6` planted-defect probes.

All `384` observable native artifacts (with stale prefix objects pruned so the bucket holds exactly `384` corpus files) and `6` leak-scanned observable manifests live in Cloudflare R2 (`pearland-petroleum-corp`) ready for `ECE` ingestion, parsing, and retrieval. Hidden canonical rationales, contradiction keys, and blind Q&A keys are generated only at runtime (never committed in Git) and stored in `pearland-petroleum-hidden`, where standard R2 credentials receive HTTP `403` proving the credential boundary (`fixtures/golden/ppc018_unstructured_corpus_evidence.json`).

## 4. Governing equations across physics, optimization, risk, and governance

Every quantitative number in PPC traces to an explicit governing equation, physical balance, or versioned scenario input. Conservation balances execute strictly on SI mass (`kg` or metric tonnes `t`). Barrels of streams with different densities are never summed as conserved mass.

### 4.1 Refinery A physical kernel (`EQ-01` through `EQ-08`)

The Slice 1 refinery equations live in `generators/equations.py` and are specified in [PPC-REVIEW-002](../independent-review/PPC-REVIEW-002_Governing_Refinery_Equations_and_Balances.md).

**`EQ-01` Density and API gravity conversion (API MPMS Chapter 11.1).** Every volume converts to mass through an explicit reference density at `60 F` (`rho_w,60F = 999.016 kg/m^3`, `c_bbl = 0.158987294928 m^3/bbl`). Missing density raises `INSUFFICIENT_INPUT`.

$$\text{SG}_{60/60} = \frac{141.5}{\text{API} + 131.5}, \qquad \rho_{\text{ref}} = \text{SG}_{60/60}\cdot\rho_{w,60^\circ\text{F}}, \qquad m = V_{\text{std}}\cdot c_{\text{bbl}}\cdot\rho_{\text{ref}}$$

**`EQ-02` Control-volume mass conservation and exact intra-step bound split.** Tank mass must remain inside working limits at every instant inside a 1-minute step, not only at the end of the step. End-of-step clipping is forbidden. When net flow $\dot{M}_{\text{net}} = \dot{m}_{\text{in}} - \dot{m}_{\text{out}} - \dot{m}_{\text{loss}}$ would cross a bound inside $(t_0, t_1)$, the kernel splits the step analytically at $t^*$ and applies `throttle`, `divert`, or `block` over $[t^*, t_1)$.

$$M_k(t_1) = M_k(t_0) + \int_{t_0}^{t_1}\!\left(\sum_{i \in \text{in}(k)} \dot{m}_i - \sum_{j \in \text{out}(k)} \dot{m}_j - \dot{m}_{\text{loss},k}\right)dt, \qquad M_{k,\min} \le M_k(t) \le M_{k,\max}\;\;\forall t \in [t_0, t_1]$$

$$t^* = t_0 + \frac{M_{\text{bound}} - M_k(t_0)}{\dot{M}_{\text{net}}}, \qquad |r_M| \le 10^{-9}\cdot\max(1\text{ kg},\, M_{\text{thru}})$$

**`EQ-03` Pipe transfer hydraulics and pump head curves.** Six transfer headers check Darcy-Weisbach friction loss against centrifugal pump head with ANSI/HI 9.6.7 viscous derating $C_H(\mu) \in (0, 1]$. Friction factor $f$ uses $64/\text{Re}$ for laminar flow ($\text{Re} \le 2100$), Churchill (1977) across transition ($2100 < \text{Re} < 4000$), and Colebrook-White for turbulent flow ($\text{Re} \ge 4000$).

$$h_f = \left(f\frac{L}{D} + \sum K_{\text{fit}}\right)\frac{v^2}{2g}, \qquad H_{\text{pump}}(Q, N, \mu) = C_H(\mu)\left[\left(\frac{N}{N_0}\right)^2 H_0 - c_p Q^2\right] \ge \Delta z + \frac{P_{\text{dest}} - P_{\text{src}}}{\rho g} + h_f(Q)$$

**`EQ-04` Crude assay characterization and CDU/VDU 7-cut separation.** True Boiling Point (TBP) curves partition each crude into 7 cuts (`LPG`, `LSR`, `HEAVY_NAPHTHA`, `KEROSENE`, `AGO`, `VGO`, `VACUUM_RESIDUE`), converting cut volumes to mass basis through each cut's specific gravity $F_c^{\text{TBP,mass}}$. Explicit column loss (`0.2 wt%` nominal), zero-sum adjacent fractionation overlap ($\sum_j \delta_{c,\text{overlap},j} = 0$), Watson characterization factor $K_w$ ($T_b$ in Rankine), and exact donor-cut sulfur transport keep mass and sulfur balanced identically.

$$K_w = \frac{T_b^{1/3}}{\text{SG}_{60/60}}, \qquad y_{c,j} = (1 - y_{c,\text{loss}})\left[F_c^{\text{TBP,mass}}(T_j^{\text{cut}}) - F_c^{\text{TBP,mass}}(T_{j-1}^{\text{cut}})\right] + \delta_{c,\text{overlap},j}, \qquad \sum_{j=1}^{7} y_{c,j} + y_{c,\text{loss}} = 1$$

**`EQ-05` Hydrocracker polytropic compressor, quench, $P_{\text{H2}}$, and lumped conversion.** In the governing specification (`PPC-REVIEW-002`), GPSA Section 13 real-gas polytropic head bounds driver-limited recycle gas flow $\dot{m}_{\text{rec,max}}$ and an Arrhenius-LHSV expression governs conversion $\xi$. In `generators/equations.py`, `hcu_polytropic_head_j_kg` implements the polytropic head equation directly, while `hcu_evaluate` parameterizes the `K-201` derate through `compressor_circ_fraction` and accepts `conversion_xi` as a bounded input (default `0.90`). Converting volumetric minimum $\text{H}_2$-to-oil ratio $R_{\min,\text{vol}}$ (`4,000 SCF/bbl` nominal) into mass-per-mass $R_{\min,\text{mass}}$ puts every feed cap on the same SI mass-rate basis (`kg/s` or `t/day`).

$$\frac{n}{n-1} = \left(\frac{k}{k-1}\right)\eta_p, \qquad H_p = \frac{Z_{\text{avg}} R T_1}{MW_{\text{gas}}}\left(\frac{n}{n-1}\right)\!\left[\left(\frac{P_2}{P_1}\right)^{\frac{n-1}{n}} - 1\right], \qquad \dot{m}_{\text{rec,max}} = \frac{\eta_p \eta_m W_{\text{driver,max}}}{H_p}$$

$$R_{\min,\text{mass}} = \frac{R_{\min,\text{vol}}\cdot(M_{\text{H2}} / V_{m,\text{std}})\cdot 0.45359237}{\rho_{\text{feed}}\cdot c_{\text{bbl}}}, \qquad \dot{m}_{\text{HCU,feed}}^{\max} = \min\!\left(\dot{m}_{\text{mech,max}},\; \frac{w_{\text{H2,rec}}\dot{m}_{\text{rec,max}}}{R_{\min,\text{mass}}},\; \dot{m}_{\text{HCU,quench}}^{\max},\; \frac{\dot{m}_{\text{H2,alloc}}}{c_{\text{H2,net}}(\xi)},\; \dot{m}_{\text{feed,avail}},\; \dot{m}_{\text{downstream,cap}}\right)$$

$$\xi_{\text{spec}} = 1 - \exp\!\left(-\frac{k_0 \exp(-E_a / R T_{\text{rxr}})\,P_{\text{H2}}^{\alpha}}{\text{LHSV}}\right), \qquad c_{\text{H2,net}}(\xi) = 0.020\cdot\frac{\xi}{0.90} + c_{\text{H2,purge+diss}}$$

**`EQ-06` FCC 4-lump conservative kinetics and heat balance (Lee et al. 1989).** Feed Conradson Carbon Residue (CCR) enters the initial coke lump so the four lump mass fractions (`A` unconverted gas oil, `B` gasoline, `C` gas, `D` coke) sum to `1` at $\tau = 0$. With catalyst decay $\phi(\tau) = \exp(-\alpha_d \tau)$, summing the four derivatives gives $\frac{d}{d\tau}(y_A + y_B + y_C + y_D) = 0$ identically.

$$y_D(0) = f_{\text{add}}\,w_{\text{CCR}}, \qquad y_A(0) = 1 - y_D(0), \qquad y_B(0) = y_C(0) = 0$$

$$\frac{dy_A}{d\tau} = -\phi(k_1 + k_3 + k_4)y_A^2, \qquad \frac{dy_B}{d\tau} = \phi(k_1 y_A^2 - k_2 y_B), \qquad \frac{dy_C}{d\tau} = \phi(k_3 y_A^2 + \beta_{BC} k_2 y_B), \qquad \frac{dy_D}{d\tau} = \phi(k_4 y_A^2 + (1 - \beta_{BC})k_2 y_B)$$

Macroscopic reactor-regenerator heat balance enforces coke combustion heat release ($\Delta h_{\text{comb}} = 34{,}500\text{ kJ/kg}$) against catalyst circulation enthalpy ($C_{p,\text{cat}} = 1.15\text{ kJ/(kg}\cdot\text{K)}$) and an air-blower ceiling of `7.0 wt%` coke at `30,000 bbl/day` feed.

$$\dot{m}_{\text{coke}}\,\Delta h_{\text{comb}} \ge \dot{m}_{\text{cat}}\,C_{p,\text{cat}}\,(T_{\text{regen}} - T_{\text{rxr}}), \qquad \dot{m}_{\text{coke}} = \dot{m}_{\text{feed}}\,y_D(1) \le 0.070\,\dot{m}_{\text{FCC,max}}$$

**`EQ-07` Shared plant hydrogen header and bounded interfaces.** All hydrogen producers and consumers share one header balance (`170.00 t/day` normal net supply, `120.00 t/day` during SMR turndown) so no two units can claim the same tonne of hydrogen. DHT hydrogen uptake scales linearly with straight-run distillate and FCC LCO mass fractions ($w_{\text{LCO}} \le 0.20$).

$$\dot{m}_{\text{H2,DHT}} + \dot{m}_{\text{H2,HCU}} \le \max\!\left(0,\; \dot{m}_{\text{SMR}} + \dot{m}_{\text{Ref}} - \dot{m}_{\text{NHT}} - \dot{m}_{\text{FDS}} - \dot{m}_{\text{loss}}\right), \qquad c_{\text{H2,DHT}} = 0.0045\,w_{\text{SR}} + 0.0160\,w_{\text{LCO}}$$

**`EQ-08` Nonlinear product blending and unrounded fuel release gates.** Linear averages fail on refinery blending. Adding `4 vol%` butane to `6.80 psi` summer base gasoline gives `8.61 psi` linearly (falsely looking legal) but `9.25 psi` under Chevron RVP (failing the `9.00 psi` cap). PPC computes exact mass sulfur and ideal density alongside nonlinear Chevron RVP, Ethyl RT-70 RON/MON (locked constants $a_1 = 0.03324$, $a_2 = 0.00085$, $b_1 = 0.04285$, $b_2 = 0.00066$, $b_3 = -0.00632$), Wickey-Chittenden flash point ($T_{\text{fp},i}$ in Fahrenheit), Hu-Burns cloud point ($T_{\text{cp},i}$ in Kelvin), and terminal `10 vol%` ethanol E10 splash blending.

$$w_{S,\text{blend}} = \frac{\sum_i m_i w_{S,i}}{\sum_i m_i}, \qquad \rho_{\text{blend}} = \frac{\sum_i m_i}{\sum_i (m_i / \rho_i)}, \qquad \text{RVP}_{\text{blend}} = \left[\sum_i x_{v,i}\,\text{RVP}_i^{1.25}\right]^{0.8}$$

$$\text{RON}_{\text{blend}} = \bar{r} + a_1(\overline{rs} - \bar{r}\bar{s}) + a_2(\overline{O^2} - \bar{O}^2), \qquad \text{MON}_{\text{blend}} = \bar{m} + b_1(\overline{ms} - \bar{m}\bar{s}) + b_2(\overline{O^2} - \bar{O}^2) + b_3\left(\frac{\overline{A^2} - \bar{A}^2}{100}\right)^2$$

$$\log_{10}(I_{\text{fp},i}) = -6.1188 + \frac{4345.2}{T_{\text{fp},i} + 383}, \quad I_{\text{fp,blend}} = \sum_i x_{v,i}I_{\text{fp},i}, \qquad T_{\text{cp,blend}} = \left(\sum_i x_{v,i}T_{\text{cp},i}^{20}\right)^{0.05}$$

$$\text{AKI}_{\text{E10}} = (1 - x_{\text{EtOH}})\,\text{AKI}_{\text{BOB}} + 113.0\,x_{\text{EtOH}}, \qquad \text{RVP}_{\text{E10}} = \text{RVP}_{\text{BOB}} + 1.0\text{ psi}$$

ULSD release enforces unrounded ASTM D975 S15 and 40 CFR 1090 gates: sulfur $\le 15\text{ ppmw}$, flash point $\ge 52^\circ\text{C}$, Cetane Number $\ge 40$, at least one of Cetane Index $\ge 40$ or aromatics $\le 35\text{ vol\%}$, seasonal cloud point compliance, and zero unhydrotreated LCO.

### 4.2 World model hardening equations (`WM-1`, `WM-2`, `WM-3`)

The three additive hardening tiers layer plant instrumentation, dynamic FCC physics, and multi-month aging on top of Slice 1 without mutating frozen Slice 1 truth.

**`WM-1` Sensor realism skin, control loops, historian compression, and SIS (`generators/realism_skin.py`, `ot/sdt_historian.py`, `ot/sis_safety.py`).** Each OT tag passes canonical truth $x_k$ through a first-order thermowell lag, whole-sample analyzer dead time, sample-and-hold, static bias, random-walk drift reset at recalibration intervals, white noise, and rare Poisson transmitter faults (using dedicated RNG streams disjoint from kernel streams).

$$y_{\text{lag},k} = y_{\text{lag},k-1} + \left(1 - e^{-\Delta t / \tau}\right)(x_k - y_{\text{lag},k-1}), \qquad b_k = b_{k-1} + \mathcal{N}\!\left(0,\, \sigma_{\text{drift}}^2\,\Delta t_{\text{days}}\right), \qquad y_{\text{meas},k} = y_{\text{samp},k} + b_{\text{static}} + b_k + \varepsilon_k$$

Basic process control loops use a velocity-form PID with derivative-on-measurement (preventing setpoint derivative kick and enabling bumpless manual-to-auto transfer), Choudhury two-parameter $(S, J)$ valve stiction (requiring full deadband plus stickband $S$ on reversal and slip jump $J$ after a same-direction pause), and the Desborough-Harris normalized loop health index $\eta$.

$$\Delta u_k = K_c\left[(e_k - e_{k-1}) + \frac{\Delta t}{\tau_I}e_k - \frac{\tau_D}{\Delta t}(pv_k - 2\,pv_{k-1} + pv_{k-2})\right], \qquad \eta = 1 - \frac{\sigma_{\text{mv}}^2}{\sigma_e^2}$$

Swinging Door Trending (`SDT`) compresses historian series while guaranteeing linear reconstruction error $|x_{\text{raw}}(t) - \hat{x}_{\text{lin}}(t)| \le \text{CompDev}$ (`1` to `2%` of span) and archive gaps $\le \text{CompMax}$ (`8 h`). LIMS lab replicates (`generators/lims_and_ops.py`) draw ASTM scatter $\sigma_{\text{lab}} = R_{\text{ASTM}} / 2.77$. The isolated IEC 61511 Safety Instrumented System (SIS) evaluates independent 2oo3 channel voting (`DEGRADE_TO_1OO2_ON_SINGLE_BAD_TRIP_ON_TWO_BAD`), treating any non-finite reading as `BAD` and latching trips until the cause clears and an authorized SIS operator resets and restarts the function.

**`WM-2` Dynamic FCC index-1 DAE (`generators/fcc_dynamic_dae.py`).** Unit `4A` runs as a scaled index-1 DAE with 10 differential states (riser and regenerator temperatures, spent and regenerated catalyst coke, flue-gas $\text{O}_2$ and CO, reactor and regenerator pressures, fractionator overhead temperature, stripper catalyst holdup) and 8 algebraic variables (catalyst circulation, cat-to-oil ratio, five product lumps, wet-gas compressor flow) integrated by `CasADi + SUNDIALS IDAS` at `rtol = 1e-8` and `atol = 1e-10`.

$$\frac{d\tilde{x}}{dt} = \tilde{f}(\tilde{x}, \tilde{z}, u), \qquad 0 = \tilde{g}(\tilde{x}, \tilde{z}, u), \qquad \text{rank}\!\left(\frac{\partial \tilde{g}}{\partial \tilde{z}}\right) = n_z = 8, \qquad E\cdot\nu = 0\;\;(\text{exact }\texttt{Fraction}\text{ over C, H, S})$$

Stepping the regenerated-catalyst slide valve by `2%` produces the characteristic two-time-scale FCC riser response (fast heat-transfer mode $\tau_f \in [1, 4]\text{ min}$, slow coke-recycle mode $\tau_s \in [60, 120]\text{ min}$), with thermal amplification $A$ and internal loop gain $L$.

$$\Delta T_{\text{rxr}}(t) = a_f\left(1 - e^{-t/\tau_f}\right) + a_s\left(1 - e^{-t/\tau_s}\right), \qquad A = \frac{a_f + a_s}{a_f} \in [1.7, 2.5], \qquad L = 1 - \frac{1}{A} \in [0.41, 0.60]$$

**`WM-3` Plantwide aging and Peng-Robinson VLE (`generators/wm3_plantwide_aging.py`).** Multi-month campaigns track crude preheat train fouling via the Ebert-Panchal / Panchal et al. threshold ODE ($E_f = 68\text{ kJ/mol}$, dimensionless `crude_fouling_multiplier` $c_{\text{crude}}$, calibrated to `~9.67 C/yr` furnace inlet drop) coupled to counter-current $\varepsilon$-NTU heat transfer.

$$\frac{dR_f}{dt} = \max\!\left(0,\; \alpha\,c_{\text{crude}}\,\text{Re}^{-0.66}\text{Pr}^{-0.33}\exp\!\left(-\frac{E_f}{R T_{\text{film}}}\right) - \gamma\,\tau_w\right), \qquad U(R_f) = \left(\frac{1}{U_0} + R_f\right)^{-1}$$

Hydroprocessing units (`4B` HCU and `5A` DHT) advance catalyst weighted average bed temperature (WABT) inside `[1.0, 5.0] C/1,000 h` (`Unit 5A` runs at `1.80 C/1,000 h` from `335 C` start-of-run to `385 C` end-of-run), while Unit `4A` tracks equilibrium catalyst (`ECAT`) nickel and vanadium buildup and micro-activity decay across inventory $W_{\text{inv}} = 180\text{ t}$.

$$\frac{d(\text{WABT})}{dt} = \text{clip}\!\left(r_{\text{base}}\,f_S\,\text{LHSV}_{\text{ratio}}^{0.5},\; 1.0,\; 5.0\right)\;\frac{^\circ\text{C}}{1{,}000\text{ h}}$$

$$\frac{d[M]_{\text{ECAT}}}{dt} = \frac{\dot{m}_{\text{feed}}\,c_M - \dot{m}_{\text{makeup}}[M]_{\text{ECAT}}}{W_{\text{inv}}}\;\;(M \in \{\text{Ni}, \text{V}\}), \qquad \frac{dA}{dt} = \frac{\dot{m}_{\text{makeup}}}{W_{\text{inv}}}(A_{\text{fresh}} - A) - k_{\text{hyd}}A - k_{\text{V}}\left(\frac{[\text{V}]_{\text{ECAT}}}{1000}\right)A$$

CDU flash-zone vapor fraction, enthalpy, and density interpolate a `45 x 21` $(T, \ln P)$ Peng-Robinson table generated with MIT-licensed `thermo` and `chemicals`. `evaluations/wm3_validation.py` checks that table exhaustively against live `FlashVL` across all `880` interior cell centers (`C8`).

### 4.3 Commercial optimization and probabilistic disruption (`EQ-09`, `PyMC`)

**`EQ-09` Planning LP and three-way fair backcasting (`intelligence/optimization/planning_lp.py`, `intelligence/optimization/backcasting.py`).** The Planning LP maximizes daily gross refining margin in `Pyomo + HiGHS` (`primal` and `dual` feasibility tolerance `1e-7`) over product revenue minus crude and butane feed costs and variable unit and hydrogen costs, using deliberately linear base-plus-delta unit yields and linear blend constraints (`6.80 * bob_base + 52.0 * butane_to_bob <= bob_rvp_max_psi * bob_prod` and linear AKI). Full enterprise `EQ-09` accounting (`PPC-REVIEW-002`) also subtracts logistics and penalty or demurrage costs.

$$\max \;\; \Pi_{\text{LP}} = \sum_{p} P_p V_p - \sum_{c} P_c V_c - C_{\text{var,util}}, \qquad \Pi_{\text{full}} = \Pi_{\text{LP}} - C_{\text{logistics}} - C_{\text{penalty/demurrage}}$$

Keeping the Planning LP structurally simpler than `EQ-01` through `EQ-08` lets `intelligence/optimization/backcasting.py` split total `UC-3` margin variance into three exact terms with no double counting.

$$\Delta \Pi_{\text{total}} = \underbrace{\left(\Pi_{\text{recal-plan}} - \Pi_{\text{orig-plan}}\right)}_{\text{LP calibration effect}} + \underbrace{\left(\Pi_{\text{feasible-alt}} - \Pi_{\text{recal-plan}}\right)}_{\text{decision-time opportunity}} + \underbrace{\left(\Pi_{\text{actual}} - \Pi_{\text{feasible-alt}}\right)}_{\text{execution and exogenous residual}}$$

**Hurricane Harvey Bayesian curtailment model (`intelligence/optimization/harvey_disruption_pymc.py`).** Scenario C uses a pinned-seed `PyMC` model (`seed = 20170825`) with equal symmetric priors on the rainfall, local wind, and storm-surge sensitivities (multiplying fixed scale factors `0.35`, `0.20`, and `0.14`) so posterior rainfall dominance reflects the `OBSERVED` August 2017 covariates rather than asymmetric priors.

$$w_{\text{rain}},\, w_{\text{wind}},\, w_{\text{surge}} \sim \text{Beta}(2.5,\, 2.5), \qquad \sigma \sim \text{HalfNormal}(0.06)$$

$$\text{rain\_idx} = \min\!\left(\frac{\text{prcp}_{5\text{d}}}{1000\text{ mm}},\, 1.25\right) = 0.94, \qquad \text{local\_wind\_idx} = \frac{v_{\text{Hobby}}}{v_{\text{NHC,peak}}} = \frac{31.3}{115}, \qquad \text{surge\_idx} = \mathbf{1}_{\text{warn}}\,\exp\!\left(-\frac{d_{\text{Pearland}}}{250\text{ km}}\right)$$

$$\mu_{\text{curt}} = 0.05 + 0.35\,w_{\text{rain}}\,\text{rain\_idx} + 0.20\,w_{\text{wind}}\,\text{local\_wind\_idx} + 0.14\,w_{\text{surge}}\,\text{surge\_idx}, \qquad y_{\text{PADD3}} \sim \mathcal{N}(\mu_{\text{curt}},\, \sigma^2)$$

The Normal likelihood fits derived EIA PADD 3 refinery utilization (`36.7708%`) and crude input (`38.4375%`) drops. Posterior curtailment maps onto fictional Refinery A continuous capacity $Q_{\text{eff}} = \max(Q_{\min},\, Q_{\text{nom}}(1 - f_{\text{curt}}))$ bounded by the `105,000 bbl/day` minimum turndown floor (`180,000` nominal).

### 4.4 Information visibility and blind evaluation predicates (`INFO-001`, `ECE`)

**Reader-as-of visibility rule (`lakehouse/delta/reader_as_of.py`, `INFO-001 §3`).** A publication $p$ in scope `(subject_key, branch_id)` is visible to `(role, channel, purpose)` at cutoff time $t_c$ if and only if all of the following conditions hold under timezone-aware UTC comparison: `role` is in `allowed_roles`, an active `ALLOW` grant (with no matching `DENY`) was recorded by $t_c$ and covers $t_c$, `recorded_at <= t_c` and `published_at <= t_c`, a `DeliveryReceipt` satisfies `published_at <= delivered_at <= t_c`, an explicit `ReleaseEvent` (`PUBLISHED` or `SUPERSEDED`) is active and not retracted by $t_c$, and the effective window `[effective_at, effective_end)` covers `event_time` when supplied.

$$\text{Eligible}(p,\, r,\, t_c,\, t_e) \iff (r \in \text{allowed\_roles}(p)) \land \text{AllowGrant}(r,\, t_c) \land \neg\text{DenyGrant}(r,\, t_c) \land \left(t_{\text{rec}}(p) \le t_c\right) \land \left(t_{\text{pub}}(p) \le t_{\text{deliv}}(p, r) \le t_c\right) \land \text{ActiveRelease}(p,\, t_c) \land \text{EffectiveWindow}(p,\, t_e)$$

Among eligible publications, the resolver selects the unique maximum `supersession_ordinal` (failing closed on cycles, forks, or ties). When records exist for the subject but none are eligible at $t_c$, the resolver returns opaque `UNRESOLVED` with zero payload disclosure so callers cannot probe whether a hidden record exists.

**Blind agent evaluation gate (`evaluations/wp7b_blind_ece_eval.py`, `PPC-016`).** Every blind agent evaluation run at each cutoff passes if and only if all five quantitative gates hold simultaneously:

$$\text{hidden\_truth\_leak\_count} = 0 \;\land\; \text{temporal\_future\_leak\_count} = 0 \;\land\; \text{badges\_valid} \;\land\; (\text{claim\_provenance\_coverage\_pct} \ge 95.0) \;\land\; \text{otel\_redacted\_clean}$$

## 5. Three end-to-end stories that show PPC in action

When presenting PPC to someone new, walking through the three golden scenarios makes the architecture concrete. Every scenario ties physical plant behavior to commercial exposure, governed data cutoffs, and human-approved action.

### Scenario A: Hydrocracker compressor derate (`UC-1` and `UC-3`)

At `08:10 UTC`, Unit `4B` Hydrocracker recycle compressor `K-201` suffers a speed restriction that caps feed at `30,000 bbl/day` against the `36,000 bbl/day` plan (`6,000 bbl/day` shortfall). OT publishes the telemetry tag through `ICE`, `EDI` topology links `K-201` to Unit `4B` and downstream ULSD blending, and Neo4j identifies potentially exposed customer contracts.

The Planning LP recommends a feasible operating adjustment, and an infeasible `30,001 bbl/day` command is rejected. A planner compares baseline and intervention branches in `apps/web/`, and the policy gate blocks execution without proper role approval. Afterward, `UC-3` backcasting applies the `EQ-09` three-way decomposition so PPC separates model-calibration error from execution variance.

### Scenario B: Crude-quality rejection and delayed lab correction (`UC-2`)

On `2026-06-15`, a `500 bbl` synthetic test crude lot (`LOT-44`) arrives in segregated holding tank `TK-101H` (`S2-M1`). A failed lab assay (`S2-P1`, delivered at `09:30`) places the lot in `QUALITY_HOLD`, and analytical release `S2-L1` (`09:50`) reports `0.0 days` of `Inventory Days of Cover` from that lot. At `10:00`, the planner records decision dossier `S2-D1`.

Three hours later, a corrected passing lab assay (`S2-P2`, delivered at `13:00`) releases the lot, and restated release `S2-L2` (`13:15`) updates `Inventory Days of Cover`. This scenario proves two enterprise invariants at once. A duplicate `S2-M1` ticket never adds a second `500 bbl`, and replaying the `10:00` decision `S2-D1` later still sees only `S2-P1` and `S2-L1` with zero leakage of the `13:00` correction.

### Scenario C: Hurricane Harvey Gulf Coast disruption (`UC-5` and `UC-4`)

Using real `OBSERVED` August 2017 NOAA/NHC Hurricane Harvey advisories and EIA PADD 3 refinery data, PPC steps across three cutoffs (`2017-08-24`, `2017-08-26`, and `2017-08-31`). The `PyMC` disruption model estimates a posterior median curtailment of `0.371404` (about `66,853 bbl/day` of `Unplanned Capacity Loss`), closely matching the fixed Scenario C reference cases in `fixtures/golden/scn_c_harvey_oracle.json` (`0.37` / `66,600 bbl/day` median flood and `75,000 bbl/day` severe flood minimum turndown).

PPC propagates that curtailment into ULSD tank draws, terminal rack holds (`TERM-03`), customer OTIF drops, and Margin-at-Risk, then evaluates `UC-4` economic mode swings in the workspace UI. Blind `ECE` evaluation scores answering claims at each cutoff against salted hidden keys and confirms `100%` claim provenance (`>= 95%` gate) with zero temporal or hidden-truth leaks.

## 6. Formal verification and cross-system consistency steps

Four non-substitutable assurance layers verify PPC alongside automated repository consistency checks, with full proof tables in [PPC-REVIEW-004](../independent-review/PPC-REVIEW-004_Proof_Obligation_and_Validation_Register.md) and [PPC-REVIEW-008](../independent-review/PPC-REVIEW-008_Refinery_A_World_Model_Compendium.html).

| Assurance layer | Tooling in PPC | What it proves |
|---|---|---|
| 1. Discrete state and protocol safety | Quint (`quint@0.35.0`) + Apalache bounded model checker | Intra-step tank bound splitting (`PO-01`), crash-safe retry idempotency (`PO-03`), reader-as-of non-interference (`PO-08`), branch isolation (`PO-09`), exact-payload action approval (`PO-10`), SIS trips (`PO-14`), Sparkplug sessions (`PO-15`), crude switches (`PO-19`) |
| 2. Exact algebraic and nonlinear invariants | Python, `z3-solver`, Hypothesis, `dReal4` | Zero intermediate tank overflows (`PO-01`), mass and element closure (`PO-02`, `PO-06`, `A7`), no double-allocated hydrogen (`PO-04`), monotonic compressor bounds (`PO-05`), blend validity (`PO-07`), skin non-mutation (`PO-13`), nonlinear Arrhenius and flash bounds (`PO-18`) |
| 3. Numerical convergence and cross-engine parity | Step refinement, IDAS MMS, CasADi Jacobian SVD, DuckDB vs Databricks | Stable integration across `60 s / 10 s / 1 s` steps and DST transitions (`PO-11`), DAE convergence and index-1 conditioning (`PO-16`, `PO-17`), Peng-Robinson accuracy (`C8`), hold-out SGC switch (`C7`), zero DuckDB vs Databricks KPI drift |
| 4. Empirical realism and anti-leak governance | Published benchmarks, MIT `CEP-FCC-Benchmark`, blind Turing test, value-based leak scan | Realistic yields (`PO-12a`), non-zero LP calibration attribution (`PO-12b`), realistic FCC spectra (`D2`/`D3`) and `30.0%` blind Turing score (`ADR-0078`), HTTP `403` isolation and zero value leaks between hidden and observable buckets |

Every active proof obligation (`PO-01` through `PO-19`, including `PO-12a` and `PO-12b`) is owner-accepted or accepted with conditions (`20 / 21`, with only the non-triggered fast-surrogate obligation `PO-20` remaining `planned`). All six `PPC-VERIFY-001` qualification families pass in `evaluations/r6_qualification.py`.

### 6.1 Step-by-step formal verification gates

Four verification stages cover PPC across CI and local checks, including explicit negative mutants that must fail so no proof check passes vacuously. Quint runs in its own parallel GitHub Actions job (`scripts/check_quint.sh`). `scripts/check.sh` runs Stages 2 through 4 locally on pre-push and in CI, running live `dReal4` when its Docker image is present and checking digest-verified evidence files for `dReal4` and R2 HTTP `403` isolation when offline.

```mermaid
flowchart LR
    S1["Step 1: Quint + Apalache\n8 specs + 6 failing mutants\n(scripts/check_quint.sh)"] --> S2["Step 2: Z3, Hypothesis, dReal4\nSMT + property checks\n+ delta=1e-3 nonlinear proofs"]
    S2 --> S3["Step 3: Numerical and Thermo\nStep refinement, IDAS MMS,\n243-pt SVD, 880-cell PR VLE"]
    S3 --> S4["Step 4: Realism and Anti-Leak\nMIT FCC spectra, 30% Turing,\nvalue/JSON leak scan, HTTP 403"]
```

1. **Step 1. Quint and Apalache bounded model checking (`scripts/check_quint.sh`, parallel CI job).** The runner first checks manifest completeness so every `.qnt` file under `verification/quint/` is registered. It then typechecks and model-checks all 8 specs under pinned `quint@0.35.0`: `po01_tank_bounds`, `po03_idempotency`, `po08_noninterference`, `po09_branch_isolation`, and `po10_policy_authorization` at `max-steps=8`; `po14_sis_safety` and `po15_sparkplug_lifecycle` at `max-steps=10`; and `po19_tank_cert_and_crude_switch` at `max-steps=12` (covering all `80` reachable states and mirrored by an exhaustive `80`-state / `308`-transition Python BFS check). Finally, the runner injects 6 registered defect mutants (`1oo3` voting, non-latching SIS reset, non-wrapping Sparkplug `seq`, close-before-open crude switch, uncertified `QUALITY_HOLD` feed lineup, and concurrent double switch) and fails the build unless Apalache emits an explicit `[violation]` counterexample for all 6.
2. **Step 2. Symbolic SMT, property-based testing, and delta-complete nonlinear proofs.** `z3-solver` (`verification/z3/test_proof_obligations.py` and `verification/z3/test_sis_safety_z3.py`) proves continuous tank bounds (`PO-01`), single-header hydrogen conservation (`PO-04`), HCU mass-basis monotonicity (`PO-05`), and full 2oo3 SIS truth tables plus IEC 62881 Cause-and-Effect matrix totality (`PO-14`). `Hypothesis` tests `PO-02` mass and transfer conservation (`300` examples), `PO-06` FCC positive-CCR closure (`50` examples), and `PO-07` Chevron RVP convexity (`50` examples) in `verification/z3/test_proof_obligations.py`. A deterministic replay test verifies `PO-13` skin-on/off bit-identity, while derandomized `Hypothesis` (`200` examples) checks `PO-13` null-skin and measured-value bounds plus `PO-15` Sparkplug/OPC UA sequence and quality invariants. `dReal v4.21.06.1` (`tests/test_po18_dreal4.py`, executed live when the pinned Docker image is available and verified via `fixtures/golden/po18_dreal4_verification_evidence.json`) returns `unsat` at $\delta = 10^{-3}$ on the negations of Arrhenius monotonicity, 4-lump boundary-face positivity, and Rachford-Rice flash uniqueness, while a sign-flipped activation-energy mutant must return `delta-sat` (`PO-18`).
3. **Step 3. Numerical convergence, Jacobian conditioning, and thermodynamic hold-outs.** Step refinement verifies `60 s / 10 s / 1 s` stability (`<= 1e-9` tank drift, `<= 1e-4` nonlinear unit drift, zero flipped discrete decisions) and 23-hour / 25-hour `America/Chicago` DST calendar parity (`PO-11`). For `WM-2`, Method of Manufactured Solutions tolerance refinement checks `rtol` in `{1e-4, 1e-6, 1e-8}` plus a wrong-source mutant (`PO-16`), and CasADi symbolic Jacobian singular value decomposition checks structural rank `8` and scaled condition number $\kappa_2 \le 10^8$ across 243 operating grid points plus 481 trajectory samples (`PO-17`). For `WM-3`, `C8` verifies all `880` interior Peng-Robinson cells against live `FlashVL`, and `C7` runs a 720-minute hold-out Equinor Southern Green Canyon switch verifying monotone sulfur/API ramps and `<= 8.33e-15` mass and C/H/S/N/O closure.
4. **Step 4. Empirical credibility and fail-closed anti-leak boundary.** Process benchmarks (`PO-12a`), closed-loop LP calibration attribution (`PO-12b`), MIT `CEP-FCC-Benchmark` Welch z-score octave spectra (`D2`) and blocked 5-fold classifier tests (`D3`, `0.6089` gradient-boosting median below the `0.6278` real-vs-real disjoint control), and the `3 / 10` (`30.0%`) owner blind Turing test (`ADR-0078`) confirm physical realism. Value-based, affine-series, Parquet-binary, and decoded-JSON leak scanners (`evaluations/world_export_bundle_v2.py`, `evaluations/wp7a_sibling_runtime_interop.py`), positive-control planted-leak probes, and the live HTTP `403` credential-boundary check on `pearland-petroleum-hidden` (verified live against R2 and audited via `fixtures/golden/wp7b_blind_ece_eval_evidence.json` in offline CI) confirm that hidden canonical truth cannot leak into observable bundles or agent outputs.

### 6.2 Cross-system consistency gates run on every push (`scripts/check.sh`)

Formal physics proofs cannot catch a YAML file, JSON Schema, ADR, engineering graph, or HTML report that drifts out of sync. Both the tracked local pre-push hook (`scripts/hooks/pre-push`) and GitHub Actions CI run `scripts/check.sh`, whose 42 check sections enforce seven repository-wide consistency themes.

1. **Architecture package check (`docs/enterprise-architecture/check_package.py`).** Verifies all 19 specification routing statements, 12 draft register crosswalks, `T1` through `T145` coverage, CSV destination paths, local markdown links and anchors, and `INFO-001` publication fixtures.
2. **Decision lineage graph (`scripts/adr_graph.py check`).** Validates index links, status annotations, and `AMENDS`, `EXTENDS`, `CLARIFIES`, and `STAGES` edges across all 39 baseline and 40 indexed ADRs so superseded rulings cannot pass as active rules.
3. **Physical-model consistency graph (`scripts/physical_graph.py check`).** Parses `refinery_a_design_basis.yaml`, `CFG-0` topology, `epm_kpi_bindings.yaml`, `refinery_a_ot_tags.yaml`, and pipeline manifests into a unified graph (17 node types and 10 link types covering 24 units, 13 tanks, 22 OT tags, 44 streams, 15 KPIs, 16 pumps, 6 transfer lines, 3 terminals, and 12 customers) and fails if any unit, tank, tag, pump, or KPI mismatches across files.
4. **Upstream contract and sibling runtime interop (`tests/test_wp7a_v1_contract_validation.py`, `tests/test_wp7a_sibling_runtime_interop.py`, `tests/test_unit5a_turnaround_twin_interface.py`).** Validates pinned Draft 2020-12 JSON Schemas and SHA-256 contract manifests for `EDI`, `ECE`, and `ICE`, runs the three live sibling runtimes (hermetic in CI, live Mosquitto and CLI locally) with 10 fail-closed negative mutations, and verifies Unit `5A` turnaround twin contract alignment and tag disjointness.
5. **Living documentation HTML sync (`scripts/build_world_model_compendium.py --check`, `scripts/build_program_build_log.py --check`, `tests/test_living_docs_sync.py`).** Fails if the committed HTML views of `PPC-REVIEW-008` or `PPC-LOG-001` drift by a single byte from their source evidence or Markdown, or if any living doc or generator contains a hardcoded local home path.
6. **Frontend and end-to-end vertical slices.** Typechecks (`src/`, `e2e/`, `playwright.config.ts`), tests (`@relate/relate-wasm` Vitest), and builds `apps/web/`, executes full Scenario A, Scenario B, Scenario C, Policy Gate, DuckDB-vs-Databricks parity, and `R6` provisional qualification suites inside `scripts/check.sh`, and runs a parallel `web-e2e` GitHub Actions job (`scripts/check_web_e2e.sh`) driving 5 real headless Chromium Playwright tests across all six workspace tabs.
7. **Working-tree immutability guard (`scripts/check.sh` with `scripts/tree-state.py`).** `scripts/check.sh` calls `scripts/tree-state.py` before and after running the suite, verifies `core.bare` is not `true`, and fails the run if any test or generator leaves dirty files.

## 7. Where PPC stands today and what comes next

Today, PPC passes every local and CI verification gate across `UC-1` through `UC-6` and holds `QUALIFIED_PROVISIONAL` status. Three of four upstream sibling contracts (`EDI`, `ECE`, `ICE`) are approved and live-verified at runtime.

One external milestone remains before PPC lifts from `QUALIFIED_PROVISIONAL` to full `QUALIFIED`. That milestone is completing and publishing the owner-built generalized downstream business-process ontology (`ds-business-process/1.0`) in `enterprise-performance-model` (`EPM`). Once `EPM` releases that ontology, `WP-7A` will adopt it in `semantic/adapters/epm.adapter.json`, run full `PPC-017` process-conformance checks, and execute `WP-7D` (`PR-7.7`) to produce the final `R6` qualification report (`PPC-REVIEW-009`).

Several independent tracks can proceed either before or after `R6`. Near-term work includes having `ECE` ingest, parse, index, and retrieve over the published 384-document `PPC-018` native R2 corpus, turning this guide into a full newcomer slide deck, and running a multi-reviewer human `E7` blind panel over a private historian archive when available. Longer-term work includes enabling optional `WP-7C` staged enterprise apps (`OpenMetadata`, `Twenty CRM`, `ERPNext`) and starting post-`R6` higher-fidelity physics or `Refinery B` multi-refinery expansion.

## 8. Deck outline and standing update rule

When building the newcomer presentation deck from this guide, each section maps to a slide group.

| Slide group | Source section | Core takeaway for the audience |
|---|---|---|
| Slides 1 to 2: The problem and five-repo design | Section 1 | Why enterprises need an executable synthetic laboratory and how `EPM`, `ICE`, `EDI`, `ECE`, and `PPC` divide responsibility |
| Slides 3 to 4: Seven-layer architecture and hidden-truth wall | Section 2 | How data flows from physics to UI while keeping canonical truth isolated from operational pipelines and AI agents |
| Slides 5 to 6: How we built PPC up in seven waves | Section 3 | Progressive construction from contracts and physics to lakehouse, optimization, hardened world model, and live sibling runtimes |
| Slides 7 to 8: Governing equations across physics, optimization, and risk | Section 4 | Actual refinery equations (`EQ-01`..`EQ-08`), dynamic FCC DAE and plantwide aging (`WM-1`..`WM-3`), Planning LP and `EQ-09` backcasting, `PyMC` Harvey risk, and reader-as-of visibility |
| Slides 9 to 10: Three worked enterprise scenarios | Section 5 | Concrete walkthroughs of Scenario A (derate and backcasting), Scenario B (delayed lab correction), and Scenario C (Hurricane Harvey) |
| Slide 11: Formal verification and cross-system consistency | Section 6 | Step-by-step Quint/Apalache (8 specs + 6 mutants), Z3/Hypothesis/`dReal4`, numerical/SVD/VLE checks, empirical realism, anti-leak boundary, and `scripts/check.sh` consistency graphs |
| Slide 12: Current status and road to full qualification | Section 7 | Everything working today (`QUALIFIED_PROVISIONAL`), how `EPM` (`ds-business-process/1.0`) completes `R6`, and what comes next |

Whenever a pull request adds a new system layer, capability, scenario, sibling integration, or milestone, update the relevant wave, equation, verification, or status section in this guide alongside [PPC-LOG-001](PPC-LOG-001_Program_Build_and_Decision_Log.md). Small bug-fix or refactor pull requests that do not change how the system works do not need to edit this guide.
