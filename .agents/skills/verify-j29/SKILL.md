---
name: verify-j29
description: Verify PPC J29 customer delivery invariants (closed schema, two-step clearance, branch-scoped recovery, source-derived V05, external-only T58-T60/R01-R05, and cutoff immutability). Use when changing J29 replay, harness, Quint model, CrossHair contracts, or saved oracle integrity checks.
---

# Verify J29 customer delivery

Run this skill before pushing changes to the J29 delivery contract, harness, Quint model, CrossHair properties, or saved oracle verification.

## Sync commit and coverage

- **Sync commit:** `cca78af` (`main` after PRs #206, #207, #208, and #209)
- **Move the sync commit forward** only after re-running every command below and confirming the invariants still describe the code at the new landed commit. Use `/maintain-formal-verification-skill` when `pstack` is installed to separate drift from real bugs.
- **Covered files and entry points:**
  - `evaluations/j29_customer_delivery.py` (`parse_j29_source`, `J29Source`, `require_j29_source`, `check_scope_compatibility`, `check_decision_view_immutability`, `validate_r01_r05_bundle`, `verify_j29_tickets_exact`, `verify_j29_positions`, `replay_j29_delivery`, `replay_j29_partial_service`, `format_canonical_utc`)
  - `evaluations/j29_harness.py` (`run_j29_v05_paired_transfer_check`, `_branch_recovery_config`, `_make_recovery_event`, `run_j29_r11_t30_recovery_check`, `_check_expected_delivery_keys`, `evaluate_t60_decision_view`, `run_j29_t58_t60_checks`, `build_j29_evidence_package`)
  - `verification/quint/j29_delivery_isolation.qnt` (bounded safety model `safety_all`, depth `10`, and mutants `j29_mutant_global_key`, `j29_mutant_early_load2`, `j29_mutant_late_leak`)
  - `verification/crosshair/check_j29_delivery.py` (`14` properties, `--report_all --per_condition_timeout=30`)
  - `scripts/verification_report.py` (`complete_j29_oracle`, `stale`, `_oracle_git_state`)
  - `tests/test_j29_customer_delivery.py`

## Properties verified

1. **Closed immutable schema:** Invalid, missing, or extra keys and raw dicts fail closed at parse time (`parse_j29_source`), and `J29Source._data` stays deeply immutable.
2. **Branch-scoped recovery keys:** Full and short branches never collide or quarantine each other in a shared SQLite inbox, and microsecond UTC clocks (such as `.75Z`) round-trip losslessly.
3. **Two-step clearance:** Load 2 never executes before confirmatory assay 2 and grant 2 (`load[0].bbl <= grant[0].cumulative_bbl < load[0].bbl + load[1].bbl`).
4. **Source-derived V05:** Node balances (`800` full, `900` `+100`, `880` short) derive from validated `source` without unrecorded `TK-REF-A-ULSD` replenishment.
5. **External-only checks and cutoff immutability:** R01-R05 require all 13 `expected_scope` fields and `expected_lot`; T59 rejects duplicate expected keys and returns `UNKNOWN` without external inputs; T60 enforces `delivered <= seen_at < cutoff` and attribution; `stale()` re-runs `complete_j29_oracle()` on saved passes.

## Commands

Run from the repository root:

```bash
# 1. Full J29 suite (unittest, Hypothesis, V05, R11/T30 crash recovery, T58-T60, CrossHair 14/14, live Backcasting parity if sibling exists)
export PPC_CHECK_REPORT="$(python3 -m scripts.verify_tests start "$(python3 scripts/tree-state.py)")"
uv run --no-project --python 3.12 --with deltalake --with duckdb --with hypothesis --with pyarrow --with z3-solver==5.5.0.0 \
  python3 -m scripts.verify_tests j29

# 2. CrossHair symbolic contract check (30s per-condition timeout)
PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
  python -m crosshair check --report_all --per_condition_timeout=30 verification.crosshair.check_j29_delivery

# 3. Quint / Apalache model check and counterexample mutants (9 specs, 18 mutants)
scripts/check_quint.sh

# 4. Saved oracle integrity and J34 model conformance
uv run --no-project --python 3.12 --with pyyaml --with numpy --with scipy --with deltalake --with duckdb --with pyarrow \
  --with jsonschema --with fastapi --with httpx --with python-multipart --with argon2-cffi --with pyomo --with highspy \
  --with z3-solver==5.5.0.0 --with hypothesis --with python-pptx \
  python3 -m unittest tests/test_verification_reports.py tests/test_j34_model_conformance.py
```

If `downstream-backcasting` is checked out as a sibling (or `BACKCASTING_ORACLE_PATH` is set), command 1 also runs live `j29-oracle-live` parity.

## Reading failures

- **Real bug vs. modeling error:** Reproduce a failing witness directly against `evaluations/j29_customer_delivery.py` or `evaluations/j29_harness.py`. If ordinary Python accepts the bad state, fix the code and keep the failing check. Update the model only when the intended contract changed and the owner approved the change.
- **Expected mutant counterexamples:** `scripts/check_quint.sh` requires `j29_mutant_global_key`, `j29_mutant_early_load2`, and `j29_mutant_late_leak` to fail with real Apalache counterexamples. A mutant that passes means a guard or invariant became vacuous.

## Scope limits

- CrossHair zero-counterexample runs are bounded symbolic checks, not formal proofs (`ADR-0090`).
- Apalache checks `j29_delivery_isolation.qnt` to `--max-steps=10` for safety invariants only; it does not prove unbounded depth or temporal fairness.
- `PPC #148` and `downstream-backcasting #17` remain open for `OWNER_PENDING` governance, signatures, custodians, access grants, inspection permission, and historical records.
- `scripts/verification_report.py::stale()` re-runs `complete_j29_oracle()`; the parallel `complete_dreal()` gap is outside this skill.
