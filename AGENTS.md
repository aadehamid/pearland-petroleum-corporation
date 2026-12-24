# AGENTS.md

Guidance for AI coding agents working in the Pearland Petroleum Corporation (PPC) repository.

## Standing rules

- **Writing.** Before writing anything a person will read, load the `clear-writing` skill and follow it — every reply, status update, email, doc, README, commit and PR description, post, and any text the user asks to edit. It applies to subagents too.
- **Working on a repository.** Before changing anything, load the `way-of-working` skill and follow it — how decisions get recorded, the pull request every change goes through, the checks before each push, the independent review before a PR opens, watching an open PR until it merges, and the retro that improves the standard. Apply its [verification checkpoint](https://github.com/aadehamid/personal-agent-skills/blob/main/skills/engineering/way-of-working/SKILL.md#verification-checkpoint) before design and before claiming completion. Use CrossHair for pure-Python contracts (`ADR-0090`), `pstack` formal-verification workflows where installed and explicitly invoked (`ADR-0091`), and Home's optional [verification-evidence format](https://github.com/aadehamid/personal-agent-skills/blob/main/skills/engineering/way-of-working/references/verification-evidence.md) when out-of-band plan and review digests are needed alongside PPC's native `ppc-verification/1` reports.
- **Project memory.** Every agent shares one Relate memory through `scripts/memory.sh`. At session start run `scripts/memory.sh brief`; before you finish, save decisions, corrections and findings. Read `.agents/skills/project-memory/SKILL.md` before your first save (`ADR-0058`).

Run `scripts/check.sh` before every push. CI runs the same script. Use `REVIEW_STANDARDS.md` for review. Before wiring the tracked pre-push hook, check the conditions in `way-of-working/references/guardrails.md`; when they hold, run `git config core.hooksPath scripts/hooks`.

## Start here

1. `README.md` and `GLOSSARY.md` (canonical domain vocabulary)
2. `docs/PPC-000_Master_Index_and_Architecture_Guide.md`
3. `docs/enterprise-architecture/00-master-index/PPC-ARCH-000_Master_Architecture_Index_and_Authority_Baseline.md` and `docs/adr/README.md` (`ADR-0040` onward, preserving `docs/PPC-REG-001_Architecture_Decision_Register.md` verbatim). To see which later decisions changed a decision, run `scripts/adr_graph.py changed ADR-NNN`
4. Before changing facilities, equipment, streams, KPIs, or pipeline boundaries, run `scripts/physical_graph.py impact ID`; after changing them, run `scripts/physical_graph.py check` (`ADR-0060`).
5. `docs/PPC-015_Three_Repository_Operating_Model.md`
6. `docs/PPC-016_Evidence_Decision_Provenance_and_Evaluation_Architecture.md` before working on evidence, decision provenance, agents or evaluations.
7. `docs/PPC-017_EPM_Dependency_Semantic_Authority_and_Process_Conformance_Contract.md` before consuming EPM artifacts, defining KPIs or validating process behavior.
8. `docs/PPC-018_Enterprise_Evidence_Corpus_and_Unstructured_Data_Generation_Strategy.md` before generating documents, messages or other unstructured data.
9. `docs/enterprise-architecture/08-implementation/PPC-PLAN-001_Implementation_Work_Packages_and_Readiness.md` (authoritative reconciled plan; supersedes linear Phase 0–12 tool order in historical `docs/PPC-014_Implementation_Roadmap_and_Build_Runbook.md`) before changing implementation code.
10. `docs/enterprise-architecture/08-implementation/PPC-LOG-001_Program_Build_and_Decision_Log.md` (living build log), `docs/enterprise-architecture/08-implementation/PPC-GUIDE-001_System_Walkthrough_and_Build_Story.md` (plain-language newcomer walkthrough and deck source), and `docs/enterprise-architecture/independent-review/PPC-REVIEW-008_Refinery_A_World_Model_Compendium.html` (world model compendium). Update `PPC-LOG-001` on every implementation, governance, or qualification PR, update `PPC-GUIDE-001` whenever a PR adds a new system layer, capability, scenario, sibling integration, or milestone, regenerate `PPC-REVIEW-008` first with `python3 scripts/build_world_model_compendium.py --write` whenever equations, proofs, or validation evidence change, then regenerate the HTML log with `python3 scripts/build_program_build_log.py --write`, and verify with `scripts/check.sh`.

## Rules

- PPC is a fictional company. Never present synthetic PPC data as fact about a real company.
- Classify every material value as `OBSERVED`, `DERIVED`, `ESTIMATED`, `SYNTHETIC` or `SCENARIO_ASSUMPTION`.
- Consume EPM semantic artifacts. Do not redefine them in PPC.
- Do not commit large generated datasets, model artifacts or synthetic releases. Store them in the PPC Cloudflare R2 project bucket.
- Integration pipelines must not read the canonical synthetic world as a shortcut.
- Follow the source precedence order in `README.md` when sources conflict.
- Write documentation in the ASD-STE100-inspired style described in `README.md`.

## Layout

Folders follow the "Repository structure" section of `README.md`. Documents live in `docs/`. Original delivered baseline archive is in `docs/archive/`.

## Agent skills

### Issue tracker

Issues and Wayfinder maps are tracked in GitHub Issues for `aadehamid/pearland-petroleum-corporation` via `gh`. See `docs/agents/issue-tracker.md`.

### Triage labels

Uses the five default triage labels (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context layout (`GLOSSARY.md` at root, `docs/PPC-REG-001_Architecture_Decision_Register.md` for `ADR-001` through `ADR-039`, and `docs/adr/` for `ADR-0040` onward). See `docs/agents/domain.md`.
