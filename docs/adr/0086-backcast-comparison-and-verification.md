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

Proceed under the owner's condition. Use the existing PPC physical equations and formal tools to separate a quoted price from the operating comparison. Keep the issued comparison reproducible. Withhold any unsupported claim of a feasible schedule, recoverable margin or accounting close.

Hamid Adesokan gave these instructions.

> only use kimi for unstructured data. the structured data must have have a way of being generated in PPC already based on physics.

> as long it can be formally verified and is consistent with PPC physics you should go ahead

> if a formal verification approach is already availablein the repo and is relevant lets use it . if not and bend is most relevant lets use bend

## Considered options

The agent offered a separate pilot or a reviewed change in PPC. The owner gave a condition in free text. The agent interprets it as permission for the specific comparison fix through the ordinary review process. It grants no deployment or release authority.

## Evidence and limits

The original 58,450 bbl/day draw exceeds nominal EQ-04 supply by about 117 bbl/day. The implementation recalibrates the reduced yield coefficients from the registered assays and loss. It checks the actual solved flows before it allows an operating comparison. A price quote cannot change those flows. The [formal stack](0050-formal-verification-and-benchmark-stack.md) checks the arithmetic and the relevant LP and physical bounds.

[EQ-09](../enterprise-architecture/independent-review/PPC-REVIEW-002_Governing_Refinery_Equations_and_Balances.md) still requires a feasible alternative and an actual outcome. The synthetic example has neither a demonstrated execution schedule nor a settlement. It shows a model comparison and an explicitly assumed baseline outcome. It issues no schedule recommendation. [PO-12b](../enterprise-architecture/independent-review/PPC-REVIEW-004_Proof_Obligation_and_Validation_Register.md) and the owner's earlier sign-off remain unchanged. This implementation grants no new qualification or ontology authority.
