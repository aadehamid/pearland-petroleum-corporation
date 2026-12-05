---
status: Decided
date: 2026-12-05
amends: ADR-0079, ADR-0081
extends: ADR-0067, ADR-0080
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-05-owner-ppc-root-world-model-and-visibility.md
---

# ADR-0082: PPC as the Root World Model Across All Sibling Capability Repositories, TAR Dual-Mode Consumption, and Visibility

## Context

Pearland Petroleum Corporation (`pearland-petroleum-corporation`, PPC) supplies the Refinery A physical kernel (`EQ-01` through `EQ-08`, `WM-1` through `WM-3`), Pyomo LP economics (`$1,979,059/day` Unit `5A` LPO), opt-in local enterprise applications including `ERPNext v15.58.0` ([ADR-0080](0080-owner-wp7c-optin-enterprise-app-profiles.md)), TimescaleDB and Sparkplug B telemetry, and the Unit `5A` `unit5a-v1/` bundle ([ADR-0081](0081-unit5a-v1-bundle-contract.md)). Sibling repositories (`enterprise-performance-model`, `engineering-drawing-intelligence`, `industrial-context-engineering`, `enterprise-context-engineering`, `enterprise-people-graph`, and `tar-twin-frozen-worklist-demo`) demonstrate distinct industrial and enterprise capabilities.

When planning post-workshop evolution of `tar-twin-frozen-worklist-demo`, an initial standalone proposal risked authoring separate synthetic copies of ERP material, OT history, and schedule data inside the turnaround repository instead of grounding those domains in PPC's existing systems and physics. In addition, [ADR-0079](0079-unit-5a-turnaround-digital-twin-alignment.md) stated that PPC stays private, whereas [ADR-0067](0067-phase2-volume-r4-live-r5-r2-persistence-visibility-and-portable-docker.md) granted standing authority to switch PPC to `PUBLIC` when needed and restore `PRIVATE` at the end of a section, and the owner confirmed on `2026-12-05` that PPC may be switched to `PUBLIC` during `/goal` work.

Note on [ADR-0069](0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md) and [ADR-0042](0042-provisional-adapters-for-upstream-repositories.md): This record keeps `ADR-0069`, frozen `fixtures/golden/refinery_a_ot_tags.yaml`, `fixtures/golden/refinery_a_design_basis.yaml`, `evaluations/world_export_bundle_v1.py`, `ADR-0081`'s locked `unit5a-v1/` offline contract, the `384`-document `PPC-018` catalog, and `ADR-0042`'s exclusion of `enterprise-people-graph` from PPC v1 unchanged.

## Decision

On `2026-12-05`, owner Hamid Adesokan recorded three decisions, preserved verbatim in [2026-12-05-owner-ppc-root-world-model-and-visibility.md](answers/2026-12-05-owner-ppc-root-world-model-and-visibility.md):

1. **PPC is the single root world model for all sibling capability repositories:**
   - All sibling repositories work coherently on top of PPC as the root world model.
   - Sibling repositories must not maintain separate, competing copies of Refinery A operational data.
   - Cross-domain data across capabilities must reinforce one another and respect PPC's world-model physics.
   - PPC's own documentation states this guiding principle explicitly.
2. **TAR ERPNext and OT consumption mode (amending `ADR-0081` and extending `ADR-0080` for `tar-twin-frozen-worklist-demo`):**
   - For `tar-twin-frozen-worklist-demo`'s consumption of PPC `ERPNext` and OT data, use live PPC connectors locally on the owner's Mac and PPC-generated pinned observable projections on the 4 GB TAR VM.
   - Any future `unit5a-v2/` bundle schema or adoption of this dual-mode pattern by other repositories remains a separate follow-on proposal subject to its own contract and owner approval.
3. **Repository visibility during `/goal` work (amending `ADR-0079` and extending `ADR-0067`):**
   - `aadehamid/pearland-petroleum-corporation` does not have to stay private while working during a `/goal` run and may be switched to `PUBLIC` during `/goal` work after running a pre-public audit, retaining `ADR-0067`'s return-to-`PRIVATE` rule at the end of a section unless the owner later approves permanent public visibility.

## Considered options

Options presented to the owner in the Plannotator review on `2026-12-05`:

- For Phase 0 scope: run TAR Phase 0 alone first and defer the PPC ADR and pre-public audit until Wave B (not selected).
- For how the 4 GB TAR VM consumes PPC `ERPNext` and OT data: connect the 4 GB VM over the network to a separately hosted PPC cloud VM, or run TAR only locally alongside PPC with no standalone 4 GB VM deployment (neither selected).

## Evidence

- Verbatim owner ruling and Plannotator answers: [2026-12-05-owner-ppc-root-world-model-and-visibility.md](answers/2026-12-05-owner-ppc-root-world-model-and-visibility.md).
- Pre-public repository and full-history audit (`2026-12-05`):
  - **Audited refs:** `refs/heads/main` (`a2f4641d6ea1b8092353042ffcb43c1e67ab0e38`), `refs/heads/feat/tar-twin-unit-5a-link` (`c4123aa279cbe8796ac062fad8df3245929c18ad`), and `refs/heads/docs/adr-0082-ppc-root-world-model` (`c6f2338606475f914c06779c6f1b833dc60d4122`), covering all reachable commits via `git rev-list --all` (zero tags on `origin`). Every future visibility switch must re-scan all branches and tags reachable on `origin` before flipping visibility.
  - **Credentials and secrets:** Full-history `git grep` across `git rev-list --all` for GitHub tokens, API keys, AWS keys, and PEM private keys, plus full-history path scans for `*.env`, `.env`, `*.pem`, and `*.key`, returned zero matches across history and checkout (only tracked `infra/.env.example` and `infra/wp7c.env.example`).
  - **Tracked legacy hidden-evaluation files:** Full-history `git log --all -- evaluation/hidden/*` showed exactly two synthetic files across all history and `HEAD`: `evaluation/hidden/wm2_blind_eval_answer_key.json` (previously committed during an earlier public CI window and recorded in `ADR-0073`) and `evaluation/hidden/refinery_a_realism_priors_v2.yaml`. Switching the GitHub repository to `PUBLIC` exposes those two legacy tracked files in Git history regardless of R2 bucket permissions; neither file is relied on for active `WM-3` or `PPC-018` blind scoring.
  - **Active blind scoring isolation:** Active blind scoring keys (`WM-3` blind Turing answer key and the `PPC-018` runtime hidden ledger) are never tracked in Git history and remain isolated in `pearland-petroleum-hidden` behind separate R2 credentials (verified HTTP `403`).

## Consequences

- [ADR-0067](0067-phase2-volume-r4-live-r5-r2-persistence-visibility-and-portable-docker.md) is extended and [ADR-0079](0079-unit-5a-turnaround-digital-twin-alignment.md) is amended so PPC is no longer restricted to private-only status during `/goal` runs; switching to `PUBLIC` follows the pre-public audit above and preserves `ADR-0067`'s return-to-`PRIVATE` rule at the end of a section, while `pearland-petroleum-hidden` stays restricted.
- [ADR-0080](0080-owner-wp7c-optin-enterprise-app-profiles.md) is extended to authorize `tar-twin-frozen-worklist-demo` connecting locally to PPC's `ERPNext v15.58.0` profile through a scoped read-only identity or observable API, paired with PPC-generated pinned observable projections for the 4 GB TAR VM.
- [ADR-0081](0081-unit5a-v1-bundle-contract.md) is amended only to add TAR's approved dual-mode consumption of PPC `ERPNext` and OT data (scoped read-only live local PPC connectors on Mac plus pinned PPC-generated observable projections on the 4 GB VM), while keeping `ADR-0081`'s locked `unit5a-v1/` offline contract and additive publication outside `PPC-018` unchanged.
- **Scoped read-only and `INFO-001` boundary for live local connectors:** Because PPC's local PostgreSQL and TimescaleDB instance (`infra/postgres/init-databases.sql`) consolidates six schemas (`ctrm`, `historian`, `evidence`, `dagster`, `silver_staging`, and `workflow_state`, including `workflow_state.users` with `password_hash` and `workflow_state.role_assignments`), every live local connection method from `tar-twin-frozen-worklist-demo` to PPC (whether a scoped read-only database identity or a PPC-owned observable API) must enforce `INFO-001` role grants and as-of cutoff rules inside PPC. Integration tests must include negative checks proving denial of out-of-scope schemas and non-Unit-`5A` records, wrong-role records within Unit `5A`, and post-cutoff records within Unit `5A`.
- `README.md`, `PPC-GUIDE-001`, `PPC-LOG-001`, and `scripts/build_newcomer_deck.py` (`PPC-DECK-001`) record PPC's root-world-model guideline while preserving `ADR-0042` (`enterprise-people-graph` remains excluded from PPC v1).
- **2026-12-05 note (extended by [ADR-0083](0083-unit5a-v2-domain-bundle-and-observable-query-contract.md)):** Defines the additive `unit5a-v2/` domain bundle schema and principal-grant `INFO-001` observable query contract for `tar-twin-frozen-worklist-demo`.
