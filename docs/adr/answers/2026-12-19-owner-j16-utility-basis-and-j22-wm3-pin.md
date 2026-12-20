# J16 utility basis, J16 callers, and J22 WM-3 validator pin — owner answers (2026-12-19)

Saved verbatim from the session on 2026-12-19 (Central time). Inline Markdown formatting is stripped from the quoted agent question where noted; owner words are unchanged.

## Context

Agent asked two questions to unblock PR #185 (J22, #142) and PR #182 (J16 Option 2, #137):

1. PR #185 (J22, #142) — `evaluations/wm3_validation.py`: Option A (recommended) keeps `evaluations/wm3_validation.py` unchanged under its `ADR-0078` pin (`28458e7070...`, `fixtures/golden/wm3_plantwide_validation_evidence.json` digest `c328eac2a8ee...`, asserted by `tests/test_wm3_plantwide_aging.py:343`), documents `run_guarded_wm3_plantwide_campaign` as the guarded entry point, and asks Cursor to clear the hold. Option B changes line 387, regenerates `wm3_plantwide_validation_evidence.json`, and amends `ADR-0078`.
2. PR #182 (J16 Option 2, #137) — Cursor's two holds:
   - Two remaining `solve_planning_lp` callers (`api/workspace_service.py:229` via `run_uc3_three_way_backcast` in `intelligence/optimization/backcasting.py`, and `generators/ppc018_world_alignment.py`), plus `PPC-LOG-001` calling PPC-018 an archive-only replay.
   - Missing D08 steam and power intensity factors in `fixtures/golden/refinery_a_design_basis.yaml`.

## Owner answer (`2026-12-19`, Central time)

> 1. yes
> 2. change the callers too as long as they well tested and validated to have worked. Use corsshair as well where relevant. Please supply values to those that conforms with PPC world model. Use formal verification and corsshair to make sure no issues. and do ened to end testimg for the things you are chnaging to make sure there is no regression going on.

## Follow-up decision on ADR-0081 vs Cursor Finding 1 (`2026-12-19 22:48 CST`)

### Question

How should PR #182 (J16) resolve the conflict between Cursor Finding 1 and `ADR-0081`'s frozen `PPC-018` catalog digest?

### Choices

- (Recommended) Keep `build_world_alignment_snapshot()` default unconstrained to preserve accepted `ADR-0081` (`a5687a05...` / `461e7ba6...` and live ECE replay pins), fix Cursor Finding 2 (default utility basis in `audit_monthly_plan_constraints` and `solve_constrained_planning_lp`), and record your `ADR-0081` freeze decision on PR #182 so it can merge.
- Flip `build_world_alignment_snapshot()` default to `use_constrained_lp=True`, update the three `PPC-018` catalog callers and `check_j10_source_cells.py`, regenerate the corpus/live-replay evidence JSONs, and amend `ADR-0081` (breaks digest parity with the existing uploaded R2/ECE catalog copy).

### Owner answer

> (Recommended) Keep build_world_alignment_snapshot() default unconstrained to preserve accepted ADR-0081 (a5687a05... / 461e7ba6... and live ECE replay pins), fix Cursor Finding 2 (default utility basis in audit_monthly_plan_constraints and solve_constrained_planning_lp), and record your ADR-0081 freeze decision on PR #182 so it can merge.
