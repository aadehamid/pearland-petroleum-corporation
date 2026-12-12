"""Opt-in access to the archived Scenario A dossier in a local audit fixture (ADR-0085)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import re
from typing import Any, Callable, Mapping

from lakehouse.delta.reader_as_of import AccessGrant, DeliveryReceipt, grant_allows, parse_utc_timestamp

FLOOR = "2026-11-29T02:37:40Z"
ARCHIVE_DIGEST = "16d882f9782285d09cea1a6d07cc83fd8bff02c1df9b46e88bca96f57e16bd5b"
ARCHIVE_ID = "DOSSIER-SCN-A-T125-PLANNER"
CHANNEL = "audit"
PURPOSE = "retrospective"


@dataclass(frozen=True)
class AuditArchive:
    """Server-side assignment of a file, delivery and dated permissions to one audit principal."""
    user_id: str
    path: Path
    grants: tuple[AccessGrant, ...]
    receipt: DeliveryReceipt | None
    max_audit_utc: str
    verify_reference: Callable[[], tuple[str, str, int] | None]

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
            # Only the offline audit fixture can supply the verified reference.
            # The workspace has no evaluation code or access to the underlying records.
            if self.verify_reference() != (FLOOR, ARCHIVE_DIGEST, 1905):
                return None
            with self.path.open("rb") as handle:
                raw = handle.read(1906)
            if len(raw) == 1905 and sha256(raw).hexdigest() == ARCHIVE_DIGEST:
                return raw
            return None
        except (ImportError, OSError, ValueError, OverflowError, TypeError, KeyError, AttributeError):
            return None
