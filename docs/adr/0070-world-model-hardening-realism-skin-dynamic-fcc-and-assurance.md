---
status: Decided
date: 2026-11-29
amends: none
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-11-29-owner-adr0070-world-model-hardening-rulings.md
---

# ADR-0070: Refinery A world model hardening — three-tier realism skin, dynamic `CasADi` FCC core, `SDT` historian, and `Levels A–E` assurance

## Context

Slice 1 (`R4`, `R5`, `WP-8A`, and `WP-8B`) closed at `QUALIFIED_PROVISIONAL` on `main` (`58ad90c`, [ADR-0069](0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md)). The current Refinery A canonical kernel (`generators/world_kernel.py`, `generators/equations.py`) enforces SI mass conservation (`EQ-01..EQ-08`, `5.47e-16` relative residual), deterministic paired RNG, isolated branch forks (`PO-09`), and 22 Sparkplug B OT tags (`fixtures/golden/refinery_a_ot_tags.yaml`).

Four independent research studies reviewed against the Slice 1 codebase identify the remaining gaps that separate an exact steady-state conservation kernel from an operating Gulf Coast conversion refinery:

1. Measurements are too clean: raw meters close identically instead of showing realistic 1–3 percent pre-reconciliation imbalance, sensor bias/drift/lag, online analyzer dead times, and rare BAD/frozen tag faults.
2. Continuous control imperfections and isolated safety systems are absent: the kernel lacks Choudhury `(S, J)` control-valve stiction, poor/oscillating loop mixes (Harris index), an AVEVA-style Exception + Swinging Door Trending (SDT) historian compressor, an ISA-18.2 alarm manager, ASTM `R/2.77` LIMS scatter, and an IEC 61511 Safety Instrumented System (SIS) isolated from the Basic Process Control System (BPCS).
3. FCC dynamics are algebraic rather than two-time-scale: the current 4-lump FCC has no riser–stripper–regenerator heat/pressure coupling (~2 minute riser vs. ~90 minute regenerator response, ~2.1x riser outlet temperature amplification on a slide-valve step).
4. Several popular open-source tools carry commercial-use or runtime traps (`ModelingToolkit.jl v11` AGPL-3.0 index reduction, `DWSIM` GPL-3.0 / archived, `nuXmv` and `UPPAAL` academic-only, `HSL MA57` academic-only, `EMQX >= 5.9` BSL, and `MATLAB`-bound academic repositories).

## Decision

On `2026-11-29`, Hamid Adesokan approved five owner decisions via the Lavish review board, recorded verbatim in [2026-11-29-owner-adr0070-world-model-hardening-rulings.md](answers/2026-11-29-owner-adr0070-world-model-hardening-rulings.md):

1. **Three-tier phased sequencing (`TIER1_THEN_TIER2_THEN_TIER3`):** Build world-model hardening additively on top of closed Slice 1 in three ordered tiers, writing verification checks before implementation code in each tier:
   - **Tier 1 (`WM-1`, L3–L5 Realism Skin & Isolated SIS):** Extend `fixtures/golden/refinery_a_ot_tags.yaml` as the single per-tag contract for sensor noise, bias, random-walk drift, thermowell lag, GC/sulfur analyzer dead times (`4–30 min`), rare frozen/BAD failures, Choudhury `(S, J)` valve stiction, Exception + Swinging Door Trending parameters (`CompDev` 1–2 percent of span, `CompMax` 8 h), and ISA-18.2 alarm limits (`80/15/5` priority mix, `0.5–2` alarms/10 min, `<1` percent flood time outside trips). Implement raw 1–3 percent measured balance mismatch while preserving exact kernel truth, velocity-form PID/cascade/override loops with realistic ~30 percent poor/oscillating loop mix (Harris index), ASTM `R/2.77` LIMS scatter and multi-timestamp approval turnaround, `asyncua` OPC UA DA/A&C + Sparkplug B `NBIRTH`/`NDEATH` outages, correlated `06:00`/`18:00` shift handover logs (human-rounded setpoints) and CMMS work orders, and an isolated IEC 61511 SIS (2oo3 voting, IEC 62881 Cause & Effect matrix, and trip sequence state machines proved in `Z3` and `Quint`).
   - **Tier 2 (`WM-2`, Dynamic FCC Core, F2/F3):** Implement an index-1 DAE FCC complex (axially distributed riser with 5-lump / upgradable 10-lump kinetics and elemental stoichiometry guard `E*nu = 0`, stripper, two-region dense-bed + freeboard regenerator with Arthur CO/CO2 split and afterburn, standpipe/slide-valve pressure balance, main fractionator pumparounds, wet gas compressor surge/speed limits, and ambient-sensitive main air blower). Reproduce the ~2 min riser / ~90 min regenerator heat-balance loop signature (`~2.1x` ROT amplification, loop gain `~0.52`) and validate statistical realism against `CEP-FCC-Benchmark` (MIT).
   - **Tier 3 (`WM-3`, Plantwide Slow Transients & Aging):** Add Ebert–Panchal crude preheat fouling (`8–11 C/yr` furnace inlet drop with scheduled cleanings), hydrotreater/HCU WABT catalyst aging (`1–5 C/1000 h`), FCC equilibrium catalyst (ECAT) makeup/metals decay, tabulated Peng-Robinson properties (`thermo` + `chemicals`), and uncalibrated Equinor Mars/Bakken to 100 percent Southern Green Canyon hold-out crude switches.
2. **Python-first permissive/LGPL dynamic stack (`PYTHON_CASADI_IDAS`):** Standardize Tier 2/3 dynamic unit DAEs and nonlinear MPC on `CasADi` (LGPL-3.0) + `SUNDIALS IDAS` (BSD-3), `thermo` and `chemicals` (MIT) for tabulated Peng-Robinson properties, `CoolProp` (MIT) for pure utility fluids, `Pyomo` + `HiGHS` (BSD/MIT) and `Ipopt` with `MA27`/`MUMPS` for calibration/planning, `asyncua` (LGPL-3.0) + `Eclipse Tahu` (EPL-2.0) + `Mosquitto` (EPL-2.0/BSD-3) for OT protocols, and `Z3` (MIT), `Quint` (Apache-2.0), `Hypothesis` (MPL-2.0), and `dReal4` (Apache-2.0) for formal verification. Explicitly exclude `ModelingToolkit.jl v11` (AGPL-3.0 index reduction), `DWSIM` (GPL-3.0 / archived), `nuXmv`/`UPPAAL` (academic-only), `HSL MA57` (academic-only), `EMQX >= 5.9` (BSL), `InfluxDB 3 Core` (72 h query cap), and `MATLAB`-bound repositories from PPC's runtime stack. Learned latent ML world models (such as `DreamerV3`) stay strictly downstream as agent consumers and never generate Refinery A truth.
3. **Historian compression inside existing stores (`POSTGRES_AND_DELTA_SDT`):** Implement AVEVA-style Exception + Swinging Door Trending compression in Python writing to existing PostgreSQL 17 and Cloudflare R2 Delta/Parquet tables, storing uncompressed canonical truth separately in the hidden boundary (`WP-8B`). Add zero new Docker Compose containers so the portable macOS/Windows workspace stays within the `8,192 MB` RAM cap ([ADR-0067](0067-phase2-volume-r4-live-r5-r2-persistence-visibility-and-portable-docker.md)).
4. **Formal verification (`FV1–FV10`) and five-level acceptance gates (`LEVELS_A_TO_E_WITH_CEP_FCC`):** Gate CI on `Level A` (conservation residuals `<10x` solver tolerance, Method of Manufactured Solutions convergence order within `0.2`, DAE index-1 Jacobian rank checks, zero NaN across Hypothesis cases), `Level B` (steady-state yields/temperatures within design envelopes), and `Level C` (dynamic step gain signs, magnitudes within 20 percent, time constants within 30 percent, including the FCC 2 min / 90 min heat-balance response). Run `Level D` (autocorrelation, spectra, cross-correlation signs, and Classifier Two-Sample Test `AUC < 0.60` against linearly masked MIT `CEP-FCC-Benchmark` data) and `Level E` (ISA-18.2 alarm rates, Harris oscillation mix, ASTM lab scatter, and optional blind engineer panel `<= 60` percent detection) in versioned validation reports.
5. **Preserve locked `ADR-0054` 180 kbpd FCC + HCU flowsheet (`KEEP_ADR0054_HCU_FLOWSHEET`):** Keep Refinery A's locked 180,000 bbl/day nominal FCC + HCU flowsheet (`24` units, `44` streams in `physical_graph.py` and `fixtures/golden/refinery_a_design_basis.yaml`) without adding a delayed coker, protecting Slice 1 Scenario A/B contracts and the physical consistency graph from rework.

## Backward compatibility and scope boundaries

- **Zero mutation to closed Slice 1 evidence:** All Slice 1 golden evidence files (`fixtures/golden/wp4b_*`, `live_slice1_*`, `wp8a_*`, `wp8b_*`, `r5_*`, and `r4_r5_owner_closure_record.json`) stay untouched and byte-identical. Hardening advances `model_release_id` additively per [PPC-PLAN-001 §4](../enterprise-architecture/08-implementation/PPC-PLAN-001_Implementation_Work_Packages_and_Readiness.md).
- **Continued `WP-7` hold:** `WP-7` and specialized `ds-business-process/1.0` ontology binding remain held untouched per [ADR-0064](0064-r4-live-r2-r5-standin-databricks-wp8a-and-quint-ci.md) and [ADR-0069](0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md).
- **Documented engineering priors:** Unplanned trip frequencies, crew-specific shift habits, and vendor compressor/blower curves have thin public data and will be stored explicitly as editable priors in the tag dictionary rather than hidden magic constants.

## Considered options

- **Tier 1 only or Tier 2 first:** Not chosen; Tier 1 delivers the largest realism and formal SIS gain per PR without destabilizing Slice 1 physics, while authorizing Tiers 2 and 3 in one coherent roadmap keeps interfaces aligned.
- **Julia `ModelingToolkit.jl` or pure SciPy:** Not chosen; `MTK v11` introduces AGPL-3.0 index-reduction licensing and a second language boundary, while pure SciPy lacks symbolic Jacobians and IDAS sensitivity integration for stiff FCC DAEs.
- **Adding a dedicated `QuestDB` Compose service:** Not chosen; keeping SDT archives in existing PostgreSQL 17 and R2 Delta preserves the verified `7,936 MB <= 8,192 MB` portable Docker budget.
- **Adding a delayed coker to match the 200 kbpd reference study:** Not chosen; preserving `ADR-0054`'s 180 kbpd FCC + HCU topology avoids breaking all 24 units and Slice 1 scenarios.

## Consequences

- World-model hardening starts cleanly with **Tier 1 (`WM-1`)** focused PRs on top of `main` (`58ad90c`), beginning with the extended tag dictionary schema, measurement/stiction/SDT skin, ISA-18.2 alarm manager, ASTM LIMS, and Z3/Quint isolated SIS proofs.
- Every hardening PR remains commercial-license-clean, backward-compatible with Slice 1 `check.sh`, and verifiable against concrete numerical and statistical acceptance criteria (`Levels A–E`).
