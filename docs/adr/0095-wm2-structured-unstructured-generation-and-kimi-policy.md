---
status: Decided
date: 2026-12-23
extends: ADR-0070, ADR-0071, ADR-0086
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-23-world-model-v2-wayfinder-213.md
---

# ADR-0095. World Model v2 generation contract, tag harmonization, calibrated messiness, and Kimi K 2.8 preview policy

## Context

Research audits [#220](https://github.com/aadehamid/pearland-petroleum-corporation/issues/220), [#221](https://github.com/aadehamid/pearland-petroleum-corporation/issues/221), [#234](https://github.com/aadehamid/pearland-petroleum-corporation/issues/234), and [#236](https://github.com/aadehamid/pearland-petroleum-corporation/issues/236) found 0 of 27 Backcasting datasets complete, `PPC-018` schema gaps against `ECE`, uncalibrated fault frequencies, and hardcoded `kimi-code/k3.1-pro` authoring defaults. Grilling tickets [#223](https://github.com/aadehamid/pearland-petroleum-corporation/issues/223), [#235](https://github.com/aadehamid/pearland-petroleum-corporation/issues/235), and [#237](https://github.com/aadehamid/pearland-petroleum-corporation/issues/237) locked the additive v2 generation contract.

## Decision

Summarizes the decisions whose accepted options and owner replies are saved verbatim in [answers/2026-12-23-world-model-v2-wayfinder-213.md](answers/2026-12-23-world-model-v2-wayfinder-213.md):

- Close all 27 Backcasting datasets (`R01` through `R27`) additively across `development` (`2025-07` through `2026-08`), `validation` (`2026-09` through `2028-03` plus `scn-c-harvey-2017`), `r25_holdout` (`2028-04` through `2028-06`), and `hidden` splits. Materialize immutable Delta/Parquet tables first; load ERPNext, Twenty CRM, TimescaleDB, and OpenMetadata one-way from observable tables only.
- Author ~600 to 750 unstructured artifacts (12 to 16 per quiet month, 24 to 32 per active scenario window) across 12 native deterministic formats and 8 `ECE` locators, linking unstructured artifacts to structured records and decision states over time, preserving `inference` labels (withholding observable `contradiction` labels), retaining non-truncated excerpt hashes/spans, and carrying both 7-clock UTC `Z` sets (artifact lifecycle and event/query evaluation, enforcing `ingested_at_utc <= cutoff_utc` while preserving `delivered_at_utc`).
- Keep native source-system ID namespaces across raw source tables anchored to `canonical_event_id`. Include all six tag-naming variation classes (non-canonical alias mix: `30%` site/unit prefixes, `25%` legacy DCS conventions, `15%` vendor package skids, `15%` suffix/unit drift, `10%` colliding short names, `5%` renames/retired/orphan) gated by an `IDENTITY_STEWARD` harmonization step failing closed to `UNRESOLVED`.
- Lock provenance-tagged (`OBSERVED`, `ESTIMATED`, `SCENARIO_ASSUMPTION`) calibrated priors across all 5 messiness categories in `pearland-petroleum-hidden` (leaving committed WM-1 priors untouched), including `ASTM_D5191` `R = 0.01014 * (DVPE + 23.2)` psi (`1 L`), `cmms_trigger_alarm_count = 5`, additive `TAR-5A-2028` `+10%` to `+15%` net scope growth, monthly HM 31 UAF (`0.35%` to `0.55%`) distinct from daily E1 imbalance (`1.0%` to `3.0%` median), and exact `P0`/`P1`/`P2` negative-control thresholds from `#235`.
- Author all published v2 unstructured artifacts (never physics-based structured data, preserving `ADR-0086`) with **Kimi K 2.8 preview** via local CLI alias `kimi-code/kimi-for-coding` (never `kimi-k2.8-preview`). Enforce hard caps (`8.5M` tokens, `$22.00` API-equiv, `240 min`, `chunk_size=3`, `35K`/`$0.15` chunk abort, `max_workers=4`, 40-sub-batch waves, at most `3` total content/JSON/cutoff validation attempts (down from `max_retries=4`, where `max_retries` counts total attempts), `420 s` timeout, separate `15/30/60/120 s` `429` backoff up to `4` total transient attempts; incremental `Branch` `100` docs / `1.0M` / `$3.00` / `30 min`). Fail closed by default; allow opt-in fallback to `kimi-code/k3.1-pro` only with reason and raised cap; block retiring and highspeed aliases. Record 8 provenance fields on every cache entry and manifest row. Require the 12-artifact Gate 0 pilot (`<= 300K` tokens / `$1.00` / `15 min`) before bulk authoring. Use durable two-bucket R2 caches (`pearland-petroleum-corp/cache/kimi_v2/` and `pearland-petroleum-hidden/evaluation/hidden/v2/cache/kimi_v2/`); keep CI strictly offline.
- Lock configurable `ppc-resource-queue/1` baseline capacities and SLAs for rack bays, lab lanes, maintenance crews/permits, approvals, and berth/pipeline/rail contention.

## Consequences

- `ADR-0070`, `ADR-0071`, and `ADR-0086` are extended additively. Frozen `PPC-018`, `j29_customer_delivery.py`, `unit5a-v1/`, `unit5a-v2/`, and committed WM-1 files stay untouched.
- Specification [#257](https://github.com/aadehamid/pearland-petroleum-corporation/issues/257) tracks Gate 0 and implementation tickets.
