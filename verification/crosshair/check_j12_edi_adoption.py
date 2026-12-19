"""CrossHair symbolic contract checks for J12 EDI CFG-0 adoption guards (ADR-0090).

Each property isolates one or two symbolic arguments so CrossHair explores the branch thoroughly
within `--per_condition_timeout=10`.

Run via:
    PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.12 \
        --with crosshair-tool==0.0.118 --with z3-solver==5.5.0.0 \
        python -m crosshair check --per_condition_timeout=10 verification.crosshair.check_j12_edi_adoption
"""
from __future__ import annotations

from integration.edi_adoption import (
    check_adoption_temporal_window,
    classify_adoption_replay,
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


def prop_diff_detects_reversed_line(reverse: bool) -> bool:
    """
    post: __return__
    """
    expected = _mini_topology("TK-1", "CDU")
    candidate = _mini_topology("CDU", "TK-1") if reverse else _mini_topology("TK-1", "CDU")
    diff = diff_cfg0_topologies(expected, candidate)
    if reverse:
        return (not diff["identical"]) and diff["piping_connections"]["reversed"] == ["L-1"]
    return diff["identical"] and diff["piping_connections"]["reversed"] == []


def prop_diff_reports_omitted_equipment(omit_tag: bool) -> bool:
    """
    post: __return__
    """
    expected = _mini_topology()
    candidate = _mini_topology()
    if omit_tag:
        candidate["equipment"] = [e for e in candidate["equipment"] if e["tag"] != "P-1"]
    diff = diff_cfg0_topologies(expected, candidate)
    if omit_tag:
        return (
            not diff["identical"]
            and {"kind": "equipment", "tag": "P-1"} in diff["crosswalk_omissions"]
        )
    return diff["identical"] and diff["crosswalk_omissions"] == []


def prop_validate_rejects_mismatched_pump_line(pump_line: str) -> bool:
    """
    post: __return__
    """
    topo = _mini_topology(pump_line=pump_line)
    try:
        validate_cfg0_integrity(topo)
    except ValueError:
        return pump_line != "L-1"
    return pump_line == "L-1"


def prop_validate_rejects_dangling_endpoint(dst: str) -> bool:
    """
    post: __return__
    """
    topo = _mini_topology(dst=dst)
    try:
        validate_cfg0_integrity(topo)
    except ValueError:
        return dst not in ("TK-1", "CDU", "P-1")
    return dst in ("TK-1", "CDU", "P-1")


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


def prop_replay_detects_actor_change(actor: str) -> bool:
    """
    post: __return__
    """
    prior = _base_binding()
    incoming = _base_binding()
    incoming["authorized_actor"] = actor
    verdict = classify_adoption_replay(prior, incoming)
    if actor == "usr-ops":
        return verdict == "REPLAY"
    return verdict == "CONFLICT"


def prop_is_self_pinned_rejects_matching_source(pin_source: str) -> bool:
    """
    post: __return__
    """
    if is_self_pinned(pin_source, "EDI-PUB-1"):
        return True
    norm = pin_source.strip().lower()
    return norm != "" and norm != "self" and norm != "edi-pub-1"
