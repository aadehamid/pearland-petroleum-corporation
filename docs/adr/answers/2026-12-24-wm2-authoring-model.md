# Owner answers — World Model v2 authoring model (2026-12-24 and 2026-12-25)

Source: one interactive session, on 2026-12-24 (Turns 1 to 4) and 2026-12-25 (Turns 5 to 7), America/Chicago, during the implementation of `WM2-01` ([#264](https://github.com/aadehamid/pearland-petroleum-corporation/issues/264)). The owner's words are saved as typed.

## Turn 1 — Owner instruction

> for the syntheic data i know i said we use kimi fir unstructured data.. olease use claude Fable 2 for the synthetic data generation both structured and unstrucured data until i tell you to switch back to kimi

## Turn 2 — Agent question

The agent pointed out that `ADR-0086` quotes the owner saying structured data must come from the PPC physics code, and that the new instruction named structured data too. It asked which applies, and whether "Fable 2" means Claude Fable 5.2.

## Turn 3 — Owner answer

> claude writes only non-physics structured data, yes fable 5.2. it shouod create unstructured data. structured data shiukd be created by code fir reproducibility. that is what we decided in oreviously. correct? thabks for calling that out. that is super importnat

## Turn 4 — Owner statement of the rule

> to keep this ckear unstructured data can come from model like Fable since we cannot create then in code . structured data should be created in code and must be obey any governing equatiins. the data landscape must be a coherent strucyured and unstrucutkred data that represents a realisyic enterprise . this is what i captured in all of the tickets you are abiut to impement

## Turn 5 — Owner instruction (2026-12-25)

> i swithced model. can you update the record to use Kimi 3.1 to create the ubstructured data as originally planned

Between "Kimi" and "3.1" the message holds a row of line-drawing characters, which look like a terminal border caught in a paste. They are left out here because they are not words. No word or number is changed.

## Agent note on Turn 5

The sentence names version 3.1 and also says "as originally planned". The original plan (`ADR-0095`) named Kimi K 2.8 preview as the author and `kimi-code/k3.1-pro` as the opt-in fallback. The agent recorded the version the owner named. On 2026-12-25 it told the owner about the difference and the cost caps, and asked for a correction if K 2.8 preview was meant. Turns 6 and 7 settle that point.

The alias was read on 2026-12-25 from the model list in the configuration of Kimi CLI 2.11.0, which shows `kimi-code/k3.1-pro` with the display name "K3.1 Pro". This repository already calls that model Kimi 3.1 Pro, and the record keeps that name.

## Turn 6 — Agent question (2026-12-25)

> **Which Kimi model should write the documents?** The record says Kimi 3.1 Pro, from your last message, but the original plan named K2.8 Preview. I recommend 3.1 Pro, because Backcasting's data register also asks for it. I need this before the full document run (#270), and I'll still ask you before spending beyond the small pilot.

## Turn 7 — Owner answer (2026-12-25)

> yes use kimi 3.1 pro

The answer names the model. It raises no cost cap and names no fallback model.
