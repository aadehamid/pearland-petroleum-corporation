# Owner Rulings — World Model Hardening Plan (`ADR-0070`, 2026-11-29)

- **Authority:** Owner (Hamid Adesokan)
- **Channel:** Interactive Lavish Editor review board (`ppc-world-model-hardening-adr0070.html`)
- **Timestamp (UTC):** `2026-11-29T03:47:38.944Z` (decision submission), followed by owner messages at `2026-11-29T03:47:54Z` and `2026-11-29T03:48:26Z`
- **Baseline:** Closed Slice 1 on `main` (`58ad90c`, [ADR-0069](../0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md))

## Verbatim owner submission

> Owner ADR-0070 World Model Hardening Decisions (from Lavish Review Board):
> - Decision 1 (Tier Scope & Sequencing): TIER1_THEN_TIER2_THEN_TIER3
> - Decision 2 (Dynamic Solver Stack): PYTHON_CASADI_IDAS
> - Decision 3 (Historian Store): POSTGRES_AND_DELTA_SDT
> - Decision 4 (Validation Target): LEVELS_A_TO_E_WITH_CEP_FCC
> - Decision 5 (Flowsheet Baseline): KEEP_ADR0054_HCU_FLOWSHEET

## Verbatim owner follow-up messages (same Lavish session)

At `2026-11-29T03:47:54Z`:

> I am alignedf with all your recommendations

At `2026-11-29T03:48:26Z` (before ending the Lavish session):

> I am aligned on all your recommendations

## Option text presented on the Lavish review board

- `TIER1_THEN_TIER2_THEN_TIER3`: "Tier 1 → Tier 2 → Tier 3 (Recommended): Ship the L3–L5 realism skin + Z3/Quint isolated SIS first (highest realism gain per PR), then Tier 2 dynamic FCC in `CasADi + IDAS`, then Tier 3 plantwide fouling/aging."
- `PYTHON_CASADI_IDAS`: "Python-first CasADi + SUNDIALS IDAS + thermo/chemicals (Recommended): Single-language Python stack matching PPC's existing repo, LGPL-3.0 / BSD-3 / MIT licenses, built-in automatic differentiation and stiff DAE integration."
- `POSTGRES_AND_DELTA_SDT`: "Existing Postgres 17 + R2 Delta/Parquet with SDT compressor (Recommended): Implement AVEVA-style Exception + Swinging Door Trending in Python writing to existing Postgres 17 and Delta Lake — zero new containers, stays inside the `8,192 MB` RAM budget."
- `LEVELS_A_TO_E_WITH_CEP_FCC`: "Full Levels A–E with CEP-FCC-Benchmark (Recommended): Gate CI on Levels A–C (conservation, MMS, index-1, APMonitor FCC 2 min/90 min steps) and run Level D (`CEP-FCC-Benchmark` z-score spectra + C2ST `AUC < 0.60`) and Level E (alarm rates, Harris index, ASTM scatter) in validation reports."
- `KEEP_ADR0054_HCU_FLOWSHEET`: "Keep locked ADR-0054 180 kbpd FCC + HCU flowsheet (Recommended): Preserves all 24 units, 44 streams, `physical_graph.py` consistency, and Slice 1 Scenario A/B contracts with zero rework."
