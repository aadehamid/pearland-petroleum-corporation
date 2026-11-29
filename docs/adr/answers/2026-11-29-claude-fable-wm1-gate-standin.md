# Stand-In WM-1 Gate Ruling — Claude Fable 5.2 (`2026-11-29`)

## Owner delegation authority quoted verbatim

On `2026-11-29`, Hamid Adesokan authorized overnight execution using Claude Fable 5.2 as stand-in under `ADR-0059` and `ADR-0063`:

> "I am about to head to bed. What can you work on as a goal without waiting for me. Can you push through yourself using Fable 5.2 as me"
> "/goal go ahead on all of it"

## Verbatim stand-in ruling and review (`claude -p --model fable --effort high`)

```text
Reading is finished. The ruling and the review follow.

**Basis.** This session had read-only tools. I read the nine WM-1d files, ADR-0059, ADR-0063, ADR-0070, ADR-0071 and its stand-in answer, PPC-REVIEW-004 v1.2.0, PPC-PLAN-001 §4.1, `ci.yml`, and the merged PO-13 and PO-15 tests. I did not run Z3, Quint, `scripts/check.sh` or the evidence generator. "3/3 passed", "NoError", "7 specs passed" and the digest are your reports, not my findings.

## SECTION A — STAND-IN GATE RULING (ADR-0072)

**Verdict: APPROVE WITH CONDITIONS.** The gate is not passed today. It passes, with no further ruling, when G1–G4 are met.

The Level E numbers meet the registered bands:

| Check | Result | Band |
|---|---|---|
| A1 residual | 4.5e-16 | ≤ 1e-9 |
| C4 max SDT error | 0.43 EU | ≤ 0.8 EU |
| E1 median / p95 | 2.46 % / 3.56 % | 1.0–3.0 % / ≤ 5.0 % |
| E4 mix | 80 / 15 / 5 | 80±5 / 15±5 / 5±2 |
| E5 poor or oscillating / manual | 33.3 % / 10 % | 20–40 % / 5–15 % |
| E6 median ratios | 0.97–1.03 | 0.85–1.15 |

The PPC-PLAN-001 exit gate also needs CI green on the WM-1 formal checks. The WM-1d work is uncommitted, and the PO-14 and PO-15 Quint specs contain invariants that cannot fail (Section B).

**Gate conditions**

- **G1.** Blocking findings 1–5 in Section B are closed, and an independent re-review of the changed files returns READY.
- **G2.** Both CI jobs (`checks` and `quint`) are green on the head commit of the WM-1d pull request. This also shows the evidence digest reproduces on the Ubuntu runner (A8).
- **G3.** ADR-0072 exists, marked `authority: Owner-delegated stand-in`, with this ruling saved verbatim under `docs/adr/answers/` and Hamid's 2026-11-29 delegation words quoted. It is not in the worktree now.
- **G4.** The statuses below are entered in PPC-REVIEW-004 through a register change that raises the version and adds ADR-0072 to the governing ADRs. No other cell changes.

**PPC-REVIEW-004 status**

All three rows stay `planned` until G1–G4 are met. Then enter, for each row: `accepted with conditions (2026-11-29, owner-delegated stand-in, ADR-0072, reversible; owner confirmation pending)`, with these conditions.

| PO | Conditions |
|---|---|
| `PO-13` | **13.1** The digest-parity replay covers 4 tags, 45 minutes and one seed (`tests/test_wm1b_realism_skin_and_bpcs.py:117`). The register domain is all v2 tags. Before the first WM-2 implementation pull request, extend the replay to every v2 tag and all five seeds for at least one simulated day, or narrow the domain cell through a register pull request. |
| `PO-14` | **14.1** Non-finite readings count as bad before the SIS reads skin output (finding 6). **14.2** Before the SIS is coupled to the kernel or the WM-2 FCC model, register its transmitters, final elements and trip setpoints in the observable contract and design basis, each with a provenance class, and pass `scripts/physical_graph.py check`. **14.3** Matrix totality and non-contradiction are checked in Python, not Z3 as the method cell says. Encode them in Z3 or amend the cell through a register pull request. **14.4** The docstrings state that BPCS isolation is a caller-declared convention in a simulation. |
| `PO-15` | **15.1** "Restart with buffer" is in the valid-domain cell but not in the Quint model. Model it or amend the cell. |

**Items for Hamid's morning confirmation**

1. **Authority.** ADR-0059 kept `PO-12a` with the owner, and ADR-0064 kept `R4` and delegated `R5` by name. No recorded owner text names the WM-1 gate or these status changes. I relied on "Can you push through yourself using Fable 5.2 as me" and "/goal go ahead on all of it". The three statuses are provisional until Hamid confirms them.
2. **Alarm realism.** The five seeds show 0, 2, 3, 3 and 3 activations in 30 days. That is 0.0003 alarms per 10 minutes against the owner number of 0.5–2.
   - E2 is report-only under ADR-0071 flagged item 1, which is still open.
   - With so few alarms, E3 cannot fail.
   - The alarm run drives 7 tags with an AR(1) process around hand-typed nominal values at 10-minute samples. It does not use the kernel.
3. **E1 seed spread.** Seed `2026112902` has a median of 4.57 % and a p95 of 8.99 %, outside the band on its own. The gate passes on the median across seeds (Condition 2.8). E1 uses two plant-total meters, not the tag-level meters.
4. **Degraded voting policy.** One bad transmitter gives 1oo2, and two bad transmitters trip. This is the safe-side choice and it gives more spurious trips.
5. **ADR-0071 flagged items.** All three remain open.

**WM-2 authorization**

ADR-0070 Decision 1 is owner text and already approves WM-2 after WM-1. This ruling decides only the entry conditions.

- **Authorized now:** WM-2 preparation that adds no model code.
  - Re-check B3, C5, D1 and D2 against the APMonitor FCC source and the `CEP-FCC-Benchmark` documentation, and cite both in a register pull request (Condition 2.3).
  - Re-confirm the `PO-16` to `PO-18` rows (Condition 1.1).
  - Register the `PO-17` operating grid.
  - Write the WM-2 checks before the model code.
- **Not authorized yet:** the first WM-2 implementation pull request (CasADi + SUNDIALS IDAS DAE). It waits for G1–G4, the merged Condition 2.3 register pull request, the registered operating grid, and condition 13.1.
- **Condition 2.1 stands.** If the model cannot reach 10 times real time, ask for a new ruling. Do not loosen the tolerance.

## SECTION B — INDEPENDENT CODE REVIEW OF WM-1d

**Verdict: HOLD.** There are five blocking findings, all small. Fixes 3–5 change the evidence file, so regenerate it once.

**Blocking**

1. **PO-14 Quint invariants cannot detect the registered mutants** (`verification/quint/po14_sis_safety.qnt:103-104`).
   - `bpcs_write_succeeded` and `reset_while_cause_active` are false in `init` and no action sets them true. Two of the four conjuncts cannot fail.
   - No invariant states the latch. A scan that returns to `NORMAL` when the cause clears satisfies `safety_all`, and so does a 1oo3 voter.
   - The Z3 mutants are stand-alone formulas. `latched_correct` at `verification/z3/test_sis_safety_z3.py:111` is not derived from the runtime or the Quint model.
   - Fix: add a history variable so that leaving `TRIPPED_LATCHED` without an accepted reset violates an invariant. Route the BPCS attempt through a guard. Record the last scan's counts so the vote is checked. Add both mutants as specs that `check_quint.sh` expects to fail.
2. **PO-15 Quint has three conjuncts that cannot fail, and never reaches the wrap** (`verification/quint/po15_sparkplug_lifecycle.qnt:164-165`).
   - `ddata_without_dbirth` is updated only in the branch where `already_birthed` is true.
   - `not(is_good) and not(emit)` is false by the definition of `emit`.
   - `bdseq_mismatch` compares two copies of one value.
   - `seq` and `bd_seq` start at 0 and the depth is 10, so the mod-256 wrap named in the header is never reached.
   - Fix: model the emit decision as its own variable and check it against the rule. Start `seq` and `bd_seq` from a nondeterministic value in 0..255.
3. **Evidence `passed` flags do not match their `method`** (`evaluations/wm1_validation.py:294,301,307`). The method text names Z3, Quint, Hypothesis and `asyncua`. The flag comes from one 30-minute digest comparison, one `evaluate_sif` call and one short trace. Rename the flag to `runtime_smoke_passed`, or record the formal runs separately.
4. **The test does not bind the file body to its digest** (`tests/test_wm1d_sis_and_wm1_validation.py:78-82`). It compares only the digest field with a fresh digest, so edited numbers under an unchanged digest pass. Assert `committed == fresh`.
5. **The E2 gating rule is a constant** (`evaluations/wm1_validation.py:133`). `e2_report_only_due_to_tag_count` is hard-coded `True`. Compute it from the configured alarms per console in the v2 contract (fewer than 150), and record the count.

**Non-blocking**

6. **NaN readings count as healthy** (`ot/sis_safety.py:68-71`). NaN compares false in both directions, so three NaN readings with `is_bad=False` give no trip. Treat non-finite values as bad.
7. **Isolation rests on a caller-supplied string** (`ot/sis_safety.py:278`). `evaluate_sif` at line 223 accepts readings from any caller. The docstring "can NEVER" overstates this. No test tries `RESTART` from an unauthorized layer.
8. **The SIS stands alone.**
   - `SifConfig` has no transmitter tag IDs.
   - The `XV-400x` final elements and the wet gas compressor are not in the design basis or the v2 contract.
   - The `SIF-FCC-WGC-HIHI` setpoint of 3.6 has no unit.
   - No setpoint has a provenance class.
9. **The runtime does not use the matrix.** It never calls `resolve_effects`. The command is held per SIF, so two SIFs that share a final element can show `RUN_NORMAL` and the safe state together.
10. **Dead code.** `ot/sis_safety.py:323-326` is unreachable, because a trip scan in `READY_FOR_RESTART` relatches first. `max_response_steps` and `last_safe_state_step` are never read.
11. **Two Z3 properties are implicit.** Add `unsat` checks for "three healthy and at least two violated gives a trip" and "at least two bad gives a trip". Today they hold only through the parity loop.
12. **Digest portability and run time.** The digest includes two unrounded residuals near 1e-16, `numpy` is unpinned at `scripts/check.sh:159`, and the file was presumably generated on macOS. The test also reruns the full 30-day, 5-seed battery inside the `checks` job, which has a 15-minute timeout. Report the wall time.
13. **Quint runner.** `scripts/check_quint.sh:16-17` falls back to an unpinned `quint` with no warning. The heading at `scripts/check.sh:158` says "Z3/Quint", but only the CI `quint` job runs Quint, so the pre-push hook does not cover it.
14. **Naming and provenance.** `all_wm1_gates_passed` covers A1, A2, A7, C4, E1, E3–E6 and three smoke checks. B1, B2 and C1–C3 are in CI tests only. The AR(1) parameters at `evaluations/wm1_validation.py:51-59,97` have no provenance class.

**Confirmed by reading**

- The voter is correct for all 64 states, and the monotonicity property holds.
- The three SIF setpoints that match tags are consistent with the v2 alarm limits: 755 above HIHI 745, 2.0 below LOLO 2.5, and 430 above HIHI 425.
- `check_quint.sh` honors Condition 1.5: both new specs run at 10, the floor is 8, and the manifest must match the files on disk.
- `ot/sis_safety.py` imports nothing from the hidden side.

I could not find the `clear-writing` skill file on disk. I wrote no plan file and saved nothing to project memory, so the calling agent must save this ruling verbatim.
```
