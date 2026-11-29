---
status: Decided
date: 2026-11-29
amends: ADR-0073
authority: Owner (Hamid Adesokan, authorized via ADR-0074 D-02 and D-03)
source_answers: docs/adr/answers/2026-11-29-owner-morning-review-rulings.md
---

# ADR-0075: `WM-2` gate promotion, `PO-16` conditional acceptance, and `WM-3` model code unlock

## Context

In [ADR-0074](0074-owner-morning-review-ratification-d3-po16-e7-r2-and-live-dev-r5-06.md) (`2026-11-29`, merged in PR `#71`), Hamid Adesokan:
- Under `D-02` (`Option A`), amended `D3` in `PPC-REVIEW-004` `v1.5.0` to `AUC <= max(0.60, real-vs-real disjoint control)` while keeping Condition 2.8 (5-seed median) for `D2`, and authorized running the 30-day `WM-2` Level E report and unlocking `WM-3` model code once Level E passes.
- Under `D-03`, amended `PO-16` to accept lumped-riser production-DAE time MMS.
- In his follow-up `/goal` instruction, directed: "continue going on all 6, including including WM-2 promotion), and  also start implementing WM-3 model code right after WM-2 unlocks".

On this branch (`feat/wm2-level-e-and-promotion`), `evaluations/wm2_fcc_validation.py` executed the full `WM-2` Level A to E battery over 30 simulated days across all 5 pre-registered seeds (`2026112901` to `2026112905`) and wrote `fixtures/golden/wm2_fcc_validation_evidence.json`:

- **Levels A to C (`ci_levels_ac_passed: true`):** `A3` tolerance drift passes (`rtol=1e-8` vs `1e-10`), `A4` mass/C/H/S/energy closure passes, `A7` exact rational stoichiometry passes, `B3` steady-state (`Ipopt` + `MUMPS`, max yield diff `0.60 wt% <= 1.0 wt%`) passes, `C5` (`tau_f = 1.70 min`, `tau_s = 78.61 min`, `A = 2.467`, `R^2 = 0.9982`) and `C6` (`>= 10x` real time) pass, `PO-16` production-DAE time MMS passes (drops `>= 10x` per `100x` tightening, `rtol=1e-8` error `<= 1e-6`, wrong-source mutant fails), and `PO-17` passes (`ca.sprank == 8`, 243 distinct consistent states, 481 `C5` samples).
- **Level D (`d2_passed: true`, `d3_strict_passed: true`):** `D2` median `0.875 >= 0.80` within 0.5 decade and median worst cell `0.8292 <= 1.0` decade; `D3` logistic regression median `0.5448 <= 0.60`; `D3` gradient boosting median `0.6089 <= 0.6278` (`max(0.60, real-vs-real disjoint control)`); skin-off power `0.9121` (LR) and `0.9984` (GB) both `>= 0.90`.
- **Level E (`level_e_operational_realism.passed: true`):**
  - `E1` raw plant mass imbalance median `2.4617%` (inside `1.0%` to `3.0%`).
  - `E2`/`E3`/`E4` driven directly by the 30-day x 5-seed dynamic `WM-2` FCC trajectories (`REFA.FCC.FI_4001.PV`, `REFA.FCC.AI_4005.PV`, `REFA.FCC.TI_4002.PV`, `REFA.FCC.TI_4003.PV`): `E3` `0.0%` flood bins (`< 1.0%`), `E4` `80/15/5%` priority mix pass, observed median rate `0.0019` alarms per 10 min per console (`E2` report-only below 150 configured alarms per `ADR-0071`).
  - `C4` FCC SDT compression across all 5 seeds: `T_rxr` median compression ratio `4.211x`, `T_reg` `7.539x`, reconstruction error `<= CompDev`, max gap `<= CompMax`.
  - `E5` control loop health: `33.33%` poor/oscillating, `10.0%` manual.
  - `E6` ASTM LIMS scatter: passed across all 4 methods x 5 seeds x 250 samples.
- **Per-seed spread disclosure (Condition 2.8 gates on the 5-seed median):** Individual seeds outside the band on their own are disclosed here so the promotion record stays complete (superseding the earlier Round 1 `D2` note in `ADR-0073` item 5):
  - `D2`: 3 of 5 seeds exceed single-seed bounds (`2026112901` worst cell `1.1236 > 1.0`, `2026112905` worst cell `1.024 > 1.0`, `2026112904` fraction `0.775 < 0.80`), while the 5-seed median passes (`0.875 >= 0.80`, median worst `0.8292 <= 1.0`).
  - `D3` gradient boosting: 2 of 5 seeds exceed the `0.6278` relative ceiling on their own (`2026112903` at `0.6570`, `2026112905` at `0.6721`), while the 5-seed median passes (`0.6089 <= 0.6278`).
  - `E1`: 1 of 5 seeds (`2026112902`) exceeds the band on its own (`4.57%` median / `8.99%` p95), while the 5-seed median passes (`2.4617%` / `3.56%`).
  - `E2`/`E3` alarm sampling note: the 30-day dynamic FCC campaign runs at 600-second steps across 4 mapped FCC tags (`4` to `19` activations per seed, `0.0%` flood, `E2` report-only at `0.0019` alarms per 10 min per console below 150 configured alarms per `ADR-0071`).

## Decision

Carrying out Hamid Adesokan's recorded authorization in [ADR-0074](0074-owner-morning-review-ratification-d3-po16-e7-r2-and-live-dev-r5-06.md) (`D-02`, `D-03`, and follow-up `/goal` instruction in [2026-11-29-owner-morning-review-rulings.md](answers/2026-11-29-owner-morning-review-rulings.md)):

1. **`WM-2` gate is `PROMOTED`:** With Levels A to C, `D2`, relative `D3`, and 30-day x 5-seed `Level E` all passing in `fixtures/golden/wm2_fcc_validation_evidence.json` (`all_wm2_gates_strict_passed: true`), the `WM-2` hold from [ADR-0073](0073-wm2-gate-held-po16-po18-status-and-condition-2-3-reconfirmation.md) is lifted.
2. **`PO-16` advances to `accepted with conditions`:** Under `ADR-0074` `D-03` (`PPC-REVIEW-004` `v1.6.0`), `PO-16` is accepted with conditions for the lumped-riser production-DAE time MMS verified in `generators/fcc_dynamic_dae.py` and `fixtures/golden/wm2_fcc_validation_evidence.json`.
3. **`WM-3` model implementation is unlocked:** `WM-3` plantwide slow-transient, aging, tabulated Peng-Robinson thermodynamics, and hold-out crude-switch code under `generators/` may now proceed. `PO-18` remains `planned` until its dedicated `dReal4` container run passes (`ADR-0074` `D-03`).

## Considered options

- Holding `WM-2` until `PO-18` (`dReal4`) also completes (not chosen: Hamid Adesokan's `D-02 Option A` explicitly keyed `WM-2` promotion and `WM-3` unlock to amending `D3` and passing `WM-2` Level E, with `PO-18` scheduled as its own container run under `D-03`).

## Evidence

- Owner authorization: [2026-11-29-owner-morning-review-rulings.md](answers/2026-11-29-owner-morning-review-rulings.md) and [ADR-0074](0074-owner-morning-review-ratification-d3-po16-e7-r2-and-live-dev-r5-06.md).
- Golden evidence: `fixtures/golden/wm2_fcc_validation_evidence.json` (`all_wm2_gates_strict_passed: true`, `wm2_gate_status: "PROMOTED (ADR-0075)"`).

## Consequences

- [PPC-REVIEW-004](../enterprise-architecture/independent-review/PPC-REVIEW-004_Proof_Obligation_and_Validation_Register.md) advances to `v1.6.0` recording `WM-2` gate `PROMOTED (ADR-0075)` and `PO-16` `accepted with conditions`.
- `tests/test_wm3_formal_prep.py` replaces the `ADR-0073` zero-code guard with an assertion that `WM-2` is promoted (`all_wm2_gates_strict_passed is True`), unlocking `WM-3` model code in `generators/`.
- `PO-18` stays `planned` for the immediate next PR (`dReal4` container verification).

## Post-review extension note (2026-11-29)

- **Extended by [ADR-0076](0076-owner-post-wm3-rulings-po18-po19-e7-equinor-c7-c8-and-wp7-plan.md) (2026-11-29, Owner Hamid Adesokan):** Advances `PO-18` to `accepted with conditions` after its `dReal v4.21.06.1` run (`D-07`), keeps `WM-3` at `MODEL_VERIFIED_AWAITING_FORMAL_E7_PANEL` (`D-09`), and authorizes `D-08`, `D-10`, and `D-11`.
