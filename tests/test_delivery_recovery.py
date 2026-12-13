"""PO-03 regression cases with separate SQLite connections and real local Delta commits."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock, patch

import pyarrow as pa
import pyarrow.parquet as pq
from deltalake import CommitProperties, DeltaTable, Transaction, write_deltalake

from integration.outbox_inbox_service import AtomicStagingInboxService
from lakehouse.delta.publisher import write_delta_table_idempotent
from lakehouse.delta.transactions import DeliveryConflict


def event(n: int) -> dict:
    raw = json.dumps({"q": 500 * n}, separators=(",", ":"))
    return dict(delivery_key=f"DK{n}", event_id=f"E{n}", source_system="S", branch_id="B", partition_key="P",
                source_sequence=n, source_revision=n, event_type="MOVEMENT",
                effective_at_utc="2026-06-15T08:00:00Z", recorded_at_utc="2026-06-15T08:00:00Z",
                payload_json=raw, payload_digest=hashlib.sha256(raw.encode()).hexdigest())


def movement(row: dict) -> dict:
    return dict(delivery_key=row["delivery_key"], event_id=row["event_id"], qty=json.loads(row["payload_json"])["q"],
                payload_json=row["payload_json"], payload_digest=row["payload_digest"])


def publish(db, root, version, **options):
    def sink(*, table_name, rows, txn_app_id, txn_version):
        return write_delta_table_idempotent(
            root / table_name, [movement(row) for row in rows], txn_app_id=txn_app_id, txn_version=txn_version,
        )

    args = dict(txn_app_id="A", txn_version=version, table_name="movements", source_system="S",
                branch_id="B", sink_commit_fn=sink)
    return db.publish_staging_to_delta_idempotent(**{**args, **options})


def crash_worker(root: Path, fault: str) -> None:
    db = AtomicStagingInboxService(root / "inbox.db")
    if db.consume_event(event(1)).status != "APPLIED":
        raise AssertionError("The first event did not reach the inbox")
    try:
        publish(db, root, 1, **{fault: True})
    except RuntimeError as exc:
        if str(exc) == "INJECTED_CRASH_AFTER_PIN_BEFORE_SINK":
            os._exit(81)
        if str(exc) == "INJECTED_CRASH_POINT_2_BEFORE_STAGING_MARK":
            os._exit(82)
        raise
    raise AssertionError("The requested crash was not reached")


class TestRecovery(unittest.TestCase):
    def assert_prefix(self, db, root, receipts, effects):
        versions = [r[0] for r in db.conn.execute("SELECT txn_version FROM delta_publish_ledger ORDER BY txn_version")]
        self.assertEqual(versions, list(range(1, receipts + 1)))
        self.assertEqual(db.watermarks("S", "B")["published_seq"], receipts)
        flags = [tuple(row) for row in db.conn.execute(
            "SELECT delivery_key, pinned_txn_key FROM silver_staging WHERE delta_published = 1 ORDER BY staging_id"
        )]
        self.assertEqual(flags, [(f"DK{i}", f"A:{i}") for i in versions])
        table = root / "movements"
        logs = sorted((table / "_delta_log").glob("*.json"))
        self.assertEqual(len(logs), effects)
        for i, log in enumerate(logs, 1):
            records = [json.loads(line) for line in log.read_text().splitlines()]
            markers = [a["txn"] for a in records if "txn" in a]
            self.assertEqual([(m["appId"], m["version"]) for m in markers], [("A", i)])
            snapshot = DeltaTable(str(table), version=i - 1)
            self.assertCountEqual(snapshot.to_pyarrow_table(engine="datafusion").to_pylist(),
                                  [movement(event(j)) for j in range(1, i + 1)])

    def test_both_crash_windows_both_orders_and_second_reopen(self):
        for fault, code in (("inject_crash_after_pin_before_sink", 81), ("inject_crash_after_sink_before_mark", 82)):
            for first in (1, 2):
                with self.subTest(fault=fault, first=first), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    result = subprocess.run(
                        [sys.executable, "-m", "tests.test_delivery_recovery", tmp, fault], timeout=90
                    )
                    self.assertEqual(result.returncode, code)
                    with closing(AtomicStagingInboxService(root / "inbox.db")) as db:
                        self.assert_prefix(db, root, 0, int(code == 82))
                        self.assertEqual(db.consume_event(event(2)).status, "APPLIED")
                        self.assertEqual(publish(db, root, first)["status"], "PUBLISHED")
                        self.assert_prefix(db, root, first, first)
                        publish(db, root, 3 - first)
                        self.assert_prefix(db, root, 2, 2)
                    with closing(AtomicStagingInboxService(root / "inbox.db")) as db:
                        for version in (1, 2):
                            self.assertEqual(publish(db, root, version)["status"], "IDEMPOTENT_ALREADY_PUBLISHED")
                            self.assert_prefix(db, root, 2, 2)

    def test_concurrent_retry_drains_oldest_first(self):
        with tempfile.TemporaryDirectory() as tmp, closing(AtomicStagingInboxService(Path(tmp) / "inbox.db")) as db:
            root = Path(tmp)
            for n in (1, 2):
                db.consume_event(event(n))
                with self.assertRaisesRegex(RuntimeError, "AFTER_PIN_BEFORE_SINK"):
                    publish(db, root, n, inject_crash_after_pin_before_sink=True)
            start = Barrier(3)

            def retry(n):
                with closing(AtomicStagingInboxService(root / "inbox.db")) as other:
                    start.wait(timeout=30)
                    return publish(other, root, n)["status"]

            with ThreadPoolExecutor(max_workers=3) as pool:
                outcomes = list(pool.map(retry, [2, 1, 2]))
            self.assertIn(outcomes[1], ("PUBLISHED", "IDEMPOTENT_ALREADY_PUBLISHED"))
            self.assertEqual([outcomes[0], outcomes[2]].count("PUBLISHED"), 1)
            self.assert_prefix(db, root, 2, 2)


class TestConflicts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.table = self.root / "movements"
        self.db = AtomicStagingInboxService(self.root / "inbox.db")
        self.addCleanup(self.db.close)

    def assert_pending(self):
        self.assertEqual(self.db.unpublished_count(), 1)
        self.assertEqual(self.db.watermarks("S", "B")["published_seq"], 0)
        self.assertEqual(self.db.conn.execute("SELECT COUNT(*) FROM delta_publish_ledger").fetchone()[0], 0)
        self.assertEqual(self.db.quarantine_count(), 1)

    def test_rehash_before_staging_and_before_duplicate(self):
        changed = dict(event(1), payload_json='{"q":3000}')
        self.assertEqual(self.db.consume_event(changed).status, "CONFLICT_QUARANTINED")
        self.assertEqual(self.db.staging_count(), 0)
        self.assertEqual(self.db.consume_event(event(1)).status, "APPLIED")
        self.assertEqual(self.db.consume_event(changed).status, "CONFLICT_QUARANTINED")
        self.assert_pending()
        self.assertEqual(self.db.consume_event(dict(event(1), branch_id="other")).status, "CONFLICT_QUARANTINED")
        self.assertEqual(self.db.consume_event(dict(event(2), source_sequence=3)).reason, "OUT_OF_ORDER_SEQUENCE")
        self.assertEqual(self.db.watermarks("S", "B")["applied_seq"], 1)

    def test_mismatched_staging_is_not_sent_to_delta(self):
        self.db.consume_event(event(1))
        self.db.conn.execute("UPDATE silver_staging SET payload_json = ?", ('{"q":3000}',))
        sink = Mock()
        with self.assertRaises(DeliveryConflict):
            publish(self.db, self.root, 1, sink_commit_fn=sink)
        sink.assert_not_called()
        self.assert_pending()

    def test_numeric_revision_is_canonical_before_redelivery(self):
        incoming = dict(event(1), source_revision="1", source_sequence="1")
        self.assertEqual(self.db.consume_event(incoming).status, "APPLIED")
        for retry in (incoming, event(1)):
            self.assertEqual(self.db.consume_event(retry).status, "IDEMPOTENT_DUPLICATE")
        for bad in (True, 1.4):
            with self.assertRaises(ValueError):
                self.db.consume_event(dict(incoming, source_revision=bad))

    def test_receipt_join_blocks_a_rehashed_staging_edit(self):
        self.db.consume_event(event(1))
        changed = event(2)
        self.db.conn.execute("UPDATE silver_staging SET payload_json = ?, payload_digest = ?",
                             (changed["payload_json"], changed["payload_digest"]))
        with self.assertRaisesRegex(DeliveryConflict, "inbox receipt"):
            publish(self.db, self.root, 1)
        self.assert_pending()

    def test_cannot_pin_a_late_version_or_adopt_a_legacy_ledger(self):
        self.db.consume_event(event(1))
        publish(self.db, self.root, 2)
        self.db.consume_event(event(2))
        with self.assertRaisesRegex(DeliveryConflict, "behind"):
            publish(self.db, self.root, 1)
        self.db.conn.execute("DELETE FROM delta_publish_evidence")
        for version in (2, 3):
            with self.assertRaisesRegex(DeliveryConflict, "evidence"):
                publish(self.db, self.root, version)
        self.assertEqual(self.db.watermarks("S", "B")["published_seq"], 1)
        self.assertEqual(DeltaTable(str(self.table)).version(), 0)

    def test_only_exact_integer_to_float_projection_is_permitted(self):
        def sink(*, rows, **kwargs):
            r = rows[0]
            qty = float(json.loads(r["payload_json"])["receipt_bbl"])
            return write_delta_table_idempotent(
                self.table, [dict(delivery_key=r["delivery_key"], event_id=r["event_id"], receipt_bbl=qty)],
                txn_app_id="A", txn_version=kwargs["txn_version"],
            )

        for n, qty in enumerate((1000, 2**53 + 1), 1):
            raw = json.dumps({"receipt_bbl": qty})
            self.db.consume_event(dict(event(n), payload_json=raw, payload_digest=hashlib.sha256(raw.encode()).hexdigest()))
            if n == 1:
                self.assertEqual(publish(self.db, self.root, n, sink_commit_fn=sink)["status"], "PUBLISHED")
                self.assertEqual(publish(self.db, self.root, n)["status"], "IDEMPOTENT_ALREADY_PUBLISHED")
            else:
                with self.assertRaises(DeliveryConflict):
                    publish(self.db, self.root, n, sink_commit_fn=sink)
        self.assertEqual(self.db.watermarks("S", "B")["published_seq"], 1)
        self.assertEqual(DeltaTable(str(self.table)).version(), 0)

    def test_ambiguous_quantity_cannot_mask_a_changed_value(self):
        raw = '{"q":500,"qty":1000}'
        self.db.consume_event(dict(event(1), payload_json=raw, payload_digest=hashlib.sha256(raw.encode()).hexdigest()))
        with self.assertRaises(DeliveryConflict):
            publish(self.db, self.root, 1)
        self.assert_pending()

    def test_returned_proof_cannot_disagree_with_writer(self):
        self.db.consume_event(event(1))

        def sink(*, rows, **kwargs):
            proof = write_delta_table_idempotent(self.table, [movement(rows[0])], txn_app_id="A", txn_version=1)
            return dict(proof, delta_version=99)

        with self.assertRaises(DeliveryConflict):
            publish(self.db, self.root, 1, sink_commit_fn=sink)
        self.assert_pending()
        self.assertEqual(publish(self.db, self.root, 1)["status"], "PUBLISHED")
        self.assertEqual(DeltaTable(str(self.table)).version(), 0)

    def test_same_key_different_quantity_or_version(self):
        self.db.consume_event(event(1))
        wrong = dict(movement(event(1)), qty=999)
        write_delta_table_idempotent(self.table, [wrong], txn_app_id="A", txn_version=1)
        for _ in range(2):
            with self.assertRaises(DeliveryConflict):
                publish(self.db, self.root, 1)
            self.assert_pending()
        with self.assertRaises(DeliveryConflict):
            write_delta_table_idempotent(self.table, [wrong], txn_app_id="A", txn_version=2)
        self.assertEqual(DeltaTable(str(self.table)).version(), 0)

    def test_missing_or_fabricated_proof_does_not_advance_receipt(self):
        self.db.consume_event(event(1))
        fake = dict(status="COMMITTED", table_path=str(self.table), row_count=1,
                    txn_app_id="A", txn_version=1, delta_version=0)
        for result in (None, fake):
            with self.assertRaises(DeliveryConflict):
                publish(self.db, self.root, 1, sink_commit_fn=Mock(return_value=result))
            self.assert_pending()
        self.assertEqual(publish(self.db, self.root, 1)["status"], "PUBLISHED")

    def test_changed_callback_rows_cannot_rewrite_the_pin(self):
        self.db.consume_event(event(1))

        def dishonest_sink(*, rows, **kwargs):
            rows[0].update(event(2))
            return write_delta_table_idempotent(self.table, [movement(rows[0])], txn_app_id="A", txn_version=1)

        with self.assertRaises(DeliveryConflict):
            publish(self.db, self.root, 1, sink_commit_fn=dishonest_sink)
        self.assert_pending()

    def test_reused_scope_and_removed_data_invalidate_replay(self):
        self.db.consume_event(event(1))
        publish(self.db, self.root, 1)
        sink = Mock()
        for field in ("branch_id", "source_system", "table_name", "txn_app_id"):
            with self.assertRaises(DeliveryConflict):
                publish(self.db, self.root, 1, sink_commit_fn=sink, **{field: "other"})
        write_deltalake(str(self.table), pa.Table.from_pylist([movement(event(2))]), mode="overwrite")
        with self.assertRaises(DeliveryConflict):
            publish(self.db, self.root, 1, sink_commit_fn=sink)
        sink.assert_not_called()

    def test_callback_removes_its_write_before_return(self):
        self.db.consume_event(event(1))

        def replace_table(**kwargs):
            proof = write_delta_table_idempotent(self.table, [movement(event(1))], txn_app_id="A", txn_version=1)
            write_deltalake(str(self.table), pa.Table.from_pylist([movement(event(2))]), mode="overwrite")
            return proof

        with self.assertRaises(DeliveryConflict):
            publish(self.db, self.root, 1, sink_commit_fn=replace_table)
        self.assert_pending()

    def test_quarantine_records_distinct_incoming_bytes_instead_of_the_claim(self):
        row = event(1)
        self.db.consume_event(row)
        raw1, raw2 = '{"q":3000}', '{"q":4000}'
        results = [self.db.consume_event(dict(row, payload_json=raw)) for raw in (raw1, raw2, raw1)]
        evidence = list(self.db.conn.execute(
            "SELECT existing_digest, incoming_digest, incoming_payload_json FROM conflict_quarantine ORDER BY quarantine_id"
        ))
        self.assertEqual(len(evidence), 2)
        for result, saved, raw in zip(results, evidence, (raw1, raw2)):
            digest = hashlib.sha256(raw.encode()).hexdigest()
            self.assertEqual(tuple(saved), (row["payload_digest"], digest, raw))
            self.assertEqual(result.payload_digest, digest)
        self.assertEqual(self.db.staging_count(), 1)

    def test_post_write_append_cannot_supply_or_hide_a_second_movement(self):
        for marker in (None, Transaction(app_id="A", version=2)):
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                path = root / "movements"

                def with_extra(**kwargs):
                    proof = write_delta_table_idempotent(path, [movement(event(1))], txn_app_id="A", txn_version=1)
                    props = CommitProperties(app_transactions=[marker]) if marker else None
                    write_deltalake(str(path), pa.Table.from_pylist([movement(event(2))]), mode="append",
                                    commit_properties=props)
                    return proof

                with closing(AtomicStagingInboxService(root / "inbox.db")) as db:
                    db.consume_event(event(1))
                    with self.assertRaises(DeliveryConflict):
                        publish(db, root, 1, sink_commit_fn=with_extra)
                    with self.assertRaises(DeliveryConflict):
                        publish(db, root, 1)
                    self.assertEqual(db.watermarks("S", "B")["published_seq"], 0)
                    self.assertEqual(db.unpublished_count(), 1)
                    self.assertEqual(db.quarantine_count(), 1)
                    self.assertEqual(DeltaTable(str(path)).version(), 1)

    def test_bad_delivery_keys_fail_before_any_commit(self):
        for keys in ((None,), (False,), ("",), ("   ",), ("DK1", "DK1"), ("DK1", None), (None, "DK1")):
            with self.subTest(keys=keys), tempfile.TemporaryDirectory() as tmp:
                rows = [dict(other=n, delivery_key=key) for n, key in enumerate(keys)]
                if len(keys) > 1 and None in keys:
                    del rows[keys.index(None)]["delivery_key"]
                with self.assertRaises(DeliveryConflict):
                    write_delta_table_idempotent(tmp, rows, txn_app_id="A", txn_version=1)
                self.assertFalse((Path(tmp) / "_delta_log").exists())

    def test_internal_staging_fields_do_not_become_movement_data(self):
        self.db.consume_event(event(1))
        for name in ("staging_id", "pinned_txn_key", "delta_published"):
            def sink(*, rows, **kwargs):
                projected = dict(movement(rows[0]), **{name: rows[0][name]})
                return write_delta_table_idempotent(self.table, [projected], txn_app_id="A", txn_version=1)
            with self.subTest(name=name), self.assertRaises(DeliveryConflict):
                publish(self.db, self.root, 1, sink_commit_fn=sink)
        self.assertFalse(self.table.exists())
        self.assert_pending()

    def test_nested_boolean_cannot_replace_an_integer_in_the_payload(self):
        raw = '{"q":500,"audit":{"codes":[1]}}'
        self.db.consume_event(dict(event(1), payload_json=raw, payload_digest=hashlib.sha256(raw.encode()).hexdigest()))

        def project(*, rows, **kwargs):
            projected = dict(delivery_key="DK1", event_id="E1", audit={"codes": [True]})
            return write_delta_table_idempotent(self.table, [projected], txn_app_id="A", txn_version=1)

        with self.assertRaises(DeliveryConflict):
            publish(self.db, self.root, 1, sink_commit_fn=project)
        self.assertFalse(self.table.exists())
        self.assert_pending()

    def test_missing_base_log_enters_quarantine_after_sink_crash(self):
        self.db.consume_event(event(1))
        with self.assertRaisesRegex(RuntimeError, "CRASH_POINT_2"):
            publish(self.db, self.root, 1, inject_crash_after_sink_before_mark=True)
        base = self.table / "_delta_log" / "00000000000000000000.json"
        base.rename(self.root / "missing.json")
        with self.assertRaises(DeliveryConflict):
            publish(self.db, self.root, 1)
        self.assert_pending()
        self.assertFalse(base.exists())

    def test_same_table_accepts_receipted_branches_but_rejects_an_unclaimed_append(self):
        self.db.consume_event(event(1))
        publish(self.db, self.root, 1)
        other = dict(event(2), branch_id="OTHER", source_revision=1, source_sequence=1)
        self.assertEqual(self.db.consume_event(other).status, "APPLIED")
        kwargs = dict(txn_app_id="other", branch_id="OTHER")
        self.assertEqual(publish(self.db, self.root, 1, **kwargs)["status"], "PUBLISHED")
        for scope in ({}, kwargs):
            self.assertEqual(publish(self.db, self.root, 1, **scope)["status"], "IDEMPOTENT_ALREADY_PUBLISHED")

        write_deltalake(str(self.table), pa.Table.from_pylist([movement(event(4))]), mode="append")
        for scope in ({}, kwargs):
            with self.assertRaises(DeliveryConflict):
                publish(self.db, self.root, 1, **scope)
        self.db.consume_event(dict(event(3), source_revision=2, source_sequence=2))
        with self.assertRaises(DeliveryConflict):
            publish(self.db, self.root, 2)
        self.assertEqual(DeltaTable(str(self.table)).version(), 2)
        self.assertEqual(self.db.unpublished_count(), 1)
        self.assertEqual(self.db.watermarks("S", "B")["published_seq"], 1)

    def test_quarantine_preserves_bad_claim_even_when_actual_bytes_match(self):
        self.db.consume_event(event(1))
        self.db.consume_event(dict(event(1), payload_digest="0" * 64))
        saved = self.db.conn.execute(
            "SELECT existing_digest, incoming_digest, claimed_digest FROM conflict_quarantine"
        ).fetchone()
        self.assertEqual(tuple(saved), (event(1)["payload_digest"], event(1)["payload_digest"], "0" * 64))

    def test_invalid_keys_never_enter_the_inbox_and_typed_identity_is_retained(self):
        for key in (None, "", "  ", 1, False, [], {}):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.db.consume_event(dict(event(1), delivery_key=key))
        self.assertEqual(self.db.staging_count(), 0)
        for field in ("event_id", "branch_id", "source_system", "partition_key"):
            for value in (None, 1, {"id": 1}, ""):
                row = dict(event(1), **{field: value})
                for _ in range(2):
                    self.assertEqual(self.db.consume_event(row).status, "CONFLICT_QUARANTINED")
        self.assertEqual(self.db.staging_count(), 0)
        self.assertEqual(self.db.quarantine_count(), 16)
        self.assertEqual(self.db.consume_event(event(1)).status, "APPLIED")
        for value in (1, "1"):
            self.assertEqual(self.db.consume_event(dict(event(1), event_id=value)).status, "CONFLICT_QUARANTINED")
        self.assertEqual(self.db.quarantine_count(), 17)

    def test_new_claims_and_delivery_identities_survive_exact_conflict_retries(self):
        self.db.consume_event(event(1))
        attempts = [dict(event(1), **delta) for delta in (
            {"payload_digest": "0" * 64}, {"payload_digest": "1" * 64},
            {"branch_id": "other"}, {"event_id": "other"}, {"source_system": "other"},
            {"partition_key": "other"}, {"source_revision": 2},
        )]
        for row in attempts * 2:
            self.assertEqual(self.db.consume_event(row).status, "CONFLICT_QUARANTINED")
        self.assertEqual(self.db.quarantine_count(), len(attempts))
        self.assertEqual(self.db.staging_count(), 1)

    def test_opening_an_older_inbox_preserves_the_claim_without_masking_received_bytes(self):
        # Recreate the old three-column uniqueness rule and the original untrusted digest.
        with self.db.conn:
            self.db.conn.execute("DROP TABLE conflict_quarantine")
            self.db.conn.execute("""
                CREATE TABLE conflict_quarantine (
                    quarantine_id INTEGER PRIMARY KEY AUTOINCREMENT, delivery_key TEXT NOT NULL,
                    event_id TEXT NOT NULL, branch_id TEXT NOT NULL, reason TEXT NOT NULL,
                    existing_digest TEXT, incoming_digest TEXT NOT NULL, incoming_payload_json TEXT NOT NULL,
                    resolution_status TEXT NOT NULL DEFAULT 'PENDING_IDENTITY_STEWARD', quarantined_at_utc TEXT NOT NULL,
                    UNIQUE(delivery_key, reason, incoming_digest))
            """)
            self.db.conn.execute("""
                INSERT INTO conflict_quarantine
                VALUES (49, 'DK1', 'E1', 'B', 'CONFLICTING_PAYLOAD_DIGEST', NULL, ?, ?, 'REVIEWED', 'then')
            """, (event(1)["payload_digest"], '{"q":3000}'))
        for _ in range(2):
            with closing(AtomicStagingInboxService(self.root / "inbox.db")) as reopened:
                reopened.consume_event(dict(event(1), payload_digest="0" * 64))
                reopened.consume_event(dict(event(1), payload_json='{"q":4000}'))
                rows = list(reopened.conn.execute(
                    "SELECT * FROM conflict_quarantine ORDER BY quarantine_id"
                ))
                self.assertEqual(len(rows), 3)
                self.assertEqual((rows[0]["quarantine_id"], rows[0]["resolution_status"],
                                  rows[0]["quarantined_at_utc"]), (49, "REVIEWED", "then"))
                self.assertEqual(rows[0]["incoming_digest"], event(1)["payload_digest"])
                self.assertEqual([(r["incoming_payload_json"], r["claimed_digest"]) for r in rows], [
                    ('{"q":3000}', None), ('{"q":500}', "0" * 64), ('{"q":4000}', event(1)["payload_digest"])
                ])

    def test_inbox_remains_available_during_the_sink_write(self):
        self.db.consume_event(event(1))

        def sink(*, rows, **kwargs):
            with closing(AtomicStagingInboxService(self.root / "inbox.db")) as other:
                other.conn.execute("PRAGMA busy_timeout=250")
                self.assertEqual(other.consume_event(event(2)).status, "APPLIED")
            return write_delta_table_idempotent(
                self.table, [movement(rows[0])], txn_app_id="A", txn_version=1,
            )

        self.assertEqual(publish(self.db, self.root, 1, sink_commit_fn=sink)["row_count"], 1)
        self.assertEqual(self.db.unpublished_count(), 1)
        self.assertEqual(self.db.watermarks("S", "B")["published_seq"], 1)
        self.assertEqual(publish(self.db, self.root, 2)["row_count"], 1)

    def test_changed_pin_during_the_sink_write_blocks_the_receipt(self):
        self.db.consume_event(event(1))

        def sink(*, rows, **kwargs):
            proof = write_delta_table_idempotent(self.table, [movement(rows[0])], txn_app_id="A", txn_version=1)
            with closing(AtomicStagingInboxService(self.root / "inbox.db")) as other:
                other.conn.execute("UPDATE silver_staging SET access_label = 'changed'")
            return proof

        with self.assertRaisesRegex(DeliveryConflict, "changed during publication"):
            publish(self.db, self.root, 1, sink_commit_fn=sink)
        self.assert_pending()

    def test_earlier_row_only_proof_still_checks_the_old_movement(self):
        self.db.consume_event(event(1))
        publish(self.db, self.root, 1)
        old = json.loads(self.db.conn.execute("SELECT proof_json FROM delta_publish_evidence").fetchone()[0])
        del old["files_sha256"]
        self.db.conn.execute("UPDATE delta_publish_evidence SET proof_json = ?", (json.dumps(old),))
        self.db.consume_event(event(2))
        publish(self.db, self.root, 2)
        first, = DeltaTable(str(self.table), version=0).file_uris()
        pq.write_table(pa.Table.from_pylist([movement(event(30))]), first)
        with self.assertRaises(DeliveryConflict):
            publish(self.db, self.root, 2)

    def test_replay_checks_older_files_without_decoding_the_full_history(self):
        with patch("lakehouse.delta.publisher.pq.ParquetFile", wraps=pq.ParquetFile) as decode:
            for n in range(1, 9):
                self.db.consume_event(event(n))
                publish(self.db, self.root, n)
            self.assertLessEqual(decode.call_count, 4 * 8)
            decode.reset_mock()
            publish(self.db, self.root, 8)
            self.assertLessEqual(decode.call_count, 2)
        first, = DeltaTable(str(self.table), version=0).file_uris()
        stamp = Path(first).stat()
        # Same path, unchanged modification time. An unrelated, older movement changed.
        pq.write_table(pa.Table.from_pylist([movement(event(30))]), first)
        os.utime(first, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        with self.assertRaises(DeliveryConflict):
            publish(self.db, self.root, 8)
        self.assertEqual(self.db.quarantine_count(), 1)

    def test_invalid_earlier_receipt_blocks_new_publication_and_enters_quarantine(self):
        self.db.consume_event(event(1))
        publish(self.db, self.root, 1)
        self.db.consume_event(event(2))
        sink = Mock()
        for raw in ("not JSON", "null", "{}", '{"delta_version":"x"}'):
            self.db.conn.execute("UPDATE delta_publish_evidence SET proof_json = ?", (raw,))
            with self.subTest(raw=raw), self.assertRaises(DeliveryConflict):
                publish(self.db, self.root, 2, sink_commit_fn=sink)
        sink.assert_not_called()
        self.assertEqual(self.db.quarantine_count(), 1)
        self.assertEqual(self.db.watermarks("S", "B")["published_seq"], 1)
        self.assertEqual(self.db.unpublished_count(), 1)
        self.assertEqual(DeltaTable(str(self.table)).version(), 0)

    def test_missing_predecessor_blocks_next_receipt(self):
        self.db.consume_event(event(1))
        publish(self.db, self.root, 1)
        self.db.consume_event(event(2))
        self.table.rename(self.root / "old_table")
        with self.assertRaises(DeliveryConflict):
            publish(self.db, self.root, 2)
        self.assertFalse(self.table.exists())
        self.assertEqual(self.db.watermarks("S", "B")["published_seq"], 1)
        self.assertEqual(self.db.unpublished_count(), 1)

    def test_exact_transaction_and_readback_required(self):
        write_delta_table_idempotent(self.table, [movement(event(2))], txn_app_id="A", txn_version=2)
        with self.assertRaises(DeliveryConflict):
            write_delta_table_idempotent(self.table, [movement(event(1))], txn_app_id="A", txn_version=1)
        self.assertEqual(DeltaTable(str(self.table)).version(), 0)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[2].startswith("inject_crash_"):
        crash_worker(Path(sys.argv[1]), sys.argv[2])
    else:
        unittest.main()
