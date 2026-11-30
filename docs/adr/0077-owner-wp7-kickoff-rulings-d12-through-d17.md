---
status: Decided
date: 2026-11-29
amends: ADR-0042, ADR-0064, ADR-0067, ADR-0068
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-11-29-owner-wp7-kickoff-rulings.md
---

# ADR-0077: Owner WP-7 kickoff rulings (D-12 through D-17) opening WP-7B and pre-authorizing WP-7C local profiles

## Context

On `2026-11-29`, PRs `#78` through `#81` landed on `main` (`f2fdfde`), executing the actionable post-WM-3 rulings (`D-07`, `D-08`, `D-10`, `D-11`) and recording the standing `D-09` hold from [ADR-0076](0076-owner-post-wm3-rulings-po18-po19-e7-equinor-c7-c8-and-wp7-plan.md):

- `PO-18` (`dReal v4.21.06.1`, PR `#78`) and `PO-19` (Quint Apalache `max-steps=12` covering all `80` states, PR `#79`) advanced to `accepted with conditions` in [PPC-REVIEW-004](../enterprise-architecture/independent-review/PPC-REVIEW-004_Proof_Obligation_and_Validation_Register.md).
- Public Equinor Bakken, Mars, and Southern Green Canyon Excel assays were pinned as `OBSERVED` vintages in `pearland-petroleum-corp` R2 (`manifest_sha256: cff746cb...`), wired into `WM-3` hold-out runs (`<= 8.33e-15` C/H/S/N/O closure), and paired with formal `C7`/`C8` register rows and the three PR `#77` Fable fixes (PR `#80`).
- [PPC-PLAN-002](../enterprise-architecture/08-implementation/PPC-PLAN-002_WP7_Kickoff_Plan_Draft.md) (PR `#81`) split `WP-7` into four sub-tracks (`WP-7A` through `WP-7D`) and put six kickoff decisions (`D-12` through `D-17`) on the local Lavish review board (`ppc-wp7-kickoff-plan-review.html`).

Note on [ADR-0069](0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md): Hamid Adesokan's hard boundary keeps `ADR-0069` byte-identical (`SHA-256 6b3cfd488e60e003d10206594a576c7c234a994a2a9e6590b7ce0d0ef382f3e4`). Following the [ADR-0076](0076-owner-post-wm3-rulings-po18-po19-e7-equinor-c7-c8-and-wp7-plan.md) convention, this record carries no `amends: ADR-0069` edge (so `scripts/adr_graph.py changed ADR-0069` will not list this lift); instead, Hamid Adesokan's explicit owner override releases the `WP-7` hold for the approved sub-tracks by amending [ADR-0068](0068-phase2-live-stack-r5-and-wp8b-provisional-standin-ruling.md) Condition 13, [ADR-0064](0064-r4-live-r2-r5-standin-databricks-wp8a-and-quint-ci.md), and [ADR-0067](0067-phase2-volume-r4-live-r5-r2-persistence-visibility-and-portable-docker.md).

## Decision

On `2026-11-29`, Hamid Adesokan approved Option A on all six `WP-7` kickoff decisions (`D-12` through `D-17`) via Lavish and issued a follow-up `/goal` instruction pre-authorizing rolling straight from `PR-7.3` into `PR-7.4` plus PPC-only hardening items, preserved verbatim in [2026-11-29-owner-wp7-kickoff-rulings.md](answers/2026-11-29-owner-wp7-kickoff-rulings.md):

1. **D-12 (`Option A`, phased kickoff opening `WP-7B` now + pre-authorized `PR-7.4` rollout):**
   > D-12: Option A: Phased kickoff, open WP-7B only now (keep WP-7C held until WP-7B finishes, WP-7A waiting on upstream releases)
   > 1. PR-7.0 (ADR-0077): Record verbatim D-12..D-17 rulings in docs/adr/answers/ and ADR-0077, keep ADR-0069 byte-identical, and amend ADR-0068 Condition 13, ADR-0064, ADR-0067, and ADR-0042 (D-17) to open WP-7B (and pre-authorize rolling straight into PR-7.4 once PR-7.3 merges green).

   Release `ADR-0068` Condition 13 for `WP-7B` (`PR-7.1` through `PR-7.3`, capped at `QUALIFIED_PROVISIONAL`) now, and pre-authorize `PR-7.4` (`WP-7C` opt-in local profiles per `D-13` Option A) automatically once `PR-7.3` merges green. Keep `WP-7A` waiting on external sibling-repo releases and do not modify any sibling repo (`EPM`, `ICE`, `ECE`, `EDI`).

2. **D-13 (`Option A`, local Compose opt-in profiles, lean staged subset at `$0` extra cloud spend):**
   > D-13: Option A: Local Compose opt-in profiles, lean staged subset ($0 extra cloud spend)

   Keep default `infra/docker-compose.yml` unchanged at `<= 8,192 MiB`. Add opt-in Compose profiles in `PR-7.4` for Grafana OSS, Apache Superset (`UC-4` multi-KPI scorecards reading governed DuckDB/Delta views), and ClickHouse-backed Langfuse v3 with OTLP trace-redaction verification. Keep Twenty CRM, ERPNext, and OpenMetadata deferred.

3. **D-14 (`Option A`, Hurricane Harvey August 2017 `OBSERVED` vintage):**
   > D-14: Option A: Hurricane Harvey (August 2017, middle Texas coast landfall + Houston-Pearland rainfall flooding)

   Pin public Hurricane Harvey (August 2017) NOAA/NHC advisories and EIA PADD 3 Gulf Coast refinery utilization data as `OBSERVED` vintages in `pearland-petroleum-corp` R2 (`raw/external/noaa/`), keeping fictional Refinery A unit and commercial impacts tagged `SYNTHETIC` or `ESTIMATED`. Include rainfall-flooding exposure alongside wind intensity and storm-surge probabilities in the `PyMC` capacity-loss model.

4. **D-15 (`Option A`, keep NATS JetStream + transactional outboxes through `R6`):**
   > D-15: Option A: Keep NATS JetStream + transactional outboxes through R6 (skip Kafka/Debezium swap)

   Skip the optional Kafka and Debezium CDC IT transport swap through `R6`, retaining the NATS JetStream + transactional outbox + atomic Postgres staging path and saving `ESTIMATED 1.5-2.5 GB` RAM.

5. **D-16 (`Option A`, keep `WP-7` (`R6`) and `WM-3` human `E7` blind panel independent):**
   > D-16: Option A: Keep WP-7 (R6) and WM-3 human E7 panel independent

   Run `WP-7` and `R6` on the promoted Slice 1 + `WM-2` baseline while `WM-3` stays `MODEL_VERIFIED_AWAITING_FORMAL_E7_PANEL` (`wm3_promoted: false`, `E7` `planned`) until the private non-public historian archive and `>= 3`-reviewer human blind panel complete ([ADR-0076](0076-owner-post-wm3-rulings-po18-po19-e7-equinor-c7-c8-and-wp7-plan.md) `D-09`), and Hamid Adesokan completes the blind Turing test and approves a separate ADR.

6. **D-17 (`Option A`, narrow EDI `R6` gate to tagged structured-DEXPI release and defer `GAP-005` beyond `R6`):**
   > D-17: Option A: Narrow EDI R6 gate to tagged structured-DEXPI release and defer GAP-005 beyond R6

   Amend [ADR-0042](0042-provisional-adapters-for-upstream-repositories.md) so EDI reaches `APPROVED_UPSTREAM_RELEASE` (`qualification_cap: "QUALIFIED"`) on a tagged upstream structured-DEXPI contract release; defer flat-drawing PDF/CAD extraction (`GAP-005`) beyond `R6`. Update `semantic/adapters/edi.adapter.json` `pending_upstream_dependencies` accordingly when `WP-7A` runs (keeping `maturity_status: "PROVISIONAL_COMMIT_PIN"` until EDI publishes that tag).

7. **Authorized PPC-only overnight items and preserved invariants:**
   - `PR-7.1`: Ingest public Hurricane Harvey (August 2017) NOAA/NHC advisories and EIA PADD 3 refinery utilization as pinned `OBSERVED` vintages to `pearland-petroleum-corp` R2, commit secret-free metadata, and freeze the `SCN-C` manifest and external oracle.
   - `PR-7.2`: Build the pinned-seed `PyMC` rainfall/wind/surge loss model, Scenario C vertical slice (`UC-5` + `UC-4` workspace API and `apps/web` UI with Vitest/tsc passing), and close `ADR-0068` Condition 12 across Scenario C cutoffs via `evaluations/world_export_bundle_v2.py`.
   - `PR-7.3`: Build the blind ECE agent evaluation harness (`PPC-016`) reusing `world_export_bundle_v2.py` salted keys in `pearland-petroleum-hidden` and value-based leak scanning across recorded and live OpenRouter runs, formally closing `ADR-0068` Condition 11.
   - `PR-7.4` (after `PR-7.3` merges green): Add opt-in local Docker Compose profiles (`D-13` Option A) for Grafana OSS, Apache Superset (`UC-4` scorecards), and ClickHouse Langfuse v3 with OTLP trace-redaction verification, keeping the default Slice 1 Compose profile `<= 8,192 MiB`.
   - PPC hardening and morning handoff: Fix the five PR `#80` Equinor ingest nits, build the fail-closed `evaluations/r6_qualification.py` harness (capped at `QUALIFIED_PROVISIONAL` until `WP-7A`), compile a digest-verified `PO-01`..`PO-11` and `PO-12b` audit for owner sign-off without self-promotion, and present morning Lavish review and blinded `WM-3` Turing test boards.
   - Keep `ADR-0069` (`6b3cfd48...`), Slice 1 `fixtures/golden/refinery_a_ot_tags.yaml` (`80579952...`), `evaluations/world_export_bundle_v1.py`, and historical `R4`/`R5` closure files byte-identical. Keep all four sibling repos (`EPM`, `ICE`, `ECE`, `EDI`) untouched.

## Considered options

- **D-12:** Keeping all of `WP-7` held until all four upstream releases publish, or opening both `WP-7B` and `WP-7C` in parallel immediately (not chosen).
- **D-13:** Expanding cloud hosting (`exe.dev` `16 GB` `$75/mo` profiled or `24-32 GB` VPS) for all six staged apps, or retiring all staged apps from `R6` (not chosen).
- **D-14:** Pinning Hurricane Laura (August 2020) or deferring hurricane vintage selection until `PR-7.1` (not chosen).
- **D-15:** Running a bounded Kafka + Debezium CDC benchmark profile in `WP-7C` (not chosen).
- **D-16:** Gating `R6` closure on `WM-3` human `E7` panel promotion (not chosen).
- **D-17:** Requiring full EDI flat-drawing PDF/CAD extraction (`GAP-005`) before `R6` can emit `QUALIFIED` (not chosen).

## Evidence

- Verbatim Lavish submission and `/goal` owner execution instruction: [2026-11-29-owner-wp7-kickoff-rulings.md](answers/2026-11-29-owner-wp7-kickoff-rulings.md).
- Scoped kickoff plan approved by this record: [PPC-PLAN-002](../enterprise-architecture/08-implementation/PPC-PLAN-002_WP7_Kickoff_Plan_Draft.md).
- Upstream adapter contracts inspected on `main @ f2fdfde`: `semantic/adapters/{epm,ice,edi,ece}.adapter.json`, `schemas/provisional_adapter_manifest.schema.json`, `schemas/world_export_bundle.schema.json`.

## Consequences

- [ADR-0042](0042-provisional-adapters-for-upstream-repositories.md) is amended (`D-17`) so EDI's `R6` release gate requires a tagged structured-DEXPI release rather than full flat-drawing PDF/CAD extraction (`GAP-005`, deferred beyond `R6`).
- [ADR-0064](0064-r4-live-r2-r5-standin-databricks-wp8a-and-quint-ci.md), [ADR-0067](0067-phase2-volume-r4-live-r5-r2-persistence-visibility-and-portable-docker.md), and [ADR-0068](0068-phase2-live-stack-r5-and-wp8b-provisional-standin-ruling.md) (Condition 13) are amended (`D-12` through `D-16`) to open `WP-7B` (`PR-7.1` through `PR-7.3`) on local Docker Compose + R2 at `$0` extra cloud spend (capped at `QUALIFIED_PROVISIONAL`) and pre-authorize `PR-7.4` (`WP-7C` opt-in local profiles) once `PR-7.3` merges green, while keeping `WP-7A` waiting on sibling-repo releases and `ADR-0069` byte-identical.
- [PPC-PLAN-001](../enterprise-architecture/08-implementation/PPC-PLAN-001_Implementation_Work_Packages_and_Readiness.md) and [PPC-PLAN-002](../enterprise-architecture/08-implementation/PPC-PLAN-002_WP7_Kickoff_Plan_Draft.md) record `ADR-0077` kickoff authorization for `WP-7B` and pre-authorized `PR-7.4`.
- `WM-3` stays `MODEL_VERIFIED_AWAITING_FORMAL_E7_PANEL` (`wm3_promoted: false`, `E7` `planned`) until the private non-public historian archive and `>= 3`-reviewer human blind panel complete ([ADR-0076](0076-owner-post-wm3-rulings-po18-po19-e7-equinor-c7-c8-and-wp7-plan.md) `D-09`), and Hamid Adesokan completes the blind Turing test and approves a separate ADR.
