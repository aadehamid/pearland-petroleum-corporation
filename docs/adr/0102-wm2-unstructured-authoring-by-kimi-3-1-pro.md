---
status: Decided
date: 2026-12-25
amends: ADR-0095
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-24-wm2-authoring-model.md
---

# ADR-0102. World Model v2 unstructured authoring by Kimi 3.1 Pro, and structured data from code

## Context

[ADR-0095](0095-wm2-structured-unstructured-generation-and-kimi-policy.md) names Kimi K 2.8 preview (`kimi-code/kimi-for-coding`) as the author of every published v2 unstructured artifact and allows `kimi-code/k3.1-pro` only as an opt-in fallback. It keeps physics-based structured data out of the model's hands, as [ADR-0086](0086-backcast-comparison-and-verification.md) requires. On 2026-12-24 the owner moved the authoring to Claude Fable 5.2 "until i tell you to switch back to kimi" and widened the rule for structured data to all of it. On 2026-12-25 the owner switched back to Kimi and named version 3.1. No v2 generation run took place between the two instructions.

## Decision

Verbatim owner words are saved in [answers/2026-12-24-wm2-authoring-model.md](answers/2026-12-24-wm2-authoring-model.md). On the author:

> i swithced model. can you update the record to use Kimi 3.1 to create the ubstructured data as originally planned

On structured data and coherence:

> to keep this ckear unstructured data can come from model like Fable since we cannot create then in code . structured data should be created in code and must be obey any governing equatiins. the data landscape must be a coherent strucyured and unstrucutkred data that represents a realisyic enterprise . this is what i captured in all of the tickets you are abiut to impement

- **Unstructured artifacts.** Kimi 3.1 Pro, called through the local CLI alias `kimi-code/k3.1-pro`, authors the published v2 unstructured artifacts. It replaces Kimi K 2.8 preview as the default author. Claude Fable 5.2 authors none.
- **Structured data.** Code creates all structured data, so a rerun reproduces it, and the data obeys the governing equations. Plant values come from the PPC physics code (`ADR-0086`, unchanged). Non-physics structured records, such as people, roles and orders, come from deterministic generator code. No model call produces structured values at generation time.
- **Coherence.** Structured and unstructured data together describe one realistic enterprise. The planned staleness, disputes and document defects of `ADR-0095` are part of that realism and stay as they are.

## Not decided here

- **Which model "as originally planned" means.** The owner's sentence names version 3.1 and also says "as originally planned", and the plan in `ADR-0095` named Kimi K 2.8 preview. This record follows the version the owner named. The agent told the owner about the difference on 2026-12-25 and asked for a correction if K 2.8 preview was meant. The owner has not confirmed the choice in words. The owner confirms it before the full run.
- **The cost caps for this model.** `ADR-0095` sized its caps for Kimi K 2.8 preview: `$22.00` API-equivalent and `8.5M` tokens for a full run, `$0.15` for a chunk of three artifacts, and `$3.00` for an incremental Branch run. The answer it rests on gives up to `$46.00` as an example cap for a full run on `kimi-code/k3.1-pro`. Every cap of `ADR-0095` stands until the owner raises it, so a chunk or a full run may stop at its cap. The Gate 0 pilot (`<= 300K` tokens, `$1.00`, `15 min`) measures the real cost first.
- **A fallback model.** `ADR-0095` names `kimi-code/k3.1-pro` as the fallback, and it is now the author. No fallback is named, so a run that cannot use it stops.

## Consequences

- `ADR-0095` is amended in four points:
  - The default author is `kimi-code/k3.1-pro` in place of `kimi-code/kimi-for-coding`.
  - No fallback model is named.
  - The rule that no model writes physics-based structured data becomes a rule for all structured data: code creates it.
  - The live check of the Gate 0 pilot calls `kimi-code/k3.1-pro`, the author. The accepted option for that check, and #269, name `kimi-code/kimi-for-coding`. The other five Gate 0 checks do not change.
- The rest of `ADR-0095` stands. Its artifact counts, formats, clocks, messiness, provenance fields, caps, retry limits, Gate 0 requirement, blocked retiring and highspeed aliases, cache prefixes and offline CI rule do not change.
- Every cache entry and manifest row records the model that wrote it.
- The Gate 0 pilot belongs to [#269](https://github.com/aadehamid/pearland-petroleum-corporation/issues/269) and may run within its caps once the tickets before it are done. The full run ([#270](https://github.com/aadehamid/pearland-petroleum-corporation/issues/270)) waits for the pilot's measured cost, the owner's caps and the owner's confirmation of the model.
