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
    BASE_COMPOSE_PATH,
    WP7C_COMPOSE_PATH,
    WP7C_OTEL_CONFIG_PATH,
    verify_otlp_langfuse_redaction,
    verify_superset_duckdb_uc4_scorecards,
    verify_wp7c_compose_and_budget,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
INFRA_DIR = REPO_ROOT / "infra"


class TestWP7CComposeProfiles(unittest.TestCase):
    def test_slice1_budget_and_optin_profile_separation(self) -> None:
        summary = verify_wp7c_compose_and_budget()
        self.assertTrue(summary["passed"])
        self.assertLessEqual(summary["default_slice1_mem_mb"], 8192)
        self.assertEqual(summary["default_slice1_mem_mb"], 7936)
        self.assertEqual(summary["leaked_to_default_profiles"], [])
        self.assertEqual(
            summary["observability_services"],
            ["clickhouse", "grafana", "langfuse-redis", "langfuse-web", "langfuse-worker", "otel-collector-wp7c"],
        )
        self.assertEqual(summary["bi_services"], ["superset"])

    def test_wp7c_compose_portability_and_loopback_ports(self) -> None:
        wp7c = yaml.safe_load(WP7C_COMPOSE_PATH.read_text(encoding="utf-8"))
        services = wp7c["services"]
        for svc_name, svc in services.items():
            # Cross-platform portability (ADR-0067): no platform locks or absolute host bind paths
            self.assertNotIn("platform", svc, f"Hardcoded platform on {svc_name}")
            for vol in svc.get("volumes", []):
                if isinstance(vol, str) and ":" in vol:
                    src = vol.split(":", 1)[0]
                    self.assertFalse(
                        src.startswith("/") or src.startswith("~") or (len(src) >= 2 and src[1] == ":"),
                        f"Absolute host bind path {src!r} on {svc_name}",
                    )
            # Loopback-only ports with PPC_*_PORT override
            for mapping in svc.get("ports", []):
                m = re.fullmatch(r"127\.0\.0\.1:\$\{(PPC_[A-Z0-9_]+_PORT):-(\d+)\}:(\d+)", str(mapping))
                self.assertIsNotNone(m, f"Expected loopback overrideable port mapping on {svc_name}, got {mapping!r}")
            # Explicit MB mem_limit
            self.assertRegex(str(svc["mem_limit"]).lower(), r"^\d+m$")

        # Verify Grafana provisioning & dashboard files exist and parse cleanly
        ds = yaml.safe_load((INFRA_DIR / "grafana/provisioning/datasources/ppc-timescale.yaml").read_text(encoding="utf-8"))
        self.assertEqual(ds["datasources"][0]["uid"], "ppc-timescaledb-ro")
        dash = json.loads((INFRA_DIR / "grafana/dashboards/ppc-refinery-a-ops.json").read_text(encoding="utf-8"))
        self.assertEqual(dash["uid"], "ppc-refinery-a-ops")

    def test_docker_compose_renders_overlay_profiles_without_polluting_default_all(self) -> None:
        if not shutil.which("docker"):
            self.skipTest("docker CLI not installed")
        probe = subprocess.run(["docker", "compose", "version"], cwd=INFRA_DIR, capture_output=True, text=True)
        if probe.returncode != 0:
            self.skipTest("docker compose plugin not available")

        # 1. Combined files with --profile all MUST still render ONLY the 7 Slice 1 services <= 8,192 MiB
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

        # 2. --profile observability renders Grafana + ClickHouse + Langfuse v3 + OTel WP-7C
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
        self.assertEqual(
            set(obs_cfg["services"].keys()),
            {"clickhouse", "grafana", "langfuse-redis", "langfuse-web", "langfuse-worker", "otel-collector-wp7c"},
        )
        for svc_name, svc_cfg in obs_cfg["services"].items():
            for port_entry in svc_cfg.get("ports", []):
                self.assertEqual(port_entry["host_ip"], "127.0.0.1", f"Non-loopback port on {svc_name}")

        # 3. --profile bi renders Apache Superset with loopback-only port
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

    def test_otlp_langfuse_trace_redaction_and_positive_control(self) -> None:
        res = verify_otlp_langfuse_redaction(WP7C_OTEL_CONFIG_PATH)
        self.assertTrue(res["passed"])
        self.assertTrue(res["pipeline_order_ok"])
        self.assertEqual(res["missing_required_redact_keys"], [])
        self.assertEqual(res["clean_otlp_leak_count"], 0)
        self.assertTrue(res["positive_control_unredacted_caught"])

    def test_superset_governed_duckdb_uc4_scorecards_execute_cleanly(self) -> None:
        res = verify_superset_duckdb_uc4_scorecards()
        self.assertTrue(res["passed"])
        self.assertEqual(res["top_uc4_mode"], "max_distillate")
        self.assertGreater(res["top_mode_uplift_vs_balanced_usd_per_day"], 0.0)
        self.assertEqual(res["epm_cutoff_rows"], 3)


if __name__ == "__main__":
    unittest.main()
