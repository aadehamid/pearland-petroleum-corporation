# Owner answers: PPC World Model v2 Wayfinder map #213 (2026-12-21 to 2026-12-23)

This record indexes the owner's verbatim replies across the 11 closed grilling tickets on Wayfinder map [#213](https://github.com/aadehamid/pearland-petroleum-corporation/issues/213) (`PPC World Model v2: Shared Synthetic Data and Headless Integration`) and the 2026-12-23 `/to-spec` confirmation. Research tickets (`#219`, `#220`, `#221`, `#234`, `#236`) supplied cited evidence without owner approval replies. Each accepted recommendation is bounded strictly to the question and option presented in its linked GitHub issue comment; nothing is added to any `"yes to all"` reply.

## Issue replies (GitHub comments on `aadehamid/pearland-petroleum-corporation`)

- **[#217](https://github.com/aadehamid/pearland-petroleum-corporation/issues/217#issuecomment-7924442938) (2026-12-21):** Ten decisions (Q1 to Q10) across two grilling rounds accepted every recommended option verbatim via interactive `ask_question` prompts, with no custom text added.
- **[#218](https://github.com/aadehamid/pearland-petroleum-corporation/issues/218#issuecomment-7927878807) (2026-12-21):** Twelve decisions (Q1 to Q12) across two grilling rounds accepted every recommended option verbatim via interactive `ask_question` prompts, with no custom text added.
- **[#222](https://github.com/aadehamid/pearland-petroleum-corporation/issues/222#issuecomment-7930595829) (2026-12-21, Round 1 and 2):** Owner replied `"Yes to all"` to Round 1 and Round 2.
- **[#222](https://github.com/aadehamid/pearland-petroleum-corporation/issues/222#issuecomment-7932073179) (2026-12-22, alternate draft):** Owner replied `"Yes to all"` for Round 1 (Q1 to Q9) and `"yes to all"` for Round 2 (Q10 to Q14).
- **[#222](https://github.com/aadehamid/pearland-petroleum-corporation/issues/222#issuecomment-7932277134) (2026-12-22, reconciliation ruling superseding the four differences above):** Owner replied `"yes to all"`.
- **[#223](https://github.com/aadehamid/pearland-petroleum-corporation/issues/223#issuecomment-7932755739) (2026-12-22):**
  - Round 1 (Q1 to Q8):
    > Yes to all with comments below.
    > Q1 what do we mean to keep frozen PPC-018, j29_customer_delivery.py, unit5a-v1/, and unit5a-v2/ untouched as regression fixtures?
    > Q3: Use Kimi K 2.8 preview for all unstructured data generation
    > Q6: Another key messiness is diferent names for different tags for varius reasons such as site difference, legacy systems eatc. We will need to harmonize or canoniced these names before contextualization. This is always a big problme and so must be well represented in the opreational data
  - Round 2 (Q9 to Q14):
    > yes to all. The most important is that the unstrucured data must be connected to relevant data and over time so that we can query the state of the buisness when a decisions was made and what documents support those decisions and so on
- **[#227](https://github.com/aadehamid/pearland-petroleum-corporation/issues/227#issuecomment-7934598177) (2026-12-22):**
  - After Round 1 draft:
    > Why dont we wants to use the below now since we are building for a realistisc enteprise theses systems should not be optional
    > OpenMetadata (3.58 GiB), Twenty CRM (1.79 GiB), and ERPNext (3.33 GiB) as opt-in profiles
    > Relate should be a first class tool. It gives us capability that were not possible before.
    > I do want the solution to eventually run froma place where anyone accessing the various capabilities can access the data. This mean eventually the data will not sit on my Mac. we can use exe.dev as needed. Please check exe.dev existing VM. we can create a new one as needed.
  - On `exe.dev` machine enrollment and hybrid compute:
    > in order to relieve Omacrch of the memory a little but we can also create an exe native VM to hosue specific data. I agree with the cloudfare deciisions
  - On shared VM capacity and laptop headroom:
    > As far as below goes it is okay. I dont run all the VM at the same time.
    > I do run other things on Omarchy... so I must also have memory and storage to do normal laptop stuffs.. this is why I want to have something in exe.dev dedicated VM to relieve Omarchy  A little bit
  - Final confirmation of Round 2 (Q1 to Q8):
    > Also we can leverage Relate WASM capability to expose graph on the app or web as needed.
    > yes to all
- **[#224](https://github.com/aadehamid/pearland-petroleum-corporation/issues/224#issuecomment-7935198219) (2026-12-22):** Round 1 (Q1 to Q9) owner replied `"yes to all"`.
- **[#225](https://github.com/aadehamid/pearland-petroleum-corporation/issues/225#issuecomment-7939328843) (2026-12-22):** Round 1 (Q1 to Q9) owner replied `"yes to all"`.
- **[#226](https://github.com/aadehamid/pearland-petroleum-corporation/issues/226#issuecomment-7999963580) (2026-12-23):**
  - Round 1 (Q1 to Q8): `"Yest to all. comments below:\nQ3: can you say more about this please?"`
  - Q3 follow-up (staging ledger before vendor API write): `"yes"`
- **[#237](https://github.com/aadehamid/pearland-petroleum-corporation/issues/237#issuecomment-8018488739) (2026-12-24 UTC / 2026-12-23 CT):** Round 1 (Q1 to Q6): `"Yes, we are.\n\nyes to all."`
- **[#233](https://github.com/aadehamid/pearland-petroleum-corporation/issues/233#issuecomment-8018737664) (2026-12-24 UTC / 2026-12-23 CT):** Round 1 (Q1 to Q9): `"yes to all"`
- **[#235](https://github.com/aadehamid/pearland-petroleum-corporation/issues/235#issuecomment-8019267836) (2026-12-24 UTC / 2026-12-23 CT):** Round 1 (Q1 to Q10): `"Yes to all."`

## `/to-spec` consolidation confirmation (2026-12-23, interactive session)

Owner selected all four recommended options when converting Wayfinder map `#213` into specification [#257](https://github.com/aadehamid/pearland-petroleum-corporation/issues/257), `GLOSSARY.md` updates, and `ADR-0092` through `ADR-0098`:

1. Testing seams: `(Recommended) Approved — use these five existing highest-level PPC seams`
2. Clock reconciliation (`#223`/`#225` vs `#226`): `(Recommended) Keep both explicitly with UTC _utc suffixes in the superset schema: artifact lifecycle (7 clocks) plus event/query clocks (observed_at_utc, cutoff_utc)`
3. `GLOSSARY.md` additions: `(Recommended) Add all six: Access Grant, Release Authorization, Operational Permit, Crosswalk Assertion, Reliance Link, VERIFICATION_DRIFT`
4. ADR structure: `(Recommended) Thematic sequential ADRs (ADR-0092 to ADR-0098) covering calendar, workforce, runtime/conservation, generation/Kimi, storage/Relate/R2, projections/ontology, and live write-back/verification — each amending prior ADRs cleanly`
