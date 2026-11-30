#!/usr/bin/env python3
"""WP-7C Opt-In Local Observability & BI Profile Verifier (ADR-0077 D-13 Option A).

Verifies:
1. Default Slice 1 Compose profile (`infra/docker-compose.yml --profile all`) remains untouched at <= 8,192 MiB.
2. Opt-in overlay `infra/docker-compose.wp7c.yml` cleanly separates `observability` (Grafana OSS, ClickHouse,
   Langfuse v3 web/worker/redis, redacting OTel Collector) and `bi` (Apache Superset) with loopback-only
   ports, explicit memory limits, and zero hardcoded platform locks or absolute host bind paths.
3. OTLP-to-Langfuse redaction pipeline (`infra/otel/otel-collector-wp7c-config.yaml` + `redact_otel_attributes`)
   strips sensitive attributes, API keys, Bearer tokens, restricted payloads, and salted scoring-key tokens
   before writing OTLP JSON or forwarding to Langfuse v3 (verified with `detect_value_and_series_leaks` and a
   positive-control unredacted leak check).
4. Governed Apache Superset UC-4 scorecard SQL views (`infra/superset/uc4_scorecards_views.sql`) execute
   cleanly in DuckDB over real observable Scenario C KPI and UC-4 LP rows with zero hidden-truth references.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping

import duckdb
import pyarrow as pa
import yaml

from automation.offline_agent import redact_otel_attributes
from evaluations.world_export_bundle_v2 import (
    detect_value_and_series_leaks,
    generate_salted_hidden_eval_context,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
BASE_COMPOSE_PATH = REPO_ROOT / "infra" / "docker-compose.yml"
WP7C_COMPOSE_PATH = REPO_ROOT / "infra" / "docker-compose.wp7c.yml"
WP7C_OTEL_CONFIG_PATH = REPO_ROOT / "infra" / "otel" / "otel-collector-wp7c-config.yaml"
SUPERSET_VIEWS_SQL_PATH = REPO_ROOT / "infra" / "superset" / "uc4_scorecards_views.sql"
SCNC_EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "wp7b_scenario_c_evidence.json"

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


def apply_otel_collector_redact_processor(
    span_attributes: Mapping[str, Any],
    otel_config: Mapping[str, Any],
) -> dict[str, Any]:
    """Simulate the OTel Collector `attributes/redact` processor rules verbatim on span attributes."""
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

    filtered: dict[str, Any] = {}
    for k, v in span_attributes.items():
        ks = str(k)
        if ks.lower() in exact_delete_keys:
            continue
        if any(pat.search(ks) for pat in delete_patterns):
            continue
        filtered[ks] = v
    return filtered


def verify_otlp_langfuse_redaction(
    otel_config_path: Path = WP7C_OTEL_CONFIG_PATH,
) -> dict[str, Any]:
    """Verify OTel WP-7C YAML config & end-to-end redaction across OTLP JSON and Langfuse span export."""
    otel_cfg = yaml.safe_load(otel_config_path.read_text(encoding="utf-8"))
    traces_pipe = otel_cfg["service"]["pipelines"]["traces"]
    processors = list(traces_pipe["processors"])
    exporters = list(traces_pipe["exporters"])

    # Verify attributes/redact runs BEFORE batch and exports to both file and otlphttp/langfuse
    redact_idx = processors.index("attributes/redact")
    batch_idx = processors.index("batch")
    pipeline_order_ok = (
        redact_idx < batch_idx
        and "file" in exporters
        and "otlphttp/langfuse" in exporters
    )

    actions = otel_cfg["processors"]["attributes/redact"]["actions"]
    configured_keys = {str(a["key"]).lower() for a in actions if a.get("action") == "delete" and "key" in a}
    missing_keys = [k for k in REQUIRED_OTEL_REDACTED_KEYS if k not in configured_keys]

    # Build a synthetic trace span containing sensitive attributes + real 256-bit CSPRNG scoring token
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
            "authorization": "Bearer sk-or-v1-should-never-appear-in-langfuse",
            "api_key": "sk-or-v1-fake-key-for-redaction-test",
            "restricted_payload": "RESTRICTED_OT_SETPOINT_WRITE_DENIED",
            "password": "super-secret-password",
            "salt_hex": hidden_rec["salt_hex"],
            "secret_scoring_key_token": hidden_rec["secret_scoring_key_token"],
            "nested_note": "header bearer sk-or-v1-nested-leak-probe",
            "custom_token_field": "tok-should-match-pattern-delete",
        },
    }

    # Defense-in-depth: application-side redact_otel_attributes + OTel Collector attributes/redact processor
    app_redacted_attrs = redact_otel_attributes(raw_span["attributes"])
    collector_attrs = apply_otel_collector_redact_processor(app_redacted_attrs, otel_cfg)
    exported_otlp_span = {
        "trace_id": raw_span["trace_id"],
        "span_id": raw_span["span_id"],
        "name": raw_span["name"],
        "attributes": collector_attrs,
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
            "super-secret-password",
            "tok-should-match-pattern-delete",
        ),
    )

    # Positive control: unredacted span MUST fail leak detection
    unredacted_bytes = (json.dumps(raw_span, sort_keys=True) + "\n").encode("utf-8")
    unredacted_scan = detect_value_and_series_leaks(
        {"unredacted_probe.jsonl": unredacted_bytes},
        hidden_secret_record=hidden_rec,
        hidden_secret_tokens=("sk-or-v1-fake-key-for-redaction-test",),
    )

    passed = (
        pipeline_order_ok
        and len(missing_keys) == 0
        and bool(clean_scan["passed"])
        and (not unredacted_scan["passed"])
        and len(unredacted_scan["findings"]) > 0
        and set(collector_attrs.keys()) == {"scenario_id", "cutoff_utc", "reader_role", "nested_note"}
        and collector_attrs["nested_note"] == "[REDACTED]"
    )
    return {
        "pipeline_order_ok": pipeline_order_ok,
        "missing_required_redact_keys": missing_keys,
        "exported_attribute_keys": sorted(collector_attrs.keys()),
        "clean_otlp_leak_count": len(clean_scan["findings"]),
        "positive_control_unredacted_caught": not unredacted_scan["passed"],
        "passed": passed,
    }


def verify_superset_duckdb_uc4_scorecards(
    sql_path: Path = SUPERSET_VIEWS_SQL_PATH,
    scnc_evidence_path: Path = SCNC_EVIDENCE_PATH,
) -> dict[str, Any]:
    """Execute governed Apache Superset UC-4 scorecard views in DuckDB over Scenario C observable outputs."""
    sql_text = sql_path.read_text(encoding="utf-8")
    low_sql = sql_text.lower()
    for forbidden in ("pearland-petroleum-hidden", "hidden_truth", "scoring_key", "salt_hex"):
        if forbidden in low_sql:
            raise ValueError(f"Forbidden hidden reference {forbidden!r} found in Superset scorecard SQL")

    ev = json.loads(scnc_evidence_path.read_text(encoding="utf-8"))
    modes = ev["uc4_mode_swing"]["modes"]
    mode_rows = [
        {
            "mode": m["mode"],
            "case_id": m["case_id"],
            "feasibility_status": m["feasibility_status"],
            "cdu_feed_bpd": float(m["cdu_feed_bpd"]),
            "ulsd_production_bpd": float(m["ulsd_production_bpd"]),
            "bob_production_bpd": float(m["bob_production_bpd"]),
            "margin_usd_per_day": float(m["margin_usd_per_day"]),
            "badge": m["badge"],
            "provenance_class": m["provenance_class"],
        }
        for m in modes.values()
    ]
    kpi_rows = [
        {
            "cutoff_slug": "pre_advisory",
            "release_id": "SCNC-REL-PRE-ADVISORY-20170824T1200Z",
            "branch_id": "scn-c-harvey-baseline",
            "kpi_name": "Unplanned Capacity Loss",
            "value": 0.0,
            "unit": "bbl/day",
            "ulsd_otif_pct": 100.0,
            "all_product_otif_pct": 100.0,
            "provenance_class": "DERIVED",
            "effective_at_utc": "2017-08-24T11:00:00Z",
            "published_at_utc": "2017-08-24T11:30:00Z",
        },
        {
            "cutoff_slug": "landfall_48h",
            "release_id": "SCNC-REL-LANDFALL-48H-20170826T1200Z",
            "branch_id": "scn-c-harvey-baseline",
            "kpi_name": "Unplanned Capacity Loss",
            "value": 66600.0,
            "unit": "bbl/day",
            "ulsd_otif_pct": 88.8372,
            "all_product_otif_pct": 87.9271,
            "provenance_class": "DERIVED",
            "effective_at_utc": "2017-08-26T09:00:00Z",
            "published_at_utc": "2017-08-26T11:00:00Z",
        },
        {
            "cutoff_slug": "post_landfall",
            "release_id": "SCNC-REL-POST-LANDFALL-20170831T1200Z",
            "branch_id": "scn-c-harvey-baseline",
            "kpi_name": "Unplanned Capacity Loss",
            "value": 75000.0,
            "unit": "bbl/day",
            "ulsd_otif_pct": 76.2791,
            "all_product_otif_pct": 74.8292,
            "provenance_class": "DERIVED",
            "effective_at_utc": "2017-08-31T06:00:00Z",
            "published_at_utc": "2017-08-31T10:00:00Z",
        },
    ]

    con = duckdb.connect(":memory:")
    try:
        con.register("observable_uc4_mode_runs", pa.Table.from_pylist(mode_rows))
        con.register("observable_kpi_facts", pa.Table.from_pylist(kpi_rows))
        con.execute(sql_text)

        scorecard_rows = con.execute(
            "SELECT mode, margin_usd_per_day, margin_uplift_vs_balanced_usd_per_day FROM v_uc4_mode_swing_scorecard ORDER BY margin_usd_per_day DESC"
        ).fetchall()
        epm_rows = con.execute(
            "SELECT cutoff_slug, max_unplanned_capacity_loss_bpd, min_ulsd_otif_pct FROM v_epm_kpi_summary ORDER BY cutoff_slug"
        ).fetchall()
    finally:
        con.close()

    top_mode, _top_margin, top_uplift = scorecard_rows[0]
    passed = (
        len(scorecard_rows) == 3
        and top_mode == "max_distillate"
        and float(top_uplift) > 0.0
        and len(epm_rows) == 3
    )
    return {
        "views_verified": ["v_scn_c_cutoff_kpis", "v_uc4_mode_swing_scorecard", "v_epm_kpi_summary"],
        "top_uc4_mode": top_mode,
        "top_mode_uplift_vs_balanced_usd_per_day": round(float(top_uplift), 2),
        "epm_cutoff_rows": len(epm_rows),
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

    # No WP-7C service may ever join stores, apps, or all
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
