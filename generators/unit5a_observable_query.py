"""Scoped read-only observable query guard for Unit 5A (ADR-0082, ADR-0083 & INFO-001).

Enforces the five mandatory security and information boundaries when sibling consumers
(such as `tar-twin-frozen-worklist-demo`) query PPC Unit 5A observable data:

  1. Integrity and zero-TOCTOU snapshotting: verifies the exact four-file `unit5a-v2/`
     manifest (with optional `expected_manifest_sha256` pin), zero-leak scan, and
     `unit_id == "5A"` payloads once on initialization and serves ONLY those verified
     in-memory bytes.
  2. Authenticated principal-grant enforcement: resolves `requested_role` against a
     PPC-owned `principal_grants` table rather than trusting a caller-supplied role string.
  3. Allowlisted schema-to-dataset pairing: `historian` for `ot`; `evidence` for `erp`,
     `schedule`, and `people`. Explicitly rejects `workflow_state`, `ctrm`, `dagster`,
     `silver_staging`, or arbitrary SQL/table identifiers.
  4. Allowlisted unit only (`unit_id == "5A"`). Rejects other refinery units (`4A`, `4B`, `1A`).
  5. Strict `INFO-001` `as_of_utc` cutoff invariance: returns only cutoff-visible records
     and derives all OT excursion totals and status summaries strictly from cutoff-visible
     points so future points never leak into earlier replays.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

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
    """Raised when a query violates ADR-0082/ADR-0083 schema, unit, principal, role, or cutoff boundaries."""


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


class Unit5AObservableReader:
    """Read-only, schema-scoped, principal-authenticated, INFO-001-filtered Unit 5A reader."""

    def __init__(
        self,
        bundle_dir: Path,
        *,
        principal_grants: Mapping[str, frozenset[str]] | None = None,
        expected_manifest_sha256: str | None = None,
    ) -> None:
        self.bundle_dir = Path(bundle_dir)
        verification = verify_unit5a_v2_bundle(
            self.bundle_dir,
            expected_manifest_sha256=expected_manifest_sha256,
        )
        self.manifest_sha256: str = str(verification["manifest_sha256"])
        # Snapshot verified in-memory payloads so later disk mutations cannot bypass verification (no TOCTOU)
        self._verified_docs: dict[str, dict[str, Any]] = copy.deepcopy(verification["verified_docs"])
        grants = DEFAULT_PRINCIPAL_GRANTS if principal_grants is None else principal_grants
        self._principal_grants: dict[str, frozenset[str]] = {
            str(pid): frozenset(roles) for pid, roles in grants.items()
        }

    def _authorize_role(self, principal_id: str, requested_role: str) -> str:
        granted_roles = self._principal_grants.get(principal_id)
        if not granted_roles:
            raise ObservableAccessError(f"Unknown or ungranted principal_id {principal_id!r}")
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
        principal_id: str,
        requested_role: str,
        schema: str,
        unit_id: str,
        dataset: str,
        as_of_utc: str,
    ) -> list[dict[str, Any]]:
        """Execute a fail-closed, principal-authenticated, cutoff-invariant Unit 5A read."""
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
        effective_role = self._authorize_role(principal_id, requested_role)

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
                # Recompute cumulative excursion hours strictly from cutoff-visible points (no future leaks)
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
                # Only include final-run narrative assessments once their own publication time <= cutoff
                assess_ts = stream.get("assessment_published_at_utc")
                if isinstance(assess_ts, str) and _parse_iso_utc(assess_ts) <= cutoff:
                    record["nii_rationale"] = stream["nii_rationale"]
                    record["recommended_scope_action"] = stream["recommended_scope_action"]
                out.append(record)
            return out

        if dataset == "erp":
            records: list[dict[str, Any]] = []
            for section in ("purchase_orders", "substitutions", "shadow_work_orders", "historical_actuals_2025"):
                for rec in doc.get(section, []):
                    if not _role_allowed(effective_role, rec.get("allowed_roles")):
                        continue
                    if _parse_iso_utc(rec["published_at_utc"]) <= cutoff:
                        enriched = copy.deepcopy(rec)
                        enriched["_section"] = section
                        records.append(enriched)
            return records

        if dataset == "schedule":
            records = []
            for section in ("activities", "logistics_objects", "permits"):
                for rec in doc.get(section, []):
                    if not _role_allowed(effective_role, rec.get("allowed_roles")):
                        continue
                    if _parse_iso_utc(rec["published_at_utc"]) <= cutoff:
                        enriched = copy.deepcopy(rec)
                        enriched["_section"] = section
                        records.append(enriched)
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
