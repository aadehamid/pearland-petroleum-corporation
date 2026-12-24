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

The owner approved the per-sibling application ownership split recorded verbatim in [answers/2026-12-24-per-sibling-fullstack-ux-split.md](answers/2026-12-24-per-sibling-fullstack-ux-split.md). Inherited data, credential, and portability rules referenced below come from `ADR-0081`, `ADR-0082`, `ADR-0096`, and `ADR-0097`.

- Do not consolidate every capability's UI into PPC's single `apps/web` application. Each of the five capability-application sibling repositories listed below owns its own focused fullstack capability application.
- Per `ADR-0082` and `ADR-0096`, those five applications consume PPC's pinned `WorldExportBundle` v2 observable projections (and optional authenticated read-only live PPC endpoints) with zero duplicate synthetic worlds and zero `pearland-petroleum-hidden` credentials.
- Split UX ownership across PPC and the five capability-application sibling repositories as follows:
  - `pearland-petroleum-corporation` (`apps/web`): core Refinery A world and live headless integration (`Branch` controls, the 5-stage Unit 5A-to-Commercial `Option` chain, HITL `action_proposal`/`action_authorization` approvals, `RECOVERY_GAP` controls, `IDENTITY_STEWARD` **Crosswalk Assertion** / `UNRESOLVED` conflict review, and the cross-domain **Interactive Enterprise Context Explorer** using `@relate/relate-wasm`).
  - `tar-twin-frozen-worklist-demo`: turnaround digital twin and frozen worklist app (already built; reconciles to PPC v2 via `aadehamid/tar-twin-frozen-worklist-demo#128`). Per `ADR-0081` and `ADR-0097`, it retains Unit 5A UI and workshop packaging (including the five interactive ISA 5.1 SVG drawings under `data/scenario/dexpi/` and `$2,000,000/day` labeled `SCENARIO_ASSUMPTION` in `jobs/generate_scenario.py`) with dual-mode delivery.
  - `downstream-backcasting`: operational and opportunity-based backcasting app (`R01` through `R27`, point-in-time decision reconstruction, `Option` vs `Instruction`, variance vs recoverable margin). Per `ADR-0097`, its v2 runs consume the pinned `backcasting` projection.
  - `enterprise-context-engineering`: unstructured evidence, multi-format locator citations, cutoff-safe replay, and contradiction-detection app.
  - `industrial-context-engineering`: OT/UNS hierarchy, Sparkplug B / OPC UA health, and 6-class tag-naming harmonization app.
  - `engineering-drawing-intelligence`: DEXPI / P&ID topology, line connectivity, and engineering-revision explorer app.
- Per `ADR-0097`, `enterprise-context-engineering` (`ECE`), `industrial-context-engineering` (`ICE`), `engineering-drawing-intelligence` (`EDI`), and `enterprise-performance-model` (`EPM`) stay company-agnostic with zero PPC runtime dependency. This ADR does not extend that company-agnostic rule to `tar-twin-frozen-worklist-demo` or `downstream-backcasting`.
- Two sibling repositories from `ADR-0082` remain outside this five-application UI split: `enterprise-performance-model` (`EPM`, the semantic and ontology release repository) and `enterprise-people-graph` (`EPG`, which owns full HR and talent analytics per `ADR-0042` and `ADR-0093`).

## Parallel execution note (non-normative)

The owner's second turn in [answers/2026-12-24-per-sibling-fullstack-ux-split.md](answers/2026-12-24-per-sibling-fullstack-ux-split.md) asked whether UX sketching requires waiting for generated data, without ratifying a separate scheduling rule. As implementation guidance, UX sketching, user flows, wireframes, and contract-mocked UI prototypes can proceed alongside World Model v2 data generation (`#264` through `#273`) using small mock fixtures aligned to `#257` and `ADR-0092` through `ADR-0098`. Wait until `#264` (`WM2-01`) lands the Draft 2020-12 canonical superset schema before freezing final live API bindings.

## Consequences

- `ADR-0052`, `ADR-0063`, and `ADR-0082` are extended to record the per-sibling application ownership boundary across PPC and the five capability-application sibling repositories.
- `ADR-0069`, `ADR-0081`, `ADR-0097`, frozen v1 artifacts, and existing `#264` through `#273` implementation tickets remain unchanged.
- `enterprise-performance-model` (`EPM`) and `enterprise-people-graph` (`EPG`) remain outside this five-application UI split.
- Screen designs and implementation tickets for each of the five capability applications belong to the separate UX track, where each of those five repositories tracks its own UI PRs alongside its `WM2-09b` through `WM2-09f` data adapter ticket.
