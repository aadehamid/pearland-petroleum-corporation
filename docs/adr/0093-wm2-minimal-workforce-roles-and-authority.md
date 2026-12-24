---
status: Decided
date: 2026-12-23
amends: ADR-0042, ADR-0082
extends: ADR-0056
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-23-world-model-v2-wayfinder-213.md
---

# ADR-0093. World Model v2 minimal workforce, roles, and authority ownership

## Context

`ADR-0042` and `ADR-0082` excluded `enterprise-people-graph` from PPC v1. Across PPC and sibling repos, role lists diverged into 14 `PPC-018` personas, 7+7 Unit 5A roles/authorities (with colliding Priya Nair and Hannah Lind names), and 3 lowercase Backcasting roles, while "grant" was overloaded for both data access and laboratory lot release. Wayfinder ticket [#218](https://github.com/aadehamid/pearland-petroleum-corporation/issues/218) resolved the minimal v2 workforce and authority boundary.

## Decision

Summarizes the decisions whose accepted options and owner replies are saved verbatim in [answers/2026-12-23-world-model-v2-wayfinder-213.md](answers/2026-12-23-world-model-v2-wayfinder-213.md) (from [#218](https://github.com/aadehamid/pearland-petroleum-corporation/issues/218), all twelve recommendations accepted on 2026-12-21):

- Amend `ADR-0042` and `ADR-0082` so PPC v2 owns a minimal 11-entity `workforce_v2` slice (`Person`, `OrgUnit`, `Organization`, `Role`, `Position`, `Assignment` with employment status, `ReportingLine`, `Delegation`, `ShiftRoster`, `AuthorityPolicy`, `SourceUserIdentity`), while keeping HR talent analytics in `enterprise-people-graph`.
- Generate roughly 30 to 40 named synthetic people with distinct opaque `PER-xxx` IDs (splitting Priya Nair and aligning Hannah Lind), roughly 22 canonical roles, and aggregate contractor `craft_daily_caps`.
- Separate **Access Grant** (data/channel/action authorization), **Release Authorization** (Lab/Quality lot clearance), and **Operational Permit** (LOTO/MOC/SIMOPS permit). Define all three in `GLOSSARY.md`.
- Align to W3C ORG IRIs and `ds-business-process/1.0` `party` classes, keeping `orgm:ResponsibilityAssignment` strictly design-time RACI. Keep real-repo governance and `ADR-0056` ownership as `OWNER_PENDING` while giving the synthetic simulation a clearly labeled `SYNTHETIC` Site Identity Steward.
- Enforce default-deny with `DENY` precedence over `ALLOW`, `recorded_at_utc <= cutoff_utc`, half-open `[valid_from, valid_until)` intervals, non-retroactive revocations, server-bound session cutoffs, maker-checker separation, and zero autonomous L0 to L2 OT writes.
- Split `R22` decision history into five distinct dated records (`eligible_principals`, `read_receipt`, `relied_on_evidence`, `authorization_decision` with `acting_for_assignment_id`, and `executed_action`) plus structured dissent/override records and per-role `ECE` visibility.
- Include six deterministic organizational messiness cases (delegations, DST shifts, expired/revoked/backdated grants, unauthorized requests, divergent native user handles with recycled and orphan IDs, and dual-hatting plus a vacant seat with acting `ReportingLine`).
- Emit read-only per-consumer projections from `workforce_v2` while keeping frozen `unit5a-v1/`, `unit5a-v2/` (`unit5a-epg-roles.json`), and `PPC-018` intact.

## Consequences

- `ADR-0042` and `ADR-0082` are amended for v2 `workforce_v2` ownership only; `enterprise-people-graph` remains the home for full HR and talent analytics.
- `ADR-0056` is extended without fabricating real-repo signatories or custodians.
- Specification [#257](https://github.com/aadehamid/pearland-petroleum-corporation/issues/257) tracks implementation tickets.
