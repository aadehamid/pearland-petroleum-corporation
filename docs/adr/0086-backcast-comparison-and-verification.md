---
status: Decided
date: 2026-12-12
amends: none
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-12-backcast-scope.md
---

# ADR-0086. Backcast comparison and verification

## Context

The Scenario A comparison credits a change in the diesel price to the choice of an operating plan. The two cases can have identical flows. The [scope question and answers](answers/2026-12-12-backcast-scope.md) cover the comparison, its sources and the choice of verification tools.

## Decision

Hamid Adesokan gave these instructions.

> only use kimi for unstructured data. the structured data must have have a way of being generated in PPC already based on physics.

> as long it can be formally verified and is consistent with PPC physics you should go ahead

> if a formal verification approach is already availablein the repo and is relevant lets use it . if not and bend is most relevant lets use bend

## Considered options

The agent offered a separate pilot or a reviewed change in PPC. The owner gave a condition in free text. The agent interprets it as permission for the specific comparison fix through the ordinary review process. It grants no deployment or release authority.

## Evidence and limits

The agent will check the arithmetic in [EQ-09](../enterprise-architecture/independent-review/PPC-REVIEW-002_Governing_Refinery_Equations_and_Balances.md) and test the comparison against the existing physical model. [ADR-0050](0050-formal-verification-and-benchmark-stack.md) gives priority to tools already in PPC. A proof about prices and flows cannot establish that a decision maker saw an offer or that a schedule ran. The comparison must distinguish those questions. The issued records, signed benchmarks, current qualification status and ontology stay unchanged.
