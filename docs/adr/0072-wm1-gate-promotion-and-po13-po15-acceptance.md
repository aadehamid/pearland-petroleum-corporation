---
status: Decided
date: 2026-11-29
amends: none
authority: Owner-delegated stand-in (Claude Fable 5.2, under ADR-0059 and ADR-0063)
source_answers: docs/adr/answers/2026-11-29-claude-fable-wm1-gate-standin.md
---

# ADR-0072: `WM-1` Gate Promotion and Provisional Acceptance of `PO-13`, `PO-14`, and `PO-15`

## Context

Under [ADR-0070](0070-world-model-hardening-realism-skin-dynamic-fcc-and-assurance.md) and reversible stand-in [ADR-0071](0071-world-model-hardening-po13-po20-levels-a-e-tolerances-and-v2-tag-boundary.md), World Model Hardening Phase 1 (`WM-1`) delivered the v2 observable/hidden tag contract (`WM-1a`, PR #61), L3–L4 realism skin, Choudhury valve stiction, velocity-form PID/override, and `E1`/`E5` evaluators (`WM-1b`, PR #63), two-stage SDT historian, ISA-18.2 alarm manager, ASTM LIMS, shift/CMMS workflows, Sparkplug B outage lifecycle, and `asyncua` OPC UA loopback (`WM-1c`, PR #64), and isolated IEC 61511 SIS with Z3/Quint proofs plus 30-day x 5-seed Level E validation evidence (`WM-1d`).

On `2026-11-29`, Hamid Adesokan authorized overnight stand-in execution:

> "I am about to head to bed. What can you work on as a goal without waiting for me. Can you push through yourself using Fable 5.2 as me"
> "/goal go ahead on all of it"

## Decision (Owner-delegated stand-in ruling — Claude Fable 5.2, reversible)

Acting under [ADR-0059](0059-overnight-night-run-delegation-and-standin-authority.md) and [ADR-0063](0063-fullstack-fastapi-template-perplexity-decider-and-claude-fable-reviewer.md), Claude Fable 5.2 issued **`APPROVE WITH CONDITIONS`** for the `WM-1` exit gate (recorded verbatim in [2026-11-29-claude-fable-wm1-gate-standin.md](answers/2026-11-29-claude-fable-wm1-gate-standin.md)):

1. **Gate Conditions `G1`–`G4`:** `WM-1` passes the exit gate upon closing review findings 1–5 with independent re-review returning `READY` (`G1`), passing both `checks` and `quint` CI jobs on the `WM-1d` head commit (`G2`), recording `ADR-0072` with verbatim ruling and delegation quote (`G3`), and raising [PPC-REVIEW-004](../enterprise-architecture/independent-review/PPC-REVIEW-004_Proof_Obligation_and_Validation_Register.md) to `1.3.0` updating only the status cells of `PO-13`, `PO-14`, and `PO-15` (`G4`).
2. **Provisional `PPC-REVIEW-004` status for `PO-13`, `PO-14`, and `PO-15`:** Each advances to `accepted with conditions (2026-11-29, owner-delegated stand-in, ADR-0072, reversible; owner confirmation pending)`, subject to:
   - **`PO-13` (`13.1`):** Full 47-tag x 5-seed x 1-day canonical digest-parity replay verified before `WM-2` implementation starts (implemented directly in `tests/test_wm1d_sis_and_wm1_validation.py`).
   - **`PO-14` (`14.1`–`14.4`):** Non-finite readings count as `BAD` (`14.1`, implemented in `ot/sis_safety.py`); Z3 proves Cause-and-Effect matrix totality and non-contradiction (`14.3`, implemented in `verification/z3/test_sis_safety_z3.py`); docstrings state BPCS isolation is a caller-declared simulation boundary (`14.4`, implemented in `ot/sis_safety.py`); before SIS is coupled to the kernel or `WM-2` FCC model, register SIS transmitters, final elements, and trip setpoints in the observable contract and design basis with provenance classes and pass `scripts/physical_graph.py check` (`14.2`).
   - **`PO-15` (`15.1`):** Model restart-with-buffer in `po15_sparkplug_lifecycle.qnt` or amend the `PO-15` valid-domain cell through a register pull request.
3. **`WM-2` Entry Conditions:** `WM-2` preparation (`Condition 2.3` source re-confirmation against APMonitor FCC and `CEP-FCC-Benchmark`, `PO-16`..`PO-18` re-confirmation, and `PO-17` operating-grid registration) is authorized immediately; `WM-2` model code waits for `G1`–`G4`, `Condition 13.1`, and the merged `Condition 2.3` register update. `Condition 2.1` (10x real-time without loosening IDAS tolerance) stands.

## Items flagged for owner morning confirmation

1. **Delegated authority scope:** `PO-13`, `PO-14`, and `PO-15` stand-in statuses are provisional until Hamid Adesokan confirms them.
2. **Alarm realism (`E2`/`E3`):** Under the 7-tag nominal AR(1) driver, observed activations are `0.0003` per 10 minutes (`E2` remains report-only under `ADR-0071` Flagged Item 1).
3. **`E1` single-seed spread:** Seed `2026112902` alone sits above the band (`4.57%` median / `8.99%` p95), while the 5-seed median passes (`2.46%` / `3.56%`) per `Condition 2.8`.
4. **SIS degraded voting policy:** `DEGRADE_TO_1OO2_ON_SINGLE_BAD_TRIP_ON_TWO_BAD` chooses fail-safe bias over spurious-trip avoidance.
5. **Open `ADR-0071` flagged items:** All three remain open for Hamid's review.

## Consequences

- `PPC-REVIEW-004` advances to `1.3.0` recording provisional stand-in acceptance with conditions for `PO-13`, `PO-14`, and `PO-15`.
- `WM-1` Level E validation evidence is pinned deterministically in `fixtures/golden/wm1_level_e_validation_evidence.json` and verified body-for-body in CI.

## Post-review ratification note (2026-11-29)

- **Clarified and ratified by [ADR-0074](0074-owner-morning-review-ratification-d3-po16-e7-r2-and-live-dev-r5-06.md) (2026-11-29, Owner Hamid Adesokan):** Hamid Adesokan confirmed `ADR-0072` as written (`D-01`), ratifying `WM-1` gate promotion and conditional acceptance of `PO-13`, `PO-14`, and `PO-15`.
