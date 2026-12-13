---
status: Decided
date: 2026-12-12
amends: none
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-12-or-tools.md
---

# ADR-0088. OR-Tools in PPC

## Context

The [owner's question and reply](answers/2026-12-12-or-tools.md) concern [Google OR-Tools](https://github.com/google/or-tools). The agent tested whether a planner could reduce a staffing shortfall by moving work within the Unit 5A schedule. Each activity has a finite choice of start shifts. The planner must see any remaining shortfalls and open reviews.

## Decision

> please document it as a tool and use it where relevant

## Considered options

The agent considered keeping the comparison as a separate experiment, modeling it in Pyomo for a mixed-integer solver and using [OR-Tools CP-SAT](https://developers.google.com/optimization/cp/cp_solver). A separate experiment gives PPC no repeatable command. Both modeling approaches can represent the choice of a start shift. CP-SAT directly supports one start per activity and integer limits per day and trade. The pilot tested those constraints. It made no timing comparison against Pyomo with HiGHS.

## Implementation and evidence

The agent chose an [offline staffing comparison](../../intelligence/optimization/README.md) as the first use. The implementation extends [ADR-0048](0048-pyomo-optimization-and-langgraph-pydantic-agents.md). Pyomo with HiGHS continues to handle refinery planning and economics. IPOPT remains the nonlinear option. PPC supplies the synthetic data, checks time and access, replays all proposed starts together and retains the open reviews.

The [tests](../../tests/test_unit5a_schedule.py) reconstruct staffing in Z3. For the sealed example, they check the winning schedule and exclude a better result within the listed starts. The shortfall falls from 722 to 628 person-shifts. Even the fixed work exceeds some daily limits. A schedule with full staffing remains infeasible in this comparison.

## Limits

The command returns a planning comparison for human review. It cannot assign workers, grant a permit, publish a plan or issue a released model result. It leaves the proposal in [ADR-0083](0083-unit5a-v2-domain-bundle-and-observable-query-contract.md) at its existing status. The decision gives no deployment authority.
