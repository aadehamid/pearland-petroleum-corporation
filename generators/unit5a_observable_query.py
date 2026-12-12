"""Scoped read-only observable query guard for Unit 5A (ADR-0082, ADR-0083 & INFO-001).

Enforces the five mandatory security and information boundaries when sibling consumers
(such as `tar-twin-frozen-worklist-demo`) query PPC Unit 5A observable data:

  1. Integrity and zero-TOCTOU snapshotting: verifies the exact four-file `unit5a-v2/`
     manifest (with optional `expected_manifest_sha256` pin and producer vs offline scan
     mode), zero-leak scan, and `unit_id == "5A"` payloads once on initialization and serves
     ONLY those verified in-memory bytes.
  2. Cryptographically authenticated principal session: derives `principal_id` strictly
     from an HMAC-SHA256-signed PPC session token verified with `session_secret` rather
     than trusting a caller-supplied identity or role string.
  3. Allowlisted schema-to-dataset pairing: `historian` for `ot`; `evidence` for `erp`,
     `schedule`, and `people`. Explicitly rejects `workflow_state`, `ctrm`, `dagster`,
     `silver_staging`, or arbitrary SQL/table identifiers.
  4. Allowlisted unit only (`unit_id == "5A"`). Rejects other refinery units (`4A`, `4B`, `1A`).
  5. Strict `INFO-001` `as_of_utc` cutoff invariance across OT streams AND ERP PO
     lifecycle events so future excursions or future receipts/kitting states never leak
     into earlier replays.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import hashlib
import hmac
from pathlib import Path
from typing import Any, Mapping

from generators.unit5a_review import HEADER_FIELDS
from generators.unit5a_v2_domain_bundle import verify_unit5a_v2_bundle

ALLOWED_OBSERVABLE_SCHEMAS: frozenset[str] = frozenset({"historian", "evidence"})
ALLOWED_UNIT_IDS: frozenset[str] = frozenset({"5A"})
ALLOWED_DATASETS: frozenset[str] = frozenset({"ot", "erp", "schedule", "people"})
KNOWN_ROLES: frozenset[str] = frozenset(
    {
        "Planner",
        "Operator",
        "Shift Supervisor",
        "Risk Analyst",
        "Auditor",
        "TAR Manager",
        "Contractor Reviewer",
    }
)

DEFAULT_PRINCIPAL_GRANTS: dict[str, frozenset[str]] = {
    "principal-tar-planner": frozenset({"Planner"}),
    "principal-tar-manager": frozenset({"TAR Manager", "Planner"}),
    "principal-ops-authority": frozenset({"Operator", "Shift Supervisor"}),
    "principal-risk-auditor": frozenset({"Risk Analyst", "Auditor"}),
    "principal-contractor-mech": frozenset({"Contractor Reviewer"}),
}

_DATASET_REL_PATHS: dict[str, str] = {
    "ot": "ot/unit5a-iow-telemetry-t12-t0.json",
    "erp": "erp/unit5a-erpnext-projection.json",
    "schedule": "schedule/unit5a-p6-baseline.json",
    "people": "people/unit5a-epg-roles.json",
}


class ObservableAccessError(PermissionError):
    """Raised when a query violates ADR-0082/ADR-0083 schema, unit, session, role, or cutoff boundaries."""


def issue_principal_session_token(principal_id: str, *, secret: str) -> str:
    """Issue a deterministic HMAC-SHA256 PPC session token binding `principal_id`."""
    if not principal_id or ":" in principal_id or not secret:
        raise ValueError("principal_id (without ':') and non-empty secret are required")
    sig = hmac.new(secret.encode("utf-8"), f"ppc-u5a:{principal_id}".encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{principal_id}:{sig}"


def verify_principal_session_token(session_token: str, *, secret: str) -> str:
    """Verify an HMAC-SHA256 PPC session token and return the authenticated `principal_id`."""
    if not isinstance(session_token, str) or ":" not in session_token or not secret:
        raise ObservableAccessError("Missing or malformed PPC principal session token")
    principal_id, provided_sig = session_token.rsplit(":", 1)
    expected_sig = hmac.new(
        secret.encode("utf-8"), f"ppc-u5a:{principal_id}".encode("utf-8"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(provided_sig, expected_sig):
        raise ObservableAccessError("Invalid PPC principal session token signature")
    return principal_id


def _parse_iso_utc(ts: str) -> datetime:
    cleaned = ts.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _role_allowed(reader_role: str, allowed_roles: Any) -> bool:
    if not isinstance(allowed_roles, list):
        return False
    return any(isinstance(r, str) and r == reader_role for r in allowed_roles)


def _visible_sections(doc: dict[str, Any], role: str, cutoff: datetime, *sections: str) -> list[dict[str, Any]]:
    return [
        {**copy.deepcopy(row), "_section": section}
        for section in sections for row in doc.get(section, [])
        if _role_allowed(role, row.get("allowed_roles")) and _parse_iso_utc(row["published_at_utc"]) <= cutoff
    ]


class Unit5AObservableReader:
    """Read-only, schema-scoped, session-authenticated, INFO-001-filtered Unit 5A reader."""

    def __init__(
        self,
        bundle_dir: Path,
        *,
        session_secret: str,
        principal_grants: Mapping[str, frozenset[str]] | None = None,
        expected_manifest_sha256: str | None = None,
        scan_hidden_canaries: bool = True,
    ) -> None:
        if not session_secret:
            raise ValueError("Non-empty session_secret is required for PPC principal authentication")
        self.bundle_dir = Path(bundle_dir)
        self._session_secret = session_secret
        verification = verify_unit5a_v2_bundle(
            self.bundle_dir,
            expected_manifest_sha256=expected_manifest_sha256,
            scan_hidden_canaries=scan_hidden_canaries,
        )
        self.manifest_sha256: str = str(verification["manifest_sha256"])
        self._verified_docs: dict[str, dict[str, Any]] = copy.deepcopy(verification["verified_docs"])
        grants = DEFAULT_PRINCIPAL_GRANTS if principal_grants is None else principal_grants
        self._principal_grants: dict[str, frozenset[str]] = {
            str(pid): frozenset(roles) for pid, roles in grants.items()
        }

    def _authenticate_and_authorize(self, session_token: str, requested_role: str) -> str:
        principal_id = verify_principal_session_token(session_token, secret=self._session_secret)
        granted_roles = self._principal_grants.get(principal_id)
        if not granted_roles:
            raise ObservableAccessError(f"Authenticated principal {principal_id!r} holds no Unit 5A grants")
        if requested_role not in KNOWN_ROLES:
            raise ObservableAccessError(f"Unknown reader role {requested_role!r}")
        if requested_role not in granted_roles:
            raise ObservableAccessError(
                f"Principal {principal_id!r} is not granted role {requested_role!r} "
                f"(granted: {sorted(granted_roles)})"
            )
        return requested_role

    def query(
        self,
        *,
        session_token: str,
        requested_role: str,
        schema: str,
        unit_id: str,
        dataset: str,
        as_of_utc: str,
    ) -> list[dict[str, Any]]:
        """Execute a fail-closed, session-authenticated, cutoff-invariant Unit 5A read."""
        if schema not in ALLOWED_OBSERVABLE_SCHEMAS:
            raise ObservableAccessError(
                f"Schema {schema!r} is outside the ADR-0082/ADR-0083 observable allowlist "
                f"{sorted(ALLOWED_OBSERVABLE_SCHEMAS)}"
            )
        if unit_id not in ALLOWED_UNIT_IDS:
            raise ObservableAccessError(
                f"Unit {unit_id!r} is outside the ADR-0082/ADR-0083 Unit 5A allowlist {sorted(ALLOWED_UNIT_IDS)}"
            )
        if dataset not in ALLOWED_DATASETS:
            raise ObservableAccessError(
                f"Dataset {dataset!r} is not an allowlisted Unit 5A dataset {sorted(ALLOWED_DATASETS)}"
            )
        effective_role = self._authenticate_and_authorize(session_token, requested_role)

        if dataset == "ot":
            if schema != "historian":
                raise ObservableAccessError("Dataset 'ot' must be queried via the 'historian' observable schema")
        elif schema != "evidence":
            raise ObservableAccessError(
                f"Dataset {dataset!r} must be queried via the 'evidence' observable schema"
            )

        cutoff = _parse_iso_utc(as_of_utc)
        doc = self._verified_docs[_DATASET_REL_PATHS[dataset]]
        if doc.get("unit_id") != unit_id:
            raise ObservableAccessError("Stored payload unit_id does not match requested unit_id")

        if dataset == "ot":
            out: list[dict[str, Any]] = []
            for stream in doc.get("asset_streams", []):
                if not _role_allowed(effective_role, stream.get("allowed_roles")):
                    continue
                visible_points = [
                    copy.deepcopy(pt)
                    for pt in stream.get("points", [])
                    if _parse_iso_utc(pt["published_at_utc"]) <= cutoff
                ]
                if not visible_points:
                    continue
                cum_hours = sum(int(pt["monthly_excursion_hours"]) for pt in visible_points)
                latest_status = visible_points[-1]["iow_status"]
                intrusive_req = bool(stream.get("intrusive_required_regardless_of_iow", True))
                nii_eligible_as_of = (not intrusive_req) and (cum_hours == 0)
                record: dict[str, Any] = {
                    "stream_id": stream["stream_id"],
                    "equipment_tag": stream["equipment_tag"],
                    "instrument_tag": stream["instrument_tag"],
                    "instrument_range": list(stream["instrument_range"]),
                    "opc_ua_tag": stream["opc_ua_tag"],
                    "metric_name": stream["metric_name"],
                    "unit": stream["unit"],
                    "iow_tier": stream["iow_tier"],
                    "damage_mechanism": stream["damage_mechanism"],
                    "limits": copy.deepcopy(stream["limits"]),
                    "physics_source": stream["physics_source"],
                    "cumulative_excursion_hours_as_of": cum_hours,
                    "latest_iow_status_as_of": latest_status,
                    "nii_eligible_as_of": nii_eligible_as_of,
                    "points": visible_points,
                }
                assess_ts = stream.get("assessment_published_at_utc")
                if isinstance(assess_ts, str) and _parse_iso_utc(assess_ts) <= cutoff:
                    record["nii_rationale"] = stream["nii_rationale"]
                    record["recommended_scope_action"] = stream["recommended_scope_action"]
                out.append(record)
            return out

        if dataset == "erp":
            records: list[dict[str, Any]] = []
            for rec in doc.get("purchase_orders", []):
                if not _role_allowed(effective_role, rec.get("allowed_roles")):
                    continue
                visible_events = [
                    copy.deepcopy(ev)
                    for ev in rec.get("lifecycle_events", [])
                    if _parse_iso_utc(ev["published_at_utc"]) <= cutoff
                ]
                if not visible_events:
                    continue
                latest_ev = sorted(visible_events, key=lambda e: _parse_iso_utc(e["published_at_utc"]))[-1]
                records.append(
                    {
                        "_section": "purchase_orders",
                        "po_number": rec["po_number"],
                        "item_code": rec["item_code"],
                        "equipment_tag": rec["equipment_tag"],
                        "supplier": rec["supplier"],
                        "ordered_at_utc": rec["ordered_at_utc"],
                        "promised_eta_utc": rec["promised_eta_utc"],
                        "lead_time_weeks": rec["lead_time_weeks"],
                        "warehouse": rec["warehouse"],
                        "status": latest_ev["status"],
                        "kitting_status": latest_ev["kitting_status"],
                        "status_as_of_utc": latest_ev["published_at_utc"],
                        "lifecycle_events": visible_events,
                    }
                )
            records.extend(_visible_sections(
                doc, effective_role, cutoff, "substitutions", "shadow_work_orders", "historical_actuals_2025", "review_records",
            ))
            return records

        if dataset == "schedule":
            records = []
            if (doc.get("evidence_revision") and _role_allowed(effective_role, doc["allowed_roles"])
                    and _parse_iso_utc(doc["published_at_utc"]) <= cutoff):
                header = {key: copy.deepcopy(doc[key]) for key in HEADER_FIELDS}
                records.append({**header, "_section": "header"})
            records.extend(_visible_sections(
                doc, effective_role, cutoff, "activities", "logistics_objects", "permits", "shift_reviews",
            ))
            econ = doc.get("economics")
            if (
                isinstance(econ, dict)
                and _role_allowed(effective_role, econ.get("allowed_roles"))
                and _parse_iso_utc(econ["published_at_utc"]) <= cutoff
            ):
                enriched_econ = copy.deepcopy(econ)
                enriched_econ["_section"] = "economics"
                records.append(enriched_econ)
            return records

        # dataset == "people"
        if not _role_allowed(effective_role, doc.get("allowed_roles")):
            return []
        if _parse_iso_utc(doc["published_at_utc"]) > cutoff:
            return []
        return [copy.deepcopy(doc)]
