# Owner Answers — Perplexity Decider Triage, Claude Fable 5.2 Reviewer Rule, and Full-Stack FastAPI Template (2026-11-28)

This file records, in chronological order, the owner's prompts, the agent's recommendations (with local `file://` Markdown links stripped to plain file names), and the owner's verbatim replies on 2026-11-28.

## 1. Optional `perplexity/pplx-decider-v1.3:free` triage helper (05:20–05:23 CST)

**Owner question (05:20 CST, verbatim):**

> On another note there may be instances where  model: "perplexity/pplx-decider-v1.3:free", may actually be the best model to use because it is fast as a decision model.
>   Can you evaluate this.

**Agent recommendation (05:21 CST, verbatim with `file://` links stripped):**

> Keep `thinkingmachines/inkling-small` as the primary `WP-3B` reasoning and tool-calling model, and add `perplexity/pplx-decider-v1.3:free` only as an optional front-end triage and span-extraction helper behind a fallback to the primary model when `/api/alpha/decisions` or `:free` limits fail.
>
> Do you want me to wire `perplexity/pplx-decider-v1.3:free` as that optional triage helper in the `WP-3B` adapter PR, and do you want to stay on `thinkingmachines/inkling-small` or switch to `thinkingmachines/inkling-2-small`?

**Owner verbatim reply (05:23 CST):**

> go ahead and wire perplexity decider as you recommended

## 2. Claude Fable 5.2 high-effort reviewer and stand-in rule (05:28 CST)

**Owner verbatim instruction (05:28 CST):**

> for anything related to engineering or needing a decisins from me while you work and I am not babysitting the run use Claude fable 5.2 on high effort for those reviews and to standin for things you need from me unless the ask is something I as an owner needs to make decision on. If claude Fable 5.2 is not available use Codex GPT 6.2 Astra

## 3. Full-stack FastAPI template replacing standalone Plotly Dash (05:33–05:38 CST)

**Owner prompt (05:33 CST, verbatim):**

> anything related to fullstack we use https://github.com/fastapi/full-stack-fastapi-template
>
> and also at what point do we add the ontology that we will specialized from the generalized one, which I am separately working on

**Owner follow-up question (05:36 CST, verbatim):**

> what do you think of this full stack decision versus dash? Wont we also use plotly Dash somewhere where it is the most relevant. no?

**Agent recommendation (05:36 CST, verbatim with `file://` links stripped):**

> Make `fastapi/full-stack-fastapi-template` with `plotly.js` and `@relate/relate-wasm` the single live web app for Slice 1 and Slice 1.5, superseding the standalone Dash server in 0052-two-stage-ux-dash-and-relate-wasm.md. Keep Python-only notebooks optional for offline engineering diagnostics.
>
> Should `ADR-0063` replace the standalone Dash server with the FastAPI full-stack template plus `plotly.js` in React, or do you want a separate Dash app kept for a specific engineering view?

**Owner verbatim reply (05:38 CST):**

> /consistency-graph i will suggest you use the consistency graph skill to check things first before you send it for pR. 
>
> let us use the fatapi fullstack as you recommeded.
