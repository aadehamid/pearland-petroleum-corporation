#!/usr/bin/env python3
"""OPC UA DA/Events Loopback (`asyncua`) & Sparkplug B Outage Lifecycle v2 (WM-1c, PO-15, FV10).

Observable-only runtime OT module: NEVER imports or references hidden realism priors.
Consumes observable tags from `fixtures/golden/refinery_a_ot_tags_v2.yaml` via `ot/v2_tag_contract.py`
and ISA-18.2 alarm events from `ot/alarm_manager.py`.
"""
from __future__ import annotations

import asyncio
import math
import socket
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Mapping, Sequence

from ot.alarm_manager import AlarmEvent


QUALITY_GOOD = "0x00000000"
QUALITY_UNCERTAIN = "0x40000000"
QUALITY_BAD = "0x80000000"
VALID_QUALITY_CODES = frozenset({QUALITY_GOOD, QUALITY_UNCERTAIN, QUALITY_BAD})


@dataclass(frozen=True)
class SparkplugV2Frame:
    """Sparkplug B v3.0 session frame with explicit NBIRTH/DBIRTH/DDATA/DDEATH/NDEATH lifecycle."""

    frame_index: int
    message_type: str  # NBIRTH | DBIRTH | DDATA | DDEATH | NDEATH
    group_id: str
    node_id: str
    device_id: str | None
    bd_seq: int
    seq: int | None  # None for NDEATH (LWT), 0 for NBIRTH, 0..255 mod 256 for others
    tag_id: str | None
    value: float | None
    quality_code: str | None
    effective_at_s: float
    published_at_s: float


class SparkplugBOutagePublisherV2:
    """Deterministic Sparkplug B v3.0 publisher enforcing PO-15 / FV10 lifecycle invariants.

    Invariants enforced:
    1. Every online session opens with `NBIRTH` (`seq=0`, `bdSeq in 0..255`), followed by `DBIRTH`
       for EVERY tag before any `DDATA` is emitted for that tag in the session.
    2. `seq` increments modulo 256 (`(seq + 1) % 256`) for every online packet (`DBIRTH`, `DDATA`, `DDEATH`).
    3. Broker disconnect / outage emits `NDEATH` with `bdSeq=k` matching the active `NBIRTH`; the next
       reconnect increments `bdSeq` modulo 256 (`(k + 1) % 256`) and resets `seq = 0` on the new `NBIRTH`.
    4. While disconnected, NO frames are published and NO synthetic values are fabricated for tags
       that did not receive a real observation.
    5. `QUALITY_BAD` and `QUALITY_UNCERTAIN` samples ALWAYS bypass deadband suppression.
    6. Only registered quality codes (`0x00000000`, `0x40000000`, `0x80000000`) are emitted, and
       per-tag `effective_at_s` timestamps are strictly non-decreasing.
    """

    def __init__(self, v2_tag_contract: Mapping[str, Any], node_id: str = "EON-REF-A") -> None:
        self.group_id = str(v2_tag_contract.get("sparkplug_group_id", "PPC_SITE_REF_A"))
        self.node_id = str(node_id)
        self.tags_by_id: dict[str, dict[str, Any]] = {}
        self.devices: dict[str, list[str]] = {}
        for t in v2_tag_contract.get("tags", []):
            tid = str(t["tag_id"])
            if tid in self.tags_by_id:
                raise ValueError(f"Duplicate tag_id {tid!r}")
            eq_id = str(t["equipment_id"])
            lo, hi = Decimal(str(t["eu_range"][0])), Decimal(str(t["eu_range"][1]))
            db = (hi - lo) * Decimal(str(t["deadband_pct"])) / Decimal("100")
            self.tags_by_id[tid] = {**dict(t), "deadband_eu": float(db)}
            self.devices.setdefault(eq_id, []).append(tid)

        self.online: bool = False
        self.bd_seq: int = -1
        self.seq: int = 0
        self._active_devices: set[str] = set()
        self._birthed_tags: set[str] = set()
        self._last_published: dict[str, tuple[float, str]] = {}
        self._last_effective_s: dict[str, float] = {}
        self._latest_real_sample: dict[str, tuple[float, str, float]] = {}
        self._observed_samples: set[tuple[str, float, str, float]] = set()
        self._frames: list[SparkplugV2Frame] = []

    @property
    def frames(self) -> list[SparkplugV2Frame]:
        return list(self._frames)

    @property
    def observed_samples(self) -> set[tuple[str, float, str, float]]:
        return set(self._observed_samples)

    def _append(
        self,
        message_type: str,
        device_id: str | None,
        seq: int | None,
        tag_id: str | None,
        value: float | None,
        quality_code: str | None,
        effective_at_s: float,
        published_at_s: float,
    ) -> SparkplugV2Frame:
        frame = SparkplugV2Frame(
            frame_index=len(self._frames),
            message_type=message_type,
            group_id=self.group_id,
            node_id=self.node_id,
            device_id=device_id,
            bd_seq=self.bd_seq,
            seq=seq,
            tag_id=tag_id,
            value=value,
            quality_code=quality_code,
            effective_at_s=float(effective_at_s),
            published_at_s=float(published_at_s),
        )
        self._frames.append(frame)
        return frame

    def connect(self, now_s: float) -> list[SparkplugV2Frame]:
        """Bring node online: increment bdSeq mod 256, emit NBIRTH(seq=0), and DBIRTH ONLY for observed tags."""
        if self.online:
            return []
        self.online = True
        self.bd_seq = 0 if self.bd_seq < 0 else (self.bd_seq + 1) % 256
        self.seq = 0
        self._active_devices.clear()
        self._birthed_tags.clear()
        self._last_published.clear()

        emitted: list[SparkplugV2Frame] = [
            self._append("NBIRTH", None, 0, None, None, None, now_s, now_s)
        ]

        # Publish DBIRTH per device using ONLY real observed samples (never invent missing tags!)
        for eq_id in sorted(self.devices):
            real_tags = [tid for tid in self.devices[eq_id] if tid in self._latest_real_sample]
            if not real_tags:
                continue
            self._active_devices.add(eq_id)
            for tid in real_tags:
                val, qual, eff_s = self._latest_real_sample[tid]
                self.seq = (self.seq + 1) % 256
                emitted.append(self._append("DBIRTH", eq_id, self.seq, tid, val, qual, eff_s, now_s))
                self._birthed_tags.add(tid)
                self._last_published[tid] = (val, qual)
        return emitted

    def disconnect_outage(self, now_s: float, emit_ddeath: bool = False) -> list[SparkplugV2Frame]:
        """Simulate broker/network outage: optionally emit DDEATH per active device, then NDEATH(bdSeq=k)."""
        if not self.online:
            return []
        emitted: list[SparkplugV2Frame] = []
        if emit_ddeath:
            for eq_id in sorted(self._active_devices):
                self.seq = (self.seq + 1) % 256
                emitted.append(self._append("DDEATH", eq_id, self.seq, None, None, QUALITY_BAD, now_s, now_s))
        self.online = False
        self._active_devices.clear()
        self._birthed_tags.clear()
        emitted.append(self._append("NDEATH", None, None, None, None, None, now_s, now_s))
        return emitted

    def publish_sample(
        self,
        tag_id: str,
        value: float,
        quality_code: str,
        effective_at_s: float,
        published_at_s: float | None = None,
    ) -> list[SparkplugV2Frame]:
        """Ingest a real tag observation. Buffers latest real value during outage without publishing."""
        if tag_id not in self.tags_by_id:
            raise ValueError(f"Unregistered v2 tag_id: {tag_id!r}")
        if quality_code not in VALID_QUALITY_CODES:
            raise ValueError(f"Unsupported quality_code: {quality_code!r}")
        fval = float(value)
        if not math.isfinite(fval):
            raise ValueError(f"Non-finite value on {tag_id}: {value!r}")

        eff = float(effective_at_s)
        pub = float(published_at_s if published_at_s is not None else eff)
        prev_eff = self._last_effective_s.get(tag_id)
        if prev_eff is not None and eff < prev_eff:
            raise ValueError(f"Non-monotonic timestamp for {tag_id}: {eff} < {prev_eff}")
        self._last_effective_s[tag_id] = eff
        self._latest_real_sample[tag_id] = (fval, quality_code, eff)
        self._observed_samples.add((tag_id, fval, quality_code, eff))

        if not self.online:
            return []

        tag_cfg = self.tags_by_id[tag_id]
        eq_id = str(tag_cfg["equipment_id"])
        emitted: list[SparkplugV2Frame] = []

        # PO-15: EVERY tag MUST receive DBIRTH in the active session before any DDATA for that tag
        if tag_id not in self._birthed_tags:
            self._active_devices.add(eq_id)
            self._birthed_tags.add(tag_id)
            self.seq = (self.seq + 1) % 256
            emitted.append(self._append("DBIRTH", eq_id, self.seq, tag_id, fval, quality_code, eff, pub))
            self._last_published[tag_id] = (fval, quality_code)
            return emitted

        # Deadband check: Bad and Uncertain quality ALWAYS bypass deadband!
        prev = self._last_published.get(tag_id)
        bypass = quality_code != QUALITY_GOOD
        if prev is not None and not bypass:
            prev_val, prev_qual = prev
            if prev_qual == QUALITY_GOOD and abs(fval - prev_val) <= float(tag_cfg["deadband_eu"]) + 1e-12:
                return []

        self.seq = (self.seq + 1) % 256
        emitted.append(self._append("DDATA", eq_id, self.seq, tag_id, fval, quality_code, eff, pub))
        self._last_published[tag_id] = (fval, quality_code)
        return emitted


def verify_sparkplug_trace(
    frames: Sequence[SparkplugV2Frame],
    observed_samples: set[tuple[str, float, str, float]] | None = None,
    observed_tags: set[str] | None = None,
) -> dict[str, Any]:
    """Independent PO-15 / FV10 trace verifier checking every registered Sparkplug B property."""
    violations: list[str] = []
    online = False
    current_bd_seq: int | None = None
    expected_next_bd_seq = 0
    last_seq: int | None = None
    birthed_tags: set[str] = set()
    device_tags: dict[str, set[str]] = {}
    last_tag_eff: dict[str, float] = {}

    for f in frames:
        if not (0 <= f.bd_seq <= 255):
            violations.append(f"frame {f.frame_index}: bd_seq={f.bd_seq} outside 0..255")
        if f.quality_code is not None and f.quality_code not in VALID_QUALITY_CODES:
            violations.append(f"frame {f.frame_index}: invalid quality_code {f.quality_code!r}")

        if f.message_type == "NBIRTH":
            if online:
                violations.append(f"frame {f.frame_index}: NBIRTH while already online")
            if f.seq != 0:
                violations.append(f"frame {f.frame_index}: NBIRTH seq={f.seq} != 0")
            if f.bd_seq != expected_next_bd_seq:
                violations.append(f"frame {f.frame_index}: NBIRTH bd_seq={f.bd_seq} != expected {expected_next_bd_seq}")
            online = True
            current_bd_seq = f.bd_seq
            last_seq = 0
            birthed_tags.clear()
            device_tags.clear()
        elif f.message_type == "NDEATH":
            if not online:
                violations.append(f"frame {f.frame_index}: NDEATH while offline")
            if f.bd_seq != current_bd_seq:
                violations.append(f"frame {f.frame_index}: NDEATH bd_seq={f.bd_seq} != active NBIRTH bd_seq={current_bd_seq}")
            online = False
            expected_next_bd_seq = ((current_bd_seq + 1) % 256) if current_bd_seq is not None else expected_next_bd_seq
            birthed_tags.clear()
            device_tags.clear()
            last_seq = None
        elif f.message_type in ("DBIRTH", "DDATA", "DDEATH"):
            if not online:
                violations.append(f"frame {f.frame_index}: {f.message_type} emitted while offline")
            if f.bd_seq != current_bd_seq:
                violations.append(f"frame {f.frame_index}: {f.message_type} bd_seq={f.bd_seq} != {current_bd_seq}")
            if last_seq is not None:
                exp_seq = (last_seq + 1) % 256
                if f.seq != exp_seq:
                    violations.append(f"frame {f.frame_index}: {f.message_type} seq={f.seq} != expected {exp_seq}")
            last_seq = f.seq
            if f.message_type == "DBIRTH":
                if f.tag_id is None:
                    violations.append(f"frame {f.frame_index}: DBIRTH missing tag_id")
                else:
                    birthed_tags.add(f.tag_id)
                    if f.device_id is not None:
                        device_tags.setdefault(f.device_id, set()).add(f.tag_id)
            elif f.message_type == "DDATA":
                if f.tag_id is None or f.tag_id not in birthed_tags:
                    violations.append(f"frame {f.frame_index}: DDATA for tag {f.tag_id!r} without prior DBIRTH in session")
            elif f.message_type == "DDEATH" and f.device_id is not None:
                for tid in device_tags.pop(f.device_id, set()):
                    birthed_tags.discard(tid)
        else:
            violations.append(f"frame {f.frame_index}: unknown message_type {f.message_type!r}")

        if f.tag_id is not None:
            if observed_tags is not None and f.tag_id not in observed_tags:
                violations.append(f"frame {f.frame_index}: invented observation for unobserved tag {f.tag_id}")
            if observed_samples is not None:
                tup = (f.tag_id, float(f.value) if f.value is not None else math.nan, str(f.quality_code), float(f.effective_at_s))
                if tup not in observed_samples:
                    violations.append(f"frame {f.frame_index}: invented or altered sample payload {tup} on {f.message_type}")
            prev_t = last_tag_eff.get(f.tag_id)
            if prev_t is not None and f.effective_at_s < prev_t:
                violations.append(f"frame {f.frame_index}: non-decreasing timestamp violated on {f.tag_id}")
            last_tag_eff[f.tag_id] = f.effective_at_s

    return {
        "passed": len(violations) == 0,
        "frame_count": len(frames),
        "violations": violations,
    }


def _status_code_from_quality(quality_code: str):
    from asyncua import ua

    if quality_code == QUALITY_GOOD:
        return ua.StatusCode(ua.StatusCodes.Good)
    if quality_code == QUALITY_UNCERTAIN:
        return ua.StatusCode(ua.StatusCodes.Uncertain)
    return ua.StatusCode(ua.StatusCodes.BadSensorFailure)


class RefineryOpcUaLoopbackServer:
    """Localhost `asyncua` OPC UA Data Access + custom Alarm Event loopback server for Refinery A v2 tags.

    Note: exposes custom `BaseEventType` alarm notifications for WM-1c integration smoke checks
    (full OPC UA Part 9 Condition/Acknowledge methods are out of scope for WM-1c). Unwritten tags
    report `BadWaitingForInitialData` so no unobserved default values are ever presented as `Good`.
    """

    def __init__(self, v2_tag_contract: Mapping[str, Any], host: str = "127.0.0.1", port: int = 0) -> None:
        self.v2_tag_contract = v2_tag_contract
        self.namespace_uri = str(v2_tag_contract.get("opcua_namespace", "urn:ppc:refinery-a:ot"))
        self.host = host
        if port == 0:
            with socket.socket() as sock:
                sock.bind((host, 0))
                port = int(sock.getsockname()[1])
        self.port = int(port)
        self.endpoint_url = f"opc.tcp://{self.host}:{self.port}/ppc/refinery-a/ot/"
        self._server = None
        self._ns_idx: int = 0
        self._tag_nodes: dict[str, Any] = {}
        self._alarm_event_gen: Any = None

    async def __aenter__(self) -> "RefineryOpcUaLoopbackServer":
        from asyncua import Server, ua

        srv = Server()
        await srv.init()
        srv.set_endpoint(self.endpoint_url)
        srv.set_server_name("Pearland Refinery A OT OPC UA Server v2")
        self._ns_idx = await srv.register_namespace(self.namespace_uri)

        folder = await srv.nodes.objects.add_folder(self._ns_idx, "RefineryA_OT_Tags")
        for tag in self.v2_tag_contract.get("tags", []):
            tid = str(tag["tag_id"])
            node = await folder.add_variable_with_id(
                ua.NodeId(tid, self._ns_idx),
                ua.QualifiedName.from_string(tid),
                ua.Variant(0.0, ua.VariantType.Double),
            )
            # Mark unwritten tag as BadWaitingForInitialData (never present unobserved mid-range as Good!)
            await node.write_data_value(
                ua.DataValue(
                    Value=ua.Variant(0.0, ua.VariantType.Double),
                    StatusCode=ua.StatusCode(ua.StatusCodes.BadWaitingForInitialData),
                )
            )
            await node.set_writable(False)
            self._tag_nodes[tid] = node

        etype = await srv.create_custom_event_type(
            self._ns_idx,
            "RefineryAlarmConditionEvent",
            ua.NodeIds.BaseEventType,
            [
                ("AlarmId", ua.VariantType.String),
                ("TagId", ua.VariantType.String),
                ("ConsoleId", ua.VariantType.String),
                ("Priority", ua.VariantType.String),
                ("AlarmEventKind", ua.VariantType.String),
            ],
        )
        self._alarm_event_gen = await srv.get_event_generator(etype.nodeid)
        self._server = srv
        await srv.start()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self._server is not None:
            await self._server.stop()
            self._server = None

    async def write_tag(
        self,
        tag_id: str,
        value: float,
        quality_code: str = QUALITY_GOOD,
        source_timestamp_utc: datetime | None = None,
    ) -> None:
        from asyncua import ua

        node = self._tag_nodes[tag_id]
        src_ts = source_timestamp_utc or datetime.now(timezone.utc)
        if src_ts.tzinfo is None:
            src_ts = src_ts.replace(tzinfo=timezone.utc)
        dv = ua.DataValue(
            Value=ua.Variant(float(value), ua.VariantType.Double),
            StatusCode=_status_code_from_quality(quality_code),
            SourceTimestamp=src_ts,
        )
        await node.write_data_value(dv)

    async def trigger_alarm_event(self, event: AlarmEvent) -> None:
        if self._alarm_event_gen is None:
            return
        sev_map = {"LOW": 250, "MEDIUM": 500, "HIGH": 900}
        self._alarm_event_gen.event.Severity = sev_map.get(event.priority, 250)
        self._alarm_event_gen.event.Message = _localized_text(
            f"{event.alarm_id} {event.event_type} on {event.tag_id} ({event.to_state})"
        )
        self._alarm_event_gen.event.AlarmId = event.alarm_id
        self._alarm_event_gen.event.TagId = event.tag_id
        self._alarm_event_gen.event.ConsoleId = event.console_id
        self._alarm_event_gen.event.Priority = event.priority
        self._alarm_event_gen.event.AlarmEventKind = event.event_type
        await self._alarm_event_gen.trigger()


def _localized_text(msg: str):
    from asyncua import ua

    return ua.LocalizedText(msg)


async def run_opcua_da_and_ac_loopback(
    v2_tag_contract: Mapping[str, Any],
    tag_updates: Sequence[tuple[str, float, str, datetime | None]],
    alarm_events: Sequence[AlarmEvent],
    unwritten_probe_tag: str | None = None,
) -> dict[str, Any]:
    """Execute a live localhost `asyncua` OPC UA DA + Event loopback check and return observed reads + events."""
    from asyncua import Client, ua

    received_events: list[dict[str, Any]] = []
    expected_event_count = len(alarm_events)
    all_events_arrived = asyncio.Event()
    if expected_event_count == 0:
        all_events_arrived.set()

    class _EventHandler:
        def event_notification(self, event):
            received_events.append(
                {
                    "alarm_id": getattr(event, "AlarmId", None),
                    "tag_id": getattr(event, "TagId", None),
                    "console_id": getattr(event, "ConsoleId", None),
                    "priority": getattr(event, "Priority", None),
                    "event_type": getattr(event, "AlarmEventKind", None),
                    "severity": int(getattr(event, "Severity", 0)),
                }
            )
            if len(received_events) >= expected_event_count:
                all_events_arrived.set()

    async with RefineryOpcUaLoopbackServer(v2_tag_contract) as srv:
        for item in tag_updates:
            tid, val, qual = item[0], item[1], item[2]
            src_ts = item[3] if len(item) > 3 else None
            await srv.write_tag(tid, val, qual, source_timestamp_utc=src_ts)

        async with Client(srv.endpoint_url) as client:
            ns_idx = await client.get_namespace_index(srv.namespace_uri)
            sub = await client.create_subscription(50, _EventHandler())
            etype_node = await client.nodes.base_event_type.get_child_from_string(
                f"{ns_idx}:RefineryAlarmConditionEvent"
            )
            handle = await sub.subscribe_events(client.nodes.server.nodeid, [etype_node.nodeid])

            for aev in alarm_events:
                await srv.trigger_alarm_event(aev)
            try:
                await asyncio.wait_for(all_events_arrived.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                pass

            reads: dict[str, dict[str, Any]] = {}
            probe_tags = [item[0] for item in tag_updates]
            if unwritten_probe_tag is not None:
                probe_tags.append(unwritten_probe_tag)
            for tid in probe_tags:
                node = client.get_node(ua.NodeId(tid, ns_idx))
                dv = await node.read_data_value(raise_on_bad_status=False)
                reads[tid] = {
                    "value": None if (dv.Value is None or dv.Value.Value is None) else float(dv.Value.Value),
                    "is_good": bool(dv.StatusCode.is_good()),
                    "is_bad": bool(dv.StatusCode.is_bad()),
                    "status_name": str(dv.StatusCode.name),
                    "source_timestamp_utc": (
                        dv.SourceTimestamp.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")
                        if dv.SourceTimestamp is not None
                        else None
                    ),
                }

            await sub.unsubscribe(handle)
            await sub.delete()

    return {
        "endpoint_url": srv.endpoint_url,
        "namespace_uri": srv.namespace_uri,
        "node_count": len(v2_tag_contract.get("tags", [])),
        "reads": reads,
        "alarm_events_received": received_events,
    }
