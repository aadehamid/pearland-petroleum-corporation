#!/usr/bin/env python3
"""WP-3 Delta Lake (delta-rs) + DuckDB Read-Only Publisher, Tall KPI Store, and ReleaseManifest (ADR-0045, DATA-001).

Implements:
- Serialized single-writer idempotent delta-rs appends guarded by `_delta_log` `(txnAppId, txnVersion)` scan
  and Delta `CommitProperties` + `Transaction` metadata (intended for single-writer Dagster concurrency pool = 1
  per table per PPC-PLAN-001 WP-3)
- Read-only DuckDB views over Delta tables (never writes Delta, ADR-0045)
- EPM-aligned tall KPI facts with KPI / OPERATIONAL_METRIC / MARKET_INDICATOR measure classes and T100 decomposition links
- Deterministic SHA-256 digest-verified ReleaseManifest construction and RETRACTED (L1/X1) metadata
- NEVER reads hidden canonical world truth (enforced by physical_graph.py C5)
"""
from __future__ import annotations

import fcntl
import hashlib
import os
import json
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
from deltalake import CommitProperties, DeltaTable, Transaction, write_deltalake
from deltalake.exceptions import DeltaError

from lakehouse.delta.transactions import DeliveryConflict, commit_number, find_transaction, require_same_rows


LEGAL_MEASURE_CLASSES = ("KPI", "OPERATIONAL_METRIC", "MARKET_INDICATOR")
LEGAL_RELEASE_STATUSES = ("PUBLISHED", "SUPERSEDED", "RETRACTED")


def canonical_digest(obj: Any) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


_History = Mapping[tuple[str, int], Mapping[str, Any]]
_INTERNAL_COLUMNS = frozenset({"staging_id", "pinned_txn_key", "delta_published"})


@contextmanager
def _read_evidence():
    try:
        yield
    except (DeltaError, FileNotFoundError, pa.ArrowInvalid, json.JSONDecodeError) as exc:
        raise DeliveryConflict("Missing or unreadable Delta evidence") from exc


def _delivery_keys(rows: Sequence[Mapping[str, Any]]) -> set[str]:
    """KPI tables have no delivery keys. Movement tables need one key per row."""
    if not any("delivery_key" in row for row in rows):
        return set()
    keys = [row.get("delivery_key") for row in rows]
    if any(not isinstance(key, str) or not key.strip() for key in keys) or len(set(keys)) != len(rows):
        raise DeliveryConflict("Deliveries require distinct nonblank keys")
    return set(keys)


@_read_evidence()
def _local_commit(path: Path, app: str, version: int) -> int | None:
    logs = (
        (number, log.read_text(encoding="utf-8"))
        for log in sorted((path / "_delta_log").glob("*.json"))
        if (number := commit_number(log.name)) is not None
    )
    commit = find_transaction(logs, app, version)
    if commit is None and (path / "_delta_log").exists():
        latest = DeltaTable(str(path)).transaction_version(app)
        if latest is not None and latest >= version:
            raise DeliveryConflict("Missing Delta transaction log for an existing version")
    return commit


def _active_deliveries(table: DeltaTable, keys: set[str], *, keys_only: bool = False) -> list[dict[str, Any]]:
    return table.to_pyarrow_table(
        engine="datafusion", filters=[("delivery_key", "in", sorted(keys))],
        columns=["delivery_key"] if keys_only else None,
    ).to_pylist()


def _added_files(
    path: Path, commit: int, active: set[Path], *, marker: tuple[str, int] | None = None,
) -> list[Path]:
    """Each file in these unpartitioned tables belongs to exactly one append."""
    raw = (path / "_delta_log" / f"{commit:020d}.json").read_text(encoding="utf-8")
    if marker is not None and find_transaction([(commit, raw)], *marker) != commit:
        raise DeliveryConflict("Delta commit lacks the recorded transaction marker")
    files = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        add = json.loads(line).get("add")
        if add is None:
            continue
        file = (path / add["path"]).resolve()
        if file not in active or file.parent != path.resolve():
            raise DeliveryConflict("Delta commit references a missing or inactive data file")
        active.remove(file)
        files.append(file)
    if not files:
        raise DeliveryConflict("Delta transaction has no data files")
    return files


def _read_rows(files: Sequence[Path]) -> list[dict[str, Any]]:
    return [row for file in files for row in pq.ParquetFile(file).read().to_pylist()]


def _file_evidence(files: Sequence[Path], proof: Mapping[str, Any]) -> str:
    """Bind the verified rows to the exact file bytes. Never trust size or modification time."""
    digests = {}
    for file in files:
        with file.open("rb") as source:
            digests[file.name] = hashlib.file_digest(source, "sha256").hexdigest()
    return canonical_digest((proof["row_count"], proof["rows_sha256"], digests))


@_read_evidence()
def _committed_rows(path: Path, commit: int) -> tuple[list[dict[str, Any]], list[Path]]:
    table = DeltaTable(str(path))
    active = {Path(uri).resolve() for uri in table.file_uris()}
    files = _added_files(path, commit, active)
    rows = _read_rows(files)
    keys = _delivery_keys(rows)
    if keys:
        require_same_rows(_active_deliveries(table, keys), rows)
    return rows, files


@dataclass
class _Delivery:
    rows: Sequence[Mapping[str, Any]]
    app: str
    version: int
    path: str | None
    history: _History
    proof: dict[str, Any] | None = None


# Existing synchronous sink adapters project rows and discard the writer return.
# Capture the underlying writer's own proof within this call, isolated across workers.
_delivery: ContextVar[_Delivery | None] = ContextVar("delta_delivery", default=None)


def _project_delivery(
    records: Sequence[Mapping[str, Any]], staged_rows: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Carry the original bytes through every adapter and reject conflicting projections."""
    by_key = {row["delivery_key"]: row for row in staged_rows}
    if len(records) != len(staged_rows) or _delivery_keys(records) != by_key.keys():
        raise DeliveryConflict("Delta delivery keys do not match the pin")
    output = []
    for record in records:
        staged = by_key[record["delivery_key"]]
        if record.get("event_id") != staged["event_id"]:
            raise DeliveryConflict("Delta event differs from staging")
        payload = json.loads(staged["payload_json"])
        if not isinstance(payload, dict):
            raise DeliveryConflict("Expected an object payload for Delta delivery")
        for name, value in record.items():
            if name in _INTERNAL_COLUMNS:
                raise DeliveryConflict(f"Internal field cannot be part of a movement: {name}")
            source = staged if name in staged else payload
            # The external movement replay projects its one-field {"q": n} payload as qty.
            # A named column always takes precedence. Never mask a second quantity.
            key = "q" if name == "qty" and payload.keys() == {"q"} else name
            expected = source.get(key)
            # Existing movement adapters use float(receipt_bbl). Python compares int to
            # float exactly, so 2**53 + 1 cannot pass as its rounded double. Keep raw JSON.
            exact_float = type(expected) is int and type(value) is float and expected == value
            if key not in source or (not exact_float and canonical_digest(expected) != canonical_digest(value)):
                raise DeliveryConflict(f"Delta projection differs from staging for {name}")
        output.append(dict(record, payload_json=staged["payload_json"], payload_digest=staged["payload_digest"]))
    return output


def commit_delivery(
    sink: Callable[..., Mapping[str, Any] | None], table: str, rows: Sequence[Mapping[str, Any]],
    app: str, version: int, *, history: _History,
) -> dict[str, Any]:
    last = max((v for a, v in history if a == app), default=None)
    path = None
    if last is not None:
        previous = history[app, last]
        _receipt_rows(previous, app, last)
        path = previous["table_path"]
    delivery = _Delivery(rows, app, version, path, history)
    token = _delivery.set(delivery)
    try:
        result = sink(table_name=table, rows=[dict(r) for r in rows], txn_app_id=app, txn_version=version)
    finally:
        _delivery.reset(token)
    if delivery.proof is None or (result is not None and result != delivery.proof):
        raise DeliveryConflict("Missing or mismatched Delta commit proof")
    # The callback can perform additional work after the writer returns.
    verified_delivery(delivery.proof, rows, app, version, history=history)
    return delivery.proof


def write_delta_table_idempotent(
    table_path: str | Path,
    rows: Sequence[Mapping[str, Any]],
    *,
    txn_app_id: str,
    txn_version: int,
    mode: str = "append",
) -> dict[str, Any]:
    """Serialize the read, conditional write and readback across local PPC writers."""
    if not rows:
        raise ValueError("Cannot write an empty batch to Delta table")
    path = Path(table_path).resolve()
    delivery = _delivery.get()
    if delivery is not None:
        if (delivery.proof is not None or (txn_app_id, txn_version) != (delivery.app, delivery.version)
                or (delivery.path is not None and delivery.path != str(path))):
            raise DeliveryConflict("Writer differs from the requested Delta transaction or path")
        rows = _project_delivery(rows, delivery.rows)
    keys = _delivery_keys(rows)
    if keys and mode != "append":
        raise DeliveryConflict("Deliveries require an append-only batch")
    path.mkdir(parents=True, exist_ok=True)
    directory = os.open(path, os.O_RDONLY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        commit = _local_commit(path, txn_app_id, txn_version)
        status = "IDEMPOTENT_SKIPPED"
        if commit is None:
            if delivery is not None:
                _verify_snapshot(path, delivery.history)
            if keys and (path / "_delta_log").exists() and _active_deliveries(DeltaTable(str(path)), keys, keys_only=True):
                raise DeliveryConflict("Delivery key already committed under another transaction")
            batch = pa.Table.from_pylist([dict(r) for r in rows])
            require_same_rows(batch.to_pylist(), rows)
            props = CommitProperties(app_transactions=[Transaction(app_id=txn_app_id, version=txn_version)])
            write_deltalake(str(path), batch, mode=mode, commit_properties=props)
            commit = _local_commit(path, txn_app_id, txn_version)
            if commit is None:
                raise DeliveryConflict("Missing transaction marker after Delta write")
            status = "COMMITTED"
        committed, files = _committed_rows(path, commit)
        require_same_rows(committed, rows)
        proof = {
            "status": status,
            "table_path": str(path),
            "txn_app_id": txn_app_id,
            "txn_version": txn_version,
            "delta_version": commit,
            "row_count": len(rows),
        }
        if delivery is not None:
            proof["rows_sha256"] = canonical_digest(sorted(rows, key=lambda r: r["delivery_key"]))
            with _read_evidence():
                proof["files_sha256"] = _file_evidence(files, proof)
            delivery.proof = proof.copy()
        return proof
    finally:
        os.close(directory)


def _receipt_rows(proof: Mapping[str, Any], app: str, version: int) -> list[dict[str, Any]]:
    """Require the original transaction, data files and projected bytes to remain active."""
    if (
        not isinstance(proof, Mapping)
        or proof.get("status") not in ("COMMITTED", "IDEMPOTENT_SKIPPED")
        or proof.get("txn_app_id") != app or proof.get("txn_version") != version
        or not proof.get("table_path")
    ):
        raise DeliveryConflict("Missing or mismatched Delta commit proof")
    path = Path(proof["table_path"])
    commit = _local_commit(path, app, version)
    if commit is None or proof.get("delta_version") != commit:
        raise DeliveryConflict("No exact Delta commit for the claimed proof")
    committed, _ = _committed_rows(path, commit)
    _check_receipt_bytes(proof, committed)
    return committed


def _check_receipt_bytes(proof: Mapping[str, Any], rows: list[dict[str, Any]]) -> None:
    if (not _delivery_keys(rows) or proof.get("row_count") != len(rows)
            or proof.get("rows_sha256") != canonical_digest(sorted(rows, key=lambda r: r["delivery_key"]))):
        raise DeliveryConflict("Delta evidence differs from the original receipt")


@_read_evidence()
def _verify_snapshot(path: Path, history: _History) -> None:
    """Require all active files and commits to match the table's receipt history."""
    receipts = [(key, p) for key, p in history.items() if p.get("table_path") == str(path)]
    if not receipts and not (path / "_delta_log").exists():
        return
    table = DeltaTable(str(path))
    if table.version() + 1 != len(receipts):
        raise DeliveryConflict("Unacknowledged or missing Delta commit")
    active = {Path(uri).resolve() for uri in table.file_uris()}
    for key, proof in receipts:
        files = _added_files(path, proof["delta_version"], active, marker=key)
        if "files_sha256" not in proof:
            # Earlier receipts bind projected rows only. Keep checking those rows.
            _check_receipt_bytes(proof, _read_rows(files))
        elif proof["files_sha256"] != _file_evidence(files, proof):
            raise DeliveryConflict("Delta files differ from the verified receipt")
    if active:
        raise DeliveryConflict("Unacknowledged active files in Delta")


def verified_delivery(
    proof: Mapping[str, Any], rows: Sequence[Mapping[str, Any]], app: str, version: int, *, history: _History,
) -> None:
    committed = _receipt_rows(proof, app, version)
    require_same_rows(committed, _project_delivery(committed, rows))
    _verify_snapshot(Path(proof["table_path"]), {**history, (app, version): proof})


def query_delta_readonly_duckdb(table_path: str | Path, sql_where: str = "1=1") -> list[dict[str, Any]]:
    """Query a Delta table strictly read-only through DuckDB over delta-rs Arrow dataset (ADR-0045)."""
    dt = DeltaTable(str(table_path))
    arrow_tbl = dt.to_pyarrow_table(engine="datafusion")
    con = duckdb.connect(database=":memory:", read_only=False)
    try:
        con.register("delta_view", arrow_tbl)
        cur = con.execute(f"SELECT * FROM delta_view WHERE {sql_where}")
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        con.close()


@dataclass(frozen=True)
class KPIFactRow:
    release_id: str
    branch_id: str
    kpi_name: str
    measure_class: str  # KPI | OPERATIONAL_METRIC | MARKET_INDICATOR
    epm_artifact: str
    value: float
    unit: str
    parent_kpi: str | None
    effective_at_utc: str
    published_at_utc: str
    provenance_class: str = "DERIVED"
    access_label: str = "INTERNAL"

    def to_dict(self) -> dict[str, Any]:
        if self.measure_class not in LEGAL_MEASURE_CLASSES:
            raise ValueError(f"Illegal measure_class {self.measure_class!r}")
        return {
            "release_id": self.release_id,
            "branch_id": self.branch_id,
            "kpi_name": self.kpi_name,
            "measure_class": self.measure_class,
            "epm_artifact": self.epm_artifact,
            "value": float(self.value),
            "unit": self.unit,
            "parent_kpi": self.parent_kpi or "",
            "effective_at_utc": self.effective_at_utc,
            "published_at_utc": self.published_at_utc,
            "provenance_class": self.provenance_class,
            "access_label": self.access_label,
        }


def build_release_manifest(
    *,
    release_id: str,
    branch_id: str,
    status: str,
    published_at_utc: str,
    cutoff_utc: str,
    delta_tables: Mapping[str, int],
    kpi_rows: Sequence[Mapping[str, Any]],
    supersedes_release_id: str | None = None,
    retraction_reason: str | None = None,
    created_at_utc: str | None = None,
) -> dict[str, Any]:
    """Construct a deterministic SHA-256 digest-verified ReleaseManifest for PUBLISHED / SUPERSEDED / RETRACTED."""
    if status not in LEGAL_RELEASE_STATUSES:
        raise ValueError(f"Invalid release status: {status!r}")
    if status == "RETRACTED" and not retraction_reason:
        raise ValueError("RETRACTED release requires explicit retraction_reason (DATA-001 §2 L1/X1)")

    body = {
        "schema_version": "1.0.0",
        "release_id": release_id,
        "branch_id": branch_id,
        "status": status,
        "published_at_utc": published_at_utc,
        "cutoff_utc": cutoff_utc,
        "supersedes_release_id": supersedes_release_id,
        "retraction_reason": retraction_reason,
        "delta_table_versions": dict(sorted(delta_tables.items())),
        "kpi_row_count": len(kpi_rows),
        "kpi_rows_digest": canonical_digest(list(kpi_rows)),
        "provenance_class": "DERIVED",
        "created_at_utc": created_at_utc if created_at_utc is not None else published_at_utc,
    }
    body["manifest_sha256"] = canonical_digest(body)
    return body
