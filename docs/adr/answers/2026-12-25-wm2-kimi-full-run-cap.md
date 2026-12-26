# Owner answers: the cost cap of the full Kimi run (2026-12-25)

Source: one interactive session on 2026-12-25 (America/Chicago), during the implementation of `WM2-06` ([#269](https://github.com/aadehamid/pearland-petroleum-corporation/issues/269)). The question and the answers are saved as typed.

## Turn 1: owner statement

> I will be going to sleep soon. as long as I am using my kimi subsbcription it is okay to run kimi to generate the data.

## Turn 2: agent question

The agent explained that `ADR-0095` caps the full run at `$22` of usage at API prices, that this is a measure and not a bill, that it estimates the full run at about `$31`, and that `ADR-0102` mentions `$46` as an example cap for Kimi 3.1 Pro. It recommended that number and asked:

> Do you approve raising the cap for the full Kimi run from $22 to $46 of API-equivalent usage, on your subscription only?

## Turn 3: owner answer

> yes

## Agent notes

- The question named only the dollar cap of the full run. The other caps of `ADR-0095` were not discussed and do not change.
- Before the question, the agent checked the Kimi CLI. It was signed in with the subscription login, and no API key was set.
- The estimate of about `$31` is the agent's (`ESTIMATED`). No Kimi call had been made for World Model v2 when the owner answered.
