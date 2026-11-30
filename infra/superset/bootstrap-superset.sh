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

exec gunicorn \
  --bind "0.0.0.0:8088" \
  --workers 2 \
  --timeout 120 \
  "superset.app:create_app()"
