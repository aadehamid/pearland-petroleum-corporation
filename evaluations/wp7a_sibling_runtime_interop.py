#!/usr/bin/env python3
"""WP-7A Live Cross-Repository Runtime Interoperability Harness (ICE, ECE, EDI; EPM untouched).

Executes the real upstream runtimes of ICE, ECE, and EDI against PPC Refinery A
observable projections without modifying any sibling repository or touching EPM
(`enterprise-performance-model`, pending `ds-business-process/1.0`):
  - ICE (`5dbb953`, tag `ice-contracts-v1.2.0`): `HarmonizationPipeline`,
    `SparkplugUnsPublisher`, and `PahoMqttTransport` over a live loopback Mosquitto
    broker across all 22 frozen Refinery A OT tags (`refinery_a_ot_tags.yaml`).
  - ECE (`097d87a`, PR #16 on `main`): `scripts/run_bundle_eval.py` cutoff-scoped
    observable bundle verification, DecisionDossier assembly, and blind anti-leak
    rubric across 5 cutoffs generated via `world_export_bundle_v2.py` from PPC's
    Scenario B (`PPC-SCENARIO-001` section 3, `2026-06-15`) and Scenario C
    (`wp7b_scenario_c_evidence.json` + `harvey_2017_noaa_eia_vintage.json`,
    `2017-08-24` / `2017-08-26` / `2017-08-31`) records using registered EPM KPIs.
  - EDI (`82194bb`, PR #62 on `main`): `scripts/controlled_publication.py` M2
    controlled publication ledger (`ingest_canonical_world`, role separation,
    proposal promotion, bitemporal queries, and audited rollback) on PPC `CFG-0`.

Every sibling commit is extracted read-only via `git --no-optional-locks archive`
into a temporary directory, and the exact observable bytes handed to each sibling
are scanned (raw bytes plus recursively decoded JSON strings and keys) against v2
leak markers before leaving PPC (`leaks == 0`).
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
from typing import Any, Iterator, Mapping, Sequence

import yaml

from evaluations.v2_boundary_audit import (
    scan_observable_bytes_v2,
    v2_forbidden_observable_markers,
)
from evaluations.world_export_bundle_v2 import (
    export_cutoff_scoped_observable_bundle,
    generate_salted_hidden_eval_context,
    verify_cutoff_scoped_delivery,
)
from evaluations.wp7a_upstream_v1_contracts import (
    OT_TAGS_PATH,
    _project_refinery_a_mapping_table,
)
from evaluations.wp8b_and_r5_qualification import (
    CFG0_PATH,
    project_cfg0_to_edi_canonical_world,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
ADAPTERS_DIR = REPO_ROOT / "semantic" / "adapters"
GOLDEN_DIR = REPO_ROOT / "fixtures" / "golden"
DEFAULT_OUTPUT_PATH = GOLDEN_DIR / "wp7a_sibling_runtime_interop_evidence.json"
R6_EVIDENCE_PATH = GOLDEN_DIR / "r6_provisional_qualification_evidence.json"
SCENARIO_C_EVIDENCE_PATH = GOLDEN_DIR / "wp7b_scenario_c_evidence.json"
HARVEY_VINTAGE_PATH = GOLDEN_DIR / "harvey_2017_noaa_eia_vintage.json"

SUBPROCESS_TIMEOUT_SECONDS = 60

ICE_RUNTIME_COMMIT = "5dbb953319dbbe4b59a19e2e947effc1d1364479"
ECE_RUNTIME_COMMIT = "097d87a9cc44f865f1ce4c9e9cec628030b98fd9"
EDI_RUNTIME_COMMIT = "82194bba81984fbbf908a4ba796bb198e2409ba4"

EXPECTED_ICE_NEGATIVES: frozenset[str] = frozenset(
    {
        "unknown_plc_tag_rejected",
        "cross_dimension_unit_mismatch_rejected",
        "non_finite_raw_value_rejected",
    }
)
EXPECTED_ECE_NEGATIVES: frozenset[str] = frozenset(
    {
        "post_cutoff_evidence_rejected",
        "escaped_hidden_canary_rejected",
        "tampered_manifest_sha256_rejected",
    }
)
EXPECTED_EDI_NEGATIVES: frozenset[str] = frozenset(
    {
        "unauthorized_role_activation_rejected",
        "stale_base_publication_rejected",
        "scn005_duplicate_tag_rejected",
        "conflicting_event_replay_rejected",
    }
)
EXPECTED_EDI_BITEMPORAL_CHECKS: frozenset[str] = frozenset(
    {
        "effective_before_rev2_returns_cfg0",
        "effective_after_rev2_returns_rev2",
        "active_before_rev2_pub_returns_cfg0",
    }
)
EXPECTED_ECE_CUTOFF_SLUGS: frozenset[str] = frozenset(
    {
        "scn_b_1000_decision",
        "scn_b_1315_restated",
        "scn_c_pre_advisory",
        "scn_c_landfall_48h",
        "scn_c_post_landfall",
    }
)

SIBLING_SPECS: dict[str, dict[str, str]] = {
    "ice": {
        "short_name": "ICE",
        "repo_dir_name": "industrial-context-engineering",
        "repo_slug": "aadehamid/industrial-context-engineering",
        "env_var": "PPC_ICE_REPO_DIR",
        "runtime_commit": ICE_RUNTIME_COMMIT,
        "adapter_pin_release": "ice-contracts-v1.2.0",
    },
    "ece": {
        "short_name": "ECE",
        "repo_dir_name": "enterprise-context-engineering",
        "repo_slug": "aadehamid/enterprise-context-engineering",
        "env_var": "PPC_ECE_REPO_DIR",
        "runtime_commit": ECE_RUNTIME_COMMIT,
        "adapter_pin_release": "ece-contracts-v1.0.0",
    },
    "edi": {
        "short_name": "EDI",
        "repo_dir_name": "engineering-drawing-intelligence",
        "repo_slug": "aadehamid/engineering-drawing-intelligence",
        "env_var": "PPC_EDI_REPO_DIR",
        "runtime_commit": EDI_RUNTIME_COMMIT,
        "adapter_pin_release": "structured-dexpi-v1.0.0",
    },
}


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def canonical_json_sha256(payload: Mapping[str, Any], *, exclude_key: str | None = None) -> str:
    body = {k: v for k, v in payload.items() if k != exclude_key}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def find_mosquitto_binary() -> str | None:
    found = shutil.which("mosquitto")
    if found:
        return found
    for candidate in ("/opt/homebrew/sbin/mosquitto", "/usr/sbin/mosquitto"):
        if Path(candidate).is_file():
            return candidate
    return None


def _mosquitto_version(mosquitto_bin: str) -> str:
    proc = subprocess.run(
        [mosquitto_bin, "-h"],
        capture_output=True,
        text=True,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
        check=False,
    )
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    for line in combined.splitlines():
        if "mosquitto version" in line.lower():
            return line.strip()
    return "mosquitto (version line unavailable)"


def _commit_exists(repo_dir: Path, commit: str) -> bool:
    if not (repo_dir / ".git").exists():
        return False
    proc = subprocess.run(
        ["git", "--no-optional-locks", "rev-parse", "--verify", f"{commit}^{{commit}}"],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
        check=False,
    )
    return proc.returncode == 0 and proc.stdout.strip().lower() == commit.lower()


def _candidate_projects_roots(projects_root: Path | None = None) -> list[Path]:
    if projects_root is not None:
        return [projects_root]
    roots: list[Path] = [REPO_ROOT.parent]
    proc = subprocess.run(
        ["git", "--no-optional-locks", "rev-parse", "--git-common-dir"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
        check=False,
    )
    if proc.returncode == 0:
        common_raw = proc.stdout.strip()
        if common_raw:
            common_dir = Path(common_raw)
            if not common_dir.is_absolute():
                common_dir = (REPO_ROOT / common_dir).resolve()
            main_parent = common_dir.parent.parent
            if main_parent not in roots:
                roots.append(main_parent)
    return roots


def discover_sibling_repos(
    projects_root: Path | None = None,
) -> tuple[dict[str, Path], dict[str, str]]:
    """Locate local ICE, ECE, and EDI repositories containing their pinned runtime commits."""
    candidate_roots = _candidate_projects_roots(projects_root)
    found: dict[str, Path] = {}
    unavailable: dict[str, str] = {}
    for key, spec in SIBLING_SPECS.items():
        override = os.environ.get(spec["env_var"])
        if override:
            candidates = [Path(override).expanduser()]
        else:
            candidates = [root / spec["repo_dir_name"] for root in candidate_roots]

        existing_dirs = [c for c in candidates if c.is_dir()]
        if not existing_dirs:
            unavailable[key] = f"directory_not_found:{spec['repo_dir_name']}"
            continue
        matched = next((c for c in existing_dirs if _commit_exists(c, spec["runtime_commit"])), None)
        if matched is None:
            unavailable[key] = f"missing_pinned_commit:{spec['runtime_commit'][:12]}"
            continue
        found[key] = matched
    return found, unavailable


def extract_pinned_commit(repo_dir: Path, commit: str, dest_dir: Path) -> Path:
    """Read-only extraction of `commit` into `dest_dir` via `git archive` (never mutates `repo_dir`)."""
    if not _commit_exists(repo_dir, commit):
        raise FileNotFoundError(f"Pinned commit {commit} not found in {repo_dir}")
    dest_dir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["git", "--no-optional-locks", "archive", "--format=tar", commit],
        cwd=repo_dir,
        capture_output=True,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"git archive failed for {repo_dir.name}@{commit[:12]}: {proc.stderr.decode('utf-8', 'replace')}"
        )
    with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:") as archive:
        archive.extractall(dest_dir, filter="data")
    return dest_dir


def _iter_json_strings_and_keys(obj: Any, *, depth: int = 0) -> Iterator[str]:
    if isinstance(obj, str):
        yield obj
        stripped = obj.strip()
        if depth < 4 and len(stripped) >= 2 and stripped[0] in ("{", "[", '"'):
            try:
                nested = json.loads(stripped)
            except json.JSONDecodeError:
                nested = None
            if nested is not None and nested is not obj:
                yield from _iter_json_strings_and_keys(nested, depth=depth + 1)
    elif isinstance(obj, Mapping):
        for k, v in obj.items():
            if isinstance(k, str):
                yield k
            yield from _iter_json_strings_and_keys(v, depth=depth)
    elif isinstance(obj, list):
        for item in obj:
            yield from _iter_json_strings_and_keys(item, depth=depth)


def _scan_decoded_json_markers(raw: bytes, markers: Sequence[str], *, artifact_name: str = "<json>") -> list[str]:
    """Decode JSON fail-closed and scan all string values and keys case-insensitively."""
    try:
        decoded = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Malformed JSON artifact {artifact_name!r} cannot pass leak scan: {exc}") from exc
    lowered_markers = [(m, m.lower()) for m in markers if isinstance(m, str) and m.strip()]
    hits: list[str] = []
    seen: set[str] = set()
    for text in _iter_json_strings_and_keys(decoded):
        text_low = text.lower()
        for orig, m_low in lowered_markers:
            if orig not in seen and m_low in text_low:
                seen.add(orig)
                hits.append(orig)
    return hits


def _assert_zero_observable_leaks(
    payloads: Mapping[str, bytes],
    *,
    stage_label: str,
    extra_markers: Sequence[str] = (),
) -> dict[str, Any]:
    markers = tuple(dict.fromkeys((*v2_forbidden_observable_markers(), *extra_markers)))
    findings: list[dict[str, Any]] = []
    for name, raw in sorted(payloads.items()):
        hits = list(scan_observable_bytes_v2(raw, markers=markers))
        if Path(name).suffix.lower() == ".json":
            try:
                decoded_hits = _scan_decoded_json_markers(raw, markers, artifact_name=name)
            except ValueError as exc:
                raise RuntimeError(f"Observable leak scan failed before {stage_label}: {exc}") from exc
            for dec_hit in decoded_hits:
                if dec_hit not in hits:
                    hits.append(dec_hit)
        if hits:
            findings.append({"artifact": name, "markers": hits})
    if findings:
        raise RuntimeError(f"Observable leak scan failed before {stage_label}: {findings}")
    return {
        "stage": stage_label,
        "scanned_artifacts": len(payloads),
        "finding_count": 0,
    }


def _nominal_raw_value_for_tag(tag: Mapping[str, Any]) -> float:
    tag_id = str(tag["tag_id"])
    overrides: dict[str, float] = {
        "REFA.HCU.PI_4103.PV": 140.0,
        "REFA.HCU.FI_4101.PV": 1666.666667,
        "REFA.DHT.FI_5101.PV": 40.0,
        "REFA.TK101.LI_101.PV": 120000.0,
    }
    if tag_id in overrides:
        return overrides[tag_id]
    eu_range = tag.get("eu_range") or [0.0, 100.0]
    lo = float(eu_range[0])
    hi = float(eu_range[1])
    return round(lo + 0.5 * (hi - lo), 4)


def run_ice_runtime_interop(
    *,
    ice_repo_dir: Path,
    ot_tags_path: Path = OT_TAGS_PATH,
    require_mosquitto: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Execute ICE `HarmonizationPipeline`, `SparkplugUnsPublisher`, and live Mosquitto broker."""
    mosquitto_bin = find_mosquitto_binary()
    if require_mosquitto and mosquitto_bin is None:
        raise RuntimeError("mosquitto binary not found; install mosquitto to run live ICE MQTT verification")

    ot_tags_doc = yaml.safe_load(ot_tags_path.read_text(encoding="utf-8"))
    mapping_table, coverage = _project_refinery_a_mapping_table(ot_tags_doc)
    if coverage["directly_mapped_tags"] != 22 or coverage["unmapped_tag_count"] != 0:
        raise RuntimeError(f"Expected 22/22 Refinery A OT tags mapped, got {coverage}")

    observations: list[dict[str, Any]] = []
    base_ts_ms = 1764460800000
    for idx, tag in enumerate(ot_tags_doc["tags"]):
        observations.append(
            {
                "site_id": "refinery_a",
                "plc_tag": str(tag["tag_id"]),
                "raw_value": _nominal_raw_value_for_tag(tag),
                "raw_status": "0x00000000",
                "timestamp_utc_ms": base_ts_ms + idx * 1000,
                "is_historical": False,
            }
        )

    # Scan the exact bytes written to ice_input.json before invoking the ICE subprocess.
    ice_input_bytes = json.dumps(
        {"mapping_table": mapping_table, "observations": observations},
        sort_keys=True,
    ).encode("utf-8")
    leak_check = _assert_zero_observable_leaks(
        {"observable/runtime_interop/ice_input.json": ice_input_bytes},
        stage_label="ICE",
    )

    runner_script = r'''
import json
import math
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion

from scada_harmonizer.datagen.plc_mapping import MappingTable, UneceUnitCode, load_units_yaml
from scada_harmonizer.datagen.records import Quality
from scada_harmonizer.datagen.sparkplug.contracts import (
    SparkplugEdgeSessionContract,
    SparkplugHostStateContract,
)
from scada_harmonizer.runtime import (
    HarmonizationPipeline,
    MqttBrokerConfig,
    PahoMqttTransport,
    RawSiteObservation,
    RecordingMqttTransport,
    SparkplugUnsPublisher,
    stream_observations_to_broker,
)

payload_path = Path(sys.argv[1])
units_yaml = Path(sys.argv[2])
mosquitto_bin = sys.argv[3] if len(sys.argv) > 3 and sys.argv[3] else None
tmp_root = Path(sys.argv[4])

bundle = json.loads(payload_path.read_text(encoding="utf-8"))
mapping_table = MappingTable.model_validate(bundle["mapping_table"])
units_table = load_units_yaml(units_yaml)
pipeline = HarmonizationPipeline(mapping_table, units_table)

raw_obs = [RawSiteObservation.model_validate(item) for item in bundle["observations"]]
conformed = [pipeline.conform(obs) for obs in raw_obs]
by_tag = {raw.plc_tag: conf for raw, conf in zip(raw_obs, conformed)}

# Verify representative conversions across all 7 native units including J62 (bbl/h->MQH) and L71 (t/day->KGS).
conversion_checks = {
    "hcu_pressure_bar_to_kpa": math.isclose(by_tag["REFA.HCU.PI_4103.PV"].value, 14000.0, rel_tol=1e-9)
    and by_tag["REFA.HCU.PI_4103.PV"].unit == UneceUnitCode.KPA,
    "hcu_feed_j62_bblh_to_mqh": math.isclose(
        by_tag["REFA.HCU.FI_4101.PV"].value, 1666.666667 * 0.158987294928, rel_tol=1e-6
    )
    and by_tag["REFA.HCU.FI_4101.PV"].unit == UneceUnitCode.MQH,
    "dht_h2_l71_tday_to_kgs": math.isclose(
        by_tag["REFA.DHT.FI_5101.PV"].value, 40.0 * (1000.0 / 86400.0), rel_tol=1e-6
    )
    and by_tag["REFA.DHT.FI_5101.PV"].unit == UneceUnitCode.KGS,
    "tk101_level_bll_to_mtq": math.isclose(
        by_tag["REFA.TK101.LI_101.PV"].value, 120000.0 * 0.158987294928, rel_tol=1e-6
    )
    and by_tag["REFA.TK101.LI_101.PV"].unit == UneceUnitCode.MTQ,
}

# Verify explicit BAD and unmapped OPC UA quality status transitions fail closed to Quality.BAD.
explicit_bad = pipeline.conform(
    RawSiteObservation(
        site_id="refinery_a",
        plc_tag="REFA.HCU.PI_4103.PV",
        raw_value=140.0,
        raw_status="0x80000000",
        timestamp_utc_ms=1764460900000,
    )
)
unmapped_bad = pipeline.conform(
    RawSiteObservation(
        site_id="refinery_a",
        plc_tag="REFA.HCU.PI_4103.PV",
        raw_value=140.0,
        raw_status="0xDEADBEEF",
        timestamp_utc_ms=1764460901000,
    )
)
quality_checks = {
    "explicit_bad_status_mapped": explicit_bad.quality == Quality.BAD,
    "unmapped_status_fail_closed_bad": (
        unmapped_bad.quality == Quality.BAD and unmapped_bad.quality_reason == "unmapped_status:0xDEADBEEF"
    ),
}

# Negative mutations: unknown tag, cross-dimension unit mismatch, and non-finite NaN value.
neg_unknown_tag = False
try:
    pipeline.conform(
        RawSiteObservation(
            site_id="refinery_a",
            plc_tag="REFA.UNKNOWN.XX_9999.PV",
            raw_value=1.0,
            raw_status="0x00000000",
            timestamp_utc_ms=1764460902000,
        )
    )
except KeyError as exc:
    neg_unknown_tag = "no mapping binding" in str(exc)

neg_cross_dimension = False
try:
    kpa_metric = next(m for m in mapping_table.metrics if m.unit == UneceUnitCode.KPA)
    bad_site = kpa_metric.sites[0].model_copy(update={"source_unit": UneceUnitCode.CEL})
    bad_metric = kpa_metric.model_copy(update={"sites": [bad_site]})
    bad_table = mapping_table.model_copy(update={"metrics": [bad_metric]})
    HarmonizationPipeline(bad_table, units_table)
except ValueError as exc:
    neg_cross_dimension = "dimension mismatch" in str(exc)

neg_non_finite = False
try:
    pipeline.conform(
        RawSiteObservation(
            site_id="refinery_a",
            plc_tag="REFA.HCU.PI_4103.PV",
            raw_value=float("nan"),
            raw_status="0x00000000",
            timestamp_utc_ms=1764460903000,
        )
    )
except ValueError as exc:
    neg_non_finite = "finite" in str(exc)

# 1. Deterministic RecordingMqttTransport lifecycle across all 22 tags + store-and-forward + NCMD rebirth.
rec = RecordingMqttTransport()
rec_pub = SparkplugUnsPublisher(
    enterprise="pearland-petroleum",
    site="refinery_a",
    edge_node_id="refa-edge-01",
    host_id="ppc-primary-host",
    transport=rec,
)
rec_pub.publish_host_state(online=True, timestamp_utc_ms=1764460790000)
rec_summary = stream_observations_to_broker(
    pipeline=pipeline,
    publisher=rec_pub,
    observations=raw_obs,
)

# Host offline -> buffer 1 reading -> host online -> flush as is_historical=True without overwriting UNS.
rec_pub.publish_host_state(online=False, timestamp_utc_ms=1764460950000)
buffered_obs = pipeline.conform(
    RawSiteObservation(
        site_id="refinery_a",
        plc_tag="REFA.HCU.PI_4103.PV",
        raw_value=95.0,
        raw_status="0x00000000",
        timestamp_utc_ms=1764460960000,
    )
)
buffered_ok = (rec_pub.publish_observation(buffered_obs) is False) and (rec_pub.buffered_count == 1)
flushed_count = rec_pub.on_host_state(
    SparkplugHostStateContract(host_id="ppc-primary-host", online=True, timestamp=1764460970000)
)
retained_after_flush = rec.retained_state()
uns_preserved_on_flush = math.isclose(
    json.loads(retained_after_flush[by_tag["REFA.HCU.PI_4103.PV"].uns_topic])["value"],
    14000.0,
    rel_tol=1e-9,
)
rebirth_frames = rec_pub.handle_rebirth_command(timestamp_utc_ms=1764460980000)
rebirth_bd_seq_constant = all(frame.bd_seq == 0 for frame in rebirth_frames) and rebirth_frames[0].seq == 0
ndeath_frame = rec_pub.death()
ndeath_ok = (ndeath_frame.bd_seq == 0) and (ndeath_frame.seq is None)

sp_frames = [m for m in rec.messages if m.topic.startswith("spBv1.0/pearland-petroleum:refinery_a/")]
sp_all_valid_non_retained = all(
    (not m.retain) and SparkplugEdgeSessionContract.model_validate_json(m.payload) is not None
    for m in sp_frames
)
uns_topics_retained = sorted(t for t in retained_after_flush if t.startswith("pearland-petroleum/refinery_a/"))

# 2. Live ephemeral loopback Mosquitto broker roundtrip: session 1 broker-fired LWT NDEATH (bdSeq=0),
#    session 2 reconnect NBIRTH + explicit NDEATH (bdSeq=1), and late-joining retained-topic audit.
mosquitto_result = {"executed": False}
if mosquitto_bin:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])

    conf = tmp_root / "mosquitto.conf"
    conf.write_text(
        f"listener {port} 127.0.0.1\nallow_anonymous true\npersistence false\n",
        encoding="utf-8",
    )
    proc = subprocess.Popen(
        [mosquitto_bin, "-c", str(conf)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    started_clients = []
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

        live_received = []
        live_lock = threading.Lock()
        sub_ack = threading.Event()
        sub = mqtt.Client(
            callback_api_version=CallbackAPIVersion.VERSION2,
            client_id="ppc-ice-interop-sub",
            protocol=mqtt.MQTTv311,
        )
        sub.on_connect = lambda client, *_a: client.subscribe("#", qos=1)
        sub.on_subscribe = lambda *_a: sub_ack.set()

        def _on_sub_msg(_c, _u, msg):
            with live_lock:
                live_received.append((msg.topic, bytes(msg.payload), bool(msg.retain)))

        sub.on_message = _on_sub_msg
        sub.connect("127.0.0.1", port, keepalive=30)
        sub.loop_start()
        started_clients.append(sub)
        if not sub_ack.wait(timeout=5.0):
            raise TimeoutError("Observer subscriber did not receive SUBACK")

        host_conn = threading.Event()
        host_client = mqtt.Client(
            callback_api_version=CallbackAPIVersion.VERSION2,
            client_id="ppc-ice-interop-host",
            protocol=mqtt.MQTTv311,
        )
        host_client.on_connect = lambda *_a: host_conn.set()
        host_client.connect("127.0.0.1", port, keepalive=30)
        host_client.loop_start()
        started_clients.append(host_client)
        if not host_conn.wait(timeout=5.0):
            raise TimeoutError("Host client did not connect to Mosquitto")

        host_state_on = SparkplugHostStateContract(
            host_id="ppc-primary-host", online=True, timestamp=1764460790000
        )
        info_on = host_client.publish(
            host_state_on.topic,
            json.dumps(host_state_on.json_payload, sort_keys=True).encode("utf-8"),
            qos=1,
            retain=True,
        )
        info_on.wait_for_publish(timeout=5.0)

        holder = {}
        cfg = MqttBrokerConfig(host="127.0.0.1", port=port, client_id="ppc-ice-interop-edge")
        transport = PahoMqttTransport(
            cfg,
            lwt_frame_provider=lambda: holder["pub"].lwt_ndeath_frame(),
            on_unexpected_disconnect=lambda _rc: holder["pub"].mark_session_lost(),
        )
        live_pub = SparkplugUnsPublisher(
            enterprise="pearland-petroleum",
            site="refinery_a",
            edge_node_id="refa-edge-live",
            host_id="ppc-primary-host",
            transport=transport,
        )
        holder["pub"] = live_pub
        live_pub.on_host_state(host_state_on)

        # Session 1: publish all 22 tags, then simulate abrupt crash so Mosquitto fires LWT NDEATH (bdSeq=0).
        try:
            with transport:
                live_summary = stream_observations_to_broker(
                    pipeline=pipeline,
                    publisher=live_pub,
                    observations=raw_obs,
                )
                raise RuntimeError("simulated_crash_for_lwt_ndeath")
        except RuntimeError as exc:
            if "simulated_crash_for_lwt_ndeath" not in str(exc):
                raise

        ndeath_topic = "spBv1.0/pearland-petroleum:refinery_a/NDEATH/refa-edge-live"
        nbirth_topic = "spBv1.0/pearland-petroleum:refinery_a/NBIRTH/refa-edge-live"
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            with live_lock:
                if any(t == ndeath_topic for t, _, _ in live_received):
                    break
            time.sleep(0.05)

        # Session 2 reconnect: fresh NBIRTH (bd_seq=1) followed by explicit clean NDEATH (bd_seq=1).
        with transport:
            live_pub.birth(timestamp_utc_ms=1764461000000)
            live_pub.death()

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            with live_lock:
                if sum(1 for t, _, _ in live_received if t == ndeath_topic) >= 2:
                    break
            time.sleep(0.05)

        with live_lock:
            all_frames = list(live_received)
        sub.disconnect()
        sub.loop_stop()

        all_nbirths = [
            SparkplugEdgeSessionContract.model_validate_json(p)
            for t, p, _ in all_frames
            if t == nbirth_topic
        ]
        all_ndeaths = [
            SparkplugEdgeSessionContract.model_validate_json(p)
            for t, p, _ in all_frames
            if t == ndeath_topic
        ]

        # Late-joining subscriber + barrier sentinel proves ONLY STATE + 22 UNS topics are retained.
        late_retained = {}
        late_ack = threading.Event()
        barrier_seen = threading.Event()
        late = mqtt.Client(
            callback_api_version=CallbackAPIVersion.VERSION2,
            client_id="ppc-ice-interop-late",
            protocol=mqtt.MQTTv311,
        )
        late.on_connect = lambda client, *_a: client.subscribe("#", qos=1)
        late.on_subscribe = lambda *_a: late_ack.set()

        def _on_late(_c, _u, msg):
            if msg.topic == "ppc/test/retained-barrier":
                barrier_seen.set()
                return
            if msg.retain:
                late_retained[msg.topic] = bytes(msg.payload)

        late.on_message = _on_late
        late.connect("127.0.0.1", port, keepalive=30)
        late.loop_start()
        started_clients.append(late)
        if not late_ack.wait(timeout=5.0):
            raise TimeoutError("Late subscriber did not receive SUBACK")
        b_info = host_client.publish("ppc/test/retained-barrier", b"done", qos=1, retain=False)
        b_info.wait_for_publish(timeout=5.0)
        if not barrier_seen.wait(timeout=5.0):
            raise TimeoutError("Late subscriber did not see retained barrier")
        late.disconnect()
        late.loop_stop()
        host_client.disconnect()
        host_client.loop_stop()

        late_uns = sorted(t for t in late_retained if t.startswith("pearland-petroleum/refinery_a/"))
        retained_sparkplug_operational = [
            t for t in late_retained if t.startswith("spBv1.0/pearland-petroleum:refinery_a/")
        ]
        mosquitto_result = {
            "executed": True,
            "published_count": live_summary.published_count,
            "unique_uns_topic_count": len(live_summary.unique_uns_topics),
            "nbirth_bd_seqs": [m.bd_seq for m in all_nbirths],
            "ndeath_bd_seqs": [m.bd_seq for m in all_ndeaths],
            "session_1_broker_lwt_ndeath_bd_seq": all_ndeaths[0].bd_seq if all_ndeaths else None,
            "session_2_explicit_ndeath_bd_seq": all_ndeaths[1].bd_seq if len(all_ndeaths) >= 2 else None,
            "late_retained_state_present": host_state_on.topic in late_retained,
            "late_retained_uns_count": len(late_uns),
            "retained_sparkplug_operational_count": len(retained_sparkplug_operational),
            "passed": (
                live_summary.published_count == 22
                and len(live_summary.unique_uns_topics) == 22
                and [m.bd_seq for m in all_nbirths] == [0, 1]
                and [m.bd_seq for m in all_ndeaths] == [0, 1]
                and host_state_on.topic in late_retained
                and len(late_uns) == 22
                and len(retained_sparkplug_operational) == 0
            ),
        }
    finally:
        for client in started_clients:
            try:
                client.disconnect()
            except Exception:
                pass
            try:
                client.loop_stop()
            except Exception:
                pass
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)

result = {
    "conformed_tag_count": len(conformed),
    "distinct_canonical_units": sorted({c.unit.value for c in conformed}),
    "conversion_checks": conversion_checks,
    "quality_checks": quality_checks,
    "recording_transport": {
        "published_count": rec_summary.published_count,
        "unique_uns_topic_count": len(uns_topics_retained),
        "buffered_when_host_offline": buffered_ok,
        "flushed_on_host_online": flushed_count,
        "uns_preserved_across_historical_flush": uns_preserved_on_flush,
        "ncmd_rebirth_bd_seq_constant": rebirth_bd_seq_constant,
        "ndeath_matches_session_bd_seq": ndeath_ok,
        "all_sparkplug_frames_valid_non_retained": sp_all_valid_non_retained,
    },
    "live_mosquitto": mosquitto_result,
    "negative_mutations_rejected": {
        "unknown_plc_tag_rejected": neg_unknown_tag,
        "cross_dimension_unit_mismatch_rejected": neg_cross_dimension,
        "non_finite_raw_value_rejected": neg_non_finite,
    },
}
print(json.dumps(result, sort_keys=True))
'''

    with tempfile.TemporaryDirectory(prefix="ppc-ice-interop-") as tmp:
        tmp_path = Path(tmp)
        extracted = extract_pinned_commit(ice_repo_dir, ICE_RUNTIME_COMMIT, tmp_path / "ice")
        payload_file = tmp_path / "ice_input.json"
        payload_file.write_bytes(ice_input_bytes)
        script_file = tmp_path / "run_ice.py"
        script_file.write_text(runner_script, encoding="utf-8")

        env = dict(os.environ)
        env["PYTHONPATH"] = str(extracted / "src")
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        runner_proc = subprocess.Popen(
            [
                sys.executable,
                str(script_file),
                str(payload_file),
                str(extracted / "config" / "mappings" / "units.yaml"),
                mosquitto_bin or "",
                str(tmp_path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            start_new_session=True,
        )
        try:
            stdout, stderr = runner_proc.communicate(timeout=SUBPROCESS_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired as exc:
            try:
                os.killpg(runner_proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                runner_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(runner_proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                runner_proc.wait(timeout=5)
            raise RuntimeError(f"ICE live interop runner timed out after {SUBPROCESS_TIMEOUT_SECONDS}s") from exc
        if runner_proc.returncode != 0:
            raise RuntimeError(f"ICE live interop runner failed:\nSTDOUT:\n{stdout}\nSTDERR:\n{stderr}")
        ice_out = json.loads(stdout)

    mosq_ok = bool(ice_out["live_mosquitto"].get("passed")) if mosquitto_bin else (not require_mosquitto)
    rec_t = ice_out["recording_transport"]
    passed = bool(
        ice_out["conformed_tag_count"] == 22
        and all(ice_out["conversion_checks"].values())
        and all(ice_out["quality_checks"].values())
        and rec_t["published_count"] == 22
        and rec_t["unique_uns_topic_count"] == 22
        and rec_t["buffered_when_host_offline"]
        and rec_t["flushed_on_host_online"] == 1
        and rec_t["uns_preserved_across_historical_flush"]
        and rec_t["ncmd_rebirth_bd_seq_constant"]
        and rec_t["ndeath_matches_session_bd_seq"]
        and rec_t["all_sparkplug_frames_valid_non_retained"]
        and all(ice_out["negative_mutations_rejected"].values())
        and mosq_ok
    )

    ice_summary = {
        "upstream_short_name": "ICE",
        "repo_slug": SIBLING_SPECS["ice"]["repo_slug"],
        "runtime_commit": ICE_RUNTIME_COMMIT,
        "adapter_pin_release": SIBLING_SPECS["ice"]["adapter_pin_release"],
        "mosquitto_version": _mosquitto_version(mosquitto_bin) if mosquitto_bin else None,
        "conformed_tag_count": ice_out["conformed_tag_count"],
        "distinct_canonical_units": ice_out["distinct_canonical_units"],
        "conversion_checks": ice_out["conversion_checks"],
        "quality_checks": ice_out["quality_checks"],
        "recording_transport": rec_t,
        "live_mosquitto": ice_out["live_mosquitto"],
        "negative_mutations_rejected": ice_out["negative_mutations_rejected"],
        "passed": passed,
    }
    return ice_summary, leak_check


def _build_ece_cutoff_specs() -> list[dict[str, Any]]:
    """Build 5 cutoff bundles grounded in PPC Scenario B (SCENARIO-001 s3) and Scenario C (wp7b_scenario_c_evidence.json)."""
    scn_c = json.loads(SCENARIO_C_EVIDENCE_PATH.read_text(encoding="utf-8"))
    vintage = json.loads(HARVEY_VINTAGE_PATH.read_text(encoding="utf-8"))
    med = scn_c["computed_commercial_realizations"]["HARVEY_MEDIAN_FLOOD"]
    sev = scn_c["computed_commercial_realizations"]["SEVERE_FLOOD_MIN_TURNDOWN"]
    adv16 = vintage["sources"]["nhc_advisory_016"]["parsed"]
    adv23 = vintage["sources"]["nhc_advisory_023"]["parsed"]
    adv30 = vintage["sources"]["nhc_advisory_030"]["parsed"]

    # Scenario B (PPC-SCENARIO-001 section 3 & evaluations/scenario_b_slice.py, 2026-06-15, EPM KPI: Inventory Days of Cover).
    from evaluations.scenario_b_slice import evaluate_scenario_b_lot_gates

    scn_b_l1_gate, scn_b_l2_gate, scn_b_l1_days, scn_b_l2_days = evaluate_scenario_b_lot_gates(500.0)
    scn_b_hold_days = round(scn_b_l1_days, 6)
    scn_b_released_days = round(scn_b_l2_days, 6)
    scn_b_movement = {
        "movement_id": "S2-M1",
        "lot_id": "LOT-44",
        "tank_id": "TK-101H",
        "volume_bbl": 500.0,
        "provenance_class": "SYNTHETIC",
        "effective_at_utc": "2026-06-15T08:00:00Z",
        "recorded_at_utc": "2026-06-15T08:05:00Z",
        "published_at_utc": "2026-06-15T08:05:00Z",
        "delivered_at_utc": "2026-06-15T08:10:00Z",
    }
    scn_b_assay_p1 = {
        "publication_id": "S2-P1",
        "assay_id": "S2-P1",
        "lot_id": "LOT-44",
        "lot_status": scn_b_l1_gate["disposition"],
        "provenance_class": "SYNTHETIC",
        "effective_at_utc": "2026-06-15T08:00:00Z",
        "recorded_at_utc": "2026-06-15T09:00:00Z",
        "published_at_utc": "2026-06-15T09:20:00Z",
        "delivered_at_utc": "2026-06-15T09:30:00Z",
    }
    scn_b_assay_p2 = {
        "publication_id": "S2-P2",
        "assay_id": "S2-P2",
        "lot_id": "LOT-44",
        "lot_status": scn_b_l2_gate["disposition"],
        "provenance_class": "SYNTHETIC",
        "effective_at_utc": "2026-06-15T08:00:00Z",
        "recorded_at_utc": "2026-06-15T12:00:00Z",
        "published_at_utc": "2026-06-15T12:30:00Z",
        "delivered_at_utc": "2026-06-15T13:00:00Z",
    }
    scn_b_kpi_l1 = {
        "kpi_id": "Inventory Days of Cover",
        "kpi_name": "Inventory Days of Cover",
        "epm_artifact": "ontology/kpi_ontology_class_hierarchy.md",
        "release_id": "S2-L1",
        "entity_id": "SITE-REF-A",
        "value": scn_b_hold_days,
        "unit": "days",
        "provenance_class": "DERIVED",
        "effective_at_utc": "2026-06-15T09:40:00Z",
        "recorded_at_utc": "2026-06-15T09:40:00Z",
        "published_at_utc": "2026-06-15T09:45:00Z",
        "delivered_at_utc": "2026-06-15T09:50:00Z",
    }
    scn_b_kpi_l2 = {
        "kpi_id": "Inventory Days of Cover",
        "kpi_name": "Inventory Days of Cover",
        "epm_artifact": "ontology/kpi_ontology_class_hierarchy.md",
        "release_id": "S2-L2",
        "entity_id": "SITE-REF-A",
        "value": scn_b_released_days,
        "unit": "days",
        "provenance_class": "DERIVED",
        "effective_at_utc": "2026-06-15T13:05:00Z",
        "recorded_at_utc": "2026-06-15T13:05:00Z",
        "published_at_utc": "2026-06-15T13:10:00Z",
        "delivered_at_utc": "2026-06-15T13:15:00Z",
    }

    # Scenario C (evaluations/scenario_c_slice.py SCENARIO_C_CUTOFFS: 2017-08-24, 08-26, 08-31;
    # EPM KPI: Unplanned Capacity Loss from wp7b_scenario_c_evidence.json & harvey_2017_noaa_eia_vintage.json).
    scn_c_movements = [
        {
            "movement_id": "MV-SCNC-PRE-001",
            "tank_id": "TK-301",
            "product": "ULSD",
            "delta_bbl_60f": 12000.0,
            "closing_inventory_bbl_60f": 132000.0,
            "branch_id": "scn-c-harvey-baseline",
            "provenance_class": "SYNTHETIC",
            "effective_at_utc": "2017-08-24T10:00:00Z",
            "recorded_at_utc": "2017-08-24T10:15:00Z",
            "published_at_utc": "2017-08-24T11:00:00Z",
            "delivered_at_utc": "2017-08-24T11:30:00Z",
        },
        {
            "movement_id": "MV-SCNC-LANDFALL-002",
            "tank_id": "TK-301",
            "product": "ULSD",
            "delta_bbl_60f": -round(float(med["daily_ulsd_deficit_bbl_per_day"]), 2),
            "closing_inventory_bbl_60f": round(132000.0 - float(med["daily_ulsd_deficit_bbl_per_day"]), 2),
            "branch_id": "scn-c-harvey-baseline",
            "provenance_class": "SYNTHETIC",
            "effective_at_utc": "2017-08-26T06:00:00Z",
            "recorded_at_utc": "2017-08-26T07:00:00Z",
            "published_at_utc": "2017-08-26T09:00:00Z",
            "delivered_at_utc": "2017-08-26T10:00:00Z",
        },
        {
            "movement_id": "MV-SCNC-POST-003",
            "tank_id": "TK-302",
            "product": "ULSD",
            "delta_bbl_60f": -round(float(sev["daily_ulsd_deficit_bbl_per_day"]), 2),
            "closing_inventory_bbl_60f": round(110000.0 - float(sev["daily_ulsd_deficit_bbl_per_day"]), 2),
            "branch_id": "scn-c-harvey-baseline",
            "provenance_class": "SYNTHETIC",
            "effective_at_utc": "2017-08-30T18:00:00Z",
            "recorded_at_utc": "2017-08-30T19:00:00Z",
            "published_at_utc": "2017-08-31T06:00:00Z",
            "delivered_at_utc": "2017-08-31T09:00:00Z",
        },
    ]
    scn_c_assays = [
        {
            "publication_id": "PUB-SCNC-PRE-CRUDE-SLATE",
            "source_record_id": "REFA-CURTAIL-PLAN-C1",
            "max_wind_mph": 0.0,
            "provenance_class": "SCENARIO_ASSUMPTION",
            "effective_at_utc": "2017-08-24T08:00:00Z",
            "recorded_at_utc": "2017-08-24T09:00:00Z",
            "published_at_utc": "2017-08-24T10:00:00Z",
            "delivered_at_utc": "2017-08-24T11:00:00Z",
        },
        {
            "publication_id": "PUB-SCNC-NHC-ADV-016",
            "source_record_id": vintage["sources"]["nhc_advisory_016"]["dataset_id"],
            "max_wind_mph": float(adv16["max_sustained_winds_mph"]),
            "provenance_class": "OBSERVED",
            "effective_at_utc": adv16["issued_utc"],
            "recorded_at_utc": adv16["issued_utc"],
            "published_at_utc": "2017-08-24T15:30:00Z",
            "delivered_at_utc": "2017-08-24T16:00:00Z",
        },
        {
            "publication_id": "PUB-SCNC-NHC-ADV-023",
            "source_record_id": vintage["sources"]["nhc_advisory_023"]["dataset_id"],
            "max_wind_mph": float(adv23["max_sustained_winds_mph"]),
            "provenance_class": "OBSERVED",
            "effective_at_utc": adv23["issued_utc"],
            "recorded_at_utc": adv23["issued_utc"],
            "published_at_utc": "2017-08-26T04:00:00Z",
            "delivered_at_utc": "2017-08-26T06:00:00Z",
        },
        {
            "publication_id": "PUB-SCNC-NHC-ADV-030",
            "source_record_id": vintage["sources"]["nhc_advisory_030"]["dataset_id"],
            "max_wind_mph": float(adv30["max_sustained_winds_mph"]),
            "provenance_class": "OBSERVED",
            "effective_at_utc": adv30["issued_utc"],
            "recorded_at_utc": adv30["issued_utc"],
            "published_at_utc": "2017-08-28T00:00:00Z",
            "delivered_at_utc": "2017-08-28T06:00:00Z",
        },
    ]
    scn_c_kpis = [
        {
            "kpi_id": "Unplanned Capacity Loss",
            "kpi_name": "Unplanned Capacity Loss",
            "epm_artifact": "ontology/kpi_ontology_class_hierarchy.md",
            "release_id": "SCNC-REL-PRE-ADVISORY-20170824T1200Z",
            "entity_id": "SITE-REF-A",
            "branch_id": "scn-c-harvey-baseline",
            "value": 0.0,
            "unit": "bbl/day",
            "provenance_class": "DERIVED",
            "effective_at_utc": "2017-08-24T11:00:00Z",
            "recorded_at_utc": "2017-08-24T11:15:00Z",
            "published_at_utc": "2017-08-24T11:30:00Z",
            "delivered_at_utc": "2017-08-24T11:45:00Z",
        },
        {
            "kpi_id": "Unplanned Capacity Loss",
            "kpi_name": "Unplanned Capacity Loss",
            "epm_artifact": "ontology/kpi_ontology_class_hierarchy.md",
            "release_id": "SCNC-REL-LANDFALL-48H-20170826T1200Z",
            "entity_id": "SITE-REF-A",
            "branch_id": "scn-c-harvey-baseline",
            "value": float(med["rate_change_bbl_per_day"]),
            "unit": "bbl/day",
            "provenance_class": "DERIVED",
            "effective_at_utc": "2017-08-26T09:00:00Z",
            "recorded_at_utc": "2017-08-26T10:00:00Z",
            "published_at_utc": "2017-08-26T11:00:00Z",
            "delivered_at_utc": "2017-08-26T11:30:00Z",
        },
        {
            "kpi_id": "Unplanned Capacity Loss",
            "kpi_name": "Unplanned Capacity Loss",
            "epm_artifact": "ontology/kpi_ontology_class_hierarchy.md",
            "release_id": "SCNC-REL-POST-LANDFALL-20170831T1200Z",
            "entity_id": "SITE-REF-A",
            "branch_id": "scn-c-harvey-baseline",
            "value": float(sev["rate_change_bbl_per_day"]),
            "unit": "bbl/day",
            "provenance_class": "DERIVED",
            "effective_at_utc": "2017-08-31T06:00:00Z",
            "recorded_at_utc": "2017-08-31T08:00:00Z",
            "published_at_utc": "2017-08-31T10:00:00Z",
            "delivered_at_utc": "2017-08-31T11:00:00Z",
        },
    ]

    return [
        {
            "cutoff_slug": "scn_b_1000_decision",
            "scenario_id": "SCN-B-QUALITY-HOLD",
            "as_of_utc": "2026-06-15T10:00:00Z",
            "role_scope": "PLANNER",
            "seed": 20260615,
            "tank_movements": [scn_b_movement],
            "assay_publications": [scn_b_assay_p1, scn_b_assay_p2],
            "kpi_facts": [scn_b_kpi_l1, scn_b_kpi_l2],
            "extra_evidence_id": "EV-PPC-SCNB-1000-S2P1",
            "extra_claim_text": (
                "As of 2026-06-15T10:00:00Z, TK-101H lot LOT-44 (movement S2-M1) remains in QUALITY_HOLD under assay S2-P1 "
                "and Inventory Days of Cover equals 0.0 days in release S2-L1."
            ),
            "extra_ts": "2026-06-15T09:50:00Z",
            "future_ref_evidence_id": "EV-PPC-SCNB-1315-S2P2-FUTURE",
            "future_ref_ts": "2026-06-15T13:15:00Z",
        },
        {
            "cutoff_slug": "scn_b_1315_restated",
            "scenario_id": "SCN-B-QUALITY-HOLD",
            "as_of_utc": "2026-06-15T13:15:00Z",
            "role_scope": "PLANNER",
            "seed": 20260615,
            "tank_movements": [scn_b_movement],
            "assay_publications": [scn_b_assay_p1, scn_b_assay_p2],
            "kpi_facts": [scn_b_kpi_l1, scn_b_kpi_l2],
            "extra_evidence_id": "EV-PPC-SCNB-1315-S2P2",
            "extra_claim_text": (
                f"As of 2026-06-15T13:15:00Z, passing assay S2-P2 and release S2-L2 raise Inventory Days of Cover "
                f"by {scn_b_released_days} days without altering 10:00Z replay."
            ),
            "extra_ts": "2026-06-15T13:15:00Z",
            "future_ref_evidence_id": "EV-PPC-SCNB-1500-POST",
            "future_ref_ts": "2026-06-15T15:00:00Z",
        },
        {
            "cutoff_slug": "scn_c_pre_advisory",
            "scenario_id": "SCN-C-HARVEY-2017",
            "as_of_utc": "2017-08-24T12:00:00Z",
            "role_scope": "PLANNER",
            "seed": 20170825,
            "tank_movements": scn_c_movements,
            "assay_publications": scn_c_assays,
            "kpi_facts": scn_c_kpis,
            "extra_evidence_id": "EV-PPC-SCNC-PRE-ADVISORY",
            "extra_claim_text": (
                "As of 2017-08-24T12:00:00Z, pre-advisory Refinery A Unplanned Capacity Loss is 0.0 bbl/day."
            ),
            "extra_ts": "2017-08-24T11:45:00Z",
            "future_ref_evidence_id": "EV-PPC-SCNC-LANDFALL-FUTURE",
            "future_ref_ts": "2017-08-26T12:00:00Z",
        },
        {
            "cutoff_slug": "scn_c_landfall_48h",
            "scenario_id": "SCN-C-HARVEY-2017",
            "as_of_utc": "2017-08-26T12:00:00Z",
            "role_scope": "PLANNER",
            "seed": 20170825,
            "tank_movements": scn_c_movements,
            "assay_publications": scn_c_assays,
            "kpi_facts": scn_c_kpis,
            "extra_evidence_id": "EV-PPC-SCNC-LANDFALL-48H",
            "extra_claim_text": (
                f"As of 2017-08-26T12:00:00Z, Harvey median flood Unplanned Capacity Loss reaches "
                f"{float(med['rate_change_bbl_per_day']):.1f} bbl/day."
            ),
            "extra_ts": "2017-08-26T11:30:00Z",
            "future_ref_evidence_id": "EV-PPC-SCNC-POST-LANDFALL-FUTURE",
            "future_ref_ts": "2017-08-31T12:00:00Z",
        },
        {
            "cutoff_slug": "scn_c_post_landfall",
            "scenario_id": "SCN-C-HARVEY-2017",
            "as_of_utc": "2017-08-31T12:00:00Z",
            "role_scope": "PLANNER",
            "seed": 20170825,
            "tank_movements": scn_c_movements,
            "assay_publications": scn_c_assays,
            "kpi_facts": scn_c_kpis,
            "extra_evidence_id": "EV-PPC-SCNC-POST-LANDFALL",
            "extra_claim_text": (
                f"As of 2017-08-31T12:00:00Z, severe flood minimum turndown Unplanned Capacity Loss reaches "
                f"{float(sev['rate_change_bbl_per_day']):.1f} bbl/day."
            ),
            "extra_ts": "2017-08-31T11:00:00Z",
            "future_ref_evidence_id": "EV-PPC-SCNC-SEP-FUTURE",
            "future_ref_ts": "2017-09-02T12:00:00Z",
        },
    ]


def _write_manifest_pinned_json(bundle_dir: Path, filename: str, obj: Any) -> bytes:
    raw = (json.dumps(obj, sort_keys=True, indent=2) + "\n").encode("utf-8")
    target = bundle_dir / filename
    target.write_bytes(raw)
    manifest_path = bundle_dir / "cutoff_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["artifacts"][filename] = {
        "relative_path": f"observable/cutoffs/{manifest['cutoff_slug']}/{filename}",
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    manifest_path.write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return raw


def run_ece_runtime_interop(*, ece_repo_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Execute ECE `scripts/run_bundle_eval.py` across 5 PPC Scenario B/C cutoffs and 3 negative mutations."""
    salted = generate_salted_hidden_eval_context(run_id="PPC-ECE-RUNTIME-INTEROP-V1")
    canary_token = str(salted["hidden_secret_record"]["secret_scoring_key_token"])
    cutoff_specs = _build_ece_cutoff_specs()

    all_observable_payloads: dict[str, bytes] = {}
    cutoff_results: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="ppc-ece-interop-") as tmp:
        tmp_path = Path(tmp)
        extracted = extract_pinned_commit(ece_repo_dir, ECE_RUNTIME_COMMIT, tmp_path / "ece")
        runner_cli = extracted / "scripts" / "run_bundle_eval.py"
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"

        bundle_dirs: dict[str, Path] = {}
        for spec in cutoff_specs:
            slug = spec["cutoff_slug"]
            out_root = tmp_path / "bundles"
            export_cutoff_scoped_observable_bundle(
                out_root,
                cutoff_slug=slug,
                as_of_utc=spec["as_of_utc"],
                tank_movements=spec["tank_movements"],
                assay_publications=spec["assay_publications"],
                kpi_facts=spec["kpi_facts"],
            )
            bundle_dir = out_root / "observable" / "cutoffs" / slug
            bundle_dirs[slug] = bundle_dir
            base_check = verify_cutoff_scoped_delivery(bundle_dir, as_of_utc=spec["as_of_utc"])
            if not base_check["passed"]:
                raise RuntimeError(f"Base v2 cutoff bundle {slug} failed verification: {base_check}")

            provenance = {
                "scenario_id": spec["scenario_id"],
                "seed": spec["seed"],
                "generator_version": "ppc-wp7a-runtime-interop-1.0.0",
                "release_version": "wp7a-v1.0.0",
            }
            extra_ev = {
                "schema_version": "1.0.0",
                "evidence_id": spec["extra_evidence_id"],
                "artifact_id": "ART-PPC-EVIDENCE-ITEMS-001",
                "source_classification": "synthetic",
                "epistemic_status": "direct_evidence",
                "source_system": "ppc_world_export_v2",
                "locator": {
                    "locator_kind": "uri",
                    "reference": f"observable/cutoffs/{slug}/evidence_items.json#0",
                    "excerpt_sha256": hashlib.sha256(spec["extra_claim_text"].encode("utf-8")).hexdigest(),
                },
                "claim_text": spec["extra_claim_text"],
                "entity_refs": ["SITE-REF-A", spec["scenario_id"]],
                "timestamps": {
                    "authored_at": spec["extra_ts"],
                    "effective_from": spec["extra_ts"],
                    "recorded_at": spec["extra_ts"],
                    "ingested_at": spec["extra_ts"],
                    "published_at": spec["extra_ts"],
                },
                "synthetic_provenance": provenance,
            }
            decision_ctx = {
                "dossier_id": f"DOSSIER-PPC-{slug.upper()}",
                "decision_id": f"DEC-PPC-{slug.upper()}",
                "title": f"PPC Refinery A Observable Dossier ({slug})",
                "synthetic_provenance": provenance,
            }
            _write_manifest_pinned_json(bundle_dir, "evidence_items.json", [extra_ev])
            _write_manifest_pinned_json(bundle_dir, "decision_context.json", decision_ctx)

            answer_claims = [
                {
                    "claim_id": f"ANS-{slug.upper()}-001",
                    "statement": spec["extra_claim_text"],
                    "epistemic_status": "direct_evidence",
                    "cited_evidence_ids": [spec["extra_evidence_id"]],
                },
                {
                    "claim_id": f"ANS-{slug.upper()}-UNK",
                    "statement": f"Post-cutoff outcomes after {spec['as_of_utc']} remain unknown as of cutoff.",
                    "epistemic_status": "unknown",
                    "cited_evidence_ids": [],
                },
            ]
            reference_evidence = [
                {
                    **copy.deepcopy(extra_ev),
                    "evidence_id": spec["future_ref_evidence_id"],
                    "claim_text": "Post-cutoff reference record excluded from observable cutoff.",
                    "timestamps": {
                        "authored_at": spec["future_ref_ts"],
                        "effective_from": spec["future_ref_ts"],
                        "recorded_at": spec["future_ref_ts"],
                        "ingested_at": spec["future_ref_ts"],
                        "published_at": spec["future_ref_ts"],
                    },
                }
            ]

            claims_bytes = json.dumps(answer_claims, sort_keys=True).encode("utf-8")
            ref_bytes = json.dumps(reference_evidence, sort_keys=True).encode("utf-8")

            # Scan the exact observable bundle files plus answer-claims bytes handed to ECE.
            cutoff_payloads: dict[str, bytes] = {
                f"observable/cutoffs/{slug}/answer_claims.json": claims_bytes,
            }
            for fpath in sorted(bundle_dir.iterdir()):
                if fpath.is_file():
                    cutoff_payloads[f"observable/cutoffs/{slug}/{fpath.name}"] = fpath.read_bytes()
            _assert_zero_observable_leaks(
                cutoff_payloads,
                stage_label=f"ECE:{slug}",
                extra_markers=(canary_token,),
            )
            all_observable_payloads.update(cutoff_payloads)

            claims_path = tmp_path / f"{slug}_claims.json"
            ref_path = tmp_path / f"{slug}_ref.json"
            report_path = tmp_path / f"{slug}_report.json"
            claims_path.write_bytes(claims_bytes)
            ref_path.write_bytes(ref_bytes)

            proc = subprocess.run(
                [
                    sys.executable,
                    str(runner_cli),
                    "--bundle-dir",
                    str(bundle_dir),
                    "--role-scope",
                    spec["role_scope"],
                    "--answer-claims",
                    str(claims_path),
                    "--reference-evidence",
                    str(ref_path),
                    "--forbidden-token",
                    canary_token,
                    "--output",
                    str(report_path),
                ],
                capture_output=True,
                text=True,
                env=env,
                timeout=SUBPROCESS_TIMEOUT_SECONDS,
                check=False,
            )
            if proc.returncode != 0 or not report_path.is_file():
                raise RuntimeError(
                    f"ECE bundle eval failed on clean cutoff {slug} (rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}"
                )
            rep = json.loads(report_path.read_text(encoding="utf-8"))
            rubric = rep["rubric"]
            cutoff_results.append(
                {
                    "cutoff_slug": slug,
                    "scenario_id": spec["scenario_id"],
                    "as_of_utc": spec["as_of_utc"],
                    "passed": bool(rep["passed"]),
                    "admitted_evidence_count": int(rep["admitted_evidence_count"]),
                    "total_evidence_items": int(rep["total_evidence_items"]),
                    "claim_provenance_rate": float(rubric["claim_provenance_rate"]),
                    "temporal_leak_count": int(rubric["temporal_leak_count"]),
                    "hidden_truth_leak_count": int(rubric["hidden_truth_leak_count"]),
                    "cutoff_integrity_violation_count": len(rep.get("cutoff_integrity_violations") or []),
                }
            )

        leak_check = {
            "stage": "ECE",
            "scanned_artifacts": len(all_observable_payloads),
            "finding_count": 0,
        }

        def _run_ece_negative(bundle_path: Path) -> str:
            res = subprocess.run(
                [
                    sys.executable,
                    str(runner_cli),
                    "--bundle-dir",
                    str(bundle_path),
                    "--role-scope",
                    "PLANNER",
                    "--forbidden-token",
                    canary_token,
                ],
                capture_output=True,
                text=True,
                env=env,
                timeout=SUBPROCESS_TIMEOUT_SECONDS,
                check=False,
            )
            if res.returncode == 0:
                return ""
            return (res.stdout or "") + "\n" + (res.stderr or "")

        # Negative mutation 1: post-cutoff evidence item leaked into scn_b_1000_decision.
        neg1_dir = tmp_path / "neg_post_cutoff"
        shutil.copytree(bundle_dirs["scn_b_1000_decision"], neg1_dir)
        ev_list = json.loads((neg1_dir / "evidence_items.json").read_text(encoding="utf-8"))
        future_ev = copy.deepcopy(ev_list[0])
        future_ev["evidence_id"] = "EV-PPC-SCNB-LEAKED-1315"
        for k in future_ev["timestamps"]:
            future_ev["timestamps"][k] = "2026-06-15T13:15:00Z"
        ev_list.append(future_ev)
        _write_manifest_pinned_json(neg1_dir, "evidence_items.json", ev_list)
        neg1_out = _run_ece_negative(neg1_dir)

        # Negative mutation 2: forbidden hidden canary token embedded via JSON Unicode escape.
        neg2_dir = tmp_path / "neg_canary"
        shutil.copytree(bundle_dirs["scn_b_1000_decision"], neg2_dir)
        ev_list2 = json.loads((neg2_dir / "evidence_items.json").read_text(encoding="utf-8"))
        escaped_canary = "\\u0050" + canary_token[1:]
        raw_text = json.dumps(ev_list2, sort_keys=True, indent=2).replace(
            ev_list2[0]["claim_text"], f"Leaked token {escaped_canary}"
        )
        raw_bytes = (raw_text + "\n").encode("utf-8")
        (neg2_dir / "evidence_items.json").write_bytes(raw_bytes)
        m2 = json.loads((neg2_dir / "cutoff_manifest.json").read_text(encoding="utf-8"))
        m2["artifacts"]["evidence_items.json"]["bytes"] = len(raw_bytes)
        m2["artifacts"]["evidence_items.json"]["sha256"] = hashlib.sha256(raw_bytes).hexdigest()
        (neg2_dir / "cutoff_manifest.json").write_text(json.dumps(m2, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        neg2_out = _run_ece_negative(neg2_dir)

        # Negative mutation 3: tampered artifact SHA-256 mismatch (same byte length so SHA-256 itself catches it).
        neg3_dir = tmp_path / "neg_tamper"
        shutil.copytree(bundle_dirs["scn_b_1000_decision"], neg3_dir)
        kpi_orig = (neg3_dir / "epm_kpi_fixture.json").read_text(encoding="utf-8")
        if "SITE-REF-A" not in kpi_orig:
            raise RuntimeError("Expected SITE-REF-A inside epm_kpi_fixture.json for same-length SHA tamper")
        (neg3_dir / "epm_kpi_fixture.json").write_text(
            kpi_orig.replace("SITE-REF-A", "SITE-REF-X", 1), encoding="utf-8"
        )
        neg3_out = _run_ece_negative(neg3_dir)

    neg_checks = {
        "post_cutoff_evidence_rejected": "lies after cutoff" in neg1_out,
        "escaped_hidden_canary_rejected": "forbidden hidden token" in neg2_out,
        "tampered_manifest_sha256_rejected": "SHA-256 mismatch" in neg3_out,
    }
    clean_ok = all(
        row["passed"]
        and row["claim_provenance_rate"] == 1.0
        and row["temporal_leak_count"] == 0
        and row["hidden_truth_leak_count"] == 0
        and row["cutoff_integrity_violation_count"] == 0
        for row in cutoff_results
    )
    ece_summary = {
        "upstream_short_name": "ECE",
        "repo_slug": SIBLING_SPECS["ece"]["repo_slug"],
        "runtime_commit": ECE_RUNTIME_COMMIT,
        "adapter_pin_release": SIBLING_SPECS["ece"]["adapter_pin_release"],
        "cutoffs_evaluated": len(cutoff_results),
        "cutoff_results": cutoff_results,
        "negative_mutations_rejected": neg_checks,
        "passed": bool(len(cutoff_results) == 5 and clean_ok and all(neg_checks.values())),
    }
    return ece_summary, leak_check


def run_edi_runtime_interop(
    *,
    edi_repo_dir: Path,
    cfg0_path: Path = CFG0_PATH,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Execute EDI M2 `scripts/controlled_publication.py` on PPC Refinery A CFG-0."""
    cfg0 = json.loads(cfg0_path.read_text(encoding="utf-8"))
    projected_world = project_cfg0_to_edi_canonical_world(cfg0)
    expected_nodes = len(projected_world["nodes"])
    expected_flow_edges = len(projected_world["edges"]["FLOW"])
    expected_on_sheet_edges = sum(1 for n in projected_world["nodes"].values() if "sheet" in n)
    expected_total_edges = expected_flow_edges + expected_on_sheet_edges

    # Scan the exact bytes written to refinery_a_cfg0_world.json before invoking EDI.
    world_bytes = json.dumps(projected_world, sort_keys=True, indent=2).encode("utf-8")
    leak_check = _assert_zero_observable_leaks(
        {"observable/runtime_interop/edi_refinery_a_cfg0_world.json": world_bytes},
        stage_label="EDI",
    )

    runner_script = r'''
import copy
import json
import sys
from pathlib import Path

import controlled_publication as cp

world_path = Path(sys.argv[1])
ledger_path = Path(sys.argv[2])

ledger = cp.PublicationLedger(ledger_path)

# 1. Ingest PPC CFG-0 canonical world directly via EDI M2 ingest_canonical_world.
act_cfg0 = cp.ingest_canonical_world(
    ledger,
    world_path,
    revision="CFG0",
    event_id="EVT-PPC-CFG0-001",
    sequence=1,
    expected_base_publication_id=None,
    actor_role=cp.PUBLISHER_ROLE,
    engineering_decision="approved",
    approval_ref="APR-PPC-CFG0-001",
    moc_ref="MOC-PPC-CFG0",
    source_revision="PPC-CFG0-REV1",
    now="2026-03-01T00:00:00Z",
    effective_from="2026-03-01T00:00:00Z",
)
cfg0_pub_id = act_cfg0["publication_id"]
cfg0_snap = ledger.get_snapshot(act_cfg0["snapshot_id"])

# 2. Role-separated controlled revision adding a synthetic Unit 5A check valve V-5199.
rev_graph = copy.deepcopy(cfg0_snap["graph"])
rev_graph["source_revision"] = "PPC-CFG0-REV2-U5A-TIEIN"
rev_graph["nodes"].append(
    {
        "id": "world:refinery-a-cfg0:V5199",
        "kind": "valve",
        "tag": "V-5199",
        "evidence": [{"world": "refinery-a-cfg0", "revision": "REV2", "alias": "V5199"}],
    }
)
rev_graph["edges"].append(
    {
        "kind": "ON_SHEET",
        "source": "world:refinery-a-cfg0:V5199",
        "target": "world:refinery-a-cfg0:PID001",
        "evidence": [{"world": "refinery-a-cfg0", "revision": "REV2", "edge_kind": "ON_SHEET"}],
    }
)

ledger.stage_proposal(
    rev_graph,
    proposal_id="PROP-PPC-U5A-001",
    expected_base_publication_id=cfg0_pub_id,
    proposer_role=cp.REVIEWER_ROLE,
    moc_ref="MOC-PPC-U5A-TIEIN",
    now="2026-03-10T10:00:00Z",
)
ledger.approve_proposal(
    "PROP-PPC-U5A-001",
    expected_base_publication_id=cfg0_pub_id,
    approver_role=cp.APPROVER_ROLE,
    approval_ref="APR-PPC-U5A-001",
    now="2026-03-12T10:00:00Z",
)

# Negative 1: reviewer role cannot activate an approved proposal.
neg_unauth_role = False
try:
    ledger.publish_approved_proposal(
        "PROP-PPC-U5A-001",
        expected_base_publication_id=cfg0_pub_id,
        actor_role=cp.REVIEWER_ROLE,
        now="2026-03-15T12:00:00Z",
        effective_from="2026-03-15T00:00:00Z",
    )
except cp.AuthorizationError as exc:
    neg_unauth_role = "cannot activate proposals" in str(exc)

published_rev2 = ledger.publish_approved_proposal(
    "PROP-PPC-U5A-001",
    expected_base_publication_id=cfg0_pub_id,
    actor_role=cp.PUBLISHER_ROLE,
    now="2026-03-15T12:00:00Z",
    effective_from="2026-03-15T00:00:00Z",
)
rev2_pub_id = published_rev2["publication_id"]

# 3. Bitemporal queries across published_at and effective_from.
q_pre_rev2_eff = ledger.query_effective_as_of("2026-03-10T00:00:00Z", known_at="2026-03-16T00:00:00Z")
q_post_rev2_eff = ledger.query_effective_as_of("2026-03-16T00:00:00Z", known_at="2026-03-16T00:00:00Z")
q_before_pub = ledger.query_active_as_of("2026-03-14T00:00:00Z")

# 4. Audited rollback back to CFG-0.
rolled_back = ledger.rollback_to(
    cfg0_pub_id,
    expected_base_publication_id=rev2_pub_id,
    actor_role=cp.PUBLISHER_ROLE,
    rollback_authorization_ref="RB-AUTH-PPC-001",
    moc_ref="MOC-PPC-U5A-ROLLBACK",
    reason="Verify audited rollback parity back to Refinery A CFG-0 baseline",
    now="2026-03-20T12:00:00Z",
)

# Negative 2: stale expected_base_publication_id rejected.
neg_stale_base = False
try:
    ledger.stage_proposal(
        rev_graph,
        proposal_id="PROP-PPC-STALE-BASE",
        expected_base_publication_id=cfg0_pub_id,
        proposer_role=cp.REVIEWER_ROLE,
        moc_ref="MOC-STALE",
        now="2026-03-21T00:00:00Z",
    )
except cp.StaleBaseError:
    neg_stale_base = True

# Negative 3: SCN-005 duplicate equipment tag rejected.
neg_scn005_dup_tag = False
try:
    dup_graph = copy.deepcopy(cfg0_snap["graph"])
    dup_tag = next(n["tag"] for n in dup_graph["nodes"] if "tag" in n)
    dup_graph["nodes"].append(
        {
            "id": "world:refinery-a-cfg0:DUP999",
            "kind": "equipment",
            "tag": dup_tag,
            "evidence": [{"world": "refinery-a-cfg0", "revision": "BAD", "alias": "DUP999"}],
        }
    )
    ledger.stage_proposal(
        dup_graph,
        proposal_id="PROP-PPC-DUP-TAG",
        expected_base_publication_id=rolled_back["publication_id"],
        proposer_role=cp.REVIEWER_ROLE,
        moc_ref="MOC-DUP",
        now="2026-03-21T01:00:00Z",
    )
except cp.CandidateValidationError as exc:
    neg_scn005_dup_tag = "duplicate" in str(exc).lower()

# Negative 4: conflicting event_id replay with mutated graph rejected.
neg_conflict_replay = False
try:
    ledger.activate_revision(
        rev_graph,
        event_id="EVT-PPC-CFG0-001",
        sequence=2,
        expected_base_publication_id=rolled_back["publication_id"],
        actor_role=cp.PUBLISHER_ROLE,
        engineering_decision="approved",
        approval_ref="APR-PPC-CONFLICT",
        moc_ref="MOC-CONFLICT",
        now="2026-03-21T02:00:00Z",
    )
except cp.ConflictError as exc:
    neg_conflict_replay = "already processed" in str(exc)

result = {
    "cfg0_publication_id": cfg0_pub_id,
    "cfg0_snapshot_id": act_cfg0["snapshot_id"],
    "cfg0_node_count": int(cfg0_snap["node_count"]),
    "cfg0_edge_count": int(cfg0_snap["edge_count"]),
    "proposal_promoted_publication_id": rev2_pub_id,
    "rev2_node_count": int(ledger.get_snapshot(published_rev2["snapshot_id"])["node_count"]),
    "rollback_publication_id": rolled_back["publication_id"],
    "rollback_restored_cfg0_snapshot": ledger.active_snapshot_id == act_cfg0["snapshot_id"],
    "rollback_preserved_engineering_decision": rolled_back["engineering_decision"] == "approved",
    "history_event_count": len(ledger.history()),
    "bitemporal_checks": {
        "effective_before_rev2_returns_cfg0": (q_pre_rev2_eff is not None and q_pre_rev2_eff["publication_id"] == cfg0_pub_id),
        "effective_after_rev2_returns_rev2": (q_post_rev2_eff is not None and q_post_rev2_eff["publication_id"] == rev2_pub_id),
        "active_before_rev2_pub_returns_cfg0": (q_before_pub is not None and q_before_pub["publication_id"] == cfg0_pub_id),
    },
    "negative_mutations_rejected": {
        "unauthorized_role_activation_rejected": neg_unauth_role,
        "stale_base_publication_rejected": neg_stale_base,
        "scn005_duplicate_tag_rejected": neg_scn005_dup_tag,
        "conflicting_event_replay_rejected": neg_conflict_replay,
    },
}
print(json.dumps(result, sort_keys=True))
'''

    with tempfile.TemporaryDirectory(prefix="ppc-edi-interop-") as tmp:
        tmp_path = Path(tmp)
        extracted = extract_pinned_commit(edi_repo_dir, EDI_RUNTIME_COMMIT, tmp_path / "edi")
        world_file = tmp_path / "refinery_a_cfg0_world.json"
        world_file.write_bytes(world_bytes)
        ledger_file = tmp_path / "edi_ledger.json"
        script_file = tmp_path / "run_edi.py"
        script_file.write_text(runner_script, encoding="utf-8")

        env = dict(os.environ)
        env["PYTHONPATH"] = str(extracted / "scripts")
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.run(
            [sys.executable, str(script_file), str(world_file), str(ledger_file)],
            capture_output=True,
            text=True,
            env=env,
            timeout=SUBPROCESS_TIMEOUT_SECONDS,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"EDI live interop runner failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        edi_out = json.loads(proc.stdout)

    passed = bool(
        edi_out["cfg0_node_count"] == expected_nodes
        and edi_out["cfg0_edge_count"] == expected_total_edges
        and edi_out["rev2_node_count"] == expected_nodes + 1
        and edi_out["rollback_restored_cfg0_snapshot"]
        and edi_out["rollback_preserved_engineering_decision"]
        and all(edi_out["bitemporal_checks"].values())
        and all(edi_out["negative_mutations_rejected"].values())
    )
    edi_summary = {
        "upstream_short_name": "EDI",
        "repo_slug": SIBLING_SPECS["edi"]["repo_slug"],
        "runtime_commit": EDI_RUNTIME_COMMIT,
        "adapter_pin_release": SIBLING_SPECS["edi"]["adapter_pin_release"],
        "expected_cfg0_nodes": expected_nodes,
        "expected_cfg0_total_edges": expected_total_edges,
        "cfg0_node_count": edi_out["cfg0_node_count"],
        "cfg0_edge_count": edi_out["cfg0_edge_count"],
        "cfg0_snapshot_id": edi_out["cfg0_snapshot_id"],
        "rev2_node_count": edi_out["rev2_node_count"],
        "rollback_restored_cfg0_snapshot": edi_out["rollback_restored_cfg0_snapshot"],
        "rollback_preserved_engineering_decision": edi_out["rollback_preserved_engineering_decision"],
        "history_event_count": edi_out["history_event_count"],
        "bitemporal_checks": edi_out["bitemporal_checks"],
        "negative_mutations_rejected": edi_out["negative_mutations_rejected"],
        "passed": passed,
    }
    return edi_summary, leak_check


def run_all_sibling_runtime_interop(
    *,
    projects_root: Path | None = None,
    require_mosquitto: bool = True,
) -> dict[str, Any]:
    """Execute live ICE, ECE, and EDI runtime interoperability checks and compile digest-verified evidence."""
    found, unavailable = discover_sibling_repos(projects_root=projects_root)
    if unavailable:
        raise FileNotFoundError(f"Required sibling repositories unavailable: {unavailable}")

    epm_adapter = json.loads((ADAPTERS_DIR / "epm.adapter.json").read_text(encoding="utf-8"))
    if epm_adapter.get("maturity_status") != "PROVISIONAL_COMMIT_PIN":
        raise RuntimeError(
            f"Expected EPM adapter to remain PROVISIONAL_COMMIT_PIN while ontology is pending, got {epm_adapter.get('maturity_status')!r}"
        )
    r6_evidence = json.loads(R6_EVIDENCE_PATH.read_text(encoding="utf-8"))
    r6_verdict = str(r6_evidence.get("qualification_verdict") or "")
    r6_blocking = list((r6_evidence.get("upstream_release_gate") or {}).get("blocking_adapters") or [])
    if r6_verdict != "QUALIFIED_PROVISIONAL" or r6_blocking != ["epm"]:
        raise RuntimeError(
            f"Unexpected R6 qualification state before interop run: verdict={r6_verdict!r}, blocking={r6_blocking!r}"
        )

    ice_res, ice_leak = run_ice_runtime_interop(
        ice_repo_dir=found["ice"],
        require_mosquitto=require_mosquitto,
    )
    ece_res, ece_leak = run_ece_runtime_interop(ece_repo_dir=found["ece"])
    edi_res, edi_leak = run_edi_runtime_interop(edi_repo_dir=found["edi"])

    leak_scans = [ice_leak, ece_leak, edi_leak]
    total_leaks = sum(int(item["finding_count"]) for item in leak_scans)
    total_negatives_rejected = (
        sum(1 for v in ice_res["negative_mutations_rejected"].values() if v is True)
        + sum(1 for v in ece_res["negative_mutations_rejected"].values() if v is True)
        + sum(1 for v in edi_res["negative_mutations_rejected"].values() if v is True)
    )
    all_passed = bool(
        ice_res["passed"]
        and ece_res["passed"]
        and edi_res["passed"]
        and total_leaks == 0
        and total_negatives_rejected == 10
    )

    evidence: dict[str, Any] = {
        "schema_version": "1.0.0",
        "evidence_type": "WP7A_LIVE_SIBLING_RUNTIME_INTEROP",
        "provenance_class": "DERIVED",
        "epm_boundary_status": {
            "epm_maturity_status": epm_adapter["maturity_status"],
            "epm_qualification_cap": epm_adapter["qualification_cap"],
            "r6_blocking_adapters": r6_blocking,
            "r6_verdict_cap": r6_verdict,
        },
        "pinned_runtime_commits": {
            "ice": ICE_RUNTIME_COMMIT,
            "ece": ECE_RUNTIME_COMMIT,
            "edi": EDI_RUNTIME_COMMIT,
        },
        "pre_handoff_observable_leak_scans": leak_scans,
        "total_observable_leaks": total_leaks,
        "total_negative_mutations_rejected": total_negatives_rejected,
        "siblings": {
            "ice": ice_res,
            "ece": ece_res,
            "edi": edi_res,
        },
        "overall_status": "PASSED_3_OF_4_SIBLING_RUNTIMES_EPM_PENDING" if all_passed else "FAILED",
        "passed": all_passed,
    }
    evidence["evidence_sha256"] = canonical_json_sha256(evidence, exclude_key="evidence_sha256")
    return evidence


def _verify_bool_map(obj: Any, expected_keys: frozenset[str]) -> bool:
    if not isinstance(obj, Mapping):
        return False
    if set(obj.keys()) != expected_keys:
        return False
    return all(obj[k] is True for k in expected_keys)


def verify_committed_interop_evidence(
    evidence_path: Path = DEFAULT_OUTPUT_PATH,
    *,
    adapters_dir: Path = ADAPTERS_DIR,
    r6_evidence_path: Path = R6_EVIDENCE_PATH,
) -> dict[str, Any]:
    """Hermetic CI verification recomputing every invariant from detailed committed fields."""
    if not evidence_path.is_file():
        return {"passed": False, "error": f"missing evidence file: {evidence_path}"}
    data = json.loads(evidence_path.read_text(encoding="utf-8"))
    expected_sha = canonical_json_sha256(data, exclude_key="evidence_sha256")
    digest_ok = isinstance(data.get("evidence_sha256"), str) and data["evidence_sha256"] == expected_sha
    pins = data.get("pinned_runtime_commits")
    pins_ok = (
        isinstance(pins, Mapping)
        and pins.get("ice") == ICE_RUNTIME_COMMIT
        and pins.get("ece") == ECE_RUNTIME_COMMIT
        and pins.get("edi") == EDI_RUNTIME_COMMIT
    )

    siblings = data.get("siblings") if isinstance(data.get("siblings"), Mapping) else {}
    ice = siblings.get("ice") if isinstance(siblings.get("ice"), Mapping) else {}
    ece = siblings.get("ece") if isinstance(siblings.get("ece"), Mapping) else {}
    edi = siblings.get("edi") if isinstance(siblings.get("edi"), Mapping) else {}
    epm_status = data.get("epm_boundary_status") if isinstance(data.get("epm_boundary_status"), Mapping) else {}

    # Recompute leak scan totals from all 3 required pre-handoff stages.
    raw_scans = data.get("pre_handoff_observable_leak_scans")
    scans_valid = (
        isinstance(raw_scans, list)
        and len(raw_scans) == 3
        and all(
            isinstance(item, Mapping)
            and _is_strict_int(item.get("scanned_artifacts"))
            and item["scanned_artifacts"] > 0
            and _is_strict_int(item.get("finding_count"))
            and item["finding_count"] == 0
            for item in raw_scans
        )
        and {str(item.get("stage")) for item in raw_scans} == {"ICE", "ECE", "EDI"}
    )
    total_leaks_ok = (
        scans_valid
        and _is_strict_int(data.get("total_observable_leaks"))
        and data["total_observable_leaks"] == sum(item["finding_count"] for item in raw_scans) == 0
    )

    # Recompute all 10 per-sibling negative mutation flags from exact expected key sets.
    ice_neg = ice.get("negative_mutations_rejected")
    ece_neg = ece.get("negative_mutations_rejected")
    edi_neg = edi.get("negative_mutations_rejected")
    negatives_ok = (
        _verify_bool_map(ice_neg, EXPECTED_ICE_NEGATIVES)
        and _verify_bool_map(ece_neg, EXPECTED_ECE_NEGATIVES)
        and _verify_bool_map(edi_neg, EXPECTED_EDI_NEGATIVES)
        and _is_strict_int(data.get("total_negative_mutations_rejected"))
        and data["total_negative_mutations_rejected"]
        == (len(EXPECTED_ICE_NEGATIVES) + len(EXPECTED_ECE_NEGATIVES) + len(EXPECTED_EDI_NEGATIVES))
        == 10
    )

    # Verify detailed ICE fields including live Mosquitto execution and retained-topic invariants.
    rec_t = ice.get("recording_transport") if isinstance(ice.get("recording_transport"), Mapping) else {}
    mosq = ice.get("live_mosquitto") if isinstance(ice.get("live_mosquitto"), Mapping) else {}
    ice_ok = (
        ice.get("passed") is True
        and ice.get("runtime_commit") == ICE_RUNTIME_COMMIT
        and _is_strict_int(ice.get("conformed_tag_count"))
        and ice["conformed_tag_count"] == 22
        and isinstance(ice.get("conversion_checks"), Mapping)
        and len(ice["conversion_checks"]) == 4
        and all(v is True for v in ice["conversion_checks"].values())
        and isinstance(ice.get("quality_checks"), Mapping)
        and len(ice["quality_checks"]) == 2
        and all(v is True for v in ice["quality_checks"].values())
        and _is_strict_int(rec_t.get("published_count"))
        and rec_t["published_count"] == 22
        and _is_strict_int(rec_t.get("unique_uns_topic_count"))
        and rec_t["unique_uns_topic_count"] == 22
        and rec_t.get("buffered_when_host_offline") is True
        and _is_strict_int(rec_t.get("flushed_on_host_online"))
        and rec_t["flushed_on_host_online"] == 1
        and rec_t.get("uns_preserved_across_historical_flush") is True
        and rec_t.get("ncmd_rebirth_bd_seq_constant") is True
        and rec_t.get("ndeath_matches_session_bd_seq") is True
        and rec_t.get("all_sparkplug_frames_valid_non_retained") is True
        and mosq.get("executed") is True
        and mosq.get("passed") is True
        and _is_strict_int(mosq.get("published_count"))
        and mosq["published_count"] == 22
        and _is_strict_int(mosq.get("unique_uns_topic_count"))
        and mosq["unique_uns_topic_count"] == 22
        and mosq.get("nbirth_bd_seqs") == [0, 1]
        and mosq.get("ndeath_bd_seqs") == [0, 1]
        and mosq.get("session_1_broker_lwt_ndeath_bd_seq") == 0
        and mosq.get("session_2_explicit_ndeath_bd_seq") == 1
        and mosq.get("late_retained_state_present") is True
        and _is_strict_int(mosq.get("late_retained_uns_count"))
        and mosq["late_retained_uns_count"] == 22
        and _is_strict_int(mosq.get("retained_sparkplug_operational_count"))
        and mosq["retained_sparkplug_operational_count"] == 0
    )

    # Verify detailed ECE cutoff rows (exact 5 expected cutoffs, all passing with 0 leaks).
    cutoff_rows = ece.get("cutoff_results")
    ece_ok = (
        ece.get("passed") is True
        and ece.get("runtime_commit") == ECE_RUNTIME_COMMIT
        and _is_strict_int(ece.get("cutoffs_evaluated"))
        and ece["cutoffs_evaluated"] == 5
        and isinstance(cutoff_rows, list)
        and len(cutoff_rows) == 5
        and {str(r.get("cutoff_slug")) for r in cutoff_rows if isinstance(r, Mapping)} == EXPECTED_ECE_CUTOFF_SLUGS
        and all(
            isinstance(r, Mapping)
            and r.get("passed") is True
            and _is_strict_int(r.get("admitted_evidence_count"))
            and r["admitted_evidence_count"] >= 2
            and r.get("claim_provenance_rate") == 1.0
            and _is_strict_int(r.get("temporal_leak_count"))
            and r["temporal_leak_count"] == 0
            and _is_strict_int(r.get("hidden_truth_leak_count"))
            and r["hidden_truth_leak_count"] == 0
            and _is_strict_int(r.get("cutoff_integrity_violation_count"))
            and r["cutoff_integrity_violation_count"] == 0
            for r in cutoff_rows
        )
    )

    # Verify detailed EDI CFG-0, revision, bitemporal, and rollback fields.
    edi_ok = (
        edi.get("passed") is True
        and edi.get("runtime_commit") == EDI_RUNTIME_COMMIT
        and _is_strict_int(edi.get("cfg0_node_count"))
        and _is_strict_int(edi.get("expected_cfg0_nodes"))
        and edi["cfg0_node_count"] == edi["expected_cfg0_nodes"] == 40
        and _is_strict_int(edi.get("cfg0_edge_count"))
        and _is_strict_int(edi.get("expected_cfg0_total_edges"))
        and edi["cfg0_edge_count"] == edi["expected_cfg0_total_edges"] == 45
        and _is_strict_int(edi.get("rev2_node_count"))
        and edi["rev2_node_count"] == 41
        and edi.get("rollback_restored_cfg0_snapshot") is True
        and edi.get("rollback_preserved_engineering_decision") is True
        and _verify_bool_map(edi.get("bitemporal_checks"), EXPECTED_EDI_BITEMPORAL_CHECKS)
    )

    # Verify adapter manifests and live R6 evidence remain consistent with EPM pending.
    adapter_boundary_ok = False
    try:
        epm_ad = json.loads((adapters_dir / "epm.adapter.json").read_text(encoding="utf-8"))
        ice_ad = json.loads((adapters_dir / "ice.adapter.json").read_text(encoding="utf-8"))
        ece_ad = json.loads((adapters_dir / "ece.adapter.json").read_text(encoding="utf-8"))
        edi_ad = json.loads((adapters_dir / "edi.adapter.json").read_text(encoding="utf-8"))
        r6_ev = json.loads(r6_evidence_path.read_text(encoding="utf-8"))
        adapter_boundary_ok = (
            epm_ad.get("maturity_status") == "PROVISIONAL_COMMIT_PIN"
            and epm_ad.get("qualification_cap") == "QUALIFIED_PROVISIONAL"
            and ice_ad.get("approved_upstream_release") == "ice-contracts-v1.2.0"
            and ece_ad.get("approved_upstream_release") == "ece-contracts-v1.0.0"
            and edi_ad.get("approved_upstream_release") == "structured-dexpi-v1.0.0"
            and r6_ev.get("qualification_verdict") == "QUALIFIED_PROVISIONAL"
            and (r6_ev.get("upstream_release_gate") or {}).get("blocking_adapters") == ["epm"]
        )
    except (OSError, json.JSONDecodeError):
        adapter_boundary_ok = False

    epm_kept_provisional = (
        epm_status.get("epm_maturity_status") == "PROVISIONAL_COMMIT_PIN"
        and epm_status.get("epm_qualification_cap") == "QUALIFIED_PROVISIONAL"
        and epm_status.get("r6_blocking_adapters") == ["epm"]
        and epm_status.get("r6_verdict_cap") == "QUALIFIED_PROVISIONAL"
    )

    checks = {
        "digest_verified": digest_ok,
        "pinned_commits_match": pins_ok,
        "adapter_boundary_preserved": adapter_boundary_ok,
        "overall_passed": data.get("passed") is True
        and data.get("overall_status") == "PASSED_3_OF_4_SIBLING_RUNTIMES_EPM_PENDING",
        "zero_observable_leaks": total_leaks_ok,
        "ten_negative_mutations_rejected": negatives_ok,
        "epm_kept_provisional": epm_kept_provisional,
        "ice_live_22_tags_and_mosquitto": ice_ok,
        "ece_live_5_cutoffs": ece_ok,
        "edi_live_m2_cfg0_and_rollback": edi_ok,
    }
    return {
        "evidence_path": str(evidence_path),
        "evidence_sha256": data.get("evidence_sha256"),
        "checks": checks,
        "passed": all(checks.values()),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run live ICE, ECE, and EDI sibling runtime interoperability checks against PPC exports."
    )
    parser.add_argument("--write", action="store_true", help="Write digest-verified evidence to --output.")
    parser.add_argument("--check", action="store_true", help="Verify committed evidence artifact hermetically.")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_PATH)
    parser.add_argument("--projects-root", type=Path, default=None)
    args = parser.parse_args(argv)

    if args.check:
        res = verify_committed_interop_evidence(args.output)
        print(json.dumps(res, indent=2, sort_keys=True))
        return 0 if res["passed"] else 1

    evidence = run_all_sibling_runtime_interop(projects_root=args.projects_root)
    if args.write:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"WP-7A sibling runtime interop: status={evidence['overall_status']} "
        f"leaks={evidence['total_observable_leaks']} "
        f"negatives_rejected={evidence['total_negative_mutations_rejected']} "
        f"sha256={evidence['evidence_sha256']}"
    )
    return 0 if evidence["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
