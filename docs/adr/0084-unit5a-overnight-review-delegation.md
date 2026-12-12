---
status: Decided
date: 2026-12-11
amends: none
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-11-unit5a-overnight.md
---

# ADR-0084. Authority for the December 11 Unit 5A run

## Context

Hamid Adesokan requested the overnight implementation of the turnaround review. The [owner instructions, question, options and reply](answers/2026-12-11-unit5a-overnight.md) preserve the agreement and summarize the brief.

## Decision

On December 11, 2026, Hamid replied "i approve" to the brief and recommendation. The recommended option was "Approve the brief. Decide and log reversible choices, add the PPC examples, and merge reviewed PRs after checks pass. No deployment."

## Considered options

The alternatives were to keep changes on local branches or to defer new examples. Both would leave part of the approved review for later.

## Consequences

This authority covers one run. It leaves the engineering review under ADR-0063, the locked Unit 5A v1 bundle under ADR-0081 and PPC ownership under ADR-0082 intact. ADR-0083 remains proposed. The brief grants no site, financial or release authority. Each new example must use the PPC world model.
