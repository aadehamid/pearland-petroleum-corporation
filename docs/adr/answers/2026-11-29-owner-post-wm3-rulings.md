# Owner Rulings: Post-WM-3 Gate Decisions (D-07 to D-11) and Execution Scope (2026-11-29)

- **Authority:** Owner (Hamid Adesokan)
- **Channel:** Interactive Lavish review board (`personal-agent-skills/.lavish/ppc-owner-post-wm3-review.html`, stored in the sibling home repository) and follow-up `/goal` chat instruction
- **Date:** `2026-11-29`
- **Repository baseline at review:** `aadehamid/pearland-petroleum-corporation` on `main @ b8d813a` (`PRIVATE`), PRs `#71` to `#77` merged.
- **Note on formatting:** HTML tags from the Lavish board were stripped to plain text below while keeping every word, number, and code identifier intact. The raw Lavish submission payload was summarized into Relate memory slot `owner/pending-decisions` in the prior session and confirmed directly in the verbatim `/goal` chat instruction below.

## Questions, options, and recommendations presented on the Lavish review board

### D-07: PO-18 (dReal4 nonlinear Arrhenius and flash bounds) formal status

- **What passed:** dReal v4.21.06.1 proved unsat at delta = 1e-3 on WM-2 Arrhenius + 4D lump bounds, Slice 1 ODE faces, standalone Rachford-Rice df/dV < 0, and 16-corner CasADi parity (<= 1e-12). Sign-flipped mutant returned delta-sat.
- **Why it is still planned:** The merged reduced-order WM-2 FCC DAE omits a trayed flash, so flash root uniqueness ran on a standalone Rachford-Rice fixture rather than an internal WM-2 flash.
- **Option A (Recommended, selected):** Option A: Accept PO-18 with conditions (standalone flash scope). Promote PO-18 to accepted with conditions in PPC-REVIEW-004, recording that standalone Rachford-Rice scope covers the current reduced-order FCC model. Cost: low (one ADR + register update). Condition: re-verify if a trayed FCC flash is added later.
- **Option B:** Option B: Keep PO-18 planned and verify WM-3 flash with dReal4. Keep PO-18 planned and run a follow-up dReal4 container check on a flash model tied directly to WM-3 hydrocarbon K-values. Cost: medium (new dReal4 formulation + container run).
- **Option C:** Option C: Keep PO-18 planned and defer. Leave PO-18 planned with no further work right now. Cost: zero now; leaves one WM-2 proof row open.

### D-08: PO-19 (tank certification and crude-switch state machine) formal status

- **What passed:** Quint Apalache verifies safety_all at max-steps = 10 plus 3 failing mutants in CI, and the Python mirror PO19TankCertAndCrudeSwitchSM passed exhaustive BFS over all 80 reachable states and 308 transitions with 0 mismatches.
- **Minor gap found by Fable:** 4 of the 80 reachable states sit at depth 11 (one step past --max-steps=10). Python BFS verified them, and bumping Apalache to --max-steps=12 closes the gap in Quint too.
- **Option A (Recommended, selected):** Option A: Bump Quint max-steps to 12 and accept PO-19 with conditions. Raise PO-19 Apalache bound in scripts/check_quint.sh from 10 to 12 so Apalache covers all 80 states, then promote PO-19 to accepted with conditions. Cost: low (1-line Quint check update + CI proof + register update).
- **Option B:** Option B: Accept PO-19 with conditions at max-steps 10. Promote PO-19 to accepted with conditions now without raising Apalache depth, relying on Python BFS for depth 11. Cost: lowest, but keeps a 1-step gap between Quint depth and full state diameter.
- **Option C:** Option C: Keep PO-19 planned until WM-3 promotes. Keep PO-19 planned until the full WM-3 gate closes. Cost: zero now.

### D-09: Formal E7 blind engineer panel and WM-3 promotion gate

- **What is ready:** WM-3 mechanistic checks all pass (MODEL_VERIFIED_AWAITING_FORMAL_E7_PANEL). Staging pack PPC-E7-PANEL-WM2-20261129 is live in R2 with anonymized REFA.FCC.* tags and hidden salted keys.
- **Why formal E7 is blocked:** PPC-REVIEW-004 section 5 requires >= 3 independent engineers judging 20 6-day episodes where the 10 real windows come from a private non-public historian archive, not the public CEP-FCC-Benchmark zip.
- **Option A (Recommended, selected):** Option A: Keep WM-3 awaiting private archive and human E7 panel. Keep WM-3 at MODEL_VERIFIED_AWAITING_FORMAL_E7_PANEL until you provide a private non-public historian archive and run the >= 3-reviewer panel (<= 60% detection). Cost: strictest fidelity; WM-3 stays unpromoted until human panel completes.
- **Option B:** Option B: Amend PPC-REVIEW-004 to allow human E7 on anonymized public benchmark pack. Record an owner ADR amending PPC-REVIEW-004 section 5 so the human blind panel can score the anonymized R2 staging pack under the no-external-lookup rule. Tradeoff: unblocks recruiting reviewers now, but real episodes remain drawn from a public archive.
- **Option C:** Option C: Grant WM-3 provisional model-verified status while E7 stays open. Record an owner ADR granting WM-3 provisional operational use (like QUALIFIED_PROVISIONAL on R5) while keeping formal E7 planned for later human execution. Tradeoff: allows downstream work to consume WM-3 immediately without lowering the E7 bar.

### D-10: WM-3 formal Level C thresholds and primary Equinor crude assays

- **Current implementation:** wm3_plantwide_aging.py uses SYNTHETIC hold-out analogs of Mars, Bakken, and Southern Green Canyon and marks the 720-min switch and 880-cell Peng-Robinson error checks as PRE_REGISTRATION_TRANSIENT_CHECK.
- **What needs ruling:** ADR-0070 names Equinor Mars/Bakken to SGC hold-out switches, and PPC-REVIEW-004 section 5 defines C1-C6 for WM-1 and WM-2 only. Plus 3 tiny Fable nits from PR #77 can be cleaned up in the same PR.
- **Option A (Recommended, selected):** Option A: Ingest public Equinor assays as OBSERVED, register WM-3 C7/C8 thresholds, and fix 3 Fable nits. Fetch public Equinor Mars, Bakken, and SGC assays as pinned OBSERVED vintages, register formal WM-3 C7 (crude-switch continuity) and C8 (PR table error) rows in PPC-REVIEW-004, and fix the 3 small Fable nits. Cost: 1 medium PR; makes WM-3 hold-out switch 100% grounded in primary public assays.
  - The 3 small Claude Fable nits listed on the board:
    1. Fix comment on e_f_j_mol = 68_000 in wm3_plantwide_aging.py: cite Ebert & Panchal (1995) rather than Panchal (1999) (which uses 48 kJ/mol).
    2. Remove unused backwards-compatibility aliases EQUINOR_BAKKEN, EQUINOR_MARS, SOUTHERN_GREEN_CANYON.
    3. Tighten the PO-20 rationale sentence to mention that thermodynamic properties use the ADR-0070 tabulated Peng-Robinson lookup (not a learned fast surrogate).
- **Option B:** Option B: Keep SYNTHETIC analogs, register WM-3 C7/C8 thresholds, and fix 3 Fable nits. Keep the current SYNTHETIC hold-out analogs (amending ADR-0070 to make primary Equinor ingestion optional), register formal C7/C8 bounds, and fix the 3 Fable nits. Cost: 1 small PR; avoids external Equinor file parsing.
- **Option C:** Option C: Leave WM-3 as-is until E7. Keep the pre-registration checks and synthetic analogs as merged in PR #77 until E7 runs. Cost: zero now.

### D-11: Next major workstream priority (WP-7 kickoff vs closeout vs demo)

- **What is done:** WP-0 through WP-6, WP-8A, WP-8B (v2 Delta in R2), DEV-R5-06 live Compose, WM-1, WM-2, and WM-3 model code are all on main.
- **What stays owner-held:** WP-7 remains explicitly held under ADR-0069 until you authorize kickoff.
- **Option A (Recommended, selected):** Option A: Close D-07 to D-10 first, then draft WP-7 kickoff plan. Execute your rulings on D-07 to D-10 first so the register and world-model stack are spotless, then prepare a scoped WP-7 kickoff plan for review. Keeps governance tidy before opening a new work package.
- **Option B:** Option B: Authorize WP-7 kickoff now alongside D-07 to D-10. Lift the ADR-0069 hold on WP-7 now and begin implementation right after D-07 to D-10 land. Fastest path to WP-7 delivery.
- **Option C:** Option C: Pause new builds and prepare live end-to-end demo. Hold WP-7 and wire a live interactive walkthrough of the workspace UI, WM-2/WM-3 telemetry, and live Compose stack. Best if you want to inspect the full system live before adding more scope.

## Verbatim owner execution instruction (chat, 2026-11-29)

> /goal Continue work in /Users/hamidadesokan/Dropbox/1_PROJECTS/pearland-petroleum-corporation (aadehamid/pearland-petroleum-corporation, currently PRIVATE on main
>     at b8d813a after PRs #71-#77).
>
>     Start by reading AGENTS.md, loading clear-writing and way-of-working, and running `scripts/memory.sh brief` to recall project state. Execute my five approved
>     post-WM-3 rulings from 2026-11-29 (all Option A, recorded in Relate memory slot `owner/pending-decisions` and `.lavish/ppc-owner-post-wm3-review.html`):
>
>     1. D-07 (Option A): Record verbatim rulings D-07 through D-11 in `docs/adr/answers/` and `ADR-0076`, and promote `PO-18` to `accepted with conditions` in
>     `PPC-REVIEW-004` (standalone Rachford-Rice flash scope accepted for the reduced-order WM-2 FCC DAE; revisit if a trayed FCC flash is added later).
>     2. D-08 (Option A): Bump `PO-19` Quint Apalache `--max-steps` from `10` to `12` in `scripts/check_quint.sh` (so Apalache covers all 80 reachable states including
>     depth 11), verify CI `quint` passes, and promote `PO-19` to `accepted with conditions` in `PPC-REVIEW-004`.
>     3. D-09 (Option A): Keep `WM-3` at `MODEL_VERIFIED_AWAITING_FORMAL_E7_PANEL` (`wm3_promoted: false`, `E7` `planned`) until a private non-public normal-operation
>     historian archive and >=3-reviewer human blind panel are ready.
>     4. D-10 (Option A): Ingest public Equinor Mars, Bakken, and Southern Green Canyon crude assays as pinned `OBSERVED` vintages (upload raw/pinned artifacts to
>     Cloudflare R2 if `cf` auth works and record secret-free vintage metadata in the repo), wire `WM-3` hold-out runs onto the primary `OBSERVED` assays (keeping `<=
>     1e-9` C/H/S/N/O closure across independent multi-product streams), register formal `WM-3` `C7` (hold-out crude-switch continuity) and `C8` (Peng-Robinson table
>     accuracy) rows in `PPC-REVIEW-004`, and fix the 3 small Claude Fable nits from PR #77 (`e_f_j_mol = 68_000` Ebert & Panchal 1995 comment, remove unused `EQUINOR_*`
>     aliases in `generators/wm3_plantwide_aging.py`, and tighten `PO-20` rationale wording for tabulated PR lookup).
>     5. D-11 (Option A): After D-07 through D-10 are merged on `main`, draft a scoped `WP-7` kickoff plan document for my review (keep `WP-7` held per `ADR-0069` until I
>     approve kickoff), and present it via Lavish when ready.
>
>     Process and hard boundaries:
>     - Follow `way-of-working` full path on every PR: `scripts/check.sh` before every push, independent Claude Fable 5.2 review (`claude -p --model fable --effort high
>     --permission-mode plan`) before every push, `path-ledger.py mark <N> --path full --agent antigravity`, and `merge-on-verdict.sh` watching CI + Cursor Automation.
>     - Temporarily toggle repo visibility to PUBLIC only if needed for CI/Cursor Automation, and ALWAYS restore `aadehamid/pearland-petroleum-corporation` to PRIVATE
>     (`isPrivate: true`) before finishing.
>     - Keep Slice 1 `fixtures/golden/refinery_a_ot_tags.yaml` (SHA-256 `80579952798a6103d3d74afcd873a24d1fb0e66aae91875a05bd68179c567cb4`), `ADR-0069` (SHA-256
>     `6b3cfd488e60e003d10206594a576c7c234a994a2a9e6590b7ce0d0ef382f3e4`), `world_export_bundle_v1.py`, and historical R4/R5 closure files byte-identical.
>     - Update Relate project memory (`scripts/memory.sh`) and confirm `scripts/memory.sh check` and `scripts/check.sh` pass on `main` before finishing.
