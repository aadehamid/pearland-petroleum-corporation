---
status: Decided
date: 2026-12-05
amends: ADR-0079, ADR-0081
extends: ADR-0067, ADR-0080
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-05-owner-ppc-root-world-model-and-visibility.md
---

# ADR-0082: PPC as the Root World Model Across All Sibling Capability Repositories, Dual-Mode Consumption, and Visibility

## Context

Pearland Petroleum Corporation (`pearland-petroleum-corporation`, PPC) already supplies the Refinery A physical kernel (`EQ-01` through `EQ-08`, `WM-1` through `WM-3`), Pyomo LP economics (`$1,979,059/day` Unit `5A` LPO), opt-in enterprise applications including `ERPNext v15.58.0` ([ADR-0080](0080-owner-wp7c-optin-enterprise-app-profiles.md)), TimescaleDB and Sparkplug B telemetry, and the Unit `5A` `unit5a-v1/` bundle ([ADR-0081](0081-unit5a-v1-bundle-contract.md)). Sibling repositories (`enterprise-performance-model`, `engineering-drawing-intelligence`, `industrial-context-engineering`, `enterprise-context-engineering`, `enterprise-people-graph`, and `tar-twin-frozen-worklist-demo`) demonstrate distinct industrial and enterprise capabilities.

When planning post-workshop evolution of `tar-twin-frozen-worklist-demo`, an initial standalone proposal risked creating separate synthetic copies of ERP material, OT history, and schedule data inside the turnaround repository instead of grounding those domains in PPC's existing systems and physics. In addition, [ADR-0079](0079-unit-5a-turnaround-digital-twin-alignment.md) stated that PPC stays private, whereas [ADR-0067](0067-phase2-volume-r4-live-r5-r2-persistence-visibility-and-portable-docker.md) granted standing authority to switch PPC to public when needed and the owner confirmed on `2026-12-05` that PPC does not have to remain private during active goal runs.

Note on [ADR-0069](0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md): This record keeps `ADR-0069`, frozen `fixtures/golden/refinery_a_ot_tags.yaml`, `fixtures/golden/refinery_a_design_basis.yaml`, `evaluations/world_export_bundle_v1.py`, and the `384`-document `PPC-018` catalog unchanged byte for byte.

## Decision

On `2026-12-05`, owner Hamid Adesokan established the ecosystem guiding principle and approved two plan choices, recorded verbatim in [2026-12-05-owner-ppc-root-world-model-and-visibility.md](answers/2026-12-05-owner-ppc-root-world-model-and-visibility.md):

1. **PPC is the single root world model for all sibling capability repositories:**
   - All sibling repositories work coherently on top of PPC as the shared root world model.
   - Sibling repositories must not maintain separate, competing copies of Refinery A operational data.
   - Cross-domain data across capabilities (OT telemetry, ERP materials and maintenance work orders, engineering drawings, people and contractors, schedules, unstructured evidence, and turnaround scope) must reinforce one another and obey PPC's world-model physics.
   - PPC's own documentation states this guiding principle explicitly so every repository and agent treats PPC as the root data and physics authority.
2. **Dual-mode consumption for constrained downstream environments (amending `ADR-0081` and extending `ADR-0080`):**
   - Locally alongside PPC, downstream capability apps (such as `tar-twin-frozen-worklist-demo`) connect directly to PPC's live systems (such as `ERPNext v15.58.0` on port `8080` and PPC TimescaleDB).
   - On resource-constrained public deployments (such as the 4 GB turnaround demo VM where the ~15 GB PPC plus ERPNext stack does not fit in RAM), downstream apps consume PPC-generated, pinned, read-only observable projections (extending `unit5a-v1/` to `unit5a-v2/` as new domains are added) rather than authoring divergent synthetic copies.
3. **Repository visibility during goal runs (amending `ADR-0079` and extending `ADR-0067`):**
   - `aadehamid/pearland-petroleum-corporation` does not have to stay private and may be switched to `PUBLIC` during `/goal` work after running a pre-public secret and privacy scan, while `pearland-petroleum-hidden` stays isolated behind separate credentials for blind evaluation integrity.

## Considered options

- Authoring standalone mock ERP, OT, and schedule tables inside `tar-twin-frozen-worklist-demo` independent of PPC (rejected by owner because it duplicates operational truth and breaks cross-domain physical coherence).
- Hosting a separate 15 GB cloud PPC VM solely to feed the 4 GB turnaround demo VM (rejected by owner to avoid extra cloud hosting spend).
- Running `tar-twin-frozen-worklist-demo` only locally alongside PPC with no 4 GB VM deployment (rejected by owner to preserve the standalone demo deployment).

## Evidence

- Verbatim owner ruling and Plannotator answers: [2026-12-05-owner-ppc-root-world-model-and-visibility.md](answers/2026-12-05-owner-ppc-root-world-model-and-visibility.md).
- Pre-public repository secret and tracked-file audit (`2026-12-05`): `git ls-files` and pattern scans confirmed zero tracked `.env` files, private keys, or API tokens (only `infra/.env.example`, `infra/wp7c.env.example`, and synthetic evaluation fixtures).

## Consequences

- [ADR-0079](0079-unit-5a-turnaround-digital-twin-alignment.md) is amended to lift the blanket private-only repository statement so PPC may be set to `PUBLIC` during `/goal` work after secret scanning, while keeping `pearland-petroleum-hidden` restricted.
- [ADR-0081](0081-unit5a-v1-bundle-contract.md) is amended to generalize the Unit `5A` bundle pattern into a multi-domain PPC-authored contract supporting both live local PPC connectors (`ERPNext`, TimescaleDB) and pinned read-only observable projections (`unit5a-v2/`).
- [ADR-0067](0067-phase2-volume-r4-live-r5-r2-persistence-visibility-and-portable-docker.md) and [ADR-0080](0080-owner-wp7c-optin-enterprise-app-profiles.md) are extended so PPC's local enterprise profiles (including `ERPNext v15.58.0`) serve as shared live operational backends for sibling capability demos when running locally.
- `README.md`, `PPC-GUIDE-001`, and `PPC-LOG-001` record PPC's root-world-model guideline explicitly across all sibling repositories.
