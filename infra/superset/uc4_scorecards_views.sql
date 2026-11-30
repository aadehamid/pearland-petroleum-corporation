-- Governed Read-Only UC-4 Scorecard Views for Apache Superset (WP-7C, ADR-0077 D-13 Option A)
-- Reads ONLY observable cutoff-scoped KPI and UC-4 mode-swing tables.
-- Never accesses hidden-truth tables, hidden R2 buckets, or scoring keys.

CREATE OR REPLACE VIEW v_scn_c_cutoff_kpis AS
SELECT
    cutoff_slug,
    release_id,
    branch_id,
    kpi_name,
    CAST(value AS DOUBLE) AS kpi_value,
    unit,
    CAST(ulsd_otif_pct AS DOUBLE) AS ulsd_otif_pct,
    CAST(all_product_otif_pct AS DOUBLE) AS all_product_otif_pct,
    provenance_class,
    effective_at_utc,
    published_at_utc
FROM observable_kpi_facts;

CREATE OR REPLACE VIEW v_uc4_mode_swing_scorecard AS
SELECT
    mode,
    case_id,
    feasibility_status,
    CAST(cdu_feed_bpd AS DOUBLE) AS cdu_feed_bpd,
    CAST(ulsd_production_bpd AS DOUBLE) AS ulsd_production_bpd,
    CAST(bob_production_bpd AS DOUBLE) AS bob_production_bpd,
    CAST(margin_usd_per_day AS DOUBLE) AS margin_usd_per_day,
    CAST(
        margin_usd_per_day - FIRST_VALUE(margin_usd_per_day) OVER (
            ORDER BY CASE WHEN mode = 'balanced' THEN 0 ELSE 1 END, mode
        ) AS DOUBLE
    ) AS margin_uplift_vs_balanced_usd_per_day,
    badge,
    provenance_class
FROM observable_uc4_mode_runs;

CREATE OR REPLACE VIEW v_epm_kpi_summary AS
SELECT
    cutoff_slug,
    COUNT(*) AS kpi_row_count,
    MAX(kpi_value) AS max_unplanned_capacity_loss_bpd,
    MIN(ulsd_otif_pct) AS min_ulsd_otif_pct,
    MIN(all_product_otif_pct) AS min_all_product_otif_pct
FROM v_scn_c_cutoff_kpis
GROUP BY cutoff_slug
ORDER BY cutoff_slug;
