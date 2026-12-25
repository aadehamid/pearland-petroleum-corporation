# PPC core app: audit, research and design brief

Status: design phase reviewed. On 2026-12-25 the owner marked the research, the matrix, the information architecture and the wireframes "reviewed and accepted", and agreed with the recommendation for each of the nine decisions in section 9. [ADR-0101](../../../docs/adr/0101-ppc-core-app-ux-design-decisions.md) records those answers. The build of these screens is not scheduled.

ADR-0099 gives `apps/web` the core Refinery A world: `Branch` controls, the five-stage chain, approvals, `RECOVERY_GAP` controls, Crosswalk review and the context explorer. This brief covers the first design phase for the upgraded PPC core application in `apps/web`. It holds the current-state audit, the external research, the Mission Traceability Matrix, the information architecture, the shared context bar, wireframes for seven screens, and the results of the checks on a clickable prototype. The prototype runs on SYNTHETIC mock data and calls no backend.

The owner reviewed four parts: the research (section 2), the matrix (section 3), the information architecture and context bar (sections 4 and 5) and the wireframes (section 6). Section 9 lists the nine decisions and the owner's answer to each.

## How to open the prototype

```
cd apps/web
npm ci
npm run prototype        # http://127.0.0.1:5183/prototype.html
```

The prototype is a second entry point (`apps/web/prototype.html`, `apps/web/src/prototype/`). The production app, its build output and its Playwright tests are unchanged.

## 1. Current-state audit of `apps/web`

### What exists

| Area | Fact | Where |
|---|---|---|
| Shape | One 455-line component with seven tabs: overview, Scenario C, telemetry, evidence, explorer, policy, investigations | `src/App.tsx` |
| Story | Scenario A at 15 June 2026 (HCU 4B derate) and Scenario C (Hurricane Harvey) | `src/App.tsx`, `src/components/` |
| Context | A branch select that is disabled outside comparison mode, and two fixed cutoffs | `src/App.tsx:336`, `src/comparisonCutoffs.ts` |
| Graph | `@relate/relate-wasm` in a Web Worker with a read-only guard | `src/lib/relateEngine.ts`, `src/workers/relate.worker.ts` |
| Approvals | A policy queue on the v1 proposal shape | `src/components/PolicyQueue.tsx` |
| Tests | 11 unit tests and 13 Playwright tests | `src/**/__tests__`, `e2e/workspace.spec.ts` |

Three parts are worth keeping as they are: the read-only Cypher guard, the worker isolation for the graph engine, and the request counter in `App.tsx` that drops a late response for an earlier scope.

### Gap list

Each gap names the document that sets the requirement.

| # | Gap | Requirement source |
|---|---|---|
| 1 | No screen follows one event from the plant to a commercial Option. The app answers Scenario A questions, not the central question. | `README.md` mission; ADR-0098 five-stage chain |
| 2 | The story is fixed at June 2026. World Model v2 puts "now" at `2028-04-01T05:00:00Z`, the Unit 5A turnaround start. | #257 |
| 3 | No `Branch` controls. A reader cannot see a checkpoint, a fork point, the write-back state or a comparison between branches. | #257; ADR-0098 |
| 4 | The cutoff is a choice of two constants in the browser. Nothing shows that the server binds it, and no control states the 60 second delivery boundary. | #257 clocks; ADR-0093 |
| 5 | The policy queue creates identifiers from `Date.now()` in four places. Expiry and causal order must come from the branch's logical clock. | `PolicyQueue.tsx:54,76,96`, `InvestigationsPanel.tsx:44`; #257 |
| 6 | Fourteen number formats use `toLocaleString`, thirteen of them with the browser's default locale. Two readers can see different digits for one value. | `ComparisonOverview.tsx`, `ScenarioCPanel.tsx`, `RelateExplorer.tsx` |
| 7 | `Access Grant`, `Release Authorization` and `Operational Permit` do not appear as three separate things. | `GLOSSARY.md`; ADR-0093 |
| 8 | No `IDENTITY_STEWARD` screen for `Crosswalk Assertion` review or for `UNRESOLVED` identity conflicts. | ADR-0097; ADR-0056 |
| 9 | No view of `RECOVERY_GAP`, `VERIFICATION_DRIFT`, the eight semantic release gates or host health. | ADR-0096; ADR-0097 |
| 10 | No link leaves the app. ERPNext, OpenMetadata and the sibling applications are not reachable from a record. | ADR-0096 system roles; ADR-0099 |
| 11 | The explorer asserts that every node carries the `POTENTIAL_EXPOSURE` badge and ships HCU 4B preset queries. Both are specific to the v1 graph package. | `src/lib/relateEngine.ts` (`hydrateRelateDb`) |
| 12 | The Evidence and Backcast tabs cover ground that ADR-0099 gives to the ECE and Backcasting applications. The Telemetry tab overlaps the ICE diagnostics that ADR-0100 places in a lightweight read-only view. | ADR-0099; ADR-0100 |
| 13 | `UNRESOLVED` appears in two components only, and `UNKNOWN` has no distinct rendering. | `GLOSSARY.md` |
| 14 | The string `SYNTHETIC` appears in one component. The five provenance classes have no legend. | #257; `README.md` |
| 15 | #257 defers operator, scheduler and commercial screens to a separate track, and ADR-0099 assigns that track to each repository. I found no Wayfinder map and no tickets for the PPC part of it. | #257; ADR-0099 |

## 2. External research brief

Four research passes read about 100 primary pages. Vendor figures below are vendor claims. Items marked UNKNOWN or NOT_ESTABLISHED were not confirmed in the pages read.

### What market tools cover

No product read traces one plant event through to an order, a delivery, an invoice and a margin. Each covers one or two links.

| Product | Question it answers | Source |
|---|---|---|
| Aspen Unified (PIMS, Scheduling, Accounting, Movements) | Which plan earns most, is the schedule feasible, and how do plan, schedule and actual compare | [1] |
| AVEVA Unified Supply Chain and Schedule AI Assistant | Which crude, plan and schedule. Offers several costed schedules in minutes | [2][3] |
| KBC Petro-SIM, VM-SCS, VM-PA | Has the plant drifted from the simulation and the LP model | [4][5] |
| Honeywell Forge Production Intelligence | Which unit KPI deviated, and why | [6] |
| SAP S/4HANA Oil and Gas TSW | What stock each location will hold, and which nominations and tickets move it | [7][8] |
| Palantir Foundry, Cognite Data Fusion | Join ERP, OT and engineering data in one object model. Refinery plan-to-invoice use is UNKNOWN | [9][10] |

### Where they stop

1. The LP plans in monthly averages and holds no tank level for any day, so a plan can be optimal and impossible to schedule [12].
2. Most refiners explain the gap between plan and actual with a margin-variance narrative. They do not backcast against the best result possible under the same conditions [13][15].
3. Variance reports have no term for value the plan promised and the plant could not deliver [12].
4. Links between planning, scheduling, accounting and model update are "often manual" [5]. In 2020 Aspen still listed automated backcasting as a future release [14].
5. Feedstock, tank space, placement and credit sit in different systems with different owners. Trading and planning can use different price decks [15][16].
6. Inputs go wrong without notice, for example an availability status that nobody updated after a deration [16].
7. No tool read applies a record-time cutoff to a graph view, and none models the time at which a given reader could first see a record. This is NOT_ESTABLISHED beyond the pages read.
8. No shipping agent-approval product read documents approver identity, role separation and expiry together. In the pages read, LangGraph Agent Inbox documents none of the three, and the OpenAI Agents SDK documents neither approver identity nor expiry [47][48].

### Reported size of the gap

- 50 cents to 1 dollar per barrel from better value chain optimization, 30 to 85 million dollars a year for a midsize refiner (McKinsey, 2025) [13].
- About 10% plan-to-actual deviation is "not unusual", about 130 million dollars a year at 400,000 barrels per day and 10 dollars per barrel (AVEVA author in Hydrocarbon Processing, 2026) [15].
- Up to 0.50 dollars per barrel from closing plan against actual in near real time, and up to 0.08 dollars from economic backcasting (Honeywell, 2017) [18].
- Up to 1,000 staff-hours a year per scheduler from automated reconciliation (Aspen, 2025) [1].

### What PPC shows that they do not

1. One record chain from a turnaround event to ranked commercial Options, with each record one click from its system of record.
2. The same chain at any past cutoff, with the server deciding what was visible then.
3. The same chain for each role, where a hidden record leaves no count, no name and no hint.
4. Options kept apart from Instructions, with a person's authorization between them and three separate kinds of authority on one screen.
5. An honest split between "the evidence cannot answer this yet" (`UNKNOWN`) and "you may not see this" (`UNRESOLVED`).

### Design rules taken from the research

| Rule | Basis | Where the prototype applies it |
|---|---|---|
| Start from one record and expand, do not draw the whole graph | van Ham and Perer [20] | Explorer start point, hop limit, cap of 24 |
| Give a table beside every graph | OpenMetadata impact analysis [26] | Explorer record table under the drawing |
| Lay the graph out by task, not by data model | Cambridge Intelligence [24] | Five lanes from event to decision |
| Never hide records by permission without saying the view can be partial | OpenMetadata removed nodes without notice [26] | Standing note above the graph |
| A time filter must be a true point-in-time view | DataHub and OpenMetadata filters are not [30][26] | One server-bound cutoff for every query |
| Name the two times in plain words | Fowler, "actual" and "record" time [31] | "effective" and "ingested" clocks on every record |
| Block the proposer from approving, in the system | GitHub Copilot pull requests [34] | Server rule `SELF_APPROVAL` |
| Stage every agent output as a proposal | Palantir AIP [35] | Options and proposals, no direct write |
| Show expiry as UTC and make expired final | Oracle Fusion [36] | `EXPIRED` has no control |
| Show evidence for and against each option | Bansal et al. 2021 [39]; Miller 2023 [40] | Two evidence columns on each Option |
| Make the reviewer record their own check on high-consequence approvals | Buçinca et al. 2021 [41] | Checkbox before a Tier 2 approval |
| Put the source record one click from each value | Vasconcelos et al. 2023 [42] | "Open in" links on every record |
| Give each authorization type its own panel | HSE HSG250 [45]. Applying it to data access and lab release is an inference | Three bordered panels |
| Carry context in the link as a request, bind it on the target's server | SMART on FHIR [53]; OAuth PAR [54]; OWASP [56] | Hand-off panel, no role in any link |
| Show a persistent banner when the user is not in the real environment | Stripe sandbox banner [58] | SYNTHETIC ribbon and branch flag |

Two failure figures set the tone for the approvals screen. Claude Code users accept 93% of permission prompts (Anthropic, 2026) [49]. Clinicians override 49% to 96% of drug safety alerts (van der Sijs et al., 2006) [51]. The queue therefore shows few items, and each one carries the evidence against it.

## 3. Mission Traceability Matrix

Every screen must help answer the central question: "An event occurred. What changed, what performance is at risk, why, what should PPC do, and what can PPC learn from the outcome?"

Test names refer to `apps/web/src/prototype/__tests__/`. A criterion with a test is checked today against the mock. The same criterion must hold against the live adapters.

### The six parts of the central question

| Part | Screen | Live data source (after the named ticket) | Mock stand-in | Deep link | Acceptance criteria | Test today |
|---|---|---|---|---|---|---|
| 1. An event occurred | Mission Command, stage 1 | TAR/P6 and CMMS events on NATS subject `ppc.v2.<branch_id>.<source_system>.<event_type>.v1`, through the outbox and inbox (WM2-10). Served by the PPC API | `EVT-TAR5A-0001`, `CMMS-CONF-0001`, `OTOBS-FI5101-0001`, `OP-LOTO-5A-0031` | TAR twin, ECE, OpenMetadata | The event appears only when `ingested_at_utc <= cutoff_utc`. At `13:04:00Z` it is absent, at `13:04:20Z` it is present | `governance.test.ts`, "holds the 60 second boundary" |
| 2. What changed | Mission Command, stages 2 and 3 | `Asset Availability` and `POTENTIAL_EXPOSURE` in Relate (WM2-08). LP and CP-SAT revisions, movements and lots in Delta and DuckDB (WM2-09a). Lots and assays from LIMS | `AA-5A-0001`, `LPRUN-0412-R2`, `SCHED-REV-0007`, `MOV-0412-01`, `LOT-5A-0412`, `ASSAY-5A-0412-A` | OpenMetadata lineage, EDI | Each record shows its provenance class and all its clocks. A reader without the grant sees `UNRESOLVED` for the stage and no record id | `leak.test.tsx`, "renders a stage with nothing to show" |
| 3. What performance is at risk | Mission Command, stage 4 | `Available-to-Promise` and `Margin-at-Risk` in the Delta KPI store. Sales orders, delivery notes and invoices in ERPNext | `ATP-TERM03-0412`, `MAR-5A-0412`, `SO-LIVE-0007` | ERPNext record, OpenMetadata, Backcasting | Margin shows its calculation and the `DERIVED` class. ERPNext records open in ERPNext and are not copied into the app. A delivery note ingested after the cutoff never appears | `fixture.test.ts`, "derives the recovered margin"; `leak.test.tsx`, "never returns a post-cutoff canary" |
| 4. Why | Context Explorer | Relate v1.4.0 serving graph projection, filtered by branch, cutoff and `Access Grant` before it reaches the browser (WM2-08, #271) | Graph built from admitted records only, loaded into `@relate/relate-wasm` | EDI for topology, ECE for evidence, OpenMetadata for lineage | A reader who may see every link gets the path from the event to the margin. A reader who may not gets `UNRESOLVED`, and the graph holds none of the hidden ids | `links-and-graph.test.tsx`, "finds the path" and "gives a reader with fewer grants a smaller graph" |
| 5. What should PPC do | Mission Command, stage 5, and Approvals | Ranked commercial `Option` records (ADR-0098). `action_proposal`, `action_authorization` and `action_receipt` on the v2 schemas (WM2-01, WM2-10) | `OPT-0412-1..3`, `PROP-0412-01..05` | Backcasting, ECE | An Option never renders as an Instruction. An Instruction exists only after a person with the required role approves and the write-back executes. The proposer cannot approve. `PROHIBITED` and `EXPIRED` have no approve control | `governance.test.ts`, "issues an Instruction only after"; "blocks the proposer"; `links-and-graph.test.tsx`, "offers no approve control" |
| 6. What can PPC learn | Mission Command question strip, hand-off to Backcasting | Outcome reviews and `R01` to `R27` reconstruction in the Backcasting app. The `r25_holdout` split stays excluded | No outcome record exists, so the state is `UNKNOWN` | Backcasting, with `branch_id` and `cutoff_utc` | With finance access and no outcome record the state is `UNKNOWN` and names what was checked. Without finance access it is `UNRESOLVED`. No `r25_holdout` record is ever returned | `leak.test.tsx`, "separates UNKNOWN from UNRESOLVED"; "admits no r25_holdout record" |

### Sibling repository missions

| Repository | Mission | What the core app does for it | Context that travels | Acceptance criteria | Test today |
|---|---|---|---|---|---|
| `pearland-petroleum-corporation` (`apps/web`) | Root world model, live headless integration, the operational-to-commercial chain, human approval, the context explorer | Seven screens in section 6, plus a sibling map | Bound here: site, branch, role, cutoff | Every screen shows the bound cutoff in UTC with `Z` and the SYNTHETIC ribbon | `links-and-graph.test.tsx`, "labels every screen SYNTHETIC" |
| `tar-twin-frozen-worklist-demo` | Turnaround digital twin | Link from the event, the CMMS confirmation and the permit | `site_id`, `branch_id`, `cutoff_utc` as a request | The link opens `https://tar-frozen-work-list.exe.xyz/twin/` with all three values | "gives a real address only where a repository records one" |
| `downstream-backcasting` | Point-in-time decision reconstruction, `Option` against `Instruction`, variance against recoverable margin | Link from each Option, proposal, Instruction and the margin record | Same three values | The link carries the bound cutoff, not the requested one | "uses the bound cutoff, not the requested one" |
| `enterprise-context-engineering` | Company-agnostic unstructured evidence | Link from the event, each Option and the assay. No ECE screen is rebuilt here | Same three values | No ECE code or data is imported into `apps/web` | Review of imports in `src/prototype/` |
| `industrial-context-engineering` | ISA-95 harmonization to a unified namespace | Read-only ICE diagnostics screen | None. The data comes through the PPC API | The screen has no button, input or select | "has no input, select or button that writes on the ICE diagnostics screen" |
| `engineering-drawing-intelligence` | DEXPI and P&ID explorer | Link from equipment and line records | Same three values | The core app shows connectivity only and links out for the drawing | "offers each chain record the applications that own its detail" |
| `enterprise-performance-model` | Ontology release `downstream-ontology-1.0.1` | Release name in the ribbon. Gate status on the Resilience screen | Release name only | All eight gates show a status per engine. `INCONCLUSIVE` raises an open condition | "shows all eight semantic release gates" |
| `enterprise-people-graph` | HR and talent, outside the `workforce_v2` slice | Entry in the sibling map only | None | No people-graph data appears in the core app | Review of the fixture |

Addresses for Backcasting, ECE, EDI, EPM, EPG, ERPNext and OpenMetadata are NOT_ESTABLISHED. No repository read records them. The prototype shows the path and the carried context for each and offers no clickable address.

## 4. Information architecture

```
PPC core app
|
+-- Shared context bar (every screen): site, branch, role, requested cutoff, server-bound cutoff
|
+-- 1 Mission Command        the six questions, the five-stage chain, ranked Options, Instructions
+-- 2 Context Explorer       start point, neighborhood, event-to-margin path, read-only Cypher
+-- 3 Branches               branch list, checkpoint and write-back state, read-only comparison
+-- 4 Approvals              proposals, three authorizations, evidence, decision trail
+-- 5 Crosswalk review       identity conflicts, Crosswalk Assertions, unit conversion edges
+-- 6 Resilience             open conditions, host health, backup tails, model drift, release gates
+-- 7 ICE diagnostics        namespace tree, Sparkplug B, OPC UA, six tag classes, failing tags
+-- Sibling apps             who owns what, and the hand-off for each
```

Rules that hold on every screen:

1. The address holds the whole context: `#/<screen>?site_id=...&branch_id=...&actor_id=...&cutoff_utc=...&focus=...`. A link from one person to another reproduces the screen, subject to the receiver's own grants.
2. Changing branch, role or cutoff removes the previous screen's data in the same step that starts the new request. A late answer for the old context is dropped.
3. A record card is the same everywhere: title, id, type, source system, provenance badge, facts, clocks, links, "Show in explorer" and "Open in" links.
4. A list omits what the reader may not see and gives no count of it. A fixed slot, such as a chain stage or an authorization check, shows `UNRESOLVED`.
5. Role in the prototype is a sign-in stand-in. In the live app the server takes the role from the session, and no control changes it.

Screen to screen links: Mission Command record to Explorer ("Show in explorer"), Option to Approvals ("Review proposal"), Approvals decision trail to Explorer, ICE unit conversions to Crosswalk, every record to its sibling application.

## 5. Shared context bar

```
+----------------------------------------------------------------------------------------------------+
| SYNTHETIC contract mock. PPC is a fictional company. Bundle 0.0.0-mock.1 . r25_holdout excluded     |
+----------------------------------------------------------------------------------------------------+
| PPC  | Site          | Branch               | Role                 | Requested cutoff (UTC)        |
|      | Refinery A  v | live-tar5a-early-8h v| Commercial Manager v | 2028-04-02 15:30:00Z  v       |
|      +--------------------------------------------------------------------------------------------+
|      | SERVER-BOUND CUTOFF  2028-04-02 15:30:00Z                                                   |
|      | site 2028-04-02 10:30:00 -05:00 . branch head        [ Not the baseline: live forward ]    |
+====================================== colored line by branch kind =================================+
```

| Element | Behavior |
|---|---|
| Site | One site today. The control stays so that the context has four parts on screen |
| Branch | Changes the branch and sets the cutoff to that branch's head |
| Role | Prototype stand-in for sign-in |
| Requested cutoff | What the reader asks for. Offered as named points in the story |
| Server-bound cutoff | What the server granted. The server lowers a request that is later than the branch head and says so. It never raises one |
| Site time | America/Chicago with an explicit offset, computed from a fixed transition table. `fold 1` marks the repeated hour on a fall-back day. Outside the modeled timeline the bar says "site time not modeled" |
| Branch flag | Shown on every branch that is not the baseline. The line under the bar changes color by branch kind |
| Past view | When the cutoff is before the branch head, the bar says "past view, read-only" and every decision control is replaced by the reason |

Clock rules: every instant is a canonical UTC string, `YYYY-MM-DDTHH:MM:SS.ffffffZ`. The code compares instants as whole microseconds. No code path reads the browser clock or the browser time zone. A cutoff in any other form is rejected with an error.

## 6. Wireframes

These are low-fidelity. The prototype implements each one.

### 6.1 Mission Command

```
+ The central question at this cutoff ------------------------------------------------------------+
| [1 An event occurred] [2 What changed] [3 At risk] [4 Why] [5 What to do] [6 What to learn]     |
|   ANSWERED              ANSWERED         ANSWERED    ANSWERED  ANSWERED       UNKNOWN            |
| UNKNOWN: evidence you may read cannot answer this yet. Checked: ... Would be answered by: ...   |
+ Operational-to-commercial chain ----------------------------------------------------------------+
| (1) Event      | (2) Availability  | (3) Re-schedule,  | (4) Commercial     | (5) Options,     |
|                |     and exposure  |     moves, lots   |     and margin     |     Instructions |
| [record card]  | [record card]     | [record card]     | [record card]      | 3 Options below  |
| [record card]  |                   | [record card]     | [record card]      |                  |
| or             |                   | or                |                    |                  |
| //UNRESOLVED// |                   | //UNRESOLVED//    |                    |                  |
+ Ranked Options (advisory only) -----------------------------------------------------------------+
| Rank | Option | Volume | Margin effect + class | Authority | Evidence for | Against | [Review]  |
+ Instructions issued ----------------------------------------------------------------------------+
| none at this cutoff, or record cards                                                            |
+-------------------------------------------------------------------------------------------------+
```

Stage names follow ADR-0098. The brief that started this work names the stages differently, so its wording appears as a subtitle under four of the five titles (section 9, decision 5). That brief names no stage for asset availability and exposure, so stage 2 has no subtitle. The mapping of its wording to stages is the author's reading.

### 6.2 Context Explorer

```
+ Interactive Enterprise Context Explorer --------------------------- [Relate WASM: 27 nodes] ----+
| Note: this graph holds only what your role may read. A path can end where your access ends.     |
| Find [ id, name, type ]  Start point [ Event . EVT-TAR5A-0001 v ]  Hops [2 v]                   |
| [ Show the path from the event to the margin ]                                                  |
| +-----------+-----------+------------------+-------------------+--------------------------+     |
| | Event/OT  | Asset     | Schedule, move,  | Commercial record | Margin, Option, decision |     |
| | [node]--->| [node]--->| [node]---------->| [node]----------->| [node]                   |     |
| | [node]    |           | [node]           |                   | [node]                   |     |
| +-----------+-----------+------------------+-------------------+--------------------------+     |
| Showing 12 of 27 visible records.                                                               |
| Record | Type | Name | Provenance                (the same records as a table)                  |
+ Selected record ------------------------------+ Read-only Cypher console ----------------------+
| [record card with clocks and links]           | [preset] [preset] [preset]                      |
|                                               | [ MATCH ... ]   [Run query]   rows or error     |
+-----------------------------------------------+-------------------------------------------------+
```

### 6.3 Branches

```
+ Branches ---------------------------------------------------------------------------------------+
| Branch               | Kind          | Parent and fork        | Tier | Head       | [Switch]    |
| live-tar5a-early-8h  | LIVE_FORWARD  | wm2-baseline at T-0    | C    | ...15:30Z  | ACTIVE      |
+ Checkpoint and write-back state ----------------------------------------------------------------+
| Live forward branch                                             ACTIVE_HEADLESS                 |
| checkpoint manifest 4d7a...   kernel SEALED  resource queue SEALED  subledger SEALED  inbox ... |
| headless write-back: STAGING_LEDGER_ONLY . 2 staged drafts                                      |
| [Promote to baseline (not available here)]                                                      |
+ Read-only comparison at the bound cutoff -------------------------------------------------------+
| Compare [ whatif-hold-tk301 v ]                                                                 |
| KPI                         | this branch        | other branch                                 |
| ULSD ATP at Terminal 3      | 12,000 bbl DERIVED | 0 bbl DERIVED                                |
| Recovered margin            | $659,686.47 DERIVED| $0.00 DERIVED                                |
| (a cell the reader may not see shows UNRESOLVED, and the row name stays)                        |
+-------------------------------------------------------------------------------------------------+
```

### 6.4 Approvals

```
+ Approvals queue --------------------------------------------------------------------------------+
| v RECOMMENDED  Reschedule the Customer 07 delivery   REQUIRE_APPROVAL . Tier 2 . proposer agent |
|   quantity, margin effect, approver role, expires (UTC, time left on the logical clock),        |
|   payload digest, expected source revisions, write-back targets                                 |
|   THREE SEPARATE AUTHORIZATIONS                                                                 |
|   +== Access Grant =======+  +## Release Authorization ##+  +-- Operational Permit --+          |
|   | Owner: Access, Grants |  | Owner: Lab and Quality    |  | Owner: Maintenance      |          |
|   | PRESENT               |  | NOT_ISSUED                |  | PRESENT                 |          |
|   +=======================+  +###########################+  +- - - - - - - - - - - - -+          |
|   EVIDENCE FOR                        | EVIDENCE AGAINST                                        |
|   [ ] I read the evidence against this option and I checked the three authorizations above.     |
|   [Approve] [Deny]   Deciding as PER-014, Commercial Manager, assignment ASG-014                |
|   or one sentence that says why no decision is possible                                         |
|   DECISION TRAIL: authorization, receipt, write-back steps, Instruction                         |
| > EXPIRED      Shift the diesel cut point by 3 degrees Celsius                                  |
| The queue lists only the proposals your role may read. It gives no count of any others.         |
+-------------------------------------------------------------------------------------------------+
```

The three panels differ in border style and color as well as in name, so they are distinct without color.

### 6.5 Crosswalk review

```
+ UNRESOLVED identity conflicts ------------------------------------------------------------------+
| UNRESOLVED  Native identifier TI-101 has 2 candidate targets.                                   |
|   CWA-0004 maps it to REFA.CDU.TI_1101.PV      CWA-0005 maps it to REFA.DHT.TI_5101.PV          |
+ Crosswalk Assertions ------------------------------------------ [You hold IDENTITY_STEWARD] ----+
| Assertion | Source | Native id | Relation | Canonical ref | Valid | Status | Steward | actions  |
| CWA-0003  | ...    | PKG7.TT.. | skos:closeMatch | ...    | from..| PROPOSED |       | [Accept][Reject] |
+ Unit conversion edges --------------------------------------------------------------------------+
| UCE-0001 | ppmw | P1 | 0.0001 | 8 ppmw * 0.0001 = 0.0008 P1 | #257 section 7                    |
+-------------------------------------------------------------------------------------------------+
```

### 6.6 Resilience

```
+ Open conditions --------------------------------------------------------------------------------+
| RECOVERY_GAP . MariaDB binlog . 27 sequence numbers missing . ERPNext write-backs paused        |
| VERIFICATION_DRIFT . model . mapped file changed after the last verified commit                 |
| Semantic release gate 5 is not passed in every engine. INCONCLUSIVE blocks the claim.           |
+ Service health -------------------------------+-------------------------------------------------+
| exe.dev (PPC VM)                              | omarchy-taekwondo.exe.xyz                       |
| API, PostgreSQL, NATS, Mosquitto, OTel, Bolt  | ERPNext, OpenMetadata, Twenty CRM, Relate writer|
+ Backup and restore tails -----------------------------------------------------------------------+
| Store | Source high-water | Shipped high-water | State                                          |
+ Formal model correspondence --------------------------------------------------------------------+
+ Semantic release gates: # | Check | pyshacl | Oxigraph SPARQL | Relate Cypher ------------------+
```

Every status on this screen is a mock value. The screen says so.

### 6.7 ICE diagnostics

```
| Read-only. OT levels 0 to 2 are one-way into PPC. This screen has no control that writes.       |
+ UNS hierarchy ------------------------+ Sparkplug B health ------------------------------------+
| PPC                                   | Edge node | State | Last NBIRTH | Sequence gaps         |
|   REFA                                +-------------------------------------------------------+
|     DHT                               + OPC UA health ----------------------------------------+
|       5A                              | Quality | Status code | Tags                           |
|         FI_5101 / PV                  | GOOD    | 0x00000000  | ...                            |
+ Tag-naming harmonization, six classes ----------------------------------------------------------+
| Class | Variation | Target share | Example native tag | Canonical tag | Mapped | UNRESOLVED    |
+ Unmapped and failing tags ------------+ Unit conversions --------------------------------------+
```

## 7. Prototype architecture and adapter ports

```
views (7 screens)  --->  adapters.ts (4 ports)  --->  mockServer.ts (rules)  --->  world.synthetic.json
                              |                                                        ^
                              +-- replace one port at a time with a live client        |
                                                                    buildWorldFixture.ts (code)
```

| Port | Ticket | What it returns |
|---|---|---|
| `WorldContractPort.bindContext` | WM2-01 (#264) | The bound site, branch, role and cutoff |
| `ServingGraphPort.graphProjection` | WM2-08 (#271) | A graph already filtered for the bound context |
| `ObservableBundlePort.snapshot`, `.record` | WM2-09a (#272) | Observable records, the five-stage chain, the six question states |
| `LiveBranchPort.compareBranches`, `.decideProposal`, `.decideCrosswalk` | WM2-10 (#273) | Branch comparison and decision outcomes |

Three screens also wait for tickets that have no port of their own yet. Crosswalk review and the release gates need WM2-03 (#266). The checkpoint state on the Branches screen needs WM2-04 (#267). The six tag classes on the ICE screen need WM2-05 (#268). Their records reach the screens through `ObservableBundlePort` in the mock.

No port binds a live endpoint. ADR-0099 says in a non-normative note that contract-mocked prototypes can proceed beside World Model v2 data generation, and that final API bindings wait for #264.

#264 (`WM2-01`) landed while this work was in review: pull request #281 merged at `2026-12-25T06:29:37Z` and added the canonical schemas under `schemas/v2/`. The contract types in `contracts.ts` were written against the draft of those schemas. The mock records are NOT_EVALUATED against the merged schemas: no test validates them. A read of the merged schemas found these points:

| Point | Merged `schemas/v2/` | Prototype mock |
|---|---|---|
| Provenance classes | The same five values | The same five values |
| Event and query clocks | Six `_utc` clocks on the event, plus `cutoff_utc` | The same six on each record, with `cutoff_utc` on the bound context |
| Proposal `authority_class` and `approval_tier` | `AUTO_EXECUTE`, `REQUIRE_APPROVAL`, `ESCALATE`, `PROHIBITED`; tier 1, 2 or null | Two of the four classes, `REQUIRE_APPROVAL` and `PROHIBITED`; tier 1, 2 or null |
| Three kinds of authorization | Three separate id lists: `access_grant_ids`, `release_authorization_ids`, `operational_permit_ids` | Three separate checks |
| Reason on a blocked receipt or step | One `blocked_reason` string or null | `blocked_reason_codes` (a list) on the receipt and `blocked_reason_code` on the step |
| `source_system` | Eleven values | The same eleven, plus `ppc_core` for records the mock server creates |
| Record shape | The canonical superset record and one schema per action record | An envelope with a free payload |
| Data split | No schema names a split | A `split` on every mock record |

The next step for the ports is to validate the mock action records against `schemas/v2/` and to rename the fields that differ. That work is not part of this change.

The mock server applies six rules before any byte reaches a screen:

1. It binds the cutoff. A request can lower it and cannot raise it past the branch head.
2. A record is visible when `ingested_at_utc <= cutoff_utc`.
3. Access Grants default to deny. An active `DENY` beats an active `ALLOW`. Validity is half-open. A revocation applies from its own instant.
4. `r25_holdout` records are excluded. The mock has no flag that includes them.
5. A branch sees its own records and its parent's records up to the fork instant.
6. A record that fails a rule is absent, a link to it is dropped, and a fixed slot returns `{"status":"UNRESOLVED"}` with no other key.

The fixture is the output of code. `fixture.test.ts` fails when `world.synthetic.json` differs from what `buildWorldFixture.ts` produces. Two figures come from #257: the Unit 5A lost profit opportunity of 1,979,059.40 dollars per day, and the 6.50 dollars per barrel penalty for CUST-07 at TERM-03. The recovered margin is 1,979,059.40 * 8 / 24 = 659,686.47 dollars. The spot-sale price and margin are prototype assumptions and carry the `SCENARIO_ASSUMPTION` class. The mock holds no `OBSERVED` value, because a public observation cannot be invented.

## 8. Verification checklist

Requirement checked: a reader sees only what their role may read on the bound branch at the bound cutoff, and nothing on a screen can act outside the approval rules. The people this protects are the approver who relies on the screen and the owner of any hidden record. The method is boundary tests on the pure decision functions and a search of every server response and every rendered page, plus a run in a real browser.

Commands run in `apps/web` on this branch:

| Check | Result |
|---|---|
| `npm run typecheck` | Pass |
| `npm test` (7 files, 85 tests, 74 of them new) | Pass |
| `npm run build` (production app) | Pass |
| `npm run prototype:build` | Pass |
| Browser run of all eight screens | No console error |

| Claim | Evidence | Result |
|---|---|---|
| Opaque `UNRESOLVED` denial | `UNRESOLVED` has exactly one key and is frozen. A denied id, a post-cutoff id and an id that does not exist return the same bytes. A stage with nothing to show renders the box and no id | Pass |
| Zero leaked payload bytes | For 8 roles on 4 branches at every cutoff choice, no id and no payload text of a record that was not admitted appears in the server response or in any of the 8 rendered screens | Pass, with one stated exemption (decision 7) |
| Zero post-cutoff leaks | No admitted record has `ingested_at_utc` after the bound cutoff. Canary strings in the delivery note, the invoice and the Release Authorization never appear | Pass |
| Zero `r25_holdout` records | The holdout canary never appears and `include_r25_holdout` is `false` in every binding | Pass |
| Zero hidden fields | The strings `hidden_truth` and `pearland-petroleum-hidden` occur nowhere in the fixture, a response or a page | Pass |
| No other branch's data | The Hurricane Harvey canary never appears on the live branch | Pass |
| UTC clock format | Only `YYYY-MM-DDTHH:MM:SS.ffffffZ` is accepted. Every `<time>` element on six screens carries that form | Pass |
| No browser clock or time zone | A scan of every prototype source file finds no `Date.now()`, no `new Date()` without an argument, no `toLocale*`, no `Intl`, no `getTimezoneOffset`, no local date getter and no `Math.random` | Pass |
| Daylight saving | Three fall-back days show the repeated hour with both offsets and `fold 1`. Three spring-forward days skip 02:00 to 03:00 | Pass |
| 60 second boundary | The event is absent at `13:04:00Z` and present at `13:04:20Z` | Pass |
| Maker-checker | The proposer cannot approve. The wrong role cannot approve. Only a person approves | Pass |
| Expiry | A proposal past `expires_at_utc` on the logical clock is `EXPIRED` and has no control | Pass |
| No OT write | No proposal targets `ot_historian`. A `PROHIBITED` proposal has no write target and no approve control. The ICE screen has no button, input or select | Pass |
| Three authorizations stay separate | Each has its own check, panel and state. A reader without the grant sees `UNRESOLVED` for that check only | Pass |
| Graph filtered before the browser | Relate WASM holds exactly the admitted nodes and relationships. A write query is rejected and changes nothing | Pass |
| Deep links keep context | Every context-taking link carries `site_id`, `branch_id` and the bound `cutoff_utc`. No link carries a role, an actor or a grant | Pass |

Found while testing and fixed: an Option's "evidence against" text told a Credit Manager that the lot was on `QUALITY_HOLD`, although that reader may not read lab records. The Option record was admitted, and it restated a fact from another domain. Each evidence statement now carries the id of its basis record, and the server drops a statement when the reader may not see that record. A blocked write-back receipt had the same fault and now carries a reason code and a link to the cause.

Found on a second read of the code and fixed, each with a test that fails without the fix:

- A decided Crosswalk Assertion named the current reader as its steward. It now names the steward who decided.
- A Crosswalk decision showed at past cutoffs and on other branches, and the server accepted one in a past view. A decision is now stamped with its branch and the branch's logical clock, and the server refuses one that is not made at the branch head.
- The write-back path counted any link from a Release Authorization to the lot as a release. It now requires the `RELEASES` link, as the authorization check does.

Also fixed, without a test: a late answer to a decision or a branch comparison could replace the view of a newer context; the hand-off panel stayed open after a context change; a failed load of the graph engine left the explorer waiting; and graph nodes could not be reached by keyboard.

Not run, and why:

- The Playwright suite. It covers the production app, which this work does not change.
- Any check against a live backend. None exists for World Model v2.
- A keyboard and screen-reader pass. NOT_EVALUATED.

The results of the full `scripts/check.sh` run and of the independent review are recorded in the pull request for this work.

## 9. Decisions for the owner

The owner answered all nine on 2026-12-25 and selected "agree with the recommendation" for each. Every note field was empty. [ADR-0101](../../../docs/adr/0101-ppc-core-app-ux-design-decisions.md) is the record, and the owner's form answers are saved in `docs/adr/answers/2026-12-25-ppc-core-app-ux-design-review.md`.

The first six affect what gets built. The last three are rules the prototype had to choose to pass its own leak test.

The "Recommendation agreed" column gives the line the answer form showed, which is what the owner agreed with.

| # | Decision | Recommendation agreed | Owner's answer | Why it matters |
|---|---|---|---|---|
| 1 | ICE diagnostics inside `apps/web`. ADR-0100 allows the view in `apps/web`, EDI or the TAR twin | Land ADR-0100 before the ICE screen is built, and confirm `apps/web` as the place for the view | Agree with the recommendation | ADR-0100 merged in pull request #282 at `2026-12-25T03:08:23Z`, so the condition is met |
| 2 | Does Backcasting embed ECE screens or link to a separate ECE app | Link | Agree with the recommendation | It sets how many applications a reader moves between. ADR-0099 gives ECE its own application |
| 3 | How `branch_id` and `cutoff_utc` reach a sibling app | The link carries them as a request and the target binds its own context | Agree with the recommendation | A cutoff in a URL that the target trusts is a way around the cutoff |
| 4 | What happens to today's seven tabs | Keep the current app until the new screens reach the same coverage | Agree with the recommendation | Removing them early loses 13 Playwright tests of coverage |
| 5 | The five stage names on screen | ADR-0098 names, with the brief's wording as subtitles | Agree with the recommendation | The brief and the ADR name the stages differently |
| 6 | How live-branch records in April to June 2028 relate to the `r25_holdout` split | Treat live-branch records as their own split and keep `r25_holdout` closed | Agree with the recommendation | The live story sits inside the holdout months |
| 7 | May a Crosswalk Assertion show the canonical identifier of a record the steward cannot read | Yes, the identifier only | Agree with the recommendation | This is the one exemption in the leak test |
| 8 | What does an approver see when a write-back is blocked by a cause in a domain they cannot read | A reason code on the step, and the cause record only if the reader may see it | Agree with the recommendation | It decides how much a receipt reveals |
| 9 | Are evidence statements on an Option admitted one at a time with their basis record | Yes | Agree with the recommendation | Without it a derived record restates hidden facts |

Two actions were in this section's earlier, longer recommendations and not in the form line. They are not decided:

- Decision 3: move to an opaque handle issued by the server before real access control exists.
- Decision 4: retire the Evidence, Backcast and Telemetry tabs in favor of links once the new screens reach the same coverage.

A Wayfinder map is needed before the build starts. #257 defers these screens to a separate track, and I found no map or tickets for the PPC part of it.

## 10. Assumptions and unknowns

- The grant scope names (13 values in `contracts.ts`) are a mock vocabulary. WM2-02 owns the real one.
- The baseline branch id `wm2-baseline` is a placeholder.
- The prototype has 8 personas, one for each of 8 of the 9 roles in `schemas/v2/workforce_v2_role.schema.json`. It has none for VP Supply and Operations. The full roster is larger.
- The `IDENTITY_STEWARD` persona is SYNTHETIC. Real ownership under ADR-0056 stays `OWNER_PENDING`.
- A revoked grant stops applying to every view whose cutoff is at or after the revocation. Views at an earlier cutoff keep it. This reading of "non-retroactive" needs confirmation against ADR-0093.
- ERPNext links use the version 15 route `/app/<doctype>/<name>`. Version 16 moved the prefix to `/desk` [61]. The prefix must be a setting.
- OpenMetadata links use `/table/<fqn>/lineage`, taken from the UI route constants [62]. No documentation page confirms it.
- Whether ERPNext can enforce a cutoff is NOT_ESTABLISHED. Links to it therefore carry no cutoff, and the hand-off panel says the page can show later changes.
- The catalog table names in `siblings.json` are invented.

## Sources


Market:

- [1] https://aspentech.com/-/media/aspentech/home/resources/brochure/pdfs/fy25/q4/at-4244_aspen_unified_brochure_v15_0525.pdf
- [2] https://www.aveva.com/en/products/unified-supply-chain/
- [3] https://www.aveva.com/content/dam/aveva/documents/perspectives/white-papers/WhitePaper_ScheduleAI.pdf.coredownload.inline.pdf
- [4] https://blog.lnsresearch.com/kbc-introduces-petro-sim7
- [5] https://web-material3.yokogawa.com/1/31646/files/rd-te-r06401-008.pdf
- [6] https://process.honeywell.com/content/dam/process/en/products/hce/honeywell-forge-production-intelligence/documents/hon-ia-honeywell-forge-production-intelligence-pin.pdf
- [7] https://help.sap.com/docs/SAP_S4HANA_ON-PREMISE/9609b5f9e9304ef6850945b359a1f5d4/b7a0cf535b804808e10000000a174cb4.html
- [8] https://blogs.sap.com/2020/12/16/sap-traders-and-schedulers-workbench-an-overview-of-is-oil-logistics-solution-for-oil-movements
- [9] https://www.palantir.com/platforms/foundry/digital-twin
- [10] https://www.cognite.com/en/industries/downstream-energy
- [12] https://demandlabs.io/blog/refinery-scheduling
- [13] https://www.mckinsey.com/industries/oil-and-gas/our-insights/improving-refinery-margins-through-value-chain-optimization
- [14] https://blog.lnsresearch.com/aspentech-ups-the-ante-again-with-aspen-unified
- [15] https://www.hydrocarbonprocessing.com/news/2026/06/digital-exclusive-margin-left-on-the-table-the-hidden-cost-of-supply-chain-capability-gaps-in-hydrocarbon-processing-part-1/
- [16] https://hydrocarbonprocessing.com/news/2026/07/digital-feature-margin-left-on-the-table-the-hidden-cost-of-supply-chain-capability-gaps-in-hydrocarbon-processing-part-2
- [18] https://www.hydrocarbonprocessing.com/sponsored-content/honeywell/2017/march/integration-the-next-frontier-in-supply-chain-production-management


Graph and point-in-time views:

- [20] https://research.ibm.com/publications/search-show-context-expand-on-demand-supporting-large-graph-exploration-with-degree-of-interest
- [24] https://cambridge-intelligence.com/blog/hairball-effect-in-graph-visualization/
- [26] https://docs.open-metadata.org/v2.1.x/how-to-guides/data-lineage/explore
- [30] https://docs.datahub.com/docs/features/feature-guides/lineage
- [31] https://martinfowler.com/articles/bitemporal-history.html


Human approval:

- [34] https://docs.github.com/en/copilot/concepts/security-governance-and-network-settings/risks-and-mitigations
- [35] https://palantir.com/docs/foundry/logic/aip-logic-integration-automate
- [36] https://docs.oracle.com/en/cloud/saas/human-resources/faucf/define-the-due-date-and-expiration-policies-for-workflow-tasks.html
- [39] https://arxiv.org/abs/2006.14779
- [40] https://arxiv.org/abs/2302.12389
- [41] https://arxiv.org/abs/2102.09692
- [42] https://arxiv.org/abs/2212.06823
- [45] https://www.hse.gov.uk/pubns/priced/hsg250.pdf
- [47] https://github.com/langchain-ai/agent-inbox
- [48] https://openai.github.io/openai-agents-python/human_in_the_loop/
- [49] https://www.anthropic.com/engineering/claude-code-auto-mode
- [51] https://pubmed.ncbi.nlm.nih.gov/16357358


Navigation between applications:

- [53] https://hl7.org/fhir/smart-app-launch/scopes-and-launch-context.html
- [54] https://www.rfc-editor.org/rfc/rfc9126.html
- [56] https://cheatsheetseries.owasp.org/cheatsheets/Insecure_Direct_Object_Reference_Prevention_Cheat_Sheet.html
- [58] https://docs.stripe.com/sandboxes/dashboard/manage
- [61] https://github.com/frappe/frappe/wiki/Migrating-to-version-16
- [62] https://raw.githubusercontent.com/open-metadata/OpenMetadata/main/openmetadata-ui/src/main/resources/ui/src/constants/constants.ts
