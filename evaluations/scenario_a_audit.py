"""Validate the historical records outside the workspace. Only a local audit fixture uses this reader."""
from __future__ import annotations

import json

from evaluations import r4_r5_owner_closure as closure

OWNER_DIGEST = "e6370286520aeca543caf4f5ab5893bddf3ef74263af2378ab4a67b0d48c6d1c"
ARCHIVE_BUNDLE = "PPC-BUNDLE-V1-SLICE1-PHASE2-20261129"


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
