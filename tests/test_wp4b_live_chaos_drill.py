#!/usr/bin/env python3
"""Offline tests for WP-4B real-writer Crash Point 1 & 2 chaos, restore, helpers, and local smoke evidence."""
from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path

from infra.backup.wp4b_live_chaos_drill import (
    _compose_credentials_from_env,
    _cypher_ident,
    _parse_mysql_binlog_row,
    _r2_roundtrip_bytes,
    _sanitize_error_message,
    run_wp4b_offline_chaos_drill,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestWP4BOfflineChaosDrill(unittest.TestCase):
    def test_wp4b_live_compose_smoke_evidence_integrity_and_zero_secrets(self) -> None:
        ev_path = REPO_ROOT / "fixtures" / "golden" / "wp4b_local_compose_qualification_evidence.json"
        raw_text = ev_path.read_text(encoding="utf-8")
        for forbidden in (
            "SECRET_ACCESS_KEY",
            "ppc_dev_change_me",
            "ppc_neo4j_change_me",
            "ppc_logistics_change_me",
            "sk-or-",
            "r2.cloudflarestorage.com",
            "Authorization",
        ):
            self.assertNotIn(forbidden, raw_text)
        ev = json.loads(raw_text)
        recorded_sha = ev.pop("evidence_sha256")
        computed_sha = hashlib.sha256(
            json.dumps(ev, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        self.assertEqual(recorded_sha, computed_sha)
        self.assertEqual(ev["status"], "PASSED")
        self.assertEqual(ev["qualification_verdict"], "DRAFT")
        self.assertEqual(
            ev["r4_gate_status"],
            "LIVE_R2_DRILL_VERIFIED_PENDING_SLICE1_VOLUME_WAL_AND_OWNER_SIGN_OFF",
        )
        self.assertRegex(ev["git_commit"], r"^[0-9a-f]{40}$")
        self.assertFalse(ev["git_tracked_dirty"])
        versions = ev["runtime_versions"]
        self.assertTrue(versions["neo4j_version"])
        self.assertTrue(versions["relate_wasm_version"])
        self.assertTrue(versions["node_version"])
        self.assertTrue(ev["postgres_restore"]["hash_equal"])
        self.assertTrue(ev["mysql_restore"]["hash_equal"])
        self.assertTrue(ev["mysql_restore"]["binlog_format_row"])
        r2 = ev["r2_live_backup_restore"]
        self.assertTrue(r2["enabled"])
        self.assertEqual(r2["status"], "PASSED")
        self.assertEqual(
            set(r2["artifacts"].keys()),
            {"sqlite_backup", "postgres_dump", "mysql_dump", "neo4j_admin_dump"},
        )
        self.assertTrue(all(a["sha256_equal"] and a["size_bytes"] > 0 for a in r2["artifacts"].values()))
        self.assertEqual(r2["cleanup_deleted_objects"], 4)
        self.assertEqual(len(r2["hidden_bucket_isolation_checks"]), 3)
        self.assertTrue(all(c["http_status"] == 403 for c in r2["hidden_bucket_isolation_checks"]))
        parity = ev["neo4j_rebuild_and_sem_ot_08_parity"]
        self.assertTrue(parity["parity_exact"])
        self.assertTrue(parity["offline_dump_load_verified"])
        self.assertEqual(parity["relate_wasm_node_parity_status"], "EXECUTED_MATCH")
        self.assertEqual(
            parity["neo4j_planner_reachable_from_4b"],
            ["CONTRACT-K", "TERM-01", "TK-301"],
        )
        self.assertEqual(
            parity["relate_wasm_planner_reachable_from_4b"],
            ["CONTRACT-K", "TERM-01", "TK-301"],
        )
        self.assertIn(
            "CONTRACT-EXEC-CONFIDENTIAL",
            parity["neo4j_vp_reachable_from_4b"],
        )
        self.assertIn(
            "CONTRACT-EXEC-CONFIDENTIAL",
            parity["relate_wasm_vp_reachable_from_4b"],
        )
        self.assertTrue(ev["nats_mosquitto_otel"]["otel_client_redaction_verified"])
        self.assertLessEqual(ev["total_drill_elapsed_seconds"], ev["rto_budget_seconds"])

    def test_wp4b_offline_crash_points_restore_and_real_inbox_recovery_gap_checks(self) -> None:
        report = run_wp4b_offline_chaos_drill()
        self.assertEqual(report["status"], "PASSED", json.dumps(report, indent=2))
        self.assertTrue(report["crash_point_1"]["crash_after_staging_before_ack_simulated"])
        self.assertEqual(report["crash_point_1"]["redelivery_status"], "IDEMPOTENT_DUPLICATE")
        self.assertEqual(report["crash_point_1"]["second_event_status"], "APPLIED")
        self.assertTrue(report["crash_point_2"]["crash_after_delta_commit_before_mark_simulated"])
        self.assertEqual(report["crash_point_2"]["delta_sink_invocations"], 2)
        self.assertEqual(report["crash_point_2"]["recovered_publish_status"], "PUBLISHED")
        self.assertEqual(report["crash_point_2"]["ledger_retry_status"], "IDEMPOTENT_ALREADY_PUBLISHED")
        self.assertEqual(report["crash_point_2"]["delta_row_count"], 2)
        self.assertEqual(report["recovery_gap"]["inbox_rows_read_from_db"], 2)
        self.assertEqual(report["recovery_gap"]["negative_injected_status"], "RECOVERY_GAP")
        self.assertIn("RECOVERY_GAP_MISSING_OUTBOX_VS_R2", report["recovery_gap"]["negative_gap_kinds"])
        self.assertEqual(report["recovery_gap"]["post_restore_status"], "CLEAN")
        self.assertTrue(report["sqlite_restore"]["hash_equal"])
        self.assertEqual(report["r2_op_budget"]["status"], "PASSED")
        self.assertEqual(report["backup_manifest"]["restore_test"]["status"], "PASSED")
        blob = json.dumps(report)
        self.assertNotIn("SECRET_ACCESS_KEY", blob)
        self.assertNotIn("ppc_dev_change_me", blob)

    def test_live_drill_helper_guards(self) -> None:
        self.assertEqual(_cypher_ident("ProcessUnit"), "ProcessUnit")
        with self.assertRaises(ValueError):
            _cypher_ident("Bad; DROP")
        self.assertTrue(_parse_mysql_binlog_row("binlog_format\tROW\n"))
        self.assertFalse(_parse_mysql_binlog_row("binlog_format\tSTATEMENT\n"))
        self.assertFalse(_parse_mysql_binlog_row("some_col\tROW_TEXT\n"))
        creds = _compose_credentials_from_env(
            {
                "PPC_POSTGRES_USER": "custom_pg",
                "PPC_MYSQL_PASSWORD": "custom_mysql_pass",
                "PPC_NEO4J_AUTH": "neo4j/custom_neo",
            }
        )
        self.assertEqual(creds["pg_user"], "custom_pg")
        self.assertEqual(creds["mysql_password"], "custom_mysql_pass")
        self.assertEqual(creds["neo4j_auth"], "neo4j/custom_neo")

        # Error redaction strips Cloudflare R2 account endpoint URLs and credential values
        raw_err = (
            'Could not connect to the endpoint URL: '
            '"https://0123456789abcdef0123456789abcdef.r2.cloudflarestorage.com/bucket/key" '
            'with R2_SECRET_ACCESS_KEY=supersecret'
        )
        redacted = _sanitize_error_message(raw_err)
        self.assertNotIn("0123456789abcdef", redacted)
        self.assertNotIn("r2.cloudflarestorage.com", redacted)
        self.assertNotIn("supersecret", redacted)

        # Fake S3 client tests _r2_roundtrip_bytes happy path, tamper rejection, and sqlite_backup_roundtrip_fn hook
        class _FakeBody:
            def __init__(self, data: bytes) -> None:
                self._data = data

            def read(self) -> bytes:
                return self._data

        class _FakeS3:
            def __init__(self, tamper: bool = False) -> None:
                self.store: dict[str, bytes] = {}
                self.tamper = tamper

            def put_object(self, *, Bucket: str, Key: str, Body: bytes) -> dict[str, str]:
                self.store[f"{Bucket}/{Key}"] = Body
                return {"ETag": '"deadbeef"'}

            def get_object(self, *, Bucket: str, Key: str) -> dict[str, _FakeBody]:
                data = self.store[f"{Bucket}/{Key}"]
                return {"Body": _FakeBody(data + b"X" if self.tamper else data)}

        got, meta = _r2_roundtrip_bytes(_FakeS3(), "std-bucket", "_probe/test.bin", b"payload-123")
        self.assertEqual(got, b"payload-123")
        self.assertTrue(meta["sha256_equal"])
        self.assertEqual(meta["etag"], "deadbeef")
        with self.assertRaises(RuntimeError):
            _r2_roundtrip_bytes(_FakeS3(tamper=True), "std-bucket", "_probe/test.bin", b"payload-123")

        hook_seen = {"count": 0}

        def _rt_hook(data: bytes) -> bytes:
            hook_seen["count"] += 1
            return data

        hook_report = run_wp4b_offline_chaos_drill(sqlite_backup_roundtrip_fn=_rt_hook)
        self.assertEqual(hook_report["status"], "PASSED")
        self.assertEqual(hook_seen["count"], 1)


if __name__ == "__main__":
    unittest.main()
