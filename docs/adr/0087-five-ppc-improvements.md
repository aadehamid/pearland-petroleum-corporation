---
status: Decided
date: 2026-12-12
amends: none
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-12-ppc-five-improvements.md
---

# ADR-0087. Five PPC improvements

## Context

The [review backlog](https://github.com/aadehamid/pearland-petroleum-corporation/issues/124) records 36 items. The [question, recommendation and reply](answers/2026-12-12-ppc-five-improvements.md) identify the first five independent PPC changes. The original [overnight approval](0085-scenario-a-overnight-delegation.md) covered isolated tests of delivery recovery. This later instruction covers implementation.

## Decision

The agent recommended the following scope.

> My recommendation is to authorize the first five issues as one implementation batch, with separate reviewed PRs and formal verification wherever applicable. I would leave deployment, ontology adoption and changes to signed releases outside the scope.

Hamid Adesokan replied on December 12, 2026.

> please go ahead until done

## Considered options

The agent considered stopping after the diagnostics, tackling the five independent issues first and starting the dependent physical checks. The last option requires trustworthy receipts, decision times and checkpoints.

## Effect and limits

The five PPC issues are delivery recovery (#125), authorization integrity (#127), checkpoint integrity (#132), verification reporting (#126) and protection of the provisional qualification limit (#145). Use the existing checks and compare the modeled rules with running code. Each issue needs its own reviewed pull request. Track implementation and evidence separately from approval.

This instruction leaves the other issues, the Backcasting application and other repositories with their existing owners. Keep the unfinished ontology outside the runtime. Preserve release pins, signed evidence, historical decisions and qualification status. This record grants no deployment or release authority.
