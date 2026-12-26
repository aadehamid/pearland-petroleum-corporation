---
status: Decided
date: 2026-12-25
amends: ADR-0095
clarifies: ADR-0098
extends: ADR-0093
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-25-wm2-operating-defaults.md
---

# ADR-0103. World Model v2 operating defaults: truck bays at TERM-03, approvals when the approver is away, and custody meter proving

## Context

Building the World Model v2 runtime and the 36-month structured baseline showed two locked defaults that cannot work together with the rest of the locked data, and one rule that could be read two ways.

- **Truck bays at `TERM-03`.** Two bays with a 45-minute slot load 64 trucks a day. The contracts need about 134 a day. That figure is the agent's estimate (`ESTIMATED`), counted from draft orders of `WM2-05` that are not in the repository yet. The queue would grow for 36 months.
- **Approvals.** The accepted defaults escalate an expired approval "via `Delegation` / `ReportingLine`". They do not say whether a line manager may then decide.
- **Custody meters.** The locked priors drift the daily plant meters by 0.35% a day (`sigma`) and reset them every 180 days. The locked E1 band asks for a median daily imbalance of 1.0% to 3.0% and a 95th percentile of 5.0% or less. The agent simulated 1,096 days with random draws from the locked bias, drift and noise. In that estimate (`ESTIMATED`) a run stays in the band about 0.1% of the time.

## Decision

The questions and the owner's words are saved in [answers/2026-12-25-wm2-operating-defaults.md](answers/2026-12-25-wm2-operating-defaults.md). The owner answered the three recommendations together:

> i aprove your recommendations . lets do it

- **`TERM-03` has 6 truck bays** (`SCENARIO_ASSUMPTION`). They load 192 trucks a day. `TERM-01` keeps 4 bays and `TERM-02` keeps 2. The 45-minute slot, the 2-hour grace window and the other queue defaults do not change.
- **A line manager does not approve in place of a named approver who is away.** The manager is notified. Someone with a delegation in force may decide, as `ADR-0093` allows. If nobody may decide, the request expires. An escalation to the VP Supply and Operations needs a new decision ID, as `ADR-0056` says.
- **The daily custody meters of the plant are proved every 14 days** (`SCENARIO_ASSUMPTION`). Proving resets their drift. This holds for the World Model v2 baseline.

## Consequences

- `ADR-0095` is amended in two defaults: the bay count of `TERM-03` and the proving interval of the daily custody meters. The words "escalate via `Delegation` / `ReportingLine`" in the answers behind `ADR-0095` and `ADR-0098` mean that a delegate may decide and that a line manager is told. `ADR-0093` gets the same rule for its reporting lines.
- The interval of 180 days still holds for the other plant transmitters. The drift, the bias, the noise and the E1 band do not change.
- The committed realism priors in `evaluation/hidden/refinery_a_realism_priors_v2.yaml` are frozen and do not change. They belong to World Model v1, although the file name ends in `v2`. The priors of World Model v2 hold the new interval as a value of its own. They live only in the private bucket `pearland-petroleum-hidden`, under `evaluation/hidden/v2/priors/`, and never in Git.
- The agent estimates (`ESTIMATED`) that at 14 days one run of 1,096 days stays in the E1 band about 98% of the time. The E1 check of this repository, `simulate_plant_raw_mass_imbalance_e1` in `generators/realism_skin.py`, takes the median over five seeds and runs 30 days by default. The agent applied the same median rule to 8,000 simulated groups of five runs over 1,096 days. It passed every time at 14 days and never at 180. The simulation is not in the repository, so nothing here proves the result for the generated baseline. `WM2-05` measures that baseline and reports what it finds.
- `WM2-04` ([#267](https://github.com/aadehamid/pearland-petroleum-corporation/issues/267)) sets the bay count in the resource queue. `WM2-05` ([#268](https://github.com/aadehamid/pearland-petroleum-corporation/issues/268)) sets the bay count and the interval in the baseline priors. In the code of `WM2-02` a reporting line gives nobody a decision, and that stays. The code knows that an approver is away only from a delegation in force. An approver who is away without a delegation still counts as present there, and sending the notice, expiring the request and opening the new decision ID are not built yet. The ticket that builds the approval workflow must follow this rule.
