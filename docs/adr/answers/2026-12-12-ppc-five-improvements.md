# Five PPC improvements

On December 12, 2026, the owner asked the following question.

> nice! what else can we take on in this issues?

The agent recommended the following batch. Markdown emphasis and link markup are omitted. The issue numbers identify the linked items in the [PPC tracker](https://github.com/aadehamid/pearland-petroleum-corporation/issues/124).

> I recommend we tackle five PPC improvements in the next iteration. All five are open, unassigned and ready to start independently.
>
> | Priority | GitHub issue | Why it matters | Agent hours |
> |---|---|---|---|
> | 1 | #125 – Delivery recovery | Prevent missing or duplicated material movements. | 4–9 |
> | 2 | #127 – Authorization integrity | Prevent actions before approval, after expiry or across branches. | 3–7 |
> | 3 | #132 – World model integrity | Make historical reconstruction, checkpoints and simulations reproducible. | 4–9 |
> | 4 | #126 – Formal verification reporting | Ensure skipped or incomplete verification cannot appear successful. | 2–6 |
> | 5 | #145 – Ontology protection | Prevent premature qualification while your ontology is incomplete. | 1–3 |
>
> Total estimated effort is 14–34 active agent hours, excluding external review and CI waiting time.
>
> I also just confirmed that the qualification check accepts fabricated release metadata in a synthetic test. That makes #145 particularly worthwhile.
>
> What comes next
>
> Once these foundations are in place, I recommend focusing on physical and data integrity.
>
> - #128–130 — Evidence visibility, laboratory certification and the LOT-44 movement history.
> - #133–137 — Equipment configuration, inventory conservation, numerical accuracy, crude composition and plant operating limits.
> - #139–144 — Historian realism, telemetry, dynamic modelling and equipment aging.
>
> These improvements will strengthen PPC for every consuming application, including TAR and Backcasting, while keeping their development separate.
>
> My recommendation is to authorize the first five issues as one implementation batch, with separate reviewed PRs and formal verification wherever applicable. I would leave deployment, ontology adoption and changes to signed releases outside the scope.

The owner replied at 20:38 UTC.

> please go ahead until done
