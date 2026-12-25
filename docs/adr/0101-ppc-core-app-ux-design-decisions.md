---
status: Decided
date: 2026-12-25
extends: ADR-0099, ADR-0100
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-12-25-ppc-core-app-ux-design-review.md
---

# ADR-0101. PPC core app UX design review and nine design decisions

## Context

[ADR-0099](0099-per-sibling-fullstack-ux-split.md) gives PPC's `apps/web` the core Refinery A world, the live headless integration views and the governance views. [ADR-0100](0100-drop-separate-ice-fullstack-app.md) drops the separate `industrial-context-engineering` (`ICE`) application and allows a read-only `ICE` diagnostic view in `apps/web`, `engineering-drawing-intelligence` or `tar-twin-frozen-worklist-demo`.

The first design phase for the upgraded core app produced a design brief, [apps/web/docs/ppc-core-app-design-brief.md](../../apps/web/docs/ppc-core-app-design-brief.md), and a contract-mocked prototype under `apps/web/src/prototype/`. The prototype runs on `SYNTHETIC` fixtures and binds no live API. The brief asked the owner to review four parts and to settle nine questions that the design could not settle from the existing records.

On 2026-12-25 the owner answered both on a review page. The answers are saved verbatim in [answers/2026-12-25-ppc-core-app-ux-design-review.md](answers/2026-12-25-ppc-core-app-ux-design-review.md). The owner's words are form selections, and every note field was empty.

## Decision

The owner marked each of the four parts "reviewed and accepted": the research brief (section 2), the Mission Traceability Matrix (section 3), the information architecture and context bar (sections 4 and 5) and the wireframes (section 6).

The owner selected "agree with the recommendation" for each of the nine decisions. Each decision below is the recommendation line that the form showed.

1. **`ICE` diagnostics.** The read-only `ICE` diagnostic view of ADR-0100 goes in PPC's `apps/web`. ADR-0100 lands before that screen is built. ADR-0100 merged in pull request `#282` at `2026-12-25T03:08:23Z`, so this condition is met.
2. **`ECE` and Backcasting.** `downstream-backcasting` links to the separate `enterprise-context-engineering` (`ECE`) application. It does not embed `ECE` screens.
3. **Context between applications.** A link from the core app to a sibling application carries `branch_id` and `cutoff_utc` as a request. The target application binds its own context. It does not trust the values in the link.
4. **Today's seven tabs.** The current `apps/web` application stays until the new screens reach the same coverage.
5. **Stage names.** The five stages on screen use the ADR-0098 names. The wording of the task brief appears as a subtitle.
6. **Live-branch records and `r25_holdout`.** Live-branch records are their own data split. The `r25_holdout` split stays closed to every screen.
7. **Crosswalk identifiers.** A `Crosswalk Assertion` shown to the `IDENTITY_STEWARD` shows the canonical identifier of a record that the steward cannot read. It shows the identifier only and no other field of that record.
8. **Cause of a blocked write-back.** When a write-back is blocked by a cause in a domain the approver cannot read, the approver sees a reason code on the step. The cause record appears only if the reader may see it.
9. **Evidence on an `Option`.** Each evidence statement on an `Option` is admitted on its own, and only together with its basis record. A statement whose basis record the reader may not see is absent.

## Not decided

The brief's section 9 gave a longer recommendation for two of these decisions. The form line did not contain the extra action, so this ADR does not decide it.

- Decision 3: a move to an opaque handle issued by the server before real access control exists.
- Decision 4: retiring the Evidence tab, the Backcast panel and the Telemetry tab in favor of links once the new screens reach the same coverage. The review page called all three "tabs". Backcast is a panel inside the overview tab.

The mapping of the task brief's wording to stages under decision 5 is the author's reading and the owner has not reviewed the exact strings. The task brief names no stage for asset availability and exposure, so stage 2 has no subtitle.

## Consequences

- Decision 7 is one scoped exemption to the rule that an out-of-scope record renders as opaque `UNRESOLVED`: the steward sees the canonical identifier inside a `Crosswalk Assertion`. `ADR-0093` and `ADR-0097` are otherwise unchanged, and no other reader gets this exemption.
- Decisions 8 and 9 apply the same rule to derived records: a derived record must not restate a fact from a record that the reader may not see. The design brief says how the prototype applies the rule and which tests cover it.
- Decision 2 closes the question the owner's assistant left open in [answers/2026-12-24-drop-separate-ice-app.md](answers/2026-12-24-drop-separate-ice-app.md), whether `downstream-backcasting` hosts `ECE` screens. `ADR-0097` keeps `ECE` company-agnostic.
- Decision 6 needs a split name in the canonical schema. The schemas that `#264` (`WM2-01`) added under `schemas/v2/` name no data split, and this ADR does not name one.
- The non-normative note in ADR-0099 says final API bindings wait for `#264` (`WM2-01`). Pull request `#281` merged at `2026-12-25T06:29:37Z` and closed `#264` one second later, after the owner answered the review forms. The prototype still binds no live API, and its mock records are not yet validated against `schemas/v2/`.
- `ADR-0069`, frozen v1 artifacts and tickets `#264` through `#273` are unchanged.
- The build of these screens still needs a Wayfinder map and tickets. This ADR approves the design phase and does not schedule the build.
