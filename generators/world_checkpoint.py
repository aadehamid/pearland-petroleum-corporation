"""Versioned, lossless local checkpoints for the single-writer PPC world kernel."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any, Mapping

import numpy as np

from generators import equations as eq
from generators.equations import require_quantity as quantity


def canonical(value: Any) -> bytes:
    """Keep the shortest round-tripping decimal for each finite Python float."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def utc(value: datetime) -> None:
    if (type(value) is not datetime or value.utcoffset() != timedelta(0)
            or value.tzinfo.utcoffset(None) != timedelta(0) or value.fold):
        raise ValueError("Expected an unambiguous UTC instant")


def identity(value: str) -> str:
    if type(value) is not str or not value or value != value.strip():
        raise ValueError("Expected a nonempty, unpadded identity")
    # JSON encodes a pair of surrogate code points and one supplementary
    # character identically. Accept only Unicode scalar values.
    value.encode("utf-8")
    return value


def validate_config(step: int, fixture: bool) -> None:
    if type(step) is not int or step <= 0 or type(fixture) is not bool:
        raise ValueError("Invalid clock or fixture flag")


@dataclass
class TankState:
    tank_id: str
    min_bbl: float
    max_bbl: float
    sg_60_60: float
    mass_kg: float
    inflow_kg_s: float = 0.0
    outflow_kg_s: float = 0.0
    loss_kg_s: float = 0.0

    @property
    def min_mass_kg(self) -> float:
        return eq.volume_bbl_to_mass_kg(self.min_bbl, self.sg_60_60)

    @property
    def max_mass_kg(self) -> float:
        return eq.volume_bbl_to_mass_kg(self.max_bbl, self.sg_60_60)

    @property
    def volume_bbl(self) -> float:
        return eq.mass_kg_to_volume_bbl(self.mass_kg, self.sg_60_60)


# W2-02 (WORLD-002 §3.2): physical restrictions always execute before discretionary requests at the same instant
EVENT_ORDER_PRIORITY: dict[str, int] = {
    "HCU_COMPRESSOR_DERATE": 0,
    "SMR_TURNDOWN": 0,
    "TANK_FLOW_SCHEDULE": 0,
    "HCU_FEED_SETPOINT": 1,
}


@dataclass
class WorldEvent:
    event_id: str
    effective_at_utc: datetime
    event_type: str
    payload: dict[str, Any]
    provenance_class: str = "SCENARIO_ASSUMPTION"

    @property
    def priority(self) -> int:
        return EVENT_ORDER_PRIORITY[self.event_type]

    def payload_digest(self) -> str:
        return digest(self.payload)

    def request(self, branch: str) -> dict[str, Any]:
        return {**asdict(self), "effective_at_utc": self.effective_at_utc.isoformat(),
                "branch_id": branch, "priority": self.priority}

    def validate(self, tanks: Mapping[str, TankState]) -> None:
        identity(self.event_id)
        if self.provenance_class not in ("OBSERVED", "DERIVED", "ESTIMATED", "SYNTHETIC", "SCENARIO_ASSUMPTION"):
            raise ValueError("Unknown event provenance class")
        utc(self.effective_at_utc)
        p = self.payload
        if type(p) is not dict or identity(self.event_type) not in EVENT_ORDER_PRIORITY:
            raise ValueError("Unknown event or invalid payload")
        if self.event_type == "HCU_COMPRESSOR_DERATE":
            keys = {"compressor_circ_fraction"}
            if not 0 < quantity(p.get("compressor_circ_fraction")) <= 1:
                raise eq.OutOfEnvelopeError("Invalid compressor fraction")
        elif self.event_type == "HCU_FEED_SETPOINT":
            keys = {"requested_feed_bbl_per_day"}
            quantity(p.get("requested_feed_bbl_per_day"), "feed rate")
        elif self.event_type == "SMR_TURNDOWN":
            keys = {"smr_h2_t_per_day", "instant_boundary_fixture"}
            if not 54 <= quantity(p.get("smr_h2_t_per_day")) <= 120:
                raise eq.OutOfEnvelopeError("SMR target outside [54, 120]")
            if type(p.get("instant_boundary_fixture", False)) is not bool:
                raise ValueError("Expected a boolean boundary flag")
        else:
            keys = {"tank_id", "inflow_kg_s", "outflow_kg_s", "loss_kg_s"}
            if identity(p.get("tank_id")) not in tanks:
                raise ValueError("Unknown scheduled tank")
            for key in keys - {"tank_id"}:
                quantity(p.get(key, 0))
        if p.keys() - keys:
            raise ValueError("Unknown field in world event")


@dataclass
class WorldState:
    world_version: str
    branch_id: str
    root_seed: int
    current_time_utc: datetime
    state_revision: int = 0
    hcu_planned_feed_bbl_per_day: float = 36000.0
    hcu_mech_cap_bbl_per_day: float = 40000.0
    hcu_compressor_circ_fraction: float = 1.0
    hcu_condition: str = "NORMAL"
    hcu_running: bool = True
    smr_h2_t_per_day: float = 107.0
    smr_target_h2_t_per_day: float | None = None
    reformer_h2_t_per_day: float = 73.0
    nht_h2_draw_t_per_day: float = 5.0
    fcc_hds_h2_draw_t_per_day: float = 5.0
    h2_header_loss_t_per_day: float = 5.0
    dht_committed_h2_t_per_day: float = 40.0
    hcu_cumulative_processed_bbl: float = 0.0
    hcu_cumulative_processed_t: float = 0.0
    tanks: dict[str, TankState] = field(default_factory=dict)
    applied_events: dict[str, str] = field(default_factory=dict)  # event_id -> scoped request digest
    rejected_events: dict[str, dict[str, Any]] = field(default_factory=dict)  # event_id -> rejection detail
    history: list[dict[str, Any]] = field(default_factory=list)
    stream_positions: dict[str, int] = field(default_factory=dict)
    lineage: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.smr_target_h2_t_per_day is None:
            self.smr_target_h2_t_per_day = self.smr_h2_t_per_day

    def wire(self) -> dict[str, Any]:
        return {**asdict(self), "current_time_utc": self.current_time_utc.isoformat()}

    def digest(self) -> str:
        # Physical equality alone never authorizes a restore. The envelope also
        # commits to branch and lineage, even before a child takes its first action.
        data = self.wire()
        del data["branch_id"], data["lineage"]
        return digest(data)

    def validate(self) -> None:
        identity(self.world_version)
        identity(self.branch_id)
        utc(self.current_time_utc)
        maps = (self.stream_positions, self.tanks, self.applied_events, self.rejected_events)
        if type(self.history) is not list or type(self.lineage) is not list or any(type(m) is not dict for m in maps):
            raise ValueError("Invalid state collections")
        # JSON turns keys such as 1 and True into strings. Validate keys
        # before hashing so a rejected ID still blocks its next use.
        for mapping in maps:
            for key in mapping:
                identity(key)
        for position in self.stream_positions.values():
            if type(position) is not int or not 0 <= position < 2**128:
                raise ValueError("Invalid PCG64 stream position")
        if type(self.root_seed) is not int or self.root_seed < 0 or type(self.state_revision) is not int:
            raise ValueError("Invalid seed or revision")
        if type(self.hcu_running) is not bool or self.hcu_condition not in ("NORMAL", "DERATED"):
            raise ValueError("Invalid HCU state")
        if not 0 < quantity(self.hcu_compressor_circ_fraction) <= 1:
            raise eq.OutOfEnvelopeError("Invalid compressor limit")
        for rate in (self.smr_h2_t_per_day, self.smr_target_h2_t_per_day):
            if not 54 <= quantity(rate) <= 120:
                raise eq.OutOfEnvelopeError("SMR rate outside [54, 120]")
        for value in (
            self.hcu_planned_feed_bbl_per_day, self.hcu_mech_cap_bbl_per_day,
            self.reformer_h2_t_per_day, self.nht_h2_draw_t_per_day, self.fcc_hds_h2_draw_t_per_day,
            self.h2_header_loss_t_per_day, self.dht_committed_h2_t_per_day,
            self.hcu_cumulative_processed_bbl, self.hcu_cumulative_processed_t,
        ):
            quantity(value)
        for key, tank in self.tanks.items():
            if type(tank) is not TankState or key != identity(tank.tank_id):
                raise ValueError("Tank key and identity differ")
            for value in (tank.min_bbl, tank.max_bbl, tank.sg_60_60, tank.mass_kg,
                          tank.inflow_kg_s, tank.outflow_kg_s, tank.loss_kg_s):
                quantity(value)
            if (tank.sg_60_60 <= 0 or tank.min_bbl >= tank.max_bbl or not math.isfinite(tank.max_mass_kg)
                    or not tank.min_mass_kg <= tank.mass_kg <= tank.max_mass_kg):
                raise eq.OutOfEnvelopeError("Tank mass or bounds outside the model domain")
        try:
            self._validate_history()
        except (TypeError, KeyError, AttributeError, OverflowError) as exc:
            raise ValueError("Malformed history or lineage") from exc

    def order_key(self, event: WorldEvent) -> tuple[datetime, int, str]:
        # A correction has a fresh ID but occupies the original input's slot.
        # Changing the spelling must never move it past a simultaneous peer.
        slot = event.event_id
        for link in self.lineage:
            if "restatement" in link:
                note = link["restatement"]
                if event.event_id == note["original_id"]:
                    raise ValueError("Cannot reuse a superseded input ID")
                if event.event_id == note["correction_id"]:
                    slot = note["original_id"]
        return event.effective_at_utc, event.priority, slot

    def _validate_history(self) -> None:
        branches = {self.branch_id}
        origins = []
        corrections = {}
        superseded = set()
        prior_release = None
        for index, link in enumerate(self.lineage):
            branch = identity(link["branch"])
            child = self.lineage[index + 1]["branch"] if index + 1 < len(self.lineage) else self.branch_id
            length = link["history_length"]
            if type(link) is not dict or link.keys() - {"branch", "checkpoint", "history_length", "history_digest", "restatement"}:
                raise ValueError("Unexpected checkpoint lineage field")
            if (branch in branches or not re.fullmatch("[0-9a-f]{64}", link["checkpoint"])
                    or type(length) is not int or not len(origins) <= length <= len(self.history)
                    or link["history_digest"] != digest(self.history[:length])):
                raise ValueError("Invalid parent checkpoint or inherited history")
            if "restatement" in link:
                note = link["restatement"]
                if type(note) is not dict or note.keys() != {
                    "original_id", "correction_id", "effective_from", "through", "reason",
                    "superseded_checkpoint", "superseded_release", "release",
                }:
                    raise ValueError("Unexpected restatement fields")
                key = identity(note["correction_id"])
                start, end = (datetime.fromisoformat(note[k]) for k in ("effective_from", "through"))
                utc(start)
                utc(end)
                identity(note["reason"])
                old = identity(note["superseded_release"])
                if (not start < end <= self.current_time_utc or identity(note["original_id"]) == key
                        or key in corrections or note["release"] != child or old in superseded or old in branches
                        or (prior_release is not None and old != prior_release)
                        or not re.fullmatch("[0-9a-f]{64}", note["superseded_checkpoint"])):
                    raise ValueError("Invalid restatement")
                corrections[key] = note
                superseded.add(old)
                prior_release = child
            else:
                # An ordinary scenario fork can be released under its own name.
                prior_release = None
            if child in superseded:
                raise ValueError("Cannot reuse a superseded release")
            branches.add(branch)
            origins.extend([branch] * (length - len(origins)))
        origins.extend([self.branch_id] * (len(self.history) - len(origins)))

        outcome_fields = {"request", "event_id", "effective_at_utc", "event_type", "status"}
        applied, rejected = {}, {}
        last = None
        for result, origin in zip(self.history, origins, strict=True):
            request = result["request"]
            event = event_from_wire(request)
            event.validate(self.tanks)
            if (type(result) is not dict or canonical(request) != canonical(event.request(origin))
                    or any(result[k] != request[k] for k in ("event_id", "event_type", "effective_at_utc"))):
                raise ValueError("Inconsistent event identity")
            if event.event_id in applied or event.event_id in rejected or event.effective_at_utc > self.current_time_utc:
                raise ValueError("Duplicate or future outcome")
            note = corrections.pop(event.event_id, None)
            if note and (note["release"] != origin or note["effective_from"] != request["effective_at_utc"]):
                raise ValueError("Correction and restatement disagree")
            key = self.order_key(event)
            if last and key <= last:
                raise ValueError("Unordered history")
            last = key
            if result["status"] == "APPLIED":
                if result.keys() != outcome_fields | {"state_revision"}:
                    raise ValueError("Unexpected applied event fields")
                applied[event.event_id] = digest(request)
                if type(result["state_revision"]) is not int or result["state_revision"] != len(applied):
                    raise ValueError("Unexpected revision in history")
            elif result["status"] == "INFEASIBLE":
                if result.keys() != outcome_fields | {
                    "requested_bbl_per_day", "max_permitted_bbl_per_day", "binding_constraint",
                }:
                    raise ValueError("Unexpected rejected event fields")
                rate = quantity(result["requested_bbl_per_day"])
                cap = quantity(result["max_permitted_bbl_per_day"])
                if (event.event_type != "HCU_FEED_SETPOINT" or rate != event.payload["requested_feed_bbl_per_day"]
                        or rate <= cap or result["binding_constraint"] not in (
                            "mechanical_cap", "compressor_circulation_cap", "quench_thermal_cap", "shared_h2_cap"
                        )):
                    raise ValueError("Invalid infeasible outcome")
                rejected[event.event_id] = result
            else:
                raise ValueError("Unknown outcome")
        if corrections:
            raise ValueError("Restatement has no correction in history")
        if applied != self.applied_events or canonical(rejected) != canonical(self.rejected_events) or len(applied) != self.state_revision:
            raise ValueError("History and outcome maps differ")


def event_from_wire(record: Mapping[str, Any]) -> WorldEvent:
    return WorldEvent(record["event_id"], datetime.fromisoformat(record["effective_at_utc"]),
                      record["event_type"], record["payload"], record["provenance_class"])


# A single local runtime owns each run. Never silently replay under a different
# transition function, numerical dependency, ordering rule or seed derivation.
_MODEL = {
    name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
    for name in ("world_checkpoint.py", "world_kernel.py", "equations.py")
}


def checkpoint_metadata(state: WorldState, pending: list[WorldEvent], step: int, fixture: bool) -> dict[str, Any]:
    state.validate()
    validate_config(step, fixture)
    seen = set(state.applied_events) | set(state.rejected_events)
    frontier = state.order_key(event_from_wire(state.history[-1]["request"])) if state.history else None
    for event in pending:
        event.validate(state.tanks)
        if event.event_id in seen or event.effective_at_utc < state.current_time_utc:
            raise ValueError("Duplicate or late pending input")
        key = state.order_key(event)
        if frontier and key <= frontier:
            raise ValueError("Pending event precedes the committed frontier")
        seen.add(event.event_id)
        frontier = key
    envelope = {
        "schema": "ppc-local-cut/2",
        "model": dict(_MODEL),
        "provenance_class": "SYNTHETIC",
        "branch_id": state.branch_id,
        "lineage_digest": digest(state.lineage),
        "state_digest": state.digest(),
        "scheduled_digest": digest([e.request(state.branch_id) for e in pending]),
        "ordering": dict(EVENT_ORDER_PRIORITY),
        "random": {"generator": "PCG64", "numpy": np.__version__, "derivation": "sha256(seed:key)[:16]"},
        "step_seconds": step,
        "fixture_mode": fixture,
    }
    return {**envelope, "checkpoint_digest": digest(envelope)}


def encode(checkpoint: Mapping[str, Any]) -> bytes:
    state = checkpoint["state"]
    return canonical({**checkpoint, "state": state.wire(),
                      "scheduled": [e.request(state.branch_id) for e in checkpoint["scheduled"]]})


def decode(data: bytes) -> dict[str, Any]:
    """Reject duplicate fields, omitted defaults, rounded clock text and unknown wire forms."""
    try:
        record = json.loads(data)
        state = record["state"]
        state["current_time_utc"] = datetime.fromisoformat(state["current_time_utc"])
        state["tanks"] = {k: TankState(**v) for k, v in state["tanks"].items()}
        record["state"] = WorldState(**state)
        record["scheduled"] = [event_from_wire(entry) for entry in record["scheduled"]]
        if encode(record) != data:
            raise ValueError("Noncanonical checkpoint bytes")
        return record
    except (TypeError, AttributeError, KeyError, OverflowError) as exc:
        raise ValueError("Malformed checkpoint data") from exc
