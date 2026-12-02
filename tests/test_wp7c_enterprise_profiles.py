"""Verification tests for ADR-0080: WP-7C opt-in local enterprise Compose profiles (OpenMetadata, Twenty CRM, ERPNext)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

from evaluations.wp7c_enterprise_apps_live_seed import (
    EVIDENCE_PATH,
    build_catalog_ot_tag_table_payload,
    build_crm_customer_payloads,
    build_erp_refinery_a_payloads,
    compute_evidence_digest,
    scan_for_hidden_leaks,
)
from evaluations.wp7c_enterprise_apps_verify import (
    EXPECTED_PROFILE_SERVICES,
    WP7C_ENTERPRISE_COMPOSE_PATH,
    verify_wp7c_enterprise_compose,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
INFRA_DIR = REPO_ROOT / "infra"


class TestWP7CEnterpriseProfiles(unittest.TestCase):
    def test_slice1_budget_profile_isolation_and_global_port_uniqueness(self) -> None:
        summary = verify_wp7c_enterprise_compose()
        self.assertTrue(summary["passed"], f"WP-7C enterprise verify failed: {summary}")
        self.assertEqual(summary["default_slice1_mem_mb"], 7936)
        self.assertLessEqual(summary["default_slice1_mem_mb"], 8192)
        self.assertEqual(summary["leaked_to_protected_profiles"], [])
        self.assertEqual(summary["service_name_collisions"], [])
        self.assertEqual(summary["volume_name_collisions"], [])
        self.assertEqual(summary["portability_violations"], [])
        self.assertEqual(summary["unpinned_images"], [])
        self.assertEqual(summary["port_collisions"], {})
        self.assertEqual(summary["forbidden_hidden_hits"], [])
        self.assertEqual(summary["profile_mem_steady_mb"], {"catalog": 3584, "crm": 1792, "erp": 3328})
        self.assertEqual(summary["profile_mem_peak_mb"], {"catalog": 4352, "crm": 1792, "erp": 4096})
        self.assertEqual(summary["evidence_errors"], [])
        self.assertFalse(summary["runtime_container_boot_verified"])
        self.assertFalse(summary["live_connector_ingestion_verified"])
        self.assertTrue(summary["recorded_local_boot_verified"])
        self.assertTrue(summary["recorded_live_api_seeding_verified"])
        self.assertEqual(len(summary["evidence_sha256"]), 64)
        self.assertEqual(
            summary["canonical_observable_source_counts"],
            {
                "catalog_frozen_ot_tags": 22,
                "crm_wholesale_customers": 12,
                "erp_unit_5a_present": True,
            },
        )

    def test_enterprise_service_wiring_and_security_defaults(self) -> None:
        ent = yaml.safe_load(WP7C_ENTERPRISE_COMPOSE_PATH.read_text(encoding="utf-8"))
        services = ent["services"]

        # OpenMetadata catalog profile uses OpenSearch + MySQL + one-shot migrate gate + wget healthcheck
        om_srv = services["openmetadata-server"]
        self.assertEqual(om_srv["environment"]["SEARCH_TYPE"], "opensearch")
        self.assertEqual(om_srv["environment"]["ELASTICSEARCH_HOST"], "openmetadata-opensearch")
        self.assertEqual(om_srv["environment"]["DB_HOST"], "openmetadata-mysql")
        self.assertEqual(
            om_srv["depends_on"]["openmetadata-migrate"]["condition"],
            "service_completed_successfully",
        )
        self.assertEqual(services["openmetadata-migrate"]["restart"], "no")
        om_hc = " ".join(om_srv["healthcheck"]["test"])
        self.assertIn("wget -qO-", om_hc)
        self.assertNotIn("curl", om_hc)

        # Twenty CRM profile leaves target DB uncreated in postgres so Twenty entrypoint runs migrations
        self.assertEqual(services["twenty-db"]["environment"]["POSTGRES_DB"], "postgres")
        tw_srv = services["twenty-server"]
        tw_wrk = services["twenty-worker"]
        self.assertEqual(tw_srv["environment"]["TELEMETRY_ENABLED"], "false")
        self.assertEqual(tw_wrk["environment"]["DISABLE_DB_MIGRATIONS"], "true")
        self.assertEqual(tw_wrk["environment"]["DISABLE_CRON_JOBS_REGISTRATION"], "true")
        self.assertIn("twenty-db:5432", tw_srv["environment"]["PG_DATABASE_URL"])
        self.assertEqual(tw_srv["environment"]["REDIS_URL"], "redis://twenty-redis:6379")
        self.assertEqual(tw_wrk["depends_on"]["twenty-server"]["condition"], "service_healthy")

        # ERPNext profile uses multi-arch v15.58.0 and gates app processes behind configurator -> create-site
        erp_cfg = services["erpnext-configurator"]
        erp_site = services["erpnext-create-site"]
        erp_fe = services["erpnext-frontend"]
        self.assertEqual(erp_fe["image"], "frappe/erpnext:v15.58.0")
        self.assertEqual(erp_cfg["restart"], "no")
        self.assertEqual(erp_site["restart"], "no")
        self.assertEqual(
            erp_site["depends_on"]["erpnext-configurator"]["condition"],
            "service_completed_successfully",
        )
        for svc_name in (
            "erpnext-backend",
            "erpnext-websocket",
            "erpnext-queue-short",
            "erpnext-queue-long",
            "erpnext-scheduler",
            "erpnext-frontend",
        ):
            self.assertEqual(
                services[svc_name]["depends_on"]["erpnext-create-site"]["condition"],
                "service_completed_successfully",
                f"{svc_name} must wait for erpnext-create-site",
            )
        self.assertEqual(services["erpnext-queue-short"]["command"], ["bench", "worker", "--queue", "short,default"])
        self.assertEqual(services["erpnext-queue-long"]["command"], ["bench", "worker", "--queue", "long,default,short"])
        self.assertEqual(services["erpnext-scheduler"]["command"], ["bench", "schedule"])
        self.assertEqual(erp_fe["command"], ["nginx-entrypoint.sh"])
        self.assertEqual(erp_fe["environment"]["BACKEND"], "erpnext-backend:8000")
        self.assertEqual(erp_fe["environment"]["SOCKETIO"], "erpnext-websocket:9000")
        hc_cmd = " ".join(erp_fe["healthcheck"]["test"])
        self.assertIn("/api/method/ping", hc_cmd)
        self.assertIn('"$$code" = "200"', hc_cmd)
        self.assertIn("grep -q pong", hc_cmd)
        self.assertNotIn("404", hc_cmd)

    def test_docker_compose_renders_all_three_files_without_cross_profile_leakage(self) -> None:
        if not shutil.which("docker"):
            self.skipTest("docker CLI not installed")
        probe = subprocess.run(["docker", "compose", "version"], cwd=INFRA_DIR, capture_output=True, text=True)
        if probe.returncode != 0:
            self.skipTest("docker compose plugin not available")

        def render_profile(profile: str) -> dict:
            proc = subprocess.run(
                [
                    "docker",
                    "compose",
                    "-f",
                    "docker-compose.yml",
                    "-f",
                    "docker-compose.wp7c.yml",
                    "-f",
                    "docker-compose.wp7c-enterprise.yml",
                    "--env-file",
                    os.devnull,
                    "--profile",
                    profile,
                    "config",
                ],
                cwd=INFRA_DIR,
                capture_output=True,
                text=True,
                check=True,
            )
            return yaml.safe_load(proc.stdout)

        # Default Slice 1 `all` stays completely untouched (7 services, <= 8,192 MiB)
        all_cfg = render_profile("all")
        self.assertEqual(
            set(all_cfg["services"].keys()),
            {"postgres", "mysql", "neo4j", "nats", "mosquitto", "otel-collector", "workspace"},
        )
        total_bytes = sum(int(s["mem_limit"]) for s in all_cfg["services"].values())
        self.assertLessEqual(total_bytes, 8192 * 1024 * 1024)

        # Each enterprise profile renders strictly its own services on 127.0.0.1
        for profile, expected in EXPECTED_PROFILE_SERVICES.items():
            cfg = render_profile(profile)
            self.assertEqual(set(cfg["services"].keys()), expected)
            for svc_name, svc_cfg in cfg["services"].items():
                for port_entry in svc_cfg.get("ports", []):
                    self.assertEqual(
                        port_entry["host_ip"],
                        "127.0.0.1",
                        f"Non-loopback host_ip on {profile}/{svc_name}: {port_entry}",
                    )
            if profile == "erp":
                # Verify $$VAR escaping survived Compose rendering (Compose emits $$VAR in YAML config)
                cmd_text = "\n".join(cfg["services"]["erpnext-configurator"]["command"])
                self.assertIn("$DB_HOST", cmd_text)
                self.assertIn("$DB_PORT", cmd_text)
                self.assertRegex(cmd_text, r"redis://\${1,2}REDIS_CACHE")
                self.assertRegex(cmd_text, r"redis://\${1,2}REDIS_QUEUE")
                site_cmd = "\n".join(cfg["services"]["erpnext-create-site"]["command"])
                self.assertIn("$FRAPPE_SITE_NAME", site_cmd)
                self.assertIn("$DB_ROOT_PASSWORD", site_cmd)
                self.assertIn("$ADMIN_PASSWORD", site_cmd)
                self.assertIn("--install-app=erpnext", site_cmd)

        # Existing WP-7C observability and bi profiles remain untouched across all three compose files
        bi_cfg = render_profile("bi")
        self.assertEqual(set(bi_cfg["services"].keys()), {"superset"})
        obs_cfg = render_profile("observability")
        self.assertEqual(
            set(obs_cfg["services"].keys()),
            {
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
            },
        )

    def test_observable_seeding_payloads_evidence_digest_and_negative_leak_controls(self) -> None:
        crm = build_crm_customer_payloads()
        erp = build_erp_refinery_a_payloads()
        cat = build_catalog_ot_tag_table_payload()

        self.assertEqual(len(crm), 12)
        self.assertTrue(all(str(c["name"]).startswith("CUST-") for c in crm))
        self.assertTrue(all("annualRecurringRevenue" not in c for c in crm))
        self.assertEqual(len(erp["items"]), 3)
        self.assertTrue(all(str(i["item_code"]).startswith("REFA-U5A-") for i in erp["items"]))
        self.assertEqual(len(erp["customers"]), 12)
        self.assertEqual(len(cat["table"]["columns"]), 22)
        self.assertEqual(scan_for_hidden_leaks([crm, erp, cat]), [])

        # Fail-closed negative controls: nested hidden-bucket canary in value or key must be caught
        self.assertNotEqual(
            scan_for_hidden_leaks({"nested": [{"note": "pearland-petroleum-hidden/canary"}]}), []
        )
        self.assertNotEqual(
            scan_for_hidden_leaks({"hidden_truth_key": "ok"}), []
        )

        # Evidence JSON SHA-256 tamper detection and incomplete-evidence fail-closed rejection
        ev = json.loads(EVIDENCE_PATH.read_text(encoding="utf-8"))
        self.assertEqual(ev["evidence_sha256"], compute_evidence_digest(ev))
        tampered = dict(ev, hidden_bucket_leaks=1)
        self.assertNotEqual(tampered["evidence_sha256"], compute_evidence_digest(tampered))

        with tempfile.TemporaryDirectory() as tmpdir:
            bad_ev = json.loads(json.dumps(ev))
            bad_ev["profiles"]["crm"]["read_back_sample_ids"] = []
            bad_ev["evidence_sha256"] = compute_evidence_digest(bad_ev)
            bad_path = Path(tmpdir) / "bad_evidence.json"
            bad_path.write_text(json.dumps(bad_ev), encoding="utf-8")
            bad_summary = verify_wp7c_enterprise_compose(evidence_path=bad_path)
            self.assertFalse(bad_summary["passed"])
            self.assertFalse(bad_summary["recorded_live_api_seeding_verified"])
            self.assertIn("incomplete recorded live API seeding evidence", bad_summary["evidence_errors"])

        # Direct script invocation (`python3 -B evaluations/wp7c_enterprise_apps_verify.py --json`)
        proc = subprocess.run(
            [sys.executable, "-B", str(REPO_ROOT / "evaluations" / "wp7c_enterprise_apps_verify.py"), "--json"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        cli_summary = json.loads(proc.stdout)
        self.assertTrue(cli_summary["passed"])
        self.assertFalse(cli_summary["runtime_container_boot_verified"])
        self.assertFalse(cli_summary["live_connector_ingestion_verified"])


if __name__ == "__main__":
    unittest.main()
