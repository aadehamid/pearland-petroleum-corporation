# Owner answers: PPC core app UX design review (2026-12-25)

Source: a review page for `apps/web/docs/ppc-core-app-design-brief.md`, answered by the owner on 2026-12-25 (America/Chicago). The page showed the brief, screenshots of the contract-mocked prototype and two answer forms. The owner submitted both forms and ended the review session.

The owner's words in this file are the form selections. Every free-text note field came back empty.

## Form 1: review of the four parts

Each part offered three choices: "Reviewed and accepted", "Changes needed" and "Not reviewed yet".

| Id | Part, as the form named it | Owner's selection | Owner's note |
|---|---|---|---|
| P1 | Research brief (section 2) | reviewed and accepted | (empty) |
| P2 | Mission Traceability Matrix (section 3) | reviewed and accepted | (empty) |
| P3 | Information architecture and context bar (sections 4 and 5) | reviewed and accepted | (empty) |
| P4 | Wireframes (section 6) | reviewed and accepted | (empty) |

Submitted text, verbatim:

> Part review: P1 = reviewed and accepted; P2 = reviewed and accepted; P3 = reviewed and accepted; P4 = reviewed and accepted

## Form 2: the nine decisions

Each decision showed a question and one line that began "Recommendation:". It offered three choices: "Agree with the recommendation", "Decide differently" and "Discuss first".

| Id | Question, as the form showed it | Recommendation, as the form showed it | Owner's selection | Owner's note |
|---|---|---|---|---|
| D1 | ICE diagnostics inside apps/web. ADR-0099 on main lists ICE as its own app, and draft ADR-0100 drops it | Land ADR-0100 before the ICE screen is built, and confirm apps/web as the place for the view. | agree with the recommendation | (empty) |
| D2 | Backcasting embeds ECE screens, or links to a separate ECE app | Link. | agree with the recommendation | (empty) |
| D3 | How branch_id and cutoff_utc reach a sibling app | The link carries them as a request and the target binds its own context. | agree with the recommendation | (empty) |
| D4 | What happens to today's seven tabs | Keep the current app until the new screens reach the same coverage. | agree with the recommendation | (empty) |
| D5 | The five stage names on screen | ADR-0098 names, with the brief's wording as subtitles. | agree with the recommendation | (empty) |
| D6 | Live-branch records in April to June 2028 and the r25_holdout split | Treat live-branch records as their own split and keep r25_holdout closed. | agree with the recommendation | (empty) |
| D7 | A Crosswalk Assertion shows the canonical identifier of a record the steward cannot read | Yes, the identifier only. | agree with the recommendation | (empty) |
| D8 | What an approver sees when a blocked write-back has a cause in a domain they cannot read | A reason code on the step, and the cause record only if the reader may see it. | agree with the recommendation | (empty) |
| D9 | Evidence statements on an Option are admitted one at a time with their basis record | Yes. | agree with the recommendation | (empty) |

Submitted text, verbatim:

> Owner decisions: D1 = agree with the recommendation; D2 = agree with the recommendation; D3 = agree with the recommendation; D4 = agree with the recommendation; D5 = agree with the recommendation; D6 = agree with the recommendation; D7 = agree with the recommendation; D8 = agree with the recommendation; D9 = agree with the recommendation

## What else the page showed for these decisions

Section 9 of the brief, on the same page, gave a longer recommendation for some decisions than the form line did. The longer text for four of them adds an action that the form line does not contain:

| Id | Text in section 9 that the form line does not contain |
|---|---|
| D1 | "It allows the view in `apps/web`, EDI or the TAR twin" (a description of draft ADR-0100) |
| D2 | "ADR-0099 gives ECE its own application, and ECE stays company-agnostic" (the reason) |
| D3 | "Move to an opaque server-issued handle before real access control exists" |
| D4 | "then retire the Evidence, Backcast and Telemetry tabs in favor of links" |

ADR-0101 records as Decided only what the form line says. It lists the D3 and D4 additions as follow-ups that are not yet decided.

## Mid-review message from the owner

While the review page was open, the owner wrote in the session:

> Let me know if we need to turn wayfinder or grill me with docs

The assistant answered that a Wayfinder map is needed before the build starts, and that the open decisions would be put to the owner on the review page with a recommendation for each. The two forms above are that round.
