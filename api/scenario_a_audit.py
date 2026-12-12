"""Opt-in access to the archived Scenario A dossier in a local audit fixture (ADR-0085)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any, Mapping

from lakehouse.delta.reader_as_of import AccessGrant, DeliveryReceipt, grant_allows, parse_utc_timestamp

OWNER_DIGEST = "e6370286520aeca543caf4f5ab5893bddf3ef74263af2378ab4a67b0d48c6d1c"
FLOOR = "2026-11-29T02:37:40Z"
ARCHIVE_DIGEST = "16d882f9782285d09cea1a6d07cc83fd8bff02c1df9b46e88bca96f57e16bd5b"
ARCHIVE_ID = "DOSSIER-SCN-A-T125-PLANNER"
ARCHIVE_BUNDLE = "PPC-BUNDLE-V1-SLICE1-PHASE2-20261129"
CHANNEL = "audit"
PURPOSE = "retrospective"


def _verified_archive(path: Path) -> bytes | None:
    # The normal workspace image deliberately excludes the historical evidence.
    from evaluations import r4_r5_owner_closure as closure

    record, digest = closure._verify_self_digest(closure.CLOSURE_OUT_PATH)
    if digest != OWNER_DIGEST or record["decision_timestamp_utc"] != FLOOR:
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
            or ref["size_bytes"] != 1905 or stored["size_bytes"] != 1905
            or ref["sha256"] != ARCHIVE_DIGEST or stored["sha256"] != ARCHIVE_DIGEST):
        return None
    with path.open("rb") as handle:
        raw = handle.read(1906)
    if len(raw) == 1905 and sha256(raw).hexdigest() == ARCHIVE_DIGEST:
        return raw
    return None


@dataclass(frozen=True)
class AuditArchive:
    """Server-side assignment of a file, delivery and dated permissions to one audit principal."""
    user_id: str
    path: Path
    grants: tuple[AccessGrant, ...]
    receipt: DeliveryReceipt | None
    max_audit_utc: str

    def read(self, ctx: Mapping[str, Any], as_of: str, now: datetime) -> bytes | None:
        if (ctx.get("user_id") != self.user_id or ctx.get("is_agent") is not False
                or "Auditor" not in ctx.get("roles", ()) or self.receipt is None
                or self.receipt.publication_id != ARCHIVE_ID or self.receipt.recipient_role != "Auditor"
                or self.receipt.channel != CHANNEL or now.utcoffset() is None):
            return None
        try:
            if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)", as_of):
                return None
            requested = parse_utc_timestamp(as_of)
            received = parse_utc_timestamp(self.receipt.delivered_at_utc)
            floor = parse_utc_timestamp(FLOOR)
            if not floor <= received <= requested <= min(now, parse_utc_timestamp(self.max_audit_utc)):
                return None
            # A historical date cannot revive an expired or revoked authorization.
            grants = tuple(
                g for g in self.grants if g.effect == "DENY" or (
                    g.recorded_at_utc and floor <= parse_utc_timestamp(g.recorded_at_utc)
                )
            )
            if not all(grant_allows(grants, "Auditor", CHANNEL, PURPOSE, when) for when in (requested, now)):
                return None
            return _verified_archive(self.path)
        except (ImportError, OSError, ValueError, OverflowError, TypeError, KeyError, AttributeError):
            return None
