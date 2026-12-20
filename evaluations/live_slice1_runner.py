#!/usr/bin/env python3
"""Live-Stack Slice 1 Scenario A & B Runner, DEV-R5-06 Adverse/Shift Suite, and Persistent R2 WP-5 Delta Publisher.

Governing authorities:
- `ADR-0045` (Delta Lake on Cloudflare R2 with `aws_conditional_put="etag"`, read-only DuckDB)
- `ADR-0055`, `ADR-0062`, `ADR-0067` (`D2-A` live-stack Scenario A & B on local Docker Compose + `DEV-R5-06`;
  `D3-A` persistent version-pinned `WP-5` Delta Gold/KPI publication to `pearland-petroleum-corp`)
- `ADR-0066` (Conditions 3 and 6: exercise all unrun `DEV-R5-06` adverse/shift cases and run Scenario A & B
  end to end through live Compose stores and Cloudflare R2)

Provides two modes:
1. `--mode dev-r5-06` (offline, CI-safe): executes all five `DEV-R5-06` adverse and shift cases with zero
   network or Docker dependency, calling the shared production `gate_operation_on_edi_adoption`
   (`integration/edi_adoption.py`) and `FinancePostingOutboxAdapter` (`integration/outbox_inbox_service.py`).
2. `--mode live-compose`: runs Scenario A (`SCN-A-T125`, `SCN-A-H2CONT`) and Scenario B (`SCENARIO-B-S2`)
   end to end THROUGH live local Docker Compose stores — every downstream calculation reads back its
   inputs from the live stores rather than parallel hardcoded constants:
   - Scenario A: Mosquitto Sparkplug B pub/sub -> live PostgreSQL TimescaleDB historian (`published_at_utc`
     SQL cutoff `08:15` = 0 rows, `08:16` = 1 row) -> read back K-201 speed (`75.0%`) -> WP-1c EQ-05/07 +
     Pyomo/HiGHS Planning LP + EQ-09 UC-3 backcasting -> NATS JetStream publish + NAK redelivery ->
     live PostgreSQL `silver_staging` atomic deduplication -> RecordedResponseAgentAdapter + live OTel
     Collector redacted span -> live PostgreSQL Argon2id `PostgresAuthRBACStore` + `PolicyGateService`
     (`ppc_agent_1` forged `X-Role` denied, `shift_supervisor` authorized & executed) -> live PostgreSQL
     `workflow_state.live_r5_action_receipts` readback -> `FinancePostingOutboxAdapter` outage/recovery ->
     live Neo4j 5.26.33 + Node `@relate/relate-wasm` `POTENTIAL_EXPOSURE` parity (`EXECUTED_MATCH`).
   - Scenario B: live MySQL 8.4 atomic movement + outbox (`S2-M1`, 500 bbl `TK-101H`) -> read back from
     MySQL -> live NATS JetStream -> live PostgreSQL `silver_staging` (`APPLIED`, duplicate
     `IDEMPOTENT_DUPLICATE`, tampered-digest `CONFLICT_QUARANTINED`) -> read back `SUM(receipt_bbl)` from
     live PostgreSQL -> WP-1c EQ-02 `step_tank_with_exact_crossing` -> live `S2-L1` / `S2-L2` KPIs and
     INFO-001 `select_reader_as_of` across the exact `S2-*` timeline.
   - Persistent R2 WP-5 Delta Gold/KPI table (`s3://pearland-petroleum-corp/delta/kpi_store/slice1_gold_kpi_facts`):
     idempotent `(txnAppId, txnVersion)` `_delta_log` guard before writing (never drifts version pin on
     rerun!), verified read-only via DuckDB `delta_scan(...)`.

Never prints, logs, or writes tokens, passwords, emails, account IDs, or R2 endpoint URLs.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from typing import Any, Mapping, Sequence

import duckdb
import pyarrow as pa
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from api.auth_and_context import AuthRBACStore, PostgresAuthRBACStore
from automation.offline_agent import RecordedResponseAgentAdapter, redact_otel_attributes
from generators import equations as eq
from generators.world_kernel import RefineryWorldKernel, WorldEvent, WorldState
from integration.edi_adoption import EDIAdoptionRegistry, PINNED_WP1B_CFG0_DIGEST, gate_operation_on_edi_adoption
from integration.outbox_inbox_service import (
    AtomicStagingInboxService, FinancePostingOutboxAdapter, delivery_key, received_identity_json, valid_delivery_label,
)
from intelligence.optimization.backcasting import run_uc3_three_way_backcast
from intelligence.optimization.planning_lp import PlanningLPInputs
from intelligence.optimization.resource_constraints import (
    load_refinery_a_utility_basis,
    solve_constrained_planning_lp,
)
from lakehouse.delta.databricks_sync import (
    _rows_from_cursor,
    _sanitize_sync_error,
    build_kpi_recompute_sql,
)
from lakehouse.delta.publisher import (
    build_release_manifest,
    query_delta_readonly_duckdb,
    write_delta_table_idempotent,
)
from lakehouse.delta.transactions import DeliveryConflict, commit_number, find_transaction, require_same_rows
from lakehouse.delta.reader_as_of import (
    AccessGrant,
    DeliveryReceipt,
    PublicationRecord,
    ReleaseEvent,
    select_reader_as_of,
)
from ot.sparkplug_ice_pipeline import SparkplugOTPublisher, filter_visible_ot_events
from policy.engine import PolicyGateService

INFRA_DIR = REPO_ROOT / "infra"
CFG0_PATH = REPO_ROOT / "fixtures" / "golden" / "cfg0_dexpi_topology.json"
DESIGN_BASIS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_design_basis.yaml"
ORACLE_PATH = REPO_ROOT / "fixtures" / "golden" / "scn_a_t125_oracle.json"
OT_TAGS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_ot_tags.yaml"
THRESHOLDS_PATH = REPO_ROOT / "schemas" / "policy_thresholds.yaml"
AGENT_FIXTURE_PATH = REPO_ROOT / "fixtures" / "golden" / "agent_recorded_responses" / "scn_a_t125_recorded.json"

PERSISTENT_WP5_DELTA_SUBPATH = "delta/kpi_store/slice1_gold_kpi_facts"
PERSISTENT_WP5_TXN_APP_ID = "ppc-wp5-slice1-gold-kpi"
PERSISTENT_WP5_TXN_VERSION = 3

_SAFE_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _require_env(name: str) -> str:
    val = os.environ.get(name, "").strip()
    if not val:
        raise ValueError(f"Required environment variable {name!r} must be set (no hardcoded credential fallbacks)")
    return val


def _safe_ident(name: str) -> str:
    if not _SAFE_IDENT.fullmatch(name):
        raise ValueError(f"Unsafe identifier: {name!r}")
    return name


def _canonical_sha256(obj: Any) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _git_head_state() -> tuple[str, bool]:
    try:
        sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True).strip()
        dirty = bool(
            subprocess.check_output(
                ["git", "status", "--porcelain", "--untracked-files=no"], cwd=REPO_ROOT, text=True
            ).strip()
        )
        return sha, dirty
    except Exception:
        return "unknown", True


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


def _compose_cmd(compose_dir: Path, *args: str, project_name: str | None = None) -> list[str]:
    base = ["docker", "compose"]
    if project_name:
        base.extend(["-p", project_name])
    base.extend(["-f", str(compose_dir / "docker-compose.yml"), *args])
    return base


def _run_compose(
    compose_dir: Path,
    args: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    input_text: str | None = None,
    timeout: float = 120.0,
    project_name: str | None = None,
) -> subprocess.CompletedProcess[str]:
    proc_env = dict(os.environ)
    if env:
        proc_env.update(env)
    return subprocess.run(
        _compose_cmd(compose_dir, *args, project_name=project_name),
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


def _run_relate_wasm_node_parity(
    seed_stmts: Sequence[str],
    cypher_query: str,
) -> list[dict[str, str]] | None:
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


def _r2_delta_commit(
    s3_client: Any,
    *,
    bucket: str,
    delta_subpath: str,
    txn_app_id: str,
    txn_version: int,
) -> int | None:
    """Read every page of the transaction log before deciding whether a write is safe."""
    prefix = f"{delta_subpath.strip('/')}/_delta_log/"
    keys = []
    kwargs: dict[str, Any] = {"Bucket": bucket, "Prefix": prefix}
    while True:
        page = s3_client.list_objects_v2(**kwargs)
        for item in page.get("Contents", []):
            key = item["Key"]
            if key.startswith(prefix) and (number := commit_number(key[len(prefix):])) is not None:
                keys.append((number, key))
        if not page.get("IsTruncated"):
            break
        kwargs["ContinuationToken"] = page["NextContinuationToken"]

    logs = (
        (number, s3_client.get_object(Bucket=bucket, Key=key)["Body"].read().decode("utf-8"))
        for number, key in sorted(keys)
    )
    return find_transaction(logs, txn_app_id, txn_version)


def _r2_delta_txn_already_committed(s3_client: Any, **kwargs: Any) -> bool:
    return _r2_delta_commit(s3_client, **kwargs) is not None


def _verify_wp5_snapshot(table: Any, commit: int | None, expected: pa.Table) -> int:
    """An overwrite publishes the entire WP-5 snapshot at exactly this commit."""
    if commit is None or commit != table.version():
        raise DeliveryConflict("The current persistent snapshot is not the requested transaction")
    require_same_rows(table.to_pyarrow_table(engine="datafusion").to_pylist(), expected.to_pylist())
    return commit


def _publish_wp5_snapshot(
    s3: Any, r2_bucket: str, r2_delta_uri: str, storage_opts: dict[str, str], pa_tbl: pa.Table
) -> tuple[str, int]:
    """Commit or verify exactly the declared WP-5 transaction and full snapshot."""
    from deltalake import CommitProperties, DeltaTable, Transaction, write_deltalake
    from deltalake.exceptions import TableNotFoundError

    target = dict(
        bucket=r2_bucket,
        delta_subpath=PERSISTENT_WP5_DELTA_SUBPATH,
        txn_app_id=PERSISTENT_WP5_TXN_APP_ID,
        txn_version=PERSISTENT_WP5_TXN_VERSION,
    )
    commit = _r2_delta_commit(s3, **target)
    if commit is not None:
        delta_publish_status = "IDEMPOTENT_SKIPPED"
    else:
        try:
            prior = DeltaTable(r2_delta_uri, storage_options=storage_opts)
        except TableNotFoundError:
            pass
        else:
            latest = prior.transaction_version(PERSISTENT_WP5_TXN_APP_ID)
            if latest is not None and latest >= PERSISTENT_WP5_TXN_VERSION:
                raise DeliveryConflict("Missing persistent Delta transaction log")
        write_deltalake(
            r2_delta_uri,
            pa_tbl,
            mode="overwrite",
            storage_options=storage_opts,
            commit_properties=CommitProperties(
                app_transactions=[
                    Transaction(app_id=PERSISTENT_WP5_TXN_APP_ID, version=PERSISTENT_WP5_TXN_VERSION)
                ]
            ),
        )
        commit = _r2_delta_commit(s3, **target)
        delta_publish_status = "COMMITTED"
    dt = DeltaTable(r2_delta_uri, storage_options=storage_opts)
    pinned_delta_version = _verify_wp5_snapshot(dt, commit, pa_tbl)
    return delta_publish_status, pinned_delta_version


def run_dev_r5_06_adverse_and_shift_suite(work_dir: str | Path | None = None) -> dict[str, Any]:
    """Execute all five DEV-R5-06 adverse and 6-hour shift cases deterministically (offline and CI-safe)."""
    outbox_mod = _load_module("ppc_live_r5_outbox_store", "source-systems/refinery/outbox_store.py")
    tmp_ctx = tempfile.TemporaryDirectory(prefix="ppc-dev-r5-06-") if work_dir is None else None
    base_dir = Path(tmp_ctx.name) if tmp_ctx is not None else Path(work_dir)
    base_dir.mkdir(parents=True, exist_ok=True)
    try:
        # Case 1: Missing EDI adoption fail-closed + B7 digest tamper rejection + valid CFG-0 adoption
        edi_reg = EDIAdoptionRegistry(base_dir / "edi_adoption.db")
        try:
            true_digest = PINNED_WP1B_CFG0_DIGEST
            unadopted_gate = gate_operation_on_edi_adoption(
                edi_reg, world_id="world-v1.0.0", branch_id="scn-a-baseline"
            )
            prior_mismatch_rejected = False
            try:
                edi_reg.adopt_cfg0_topology(
                    CFG0_PATH,
                    request_id="REQ-EDI-MISSING-PRIOR",
                    world_id="world-v1.0.0",
                    branch_id="scn-a-baseline",
                    authorized_actor="usr-shift-sup",
                    expected_cfg0_digest=true_digest,
                    expected_prior_configuration="CFG-0",
                )
            except ValueError as exc:
                prior_mismatch_rejected = "prior configuration mismatch" in str(exc)

            digest_tamper_rejected = False
            try:
                edi_reg.adopt_cfg0_topology(
                    CFG0_PATH,
                    request_id="REQ-EDI-TAMPER-DIGEST",
                    world_id="world-v1.0.0",
                    branch_id="scn-a-baseline",
                    authorized_actor="usr-shift-sup",
                    expected_cfg0_digest="0" * 64,
                    expected_prior_configuration=None,
                )
            except ValueError as exc:
                digest_tamper_rejected = "B7 digest parity violation" in str(exc)

            adopted_receipt = edi_reg.adopt_cfg0_topology(
                CFG0_PATH,
                request_id="REQ-EDI-CFG0-001",
                world_id="world-v1.0.0",
                branch_id="scn-a-baseline",
                authorized_actor="usr-shift-sup",
                expected_cfg0_digest=true_digest,
                expected_prior_configuration=None,
            )
            adopted_gate = gate_operation_on_edi_adoption(
                edi_reg, world_id="world-v1.0.0", branch_id="scn-a-baseline"
            )
        finally:
            edi_reg.close()

        # Case 2: Unavailable downstream finance (operational ActionReceipt preserved + deferred outbox + idempotent recovery)
        auth = AuthRBACStore(base_dir / "finance_case_auth.db", signing_secret=secrets.token_hex(24))
        gate = PolicyGateService(THRESHOLDS_PATH, base_dir / "finance_case_policy.db")
        t_action = datetime(2026, 6, 15, 8, 40, tzinfo=timezone.utc)
        run_pw = secrets.token_urlsafe(18)
        try:
            auth.seed_fixture_accounts(run_pw)
            sup_tok = auth.issue_token("shift_supervisor", run_pw)
            if sup_tok is None:
                raise RuntimeError("Failed to issue shift_supervisor token")
            action_payload = {
                "unit": "4B",
                "baseline_feed_bbl_per_day": 30000.0,
                "feed_bbl_per_day": 28500.0,
                "rate_change_bbl_per_day": 1500.0,
                "rate_change_pct": 5.0,
            }
            prop = gate.submit_proposal(
                proposal_id="PROP-DEV06-FIN-01",
                branch_id="scn-a-baseline",
                action_type="feed_rate_change_inside_envelope",
                proposer_id="usr-agent-1",
                proposer_is_agent=True,
                payload=action_payload,
                metrics={
                    "margin_effect_usd": 85000.0,
                    "rate_change_bbl_per_day": 1500.0,
                    "rate_change_pct": 5.0,
                },
                now_utc=t_action,
                expected_source_revision="rev-1",
            )
            authz = gate.authorize_proposal_with_session(
                auth_store=auth,
                token=sup_tok,
                auth_id="AUTH-DEV06-FIN-01",
                proposal_id="PROP-DEV06-FIN-01",
                branch_id="scn-a-baseline",
                payload_digest=prop["payload_digest"],
                now_utc=t_action,
            )
            if authz["status"] != "AUTHORIZED":
                raise RuntimeError(f"Expected AUTHORIZED, got {authz}")
            exec_rcpt = gate.execute_authorized_action(
                idempotency_key="idem-dev06-fin-01",
                proposal_id="PROP-DEV06-FIN-01",
                auth_id="AUTH-DEV06-FIN-01",
                branch_id="scn-a-baseline",
                payload=action_payload,
                now_utc=t_action,
                current_source_revision="rev-1",
            )
        finally:
            gate.close()
            auth.close()

        fin_adapter = FinancePostingOutboxAdapter()

        def _down_finance(_env: Mapping[str, Any]) -> dict[str, Any]:
            raise ConnectionError("DOWNSTREAM_FINANCE_UNAVAILABLE")

        def _up_finance(env: Mapping[str, Any]) -> dict[str, Any]:
            return {
                "finance_posting_id": f"FIN-POST-{env['action_receipt_id']}",
                "status": "POSTED",
            }

        receipt_id = str(exec_rcpt.get("receipt_id") or exec_rcpt.get("idempotency_key") or "AREC-DEV06-FIN-01")
        fin_outage = fin_adapter.post_action_effect(
            action_receipt_id=receipt_id,
            idempotency_key="idem-dev06-fin-01",
            estimated_margin_effect_usd=85000.0,
            finance_transport_fn=_down_finance,
        )
        fin_recovered = fin_adapter.post_action_effect(
            action_receipt_id=receipt_id,
            idempotency_key="idem-dev06-fin-01",
            estimated_margin_effect_usd=85000.0,
            finance_transport_fn=_up_finance,
        )
        fin_dup = fin_adapter.post_action_effect(
            action_receipt_id=receipt_id,
            idempotency_key="idem-dev06-fin-01",
            estimated_margin_effect_usd=85000.0,
            finance_transport_fn=_up_finance,
        )

        # Case 3: Full 6-hour uninterrupted shift baseline (08:00-14:00 UTC, 360 1-minute steps) + 08:40 checkpoint & fork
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
        shift_base.advance_to(t_fork)
        ckpt_0840 = shift_base.checkpoint()
        shift_child = RefineryWorldKernel.from_checkpoint(ckpt_0840, branch_id="scn-a-6h-child-24k")
        shift_child.schedule_event(
            WorldEvent("EVT-SET-24K", t_fork, "HCU_FEED_SETPOINT", {"requested_feed_bbl_per_day": 24000.0})
        )
        shift_replay = RefineryWorldKernel.from_checkpoint(ckpt_0840)

        shift_base.advance_to(t_shift_end)
        shift_child.advance_to(t_shift_end)
        shift_replay.advance_to(t_shift_end)

        base_steps = int((shift_base.state.current_time_utc - t0).total_seconds() // 60)
        expected_base_bbl = (10.0 / 1440.0) * 36000.0 + (350.0 / 1440.0) * 30000.0
        expected_child_bbl = (10.0 / 1440.0) * 36000.0 + (30.0 / 1440.0) * 30000.0 + (320.0 / 1440.0) * 24000.0
        base_max_res = abs(shift_base.state.hcu_cumulative_processed_bbl - expected_base_bbl)
        child_max_res = abs(shift_child.state.hcu_cumulative_processed_bbl - expected_child_bbl)
        shift_replay_exact = shift_base.state.digest() == shift_replay.state.digest()
        shift_fork_diverged = shift_base.state.digest() != shift_child.state.digest()

        # Cases 4 & 5: Crash Point 1 on Scenario A duplicate delivery + Crash Point 2 inside BOTH Scenario A and Scenario B
        src_a = outbox_mod.TransactionalOutboxSourceStore(base_dir / "scn_a_crash_src.db", "refinery_sqlite")
        inbox_a = AtomicStagingInboxService(base_dir / "scn_a_crash_inbox.db")
        delta_a_dir = base_dir / "delta_scn_a_crash"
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
            scn_a_cp1_caught = False
            try:
                inbox_a.consume_event(ev_a, inject_crash_after_staging_before_ack=True)
            except RuntimeError as exc:
                if "INJECTED_CRASH_POINT_1" not in str(exc):
                    raise
                scn_a_cp1_caught = True
            scn_a_cp1_redeliver = inbox_a.consume_event(ev_a)
            scn_a_staging_count = inbox_a.staging_count()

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
                    txn_app_id="dev_r5_06_scn_a_events",
                    txn_version=1,
                    table_name="hcu_events",
                    source_system="refinery_sqlite",
                    branch_id="scn-a-baseline",
                    sink_commit_fn=_sink_a,
                    inject_crash_after_sink_before_mark=True,
                )
            except RuntimeError as exc:
                if "INJECTED_CRASH_POINT_2" not in str(exc):
                    raise
                scn_a_cp2_caught = True
            scn_a_cp2_retry = inbox_a.publish_staging_to_delta_idempotent(
                txn_app_id="dev_r5_06_scn_a_events",
                txn_version=1,
                table_name="hcu_events",
                source_system="refinery_sqlite",
                branch_id="scn-a-baseline",
                sink_commit_fn=_sink_a,
            )
            scn_a_cp2_ledger = inbox_a.publish_staging_to_delta_idempotent(
                txn_app_id="dev_r5_06_scn_a_events",
                txn_version=1,
                table_name="hcu_events",
                source_system="refinery_sqlite",
                branch_id="scn-a-baseline",
                sink_commit_fn=_sink_a,
            )
            scn_a_delta_rows = query_delta_readonly_duckdb(delta_a_dir)
        finally:
            src_a.close()
            inbox_a.close()

        # Crash Point 2 inside Scenario B (tank_movements, 500 bbl credited exactly once)
        src_b = outbox_mod.TransactionalOutboxSourceStore(base_dir / "scn_b_crash_src.db", "logistics_sqlite")
        inbox_b = AtomicStagingInboxService(base_dir / "scn_b_crash_inbox.db")
        delta_b_dir = base_dir / "delta_scn_b_crash"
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
            inbox_b.consume_event(ev_b)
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
                    txn_app_id="dev_r5_06_scn_b_movements",
                    txn_version=1,
                    table_name="tank_movements",
                    source_system="logistics_sqlite",
                    branch_id="scn-b-s2",
                    sink_commit_fn=_sink_b,
                    inject_crash_after_sink_before_mark=True,
                )
            except RuntimeError as exc:
                if "INJECTED_CRASH_POINT_2" not in str(exc):
                    raise
                scn_b_cp2_caught = True
            scn_b_cp2_retry = inbox_b.publish_staging_to_delta_idempotent(
                txn_app_id="dev_r5_06_scn_b_movements",
                txn_version=1,
                table_name="tank_movements",
                source_system="logistics_sqlite",
                branch_id="scn-b-s2",
                sink_commit_fn=_sink_b,
            )
            scn_b_cp2_ledger = inbox_b.publish_staging_to_delta_idempotent(
                txn_app_id="dev_r5_06_scn_b_movements",
                txn_version=1,
                table_name="tank_movements",
                source_system="logistics_sqlite",
                branch_id="scn-b-s2",
                sink_commit_fn=_sink_b,
            )
            scn_b_delta_rows = query_delta_readonly_duckdb(delta_b_dir)
            scn_b_credited_bbl = sum(float(r["receipt_bbl"]) for r in scn_b_delta_rows)
        finally:
            src_b.close()
            inbox_b.close()

        all_passed = (
            unadopted_gate["status"] == "DENIED_MISSING_EDI_ADOPTION"
            and prior_mismatch_rejected
            and digest_tamper_rejected
            and adopted_receipt["outcome"] == "ADOPTED"
            and adopted_gate["status"] == "ALLOWED"
            and exec_rcpt["status"] == "EXECUTED"
            and fin_outage["status"] == "FINANCE_POSTING_DEFERRED_OUTBOX"
            and fin_outage["deferred_outbox_depth"] == 1
            and fin_recovered["status"] == "FINANCE_POSTED"
            and fin_recovered["deferred_outbox_depth"] == 0
            and fin_dup["status"] == "IDEMPOTENT_ALREADY_POSTED"
            and base_steps == 360
            and base_max_res <= 1e-9
            and child_max_res <= 1e-9
            and shift_replay_exact
            and shift_fork_diverged
            and scn_a_cp1_caught
            and scn_a_cp1_redeliver.status == "IDEMPOTENT_DUPLICATE"
            and scn_a_staging_count == 1
            and scn_a_cp2_caught
            and sink_a_calls["count"] == 2
            and scn_a_cp2_retry["status"] == "PUBLISHED"
            and scn_a_cp2_ledger["status"] == "IDEMPOTENT_ALREADY_PUBLISHED"
            and len(scn_a_delta_rows) == 1
            and scn_b_cp2_caught
            and sink_b_calls["count"] == 2
            and scn_b_cp2_retry["status"] == "PUBLISHED"
            and scn_b_cp2_ledger["status"] == "IDEMPOTENT_ALREADY_PUBLISHED"
            and len(scn_b_delta_rows) == 1
            and abs(scn_b_credited_bbl - 500.0) <= 1e-9
        )

        report = {
            "suite_id": "DEV-R5-06-ADVERSE-AND-SHIFT-SUITE",
            "provenance_class": "SYNTHETIC",
            "case_1_missing_edi_adoption": {
                "unadopted_gate_status": unadopted_gate["status"],
                "prior_mismatch_rejected": prior_mismatch_rejected,
                "b7_digest_tamper_rejected": digest_tamper_rejected,
                "post_adoption_outcome": adopted_receipt["outcome"],
                "post_adoption_gate_status": adopted_gate["status"],
                "adopted_digest": adopted_receipt["adopted_digest"],
            },
            "case_2_unavailable_downstream_finance": {
                "operational_action_receipt_status": exec_rcpt["status"],
                "outage_status": fin_outage["status"],
                "outage_deferred_outbox_depth": fin_outage["deferred_outbox_depth"],
                "recovered_status": fin_recovered["status"],
                "recovered_outbox_depth": fin_recovered["deferred_outbox_depth"],
                "duplicate_retry_status": fin_dup["status"],
            },
            "case_3_six_hour_shift_baseline": {
                "horizon_start_utc": t0.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "horizon_end_utc": t_shift_end.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "step_count": base_steps,
                "checkpoint_at_utc": t_fork.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "replay_bit_identical": shift_replay_exact,
                "child_24k_fork_diverged": shift_fork_diverged,
                "baseline_processed_bbl": round(shift_base.state.hcu_cumulative_processed_bbl, 6),
                "child_24k_processed_bbl": round(shift_child.state.hcu_cumulative_processed_bbl, 6),
                "baseline_max_abs_conservation_residual_bbl": base_max_res,
                "child_24k_max_abs_conservation_residual_bbl": child_max_res,
            },
            "case_4_scenario_a_and_b_crash_point_2": {
                "scenario_a_crash_caught": scn_a_cp2_caught,
                "scenario_a_sink_invocations": sink_a_calls["count"],
                "scenario_a_retry_status": scn_a_cp2_retry["status"],
                "scenario_a_ledger_status": scn_a_cp2_ledger["status"],
                "scenario_a_delta_row_count": len(scn_a_delta_rows),
                "scenario_b_crash_caught": scn_b_cp2_caught,
                "scenario_b_sink_invocations": sink_b_calls["count"],
                "scenario_b_retry_status": scn_b_cp2_retry["status"],
                "scenario_b_ledger_status": scn_b_cp2_ledger["status"],
                "scenario_b_delta_row_count": len(scn_b_delta_rows),
                "scenario_b_credited_bbl": scn_b_credited_bbl,
            },
            "case_5_scenario_a_duplicate_crash_point_1": {
                "crash_caught": scn_a_cp1_caught,
                "redelivery_status": scn_a_cp1_redeliver.status,
                "staging_count": scn_a_staging_count,
            },
            "status": "PASSED" if all_passed else "FAILED",
        }
        report["evidence_sha256"] = _canonical_sha256(report)
        return report
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def build_wp5_persistent_kpi_rows(
    *,
    t125_max_feed_bbl_per_day: float,
    h2cont_max_feed_bbl_per_day: float,
    tk101h_bbl: float,
    scenario_a_id: str = "SCN-A-T125",
    scenario_b_id: str = "SCENARIO-B-S2",
) -> list[dict[str, Any]]:
    """Build observable Slice 1 WP-5 Delta Gold/KPI input rows from live-store Scenario A & B outputs.

    Rows computed from live physics/tank calculations carry `provenance_class="DERIVED"`; static
    reference/fixture benchmark inputs carry `provenance_class="SYNTHETIC"` (matching ADR-0065).
    """
    from evaluations.scenario_b_slice import evaluate_scenario_b_lot_gates

    _l1_gate, _l2_gate, l1_cover_days, l2_cover_days = evaluate_scenario_b_lot_gates(float(tk101h_bbl))
    l1_cover_days = round(l1_cover_days, 8)
    l2_cover_days = round(l2_cover_days, 8)
    return [
        {
            "release_id": "SCN-A-REL-1",
            "branch_id": "scn-a-baseline",
            "scenario_id": scenario_a_id,
            "kpi_name": "Unplanned Capacity Loss",
            "measure_class": "KPI",
            "epm_artifact": "ontology/kpi_ontology_class_hierarchy.md",
            "effective_at_utc": "2026-06-15T08:15:30Z",
            "unit": "bbl/day",
            "calc_mode": "DIFF",
            "numerator_val": 36000.0,
            "denominator_val": float(t125_max_feed_bbl_per_day),
            "threshold_direction": "LOWER_IS_BETTER",
            "green_limit": 2000.0,
            "amber_limit": 5000.0,
            "access_label": "OPERATIONS",
            "provenance_class": "DERIVED",
        },
        {
            "release_id": "SCN-A-REL-1",
            "branch_id": "scn-a-h2cont",
            "scenario_id": scenario_a_id,
            "kpi_name": "Unplanned Capacity Loss",
            "measure_class": "KPI",
            "epm_artifact": "ontology/kpi_ontology_class_hierarchy.md",
            "effective_at_utc": "2026-06-15T08:15:30Z",
            "unit": "bbl/day",
            "calc_mode": "DIFF",
            "numerator_val": 36000.0,
            "denominator_val": float(h2cont_max_feed_bbl_per_day),
            "threshold_direction": "LOWER_IS_BETTER",
            "green_limit": 2000.0,
            "amber_limit": 5000.0,
            "access_label": "OPERATIONS",
            "provenance_class": "DERIVED",
        },
        {
            "release_id": "SCN-A-REL-1",
            "branch_id": "scn-a-baseline",
            "scenario_id": scenario_a_id,
            "kpi_name": "Refinery Utilization",
            "measure_class": "KPI",
            "epm_artifact": "ontology/kpi_ontology_class_hierarchy.md",
            "effective_at_utc": "2026-06-15T08:15:30Z",
            "unit": "%",
            "calc_mode": "RATIO_PCT",
            "numerator_val": 174000.0,
            "denominator_val": 180000.0,
            "threshold_direction": "HIGHER_IS_BETTER",
            "green_limit": 95.0,
            "amber_limit": 90.0,
            "access_label": "OPERATIONS",
            "provenance_class": "SYNTHETIC",
        },
        {
            "release_id": "SCN-A-REL-1",
            "branch_id": "scn-a-baseline",
            "scenario_id": scenario_a_id,
            "kpi_name": "Margin Capture %",
            "measure_class": "KPI",
            "epm_artifact": "ontology/kpi_ontology_class_hierarchy.md",
            "effective_at_utc": "2026-06-15T08:15:30Z",
            "unit": "%",
            "calc_mode": "RATIO_PCT",
            "numerator_val": 4275000.0,
            "denominator_val": 4500000.0,
            "threshold_direction": "HIGHER_IS_BETTER",
            "green_limit": 96.0,
            "amber_limit": 92.0,
            "access_label": "OPERATIONS",
            "provenance_class": "SYNTHETIC",
        },
        {
            "release_id": "SCN-A-REL-1",
            "branch_id": "scn-a-baseline",
            "scenario_id": scenario_a_id,
            "kpi_name": "ULSD Netback CPG",
            "measure_class": "KPI",
            "epm_artifact": "ontology/kpi_ontology_class_hierarchy.md",
            "effective_at_utc": "2026-06-15T08:15:30Z",
            "unit": "cents/gal",
            "calc_mode": "DIRECT",
            "numerator_val": 214.50,
            "denominator_val": 1.0,
            "threshold_direction": "HIGHER_IS_BETTER",
            "green_limit": 210.0,
            "amber_limit": 195.0,
            "access_label": "OPERATIONS",
            "provenance_class": "SYNTHETIC",
        },
        {
            "release_id": "SCN-A-REL-1",
            "branch_id": "scn-a-baseline",
            "scenario_id": scenario_a_id,
            "kpi_name": "HCU 4B Feed Throughput",
            "measure_class": "OPERATIONAL_METRIC",
            "epm_artifact": "ontology/kpi_ontology_class_hierarchy.md",
            "effective_at_utc": "2026-06-15T08:15:30Z",
            "unit": "bbl/day",
            "calc_mode": "DIRECT",
            "numerator_val": float(t125_max_feed_bbl_per_day),
            "denominator_val": 1.0,
            "threshold_direction": "HIGHER_IS_BETTER",
            "green_limit": 32000.0,
            "amber_limit": 28000.0,
            "access_label": "OPERATIONS",
            "provenance_class": "DERIVED",
        },
        {
            "release_id": "SCN-A-REL-1",
            "branch_id": "scn-a-baseline",
            "scenario_id": scenario_a_id,
            "kpi_name": "ULSD Crack Spread Reference",
            "measure_class": "MARKET_INDICATOR",
            "epm_artifact": "ontology/kpi_ontology_class_hierarchy.md",
            "effective_at_utc": "2026-06-15T08:15:30Z",
            "unit": "USD/bbl",
            "calc_mode": "DIRECT",
            "numerator_val": 24.75,
            "denominator_val": 1.0,
            "threshold_direction": "HIGHER_IS_BETTER",
            "green_limit": 20.0,
            "amber_limit": 15.0,
            "access_label": "OPERATIONS",
            "provenance_class": "SYNTHETIC",
        },
        {
            "release_id": "S2-L0-PRE-RECEIPT",
            "branch_id": "scn-b-s2",
            "scenario_id": scenario_b_id,
            "kpi_name": "Inventory Days of Cover",
            "measure_class": "KPI",
            "epm_artifact": "ontology/kpi_ontology_class_hierarchy.md",
            "effective_at_utc": "2026-06-15T09:25:00Z",
            "unit": "days",
            "calc_mode": "DIRECT",
            "numerator_val": None,
            "denominator_val": 1.0,
            "threshold_direction": "HIGHER_IS_BETTER",
            "green_limit": 7.0,
            "amber_limit": 4.0,
            "access_label": "OPERATIONS",
            "provenance_class": "SYNTHETIC",
        },
        {
            "release_id": "S2-L1",
            "branch_id": "scn-b-s2",
            "scenario_id": scenario_b_id,
            "kpi_name": "Inventory Days of Cover",
            "measure_class": "KPI",
            "epm_artifact": "ontology/kpi_ontology_class_hierarchy.md",
            "effective_at_utc": "2026-06-15T09:40:00Z",
            "unit": "days",
            "calc_mode": "DIRECT",
            "numerator_val": l1_cover_days,
            "denominator_val": 1.0,
            "threshold_direction": "HIGHER_IS_BETTER",
            "green_limit": 7.0,
            "amber_limit": 4.0,
            "access_label": "OPERATIONS",
            "provenance_class": "SYNTHETIC",
        },
        {
            "release_id": "S2-L2",
            "branch_id": "scn-b-s2",
            "scenario_id": scenario_b_id,
            "kpi_name": "Inventory Days of Cover",
            "measure_class": "KPI",
            "epm_artifact": "ontology/kpi_ontology_class_hierarchy.md",
            "effective_at_utc": "2026-06-15T13:05:00Z",
            "unit": "days",
            "calc_mode": "DIRECT",
            "numerator_val": l2_cover_days,
            "denominator_val": 1.0,
            "threshold_direction": "HIGHER_IS_BETTER",
            "green_limit": 7.0,
            "amber_limit": 4.0,
            "access_label": "OPERATIONS",
            "provenance_class": "DERIVED",
        },
    ]


def _wp5_persistent_kpi_arrow_schema() -> pa.Schema:
    return pa.schema(
        [
            ("release_id", pa.string()),
            ("branch_id", pa.string()),
            ("scenario_id", pa.string()),
            ("kpi_name", pa.string()),
            ("measure_class", pa.string()),
            ("epm_artifact", pa.string()),
            ("effective_at_utc", pa.string()),
            ("unit", pa.string()),
            ("calc_mode", pa.string()),
            ("numerator_val", pa.float64()),
            ("denominator_val", pa.float64()),
            ("threshold_direction", pa.string()),
            ("green_limit", pa.float64()),
            ("amber_limit", pa.float64()),
            ("access_label", pa.string()),
            ("provenance_class", pa.string()),
        ]
    )


def _pg_atomic_consume(conn: Any, event: Mapping[str, Any]) -> str:
    """Verify the pulled envelope before staging or acknowledging a redelivery."""
    key = delivery_key(event)
    identity = (event.get("event_id"), event.get("branch_id"))
    valid_identity = all(valid_delivery_label(value) for value in identity)
    raw = json.dumps(event["payload"], sort_keys=True, separators=(",", ":"), allow_nan=False)
    actual = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    claimed = event.get("payload_digest")
    with conn.transaction(), conn.cursor() as cur:
        # Serialize duplicate and first-delivery checks for this key across connections.
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (key,))
        cur.execute(
            """SELECT event_id, branch_id, payload_digest
               FROM silver_staging.live_r5_inbox_receipts WHERE delivery_key = %s""", (key,),
        )
        prior = cur.fetchone()
        if valid_identity and claimed == actual and prior == (*identity, actual):
            return "IDEMPOTENT_DUPLICATE"
        if not valid_identity or claimed != actual or prior is not None:
            # Key a conflict by the received identity and bytes alone. A
            # subsequent valid application must not change the retry key.
            received = received_identity_json(event)
            cur.execute(
                """INSERT INTO silver_staging.live_r5_quarantine
                       (delivery_key, expected_digest, incoming_digest, identity_json, identity_sha256, status)
                   VALUES (%s, %s, %s, %s, %s, 'PENDING_IDENTITY_STEWARD')
                   ON CONFLICT (identity_sha256, incoming_digest) DO NOTHING""",
                (key, prior[2] if prior else "", actual, received, hashlib.sha256(received.encode()).hexdigest()),
            )
            return "CONFLICT_QUARANTINED"
        cur.execute(
            """INSERT INTO silver_staging.live_r5_inbox_receipts
                       (delivery_key, event_id, branch_id, payload_digest, status)
               VALUES (%s, %s, %s, %s, 'APPLIED')""",
            (key, *identity, actual),
        )
        cur.execute(
            """INSERT INTO silver_staging.live_r5_staging_events (delivery_key, event_id, branch_id, payload_json)
               VALUES (%s, %s, %s, %s::jsonb)""",
            (key, *identity, raw),
        )
        return "APPLIED"


async def _exercise_live_nats_jetstream(
    nats_port: int,
    scn_a_envelope: Mapping[str, Any],
    scn_b_envelope: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Publish Scenario A & B envelopes to live NATS JetStream, simulate Crash Point 1 NAK redelivery, return pulled payloads."""
    import nats

    stream_name = "PPC_SLICE1_LIVE_R5"
    nc = await nats.connect(f"nats://127.0.0.1:{nats_port}", connect_timeout=10.0)
    js = nc.jetstream()
    try:
        try:
            await js.delete_stream(stream_name)
        except Exception:
            pass
        await js.add_stream(name=stream_name, subjects=["ppc.slice1.>"])
        ack_a = await js.publish(
            "ppc.slice1.scn_a.derate", json.dumps(scn_a_envelope, sort_keys=True).encode("utf-8")
        )
        ack_b = await js.publish(
            "ppc.slice1.scn_b.movement", json.dumps(scn_b_envelope, sort_keys=True).encode("utf-8")
        )
        sub = await js.pull_subscribe("ppc.slice1.>", durable="ppc_live_r5_consumer")

        msgs = await sub.fetch(2, timeout=5.0)
        pulled_by_id: dict[str, dict[str, Any]] = {}
        for msg in msgs:
            body = json.loads(msg.data.decode("utf-8"))
            pulled_by_id[str(body["event_id"])] = body
            if body.get("event_id") == "EVT-DERATE-K201":
                await msg.nak()
            else:
                await msg.ack()

        redelivered = await sub.fetch(1, timeout=5.0)
        redel_msg = redelivered[0]
        redel_body = json.loads(redel_msg.data.decode("utf-8"))
        num_delivered = int(redel_msg.metadata.num_delivered)
        await redel_msg.ack()

        stream_info = await js.stream_info(stream_name)
        consumer_info = await js.consumer_info(stream_name, "ppc_live_r5_consumer")
        meta = {
            "stream_name": stream_name,
            "published_sequences": [int(ack_a.seq), int(ack_b.seq)],
            "first_batch_event_ids": sorted(pulled_by_id.keys()),
            "redelivered_event_id": str(redel_body["event_id"]),
            "redelivered_num_delivered": num_delivered,
            "stream_messages": int(stream_info.state.messages),
            "consumer_num_pending": int(consumer_info.num_pending),
            "status": "PASSED"
            if (
                int(stream_info.state.messages) == 2
                and str(redel_body["event_id"]) == "EVT-DERATE-K201"
                and num_delivered >= 2
                and int(consumer_info.num_pending) == 0
            )
            else "FAILED",
        }
        return meta, redel_body, pulled_by_id["S2-M1"]
    finally:
        try:
            await js.delete_stream(stream_name)
        except Exception:
            pass
        await nc.close()


def _exercise_live_mosquitto_sparkplug(
    *,
    cdir: Path,
    compose_env: Mapping[str, str],
    project_name: str | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Publish Scenario A Sparkplug B DDATA over live Mosquitto and return the live subscribed OT payload."""
    ot_schedule = yaml.safe_load(OT_TAGS_PATH.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="ppc-mosq-ot-") as tmpdir:
        ot_pub = SparkplugOTPublisher(ot_schedule, buffer_path=Path(tmpdir) / "ot_buf.json")
        births = ot_pub.connect_and_birth("2026-06-15T08:00:00Z")
        ddata = ot_pub.ingest_sample(
            tag_name="REFA.HCU.K201.SI_4110.PV",
            value=75.0,
            quality="Good",
            effective_at_utc="2026-06-15T08:10:00Z",
            recorded_at_utc="2026-06-15T08:10:05Z",
            published_at_utc="2026-06-15T08:15:30Z",
        )
        if ddata is None:
            raise RuntimeError("Expected K-201 Sparkplug B DDATA event")
        vis_0815 = filter_visible_ot_events([ddata], "2026-06-15T08:15:00Z")
        vis_0816 = filter_visible_ot_events([ddata], "2026-06-15T08:16:00Z")
        topic = "spBv1.0/ppc/DDATA/REFA/HCU"
        payload_json = json.dumps(
            {
                "topic": topic,
                "tag_name": ddata.tag_name,
                "value": ddata.value,
                "quality": ddata.quality,
                "effective_at_utc": ddata.effective_at_utc,
                "published_at_utc": ddata.published_at_utc,
            },
            sort_keys=True,
        )
        _run_compose(
            cdir,
            ["exec", "-T", "mosquitto", "mosquitto_pub", "-h", "127.0.0.1", "-r", "-t", topic, "-m", payload_json],
            env=compose_env,
            project_name=project_name,
        )
        try:
            got_raw = _run_compose(
                cdir,
                ["exec", "-T", "mosquitto", "mosquitto_sub", "-h", "127.0.0.1", "-t", topic, "-C", "1", "-W", "5"],
                env=compose_env,
                project_name=project_name,
            ).stdout.strip()
        finally:
            _run_compose(
                cdir,
                ["exec", "-T", "mosquitto", "mosquitto_pub", "-h", "127.0.0.1", "-r", "-n", "-t", topic],
                env=compose_env,
                project_name=project_name,
            )
        received = json.loads(got_raw)
        ok = (
            len(births) >= 1
            and len(vis_0815) == 0
            and len(vis_0816) == 1
            and received["tag_name"] == "REFA.HCU.K201.SI_4110.PV"
            and float(received["value"]) == 75.0
        )
        meta = {
            "topic": topic,
            "birth_event_count": len(births),
            "received_tag_name": str(received["tag_name"]),
            "received_value": float(received["value"]),
            "ot_visible_at_0815_count": len(vis_0815),
            "ot_visible_at_0816_count": len(vis_0816),
            "status": "PASSED" if ok else "FAILED",
        }
        return meta, received


def _collect_live_runtime_versions(
    *,
    cdir: Path,
    compose_env: Mapping[str, str],
    project_name: str | None,
    pg_version_sql: str,
    mysql_version_sql: str,
    nats_monitor_port: int,
) -> dict[str, str | None]:
    neo_ver = None
    try:
        neo_ver = _run_compose(
            cdir, ["exec", "-T", "neo4j", "neo4j", "--version"], env=compose_env, timeout=20.0, project_name=project_name
        ).stdout.strip()
    except Exception:
        neo_ver = None
    nats_ver = None
    try:
        _, varz = _http_json(f"http://127.0.0.1:{nats_monitor_port}/varz")
        if isinstance(varz, dict) and varz.get("version"):
            nats_ver = str(varz["version"])
    except Exception:
        nats_ver = None
    node_ver = None
    if shutil.which("node") is not None:
        try:
            node_ver = subprocess.check_output(["node", "--version"], text=True, timeout=10.0).strip()
        except Exception:
            node_ver = None
    wasm_ver = None
    pkg_json = REPO_ROOT / "apps" / "web" / "node_modules" / "@relate" / "relate-wasm" / "package.json"
    if pkg_json.is_file():
        try:
            wasm_ver = str(json.loads(pkg_json.read_text(encoding="utf-8")).get("version"))
        except Exception:
            wasm_ver = None
    return {
        "postgres_version": pg_version_sql.strip(),
        "mysql_version": mysql_version_sql.strip(),
        "neo4j_version": neo_ver,
        "nats_version": nats_ver,
        "duckdb_version": duckdb.__version__,
        "node_version": node_ver,
        "relate_wasm_version": wasm_ver,
    }


def run_live_slice1_r5_execution(
    *,
    compose_dir: str | Path = INFRA_DIR,
    project_name: str | None = None,
    postgres_port: int = 5432,
    mysql_port: int = 3306,
    neo4j_http_port: int = 7474,
    nats_port: int = 4222,
    nats_monitor_port: int = 8222,
    otel_http_port: int = 4318,
    otel_health_port: int = 13133,
    r2_standard_env_path: str | Path,
) -> dict[str, Any]:
    """Execute Scenario A & B + DEV-R5-06 end to end THROUGH live Compose stores and publish persistent WP-5 Delta."""
    import psycopg

    from lakehouse.delta.wp0_probes import load_env_file, make_s3_client, r2_storage_options

    cdir = Path(compose_dir)
    pg_user = _safe_ident(os.environ.get("PPC_POSTGRES_USER", "ppc_dev"))
    pg_pass = _require_env("PPC_POSTGRES_PASSWORD")
    pg_db = _safe_ident(os.environ.get("PPC_POSTGRES_DB", "ppc"))
    mysql_user = _safe_ident(os.environ.get("PPC_MYSQL_USER", "ppc_logistics"))
    mysql_pass = _require_env("PPC_MYSQL_PASSWORD")
    mysql_db = _safe_ident(os.environ.get("PPC_MYSQL_DATABASE", "logistics"))
    neo4j_auth = _require_env("PPC_NEO4J_AUTH")
    neo4j_user, _, neo4j_pass = neo4j_auth.partition("/")
    neo4j_auth_hdr = "Basic " + base64.b64encode(f"{neo4j_user}:{neo4j_pass}".encode("utf-8")).decode("ascii")
    neo4j_url = f"http://127.0.0.1:{neo4j_http_port}"

    compose_env = {
        "PPC_POSTGRES_PORT": str(postgres_port),
        "PPC_MYSQL_PORT": str(mysql_port),
        "PPC_NEO4J_HTTP_PORT": str(neo4j_http_port),
        "PPC_NATS_PORT": str(nats_port),
        "PPC_NATS_MONITOR_PORT": str(nats_monitor_port),
        "PPC_OTEL_HTTP_PORT": str(otel_http_port),
        "PPC_OTEL_HEALTH_PORT": str(otel_health_port),
        "MYSQL_PWD": mysql_pass,
    }
    pg_dsn = f"postgresql://{pg_user}:{pg_pass}@127.0.0.1:{postgres_port}/{pg_db}"

    t0 = time.monotonic()
    live_branch = "live-r5-slice1"

    # 1. Run DEV-R5-06 adverse & 6-hour shift suite (calls production EDI gate + FinancePostingOutboxAdapter)
    dev_r5_06 = run_dev_r5_06_adverse_and_shift_suite()

    # 2. Live Mosquitto Sparkplug B pub/sub for Scenario A K-201 derate sample
    mosq_res, live_ot_sample = _exercise_live_mosquitto_sparkplug(
        cdir=cdir, compose_env=compose_env, project_name=project_name
    )

    # 3. Live MySQL 8.4 atomic Scenario B S2-M1 movement + outbox commit & readback
    s2_m1_payload = {"movement_id": "S2-M1", "tank_id": "TK-101H", "receipt_bbl": 500.0}
    s2_m1_json = json.dumps(s2_m1_payload, sort_keys=True, separators=(",", ":"))
    s2_m1_digest = hashlib.sha256(s2_m1_json.encode("utf-8")).hexdigest()
    mysql_seed_sql = f"""
    CREATE TABLE IF NOT EXISTS live_r5_movements (
        movement_id VARCHAR(64) PRIMARY KEY,
        branch_id VARCHAR(64) NOT NULL,
        tank_id VARCHAR(64) NOT NULL,
        receipt_bbl DOUBLE NOT NULL
    );
    CREATE TABLE IF NOT EXISTS live_r5_outbox_entries (
        outbox_id INT AUTO_INCREMENT PRIMARY KEY,
        delivery_key VARCHAR(128) NOT NULL UNIQUE,
        event_id VARCHAR(64) NOT NULL,
        branch_id VARCHAR(64) NOT NULL,
        payload_json TEXT NOT NULL,
        payload_digest VARCHAR(64) NOT NULL,
        publish_status VARCHAR(32) NOT NULL
    );
    TRUNCATE TABLE live_r5_movements;
    TRUNCATE TABLE live_r5_outbox_entries;
    START TRANSACTION;
    INSERT INTO live_r5_movements VALUES ('S2-M1', 'scn-b-s2', 'TK-101H', 500.0);
    INSERT INTO live_r5_outbox_entries (delivery_key, event_id, branch_id, payload_json, payload_digest, publish_status)
    VALUES ('logistics_mysql:scn-b-s2:tank:TK-101H:S2-M1:v1', 'S2-M1', 'scn-b-s2', '{s2_m1_json}', '{s2_m1_digest}', 'PENDING');
    COMMIT;
    """
    try:
        _run_compose(
            cdir,
            ["exec", "-T", "-e", "MYSQL_PWD", "mysql", "mysql", "-u", mysql_user, mysql_db],
            env=compose_env,
            input_text=mysql_seed_sql,
            project_name=project_name,
        )
        mysql_version_sql = _run_compose(
            cdir,
            ["exec", "-T", "-e", "MYSQL_PWD", "mysql", "mysql", "-N", "-B", "-u", mysql_user, mysql_db, "-e", "SELECT VERSION();"],
            env=compose_env,
            project_name=project_name,
        ).stdout.strip()
        mysql_mov_row = _run_compose(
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
                mysql_user,
                mysql_db,
                "-e",
                "SELECT movement_id, tank_id, receipt_bbl FROM live_r5_movements WHERE movement_id='S2-M1';",
            ],
            env=compose_env,
            project_name=project_name,
        ).stdout.strip().split("\t")
        mysql_outbox_row = _run_compose(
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
                mysql_user,
                mysql_db,
                "-e",
                "SELECT delivery_key, event_id, branch_id, payload_json, payload_digest, publish_status FROM live_r5_outbox_entries;",
            ],
            env=compose_env,
            project_name=project_name,
        ).stdout.strip().split("\t")
        if len(mysql_mov_row) != 3 or len(mysql_outbox_row) != 6 or mysql_outbox_row[1] != "S2-M1":
            raise RuntimeError("Failed to read committed Scenario B S2-M1 movement/outbox from live MySQL")

        # 3b. Persist live Mosquitto OT sample into TimescaleDB hypertable FIRST, then gate NATS on 08:15 vs 08:16 SQL cutoff!
        with psycopg.connect(pg_dsn, autocommit=False) as pg_hist_conn:
            with pg_hist_conn.cursor() as hcur:
                hcur.execute("SELECT version();")
                pg_version_sql = str(hcur.fetchone()[0])
                hcur.execute("DROP TABLE IF EXISTS historian.live_r5_ot_samples;")
                hcur.execute(
                    """
                    CREATE TABLE historian.live_r5_ot_samples (
                        tag_name TEXT NOT NULL,
                        effective_at_utc TIMESTAMPTZ NOT NULL,
                        published_at_utc TIMESTAMPTZ NOT NULL,
                        value DOUBLE PRECISION NOT NULL,
                        quality TEXT NOT NULL,
                        PRIMARY KEY (tag_name, effective_at_utc)
                    );
                    SELECT create_hypertable('historian.live_r5_ot_samples', 'effective_at_utc', if_not_exists => TRUE);
                    """
                )
                hcur.execute(
                    """
                    INSERT INTO historian.live_r5_ot_samples
                    (tag_name, effective_at_utc, published_at_utc, value, quality)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        str(live_ot_sample["tag_name"]),
                        str(live_ot_sample["effective_at_utc"]),
                        str(live_ot_sample["published_at_utc"]),
                        float(live_ot_sample["value"]),
                        str(live_ot_sample["quality"]),
                    ),
                )
                pg_hist_conn.commit()
                hcur.execute(
                    "SELECT COUNT(*) FROM historian.live_r5_ot_samples WHERE published_at_utc <= '2026-06-15T08:15:00Z'"
                )
                pg_ot_0815_count = int(hcur.fetchone()[0])
                hcur.execute(
                    "SELECT tag_name, value FROM historian.live_r5_ot_samples WHERE published_at_utc <= '2026-06-15T08:16:00Z'"
                )
                pg_ot_0816_rows = hcur.fetchall()
                if pg_ot_0815_count != 0 or len(pg_ot_0816_rows) != 1:
                    raise RuntimeError(
                        f"Unexpected TimescaleDB historian cutoff counts: 08:15={pg_ot_0815_count}, 08:16={len(pg_ot_0816_rows)}"
                    )
                hist_tag_name = str(pg_ot_0816_rows[0][0])
                live_k201_speed_pct = float(pg_ot_0816_rows[0][1])

        # 4. Live NATS JetStream publish built STRICTLY from historian 08:16 readback + MySQL outbox readback
        scn_a_pub_env = {
            "delivery_key": "refinery_pg:scn-a-baseline:unit:4B:rev1",
            "event_id": "EVT-DERATE-K201",
            "branch_id": "scn-a-baseline",
            "payload": {
                "unit": "4B",
                "compressor": "K-201",
                "tag_name": hist_tag_name,
                "compressor_circ_fraction": round(live_k201_speed_pct / 100.0, 6),
            },
        }
        scn_a_pub_env["payload_digest"] = _canonical_sha256(scn_a_pub_env["payload"])
        scn_b_pub_env = {
            "delivery_key": mysql_outbox_row[0],
            "event_id": mysql_outbox_row[1],
            "branch_id": mysql_outbox_row[2],
            "payload": json.loads(mysql_outbox_row[3]),
            "payload_digest": mysql_outbox_row[4],
        }
        nats_res, pulled_scn_a, pulled_scn_b = asyncio.run(
            _exercise_live_nats_jetstream(nats_port, scn_a_pub_env, scn_b_pub_env)
        )

        # 5. Live PostgreSQL 17: Silver staging atomic inbox deduplication & quarantine, Argon2id RBAC,
        #    PolicyGateService, and workflow_state ActionReceipt readback
        run_pw = secrets.token_urlsafe(18)
        pg_auth = PostgresAuthRBACStore(pg_dsn, signing_secret=secrets.token_hex(24), init_schema=True)
        try:
            pg_auth.seed_fixture_accounts(run_pw, update_existing_passwords=True, require_argon2=True)
            planner_tok = pg_auth.issue_token("planner_1", run_pw)
            sup_tok = pg_auth.issue_token("shift_supervisor", run_pw)
            auditor_tok = pg_auth.issue_token("auditor_1", run_pw)
            agent_tok = pg_auth.issue_token("ppc_agent_1", run_pw)
            if not (planner_tok and sup_tok and auditor_tok and agent_tok):
                raise RuntimeError("Failed to issue Argon2id session tokens from live PostgreSQL")
            planner_ctx = pg_auth.authenticate_request(planner_tok)
            sup_ctx = pg_auth.authenticate_request(sup_tok)
            auditor_ctx = pg_auth.authenticate_request(auditor_tok)
            agent_forged_ctx = pg_auth.authenticate_request(agent_tok, headers={"X-Role": "Shift Supervisor"})
            if not (planner_ctx and sup_ctx and auditor_ctx and agent_forged_ctx):
                raise RuntimeError("Failed to verify signed tokens against live PostgreSQL")

            with psycopg.connect(pg_dsn, autocommit=False) as pg_conn:
                with pg_conn.cursor() as cur:
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS silver_staging.live_r5_inbox_receipts (
                            delivery_key TEXT PRIMARY KEY,
                            event_id TEXT NOT NULL,
                            branch_id TEXT NOT NULL,
                            payload_digest TEXT NOT NULL,
                            status TEXT NOT NULL
                        );
                        CREATE TABLE IF NOT EXISTS silver_staging.live_r5_staging_events (
                            delivery_key TEXT PRIMARY KEY,
                            event_id TEXT NOT NULL,
                            branch_id TEXT NOT NULL,
                            payload_json JSONB NOT NULL
                        );
                        CREATE TABLE IF NOT EXISTS silver_staging.live_r5_quarantine (
                            quarantine_id SERIAL PRIMARY KEY,
                            delivery_key TEXT NOT NULL,
                            expected_digest TEXT NOT NULL,
                            incoming_digest TEXT NOT NULL,
                            status TEXT NOT NULL
                        );
                        CREATE TABLE IF NOT EXISTS workflow_state.live_r5_action_receipts (
                            receipt_id TEXT PRIMARY KEY,
                            proposal_id TEXT NOT NULL,
                            approver_role TEXT NOT NULL,
                            execution_status TEXT NOT NULL
                        );
                        TRUNCATE silver_staging.live_r5_inbox_receipts,
                                 silver_staging.live_r5_staging_events,
                                 silver_staging.live_r5_quarantine,
                                 workflow_state.live_r5_action_receipts;
                        ALTER TABLE silver_staging.live_r5_quarantine
                            ADD COLUMN IF NOT EXISTS identity_json TEXT NOT NULL,
                            ADD COLUMN IF NOT EXISTS identity_sha256 TEXT NOT NULL;
                        CREATE UNIQUE INDEX IF NOT EXISTS live_r5_conflict_received
                            ON silver_staging.live_r5_quarantine (identity_sha256, incoming_digest);
                        """
                    )
                    pg_conn.commit()

                    pg_scn_a_first = _pg_atomic_consume(pg_conn, pulled_scn_a)
                    pg_scn_a_dup = _pg_atomic_consume(pg_conn, pulled_scn_a)
                    pg_scn_b_first = _pg_atomic_consume(pg_conn, pulled_scn_b)
                    pg_scn_b_dup = _pg_atomic_consume(pg_conn, pulled_scn_b)
                    pg_scn_b_conflict = _pg_atomic_consume(pg_conn, {
                        **pulled_scn_b,
                        "payload": {"movement_id": "S2-M1", "tank_id": "TK-101H", "receipt_bbl": 999.0},
                    })

                    # Read back LIVE staged values from PostgreSQL to drive downstream Scenario A & B models!
                    cur.execute(
                        "SELECT (payload_json->>'compressor_circ_fraction')::double precision "
                        "FROM silver_staging.live_r5_staging_events WHERE event_id = 'EVT-DERATE-K201'"
                    )
                    live_circ_frac = float(cur.fetchone()[0])
                    cur.execute(
                        "SELECT COALESCE(SUM((payload_json->>'receipt_bbl')::double precision), 0.0) "
                        "FROM silver_staging.live_r5_staging_events WHERE branch_id = 'scn-b-s2'"
                    )
                    live_s2_credited_bbl = float(cur.fetchone()[0])
                    cur.execute("SELECT COUNT(*) FROM silver_staging.live_r5_staging_events")
                    pg_staging_count = int(cur.fetchone()[0])
                    cur.execute("SELECT COUNT(*) FROM silver_staging.live_r5_quarantine WHERE status = 'PENDING_IDENTITY_STEWARD'")
                    pg_quarantine_count = int(cur.fetchone()[0])

                    # Run Scenario A physics + Pyomo/HiGHS Planning LP + EQ-09 backcasting from live-PG-readback derate
                    oracle = json.loads(ORACLE_PATH.read_text(encoding="utf-8"))
                    h2cont_oracle = oracle["scenarios"]["SCN-A-H2CONT"]
                    h2_norm = eq.h2_header_balance(107.0, 73.0, 5.0, 5.0, 5.0, 40.0)
                    live_hcu_t125 = eq.hcu_evaluate(
                        requested_feed_bbl_per_day=30000.0,
                        compressor_circ_fraction=live_circ_frac,
                        h2_allocable_t_per_day=float(h2_norm["hcu_headroom_t_per_day"]),
                        fixture_mode=True,
                    )
                    live_hcu_30001 = eq.hcu_evaluate(
                        requested_feed_bbl_per_day=30001.0,
                        compressor_circ_fraction=live_circ_frac,
                        h2_allocable_t_per_day=float(h2_norm["hcu_headroom_t_per_day"]),
                        fixture_mode=True,
                    )
                    h2_cont = eq.h2_header_balance(float(h2cont_oracle["smr_h2_t_per_day"]), 73.0, 5.0, 5.0, 5.0, 40.0)
                    live_hcu_h2cont = eq.hcu_evaluate(
                        requested_feed_bbl_per_day=30000.0,
                        compressor_circ_fraction=live_circ_frac,
                        h2_allocable_t_per_day=float(h2_cont["hcu_headroom_t_per_day"]),
                        fixture_mode=True,
                    )
                    utility_basis = load_refinery_a_utility_basis()
                    lp_t125_in = PlanningLPInputs(
                        case_id="SCN-A-T125",
                        branch_id="scn-a-baseline",
                        hcu_max_bpd=float(live_hcu_t125["max_feed_bbl_per_day"]),
                    )
                    lp_t125 = solve_constrained_planning_lp(lp_t125_in, **utility_basis)
                    lp_30001 = solve_constrained_planning_lp(
                        PlanningLPInputs(
                            case_id="SCN-A-30001",
                            branch_id="scn-a-baseline",
                            hcu_max_bpd=float(live_hcu_t125["max_feed_bbl_per_day"]),
                            fixed_hcu_bpd=30001.0,
                        ),
                        **utility_basis,
                    )
                    lp_h2cont = solve_constrained_planning_lp(
                        PlanningLPInputs(
                            case_id="SCN-A-H2CONT",
                            branch_id="scn-a-h2cont",
                            hcu_max_bpd=float(live_hcu_t125["max_feed_bbl_per_day"]),
                            h2_hcu_headroom_t_per_day=float(h2_cont["hcu_headroom_t_per_day"]),
                        ),
                        smr_h2_t_per_day=float(h2_cont["smr_effective_t_per_day"]),
                        **utility_basis,
                    )
                    alt_in = PlanningLPInputs(
                        case_id="SCN-A-UC3-ALT",
                        branch_id="scn-a-alt",
                        hcu_max_bpd=float(live_hcu_t125["max_feed_bbl_per_day"]),
                        hcu_ulsd_yield_vol=0.430,
                        delta_hcu_ulsd_yield_vol=0.012,
                        butane_max_vol_frac=0.034,
                        price_ulsd=106.0,
                    )
                    backcast = run_uc3_three_way_backcast(
                        orig_inputs=lp_t125_in,
                        recalibrated_hcu_ulsd_yield=0.442,
                        recalibrated_butane_max_vol_frac=0.034,
                        decision_alt_inputs=alt_in,
                        assumed_delta_usd_per_day=-125000.0,
                        compressor_circ_fraction=live_circ_frac,
                        rvp_cap_psi=9.00,
                        use_constrained_lp=True,
                        utility_basis=utility_basis,
                    )

                    # Run Scenario A RecordedResponseAgentAdapter + PolicyGateService backed by LIVE Postgres RBAC
                    adapter = RecordedResponseAgentAdapter(AGENT_FIXTURE_PATH)
                    agent_resp = adapter.run_investigation("SCN-A-T125", "2026-06-15T08:16:00Z", "Planner")
                    rec_act = agent_resp["recommended_action"]
                    action_payload = {
                        "unit": str(rec_act["target_unit"]),
                        "baseline_feed_bbl_per_day": float(live_hcu_t125["max_feed_bbl_per_day"]),
                        "feed_bbl_per_day": float(rec_act["requested_feed_bbl_per_day"]),
                        "rate_change_bbl_per_day": float(rec_act["rate_change_bbl_per_day"]),
                        "rate_change_pct": float(rec_act["rate_change_pct"]),
                    }
                    with tempfile.TemporaryDirectory(prefix="ppc-live-pg-gate-") as pg_gate_dir:
                        live_gate = PolicyGateService(THRESHOLDS_PATH, Path(pg_gate_dir) / "policy.db")
                        try:
                            t_live = datetime(2026, 6, 15, 8, 40, tzinfo=timezone.utc)
                            live_prop = live_gate.submit_proposal(
                                proposal_id="PROP-LIVE-R5-01",
                                branch_id="scn-a-baseline",
                                action_type=str(rec_act["action_type"]),
                                proposer_id="usr-agent-1",
                                proposer_is_agent=True,
                                payload=action_payload,
                                metrics={
                                    "margin_effect_usd": float(rec_act["margin_effect_usd"]),
                                    "rate_change_bbl_per_day": float(rec_act["rate_change_bbl_per_day"]),
                                    "rate_change_pct": float(rec_act["rate_change_pct"]),
                                },
                                now_utc=t_live,
                                expected_source_revision="rev-1",
                            )
                            forged_res = live_gate.authorize_proposal_with_session(
                                auth_store=pg_auth,
                                token=agent_tok,
                                headers={"X-Role": "Shift Supervisor"},
                                auth_id="AUTH-LIVE-FORGED",
                                proposal_id="PROP-LIVE-R5-01",
                                branch_id="scn-a-baseline",
                                payload_digest=live_prop["payload_digest"],
                                now_utc=t_live,
                            )
                            sup_res = live_gate.authorize_proposal_with_session(
                                auth_store=pg_auth,
                                token=sup_tok,
                                auth_id="AUTH-LIVE-SUP",
                                proposal_id="PROP-LIVE-R5-01",
                                branch_id="scn-a-baseline",
                                payload_digest=live_prop["payload_digest"],
                                now_utc=t_live,
                            )
                            live_exec = live_gate.execute_authorized_action(
                                idempotency_key="EXEC-LIVE-R5-01",
                                proposal_id="PROP-LIVE-R5-01",
                                auth_id="AUTH-LIVE-SUP",
                                branch_id="scn-a-baseline",
                                payload=action_payload,
                                now_utc=t_live,
                                current_source_revision="rev-1",
                            )
                            live_replay_denied = live_gate.execute_authorized_action(
                                idempotency_key="EXEC-LIVE-R5-02-REPLAY",
                                proposal_id="PROP-LIVE-R5-01",
                                auth_id="AUTH-LIVE-SUP",
                                branch_id="scn-a-baseline",
                                payload=action_payload,
                                now_utc=t_live,
                                current_source_revision="rev-1",
                            )
                        finally:
                            live_gate.close()

                    agent_forged_denied = (
                        agent_forged_ctx["roles"] == ["Agent"]
                        and forged_res["status"] == "DENIED"
                        and sup_res["status"] == "AUTHORIZED"
                        and live_exec["status"] == "EXECUTED"
                        and live_replay_denied.get("reason") == "PROPOSAL_ALREADY_EXECUTED"
                    )
                    # Persist REAL execution receipt in live PostgreSQL workflow_state and read it back
                    cur.execute(
                        """
                        INSERT INTO workflow_state.live_r5_action_receipts
                        VALUES (%s, %s, %s, %s)
                        """,
                        ("EXEC-LIVE-R5-01", "PROP-LIVE-R5-01", sup_ctx["roles"][0], str(live_exec["status"])),
                    )
                    pg_conn.commit()
                    cur.execute(
                        "SELECT receipt_id, execution_status FROM workflow_state.live_r5_action_receipts WHERE receipt_id = 'EXEC-LIVE-R5-01'"
                    )
                    pg_rcpt_row = cur.fetchone()
                    pg_action_receipt_status = str(pg_rcpt_row[1]) if pg_rcpt_row is not None else "MISSING"
        finally:
            pg_auth.close()

        # Run Scenario B EQ-02 tank balance & INFO-001 reader_as_of directly from live-PG-readback 500 bbl!
        basis = yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))
        tk101h_spec = next(t for t in basis["tanks"] if t["id"] == "TK-101H")
        sg = float(tk101h_spec["ref_sg_60_60"])
        live_tk_step = eq.step_tank_with_exact_crossing(
            opening_mass_kg=eq.volume_bbl_to_mass_kg(float(tk101h_spec["initial_bbl"]), sg),
            min_mass_kg=eq.volume_bbl_to_mass_kg(float(tk101h_spec["working_min_bbl"]), sg),
            max_mass_kg=eq.volume_bbl_to_mass_kg(float(tk101h_spec["working_max_bbl"]), sg),
            inflow_rate_kg_s=eq.volume_bbl_to_mass_kg(live_s2_credited_bbl, sg) / 300.0,
            outflow_rate_kg_s=0.0,
            dt_s=300.0,
            loss_rate_kg_s=0.0,
            rule="block",
        )
        live_tk101h_bbl = eq.mass_kg_to_volume_bbl(live_tk_step.closing_mass_kg, sg)
        from evaluations.scenario_b_slice import evaluate_scenario_b_lot_gates, max_crude_sulfur_wt_pct_from_basis

        s2_l1_gate, s2_l2_gate, live_l1_cover_days, live_l2_cover_days = evaluate_scenario_b_lot_gates(
            live_tk101h_bbl,
            max_crude_sulfur_wt_pct=max_crude_sulfur_wt_pct_from_basis(basis),
        )
        s2_grants = [
            AccessGrant(
                role="Planner",
                channel="workspace",
                purpose="crude-disposition",
                valid_from_utc="2026-06-15T08:00:00Z",
                recorded_at_utc="2026-06-15T08:00:00Z",
                effect="ALLOW",
            )
        ]
        s2_pubs = [
            PublicationRecord(
                publication_id="S2-P1",
                subject_key="assay:TK-101H:LOT-44",
                branch_id="scn-b-s2",
                release_id="REL-S2-P1",
                supersession_ordinal=1,
                effective_at_utc="2026-06-15T08:00:00Z",
                recorded_at_utc="2026-06-15T09:00:00Z",
                published_at_utc="2026-06-15T09:20:00Z",
                allowed_roles=("Planner",),
                supersedes_publication_id=None,
                payload={"lot_status": s2_l1_gate["disposition"]},
            ),
            PublicationRecord(
                publication_id="S2-P2",
                subject_key="assay:TK-101H:LOT-44",
                branch_id="scn-b-s2",
                release_id="REL-S2-P2",
                supersession_ordinal=2,
                effective_at_utc="2026-06-15T08:00:00Z",
                recorded_at_utc="2026-06-15T12:00:00Z",
                published_at_utc="2026-06-15T12:30:00Z",
                allowed_roles=("Planner",),
                supersedes_publication_id="S2-P1",
                payload={"lot_status": s2_l2_gate["disposition"]},
            ),
            PublicationRecord(
                publication_id="S2-L1",
                subject_key="release:TK-101H:LOT-44",
                branch_id="scn-b-s2",
                release_id="S2-L1",
                supersession_ordinal=1,
                effective_at_utc="2026-06-15T09:40:00Z",
                recorded_at_utc="2026-06-15T09:40:00Z",
                published_at_utc="2026-06-15T09:45:00Z",
                allowed_roles=("Planner",),
                supersedes_publication_id=None,
                payload={"inventory_days_of_cover": round(live_l1_cover_days, 8)},
            ),
            PublicationRecord(
                publication_id="S2-L2",
                subject_key="release:TK-101H:LOT-44",
                branch_id="scn-b-s2",
                release_id="S2-L2",
                supersession_ordinal=2,
                effective_at_utc="2026-06-15T13:05:00Z",
                recorded_at_utc="2026-06-15T13:05:00Z",
                published_at_utc="2026-06-15T13:10:00Z",
                allowed_roles=("Planner",),
                supersedes_publication_id="S2-L1",
                payload={"inventory_days_of_cover": round(live_l2_cover_days, 8)},
            ),
        ]
        s2_rcpts = [
            DeliveryReceipt("S2-P1", "Planner", "workspace", "2026-06-15T09:30:00Z"),
            DeliveryReceipt("S2-P2", "Planner", "workspace", "2026-06-15T13:00:00Z"),
            DeliveryReceipt("S2-L1", "Planner", "workspace", "2026-06-15T09:50:00Z"),
            DeliveryReceipt("S2-L2", "Planner", "workspace", "2026-06-15T13:15:00Z"),
        ]
        s2_rels = [
            ReleaseEvent("REL-S2-P1", "PUBLISHED", "2026-06-15T09:20:00Z", "2026-06-15T09:30:00Z", "2026-06-15T09:20:00Z"),
            ReleaseEvent("REL-S2-P2", "PUBLISHED", "2026-06-15T12:30:00Z", "2026-06-15T13:00:00Z", "2026-06-15T12:30:00Z"),
            ReleaseEvent("S2-L1", "PUBLISHED", "2026-06-15T09:45:00Z", "2026-06-15T09:50:00Z", "2026-06-15T09:45:00Z"),
            ReleaseEvent("S2-L2", "PUBLISHED", "2026-06-15T13:10:00Z", "2026-06-15T13:15:00Z", "2026-06-15T13:10:00Z"),
        ]
        s2_d1_1000_assay = select_reader_as_of(
            subject_key="assay:TK-101H:LOT-44", branch_id="scn-b-s2",
            reader_role="Planner", reader_cutoff_utc="2026-06-15T10:00:00Z",
            publications=s2_pubs, release_events=s2_rels, receipts=s2_rcpts, grants=s2_grants,
            channel="workspace", purpose="crude-disposition",
        )
        s2_d1_1000_rel = select_reader_as_of(
            subject_key="release:TK-101H:LOT-44", branch_id="scn-b-s2",
            reader_role="Planner", reader_cutoff_utc="2026-06-15T10:00:00Z",
            publications=s2_pubs, release_events=s2_rels, receipts=s2_rcpts, grants=s2_grants,
            channel="workspace", purpose="crude-disposition",
        )
        s2_d1_1000 = {
            "publication_id": s2_d1_1000_assay["publication_id"],
            "release_id": s2_d1_1000_rel["release_id"],
        }
        s2_restated_1315_assay = select_reader_as_of(
            subject_key="assay:TK-101H:LOT-44", branch_id="scn-b-s2",
            reader_role="Planner", reader_cutoff_utc="2026-06-15T13:15:00Z",
            publications=s2_pubs, release_events=s2_rels, receipts=s2_rcpts, grants=s2_grants,
            channel="workspace", purpose="crude-disposition",
        )
        s2_restated_1315_rel = select_reader_as_of(
            subject_key="release:TK-101H:LOT-44", branch_id="scn-b-s2",
            reader_role="Planner", reader_cutoff_utc="2026-06-15T13:15:00Z",
            publications=s2_pubs, release_events=s2_rels, receipts=s2_rcpts, grants=s2_grants,
            channel="workspace", purpose="crude-disposition",
        )
        s2_restated_1315 = {
            "publication_id": s2_restated_1315_assay["publication_id"],
            "release_id": s2_restated_1315_rel["release_id"],
        }
        s2_unauth = select_reader_as_of(
            subject_key="assay:TK-101H:LOT-44", branch_id="scn-b-s2",
            reader_role="ExternalGuest", reader_cutoff_utc="2026-06-15T13:15:00Z",
            publications=s2_pubs, release_events=s2_rels, receipts=s2_rcpts, grants=s2_grants,
            channel="workspace", purpose="crude-disposition",
        )

        # Mark MySQL outbox PUBLISHED and READ BACK the updated status from live MySQL!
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
                mysql_user,
                mysql_db,
                "-e",
                "UPDATE live_r5_outbox_entries SET publish_status='PUBLISHED' WHERE event_id='S2-M1';",
            ],
            env=compose_env,
            project_name=project_name,
        )
        mysql_outbox_status = _run_compose(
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
                mysql_user,
                mysql_db,
                "-e",
                "SELECT publish_status FROM live_r5_outbox_entries WHERE event_id='S2-M1';",
            ],
            env=compose_env,
            project_name=project_name,
        ).stdout.strip()

        # 6. Live Neo4j 5.26.33 + Node @relate/relate-wasm Scenario A POTENTIAL_EXPOSURE parity
        wasm_mod = _load_module("ppc_live_r5_wasm", "apps/relate-wasm/graph_package.py")
        pub_ts = "2026-06-15T08:15:30Z"
        nodes = [
            {"id": "SMR-1", "label": "ProcessUnit", "name": "Steam Methane Reformer 1", "branch_id": live_branch, "published_at_utc": pub_ts, "allowed_roles": ("Planner", "VP Supply and Operations")},
            {"id": "H2-HDR", "label": "UtilityHeader", "name": "Refinery A H2 Header", "branch_id": live_branch, "published_at_utc": pub_ts, "allowed_roles": ("Planner", "VP Supply and Operations")},
            {"id": "4B", "label": "ProcessUnit", "name": "Hydrocracker Unit 4B", "branch_id": live_branch, "published_at_utc": pub_ts, "allowed_roles": ("Planner", "VP Supply and Operations")},
            {"id": "TK-301", "label": "Tank", "name": "ULSD Product Tank TK-301", "branch_id": live_branch, "published_at_utc": pub_ts, "allowed_roles": ("Planner", "VP Supply and Operations")},
            {"id": "TERM-01", "label": "Terminal", "name": "Houston Rack Terminal TERM-01", "branch_id": live_branch, "published_at_utc": pub_ts, "allowed_roles": ("Planner", "VP Supply and Operations")},
            {"id": "CONTRACT-K", "label": "Contract", "name": "Contract K - Gulf Coast ULSD Supply", "branch_id": live_branch, "published_at_utc": pub_ts, "allowed_roles": ("Planner", "VP Supply and Operations")},
            {"id": "CONTRACT-EXEC-CONFIDENTIAL", "label": "Contract", "name": "VP_ONLY_CONTRACT", "branch_id": live_branch, "published_at_utc": pub_ts, "allowed_roles": ("VP Supply and Operations",)},
        ]
        edges = [
            {"source": "SMR-1", "target": "H2-HDR", "type": "SUPPLIES_H2", "branch_id": live_branch, "published_at_utc": pub_ts, "allowed_roles": ("Planner", "VP Supply and Operations")},
            {"source": "H2-HDR", "target": "4B", "type": "FEEDS_H2", "branch_id": live_branch, "published_at_utc": pub_ts, "allowed_roles": ("Planner", "VP Supply and Operations")},
            {"source": "4B", "target": "TK-301", "type": "FEEDS", "branch_id": live_branch, "published_at_utc": pub_ts, "allowed_roles": ("Planner", "VP Supply and Operations")},
            {"source": "TK-301", "target": "TERM-01", "type": "SUPPLIES", "branch_id": live_branch, "published_at_utc": pub_ts, "allowed_roles": ("Planner", "VP Supply and Operations")},
            {"source": "TERM-01", "target": "CONTRACT-K", "type": "FULFILLS", "branch_id": live_branch, "published_at_utc": pub_ts, "allowed_roles": ("Planner", "VP Supply and Operations")},
            {"source": "TERM-01", "target": "CONTRACT-EXEC-CONFIDENTIAL", "type": "FULFILLS", "branch_id": live_branch, "published_at_utc": pub_ts, "allowed_roles": ("VP Supply and Operations",)},
        ]
        _neo4j_tx_commit(
            neo4j_url,
            neo4j_auth_hdr,
            [{"statement": "MATCH (n {branch_id: $b}) DETACH DELETE n", "parameters": {"b": live_branch}}],
        )
        seed_stmts = [
            {
                "statement": f"CREATE (:{_safe_ident(str(n['label']))} $props)",
                "parameters": {
                    "props": {
                        "id": n["id"],
                        "name": n["name"],
                        "badge": "POTENTIAL_EXPOSURE",
                        "branch_id": live_branch,
                        "allowed_roles": list(n["allowed_roles"]),
                    }
                },
            }
            for n in nodes
        ] + [
            {
                "statement": (
                    f"MATCH (a {{id: $s, branch_id: $b}}), (b {{id: $d, branch_id: $b}}) "
                    f"CREATE (a)-[:{_safe_ident(str(e['type']))} {{badge: 'POTENTIAL_EXPOSURE', branch_id: $b, allowed_roles: $r}}]->(b)"
                ),
                "parameters": {"s": e["source"], "d": e["target"], "b": live_branch, "r": list(e["allowed_roles"])},
            }
            for e in edges
        ]
        _neo4j_tx_commit(neo4j_url, neo4j_auth_hdr, seed_stmts)
        neo_role_q = (
            "MATCH p = (u:ProcessUnit {id: '4B', branch_id: $b})-[*1..]->(d {branch_id: $b}) "
            "WHERE ALL(n IN nodes(p) WHERE $role IN n.allowed_roles) "
            "AND ALL(r IN relationships(p) WHERE $role IN r.allowed_roles) "
            "RETURN DISTINCT d.id AS id, d.badge AS badge ORDER BY id"
        )
        neo_planner = [
            {"id": r["row"][0], "badge": r["row"][1]}
            for r in _neo4j_tx_commit(
                neo4j_url, neo4j_auth_hdr, [{"statement": neo_role_q, "parameters": {"b": live_branch, "role": "Planner"}}]
            )["results"][0]["data"]
        ]
        neo_vp = [
            {"id": r["row"][0], "badge": r["row"][1]}
            for r in _neo4j_tx_commit(
                neo4j_url,
                neo4j_auth_hdr,
                [{"statement": neo_role_q, "parameters": {"b": live_branch, "role": "VP Supply and Operations"}}],
            )["results"][0]["data"]
        ]
        neo_guest = [
            {"id": r["row"][0], "badge": r["row"][1]}
            for r in _neo4j_tx_commit(
                neo4j_url, neo4j_auth_hdr, [{"statement": neo_role_q, "parameters": {"b": live_branch, "role": "ExternalGuest"}}]
            )["results"][0]["data"]
        ]
        planner_pkg = wasm_mod.build_filtered_graph_package(
            branch_id=live_branch, reader_role="Planner", reader_cutoff_utc="2026-06-15T10:30:00Z", nodes=nodes, edges=edges
        )
        vp_pkg = wasm_mod.build_filtered_graph_package(
            branch_id=live_branch,
            reader_role="VP Supply and Operations",
            reader_cutoff_utc="2026-06-15T10:30:00Z",
            nodes=nodes,
            edges=edges,
        )
        wasm_q = 'MATCH (u:ProcessUnit {id: "4B"})-[*1..]->(d) RETURN DISTINCT d.id AS id, d.badge AS badge ORDER BY id'
        wasm_planner = _run_relate_wasm_node_parity(wasm_mod.build_cypher_seed_statements(planner_pkg), wasm_q)
        wasm_vp = _run_relate_wasm_node_parity(wasm_mod.build_cypher_seed_statements(vp_pkg), wasm_q)
        neo_wasm_exact = (
            wasm_planner is not None
            and wasm_vp is not None
            and wasm_planner == neo_planner
            and wasm_vp == neo_vp
            and len(neo_guest) == 0
            and [r["id"] for r in neo_planner] == ["CONTRACT-K", "TERM-01", "TK-301"]
            and "CONTRACT-EXEC-CONFIDENTIAL" in [r["id"] for r in neo_vp]
        )

        # 7. Live OTel Collector redacted trace ingest from Scenario A RecordedResponseAgentAdapter
        _, otel_health = _http_json(f"http://127.0.0.1:{otel_health_port}/")
        redacted_attrs = redact_otel_attributes(
            {
                "ppc.scenario_id": "SCN-A-T125",
                "ppc.agent_case": "SCN-A-T125",
                "restricted_payload": "TOP_SECRET_MUST_REDACT_R5",
                "api_key": "sk-or-never-emit-r5",
            }
        )
        otel_status, _ = _http_json(
            f"http://127.0.0.1:{otel_http_port}/v1/traces",
            method="POST",
            payload={
                "resourceSpans": [
                    {
                        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "ppc-live-r5"}}]},
                        "scopeSpans": [
                            {
                                "scope": {"name": "ppc.live.r5"},
                                "spans": [
                                    {
                                        "traceId": "abcdef0123456789abcdef0123456789",
                                        "spanId": "abcdef0123456789",
                                        "name": "live_slice1_scenario_a_agent",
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
            },
        )
        otel_ok = (
            isinstance(otel_health, dict)
            and otel_health.get("status") == "Server available"
            and otel_status == 200
            and redacted_attrs["restricted_payload"] == "[REDACTED]"
            and redacted_attrs["api_key"] == "[REDACTED]"
            and str(rec_act["target_unit"]) == "4B"
        )

        # 8. Idempotent PERSISTENT WP-5 Delta Gold/KPI table publication to live Cloudflare R2 (ADR-0067 D3-A)
        std_env = load_env_file(r2_standard_env_path)
        r2_bucket = std_env["R2_BUCKET"]
        s3 = make_s3_client(std_env)
        storage_opts = r2_storage_options(std_env)
        r2_delta_uri = f"s3://{r2_bucket}/{PERSISTENT_WP5_DELTA_SUBPATH}"
        kpi_input_rows = build_wp5_persistent_kpi_rows(
            t125_max_feed_bbl_per_day=float(live_hcu_t125["max_feed_bbl_per_day"]),
            h2cont_max_feed_bbl_per_day=float(live_hcu_h2cont["max_feed_bbl_per_day"]),
            tk101h_bbl=live_tk101h_bbl,
        )
        pa_tbl = pa.Table.from_pylist(kpi_input_rows, schema=_wp5_persistent_kpi_arrow_schema())

        delta_publish_status, pinned_delta_version = _publish_wp5_snapshot(
            s3, r2_bucket, r2_delta_uri, storage_opts, pa_tbl
        )

        # Read back strictly read-only via DuckDB delta_scan over live R2
        endpoint_host = std_env["R2_ENDPOINT"].removeprefix("https://").removeprefix("http://").rstrip("/")
        con = duckdb.connect(":memory:")
        try:
            con.execute("INSTALL delta; LOAD delta;")
            con.execute("INSTALL httpfs; LOAD httpfs;")
            con.execute(
                """
                CREATE SECRET r2_wp5_ro (
                    TYPE S3,
                    KEY_ID $key_id,
                    SECRET $secret,
                    ENDPOINT $endpoint,
                    REGION $region,
                    URL_STYLE 'path'
                );
                """,
                {
                    "key_id": std_env["R2_ACCESS_KEY_ID"],
                    "secret": std_env["R2_SECRET_ACCESS_KEY"],
                    "endpoint": endpoint_host,
                    "region": std_env.get("R2_REGION", "auto"),
                },
            )
            recomputed_kpis = _rows_from_cursor(
                con.execute(build_kpi_recompute_sql(f"delta_scan('{r2_delta_uri}')"))
            )
            raw_count = int(con.execute(f"SELECT COUNT(*) FROM delta_scan('{r2_delta_uri}')").fetchone()[0])
        finally:
            con.close()
        duckdb_ro_verified = raw_count == len(kpi_input_rows) and len(recomputed_kpis) == len(kpi_input_rows)

        release_manifest = build_release_manifest(
            release_id="SLICE1-WP5-GOLD-KPI-V1",
            branch_id="scn-a-baseline",
            status="PUBLISHED",
            published_at_utc="2026-06-15T13:15:00Z",
            cutoff_utc="2026-06-15T13:15:00Z",
            delta_tables={PERSISTENT_WP5_DELTA_SUBPATH: pinned_delta_version},
            kpi_rows=recomputed_kpis,
        )

        runtime_versions = _collect_live_runtime_versions(
            cdir=cdir,
            compose_env=compose_env,
            project_name=project_name,
            pg_version_sql=pg_version_sql,
            mysql_version_sql=mysql_version_sql,
            nats_monitor_port=nats_monitor_port,
        )
        git_sha, git_dirty = _git_head_state()
        elapsed = time.monotonic() - t0
        all_passed = (
            dev_r5_06["status"] == "PASSED"
            and nats_res["status"] == "PASSED"
            and mosq_res["status"] == "PASSED"
            and planner_ctx["roles"] == ["Planner"]
            and sup_ctx["roles"] == ["Shift Supervisor"]
            and auditor_ctx["roles"] == ["Auditor"]
            and agent_forged_denied
            and pg_ot_0815_count == 0
            and abs(live_k201_speed_pct - 75.0) <= 1e-9
            and abs(live_circ_frac - 0.75) <= 1e-9
            and live_hcu_t125["binding_constraint"] == "compressor_circulation_cap"
            and live_hcu_30001["feasible"] is False
            and live_hcu_h2cont["binding_constraint"] == "shared_h2_cap"
            and lp_t125["feasibility_status"] == "FEASIBLE"
            and lp_30001["feasibility_status"] == "INFEASIBLE"
            and lp_h2cont["feasibility_status"] == "FEASIBLE"
            and bool(backcast["po12b_nonzero_calibration_proven"])
            and pg_action_receipt_status == "EXECUTED"
            and pg_scn_a_first == "APPLIED"
            and pg_scn_a_dup == "IDEMPOTENT_DUPLICATE"
            and pg_scn_b_first == "APPLIED"
            and pg_scn_b_dup == "IDEMPOTENT_DUPLICATE"
            and pg_scn_b_conflict == "CONFLICT_QUARANTINED"
            and pg_staging_count == 2
            and pg_quarantine_count == 1
            and abs(float(mysql_mov_row[2]) - 500.0) <= 1e-9
            and mysql_outbox_status == "PUBLISHED"
            and abs(live_s2_credited_bbl - 500.0) <= 1e-9
            and abs(live_tk101h_bbl - 500.0) <= 1e-6
            and abs(float(live_tk_step.mass_residual_kg)) <= 1e-9
            and s2_d1_1000["publication_id"] == "S2-P1"
            and s2_d1_1000["release_id"] == "S2-L1"
            and (s2_d1_1000_assay.get("payload") or {}).get("lot_status") == "QUALITY_HOLD"
            and (s2_d1_1000_rel.get("payload") or {}).get("inventory_days_of_cover") == 0.0
            and s2_restated_1315["publication_id"] == "S2-P2"
            and s2_restated_1315["release_id"] == "S2-L2"
            and (s2_restated_1315_assay.get("payload") or {}).get("lot_status") == "RELEASE"
            and abs(
                float((s2_restated_1315_rel.get("payload") or {}).get("inventory_days_of_cover", -1.0))
                - round(live_tk101h_bbl / 180000.0, 8)
            )
            <= 1e-12
            and s2_l1_gate["disposition"] == "QUALITY_HOLD"
            and live_l1_cover_days == 0.0
            and s2_l2_gate["disposition"] == "RELEASE"
            and abs(live_l2_cover_days - live_tk101h_bbl / 180000.0) <= 1e-12
            and s2_unauth["status"] == "UNRESOLVED"
            and s2_unauth["payload"] is None
            and neo_wasm_exact
            and otel_ok
            and duckdb_ro_verified
            and storage_opts.get("aws_conditional_put") == "etag"
        )

        report: dict[str, Any] = {
            "schema_version": "1.0.0",
            "execution_mode": "LIVE_DOCKER_COMPOSE_END_TO_END_SCENARIOS_AND_PERSISTENT_R2_WP5_DELTA",
            "governing_adrs": ["ADR-0062", "ADR-0064", "ADR-0066", "ADR-0067", "ADR-0086"],
            "provenance_class": "DERIVED",
            "executed_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "git_commit": git_sha,
            "git_tracked_dirty": git_dirty,
            "elapsed_seconds": round(elapsed, 3),
            "runtime_versions": runtime_versions,
            "dev_r5_06_adverse_and_shift_suite": dev_r5_06,
            "live_scenario_a_end_to_end": {
                "mosquitto_to_pg_k201_speed_pct": live_k201_speed_pct,
                "pg_historian_visible_at_0815_count": pg_ot_0815_count,
                "pg_historian_visible_at_0816_count": len(pg_ot_0816_rows),
                "pg_staged_circ_fraction": live_circ_frac,
                "t125_binding_constraint": live_hcu_t125["binding_constraint"],
                "t125_max_feed_bbl_per_day": float(live_hcu_t125["max_feed_bbl_per_day"]),
                "t125_30001_feasible": bool(live_hcu_30001["feasible"]),
                "h2cont_binding_constraint": live_hcu_h2cont["binding_constraint"],
                "h2cont_max_feed_bbl_per_day": float(live_hcu_h2cont["max_feed_bbl_per_day"]),
                "lp_t125_status": lp_t125["feasibility_status"],
                "lp_30001_status": lp_30001["feasibility_status"],
                "lp_h2cont_status": lp_h2cont["feasibility_status"],
                "po12b_proven": bool(backcast["po12b_nonzero_calibration_proven"]),
                "pg_action_receipt_status": pg_action_receipt_status,
                "replay_denied_reason": live_replay_denied.get("reason"),
            },
            "live_scenario_b_end_to_end": {
                "mysql_movement_id": str(mysql_mov_row[0]),
                "mysql_readback_receipt_bbl": float(mysql_mov_row[2]),
                "mysql_outbox_final_status": mysql_outbox_status,
                "pg_staged_credited_bbl": live_s2_credited_bbl,
                "eq02_tank_tk101h_bbl": live_tk101h_bbl,
                "eq02_mass_balance_residual_kg": float(live_tk_step.mass_residual_kg),
                "s2_d1_1000_pub_id": s2_d1_1000["publication_id"],
                "s2_d1_1000_release_id": s2_d1_1000["release_id"],
                "s2_restated_1315_pub_id": s2_restated_1315["publication_id"],
                "s2_restated_1315_release_id": s2_restated_1315["release_id"],
                "s2_unauthorized_status": s2_unauth["status"],
            },
            "live_stores": {
                "postgres_17": {
                    "argon2id_roles_verified": [planner_ctx["roles"][0], sup_ctx["roles"][0], auditor_ctx["roles"][0]],
                    "agent_forged_role_denied": agent_forged_denied,
                    "scenario_a_first": pg_scn_a_first,
                    "scenario_a_duplicate": pg_scn_a_dup,
                    "scenario_b_first": pg_scn_b_first,
                    "scenario_b_duplicate": pg_scn_b_dup,
                    "scenario_b_tampered_conflict": pg_scn_b_conflict,
                    "silver_staging_row_count": pg_staging_count,
                    "quarantine_row_count": pg_quarantine_count,
                    "historian_ot_0815_count": pg_ot_0815_count,
                    "historian_ot_0816_count": len(pg_ot_0816_rows),
                    "workflow_action_receipt_readback_status": pg_action_receipt_status,
                },
                "mysql_8_4": {
                    "movement_id": str(mysql_mov_row[0]),
                    "tank_id": str(mysql_mov_row[1]),
                    "readback_receipt_bbl": float(mysql_mov_row[2]),
                    "outbox_final_status": mysql_outbox_status,
                },
                "nats_jetstream": nats_res,
                "mosquitto_sparkplug_b": mosq_res,
                "neo4j_and_relate_wasm": {
                    "neo4j_planner_ids": [r["id"] for r in neo_planner],
                    "neo4j_vp_ids": [r["id"] for r in neo_vp],
                    "neo4j_guest_ids": [r["id"] for r in neo_guest],
                    "relate_wasm_node_parity_status": "EXECUTED_MATCH" if neo_wasm_exact else "MISMATCH",
                    "parity_exact": neo_wasm_exact,
                },
                "otel_collector": {
                    "otel_health": otel_health.get("status") if isinstance(otel_health, dict) else None,
                    "otel_http_status": otel_status,
                    "restricted_payload_redacted": redacted_attrs["restricted_payload"] == "[REDACTED]",
                    "api_key_redacted": redacted_attrs["api_key"] == "[REDACTED]",
                    "offline_agent_proposal_target": str(rec_act["target_unit"]),
                },
            },
            "persistent_wp5_r2_delta": {
                "r2_standard_bucket": r2_bucket,
                "r2_subpath": PERSISTENT_WP5_DELTA_SUBPATH,
                "r2_delta_uri": r2_delta_uri,
                "publish_status": delta_publish_status,
                "aws_conditional_put": str(storage_opts.get("aws_conditional_put", "")),
                "txn_app_id": PERSISTENT_WP5_TXN_APP_ID,
                "txn_version": PERSISTENT_WP5_TXN_VERSION,
                "pinned_delta_version": pinned_delta_version,
                "input_row_count": raw_count,
                "recomputed_kpi_row_count": len(recomputed_kpis),
                "measure_classes_covered": sorted({r["measure_class"] for r in recomputed_kpis}),
                "threshold_statuses_covered": sorted({r["threshold_status"] for r in recomputed_kpis}),
                "recomputed_kpis_sha256": _canonical_sha256(recomputed_kpis),
                "release_manifest_id": release_manifest["release_id"],
                "release_manifest_sha256": release_manifest["manifest_sha256"],
                "duckdb_readonly_verified": duckdb_ro_verified,
            },
            "status": "PASSED" if all_passed else "FAILED",
        }
        report["evidence_sha256"] = _canonical_sha256(report)
        return report
    finally:
        for cleanup_fn in (
            lambda: _run_compose(
                cdir,
                [
                    "exec",
                    "-T",
                    "postgres",
                    "psql",
                    "-U",
                    pg_user,
                    "-d",
                    pg_db,
                    "-c",
                    (
                        "DROP TABLE IF EXISTS silver_staging.live_r5_inbox_receipts, "
                        "silver_staging.live_r5_staging_events, silver_staging.live_r5_quarantine, "
                        "historian.live_r5_ot_samples, workflow_state.live_r5_action_receipts;"
                    ),
                ],
                env=compose_env,
                project_name=project_name,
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
                    mysql_user,
                    mysql_db,
                    "-e",
                    "DROP TABLE IF EXISTS live_r5_movements, live_r5_outbox_entries;",
                ],
                env=compose_env,
                project_name=project_name,
            ),
            lambda: _neo4j_tx_commit(
                neo4j_url,
                neo4j_auth_hdr,
                [{"statement": "MATCH (n {branch_id: $b}) DETACH DELETE n", "parameters": {"b": live_branch}}],
            ),
        ):
            try:
                cleanup_fn()
            except Exception:
                pass


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run PPC live-stack Scenario A & B + DEV-R5-06 + persistent WP-5 Delta.")
    parser.add_argument("--mode", choices=("dev-r5-06", "live-compose"), default="dev-r5-06")
    parser.add_argument("--project-name", default=None)
    parser.add_argument("--postgres-port", type=int, default=int(os.environ.get("PPC_POSTGRES_PORT", "5432")))
    parser.add_argument("--mysql-port", type=int, default=int(os.environ.get("PPC_MYSQL_PORT", "3306")))
    parser.add_argument("--neo4j-http-port", type=int, default=int(os.environ.get("PPC_NEO4J_HTTP_PORT", "7474")))
    parser.add_argument("--nats-port", type=int, default=int(os.environ.get("PPC_NATS_PORT", "4222")))
    parser.add_argument("--nats-monitor-port", type=int, default=int(os.environ.get("PPC_NATS_MONITOR_PORT", "8222")))
    parser.add_argument("--otel-http-port", type=int, default=int(os.environ.get("PPC_OTEL_HTTP_PORT", "4318")))
    parser.add_argument("--otel-health-port", type=int, default=int(os.environ.get("PPC_OTEL_HEALTH_PORT", "13133")))
    parser.add_argument("--r2-standard-env", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)

    try:
        if args.mode == "dev-r5-06":
            result = run_dev_r5_06_adverse_and_shift_suite()
        else:
            if args.r2_standard_env is None:
                raise ValueError("--r2-standard-env is required in live-compose mode")
            result = run_live_slice1_r5_execution(
                project_name=args.project_name,
                postgres_port=args.postgres_port,
                mysql_port=args.mysql_port,
                neo4j_http_port=args.neo4j_http_port,
                nats_port=args.nats_port,
                nats_monitor_port=args.nats_monitor_port,
                otel_http_port=args.otel_http_port,
                otel_health_port=args.otel_health_port,
                r2_standard_env_path=args.r2_standard_env,
            )
    except Exception as exc:
        result = {
            "execution_mode": args.mode,
            "status": "FAILED",
            "error": _sanitize_sync_error(f"{type(exc).__name__}: {exc}"),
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
