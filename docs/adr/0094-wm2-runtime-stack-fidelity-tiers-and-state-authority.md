---
status: Decided
date: 2026-12-23
amends: ADR-0043
extends: ADR-0046, ADR-0070, ADR-0080, ADR-0088, ADR-0090
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-23-world-model-v2-wayfinder-213.md
---

# ADR-0094. World Model v2 runtime stack, fidelity tiers, and state-authority matrix

## Context

`ADR-0043` set a uniform 1-minute canonical balance step across Refinery A. PPC v2 spans 36 continuous months plus discrete operational and commercial queues, inventory valuation, double-entry settlement, and crash-safe finance postings. Wayfinder research [#219](https://github.com/aadehamid/pearland-petroleum-corporation/issues/219) and reconciled grilling ticket [#222](https://github.com/aadehamid/pearland-petroleum-corporation/issues/222) resolved the runtime stack, fidelity tiers, and state-authority rules.

## Decision

Summarizes the decisions whose accepted options and owner replies are saved verbatim in [answers/2026-12-23-world-model-v2-wayfinder-213.md](answers/2026-12-23-world-model-v2-wayfinder-213.md) (reconciled ruling on [#222](https://github.com/aadehamid/pearland-petroleum-corporation/issues/222), owner reply `"yes to all"`):

- Keep `RefineryWorldKernel`, `PairedTransferState`, `IntervalControlState`, `CasADi` + `SUNDIALS IDAS` (`MUMPS`-only `Ipopt`), `thermo`, `chemicals`, `CoolProp`, `Pyomo`/`HiGHS`, `OR-Tools` CP-SAT (offline planner only), `Z3`, `Quint`, `Hypothesis`, `dReal4`, and `CrossHair`. Defer or reject `IDAES`, `eventsourcing`, `Mesa`, `Stockpyl`, `HELICS`, `SimPy 4.1.2`, and `python-accounting 2.1.0` for v2.
- Enforce a 9-domain single-writer matrix with Lab/Quality separate (owning assays and **Release Authorization**; Plant/Physics clears `QUALITY_HOLD` only on consuming a valid release event), Maintenance/TAR owning **Operational Permit**, Access/Grants owning **Access Grant** and cutoffs, and Commercial/CRM reading credit status from Finance/GL without mutating balances.
- Keep `RefineryWorldKernel` as sole master clock in UTC `Z` microseconds (`min(target_utc, next_WorldEvent, grid_step, next_discrete_queue_event, next_control_interval)`), routing all random draws through `kernel.draw_uniform(stream_key)`.
- Extend and amend `ADR-0043` with three conservation-exact fidelity tiers: `1 h` Tier R (about 26,280 steps across 36 months) outside active scenarios, `1 m` Tier C (`ADR-0043`) inside active scenarios and `scn-c-harvey-2017`, and Tier D `CasADi`/`IDAS` dynamic windows (plus optional `1 s` telemetry). Require hard boundary tolerances (`<= 1e-6` mass/element/sulfur, `<= 1e-4` energy, `0`-cent GL), explicit delta logging, halt on violation, and `restate()` on a new `Branch` strictly for corrected physical inputs.
- Keep **Canonical World** physics fault-free; isolate all measurement faults, lag, duplicates, and restatements in read-side **Source Record** adapters driven by hidden priors.
- Add a pure-Python deterministic `heapq` resource-queue companion (`ppc-resource-queue/1`, FIFO within priority `(priority, enqueued_at_utc, slot)`, non-preemptive except safety/trip/breakdown/`QUALITY_HOLD`, zero silent drops).
- Own refinery settlement rules and a thin double-entry subledger in PPC (moving weighted-average perpetual valuation, exact `Fraction` math, `ROUND_HALF_EVEN` to integer cents with a rounding-variance account, provisional-to-final pairs, fail-closed `UNKNOWN_COST` as `None`, USD-only, hard credit limits with explicit Credit Manager overrides). Persist `FinancePostingOutboxAdapter` in the shared SQLite WAL database with `AtomicStagingInboxService`, dead-lettering non-transient errors and raising `RECOVERY_GAP` on missing restore tails.
- Require the 5-field typed command envelope (`idempotency_key`, `effective_at_utc`, `source_domain`, `target_domain`, `authorization_ref`), `_restore_in_place`-parity rollback, and one atomic composite SHA-256 checkpoint manifest per `Branch`.

## Consequences

- `ADR-0043` is amended for quiet-history Tier R stepping while keeping `1 m` Tier C intact. `ADR-0046`, `ADR-0070`, `ADR-0080`, `ADR-0088`, and `ADR-0090` are extended without altering `_MODEL`-hashed kernel files.
- Specification [#257](https://github.com/aadehamid/pearland-petroleum-corporation/issues/257) tracks implementation tickets.
