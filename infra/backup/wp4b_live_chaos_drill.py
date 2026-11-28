#!/usr/bin/env python3
"""WP-4B Real-Writer Chaos, Restore, and Local Compose Multi-Store Smoke Qualification (R4 prep, SEM-OT-08, ADR-0052, ADR-0062).

Provides two explicit execution modes:
1. `run_wp4b_offline_chaos_drill()` — runs offline in CI with zero Docker/network dependency against
   the real WP-2 transactional outbox (`source-systems/refinery/outbox_store.py`), real WP-2/WP-3
   atomic staging inbox (`integration/outbox_inbox_service.py`) reading actual `inbox_receipts`
   rows, real WP-3 idempotent Delta writer and DuckDB reader (`lakehouse/delta/publisher.py`),
   real RECOVERY_GAP checker, and real R2 op budget checker across BOTH:
   - Crash Point 1 (`inject_crash_after_staging_before_ack=True` -> redelivery `IDEMPOTENT_DUPLICATE`)
   - Crash Point 2 (`inject_crash_after_sink_before_mark=True` -> Delta already committed before
     inbox mark -> retry deduplicates via `txnAppId`/`txnVersion` with zero duplicate Delta rows)
2. `run_wp4b_live_compose_drill()` — executes a live qualification drill against the running local
   Docker Compose parity stack (`postgres`, `mysql`, `neo4j`, `nats`, `mosquitto`, `otel-collector`),
   reading credentials from `PPC_*` env vars (never embedding passwords in CLI arguments),
   restoring Postgres inside `--single-transaction`, verifying MySQL `binlog_format=ROW`, running
   role-filtered unbounded `[*1..]` openCypher parity on live Neo4j Community against
   `apps/relate-wasm` and live Node `@relate/relate-wasm`, and—when `--r2-standard-env` is
   provided—executing real Cloudflare R2 upload/download/restore round-trips across PostgreSQL,
   MySQL, SQLite, and offline `neo4j-admin database dump` / `load` plus negative HTTP 403
   hidden-bucket isolation checks. Without `--r2-standard-env`, operations stay branch/table-scoped;
   with `--r2-standard-env`, the offline `neo4j-admin database load --overwrite-destination=true`
   step stops Neo4j and overwrites the Compose `neo4j` database volume. All test tables, branch
   nodes, and `_probe/` R2 objects are cleaned up in `finally` blocks.

Scope honesty note:
This drill proves real-writer chaos idempotency, per-store local and live Cloudflare R2 logical
dump/file backup/restore mechanics (PostgreSQL `pg_dump`, MySQL `mysqldump`, SQLite online backup,
and offline Neo4j `neo4j-admin` dump/load plus deterministic branch projection rebuild), negative
hidden-bucket isolation, and live Neo4j-vs-Relate-WASM Cypher parity on synthetic local volumes
(`qualification_verdict: "DRAFT"`). Full `R4` gate closure (`PPC-PLAN-001`, `ADR-0064`) still
requires R2-backed PostgreSQL WAL, MySQL binlog, Litestream 60-second sync, and `neo4j-admin dump`
verified at Slice 1 data volumes (`<= 5 GB` compressed) plus an owner-approved PR sign-off from
Hamid Adesokan.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from automation.offline_agent import redact_otel_attributes
from graph.neo4j.projection_loader import validate_and_project_rdf_to_cypher
from infra.backup.r2_op_budget_check import evaluate_r2_op_budget
from infra.backup.recovery_gap_checker import check_recovery_gaps
from lakehouse.delta.publisher import query_delta_readonly_duckdb, write_delta_table_idempotent

INFRA_DIR = REPO_ROOT / "infra"
_SAFE_CYPHER_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


_REDACT_R2_ENDPOINT_RE = re.compile(r"https?://[^\s\"']*r2\.cloudflarestorage\.com[^\s\"']*", re.IGNORECASE)
_REDACT_SECRET_KV_RE = re.compile(
    r"(?i)\b(R2_SECRET_ACCESS_KEY|AWS_SECRET_ACCESS_KEY|R2_ACCESS_KEY_ID|MYSQL_PWD|Authorization)\s*[:=]\s*\S+"
)


def _sanitize_error_message(message: str) -> str:
    """Redact R2 endpoint URLs (which embed Cloudflare account IDs) and credential strings from errors."""
    cleaned = _REDACT_R2_ENDPOINT_RE.sub("[REDACTED_R2_ENDPOINT]", message)
    cleaned = _REDACT_SECRET_KV_RE.sub(r"\1=[REDACTED]", cleaned)
    return cleaned


def _cypher_ident(name: str) -> str:
    if not _SAFE_CYPHER_IDENT.fullmatch(name):
        raise ValueError(f"Unsafe Cypher identifier: {name!r}")
    return name


def _load_module(mod_name: str, rel_path: str) -> Any:
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    path = REPO_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {mod_name} from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _canonical_sha256(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _git_head_state() -> tuple[str, bool]:
    try:
        sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True).strip()
        dirty = bool(
            subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"], cwd=REPO_ROOT, text=True).strip()
        )
        return sha, dirty
    except Exception:
        return "unknown", True


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: float = 15.0,
) -> tuple[int, Any]:
    req_headers = {"Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        req_headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
        return resp.status, (json.loads(raw) if raw.strip() else {})


def _compose_cmd(compose_dir: Path, *args: str) -> list[str]:
    return ["docker", "compose", "-f", str(compose_dir / "docker-compose.yml"), *args]


def _run_compose(
    compose_dir: Path,
    args: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    input_text: str | None = None,
    timeout: float = 120.0,
) -> subprocess.CompletedProcess[str]:
    proc_env = dict(os.environ)
    if env:
        proc_env.update(env)
    return subprocess.run(
        _compose_cmd(compose_dir, *args),
        cwd=compose_dir,
        env=proc_env,
        input=input_text,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=True,
    )


def _run_compose_bytes(
    compose_dir: Path,
    args: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    input_bytes: bytes | None = None,
    timeout: float = 180.0,
) -> subprocess.CompletedProcess[bytes]:
    proc_env = dict(os.environ)
    if env:
        proc_env.update(env)
    return subprocess.run(
        _compose_cmd(compose_dir, *args),
        cwd=compose_dir,
        env=proc_env,
        input=input_bytes,
        capture_output=True,
        timeout=timeout,
        check=True,
    )


def _collect_runtime_versions(compose_dir: Path, compose_env: Mapping[str, str]) -> dict[str, str | None]:
    """Capture exact runtime versions for Neo4j, Postgres, MySQL, Node, and @relate/relate-wasm."""
    versions: dict[str, str | None] = {
        "neo4j_version": None,
        "postgres_version": None,
        "mysql_version": None,
        "node_version": None,
        "relate_wasm_version": None,
    }
    for key, cmd in (
        ("neo4j_version", ["exec", "-T", "neo4j", "neo4j", "--version"]),
        ("postgres_version", ["exec", "-T", "postgres", "psql", "--version"]),
        ("mysql_version", ["exec", "-T", "mysql", "mysql", "--version"]),
    ):
        try:
            versions[key] = _run_compose(compose_dir, cmd, env=compose_env, timeout=30.0).stdout.strip()
        except Exception:
            versions[key] = None
    if shutil.which("node") is not None:
        try:
            versions["node_version"] = subprocess.check_output(["node", "--version"], text=True, timeout=10.0).strip()
        except Exception:
            versions["node_version"] = None
    pkg_json = REPO_ROOT / "apps" / "web" / "node_modules" / "@relate" / "relate-wasm" / "package.json"
    if pkg_json.is_file():
        try:
            versions["relate_wasm_version"] = str(json.loads(pkg_json.read_text(encoding="utf-8")).get("version"))
        except Exception:
            versions["relate_wasm_version"] = None
    return versions


def _wait_for_neo4j_http(neo4j_url: str, auth_header: str, *, timeout_seconds: float = 90.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            _neo4j_tx_commit(neo4j_url, auth_header, [{"statement": "RETURN 1 AS ok"}])
            return
        except Exception:
            time.sleep(1.0)
    raise RuntimeError(f"Neo4j HTTP endpoint at {neo4j_url} did not become ready within {timeout_seconds}s")


def _r2_roundtrip_bytes(s3_client: Any, bucket: str, key: str, payload: bytes) -> tuple[bytes, dict[str, Any]]:
    """Upload payload bytes to Cloudflare R2, read back, and verify exact SHA-256 match."""
    up_sha = hashlib.sha256(payload).hexdigest()
    t0 = time.monotonic()
    put_resp = s3_client.put_object(Bucket=bucket, Key=key, Body=payload)
    got = s3_client.get_object(Bucket=bucket, Key=key)["Body"].read()
    elapsed = time.monotonic() - t0
    down_sha = hashlib.sha256(got).hexdigest()
    if down_sha != up_sha:
        raise RuntimeError(f"R2 round-trip SHA-256 mismatch for {key}: {up_sha} != {down_sha}")
    return got, {
        "key": key,
        "size_bytes": len(payload),
        "upload_sha256": up_sha,
        "download_sha256": down_sha,
        "etag": str(put_resp.get("ETag", "")).strip('"'),
        "sha256_equal": True,
        "roundtrip_seconds": round(elapsed, 3),
    }


def _neo4j_tx_commit(
    http_url: str,
    auth_header: str,
    statements: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    status, body = _http_json(
        f"{http_url.rstrip('/')}/db/neo4j/tx/commit",
        method="POST",
        payload={"statements": list(statements)},
        headers={"Authorization": auth_header},
        timeout=30.0,
    )
    if status != 200:
        raise RuntimeError(f"Neo4j HTTP tx failed with status {status}")
    errors = body.get("errors") or []
    if errors:
        raise RuntimeError(f"Neo4j Cypher error: {errors}")
    return body


def _read_inbox_receipts(inbox: Any) -> list[dict[str, Any]]:
    """Read authoritative applied InboxReceipt rows directly from the inbox database."""
    rows = inbox.conn.execute(
        """
        SELECT source_system, branch_id, partition_key, source_sequence, delivery_key, payload_digest
        FROM inbox_receipts
        ORDER BY source_system, branch_id, partition_key, source_sequence
        """
    ).fetchall()
    return [
        {
            "source_system": str(r["source_system"]),
            "branch_id": str(r["branch_id"]),
            "partition_key": str(r["partition_key"]),
            "source_sequence": int(r["source_sequence"]),
            "delivery_key": str(r["delivery_key"]),
            "payload_digest": str(r["payload_digest"]),
        }
        for r in rows
    ]


def _run_relate_wasm_node_parity(
    seed_stmts: Sequence[str],
    cypher_query: str,
) -> list[dict[str, str]] | None:
    """When apps/web/node_modules/@relate/relate-wasm is installed locally, run the same Cypher in Node WASM."""
    wasm_path = REPO_ROOT / "apps" / "web" / "node_modules" / "@relate" / "relate-wasm" / "relate_bg.wasm"
    if not wasm_path.is_file() or shutil.which("node") is None:
        return None
    script = """
import fs from "node:fs";
import { initSync, RelateDb } from "@relate/relate-wasm";
const input = JSON.parse(fs.readFileSync(0, "utf-8"));
initSync({ module: fs.readFileSync(input.wasmPath) });
const db = new RelateDb();
try {
  const seed = input.seedStatements.map((s) => s + ";").join("\\n");
  for (const raw of db.executeScript(seed, null)) {
    const env = JSON.parse(raw);
    if (env.error) throw new Error(env.error);
  }
  const out = JSON.parse(db.execute(input.query, null));
  if (out.error) throw new Error(out.error);
  console.log(JSON.stringify(out.rows.map((r) => ({ id: String(r.id), badge: String(r.badge) }))));
} finally {
  db.free();
}
"""
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=REPO_ROOT / "apps" / "web",
        input=json.dumps({"wasmPath": str(wasm_path), "seedStatements": list(seed_stmts), "query": cypher_query}),
        capture_output=True,
        text=True,
        timeout=30.0,
        check=True,
    )
    return [{"id": str(r["id"]), "badge": str(r["badge"])} for r in json.loads(proc.stdout.strip())]


def run_wp4b_offline_chaos_drill(
    work_dir: str | Path | None = None,
    *,
    sqlite_backup_roundtrip_fn: Callable[[bytes], bytes] | None = None,
) -> dict[str, Any]:
    """Run offline WP-4B Crash Point 1 + Crash Point 2 (post-Delta) + corruption/restore + real-inbox RECOVERY_GAP drill."""
    outbox_mod = _load_module("ppc_wp4b_outbox", "source-systems/refinery/outbox_store.py")
    from integration.outbox_inbox_service import AtomicStagingInboxService

    tmp_ctx = tempfile.TemporaryDirectory(prefix="ppc-wp4b-offline-") if work_dir is None else None
    root = Path(tmp_ctx.name) if tmp_ctx is not None else Path(work_dir)
    root.mkdir(parents=True, exist_ok=True)
    try:
        src_db = root / "refinery_src.sqlite3"
        src_backup = root / "refinery_src.backup.sqlite3"
        inbox_db = root / "silver_inbox.sqlite3"
        delta_dir = root / "delta" / "wp4b_events"
        r2_raw_log = root / "r2_raw_events.jsonl"

        src_store = outbox_mod.TransactionalOutboxSourceStore(src_db, "refinery_sqlite")
        inbox = AtomicStagingInboxService(inbox_db)
        try:
            ev1 = src_store.commit_with_outbox(
                branch_id="scn-a-baseline",
                partition_key="unit:4B",
                source_tx_id="TX-WP4B-01",
                event_id="EVT-WP4B-01",
                delivery_key="refinery_sqlite:scn-a-baseline:unit:4B:rev1",
                native_entity_key="4B",
                source_revision=1,
                event_type="HCU_COMPRESSOR_DERATE",
                effective_at_utc="2026-06-15T08:10:00Z",
                recorded_at_utc="2026-06-15T08:10:05Z",
                payload={"unit": "4B", "compressor_circ_fraction": 0.75},
            )
            ev2 = src_store.commit_with_outbox(
                branch_id="scn-a-baseline",
                partition_key="unit:4B",
                source_tx_id="TX-WP4B-02",
                event_id="EVT-WP4B-02",
                delivery_key="refinery_sqlite:scn-a-baseline:unit:4B:rev2",
                native_entity_key="4B",
                source_revision=2,
                event_type="HCU_FEED_SETPOINT",
                effective_at_utc="2026-06-15T08:40:00Z",
                recorded_at_utc="2026-06-15T08:40:02Z",
                payload={"unit": "4B", "requested_feed_bbl_per_day": 28500.0},
            )

            # Online SQLite backup snapshot + independent raw-event high-water log
            bcon = sqlite3.connect(str(src_backup))
            src_store.conn.backup(bcon)
            bcon.close()

            pending = [asdict(e) for e in src_store.fetch_pending_outbox()]
            for row in pending:
                row["published_at_utc"] = "2026-06-15T08:41:00Z"
            r2_raw_log.write_text(
                "\n".join(json.dumps(r, sort_keys=True) for r in pending) + "\n",
                encoding="utf-8",
            )
            pre_outbox_sha = _canonical_sha256(pending)

            # Crash Point 1: real crash AFTER Silver staging + InboxReceipt commit and BEFORE ack
            cp1_crash_caught = False
            try:
                inbox.consume_event(pending[0], inject_crash_after_staging_before_ack=True)
            except RuntimeError:
                cp1_crash_caught = True
            # Redeliver exact ev1 after Crash Point 1 -> MUST be IDEMPOTENT_DUPLICATE
            cp1_redeliver = inbox.consume_event(pending[0])
            cp1_second = inbox.consume_event(pending[1])

            # Crash Point 2: real crash AFTER Delta sink commit and BEFORE inbox marks rows published!
            sink_invocations = {"count": 0}

            def _real_delta_sink(*, table_name: str, rows: list[dict[str, Any]], txn_app_id: str, txn_version: int) -> None:
                _ = table_name
                sink_invocations["count"] += 1
                drows = [
                    {
                        "delivery_key": str(r["delivery_key"]),
                        "event_id": str(r["event_id"]),
                        "branch_id": str(r["branch_id"]),
                        "source_sequence": int(r["source_sequence"]),
                        "event_type": str(r["event_type"]),
                    }
                    for r in rows
                ]
                write_delta_table_idempotent(delta_dir, drows, txn_app_id=txn_app_id, txn_version=txn_version)

            cp2_post_delta_crash_caught = False
            try:
                inbox.publish_staging_to_delta_idempotent(
                    txn_app_id="wp4b_chaos_events",
                    txn_version=1,
                    table_name="wp4b_events",
                    source_system="refinery_sqlite",
                    branch_id="scn-a-baseline",
                    sink_commit_fn=_real_delta_sink,
                    inject_crash_after_sink_before_mark=True,
                )
            except RuntimeError:
                cp2_post_delta_crash_caught = True

            # Retry after Crash Point 2: calls Delta sink a 2nd time with same (txn_app_id, txn_version)
            # -> Delta deduplicates cleanly and inbox marks batch published; 3rd call hits ledger
            cp2_recovered = inbox.publish_staging_to_delta_idempotent(
                txn_app_id="wp4b_chaos_events",
                txn_version=1,
                table_name="wp4b_events",
                source_system="refinery_sqlite",
                branch_id="scn-a-baseline",
                sink_commit_fn=_real_delta_sink,
            )
            cp2_ledger_hit = inbox.publish_staging_to_delta_idempotent(
                txn_app_id="wp4b_chaos_events",
                txn_version=1,
                table_name="wp4b_events",
                source_system="refinery_sqlite",
                branch_id="scn-a-baseline",
                sink_commit_fn=_real_delta_sink,
            )
            delta_rows = sorted(
                query_delta_readonly_duckdb(delta_dir),
                key=lambda r: int(r["source_sequence"]),
            )

            # Read ACTUAL applied inbox_receipts from inbox DB (never copied from outbox!)
            actual_inbox_rows = _read_inbox_receipts(inbox)
            inbox_positions = {
                f"{r['source_system']}:{r['branch_id']}:{r['partition_key']}": max(
                    int(x["source_sequence"])
                    for x in actual_inbox_rows
                    if (x["source_system"], x["branch_id"], x["partition_key"])
                    == (r["source_system"], r["branch_id"], r["partition_key"])
                )
                for r in actual_inbox_rows
            }

            r2_hw: dict[tuple[str, str, str], int] = {}
            for line in r2_raw_log.read_text(encoding="utf-8").splitlines():
                item = json.loads(line)
                sk = (str(item["source_system"]), str(item["branch_id"]), str(item["partition_key"]))
                r2_hw[sk] = max(r2_hw.get(sk, 0), int(item["source_sequence"]))

            # Negative RECOVERY_GAP check: dropped outbox tail vs real inbox + independent raw log
            gap_negative = check_recovery_gaps(pending[:1], actual_inbox_rows, r2_raw_high_water=r2_hw)

            # Catastrophic SQLite corruption + timed restore + hash parity + CLEAN gap verification
            src_store.close()
            src_db.write_bytes(b"WP4B_CORRUPTED_SECTORS_" * 64)
            for ext in ("-wal", "-shm"):
                p = Path(f"{src_db}{ext}")
                if p.exists():
                    p.unlink()

            t0 = time.monotonic()
            if sqlite_backup_roundtrip_fn is not None:
                restored_bytes = sqlite_backup_roundtrip_fn(src_backup.read_bytes())
                src_db.write_bytes(restored_bytes)
            else:
                shutil.copy2(src_backup, src_db)
            restored_store = outbox_mod.TransactionalOutboxSourceStore(src_db, "refinery_sqlite")
            try:
                restored_rows = [asdict(e) for e in restored_store.fetch_pending_outbox()]
                for row in restored_rows:
                    row["published_at_utc"] = "2026-06-15T08:41:00Z"
                post_outbox_sha = _canonical_sha256(restored_rows)
                gap_clean = check_recovery_gaps(restored_rows, actual_inbox_rows, r2_raw_high_water=r2_hw)
            finally:
                restored_store.close()
            rto_seconds = time.monotonic() - t0
        finally:
            try:
                src_store.close()
            except Exception:
                pass
            inbox.close()

        r2_budget = evaluate_r2_op_budget()
        passed = (
            cp1_crash_caught
            and cp1_redeliver.status == "IDEMPOTENT_DUPLICATE"
            and cp1_second.status == "APPLIED"
            and cp2_post_delta_crash_caught
            and sink_invocations["count"] == 2
            and cp2_recovered["status"] == "PUBLISHED"
            and cp2_ledger_hit["status"] == "IDEMPOTENT_ALREADY_PUBLISHED"
            and len(delta_rows) == 2
            and len(actual_inbox_rows) == 2
            and gap_negative["status"] == "RECOVERY_GAP"
            and gap_clean["status"] == "CLEAN"
            and pre_outbox_sha == post_outbox_sha
            and r2_budget["status"] == "PASSED"
            and rto_seconds <= 3600.0
        )

        manifest = {
            "backup_id": "BKP-WP4B-OFFLINE-001",
            "created_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "branch_id": "scn-a-baseline",
            "environment": "offline-ci-real-writer-chaos-drill",
            "world_checkpoint_id": "CKPT-SCN-A-0840",
            "outbox_positions": {"refinery_sqlite:scn-a-baseline:unit:4B": int(ev2.source_sequence)},
            "inbox_positions": inbox_positions,
            "table_manifests": {"wp4b_events": {"row_count": len(delta_rows), "sha256": _canonical_sha256(delta_rows)}},
            "graph_rebuild_boundary": "SCN-A-REL-1",
            "object_hashes": {
                "pre_restore_outbox_sha256": pre_outbox_sha,
                "post_restore_outbox_sha256": post_outbox_sha,
            },
            "restore_test": {
                "status": "PASSED" if passed else "FAILED",
                "elapsed_seconds": round(rto_seconds, 6),
                "rto_budget_seconds": 3600.0,
            },
        }
        report = {
            "drill_mode": "OFFLINE_REAL_WRITER_CHAOS",
            "provenance_class": "SYNTHETIC",
            "crash_point_1": {
                "crash_after_staging_before_ack_simulated": cp1_crash_caught,
                "redelivery_status": cp1_redeliver.status,
                "second_event_status": cp1_second.status,
                "event_ids": [ev1.event_id, ev2.event_id],
            },
            "crash_point_2": {
                "crash_after_delta_commit_before_mark_simulated": cp2_post_delta_crash_caught,
                "delta_sink_invocations": sink_invocations["count"],
                "recovered_publish_status": cp2_recovered["status"],
                "ledger_retry_status": cp2_ledger_hit["status"],
                "delta_row_count": len(delta_rows),
            },
            "recovery_gap": {
                "inbox_rows_read_from_db": len(actual_inbox_rows),
                "negative_injected_status": gap_negative["status"],
                "negative_gap_kinds": sorted({g["kind"] for g in gap_negative["gaps"]}),
                "post_restore_status": gap_clean["status"],
            },
            "sqlite_restore": {
                "pre_restore_sha256": pre_outbox_sha,
                "post_restore_sha256": post_outbox_sha,
                "hash_equal": pre_outbox_sha == post_outbox_sha,
                "elapsed_seconds": round(rto_seconds, 6),
            },
            "r2_op_budget": {
                "status": r2_budget["status"],
                "utilization_pct": r2_budget["utilization_pct"],
                "total_monthly_class_a_ops": r2_budget["total_monthly_class_a_ops"],
            },
            "backup_manifest": manifest,
            "status": "PASSED" if passed else "FAILED",
        }
        report["evidence_sha256"] = _canonical_sha256(report)
        return report
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def _compose_credentials_from_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    src = os.environ if env is None else env
    return {
        "pg_user": src.get("PPC_POSTGRES_USER", "ppc_dev"),
        "pg_db": src.get("PPC_POSTGRES_DB", "ppc"),
        "mysql_user": src.get("PPC_MYSQL_USER", "ppc_logistics"),
        "mysql_password": src.get("PPC_MYSQL_PASSWORD", "ppc_logistics_change_me"),
        "mysql_db": src.get("PPC_MYSQL_DATABASE", "logistics"),
        "neo4j_auth": src.get("PPC_NEO4J_AUTH", "neo4j/ppc_neo4j_change_me"),
    }


def _parse_mysql_binlog_row(raw_output: str) -> bool:
    for line in raw_output.splitlines():
        parts = line.strip().split("\t")
        if len(parts) == 2 and parts[0] == "binlog_format" and parts[1].upper() == "ROW":
            return True
    return False


def run_wp4b_live_compose_drill(
    *,
    compose_dir: str | Path = INFRA_DIR,
    postgres_port: int = 5432,
    mysql_port: int = 3306,
    neo4j_http_port: int = 7474,
    nats_monitor_port: int = 8222,
    otel_http_port: int = 4318,
    otel_health_port: int = 13133,
    r2_standard_env_path: str | Path | None = None,
    r2_hidden_env_path: str | Path | None = None,
    require_wasm_parity: bool = True,
) -> dict[str, Any]:
    """Execute branch/table-scoped live local Docker Compose (+ optional live R2) qualification and Neo4j parity."""
    cdir = Path(compose_dir)
    creds = _compose_credentials_from_env()
    drill_branch = "wp4b-live-drill"
    compose_env = {
        "PPC_POSTGRES_PORT": str(postgres_port),
        "PPC_MYSQL_PORT": str(mysql_port),
        "PPC_NEO4J_HTTP_PORT": str(neo4j_http_port),
        "PPC_NATS_MONITOR_PORT": str(nats_monitor_port),
        "PPC_OTEL_HTTP_PORT": str(otel_http_port),
        "PPC_OTEL_HEALTH_PORT": str(otel_health_port),
        # Passed via env (never argv) so `docker compose exec -e MYSQL_PWD` never leaks into tracebacks
        "MYSQL_PWD": creds["mysql_password"],
    }

    neo4j_url = f"http://127.0.0.1:{neo4j_http_port}"
    neo4j_user, _, neo4j_pass = creds["neo4j_auth"].partition("/")
    neo4j_auth_hdr = "Basic " + base64.b64encode(f"{neo4j_user}:{neo4j_pass}".encode("utf-8")).decode("ascii")

    r2_s3 = None
    r2_bucket = None
    r2_prefix = None
    r2_artifacts: dict[str, Any] = {}
    r2_hidden_checks: list[dict[str, Any]] = []
    if r2_standard_env_path is not None:
        from botocore.exceptions import ClientError
        from lakehouse.delta.wp0_probes import _assert_access_denied, delete_r2_prefix, load_env_file, make_s3_client

        std_env = load_env_file(r2_standard_env_path)
        r2_s3 = make_s3_client(std_env)
        r2_bucket = std_env["R2_BUCKET"]
        r2_prefix = f"_probe/wp4b_r2_{uuid.uuid4().hex[:12]}"
        if r2_hidden_env_path is not None:
            hid_env = load_env_file(r2_hidden_env_path)
            hid_bucket = hid_env["R2_BUCKET"]
            for op_name, fn in (
                (
                    "standard_token_list_hidden_bucket",
                    lambda: r2_s3.list_objects_v2(Bucket=hid_bucket, Prefix="evaluation/hidden/", MaxKeys=1),
                ),
                (
                    "standard_token_get_hidden_bucket",
                    lambda: r2_s3.get_object(Bucket=hid_bucket, Key="evaluation/hidden/_probe/nonexistent.txt"),
                ),
                (
                    "standard_token_put_hidden_bucket",
                    lambda: r2_s3.put_object(
                        Bucket=hid_bucket,
                        Key=f"evaluation/hidden/_probe/wp4b_denied_{uuid.uuid4().hex[:8]}.txt",
                        Body=b"denied",
                    ),
                ),
            ):
                try:
                    fn()
                    raise AssertionError(f"Expected HTTP 403 AccessDenied for {op_name}")
                except ClientError as exc:
                    r2_hidden_checks.append(_assert_access_denied(exc, op_name))

    runtime_versions = _collect_runtime_versions(cdir, compose_env)
    t_drill_start = time.monotonic()
    try:
        # 1. Real SQLite + Outbox + Inbox + Delta Crash Point 1 & 2 chaos drill (with R2 roundtrip if enabled)
        sqlite_rt = None
        if r2_s3 is not None and r2_bucket is not None and r2_prefix is not None:
            def _sqlite_r2_roundtrip(raw_bytes: bytes) -> bytes:
                got, meta = _r2_roundtrip_bytes(r2_s3, r2_bucket, f"{r2_prefix}/sqlite_outbox.sqlite3", raw_bytes)
                r2_artifacts["sqlite_backup"] = meta
                return got
            sqlite_rt = _sqlite_r2_roundtrip
        offline_part = run_wp4b_offline_chaos_drill(sqlite_backup_roundtrip_fn=sqlite_rt)

        # 2. PostgreSQL table-scoped seed -> pg_dump (-t drill tables only) -> DROP -> single-tx restore
        pg_seed_sql = """
        CREATE TABLE IF NOT EXISTS silver_staging.wp4b_inbox_receipts (
            delivery_key TEXT PRIMARY KEY,
            branch_id TEXT NOT NULL,
            source_sequence INTEGER NOT NULL,
            payload_digest TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ctrm.wp4b_orders (
            order_id TEXT PRIMARY KEY,
            branch_id TEXT NOT NULL,
            volume_bbl NUMERIC NOT NULL
        );
        TRUNCATE silver_staging.wp4b_inbox_receipts, ctrm.wp4b_orders;
        INSERT INTO silver_staging.wp4b_inbox_receipts VALUES
            ('refinery_sqlite:wp4b-live-drill:unit:4B:rev1', 'wp4b-live-drill', 1, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'),
            ('refinery_sqlite:wp4b-live-drill:unit:4B:rev2', 'wp4b-live-drill', 2, 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb');
        INSERT INTO ctrm.wp4b_orders VALUES ('ORD-WP4B-01', 'wp4b-live-drill', 18000);
        """
        _run_compose(
            cdir,
            ["exec", "-T", "postgres", "psql", "-v", "ON_ERROR_STOP=1", "-U", creds["pg_user"], "-d", creds["pg_db"]],
            env=compose_env,
            input_text=pg_seed_sql,
        )

        pg_query_sql = (
            "SELECT delivery_key, branch_id, source_sequence, payload_digest FROM silver_staging.wp4b_inbox_receipts ORDER BY delivery_key; "
            "SELECT order_id, branch_id, volume_bbl FROM ctrm.wp4b_orders ORDER BY order_id;"
        )
        pg_pre = _run_compose(
            cdir,
            ["exec", "-T", "postgres", "psql", "-At", "-U", creds["pg_user"], "-d", creds["pg_db"], "-c", pg_query_sql],
            env=compose_env,
        ).stdout
        pg_pre_sha = hashlib.sha256(pg_pre.encode("utf-8")).hexdigest()

        # Table-scoped dump only: never drops or alters unrelated schemas/tables
        pg_dump = _run_compose(
            cdir,
            [
                "exec",
                "-T",
                "postgres",
                "pg_dump",
                "-U",
                creds["pg_user"],
                "-d",
                creds["pg_db"],
                "-t",
                "silver_staging.wp4b_inbox_receipts",
                "-t",
                "ctrm.wp4b_orders",
                "--clean",
                "--if-exists",
            ],
            env=compose_env,
        ).stdout

        pg_dump_restore_input = pg_dump
        if r2_s3 is not None and r2_bucket is not None and r2_prefix is not None:
            pg_got, pg_meta = _r2_roundtrip_bytes(
                r2_s3, r2_bucket, f"{r2_prefix}/postgres_tables.sql", pg_dump.encode("utf-8")
            )
            r2_artifacts["postgres_dump"] = pg_meta
            pg_dump_restore_input = pg_got.decode("utf-8")

        _run_compose(
            cdir,
            [
                "exec",
                "-T",
                "postgres",
                "psql",
                "-v",
                "ON_ERROR_STOP=1",
                "-U",
                creds["pg_user"],
                "-d",
                creds["pg_db"],
                "-c",
                "DROP TABLE silver_staging.wp4b_inbox_receipts; DROP TABLE ctrm.wp4b_orders;",
            ],
            env=compose_env,
        )
        t_pg = time.monotonic()
        _run_compose(
            cdir,
            [
                "exec",
                "-T",
                "postgres",
                "psql",
                "--single-transaction",
                "-v",
                "ON_ERROR_STOP=1",
                "-U",
                creds["pg_user"],
                "-d",
                creds["pg_db"],
            ],
            env=compose_env,
            input_text=pg_dump_restore_input,
        )
        pg_rto = time.monotonic() - t_pg
        pg_post = _run_compose(
            cdir,
            ["exec", "-T", "postgres", "psql", "-At", "-U", creds["pg_user"], "-d", creds["pg_db"], "-c", pg_query_sql],
            env=compose_env,
        ).stdout
        pg_post_sha = hashlib.sha256(pg_post.encode("utf-8")).hexdigest()

        # 3. MySQL table-scoped seed -> mysqldump -> DROP -> restore -> exact hash parity + ROW binlog
        mysql_seed_sql = """
        CREATE TABLE IF NOT EXISTS wp4b_movements (
            movement_id VARCHAR(64) PRIMARY KEY,
            branch_id VARCHAR(64) NOT NULL,
            lot_id VARCHAR(64) NOT NULL,
            volume_bbl INT NOT NULL
        );
        TRUNCATE TABLE wp4b_movements;
        INSERT INTO wp4b_movements VALUES ('S2-M1', 'wp4b-live-drill', 'LOT-S2-01', 500);
        """
        _run_compose(
            cdir,
            ["exec", "-T", "-e", "MYSQL_PWD", "mysql", "mysql", "-u", creds["mysql_user"], creds["mysql_db"]],
            env=compose_env,
            input_text=mysql_seed_sql,
        )
        my_pre = _run_compose(
            cdir,
            [
                "exec",
                "-T",
                "-e",
                "MYSQL_PWD",
                "mysql",
                "mysql",
                "-N",
                "-B",
                "-u",
                creds["mysql_user"],
                creds["mysql_db"],
                "-e",
                "SELECT movement_id, branch_id, lot_id, volume_bbl FROM wp4b_movements ORDER BY movement_id;",
            ],
            env=compose_env,
        ).stdout
        my_binlog_var = _run_compose(
            cdir,
            [
                "exec",
                "-T",
                "-e",
                "MYSQL_PWD",
                "mysql",
                "mysql",
                "-N",
                "-B",
                "-u",
                creds["mysql_user"],
                creds["mysql_db"],
                "-e",
                "SHOW VARIABLES LIKE 'binlog_format';",
            ],
            env=compose_env,
        ).stdout
        my_binlog_row = _parse_mysql_binlog_row(my_binlog_var)
        my_pre_sha = hashlib.sha256(my_pre.encode("utf-8")).hexdigest()

        my_dump = _run_compose(
            cdir,
            [
                "exec",
                "-T",
                "-e",
                "MYSQL_PWD",
                "mysql",
                "mysqldump",
                "--no-tablespaces",
                "-u",
                creds["mysql_user"],
                creds["mysql_db"],
                "wp4b_movements",
            ],
            env=compose_env,
        ).stdout
        my_dump_restore_input = my_dump
        if r2_s3 is not None and r2_bucket is not None and r2_prefix is not None:
            my_got, my_meta = _r2_roundtrip_bytes(
                r2_s3, r2_bucket, f"{r2_prefix}/mysql_wp4b_movements.sql", my_dump.encode("utf-8")
            )
            r2_artifacts["mysql_dump"] = my_meta
            my_dump_restore_input = my_got.decode("utf-8")

        _run_compose(
            cdir,
            [
                "exec",
                "-T",
                "-e",
                "MYSQL_PWD",
                "mysql",
                "mysql",
                "-u",
                creds["mysql_user"],
                creds["mysql_db"],
                "-e",
                "DROP TABLE wp4b_movements;",
            ],
            env=compose_env,
        )
        t_my = time.monotonic()
        _run_compose(
            cdir,
            ["exec", "-T", "-e", "MYSQL_PWD", "mysql", "mysql", "-u", creds["mysql_user"], creds["mysql_db"]],
            env=compose_env,
            input_text=my_dump_restore_input,
        )
        my_rto = time.monotonic() - t_my
        my_post = _run_compose(
            cdir,
            [
                "exec",
                "-T",
                "-e",
                "MYSQL_PWD",
                "mysql",
                "mysql",
                "-N",
                "-B",
                "-u",
                creds["mysql_user"],
                creds["mysql_db"],
                "-e",
                "SELECT movement_id, branch_id, lot_id, volume_bbl FROM wp4b_movements ORDER BY movement_id;",
            ],
            env=compose_env,
        ).stdout
        my_post_sha = hashlib.sha256(my_post.encode("utf-8")).hexdigest()

        # 4. Neo4j Community branch-scoped projection + role-filtered unbounded [*1..] SEM-OT-08 parity
        wasm_mod = _load_module("ppc_wp4b_wasm", "apps/relate-wasm/graph_package.py")
        pub_ts = "2026-06-15T08:15:30Z"
        unfiltered_nodes = [
            {"id": "SMR-1", "label": "ProcessUnit", "name": "Steam Methane Reformer 1", "branch_id": drill_branch, "published_at_utc": pub_ts, "allowed_roles": ("Planner", "VP Supply and Operations")},
            {"id": "H2-HDR", "label": "UtilityHeader", "name": "Refinery A H2 Header", "branch_id": drill_branch, "published_at_utc": pub_ts, "allowed_roles": ("Planner", "VP Supply and Operations")},
            {"id": "4B", "label": "ProcessUnit", "name": "Hydrocracker Unit 4B", "branch_id": drill_branch, "published_at_utc": pub_ts, "allowed_roles": ("Planner", "VP Supply and Operations")},
            {"id": "TK-301", "label": "Tank", "name": "ULSD Product Tank TK-301", "branch_id": drill_branch, "published_at_utc": pub_ts, "allowed_roles": ("Planner", "VP Supply and Operations")},
            {"id": "TERM-01", "label": "Terminal", "name": "Houston Rack Terminal TERM-01", "branch_id": drill_branch, "published_at_utc": pub_ts, "allowed_roles": ("Planner", "VP Supply and Operations")},
            {"id": "CONTRACT-K", "label": "Contract", "name": "Contract K - Gulf Coast ULSD Supply", "branch_id": drill_branch, "published_at_utc": pub_ts, "allowed_roles": ("Planner", "VP Supply and Operations")},
            {"id": "CONTRACT-EXEC-CONFIDENTIAL", "label": "Contract", "name": "VP_ONLY_CONTRACT", "branch_id": drill_branch, "published_at_utc": pub_ts, "allowed_roles": ("VP Supply and Operations",)},
        ]
        unfiltered_edges = [
            {"source": "SMR-1", "target": "H2-HDR", "type": "SUPPLIES_H2", "branch_id": drill_branch, "published_at_utc": pub_ts, "allowed_roles": ("Planner", "VP Supply and Operations")},
            {"source": "H2-HDR", "target": "4B", "type": "FEEDS_H2", "branch_id": drill_branch, "published_at_utc": pub_ts, "allowed_roles": ("Planner", "VP Supply and Operations")},
            {"source": "4B", "target": "TK-301", "type": "FEEDS", "branch_id": drill_branch, "published_at_utc": pub_ts, "allowed_roles": ("Planner", "VP Supply and Operations")},
            {"source": "TK-301", "target": "TERM-01", "type": "SUPPLIES", "branch_id": drill_branch, "published_at_utc": pub_ts, "allowed_roles": ("Planner", "VP Supply and Operations")},
            {"source": "TERM-01", "target": "CONTRACT-K", "type": "FULFILLS", "branch_id": drill_branch, "published_at_utc": pub_ts, "allowed_roles": ("Planner", "VP Supply and Operations")},
            {"source": "TERM-01", "target": "CONTRACT-EXEC-CONFIDENTIAL", "type": "FULFILLS", "branch_id": drill_branch, "published_at_utc": pub_ts, "allowed_roles": ("VP Supply and Operations",)},
        ]
        planner_pkg = wasm_mod.build_filtered_graph_package(
            branch_id=drill_branch,
            reader_role="Planner",
            reader_cutoff_utc="2026-06-15T10:30:00Z",
            nodes=unfiltered_nodes,
            edges=unfiltered_edges,
        )
        vp_pkg = wasm_mod.build_filtered_graph_package(
            branch_id=drill_branch,
            reader_role="VP Supply and Operations",
            reader_cutoff_utc="2026-06-15T10:30:00Z",
            nodes=unfiltered_nodes,
            edges=unfiltered_edges,
        )
        expected_planner_ids = wasm_mod.reachable_exposure_ids(planner_pkg, "4B")
        expected_vp_ids = wasm_mod.reachable_exposure_ids(vp_pkg, "4B")

        rdf_proj = validate_and_project_rdf_to_cypher(
            REPO_ROOT / "semantic" / "ontology" / "ppc_core.ttl",
            branch_id=drill_branch,
            snapshot_id="SNAP-WP4B-001",
            shacl_path=REPO_ROOT / "semantic" / "shapes" / "ppc_core.shacl.ttl",
        )

        # Unbounded [*1..] role-filtered query on FULL unfiltered Neo4j graph
        neo4j_role_query = (
            "MATCH p = (u:ProcessUnit {id: '4B', branch_id: $branch_id})-[*1..]->(d {branch_id: $branch_id}) "
            "WHERE ALL(n IN nodes(p) WHERE $reader_role IN n.allowed_roles) "
            "AND ALL(r IN relationships(p) WHERE $reader_role IN r.allowed_roles) "
            "RETURN DISTINCT d.id AS id, d.badge AS badge ORDER BY id"
        )
        wasm_cypher_query = (
            'MATCH (u:ProcessUnit {id: "4B"})-[*1..]->(d) '
            "RETURN DISTINCT d.id AS id, d.badge AS badge ORDER BY id"
        )

        def _rebuild_branch_in_neo4j() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
            # Strictly branch-scoped wipe: NEVER deletes other branches or unrelated nodes
            _neo4j_tx_commit(
                neo4j_url,
                neo4j_auth_hdr,
                [{"statement": "MATCH (n {branch_id: $branch_id}) DETACH DELETE n", "parameters": {"branch_id": drill_branch}}],
            )
            seed_stmts = []
            for n in unfiltered_nodes:
                lbl = _cypher_ident(str(n["label"]))
                seed_stmts.append(
                    {
                        "statement": f"CREATE (:{lbl} $props)",
                        "parameters": {
                            "props": {
                                "id": n["id"],
                                "name": n["name"],
                                "badge": "POTENTIAL_EXPOSURE",
                                "branch_id": drill_branch,
                                "allowed_roles": list(n["allowed_roles"]),
                            }
                        },
                    }
                )
            for e in unfiltered_edges:
                rel = _cypher_ident(str(e["type"]))
                seed_stmts.append(
                    {
                        "statement": (
                            f"MATCH (a {{id: $src, branch_id: $branch_id}}), (b {{id: $dst, branch_id: $branch_id}}) "
                            f"CREATE (a)-[:{rel} {{badge: 'POTENTIAL_EXPOSURE', branch_id: $branch_id, allowed_roles: $roles}}]->(b)"
                        ),
                        "parameters": {
                            "src": e["source"],
                            "dst": e["target"],
                            "branch_id": drill_branch,
                            "roles": list(e["allowed_roles"]),
                        },
                    }
                )
            _neo4j_tx_commit(neo4j_url, neo4j_auth_hdr, seed_stmts)
            _neo4j_tx_commit(
                neo4j_url,
                neo4j_auth_hdr,
                [{"statement": s.rstrip(";")} for s in rdf_proj["cypher_statements"]],
            )
            p_res = _neo4j_tx_commit(
                neo4j_url,
                neo4j_auth_hdr,
                [{"statement": neo4j_role_query, "parameters": {"branch_id": drill_branch, "reader_role": "Planner"}}],
            )
            v_res = _neo4j_tx_commit(
                neo4j_url,
                neo4j_auth_hdr,
                [{"statement": neo4j_role_query, "parameters": {"branch_id": drill_branch, "reader_role": "VP Supply and Operations"}}],
            )
            p_rows = [{"id": r["row"][0], "badge": r["row"][1]} for r in p_res["results"][0]["data"]]
            v_rows = [{"id": r["row"][0], "badge": r["row"][1]} for r in v_res["results"][0]["data"]]
            return p_rows, v_rows

        neo_p_pre, neo_v_pre = _rebuild_branch_in_neo4j()
        t_neo = time.monotonic()
        neo_p_post, neo_v_post = _rebuild_branch_in_neo4j()
        neo4j_rto = time.monotonic() - t_neo

        # Optional offline Neo4j database dump -> Cloudflare R2 -> destructive wipe -> load round-trip
        neo4j_dump_restore_ok = True
        neo4j_dump_restore_seconds: float | None = None
        if r2_s3 is not None and r2_bucket is not None and r2_prefix is not None:
            neo4j_dump_restore_ok = False
            t_nd = time.monotonic()
            _run_compose(cdir, ["stop", "neo4j"], env=compose_env, timeout=60.0)
            try:
                dump_proc = _run_compose_bytes(
                    cdir,
                    ["run", "--rm", "--no-deps", "-T", "--entrypoint", "neo4j-admin", "neo4j", "database", "dump", "neo4j", "--to-stdout"],
                    env=compose_env,
                    timeout=120.0,
                )
                neo_got, neo_meta = _r2_roundtrip_bytes(
                    r2_s3, r2_bucket, f"{r2_prefix}/neo4j_database.dump", dump_proc.stdout
                )
                r2_artifacts["neo4j_admin_dump"] = neo_meta
                # Prove load actually restores lost state: start, wipe branch, verify 0 nodes, then stop and load from R2
                _run_compose(cdir, ["start", "neo4j"], env=compose_env, timeout=60.0)
                _wait_for_neo4j_http(neo4j_url, neo4j_auth_hdr, timeout_seconds=120.0)
                _neo4j_tx_commit(
                    neo4j_url,
                    neo4j_auth_hdr,
                    [{"statement": "MATCH (n {branch_id: $branch_id}) DETACH DELETE n", "parameters": {"branch_id": drill_branch}}],
                )
                wiped = _neo4j_tx_commit(
                    neo4j_url,
                    neo4j_auth_hdr,
                    [{"statement": "MATCH (n {branch_id: $branch_id}) RETURN count(n) AS cnt", "parameters": {"branch_id": drill_branch}}],
                )
                if int(wiped["results"][0]["data"][0]["row"][0]) != 0:
                    raise RuntimeError("Expected 0 nodes after pre-restore branch wipe in Neo4j")
                _run_compose(cdir, ["stop", "neo4j"], env=compose_env, timeout=60.0)
                _run_compose_bytes(
                    cdir,
                    [
                        "run",
                        "--rm",
                        "--no-deps",
                        "-T",
                        "--entrypoint",
                        "neo4j-admin",
                        "neo4j",
                        "database",
                        "load",
                        "neo4j",
                        "--from-stdin",
                        "--overwrite-destination=true",
                    ],
                    env=compose_env,
                    input_bytes=neo_got,
                    timeout=120.0,
                )
            finally:
                _run_compose(cdir, ["start", "neo4j"], env=compose_env, timeout=60.0)
                _wait_for_neo4j_http(neo4j_url, neo4j_auth_hdr, timeout_seconds=120.0)
            p_after = _neo4j_tx_commit(
                neo4j_url,
                neo4j_auth_hdr,
                [{"statement": neo4j_role_query, "parameters": {"branch_id": drill_branch, "reader_role": "Planner"}}],
            )
            v_after = _neo4j_tx_commit(
                neo4j_url,
                neo4j_auth_hdr,
                [{"statement": neo4j_role_query, "parameters": {"branch_id": drill_branch, "reader_role": "VP Supply and Operations"}}],
            )
            p_after_rows = [{"id": r["row"][0], "badge": r["row"][1]} for r in p_after["results"][0]["data"]]
            v_after_rows = [{"id": r["row"][0], "badge": r["row"][1]} for r in v_after["results"][0]["data"]]
            neo4j_dump_restore_seconds = round(time.monotonic() - t_nd, 3)
            neo4j_dump_restore_ok = p_after_rows == neo_p_post and v_after_rows == neo_v_post

        neo_planner_ids = [r["id"] for r in neo_p_post]
        neo_vp_ids = [r["id"] for r in neo_v_post]
        wasm_planner_rows = _run_relate_wasm_node_parity(
            wasm_mod.build_cypher_seed_statements(planner_pkg), wasm_cypher_query
        )
        wasm_vp_rows = _run_relate_wasm_node_parity(
            wasm_mod.build_cypher_seed_statements(vp_pkg), wasm_cypher_query
        )
        wasm_planner_ids = [r["id"] for r in wasm_planner_rows] if wasm_planner_rows is not None else None
        wasm_vp_ids = [r["id"] for r in wasm_vp_rows] if wasm_vp_rows is not None else None
        wasm_badges_ok = all(
            r["badge"] == "POTENTIAL_EXPOSURE"
            for r in (wasm_planner_rows or []) + (wasm_vp_rows or [])
        )
        wasm_executed_ok = (
            wasm_planner_ids is not None
            and wasm_vp_ids is not None
            and wasm_planner_ids == neo_planner_ids
            and wasm_vp_ids == neo_vp_ids
            and wasm_badges_ok
        )

        neo4j_parity_ok = (
            neo_p_pre == neo_p_post
            and neo_v_pre == neo_v_post
            and neo4j_dump_restore_ok
            and neo_planner_ids == expected_planner_ids
            and neo_vp_ids == expected_vp_ids
            and "CONTRACT-EXEC-CONFIDENTIAL" not in neo_planner_ids
            and "CONTRACT-EXEC-CONFIDENTIAL" in neo_vp_ids
            and (wasm_executed_ok if require_wasm_parity else (wasm_planner_ids is None or wasm_executed_ok))
            and all(r["badge"] == "POTENTIAL_EXPOSURE" for r in neo_p_post + neo_v_post)
        )

        # 5. NATS JetStream + Mosquitto + Redacted OTLP JSON trace ingest check
        _, nats_health = _http_json(f"http://127.0.0.1:{nats_monitor_port}/healthz")
        _, nats_jsz = _http_json(f"http://127.0.0.1:{nats_monitor_port}/jsz")
        nats_js_enabled = (
            isinstance(nats_jsz, dict)
            and nats_jsz.get("disabled") is not True
            and "accounts" in nats_jsz
            and "storage" in nats_jsz
        )
        mosq_ok = (
            _run_compose(
                cdir,
                ["exec", "-T", "mosquitto", "mosquitto_pub", "-h", "127.0.0.1", "-t", "spBv1.0/ppc/WP4B/health", "-m", "ok"],
                env=compose_env,
            ).returncode
            == 0
        )

        _, otel_health = _http_json(f"http://127.0.0.1:{otel_health_port}/")
        otel_health_ok = isinstance(otel_health, dict) and otel_health.get("status") == "Server available"
        redacted_attrs = redact_otel_attributes(
            {
                "ppc.drill_id": "WP4B-LIVE-SMOKE-001",
                "restricted_payload": "TOP_SECRET_MUST_REDACT_999",
                "api_key": "sk-or-never-emit",
            }
        )
        otlp_payload = {
            "resourceSpans": [
                {
                    "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "ppc-wp4b-drill"}}]},
                    "scopeSpans": [
                        {
                            "scope": {"name": "ppc.wp4b"},
                            "spans": [
                                {
                                    "traceId": "0123456789abcdef0123456789abcdef",
                                    "spanId": "0123456789abcdef",
                                    "name": "wp4b_live_chaos_drill",
                                    "kind": 1,
                                    "startTimeUnixNano": "1781511600000000000",
                                    "endTimeUnixNano": "1781511601000000000",
                                    "attributes": [
                                        {"key": k, "value": {"stringValue": str(v)}}
                                        for k, v in sorted(redacted_attrs.items())
                                    ],
                                }
                            ],
                        }
                    ],
                }
            ]
        }
        otel_status, _ = _http_json(
            f"http://127.0.0.1:{otel_http_port}/v1/traces", method="POST", payload=otlp_payload
        )
        otel_redacted_ok = (
            otel_health_ok
            and otel_status == 200
            and redacted_attrs["restricted_payload"] == "[REDACTED]"
            and redacted_attrs["api_key"] == "[REDACTED]"
        )

        r2_cleanup_deleted = 0
        if r2_s3 is not None and r2_bucket is not None and r2_prefix is not None:
            r2_cleanup_deleted = delete_r2_prefix(r2_s3, r2_bucket, r2_prefix + "/")
        r2_live_ok = (
            r2_s3 is None
            or (
                set(r2_artifacts.keys()) == {"sqlite_backup", "postgres_dump", "mysql_dump", "neo4j_admin_dump"}
                and all(m["sha256_equal"] for m in r2_artifacts.values())
                and r2_cleanup_deleted == len(r2_artifacts)
                and r2_hidden_env_path is not None
                and len(r2_hidden_checks) == 3
                and all(c["http_status"] == 403 for c in r2_hidden_checks)
            )
        )

        total_elapsed = time.monotonic() - t_drill_start
        all_passed = (
            offline_part["status"] == "PASSED"
            and pg_pre_sha == pg_post_sha
            and my_pre_sha == my_post_sha
            and my_binlog_row
            and neo4j_parity_ok
            and r2_live_ok
            and nats_health.get("status") == "ok"
            and nats_js_enabled
            and mosq_ok
            and otel_redacted_ok
            and total_elapsed <= 3600.0
        )

        git_sha, git_dirty = _git_head_state()
        wasm_parity_status = (
            "NOT_RUN_NO_NODE_WASM"
            if (wasm_planner_ids is None or wasm_vp_ids is None)
            else (
                "EXECUTED_MATCH"
                if (wasm_planner_ids == neo_planner_ids and wasm_vp_ids == neo_vp_ids and wasm_badges_ok)
                else "EXECUTED_MISMATCH"
            )
        )
        if not all_passed:
            r4_status = "FAILED"
        elif r2_s3 is not None and r2_live_ok:
            r4_status = "LIVE_R2_DRILL_VERIFIED_PENDING_SLICE1_VOLUME_WAL_AND_OWNER_SIGN_OFF"
        else:
            r4_status = "LOCAL_SMOKE_VERIFIED_PENDING_R2_LIVE_BACKUP_AND_OWNER_SIGN_OFF"
        report: dict[str, Any] = {
            "drill_mode": "LOCAL_COMPOSE_LIVE_R2_MULTI_STORE_QUALIFICATION" if r2_s3 is not None else "LOCAL_COMPOSE_MULTI_STORE_SMOKE",
            "qualification_verdict": "DRAFT",
            "r4_gate_status": r4_status,
            "git_commit": git_sha,
            "git_tracked_dirty": git_dirty,
            "runtime_versions": runtime_versions,
            "provenance_class": "SYNTHETIC",
            "executed_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "hosting_target": "local-mac-docker-compose-adr-0062",
            "rto_budget_seconds": 3600.0,
            "total_drill_elapsed_seconds": round(total_elapsed, 3),
            "postgres_restore": {
                "scope": "table_scoped_single_transaction_via_r2" if r2_s3 is not None else "table_scoped_single_transaction",
                "pre_restore_sha256": pg_pre_sha,
                "post_restore_sha256": pg_post_sha,
                "hash_equal": pg_pre_sha == pg_post_sha,
                "restore_seconds": round(pg_rto, 3),
            },
            "mysql_restore": {
                "scope": "table_scoped_wp4b_movements_via_r2" if r2_s3 is not None else "table_scoped_wp4b_movements",
                "pre_restore_sha256": my_pre_sha,
                "post_restore_sha256": my_post_sha,
                "hash_equal": my_pre_sha == my_post_sha,
                "binlog_format_row": my_binlog_row,
                "restore_seconds": round(my_rto, 3),
            },
            "sqlite_outbox_inbox_delta_chaos": offline_part,
            "neo4j_rebuild_and_sem_ot_08_parity": {
                "scope": "branch_scoped_deterministic_projection_rebuild_and_offline_dump_load_via_r2"
                if r2_s3 is not None
                else "branch_scoped_deterministic_projection_rebuild",
                "rdf_shacl_conforms": rdf_proj["conforms"],
                "rdf_cypher_statement_count": len(rdf_proj["cypher_statements"]),
                "expected_planner_reachable_from_4b": expected_planner_ids,
                "neo4j_planner_reachable_from_4b": neo_planner_ids,
                "relate_wasm_planner_reachable_from_4b": wasm_planner_ids,
                "expected_vp_reachable_from_4b": expected_vp_ids,
                "neo4j_vp_reachable_from_4b": neo_vp_ids,
                "relate_wasm_vp_reachable_from_4b": wasm_vp_ids,
                "relate_wasm_node_parity_status": wasm_parity_status,
                "offline_dump_load_verified": neo4j_dump_restore_ok if r2_s3 is not None else False,
                "offline_dump_load_seconds": neo4j_dump_restore_seconds,
                "parity_exact": neo4j_parity_ok,
                "rebuild_seconds": round(neo4j_rto, 3),
            },
            "r2_live_backup_restore": {
                "enabled": r2_s3 is not None,
                "standard_bucket": r2_bucket,
                "probe_prefix": r2_prefix,
                "artifacts": r2_artifacts,
                "hidden_bucket_isolation_checks": r2_hidden_checks,
                "cleanup_deleted_objects": r2_cleanup_deleted,
                "status": "PASSED" if (r2_s3 is not None and r2_live_ok) else ("SKIPPED" if r2_s3 is None else "FAILED"),
            },
            "nats_mosquitto_otel": {
                "nats_health": nats_health.get("status"),
                "nats_jetstream_active": nats_js_enabled,
                "mosquitto_pub_ok": mosq_ok,
                "otel_health": otel_health.get("status"),
                "otel_http_ingest_status": otel_status,
                "otel_client_redaction_verified": otel_redacted_ok,
                "otel_spool_readback": "not_inspected_distroless_container",
            },
            "status": "PASSED" if all_passed else "FAILED",
        }
        report["evidence_sha256"] = _canonical_sha256(report)
        return report
    finally:
        if r2_s3 is not None and r2_bucket is not None and r2_prefix is not None:
            try:
                delete_r2_prefix(r2_s3, r2_bucket, r2_prefix + "/")
            except Exception:
                pass
        # Clean up only drill-owned tables and branch-scoped Neo4j nodes
        for cleanup_fn in (
            lambda: _run_compose(
                cdir,
                [
                    "exec",
                    "-T",
                    "postgres",
                    "psql",
                    "-U",
                    creds["pg_user"],
                    "-d",
                    creds["pg_db"],
                    "-c",
                    "DROP TABLE IF EXISTS silver_staging.wp4b_inbox_receipts; DROP TABLE IF EXISTS ctrm.wp4b_orders;",
                ],
                env=compose_env,
            ),
            lambda: _run_compose(
                cdir,
                [
                    "exec",
                    "-T",
                    "-e",
                    "MYSQL_PWD",
                    "mysql",
                    "mysql",
                    "-u",
                    creds["mysql_user"],
                    creds["mysql_db"],
                    "-e",
                    "DROP TABLE IF EXISTS wp4b_movements;",
                ],
                env=compose_env,
            ),
            lambda: _neo4j_tx_commit(
                neo4j_url,
                neo4j_auth_hdr,
                [{"statement": "MATCH (n {branch_id: $branch_id}) DETACH DELETE n", "parameters": {"branch_id": drill_branch}}],
            ),
        ):
            try:
                cleanup_fn()
            except Exception:
                pass


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run PPC WP-4B chaos/restore qualification drill.")
    parser.add_argument("--mode", choices=("offline", "live-compose"), default="offline")
    parser.add_argument("--postgres-port", type=int, default=int(os.environ.get("PPC_POSTGRES_PORT", "5432")))
    parser.add_argument("--mysql-port", type=int, default=int(os.environ.get("PPC_MYSQL_PORT", "3306")))
    parser.add_argument("--neo4j-http-port", type=int, default=int(os.environ.get("PPC_NEO4J_HTTP_PORT", "7474")))
    parser.add_argument("--nats-monitor-port", type=int, default=int(os.environ.get("PPC_NATS_MONITOR_PORT", "8222")))
    parser.add_argument("--otel-http-port", type=int, default=int(os.environ.get("PPC_OTEL_HTTP_PORT", "4318")))
    parser.add_argument("--otel-health-port", type=int, default=int(os.environ.get("PPC_OTEL_HEALTH_PORT", "13133")))
    parser.add_argument("--r2-standard-env", type=Path, default=None)
    parser.add_argument("--r2-hidden-env", type=Path, default=None)
    parser.add_argument("--allow-skip-wasm-parity", action="store_true", default=False)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)

    try:
        if args.mode == "offline":
            result = run_wp4b_offline_chaos_drill()
        else:
            result = run_wp4b_live_compose_drill(
                postgres_port=args.postgres_port,
                mysql_port=args.mysql_port,
                neo4j_http_port=args.neo4j_http_port,
                nats_monitor_port=args.nats_monitor_port,
                otel_http_port=args.otel_http_port,
                otel_health_port=args.otel_health_port,
                r2_standard_env_path=args.r2_standard_env,
                r2_hidden_env_path=args.r2_hidden_env,
                require_wasm_parity=not args.allow_skip_wasm_parity,
            )
    except Exception as exc:
        result = {
            "drill_mode": args.mode,
            "status": "FAILED",
            "error": _sanitize_error_message(str(exc)),
            "executed_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }

    rendered = json.dumps(result, indent=2, sort_keys=True)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)
    return 0 if result.get("status") == "PASSED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
