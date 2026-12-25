# Owner answers — World Model v2 authoring model (2026-12-24 and 2026-12-25)

Source: interactive session on 2026-12-24 (America/Chicago) during the implementation of `WM2-01` ([#264](https://github.com/aadehamid/pearland-petroleum-corporation/issues/264)). The owner's words are saved as typed.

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

The message as typed holds a row of line-drawing characters between "Kimi" and "3.1". They are left out here and change no word.

## Agent note on Turn 5

The original plan (`ADR-0095`) named Kimi K 2.8 preview as the author and `kimi-code/k3.1-pro` as the opt-in fallback. The agent recorded the version the owner named, 3.1, which the Kimi CLI lists as K3.1 Pro under the alias `kimi-code/k3.1-pro`.
