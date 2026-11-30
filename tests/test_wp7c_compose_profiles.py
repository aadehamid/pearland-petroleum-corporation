"""Verification tests for PR-7.4: WP-7C opt-in local Compose profiles, OTLP-to-Langfuse redaction, and Superset UC-4 views."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import unittest

import yaml

from evaluations.wp7c_observability_bi_verify import (
    WP7C_COMPOSE_PATH,
    WP7C_OTEL_CONFIG_PATH,
    verify_otlp_langfuse_redaction,
    verify_superset_duckdb_uc4_scorecards,
    verify_wp7c_compose_and_budget,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
INFRA_DIR = REPO_ROOT / "infra"

EXPECTED_OBS_SERVICES = {
    "clickhouse",
    "grafana",
    "langfuse-init",
    "langfuse-minio",
    "langfuse-minio-init",
    "langfuse-minio-ready",
    "langfuse-redis",
    "langfuse-web",
    "langfuse-worker",
    "otel-collector-wp7c",
}


class TestWP7CComposeProfiles(unittest.TestCase):
    def test_slice1_budget_and_optin_profile_separation(self) -> None:
        summary = verify_wp7c_compose_and_budget()
        self.assertTrue(summary["passed"])
        self.assertLessEqual(summary["default_slice1_mem_mb"], 8192)
        self.assertEqual(summary["default_slice1_mem_mb"], 7936)
        self.assertEqual(summary["leaked_to_default_profiles"], [])
        self.assertEqual(set(summary["observability_services"]), EXPECTED_OBS_SERVICES)
        self.assertEqual(summary["bi_services"], ["superset"])

    def test_wp7c_compose_portability_langfuse_settings_and_loopback_ports(self) -> None:
        wp7c = yaml.safe_load(WP7C_COMPOSE_PATH.read_text(encoding="utf-8"))
        services = wp7c["services"]
        for svc_name, svc in services.items():
            self.assertNotIn("platform", svc, f"Hardcoded platform on {svc_name}")
            for vol in svc.get("volumes", []):
                if isinstance(vol, str) and ":" in vol:
                    src = vol.split(":", 1)[0]
                    self.assertFalse(
                        src.startswith("/") or src.startswith("~") or (len(src) >= 2 and src[1] == ":"),
                        f"Absolute host bind path {src!r} on {svc_name}",
                    )
            for mapping in svc.get("ports", []):
                m = re.fullmatch(r"127\.0\.0\.1:\$\{(PPC_[A-Z0-9_]+_PORT):-(\d+)\}:(\d+)", str(mapping))
                self.assertIsNotNone(m, f"Expected loopback overrideable port mapping on {svc_name}, got {mapping!r}")
            self.assertRegex(str(svc["mem_limit"]).lower(), r"^\d+m$")

        # Verify Langfuse v3 single-node ClickHouse, isolated Postgres DB, and S3/MinIO blob storage settings
        for lf_svc in ("langfuse-web", "langfuse-worker"):
            env = services[lf_svc]["environment"]
            self.assertEqual(env["CLICKHOUSE_CLUSTER_ENABLED"], "false")
            self.assertIn("PPC_LANGFUSE_PG_DB:-langfuse", env["DATABASE_URL"])
            self.assertIn("LANGFUSE_S3_EVENT_UPLOAD_BUCKET", env)
            self.assertEqual(env["LANGFUSE_S3_EVENT_UPLOAD_FORCE_PATH_STYLE"], "true")

        # Verify Grafana datasource uses dedicated read-only role (NOT ppc_dev owner) and panels carry SQL targets
        ds = yaml.safe_load((INFRA_DIR / "grafana/provisioning/datasources/ppc-timescale.yaml").read_text(encoding="utf-8"))
        self.assertEqual(ds["datasources"][0]["uid"], "ppc-timescaledb-ro")
        self.assertEqual(ds["datasources"][0]["user"], "${PPC_GRAFANA_PG_USER}")
        ot_tags = yaml.safe_load((REPO_ROOT / "fixtures/golden/refinery_a_ot_tags.yaml").read_text(encoding="utf-8"))
        valid_tag_ids = {str(t["tag_id"]) for t in ot_tags["tags"]}
        dash = json.loads((INFRA_DIR / "grafana/dashboards/ppc-refinery-a-ops.json").read_text(encoding="utf-8"))
        self.assertEqual(dash["uid"], "ppc-refinery-a-ops")
        self.assertEqual(dash.get("timezone"), "utc")
        self.assertEqual(
            dash.get("time"),
            {"from": "2017-08-24T00:00:00Z", "to": "2017-08-29T00:00:00Z"},
        )
        queried_tags: set[str] = set()
        for panel in dash["panels"]:
            self.assertTrue(panel.get("targets"), f"Grafana panel {panel['id']} missing SQL query targets")
            for target in panel["targets"]:
                queried_tags.update(re.findall(r"'(REFA\.[A-Z0-9_.]+\.PV)'", str(target.get("rawSql", ""))))
        self.assertEqual(
            queried_tags,
            {"REFA.HCU.K201.SI_4110.PV", "REFA.TK301.LI_301.PV"},
            f"Expected Grafana dashboard to query canonical HCU and TK-301 tags, got {sorted(queried_tags)}",
        )
        self.assertTrue(
            queried_tags.issubset(valid_tag_ids),
            f"Grafana queries unknown OT tags: {sorted(queried_tags - valid_tag_ids)}",
        )

        # Verify MinIO runs Chainguard native entrypoint with uid 65532 init + HTTP live probe (no sh/mc on distroless)
        self.assertNotIn("entrypoint", services["langfuse-minio"])
        self.assertNotIn("healthcheck", services["langfuse-minio"])
        self.assertEqual(
            services["langfuse-minio"]["depends_on"]["langfuse-minio-init"]["condition"],
            "service_completed_successfully",
        )
        for lf_svc in ("langfuse-web", "langfuse-worker"):
            self.assertEqual(
                services[lf_svc]["depends_on"]["langfuse-minio-ready"]["condition"],
                "service_completed_successfully",
            )

        # Verify Superset Dockerfile installs DuckDB driver, pre-materializes governed DB, registers URI,
        # and runs single-worker threaded gunicorn against explicit persistent SQLite metadata store
        sf = (INFRA_DIR / "superset/Dockerfile.superset").read_text(encoding="utf-8")
        self.assertIn("duckdb-engine", sf)
        self.assertIn("lakehouse.build_governed_uc4_duckdb", sf)
        boot = (INFRA_DIR / "superset/bootstrap-superset.sh").read_text(encoding="utf-8")
        self.assertIn("superset db upgrade", boot)
        self.assertIn("superset init", boot)
        self.assertIn("superset set_database_uri", boot)
        self.assertIn("?access_mode=read_only", boot)
        self.assertIn("--workers 1", boot)
        self.assertNotIn("--workers 2", boot)
        scfg = (INFRA_DIR / "superset/superset_config.py").read_text(encoding="utf-8")
        self.assertIn("SQLALCHEMY_DATABASE_URI", scfg)
        self.assertIn("check_same_thread=false", scfg)

        # Verify OTel collector YAML flattens & allowlists EVERY signal block
        otel_cfg = yaml.safe_load(WP7C_OTEL_CONFIG_PATH.read_text(encoding="utf-8"))
        tr = otel_cfg["processors"]["transform/redact"]
        for stmt_group in ("trace_statements", "metric_statements", "log_statements"):
            for block in tr[stmt_group]:
                stmts = block["statements"]
                self.assertEqual(stmts[0], "flatten(attributes)", f"Missing leading flatten(attributes) in {stmt_group}/{block['context']}")
                self.assertTrue(
                    any(s.startswith("keep_keys(attributes,") for s in stmts),
                    f"Missing keep_keys allowlist in {stmt_group}/{block['context']}",
                )

        # Verify OTel collector runs as root (writable spool) and Langfuse/Grafana wait for langfuse-init
        self.assertEqual(services["otel-collector-wp7c"]["user"], "0:0")
        for svc_name in ("langfuse-web", "langfuse-worker", "grafana"):
            self.assertEqual(
                services[svc_name]["depends_on"]["langfuse-init"]["condition"],
                "service_completed_successfully",
            )

        # Verify OTel collector YAML scrubs resource, span, spanevent, datapoint, and log body contexts
        otel_cfg = yaml.safe_load(WP7C_OTEL_CONFIG_PATH.read_text(encoding="utf-8"))
        tr = otel_cfg["processors"]["transform/redact"]
        self.assertEqual([b["context"] for b in tr["trace_statements"]], ["resource", "span", "spanevent"])
        self.assertEqual([b["context"] for b in tr["metric_statements"]], ["resource", "datapoint"])
        self.assertEqual([b["context"] for b in tr["log_statements"]], ["resource", "log"])

    def test_docker_compose_renders_overlay_profiles_without_polluting_default_all(self) -> None:
        if not shutil.which("docker"):
            self.skipTest("docker CLI not installed")
        probe = subprocess.run(["docker", "compose", "version"], cwd=INFRA_DIR, capture_output=True, text=True)
        if probe.returncode != 0:
            self.skipTest("docker compose plugin not available")

        all_proc = subprocess.run(
            [
                "docker", "compose",
                "-f", "docker-compose.yml",
                "-f", "docker-compose.wp7c.yml",
                "--env-file", os.devnull,
                "--profile", "all",
                "config",
            ],
            cwd=INFRA_DIR,
            capture_output=True,
            text=True,
            check=True,
        )
        all_cfg = yaml.safe_load(all_proc.stdout)
        self.assertEqual(
            set(all_cfg["services"].keys()),
            {"postgres", "mysql", "neo4j", "nats", "mosquitto", "otel-collector", "workspace"},
        )
        total_bytes = sum(int(s["mem_limit"]) for s in all_cfg["services"].values())
        self.assertLessEqual(total_bytes, 8192 * 1024 * 1024)

        obs_proc = subprocess.run(
            [
                "docker", "compose",
                "-f", "docker-compose.yml",
                "-f", "docker-compose.wp7c.yml",
                "--env-file", os.devnull,
                "--profile", "observability",
                "config",
            ],
            cwd=INFRA_DIR,
            capture_output=True,
            text=True,
            check=True,
        )
        obs_cfg = yaml.safe_load(obs_proc.stdout)
        self.assertEqual(set(obs_cfg["services"].keys()), EXPECTED_OBS_SERVICES)
        # Verify $$VAR escaping survived Compose rendering (no empty "" substitution in init commands)
        init_cmd = "\n".join(obs_cfg["services"]["langfuse-init"]["command"])
        self.assertIn("$PPC_LANGFUSE_PG_DB", init_cmd)
        self.assertIn("$PPC_GRAFANA_PG_USER", init_cmd)
        self.assertIn("GRANT SELECT ON ALL TABLES IN SCHEMA historian", init_cmd)
        self.assertIn("REFA.TK301.LI_301.PV", init_cmd)
        self.assertIn("REFA.HCU.K201.SI_4110.PV", init_cmd)
        minio_init_cmd = "\n".join(obs_cfg["services"]["langfuse-minio-init"]["command"])
        self.assertIn("$PPC_LANGFUSE_S3_BUCKET", minio_init_cmd)
        self.assertIn("65532:65532", minio_init_cmd)
        minio_ready_cmd = "\n".join(obs_cfg["services"]["langfuse-minio-ready"]["command"])
        self.assertIn("/minio/health/live", minio_ready_cmd)
        for svc_name, svc_cfg in obs_cfg["services"].items():
            for port_entry in svc_cfg.get("ports", []):
                self.assertEqual(port_entry["host_ip"], "127.0.0.1", f"Non-loopback port on {svc_name}")

        bi_proc = subprocess.run(
            [
                "docker", "compose",
                "-f", "docker-compose.yml",
                "-f", "docker-compose.wp7c.yml",
                "--env-file", os.devnull,
                "--profile", "bi",
                "config",
            ],
            cwd=INFRA_DIR,
            capture_output=True,
            text=True,
            check=True,
        )
        bi_cfg = yaml.safe_load(bi_proc.stdout)
        self.assertEqual(set(bi_cfg["services"].keys()), {"superset"})
        self.assertEqual(bi_cfg["services"]["superset"]["ports"][0]["host_ip"], "127.0.0.1")

    def test_collector_only_otlp_langfuse_redaction_preserves_usage_tokens(self) -> None:
        res = verify_otlp_langfuse_redaction(WP7C_OTEL_CONFIG_PATH)
        self.assertTrue(res["passed"])
        self.assertEqual(res["pipelines_ok"], {"traces": True, "metrics": True, "logs": True})
        self.assertTrue(res["langfuse_basic_auth_configured"])
        self.assertEqual(res["missing_required_redact_keys"], [])
        self.assertTrue(res["token_usage_preserved"])
        self.assertTrue(res["collector_only_nested_value_redacted"])
        self.assertEqual(res["clean_otlp_leak_count"], 0)
        self.assertTrue(res["positive_control_unredacted_caught"])

    def test_superset_governed_duckdb_uc4_scorecards_and_sql_regressions(self) -> None:
        res = verify_superset_duckdb_uc4_scorecards()
        self.assertTrue(res["passed"])
        self.assertEqual(res["top_uc4_mode"], "max_distillate")
        self.assertGreater(res["top_mode_uplift_vs_balanced_usd_per_day"], 0.0)
        self.assertEqual(res["epm_cutoff_rows"], 3)
        self.assertTrue(res["multi_kpi_filter_regression_ok"])
        self.assertTrue(res["missing_balanced_returns_null_ok"])


if __name__ == "__main__":
    unittest.main()
