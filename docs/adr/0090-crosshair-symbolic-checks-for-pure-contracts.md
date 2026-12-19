---
status: Decided
date: 2026-12-18
extends: ADR-0050
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-18-crosshair-symbolic-checks.md
---

# ADR-0090. CrossHair symbolic checks for pure-Python contracts

## Context

[ADR-0050](0050-formal-verification-and-benchmark-stack.md) locked Quint/Apalache, Python with `z3-solver` and Hypothesis, and independent engineering benchmarks as PPC's verification stack. During work on [#128](https://github.com/aadehamid/pearland-petroleum-corporation/issues/128) and [#129](https://github.com/aadehamid/pearland-petroleum-corporation/issues/129), Hamid Adesokan asked whether CrossHair belongs in the PPC toolset. An initial scratch probe with `crosshair-tool==0.0.118` and `z3-solver==5.5.0.0` found two real release-gate defects in `generators/equations.py` (`NaN` and `inf` inputs returning `RELEASE`) in under two seconds with zero added runtime dependencies.

## Decision

The full exchange is saved verbatim in [answers/2026-12-18-crosshair-symbolic-checks.md](answers/2026-12-18-crosshair-symbolic-checks.md).

Owner question (Turn 1):

> so it looks like we need crosshaor in our toolset. correct?

Agent recommendation answered by Turn 2 (middle paragraphs elided; full text in the answers file):

> Yes, as a targeted dev-only check for pure Python contract functions, not as a replacement for Z3, dReal4, or Quint.
>
> ... Do you want me to record a small ADR and add a targeted CrossHair step to scripts/check.sh in a separate PR after #128 and #129?

Owner reply (Turn 2):

> yes please. also do yu think we should add it to the way of working skills so that it si available to all agents

Owner follow-up (Turn 3):

> please always use cross hari where appplicable

## Implementation

Add `verification/crosshair/check_contracts.py` with side-effect-free PEP 316 `post:` contract checks covering pure stdlib-backed PPC contract functions:

- `lakehouse.delta.reader_as_of.parse_utc_timestamp` (strict aware UTC parsing and rejection of sub-microsecond 7-digit fractional timestamps).
- `generators.equations.evaluate_ulsd_release`, `evaluate_bob_and_e10_release`, `blend_sulfur_ppmw`, `blend_density_ideal_kg_m3`, and `evaluate_lot_release_eligibility` (rejection of `NaN`, `inf`, out-of-range inputs, invalid grades, spaced or cross-service routes, and non-finite outputs).

Run the module from `scripts/check.sh` with pinned dev-only packages and no runtime dependency change:

```bash
set -o pipefail
python3 -m unittest tests.test_crosshair_report
uv run --no-project --python 3.12 --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
  python -m crosshair check --report_all --per_condition_timeout=10 verification.crosshair.check_contracts \
  | python3 -m verification.crosshair.report
```

The reporter reads standard output. It requires one result for each `post:` line in the module's `prop_` functions. An empty, incomplete, duplicate or unrecognized report fails the check. Bash propagates a nonzero exit from either program. The five finite examples with names ending in `_boundary` must confirm. The reporter names broader searches that finish without a conclusion. They are not proofs or counterexamples.

## Considered options and limits

- CrossHair does not prove whole-system correctness. Zero counterexamples means no counterexample was found within `--per_condition_timeout=10`, and positive-control coverage remains in the unit tests (`tests/test_j08_lot_release_eligibility.py`, `tests/test_wp3_lakehouse_semantic_evidence.py`).
- Keep Z3 for `UNSAT` proofs (`PO-01`, `PO-04`, `PO-05`, `PO-14`, `UC-3` backcasting, and `evaluate_admission_formula` / `PO-08`), dReal4 for nonlinear real arithmetic (`PO-18`), Quint/Apalache for state machines (`PO-01`, `PO-03`, `PO-09`, `PO-19`), and Hypothesis for property-based testing (including `PO-07` Chevron RVP convexity).
- CrossHair runs pure Python and is unsuitable for C extensions (NumPy, PyArrow, Delta Lake, SciPy, CasADi, HiGHS, OR-Tools), non-determinism, or database/network code.
- Reference documentation: `https://crosshair.readthedocs.io/en/latest/introduction.html` (checked 2026-12-18).
