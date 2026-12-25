"""Verify recorded evidence offline for local replay and the opt-in audit fixture."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import json
from typing import Any, Mapping

from evaluations import r4_r5_owner_closure as closure

OWNER_DIGEST = closure.OWNER_DIGEST
SLICE_ARCHIVE = "PPC-BUNDLE-V1-SLICE1-20261128"
ARCHIVE_BUNDLE = "PPC-BUNDLE-V1-SLICE1-PHASE2-20261129"
# Canonical SHA-256 digests from the existing records. No new qualification is issued.
_MANIFESTS = {
    SLICE_ARCHIVE: "c78be8a008890a43f13806162beaa24dc6d1317a4d857fdb36b72ea596f4d744",
    ARCHIVE_BUNDLE: "d3ee22ed336e61daf620e416dc50b19f7e973f9a326aaa4fe6942aa32c2cb0b3",
}
_SMOKE = {
    SLICE_ARCHIVE: "648be6601da9036a2e3fef27d2ce610bc6d00ccfef43f5e172d75d4ce309a863",
    ARCHIVE_BUNDLE: "332b7c1ec2b01682b2e14cb6d6ef49dc2ee1d8ba2cdaf6f2b3f12ff66a68a6f8",
}
_R5 = {
    SLICE_ARCHIVE: "e82b1146cff3856e3d60bda8825fc64b8cea8c5113adf6eab13b6e9bd3a1333a",
    ARCHIVE_BUNDLE: closure.PHASE2_R5_DIGEST,
}
_READBACK = "0c4be0c7a5b321d8f9b979086e6eb5b356732eeb97ac3b105fc5b93444a251ad"


def archived_manifest_matches(manifest: Mapping[str, Any], expected: str) -> bool:
    return (expected in _MANIFESTS and manifest.get("bundle_id") == expected
            and closure._canonical_sha256(manifest) == _MANIFESTS[expected])


def verify_replay_inputs(manifest: Mapping[str, Any], smoke: Mapping[str, Any], expected: str) -> None:
    """Reject a draft, an archive with altered contents or substituted historical smoke results."""
    if (not archived_manifest_matches(manifest, expected)
            or smoke.get("evidence_sha256") != _SMOKE[expected]
            or closure._canonical_sha256({k: v for k, v in smoke.items() if k != "evidence_sha256"}) != _SMOKE[expected]):
        raise ValueError("Mismatched archived WP-8B evidence")


def offline_receipt(
    manifest: Mapping[str, Any], smoke: Mapping[str, Any], expected: str, r5_path: Path,
    *, readback: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Check only the pinned records. A receipt cannot serve as a new R5 decision."""
    verify_replay_inputs(manifest, smoke, expected)
    _, digest = closure._verify_self_digest(r5_path)
    if digest != _R5[expected]:
        raise ValueError("Mismatched archived R5 evidence")
    recorded = {
        "manifest_sha256": _MANIFESTS[expected],
        "smoke_sha256": _SMOKE[expected],
        "r5_evidence_sha256": digest,
        "upstream_release_pins": manifest["upstream_adapter_pins"],
    }
    if expected == ARCHIVE_BUNDLE:
        if (readback is None or readback.get("evidence_sha256") != _READBACK
                or closure._canonical_sha256({k: v for k, v in readback.items() if k != "evidence_sha256"}) != _READBACK
                or readback.get("bundle_manifest_sha256") != _MANIFESTS[expected]):
            raise ValueError("Mismatched archived Phase 2 readback evidence")
        recorded["readback_sha256"] = _READBACK
        module = "wp8b_phase2_certification"
    else:
        if readback is not None:
            raise ValueError("Slice 1 has no Phase 2 readback")
        module = "wp8b_and_r5_qualification"
    receipt = {
        "mode": "OFFLINE_REPLAY",
        "bundle_id": expected,
        "recorded": recorded,
        "r5_gate_closed": False,
        "r5_status": "NOT_EVALUATED",
        "command": (
            "uv run --no-project --with deltalake --with duckdb --with pyarrow --with pyomo "
            "--with highspy --with numpy --with pyyaml --with jsonschema "
            f"python3 -m evaluations.{module} --reuse-wp8b-artifacts"
        ),
    }
    receipt["evidence_sha256"] = closure._canonical_sha256(receipt)
    return receipt


def archived_smoke_receipt(
    manifest: Mapping[str, Any], files: Mapping[str, bytes], expected: str, smoke_path: Path,
) -> dict[str, Any]:
    """Check all original observable bytes and the recorded smoke result without reading current adapters."""
    smoke, digest = closure._verify_self_digest(smoke_path)
    verify_replay_inputs(manifest, smoke, expected)
    obs = manifest["observable"]
    refs = {r["path"]: r for section in (
        "delta_tables", "ice_ot_l0", "edi_topology", "epm_kpi_fixtures", "ece_evidence_dossiers"
    ) for r in obs[section]}
    if refs.keys() != files.keys() or any(
        len(files[name]) != ref["size_bytes"] or sha256(files[name]).hexdigest() != ref["sha256"]
        for name, ref in refs.items()
    ):
        raise ValueError("Incomplete or changed archived bundle")
    path = f"exports/world_bundle/observable/{expected}/ece_scenario_a_dossier.json"
    dossier_id = json.loads(files[path])["dossier_id"]
    if dossier_id != smoke["sister_repos"]["ECE"]["smoke_check"]["scenario_a_dossier_id"]:
        raise ValueError("Mismatched archived dossier")
    return {
        "mode": "OFFLINE_REPLAY",
        "execution_mode": "OFFLINE_ARCHIVED_REPLAY",
        "archived_replay": True,
        "live_sister_repo_check": False,
        "recorded_smoke_sha256": digest,
        "bundle_id": expected,
        "scenario_a_dossier_id": dossier_id,
    }


def require_live_smoke_report(report: Mapping[str, Any]) -> None:
    """Reject offline archived replay receipts or malformed dicts on live smoke-gate paths."""
    if (
        not isinstance(report, Mapping)
        or report.get("mode") == "OFFLINE_REPLAY"
        or report.get("execution_mode") == "OFFLINE_ARCHIVED_REPLAY"
        or report.get("archived_replay") is True
        or report.get("live_sister_repo_check") is False
        or not isinstance(report.get("all_sister_repo_smoke_checks_passed"), bool)
    ):
        raise RuntimeError("Offline archived replay receipt cannot satisfy a live sister-repo smoke gate")


def verified_archive_reference() -> tuple[str, str, int] | None:
    """Return only the owner decision time, dossier digest and size from matching evidence."""
    record, digest = closure._verify_self_digest(closure.CLOSURE_OUT_PATH)
    if digest != OWNER_DIGEST:
        return None
    bound = record["bound_evidence_digests"]
    manifest = json.loads(closure.WP8B_MANIFEST_PATH.read_text(encoding="utf-8"))
    manifest_digest = closure._canonical_sha256(manifest)
    upload, upload_digest = closure._verify_self_digest(closure.WP8B_R2_PATH)
    if (manifest_digest != bound["wp8b_phase2_world_export_bundle_v1_manifest_sha256"]
            or upload_digest != bound["wp8b_phase2_r2_two_bucket_upload_evidence_sha256"]
            or upload["bundle_manifest_sha256"] != manifest_digest or upload["status"] != "PASSED"
            or upload["bundle_id"] != ARCHIVE_BUNDLE or manifest["bundle_id"] != ARCHIVE_BUNDLE):
        return None
    key = f"exports/world_bundle/observable/{ARCHIVE_BUNDLE}/ece_scenario_a_dossier.json"
    ref, = [r for r in manifest["observable"]["ece_evidence_dossiers"] if r["name"] == "ece_scenario_a_dossier"]
    stored, = [r for r in upload["observable_upload"]["objects"] if r["key"] == key]
    if (ref["path"] != key or stored["readback_verified"] is not True
            or ref["size_bytes"] != stored["size_bytes"]
            or ref["sha256"] != stored["sha256"]):
        return None
    return record["decision_timestamp_utc"], ref["sha256"], ref["size_bytes"]
