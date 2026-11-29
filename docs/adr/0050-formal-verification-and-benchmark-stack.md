---
status: Decided
date: 2026-11-26
source_answers: docs/adr/answers/2026-11-26-first-principles-grill.md#round-3-2026-11-26
---

# ADR-0050: Formal verification and empirical validation stack

## Context

In T26 and T74 the owner asked where formal verification and battle-tested engineering equations apply across PPC. Seventeen formal-methods tools were reviewed, and `PPC-ENG-001` and `PPC-VERIFY-001` left tool selection open. Adopting four or five separate proof languages introduces specification drift, whereas a tight two-tool formal core paired with independent engineering benchmarks covers every discrete, algebraic, and continuous obligation.

## Decision

The owner accepted Round 3 Q15 via "Yes to all." (`docs/adr/answers/2026-11-26-first-principles-grill.md`):

- Accepted recommendation: "Yes. Lock Quint, Python/Z3 with Hypothesis, and independent engineering benchmarks as the primary verification stack, keeping Alloy, Dafny, Kani, and Bend 2 deferred until a concrete obligation requires them."
- Primary assurance stack:
  1. Quint (checked by Apalache/TLC) for discrete state machines, event ordering, idempotent retry, branch isolation, reader-as-of cutoffs, and approval lifecycles.
  2. Python with `z3-solver` and Hypothesis property-based tests for exact conservation and feasibility invariants.
  3. Independent published engineering benchmarks and analytical oracles for continuous numerical convergence and empirical refinery credibility.
  4. Alloy 6, Dafny, Kani, and Bend 2 deferred until a concrete obligation exceeds Quint or Z3 (or a Rust component enters ICE/EDI).

## Consequences

- `PPC-VERIFY-001` and the proof-obligation register assign each material property to Quint, Z3/Hypothesis, analytical oracle, or empirical engineering benchmark, and label every unexecuted check `planned`.

## Post-review amendment note (2026-11-26)

- **Extended by [ADR-0056](0056-identity-steward-action-thresholds-and-refinery-a-parameters.md) (owner-delegated stand-in Claude Fable 2):** Splits `PO-12` into `PO-12a` (Refinery A plausibility signed by Hamid Adesokan at `WP-1` exit) and `PO-12b` (measurable Planning LP calibration error at `WP-3A` exit) and pins numerical tolerances (`<= 1e-9` mass/element residual, ODE `rtol` `1e-10`).
- **Amended by [ADR-0064](0064-r4-live-r2-r5-standin-databricks-wp8a-and-quint-ci.md) (2026-11-28):** Promotes `verification/quint/` (`PO-01`, `PO-03`, `PO-08`, `PO-09`, `PO-10`) from planned CI execution to an active GitHub Actions Quint verification gate (`quint typecheck` and `quint verify` via `scripts/check_quint.sh`).
- **Extended by [ADR-0070](0070-world-model-hardening-realism-skin-dynamic-fcc-and-assurance.md) (2026-11-29):** Adds `dReal4`, `Levels A–E` acceptance gates, and `CEP-FCC-Benchmark` statistical validation to the post-Slice-1 hardening assurance plan, requiring each tier's new `PO-*` obligations to be registered as `planned` in `PPC-REVIEW-004` before implementation starts.
- **Extended by [ADR-0071](0071-world-model-hardening-po13-po20-levels-a-e-tolerances-and-v2-tag-boundary.md) (2026-11-29, owner-delegated stand-in Claude Fable 5.2):** Registers planned rows `PO-13` through `PO-20` and concrete `Levels A–E` starting tolerances (`A1`–`E7`) in `PPC-REVIEW-004` (`1.2.0`).
