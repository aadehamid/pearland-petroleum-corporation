# Owner Rulings: Morning Review Decisions (D-01 to D-06) and Follow-Up Execution Scope (2026-11-29)

- **Authority:** Owner (Hamid Adesokan)
- **Channel:** Interactive Lavish Editor review board (`ppc-owner-morning-review.html`) and follow-up chat instruction
- **Lavish submission timestamp (UTC):** `2026-11-29T15:46:53Z`
- **Follow-up chat timestamp (local):** `2026-11-29 09:50:56 -0600` (`2026-11-29T15:50:56Z`)
- **Repository baseline at review:** `aadehamid/pearland-petroleum-corporation` on `main @ 9df5895` (`PRIVATE`), PRs `#61` and `#63` to `#70` merged.

## Verbatim owner submission (Lavish tracked batch)

> PPC Owner Morning Review decisions (tracked batch):
>
> - D-01 (Confirm or reverse stand-in ADRs (ADR-0071, ADR-0072, ADR-0073)): Confirm all three ADRs (ADR-0071, ADR-0072, ADR-0073) as written
> - D-02 (WM-2 gate and D3 gradient boosting threshold): Option A: Amend D3 to relative ceiling (<= real-vs-real control), keep D2 5-seed median rule, run WM-2 Level E, and unlock WM-3 once Level E passes
> - D-03 (PO-16 (MMS) and PO-18 (dReal4) scope): Amend PO-16 to accept lumped-riser time MMS and schedule a dReal4 container run for PO-18
> - D-04 (WM-2 blind evaluation pack and E7 panel setup): Prepare held-out real segments and upload salted answer keys to pearland-petroleum-hidden R2 next
> - D-05 (ADR-0068 Conditions 11 and 12 live R2 rollout): Calibrate at 43,000-row scale and switch to Delta _delta_log/ cutoff directories before live R2 re-upload
> - D-06 (Pre-existing owner-held gates (R4, R5, DEV-R5-06, WP-7)): Run DEV-R5-06 against live Docker Compose stores before closing R5

Owner freeform message in the same Lavish session:

> let me know when you get them

## Option text and recommendations presented on the Lavish review board

- **D-01 (Recommended option selected):**
  - Title: "Confirm all three ADRs as written"
  - Description: "Ratify ADR-0071, keep WM-1 promoted with PO-13 to PO-15 accepted with conditions, and keep PO-17 accepted with conditions under ADR-0073."
- **D-02 (Recommended option selected):**
  - Title: "Option A: Key D3 to the real-vs-real control, run WM-2 Level E, and unlock WM-3"
  - Description: "Amend PPC-REVIEW-004 so D3 requires synthetic AUC <= max(0.60, real-vs-real control), keep Condition 2.8 (5-seed median) for D2, run a 30-day WM-2 Level E report, and unlock WM-3 model code once Level E passes."
- **D-03 (Selected option):**
  - Title: "Amend PO-16 for lumped-riser time MMS and schedule dReal4 for PO-18"
  - Description: "Update PPC-REVIEW-004 so PO-16 matches the lumped FCC DAE, and run PO-18 inside a dedicated dReal4 container."
- **D-04 (Selected option):**
  - Title: "Upload held-out segments and salted answer keys to pearland-petroleum-hidden R2"
  - Description: "Package a fresh non-committed E7 pack in private R2 so engineer review can start once WM-2 is ready."
- **D-05 (Selected option):**
  - Title: "Calibrate at 43,000 rows and use Delta _delta_log/ cutoffs for live R2"
  - Description: "Emit Delta transaction logs per cutoff so downstream Lakehouse readers consume native Delta tables."
- **D-06 (Selected option):**
  - Title: "Run DEV-R5-06 against live Docker Compose stores first"
  - Description: "Execute the adverse and shift check against the 7-service Compose stack before drafting R5 closure."

## Verbatim follow-up execution instruction (chat, 2026-11-29)

> /goal continue going on all 6, including including WM-2 promotion), and  also start implementing WM-3 model code right after WM-2 unlocks
> push to directly to pearland-petroleum-hidden and the Phase 2 R2 bucket if cf auth works
>
> Also i made changes to way of wroking. There are now tow options for how to see a PR though. Take a look at it
