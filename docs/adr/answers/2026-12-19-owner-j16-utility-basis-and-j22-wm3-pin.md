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
