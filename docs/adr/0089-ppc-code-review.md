---
status: Decided
date: 2026-12-12
amends: ADR-0063
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-12-ppc-code-review.md
---

# ADR-0089. PPC code review

## Context

[ADR-0063](0063-fullstack-fastapi-template-perplexity-decider-and-claude-fable-reviewer.md) assigned independent engineering reviews and certain delegated decisions to the same model. [ADR-0084](0084-unit5a-overnight-review-delegation.md) set separate assignments for the December 11 Unit 5A run and left the standing policy unchanged. Hamid Adesokan gave [new instructions](answers/2026-12-12-ppc-code-review.md) for code review while the PPC improvements were in progress.

## Decision

> use gemini Neon instead for code review. cursor bit should review the PR. please dont use local qwen

> use gemini neon high goong firward

## Implementation

For new PPC changes, use Gemini 4 Neon High for independent review before push. Use the Cursor bot to review the pull request. Keep local Qwen out of the review process. Record the commit and the outcome for each review.

The implementing agent verified the model name on December 12, 2026, Central time. The command `agy models` listed `gemini-4-neon-high` as Gemini 4 Neon (High). It listed XHigh separately. On [PR 157](https://github.com/aadehamid/pearland-petroleum-corporation/pull/157#pullrequestreview-6316769266) and [PR 158](https://github.com/aadehamid/pearland-petroleum-corporation/pull/158#pullrequestreview-6316988071), Cursor issued its merge verdict after all three GitHub jobs passed on the final commit of each pull request.

## Considered options and limits

Retaining the previous code reviewer would conflict with the new instructions. The owner named both reviewers. He did not specify a substitute if either is unavailable.

This amendment affects PPC code review only. Earlier review records, delegated decisions, qualification reviews and owner approvals remain under their original rules. It changes no model in the synthetic world, runtime configuration, shared skill or other repository.
