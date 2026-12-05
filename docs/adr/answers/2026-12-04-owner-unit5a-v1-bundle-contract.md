# Owner Ruling Record: Unit 5A `unit5a-v1/` Bundle Contract and Downstream Flow (`ADR-0081`)

- Date: `2026-12-04` (local `America/Chicago`, session started `2026-12-04 23:15 CST`; `2026-12-05T05:15Z`)
- Channel: Direct interactive owner session in Antigravity CLI (`personal-agent-skills` Home Repo)
- Authority: Owner (Hamid Adesokan)
- Governing ADR: [ADR-0081](../0081-unit5a-v1-bundle-contract.md)

## Verbatim owner specification and authorization

1. Locked contract of `unit5a-v1/`, non-negotiable v1 boundaries, and Step 1 decisions supplied by the owner on `2026-12-04`:

   > Architecture and one-way flow
   >
   > PPC (private world authority) -> builds + zero-leak scans locally -> unit5a-v1/ (single bundle, bundle_manifest.json with SHA-256 and timestamp_basis: "logical") -> plant/ (EDI structured-dexpi-v1.0.0 graph + SCN-005/SCN-008), ot/ (ICE ice-contracts-v1.2.0, eu_float, L71, ppmw->P1), context/ (ECE ece-contracts-v1.0.0 cutoff, RBAC, provenance across 2025-2028) -> committed snapshot in TAR: data/upstream/unit5a-v1/ -> TAR (public, 100% offline).
   >
   > 1. Contract decisions: Write the PPC ADR citing ADR-0057 and ADR-0079 with six explicit decisions for adr_graph.py check: PPC as Unit 5A author and TAR as vendored consumer; pydexpi==2.1.0 pin matching TAR's three pinned locations; DEXPI class choice (ProcessInstrumentationFunction for instruments and SpringLoadedAngleGlobeSafetyValve for PSVs) mapped onto unchanged EDI canonical-world.schema.json; projection-only ppmw -> P1 * 1e-4 (plus LT -> pct) keeping refinery_a_ot_tags_v2.yaml and ice-contracts-v1.2.0 unchanged; the many-to-one tag rule as the single namespace bridge; and raw/documents/unit5a_tar/v1.0.0/ as an additive R2 prefix outside PPC-018 with timestamp_basis: "logical". Add D21 to TAR's docs/decisions.md (including the May 2026 versus March 2028 timeline crosswalk) and update AGENTS.md:38 to D1 to D21 in the same PR.

2. Explicit `/goal` execution authorization and night-run delegation on `2026-12-04`:

   > /goal work through the goals until everything is none with no obvious or hidden issues. When you finish a logical group of work ask pi for a second opinion in addition to the indepedent reviews which may be a small piecse of work. Sue clear writing for any writing that a human will consume. use way of working and continue with night runs. Do great wpok. Rememebr we are trying to build a cohesive world in a complexe landscape of different capabilities . The data for each of these capabilities must be resuabele and reinforcing or agumenting that it feels like everything is coming out of a refinery even thugh there are diiferent probelms being solved by the different repo.
