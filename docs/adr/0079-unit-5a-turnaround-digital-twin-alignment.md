---
status: Decided
date: 2026-12-01
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-01-owner-unit-5a-turnaround-twin-alignment.md
---

# ADR-0079: Unit 5A Diesel Hydrotreater Turnaround Digital Twin Alignment and Public-Private Boundary

## Context

The public turnaround demo repository (`aadehamid/tar-twin-frozen-worklist-demo`, PR `#40`, `main @ 1c3a497`) originally modeled an ungrounded `Unit 200` (`200`-series tags, `TAR-200-2028`, `DEMO-U200-*`) that did not connect to Pearland Petroleum Corporation (PPC) Refinery A (`SITE-REF-A`). Reusing `200`-series tags against `SITE-REF-A` would also collide with PPC Unit `4B` Hydrocracker recycle compressor `K-201` and `LINE-VGO-HCU` transfer pumps `P-201A` and `P-201B` in `fixtures/golden/refinery_a_design_basis.yaml`.

Under PPC's Refinery A canonical design basis and `WM-3` world model ([ADR-0060](0060-physical-model-consistency-graph-and-check-rules.md), [ADR-0069](0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md), [ADR-0078](0078-owner-signoff-po01-through-po12b-and-wm3-staging-turing-record.md)), Unit `5A` is the `60,000 BPSD` Diesel Hydrotreater (`DHT`, `SYNTHETIC`). It is metered by `REFA.DHT.FI_5101.PV` (`0.0` to `80.0 t/day`, `SYNTHETIC`), governed by `EQ-07` hydrogen uptake (`0.0045` wt/wt SR distillate, `0.0160` wt/wt FCC LCO, `SYNTHETIC`) and `WM-3` catalyst WABT aging (`335.0 C` SOR to `385.0 C` EOR at `1.80 C/1000 h`, `ref_sulfur_wt_pct = 1.50 wt%`, `sulfur_sensitivity = 0.20`, `SYNTHETIC`), and linked into `Unit 9` SRU (`250 t/day` sulfur capacity, `SYNTHETIC`).

## Decision

On `2026-12-01`, owner Hamid Adesokan authorized aligning the public turnaround demo to PPC Refinery A Unit `5A` (`TAR-5A-2028`), preserved verbatim in [2026-12-01-owner-unit-5a-turnaround-twin-alignment.md](answers/2026-12-01-owner-unit-5a-turnaround-twin-alignment.md):

1. **Canonical Unit `5A` `510`-series turnaround numbering (`SYNTHETIC`):**
   - Equipment tags use the `510`-series (`E-5101A/B/C`, `R-5101`, `R-5102`, `H-5101`, `C-5101`, `K-5101`, `P-5101A/B`..`P-5106B`, `FL-5101A/B`, `D-5101`..`D-5106`, `A-5101`).
   - Supporting tags use P&ID sheets `510-PID-001`..`510-PID-005`, isolation envelopes `ENV-510-01`..`ENV-510-06` (`112` boundary valves, `SYNTHETIC`), CMMS functional locations `REFA-U5A-*`, and work requests `WR-5A-0001`..`WR-5A-0200`.
   - This contract tag set avoids any collision with PPC Unit `4B` (`K-201`) and `LINE-VGO-HCU` (`P-201A`, `P-201B`). Neighboring Refinery A units (`4A` FCC, `4B` HCU `K-201`, `5C` Reformer) act only as out-of-scope matcher traps in the public demo.
2. **Read-only process basis, `WM-3` WABT aging, and Pyomo LP ULSD-cap outage proxy (`DERIVED`):**
   - `tar-twin-frozen-worklist-demo` consumes Unit `5A` parameters read-only from `fixtures/golden/refinery_a_design_basis.yaml`, `fixtures/golden/refinery_a_ot_tags.yaml`, and the SHA-256-pinned `generators/wm3_plantwide_aging.py` (`HydroprocessingWABTConfig` for `unit_id="5A"`).
   - Over a `26,700 h` run (`SCENARIO_ASSUMPTION`), `WM-3` predicts `383.06 C` WABT (`DERIVED`) at reference `1.50 wt%` sulfur and `382.10 C` WABT (`DERIVED`) at the demo's `1.35 wt%` feed sulfur (`SCENARIO_ASSUMPTION`), approaching the `385.0 C` EOR limit.
   - `intelligence/optimization/planning_lp.py` (Pyomo + HiGHS) models site-level ULSD production rather than an explicit Unit `5A` capacity variable. To estimate daily lost profit opportunity (LPO) read-only without changing `planning_lp.py`, the demo uses a ULSD-cap outage proxy (`demand_ulsd_max_bpd = 17,200`, matching the `40,000 BPSD * 0.430` HCU ULSD ceiling, `SCENARIO_ASSUMPTION`): baseline gross margin `$2,386,300/day` (`demand_ulsd_max_bpd = 85,000`, `DERIVED`) minus capped margin `$407,240/day` (`DERIVED`) equals `$1,979,059/day` (`DERIVED`). Across the `28`-day planned turnaround (`SCENARIO_ASSUMPTION`), cumulative proxy LPO is `$55,413,652` (`DERIVED`), shown alongside the unvalidated `$2,000,000/day` workshop placeholder (`SCENARIO_ASSUMPTION`).
3. **Hybrid synthetic artifact generation split (`SYNTHETIC`):**
   - Public demo artifact generation follows decision `D18` in `tar-twin-frozen-worklist-demo/docs/decisions.md`: deterministic Python generates structured scenario JSONs, pyDEXPI XMLs, fixtures, and `manifest.json`, while Kimi K3.1 Pro generates visual P&ID SVGs and unstructured emails and PDFs grounded in those JSONs.
4. **Public-private repository boundary preserved:**
   - `aadehamid/pearland-petroleum-corporation` stays private (`isPrivate=true`) and remains the sole system of authority for enterprise world models, hidden R2 answer keys, and formal verification artifacts.
   - `aadehamid/tar-twin-frozen-worklist-demo` stays public and holds only synthetic Unit `5A` turnaround demo data, with zero private PPC credentials, hidden R2 keys, real company names, real refinery sites, or personal data.
   - Frozen `ADR-0069` artifacts (`fixtures/golden/refinery_a_ot_tags.yaml`, `evaluations/world_export_bundle_v1.py`, and historical R4/R5 closure files) remain untouched byte for byte.

## Consequences

- `generators/wm3_plantwide_aging.py` stays byte-identical to its committed `WM-3` validation digest (`8ea41f03...`), while `tests/test_unit5a_turnaround_twin_interface.py` reads the live `unit_id="5A"` `HydroprocessingWABTConfig` directly from its AST.
- `tests/test_unit5a_turnaround_twin_interface.py` runs inside `scripts/check.sh` and pins Unit `5A` design basis (`60,000 BPSD`, `EQ-07` H2 uptake), `REFA.DHT.FI_5101.PV` (`0.0..80.0 t/day`) against AGO design-basis density (`SG * 999.016 kg/m3`), live `HydroprocessingWABTConfig` (`335.0 C` to `385.0 C` at `1.80 C/1000 h`, `383.06 C` at `1.50 wt%` ref S and `382.10 C` at `1.35 wt%` demo S), contract tag disjointness from PPC `K-201` and `P-201A`/`P-201B`, and live Pyomo + HiGHS LP baseline (`$2,386,300/day`), ULSD-cap proxy (`$407,240/day`), and margin delta (`$1,979,059/day`).
- Any future change to PPC Unit `5A` design basis, `REFA.DHT.FI_5101.PV`, `generators/wm3_plantwide_aging.py` Unit `5A` config, or `planning_lp.py` ULSD economics will surface drift in PPC CI.
- **2026-12-04 note (amended by [ADR-0081](0081-unit5a-v1-bundle-contract.md)):** Under the follow-on Step 2 to Step 5 implementation PRs, PPC becomes the single upstream author of the `unit5a-v1/` plant, OT, and context bundle (`pydexpi==2.1.0`, `143` instruments, `30` PSVs, `ot/unit5a-ice-mapping.yaml`, and `18` observable documents under `timestamp_basis: "logical"`), while `tar-twin-frozen-worklist-demo` consumes a committed read-only snapshot under `data/upstream/unit5a-v1/` and retains its five interactive SVGs in `data/scenario/dexpi/`.
- **2026-12-05 note (amended by [ADR-0082](0082-ppc-root-world-model-sibling-coherence-and-visibility.md)):** Lifts the blanket private-only GitHub repository rule during `/goal` runs after a pre-public audit while preserving `ADR-0067`'s return-to-`PRIVATE` rule at the end of a section and keeping `pearland-petroleum-hidden` restricted, and codifies PPC as the root world model across all sibling capability repositories.
