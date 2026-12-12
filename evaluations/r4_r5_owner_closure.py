#!/usr/bin/env python3
"""Owner R4 (WP-4B) and R5 (Slice 1) QUALIFIED_PROVISIONAL Closure Attestation Builder (ADR-0069).

Preserves every reviewed Phase 1 and Phase 2 evidence file byte-identical while cryptographically
binding Hamid Adesokan's owner rulings (`ADR-0069`, `2026-11-29-owner-r4-r5-closure-rulings.md`)
to the verified digests of `WP-4B`, live-stack `WP-5`/`WP-6`, closed `WP-8A`, provisionally
certified `WP-8B`, and `PPC-REVIEW-007` (`ADR-0068`).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]

ADR_0069_PATH = REPO_ROOT / "docs" / "adr" / "0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md"
OWNER_ANSWERS_PATH = REPO_ROOT / "docs" / "adr" / "answers" / "2026-11-29-owner-r4-r5-closure-rulings.md"
PPC_REVIEW_007_PATH = (
    REPO_ROOT
    / "docs"
    / "enterprise-architecture"
    / "independent-review"
    / "PPC-REVIEW-007_Phase2_LiveStack_R5_WP8A_WP8B_Qualification_Report.md"
)

WP4B_PATH = REPO_ROOT / "fixtures" / "golden" / "wp4b_local_compose_qualification_evidence.json"
LIVE_R5_PATH = REPO_ROOT / "fixtures" / "golden" / "live_slice1_r5_execution_evidence.json"
WP8A_CLOSED_PATH = REPO_ROOT / "fixtures" / "golden" / "wp8a_persistent_wp5_dagster_parity_evidence.json"
WP8B_MANIFEST_PATH = REPO_ROOT / "fixtures" / "golden" / "wp8b_phase2_world_export_bundle_v1_manifest.json"
WP8B_SMOKE_PATH = REPO_ROOT / "fixtures" / "golden" / "wp8b_phase2_sister_repo_smoke_evidence.json"
WP8B_R2_PATH = REPO_ROOT / "fixtures" / "golden" / "wp8b_phase2_r2_two_bucket_upload_evidence.json"
R5_PHASE2_PATH = REPO_ROOT / "fixtures" / "golden" / "r5_phase2_live_stack_run_evidence.json"
CLOSURE_OUT_PATH = REPO_ROOT / "fixtures" / "golden" / "r4_r5_owner_closure_record.json"

DEFAULT_DECISION_UTC = "2026-11-29T02:37:40Z"

# Historical values bound by ADR-0069. A new self-digest alone proves no review.
LIVE_R5_DIGEST = "71600a8662742bec71500e443ddc907d21c535995cf33aefea9d80fa9e53b836"
PHASE2_R5_DIGEST = "0eded4bdbe14ce25114569e618b3f47bc1d2d2420cbabb5cf48ad24ca198fb7a"
OWNER_DIGEST = "e6370286520aeca543caf4f5ab5893bddf3ef74263af2378ab4a67b0d48c6d1c"


def _canonical_sha256(obj: Any) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def matches_recorded_evidence(record: Mapping[str, Any], expected: str) -> bool:
    return (record.get("mode") != "LOCAL_REGRESSION"
            and record.get("evidence_sha256") == expected
            and _canonical_sha256({k: v for k, v in record.items() if k != "evidence_sha256"}) == expected)


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _verify_self_digest(path: Path) -> tuple[dict[str, Any], str]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    recorded = str(raw["evidence_sha256"])
    body = {k: v for k, v in raw.items() if k != "evidence_sha256"}
    recomputed = _canonical_sha256(body)
    if recorded != recomputed:
        raise ValueError(f"Self-digest mismatch in {path}: {recorded} != {recomputed}")
    return raw, recorded


def _git_head_state() -> tuple[str, bool]:
    sha = subprocess.check_output(
        ["git", "--no-optional-locks", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True
    ).strip()
    dirty = bool(
        subprocess.check_output(
            ["git", "--no-optional-locks", "status", "--porcelain", "--untracked-files=no"],
            cwd=REPO_ROOT,
            text=True,
        ).strip()
    )
    return sha, dirty


def evaluate_owner_closure_gates(
    *,
    wp4b: Mapping[str, Any],
    wp4b_sha: str,
    live_r5: Mapping[str, Any],
    live_r5_sha: str,
    wp8a_closed: Mapping[str, Any],
    wp8a_closed_sha: str,
    wp8b_manifest: Mapping[str, Any],
    wp8b_manifest_sha: str,
    wp8b_smoke: Mapping[str, Any],
    wp8b_smoke_sha: str,
    wp8b_r2: Mapping[str, Any],
    wp8b_r2_sha: str,
    r5_phase2: Mapping[str, Any],
    r4_signoff: str,
    dev_r5_06_scope: str,
    wp7_hold: str,
) -> dict[str, bool]:
    """Evaluate R4 and R5 owner closure gates strictly fail-closed from verified evidence."""
    wp4b_ok = (
        wp4b.get("status") == "PASSED"
        and wp4b.get("r4_gate_status") == "VOLUME_WAL_BINLOG_LITESTREAM_R2_DRILL_VERIFIED_PENDING_OWNER_SIGN_OFF"
        and (wp4b.get("postgres_restore") or {}).get("post_basebackup_wal_replay_verified") is True
        and (wp4b.get("mysql_restore") or {}).get("post_backup_binlog_replay_verified") is True
        and (wp4b.get("litestream_sqlite_wal_r2") or {}).get("abrupt_kill_before_restore") is True
        and (wp4b.get("litestream_sqlite_wal_r2") or {}).get("post_snapshot_wal_verified") is True
        and (wp4b.get("r2_live_backup_restore") or {}).get("within_5gb_slice1_budget") is True
        and float(wp4b.get("total_drill_elapsed_seconds", 1e9)) <= float(wp4b.get("rto_budget_seconds", 0))
    )

    live_r5_ok = (
        live_r5_sha == LIVE_R5_DIGEST
        and matches_recorded_evidence(live_r5, LIVE_R5_DIGEST)
        and live_r5.get("status") == "PASSED"
        and (live_r5.get("dev_r5_06_adverse_and_shift_suite") or {}).get("status") == "PASSED"
        and (live_r5.get("persistent_wp5_r2_delta") or {}).get("duckdb_readonly_verified") is True
    )

    wp8a_ok = (
        wp8a_closed.get("status") == "PARITY_PASSED"
        and wp8a_closed.get("wp8a_exit_criterion_met") is True
        and (wp8a_closed.get("sync_pipeline") or {}).get("primary_uc_volume_used") is True
        and (wp8a_closed.get("parity") or {}).get("drift_count") == 0
    )

    wp8b_ok = (
        wp8b_manifest.get("qualification_verdict") == "QUALIFIED_PROVISIONAL"
        and (wp8b_manifest.get("leak_audit") or {}).get("status") == "PASSED"
        and (wp8b_manifest.get("leak_audit") or {}).get("hidden_fields_found_in_observable") == 0
        and wp8b_smoke.get("all_sister_repo_smoke_checks_passed") is True
        and wp8b_smoke.get("all_artifacts_read_at_pinned_commit") is True
        and wp8b_r2.get("status") == "PASSED"
        and wp8b_r2.get("all_isolation_checks_http_403") is True
    )

    digests = r5_phase2.get("code_config_model_digests") or {}
    wp8b_rescan = (
        ((r5_phase2.get("actual_output") or {}).get("wp8b_certified_world_export_bundle_v1") or {})
        .get("fixed_parquet_scanner_r2_rescan")
        or {}
    )
    r5_review_ok = (
        matches_recorded_evidence(r5_phase2, PHASE2_R5_DIGEST)
        and r5_phase2.get("status") == "PASSED_PHASE2_LIVE_R5_WP8A_WP8B_CHECKS"
        and r5_phase2.get("decision") == "APPROVED_PROVISIONAL_WITH_CONDITIONS"
        and (r5_phase2.get("reviewer") or {}).get("ruling_adr") == "ADR-0068"
        and wp8b_rescan.get("status") == "PASSED"
        and wp8b_rescan.get("hidden_fields_found_in_observable") == 0
        and digests.get("wp4b_volume_drill_evidence_sha256") == wp4b_sha
        and digests.get("live_slice1_r5_execution_evidence_sha256") == live_r5_sha
        and digests.get("wp8a_persistent_dagster_evidence_sha256") == wp8a_closed_sha
        and digests.get("wp8b_phase2_bundle_manifest_sha256") == wp8b_manifest_sha
        and digests.get("wp8b_phase2_sister_repo_smoke_sha256") == wp8b_smoke_sha
        and digests.get("wp8b_phase2_r2_upload_evidence_sha256") == wp8b_r2_sha
    )

    r4_closed = bool(wp4b_ok and r4_signoff == "APPROVE_R4")
    dev_r5_06_accepted = bool(live_r5_ok and dev_r5_06_scope == "ACCEPT_IN_PROCESS_CLOSE_R5")
    r5_closed = bool(r4_closed and dev_r5_06_accepted and r5_review_ok and wp8a_ok and wp8b_ok)
    wp7_held = wp7_hold == "KEEP_WP7_HELD"

    return {
        "wp4b_evidence_ok": wp4b_ok,
        "live_r5_evidence_ok": live_r5_ok,
        "wp8a_closed_ok": wp8a_ok,
        "wp8b_provisional_ok": wp8b_ok,
        "r5_standin_review_ok": r5_review_ok,
        "r4_gate_closed": r4_closed,
        "dev_r5_06_accepted_in_process": dev_r5_06_accepted,
        "r5_gate_closed": r5_closed,
        "wp7_held": wp7_held,
    }


def build_owner_r4_r5_closure_record(
    *,
    r4_signoff: str = "APPROVE_R4",
    dev_r5_06_scope: str = "ACCEPT_IN_PROCESS_CLOSE_R5",
    wp7_hold: str = "KEEP_WP7_HELD",
    decision_timestamp_utc: str = DEFAULT_DECISION_UTC,
    ppc_git_state: tuple[str, bool] | None = None,
) -> dict[str, Any]:
    """Build the digest-bearing owner R4 and R5 QUALIFIED_PROVISIONAL closure record (ADR-0069)."""
    wp4b, wp4b_sha = _verify_self_digest(WP4B_PATH)
    live_r5, live_r5_sha = _verify_self_digest(LIVE_R5_PATH)
    wp8a_closed, wp8a_closed_sha = _verify_self_digest(WP8A_CLOSED_PATH)
    wp8b_manifest = json.loads(WP8B_MANIFEST_PATH.read_text(encoding="utf-8"))
    wp8b_manifest_sha = _canonical_sha256(wp8b_manifest)
    wp8b_smoke, wp8b_smoke_sha = _verify_self_digest(WP8B_SMOKE_PATH)
    wp8b_r2, wp8b_r2_sha = _verify_self_digest(WP8B_R2_PATH)
    r5_phase2, r5_phase2_sha = _verify_self_digest(R5_PHASE2_PATH)

    gates = evaluate_owner_closure_gates(
        wp4b=wp4b,
        wp4b_sha=wp4b_sha,
        live_r5=live_r5,
        live_r5_sha=live_r5_sha,
        wp8a_closed=wp8a_closed,
        wp8a_closed_sha=wp8a_closed_sha,
        wp8b_manifest=wp8b_manifest,
        wp8b_manifest_sha=wp8b_manifest_sha,
        wp8b_smoke=wp8b_smoke,
        wp8b_smoke_sha=wp8b_smoke_sha,
        wp8b_r2=wp8b_r2,
        wp8b_r2_sha=wp8b_r2_sha,
        r5_phase2=r5_phase2,
        r4_signoff=r4_signoff,
        dev_r5_06_scope=dev_r5_06_scope,
        wp7_hold=wp7_hold,
    )

    git_sha, git_dirty = ppc_git_state if ppc_git_state is not None else _git_head_state()

    # Slice 1 stays capped at QUALIFIED_PROVISIONAL while upstream adapters remain PROVISIONAL_COMMIT_PIN (ADR-0042)
    r4_verdict = "QUALIFIED_PROVISIONAL" if gates["r4_gate_closed"] else "DRAFT"
    r5_verdict = "QUALIFIED_PROVISIONAL" if gates["r5_gate_closed"] else "DRAFT"

    record: dict[str, Any] = {
        "schema_version": "1.0.0",
        "record_id": "PPC-SLICE1-OWNER-R4-R5-CLOSURE-20261129",
        "provenance_class": "DERIVED",
        "authority": "Owner (Hamid Adesokan)",
        "governing_adr": "ADR-0069",
        "amends_adrs": ["ADR-0064", "ADR-0067", "ADR-0068"],
        "decision_timestamp_utc": decision_timestamp_utc,
        "git_commit": git_sha,
        "git_tracked_dirty": git_dirty,
        "owner_rulings": {
            "r4_signoff": r4_signoff,
            "dev_r5_06_scope": dev_r5_06_scope,
            "wp7_hold": wp7_hold,
            "source_answers_path": "docs/adr/answers/2026-11-29-owner-r4-r5-closure-rulings.md",
            "source_answers_sha256": _file_sha256(OWNER_ANSWERS_PATH),
            "adr_0069_path": "docs/adr/0069-owner-r4-signoff-dev-r5-06-acceptance-and-r5-provisional-closure.md",
            "adr_0069_sha256": _file_sha256(ADR_0069_PATH),
            "ppc_review_007_path": (
                "docs/enterprise-architecture/independent-review/"
                "PPC-REVIEW-007_Phase2_LiveStack_R5_WP8A_WP8B_Qualification_Report.md"
            ),
            "ppc_review_007_sha256": _file_sha256(PPC_REVIEW_007_PATH),
        },
        "gate_statuses": {
            "r4_wp4b": {
                "gate_closed": gates["r4_gate_closed"],
                "qualification_verdict": r4_verdict,
                "closed_by": "Hamid Adesokan (ADR-0069)" if gates["r4_gate_closed"] else None,
                "closes_adr0068_condition": 8 if gates["r4_gate_closed"] else None,
                "closes_deviation": "DEV-R5-01" if gates["r4_gate_closed"] else None,
            },
            "dev_r5_06": {
                "accepted_in_process": gates["dev_r5_06_accepted_in_process"],
                "accepted_by": "Hamid Adesokan (ADR-0069)" if gates["dev_r5_06_accepted_in_process"] else None,
                "closes_adr0068_condition": 9 if gates["dev_r5_06_accepted_in_process"] else None,
                "closes_deviation": "DEV-R5-06" if gates["dev_r5_06_accepted_in_process"] else None,
            },
            "r5_slice1": {
                "gate_closed": gates["r5_gate_closed"],
                "qualification_verdict": r5_verdict,
                "qualification_ceiling": "QUALIFIED_PROVISIONAL",
                "ceiling_authority": "ADR-0042 (provisional commit-pinned upstream adapters)",
                "closed_by": (
                    "Hamid Adesokan (ADR-0069) + Claude Fable 5.2 stand-in review (ADR-0068 / PPC-REVIEW-007)"
                    if gates["r5_gate_closed"]
                    else None
                ),
            },
            "wp8a_databricks_parity": {
                "gate_closed": gates["wp8a_closed_ok"],
                "closed_in_pr": "#57" if gates["wp8a_closed_ok"] else None,
            },
            "wp8b_world_export_bundle_v1": {
                "certified_provisional": gates["wp8b_provisional_ok"],
                "qualification_verdict": (
                    str(wp8b_manifest.get("qualification_verdict"))
                    if gates["wp8b_provisional_ok"]
                    else "DRAFT"
                ),
                "certified_in_pr": "#58" if gates["wp8b_provisional_ok"] else None,
            },
            "wp7_and_ontology": {
                "held": gates["wp7_held"],
                "status": "HELD_PENDING_SPECIALIZED_ONTOLOGY" if gates["wp7_held"] else "RELEASE_REQUESTED",
            },
        },
        "gate_checks": gates,
        "bound_evidence_digests": {
            "wp4b_local_compose_qualification_evidence_sha256": wp4b_sha,
            "live_slice1_r5_execution_evidence_sha256": live_r5_sha,
            "wp8a_persistent_wp5_dagster_parity_evidence_sha256": wp8a_closed_sha,
            "wp8b_phase2_world_export_bundle_v1_manifest_sha256": wp8b_manifest_sha,
            "wp8b_phase2_sister_repo_smoke_evidence_sha256": wp8b_smoke_sha,
            "wp8b_phase2_r2_two_bucket_upload_evidence_sha256": wp8b_r2_sha,
            "r5_phase2_live_stack_run_evidence_sha256": r5_phase2_sha,
        },
        "retained_post_slice1_conditions": [
            {
                "id": "DEV-R5-05",
                "adr0068_condition": 10,
                "summary": (
                    "All four upstream adapters (EPM, ICE, EDI, ECE) remain PROVISIONAL_COMMIT_PIN (ADR-0042) "
                    "and EPM/ICE/ECE checks remain smoke-level, capping Slice 1 at QUALIFIED_PROVISIONAL."
                ),
            },
            {
                "id": "POST-SLICE1-COND-11",
                "adr0068_condition": 11,
                "summary": (
                    "HTTP 403 proves the two-bucket R2 credential boundary; value-based leak detection and "
                    "non-reproducible hidden content are required before blind secret evaluations."
                ),
            },
            {
                "id": "POST-SLICE1-COND-12",
                "adr0068_condition": 12,
                "summary": (
                    "Per-cutoff delivery for the observable Delta table and EPM KPI fixture must be defined "
                    "before cutoff-scoped external handoff beyond Scenario B ECE dossiers."
                ),
            },
            {
                "id": "POST-SLICE1-COND-13",
                "adr0068_condition": 13,
                "summary": "WP-7 and specialized ds-business-process/1.0 ontology binding remain held untouched.",
            },
        ],
        "status": "R4_AND_R5_CLOSED_QUALIFIED_PROVISIONAL"
        if (gates["r4_gate_closed"] and gates["r5_gate_closed"] and gates["wp7_held"])
        else "OPEN",
    }
    record["evidence_sha256"] = _canonical_sha256(record)
    return record


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build owner R4 and R5 QUALIFIED_PROVISIONAL closure record.")
    parser.add_argument("--out", type=Path, default=CLOSURE_OUT_PATH)
    parser.add_argument("--decision-timestamp-utc", default=DEFAULT_DECISION_UTC)
    args = parser.parse_args(argv)

    rec = build_owner_r4_r5_closure_record(decision_timestamp_utc=args.decision_timestamp_utc)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(rec, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "status": rec["status"],
                "r4_gate_closed": rec["gate_statuses"]["r4_wp4b"]["gate_closed"],
                "r5_gate_closed": rec["gate_statuses"]["r5_slice1"]["gate_closed"],
                "wp7_held": rec["gate_statuses"]["wp7_and_ontology"]["held"],
                "git_tracked_dirty": rec["git_tracked_dirty"],
                "evidence_sha256": rec["evidence_sha256"],
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0 if rec["status"] == "R4_AND_R5_CLOSED_QUALIFIED_PROVISIONAL" else 1


if __name__ == "__main__":
    raise SystemExit(main())
