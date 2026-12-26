---
status: Decided
date: 2026-12-25
amends: ADR-0095, ADR-0102
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-25-wm2-kimi-full-run-cap.md
---

# ADR-0104. World Model v2 full Kimi run: a cap of $46 on the owner's subscription

## Context

`ADR-0095` caps a full authoring run of 750 documents at `$22.00` API-equivalent. That cap was sized for Kimi K 2.8 preview. `ADR-0102` made Kimi 3.1 Pro the author and left the caps as they were until the owner raises them. The agent estimates (`ESTIMATED`) about `$31` for the full run, from a conservative `$0.125` for each call of three documents. So the run would probably not be allowed to start. The answers behind `ADR-0095` give `$46.00` as an example cap for a full run on Kimi 3.1 Pro.

The calls run on the owner's Kimi subscription. An API-equivalent figure measures usage at API prices. It is not a bill.

## Decision

The questions and the owner's words are saved in [answers/2026-12-25-wm2-kimi-full-run-cap.md](answers/2026-12-25-wm2-kimi-full-run-cap.md).

- **The full run may use up to `$46.00` API-equivalent** in place of `$22.00`.
- **The pilot and the full run may start without another approval**, as long as they use the owner's subscription.

> as long as I am using my kimi subsbcription it is okay to run kimi to generate the data.

## Consequences

- `ADR-0095` is amended in one number, the dollar cap of the full run. Its `8.5M` tokens, its `240 min`, the `35K` tokens and `$0.15` of a chunk, and the caps of a pilot and an incremental Branch run do not change. A full run may still stop at one of them.
- `ADR-0102` said that the full run waits for the measured cost of the pilot and the owner's caps. The caps are now given. The full run still starts only after Gate 0 passes, and Gate 0 projects the measured usage of the pilot against the caps.
- A run uses the subscription login of the Kimi CLI. A call that would need an API key, credits or a payment is not covered, and the run stops there. The code reads the settings of the CLI and the names of the environment variables before each call, and it refuses a call that has an API key, another service or no subscription login. It cannot see whether the account may charge for extra usage.
- When the usage window of the subscription is used up, the run stops and resumes later from its cache.
