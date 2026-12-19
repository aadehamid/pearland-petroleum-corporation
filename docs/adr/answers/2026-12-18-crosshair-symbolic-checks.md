# CrossHair symbolic checks — owner answers (2026-12-18)

Saved verbatim from the session on 2026-12-18 (Central time; UTC timestamps `2026-12-19`). Inline Markdown formatting is stripped from the quoted agent messages; no words are changed.

## Turn 1 (`2026-12-19T02:43:31Z`)

Owner:

> so it looks like we need crosshaor in our toolset. correct?

Agent recommendation:

> Yes, as a targeted dev-only check for pure Python contract functions, not as a replacement for Z3, dReal4, or Quint.
>
> It already paid off here. Running crosshair 0.0.118 with z3-solver 5.5.0 via uv run --no-project --with crosshair-tool --with z3-solver took under 2 seconds and found two real #129 bugs in generators/equations.py without hand-written edge cases:
> - evaluate_ulsd_release returned RELEASE for flash_c=nan, aromatics_vol_pct=nan, and seasonal_cloud_max_c=inf.
> - evaluate_bob_and_e10_release returned RELEASE for sulfur_ppmw=nan.
>
> It fits pure, deterministic functions well: release gates (#129), timestamp and cutoff parsers (#128), unit conversions, policy predicates, and topology pin checks (#133). It adds no runtime dependency to PPC, and it can also run as a Hypothesis backend where you already have property tests.
>
> It does not replace the existing formal tools:
> - Zero counterexamples from CrossHair is not a proof. Keep Z3 for UNSAT proofs (evaluate_admission_formula, PO-07), dReal4 for nonlinear real arithmetic (PO-18), and Quint/Apalache for state machines (PO-01, PO-03, PO-09, PO-19).
> - CrossHair runs real Python code and does not handle C extensions (NumPy, PyArrow, Delta Lake, SciPy, CasADi, HiGHS, OR-Tools), object identity (is), non-determinism, or database/network code.
>
> I will use it in scratch to double-check our pure contracts on #129 as well. Do you want me to record a small ADR and add a targeted CrossHair step to scripts/check.sh in a separate PR after #128 and #129?

## Turn 2 (`2026-12-19T02:45:26Z`)

Owner:

> yes please. also do yu think we should add it to the way of working skills so that it si available to all agents

## Turn 3 (`2026-12-19T03:49:03Z`)

Owner:

> please always use cross hari where appplicable
