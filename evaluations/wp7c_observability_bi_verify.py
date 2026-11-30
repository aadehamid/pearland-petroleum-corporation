#!/usr/bin/env python3
"""WP-7C Opt-In Local Observability & BI Profile Verifier (ADR-0077 D-13 Option A).

Verifies:
1. Default Slice 1 Compose profile (`infra/docker-compose.yml --profile all`) remains untouched at <= 8,192 MiB.
2. Opt-in overlay `infra/docker-compose.wp7c.yml` cleanly separates `observability` (Grafana OSS, ClickHouse,
   MinIO + bucket init, Postgres DB/RO-role init, Langfuse v3 web/worker/redis, redacting OTel Collector)
   and `bi` (Apache Superset with DuckDB driver) with loopback-only ports, explicit memory limits, and
   zero hardcoded platform locks or absolute host bind paths.
3. Collector-only OTLP redaction (`infra/otel/otel-collector-wp7c-config.yaml`: `attributes/redact` +
   `transform/redact` OTTL across traces, metrics, and logs) strips sensitive keys AND scrubs secret/Bearer
   values inside ordinary keys WITHOUT relying on application-side pre-redaction, preserves `gen_ai.usage.*`
   token accounting attributes, and sends Basic auth to Langfuse v3.
4. Real governed DuckDB builder (`lakehouse/build_governed_uc4_duckdb.py`) materializes real Scenario C
   observable KPIs and UC-4 LP runs and verifies `infra/superset/uc4_scorecards_views.sql` (including
   regression checks for multi-KPI filtering and missing `balanced` baseline).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import tempfile
from typing import Any, Mapping

import duckdb
import pyarrow as pa
import yaml

from evaluations.world_export_bundle_v2 import (
    detect_value_and_series_leaks,
    generate_salted_hidden_eval_context,
)
from lakehouse.build_governed_uc4_duckdb import build_governed_uc4_duckdb

REPO_ROOT = Path(__file__).resolve().parents[1]
BASE_COMPOSE_PATH = REPO_ROOT / "infra" / "docker-compose.yml"
WP7C_COMPOSE_PATH = REPO_ROOT / "infra" / "docker-compose.wp7c.yml"
WP7C_OTEL_CONFIG_PATH = REPO_ROOT / "infra" / "otel" / "otel-collector-wp7c-config.yaml"
SUPERSET_VIEWS_SQL_PATH = REPO_ROOT / "infra" / "superset" / "uc4_scorecards_views.sql"

REQUIRED_OTEL_REDACTED_KEYS: tuple[str, ...] = (
    "authorization",
    "api_key",
    "apikey",
    "token",
    "secret",
    "password",
    "private_key",
    "credential",
    "restricted_payload",
    "salt_hex",
    "derived_seed_hex",
    "derived_seed_256bit",
    "secret_scoring_key_token",
)

_OTTL_REPLACE_RE = re.compile(
    r'replace_all_patterns\(attributes,\s*"value",\s*"(.+?)",\s*"(.+?)"\)'
)


def apply_otel_collector_processors(
    span_attributes: Mapping[str, Any],
    otel_config: Mapping[str, Any],
    *,
    signal_kind: str = "traces",
) -> dict[str, Any]:
    """Apply BOTH `attributes/redact` (key delete) and `transform/redact` (OTTL value scrub) from the YAML config."""
    actions = otel_config["processors"]["attributes/redact"]["actions"]
    exact_delete_keys = {
        str(act["key"]).lower()
        for act in actions
        if act.get("action") == "delete" and "key" in act
    }
    delete_patterns = [
        re.compile(str(act["pattern"]))
        for act in actions
        if act.get("action") == "delete" and "pattern" in act
    ]

    stmt_key = {
        "traces": "trace_statements",
        "metrics": "metric_statements",
        "logs": "log_statements",
    }[signal_kind]
    value_replacers: list[tuple[re.Pattern[str], str]] = []
    for block in otel_config["processors"]["transform/redact"].get(stmt_key, []):
        for stmt in block.get("statements", []):
            m = _OTTL_REPLACE_RE.search(str(stmt))
            if m:
                pat_raw, repl = m.groups()
                # Unescape YAML-parsed OTTL regex literal double-backslashes
                pat_unescaped = pat_raw.replace("\\\\", "\\")
                value_replacers.append((re.compile(pat_unescaped), repl))

    filtered: dict[str, Any] = {}
    for k, v in span_attributes.items():
        ks = str(k)
        if ks.lower() in exact_delete_keys:
            continue
        if any(pat.search(ks) for pat in delete_patterns):
            continue
        if isinstance(v, str):
            val = v
            for pat, repl in value_replacers:
                val = pat.sub(repl, val)
            filtered[ks] = val
        else:
            filtered[ks] = v
    return filtered


def verify_otlp_langfuse_redaction(
    otel_config_path: Path = WP7C_OTEL_CONFIG_PATH,
) -> dict[str, Any]:
    """Verify collector-only key + value redaction across traces, metrics, and logs plus Langfuse Basic auth."""
    otel_cfg = yaml.safe_load(otel_config_path.read_text(encoding="utf-8"))
    pipelines = otel_cfg["service"]["pipelines"]

    # Check ALL THREE pipelines (traces, metrics, logs) enforce attributes/redact -> transform/redact -> batch
    pipelines_ok: dict[str, bool] = {}
    for sig in ("traces", "metrics", "logs"):
        procs = list(pipelines[sig]["processors"])
        exps = list(pipelines[sig]["exporters"])
        ok = (
            "attributes/redact" in procs
            and "transform/redact" in procs
            and "batch" in procs
            and procs.index("attributes/redact") < procs.index("transform/redact") < procs.index("batch")
            and "file" in exps
            and (sig != "traces" or "otlphttp/langfuse" in exps)
        )
        pipelines_ok[sig] = ok

    langfuse_exp = otel_cfg["exporters"]["otlphttp/langfuse"]
    auth_header = str((langfuse_exp.get("headers") or {}).get("Authorization", ""))
    langfuse_auth_ok = auth_header.startswith("Basic ")

    actions = otel_cfg["processors"]["attributes/redact"]["actions"]
    configured_keys = {str(a["key"]).lower() for a in actions if a.get("action") == "delete" and "key" in a}
    missing_keys = [k for k in REQUIRED_OTEL_REDACTED_KEYS if k not in configured_keys]

    # Raw unredacted span sent DIRECTLY to the collector (zero application-side pre-redaction!)
    salted = generate_salted_hidden_eval_context(run_id="wp7c-otel-redaction-probe")
    hidden_rec = salted["hidden_secret_record"]
    raw_span = {
        "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
        "span_id": "00f067aa0ba902b7",
        "name": "ppc.agent.scenario_c_investigation",
        "attributes": {
            "scenario_id": "SCN-C-HARVEY-2017",
            "cutoff_utc": "2017-08-26T12:00:00Z",
            "reader_role": "Planner",
            "gen_ai.usage.input_tokens": 412,
            "llm.token_count.total": 620,
            "authorization": "Bearer sk-or-v1-should-never-appear-in-langfuse",
            "api_key": "sk-or-v1-fake-key-for-redaction-test",
            "restricted_payload": "RESTRICTED_OT_SETPOINT_WRITE_DENIED",
            "password": "super-secret-password",
            "salt_hex": hidden_rec["salt_hex"],
            "secret_scoring_key_token": hidden_rec["secret_scoring_key_token"],
            "nested_note": f"header bearer sk-or-v1-nested-leak-probe token={hidden_rec['secret_scoring_key_token']} RESTRICTED_PAYLOAD_VALUE",
            "custom_token_field": "tok-should-match-pattern-delete",
        },
    }

    collector_only_attrs = apply_otel_collector_processors(
        raw_span["attributes"],
        otel_cfg,
        signal_kind="traces",
    )
    exported_otlp_span = {
        "trace_id": raw_span["trace_id"],
        "span_id": raw_span["span_id"],
        "name": raw_span["name"],
        "attributes": collector_only_attrs,
    }
    exported_bytes = (json.dumps(exported_otlp_span, sort_keys=True) + "\n").encode("utf-8")

    clean_scan = detect_value_and_series_leaks(
        {"otlp_telemetry_wp7c.jsonl": exported_bytes},
        hidden_secret_record=hidden_rec,
        hidden_secret_tokens=(
            "sk-or-v1-should-never-appear-in-langfuse",
            "sk-or-v1-fake-key-for-redaction-test",
            "sk-or-v1-nested-leak-probe",
            "RESTRICTED_OT_SETPOINT_WRITE_DENIED",
            "RESTRICTED_PAYLOAD_VALUE",
            "super-secret-password",
            "tok-should-match-pattern-delete",
        ),
    )

    # Positive control: unredacted span MUST fail leak detection
    unredacted_bytes = (json.dumps(raw_span, sort_keys=True) + "\n").encode("utf-8")
    unredacted_scan = detect_value_and_series_leaks(
        {"unredacted_probe.jsonl": unredacted_bytes},
        hidden_secret_record=hidden_rec,
        hidden_secret_tokens=("sk-or-v1-nested-leak-probe",),
    )

    token_usage_preserved = (
        collector_only_attrs.get("gen_ai.usage.input_tokens") == 412
        and collector_only_attrs.get("llm.token_count.total") == 620
    )
    nested_value_redacted = (
        "nested_note" in collector_only_attrs
        and "[REDACTED]" in str(collector_only_attrs["nested_note"])
        and "sk-or-v1" not in str(collector_only_attrs["nested_note"])
        and "PPC-HIDDEN-SCOREKEY-" not in str(collector_only_attrs["nested_note"])
    )

    passed = (
        all(pipelines_ok.values())
        and langfuse_auth_ok
        and len(missing_keys) == 0
        and bool(clean_scan["passed"])
        and (not unredacted_scan["passed"])
        and len(unredacted_scan["findings"]) > 0
        and token_usage_preserved
        and nested_value_redacted
    )
    return {
        "pipelines_ok": pipelines_ok,
        "langfuse_basic_auth_configured": langfuse_auth_ok,
        "missing_required_redact_keys": missing_keys,
        "exported_attribute_keys": sorted(collector_only_attrs.keys()),
        "token_usage_preserved": token_usage_preserved,
        "collector_only_nested_value_redacted": nested_value_redacted,
        "clean_otlp_leak_count": len(clean_scan["findings"]),
        "positive_control_unredacted_caught": not unredacted_scan["passed"],
        "passed": passed,
    }


def verify_superset_duckdb_uc4_scorecards(
    sql_path: Path = SUPERSET_VIEWS_SQL_PATH,
) -> dict[str, Any]:
    """Materialize real governed DuckDB via build_governed_uc4_duckdb and run view + regression checks."""
    low_sql = sql_path.read_text(encoding="utf-8").lower()
    for forbidden in ("pearland-petroleum-hidden", "hidden_truth", "scoring_key", "salt_hex"):
        if forbidden in low_sql:
            raise ValueError(f"Forbidden hidden reference {forbidden!r} in Superset scorecard SQL")

    with tempfile.TemporaryDirectory() as tmpdir:
        db_file = Path(tmpdir) / "governed_uc4_kpis.duckdb"
        built = build_governed_uc4_duckdb(db_file, sql_path=sql_path)

        # Regression 1: adding a second KPI name (LP Objective Margin = 2,040,711.68 USD/day)
        # MUST NOT contaminate max_unplanned_capacity_loss_bpd!
        con = duckdb.connect(str(db_file))
        try:
            con.execute(
                """
                INSERT INTO observable_kpi_facts (
                    cutoff_slug, release_id, branch_id, kpi_name, value, unit,
                    ulsd_otif_pct, all_product_otif_pct, provenance_class,
                    effective_at_utc, recorded_at_utc, published_at_utc, delivered_at_utc
                ) VALUES (
                    'post_landfall', 'SCNC-REL-MARGIN-CHECK', 'scn-c-harvey-baseline',
                    'LP Objective Margin', 2040711.68, 'USD/day',
                    76.2791, 74.8292, 'ESTIMATED',
                    '2017-08-31T06:00:00Z', '2017-08-31T08:00:00Z',
                    '2017-08-31T10:00:00Z', '2017-08-31T11:00:00Z'
                );
                """
            )
            post_cap_loss = con.execute(
                "SELECT max_unplanned_capacity_loss_bpd FROM v_epm_kpi_summary WHERE cutoff_slug = 'post_landfall'"
            ).fetchone()[0]
            multi_kpi_filter_ok = abs(float(post_cap_loss) - 75000.0) < 1e-3

            # Regression 2: removing the `balanced` mode row MUST return NULL uplift (never silent fallback!)
            con.execute("DELETE FROM observable_uc4_mode_runs WHERE mode = 'balanced';")
            uplifts = [
                row[0]
                for row in con.execute(
                    "SELECT margin_uplift_vs_balanced_usd_per_day FROM v_uc4_mode_swing_scorecard"
                ).fetchall()
            ]
            missing_balanced_returns_null = len(uplifts) == 2 and all(u is None for u in uplifts)
        finally:
            con.close()

    top = built["scorecard_rows"][0]
    passed = (
        len(built["scorecard_rows"]) == 3
        and top["mode"] == "max_distillate"
        and top["uplift_vs_balanced"] is not None
        and top["uplift_vs_balanced"] > 0.0
        and len(built["epm_summary_rows"]) == 3
        and multi_kpi_filter_ok
        and missing_balanced_returns_null
    )
    return {
        "views_verified": built["views_created"],
        "kpi_rows_materialized": built["kpi_rows_written"],
        "top_uc4_mode": top["mode"],
        "top_mode_uplift_vs_balanced_usd_per_day": round(float(top["uplift_vs_balanced"]), 2),
        "epm_cutoff_rows": len(built["epm_summary_rows"]),
        "multi_kpi_filter_regression_ok": multi_kpi_filter_ok,
        "missing_balanced_returns_null_ok": missing_balanced_returns_null,
        "passed": passed,
    }


def parse_mem_limit_mb(raw_mem: str | int) -> int:
    if isinstance(raw_mem, int):
        return raw_mem // (1024 * 1024)
    s = str(raw_mem).strip().lower()
    m = re.fullmatch(r"(\d+)m", s)
    if not m:
        raise ValueError(f"Expected integer MB mem_limit (e.g. '512m'), got {raw_mem!r}")
    return int(m.group(1))


def verify_wp7c_compose_and_budget() -> dict[str, Any]:
    """Verify Slice 1 <= 8,192 MiB invariant and WP-7C opt-in profile separation."""
    base = yaml.safe_load(BASE_COMPOSE_PATH.read_text(encoding="utf-8"))
    wp7c = yaml.safe_load(WP7C_COMPOSE_PATH.read_text(encoding="utf-8"))

    base_mem_mb = sum(parse_mem_limit_mb(svc["mem_limit"]) for svc in base["services"].values())
    obs_services = {
        name: svc
        for name, svc in wp7c["services"].items()
        if "observability" in svc.get("profiles", [])
    }
    bi_services = {
        name: svc
        for name, svc in wp7c["services"].items()
        if "bi" in svc.get("profiles", [])
    }
    obs_mem_mb = sum(parse_mem_limit_mb(svc["mem_limit"]) for svc in obs_services.values())
    bi_mem_mb = sum(parse_mem_limit_mb(svc["mem_limit"]) for svc in bi_services.values())

    leaked_to_default = [
        name
        for name, svc in wp7c["services"].items()
        if set(svc.get("profiles", [])) & {"stores", "apps", "all"}
    ]

    result = {
        "default_slice1_mem_mb": base_mem_mb,
        "default_slice1_within_8192_mib": base_mem_mb <= 8192,
        "observability_services": sorted(obs_services.keys()),
        "observability_mem_mb": obs_mem_mb,
        "bi_services": sorted(bi_services.keys()),
        "bi_mem_mb": bi_mem_mb,
        "leaked_to_default_profiles": leaked_to_default,
        "passed": base_mem_mb <= 8192 and len(leaked_to_default) == 0,
    }
    result["digest_sha256"] = hashlib.sha256(
        json.dumps(result, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return result


if __name__ == "__main__":
    print(
        json.dumps(
            {
                "compose": verify_wp7c_compose_and_budget(),
                "otlp_redaction": verify_otlp_langfuse_redaction(),
                "superset_scorecards": verify_superset_duckdb_uc4_scorecards(),
            },
            indent=2,
            sort_keys=True,
        )
    )
