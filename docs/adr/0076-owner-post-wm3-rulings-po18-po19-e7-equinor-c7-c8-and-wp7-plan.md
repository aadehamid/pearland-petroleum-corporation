---
status: Decided
date: 2026-11-29
amends: ADR-0071, ADR-0073
authority: Owner (Hamid Adesokan)
source_answers: docs/adr/answers/2026-11-29-owner-post-wm3-rulings.md
---

# ADR-0076: Owner post-WM-3 rulings on `PO-18`, `PO-19`, formal `E7`, primary Equinor assays with `C7`/`C8`, and `WP-7` kickoff plan

## Context

On `2026-11-29`, PRs `#71` through `#77` landed on `main` (`b8d813a`), carrying out [ADR-0074](0074-owner-morning-review-ratification-d3-po16-e7-r2-and-live-dev-r5-06.md) and [ADR-0075](0075-wm2-gate-promotion-po16-acceptance-and-wm3-unlock.md):

- `WM-2` promoted (`ADR-0075`) and `PO-16` advanced to `accepted with conditions` (PR `#72`).
- `PO-18` passed `dReal v4.21.06.1` verification at `delta = 1e-3` across all four invariants (`unsat`) plus the sign-flipped mutant (`delta-sat`) in `fixtures/golden/po18_dreal4_verification_evidence.json` (PR `#73`), staying `planned` pending owner confirmation of its standalone Rachford-Rice flash scope.
- Staging `E7` blind evaluation pack `PPC-E7-PANEL-WM2-20261129` shipped to Cloudflare R2 (`STAGING_PUBLIC_BENCHMARK_PACK`, PR `#74`), `world_export_bundle_v2.py` calibrated at `43,200` rows with per-cutoff Delta `_delta_log/` in R2 (PR `#75`), and live 7-service Docker Compose `DEV-R5-06` passed at `1,580.33` of `8,192` MiB RAM (PR `#76`).
- `WM-3` plantwide aging, MIT `thermo`+`chemicals` tabulated Peng-Robinson VLE, `PO-19` Python state machine (`80` reachable states, `308` transitions), and independent multi-product stream elemental closure (`<= 6.69e-15` relative) merged in PR `#77` with status `MODEL_VERIFIED_AWAITING_FORMAL_E7_PANEL` (`wm3_promoted: false`).

Before carrying out the rulings below, the agent checked live external state on `2026-11-29`:

- `cf auth whoami` returned `"authenticated": true` and `"tokenValid": true` with `workers-r2.read`, `workers-r2.write`, `workers-r2-bucket-item.read`, and `workers-r2-bucket-item.write` scopes.
- `cf r2 buckets list` returned `pearland-petroleum-corp` and `pearland-petroleum-hidden`.
- `docker images` confirmed `dreal/dreal4:latest` (`15dd58030b21`) is present locally for live `PO-18` re-verification.
- `https://www.equinor.com/energy/crude-oil-assays` exposed public downloadable Excel assay files for `BAKKEN 2022 07.xlsx`, `MARS 2025 03.xlsx`, and `SOUTHERN GREEN CANYON 2025 08.xlsx`.

Note on [ADR-0069](0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md): `D-11` (`Option A`) keeps `WP-7` strictly held under `ADR-0069` until Hamid Adesokan approves kickoff. Therefore `ADR-0069` stays untouched and byte-identical (`SHA-256 6b3cfd488e60e003d10206594a576c7c234a994a2a9e6590b7ce0d0ef382f3e4`), and this record carries no `amends: ADR-0069` edge.

## Decision

On `2026-11-29`, Hamid Adesokan approved Option A on all five post-WM-3 rulings (`D-07` through `D-11`) from the Lavish review board (`ppc-owner-post-wm3-review.html`) and directed execution in chat, preserved verbatim in [2026-11-29-owner-post-wm3-rulings.md](answers/2026-11-29-owner-post-wm3-rulings.md):

1. **D-07 (`Option A`, `PO-18` conditional acceptance):**
   > 1. D-07 (Option A): Record verbatim rulings D-07 through D-11 in `docs/adr/answers/` and `ADR-0076`, and promote `PO-18` to `accepted with conditions` in `PPC-REVIEW-004` (standalone Rachford-Rice flash scope accepted for the reduced-order WM-2 FCC DAE; revisit if a trayed FCC flash is added later).

   Board option text accepted: "Option A: Accept PO-18 with conditions (standalone flash scope). Promote PO-18 to accepted with conditions in PPC-REVIEW-004, recording that standalone Rachford-Rice scope covers the current reduced-order FCC model. Cost: low (one ADR + register update). Condition: re-verify if a trayed FCC flash is added later."

2. **D-08 (`Option A`, `PO-19` Quint `max-steps = 12` and conditional acceptance):**
   > 2. D-08 (Option A): Bump `PO-19` Quint Apalache `--max-steps` from `10` to `12` in `scripts/check_quint.sh` (so Apalache covers all 80 reachable states including depth 11), verify CI `quint` passes, and promote `PO-19` to `accepted with conditions` in `PPC-REVIEW-004`.

   Board option text accepted: "Option A: Bump Quint max-steps to 12 and accept PO-19 with conditions. Raise PO-19 Apalache bound in scripts/check_quint.sh from 10 to 12 so Apalache covers all 80 states, then promote PO-19 to accepted with conditions. Cost: low (1-line Quint check update + CI proof + register update)."

3. **D-09 (`Option A`, `WM-3` promotion held for private archive and human `E7` panel):**
   > 3. D-09 (Option A): Keep `WM-3` at `MODEL_VERIFIED_AWAITING_FORMAL_E7_PANEL` (`wm3_promoted: false`, `E7` `planned`) until a private non-public normal-operation historian archive and >=3-reviewer human blind panel are ready.

   Board option text accepted: "Option A: Keep WM-3 awaiting private archive and human E7 panel. Keep WM-3 at MODEL_VERIFIED_AWAITING_FORMAL_E7_PANEL until you provide a private non-public historian archive and run the >= 3-reviewer panel (<= 60% detection). Cost: strictest fidelity; WM-3 stays unpromoted until human panel completes."

4. **D-10 (`Option A`, primary Equinor `OBSERVED` assays, formal `C7`/`C8`, and PR #77 nits):**
   > 4. D-10 (Option A): Ingest public Equinor Mars, Bakken, and Southern Green Canyon crude assays as pinned `OBSERVED` vintages (upload raw/pinned artifacts to Cloudflare R2 if `cf` auth works and record secret-free vintage metadata in the repo), wire `WM-3` hold-out runs onto the primary `OBSERVED` assays (keeping `<= 1e-9` C/H/S/N/O closure across independent multi-product streams), register formal `WM-3` `C7` (hold-out crude-switch continuity) and `C8` (Peng-Robinson table accuracy) rows in `PPC-REVIEW-004`, and fix the 3 small Claude Fable nits from PR #77 (`e_f_j_mol = 68_000` Ebert & Panchal 1995 comment, remove unused `EQUINOR_*` aliases in `generators/wm3_plantwide_aging.py`, and tighten `PO-20` rationale wording for tabulated PR lookup).

   Board option text accepted: "Option A: Ingest public Equinor assays as OBSERVED, register WM-3 C7/C8 thresholds, and fix 3 Fable nits. Fetch public Equinor Mars, Bakken, and SGC assays as pinned OBSERVED vintages, register formal WM-3 C7 (crude-switch continuity) and C8 (PR table error) rows in PPC-REVIEW-004, and fix the 3 small Fable nits. Cost: 1 medium PR; makes WM-3 hold-out switch 100% grounded in primary public assays."

5. **D-11 (`Option A`, scoped `WP-7` kickoff plan after `D-07`..`D-10`, keeping `WP-7` held):**
   > 5. D-11 (Option A): After D-07 through D-10 are merged on `main`, draft a scoped `WP-7` kickoff plan document for my review (keep `WP-7` held per `ADR-0069` until I approve kickoff), and present it via Lavish when ready.

   Board option text accepted: "Option A: Close D-07 to D-10 first, then draft WP-7 kickoff plan. Execute your rulings on D-07 to D-10 first so the register and world-model stack are spotless, then prepare a scoped WP-7 kickoff plan for review. Keeps governance tidy before opening a new work package."

6. **Preserved invariants (verbatim boundaries):**
   > - Temporarily toggle repo visibility to PUBLIC only if needed for CI/Cursor Automation, and ALWAYS restore `aadehamid/pearland-petroleum-corporation` to PRIVATE (`isPrivate: true`) before finishing.
   > - Keep Slice 1 `fixtures/golden/refinery_a_ot_tags.yaml` (SHA-256 `80579952798a6103d3d74afcd873a24d1fb0e66aae91875a05bd68179c567cb4`), `ADR-0069` (SHA-256 `6b3cfd488e60e003d10206594a576c7c234a994a2a9e6590b7ce0d0ef382f3e4`), `world_export_bundle_v1.py`, and historical R4/R5 closure files byte-identical.

## Considered options

- **D-07:** Keeping `PO-18` `planned` to build a new `dReal4` flash check tied to `WM-3` K-values, or leaving `PO-18` `planned` with no further work (not chosen).
- **D-08:** Accepting `PO-19` at `max-steps = 10` (relying on Python BFS for depth 11), or keeping `PO-19` `planned` until `WM-3` promotes (not chosen).
- **D-09:** Amending `PPC-REVIEW-004` section 5 to allow human `E7` scoring on the anonymized public benchmark pack, or granting `WM-3` provisional operational use while `E7` stays open (not chosen).
- **D-10:** Keeping `SYNTHETIC` hold-out analogs by amending `ADR-0070`, or leaving `WM-3` unchanged until `E7` runs (not chosen).
- **D-11:** Authorizing `WP-7` kickoff immediately alongside `D-07`..`D-10`, or pausing new builds for a live end-to-end demo (not chosen).

## Evidence

- Lavish board questions/options and verbatim `/goal` owner execution instruction: [2026-11-29-owner-post-wm3-rulings.md](answers/2026-11-29-owner-post-wm3-rulings.md).
- `PO-18` `dReal v4.21.06.1` verification evidence: `fixtures/golden/po18_dreal4_verification_evidence.json`.
- `WM-3` plantwide verification evidence: `fixtures/golden/wm3_plantwide_validation_evidence.json`.
- Live external tool state checked on `2026-11-29`: `cf auth whoami` (`tokenValid: true`), `cf r2 buckets list` (`pearland-petroleum-corp`, `pearland-petroleum-hidden`), `docker images` (`dreal/dreal4:latest` present), Equinor assay portal `https://www.equinor.com/energy/crude-oil-assays` (`BAKKEN 2022 07.xlsx`, `MARS 2025 03.xlsx`, `SOUTHERN GREEN CANYON 2025 08.xlsx`).

## Consequences

- In this pull request (`D-07` and `D-09`):
  - [PPC-REVIEW-004](../enterprise-architecture/independent-review/PPC-REVIEW-004_Proof_Obligation_and_Validation_Register.md) advances to `v1.10.0`, promoting `PO-18` to `accepted with conditions` (standalone Rachford-Rice flash scope accepted for the reduced-order `WM-2` FCC DAE; re-verify if a trayed FCC flash is added later) and confirming `WM-3` remains `MODEL_VERIFIED_AWAITING_FORMAL_E7_PANEL` (`wm3_promoted: false`, `E7` `planned`) under `D-09`.
  - `verification/dreal4/verify_po18_dreal4.py`, `fixtures/golden/po18_dreal4_verification_evidence.json` (re-verified live in `dreal/dreal4:latest`), and `tests/test_po18_dreal4.py` sync `po18_register_status` to `accepted with conditions`. The earlier float-endpoint precheck field `level_a_numerical_assurance.po18_nonlinear_bounds.po18_register_status: "planned"` in `fixtures/golden/wm2_fcc_validation_evidence.json` (produced by `generators/fcc_dynamic_dae.py` and checked in `tests/test_wm2_fcc_dynamic_dae.py`) is the historical point-in-time precheck value from before `dReal4` execution and `ADR-0076` `D-07`, preserved unchanged so the `ADR-0075` `WM-2` promotion evidence digest remains intact.
- Follow-up pull requests execute in order (pending until merged):
  1. `D-08`: Bump `PO-19` Apalache `--max-steps` from `10` to `12` in `scripts/check_quint.sh`, verify CI `quint` passes, and promote `PO-19` to `accepted with conditions` in `PPC-REVIEW-004`.
  2. `D-10`: Ingest public Equinor Mars, Bakken, and Southern Green Canyon Excel assays as pinned `OBSERVED` vintages (uploaded to `pearland-petroleum-corp` R2 with secret-free vintage metadata in the repo), wire `WM-3` hold-out runs onto the primary assays with `<= 1e-9` C/H/S/N/O closure, register formal `WM-3` `C7` and `C8` rows in `PPC-REVIEW-004`, and fix the three PR `#77` Claude Fable nits.
  3. `D-11`: Draft a scoped `WP-7` kickoff plan document for owner review while keeping `WP-7` held under `ADR-0069`.

## Extension note (2026-11-29)

- Extended by [ADR-0077](0077-owner-wp7-kickoff-rulings-d12-through-d17.md): records owner approval of Option A on kickoff decisions `D-12` through `D-17` from `PPC-PLAN-002`, opening `WP-7B` (`PR-7.1` through `PR-7.3`) and pre-authorizing `PR-7.4` (`WP-7C` opt-in local Compose profiles) once `PR-7.3` merges green while preserving the standing `D-09` `WM-3` hold unchanged.
