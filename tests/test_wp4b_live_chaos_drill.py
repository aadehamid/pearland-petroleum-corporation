#!/usr/bin/env python3
"""Offline tests for WP-4B real-writer Crash Point 1 & 2 chaos, restore, and RECOVERY_GAP drill."""
from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path

from infra.backup.wp4b_live_chaos_drill import run_wp4b_offline_chaos_drill

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestWP4BOfflineChaosDrill(unittest.TestCase):
    def test_wp4b_live_compose_qualification_evidence_integrity_and_zero_secrets(self) -> None:
        ev_path = REPO_ROOT / "fixtures" / "golden" / "wp4b_local_compose_qualification_evidence.json"
        raw_text = ev_path.read_text(encoding="utf-8")
        for forbidden in ("SECRET_ACCESS_KEY", "ppc_dev_change_me", "ppc_neo4j_change_me", "ppc_logistics_change_me", "sk-or-"):
            self.assertNotIn(forbidden, raw_text)
        ev = json.loads(raw_text)
        recorded_sha = ev.pop("evidence_sha256")
        computed_sha = hashlib.sha256(
            json.dumps(ev, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        self.assertEqual(recorded_sha, computed_sha)
        self.assertEqual(ev["status"], "PASSED")
        self.assertTrue(ev["postgres_restore"]["hash_equal"])
        self.assertTrue(ev["mysql_restore"]["hash_equal"])
        self.assertTrue(ev["mysql_restore"]["binlog_row_verified"])
        self.assertTrue(ev["neo4j_rebuild_and_sem_ot_08_parity"]["parity_exact"])
        self.assertEqual(
            ev["neo4j_rebuild_and_sem_ot_08_parity"]["neo4j_reachable_from_4b"],
            ["CONTRACT-K", "TERM-01", "TK-301"],
        )
        self.assertTrue(ev["nats_mosquitto_otel"]["otel_restricted_redacted"])
        self.assertLessEqual(ev["total_drill_elapsed_seconds"], ev["rto_budget_seconds"])

    def test_wp4b_offline_crash_points_restore_and_recovery_gap_checks(self) -> None:
        report = run_wp4b_offline_chaos_drill()
        self.assertEqual(report["status"], "PASSED", json.dumps(report, indent=2))
        self.assertEqual(report["crash_point_1"]["first_status"], "APPLIED")
        self.assertEqual(report["crash_point_1"]["redelivery_status"], "IDEMPOTENT_DUPLICATE")
        self.assertEqual(report["crash_point_1"]["second_event_status"], "APPLIED")
        self.assertTrue(report["crash_point_2"]["crash_simulated"])
        self.assertEqual(report["crash_point_2"]["recovered_publish_status"], "PUBLISHED")
        self.assertEqual(report["crash_point_2"]["idempotent_retry_status"], "IDEMPOTENT_ALREADY_PUBLISHED")
        self.assertEqual(report["crash_point_2"]["delta_row_count"], 2)
        self.assertEqual(report["recovery_gap"]["negative_injected_status"], "RECOVERY_GAP")
        self.assertIn("RECOVERY_GAP_MISSING_OUTBOX_VS_R2", report["recovery_gap"]["negative_gap_kinds"])
        self.assertEqual(report["recovery_gap"]["post_restore_status"], "CLEAN")
        self.assertTrue(report["sqlite_restore"]["hash_equal"])
        self.assertEqual(report["r2_op_budget"]["status"], "PASSED")
        self.assertEqual(report["backup_manifest"]["restore_test"]["status"], "PASSED")
        # Ensure zero credentials or secret patterns leak into BackupManifest
        blob = json.dumps(report)
        self.assertNotIn("SECRET_ACCESS_KEY", blob)
        self.assertNotIn("ppc_dev_change_me", blob)


if __name__ == "__main__":
    unittest.main()
