"""Validate the historical records outside the workspace. Only a local audit fixture uses this reader."""
from __future__ import annotations

from hashlib import sha256
import json
from typing import Any, Mapping

from evaluations import r4_r5_owner_closure as closure

OWNER_DIGEST = "e6370286520aeca543caf4f5ab5893bddf3ef74263af2378ab4a67b0d48c6d1c"
SLICE_ARCHIVE = "PPC-BUNDLE-V1-SLICE1-20261128"
ARCHIVE_BUNDLE = "PPC-BUNDLE-V1-SLICE1-PHASE2-20261129"
# Canonical SHA-256 of the two existing manifests and their recorded smoke tests.
_MANIFESTS = {
    SLICE_ARCHIVE: "c78be8a008890a43f13806162beaa24dc6d1317a4d857fdb36b72ea596f4d744",
    ARCHIVE_BUNDLE: "d3ee22ed336e61daf620e416dc50b19f7e973f9a326aaa4fe6942aa32c2cb0b3",
}
_SMOKE = {
    SLICE_ARCHIVE: "648be6601da9036a2e3fef27d2ce610bc6d00ccfef43f5e172d75d4ce309a863",
    ARCHIVE_BUNDLE: "332b7c1ec2b01682b2e14cb6d6ef49dc2ee1d8ba2cdaf6f2b3f12ff66a68a6f8",
}


def archived_manifest_matches(manifest: Mapping[str, Any], expected: str) -> bool:
    return (expected in _MANIFESTS and manifest.get("bundle_id") == expected
            and closure._canonical_sha256(manifest) == _MANIFESTS[expected])


def verify_replay_inputs(manifest: Mapping[str, Any], smoke: Mapping[str, Any], expected: str) -> None:
    """Reject a draft, an archive with altered contents or substituted historical smoke results."""
    if (not archived_manifest_matches(manifest, expected)
            or smoke.get("evidence_sha256") != _SMOKE[expected]
            or closure._canonical_sha256({k: v for k, v in smoke.items() if k != "evidence_sha256"}) != _SMOKE[expected]):
        raise ValueError("Mismatched archived WP-8B evidence")


def archived_smoke_dossier_id(
    manifest: Mapping[str, Any], files: Mapping[str, bytes], expected: str,
) -> str:
    """Only the explicit offline smoke replay can use a completed bundle. Return its ID alone."""
    if not archived_manifest_matches(manifest, expected):
        raise ValueError("Unexpected archive manifest")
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
    return json.loads(files[path])["dossier_id"]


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
