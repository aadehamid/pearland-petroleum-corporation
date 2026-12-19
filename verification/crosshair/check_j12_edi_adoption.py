"""CrossHair symbolic contract checks for J12 EDI CFG-0 adoption guards (ADR-0090).

Each property isolates one or two symbolic arguments in pure Python (no C-backed hashlib calls)
and avoids symbolic Unicode `.lower()` / `.strip()` case explosions so every property reports
`Confirmed over all paths.` within `--per_condition_timeout=10`.

Run via:
    PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 \
        --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
        python -m crosshair check --per_condition_timeout=10 --report_all \
        verification.crosshair.check_j12_edi_adoption
"""
from __future__ import annotations

from integration.edi_adoption import (
    _conflict_reason,
    _normalize_binding,
    check_adoption_temporal_window,
    diff_cfg0_topologies,
    is_self_pinned,
    validate_cfg0_integrity,
)


def _mini_topology(src: str = "TK-1", dst: str = "CDU", pump_line: str = "L-1") -> dict:
    return {
        "configuration_id": "CFG-0",
        "site_id": "SITE-REF-A",
        "equipment": [
            {"tag": "TK-1", "class": "StorageTank"},
            {"tag": "CDU", "class": "AtmosphericVacuumDistillation"},
            {"tag": "P-1", "class": "CentrifugalPump", "line_id": pump_line},
        ],
        "piping_connections": [
            {"id": "L-1", "from": src, "to": dst, "pumps": ["P-1"]},
        ],
    }


def _base_binding() -> dict:
    return {
        "action": "ADOPT",
        "world_id": "WORLD-PPC-V1",
        "branch_id": "baseline",
        "request_id": "REQ-1",
        "edi_publication_id": "EDI-PUB-1",
        "configuration_id": "CFG-0",
        "expected_prior_configuration": None,
        "authorized_actor": "usr-ops",
        "source_approval_evidence": "ADR-0054",
        "effective_at_utc": "2026-06-15T10:00:00Z",
        "known_at_utc": "2026-06-15T09:00:00Z",
        "expected_cfg0_digest": "a" * 64,
        "adopted_digest": "a" * 64,
        "pin_source": "pinned_manifest",
    }


def prop_diff_detects_reversed_line(src: str, dst: str) -> bool:
    """
    pre: len(src) <= 2 and len(dst) <= 2 and src.strip() != "" and dst.strip() != ""
    post: __return__
    """
    expected = _mini_topology(src=src, dst=dst)
    candidate = _mini_topology(src=dst, dst=src)
    diff = diff_cfg0_topologies(expected, candidate)
    if src == dst:
        return diff["identical"] and diff["piping_connections"]["reversed"] == []
    return (not diff["identical"]) and diff["piping_connections"]["reversed"] == ["L-1"]


def prop_diff_reports_omitted_equipment(tag_num: int) -> bool:
    """
    pre: 1 <= tag_num <= 99
    post: __return__
    """
    tag = f"P-{tag_num}"
    expected = {
        "configuration_id": "CFG-0",
        "site_id": "SITE-REF-A",
        "equipment": [
            {"tag": "TK-1", "class": "StorageTank"},
            {"tag": "CDU", "class": "AtmosphericVacuumDistillation"},
            {"tag": tag, "class": "CentrifugalPump", "line_id": "L-1"},
        ],
        "piping_connections": [
            {"id": "L-1", "from": "TK-1", "to": "CDU", "pumps": [tag]},
        ],
    }
    candidate = {
        "configuration_id": "CFG-0",
        "site_id": "SITE-REF-A",
        "equipment": [
            {"tag": "TK-1", "class": "StorageTank"},
            {"tag": "CDU", "class": "AtmosphericVacuumDistillation"},
        ],
        "piping_connections": [
            {"id": "L-1", "from": "TK-1", "to": "CDU", "pumps": [tag]},
        ],
    }
    diff = diff_cfg0_topologies(expected, candidate)
    return (
        not diff["identical"]
        and diff["equipment"]["removed"] == [tag]
        and {"kind": "equipment", "tag": tag} in diff["crosswalk_omissions"]
    )


def prop_diff_distinguishes_missing_and_none(field_idx: int, cand_has_none: bool) -> bool:
    """
    pre: 0 <= field_idx < 4
    post: __return__
    """
    fields = ("line_id", "parent_unit", "note", "desc")
    field = fields[field_idx]
    exp_item = {"tag": "TK-1", "class": "StorageTank"}
    cand_item = {"tag": "TK-1", "class": "StorageTank"}
    if cand_has_none:
        cand_item[field] = None
    expected = {
        "configuration_id": "CFG-0",
        "site_id": "SITE-REF-A",
        "equipment": [exp_item],
        "piping_connections": [],
    }
    candidate = {
        "configuration_id": "CFG-0",
        "site_id": "SITE-REF-A",
        "equipment": [cand_item],
        "piping_connections": [],
    }
    diff = diff_cfg0_topologies(expected, candidate)
    if cand_has_none:
        return (not diff["identical"]) and field in diff["equipment"]["changed"].get("TK-1", {})
    return diff["identical"] and diff["equipment"]["changed"] == {}


def prop_diff_distinguishes_bool_and_int(value: int) -> bool:
    """
    pre: value == 0 or value == 1
    post: __return__
    """
    expected = {
        "configuration_id": "CFG-0",
        "site_id": "SITE-REF-A",
        "equipment": [{"tag": "TK-1", "class": "StorageTank", "flag": value}],
        "piping_connections": [],
    }
    candidate = {
        "configuration_id": "CFG-0",
        "site_id": "SITE-REF-A",
        "equipment": [{"tag": "TK-1", "class": "StorageTank", "flag": bool(value)}],
        "piping_connections": [],
    }
    diff = diff_cfg0_topologies(expected, candidate)
    return (not diff["identical"]) and "flag" in diff["equipment"]["changed"].get("TK-1", {})


def prop_validate_rejects_mismatched_pump_line(pump_line: str) -> bool:
    """
    pre: len(pump_line) <= 4
    post: __return__
    """
    topo = _mini_topology(pump_line=pump_line)
    try:
        validate_cfg0_integrity(topo)
    except ValueError:
        return pump_line != "L-1"
    return pump_line == "L-1"


def prop_validate_rejects_dangling_or_self_loop_endpoint(dst: str) -> bool:
    """
    pre: len(dst) <= 4
    post: __return__
    """
    topo = _mini_topology(dst=dst)
    try:
        validate_cfg0_integrity(topo)
    except ValueError:
        return dst not in ("CDU", "P-1")
    return dst in ("CDU", "P-1")


def prop_validate_rejects_blank_config_id(cfg_id: str) -> bool:
    """
    pre: len(cfg_id) <= 4
    post: __return__
    """
    topo = _mini_topology()
    topo["configuration_id"] = cfg_id
    try:
        validate_cfg0_integrity(topo)
    except ValueError:
        return cfg_id.strip() == ""
    return cfg_id.strip() != ""


def prop_temporal_window_denies_early_hours(as_of_hour: int) -> bool:
    """
    pre: 0 <= as_of_hour <= 23
    post: __return__
    """
    status = check_adoption_temporal_window(
        "2026-06-15T10:00:00Z",
        "2026-06-15T09:00:00Z",
        f"2026-06-15T{as_of_hour:02d}:00:00Z",
    )
    if as_of_hour < 9:
        return status == "DENIED_NOT_YET_KNOWN"
    if as_of_hour < 10:
        return status == "DENIED_NOT_YET_EFFECTIVE"
    return status == "ALLOWED"


def prop_binding_normalization_detects_actor_change(actor: str) -> bool:
    """
    post: __return__
    """
    prior = _base_binding()
    incoming = _base_binding()
    incoming["authorized_actor"] = actor
    same = _normalize_binding(prior) == _normalize_binding(incoming)
    return same == (actor == "usr-ops")


def prop_conflict_reason_prioritizes_action(action: str) -> bool:
    """
    post: __return__
    """
    prior = _base_binding()
    incoming = _base_binding()
    incoming["action"] = action
    reason = _conflict_reason(prior, incoming)
    if action != "ADOPT":
        return reason == "DIFFERENT_ACTION_FOR_EXISTING_REQUEST_ID"
    return reason == "DIFFERENT_BINDING_FOR_EXISTING_REQUEST_ID"


def prop_is_self_pinned_all_markers_and_negatives(idx: int) -> bool:
    """
    pre: 0 <= idx < 17
    post: __return__
    """
    cases = (
        ("", True),
        ("   ", True),
        ("self", True),
        ("SELF_PIN", True),
        ("self-pin", True),
        ("self_pinned", True),
        ("self-pinned", True),
        ("candidate", True),
        ("incoming", True),
        ("payload", True),
        ("none", True),
        ("unknown", True),
        ("EDI-PUB-1", True),
        ("pinned_manifest", False),
        ("ADR-0054", False),
        ("external_pin", False),
        ("manifest_v1", False),
    )
    pin, want = cases[idx]
    return (
        is_self_pinned(
            pin,
            "EDI-PUB-1",
            expected_digest="11111111",
            candidate_digest="22222222",
        )
        == want
    )


def prop_is_self_pinned_digest_independence(pin_idx: int, with_candidate: bool) -> bool:
    """
    pre: 0 <= pin_idx < 4
    post: __return__
    """
    pins = ("expected_hex", "candidate_hex", "EDI-PUB-1", "pinned_manifest")
    pin = pins[pin_idx]
    candidate = "candidate_hex" if with_candidate else None
    got = is_self_pinned(pin, "EDI-PUB-1", expected_digest="expected_hex", candidate_digest=candidate)
    if pin == "expected_hex" or pin == "EDI-PUB-1":
        return got is True
    if pin == "candidate_hex":
        return got is with_candidate
    return got is False
