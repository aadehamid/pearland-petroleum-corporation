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

On December 11, 2026, Hamid replied "i approve" when asked about the written brief. He did not name an option. We read that reply as approval of the brief. The approval applies only to the work and conditions the brief states. It covers reversible product and data design choices within that brief.

## Considered options

The question offered three options. They covered completion through reviewed pull requests, local work only and deferral of additional examples. The linked source preserves each option.

## Consequences

This authority covers one run. It leaves the locked Unit 5A v1 bundle under ADR-0081 and PPC ownership under ADR-0082 intact. ADR-0083 remains proposed. The brief grants no new safety, site, financial or release authority. Each new example must use the PPC world model.

The working agent records reversible implementation choices in the run log and the PPC build log. The owner's December 12 instruction changes only the review assignments for this run. Kimi K3.1 Pro handles engineering review. Claude Opus 5.5 covers that role if Kimi runs out of usage and performs the independent review before a pull request opens. ADR-0063 still governs any decision requiring the owner's stand-in. Owner-only decisions remain with Hamid. Stop the affected action if the evidence cannot settle it or the action requires external publication, deployment, spending, a destructive change or an override of a failed review. The same stop conditions apply to `pearland-petroleum-corporation` and `tar-twin-frozen-worklist-demo`. Each repository requires its own pull request, passing checks and a current merge verdict from a reviewer independent of the pre-push review. The brief assigns the merge review to Cursor with Pi as the fallback.
