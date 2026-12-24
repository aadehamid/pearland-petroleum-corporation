---
status: Decided
date: 2026-12-24
extends: ADR-0052, ADR-0063, ADR-0082
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-24-per-sibling-fullstack-ux-split.md
---

# ADR-0099. Per-sibling fullstack UX split across PPC and capability repositories

## Context

`ADR-0052`, `ADR-0063`, and `ADR-0096` locked PPC's web stack (`fastapi/full-stack-fastapi-template`, `plotly.js`, and `@relate/relate-wasm` for the **Interactive Enterprise Context Explorer**), and `ADR-0082` established PPC as the root world model for all sibling capability repositories. Specification [#257](https://github.com/aadehamid/pearland-petroleum-corporation/issues/257) deferred operator, scheduler, commercial, and agentic review UX screens to a separate future effort, without recording whether those screens live inside one PPC monolith or in separate fullstack applications per repository (matching `tar-twin-frozen-worklist-demo`).

## Decision

Recorded verbatim in [answers/2026-12-24-per-sibling-fullstack-ux-split.md](answers/2026-12-24-per-sibling-fullstack-ux-split.md):

- Do not consolidate every capability's UI into PPC's single `apps/web` application. Each sibling repository owns its own focused fullstack capability application, consuming PPC's pinned `WorldExportBundle` v2 observable projections (and optional authenticated read-only live PPC endpoints) with zero duplicate synthetic worlds and zero `pearland-petroleum-hidden` credentials.
- Split UX ownership as follows:
  - `pearland-petroleum-corporation` (`apps/web`): core Refinery A world and live headless integration (`Branch` controls, the 5-stage Unit 5A-to-Commercial `Option` chain, HITL `action_proposal`/`action_authorization` approvals, `RECOVERY_GAP` controls, `IDENTITY_STEWARD` **Crosswalk Assertion** / `UNRESOLVED` conflict review, and the cross-domain **Interactive Enterprise Context Explorer** using `@relate/relate-wasm`).
  - `tar-twin-frozen-worklist-demo`: turnaround digital twin and frozen worklist app (reconciling to PPC v2 via `aadehamid/tar-twin-frozen-worklist-demo#128`).
  - `downstream-backcasting`: operational and opportunity-based backcasting app (`R01` through `R27`, point-in-time decision reconstruction, `Option` vs `Instruction`, variance vs recoverable margin).
  - `enterprise-context-engineering`: unstructured evidence, multi-format locator citations, cutoff-safe replay, and contradiction-detection app.
  - `industrial-context-engineering`: OT/UNS hierarchy, Sparkplug B / OPC UA health, and 6-class tag-naming harmonization app.
  - `engineering-drawing-intelligence`: DEXPI / P&ID topology, line connectivity, and engineering-revision explorer app.
- Keep every sibling application company-agnostic so replacing synthetic PPC bundles with real enterprise data requires no UI rewrite.
- UX sketching, user flows, wireframes, and contract-mocked UI prototypes may proceed in parallel with World Model v2 data generation (`#264` through `#273`), using tiny mock fixtures aligned to `#257` and `ADR-0092` through `ADR-0098`. Avoid freezing final live API bindings until `#264` (`WM2-01`) lands the Draft 2020-12 canonical superset schema.

## Consequences

- `ADR-0052`, `ADR-0063`, and `ADR-0082` are extended to record the per-sibling application ownership boundary.
- `ADR-0069`, frozen v1 artifacts, and existing `#264` through `#273` implementation tickets remain unchanged.
- Screen designs and implementation tickets for each application belong to the separate UX track (each sibling repo tracks its own UI PRs alongside its `WM2-09b` through `WM2-09f` data adapter ticket).
