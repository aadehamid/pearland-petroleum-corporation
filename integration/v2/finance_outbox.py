"""The durable finance outbox of PPC World Model v2, kept in SQLite with a write-ahead log.

Decision: ADR-0094. Property ID: ``WM2-RUN-01``.

The subledger posts an entry, and the same command puts a copy in this outbox for the finance
system downstream. The outbox is a table in the SQLite database that
``AtomicStagingInboxService`` already uses, so one file holds what came in and what must go
out. The v1 ``FinancePostingOutboxAdapter`` keeps its rows in memory and is left as it is.

The rules, each of which fails closed:

* A row is written once and never changed, except for its delivery status. Each row carries
  the SHA-256 of the row before it, so a missing or edited row breaks the chain.
* The same key with the same payload is one row. The same key with another payload is
  refused.
* Delivery goes in the order of the rows. A transient error (the connection failed or timed
  out) leaves the row ``PENDING`` and stops the run, so nothing overtakes it. Any other error,
  and an answer without a posting identifier, moves the row to ``DEAD_LETTERED`` with the
  reason.
* A checkpoint records the last row. A database that is restored without that row raises
  ``RecoveryGap``.
* A restored database may hold rows written after the checkpoint. They stay, because the
  finance system may have them already. The Branch does not count or send them until it has
  posted the same entries again, in the same order. Until then it posts no other entry.

No value here comes from the host clock.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from integration.v2.runtime_records import canonical as _canonical, named as _named, sealed as _sealed, sha256_hex as _sha256

SCHEMA = "ppc-finance-outbox/1"
TABLE = "finance_outbox_v2"
GENESIS = "0" * 64

PENDING = "PENDING"
POSTED = "POSTED"
DEAD_LETTERED = "DEAD_LETTERED"
STATUSES = (PENDING, POSTED, DEAD_LETTERED)
TRANSIENT_ERRORS = (ConnectionError, TimeoutError)

_ROW_KEYS = ("sequence", "idempotency_key", "payload_json", "payload_sha256", "previous_row_sha256", "row_sha256",
             "status", "attempts", "last_error", "finance_posting_id")
_SNAPSHOT_KEYS = {"schema", "branch_id", "rows"}


class OutboxError(ValueError):
    """The outbox refused a row or a snapshot. Nothing was written."""


class RecoveryGap(RuntimeError):
    """``RECOVERY_GAP``: the restored database does not hold the rows the checkpoint recorded."""

    code = "RECOVERY_GAP"


def row_sha256(branch_id: str, sequence: int, idempotency_key: str, payload_sha256: str, previous_row_sha256: str) -> str:
    """Return the SHA-256 that ties a row to its Branch, its place, its content and the row before it."""
    return _sha256(_canonical({
        "branch_id": branch_id, "sequence": sequence, "idempotency_key": idempotency_key,
        "payload_sha256": payload_sha256, "previous_row_sha256": previous_row_sha256,
    }))


def chain_problems(branch_id: str, rows: Any) -> list[str]:
    """Return every reason a list of rows is not an outbox this module could have written."""
    if type(rows) is not list:
        return ["rows: expected a list"]
    found, previous, keys = [], GENESIS, set()
    for index, row in enumerate(rows, 1):
        if type(row) is not dict or tuple(sorted(row)) != tuple(sorted(_ROW_KEYS)):
            return [f"row {index}: expected exactly the fields of an outbox row"]
        texts = ("idempotency_key", "payload_json", "payload_sha256", "previous_row_sha256", "row_sha256")
        if any(type(row[name]) is not str for name in texts) or type(row["sequence"]) is not int or type(row["attempts"]) is not int:
            return [f"row {index}: a field has the wrong type"]
        if row["sequence"] != index:
            found.append(f"row {index}: the sequence is not {index}")
        if not _named(row["idempotency_key"]) or row["idempotency_key"] in keys:
            found.append(f"row {index}: the key is empty or used twice")
        keys.add(row["idempotency_key"])
        try:
            payload = json.loads(row["payload_json"])
            canonical = type(payload) is dict and _canonical(payload).decode("utf-8") == row["payload_json"]
        except ValueError:
            canonical = False
        if not canonical or _sha256(row["payload_json"].encode("utf-8")) != row["payload_sha256"]:
            found.append(f"row {index}: the payload is not canonical JSON with its SHA-256")
        if row["previous_row_sha256"] != previous or row["row_sha256"] != row_sha256(
                branch_id, index, row["idempotency_key"], row["payload_sha256"], previous):
            found.append(f"row {index}: the chain is broken")
        previous = row["row_sha256"]
        posted, dead = row["status"] == POSTED, row["status"] == DEAD_LETTERED
        if row["status"] not in STATUSES or row["attempts"] < 0 or posted != _named(row["finance_posting_id"]) \
                or (not posted and row["finance_posting_id"] is not None) or (dead and not _named(row["last_error"])) \
                or (row["last_error"] is not None and type(row["last_error"]) is not str) or ((posted or dead) and row["attempts"] < 1):
            found.append(f"row {index}: the status, the attempts, the error and the posting identifier do not agree")
    return found


class FinanceOutbox:
    """The outbox rows of one Branch in a SQLite database."""

    def __init__(self, db_path: str | Path, branch_id: str):
        if not _named(branch_id):
            raise OutboxError("An outbox belongs to a named Branch")
        self.branch_id = branch_id
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), isolation_level=None, timeout=30)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=FULL")
        self.conn.execute(f"""
            CREATE TABLE IF NOT EXISTS {TABLE} (
                branch_id TEXT NOT NULL,
                sequence INTEGER NOT NULL,
                idempotency_key TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                payload_sha256 TEXT NOT NULL,
                previous_row_sha256 TEXT NOT NULL,
                row_sha256 TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('PENDING', 'POSTED', 'DEAD_LETTERED')),
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                finance_posting_id TEXT,
                PRIMARY KEY (branch_id, sequence),
                UNIQUE (branch_id, idempotency_key)
            )""")
        self.confirmed = self._last_row()["sequence"]  # the rows whose entries the journal of this Branch holds
        self._kept = 0  # a rollback deletes no row up to here

    @classmethod
    def beside(cls, inbox_service: Any, branch_id: str) -> "FinanceOutbox":
        """Open the outbox in the database of an ``AtomicStagingInboxService``."""
        return cls(inbox_service.db_path, branch_id)

    def close(self) -> None:
        self.conn.close()

    # -- reading ------------------------------------------------------------------------

    def rows(self, status: Optional[str] = None) -> list[dict[str, Any]]:
        """Return the rows of the entries this Branch holds, in order: all of them, or the ones in one delivery status."""
        return [row for row in self._all_rows() if row["sequence"] <= self.confirmed and status in (None, row["status"])]

    def rows_to_post_again(self) -> list[dict[str, Any]]:
        """Return the rows a restored database holds after the checkpoint and the Branch has not posted again yet."""
        return [row for row in self._all_rows() if row["sequence"] > self.confirmed]

    def _all_rows(self) -> list[dict[str, Any]]:
        cursor = self.conn.execute(f"SELECT {', '.join(_ROW_KEYS)} FROM {TABLE} WHERE branch_id = ? ORDER BY sequence", (self.branch_id,))
        return [dict(zip(_ROW_KEYS, row)) for row in cursor.fetchall()]

    def head(self) -> dict[str, Any]:
        """Return the place and the SHA-256 of the last row whose entry this Branch holds. A checkpoint records it."""
        rows = self.rows()
        return {"sequence": rows[-1]["sequence"], "row_sha256": rows[-1]["row_sha256"]} if rows else {"sequence": 0, "row_sha256": GENESIS}

    def row_of(self, idempotency_key: str) -> Optional[dict[str, Any]]:
        """Return the row of an entry this Branch holds, or ``None``."""
        return next((row for row in self.rows() if row["idempotency_key"] == idempotency_key), None)

    def _last_row(self) -> dict[str, Any]:
        """Return the place and the SHA-256 of the last row in the database."""
        row = self.conn.execute(
            f"SELECT sequence, row_sha256 FROM {TABLE} WHERE branch_id = ? ORDER BY sequence DESC LIMIT 1", (self.branch_id,)).fetchone()
        return {"sequence": 0, "row_sha256": GENESIS} if row is None else {"sequence": row[0], "row_sha256": row[1]}

    def counts(self) -> dict[str, int]:
        found = dict.fromkeys(STATUSES, 0)
        for row in self.rows():
            found[row["status"]] += 1
        return found

    def dead_letters(self) -> list[dict[str, Any]]:
        return self.rows(DEAD_LETTERED)

    def require_tail(self, head: Any) -> None:
        """Raise ``RecoveryGap`` when the database lacks the last row a checkpoint recorded.

        A database that holds more rows than the checkpoint is sound. ``recovered`` keeps the
        rows after the checkpoint until the Branch has posted their entries again.
        """
        if type(head) is not dict or set(head) != {"sequence", "row_sha256"} or type(head["sequence"]) is not int \
                or head["sequence"] < 0 or type(head["row_sha256"]) is not str:
            raise OutboxError("A recorded head is a sequence and a SHA-256")
        problems = chain_problems(self.branch_id, self._all_rows())
        if problems:
            raise OutboxError("; ".join(problems))
        if head["sequence"] == 0:
            if head["row_sha256"] != GENESIS:
                raise OutboxError("An empty outbox has the starting SHA-256")
            return
        row = self.conn.execute(
            f"SELECT row_sha256 FROM {TABLE} WHERE branch_id = ? AND sequence = ?", (self.branch_id, head["sequence"])).fetchone()
        if row is None:
            have = self._last_row()["sequence"]
            raise RecoveryGap(f"RECOVERY_GAP: the checkpoint recorded outbox row {head['sequence']} of Branch "
                              f"{self.branch_id}, and the restored database ends at row {have}")
        if row[0] != head["row_sha256"]:
            raise RecoveryGap(f"RECOVERY_GAP: outbox row {head['sequence']} of Branch {self.branch_id} is not the row "
                              "the checkpoint recorded")

    # -- writing ------------------------------------------------------------------------

    def enqueue(self, idempotency_key: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Add one payload for delivery and return its row. The same key and payload give the same row."""
        return self.enqueue_all([(idempotency_key, payload)])[0]

    def enqueue_all(self, items: Iterable[tuple[str, Mapping[str, Any]]]) -> list[dict[str, Any]]:
        """Add payloads in order, in one transaction, and return their rows. All of them are added, or none.

        While the database holds rows from after a checkpoint, the next new payload must be the
        one of the next such row. That row is then confirmed and not written twice.
        """
        ready = []
        for idempotency_key, payload in items:
            if not _named(idempotency_key) or type(payload) is not dict:
                raise OutboxError("An outbox row has a key and a record as its payload")
            try:
                text = _canonical(payload).decode("utf-8")
            except (TypeError, ValueError) as exc:
                raise OutboxError("The payload is not JSON data") from exc
            if json.loads(text) != payload:
                raise OutboxError("The payload does not survive its JSON form")
            ready.append((idempotency_key, text, _sha256(text.encode("utf-8"))))
        if not ready:
            return []
        rows = []
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            head, confirmed = self._last_row(), self.confirmed
            for idempotency_key, text, digest in ready:
                known = self.conn.execute(
                    f"SELECT {', '.join(_ROW_KEYS)} FROM {TABLE} WHERE branch_id = ? AND idempotency_key = ?",
                    (self.branch_id, idempotency_key)).fetchone()
                row = None if known is None else dict(zip(_ROW_KEYS, known))
                if row is not None and row["payload_sha256"] != digest:
                    raise OutboxError("The idempotency key was used for another payload")
                if confirmed < head["sequence"] and (row is None or row["sequence"] > confirmed):
                    if row is None or row["sequence"] != confirmed + 1:
                        raise OutboxError(f"The database holds outbox rows after the checkpoint. The Branch posts the entry of row "
                                          f"{confirmed + 1} again before any other new entry")
                    confirmed += 1
                elif row is None:
                    sequence = head["sequence"] + 1
                    row = {
                        "sequence": sequence, "idempotency_key": idempotency_key, "payload_json": text, "payload_sha256": digest,
                        "previous_row_sha256": head["row_sha256"],
                        "row_sha256": row_sha256(self.branch_id, sequence, idempotency_key, digest, head["row_sha256"]),
                        "status": PENDING, "attempts": 0, "last_error": None, "finance_posting_id": None,
                    }
                    self._insert(row)
                    head, confirmed = {"sequence": sequence, "row_sha256": row["row_sha256"]}, sequence
                rows.append(row)
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        self.confirmed = confirmed
        return rows

    def _insert(self, row: Mapping[str, Any]) -> None:
        self.conn.execute(
            f"INSERT INTO {TABLE} (branch_id, {', '.join(_ROW_KEYS)}) VALUES (?{', ?' * len(_ROW_KEYS)})",
            (self.branch_id, *(row[name] for name in _ROW_KEYS)))

    def deliver(self, transport: Callable[[dict[str, Any]], Any]) -> list[dict[str, Any]]:
        """Send the pending rows in order and return what happened to each row that was tried."""
        outcomes = []
        for row in self.rows(PENDING):
            request = {"idempotency_key": row["idempotency_key"], "payload_sha256": row["payload_sha256"],
                       "payload": json.loads(row["payload_json"])}
            status, error, posting = PENDING, None, None
            try:
                answer = transport(request)
                posting = answer.get("finance_posting_id") if type(answer) is dict else None
                if _named(posting):
                    status = POSTED
                else:
                    status, posting, error = DEAD_LETTERED, None, "NO_POSTING_ID: the finance system gave no posting identifier"
            except TRANSIENT_ERRORS as exc:
                error = f"TRANSIENT: {type(exc).__name__}"
            except Exception as exc:
                status, error = DEAD_LETTERED, f"NON_TRANSIENT: {type(exc).__name__}"
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                self.conn.execute(
                    f"UPDATE {TABLE} SET status = ?, attempts = attempts + 1, last_error = ?, finance_posting_id = ? "
                    "WHERE branch_id = ? AND sequence = ? AND status = 'PENDING'",
                    (status, error, posting, self.branch_id, row["sequence"]))
                self.conn.execute("COMMIT")
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            outcomes.append({"sequence": row["sequence"], "idempotency_key": row["idempotency_key"], "status": status,
                             "error": error, "finance_posting_id": posting})
            if status == PENDING:
                break
        return outcomes

    # -- snapshot -----------------------------------------------------------------------

    def snapshot_bytes(self) -> bytes:
        """Return the rows of this Branch as canonical JSON with their SHA-256."""
        payload = {"schema": SCHEMA, "branch_id": self.branch_id, "rows": self.rows()}
        return _sealed(payload)

    def state_digest(self) -> str:
        """SHA-256 of the rows without the Branch name and the chain, so a fork can be compared with its parent."""
        rows = [{name: row[name] for name in ("sequence", "idempotency_key", "payload_sha256", "status", "attempts",
                                              "last_error", "finance_posting_id")} for row in self.rows()]
        return _sha256(_canonical(rows))

    @staticmethod
    def read_snapshot(data: bytes) -> dict[str, Any]:
        """Return the Branch and the rows of a snapshot, or raise when the bytes are not one."""
        try:
            if not isinstance(data, (bytes, bytearray)):
                raise OutboxError("a snapshot is bytes")
            record = json.loads(data)
            claimed = record.pop("state_digest")
            if _canonical({**record, "state_digest": claimed}) != bytes(data) or claimed != _sha256(_canonical(record)):
                raise OutboxError("the bytes are not canonical or the digest does not match")
            if set(record) != _SNAPSHOT_KEYS or record["schema"] != SCHEMA or not _named(record["branch_id"]):
                raise OutboxError(f"expected a {SCHEMA} snapshot")
            problems = chain_problems(record["branch_id"], record["rows"])
            if problems:
                raise OutboxError("; ".join(problems))
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            raise OutboxError(f"Malformed finance-outbox snapshot: {exc}") from exc
        return record

    def _replace(self, rows: list[dict[str, Any]], kept: int = 0) -> None:
        """Write these rows in place of all others. Rows after them stay when their place is not after ``kept``."""
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            self.conn.execute(f"DELETE FROM {TABLE} WHERE branch_id = ? AND (sequence <= ? OR sequence > ?)",
                              (self.branch_id, len(rows), max(kept, len(rows))))
            for row in rows:
                self._insert(row)
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        self.confirmed, self._kept = len(rows), kept

    def restore_in_place(self, data: bytes) -> None:
        """Put the rows of this Branch back to a snapshot of this Branch, in one transaction.

        The rows a restored database held after its checkpoint stay, to be posted again.
        """
        record = self.read_snapshot(data)
        if record["branch_id"] != self.branch_id:
            raise OutboxError("The snapshot belongs to another Branch")
        rows = record["rows"]
        after = next((row for row in self._all_rows() if row["sequence"] == len(rows) + 1), None) if self._kept > len(rows) else None
        if after is not None and after["previous_row_sha256"] != (rows[-1]["row_sha256"] if rows else GENESIS):
            raise OutboxError("The rows that stay in the database do not follow the rows of the snapshot")
        self._replace(rows, self._kept)

    def adopt_fork(self, parent_snapshot: bytes) -> None:
        """Fill this Branch, which must be empty and new, with the rows of its parent's snapshot.

        The rows keep their keys, payloads and statuses. Their chain is written again for
        this Branch, because a row is tied to its Branch.
        """
        record = self.read_snapshot(parent_snapshot)
        if record["branch_id"] == self.branch_id or self._last_row()["sequence"] != 0:
            raise OutboxError("A fork takes the rows of another Branch into an empty outbox")
        previous, rows = GENESIS, []
        for row in record["rows"]:
            mine = row_sha256(self.branch_id, row["sequence"], row["idempotency_key"], row["payload_sha256"], previous)
            rows.append({**row, "previous_row_sha256": previous, "row_sha256": mine})
            previous = mine
        self._replace(rows)

    def discard_rows(self) -> None:
        """Delete every row of this Branch, to undo a fork that failed."""
        self._replace([])


def recovered(db_path: str | Path, branch_id: str, head: Optional[Mapping[str, Any]]) -> FinanceOutbox:
    """Open the outbox of a Branch after a restore and require the rows its checkpoint recorded.

    Rows after the recorded one stay in the database, and the Branch posts their entries again first.
    """
    outbox = FinanceOutbox(db_path, branch_id)
    try:
        outbox.require_tail(dict(head) if isinstance(head, Mapping) else head)
        outbox._kept, outbox.confirmed = outbox.confirmed, head["sequence"]
    except BaseException:
        outbox.close()
        raise
    return outbox
