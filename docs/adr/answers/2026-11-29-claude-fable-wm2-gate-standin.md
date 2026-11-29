# Owner-delegated stand-in ruling: `WM-2` gate, `PO-16`..`PO-18`, and independent review (2026-11-29)

- **Delegated stand-in:** Claude Fable 5.2 (`--model fable --effort high --permission-mode plan`)
- **Authority:** Reversible owner-delegated stand-in under `ADR-0059` and `ADR-0063`, authorized by Hamid Adesokan on `2026-11-29` ("I am about to head to bed. What can you work on as a goal without waiting for me. Can you push through yourself using Fable 5.2 as me" / "/goal go ahead on all of it").
- **Recorded in:** `docs/adr/0073-wm2-gate-held-po16-po18-status-and-condition-2-3-reconfirmation.md`

---

# WM-2 gate stand-in ruling and independent review — Claude Fable 5.2 (2026-11-29)

**Code review: NEEDS_CHANGES. Gate ruling: WM-2 is not promoted, provisionally or otherwise.** `PO-16`, `PO-17` and `PO-18` all stay `planned`.

**Basis.** This session was read-only. I read the nine files, ADR-0059, ADR-0063, ADR-0070, ADR-0071, ADR-0072, PPC-REVIEW-004, PPC-PLAN-001 §4.1, `.gitignore` and `REVIEW_STANDARDS.md`. I ran no tests, no solver and no git command, so every number below is from the evidence file, not reproduced.

## SECTION A — STAND-IN GATE RULING (ADR-0073, reversible)

### (a) WM-2 gate: HELD

1. **The gate text is not met.** PPC-PLAN-001 §4.1 sets the WM-2 exit gate as a validation report "passing `Level D` (… `C2ST AUC < 0.60`)" and Level E.
   - D3 gradient boosting fails on all five seeds (0.6285 to 0.688, median 0.6300).
   - The evidence holds no WM-2 Level E report.
2. **0.60 is an owner number (ADR-0070 Decision 4).** Passing the gate over a failed owner number loosens it by another route, which Condition 2.9 forbids. ADR-0063 keeps owner decisions with Hamid.
3. **The review is NEEDS_CHANGES.** The evidence overstates A4 and PO-16, and CI cannot run the WM-2 tests as the files stand (Section B).

**The real-vs-real control.** Reporting `d3_gb_passed: false` was correct. The control (0.6278) suggests this pipeline cannot pass on this benchmark with any generator. It does not show WM-2 passes D3.
- It is one control pair, with fold values from 0.5468 to 0.7455, so +0.0022 is inside the noise.
- Do not tune the skin further to push gradient boosting under 0.60. That would fit the test set.
- The fix is a change to the registered statistic, which is Hamid's decision through a register pull request.

**Authorized now**
- Close the Section B findings. Land the Condition 2.3 register pull request first, as version `1.4.0`.
- Merge the WM-2 code pull request once re-review returns READY and CI is green. CI gates Levels A–C only, and a merge is not the gate. `all_wm2_gates_strict_passed` stays `false`.
- WM-3 preparation with no model code: re-confirm `PO-19` and `PO-20`, register the E7 panel protocol and sample size, and write the WM-3 checks.

**Not authorized:** the first WM-3 implementation pull request. It waits for the WM-2 gate or Hamid's ruling.

### (b) PPC-REVIEW-004 status

No status cell changes today.

| PO | Status | Reason and route forward |
|---|---|---|
| `PO-16` | `planned` | The MMS runs on a stand-alone toy, not the FCC model (finding 2). It needs MMS on the production residual. If the riser stays lumped, amend the row through a register pull request, which is an owner item. |
| `PO-17` | `planned` | It becomes `accepted with conditions (2026-11-29, owner-delegated stand-in, ADR-0073, reversible; owner confirmation pending)`, with no further ruling, when finding 4 is closed, re-review is READY and CI is green. Condition 17.1: compute structural rank with `sprank`, or amend the cell. |
| `PO-18` | `planned` | No `dReal4` run exists. Only `dReal4` at δ ≤ 1e-3 on the model's own expressions moves it. The precheck is not acceptance evidence (finding 8). |

### Items for Hamid's morning review

1. **D3 gradient boosting:** 0.6300 against 0.60, with the control at 0.6278. I recommend keeping 0.60 and registering a control over at least five disjoint real pairs before deciding whether to change the statistic.
2. **Model scope against ADR-0070 Tier 2:** the model is a reduced-order version of what your text describes (finding 9).
3. **Skin calibration:** about 60 tuned constants sit outside the hidden priors, under the stream label `cal_v30`, fitted to the same segments that D2 and D3 test (finding 6).
4. **PO-18:** `dReal4` is pending.
5. **D2 seed spread:** seed `2026112904` fails alone (0.775). The median passes under Condition 2.8.
6. **Blind pack:** the answer key and the real slice are both in the repository, which is public during CI.
7. **Authority:** no owner text names the WM-2 gate. The flagged items in ADR-0071 and ADR-0072 remain open.

## SECTION B — INDEPENDENT CODE REVIEW

**Verdict: NEEDS_CHANGES.** Fixes 2, 3, 4 and 8 change the evidence file, so regenerate it once.

### Blocking

1. **The benchmark slices look git-ignored** (`.gitignore:32`, `*.parquet`).
   - Both `cep_fcc_benchmark_*_30d.parquet` files are on disk but absent from the untracked list.
   - `setUpClass` loads them (`tests/test_wm2_fcc_dynamic_dae.py:45`), so every WM-2 test would error on the runner.
   - Add a negation rule, or fetch from R2 with the digest check.
2. **PO-16 does not exercise the FCC model.**
   - `generators/fcc_dynamic_dae.py:542-556` solves a scalar ODE with a hand-written midpoint scheme.
   - `:566-592` integrates a one-state toy DAE.
   - Neither calls `build_fcc_casadi_dae`, and the wrong-source mutant corrupts the toy.
   - The model has no axial riser grid: yields are algebraic at `:134-165`.
3. **A4 reports `a4_passed: true` without C, H or S closure, and A7 is absent.**
   - `fcc_dynamic_dae.py:422-425` builds `feed_oil_kg` and `y_mat` and never uses them. `LUMP_ELEMENT_WT` (`:67`) and the import at `:23` are also unused.
   - `evaluations/wm2_fcc_validation.py:382` gates on mass and energy only. The mass term is the lump sum, which is 1 by construction.
   - By hand at nominal yields with a VGO feed, product carbon is 0.8533 against 0.8580 and sulfur is 0.0084 against 0.0200. The threshold is 1e-6.
4. **PO-17 uses a grid that differs from the registered one, and tests 9 distinct matrices, not 243.**
   - Four of five axes differ between `PPC-REVIEW-004:151` and `fixtures/golden/cep_fcc_benchmark_mapping.json:152-181`.
   - The Jacobian is evaluated at `x = z = 1` for every point (`fcc_dynamic_dae.py:645-652`), and `u_sv`, `F_air` and `T_feed` do not enter ∂g/∂z.
   - Evaluate at a consistent point per grid point.
   - The trajectory loop checks 480 of 481 samples (`:670`).
5. **The Condition 2.3 register section is not merged ahead of the model code.**
   - It appears only in the uncommitted register edit, with the version still `1.3.0` (`PPC-REVIEW-004:6`, `:145-151`). The main checkout's copy lacks it.
   - ADR-0072 Decision 3 requires it merged first.
6. **WM-2 skin recipes are hard-coded in the validation module** (`wm2_fcc_validation.py:142-159`, `:206-218`, `:233-242`).
   - ADR-0071 Ruling 3 puts them in `evaluation/hidden/refinery_a_realism_priors_v2.yaml` with a provenance class. That file has no WM-2 entries.
   - The offsets at `:206-218` are added after integration, so D2 and D3 mostly measure coloured noise, not the DAE.
7. **CI does not reproduce the D3 numbers.**
   - The digest check recomputes from the same file (`tests/test_wm2_fcc_dynamic_dae.py:167-174`), so edited numbers with a recomputed digest pass.
   - Assert the real-vs-real control live, which needs no simulation, and at least seed-1 skin-on D3.
8. **PO-18 wording overstates the check** (`fcc_dynamic_dae.py:741-742`).
   - `dreal4_available_in_env` is a constant, not a probe.
   - "RIGOROUS_INTERVAL_BOUNDS" is endpoint evaluation in floats (`:712-718`).
   - The simplex check at `:724-725` is true for any input, including the mutant.
   - The flash check uses hard-coded K-values for a flash the model does not contain (`:729-737`).
   - Rename the flag to `precheck_passed` and drop "rigorous".
9. **The docstring claims more than the model has** (`fcc_dynamic_dae.py:8-9`).
   - The regenerator has one temperature.
   - CO, O2 and the fractionator are lags to correlations (`:221`, `:225`, `:236`).
   - The pressure equations pull to nominal (`:230`, `:233`).
   - The stripper holdup is decoupled (`:240-241`).
   - The compressor has no surge limit (`:170`).
   - Correct the docstring now. The scope question goes to Hamid.

### Blind pack (`fixtures/golden/wm2_blind_eval_trial_pack.json`)

I read the header and tail only. No label, seed or source string appears.

- **Exact de-blinding.** Real episodes are z-scored rows of the slice committed in the same directory (`wm2_fcc_validation.py:453-454`). Synthetic ones regenerate from the registered seeds.
- **No burn-in.** Synthetic episodes are days 1–6 from exact steady state with all disturbance states at zero (`:455-456`).
- **Base rate disclosed.** `purpose` states the 5/5 split (pack line 14576).
- **Thin boundary test.** The test checks three strings only (`tests/test_wm2_fcc_dynamic_dae.py:193`), and the new canary is not in the v2 marker list (`evaluations/v2_boundary_audit.py:54`).

### Non-blocking

10. `solve_steady_state_mumps` never checks Ipopt's return status (`fcc_dynamic_dae.py:305`).
11. `LogisticRegression(max_iter=500)` is not the default setting (`wm2_fcc_validation.py:319`). The lag-product features at `:301` are unregistered.
12. The skin-off run changes the inputs and the skin together (`:165-174`).
13. The D2 reference spectra (`cep_fcc_benchmark_mapping.json:6-79`) come from segments not in the repository. No slicing script is committed, and the mapping file's own digest is not recorded.
14. Four parameters are unused (`fcc_dynamic_dae.py:94-95`, `:102-103`). The closed-loop branch is untested (`:396-402`).
15. The docstrings say "7-day" and "1,008-row" (`wm2_fcc_validation.py:14`, `:448`). The pack holds 6 days.
16. `scripts/check.sh:164` leaves dependencies unpinned, and `np.trapezoid` needs NumPy 2.

### Confirmed by reading

- **Dependencies.** The imports are CasADi, NumPy, SciPy, scikit-learn, PyArrow and PyYAML. `ipopt.linear_solver` is `mumps` at the only `nlpsol` call (`fcc_dynamic_dae.py:291`). I found no MATLAB, AGPL, GPL or HSL use, but I did not inspect the CasADi wheel's bundled plugins.
- **Thresholds.** Every coded threshold matches the register for A3, A4, B3, C5, C6, D2, D3, PO-16 and PO-17. None is loosened.
- **Slice 1.** The git status snapshot shows only the register and `check.sh` modified. No Slice 1 golden file and no `FORBIDDEN_OBSERVABLE_MARKERS` file is touched.
- **Index 1.** It holds by structure: ∂g/∂z is unit lower triangular.
- **C5 and D3 procedure.** C5 follows Condition 2.2. D3 uses contiguous folds, balanced classes and the five registered seeds.

I could not find the `clear-writing` skill file on disk. I wrote no plan file and saved nothing to project memory, so the calling agent must save this ruling verbatim and add Hamid's delegation words.
