# PPC J29 Hardening Specification

**Status:** Draft for owner review (implementation starts after owner approval; PPC `#148` and Backcasting `#17` remain open)
**Date:** 2026-12-20 (America/Chicago)
**Baseline revisions:** `pearland-petroleum-corporation` `e679a21`, `downstream-backcasting` `eb4ea4a`
**Source review:** `Backcasting-J29-recheck-2026-12-20` (reproduced locally on detached `eb4ea4a` and `e679a21`: 6 prior properties confirmed, 1 pricing property confirmed, 9 new witnesses reproduced in ordinary Python)

## 1. Why issues kept reappearing

Two rounds of point fixes closed the five original CrossHair failures and reconciled the arithmetic (`$1,000` credit, `$42,000` paid, `$5,505` corrected contribution), yet nine new counterexamples appeared in the recheck. Four structural causes drove that loop:

1. **Scattered validation on raw dicts:** `evaluations/j29_customer_delivery.py` is 3,545 lines long and checks raw dicts separately in eight functions. Helpers such as `check_decision_view_immutability` and `evaluate_t60_decision_view` accept unvalidated dicts, bypassing causality and clock checks.
2. **Denylist instead of one closed schema:** Backcasting's `verification/producer_j29.py` uses denylists (`FORBIDDEN_GOVERNANCE_KEYS`, `FORBIDDEN_ID_MARKERS`) instead of a single closed schema (`extra="forbid"` like `backcasting/records.py`), so unchecked fields (`scope.contract`, `scope.purpose`) leak one at a time.
3. **Parallel fabricated models in the harness:** V05 invents an unrecorded `TK-REF-A-ULSD -> TERM-03` opening and replenishment; recovery hardcodes global `DK-J29-LOAD-{n}` keys and truncates fractional seconds; substitute reporting hardcodes `ORD-2026-06-ULSD-2901` and omits an explicit contract penalty field; T59 invents its own June 16 inactivity confirmation.
4. **Incomplete saved-evidence re-checks:** `scripts/verification_report.py::read_saved()` does not re-run `complete_j29_oracle()`, so stripping `input_digests` or `evaluations/j29_customer_delivery.py` from a saved pass still returns `cached`.

This specification replaces point patching with one strict contract, one source of truth, a clean stdlib split, and mandatory external inputs.

## 2. PPC world-model anchors

Every change must conform to the existing PPC world model and architecture rules:

| Anchor | Rule applied to J29 |
|---|---|
| [refinery_a_design_basis.yaml](../../../fixtures/golden/refinery_a_design_basis.yaml) | `TERM-03` is the Pasadena Distribution Rack (`mode: ["pipeline", "truck"]`, `storage_ulsd_max_bbl: 140000.0`). `SG = 0.840` is defined on `TK-301`/`TK-302`/`LINE-ULSD-DISP`, and `TERM-03` ULSD has two customer penalty rates (`$6.50/bbl` on `CUST-07`, `$7.25/bbl` on `CUST-11`). No `TK-REF-A-ULSD -> TERM-03` transfer line exists (`LINE-ULSD-DISP` runs `TK-301 -> TERM-01`). |
| Customer isolation | Keep synthetic customer `CUST-J29-01` (conforming to `TERM-03` ULSD truck bounds) and `contract.shortfall_penalty_cents_bbl = 650` (`SCENARIO_ASSUMPTION`, matching the `$6.50/bbl` `CUST-07` rate without reusing `CUST-07`). **Add** `CUST-07` to PPC's forbidden collision set in `#201` (today PPC forbids only `LOT-44`, `2026-09`, `2025-12`, `ops-2026-06`, and `scn-b-s2`; Backcasting already forbids `CUST-07`). |
| [PPC-INT-001](../04-source-integration/PPC-INT-001_Source_Lifecycles_and_Integration.md) | Sibling branches use separate outbox, inbox, `txn_app_id`, `table_name`, delivery keys, and release identifiers. Identical duplicates return prior receipts; same key with different digest is a conflict (conflict quarantine is implemented in `integration/outbox_inbox_service.py` and `PPC-PLAN-001`). |
| [PPC-016](../../PPC-016_Evidence_Decision_Provenance_and_Evaluation_Architecture.md) | Decision-time evidence records authored, effective, published, ingested, and read/decision times. Temporal leakage is a hard evaluation failure. |
| [ADR-0050](../../adr/0050-formal-verification-and-benchmark-stack.md) | Use Quint/Apalache, Z3, Hypothesis, analytical oracles, and existing gates first. Bend 2 remains deferred unless a concrete obligation exceeds those tools. |
| [ADR-0090](../../adr/0090-crosshair-symbolic-checks-for-pure-contracts.md) | Zero-counterexample CrossHair runs are bounded symbolic checks, not formal proofs. |

## 3. Settled design decisions (Q1–Q12)

1. **Parse once into a strict closed schema (Q1):** Replace ad-hoc raw-dict validation with one closed-schema parser (`extra` keys rejected). Every downstream helper accepts only validated objects and rejects unvalidated dicts.
2. **Source-derived V05 (Q2):** Remove unrecorded `TK-REF-A-ULSD` replenishment from V05. Derive every control volume, opening, draw, receipt, and closing balance directly from the validated `source` (`TERM-03` opens at `source["rack"]["opening_bbl"]`, closes at `800`/`900`/`880`). Verify each node before checking aggregate mass.
3. **Counterfactual substitute order identity (Q3):** Derive target `order_id` strictly from the verified `short_source` (reject mismatch with parent order or collision with `ORD-CTRL-01`). Add explicit `contract.shortfall_penalty_cents_bbl = 650` on **both** full and short contracts in `#201` (and mirror it in Backcasting `#40`, verifying live compatibility with `downstream-backcasting/verification/oracle.py::replay(raw)`). Label substitute restoration as an unapproved counterfactual calculation rather than fabricating `PO-SUB-*`/`LOT-SUB-*` IDs without dated source records.
4. **Required external evidence (Q4):** T59, T60, and R01–R05 accept no self-generated defaults. Expected delivery keys, inactivity confirmations, attributable rationale records (`order`, `branch`, `recipient`, `decision_id`, `delivered`, `seen_at`, `seen` with `delivered <= seen_at < cutoff`), and full `expected_scope` are required caller parameters; absent inputs return `UNKNOWN` or fail closed.
5. **Split at the stdlib boundary (Q5):** Move non-stdlib harness code (V05, SQLite/Delta recovery, R01–R05 execution, T58–T60, evidence packaging) into `evaluations/j29_harness.py`. Update `SUITES["j29"].inputs` in `scripts/verify_tests.py` to hash `evaluations/j29_harness.py` and migrate the crash-worker `-m` invocation off `evaluations.j29_customer_delivery`. Keep `evaluations/j29_customer_delivery.py` small and strictly pure-stdlib so Backcasting pins one small auditable file.
6. **Evidence integrity vs. unrelated flake (Q6):** Fix `scripts/verification_report.py::stale()` (called by `read_saved()`) so passing/cached `j29-oracle-live` rows re-run `complete_j29_oracle()` and verify source digests without overwriting genuine `failed` rows (note that `complete_dreal()` has the same `stale()`/`read_saved()` gap and should be handled separately or explicitly documented). Unify the duplicate oracle git-state helper inside the J29 work. Track the unrelated J24 CrossHair 10s timeout flake separately (`#204`).
7. **Customer and penalty anchor (Q7):** Keep `CUST-J29-01`, **add** `CUST-07` to PPC's forbidden collision set alongside `LOT-44`, `2026-09`, `2025-12`, `ops-2026-06`, and `scn-b-s2`, and declare `contract.shortfall_penalty_cents_bbl = 650` explicitly on both full and short contracts.
8. **Microsecond UTC precision (Q8):** Preserve full UTC microseconds end-to-end across JSON, SQLite, Delta, and expected-clock checks. Pin one canonical fractional-second formatting rule between America/Chicago source timestamps (currently rejecting 3-digit `.750` via exact `.isoformat()` equality) and UTC recovery timestamps (currently truncating via `%SZ`, while J24 strips trailing zeros).
9. **Two-step clearance contract (Q9):** Both PPC and Backcasting enforce `load[0].bbl <= grant[0].cumulative_bbl < load[0].bbl + load[1].bbl`, with load 2 blocked until `grant[1]` arrives after `assay[1]`. Enforce or scale `grants[0]["cumulative_bbl"]` in `_build_j29_short_delivery_source(second_load_bbl)` when `second_load_bbl <= 20`.
10. **Spec and ticket structure (Q10):** This spec is paired with five GitHub tickets (section 5), keeping PPC `#148` and Backcasting `#17` open for `OWNER_PENDING` governance and historical records.
11. **End-to-end verification stack (Q11):** Use all available repository verification tools (section 6). Keep Bend 2 deferred per `ADR-0050` and Backcasting `docs/evaluation.md`.
12. **Gate before coding (Q12):** Deliver this spec PR and all five tickets first, then wait for owner approval before implementing Ticket 1.

## 4. Defect and witness mapping

| Recheck item | Witness(es) | Required invariant | Ticket |
|---|---|---|---|
| Finding 1 / Spec 1: V05 closes wrong inventory | `review_additional.py` (`800` → `900`, short source) | Per-node opening, movement, and closing match `source` directly; zero unrecorded replenishment | PPC `#202` |
| Finding 2 / Spec 2: Substitute order misattribution & penalty | `review_additional.py` (`ORD-CTRL-01` swap) | Target `order_id` derived from verified `short_source`; control collision rejected; explicit `contract.shortfall_penalty_cents_bbl` in closed schema (full and short); labeled counterfactual | PPC `#201`, `#202`, BC `#40` |
| Finding 3 / Spec 4: T60 reliance & early credit | `timely_reliance`, `role_specific_rationale`, `no_early_credit` | Direct helpers require validated objects; `delivered <= seen_at < cutoff`; `order`, `branch`, `recipient`, and `decision_id` must match; snapshot digest includes scope and messages | PPC `#201`, `#203` |
| Finding 4: Cross-branch recovery keys & sub-second truncation | `branch_receipt_keys`, `review_additional.py` (`11:30:00.750`) | Separate per-branch inbox, `txn_app_id`, `table_name`, and `(branch_id, movement_id)` `delivery_key`/event IDs per `PPC-INT-001`; one canonical microsecond timestamp format | PPC `#201`, `#202` |
| Finding 5: Scope & coverage gaps | `same_terminal`, `unambiguous_population`, `consistent_scope` | Full `scope` required on every comparison; `CUST-07` added to PPC forbidden collision set; coverage keys include order and release; duplicate expected keys rejected; external inactivity record required | PPC `#201`, `#203`, BC `#40` |
| Finding 6 / Spec 3: T58 late grant & invalid source states | `proposal_must_be_conditional`, `slot_sequence` | Enforce source states and two-step clearance in PPC and Backcasting; separate T58 quantity (`401`) and late-grant timing (`> 11:00`) tests | PPC `#201`, `#203`, BC `#40` |
| Finding 7: Saved oracle pass loses digests | `review_saved.py` | `read_saved()` re-runs `complete_j29_oracle()` and checks recorded source digest; preserve genuine failure status | PPC `#203` |
| Maintenance: duplicated helpers | — | Single oracle git-state helper in PPC; single exact-string ID reader in Backcasting | PPC `#203`, BC `#40` |
| Wider PPC flake: J24 CrossHair 10s timeout | — | Diagnose and stabilize `check_j24_equipment_history.py:97-112` without weakening the assertion | PPC `#204` |

## 5. Tickets

| Order | Repo | Issue | Title |
|---|---|---|---|
| 1 | PPC | [#201](https://github.com/aadehamid/pearland-petroleum-corporation/issues/201) | J29 hardening (1/4): strict closed-schema parser and pure-stdlib split |
| 2 | PPC | [#202](https://github.com/aadehamid/pearland-petroleum-corporation/issues/202) | J29 hardening (2/4): source-derived V05, branch-scoped recovery, and counterfactual order identity |
| 3 | PPC | [#203](https://github.com/aadehamid/pearland-petroleum-corporation/issues/203) | J29 hardening (3/4): external-only T58–T60/R01–R05 checks and saved oracle integrity |
| 4 | Backcasting | [#40](https://github.com/aadehamid/downstream-backcasting/issues/40) | J29 hardening (4/4): strict closed-schema producer check pinned to hardened PPC |
| Separate | PPC | [#204](https://github.com/aadehamid/pearland-petroleum-corporation/issues/204) | Stabilize CrossHair 10s timeout flake on J24 `prop_replacement_preserves_cumulative_hours` |

Umbrella issues kept open for `OWNER_PENDING` items: PPC [#148](https://github.com/aadehamid/pearland-petroleum-corporation/issues/148) and Backcasting [#17](https://github.com/aadehamid/downstream-backcasting/issues/17).

## 6. End-to-end verification plan

Every implementation PR must run the applicable tools below before push and record exact results and omissions:

- **Quint + Apalache (`scripts/check_quint.sh`):** Discrete state-machine model for J29 two-branch recovery, delivery-key isolation, two-step clearance, and decision-time cutoffs (PPC `#202`).
- **Z3 (`z3-solver`):** Exact integer/fraction conservation, grant ceilings, and per-node inventory bounds.
- **Hypothesis:** Property-based fuzzing over randomized valid and mutated schedules, timestamps (including microseconds), IDs, scopes, and short deliveries.
- **CrossHair (`crosshair-tool==0.0.118`, `--report_all`):** Symbolic contract checks on the pure-stdlib J29 contracts (not a formal proof per `ADR-0090`).
- **OR-Tools CP-SAT:** Backcasting rack-timing study (`scripts/python.sh --rack-study`).
- **SQLite + Delta Lake + DuckDB crash subprocess recovery:** Both crash points, both retry orders, reopen idempotency, conflict quarantine, and canonical microsecond timestamps. Keep separate per-branch inboxes, `txn_app_id`, and `table_name` per `PPC-INT-001`, plus a dedicated shared-DB collision test confirming distinct branch-scoped `delivery_key`, `txn_app_id`, and `table_name` values do not collide or quarantine each other.
- **Live cross-repo parity:** Initialize `export PPC_CHECK_REPORT="$(python3 -m scripts.verify_tests start "$(python3 scripts/tree-state.py)")"`, set `BACKCASTING_ORACLE_PATH=/path/to/downstream-backcasting/verification/oracle.py`, and run `uv run --no-project --python 3.12 --with pyyaml --with numpy --with pandas --with pyarrow --with deltalake --with duckdb --with z3-solver==5.5.0.0 python3 -m scripts.verify_tests j29` (when Hypothesis fuzzing is added to `tests/test_j29_customer_delivery.py`, add `--with hypothesis` to this command and `scripts/check.sh`, and `"hypothesis"` to `SUITES["j29"].packages` in `scripts/verify_tests.py`); run Backcasting `scripts/python.sh -m verification.producer_j29 --ppc "$PPC_CHECKOUT"` in clean checkouts.
- **Regression suite + targeted mutants:** Turn all nine recheck witnesses into regression tests and confirm deliberate mutants fail. Any new Quint mutant key must include `_mutant_` so `scripts/verification_report.py` classifies its counterexample correctly.
- **Full gates (three separate PPC scripts/CI jobs):** PPC `scripts/check.sh`, PPC `scripts/check_quint.sh`, PPC `scripts/check_web_e2e.sh`, Backcasting `scripts/check.sh` (including 32 Playwright browser tests), independent review (`agy-review.sh`), Cursor Automation, and GitHub Actions CI.
- **Living docs on every follow-on implementation PR (`#201`–`#204`):** Append a row to `PPC-LOG-001` and regenerate its HTML (`python3 scripts/build_program_build_log.py --write`). Any PR changing `SUITES["j29"]` packages or Quint models must regenerate `PPC-REVIEW-008` first (`python3 scripts/build_world_model_compendium.py --write`), then `PPC-LOG-001`. When `#202` adds a Quint model or mutants, also update `scripts/quint_checks.py` (`MODELS`/`MUTANTS`), `verification/quint/model_witnesses.py`, `tests/test_j34_model_conformance.py`, `tests/test_verification_reports.py`, `PPC-GUIDE-001`, `scripts/build_newcomer_deck.py`, `tests/test_newcomer_deck.py`, and regenerate `PPC-DECK-001` (`uv run --no-project --with python-pptx python3 scripts/build_newcomer_deck.py --write`) before regenerating `PPC-REVIEW-008` and `PPC-LOG-001`.
- **Unavailable locally:** `dReal` (approved Docker image unavailable; applies to `PO-18` nonlinear FCC equations, not J29 integer/rational contracts).

## 7. Assessment of external verification tools

| Tool | Status for PPC / Backcasting | Rationale |
|---|---|---|
| `pstack` (`create-formal-verification-skill`, `maintain-formal-verification-skill`, `statechart`) | **Use alongside existing stack** ([ADR-0091](../../adr/0091-pstack-formal-verification-skills.md)) | Installed locally on operator workstations (`pstack 0.15.51`; not bundled in repository or CI). Generates project-local formal-verification skills tied to exact files, commands, and a sync commit (proving each check catches a deliberate break), maintains them after merges/refactors to separate drift from real bugs, and visualizes TLA+/TLC or Lean 4 results when those tools are used. |
| `z3-solver` | **Already used** | Exact proofs over logical models, conservation, bounds, and scheduling constraints. |
| `CrossHair` | **Already used** | Low-friction symbolic bug finding on typed pure-Python contracts (`ADR-0090`). |
| `Quint` (+ Apalache) | **Already used** | Bounded model checking (`--max-steps=8..12`) for safety invariants (liveness written as bounded response) inside `verification/quint/` with CI (`scripts/check_quint.sh`) and trace replay (`po09_trace.py`). |
| `TLA+` (TLC) | **Redundant now** | Explicit-state model checker over a **finite** reachable state graph with unbounded execution depth plus temporal fairness and liveness (`WF`/`SF`, `<>`, `~>`); infinite-domain proofs still require inductive invariants or a proof assistant (Z3, TLAPS, Lean). Deferred as redundant for PPC's current finite-bound models. Not installed locally (`tlc` absent). |
| `Deal` (`deal-solver`) | **Optional later** | Overlaps with CrossHair + Z3 for simple pure functions; adds another contract decorator and solver wrapper with no gap shown today. |
| `Nagini` | **Deferred** | Requires Viper + a restricted statically typed Python subset; high rewrite cost compared to Quint + Z3 + Hypothesis + CrossHair. Not installed locally. |
| `Dafny` | **Deferred** | Deferred by `ADR-0050`; requires writing logic in Dafny and compiling to Python. Not installed locally. |
| `Lean` / `testme-lean` | **Deferred** | External proof assistant; side-by-side Lean proofs or early `testme-lean` translation only make sense for a specific universal theorem that Z3/Quint cannot discharge. Not installed locally. |
| `Bend 2` | **Deferred** | Deferred by `ADR-0050` and Backcasting `docs/evaluation.md` unless a concrete obligation exceeds existing tools. Not installed locally. |

## 8. Still `OWNER_PENDING` (not closed by these tickets)

- `G0`, `B00`, and `G1`.
- Source custodians, departmental signatories, release authority, access terms, live inspection permission, and real signatures.
- Historical storm/weather vintage, nomination and reservation records, and contract revision history.
