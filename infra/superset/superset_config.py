"""Local opt-in Apache Superset configuration for PPC WP-7C BI profile (ADR-0077 D-13 Option A)."""
import os

SECRET_KEY = os.environ.get("SUPERSET_SECRET_KEY", "ppc_superset_change_me_local_only")
SQLALCHEMY_DATABASE_URI = os.environ.get(
    "PPC_SUPERSET_METADATA_URI",
    "sqlite:////app/superset_home/superset.db?check_same_thread=false",
)
SQLALCHEMY_ENGINE_OPTIONS = {"connect_args": {"timeout": 30}}
ROW_LIMIT = 5000
ENABLE_PROXY_FIX = True
PUBLIC_ROLE_LIKE = None
WTF_CSRF_ENABLED = True
PREVENT_UNSAFE_DB_CONNECTIONS = True

# Governed read-only DuckDB path mounted read-only into the Superset container
PPC_GOVERNED_KPI_DUCKDB_PATH = os.environ.get(
    "PPC_GOVERNED_KPI_DUCKDB_PATH", "/var/lib/ppc/bi/governed_uc4_kpis.duckdb"
)
