---
status: Proposed
date: 2026-12-05
extends: ADR-0081, ADR-0082
authority: Proposed under Owner 2026-12-05 /goal execution (ratification pending)
source_answers: docs/adr/answers/2026-12-05-owner-ppc-root-world-model-and-visibility.md
---

# ADR-0083: Unit 5A `unit5a-v2/` Domain Bundle Schema and `INFO-001` Observable Query Contract

## Context

[ADR-0082](0082-ppc-root-world-model-sibling-coherence-and-visibility.md) established Pearland Petroleum Corporation (PPC) as the single root world model across all sibling capability repositories and approved dual-mode consumption for `tar-twin-frozen-worklist-demo`: live scoped PPC connectors locally on the owner's machine paired with PPC-generated pinned observable projections on the 4 GB TAR demo VM. Line 31 of `ADR-0082` noted that any follow-on `unit5a-v2/` bundle schema requires its own explicit contract.

On `2026-12-05`, owner Hamid Adesokan authorized autonomous `/goal` execution of the beyond-workshop TAR evolution plan (`tar-twin-beyond-workshop-plan.md`), which specifies the four-slice `unit5a-v2/` domain bundle (`ot/`, `erp/`, `schedule/`, `people/`). Per `ADR-0082` line 31, this contract stays in `Proposed` status until explicit owner ratification of the final `unit5a-v2/` schema after `/goal` review.

## Decision

1. **Additive `unit5a-v2/` domain bundle schema (`schema_version: "2.0.0"`):**
   - `generators/unit5a_v2_domain_bundle.py` generates four deterministic, observable `SYNTHETIC` (`timestamp_basis: "logical"`) domain slices rooted strictly in PPC's canonical Unit `5A` equipment master (`generators/unit5a_plant_spec.py`), `WM-3` hydroprocessing catalyst aging physics (`generators/wm3_plantwide_aging.py`), `ERPNext v15.58.0` `SITE-REF-A` / `REFA-U5A-*` item conventions (`ADR-0080`), and `$1,979,059.40/day` Pyomo LP outage economics (`ADR-0079`):
     - `ot/unit5a-iow-telemetry-t12-t0.json`: monthly T-12 to T-0 Unit `5A` operating telemetry and API RP 584 IOW exceedance series bounded strictly to each canonical instrument's unit, parent equipment tag, and calibrated range (`advisory_role: "operating_context_only"`).
     - `erp/unit5a-erpnext-projection.json`: `SITE-REF-A` turnaround items, long-lead POs (including 40 to 50 week items), kitting and substitution records, unregistered shadow-scope ERP work orders targeting Unit `5A` tags, and `TAR-5A-2025` craft-level actuals (`31-n6` and ISO 14224 failure-mode breakdown).
     - `schedule/unit5a-p6-baseline.json`: Primavera P6-shaped 28-day / 56-shift baseline (`BL-TAR-5A-2028-REV1`), 4D logistics objects, synthetic Control-of-Work permits, and Unit `5A` LP outage margin economics.
     - `people/unit5a-epg-roles.json`: synthetic site authority roles, craft daily headcount caps, and contractor review lane definitions (keeping `ADR-0042` intact: `enterprise-people-graph` remains excluded from PPC v1).
   - `bundle_manifest.json` pins SHA-256 digests and byte sizes for the exact four-file set and records a `scan_observable_bytes_v2` zero-leak receipt over both the manifest and every slice.
   - All frozen `ADR-0069` files, `fixtures/golden/refinery_a_design_basis.yaml`, `PPC-018` artifacts, and `ADR-0081`'s `unit5a-v1/` contract remain untouched.

2. **Fail-closed verification and `INFO-001` principal-grant observable reader:**
   - `verify_unit5a_v2_bundle` verifies an optional caller-pinned `expected_manifest_sha256`, scans `bundle_manifest.json` and all four required slices with `scan_observable_bytes_v2`, checks exact path completeness (no empty lists, missing slices, or extra entries), validates `unit_id == "5A"` and `provenance == "SYNTHETIC"`, and returns verified in-memory payloads so callers do not re-read unverified disk bytes.
   - `generators/unit5a_observable_query.py` (`Unit5AObservableReader`) binds every read to an authenticated `principal_id` checked against PPC-owned `principal_grants`, restricts queries to allowlisted schemas (`historian` for `ot`; `evidence` for `erp`, `schedule`, `people`) and `unit_id == "5A"`, and enforces `INFO-001` `as_of_utc` cutoffs without exposing post-cutoff totals or summaries.

### Application to the Unit 5A rehearsal

The proposed `U5A-REVIEW-01` register in `bundle_manifest.json` pins a single branch, subject, release, purpose, channel and authorization label for the replay. The source records a batch when it publishes it. Each role receives its own complete batch for one dataset and publication instant. The rehearsal issues an immediate receipt for each eligible role. A receipt has its own ID and time. A role cannot borrow another role's receipt. The reader checks each historical grant's recorded time and half-open effective interval at the same cutoff. A role may receive a batch before an individual joins. Test membership at the observation cutoff. A denial takes precedence. An undated role set gives no access.

The projection and the authenticated reader use `generators/unit5a_access.py`. The issuer verifies the register against a separate digest. The consumer pins the entire manifest. This replay has no branching or correction chains. Replaying the older four-file release without a grant history cannot grant historical access.

### Proposed planning supplement, 12 December 2026

The [owner requested PPC dependencies and crews](answers/2026-12-12-unit5a-network.md) for the Twin. The proposed `U5A-NET-01` file sits outside `unit5a-v2/`. It pins the original manifest and carries its own dated receipt. A consumer needs the exact schedule, people and network issues. No file, schema version or role in the earlier release changes. The supplement labels the authored logic and coverage as scenario assumptions. See the [replay and limits](../enterprise-architecture/08-implementation/PPC-GUIDE-001_System_Walkthrough_and_Build_Story.md). The parent contract remains proposed.

## Consequences

- `tar-twin-frozen-worklist-demo` may vendor and verify a pinned read-only copy of PPC-generated `unit5a-v2/` under `data/upstream/unit5a-v2/` for offline 4 GB VM execution while using the same `INFO-001` principal-grant and cutoff rules when reading live PPC data locally.
- Any future change to `unit5a-v2/` file paths or schema version requires updating this contract and re-verifying zero-leak and range invariants in `tests/test_unit5a_v2_domain_bundle.py`.
