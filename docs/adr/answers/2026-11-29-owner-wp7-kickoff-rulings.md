# Owner Rulings: WP-7 Kickoff Decisions (D-12 through D-17) and Overnight Execution Scope (2026-11-29)

- **Authority:** Owner (Hamid Adesokan)
- **Channel:** Interactive Lavish review board (`personal-agent-skills/.lavish/ppc-wp7-kickoff-plan-review.html`, stored in the sibling home repository) and follow-up `/goal` chat instruction
- **Date:** `2026-11-29`
- **Repository baseline at review:** `aadehamid/pearland-petroleum-corporation` on `main @ f2fdfde` (`PRIVATE`), PRs `#78` through `#81` merged.
- **Note on formatting:** HTML tags from the Lavish board were stripped to plain text below while keeping every word, number, and code identifier intact.

## Questions, options, and recommendations presented on the Lavish review board

### D-12: WP-7 kickoff timing and which sub-tracks open now (timing only)

- **Current hold:** `ADR-0064`, `ADR-0067`, `ADR-0068` Cond. 13, and `ADR-0069` hold `WP-7` until `ds-business-process/1.0` lands.
- **Key tradeoff:** `WP-7B` (Scenario C Hurricane + blind ECE eval) can run locally right now at `$0` extra cloud cost, capped at `QUALIFIED_PROVISIONAL` until upstream releases arrive.
- **Option A (Recommended, selected):** Option A: Phased kickoff, open WP-7B only now (keep WP-7C held until WP-7B finishes, WP-7A waiting on upstream releases). Amend ADR-0068 Cond. 13 (keeping ADR-0069 byte-identical) to open WP-7B locally now; keep WP-7C held until WP-7B finishes and WP-7A waiting on upstream releases. Benefit: builds Scenario C and closes Cond. 11 & 12 immediately with $0 extra cloud spend. Ceiling: stays QUALIFIED_PROVISIONAL until WP-7A.
- **Option B:** Option B: Keep all of WP-7 held until upstream releases publish. Leave every WP-7 sub-track held untouched until ds-business-process/1.0, ICE, ECE, and EDI (per D-17) publish approved releases. Benefit: preserves original hold condition verbatim. Cost: delays Scenario C and blind agent evaluation until external repos release.
- **Option C:** Option C: Open both WP-7B and WP-7C now (using footprint selected in D-13). Release Cond. 13 for both WP-7B and WP-7C immediately (using the footprint and hosting chosen in D-13), adopting WP-7A when upstream releases land. Benefit: fastest path to Langfuse v3 and BI scorecards. Cost: higher parallel scope and memory/hosting overhead.

### D-13: Staged application footprint and hosting topology when WP-7C runs

- **RAM reality (`DERIVED`):** Slice 1 core (`8.4-9.9 GB`) + all 6 staged apps (`11.6-15.7 GB`) = `20.0-25.6 GB` active RAM.
- **Known cloud pricing (`ADR-0062`):** `exe.dev` Personal plan: `4 GB` (`$15/mo`, active), `8 GB` (`$35/mo`), `16 GB` (`$75/mo` ceiling).
- **Option A (Recommended, selected):** Option A: Local Compose opt-in profiles, lean staged subset ($0 extra cloud spend). Keep default infra/docker-compose.yml <= 8,192 MiB. Add opt-in profiles for Grafana OSS, Superset (UC-4 BI), and ClickHouse Langfuse v3. Defer Twenty CRM, ERPNext, and OpenMetadata. Cost: $0 extra cloud. Host RAM: >= 16 GB for Langfuse v3 alone beside Slice 1; run one profile at a time or use >= 24 GB for all three together.
- **Option B:** Option B: Expanded cloud hosting for all six staged apps. Stand up all six staged apps (Twenty, ERPNext, OpenMetadata, Superset, Grafana, Langfuse v3) on either exe.dev 16 GB ($75/mo) with mutually exclusive profiles, or a 24-32 GB cloud host for concurrent operation. Cost: $75/mo (profiled 16 GB) or higher for 24-32 GB VPS (pricing verified before provisioning).
- **Option C:** Option C: Retire staged apps for R6 and keep lean Slice 1 stack. Keep FastAPI + React + Relate WASM + hourly R2 OTel JSON through R6, and amend ADR-0047 and ADR-0055 to drop all six staged apps from WP-7. Cost: $0 extra cloud and lowest maintenance. Tradeoff: no Langfuse v3 UI, Superset scorecards, or staged O2C apps.

### D-14: Pinned OBSERVED NOAA/NHC hurricane vintage for Scenario C

- **SCENARIO-001 §4 rule:** Public NOAA advisories and EIA market series are pinned `OBSERVED` vintages; Refinery A unit and commercial impacts remain `SYNTHETIC` / `ESTIMATED`.
- **Physical hazard note:** `PyMC` loss model includes rainfall-flooding exposure alongside wind intensity and storm-surge probabilities.
- **Option A (Recommended, selected):** Option A: Hurricane Harvey (August 2017, middle Texas coast landfall + Houston-Pearland rainfall flooding). Pin Hurricane Harvey (August 2017; landfall near Rockport, extreme rainfall flooding across Houston-Pearland) plus EIA Gulf Coast refinery utilization series. Best geographical fit for Pearland Petroleum Corporation with multi-day rainfall-flooding curtailment dynamics.
- **Option B:** Option B: Hurricane Laura (August 2020, Sabine-Neches / Lake Charles corridor). Pin Hurricane Laura (August 2020), a rapidly intensifying Category 4 Gulf Coast landfall testing tight 48-hour wind and surge shutdown/restart schedules. Strong wind/surge stress test; centered east of Houston in Sabine-Neches / Lake Charles.
- **Option C:** Option C: Defer NOAA vintage selection until PR-7.1. Keep the specific NOAA hurricane vintage unpinned until PR-7.1 begins. Requires one small extra decision right before PR-7.1 starts.

### D-15: Optional Kafka + Debezium CDC IT transport swap (ADR-015, ADR-016)

- **Current IT baseline:** NATS JetStream + transactional outboxes + atomic Postgres staging pass Slice 1 crash drills and Quint CI (`PO-03` remains `planned` in `PPC-REVIEW-004`).
- **Swap cost:** KRaft Kafka + JVM Debezium Connect adds `ESTIMATED 1.5-2.5 GB` RAM and extra ops maintenance.
- **Option A (Recommended, selected):** Option A: Keep NATS JetStream + transactional outboxes through R6 (skip Kafka/Debezium swap). Retain NATS JetStream + transactional outboxes through R6 and keep Kafka/Debezium deferred. Saves 1.5-2.5 GB RAM and keeps one tested IT transport path.
- **Option B:** Option B: Run bounded Kafka + Debezium benchmark profile in WP-7C. Add an opt-in WP-7C benchmark profile comparing Kafka + Debezium CDC against NATS JetStream on Scenario C. Adds 1 extra PR and 1.5-2.5 GB RAM when active.

### D-16: Coupling between WP-7 (R6) and WM-3 human E7 blind panel (D-09)

- **D-09 ruling (`ADR-0076`):** `WM-3` stays `MODEL_VERIFIED_AWAITING_FORMAL_E7_PANEL` until a private non-public historian archive and `>= 3`-reviewer human blind panel run.
- **Decision point:** Whether `R6` closure in `WP-7D` can complete independently on the promoted Slice 1 + `WM-2` baseline or must wait for `WM-3` promotion.
- **Option A (Recommended, selected):** Option A: Keep WP-7 (R6) and WM-3 human E7 panel independent. Run WP-7 and R6 on the promoted Slice 1 + WM-2 baseline while WM-3 promotion waits independently on your private historian archive and human E7 panel. Prevents scheduling bottlenecks in human reviewer recruitment from blocking enterprise R6 qualification.
- **Option B:** Option B: Gate R6 closure on WM-3 human E7 promotion. Hold R6 closure until the WM-3 human E7 blind panel also completes and promotes WM-3. Guarantees R6 ships with promoted WM-3 slow-aging physics; delays R6 until human panel completes.

### D-17: EDI GAP-005 scope for R6 QUALIFIED gate (ADR-0042, edi.adapter.json)

- **Schema vs adapter tension:** `world_export_bundle.schema.json` requires all 4 adapters (including `EDI`) to be `APPROVED_UPSTREAM_RELEASE` for `QUALIFIED`, while `edi.adapter.json` and `ADR-0042` currently list full flat-drawing PDF/CAD extraction (`GAP-005`) as pending.
- **Structured DEXPI status:** `EDI`'s structured DEXPI schema (`schemas/canonical-world.schema.json`) already passes JSON Schema validation in `WP-8B`.
- **Option A (Recommended, selected):** Option A: Narrow EDI R6 gate to tagged structured-DEXPI release and defer GAP-005 beyond R6. Amend ADR-0042 and update edi.adapter.json pending_upstream_dependencies so EDI reaches APPROVED_UPSTREAM_RELEASE (qualification_cap: "QUALIFIED") on a tagged structured-DEXPI release; keep flat-drawing PDF/CAD extraction (GAP-005) deferred beyond R6. Aligns with PPC-PLAN-001 §3, VERIFY-001 §3, and ARCH-000 GAP-005 deferral.
- **Option B:** Option B: Keep EDI GAP-005 flat-drawing extraction inside R6 QUALIFIED gate. Require the full EDI flat-drawing PDF/CAD extraction pipeline release before edi.adapter.json moves to APPROVED_UPSTREAM_RELEASE and before R6 can emit QUALIFIED. Keeps ADR-0042 untouched; holds full R6 QUALIFIED until EDI ships full PDF/CAD extraction.

## Verbatim Lavish tracked-batch submission (2026-11-29)

> Owner WP-7 kickoff rulings (6 of 6 items). Account for every submitted ID explicitly:
> D-12: Option A: Phased kickoff, open WP-7B only now (keep WP-7C held until WP-7B finishes, WP-7A waiting on upstream releases)
> D-13: Option A: Local Compose opt-in profiles, lean staged subset ($0 extra cloud spend)
> D-14: Option A: Hurricane Harvey (August 2017, middle Texas coast landfall + Houston-Pearland rainfall flooding)
> D-15: Option A: Keep NATS JetStream + transactional outboxes through R6 (skip Kafka/Debezium swap)
> D-16: Option A: Keep WP-7 (R6) and WM-3 human E7 panel independent
> D-17: Option A: Narrow EDI R6 gate to tagged structured-DEXPI release and defer GAP-005 beyond R6

Freeform message in same submission:

> anything else?

## Verbatim owner execution instruction (chat, 2026-11-29)

> /goal Execute my approved WP-7 kickoff rulings D-12 through D-17 (all Option A, recorded in Relate memory and .lavish/ppc-wp7-kickoff-plan-review.html) plus the
>     PPC-only overnight items in /Users/hamidadesokan/Dropbox/1_PROJECTS/pearland-petroleum-corporation (aadehamid/pearland-petroleum-corporation, main at f2fdfde). Do
>     not modify any sibling repo (EPM, ICE, ECE, EDI).
>
>     1. PR-7.0 (ADR-0077): Record verbatim D-12..D-17 rulings in docs/adr/answers/ and ADR-0077, keep ADR-0069 byte-identical, and amend ADR-0068 Condition 13, ADR-0064,
>     ADR-0067, and ADR-0042 (D-17) to open WP-7B (and pre-authorize rolling straight into PR-7.4 once PR-7.3 merges green).
>     2. PR-7.1: Ingest public Hurricane Harvey (Aug 2017) NOAA/NHC advisories and EIA PADD 3 refinery utilization data as pinned OBSERVED vintages to
>     pearland-petroleum-corp R2, commit secret-free metadata, and freeze the SCN-C manifest + external oracle.
>     3. PR-7.2: Build the pinned-seed PyMC rainfall/wind/surge loss model, Scenario C vertical slice (UC-5 + UC-4 workspace API and apps/web mode-swing UI with
>     Vitest/tsc passing), and close ADR-0068 Condition 12 across Scenario C cutoffs via world_export_bundle_v2.py.
>     4. PR-7.3: Build the blind ECE agent evaluation harness (PPC-016) reusing world_export_bundle_v2.py salted keys in pearland-petroleum-hidden and value-based leak
>     scanning across recorded and live OpenRouter runs, formally closing ADR-0068 Condition 11.
>     5. PR-7.4 (WP-7C per D-13 Option A, after PR-7.3 merges): Add opt-in local Docker Compose profiles for Grafana OSS, Apache Superset (UC-4 scorecards), and
>     ClickHouse Langfuse v3 with OTLP trace-redaction verification, keeping the default Slice 1 Compose profile <= 8,192 MiB.
>     6. PPC hardening and R6 prep: Fix the 5 small PR #80 Equinor ingest nits, build the fail-closed evaluations/r6_qualification.py harness (6 VERIFY-001 families,
>     mechanically capped at QUALIFIED_PROVISIONAL until WP-7A), and compile a digest-verified audit of PO-01..PO-11 and PO-12b (for my morning sign-off in Lavish; do not
>     self-promote).
>     7. Morning handoff via Lavish: Present (a) a morning review board covering WP-7B/WP-7C results and PO-01..PO-12b sign-off, and (b) an interactive WM-3 blind Turing
>     test board mixing unlabeled real-plant CEP-FCC-Benchmark episodes with WM-3 synthetic episodes (answer key kept hidden in pearland-petroleum-hidden) so I can score
>     them blind in the morning.
>
>     Hard boundaries: way-of-working full path on every PR (scripts/check.sh, Claude Fable 5.2 independent pre-push review, path-ledger.py, merge-on-verdict.sh), keep
>     ADR-0069, refinery_a_ot_tags.yaml, world_export_bundle_v1.py, and historical R4/R5 closure files byte-identical, keep WM-3 at
>     MODEL_VERIFIED_AWAITING_FORMAL_E7_PANEL until I complete the blind Turing test and approve an ADR, update Relate memory and verify scripts/memory.sh check +
>     scripts/check.sh on main, and ALWAYS restore aadehamid/pearland-petroleum-corporation to PRIVATE (isPrivate: true) before finishing.
