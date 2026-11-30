---
status: Decided
date: 2026-11-30
amends: ADR-0076, ADR-0077
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-11-30-owner-po01-po12b-signoff-and-wm3-turing-scorecard.md
---

# ADR-0078: Owner sign-off on PO-01 through PO-11 and PO-12b, D-09 amendment provisionally promoting WM-3, and HTML World Model Compendium

## Context

Under [ADR-0050](0050-formal-verification-and-benchmark-stack.md) and [PPC-REVIEW-004](../enterprise-architecture/independent-review/PPC-REVIEW-004_Proof_Obligation_and_Validation_Register.md), core proof obligations `PO-01` through `PO-11` and `PO-12b` remained `planned` pending owner sign-off of their CI-enforced Quint, Z3, Hypothesis, analytical oracle, and closed-loop LP-vs-world verification evidence. In PR `#87` (`main @ a787af0`), `evaluations/po01_po12b_audit.py` compiled a SHA-256 digest-verified audit (`audit_digest_sha256: 9fc4be7ef4b38761c63ca2ae1278e4e790856cf15d330f56114d13faa3d65577`, `self_promoted_count: 0`) and presented all twelve obligations on the morning Lavish review board.

In parallel, `evaluations/wm3_turing_test_pack.py` published the 10-episode blinded `WM-3` owner Turing test pack (`PPC-WM3-TURING-20261129`, 5 held-out non-committed MIT `CEP-FCC-Benchmark` episodes strictly disjoint from all committed Git parquets plus 5 post-14-day burn-in `WM-3` synthetic episodes, `max_abs_corr = 0.324`, `0` observable leaks) with the ground-truth answer key stored exclusively in `pearland-petroleum-hidden` R2 (`SHA-256 c700f7011250961f792ba4fd62a788c325eabec9cb4b905b89dbaebf9cfe78c6`, `LIVE_R2_S3` HTTP `403 AccessDenied` verified).

Under [ADR-0076](0076-owner-post-wm3-rulings-po18-po19-e7-equinor-c7-c8-and-wp7-plan.md) `D-09` and [ADR-0077](0077-owner-wp7-kickoff-rulings-d12-through-d17.md) `D-16`, `WM-3` had remained held at `MODEL_VERIFIED_AWAITING_FORMAL_E7_PANEL` (`wm3_promoted: false`) until Hamid Adesokan completed the blind Turing test and approved a separate ADR.

## Decision

On `2026-11-30`, owner Hamid Adesokan submitted explicit sign-offs and rulings via Lavish and chat, preserved verbatim in [2026-11-30-owner-po01-po12b-signoff-and-wm3-turing-scorecard.md](answers/2026-11-30-owner-po01-po12b-signoff-and-wm3-turing-scorecard.md):

1. **Owner approval of `PO-01` through `PO-11` and `PO-12b` (`12 / 12` `APPROVE`, confirmed):**
   - `PO-01` (continuous tank working bounds): **accepted**
   - `PO-02` (plant-wide mass, element, and transfer conservation): **accepted**
   - `PO-03` (no duplicate physical or analytical effect on retry or two-stage crash): **accepted**
   - `PO-04` (no double allocation of shared hydrogen or utilities): **accepted**
   - `PO-05` (HCU compressor, quench, $P_{\text{H2}}$, and mass-basis monotonicity): **accepted**
   - `PO-06` (FCC 4-lump mass/coke/heat closure and air-blower ceiling): **accepted**
   - `PO-07` (blend property validity and quality-hold release gate): **accepted**
   - `PO-08` (reader-as-of temporal cutoff and zero disclosure): **accepted**
   - `PO-09` (scenario branch isolation and paired RNG invariance): **accepted**
   - `PO-10` (consequential action exact-payload authorization and idempotency): **accepted**
   - `PO-11` (numerical convergence and DST calendar parity): **accepted**
   - `PO-12b` (measurable `UC-3` Planning LP calibration error, `WP-3A` exit; completing the `PO-12a`/`PO-12b` pair alongside [ADR-0062](0062-po12a-signoff-openrouter-endpoint-and-local-hosting.md)): **accepted**

2. **Explicit amendment to [ADR-0076](0076-owner-post-wm3-rulings-po18-po19-e7-equinor-c7-c8-and-wp7-plan.md) `D-09` and [ADR-0077](0077-owner-wp7-kickoff-rulings-d12-through-d17.md) `D-16` — provisional promotion of `WM-3`:**
   > lets record record that as an explicit amendment to D-09. And use the pre-unsealing 6:31 AM submission
   > Confirmed
   > Promote as said above.

   - **Canonical Turing record:** Hamid Adesokan's strictly pre-unsealing `6:31 AM` CST (`2026-11-30T12:31:02Z`) blind Lavish submission on panel `PPC-WM3-TURING-20261129` scored **3 / 10 (30.0%)** overall (`2 / 6 = 33.3%` on `4/5` confidence calls; `1/5` REAL recall; `2/5` SYNTHETIC recall) against the unsealed hidden R2 answer key (`c700f7011250961f...`), well below the `60%` `E7` detection threshold and below `50%` chance. (A later secondary queued prompt scored `4 / 10 = 40.0%` and is noted for completeness only.)
   - **Provisional `WM-3` promotion:** `WM-3` advances from `MODEL_VERIFIED_AWAITING_FORMAL_E7_PANEL` to **`PROMOTED_PROVISIONAL_SINGLE_REVIEWER_TURING (ADR-0078)`** (`wm3_promoted: true` provisionally).
   - **Register `E7` status and preserved boundary:** Row `E7` in [PPC-REVIEW-004](../enterprise-architecture/independent-review/PPC-REVIEW-004_Proof_Obligation_and_Validation_Register.md) advances to **`accepted with conditions`** (`single-reviewer owner blind Turing test passed at 30.0% <= 60% on held-out public MIT CEP-FCC-Benchmark windows; full non-provisional E7 closure remains conditioned on a >= 3-reviewer human blind panel over a private non-public plant historian archive whenever available`).

3. **HTML World Model Compendium (`PPC-REVIEW-008`):**
   > By the way the world model compedium should be an HTML

   Publish [PPC-REVIEW-008_Refinery_A_World_Model_Compendium.html](../enterprise-architecture/independent-review/PPC-REVIEW-008_Refinery_A_World_Model_Compendium.html) as a self-contained HTML technical reference documenting how Slice 1, `WM-1`, `WM-2`, and `WM-3` were built, every formal equation, all four formal verification layers (`PO-01` through `PO-20`), the empirical benchmarks, and the `30.0%` blind Turing test record.

4. **Unchanged boundaries:**
   - `PO-20` remains `planned` (no fast surrogate shipped).
   - `R6` remains mechanically capped at `QUALIFIED_PROVISIONAL` until `WP-7A` publishes approved upstream releases in `EPM`, `ICE`, `EDI`, and `ECE`.
   - [ADR-0069](0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md), `fixtures/golden/refinery_a_ot_tags.yaml`, `evaluations/world_export_bundle_v1.py`, `fixtures/golden/wm3_blind_turing_observable_pack.json`, `fixtures/golden/wm3_blind_turing_attestation.json`, historical R4/R5 closure files, and all sibling repositories remain untouched.

## Consequences

- Every active proof obligation (`PO-01` through `PO-19`, including `PO-12a` and `PO-12b`) plus `E7` (provisionally) is now owner-accepted in `PPC-REVIEW-004` (`v1.13.0`), with only non-triggered `PO-20` remaining `planned`.
- `evaluations/wm3_validation.py`, `fixtures/golden/wm3_plantwide_validation_evidence.json`, `evaluations/r6_qualification.py`, `fixtures/golden/r6_provisional_qualification_evidence.json`, `evaluations/po01_po12b_audit.py`, and `fixtures/golden/po01_po12b_verification_audit.json` reflect both the `PO-01`..`PO-12b` acceptance and the provisional `WM-3` promotion under `ADR-0078`.
