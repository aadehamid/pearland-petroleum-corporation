#!/bin/sh
set -eu

superset db upgrade
superset fab create-admin \
  --username "${PPC_SUPERSET_ADMIN_USER:-ppc_bi_admin}" \
  --firstname "PPC" \
  --lastname "BI" \
  --email "bi-local@pearland-petroleum.invalid" \
  --password "${PPC_SUPERSET_ADMIN_PASSWORD:-ppc_superset_admin_change_me}" || true
superset init

# Register the pre-materialized read-only governed DuckDB UC-4 scorecard database (explicit read_only mode)
superset set_database_uri \
  -d "PPC Governed UC-4 DuckDB" \
  -u "duckdb:///${PPC_GOVERNED_KPI_DUCKDB_PATH:-/var/lib/ppc/bi/governed_uc4_kpis.duckdb}?access_mode=read_only"

exec gunicorn \
  --bind "0.0.0.0:8088" \
  --workers 1 \
  --threads 4 \
  --timeout 120 \
  "superset.app:create_app()"
