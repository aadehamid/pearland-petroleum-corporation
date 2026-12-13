---
status: Decided
date: 2026-11-28
amends: ADR-0047, ADR-0052, ADR-0059
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-11-28-owner-fullstack-decider-and-reviewer-rulings.md
---

# ADR-0063: Full-stack FastAPI template with `plotly.js` and `@relate/relate-wasm`, optional `perplexity/pplx-decider-v1.3:free` triage helper, and Claude Fable 5.2 high-effort reviewer rule

> **Amended on December 12, 2026.** [ADR-0089](0089-ppc-code-review.md) changes the code review assignment. The provisions for delegated decisions and owner approvals remain in effect.

## Context

After [ADR-0062](0062-po12a-signoff-openrouter-endpoint-and-local-hosting.md) closed `PO-12a` conditional sign-off, locked OpenRouter `"thinkingmachines/inkling-small"` for `WP-3B`, and selected local Docker Compose hosting for Slice 1 qualification, the owner raised three follow-up engineering and architecture directions on 2026-11-28:

1. Evaluating `perplexity/pplx-decider-v1.3:free` (a non-generative OpenRouter decision model on `POST https://openrouter.ai/api/alpha/decisions` whose OpenRouter model guide lists `noul`, `choice`, and `score` question types; structured field extraction uses OpenRouter's separate `POST https://openrouter.ai/api/alpha/extractions` endpoint) for fast front-end triage alongside `"thinkingmachines/inkling-small"`, while keeping policy authorization and identity conflict resolution strictly deterministic per [ADR-0056](0056-identity-steward-action-thresholds-and-refinery-a-parameters.md).
2. Designating Claude Fable 5.2 at high effort (falling back to Codex GPT 6.2 Astra if unavailable) for engineering independent reviews and non-owner stand-in decisions when the owner is not supervising the run, extending [ADR-0059](0059-overnight-night-run-delegation-and-standin-authority.md).
3. Replacing the standalone Plotly Dash workspace in [ADR-0047](0047-slice1-active-core-vs-staged-apps.md) and [ADR-0052](0052-two-stage-ux-dash-and-relate-wasm.md) with `https://github.com/fastapi/full-stack-fastapi-template` (FastAPI + React + TypeScript + Vite + PostgreSQL), rendering Plotly charts inside React with `plotly.js` and mounting `@relate/relate-wasm` (`WP-5B`) inside the same frontend while retaining the `ADR-0052` security and Cypher-parity gate for Relate WASM.

All prompts, recommendations, and owner replies are saved verbatim in [docs/adr/answers/2026-11-28-owner-fullstack-decider-and-reviewer-rulings.md](answers/2026-11-28-owner-fullstack-decider-and-reviewer-rulings.md).

## Decision

The owner (Hamid Adesokan) recorded three verbatim decisions on 2026-11-28:

1. At 05:23 CST, accepting the `perplexity/pplx-decider-v1.3:free` triage recommendation:

   > go ahead and wire perplexity decider as you recommended

   The accepted recommendation is:
   - "Keep `thinkingmachines/inkling-small` as the primary `WP-3B` reasoning and tool-calling model, and add `perplexity/pplx-decider-v1.3:free` only as an optional front-end triage and span-extraction helper behind a fallback to the primary model when `/api/alpha/decisions` or `:free` limits fail."

   The optional question of switching from `thinkingmachines/inkling-small` to `thinkingmachines/inkling-2-small` was not adopted; `thinkingmachines/inkling-small` remains the primary model per [ADR-0062](0062-po12a-signoff-openrouter-endpoint-and-local-hosting.md).

2. At 05:28 CST, designating the engineering reviewer and stand-in model:

   > for anything related to engineering or needing a decisins from me while you work and I am not babysitting the run use Claude fable 5.2 on high effort for those reviews and to standin for things you need from me unless the ask is something I as an owner needs to make decision on. If claude Fable 5.2 is not available use Codex GPT 6.2 Astra

3. At 05:38 CST, accepting the full-stack FastAPI template recommendation:

   > /consistency-graph i will suggest you use the consistency graph skill to check things first before you send it for pR. 
   >
   > let us use the fatapi fullstack as you recommeded.

   The accepted recommendation is:
   - "Make `fastapi/full-stack-fastapi-template` with `plotly.js` and `@relate/relate-wasm` the single live web app for Slice 1 and Slice 1.5, superseding the standalone Dash server in 0052-two-stage-ux-dash-and-relate-wasm.md. Keep Python-only notebooks optional for offline engineering diagnostics."

## Considered options

- **Triage model:** Using `perplexity/pplx-decider-v1.3:free` as a standalone replacement for `thinkingmachines/inkling-small` (rejected because it is a non-generative decision API without chat completions or tool calling) or using probability outputs to auto-resolve policy or identity conflicts (forbidden by [ADR-0056](0056-identity-steward-action-thresholds-and-refinery-a-parameters.md)).
- **Web UI stack:** Retaining a standalone Plotly Dash server alongside FastAPI (`ADR-0047`, `ADR-0052`) or running Dash and React side by side (rejected because two frontend stacks split session auth and add RAM overhead for charts `plotly.js` renders natively in React).
- **Engineering review model:** Continuing with the default independent reviewer order alone while Claude Fable 5.2 is available locally (amended for engineering reviews and non-owner stand-in decisions per owner instruction above).

## Evidence

- Live OpenRouter catalog check (`https://openrouter.ai/api/v1/models`, 2026-11-28): `thinkingmachines/inkling-small` supports `tools`, `tool_choice`, and `reasoning_effort` (524K context, `$0.45`/`$1.20` per 1M tokens).
- Primary OpenRouter documentation (2026-11-28):
  - `https://openrouter.ai/perplexity/pplx-decider-v1.3:free/llms.txt`: lists `POST https://openrouter.ai/api/alpha/decisions` with `model`, `state`, and `questions` using types `noul`, `choice`, and `score`.
  - `https://openrouter.ai/docs/guides/features/decisions.md`: lists `POST /api/alpha/decisions` (`choice`, `noul`, `score`, `box`) for routing/triage and `POST /api/alpha/extractions` (`text`, `number`, `date`, `list`, `estimate`) for structured field extraction.
- Local CLI verification (2026-11-28): `claude --version` (`2.1.332`) supports `--model fable --effort high --permission-mode plan`, and `codex --version` (`codex-cli 0.172.0`) is installed locally as fallback.

## Consequences

- [ADR-0047](0047-slice1-active-core-vs-staged-apps.md) and [ADR-0052](0052-two-stage-ux-dash-and-relate-wasm.md) are amended: `fastapi/full-stack-fastapi-template` with `plotly.js` and `@relate/relate-wasm` replaces the standalone Plotly Dash server as the single live Slice 1 and Slice 1.5 web application, and Python notebooks remain optional for offline engineering diagnostics. The `ADR-0052` security and Cypher-parity gate (server-side permission filtering in `apps/relate-wasm/graph_package.py` before browser serialization, `POTENTIAL_EXPOSURE` versus model-quantified labeling, and Cypher query parity on Slice 1 snapshots) continues to govern Relate WASM inside the single app.
- [ADR-0059](0059-overnight-night-run-delegation-and-standin-authority.md) is amended: for engineering independent reviews and non-owner stand-in decisions while the owner is not supervising, agents use Claude Fable 5.2 at high effort (`claude -p --model fable --effort high --permission-mode plan`), falling back to Codex GPT 6.2 Astra if Claude Fable 5.2 is unavailable, while true owner decisions remain with Hamid Adesokan.
- [ADR-0062](0062-po12a-signoff-openrouter-endpoint-and-local-hosting.md) is clarified: `WP-3B` keeps `thinkingmachines/inkling-small` as its primary reasoning and tool-calling model and adds `perplexity/pplx-decider-v1.3:free` as an optional front-end triage helper on `POST https://openrouter.ai/api/alpha/decisions` (`noul`, `choice`, `score`) behind a fallback to `thinkingmachines/inkling-small` (with structured extraction handled either via `POST https://openrouter.ai/api/alpha/extractions` where supported or via `thinkingmachines/inkling-small`). Neither model may bypass deterministic `ADR-0056` policy authorization (`policy/engine.py`) or `IDENTITY_STEWARD` conflict resolution.
- Agent implementation note (following the owner's 05:38 CST suggestion to use the `consistency-graph` skill before PRs): agents run the project's consistency graphs (`scripts/adr_graph.py` and `scripts/physical_graph.py`) before submitting changes for review.

## Clarification note (2026-11-28)

- Clarified by [ADR-0064](0064-r4-live-r2-r5-standin-databricks-wp8a-and-quint-ci.md): Claude Fable 5.2's high-effort stand-in scope includes reviewing, critiquing, or approving the `R5` (`WP-5`, `WP-5B`, `WP-6`) `RunEvidence` sign-off package, and `verification/quint/` now runs in GitHub Actions CI.
