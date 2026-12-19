#!/usr/bin/env python3
"""Cutoff-scoped, RBAC-filtered PPC-018 Observable Evidence & Reports service.

Serves strictly observable artifacts from the prebuilt 384-document PPC-018 index
(`r2://pearland-petroleum-corp/...`, zero access to restricted evaluation storage or
`generators/` modules) with fail-closed enforcement of:
1. Observable-tier and observable-bucket URI invariants (ADR-0057 / ADR-0068 Condition 11).
2. All five INFO-001/ECE monotonic timestamps <= effective_cutoff_utc (`authored_at`,
   `recorded_at`, `published_at`, `delivered_at`, `ingested_at`), preserving the exact
   60-second ingestion-lag boundary (`ingested_at = delivered_at + 60s`).
3. Server-side logical-clock ceiling clamping (`min(requested_cutoff, max_logical_cutoff)`)
   on current-horizon scenarios while allowing historical 2017 Scenario C replay.
4. Fail-closed server-verified RBAC filtering separating executive/commercial-sensitive
   families (`Commercial/Trading`, `Finance/O2C`) from general operational/planning roles.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import html
import json
from pathlib import Path
import threading
from typing import Any, Callable, Mapping

from lakehouse.delta.reader_as_of import parse_utc_timestamp

OBSERVABLE_R2_PREFIX = "r2://pearland-petroleum-corp/"
MIN_INGESTION_LAG_SECONDS = 60
MIN_INGESTION_LAG_MICROS = MIN_INGESTION_LAG_SECONDS * 1_000_000
_UTC_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
DEFAULT_OBSERVABLE_INDEX_PATH = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "golden"
    / "ppc018_observable_catalog_index.json.gz"
)
FORBIDDEN_RUNTIME_TOKENS: tuple[str, ...] = (
    "-hidden",
    "/hidden/",
    "ground_truth",
    "oracle_id",
    "planted_fault",
    "canonical_fault",
)
REQUIRED_FIVE_TIMESTAMPS: tuple[str, ...] = (
    "authored_at",
    "recorded_at",
    "published_at",
    "delivered_at",
    "ingested_at",
)

# Executive / commercial-sensitive artifact families (matching ADR-0052 RBAC boundaries)
COMMERCIAL_RESTRICTED_FAMILIES: frozenset[str] = frozenset(
    {"Commercial/Trading", "Finance/O2C"}
)

EXECUTIVE_COMMERCIAL_ROLES: frozenset[str] = frozenset(
    {
        "VP Supply and Operations",
        "Commercial Manager",
        "Risk Analyst",
        "Auditor",
    }
)

OPERATIONAL_WORKSPACE_ROLES: frozenset[str] = frozenset(
    {
        "Planner",
        "Operator",
        "Shift Supervisor",
        "Refinery Operations Manager",
        "VCO CI Manager",
        "Lab Coordinator",
        "IDENTITY_STEWARD",
        "Agent",
    }
) | EXECUTIVE_COMMERCIAL_ROLES


def parse_utc(ts: Any) -> datetime | None:
    """Parse timezone-aware ISO-8601 UTC timestamp; return None fail-closed on any invalid input."""
    try:
        return parse_utc_timestamp(ts)
    except ValueError:
        return None


def format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def to_utc_micros(dt: datetime) -> int:
    """Convert timezone-aware UTC datetime to exact integer microseconds since Unix epoch."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"Expected timezone-aware datetime, got naive {dt!r}")
    delta = dt.astimezone(timezone.utc) - _UTC_EPOCH
    return delta // timedelta(microseconds=1)


def effective_roles_for_artifact(artifact: Mapping[str, Any]) -> frozenset[str]:
    """Derive the authoritative server-side RBAC role set for an observable PPC-018 artifact.

    Enforces artifact-level `allowed_roles` first (never replacing a narrow artifact ACL with
    family-wide roles), maps workspace oversight aliases only when their corresponding catalog
    roles are explicitly present in `allowed_roles`, and then intersects with the family ceiling
    (`EXECUTIVE_COMMERCIAL_ROLES` for `Commercial/Trading` and `Finance/O2C`).
    """
    family = str(artifact.get("artifact_family", ""))
    raw_allowed = artifact.get("allowed_roles")
    if isinstance(raw_allowed, (str, bytes, bytearray, Mapping)) or not isinstance(
        raw_allowed, (list, tuple, set, frozenset)
    ):
        return frozenset()
    base_allowed = {str(r) for r in raw_allowed if isinstance(r, str) and r}
    if not base_allowed:
        return frozenset()

    expanded = set(base_allowed)
    # Workspace oversight aliases apply ONLY when the artifact already grants the underlying
    # commercial/operational catalog roles; narrow artifact ACLs (e.g. ["Auditor"]) stay narrow.
    if {"Commercial Manager", "VCO CI Manager"}.issubset(base_allowed):
        expanded.add("VP Supply and Operations")
    if {"Shift Supervisor", "Operator"}.issubset(base_allowed):
        expanded.add("Refinery Operations Manager")

    if family in COMMERCIAL_RESTRICTED_FAMILIES:
        return frozenset(expanded & EXECUTIVE_COMMERCIAL_ROLES)
    return frozenset(expanded & OPERATIONAL_WORKSPACE_ROLES)


def evaluate_admission_formula(
    *,
    is_observable: Any,
    uri_ok: Any,
    t_auth: Any,
    t_rec: Any,
    t_pub: Any,
    t_deliv: Any,
    t_ing: Any,
    req_cutoff: Any,
    max_clock: Any,
    role_ok: Any,
    and_op: Callable[..., Any],
    min_op: Callable[[Any, Any], Any],
    min_ingestion_lag_units: int = MIN_INGESTION_LAG_MICROS,
) -> Any:
    """Single canonical admission predicate executed both concretely at runtime and symbolically in Z3."""
    eff_cutoff = min_op(req_cutoff, max_clock)
    return and_op(
        is_observable,
        uri_ok,
        t_auth <= t_rec,
        t_rec <= t_pub,
        t_pub <= t_deliv,
        t_deliv + min_ingestion_lag_units <= t_ing,
        t_auth <= eff_cutoff,
        t_rec <= eff_cutoff,
        t_pub <= eff_cutoff,
        t_deliv <= eff_cutoff,
        t_ing <= eff_cutoff,
        role_ok,
    )


def resolve_effective_cutoff(
    *,
    requested_cutoff_utc: str,
    max_logical_cutoff_utc: str,
) -> tuple[datetime, bool]:
    """Clamp requested cutoff against the server's logical-clock ceiling (fail-closed)."""
    req_dt = parse_utc(requested_cutoff_utc)
    max_dt = parse_utc(max_logical_cutoff_utc)
    if req_dt is None:
        raise ValueError(f"Invalid timezone-aware UTC cutoff_utc: {requested_cutoff_utc!r}")
    if max_dt is None:
        raise ValueError(f"Invalid max_logical_cutoff_utc: {max_logical_cutoff_utc!r}")
    if req_dt > max_dt:
        return max_dt, True
    return req_dt, False


def _count_forbidden_runtime_tokens(obj: Any) -> int:
    """Count forbidden non-observable markers recursively in runtime payloads."""
    if isinstance(obj, str):
        low = obj.lower()
        return sum(1 for tok in FORBIDDEN_RUNTIME_TOKENS if tok in low)
    if isinstance(obj, Mapping):
        total = 0
        for k, v in obj.items():
            total += _count_forbidden_runtime_tokens(str(k))
            total += _count_forbidden_runtime_tokens(v)
        return total
    if isinstance(obj, (list, tuple, set, frozenset)):
        return sum(_count_forbidden_runtime_tokens(item) for item in obj)
    return 0


def _contains_forbidden_runtime_token(obj: Any) -> bool:
    """Fail-closed recursive scan blocking any non-observable marker in runtime payloads."""
    return _count_forbidden_runtime_tokens(obj) > 0


def admit_evidence_artifact(
    artifact: Mapping[str, Any],
    *,
    reader_role: str,
    effective_cutoff: datetime,
) -> tuple[bool, str]:
    """Fail-closed formal admission predicate for PPC-018 observable evidence artifacts.

    Validates structural parseability, then gates admission through the single shared
    `evaluate_admission_formula` (also executed symbolically by Z3) using the real runtime
    booleans and exact integer-microsecond timestamps:
    1. `access_tier == "observable"` (explicitly required; missing or other tiers fail closed).
    2. `r2_uri` starts with `"r2://pearland-petroleum-corp/"` and contains zero path-traversal or
       forbidden non-observable tokens.
    3. Every timestamp in `REQUIRED_FIVE_TIMESTAMPS` (`authored_at`, `recorded_at`, `published_at`,
       `delivered_at`, `ingested_at`) parses as timezone-aware UTC, is monotonic, satisfies
       `ingested_at - delivered_at >= 60s`, and satisfies `t <= effective_cutoff`.
    4. `reader_role` is a non-empty string authorized by `effective_roles_for_artifact(artifact)`.
    """
    if not isinstance(reader_role, str) or not reader_role.strip():
        return False, "INVALID_ROLE"
    if not isinstance(effective_cutoff, datetime) or effective_cutoff.tzinfo is None or effective_cutoff.utcoffset() is None:
        return False, "INVALID_CUTOFF"

    timestamps = artifact.get("timestamps")
    if not isinstance(timestamps, Mapping):
        return False, "MISSING_TIMESTAMPS"

    parsed_ts: dict[str, datetime] = {}
    for field in REQUIRED_FIVE_TIMESTAMPS:
        dt = parse_utc(timestamps.get(field))
        if dt is None:
            return False, f"INVALID_TIMESTAMP:{field}"
        parsed_ts[field] = dt

    tier = artifact.get("access_tier")
    is_observable = tier == "observable"

    r2_uri = artifact.get("r2_uri")
    uri_prefix_ok = isinstance(r2_uri, str) and r2_uri.startswith(OBSERVABLE_R2_PREFIX)
    uri_ok = (
        uri_prefix_ok
        and (".." not in r2_uri)
        and (not _contains_forbidden_runtime_token(r2_uri))
    )

    t_auth = to_utc_micros(parsed_ts["authored_at"])
    t_rec = to_utc_micros(parsed_ts["recorded_at"])
    t_pub = to_utc_micros(parsed_ts["published_at"])
    t_deliv = to_utc_micros(parsed_ts["delivered_at"])
    t_ing = to_utc_micros(parsed_ts["ingested_at"])
    eff_micros = to_utc_micros(effective_cutoff)

    authorized_roles = effective_roles_for_artifact(artifact)
    role_ok = reader_role in authorized_roles

    # Single runtime admission gate shared with symbolic Z3 verification.
    admitted = bool(
        evaluate_admission_formula(
            is_observable=is_observable,
            uri_ok=uri_ok,
            t_auth=t_auth,
            t_rec=t_rec,
            t_pub=t_pub,
            t_deliv=t_deliv,
            t_ing=t_ing,
            req_cutoff=eff_micros,
            max_clock=eff_micros,
            role_ok=role_ok,
            and_op=lambda *clauses: all(clauses),
            min_op=min,
            min_ingestion_lag_units=MIN_INGESTION_LAG_MICROS,
        )
    )
    if admitted:
        return True, "ADMITTED"

    # Diagnostic classification after the shared formula rejects the artifact.
    if not is_observable:
        return False, "HIDDEN_OR_NON_OBSERVABLE_TIER"
    if not uri_prefix_ok:
        return False, "NON_OBSERVABLE_URI"
    if not uri_ok:
        return False, "FORBIDDEN_URI_TOKEN"
    if not (t_auth <= t_rec <= t_pub <= t_deliv <= t_ing):
        return False, "NON_MONOTONIC_TIMESTAMPS"
    if t_ing - t_deliv < MIN_INGESTION_LAG_MICROS:
        return False, "INGESTION_LAG_VIOLATION"
    for field in REQUIRED_FIVE_TIMESTAMPS:
        if to_utc_micros(parsed_ts[field]) > eff_micros:
            return False, f"POST_CUTOFF:{field}"
    if not role_ok:
        return False, "RBAC_DENIED"
    return False, "ADMISSION_FORMULA_DENIED"


def build_sandbox_preview_html(artifact: Mapping[str, Any]) -> str:
    """Build a zero-external-URL, self-contained HTML preview safe for `<iframe sandbox=\"\">`."""
    title = html.escape(str(artifact.get("title", "")))
    art_id = html.escape(str(artifact.get("artifact_id", "")))
    fmt = html.escape(str(artifact.get("file_format", "")))
    fam = html.escape(str(artifact.get("artifact_family", "")))
    prov = html.escape("/".join(artifact.get("value_provenance_classes") or ["SYNTHETIC"]))
    r2_uri = html.escape(str(artifact.get("r2_uri", "")))
    ts = artifact.get("timestamps") or {}
    ing = html.escape(str(ts.get("ingested_at", "")))

    ks = artifact.get("knowledge_state") or {}
    facts = ks.get("structured_facts") or {}
    fact_rows = "".join(
        f"<tr><th>{html.escape(str(k))}</th><td>{html.escape(str(v))}</td></tr>"
        for k, v in sorted(facts.items())
    )

    chart_svg = ""
    chart_spec = artifact.get("chart_spec")
    if isinstance(chart_spec, Mapping) and chart_spec.get("x") and chart_spec.get("y"):
        xs = list(chart_spec["x"])
        ys = [float(v) for v in chart_spec["y"]]
        max_y = max((abs(v) for v in ys), default=1.0) or 1.0
        bars: list[str] = []
        bar_w = max(36, int(480 / max(1, len(xs))) - 14)
        for idx, (label, val) in enumerate(zip(xs, ys)):
            h = max(6, int((abs(val) / max_y) * 120))
            x_pos = 30 + idx * (bar_w + 14)
            y_pos = 140 - h
            bars.append(
                f'<rect x="{x_pos}" y="{y_pos}" width="{bar_w}" height="{h}" fill="#0f766e" rx="3"/>'
                f'<text x="{x_pos + bar_w // 2}" y="158" text-anchor="middle" font-size="11" fill="#334155">'
                f"{html.escape(str(label))}</text>"
                f'<text x="{x_pos + bar_w // 2}" y="{y_pos - 4}" text-anchor="middle" font-size="10" fill="#0f172a">'
                f"{val:,.1f}</text>"
            )
        chart_title = html.escape(str(chart_spec.get("chart_title", title)))
        chart_svg = (
            f"<h3>{chart_title}</h3>"
            f'<svg viewBox="0 0 560 175" width="100%" height="175" role="img" aria-label="{chart_title}">'
            + "".join(bars)
            + "</svg>"
        )

    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<style>"
        "body{font-family:system-ui,-apple-system,sans-serif;margin:14px;color:#0f172a;background:#f8fafc;}"
        ".banner{background:#e2e8f0;padding:8px 10px;border-radius:6px;font-size:12px;margin-bottom:12px;}"
        "table{border-collapse:collapse;width:100%;font-size:12px;background:#fff;}"
        "th,td{border:1px solid #cbd5e1;padding:6px 8px;text-align:left;}"
        "th{background:#f1f5f9;width:38%;}"
        "</style></head><body>"
        f"<div class='banner'><strong>{art_id}</strong> | {fmt} | {fam} | Provenance: {prov} | Ingested: {ing}<br>"
        f"<code>{r2_uri}</code></div>"
        f"<h2>{title}</h2>"
        f"{chart_svg}"
        f"<table><tbody>{fact_rows}</tbody></table>"
        "</body></html>"
    )


class ObservableEvidenceService:
    """Thread-safe, lazily cached server-side service over the 384 observable PPC-018 artifacts."""

    def __init__(
        self,
        *,
        max_logical_cutoff_utc: str = "2026-06-15T12:00:00Z",
        index_path: Path | None = None,
    ) -> None:
        self._max_logical_cutoff_utc = max_logical_cutoff_utc
        self._index_path = index_path or DEFAULT_OBSERVABLE_INDEX_PATH
        self._lock = threading.Lock()
        self._catalog: list[dict[str, Any]] | None = None

    def _ensure_loaded(self) -> list[dict[str, Any]]:
        if self._catalog is not None:
            return self._catalog
        with self._lock:
            if self._catalog is not None:
                return self._catalog
            with gzip.open(self._index_path, "rt", encoding="utf-8") as fh:
                index_data = json.load(fh)
            if not isinstance(index_data, Mapping) or index_data.get("provenance_class") != "SYNTHETIC":
                raise RuntimeError("Invalid observable PPC-018 catalog index provenance or structure")
            raw_docs = index_data.get("documents")
            if not isinstance(raw_docs, list):
                raise RuntimeError("Observable PPC-018 catalog index missing documents list")
            docs = [dict(d) for d in raw_docs if isinstance(d, Mapping)]
            self._catalog = docs
            return docs

    def _admitted(self, reader_role: str, cutoff: datetime) -> list[dict[str, Any]]:
        # A later version of the same ID must not shadow an earlier, visible document.
        visible = []
        seen = set()
        for doc in self._ensure_loaded():
            if not admit_evidence_artifact(doc, reader_role=reader_role, effective_cutoff=cutoff)[0]:
                continue
            key = doc.get("artifact_id")
            if not isinstance(key, str) or not key or key in seen or _contains_forbidden_runtime_token(doc):
                raise RuntimeError("Invalid or ambiguous admitted evidence")
            seen.add(key)
            visible.append(doc)
        return visible

    def list_evidence(
        self,
        *,
        reader_role: str,
        cutoff_utc: str,
        scenario_id: str | None = None,
        file_format: str | None = None,
        family: str | None = None,
        query: str | None = None,
    ) -> dict[str, Any]:
        eff_dt, clamped = resolve_effective_cutoff(
            requested_cutoff_utc=cutoff_utc,
            max_logical_cutoff_utc=self._max_logical_cutoff_utc,
        )
        eff_iso = format_utc(eff_dt)

        q_low = query.strip().lower() if isinstance(query, str) and query.strip() else None
        admitted_all = self._admitted(reader_role, eff_dt)
        catalog_items = []
        filtered: list[dict[str, Any]] = []
        format_counts: dict[str, int] = {}
        scenario_counts: dict[str, int] = {}

        for doc in admitted_all:
            fmt = str(doc["file_format"])
            scn = str(doc["scenario_id"])
            format_counts[fmt] = format_counts.get(fmt, 0) + 1
            scenario_counts[scn] = scenario_counts.get(scn, 0) + 1

            item = {
                "artifact_id": doc["artifact_id"],
                "title": doc["title"],
                "artifact_family": doc["artifact_family"],
                "artifact_type": doc["artifact_type"],
                "file_format": fmt,
                "media_type": doc["media_type"],
                "locator_kind": doc["locator_kind"],
                "scenario_id": scn,
                "batch_key": doc["batch_key"],
                "author_role": doc["author_role"],
                "author_name": doc["author_name"],
                "r2_uri": doc["r2_uri"],
                "access_tier": doc.get("access_tier"),
                "sensitivity": (
                    "EXECUTIVE_COMMERCIAL"
                    if doc["artifact_family"] in COMMERCIAL_RESTRICTED_FAMILIES
                    else "OPERATIONAL_OBSERVABLE"
                ),
                "value_provenance_classes": list(doc.get("value_provenance_classes") or ["SYNTHETIC"]),
                "timestamps": dict(doc["timestamps"]),
                "decision_ids": list(doc.get("decision_ids") or []),
                "has_plotly_chart": bool(doc.get("chart_spec")),
            }
            catalog_items.append(item)
            if scenario_id and scenario_id != "ALL" and scn != scenario_id:
                continue
            if file_format and file_format != "ALL" and fmt != file_format:
                continue
            if family and family != "ALL" and str(doc["artifact_family"]) != family:
                continue
            if q_low:
                hay = f"{doc['artifact_id']} {doc['title']} {doc['artifact_family']} {scn} {fmt}".lower()
                if q_low not in hay:
                    continue

            filtered.append(item)

        filtered.sort(
            key=lambda r: (parse_utc_timestamp(r["timestamps"]["ingested_at"]), str(r["artifact_id"])), reverse=True
        )

        hidden_tier_count = sum(
            1 for doc in admitted_all if doc.get("access_tier") != "observable"
        )
        payload = {
            "provenance_class": "SYNTHETIC",
            # Bind the directory the role can browse, independently of the current search.
            "catalog_digest_sha256": hashlib.sha256(json.dumps(
                sorted(catalog_items, key=lambda row: row["artifact_id"]),
                sort_keys=True, separators=(",", ":"),
            ).encode()).hexdigest(),
            "reader_role": reader_role,
            "requested_cutoff_utc": cutoff_utc,
            "effective_cutoff_utc": eff_iso,
            "clamped_by_logical_clock": clamped,
            "total_catalog_count": len(admitted_all),
            "admitted_count": len(admitted_all),
            "filtered_count": len(filtered),
            "hidden_tier_count": hidden_tier_count,
            "plotly_report_count": format_counts.get("plotly_html", 0),
            "format_counts": dict(sorted(format_counts.items())),
            "scenario_counts": dict(sorted(scenario_counts.items())),
            "available_scenarios": sorted(scenario_counts.keys()),
            "available_formats": sorted(format_counts.keys()),
            "items": filtered,
        }
        leak_count = _count_forbidden_runtime_tokens(payload)
        payload["hidden_leaks"] = leak_count
        if hidden_tier_count > 0 or leak_count > 0:
            raise RuntimeError("Forbidden non-observable token detected in evidence listing response")
        return payload

    def get_evidence_preview(
        self,
        *,
        artifact_id: str,
        reader_role: str,
        cutoff_utc: str,
    ) -> dict[str, Any]:
        eff_dt, clamped = resolve_effective_cutoff(
            requested_cutoff_utc=cutoff_utc,
            max_logical_cutoff_utc=self._max_logical_cutoff_utc,
        )
        doc = next((d for d in self._admitted(reader_role, eff_dt) if d["artifact_id"] == artifact_id), None)
        if doc is None:
            raise KeyError(f"Evidence artifact not available at cutoff: {artifact_id}")

        ks = doc.get("knowledge_state") or {}
        payload = {
            "provenance_class": "SYNTHETIC",
            "artifact_id": doc["artifact_id"],
            "title": doc["title"],
            "artifact_family": doc["artifact_family"],
            "artifact_type": doc["artifact_type"],
            "file_format": doc["file_format"],
            "media_type": doc["media_type"],
            "locator_kind": doc["locator_kind"],
            "scenario_id": doc["scenario_id"],
            "batch_key": doc["batch_key"],
            "author_role": doc["author_role"],
            "author_name": doc["author_name"],
            "author_dept": doc["author_dept"],
            "r2_uri": doc["r2_uri"],
            "access_tier": doc.get("access_tier"),
            "sensitivity": (
                "EXECUTIVE_COMMERCIAL"
                if doc["artifact_family"] in COMMERCIAL_RESTRICTED_FAMILIES
                else "OPERATIONAL_OBSERVABLE"
            ),
            "effective_cutoff_utc": format_utc(eff_dt),
            "clamped_by_logical_clock": clamped,
            "reader_role": reader_role,
            "value_provenance_classes": list(doc.get("value_provenance_classes") or ["SYNTHETIC"]),
            "timestamps": dict(doc["timestamps"]),
            "decision_ids": list(doc.get("decision_ids") or []),
            "entity_refs": list(doc.get("entity_refs") or []),
            "structured_facts": dict(ks.get("structured_facts") or {}),
            "table_rows": list(ks.get("table_rows") or []),
            "stale_or_disputed_note": ks.get("stale_or_disputed_note"),
            "chart_spec": doc.get("chart_spec"),
            "sandbox_html": build_sandbox_preview_html(doc),
        }
        leak_count = _count_forbidden_runtime_tokens(payload)
        payload["hidden_leaks"] = leak_count
        if doc.get("access_tier") != "observable" or leak_count > 0:
            raise RuntimeError("Forbidden non-observable token detected in evidence preview response")
        return payload
