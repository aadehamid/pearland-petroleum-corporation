# Downstream refining fault frequencies, severities, and tag-naming defect rates

This report compiles numeric fault frequencies, severities, durations, and tag-naming defect rates for calibrating the five messiness categories and six tag-naming variation classes locked in [issue #223](https://github.com/aadehamid/pearland-petroleum-corporation/issues/223). It extracts existing values from PPC, TAR, and Backcasting code, gathers published industry and standards ranges, and flags every parameter where public primary numbers are missing or proprietary so ticket [#235](https://github.com/aadehamid/pearland-petroleum-corporation/issues/235) can mark those values explicitly as `SCENARIO_ASSUMPTION` or `ESTIMATED`.

Every quantitative entry carries one of four provenance labels:

- `Measured local code` indicates a numeric constant, parameter, or rule extracted directly from PPC, `tar-twin-frozen-worklist-demo`, or `downstream-backcasting`.
- `Primary industry/standards source` indicates a published standard, regulation, peer-reviewed paper, or first-party database summary.
- `Secondary summary` indicates a published benchmark or trade summary whose underlying raw dataset is paywalled or proprietary.
- `Missing / proprietary` indicates that no public primary rate was verified in this pass, so `#235` should label the chosen value `SCENARIO_ASSUMPTION` or `ESTIMATED`.

All PPC numeric priors extracted in section 1 are synthetic scenario assumptions unless stated otherwise. Never present PPC synthetic data as observed data from a real company.

## Summary of calibration gaps and local discrepancies

Five concrete discrepancies and gaps stand out for `#235`:

1. `generators/lims_and_ops.py` sets `repeat_threshold: int = 3` as the default CMMS alarm-repeat trigger, whereas `evaluation/hidden/refinery_a_realism_priors_v2.yaml` sets `cmms_trigger_alarm_count: 5`.
2. `evaluation/hidden/refinery_a_realism_priors_v2.yaml` sets `ASTM_D5191` reproducibility `R` to `0.4` psi, while published ASTM D5191 precision gives `0.23` psi (250 mL container) or `0.01014 * (DVPE + 23.2)` psi (`0.30` psi at `6.4` psi DVPE, up to `0.38` psi at high vapor pressure) for 1 L containers.
3. PPC's E1 acceptance band (`1.0-3.0%` median daily raw plant mass imbalance, `<= 5.0%` p95) is two to six times larger than Energy Institute HM 31's `0.35-0.55%` monthly refinery unaccounted-for (UAF) loss range. That gap is consistent with raw unreconciled daily meter totals versus reconciled monthly loss accounts, so `#235` should state both scopes separately.
4. `tar-twin-frozen-worklist-demo/jobs/scenario/worklist.py` models `+5,180` hours of approved late adds and `-1,160` hours of approved deletes (net `+4,020` hours, or `+3.39%` of the `118,500`-hour baseline). AP-Networks reports `19%` industry-average scope growth (`7-8%` top quartile) from scope freeze through execution.
5. PPC's `control_loops` YAML sets `10%` manual (`1/10`) and `30%` poor/oscillating (`3/10`). Desborough and Miller (2002) reported `36%` open-loop or manual and `32%` fair or poor across about `26,000` loops, and Bialkowski (1992) cited in Choudhury et al. (2005) reported about `30%` oscillatory due to valve problems.

## Existing PPC, TAR, and Backcasting starting priors

All values in this section are labeled `Measured local code`. They represent current synthetic priors, not real plant observations.

### OT, sensor, control loop, and SIS priors

Sources inspected: `generators/realism_skin.py` and `evaluation/hidden/refinery_a_realism_priors_v2.yaml` (47 tag priors, 10 control loops, 4 SIS functions, Sparkplug outage config, and 8 WM-2 FCC measurement skin specs).

| Parameter | Current value | Scope / unit | Provenance |
|---|---|---|---|
| Crude feed meter static bias | `+1.15%` | `plant_meter_balance_priors` | Measured local code (`SCENARIO_ASSUMPTION`) |
| Product meter static bias | `-0.75%` | `plant_meter_balance_priors` | Measured local code (`SCENARIO_ASSUMPTION`) |
| Plant meter daily drift sigma | `0.35%` | per day, `plant_meter_balance_priors` | Measured local code (`SCENARIO_ASSUMPTION`) |
| E1 median daily raw imbalance acceptance band | `1.0-3.0%` | median across 5 seeds, `>= 30` days | Measured local code (`realism_skin.py`) |
| E1 p95 daily raw imbalance ceiling | `<= 5.0%` | p95 across 5 seeds | Measured local code (`realism_skin.py`) |
| Flow tags (10 tags: `FI_*`) | noise `0.65%` span, bias `+/-0.9%` span, drift `0.015%` span/day, tau `3.0` s | `tag_priors` | Measured local code (`SCENARIO_ASSUMPTION`) |
| Pressure, level, speed, vibration tags (11 tags) | noise `0.2%` span, bias `+/-0.15%` span, drift `0.005%` span/day, tau `5.0` s | `tag_priors` | Measured local code (`SCENARIO_ASSUMPTION`) |
| Temperature tags (4 tags: `TI_*`) | noise `0.25%` span, bias `+/-0.3%` span, drift `0.008%` span/day, tau `25.0` s | `tag_priors` | Measured local code (`SCENARIO_ASSUMPTION`) |
| Online analyzer `REFA.FCC.AI_4005.PV` | noise `0.8%` span, bias `-0.4%` span, drift `0.02%` span/day, dead time `300` s, hold `300` s | `tag_priors` | Measured local code (`SCENARIO_ASSUMPTION`) |
| Online analyzer `REFA.DHT.AI_5102.PV` | noise `0.8%` span, bias `+0.4%` span, drift `0.02%` span/day, dead time `1,800` s, hold `900` s | `tag_priors` | Measured local code (`SCENARIO_ASSUMPTION`) |
| BPCS internal registers (20 `.SP`/`.OP` tags) | zero noise, bias, drift, and faults | `tag_priors` | Measured local code (`SCENARIO_ASSUMPTION`) |
| Recalibration reset interval | `180` days | all 47 tags | Measured local code (`SCENARIO_ASSUMPTION`) |
| Frozen fault rate (27 field tags) | `0.4` events/year per tag; duration `5-29` steps (`integers(5, 30)`) | `QUALITY_UNCERTAIN` (`0x40000000`), 60 s cadence | Measured local code (`realism_skin.py`, YAML) |
| Bad-signal fault rate (27 field tags) | `0.5` events/year per tag; duration `3-14` steps (`integers(3, 15)`) | `QUALITY_BAD` (`0x80000000`), clamped to `eu_min` | Measured local code (`realism_skin.py`, YAML) |
| Spike fault rate (27 field tags) | `1.2` events/year per tag; magnitude `+/-8%` of span | 1 sample spike, `QUALITY_UNCERTAIN` only if clamped | Measured local code (`realism_skin.py`, YAML) |
| Control loop modes (10 loops) | `8` AUTO, `1` CASCADE, `1` MANUAL (`10%`) | `control_loops` | Measured local code (`SCENARIO_ASSUMPTION`) |
| Control loop stiction (`3/10` poor/oscillating) | `LOOP-FCC-O2` `(S=5.0%, J=2.0%)`; `LOOP-CDU-FLASH` `(S=4.0%, J=2.5%)`; `LOOP-FCC-WGC-P` `(S=3.5%, J=3.0%)` | Choudhury two-parameter model | Measured local code (`SCENARIO_ASSUMPTION`) |
| E5 acceptance bands | `5-15%` manual, `20-40%` poor/oscillating, recall `>= 0.80`, FP `<= 0.10`, output rail `< 5.0%` | `realism_skin.py` | Measured local code |
| SIS unplanned trips | `1.5` trips/year across `4` `2oo3` SIFs | `sis_config` | Measured local code (`SCENARIO_ASSUMPTION`) |
| Sparkplug edge outages | `4.0` outages/year; duration `120-900` s (`2-15` min) | `sparkplug_outage_priors` | Measured local code (`SCENARIO_ASSUMPTION`) |
| Shift handover and rounding | `06:00` and `18:00` `America/Chicago`; pause `30-60` min; setpoint step `0.5` EU (`50` bbl/h CDU flow in `lims_and_ops.py`) | `shift_and_cmms_priors`, `lims_and_ops.py` | Measured local code (`SCENARIO_ASSUMPTION`) |
| CMMS repeat-alarm trigger | `5` alarms in YAML vs `3` default in `generate_correlated_cmms_work_orders()` within `86,400` s (`+900` s creation delay) | discrepancy flagged | Measured local code |
| WM-2 FCC 10-min skin noise/drift (8 tags) | noise `0.0005%` to `0.22%` span; drift `0.003%` to `0.04%` span/day | `wm2_fcc_campaign_priors` | Measured local code (`SCENARIO_ASSUMPTION`) |

Note that `realism_skin.py` does not yet inject multi-day historian outages, DST duplicate/skip hours, or temporal tag renames. Those behaviors are locked for v2 in `#223` and need new calibration parameters in `#235`.

### Lab, LIMS, and document-timeline priors

Sources inspected: `generators/lims_and_ops.py`, `evaluation/hidden/refinery_a_realism_priors_v2.yaml`, and `evaluations/j09_lot44_timeline.py`.

| Method / artifact | Value | Detail | Provenance |
|---|---|---|---|
| `ASTM_D2699` (gasoline RON) | `R = 0.7` RON, res `0.1`, TA `45-180` min, retest `3%` | `sigma = R / 2.77` (`0.253` RON) | Measured local code (`SCENARIO_ASSUMPTION`) |
| `ASTM_D5191` (gasoline RVP) | `R = 0.4` psi, res `0.05`, TA `30-120` min, retest `2%` | `sigma = R / 2.77` (`0.144` psi) | Measured local code (`SCENARIO_ASSUMPTION`) |
| `ASTM_D5453` (ULSD sulfur) | `R = 3.3` ppmw, res `0.1`, TA `40-150` min, retest `3%` | `sigma = R / 2.77` (`1.191` ppmw) | Measured local code (`SCENARIO_ASSUMPTION`) |
| `ASTM_D613` (ULSD cetane) | `R = 4.3` CN, res `0.1`, TA `90-240` min, retest `4%` | `sigma = R / 2.77` (`1.552` CN) | Measured local code (`SCENARIO_ASSUMPTION`) |
| Retest outlier scale and gap | `err_scale = 2.2`, restart delay `+5` min | `lims_and_ops.py` monotonic `sampled < received < tested < approved` | Measured local code |
| Turnaround stage split | receive `15-30%`, test `45-65%`, approve remainder | fractions of total TA | Measured local code |
| `j09_lot44_timeline.py` receipt delivery | `S2-M1`: `500` bbl; ERP `+5` min (`08:05Z`), ECE `+10` min (`08:10Z`), Operator no receipt (`UNRESOLVED`) | `effective=08:00Z` | Measured local code |
| `j09_lot44_timeline.py` assay restatement | `S2-P1` Hold (`recorded=09:00Z`, `published=09:20Z`, `delivered=09:30Z`); `S2-P2` Release (`recorded=12:00Z`, `published=12:30Z`, `delivered=13:00Z`) | `+4` h restatement lag (`09:00Z` to `13:00Z`) | Measured local code |
| `j09_lot44_timeline.py` restated PDF | `S2-DOC-PDF-1`: `recorded=13:05Z`, `published=13:10Z`, `delivered=13:15Z`, `indexed=13:16Z` | minimum `>= 1` min index lag enforced | Measured local code |

### Commercial, logistics, and finance priors (J29 rehearsal)

Source inspected: `evaluations/j29_customer_delivery.py` (single deterministic June 2026 ULSD split-delivery rehearsal, no population failure rates).

| Parameter | Current value | Detail | Provenance |
|---|---|---|---|
| Order and split load size | `400` bbl order split `200 + 200` bbl (short variant `200 + 120` bbl) | truck capacity `220` bbl, payload `29,000` kg, `min_transit_minutes = 45` | Measured local code (`SCENARIO_ASSUMPTION`) |
| Agreed vs invoiced price | `$105.00/bbl` agreed (`10,500` cents), `$107.50/bbl` invoiced (`10,750` cents) | `$2.50/bbl` overbilling dispute (`$1,000` on `400` bbl) | Measured local code (`SCENARIO_ASSUMPTION`) |
| Cost and shortfall penalty | `$89.00/bbl` cost; `$6.50/bbl` shortfall penalty | `CUST-07` aligned | Measured local code (`SCENARIO_ASSUMPTION`) |
| Freight and waiting charges | `$400` freight/load; `$0` wait load 1, `$95` wait load 2 | `WAITING_LOAD_2_CENTS = 9_500` | Measured local code (`SCENARIO_ASSUMPTION`) |
| Lab delivery lag and retry | `lag = 2` min; sample 1 `07:00` to `08:02` (`62` min), sample 2 `08:25` to `10:38` (`133` min, vs `09:00` due) | `pending` notice at `09:02`, conditional retry proposal at `09:06` for `11:00` | Measured local code (`SCENARIO_ASSUMPTION`) |
| Invoice, dispute, credit, payment | Invoice day 15 `14:00`; dispute day 16 `08:20`; credit memo day 17 `10:00`; payment day 21 `13:10` | `6`-day invoice-to-cash with dispute | Measured local code (`SCENARIO_ASSUMPTION`) |

### Maintenance and turnaround worklist priors (Unit 5A)

Source inspected: `tar-twin-frozen-worklist-demo/jobs/scenario/worklist.py` (`200` candidate work requests, `28`-day planned duration, `$22M` target budget, baseline scaled to `~118,500` hrs / `~$27.9M`).

| Class / defect | Count | Share of 200 WRs | Detail | Provenance |
|---|---|---|---|---|
| Clean tag | `80` | `40.0%` | exact canonical equipment tag | Measured local code |
| Tag variant (4 mangling modes) | `60` | `30.0%` | drop hyphen, space-for-hyphen, `510-` prefix, hyphen before suffix letter | Measured local code |
| Area or unit general | `14` | `7.0%` | `7` with `true_tag = "none"`, `7` area-general | Measured local code |
| Sibling names | `14` | `7.0%` | descriptive parallel-equipment phrase | Measured local code |
| Misspelled or shorthand description | `12` | `6.0%` | abbreviated text (for example `fd eff exch mid shll bdl`) | Measured local code |
| Process context | `8` | `4.0%` | topological phrase (for example upstream of charge heater) | Measured local code |
| Known alias | `6` | `3.0%` | local plant nickname (for example `charge pump south`) | Measured local code |
| Wrong unit or retired tag | `4` | `2.0%` | `E-4101B` (Unit 4A), `K-201` (Unit 4B), `E-5099` (retired), `PSV-5099` (retired) | Measured local code |
| Text with instruction injection | `2` | `1.0%` | adversarial prompt-injection text inside description | Measured local code |
| Genuine duplicate pairs | `9` pairs (`18` WRs) | `9.0%` of WRs | cross-department duplicates (for example `inspection` vs `fixed_equipment`) | Measured local code |
| Shared-cost clusters | `16` clusters | n/a | `7` scaffold, `6` isolation, `3` access | Measured local code |
| Capital tie-in missing IFC past T-18 | `1` of `4` | `25.0%` of tie-ins | `D-5102` `missing_ifc_warning` | Measured local code |
| Late scope adds (T-9 to T-1) | `18` approved | `+5,180` hrs (`+4.37%`) | plus `1` live walkthrough add (`+140` hrs) | Measured local code |
| Late scope deletes (T-9 to T-1) | `6` approved | `-1,160` hrs (`-0.98%`) | net delta `+4,020` hrs (`+3.39%`) | Measured local code |
| Late scope rejected | `5` rejected | `1,120` hrs | discretionary or missing IFC | Measured local code |

### Prior research and Backcasting consumer notes

From `docs/research/downstream-realworld-messiness.md` (branch `research/downstream-realworld-messiness`), the existing numeric anchors are:

- AP-Networks Turnaround Database (`>1,350` events): more than two-thirds (`>66%`) exceed planned cost and schedule by `10%` or trip after startup; `40%` exceed by `>30%`; average post-freeze scope growth is `19%`.
- Pipeline nomination lead times: `15-25` days before the operating month on Buckeye and Colonial (`Primary industry/standards source` via carrier tariffs cited in that report).
- Marine demurrage contractual time bar: commonly `90` days from completion of discharge.

`downstream-backcasting` (`docs/history/README.md`, `docs/registers/acceptance.csv`, `docs/lot44.md`) contains no standalone fault-frequency priors. It operates as a verification consumer enforcing population coverage, duplicate-key separation, cutoff isolation, and explicit measurement-basis checks (`Measured local code`).

## Primary industry frequency and severity ranges

### Category 1: OT and historian faults

| Fault / parameter | Industry range or benchmark | Source | Provenance |
|---|---|---|---|
| Control loops in manual / open loop | `~36%` of `~26,000` continuous-process PID loops (manual or output stuck at limits) | Desborough & Miller (2002), Honeywell Hi-Spec Solutions, CPC VI | Primary industry/standards source |
| Control loops performing fair or poor | `~32%` of `~26,000` PID loops | Desborough & Miller (2002) | Primary industry/standards source |
| Oscillatory loops caused by valve problems (stiction/deadband) | `~30%` of industrial loops | Bialkowski (1992), cited in Choudhury, Thornhill & Shah (2005), *Control Engineering Practice* 13(5):641-658 | Primary industry/standards source |
| Pressure transmitter hardware failure rate | `0.42` failures per `10^6` h (`~0.0037`/yr) to `~10` per `10^6` h (`~0.088`/yr) depending on boundary and service severity; SINTEF PDS/OREDA typical `lambda_DU` sits around `0.5-3.0 x 10^-6`/h (`0.0044-0.026`/yr) | OREDA / SINTEF PDS handbook summaries | Secondary summary (full OREDA tables are proprietary) |
| Refinery UAF hydrocarbon loss (reconciled monthly) | `0.35-0.55%` of crude throughput; normal distribution mean `~0.47%`, SD `~0.12%` | Energy Institute HM 31 summaries ([energyinst.org](https://www.energyinst.org/technical/publications/topics/hydrocarbon-management/hm-31.-guide-to-hydrocarbon-management-in-petroleum-refinery-operations)) | Secondary summary (HM 31 PDF is paywalled) |
| Refinery volumetric processing gain (distinct from UAF) | `5-7%` liquid volume expansion (EIA reports `-5.9%` to `-6.5%` negative yield item) | U.S. EIA ([eia.gov](https://www.eia.gov/)) | Primary industry/standards source |
| Tag-level frozen, bad-signal, and spike rates (software/DCS, non-hardware) | No public primary refinery rate covering transient EMI spikes or PLC freeze counts | Not found in public OREDA/IEEE summaries | Missing / proprietary (`SCENARIO_ASSUMPTION`) |
| Multi-day historian outage frequency and duration | No public primary refinery benchmark for archive downtime frequency or duration | Not found in public AVEVA/PI sources | Missing / proprietary (`SCENARIO_ASSUMPTION`) |
| DST duplicate (fold) and skipped (gap) hours | Exactly `1` skipped hour (spring forward, `23`-h local day) and `1` repeated hour (fall back, `25`-h local day) per year in `America/Chicago`; PI Data Archive stores UTC natively so anomalies occur in local-time reporting, ETL, or misconfigured interface OS nodes | AVEVA PI Data Archive documentation and IANA tzdata (`America/Chicago`) | Primary industry/standards source |

Observation on transmitter rates: PPC's software-level `frozen_fault_rate_per_year = 0.4` and `bad_fault_rate_per_year = 0.5` are roughly 5x to 100x higher than OREDA hardware-only `lambda_DU` values (`0.004-0.09`/yr). That is defensible only if PPC defines them as combined operational disturbances (plugged impulse lines, calibration isolation, wiring/interface drops, and instrument maintenance), not permanent hardware replacements. `#235` should document that distinction explicitly.

### Category 2: Lab and quality defects

All repeatability (`r`) and reproducibility (`R`) formulas below represent the `95%` confidence difference limit ("one case in twenty"), so standard deviation is `sigma_r = r / 2.77` and `sigma_R = R / 2.77`.

| Test method | Property | Repeatability `r` | Reproducibility `R` | Primary reference | Provenance |
|---|---|---|---|---|---|
| ASTM D5453 | Total sulfur (`X < 400` mg/kg) | `0.1788 * X^0.75` (`1.01` at `10` ppmw; `1.36` at `15` ppmw) | `0.5797 * X^0.75` (`3.26` at `10` ppmw; `4.42` at `15` ppmw) | ASTM D5453 / RR:D02-1547 | Primary industry/standards source |
| ASTM D5453 | Total sulfur (`X >= 400` mg/kg) | `0.02902 * X` | `0.1267 * X` | ASTM D5453 / RR:D02-1547 | Primary industry/standards source |
| ASTM D5191 | Vapor pressure DVPE (`2.5-14.9` psi) | `0.13` psi constant (`0.90` kPa), or `0.00807 * (DVPE + 23.2)` (`0.24` psi at `6.4` psi) | `0.23` psi (`1.58` kPa) for `250` mL; `0.01014 * (DVPE + 23.2)` (`0.30` psi at `6.4` psi; `0.26-0.38` psi range) for `1` L | ASTM D5191 / RR:D02-1260, RR:D02-1286; 40 CFR 1090.1360 | Primary industry/standards source |
| ASTM D2699 | Gasoline RON (`90.0-100.0`) | `0.2` RON | `0.7` RON (note some summaries cite `1.0-1.4` outside standard band/altitude) | ASTM D2699 / RR:D02-1383 | Primary industry/standards source |
| ASTM D613 | Diesel cetane number (`40 / 44 / 48 / 52 / 56` CN) | `0.8 / 0.9 / 0.9 / 0.9 / 1.0` CN | `2.8 / 3.3 / 3.8 / 4.3 / 4.8` CN | ASTM D613 Table 2 / RR:D02-1879 | Primary industry/standards source |
| ASTM D93 | Flash point, Proc. A (distillates) | `0.029 * T_C` (`1.51` C at `52` C; `1.79` C at `61.8` C) | `0.071 * T_C` (`3.69` C at `52` C; `4.39` C at `61.8` C) | ASTM D93 / RR:S15-1008 | Primary industry/standards source |
| ASTM D2500 | Cloud point (distillates) | `2` C (`4` F) | `4` C (`8` F) | ASTM D2500 | Primary industry/standards source |
| ASTM D86 | Distillation Group 4 (diesel) | Slope-dependent (`~1-2` C near T50; wider at IBP/FBP) | Slope-dependent (wider at FBP, often `3-6` C+) | ASTM D86 / RR:D02-1694 | Secondary summary (exact tables behind ASTM paywall) |
| Lab turnaround lag | Standard vs rush sample cycle | No single cross-refinery primary distribution; varies by automated vs engine test | n/a | Not standardized publicly | Missing / proprietary (`ESTIMATED`) |
| Lab retest rate | Out-of-control or borderline retests | No public primary refining benchmark found | n/a | Not found | Missing / proprietary (`SCENARIO_ASSUMPTION`) |
| Restated CoA / mislabeled sample rate | Conflicting email CoA or wrong-tank sample | No public primary refining benchmark found | n/a | Not found | Missing / proprietary (`SCENARIO_ASSUMPTION`) |

Also note U.S. EPA `40 CFR 1090.1360` and `1090.1365` (`ecfr.gov`) establish ASTM D5191 as a referee procedure for gasoline RVP and require alternative procedures to demonstrate between-methods reproducibility `R_xy` within `75%` of the referee procedure (`Primary industry/standards source`).

### Category 3: Commercial, logistics, and finance exceptions

| Exception / metric | Industry range or benchmark | Source | Provenance |
|---|---|---|---|
| Duplicate or erroneous AP disbursements | Median `1.5%` of total annual disbursements; top performers `0.8-1.0%`; bottom performers `2.0-2.5%` | APQC Open Standards Benchmarking (summaries via NextProcess, Ramp, CloseWork) | Secondary summary (raw APQC dataset is member-only) |
| Actual duplicate invoice payments (narrow subset) | `0.1-0.5%` of invoices/payments; `$120-$500` rework cost per incident | IOFM summaries (via DigiParser) | Secondary summary |
| General incoming invoice errors | `1-4%` (up to `8%` in less optimized AP shops) | IOFM benchmark summaries ([iofm.com](https://www.iofm.com/)) | Secondary summary |
| Invoice exception rate (manual touch / mismatch) | `18.4%` average (2025); `9%` (2024) to `11.1%` Best-in-Class | Ardent Partners *State of ePayables* (2024, 2025) | Primary industry/standards source (report highlights) |
| First-time error-free invoice processing | Median `~92%` | APQC ([apqc.org](https://www.apqc.org/)) | Secondary summary |
| Occupational fraud loss context (not pure error) | `~5%` of annual revenue across all schemes (includes billing fraud) | ACFE *Report to the Nations* | Primary industry/standards source |
| Demurrage contractual time bar | Typically `90` days (sometimes `60` days) from completion of discharge; `30`-day notification common; missing SOF/NOR extinguishes claim | ASBATANKVOY / SHELLVOY / BPVOY riders, West of England P&I, Skuld, Veson | Primary industry/standards source |
| Demurrage claim rate (% of tanker voyages) | Proprietary to charterers and oil majors; no public primary rate found | Not found | Missing / proprietary (`SCENARIO_ASSUMPTION`) |
| Split multi-compartment rack load rate | Operational norm in road bulk distribution (SAP TD), no public percentage of loads found | SAP IS-Oil TD documentation confirms mechanism only | Missing / proprietary (`SCENARIO_ASSUMPTION`) |
| Negative-quantity eBOL reversal rate | Supported explicitly in PIDX 5.02 BOL guidelines; no public frequency published | PIDX 5.02 guidelines confirm mechanism only | Missing / proprietary (`SCENARIO_ASSUMPTION`) |
| Floating-price true-up, accrual, and dispute rates | Standard in SAP CPE / differential invoicing; no public percentage of invoices found | SAP S/4HANA CPE docs confirm mechanism only | Missing / proprietary (`SCENARIO_ASSUMPTION`) |

### Category 4: Maintenance and turnaround worklist messiness

| Metric | Industry range or benchmark | Source | Provenance |
|---|---|---|---|
| Turnaround cost/schedule overrun `>10%` or startup trip | `>66%` (more than two-thirds) of `>1,350` STO events | AP-Networks Turnaround Database | Secondary summary (vendor white paper over proprietary DB) |
| Severe turnaround overrun/delay `>30%` | `40%` of events | AP-Networks Turnaround Database | Secondary summary |
| Post-freeze scope growth (freeze to execution) | `19%` industry average (up to `22%` in broader longitudinal cuts); `7-8%` top quartile | AP-Networks Turnaround Database | Secondary summary |
| CMMS duplicate work order rate | No public primary refinery percentage found (SMRP tracks PMP and schedule compliance, not duplicate-WO rate) | Not found in public SMRP/ISO 14224 excerpts | Missing / proprietary (`SCENARIO_ASSUMPTION`) |
| Retired/wrong-unit tag rate in worklists | No public primary refinery percentage found | Not found | Missing / proprietary (`SCENARIO_ASSUMPTION`) |
| Late capital tie-in missing IFC past T-18 | No public primary percentage found | Not found | Missing / proprietary (`SCENARIO_ASSUMPTION`) |

### Category 5: Unstructured document noise

| Defect / metric | Industry range or benchmark | Source | Provenance |
|---|---|---|---|
| Operational spreadsheets containing errors | `~88%` pooled post-1995 field audits (Panko); `16/25` (`64%`) contained at least one confirmed error in Powell, Baker & Lawson (2009) (`9/25` error-free) | Panko (1998/2008); Powell, Baker & Lawson (2008/2009), *Decision Support Systems* | Primary industry/standards source |
| Spreadsheet formula cell error rate (CER) | `0.8-1.8%` of formula cells (sample of 50 operational spreadsheets); `40%` of confirmed errors had zero quantitative bottom-line impact, largest single error `$100M` | Powell, Baker & Lawson (2008, arXiv preprint; 2009, *DSS* and *JOEUC*) | Primary industry/standards source |
| Hardcoded formula override / `#REF!` / `#VALUE!` subtype split | No public primary subtype split in refining spreadsheets | Not found | Missing / proprietary (`SCENARIO_ASSUMPTION`) |
| OCR CER at `300` DPI vs degraded scans | `300` DPI clean printed text achieves `<1%` CER (`>99%` character accuracy) in Tesseract; `150-200` DPI degrades modestly unless upscaled; `<100` DPI, fax noise, skew, or complex invoice tables produce sharp CER/WER degradation | Tesseract / arXiv low-resolution OCR studies; OmniDocBench (arXiv 2024, CVPR 2025) | Primary industry/standards source (qualitative curve for degraded scans; pick explicit target CER bands in `#235`) |
| Quoted reply-all chains, dropped attachments, distractor chatter | No public primary refining corpus rate found | Not found | Missing / proprietary (`SCENARIO_ASSUMPTION`) |
| Inconsistent departmental abbreviations | No public primary rate found | Not found | Missing / proprietary (`SCENARIO_ASSUMPTION`) |

## Tag-naming heterogeneity defect rates (6 classes from #223)

Quantitative defect rates (for example exact percentages of tags that collide, truncate, or drift units across brownfield refineries) are not published in open primary datasets. Vendors such as Cognite, Equinor, and AVEVA treat site-level contextualization statistics as proprietary. Primary vendor and standards documentation does establish the exact technical constraints and failure mechanisms behind each of the six classes locked in `#223`.

| Class | #223 variation class | Verified technical constraints / primary evidence | Public quantitative defect rate | Recommendation for `#235` |
|---|---|---|---|---|
| 1 | Site/unit prefixes (`5A`, `510`, `DHT1`, `REFA.DHT.*`, `U510_`) | ANSI/ISA-5.1 defines loop function letters, not site/unit prefixes; CFIHOS (IOGP JIP36) and ISO 14224 separate functional locations from installed equipment. Multi-unit sites add ad-hoc prefixes when merging systems. | Missing / proprietary | Mark `SCENARIO_ASSUMPTION`. TAR worklist uses `30%` tag-variant rate as a starting anchor for mangled prefixes/separators. |
| 2 | Legacy DCS/historian conventions (separators, truncation, case drift) | Honeywell TDC 3000 restricted point names tightly (`8-16` chars in legacy console/history conventions). Honeywell Experion PKS allows up to `32` chars and forbids spaces and `* ? [ ]`. Emerson DeltaV uses hierarchical `Area/Controller/Module/Parameter` paths. AVEVA PI Data Archive allows `1,023` chars on modern releases (`255` chars on legacy PI API) and forbids `* ? ; { } [ ] | \ "`. | Missing / proprietary | Mark `SCENARIO_ASSUMPTION`. Simulate real `16`- and `32`-char truncation and illegal-character replacement deterministically. |
| 3 | OEM/vendor package skid tags (`PKG_H2_TT01`) | Package vendors (hydrogen, compressor, amine skids) deliver EPC tag lists under vendor conventions before CFIHOS handover; Cognite contextualization docs note these require explicit alias tables and human review. | Missing / proprietary | Mark `SCENARIO_ASSUMPTION`. Apply consistently to compressor/H2/skid tags. |
| 4 | Suffix/engineering-unit drift (`.PV`, `_VAL`, `.SP`, `ppmw` vs `P1` factor `0.0001` vs `vol%`) | OPC/DCS expose `.PV`/`.SP`/`.OP` while SQL/CSV exports flatten to `_VAL`. `downstream-backcasting` (`docs/one-delivery.md`) proved changing `quantity_basis` from `NET_STD_BBL_60F` to `kg` silently returned `500` usable barrels when unguarded. | Missing / proprietary | Mark `SCENARIO_ASSUMPTION`. Include unit-conversion traps (factor `10^-4` `ppmw`/`wt%` vs `vol%`, `60 F` vs `15 C` per API MPMS 11.1). |
| 5 | Ambiguous colliding short names (`TI-101`, `FI-201` across units/skids) | Without site/unit prefix, ANSI/ISA-5.1 loop numbers repeat across process units and vendor skids. Cognite docs warn against fuzzy-matching un-scoped tags because cross-unit collisions produce silent mis-links. | Missing / proprietary | Mark `SCENARIO_ASSUMPTION`. Ensure `#223` gate fails closed to `UNRESOLVED` on every planted collision. |
| 6 | Temporal tag renames and retired/orphan tags | AVEVA Historian ships a dedicated Tag Rename Utility (`aahTagRename.exe`) because renames otherwise sever backfill history. Equinor/Cognite deployments explicitly separate active/in-scope assets from retired/orphan tags to avoid skewing mapping coverage metrics. `worklist.py` plants `2.0%` (`4/200`) wrong-unit or retired tags. | Missing / proprietary | Mark `SCENARIO_ASSUMPTION`. Use effective-dated alias rows (`effective_from`, `effective_to`) and orphan negative controls. |

## Negative-control and calibration checklist for ticket #235

Ticket `#235` should explicitly tag the provenance of every parameter it locks:

| Calibration item | Provenance tag for `#235` | Grounding note |
|---|---|---|
| ASTM D5453, D5191, D2699, D613, D93, D2500 `r` and `R` | `OBSERVED` / primary standard formula | Update `ASTM_D5191` from `0.4` psi to `0.23` psi (250 mL) or `0.01014 * (DVPE + 23.2)` (`0.30` psi at `6.4` psi) unless intentionally widened. |
| Control-loop manual and poor/stiction shares | `ESTIMATED` | Anchor to Desborough & Miller (`36%` manual, `32%` fair/poor) and Bialkowski/Choudhury (`~30%` valve-oscillatory). |
| Plant UAF monthly loss vs raw daily imbalance | `ESTIMATED` | Distinguish HM 31 reconciled UAF (`0.35-0.55%`) from raw daily meter imbalance (`1.0-3.0%`). |
| AP duplicate/erroneous disbursements & exception rates | `ESTIMATED` | Anchor to APQC (`1.5%` median disbursements), IOFM (`0.1-0.5%` duplicates), and Ardent Partners (`18.4%` exceptions, `9-11.1%` Best-in-Class). |
| TAR post-freeze scope growth | `ESTIMATED` | Anchor to AP-Networks (`19%` industry avg, `7-8%` top quartile); decide whether Unit 5A `+3.39%` stays a tight-control example or increases. |
| Spreadsheet error prevalence & formula CER | `ESTIMATED` | Anchor to Powell, Baker & Lawson (`0.8-1.8%` formula CER, `64%` files with `>= 1` error) and Panko (`~88%` pooled audits). |
| DST fold/gap transitions | `OBSERVED` (calendar fact) | `1` skipped hour and `1` repeated hour per year in `America/Chicago`; storage stays UTC. |
| Transient frozen/bad/spike sensor rates | `SCENARIO_ASSUMPTION` | Keep separate from OREDA hardware-only `lambda_DU` (`0.004-0.09`/yr). |
| Multi-day historian outage frequency/duration | `SCENARIO_ASSUMPTION` | No public primary refinery benchmark verified. |
| Lab turnaround lag, retest rate, restated CoA, wrong-tank sample | `SCENARIO_ASSUMPTION` / `ESTIMATED` | Keep `ASTM` precision primary; tag operational rates `SCENARIO_ASSUMPTION`. |
| Split rack load, eBOL reversal, price true-up, demurrage claim rates | `SCENARIO_ASSUMPTION` | Mechanisms verified (PIDX 5.02, SAP TD/CPE, `90`-day time bar); frequencies proprietary. |
| CMMS duplicate WOs, missing IFC, retired-tag rates | `SCENARIO_ASSUMPTION` | No public SMRP/ISO 14224 frequency found. |
| Quoted email chains, dropped attachments, OCR CER tiers, distractor chatter, abbreviations | `SCENARIO_ASSUMPTION` | Define explicit clean (`300` DPI, `<1%` CER) vs degraded scan tiers (`5-15%` CER target band) in `#235`. |
| All 6 tag-naming heterogeneity prevalence rates | `SCENARIO_ASSUMPTION` | Technical constraints verified; quantitative defect percentages proprietary. |
| `cmms_trigger_alarm_count` (`5` vs `3`) | Resolve in `#235` | Align `lims_and_ops.py` default and `refinery_a_realism_priors_v2.yaml` or document unit/class split. |

### Required negative controls to preserve

1. Null-skin identity check: zero noise, bias, drift, and faults yield `measured_value == truth_value` identically (`realism_skin.py`).
2. Tag harmonization fail-closed check: ambiguous colliding short names (class 5), unmapped OEM tags (class 3), and retired/orphan tags outside `[effective_from, effective_to]` (class 6) must resolve to `UNRESOLVED`, never fuzzy-merge.
3. Measurement-basis guard: numeric payloads with missing or mismatched `quantity_basis`, temperature, pressure, or unit scale factor (class 4) must hold or fail closed (`downstream-backcasting` `lot44.md`).
4. Duplicate-cannot-cancel-missing check: a duplicate work order, duplicate invoice, or duplicate movement key must be counted separately and never satisfy a missing expected record (`downstream-backcasting` `docs/history/README.md`).
5. DST UTC-continuity check: UTC event counts stay continuous across `America/Chicago` `23`-h and `25`-h local days, while local-time naive rollups trigger the planted fault.

## Sources

### Local repositories inspected

- `pearland-petroleum-corporation`: `generators/realism_skin.py`, `generators/lims_and_ops.py`, `evaluation/hidden/refinery_a_realism_priors_v2.yaml`, `evaluations/j09_lot44_timeline.py`, `evaluations/j29_customer_delivery.py`, and `docs/research/downstream-realworld-messiness.md` on branch `research/downstream-realworld-messiness`.
- `tar-twin-frozen-worklist-demo`: `jobs/scenario/worklist.py`.
- `downstream-backcasting`: `docs/one-delivery.md`, `docs/lot44.md`, and `docs/history/README.md`.

### External standards, papers, and benchmarks

- Desborough, L., & Miller, R. (2002). *Increasing Customer Value of Industrial Control Performance Monitoring: Honeywell Experience*. CPC VI.
- Choudhury, M. A. A. S., Thornhill, N. F., & Shah, S. L. (2005). Modelling valve stiction. *Control Engineering Practice*, 13(5), 641-658.
- Jelali, M., & Huang, B. (Eds.) (2010). *Detection and Diagnosis of Stiction in Control Loops*. Springer.
- Energy Institute. *HM 31: Guide to Hydrocarbon Management in Petroleum Refinery Operations*. https://www.energyinst.org/technical/publications/topics/hydrocarbon-management/hm-31.-guide-to-hydrocarbon-management-in-petroleum-refinery-operations
- U.S. Energy Information Administration (EIA). *Refinery Processing Gain/Loss* and *Crude Oil Adjustment*. https://www.eia.gov/
- OREDA (Offshore and Onshore Reliability Data) and SINTEF PDS Data Handbook summaries. https://www.sintef.no/
- ASTM International: ASTM D5453 (RR:D02-1547), ASTM D5191 (RR:D02-1260, RR:D02-1286), ASTM D2699 (RR:D02-1383), ASTM D613 (RR:D02-1879), ASTM D93 (RR:S15-1008), ASTM D2500, ASTM D86 (RR:D02-1694).
- U.S. EPA `40 CFR 1090.1360` and `1090.1365`. https://www.ecfr.gov/
- APQC Open Standards Benchmarking (Accounts Payable duplicate/erroneous disbursements and error-free processing). https://www.apqc.org/
- Ardent Partners *State of ePayables* (2024 and 2025). https://ardentpartners.com/
- IOFM Accounts Payable error-rate summaries. https://www.iofm.com/
- ACFE *Report to the Nations*. https://www.acfe.com/
- AP-Networks Turnaround Database summaries. https://www.ap-networks.com/
- Veson Nautical IMOS laytime and time-bar documentation. https://www.veson.com/
- PIDX 5.02 Bill of Lading Implementation Guidelines. https://pidx.org/pidx-release-bill-of-lading-bol-implementation-guidelines/
- Panko, R. R. (1998, updated 2008). *What We Know About Spreadsheet Errors*.
- Powell, S. G., Baker, K. R., & Lawson, B. (2008/2009). Impact of errors in operational spreadsheets. *Decision Support Systems* (arXiv preprint 2008).
- OmniDocBench (arXiv 2024 / CVPR 2025) and low-resolution Tesseract OCR studies on arXiv.
- AVEVA PI Data Archive documentation (tag lengths, illegal characters, UTC storage, Tag Rename Utility `aahTagRename.exe`) and Honeywell Experion PKS / Emerson DeltaV naming documentation.
- Cognite Data Fusion contextualization documentation. https://docs.cognite.com/
