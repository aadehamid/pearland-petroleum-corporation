-- Governed Read-Only UC-4 Scorecard Views for Apache Superset (WP-7C, ADR-0077 D-13 Option A)
-- Reads ONLY observable cutoff-scoped KPI and UC-4 mode-swing tables materialized by
-- `lakehouse/build_governed_uc4_duckdb.py`. Never accesses hidden-truth tables or hidden R2 buckets.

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
WITH balanced_ref AS (
    SELECT CAST(margin_usd_per_day AS DOUBLE) AS balanced_margin_usd_per_day
    FROM observable_uc4_mode_runs
    WHERE mode = 'balanced'
    LIMIT 1
)
SELECT
    r.mode,
    r.case_id,
    r.feasibility_status,
    CAST(r.cdu_feed_bpd AS DOUBLE) AS cdu_feed_bpd,
    CAST(r.ulsd_production_bpd AS DOUBLE) AS ulsd_production_bpd,
    CAST(r.bob_production_bpd AS DOUBLE) AS bob_production_bpd,
    CAST(r.margin_usd_per_day AS DOUBLE) AS margin_usd_per_day,
    CASE
        WHEN b.balanced_margin_usd_per_day IS NULL THEN NULL
        ELSE CAST(r.margin_usd_per_day AS DOUBLE) - b.balanced_margin_usd_per_day
    END AS margin_uplift_vs_balanced_usd_per_day,
    r.badge,
    r.provenance_class
FROM observable_uc4_mode_runs r
LEFT JOIN balanced_ref b ON TRUE;

CREATE OR REPLACE VIEW v_epm_kpi_summary AS
SELECT
    cutoff_slug,
    COUNT(*) AS kpi_row_count,
    MAX(CASE WHEN kpi_name = 'Unplanned Capacity Loss' THEN kpi_value ELSE NULL END) AS max_unplanned_capacity_loss_bpd,
    MIN(ulsd_otif_pct) AS min_ulsd_otif_pct,
    MIN(all_product_otif_pct) AS min_all_product_otif_pct
FROM v_scn_c_cutoff_kpis
GROUP BY cutoff_slug
ORDER BY cutoff_slug;
