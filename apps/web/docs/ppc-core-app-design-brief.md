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
| Context | A branch select that is disabled outside comparison mode. A cutoff select with two early views and up to two comparison times, all constants in the browser. Scenario C has its own select with four more | `src/App.tsx` (`EARLY_CHOICES`), `src/comparisonCutoffs.ts`, `src/components/ScenarioCPanel.tsx` (`SCNC_CUTOFFS`) |
| Graph | `@relate/relate-wasm` in a Web Worker with a read-only guard | `src/lib/relateEngine.ts`, `src/workers/relate.worker.ts` |
| Approvals | A policy queue on the v1 proposal shape | `src/components/PolicyQueue.tsx` |
| Tests | 11 unit tests and 16 Playwright tests. `e2e/workspace.spec.ts` has 15, three of them from one loop, and `e2e/qualification-log.spec.ts` has one | `src/**/__tests__`, `e2e/` (`npx playwright test --list`) |

Three parts are worth keeping as they are: the read-only Cypher guard, the worker isolation for the graph engine, and the request counter in `App.tsx` that drops a late response for an earlier scope.

### Gap list

Each gap names the document that sets the requirement.

| # | Gap | Requirement source |
|---|---|---|
| 1 | No screen follows one event from the plant to a commercial Option. The app answers Scenario A questions, not the central question. | `README.md` mission; ADR-0098 five-stage chain |
| 2 | The story is fixed at June 2026. World Model v2 puts "now" at `2028-04-01T05:00:00Z`, the Unit 5A turnaround start. | #257 |
| 3 | No `Branch` controls. A reader cannot see a checkpoint, a fork point, the write-back state or a comparison between branches. | #257; ADR-0098 |
| 4 | The cutoff is a choice among constants in the browser. Nothing shows that the server binds it, and no control states the 60 second delivery boundary. | #257 clocks; ADR-0093 |
| 5 | The policy queue creates identifiers from `Date.now()` in four places. Expiry and causal order must come from the branch's logical clock. | `PolicyQueue.tsx:54,76,96`, `InvestigationsPanel.tsx:44`; #257 |
| 6 | Fourteen number formats use `toLocaleString`. Thirteen use the browser's default locale, so two readers can see different digits for one value. The fourteenth passes `en-US`. | `ComparisonOverview.tsx` (9), `ScenarioCPanel.tsx` (3), `RelateExplorer.tsx` (1); `DecisionPanel.tsx:70` passes `en-US` |
| 7 | `Access Grant`, `Release Authorization` and `Operational Permit` do not appear as three separate things. | `GLOSSARY.md`; ADR-0093 |
| 8 | No `IDENTITY_STEWARD` screen for `Crosswalk Assertion` review or for `UNRESOLVED` identity conflicts. | ADR-0097; ADR-0056 |
| 9 | No view of `RECOVERY_GAP`, `VERIFICATION_DRIFT`, the eight semantic release gates or host health. | ADR-0096; ADR-0097 |
| 10 | No link leaves the app. ERPNext, OpenMetadata and the sibling applications are not reachable from a record. | ADR-0096 system roles; ADR-0099 |
| 11 | The explorer asserts that every node carries the `POTENTIAL_EXPOSURE` badge and ships HCU 4B preset queries. Both are specific to the v1 graph package. | `src/lib/relateEngine.ts` (`assertPackageBadgeInvariants`, `PRESET_CYPHER_QUERIES`) |
| 12 | The Evidence tab, and the Backcast panel inside the overview tab, cover ground that ADR-0099 gives to the ECE and Backcasting applications. The Telemetry tab overlaps the ICE diagnostics that ADR-0100 places in a lightweight read-only view. | ADR-0099; ADR-0100 |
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

1. One record chain from a turnaround event to ranked commercial Options. The design goal is that each record opens in its system of record. The prototype does not meet that goal, and "Known limits of the prototype" in section 8 lists what is missing.
2. The same chain at any past cutoff, with the server deciding what was visible then.
3. The same chain for each role. A record the reader may not see is left out, with no count and no name. Section 8 says what the tests check about this and what they do not.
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
| Put the source record one click from each value | Vasconcelos et al. 2023 [42] | A hand-off on the record types that have a target application. Section 8 lists the record types that have none |
| Give each authorization type its own panel | HSE HSG250 [45]. Applying it to data access and lab release is an inference | Three bordered panels |
| Carry context in the link as a request, bind it on the target's server | SMART on FHIR [53]; OAuth PAR [54]; OWASP [56] | Hand-off dialog, no role and no actor in any link |
| Show a persistent banner when the user is not in the real environment | Stripe sandbox banner [58] | SYNTHETIC ribbon and branch flag |

Two failure figures set the tone for the approvals screen. Claude Code users accept 93% of permission prompts (Anthropic, 2026) [49]. Clinicians override 49% to 96% of drug safety alerts (van der Sijs et al., 2006) [51]. The queue therefore shows few items, and each one carries the evidence against it.

## 3. Mission Traceability Matrix

Every screen must help answer the central question: "An event occurred. What changed, what performance is at risk, why, what should PPC do, and what can PPC learn from the outcome?"

Test names refer to `apps/web/src/prototype/__tests__/`, and each name is quoted in full. A criterion with a test is checked today against the mock. The same criterion must hold against the live adapters. The "Hand-off" column names the applications that a record card offers. Only the TAR twin has an address, so every other hand-off shows the target path and offers no open action.

### The six parts of the central question

| Part | Screen | Live data source (after the named ticket) | Mock stand-in | Hand-off | Acceptance criteria | Test today |
|---|---|---|---|---|---|---|
| 1. An event occurred | Mission Command, stage 1 | TAR/P6 and CMMS events on NATS subject `ppc.v2.<branch_id>.<source_system>.<event_type>.v1`, through the outbox and inbox (WM2-10). Served by the PPC API | `EVT-TAR5A-0001`, `CMMS-CONF-0001`, `OTOBS-FI5101-0001`, `OP-LOTO-5A-0031` | TAR twin, ECE and OpenMetadata for the event. TAR twin for the CMMS confirmation and the permit. None for the OT observation | The event is returned only when `ingested_at_utc <= cutoff_utc`. At `13:04:00Z` it is absent, at `13:04:20Z` it is present. The question strip says "An event occurred" only to a reader who is admitted to an event | `governance.test.ts`, "holds the 60 second boundary: delivered at or before the cutoff, ingested after it, stays invisible" and "says an event occurred only to a reader who is admitted to an event" |
| 2. What changed | Mission Command, stages 2 and 3 | `Asset Availability` and `POTENTIAL_EXPOSURE` in Relate (WM2-08). LP and CP-SAT revisions, movements and lots in Delta and DuckDB (WM2-09a). Lots and assays from LIMS | `AA-5A-0001`, `LPRUN-0412-R2`, `SCHED-REV-0007`, `MOV-0412-01`, `LOT-5A-0412`, `ASSAY-5A-0412-A` | OpenMetadata for the availability record, the movement and the lot. ECE for the assay. None for the LP run or the schedule revision | Stages 2 and 3 show the admitted records. The test reads the six record cards of the two stages for the Refinery Operations Manager. It checks the listed values, and it checks that each card carries the provenance class of its own record. A stage with no admitted record shows `UNRESOLVED` with no count, no name and no record id | `screens.test.tsx`, "renders stages 2 and 3 from the admitted records, each with its values and provenance" and "gives an UNRESOLVED stage no count, no name and no record id" |
| 3. What performance is at risk | Mission Command, stage 4 | `Available-to-Promise` and `Margin-at-Risk` in the Delta KPI store. Sales orders, delivery notes and invoices in ERPNext | `ATP-TERM03-0412`, `MAR-5A-0412`, `SO-LIVE-0007`, `MERUN-0412-01` | ERPNext and OpenMetadata for the sales order. OpenMetadata for the Available-to-Promise record. OpenMetadata and Backcasting for the margin record | Every finance reader gets the exposure figure with its provenance class. The formula shows only to a reader who may see both of its inputs, the LP run and the event. Any other finance reader gets the figure alone. The figure is a prorated planning exposure, and no field or label calls it a recovered amount. The ERPNext hand-off names the doctype and the native name and carries no PPC context. No record ingested after the bound cutoff is returned | `fixture.test.ts`, "derives the prorated planning exposure from the LP figure in #257"; `screens.test.tsx`, "prints the exposure figure with its provenance and the formula the fixture test checks" and "names the margin figure for what it is and holds no field or label that calls it recovered"; `links-and-graph.test.tsx`, "links an ERPNext record by doctype and native name, with no PPC context"; `leak.test.tsx`, "shows the calculation on the screen only when the server returned it, and says nothing otherwise" and "returns no record ingested after the bound cutoff, no r25_holdout record and no split field" |
| 4. Why | Context Explorer | Relate v1.4.0 serving graph projection, filtered by branch, cutoff and `Access Grant` before it reaches the browser (WM2-08, #271) | Graph built from admitted records only, loaded into `@relate/relate-wasm` | From the selected record's card: EDI for equipment and lines, ECE for the event, the assay and an Option, OpenMetadata for lineage | The server sets the state of this question from the links among all the records the reader is admitted to. A connecting chain gives `RELATED_RECORDS`, and no chain gives `UNRESOLVED`. The state is never `ANSWERED`, because a link shows that two records are related and does not show that one caused the other. The Explorer draws 25 record types and looks for its related records among those alone, so the strip and the Explorer can differ (section 8, known limits). The graph the browser receives holds none of the hidden ids. A record that the reader opens from another screen stays selected, also when the graph does not draw its type | `screens.test.tsx`, "calls the result related records, for a reader who may see all of it" and "never offers a path from the event to the margin, and never marks Why as ANSWERED"; `links-and-graph.test.tsx`, "gives a reader with fewer grants a smaller graph that holds none of the hidden ids"; `screens.test.tsx`, "keeps an admitted record selected and shows its card when the graph does not draw its type" |
| 5. What should PPC do | Mission Command, stage 5, and Approvals | Ranked commercial `Option` records (ADR-0098). `action_proposal`, `action_authorization` and `action_receipt` on the v2 schemas (WM2-01, WM2-10) | `OPT-0412-1..3`, `PROP-0412-01..06` | None in the ranked Options table or in a row of the approvals queue. OpenMetadata, Backcasting and ECE for an Option that shows as a record card in the Explorer. Backcasting for a proposal there and for an Instruction | The server creates an Instruction only after a person with the role the policy table names approves and the write-back executes. It returns an Instruction only together with its executed receipt. An approval whose write-back is blocked does not answer the question. The text beside the question names an Instruction the reader may see. Otherwise it says that none is visible to this role at this cutoff. The proposer cannot approve. A `PROHIBITED` proposal has no approve control, and an `EXPIRED` proposal has no decision control | `governance.test.ts`, "issues an Instruction only after a person with the right role approves and the write-back executes", "returns an Instruction only together with its executed receipt" and "blocks the proposer from approving the same proposal, whatever the letter case of the actor id"; `screens.test.tsx`, "does not answer what PPC should do with an approval whose execution is blocked", "names an Instruction the reader may see in the question strip, and says not visible to a reader who may not see it", "offers no approve control for a PROHIBITED, self-proposed or case-variant self-proposed proposal" and "offers no decision control on the expired proposal and says why (F10)" |
| 6. What can PPC learn | Mission Command question strip | Outcome reviews and `R01` to `R27` reconstruction in the Backcasting app. The `r25_holdout` split stays excluded | No outcome record exists. The state is `UNKNOWN` for a reader with finance access and `UNRESOLVED` for any other reader | None from the question strip. The strip names the Backcasting app in text and has no control that opens it | With finance access and no outcome record the state is `UNKNOWN`. Without finance access it is `UNRESOLVED`. No `r25_holdout` record is returned | `leak.test.tsx`, "separates UNKNOWN from UNRESOLVED for the last question" and "an r25_holdout record is never admitted, and its twin in another split is" |

### Sibling repository missions

| Repository | Mission | What the core app does for it | Context that travels | Acceptance criteria | Test today |
|---|---|---|---|---|---|
| `pearland-petroleum-corporation` (`apps/web`) | Root world model, live headless integration, the operational-to-commercial chain, human approval, the context explorer | Seven screens in section 6, plus a sibling map | Bound here: site, branch, role, cutoff | Every screen shows the SYNTHETIC label and the bound context. The context bar shows the server-bound cutoff on every screen | `links-and-graph.test.tsx`, "labels every screen SYNTHETIC and shows the bound context"; `clock.test.ts`, "shows the server-bound cutoff in the context bar of every screen, for a past and a lowered request" |
| `tar-twin-frozen-worklist-demo` | Turnaround digital twin | Hand-off from the event, the CMMS confirmation and the permit | `site_id`, `branch_id`, `cutoff_utc` as a request | The hand-off gives `https://tar-frozen-work-list.exe.xyz/twin/` with all three values. It is the only hand-off with an open action | `links-and-graph.test.tsx`, "gives a real address only where a repository records one"; `screens.test.tsx`, "offers the open action only for an address a repository records" |
| `downstream-backcasting` | Point-in-time decision reconstruction, `Option` against `Instruction`, variance against recoverable margin | Hand-off from the margin record, and from an Option, a proposal or an Instruction that shows as a record card | Same three values | The hand-off carries the bound cutoff, not the requested one | `links-and-graph.test.tsx`, "uses the bound cutoff, not the requested one, when the server lowered it" |
| `enterprise-context-engineering` | Company-agnostic unstructured evidence | Hand-off from the event, the assay and an Option that shows as a record card. No ECE screen is rebuilt here | Same three values | No ECE code or data is imported into `apps/web` | No test. Review of imports in `src/prototype/` |
| `industrial-context-engineering` | ISA-95 harmonization to a unified namespace | Read-only ICE diagnostics screen | None. The data comes through the PPC API | A page that shows ICE records has one button, which opens the Crosswalk review, and no input, select, text area or form. A reader with no ICE record gets one `UNRESOLVED` box and no button | `screens.test.tsx`, "has no write control in its body: one button that opens the Crosswalk review, and no field" and "shows the Open Crosswalk review button only on a page that shows ICE records" |
| `engineering-drawing-intelligence` | DEXPI and P&ID explorer | Hand-off from equipment and line records | Same three values | The core app shows connectivity only and hands off for the drawing | `links-and-graph.test.tsx`, "offers each chain record the applications that own its detail" |
| `enterprise-performance-model` | Ontology release `downstream-ontology-1.0.1` | Release name in the ribbon. Gate status on the Resilience screen | Release name only | All eight gates show a status per engine. A gate that is not passed in every engine raises an open condition | `links-and-graph.test.tsx`, "shows each gate's state per engine and warns that gate 5 is not passed in every engine" and "shows all eight semantic release gates and both open resilience conditions" |
| `enterprise-people-graph` | HR and talent, outside the `workforce_v2` slice | Entry in the sibling map only | None | No people-graph data appears in the core app | No test. Review of the fixture |

Addresses for Backcasting, ECE, EDI, EPM, EPG, ERPNext and OpenMetadata are NOT_ESTABLISHED. No repository read records a base URL for the user interface of any of them. ADR-0096 names the shared host for ERPNext, OpenMetadata and Twenty CRM, `omarchy-taekwondo.exe.xyz`. A host name is not a route that a browser can open, so the prototype links to none of them. For each one the hand-off dialog shows the target path and the carried context and offers no open action. The sibling map previews each hand-off with an example record. The ERPNext preview uses the doctype Sales Order, so its path is complete. Test: "returns no link with a placeholder left in its path, and previews a complete example path for every application".

ERPNext and OpenMetadata have local default ports. The opt-in Compose overlay `infra/docker-compose.wp7c-enterprise.yml` (ADR-0080) publishes ERPNext on `127.0.0.1:8080` and OpenMetadata on `127.0.0.1:8585`. Those are the defaults on a developer's own machine, and a variable can change each one. They are not a deployment address, so the prototype does not link to them.

## 4. Information architecture

```
PPC core app
|
+-- Shared context bar (every screen): site, branch, role, requested cutoff, server-bound cutoff
|
+-- 1 Mission Command        the six questions, the five-stage chain, three figures, ranked Options, Instructions
+-- 2 Context Explorer       start point, neighborhood, records related to an event and the margin, read-only Cypher
+-- 3 Branches               branch list, checkpoint and write-back state, read-only comparison
+-- 4 Approvals              proposals, three authorizations, evidence, decision trail
+-- 5 Crosswalk review       identity conflicts, Crosswalk Assertions, unit conversion edges
+-- 6 Resilience             open conditions, host health, backup tails, model drift, release gates
+-- 7 ICE diagnostics        namespace tree, Sparkplug B, OPC UA, six tag classes, identity state of native tags
+-- Sibling apps             who owns what, and the hand-off for each
```

Rules that hold on every screen:

1. The address holds the screen, the site, the branch and the requested cutoff: `#/<screen>?site_id=...&branch_id=...&cutoff_utc=...&focus=...`. It never holds the actor. The prototype keeps the role in memory and ignores an actor that someone writes into a link. A link from one person to another opens the same screen, branch and cutoff under the receiver's own role and grants.
2. The server binds the context again on every call, from the site, the branch, the actor and the requested cutoff. When it refuses any of them, the app shows one `UNRESOLVED` state. That state names no cause and shows no site, branch, role, cutoff or record.
3. Changing branch, role or cutoff removes the previous screen's data in the same step that starts the new request. A late answer for the old context is dropped. The Explorer's Cypher console applies the same rule to its own answers. An edit of the query clears the shown answer, and a reply for an older query is dropped.
4. A record card is the same everywhere: title, id, type, source system, provenance badge, facts, clocks, links and "Show in explorer". A hand-off appears only on a record type that has a target application.
5. A list omits what the reader may not see and gives no count of it. A fixed slot, such as a chain stage or an authorization check, shows `UNRESOLVED`.
6. Where a screen has nothing to show, it says "not visible to this role at this cutoff". It never says that a record does not exist.
7. Role in the prototype is a sign-in stand-in. In the live app the server takes the role from the session, and no control changes it.

The prototype has these links between screens:

- Every record card has "Show in explorer". The decision trail on Approvals uses record cards, so each trail record opens in the Explorer. The graph draws no receipt and no write-back step. The Explorer shows such a record as a card with a note, and it draws the graph around the first visible event.
- An Option row on Mission Command has "Review proposal", which opens Approvals, when the reader may see a proposal for that Option.
- The ICE screen has one button, "Open Crosswalk review", on a page that shows ICE records.
- The navigation bar reaches every screen.

## 5. Shared context bar

```
+----------------------------------------------------------------------------------------------------+
| SYNTHETIC contract mock. PPC is a fictional company. Bundle 0.0.0-mock.1 . r25_holdout excluded     |
+----------------------------------------------------------------------------------------------------+
| PPC  | Site          | Branch               | Role                 | Requested cutoff (UTC)        |
|      | Refinery A  v | live-forward-01     v| Commercial Manager v | 2028-04-02 15:30:00Z  v       |
|      +--------------------------------------------------------------------------------------------+
|      | SERVER-BOUND CUTOFF  2028-04-02 15:30:00Z                                                   |
|      | site 2028-04-02 10:30:00 -05:00 . branch head        [ Not the baseline: live forward ]    |
+====================================== colored line by branch kind =================================+
```

| Element | Behavior |
|---|---|
| Site | One site today. The control stays so that the context has four parts on screen |
| Branch | Changes the branch and sets the cutoff to that branch's head. The control lists branch ids. Every reader receives the branch ids and labels, so each one holds the branch kind and a number and nothing else. The live branch is `live-forward-01`, labelled "Live forward 1". Section 7 compares this id with the one that ticket #273 names |
| Role | Prototype stand-in for sign-in. The app keeps the role in memory and never writes it into the address |
| Requested cutoff | What the reader asks for. Each choice shows the time, and the only labels are "World checkpoint" and "Branch head", so a label describes no record. A cutoff that came from a link and is not among the choices shows "from link" |
| Server-bound cutoff | What the server granted. The server lowers a request that is later than the branch head and says so. It never raises one |
| Site time | America/Chicago with an explicit offset, computed from a fixed transition table. `fold 1` marks the repeated hour on a fall-back day. Outside the modeled timeline the bar says "site time not modeled" |
| Branch flag | Shown on every branch that is not the baseline. The line under the bar changes color by branch kind |
| Past view | When the cutoff is before the branch head, the bar says "past view, read-only" and every decision control is replaced by the reason |
| Context not bound | Before the server answers, the frame keeps the SYNTHETIC ribbon and shows "Binding context" and "Waiting for the server". After a refusal it shows `UNRESOLVED` with two buttons, "Try again" and "Open the default context". In both states it shows no site, branch, role, cutoff or record |

Every instant is a canonical UTC string, `YYYY-MM-DDTHH:MM:SS.ffffffZ`. The code compares instants as whole microseconds. No code path reads the browser clock or the browser time zone. The server refuses a cutoff in any other form, and the app then shows the `UNRESOLVED` state.

## 6. Wireframes

These are low-fidelity. The prototype implements each one.

### 6.1 Mission Command

```
+ The central question at this cutoff ---------------------------------------------------------------------+
| [1 An event occurred] [2 What changed] [3 At risk] [4 Why]           [5 What to do]  [6 What to learn]   |
|   ANSWERED              ANSWERED         ANSWERED    RELATED_RECORDS   OPTIONS_ONLY    UNKNOWN            |
| UNKNOWN: evidence you may read cannot answer this yet. Checked: ... It would be answered by: ...          |
+ Operational-to-commercial chain -------------------------------------------------------------------------+
| (1) Event      | (2) Availability  | (3) Re-schedule,  | (4) Commercial     | (5) Options,              |
|                |     and exposure  |     moves, lots   |     and margin     |     Instructions          |
| [record card]  | [record card]     | [record card]     | [record card]      | 3 ranked Options below    |
| [record card]  |                   | [record card]     | [record card]      |                           |
| or             |                   | or                |                    |                           |
| //UNRESOLVED// |                   | //UNRESOLVED//    |                    |                           |
+ Three figures that answer different questions -----------------------------------------------------------+
| Gross planning exposure | Estimated value of each Option, taken alone | Booked outcome                   |
| $659,686.47 DERIVED     | one line per Option, with its class         | UNKNOWN or UNRESOLVED            |
+ Ranked Options ------------------------------------------------------------------------------------------+
| Ranking basis: SCENARIO_ASSUMPTION, with the Options' own note                                           |
| Rank | Option and its terms | Estimated value of this Option | Authority | Evidence for                 |
|      |                      |                                |           | Evidence against | [Review proposal] |
+ Instructions issued -------------------------------------------------------------------------------------+
| "No Instruction is visible to this role at this cutoff", or record cards                                 |
+----------------------------------------------------------------------------------------------------------+
```

The strip above is the view of a reader who may see every record, at the branch head, before any decision. The states follow these rules:

- The first label reads "An event occurred" only for a reader who is admitted to an event. Any other reader sees "No event is visible to this role at this cutoff".
- "Why" shows `RELATED_RECORDS` when links among the admitted records connect an event and the margin record. Otherwise it shows `UNRESOLVED`. It never shows `ANSWERED`.
- "What should PPC do" shows `UNRESOLVED` when no Option is visible. It shows `OPTIONS_ONLY` when Options are visible and no visible Instruction answers one of them. It shows `EXECUTION_BLOCKED` after an approval whose write-back is blocked. It shows `ANSWERED` only when the reader may see an Instruction for a proposal that carries a visible Option.
- The text beside that state follows the records the reader is admitted to. It names an Instruction the reader may see, whatever the state. Otherwise it says "No Instruction is visible to this role at this cutoff". It never says that no Instruction is issued.
- "What can PPC learn" shows `UNKNOWN` to a reader with finance access, because no outcome record exists. It shows `UNRESOLVED` to any other reader.

The three figures answer different questions, and the screen never adds them. The gross planning exposure is the margin record's prorated figure. Each Option's estimate stands alone, because Options are alternatives. No booked outcome exists in the fixture. Each figure has its own `UNRESOLVED` or `UNKNOWN` state for each reader.

An Option row states the Option's quantity, location, time window, release basis and supply basis. A term that restates another record names that record as its basis, and a reader who may not see the basis gets `UNRESOLVED` for the term. The time window of the reschedule Option is the Option's own term: 6 hours before the due time of the sales order. It names the order, so the order is its basis. The spot-sale Option states three things as NOT_ESTABLISHED: its supply beyond the Available-to-Promise figure, its release basis and the split of stock between the customer commitment and the spot sale. It says beside its estimate that the estimate assumes the full quantity. Each evidence statement says only what its basis record holds. The "Review proposal" control appears only when the reader may see a proposal for that Option. Otherwise the row says "No proposal is visible to this role at this cutoff."

Stage names follow ADR-0098. The brief that started this work names the stages differently, so its wording appears as a subtitle under four of the five titles (section 9, decision 5). That brief names no stage for asset availability and exposure, so stage 2 has no subtitle. The mapping of its wording to stages is the author's reading.

### 6.2 Context Explorer

```
+ Interactive Enterprise Context Explorer --------------------------- [Relate WASM: N nodes] -----+
| Note: this graph holds only what your role may read on this branch at this cutoff. A chain of   |
| links can end where your access ends, and the view does not say where. Links show that records  |
| are related. They do not show that one caused another.                                          |
| Find a start point [ id, name, type ]  Start point [ Event . EVT-TAR5A-0001 v ]  Hops [2 v]     |
| [ Show records related to an event and the margin ]                                             |
| +-----------+-----------+------------------+-------------------+--------------------------+     |
| | Event/OT  | Asset     | Schedule, move,  | Commercial record | Margin, Option, decision |     |
| | [node]--->| [node]--->| [node]---------->| [node]----------->| [node]                   |     |
| | [node]    |           | [node]           |                   | [node]                   |     |
| +-----------+-----------+------------------+-------------------+--------------------------+     |
| Showing M of N visible records.                                                                 |
| Record | Type | Name | Provenance                (the same records as a table)                  |
+ Selected record ------------------------------+ Read-only Cypher console ----------------------+
| [record card with clocks and links]           | [preset] [preset] [preset]                      |
|                                               | [ MATCH ... ]   [Run query]   rows or error     |
+-----------------------------------------------+-------------------------------------------------+
```

The button shows the records on a shortest chain of links between each visible event and the margin record. The screen calls the result related records. Two events that share an asset both appear, although only one changed the schedule. When no visible record connects the two ends, or an end is not admitted, the screen shows `UNRESOLVED` and the button stays enabled.

The related records come from the 25 record types the graph draws. The state of "Why" on Mission Command comes from all admitted records, so the two can differ.

A record that the reader opens from another screen stays selected and shows its card. When the graph does not draw its record type, a note says so. When the graph has nothing to draw, the graph panel alone shows `UNRESOLVED`, and the selected record and the console stay. An edit of the query clears the shown answer.

### 6.3 Branches

```
+ Branches ---------------------------------------------------------------------------------------+
| Branch               | Kind          | Parent and fork        | Tier | Head       | [Switch]    |
| live-forward-01      | LIVE_FORWARD  | wm2-baseline at T-0    | C    | ...15:30Z  | ACTIVE      |
+ Checkpoint and write-back state ----------------------------------------------------------------+
| (one card for each status record the reader may see at the bound cutoff)                        |
| live-forward-01 . checkpoint at <UTC time>                        ACTIVE_HEADLESS               |
| checkpoint manifest 4d7a...   kernel SEALED  resource queue SEALED  subledger SEALED  inbox ... |
| headless write-back: STAGING_LEDGER_ONLY . 2 staged draft(s)                                    |
| [Promote to baseline (not available here)]                                                      |
+ Read-only comparison ---------------------------------------------------------------------------+
| Compare live-forward-01 with [ whatif-draft-01 v ]                                              |
| KPI                                   | live-forward-01       | whatif-draft-01                 |
|                                       | read at <cutoff>      | read at <cutoff>                |
| Estimated shortfall penalty avoided   | $78,000.00 DERIVED    | $0.00 DERIVED                   |
| Prorated planning exposure            | $659,686.47 DERIVED   | $0.00 DERIVED                   |
| ULSD Available-to-Promise, Terminal 3 | 12,000 bbl DERIVED    | 0 bbl DERIVED                   |
+-------------------------------------------------------------------------------------------------+
```

The live branch has two status records. One describes the checkpoint at the fork instant, with no staged draft. The other describes 15:00 on 2 April, with two staged drafts. A status record is readable only from the time it describes. Every status record has the same title, "Checkpoint status", and its card shows the id of the branch the record is on.

Each side of the comparison is read at its own bound cutoff, and each column header shows that cutoff. A branch whose head is earlier than the requested cutoff is read at its head. A cell the reader may not see on one side shows `UNRESOLVED`. A KPI the reader may not see on either side gives no row, so the table names no hidden KPI. A reader without the branch-control grant gets `UNRESOLVED` for the whole comparison.

### 6.4 Approvals

```
+ Approvals queue --------------------------------------------------------------------------------+
| v APPROVED  execution BLOCKED  Instruction NOT_ISSUED   Reschedule the Customer 07 delivery     |
|             REQUIRE_APPROVAL . Tier 2 . proposer agent                                          |
|   Approved. Execution blocked. No Instruction issued.                                           |
|   Nothing was written to any system. Reason codes your role may read: ...                       |
|   quantity, action type, estimated margin effect with its class, its basis and whether the      |
|   policy check counts it, policy check, approver role from the policy table, expires (UTC,      |
|   time left on the logical clock), expiry rule, payload digest, expected source revisions,      |
|   write-back targets                                                                            |
|   THREE SEPARATE AUTHORIZATIONS                                                                 |
|   +== Access Grant =======+  +## Release Authorization ##+  +-- Operational Permit --+          |
|   | Owner: Access, Grants |  | Owner: Lab and Quality    |  | Owner: Maintenance      |          |
|   | PRESENT               |  | NOT_ISSUED                |  | PRESENT                 |          |
|   +=======================+  +###########################+  +- - - - - - - - - - - - -+          |
|   EVIDENCE FOR                        | EVIDENCE AGAINST                                        |
|   Before a decision, one of these:                                                              |
|   [ ] I read the evidence against this option and I checked the three authorizations above.     |
|   [Approve] [Deny]   Deciding as PER-014, Commercial Manager, assignment ASG-014                |
|   or one sentence that says why no decision is possible                                         |
|   DECISION TRAIL: authorization, receipt, write-back steps, Instruction (record cards)          |
| > EXPIRED      Shift the diesel cut point by 3 degrees Celsius                                  |
| The queue lists only the proposals your role may read. It gives no count of any others.         |
+-------------------------------------------------------------------------------------------------+
```

The three panels differ in border style and color as well as in name, so they are distinct without color.

After a decision the row states three results in a fixed order. The first is the person's decision, the second is the execution state, and the third says whether an Instruction exists. The row uses one of these three texts:

- "Approved. Execution blocked. No Instruction issued."
- "Approved. Executed. Instruction issued."
- "Denied. Nothing executes. No Instruction issued."

The collapsed row shows the same three states as pills, so `APPROVED` never stands alone. The decided row stays expanded after the decision.

The checkbox appears for a Tier 2 proposal only. The row names the approver role that the policy table gives the action. Beside an estimate the row shows its class, its basis and whether the policy check counts it. When a required estimate is missing, counts as missing or is over a limit for the tier, the row says that the proposal escalates. The Approve button is then disabled and the Deny button stays.

Both buttons are disabled while a decision request is in flight. They are also disabled after a read that failed, until a read succeeds, and the frame then offers "Read the view again".

A step's reason code shows only to a reader who may see the step, and the cause record shows only to a reader who may see that record. The receipt holds no reason code.

The Access Grant panel shows `UNRESOLVED` to a reader who may not read the grant record. The server checks the action grant itself, whether or not the approver may read that record. The row therefore refuses a decision only when that check fails.

### 6.5 Crosswalk review

```
+ UNRESOLVED identity conflicts ------------------------------------------------------------------+
| UNRESOLVED  Native identifier TI-101 of <source system>, namespace <namespace>, has 2           |
|   candidate targets. Consumers receive UNRESOLVED for this identifier until ...                 |
|   CWA-0004 CONFLICT maps it to REFA.CDU.TI_1101.PV                                              |
|   CWA-0005 CONFLICT maps it to REFA.DHT.TI_5101.PV                                              |
+ Crosswalk Assertions ------------------------------------------ [You hold IDENTITY_STEWARD] ----+
| Assertion | Source | Native id | Relation | Canonical reference | Valid | Status | Steward and  |
|           |        |           |          |                     |       |        | evidence     |
| CWA-0003  | ...    | PKG7.TT.. | skos:closeMatch | ...          | from..| PROPOSED |  [Accept][Reject] |
+ Unit conversion edges --------------------------------------------------------------------------+
| Edge     | From | To | Factor | Worked example               | Basis                            |
| UCE-0001 | ppmw | P1 | 0.0001 | 8 ppmw * 0.0001 = 0.0008 P1  | #257 section 7. P1 is the unit.. |
+-------------------------------------------------------------------------------------------------+
```

Each member of a conflict shows its own status. In the fixture both TI-101 candidates start as `CONFLICT`. The screen groups a conflict by the key the server gives, which is the source system, the namespace and the native identifier. Two namespaces that reuse one native identifier stay apart.

The conflict stays on the screen until the steward accepts one member and rejects every other one. When every member is rejected, the screen says that the conflict stays open until a new assertion is proposed for the identifier, and it offers no control for it. The server refuses a second accepted assertion for one native identifier on a branch, so the screen offers Reject alone beside an accepted rival.

The Accept and Reject buttons appear only where the server would take the decision. That is for an `IDENTITY_STEWARD` who is a person, at the head of a branch that is not the baseline. Anywhere else the row gives the reason. The canonical reference shows `UNRESOLVED` where the server withheld it. The Basis column prints the basis note of each edge.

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
| Class | Variation | Target share | Mapped | Accepted, target not visible | UNRESOLVED           |
+ Identity state of native tags ----------------------------------- [ Open Crosswalk review ] ----+
| Native tag | Class | State | Canonical tag | Detail                                             |
+ Failing tags and nodes ---------------+ Unit conversions --------------------------------------+
| Tag or node | Condition | Class | Detail | From | To | Factor | Example                         |
```

The three counts in the six-class table come from the Crosswalk Assertions the reader may see, with the steward's decisions on the branch applied. A steward decision therefore changes the counts. A tag counts as mapped only when the reader's response resolves its canonical tag. An accepted assertion whose target the reader may not see is counted apart and shows no detail. The screen groups assertions by the same key as the Crosswalk review.

A reader without identity access sees no mapping, no native identifier from an assertion and no mapping count. A reader with OT access still sees the ICE and OT records. Those hold canonical tag names, edge node names, the identifiers in two tag issue records and the OPC UA quality counts.

A page that shows ICE records has one button, "Open Crosswalk review", and no field. A reader with no ICE record gets one `UNRESOLVED` box and no button.

## 7. Prototype architecture and adapter ports

```
views (8 screens)  --->  adapters.ts (4 ports)  --->  mockServer.ts (rules)  --->  world.synthetic.json
      ^                       |                                                        ^
      |                       +-- replace one port at a time with a live client        |
appState.ts (address, loading, decisions)                           buildWorldFixture.ts (code)
```

| Port | Ticket | What it returns |
|---|---|---|
| `WorldContractPort.bindContext` | WM2-01 (#264) | The bound site, branch, role and cutoff |
| `ServingGraphPort.graphProjection` | WM2-08 (#271) | A graph already filtered for the bound context |
| `ObservableBundlePort.snapshot`, `.record` | WM2-09a (#272) | Observable records, the five-stage chain, the six question states |
| `LiveBranchPort.compareBranches`, `.decideProposal`, `.decideCrosswalk` | WM2-10 (#273) | Branch comparison and decision outcomes |

`apps/web/src/prototype/appState.ts` holds the rules of the page that do not need a screen to test them. It reads and writes the address. It loads a view and returns the one `UNRESOLVED` state when the server refuses the context. It drops a late answer when a newer request exists for the same panel. A panel numbers a request when the request starts in it. A decision reads the view outside the panel and hands the finished read to the panel, which numbers it on arrival. With an adapter that answers late, such a read can replace a newer one (section 8, follow-up 5).

It reports a decision request in one of five ways: recorded, refused, failed after the server recorded it, failed with no decision in the view read afterwards, or failed with the state UNKNOWN. The app tells the third from the fourth by the view it reads afterwards. A final state on the record counts as recorded. The app does not check that the state is the decision this request asked for (section 8, follow-up 6). The state is UNKNOWN when the read after a failed request fails too, or when that read does not hold the record. The app then claims nothing about the decision. After a read that failed it offers no decision until a read succeeds. When a write completes after the reader changed the context, the app reads the current context again and shows nothing about the decision.

Three screens also wait for tickets that have no port of their own yet. Crosswalk review and the release gates need WM2-03 (#266). The checkpoint state on the Branches screen needs WM2-04 (#267). The six tag classes on the ICE screen need WM2-05 (#268). Their records reach the screens through `ObservableBundlePort` in the mock.

No port binds a live endpoint. ADR-0099 says in a non-normative note that contract-mocked prototypes can proceed beside World Model v2 data generation, and that final API bindings wait for #264.

### How the mock compares with the merged schemas

#264 (`WM2-01`) landed while this work was in review. Pull request #281 merged at `2026-12-25T06:29:37Z` and added the canonical schemas under `schemas/v2/`. The contract types in `contracts.ts` were written against the draft of those schemas. The mock records are NOT_EVALUATED against the merged schemas, because no test validates them. A read of the merged schemas and a count of the fixture's 97 records found these points:

| Point | Merged `schemas/v2/` | Prototype mock |
|---|---|---|
| Provenance classes | Five values | The same five values in `contracts.ts`. By record class the fixture has 83 SYNTHETIC records, 13 DERIVED and 1 SCENARIO_ASSUMPTION. It has no OBSERVED record and no ESTIMATED record, and the legend on every screen says so |
| Event and query clocks | The event object in `schemas/v2/canonical_superset.schema.json` has six `_utc` clocks and `cutoff_utc`. It requires only `effective_at_utc` and `recorded_at_utc` | `contracts.ts` requires three clocks on every record: `effective_at_utc`, `recorded_at_utc` and `ingested_at_utc`. It allows the other three. In the fixture, 96 records carry those three clocks only. One record, `EVT-TAR5A-0001`, carries all six. `cutoff_utc` is on the bound context |
| Proposal `authority_class` and `approval_tier` | `AUTO_EXECUTE`, `REQUIRE_APPROVAL`, `ESCALATE`, `PROHIBITED`; tier 1, 2 or null | The six proposals use two classes. Five are `REQUIRE_APPROVAL`, three at tier 1 and two at tier 2. One is `PROHIBITED` with a null tier |
| Proposal status | A stored `status` field with twelve values | No stored status. The server computes the status at the bound cutoff. In the schema the status and the authority class are the proposal's own fields, so showing them to a reader of the proposal is not a leak |
| Proposal fields | Requires `target_id`, `measurement_basis`, `evidence_release_id` and `idempotency_key`, among others. Has an optional `model_run_id` and holds the estimate on the proposal itself | Carries none of those four required fields. Names the model run with a link, `ESTIMATE_FROM_MODEL_RUN`, in place of `model_run_id`, so the server drops the name for a reader who may not see the run. Adds `title`, `estimate_basis`, `estimate_provenance`, `estimate_source`, `expiry_rule`, `proposer_is_agent` and `writeback_targets`, and `delivery_reschedule_hours` on the reschedule. The schema has none of those. Keeps the schema's `approver_role` field. The server never reads it and takes the role from the policy table |
| Three kinds of authorization | Three separate id lists: `access_grant_ids`, `release_authorization_ids`, `operational_permit_ids` | Three separate checks |
| Reason on a blocked receipt or step | One `blocked_reason` string or null, on the receipt and on the step | No reason on the receipt. `blocked_reason_code` on the step. A quoted `blocked_by` on the step names the cause record. The proposal's computed `blocked_reason_codes` joins the codes of the steps the reader may see |
| `source_system` | Eleven values | The same eleven, plus `ppc_core`. The fixture builder gives `ppc_core` to every record that names no other source, so 63 of the 97 records carry it. The mock server also gives it to the decision records it creates. `commercial_ctrm` and `finance_gl` appear on no fixture record |
| Record shape | The canonical superset record and one schema per action record | An envelope with a free payload |
| Data split | No schema names a split | A `split` on every fixture record: 73 `live_branch`, 23 `validation` and 1 `r25_holdout`. No record in a snapshot carries the field |
| Live branch id | The acceptance criteria of ticket #273 name the live branch `live-tar5a-early-8h` | The mock names it `live-forward-01`. Every reader receives a Branch id, and the ticket's id describes an event that only some readers may see. Whether a Branch id may describe an event is an open decision for the owner (section 9) |

The next step for the ports is to validate the mock action records against `schemas/v2/` and to rename the fields that differ. That work is not part of this change.

### Rules the mock server applies

The mock server applies nine rules before any byte reaches a screen:

1. It binds the context on every call. It refuses an unknown actor, branch or site and binds no fallback. A request can lower the cutoff and cannot raise it past the branch head. Every port function binds again from the site id, the branch id, the actor id and the requested cutoff. A caller who changes a derived field of a binding, such as the role, the branch head or the bound cutoff, gains nothing. A caller who changes the actor id or the requested cutoff makes another request, and the server answers that request. In the prototype the actor is a sign-in stand-in. The binding the server returns is frozen and holds copies.
2. A record is visible when `ingested_at_utc <= cutoff_utc`.
3. Access Grants default to deny. An active `DENY` beats an active `ALLOW`. A grant applies only when it was recorded at or before the cutoff. Validity is half-open. A revocation applies from its own instant.
4. `r25_holdout` records are excluded. The mock has no flag that includes them.
5. A branch sees its own records and each ancestor's records up to the fork instant.
6. A record that fails a rule is absent, a link to it is dropped, and a fixed slot returns `{"status":"UNRESOLVED"}` with no other key.
7. A record can quote a fact that belongs to another record. Each quoted fact names its basis records, and the server returns it only when the reader is admitted to every one of them. The server omits a hidden quoted fact from a list and gives no count. In a fixed slot it returns `UNRESOLVED`. The one exemption is for the `IDENTITY_STEWARD` only. That role sees the canonical identifier in a Crosswalk Assertion and no other field of the record the identifier names (section 9, decision 7). The server checks that the reader is admitted to the basis records a fact names. It does not check that the basis supports the sentence. ADR-0094 gives the state of each domain one writer, and the mock treats a field as a record's own when it assumes that the record's domain writes it. The two availability times on the availability record are own fields on that assumption. ADR-0094 names no writer for them (section 9, question F).
8. No response carries a counter that grows with records the reader may not see. The ids of decision records come from the proposal id, not from a sequence.
9. Branch metadata is context that every reader gets: the ids, labels, kinds and fidelity tiers of the branches and the labels of the cutoff choices. A branch id and a branch label hold the branch kind and a number. Every checkpoint status record has the same title. A test checks the metadata against the tokens of every record, and `SHARED_VALUES` exempts no branch name.

Four more rules cover Crosswalk decisions:

1. The server stores each steward decision for the branch it was made on.
2. Assertions that compete for one native identifier are decided as a group. The nearest branch in the lineage that holds a decision on the group supplies every decision for it. A parent's decision counts only when the steward made it at or before the fork. So a child branch's own decision on a group replaces what the child would inherit for that group.
3. The server never accepts two competing assertions for one native identifier on a branch. Its rival check reads inherited decisions too. It answers the second attempt with `CONFLICTING_ACCEPTED_ASSERTION`.
4. Only a steward who is a person decides. The server answers any other steward with `NOT_HUMAN` (ADR-0056, G3-a).

Rule 2 has one consequence to know. When a child rejects one member of a group and decides nothing else, a member that the parent accepted reads on the child as the fixture states it, and not as `ACCEPTED`.

### Computed states on a proposal

The server computes some fields of a proposal from other records: the status, the policy result, the required tier and approver role, the estimate check, the three authorization checks, the execution state and the Instruction state. Four points hold in the mock:

- The server creates each authorization, receipt, write-back step and Instruction in the grant scope and on the branch of its proposal. A reader of a proposal may therefore read each of its decision records. A test pins this property. What a reader of a proposal sees when a decision record has another scope is an open question for the live binding (section 9).
- The policy result and the estimate check use the records on the branch at the cutoff, whatever the reader's grants. A reader of a proposal who may not see the model run still gets `WITHIN_TIER` and the line that says the policy check counts the estimate. The server withholds the run's id and the basis sentence. Whether the live binding may show a policy result to a reader who may not see its inputs is part of the same open question.
- In `schemas/v2/action_proposal.schema.json` the status, the authority class and the estimate are the proposal's own fields. A reader who is admitted to the proposal may see them.
- A refusal names no record. The `PROHIBITED` refusal reads "This proposal is PROHIBITED. It has no approval path." and gives no cause. The server keeps that refusal for a proposal whose OT target the reader may not see, because the safety rule fails closed. The reader then learns that the proposal is prohibited and not why.

### The policy subset the mock enforces

The mock enforces a named subset of `schemas/policy_thresholds.yaml`, policy version 1.0.0 (ADR-0056). It does not run `policy/engine.py`. The mock holds one policy table, `POLICY_TABLE` in `mockServer.ts`, and every policy rule of the server reads that table.

The test "reads tiers, approver roles and every numeric limit from schemas/policy_thresholds.yaml and finds the same in the mock's policy table" reads the file and compares it with the table. It compares the policy version, the measurement basis, the tier and domain of the four actions, the approver roles of both tiers, every numeric limit of both tiers and the four prohibited actions. The subset is:

- Four approval actions. `in_refinery_tank_transfer` and `cdu_vdu_cut_point_shift` are Tier 1. `delivery_reschedule` and `spot_purchase_or_sale` are Tier 2.
- The approver role. The server takes it from the table and never from the proposal. Tier 1 gives Shift Supervisor. Tier 2 gives Commercial Manager for a commercial action and Refinery Operations Manager for a physical action.
- The five Tier 1 limits, under the names the file uses: `max_rate_change_pct` 10, `max_rate_change_bbl_per_day` 4,000, `max_cut_point_shift_c` 5, `max_transfer_volume_bbl_60f` 25,000 and `max_margin_effect_usd` 250,000.
- The five Tier 2 limits: `max_cut_point_shift_c` 15, `max_volume_bbl_60f` 50,000, `max_notional_usd` 5,000,000, `max_margin_effect_usd` 1,000,000 and `max_delivery_reschedule_hours` 72.
- The check of the metrics a tier limits. The server reads seven metrics from a proposal: the margin effect, the volume, the cut point shift, the notional value, the reschedule hours, the rate change in percent and the rate change in barrels per day. It compares each one with the limit that the proposal's tier gives that metric, whatever the action. A value at the limit passes. A value above the limit escalates. Tier 1 gives no limit for the notional value or the reschedule hours, and Tier 2 gives none for the two rate changes. The server does not check a metric at a tier that gives it no limit.
- The unit of a quantity. A proposal's `quantity` counts as a volume only in `bbl_60F`, the unit the file names, and as a cut point shift only in `degC`. A quantity in another unit, or with no unit, escalates. The server accepts either unit for any action. A quantity in `degC` also takes the place of a separate `cut_point_shift_c` field on the same proposal (section 8, follow-up 7).
- The source of a margin estimate. The file names `RELEASED_MODEL_RUN_ABSOLUTE_USD` (ADR-0056, G3-b). A margin estimate counts only when the proposal names a model run that is on the branch at the cutoff, is `RELEASED`, and holds the same figure for the same action. An estimate with the `SCENARIO_ASSUMPTION` class, or with no such run, counts as missing.
- The estimates each action needs. Every action needs a margin estimate that counts. A transfer needs a volume. A cut point shift needs the shift. A reschedule needs its hours. A spot sale needs a volume and a notional value.
- Four prohibited actions: `release_lot_from_quality_hold`, `override_lims_assay`, `override_physical_bound_or_envelope` and `write_ot_setpoint_interlock_or_alarm_limit`. A proposal is also `PROHIBITED` when its `authority_class` says so, when a write-back target is `ot_historian`, or when it has a `TARGETS` link to an OT record.
- Three invariants. The proposer cannot approve. An actor that is not a person cannot approve. A missing estimate counts as over the limit.
- One grant check. The role the table names needs an Access Grant in force for the action's approval scope, for an approval and for a denial. The grant must be a record of type `access_grant` on the branch. The server makes this check whether or not the approver may read the grant record.

A proposal with a metric over a limit, with a required estimate missing, or with a tier that does not match its action gets `ESCALATION_REQUIRED`. The server then refuses an approval. It still accepts a denial from a person in the approver role who is not the proposer. The spot-sale proposal in the fixture escalates, and its proposer holds the approver role, so that person can neither approve nor deny it. A proposal whose action is outside the four also gets `ESCALATION_REQUIRED`. The table gives such an action no approver role, so the server refuses both an approval and a denial of it.

Four more tests cover these rules: "counts a margin estimate only when a released model run on the branch holds it, and escalates every other proposal", "checks every supplied metric against its tier limit, at the limit and one unit above, in the policy's units", "takes the approver role from the policy table and never from the proposal" and "checks the action grant whether or not the approver may read the grant record, and tells the approver what the check gives".

In the fixture the reschedule and one transfer are within their tier. The second transfer has no estimate. The spot sale and the cut point shift carry assumed estimates. Those three escalate.

These rules of the policy file are NOT_EVALUATED, because the mock does not enforce them:

- The six other approval actions: `feed_rate_change_inside_envelope`, `unit_mode_change_inside_envelope`, `larger_feed_rate_change`, `max_distillate_or_max_gasoline_mode_swing`, `inter_terminal_transfer` and `reroute_held_lot_to_another_hold`. The table holds the limits those actions use. The server refuses every decision on a proposal that names one of them.
- The move of a Tier 1 action that is over its limits to Tier 2. `policy/engine.py` gives such an action the next tier. The mock refuses the approval and creates no new proposal.
- The notional value formula. The file gives the volume times a pinned price. The mock compares the notional value that the proposal states with the limit, and it does not compute the value. A stated value below the volume times the pinned price passes the mock (section 8, follow-up 8).
- A rate change at Tier 2. `policy/engine.py` compares a daily rate change with the Tier 2 volume limit. The mock checks no rate change at Tier 2.
- Tier 2 physical approval. The table holds the role, and the scope `approve_tier_2_physical` exists in `contracts.ts`. No mock action uses them.
- The `AUTO_EXECUTE` class: its four actions, its zero limits, its pre-approval grant and its limit of 20 executions per agent per logical hour.
- The `ESCALATE` class beyond the refusal: its six triggers, its approver role and the new decision id.
- The other nine prohibited actions in the file, for example `change_identity_mappings` and `reuse_approval_across_branches`.
- The expiry periods of 30 and 240 logical minutes. Each mock proposal carries its own `expires_at_utc`.
- The reference temperature and pressure of the measurement basis. The mock checks the unit name and the source of the margin estimate, and nothing else of the basis.

### The fixture

The fixture is the output of code. `fixture.test.ts` compares `world.synthetic.json` with what `buildWorldFixture.ts` produces and fails on any difference. A second test shows that the comparison fails for a file that differs by one character. The comparison never writes the file. With `PPC_WRITE_FIXTURE=1` a separate test writes the file and the comparison is skipped, so a write run proves nothing about the file.

Two figures come from #257. Section 6 gives the Unit 5A lost profit opportunity of 1,979,059.40 dollars per day. Section 2 gives the 6.50 dollars per barrel penalty for CUST-07 at TERM-03. The margin record holds a prorated planning exposure of 1,979,059.40 * 8 / 24 = 659,686.47 dollars. The 8 hours are the interval by which the turnaround activity completed early. The builder takes that interval as an option, so a test can build the same world with another interval. The figure is a gross exposure on the plan's own number. It is not an amount that any Option recovers, and the fixture holds no realized outcome.

Each estimate on an Option or a proposal carries its own class. The 80,000 dollar estimate of the spot sale and the 15,000 dollar estimate on the cut point proposal carry the `SCENARIO_ASSUMPTION` class. The 42,000 dollar estimate on the Tier 1 transfer and the 78,000 dollar estimate on the reschedule proposal are `DERIVED`. Each of those two is a plain field of its proposal and equals the figure that a released model run holds: the LP re-run `LPRUN-0412-R2` for the transfer and the margin effect run `MERUN-0412-01` for the reschedule. Only the sentence that names the run is a quoted fact. Both run figures are prototype figures. #257 gives neither, and no World Model v2 run produced them. The 42,000 dollars are a constant of the builder. The 78,000 dollars are the order's 12,000 barrels at the customer's penalty of 6.50 dollars per barrel. The margin effect run therefore sits under the commercial grant, and its calculation is a quoted fact whose basis is the customer record and the sales order. The schedule revision holds no margin effect.

The reschedule is 6 hours. The 6 hours are the Option's own commercial term and a field of its proposal, and the builder holds them as one constant. No record holds a delivery slot. The sales order is due at 22:00:00Z. No commercial term follows the 8 hour interval of the event. The availability record holds the new and the previous availability time as its own fields, and its title states no interval. The mock holds no `OBSERVED` value, because a public observation cannot be invented.

## 8. Verification checklist

Requirement checked: a reader sees only what their role may read on the bound branch at the bound cutoff, and nothing on a screen can act outside the approval rules. The people this protects are the approver who relies on the screen and the owner of any hidden record. The method has three parts. Boundary tests check the pure decision functions. A scan compares the port responses and the rendered screens with an independent oracle. A run in a real browser checks the eight screens for console errors.

Commands run in `apps/web` on this branch:

| Check | Result |
|---|---|
| `npm run typecheck` | Pass |
| `npm test` | 9 files and 225 tests. 224 passed and 1 skipped |
| `npm run build` (production app) | Pass |
| `npm run prototype:build` | Pass |
| Browser run of all eight screens for the default role, and of the Explorer opened on a record the graph does not draw | No console error |

The skipped test writes the fixture and runs only with `PPC_WRITE_FIXTURE=1`. Of the 225 tests, 214 are new. They sit in 7 files under `src/prototype`. The other 11 tests, in 2 files, are the production app's unit tests.

| Claim | Evidence | Result |
|---|---|---|
| Opaque `UNRESOLVED` denial | `UNRESOLVED` has exactly one key and is frozen. A denied id, a post-cutoff id and an id that does not exist return the same bytes. An `UNRESOLVED` stage shows no count, no name and no record id | Pass |
| The server admits what an independent oracle admits | `__tests__/oracle.ts` restates the admission rule and imports nothing from the mock server. For 8 personas on 4 branches at every cutoff choice, which is 128 contexts, the ids the server admits equal the ids the oracle admits | Pass |
| No forbidden token in what the server builds for a context or in a screen, for the fixture and those contexts | For each context the test builds the snapshot and the graph projection for that reader. It renders all 8 screens from the snapshot as static markup, with one hand-off dialog open. It searches those three texts. A forbidden token is an id, a string of 4 or more characters, or a number with 3 or more significant digits in each printed form, taken from a record the oracle does not admit. A token is exempt only when an admitted record holds it as its own fact, or when `__tests__/sharedValues.ts` lists it in `SHARED_VALUES` with a reason | Pass, with one stated exemption (decision 7) |
| The scan covers states after a decision | The same scan runs at the heads of the live branch and the what-if branch after each of four sequences: an approval with a blocked write-back, an executed approval, a denial, and a steward's acceptance of `CWA-0003` with a rejection of `CWA-0004`, which leaves the TI-101 conflict open. A second test runs the scan on the branch comparison result and the screen that shows it, from a state with no decision in it. A third runs it on the answer to every approval, denial, acceptance and rejection that each persona sends on the live branch at two cutoffs, each from a fresh state. No test scans a comparison after a decision, or a conflict that a steward closed | Pass |
| Branch metadata | Every reader gets the branch ids, labels, kinds and fidelity tiers and the cutoff labels. The test searches that metadata for the tokens of every record, as if the reader were admitted to none. It finds none, and `SHARED_VALUES` exempts no branch name. A second test fixes the exact ids and labels and the form each kind of branch may use. The first test also fixes the one title that every checkpoint status record has | Pass |
| Admission boundaries | Nine tests each build a copy of the fixture with a few added records, grants or personas. They cover the fork instant, the cutoff instant, `valid_until_utc`, a grant recorded after the cutoff, `DENY` over `ALLOW`, a revocation, an `r25_holdout` record, a record on another branch, a role with no grant and a role with a grant for every scope | Pass |
| Fixture lint | A distinctive value is an own fact under one grant scope only, unless `SHARED_VALUES` lists it. Every distinctive value in a quoted fact belongs to its basis records or to the record that quotes it. Every `SHARED_VALUES` entry is used, has a reason and appears once | Pass |
| Quoted facts | One test fixes the exact evidence statements that three roles get on the Options: the Commercial Manager, the Credit Manager and the Product Scheduler. Another fixes the Margin-at-Risk figure and inputs that two finance readers and one added planner get. No test fixes every statement for every role. The token scan finds text that should be absent and not text that is missing. A hidden quoted fact is an `UNRESOLVED` object in a fixed slot and is left out of a list with no count | Pass |
| No value that follows a hidden event | The Credit Manager may see the reschedule proposal and the Margin-at-Risk record, and may not see the event. The test builds the world again with an event interval of 3, 5 and 13 hours. With the Margin-at-Risk figure masked, everything the Credit Manager receives is the same bytes for each interval, before and after a blocked approval. The same comparison differs for the Commercial Manager, who may see the event. The comparison reads the snapshot, the graph projection and the static screens. It does not read the reply to a decision or a branch comparison | Pass |
| The reschedule is the Option's own term | At the live head, every own value the Credit Manager gets on the reschedule proposal, its Option and the sales order is a field of that record in the fixture. Every quoted fact on them names only records this reader is admitted to, and each id and figure in it is an own field of an admitted record. The delivery slot that the due time and the 6 hours imply, and the 6 hours themselves, are in no record this reader is refused | Pass |
| No figure from a hidden penalty rate | The test multiplies the customer's penalty rate by every volume in the fixture. For every context whose reader may not see the customer record, no product occurs in the records the oracle admits, in the snapshot, in the graph projection or on a screen. A reader who may see the rate does get such a figure | Pass |
| No interval without the event | At 14:00:00Z on the live branch the Laboratory Supervisor holds a plant grant and no maintenance grant. For event intervals of 3, 8 and 13 hours this reader gets the two availability times, no text that states the interval between them and no own value of the event. The Refinery Operations Manager, who may see the event, gets both | Pass |
| No post-cutoff record, no `r25_holdout` record, no split | No snapshot holds a record ingested after the bound cutoff, and no record in a snapshot has a `split` field at its top level. The oracle comparison above shows that the server admits no `r25_holdout` record. `include_r25_holdout` is `false` in every binding. No test searches a payload for a `split` field | Pass |
| Zero hidden fields | The test reads the forbidden names from `tests/resources/web_prototype_forbidden_names.json`, which is outside `apps/`. Two repository checks reject some of those names under `apps/`: `tests/test_wm_telemetry_api.py` and `scripts/physical_graph.py`. No scanned file under `apps/web` spells one. The names `hidden_truth` and `pearland-petroleum-hidden` occur nowhere in the fixture, in a snapshot, in a graph projection or in the static markup of a screen | Pass |
| No counter across a grant boundary | A decision the reader may not see changes no byte of what that reader gets | Pass |
| Context binding | The server refuses an unknown actor, branch or site and binds no fallback. The binding is frozen and holds copies. The server binds again on every call from the site id, the branch id, the actor id and the requested cutoff. A changed role, branch head or bound cutoff in a binding therefore gains nothing. A changed actor id or requested cutoff is another request, and the test expects the server to answer it as that actor. The app shows one `UNRESOLVED` state with no other key for each refusal | Pass |
| Address | The address carries the view, the site, the branch and the cutoff, and never the actor. The app ignores an actor that someone writes into a link | Pass |
| UTC clock format | Only `YYYY-MM-DDTHH:MM:SS.ffffffZ` is accepted. Every `<time>` element on all eight screens, for three roles, carries that form and shows the same instant. The scan counts every opening `<time` tag, so it skips no element for its content. A control test runs the scan on markup and on one rendered screen. The scan reports an element with no `datetime` attribute, with a wrong one, or with other text, at any nesting | Pass |
| No browser clock or time zone | A scan of every prototype source file outside `__tests__` finds no `Date.now()`, no `new Date()` without an argument, no `performance.now()`, no `toLocale*`, no `Intl`, no `getTimezoneOffset`, no local date getter or setter and no `Math.random` | Pass |
| Daylight saving | Each fall-back day in #257 shows the repeated hour with `fold 1`. Each spring-forward day in #257 skips 02:00 to 03:00 | Pass |
| 60 second boundary | The event is delivered at or before `13:04:00Z` and ingested after it. It is absent at `13:04:00Z` and present at `13:04:20Z` | Pass |
| Maker-checker | The proposer cannot approve, whatever the letter case of the actor id. An actor that is not a person cannot approve. The wrong role cannot approve. A denial is final | Pass |
| Expiry | A proposal expires at the instant of its expiry on the logical clock, in the status and in the decision. The expired row has no decision control and says why | Pass |
| Policy subset | The mock's policy table matches `schemas/policy_thresholds.yaml` for the four actions, the approver roles and every numeric limit of both tiers. The server takes the approver role from the table. It counts a margin estimate only from a released model run on the branch. It checks each metric that the tier limits, at the limit and one unit above, and a volume in plain barrels or with no unit. No test covers a quantity in `degC` on a volume action, two forms of one shift on one proposal, or a rate change at Tier 2 (follow-up 7). It refuses a decision when no Access Grant in force lets the role decide the action | Pass |
| Computed states on a proposal | The server creates every decision record in the scope and on the branch of its proposal. A reader gets a reason code only with its step. An Instruction is returned only with its executed receipt. A `PROHIBITED` refusal names no target and no cause | Pass |
| Blocked write-back | After a valid approval the write-back is blocked when ERPNext is in `RECOVERY_GAP` and the lot has no Release Authorization. A lot counts as released only through a `RELEASES` link from a Release Authorization, and only when the lot itself is admitted. The row then states "Approved. Execution blocked. No Instruction issued." | Pass |
| No OT write | Every proposal that names an OT action or an OT target is `PROHIBITED`, and the server writes to no OT system. A `PROHIBITED` proposal has no approve control. An ICE page that shows ICE records has one button, which opens the Crosswalk review, and no field. A page with no ICE record has no button | Pass |
| Three authorizations stay separate | Each has its own check. The screen shows the three kinds apart | Pass |
| Crosswalk decisions | Only an `IDENTITY_STEWARD` who is a person accepts or rejects. Each branch keeps its own decision. A child branch inherits a parent's decision only when it was made at or before the fork. A child's own decision on a group replaces every decision it would inherit for that group (follow-up 4). The server never accepts two competing assertions for one native identifier on a branch. One test runs all 1,680 orders of four writes on a parent and a child, and the child reads at most one `ACCEPTED` member after each order. The screen offers Accept and Reject only where the server would take the decision | Pass |
| ICE counts | A tag counts as mapped only when the reader's response resolves its canonical tag. An accepted assertion whose target the reader may not see is counted apart. A reader without identity access sees no mapping and no mapping count. The screen leaves an assertion with no tag class out of its groups (follow-up 12) | Pass |
| Graph filtered before the browser | The projection draws 25 record types of the admitted records. For the Refinery Operations Manager, Relate WASM holds as many nodes and as many relationships as the projection. For the Credit Manager it holds the projection's node ids and none of five hidden ids. No test compares the two ends and the type of each relationship. A write query is rejected | Pass |
| Related records, not a cause | The Explorer calls its result related records. "Why" is never `ANSWERED` | Pass |
| Explorer selection | An admitted record of a type the graph does not draw stays selected and shows its card with a note. With an empty projection the selected record and the console stay on the screen. An edit of the query clears the answer, and a reply for an older query is dropped | Pass |
| Provenance legend | The legend says which classes the mock uses, and the fixture agrees: 83 `SYNTHETIC` records, 13 `DERIVED` and 1 `SCENARIO_ASSUMPTION`, with no `OBSERVED` and no `ESTIMATED` record | Pass |
| Three figures stay apart | The gross exposure, each Option's estimate and the booked outcome sit in three places. A test searches every screen at the live head, for each role, for seven printed forms of four sums of the figures, and finds none. A sum printed in another form would pass that test | Pass |
| Hand-offs keep context | Every hand-off that takes context carries `site_id`, `branch_id` and the bound `cutoff_utc`. No hand-off carries a role, an actor or a grant. The open action appears only for an address a repository records. No link leaves a placeholder in its path, and the sibling map previews a complete example path for every application | Pass |
| Late answers | Each panel has its own request number, given when a request starts in the panel. A late answer to an older request of the panel never replaces a newer one and never fills a cleared panel. A read that a decision hands to the panel gets its number on arrival, and no test delays one (follow-up 5) | Pass |
| Decision requests that fail | After a request that fails, the app reads the view again. When that view holds a final state for the record, the app shows the record and offers no retry. It does not check that the state is the decision the request asked for (follow-up 6). When that view holds no decision, the app says so. When that read fails too, or does not hold the record, the state is UNKNOWN and the app claims nothing. A read that fails sets a lock, and a read that does not hold the record sets none. A static render with the lock set says on every screen that a read failed and offers the read again, and it shows the two decision controls of one proposal disabled for one role. No test checks a steward's controls under the lock, and no test runs the read again. A write that completes after the reader changed the context is followed by a fresh read of the current context | Pass |

### What the leak test does not prove

The leak test is a test over one fixture and the contexts listed above. It is not a proof for every value the server could derive. It has these limits:

- It finds a hidden value only when the value appears as one of the tokens described above. A string shorter than 4 characters and a number with fewer than 3 significant digits are not tokens. A value the server computes from hidden records without repeating one of their tokens is not a token either.
- The oracle decides which records a reader may see. It holds no expected value for each field, link, basis or computed result. A field name, a true or false value, a clock of the record envelope, a source system, a count and a computed message are not tokens.
- A token is exempt when any admitted record holds it anywhere in its own text, also as part of a longer string. The steward's exemption adds the canonical identifier to the allowed text and does not check where the identifier appears.
- A quoted fact inside an admitted record is checked through its basis records. A sentence that names an admitted basis and says more than the basis holds passes the scan, when its words appear in no hidden record. The fixture lint narrows this for distinctive values only.
- It covers the fixture and the changed copies that the boundary tests build. It says nothing about another world. The scenario branch gives no persona a grant in force, so no test admits a record on that branch.
- It covers the states it scans. The scan reads the snapshot, the graph projection and static markup. It does not call every port function, and it does not run the mounted app, the graph worker, a focus change, a role change or an error state. After a decision it scans the branch heads only, for the four sequences listed above.
- The oracle applies the decisions of the current branch. It does not check on its own the time of a decision or what a child branch inherits. The Crosswalk tests in `governance.test.ts` check those rules against the server.
- A value in `SHARED_VALUES` is exempt in every context. A person has to review that list when the fixture changes.
- The check that the oracle imports nothing from the mock server reads the import lines by their spelling. It does not find an import that is built at run time.
- The prototype loads the whole fixture file into the browser. The mock server is a simulation of an API boundary inside one page. The tests check what that simulation returns, and they give no assurance about the bytes the browser holds.

Four tests added after the second review have limits of their own:

- The branch metadata test checks exact tokens and the form of a name. It cannot judge what a name means to a reader. A person has to review a new branch id or label.
- The test for the Credit Manager covers three other event intervals. It finds a value only when the builder's interval option changes it. A value that follows some other hidden fact is outside that test.
- The estimate on a proposal is the proposal's own field (`schemas/v2/action_proposal.schema.json`). When the estimate counts, it equals the figure of a released model run by rule. A reader of the proposal who may not see the run therefore reads the run's figure for that action. In the fixture each proposal that names a run sits under the same grant as the run, so no reader of the fixture is in that position. A test moves the margin effect run under another grant, and the Credit Manager then reads 78,000 dollars on the reschedule proposal with no word about the run. The line that says the policy check counts the estimate also tells that reader that a released run holds the figure.
- A `PROHIBITED` proposal whose OT target the reader may not see is still refused as `PROHIBITED`. The refusal names nothing. A reader who knows the rules can infer that a hidden OT target exists.

Three tests added after the extra review have limits of their own:

- The test for the delivery slot looks for the slot as an instant, as a printed instant and as a time of day. It looks for the shift as a number beside a word for hours and as a field named for a reschedule or a slot. Another wording of either would pass.
- The test for the penalty rate takes its volumes from fields whose name holds `bbl`, `volume` or `quantity`. A figure computed from the rate and any other number would pass.
- The test for the availability interval looks for the interval as digits, in hours, minutes and seconds. A number written as a word would pass. The test covers one role at one cutoff.

### Found by two independent reviews and fixed

Two independent reviews read commit `1f194c1` and reported the faults below. Each one is fixed, and each bullet names a test that now covers it.

- A steward's decision on one branch replaced the decision on another branch, and the first branch then offered the decision again. The server now stores each decision for its own branch. Test: "keeps each branch's decision: reject on live, accept on the what-if, and live still reads REJECTED".
- The margin record, the Options and the proposals restated facts from records the reader may not see, for example the LP rate. Each restated fact is now a quoted fact that names its basis records. Tests: "returns to each role exactly the statements whose basis records that role may see" and "keeps the Margin-at-Risk figure for every finance reader and returns each input only with its owner".
- Option evidence could contradict the authority panel, and the Available-to-Promise figure named no stock. Tests: "states only what the basis record holds, and agrees with the authority panel" and "names the stock behind the Available-to-Promise figure and its condition, only for a reader who may see the lot".
- The Crosswalk identifier exemption reached readers other than the steward. Test: "returns the canonical identifier only with its target record, except to IDENTITY_STEWARD".
- Branch and cutoff labels described events before the reader was admitted to them. A sequence number in the ids of decision records counted writes the reader could not see. Screens said that nothing existed where the reader could not see it. Tests: "names branches and cutoffs without describing any record", "carries no counter across a grant boundary: a hidden decision changes no byte of what another reader gets" and "words absence as not visible to this role at this cutoff, never as non-existence".
- An unknown actor got the Commercial Manager persona and the live branch. The server now refuses. Tests: "refuses an unknown actor, branch or site and binds no fallback persona or branch" and "loads as UNRESOLVED with no other key, for an unknown actor, branch or site and a malformed cutoff".
- The mock approved a proposal with no margin estimate and a proposal with no action grant. A different letter case in the actor id let the proposer approve. No test reached the rule that only a person approves. Tests: "checks every supplied metric against its tier limit, at the limit and one unit above, in the policy's units", "refuses a decision when no Access Grant in force lets the approver's role decide the action", "blocks the proposer from approving the same proposal, whatever the letter case of the actor id" and "refuses an actor that is not a person, even with the right role and a different proposer".
- The transfer that the tests used as a valid approval had no estimate, so the policy file would escalate it. The fixture now holds one valid transfer and one with no estimate. Tests: "counts a margin estimate only when a released model run on the branch holds it, and escalates every other proposal" and "reads tiers, approver roles and every numeric limit from schemas/policy_thresholds.yaml and finds the same in the mock's policy table".
- An identity conflict left the review screen after the steward decided its first member. Tests: "keeps a conflict in review when its first member is rejected, until one member is accepted" and "never accepts two competing assertions for one native identifier on a branch".
- The leak test took its list of hidden records from the server it tested, and it spelled a forbidden name inside `apps/web/src`, which a repository check rejects. The first fix moved the names to a file that was still under `apps/web`, and the physical graph check in `scripts/check.sh` rejected that too. The names file now sits under `tests/resources/`. Other tests proved less than their names said. Tests: "imports nothing from the mock server, in the oracle or in the shared values list", "reads the names from a test resource outside apps/web, and no scanned file under apps/web spells one", "the comparison fails for a file that differs from the builder output by one character" and "offers no decision control on the expired proposal and says why (F10)".
- After an approval whose write-back was blocked, the row showed `APPROVED` alone and the question strip showed `ANSWERED`. Tests: "direct entry to the queue: the decided row stays expanded and states all three results" and "does not answer what PPC should do with an approval whose execution is blocked".
- The decision trail matched records by a part of the id. Tests: "finds a receipt whose id does not contain the proposal id" and "keeps apart two proposals where one id is a prefix of the other".
- The Explorer presented a chain of links from the event to the margin as the answer to "Why". A shared asset is enough to connect two records that have nothing else in common. Tests: "shows both of two events that share an asset, though only one changed the schedule" and "never offers a path from the event to the margin, and never marks Why as ANSWERED".
- The margin figure carried a label that called it recovered, and no realized outcome supports that. Three figures that answer different questions sat together. Tests: "names the margin figure for what it is and holds no field or label that calls it recovered" and "never prints a sum of the three figures on any screen for any role".
- A checkpoint status was readable before the time it describes. The comparison reported one cutoff for both sides. A late answer could replace a newer comparison or fill a cleared panel. Tests: "makes no checkpoint status record readable before the time it describes", "reports the cutoff each side was read at, and reads the baseline at its own head" and "select B, then C, then clear: neither late answer fills the cleared panel".
- A proposal that named an OT action passed a test that looked only at its write-back list. Keyboard focus stayed behind the hand-off. Loading and error states replaced the context bar. Tests: "treats every proposal that names an OT action or an OT target as PROHIBITED, and writes to no OT system", "is a modal dialog: it opens with showModal, and Escape and Stay here both close it through the dialog (F11)" and "keeps the SYNTHETIC ribbon and a neutral context bar while loading, and shows no data".

One more fault was found while this brief was checked against the code. The Basis column of the unit conversion table printed "undefined", because the screen read a field the fixture does not have. Tests: "prints the basis of each unit conversion edge" and "shows no undefined, NaN or [object Object] as text, for every persona, branch and cutoff choice".

### Found by the second review round and fixed

The second review round read commit `d8417e4` and reported the faults below. Each one is fixed, and each bullet names a test that now covers it. For each fix a control reversed the change and the named test failed.

- A branch id and a branch label described an event, and every reader receives both. `SHARED_VALUES` exempted them. Tests: "names branches and cutoffs without describing any record" and "gives every reader branch ids, labels, kinds and cutoff labels that hold no token of any record".
- The reschedule term repeated the event's interval, so a reader of the proposal could read it without the event. The fix for this round took the term from a delivery slot on the schedule revision. The extra review found a fault in that fix, and the term is now the Option's own (see the next heading). Tests: "gives the Credit Manager no value that follows the event's interval, apart from the Margin-at-Risk figure itself" and "states each Option's quantity, location, time window, release basis and supply basis".
- The server approved a transfer whose estimate was an assumption, and it counted a volume in any unit. Tests: "counts a margin estimate only when a released model run on the branch holds it, and escalates every other proposal" and "checks every supplied metric against its tier limit, at the limit and one unit above, in the policy's units".
- The server read the approver role from the proposal and checked a limit only for some actions. The file test compared names and not numbers. Tests: "takes the approver role from the policy table and never from the proposal" and "reads tiers, approver roles and every numeric limit from schemas/policy_thresholds.yaml and finds the same in the mock's policy table".
- A child branch could read two `ACCEPTED` members of one conflict when the steward wrote on the child before the parent. A steward that is not a person could decide. Tests: "gives a child branch at most one ACCEPTED member of a conflict, whatever the order of writes on it and on its parent" and "refuses a steward that is not a person".
- The receipt repeated the reason codes of its steps, so a reader got a code without the step. A record of another type with the grant's id passed the grant check. An Instruction could show without its executed receipt. The `PROHIBITED` refusal named its cause. The Access Grant panel said that the server refuses when the approver could not read the grant record. Tests: "creates every decision record in its proposal's scope and branch, and gives a reader no reason code without the step", "returns an Instruction only together with its executed receipt", "names no target and no cause in a PROHIBITED refusal, also when the reader may not see the target", "checks the action grant whether or not the approver may read the grant record, and tells the approver what the check gives" and "does not say the server refuses when the approver may not read the grant record and the grant is in force".
- The question strip said that no Instruction was issued, above an Instruction the reader could see and to a reader who could not see one. Test: "names an Instruction the reader may see in the question strip, and says not visible to a reader who may not see it".
- Option evidence said that no record shows more supply and that no booked outcome exists. One record cannot show either. The spot-sale Option did not say what its estimate assumes. Tests: "states only what the basis record holds, and agrees with the authority panel" and "shows each Option's evidence as the server returned it, and UNRESOLVED where the server returned none".
- A decision request that failed, followed by a read that failed, was reported as "nothing changed". A write that completed after the reader changed role was dropped. Tests: "a request that fails and a read that fails too: the state is UNKNOWN, nothing is claimed and no decision is offered", "a request that fails and a read that does not hold the record: the state is UNKNOWN and nothing is claimed", "a write that completes after the reader changed role: reads the current context again, after the write" and "says on every screen that a read failed and offers the read again, while decisions stay disabled".
- The Explorer replaced a selected receipt or step with the first event, and it showed an old answer under an edited query. Tests: "keeps an admitted record selected and shows its card when the graph does not draw its type", "leaves the selected record and the console on the screen when the projection is empty" and "clears the answer when the query is edited, and drops a reply for a query that is no longer current".
- The Crosswalk screen offered decisions that the server refuses, and it grouped conflicts by native identifier alone. The ICE screen counted a tag as mapped when the reader could not see its target. Tests: "offers Accept and Reject only where the server would take the decision", "says that a conflict with every candidate rejected stays open until a new assertion is proposed, and offers no control for it", "groups a conflict by the server's key, so two namespaces that reuse one native identifier stay apart" and "counts a tag as mapped only when the reader's view resolves its canonical tag".
- This brief and some test names claimed more than the tests checked. The time scan skipped an element with markup inside it. The test for a role with every grant gave no role every grant. Tests: "the datetime scan reports a time element with no datetime attribute, a wrong one, or other text, whatever its nesting", "shows the Open Crosswalk review button only on a page that shows ICE records", "renders stages 2 and 3 from the admitted records, each with its values and provenance" and "a role with no grant sees nothing, and a role with every grant still loses future and off-branch records".
- The legend said that a badge gives the class the real data will have. The Crosswalk wireframe showed statuses and an empty column that the screen does not have. Test: "says in the legend which provenance classes the mock uses, and the fixture agrees".
- The ERPNext preview on the sibling map printed a path with a placeholder in it. Test: "returns no link with a placeholder left in its path, and previews a complete example path for every application".

### Found by the extra review and fixed

One more review read commit `6777e91`, after the redesign that the second round forced. It reported 15 findings. The three below could show a reader a fact of a record that the reader may not see, on the shipped fixture and through the screens. Each one is fixed, and each bullet names the test that now covers it. For each fix a control reversed the change and the named test failed. No review has read the commit that holds these three fixes.

- The Credit Manager could work out a delivery slot that the server withheld. The schedule revision held a slot at 16:00:00Z. This reader saw the order's due time and the 6 hours on the proposal, and the difference between them is the slot. The schedule revision now holds no slot. The 6 hours are the Option's own term and the proposal's own field, and the Option's time window names the sales order alone. Test: "gives the Credit Manager the reschedule as own terms of admitted records, and holds the delivery slot and the shift in no refused record".
- The schedule revision held the 78,000 dollar margin effect, which is the order's volume times the customer's penalty rate. At 14:00:00Z the Shift Supervisor and the Laboratory Supervisor could read it with no commercial grant. A new record, the margin effect run `MERUN-0412-01`, now holds the figure under the commercial grant, and the reschedule proposal names that run. The token scan could not find this fault, because 78,000 has two significant digits and the scan needs three. The new test computes its own candidates from the penalty rate. Test: "gives a reader who may not see the customer's penalty rate no figure computed from it". The 42,000 dollar figure on the LP re-run was checked for the same fault and is unchanged. It is a constant of the builder, no record under another grant is an input to it, and the run and the transfer proposal sit under one grant.
- The title of the availability record said that Unit 5A was available 8 hours earlier than planned. At 14:00:00Z the Laboratory Supervisor could read it under a plant grant with no maintenance grant, so the title gave that reader the interval of an event the reader may not see. The title is now "Unit 5A availability update". The record keeps its two times as its own fields, and question F in section 9 asks whether a plant grant may show them. Test: "gives a reader with the plant grant and no maintenance grant the two availability times and no statement of the interval between them".

The review also found that this brief and the builder's header comment said more than the tests and the fixture show. Sections 7 and 8 now state what each named test checks, and the comment agrees with the fixture.

### Found by the pull request review and fixed

The Cursor review of pull request 285 read commit `ff0824c` and ran `npm test` on its own machine. CI ran the same commit. Both failed on one test.

- The test "gives a child branch at most one ACCEPTED member of a conflict, whatever the order of writes on it and on its parent" walks 1,680 orders of writes. It took 5.9 and 6.8 seconds on the reviewer's machine, which is over Vitest's default limit of 5 seconds. With a limit of 30 seconds the reviewer saw it pass, so the rule under test held.
- `governance.test.ts` and `leak.test.tsx` now set a default limit of 30 seconds for their own tests, because both walk every case of a rule. Four tests in `leak.test.tsx` state 120 seconds and keep it. The other test files keep Vitest's default. No assertion changed. Test times depend on the machine and its load.

### Follow-ups from the last review, not fixed

The extra review reported nine more findings about behavior. This change fixes none of them, apart from one line for finding 11. Each was checked against the code. None can occur on the shipped fixture with the default mock adapter, which answers inside the page with no delay and no failure, because no screen edits a record or a grant. The numbers are the review's.

- Finding 4. When a child branch decides one member of a Crosswalk conflict, it no longer inherits the parent's decisions on the other members, so an acceptance from before the fork reads as open on the child. This needs a branch whose parent takes decisions. Every branch in the fixture has the baseline or nothing as its parent, and the server refuses decisions on the baseline.
- Finding 5. A read that starts before a newer decision and reaches the screen after it can replace the newer view. This needs an adapter that answers late.
- Finding 6. After a request that fails, the app reports the decision as recorded when the view read afterwards holds any final state for the record, also when another decision produced that state. After a request and a read that both fail, the read-again control clears the lock on any read that succeeds, also on one that does not hold the record. Both need an adapter that fails.
- Finding 7. A quantity in `degC` takes the place of a separate `cut_point_shift_c` value on the same proposal, the server accepts either unit for any action, and it checks no rate change at Tier 2. Each case needs a proposal that the fixture does not hold.
- Finding 8. The server does not compute the notional value from the volume and a pinned price, so a stated value below that product passes. No proposal in the fixture carries a pinned price.
- Finding 9. The approvals screen gives one reason, that the proposal names no released model run, for every estimate that counts as missing, and one sentence for every cause of an escalation. In the fixture every such estimate sits on a proposal that names no run, and no proposal has a tier that differs from its action's tier.
- Finding 10. The server computes a proposal's status, its execution state and its `PROHIBITED` result from records the reader may not see. In a changed fixture a hidden authorization, receipt or OT target still decides what the reader sees. The mock creates each decision record in the scope of its proposal, and the one OT target in the fixture is outside the `r25_holdout` split.
- Finding 11. No test compared a checkpoint status title with the text of other records. A test now fixes the one title of every status record. No test compares a part of a branch label with record text, and a person reviews a new label.
- Finding 12. The ICE screen leaves an assertion with no tag class out of its groups, so it can show `MAPPED` while the Crosswalk screen holds the conflict open. Two namespaces that reuse one native identifier give two rows with one key and no namespace. In the fixture both assertions of the one conflict have a tag class and share a namespace.

### Known limits of the prototype

- The ranked Options table has no hand-off for an Option, and a row of the approvals queue has none for a proposal. Both records get their hand-offs only when they show as a record card in the Explorer.
- No record card offers a hand-off for the OT observation, the LP run, the schedule revision, the margin effect run, the authorization, the receipt or a write-back step receipt.
- The question strip has no Backcasting hand-off.
- Only the TAR twin has an address. Every other hand-off shows the target path and offers no open action.
- Semantic release gate 6 covers `DENY` over `ALLOW`, revoked, expired and backdated grants and the `r25_holdout` split. It shows `PASS` in the fixture. That is a synthetic status. No test here runs the gate in any of its three engines, so nothing behind the status exercises expired or backdated grants. The boundary tests in this section check the mock server's own grant rule and not the gate.
- No test mounts `PrototypeApp.tsx` or runs an effect. Every screen test renders static markup. The rules the app applies are tested in `appState.ts`, which includes the console rule of the Explorer. The wiring of those rules to the components, and the focus effect of the Explorer, are NOT_EVALUATED by a test.
- The strip on Mission Command and the Explorer can disagree about related records. The server reads the links among all admitted records. The Explorer reads the 25 record types it draws.
- This work answers five points of the second review with a reason and changes no code for them. Each answer is a property of the mock, and section 9 lists what stays open for the live binding:
  - A proposal's own estimate shows to every reader of the proposal, under the proposal's grant. `schemas/v2/action_proposal.schema.json` holds the estimate on the proposal.
  - The status and the authority class of a proposal show to every reader of the proposal. In the same schema both are the proposal's own fields.
  - A decision record has the scope of its proposal. A test pins this. The mock does not model a decision record in another scope.
  - A proposal whose OT target the reader may not see stays `PROHIBITED`. The safety rule fails closed, and the refusal names nothing.
  - All Crosswalk Assertions sit in one grant scope, and a test pins this. The refusal of a second accepted assertion relies on it. With rivals in different scopes that refusal would tell a reader about an assertion the reader may not see.
- The Crosswalk group rule has one effect that a steward may not expect. When a child branch rejects one member of a group and decides nothing else, a member that the parent accepted reads on the child as the fixture states it.
- A keyboard and screen-reader pass is NOT_EVALUATED beyond the hand-off dialog.
- The mock records are NOT_EVALUATED against `schemas/v2/`.
- The policy rules listed in section 7 are NOT_EVALUATED in the mock.
- The 42,000 dollar and 78,000 dollar figures on the two released model runs are prototype figures. They exist so that the mock can show an approval that passes the released-model rule.

Not run, and why:

- The Playwright suite. It covers the production app, which this work does not change.
- Any check against a live backend. None exists for World Model v2.

The results of the full `scripts/check.sh` run and of the independent reviews are recorded in the pull request for this work.

## 9. Decisions for the owner

The owner answered all nine on 2026-12-25 and selected "agree with the recommendation" for each. Every note field was empty. [ADR-0101](../../../docs/adr/0101-ppc-core-app-ux-design-decisions.md) is the record, and the owner's form answers are saved in `docs/adr/answers/2026-12-25-ppc-core-app-ux-design-review.md`.

The first six affect what gets built. The last three are rules the prototype had to choose to pass its own leak test.

The "Recommendation agreed" column gives the line the answer form showed, which is what the owner agreed with.

| # | Decision | Recommendation agreed | Owner's answer | Why it matters |
|---|---|---|---|---|
| 1 | ICE diagnostics inside `apps/web`. ADR-0100 allows the view in `apps/web`, EDI or the TAR twin | Land ADR-0100 before the ICE screen is built, and confirm `apps/web` as the place for the view | Agree with the recommendation | ADR-0100 merged in pull request #282 at `2026-12-25T03:08:23Z`, so the condition is met |
| 2 | Does Backcasting embed ECE screens or link to a separate ECE app | Link | Agree with the recommendation | It sets how many applications a reader moves between. ADR-0099 gives ECE its own application |
| 3 | How `branch_id` and `cutoff_utc` reach a sibling app | The link carries them as a request and the target binds its own context | Agree with the recommendation | A cutoff in a URL that the target trusts is a way around the cutoff |
| 4 | What happens to today's seven tabs | Keep the current app until the new screens reach the same coverage | Agree with the recommendation | Removing them early loses the coverage of the 16 Playwright tests. The review page said 13, which was a miscount |
| 5 | The five stage names on screen | ADR-0098 names, with the brief's wording as subtitles | Agree with the recommendation | The brief and the ADR name the stages differently |
| 6 | How live-branch records in April to June 2028 relate to the `r25_holdout` split | Treat live-branch records as their own split and keep `r25_holdout` closed | Agree with the recommendation | The live story sits inside the holdout months |
| 7 | May a Crosswalk Assertion show the canonical identifier of a record the steward cannot read | Yes, the identifier only | Agree with the recommendation | This is the one exemption in the leak test. The server gives it to the `IDENTITY_STEWARD` only. No other reader sees the identifier without its target record |
| 8 | What does an approver see when a write-back is blocked by a cause in a domain they cannot read | A reason code on the step, and the cause record only if the reader may see it | Agree with the recommendation | It decides how much a receipt reveals |
| 9 | Are evidence statements on an Option admitted one at a time with their basis record | Yes | Agree with the recommendation | Without it a derived record restates hidden facts |

Two actions were in this section's earlier, longer recommendations and not in the form line. They are not decided:

- Decision 3: move to an opaque handle issued by the server before real access control exists.
- Decision 4: retire the Evidence tab, the Backcast panel and the Telemetry tab in favor of links once the new screens reach the same coverage. The review page called all three "tabs". Backcast is a panel inside the overview tab.

The second review round raised five questions, and the extra review raised a sixth, question F. The owner has not answered them. Each line gives what the mock does today and a recommendation.

| Question | Open question | What the mock does | Recommendation |
|---|---|---|---|
| A | May a Branch id or label describe an event? Ticket #273 names the live branch `live-tar5a-early-8h` | Uses neutral ids and labels, for example `live-forward-01` | Keep neutral ids. Every reader receives a Branch id, and ADR-0101 exempts only the steward's canonical identifier |
| B | What does a reader of a proposal see when a decision record, or an input of the policy check, has another grant scope? | Creates every decision record in the proposal's scope. Shows the policy result to every reader of the proposal | Decide it with the live binding. The server must keep a decision final whatever the reader sees |
| C | May a role use an action grant without the right to read the grant record? | Yes. The server checks the grant itself and tells the approver the result | Keep the two rights apart, as the mock does |
| D | Does a fork freeze the Crosswalk decisions recorded at that instant? When a child decides one member of a conflict, does it keep the parent's decisions on the other members? How does a steward close a conflict when every member is rejected? | A parent's decision at or before the fork is inherited. When the child decides any member of a conflict, its own decisions replace what it inherits for the whole conflict. A conflict with every member rejected stays open until a new assertion is proposed | Confirm both in WM2-03 (#266), which owns the crosswalk, before the live binding |
| E | Must the approving example rest on a released model run and a volume at 60 degrees Fahrenheit, as ADR-0056 G3-b says? | Yes. An assumed estimate escalates | Keep the rule. The two run figures are prototype figures |
| F | May a plant grant show the previous and the new availability time of a unit to a reader who holds no grant for the maintenance event behind the change? | Yes. The two times are own fields of the availability record, and its title states no interval. A reader of both times can subtract one from the other | Confirm which domain writes the two times against the single-writer matrix of ADR-0094 before the live binding. The text of ADR-0094 names no writer for asset availability |

A Wayfinder map is needed before the build starts. #257 defers these screens to a separate track, and I found no map or tickets for the PPC part of it.

## 10. Assumptions and unknowns

- The grant scope names are a mock vocabulary. `contracts.ts` has 16 values, which are 13 read scopes and 3 approval scopes. WM2-02 owns the real one.
- The four branch ids are placeholders: `wm2-baseline`, `live-forward-01`, `whatif-draft-01` and `scenario-c-01`.
- The prototype has 8 personas, one for each of 8 of the 9 roles in `schemas/v2/workforce_v2_role.schema.json`. It has none for VP Supply and Operations. The full roster is larger.
- The `IDENTITY_STEWARD` persona is SYNTHETIC. Real ownership under ADR-0056 stays `OWNER_PENDING`.
- A revoked grant stops applying to every view whose cutoff is at or after the revocation. Views at an earlier cutoff keep it. This reading of "non-retroactive" needs confirmation against ADR-0093.
- ERPNext links use the version 15 route `/app/<doctype>/<name>`. Version 16 moved the prefix to `/desk` [61]. The prefix must be a setting.
- OpenMetadata links use `/table/<fqn>/lineage`, taken from the UI route constants [62]. No documentation page confirms it.
- Whether ERPNext can enforce a cutoff is NOT_ESTABLISHED. Links to it therefore carry no cutoff, and the hand-off dialog says the page can show later changes.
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
