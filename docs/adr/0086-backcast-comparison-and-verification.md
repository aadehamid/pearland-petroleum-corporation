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

The original 58,450 bbl/day draw exceeds nominal EQ-04 supply by about 117 bbl/day. Use one matrix for the five modeled distillation balances. Capture the column loss and nominal assay densities across all three crude grades. The downstream yields remain linear planning estimates. The LP constrains these balances by construction. PPC checks the returned flows against the nominal calculation to catch drift in the solution or its mapping. The check alone cannot validate its own input coefficients. A price quote cannot change those flows. The [formal stack](0050-formal-verification-and-benchmark-stack.md) checks the arithmetic, LP bounds, nominal distillation yields and the vapor pressure bound. PPC exercises hydrocracker and hydrogen limits through runtime tests.

[EQ-09](../enterprise-architecture/independent-review/PPC-REVIEW-002_Governing_Refinery_Equations_and_Balances.md) still requires a feasible alternative and an actual outcome. The synthetic example has neither a demonstrated execution schedule nor a settlement. It shows a model comparison and an explicitly assumed baseline outcome. It issues no schedule recommendation. [PO-12b](../enterprise-architecture/independent-review/PPC-REVIEW-004_Proof_Obligation_and_Validation_Register.md) keeps its signed criterion. The archived Slice 1 and PPC-018 comparisons replay the earlier coefficients. The ordinary walkthrough and new live Slice 1 checks use the constrained calibration. Only an explicit archive replay requests the earlier calculation. Their pass flag does not reissue the earlier sign-off. This implementation grants no new qualification or ontology authority.

## Data contract

The recalibrated and candidate case IDs end in `-EQ04`. Each solve records its input digest. The separate quote digest covers the candidate ID, its dispatch input digest, the setpoints and all quoted rates. LP margins are estimates. Differences are derived. A supplied synthetic outcome and an assumed change from plan have separate fields. The workspace has only the latter and leaves the actual margin empty. Its illustrative ratio has no published KPI release or model-run ID. It cannot be substituted for the separately released Margin Capture KPI.
