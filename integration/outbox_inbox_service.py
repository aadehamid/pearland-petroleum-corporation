#!/usr/bin/env python3
"""Atomic Silver Staging + InboxReceipt Consumer and Idempotent Delta Publisher (WP-2, PO-03).

Implements INT-001 §2 and ADR-0046 in SQLite ACID transactions:
- Commits Silver staging row + InboxReceipt in ONE ACID transaction (Crash Point 1 safe).
- Identical duplicate delivery_key + payload_digest returns prior InboxReceipt (zero double effect).
- Same delivery_key + DIFFERENT payload_digest routes idempotently to conflict_quarantine (IDENTITY_STEWARD).
- Service-tracked per-partition `source_revision` monotonicity: both forward gaps (rev > last + 1)
  and regressions/duplicates (rev <= last under a new delivery_key) quarantine idempotently.
- Crash Point 2 safe idempotent publish ledger keyed by (txn_app_id, txn_version) with pre-pinned
  `delta_publish_batches` row sets so rows staged during a crash window are never silently lost.
- NEVER imports or queries hidden canonical world truth.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from lakehouse.delta.transactions import DeliveryConflict


DELIVERY_IDENTITY = ("event_id", "source_system", "branch_id", "partition_key", "source_revision")
RECEIPT_FIELDS = ("delivery_key", *DELIVERY_IDENTITY, "source_sequence", "payload_digest")


def _position(value: Any) -> int:
    if type(value) is int or (isinstance(value, str) and value.isascii() and value.isdecimal()):
        return int(value)
    raise ValueError("Expected an integer source position")


def _digest(payload_json: str) -> str:
    return hashlib.sha256(payload_json.encode("utf-8")).hexdigest()


def valid_delivery_label(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def delivery_key(event: Mapping[str, Any]) -> str:
    """An invalid key cannot identify a receipt, a conflict or a writer lock."""
    key = event.get("delivery_key")
    if not valid_delivery_label(key):
        raise ValueError("Expected a nonblank delivery key")
    return key


def received_identity_json(event: Mapping[str, Any]) -> str:
    """Preserve JSON types and absent fields. Never include the current ledger state."""
    identity = {k: event[k] for k in RECEIPT_FIELDS if k in event}
    for k in ("source_revision", "source_sequence"):
        value = identity.get(k)
        if isinstance(value, str) and value.isascii() and value.isdecimal():
            identity[k] = int(value)
    return json.dumps(identity, sort_keys=True, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True)
class ConsumeOutcome:
    status: str  # APPLIED | IDEMPOTENT_DUPLICATE | CONFLICT_QUARANTINED | REVISION_QUARANTINED
    delivery_key: str
    event_id: str
    payload_digest: str
    reason: str | None = None


class AtomicStagingInboxService:
    """SQLite ACID staging + InboxReceipt + idempotent quarantine consumer."""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), isolation_level=None, timeout=30)
        self._publish_lock = Path(str(self.db_path.resolve()) + ".publish.lock")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS inbox_receipts (
                delivery_key TEXT PRIMARY KEY,
                event_id TEXT NOT NULL,
                source_system TEXT NOT NULL,
                branch_id TEXT NOT NULL,
                partition_key TEXT NOT NULL,
                source_sequence INTEGER NOT NULL,
                source_revision INTEGER NOT NULL,
                payload_digest TEXT NOT NULL,
                applied_result TEXT NOT NULL,
                acknowledged_at_utc TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS silver_staging (
                staging_id INTEGER PRIMARY KEY AUTOINCREMENT,
                delivery_key TEXT NOT NULL UNIQUE,
                event_id TEXT NOT NULL,
                source_system TEXT NOT NULL,
                branch_id TEXT NOT NULL,
                partition_key TEXT NOT NULL,
                source_sequence INTEGER NOT NULL,
                source_revision INTEGER NOT NULL,
                event_type TEXT NOT NULL,
                effective_at_utc TEXT NOT NULL,
                recorded_at_utc TEXT NOT NULL,
                published_at_utc TEXT,
                provenance_class TEXT NOT NULL,
                access_label TEXT NOT NULL,
                payload_digest TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                pinned_txn_key TEXT,
                delta_published INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS partition_revisions (
                source_system TEXT NOT NULL,
                branch_id TEXT NOT NULL,
                partition_key TEXT NOT NULL,
                last_applied_revision INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (source_system, branch_id, partition_key)
            );
            CREATE TABLE IF NOT EXISTS source_watermarks (
                source_system TEXT NOT NULL,
                branch_id TEXT NOT NULL,
                captured_seq INTEGER NOT NULL DEFAULT 0,
                durable_seq INTEGER NOT NULL DEFAULT 0,
                applied_seq INTEGER NOT NULL DEFAULT 0,
                published_seq INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (source_system, branch_id)
            );
            CREATE TABLE IF NOT EXISTS delta_publish_batches (
                txn_app_id TEXT NOT NULL,
                txn_version INTEGER NOT NULL,
                table_name TEXT NOT NULL,
                source_system TEXT NOT NULL,
                branch_id TEXT NOT NULL,
                staging_ids_json TEXT NOT NULL,
                pinned_at_utc TEXT NOT NULL,
                PRIMARY KEY (txn_app_id, txn_version)
            );
            CREATE TABLE IF NOT EXISTS delta_publish_ledger (
                txn_app_id TEXT NOT NULL,
                txn_version INTEGER NOT NULL,
                table_name TEXT NOT NULL,
                row_count INTEGER NOT NULL,
                committed_at_utc TEXT NOT NULL,
                PRIMARY KEY (txn_app_id, txn_version)
            );
            CREATE TABLE IF NOT EXISTS delta_publish_evidence (
                txn_app_id TEXT NOT NULL,
                txn_version INTEGER NOT NULL,
                proof_json TEXT NOT NULL,
                PRIMARY KEY (txn_app_id, txn_version)
            );
            CREATE INDEX IF NOT EXISTS staging_partition_seq
                ON silver_staging(source_system, branch_id, partition_key, source_sequence);
            CREATE INDEX IF NOT EXISTS staging_pin ON silver_staging(pinned_txn_key);
            CREATE INDEX IF NOT EXISTS publish_source ON delta_publish_batches(source_system, branch_id);
            """
        )

        # The old UNIQUE constraint mistook the claimed digest for the bytes.
        # Copy historical rows unchanged, including their IDs and review decisions.
        # NULL identity marks an older entry and cannot hide a new claim.
        def columns() -> set[str]:
            return {r["name"] for r in self.conn.execute("PRAGMA table_info(conflict_quarantine)")}

        if "identity_json" in columns():
            return
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            prior = columns()
            if "identity_json" in prior:
                return
            if prior:
                self.conn.execute("ALTER TABLE conflict_quarantine RENAME TO prior_quarantine")
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS conflict_quarantine (
                    quarantine_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    delivery_key TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    branch_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    existing_digest TEXT,
                    incoming_digest TEXT NOT NULL,
                    claimed_digest TEXT,
                    incoming_payload_json TEXT NOT NULL,
                    resolution_status TEXT NOT NULL DEFAULT 'PENDING_IDENTITY_STEWARD',
                    quarantined_at_utc TEXT NOT NULL,
                    identity_json TEXT,
                    UNIQUE(delivery_key, reason, incoming_digest, identity_json)
                );
            """)
            if prior:
                fields = ("quarantine_id, delivery_key, event_id, branch_id, reason, existing_digest, "
                          "incoming_digest, incoming_payload_json, resolution_status, quarantined_at_utc")
                if "claimed_digest" in prior:
                    fields += ", claimed_digest"
                self.conn.execute(
                    f"INSERT INTO conflict_quarantine ({fields}) SELECT {fields} FROM prior_quarantine"
                )
                self.conn.execute("DROP TABLE prior_quarantine")

    def _quarantine(self, row: Mapping[str, Any], reason: str, existing: str | None = None) -> None:
        payload = str(row["payload_json"])
        self.conn.execute(
            """
            INSERT INTO conflict_quarantine (
                delivery_key, event_id, branch_id, reason, existing_digest, incoming_digest,
                claimed_digest, incoming_payload_json, quarantined_at_utc, identity_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(delivery_key, reason, incoming_digest, identity_json) DO NOTHING
            """,
            (str(row["delivery_key"]), str(row.get("event_id")), str(row.get("branch_id")), reason, existing,
             _digest(payload), str(row.get("payload_digest")), payload, datetime.now(timezone.utc).isoformat(),
             received_identity_json(row)),
        )

    def _upsert_watermark(
        self, cur: sqlite3.Cursor, source_system: str, branch_id: str, column: str, seq: int
    ) -> None:
        if column not in ("captured_seq", "durable_seq", "applied_seq", "published_seq"):
            raise ValueError(f"Invalid watermark column: {column}")
        cur.execute(
            "INSERT OR IGNORE INTO source_watermarks (source_system, branch_id) VALUES (?, ?)",
            (source_system, branch_id),
        )
        cur.execute(
            f"UPDATE source_watermarks SET {column} = MAX({column}, ?) WHERE source_system = ? AND branch_id = ?",
            (seq, source_system, branch_id),
        )

    def consume_event(
        self,
        event: Mapping[str, Any],
        *,
        inject_crash_after_staging_before_ack: bool = False,
    ) -> ConsumeOutcome:
        """Apply one event atomically to Silver staging + InboxReceipt with server-tracked revision checks."""
        dkey = delivery_key(event)
        eid, src, branch, part = (event.get(name) for name in DELIVERY_IDENTITY[:-1])
        valid_identity = all(valid_delivery_label(value) for value in (eid, src, branch, part))
        seq = _position(event["source_sequence"])
        rev = _position(event["source_revision"])
        digest = event.get("payload_digest")
        payload_json = event["payload_json"]
        if not isinstance(payload_json, str):
            raise ValueError("Expected a JSON string for the payload")
        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        cur = self.conn.cursor()
        cur.execute("BEGIN IMMEDIATE")
        try:
            existing = cur.execute(
                "SELECT * FROM inbox_receipts WHERE delivery_key = ?", (dkey,)
            ).fetchone()
            actual = _digest(payload_json)
            same_bytes = existing is not None and digest == existing["payload_digest"] == actual
            if valid_identity and same_bytes and tuple(existing[k] for k in DELIVERY_IDENTITY) == (eid, src, branch, part, rev):
                cur.execute("COMMIT")
                return ConsumeOutcome("IDEMPOTENT_DUPLICATE", dkey, eid, digest)
            if not valid_identity or actual != digest or existing is not None:
                reason = ("CONFLICTING_DELIVERY_IDENTITY" if not valid_identity or same_bytes
                          else "CONFLICTING_PAYLOAD_DIGEST")
                self._quarantine(event, reason, existing["payload_digest"] if existing else None)
                cur.execute("COMMIT")
                return ConsumeOutcome("CONFLICT_QUARANTINED", dkey, str(eid), actual, reason)

            # Server-tracked bidirectional per-partition revision check (INT-001 §2)
            rev_row = cur.execute(
                "SELECT last_applied_revision FROM partition_revisions WHERE source_system = ? AND branch_id = ? AND partition_key = ?",
                (src, branch, part),
            ).fetchone()
            last_rev = int(rev_row["last_applied_revision"]) if rev_row is not None else 0
            last_seq = cur.execute(
                """SELECT COALESCE(MAX(source_sequence), 0) FROM silver_staging
                   WHERE source_system = ? AND branch_id = ? AND partition_key = ?""",
                (src, branch, part),
            ).fetchone()[0]
            if rev != last_rev + 1 or seq != last_seq + 1:
                reason = "OUT_OF_ORDER_SEQUENCE"
                if rev != last_rev + 1:
                    reason = "OUT_OF_ORDER_REVISION" if rev > last_rev + 1 else "STALE_OR_DUPLICATE_REVISION"
                self._quarantine(event, reason)
                cur.execute("COMMIT")
                return ConsumeOutcome("REVISION_QUARANTINED", dkey, eid, digest, reason)

            # Advance captured/durable/applied watermarks ONLY for accepted, in-order events (INT-001 §2)
            self._upsert_watermark(cur, src, branch, "captured_seq", seq)
            self._upsert_watermark(cur, src, branch, "durable_seq", seq)

            cur.execute(
                """
                INSERT INTO silver_staging (
                    delivery_key, event_id, source_system, branch_id, partition_key,
                    source_sequence, source_revision, event_type,
                    effective_at_utc, recorded_at_utc, published_at_utc,
                    provenance_class, access_label, payload_digest, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    dkey,
                    eid,
                    src,
                    branch,
                    part,
                    seq,
                    rev,
                    str(event["event_type"]),
                    str(event["effective_at_utc"]),
                    str(event["recorded_at_utc"]),
                    event.get("published_at_utc"),
                    str(event.get("provenance_class", "SYNTHETIC")),
                    str(event.get("access_label", "INTERNAL")),
                    digest,
                    payload_json,
                ),
            )
            cur.execute(
                """
                INSERT INTO inbox_receipts (
                    delivery_key, event_id, source_system, branch_id, partition_key,
                    source_sequence, source_revision, payload_digest, applied_result, acknowledged_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'APPLIED', ?)
                """,
                (dkey, eid, src, branch, part, seq, rev, digest, now_utc),
            )
            cur.execute(
                """
                INSERT INTO partition_revisions (source_system, branch_id, partition_key, last_applied_revision)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(source_system, branch_id, partition_key)
                DO UPDATE SET last_applied_revision = excluded.last_applied_revision
                """,
                (src, branch, part, rev),
            )
            self._upsert_watermark(cur, src, branch, "applied_seq", seq)
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")
            raise

        if inject_crash_after_staging_before_ack:
            raise RuntimeError("INJECTED_CRASH_POINT_1_BEFORE_NATS_ACK")

        return ConsumeOutcome(
            status="APPLIED",
            delivery_key=dkey,
            event_id=eid,
            payload_digest=digest,
        )

    def _pin_batch(self, app: str, version: int, table: str, source: str, branch: str) -> bool:
        """Commit the exclusive claim before touching Delta. A retry retains its original IDs."""
        if not all((app, table, source, branch)) or type(version) is not int or version < 0:
            raise ValueError("Invalid Delta publication scope or version")
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            # Staging has one destination per source and branch. Neither side may change
            # its identity to bypass a pending pin or borrow a completed receipt.
            if self.conn.execute(
                """SELECT 1 FROM delta_publish_batches
                   WHERE (txn_app_id = ? OR (source_system = ? AND branch_id = ?))
                     AND (txn_app_id, table_name, source_system, branch_id) != (?, ?, ?, ?) LIMIT 1""",
                (app, source, branch, app, table, source, branch),
            ).fetchone():
                raise DeliveryConflict("Delta publication scope differs from the pinned stream")
            if self.conn.execute(
                "SELECT 1 FROM delta_publish_batches WHERE txn_app_id = ? AND txn_version = ?",
                (app, version),
            ).fetchone():
                return True
            ids = [r[0] for r in self.conn.execute(
                """SELECT staging_id FROM silver_staging WHERE source_system = ? AND branch_id = ?
                   AND delta_published = 0 AND pinned_txn_key IS NULL ORDER BY staging_id""",
                (source, branch),
            )]
            if not ids:
                return False
            if self.conn.execute(
                "SELECT 1 FROM delta_publish_batches WHERE txn_app_id = ? AND txn_version > ?",
                (app, version),
            ).fetchone():
                raise DeliveryConflict("Cannot pin a version behind a later batch")
            self.conn.executemany(
                "UPDATE silver_staging SET pinned_txn_key = ? WHERE staging_id = ?",
                [(f"{app}:{version}", i) for i in ids],
            )
            self.conn.execute(
                """INSERT INTO delta_publish_batches
                   (txn_app_id, txn_version, table_name, source_system, branch_id, staging_ids_json, pinned_at_utc)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (app, version, table, source, branch, json.dumps(ids), datetime.now(timezone.utc).isoformat()),
            )
            return True

    def _validate_pin(self, batch: sqlite3.Row, rows: list[dict[str, Any]]) -> None:
        if not rows or [r["staging_id"] for r in rows] != json.loads(batch["staging_ids_json"]):
            raise DeliveryConflict("Staging membership differs from the pinned batch")
        for row in rows:
            if (
                not row.pop("receipt_matches")
                or row["source_system"] != batch["source_system"] or row["branch_id"] != batch["branch_id"]
                or _digest(row["payload_json"]) != row["payload_digest"]
                or row["delta_published"] != int(batch["row_count"] is not None)
            ):
                raise DeliveryConflict("Staging differs from the durable inbox receipt")

    def _delivery_history(self, table: str) -> dict[tuple[str, int], dict[str, Any]]:
        """Include other applications writing this logical table from the same ledger."""
        history = {}
        for row in self.conn.execute(
            """SELECT l.txn_app_id, l.txn_version, l.row_count, e.proof_json FROM delta_publish_ledger l
               LEFT JOIN delta_publish_evidence e USING (txn_app_id, txn_version)
               WHERE l.table_name = ?""", (table,),
        ):
            try:
                proof = json.loads(row["proof_json"] or "")
            except json.JSONDecodeError as exc:
                raise DeliveryConflict("Missing or unreadable Delta receipt evidence") from exc
            key = row["txn_app_id"], row["txn_version"]
            if (not isinstance(proof, dict) or proof.get("status") not in ("COMMITTED", "IDEMPOTENT_SKIPPED")
                    or (proof.get("txn_app_id"), proof.get("txn_version")) != key
                    or type(proof.get("txn_version")) is not int or type(proof.get("delta_version")) is not int
                    or proof["delta_version"] < 0 or type(proof.get("row_count")) is not int
                    or proof["row_count"] != row["row_count"] or not proof.get("rows_sha256")
                    or not isinstance(proof.get("table_path"), str) or not proof["table_path"]):
                raise DeliveryConflict("Delta evidence differs from the ledger")
            history[key] = proof
        return history

    def publish_staging_to_delta_idempotent(
        self,
        *,
        txn_app_id: str,
        txn_version: int,
        table_name: str,
        source_system: str,
        branch_id: str,
        sink_commit_fn: Callable[..., Mapping[str, Any] | None],
        inject_crash_after_pin_before_sink: bool = False,
        inject_crash_after_sink_before_mark: bool = False,
    ) -> dict[str, Any]:
        """Drain earlier pins one at a time and acknowledge only an exact, readable commit."""
        import fcntl

        from lakehouse.delta.publisher import commit_delivery, verified_delivery

        if not self._pin_batch(txn_app_id, txn_version, table_name, source_system, branch_id):
            return {"status": "NO_PENDING_ROWS", "row_count": 0}
        if inject_crash_after_pin_before_sink:
            raise RuntimeError("INJECTED_CRASH_AFTER_PIN_BEFORE_SINK")

        def selected_pin() -> tuple[sqlite3.Row, list[dict[str, Any]]]:
            batch = self.conn.execute(
                """SELECT b.*, l.row_count, l.table_name AS ledger_table, e.proof_json
                   FROM delta_publish_batches b
                   LEFT JOIN delta_publish_ledger l USING (txn_app_id, txn_version)
                   LEFT JOIN delta_publish_evidence e USING (txn_app_id, txn_version)
                   WHERE b.txn_app_id = ? AND b.txn_version <= ?
                     AND (l.row_count IS NULL OR e.proof_json IS NULL OR b.txn_version = ?)
                   ORDER BY b.txn_version LIMIT 1""",
                (txn_app_id, txn_version, txn_version),
            ).fetchone()
            if batch is None:
                raise DeliveryConflict("Missing Delta pin")
            version = batch["txn_version"]
            rows = [dict(r) for r in self.conn.execute(
                f"""SELECT s.*, i.delivery_key IS NOT NULL AS receipt_matches
                    FROM silver_staging s LEFT JOIN inbox_receipts i USING ({", ".join(RECEIPT_FIELDS)})
                    WHERE s.pinned_txn_key = ? ORDER BY s.staging_id""",
                (f"{txn_app_id}:{version}",),
            )]
            return batch, rows

        # Serialize publishers across processes without keeping the SQLite writer
        # lock during Delta I/O. A process exit releases the lock, not the pin.
        with self._publish_lock.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            while True:
                rows = []
                try:
                    with self.conn:
                        self.conn.execute("BEGIN")
                        batch, rows = selected_pin()
                        version = batch["txn_version"]
                        key = (txn_app_id, version)
                        self._validate_pin(batch, rows)
                        history = self._delivery_history(table_name)
                    replay = batch["row_count"] is not None
                    if replay:
                        if (batch["row_count"] != len(rows) or batch["ledger_table"] != table_name
                                or not batch["proof_json"]):
                            raise DeliveryConflict("Ledger is missing matching Delta evidence")
                        verified_delivery(history[key], rows, *key, history=history)
                    else:
                        proof = commit_delivery(sink_commit_fn, table_name, rows, *key, history=history)
                        if inject_crash_after_sink_before_mark:
                            raise RuntimeError("INJECTED_CRASH_POINT_2_BEFORE_STAGING_MARK")

                    with self.conn:
                        self.conn.execute("BEGIN IMMEDIATE")
                        current, staged = selected_pin()
                        self._validate_pin(current, staged)
                        if batch != current or rows != staged or self._delivery_history(table_name) != history:
                            raise DeliveryConflict("Pinned deliveries or receipts changed during publication")
                        if replay:
                            return {"status": "IDEMPOTENT_ALREADY_PUBLISHED", "row_count": len(rows)}
                        self.conn.execute(
                            "UPDATE silver_staging SET delta_published = 1 WHERE pinned_txn_key = ?",
                            (f"{txn_app_id}:{version}",),
                        )
                        self.conn.execute(
                            """INSERT INTO delta_publish_ledger
                               (txn_app_id, txn_version, table_name, row_count, committed_at_utc) VALUES (?, ?, ?, ?, ?)""",
                            (*key, table_name, len(rows), datetime.now(timezone.utc).isoformat()),
                        )
                        self.conn.execute(
                            "INSERT INTO delta_publish_evidence VALUES (?, ?, ?)", (*key, json.dumps(proof))
                        )
                        # Source sequences are contiguous within each partition. Pin ownership
                        # and ordered draining ensure all earlier staging rows have receipts.
                        seq = max(r["source_sequence"] for r in rows)
                        self._upsert_watermark(self.conn.cursor(), source_system, branch_id, "published_seq", seq)
                        if version == txn_version:
                            return {"status": "PUBLISHED", "row_count": len(rows),
                                    "published_seq": self.watermarks(source_system, branch_id)["published_seq"]}
                except DeliveryConflict:
                    with self.conn:
                        self.conn.execute("BEGIN IMMEDIATE")
                        for row in rows:
                            self._quarantine(row, "DELTA_EVIDENCE_CONFLICT")
                    raise

    def watermarks(self, source_system: str, branch_id: str) -> dict[str, int]:
        row = self.conn.execute(
            "SELECT captured_seq, durable_seq, applied_seq, published_seq FROM source_watermarks WHERE source_system = ? AND branch_id = ?",
            (source_system, branch_id),
        ).fetchone()
        if row is None:
            return {"captured_seq": 0, "durable_seq": 0, "applied_seq": 0, "published_seq": 0}
        return dict(row)

    def staging_count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM silver_staging").fetchone()[0])

    def unpublished_count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM silver_staging WHERE delta_published = 0").fetchone()[0])

    def quarantine_count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM conflict_quarantine").fetchone()[0])

    def close(self) -> None:
        self.conn.close()


class FinancePostingOutboxAdapter:
    """Degraded-graceful downstream finance posting adapter preserving operational receipts during outage."""

    def __init__(self) -> None:
        self.pending_outbox: dict[str, dict[str, Any]] = {}
        self.posted_receipts: dict[str, dict[str, Any]] = {}

    def post_action_effect(
        self,
        *,
        action_receipt_id: str,
        idempotency_key: str,
        estimated_margin_effect_usd: float,
        finance_transport_fn: Callable[[Mapping[str, Any]], dict[str, Any]],
    ) -> dict[str, Any]:
        if idempotency_key in self.posted_receipts:
            return {
                "status": "IDEMPOTENT_ALREADY_POSTED",
                "finance_posting_id": self.posted_receipts[idempotency_key]["finance_posting_id"],
                "action_receipt_id": action_receipt_id,
                "deferred_outbox_depth": len(self.pending_outbox),
            }
        envelope = {
            "action_receipt_id": action_receipt_id,
            "idempotency_key": idempotency_key,
            "estimated_margin_effect_usd": float(estimated_margin_effect_usd),
        }
        try:
            resp = finance_transport_fn(envelope)
        except ConnectionError as exc:
            self.pending_outbox[idempotency_key] = {
                **envelope,
                "defer_reason": str(exc),
                "status": "DEFERRED_PENDING_RETRY",
            }
            return {
                "status": "FINANCE_POSTING_DEFERRED_OUTBOX",
                "action_receipt_id": action_receipt_id,
                "defer_reason": str(exc),
                "deferred_outbox_depth": len(self.pending_outbox),
            }
        self.pending_outbox.pop(idempotency_key, None)
        self.posted_receipts[idempotency_key] = resp
        return {
            "status": "FINANCE_POSTED",
            "finance_posting_id": str(resp["finance_posting_id"]),
            "action_receipt_id": action_receipt_id,
            "deferred_outbox_depth": len(self.pending_outbox),
        }
