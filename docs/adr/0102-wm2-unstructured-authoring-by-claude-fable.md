---
status: Decided
date: 2026-12-24
amends: ADR-0095
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-24-wm2-authoring-model.md
---

# ADR-0102. World Model v2 unstructured authoring by Claude Fable 5.2 until the owner switches back to Kimi

## Context

[ADR-0095](0095-wm2-structured-unstructured-generation-and-kimi-policy.md) names Kimi K 2.8 preview as the author of every published v2 unstructured artifact, and keeps structured data out of any model's hands as [ADR-0086](0086-backcast-comparison-and-verification.md) requires. On 2026-12-24 the owner changed the authoring model and restated the rule for structured data.

## Decision

Verbatim owner words are saved in [answers/2026-12-24-wm2-authoring-model.md](answers/2026-12-24-wm2-authoring-model.md):

> claude writes only non-physics structured data, yes fable 5.2. it shouod create unstructured data. structured data shiukd be created by code fir reproducibility. that is what we decided in oreviously. correct?

> to keep this ckear unstructured data can come from model like Fable since we cannot create then in code . structured data should be created in code and must be obey any governing equatiins. the data landscape must be a coherent strucyured and unstrucutkred data that represents a realisyic enterprise .

- **Unstructured artifacts.** Claude Fable 5.2 (`claude-fable-5-2`) authors published v2 unstructured artifacts in place of Kimi K 2.8 preview, until the owner says to switch back to Kimi.
- **Structured data.** Code creates all structured data, so a rerun reproduces it, and the data obeys the governing equations. Plant values come from the PPC physics code (`ADR-0086`, unchanged). Non-physics structured records, such as people, roles and orders, come from deterministic generator code. No model call produces structured values at generation time.
- **Coherence.** Structured and unstructured data together describe one realistic enterprise. An unstructured artifact must agree with the structured records it refers to.

## Not decided here

The owner's words do not settle the points below. Each one keeps its `ADR-0095` value until the owner decides.

- The caps for Claude authoring. `ADR-0095` sets `8.5M` tokens, `$22.00` API-equivalent, `240 min` and the Gate 0 pilot (`<= 300K` tokens / `$1.00` / `15 min`) for Kimi.
- How Claude is called (an operator-run Claude Code session, the headless CLI, or the API).
- Whether the cache prefixes keep the name `cache/kimi_v2/` (`ADR-0096`) while they hold Claude output.

## Consequences

- `ADR-0095` is amended for the authoring model only. Its artifact counts, formats, clocks, provenance fields, Gate 0 requirement and offline CI rule stand.
- Every cache entry and manifest row records the model that wrote it, so artifacts from the two models stay distinguishable.
- No v2 generation run starts until the owner settles the caps and the way Claude is called.
