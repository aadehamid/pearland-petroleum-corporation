"""Tests for live 7-service Docker Compose DEV-R5-06 verification evidence (ADR-0074 D-06)."""
from __future__ import annotations

import hashlib
import json
import subprocess
import unittest

from evaluations.dev_r5_06_live_compose_runner import (
    DEFAULT_EVIDENCE_PATH,
    RAM_BUDGET_MIB,
    REPO_ROOT,
    _parse_mem_mib,
)


class TestDevR506LiveComposeEvidence(unittest.TestCase):
    def test_evidence_digest_runner_pin_all_5_cases_and_7_service_budget(self) -> None:
        raw_text = DEFAULT_EVIDENCE_PATH.read_text(encoding="utf-8")
        ev = json.loads(raw_text)

        # Canonical digest integrity
        ev_copy = {k: v for k, v in ev.items() if k != "evidence_digest_sha256"}
        canonical = json.dumps(ev_copy, sort_keys=True, separators=(",", ":")).encode("utf-8")
        self.assertEqual(ev["evidence_digest_sha256"], hashlib.sha256(canonical).hexdigest())

        # Cryptographic binding to the exact committed runner script bytes AND clean ancestor commit
        runner_file = REPO_ROOT / ev["runner_path"]
        self.assertEqual(ev["runner_sha256"], hashlib.sha256(runner_file.read_bytes()).hexdigest())
        self.assertEqual(len(ev["git_base_commit"]), 40)
        self.assertFalse(ev["git_tracked_dirty_at_run"])
        self.assertTrue((REPO_ROOT / ".git").exists(), "Git metadata required to verify git_base_commit ancestry")
        anc = subprocess.run(
            ["git", "merge-base", "--is-ancestor", ev["git_base_commit"], "HEAD"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            check=False,
        )
        self.assertEqual(
            anc.returncode,
            0,
            f"git_base_commit {ev['git_base_commit']} is not an ancestor of HEAD",
        )
        blob = subprocess.run(
            ["git", "show", f"{ev['git_base_commit']}:{ev['runner_path']}"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            check=True,
        )
        self.assertEqual(ev["runner_sha256"], hashlib.sha256(blob.stdout).hexdigest())

        self.assertTrue(ev["all_5_cases_passed"])
        self.assertEqual(ev["provenance_class"], "OBSERVED")
        self.assertEqual(ev["compose_file"], "infra/docker-compose.yml")

        # All 7 containers measured within 8,192 MiB RAM budget
        ram = ev["docker_resource_telemetry"]
        self.assertEqual(ram["container_count"], 7)
        self.assertTrue(ram["within_ram_budget"])
        self.assertLessEqual(ram["total_mem_used_mib"], RAM_BUDGET_MIB)
        expected_containers = {
            "ppc-slice1-postgres-1",
            "ppc-slice1-mysql-1",
            "ppc-slice1-neo4j-1",
            "ppc-slice1-nats-1",
            "ppc-slice1-mosquitto-1",
            "ppc-slice1-otel-collector-1",
            "ppc-slice1-workspace-1",
        }
        self.assertEqual(set(ram["containers"].keys()), expected_containers)

        # All 7 live services explicitly health-checked
        sh = ev["stack_health"]
        self.assertEqual(
            set(sh.keys()),
            {"postgres", "mysql", "neo4j", "nats", "mosquitto", "otel_collector", "workspace"},
        )
        for svc, info in sh.items():
            self.assertTrue(info["healthy"], f"Service {svc} not healthy: {info}")
        self.assertEqual(sh["mysql"]["binlog_format"], "ROW")
        self.assertTrue(sh["nats"]["jetstream_enabled"])
        self.assertEqual(sh["otel_collector"]["health_http_status"], 200)
        self.assertEqual(sh["workspace"]["health_http_status"], 200)

        # All 5 DEV-R5-06 cases verified against live stores + production components
        cases = ev["cases"]
        self.assertEqual(len(cases), 5)
        for name, c in cases.items():
            self.assertTrue(c["passed"], f"{name} did not pass: {c}")

        c1 = cases["case_1_edi_adoption"]
        self.assertEqual(c1["stores_exercised"], ["edi_adoption_registry", "postgres:17", "neo4j:5.26.33"])
        self.assertEqual(c1["unadopted_gate"], "DENIED_MISSING_EDI_ADOPTION")
        self.assertTrue(c1["prior_mismatch_rejected"])
        self.assertTrue(c1["digest_tamper_rejected"])
        self.assertEqual(c1["post_adoption_outcome"], "ADOPTED")
        self.assertEqual(c1["adopted_gate"], "ALLOWED")
        self.assertTrue(c1["postgres_persisted_digest_matches"])
        self.assertTrue(c1["neo4j_projected_digest_matches"])

        c2 = cases["case_2_finance_outage"]
        self.assertEqual(
            c2["stores_exercised"],
            ["postgres:17", "policy_gate_service", "finance_outbox_adapter", "loopback_http_finance"],
        )
        self.assertEqual(c2["policy_gate_exec_status"], "EXECUTED")
        self.assertEqual(c2["outage_status"], "FINANCE_POSTING_DEFERRED_OUTBOX")
        self.assertEqual(c2["outage_deferred_outbox_depth"], 1)
        self.assertEqual(c2["operational_receipt_preserved_status"], "EXECUTED")
        self.assertEqual(c2["recovery_status"], "FINANCE_POSTED")
        self.assertEqual(c2["recovered_outbox_depth"], 0)
        self.assertEqual(c2["duplicate_replay_status"], "IDEMPOTENT_ALREADY_POSTED")
        self.assertEqual(c2["finance_http_post_count"], 1)

        c3 = cases["case_3_6h_shift_checkpoint_fork"]
        self.assertEqual(c3["stores_exercised"], ["postgres:17", "mosquitto:2.0", "otel-collector:0.114.0"])
        self.assertEqual(c3["steps_executed"], 360)
        self.assertEqual(c3["postgres_telemetry_rows"], 360)
        self.assertLessEqual(c3["baseline_residual_bbl"], 1e-9)
        self.assertLessEqual(c3["child_fork_residual_bbl"], 1e-9)
        self.assertTrue(c3["checkpoint_digest_verified_in_postgres"])
        self.assertTrue(c3["in_memory_checkpoint_replay_exact"])
        self.assertTrue(c3["fork_diverged"])
        self.assertEqual(c3["mosquitto_messages_received"], 1)
        self.assertEqual(c3["otel_otlp_http_status"], 200)

        c4 = cases["case_4_scn_a_cp1_cp2"]
        self.assertEqual(
            c4["stores_exercised"],
            [
                "transactional_outbox_source_store",
                "atomic_staging_inbox_service",
                "nats:2.10-jetstream",
                "postgres:17",
                "delta_lake",
            ],
        )
        self.assertTrue(c4["cp1_caught"])
        self.assertEqual(c4["nats_redelivery_num_delivered"], 2)
        self.assertEqual(c4["cp1_redeliver_status"], "IDEMPOTENT_DUPLICATE")
        self.assertEqual(c4["conflict_quarantine_status"], "CONFLICT_QUARANTINED")
        self.assertEqual(c4["inbox_staging_rows"], 1)
        self.assertEqual(c4["postgres_staging_rows"], 1)
        self.assertTrue(c4["cp2_caught"])
        self.assertEqual(c4["sink_call_count"], 2)
        self.assertEqual(c4["cp2_retry_status"], "PUBLISHED")
        self.assertEqual(c4["cp2_subsequent_retry_status"], "IDEMPOTENT_ALREADY_PUBLISHED")
        self.assertEqual(c4["delta_row_count"], 1)

        c5 = cases["case_5_scn_b_cp2"]
        self.assertEqual(
            c5["stores_exercised"],
            [
                "transactional_outbox_source_store",
                "atomic_staging_inbox_service",
                "mysql:8.4",
                "nats:2.10-jetstream",
                "postgres:17",
                "delta_lake",
            ],
        )
        self.assertEqual(c5["mysql_outbox_dispatched_rows"], 1)
        self.assertEqual(c5["inbox_stage_status"], "APPLIED")
        self.assertTrue(c5["cp2_caught"])
        self.assertEqual(c5["sink_call_count"], 2)
        self.assertEqual(c5["cp2_retry_status"], "PUBLISHED")
        self.assertEqual(c5["cp2_subsequent_retry_status"], "IDEMPOTENT_ALREADY_PUBLISHED")
        self.assertEqual(c5["delta_row_count"], 1)
        self.assertAlmostEqual(c5["credited_receipt_bbl"], 500.0, places=9)

        # Zero credentials or secrets leaked into evidence JSON
        for forbidden in ("ppc_dev_change_me", "ppc_logistics_change_me", "ppc_neo4j_change_me", "password"):
            self.assertNotIn(forbidden, raw_text.lower())

    def test_historical_adr0069_preserved_byte_identical(self) -> None:
        adr69 = REPO_ROOT / "docs" / "adr" / "0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md"
        closure = json.loads((REPO_ROOT / "fixtures" / "golden" / "r4_r5_owner_closure_record.json").read_text(encoding="utf-8"))
        actual_sha = hashlib.sha256(adr69.read_bytes()).hexdigest()
        self.assertEqual(actual_sha, closure["owner_rulings"]["adr_0069_sha256"])

    def test_parse_mem_mib_units_and_fail_closed(self) -> None:
        self.assertAlmostEqual(_parse_mem_mib("512MiB"), 512.0, places=4)
        self.assertAlmostEqual(_parse_mem_mib("1.5GiB"), 1536.0, places=4)
        self.assertAlmostEqual(_parse_mem_mib("2048KiB"), 2.0, places=4)
        self.assertAlmostEqual(_parse_mem_mib("0B"), 0.0, places=4)
        with self.assertRaises(ValueError):
            _parse_mem_mib("N/A")


if __name__ == "__main__":
    unittest.main()
