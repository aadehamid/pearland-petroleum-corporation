#!/usr/bin/env python3
"""Offline tests for DEV-R5-06 adverse/shift cases, idempotent R2 Delta guard, WP-5 KPI rows, and live R5 evidence."""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock

from deltalake import DeltaTable

import duckdb
import pyarrow as pa

from lakehouse.delta.transactions import DeliveryConflict
from evaluations.live_slice1_runner import (
    PERSISTENT_WP5_DELTA_SUBPATH,
    _r2_delta_txn_already_committed,
    _publish_wp5_snapshot,
    _pg_atomic_consume,
    _verify_wp5_snapshot,
    _wp5_persistent_kpi_arrow_schema,
    build_wp5_persistent_kpi_rows,
    run_dev_r5_06_adverse_and_shift_suite,
)
from evaluations.scenario_a_slice import run_scenario_a_walkthrough
from evaluations.scenario_b_slice import run_scenario_b_walkthrough
from lakehouse.delta.databricks_sync import _rows_from_cursor, build_kpi_recompute_sql

REPO_ROOT = Path(__file__).resolve().parents[1]
LIVE_EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "live_slice1_r5_execution_evidence.json"


def _canonical_sha256(obj: object) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


class TestLiveSlice1R5AndDevR506(unittest.TestCase):
    def test_pg_consumer_checks_claimed_digest_and_identity_before_duplicate(self) -> None:
        payload = {"receipt_bbl": 500}
        digest = _canonical_sha256(payload)
        event = dict(delivery_key="A", event_id="E1", branch_id="B", payload=payload, payload_digest=digest)
        accepted = ("E1", "B", digest)
        for prior, fields, status in (
            (None, {}, "APPLIED"),
            (accepted, {}, "IDEMPOTENT_DUPLICATE"),
            (None, {"payload": {"receipt_bbl": 3000}}, "CONFLICT_QUARANTINED"),
            (None, {"payload_digest": None}, "CONFLICT_QUARANTINED"),
            (accepted, {"payload_digest": "0" * 64}, "CONFLICT_QUARANTINED"),
            (None, {"event_id": None}, "CONFLICT_QUARANTINED"),
            (None, {"branch_id": None}, "CONFLICT_QUARANTINED"),
            (accepted, {"branch_id": "other"}, "CONFLICT_QUARANTINED"),
            (accepted, {"event_id": "other"}, "CONFLICT_QUARANTINED"),
        ):
            with self.subTest(prior=prior, fields=fields):
                conn = MagicMock()
                cur = conn.cursor.return_value.__enter__.return_value
                cur.fetchone.return_value = prior
                incoming = {**event, **fields}
                self.assertEqual(_pg_atomic_consume(conn, incoming), status)
                writes = [call.args for call in cur.execute.call_args_list if "INSERT INTO" in call.args[0]]
                if status == "CONFLICT_QUARANTINED":
                    self.assertEqual(len(writes), 1)
                    sql, values = writes[0]
                    self.assertIn("live_r5_quarantine", sql)
                    self.assertEqual(values[2], _canonical_sha256(incoming["payload"]))
                else:
                    self.assertEqual(len(writes), 2 if status == "APPLIED" else 0)

    def test_pg_uses_only_the_received_identity_for_conflict_retries(self) -> None:
        row = dict(delivery_key="A", event_id="E1", branch_id="B", payload={"receipt_bbl": 500},
                   payload_digest="0" * 64)
        for key in (None, "", "   ", 1, False, [], {}):
            conn = MagicMock()
            with self.subTest(key=key), self.assertRaises(ValueError):
                _pg_atomic_consume(conn, dict(row, delivery_key=key))
            conn.transaction.assert_not_called()
        identities = []
        for value in (1, "1", {"id": 1}):
            before_and_after = []
            for prior in (None, ("E1", "B", _canonical_sha256(row["payload"]))):
                conn = MagicMock()
                cur = conn.cursor.return_value.__enter__.return_value
                cur.fetchone.return_value = prior
                self.assertEqual(_pg_atomic_consume(conn, dict(row, branch_id=value)), "CONFLICT_QUARANTINED")
                sql, args = cur.execute.call_args.args
                self.assertIn("ON CONFLICT (identity_sha256, incoming_digest) DO NOTHING", sql)
                self.assertEqual(json.loads(args[3])["branch_id"], value)
                self.assertEqual(hashlib.sha256(args[3].encode()).hexdigest(), args[4])
                before_and_after.append((args[2], args[4]))
            self.assertEqual(*before_and_after)
            identities.append(before_and_after[0])
        self.assertEqual(len(set(identities)), 3)

    def test_dev_r5_06_all_five_adverse_and_shift_cases_pass_offline(self) -> None:
        report = run_dev_r5_06_adverse_and_shift_suite()
        self.assertEqual(report["status"], "PASSED", json.dumps(report, indent=2))

        c1 = report["case_1_missing_edi_adoption"]
        self.assertEqual(c1["unadopted_gate_status"], "DENIED_MISSING_EDI_ADOPTION")
        self.assertTrue(c1["prior_mismatch_rejected"])
        self.assertTrue(c1["b7_digest_tamper_rejected"])
        self.assertEqual(c1["post_adoption_outcome"], "ADOPTED")
        self.assertEqual(c1["post_adoption_gate_status"], "ALLOWED")

        c2 = report["case_2_unavailable_downstream_finance"]
        self.assertEqual(c2["operational_action_receipt_status"], "EXECUTED")
        self.assertEqual(c2["outage_status"], "FINANCE_POSTING_DEFERRED_OUTBOX")
        self.assertEqual(c2["outage_deferred_outbox_depth"], 1)
        self.assertEqual(c2["recovered_status"], "FINANCE_POSTED")
        self.assertEqual(c2["recovered_outbox_depth"], 0)
        self.assertEqual(c2["duplicate_retry_status"], "IDEMPOTENT_ALREADY_POSTED")

        c3 = report["case_3_six_hour_shift_baseline"]
        self.assertEqual(c3["step_count"], 360)
        self.assertTrue(c3["replay_bit_identical"])
        self.assertTrue(c3["child_24k_fork_diverged"])
        self.assertLessEqual(c3["baseline_max_abs_conservation_residual_bbl"], 1e-9)
        self.assertLessEqual(c3["child_24k_max_abs_conservation_residual_bbl"], 1e-9)

        c4 = report["case_4_scenario_a_and_b_crash_point_2"]
        self.assertTrue(c4["scenario_a_crash_caught"])
        self.assertEqual(c4["scenario_a_sink_invocations"], 2)
        self.assertEqual(c4["scenario_a_retry_status"], "PUBLISHED")
        self.assertEqual(c4["scenario_a_ledger_status"], "IDEMPOTENT_ALREADY_PUBLISHED")
        self.assertEqual(c4["scenario_a_delta_row_count"], 1)
        self.assertTrue(c4["scenario_b_crash_caught"])
        self.assertEqual(c4["scenario_b_sink_invocations"], 2)
        self.assertEqual(c4["scenario_b_retry_status"], "PUBLISHED")
        self.assertEqual(c4["scenario_b_ledger_status"], "IDEMPOTENT_ALREADY_PUBLISHED")
        self.assertEqual(c4["scenario_b_delta_row_count"], 1)
        self.assertAlmostEqual(c4["scenario_b_credited_bbl"], 500.0, places=6)

        c5 = report["case_5_scenario_a_duplicate_crash_point_1"]
        self.assertTrue(c5["crash_caught"])
        self.assertEqual(c5["redelivery_status"], "IDEMPOTENT_DUPLICATE")
        self.assertEqual(c5["staging_count"], 1)

    def test_wp5_persistent_kpi_rows_provenance_and_r2_delta_idempotency_guard(self) -> None:
        scn_a = run_scenario_a_walkthrough()
        scn_b = run_scenario_b_walkthrough()
        rows = build_wp5_persistent_kpi_rows(
            t125_max_feed_bbl_per_day=float(scn_a["world_kernel"]["t125_max_feed_bbl_per_day"]),
            h2cont_max_feed_bbl_per_day=float(scn_a["world_kernel"]["h2cont_max_feed_bbl_per_day"]),
            tk101h_bbl=float(scn_b["tank_tk101h_bbl"]),
        )
        self.assertEqual(len(rows), 10)
        derived_names = {(r["release_id"], r["branch_id"], r["kpi_name"]) for r in rows if r["provenance_class"] == "DERIVED"}
        self.assertEqual(
            derived_names,
            {
                ("SCN-A-REL-1", "scn-a-baseline", "Unplanned Capacity Loss"),
                ("SCN-A-REL-1", "scn-a-h2cont", "Unplanned Capacity Loss"),
                ("SCN-A-REL-1", "scn-a-baseline", "HCU 4B Feed Throughput"),
                ("S2-L2", "scn-b-s2", "Inventory Days of Cover"),
            },
        )
        self.assertEqual(sum(1 for r in rows if r["provenance_class"] == "SYNTHETIC"), 6)

        tbl = pa.Table.from_pylist(rows, schema=_wp5_persistent_kpi_arrow_schema())
        con = duckdb.connect(":memory:")
        try:
            con.register("wp5_gold", tbl)
            out = _rows_from_cursor(con.execute(build_kpi_recompute_sql("wp5_gold")))
        finally:
            con.close()
        self.assertEqual(len(out), 10)
        self.assertEqual({r["measure_class"] for r in out}, {"KPI", "MARKET_INDICATOR", "OPERATIONAL_METRIC"})
        self.assertEqual({r["threshold_status"] for r in out}, {"AMBER", "GREEN", "RED", "UNRESOLVED"})
        self.assertTrue(any(r["value"] is None and r["threshold_status"] == "UNRESOLVED" for r in out))

        # Test R2 _delta_log idempotency scan offline with fake S3 client
        class _FakeBody:
            def __init__(self, text: str) -> None:
                self._text = text

            def read(self) -> bytes:
                return self._text.encode("utf-8")

        class _FakeS3:
            def __init__(self, logs: dict[str, str]) -> None:
                self._logs = logs

            def list_objects_v2(self, *, Bucket: str, Prefix: str, **_kw: object) -> dict[str, object]:
                _ = Bucket
                return {
                    "Contents": [{"Key": k} for k in sorted(self._logs) if k.startswith(Prefix)],
                    "IsTruncated": False,
                }

            def get_object(self, *, Bucket: str, Key: str) -> dict[str, _FakeBody]:
                _ = Bucket
                return {"Body": _FakeBody(self._logs[Key])}

        s3_empty = _FakeS3({})
        self.assertFalse(
            _r2_delta_txn_already_committed(
                s3_empty, bucket="b", delta_subpath="delta/kpi_store/t", txn_app_id="app1", txn_version=2
            )
        )
        s3_v2 = _FakeS3(
            {
                "delta/kpi_store/t/_delta_log/00000000000000000001.json": json.dumps(
                    {"txn": {"appId": "app1", "version": 2}}
                )
                + "\n"
            }
        )
        self.assertTrue(
            _r2_delta_txn_already_committed(
                s3_v2, bucket="b", delta_subpath="delta/kpi_store/t", txn_app_id="app1", txn_version=2
            )
        )
        self.assertFalse(
            _r2_delta_txn_already_committed(
                s3_v2, bucket="b", delta_subpath="delta/kpi_store/t", txn_app_id="app1", txn_version=3
            )
        )

        with self.assertRaises(DeliveryConflict):
            _r2_delta_txn_already_committed(
                s3_v2, bucket="b", delta_subpath="delta/kpi_store/t", txn_app_id="app1", txn_version=1
            )

    def test_paginated_log_checks_every_page(self):
        client = Mock()
        client.list_objects_v2.side_effect = [
            {"IsTruncated": True, "NextContinuationToken": "more", "Contents": []},
            {"IsTruncated": False, "Contents": [{"Key": "t/_delta_log/00000000000000000002.json"}]},
        ]
        client.get_object.return_value = {"Body": Mock(read=lambda: b'{"txn":{"appId":"app1","version":2}}')}
        self.assertTrue(_r2_delta_txn_already_committed(
            client, bucket="b", delta_subpath="t", txn_app_id="app1", txn_version=2
        ))
        self.assertEqual(client.list_objects_v2.call_args.kwargs["ContinuationToken"], "more")

    def test_persistent_publication_requires_the_exact_snapshot_and_all_values(self):
        # Real Delta write and readback. Only the listing and log transport are local substitutes.
        with tempfile.TemporaryDirectory() as tmp:
            expected = pa.Table.from_pylist([{"quantity": 500}, {"quantity": 1000}])
            wrong = pa.Table.from_pylist([{"quantity": 999}, {"quantity": 1000}])
            client = Mock()
            prefix = PERSISTENT_WP5_DELTA_SUBPATH + "/_delta_log/"
            key = prefix + "00000000000000000000.json"
            client.list_objects_v2.side_effect = [
                {}, {"Contents": [{"Key": key}]}, {"Contents": [{"Key": key}]},
                {"Contents": [{"Key": key}]}, {},
            ]
            client.get_object.side_effect = lambda **kw: {
                "Body": Mock(read=lambda: (Path(tmp) / "_delta_log" / Path(kw["Key"]).name).read_bytes())
            }
            self.assertEqual(_publish_wp5_snapshot(client, "b", tmp, {}, expected), ("COMMITTED", 0))
            self.assertEqual(_publish_wp5_snapshot(client, "b", tmp, {}, expected), ("IDEMPOTENT_SKIPPED", 0))
            with self.assertRaises(DeliveryConflict):
                _publish_wp5_snapshot(client, "b", tmp, {}, wrong)
            with self.assertRaisesRegex(DeliveryConflict, "Missing persistent"):
                _publish_wp5_snapshot(client, "b", tmp, {}, expected)
            table = DeltaTable(tmp)
            self.assertEqual(table.version(), 0)
            for commit in (None, 1):
                with self.assertRaises(DeliveryConflict):
                    _verify_wp5_snapshot(table, commit, expected)

    def test_live_slice1_r5_evidence_integrity_and_zero_secrets(self) -> None:
        raw_text = LIVE_EVIDENCE_PATH.read_text(encoding="utf-8")
        for forbidden in (
            "SECRET_ACCESS_KEY",
            "dapi",
            "r2.cloudflarestorage.com",
            "Authorization",
            "Bearer",
            "ppc_dev_change_me",
        ):
            self.assertNotIn(forbidden, raw_text)
        self.assertIsNone(re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", raw_text))

        ev = json.loads(raw_text)
        recorded = ev.pop("evidence_sha256")
        self.assertEqual(recorded, _canonical_sha256(ev))
        self.assertEqual(ev["status"], "PASSED")
        self.assertFalse(ev["git_tracked_dirty"])
        self.assertRegex(ev["git_commit"], r"^[0-9a-f]{40}$")
        self.assertEqual(ev["dev_r5_06_adverse_and_shift_suite"]["status"], "PASSED")

        # Real server versions must be recorded from live queries
        versions = ev["runtime_versions"]
        self.assertIn("PostgreSQL 17", versions["postgres_version"])
        self.assertIn("8.4", versions["mysql_version"])
        self.assertTrue(versions["neo4j_version"])
        self.assertTrue(versions["nats_version"])
        self.assertTrue(versions["relate_wasm_version"])

        # End-to-end live-store-fed Scenario A & Scenario B checks
        la = ev["live_scenario_a_end_to_end"]
        self.assertEqual(la["pg_historian_visible_at_0815_count"], 0)
        self.assertEqual(la["pg_historian_visible_at_0816_count"], 1)
        self.assertEqual(la["t125_binding_constraint"], "compressor_circulation_cap")
        self.assertFalse(la["t125_30001_feasible"])
        self.assertEqual(la["h2cont_binding_constraint"], "shared_h2_cap")
        self.assertEqual(la["lp_t125_status"], "FEASIBLE")
        self.assertEqual(la["lp_30001_status"], "INFEASIBLE")
        self.assertEqual(la["lp_h2cont_status"], "FEASIBLE")
        self.assertTrue(la["po12b_proven"])
        self.assertEqual(la["pg_action_receipt_status"], "EXECUTED")
        self.assertEqual(la["replay_denied_reason"], "PROPOSAL_ALREADY_EXECUTED")

        lb = ev["live_scenario_b_end_to_end"]
        self.assertAlmostEqual(lb["mysql_readback_receipt_bbl"], 500.0, places=6)
        self.assertEqual(lb["mysql_outbox_final_status"], "PUBLISHED")
        self.assertAlmostEqual(lb["pg_staged_credited_bbl"], 500.0, places=6)
        self.assertAlmostEqual(lb["eq02_tank_tk101h_bbl"], 500.0, places=6)
        self.assertLessEqual(abs(lb["eq02_mass_balance_residual_kg"]), 1e-9)
        self.assertEqual(lb["s2_d1_1000_pub_id"], "S2-P1")
        self.assertEqual(lb["s2_d1_1000_release_id"], "S2-L1")
        self.assertEqual(lb["s2_restated_1315_pub_id"], "S2-P2")
        self.assertEqual(lb["s2_restated_1315_release_id"], "S2-L2")
        self.assertEqual(lb["s2_unauthorized_status"], "UNRESOLVED")

        stores = ev["live_stores"]
        pg = stores["postgres_17"]
        self.assertEqual(pg["argon2id_roles_verified"], ["Planner", "Shift Supervisor", "Auditor"])
        self.assertTrue(pg["agent_forged_role_denied"])
        self.assertEqual(pg["scenario_a_duplicate"], "IDEMPOTENT_DUPLICATE")
        self.assertEqual(pg["scenario_b_tampered_conflict"], "CONFLICT_QUARANTINED")
        self.assertEqual(pg["silver_staging_row_count"], 2)
        self.assertEqual(pg["quarantine_row_count"], 1)
        self.assertEqual(pg["workflow_action_receipt_readback_status"], "EXECUTED")

        self.assertEqual(stores["nats_jetstream"]["status"], "PASSED")
        self.assertGreaterEqual(stores["nats_jetstream"]["redelivered_num_delivered"], 2)
        self.assertEqual(stores["mosquitto_sparkplug_b"]["status"], "PASSED")
        self.assertEqual(stores["neo4j_and_relate_wasm"]["relate_wasm_node_parity_status"], "EXECUTED_MATCH")
        self.assertTrue(stores["neo4j_and_relate_wasm"]["parity_exact"])
        self.assertEqual(stores["otel_collector"]["otel_http_status"], 200)
        self.assertTrue(stores["otel_collector"]["restricted_payload_redacted"])

        delta = ev["persistent_wp5_r2_delta"]
        self.assertEqual(delta["r2_standard_bucket"], "pearland-petroleum-corp")
        self.assertEqual(delta["r2_subpath"], PERSISTENT_WP5_DELTA_SUBPATH)
        self.assertEqual(delta["aws_conditional_put"], "etag")
        self.assertIn(delta["publish_status"], ("COMMITTED", "IDEMPOTENT_SKIPPED"))
        self.assertEqual(delta["input_row_count"], 10)
        self.assertEqual(delta["recomputed_kpi_row_count"], 10)
        self.assertTrue(delta["duckdb_readonly_verified"])


if __name__ == "__main__":
    unittest.main()
