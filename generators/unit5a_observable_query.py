"""Scoped read-only observable query guard for Unit 5A (ADR-0082 & INFO-001).

Enforces the four mandatory security and information boundaries when sibling consumers
(such as `tar-twin-frozen-worklist-demo`) query PPC Unit 5A observable data:

  1. Allowlisted schemas only (`historian`, `evidence`). Explicitly rejects `workflow_state`
     (including `workflow_state.users` and `workflow_state.role_assignments`), `ctrm`,
     `dagster`, `silver_staging`, or arbitrary SQL/table identifiers.
  2. Allowlisted unit only (`unit_id == "5A"`). Rejects other refinery units (`4A`, `4B`, `1A`).
  3. INFO-001 `reader_role` enforcement: rejects unknown roles and filters records by
     `allowed_roles` fail-closed.
  4. INFO-001 `as_of_utc` cutoff enforcement: strips any record or time-series point whose
     `published_at_utc` is strictly later than `as_of_utc`.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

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


class ObservableAccessError(PermissionError):
    """Raised when a query violates ADR-0082 schema, unit, role, or cutoff boundaries."""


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


from generators.unit5a_v2_domain_bundle import verify_unit5a_v2_bundle


class Unit5AObservableReader:
    """Read-only, schema-scoped, INFO-001-filtered reader over a verified `unit5a-v2/` bundle."""

    def __init__(self, bundle_dir: Path) -> None:
        self.bundle_dir = Path(bundle_dir)
        verify_unit5a_v2_bundle(self.bundle_dir)
        self._paths = {
            "ot": self.bundle_dir / "ot" / "unit5a-iow-telemetry-t12-t0.json",
            "erp": self.bundle_dir / "erp" / "unit5a-erpnext-projection.json",
            "schedule": self.bundle_dir / "schedule" / "unit5a-p6-baseline.json",
            "people": self.bundle_dir / "people" / "unit5a-epg-roles.json",
        }

    def query(
        self,
        *,
        schema: str,
        unit_id: str,
        dataset: str,
        reader_role: str,
        as_of_utc: str,
    ) -> list[dict[str, Any]]:
        """Execute a fail-closed, role- and cutoff-filtered read of Unit 5A observable records."""
        if schema not in ALLOWED_OBSERVABLE_SCHEMAS:
            raise ObservableAccessError(
                f"Schema {schema!r} is outside the ADR-0082 Unit 5A observable allowlist "
                f"{sorted(ALLOWED_OBSERVABLE_SCHEMAS)}"
            )
        if unit_id not in ALLOWED_UNIT_IDS:
            raise ObservableAccessError(
                f"Unit {unit_id!r} is outside the ADR-0082 Unit 5A allowlist {sorted(ALLOWED_UNIT_IDS)}"
            )
        if dataset not in ALLOWED_DATASETS:
            raise ObservableAccessError(
                f"Dataset {dataset!r} is not an allowlisted Unit 5A dataset {sorted(ALLOWED_DATASETS)}"
            )
        if reader_role not in KNOWN_ROLES:
            raise ObservableAccessError(f"Unknown or unauthorized reader_role {reader_role!r}")

        cutoff = _parse_iso_utc(as_of_utc)
        doc = json.loads(self._paths[dataset].read_text(encoding="utf-8"))

        if dataset == "ot":
            if schema != "historian":
                raise ObservableAccessError("Dataset 'ot' must be queried via the 'historian' observable schema")
        elif schema != "evidence":
            raise ObservableAccessError(
                f"Dataset {dataset!r} must be queried via the 'evidence' observable schema"
            )

        if dataset == "ot":
            out: list[dict[str, Any]] = []
            for stream in doc.get("asset_streams", []):
                if not _role_allowed(reader_role, stream.get("allowed_roles")):
                    continue
                visible_points = [
                    copy.deepcopy(pt)
                    for pt in stream.get("points", [])
                    if _parse_iso_utc(pt["published_at_utc"]) <= cutoff
                ]
                if not visible_points:
                    continue
                row = copy.deepcopy(stream)
                row["points"] = visible_points
                row["cumulative_excursion_hours_as_of"] = visible_points[-1]["cumulative_excursion_hours"]
                out.append(row)
            return out

        if dataset == "erp":
            records: list[dict[str, Any]] = []
            for section in ("purchase_orders", "substitutions", "shadow_work_orders", "historical_actuals_2025"):
                for rec in doc.get(section, []):
                    if not _role_allowed(reader_role, rec.get("allowed_roles")):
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
                    if not _role_allowed(reader_role, rec.get("allowed_roles")):
                        continue
                    if _parse_iso_utc(rec["published_at_utc"]) <= cutoff:
                        enriched = copy.deepcopy(rec)
                        enriched["_section"] = section
                        records.append(enriched)
            econ = doc.get("economics")
            if (
                isinstance(econ, dict)
                and _role_allowed(reader_role, econ.get("allowed_roles"))
                and _parse_iso_utc(econ["published_at_utc"]) <= cutoff
            ):
                enriched_econ = copy.deepcopy(econ)
                enriched_econ["_section"] = "economics"
                records.append(enriched_econ)
            return records

        # dataset == "people"
        if not _role_allowed(reader_role, doc.get("allowed_roles")):
            return []
        if _parse_iso_utc(doc["published_at_utc"]) > cutoff:
            return []
        return [copy.deepcopy(doc)]
