#!/usr/bin/env python3
"""EDI Provisional Adapter CFG-0 Adoption Handler (WP-2, EDI-001 §2–§4, B7, J12).

Validates WP-1's structured DEXPI CFG-0 engineering topology (`fixtures/golden/cfg0_dexpi_topology.json`),
enforces directed graph and bidirectional pump-line integrity, computes deterministic keyed topology
diffs (including crosswalk omissions), rejects self-pinned digests, compares the adopted canonical
digest against an independently pinned upstream CFG-0 digest (B7), enforces per-branch
`expected_prior_configuration` optimistic concurrency (EDI-001 §3), binds full adoption request
fields against replay mutation, enforces strict UTC temporal gating (`effective_at_utc` and
`known_at_utc`), supports audited rollback to previously adopted branch configurations, and persists
idempotent EDI-001 §2/§4 adoption receipts in SQLite across process restarts.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from lakehouse.delta.reader_as_of import parse_utc_timestamp


EDI_PROVISIONAL_COMMIT = "12a4a6a"
PINNED_WP1B_CFG0_DIGEST = "f355152dd35019f0d83245eb1b13c754a4172d99e1b24c47a97402f76a8fb2b0"

_SELF_PIN_MARKERS = frozenset(
    {
        "self",
        "self_pin",
        "self-pin",
        "self_pinned",
        "self-pinned",
        "candidate",
        "incoming",
        "payload",
        "none",
        "unknown",
    }
)

ADOPTION_BINDING_FIELDS = (
    "action",
    "world_id",
    "branch_id",
    "request_id",
    "edi_publication_id",
    "configuration_id",
    "expected_prior_configuration",
    "authorized_actor",
    "source_approval_evidence",
    "effective_at_utc",
    "known_at_utc",
    "expected_cfg0_digest",
    "adopted_digest",
    "pin_source",
)


def canonical_cfg0_digest(topology: Mapping[str, Any]) -> str:
    """Compute canonical SHA-256 digest over CFG-0 configuration_id, site_id, equipment, and piping_connections."""
    equipment = topology.get("equipment", [])
    connections = topology.get("piping_connections", [])
    core = {
        "configuration_id": str(topology["configuration_id"]),
        "site_id": str(topology["site_id"]),
        "equipment": sorted(equipment, key=lambda x: str(x["tag"])),
        "piping_connections": sorted(connections, key=lambda x: str(x["id"])),
    }
    return hashlib.sha256(
        json.dumps(core, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _is_nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and value.strip() != ""


def validate_cfg0_integrity(topology: Mapping[str, Any]) -> None:
    """Validate CFG-0 graph integrity and bidirectional pump/line bindings, raising ValueError on defects."""
    if not isinstance(topology, Mapping):
        raise ValueError("EDI-001: CFG-0 topology must be a mapping")

    errors: list[str] = []
    if not _is_nonempty_str(topology.get("configuration_id")):
        errors.append("configuration_id must be a non-empty string")
    if not _is_nonempty_str(topology.get("site_id")):
        errors.append("site_id must be a non-empty string")

    equipment = topology.get("equipment")
    connections = topology.get("piping_connections")
    if not isinstance(equipment, list) or not equipment:
        raise ValueError("EDI-001: CFG-0 topology must declare non-empty equipment list")
    if not isinstance(connections, list) or not connections:
        raise ValueError("EDI-001: CFG-0 topology must declare non-empty piping_connections list")
    equip_by_tag: dict[str, Mapping[str, Any]] = {}
    for idx, item in enumerate(equipment):
        if not isinstance(item, Mapping):
            errors.append(f"equipment[{idx}] is not a mapping")
            continue
        tag = item.get("tag")
        if not _is_nonempty_str(tag):
            errors.append(f"equipment[{idx}] has missing or blank tag")
            continue
        if tag in equip_by_tag:
            errors.append(f"duplicate equipment tag: {tag}")
            continue
        equip_by_tag[tag] = item

    conn_by_id: dict[str, Mapping[str, Any]] = {}
    conn_pumps: dict[str, list[str]] = {}
    for idx, conn in enumerate(connections):
        if not isinstance(conn, Mapping):
            errors.append(f"piping_connections[{idx}] is not a mapping")
            continue
        cid = conn.get("id")
        if not _is_nonempty_str(cid):
            errors.append(f"piping_connections[{idx}] has missing or blank id")
            continue
        if cid in conn_by_id:
            errors.append(f"duplicate piping_connection id: {cid}")
            continue
        conn_by_id[cid] = conn

        raw_pumps = conn.get("pumps", [])
        if not isinstance(raw_pumps, list):
            errors.append(f"piping_connection {cid} pumps must be a list")
            conn_pumps[cid] = []
            continue
        pumps: list[str] = []
        seen_on_conn: set[str] = set()
        for p_idx, pid in enumerate(raw_pumps):
            if not _is_nonempty_str(pid):
                errors.append(f"piping_connection {cid} pumps[{p_idx}] is missing or blank")
                continue
            if pid in seen_on_conn:
                errors.append(f"piping_connection {cid} lists duplicate pump {pid}")
                continue
            seen_on_conn.add(pid)
            pumps.append(pid)
        conn_pumps[cid] = pumps

    node_ids = set(equip_by_tag)
    conn_ids = set(conn_by_id)

    for tag in sorted(equip_by_tag):
        item = equip_by_tag[tag]
        if "parent_unit" in item and item["parent_unit"] is not None:
            parent = item["parent_unit"]
            if not _is_nonempty_str(parent) or parent not in node_ids:
                errors.append(f"equipment {tag} has dangling parent_unit: {parent!r}")
            elif parent == tag:
                errors.append(f"equipment {tag} cannot reference itself as parent_unit")
        if "line_id" in item and item["line_id"] is not None:
            line_id = item["line_id"]
            if not _is_nonempty_str(line_id) or line_id not in conn_ids:
                errors.append(f"equipment {tag} has dangling line_id: {line_id!r}")
            elif tag not in conn_pumps.get(line_id, []):
                errors.append(f"equipment {tag} declares line_id {line_id!r} but connection omits pump")

    for cid in sorted(conn_by_id):
        conn = conn_by_id[cid]
        src = conn.get("from")
        dst = conn.get("to")
        if not _is_nonempty_str(src) or src not in node_ids:
            errors.append(f"piping_connection {cid} has dangling from: {src!r}")
        if not _is_nonempty_str(dst) or dst not in node_ids:
            errors.append(f"piping_connection {cid} has dangling to: {dst!r}")
        if _is_nonempty_str(src) and _is_nonempty_str(dst) and src == dst:
            errors.append(f"piping_connection {cid} is a self-loop on {src!r}")
        for pid in conn_pumps[cid]:
            if pid not in node_ids:
                errors.append(f"piping_connection {cid} has dangling pump: {pid!r}")
            else:
                pump_line = equip_by_tag[pid].get("line_id")
                if pump_line != cid:
                    errors.append(
                        f"piping_connection {cid} lists pump {pid} with mismatched line_id: {pump_line!r}"
                    )

    if errors:
        raise ValueError(f"EDI-001: CFG-0 topology integrity violation: {'; '.join(errors)}")


_MISSING = object()


def _values_equal(left: Any, right: Any) -> bool:
    if left is _MISSING or right is _MISSING:
        return left is right
    if type(left) is bool or type(right) is bool:
        return type(left) is type(right) and left == right
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        if set(left) != set(right):
            return False
        return all(_values_equal(left[k], right[k]) for k in left)
    if isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            return False
        return all(_values_equal(a, b) for a, b in zip(left, right))
    return left == right


def _diff_mapping_fields(
    expected_item: Mapping[str, Any],
    candidate_item: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    changed: dict[str, dict[str, Any]] = {}
    for field in sorted(set(expected_item) | set(candidate_item)):
        exp_present = field in expected_item
        cand_present = field in candidate_item
        exp_val = expected_item[field] if exp_present else _MISSING
        cand_val = candidate_item[field] if cand_present else _MISSING
        if not _values_equal(exp_val, cand_val):
            entry: dict[str, Any] = {
                "expected": exp_val if exp_present else None,
                "candidate": cand_val if cand_present else None,
            }
            if exp_present != cand_present:
                entry["expected_present"] = exp_present
                entry["candidate_present"] = cand_present
            changed[field] = entry
    return changed


def _index_by_key(
    items: Any,
    key_field: str,
) -> tuple[dict[str, Mapping[str, Any]], list[dict[str, Any]]]:
    indexed: dict[str, Mapping[str, Any]] = {}
    issues: list[dict[str, Any]] = []
    if not isinstance(items, list):
        issues.append({"issue": "not_a_list", "key_field": key_field, "value_type": type(items).__name__})
        return indexed, issues
    for idx, item in enumerate(items):
        if not isinstance(item, Mapping):
            issues.append({"issue": "not_a_mapping", "key_field": key_field, "index": idx})
            continue
        key = item.get(key_field)
        if not _is_nonempty_str(key):
            issues.append({"issue": "invalid_key", "key_field": key_field, "index": idx, "key": key})
            continue
        assert isinstance(key, str)
        if key in indexed:
            issues.append({"issue": "duplicate_key", "key_field": key_field, "index": idx, "key": key})
            continue
        indexed[key] = item
    return indexed, issues


def diff_cfg0_topologies(
    expected: Mapping[str, Any],
    candidate: Mapping[str, Any],
) -> dict[str, Any]:
    """Compute a deterministic diff keyed by equipment tag and piping connection id."""
    exp_eq, exp_eq_issues = _index_by_key(expected.get("equipment", []), "tag")
    cand_eq, cand_eq_issues = _index_by_key(candidate.get("equipment", []), "tag")
    exp_conn, exp_conn_issues = _index_by_key(expected.get("piping_connections", []), "id")
    cand_conn, cand_conn_issues = _index_by_key(candidate.get("piping_connections", []), "id")

    structural_issues: list[dict[str, Any]] = []
    for side, kind, issues in (
        ("expected", "equipment", exp_eq_issues),
        ("candidate", "equipment", cand_eq_issues),
        ("expected", "piping_connection", exp_conn_issues),
        ("candidate", "piping_connection", cand_conn_issues),
    ):
        for issue in issues:
            structural_issues.append({"side": side, "kind": kind, **issue})

    eq_added = sorted(set(cand_eq) - set(exp_eq))
    eq_removed = sorted(set(exp_eq) - set(cand_eq))
    eq_changed: dict[str, dict[str, dict[str, Any]]] = {}
    for tag in sorted(set(exp_eq) & set(cand_eq)):
        field_diff = _diff_mapping_fields(exp_eq[tag], cand_eq[tag])
        if field_diff:
            eq_changed[tag] = field_diff

    conn_added = sorted(set(cand_conn) - set(exp_conn))
    conn_removed = sorted(set(exp_conn) - set(cand_conn))
    conn_changed: dict[str, dict[str, dict[str, Any]]] = {}
    reversed_connections: list[str] = []
    for cid in sorted(set(exp_conn) & set(cand_conn)):
        field_diff = _diff_mapping_fields(exp_conn[cid], cand_conn[cid])
        if field_diff:
            conn_changed[cid] = field_diff
        exp_from = exp_conn[cid].get("from")
        exp_to = exp_conn[cid].get("to")
        cand_from = cand_conn[cid].get("from")
        cand_to = cand_conn[cid].get("to")
        if exp_from != exp_to and exp_from == cand_to and exp_to == cand_from:
            reversed_connections.append(cid)

    metadata_changed: dict[str, dict[str, Any]] = {}
    for field in ("configuration_id", "site_id"):
        exp_present = field in expected
        cand_present = field in candidate
        exp_val = expected[field] if exp_present else _MISSING
        cand_val = candidate[field] if cand_present else _MISSING
        if not _values_equal(exp_val, cand_val):
            entry = {
                "expected": exp_val if exp_present else None,
                "candidate": cand_val if cand_present else None,
            }
            if exp_present != cand_present:
                entry["expected_present"] = exp_present
                entry["candidate_present"] = cand_present
            metadata_changed[field] = entry

    crosswalk_omissions: list[dict[str, str]] = [
        {"kind": "equipment", "tag": tag} for tag in eq_removed
    ] + [
        {"kind": "piping_connection", "id": cid} for cid in conn_removed
    ]

    identical = not (
        metadata_changed
        or eq_added
        or eq_removed
        or eq_changed
        or conn_added
        or conn_removed
        or conn_changed
        or structural_issues
    )
    return {
        "identical": identical,
        "metadata_changed": metadata_changed,
        "equipment": {
            "added": eq_added,
            "removed": eq_removed,
            "changed": eq_changed,
        },
        "piping_connections": {
            "added": conn_added,
            "removed": conn_removed,
            "changed": conn_changed,
            "reversed": reversed_connections,
        },
        "crosswalk_omissions": crosswalk_omissions,
        "structural_issues": structural_issues,
    }


def is_self_pinned(
    pin_source: str | None,
    candidate_source_id: str | None = None,
    *,
    expected_digest: str | None = None,
    candidate_digest: str | None = None,
) -> bool:
    """Return True when pin provenance is missing, self-referential, or matches the candidate source."""
    if not _is_nonempty_str(pin_source):
        return True
    assert isinstance(pin_source, str)
    norm_pin = pin_source.strip().lower()
    if norm_pin in _SELF_PIN_MARKERS:
        return True
    if _is_nonempty_str(candidate_source_id):
        assert isinstance(candidate_source_id, str)
        if norm_pin == candidate_source_id.strip().lower():
            return True
    if expected_digest is not None:
        if not _is_nonempty_str(expected_digest):
            return True
        assert isinstance(expected_digest, str)
        if norm_pin == expected_digest.strip().lower():
            return True
    if candidate_digest is not None:
        if not _is_nonempty_str(candidate_digest):
            return True
        assert isinstance(candidate_digest, str)
        if norm_pin == candidate_digest.strip().lower():
            return True
    return False


def _normalize_binding(binding: Mapping[str, Any]) -> dict[str, Any]:
    missing = [k for k in ADOPTION_BINDING_FIELDS if k not in binding]
    if missing:
        raise ValueError(f"EDI-001: adoption binding missing required fields: {missing}")
    normalized: dict[str, Any] = {}
    for field in ADOPTION_BINDING_FIELDS:
        val = binding[field]
        if field in ("effective_at_utc", "known_at_utc"):
            normalized[field] = parse_utc_timestamp(val).isoformat()
        elif field == "expected_prior_configuration":
            normalized[field] = None if val is None else str(val)
        else:
            normalized[field] = str(val)
    return normalized


def compute_adoption_request_digest(binding: Mapping[str, Any]) -> str:
    """Compute SHA-256 digest over all bound adoption request fields with normalized UTC timestamps."""
    normalized = _normalize_binding(binding)
    return hashlib.sha256(
        json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def classify_adoption_replay(
    prior_binding: Mapping[str, Any],
    incoming_binding: Mapping[str, Any],
) -> str:
    """Return 'REPLAY' iff all bound adoption fields match; otherwise 'CONFLICT'."""
    if compute_adoption_request_digest(prior_binding) == compute_adoption_request_digest(incoming_binding):
        return "REPLAY"
    return "CONFLICT"


def check_adoption_temporal_window(
    effective_at_utc: str,
    known_at_utc: str,
    as_of_utc: str,
) -> str:
    """Strictly parse UTC timestamps and reject use before known_at_utc or effective_at_utc."""
    eff_dt = parse_utc_timestamp(effective_at_utc)
    known_dt = parse_utc_timestamp(known_at_utc)
    as_of_dt = parse_utc_timestamp(as_of_utc)
    if as_of_dt < known_dt:
        return "DENIED_NOT_YET_KNOWN"
    if as_of_dt < eff_dt:
        return "DENIED_NOT_YET_EFFECTIVE"
    return "ALLOWED"


def _now_utc_z() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _conflict_reason(
    prior_binding: Mapping[str, Any],
    incoming_binding: Mapping[str, Any],
) -> str:
    if prior_binding["action"] != incoming_binding["action"]:
        return "DIFFERENT_ACTION_FOR_EXISTING_REQUEST_ID"
    if (
        prior_binding["world_id"] != incoming_binding["world_id"]
        or prior_binding["branch_id"] != incoming_binding["branch_id"]
    ):
        return "DIFFERENT_SCOPE_FOR_EXISTING_REQUEST_ID"
    if prior_binding["adopted_digest"] != incoming_binding["adopted_digest"]:
        return "DIFFERENT_PAYLOAD_FOR_EXISTING_REQUEST_ID"
    return "DIFFERENT_BINDING_FOR_EXISTING_REQUEST_ID"


def _row_to_binding(row: sqlite3.Row) -> dict[str, Any]:
    return {field: row[field] for field in ADOPTION_BINDING_FIELDS}


class EDIAdoptionRegistry:
    """SQLite-backed idempotent EDI-001 §2–§4 adoption registry keyed by request_id with branch history."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        if db_path is None:
            self.db_path: Path | None = None
            self.conn = sqlite3.connect(":memory:", isolation_level=None)
        else:
            self.db_path = Path(db_path)
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self.conn = sqlite3.connect(str(self.db_path), isolation_level=None)
            self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS edi_adoption_receipts (
                request_id TEXT PRIMARY KEY,
                action TEXT NOT NULL,
                world_id TEXT NOT NULL,
                branch_id TEXT NOT NULL,
                edi_publication_id TEXT NOT NULL,
                configuration_id TEXT NOT NULL,
                expected_prior_configuration TEXT,
                authorized_actor TEXT NOT NULL,
                source_approval_evidence TEXT NOT NULL,
                effective_at_utc TEXT NOT NULL,
                known_at_utc TEXT NOT NULL,
                expected_cfg0_digest TEXT NOT NULL,
                adopted_digest TEXT NOT NULL,
                pin_source TEXT NOT NULL,
                request_digest TEXT NOT NULL,
                topology_diff_json TEXT,
                receipt_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS edi_branch_configurations (
                world_id TEXT NOT NULL,
                branch_id TEXT NOT NULL,
                active_configuration_id TEXT NOT NULL,
                adopted_digest TEXT NOT NULL,
                effective_at_utc TEXT NOT NULL,
                known_at_utc TEXT NOT NULL,
                updated_at_utc TEXT NOT NULL,
                PRIMARY KEY (world_id, branch_id)
            );
            CREATE TABLE IF NOT EXISTS edi_branch_history (
                history_id INTEGER PRIMARY KEY AUTOINCREMENT,
                world_id TEXT NOT NULL,
                branch_id TEXT NOT NULL,
                request_id TEXT NOT NULL,
                configuration_id TEXT NOT NULL,
                adopted_digest TEXT NOT NULL,
                effective_at_utc TEXT NOT NULL,
                known_at_utc TEXT NOT NULL,
                recorded_at_utc TEXT NOT NULL,
                topology_json TEXT NOT NULL,
                topology_diff_json TEXT,
                action TEXT NOT NULL
            );
            """
        )
        self._migrate_legacy_schema()

    def _migrate_legacy_schema(self) -> None:
        """Upgrade pre-J12 or partially migrated SQLite registries in one locked transaction.

        Legacy rows without a recorded ``pin_source`` are backfilled with
        ``"legacy_migrated"`` rather than fabricating ``"pinned_manifest"``
        attestation, so callers retrying with the default ``pin_source`` receive
        an explicit ``CONFLICT`` instead of silently replaying an unattested row.
        """
        receipt_additions = (
            ("action", "TEXT"),
            ("edi_publication_id", "TEXT"),
            ("configuration_id", "TEXT"),
            ("expected_prior_configuration", "TEXT"),
            ("authorized_actor", "TEXT"),
            ("source_approval_evidence", "TEXT"),
            ("effective_at_utc", "TEXT"),
            ("known_at_utc", "TEXT"),
            ("expected_cfg0_digest", "TEXT"),
            ("pin_source", "TEXT"),
            ("request_digest", "TEXT"),
            ("topology_diff_json", "TEXT"),
        )
        required_receipt_cols = (
            "action",
            "edi_publication_id",
            "configuration_id",
            "authorized_actor",
            "source_approval_evidence",
            "effective_at_utc",
            "known_at_utc",
            "expected_cfg0_digest",
            "pin_source",
            "request_digest",
        )
        branch_additions = (
            ("effective_at_utc", "TEXT"),
            ("known_at_utc", "TEXT"),
        )

        def _missing_and_nulls(conn_or_cur: sqlite3.Connection | sqlite3.Cursor) -> tuple[list[tuple[str, str]], list[tuple[str, str]], bool, bool, bool]:
            r_cols = {
                str(r[1])
                for r in conn_or_cur.execute("PRAGMA table_info(edi_adoption_receipts)").fetchall()
            }
            b_cols = {
                str(r[1])
                for r in conn_or_cur.execute("PRAGMA table_info(edi_branch_configurations)").fetchall()
            }
            miss_r = [(name, typ) for name, typ in receipt_additions if name not in r_cols]
            miss_b = [(name, typ) for name, typ in branch_additions if name not in b_cols]
            has_null_r = bool(miss_r) or (
                conn_or_cur.execute(
                    "SELECT 1 FROM edi_adoption_receipts WHERE "
                    + " OR ".join(f"{col} IS NULL" for col in required_receipt_cols)
                    + " LIMIT 1"
                ).fetchone()
                is not None
            )
            has_null_b = bool(miss_b) or (
                conn_or_cur.execute(
                    "SELECT 1 FROM edi_branch_configurations "
                    "WHERE effective_at_utc IS NULL OR known_at_utc IS NULL LIMIT 1"
                ).fetchone()
                is not None
            )
            has_missing_hist = bool(miss_r) or bool(miss_b) or (
                conn_or_cur.execute(
                    """
                    SELECT 1 FROM edi_adoption_receipts r
                    WHERE COALESCE(r.action, 'ADOPT') = 'ADOPT'
                      AND NOT EXISTS (
                          SELECT 1 FROM edi_branch_history h
                          WHERE h.world_id = r.world_id
                            AND h.branch_id = r.branch_id
                            AND h.request_id = r.request_id
                      )
                    LIMIT 1
                    """
                ).fetchone()
                is not None
            ) or (
                conn_or_cur.execute(
                    """
                    SELECT 1 FROM edi_branch_configurations b
                    WHERE NOT EXISTS (
                        SELECT 1 FROM edi_branch_history h
                        WHERE h.world_id = b.world_id
                          AND h.branch_id = b.branch_id
                          AND h.configuration_id = b.active_configuration_id
                          AND h.adopted_digest = b.adopted_digest
                          AND h.action = 'ADOPT'
                    )
                    LIMIT 1
                    """
                ).fetchone()
                is not None
            )
            return miss_r, miss_b, has_null_r, has_null_b, has_missing_hist

        def _first_present_ts(candidates: tuple[Any, ...], label: str) -> str:
            for val in candidates:
                if val is None:
                    continue
                if not isinstance(val, str):
                    raise ValueError(
                        f"EDI-001 migration: {label} must be an ISO-8601 UTC string, got {type(val).__name__}"
                    )
                stripped = val.strip()
                parse_utc_timestamp(stripped)
                return stripped
            raise ValueError(f"EDI-001 migration: missing {label}")

        # Fast path avoids taking a write lock on already-migrated databases.
        _, _, fast_null_r, fast_null_b, fast_missing_hist = _missing_and_nulls(self.conn)
        if not fast_null_r and not fast_null_b and not fast_missing_hist:
            return

        cur = self.conn.cursor()
        cur.execute("BEGIN IMMEDIATE")
        try:
            # Re-inspect inside BEGIN IMMEDIATE to avoid TOCTOU races across concurrent opens.
            missing_receipt, missing_branch, needs_receipt_backfill, needs_branch_backfill, needs_history_backfill = _missing_and_nulls(cur)
            if not needs_receipt_backfill and not needs_branch_backfill and not needs_history_backfill:
                cur.execute("COMMIT")
                return

            for col_name, col_type in missing_receipt:
                cur.execute(f"ALTER TABLE edi_adoption_receipts ADD COLUMN {col_name} {col_type}")
            for col_name, col_type in missing_branch:
                cur.execute(f"ALTER TABLE edi_branch_configurations ADD COLUMN {col_name} {col_type}")

            added_receipt_cols = {name for name, _ in missing_receipt}
            if needs_receipt_backfill:
                where_cols = list(required_receipt_cols)
                if "expected_prior_configuration" in added_receipt_cols:
                    where_cols.append("expected_prior_configuration")
                null_where = " OR ".join(f"{col} IS NULL" for col in where_cols)
                rows = cur.execute(
                    f"""
                    SELECT request_id, world_id, branch_id, adopted_digest, receipt_json,
                           action, edi_publication_id, configuration_id,
                           expected_prior_configuration, authorized_actor,
                           source_approval_evidence, effective_at_utc, known_at_utc,
                           expected_cfg0_digest, pin_source, request_digest
                    FROM edi_adoption_receipts
                    WHERE {null_where}
                    """
                ).fetchall()
                for row in rows:
                    receipt = json.loads(str(row[4]))
                    if not isinstance(receipt, dict):
                        raise ValueError(
                            f"EDI-001 migration: receipt_json for {row[0]!r} must be a JSON object"
                        )
                    branch_ts_row = cur.execute(
                        """
                        SELECT active_configuration_id, updated_at_utc
                        FROM edi_branch_configurations
                        WHERE world_id = ? AND branch_id = ? AND adopted_digest = ?
                        """,
                        (str(row[1]), str(row[2]), str(row[3])),
                    ).fetchone()
                    branch_active_cfg = branch_ts_row[0] if branch_ts_row is not None else None
                    branch_updated_at = branch_ts_row[1] if branch_ts_row is not None else None

                    eff_ts = _first_present_ts(
                        (
                            row[11],
                            receipt.get("effective_at_utc"),
                            receipt.get("recorded_at_utc"),
                            branch_updated_at,
                        ),
                        f"effective_at_utc for legacy receipt {row[0]!r}",
                    )
                    known_ts = _first_present_ts(
                        (
                            row[12],
                            receipt.get("known_at_utc"),
                            eff_ts,
                        ),
                        f"known_at_utc for legacy receipt {row[0]!r}",
                    )

                    action = row[5] if row[5] is not None else str(receipt.get("action") or "ADOPT")
                    pub_id = row[6] if row[6] is not None else str(receipt.get("edi_publication_id") or "")
                    cfg_raw = (
                        row[7]
                        if row[7] is not None
                        else (
                            receipt.get("configuration_id")
                            or receipt.get("active_configuration_id")
                            or branch_active_cfg
                        )
                    )
                    if not _is_nonempty_str(cfg_raw):
                        raise ValueError(
                            f"EDI-001 migration: missing configuration_id for legacy receipt {row[0]!r}"
                        )
                    cfg_id = str(cfg_raw)
                    prior_cfg = (
                        row[8]
                        if row[8] is not None
                        else receipt.get("expected_prior_configuration")
                    )
                    actor = row[9] if row[9] is not None else str(receipt.get("authorized_actor") or "")
                    approval = (
                        row[10]
                        if row[10] is not None
                        else str(receipt.get("source_approval_evidence") or "")
                    )
                    exp_digest = (
                        row[13]
                        if row[13] is not None
                        else str(receipt.get("expected_cfg0_digest") or row[3])
                    )
                    pin_src = (
                        row[14]
                        if row[14] is not None
                        else str(receipt.get("pin_source") or "legacy_migrated")
                    )
                    binding = {
                        "action": action,
                        "request_id": str(row[0]),
                        "world_id": str(row[1]),
                        "branch_id": str(row[2]),
                        "edi_publication_id": pub_id,
                        "configuration_id": cfg_id,
                        "expected_prior_configuration": prior_cfg,
                        "authorized_actor": actor,
                        "source_approval_evidence": approval,
                        "effective_at_utc": eff_ts,
                        "known_at_utc": known_ts,
                        "expected_cfg0_digest": exp_digest,
                        "adopted_digest": str(row[3]),
                        "pin_source": pin_src,
                    }
                    req_digest = compute_adoption_request_digest(binding)
                    cur.execute(
                        """
                        UPDATE edi_adoption_receipts
                        SET action = ?, edi_publication_id = ?, configuration_id = ?,
                            expected_prior_configuration = ?, authorized_actor = ?,
                            source_approval_evidence = ?, effective_at_utc = ?,
                            known_at_utc = ?, expected_cfg0_digest = ?, pin_source = ?,
                            request_digest = ?
                        WHERE request_id = ?
                        """,
                        (
                            action, pub_id, cfg_id, prior_cfg, actor, approval,
                            eff_ts, known_ts, exp_digest, pin_src, req_digest, str(row[0]),
                        ),
                    )

            if needs_branch_backfill:
                b_rows = cur.execute(
                    """
                    SELECT world_id, branch_id, adopted_digest, effective_at_utc, known_at_utc, updated_at_utc
                    FROM edi_branch_configurations
                    WHERE effective_at_utc IS NULL OR known_at_utc IS NULL
                    """
                ).fetchall()
                for b_row in b_rows:
                    rec_row = cur.execute(
                        """
                        SELECT effective_at_utc, known_at_utc
                        FROM edi_adoption_receipts
                        WHERE world_id = ? AND branch_id = ? AND adopted_digest = ?
                        ORDER BY rowid DESC LIMIT 1
                        """,
                        (str(b_row[0]), str(b_row[1]), str(b_row[2])),
                    ).fetchone()
                    eff_ts = _first_present_ts(
                        (
                            b_row[3],
                            rec_row[0] if rec_row is not None else None,
                            b_row[5],
                        ),
                        f"effective_at_utc for legacy branch {b_row[0]}/{b_row[1]}",
                    )
                    known_ts = _first_present_ts(
                        (
                            b_row[4],
                            rec_row[1] if rec_row is not None else None,
                            eff_ts,
                        ),
                        f"known_at_utc for legacy branch {b_row[0]}/{b_row[1]}",
                    )
                    cur.execute(
                        """
                        UPDATE edi_branch_configurations
                        SET effective_at_utc = ?, known_at_utc = ?
                        WHERE world_id = ? AND branch_id = ?
                        """,
                        (eff_ts, known_ts, str(b_row[0]), str(b_row[1])),
                    )

            if needs_history_backfill:
                # Seed edi_branch_history for legacy adopted receipts and active branch rows so
                # rollback_to_predecessor can restore pre-J12 configurations after upgrade.
                # Pre-J12 registries never stored full topology snapshots, so migrated rows mark
                # topology_unavailable=True instead of fabricating empty equipment/connection lists.
                legacy_receipts = cur.execute(
                    """
                    SELECT r.request_id, r.world_id, r.branch_id, r.configuration_id,
                           r.adopted_digest, r.effective_at_utc, r.known_at_utc,
                           r.receipt_json, r.topology_diff_json, r.action
                    FROM edi_adoption_receipts r
                    WHERE COALESCE(r.action, 'ADOPT') = 'ADOPT'
                      AND NOT EXISTS (
                          SELECT 1 FROM edi_branch_history h
                          WHERE h.world_id = r.world_id
                            AND h.branch_id = r.branch_id
                            AND h.request_id = r.request_id
                      )
                    ORDER BY r.rowid ASC
                    """
                ).fetchall()
                min_hist_row = cur.execute("SELECT MIN(history_id) FROM edi_branch_history").fetchone()
                has_existing_hist = min_hist_row is not None and min_hist_row[0] is not None
                covered_by_receipts = {
                    (str(lr[1]), str(lr[2]), str(lr[3]), str(lr[4]))
                    for lr in legacy_receipts
                    if _is_nonempty_str(lr[3])
                }
                missing_branches_all = cur.execute(
                    """
                    SELECT b.world_id, b.branch_id, b.active_configuration_id,
                           b.adopted_digest, b.effective_at_utc, b.known_at_utc, b.updated_at_utc
                    FROM edi_branch_configurations b
                    WHERE NOT EXISTS (
                        SELECT 1 FROM edi_branch_history h
                        WHERE h.world_id = b.world_id
                          AND h.branch_id = b.branch_id
                          AND h.configuration_id = b.active_configuration_id
                          AND h.adopted_digest = b.adopted_digest
                          AND h.action = 'ADOPT'
                    )
                    """
                ).fetchall()
                missing_branches = [
                    mb
                    for mb in missing_branches_all
                    if (str(mb[0]), str(mb[1]), str(mb[2]), str(mb[3])) not in covered_by_receipts
                ]
                # Order backfilled rows strictly: legacy_receipts < missing_branches < pre-existing rows.
                # That keeps active branch rows ahead of older superseded receipts while staying below
                # every post-upgrade row in ORDER BY history_id DESC.
                next_legacy_id: int | None = None
                total_backfill = len(legacy_receipts) + len(missing_branches)
                if has_existing_hist and total_backfill > 0:
                    next_legacy_id = min(int(min_hist_row[0]), 1) - total_backfill

                for lr in legacy_receipts:
                    receipt_obj = json.loads(str(lr[7]))
                    if not isinstance(receipt_obj, dict):
                        raise ValueError(
                            f"EDI-001 migration: receipt_json for {lr[0]!r} must be a JSON object"
                        )
                    rec_ts = _first_present_ts(
                        (receipt_obj.get("recorded_at_utc"), lr[5]),
                        f"recorded_at_utc for legacy history {lr[0]!r}",
                    )
                    if not _is_nonempty_str(lr[3]):
                        raise ValueError(
                            f"EDI-001 migration: missing configuration_id for legacy history {lr[0]!r}"
                        )
                    cfg_id = str(lr[3])
                    legacy_topo = {
                        "legacy_migrated": True,
                        "topology_unavailable": True,
                        "configuration_id": cfg_id,
                        "site_id": receipt_obj.get("site_id"),
                        "equipment_count": receipt_obj.get("equipment_count"),
                        "connection_count": receipt_obj.get("connection_count"),
                    }
                    if next_legacy_id is not None:
                        cur.execute(
                            """
                            INSERT INTO edi_branch_history (
                                history_id, world_id, branch_id, request_id, configuration_id,
                                adopted_digest, effective_at_utc, known_at_utc, recorded_at_utc,
                                topology_json, topology_diff_json, action
                            )
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                next_legacy_id,
                                str(lr[1]),
                                str(lr[2]),
                                str(lr[0]),
                                cfg_id,
                                str(lr[4]),
                                str(lr[5]),
                                str(lr[6]),
                                rec_ts,
                                json.dumps(legacy_topo, sort_keys=True),
                                lr[8],
                                str(lr[9] or "ADOPT"),
                            ),
                        )
                        next_legacy_id += 1
                    else:
                        cur.execute(
                            """
                            INSERT INTO edi_branch_history (
                                world_id, branch_id, request_id, configuration_id, adopted_digest,
                                effective_at_utc, known_at_utc, recorded_at_utc, topology_json,
                                topology_diff_json, action
                            )
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                str(lr[1]),
                                str(lr[2]),
                                str(lr[0]),
                                cfg_id,
                                str(lr[4]),
                                str(lr[5]),
                                str(lr[6]),
                                rec_ts,
                                json.dumps(legacy_topo, sort_keys=True),
                                lr[8],
                                str(lr[9] or "ADOPT"),
                            ),
                        )

                for mb in missing_branches:
                    if not _is_nonempty_str(mb[2]):
                        raise ValueError(
                            f"EDI-001 migration: missing active_configuration_id for legacy branch {mb[0]}/{mb[1]}"
                        )
                    rec_ts = _first_present_ts(
                        (mb[6],),
                        f"updated_at_utc for legacy branch {mb[0]}/{mb[1]}",
                    )
                    cfg_id = str(mb[2])
                    legacy_topo = {
                        "legacy_migrated": True,
                        "topology_unavailable": True,
                        "configuration_id": cfg_id,
                        "site_id": None,
                        "equipment_count": None,
                        "connection_count": None,
                    }
                    if next_legacy_id is not None:
                        cur.execute(
                            """
                            INSERT INTO edi_branch_history (
                                history_id, world_id, branch_id, request_id, configuration_id,
                                adopted_digest, effective_at_utc, known_at_utc, recorded_at_utc,
                                topology_json, topology_diff_json, action
                            )
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                next_legacy_id,
                                str(mb[0]),
                                str(mb[1]),
                                f"legacy-migrated:{mb[0]}:{mb[1]}:{cfg_id}",
                                cfg_id,
                                str(mb[3]),
                                str(mb[4]),
                                str(mb[5]),
                                rec_ts,
                                json.dumps(legacy_topo, sort_keys=True),
                                None,
                                "ADOPT",
                            ),
                        )
                        next_legacy_id += 1
                    else:
                        cur.execute(
                            """
                            INSERT INTO edi_branch_history (
                                world_id, branch_id, request_id, configuration_id, adopted_digest,
                                effective_at_utc, known_at_utc, recorded_at_utc, topology_json,
                                topology_diff_json, action
                            )
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                str(mb[0]),
                                str(mb[1]),
                                f"legacy-migrated:{mb[0]}:{mb[1]}:{cfg_id}",
                                cfg_id,
                                str(mb[3]),
                                str(mb[4]),
                                str(mb[5]),
                                rec_ts,
                                json.dumps(legacy_topo, sort_keys=True),
                                None,
                                "ADOPT",
                            ),
                        )
            cur.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                cur.execute("ROLLBACK")
            raise

    def active_record(self, world_id: str, branch_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            """
            SELECT active_configuration_id, adopted_digest, effective_at_utc, known_at_utc, updated_at_utc
            FROM edi_branch_configurations
            WHERE world_id = ? AND branch_id = ?
            """,
            (world_id, branch_id),
        ).fetchone()
        return dict(row) if row is not None else None

    def active_configuration(self, world_id: str, branch_id: str) -> str | None:
        record = self.active_record(world_id, branch_id)
        return str(record["active_configuration_id"]) if record is not None else None

    def _insert_receipt(
        self,
        cur: sqlite3.Cursor,
        binding: Mapping[str, Any],
        request_digest: str,
        topology_diff_json: str | None,
        receipt: Mapping[str, Any],
    ) -> None:
        cur.execute(
            """
            INSERT INTO edi_adoption_receipts (
                request_id, action, world_id, branch_id, edi_publication_id, configuration_id,
                expected_prior_configuration, authorized_actor, source_approval_evidence,
                effective_at_utc, known_at_utc, expected_cfg0_digest, adopted_digest,
                pin_source, request_digest, topology_diff_json, receipt_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                binding["request_id"],
                binding["action"],
                binding["world_id"],
                binding["branch_id"],
                binding["edi_publication_id"],
                binding["configuration_id"],
                binding["expected_prior_configuration"],
                binding["authorized_actor"],
                binding["source_approval_evidence"],
                binding["effective_at_utc"],
                binding["known_at_utc"],
                binding["expected_cfg0_digest"],
                binding["adopted_digest"],
                binding["pin_source"],
                request_digest,
                topology_diff_json,
                json.dumps(receipt, sort_keys=True),
            ),
        )

    def _upsert_branch_and_history(
        self,
        cur: sqlite3.Cursor,
        *,
        world_id: str,
        branch_id: str,
        request_id: str,
        configuration_id: str,
        adopted_digest: str,
        effective_at_utc: str,
        known_at_utc: str,
        recorded_at_utc: str,
        topology_json: str,
        topology_diff_json: str | None,
        action: str,
    ) -> None:
        cur.execute(
            """
            INSERT INTO edi_branch_configurations (
                world_id, branch_id, active_configuration_id, adopted_digest,
                effective_at_utc, known_at_utc, updated_at_utc
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(world_id, branch_id) DO UPDATE SET
                active_configuration_id = excluded.active_configuration_id,
                adopted_digest = excluded.adopted_digest,
                effective_at_utc = excluded.effective_at_utc,
                known_at_utc = excluded.known_at_utc,
                updated_at_utc = excluded.updated_at_utc
            """,
            (world_id, branch_id, configuration_id, adopted_digest, effective_at_utc, known_at_utc, recorded_at_utc),
        )
        cur.execute(
            """
            INSERT INTO edi_branch_history (
                world_id, branch_id, request_id, configuration_id, adopted_digest,
                effective_at_utc, known_at_utc, recorded_at_utc, topology_json,
                topology_diff_json, action
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                world_id,
                branch_id,
                request_id,
                configuration_id,
                adopted_digest,
                effective_at_utc,
                known_at_utc,
                recorded_at_utc,
                topology_json,
                topology_diff_json,
                action,
            ),
        )

    def adopt_cfg0_topology(
        self,
        cfg0_path: str | Path,
        *,
        request_id: str,
        world_id: str,
        branch_id: str,
        authorized_actor: str,
        expected_cfg0_digest: str,
        expected_prior_configuration: str | None = None,
        edi_publication_id: str = "EDI-PUB-CFG0-V1",
        source_approval_evidence: str = "ADR-0054",
        effective_at_utc: str = "2026-06-15T00:00:00Z",
        recorded_at_utc: str | None = None,
        known_at_utc: str | None = None,
        pin_source: str = "pinned_manifest",
        expected_topology: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Validate WP-1 CFG-0 through EDI provisional adapter and persist an idempotent EDI-001 §2–§4 receipt."""
        raw = json.loads(Path(cfg0_path).read_text(encoding="utf-8"))
        validate_cfg0_integrity(raw)

        adopted_digest = canonical_cfg0_digest(raw)
        if is_self_pinned(
            pin_source,
            edi_publication_id,
            expected_digest=expected_cfg0_digest,
            candidate_digest=adopted_digest,
        ):
            raise ValueError(
                f"EDI-001: self-pinned or missing external pin_source {pin_source!r} for {edi_publication_id!r}"
            )

        rec_ts = recorded_at_utc if recorded_at_utc is not None else _now_utc_z()
        parse_utc_timestamp(rec_ts)
        known_ts = known_at_utc if known_at_utc is not None else effective_at_utc
        parse_utc_timestamp(effective_at_utc)
        parse_utc_timestamp(known_ts)

        if expected_topology is not None:
            validate_cfg0_integrity(expected_topology)

        equipment = raw["equipment"]
        connections = raw["piping_connections"]
        config_id = str(raw["configuration_id"])

        incoming_binding: dict[str, Any] = {
            "action": "ADOPT",
            "world_id": world_id,
            "branch_id": branch_id,
            "request_id": request_id,
            "edi_publication_id": edi_publication_id,
            "configuration_id": config_id,
            "expected_prior_configuration": expected_prior_configuration,
            "authorized_actor": authorized_actor,
            "source_approval_evidence": source_approval_evidence,
            "effective_at_utc": effective_at_utc,
            "known_at_utc": known_ts,
            "expected_cfg0_digest": expected_cfg0_digest,
            "adopted_digest": adopted_digest,
            "pin_source": pin_source,
        }
        incoming_request_digest = compute_adoption_request_digest(incoming_binding)

        cur = self.conn.cursor()
        cur.execute("BEGIN IMMEDIATE")
        try:
            # 1. Durable idempotent request_id replay vs conflict (EDI-001 §4)
            prior = cur.execute(
                "SELECT * FROM edi_adoption_receipts WHERE request_id = ?",
                (request_id,),
            ).fetchone()
            if prior is not None:
                cur.execute("ROLLBACK")
                prior_binding = _row_to_binding(prior)
                if classify_adoption_replay(prior_binding, incoming_binding) == "REPLAY":
                    return json.loads(prior["receipt_json"])
                return {
                    "request_id": request_id,
                    "outcome": "CONFLICT",
                    "reason": _conflict_reason(prior_binding, incoming_binding),
                    "prior_digest": prior["adopted_digest"],
                    "incoming_digest": adopted_digest,
                    "prior_request_digest": prior["request_digest"],
                    "incoming_request_digest": incoming_request_digest,
                    "prior_world_id": prior["world_id"],
                    "prior_branch_id": prior["branch_id"],
                    "b7_digest_parity": False,
                }

            # 2. Optional keyed topology diff check against expected approved topology
            topology_diff_json: str | None = None
            if expected_topology is not None:
                topology_diff = diff_cfg0_topologies(expected_topology, raw)
                topology_diff_json = json.dumps(topology_diff, sort_keys=True)
                if not topology_diff["identical"]:
                    cur.execute("ROLLBACK")
                    raise ValueError(
                        f"EDI-001: CFG-0 topology differs from approved topology: {topology_diff_json}"
                    )

            # 3. Non-vacuous B7 check against independently pinned expected upstream CFG-0 digest
            if adopted_digest != expected_cfg0_digest:
                cur.execute("ROLLBACK")
                raise ValueError(
                    f"B7 digest parity violation: adopted digest {adopted_digest} != expected upstream CFG-0 digest {expected_cfg0_digest}"
                )

            # 4. EDI-001 §3 prior-configuration base check before advancing branch configuration
            branch_row = cur.execute(
                "SELECT active_configuration_id FROM edi_branch_configurations WHERE world_id = ? AND branch_id = ?",
                (world_id, branch_id),
            ).fetchone()
            current_prior = str(branch_row["active_configuration_id"]) if branch_row is not None else None
            if expected_prior_configuration != current_prior:
                cur.execute("ROLLBACK")
                raise ValueError(
                    f"EDI-001 §3 prior configuration mismatch on {world_id}/{branch_id}: "
                    f"expected {expected_prior_configuration!r}, active is {current_prior!r}"
                )

            receipt = {
                "adapter_id": "edi-provisional",
                "upstream_commit": EDI_PROVISIONAL_COMMIT,
                "action": "ADOPT",
                "request_id": request_id,
                "request_digest": incoming_request_digest,
                "world_id": world_id,
                "branch_id": branch_id,
                "expected_prior_configuration": expected_prior_configuration,
                "edi_publication_id": edi_publication_id,
                "source_approval_evidence": source_approval_evidence,
                "authorized_actor": authorized_actor,
                "pin_source": pin_source,
                "effective_at_utc": effective_at_utc,
                "known_at_utc": known_ts,
                "recorded_at_utc": rec_ts,
                "outcome": "ADOPTED",
                "configuration_id": config_id,
                "site_id": str(raw["site_id"]),
                "equipment_count": len(equipment),
                "connection_count": len(connections),
                "expected_cfg0_digest": expected_cfg0_digest,
                "adopted_digest": adopted_digest,
                "topology_diff_json": topology_diff_json,
                "b7_digest_parity": True,
                "provenance_class": "SYNTHETIC",
            }
            self._insert_receipt(cur, incoming_binding, incoming_request_digest, topology_diff_json, receipt)
            canonical_topology = {
                "configuration_id": raw["configuration_id"],
                "site_id": raw["site_id"],
                "equipment": raw["equipment"],
                "piping_connections": raw["piping_connections"],
            }
            self._upsert_branch_and_history(
                cur,
                world_id=world_id,
                branch_id=branch_id,
                request_id=request_id,
                configuration_id=config_id,
                adopted_digest=adopted_digest,
                effective_at_utc=effective_at_utc,
                known_at_utc=known_ts,
                recorded_at_utc=rec_ts,
                topology_json=json.dumps(canonical_topology, sort_keys=True),
                topology_diff_json=topology_diff_json,
                action="ADOPT",
            )
            cur.execute("COMMIT")
            return receipt
        except Exception:
            if self.conn.in_transaction:
                cur.execute("ROLLBACK")
            raise

    def rollback_to_predecessor(
        self,
        *,
        request_id: str,
        world_id: str,
        branch_id: str,
        target_configuration_id: str,
        expected_prior_configuration: str,
        authorized_actor: str,
        edi_publication_id: str = "EDI-ROLLBACK",
        source_approval_evidence: str = "ADR-0054",
        pin_source: str = "branch_history",
        effective_at_utc: str = "2026-06-15T00:00:00Z",
        known_at_utc: str | None = None,
        recorded_at_utc: str | None = None,
    ) -> dict[str, Any]:
        """Roll a branch back to a configuration previously adopted on the same (world_id, branch_id)."""
        if not _is_nonempty_str(target_configuration_id):
            raise ValueError(
                f"EDI-001: target_configuration_id must be a non-empty string, got {target_configuration_id!r}"
            )
        if is_self_pinned(pin_source, edi_publication_id):
            raise ValueError(
                f"EDI-001: self-pinned or missing external pin_source {pin_source!r} for {edi_publication_id!r}"
            )
        rec_ts = recorded_at_utc if recorded_at_utc is not None else _now_utc_z()
        parse_utc_timestamp(rec_ts)
        known_ts = known_at_utc if known_at_utc is not None else effective_at_utc
        parse_utc_timestamp(effective_at_utc)
        parse_utc_timestamp(known_ts)

        cur = self.conn.cursor()
        cur.execute("BEGIN IMMEDIATE")
        try:
            # 1. Check durable request_id receipt BEFORE resolving branch history so retries
            #    with changed scope/target/action return CONFLICT and identical retries stay
            #    idempotent even if target_configuration_id is later re-adopted.
            prior = cur.execute(
                "SELECT * FROM edi_adoption_receipts WHERE request_id = ?",
                (request_id,),
            ).fetchone()
            if prior is not None:
                cur.execute("ROLLBACK")
                prior_binding = _row_to_binding(prior)
                same_target = (
                    prior_binding["action"] == "ROLLBACK"
                    and prior_binding["world_id"] == world_id
                    and prior_binding["branch_id"] == branch_id
                    and prior_binding["configuration_id"] == target_configuration_id
                )
                replay_digest = prior_binding["adopted_digest"] if same_target else ""
                replay_binding: dict[str, Any] = {
                    "action": "ROLLBACK",
                    "world_id": world_id,
                    "branch_id": branch_id,
                    "request_id": request_id,
                    "edi_publication_id": edi_publication_id,
                    "configuration_id": target_configuration_id,
                    "expected_prior_configuration": expected_prior_configuration,
                    "authorized_actor": authorized_actor,
                    "source_approval_evidence": source_approval_evidence,
                    "effective_at_utc": effective_at_utc,
                    "known_at_utc": known_ts,
                    "expected_cfg0_digest": replay_digest,
                    "adopted_digest": replay_digest,
                    "pin_source": pin_source,
                }
                if classify_adoption_replay(prior_binding, replay_binding) == "REPLAY":
                    return json.loads(prior["receipt_json"])
                incoming_request_digest = compute_adoption_request_digest(replay_binding)
                return {
                    "request_id": request_id,
                    "outcome": "CONFLICT",
                    "reason": _conflict_reason(prior_binding, replay_binding),
                    "prior_digest": prior["adopted_digest"],
                    "incoming_digest": replay_digest or None,
                    "prior_request_digest": prior["request_digest"],
                    "incoming_request_digest": incoming_request_digest,
                    "prior_world_id": prior["world_id"],
                    "prior_branch_id": prior["branch_id"],
                    "b7_digest_parity": False,
                }

            target_row = cur.execute(
                """
                SELECT configuration_id, adopted_digest, topology_json
                FROM edi_branch_history
                WHERE world_id = ? AND branch_id = ? AND configuration_id = ? AND action = 'ADOPT'
                ORDER BY history_id DESC
                LIMIT 1
                """,
                (world_id, branch_id, target_configuration_id),
            ).fetchone()
            if target_row is None:
                cur.execute("ROLLBACK")
                raise ValueError(
                    f"EDI-001: rollback target {target_configuration_id!r} was never adopted on {world_id}/{branch_id}"
                )

            target_digest = str(target_row["adopted_digest"])
            incoming_binding: dict[str, Any] = {
                "action": "ROLLBACK",
                "world_id": world_id,
                "branch_id": branch_id,
                "request_id": request_id,
                "edi_publication_id": edi_publication_id,
                "configuration_id": target_configuration_id,
                "expected_prior_configuration": expected_prior_configuration,
                "authorized_actor": authorized_actor,
                "source_approval_evidence": source_approval_evidence,
                "effective_at_utc": effective_at_utc,
                "known_at_utc": known_ts,
                "expected_cfg0_digest": target_digest,
                "adopted_digest": target_digest,
                "pin_source": pin_source,
            }
            incoming_request_digest = compute_adoption_request_digest(incoming_binding)

            active_row = cur.execute(
                "SELECT active_configuration_id, adopted_digest FROM edi_branch_configurations WHERE world_id = ? AND branch_id = ?",
                (world_id, branch_id),
            ).fetchone()
            current_active = str(active_row["active_configuration_id"]) if active_row is not None else None
            current_active_digest = str(active_row["adopted_digest"]) if active_row is not None else None
            if expected_prior_configuration != current_active:
                cur.execute("ROLLBACK")
                raise ValueError(
                    f"EDI-001 §3 prior configuration mismatch on {world_id}/{branch_id}: "
                    f"expected {expected_prior_configuration!r}, active is {current_active!r}"
                )
            if target_configuration_id == current_active:
                cur.execute("ROLLBACK")
                raise ValueError(
                    f"EDI-001: cannot roll back {world_id}/{branch_id} to already-active configuration {target_configuration_id!r}"
                )

            current_hist = cur.execute(
                """
                SELECT topology_json FROM edi_branch_history
                WHERE world_id = ? AND branch_id = ? AND configuration_id = ? AND adopted_digest = ?
                ORDER BY history_id DESC
                LIMIT 1
                """,
                (world_id, branch_id, current_active, current_active_digest),
            ).fetchone()
            if current_hist is None:
                cur.execute("ROLLBACK")
                raise ValueError(
                    f"EDI-001: active configuration {current_active!r} on {world_id}/{branch_id} has no matching history snapshot"
                )
            current_topology = json.loads(current_hist["topology_json"])
            target_topology = json.loads(target_row["topology_json"])
            if current_topology.get("topology_unavailable") is True or target_topology.get("topology_unavailable") is True:
                topology_diff: dict[str, Any] | None = None
                topology_diff_json: str | None = None
                diff_status: str | None = "UNAVAILABLE_LEGACY_MIGRATED"
            else:
                topology_diff = diff_cfg0_topologies(current_topology, target_topology)
                topology_diff_json = json.dumps(topology_diff, sort_keys=True)
                diff_status = None

            if target_topology.get("topology_unavailable") is True:
                site_id = target_topology.get("site_id")
                equipment_count = target_topology.get("equipment_count")
                connection_count = target_topology.get("connection_count")
            else:
                site_id = str(target_topology["site_id"])
                equipment_count = len(target_topology["equipment"])
                connection_count = len(target_topology["piping_connections"])

            receipt = {
                "adapter_id": "edi-provisional",
                "upstream_commit": EDI_PROVISIONAL_COMMIT,
                "action": "ROLLBACK",
                "request_id": request_id,
                "request_digest": incoming_request_digest,
                "world_id": world_id,
                "branch_id": branch_id,
                "expected_prior_configuration": expected_prior_configuration,
                "rolled_back_from": current_active,
                "edi_publication_id": edi_publication_id,
                "source_approval_evidence": source_approval_evidence,
                "authorized_actor": authorized_actor,
                "pin_source": pin_source,
                "effective_at_utc": effective_at_utc,
                "known_at_utc": known_ts,
                "recorded_at_utc": rec_ts,
                "outcome": "ROLLED_BACK",
                "configuration_id": target_configuration_id,
                "site_id": site_id,
                "equipment_count": equipment_count,
                "connection_count": connection_count,
                "expected_cfg0_digest": target_digest,
                "adopted_digest": target_digest,
                "topology_diff": topology_diff,
                "topology_diff_json": topology_diff_json,
                "b7_digest_parity": True,
                "provenance_class": "SYNTHETIC",
            }
            if diff_status is not None:
                receipt["topology_diff_status"] = diff_status
            self._insert_receipt(cur, incoming_binding, incoming_request_digest, topology_diff_json, receipt)
            self._upsert_branch_and_history(
                cur,
                world_id=world_id,
                branch_id=branch_id,
                request_id=request_id,
                configuration_id=target_configuration_id,
                adopted_digest=target_digest,
                effective_at_utc=effective_at_utc,
                known_at_utc=known_ts,
                recorded_at_utc=rec_ts,
                topology_json=target_row["topology_json"],
                topology_diff_json=topology_diff_json,
                action="ROLLBACK",
            )
            cur.execute("COMMIT")
            return receipt
        except Exception:
            if self.conn.in_transaction:
                cur.execute("ROLLBACK")
            raise

    def close(self) -> None:
        self.conn.close()


def gate_operation_on_edi_adoption(
    registry: EDIAdoptionRegistry,
    *,
    world_id: str,
    branch_id: str,
    required_configuration_id: str = "CFG-0",
    as_of_utc: str | None = None,
) -> dict[str, Any]:
    """Fail-closed check ensuring EDI CFG-0 topology adoption exists and is active at as_of_utc."""
    record = registry.active_record(world_id, branch_id)
    active = str(record["active_configuration_id"]) if record is not None else None
    if record is None or active != required_configuration_id:
        return {
            "status": "DENIED_MISSING_EDI_ADOPTION",
            "world_id": world_id,
            "branch_id": branch_id,
            "required_configuration_id": required_configuration_id,
            "active_configuration_id": active,
        }
    now_dt = datetime.now(timezone.utc)
    default_as_of_utc = (
        f"{now_dt.year:04d}-{now_dt.month:02d}-{now_dt.day:02d}"
        f"T{now_dt.hour:02d}:{now_dt.minute:02d}:{now_dt.second:02d}"
        f".{now_dt.microsecond:06d}Z"
    )
    effective_as_of_utc = as_of_utc if as_of_utc is not None else default_as_of_utc
    temporal_status = check_adoption_temporal_window(
        str(record["effective_at_utc"]),
        str(record["known_at_utc"]),
        effective_as_of_utc,
    )
    if temporal_status != "ALLOWED":
        return {
            "status": temporal_status,
            "world_id": world_id,
            "branch_id": branch_id,
            "required_configuration_id": required_configuration_id,
            "active_configuration_id": active,
            "as_of_utc": effective_as_of_utc,
            "effective_at_utc": str(record["effective_at_utc"]),
            "known_at_utc": str(record["known_at_utc"]),
        }
    return {
        "status": "ALLOWED",
        "world_id": world_id,
        "branch_id": branch_id,
        "active_configuration_id": active,
    }


def adopt_cfg0_topology(
    cfg0_path: str | Path,
    *,
    request_id: str,
    world_id: str,
    branch_id: str,
    authorized_actor: str,
    expected_cfg0_digest: str,
    db_path: str | Path | None = None,
    expected_prior_configuration: str | None = None,
    edi_publication_id: str = "EDI-PUB-CFG0-V1",
    source_approval_evidence: str = "ADR-0054",
    effective_at_utc: str = "2026-06-15T00:00:00Z",
    recorded_at_utc: str | None = None,
    known_at_utc: str | None = None,
    pin_source: str = "pinned_manifest",
    expected_topology: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Convenience wrapper around SQLite-backed EDIAdoptionRegistry (pass db_path for durable cross-restart idempotency)."""
    reg = EDIAdoptionRegistry(db_path=db_path)
    try:
        return reg.adopt_cfg0_topology(
            cfg0_path,
            request_id=request_id,
            world_id=world_id,
            branch_id=branch_id,
            authorized_actor=authorized_actor,
            expected_cfg0_digest=expected_cfg0_digest,
            expected_prior_configuration=expected_prior_configuration,
            edi_publication_id=edi_publication_id,
            source_approval_evidence=source_approval_evidence,
            effective_at_utc=effective_at_utc,
            recorded_at_utc=recorded_at_utc,
            known_at_utc=known_at_utc,
            pin_source=pin_source,
            expected_topology=expected_topology,
        )
    finally:
        reg.close()
