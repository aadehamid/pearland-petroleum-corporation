---
status: Decided
date: 2026-12-23
amends: ADR-0091
extends: ADR-0046, ADR-0050, ADR-0056, ADR-0080, ADR-0082, ADR-0090
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-23-world-model-v2-wayfinder-213.md
---

# ADR-0098. World Model v2 governed live headless Branch write-back and verification matrix

## Context

Running live headless Commercial, Operations, and Supply Chain workflows over PPC v2's immutable history requires strict dual-time isolation, multi-system saga safety, and formal liveness guarantees. `ADR-0091` previously deferred TLA+/TLC. Wayfinder tickets [#226](https://github.com/aadehamid/pearland-petroleum-corporation/issues/226) and [#233](https://github.com/aadehamid/pearland-petroleum-corporation/issues/233) locked the live write-back contract and three-tier verification matrix.

## Decision

Summarizes the decisions whose accepted options and owner replies are saved verbatim in [answers/2026-12-23-world-model-v2-wayfinder-213.md](answers/2026-12-23-world-model-v2-wayfinder-213.md) (from [#226](https://github.com/aadehamid/pearland-petroleum-corporation/issues/226) and [#233](https://github.com/aadehamid/pearland-petroleum-corporation/issues/233)):

- Fork live headless runs as isolated forward `Branch`es from `2028-04-01T05:00:00Z` (Unit 5A `T-0`) or a later committed close checkpoint on Tier C (`1 m`, Tier D on triggers). Keep closed history (`2025-07` through `2028-03`) immutable; baseline promotion requires a separate human-governed step.
- Lock the 5-stage Unit 5A 8-hour early-completion chain (`turnaround.activity.completed_early` on `ppc.v2.<branch_id>.<source_system>.<event_type>.v1`, `Asset Availability` + `POTENTIAL_EXPOSURE`, `Pyomo`/`HiGHS` LP + `OR-Tools` CP-SAT, `Available-to-Promise` + `Margin-at-Risk`, ranked Commercial `Option` proposals disjoint from `Instruction`/`Decision`).
- Keep L0 to L2 OT telemetry unidirectional read-only across a simulated Purdue DMZ (`PROHIBITED` autonomous writes per `ADR-0056`). Route L3 and L4 writes exclusively through per-system idempotent ACL connectors. Keep unapproved what-if `Branch` drafts in PPC's branch-scoped staging ledger until human review or authorized execution.
- Define additive `2.0.0` schemas (v1 frozen) for `outbox_entry`, `action_proposal`, `action_authorization` (canonical `workforce_v2` roles, `acting_for_assignment_id`, server-enforced `proposer != approver` and `approver_is_human: true`, **Operational Permit** checks, Lab-only **Release Authorization**), and `action_receipt` plus a `writeback_step_receipt` saga ledger (`RETRYING`, `PARTIAL`, `COMPENSATED`, `CONFLICT_STALE_REVISION`, `DEAD_LETTERED`).
- Enforce all five fail-closed rules (`STALE`/`BAD` telemetry blocks consequential writes; stale revision yields `CONFLICT_STALE_REVISION`; `DENIED`/`EXPIRED` are terminal; partial saga failures retry transiently, dead-letter non-transient errors, compensate explicitly, or halt with `MANUAL_RECONCILIATION_REQUIRED`; same `idempotency_key` + mismatched digest quarantines for `IDENTITY_STEWARD`). Evaluate causal order and expiry on logical UTC `Z` clocks, never host wall-clock. Raise `RECOVERY_GAP` on restart and pause outbound consequential write-backs until reconciled.
- Adopt the three-tier (`P0`/`P1`/`P2`) safety-and-liveness matrix across all 8 v2 boundaries. Extend existing Quint models and add only `v2_writeback_saga.qnt` and `v2_cutoff_and_authority.qnt`. Amend `ADR-0091` solely for `#226` liveness/fairness: run safety in Quint/Apalache and liveness under explicit fairness in Quint's TLC backend (`--backend=tlc`), falling back to minimal native TLA+/TLC only if Quint `0.35.0` cannot express a required fairness constraint. Pair formal models with real competing-process POSIX/SQLite WAL lock and crash-recovery tests.
- Require executed mutation/fault-injection negative controls for every `P0` and `P1` gate, model-to-code correspondence manifests with sync commits flagging `VERIFICATION_DRIFT`, `ppc-verification/1` extended with `INCONCLUSIVE`/`TIMEOUT`/`UNSUPPORTED`, Home's three-record `verification-evidence.md` for `P0` properties and formal-check/release-gate changes, and `INCONCLUSIVE` blocking completion of any affected claim (narrowing CrossHair `allow_inconclusive` to entries backed by a finite `*_boundary` check and secondary discharge). Keep `pstack` workflows strictly local and operator-invoked (`ADR-0091`).

## Consequences

- `ADR-0091` is amended solely to permit TLC-based liveness checking for `#226` write-back fairness properties; all other deferred tools stay deferred. `ADR-0046`, `ADR-0050`, `ADR-0056`, `ADR-0080`, `ADR-0082`, and `ADR-0090` are extended.
- Implementation work, formal models, and evidence reports are tracked in specification [#257](https://github.com/aadehamid/pearland-petroleum-corporation/issues/257).
