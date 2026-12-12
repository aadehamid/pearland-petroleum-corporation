#!/usr/bin/env python3
"""Phase 2 WP-8B Two-Bucket R2 Certification, Pinned-Commit Sister-Repo Smoke Checks, and Live-Stack R5 RunEvidence.

Governing authorities:
- `ADR-0042` (provisional commit-pinned upstream adapters; `QUALIFIED_PROVISIONAL` ceiling)
- `ADR-0045` (Delta Lake on Cloudflare R2 with `aws_conditional_put="etag"`, read-only DuckDB)
- `ADR-0053`, `ADR-0057` (`WorldExportBundle` v1 `observable/` vs `hidden_truth/` two-bucket separation)
- `ADR-0062` (`PO-12a` restated benchmark; local Docker Compose hosting)
- `ADR-0064` (`R5` stand-in review by Claude Fable 5.2; `R4` sign-off kept with Hamid Adesokan; `WP-7` held)
- `ADR-0065`, `ADR-0066`, `ADR-0067` (Phase 2 volume WAL/binlog/Litestream R2 drill, live-stack Scenario A & B
  with `DEV-R5-06`, persistent `WP-5` R2 Delta v3, Dagster + primary UC Volume `WP-8A` closure, and two-bucket
  `WP-8B` certification)
- `PPC-VERIFY-001` (`RunEvidence` required fields and provenance discipline)

The local CLI builds decision drafts or checks recorded Phase 2 artifacts offline. It cannot upload.
Contract checks use only observable files and read the sister repositories at their pinned commits.
Archived checks use the historical pins. The original upload path is separate from draft assembly.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from uuid import NAMESPACE_URL, uuid5

import duckdb
import jsonschema
import numpy as np
import yaml

from lakehouse.delta.scenario_a_decision import DEFAULT_EVIDENCE, DecisionEvidence
from evaluations.scenario_a_audit import (
    ARCHIVE_BUNDLE, archived_manifest_matches, archived_smoke_dossier_id, verify_replay_inputs,
)
from evaluations.scenario_a_dossier import (
    DECISION_NAME, DRAFT_CREATED, PHASE2_DRAFT, build_decision_dossier,
    issued_decision_bytes, select_scenario_a_decision, write_local_draft,
)
from evaluations.scenario_a_slice import run_scenario_a_walkthrough
from evaluations.scenario_b_slice import run_scenario_b_walkthrough
from evaluations.world_export_bundle_v1 import (
    assemble_world_export_bundle_v1,
    audit_observable_for_hidden_leaks,
)
from evaluations.wp8b_and_r5_qualification import (
    BUNDLE_SCHEMA_PATH,
    CFG0_PATH,
    DESIGN_BASIS_PATH,
    EPM_BINDINGS_PATH,
    ORACLE_PATH,
    OT_TAGS_PATH,
    QUINT_DIR,
    REPO_ROOT,
    THRESHOLDS_PATH,
    WP4B_EVIDENCE_PATH,
    _adapter_pins_for_bundle,
    _artifact_ref,
    _canonical_json_bytes,
    _canonical_sha256,
    _evaluate_scenario_a_gate,
    _evaluate_scenario_b_gate,
    _file_sha256,
    _git_head_state,
    _verify_committed_evidence_sha256,
    load_upstream_adapter_manifests,
    project_cfg0_to_edi_canonical_world,
)
from generators.world_kernel import run_eng_v07_mode_benchmark
from lakehouse.delta.databricks_sync import (
    PERSISTENT_WP5_DELTA_SUBPATH,
    _rows_from_cursor,
    _sanitize_sync_error,
    build_kpi_recompute_sql,
    compute_kpis_local_duckdb,
)

LIVE_R5_EXECUTION_PATH = REPO_ROOT / "fixtures" / "golden" / "live_slice1_r5_execution_evidence.json"
WP8A_PERSISTENT_EVIDENCE_PATH = (
    REPO_ROOT / "fixtures" / "golden" / "wp8a_persistent_wp5_dagster_parity_evidence.json"
)
PHASE2_BUNDLE_MANIFEST_PATH = (
    REPO_ROOT / "fixtures" / "golden" / "wp8b_phase2_world_export_bundle_v1_manifest.json"
)
PHASE2_SMOKE_EVIDENCE_PATH = (
    REPO_ROOT / "fixtures" / "golden" / "wp8b_phase2_sister_repo_smoke_evidence.json"
)
PHASE2_R2_UPLOAD_EVIDENCE_PATH = (
    REPO_ROOT / "fixtures" / "golden" / "wp8b_phase2_r2_two_bucket_upload_evidence.json"
)
PHASE2_R5_EVIDENCE_PATH = (
    REPO_ROOT / "fixtures" / "golden" / "r5_phase2_live_stack_run_evidence.json"
)

PHASE2_BUNDLE_ID = ARCHIVE_BUNDLE
PHASE2_WORLD_VERSION = "world-v1.0.0"
PHASE2_BRANCH_ID = "scn-a-baseline"
PHASE2_RUN_ID = "RUN-R5-SLICE1-PHASE2-20261129-001"
PHASE2_CREATED_AT_UTC = "2026-11-29T01:45:00Z"
PHASE2_QUALIFICATION_ENVELOPE = "LIVE_LOCAL_DOCKER_COMPOSE_END_TO_END_AND_CLOUDFLARE_R2_PERSISTENT"
PHASE2_PINNED_DELTA_VERSION = 3

_ICE_TAG_RE = re.compile(r"^REFA\.[A-Z0-9_]+\.[A-Z0-9_]+\.[A-Z0-9_.]+$")


def _git_show_at_commit(repo_dir: Path, commit: str, rel_path: str) -> bytes:
    """Read an upstream file strictly at `commit` via read-only `git --no-optional-locks show`."""
    proc = subprocess.run(
        ["git", "--no-optional-locks", "show", f"{commit}:{rel_path}"],
        cwd=repo_dir,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise FileNotFoundError(
            f"Artifact {rel_path!r} not found at pinned commit {commit[:12]} in {repo_dir.name}"
        )
    return proc.stdout


def _fetch_persistent_wp5_delta_snapshot_from_r2(
    *,
    r2_standard_env_path: str | Path,
    r2_subpath: str = PERSISTENT_WP5_DELTA_SUBPATH,
    pinned_version: int = PHASE2_PINNED_DELTA_VERSION,
) -> tuple[dict[str, bytes], list[dict[str, Any]]]:
    """Fetch exact Delta commit logs (0..pinned_version) and active Parquet file(s) from live R2."""
    from deltalake import DeltaTable

    from lakehouse.delta.wp0_probes import load_env_file, make_s3_client, r2_storage_options

    std_env = load_env_file(r2_standard_env_path)
    bucket = std_env["R2_BUCKET"]
    s3 = make_s3_client(std_env)
    storage_opts = r2_storage_options(std_env)
    clean_subpath = r2_subpath.strip("/")
    uri = f"s3://{bucket}/{clean_subpath}"

    dt_latest = DeltaTable(uri, storage_options=storage_opts)
    if int(dt_latest.version()) != int(pinned_version):
        raise RuntimeError(
            f"Persistent WP-5 R2 Delta version mismatch: expected {pinned_version}, got {dt_latest.version()}"
        )
    dt_pinned = DeltaTable(uri, version=int(pinned_version), storage_options=storage_opts)
    pinned_tbl = dt_pinned.to_pyarrow_table()

    # Recompute KPIs in local DuckDB over the pinned Arrow table to verify digest consistency
    con = duckdb.connect(":memory:")
    try:
        con.register("wp5_pinned", pinned_tbl)
        recomputed_kpis = _rows_from_cursor(con.execute(build_kpi_recompute_sql("wp5_pinned")))
    finally:
        con.close()

    rel_files: dict[str, bytes] = {}
    for ver in range(int(pinned_version) + 1):
        log_rel = f"_delta_log/{ver:020d}.json"
        r2_key = f"{clean_subpath}/{log_rel}"
        rel_files[log_rel] = s3.get_object(Bucket=bucket, Key=r2_key)["Body"].read()

    prefix_marker = f"s3://{bucket}/{clean_subpath}/"
    for file_uri in sorted(dt_pinned.file_uris()):
        if not file_uri.startswith(prefix_marker):
            raise RuntimeError(f"Unexpected Delta data file URI outside {clean_subpath}")
        rel_name = file_uri[len(prefix_marker) :]
        r2_key = f"{clean_subpath}/{rel_name}"
        rel_files[rel_name] = s3.get_object(Bucket=bucket, Key=r2_key)["Body"].read()

    return rel_files, recomputed_kpis


def _build_offline_delta_snapshot_for_tests(
    scn_a: Mapping[str, Any],
    scn_b: Mapping[str, Any],
) -> tuple[dict[str, bytes], list[dict[str, Any]]]:
    """Build a deterministic real local Delta Lake snapshot (Parquet + _delta_log) for offline tests."""
    import pyarrow as pa
    from deltalake import write_deltalake

    from evaluations.live_slice1_runner import build_wp5_persistent_kpi_rows

    rows = build_wp5_persistent_kpi_rows(
        t125_max_feed_bbl_per_day=float(scn_a["world_kernel"]["t125_max_feed_bbl_per_day"]),
        h2cont_max_feed_bbl_per_day=float(scn_a["world_kernel"]["h2cont_max_feed_bbl_per_day"]),
        tk101h_bbl=float(scn_b["tank_tk101h_bbl"]),
    )
    schema = pa.schema(
        [
            ("release_id", pa.string()),
            ("branch_id", pa.string()),
            ("kpi_name", pa.string()),
            ("measure_class", pa.string()),
            ("effective_at_utc", pa.string()),
            ("unit", pa.string()),
            ("calc_mode", pa.string()),
            ("numerator_val", pa.float64()),
            ("denominator_val", pa.float64()),
            ("threshold_direction", pa.string()),
            ("green_limit", pa.float64()),
            ("amber_limit", pa.float64()),
            ("provenance_class", pa.string()),
        ]
    )
    tbl = pa.Table.from_pylist(rows, schema=schema)
    recomputed = compute_kpis_local_duckdb(rows)
    with tempfile.TemporaryDirectory(prefix="ppc-wp8b-delta-") as tmpdir:
        table_dir = Path(tmpdir) / "slice1_gold_kpi_facts"
        write_deltalake(str(table_dir), tbl, mode="overwrite")
        rel_files: dict[str, bytes] = {}
        for p in sorted(table_dir.rglob("*")):
            if p.is_file():
                rel = p.relative_to(table_dir).as_posix()
                rel_files[rel] = p.read_bytes()
    return _stable_draft_delta(rel_files), recomputed


def _stable_draft_delta(files: Mapping[str, bytes]) -> dict[str, bytes]:
    """Give only the temporary, one-file offline fixture repeatable Delta metadata.

    A fresh writer supplies a random table and transaction ID, timestamps and a random
    file name. The local draft uses its own timestamp and the actual Parquet digest.
    Neither a supplied snapshot nor an existing table passes through this function.
    """
    log = "_delta_log/00000000000000000000.json"
    actions = [json.loads(line) for line in files[log].splitlines()]
    metadata, = (row["metaData"] for row in actions if "metaData" in row)
    commit, = (row["commitInfo"] for row in actions if "commitInfo" in row)
    add, = (row["add"] for row in actions if "add" in row)
    if set(files) != {log, add["path"]} or len(actions) != 4 or not any("protocol" in row for row in actions):
        raise ValueError("Unexpected local Delta layout")
    payload = files[add["path"]]
    identity = hashlib.sha256(payload).hexdigest()
    timestamp = int(datetime.fromisoformat(DRAFT_CREATED.replace("Z", "+00:00")).timestamp() * 1000)
    metadata.update(id=str(uuid5(NAMESPACE_URL, PHASE2_DRAFT + identity)), createdTime=timestamp)
    commit.clear()
    commit.update(timestamp=timestamp, operation="WRITE", userMetadata=PHASE2_DRAFT)
    add.update(path=f"part-{identity}.snappy.parquet", modificationTime=timestamp)
    add["stats"] = json.dumps(json.loads(add["stats"]), sort_keys=True, separators=(",", ":"))
    encoded = "".join(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n" for row in actions)
    return {log: encoded.encode(), add["path"]: payload}


def _build_split_scenario_b_dossiers(scn_b: Mapping[str, Any]) -> tuple[bytes, bytes]:
    """Split Scenario B ECE evidence into strict 10:00 (S2-D1) and 13:15 (restated S2-L2) cutoff dossiers.

    The 10:00 dossier MUST contain zero references to S2-P2, S2-L2, 13:05, 13:12, or 13:15.
    """
    manifests = scn_b["release_manifests"]
    dossier_1000 = {
        "schema_version": "1.0.0",
        "dossier_id": "DOSSIER-SCN-B-S2-D1-1000-PLANNER",
        "scenario_id": scn_b["scenario_id"],
        "branch_id": "scn-b-s2",
        "reader_role": "Planner",
        "reader_cutoff_utc": "2026-06-15T10:00:00Z",
        "provenance_class": "DERIVED",
        "release_manifest_s2_l1_sha256": manifests["S2-L1_sha256"],
        "pre_receipt_0925": scn_b["pre_receipt_0925"],
        "pre_release_delivery_0947": scn_b["pre_release_delivery_0947"],
        "decision_s2_d1_1000": scn_b["decision_s2_d1_1000"],
        "decision_s2_d1_replay": scn_b["decision_s2_d1_replay"],
        "unauthorized_view": scn_b["unauthorized_view"],
    }
    dossier_1000_bytes = _canonical_json_bytes(dossier_1000)
    text_1000 = dossier_1000_bytes.decode("utf-8")
    for forbidden_future in ("S2-P2", "S2-L2", "13:05", "13:12", "13:15"):
        if forbidden_future in text_1000:
            raise RuntimeError(
                f"Temporal cutoff leak: future token {forbidden_future!r} appeared in 10:00 Scenario B dossier"
            )

    dossier_1315 = {
        "schema_version": "1.0.0",
        "dossier_id": "DOSSIER-SCN-B-S2-L2-1315-RESTATED-PLANNER",
        "scenario_id": scn_b["scenario_id"],
        "branch_id": "scn-b-s2",
        "reader_role": "Planner",
        "reader_cutoff_utc": "2026-06-15T13:15:00Z",
        "provenance_class": "DERIVED",
        "release_manifest_s2_l1_sha256": manifests["S2-L1_sha256"],
        "release_manifest_s2_l2_sha256": manifests["S2-L2_sha256"],
        "pre_release_1312": scn_b["pre_release_1312"],
        "restated_1315": scn_b["restated_1315"],
        "replay_exact_match": scn_b["replay_exact_match"],
        "unauthorized_view": scn_b["unauthorized_view"],
    }
    return dossier_1000_bytes, _canonical_json_bytes(dossier_1315)


def _build_full_hidden_truth_payloads(
    *,
    bundle_id: str,
    world_version: str,
    branch_id: str,
    decision_payload: bytes,
    scn_b: Mapping[str, Any],
    recomputed_kpis: Sequence[Mapping[str, Any]],
) -> tuple[bytes, bytes]:
    """Construct full canonical world snapshot and evaluation scoring keys for `pearland-petroleum-hidden` ONLY."""
    design_basis = yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))
    cfg0 = json.loads(CFG0_PATH.read_text(encoding="utf-8"))
    oracle = json.loads(ORACLE_PATH.read_text(encoding="utf-8"))
    thresholds = yaml.safe_load(THRESHOLDS_PATH.read_text(encoding="utf-8"))
    po12a = run_eng_v07_mode_benchmark(design_basis)

    canonical_world_snapshot = {
        "schema_version": "1.0.0",
        "artifact_role": "CANONICAL_WORLD_SNAPSHOT",
        "partition": "hidden_truth",
        "bundle_id": bundle_id,
        "world_version": world_version,
        "branch_id": branch_id,
        "provenance_class": "SYNTHETIC",
        "refinery_a_design_basis": design_basis,
        "cfg0_dexpi_topology": cfg0,
        "policy_thresholds": thresholds,
        "po12a_physics_benchmark": po12a,
        "scenario_a_decision": {
            "scenario_id": "SCN-A-T125",
            "decision_sha256": hashlib.sha256(decision_payload).hexdigest(),
        },
        "scenario_b_canonical_state": {
            "scenario_id": scn_b["scenario_id"],
            "tank_tk101h_bbl": scn_b["tank_tk101h_bbl"],
            "tank_mass_residual_kg": scn_b["tank_mass_residual_kg"],
            "m1_outcomes": scn_b["m1_outcomes"],
            "release_manifests": scn_b["release_manifests"],
            "evidence_sha256": scn_b["evidence_sha256"],
        },
    }

    evaluation_scoring_keys = {
        "schema_version": "1.0.0",
        "artifact_role": "EVALUATION_SCORING_KEYS",
        "partition": "hidden_truth",
        "bundle_id": bundle_id,
        "world_version": world_version,
        "provenance_class": "SYNTHETIC",
        "scn_a_t125_oracle": oracle,
        "scenario_a_decision_sha256": hashlib.sha256(decision_payload).hexdigest(),
        "scenario_a_expected_gates": {
            "t125_binding_constraint": "compressor_circulation_cap",
            "t125_30001_feasible": False,
            "h2cont_binding_constraint": "shared_h2_cap",
            "ot_visible_at_0815_count": 0,
            "ot_visible_at_0816_count": 1,
            "reader_0815_status": "UNRESOLVED",
            "reader_0816_status": "RESOLVED",
            "guest_node_count": 0,
        },
        "scenario_b_expected_gates": {
            "tank_tk101h_bbl": 500.0,
            "tank_mass_residual_kg_max": 1e-9,
            "pre_receipt_0925_status": "UNRESOLVED",
            "decision_s2_d1_1000_pub_id": "S2-P1",
            "decision_s2_d1_1000_release_id": "S2-L1",
            "restated_1315_pub_id": "S2-P2",
            "restated_1315_release_id": "S2-L2",
            "unauthorized_status": "UNRESOLVED",
            "replay_exact_match": True,
        },
        "wp5_gold_kpi_reference_rows": list(recomputed_kpis),
        "wp5_gold_kpi_reference_sha256": _canonical_sha256(list(recomputed_kpis)),
    }
    return _canonical_json_bytes(canonical_world_snapshot), _canonical_json_bytes(evaluation_scoring_keys)


def assemble_phase2_world_export_bundle(
    *,
    bundle_id: str = PHASE2_DRAFT,
    world_version: str = PHASE2_WORLD_VERSION,
    branch_id: str = PHASE2_BRANCH_ID,
    root_seed: int = 42,
    created_at_utc: str = DRAFT_CREATED,
    decision_evidence: DecisionEvidence | None = DEFAULT_EVIDENCE,
    r2_standard_env_path: str | Path | None = None,
    delta_snapshot_files: Mapping[str, bytes] | None = None,
    recomputed_kpis: Sequence[Mapping[str, Any]] | None = None,
    scenario_a_evidence: Mapping[str, Any] | None = None,
    scenario_b_evidence: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, bytes], dict[str, bytes], dict[str, Any], dict[str, Any]]:
    """Assemble and leak-audit Phase 2 WP-8B WorldExportBundle v1.

    Returns `(bundle_manifest, observable_payloads, hidden_payloads, scenario_a_evidence, scenario_b_evidence)`.
    `observable_payloads` holds ONLY observable/ files (real Delta Lake Parquet + _delta_log, cutoff-split
    Scenario B dossiers, ICE/EDI/EPM artifacts). Restricted draft payloads stay in memory.
    The Scenario A snapshot binds only the issued decision. The separate scoring file
    includes the pinned oracle and independent test expectations. No upload is authorized.
    """
    if bundle_id != PHASE2_DRAFT or branch_id != PHASE2_BRANCH_ID:
        raise ValueError("A fresh Scenario A draft requires the decision ID and baseline branch")
    scn_a = dict(scenario_a_evidence) if scenario_a_evidence is not None else run_scenario_a_walkthrough()
    scn_b = dict(scenario_b_evidence) if scenario_b_evidence is not None else run_scenario_b_walkthrough()

    if delta_snapshot_files is not None:
        delta_files = dict(delta_snapshot_files)
        kpis = list(recomputed_kpis) if recomputed_kpis is not None else compute_kpis_local_duckdb()
    elif r2_standard_env_path is not None:
        delta_files, kpis = _fetch_persistent_wp5_delta_snapshot_from_r2(
            r2_standard_env_path=r2_standard_env_path,
            r2_subpath=PERSISTENT_WP5_DELTA_SUBPATH,
            pinned_version=PHASE2_PINNED_DELTA_VERSION,
        )
    else:
        delta_files, kpis = _build_offline_delta_snapshot_for_tests(scn_a, scn_b)

    adapters = load_upstream_adapter_manifests()
    pins = _adapter_pins_for_bundle(adapters)
    obs_prefix = f"exports/world_bundle/observable/{bundle_id}"
    hid_prefix = f"evaluation/hidden/world_bundle/{bundle_id}"

    # 1. Observable real Delta Lake table files (Parquet data file(s) + _delta_log commit JSONs)
    observable_payloads: dict[str, bytes] = {}
    delta_refs: list[dict[str, Any]] = []
    for rel_name in sorted(delta_files.keys()):
        full_key = f"{obs_prefix}/delta/slice1_gold_kpi_facts/{rel_name}"
        payload = delta_files[rel_name]
        observable_payloads[full_key] = payload
        delta_refs.append(_artifact_ref(f"delta_slice1_gold_kpi_facts/{rel_name}", full_key, payload))

    # 2. Observable ICE OT L0 schedule & event summary
    ot_tags_bytes = OT_TAGS_PATH.read_bytes()
    ice_l0_payload = _canonical_json_bytes(
        {
            "schema_version": "1.0.0",
            "provenance_class": "SYNTHETIC",
            "site_id": "SITE-REF-A",
            "cadence_seconds": {"machine": 1, "process": 180},
            "scenario_a_ot_summary": scn_a["ot_and_integration"],
            "sample_observation": {
                "tag_name": scn_a["ot_and_integration"]["ot_tag_id"],
                "value": 75.0,
                "unit": "%",
                "quality": "Good",
                "effective_at_utc": "2026-06-15T08:10:00Z",
                "recorded_at_utc": "2026-06-15T08:10:05Z",
                "published_at_utc": "2026-06-15T08:15:30Z",
            },
        }
    )

    # 3. Observable EDI structured DEXPI topology (CFG-0)
    cfg0_bytes = CFG0_PATH.read_bytes()

    # 4. Observable EPM KPI bindings and persistent Slice 1 KPI fixtures
    epm_bindings_bytes = EPM_BINDINGS_PATH.read_bytes()
    epm_kpi_fixture_payload = _canonical_json_bytes(
        {
            "schema_version": "1.0.0",
            "provenance_class": "DERIVED",
            "epm_adapter_id": "ppc-adapter-epm",
            "source_delta_table": f"s3://pearland-petroleum-corp/{PERSISTENT_WP5_DELTA_SUBPATH}",
            "source_delta_version": PHASE2_PINNED_DELTA_VERSION,
            "measure_classes": sorted({str(r["measure_class"]) for r in kpis}),
            "kpis": kpis,
        }
    )

    # 5. Observable ECE role-scoped dossiers with Scenario B strictly split by cutoff (10:00 vs 13:15)
    ece_scn_a_payload = build_decision_dossier(scn_a, decision_evidence)
    ece_scn_b_1000_payload, ece_scn_b_1315_payload = _build_split_scenario_b_dossiers(scn_b)

    observable_payloads.update(
        {
            f"{obs_prefix}/refinery_a_ot_tags.yaml": ot_tags_bytes,
            f"{obs_prefix}/ice_ot_l0_events.json": ice_l0_payload,
            f"{obs_prefix}/cfg0_dexpi_topology.json": cfg0_bytes,
            f"{obs_prefix}/epm_kpi_bindings.yaml": epm_bindings_bytes,
            f"{obs_prefix}/epm_slice1_kpi_fixtures.json": epm_kpi_fixture_payload,
            f"{obs_prefix}/{DECISION_NAME}.json": ece_scn_a_payload,
            f"{obs_prefix}/ece_scenario_b_dossier_1000_s2_d1.json": ece_scn_b_1000_payload,
            f"{obs_prefix}/ece_scenario_b_dossier_1315_restated.json": ece_scn_b_1315_payload,
        }
    )

    observable_artifacts = {
        "delta_tables": delta_refs,
        "ice_ot_l0": [
            _artifact_ref("refinery_a_ot_tags", f"{obs_prefix}/refinery_a_ot_tags.yaml", ot_tags_bytes),
            _artifact_ref("ice_ot_l0_events", f"{obs_prefix}/ice_ot_l0_events.json", ice_l0_payload),
        ],
        "edi_topology": [
            _artifact_ref("cfg0_dexpi_topology", f"{obs_prefix}/cfg0_dexpi_topology.json", cfg0_bytes),
        ],
        "epm_kpi_fixtures": [
            _artifact_ref("epm_kpi_bindings", f"{obs_prefix}/epm_kpi_bindings.yaml", epm_bindings_bytes),
            _artifact_ref(
                "epm_slice1_kpi_fixtures",
                f"{obs_prefix}/epm_slice1_kpi_fixtures.json",
                epm_kpi_fixture_payload,
            ),
        ],
        "ece_evidence_dossiers": [
            _artifact_ref(DECISION_NAME, f"{obs_prefix}/{DECISION_NAME}.json", ece_scn_a_payload),
            _artifact_ref(
                "ece_scenario_b_dossier_1000_s2_d1",
                f"{obs_prefix}/ece_scenario_b_dossier_1000_s2_d1.json",
                ece_scn_b_1000_payload,
            ),
            _artifact_ref(
                "ece_scenario_b_dossier_1315_restated",
                f"{obs_prefix}/ece_scenario_b_dossier_1315_restated.json",
                ece_scn_b_1315_payload,
            ),
        ],
    }

    # Restricted draft payloads stay in memory. Only their sizes and hashes enter the manifest.
    snap_bytes, scoring_bytes = _build_full_hidden_truth_payloads(
        bundle_id=bundle_id,
        world_version=world_version,
        branch_id=branch_id,
        decision_payload=ece_scn_a_payload,
        scn_b=scn_b,
        recomputed_kpis=kpis,
    )
    snap_key = f"{hid_prefix}/canonical_world_snapshot.json"
    scoring_key = f"{hid_prefix}/evaluation_scoring_keys.json"
    hidden_payloads = {
        snap_key: snap_bytes,
        scoring_key: scoring_bytes,
    }
    hidden_artifacts = {
        "canonical_world_snapshots": [_artifact_ref("slice1_canonical_world_snapshot", snap_key, snap_bytes)],
        "evaluation_scoring_keys": [_artifact_ref("slice1_evaluation_scoring_keys", scoring_key, scoring_bytes)],
    }

    bundle = assemble_world_export_bundle_v1(
        bundle_id=bundle_id,
        world_version=world_version,
        branch_id=branch_id,
        root_seed=root_seed,
        adapter_pins=pins,
        observable_artifacts=observable_artifacts,
        hidden_artifacts=hidden_artifacts,
        observable_payloads_for_audit=observable_payloads,
        schema_path=BUNDLE_SCHEMA_PATH,
        created_at_utc=created_at_utc,
        prng_version=f"numpy=={np.__version__}",
    )
    bundle["qualification_verdict"] = "DRAFT"
    return bundle, observable_payloads, hidden_payloads, scn_a, scn_b


def run_pinned_sister_repo_smoke_checks(
    *,
    projects_root: Path,
    archived_replay: bool = False,
    bundle_manifest: Mapping[str, Any],
    observable_payloads: Mapping[str, bytes],
    ppc_git_state: tuple[str, bool] | None = None,
) -> dict[str, Any]:
    """Execute strictly read-only sister-repo contract smoke checks reading ONLY at `pinned_commit`."""
    bundle_id = str(bundle_manifest["bundle_id"])
    obs_prefix = f"exports/world_bundle/observable/{bundle_id}"

    if archived_replay:
        dossier_id = archived_smoke_dossier_id(bundle_manifest, observable_payloads, PHASE2_BUNDLE_ID)
        recorded, _ = _verify_committed_evidence_sha256(PHASE2_SMOKE_EVIDENCE_PATH)
        verify_replay_inputs(bundle_manifest, recorded, PHASE2_BUNDLE_ID)
        adapters = [{"upstream_short_name": name, **src} for name, src in recorded["sister_repos"].items()]
    else:
        adapters = load_upstream_adapter_manifests()
        decision = select_scenario_a_decision(bundle_manifest, observable_payloads, expected_bundle=PHASE2_DRAFT)
        dossier_id = decision["dossier_id"]
    pre_audit = audit_observable_for_hidden_leaks(observable_payloads)
    if pre_audit["leak_audit"]["status"] != "PASSED":
        raise RuntimeError("Observable payloads failed hidden-truth leak audit before sister-repo checks")

    repo_results: dict[str, Any] = {}
    for adapter in adapters:
        short = str(adapter["upstream_short_name"])
        repo_slug = str(adapter["upstream_repo_slug"])
        repo_name = repo_slug.split("/")[-1]
        pin = str(adapter["pinned_commit"])
        repo_dir = projects_root / repo_name
        if not repo_dir.is_dir():
            raise FileNotFoundError(f"Sister repository not found locally at {repo_dir}")

        artifact_bytes: dict[str, bytes] = {}
        artifact_checks: list[dict[str, Any]] = []
        for art in adapter["consumed_artifacts"]:
            upath = str(art["upstream_path"])
            raw = _git_show_at_commit(repo_dir, pin, upath)
            if archived_replay and hashlib.sha256(raw).hexdigest() != art["sha256"]:
                raise ValueError("Changed archived adapter input")
            artifact_bytes[upath] = raw
            artifact_checks.append(
                {
                    "name": art["name"],
                    "upstream_path": upath,
                    "status": art["status"],
                    "read_at_pinned_commit": True,
                    "pinned_commit": pin,
                    "size_bytes": len(raw),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                }
            )

        smoke_detail: dict[str, Any]
        if short == "EPM":
            portfolio = json.loads(
                artifact_bytes["business_architecture/business_process/data_product_portfolio.json"].decode("utf-8")
            )
            hierarchy_md = artifact_bytes["ontology/kpi_ontology_class_hierarchy.md"].decode("utf-8")
            epm_bindings = yaml.safe_load(observable_payloads[f"{obs_prefix}/epm_kpi_bindings.yaml"].decode("utf-8"))
            epm_fixtures = json.loads(observable_payloads[f"{obs_prefix}/epm_slice1_kpi_fixtures.json"].decode("utf-8"))

            kpi_entries = [b for b in epm_bindings["bindings"] if "kpi" in b]
            dp_entries = [b for b in epm_bindings["bindings"] if "data_product" in b]
            bound_kpi_names = {str(b["kpi"]) for b in kpi_entries}
            fixture_kpis = list(epm_fixtures["kpis"])
            # Every KPI-classed row in the persistent WP-5 Delta fixture MUST match a registered EPM KPI binding
            kpi_class_names = {str(r["kpi_name"]) for r in fixture_kpis if r["measure_class"] == "KPI"}
            unregistered_kpis = sorted(kpi_class_names - bound_kpi_names)
            has_all_measure_classes = (
                "KPI" in hierarchy_md
                and "Operational" in hierarchy_md
                and "Market" in hierarchy_md
                and set(epm_fixtures["measure_classes"]) == {"KPI", "MARKET_INDICATOR", "OPERATIONAL_METRIC"}
            )
            portfolio_segments = len(portfolio.get("segments", []))
            if not (
                has_all_measure_classes
                and portfolio_segments >= 1
                and len(kpi_entries) == 15
                and len(dp_entries) == 7
                and len(fixture_kpis) == 10
                and not unregistered_kpis
            ):
                raise RuntimeError(f"EPM pinned-commit contract check failed (unregistered={unregistered_kpis})")
            smoke_detail = {
                "check": "epm_pinned_portfolio_hierarchy_and_kpi_binding_alignment",
                "epm_portfolio_segments": portfolio_segments,
                "ppc_bound_kpis": len(kpi_entries),
                "ppc_bound_data_products": len(dp_entries),
                "observable_kpi_fixture_rows": len(fixture_kpis),
                "registered_fixture_kpis_verified": sorted(kpi_class_names),
                "measure_classes_present": epm_fixtures["measure_classes"],
                "status": "PASSED",
            }
        elif short == "ICE":
            datagen_py = artifact_bytes["src/scada_harmonizer/datagen/__init__.py"].decode("utf-8")
            domain_model_md = artifact_bytes["docs/LSC-002_Domain_Model.md"].decode("utf-8")
            ot_tags = yaml.safe_load(observable_payloads[f"{obs_prefix}/refinery_a_ot_tags.yaml"].decode("utf-8"))
            ice_ev = json.loads(observable_payloads[f"{obs_prefix}/ice_ot_l0_events.json"].decode("utf-8"))
            sample = ice_ev["sample_observation"]
            tags_list = list(ot_tags.get("tags", []))
            bad_tags = [str(t.get("tag_id", "")) for t in tags_list if not _ICE_TAG_RE.fullmatch(str(t.get("tag_id", "")))]
            if not (
                len(datagen_py) > 0
                and len(domain_model_md) > 0
                and len(tags_list) >= 20
                and not bad_tags
                and ice_ev["cadence_seconds"] == {"machine": 1, "process": 180}
                and sample["quality"] == "Good"
                and sample["tag_name"] == "REFA.HCU.K201.SI_4110.PV"
            ):
                raise RuntimeError(f"ICE pinned-commit contract check failed (bad_tags={bad_tags})")
            smoke_detail = {
                "check": "ice_pinned_l0_tag_naming_cadence_and_observation_shape",
                "ice_datagen_boundary_bytes": len(datagen_py),
                "observable_tag_count": len(tags_list),
                "all_tags_match_isa95_pattern": True,
                "sample_tag_id": sample["tag_name"],
                "sample_quality": sample["quality"],
                "cadence_seconds": ice_ev["cadence_seconds"],
                "status": "PASSED",
            }
        elif short == "EDI":
            edi_schema_bytes = artifact_bytes["schemas/canonical-world.schema.json"]
            edi_schema = json.loads(edi_schema_bytes.decode("utf-8"))
            cfg0 = json.loads(observable_payloads[f"{obs_prefix}/cfg0_dexpi_topology.json"].decode("utf-8"))
            projected = project_cfg0_to_edi_canonical_world(cfg0)
            jsonschema.validate(instance=projected, schema=edi_schema)
            # Negative mutation check: invalid node class MUST fail pinned EDI schema
            bad_proj = json.loads(json.dumps(projected))
            bad_proj["nodes"]["EQ001"]["class"] = "invalid_node_class_probe"
            neg_rejected = False
            try:
                jsonschema.validate(instance=bad_proj, schema=edi_schema)
            except jsonschema.ValidationError:
                neg_rejected = True
            if not neg_rejected:
                raise RuntimeError("EDI pinned schema failed to reject invalid node class mutation")
            smoke_detail = {
                "check": "edi_pinned_canonical_world_jsonschema_and_negative_mutation",
                "edi_schema_sha256": hashlib.sha256(edi_schema_bytes).hexdigest(),
                "projected_node_count": len(projected["nodes"]),
                "projected_flow_edge_count": len(projected["edges"]["FLOW"]),
                "schema_valid": True,
                "negative_mutation_rejected": True,
                "status": "PASSED",
            }
        elif short == "ECE":
            op_model = artifact_bytes["docs/architecture/epm-ece-ppc-operating-model.md"].decode("utf-8")
            sol_arch = artifact_bytes["docs/architecture/solution-architecture.md"].decode("utf-8")
            onto_base = artifact_bytes["docs/architecture/ontology-reuse-baseline.md"].decode("utf-8")
            raw_b_1000 = observable_payloads[f"{obs_prefix}/ece_scenario_b_dossier_1000_s2_d1.json"].decode("utf-8")
            raw_b_1315 = observable_payloads[f"{obs_prefix}/ece_scenario_b_dossier_1315_restated.json"].decode("utf-8")
            d_b_1000 = json.loads(raw_b_1000)
            d_b_1315 = json.loads(raw_b_1315)
            no_future_leak_in_1000 = all(
                tok not in raw_b_1000 for tok in ("S2-P2", "S2-L2", "13:05", "13:12", "13:15")
            )
            if not (
                "PPC" in op_model
                and len(sol_arch) > 0
                and len(onto_base) > 0
                and no_future_leak_in_1000
                and d_b_1000["decision_s2_d1_1000"]["publication_id"] == "S2-P1"
                and d_b_1000["decision_s2_d1_1000"]["release_id"] == "S2-L1"
                and d_b_1000["unauthorized_view"]["status"] == "UNRESOLVED"
                and d_b_1000["unauthorized_view"]["payload"] is None
                and d_b_1315["restated_1315"]["publication_id"] == "S2-P2"
                and d_b_1315["restated_1315"]["release_id"] == "S2-L2"
                and d_b_1315["replay_exact_match"] is True
                and d_b_1315["unauthorized_view"]["status"] == "UNRESOLVED"
                and d_b_1315["unauthorized_view"]["payload"] is None
            ):
                raise RuntimeError("ECE pinned-commit cutoff-split contract check failed")
            smoke_detail = {
                "check": "archived_ece_replay" if archived_replay else "ece_pinned_temporal_cutoff_split_replay_and_role_scoping",
                "scenario_a_dossier_id": dossier_id,
                "scenario_b_1000_dossier_id": d_b_1000["dossier_id"],
                "scenario_b_1315_dossier_id": d_b_1315["dossier_id"],
                "scenario_b_1000_zero_future_tokens": True,
                "scenario_b_replay_exact_match": True,
                "unauthorized_view_opaque_unresolved": True,
                "status": "PASSED",
            }
        else:
            raise ValueError(f"Unexpected adapter short name: {short}")

        repo_results[short] = {
            "upstream_repo_slug": repo_slug,
            "pinned_commit": pin,
            "read_strictly_at_pinned_commit": True,
            "maturity_status": adapter["maturity_status"],
            "readonly_mode": True,
            "observable_partition_only": True,
            "consumed_artifacts": artifact_checks,
            "smoke_check": smoke_detail,
        }

    git_sha, git_dirty = ppc_git_state if ppc_git_state is not None else _git_head_state(REPO_ROOT)
    report: dict[str, Any] = {
        "schema_version": "1.0.0",
        "work_package": "WP-8B",
        "execution_mode": "LOCAL_READONLY_PINNED_COMMIT_SISTER_REPO_CONTRACT_SMOKE",
        "provenance_class": "DERIVED",
        "executed_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ppc_git_commit": git_sha,
        "ppc_git_tracked_dirty": git_dirty,
        "bundle_id": bundle_id,
        "bundle_qualification_verdict": bundle_manifest["qualification_verdict"],
        "bundle_leak_audit_sha256": bundle_manifest["leak_audit"]["audit_sha256"],
        "observable_leak_audit_status": pre_audit["leak_audit"]["status"],
        "all_artifacts_read_at_pinned_commit": True,
        "sister_repos": repo_results,
        "all_sister_repo_smoke_checks_passed": all(
            r["smoke_check"]["status"] == "PASSED" for r in repo_results.values()
        ),
    }
    report["evidence_sha256"] = _canonical_sha256(report)
    return report


def upload_and_verify_wp8b_two_bucket_r2(
    *,
    r2_standard_env_path: str | Path,
    r2_hidden_env_path: str | Path,
    bundle_manifest: Mapping[str, Any],
    observable_payloads: Mapping[str, bytes],
    hidden_payloads: Mapping[str, bytes],
    ppc_git_state: tuple[str, bool] | None = None,
) -> dict[str, Any]:
    """Upload WP-8B observable/ and hidden_truth/ partitions to separate live R2 buckets and verify HTTP 403 isolation."""
    if (bundle_manifest.get("bundle_id") != PHASE2_BUNDLE_ID
            or bundle_manifest.get("qualification_verdict") != "QUALIFIED_PROVISIONAL"
            or any(DECISION_NAME in path for path in observable_payloads)):
        raise ValueError("Local decision drafts cannot be published")
    from botocore.exceptions import ClientError

    from lakehouse.delta.wp0_probes import load_env_file, make_s3_client

    sanitized_err: str | None = None
    try:
        std_env = load_env_file(r2_standard_env_path)
        hid_env = load_env_file(r2_hidden_env_path)
        std_bucket = std_env["R2_BUCKET"]
        hid_bucket = hid_env["R2_BUCKET"]
        if std_bucket == hid_bucket or hid_bucket != "pearland-petroleum-hidden":
            raise ValueError("Standard and hidden R2 buckets must be distinct (hidden=pearland-petroleum-hidden)")

        std_s3 = make_s3_client(std_env)
        hid_s3 = make_s3_client(hid_env)
        bundle_id = str(bundle_manifest["bundle_id"])
        obs_prefix = f"exports/world_bundle/observable/{bundle_id}"
        hid_prefix = f"evaluation/hidden/world_bundle/{bundle_id}"

        # 1. Upload and read back every observable payload to pearland-petroleum-corp
        obs_records: list[dict[str, Any]] = []
        for key in sorted(observable_payloads.keys()):
            if not key.startswith(obs_prefix + "/"):
                raise ValueError(f"Observable key outside bundle prefix: {key!r}")
            body = observable_payloads[key]
            expected_sha = hashlib.sha256(body).hexdigest()
            std_s3.put_object(Bucket=std_bucket, Key=key, Body=body)
            got = std_s3.get_object(Bucket=std_bucket, Key=key)["Body"].read()
            got_sha = hashlib.sha256(got).hexdigest()
            if got_sha != expected_sha or len(got) != len(body):
                raise RuntimeError(f"Observable R2 readback mismatch for {key}")
            obs_records.append(
                {
                    "key": key,
                    "size_bytes": len(got),
                    "sha256": got_sha,
                    "readback_verified": True,
                }
            )

        # 2. Verify exported Delta Lake table on pearland-petroleum-corp directly via read-only DuckDB delta_scan
        exported_delta_uri = f"s3://{std_bucket}/{obs_prefix}/delta/slice1_gold_kpi_facts"
        endpoint_host = std_env["R2_ENDPOINT"].removeprefix("https://").removeprefix("http://").rstrip("/")
        con = duckdb.connect(":memory:")
        try:
            con.execute("INSTALL delta; LOAD delta;")
            con.execute("INSTALL httpfs; LOAD httpfs;")
            con.execute(
                """
                CREATE SECRET r2_wp8b_ro (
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
            exported_kpis = _rows_from_cursor(
                con.execute(build_kpi_recompute_sql(f"delta_scan('{exported_delta_uri}')"))
            )
        finally:
            con.close()
        exported_kpis_sha = _canonical_sha256(exported_kpis)

        # 3. Upload and read back full hidden payloads to pearland-petroleum-hidden ONLY
        hid_records: list[dict[str, Any]] = []
        for key in sorted(hidden_payloads.keys()):
            if not key.startswith(hid_prefix + "/"):
                raise ValueError(f"Hidden key outside hidden prefix: {key!r}")
            body = hidden_payloads[key]
            expected_sha = hashlib.sha256(body).hexdigest()
            hid_s3.put_object(Bucket=hid_bucket, Key=key, Body=body)
            got = hid_s3.get_object(Bucket=hid_bucket, Key=key)["Body"].read()
            got_sha = hashlib.sha256(got).hexdigest()
            if got_sha != expected_sha or len(got) != len(body):
                raise RuntimeError(f"Hidden R2 readback mismatch for {key}")
            hid_records.append(
                {
                    "key": key,
                    "size_bytes": len(got),
                    "sha256": got_sha,
                    "readback_verified": True,
                }
            )

        # 4. Prove live HTTP 403 AccessDenied when standard token attempts to read/list hidden bundle keys
        isolation_checks: list[dict[str, Any]] = []
        for key in sorted(hidden_payloads.keys()):
            try:
                std_s3.get_object(Bucket=hid_bucket, Key=key)
                raise RuntimeError(f"SECURITY FAILURE: standard token read hidden key {key}")
            except ClientError as exc:
                code = str(exc.response.get("Error", {}).get("Code", ""))
                http_status = int(exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0))
                if http_status != 403:
                    raise RuntimeError(f"Expected HTTP 403 on hidden GetObject, got {http_status} ({code})")
                isolation_checks.append(
                    {
                        "operation": "GetObject",
                        "target_bucket": hid_bucket,
                        "target_key": key,
                        "http_status": http_status,
                        "error_code": code,
                        "access_denied_verified": True,
                    }
                )
        try:
            std_s3.list_objects_v2(Bucket=hid_bucket, Prefix=hid_prefix + "/")
            raise RuntimeError("SECURITY FAILURE: standard token listed hidden bucket prefix")
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            http_status = int(exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0))
            if http_status != 403:
                raise RuntimeError(f"Expected HTTP 403 on hidden ListObjectsV2, got {http_status} ({code})")
            isolation_checks.append(
                {
                    "operation": "ListObjectsV2",
                    "target_bucket": hid_bucket,
                    "target_key": hid_prefix + "/",
                    "http_status": http_status,
                    "error_code": code,
                    "access_denied_verified": True,
                }
            )

        git_sha, git_dirty = ppc_git_state if ppc_git_state is not None else _git_head_state(REPO_ROOT)
        report: dict[str, Any] = {
            "schema_version": "1.0.0",
            "work_package": "WP-8B",
            "execution_mode": "LIVE_TWO_BUCKET_CLOUDFLARE_R2_UPLOAD_AND_403_ISOLATION",
            "provenance_class": "DERIVED",
            "executed_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "ppc_git_commit": git_sha,
            "ppc_git_tracked_dirty": git_dirty,
            "bundle_id": bundle_id,
            "bundle_manifest_sha256": _canonical_sha256(bundle_manifest),
            "observable_upload": {
                "r2_bucket": std_bucket,
                "r2_prefix": obs_prefix,
                "uploaded_object_count": len(obs_records),
                "objects": obs_records,
                "exported_delta_table_uri": exported_delta_uri,
                "duckdb_readonly_delta_scan_row_count": len(exported_kpis),
                "duckdb_readonly_recomputed_kpis_sha256": exported_kpis_sha,
                "all_readbacks_verified": all(r["readback_verified"] for r in obs_records),
            },
            "hidden_upload": {
                "r2_bucket": hid_bucket,
                "r2_prefix": hid_prefix,
                "separate_credential_boundary": True,
                "uploaded_object_count": len(hid_records),
                "objects": hid_records,
                "all_readbacks_verified": all(r["readback_verified"] for r in hid_records),
            },
            "cross_bucket_isolation_checks": isolation_checks,
            "all_isolation_checks_http_403": all(
                c["http_status"] == 403 and c["access_denied_verified"] for c in isolation_checks
            ),
            "status": "PASSED",
        }
        report["evidence_sha256"] = _canonical_sha256(report)
        return report
    except Exception as exc:
        sanitized_err = _sanitize_sync_error(f"{type(exc).__name__}: {exc}")
    raise RuntimeError(sanitized_err)


def _validate_wp8b_bundle_consistency(
    *,
    bundle_manifest: Mapping[str, Any],
    sister_repo_smoke: Mapping[str, Any],
    r2_upload_evidence: Mapping[str, Any],
    expected_pins: Sequence[Mapping[str, Any]] | None,
    expected_wp5_kpi_sha: str,
) -> bool:
    """Strictly cross-check manifest, pinned-commit smoke, and two-bucket R2 evidence from per-check details."""
    manifest_sha = _canonical_sha256(bundle_manifest)
    leak_audit = bundle_manifest.get("leak_audit") or {}
    if not archived_manifest_matches(bundle_manifest, PHASE2_BUNDLE_ID):
        return False
    if leak_audit.get("status") != "PASSED" or leak_audit.get("hidden_fields_found_in_observable") != 0:
        return False
    manifest_pins = list(bundle_manifest.get("upstream_adapter_pins") or [])
    if expected_pins is not None and manifest_pins != list(expected_pins):
        return False

    # Smoke evidence MUST bind to this manifest's leak audit and pass every repo check (recomputed from details)
    if sister_repo_smoke.get("bundle_leak_audit_sha256") != leak_audit.get("audit_sha256"):
        return False
    if sister_repo_smoke.get("all_sister_repo_smoke_checks_passed") is not True:
        return False
    if sister_repo_smoke.get("all_artifacts_read_at_pinned_commit") is not True:
        return False
    repos = sister_repo_smoke.get("sister_repos")
    if not isinstance(repos, Mapping) or set(repos.keys()) != {"EPM", "ICE", "EDI", "ECE"}:
        return False
    smoke_pin_triples: list[tuple[str, str, str]] = []
    for short in ("EPM", "ICE", "EDI", "ECE"):
        repo_rec = repos[short]
        if not isinstance(repo_rec, Mapping):
            return False
        if repo_rec.get("read_strictly_at_pinned_commit") is not True:
            return False
        if (repo_rec.get("smoke_check") or {}).get("status") != "PASSED":
            return False
        smoke_pin_triples.append(
            (
                str(repo_rec.get("upstream_repo_slug") or ""),
                str(repo_rec.get("pinned_commit") or ""),
                str(repo_rec.get("maturity_status") or ""),
            )
        )
    manifest_pin_triples = [
        (
            str(p.get("upstream_repo") or ""),
            str(p.get("pinned_commit") or ""),
            str(p.get("maturity_status") or ""),
        )
        for p in manifest_pins
    ]
    if manifest_pin_triples != smoke_pin_triples:
        return False

    # R2 upload evidence MUST bind to this manifest's canonical SHA-256 and verify every observable/hidden ref
    if r2_upload_evidence.get("status") != "PASSED":
        return False
    if r2_upload_evidence.get("bundle_manifest_sha256") != manifest_sha:
        return False
    obs_up = r2_upload_evidence.get("observable_upload") or {}
    hid_up = r2_upload_evidence.get("hidden_upload") or {}
    if obs_up.get("all_readbacks_verified") is not True or hid_up.get("all_readbacks_verified") is not True:
        return False
    if str(obs_up.get("duckdb_readonly_recomputed_kpis_sha256", "")) != expected_wp5_kpi_sha:
        return False

    obs_by_key = {
        str(o["key"]): (str(o["sha256"]), int(o["size_bytes"]), bool(o.get("readback_verified")))
        for o in (obs_up.get("objects") or [])
    }
    obs_manifest = bundle_manifest.get("observable") or {}
    obs_refs: list[Mapping[str, Any]] = []
    for sect in ("delta_tables", "ice_ot_l0", "edi_topology", "epm_kpi_fixtures", "ece_evidence_dossiers"):
        obs_refs.extend(obs_manifest.get(sect) or [])
    if not obs_refs or len(obs_by_key) != len(obs_refs):
        return False
    for ref in obs_refs:
        entry = obs_by_key.get(str(ref.get("path")))
        if entry is None or entry != (str(ref.get("sha256")), int(ref.get("size_bytes", -1)), True):
            return False

    hid_by_key = {
        str(o["key"]): (str(o["sha256"]), int(o["size_bytes"]), bool(o.get("readback_verified")))
        for o in (hid_up.get("objects") or [])
    }
    hid_manifest = bundle_manifest.get("hidden_truth") or {}
    hid_refs: list[Mapping[str, Any]] = []
    for sect in ("canonical_world_snapshots", "evaluation_scoring_keys"):
        hid_refs.extend(hid_manifest.get(sect) or [])
    if not hid_refs or len(hid_by_key) != len(hid_refs):
        return False
    for ref in hid_refs:
        entry = hid_by_key.get(str(ref.get("path")))
        if entry is None or entry != (str(ref.get("sha256")), int(ref.get("size_bytes", -1)), True):
            return False

    # Recompute HTTP 403 cross-bucket isolation strictly from per-check records (require >= 3 checks)
    iso_checks = r2_upload_evidence.get("cross_bucket_isolation_checks")
    if not isinstance(iso_checks, list) or len(iso_checks) < 3:
        return False
    if not all(
        isinstance(c, Mapping) and c.get("http_status") == 403 and c.get("access_denied_verified") is True
        for c in iso_checks
    ):
        return False
    if r2_upload_evidence.get("all_isolation_checks_http_403") is not True:
        return False

    return True


def build_phase2_live_r5_run_evidence(
    *,
    bundle_manifest: Mapping[str, Any],
    sister_repo_smoke: Mapping[str, Any],
    r2_upload_evidence: Mapping[str, Any],
    scenario_a_evidence: Mapping[str, Any],
    scenario_b_evidence: Mapping[str, Any],
    run_id: str = PHASE2_RUN_ID,
    decision_timestamp_utc: str | None = None,
    reviewer_name: str = "Claude Fable 5.2 (owner stand-in per ADR-0064 & ADR-0067; high effort)",
    reviewer_decision: str = "PENDING_CLAUDE_FABLE_5_2_REVIEW",
    reviewer_record_path: str | None = None,
    ruling_adr: str | None = None,
    fixed_scanner_r2_rescan: Mapping[str, Any] | None = None,
    ppc_git_state: tuple[str, bool] | None = None,
) -> dict[str, Any]:
    """Compile Phase 2 live-stack R5 + WP-8A + WP-8B RunEvidence referencing all merged Phase 2 evidence."""
    git_sha, git_dirty = ppc_git_state if ppc_git_state is not None else _git_head_state(REPO_ROOT)
    ts = decision_timestamp_utc or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # Evidence replay must cite the original pins even when the adapters have since advanced.
    pins = list(bundle_manifest["upstream_adapter_pins"])

    design_basis_doc = yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))
    po12a = run_eng_v07_mode_benchmark(design_basis_doc)

    wp4b, wp4b_sha = _verify_committed_evidence_sha256(WP4B_EVIDENCE_PATH)
    live_r5, live_r5_sha = _verify_committed_evidence_sha256(LIVE_R5_EXECUTION_PATH)
    wp8a_closed, wp8a_closed_sha = _verify_committed_evidence_sha256(WP8A_PERSISTENT_EVIDENCE_PATH)

    quint_specs = sorted(p.name for p in QUINT_DIR.glob("*.qnt"))
    quint_digests = {name: _file_sha256(QUINT_DIR / name) for name in quint_specs}

    expected_wp5_kpi_sha = str(live_r5["persistent_wp5_r2_delta"]["recomputed_kpis_sha256"])
    wp8a_kpi_sha_match = str(wp8a_closed["recomputed_kpis_sha256"]) == expected_wp5_kpi_sha
    wp8b_delta_kpi_sha_match = (
        str(r2_upload_evidence["observable_upload"]["duckdb_readonly_recomputed_kpis_sha256"])
        == expected_wp5_kpi_sha
    )

    scenario_a_passed = _evaluate_scenario_a_gate(scenario_a_evidence)
    scenario_b_passed = _evaluate_scenario_b_gate(scenario_b_evidence)
    live_stack_passed = (
        live_r5.get("status") == "PASSED"
        and live_r5["dev_r5_06_adverse_and_shift_suite"].get("status") == "PASSED"
        and live_r5["live_stores"]["neo4j_and_relate_wasm"].get("relate_wasm_node_parity_status") == "EXECUTED_MATCH"
        and live_r5["live_stores"]["neo4j_and_relate_wasm"].get("parity_exact") is True
        and live_r5["persistent_wp5_r2_delta"].get("duckdb_readonly_verified") is True
    )
    wp4b_volume_drill_passed = (
        wp4b.get("status") == "PASSED"
        and wp4b.get("qualification_verdict") == "DRAFT"
        and wp4b.get("r4_gate_status") == "VOLUME_WAL_BINLOG_LITESTREAM_R2_DRILL_VERIFIED_PENDING_OWNER_SIGN_OFF"
    )
    wp8a_closed_ok = (
        wp8a_closed.get("status") == "PARITY_PASSED"
        and wp8a_closed.get("wp8a_exit_criterion_met") is True
        and wp8a_closed["sync_pipeline"].get("primary_uc_volume_used") is True
        and wp8a_closed["parity"].get("drift_count") == 0
        and wp8a_kpi_sha_match
    )
    wp8b_certified_ok = _validate_wp8b_bundle_consistency(
        bundle_manifest=bundle_manifest,
        sister_repo_smoke=sister_repo_smoke,
        r2_upload_evidence=r2_upload_evidence,
        expected_pins=None,
        expected_wp5_kpi_sha=expected_wp5_kpi_sha,
    )

    all_phase2_checks_passed = (
        po12a.get("all_holdout_gates_pass") is True
        and scenario_a_passed
        and scenario_b_passed
        and live_stack_passed
        and wp4b_volume_drill_passed
        and wp8a_closed_ok
        and wp8b_certified_ok
    )

    code_config_model_digests = {
        "git_commit": git_sha,
        "git_tracked_dirty": git_dirty,
        "refinery_a_design_basis_sha256": _file_sha256(DESIGN_BASIS_PATH),
        "cfg0_dexpi_topology_sha256": _file_sha256(CFG0_PATH),
        "refinery_a_ot_tags_sha256": _file_sha256(OT_TAGS_PATH),
        "scn_a_t125_oracle_sha256": _file_sha256(ORACLE_PATH),
        "policy_thresholds_sha256": _file_sha256(THRESHOLDS_PATH),
        "world_export_bundle_schema_sha256": _file_sha256(BUNDLE_SCHEMA_PATH),
        "epm_kpi_bindings_sha256": _file_sha256(EPM_BINDINGS_PATH),
        "wp4b_volume_drill_evidence_sha256": wp4b_sha,
        "live_slice1_r5_execution_evidence_sha256": live_r5_sha,
        "wp8a_persistent_dagster_evidence_sha256": wp8a_closed_sha,
        "wp8b_phase2_bundle_manifest_sha256": _canonical_sha256(bundle_manifest),
        "wp8b_phase2_sister_repo_smoke_sha256": str(sister_repo_smoke["evidence_sha256"]),
        "wp8b_phase2_r2_upload_evidence_sha256": str(r2_upload_evidence["evidence_sha256"]),
        "quint_spec_sha256": quint_digests,
    }

    fixture_digest = _canonical_sha256(
        {
            "oracle": code_config_model_digests["scn_a_t125_oracle_sha256"],
            "design_basis": code_config_model_digests["refinery_a_design_basis_sha256"],
            "cfg0": code_config_model_digests["cfg0_dexpi_topology_sha256"],
            "ot_tags": code_config_model_digests["refinery_a_ot_tags_sha256"],
            "policy_thresholds": code_config_model_digests["policy_thresholds_sha256"],
        }
    )

    wp4b_elapsed_s = float(wp4b["total_drill_elapsed_seconds"])
    wp4b_rto_s = int(wp4b["rto_budget_seconds"])
    wp4b_mb = float(wp4b["r2_live_backup_restore"]["total_compressed_backup_mb"])

    open_deviations = [
        {
            "id": "DEV-R5-01",
            "scope": "WP-4B / R4",
            "severity": "OPEN_OWNER_GATE",
            "description": (
                "Full local Docker Compose volume WAL (PostgreSQL 17 archive_mode + pg_basebackup PITR), "
                "MySQL 8.4 ROW binlog PITR, crash-safe Litestream v0.3.13 SQLite WAL replication, and "
                "offline Neo4j 5.26.33 dump/load R2 drill passed in PR #55 (wp4b_local_compose_qualification_evidence.json, "
                f"{wp4b_mb:.1f} MB <= 5 GB, {wp4b_elapsed_s:.3f} s <= {wp4b_rto_s} s). "
                "Final R4 gate sign-off remains exclusively with Hamid Adesokan per ADR-0064 and ADR-0067; "
                "therefore r5_gate_closed remains false until R4 is signed by the owner."
            ),
        },
        {
            "id": "DEV-R5-05",
            "scope": "Upstream adapters & WP-7",
            "severity": "EXPECTED_PROVISIONAL_CEILING",
            "description": (
                "All four upstream adapters (EPM, ICE, EDI, ECE) remain PROVISIONAL_COMMIT_PIN (ADR-0042), "
                "capping Slice 1 and WP-8B at QUALIFIED_PROVISIONAL (VERIFY-001 §3). WP-7 and specialized "
                "ds-business-process/1.0 ontology binding remain held untouched per ADR-0064 and ADR-0067."
            ),
        },
        {
            "id": "DEV-R5-06",
            "scope": "WP-5 / WP-6 adverse and shift cases (in-process vs live Compose)",
            "severity": "IN_PROCESS_PENDING_LIVE_OR_OWNER_ACCEPTANCE",
            "description": (
                "All five DEV-R5-06 adverse and shift cases (missing EDI adoption, unavailable downstream finance "
                "outbox, 360-step 6-hour shift baseline, Scenario A/B Crash Point 2, and Scenario A duplicate "
                "Crash Point 1) executed and passed in PR #56 (live_slice1_r5_execution_evidence.json), but ran "
                "in-process (offline/CI-safe using temporary SQLite and local Delta directories) rather than "
                "against the live Docker Compose stores. Per ADR-0068 (Condition 9), DEV-R5-06 stays open until "
                "either executed against live Compose stores or accepted in-process by Hamid Adesokan under ADR-0067 D2-A."
            ),
        },
    ]

    closed_phase1_deviations = [
        {
            "id": "DEV-R5-02",
            "scope": "WP-8A",
            "closed_in_pr": "#57",
            "evidence_path": "fixtures/golden/wp8a_persistent_wp5_dagster_parity_evidence.json",
            "evidence_sha256": wp8a_closed_sha,
            "summary": (
                "Closed via Dagster wp8a_databricks_kpi_parity_job (in_process_ephemeral_instance, "
                "dagster_coordinator_enforced=false, tag ppc/delta_table=slice1_gold_kpi_facts verified) over "
                "persistent WP-5 R2 Delta v3 and primary Databricks Free Edition UC Volume Files API + read_files "
                "(0 drift, 0 cleanup errors)."
            ),
        },
        {
            "id": "DEV-R5-03",
            "scope": "WP-8B",
            "closed_in_pr": "#58",
            "evidence_path": "fixtures/golden/wp8b_phase2_r2_two_bucket_upload_evidence.json",
            "evidence_sha256": str(r2_upload_evidence["evidence_sha256"]),
            "summary": (
                "Closed for QUALIFIED_PROVISIONAL (within ADR-0068 Conditions 10-12): real persistent WP-5 Delta v3 "
                "snapshot exported to observable/, Scenario B dossiers split strictly by cutoff (10:00 vs 13:15), "
                "all 13 sister-repo artifacts read at pinned_commit (EDI schema-validated; EPM/ICE/ECE smoke-level), "
                "full canonical snapshot and scoring keys uploaded to pearland-petroleum-hidden with live HTTP 403 "
                "credential-boundary proof."
            ),
        },
        {
            "id": "DEV-R5-04",
            "scope": "WP-5 / WP-6 live-stack execution",
            "closed_in_pr": "#56",
            "evidence_path": "fixtures/golden/live_slice1_r5_execution_evidence.json",
            "evidence_sha256": live_r5_sha,
            "summary": (
                "Closed for Scenario A and Scenario B positive and duplicate paths: both scenarios ran end to end "
                "through all 7 live local Docker Compose services and runtimes (Mosquitto, PostgreSQL 17 / TimescaleDB, "
                "NATS JetStream, MySQL 8.4, OTel Collector, Neo4j 5.26.33, plus Node @relate/relate-wasm 1.4.0) "
                "and published persistent WP-5 R2 Delta v3."
            ),
        },
    ]

    wp8b_out: dict[str, Any] = {
        "provenance_class": "DERIVED",
        "bundle_id": bundle_manifest["bundle_id"],
        "qualification_verdict": bundle_manifest["qualification_verdict"],
        "leak_audit_status": bundle_manifest["leak_audit"]["status"],
        "hidden_fields_found_in_observable": bundle_manifest["leak_audit"]["hidden_fields_found_in_observable"],
        "leak_audit_sha256": bundle_manifest["leak_audit"]["audit_sha256"],
        "delta_tables_file_count": len(bundle_manifest["observable"]["delta_tables"]),
        "scenario_b_cutoff_split_dossiers": [
            d["name"] for d in bundle_manifest["observable"]["ece_evidence_dossiers"]
        ],
        "pinned_commit_sister_repo_smoke_passed": sister_repo_smoke["all_sister_repo_smoke_checks_passed"],
        "r2_observable_uploaded_objects": r2_upload_evidence["observable_upload"]["uploaded_object_count"],
        "r2_hidden_uploaded_objects": r2_upload_evidence["hidden_upload"]["uploaded_object_count"],
        "r2_exported_delta_kpis_match_wp5": wp8b_delta_kpi_sha_match,
        "r2_hidden_bucket_403_verified": all(
            c.get("http_status") == 403 and c.get("access_denied_verified") is True
            for c in (r2_upload_evidence.get("cross_bucket_isolation_checks") or [])
        )
        and len(r2_upload_evidence.get("cross_bucket_isolation_checks") or []) >= 3,
        "r2_upload_evidence_sha256": r2_upload_evidence["evidence_sha256"],
    }
    if fixed_scanner_r2_rescan is not None:
        wp8b_out["fixed_parquet_scanner_r2_rescan"] = dict(fixed_scanner_r2_rescan)

    actual_output = {
        "wp1_po12a_benchmark": {
            "provenance_class": "SYNTHETIC",
            "all_holdout_gates_pass": po12a["all_holdout_gates_pass"],
            "max_absolute_residual_t_per_day": po12a["max_absolute_residual_t_per_day"],
            "max_relative_residual": po12a["max_relative_residual"],
            "owner_signoff_adr": "ADR-0062",
        },
        "wp4b_r4_volume_wal_binlog_litestream_r2_drill": {
            "provenance_class": "SYNTHETIC",
            "status": wp4b["status"],
            "qualification_verdict": wp4b["qualification_verdict"],
            "r4_gate_status": wp4b["r4_gate_status"],
            "total_drill_elapsed_seconds": wp4b["total_drill_elapsed_seconds"],
            "compressed_backup_bytes": wp4b["r2_live_backup_restore"]["total_compressed_backup_bytes"],
            "litestream_wal_rpo_seconds": wp4b["litestream_sqlite_wal_r2"]["observed_wal_sync_seconds"],
            "postgres_post_basebackup_wal_replay_verified": wp4b["postgres_restore"][
                "post_basebackup_wal_replay_verified"
            ],
            "mysql_post_backup_binlog_replay_verified": wp4b["mysql_restore"][
                "post_backup_binlog_replay_verified"
            ],
            "litestream_abrupt_kill_before_restore": wp4b["litestream_sqlite_wal_r2"][
                "abrupt_kill_before_restore"
            ],
            "hidden_bucket_403_checks": len(wp4b["r2_live_backup_restore"]["hidden_bucket_isolation_checks"]),
            "evidence_sha256": wp4b_sha,
            "owner_signoff_required": True,
        },
        "live_stack_scenario_a_and_b_and_dev_r5_06": {
            "provenance_class": "DERIVED",
            "status": live_r5["status"],
            "execution_mode": live_r5["execution_mode"],
            "scenario_a_b_execution_scope": "LIVE_LOCAL_DOCKER_COMPOSE_STORES_POSITIVE_AND_DUPLICATE_PATHS",
            "dev_r5_06_execution_scope": "IN_PROCESS_OFFLINE_CI_SAFE",
            "dev_r5_06_status": live_r5["dev_r5_06_adverse_and_shift_suite"]["status"],
            "persistent_wp5_delta_uri": live_r5["persistent_wp5_r2_delta"]["r2_delta_uri"],
            "persistent_wp5_pinned_version": live_r5["persistent_wp5_r2_delta"]["pinned_delta_version"],
            "persistent_wp5_recomputed_kpis_sha256": expected_wp5_kpi_sha,
            "live_neo4j_vs_relate_wasm_status": live_r5["live_stores"]["neo4j_and_relate_wasm"][
                "relate_wasm_node_parity_status"
            ],
            "evidence_sha256": live_r5_sha,
        },
        "wp5_scenario_a_deterministic_gate": {
            "provenance_class": "SYNTHETIC",
            "gate_scope": "IN_PROCESS_DETERMINISTIC_WALKTHROUGH",
            "execution_mode": scenario_a_evidence["execution_mode"],
            "qualification_verdict": scenario_a_evidence["qualification_verdict"],
            "qualification_note": scenario_a_evidence["qualification_note"],
            "passed": scenario_a_passed,
            "evidence_sha256": scenario_a_evidence["evidence_sha256"],
        },
        "wp6_scenario_b_deterministic_gate": {
            "provenance_class": "SYNTHETIC",
            "gate_scope": "IN_PROCESS_DETERMINISTIC_WALKTHROUGH",
            "passed": scenario_b_passed,
            "evidence_sha256": scenario_b_evidence["evidence_sha256"],
        },
        "wp8a_persistent_wp5_dagster_parity": {
            "provenance_class": "DERIVED",
            "status": wp8a_closed["status"],
            "wp8a_exit_criterion_met": wp8a_closed["wp8a_exit_criterion_met"],
            "primary_uc_volume_used": wp8a_closed["sync_pipeline"]["primary_uc_volume_used"],
            "dagster_run_id": wp8a_closed["launcher"]["dagster_run_id"],
            "dagster_execution_mode": wp8a_closed["launcher"]["dagster_execution_mode"],
            "dagster_run_tags_verified": wp8a_closed["launcher"]["dagster_run_tags_verified"],
            "dagster_coordinator_enforced": wp8a_closed["launcher"]["dagster_coordinator_enforced"],
            "drift_count": wp8a_closed["parity"]["drift_count"],
            "recomputed_kpis_sha256_matches_wp5": wp8a_kpi_sha_match,
            "evidence_sha256": wp8a_closed_sha,
        },
        "wp8b_certified_world_export_bundle_v1": wp8b_out,
        "quint_ci_verification": {
            "provenance_class": "DERIVED",
            "spec_count": len(quint_specs),
            "specs": quint_specs,
            "runner_script": "scripts/check_quint.sh",
            "ci_workflow_job": ".github/workflows/ci.yml#quint",
            "governing_adr": "ADR-0064",
        },
    }

    run_evidence: dict[str, Any] = {
        "schema_version": "1.0.0",
        "run_id": run_id,
        "case_id": "R5-SLICE1-PHASE2-LIVE-STACK-WP5-WP5B-WP6-WP8A-WP8B",
        "qualification_envelope": PHASE2_QUALIFICATION_ENVELOPE,
        "r5_gate_closed": False,
        "r5_gate_blocker": "Awaiting Hamid Adesokan owner sign-off on R4 (WP-4B) per ADR-0064 and ADR-0067",
        "status": "PASSED_PHASE2_LIVE_R5_WP8A_WP8B_CHECKS" if all_phase2_checks_passed else "FAILED",
        "provenance_class": "DERIVED",
        "fixture_digest": fixture_digest,
        "branch_id": PHASE2_BRANCH_ID,
        "upstream_release_pins": pins,
        "environment": {
            "python_version": platform.python_version(),
            "platform": platform.platform(),
            "numpy_version": np.__version__,
            "hosting_target": "local-docker-compose-portable-adr-0067",
            "live_stack_versions": live_r5["runtime_versions"],
            "wp8a_runtime_versions": wp8a_closed["runtime_versions"],
        },
        "code_config_model_digests": code_config_model_digests,
        "command": (
            "uv run --no-project --with deltalake --with duckdb --with pyarrow --with pyomo "
            "--with highspy --with numpy --with pyyaml --with jsonschema "
            "python3 -m evaluations.wp8b_phase2_certification --reuse-wp8b-artifacts"
        ),
        "decision_timestamp_utc": ts,
        "actual_output": actual_output,
        "logs": {
            "wp1_po12a_adr0062_benchmark": "PASSED" if po12a["all_holdout_gates_pass"] else "FAILED",
            "wp4b_r4_volume_wal_binlog_litestream_r2_drill": wp4b["r4_gate_status"],
            "live_stack_scenario_a_b_and_in_process_dev_r5_06": "PASSED" if live_stack_passed else "FAILED",
            "scenario_a_in_process_deterministic_gate": "PASSED" if scenario_a_passed else "FAILED",
            "scenario_b_in_process_deterministic_gate": "PASSED" if scenario_b_passed else "FAILED",
            "wp8a_persistent_wp5_dagster_uc_volume": "CLOSED" if wp8a_closed_ok else "FAILED",
            "wp8b_two_bucket_r2_and_pinned_smoke": "CERTIFIED_PROVISIONAL" if wp8b_certified_ok else "FAILED",
        },
        "deviations": open_deviations,
        "closed_phase1_deviations": closed_phase1_deviations,
        "reviewer": {
            "name": reviewer_name,
            "authority_adr": "ADR-0064",
            "ruling_adr": ruling_adr,
            "scope": (
                "Phase 2 live-stack R5, closed WP-8A, and two-bucket WP-8B QUALIFIED_PROVISIONAL stand-in "
                "review; final R4 gate sign-off stays with Hamid Adesokan and WP-7 remains held"
            ),
            "review_record_path": reviewer_record_path,
        },
        "decision": reviewer_decision,
    }
    run_evidence["evidence_sha256"] = _canonical_sha256(run_evidence)
    return run_evidence


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build a local decision draft or replay archived Phase 2 evidence offline."
    )
    parser.add_argument("--projects-root", type=Path, default=None)
    parser.add_argument("--r2-standard-env", type=Path, default=None)
    parser.add_argument("--r2-hidden-env", type=Path, default=None)
    parser.add_argument("--reuse-wp8b-artifacts", action="store_true", default=False)
    parser.add_argument("--bundle-out", type=Path, help="Local multi-scenario manifest only")
    parser.add_argument("--decision-out", type=Path, help="Write only the 08:16 Planner file to a new path")
    parser.add_argument("--smoke-out", type=Path)
    parser.add_argument("--r2-upload-out", type=Path)
    parser.add_argument("--r5-out", type=Path)
    parser.add_argument("--reviewer-decision", default="PENDING_CLAUDE_FABLE_5_2_REVIEW")
    parser.add_argument("--reviewer-record-path", default=None)
    parser.add_argument("--ruling-adr", default=None)
    parser.add_argument("--decision-timestamp-utc", default=None)
    parser.add_argument("--fixed-scanner-rescan-json", default=None)
    args = parser.parse_args(argv)
    if args.decision_out:
        if any(value != parser.get_default(key) for key, value in vars(args).items() if key != "decision_out"):
            parser.error("Use --decision-out alone")
        write_local_draft(args.decision_out, issued_decision_bytes(DEFAULT_EVIDENCE))
        return 0

    ppc_git_state = _git_head_state(REPO_ROOT)
    if args.r2_standard_env or args.r2_hidden_env:
        parser.error("Decision drafts are local only")
    if args.reuse_wp8b_artifacts:
        args.bundle_out = args.bundle_out or PHASE2_BUNDLE_MANIFEST_PATH
        args.smoke_out = args.smoke_out or PHASE2_SMOKE_EVIDENCE_PATH
        args.r2_upload_out = args.r2_upload_out or PHASE2_R2_UPLOAD_EVIDENCE_PATH
        bundle = json.loads(args.bundle_out.read_text(encoding="utf-8"))
        bundle_schema = json.loads(BUNDLE_SCHEMA_PATH.read_text(encoding="utf-8"))
        jsonschema.validate(instance=bundle, schema=bundle_schema)
        smoke_report, _ = _verify_committed_evidence_sha256(args.smoke_out)
        verify_replay_inputs(bundle, smoke_report, PHASE2_BUNDLE_ID)
        r2_upload, recorded_upload = _verify_committed_evidence_sha256(args.r2_upload_out)
        if recorded_upload != "0c4be0c7a5b321d8f9b979086e6eb5b356732eeb97ac3b105fc5b93444a251ad":
            raise ValueError("Mismatched archived Phase 2 readback evidence")
        if _canonical_sha256(bundle) != r2_upload.get("bundle_manifest_sha256"):
            raise ValueError("Reused bundle manifest SHA-256 does not match R2 upload evidence")
        if bundle["leak_audit"].get("audit_sha256") != smoke_report.get("bundle_leak_audit_sha256"):
            raise ValueError("Reused bundle leak_audit SHA-256 does not match sister-repo smoke evidence")
        scn_a = run_scenario_a_walkthrough()
        scn_b = run_scenario_b_walkthrough()
    else:
        if args.r5_out or args.r2_upload_out or (args.smoke_out and not args.projects_root):
            parser.error("Use --projects-root for smoke checks and --reuse-wp8b-artifacts for R5 replay")
        bundle, obs, _, _, _ = assemble_phase2_world_export_bundle()
        select_scenario_a_decision(bundle, obs, expected_bundle=PHASE2_DRAFT)
        if args.projects_root:
            report = run_pinned_sister_repo_smoke_checks(
                projects_root=args.projects_root.resolve(), bundle_manifest=bundle, observable_payloads=obs,
                ppc_git_state=ppc_git_state,
            )
            if args.smoke_out:
                write_local_draft(args.smoke_out, _canonical_json_bytes(report))
            if not report["all_sister_repo_smoke_checks_passed"]:
                return 1
        if args.bundle_out:
            write_local_draft(args.bundle_out, _canonical_json_bytes(bundle))
        print(json.dumps({"bundle_id": bundle["bundle_id"], "bundle_verdict": bundle["qualification_verdict"],
                          "leak_audit": bundle["leak_audit"]["status"]}))
        return 0

    fixed_rescan = json.loads(args.fixed_scanner_rescan_json) if args.fixed_scanner_rescan_json else None
    r5_evidence = build_phase2_live_r5_run_evidence(
        bundle_manifest=bundle,
        sister_repo_smoke=smoke_report,
        r2_upload_evidence=r2_upload,
        scenario_a_evidence=scn_a,
        scenario_b_evidence=scn_b,
        decision_timestamp_utc=args.decision_timestamp_utc,
        reviewer_decision=args.reviewer_decision,
        reviewer_record_path=args.reviewer_record_path,
        ruling_adr=args.ruling_adr,
        fixed_scanner_r2_rescan=fixed_rescan,
        ppc_git_state=ppc_git_state,
    )
    if args.r5_out:
        write_local_draft(args.r5_out, _canonical_json_bytes(r5_evidence))

    print(
        json.dumps(
            {
                "mode": "OFFLINE_REPLAY",
                "bundle_id": bundle["bundle_id"],
                "bundle_verdict": bundle["qualification_verdict"],
                "leak_audit": bundle["leak_audit"]["status"],
                "delta_tables_files": len(bundle["observable"]["delta_tables"]),
                "pinned_smoke_passed": smoke_report["all_sister_repo_smoke_checks_passed"],
                "r2_upload_status": r2_upload["status"],
                "r2_403_checks": len(r2_upload["cross_bucket_isolation_checks"]),
                "r5_status": r5_evidence["status"],
                "r5_gate_closed": r5_evidence["r5_gate_closed"],
                "r5_evidence_sha256": r5_evidence["evidence_sha256"],
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0 if r5_evidence["status"] == "PASSED_PHASE2_LIVE_R5_WP8A_WP8B_CHECKS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
