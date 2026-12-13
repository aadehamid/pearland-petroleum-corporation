# Choosing a PPC optimization tool

Use [Google OR-Tools CP-SAT](https://developers.google.com/optimization/cp/cp_solver) when a planner must choose among discrete starts under shared constraints. The first PPC use is an offline comparison of staffing options for the synthetic Unit 5A turnaround. [ADR-0088](../../docs/adr/0088-or-tools-for-discrete-scheduling.md) records the decision.

| Planning question | Tool | What to check |
|---|---|---|
| Which activities can move to reduce the staffing gap? | [Unit 5A comparison](unit5a_schedule.py) with CP-SAT | Replay all proposed starts in [PPC's schedule calculator](../../generators/unit5a_cpm.py). Review every remaining gap and hold. |
| What happens if one crew is late or unavailable? | [PPC schedule calculator](../../generators/unit5a_cpm.py) | Trace the effect on successors, permits and handback. |
| Which refinery plan fits prices, yields and material constraints? | [Planning LP](planning_lp.py) with Pyomo and HiGHS | Validate the plan against PPC physics. [ADR-0048](../../docs/adr/0048-pyomo-optimization-and-langgraph-pydantic-agents.md) keeps IPOPT as the nonlinear option. |

[BoTorch](https://botorch.org/docs/overview) is an option to evaluate if each simulation is expensive and the planner can try only a few schedules. The Unit 5A comparison has explicit constraints and a known staffing calculation, so CP-SAT can solve it directly. A future experiment could use BoTorch to suggest which permitted schedules to simulate under uncertain durations. Compare it with simple sampling on separate campaigns, count fitting and replay time, and use PPC to check each proposal. This tool does not use BoTorch.

## Compare Unit 5A staffing

From the PPC root, run the following command with `uv`. The first run may download packages. The command builds a temporary copy of the pinned synthetic example and prints JSON. It needs no credentials or live services.

```sh
uv run --no-project --python 3.12 --with 'ortools==9.15.6755' \
  --with pyyaml --with numpy --with scipy --with jsonschema --with pyarrow \
  --with duckdb --with deltalake python3 -B -m intelligence.optimization.unit5a_schedule \
  --demo --cutoff 2028-03-15T00:00:00Z
```

To compare fewer changes, add `--max-moves 0`, `--max-moves 1` or `--max-moves 2`. For a local copy of the same sealed issue, replace `--demo` with `--source DIR --network FILE`. Supply the Unit 5A v2 directory and its issued network supplement. The cutoff needs a time zone. PPC checks the pinned files, the offline Planner's grants and delivery receipts before it calls the solver. This command cannot impersonate a server user or load a revised issue.

## Read the result

One person-shift is one crew position for a 12-hour shift. PPC adds the positions on the day and night shifts for each trade and day. Any demand above the daily limit counts as uncovered work.

| Change limit | Candidate starts (shift numbers) | Uncovered person-shifts |
|---|---|---:|
| 0 | Issued schedule | 722 |
| 1 | `ACT-5A-220` at 20 | 662 |
| 2 or unrestricted | `ACT-5A-160` at 35 and `ACT-5A-220` at 23 | 628 |

Moving `ACT-5A-220` to 23 on its own reduces the total to 652, but the day 17 boilermaker gap rises from 4 to 24. Moving `ACT-5A-160` to 35 as well clears that day's gap.

The best pair moves the two starts from 33 and 14. The pair reduces uncovered boilermaker work by 94 person-shifts. It preserves 3,644 planned person-shifts, handback at shift 56 and all ten open reviews. The 94 measures a reduction in the staffing gap. The same work remains in the plan.

- `full_coverage_in_scope` is `INFEASIBLE`. Moving these activities cannot cover all work. With the default choices, fixed work alone leaves 466 person-shifts uncovered. On day one it needs 28 operator positions against a daily limit of 24. See `gaps_from_fixed_work_alone` for that lower bound by day and trade.
- `objective_status` is `OPTIMAL` for the remaining staffing gap under the listed choices. CP-SAT minimizes uncovered work first, then the number of changes, then total start delay. No daily gap for any trade may increase. The command stops without a recommendation if the solver cannot establish the result.
- `changes` lists the old and new shifts. `coverage_gaps` includes resolved gaps so the planner can check each difference. `open_reviews` retains the issued holds. `decision` stays `REVIEW_REQUIRED`. No field grants authority to release work.

## Evidence and limits

PPC keeps the original starts. It also tests later starts within the available float, the time a job can slip without delaying handback. It excludes work under review and delays that move other work or change a hold. Five of 26 activities have alternatives. The 69 extra starts yield 174,960 combinations before staffing and sharing limits. CP-SAT chooses one start per activity and forbids a new user from sharing a resource in the same shift.

For example, a one-shift delay to `ACT-5A-090` would add work to the shared scaffold at shift 20 even though the review list stays unchanged. PPC replays every proposed start together. It checks the 41 links, including partial handoffs, plus calendars, workload, resource windows, new sharing, permits, holds and handback. A failed replay stops the comparison.

The [Z3 tests](../../tests/test_unit5a_schedule.py) rebuild daily demand from the issued work for zero changes, at most one change and the unrestricted case. For each budget they check the selected schedule and rule out a better staffing count or tie-break even in the larger finite set that omits the sharing limit. PPC checks the winner against the sharing rule. The unrestricted winner uses two moves, so it also wins for any allowed limit of two or more. These checks do not establish an optimum over earlier starts, changes to dependent jobs, crew reassignment or a longer outage.

The input is `SYNTHETIC`. Proposed starts are a `SCENARIO_ASSUMPTION`. The counts are `DERIVED`. Keep the JSON with the PPC revision if you need to repeat the comparison. The output includes the cutoff, issue and file digests, allowable starts, solver version and settings, objectives, reviews and result digest. This is an offline diagnostic. It creates no released `ModelRun`, work order or approval.

Before adopting a real staffing plan, a planner would need confirmed attendance, qualifications, rest rules, shared equipment capacity and the costs of overtime and late handback. PPC has no authority over a real facility.
