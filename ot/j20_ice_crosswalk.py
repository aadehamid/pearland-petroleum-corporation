"""Standalone J20 Refinery A 22-Tag ICE Exchange Crosswalk and Verifiers.

Observable-only stdlib module (no top-level third-party imports, no hidden realism imports).
`yaml` is imported lazily inside `build_refinery_a_crosswalk` so CrossHair symbolic checks
import this module using pure Python stdlib only.
"""
from __future__ import annotations

import json
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

_VALID_TOPIC_SEG_RE = re.compile(r"^[^/+#\s]+$")

from ot.j19_diff import classify_series_differences

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OT_TAGS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_ot_tags.yaml"
DEFAULT_ICE_UNITS_PATH = REPO_ROOT / "semantic" / "adapters" / "contracts" / "ice" / "units.yaml"

QUALITY_HEX_TO_SEVERITY: dict[str, str] = {
    "0x00000000": "Good",
    "0x40000000": "Uncertain",
    "0x80000000": "Bad",
}
CANONICAL_SEVERITIES: tuple[str, ...] = ("Good", "Uncertain", "Bad")

# Exact conversion factors aligned with semantic/adapters/contracts/ice/units.yaml (UNECE Rec 20).
# Kept as a pure-Python tuple for CrossHair checks without loading YAML.
NATIVE_UNIT_FAMILIES: tuple[tuple[str, str, str, float], ...] = (
    ("bbl/h", "J62", "MQH", 0.158987294928),
    ("degC", "CEL", "CEL", 1.0),
    ("bar", "BAR", "KPA", 100.0),
    ("pct", "P1", "P1", 1.0),
    ("t/day", "L71", "KGS", 0.011574074074074073),
    ("mm/s", "C16", "C16", 1.0),
    ("bbl_60F", "BLL", "MTQ", 0.158987294928),
)

NATIVE_UNIT_TO_UNECE: dict[str, tuple[str, str]] = {
    native: (src, canon) for native, src, canon, _factor in NATIVE_UNIT_FAMILIES
}

PPC_V1_SEQ_WRAP_NOTE = (
    "Sparkplug B 3.0.0 and ICE 5dbb953 wrap `seq` modulo 256 (0..255 -> 0). "
    "PPC v1 `ot/sparkplug_ice_pipeline.py` wraps data frames across 1..255 -> 1; "
    "J20 flags that discrepancy and uses strict modulo-256 arithmetic for Sparkplug 3.0.0 verification."
)

ICE_DYNAMIC_ALIAS_NOTE = (
    "ICE 5dbb953 `SparkplugUnsPublisher._alias_for` assigns aliases dynamically by arrival order "
    "(1, 2, 3, ...). The J20 crosswalk assigns stable explicit `destination_alias` integers (1..22) "
    "sorted by `source_id` so alias meaning does not shift with message arrival order."
)

_OPERATIONAL_FRAME_TYPES = frozenset({"NBIRTH", "NDEATH", "DBIRTH", "DDEATH", "DDATA"})
_ALL_FRAME_TYPES = _OPERATIONAL_FRAME_TYPES | frozenset({"STATE", "UNS"})
_STORE_SAMPLE_KEYS = frozenset(
    {
        "value",
        "unit",
        "raw_status",
        "severity",
        "recorded_at_utc",
        "published_at_utc",
        "seq",
        "bd_seq",
    }
)


class LatestSampleStoreError(ValueError):
    """Raised when persisted latest-sample state is corrupt or invalid (fail-closed)."""


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_real(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def next_sparkplug_seq(seq: int) -> int:
    """Advance a Sparkplug B 3.0.0 `seq` counter modulo 256 (0..255 -> 0)."""
    if not _is_strict_int(seq) or not (0 <= seq <= 255):
        raise ValueError(f"Sparkplug seq must be an int in 0..255, got {seq!r}")
    return (seq + 1) % 256


def next_bd_seq(bd_seq: int) -> int:
    """Advance a Sparkplug B 3.0.0 `bdSeq` counter modulo 256 (0..255 -> 0)."""
    if not _is_strict_int(bd_seq) or not (0 <= bd_seq <= 255):
        raise ValueError(f"Sparkplug bd_seq must be an int in 0..255, got {bd_seq!r}")
    return (bd_seq + 1) % 256


def convert_tag_value(value: float, factor: float) -> float:
    """Multiply a raw engineering value by an exact positive unit conversion factor."""
    if not _is_finite_real(value):
        raise ValueError(f"Tag value must be a finite real number, got {value!r}")
    if not _is_finite_real(factor) or float(factor) <= 0.0:
        raise ValueError(f"Conversion factor must be a finite positive real, got {factor!r}")
    out = float(value) * float(factor)
    if not math.isfinite(out):
        raise ValueError(f"Converted tag value is non-finite: {value!r} * {factor!r}")
    return out


def can_emit_ddata(node_online: bool, device_birthed: bool) -> bool:
    """Return True only when the edge node is online and the device has an active DBIRTH."""
    if not isinstance(node_online, bool) or not isinstance(device_birthed, bool):
        raise ValueError("node_online and device_birthed must be booleans")
    return node_online and device_birthed


def retain_policy_valid(is_sparkplug: bool, retain: bool) -> bool:
    """Enforce `retain=False` on `spBv1.0/...` operational frames and `retain=True` on STATE/UNS."""
    if not isinstance(is_sparkplug, bool) or not isinstance(retain, bool):
        raise ValueError("is_sparkplug and retain must be booleans")
    return (not retain) if is_sparkplug else retain


def apply_live_sample_update(live_val: float, incoming_val: float, is_historical: bool) -> float:
    """Return the updated current live value; `is_historical=True` never overwrites live state."""
    if not _is_finite_real(live_val):
        raise ValueError(f"live_val must be finite real, got {live_val!r}")
    if not _is_finite_real(incoming_val):
        raise ValueError(f"incoming_val must be finite real, got {incoming_val!r}")
    if not isinstance(is_historical, bool):
        raise ValueError(f"is_historical must be a boolean, got {is_historical!r}")
    return float(live_val) if is_historical else float(incoming_val)


def map_raw_status_to_severity(raw_status: str) -> str:
    """Map an OPC UA 32-bit hex status code to canonical severity (`Good`/`Uncertain`/`Bad`).

    Exact canonical codes (`0x00000000`, `0x40000000`, `0x80000000`) map directly.
    Any valid 32-bit hex code uses the top 2 OPC UA severity bits (`00` Good, `01` Uncertain,
    `10` Bad). Unrecognized or malformed codes fail closed to `Bad`.
    """
    if not isinstance(raw_status, str):
        return "Bad"
    text = raw_status.strip()
    lower = text.lower()
    if lower in QUALITY_HEX_TO_SEVERITY:
        return QUALITY_HEX_TO_SEVERITY[lower]
    if (
        lower.startswith("0x")
        and len(lower) == 10
        and all(ch in "0123456789abcdef" for ch in lower[2:])
    ):
        code = int(lower, 16)
        top2 = (code >> 30) & 0x3
        if top2 == 0:
            return "Good"
        if top2 == 1:
            return "Uncertain"
        return "Bad"
    return "Bad"


def _isa95_location_for_equipment(equipment_id: str, prop: str) -> tuple[str, str, str]:
    if equipment_id == "CDU":
        return ("area-crude", "cdu-100", "column")
    if equipment_id == "4A":
        eq_class = "regenerator" if "regenerator" in prop else "reactor"
        return ("area-conversion", "fcc-4a", eq_class)
    if equipment_id == "4B":
        return ("area-hcu", "hcu-4b", "reactor")
    if equipment_id == "K-201":
        return ("area-hcu", "hcu-4b", "compressor")
    if equipment_id == "6":
        return ("area-utilities", "smr-6", "reformer")
    if equipment_id == "5A":
        return ("area-hydrotreating", "dht-5a", "hydrotreater")
    if equipment_id == "5B":
        return ("area-hydrotreating", "fds-5b", "hydrotreater")
    if equipment_id == "5C":
        return ("area-reforming", "ref-5c", "reformer")
    if equipment_id == "5D":
        return ("area-hydrotreating", "nht-5d", "hydrotreater")
    if equipment_id.startswith("TK-"):
        return ("area-tankfarm", "tankfarm-ref-a", "tank")
    return ("area-utilities", f"unit-{equipment_id.lower()}", "equipment")


def _slugify_metric(prop: str) -> str:
    return prop.strip().lower().replace("_", "-")


def build_refinery_a_crosswalk(
    ot_tags_path: Path = DEFAULT_OT_TAGS_PATH,
    units_path: Path = DEFAULT_ICE_UNITS_PATH,
) -> list[dict[str, Any]]:
    """Build the pinned 22-tag Refinery A -> ICE crosswalk from golden YAML contracts."""
    import yaml  # Lazy import so pure-stdlib CrossHair checks avoid loading PyYAML.

    ot_doc = yaml.safe_load(Path(ot_tags_path).read_text(encoding="utf-8"))
    units_doc = yaml.safe_load(Path(units_path).read_text(encoding="utf-8"))
    units_by_code = {str(entry["code"]): entry for entry in units_doc.get("units", [])}

    q_enc = ot_doc["quality_encoding"]
    quality_map = {
        str(q_enc["good"]): "Good",
        str(q_enc["uncertain"]): "Uncertain",
        str(q_enc["bad"]): "Bad",
    }

    raw_tags = sorted(ot_doc["tags"], key=lambda t: str(t["tag_id"]))
    rows: list[dict[str, Any]] = []
    for alias_idx, tag in enumerate(raw_tags, start=1):
        source_id = str(tag["tag_id"])
        equipment_id = str(tag["equipment_id"])
        parent_unit = str(tag.get("parent_unit") or equipment_id)
        prop = str(tag["property"])
        native_unit = str(tag["native_unit"])
        if native_unit not in NATIVE_UNIT_TO_UNECE:
            raise ValueError(f"Unmapped native unit {native_unit!r} for tag {source_id!r}")
        source_unit, canonical_unit = NATIVE_UNIT_TO_UNECE[native_unit]

        src_entry = units_by_code.get(source_unit)
        canon_entry = units_by_code.get(canonical_unit)
        if src_entry is None or canon_entry is None:
            raise ValueError(f"Missing UNECE unit definition for {source_unit!r} -> {canonical_unit!r}")
        if str(src_entry["dimension"]) != str(canon_entry["dimension"]):
            raise ValueError(f"Dimension mismatch for {source_unit!r} -> {canonical_unit!r}")
        if str(src_entry["canonical_unit"]) != canonical_unit:
            raise ValueError(f"Canonical unit mismatch for {source_unit!r}: expected {canonical_unit!r}")

        factor = float(src_entry["conversion_to_canonical"])
        eu_lo, eu_hi = float(tag["eu_range"][0]), float(tag["eu_range"][1])
        deadband_pct = float(tag["deadband_pct"])
        deadband_eu = (eu_hi - eu_lo) * deadband_pct / 100.0
        area, production_unit, equipment_class = _isa95_location_for_equipment(equipment_id, prop)
        metric_slug = _slugify_metric(prop)
        uns_topic = (
            f"pearland-petroleum/refinery_a/{area}/{production_unit}/"
            f"{equipment_class}/{equipment_id}/{metric_slug}"
        )

        rows.append(
            {
                "source_id": source_id,
                "destination_alias": alias_idx,
                "alias_strategy": "explicit_stable_sorted_source_id",
                "ice_dynamic_alias_note": ICE_DYNAMIC_ALIAS_NOTE,
                "equipment_id": equipment_id,
                "parent_unit": parent_unit,
                "property": prop,
                "sparkplug_metric_path": f"{equipment_id}/{prop}",
                "uns_topic": uns_topic,
                "datatype": "Double",
                "native_unit": native_unit,
                "source_unit": source_unit,
                "canonical_unit": canonical_unit,
                "factor": factor,
                "sample_seconds": int(tag["sample_seconds"]),
                "deadband_pct": deadband_pct,
                "deadband_eu": deadband_eu,
                "eu_range": [eu_lo, eu_hi],
                "quality_map": dict(quality_map),
                "provenance_class": str(tag.get("provenance_class", "SYNTHETIC")),
            }
        )

    return rows


def verify_sparkplug_session_frames(frames: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Verify Sparkplug B 3.0.0 session lifecycle, seq/bdSeq wrap, retain policy, and history rules."""
    errors: list[str] = []
    node_online = False
    active_bd_seq: int | None = None
    active_group_id: str | None = None
    active_edge_node_id: str | None = None
    session_group_id: str | None = None
    session_edge_node_id: str | None = None
    last_ndeath_bd_seq: int | None = None
    last_seq: int | None = None
    birthed_devices: dict[str, set[str]] = {}
    live_uns_state: dict[str, Any] = {}
    seq_wraps = 0
    bd_seq_wraps = 0
    historical_count = 0

    for idx, frame in enumerate(frames):
        ftype = str(frame.get("frame_type", "")).upper()
        raw_topic = frame.get("topic")
        retain = frame.get("retain")

        if ftype not in _ALL_FRAME_TYPES:
            errors.append(f"frame[{idx}]: unknown frame_type {ftype!r}")
            continue
        if not isinstance(retain, bool):
            errors.append(f"frame[{idx}]: retain must be a boolean, got {retain!r}")
            continue
        if type(raw_topic) is not str or not raw_topic:
            errors.append(f"frame[{idx}]: topic must be a non-empty string, got {raw_topic!r}")
            continue
        topic = raw_topic

        if ftype == "STATE":
            state_parts = topic.split("/")
            if (
                len(state_parts) != 3
                or state_parts[0] != "spBv1.0"
                or state_parts[1] != "STATE"
                or _VALID_TOPIC_SEG_RE.fullmatch(state_parts[2]) is None
            ):
                errors.append(f"frame[{idx}]: STATE topic must match 'spBv1.0/STATE/<host_id>', got {topic!r}")
            if not retain_policy_valid(False, retain):
                errors.append(f"frame[{idx}]: STATE frame must set retain=True")
            continue

        if ftype == "UNS":
            if topic.startswith("spBv1.0/"):
                errors.append(f"frame[{idx}]: UNS topic must not live under 'spBv1.0/', got {topic!r}")
            levels = topic.split("/")
            if len(levels) != 7 or not all(_VALID_TOPIC_SEG_RE.fullmatch(seg) for seg in levels):
                errors.append(
                    f"frame[{idx}]: UNS topic must have exactly 7 non-empty wildcard-free levels, got {topic!r}"
                )
            if not retain_policy_valid(False, retain):
                errors.append(f"frame[{idx}]: enterprise UNS topic must set retain=True")
            is_hist = frame.get("is_historical", False)
            if not isinstance(is_hist, bool):
                errors.append(f"frame[{idx}]: is_historical must be bool, got {is_hist!r}")
                continue
            if is_hist:
                historical_count += 1
                errors.append(
                    f"frame[{idx}]: historical sample must never be published onto retained live UNS topic {topic!r}"
                )
            else:
                live_uns_state[topic] = frame.get("value")
            continue

        # Operational spBv1.0 frames (NBIRTH, NDEATH, DBIRTH, DDEATH, DDATA)
        if not topic.startswith("spBv1.0/") or topic.startswith("spBv1.0/STATE/"):
            errors.append(f"frame[{idx}]: operational {ftype} topic must be under 'spBv1.0/' (non-STATE), got {topic!r}")
        if not retain_policy_valid(True, retain):
            errors.append(f"frame[{idx}]: operational {ftype} frame must set retain=False")
        parts = topic.split("/")
        expected_parts = 4 if ftype in ("NBIRTH", "NDEATH") else 5
        topic_group_id: str | None = None
        topic_edge_node_id: str | None = None
        topic_device_id: str | None = None
        if (
            len(parts) != expected_parts
            or parts[0] != "spBv1.0"
            or parts[2] != ftype
            or not all(_VALID_TOPIC_SEG_RE.fullmatch(seg) for seg in parts)
        ):
            errors.append(
                f"frame[{idx}]: {ftype} topic must match spBv1.0/<group>/{ftype}/<edge>"
                + ("/<device>" if expected_parts == 5 else "")
                + f" with no wildcards or whitespace, got {topic!r}"
            )
        else:
            topic_group_id = parts[1]
            topic_edge_node_id = parts[3]
            if expected_parts == 5:
                topic_device_id = parts[4]

        if ftype == "NBIRTH":
            seq = frame.get("seq")
            bd_seq = frame.get("bd_seq")
            if not _is_strict_int(seq) or seq != 0:
                errors.append(f"frame[{idx}]: NBIRTH must have seq=0, got {seq!r}")
            if not _is_strict_int(bd_seq) or not (0 <= bd_seq <= 255):
                errors.append(f"frame[{idx}]: NBIRTH bd_seq must be int in 0..255, got {bd_seq!r}")
            else:
                if not node_online and last_ndeath_bd_seq is not None:
                    expected_bd = next_bd_seq(last_ndeath_bd_seq)
                    if bd_seq != expected_bd:
                        errors.append(
                            f"frame[{idx}]: reconnect NBIRTH bd_seq={bd_seq} must equal "
                            f"(last_ndeath_bd_seq+1)%256={expected_bd}"
                        )
                    elif last_ndeath_bd_seq == 255 and bd_seq == 0:
                        bd_seq_wraps += 1
                elif node_online and active_bd_seq is not None and bd_seq != active_bd_seq:
                    errors.append(
                        f"frame[{idx}]: in-session NBIRTH rebirth must preserve bd_seq={active_bd_seq}, got {bd_seq}"
                    )
                active_bd_seq = bd_seq
            if topic_group_id is not None and topic_edge_node_id is not None:
                if session_group_id is None:
                    session_group_id = topic_group_id
                    session_edge_node_id = topic_edge_node_id
                elif (topic_group_id != session_group_id or topic_edge_node_id != session_edge_node_id):
                    errors.append(
                        f"frame[{idx}]: NBIRTH identity ({topic_group_id}/{topic_edge_node_id}) "
                        f"does not match session ({session_group_id}/{session_edge_node_id})"
                    )
                active_group_id = session_group_id
                active_edge_node_id = session_edge_node_id
            node_online = True
            last_seq = 0
            birthed_devices.clear()
            continue

        if ftype == "NDEATH":
            bd_seq = frame.get("bd_seq")
            if frame.get("seq") is not None:
                errors.append(f"frame[{idx}]: NDEATH must omit seq (got {frame.get('seq')!r})")
            if not _is_strict_int(bd_seq) or not (0 <= bd_seq <= 255):
                errors.append(f"frame[{idx}]: NDEATH bd_seq must be int in 0..255, got {bd_seq!r}")
            elif active_bd_seq is not None and bd_seq != active_bd_seq:
                errors.append(
                    f"frame[{idx}]: NDEATH bd_seq={bd_seq} does not match active session NBIRTH bd_seq={active_bd_seq}"
                )
            elif active_bd_seq is None:
                errors.append(f"frame[{idx}]: NDEATH received before any NBIRTH")
            if (
                active_group_id is not None
                and topic_group_id is not None
                and (topic_group_id != active_group_id or topic_edge_node_id != active_edge_node_id)
            ):
                errors.append(
                    f"frame[{idx}]: NDEATH identity ({topic_group_id}/{topic_edge_node_id}) "
                    f"does not match active NBIRTH ({active_group_id}/{active_edge_node_id})"
                )
            if _is_strict_int(bd_seq) and 0 <= bd_seq <= 255:
                last_ndeath_bd_seq = bd_seq
            node_online = False
            active_bd_seq = None
            active_group_id = None
            active_edge_node_id = None
            last_seq = None
            birthed_devices.clear()
            continue

        # DBIRTH, DDEATH, DDATA require matching session group/edge identity, online node, and valid seq.
        if (
            active_group_id is not None
            and topic_group_id is not None
            and (topic_group_id != active_group_id or topic_edge_node_id != active_edge_node_id)
        ):
            errors.append(
                f"frame[{idx}]: {ftype} identity ({topic_group_id}/{topic_edge_node_id}) "
                f"does not match active NBIRTH ({active_group_id}/{active_edge_node_id})"
            )
        if not node_online or last_seq is None:
            errors.append(f"frame[{idx}]: {ftype} emitted while node is offline (NBIRTH required first)")
        else:
            seq = frame.get("seq")
            expected_seq = next_sparkplug_seq(last_seq)
            if not _is_strict_int(seq) or not (0 <= seq <= 255):
                errors.append(f"frame[{idx}]: {ftype} seq must be int in 0..255, got {seq!r}")
            elif seq != expected_seq:
                errors.append(f"frame[{idx}]: {ftype} seq={seq} out of sequence (expected {expected_seq})")
                last_seq = seq
            else:
                if last_seq == 255 and seq == 0:
                    seq_wraps += 1
                last_seq = seq

        raw_device_id = frame.get("device_id")
        if type(raw_device_id) is not str or not raw_device_id or raw_device_id != raw_device_id.strip():
            errors.append(f"frame[{idx}]: {ftype} device_id must be a non-empty unpadded string, got {raw_device_id!r}")
            continue
        device_id = raw_device_id
        if topic_device_id is not None and topic_device_id != device_id:
            errors.append(
                f"frame[{idx}]: {ftype} topic device {topic_device_id!r} does not match payload device_id {device_id!r}"
            )

        if ftype == "DBIRTH":
            raw_metrics = frame.get("metrics")
            metric_set = {str(m) for m in raw_metrics} if isinstance(raw_metrics, (list, tuple, set)) else set()
            if device_id in birthed_devices:
                errors.append(
                    f"frame[{idx}]: DBIRTH for already-birthed device {device_id!r} requires prior DDEATH"
                )
            birthed_devices[device_id] = metric_set
        elif ftype == "DDEATH":
            if device_id not in birthed_devices:
                errors.append(f"frame[{idx}]: DDEATH for device {device_id!r} that is not currently birthed")
            else:
                birthed_devices.pop(device_id)
        elif ftype == "DDATA":
            if not can_emit_ddata(node_online, device_id in birthed_devices):
                errors.append(f"frame[{idx}]: DDATA for device {device_id!r} before DBIRTH")
            else:
                declared = birthed_devices[device_id]
                raw_metrics = frame.get("metrics")
                if raw_metrics is not None:
                    if not isinstance(raw_metrics, (list, tuple, set)):
                        errors.append(f"frame[{idx}]: DDATA metrics must be a sequence, got {type(raw_metrics).__name__}")
                    else:
                        undeclared = sorted({str(m) for m in raw_metrics} - declared)
                        if undeclared:
                            errors.append(
                                f"frame[{idx}]: DDATA for device {device_id!r} contains undeclared metrics "
                                f"{undeclared} (DDEATH + expanded DBIRTH required)"
                            )
                elif frame.get("metric") is not None:
                    metric_name = str(frame["metric"])
                    if metric_name not in declared:
                        errors.append(
                            f"frame[{idx}]: DDATA for device {device_id!r} contains undeclared metric "
                            f"{metric_name!r} (DDEATH + expanded DBIRTH required)"
                        )
            is_hist = frame.get("is_historical", False)
            if not isinstance(is_hist, bool):
                errors.append(f"frame[{idx}]: DDATA is_historical must be bool, got {is_hist!r}")
            elif is_hist:
                historical_count += 1
            elif frame.get("uns_topic") and frame.get("value") is not None:
                live_uns_state[str(frame["uns_topic"])] = frame.get("value")

    return {
        "passed": len(errors) == 0,
        "errors": errors,
        "frame_count": len(frames),
        "seq_wraps_observed": seq_wraps,
        "bd_seq_wraps_observed": bd_seq_wraps,
        "historical_count": historical_count,
        "live_uns_state": live_uns_state,
        "ppc_v1_seq_discrepancy_note": PPC_V1_SEQ_WRAP_NOTE,
    }


def compare_raw_and_severity(
    reference_samples: Sequence[tuple[float, float, str]],
    observed_samples: Sequence[tuple[float, float, str]],
    *,
    abs_tol: float = 1e-12,
    rel_tol: float = 1e-12,
) -> dict[str, Any]:
    """Compare timestamped samples separately on raw OPC UA hex codes and canonical severities.

    Proves whether two distinct subcodes inside the same severity bucket (for example
    `0x80000000` vs `0x80010000`) remain distinguishable when raw codes are preserved.
    """
    ref_raw = [(float(t), float(v), str(code)) for t, v, code in reference_samples]
    obs_raw = [(float(t), float(v), str(code)) for t, v, code in observed_samples]

    ref_sev = [(t, v, map_raw_status_to_severity(code)) for t, v, code in ref_raw]
    obs_sev = [(t, v, map_raw_status_to_severity(code)) for t, v, code in obs_raw]

    raw_diff = classify_series_differences(ref_raw, obs_raw, abs_tol=abs_tol, rel_tol=rel_tol)
    sev_diff = classify_series_differences(ref_sev, obs_sev, abs_tol=abs_tol, rel_tol=rel_tol)

    raw_q_count = len(raw_diff["missing_quality_transitions"])
    sev_q_count = len(sev_diff["missing_quality_transitions"])

    return {
        "raw_diff": raw_diff,
        "severity_diff": sev_diff,
        "raw_quality_mismatch_count": raw_q_count,
        "severity_quality_mismatch_count": sev_q_count,
        "raw_subcode_loss_detected": raw_q_count > sev_q_count,
    }


class LatestSampleStore:
    """Atomic JSON store persisting the latest non-historical sample per tag across restarts."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.corrupt: bool = False
        self.error: str | None = None
        self._samples: dict[str, dict[str, Any]] = {}
        self._load()

    def _validate_record(self, tag_id: str, entry: Any) -> dict[str, Any]:
        if not isinstance(entry, dict):
            raise LatestSampleStoreError(f"Record for {tag_id!r} must be a JSON object")
        if set(entry.keys()) != _STORE_SAMPLE_KEYS:
            raise LatestSampleStoreError(
                f"Record for {tag_id!r} has unexpected keys: {sorted(entry.keys())}"
            )
        val = entry["value"]
        if not _is_finite_real(val):
            raise LatestSampleStoreError(f"Non-finite or non-numeric value for {tag_id!r}: {val!r}")
        unit = entry["unit"]
        raw_status = entry["raw_status"]
        severity = entry["severity"]
        rec_ts = entry["recorded_at_utc"]
        pub_ts = entry["published_at_utc"]
        seq = entry["seq"]
        bd_seq = entry["bd_seq"]
        for label, s in (
            ("unit", unit),
            ("raw_status", raw_status),
            ("recorded_at_utc", rec_ts),
            ("published_at_utc", pub_ts),
        ):
            if not isinstance(s, str) or not s.strip():
                raise LatestSampleStoreError(f"Invalid {label} for {tag_id!r}: {s!r}")
        if severity not in CANONICAL_SEVERITIES:
            raise LatestSampleStoreError(f"Invalid severity for {tag_id!r}: {severity!r}")
        expected_sev = map_raw_status_to_severity(raw_status)
        if severity != expected_sev:
            raise LatestSampleStoreError(
                f"Severity {severity!r} does not match raw_status {raw_status!r} ({expected_sev!r}) for {tag_id!r}"
            )
        if not _is_strict_int(seq) or not (0 <= seq <= 255):
            raise LatestSampleStoreError(f"Invalid seq for {tag_id!r}: {seq!r}")
        if not _is_strict_int(bd_seq) or not (0 <= bd_seq <= 255):
            raise LatestSampleStoreError(f"Invalid bd_seq for {tag_id!r}: {bd_seq!r}")
        return {
            "value": float(val),
            "unit": unit,
            "raw_status": raw_status,
            "severity": severity,
            "recorded_at_utc": rec_ts,
            "published_at_utc": pub_ts,
            "seq": seq,
            "bd_seq": bd_seq,
        }

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict) or payload.get("schema_version") != "1.0.0":
                raise LatestSampleStoreError("Invalid LatestSampleStore schema_version")
            samples = payload.get("samples")
            if not isinstance(samples, dict):
                raise LatestSampleStoreError("LatestSampleStore 'samples' must be a JSON object")
            validated: dict[str, dict[str, Any]] = {}
            for tag_id, entry in samples.items():
                if not isinstance(tag_id, str) or not tag_id.strip():
                    raise LatestSampleStoreError(f"Invalid tag_id key: {tag_id!r}")
                validated[tag_id] = self._validate_record(tag_id, entry)
            self._samples = validated
        except (json.JSONDecodeError, OSError, LatestSampleStoreError, ValueError, TypeError, OverflowError) as exc:
            self.corrupt = True
            self.error = str(exc)
            raise LatestSampleStoreError(f"CORRUPT_LATEST_SAMPLE_STORE: {exc}") from exc

    def _persist(self, samples: Mapping[str, dict[str, Any]] | None = None) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        target_samples = self._samples if samples is None else samples
        payload = {"schema_version": "1.0.0", "samples": dict(target_samples)}
        raw = json.dumps(payload, sort_keys=True, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=".j20_store_", suffix=".tmp", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(raw)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, self.path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def record(
        self,
        *,
        tag_id: str,
        value: float,
        unit: str,
        raw_status: str,
        recorded_at_utc: str,
        published_at_utc: str,
        seq: int,
        bd_seq: int,
        is_historical: bool = False,
    ) -> bool:
        """Persist a live sample atomically. Returns False and leaves state unchanged if historical."""
        if not isinstance(is_historical, bool):
            raise ValueError(f"is_historical must be a boolean, got {is_historical!r}")
        if not isinstance(tag_id, str) or not tag_id.strip():
            raise ValueError(f"tag_id must be a non-empty string, got {tag_id!r}")
        severity = map_raw_status_to_severity(raw_status)
        entry = self._validate_record(
            tag_id,
            {
                "value": value,
                "unit": unit,
                "raw_status": raw_status,
                "severity": severity,
                "recorded_at_utc": recorded_at_utc,
                "published_at_utc": published_at_utc,
                "seq": seq,
                "bd_seq": bd_seq,
            },
        )
        if is_historical:
            return False
        candidate = {**self._samples, tag_id: entry}
        self._persist(candidate)
        self._samples = candidate
        return True

    def get(self, tag_id: str) -> dict[str, Any] | None:
        item = self._samples.get(tag_id)
        return dict(item) if item is not None else None

    def all_samples(self) -> dict[str, dict[str, Any]]:
        return {k: dict(v) for k, v in sorted(self._samples.items())}
