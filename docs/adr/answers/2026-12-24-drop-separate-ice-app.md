# Owner answers: drop separate ICE fullstack app (2026-12-24)

Source: interactive session on 2026-12-24 (America/Chicago), following `ADR-0099` (`PR #278`).

## Turn 1 — Owner question

> Do we really need a full app for industrial context engineering?

## Turn 1 — Assistant reply (verbatim)

> No. You do not need a separate fullstack web app for `industrial-context-engineering` (ICE) right now.
>
> ICE is mostly schemas, declarative tag-to-ISA-95 mapping rules, UNECE unit conversions, and a Sparkplug B / MQTT publishing pipeline (`ice-contracts-v1.2.0`). The things a person actually needs to look at are small and read-only: the UNS topic hierarchy, Sparkplug B and OPC UA health, the 6-class tag harmonization mapping table, and any unmapped or failing tags. A lightweight diagnostic view inside PPC's `apps/web`, `engineering-drawing-intelligence`, or `tar-twin-frozen-worklist-demo` covers that with much less overhead than maintaining another fullstack deployment.
>
> A standalone ICE app only earns its keep if you plan to demo or ship ICE by itself to external OT teams with zero PPC context (for example, letting them upload their own tag lists and inspect live Sparkplug feeds). If you want to drop the separate ICE app from `ADR-0099` (`PR #278`), I can record that narrowing after `PR #278` and PR 2 finish.

## Turn 2 — Owner confirmation and follow-up question

> Yes please . But how do we show the connection or integration of operational data with commercial? Are going to use ERONext for this or open metadata?

## Turn 2 — Assistant reply (verbatim, non-normative note)

Note: the sentences below saying "ERPNext shows the commercial transactions" and "OpenMetadata shows catalog, ownership, quality, and data lineage" are conversational shorthand; per `ADR-0080`, `ADR-0094`, `ADR-0095`, and `ADR-0098`, PPC's commercial contract/order module (projected to Twenty CRM) and canonical double-entry subledger retain write ownership while ERPNext serves order-to-cash, procurement, and maintenance work-order projections/connectors, and per `ADR-007`, `ADR-011`, `ADR-012`, `ADR-0080`, and `ADR-0095`, OpenMetadata serves as the observable catalog and governance plane contextualizing assets, owners, Great Expectations quality results, and OpenLineage data lineage.

> Neither one shows the whole connection by itself. ERPNext, OpenMetadata, and PPC's own context explorer each cover a different layer of the operational-to-commercial chain.
>
> ERPNext shows the commercial transactions. It holds orders, deliveries, invoices, credits, payments, and inventory postings that tie back to physical movements and lots (for example, a refinery dispatch movement matching a customer invoice or a short-delivery credit). It is good for demonstrating order-to-cash and accounting truth, not plant telemetry, scheduling choices, or cross-system lineage.
>
> OpenMetadata shows catalog, ownership, quality, and data lineage. It connects source tables, Delta datasets, data products, glossary terms, and owners so a viewer can trace where a metric came from and whether quality checks passed. It does not execute operational trade-offs or show live decision history.
>
> PPC's `apps/web` backed by Relate v1.4.0 (`@relate/relate-wasm` in the Interactive Enterprise Context Explorer) is where you actually show the end-to-end operational-to-commercial story in one place. It traverses the live chain from an OT event or unit derate, through schedule and `Option` alternatives, into movements, lots, ERPNext commercial records, `Crosswalk Assertion` links, and margin impact. `downstream-backcasting` then complements that with the historical lens (what was known at `cutoff_utc`, what decision happened, and what variance or recoverable margin resulted).
>
> In that setup, `industrial-context-engineering` feeds clean, harmonized OT tags, unit conversions, and UNS health into the left side of the chain, so a diagnostic view inside PPC `apps/web` (or `tar-twin-frozen-worklist-demo` / `engineering-drawing-intelligence`) is enough without a separate ICE app.
>
> Since PR `#278` (`ADR-0099`) is already mid-CI, I will leave it alone until it finishes and then record a short follow-up amendment dropping the separate ICE app (quoting your confirmation here). Let me know if you also want that same amendment to capture hosting `enterprise-context-engineering` UI inside `downstream-backcasting`, or keep ECE separate for now.
