#!/usr/bin/env python3
"""J20 (#140): Verify which of the 22 PPC Refinery A OT tags survive the ICE exchange.

Produces two strictly separated top-level sections:
- `json_transport_smoke`: validates all 22 tags strictly within `eu_range` (using `6500.0`
  for `REFA.TK101.LI_101.PV` instead of the legacy `120000.0 > 13000.0` WP-7A override),
  verifies all 7 UNECE unit families (`J62->MQH`, `CEL`, `BAR->KPA`, `P1`, `L71->KGS`,
  `C16`, `BLL->MTQ`), cadences (`3` at 1s, `19` at 60s), `LatestSampleStore` fresh-instance
  persistence, `bd_seq` `0->1` reconnect and `255->0` wrap, `seq` wrap `254->255->0->1`,
  genuine `Good->Bad->Good` transitions, distinct `Bad` subcode preservation,
  `is_historical=True` non-overwrite, and optional read-only `git archive` ICE `5dbb953`
  + loopback Mosquitto broker transport (reporting `UNTESTED_*` honestly when unavailable).
- `site_wire_capture`: reports `UNTESTED_CAPTURE_UNAVAILABLE` unless an authorized site
  Sparkplug B Protobuf capture is supplied; JSON smoke results never establish wire
  compatibility.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from typing import Any, Mapping

from ot.j20_ice_crosswalk import (
    DEFAULT_ICE_UNITS_PATH,
    DEFAULT_OT_TAGS_PATH,
    ICE_DYNAMIC_ALIAS_NOTE,
    LatestSampleStore,
    PPC_V1_SEQ_WRAP_NOTE,
    build_refinery_a_crosswalk,
    compare_raw_and_severity,
    convert_tag_value,
    next_bd_seq,
    next_sparkplug_seq,
    verify_sparkplug_session_frames,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
ICE_RUNTIME_COMMIT = "5dbb953319dbbe4b59a19e2e947effc1d1364479"

# Independent physical conversion constants (UNECE Rec 20) kept separate from units.yaml
# so unit_family_checks cannot pass tautologically when units.yaml has a wrong factor.
_INDEPENDENT_UNIT_FACTORS: dict[str, float] = {
    "J62->MQH": 42.0 * 0.003785411784,  # 42 US gal/bbl * 3.785411784 L/gal * 1e-3 m3/L
    "CEL->CEL": 1.0,
    "BAR->KPA": 100.0,
    "P1->P1": 1.0,
    "L71->KGS": 1000.0 / 86400.0,  # 1 metric tonne / 86,400 s
    "C16->C16": 1.0,
    "BLL->MTQ": 42.0 * 0.003785411784,
}


def _nominal_in_range_value(row: Mapping[str, Any]) -> float:
    """Return a deterministic nominal raw value strictly inside `eu_range`."""
    tag_id = str(row["source_id"])
    lo, hi = float(row["eu_range"][0]), float(row["eu_range"][1])
    overrides = {
        "REFA.HCU.PI_4103.PV": 140.0,
        "REFA.HCU.FI_4101.PV": 1666.666667,
        "REFA.DHT.FI_5101.PV": 40.0,
        "REFA.TK101.LI_101.PV": 6500.0,  # Strictly inside [0.0, 13000.0] (fixes WP-7A 120000 override).
    }
    val = overrides.get(tag_id, round(lo + 0.5 * (hi - lo), 4))
    if not (lo <= val <= hi):
        raise ValueError(f"Nominal value {val} for {tag_id} outside eu_range [{lo}, {hi}]")
    return float(val)


def _scan_payload_for_leaks(raw_bytes: bytes, *, artifact_name: str) -> dict[str, Any]:
    """Run PPC observable leak check before passing bytes to any sibling runtime."""
    from evaluations.v2_boundary_audit import (
        scan_observable_bytes_v2,
        v2_forbidden_observable_markers,
    )

    markers = tuple(dict.fromkeys(v2_forbidden_observable_markers()))
    hits = list(scan_observable_bytes_v2(raw_bytes, markers=markers))
    if hits:
        raise RuntimeError(f"Observable leak scan failed for {artifact_name}: {hits}")
    return {
        "artifact": artifact_name,
        "scanned_bytes": len(raw_bytes),
        "finding_count": 0,
    }


def _build_session_lifecycle_frames(crosswalk: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build deterministic Sparkplug B 3.0.0 frames covering wrap, reconnect, quality, and history."""
    hcu = next(r for r in crosswalk if r["source_id"] == "REFA.HCU.PI_4103.PV")
    topic_base = "spBv1.0/pearland-petroleum:refinery_a"
    frames: list[dict[str, Any]] = [
        {"frame_type": "STATE", "topic": "spBv1.0/STATE/ppc-j20-host", "retain": True},
        {"frame_type": "NBIRTH", "topic": f"{topic_base}/NBIRTH/edge-ref-a", "retain": False, "seq": 0, "bd_seq": 0},
        {
            "frame_type": "DBIRTH",
            "topic": f"{topic_base}/DBIRTH/edge-ref-a/4B",
            "retain": False,
            "seq": 1,
            "device_id": "4B",
            "metrics": [hcu["sparkplug_metric_path"]],
        },
        # Walk seq from 2 through 255, wrap 255 -> 0 -> 1.
    ]
    seq = 1
    for step in range(2, 258):
        seq = next_sparkplug_seq(seq)
        val = 14000.0 + float(step % 5)
        frames.append(
            {
                "frame_type": "DDATA",
                "topic": f"{topic_base}/DDATA/edge-ref-a/4B",
                "retain": False,
                "seq": seq,
                "device_id": "4B",
                "is_historical": False,
                "uns_topic": hcu["uns_topic"],
                "value": val,
            }
        )
    # Retained 7-level UNS live frame matches latest non-historical value (14002.0 at step 257).
    # Placed BEFORE the historical DDATA backfill so an overwrite bug in DDATA is never masked.
    frames.append(
        {
            "frame_type": "UNS",
            "topic": hcu["uns_topic"],
            "retain": True,
            "is_historical": False,
            "value": 14002.0,
        }
    )
    # Historical backfill frame must not overwrite live_uns_state (no later UNS write follows).
    seq = next_sparkplug_seq(seq)
    frames.append(
        {
            "frame_type": "DDATA",
            "topic": f"{topic_base}/DDATA/edge-ref-a/4B",
            "retain": False,
            "seq": seq,
            "device_id": "4B",
            "is_historical": True,
            "metrics": [hcu["sparkplug_metric_path"]],
            "uns_topic": hcu["uns_topic"],
            "value": 9999.0,
        }
    )
    # Session 1 clean death and Session 2 reconnect (bd_seq 0 -> 1).
    frames.append(
        {"frame_type": "NDEATH", "topic": f"{topic_base}/NDEATH/edge-ref-a", "retain": False, "bd_seq": 0}
    )
    frames.append(
        {"frame_type": "NBIRTH", "topic": f"{topic_base}/NBIRTH/edge-ref-a", "retain": False, "seq": 0, "bd_seq": 1}
    )
    # DDEATH before re-birthing an already-born device on metric-set expansion.
    frames.append(
        {
            "frame_type": "DBIRTH",
            "topic": f"{topic_base}/DBIRTH/edge-ref-a/4B",
            "retain": False,
            "seq": 1,
            "device_id": "4B",
            "metrics": [hcu["sparkplug_metric_path"]],
        }
    )
    frames.append(
        {
            "frame_type": "DDEATH",
            "topic": f"{topic_base}/DDEATH/edge-ref-a/4B",
            "retain": False,
            "seq": 2,
            "device_id": "4B",
        }
    )
    frames.append(
        {
            "frame_type": "DBIRTH",
            "topic": f"{topic_base}/DBIRTH/edge-ref-a/4B",
            "retain": False,
            "seq": 3,
            "device_id": "4B",
            "metrics": [hcu["sparkplug_metric_path"], "4B/extra_diagnostic"],
        }
    )
    frames.append(
        {"frame_type": "NDEATH", "topic": f"{topic_base}/NDEATH/edge-ref-a", "retain": False, "bd_seq": 1}
    )
    return frames


_EXPECTED_ICE_DDATA_METRIC_KEYS = frozenset(
    {
        "kind",
        "name",
        "alias",
        "datatype",
        "unit",
        "quality",
        "is_historical",
        "timestamp_utc_ms",
    }
)
_LIVE_ICE_GROUP_ID = "pearland-petroleum:refinery_a"
_LIVE_ICE_EDGE_NODE_ID = "edge-ref-a"


def _check_decoded_uns_payload_map(
    payload_map: dict[str, Any],
    expected_by_topic: dict[str, dict[str, Any]],
    converted_by_tag: dict[str, dict[str, Any]],
    expected_ts_by_tag: dict[str, int],
) -> tuple[bool, bool, bool, bool, bool]:
    """Verify decoded broker UNS JSON payloads for all 22 tags (value, unit, quality, timestamp)."""
    expected_topics = set(expected_by_topic.keys())
    all_seen = set(payload_map.keys()) == expected_topics
    values_match = True
    units_match = True
    qualities_good = True
    timestamps_match = True
    for utopic, row in expected_by_topic.items():
        payload = payload_map.get(utopic)
        if not isinstance(payload, dict):
            values_match = False
            units_match = False
            qualities_good = False
            timestamps_match = False
            continue
        sid = row["source_id"]
        exp_val = float(converted_by_tag[sid]["canonical_value"])
        got_val = payload.get("value")
        if (
            not isinstance(got_val, (int, float))
            or isinstance(got_val, bool)
            or not math.isfinite(float(got_val))
            or not math.isclose(float(got_val), exp_val, rel_tol=1e-9, abs_tol=1e-9)
        ):
            values_match = False
        if payload.get("unit") != row["canonical_unit"]:
            units_match = False
        if payload.get("quality") != "Good":
            qualities_good = False
        got_ts = payload.get("timestamp_utc_ms")
        if isinstance(got_ts, bool) or not isinstance(got_ts, int) or got_ts != expected_ts_by_tag[sid]:
            timestamps_match = False
    return all_seen, values_match, units_match, qualities_good, timestamps_match


def _verify_live_ice_broker_exchange(
    data: dict[str, Any],
    *,
    crosswalk: list[dict[str, Any]],
    converted_by_tag: dict[str, dict[str, Any]],
    observations: list[dict[str, Any]],
) -> dict[str, Any]:
    """Verify live ICE exchange strictly from decoded Mosquitto broker payloads."""
    expected_by_topic = {r["uns_topic"]: r for r in crosswalk}
    expected_topics = set(expected_by_topic.keys())
    expected_ts_by_tag = {str(o["plc_tag"]): int(o["timestamp_utc_ms"]) for o in observations}

    retained_uns_payloads = data.get("retained_uns_payloads", {})
    live_uns_payloads = data.get("live_uns_payloads", {})
    live_ddata_metrics = data.get("live_ddata_metrics", {})
    retained_decode_errors = data.get("retained_uns_decode_errors", [])
    live_uns_decode_errors = data.get("live_uns_decode_errors", [])
    live_ddata_decode_errors = data.get("live_ddata_decode_errors", [])

    (
        ret_all_seen,
        ret_values_match,
        ret_units_match,
        ret_qualities_good,
        ret_timestamps_match,
    ) = _check_decoded_uns_payload_map(
        retained_uns_payloads if isinstance(retained_uns_payloads, dict) else {},
        expected_by_topic,
        converted_by_tag,
        expected_ts_by_tag,
    )
    (
        live_all_seen,
        live_values_match,
        live_units_match,
        live_qualities_good,
        live_timestamps_match,
    ) = _check_decoded_uns_payload_map(
        live_uns_payloads if isinstance(live_uns_payloads, dict) else {},
        expected_by_topic,
        converted_by_tag,
        expected_ts_by_tag,
    )

    ddata_metrics_map = live_ddata_metrics if isinstance(live_ddata_metrics, dict) else {}
    expected_metric_paths = {r["sparkplug_metric_path"]: r for r in crosswalk}
    ddata_all_seen = set(ddata_metrics_map.keys()) == set(expected_metric_paths.keys())
    ddata_fields_match = True
    ddata_routing_match = True
    ddata_no_unexpected_keys = True
    ddata_aliases_unique = True
    seen_aliases: set[int] = set()
    for mpath, row in expected_metric_paths.items():
        entry = ddata_metrics_map.get(mpath)
        if not isinstance(entry, dict):
            ddata_fields_match = False
            ddata_routing_match = False
            ddata_no_unexpected_keys = False
            continue
        # Accept either {metric, group_id, edge_node_id, device_id} envelope or bare metric dict (requires envelope for routing).
        if "metric" in entry and isinstance(entry.get("metric"), dict):
            metric = entry["metric"]
            if (
                entry.get("group_id") != _LIVE_ICE_GROUP_ID
                or entry.get("edge_node_id") != _LIVE_ICE_EDGE_NODE_ID
                or entry.get("device_id") != row["equipment_id"]
            ):
                ddata_routing_match = False
        else:
            metric = entry
            ddata_routing_match = False
        if set(metric.keys()) != _EXPECTED_ICE_DDATA_METRIC_KEYS:
            ddata_no_unexpected_keys = False
            ddata_fields_match = False
        sid = row["source_id"]
        if metric.get("kind") != "process":
            ddata_fields_match = False
        if metric.get("name") != mpath:
            ddata_fields_match = False
        alias = metric.get("alias")
        if isinstance(alias, bool) or not isinstance(alias, int) or alias < 1:
            ddata_fields_match = False
        elif alias in seen_aliases:
            ddata_aliases_unique = False
            ddata_fields_match = False
        else:
            seen_aliases.add(alias)
        if metric.get("datatype") != "Double":
            ddata_fields_match = False
        if metric.get("is_historical") is not False:
            ddata_fields_match = False
        if metric.get("unit") != row["canonical_unit"]:
            ddata_fields_match = False
        if metric.get("quality") != "Good":
            ddata_fields_match = False
        got_ts = metric.get("timestamp_utc_ms")
        if isinstance(got_ts, bool) or not isinstance(got_ts, int) or got_ts != expected_ts_by_tag[sid]:
            ddata_fields_match = False

    topics_match = set(data.get("retained_uns_topics", [])) == expected_topics
    decode_ok = (
        len(retained_decode_errors) == 0
        and len(live_uns_decode_errors) == 0
        and len(live_ddata_decode_errors) == 0
    )
    passed = (
        data.get("conformed_count") == 22
        and data.get("published_count") == 22
        and data.get("retained_sparkplug_operational_count") == 0
        and data.get("retained_uns_topic_count") == 22
        and int(data.get("retained_state_count", 0)) >= 1
        and decode_ok
        and topics_match
        and ret_all_seen
        and ret_values_match
        and ret_units_match
        and ret_qualities_good
        and ret_timestamps_match
        and live_all_seen
        and live_values_match
        and live_units_match
        and live_qualities_good
        and live_timestamps_match
        and ddata_all_seen
        and ddata_fields_match
        and ddata_routing_match
        and ddata_no_unexpected_keys
        and ddata_aliases_unique
    )
    return {
        "passed": passed,
        "decode_ok": decode_ok,
        "retained_uns_topics_match": topics_match,
        "retained_uns_all_matched": ret_all_seen,
        "retained_uns_value_match": ret_values_match,
        "retained_uns_unit_match": ret_units_match,
        "retained_uns_quality_good": ret_qualities_good,
        "retained_uns_timestamp_match": ret_timestamps_match,
        "live_uns_all_matched": live_all_seen,
        "live_uns_value_match": live_values_match,
        "live_uns_unit_match": live_units_match,
        "live_uns_quality_good": live_qualities_good,
        "live_uns_timestamp_match": live_timestamps_match,
        "live_ddata_all_matched": ddata_all_seen,
        "live_ddata_fields_match": ddata_fields_match,
        "live_ddata_routing_match": ddata_routing_match,
        "live_ddata_no_unexpected_keys": ddata_no_unexpected_keys,
        "live_ddata_aliases_unique": ddata_aliases_unique,
        "live_ddata_carries_value": False,
        "live_ddata_value_note": (
            "ICE 5dbb953 SparkplugMetricContract sets additionalProperties=false with no value "
            "property; numeric values are carried and verified on the 22 live and retained ISA-95 UNS payloads."
        ),
        "live_ddata_metric_count": len(ddata_metrics_map),
    }


def _run_optional_live_ice_probe(
    *,
    crosswalk: list[dict[str, Any]],
    converted_by_tag: dict[str, dict[str, Any]],
    observations: list[dict[str, Any]],
    ot_tags_path: Path,
    units_path: Path,
) -> dict[str, Any]:
    """Optionally invoke read-only `git archive` ICE `5dbb953` + loopback Mosquitto."""
    from evaluations.wp7a_sibling_runtime_interop import (
        discover_sibling_repos,
        extract_pinned_commit,
        find_mosquitto_binary,
    )

    repos, unavailable = discover_sibling_repos()
    if "ice" not in repos:
        return {
            "status": "UNTESTED_SIBLING_REPO_UNAVAILABLE",
            "reason": unavailable.get("ice", "ice_repo_not_found"),
            "ice_commit": ICE_RUNTIME_COMMIT,
        }

    mosquitto_bin = find_mosquitto_binary()
    if mosquitto_bin is None:
        return {
            "status": "UNTESTED_BROKER_UNAVAILABLE",
            "reason": "mosquitto_binary_not_found",
            "ice_commit": ICE_RUNTIME_COMMIT,
        }

    missing_pkgs = [p for p in ("paho", "pydantic", "yaml") if importlib.util.find_spec(p) is None]
    if missing_pkgs:
        return {
            "status": "UNTESTED_BROKER_UNAVAILABLE",
            "reason": f"missing_python_packages:{','.join(missing_pkgs)}",
            "ice_commit": ICE_RUNTIME_COMMIT,
        }

    import yaml
    from evaluations.wp7a_upstream_v1_contracts import _project_refinery_a_mapping_table

    ot_doc = yaml.safe_load(ot_tags_path.read_text(encoding="utf-8"))
    mapping_table, _coverage = _project_refinery_a_mapping_table(ot_doc)
    payload_bytes = json.dumps(
        {"mapping_table": mapping_table, "observations": observations},
        sort_keys=True,
    ).encode("utf-8")
    leak_receipt = _scan_payload_for_leaks(
        payload_bytes, artifact_name="observable/j20/ice_live_input.json"
    )

    snippet = r'''
import json, math, os, signal, socket, subprocess, sys, threading, time, uuid
from pathlib import Path
import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion
from scada_harmonizer.datagen.plc_mapping import MappingTable, load_units_yaml
from scada_harmonizer.runtime import (
    HarmonizationPipeline,
    MqttBrokerConfig,
    PahoMqttTransport,
    RawSiteObservation,
    SparkplugUnsPublisher,
    stream_observations_to_broker,
)

payload_path = Path(sys.argv[1])
units_yaml = Path(sys.argv[2])
mosquitto_bin = sys.argv[3]
tmp_root = Path(sys.argv[4])

bundle = json.loads(payload_path.read_text(encoding="utf-8"))
table = MappingTable.model_validate(bundle["mapping_table"])
units = load_units_yaml(units_yaml)
pipeline = HarmonizationPipeline(table, units)
raw_obs = [RawSiteObservation.model_validate(o) for o in bundle["observations"]]
conformed = [pipeline.conform(o) for o in raw_obs]

with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]

conf = tmp_root / "mosquitto.conf"
conf.write_text(
    f"listener {port} 127.0.0.1\nallow_anonymous true\npersistence false\n",
    encoding="utf-8",
)
# Keep mosquitto in the outer runner's process group so outer timeout killpg reaps both.
proc = subprocess.Popen(
    [mosquitto_bin, "-c", str(conf)],
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
try:
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                break
        except OSError:
            time.sleep(0.05)
    else:
        raise TimeoutError(f"mosquitto failed to listen on 127.0.0.1:{port}")

    barrier_topic = f"__j20_probe/barrier/{uuid.uuid4().hex}"
    live_suback = threading.Event()
    live_barrier = threading.Event()
    captured = []
    lock = threading.Lock()
    sub = mqtt.Client(callback_api_version=CallbackAPIVersion.VERSION2)
    def on_sub_connect(client, _u, _f, rc, _p=None):
        if getattr(rc, "is_failure", rc != 0):
            raise RuntimeError(f"live subscriber connect failed: {rc}")
        client.subscribe("#", qos=1)
    def on_sub_suback(_c, _u, _mid, _rcs, _p=None):
        live_suback.set()
    def on_msg(_c, _u, msg):
        if msg.topic == barrier_topic:
            live_barrier.set()
            return
        with lock:
            captured.append((msg.topic, bytes(msg.payload), bool(msg.retain)))
    sub.on_connect = on_sub_connect
    sub.on_subscribe = on_sub_suback
    sub.on_message = on_msg
    sub.connect("127.0.0.1", port, keepalive=30)
    sub.loop_start()
    if not live_suback.wait(timeout=5.0):
        raise TimeoutError("live subscriber failed to receive SUBACK")

    cfg = MqttBrokerConfig(host="127.0.0.1", port=port, client_id="ppc-j20-edge")
    transport = PahoMqttTransport(cfg)
    pub = SparkplugUnsPublisher(
        enterprise="pearland-petroleum",
        site="refinery_a",
        edge_node_id="edge-ref-a",
        host_id="ppc-j20-host",
        transport=transport,
        initial_bd_seq=0,
    )
    transport.connect()
    try:
        pub.publish_host_state(online=True, timestamp_utc_ms=1764460800000)
        pub.birth(timestamp_utc_ms=1764460800000)
        summary = stream_observations_to_broker(
            pipeline=pipeline,
            publisher=pub,
            observations=raw_obs,
            emit_death_on_complete=True,
        )
        # Publish a non-retained QoS 1 barrier after the stream completes to drain live delivery.
        transport.publish(barrier_topic, b"done", qos=1, retain=False)
        if not live_barrier.wait(timeout=5.0):
            raise TimeoutError("live subscriber barrier not received")
    finally:
        transport.close()
        sub.disconnect()
        sub.loop_stop()

    # Verify broker retained state with a late-joining subscriber synced via SUBACK + barrier.
    # MQTT delivers broker-retained messages on subscribe before subsequent QoS 1 publishes.
    late_suback = threading.Event()
    late_barrier = threading.Event()
    late_retained = []
    late_lock = threading.Lock()
    late = mqtt.Client(callback_api_version=CallbackAPIVersion.VERSION2)
    def on_late_connect(client, _u, _f, rc, _p=None):
        if getattr(rc, "is_failure", rc != 0):
            raise RuntimeError(f"late subscriber connect failed: {rc}")
        client.subscribe("#", qos=1)
    def on_late_suback(_c, _u, _mid, _rcs, _p=None):
        late_suback.set()
    def on_late(_c, _u, msg):
        if msg.topic == barrier_topic:
            late_barrier.set()
            return
        if msg.retain:
            with late_lock:
                late_retained.append((msg.topic, bytes(msg.payload)))
    late.on_connect = on_late_connect
    late.on_subscribe = on_late_suback
    late.on_message = on_late
    late.connect("127.0.0.1", port, keepalive=30)
    late.loop_start()
    try:
        if not late_suback.wait(timeout=5.0):
            raise TimeoutError("late subscriber failed to receive SUBACK")
        fence = mqtt.Client(callback_api_version=CallbackAPIVersion.VERSION2)
        fence.connect("127.0.0.1", port, keepalive=30)
        fence.loop_start()
        try:
            info = fence.publish(barrier_topic, b"late-done", qos=1, retain=False)
            info.wait_for_publish(timeout=5.0)
        finally:
            fence.disconnect()
            fence.loop_stop()
        if not late_barrier.wait(timeout=5.0):
            raise TimeoutError("late subscriber barrier not received")
    finally:
        late.disconnect()
        late.loop_stop()

    with lock:
        live_snapshot = list(captured)
    with late_lock:
        late_snapshot = list(late_retained)

    live_sp_retained = [
        t for t, _p, r in live_snapshot if t.startswith("spBv1.0/") and not t.startswith("spBv1.0/STATE/") and r
    ]
    late_sp = [t for t, _p in late_snapshot if t.startswith("spBv1.0/") and not t.startswith("spBv1.0/STATE/")]
    retained_state = sorted({t for t, _p in late_snapshot if t.startswith("spBv1.0/STATE/")})

    retained_uns_payloads = {}
    retained_uns_decode_errors = []
    for topic, raw_payload in late_snapshot:
        if topic.startswith("spBv1.0/"):
            continue
        try:
            decoded = json.loads(raw_payload.decode("utf-8"))
        except Exception as exc:
            retained_uns_decode_errors.append(f"{topic}: {exc}")
            continue
        if not isinstance(decoded, dict):
            retained_uns_decode_errors.append(f"{topic}: payload is not a JSON object")
            continue
        if topic in retained_uns_payloads:
            retained_uns_decode_errors.append(f"{topic}: duplicate retained UNS frame")
            continue
        retained_uns_payloads[topic] = decoded

    live_uns_payloads = {}
    live_uns_decode_errors = []
    live_ddata_metrics = {}
    live_ddata_decode_errors = []
    for topic, raw_payload, _retain in live_snapshot:
        if topic.startswith("spBv1.0/STATE/"):
            continue
        if topic.startswith("spBv1.0/"):
            parts = topic.split("/")
            if len(parts) >= 3 and parts[2] == "DDATA":
                if len(parts) != 5:
                    live_ddata_decode_errors.append(f"{topic}: malformed DDATA topic segment count")
                    continue
                try:
                    decoded = json.loads(raw_payload.decode("utf-8"))
                except Exception as exc:
                    live_ddata_decode_errors.append(f"{topic}: {exc}")
                    continue
                if not isinstance(decoded, dict):
                    live_ddata_decode_errors.append(f"{topic}: payload is not a JSON object")
                    continue
                if (
                    decoded.get("group_id") != parts[1]
                    or decoded.get("edge_node_id") != parts[3]
                    or decoded.get("device_id") != parts[4]
                    or decoded.get("msg_type") != "DDATA"
                ):
                    live_ddata_decode_errors.append(f"{topic}: JSON body routing mismatch")
                    continue
                metrics = decoded.get("metrics")
                if not isinstance(metrics, list) or len(metrics) == 0:
                    live_ddata_decode_errors.append(f"{topic}: metrics must be a non-empty list")
                    continue
                for metric in metrics:
                    if not isinstance(metric, dict) or not isinstance(metric.get("name"), str) or not metric.get("name"):
                        live_ddata_decode_errors.append(f"{topic}: malformed metric entry")
                        continue
                    mname = metric["name"]
                    if mname in live_ddata_metrics:
                        live_ddata_decode_errors.append(f"{topic}: duplicate DDATA metric {mname}")
                        continue
                    live_ddata_metrics[mname] = {
                        "group_id": parts[1],
                        "edge_node_id": parts[3],
                        "device_id": parts[4],
                        "metric": metric,
                    }
            continue
        try:
            decoded = json.loads(raw_payload.decode("utf-8"))
        except Exception as exc:
            live_uns_decode_errors.append(f"{topic}: {exc}")
            continue
        if not isinstance(decoded, dict):
            live_uns_decode_errors.append(f"{topic}: payload is not a JSON object")
            continue
        if topic in live_uns_payloads:
            live_uns_decode_errors.append(f"{topic}: duplicate live UNS frame")
            continue
        live_uns_payloads[topic] = decoded

    retained_uns = sorted({t for t, _p in late_snapshot if not t.startswith("spBv1.0/")})

    out = {
        "conformed_count": len(conformed),
        "published_count": summary.published_count,
        "retained_sparkplug_operational_count": len(set(live_sp_retained) | set(late_sp)),
        "retained_uns_topic_count": len(retained_uns),
        "retained_uns_topics": retained_uns,
        "retained_uns_payloads": retained_uns_payloads,
        "retained_uns_decode_errors": retained_uns_decode_errors,
        "live_uns_payloads": live_uns_payloads,
        "live_uns_decode_errors": live_uns_decode_errors,
        "live_ddata_metrics": live_ddata_metrics,
        "live_ddata_decode_errors": live_ddata_decode_errors,
        "retained_state_count": len(retained_state),
        "unique_uns_topics": list(summary.unique_uns_topics),
    }
    print(json.dumps(out))
finally:
    proc.terminate()
    try:
        proc.wait(timeout=3.0)
    except Exception:
        proc.kill()
        proc.wait(timeout=3.0)
'''
    with tempfile.TemporaryDirectory(prefix="ppc_j20_ice_") as td:
        td_path = Path(td)
        extracted = extract_pinned_commit(repos["ice"], ICE_RUNTIME_COMMIT, td_path / "ice")
        payload_path = td_path / "ice_input.json"
        payload_path.write_bytes(payload_bytes)
        env = dict(os.environ)
        env["PYTHONPATH"] = str(extracted / "src")
        proc = subprocess.Popen(
            [sys.executable, "-c", snippet, str(payload_path), str(units_path), mosquitto_bin, str(td_path)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        try:
            stdout, stderr = proc.communicate(timeout=30)
            returncode = proc.returncode
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait(timeout=3.0)
            return {
                "status": "FAILED",
                "ice_commit": ICE_RUNTIME_COMMIT,
                "reason": "live_ice_probe_timeout",
            }
        if returncode != 0:
            return {
                "status": "FAILED",
                "ice_commit": ICE_RUNTIME_COMMIT,
                "returncode": returncode,
                "stderr": stderr[-1000:],
            }
        data = json.loads(stdout.strip().splitlines()[-1])
        broker_check = _verify_live_ice_broker_exchange(
            data,
            crosswalk=crosswalk,
            converted_by_tag=converted_by_tag,
            observations=observations,
        )
        return {
            "status": "PASSED" if broker_check["passed"] else "FAILED",
            "ice_commit": ICE_RUNTIME_COMMIT,
            "leak_check": leak_receipt,
            "broker_verification_source": "decoded_mqtt_payloads",
            **{k: v for k, v in broker_check.items() if k != "passed"},
            **{
                k: v
                for k, v in data.items()
                if k not in ("retained_uns_payloads", "live_uns_payloads", "live_ddata_metrics")
            },
        }


def run_j20_verification(
    *,
    ot_tags_path: Path = DEFAULT_OT_TAGS_PATH,
    units_path: Path = DEFAULT_ICE_UNITS_PATH,
    capture_path: Path | None = None,
    run_live_ice: bool = False,
) -> dict[str, Any]:
    """Run J20 crosswalk, conversion, session, persistence, and optional live ICE checks."""
    crosswalk = build_refinery_a_crosswalk(ot_tags_path=ot_tags_path, units_path=units_path)
    if len(crosswalk) != 22:
        raise RuntimeError(f"Expected 22 crosswalk tags, got {len(crosswalk)}")

    cadence_counts = {
        "1s": sum(1 for r in crosswalk if r["sample_seconds"] == 1),
        "60s": sum(1 for r in crosswalk if r["sample_seconds"] == 60),
    }

    # Build in-range nominal observations for all 22 tags, replay through SparkplugOTPublisher,
    # record the 22-row conversion ledger, and verify all 7 unit families.
    import yaml
    from ot.sparkplug_ice_pipeline import SparkplugOTPublisher

    ot_doc = yaml.safe_load(ot_tags_path.read_text(encoding="utf-8"))
    observations: list[dict[str, Any]] = []
    converted_by_tag: dict[str, dict[str, Any]] = {}
    conversion_ledger: list[dict[str, Any]] = []
    unit_family_checks: dict[str, bool] = {}
    adapter_replayed_count = 0
    raw_hex_rejected_count = 0
    adapter_raw_hex_rejected = False
    adapter_raw_hex_error: str | None = None
    base_ts_ms = 1764460800000
    all_within_eu_range = True

    with tempfile.TemporaryDirectory(prefix="ppc_j20_store_") as td:
        store_path = Path(td) / "latest_samples.json"
        writer = LatestSampleStore(store_path)
        adapter_pub = SparkplugOTPublisher(ot_doc, buffer_path=Path(td) / "ppc_adapter_buffer.json")
        adapter_pub.connect_and_birth("2026-12-19T00:00:00Z")

        for idx, row in enumerate(crosswalk):
            raw_val = _nominal_in_range_value(row)
            lo, hi = float(row["eu_range"][0]), float(row["eu_range"][1])
            if not (lo <= raw_val <= hi):
                all_within_eu_range = False
            conv_val = convert_tag_value(raw_val, float(row["factor"]))
            unit_key = f"{row['source_unit']}->{row['canonical_unit']}"
            expected_factor = _INDEPENDENT_UNIT_FACTORS.get(unit_key)
            expected_close = expected_factor is not None and math.isclose(
                conv_val, raw_val * expected_factor, rel_tol=1e-12, abs_tol=1e-12
            )
            unit_family_checks[unit_key] = unit_family_checks.get(unit_key, True) and expected_close

            # Replay through the existing PPC adapter (ot/sparkplug_ice_pipeline.py)
            ev = adapter_pub.ingest_sample(
                row["source_id"],
                raw_val,
                "Good",
                "2026-12-19T00:00:00Z",
                "2026-12-19T00:00:00Z",
                "2026-12-19T00:00:01Z",
            )
            replayed_ok = (
                ev is not None
                and ev.message_type == "DDATA"
                and ev.tag_name == row["source_id"]
                and ev.quality == "Good"
                and ev.value is not None
                and math.isclose(ev.value, raw_val, rel_tol=1e-12, abs_tol=1e-12)
                and ev.unit == row["native_unit"]
                and ev.equipment_id == row["equipment_id"]
            )
            if replayed_ok:
                adapter_replayed_count += 1

            observations.append(
                {
                    "site_id": "refinery_a",
                    "plc_tag": row["source_id"],
                    "raw_value": raw_val,
                    "raw_status": "0x00000000",
                    "timestamp_utc_ms": base_ts_ms + idx * 1000,
                    "is_historical": False,
                }
            )
            converted_by_tag[row["source_id"]] = {
                "raw_value": raw_val,
                "canonical_value": conv_val,
                "canonical_unit": row["canonical_unit"],
                "within_eu_range": lo <= raw_val <= hi,
            }
            raw_hex_preserved_row = False
            try:
                ev_raw = adapter_pub.ingest_sample(
                    row["source_id"],
                    raw_val,
                    "0x80010000",
                    "2026-12-19T00:00:02Z",
                    "2026-12-19T00:00:02Z",
                    "2026-12-19T00:00:03Z",
                )
                raw_hex_preserved_row = ev_raw is not None and ev_raw.quality == "0x80010000"
            except ValueError as exc:
                raw_hex_rejected_count += 1
                if adapter_raw_hex_error is None:
                    adapter_raw_hex_error = str(exc)
            conversion_ledger.append(
                {
                    "source_id": row["source_id"],
                    "destination_alias": row["destination_alias"],
                    "datatype": row["datatype"],
                    "source_unit": row["source_unit"],
                    "canonical_unit": row["canonical_unit"],
                    "factor": row["factor"],
                    "sample_seconds": row["sample_seconds"],
                    "quality_encoding": dict(row["quality_map"]),
                    "eu_range": list(row["eu_range"]),
                    "raw_value": raw_val,
                    "canonical_value": conv_val,
                    "within_eu_range": lo <= raw_val <= hi,
                    "adapter_replayed": replayed_ok,
                    "adapter_raw_hex_preserved": raw_hex_preserved_row,
                }
            )
            writer.record(
                tag_id=row["source_id"],
                value=conv_val,
                unit=row["canonical_unit"],
                raw_status="0x00000000",
                recorded_at_utc="2026-12-19T00:00:00Z",
                published_at_utc="2026-12-19T00:00:01Z",
                seq=idx % 256,
                bd_seq=0,
                is_historical=False,
            )

        adapter_raw_hex_rejected = (
            raw_hex_rejected_count == len(crosswalk)
            and all(not item["adapter_raw_hex_preserved"] for item in conversion_ledger)
            and adapter_raw_hex_error is not None
        )

        # Historical sample must never overwrite live persisted state.
        hcu_id = "REFA.HCU.PI_4103.PV"
        before_hist = writer.get(hcu_id)
        hist_accepted = writer.record(
            tag_id=hcu_id,
            value=9999.0,
            unit="KPA",
            raw_status="0x80000000",
            recorded_at_utc="2026-12-18T00:00:00Z",
            published_at_utc="2026-12-19T00:00:02Z",
            seq=23,
            bd_seq=0,
            is_historical=True,
        )
        reloaded = LatestSampleStore(store_path)
        after_reload = reloaded.get(hcu_id)
        persistence_ok = (
            (not hist_accepted)
            and len(reloaded.all_samples()) == 22
            and before_hist == after_reload
        )

    # Session lifecycle, seq wrap (254 -> 255 -> 0 -> 1), bd_seq 0 -> 1 reconnect, and history rule.
    session_frames = _build_session_lifecycle_frames(crosswalk)
    session_result = verify_sparkplug_session_frames(session_frames)
    bd_seq_wrap_ok = next_bd_seq(0) == 1 and next_bd_seq(255) == 0
    seq_wrap_ok = (
        next_sparkplug_seq(254) == 255
        and next_sparkplug_seq(255) == 0
        and next_sparkplug_seq(0) == 1
    )

    # Genuine Good -> Bad -> Good transition and distinct Bad subcode comparison.
    gbg_ref = [
        (0.0, 14000.0, "0x00000000"),
        (60.0, 14000.0, "0x80000000"),
        (120.0, 14000.0, "0x00000000"),
    ]
    gbg_missing_bad = [
        (0.0, 14000.0, "0x00000000"),
        (60.0, 14000.0, "0x00000000"),
        (120.0, 14000.0, "0x00000000"),
    ]
    gbg_cmp = compare_raw_and_severity(gbg_ref, gbg_missing_bad)

    subcode_ref = [
        (0.0, 14000.0, "0x00000000"),
        (60.0, 14000.0, "0x80000000"),
        (120.0, 14000.0, "0x00000000"),
    ]
    subcode_obs = [
        (0.0, 14000.0, "0x00000000"),
        (60.0, 14000.0, "0x80010000"),
        (120.0, 14000.0, "0x00000000"),
    ]
    subcode_cmp = compare_raw_and_severity(subcode_ref, subcode_obs)

    # Observable leak check on JSON handoff payload before any optional sibling exchange.
    handoff_bytes = json.dumps(
        {"crosswalk": crosswalk, "observations": observations},
        sort_keys=True,
    ).encode("utf-8")
    leak_check = _scan_payload_for_leaks(handoff_bytes, artifact_name="observable/j20/handoff.json")

    if run_live_ice:
        live_ice = _run_optional_live_ice_probe(
            crosswalk=crosswalk,
            converted_by_tag=converted_by_tag,
            observations=observations,
            ot_tags_path=ot_tags_path,
            units_path=units_path,
        )
    else:
        live_ice = {
            "status": "UNTESTED_NOT_REQUESTED",
            "reason": "live_ice_not_requested",
            "ice_commit": ICE_RUNTIME_COMMIT,
        }

    local_checks_passed = (
        len(crosswalk) == 22
        and len(conversion_ledger) == 22
        and adapter_replayed_count == 22
        and adapter_raw_hex_rejected
        and cadence_counts == {"1s": 3, "60s": 19}
        and len(unit_family_checks) == 7
        and all(unit_family_checks.values())
        and all_within_eu_range
        and persistence_ok
        and session_result["passed"]
        and session_result["seq_wraps_observed"] == 1
        and session_result["historical_count"] == 1
        and session_result["live_uns_state"].get("pearland-petroleum/refinery_a/area-hcu/hcu-4b/reactor/4B/h2-partial-pressure") == 14002.0
        and bd_seq_wrap_ok
        and seq_wrap_ok
        and gbg_cmp["raw_quality_mismatch_count"] == 1
        and gbg_cmp["severity_quality_mismatch_count"] == 1
        and subcode_cmp["raw_quality_mismatch_count"] == 1
        and subcode_cmp["severity_quality_mismatch_count"] == 0
        and subcode_cmp["raw_subcode_loss_detected"]
        and leak_check["finding_count"] == 0
    )
    live_ice_verified = live_ice["status"] == "PASSED"
    if not local_checks_passed or live_ice["status"] == "FAILED":
        smoke_status = "FAILED"
    elif live_ice_verified:
        smoke_status = "PASSED"
    else:
        smoke_status = "LOCAL_CHECKS_ONLY_LIVE_ICE_UNTESTED"

    # Strictly separate site wire capture status; never claim Protobuf wire compatibility from JSON smoke.
    if capture_path is not None and Path(capture_path).is_file():
        site_wire_capture = {
            "status": "CAPTURE_PRESENT_DECODER_NOT_RUN",
            "capture_path": str(capture_path),
            "wire_compatibility_claimed": False,
            "note": "Capture file exists but no Sparkplug B Protobuf decoder run was executed in J20.",
        }
    else:
        site_wire_capture = {
            "status": "UNTESTED_CAPTURE_UNAVAILABLE",
            "capture_path": str(capture_path) if capture_path is not None else None,
            "wire_compatibility_claimed": False,
            "note": (
                "No authorized site Sparkplug B Protobuf capture supplied; "
                "JSON transport smoke checks do not establish wire compatibility."
            ),
        }

    return {
        "schema_version": "1.0.0",
        "issue": "#140",
        "json_transport_smoke": {
            "status": smoke_status,
            "local_checks_passed": local_checks_passed,
            "live_ice_verified": live_ice_verified,
            "tag_count": len(crosswalk),
            "conversion_ledger": conversion_ledger,
            "ppc_adapter_replay": {
                "adapter": "ot/sparkplug_ice_pipeline.py:SparkplugOTPublisher",
                "replayed_count": adapter_replayed_count,
                "raw_hex_rejected": adapter_raw_hex_rejected,
                "raw_hex_error": adapter_raw_hex_error,
            },
            "cadence_counts": cadence_counts,
            "all_values_within_eu_range": all_within_eu_range,
            "unit_family_checks": unit_family_checks,
            "tk101_raw_value": converted_by_tag["REFA.TK101.LI_101.PV"]["raw_value"],
            "persistence_reload_ok": persistence_ok,
            "seq_wrap_ok": seq_wrap_ok,
            "bd_seq_wrap_ok": bd_seq_wrap_ok,
            "session_verification": session_result,
            "good_bad_good_transition_check": {
                "raw_quality_mismatch_count": gbg_cmp["raw_quality_mismatch_count"],
                "severity_quality_mismatch_count": gbg_cmp["severity_quality_mismatch_count"],
            },
            "bad_subcode_distinction_check": {
                "raw_quality_mismatch_count": subcode_cmp["raw_quality_mismatch_count"],
                "severity_quality_mismatch_count": subcode_cmp["severity_quality_mismatch_count"],
                "raw_subcode_loss_detected": subcode_cmp["raw_subcode_loss_detected"],
            },
            "leak_check": leak_check,
            "live_ice_probe": live_ice,
            "alias_strategy_note": ICE_DYNAMIC_ALIAS_NOTE,
            "ppc_v1_seq_discrepancy_note": PPC_V1_SEQ_WRAP_NOTE,
        },
        "site_wire_capture": site_wire_capture,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="J20 Refinery A 22-tag ICE exchange verification")
    parser.add_argument("--capture", type=Path, default=None, help="Optional authorized Sparkplug B capture path")
    parser.add_argument("--live-ice", action="store_true", help="Run optional read-only ICE 5dbb953 + Mosquitto probe")
    parser.add_argument("--output", type=Path, default=None, help="Optional JSON output path")
    args = parser.parse_args(argv)

    result = run_j20_verification(capture_path=args.capture, run_live_ice=args.live_ice)
    rendered = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
    return 0 if result["json_transport_smoke"]["status"] == "PASSED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
