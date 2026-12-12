"""Verify PPC's planning network, the exact source files and three publication receipts."""

import json
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from .unit5a_access import delivered


def require_network_access(doc: dict, history: dict, principal: str, role: str, cutoff: datetime) -> None:
    issues = {**history, "deliveries": doc.get("deliveries")}
    if (role not in doc["allowed_roles"]
            or doc["published_at_utc"] not in delivered(issues, principal, role, "network", cutoff)
            or doc["schedule_at_utc"] not in delivered(history, principal, role, "schedule", cutoff)
            or doc["people_at_utc"] not in delivered(history, principal, role, "people", cutoff)):
        raise PermissionError("Network, schedule and people receipts are required")


def _read(path: Path, pin: str) -> dict:
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != pin:
        raise ValueError("Unexpected PPC planning issue")
    return json.loads(raw)


def read_network(path: Path, *, expected_sha256: str, source: Path, principal: str,
                 role: str, cutoff: datetime) -> dict:
    """The host supplies an external pin and an authenticated PPC principal."""
    doc = _read(path, expected_sha256)
    manifest = _read(source / "bundle_manifest.json", doc["source_manifest_sha256"])
    require_network_access(doc, manifest["access_history"], principal, role, cutoff)
    pins = {entry["path"]: entry["sha256"] for entry in manifest["files"]}
    schedule = "schedule/unit5a-p6-baseline.json"
    people = "people/unit5a-epg-roles.json"
    plan = _read(source / schedule, pins[schedule])
    trades = _read(source / people, pins[people])
    if (any(doc[k] != plan[k] for k in ("baseline_id", "event_id", "evidence_revision"))
            or plan["published_at_utc"] != doc["schedule_at_utc"]
            or trades["published_at_utc"] != doc["people_at_utc"]
            or role not in trades["allowed_roles"] or role not in plan["allowed_roles"]
            or any(role not in a["allowed_roles"] for a in plan["activities"])):
        raise PermissionError("The complete matching plan is unavailable")
    return {k: v for k, v in doc.items() if k not in ("allowed_roles", "deliveries")}
