---
status: Decided
date: 2026-12-23
amends: ADR-0064
extends: ADR-0042, ADR-0053, ADR-0056, ADR-0081, ADR-0082, ADR-0083
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-23-world-model-v2-wayfinder-213.md
---

# ADR-0097. World Model v2 observable projections and four-ontology bridge contract

## Context

`ADR-0064` held `WP-7` ontology consumption until `ds-business-process/1.0` shipped, while sibling repositories diverged on `Scope`/`Contract` fields, local synthetic worlds, and ad-hoc role lists. Wayfinder tickets [#224](https://github.com/aadehamid/pearland-petroleum-corporation/issues/224) and [#225](https://github.com/aadehamid/pearland-petroleum-corporation/issues/225) locked the cross-repository observable projection contract and four-ontology bridge requirements.

## Decision

Summarizes the decisions whose accepted options and owner replies are saved verbatim in [answers/2026-12-23-world-model-v2-wayfinder-213.md](answers/2026-12-23-world-model-v2-wayfinder-213.md) (owner replied `"yes to all"` on both [#224](https://github.com/aadehamid/pearland-petroleum-corporation/issues/224) and [#225](https://github.com/aadehamid/pearland-petroleum-corporation/issues/225)):

- Ship one standalone `observable_projection_manifest.json` under `exports/world_bundle/v2/observable/<bundle_version>/` with zero `hidden_truth` fields, default-excluded `r25_holdout`, explicit header fields (including `semantic_release` SHA-256 digests and `observable_cutoff`), and slice refs. Enforce two-tier verification: producer `leak_audit` (value plus 256-bit CSPRNG canary scanning) and consumer gate (`expected_manifest_sha256`, exact file completeness, `OBSERVABLE_ONLY_FORBIDDEN_TOKENS`, fail-closed cutoff and **Access Grant** checks).
- Ship `conformance/parity_vectors.json` inside every `WorldExportBundle` v2 (zero hidden truth) gating every consumer lockfile bump. Define one Draft 2020-12 canonical superset schema (`additionalProperties: false`) driving closed-key checks and read-only consumer projections.
- Keep `unit5a-v1/`, `unit5a-v2/`, `exercise-ref-a`, `rack-september`, and `producer_j29.py` frozen. Move `downstream-backcasting` v2 runs onto the pinned `backcasting` projection. Keep PPC as owner of canonical Unit 5A data and exact `$1,979,059.40/day` LP LPO while limiting `tar-twin-frozen-worklist-demo`'s `jobs/generate_scenario.py` to UI/workshop packaging (`$2,000,000/day` labeled `SCENARIO_ASSUMPTION`) with dual-mode delivery. Keep `ECE`, `ICE`, `EDI`, and `EPM` company-agnostic with zero PPC runtime dependency.
- Amend `ADR-0064` to lift the `WP-7` ontology hold for v2 by upgrading `epm.adapter.json` to `APPROVED_UPSTREAM_RELEASE` against issued `downstream-ontology-1.0.1` (`0ed2dc7b`, 13 modules, `package-index` SHA-256 checksums), explicitly recording open upstream items (16 held `market-data` terms, `DPROD 1.0 beta 2`, owed Backcasting repoint).
- Adopt the four-layer namespace split and `BC-REUSE-01` map-before-import rule (no blanket `owl:imports`). Hand off entity, event, and relation requirements for Downstream Operations and Plant and ECE-core plus thin Backcasting to the Ontology Engineering Capability (avoiding `P-Plan` functional `correspondsToStep` and Velitchkov `Option` subclass of `Decision`, keeping **Release Authorization** separate from `AssayResult`, **Operational Permit** separate from **Access Grant**, **Reliance Link** separate from access, and `Option` disjoint from `Instruction`/`Decision`).
- Ban `owl:sameAs` for source-to-canonical ID linking; standardize on reified effective-dated **Crosswalk Assertion** records under `IDENTITY_STEWARD` failing closed to `UNRESOLVED`. Express unit conversions (`ppmw` vs `P1` factor `0.0001`) as explicit edges.
- Require all eight executable cross-ontology competency and negative-control gates (in `pyshacl`, Oxigraph SPARQL, and Relate Cypher) plus an RDF-to-LPG loss report before every `semantic_release` bump.

## Consequences

- `ADR-0064` is amended for v2 ontology release adoption; `ADR-0042`, `ADR-0053`, `ADR-0056`, `ADR-0081`, `ADR-0082`, and `ADR-0083` are extended.
- This ADR records the v2 adapter upgrade decision; actual `epm.adapter.json` updates, schemas, and sibling migrations are tracked in specification [#257](https://github.com/aadehamid/pearland-petroleum-corporation/issues/257).
