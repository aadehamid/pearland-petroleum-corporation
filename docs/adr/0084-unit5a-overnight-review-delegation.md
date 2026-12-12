---
status: Decided
date: 2026-12-11
amends: none
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-11-unit5a-overnight.md
---

# ADR-0084. Authority for the December 11 Unit 5A run

## Context

Hamid Adesokan requested the overnight implementation of the turnaround review. The [owner instructions, question, options and reply](answers/2026-12-11-unit5a-overnight.md) preserve the agreement and the brief.

## Decision

On December 11, 2026, Hamid replied "i approve" when asked about the written brief. He did not name an option. We read that reply as approval of the brief. The approval applies only to the work and conditions the brief states. The recommended option was "Approve the brief. Decide and log reversible choices, add the PPC examples, and merge reviewed PRs after checks pass. No deployment."

## Considered options

The alternatives were to keep changes on local branches or to defer new examples. Both would leave part of the approved review for later.

## Consequences

This authority covers one run. It leaves the engineering review under ADR-0063, the locked Unit 5A v1 bundle under ADR-0081 and PPC ownership under ADR-0082 intact. ADR-0083 remains proposed. The brief grants no site, financial or release authority. Each new example must use the PPC world model.

The working agent records reversible implementation choices in the run log and the PPC build log. ADR-0063 still governs engineering reviews and any decision requiring the owner's stand-in. Owner-only decisions remain with Hamid. Stop the affected action if the evidence cannot settle it or the action requires external publication, deployment, spending, a destructive change or an override of a failed review. The same stop conditions apply to `pearland-petroleum-corporation` and `tar-twin-frozen-worklist-demo`. Each repository requires its own pull request, passing checks and a current merge verdict from a reviewer independent of the pre-push review.
