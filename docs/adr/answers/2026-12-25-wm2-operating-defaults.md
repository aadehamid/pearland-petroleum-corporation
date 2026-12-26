# Owner answers: three World Model v2 operating defaults (2026-12-25)

Source: one interactive session on 2026-12-25 (America/Chicago), during the implementation of `WM2-03` ([#266](https://github.com/aadehamid/pearland-petroleum-corporation/issues/266)), `WM2-04` ([#267](https://github.com/aadehamid/pearland-petroleum-corporation/issues/267)) and `WM2-05` ([#268](https://github.com/aadehamid/pearland-petroleum-corporation/issues/268)). The questions and the answer are saved as typed.

## Turn 1: agent questions

> 1. **How many truck bays should the Pasadena terminal have?** The locked 2 bays load 64 trucks a day, but the contracts need about 134. I recommend 6 bays, which load 192.
> 2. **Can a line manager approve a request when the named approver is away?** Today the answer is no, and the manager is only notified. I recommend keeping that.
> 3. **How often should the plant's custody meters be recalibrated?** At the locked 180 days, the meters drift too far to stay within the daily balance limit for 36 months. I recommend every 14 days, which stays within it in about 98% of simulated runs.

## Turn 2: owner answer

> i aprove your recommendations . lets do it

The message that asked the three questions made no other recommendation. The answer covers these three and nothing else.

## Agent notes

- The Pasadena terminal is `TERM-03`. The locked bay counts are in the accepted answer to Q12 of issue #223, in [2026-12-23-world-model-v2-wayfinder-213.md](2026-12-23-world-model-v2-wayfinder-213.md).
- The figure of about 134 trucks a day is the agent's estimate (`ESTIMATED`), counted from draft orders of `WM2-05` that are not in the repository yet.
- The question about approvals said more than the code does. In the merged code of `WM2-02`, `integration/v2/workforce.py` gives no decision to a reporting line, so the answer "no" was right. The code does not notify a manager yet. It only names the seat to tell. It also knows that an approver is away only from a delegation in force. The accepted answers to Q12 of issue #223 and Q1 of issue #233 say "escalate via `Delegation` / `ReportingLine`", which could be read either way.
- The 98% is the share of single simulated runs of 1,096 days whose median daily imbalance is 1.0% to 3.0% and whose 95th percentile is 5.0% or less. The agent estimated it (`ESTIMATED`) with 20,000 random draws from the locked bias, drift and noise. At 180 days the share is about 0.1%. The E1 check of this repository, `simulate_plant_raw_mass_imbalance_e1` in `generators/realism_skin.py`, takes the median over five seeds, which is another question. The agent applied that median rule to 8,000 simulated groups of five runs over 1,096 days. It passed every time at 14 days and never at 180. The simulation is not in the repository.
