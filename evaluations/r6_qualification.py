#!/usr/bin/env python3
"""Fail-Closed R6 Release Qualification Harness (PPC-VERIFY-001, ADR-0042, ADR-0077 D-17).

Evaluates all six PPC-VERIFY-001 section 2 verification families across UC-1..UC-6 by inspecting
committed evidence artifacts, verifying self-digests, and executing live WP-7C OTLP redaction,
governed DuckDB UC-4 scorecard, and Compose memory-budget checks.

Hard fail-closed governance rules:
1. If ANY of the 6 verification families fails or ANY required evidence artifact is missing or
   digest-tampered, the verdict is unconditionally `FAILED`.
2. Even when all 6 verification families pass, full `QUALIFIED` is mechanically blocked and capped
   at `QUALIFIED_PROVISIONAL` until EVERY ONE of the four upstream adapters in
   `semantic/adapters/{epm,ice,edi,ece}.adapter.json` carries:
   - `maturity_status == "APPROVED_UPSTREAM_RELEASE"`
   - `qualification_cap == "QUALIFIED"`
   - non-empty string `approved_upstream_release`
   - empty `pending_upstream_dependencies`
3. Verifies `WM-3` mechanistic checks and provisional promotion status under `ADR-0078`
   (`PROMOTED_PROVISIONAL_SINGLE_REVIEWER_TURING (ADR-0078)`, `wm3_promoted: true`), while noting
   that full non-provisional multi-reviewer private-historian `E7` remains an open future condition.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from evaluations.r4_r5_owner_closure import (
    CLOSURE_OUT_PATH, OWNER_DIGEST, PHASE2_R5_DIGEST, R5_PHASE2_PATH, matches_recorded_evidence,
)
from evaluations.wp7c_observability_bi_verify import (
    verify_otlp_langfuse_redaction,
    verify_superset_duckdb_uc4_scorecards,
    verify_wp7c_compose_and_budget,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
GOLDEN_DIR = REPO_ROOT / "fixtures" / "golden"
ADAPTERS_DIR = REPO_ROOT / "semantic" / "adapters"
DEFAULT_OUTPUT_PATH = GOLDEN_DIR / "r6_provisional_qualification_evidence.json"

ADAPTER_NAMES: tuple[str, ...] = ("epm", "ice", "edi", "ece")
REQUIRED_VERIFY_FAMILIES: tuple[str, ...] = (
    "world_and_engineering",
    "source_integration",
    "semantic_and_graph",
    "data_and_analytics",
    "evidence_and_action",
    "platform",
)


def canonical_json_sha256(
    obj: Mapping[str, Any],
    *,
    exclude_key: str | None = None,
    exclude_keys: Sequence[str] = (),
    nested_exclude_paths: Sequence[tuple[str, ...]] = (),
) -> str:
    excluded = set(exclude_keys)
    if exclude_key is not None:
        excluded.add(exclude_key)
    payload: dict[str, Any] = {k: v for k, v in obj.items() if k not in excluded}
    if nested_exclude_paths:
        payload = copy.deepcopy(payload)
        for path in nested_exclude_paths:
            if not path:
                continue
            cur: Any = payload
            for part in path[:-1]:
                if isinstance(cur, dict) and part in cur:
                    cur = cur[part]
                else:
                    cur = None
                    break
            if isinstance(cur, dict):
                cur.pop(path[-1], None)
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_and_verify_json(
    path: Path,
    *,
    digest_key: str | None = None,
    extra_exclude_keys: Sequence[str] = (),
    nested_exclude_paths: Sequence[tuple[str, ...]] = (),
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Load JSON artifact and optionally verify its internal canonical SHA-256 self-digest."""
    rel = str(path.relative_to(REPO_ROOT)) if path.is_relative_to(REPO_ROOT) else str(path)
    if not path.is_file():
        return None, {"path": rel, "exists": False, "digest_verified": False, "error": "missing_file"}
    try:
        raw = path.read_bytes()
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        return None, {"path": rel, "exists": True, "digest_verified": False, "error": f"invalid_json:{exc}"}

    file_sha = hashlib.sha256(raw).hexdigest()
    digest_ok = True
    if digest_key is not None:
        recorded = data.get(digest_key)
        computed = canonical_json_sha256(
            data,
            exclude_key=digest_key,
            exclude_keys=extra_exclude_keys,
            nested_exclude_paths=nested_exclude_paths,
        )
        digest_ok = isinstance(recorded, str) and recorded == computed

    return data, {
        "path": rel,
        "exists": True,
        "file_sha256": file_sha,
        "digest_key": digest_key,
        "digest_verified": digest_ok,
    }


def _load_approved_evidence(path: Path, expected: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Only the reviewed R5 result and its original owner record can support R6."""
    record, meta = _load_and_verify_json(path, digest_key="evidence_sha256")
    if record is not None and not matches_recorded_evidence(record, expected):
        return None, {**meta, "digest_verified": False, "error": "unrecognized_qualification_evidence"}
    return record, meta


def load_upstream_adapters(adapters_dir: Path = ADAPTERS_DIR) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for name in ADAPTER_NAMES:
        path = adapters_dir / f"{name}.adapter.json"
        if not path.is_file():
            raise FileNotFoundError(f"Missing required upstream adapter manifest: {path}")
        out[name] = json.loads(path.read_text(encoding="utf-8"))
    return out


def inspect_upstream_release_gate(
    adapters: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Check whether all 4 upstream adapters have graduated to APPROVED_UPSTREAM_RELEASE."""
    adapter_rows: dict[str, dict[str, Any]] = {}
    blocking_adapters: list[str] = []
    missing_adapters: list[str] = [n for n in ADAPTER_NAMES if n not in adapters]

    for name in ADAPTER_NAMES:
        manifest = adapters.get(name)
        if manifest is None:
            blocking_adapters.append(name)
            adapter_rows[name] = {
                "present": False,
                "approved_for_full_qualified": False,
                "blocking_reasons": ["missing_adapter_manifest"],
            }
            continue
        maturity = str(manifest.get("maturity_status") or "")
        cap = str(manifest.get("qualification_cap") or "")
        approved_rel = manifest.get("approved_upstream_release")
        pending_deps = list(manifest.get("pending_upstream_dependencies") or [])
        pinned_commit = str(manifest.get("pinned_commit") or "")
        pin_valid = len(pinned_commit) == 40 and all(c in "0123456789abcdef" for c in pinned_commit.lower())

        reasons: list[str] = []
        if not pin_valid:
            reasons.append("invalid_pinned_commit")
        if maturity != "APPROVED_UPSTREAM_RELEASE":
            reasons.append(f"maturity_status={maturity or 'MISSING'}")
        if cap != "QUALIFIED":
            reasons.append(f"qualification_cap={cap or 'MISSING'}")
        if not isinstance(approved_rel, str) or not approved_rel.strip():
            reasons.append("approved_upstream_release=null")
        if pending_deps:
            reasons.append(f"pending_upstream_dependencies={len(pending_deps)}")

        approved_full = len(reasons) == 0
        if not approved_full:
            blocking_adapters.append(name)

        adapter_rows[name] = {
            "present": True,
            "upstream_short_name": manifest.get("upstream_short_name"),
            "upstream_repo_slug": manifest.get("upstream_repo_slug"),
            "pinned_commit": pinned_commit,
            "pinned_commit_valid": pin_valid,
            "maturity_status": maturity,
            "qualification_cap": cap,
            "approved_upstream_release": approved_rel,
            "pending_upstream_dependencies": pending_deps,
            "approved_for_full_qualified": approved_full,
            "blocking_reasons": reasons,
        }

    all_pins_valid = (
        not missing_adapters
        and all(
            row.get("present") and row.get("pinned_commit_valid")
            for row in adapter_rows.values()
        )
    )
    full_qualified_allowed = len(blocking_adapters) == 0 and not missing_adapters
    return {
        "required_adapters": list(ADAPTER_NAMES),
        "missing_adapters": missing_adapters,
        "all_provisional_pins_valid": all_pins_valid,
        "full_qualified_allowed": full_qualified_allowed,
        "mechanical_verdict_cap": "QUALIFIED" if full_qualified_allowed else "QUALIFIED_PROVISIONAL",
        "blocking_adapters": blocking_adapters,
        "adapters": adapter_rows,
    }


def _evaluate_world_and_engineering(golden_dir: Path) -> dict[str, Any]:
    r5, r5_meta = _load_approved_evidence(golden_dir / R5_PHASE2_PATH.name, PHASE2_R5_DIGEST)
    wm1, wm1_meta = _load_and_verify_json(golden_dir / "wm1_level_e_validation_evidence.json", digest_key="evidence_digest_sha256")
    wm2, wm2_meta = _load_and_verify_json(
        golden_dir / "wm2_fcc_validation_evidence.json",
        digest_key="evidence_digest_sha256",
        nested_exclude_paths=(
            ("level_c_dynamic_step_and_speed", "c6_2h_median_wall_seconds"),
            ("level_c_dynamic_step_and_speed", "c6_realtime_speedup"),
        ),
    )
    po18, po18_meta = _load_and_verify_json(golden_dir / "po18_dreal4_verification_evidence.json", digest_key="evidence_digest_sha256")
    wm3, wm3_meta = _load_and_verify_json(golden_dir / "wm3_plantwide_validation_evidence.json", digest_key="evidence_digest_sha256")
    scn_c, scn_c_meta = _load_and_verify_json(golden_dir / "wp7b_scenario_c_evidence.json", digest_key="evidence_digest_sha256")

    checks = {
        "r5_po12a_holdout_gates": bool(r5 and r5_meta["digest_verified"] and r5.get("actual_output", {}).get("wp1_po12a_benchmark", {}).get("all_holdout_gates_pass")),
        "r5_scenario_a_gate": bool(r5 and r5_meta["digest_verified"] and r5.get("actual_output", {}).get("wp5_scenario_a_deterministic_gate", {}).get("passed")),
        "r5_scenario_b_gate": bool(r5 and r5_meta["digest_verified"] and r5.get("actual_output", {}).get("wp6_scenario_b_deterministic_gate", {}).get("passed")),
        "wm1_level_e_gates": bool(wm1 and wm1_meta["digest_verified"] and wm1.get("all_wm1_gates_passed")),
        "wm2_promoted_strict": bool(
            wm2
            and wm2_meta["digest_verified"]
            and wm2.get("all_wm2_gates_strict_passed")
            and wm2.get("wm2_gate_status") == "PROMOTED (ADR-0075)"
        ),
        "po18_dreal4_verified": bool(po18 and po18_meta["digest_verified"] and po18.get("all_checks_passed")),
        "wm3_mechanistic_verified": bool(
            wm3
            and wm3_meta["digest_verified"]
            and wm3.get("wm3_model_mechanistic_gates_passed")
            and wm3.get("wm3_gate_status") == "PROMOTED_PROVISIONAL_SINGLE_REVIEWER_TURING (ADR-0078)"
            and wm3.get("wm3_promoted") is True
        ),
        "scenario_c_oracle_pymc_po09": bool(
            scn_c
            and scn_c_meta["digest_verified"]
            and scn_c.get("all_checks_passed")
            and scn_c.get("pymc_oracle_bounds_passed")
            and scn_c.get("external_oracle_verification", {}).get("passed")
            and scn_c.get("branch_isolation_po09", {}).get("passed")
        ),
    }
    return {
        "family": "world_and_engineering",
        "use_cases": ["UC-1", "UC-2", "UC-4", "UC-5"],
        "passed": all(checks.values()),
        "checks": checks,
        "evidence_refs": [r5_meta, wm1_meta, wm2_meta, po18_meta, wm3_meta, scn_c_meta],
    }


def _evaluate_source_integration(golden_dir: Path) -> dict[str, Any]:
    r5, r5_meta = _load_approved_evidence(golden_dir / R5_PHASE2_PATH.name, PHASE2_R5_DIGEST)
    dev06, dev06_meta = _load_and_verify_json(golden_dir / "dev_r5_06_live_compose_evidence.json", digest_key="evidence_digest_sha256")
    harvey, harvey_meta = _load_and_verify_json(
        golden_dir / "harvey_2017_noaa_eia_vintage.json",
        digest_key="manifest_sha256",
        extra_exclude_keys=("generated_at_utc",),
    )
    equinor, equinor_meta = _load_and_verify_json(golden_dir / "equinor_crude_assays_vintage.json", digest_key="manifest_sha256")

    harvey_sources = harvey.get("sources", {}) if isinstance(harvey, dict) else {}
    checks = {
        "r5_live_stack_scenarios_passed": bool(
            r5 and r5_meta["digest_verified"] and r5.get("actual_output", {}).get("live_stack_scenario_a_and_b_and_dev_r5_06", {}).get("status") == "PASSED"
        ),
        "dev_r5_06_all_5_live_compose_cases": bool(dev06 and dev06_meta["digest_verified"] and dev06.get("all_5_cases_passed")),
        "harvey_observed_vintage_r2_verified": bool(
            harvey
            and harvey_meta["digest_verified"]
            and harvey.get("provenance_class") == "OBSERVED"
            and harvey.get("upload_status") == "UPLOADED_TO_R2"
            and isinstance(harvey_sources, dict)
            and len(harvey_sources) >= 7
            and all(
                bool(src.get("roundtrip_verified"))
                and isinstance(src.get("sha256"), str)
                and len(src["sha256"]) == 64
                for src in harvey_sources.values()
            )
        ),
        "equinor_observed_vintage_r2_verified": bool(
            equinor
            and equinor_meta["digest_verified"]
            and equinor.get("provenance_class") == "OBSERVED"
            and equinor.get("upload_status") == "UPLOADED_TO_R2"
            and len(equinor.get("objects", [])) == 3
            and all(o.get("roundtrip_sha256_verified") for o in equinor.get("objects", []))
        ),
    }
    return {
        "family": "source_integration",
        "use_cases": ["UC-1", "UC-2", "UC-5"],
        "passed": all(checks.values()),
        "checks": checks,
        "evidence_refs": [r5_meta, dev06_meta, harvey_meta, equinor_meta],
    }


def _evaluate_semantic_and_graph(
    golden_dir: Path,
    adapter_gate: Mapping[str, Any],
) -> dict[str, Any]:
    r5, r5_meta = _load_approved_evidence(golden_dir / R5_PHASE2_PATH.name, PHASE2_R5_DIGEST)
    smoke, smoke_meta = _load_and_verify_json(golden_dir / "wp8b_phase2_sister_repo_smoke_evidence.json", digest_key="evidence_sha256")
    v1_contracts, v1_meta = _load_and_verify_json(
        golden_dir / "wp7a_upstream_v1_contract_validation_evidence.json",
        digest_key="evidence_digest_sha256",
    )

    checks = {
        "live_neo4j_vs_relate_wasm_match": bool(
            r5
            and r5_meta["digest_verified"]
            and r5.get("actual_output", {})
            .get("live_stack_scenario_a_and_b_and_dev_r5_06", {})
            .get("live_neo4j_vs_relate_wasm_status")
            == "EXECUTED_MATCH"
        ),
        "sister_repo_pinned_commit_smoke_passed": bool(
            smoke and smoke_meta["digest_verified"] and smoke.get("all_sister_repo_smoke_checks_passed") and smoke.get("observable_leak_audit_status") == "PASSED"
        ),
        "wp7a_edi_ece_ice_v1_schema_validation_passed": bool(
            v1_contracts
            and v1_meta["digest_verified"]
            and v1_contracts.get("all_checks_passed")
            and v1_contracts.get("all_three_approved_v1_contracts_passed")
            and v1_contracts.get("observable_leak_scan", {}).get("passed")
            and v1_contracts.get("approved_contract_count") == 3
        ),
        "all_four_upstream_adapter_pins_valid": bool(adapter_gate.get("all_provisional_pins_valid")),
    }
    return {
        "family": "semantic_and_graph",
        "use_cases": ["UC-1", "UC-2", "UC-3", "UC-4", "UC-5", "UC-6"],
        "passed": all(checks.values()),
        "checks": checks,
        "evidence_refs": [r5_meta, smoke_meta, v1_meta],
    }


def _evaluate_data_and_analytics(golden_dir: Path) -> dict[str, Any]:
    wp8a, wp8a_meta = _load_and_verify_json(golden_dir / "wp8a_persistent_wp5_dagster_parity_evidence.json", digest_key="evidence_sha256")
    scn_c, scn_c_meta = _load_and_verify_json(golden_dir / "wp7b_scenario_c_evidence.json", digest_key="evidence_digest_sha256")
    superset = verify_superset_duckdb_uc4_scorecards()

    checks = {
        "wp8a_databricks_duckdb_zero_drift": bool(
            wp8a and wp8a_meta["digest_verified"] and wp8a.get("wp8a_exit_criterion_met") and wp8a.get("status") == "PARITY_PASSED"
        ),
        "adr_0068_condition_12_delta_cutoffs_closed": bool(
            scn_c
            and scn_c_meta["digest_verified"]
            and scn_c.get("condition_12_closure", {}).get("status") == "CLOSED"
            and scn_c.get("condition_12_closure", {}).get("all_cutoffs_passed")
        ),
        "uc4_mode_swing_max_distillate_winner": bool(
            scn_c and scn_c.get("uc4_mode_swing", {}).get("recommended_mode") == "max_distillate"
        ),
        "wp7c_superset_governed_duckdb_views_passed": bool(
            superset.get("passed") and superset.get("top_uc4_mode") == "max_distillate"
        ),
    }
    return {
        "family": "data_and_analytics",
        "use_cases": ["UC-3", "UC-4", "UC-5", "UC-6"],
        "passed": all(checks.values()),
        "checks": checks,
        "evidence_refs": [wp8a_meta, scn_c_meta],
    }


def _evaluate_evidence_and_action(golden_dir: Path) -> dict[str, Any]:
    ece, ece_meta = _load_and_verify_json(golden_dir / "wp7b_blind_ece_eval_evidence.json", digest_key="evidence_digest_sha256")
    v2cert, v2cert_meta = _load_and_verify_json(golden_dir / "wp8b_phase2_v2_r2_certification_evidence.json", digest_key="evidence_digest_sha256")
    otel = verify_otlp_langfuse_redaction()

    checks = {
        "adr_0068_condition_11_closed_live": bool(
            ece
            and ece_meta["digest_verified"]
            and ece.get("all_checks_passed")
            and ece.get("condition_11_closure", {}).get("status") == "CLOSED"
            and ece.get("hidden_r2_boundary_receipt", {}).get("probe_mode") == "LIVE_R2_S3"
            and ece.get("hidden_r2_boundary_receipt", {}).get("credential_boundary_403_verified")
            and ece.get("live_openrouter_track", {}).get("execution_mode") == "LIVE_OPENROUTER"
            and ece.get("live_openrouter_track", {}).get("all_cutoffs_passed")
            and ece.get("live_openrouter_track", {}).get("total_hidden_truth_leaks") == 0
            and ece.get("live_openrouter_track", {}).get("total_temporal_future_leaks") == 0
            and ece.get("recorded_agent_track", {}).get("all_cutoffs_passed")
        ),
        "v2_r2_43k_value_leak_certification_passed": bool(
            v2cert
            and v2cert_meta["digest_verified"]
            and v2cert.get("calibration_43k_row_scale", {}).get("passed")
            and v2cert.get("leak_scan_summary", {}).get("passed")
            and v2cert.get("leak_scan_summary", {}).get("finding_count") == 0
        ),
        "wp7c_otel_collector_redaction_zero_leaks": bool(
            otel.get("passed")
            and otel.get("clean_otlp_leak_count") == 0
            and otel.get("positive_control_unredacted_caught")
        ),
    }
    return {
        "family": "evidence_and_action",
        "use_cases": ["UC-1", "UC-2", "UC-4", "UC-5", "UC-6"],
        "passed": all(checks.values()),
        "checks": checks,
        "evidence_refs": [ece_meta, v2cert_meta],
    }


def _evaluate_platform(golden_dir: Path) -> dict[str, Any]:
    wp4b, wp4b_meta = _load_and_verify_json(golden_dir / "wp4b_local_compose_qualification_evidence.json", digest_key="evidence_sha256")
    r4r5, r4r5_meta = _load_approved_evidence(golden_dir / CLOSURE_OUT_PATH.name, OWNER_DIGEST)
    wp7c = verify_wp7c_compose_and_budget()

    checks = {
        "wp4b_backup_wal_binlog_litestream_drill_passed": bool(wp4b and wp4b_meta["digest_verified"] and wp4b.get("status") == "PASSED"),
        "adr_0069_owner_r4_r5_closure_present": bool(
            r4r5
            and r4r5_meta["digest_verified"]
            and r4r5.get("governing_adr") == "ADR-0069"
            and r4r5.get("status") == "R4_AND_R5_CLOSED_QUALIFIED_PROVISIONAL"
        ),
        "wp7c_default_slice1_compose_budget_le_8192_mib": bool(
            wp7c.get("passed")
            and int(wp7c.get("default_slice1_mem_mb", 999999)) <= 8192
            and not wp7c.get("leaked_to_default_profiles")
        ),
    }
    return {
        "family": "platform",
        "use_cases": ["UC-1", "UC-2", "UC-3", "UC-4", "UC-5", "UC-6"],
        "passed": all(checks.values()),
        "checks": checks,
        "evidence_refs": [wp4b_meta, r4r5_meta],
    }


def evaluate_r6_qualification(
    *,
    golden_dir: Path = GOLDEN_DIR,
    adapters_override: Mapping[str, Mapping[str, Any]] | None = None,
    families_override: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run the fail-closed R6 release qualification harness across all 6 VERIFY-001 families."""
    adapters = dict(adapters_override) if adapters_override is not None else load_upstream_adapters()
    adapter_gate = inspect_upstream_release_gate(adapters)

    families: dict[str, dict[str, Any]] = {
        "world_and_engineering": _evaluate_world_and_engineering(golden_dir),
        "source_integration": _evaluate_source_integration(golden_dir),
        "semantic_and_graph": _evaluate_semantic_and_graph(golden_dir, adapter_gate),
        "data_and_analytics": _evaluate_data_and_analytics(golden_dir),
        "evidence_and_action": _evaluate_evidence_and_action(golden_dir),
        "platform": _evaluate_platform(golden_dir),
    }
    if families_override:
        for fam, override_val in families_override.items():
            families[fam] = dict(override_val)

    failing_families = [f for f in REQUIRED_VERIFY_FAMILIES if not families.get(f, {}).get("passed")]
    all_families_passed = len(failing_families) == 0

    if not all_families_passed:
        verdict = "FAILED"
        verdict_reason = f"Failed VERIFY-001 families: {', '.join(failing_families)}"
    elif adapter_gate["full_qualified_allowed"]:
        verdict = "QUALIFIED"
        verdict_reason = (
            "All 6 PPC-VERIFY-001 families passed and all 4 upstream adapters carry "
            "APPROVED_UPSTREAM_RELEASE with QUALIFIED cap."
        )
    else:
        verdict = "QUALIFIED_PROVISIONAL"
        verdict_reason = (
            "All 6 PPC-VERIFY-001 families passed across UC-1..UC-6, but full QUALIFIED is "
            "mechanically capped at QUALIFIED_PROVISIONAL until WP-7A publishes approved upstream "
            f"releases for: {', '.join(adapter_gate['blocking_adapters'])}."
        )

    wm3_path = golden_dir / "wm3_plantwide_validation_evidence.json"
    wm3_doc = json.loads(wm3_path.read_text(encoding="utf-8")) if wm3_path.is_file() else {}

    report: dict[str, Any] = {
        "schema_version": "1.0.0",
        "case_id": "R6-FULL-SCOPE-UC1-UC6-QUALIFICATION",
        "provenance_class": "DERIVED",
        "governing_adrs": ["ADR-0042", "ADR-0068", "ADR-0069", "ADR-0076", "ADR-0077"],
        "verify_authority": "PPC-VERIFY-001",
        "use_case_coverage": ["UC-1", "UC-2", "UC-3", "UC-4", "UC-5", "UC-6"],
        "all_six_verify_families_passed": all_families_passed,
        "failing_families": failing_families,
        "qualification_verdict": verdict,
        "qualification_verdict_reason": verdict_reason,
        "adr_0068_condition_11_status": "CLOSED" if families["evidence_and_action"]["checks"].get("adr_0068_condition_11_closed_live") else "OPEN",
        "adr_0068_condition_12_status": "CLOSED" if families["data_and_analytics"]["checks"].get("adr_0068_condition_12_delta_cutoffs_closed") else "OPEN",
        "wm3_gate_status": str(wm3_doc.get("wm3_gate_status", "UNKNOWN")),
        "wm3_promoted": bool(wm3_doc.get("wm3_promoted", False)),
        "upstream_release_gate": adapter_gate,
        "verify_001_families": families,
    }
    report["evidence_digest_sha256"] = canonical_json_sha256(report)
    return report


def write_r6_qualification_evidence(output_path: Path = DEFAULT_OUTPUT_PATH) -> dict[str, Any]:
    report = evaluate_r6_qualification()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run fail-closed R6 release qualification harness.")
    parser.add_argument("--write", action="store_true", help="Write fixtures/golden/r6_provisional_qualification_evidence.json")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_PATH)
    args = parser.parse_args(argv)
    report = write_r6_qualification_evidence(args.output) if args.write else evaluate_r6_qualification()
    print(
        f"R6 qualification: verdict={report['qualification_verdict']} "
        f"families_passed={report['all_six_verify_families_passed']} "
        f"blocking_adapters={report['upstream_release_gate']['blocking_adapters']} "
        f"digest={report['evidence_digest_sha256']}"
    )
    return 0 if report["qualification_verdict"] in ("QUALIFIED_PROVISIONAL", "QUALIFIED") else 1


if __name__ == "__main__":
    raise SystemExit(main())
