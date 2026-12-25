---
status: Decided
date: 2026-12-24
amends: ADR-0099
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-24-drop-separate-ice-app.md
---

# ADR-0100. Drop separate fullstack application for `industrial-context-engineering`

## Context

[ADR-0099](0099-per-sibling-fullstack-ux-split.md) assigned separate fullstack capability applications to five sibling repositories, including `industrial-context-engineering` (`ICE`). On `2026-12-24`, the owner asked whether a full application is needed for `ICE` and confirmed dropping a standalone `ICE` fullstack app after reviewing the recommendation saved verbatim in [answers/2026-12-24-drop-separate-ice-app.md](answers/2026-12-24-drop-separate-ice-app.md).

`ICE` (`ice-contracts-v1.2.0`) consists primarily of schemas, declarative tag-to-ISA-95 mapping rules, UNECE unit conversions, and a Sparkplug B / MQTT publishing pipeline. Surface-level inspection covers the UNS topic hierarchy, Sparkplug B and OPC UA health, 6-class tag-naming harmonization mappings, and unmapped or failing tags.

## Decision

The owner approved dropping a separate fullstack application for `industrial-context-engineering`, recorded verbatim in [answers/2026-12-24-drop-separate-ice-app.md](answers/2026-12-24-drop-separate-ice-app.md).

- Amend [ADR-0099](0099-per-sibling-fullstack-ux-split.md) so the separate capability-application UI split covers four sibling repositories rather than five: `tar-twin-frozen-worklist-demo` (already built), `downstream-backcasting`, `enterprise-context-engineering`, and `engineering-drawing-intelligence`.
- Do not build a separate fullstack web application for `industrial-context-engineering` under the current UX track.
- Surface `ICE` inspection (UNS hierarchy, Sparkplug B / OPC UA health, 6-class tag-naming harmonization mapping table, and unmapped or failing tags) as a lightweight read-only diagnostic view inside PPC's `apps/web`, `engineering-drawing-intelligence`, or `tar-twin-frozen-worklist-demo`.
- Keep `ADR-0097`'s company-agnostic boundary intact: `industrial-context-engineering` (`ICE`) stays company-agnostic with zero PPC runtime dependency, and data adapter ticket `aadehamid/industrial-context-engineering#81` (`WM2-09e`) remains active.

## Non-ratified context note

The owner's second turn also asked how operational data connects to commercial data (referencing ERPNext and OpenMetadata); the full verbatim exchange is saved in [answers/2026-12-24-drop-separate-ice-app.md](answers/2026-12-24-drop-separate-ice-app.md). Clarifying the conversational shorthand in that reply against PPC's decided records: per `ADR-0094`, PPC's commercial contract/order state module (projected to Twenty CRM) and canonical double-entry subledger retain authoritative write ownership; per `ADR-0080`, `ADR-0095`, and `ADR-0098`, ERPNext serves order-to-cash (invoices, AR/AP, payments), procurement, and maintenance work-order workflows (loaded one-way from observable Delta/Parquet for historical periods, with live L3/L4 writes routed through per-system idempotent ACL connectors); per `ADR-007`, `ADR-011`, `ADR-012`, `ADR-0080`, and `ADR-0095`, OpenMetadata serves as the observable catalog and governance plane (loaded one-way from observable Delta/Parquet tables to contextualize assets, owners, Great Expectations quality results, and OpenLineage data lineage); and PPC's `apps/web` with Relate v1.4.0 (`@relate/relate-wasm` in the Interactive Enterprise Context Explorer) traverses the end-to-end operational-to-commercial chain alongside `downstream-backcasting`'s historical lens. The separate question asked in Turn 2's reply on whether to capture hosting `enterprise-context-engineering` UI inside `downstream-backcasting` remains unanswered and is not changed by this ADR.

## Consequences

- `ADR-0099` is amended to cover four separate capability-application sibling repositories instead of five, removing the standalone `ICE` fullstack app.
- `ADR-0069`, `ADR-0081`, `ADR-0082`, `ADR-0096`, `ADR-0097`, frozen v1 artifacts, and existing `#264` through `#273` and `WM2-09b` through `WM2-09f` data adapter tickets remain unchanged.
- `enterprise-performance-model` (`EPM`) and `enterprise-people-graph` (`EPG`) remain outside the capability-application UI split per `ADR-0099`.
- A standalone `ICE` application can be reconsidered in a future ADR if `ICE` is later demonstrated independently to external OT teams with zero PPC context.
