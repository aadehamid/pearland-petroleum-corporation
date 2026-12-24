---
status: Decided
date: 2026-12-23
extends: ADR-0043, ADR-0054
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-23-world-model-v2-wayfinder-213.md
---

# ADR-0092. World Model v2 canonical calendar, DST rules, and scenario co-location

## Context

Earlier PPC scenarios ran on disconnected timelines and isolated delivery rehearsals. `CUST-07` at `TERM-03` lacked a physical ULSD line in the frozen v1 design basis, and `j29_customer_delivery.py` sat outside the monthly tank ledger and `LOT-44` lineage. Wayfinder ticket [#217](https://github.com/aadehamid/pearland-petroleum-corporation/issues/217) resolved these gaps for PPC World Model v2 without altering frozen v1 artifacts.

## Decision

Summarizes the decisions whose accepted options and owner replies are saved verbatim in [answers/2026-12-23-world-model-v2-wayfinder-213.md](answers/2026-12-23-world-model-v2-wayfinder-213.md) (from [#217](https://github.com/aadehamid/pearland-petroleum-corporation/issues/217), all ten recommendations accepted on 2026-12-21):

- Run one continuous 36-month Canonical World timeline from `2025-07-01T05:00:00Z` (Chicago midnight opening stock) through `2028-06-30`. `TAR-5A-2025` is pre-opening prior-campaign history. The primary "now" checkpoint is `2028-04-01T05:00:00Z` (Unit 5A `T-0`), with the active live-forward window covering `2028-04-01` through `2028-06-30`.
- Add direct ULSD spur `LINE-ULSD-DISP-T3` (`TK-301` to `TERM-03`, parallel to `LINE-ULSD-DISP`) in an additive v2 design basis so `CUST-07` shares `TK-301`'s **Control Volume** without coupling to `TERM-01` rack or marine dispatch.
- Co-locate `SCN-A` (`K-201` derate), `SCN-B` (`LOT-44` hold), and v2's `CUST-07` split diesel delivery (`$6.50/bbl` penalty) across `2026-06-14` through `2026-06-17`. Keep Backcasting `SO-704-1` in `2026-09` for the same `CUST-07` account. Place consecutive blends across the spring RVP tightening boundary (`2026-03-30` to `2026-04-02`, `8.4` to `7.8` psi) plus a `2026-06` ULSD control tied to `LOT-44`.
- Keep Hurricane Harvey (`scn-c-harvey-2017`) on real `2017-08-24` to `2017-08-31` NOAA/EIA dates as a separate historical weather-stress `Branch` excluded from the `2025-07` onward close chain.
- Store and order timestamps internally in strict UTC `Z` microseconds. Project `America/Chicago` with explicit numeric offsets (`-05:00` or `-06:00`, allowing `fold == 1`). Use `00:00 America/Chicago` business-day cutoffs (`23 h` spring-forward days on `2026-03-08`, `2027-03-14`, `2028-03-12`; `25 h` fall-back days on `2025-11-02`, `2026-11-01`, `2027-11-07`), two `12 h` shifts (`06:00` and `18:00`, giving `11 h` and `13 h` night shifts on DST days), hard monthly `close_at_utc` cutoffs (late invoices post as prior-period adjustments or versioned reopened closes), and linked `TAR-5A-2025`/`TAR-5A-2028` carryovers.

## Consequences

- `ADR-0043` and `ADR-0054` are extended additively. Frozen `fixtures/golden/refinery_a_design_basis.yaml`, `ADR-0069`, the 384-document `PPC-018` catalog, and `evaluations/j29_customer_delivery.py` remain unchanged as regression fixtures.
- Implementation work is scoped in specification [#257](https://github.com/aadehamid/pearland-petroleum-corporation/issues/257). This decision record changes no simulator code or fixtures.
