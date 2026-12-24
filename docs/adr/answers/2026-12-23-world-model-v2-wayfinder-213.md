# Owner answers: PPC World Model v2 Wayfinder map #213 (2026-12-21 to 2026-12-23)

This record preserves the full resolution comments (owner verbatim replies and the exact options presented and accepted) from all 11 closed grilling tickets on Wayfinder map [#213](https://github.com/aadehamid/pearland-petroleum-corporation/issues/213) (`PPC World Model v2: Shared Synthetic Data and Headless Integration`), plus the 2026-12-23 `/to-spec` consolidation confirmation. Research tickets (`#219`, `#220`, `#221`, `#234`, `#236`) supplied cited evidence without owner approval replies.

Each comment below is copied verbatim from GitHub API issue exports so every bounded decision and `"yes to all"` reply can be audited inside this repository. Nothing is added to any `"yes to all"` reply.

## `/to-spec` consolidation confirmation (2026-12-23, interactive session)

Owner selected all four recommended options when converting Wayfinder map `#213` into specification [#257](https://github.com/aadehamid/pearland-petroleum-corporation/issues/257), `GLOSSARY.md` updates, and `ADR-0092` through `ADR-0098`:

1. Testing seams: `(Recommended) Approved — use these five existing highest-level PPC seams`
2. Clock reconciliation (`#223`/`#225` vs `#226`): `(Recommended) Keep both explicitly with UTC _utc suffixes in the superset schema: artifact lifecycle (7 clocks) plus event/query clocks (observed_at_utc, cutoff_utc)`
3. `GLOSSARY.md` additions: `(Recommended) Add all six: Access Grant, Release Authorization, Operational Permit, Crosswalk Assertion, Reliance Link, VERIFICATION_DRIFT`
4. ADR structure: `(Recommended) Thematic sequential ADRs (ADR-0092 to ADR-0098) covering calendar, workforce, runtime/conservation, generation/Kimi, storage/Relate/R2, projections/ontology, and live write-back/verification — each amending prior ADRs cleanly`

## Verbatim GitHub issue resolution comments

### Issue [#217](https://github.com/aadehamid/pearland-petroleum-corporation/issues/217): Unified PPC canonical calendar and scenario co-location

#### Comment [7924442938](https://github.com/aadehamid/pearland-petroleum-corporation/issues/217#issuecomment-7924442938) (2026-12-21T19:48:27Z)

<!-- BEGIN VERBATIM GITHUB COMMENT -->
## Resolution

The owner locked all ten decisions across two grilling rounds on 2026-12-21. All ten answers accepted the recommended options verbatim (captured via interactive `ask_question` prompts, with no custom text added).

### Locked decisions (owner's selected options)

1. **Q1 — Minimal baseline calendar span: Which single unbroken Canonical World operating window should PPC v2 generate once?**
   Owner selected: `(Recommended) 36 continuous monthly closes (2025-07-01 through 2028-06-30), keeping M01-M12, Backcasting 2026-09, and TAR-5A-2028 on their existing dates, with TAR-5A-2025 as pre-opening prior-campaign history`

2. **Q2 — Ending J29 / #148 isolation: How should v2 connect the split diesel customer delivery to the shared customer and tank ledger?**
   Owner selected: `(Recommended) Map v2's split diesel delivery onto CUST-07 at TERM-03 ($6.50/bbl penalty) on the shared monthly tankage and LOT-44 lineage, keeping frozen v1 j29_customer_delivery.py unchanged as a regression fixture`

3. **Q3 — Closing the TK-301 to TERM-03 ULSD route gap: Which physical topology fix belongs in v2?**
   Owner selected: `(Recommended) Add an explicit TK-301 -> TERM-03 (or TERM-01 -> TERM-03) ULSD transfer route in an additive v2 design basis, leaving frozen refinery_a_design_basis.yaml untouched`

4. **Q4 — Scenario C (2017 Hurricane Harvey) placement: How should Scenario C relate to the unified v2 calendar?**
   Owner selected: `(Recommended) Keep Scenario C on its real 2017-08-24..2017-08-31 NOAA/EIA dates as a separate historical weather-stress Branch (scn-c-harvey-2017), excluded from the 2025-07+ continuous monthly close chain`

5. **Q5 — Canonical clock storage and DST fall-back rule: How should PPC v2 store timestamps and handle repeated fall-back hours (such as 2025-11-02)?**
   Owner selected: `(Recommended) Store and order internally in strict UTC Z (microsecond precision), project America/Chicago with explicit numeric offsets (-05:00 / -06:00) at site/business-day/contract boundaries, and allow fold == 1 disambiguated by offset`

6. **Q6 — Opening instant, "now" checkpoint, and active forward window: Where should the Canonical World separate committed history from live forward Branches?**
   Owner selected: `(Recommended) Opening stock at 2025-07-01T05:00:00Z (Chicago midnight); primary "now" checkpoint at 2028-04-01T05:00:00Z (Unit 5A T-0); named close checkpoints at every month-end (including 2026-06 and 2026-09); active live-forward window 2028-04-01 through 2028-06-30 (covering May turnaround execution and the 8-hour early-completion Branch)`

7. **Q7 — Co-locating SCN-A, SCN-B (LOT-44), J29 (CUST-07), and Backcasting (2026-09): How should those scenarios share the calendar?**
   Owner selected: `(Recommended) Keep SCN-A (K-201 derate) and SCN-B (LOT-44 hold) on 2026-06-15, run v2's CUST-07 split diesel delivery on 2026-06-14..17 (directly exposed to LOT-44 and SCN-A), and keep Backcasting's SO-704-1 order in 2026-09 for the same CUST-07 account`

8. **Q8 — Placement of consecutive blends (#147 / J28): Where should the two consecutive blend commitments sit on the 36-month calendar?**
   Owner selected: `(Recommended) Primary #147 BOB/RVP pair across the spring RVP tightening boundary (2026-03-30 to 2026-04-02, 8.4 -> 7.8 psi) plus a ULSD consecutive-blend control during 2026-06 (M12) tied to LOT-44`

9. **Q9 — Physical ULSD route shape to TERM-03: In the additive v2 design basis, which line feeds TERM-03?**
   Owner selected: `(Recommended) Direct spur LINE-ULSD-DISP-T3 from TK-301 to TERM-03 (parallel to LINE-ULSD-DISP to TERM-01, sharing TK-301 control volume without coupling to TERM-01 rack/marine dispatch)`

10. **Q10 — Calendar messiness rules across period boundaries: How should cutoffs, late invoices, shift handovers, and turnaround carryovers behave across the 36 months?**
    Owner selected: `(Recommended) First-class cross-boundary calendar rules: 00:00 America/Chicago business-day cutoffs (23h/25h DST days), two 12h Chicago-anchored shifts (06:00/18:00, yielding 11h/13h night shifts on DST days), hard monthly close_at_utc where late invoices post as prior-period adjustments or versioned reopened closes, and TAR-5A-2025/2028 carryovers linked across boundaries`

### Context and verified facts (agent notes)

- Existing frozen artifacts remain untouched: `fixtures/golden/refinery_a_design_basis.yaml` (`ADR-0069`), the 384-document `PPC-018` catalog (`ADR-0081`), and `evaluations/j29_customer_delivery.py` stay intact as regression fixtures.
- Verified `America/Chicago` DST transitions inside `2025-07-01` through `2028-06-30` (via Python `zoneinfo`):
  - Fall-back (25-hour business day, `-05:00` to `-06:00` at `07:00Z`): `2025-11-02`, `2026-11-01`, `2027-11-07`.
  - Spring-forward (23-hour business day, `-06:00` to `-05:00` at `08:00Z`): `2026-03-08`, `2027-03-14`, `2028-03-12`.
- Existing baseline sources checked: `generators/ppc018_world_alignment.py:53-65` (`M01`-`M12`, `2025-07`..`2026-06`), `generators/unit5a_v2_domain_bundle.py:72-84, 511-550` (`T-12` `2027-04-01Z` to `T-0` `2028-04-01Z`, planned window `2028-05-06..2028-05-14`), `fixtures/golden/refinery_a_design_basis.yaml:263, 313` (`LINE-ULSD-DISP` and `CUST-07`), `evaluations/j29_customer_delivery.py:288-325, 340` (`fold != 0` guard and June 2026 dates), and `downstream-backcasting/docs/registers/ppc-inputs.csv:25` (`R24`).
- Note on terminology: this decision uses PPC `GLOSSARY.md` terms (**Canonical World** and **Branch**). No `GLOSSARY.md` or ADR files were modified in this ticket session; formalizing any v2 ADR or additive design basis file belongs to the specification/build phase.
- Details not decided here (deferred to downstream tickets): `ingested_at` vs `delivered_at` 60-second cutoff rule (`#223`/`#224`), multi-year compute tiering and storage budgets (`Not yet specified` on map `#213`), and exact `TAR-5A-2028` 8-hour early-completion event timestamps inside the `2028-05` execution window (`#226`).
<!-- END VERBATIM GITHUB COMMENT -->

### Issue [#218](https://github.com/aadehamid/pearland-petroleum-corporation/issues/218): Minimal PPC workforce, roles, and authority ownership

#### Comment [7927878807](https://github.com/aadehamid/pearland-petroleum-corporation/issues/218#issuecomment-7927878807) (2026-12-21T21:54:46Z)

<!-- BEGIN VERBATIM GITHUB COMMENT -->
## Resolution

The owner locked all twelve decisions across two grilling rounds on 2026-12-21. All twelve answers accepted the recommended options verbatim (captured via interactive `ask_question` prompts, with no custom text added).

### Locked decisions (owner's selected options)

1. **Q1 (ADR amendment boundary): Should PPC record a new v2 ADR that amends ADR-0042 and ADR-0082 to own a minimal Canonical World workforce, role, and authority slice while keeping full HR and talent analytics in enterprise-people-graph and leaving frozen v1/unit5a-v2 artifacts untouched?**
   Owner selected: `(Recommended) Write a new v2 ADR amending ADR-0042 and ADR-0082 so PPC owns the minimal workforce, role, and authority slice, leaving frozen unit5a-v1/, unit5a-v2/ (Proposed ADR-0083), and PPC-018 unchanged as regression fixtures`

2. **Q2 (Minimal workforce entity set): Which exact workforce entities should PPC v2 generate once in the Canonical World so enterprise-people-graph stays cleanly attachable later?**
   Owner selected: `(Recommended) Generate the minimal 11-entity slice: Person, OrgUnit, Organization (external/contractor), Role, Position, Assignment (dated, half-open), ReportingLine, Delegation, ShiftRoster (12h Chicago shifts from #217), AuthorityPolicy, and SourceUserIdentity (with Employment status on Assignment, excluding HR ratings/goals/skills/promotions)`

3. **Q3 (Canonical role taxonomy and persona collisions): Should PPC v2 establish one canonical role catalog with distinct opaque person IDs (resolving the Priya Nair and Hannah Lind collisions) and versioned crosswalks to PPC-018, unit5a-v2/TAR, and Backcasting?**
   Owner selected: `(Recommended) Define one canonical PPC v2 role catalog (~22 roles across Operations, Maintenance/TAR, Safety/Inspection, Lab/LIMS, Supply/Planning/Scheduling, Commercial/Trading, Finance/Credit/Control, Assurance/Risk/Audit, Data/IT, IDENTITY_STEWARD, and Contractor Reviewer), split Priya Nair and align Hannah Lind into distinct opaque PER-xxx IDs, and project outward via versioned crosswalks to PPC-018 (14), unit5a-v2/TAR (7+7), and Backcasting (3 lowercase)`

4. **Q4 (Disambiguating "grant"): In the repo today, AccessGrant (R03, reader_as_of.py) means data/channel permission while J29 "grants" (GRANT-2901-1) mean laboratory lot release. Should PPC v2 separate these into Access Grant and Release Authorization (plus Operational Permit)?**
   Owner selected: `(Recommended) Separate the two concepts: keep Access Grant strictly for data/channel/action authorization (R03, reader_as_of.py), and name lot/dispatch/work clearances Release Authorization (or Operational Permit for LOTO/MOC/SIMOPS), defining both in GLOSSARY.md`

5. **Q5 (Workforce headcount scale): How many named synthetic people should the minimal PPC v2 baseline generate?**
   Owner selected: `(Recommended) ~30-40 named people (leaders, planners, schedulers, traders, finance, safety/inspection, lab, assurance, plus 4-crew 24x7 shift supervisors and lead operators for realistic handoffs/OOO) plus aggregate craft_daily_caps for contractor labor (no invented biographies for hundreds of craft workers)`

6. **Q6 (Standards and ontology alignment): Should PPC v2 align its workforce slice to W3C ORG IRIs and ds-business-process/1.0 party/RACI boundaries (keeping design-time RACI separate from runtime assignments and actions) while mirroring EPG LIONG-006's separation?**
   Owner selected: `(Recommended) Reference W3C ORG IRIs (org:Organization, org:FormalOrganization, org:OrganizationalUnit, org:Role, org:Site, org:Membership) and ds-business-process/1.0 party classes (party:Party, party:Person, party:Organization, party:ExternalIdentifier, party:PartyRole as a dated node), keep orgm:ResponsibilityAssignment strictly design-time RACI, and mirror EPG LIONG-006 opaque IDs and SourceIdentityMapping boundaries`

7. **Q7 (IDENTITY_STEWARD and OWNER_PENDING): Should PPC v2 keep real-repo governance and ADR-0056 ownership as OWNER_PENDING while using a clearly labeled SYNTHETIC Site Identity Steward role inside the simulation?**
   Owner selected: `(Recommended) Keep real-repo custodians, signatories, and ADR-0056 ownership as OWNER_PENDING (never fabricated), while giving the synthetic v2 Canonical World a clearly labeled SYNTHETIC Site Identity Steward role solely for simulation and testing`

8. **Q8 (Authorization, R03 access, and OT DMZ rules): Should AuthorityPolicy and AccessGrant enforce deny-precedence, revocation history, server-bound session cutoffs, maker-checker separation, and the L0-L2 no-write / L3-L4 staged-approval boundary?**
   Owner selected: `(Recommended) Default-deny with DENY precedence over ALLOW, mandatory recorded_at_utc <= cutoff and half-open [valid_from, valid_until) intervals, non-retroactive revocations, server-bound max session cutoff, maker-checker segregation of duties for sensitive approvals, and zero autonomous L0-L2 OT writes (human-approved staged proposals for L3-L4 only)`

9. **Q9 (R22 decision history and ECE role_scope): Should PPC v2 split eligibility, reading, reliance, authorization (with delegation tracking), and execution into five distinct records and emit per-role ECE visibility instead of comma-joined role_scope strings?**
   Owner selected: `(Recommended) Track five distinct dated records per decision (eligible_principals, read_receipt, relied_on_evidence, authorization_decision with acting_for_assignment_id, and executed_action) plus ShiftRoster links, structured dissent/override records, and per-role ECE visibility (replacing comma-joined role_scope strings)`

10. **Q10 (Organizational messiness catalog): Should the minimal v2 workforce generator include all six deterministic organizational messiness cases above as baseline realism and negative-control tests?**
    Owner selected: `(Recommended) Include all six deterministic fault/messiness cases: (1) OOO/sick-leave delegations (including one expired), (2) 12h Chicago shift handoffs (including DST 11h/13h), (3) expired/revoked AccessGrants plus a backdated-grant negative control, (4) unauthorized wrong-role/contractor requests, (5) mismatched HR/ERP/CMMS/P6/LIMS/TAS/email user IDs (plus one renamed/recycled login and one unmapped orphan ID), and (6) dual-hatting plus one vacant seat covered by an acting ReportingLine`

11. **Q11 (Consumer projections replacing ad-hoc role lists): Should PPC v2 emit deterministic per-consumer projections from one canonical workforce_v2 slice while leaving frozen unit5a-v2/people/unit5a-epg-roles.json untouched as a regression fixture?**
    Owner selected: `(Recommended) Generate one canonical workforce_v2 slice and emit read-only projections for unit5a/TAR (preserving craft_daily_caps and contractor area lanes), Backcasting (3-role mapping + R03/R22), ECE (per-role visibility + PER-xxx authors), and ERP/CMMS/P6 (divergent native user IDs), keeping frozen unit5a-v2/people/unit5a-epg-roles.json intact`

12. **Q12 (Ticket closure scope): Should we keep #218 decision-only like #217 and defer ADR/GLOSSARY.md edits to the specification and build phase?**
    Owner selected: `(Recommended) Keep #218 decision-only (matching #217): record all locked decisions verbatim on #218 and map #213, and defer writing the new v2 ADR, GLOSSARY.md additions (Access Grant, Release Authorization, Operational Permit), and crosswalk files to the spec/build phase`

### Context and verified facts (agent notes)

- Frozen artifacts left untouched: `unit5a-v1/`, `unit5a-v2/people/unit5a-epg-roles.json` (`Proposed` `ADR-0083`), and the 384-document `PPC-018` catalog (`ADR-0081`).
- Verified collisions and taxonomy splits in current code:
  - `generators/ppc018_corpus_catalog.py` defines 14 `ROLE_PERSONAS` (`Product Scheduler` = `"Priya Nair"`, `Reliability Engineer` = `"Hannah Lindqvist"`, `Credit Analyst` = `"Nadia Okafor"`).
  - `generators/unit5a_v2_domain_bundle.py` defines 7 `allowed_roles` plus 7 named `authorities` (`Process Safety Lead` = `"Priya Nair (Synthetic)"`, `Materials & Logistics Lead` = `"Hannah Lind (Synthetic)"`, `Lead Inspection Engineer` = `"David Okafor (Synthetic)"`) and 3 contractors (`CONT-5A-MECH`, `CONT-5A-CAT`, `CONT-5A-NDE`) with `craft_daily_caps`.
  - `downstream-backcasting/backcasting/records.py` defines 3 lowercase roles (`planner`, `controller`, `assurance`).
  - `evaluations/j29_customer_delivery.py` uses `"grants"` (`GRANT-2901-1`, `authority: "laboratory-release"`, `cumulative_bbl`) for lot release clearance and keeps governance sign-offs as `UNSIGNED_SYNTHETIC_OWNER_PENDING`.
  - `lakehouse/delta/reader_as_of.py` (`AccessGrant`, `DeliveryReceipt`) and `generators/unit5a_access.py` model read/channel access grants with `recorded_at_utc` and half-open validity intervals.
  - `downstream_oil_and_gas_ontology_release` (`origin/ds-business-process/1.0`) defines `orgm:ResponsibilityAssignment` as design-time RACI (referencing W3C ORG IRIs by IRI without importing) and `party:Party` / `party:Person` / `party:Organization` / `party:ExternalIdentifier` / `party:PartyRole` as dated nodes.
  - `enterprise-people-graph` (`LIONG-006`) separates `Person`, `Organization`/`BusinessUnit`/`Department`/`Team`/`Site`, `Employment`, `Role`, `Position`, `Assignment`, `ReportingRelationship`, and `SourceIdentityMapping` from HR talent analytics (`JobFamily`, `CareerTrack`, `JobLevel`, `Goal`, `ReviewCycle`, `SkillInference`).
- Note on terminology: this ticket uses PPC `GLOSSARY.md` terms (**Canonical World**, **Identity Steward (`IDENTITY_STEWARD`)**, **UNRESOLVED**, **UNKNOWN**). No `GLOSSARY.md` or ADR files were modified in this ticket session per Q12.
- Deferred to spec/build phase and downstream tickets: drafting the new v2 ADR amending `ADR-0042` and `ADR-0082`, updating `GLOSSARY.md` with **Access Grant**, **Release Authorization**, and **Operational Permit**, authoring the exact ~22-role catalog and ~30-40-person roster, and wiring `workforce_v2` projections in `#223`, `#224`, `#225`, and `#226`.
<!-- END VERBATIM GITHUB COMMENT -->

### Issue [#222](https://github.com/aadehamid/pearland-petroleum-corporation/issues/222): Simulation runtime stack and state-authority matrix

#### Comment [7930595829](https://github.com/aadehamid/pearland-petroleum-corporation/issues/222#issuecomment-7930595829) (2026-12-21T23:42:22Z)

<!-- BEGIN VERBATIM GITHUB COMMENT -->
## Resolution

The owner locked all thirteen decisions across two grilling rounds on 2026-12-21. In both rounds, the owner accepted every recommended option verbatim by replying `"Yes to all"`.

### Locked decisions (owner's verbatim acceptance: `"Yes to all"` for Round 1 and Round 2)

#### Round 1 (owner reply: `"Yes to all"`)

1. **Q1 — External stack keep, defer, and reject rulings**
   Accepted option: `Yes. Keep the existing verified core and defer/reject IDAES, eventsourcing, Mesa, Stockpyl, and HELICS for the v2 baseline.`
   Scope covered: keep `RefineryWorldKernel`, `PairedTransferState`, `IntervalControlState`, `CasADi` with `SUNDIALS IDAS` and `MUMPS`-only `Ipopt`, `thermo`/`chemicals`, `Pyomo` with `HiGHS` for the **Planning LP**, and `OR-Tools` CP-SAT for offline turnaround shift leveling; defer/reject `IDAES`, `eventsourcing`, `Mesa`, `Stockpyl`, and `HELICS` for the minimal v2 baseline.

2. **Q2 — Discrete operational and commercial queues (pure-Python companion vs SimPy 4.1.2)**
   Accepted option: `Yes. Build a pure-Python deterministic heapq resource-queue companion with native canonical JSON checkpoints and keep SimPy deferred unless coroutine syntax becomes necessary later.`
   Scope covered: truck rack bays, lab instrument/technician turnaround, live maintenance crew and permit queues, role-bounded approval queues, and berth/dock/pipeline/rail contention.

3. **Q3 — Accounting ledger, finance outbox, and ERPNext boundary**
   Accepted option: `Yes. Own refinery settlement rules and a thin branch-forkable double-entry subledger in PPC, persist FinancePostingOutboxAdapter in SQLite, keep ERPNext v15.58.0 optional over REST, and reject/defer python-accounting 2.1.0.`

4. **Q4 — Single-owner state-authority matrix (9 domains)**
   Accepted option: `Yes. Lock this 8-domain single-writer matrix with Lab/Quality modeled as a separate 9th row (so Lab owns assays and Release Authorization, and Plant/Physics transitions tank QUALITY_HOLD state only upon receiving a valid clearance event).`
   Canonical single-writer matrix:
   - **Plant / Physics:** `RefineryWorldKernel` (plus `PairedTransferState`, `IntervalControlState`, and dynamic FCC/aging modules) — tank mass, sulfur, composition, unit states, utility headers, transit/loss/diversion buckets, `QUALITY_HOLD` physical flags.
   - **Engineering Config:** Versioned additive v2 design-basis registry (leaving frozen `refinery_a_design_basis.yaml` intact) — immutable topology (`LINE-ULSD-DISP-T3`), capacities, unit envelopes, static tag definitions (versioned at epoch or `MOC` effective time).
   - **Commercial / CRM:** Commercial order and contract state module (projecting optionally to Twenty CRM) — customer orders, contracts, pricing formulas, laytime/demurrage obligations, delivery commitments, customer credit exposure.
   - **Supply Chain / Logistics:** Logistics and queue companion module — rack/dock/berth/rail/pipeline nominations, slot reservations, transit scheduling, carrier batch IDs, ATP projections (emits transfer commands to Plant/Physics).
   - **Maintenance / TAR:** Maintenance and turnaround state module (with `OR-Tools` CP-SAT as offline planner only) — equipment health/work orders, Unit 5A critical-path tasks, craft demand, **Operational Permit** state (LOTO/MOC/SIMOPS).
   - **Workforce / Authority:** `workforce_v2` slice (decided in [Minimal PPC workforce, roles, and authority ownership](https://github.com/aadehamid/pearland-petroleum-corporation/issues/218)) — the 11-entity roster (`Person`, `OrgUnit`, `Organization`, `Role`, `Position`, `Assignment`, `ReportingLine`, `Delegation`, `ShiftRoster`, `AuthorityPolicy`, `SourceUserIdentity`).
   - **Finance / GL:** PPC settlement ledger and double-entry subledger (plus SQLite finance outbox, projecting optionally to ERPNext) — integer-cent journal entries, cost/valuation layers, accruals, provisional/final invoices, `UNKNOWN_COST` holds, credit-limit balances.
   - **Access / Grants:** Governance and access ledger (`reader_as_of` / `R03` policy engine) — **Access Grant** records, revocations, delivery receipts, reader cutoffs (distinct from **Release Authorization** and **Operational Permit** per `#218`).
   - **Lab / Quality:** Lab/LIMS quality gate module — sample records, ASTM assays, and **Release Authorization** (lot clearance events feeding Plant/Physics to clear `QUALITY_HOLD`).

5. **Q5 — Hybrid master-clock coupling across continuous and discrete modules**
   Accepted option: `Yes. Keep RefineryWorldKernel as the sole master clock with exact minimum-boundary stepping, deterministic (effective_at_utc, priority, slot) ordering, and kernel.draw_uniform(stream_key) for all stochastic draws.`
   Boundary formula: `min(target_utc, next_WorldEvent, 60s_grid, next_discrete_queue_event, next_control_interval)` in strict UTC `Z` microseconds (per `#217`).

6. **Q6 — Fidelity-tier boundary rule across the 36-month baseline**
   Accepted option: `Yes. Run EQ-01..EQ-08 continuously across the 36-month baseline and attach CasADi + SUNDIALS IDAS dynamic windows (and optional 1-second telemetry) only on declared event windows, preserving continuous conserved state across every boundary.`

7. **Q7 — Real-world source-system lag and fault isolation outside the Canonical World**
   Accepted option: `Yes. Keep Canonical World conservation-exact and isolate all measurement faults, lag, duplicates, and restatements inside read-side Source Record projection adapters backed by hidden realism priors.`

#### Round 2 (owner reply: `"Yes to all"`)

8. **Q8 — Resource-queue companion checkpointing and contention rules**
   Accepted option: `Yes. Use a separate ppc-resource-queue/1 canonical JSON checkpoint envelope with deterministic priority-plus-FIFO ordering and those four queue rules.`
   Four rules: rush priority for safety/spec-hold LIMS samples, breakdown preemption for maintenance crews, balking/requeue with demurrage laytime tracking on missed rack/berth windows, and SLA escalation timers on approval queues. Preserves `_MODEL` hashes on `world_kernel.py` untouched.

9. **Q9 — Minimal PPC double-entry subledger rules**
   Accepted option: `Yes. Use integer-cent/Fraction double-entry journals, moving weighted-average perpetual inventory valuation, provisional-to-final reversal/true-up pairs, fail-closed UNKNOWN_COST holds, and hard credit-limit gates with explicit Credit Manager override events.`

10. **Q10 — Durable SQLite FinancePostingOutboxAdapter failure and recovery contract**
    Accepted option: `Yes. Share the SQLite WAL database with AtomicStagingInboxService, enforce idempotency keys, dead-letter non-transient errors, and raise RECOVERY_GAP on missing restore tails.`

11. **Q11 — Cross-domain command, validation, and atomic rollback rule**
    Accepted option: `Yes. Require typed, idempotent, authorization-referenced command envelopes across all 9 domains, explicit rejection/quarantine records, and _restore_in_place-parity rollback on partial failure.`
    Required envelope fields: `idempotency_key`, `effective_at_utc`, `source_domain`, `target_domain`, and `authorization_ref` (when gated by an **Access Grant**, **Release Authorization**, or **Operational Permit**).

12. **Q12 — Conservation handoff across reduced-order and dynamic fidelity tiers**
    Accepted option: `Yes. Enforce hard boundary conservation checks (<= 1e-6 mass/elemental/sulfur, <= 1e-4 energy, 0-cent GL), log model deltas explicitly, halt on violation, and reserve restate() onto a new Branch strictly for corrected physical inputs.`

13. **Q13 — Ticket closure scope**
    Accepted option: `Yes. Keep #222 decision-only and defer the ADR and GLOSSARY.md updates to the spec/build phase.`

### Context and verified facts (agent notes)

- Governing existing ADRs aligned with these rulings: `ADR-0043` (1-minute canonical grid and optional 1-second telemetry projection), `ADR-0048` (`Pyomo` + `HiGHS` **Planning LP**), `ADR-0070` (`CasADi + SUNDIALS IDAS`, `MUMPS`-only `Ipopt`, and non-mutating `v2` observable/hidden tag split keeping realism priors hidden), `ADR-0080` (opt-in local `ERPNext v15.58.0` Compose profile over REST), and `ADR-0088` (`OR-Tools` CP-SAT offline turnaround scheduling).
- Primary PPC code verified:
  - `generators/world_kernel.py`, `generators/world_checkpoint.py` (`ppc-local-cut/2`), `generators/time_grid_integrator.py` (`ppc-time-grid-control/1`), `generators/paired_transfer.py` (`ppc-paired-transfer/2`).
  - `generators/fcc_dynamic_dae.py` and `generators/fcc_coke_stock_balance.py` (`casadi`), `generators/wm3_plantwide_aging.py` (`thermo`, `chemicals`).
  - `intelligence/optimization/planning_lp.py` and `resource_constraints.py` (`pyomo` + `highspy`), `intelligence/optimization/unit5a_schedule.py` (`ortools`).
  - `integration/outbox_inbox_service.py` (`AtomicStagingInboxService` in SQLite WAL; `FinancePostingOutboxAdapter` currently in-memory Python dicts).
- Research inputs consulted: [`docs/research/ppc-runtime-and-ledger.md`](https://github.com/aadehamid/pearland-petroleum-corporation/blob/research/ppc-runtime-and-ledger/docs/research/ppc-runtime-and-ledger.md), [`docs/research/ppc-r01-r27-ece-gap.md`](https://github.com/aadehamid/pearland-petroleum-corporation/blob/research/ppc-r01-r27-ece-gap/docs/research/ppc-r01-r27-ece-gap.md), and [`docs/research/downstream-realworld-messiness.md`](https://github.com/aadehamid/pearland-petroleum-corporation/blob/research/downstream-realworld-messiness/docs/research/downstream-realworld-messiness.md).
- No repository files, ADRs, or `GLOSSARY.md` entries were modified in this session per Q13.
- Deferred to the spec/build phase and downstream tickets: drafting the new v2 runtime and state-authority ADR, implementing `ppc-resource-queue/1`, the double-entry subledger, and SQLite-backed `FinancePostingOutboxAdapter`, and measuring multi-year runtime/storage budgets (`Not yet specified` on map `#213`).
<!-- END VERBATIM GITHUB COMMENT -->

#### Comment [7932073179](https://github.com/aadehamid/pearland-petroleum-corporation/issues/222#issuecomment-7932073179) (2026-12-22T00:45:34Z)

<!-- BEGIN VERBATIM GITHUB COMMENT -->
## Resolution

The owner locked all fourteen decisions across two grilling rounds on 2026-12-21. Both rounds accepted every recommended option verbatim (`"Yes to all"` for Round 1 Q1–Q9; `"yes to all"` for Round 2 Q10–Q14).

### Locked decisions (owner's verbatim replies and accepted options)

#### Round 1 — owner reply: `"Yes to all"`

1. **Q1 — Keep, defer, and reject rulings for the simulation stack**
   Accepted recommendation: Keep `RefineryWorldKernel`, `PairedTransferState`, `IntervalControlState`, CasADi with SUNDIALS IDAS (`Ipopt` with `MUMPS` only, per `ADR-0070`), `thermo`, `chemicals`, `CoolProp`, Pyomo with HiGHS (`Planning LP`), OR-Tools CP-SAT (`ADR-0088`), and the verification stack (`Z3`, `Quint`, `Hypothesis`, `dReal4`, and `CrossHair` per `ADR-0090`). Explicitly defer or reject `IDAES`, `eventsourcing`, `Mesa`, `Stockpyl`, and `HELICS` for the minimal v2 baseline.

2. **Q2 — Discrete operational and commercial queues (pure-Python companion vs SimPy 4.1.2)**
   Accepted recommendation: Model finite-capacity queues (truck rack bays, lab turnaround and rush queues, maintenance crew and permit handoffs, role-bounded approval queues, and berth/dock/pipeline laytime contention) with a small pure-Python deterministic resource-queue companion module (`heapq` and canonical JSON dataclasses, matching `PairedTransferState` and `IntervalControlState`). Leave SimPy 4.1.2 out of the v2 baseline (generator frames cannot serialize into PPC's canonical JSON checkpoints without an extra state-reconstruction wrapper or replay layer).

3. **Q3 — Canonical accounting ledger (`python-accounting` vs pure-Python subledger with optional ERPNext)**
   Accepted recommendation: Reject `python-accounting` 2.1.0, keep all refinery-specific settlement rules (`NET_STD_BBL_60F`, provisional-to-final formula pricing, demurrage/excise/RINs, joint-cost allocation, and fail-closed `UNKNOWN_COST` as `None`) in PPC's pure-Python ledger, add a minimal pure-Python double-entry subledger with exact integer cents (persisted in SQLite for branch-forkable GL, cost layers, accruals, and credit-limit checks), and keep ERPNext `v15.58.0` (`ADR-0080`) strictly as an optional downstream system of record fed over REST.

4. **Q4 — Durable finance posting outbox**
   Accepted recommendation: Move `FinancePostingOutboxAdapter` from in-memory Python dicts (`pending_outbox` and `posted_receipts`) into SQLite WAL tables alongside `AtomicStagingInboxService` so deferred finance postings survive restarts, preserve idempotency, and fork cleanly with a `Branch`.

5. **Q5 — Single-owner state-authority matrix across eight domains**
   Accepted recommendation: Enforce one canonical write owner per domain, requiring all cross-domain effects to travel through typed `WorldEvent` inputs or transactional outbox commands instead of direct cross-module mutation:

   | Domain | Single canonical write owner | Owned balances and state |
   | --- | --- | --- |
   | Plant and Physics | `RefineryWorldKernel`, `PairedTransferState`, `IntervalControlState`, and `fcc_dynamic_dae` (during dynamic windows) | Unit flows, tank mass and sulfur inventories, line-fill, utility/H2 balances, physical `QUALITY_HOLD` blocks |
   | Engineering Config | Versioned immutable YAML basis (additive v2 design basis, `refinery_a_ot_tags_v2.yaml`, and hidden `refinery_a_realism_priors_v2.yaml`) | Assets, routes, capacities, tag specs, alarm and SDT limits |
   | Commercial and CRM | Commercial contract and order companion state (projected to optional Twenty CRM) | Customers, contracts, nominations, sales orders, pricing clauses, claims, credit exposures |
   | Supply Chain and Logistics | Discrete queue companion and `PairedTransferState` allocation state | Rack bays, pipeline cycle/batch windows, berths, laytime/demurrage clocks, derived ATP projections (read-only views) |
   | Maintenance and TAR | Work-order and shift-execution companion state (OR-Tools CP-SAT proposes offline only) | Work orders, craft assignments, critical-path activities, scope changes, TAR readiness gates |
   | Workforce and Authority | `workforce_v2` slice (per closed [Minimal PPC workforce, roles, and authority ownership](https://github.com/aadehamid/pearland-petroleum-corporation/issues/218)) | People, roles, positions, reporting lines, shift calendars, `craft_daily_caps`, native ID crosswalks, delegations |
   | Finance and GL | PPC canonical double-entry subledger (projected to optional ERPNext) | Chart of accounts, journal entries, valuation cost layers, accruals, provisional/final invoices, AR/AP, clearing, credit-limit holds |
   | Access, Grants, and Permits | Access and authorization companion ledger (per [Minimal PPC workforce, roles, and authority ownership](https://github.com/aadehamid/pearland-petroleum-corporation/issues/218)) | **Access Grant**, delivery receipts, revocations, **Release Authorization**, **Operational Permit** states |

6. **Q6 — Continuous-plus-discrete clock coupling and deterministic ordering**
   Accepted recommendation: Keep `RefineryWorldKernel` as the sole master clock in strict UTC `Z` (microsecond precision, per [Unified PPC canonical calendar and scenario co-location](https://github.com/aadehamid/pearland-petroleum-corporation/issues/217)). Couple the discrete queue and companion modules through one boundary-splitting loop: compute the next boundary as the minimum of target time, next queued `WorldEvent`, next canonical grid step, and next discrete queue completion; integrate continuous physics first; drain due discrete events at that timestamp via an extended deterministic `EVENT_ORDER_PRIORITY` table ordered by `(effective_at_utc, priority, slot)`; and route every random draw through `kernel.draw_uniform(stream_key)` so sibling branches receive identical exogenous shocks independent of `branch_id`.

7. **Q7 — Fidelity-tier boundaries across the 36-month timeline** *(extends and amends `ADR-0043` for quiet historical periods)*
   Accepted recommendation: Use three conservation-exact fidelity tiers with zero jump discontinuity at tier transitions:
   - **Tier R (reduced-order steady baseline):** conservation-exact steps across quiet historical months (`2025-07` through `2028-03` outside active scenarios), keeping tank bounds and monthly close checkpoints intact (exact default step locked in Q13).
   - **Tier C (canonical 1-minute step, `ADR-0043`):** 1-minute grid with exact intra-step bound crossings inside active scenarios (`SCN-A`, `SCN-B`, `CUST-07` in `2026-06`, consecutive blends, `2026-09` Backcasting, the `2028-04` to `2028-06` live-forward window, and the separate `scn-c-harvey-2017` `Branch`).
   - **Tier D (high-resolution dynamic window, `ADR-0070`):** `CasADi` and `SUNDIALS IDAS` dynamic FCC DAE (plus optional 1-second OT telemetry projection) only inside declared disturbance, trip, or step-response windows, reconciling cumulative mass, elemental, and energy deltas back into each owning **Control Volume** on exit.
   Exact runtime and storage budgets remain in **Not yet specified** on map `#213` until benchmarked.

8. **Q8 — Isolating source-system lag and faults outside Canonical World truth**
   Accepted recommendation: Keep **Canonical World** state strictly fault-free. Inject all real-world messiness (sensor noise/drift/frozen/BAD tags, SDT compression, ASTM lab scatter and turnaround delay, late or restated CoAs and eBOLs, duplicate or out-of-order messages, delayed postings, split loads, CMMS tag variants, and narrative contradictions) exclusively in one-way **Source Record** projection adapters driven by hidden, seed-isolated priors (`evaluation/hidden/refinery_a_realism_priors_v2.yaml` and per-system fault schedules). Each emitted **Source Record** carries explicit `(effective_at_utc, recorded_at_utc, delivered_at_utc)` clocks through the inbox/outbox pipeline and never writes back into canonical state.

9. **Q9 — Decision-only ticket scope**
   Accepted recommendation: Keep this ticket decision-only like [Unified PPC canonical calendar and scenario co-location](https://github.com/aadehamid/pearland-petroleum-corporation/issues/217) and [Minimal PPC workforce, roles, and authority ownership](https://github.com/aadehamid/pearland-petroleum-corporation/issues/218), recording locked decisions verbatim on the issue and adding a one-line link on map `#213` while deferring ADR updates (`ADR-0043`, `ADR-0046`, `ADR-0070`, `ADR-0080`, `ADR-0088`, `ADR-0090`) and `GLOSSARY.md` edits to the spec and build phase.

#### Round 2 — owner reply: `"yes to all"`

10. **Q10 — Resolving credit and quality-hold boundaries in the Q5 matrix**
    Accepted recommendation:
    - **Credit:** Finance and GL owns AR balance, credit limit, and credit-hold status. Commercial and CRM reads that status to gate order confirmation and never mutates the balance.
    - **Quality release:** Access, Grants, and Permits owns the **Release Authorization** record (who cleared the lot and when). Plant and Physics owns the physical lot `QUALITY_HOLD` disposition and clears it only when it consumes a valid release event.

11. **Q11 — Atomic composite `Branch` checkpoint across kernel and companions**
    Accepted recommendation: Seal `RefineryWorldKernel` (`ppc-local-cut/2`, leaving the `_MODEL`-hashed kernel files untouched) together with `PairedTransferState`, `IntervalControlState`, the discrete resource-queue companion, the commercial and TAR companions, the SQLite double-entry subledger snapshot, and the SQLite `FinancePostingOutboxAdapter` into one composite SHA-256 checkpoint manifest per `Branch` so forking a `Branch` clones every canonical state atomically.

12. **Q12 — Double-entry subledger arithmetic, rounding, and currency scope**
    Accepted recommendation: Compute with exact `Fraction` math, convert to integer cents using deterministic half-even rounding (`ROUND_HALF_EVEN`) with any remainder posted to a named rounding-variance account, keep unpriced items fail-closed as `UNKNOWN_COST` (`None`, never `0`, blocking final period close until resolved), and keep multi-currency FX settlement out of the minimal USD Gulf Coast v2 baseline.

13. **Q13 — Exact Tier R step size and tier-transition conservation check**
    Accepted recommendation: Lock Tier R's default step at **1 hour in strict UTC `Z`** (about 26,280 steps across 36 months, aligned with `America/Chicago` DST `fold == 1` boundaries and hourly summaries), and require a conservation-balance check (zero jump in tank mass, sulfur, energy, or pending queue/outbox state) at every Tier R, C, and D transition boundary.

14. **Q14 — Default discrete-queue scheduling and no-silent-drop rule**
    Accepted recommendation: Default all finite-capacity queues in the pure-Python companion to deterministic FIFO within priority tier ordered by `(priority, enqueued_at_utc, slot)`, emit explicit events for missed windows, balking, timeouts, and SLA escalations (no silent drops), and stay non-preemptive except for safety, trip, breakdown, or `QUALITY_HOLD` interrupts. Exact per-queue capacities, durations, and SLA thresholds belong to [Minimal coherent structured and multi-format unstructured generation contract](https://github.com/aadehamid/pearland-petroleum-corporation/issues/223).

### Context and ADR impact notes (agent notes)

- Supporting research: [Audit PPC simulation runtime against SimPy and accounting ledger candidates](https://github.com/aadehamid/pearland-petroleum-corporation/issues/219) (`docs/research/ppc-runtime-and-ledger.md` on `research/ppc-runtime-and-ledger`).
- Prior decisions consumed: [Unified PPC canonical calendar and scenario co-location](https://github.com/aadehamid/pearland-petroleum-corporation/issues/217) and [Minimal PPC workforce, roles, and authority ownership](https://github.com/aadehamid/pearland-petroleum-corporation/issues/218).
- ADR conflicts / extensions flagged for the spec and build phase:
  - **Tier R (Q7, Q13)** extends and amends `ADR-0043`'s uniform 1-minute canonical balance step for quiet historical periods while keeping `ADR-0043`'s 1-minute step in Tier C.
  - **Pure-Python/SQLite double-entry subledger and SQLite finance outbox (Q3, Q4)** extend `ADR-0046` and `ADR-0080` without altering the optional ERPNext `v15.58.0` Compose profile.
  - Keeps `ADR-0070` (`CasADi` + `SUNDIALS IDAS`, `Ipopt` + `MUMPS` only, hidden realism priors), `ADR-0088` (OR-Tools CP-SAT offline-only), and `ADR-0090` (`CrossHair` on pure-Python contracts) intact.
- Deferred to spec/build phase per Q9: writing the v2 runtime ADR(s), any `GLOSSARY.md` additions, benchmarking Tier R/C/D compute and storage budgets (kept in **Not yet specified** on map `#213`), and specifying per-queue capacities/SLAs (`#223`), storage/distribution layout (`#227`), and observable projection / write-back contracts (`#224`, `#226`).
<!-- END VERBATIM GITHUB COMMENT -->

#### Comment [7932277134](https://github.com/aadehamid/pearland-petroleum-corporation/issues/222#issuecomment-7932277134) (2026-12-22T00:54:33Z)

<!-- BEGIN VERBATIM GITHUB COMMENT -->
## Reconciliation ruling (supersedes the four differences between comments 7930595829 and 7932073179)

On 2026-12-21, the owner reconciled all four differences between [comment 7930595829](https://github.com/aadehamid/pearland-petroleum-corporation/issues/222#issuecomment-7930595829) (13 decisions, 2026-12-21T23:42Z) and [comment 7932073179](https://github.com/aadehamid/pearland-petroleum-corporation/issues/222#issuecomment-7932073179) (14 decisions, 2026-12-22T00:45Z). Owner's verbatim reply: `"yes to all"`.

### Reconciled decisions (accepted recommendations)

1. **Q1 — State-authority matrix (9 domains)**
   Accepted recommendation: `Yes. Keep the 9-domain matrix with Lab and Quality separate, plus the read-only credit-check boundary and Plant and Physics consuming a valid release event before clearing QUALITY_HOLD.`
   Effect:
   - **Lab / Quality** is the separate 9th single-writer domain owning sample records, ASTM assays, and **Release Authorization** lot clearance events (`Plant / Physics` transitions tank `QUALITY_HOLD` state only upon consuming a valid release event).
   - **Maintenance / TAR** owns **Operational Permit** state (LOTO/MOC/SIMOPS).
   - **Access / Grants** owns **Access Grant** records, revocations, delivery receipts, and reader cutoffs (distinct from **Release Authorization** and **Operational Permit** per [Minimal PPC workforce, roles, and authority ownership](https://github.com/aadehamid/pearland-petroleum-corporation/issues/218)).
   - **Finance / GL** owns AR balance, credit limit, and credit-hold status; **Commercial / CRM** reads that status only and never mutates the balance.

2. **Q2 — Quiet-history time step and fidelity tiers (1-hour Tier R)**
   Accepted recommendation: `Yes. Use 1-hour Tier R for quiet history, 1-minute Tier C for active scenarios, and Tier D for dynamic windows, with the hard conservation tolerances and explicit stack list combined.`
   Effect:
   - **Tier R:** 1-hour UTC `Z` default step (~26,280 steps across 36 months, aligned with `America/Chicago` DST `fold == 1` boundaries and hourly summaries) outside active scenarios (extends/amends `ADR-0043` for quiet history; verified `world_checkpoint.py:43-45` `validate_config` accepts any positive integer `step_seconds`).
   - **Tier C:** 1-minute grid (`ADR-0043`) inside active scenarios (`SCN-A`, `SCN-B`, `CUST-07` in `2026-06`, consecutive blends, `2026-09` Backcasting, `2028-04`..`2028-06` live-forward window, and `scn-c-harvey-2017`).
   - **Tier D:** `CasADi` + `SUNDIALS IDAS` dynamic FCC DAE (plus optional 1-second OT telemetry) on declared disturbance, trip, or step-response windows.
   - Hard boundary checks: `<= 1e-6` mass/elemental/sulfur, `<= 1e-4` energy, `0-cent` GL, explicit delta logging, halt on violation, and `restate()` onto a new `Branch` strictly for corrected physical inputs.
   - Full kept stack includes `CoolProp` and verification tools (`Z3`, `Quint`, `Hypothesis`, `dReal4`, and `CrossHair` per `ADR-0090`) alongside the core runtime libraries from Q1.

3. **Q3 — Inventory valuation method and subledger rules**
   Accepted recommendation: `Yes. Keep moving weighted-average perpetual valuation and combine the rounding, UNKNOWN_COST, USD-only, and credit-override rules from both comments.`
   Effect: **moving weighted-average** perpetual inventory valuation (with cost layers), exact `Fraction` math converted to integer cents via `ROUND_HALF_EVEN` (posting remainders to a named rounding-variance account), provisional-to-final reversal/true-up pairs, fail-closed `UNKNOWN_COST` (`None`, never `0`, blocking final period close until resolved), hard credit-limit gates with explicit Credit Manager override events, and USD-only minimal v2 settlement (no multi-currency FX).

4. **Q4 — Checkpoint envelope plus command and recovery extras**
   Accepted recommendation: `Yes. Keep ppc-resource-queue/1 as the resource-queue schema inside one atomic composite Branch manifest, and retain the RECOVERY_GAP/dead-letter, 5-field command envelope, _restore_in_place rollback, and no-silent-drop queue rules.`
   Effect:
   - `ppc-resource-queue/1` stays a standalone canonical JSON component schema (leaving `_MODEL`-hashed `world_kernel.py` untouched) sealed together with `RefineryWorldKernel` (`ppc-local-cut/2`), `PairedTransferState`, `IntervalControlState`, commercial and TAR companions, the SQLite double-entry subledger snapshot, and SQLite `FinancePostingOutboxAdapter` into **one atomic composite SHA-256 checkpoint manifest per `Branch`**.
   - Retains shared SQLite WAL DB dead-lettering for non-transient errors and raising `RECOVERY_GAP` on missing restore tails.
   - Retains the 5-field typed cross-domain command envelope (`idempotency_key`, `effective_at_utc`, `source_domain`, `target_domain`, `authorization_ref`) with explicit rejection/quarantine records and `_restore_in_place`-parity rollback on partial failure.
   - Retains FIFO-within-priority `(priority, enqueued_at_utc, slot)` ordering, explicit events for missed windows/balking/timeouts/SLA escalations (no silent drops), and non-preemptive execution except safety, trip, breakdown, or `QUALITY_HOLD` interrupts.

All other decisions shared by both comments remain unchanged. This ticket remains closed and decision-only; ADR and `GLOSSARY.md` updates stay deferred to the spec/build phase.
<!-- END VERBATIM GITHUB COMMENT -->

### Issue [#223](https://github.com/aadehamid/pearland-petroleum-corporation/issues/223): Minimal coherent structured and multi-format unstructured generation contract

#### Comment [7932755739](https://github.com/aadehamid/pearland-petroleum-corporation/issues/223#issuecomment-7932755739) (2026-12-22T01:15:37Z)

<!-- BEGIN VERBATIM GITHUB COMMENT -->
## Resolution

The owner locked all fourteen decisions across two grilling rounds on 2026-12-21, with three explicit owner refinements: switching unstructured generation to **Kimi K 2.8 preview**, adding **heterogeneous tag and point naming** requiring pre-contextualization harmonization, and locking an overarching **temporal linkage and decision-queryability requirement**.

### Owner's verbatim replies

- **Round 1 (Q1–Q8):**
  > `Yes to all with comments below.`
  > `Q1 what do we mean to keep frozen PPC-018, j29_customer_delivery.py, unit5a-v1/, and unit5a-v2/ untouched as regression fixtures?`
  > `Q3: Use Kimi K 2.8 preview for all unstructured data generation`
  > `Q6: Another key messiness is diferent names for different tags for varius reasons such as site difference, legacy systems eatc. We will need to harmonize or canoniced these names before contextualization. This is always a big problme and so must be well represented in the opreational data`
- **Round 2 (Q9–Q14):**
  > `yes to all. The most important is that the unstrucured data must be connected to relevant data and over time so that we can query the state of the buisness when a decisions was made and what documents support those decisions and so on`

### Locked decisions

#### Overarching requirement (owner's verbatim priority from Round 2)
Unstructured artifacts must be linked to their relevant structured records and anchored over time so queries can reconstruct the exact state of the business when a decision was made and trace which documents supported, informed, or contradicted that decision (and how those links evolved across revisions and cutoffs).

#### Round 1 (Q1–Q8)

1. **Q1 — Backcasting `R01`–`R27` coverage scope**
   Accepted recommendation: `Yes. Close all 27 datasets (P0–P3) as additive v2 outputs on the 36-month timeline, with minimal reserved slices for R25–R27, leaving all frozen v1 fixtures intact.`
   Clarification recorded for the owner: keeping `PPC-018`, `j29_customer_delivery.py`, `unit5a-v1/`, and `unit5a-v2/` frozen leaves those files byte-for-byte unchanged so existing SHA-256 digests, validators, and ADRs (`ADR-0081`, `ADR-0083`, Backcasting `verification/producer_j29.py`, and `PPC-018` replay checks) keep passing while v2 generators, schemas, and corpora are added alongside them.

2. **Q2 — Independent clocks and the 60-second `delivered_at` vs `ingested_at` cutoff rule**
   Accepted recommendation: `Yes. Carry all seven explicit UTC Z clocks, populate effective_to on superseded revisions, and enforce ingested_at <= cutoff_utc identically across PPC v2 and ECE while keeping delivered_at explicitly preserved.`
   Full UTC `Z` microsecond lifecycle: `authored_at`, `effective_from`, `effective_to` (non-null when superseded/retracted), `recorded_at`, `published_at`, `delivered_at` (preserved in an additive v2 extension field until `ece-contracts-v1.0.0` adds it), and `ingested_at`. Frozen `PPC-018` replay stays unchanged at `62` excluded boundary items.

3. **Q3 — Multi-format unstructured corpus and ECE schema fixes *(amended by owner)***
   Accepted base recommendation: keep all 12 native deterministic byte-reproducible formats (`pdf`, `pptx`, `docx`, `xlsx` with formulas, `eml`, `vtt`, `chat_json`, `plotly_html`, `md`, `csv`, `txt`, `json`) across all 8 ECE `locator_kind`s (`page`, `slide`, `row`, `section`, `message`, `query`, `time_window`, `uri`); emit `inference` alongside `direct_evidence` and `unknown` (still withholding observable `contradiction` labels so consumers detect conflicts independently); emit multi-claim `hidden_canonical` dossiers with populated `contradicting_evidence_ids`; replace generic rejection text with evidence-linked `R22` reasons and per-role visibility (`#218`); populate `source_classification` (`development`, `validation`, `synthetic`, `hidden`), preserve PPC's 5 `value_provenance_classes`, and retain full (non-500-char-truncated) excerpt text hashes/spans.
   **Owner override:** `Use Kimi K 2.8 preview for all unstructured data generation` (exact CLI model slug pending build-time verification; replaces `kimi-code/k3.1-pro` for v2 while honoring `ADR-0086`: Kimi for unstructured data only, never physics-based structured data).

4. **Q4 — Physical-to-enterprise event equivalence and unified `Scope`/`Contract` superset**
   Accepted recommendation: `Yes. Anchor every cross-domain Source Record to one immutable canonical_event_id and emit one versioned Scope and Contract superset with deterministic read-only projections for Backcasting and J29-style consumers.`
   Covers `producer_commit`, `evidence_commit`, `shortfall_penalty_cents_bbl`, UTC `Z` plus `America/Chicago` offset projections, and exact integer units without touching frozen J29.

5. **Q5 — Separate native source-system ID namespaces with `IDENTITY_STEWARD` crosswalk**
   Accepted recommendation: `Yes. Give every source system its own native ID namespace and join exclusively through a versioned IDENTITY_STEWARD-governed crosswalk table, never leaking canonical IDs directly into raw source tables.`
   Covers DCS, CMMS (`REFA-U5A-*` + equipment serial), P6, LIMS sample point, carrier/pipeline grade, PIDX product code, ERPNext item/customer code, Twenty CRM account ID, and divergent user handles (`#218`), with unmapped/retired/recycled negative controls.

6. **Q6 — Five-category real-world messiness baseline *(extended by owner)***
   Accepted recommendation: require all five messiness categories in deterministic, seed-isolated read-side **Source Record** projections (keeping **Canonical World** physics exact per `#222` and realism priors hidden under `evaluation/hidden/`):
   1. OT/historian faults (noise, bias, drift + 180 d recal, frozen tags, spikes, valve stiction, E1 meter bias/UAF, DST duplicate/skip hours, multi-day historian outage, tag rename).
   2. Lab/quality messiness (ASTM R/R noise, turnaround delay, partial single-property retest, mislabeled/wrong-tank sample, restated CoA, un-superseded conflicting email CoA).
   3. Commercial/logistics/finance messiness (split multi-compartment rack loads, negative-quantity eBOL reversal, provisional-to-final pricing true-ups, floating-price month-end accrual, duplicate freight/vendor invoice, demurrage counterclaim/time-bar, `UNKNOWN_COST` hold, price dispute/credit memo).
   4. Maintenance/TAR messiness (4 tag-mangling variants, duplicate work orders, retired tags, shared-cost clusters, post-freeze scope changes, late capital tie-in missing IFC).
   5. Unstructured document noise (broken/overridden Excel formulas `#REF!`/`#VALUE!`/hardcoded override, quoted reply-all email chains with dropped attachments/topic drift, OCR-degraded scanned PDF, distractor workplace chatter untied to a decision ID, inconsistent departmental abbreviations).
   **Owner addition:** heterogeneous tag and point naming across sites, legacy systems, and vendor packages requiring harmonization/canonicalization before contextualization (detailed in Q9).

7. **Q7 — Single-run materialization into Delta/Parquet and optional app schemas**
   Accepted recommendation: `Yes. Generate immutable Delta/Parquet tables first (observable/ vs hidden_truth/), and feed ERPNext, Twenty CRM, TimescaleDB, and OpenMetadata only via one-way idempotent observable-only loaders.`
   Preserves zero container dependency when optional `ADR-0080` Compose profiles are off.

8. **Q8 — Scope of Round 2 details**
   Accepted recommendation: `Yes. Lock those three concrete tables in Round 2 of this ticket and leave exact fault-frequency calibration and compute/cost budgets in Not yet specified on the map.`

#### Round 2 (Q9–Q14)

9. **Q9 — Operational tag-naming heterogeneity and pre-contextualization harmonization gate**
   Accepted recommendation: `Yes. Require all six tag-naming variation classes in raw operational data and enforce an IDENTITY_STEWARD-governed harmonization gate before contextualization that fails closed to UNRESOLVED.`
   Six variation classes: (1) site/unit prefixes (`5A`, `510`, `DHT1`, `REFA.DHT.*`, `U510_`), (2) legacy DCS/historian conventions (Honeywell/DeltaV/PI separators, truncation, case drift), (3) OEM/vendor package skid tags (`PKG_H2_TT01`), (4) suffix/engineering-unit drift (`.PV`, `_VAL`, `.SP`, `ppmw` vs `P1` factor `0.0001` vs `vol%`), (5) ambiguous colliding short names (`TI-101`, `FI-201` across units/skids), and (6) temporal tag renames and retired/orphan tags. Aligns with `industrial-context-engineering` UNS harmonization; never fuzzy-merges unmapped or ambiguous tags.

10. **Q10 — Kimi K 2.8 preview authoring contract and offline CI policy**
    Accepted recommendation: `Yes. Author every published v2 unstructured artifact with Kimi K 2.8 preview under cutoff-isolated validation and caching, compute structured formula cells deterministically, and keep offline CI strictly on cached artifacts and unit-test stubs.`
    Enforces cutoff-isolated `KnowledgeState` prompts (zero future tokens, zero `Hidden Truth` markers, numeric fact-envelope checks), cache key `(artifact_id, model, prompt_template_version, facts_sha256)`, and deterministic structured cells/tables (e.g., `xlsx` formulas and `csv` rows). Exact CLI model slug for Kimi K 2.8 preview stays pending build-time confirmation.

11. **Q11 — Minimal v2 unstructured artifact density across 36 months**
    Accepted recommendation: `Yes. Use 12–16 artifacts per quiet month and 24–32 per active scenario window (~600–750 total, 4–10 per decision), keeping authoring cost budgets in Not yet specified.`

12. **Q12 — Default capacities, durations, and SLAs for `ppc-resource-queue/1` (deferred from `#222`)**
    Accepted recommendation: `Yes. Lock these configurable baseline defaults for the five ppc-resource-queue/1 queue types.`
    - **Truck rack bays:** 4 bays at `TERM-01`, 2 each at `TERM-02` and `TERM-03`; 45 min load slot; 2 h grace window before balking/requeue; laytime/demurrage after 2 h wait.
    - **Lab / LIMS:** 2 standard lanes + 1 reserved rush lane (`QUALITY_HOLD`/safety); 4 h standard (+2 h ASTM retest), 1 h rush; SLA escalation at 6 h standard / 2 h rush.
    - **Maintenance / TAR & Operational Permits:** 4 internal 12 h shift-crew slots + contractor `craft_daily_caps` (`#218`); 2 h LOTO/MOC/SIMOPS permit lead time; breakdown preemption allowed; SLA escalation at 4 h delayed permit.
    - **Role-bounded approvals:** `AuthorityPolicy` single-approver or maker-checker queue; 4 h business-hours SLA for operational holds/overrides, 24 h for commercial credit/contract changes; escalate via `Delegation` / `ReportingLine` on expiry.
    - **Berth / pipeline / rail:** 1 marine berth (6–18 h occupancy, laytime from NOR + 6 h), 1 pipeline cycle/batch slot scheduler, 1 rail rack (4-car spot, 8 h cycle); explicit missed-window and demurrage events. All queues FIFO within priority, non-preemptive except safety/trip/breakdown/`QUALITY_HOLD` interrupts, zero silent drops.

13. **Q13 — `development`, `validation`, and `R25` holdout split across the 36-month calendar**
    Accepted recommendation: `Yes. Partition the 36 months into 2025-07..2026-08 (development), 2026-09..2028-03 (validation, plus scn-c-harvey-2017), 2028-04..2028-06 (R25 unseen holdout), and hidden across all windows.`
    (`development` = 14 months; `validation` = 19 months plus separate `scn-c-harvey-2017` `Branch`; `R25` `independent_followup` = 3 pre-freeze locked months covering Unit 5A TAR execution and post-TAR operations with paired no-match/reversal trials; `hidden` = restricted `evaluation/hidden/` across all windows.)

14. **Q14 — Ticket closure scope**
    Accepted recommendation: `Yes. Keep #223 decision-only and defer schemas, ADRs, and GLOSSARY.md updates to the spec/build phase.`

### Context and verified facts (agent notes)

- Supporting research and prior decisions: [Map Backcasting R01-R27 and ECE multi-format unstructured requirements against PPC generators](https://github.com/aadehamid/pearland-petroleum-corporation/issues/220), [Research real-world downstream enterprise messiness and Commercial-Operations-Supply-Chain integration](https://github.com/aadehamid/pearland-petroleum-corporation/issues/221), [Unified PPC canonical calendar and scenario co-location](https://github.com/aadehamid/pearland-petroleum-corporation/issues/217), [Minimal PPC workforce, roles, and authority ownership](https://github.com/aadehamid/pearland-petroleum-corporation/issues/218), and reconciled [Simulation runtime stack and state-authority matrix](https://github.com/aadehamid/pearland-petroleum-corporation/issues/222) ([comment 7932277134](https://github.com/aadehamid/pearland-petroleum-corporation/issues/222#issuecomment-7932277134)).
- Code verified during this ticket: `generators/ppc018_kimi_author.py` (currently `KIMI_MODEL = "kimi-code/k3.1-pro"`, `PROMPT_TEMPLATE_VERSION = "ppc018-kimi-prompt-v2.1"`), `evaluations/ppc018_ece_live_replay.py` (`EXPECTED_INGESTION_LAG_60S_EXCLUDED_TOTAL = 62`), `generators/ppc018_native_renderers.py` (12 formats), `evaluations/ppc018_corpus_validator.py:743` (500-char summary truncation), `docs/adr/0080-owner-wp7c-optin-enterprise-app-profiles.md`, `docs/adr/0082-ppc-root-world-model-sibling-coherence-and-visibility.md`, and `docs/adr/0086-backcast-comparison-and-verification.md:21` (Kimi for unstructured data only).
- Deferred to spec/build phase and downstream tickets: exact CLI model slug verification for Kimi K 2.8 preview, token/cost/runtime budgets (`Not yet specified` on map `#213`), exact fault frequencies/severities calibration (`Not yet specified` on map `#213`), physical storage/distribution layout (`#227`), observable projection contracts (`#224`), cross-ontology bridge (`#225`), and ADR/`GLOSSARY.md` updates.
<!-- END VERBATIM GITHUB COMMENT -->

### Issue [#224](https://github.com/aadehamid/pearland-petroleum-corporation/issues/224): Cross-repository observable projection contract

#### Comment [7935198219](https://github.com/aadehamid/pearland-petroleum-corporation/issues/224#issuecomment-7935198219) (2026-12-22T03:04:10Z)

<!-- BEGIN VERBATIM GITHUB COMMENT -->
## Resolution

The owner locked all nine decisions in Round 1 on 2026-12-21 with the verbatim reply: `"yes to all"`.

### Owner's verbatim reply

- **Round 1 (Q1–Q9):**
  > `yes to all`

### Locked decisions (accepted recommendations verbatim)

1. **Q1 — Unified observable export envelope and `hidden_truth` split**
   Accepted recommendation: `Yes. Keep one standalone observable_projection_manifest.json with zero hidden_truth fields, default-excluded r25_holdout, and the header and slice refs listed above; keep the restricted hidden_truth manifest exclusively in pearland-petroleum-hidden.`
   Required header and slice set locked under `exports/world_bundle/v2/observable/<bundle_version>/`:
   - Header fields: `schema_version`, `bundle_id`, `bundle_version`, `world_id`, `world_version`, `branch_id`, `parent_branch_id`, `model_release_id`, `configuration_revision`, `seed_policy`, `observable_cutoff` (UTC `Z`, microsecond precision), `principal_scope` (or role-grant register ref), `source_event_range` (min/max `canonical_event_id` or watermarks), `semantic_release` (ontology/crosswalk version + SHA-256 digests), `upstream_adapter_pins`, `created_at`, `provenance_class`, and `qualification_verdict`.
   - Slice refs: Delta tables, unstructured blobs (SHA-256), `ice_ot_l0`, `edi_topology`, `epm_kpi_fixtures`, `ece_evidence_dossiers`, `workforce_v2`, `unit5a`, `backcasting`, Relate `.rl` snapshot, N-Triples RDF snapshot, crosswalk tables, `conformance` vectors, and `validation_receipts` (including `leak_audit`).
   - Zero `hidden_truth` metadata, URIs, or counts appear in `observable_projection_manifest.json`; `r25_holdout` is excluded unless an explicit evaluation flag is passed.

2. **Q2 — Two-tier leak-audit and integrity verification**
   Accepted recommendation: `Yes. Standardize this two-tier producer-plus-consumer verification rule across all v2 observable bundles and consumers.`
   - **Producer gate (PPC, with `pearland-petroleum-hidden` access):** runs full value-based and CSPRNG canary leak scanning, 7-clock ordering checks, and **Access Grant** checks, then records the immutable `leak_audit` receipt inside `observable_projection_manifest.json`.
   - **Consumer gate (offline CI, 4 GB VMs, and sibling repos without hidden credentials):** requires a caller-pinned `expected_manifest_sha256` from the repo's lockfile, verifies exact file completeness (no missing or extra files) and SHA-256 byte matches, runs `OBSERVABLE_ONLY_FORBIDDEN_TOKENS` scanning, and enforces fail-closed cutoff and **Access Grant** checks.

3. **Q3 — `unit5a-v2/` frozen boundary vs additive v2 `unit5a` projection**
   Accepted recommendation: `Yes. Leave unit5a-v1/ and unit5a-v2/ frozen byte-for-byte and publish the evolved Unit 5A slice additively under WorldExportBundle v2 projections/unit5a/.`
   Preserves `unit5a-v1/` (`ADR-0081`) and `unit5a-v2/` (`Proposed` `ADR-0083`, `U5A-REVIEW-01`) byte-for-byte as regression fixtures and maintains read-only compatibility with `U5A-NET-01` (`unit5a-network.json`), while publishing the evolved Unit 5A slice with the Q1 envelope, `workforce_v2` crosswalks, and 7 UTC `Z` clocks.

4. **Q4 — `downstream-backcasting` retirement of `exercise-ref-a` / `rack-september`**
   Accepted recommendation: `Yes. Freeze exercise-ref-a / rack-september and producer_j29.py as legacy regression fixtures and move all v2 Backcasting runs onto a thin adapter consuming PPC's pinned WorldExportBundle v2 backcasting projection.`
   Reads `R01`–`R27` on the 36-month canonical calendar, `CUST-07` at `TERM-03` via `LINE-ULSD-DISP-T3`, 3-role crosswalk from `workforce_v2`, and UTC `Z` core with derived `America/Chicago` offset fields.

5. **Q5 — `tar-twin-frozen-worklist-demo` reconciliation of `jobs/generate_scenario.py` and dual-mode delivery**
   Accepted recommendation: `Yes. Put canonical Unit 5A data, exact $1,979,059.40/day LPO, and messiness seeds in PPC; limit jobs/generate_scenario.py to UI/workshop packaging with $2,000,000/day labeled SCENARIO_ASSUMPTION, and preserve dual-mode R2-pinned plus live-endpoint delivery.`
   PPC owns the canonical Unit 5A equipment/FLOC/tag master, `WM-3` aging and IOW telemetry, ERPNext/P6 baseline projections, `workforce_v2` roles and `craft_daily_caps`, exact `$1,979,059.40/day` LP LPO, and deterministic tag-mangling/duplicate/retired/late-scope messiness seeds. `tar-twin-frozen-worklist-demo` consumes pinned R2 lockfile projections on the 4 GB VM and offline CI, plus authenticated read-only live PPC endpoints on the shared `exe.dev` deployment (`#227`, `ADR-0082`).

6. **Q6 — Company-agnostic boundary for `ECE`, `ICE`, `EDI`, and `EPM`**
   Accepted recommendation: `Yes. Keep ECE, ICE, EDI, and EPM company-agnostic with zero PPC runtime dependency, pinned R2 lockfile/live-endpoint consumption only, and tiny standalone unit-test fixtures retained.`
   Retains `ECE`'s `lsc_*.json`, `EDI`'s `R0.yaml` and `W-SP.yaml`, `ICE`'s minimal site/tag test fixtures, and `EPM`'s minimal ontology test fixtures; forbids committing PPC bulk exports or importing PPC internals.

7. **Q7 — Schema reconciliation across `backcasting/records.py`, `J29Source`, and `EXPECTED_*_KEYS`**
   Accepted recommendation: `Yes. Define one versioned Draft 2020-12 canonical superset schema as the single source of truth for closed-key validation, generate or derive consumer-specific EXPECTED_*_KEYS checks from it, and project read-only closed views to Backcasting and J29-style consumers without editing frozen v1 modules.`
   Covers the union of `Scope`, `Contract`, and event fields (`producer_commit`, `evidence_commit`, `shortfall_penalty_cents_bbl`, `canonical_event_id`, 7 UTC `Z` clocks plus derived `America/Chicago` offsets, exact integer units with `Fraction` and `ROUND_HALF_EVEN`, and separate **Access Grant** vs **Release Authorization** / **Operational Permit** records) with `additionalProperties: false`.

8. **Q8 — Shared observable conformance vectors (`parity_vectors.json`)**
   Accepted recommendation: `Yes. Ship conformance/parity_vectors.json inside every WorldExportBundle v2 and require every consumer adapter to pass it before bumping its pinned bundle version.`
   Zero-hidden-truth vector coverage: 60-second `delivered_at <= cutoff_utc < ingested_at` boundary exclusions; revoked, expired, and backdated **Access Grant** denials, `DENY` precedence over `ALLOW`, and wrong-role/contractor requests; unmapped, retired, and ambiguous tags failing closed to `UNRESOLVED`; default rejection of `r25_holdout` when the explicit evaluation flag is unset; and exact integer-unit plus DST `fold == 1` (`America/Chicago`) timestamp checks.

9. **Q9 — Decision-only ticket scope**
   Accepted recommendation: `Yes. Keep this ticket decision-only and defer all schema, ADR, GLOSSARY.md, lockfile, and code edits to the spec/build phase.`

### Context and verified facts (agent notes)

- Supporting prior decisions and research: [Unified PPC canonical calendar and scenario co-location](https://github.com/aadehamid/pearland-petroleum-corporation/issues/217), [Minimal PPC workforce, roles, and authority ownership](https://github.com/aadehamid/pearland-petroleum-corporation/issues/218), [Map Backcasting R01-R27 and ECE multi-format unstructured requirements against PPC generators](https://github.com/aadehamid/pearland-petroleum-corporation/issues/220), [Minimal coherent structured and multi-format unstructured generation contract](https://github.com/aadehamid/pearland-petroleum-corporation/issues/223), and [Data storage topology, persistence layers, and cross-repo artifact distribution](https://github.com/aadehamid/pearland-petroleum-corporation/issues/227).
- Primary sources verified during this ticket:
  - PPC: `schemas/world_export_bundle.schema.json` (`1.0.0`), `schemas/release_manifest.schema.json`, `evaluations/world_export_bundle_v2.py`, `evaluations/j29_customer_delivery.py` (`J29Source`, `SCOPE_FIELDS`, `shortfall_penalty_cents_bbl`), `evaluations/unit5a_r2_publish.py` (`EXPECTED_TOP_LEVEL_KEYS`, `EXPECTED_OBJECT_KEYS`), `generators/unit5a_v2_domain_bundle.py` (`scan_hidden_canaries=False`, `OBSERVABLE_ONLY_FORBIDDEN_TOKENS`), `docs/adr/0082-ppc-root-world-model-sibling-coherence-and-visibility.md`, `docs/adr/0083-unit5a-v2-domain-bundle-and-observable-query-contract.md`, and `GLOSSARY.md`.
  - `downstream-backcasting`: `backcasting/records.py` (`exercise-ref-a`, `rack-september`, `0.2.0-trial.1`, `America/Chicago` offsets, 3 lowercase roles) and `verification/producer_j29.py`.
  - `tar-twin-frozen-worklist-demo`: `jobs/generate_scenario.py`, `data/upstream/{unit5a-v1,unit5a-v2,unit5a-bay,unit5a-network.json}`.
  - `enterprise-context-engineering`: `docs/architecture/epm-ece-ppc-operating-model.md`, `fixtures/golden/lsc_*.json`, `schemas/`.
  - `engineering-drawing-intelligence`: `worlds/{R0.yaml,W-SP.yaml}`, `docs/LIONG-007-stack-and-architecture.md` (`structured-dexpi-v1.0.0`).
  - `industrial-context-engineering`: `config/sites/{beaumont,corpus_christi,geismar,rotterdam}`.
- No repository files, ADRs, `GLOSSARY.md` entries, lockfiles, or schemas were modified in this session per Q9. `Not yet specified` on map `#213` remains unchanged.
<!-- END VERBATIM GITHUB COMMENT -->

### Issue [#225](https://github.com/aadehamid/pearland-petroleum-corporation/issues/225): Cross-ontology bridge contract for Operations, Business Process, and Backcasting

#### Comment [7939328843](https://github.com/aadehamid/pearland-petroleum-corporation/issues/225#issuecomment-7939328843) (2026-12-22T06:10:06Z)

<!-- BEGIN VERBATIM GITHUB COMMENT -->
## Resolution

The owner locked all nine decisions in Round 1 on 2026-12-22 with the verbatim reply: `"yes to all"`.

### Owner's verbatim reply

- **Round 1 (Q1–Q9):**
  > `yes to all`

### Locked decisions (accepted recommendations verbatim)

1. **Q1 — Upgrade `epm.adapter.json` to `downstream-ontology-1.0.1` (`ds-business-process/1.0`)**
   Accepted recommendation: `Yes. Upgrade to APPROVED_UPSTREAM_RELEASE against the issued downstream-ontology-1.0.1 ZIP and package-index checksums, lift ADR-0064's hold for v2, and record the known upstream gaps in the adapter manifest so PPC never silently treats a held term as settled.`
   Details locked:
   - Upgrade from provisional `enterprise-performance-model` pin (`511a9e8d`) to issued `downstream-ontology-1.0.1` (`0ed2dc7b`, 13 modules: `core`, `value-stream`, `kpi`, `data-product`, `market-data`, `lane`, `transport-mode`, `party`, `organization`, `system`, `integration`, `logical-model`, `technical-graph`) under `https://w3id.org/ds-bp/ontology/`.
   - Pin the issued bundle's `package-index` and per-module SHA-256 checksums rather than the working Git `released: false` source manifests.
   - Retain `ADR-0042` compatibility for the 15 KPI and 7 data-product definitions.
   - Explicitly record `1.0.1`'s known open items in the adapter manifest: 16 held single-company `market-data` terms, `data-product`'s reference to `DPROD 1.0 beta 2`, and `value-stream`'s owed Backcasting repoint.

2. **Q2 — Four-ontology namespace and import-vs-map boundary**
   Accepted recommendation: `Yes. Adopt the four-layer namespace split and map-before-import rule, keeping external imports blocked until BC-REUSE-01's adoption gate verifies licenses, versions, and entailments.`
   Details locked:
   - Layer 1: `ds-business-process/1.0` (`https://w3id.org/ds-bp/ontology/`) consumed read-only and never forked.
   - Layers 2 & 3: The two new company-agnostic ontologies receive separate owned namespaces in the Ontology Engineering Capability (outside `ppc.local`).
   - External standards (`PROV-O`, `OWL-Time`, `DCAT 3`, `ODRL`, `SOSA/SSN`, `QUDT`, `DEXPI`, `W3C ORG`, `SKOS`, `DecPROV`, `Web Annotation`, `DCMI Terms`) are mapped or selectively reused by IRI, with no blanket `owl:imports` closure until `BC-REUSE-01`'s adoption gate approves each import.
   - Layer 4: PPC's thin specialization and bridge layer stays under `https://ppc.local/ontology/` (extending `semantic/ontology/ppc_core.ttl`) and never pushes company-specific instances upstream.

3. **Q3 — Downstream Operations and Plant ontology handoff requirements**
   Accepted recommendation: `Yes. Hand over this company-agnostic entity, event, and relation specification to the Ontology Engineering Capability, with Release Authorization separated from AssayResult and Operational Permit separated from Access Grant.`
   Requirements handed off (all physics and optimization math stay in PPC):
   - **Engineering topology (`EDI`/`DEXPI` `structured-dexpi-v1.0.0`):** `Site`, `ProcessUnit`, `Equipment`, `FunctionalPosition`, `Connector`/`StreamLine`, `EngineeringRevision` (`CFG-0`), and `ControlVolume`.
   - **OT and UNS (`ICE`/`ISA-95`/`Sparkplug B 3.0` `ice-contracts-v1.2.0`):** Seven-level UNS hierarchy (`enterprise/site/area/unit/...`), `SignalTag` (raw vs harmonized status), `EdgeNode`/`Device` birth-death state (`NBIRTH`/`NDEATH`), quality flags, and explicit alias/rename/retirement history covering the six tag-naming variation classes from `#223`.
   - **Turnaround and work execution (`TAR`):** `FunctionalLocation` (FLOC), serialized installed equipment, `WorkOrder`, `WorkPack`, `ScheduleActivity` (P6 baseline vs live), `CraftCapacity` (`craft_daily_caps`), `IOWLimit`, `AgingModelRun` (`WM-3`), and **Operational Permit** (LOTO/MOC/SIMOPS, owned by Maintenance/TAR per reconciled `#222`).
   - **Observations, samples, and units (`SOSA/SSN`, `QUDT`, `OWL-Time`):** `Sensor`, `Observation`, `Sample`, `AssayResult`, and **Release Authorization** (distinct from a passing assay, owned by Lab/Quality); `QUDT` + UNECE Rec 20 units and reference conditions (e.g., 60 °F barrels, mass vs volume, `ppmw` vs `P1` factor `0.0001`); and `OWL-Time` instants and half-open intervals in UTC `Z` with derived `America/Chicago` offsets (`fold == 1`).
   - **Core operational events:** unit trip/derate, tank/line transfer and crude switch, sample drawn/assay published/restated, lot `QUALITY_HOLD`/released, permit issued/suspended/closed, work order created/frozen/slipped/completed, meter recalibration/outage, and tag rename/retirement.

4. **Q4 — Context, Evidence, and Backcasting ontology handoff requirements**
   Accepted recommendation: `Yes. Hand over the ECE-core plus thin-Backcasting requirements, preserving all 7 independent UTC Z clocks, explicit RelianceLink separation from access, and Option disjoint from issued Instruction.`
   Requirements handed off (preserving `#223`'s temporal linkage and point-in-time decision reconstruction priority):
   - **ECE core:** `Artifact`, `ArtifactRevision` (supersession/retraction chains), `Locator` (all 8 ECE kinds: `page`, `slide`, `row`, `section`, `message`, `query`, `time_window`, `uri`, with non-truncated excerpt hashes), `SourceAssertion`, `Claim`, `EvidenceItem` (`direct_evidence`, `inference`, `unknown`; observable `contradiction` withheld while `hidden_canonical` populates `contradicting_evidence_ids`), **Access Grant** (`ODRL`-aligned descriptive record, never an auth engine), `DeliveryReceipt`, `Channel`, `Principal`, and all 7 UTC `Z` clocks (`authored_at`, `effective_from`, `effective_to`, `recorded_at`, `published_at`, `delivered_at`, `ingested_at`).
   - **Thin Backcasting extension:** `DecisionMaking` (under `prov:Activity`, linking `DecPROV`-style `Question`/`Answer` without its misspelling `DecisonLogicExpression`), `Option`/counterfactual (strictly disjoint from issued `Instruction` and authorized `Decision`), `Constraint`, `ModelRun` (solver metadata and input vintage), `RelianceLink` (explicit recorded use, separate from mere access), `RejectionReason` (`R22`), `FollowUpAction`, `WorldScope`/`Branch`/`ReleaseManifest` ancestry (`R01`–`R02`), and `R01`–`R27` link roles.
   - **Known traps avoided (`BC-REUSE-01`):** Do not treat `P-Plan`'s functional `correspondsToStep` as a default constraint (breaks split/merged schedules), and do not adopt Ivo Velitchkov's `do.ttl` rule making `Option` a subclass of `Decision`.

5. **Q5 — `owl:sameAs` ban and `IDENTITY_STEWARD` crosswalk model**
   Accepted recommendation: `Yes. Ban owl:sameAs for source-to-canonical ID linking and standardize on reified, effective-dated CrosswalkAssertion records under IDENTITY_STEWARD.`
   Details locked:
   - Required fields: `source_system`, `source_namespace`, `native_id`, `canonical_ref`, `mapping_relation` (SKOS or typed bridge verb, never `owl:sameAs`), `valid_from_utc`, `valid_to_utc`, `status` (`PROPOSED`, `ACCEPTED`, `REJECTED`, `SUPERSEDED`, `CONFLICT`), `steward_ref`, `decision_ref`, `provenance_class`, and `evidence_ref`.
   - Stored as Git-reviewed YAML/CSV seeds compiled to versioned Delta/Parquet tables and projected to Relate/Oxigraph (`#227`).
   - Zero, multiple, or ambiguous matches fail closed to `UNRESOLVED` with zero confidence-score auto-merging (`ADR-0056`).

6. **Q6 — Thin PPC Enterprise Specialization and Bridge rules**
   Accepted recommendation: `Yes. Lock these thin PPC specialization and bridge bindings, keeping SCENARIO_ASSUMPTION values, native source IDs, and unit conversions explicit.`
   Details locked:
   - **Assets, lines, and tags:** Link `Refinery A`, `5A` / `510` / `REFA-U5A-*` FLOCs, `TK-301` / `TK-101H`, `LINE-ULSD-DISP` and additive `LINE-ULSD-DISP-T3` (`TERM-03`), `TAR-5A-2025` / `TAR-5A-2028`, and the 6 OT tag-naming variation classes to refinery capacity, product pools (`RBOB`, `CBOB`, `ULSD`, `LOT-44`, `P03-D9`), and terminal tankage.
   - **`ds-business-process/1.0` and enterprise apps:** Bind `DSBP-P-*` processes (e.g., `DSBP-P-000890` dispatch, `DSBP-P-000633` invoicing), the 7 data products, and the 15 KPIs in `semantic/mappings/epm_kpi_bindings.yaml` to `dsbp:MeasureDefinition` (replacing provisional EPM doc pointers); map `workforce_v2` onto `dsbp:ResponsibilityAssignment` and dated `party:Party` / `party:PartyRole`; and link `ERPNext` / `Twenty CRM` IDs (`CUST-07`, `SO-704-1`, `ORD-2026-06-ULSD-2901`) via `CrosswalkAssertion`.
   - **Measure and unit discipline:** Keep `$1,979,059.40/day` canonical LP LPO separate from `$2,000,000/day` (`SCENARIO_ASSUMPTION`), and express `ppmw` vs `P1` (`0.0001`) as explicit unit-conversion edges rather than overwriting source values.
   - **Bundle pinning:** Publish active ontology versions, crosswalk release IDs, and SHA-256 digests in the `semantic_release` header of `WorldExportBundle` v2 (`#224`).

7. **Q7 — Ontology validation, serving, and RDF-to-LPG loss contract**
   Accepted recommendation: `Yes. Use Git Turtle + pyshacl as source of truth, Oxigraph for RDF/SPARQL verification, Relate v1.4.0 (+ Relate WASM) with a formal RDF-to-LPG loss report as the primary serving graph, and Neo4j 5.26 as optional compat.`
   Aligns with `#227` and supersedes `ADR-0044`'s Neo4j-primary wording. Runs `ds-business-process/1.0` SHACL shapes alongside Operations, ECE/Backcasting, and PPC bridge shapes.

8. **Q8 — Cross-ontology competency tests and negative controls**
   Accepted recommendation: `Yes. Make all eight competency and negative-control checks mandatory release gates for semantic_release bumps.`
   All eight executable checks (in `pyshacl`, Oxigraph SPARQL, and Relate Cypher):
   1. Point-in-time decision reconstruction (valid instruction, accessible revisions at `cutoff_utc`, actually relied-on revisions, exclusion of later-delivered/ingested revisions including the 60-second `delivered_at <= cutoff_utc < ingested_at` window).
   2. An **Access Grant** alone does not entail `prov:used` reliance.
   3. A passing `AssayResult` does not entail **Release Authorization** or clear `QUALITY_HOLD`.
   4. An `Option` or counterfactual never counts as an issued `Instruction` or authorized `Decision`.
   5. Unmapped, ambiguous (`TI-101`), retired, or conflicting tags and IDs (`5A` vs `510`) fail closed to `UNRESOLVED`.
   6. `DENY` overrides `ALLOW`; revoked, expired, and backdated **Access Grants** deny; `r25_holdout` is excluded unless explicitly flagged.
   7. `ds-business-process/1.0` `dsbp:consumes` (contextual) stays distinct from `dsbp:produces` (owning process), and `POTENTIAL_EXPOSURE` stays distinct from quantified impact.
   8. Cross-branch isolation holds (`scn-c-harvey-2017` and forked `Branch`es never leak into parent closes).

9. **Q9 — Decision-only ticket scope**
   Accepted recommendation: `Yes. Keep this ticket decision-only and defer all file, ADR, GLOSSARY.md, and ontology authoring edits to the Ontology Engineering Capability and spec/build phase.`

### Context and verified facts (agent notes)

- Prior decisions and research consulted: [Unified PPC canonical calendar and scenario co-location](https://github.com/aadehamid/pearland-petroleum-corporation/issues/217), [Minimal PPC workforce, roles, and authority ownership](https://github.com/aadehamid/pearland-petroleum-corporation/issues/218), [Map Backcasting R01-R27 and ECE multi-format unstructured requirements against PPC generators](https://github.com/aadehamid/pearland-petroleum-corporation/issues/220), [Research real-world downstream enterprise messiness and Commercial-Operations-Supply-Chain integration](https://github.com/aadehamid/pearland-petroleum-corporation/issues/221), reconciled [Simulation runtime stack and state-authority matrix](https://github.com/aadehamid/pearland-petroleum-corporation/issues/222) ([comment 7932277134](https://github.com/aadehamid/pearland-petroleum-corporation/issues/222#issuecomment-7932277134)), [Minimal coherent structured and multi-format unstructured generation contract](https://github.com/aadehamid/pearland-petroleum-corporation/issues/223) ([comment 7932755739](https://github.com/aadehamid/pearland-petroleum-corporation/issues/223#issuecomment-7932755739)), [Data storage topology, persistence layers, and cross-repo artifact distribution](https://github.com/aadehamid/pearland-petroleum-corporation/issues/227) ([comment 7934598177](https://github.com/aadehamid/pearland-petroleum-corporation/issues/227#issuecomment-7934598177)), and [Cross-repository observable projection contract](https://github.com/aadehamid/pearland-petroleum-corporation/issues/224) ([comment 7935198219](https://github.com/aadehamid/pearland-petroleum-corporation/issues/224#issuecomment-7935198219)).
- Primary sources verified during this ticket:
  - `downstream_oil_and_gas_ontology_release` (`origin/ds-business-process/1.0`, tag `downstream-ontology-1.0.1`, commit `0ed2dc7b`): `MODULES.md`, `CHANGELOG.md`, `KNOWN-OPEN-ITEMS.md`, `core.ttl`, and working module `manifest.json` files.
  - PPC: `semantic/adapters/{epm,ece,ice,edi}.adapter.json`, `semantic/ontology/ppc_core.ttl`, `semantic/mappings/epm_kpi_bindings.yaml`, `GLOSSARY.md`, `docs/adr/0044-turtle-pyshacl-neo4j-serving-path.md`, `docs/adr/0056-identity-steward-action-thresholds-and-refinery-a-parameters.md`, and `docs/adr/0082-ppc-root-world-model-sibling-coherence-and-visibility.md`.
  - `downstream-backcasting`: `docs/research/ontology-reuse.md` (`BC-REUSE-01`).
  - `enterprise-context-engineering`: `docs/architecture/epm-ece-ppc-operating-model.md`. (Note: line 116 still lists `ds-business-process/1.0` as pending release.)
- No repository files, ADRs, `GLOSSARY.md` entries, or ontologies were modified in this session per Q9. `Not yet specified` on map `#213` remains unchanged.
<!-- END VERBATIM GITHUB COMMENT -->

### Issue [#226](https://github.com/aadehamid/pearland-petroleum-corporation/issues/226): Governed live headless Branch and write-back contract for Commercial, Operations, and Supply Chain

#### Comment [7999963580](https://github.com/aadehamid/pearland-petroleum-corporation/issues/226#issuecomment-7999963580) (2026-12-23T16:19:28Z)

<!-- BEGIN VERBATIM GITHUB COMMENT -->
## Resolution

The owner locked all eight Round 1 decisions and the Q3 follow-up across two turns on 2026-12-23.

- Round 1 owner reply (verbatim): `"Yest to all. comments below:\nQ3: can you say more about this please?"`
- Q3 follow-up owner reply (verbatim, after detailed Q3 breakdown): `"yes"`

### Locked decisions (owner's accepted recommendations)

1. **Q1 — Dual-time `Branch` fork boundary and history isolation**
   Accepted recommendation: `Yes. Fork live headless runs as isolated forward Branches from 2028-04-01T05:00:00Z (or a later committed close checkpoint). Keep historical closes immutable so retrospective Backcasting truth never drifts, and treat promotion to a new baseline release as an explicit separate human-governed step (matching production cut-over timestamps when real data replaces synthetic data).`
   Effect: Live headless environments fork isolated forward `Branch`es (such as `live-tar5a-early-8h`) from `2028-04-01T05:00:00Z` (Unit 5A `T-0`) or a later committed close checkpoint on the 1-minute Tier C grid (Tier D dynamic windows when triggered). Closed historical periods (`2025-07` through `2028-03`, including `2026-06` and `2026-09` Backcasting) remain read-only and immutable. Live state seals into one branch-scoped atomic composite SHA-256 checkpoint manifest, with zero automatic merge back into the parent **Canonical World** checkpoint.

2. **Q2 — Flagship Unit 5A 8-hour early-completion event and data-product chain**
   Accepted recommendation: `Yes. Lock this five-stage event and data-product chain, keeping POTENTIAL_EXPOSURE, Option, Instruction, and executed Decision strictly separate per Cross-ontology bridge contract for Operations, Business Process, and Backcasting (#225).`
   Five-stage chain:
   1. `TAR / Primavera P6` (with `CMMS` confirmation) commits a `turnaround.activity.completed_early` **Source Record** and publishes it via transactional outbox to `NATS JetStream` on branch-scoped subjects (`ppc.v2.<branch_id>.<source_system>.<event_type>.v1`), carrying the 5-field command/event envelope from `#222` plus `canonical_event_id`.
   2. The `Asset Availability` data product updates in the Operations layer and projects across the `#225` 4-layer bridge to `ds-business-process/1.0` (`DSBP-P-*`), recording `POTENTIAL_EXPOSURE` before any solver runs.
   3. Supply Chain triggers a governed `Pyomo`/`HiGHS` **Planning LP** and `OR-Tools` CP-SAT run against actual tank heels, `QUALITY_HOLD` states, blend specs, `LINE-ULSD-DISP-T3`, and pipeline nomination windows.
   4. Stock projection refreshes `Available-to-Promise` (ATP) and `Margin-at-Risk` as versioned `DERIVED` data products in Delta/DuckDB and serving graphs (**Relate** v1.4.0 plus Oxigraph).
   5. Commercial emits typed, ranked `Option` proposals (such as restoring a short `CUST-07` order, avoiding a substitute purchase, or capturing spot ULSD margin) that never count as issued `Instruction`s or authorized `Decision`s until approved. Exact job ID, recovered barrels, and spot price stay `SCENARIO_ASSUMPTION` fixtures defined in spec/build.

3. **Q3 — Legacy app wrapping, OT DMZ, and branch-scoped write-back boundary (including Q3 follow-up)**
   Accepted recommendation (Round 1): `Yes. Wrap every legacy system behind a port/ACL connector (extending the adapter map from Data storage topology, persistence layers, and cross-repo artifact distribution (#227)) and isolate Branch writes from committed system-of-record periods.`
   Accepted recommendation (Q3 follow-up — where exploratory `Branch` drafts live before approval): `Yes. Keep unapproved what-if branches in PPC's branch-scoped staging ledger so ERPNext and Twenty stay free of simulation clutter, just like real SAP and Salesforce tenants. Only hit vendor APIs when a proposal is staged for human review (as a clearly tagged draft) or approved for execution.`
   Effect:
   - Level 0 to Level 2 OT telemetry (`Sparkplug B` over `Mosquitto` plus `asyncua` OPC UA) stays strictly unidirectional read-only across a simulated Purdue DMZ; zero autonomous writes to setpoints, interlocks, or alarms (`PROHIBITED` per `ADR-0056`).
   - Level 3 and Level 4 systems (`ERPNext v15.58.0`, `Twenty CRM v1.0`, `MES/historian`, `P6/TAR`, `LIMS`, `Finance/GL`) receive writes only through per-system idempotent Anti-Corruption Layer (ACL) connectors fed by the transactional outbox, never through direct database writes into MariaDB or PostgreSQL internals.
   - `NATS JetStream` subjects are partitioned by `branch_id` (`ppc.v2.<branch_id>.<source_system>.<event_type>.v1`).
   - Unapproved/exploratory what-if `Branch` writes stay in PPC's branch-scoped staging ledger (plus `NATS` branch subjects and serving graphs), hitting ERPNext/Twenty APIs only as a clearly tagged draft when staged for human review or as a committed write once a valid `action_authorization` exists.

4. **Q4 — Versioned schema updates for `outbox_entry`, `action_proposal`, `action_authorization`, and `action_receipt`**
   Accepted recommendation: `Yes. Keep v1 schemas frozen for existing tests and define additive 2.0.0 contracts aligned with workforce_v2, #222, and real multi-system write-backs.`
   Effect:
   - Expand `outbox_entry.source_system` to include `erpnext`, `twenty_crm`, `tar_p6`, `cmms`, `finance_gl`, and `access_grants` alongside the 5 v1 values (`ot_historian`, `refinery_lims`, `commercial_ctrm`, `logistics_mysql`, `edi_engineering`).
   - Replace the 4 hardcoded `approver_role` values in `action_proposal` and `action_authorization` with the canonical `workforce_v2` role registry from `#218` (including `Credit Manager`, `TAR Manager`, `Laboratory Supervisor`, `Product Scheduler`, and `IDENTITY_STEWARD`), add optional `acting_for_assignment_id` for delegation tracking, and enforce `proposer_actor_id != approver_actor_id` plus `approver_is_human: true` server-side.
   - Keep `ADR-0056`'s numeric `AUTO_EXECUTE` (`PG-A0-v1`), Tier 1, Tier 2, `ESCALATE`, and `PROHIBITED` thresholds as the baseline, adding explicit `Operational Permit` checks for plant/TAR actions and keeping `Release Authorization` restricted to Lab/Quality (never agent paths).
   - Expand `action_receipt` (plus a child `writeback_step_receipt` ledger for multi-system actions) to represent `RETRYING`, `PARTIAL`, `COMPENSATED`, `CONFLICT_STALE_REVISION`, and `DEAD_LETTERED` without mutating immutable proposals or authorizations.

5. **Q5 — Fail-closed handling of messy write-back conditions**
   Accepted recommendation: `Yes. Lock all five fail-closed rules so messy real-world failures cannot silently corrupt CRM, ERP, MES, or P6 state.`
   Rules:
   1. **Stale telemetry or missing heartbeat:** Sparkplug B `NDEATH`, frozen values, or readings older than the tag SLA mark the input `STALE`/`BAD` and block consequential execution (`BLOCKED` with `UNKNOWN`/stale reason); only `AUTO_EXECUTE` alerts or re-inspection requests may run.
   2. **Concurrent edits / stale source revision:** If any target's current revision differs from `expected_source_revisions`, the ACID check rejects the write (`CONFLICT_STALE_REVISION`) with zero side effects and requires a new proposal and fresh human approval (never auto-rebasing an old approval).
   3. **Rejected or expired approvals:** `DENIED` and `EXPIRED` are terminal with zero side effects; any retry requires a new `proposal_id` and `decision_id`.
   4. **Partial multi-system write-back failure:** Do not assume distributed two-phase commit across legacy apps. Track each target step under a parent `correlation_id` saga ledger, retry transient errors with bounded backoff, dead-letter non-transient errors, and handle committed partial effects via an explicit typed compensating action (such as a negative-quantity reversal) or a `MANUAL_RECONCILIATION_REQUIRED` halt.
   5. **Idempotency retries and conflicts:** Same `idempotency_key` + `payload_digest` returns the prior receipt with zero double effect; same `idempotency_key` + different `payload_digest` quarantines idempotently for `IDENTITY_STEWARD` review.

6. **Q6 — Logical clock authority vs wall-clock live latency**
   Accepted recommendation: `Yes. Never let wall-clock arrival order change causal ordering, approval expiry checks, or Backcasting replay results; evaluate expires_at and cutoff_utc against logical/domain UTC Z time.`
   Effect: The seven UTC `Z` clocks locked in `#223` (`effective_at_utc`, `observed_at_utc`, `recorded_at_utc`, `published_at_utc`, `delivered_at_utc`, `ingested_at_utc`, `cutoff_utc`) remain the sole ordering, replay, and visibility authority. Host wall-clock timestamps are stored strictly for observability and SLO metrics.

7. **Q7 — Restart reconciliation and `RECOVERY_GAP` gate for live write-backs**
   Accepted recommendation: `Yes. Fail closed on restart: read-only replay and diagnostics stay allowed, while live write-back dispatch stays paused until RECOVERY_GAP clears.`
   Effect: On crash or restart, compare every active source outbox's highest committed `source_sequence` against `InboxReceipt` high-water marks, incomplete multi-system write-back saga steps, and R2 raw logs; raise `RECOVERY_GAP` and pause outbound consequential write-back dispatch until reconciled.

8. **Q8 — Ticket scope and end-of-map `Not yet specified` handling**
   Accepted recommendation: `Yes to keeping #226 decision-only, and keep the five Not yet specified items listed as-is for the next chat to turn into fresh tickets (or rule out of scope) cleanly.`
   Effect: No repository files, JSON schemas, ADRs (`ADR-0046`, `ADR-0055`, `ADR-0056`, `ADR-0080`, `ADR-0082`), or `GLOSSARY.md` entries were modified in this session. All five `Not yet specified` items remain unchanged on map `#213` for the next chat.

### Context and verified facts (agent notes)

- Prior decisions and research consulted: [Research real-world downstream enterprise messiness and Commercial-Operations-Supply-Chain integration](https://github.com/aadehamid/pearland-petroleum-corporation/issues/221), [Audit PPC simulation runtime against SimPy and accounting ledger candidates](https://github.com/aadehamid/pearland-petroleum-corporation/issues/219), [Map Backcasting R01-R27 and ECE multi-format unstructured requirements against PPC generators](https://github.com/aadehamid/pearland-petroleum-corporation/issues/220), [Unified PPC canonical calendar and scenario co-location](https://github.com/aadehamid/pearland-petroleum-corporation/issues/217), [Minimal PPC workforce, roles, and authority ownership](https://github.com/aadehamid/pearland-petroleum-corporation/issues/218), reconciled [Simulation runtime stack and state-authority matrix](https://github.com/aadehamid/pearland-petroleum-corporation/issues/222) ([comment 7932277134](https://github.com/aadehamid/pearland-petroleum-corporation/issues/222#issuecomment-7932277134)), [Minimal coherent structured and multi-format unstructured generation contract](https://github.com/aadehamid/pearland-petroleum-corporation/issues/223) ([comment 7932755739](https://github.com/aadehamid/pearland-petroleum-corporation/issues/223#issuecomment-7932755739)), [Data storage topology, persistence layers, and cross-repo artifact distribution](https://github.com/aadehamid/pearland-petroleum-corporation/issues/227) ([comment 7934598177](https://github.com/aadehamid/pearland-petroleum-corporation/issues/227#issuecomment-7934598177)), [Cross-repository observable projection contract](https://github.com/aadehamid/pearland-petroleum-corporation/issues/224) ([comment 7935198219](https://github.com/aadehamid/pearland-petroleum-corporation/issues/224#issuecomment-7935198219)), and [Cross-ontology bridge contract for Operations, Business Process, and Backcasting](https://github.com/aadehamid/pearland-petroleum-corporation/issues/225) ([comment 7939328843](https://github.com/aadehamid/pearland-petroleum-corporation/issues/225#issuecomment-7939328843)).
- Live PPC schema and contract gaps verified before grilling:
  - `schemas/action_proposal.schema.json` and `schemas/action_authorization.schema.json` restrict `approver_role` to 4 roles (`Shift Supervisor`, `Refinery Operations Manager`, `Commercial Manager`, `VP Supply and Operations`) and omit `acting_for_assignment_id`.
  - `schemas/outbox_entry.schema.json` restricts `source_system` to 5 values (`ot_historian`, `refinery_lims`, `commercial_ctrm`, `logistics_mysql`, `edi_engineering`).
  - `schemas/action_receipt.schema.json` restricts `execution_status` to `EXECUTED`, `AUTO_EXECUTED`, `BLOCKED`, and `FAILED`.
  - Supporting docs verified: `docs/adr/0046-ot-it-integration-split-sparkplug-nats-outbox.md`, `docs/adr/0056-identity-steward-action-thresholds-and-refinery-a-parameters.md`, `docs/adr/0080-owner-wp7c-optin-enterprise-app-profiles.md`, `docs/adr/0082-ppc-root-world-model-sibling-coherence-and-visibility.md`, `docs/adr/0083-unit5a-v2-domain-bundle-and-observable-query-contract.md`, `docs/enterprise-architecture/01-enterprise-world/PPC-WORLD-002_Simulation_Time_Replay_and_Branches.md`, `docs/enterprise-architecture/05-intelligence-experience/PPC-AGENT-001_Agent_Tools_and_Consequential_Actions.md`, `schemas/policy_thresholds.yaml`, and `integration/outbox_inbox_service.py`.
- No repository files, ADRs, `GLOSSARY.md` entries, or schemas were modified in this session per Q8.
<!-- END VERBATIM GITHUB COMMENT -->

### Issue [#227](https://github.com/aadehamid/pearland-petroleum-corporation/issues/227): Data storage topology, persistence layers, and cross-repo artifact distribution

#### Comment [7934598177](https://github.com/aadehamid/pearland-petroleum-corporation/issues/227#issuecomment-7934598177) (2026-12-22T02:37:00Z)

<!-- BEGIN VERBATIM GITHUB COMMENT -->
## Resolution

The owner locked all decisions for PPC World Model v2's storage topology, persistence layers, hybrid `exe.dev` compute split, first-class Relate graph stack, Cloudflare R2 layout, and cross-repo artifact distribution across two grilling rounds on 2026-12-21, ending with an explicit Relate WASM note and `"yes to all"`.

### Owner's verbatim replies

- After Round 1 draft:
  > Why dont we wants to use the below now since we are building for a realistisc enteprise theses systems should not be optional
  > OpenMetadata (3.58 GiB), Twenty CRM (1.79 GiB), and ERPNext (3.33 GiB) as opt-in profiles
  > Relate should be a first class tool. It gives us capability that were not possible before.
  > I do want the solution to eventually run froma place where anyone accessing the various capabilities can access the data. This mean eventually the data will not sit on my Mac. we can use exe.dev as needed. Please check exe.dev existing VM. we can create a new one as needed.
- On `exe.dev` machine enrollment:
  > actually what will this mean for our set up https://exe.dev/docs/machines
  > before we go on to these current questions lets figure this thing out firt. I just register omarchy as a machine can you check?
- On hybrid compute and Cloudflare R2:
  > in order to relieve Omacrch of the memory a little but we can also create an exe native VM to hosue specific data. I agree with the cloudfare deciisions
- On shared VM capacity and laptop headroom:
  > As far as below goes it is okay. I dont run all the VM at the same time.
  > I do run other things on Omarchy... so I must also have memory and storage to do normal laptop stuffs.. this is why I want to have something in exe.dev dedicated VM to relieve Omarchy  A little bit
- Final confirmation of Round 2 (Q1–Q8):
  > Also we can leverage Relate WASM capability to expose graph on the app or web as needed.
  > yes to all

### Locked decisions

#### Cloudflare R2 decisions (locked prior to Round 2 via `"I agree with the cloudfare deciisions"`)

- **Analytical tables, Data Products, KPI Store, and the Git boundary:** Standardize on **Delta Lake** (Parquet + `_delta_log`) on Cloudflare R2 (single-writer Dagster with `aws_conditional_put="etag"`) queried read-only by DuckDB (`ADR-0045`); keep Iceberg and DuckLake out of v2. Keep only schemas, manifests, small YAML/JSON crosswalk seeds, `Release Manifest` records, and tiny golden test fixtures in Git. Never commit generated Parquet/Delta tables, SQLite/DuckDB/Relate binary databases, or any new v2 `Hidden Truth` realism priors, snapshots, or scoring keys (those live in `pearland-petroleum-hidden` only).
- **Unstructured corpus storage, Kimi cache, and derived indexes:** Store the ~600–750 native unstructured artifacts (12 formats) and immutable **Kimi K 2.8 preview** authoring cache entries in Cloudflare R2 under their two-bucket boundaries (`pearland-petroleum-corp` for observable, `pearland-petroleum-hidden` for hidden dossiers), indexed by SHA-256 with read-through caching. Treat every vector, full-text, and entity search index (Relate vector/full-text, `pgvector`, OpenSearch, SQLite FTS5) as disposable and fully rebuildable from source blobs.
- **Cross-repository `WorldExportBundle` v2 distribution:** Publish immutable `WorldExportBundle` v2 packages primarily to Cloudflare R2 (Delta tables, unstructured blobs, `.rl` Relate snapshots, N-Triples RDF snapshots, and `Release Manifest` records). Each consuming repository commits only a small SHA-256 lockfile and manifest, fetches verified artifacts into a local content-addressed cache (`PPC_BUNDLE_CACHE_DIR`), and leaves frozen `unit5a-v1/` and `unit5a-v2/` vendored fixtures untouched. Pair R2 with authenticated live endpoints on the shared PPC `exe.dev` deployment so humans and sibling apps can access live enterprise stores without holding copies on the owner's Mac.

#### Round 2 (owner reply: `"Also we can leverage Relate WASM capability to expose graph on the app or web as needed. "` + `"yes to all"`)

1. **Q1 — Always-on enterprise apps and laptop-headroom hybrid `exe.dev` split:** Make **OpenMetadata, Twenty CRM, and ERPNext** required, always-on components of the canonical shared PPC topology (amending `ADR-0080`'s opt-in-only default), while keeping pinned R2 observable projections for offline CI and 4 GB sibling VMs (`ADR-0082`, `#151`). Split compute across two replaceable hosts backed by Cloudflare R2:
   - **Dedicated native `exe.dev` PPC VM** (new VM, not reusing `factory-floor`, `tar-frozen-work-list`, or `databases`): decoupled, always-reachable core/data services — `workspace` API/reverse-proxy (`512 MiB`), `postgres`/TimescaleDB (`2.5 GiB`), `nats` (`256 MiB`), `mosquitto` (`128 MiB`), `otel-collector` (`256 MiB`), and read-only **Relate** Bolt replica (**~3.7–4.8 GiB** steady-state; `mysql` `1.13 GiB` and `neo4j` compat `3.0 GiB` added only when active). Size against the existing `4 GB` Personal-plan shared pool first (since idle VMs do not reserve caps concurrently) and upgrade to `4 vCPU / 8 GB` ($35/mo) only if active contention requires it.
   - **`omarchy-taekwondo.exe.xyz`** (`30 GiB` RAM, `24 GiB` available, `373G` free disk, `4` cores, enrolled via `exedevd`): required enterprise apps colocated with their own app databases — **OpenMetadata** (`3.58 GiB`), **Twenty CRM** (`1.79 GiB`), **ERPNext** (`3.33 GiB`), plus local single-writer **Relate** / simulation runs — capped at **~8.7–10 GiB** steady-state so **~14–15 GiB RAM** and **>300G disk** stay free for normal laptop work.
   - **Cloudflare R2** (`pearland-petroleum-corp` and `pearland-petroleum-hidden`): durable off-host store for bundles, Delta tables, unstructured blobs, Kimi cache, `.rl`/N-Triples snapshots, and all DB backups.
   - **Observability/BI (`infra/docker-compose.wp7c.yml` — Grafana, Langfuse v3, Superset, `+5.06 GiB`)**: remains optional so neither host loses its headroom.
   - Never place `pearland-petroleum-hidden` credentials (`ADR-0057`) on any host shared with operational or demo viewers.

2. **Q2 — SQLite WAL vs PostgreSQL 17 persistence boundary:** Keep **SQLite WAL** plus canonical SHA-256 JSON manifests as the authoritative persistence layer for Canonical World simulation runs, deterministic seeds, composite `Branch` checkpoints, the double-entry subledger, and the finance outbox/inbox (backed up to R2 via Litestream-compatible WAL snapshots). Reserve **PostgreSQL 17** for live multi-user services (`workflow_state`, RBAC, approvals, LangGraph checkpoints, and live API/stream ingestion). Keep `Hidden Truth` snapshots exclusively in `pearland-petroleum-hidden` (`ADR-0057`).

3. **Q3 — Relate as first-class primary graph store (with Relate WASM), Turtle/SHACL, Oxigraph, and Neo4j compat:** Promote **Relate v1.4.0** to first-class primary LPG/hybrid query engine — serving portable `.rl` snapshots distributed via R2, single-writer ingestion plus `--read-only` Bolt multi-client reads, built-in vector/full-text/spatial indexes, Arrow/Parquet export, and **`@relate/relate-wasm`** to expose graph exploration in the app or web as needed (`ADR-0052`, `ADR-0063`). Keep **Git Turtle + `pyshacl`** as the formal ontology source of truth (with RDF-to-LPG loss reports per `ADR-0044`), use embedded **Oxigraph** for RDF/SPARQL queries (no JVM Fuseki server), store `IDENTITY_STEWARD` crosswalks as Git-reviewed YAML/CSV seeds compiled to versioned Delta/Parquet tables, and retain **Neo4j 5.26** strictly as a secondary compatibility projection (e.g., for `tar-twin`'s `n10s` SHACL triggers via `relate push` or the existing loader).

4. **Q4 — Historian tiering and live headless `Branch` streaming bus:** Persist full 36-month historical OT/historian archives in Parquet/Delta on R2, load active/live operational windows into **TimescaleDB** hypertables for live SQL/connector access, and reserve **NATS JetStream** and **Mosquitto MQTT/Sparkplug B** strictly for live headless `Branch` streaming (`ADR-0046`, never quiet-history replay).

5. **Q5 — Additive R2 v2 prefix layout and `R25` holdout isolation:** Extend `infra/r2/r2_prefix_map.yaml` additively inside the existing two buckets (`ADR-0057`) without altering frozen v1 prefixes:
   - `pearland-petroleum-corp`: `raw/documents/sha256/<ab>/<sha256>`, `cache/kimi_v2/`, `delta/v2/{development,validation,r25_holdout}/`, `graph/v2/{rdf,relate,crosswalks}/`, `exports/world_bundle/v2/observable/<bundle_version>/` (`r25_holdout` excluded from default consumer manifests and gated by an explicit evaluation flag), and `backups/v2/{sqlite,postgres,mariadb,mysql,relate}/`.
   - `pearland-petroleum-hidden`: `evaluation/hidden/v2/world_version=.../`, `evaluation/hidden/v2/priors/`, `evaluation/hidden/v2/scoring_keys/`, and `evaluation/hidden/v2/world_bundle/<bundle_version>/` (never committed to Git).

6. **Q6 — Backup, RPO/RTO, and `RECOVERY_GAP` contract:** Extending `ADR-0067` and `#222`, back up every stateful store to `pearland-petroleum-corp/backups/v2/` (with `Hidden Truth` snapshots backed up only to `pearland-petroleum-hidden`): Litestream-compatible WAL shipping for SQLite, WAL archiving for PostgreSQL 17, row-binlog backups for MariaDB/MySQL, and versioned immutable `.rl` + N-Triples snapshot uploads for Relate/Oxigraph. Raise `RECOVERY_GAP` on any missing restore tail between outbox sequence numbers, inbox high-water marks, and R2 logs. Exclude disposable search/vector/index caches from backups because they rebuild deterministically from R2 source blobs.

7. **Q7 — 1-to-1 synthetic-to-real enterprise storage adapter map:** Define one port interface per storage layer so dependent repos (`downstream-backcasting`, `tar-twin-frozen-worklist-demo`, `ECE`, `ICE`, `EDI`, `EPM`) never import vendor SDKs directly:

   | Layer | PPC v2 synthetic store | Real enterprise equivalent |
   |---|---|---|
   | Analytical lakehouse | Delta Lake on Cloudflare R2 + DuckDB | Databricks / ADLS / S3 Delta Lake |
   | Unstructured evidence blobs | Cloudflare R2 (`raw/documents/sha256/`) | SharePoint / Exchange / S3 / ECM |
   | OT historian archive + live | R2 Parquet/Delta + TimescaleDB | AVEVA PI / Aspen IP.21 |
   | Live event/telemetry bus | NATS JetStream + Mosquitto (Sparkplug B) | Kafka / Azure Event Hubs / site MQTT broker |
   | Operational apps (ERP / CRM / Catalog) | ERPNext (MariaDB) / Twenty (Postgres) / OpenMetadata | SAP S/4HANA / Salesforce / Purview or Collibra |
   | Ontology / KG / Crosswalks | Git Turtle + Oxigraph + **Relate** (+ Relate WASM, Neo4j compat) | Enterprise RDF catalog + LPG serving graph |
   | Canonical simulation + branch state | SQLite WAL + SHA-256 JSON manifests | Production MES/CTRM/ERP state + snapshot store |

8. **Q8 — Decision-only ticket scope and `Not yet specified` on map `#213`:** Keep `#227` decision-only (matching `#217`, `#218`, `#222`, `#223`), deferring ADR amendments (`ADR-0044`, `ADR-0045`, `ADR-0052`, `ADR-0053`, `ADR-0055`, `ADR-0057`, `ADR-0063`, `ADR-0067`, `ADR-0080`, `ADR-0082`), `infra/r2/r2_prefix_map.yaml`, `schemas/world_export_bundle.schema.json`, `GLOSSARY.md` edits, and `exe.dev` VM provisioning/upgrades to the spec and build phase. Leave `Multi-year horizon scaling and compute budgets` in `Not yet specified` on map `#213` until runtime/storage sizes are benchmarked.

### Context and verified facts (agent notes)

- **Live `exe.dev` state checked 2026-12-21:** Personal plan `$15/mo` (`2 vCPU / 4 GB` shared pool across active VMs, `100 GB` disk with `56.1 GB` used, `200 GB` TX with `862.8 MB` used; next tier `4 vCPU / 8 GB` = `$35/mo`, `8 vCPU / 16 GB` = `$75/mo`, `16 vCPU / 32 GB` = `$155/mo`). Existing 5 native VMs: `low-level`, `tar-frozen-work-list` (`3.8 GiB`, TAR twin), `factory-floor` (`7.7 GiB`, `96%` disk full), `workers`, `databases` (`3.8 GiB`, native Postgres 18).
- **Enrolled machine checked 2026-12-21:** `omarchy-taekwondo.exe.xyz` (`amd64` Linux `7.3.10-4-omarchy`, `exedevd v0.20644.945560205`, `4` cores, `30 GiB` RAM / `6.3 GiB` used / `24 GiB` available, `38 GiB` swap free, `475G` disk / `373G` free, `Docker 29.10.1` installed; `docker ps` exited non-zero — daemon or group access to check at provisioning).
- **Docker Compose RAM limits verified from repo YAML:** `infra/docker-compose.yml` = `7,936 MiB` (`7.75 GiB`); `infra/docker-compose.wp7c-enterprise.yml` = `10,240 MiB` (`10.00 GiB` configured, ~`8.5 GiB` steady-state per `ADR-0080`); `infra/docker-compose.wp7c.yml` = `5,184 MiB` (`5.06 GiB`).
- **Local Relate verified:** `Relate v1.4.0` (Apache 2.0 binary) installed locally; note `relate-db` Python package installs from source until first tagged PyPI release, `db.ontology.*` is behind `RELATE_PREVIEW=ontology`, and each database accepts one writer process (`relate serve --read-only` for concurrent reads).
- **No repository files, ADRs, `GLOSSARY.md` entries, or `exe.dev` VMs were modified or created in this session per Q8.**
<!-- END VERBATIM GITHUB COMMENT -->

### Issue [#233](https://github.com/aadehamid/pearland-petroleum-corporation/issues/233): Verification matrix, formal invariants, and evidence plan for PPC World Model v2

#### Comment [8018737664](https://github.com/aadehamid/pearland-petroleum-corporation/issues/233#issuecomment-8018737664) (2026-12-24T03:14:06Z)

<!-- BEGIN VERBATIM GITHUB COMMENT -->
## Resolution

The owner approved all nine Round 1 recommendations on 2026-12-23 for [Verification matrix, formal invariants, and evidence plan for PPC World Model v2](https://github.com/aadehamid/pearland-petroleum-corporation/issues/233).

### Owner's verbatim reply

- Round 1 (Q1-Q9, each worded so "yes" accepts the recommendation):
  > yes to all

### Locked decisions

1. **Q1 - Risk-ranked property catalog across all 8 PPC v2 boundaries**
   Accepted recommendation:
   > Yes. Adopt this three-tier (`P0` / `P1` / `P2`) safety-and-liveness property catalog across all eight PPC v2 boundaries as the baseline for build tickets (with exact fault-rate thresholds staying in `#235`).

   | Tier | Boundary | Consumer harmed if violated | Safety (must never happen) | Liveness (must eventually happen) |
   | --- | --- | --- | --- | --- |
   | **P0** | **Live headless Branch write-back (`#226`)** | Operators, ERPNext/Twenty/P6 records, Backcasting history | Double durable write per `idempotency_key`; write to committed parent history (`2025-07..2028-03`); autonomous L0-L2 write; stale-revision overwrite; expired/denied approval executing; wall-clock reordering causal order | Every accepted write-back saga settles (`EXECUTED`), compensates (`COMPENSATED`), expires (`EXPIRED`), dead-letters (`DEAD_LETTERED`), or escalates (`MANUAL_RECONCILIATION_REQUIRED`); every raised `RECOVERY_GAP` resolves to resumed dispatch or explicit operator hold |
   | **P0** | **Cross-repo observable projections & Hidden Truth isolation (`#224`)** | Sister repos, blind agents, evaluation validity | Any `Hidden Truth` value, canary, URI, or count in observable bundles; default inclusion of `r25_holdout`; post-cutoff leak including `delivered_at <= cutoff_utc < ingested_at`; altered bytes bypassing `expected_manifest_sha256` | Every published observable bundle yields a complete `leak_audit` receipt and consumer parity verdict against `parity_vectors.json` |
   | **P0** | **Workforce, authority & access gates (`#218`, `#226`)** | Security, audit, OT safety | `ALLOW` beating `DENY`; revoked/expired/backdated **Access Grant** passing; self-approval (`proposer == approver`) or non-human approver on gated action; passing assay alone clearing `QUALITY_HOLD` without **Release Authorization** | Every expired or unattended approval escalates via `Delegation` / `ReportingLine` or terminates cleanly as `EXPIRED` |
   | **P0** | **Runtime & conservation (`#222`)** | Physical model credibility, Finance GL | Conservation jump at Tier R/C/D handoffs exceeding `1e-6` mass/element/sulfur, `1e-4` energy, or `0`-cent GL; non-writer mutating another domain's state; `UNKNOWN_COST` treated as `0` at close; silent queue drop | Every `ppc-resource-queue/1` item eventually completes, balks with an explicit event, or escalates on SLA timeout; every period close either finishes with zero `UNKNOWN_COST` holds or reports blocked items |
   | **P1** | **Storage & R2/SQLite/Parquet distribution (`#227`)** | Recovery, Backcasting, multi-user API | Missing restore tail silently skipped instead of raising `RECOVERY_GAP`; `pearland-petroleum-hidden` creds on shared viewer hosts; disposable index treated as authoritative; unverified R2/Delta overwrite | Restoring from R2 backups plus WAL/binlogs either reaches a consistent committed state or halts explicitly with `RECOVERY_GAP` |
   | **P1** | **Four-ontology bridges (`#225`)** | Graph queries, ECE/Backcasting reasoning | `owl:sameAs` used for source-to-canonical linking; ambiguous/unmapped tag auto-merged instead of `UNRESOLVED`; `Option` counted as `Instruction`; `Access Grant` entailing `prov:used` reliance | Every `semantic_release` bump produces `pyshacl`, Oxigraph SPARQL, Relate Cypher, and RDF-to-LPG loss reports |
   | **P1** | **Calendar & DST (`#217`, `#223`)** | Close ledgers, shift handoffs, cutoff checks | Naive or non-UTC internal timestamps; ambiguous DST fall-back (`2025-11-02`, `2026-11-01`, `2027-11-07`) misordered without `fold == 1` offset; late invoice mutating closed month silently | Every operating window produces exact 23h/25h DST day boundaries, 11h/13h night shifts, and deterministic month-end close checkpoints |
   | **P2** | **Structured & unstructured generation (`#223`, `#237`)** | Corpus builders, Kimi cost control, ECE replay | Future token or `Hidden Truth` leak in Kimi prompts; silent fallback to forbidden/unapproved model alias; missing provenance field; `reasoning_content` mixed into JSON output; unharmonized tag bypassing gate | Every authoring wave either completes inside cap or checkpoints cleanly to R2 cache with resumable exit status |

2. **Q2 - Method allocation across non-state-machine properties**
   Accepted recommendation:
   > Yes. Lock this method allocation across CrossHair/Hypothesis, Z3/OR-Tools, dReal4/physics checks, SHACL/OWL/SPARQL/Relate, and real consumer round-trips.

   Details agreed in Round 1:
   - **Pure-Python contracts, parsers, calendars, guards (`ADR-0090`):** CrossHair (`contracts.toml` reviewed inventory + `--report_all`, matching every `post:` line once) plus Hypothesis and finite boundary tests covering UTC `Z` + DST `fold == 1` parsers, 7-clock monotonic/60s cutoff predicates, `workforce_v2` deny-precedence and maker-checker predicates, integer-cent `Fraction`/`ROUND_HALF_EVEN` subledger and `UNKNOWN_COST` rules, 6-class tag-harmonization fail-closed gate, `r25_holdout` exclusion, `parity_vectors.json` evaluators, and `#237` Kimi cap/backoff/fallback/cache-header guards.
   - **Constraint feasibility & scheduling:** `z3-solver` (`UNSAT` proofs for `PO-01`, `PO-04`, `PO-05`, `PO-14`, `UC-3` backcasting, blend/release/admission, and `UNKNOWN_COST` close gates); `OR-Tools` CP-SAT (`ADR-0088`) plus independent constraint checkers verifying feasible turnaround schedules (never claiming optimality on timeout).
   - **Continuous nonlinear operating limits:** `dReal4` (`delta`-sat checked separately against original unweakened limits, pinned container image digest) plus independent numerical/physical checks (`CasADi`/`IDAS`, `thermo`/`chemicals`, Tier R/C/D handoff checks).
   - **Four-ontology bridges:** Git Turtle + `pyshacl` (all 4 layers), OWL reasoning strictly under declared profiles (no blanket `owl:imports`), embedded Oxigraph exact SPARQL regression (missing/forbidden rows, multiplicity, datatypes, units, named graphs), Relate Cypher parity, and explicit RDF-to-LPG loss report.
   - **Real consumer round-trips:** Open exported `WorldExportBundle` v2 artifacts in `downstream-backcasting`, `tar-twin-frozen-worklist-demo`, `ECE`, `ICE`, and `EDI` adapters (pinned R2 lockfile mode, zero hidden credentials) and compare rows, types, cutoffs, and `UNRESOLVED` results against independent worked-example oracles.

3. **Q3 - `#226` write-back invariants, liveness backend choice, and real lock/recovery tests**
   Accepted recommendation:
   > Yes. Lock these `#226` safety and liveness invariants, use Quint with Apalache (safety) plus Quint TLC backend or minimal native TLA+/TLC (liveness under explicit fairness), and pair them with real competing-process POSIX/SQLite WAL lock and crash-recovery tests.

   Details agreed in Round 1:
   - **Formal safety invariants (Quint/Apalache, finite bounds `>= 2` workers, `>= 1` retry each, `>= 2` saga steps, lost replies after commit):**
     - At-most-one durable write-back effect per `(branch_id, target_system, idempotency_key)` under lost replies, retries, and competing workers.
     - Same `idempotency_key` + different `payload_digest` quarantines with zero side effect.
     - Committed parent **Canonical World** history (`2025-07..2028-03`) is never mutated by any forward `Branch` write-back.
     - Zero autonomous L0-L2 writes; stale `expected_source_revisions`, `DENIED`, and `EXPIRED` authorizations produce zero side effects; `RECOVERY_GAP` blocks outbound consequential dispatch.
     - Wall-clock arrival order never alters causal ordering or logical `expires_at` / `cutoff_utc` evaluation.
   - **Formal liveness/progress invariants (explicit weak fairness on enabled workers, bounded retries, eventual service response):**
     - Every accepted write-back saga eventually reaches a terminal state (`EXECUTED`, `COMPENSATED`, `EXPIRED`, `DEAD_LETTERED`, or `MANUAL_RECONCILIATION_REQUIRED`).
     - Run safety in Apalache (`scripts/check_quint.sh`) and liveness/fairness in **Quint's TLC backend (`--backend=tlc`)**, falling back to minimal native TLA+/TLC only if Quint `0.35.0` cannot express a required fairness constraint (lifting `ADR-0091`'s TLA+/TLC deferral solely for `#226` liveness; recording bounds, fairness assumptions, and full exhaustion vs resource limit).
   - **Real POSIX/DB lock and storage recovery tests:**
     - Competing OS processes contending on SQLite WAL writer locks and advisory file locks, verifying single durable effect and clean retry.
     - Fault-injected crash/lost-reply-after-commit tests against real SQLite WAL + `FinancePostingOutboxAdapter` + stub HTTP/ACL target, covering `PARTIAL` saga compensation, `MANUAL_RECONCILIATION_REQUIRED` halt, and `RECOVERY_GAP` restart pause.

4. **Q4 - Reusing existing Quint models and `pstack` workflow scope (`ADR-0091`)**
   Accepted recommendation:
   > Yes. Reuse and extend the existing Quint models, add only `v2_writeback_saga.qnt` and `v2_cutoff_and_authority.qnt`, and keep `pstack` workflows strictly local and operator-invoked.

   Details agreed in Round 1: extend `po03_idempotency.qnt`, `po09_branch_isolation.qnt`, `po10_policy_authorization.qnt`, `po19_tank_cert_and_crude_switch.qnt`, and `j29_delivery_isolation.qnt`; add only `v2_writeback_saga.qnt` (`#226` multi-system saga, lock, lost-reply, `RECOVERY_GAP`, liveness) and `v2_cutoff_and_authority.qnt` (7-clock `delivered_at <= cutoff_utc < ingested_at`, `Access Grant` vs `Release Authorization` vs `Operational Permit`, `r25_holdout` gating); keep `pstack` workflows (`create-formal-verification-skill`, `maintain-formal-verification-skill`, `statechart`) strictly operator-invoked locally and never a CI dependency (`ADR-0091`).

5. **Q5 - Mandatory negative controls (mutation / fault-injection)**
   Accepted recommendation:
   > Yes. Require these executed mutation / fault-injection negative controls (distinct failing log + clean restored rerun) for every `P0` and `P1` gate before trusting a pass.

   Details agreed in Round 1 (in a disposable copy with `PYTHONDONTWRITEBYTECODE=1`, restored and rerun afterward):
   - **Quint `_mutant_` controls (`scripts/quint_checks.py` pattern):** real solver counterexample (`code == 1`, invariant violation trace) for dropped idempotency guard, global non-branch key, parent history mutation, `ALLOW` beating `DENY`, expired/backdated grant passing, bypassed `RECOVERY_GAP`, missing saga compensation, and wall-clock-driven expiry.
   - **CrossHair / unit mutation controls:** flipped boundary comparisons (`<` vs `<=` on 60s `ingested_at` cutoff, `>=` vs `>` on approval/expiry/tier bounds), dropped `fold == 1` offset check, `UNKNOWN_COST` treated as `0`, dropped `maker != checker`, allowed `NaN`/`inf`, and dropped tag-ambiguity fail-closed guard.
   - **Leak & ontology controls:** salted `Hidden Truth` canary injected into an observable fixture (must fail producer `leak_audit`); forbidden token, altered byte, or dropped/added file (must fail consumer manifest gate); `owl:sameAs`, `Option` typed as `Instruction`, uncertified `AssayResult` clearing `QUALITY_HOLD`, or `r25_holdout` without flag (must fail `pyshacl`/SPARQL/Relate gates).
   - **Conservation & storage controls:** Tier R/C/D mass/sulfur/energy jump, `1`-cent GL imbalance, or missing restore tail (must fail conservation check / raise `RECOVERY_GAP`).
   - **Kimi `#237` controls:** future token, mismatched fact digit, `reasoning_content` leak, forbidden fallback alias, or missing provenance field (must fail guard).

6. **Q6 - Model-to-code correspondence and `VERIFICATION_DRIFT` rules**
   Accepted recommendation:
   > Yes. Lock this correspondence manifest, sync-commit pointer, counterexample replay triage, and `VERIFICATION_DRIFT` rule across all formal models.

   Details agreed in Round 1:
   - Every formal model (`Quint`, `Z3`, `dReal4`, and `v2` write-back/cutoff models) maintains a checked correspondence manifest mapping each model action and state variable to exact Python files, symbols, SQLite/Delta tables, and indivisible atomic boundaries.
   - **Sync pointer:** record the last verified default-branch landed commit; flag `VERIFICATION_DRIFT` when a PR touches a mapped file, dependency, lock scope, or policy, even if the unmodified model still passes.
   - **Counterexample triage:** replay counterexamples safely against the real implementation (recording why if replay is unsafe); keep the invariant intact; label a real violation `bug` (fix code + add regression) and a stale mapping `VERIFICATION_DRIFT` (withhold affected claim until updated and rerun).
   - **Post-merge maintenance:** after a squash/rebase merge touching verified code, reconcile against the actual landed diff before advancing the sync pointer (using `maintain-formal-verification-skill` in a separate verification-only PR when invoked).

7. **Q7 - Evidence division between PPC `ppc-verification/1` and Home `verification-evidence.md`**
   Accepted recommendation:
   > Yes. Keep `ppc-verification/1` as the automated report for all checks (adding distinct `INCONCLUSIVE` / `TIMEOUT` / `UNSUPPORTED` outcomes during build), and require Home's three-record `verification-evidence.md` envelope for `P0` properties and formal-check release gates.

   Details agreed in Round 1:
   - **PPC native `ppc-verification/1` (`scripts/verification_report.py`):** automated execution report for all `scripts/check.sh` and `scripts/check_quint.sh` runs (`P0`, `P1`, `P2`) with `revision`, `tree_sha256`, `input_sha256`, tool/version pins, durations, omissions, and `stale()` checks; extend during build to represent `INCONCLUSIVE` / `TIMEOUT` / `UNSUPPORTED` distinctly.
   - **Home optional three-record `verification-evidence.md` (`verification-plan/1`, `verification-results/1`, `verification-review/1`):** required for **`P0` properties and formal-check/release-gate changes** (`#226` write-back, `#224` leak/cutoff isolation, `#218` authority, `#222` conservation/Tier handoffs), with external approved-plan SHA-256 and independent reviewer `ACCEPT` review digest confirming correspondence, carried checks, and negative-control artifacts. Large logs stay in R2/CI artifacts referenced by path and SHA-256.

8. **Q8 - Inconclusive/timeout blocking rule and build-ticket acceptance criteria**
   Accepted recommendation:
   > Yes. Lock this `INCONCLUSIVE`-blocks-claim rule (narrowing `allow_inconclusive` with documented secondary discharge and honest claim labels) and require all six upfront acceptance fields on every v2 build ticket.

   Details agreed in Round 1:
   - Any timeout, unfinished search, `UNSUPPORTED` path, or engine disagreement on a required claim reports `INCONCLUSIVE` and blocks completion of that claim even if all unit tests pass.
   - CrossHair `allow_inconclusive` entries are allowed only with a documented reason, a confirmed finite companion `*_boundary` check in the same run, and an explicit secondary gate (Hypothesis, Z3 `UNSAT`, or direct unit test) discharging the exact property — never counted as `PROVED` or `VERIFIED_WITHIN_BOUNDS`.
   - `dReal4` `delta`-sat alone never clears a safety limit; check the original unweakened inequality separately.
   - `OR-Tools` timeout without a feasible plan leaves feasibility open; require conclusive status for infeasibility or optimality.
   - **Every v2 build ticket must declare upfront:** (a) property ID(s) and tier (`P0`/`P1`/`P2`), (b) safety and liveness statement + harmed consumer, (c) assigned verification method(s) and bounds/fairness assumptions, (d) independent oracle (not self-generated output), (e) required negative control(s), and (f) required evidence artifact (`ppc-verification/1` alone vs `ppc-verification/1` + `verification-evidence.md`).

9. **Q9 - Ticket scope and `GLOSSARY.md` / ADR deferrals**
   Accepted recommendation:
   > Yes. Keep `#233` decision-only with no repo edits, reuse existing **Proof Obligation** terminology in `GLOSSARY.md`, and defer ADR and tooling updates to the spec/build phase.

### Context and verified facts (agent notes)

- Local PPC files verified on 2026-12-23: `GLOSSARY.md`, `docs/adr/0050-formal-verification-and-benchmark-stack.md`, `docs/adr/0090-crosshair-symbolic-checks-for-pure-contracts.md`, `docs/adr/0091-pstack-formal-verification-skills.md`, `scripts/check.sh`, `scripts/check_quint.sh`, `scripts/quint_checks.py` (`QUINT_VERSION = "0.35.0"`, `APALACHE_VERSION = "0.62.4"`, 9 safety models, 18 `_mutant_` controls, no temporal/liveness backend yet), `scripts/verification_report.py` (`ppc-verification/1`), `verification/crosshair/contracts.toml` (12 `allow_inconclusive` entries in `check_contracts`, 4 in `check_j09_timeline`), and `verification/crosshair/report.py`.
- Prior closed decisions consumed: `#217`, `#218`, `#222`, `#223`, `#224`, `#225`, `#226`, `#227`, and `#237`.
- Scope verified: no edits were made to generators, verification scripts, `contracts.toml`, schemas, `GLOSSARY.md`, or ADRs. Ticket `#234` and branch `research/messiness-fault-calibration` were left untouched.
<!-- END VERBATIM GITHUB COMMENT -->

### Issue [#235](https://github.com/aadehamid/pearland-petroleum-corporation/issues/235): Calibrate v2 messiness frequencies, severities, and negative-control thresholds

#### Comment [8019267836](https://github.com/aadehamid/pearland-petroleum-corporation/issues/235#issuecomment-8019267836) (2026-12-24T03:35:47Z)

<!-- BEGIN VERBATIM GITHUB COMMENT -->
## Resolution

The owner approved all ten Round 1 recommendations on 2026-12-23 for [Calibrate v2 messiness frequencies, severities, and negative-control thresholds](https://github.com/aadehamid/pearland-petroleum-corporation/issues/235).

### Owner's verbatim reply

- Round 1 (Q1-Q10, each worded so "yes" accepts the recommendation):
  > Yes to all.

### Locked decisions

1. **Q1 - Category 1 (OT, historian, control loop, and SIS) frequencies, severities, and Tier R/C/D scaling**
   Accepted recommendation:
   > Yes. Lock these OT, historian, control-loop, and SIS calibration values across `Tier R`, `Tier C`, and `Tier D`, documenting the UAF-vs-raw-imbalance and operational-vs-OREDA distinctions explicitly.

   | Parameter | Locked v2 value | Tier R (1 h) / C (1 m) / D (dynamic) | Provenance & grounding |
   | --- | --- | --- | --- |
   | Reconciled monthly UAF loss (reporting benchmark) | `0.35–0.55%` of crude throughput (mean `0.47%`, SD `0.12%`) | Monthly close benchmark | `ESTIMATED` (Energy Institute HM 31 summary) |
   | Raw daily plant meter imbalance (E1) | Median `1.0–3.0%`, p95 `<= 5.0%` (`+1.15%` crude bias, `-0.75%` product bias, `0.35%/d` drift sigma) | Computed daily across `>= 30` days, `5` seeds | `Repo baseline` / `ESTIMATED` (`refinery_a_realism_priors_v2.yaml`) |
   | Transmitter noise, bias, drift, lag (`180 d` recal reset) | Flow `0.65%` / `±0.9%` / `0.015%/d` / `3 s`; Temp `0.25%` / `±0.3%` / `0.008%/d` / `25 s`; P/L/S/V `0.2%` / `±0.15%` / `0.005%/d` / `5 s`; Analyzers `0.8%` / `±0.4%` / `0.02%/d` / dead time `300 s` or `1,800 s`; BPCS `.SP`/`.OP` zero noise | Read-side **Source Record** skin only; zero noise inside physics kernel (`Tier D`) | `Repo baseline` (`SCENARIO_ASSUMPTION`) |
   | Control loops (`10` loops) | `10%` manual (`1/10`), `30%` poor/oscillating (`3/10`) with Choudhury `(S, J)` `(5.0/2.0, 4.0/2.5, 3.5/3.0)` | Active in `Tier C` and `Tier D`; hourly snapshot in `Tier R` | `ESTIMATED` (Desborough & Miller 2002: `36%` manual, `32%` fair/poor; Bialkowski 1992 / Choudhury et al. 2005: `~30%` valve-oscillatory) |
   | Operational tag faults (distinct from OREDA hardware `lambda_DU` `0.004–0.09`/yr) | Frozen `0.4/yr` (`5–29` steps, `QUALITY_UNCERTAIN`); Bad `0.5/yr` (`3–14` steps, `QUALITY_BAD`); Spike `1.2/yr` (`±8%` span, `1` step) | `Tier C`: exact `1 m` step counts; `Tier R`: event marker collapsed to `1` hourly bin; `Tier D`: read-side skin only | `SCENARIO_ASSUMPTION` (`Repo baseline`, bundling impulse-line/interface/maintenance drops) |
   | Multi-day historian outage (new in v2) | `1` outage per 36-month baseline, `24–72 h` duration (`validation` window), backfill-tagged gap | **Source Record** archive only; **Canonical World** stays continuous | `SCENARIO_ASSUMPTION` |
   | Sparkplug edge outages | `4.0/yr`, `120–900 s` (`NDEATH`/`NBIRTH`) | `Tier C` / `Tier D` live stream; summary flag in `Tier R` | `SCENARIO_ASSUMPTION` (`Repo baseline`) |
   | SIS unplanned trips | `1.5/yr` across `4` `2oo3` SIFs | Event-driven across all tiers | `SCENARIO_ASSUMPTION` (`Repo baseline`) |
   | `America/Chicago` DST transitions | Exactly `1` skipped hour (`23 h` day) and `1` repeated hour (`25 h` day, `fold == 1`) per year (`2025-11-02`, `2026-11-01`, `2027-11-07` fall-back) | All tiers store UTC `Z`; local rollups test the planted fault | `OBSERVED` (IANA tzdata / AVEVA PI UTC storage) |

2. **Q2 - Category 2 (Lab and LIMS) precision standards and operational defect rates**
   Accepted recommendation:
   > Yes. Update `ASTM_D5191` to the primary standard formula (`0.01014 * (DVPE + 23.2)` psi for `1 L`), keep the other five ASTM formulas as `OBSERVED`, and lock those operational LIMS rates as `SCENARIO_ASSUMPTION`.

   - Precision (`sigma_R = R / 2.77`, `OBSERVED` primary standards): `ASTM_D5191` updated from `0.4` psi to `0.01014 * (DVPE + 23.2)` psi for `1 L` containers (`0.30` psi at `6.4` psi DVPE; range `0.26–0.38` psi; `0.23` psi applies to `250 mL` containers per ASTM D5191 / RR:D02-1286 & U.S. EPA `40 CFR 1090.1360`); keep `ASTM_D2699` (`0.7` RON), `ASTM_D5453` (`0.5797 * X^0.75` for `X < 400` ppmw = `3.26` at `10` ppmw; `0.1267 * X` for `>= 400`), `ASTM_D613` (Table 2: `3.8` at `48` CN, `4.3` at `52` CN), `ASTM_D93` (`0.071 * T_C`), and `ASTM_D2500` (`4 °C`).
   - Operational LIMS (`SCENARIO_ASSUMPTION`): turnaround lag `30–240 min` standard (`15–30%` receive, `45–65%` test, remainder approve), `60 min` rush SLA (`#223`); partial single-property retest `2–4%` (`err_scale = 2.2`, `+5 min` restart delay); restated CoA `~1%` of lots (min `1` per active scenario window, `+4 h` lag matching `j09_lot44_timeline.py`); mislabeled/wrong-tank sample `1` deterministic case per `12` months (`3` total, holding `QUALITY_HOLD`); un-superseded conflicting email CoA `1` per active scenario window (`2–3` total).

3. **Q3 - Category 3 (Commercial, logistics, and finance) exception rates**
   Accepted recommendation:
   > Yes. Lock these Category 3 rates with the exact `ESTIMATED`, `SCENARIO_ASSUMPTION`, and `OBSERVED` provenance split above.

   | Exception | Locked v2 value | Provenance & grounding |
   | --- | --- | --- |
   | Duplicate vendor/freight invoices | `0.5%` of incoming invoices (min `3` across `36` months) | `ESTIMATED` (IOFM `0.1–0.5%` duplicates; APQC `1.5%` median erroneous disbursements) |
   | Incoming invoice exceptions (manual touch / mismatch) | `10%` baseline (`Tier R`), `12–15%` (`Tier C`), with `2–3%` escalating to formal price dispute / credit memo (like `j29_customer_delivery.py`'s `$2.50/bbl` dispute) | `ESTIMATED` (Ardent Partners: `9–11.1%` Best-in-Class, `18.4%` avg) |
   | Split multi-compartment rack loads | `15%` of truck orders (`Tier R`), `25%` (`Tier C`) | `SCENARIO_ASSUMPTION` (SAP IS-Oil TD mechanism verified) |
   | Negative-quantity eBOL reversals | `1.0%` of rack loads (min `3` across `36` months) | `SCENARIO_ASSUMPTION` (PIDX 5.02 mechanism verified) |
   | Floating-price true-ups and month-end accruals | `100%` of indexed term contracts, `+2–5` business-day settlement lag | `SCENARIO_ASSUMPTION` (SAP CPE mechanism verified) |
   | `UNKNOWN_COST` holds | `1` deterministic case per `12` months (`3` total), failing closed at close | `SCENARIO_ASSUMPTION` (`#222`) |
   | Marine demurrage claims & time bar | `5%` of marine voyages (`SCENARIO_ASSUMPTION`); `90`-day contractual time bar (`OBSERVED`, ASBATANKVOY/SHELLVOY riders) with `1` deterministic missing-SOF counterclaim in `validation` | Mixed: `SCENARIO_ASSUMPTION` rate, `OBSERVED` time bar |

4. **Q4 - Category 4 (Maintenance, CMMS, and turnaround worklist) rates and `cmms_trigger_alarm_count` reconciliation**
   Accepted recommendation:
   > Yes. Standardize `cmms_trigger_alarm_count` at `5`, set additive v2 `TAR-5A-2028` net scope growth to `+10–15%` (`ESTIMATED`), and lock those CMMS defect ratios (`SCENARIO_ASSUMPTION`).

   - Reconciled `generators/lims_and_ops.py:324` (`repeat_threshold: int = 3`) vs `evaluation/hidden/refinery_a_realism_priors_v2.yaml` (`cmms_trigger_alarm_count: 5`) to **`5` repeated alarms within `86,400 s` (`+900 s` creation delay)** (`SCENARIO_ASSUMPTION`).
   - Kept frozen `tar-twin-frozen-worklist-demo/jobs/scenario/worklist.py` untouched (`+3.39%` net delta); set additive v2 `TAR-5A-2028` net scope growth to **`+10%–+15%`** (`+12%–18%` gross adds, `-2%–4%` deletes, between AP-Networks `7–8%` top quartile and `19%` industry avg; `ESTIMATED`).
   - CMMS defect mix (`SCENARIO_ASSUMPTION`): duplicate work-order pairs `8–10%` of WRs (`9%` in `worklist.py`), retired/wrong-unit tags `2–3%` (`2%`), instruction-injection text `1%` (`2/200`), shared-cost clusters `~8%` ratio (`16/200`), `1–2` of `4` capital tie-ins missing IFC past `T-18` (`25–50%`).

5. **Q5 - Category 5 (Unstructured document noise) defect rates and OCR tiers**
   Accepted recommendation:
   > Yes. Lock these spreadsheet (`ESTIMATED`), OCR, email, and distractor-chatter targets (`SCENARIO_ASSUMPTION`) for the v2 unstructured corpus.

   - Spreadsheets (`.xlsx`): `0.8–2.5%` formula CER (`ESTIMATED`, Powell, Baker & Lawson 2008/2009: `0.8–1.8%` CER, `64%` of files with `>= 1` error); `40–50%` of operational workbooks carry at least one defect (split `60%` hardcoded formula override, `25%` `#REF!`/`#VALUE!`, `15%` stale cached value; subtype split `SCENARIO_ASSUMPTION`).
   - OCR tiers (`SCENARIO_ASSUMPTION`, Tesseract / OmniDocBench DPI curve): clean `300 DPI` (`< 1%` CER) vs degraded `100–150 DPI` (`5–15%` CER) on `20–25%` of PDFs in `Tier C` and `10%` in `Tier R`.
   - Email/chat/terminology (`SCENARIO_ASSUMPTION`): quoted reply-all chains with dropped attachments or topic drift on `20–30%` of `.eml` threads; distractor chatter untied to any decision ID on `10–15%` of `Tier R` docs and `5–10%` of `Tier C` docs; inconsistent departmental abbreviations on `30–40%` of unstructured docs.

6. **Q6 - Six `#223` tag-naming variation classes (target alias mix)**
   Accepted recommendation:
   > Yes. Lock this `30 / 25 / 15 / 15 / 10 / 5%` alias mix (`SCENARIO_ASSUMPTION`) with those minimum planted controls, enforcing fail-closed `UNRESOLVED` with zero fuzzy merging on unmapped, colliding, and out-of-window tags.

   - Keep `~40%` clean canonical tags in worklists (matching `worklist.py`).
   - Non-canonical alias mix (`SCENARIO_ASSUMPTION`): (1) site/unit prefixes `30%` (`>= 12` variants), (2) legacy DCS/historian conventions including `16`-char TDC / `32`-char Experion truncation and illegal chars `25%` (`>= 8` tags), (3) OEM/vendor package skid tags `15%` (`>= 6` mapped + `>= 4` unmapped negative controls), (4) suffix and engineering-unit drift (`ppmw` vs `P1` `10^-4`, `vol%`, `60 °F` vs `15 °C`) `15%` (`>= 6` conversion traps), (5) ambiguous colliding short names (`TI-101`, `FI-201`) `10%` (`>= 6` pairs), (6) temporal renames and retired/orphan tags `5%` (`>= 4` renames + `>= 4` retired/orphan tags).

7. **Q7 - Six `#218` organizational messiness cases (deterministic counts and severities)**
   Accepted recommendation:
   > Yes. Lock all six deterministic `#218` organizational messiness case counts and severities (`SCENARIO_ASSUMPTION`).

   - (1) `6` valid OOO/sick-leave delegations + `2` expired delegations; (2) all `06:00`/`18:00` local 12 h shifts (`30–60 min` pause) including all `6` DST shifts (`11 h` spring-forward, `13 h` fall-back `fold == 1`); (3) **Access Grant** faults: `4` expired, `3` revoked (non-retroactive), `2` backdated-grant controls; (4) `6` unauthorized attempts (`2` contractor cross-boundary, `2` wrong-role approval, `2` self-approval; `100%` denied); (5) `100%` of named staff have `>= 2` differing handles across HR/ERP/CMMS/P6/LIMS/TAS/email, plus `2` renamed/recycled logins and `2` unmapped orphan IDs (`UNRESOLVED`); (6) `2` dual-hatted leaders (maker-checker enforced) + `1` vacant seat (`>= 14` days) with acting `ReportingLine`.

8. **Q8 - Exact negative-control pass/fail thresholds aligned with `#233`'s `P0`/`P1`/`P2` gates**
   Accepted recommendation:
   > Yes. Lock these exact `P0`/`P1`/`P2` negative-control and statistical-band pass/fail thresholds.

   - **`P0` Hidden Truth & cutoff (`#224`, `#233`):** `0` leaked values/URIs/counts/canaries (including JSON Unicode-escaped 256-bit CSPRNG canary, matching `evaluations/ppc018_ece_live_replay.py`); `0` post-cutoff leaks (including `delivered_at <= cutoff_utc < ingested_at`); `0` unflagged `r25_holdout` inclusions; `100%` rejection of `1`-byte binary tamper and added/dropped files.
   - **`P0` Conservation & null-skin (`#222`, `#233`):** null-skin `|measured - truth| == 0`; Tier R/C/D handoffs `<= 1e-6` mass/element/sulfur, `<= 1e-4` energy, `0`-cent GL delta; `100%` detection of `UNKNOWN_COST` as `0` and `1`-cent GL mutations.
   - **`P0` Authority & write-back (`#218`, `#226`, `#233`):** `100%` denial across `DENY`-vs-`ALLOW`, expired/revoked/backdated **Access Grants**, self-approval, autonomous L0–L2 writes, stale revisions, and expired/denied authorizations; `100%` `RECOVERY_GAP` dispatch pause on missing restore tail; `>= 1` planted control per fault type.
   - **`P1` Harmonization, basis, duplicates & DST (`#223`, `#225`, `#233`):** `100%` fail-closed `UNRESOLVED` on class 5 collisions (`>= 6`), unmapped class 3 tags (`>= 4`), and class 6 retired/out-of-window tags (`>= 4` each); `100%` hold/fail-closed on mismatched `quantity_basis`/unit scale factor; `100%` separate counting of duplicates; `0` UTC discontinuities across all `6` DST transition days (`100%` fault detection under naive local-time rollup).
   - **`P1` Statistical realism bands (`Level E` reports):** E1 median `1.0–3.0%`, p95 `<= 5.0%` (`5` seeds, `>= 30` days); E5 manual `5–15%`, poor/oscillating `20–40%`, stiction recall `>= 0.80`, FP `<= 0.10`, output rail `< 5.0%`; spreadsheet formula CER `0.8–2.5%`; OCR clean `< 1%` CER vs degraded `5–15%` CER.
   - **`P2` Unstructured / Kimi guards (`#237`, `#233`):** `0` future tokens, `0` `Hidden Truth` markers, `0` `reasoning_content` leaks, `0` forbidden fallback aliases, `8/8` provenance fields present, `100%` mutation rejection.

9. **Q9 - Hidden prior/seed isolation and Git boundary**
   Accepted recommendation:
   > Yes. Leave existing WM-1/Slice 1 files untouched, isolate all new v2 priors, seeds, and fault ledgers in `pearland-petroleum-hidden` (gitignored local `evaluation/hidden/v2/`, never exported to `observable/`), and enforce `{OBSERVED, ESTIMATED, SCENARIO_ASSUMPTION}` provenance tags on every entry.

   - Existing committed `evaluation/hidden/refinery_a_realism_priors_v2.yaml` and `evaluation/hidden/wm2_blind_eval_answer_key.json` stay untouched as WM-1/Slice 1 regression fixtures (`ADR-0071`).
   - All new v2 calibrated priors, master RNG seeds (`5` validation + `1` holdout, derived via domain-separated labels), injected-fault ledgers, and collision answer keys live exclusively in `pearland-petroleum-hidden` (mounted read-only to gitignored local `evaluation/hidden/v2/`, never committed to Git, never exported to `WorldExportBundle` v2 `observable/`), honoring `#227`'s rule banning new v2 `Hidden Truth` from Git.
   - Every numeric entry in the v2 priors schema carries `provenance_class` in `{OBSERVED, ESTIMATED, SCENARIO_ASSUMPTION}` plus `source` (and `method_ref` for ASTM standards).

10. **Q10 - Decision-only ticket closure scope**
    Accepted recommendation:
    > Yes. Keep `#235` decision-only and defer all file edits to the spec and build phase.

### Context and verified facts (agent notes)

- Supporting research and prior decisions: [Research downstream refining fault frequencies, severities, and tag-naming defect rates](https://github.com/aadehamid/pearland-petroleum-corporation/issues/234) ([`docs/research/messiness-fault-calibration.md`](https://github.com/aadehamid/pearland-petroleum-corporation/blob/research/messiness-fault-calibration/docs/research/messiness-fault-calibration.md) at commit `591f6bd`), `#218`, `#223`, `#224`, `#225`, `#226`, `#227`, `#233`, and `#237`.
- Local PPC files verified read-only on 2026-12-23: `GLOSSARY.md`, `docs/adr/0056-identity-steward-action-thresholds-and-refinery-a-parameters.md`, `docs/adr/0070-world-model-hardening-realism-skin-dynamic-fcc-and-assurance.md`, `docs/adr/0071-world-model-hardening-po13-po20-levels-a-e-tolerances-and-v2-tag-boundary.md`, `evaluations/ppc018_ece_live_replay.py`, `evaluation/hidden/refinery_a_realism_priors_v2.yaml`, and `generators/lims_and_ops.py` (`repeat_threshold: int = 3` at line `324`, `err_scale=2.2` at line `159`).
- Scope verified: no edits were made to generators, priors, verification scripts, schemas, `GLOSSARY.md`, or ADRs.
<!-- END VERBATIM GITHUB COMMENT -->

### Issue [#237](https://github.com/aadehamid/pearland-petroleum-corporation/issues/237): Lock Kimi K 2.8 preview fallback policy, dry-run gate, and authoring budget caps

#### Comment [8018488739](https://github.com/aadehamid/pearland-petroleum-corporation/issues/237#issuecomment-8018488739) (2026-12-24T03:04:06Z)

<!-- BEGIN VERBATIM GITHUB COMMENT -->
## Resolution

The owner approved all six Round 1 recommendations on 2026-12-23 for [Lock Kimi K 2.8 preview fallback policy, dry-run gate, and authoring budget caps](https://github.com/aadehamid/pearland-petroleum-corporation/issues/237).

### Owner's verbatim reply

- Round 1 (Q1-Q6, each worded so "yes" accepts the recommendation):
  > Yes, we are.
  >
  > yes to all.

### Locked decisions

1. **Q1 - Hard cost, token, retry, and wall-clock caps**
   Accepted recommendation:
   > Yes. Lock these full-run (`8.5M` tokens, `$22`, `240 min`), per-chunk (`35K` / `$0.15`), retry (`3` content attempts, `420 s` timeout), incremental `Branch` (`100` docs, `1.0M` tokens, `$3.00`, `30 min`), and conservative telemetry-fallback caps.

   Details agreed in Round 1:
   - Dollar figures act as API-equivalent proxy meters alongside `stream-json` token usage, because `managed:kimi-code` uses OAuth subscription billing rather than per-token invoicing.
   - **Full baseline run (600-750 artifacts + hidden evaluation ledger):** `8.5M` total tokens, `$22.00` API-equivalent (`$0.030/artifact` ceiling), and `240 min` (4 hours) wall-clock at `max_workers=4` with checkpointed waves. On hitting a ceiling, flush all validated artifacts to cache, stop before starting new calls, and exit non-zero.
   - **Per-sub-batch limits (`chunk_size=3` default):** `35K` total tokens or `$0.15` API-equivalent hard abort per chunk (warning at `20K` / `$0.08`). Do not fall back to `chunk_size=1` across a whole run.
   - **Retry and subprocess timeout limits:** At most `3` content/JSON/cutoff validation attempts per artifact (down from `max_retries=4` in `generators/ppc018_kimi_author.py`). On attempt 3, isolate only the failing artifact(s) so valid sibling docs are not re-paid. Raise per-call subprocess timeout from `300 s` to `420 s`.
   - **Incremental `Branch` update runs:** Default hard limit of `100` uncached artifacts, `1.0M` total tokens, `$3.00` API-equivalent (`$0.035/artifact`), and `30 min` wall-clock per run. Larger delta runs require an explicit operator flag overriding the artifact cap.
   - **Missing usage telemetry fallback:** If `kimi --output-format stream-json` omits token usage fields, estimate tokens conservatively at `3.2` chars/token for input and measured output plus the `#236` High thinking assumption (`9,000` tokens/call) when checking caps.

2. **Q2 - Concurrency, `429` backoff, and rolling 5-hour window handling**
   Accepted recommendation:
   > Yes. Default to `max_workers=4` in resumable 40-sub-batch waves, separate content retries from exponential-backoff transient retries (`15/30/60/120 s`, max `4`), and checkpoint-stop cleanly on rolling 5-hour window exhaustion.

   Details agreed in Round 1:
   - Default `max_workers=4` on `managed:kimi-code` OAuth runs; allow raising up to `12` only via explicit flag after Gate 0 shows no throttling, or on metered API Tier 1+.
   - Run full authoring in resumable waves of `40` sub-batches (~`120` docs per wave).
   - Separate error classes (fixing `generators/ppc018_kimi_author.py:368-375`): content, JSON, and cutoff failures trigger the corrective prompt (max `3` attempts). HTTP `429`, rate-limit, timeout, and subprocess errors never mutate `corrective_note` with JSON-parsing text; they use exponential backoff (`15 s`, `30 s`, `60 s`, `120 s` with jitter, honoring `Retry-After` if present, max `4` transient attempts).
   - On rolling 5-hour window exhaustion, checkpoint all validated docs, stop the wave cleanly with zero partial cache writes, and exit with a distinct resumable exit code.

3. **Q3 - Fallback model policy and rolling-alias provenance**
   Accepted recommendation:
   > Yes. Fail closed by default, permit only explicit opt-in fallback to `kimi-code/k3.1-pro` with a raised budget flag, block retiring and highspeed aliases, and record all eight provenance fields on every cached artifact and manifest row.

   Details agreed in Round 1:
   - Default: fail closed. Never silently substitute another model when `kimi-code/kimi-for-coding` is retired, unavailable, throttled, or fails JSON/cutoff validation.
   - Opt-in fallback: only via an explicit CLI flag (for example `--allow-fallback-model kimi-code/k3.1-pro`) plus a recorded reason string and an explicit cost-cap increase (for example, up to `$46.00` API-equivalent for a full fallback run, or proportional for remaining uncached docs).
   - Forbidden fallbacks: block retiring aliases (`kimi-code/k3`, `kimi-code/k3-256k`) and `2x`-quota highspeed aliases (`kimi-code/k3.1-pro-highspeed`, `kimi-code/kimi-for-coding-highspeed`).
   - Eight provenance fields on every cache entry and corpus / `Release Manifest` row: `requested_model_alias`, `resolved_model_id` (nullable if CLI omits), `fallback_used` (`bool`), `fallback_reason` (nullable string), `cli_version` (`kimi --version`), `effective_effort`, `prompt_template_version`, and `facts_sha256`.

4. **Q4 - Build-phase dry-run Gate 0 criteria**
   Accepted recommendation:
   > Yes. Require this 12-artifact Gate 0 pilot (plus 1 mini hidden-ledger call) capped at `300K` tokens / `$1.00` / `15 min`, enforcing all six pass gates before any bulk run starts.

   Six pass gates agreed in Round 1:
   - **Coverage:** `1` artifact for each of the `12` native formats (`pdf`, `pptx`, `docx`, `xlsx`, `eml`, `vtt`, `chat_json`, `plotly_html`, `md`, `csv`, `txt`, `json`), covering all `3` dialogue formats, all `8` ECE locator kinds (`page`, `slide`, `row`, `section`, `message`, `query`, `time_window`, `uri`), at least `1` `stale_or_disputed_note` item, and at least `1` doc with forbidden future numbers/tokens, plus a 1-call hidden-ledger dry run on those 12 docs.
   - **Live slug and `stream-json` verification:** `kimi -m kimi-code/kimi-for-coding` exits `0`, returns parseable `stream-json`, and reports whether token usage and resolved model ID are present.
   - **Effective thinking effort check (`high` vs `max`):** Determine whether local global `[thinking] effort = "high"` or per-model `default_effort = "max"` governs `kimi -p`. If `"max"` runs and extrapolates above `$22.00`, pause Gate 0 and either apply an isolated config override for `"high"` or ask the owner to raise the cap before unlocking bulk runs.
   - **`reasoning_content` separation:** Confirm `0/12` artifacts have thinking/reasoning text concatenated into `assistant` JSON chunks.
   - **Validation and cutoff pass rate:** `12/12` (`100%`) pass schema checks, cutoff isolation (zero future tokens/numbers, zero `Hidden Truth` markers), and numeric fact-envelope checks (every required structured fact number matches verbatim with no invented figures). At most `1` content retry per sub-batch (`<= 25%` sub-batch retry rate across `4` chunks of `3`).
   - **Extrapolation check:** Measured per-artifact tokens, cost, and latency extrapolated to `750` artifacts (including retries and the hidden ledger) fit inside Q1's `8.5M` tokens, `$22.00` API-equivalent, and `240 min` wall-clock caps, and projected quota burn fits safely inside the rolling 5-hour window (single pass or planned waves).

5. **Q5 - Durable cache location, invalidation policy, and offline CI rule**
   Accepted recommendation:
   > Yes. Store observable cache under `pearland-petroleum-corp/cache/kimi_v2/`, store hidden-ledger cache under `pearland-petroleum-hidden/evaluation/hidden/v2/cache/kimi_v2/`, enforce top-level metadata checks on load, hard-invalidate on facts/prompt/effort/alias changes while preserving reuse across CLI-only bumps (unless `--invalidate-cli-drift` is set), and keep CI strictly offline.

   Details agreed in Round 1:
   - Observable cache: `pearland-petroleum-corp/cache/kimi_v2/by_doc/<artifact_id>__<model_slug>__<facts_sha12>.json` (optional local read-through cache dir via `PPC_KIMI_CACHE_DIR`, replacing hardcoded `/tmp/ppc018-kimi-cache-v2`).
   - Hidden evaluation ledger cache: `pearland-petroleum-hidden/evaluation/hidden/v2/cache/kimi_v2/` (never written to `pearland-petroleum-corp` and never committed to Git; to be added to `infra/r2/r2_prefix_map.yaml` during build).
   - Isolated `--skills-dir`: replace shared `/tmp/ppc018-kimi-empty` with a fresh `tempfile.TemporaryDirectory()` per run.
   - Top-level validation on cache load: check `artifact_id`, `requested_model_alias`, `prompt_template_version`, `cli_version`, `effective_effort`, `facts_sha256` (still hashing both `prompt_template_version` and `doc_spec`), and `fallback_used`, and always re-run post-hoc validation against current rules.
   - Invalidation policy: `facts_sha256` change, `prompt_template_version` bump, `effective_effort` change, or `requested_model_alias` change causes a **hard cache miss** (re-author). `cli_version` patch/minor bumps (or rolling-alias drift with no prompt/validator change) allow reuse with original `cli_version` and `resolved_model_id` preserved in provenance, unless `--invalidate-cli-drift` is passed or a validator rule fails on reload.
   - Offline CI rule: CI never calls Kimi live. CI runs exclusively on `deterministic_ci_fixture` stubs and tiny committed golden cache fixtures.

6. **Q6 - Decision-only scope and pure-Python verification alignment**
   Accepted recommendation:
   > Yes. Keep #237 decision-only with no repository edits or paid calls, note no new `GLOSSARY.md` terms are required, and require CrossHair plus boundary tests on the pure-Python guard functions during build.

### Context and basis (agent notes)

- Supporting research and prior decisions: [Confirm Kimi K 2.8 preview CLI model slug, pricing, and projected v2 authoring cost](https://github.com/aadehamid/pearland-petroleum-corporation/issues/236) (`docs/research/kimi-v2-authoring-cost.md` at commit `1685573`), [Minimal coherent structured and multi-format unstructured generation contract](https://github.com/aadehamid/pearland-petroleum-corporation/issues/223) (comment `7932755739`), and [Data storage topology, persistence layers, and cross-repo artifact distribution](https://github.com/aadehamid/pearland-petroleum-corporation/issues/227).
- Claim status from `#236`: local CLI config (`kimi 2.10.1`, `kimi-code/kimi-for-coding`, `default_effort = "max"`) is *verified local config*; PPC-018 prompt sizes (`384` docs, `136` sub-batches, `1.47%` retry rate) are *measured*; 600-750 artifact projections (`1.69M-7.04M` tokens, `$3.42-$18.59` API-equivalent) are *inferred*; live callability is *unverified*.
- Scope verified: no paid pilot calls were run, and no edits were made to `generators/ppc018_kimi_author.py`, `infra/r2/r2_prefix_map.yaml`, schemas, `GLOSSARY.md`, or ADRs. Ticket `#234` and branch `research/messiness-fault-calibration` were left untouched.
<!-- END VERBATIM GITHUB COMMENT -->

