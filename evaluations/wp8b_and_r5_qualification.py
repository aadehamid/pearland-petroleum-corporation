#!/usr/bin/env python3
"""WP-8B WorldExportBundle v1 Assembly, Sister-Repo Read-Only Smoke Checks, and R5 RunEvidence Builder.

Governing authorities:
- `ADR-0042` (provisional commit-pinned upstream adapters; `QUALIFIED_PROVISIONAL` ceiling)
- `ADR-0053`, `ADR-0057` (`WorldExportBundle` v1 `observable/` vs `hidden_truth/` separation)
- `ADR-0062` (`PO-12a` restated plant C3+ `+2.5%` to `+4.5%` and HCU C5+ `+4%` to `+10%` benchmark gates)
- `ADR-0064` (`R5` stand-in review by Claude Fable 5.2; `R4` sign-off kept with Hamid Adesokan; `WP-7` held)
- `ADR-0065` (`WP-8A` fixture parity does NOT close `WP-8A`; no document cites fixture run as `WP-8A` exit)
- `ADR-0066` (Claude Fable 5.2 stand-in ruling `APPROVED_PROVISIONAL_WITH_CONDITIONS` for the in-process + separate live-drills envelope)
- `PPC-VERIFY-001` (`RunEvidence` required fields and provenance discipline)

All sister-repository checks are strictly read-only (`git --no-optional-locks`) and read ONLY the
`observable/` partition. Zero hidden-truth bytes, tokens, emails, or R2 endpoint URLs are written.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

import jsonschema
import numpy as np
import yaml

from lakehouse.delta.scenario_a_decision import DEFAULT_EVIDENCE, DecisionEvidence
from evaluations.scenario_a_audit import (
    SLICE_ARCHIVE, archived_manifest_matches, archived_smoke_dossier_id, verify_replay_inputs,
)
from evaluations.scenario_a_dossier import (
    DECISION_NAME, DRAFT_CREATED, SLICE_DRAFT, build_decision_dossier,
    canonical_json_bytes as _canonical_json_bytes, issued_decision_bytes, select_scenario_a_decision, write_local_draft,
)
from evaluations.scenario_a_slice import run_scenario_a_walkthrough
from evaluations.scenario_b_slice import run_scenario_b_walkthrough
from evaluations.world_export_bundle_v1 import (
    assemble_world_export_bundle_v1,
    audit_observable_for_hidden_leaks,
)
from generators.world_kernel import run_eng_v07_mode_benchmark
from lakehouse.delta.databricks_sync import compute_kpis_local_duckdb

REPO_ROOT = Path(__file__).resolve().parents[1]
ADAPTERS_DIR = REPO_ROOT / "semantic" / "adapters"
BUNDLE_SCHEMA_PATH = REPO_ROOT / "schemas" / "world_export_bundle.schema.json"
DESIGN_BASIS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_design_basis.yaml"
CFG0_PATH = REPO_ROOT / "fixtures" / "golden" / "cfg0_dexpi_topology.json"
OT_TAGS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_ot_tags.yaml"
ORACLE_PATH = REPO_ROOT / "fixtures" / "golden" / "scn_a_t125_oracle.json"
THRESHOLDS_PATH = REPO_ROOT / "schemas" / "policy_thresholds.yaml"
EPM_BINDINGS_PATH = REPO_ROOT / "semantic" / "mappings" / "epm_kpi_bindings.yaml"
WP4B_EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "wp4b_local_compose_qualification_evidence.json"
WP8A_EVIDENCE_PATH = REPO_ROOT / "fixtures" / "golden" / "wp8a_live_databricks_parity_evidence.json"
QUINT_DIR = REPO_ROOT / "verification" / "quint"

DEFAULT_BUNDLE_ID = SLICE_ARCHIVE
DEFAULT_WORLD_VERSION = "world-v1.0.0"
DEFAULT_BRANCH_ID = "scn-a-baseline"
DEFAULT_CREATED_AT_UTC = "2026-11-28T21:00:00Z"
QUALIFICATION_ENVELOPE = "IN_PROCESS_VERTICAL_SLICE_PLUS_SEPARATE_LIVE_DRILLS"


def _canonical_sha256(obj: Any) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _artifact_ref(name: str, path: str, payload: bytes) -> dict[str, Any]:
    return {
        "name": name,
        "path": path,
        "sha256": hashlib.sha256(payload).hexdigest(),
        "size_bytes": len(payload),
    }


def _git_head_state(repo_dir: Path = REPO_ROOT) -> tuple[str, bool]:
    try:
        sha = subprocess.check_output(
            ["git", "--no-optional-locks", "rev-parse", "HEAD"], cwd=repo_dir, text=True
        ).strip()
        dirty = bool(
            subprocess.check_output(
                ["git", "--no-optional-locks", "status", "--porcelain", "--untracked-files=no"],
                cwd=repo_dir,
                text=True,
            ).strip()
        )
        return sha, dirty
    except Exception:
        return "unknown", True


def _git_head_sha_readonly(repo_dir: Path) -> str:
    try:
        return subprocess.check_output(
            ["git", "--no-optional-locks", "rev-parse", "HEAD"], cwd=repo_dir, text=True
        ).strip()
    except Exception:
        return "unknown"


def load_upstream_adapter_manifests() -> list[dict[str, Any]]:
    """Load the four committed provisional upstream adapter manifests in deterministic order."""
    out: list[dict[str, Any]] = []
    for name in ("epm", "ice", "edi", "ece"):
        p = ADAPTERS_DIR / f"{name}.adapter.json"
        out.append(json.loads(p.read_text(encoding="utf-8")))
    return out


def _adapter_pins_for_bundle(manifests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "upstream_repo": m["upstream_repo_slug"],
            "pinned_commit": m["pinned_commit"],
            "adapter_version": m["adapter_version"],
            "maturity_status": m["maturity_status"],
        }
        for m in manifests
    ]


def assemble_slice1_world_export_bundle(
    *,
    bundle_id: str = SLICE_DRAFT,
    world_version: str = DEFAULT_WORLD_VERSION,
    branch_id: str = DEFAULT_BRANCH_ID,
    root_seed: int = 42,
    created_at_utc: str = DRAFT_CREATED,
    decision_evidence: DecisionEvidence | None = DEFAULT_EVIDENCE,
    scenario_a_evidence: Mapping[str, Any] | None = None,
    scenario_b_evidence: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, bytes], dict[str, Any], dict[str, Any]]:
    """Assemble and leak-audit Slice 1 WorldExportBundle v1 from real merged Scenario A & B outputs.

    Returns (bundle_manifest, observable_payloads, scenario_a_evidence, scenario_b_evidence).
    Never places any hidden-truth payload into observable_payloads or returns hidden-truth bytes.
    """
    if bundle_id != SLICE_DRAFT or branch_id != DEFAULT_BRANCH_ID:
        raise ValueError("A fresh Scenario A draft requires the decision ID and baseline branch")
    scn_a = dict(scenario_a_evidence) if scenario_a_evidence is not None else run_scenario_a_walkthrough()
    scn_b = dict(scenario_b_evidence) if scenario_b_evidence is not None else run_scenario_b_walkthrough()
    return _assemble_slice1(
        bundle_id=bundle_id, world_version=world_version, branch_id=branch_id,
        root_seed=root_seed, created_at_utc=created_at_utc, scn_a=scn_a, scn_b=scn_b,
        dossier_name=DECISION_NAME, ece_scn_a_payload=build_decision_dossier(scn_a, decision_evidence),
    )


def _assemble_slice1(
    *,
    bundle_id: str, world_version: str, branch_id: str, root_seed: int, created_at_utc: str,
    scn_a: dict[str, Any], scn_b: dict[str, Any], dossier_name: str, ece_scn_a_payload: bytes,
) -> tuple[dict[str, Any], dict[str, bytes], dict[str, Any], dict[str, Any]]:
    local_kpis = compute_kpis_local_duckdb()
    adapters = load_upstream_adapter_manifests()
    pins = _adapter_pins_for_bundle(adapters)

    obs_prefix = f"exports/world_bundle/observable/{bundle_id}"
    hid_prefix = f"evaluation/hidden/world_bundle/{bundle_id}"

    # 1. Observable delta KPI table fixture (Scenario A + Scenario B + Slice 1 recomputed rows)
    delta_kpi_payload = _canonical_json_bytes(
        {
            "schema_version": "1.0.0",
            "provenance_class": "DERIVED",
            "bundle_id": bundle_id,
            "scenario_a_kpi_rows": scn_a["lakehouse_and_reader"]["kpi_rows"],
            "scenario_b_kpi_rows": scn_b["kpi_rows"],
            "slice1_recomputed_kpis": local_kpis,
        }
    )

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

    # 4. Observable EPM KPI bindings and Slice 1 KPI fixtures
    epm_bindings_bytes = EPM_BINDINGS_PATH.read_bytes()
    epm_kpi_fixture_payload = _canonical_json_bytes(
        {
            "schema_version": "1.0.0",
            "provenance_class": "DERIVED",
            "epm_adapter_id": "ppc-adapter-epm",
            "measure_classes": sorted({r["measure_class"] for r in local_kpis}),
            "kpis": local_kpis,
        }
    )

    # 5. Observable ECE role-scoped Scenario A and Scenario B decision dossiers
    ece_scn_b_payload = _canonical_json_bytes(
        {
            "schema_version": "1.0.0",
            "dossier_id": "DOSSIER-SCN-B-S2-PLANNER",
            "scenario_id": scn_b["scenario_id"],
            "branch_id": "scn-b-s2",
            "reader_role": "Planner",
            "decision_cutoff_utc": "2026-06-15T10:00:00Z",
            "restatement_cutoff_utc": "2026-06-15T13:15:00Z",
            "provenance_class": "DERIVED",
            "release_manifests": scn_b["release_manifests"],
            "pre_receipt_0925": scn_b["pre_receipt_0925"],
            "pre_release_delivery_0947": scn_b["pre_release_delivery_0947"],
            "decision_s2_d1_1000": scn_b["decision_s2_d1_1000"],
            "pre_release_1312": scn_b["pre_release_1312"],
            "restated_1315": scn_b["restated_1315"],
            "decision_s2_d1_replay": scn_b["decision_s2_d1_replay"],
            "replay_exact_match": scn_b["replay_exact_match"],
            "unauthorized_view": scn_b["unauthorized_view"],
        }
    )

    observable_payloads: dict[str, bytes] = {
        f"{obs_prefix}/delta_kpi_facts.json": delta_kpi_payload,
        f"{obs_prefix}/refinery_a_ot_tags.yaml": ot_tags_bytes,
        f"{obs_prefix}/ice_ot_l0_events.json": ice_l0_payload,
        f"{obs_prefix}/cfg0_dexpi_topology.json": cfg0_bytes,
        f"{obs_prefix}/epm_kpi_bindings.yaml": epm_bindings_bytes,
        f"{obs_prefix}/epm_slice1_kpi_fixtures.json": epm_kpi_fixture_payload,
        f"{obs_prefix}/{dossier_name}.json": ece_scn_a_payload,
        f"{obs_prefix}/ece_scenario_b_dossier.json": ece_scn_b_payload,
    }

    observable_artifacts = {
        "delta_tables": [
            _artifact_ref("delta_kpi_facts", f"{obs_prefix}/delta_kpi_facts.json", delta_kpi_payload),
        ],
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
            _artifact_ref(dossier_name, f"{obs_prefix}/{dossier_name}.json", ece_scn_a_payload),
            _artifact_ref("ece_scenario_b_dossier", f"{obs_prefix}/ece_scenario_b_dossier.json", ece_scn_b_payload),
        ],
    }

    # Hidden-truth manifest references point exclusively to the separate restricted R2 bucket;
    # digests bind to deterministic canonical summary descriptors without committing raw truth payloads.
    scenario_ref = (
        {"scenario_a_decision_sha256": hashlib.sha256(ece_scn_a_payload).hexdigest()}
        if bundle_id == SLICE_DRAFT else {"scenario_a_evidence_sha256": scn_a["evidence_sha256"]}
    )
    world_snap_descriptor = _canonical_json_bytes(
        {
            "world_version": world_version,
            "branch_id": branch_id,
            "scenario_a_oracle_sha256": scn_a["oracle_sha256"],
            **scenario_ref,
            "scenario_b_evidence_sha256": scn_b["evidence_sha256"],
        }
    )
    scoring_key_descriptor = _canonical_json_bytes(
        {
            "world_version": world_version,
            "oracle_id": scn_a["oracle_id"],
            "oracle_sha256": scn_a["oracle_sha256"],
            "scenario_b_id": scn_b["scenario_id"],
        }
    )
    hidden_artifacts = {
        "canonical_world_snapshots": [
            _artifact_ref(
                "slice1_canonical_world_snapshot_ref",
                f"{hid_prefix}/canonical_world_snapshot.json",
                world_snap_descriptor,
            )
        ],
        "evaluation_scoring_keys": [
            _artifact_ref(
                "slice1_evaluation_scoring_key_ref",
                f"{hid_prefix}/evaluation_scoring_keys.json",
                scoring_key_descriptor,
            )
        ],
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
    if bundle_id == SLICE_DRAFT:
        bundle["qualification_verdict"] = "DRAFT"
    return bundle, observable_payloads, scn_a, scn_b


def project_cfg0_to_edi_canonical_world(cfg0: Mapping[str, Any]) -> dict[str, Any]:
    """Project PPC CFG-0 DEXPI topology into an EDI canonical-world.schema.json instance."""
    nodes: dict[str, Any] = {
        "PID001": {"class": "drawing", "name": "Refinery A CFG-0 Master P&ID Projection"},
    }
    tag_to_alias: dict[str, str] = {}
    for idx, eq_item in enumerate(cfg0["equipment"], start=1):
        alias = f"EQ{idx:03d}"
        tag = str(eq_item["tag"])
        tag_to_alias[tag] = alias
        nodes[alias] = {
            "class": "equipment",
            "role": str(eq_item["class"]),
            "tag": tag,
            "sheet": "PID001",
            "attributes": {"site_id": str(eq_item["site_id"])},
        }
    flow_edges: list[list[str]] = []
    for line in cfg0["piping_connections"]:
        src = tag_to_alias[str(line["from"])]
        dst = tag_to_alias[str(line["to"])]
        pair = [src, dst]
        if pair not in flow_edges:
            flow_edges.append(pair)
    return {
        "schema_version": 1,
        "world": "refinery-a-cfg0",
        "tag_context": str(cfg0["site_id"]),
        "nodes": nodes,
        "edges": {"FLOW": flow_edges},
        "revisions": {"CFG0": {"base": None, "moc": None}},
    }


def run_sister_repo_readonly_smoke_checks(
    *,
    projects_root: Path,
    archived_replay: bool = False,
    bundle_manifest: Mapping[str, Any],
    observable_payloads: Mapping[str, bytes],
    ppc_git_state: tuple[str, bool] | None = None,
) -> dict[str, Any]:
    """Execute strictly read-only contract smoke checks against all four local sister repositories."""
    adapters = load_upstream_adapter_manifests()
    bundle_id = str(bundle_manifest["bundle_id"])
    obs_prefix = f"exports/world_bundle/observable/{bundle_id}"

    if archived_replay:
        dossier_id = archived_smoke_dossier_id(bundle_manifest, observable_payloads, DEFAULT_BUNDLE_ID)
    else:
        decision = select_scenario_a_decision(bundle_manifest, observable_payloads, expected_bundle=SLICE_DRAFT)
        dossier_id = decision["dossier_id"]
    pre_audit = audit_observable_for_hidden_leaks(observable_payloads)
    if pre_audit["leak_audit"]["status"] != "PASSED":
        raise RuntimeError("Observable payloads failed hidden-truth leak check before sister-repo smoke load")

    repo_results: dict[str, Any] = {}
    for adapter in adapters:
        short = str(adapter["upstream_short_name"])
        repo_slug = str(adapter["upstream_repo_slug"])
        repo_name = repo_slug.split("/")[-1]
        repo_dir = projects_root / repo_name
        if not repo_dir.is_dir():
            raise FileNotFoundError(f"Sister repository not found locally at {repo_dir}")

        head_sha = _git_head_sha_readonly(repo_dir)
        artifact_checks: list[dict[str, Any]] = []
        for art in adapter["consumed_artifacts"]:
            art_path = repo_dir / art["upstream_path"]
            exists = art_path.is_file()
            if art["status"] == "CONSUMED_PROVISIONAL" and not exists:
                raise FileNotFoundError(f"Declared {short} artifact missing: {art_path}")
            artifact_checks.append(
                {
                    "name": art["name"],
                    "upstream_path": art["upstream_path"],
                    "status": art["status"],
                    "exists": exists,
                    "size_bytes": art_path.stat().st_size if exists else 0,
                    "sha256": _file_sha256(art_path) if exists else None,
                }
            )

        smoke_detail: dict[str, Any]
        if short == "EPM":
            portfolio = json.loads(
                (repo_dir / "business_architecture/business_process/data_product_portfolio.json").read_text(
                    encoding="utf-8"
                )
            )
            hierarchy_md = (repo_dir / "ontology/kpi_ontology_class_hierarchy.md").read_text(encoding="utf-8")
            epm_bindings = yaml.safe_load(observable_payloads[f"{obs_prefix}/epm_kpi_bindings.yaml"].decode("utf-8"))
            epm_fixtures = json.loads(observable_payloads[f"{obs_prefix}/epm_slice1_kpi_fixtures.json"].decode("utf-8"))
            kpi_entries = [b for b in epm_bindings["bindings"] if "kpi" in b]
            dp_entries = [b for b in epm_bindings["bindings"] if "data_product" in b]
            has_kpi_class = "KPI" in hierarchy_md
            has_measure_distinction = ("Operational" in hierarchy_md) and ("Market" in hierarchy_md)
            portfolio_segments = len(portfolio.get("segments", []))
            if not (has_kpi_class and has_measure_distinction and portfolio_segments >= 1 and len(kpi_entries) == 15 and len(dp_entries) == 7):
                raise RuntimeError("EPM contract smoke check failed")
            smoke_detail = {
                "check": "epm_portfolio_and_kpi_class_hierarchy_alignment",
                "epm_portfolio_segments": portfolio_segments,
                "ppc_bound_kpis": len(kpi_entries),
                "ppc_bound_data_products": len(dp_entries),
                "observable_kpi_fixture_rows": len(epm_fixtures["kpis"]),
                "measure_classes_present": epm_fixtures["measure_classes"],
                "status": "PASSED",
            }
        elif short == "ICE":
            datagen_init_path = repo_dir / "src/scada_harmonizer/datagen/__init__.py"
            domain_model_md = (repo_dir / "docs/LSC-002_Domain_Model.md").read_text(encoding="utf-8")
            ot_tags = yaml.safe_load(observable_payloads[f"{obs_prefix}/refinery_a_ot_tags.yaml"].decode("utf-8"))
            ice_ev = json.loads(observable_payloads[f"{obs_prefix}/ice_ot_l0_events.json"].decode("utf-8"))
            sample = ice_ev["sample_observation"]
            tags_list = ot_tags.get("tags", [])
            if not (
                datagen_init_path.is_file()
                and len(domain_model_md) > 0
                and len(tags_list) >= 20
                and sample["quality"] == "Good"
                and sample["tag_name"] == "REFA.HCU.K201.SI_4110.PV"
            ):
                raise RuntimeError("ICE contract smoke check failed")
            smoke_detail = {
                "check": "ice_l0_tag_schedule_and_observation_shape",
                "ice_datagen_boundary_present": True,
                "observable_tag_count": len(tags_list),
                "sample_tag_id": sample["tag_name"],
                "sample_quality": sample["quality"],
                "cadence_seconds": ice_ev["cadence_seconds"],
                "status": "PASSED",
            }
        elif short == "EDI":
            edi_schema_path = repo_dir / "schemas/canonical-world.schema.json"
            edi_schema = json.loads(edi_schema_path.read_text(encoding="utf-8"))
            cfg0 = json.loads(observable_payloads[f"{obs_prefix}/cfg0_dexpi_topology.json"].decode("utf-8"))
            projected = project_cfg0_to_edi_canonical_world(cfg0)
            jsonschema.validate(instance=projected, schema=edi_schema)
            smoke_detail = {
                "check": "edi_canonical_world_jsonschema_validation",
                "edi_schema_sha256": _file_sha256(edi_schema_path),
                "projected_node_count": len(projected["nodes"]),
                "projected_flow_edge_count": len(projected["edges"]["FLOW"]),
                "schema_valid": True,
                "status": "PASSED",
            }
        elif short == "ECE":
            op_model = (repo_dir / "docs/architecture/epm-ece-ppc-operating-model.md").read_text(encoding="utf-8")
            sol_arch = (repo_dir / "docs/architecture/solution-architecture.md").read_text(encoding="utf-8")
            d_b = json.loads(observable_payloads[f"{obs_prefix}/ece_scenario_b_dossier.json"].decode("utf-8"))
            if not (
                "PPC" in op_model
                and len(sol_arch) > 0
                and d_b["replay_exact_match"] is True
                and d_b["unauthorized_view"]["status"] == "UNRESOLVED"
                and d_b["unauthorized_view"]["payload"] is None
            ):
                raise RuntimeError("ECE contract smoke check failed")
            smoke_detail = {
                "check": "archived_ece_replay" if archived_replay else "ece_temporal_cutoff_replay_and_role_scoping",
                "scenario_a_dossier_id": dossier_id,
                "scenario_b_dossier_id": d_b["dossier_id"],
                "scenario_b_replay_exact_match": d_b["replay_exact_match"],
                "unauthorized_view_opaque_unresolved": True,
                "status": "PASSED",
            }
        else:
            raise ValueError(f"Unexpected adapter short name: {short}")

        repo_results[short] = {
            "upstream_repo_slug": repo_slug,
            "pinned_commit": adapter["pinned_commit"],
            "adapter_aligned_main_commit": adapter.get("aligned_main_commit"),
            "observed_local_head_commit": head_sha,
            "observed_head_matches_aligned_main": head_sha == adapter.get("aligned_main_commit"),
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
        "execution_mode": "LOCAL_READONLY_SISTER_REPO_CONTRACT_SMOKE",
        "provenance_class": "DERIVED",
        "executed_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ppc_git_commit": git_sha,
        "ppc_git_tracked_dirty": git_dirty,
        "bundle_id": bundle_id,
        "bundle_qualification_verdict": bundle_manifest["qualification_verdict"],
        "bundle_leak_audit_sha256": bundle_manifest["leak_audit"]["audit_sha256"],
        "observable_leak_audit_status": pre_audit["leak_audit"]["status"],
        "wp8b_handoff_boundary_note": (
            "WorldExportBundle v1 schema validation, leak audit (0 hidden fields), and read-only sister-repo "
            "smoke checks passed on observable/ artifacts. Per ADR-0065 and ADR-0066, the WP-8A fixture parity "
            "run does NOT close WP-8A and WP-8B stays uncertified until WP-8A closes over persistent WP-5 Delta "
            "tables, Scenario B dossiers are split by cutoff, adapters align with pinned commits, and observable/ "
            "and hidden_truth/ are uploaded to separate R2 buckets."
        ),
        "sister_repos": repo_results,
        "all_sister_repo_smoke_checks_passed": all(
            r["smoke_check"]["status"] == "PASSED" for r in repo_results.values()
        ),
    }
    report["evidence_sha256"] = _canonical_sha256(report)
    return report


def _verify_committed_evidence_sha256(path: Path) -> tuple[dict[str, Any], str]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    recorded = str(raw["evidence_sha256"])
    body = {k: v for k, v in raw.items() if k != "evidence_sha256"}
    recomputed = _canonical_sha256(body)
    if recorded != recomputed:
        raise ValueError(f"Evidence SHA-256 mismatch in {path}: {recorded} != {recomputed}")
    return raw, recorded


def _evaluate_scenario_a_gate(scenario_a_evidence: Mapping[str, Any]) -> bool:
    """Return True iff EVERY positive and adverse Scenario A result passes (strict fail-closed)."""
    wk = scenario_a_evidence["world_kernel"]
    ot = scenario_a_evidence["ot_and_integration"]
    lr = scenario_a_evidence["lakehouse_and_reader"]
    lp = scenario_a_evidence["planning_lp_and_backcast"]
    ap = scenario_a_evidence["agent_and_policy"]
    rw = scenario_a_evidence["relate_wasm_explorer"]
    return (
        wk.get("replay_bit_identical") is True
        and wk.get("checkpoint_immutable") is True
        and wk.get("t125_binding_constraint") == "compressor_circulation_cap"
        and wk.get("t125_30001_feasible") is False
        and wk.get("h2cont_binding_constraint") == "shared_h2_cap"
        and ot.get("ot_visible_at_0815_count") == 0
        and ot.get("ot_visible_at_0816_count") == 1
        and ot.get("inbox_first") == "APPLIED"
        and ot.get("inbox_duplicate") == "IDEMPOTENT_DUPLICATE"
        and ot.get("delta_publish") == "PUBLISHED"
        and lr.get("reader_0815_status") == "UNRESOLVED"
        and lr.get("reader_0816_status") == "RESOLVED"
        and lp.get("t125_status") == "FEASIBLE"
        and lp.get("probe_30001_status") == "INFEASIBLE"
        and lp.get("h2cont_status") == "FEASIBLE"
        and lp.get("po12b_proven") is True
        and ap.get("otel_restricted_redacted") is True
        and ap.get("agent_forged_auth_status") == "DENIED"
        and ap.get("supervisor_auth_status") == "AUTHORIZED"
        and ap.get("execution_status") == "EXECUTED"
        and ap.get("replay_denied_reason") == "PROPOSAL_ALREADY_EXECUTED"
        and rw.get("guest_node_count") == 0
        and rw.get("guest_card_count") == 0
    )


def _evaluate_scenario_b_gate(scenario_b_evidence: Mapping[str, Any]) -> bool:
    """Return True iff EVERY positive and adverse Scenario B result passes (strict fail-closed)."""
    m1 = scenario_b_evidence["m1_outcomes"]
    pre_0925 = scenario_b_evidence["pre_receipt_0925"]
    d1_1000 = scenario_b_evidence["decision_s2_d1_1000"]
    r_1315 = scenario_b_evidence["restated_1315"]
    unauth = scenario_b_evidence["unauthorized_view"]
    return (
        abs(float(scenario_b_evidence["tank_tk101h_bbl"]) - 500.0) <= 1e-6
        and abs(float(scenario_b_evidence["tank_mass_residual_kg"])) <= 1e-9
        and m1.get("first") == "APPLIED"
        and m1.get("duplicate") == "IDEMPOTENT_DUPLICATE"
        and m1.get("conflict") == "CONFLICT_QUARANTINED"
        and m1.get("delta_publish") == "PUBLISHED"
        and m1.get("delta_publish_retry") == "IDEMPOTENT_ALREADY_PUBLISHED"
        and pre_0925.get("status") == "UNRESOLVED"
        and pre_0925.get("release_status") == "UNRESOLVED"
        and d1_1000.get("status") == "RESOLVED"
        and d1_1000.get("release_status") == "RESOLVED"
        and d1_1000.get("publication_id") == "S2-P1"
        and d1_1000.get("release_id") == "S2-L1"
        and r_1315.get("status") == "RESOLVED"
        and r_1315.get("release_status") == "RESOLVED"
        and r_1315.get("publication_id") == "S2-P2"
        and r_1315.get("release_id") == "S2-L2"
        and scenario_b_evidence.get("replay_exact_match") is True
        and unauth.get("status") == "UNRESOLVED"
        and "payload" in unauth
        and unauth["payload"] is None
        and unauth.get("release_status") == "UNRESOLVED"
    )


def build_r5_slice1_run_evidence(
    *,
    bundle_manifest: Mapping[str, Any],
    sister_repo_smoke: Mapping[str, Any] | None,
    scenario_a_evidence: Mapping[str, Any],
    scenario_b_evidence: Mapping[str, Any],
    run_id: str = "RUN-R5-SLICE1-20261128-001",
    decision_timestamp_utc: str | None = None,
    reviewer_name: str = "Claude Fable 5.2 (owner stand-in per ADR-0064; high effort)",
    reviewer_decision: str = "PENDING_CLAUDE_FABLE_5_2_REVIEW",
    reviewer_record_path: str | None = None,
    ppc_git_state: tuple[str, bool] | None = None,
) -> dict[str, Any]:
    """Compile formal digest-bearing R5 (WP-5, WP-5B, WP-6) RunEvidence per PPC-VERIFY-001 §1."""
    if not archived_manifest_matches(bundle_manifest, DEFAULT_BUNDLE_ID):
        raise ValueError("R5 replay requires the archived Slice 1 manifest")
    if sister_repo_smoke is not None:
        verify_replay_inputs(bundle_manifest, sister_repo_smoke, DEFAULT_BUNDLE_ID)
    git_sha, git_dirty = ppc_git_state if ppc_git_state is not None else _git_head_state(REPO_ROOT)
    ts = decision_timestamp_utc or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # Evidence replay must cite the original pins even when the adapters have since advanced.
    pins = list(bundle_manifest["upstream_adapter_pins"])

    design_basis_doc = yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))
    po12a = run_eng_v07_mode_benchmark(design_basis_doc)

    wp4b, wp4b_sha = _verify_committed_evidence_sha256(WP4B_EVIDENCE_PATH)
    wp8a, wp8a_sha = _verify_committed_evidence_sha256(WP8A_EVIDENCE_PATH)

    quint_specs = sorted(p.name for p in QUINT_DIR.glob("*.qnt"))
    quint_digests = {name: _file_sha256(QUINT_DIR / name) for name in quint_specs}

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
        "wp4b_evidence_sha256": wp4b_sha,
        "wp8a_evidence_sha256": wp8a_sha,
        "wp8b_bundle_manifest_sha256": _canonical_sha256(bundle_manifest),
        "wp8b_sister_repo_smoke_sha256": (
            str(sister_repo_smoke["evidence_sha256"]) if sister_repo_smoke is not None else None
        ),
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

    actual_output = {
        "wp1_po12a_benchmark": {
            "provenance_class": "SYNTHETIC",
            "unit_and_conservation_gates_pass": po12a["unit_and_conservation_gates_pass"],
            "po12a_fcc_yields_gate_pass": po12a["po12a_fcc_yields_gate_pass"],
            "po12a_plant_c3_gain_band_pass": po12a["po12a_plant_c3_gain_band_pass"],
            "all_holdout_gates_pass": po12a["all_holdout_gates_pass"],
            "max_absolute_residual_t_per_day": po12a["max_absolute_residual_t_per_day"],
            "max_relative_residual": po12a["max_relative_residual"],
            "owner_signoff_adr": "ADR-0062",
        },
        "wp5_scenario_a": {
            "provenance_class": "SYNTHETIC",
            "execution_mode": scenario_a_evidence["execution_mode"],
            "qualification_verdict": scenario_a_evidence["qualification_verdict"],
            "qualification_note": scenario_a_evidence["qualification_note"],
            "scenario_id": scenario_a_evidence["scenario_id"],
            "evidence_sha256": scenario_a_evidence["evidence_sha256"],
            "world_kernel_replay_bit_identical": scenario_a_evidence["world_kernel"]["replay_bit_identical"],
            "t125_binding_constraint": scenario_a_evidence["world_kernel"]["t125_binding_constraint"],
            "t125_30001_feasible": scenario_a_evidence["world_kernel"]["t125_30001_feasible"],
            "h2cont_binding_constraint": scenario_a_evidence["world_kernel"]["h2cont_binding_constraint"],
            "ot_visible_at_0815_count": scenario_a_evidence["ot_and_integration"]["ot_visible_at_0815_count"],
            "ot_visible_at_0816_count": scenario_a_evidence["ot_and_integration"]["ot_visible_at_0816_count"],
            "reader_0815_status": scenario_a_evidence["lakehouse_and_reader"]["reader_0815_status"],
            "reader_0816_status": scenario_a_evidence["lakehouse_and_reader"]["reader_0816_status"],
            "po12b_proven": scenario_a_evidence["planning_lp_and_backcast"]["po12b_proven"],
            "agent_forged_auth_status": scenario_a_evidence["agent_and_policy"]["agent_forged_auth_status"],
            "supervisor_auth_status": scenario_a_evidence["agent_and_policy"]["supervisor_auth_status"],
            "execution_status": scenario_a_evidence["agent_and_policy"]["execution_status"],
            "replay_denied_reason": scenario_a_evidence["agent_and_policy"]["replay_denied_reason"],
        },
        "wp5b_relate_wasm_and_neo4j_parity": {
            "provenance_class": "DERIVED",
            "scenario_a_wasm_package_sha256": scenario_a_evidence["relate_wasm_explorer"]["planner_package_sha256"],
            "guest_node_count": scenario_a_evidence["relate_wasm_explorer"]["guest_node_count"],
            "live_neo4j_vs_relate_wasm_status": wp4b["neo4j_rebuild_and_sem_ot_08_parity"][
                "relate_wasm_node_parity_status"
            ],
            "live_neo4j_version": wp4b["runtime_versions"]["neo4j_version"],
            "live_relate_wasm_version": wp4b["runtime_versions"]["relate_wasm_version"],
            "live_parity_exact": wp4b["neo4j_rebuild_and_sem_ot_08_parity"]["parity_exact"],
        },
        "wp6_scenario_b": {
            "provenance_class": "SYNTHETIC",
            "scenario_id": scenario_b_evidence["scenario_id"],
            "evidence_sha256": scenario_b_evidence["evidence_sha256"],
            "tank_tk101h_bbl": scenario_b_evidence["tank_tk101h_bbl"],
            "tank_mass_residual_kg": scenario_b_evidence["tank_mass_residual_kg"],
            "m1_outcomes": scenario_b_evidence["m1_outcomes"],
            "pre_receipt_0925_status": scenario_b_evidence["pre_receipt_0925"]["status"],
            "decision_s2_d1_1000_pub_id": scenario_b_evidence["decision_s2_d1_1000"]["publication_id"],
            "decision_s2_d1_1000_release_id": scenario_b_evidence["decision_s2_d1_1000"]["release_id"],
            "restated_1315_pub_id": scenario_b_evidence["restated_1315"]["publication_id"],
            "restated_1315_release_id": scenario_b_evidence["restated_1315"]["release_id"],
            "replay_exact_match": scenario_b_evidence["replay_exact_match"],
            "unauthorized_view_status": scenario_b_evidence["unauthorized_view"]["status"],
        },
        "wp4b_r4_live_r2_drill_reference": {
            "provenance_class": "SYNTHETIC",
            "status": wp4b["status"],
            "qualification_verdict": wp4b["qualification_verdict"],
            "r4_gate_status": wp4b["r4_gate_status"],
            "r2_live_backup_restore_status": wp4b["r2_live_backup_restore"]["status"],
            "hidden_bucket_403_checks": len(wp4b["r2_live_backup_restore"]["hidden_bucket_isolation_checks"]),
            "offline_neo4j_dump_load_verified": wp4b["neo4j_rebuild_and_sem_ot_08_parity"][
                "offline_dump_load_verified"
            ],
            "evidence_sha256": wp4b_sha,
            "owner_signoff_required": True,
        },
        "wp8a_databricks_fixture_parity_reference": {
            "provenance_class": "DERIVED",
            "status": wp8a["status"],
            "input_source_scope": wp8a["input_source_scope"],
            "wp8a_exit_criterion_met": wp8a["wp8a_exit_criterion_met"],
            "drift_count": wp8a["parity"]["drift_count"],
            "launcher": wp8a["launcher"]["launched_by"],
            "evidence_sha256": wp8a_sha,
        },
        "wp8b_world_export_bundle_v1": {
            "provenance_class": "SYNTHETIC",
            "bundle_id": bundle_manifest["bundle_id"],
            "qualification_verdict": bundle_manifest["qualification_verdict"],
            "leak_audit_status": bundle_manifest["leak_audit"]["status"],
            "hidden_fields_found_in_observable": bundle_manifest["leak_audit"]["hidden_fields_found_in_observable"],
            "leak_audit_sha256": bundle_manifest["leak_audit"]["audit_sha256"],
            "sister_repo_smoke_passed": (
                bool(sister_repo_smoke["all_sister_repo_smoke_checks_passed"])
                if sister_repo_smoke is not None
                else None
            ),
        },
        "quint_ci_verification": {
            "provenance_class": "DERIVED",
            "spec_count": len(quint_specs),
            "specs": quint_specs,
            "runner_script": "scripts/check_quint.sh",
            "ci_workflow_job": ".github/workflows/ci.yml#quint",
            "governing_adr": "ADR-0064",
        },
    }

    deviations = [
        {
            "id": "DEV-R5-01",
            "scope": "WP-4B / R4",
            "severity": "OPEN_OWNER_GATE",
            "description": (
                "R4 live Cloudflare R2 backup/restore drill (PR #50) ran at table-scoped and branch-scoped "
                "drill scale on local Mac Docker Compose (ADR-0062). Full Slice 1 volume WAL/binlog/Litestream "
                "testing and final R4 gate sign-off remain with Hamid Adesokan per ADR-0064; R5 does not count "
                "as closed while R4 is unsigned (ADR-0066 Condition 5)."
            ),
        },
        {
            "id": "DEV-R5-02",
            "scope": "WP-8A",
            "severity": "OPEN_FOLLOW_UP",
            "description": (
                "Live Databricks Free Edition KPI parity (PR #52) passed with zero drift on the deterministic "
                "Slice 1 observable synthetic fixture under the ADR-0065 volume-quota fallback (54/50 volumes). "
                "Per ADR-0065, wp8a_exit_criterion_met is false and this run is NOT cited as WP-8A exit; "
                "closing WP-8A requires persistent version-pinned WP-5 Delta tables on R2 and a Dagster-launched rerun."
            ),
        },
        {
            "id": "DEV-R5-03",
            "scope": "WP-8B",
            "severity": "OPEN_FOLLOW_UP",
            "description": (
                "WorldExportBundle v1 passes JSON Schema validation, automated hidden-truth leak audit (0 leaks), "
                "and read-only sister-repo contract smoke checks (EPM, ICE, EDI, ECE), but WP-8B stays uncertified "
                "(ADR-0066 Condition 7): hidden_truth refs are in-process descriptor placeholders, delta_tables holds "
                "JSON rather than a Delta table, the Scenario B dossier mixes 10:00 and 13:15 cutoffs and must be "
                "split before handoff, EPM/ICE/ECE smoke checks are shallow and read local HEAD rather than pinned "
                "commits, and closure awaits WP-8A over persistent WP-5 Delta tables plus separate-bucket R2 upload."
            ),
        },
        {
            "id": "DEV-R5-04",
            "scope": "WP-5 / WP-6",
            "severity": "EXECUTION_ENVELOPE",
            "description": (
                "Scenario A (evaluations/scenario_a_slice.py, carrying qualification_verdict=DRAFT) and Scenario B "
                "(evaluations/scenario_b_slice.py) run as deterministic in-process vertical slices over merged "
                "WP-1..WP-5B modules, complemented by separately executed live local Docker Compose drills for "
                "PostgreSQL 17.12, MySQL 8.4.13, Neo4j 5.26.33 vs @relate/relate-wasm 1.4.0, Mosquitto, NATS "
                "JetStream, OTel Collector, and live Cloudflare R2. Per ADR-0066 Condition 6, Scenario A and B "
                "have not run end to end through live Compose stores and R2; closing R5 requires either running "
                "them there or an owner ADR accepting the in-process envelope."
            ),
        },
        {
            "id": "DEV-R5-05",
            "scope": "Upstream adapters & WP-7",
            "severity": "EXPECTED_PROVISIONAL_CEILING",
            "description": (
                "All four upstream adapters (EPM, ICE, EDI, ECE) remain PROVISIONAL_COMMIT_PIN (ADR-0042), "
                "capping Slice 1 at QUALIFIED_PROVISIONAL (VERIFY-001 §3). WP-7 and ds-business-process/1.0 "
                "ontology binding remain held untouched per ADR-0064 Decision 5."
            ),
        },
        {
            "id": "DEV-R5-06",
            "scope": "WP-5 / WP-6 unrun adverse and shift cases",
            "severity": "UNEXERCISED_PLAN_CASES",
            "description": (
                "Per ADR-0066 Condition 3, the in-process Scenario A and B slices do not exercise four PPC-PLAN-001 "
                "items (WP-5 task 2-3, WP-6 task 2): (1) no test for missing EDI adoption or unavailable downstream "
                "finance, (2) the 6-hour shift baseline is not run (Scenario A runs a 70-minute shift plus 08:40 "
                "checkpoint and child-24k fork), (3) Crash Point 2 is exercised only in the separate WP-4B drill "
                "(evaluations/wp4b_live_chaos_drill.py), and (4) Scenario A duplicate delivery has no crash injection."
            ),
        },
    ]

    scenario_a_passed = _evaluate_scenario_a_gate(scenario_a_evidence)
    scenario_b_passed = _evaluate_scenario_b_gate(scenario_b_evidence)
    wp8a_exit_str = str(bool(wp8a["wp8a_exit_criterion_met"])).lower()

    all_internal_r5_passed = (
        bool(po12a["all_holdout_gates_pass"])
        and scenario_a_passed
        and scenario_b_passed
        and wp4b["neo4j_rebuild_and_sem_ot_08_parity"]["relate_wasm_node_parity_status"] == "EXECUTED_MATCH"
        and bool(wp4b["neo4j_rebuild_and_sem_ot_08_parity"]["parity_exact"])
        and bundle_manifest["leak_audit"]["status"] == "PASSED"
        and int(bundle_manifest["leak_audit"]["hidden_fields_found_in_observable"]) == 0
    )

    run_evidence: dict[str, Any] = {
        "schema_version": "1.0.0",
        "run_id": run_id,
        "case_id": "R5-SLICE1-WP5-WP5B-WP6",
        "qualification_envelope": QUALIFICATION_ENVELOPE,
        "r5_gate_closed": False,
        "status": "PASSED_INTERNAL_R5_CHECKS" if all_internal_r5_passed else "FAILED",
        "provenance_class": "DERIVED",
        "fixture_digest": fixture_digest,
        "branch_id": DEFAULT_BRANCH_ID,
        "upstream_release_pins": pins,
        "environment": {
            "python_version": platform.python_version(),
            "platform": platform.platform(),
            "numpy_version": np.__version__,
            "hosting_target": "local-mac-docker-compose-adr-0062",
            "live_stack_versions": wp4b["runtime_versions"],
            "duckdb_version": wp8a["runtime_versions"]["duckdb_version"],
        },
        "code_config_model_digests": code_config_model_digests,
        "command": (
            "uv run --no-project --with deltalake --with duckdb --with pyarrow --with pyomo "
            "--with highspy --with numpy --with pyyaml --with jsonschema "
            "python3 -m evaluations.wp8b_and_r5_qualification --reuse-wp8b-artifacts"
        ),
        "decision_timestamp_utc": ts,
        "actual_output": actual_output,
        "logs": {
            "scenario_a_slice": "PASSED" if scenario_a_passed else "FAILED",
            "scenario_b_slice": "PASSED" if scenario_b_passed else "FAILED",
            "wp1_po12a_adr0062_benchmark": "PASSED" if po12a["all_holdout_gates_pass"] else "FAILED",
            "wp5b_live_neo4j_vs_relate_wasm_parity": wp4b["neo4j_rebuild_and_sem_ot_08_parity"][
                "relate_wasm_node_parity_status"
            ],
            "wp8b_bundle_schema_and_leak_audit": bundle_manifest["leak_audit"]["status"],
            "wp8b_sister_repo_readonly_smoke": (
                "PASSED"
                if (sister_repo_smoke is not None and sister_repo_smoke["all_sister_repo_smoke_checks_passed"])
                else "NOT_RUN"
            ),
            "wp4b_r4_live_r2_drill": wp4b["r4_gate_status"],
            "wp8a_databricks_fixture_parity": f"{wp8a['status']} (wp8a_exit_criterion_met={wp8a_exit_str})",
        },
        "deviations": deviations,
        "reviewer": {
            "name": reviewer_name,
            "authority_adr": "ADR-0064",
            "ruling_adr": "ADR-0066",
            "scope": (
                "R5 (WP-5, WP-5B, WP-6) QUALIFIED_PROVISIONAL RunEvidence review for the in-process plus "
                "separate live-drills envelope only; R4 sign-off remains with Hamid Adesokan"
            ),
            "review_record_path": reviewer_record_path,
        },
        "decision": reviewer_decision,
    }
    run_evidence["evidence_sha256"] = _canonical_sha256(run_evidence)
    return run_evidence


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build a decision draft or replay archived Slice 1 evidence offline.")
    parser.add_argument("--reuse-wp8b-artifacts", action="store_true")
    parser.add_argument("--r5-out", type=Path)
    parser.add_argument("--projects-root", type=Path, default=None)
    parser.add_argument("--bundle-out", type=Path, help="Local multi-scenario manifest only")
    parser.add_argument("--decision-out", type=Path, help="Write only the 08:16 Planner file to a new path")
    parser.add_argument("--smoke-out", type=Path)
    args = parser.parse_args(argv)
    if args.reuse_wp8b_artifacts:
        if args.projects_root or args.smoke_out or args.decision_out or args.bundle_out:
            parser.error("Use the recorded Slice 1 manifest and smoke checks for offline replay")
        root = REPO_ROOT / "fixtures" / "golden"
        archive = json.loads((root / "wp8b_world_export_bundle_v1_manifest.json").read_bytes())
        smoke, _ = _verify_committed_evidence_sha256(root / "wp8b_sister_repo_smoke_evidence.json")
        verify_replay_inputs(archive, smoke, DEFAULT_BUNDLE_ID)
        replay = build_r5_slice1_run_evidence(
            bundle_manifest=archive, sister_repo_smoke=smoke,
            scenario_a_evidence=run_scenario_a_walkthrough(), scenario_b_evidence=run_scenario_b_walkthrough(),
        )
        if args.r5_out:
            write_local_draft(args.r5_out, _canonical_json_bytes(replay))
        print(json.dumps({"bundle_id": DEFAULT_BUNDLE_ID, "mode": "OFFLINE_REPLAY",
                          "r5_status": replay["status"], "r5_gate_closed": replay["r5_gate_closed"]}))
        return 0 if replay["status"] == "PASSED_INTERNAL_R5_CHECKS" else 1
    if args.r5_out:
        parser.error("Use --reuse-wp8b-artifacts for R5 replay")
    if args.decision_out:
        if args.bundle_out or args.smoke_out or args.projects_root:
            parser.error("Use --decision-out alone")
        write_local_draft(args.decision_out, issued_decision_bytes(DEFAULT_EVIDENCE))
        return 0
    if args.smoke_out and not args.projects_root:
        parser.error("--smoke-out requires --projects-root")
    bundle, obs, _, _ = assemble_slice1_world_export_bundle()
    select_scenario_a_decision(bundle, obs, expected_bundle=SLICE_DRAFT)
    if args.projects_root:
        report = run_sister_repo_readonly_smoke_checks(
            projects_root=args.projects_root.resolve(), bundle_manifest=bundle, observable_payloads=obs,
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


if __name__ == "__main__":
    raise SystemExit(main())
