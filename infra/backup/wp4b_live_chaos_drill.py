#!/usr/bin/env python3
"""WP-4B Live Multi-Store Chaos, Restore, and Neo4j-vs-Relate-WASM Cypher Parity Qualification (R4, SEM-OT-08, ADR-0052, ADR-0062).

Provides two explicit execution modes:
1. `run_wp4b_offline_chaos_drill()` — runs offline in CI with zero Docker/network dependency against
   the real WP-2 transactional outbox (`source-systems/refinery/outbox_store.py`), real WP-2/WP-3
   atomic staging inbox (`integration/outbox_inbox_service.py`), real WP-3 idempotent Delta writer
   and DuckDB reader (`lakehouse/delta/publisher.py`), real RECOVERY_GAP checker, and real R2 op
   budget checker across Crash Point 1 (pre-ack redelivery) and Crash Point 2 (post-staging pre-Delta
   crash + corruption + restore).
2. `run_wp4b_live_compose_drill()` — executes the live multi-store R4 drill against the running
   local Docker Compose parity stack (`postgres`, `mysql`, `neo4j`, `nats`, `mosquitto`,
   `otel-collector`), proving live Postgres/MySQL/SQLite backup+corruption+restore parity,
   Neo4j Community live Cypher projection+rebuild+SEM-OT-08 parity against `apps/relate-wasm`,
   NATS JetStream & Mosquitto health, redacted OTLP JSON trace ingestion, and RTO <= 1 hour.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from automation.offline_agent import redact_otel_attributes
from graph.neo4j.projection_loader import validate_and_project_rdf_to_cypher
from infra.backup.r2_op_budget_check import evaluate_r2_op_budget
from infra.backup.recovery_gap_checker import check_recovery_gaps
from lakehouse.delta.publisher import query_delta_readonly_duckdb, write_delta_table_idempotent

REPO_ROOT = Path(__file__).resolve().parents[2]
INFRA_DIR = REPO_ROOT / "infra"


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


def run_wp4b_offline_chaos_drill(work_dir: str | Path | None = None) -> dict[str, Any]:
    """Run offline WP-4B Crash Point 1 + Crash Point 2 + corruption/restore + RECOVERY_GAP drill."""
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
            # Commit 2 sequential outbox events in the same partition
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

            # Take consistent SQLite online backup snapshot + write independent R2 raw log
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

            # Crash Point 1: consume ev1, simulate worker kill BEFORE ack, redeliver exact ev1
            cp1_first = inbox.consume_event(pending[0])
            cp1_redeliver = inbox.consume_event(pending[0])
            cp1_second = inbox.consume_event(pending[1])

            # Crash Point 2: simulate worker crash AFTER staging commit and BEFORE Delta sink succeeds
            def _failing_delta_sink(*, table_name: str, rows: list[dict[str, Any]], txn_app_id: str, txn_version: int) -> None:
                _ = (table_name, rows, txn_app_id, txn_version)
                raise RuntimeError("SIMULATED_CRASH_POINT_2_BEFORE_DELTA_COMMIT")

            cp2_crash_caught = False
            try:
                inbox.publish_staging_to_delta_idempotent(
                    txn_app_id="wp4b_chaos_events",
                    txn_version=1,
                    table_name="wp4b_events",
                    source_system="refinery_sqlite",
                    branch_id="scn-a-baseline",
                    sink_commit_fn=_failing_delta_sink,
                )
            except RuntimeError:
                cp2_crash_caught = True

            # Retry idempotent Delta publish after Crash Point 2 recovery (and run twice for idempotency proof)
            def _real_delta_sink(*, table_name: str, rows: list[dict[str, Any]], txn_app_id: str, txn_version: int) -> None:
                _ = table_name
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

            cp2_recovered = inbox.publish_staging_to_delta_idempotent(
                txn_app_id="wp4b_chaos_events",
                txn_version=1,
                table_name="wp4b_events",
                source_system="refinery_sqlite",
                branch_id="scn-a-baseline",
                sink_commit_fn=_real_delta_sink,
            )
            cp2_second_retry = inbox.publish_staging_to_delta_idempotent(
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

            # Negative RECOVERY_GAP test: drop seq 2 from outbox view vs R2 raw log -> MUST report RECOVERY_GAP
            r2_hw: dict[tuple[str, str, str], int] = {}
            for line in r2_raw_log.read_text(encoding="utf-8").splitlines():
                item = json.loads(line)
                sk = (str(item["source_system"]), str(item["branch_id"]), str(item["partition_key"]))
                r2_hw[sk] = max(r2_hw.get(sk, 0), int(item["source_sequence"]))
            inbox_rows = [
                {
                    "source_system": r["source_system"],
                    "branch_id": r["branch_id"],
                    "partition_key": r["partition_key"],
                    "source_sequence": int(r["source_sequence"]),
                    "delivery_key": r["delivery_key"],
                    "payload_digest": r["payload_digest"],
                }
                for r in pending
            ]
            gap_negative = check_recovery_gaps(pending[:1], inbox_rows, r2_raw_high_water=r2_hw)

            # Catastrophic SQLite corruption + timed restore + hash parity + CLEAN gap verification
            src_store.close()
            src_db.write_bytes(b"WP4B_CORRUPTED_SECTORS_" * 64)
            for ext in ("-wal", "-shm"):
                p = Path(f"{src_db}{ext}")
                if p.exists():
                    p.unlink()

            t0 = time.monotonic()
            shutil.copy2(src_backup, src_db)
            restored_store = outbox_mod.TransactionalOutboxSourceStore(src_db, "refinery_sqlite")
            try:
                restored_rows = [asdict(e) for e in restored_store.fetch_pending_outbox()]
                for row in restored_rows:
                    row["published_at_utc"] = "2026-06-15T08:41:00Z"
                post_outbox_sha = _canonical_sha256(restored_rows)
                gap_clean = check_recovery_gaps(restored_rows, inbox_rows, r2_raw_high_water=r2_hw)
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
            cp1_first.status == "APPLIED"
            and cp1_redeliver.status == "IDEMPOTENT_DUPLICATE"
            and cp1_second.status == "APPLIED"
            and cp2_crash_caught
            and cp2_recovered["status"] == "PUBLISHED"
            and cp2_second_retry["status"] == "IDEMPOTENT_ALREADY_PUBLISHED"
            and len(delta_rows) == 2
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
            "environment": "offline-ci-chaos-drill",
            "world_checkpoint_id": "CKPT-SCN-A-0840",
            "outbox_positions": {"refinery_sqlite:scn-a-baseline:unit:4B": int(ev2.source_sequence)},
            "inbox_positions": {"refinery_sqlite:scn-a-baseline:unit:4B": int(ev2.source_sequence)},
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
                "first_status": cp1_first.status,
                "redelivery_status": cp1_redeliver.status,
                "second_event_status": cp1_second.status,
                "event_ids": [ev1.event_id, ev2.event_id],
            },
            "crash_point_2": {
                "crash_simulated": cp2_crash_caught,
                "recovered_publish_status": cp2_recovered["status"],
                "idempotent_retry_status": cp2_second_retry["status"],
                "delta_row_count": len(delta_rows),
            },
            "recovery_gap": {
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


def run_wp4b_live_compose_drill(
    *,
    compose_dir: str | Path = INFRA_DIR,
    postgres_port: int = 5433,
    neo4j_http_port: int = 7474,
    nats_monitor_port: int = 8222,
    otel_http_port: int = 4318,
    otel_health_port: int = 13133,
) -> dict[str, Any]:
    """Execute full live WP-4B multi-store chaos/restore + Neo4j-vs-Relate-WASM Cypher parity drill."""
    cdir = Path(compose_dir)
    compose_env = {
        "PPC_POSTGRES_PORT": str(postgres_port),
        "PPC_NEO4J_HTTP_PORT": str(neo4j_http_port),
        "PPC_NATS_MONITOR_PORT": str(nats_monitor_port),
        "PPC_OTEL_HTTP_PORT": str(otel_http_port),
        "PPC_OTEL_HEALTH_PORT": str(otel_health_port),
    }

    t_drill_start = time.monotonic()

    # 1. Run real SQLite + Outbox + Inbox + Delta Crash Point 1 & 2 chaos drill
    offline_part = run_wp4b_offline_chaos_drill()

    # 2. PostgreSQL live seed -> pg_dump -> catastrophic DROP -> restore -> exact hash parity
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
        ('refinery_sqlite:scn-a-baseline:unit:4B:rev1', 'scn-a-baseline', 1, 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'),
        ('refinery_sqlite:scn-a-baseline:unit:4B:rev2', 'scn-a-baseline', 2, 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb');
    INSERT INTO ctrm.wp4b_orders VALUES ('ORD-SCN-A-01', 'scn-a-baseline', 18000);
    """
    _run_compose(cdir, ["exec", "-T", "postgres", "psql", "-v", "ON_ERROR_STOP=1", "-U", "ppc_dev", "-d", "ppc"], env=compose_env, input_text=pg_seed_sql)

    pg_query_sql = (
        "SELECT delivery_key, branch_id, source_sequence, payload_digest FROM silver_staging.wp4b_inbox_receipts ORDER BY delivery_key; "
        "SELECT order_id, branch_id, volume_bbl FROM ctrm.wp4b_orders ORDER BY order_id;"
    )
    pg_pre = _run_compose(cdir, ["exec", "-T", "postgres", "psql", "-At", "-U", "ppc_dev", "-d", "ppc", "-c", pg_query_sql], env=compose_env).stdout
    pg_pre_sha = hashlib.sha256(pg_pre.encode("utf-8")).hexdigest()

    pg_dump = _run_compose(
        cdir,
        ["exec", "-T", "postgres", "pg_dump", "-U", "ppc_dev", "-d", "ppc", "-n", "silver_staging", "-n", "ctrm", "--clean", "--if-exists"],
        env=compose_env,
    ).stdout

    # Inject catastrophic local Postgres loss
    _run_compose(
        cdir,
        ["exec", "-T", "postgres", "psql", "-v", "ON_ERROR_STOP=1", "-U", "ppc_dev", "-d", "ppc", "-c", "DROP TABLE silver_staging.wp4b_inbox_receipts; DROP TABLE ctrm.wp4b_orders;"],
        env=compose_env,
    )
    t_pg = time.monotonic()
    _run_compose(
        cdir,
        ["exec", "-T", "postgres", "psql", "-v", "ON_ERROR_STOP=1", "-U", "ppc_dev", "-d", "ppc"],
        env=compose_env,
        input_text=pg_dump,
    )
    pg_rto = time.monotonic() - t_pg
    pg_post = _run_compose(cdir, ["exec", "-T", "postgres", "psql", "-At", "-U", "ppc_dev", "-d", "ppc", "-c", pg_query_sql], env=compose_env).stdout
    pg_post_sha = hashlib.sha256(pg_post.encode("utf-8")).hexdigest()

    # 3. MySQL live seed -> mysqldump -> catastrophic DROP -> restore -> exact hash parity + ROW binlog
    mysql_seed_sql = """
    CREATE TABLE IF NOT EXISTS wp4b_movements (
        movement_id VARCHAR(64) PRIMARY KEY,
        branch_id VARCHAR(64) NOT NULL,
        lot_id VARCHAR(64) NOT NULL,
        volume_bbl INT NOT NULL
    );
    TRUNCATE TABLE wp4b_movements;
    INSERT INTO wp4b_movements VALUES ('S2-M1', 'scn-b-baseline', 'LOT-S2-01', 500);
    """
    _run_compose(
        cdir,
        ["exec", "-T", "-e", "MYSQL_PWD=ppc_logistics_change_me", "mysql", "mysql", "-u", "ppc_logistics", "logistics"],
        env=compose_env,
        input_text=mysql_seed_sql,
    )
    my_pre = _run_compose(
        cdir,
        ["exec", "-T", "-e", "MYSQL_PWD=ppc_logistics_change_me", "mysql", "mysql", "-N", "-B", "-u", "ppc_logistics", "logistics", "-e", "SELECT movement_id, branch_id, lot_id, volume_bbl FROM wp4b_movements ORDER BY movement_id; SHOW VARIABLES LIKE 'binlog_format';"],
        env=compose_env,
    ).stdout
    my_pre_sha = hashlib.sha256(my_pre.encode("utf-8")).hexdigest()
    my_dump = _run_compose(
        cdir,
        ["exec", "-T", "-e", "MYSQL_PWD=ppc_logistics_change_me", "mysql", "mysqldump", "--no-tablespaces", "-u", "ppc_logistics", "logistics", "wp4b_movements"],
        env=compose_env,
    ).stdout
    _run_compose(
        cdir,
        ["exec", "-T", "-e", "MYSQL_PWD=ppc_logistics_change_me", "mysql", "mysql", "-u", "ppc_logistics", "logistics", "-e", "DROP TABLE wp4b_movements;"],
        env=compose_env,
    )
    t_my = time.monotonic()
    _run_compose(
        cdir,
        ["exec", "-T", "-e", "MYSQL_PWD=ppc_logistics_change_me", "mysql", "mysql", "-u", "ppc_logistics", "logistics"],
        env=compose_env,
        input_text=my_dump,
    )
    my_rto = time.monotonic() - t_my
    my_post = _run_compose(
        cdir,
        ["exec", "-T", "-e", "MYSQL_PWD=ppc_logistics_change_me", "mysql", "mysql", "-N", "-B", "-u", "ppc_logistics", "logistics", "-e", "SELECT movement_id, branch_id, lot_id, volume_bbl FROM wp4b_movements ORDER BY movement_id; SHOW VARIABLES LIKE 'binlog_format';"],
        env=compose_env,
    ).stdout
    my_post_sha = hashlib.sha256(my_post.encode("utf-8")).hexdigest()

    # 4. Neo4j Community live projection + rebuild + SEM-OT-08 Cypher parity vs apps/relate-wasm
    wasm_mod = _load_module("ppc_wp4b_wasm", "apps/relate-wasm/graph_package.py")
    pub_ts = "2026-06-15T08:15:30Z"
    sample_nodes = [
        {"id": "SMR-1", "label": "ProcessUnit", "name": "Steam Methane Reformer 1", "branch_id": "scn-a-baseline", "published_at_utc": pub_ts, "allowed_roles": ("Planner",)},
        {"id": "H2-HDR", "label": "UtilityHeader", "name": "Refinery A H2 Header", "branch_id": "scn-a-baseline", "published_at_utc": pub_ts, "allowed_roles": ("Planner",)},
        {"id": "4B", "label": "ProcessUnit", "name": "Hydrocracker Unit 4B", "branch_id": "scn-a-baseline", "published_at_utc": pub_ts, "allowed_roles": ("Planner",)},
        {"id": "TK-301", "label": "Tank", "name": "ULSD Product Tank TK-301", "branch_id": "scn-a-baseline", "published_at_utc": pub_ts, "allowed_roles": ("Planner",)},
        {"id": "TERM-01", "label": "Terminal", "name": "Houston Rack Terminal TERM-01", "branch_id": "scn-a-baseline", "published_at_utc": pub_ts, "allowed_roles": ("Planner",)},
        {"id": "CONTRACT-K", "label": "Contract", "name": "Contract K - Gulf Coast ULSD Supply", "branch_id": "scn-a-baseline", "published_at_utc": pub_ts, "allowed_roles": ("Planner",)},
        {"id": "CONTRACT-EXEC-CONFIDENTIAL", "label": "Contract", "name": "SECRET_VP_COUNTERPARTY", "branch_id": "scn-a-baseline", "published_at_utc": pub_ts, "allowed_roles": ("VP Supply and Operations",)},
    ]
    sample_edges = [
        {"source": "SMR-1", "target": "H2-HDR", "type": "SUPPLIES_H2", "branch_id": "scn-a-baseline", "published_at_utc": pub_ts, "allowed_roles": ("Planner",)},
        {"source": "H2-HDR", "target": "4B", "type": "FEEDS_H2", "branch_id": "scn-a-baseline", "published_at_utc": pub_ts, "allowed_roles": ("Planner",)},
        {"source": "4B", "target": "TK-301", "type": "FEEDS", "branch_id": "scn-a-baseline", "published_at_utc": pub_ts, "allowed_roles": ("Planner",)},
        {"source": "TK-301", "target": "TERM-01", "type": "SUPPLIES", "branch_id": "scn-a-baseline", "published_at_utc": pub_ts, "allowed_roles": ("Planner",)},
        {"source": "TERM-01", "target": "CONTRACT-K", "type": "FULFILLS", "branch_id": "scn-a-baseline", "published_at_utc": pub_ts, "allowed_roles": ("Planner",)},
        {"source": "TERM-01", "target": "CONTRACT-EXEC-CONFIDENTIAL", "type": "FULFILLS", "branch_id": "scn-a-baseline", "published_at_utc": pub_ts, "allowed_roles": ("VP Supply and Operations",)},
    ]
    filtered_pkg = wasm_mod.build_filtered_graph_package(
        branch_id="scn-a-baseline",
        reader_role="Planner",
        reader_cutoff_utc="2026-06-15T10:30:00Z",
        nodes=sample_nodes,
        edges=sample_edges,
    )
    expected_reachable = wasm_mod.reachable_exposure_ids(filtered_pkg, "4B")

    # Also validate Git Turtle -> Neo4j projection statements
    rdf_proj = validate_and_project_rdf_to_cypher(
        REPO_ROOT / "semantic" / "ontology" / "ppc_core.ttl",
        branch_id="scn-a-baseline",
        snapshot_id="SNAP-WP4B-001",
        shacl_path=REPO_ROOT / "semantic" / "shapes" / "ppc_core.shacl.ttl",
    )

    neo4j_url = f"http://127.0.0.1:{neo4j_http_port}"
    neo4j_auth = "Basic " + base64.b64encode(b"neo4j:ppc_neo4j_change_me").decode("ascii")
    parity_query = (
        'MATCH (u:ProcessUnit {id: "4B"})-[*1..4]->(d) '
        "RETURN DISTINCT d.id AS id, d.badge AS badge ORDER BY id"
    )

    def _seed_and_query_neo4j() -> list[dict[str, Any]]:
        _neo4j_tx_commit(neo4j_url, neo4j_auth, [{"statement": "MATCH (n) DETACH DELETE n"}])
        seed_stmts = []
        for n in filtered_pkg["nodes"]:
            seed_stmts.append(
                {
                    "statement": f"CREATE (:{n['label']} $props)",
                    "parameters": {
                        "props": {
                            "id": n["id"],
                            "name": n["name"],
                            "badge": n["badge"],
                            "branch_id": filtered_pkg["branch_id"],
                        }
                    },
                }
            )
        for e in filtered_pkg["edges"]:
            seed_stmts.append(
                {
                    "statement": f"MATCH (a {{id: $src}}), (b {{id: $dst}}) CREATE (a)-[:{e['type']} {{badge: $badge}}]->(b)",
                    "parameters": {"src": e["source"], "dst": e["target"], "badge": e["badge"]},
                }
            )
        _neo4j_tx_commit(neo4j_url, neo4j_auth, seed_stmts)
        # Also execute RDF-to-Neo4j projection statements to verify syntax on live Neo4j 5.26
        _neo4j_tx_commit(
            neo4j_url,
            neo4j_auth,
            [{"statement": s.rstrip(";")} for s in rdf_proj["cypher_statements"]],
        )
        res = _neo4j_tx_commit(neo4j_url, neo4j_auth, [{"statement": parity_query}])
        rows = res["results"][0]["data"]
        return [{"id": r["row"][0], "badge": r["row"][1]} for r in rows]

    neo4j_pre_rows = _seed_and_query_neo4j()
    # Simulate total Neo4j wipe + deterministic rebuild from release snapshot
    t_neo = time.monotonic()
    neo4j_post_rows = _seed_and_query_neo4j()
    neo4j_rto = time.monotonic() - t_neo
    neo4j_ids = [r["id"] for r in neo4j_post_rows]
    neo4j_parity_ok = (
        neo4j_pre_rows == neo4j_post_rows
        and neo4j_ids == expected_reachable
        and all(r["badge"] == "POTENTIAL_EXPOSURE" for r in neo4j_post_rows)
    )

    # 5. NATS JetStream + Mosquitto + Redacted OTLP JSON trace check
    _, nats_health = _http_json(f"http://127.0.0.1:{nats_monitor_port}/healthz")
    _, nats_jsz = _http_json(f"http://127.0.0.1:{nats_monitor_port}/jsz")
    mosq_ok = (
        _run_compose(
            cdir,
            ["exec", "-T", "mosquitto", "mosquitto_pub", "-h", "127.0.0.1", "-t", "spBv1.0/ppc/WP4B/health", "-m", "ok"],
            env=compose_env,
        ).returncode
        == 0
    )

    _, otel_health = _http_json(f"http://127.0.0.1:{otel_health_port}/")
    redacted_attrs = redact_otel_attributes(
        {
            "ppc.drill_id": "WP4B-LIVE-001",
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
    otel_status, _ = _http_json(f"http://127.0.0.1:{otel_http_port}/v1/traces", method="POST", payload=otlp_payload)
    otel_redacted_ok = (
        otel_status == 200
        and redacted_attrs["restricted_payload"] == "[REDACTED]"
        and redacted_attrs["api_key"] == "[REDACTED]"
    )

    total_elapsed = time.monotonic() - t_drill_start
    all_passed = (
        offline_part["status"] == "PASSED"
        and pg_pre_sha == pg_post_sha
        and my_pre_sha == my_post_sha
        and "ROW" in my_post
        and neo4j_parity_ok
        and nats_health.get("status") == "ok"
        and "server_id" in nats_jsz
        and mosq_ok
        and otel_redacted_ok
        and total_elapsed <= 3600.0
    )

    report = {
        "drill_mode": "LIVE_LOCAL_DOCKER_COMPOSE_QUALIFICATION",
        "provenance_class": "SYNTHETIC",
        "executed_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "hosting_target": "local-mac-docker-compose-adr-0062",
        "rto_budget_seconds": 3600.0,
        "total_drill_elapsed_seconds": round(total_elapsed, 3),
        "postgres_restore": {
            "pre_restore_sha256": pg_pre_sha,
            "post_restore_sha256": pg_post_sha,
            "hash_equal": pg_pre_sha == pg_post_sha,
            "restore_seconds": round(pg_rto, 3),
        },
        "mysql_restore": {
            "pre_restore_sha256": my_pre_sha,
            "post_restore_sha256": my_post_sha,
            "hash_equal": my_pre_sha == my_post_sha,
            "binlog_row_verified": "ROW" in my_post,
            "restore_seconds": round(my_rto, 3),
        },
        "sqlite_outbox_inbox_delta_chaos": offline_part,
        "neo4j_rebuild_and_sem_ot_08_parity": {
            "rdf_shacl_conforms": rdf_proj["conforms"],
            "rdf_cypher_statement_count": len(rdf_proj["cypher_statements"]),
            "expected_reachable_from_4b": expected_reachable,
            "neo4j_reachable_from_4b": neo4j_ids,
            "parity_exact": neo4j_parity_ok,
            "rebuild_seconds": round(neo4j_rto, 3),
        },
        "nats_mosquitto_otel": {
            "nats_health": nats_health.get("status"),
            "nats_jetstream_active": "server_id" in nats_jsz,
            "mosquitto_pub_ok": mosq_ok,
            "otel_health": otel_health.get("status"),
            "otel_http_ingest_status": otel_status,
            "otel_restricted_redacted": otel_redacted_ok,
        },
        "status": "PASSED" if all_passed else "FAILED",
    }
    report["evidence_sha256"] = _canonical_sha256(report)
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run PPC WP-4B chaos/restore qualification drill.")
    parser.add_argument("--mode", choices=("offline", "live-compose"), default="offline")
    parser.add_argument("--postgres-port", type=int, default=int(os.environ.get("PPC_POSTGRES_PORT", "5433")))
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)

    if args.mode == "offline":
        result = run_wp4b_offline_chaos_drill()
    else:
        result = run_wp4b_live_compose_drill(postgres_port=args.postgres_port)

    rendered = json.dumps(result, indent=2, sort_keys=True)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)
    return 0 if result["status"] == "PASSED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
