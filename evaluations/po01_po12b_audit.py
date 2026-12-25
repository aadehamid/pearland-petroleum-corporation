#!/usr/bin/env python3
"""Rebuild the archived proof audit and check current inputs separately.

ADR-0078 records the owner's November 30 decision. The December 1 archive
records a later regeneration. Subsequent input changes carry no new sign-off
or claim of test execution.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
REVIEW_004_PATH = (
    REPO_ROOT
    / "docs"
    / "enterprise-architecture"
    / "independent-review"
    / "PPC-REVIEW-004_Proof_Obligation_and_Validation_Register.md"
)
ARCHIVED_REVISION = "6d10d23a5de6245649d8f0a3f47ede8a120b9794"
CURRENT_INPUTS = REPO_ROOT / "verification" / "changed_proof_inputs.json"
DEFAULT_OUTPUT_PATH = REPO_ROOT / "fixtures" / "golden" / "po01_po12b_verification_audit.json"

TARGET_PO_IDS: tuple[str, ...] = (
    "PO-01",
    "PO-02",
    "PO-03",
    "PO-04",
    "PO-05",
    "PO-06",
    "PO-07",
    "PO-08",
    "PO-09",
    "PO-10",
    "PO-11",
    "PO-12b",
)

# Concrete repo evidence inventory for each planned obligation (verified on disk via SHA-256 & symbol inspection)
PO_EVIDENCE_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "po_id": "PO-01",
        "title": "Continuous tank working bounds (no intermediate overflow/underflow)",
        "assurance_layers": ["Quint (Apalache)", "Z3 QF_LRA", "Hypothesis", "WorldKernel analytical split"],
        "ci_enforced_in": ["scripts/check_quint.sh", "scripts/check.sh"],
        "artifacts": [
            {
                "path": "verification/quint/po01_tank_bounds.qnt",
                "symbols": ["safety_all"],
            },
            {
                "path": "verification/z3/test_proof_obligations.py",
                "symbols": [
                    "test_po01_z3_proves_unsplit_endpoint_hides_intermediate_overflow_and_exact_tstar",
                    "test_po01_po02_tank_step_never_escapes_bounds_and_conserves_mass",
                ],
            },
            {
                "path": "tests/test_world_kernel.py",
                "symbols": ["test_eq01_and_eq02_t125_baseline_and_intermediate_overflow_split"],
            },
        ],
    },
    {
        "po_id": "PO-02",
        "title": "Plant-wide mass, element, and transfer conservation",
        "assurance_layers": [
            "Hypothesis (300-example control-volume conservation)",
            "Analytical oracle",
            "WorldKernel control-volume balance",
        ],
        "ci_enforced_in": ["scripts/check.sh"],
        "artifacts": [
            {
                "path": "verification/z3/test_proof_obligations.py",
                "symbols": ["test_po01_po02_tank_step_never_escapes_bounds_and_conserves_mass"],
            },
            {
                "path": "tests/test_world_kernel.py",
                "symbols": [
                    "test_eq01_and_eq02_t125_baseline_and_intermediate_overflow_split",
                    "test_coupled_plant_snapshot_and_eng_v07_benchmark_transparency",
                ],
            },
        ],
    },
    {
        "po_id": "PO-03",
        "title": "No duplicate physical or analytical effect on retry or two-stage crash",
        "assurance_layers": ["Quint (Apalache)", "Atomic outbox/inbox & Delta idempotency tests"],
        "ci_enforced_in": ["scripts/check_quint.sh", "scripts/check.sh"],
        "artifacts": [
            {
                "path": "verification/quint/po03_idempotency.qnt",
                "symbols": ["safety_all"],
            },
            {
                "path": "tests/test_wp2_integration.py",
                "symbols": ["test_po03_atomic_outbox_crash_points_1_and_2_conflicts_and_reordering"],
            },
            {
                "path": "tests/test_wp3_lakehouse_semantic_evidence.py",
                "symbols": ["test_delta_rs_idempotent_write_duckdb_readonly_and_t100_release_manifest"],
            },
        ],
    },
    {
        "po_id": "PO-04",
        "title": "No double allocation of shared hydrogen or utilities",
        "assurance_layers": ["Z3 linear invariant", "SCN-A-H2CONT 75 t/day headroom counterexample"],
        "ci_enforced_in": ["scripts/check.sh"],
        "artifacts": [
            {
                "path": "verification/z3/test_proof_obligations.py",
                "symbols": ["test_po04_z3_proves_shared_h2_no_double_allocation_and_h2cont_counterexample"],
            },
            {
                "path": "tests/test_world_kernel.py",
                "symbols": ["test_eq05_and_eq07_scn_a_t125_and_h2cont_exact_fixtures"],
            },
            {
                "path": "tests/test_wp3a_planning_lp.py",
                "symbols": ["test_infeasible_30001_rejected_and_h2cont_75t_binds"],
            },
        ],
    },
    {
        "po_id": "PO-05",
        "title": "HCU compressor, quench, P_H2, and mass-basis monotonicity",
        "assurance_layers": ["Z3 monotonicity proof", "GPSA Ch. 13 polytropic head equation & EQ-05 fixtures"],
        "ci_enforced_in": ["scripts/check.sh"],
        "artifacts": [
            {
                "path": "verification/z3/test_proof_obligations.py",
                "symbols": ["test_po05_z3_proves_hcu_feed_cap_monotonicity"],
            },
            {
                "path": "tests/test_world_kernel.py",
                "symbols": [
                    "test_eq05_and_eq07_scn_a_t125_and_h2cont_exact_fixtures",
                    "test_eq05_hcu_polytropic_head_gpsa_section13_equation",
                ],
            },
        ],
    },
    {
        "po_id": "PO-06",
        "title": "FCC 4-lump mass/coke/heat closure and air-blower ceiling",
        "assurance_layers": ["Hypothesis positive-CCR closure", "RK4 analytical oracle", "WP-1 calibration bounds"],
        "ci_enforced_in": ["scripts/check.sh"],
        "artifacts": [
            {
                "path": "verification/z3/test_proof_obligations.py",
                "symbols": ["test_po06_fcc_exact_mass_and_sulfur_closure_for_any_ccr"],
            },
            {
                "path": "tests/test_world_kernel.py",
                "symbols": ["test_eq06_fcc_positive_ccr_exact_fixture_and_wp1_calibration_bounds"],
            },
        ],
    },
    {
        "po_id": "PO-07",
        "title": "Blend property validity and quality-hold release gate",
        "assurance_layers": ["Hypothesis Chevron RVP convexity", "Analytical RT-70/sulfur/flash/cloud/cetane oracle"],
        "ci_enforced_in": ["scripts/check.sh"],
        "artifacts": [
            {
                "path": "verification/z3/test_proof_obligations.py",
                "symbols": ["test_po07_chevron_rvp_strictly_convex_above_linear_average"],
            },
            {
                "path": "tests/test_world_kernel.py",
                "symbols": ["test_eq08_blending_fixtures_rvp_rt70_sulfur_flash_cloud_and_gates"],
            },
        ],
    },
    {
        "po_id": "PO-08",
        "title": "Reader-as-of temporal cutoff and zero disclosure",
        "assurance_layers": ["Quint non-interference", "INFO-001 P0/P1/P2 & L1/X1 retraction suite"],
        "ci_enforced_in": ["scripts/check_quint.sh", "scripts/check.sh"],
        "artifacts": [
            {
                "path": "verification/quint/po08_noninterference.qnt",
                "symbols": ["non_interference"],
            },
            {
                "path": "tests/test_wp3_lakehouse_semantic_evidence.py",
                "symbols": ["test_info001_reader_as_of_receipts_grants_ordinals_offsets_and_l1_x1_retraction_cutoff"],
            },
            {
                "path": "fixtures/golden/wp7b_blind_ece_eval_evidence.json",
                "symbols": [],
            },
        ],
    },
    {
        "po_id": "PO-09",
        "title": "Scenario branch isolation and paired RNG invariance",
        "assurance_layers": ["Quint non-interference", "Deterministic replay diff (Scenarios A & C)"],
        "ci_enforced_in": ["scripts/check_quint.sh", "scripts/check.sh"],
        "artifacts": [
            {
                "path": "verification/quint/po09_branch_isolation.qnt",
                "symbols": ["safety_all"],
            },
            {
                "path": "tests/test_world_kernel.py",
                "symbols": [
                    "test_world002_70min_baseline_vs_0840_child_branch_and_isolation",
                    "test_step_refinement_60s_10s_1s_and_dst_23_25_hours_and_paired_rng",
                ],
            },
            {
                "path": "fixtures/golden/wp7b_scenario_c_evidence.json",
                "symbols": [],
            },
        ],
    },
    {
        "po_id": "PO-10",
        "title": "Consequential action exact-payload authorization and idempotency",
        "assurance_layers": ["Quint approval-before-execution", "PolicyGateService negative security battery"],
        "ci_enforced_in": ["scripts/check_quint.sh", "scripts/check.sh"],
        "artifacts": [
            {
                "path": "verification/quint/po10_policy_authorization.qnt",
                "symbols": ["safety_all"],
            },
            {
                "path": "tests/test_wp3b_policy_auth_agent.py",
                "symbols": [
                    "test_po10_policy_gate_negative_security_battery",
                    "test_auth_rbac_ignores_forged_role_header_and_offline_agent_redacts_otel",
                ],
            },
        ],
    },
    {
        "po_id": "PO-11",
        "title": "Numerical convergence and DST calendar parity",
        "assurance_layers": ["Step-refinement convergence (60s/10s/1s)", "America/Chicago 23h/25h DST parity"],
        "ci_enforced_in": ["scripts/check.sh"],
        "artifacts": [
            {
                "path": "tests/test_world_kernel.py",
                "symbols": ["test_step_refinement_60s_10s_1s_and_dst_23_25_hours_and_paired_rng"],
            },
        ],
    },
    {
        "po_id": "PO-12b",
        "title": "Measurable UC-3 Planning LP calibration error (WP-3A exit)",
        "assurance_layers": ["Closed-loop Pyomo+HiGHS LP vs WP-1 WorldKernel backcast"],
        "ci_enforced_in": ["scripts/check.sh"],
        "artifacts": [
            {
                "path": "tests/test_wp3a_planning_lp.py",
                "symbols": [
                    "test_po12b_uc3_backcast_proves_nonzero_lp_calibration_and_closed_loop_feasibility",
                    "test_infeasible_30001_rejected_and_h2cont_75t_binds",
                ],
            },
            {
                "path": "fixtures/golden/wp3a_release_manifest.json",
                "symbols": [],
            },
        ],
    },
)


def canonical_json_sha256(obj: Mapping[str, Any], *, exclude_key: str | None = None) -> str:
    payload = {k: v for k, v in obj.items() if k != exclude_key} if exclude_key else obj
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _outside_fences(text: str) -> list[str]:
    """Blank GFM fenced code blocks while preserving line indices."""
    out: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    for line in text.splitlines():
        if fence_char is None:
            m = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
            if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
                fence_char = m.group(1)[0]
                fence_len = len(m.group(1))
                out.append("")
            else:
                out.append(line)
        else:
            if re.match(rf"^ {{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*$", line):
                fence_char = None
                fence_len = 0
            out.append("")
    return out


def _register_statuses(text: str) -> dict[str, str]:
    """Parse exact Evidence status strings for every PO row in PPC-REVIEW-004."""
    statuses: dict[str, str] = {}
    row_re = re.compile(r"^ {0,3}\|\s*`(PO-\d+[a-z]?)`\s*\|(.+)\|\s*$")
    lines = _outside_fences(text)
    start_idx = next(
        (idx + 1 for idx, line in enumerate(lines) if line.startswith("## 2. Proof-obligation register")),
        None,
    )
    if start_idx is None:
        raise ValueError("Missing section heading: ## 2. Proof-obligation register")
    in_table = False
    table_ended = False
    for line in lines[start_idx:]:
        if line.startswith("## "):
            break
        if re.match(r"^ {0,3}\|", line):
            if table_ended:
                raise ValueError(f"Disconnected table row after blank line in PO register: {line[:80]!r}")
            in_table = True
        elif in_table:
            table_ended = True
            continue
        m = row_re.match(line)
        if not m:
            continue
        po_id = m.group(1)
        cells = [c.strip() for c in m.group(2).split("|")]
        if cells:
            statuses[po_id] = cells[-1]
    return statuses


def _verify_symbols(path: Path, raw: bytes, symbols: Sequence[str]) -> tuple[list[str], list[str]]:
    if not symbols:
        return [], []
    text = raw.decode("utf-8")
    found: list[str] = []
    missing: list[str] = []
    if path.suffix == ".py":
        tree = ast.parse(text, filename=str(path))
        defined: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                defined.add(node.name)
        for sym in symbols:
            if sym in defined:
                found.append(sym)
            else:
                missing.append(sym)
    else:
        for sym in symbols:
            if re.search(rf"\b{re.escape(sym)}\b", text):
                found.append(sym)
            else:
                missing.append(sym)
    return found, missing


def _compile_archived_audit(files: Mapping[Path, bytes]) -> dict[str, Any]:
    review_path = REVIEW_004_PATH.relative_to(REPO_ROOT)
    register_statuses = _register_statuses(files[review_path].decode("utf-8"))
    review_sha256 = hashlib.sha256(files[review_path]).hexdigest()

    obligations: list[dict[str, Any]] = []
    missing_artifacts: list[str] = []
    missing_symbols: list[str] = []

    for entry in PO_EVIDENCE_CATALOG:
        po_id = entry["po_id"]
        reg_status = register_statuses.get(po_id)
        if reg_status is None:
            raise ValueError(f"{po_id} not found in {review_path}")

        verified_artifacts: list[dict[str, Any]] = []
        for art in entry["artifacts"]:
            rel_path = art["path"]
            path = Path(rel_path)
            if path not in files:
                missing_artifacts.append(f"{po_id}:{rel_path}")
                continue
            raw = files[path]
            found_syms, miss_syms = _verify_symbols(path, raw, art["symbols"])
            for sym in miss_syms:
                missing_symbols.append(f"{po_id}:{rel_path}:{sym}")
            verified_artifacts.append(
                {
                    "path": rel_path,
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "size_bytes": len(raw),
                    "verified_symbols": found_syms,
                }
            )

        is_planned = reg_status.lower().startswith("**planned**")
        is_accepted = reg_status.lower().startswith("**accepted**")
        obligations.append(
            {
                "po_id": po_id,
                "title": entry["title"],
                "ppc_review_004_current_status": reg_status,
                "currently_planned_in_register": is_planned,
                "owner_signed_off_in_register": is_accepted,
                "assurance_layers": list(entry["assurance_layers"]),
                "ci_enforced_in": list(entry["ci_enforced_in"]),
                "verified_artifacts": verified_artifacts,
                "self_promoted": False,
                "recommended_owner_action": (
                    "OWNER_SIGNED_OFF_ADR_0078" if is_accepted else "AWAITING_OWNER_SIGNOFF_IN_LAVISH"
                ),
            }
        )

    if missing_artifacts or missing_symbols:
        raise RuntimeError(
            f"PO-01..PO-12b audit verification failed: missing_artifacts={missing_artifacts}, missing_symbols={missing_symbols}"
        )

    all_signed_off = all(o["owner_signed_off_in_register"] for o in obligations)
    audit: dict[str, Any] = {
        "schema_version": "1.1.0",
        "audit_id": "PPC-PO01-PO12B-OWNER-SIGNOFF-AUDIT-20261130",
        "provenance_class": "DERIVED",
        "source_register_path": review_path.as_posix(),
        "source_register_sha256": review_sha256,
        "obligation_count": len(obligations),
        "all_artifacts_and_symbols_verified": True,
        "self_promoted_count": 0,
        "owner_signoff_required": not all_signed_off,
        "owner_signoff_adr": "ADR-0078" if all_signed_off else None,
        "obligations": obligations,
    }
    audit["audit_digest_sha256"] = canonical_json_sha256(audit)
    return audit


def _archived_inputs() -> dict[Path, bytes]:
    paths = {Path(art["path"]) for row in PO_EVIDENCE_CATALOG for art in row["artifacts"]}
    paths.update((REVIEW_004_PATH.relative_to(REPO_ROOT), DEFAULT_OUTPUT_PATH.relative_to(REPO_ROOT)))
    raw = subprocess.check_output(
        ["git", "--no-replace-objects", "archive", "--format=tar", ARCHIVED_REVISION, "--", *sorted(paths)],
        cwd=REPO_ROOT, stderr=subprocess.PIPE,
    )
    files = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        for path in paths:
            entry = archive.getmember(path.as_posix())
            if not entry.isfile():
                raise ValueError(f"Expected a regular archived input at {path}")
            files[path] = archive.extractfile(entry).read()
    return files


def build_po01_po12b_audit() -> dict[str, Any]:
    """Reconstruct the December 1 archive without executing historical code."""
    files = _archived_inputs()
    audit = _compile_archived_audit(files)
    original = files[DEFAULT_OUTPUT_PATH.relative_to(REPO_ROOT)]
    if DEFAULT_OUTPUT_PATH.read_bytes() != original or json.loads(original) != audit:
        raise ValueError("Proof audit differs from the archived evidence")
    return audit


def current_input_changes(audit: Mapping[str, Any], *, repo_root: Path = REPO_ROOT) -> dict[str, str]:
    """Check every live input against the archive and return its changed file hashes."""
    register = repo_root / audit["source_register_path"]
    if hashlib.sha256(register.read_bytes()).hexdigest() != audit["source_register_sha256"]:
        raise ValueError("The proof register differs from its archived version")
    changes = {}
    inputs = {}
    for row in audit["obligations"]:
        for art in row["verified_artifacts"]:
            path = repo_root / art["path"]
            if path not in inputs:
                raw = path.read_bytes()
                inputs[path] = raw, hashlib.sha256(raw).hexdigest()
            raw, digest = inputs[path]
            if digest != art["sha256"]:
                _, missing = _verify_symbols(path, raw, art["verified_symbols"])
                if missing:
                    raise ValueError(f"Missing proof symbols in {path}: {missing}")
                changes[art["path"]] = digest
    return changes


def verify_current_inputs(audit: Mapping[str, Any]) -> dict[str, str]:
    changes = current_input_changes(audit)
    if changes != json.loads(CURRENT_INPUTS.read_text(encoding="utf-8")):
        raise ValueError("Current proof inputs differ from the reviewed source changes")
    return changes


def write_po01_po12b_audit(output_path: Path = DEFAULT_OUTPUT_PATH) -> dict[str, Any]:
    audit = build_po01_po12b_audit()
    if output_path.resolve() != DEFAULT_OUTPUT_PATH.resolve():
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(DEFAULT_OUTPUT_PATH.read_bytes())
    return audit


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compile digest-verified PO-01..PO-11 & PO-12b audit.")
    parser.add_argument("--write", action="store_true", help="Export the archived audit to --output")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_PATH)
    args = parser.parse_args(argv)
    audit = write_po01_po12b_audit(args.output) if args.write else build_po01_po12b_audit()
    changes = verify_current_inputs(audit)
    print(f"Historical audit from {ARCHIVED_REVISION}. Changed current inputs (no new sign-off) {sorted(changes)}")
    print(
        f"PO-01..PO-12b audit compiled: count={audit['obligation_count']} "
        f"self_promoted={audit['self_promoted_count']} digest={audit['audit_digest_sha256']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
