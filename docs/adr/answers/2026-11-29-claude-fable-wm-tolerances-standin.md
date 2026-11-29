# Owner-Delegated Stand-In Ruling — Planned `PO-13`..`PO-20`, `Levels A–E` Starting Tolerances, and `v2` Tag Boundary (`ADR-0071`, 2026-11-29)

- **Authority:** Owner-delegated stand-in (Claude Fable 5.2, under [ADR-0059](../0059-overnight-night-run-delegation-and-standin-authority.md) and [ADR-0063](../0063-fullstack-fastapi-template-perplexity-decider-and-claude-fable-reviewer.md))
- **Owner overnight delegation (chat, `2026-11-29`):**
  > I am about to head to bed. What can you work on as a goal without waiting for me. Can you push through yourself using Fable 5.2 as me
  >
  > anything else betond that that you can deliver without me?
  >
  > /goal go ahead on all of it
- **Reversibility:** Per [ADR-0059](../0059-overnight-night-run-delegation-and-standin-authority.md), Hamid Adesokan may review, amend, or reverse any stand-in item below at any time.

## Questions submitted to Claude Fable 5.2 (stand-in)

1. Rule on the exact planned `PO-13`..`PO-20` register entries in `PPC-REVIEW-004` (mapping `FV1`–`FV5` and `FV8`–`FV10` under `WM-1`, `WM-2`, `WM-3` with status `planned`).
2. Rule on concrete starting numeric thresholds for `Levels A`, `B`, `C`, `D`, and `E` (clarifying solver `rtol`, APMonitor step amplification band, `CEP-FCC-Benchmark` mapped-tag band definition, Harris oscillation window, and raw 1–3 percent imbalance check).
3. Confirm the `v2` observable tag contract (`fixtures/golden/refinery_a_ot_tags_v2.yaml`) + separate hidden realism-prior contract (`evaluation/hidden/refinery_a_realism_priors_v2.yaml`) boundary so Slice 1 `refinery_a_ot_tags.yaml` stays byte-identical and zero realism priors can appear in `observable/`.

## Verbatim stand-in ruling (Claude Fable 5.2, high effort)

*(Copied verbatim from the stand-in's saved ruling file; compared to its short chat summary, headings are one level lower, the owner-number bullet list is folded into one sentence, and the local temporary plan path sentence is omitted.)*

Verdict: `APPROVED_WITH_CONDITIONS`. Register all eight rows below as `planned`. Record the thresholds in Ruling 2 as the starting tolerances. The v2 boundary is confirmed with the conditions in Ruling 3.

### Authority and limits

ADR-0063 passes engineering decisions to the stand-in while Hamid is not supervising the run. ADR-0070 says the starting tolerances "will be proposed and recorded in `PPC-REVIEW-004`", so proposing them is engineering work and inside that scope.

This ruling changes no owner text. The five ADR-0070 decisions stay as written. So do the owner's numbers: `AUC < 0.60`, `<= 60` percent blind-panel detection, the `80/15/5` alarm priority mix, `0.5–2` alarms per 10 minutes, `<1` percent flood time, `CompDev` 1–2 percent of span, `CompMax` 8 h, about 30 percent poor or oscillating loops, and 5–15 percent manual loops. Where this ruling adds a definition to an owner number, the number does not change.

This ruling changes no status. Every new row is `planned`. A row moves to `accepted` or `accepted with conditions` only through the register's review sign-off.

Hamid can reverse any item. Three items are flagged for him at the end.

The stand-in found no record of a 2026-11-29 `/goal` delegation under `docs/adr/answers/`. ADR-0071 must cite ADR-0059 and ADR-0063 as its authority. If the run relies on Hamid's 2026-11-29 words, save them verbatim under `docs/adr/answers/` first, as ADR-0059 requires.

The Lavish board file and the four research studies are not in the repository. The stand-in did not read the APMonitor FCC source or the `CEP-FCC-Benchmark` data. The `FV` descriptions come from ADR-0070 lines 46 to 48. The `WM-2` numbers that depend on those sources are starting values (condition 2.3).

### Ruling 1: planned register entries PO-13 to PO-20

| PO ID | Tier | Board target | Subject |
|---|---|---|---|
| `PO-13` | `WM-1` | `FV1` | Realism skin leaves canonical truth unchanged. Runtime conservation and Hypothesis invariants. |
| `PO-14` | `WM-1` | `FV5` | Isolated SIS 2oo3 voting, Cause & Effect matrix and trip sequences. |
| `PO-15` | `WM-1` | `FV10` | Sparkplug B and OPC UA data-plane state and quality. |
| `PO-16` | `WM-2` | `FV2` | Method of Manufactured Solutions order check. |
| `PO-17` | `WM-2` | `FV3` | DAE index 1 across the operating grid. |
| `PO-18` | `WM-2` | `FV4` | `dReal4` nonlinear Arrhenius and flash bounds. |
| `PO-19` | `WM-3` | `FV8` | Tank certification and crude-switch sequence safety and liveness. |
| `PO-20` | `WM-3` | `FV9` | Output bounds on an optional fast surrogate. |

Append these rows to the `PPC-REVIEW-004` §2 table as written.

| PO ID | Property & governing equation/predicate | Initial & boundary conditions | Valid domain & transitions | Key assumptions | Proposed method | Independent expected result & acceptance criterion | Evidence status |
|---|---|---|---|---|---|---|---|
| `PO-13` | **Realism skin leaves canonical truth unchanged, and measured values obey skin invariants (`WM-1`, `FV1`)** — measured value $= f(\text{truth}, \text{hidden priors}, \text{seeded draws})$; canonical state is not a function of the skin | Verified Slice 1 kernel state; v2 observable tag contract; hidden realism priors; fixed root seed | All v2 tags, every step, skin on and off, any subset of tags enabled | Skin draws use semantic-keyed streams separate from kernel streams (`PO-09`); the skin never writes canonical state | **Hypothesis** (fixed seed, derandomized, at least 200 examples per property) + **deterministic replay diff** | Checkpoint, event and KPI digests are bit-identical with the skin on and off; kernel residual stays $\le 10^{-9}\cdot\max(1\text{ kg}, M_{\text{thru}})$; all priors at zero gives measured = truth within $10^{-12}$ relative; SDT reconstruction error $\le$ `CompDev` and archive gap $\le$ `CompMax`; every frozen or BAD sample carries non-Good quality; a mutant skin that writes canonical state fails the digest check | **planned** |
| `PO-14` | **Isolated SIS 2oo3 voting, Cause & Effect matrix and trip sequences (`WM-1`, `FV5`)** — trip is demanded if and only if at least 2 of 3 voting transmitters are beyond the trip setpoint; a trip latches until the cause clears and an operator resets it | Three transmitters per voted initiator; IEC 62881 Cause & Effect matrix; declared degraded-voting policy for a transmitter with BAD quality | All 8 vote combinations per initiator, with each transmitter fault state; trip, latch, reset and restart transitions | The SIS reads only its own transmitters; the BPCS cannot write SIS state; the Cause & Effect matrix declares the degraded-voting policy | **Z3** (voting truth table, matrix totality, no contradictory effects) + **Quint** (trip sequence state machine) | Z3 returns `unsat` for the negation of each property; Quint invariants hold at a depth of the longest declared sequence plus 2 steps, and never below 8; no trip on 1 of 3; trip on 2 of 3 within the declared response steps; no reset while a cause is active; every trip reaches the safe state within the declared step bound; BPCS state changes never change SIS outputs; a 1oo3 mutant and a no-latch mutant each yield a counterexample | **planned** |
| `PO-15` | **Sparkplug B and OPC UA data-plane state and quality (`WM-1`, `FV10`)** — session order `NBIRTH`, `DBIRTH`, `DDATA`; `seq` increments by 1 modulo 256; the `bdSeq` of an `NDEATH` equals the `bdSeq` of that session's `NBIRTH` | v2 observable tag contract; `asyncua` server; Sparkplug B publisher; quality codes `0x00000000`, `0x40000000`, `0x80000000` | Connect, publish, broker outage, `NDEATH`, rebirth, restart with buffer | Existing `OT-01` to `OT-03` and `OT-DELAY-01` rules stay in force; outage times come from the hidden priors | **Quint** (session state machine) + **Hypothesis** (sequence and quality properties) + **`asyncua` loopback test** | No `DDATA` before `DBIRTH` in a session and none for a tag absent from `DBIRTH`; no gap or repeat in `seq`; quality is one of the three codes and is equal on OPC UA and Sparkplug for the same sample; Bad and Uncertain transitions bypass the deadband; source timestamps do not decrease per tag; zero invented samples during an outage; a mutant that skips `NBIRTH` after reconnect yields a counterexample | **planned** |
| `PO-16` | **Method of Manufactured Solutions order check for the FCC DAE (`WM-2`, `FV2`)** — observed order $p_{\text{obs}} = \log(e_{h}/e_{h/2})/\log 2$ | Manufactured smooth solution with analytic source terms for the riser axial model | Three grids at refinement ratio 2; IDAS `rtol` in $\{10^{-4}, 10^{-6}, 10^{-8}\}$ | IDAS is variable-order, so time accuracy is tested by tolerance and not by fixed-step order | **MMS + grid and tolerance refinement** | $|p_{\text{obs}} - p_{\text{formal}}| \le 0.2$ on the finest grid pair; maximum error falls at least $10\times$ for each $100\times$ tightening of `rtol` and is $\le 10^{-6}$ relative at `rtol` $10^{-8}$; a deliberately wrong source term fails the check | **planned** |
| `PO-17` | **DAE index 1 across the operating grid (`WM-2`, `FV3`)** — $\partial g/\partial z$ is nonsingular for $\dot{x} = f(x,z,u)$, $0 = g(x,z,u)$ | Variables and equations scaled by versioned nominal values; operating grid registered before `WM-2` starts | At least 3 levels on each of feed rate, catalyst circulation, air rate, feed preheat and feed quality (at least 243 points), plus every 60 s sample of each Level C trajectory | The scaling is fixed and versioned | **CasADi symbolic Jacobian + SVD** | Structural rank equals $n_z$; scaled 2-norm condition number $\le 10^{8}$; IDAS consistent initialization converges at every point; a model with one algebraic equation duplicated fails the check | **planned** |
| `PO-18` | **Nonlinear Arrhenius and flash bounds (`WM-2`, `FV4`)** — over the declared box, rate constants are positive and increase with temperature, lump fractions stay in $[0,1]$ with sum 1, and the flash vapor-fraction root is unique in $[0,1]$ | Declared box for riser temperature, regenerator temperature and lump fractions that covers at least the tag `eu_range` values | The whole box, including each face where a lump fraction is 0 | Kinetic constants and box bounds are versioned inputs | **`dReal4`** (δ-complete) | `dReal4` returns `unsat` for the negation of each property at $\delta \le 10^{-3}$; a `delta-sat` answer is a failure; on each face $y_i = 0$ the derivative $dy_i/d\tau \ge 0$; a sign-flipped activation energy yields `delta-sat` | **planned** |
| `PO-19` | **Tank certification and crude-switch sequence safety and liveness (`WM-3`, `FV8`)** | Tank states from the `PO-07` hold and release machine; crude tank lineup; one CDU | Receive, settle, sample, certify, line up, switch, complete, abort | Apalache checks safety, so each liveness property is written as a response within a declared number of steps | **Quint** | No uncertified tank feeds the CDU or dispatch; the CDU has at least one open feed tank at every step of a switch; at most one switch is in progress; a tank does not receive and feed at once unless the lineup declares it; every started switch reaches `COMPLETE` or a safe abort within the declared step bound; a mutant that closes the old tank before the new tank opens yields a counterexample | **planned** |
| `PO-20` | **Output bounds on an optional fast surrogate (`WM-3`, `FV9`)** — applies only if a surrogate is introduced | Surrogate fitted to mechanistic model output inside a declared input box | The whole input box; inputs outside the box | The surrogate never writes canonical truth (`ADR-0070` Decision 2); its outputs are classed `ESTIMATED` | **Z3 or `dReal4`** where the surrogate form allows it, otherwise **interval bounds + Hypothesis** | Yields in $[0,1]$ with sum 1 within $10^{-6}$; temperatures inside tag `eu_range`; error against the mechanistic model $\le 1\%$ of span on average and $\le 2\%$ of span at maximum on a held-out grid; inputs outside the box are refused; if no surrogate ships, the `WM-3` exit report states that `PO-20` was not triggered and the row stays `planned` | **planned** |

Conditions for Ruling 1:

1.1. Register all eight rows now. ADR-0070 requires each tier's rows before that tier's implementation pull request, so early registration is allowed. Re-confirm the `WM-2` rows before the first `WM-2` implementation pull request and the `WM-3` rows before the first `WM-3` one. Re-confirmation may change a cell through a register pull request. It never renumbers a row.

1.2. Do not register `FV6` or `FV7`. ADR-0070 does not list them.

1.3. Each row keeps its mutant or counterexample check. A check that cannot fail proves nothing.

1.4. In `PPC-REVIEW-004`, add ADR-0070 and ADR-0071 to the governing ADRs and raise the version to `1.2.0`. Change no cell of `PO-01` to `PO-12b`.

1.5. `scripts/check_quint.sh` runs at 8 steps by default. Each new Quint spec for `PO-14`, `PO-15` and `PO-19` states its required depth, and the script must run it at that depth or deeper.

### Ruling 2: Levels A to E starting tolerances

Levels A to C gate CI. Levels D and E run in versioned validation reports. All values below are starting tolerances of class `SCENARIO_ASSUMPTION`, except the owner numbers named above.

| ID | Tier | Check | Starting threshold |
|---|---|---|---|
| A1 | `WM-1` on | Kernel mass and element residual per control volume per step | $\le 10^{-9}\cdot\max(1\text{ kg}, M_{\text{thru}})$, unchanged from `PO-02` |
| A2 | `WM-1` on | Canonical digests with the realism skin on and off, same seed | Bit-identical |
| A3 | `WM-2` on | IDAS tolerances for every canonical run | Variables scaled to order 1 by versioned nominal values. `rtol` $10^{-8}$ and `atol` $10^{-10}$ on scaled variables. Level C metrics change $\le 1\%$ when rerun at `rtol` $10^{-10}$. The Slice 1 4-lump ODE keeps `rtol` $10^{-10}$ (ADR-0056). |
| A4 | `WM-2` on | Integrated closure of the dynamic model over any window of 1 h or longer | Total mass and each of C, H and S: $\le 10^{-6}$ of integrated feed. Energy: $\le 10^{-4}$ relative, as in `PO-06`. |
| A5 | `WM-2` on | MMS order | As `PO-16` |
| A6 | `WM-2` on | Index 1 | As `PO-17` |
| A7 | `WM-2` on | Stoichiometry guard $E\nu = 0$ | Exactly 0 in rational arithmetic. Where a coefficient is a float, $\le 10^{-12}$ relative. |
| A8 | `WM-1` on | Determinism | Same seed on the CI reference image gives bit-identical digests. Dynamic trajectories on other platforms agree within $10^{-6}$ of tag span. |
| B1 | `WM-1` on | Slice 1 steady state | `PO-12a` bands still pass. All Slice 1 golden evidence is byte-identical. |
| B2 | `WM-1` | Null skin | With every prior at zero, measured = truth within $10^{-12}$ relative |
| B3 | `WM-2` | Dynamic FCC steady state | Scaled $\lVert\dot{x}\rVert_\infty \le 10^{-8}$. Yields inside ADR-0056 targets. Coke $\le 7.0$ wt%. Riser outlet 480–560 °C and regenerator 650–760 °C (v1 tag ranges). Each product yield within 1.0 wt% absolute of the Slice 1 kernel at nominal feed. |
| C1 | `WM-1` | Thermowell lag and analyzer dead time | Lag step response equals $1 - e^{-t/\tau}$ within $10^{-9}$ of the step at each sample. Dead-time output equals the input moved by the dead time in whole samples, exactly. |
| C2 | `WM-1` | Valve stiction | With $S = J = 0$ the valve position equals the controller output exactly. With $S > 0$ the output matches a hand-computed fixture of at least 20 samples exactly. |
| C3 | `WM-1` | Velocity-form PID | Closed loop on a first-order-plus-dead-time test plant matches an independent reference within $10^{-6}$ of span. Manual-to-auto transfer moves the output $\le 10^{-9}$ of span. The output never leaves its limits. |
| C4 | `WM-1` | SDT compression | Linear reconstruction error $\le$ `CompDev` at every raw sample. No archive gap longer than `CompMax`. |
| C5 | `WM-2` | FCC two-time-scale step | Defined in condition 2.2. $\tau_f$ in 1–4 min, $\tau_s$ in 60–120 min, amplification $A$ in 1.7–2.5, fit $R^2 \ge 0.99$. |
| C6 | `WM-2` | Runtime | A 2 h simulated window with one step finishes in $\le 12$ min wall time on the CI runner, median of 3 runs (10 times real time) |
| D1 | `WM-2` | `CEP-FCC-Benchmark` mapped tags | Mapping table versioned and pinned by digest. At least 6 mapped tags, which include riser outlet temperature and regenerator temperature. |
| D2 | `WM-2` | z-score spectra | Defined in condition 2.4. Band power within 0.5 decade in at least 80 percent of tag-band cells, and within 1.0 decade in every cell. |
| D3 | `WM-2` | Classifier two-sample test | Defined in condition 2.5. `AUC < 0.60` (owner number). |
| E1 | `WM-1` on | Raw plant mass imbalance | Defined in condition 2.6. Median daily imbalance in 1.0–3.0 percent. 95th percentile $\le 5.0$ percent. |
| E2 | `WM-1` on | Alarm rate | Average of `0.5–2` annunciated alarms per 10 min per operator console, outside trip windows (owner number) |
| E3 | `WM-1` on | Alarm flood | Fewer than 1 percent of 10-min bins outside trip windows hold more than 10 alarms (owner number) |
| E4 | `WM-1` on | Alarm priority mix | Configured alarms: low $80 \pm 5$, medium $15 \pm 5$, high $5 \pm 2$ percentage points. A static check on the v2 file, so CI may run it. |
| E5 | `WM-1` on | Loop health from observable data | Defined in condition 2.7. Poor or oscillating share of automatic loops in 20–40 percent. Manual share of all loops in 5–15 percent (owner number). |
| E6 | `WM-1` on | ASTM lab scatter | For each method with at least 200 results, the standard deviation of (lab − truth) divided by $R/2.77$ lies in 0.85–1.15. Results are rounded to the method's reporting resolution. Timestamps are strictly ordered: sampled, received, tested, approved. |
| E7 | `WM-3` | Blind engineer review | `<= 60` percent synthetic detection (owner number). Register the panel protocol and sample size before `WM-3` starts. |

Conditions for Ruling 2:

2.1. Solver tolerance. One tolerance set applies to every canonical dynamic run (A3). The $10^{-9}$ residual applies to the algebraic kernel only. An integrator at `rtol` $10^{-8}$ cannot deliver $10^{-9}$ on integrated balances, so A4 sets $10^{-6}$. If the model cannot reach 10 times real time at this tolerance, ask for a new ruling. Do not loosen the tolerance.

2.2. FCC step test (C5). Start at nominal steady state with all controllers in manual. Step the regenerated-catalyst slide valve by 2 percent and hold for 480 min. Fit $\Delta T(t) = a_f(1 - e^{-t/\tau_f}) + a_s(1 - e^{-t/\tau_s})$ to the riser outlet temperature by least squares. The amplification is $A = (a_f + a_s)/a_f$. The loop gain is $L = 1 - 1/A$. It is the same measurement, so it is reported and not gated separately. The board values agree with each other: $1/(1 - 0.52) = 2.08$. The band 1.7–2.5 for $A$ equals 0.41–0.60 for $L$.

2.3. `WM-2` re-confirmation. Before the first `WM-2` implementation pull request, check B3, C5, D1 and D2 against the APMonitor FCC source and the `CEP-FCC-Benchmark` documentation, and cite both in the register. If the source steps a different input or uses the opposite sign, the source governs and the register is corrected first.

2.4. z-score spectra (D2). The benchmark is linearly masked, so only scale-free statistics compare. Resample both data sets to the benchmark sample interval. Use normal-operation segments only. Standardize each mapped tag per segment. Compute the Welch power spectrum and sum it into octave bands from 1/(8 h) to the Nyquist frequency. A cell is one tag in one band. The cell statistic is $|\log_{10}(P_{\text{PPC}}/P_{\text{benchmark median}})|$.

2.5. Classifier two-sample test (D3). Split by contiguous time blocks in 5 folds, never by random rows, because autocorrelated rows leak across a random split. Balance the classes. Fix the seed. Run logistic regression and gradient-boosted trees from scikit-learn with default settings. The statistic is the mean over folds of $\max(\text{AUC}, 1 - \text{AUC})$. Both classifiers must score below 0.60. The same pipeline must score at least 0.90 on skin-off data. If it does not, the test has no power and the result is void.

2.6. Raw imbalance (E1). For each 24 h production day, the imbalance is $|\sum \text{in} - \sum \text{out} - \Delta\text{inventory}| / \sum \text{in}$ on a mass basis, from measured values before reconciliation, for the whole plant. The kernel truth for the same days must still close to $10^{-9}$. Unit-level imbalance is reported and not gated. White noise cannot produce this result. Noise of 1 percent on 1,440 one-minute samples averages to about 0.03 percent per day. The imbalance must come from the meter bias and drift priors.

2.7. Loop health (E5). The Harris index and oscillation detection are two statistics. Compute both on the control error of each automatic loop over 1,440 consecutive samples at the loop's sample interval. The Harris index is the Desborough–Harris normalized index $\eta = 1 - \sigma^2_{\text{mv}}/\sigma^2_e$, with the loop dead time taken from the hidden loop configuration. A loop is poor at $\eta \ge 0.7$. A loop is oscillating when the regularity of its autocorrelation zero crossings (Thornhill and others, 2003) is above 1.0 over at least 10 intervals. Extend the window if 10 intervals do not fit. Detection must flag at least 80 percent of the loops that the hidden configuration marks poor and at most 10 percent of the loops it marks healthy. If a percentage band holds no whole number of loops, the nearest whole number passes.

2.8. Level D and E runs. Each report uses at least 30 simulated days at nominal operation and 5 seeds that are written in the register before the run. The median across seeds must meet the band. The report shows every seed. A trip window runs from trip initiation to 60 min after it.

2.9. Threshold changes. A threshold changes only through a register pull request that states the old value, the new value and the reason. No pull request may loosen a threshold that it is the first to fail.

### Ruling 3: v2 observable tag contract and hidden realism-prior boundary

The boundary is confirmed. `fixtures/golden/refinery_a_ot_tags_v2.yaml` is the observable contract. `evaluation/hidden/refinery_a_realism_priors_v2.yaml` is the hidden contract. `fixtures/golden/refinery_a_ot_tags.yaml` stays byte-identical.

Conditions for Ruling 3:

3.1. The Slice 1 file keeps SHA-256 `80579952798a6103d3d74afcd873a24d1fb0e66aae91875a05bd68179c567cb4`. The stand-in recomputed this digest in the worktree and it matches. Add a test that asserts it. Every Slice 1 module and test keeps reading the v1 path. Only new `WM-1` code reads the v2 file.

3.2. The v2 file carries `schema_version: "2.0.0"` and a closed list of allowed keys. A test fails on any key outside the list. The list has three families: the v1 keys; historian compression (exception deviation, compression deviation, compression maximum time); and alarms (limit setpoints, priority, alarm deadband, delay timers, operator console). Any other family needs a new ruling.

3.3. All 22 v1 tags appear in the v2 file with identical values for every v1 key. A test asserts this. The v2 file may add tags, which include setpoint, output and mode tags for control loops. Each tag binds to equipment in `refinery_a_design_basis.yaml`, and `scripts/physical_graph.py check` passes.

3.4. The hidden file holds every imperfection recipe: noise, bias, drift, lag, analyzer dead time, stiction $(S, J)$, frozen and BAD fault rates, loop tuning and loop health labels, lab scatter, outage and trip frequencies, and shift habits. Instrument accuracy class and loop tuning constants stay hidden in `WM-1`, because ADR-0070 does not list them as observable. Each prior carries a provenance class and a source.

3.5. The hidden file is committed to Git, because the generator needs it for deterministic CI. This repository and the `pearland-petroleum-hidden` bucket are the hidden side. Realized draws and uncompressed truth series go only to the hidden bucket under `evaluation/hidden/`. The string `evaluation/hidden` is already a forbidden marker (`evaluations/world_export_bundle_v1.py:30`), so an observable payload that names this path fails the existing audit.

3.6. Four mechanical checks enforce zero realism priors in `observable/`. First, the closed key list in 3.2. Second, a test that no observable export builder reads any path under `evaluation/hidden/`. Third, a v2 leak-audit marker list that holds every v1 marker plus `realism_prior` and a canary string stored in the hidden file. Fourth, the existing rule that every hidden upload key starts with `evaluation/hidden/`. Put the v2 marker list in new v2 code. Do not edit `FORBIDDEN_OBSERVABLE_MARKERS`, so Slice 1 audits behave as before.

3.7. The v2 file ships only in a new bundle with a new `model_release_id`. No Slice 1 bundle manifest or evidence file changes.

3.8. Observable data will show the effects of the priors, such as noise and bias in tag values. That is the purpose of the skin. The boundary protects the parameters, not their effects.

3.9. `evaluation/` is a new top-level folder one letter away from `evaluations/`. Add it to the repository structure in `README.md` with one line that states the difference.

### Items flagged for Hamid

1. Alarm rate and tag count. The owner band of `0.5–2` alarms per 10 min is a per-console figure for a console with hundreds of configured alarms. The Slice 1 file has 22 tags. If the v2 contract has fewer than about 150 configured alarms on a console, the band forces each alarm to fire several times a day, which is not realistic. The stand-in rules that E2 is gated only when a console has at least 150 configured alarms. Below that count, the report shows the rate and gates E3 and E4 only. Hamid may prefer a different rule.

2. Repository visibility. ADR-0067 lets agents switch the repository to `PUBLIC` for a section of work. While it is public, the committed hidden priors are readable, as the generator code already is. The export boundary still holds. If Hamid wants the priors private at all times, the file must move to the hidden bucket and CI must fetch it.

3. `WM-2` numbers. B3, C5, D1 and D2 rest on sources the stand-in did not read. Condition 2.3 covers the re-check.
