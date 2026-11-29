#!/usr/bin/env python3
"""Live 7-Service Docker Compose DEV-R5-06 Adverse & 6-Hour Shift Verification Runner (ADR-0074 D-06).

Executes all five DEV-R5-06 cases against the live `infra/docker-compose.yml` stack:
- PostgreSQL 17 (TimescaleDB + pgvector) on 127.0.0.1:5432 (or PPC_POSTGRES_DSN)
- MySQL 8.4 (logistics transactional outbox) on 127.0.0.1:3306
- Neo4j 5.26.33 (topology adoption receipt projection) on 127.0.0.1:7474 / 7687
- NATS 2.10 JetStream (live redelivery & Crash Point 1 / 2 transport) on 127.0.0.1:4222 / 8222
- Mosquitto 2.0 (live MQTT shift telemetry transport) on 127.0.0.1:1883
- OpenTelemetry Collector 0.114.0 (live OTLP HTTP trace ingest) on 127.0.0.1:4318 / 13133
- FastAPI Workspace container on 127.0.0.1:8000

Calls the production `EDIAdoptionRegistry` / `gate_operation_on_edi_adoption`, `PostgresAuthRBACStore`,
`PolicyGateService`, `FinancePostingOutboxAdapter`, `RefineryWorldKernel`,
`TransactionalOutboxSourceStore`, `AtomicStagingInboxService`, and
`write_delta_table_idempotent` / `query_delta_readonly_duckdb` directly.

Writes ONLY the additive evidence file `fixtures/golden/dev_r5_06_live_compose_evidence.json`,
preserving `ADR-0069`, `fixtures/golden/r4_r5_owner_closure_record.json`, and
`fixtures/golden/r5_phase2_live_stack_run_evidence.json` byte-identical.
"""
from __future__ import annotations

import asyncio
import base64
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Mapping
import urllib.error
import urllib.request

from api.auth_and_context import PostgresAuthRBACStore
from generators.world_kernel import RefineryWorldKernel, WorldEvent, WorldState
from integration.edi_adoption import (
    EDIAdoptionRegistry,
    canonical_cfg0_digest,
    gate_operation_on_edi_adoption,
)
from integration.outbox_inbox_service import (
    AtomicStagingInboxService,
    FinancePostingOutboxAdapter,
)
from lakehouse.delta.publisher import query_delta_readonly_duckdb, write_delta_table_idempotent
from policy.engine import PolicyGateService

REPO_ROOT = Path(__file__).resolve().parent.parent
CFG0_PATH = REPO_ROOT / "fixtures" / "golden" / "cfg0_dexpi_topology.json"
THRESHOLDS_PATH = REPO_ROOT / "schemas" / "policy_thresholds.yaml"
DEFAULT_EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "dev_r5_06_live_compose_evidence.json"

PG_DSN = os.environ.get("PPC_POSTGRES_DSN", "postgresql://ppc_dev:ppc_dev_change_me@127.0.0.1:5432/ppc")
MYSQL_HOST = os.environ.get("PPC_MYSQL_HOST", "127.0.0.1")
MYSQL_PORT = int(os.environ.get("PPC_MYSQL_PORT", "3306"))
MYSQL_USER = os.environ.get("PPC_MYSQL_USER", "ppc_logistics")
MYSQL_PASSWORD = os.environ.get("PPC_MYSQL_PASSWORD", "ppc_logistics_change_me")
MYSQL_DB = os.environ.get("PPC_MYSQL_DATABASE", "logistics")
NEO4J_HTTP = os.environ.get("PPC_NEO4J_HTTP", "http://127.0.0.1:7474")
NEO4J_AUTH = os.environ.get("PPC_NEO4J_AUTH", "neo4j/ppc_neo4j_change_me")
NATS_URL = os.environ.get("PPC_NATS_URL", "nats://127.0.0.1:4222")
NATS_MON_URL = os.environ.get("PPC_NATS_MON_URL", "http://127.0.0.1:8222")
MOSQUITTO_HOST = os.environ.get("PPC_MOSQUITTO_HOST", "127.0.0.1")
MOSQUITTO_PORT = int(os.environ.get("PPC_MOSQUITTO_PORT", "1883"))
OTEL_HTTP = os.environ.get("PPC_OTEL_HTTP", "http://127.0.0.1:4318")
OTEL_HEALTH = os.environ.get("PPC_OTEL_HEALTH", "http://127.0.0.1:13133")
WORKSPACE_HTTP = os.environ.get("PPC_WORKSPACE_HTTP", "http://127.0.0.1:8000")

RAM_BUDGET_MIB = 8192.0


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 15.0,
) -> tuple[int, str]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_headers = {"Accept": "application/json"}
    if payload is not None:
        req_headers["Content-Type"] = "application/json"
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return int(resp.status), resp.read().decode("utf-8", "replace")


def _neo4j_cypher(statement: str, parameters: dict[str, Any] | None = None) -> dict[str, Any]:
    neo_user, neo_pw = NEO4J_AUTH.split("/", 1)
    neo_auth_hdr = "Basic " + base64.b64encode(f"{neo_user}:{neo_pw}".encode("utf-8")).decode("ascii")
    status, body = _http_json(
        f"{NEO4J_HTTP}/db/neo4j/tx/commit",
        method="POST",
        payload={"statements": [{"statement": statement, "parameters": parameters or {}}]},
        headers={"Authorization": neo_auth_hdr},
    )
    if status != 200:
        raise RuntimeError(f"Neo4j HTTP {status}: {body}")
    parsed = json.loads(body)
    if parsed.get("errors"):
        raise RuntimeError(f"Neo4j Cypher error: {parsed['errors']}")
    return parsed


def _wait_for_stack_ready(timeout_s: float = 90.0) -> dict[str, Any]:
    """Wait until all 7 Compose services respond and collect live version/health facts."""
    import paho.mqtt.client as mqtt
    import psycopg
    import pymysql

    deadline = time.monotonic() + timeout_s
    last_err = ""

    while time.monotonic() < deadline:
        try:
            with psycopg.connect(PG_DSN, connect_timeout=5) as pg:
                with pg.cursor() as cur:
                    cur.execute("SELECT version()")
                    pg_ver = str(cur.fetchone()[0])

            mconn = pymysql.connect(
                host=MYSQL_HOST,
                port=MYSQL_PORT,
                user=MYSQL_USER,
                password=MYSQL_PASSWORD,
                database=MYSQL_DB,
                connect_timeout=5,
                autocommit=True,
            )
            try:
                with mconn.cursor() as mcur:
                    mcur.execute("SELECT VERSION()")
                    mysql_ver = str(mcur.fetchone()[0])
                    mcur.execute("SELECT @@binlog_format")
                    mysql_binlog = str(mcur.fetchone()[0])
            finally:
                mconn.close()

            neo_parsed = _neo4j_cypher("CALL dbms.components() YIELD name, versions RETURN name, versions[0]")
            neo_ver = str(neo_parsed["results"][0]["data"][0]["row"][1])

            nats_status, nats_body = _http_json(f"{NATS_MON_URL}/varz")
            if nats_status != 200:
                raise RuntimeError(f"NATS HTTP {nats_status}")
            nats_info = json.loads(nats_body)
            js_status, js_body = _http_json(f"{NATS_MON_URL}/jsz")
            if js_status != 200:
                raise RuntimeError(f"NATS JSZ HTTP {js_status}")
            js_info = json.loads(js_body)

            # Live Mosquitto MQTT connect probe
            mqtt_ready = threading.Event()

            def _on_conn(client: Any, userdata: Any, flags: Any, rc: Any, props: Any = None) -> None:
                if int(getattr(rc, "value", rc)) == 0:
                    mqtt_ready.set()

            probe = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"dev-r5-06-probe-{secrets.token_hex(4)}")
            probe.on_connect = _on_conn
            probe.connect(MOSQUITTO_HOST, MOSQUITTO_PORT, keepalive=15)
            probe.loop_start()
            try:
                if not mqtt_ready.wait(timeout=5.0):
                    raise RuntimeError("Mosquitto MQTT broker did not acknowledge CONNECT")
            finally:
                probe.loop_stop()
                probe.disconnect()

            otel_status, _ = _http_json(f"{OTEL_HEALTH}/")
            if otel_status != 200:
                raise RuntimeError(f"OTel health HTTP {otel_status}")

            ws_status, ws_body = _http_json(f"{WORKSPACE_HTTP}/api/v1/utils/health-check")
            if ws_status != 200:
                raise RuntimeError(f"Workspace health HTTP {ws_status}")

            return {
                "postgres": {"healthy": True, "version": pg_ver.split(" on ")[0]},
                "mysql": {"healthy": True, "version": mysql_ver, "binlog_format": mysql_binlog},
                "neo4j": {"healthy": True, "version": neo_ver},
                "nats": {
                    "healthy": True,
                    "version": str(nats_info.get("version", "")),
                    "jetstream_enabled": bool(js_info.get("config")),
                },
                "mosquitto": {"healthy": True, "host": MOSQUITTO_HOST, "port": MOSQUITTO_PORT},
                "otel_collector": {"healthy": True, "health_http_status": otel_status},
                "workspace": {"healthy": True, "health_http_status": ws_status, "body": json.loads(ws_body)},
            }
        except Exception as exc:
            last_err = str(exc)
            time.sleep(2.0)

    raise TimeoutError(f"7-service Docker Compose stack not ready within {timeout_s}s: {last_err}")


def _parse_mem_mib(mem_str: str) -> float:
    m = re.match(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([KMG]i?B|B)\s*$", mem_str)
    if not m:
        raise ValueError(f"Unparseable Docker memory string: {mem_str!r}")
    val = float(m.group(1))
    unit = m.group(2)
    if unit == "B":
        return val / (1024.0 * 1024.0)
    if unit in ("KiB", "KB"):
        return val / 1024.0
    if unit in ("MiB", "MB"):
        return val
    if unit in ("GiB", "GB"):
        return val * 1024.0
    raise ValueError(f"Unsupported Docker memory unit: {unit!r}")


def _collect_docker_stats() -> dict[str, Any]:
    proc = subprocess.run(
        ["docker", "stats", "--no-stream", "--format", "{{.Name}}\t{{.MemUsage}}\t{{.MemPerc}}"],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    containers: dict[str, dict[str, Any]] = {}
    total_mib = 0.0
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        name, mem_usage, mem_pct = line.split("\t")
        if not name.startswith("ppc-slice1-"):
            continue
        used_str = mem_usage.split("/")[0].strip()
        used_mib = _parse_mem_mib(used_str)
        total_mib += used_mib
        containers[name] = {
            "mem_usage_raw": mem_usage.strip(),
            "mem_used_mib": round(used_mib, 2),
            "mem_pct": mem_pct.strip(),
        }
    return {
        "container_count": len(containers),
        "total_mem_used_mib": round(total_mib, 2),
        "ram_budget_mib": RAM_BUDGET_MIB,
        "within_ram_budget": total_mib <= RAM_BUDGET_MIB,
        "containers": containers,
    }


def _case1_edi_adoption_live_pg_neo4j(tmp_dir: Path) -> dict[str, Any]:
    """Case 1: Production EDIAdoptionRegistry + gate_operation_on_edi_adoption with live Postgres & Neo4j."""
    import psycopg

    cfg0_raw = json.loads(CFG0_PATH.read_text(encoding="utf-8"))
    true_digest = canonical_cfg0_digest(cfg0_raw)
    world_id = "world-v1.0.0"
    branch_id = "scn-a-baseline"
    req_id = "REQ-EDI-CFG0-LIVE-001"

    # Stage CFG-0 payload in live PostgreSQL 17 and read it back before passing to EDIAdoptionRegistry
    with psycopg.connect(PG_DSN) as pg:
        with pg.cursor() as cur:
            cur.execute(
                """
                DROP TABLE IF EXISTS dev_r5_06_edi_cfg0_staging;
                CREATE TABLE dev_r5_06_edi_cfg0_staging (
                    request_id TEXT PRIMARY KEY,
                    cfg0_payload JSONB NOT NULL
                );
                """
            )
            cur.execute(
                "INSERT INTO dev_r5_06_edi_cfg0_staging (request_id, cfg0_payload) VALUES (%s, %s::jsonb)",
                (req_id, json.dumps(cfg0_raw, sort_keys=True)),
            )
        pg.commit()
        with pg.cursor() as cur:
            cur.execute("SELECT cfg0_payload FROM dev_r5_06_edi_cfg0_staging WHERE request_id=%s", (req_id,))
            staged_cfg0 = cur.fetchone()[0]

    live_cfg0_path = tmp_dir / "cfg0_from_live_postgres.json"
    live_cfg0_path.write_text(json.dumps(staged_cfg0, sort_keys=True), encoding="utf-8")

    # Exercise the actual production EDIAdoptionRegistry and gate_operation_on_edi_adoption on the live-read CFG-0
    edi_reg = EDIAdoptionRegistry(tmp_dir / "case1_edi_adoption.db")
    try:
        unadopted_gate_res = gate_operation_on_edi_adoption(
            edi_reg, world_id=world_id, branch_id=branch_id
        )
        unadopted_status = str(unadopted_gate_res.get("status", ""))

        prior_mismatch_rejected = False
        try:
            edi_reg.adopt_cfg0_topology(
                live_cfg0_path,
                request_id="REQ-EDI-MISSING-PRIOR",
                world_id=world_id,
                branch_id=branch_id,
                authorized_actor="usr-shift-sup",
                expected_cfg0_digest=true_digest,
                expected_prior_configuration="CFG-0",
            )
        except ValueError as exc:
            prior_mismatch_rejected = "prior configuration mismatch" in str(exc)

        digest_tamper_rejected = False
        try:
            edi_reg.adopt_cfg0_topology(
                live_cfg0_path,
                request_id="REQ-EDI-TAMPER-DIGEST",
                world_id=world_id,
                branch_id=branch_id,
                authorized_actor="usr-shift-sup",
                expected_cfg0_digest="0" * 64,
                expected_prior_configuration=None,
            )
        except ValueError as exc:
            digest_tamper_rejected = "B7 digest parity violation" in str(exc)

        adopted_receipt = edi_reg.adopt_cfg0_topology(
            live_cfg0_path,
            request_id=req_id,
            world_id=world_id,
            branch_id=branch_id,
            authorized_actor="usr-shift-sup",
            expected_cfg0_digest=true_digest,
            expected_prior_configuration=None,
        )
        adopted_outcome = str(adopted_receipt.get("outcome", ""))
        adopted_gate_res = gate_operation_on_edi_adoption(
            edi_reg, world_id=world_id, branch_id=branch_id
        )
        adopted_status = str(adopted_gate_res.get("status", ""))
    finally:
        edi_reg.close()

    receipt_digest = str(adopted_receipt["adopted_digest"])
    if receipt_digest != true_digest:
        raise RuntimeError(f"Production EDIAdoptionRegistry returned unexpected digest {receipt_digest!r}")

    # Persist production receipt in LIVE PostgreSQL 17 and read back
    with psycopg.connect(PG_DSN) as pg:
        with pg.cursor() as cur:
            cur.execute(
                """
                DROP TABLE IF EXISTS dev_r5_06_edi_adoptions;
                CREATE TABLE dev_r5_06_edi_adoptions (
                    request_id TEXT PRIMARY KEY,
                    world_id TEXT NOT NULL,
                    branch_id TEXT NOT NULL,
                    configuration_id TEXT NOT NULL,
                    cfg0_digest TEXT NOT NULL,
                    authorized_actor TEXT NOT NULL
                );
                """
            )
            cur.execute(
                "INSERT INTO dev_r5_06_edi_adoptions "
                "(request_id, world_id, branch_id, configuration_id, cfg0_digest, authorized_actor) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (
                    str(adopted_receipt["request_id"]),
                    str(adopted_receipt["world_id"]),
                    str(adopted_receipt["branch_id"]),
                    str(adopted_receipt["configuration_id"]),
                    receipt_digest,
                    str(adopted_receipt["authorized_actor"]),
                ),
            )
        pg.commit()
        with pg.cursor() as cur:
            cur.execute(
                "SELECT request_id, configuration_id, cfg0_digest FROM dev_r5_06_edi_adoptions WHERE request_id=%s",
                (req_id,),
            )
            pg_row = cur.fetchone()
    if pg_row is None:
        raise RuntimeError("Failed to read back persisted EDIAdoptionReceipt from Postgres")

    # Delete any stale Neo4j node first so readback proves this run's write succeeded
    _neo4j_cypher("MATCH (r:EDIAdoptionReceipt {request_id: $req}) DETACH DELETE r", {"req": req_id})
    _neo4j_cypher(
        "CREATE (r:EDIAdoptionReceipt {request_id: $req, world_id: $wid, branch_id: $bid, "
        "configuration_id: $cfg, cfg0_digest: $dig}) RETURN r.request_id",
        {
            "req": req_id,
            "wid": world_id,
            "bid": branch_id,
            "cfg": str(adopted_receipt["configuration_id"]),
            "dig": receipt_digest,
        },
    )
    neo_read = _neo4j_cypher(
        "MATCH (r:EDIAdoptionReceipt {request_id: $req}) RETURN r.cfg0_digest",
        {"req": req_id},
    )
    neo_digest = str(neo_read["results"][0]["data"][0]["row"][0])

    passed = (
        unadopted_status == "DENIED_MISSING_EDI_ADOPTION"
        and prior_mismatch_rejected
        and digest_tamper_rejected
        and adopted_outcome == "ADOPTED"
        and adopted_status == "ALLOWED"
        and str(pg_row[2]) == true_digest
        and neo_digest == true_digest
    )
    return {
        "case": "case_1_edi_adoption_live_postgres_neo4j",
        "stores_exercised": ["edi_adoption_registry", "postgres:17", "neo4j:5.26.33"],
        "unadopted_gate": unadopted_status,
        "prior_mismatch_rejected": prior_mismatch_rejected,
        "digest_tamper_rejected": digest_tamper_rejected,
        "post_adoption_outcome": adopted_outcome,
        "adopted_gate": adopted_status,
        "postgres_persisted_digest_matches": str(pg_row[2]) == true_digest,
        "neo4j_projected_digest_matches": neo_digest == true_digest,
        "passed": passed,
    }


def _case2_finance_outage_live_pg_http(tmp_dir: Path) -> dict[str, Any]:
    """Case 2: Live Postgres Argon2id RBAC + PolicyGateService + FinancePostingOutboxAdapter over loopback HTTP."""
    import psycopg

    auth = PostgresAuthRBACStore(PG_DSN, signing_secret=secrets.token_hex(24))
    gate = PolicyGateService(THRESHOLDS_PATH, tmp_dir / "case2_policy.db")
    t_action = datetime(2026, 6, 15, 8, 40, tzinfo=timezone.utc)
    run_pw = secrets.token_urlsafe(18)
    idem_key = "idem-dev06-live-fin-01"
    try:
        auth.seed_fixture_accounts(run_pw, update_existing_passwords=True)
        sup_tok = auth.issue_token("shift_supervisor", run_pw)
        if sup_tok is None:
            raise RuntimeError("PostgresAuthRBACStore failed to issue shift_supervisor token")
        action_payload = {
            "unit": "4B",
            "baseline_feed_bbl_per_day": 30000.0,
            "feed_bbl_per_day": 28500.0,
            "rate_change_bbl_per_day": 1500.0,
            "rate_change_pct": 5.0,
        }
        prop = gate.submit_proposal(
            proposal_id="PROP-DEV06-LIVE-FIN-01",
            branch_id="scn-a-baseline",
            action_type="feed_rate_change_inside_envelope",
            proposer_id="usr-agent-1",
            proposer_is_agent=True,
            payload=action_payload,
            metrics={"margin_effect_usd": 85000.0, "rate_change_bbl_per_day": 1500.0, "rate_change_pct": 5.0},
            now_utc=t_action,
            expected_source_revision="rev-1",
        )
        authz = gate.authorize_proposal_with_session(
            auth_store=auth,
            token=sup_tok,
            auth_id="AUTH-DEV06-LIVE-FIN-01",
            proposal_id="PROP-DEV06-LIVE-FIN-01",
            branch_id="scn-a-baseline",
            payload_digest=prop["payload_digest"],
            now_utc=t_action,
        )
        if authz.get("status") != "AUTHORIZED":
            raise RuntimeError(f"Expected AUTHORIZED from PolicyGateService, got {authz}")
        exec_rcpt = gate.execute_authorized_action(
            idempotency_key=idem_key,
            proposal_id="PROP-DEV06-LIVE-FIN-01",
            auth_id="AUTH-DEV06-LIVE-FIN-01",
            branch_id="scn-a-baseline",
            payload=action_payload,
            now_utc=t_action,
            current_source_revision="rev-1",
        )
    finally:
        gate.close()
        auth.close()

    # Explicitly enforce PolicyGateService execution status (never hardcode "EXECUTED")
    exec_status = str(exec_rcpt.get("status", ""))
    if exec_status != "EXECUTED":
        raise RuntimeError(f"PolicyGateService did not execute authorized action: {exec_rcpt}")
    receipt_key = str(exec_rcpt.get("idempotency_key") or "")
    if receipt_key != idem_key:
        raise RuntimeError(f"PolicyGateService receipt idempotency_key mismatch: {exec_rcpt}")

    # Persist actual PolicyGateService receipt status into LIVE PostgreSQL 17
    with psycopg.connect(PG_DSN) as pg:
        with pg.cursor() as cur:
            cur.execute(
                """
                DROP TABLE IF EXISTS dev_r5_06_finance_outbox;
                DROP TABLE IF EXISTS dev_r5_06_action_receipts;
                CREATE TABLE dev_r5_06_action_receipts (
                    idempotency_key TEXT PRIMARY KEY,
                    proposal_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    payload_digest TEXT NOT NULL
                );
                CREATE TABLE dev_r5_06_finance_outbox (
                    idempotency_key TEXT PRIMARY KEY REFERENCES dev_r5_06_action_receipts(idempotency_key),
                    margin_effect_usd DOUBLE PRECISION NOT NULL,
                    posting_status TEXT NOT NULL,
                    finance_posting_id TEXT
                );
                """
            )
            cur.execute(
                "INSERT INTO dev_r5_06_action_receipts (idempotency_key, proposal_id, status, payload_digest) "
                "VALUES (%s, %s, %s, %s)",
                (receipt_key, str(exec_rcpt["proposal_id"]), exec_status, str(exec_rcpt["payload_digest"])),
            )
            cur.execute(
                "INSERT INTO dev_r5_06_finance_outbox (idempotency_key, margin_effect_usd, posting_status) "
                "VALUES (%s, %s, %s)",
                (receipt_key, 85000.0, "PENDING"),
            )
        pg.commit()

        # Exercise production FinancePostingOutboxAdapter against unreachable port (outage) then live HTTP receiver
        fin_adapter = FinancePostingOutboxAdapter()

        def _down_http_transport(env: Mapping[str, Any]) -> dict[str, Any]:
            try:
                _http_json("http://127.0.0.1:1/finance/post", method="POST", payload=dict(env), timeout=2.0)
            except (urllib.error.URLError, OSError) as exc:
                raise ConnectionError(f"DOWNSTREAM_FINANCE_UNAVAILABLE: {exc}") from exc
            return {"status": "UNEXPECTED"}

        fin_outage = fin_adapter.post_action_effect(
            action_receipt_id=receipt_key,
            idempotency_key=idem_key,
            estimated_margin_effect_usd=85000.0,
            finance_transport_fn=_down_http_transport,
        )
        outage_status = str(fin_outage.get("status", ""))
        outage_deferred_depth = int(fin_outage.get("deferred_outbox_depth", -1))
        with pg.cursor() as cur:
            cur.execute(
                "UPDATE dev_r5_06_finance_outbox SET posting_status=%s WHERE idempotency_key=%s",
                (outage_status, idem_key),
            )
        pg.commit()

        posted_keys: dict[str, str] = {}
        post_http_calls = {"count": 0}

        class _FinanceHandler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                k = str(body["idempotency_key"])
                post_http_calls["count"] += 1
                if k not in posted_keys:
                    posted_keys[k] = f"FIN-LIVE-{body['action_receipt_id']}"
                resp = json.dumps({"finance_posting_id": posted_keys[k], "status": "POSTED"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(resp)

            def log_message(self, format: str, *args: Any) -> None:
                return

        srv = HTTPServer(("127.0.0.1", 0), _FinanceHandler)
        port = int(srv.server_address[1])
        t_srv = threading.Thread(target=srv.serve_forever, daemon=True)
        t_srv.start()
        try:
            def _up_http_transport(env: Mapping[str, Any]) -> dict[str, Any]:
                code, raw_resp = _http_json(
                    f"http://127.0.0.1:{port}/finance/post",
                    method="POST",
                    payload=dict(env),
                )
                if code != 200:
                    raise RuntimeError(f"Finance endpoint HTTP {code}")
                return json.loads(raw_resp)

            fin_recovered = fin_adapter.post_action_effect(
                action_receipt_id=receipt_key,
                idempotency_key=idem_key,
                estimated_margin_effect_usd=85000.0,
                finance_transport_fn=_up_http_transport,
            )
            fin_dup = fin_adapter.post_action_effect(
                action_receipt_id=receipt_key,
                idempotency_key=idem_key,
                estimated_margin_effect_usd=85000.0,
                finance_transport_fn=_up_http_transport,
            )
        finally:
            srv.shutdown()
            srv.server_close()

        recovery_status = str(fin_recovered.get("status", ""))
        recovered_outbox_depth = int(fin_recovered.get("deferred_outbox_depth", -1))
        replay_status = str(fin_dup.get("status", ""))
        fin_posting_id = str(fin_recovered.get("finance_posting_id") or posted_keys.get(idem_key, ""))

        with pg.cursor() as cur:
            cur.execute(
                "UPDATE dev_r5_06_finance_outbox SET posting_status=%s, finance_posting_id=%s WHERE idempotency_key=%s",
                (recovery_status, fin_posting_id, idem_key),
            )
        pg.commit()

        with pg.cursor() as cur:
            cur.execute("SELECT status FROM dev_r5_06_action_receipts WHERE idempotency_key=%s", (idem_key,))
            op_receipt_status = str(cur.fetchone()[0])
            cur.execute(
                "SELECT posting_status, finance_posting_id FROM dev_r5_06_finance_outbox WHERE idempotency_key=%s",
                (idem_key,),
            )
            final_fin_status, final_fin_id = cur.fetchone()

    passed = (
        exec_status == "EXECUTED"
        and outage_status == "FINANCE_POSTING_DEFERRED_OUTBOX"
        and outage_deferred_depth == 1
        and recovery_status == "FINANCE_POSTED"
        and recovered_outbox_depth == 0
        and replay_status == "IDEMPOTENT_ALREADY_POSTED"
        and op_receipt_status == "EXECUTED"
        and final_fin_status == "FINANCE_POSTED"
        and post_http_calls["count"] == 1
        and len(posted_keys) == 1
    )
    return {
        "case": "case_2_finance_outage_live_postgres_http",
        "stores_exercised": ["postgres:17", "policy_gate_service", "finance_outbox_adapter", "loopback_http_finance"],
        "policy_gate_exec_status": exec_status,
        "outage_status": outage_status,
        "outage_deferred_outbox_depth": outage_deferred_depth,
        "operational_receipt_preserved_status": op_receipt_status,
        "recovery_status": recovery_status,
        "recovered_outbox_depth": recovered_outbox_depth,
        "duplicate_replay_status": replay_status,
        "finance_http_post_count": post_http_calls["count"],
        "finance_posting_id": str(final_fin_id),
        "passed": passed,
    }


def _case3_6h_shift_live_pg_mqtt_otel() -> dict[str, Any]:
    """Case 3: 6-hour 1-min shift kernel stepped live into Postgres historian + MQTT + OTel."""
    import paho.mqtt.client as mqtt
    import psycopg

    t0 = datetime(2026, 6, 15, 8, 0, tzinfo=timezone.utc)
    t_derate = datetime(2026, 6, 15, 8, 10, tzinfo=timezone.utc)
    t_fork = datetime(2026, 6, 15, 8, 40, tzinfo=timezone.utc)
    t_shift_end = datetime(2026, 6, 15, 14, 0, tzinfo=timezone.utc)

    shift_base = RefineryWorldKernel(
        WorldState("world-v1.0.0", "scn-a-6h-baseline", 42, t0), step_seconds=60, fixture_mode=True
    )
    shift_base.schedule_event(
        WorldEvent("EVT-DERATE-K201", t_derate, "HCU_COMPRESSOR_DERATE", {"compressor_circ_fraction": 0.75})
    )

    # Step minute-by-minute through all 360 steps, capturing ACTUAL simulation output at each minute
    sim_step_rows: list[tuple[int, str, str, float]] = []
    ckpt_0840: dict[str, Any] | None = None
    for minute_idx in range(1, 361):
        target_t = t0 + timedelta(minutes=minute_idx)
        shift_base.advance_to(target_t)
        sim_step_rows.append(
            (
                minute_idx,
                shift_base.state.branch_id,
                shift_base.state.current_time_utc.isoformat(),
                float(shift_base.state.hcu_cumulative_processed_bbl),
            )
        )
        if target_t == t_fork:
            ckpt_0840 = shift_base.checkpoint()

    if ckpt_0840 is None:
        raise RuntimeError("08:40Z checkpoint was not captured")

    # Persist checkpoint digest metadata + all 360 simulated minute rows into LIVE PostgreSQL 17
    with psycopg.connect(PG_DSN) as pg:
        with pg.cursor() as cur:
            cur.execute(
                """
                DROP TABLE IF EXISTS dev_r5_06_shift_telemetry;
                DROP TABLE IF EXISTS dev_r5_06_checkpoints;
                CREATE TABLE dev_r5_06_checkpoints (
                    checkpoint_id TEXT PRIMARY KEY,
                    branch_id TEXT NOT NULL,
                    payload JSONB NOT NULL
                );
                CREATE TABLE dev_r5_06_shift_telemetry (
                    step_idx INTEGER PRIMARY KEY,
                    branch_id TEXT NOT NULL,
                    sim_time_utc TEXT NOT NULL,
                    hcu_cum_bbl DOUBLE PRECISION NOT NULL
                );
                """
            )
            ckpt_meta = {
                "state_digest": ckpt_0840["state_digest"],
                "scheduled_digest": ckpt_0840["scheduled_digest"],
                "checkpoint_digest": ckpt_0840["checkpoint_digest"],
                "step_seconds": ckpt_0840["step_seconds"],
                "fixture_mode": ckpt_0840["fixture_mode"],
                "sim_time_utc": ckpt_0840["state"].current_time_utc.isoformat(),
                "hcu_cumulative_processed_bbl": ckpt_0840["state"].hcu_cumulative_processed_bbl,
            }
            cur.execute(
                "INSERT INTO dev_r5_06_checkpoints (checkpoint_id, branch_id, payload) VALUES (%s, %s, %s::jsonb)",
                ("CKPT-0840Z-LIVE", "scn-a-6h-baseline", json.dumps(ckpt_meta)),
            )
            cur.executemany(
                "INSERT INTO dev_r5_06_shift_telemetry (step_idx, branch_id, sim_time_utc, hcu_cum_bbl) "
                "VALUES (%s, %s, %s, %s)",
                sim_step_rows,
            )
        pg.commit()

        with pg.cursor() as cur:
            cur.execute("SELECT payload FROM dev_r5_06_checkpoints WHERE checkpoint_id=%s", ("CKPT-0840Z-LIVE",))
            reloaded_ckpt_meta = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*), MAX(hcu_cum_bbl) FROM dev_r5_06_shift_telemetry")
            pg_telemetry_rows, pg_max_bbl = cur.fetchone()

    ckpt_digest_verified_in_pg = reloaded_ckpt_meta["checkpoint_digest"] == ckpt_0840["checkpoint_digest"]
    if not ckpt_digest_verified_in_pg:
        raise RuntimeError("Postgres checkpoint digest readback mismatch")

    shift_child = RefineryWorldKernel.from_checkpoint(ckpt_0840, branch_id="scn-a-6h-child-24k")
    shift_child.schedule_event(
        WorldEvent("EVT-SET-24K", t_fork, "HCU_FEED_SETPOINT", {"requested_feed_bbl_per_day": 24000.0})
    )
    shift_replay = RefineryWorldKernel.from_checkpoint(ckpt_0840)
    shift_child.advance_to(t_shift_end)
    shift_replay.advance_to(t_shift_end)

    steps_executed = int((shift_base.state.current_time_utc - t0).total_seconds() // 60)

    # Publish shift telemetry milestone over LIVE Mosquitto 2.0 MQTT and confirm live subscriber receipt
    mqtt_received: list[str] = []
    mqtt_evt = threading.Event()
    topic = "ppc/dev_r5_06/shift/telemetry"

    def _on_connect(client: Any, userdata: Any, flags: Any, rc: Any, props: Any = None) -> None:
        client.subscribe(topic, qos=1)

    def _on_message(client: Any, userdata: Any, msg: Any) -> None:
        mqtt_received.append(msg.payload.decode("utf-8"))
        mqtt_evt.set()

    sub = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"dev-r5-06-sub-{secrets.token_hex(4)}")
    sub.on_connect = _on_connect
    sub.on_message = _on_message
    sub.connect(MOSQUITTO_HOST, MOSQUITTO_PORT, keepalive=30)
    sub.loop_start()
    time.sleep(0.3)
    try:
        pub = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"dev-r5-06-pub-{secrets.token_hex(4)}")
        pub.connect(MOSQUITTO_HOST, MOSQUITTO_PORT, keepalive=30)
        pub.loop_start()
        pub_payload = json.dumps(
            {
                "branch_id": "scn-a-6h-baseline",
                "steps": steps_executed,
                "hcu_cum_bbl": round(shift_base.state.hcu_cumulative_processed_bbl, 6),
                "digest": shift_base.state.digest(),
            }
        )
        info = pub.publish(topic, pub_payload, qos=1)
        info.wait_for_publish(timeout=5.0)
        mqtt_evt.wait(timeout=5.0)
        pub.loop_stop()
        pub.disconnect()
    finally:
        sub.loop_stop()
        sub.disconnect()

    # Emit live OTLP trace span to LIVE OpenTelemetry Collector (4318/v1/traces)
    now_ns = str(int(time.time() * 1e9))
    otlp_span = {
        "resourceSpans": [
            {
                "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "ppc-dev-r5-06-runner"}}]},
                "scopeSpans": [
                    {
                        "scope": {"name": "dev_r5_06_live_compose"},
                        "spans": [
                            {
                                "traceId": secrets.token_hex(16),
                                "spanId": secrets.token_hex(8),
                                "name": "dev_r5_06_6h_shift_baseline",
                                "kind": 1,
                                "startTimeUnixNano": now_ns,
                                "endTimeUnixNano": str(int(now_ns) + 1000000),
                            }
                        ],
                    }
                ],
            }
        ]
    }
    otel_http_code, _ = _http_json(f"{OTEL_HTTP}/v1/traces", method="POST", payload=otlp_span)

    expected_base_bbl = (10.0 / 1440.0) * 36000.0 + (350.0 / 1440.0) * 30000.0
    expected_child_bbl = (10.0 / 1440.0) * 36000.0 + (30.0 / 1440.0) * 30000.0 + (320.0 / 1440.0) * 24000.0
    base_max_res = abs(shift_base.state.hcu_cumulative_processed_bbl - expected_base_bbl)
    child_max_res = abs(shift_child.state.hcu_cumulative_processed_bbl - expected_child_bbl)
    replay_exact = shift_base.state.digest() == shift_replay.state.digest()
    fork_diverged = shift_base.state.digest() != shift_child.state.digest()

    passed = (
        steps_executed == 360
        and base_max_res <= 1e-9
        and child_max_res <= 1e-9
        and ckpt_digest_verified_in_pg
        and replay_exact
        and fork_diverged
        and int(pg_telemetry_rows) == 360
        and abs(float(pg_max_bbl) - shift_base.state.hcu_cumulative_processed_bbl) <= 1e-12
        and len(mqtt_received) == 1
        and otel_http_code == 200
    )
    return {
        "case": "case_3_6h_shift_live_postgres_mosquitto_otel",
        "stores_exercised": ["postgres:17", "mosquitto:2.0", "otel-collector:0.114.0"],
        "steps_executed": steps_executed,
        "postgres_telemetry_rows": int(pg_telemetry_rows),
        "baseline_residual_bbl": base_max_res,
        "child_fork_residual_bbl": child_max_res,
        "checkpoint_digest_verified_in_postgres": ckpt_digest_verified_in_pg,
        "in_memory_checkpoint_replay_exact": replay_exact,
        "fork_diverged": fork_diverged,
        "mosquitto_messages_received": len(mqtt_received),
        "otel_otlp_http_status": otel_http_code,
        "passed": passed,
    }


def _load_outbox_module() -> Any:
    mod_path = REPO_ROOT / "source-systems" / "refinery" / "outbox_store.py"
    spec = importlib.util.spec_from_file_location("ppc_dev_r5_06_outbox_store", str(mod_path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {mod_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


async def _cases4_and_5_live_nats_pg_mysql_delta(tmp_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Cases 4 & 5: Production TransactionalOutboxSourceStore + AtomicStagingInboxService over live NATS, MySQL, Postgres & Delta."""
    import nats
    import psycopg
    import pymysql

    outbox_mod = _load_outbox_module()
    nc = await nats.connect(NATS_URL)
    js = nc.jetstream()
    try:
        for stream_name, subj in (("DEV_R5_06_SCNA", "ppc.dev_r5_06.scna.>"), ("DEV_R5_06_SCNB", "ppc.dev_r5_06.scnb.>")):
            try:
                await js.delete_stream(stream_name)
            except Exception:
                pass
            await js.add_stream(name=stream_name, subjects=[subj])

        with psycopg.connect(PG_DSN) as pg:
            with pg.cursor() as cur:
                cur.execute(
                    """
                    DROP TABLE IF EXISTS dev_r5_06_inbox_receipts;
                    DROP TABLE IF EXISTS dev_r5_06_silver_staging;
                    CREATE TABLE dev_r5_06_silver_staging (
                        delivery_key TEXT PRIMARY KEY,
                        branch_id TEXT NOT NULL,
                        event_id TEXT NOT NULL,
                        payload_json JSONB NOT NULL,
                        delta_committed BOOLEAN NOT NULL DEFAULT FALSE
                    );
                    CREATE TABLE dev_r5_06_inbox_receipts (
                        delivery_key TEXT PRIMARY KEY,
                        payload_digest TEXT NOT NULL,
                        receipt_status TEXT NOT NULL
                    );
                    """
                )
            pg.commit()

            def _pg_mirror_stage(ev: Mapping[str, Any], status: str) -> None:
                if status != "APPLIED":
                    return
                with pg.cursor() as cur:
                    cur.execute(
                        "INSERT INTO dev_r5_06_silver_staging (delivery_key, branch_id, event_id, payload_json) "
                        "VALUES (%s, %s, %s, %s::jsonb) ON CONFLICT (delivery_key) DO NOTHING",
                        (str(ev["delivery_key"]), str(ev["branch_id"]), str(ev["event_id"]), str(ev["payload_json"])),
                    )
                    cur.execute(
                        "INSERT INTO dev_r5_06_inbox_receipts (delivery_key, payload_digest, receipt_status) "
                        "VALUES (%s, %s, %s) ON CONFLICT (delivery_key) DO NOTHING",
                        (str(ev["delivery_key"]), str(ev["payload_digest"]), status),
                    )
                pg.commit()

            # ---- Case 4: Scenario A Crash Point 1 (live NATS redelivery) + Quarantine + Crash Point 2 (Delta) ----
            src_a = outbox_mod.TransactionalOutboxSourceStore(tmp_dir / "scn_a_live_src.db", "refinery_sqlite")
            inbox_a = AtomicStagingInboxService(tmp_dir / "scn_a_live_inbox.db")
            delta_a_dir = tmp_dir / "delta_scn_a_live"
            try:
                src_a.commit_with_outbox(
                    branch_id="scn-a-baseline",
                    partition_key="unit:4B",
                    source_tx_id="TX-SCN-A-CP1-CP2",
                    event_id="EVT-DERATE-K201",
                    delivery_key="refinery_sqlite:scn-a-baseline:unit:4B:rev1",
                    native_entity_key="4B",
                    source_revision=1,
                    event_type="HCU_COMPRESSOR_DERATE",
                    effective_at_utc="2026-06-15T08:10:00Z",
                    recorded_at_utc="2026-06-15T08:10:05Z",
                    payload={"unit": "4B", "compressor": "K-201", "compressor_circ_fraction": 0.75},
                )
                ev_a = asdict(src_a.fetch_pending_outbox()[0])
                ev_a["published_at_utc"] = "2026-06-15T08:15:30Z"

                # Transport full production outbox envelope over LIVE NATS JetStream
                await js.publish("ppc.dev_r5_06.scna.derate", json.dumps(ev_a, sort_keys=True).encode("utf-8"))
                psub_a = await js.pull_subscribe("ppc.dev_r5_06.scna.derate", durable="dev_r5_06_scna_consumer")

                msg1 = (await psub_a.fetch(1, timeout=5))[0]
                live_ev_a1 = json.loads(msg1.data.decode("utf-8"))
                cp1_caught = False
                try:
                    inbox_a.consume_event(live_ev_a1, inject_crash_after_staging_before_ack=True)
                except RuntimeError as exc:
                    if "INJECTED_CRASH_POINT_1" in str(exc):
                        cp1_caught = True
                        _pg_mirror_stage(live_ev_a1, "APPLIED")
                        await msg1.nak()
                    else:
                        raise

                # Live NATS JetStream redelivery (num_delivered == 2) -> production AtomicStagingInboxService dedupe
                msg2 = (await psub_a.fetch(1, timeout=5))[0]
                cp1_num_delivered = int(msg2.metadata.num_delivered)
                live_ev_a2 = json.loads(msg2.data.decode("utf-8"))
                cp1_redeliver = inbox_a.consume_event(live_ev_a2)
                cp1_redeliver_status = str(cp1_redeliver.status)
                await msg2.ack()

                # Conflicting payload digest on same delivery_key -> production CONFLICT_QUARANTINED with 0 mutation
                tampered_a = dict(live_ev_a2)
                tampered_a["payload_json"] = json.dumps(
                    {"unit": "4B", "compressor": "K-201", "compressor_circ_fraction": 0.50}, sort_keys=True
                )
                tampered_a["payload_digest"] = hashlib.sha256(tampered_a["payload_json"].encode("utf-8")).hexdigest()
                conflict_res = inbox_a.consume_event(tampered_a)
                conflict_status = str(conflict_res.status)

                inbox_a_staging_count = inbox_a.staging_count()
                with pg.cursor() as cur:
                    cur.execute("SELECT COUNT(*) FROM dev_r5_06_silver_staging WHERE branch_id='scn-a-baseline'")
                    scn_a_pg_rows = int(cur.fetchone()[0])

                sink_a_calls = {"count": 0}

                def _sink_a(*, table_name: str, rows: list[dict[str, Any]], txn_app_id: str, txn_version: int) -> None:
                    _ = table_name
                    sink_a_calls["count"] += 1
                    write_delta_table_idempotent(
                        delta_a_dir,
                        [{"delivery_key": str(r["delivery_key"]), "event_id": str(r["event_id"])} for r in rows],
                        txn_app_id=txn_app_id,
                        txn_version=txn_version,
                    )

                scn_a_cp2_caught = False
                try:
                    inbox_a.publish_staging_to_delta_idempotent(
                        txn_app_id="dev_r5_06_live_scn_a",
                        txn_version=1,
                        table_name="hcu_events",
                        source_system="refinery_sqlite",
                        branch_id="scn-a-baseline",
                        sink_commit_fn=_sink_a,
                        inject_crash_after_sink_before_mark=True,
                    )
                except RuntimeError as exc:
                    if "INJECTED_CRASH_POINT_2" in str(exc):
                        scn_a_cp2_caught = True
                    else:
                        raise

                scn_a_cp2_retry = inbox_a.publish_staging_to_delta_idempotent(
                    txn_app_id="dev_r5_06_live_scn_a",
                    txn_version=1,
                    table_name="hcu_events",
                    source_system="refinery_sqlite",
                    branch_id="scn-a-baseline",
                    sink_commit_fn=_sink_a,
                )
                scn_a_cp2_ledger = inbox_a.publish_staging_to_delta_idempotent(
                    txn_app_id="dev_r5_06_live_scn_a",
                    txn_version=1,
                    table_name="hcu_events",
                    source_system="refinery_sqlite",
                    branch_id="scn-a-baseline",
                    sink_commit_fn=_sink_a,
                )
                with pg.cursor() as cur:
                    cur.execute("UPDATE dev_r5_06_silver_staging SET delta_committed=TRUE WHERE branch_id='scn-a-baseline'")
                pg.commit()
                scn_a_delta_rows = query_delta_readonly_duckdb(delta_a_dir)
            finally:
                src_a.close()
                inbox_a.close()

            scn_a_cp2_retry_status = str(scn_a_cp2_retry.get("status", ""))
            scn_a_cp2_ledger_status = str(scn_a_cp2_ledger.get("status", ""))

            case4 = {
                "case": "case_4_scn_a_cp1_cp2_live_nats_postgres_delta",
                "stores_exercised": [
                    "transactional_outbox_source_store",
                    "atomic_staging_inbox_service",
                    "nats:2.10-jetstream",
                    "postgres:17",
                    "delta_lake",
                ],
                "cp1_caught": cp1_caught,
                "nats_redelivery_num_delivered": cp1_num_delivered,
                "cp1_redeliver_status": cp1_redeliver_status,
                "conflict_quarantine_status": conflict_status,
                "inbox_staging_rows": inbox_a_staging_count,
                "postgres_staging_rows": scn_a_pg_rows,
                "cp2_caught": scn_a_cp2_caught,
                "sink_call_count": sink_a_calls["count"],
                "cp2_retry_status": scn_a_cp2_retry_status,
                "cp2_subsequent_retry_status": scn_a_cp2_ledger_status,
                "delta_row_count": len(scn_a_delta_rows),
                "passed": (
                    cp1_caught
                    and cp1_num_delivered == 2
                    and cp1_redeliver_status == "IDEMPOTENT_DUPLICATE"
                    and conflict_status == "CONFLICT_QUARANTINED"
                    and inbox_a_staging_count == 1
                    and scn_a_pg_rows == 1
                    and scn_a_cp2_caught
                    and sink_a_calls["count"] == 2
                    and scn_a_cp2_retry_status == "PUBLISHED"
                    and scn_a_cp2_ledger_status == "IDEMPOTENT_ALREADY_PUBLISHED"
                    and len(scn_a_delta_rows) == 1
                ),
            }

            # ---- Case 5: Scenario B (S2-M1 500 bbl) LIVE MySQL 8.4 -> NATS -> AtomicStagingInboxService -> Delta CP2 ----
            src_b = outbox_mod.TransactionalOutboxSourceStore(tmp_dir / "scn_b_live_src.db", "logistics_sqlite")
            inbox_b = AtomicStagingInboxService(tmp_dir / "scn_b_live_inbox.db")
            delta_b_dir = tmp_dir / "delta_scn_b_live"
            try:
                src_b.commit_with_outbox(
                    branch_id="scn-b-s2",
                    partition_key="tank:TK-101H",
                    source_tx_id="TX-S2-M1-CP2",
                    event_id="S2-M1",
                    delivery_key="logistics_sqlite:scn-b-s2:tank:TK-101H:S2-M1:v1",
                    native_entity_key="TK-101H",
                    source_revision=1,
                    event_type="CRUDE_RECEIPT_HOLD",
                    effective_at_utc="2026-06-15T08:00:00Z",
                    recorded_at_utc="2026-06-15T08:05:00Z",
                    payload={"movement_id": "S2-M1", "tank_id": "TK-101H", "receipt_bbl": 500.0},
                )
                ev_b = asdict(src_b.fetch_pending_outbox()[0])
                ev_b["published_at_utc"] = "2026-06-15T08:05:00Z"

                # Persist full outbox envelope through LIVE MySQL 8.4 InnoDB transaction and read back before NATS publish
                mconn = pymysql.connect(
                    host=MYSQL_HOST,
                    port=MYSQL_PORT,
                    user=MYSQL_USER,
                    password=MYSQL_PASSWORD,
                    database=MYSQL_DB,
                    autocommit=False,
                )
                try:
                    with mconn.cursor() as mcur:
                        mcur.execute("DROP TABLE IF EXISTS dev_r5_06_logistics_outbox")
                        mcur.execute(
                            """
                            CREATE TABLE dev_r5_06_logistics_outbox (
                                delivery_key VARCHAR(128) PRIMARY KEY,
                                envelope_json JSON NOT NULL,
                                dispatched BOOLEAN NOT NULL DEFAULT FALSE
                            ) ENGINE=InnoDB
                            """
                        )
                        mcur.execute(
                            "INSERT INTO dev_r5_06_logistics_outbox (delivery_key, envelope_json) VALUES (%s, %s)",
                            (str(ev_b["delivery_key"]), json.dumps(ev_b, sort_keys=True)),
                        )
                    mconn.commit()
                    with mconn.cursor() as mcur:
                        mcur.execute(
                            "SELECT delivery_key, envelope_json FROM dev_r5_06_logistics_outbox WHERE NOT dispatched"
                        )
                        row_b = mcur.fetchone()
                    ev_b_from_mysql = json.loads(row_b[1]) if isinstance(row_b[1], str) else row_b[1]
                    await js.publish("ppc.dev_r5_06.scnb.s2m1", json.dumps(ev_b_from_mysql, sort_keys=True).encode("utf-8"))
                    with mconn.cursor() as mcur:
                        mcur.execute(
                            "UPDATE dev_r5_06_logistics_outbox SET dispatched=TRUE WHERE delivery_key=%s",
                            (str(row_b[0]),),
                        )
                    mconn.commit()
                    with mconn.cursor() as mcur:
                        mcur.execute("SELECT COUNT(*) FROM dev_r5_06_logistics_outbox WHERE dispatched=TRUE")
                        mysql_dispatched_rows = int(mcur.fetchone()[0])
                finally:
                    mconn.close()

                psub_b = await js.pull_subscribe("ppc.dev_r5_06.scnb.s2m1", durable="dev_r5_06_scnb_consumer")
                msg_b = (await psub_b.fetch(1, timeout=5))[0]
                live_ev_b = json.loads(msg_b.data.decode("utf-8"))
                b_stage_res = inbox_b.consume_event(live_ev_b)
                b_stage_status = str(b_stage_res.status)
                _pg_mirror_stage(live_ev_b, b_stage_status)
                await msg_b.ack()

                sink_b_calls = {"count": 0}

                def _sink_b(*, table_name: str, rows: list[dict[str, Any]], txn_app_id: str, txn_version: int) -> None:
                    _ = table_name
                    sink_b_calls["count"] += 1
                    write_delta_table_idempotent(
                        delta_b_dir,
                        [
                            {
                                "delivery_key": str(r["delivery_key"]),
                                "event_id": str(r["event_id"]),
                                "tank_id": str(json.loads(r["payload_json"])["tank_id"]),
                                "receipt_bbl": float(json.loads(r["payload_json"])["receipt_bbl"]),
                            }
                            for r in rows
                        ],
                        txn_app_id=txn_app_id,
                        txn_version=txn_version,
                    )

                scn_b_cp2_caught = False
                try:
                    inbox_b.publish_staging_to_delta_idempotent(
                        txn_app_id="dev_r5_06_live_scn_b",
                        txn_version=1,
                        table_name="tank_movements",
                        source_system="logistics_sqlite",
                        branch_id="scn-b-s2",
                        sink_commit_fn=_sink_b,
                        inject_crash_after_sink_before_mark=True,
                    )
                except RuntimeError as exc:
                    if "INJECTED_CRASH_POINT_2" in str(exc):
                        scn_b_cp2_caught = True
                    else:
                        raise

                scn_b_cp2_retry = inbox_b.publish_staging_to_delta_idempotent(
                    txn_app_id="dev_r5_06_live_scn_b",
                    txn_version=1,
                    table_name="tank_movements",
                    source_system="logistics_sqlite",
                    branch_id="scn-b-s2",
                    sink_commit_fn=_sink_b,
                )
                scn_b_cp2_ledger = inbox_b.publish_staging_to_delta_idempotent(
                    txn_app_id="dev_r5_06_live_scn_b",
                    txn_version=1,
                    table_name="tank_movements",
                    source_system="logistics_sqlite",
                    branch_id="scn-b-s2",
                    sink_commit_fn=_sink_b,
                )
                with pg.cursor() as cur:
                    cur.execute("UPDATE dev_r5_06_silver_staging SET delta_committed=TRUE WHERE branch_id='scn-b-s2'")
                pg.commit()
                scn_b_delta_rows = query_delta_readonly_duckdb(delta_b_dir)
            finally:
                src_b.close()
                inbox_b.close()

            scn_b_cp2_retry_status = str(scn_b_cp2_retry.get("status", ""))
            scn_b_cp2_ledger_status = str(scn_b_cp2_ledger.get("status", ""))
            credited_bbl = sum(float(r["receipt_bbl"]) for r in scn_b_delta_rows)

            case5 = {
                "case": "case_5_scn_b_cp2_live_mysql_nats_postgres_delta",
                "stores_exercised": [
                    "transactional_outbox_source_store",
                    "atomic_staging_inbox_service",
                    "mysql:8.4",
                    "nats:2.10-jetstream",
                    "postgres:17",
                    "delta_lake",
                ],
                "mysql_outbox_dispatched_rows": mysql_dispatched_rows,
                "inbox_stage_status": b_stage_status,
                "cp2_caught": scn_b_cp2_caught,
                "sink_call_count": sink_b_calls["count"],
                "cp2_retry_status": scn_b_cp2_retry_status,
                "cp2_subsequent_retry_status": scn_b_cp2_ledger_status,
                "delta_row_count": len(scn_b_delta_rows),
                "credited_receipt_bbl": credited_bbl,
                "passed": (
                    mysql_dispatched_rows == 1
                    and b_stage_status == "APPLIED"
                    and scn_b_cp2_caught
                    and sink_b_calls["count"] == 2
                    and scn_b_cp2_retry_status == "PUBLISHED"
                    and scn_b_cp2_ledger_status == "IDEMPOTENT_ALREADY_PUBLISHED"
                    and len(scn_b_delta_rows) == 1
                    and abs(credited_bbl - 500.0) <= 1e-9
                ),
            }
            return case4, case5
    finally:
        await nc.close()


def _git_head_metadata() -> tuple[str, bool]:
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(REPO_ROOT), capture_output=True, text=True, check=True
    ).stdout.strip()
    dirty = bool(
        subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    )
    return head, dirty


def run_dev_r5_06_live_compose_suite(evidence_path: Path = DEFAULT_EVIDENCE_PATH) -> dict[str, Any]:
    """Execute all five DEV-R5-06 cases against the live 7-service Docker Compose stack and record evidence."""
    stack_health = _wait_for_stack_ready(timeout_s=90.0)
    with tempfile.TemporaryDirectory(prefix="ppc-dev-r5-06-live-") as td:
        tdir = Path(td)
        c1 = _case1_edi_adoption_live_pg_neo4j(tdir)
        c2 = _case2_finance_outage_live_pg_http(tdir)
        c3 = _case3_6h_shift_live_pg_mqtt_otel()
        c4, c5 = asyncio.run(_cases4_and_5_live_nats_pg_mysql_delta(tdir))

    docker_stats = _collect_docker_stats()
    all_cases = [c1, c2, c3, c4, c5]
    all_passed = (
        all(c["passed"] for c in all_cases)
        and len(stack_health) == 7
        and all(bool(v.get("healthy")) for v in stack_health.values())
        and docker_stats["container_count"] == 7
        and docker_stats["within_ram_budget"]
    )
    if not all_passed:
        raise RuntimeError(f"DEV-R5-06 live Compose suite failed: cases={all_cases}, stats={docker_stats}")

    now_utc = datetime.now(timezone.utc)
    runner_sha256 = hashlib.sha256(Path(__file__).resolve().read_bytes()).hexdigest()
    git_base_commit, git_tracked_dirty = _git_head_metadata()

    evidence: dict[str, Any] = {
        "schema_version": "1.0.0",
        "evidence_id": f"DEV-R5-06-LIVE-COMPOSE-{now_utc.strftime('%Y%m%d')}",
        "created_at_utc": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "provenance_class": "OBSERVED",
        "runner_path": "evaluations/dev_r5_06_live_compose_runner.py",
        "runner_sha256": runner_sha256,
        "git_base_commit": git_base_commit,
        "git_tracked_dirty_at_run": git_tracked_dirty,
        "governing_adrs": ["ADR-0055", "ADR-0069", "ADR-0074"],
        "additive_evidence_note": (
            "Additive live-store verification record per ADR-0074 D-06; preserves ADR-0069, "
            "r4_r5_owner_closure_record.json, and r5_phase2_live_stack_run_evidence.json byte-identical. "
            "Scope of live vs Slice 1 SQLite/in-memory stores: PostgresAuthRBACStore authenticates natively "
            "against live PostgreSQL 17; NATS JetStream performs live message delivery and NAK redelivery "
            "(num_delivered=2); MySQL 8.4 persists and dispatches the Case 5 outbox envelope; Mosquitto 2.0 "
            "delivers live MQTT shift telemetry; OTel Collector ingests live OTLP HTTP traces; Neo4j 5.26.33 "
            "stores and reads back the EDI receipt; FastAPI Workspace passes live health-check; and "
            "PostgreSQL 17 stores CFG-0 staging (read back before adoption), action receipts, finance outbox "
            "mirrors, checkpoints, 360 shift rows, and staging mirrors. Slice 1 state-machine classes "
            "(EDIAdoptionRegistry, PolicyGateService, FinancePostingOutboxAdapter, "
            "TransactionalOutboxSourceStore, and AtomicStagingInboxService) execute their repo-native "
            "SQLite/in-memory engines (Postgres/Neo4j backend rewrites of those classes remain out of Slice 1 "
            "scope) with full pass-condition parity against evaluations/live_slice1_runner.py."
        ),
        "compose_file": "infra/docker-compose.yml",
        "stack_health": stack_health,
        "docker_resource_telemetry": docker_stats,
        "cases": {
            "case_1_edi_adoption": c1,
            "case_2_finance_outage": c2,
            "case_3_6h_shift_checkpoint_fork": c3,
            "case_4_scn_a_cp1_cp2": c4,
            "case_5_scn_b_cp2": c5,
        },
        "all_5_cases_passed": all_passed,
    }
    canonical = json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode("utf-8")
    evidence["evidence_digest_sha256"] = hashlib.sha256(canonical).hexdigest()
    evidence_path.write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return evidence


def main() -> int:
    ev = run_dev_r5_06_live_compose_suite()
    ram = ev["docker_resource_telemetry"]
    print(
        f"DEV-R5-06 live Compose verification PASSED: "
        f"services={len(ev['stack_health'])} containers={ram['container_count']} "
        f"ram_mib={ram['total_mem_used_mib']}/{ram['ram_budget_mib']} "
        f"cases=5/5 runner_sha={ev['runner_sha256'][:12]} digest={ev['evidence_digest_sha256']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
