"""One Branch of PPC World Model v2: the kernel, its companions, the master clock and the checkpoint.

Decision: ADR-0094. Property ID: ``WM2-RUN-01``.

The kernel files are frozen, so everything here stands beside the kernel:

* ``BranchRuntime`` holds the kernel and the companions of one Branch. The kernel is the
  master clock. ``advance_to`` stops at the earliest of the target, the next world event, the
  next grid point of the tier, the next queue event, the next control interval and the next
  change of tier, and it moves the kernel and the queue to that instant together.
* Every random draw goes through ``draw_uniform``, which is the draw of the kernel.
* Each companion has one writing domain. Another domain reaches it only through a command.
* A journal entry and its outbox row exist together. A command writes both. Finance writes its
  own ledger through ``finance``, which gives every entry its row. A checkpoint is sealed only
  when the entries and the rows are the same, one for one.
* A check that does not hold stops the Branch. ``halted`` then has the reason and the record,
  and the Branch takes no step, no command and no checkpoint after it.
* ``checkpoint`` seals the kernel and every companion under one SHA-256 manifest,
  ``ppc-branch-checkpoint/1``. ``restore`` and ``fork`` build every part from those bytes or
  build nothing.

The module stands with the generators because it holds the hidden kernel. Its companions in ``integration/v2``
import no generator, so no integration code reaches the hidden world through them.
"""
from __future__ import annotations

import base64
import copy
import json
import math
import os
import re
from datetime import datetime
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from integration.v2 import authority, clocks, fidelity_tiers as tiers, finance_outbox, resource_queue, state_authority as sa
from integration.v2 import subledger as sl
from integration.v2.runtime_records import canonical as _canonical, named as _named, sealed as _sealed, sha256_hex as _sha256

CHECKPOINT_SCHEMA = "ppc-branch-checkpoint/1"
RECORDS_SCHEMA = "ppc-branch-records/1"
QUALITY_SCHEMA = "ppc-quality-holds/1"
TIER_LOG_SCHEMA = "ppc-tier-log/1"

QUALITY_HOLD = "QUALITY_HOLD"
RELEASED = "RELEASED"

# Component name -> the domain that writes it.
OWNERS: dict[str, str] = {
    "kernel": sa.PLANT_PHYSICS, "paired_transfer": sa.PLANT_PHYSICS, "interval_control": sa.PLANT_PHYSICS,
    "quality_holds": sa.PLANT_PHYSICS, "lab": sa.LAB_QUALITY, "resource_queue": sa.SUPPLY_CHAIN_LOGISTICS,
    "commercial": sa.COMMERCIAL_CRM, "tar": sa.MAINTENANCE_TAR, "subledger": sa.FINANCE_GL,
    "finance_outbox": sa.FINANCE_GL,
}
REQUIRED = ("kernel", "quality_holds", "lab", "resource_queue", "commercial", "tar", "subledger", "finance_outbox")
OPTIONAL = ("paired_transfer", "interval_control")
SEALED = (*REQUIRED, *OPTIONAL, "command_bus", "tier_log")


class SingleWriterViolation(PermissionError):
    """A domain asked to write state that another domain owns."""


class BranchHalted(RuntimeError):
    """The Branch stopped at a check that did not hold. It is restored from a checkpoint or left as it is."""


class CheckpointError(ValueError):
    """The bytes are not a checkpoint this module wrote, or its parts do not belong together."""


def _unsealed(data: Any, schema: str, keys: set[str]) -> dict[str, Any]:
    try:
        if not isinstance(data, (bytes, bytearray)):
            raise CheckpointError("a snapshot is bytes")
        record = json.loads(data)
        claimed = record.pop("state_digest")
        if _canonical({**record, "state_digest": claimed}) != bytes(data) or claimed != _sha256(_canonical(record)):
            raise CheckpointError("the bytes are not canonical or the digest does not match")
        if set(record) != keys or record["schema"] != schema or not _named(record["branch_id"]):
            raise CheckpointError(f"expected a {schema} snapshot")
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        raise CheckpointError(f"Malformed {schema} snapshot: {exc}") from exc
    return record


def kernel_micros(kernel: Any) -> int:
    return clocks.utc_z_to_micros(clocks.format_utc_z(kernel.state.current_time_utc))


def iso_micros(moment: str) -> int:
    """Read an instant as the paired-transfer and the interval-control state write it."""
    return clocks.utc_z_to_micros(clocks.format_utc_z(datetime.fromisoformat(moment)))


# -- companions -----------------------------------------------------------------------------


class RecordCompanion:
    """Keyed records of one domain: the orders of Commercial, the work orders of TAR, the records of the lab.

    A record is JSON data. It is written whole and read as a copy.
    """

    def __init__(self, branch_id: str, kind: str):
        if not (_named(branch_id) and _named(kind)):
            raise ValueError("A record companion has a Branch and a kind")
        self.branch_id, self.kind = branch_id, kind
        self.records: dict[str, dict[str, Any]] = {}

    def put(self, key: str, record: Mapping[str, Any]) -> None:
        if not _named(key) or type(record) is not dict:
            raise ValueError("A record has a key and is a record")
        if json.loads(_canonical(record)) != record:
            raise ValueError("The record does not survive its JSON form")
        self.records[key] = copy.deepcopy(record)

    def get(self, key: Any) -> Optional[dict[str, Any]]:
        found = self.records.get(key) if type(key) is str else None
        return copy.deepcopy(found)

    def keys(self) -> list[str]:
        return sorted(self.records)

    def snapshot_bytes(self) -> bytes:
        return _sealed({"schema": RECORDS_SCHEMA, "branch_id": self.branch_id, "kind": self.kind, "records": self.records})

    def state_digest(self) -> str:
        return _sha256(_canonical({"kind": self.kind, "records": self.records}))

    def restore_in_place(self, data: bytes, branch_id: Optional[str] = None) -> None:
        record = _unsealed(data, RECORDS_SCHEMA, {"schema", "branch_id", "kind", "records"})
        if record["kind"] != self.kind or type(record["records"]) is not dict \
                or any(not _named(key) or type(value) is not dict for key, value in record["records"].items()):
            raise CheckpointError(f"The snapshot does not hold the records of {self.kind}")
        if record["branch_id"] != (self.branch_id if branch_id is None else branch_id):
            raise CheckpointError("The snapshot belongs to another Branch")
        self.records = record["records"]


class QualityHolds:
    """The hold state of each lot. Plant and Physics writes it.

    A lot goes on ``QUALITY_HOLD`` by a command of the lab. It is ``RELEASED`` for one
    disposition only when a Release Authorization for that lot and that disposition is in
    force. An assay result changes nothing here.
    """

    def __init__(self, branch_id: str):
        if not _named(branch_id):
            raise ValueError("The quality holds belong to a named Branch")
        self.branch_id = branch_id
        self.lots: dict[str, dict[str, Any]] = {}

    def state_of(self, lot_id: str, disposition: str) -> str:
        """Return ``RELEASED`` only for a disposition the lot was released for. Anything else is on hold."""
        lot = self.lots.get(lot_id) if type(lot_id) is str else None
        return RELEASED if lot is not None and _named(disposition) and disposition in lot["released_for"] else QUALITY_HOLD

    def set_hold(self, lot_id: str, at_utc: str, reason: str) -> dict[str, Any]:
        clocks.utc_z_to_micros(at_utc)
        if not (_named(lot_id) and _named(reason)):
            raise ValueError("A hold names its lot and its reason")
        self.lots[lot_id] = {"lot_id": lot_id, "held_at_utc": at_utc, "reason": reason, "released_for": {}}
        return copy.deepcopy(self.lots[lot_id])

    def clear(self, lot_id: str, disposition: str, at_utc: str, release: Any, issuer_roles: Any) -> dict[str, Any]:
        """Release a held lot for one disposition. The Release Authorization is checked again here."""
        at = clocks.utc_z_to_micros(at_utc)
        lot = self.lots.get(lot_id) if type(lot_id) is str else None
        if lot is None:
            raise ValueError("Only a lot that is on hold is released")
        if type(release) is not dict or not authority.lot_release_in_force(
                [release], lot_id=lot_id, disposition=disposition, at=at, issuer_roles=issuer_roles):
            raise PermissionError("No Release Authorization in force clears this lot for this disposition")
        lot["released_for"][disposition] = {"released_at_utc": at_utc,
                                            "release_authorization_id": release.get("release_authorization_id")}
        return copy.deepcopy(lot)

    def snapshot_bytes(self) -> bytes:
        return _sealed({"schema": QUALITY_SCHEMA, "branch_id": self.branch_id, "lots": self.lots})

    def state_digest(self) -> str:
        return _sha256(_canonical(self.lots))

    def restore_in_place(self, data: bytes, branch_id: Optional[str] = None) -> None:
        record = _unsealed(data, QUALITY_SCHEMA, {"schema", "branch_id", "lots"})
        lots = record["lots"]
        if type(lots) is not dict or any(
                type(lot) is not dict or set(lot) != {"lot_id", "held_at_utc", "reason", "released_for"} or lot["lot_id"] != key
                or type(lot["released_for"]) is not dict for key, lot in lots.items()):
            raise CheckpointError("The snapshot does not hold quality holds")
        if record["branch_id"] != (self.branch_id if branch_id is None else branch_id):
            raise CheckpointError("The snapshot belongs to another Branch")
        self.lots = lots


def _copy_kernel(target: Any, source: Any) -> None:
    # The same four fields generators.paired_transfer._restore_in_place puts back.
    target.state = source.state
    target.step_seconds = source.step_seconds
    target.fixture_mode = source.fixture_mode
    target._scheduled = source._scheduled


class KernelCompanion:
    """The kernel as a companion the command bus can put back."""

    def __init__(self, kernel: Any):
        self.kernel, self.branch_id = kernel, kernel.state.branch_id

    def snapshot_bytes(self) -> bytes:
        return self.kernel.checkpoint_bytes()

    def restore_in_place(self, data: bytes) -> None:
        restored = type(self.kernel).from_checkpoint_bytes(bytes(data))
        if restored.state.branch_id != self.branch_id:
            raise CheckpointError("The snapshot belongs to another Branch")
        _copy_kernel(self.kernel, restored)


class StateCompanion:
    """``PairedTransferState`` or ``IntervalControlState`` as a companion. Both write their own checkpoint bytes.

    The interval-control state records no Branch, so only the snapshot of the other one is checked for it.
    """

    def __init__(self, state: Any):
        self.state = state
        self.branch_id = self._branch_of(state)

    @staticmethod
    def _branch_of(state: Any) -> Optional[str]:
        kernel = getattr(state, "kernel", None)
        return None if kernel is None else kernel.state.branch_id

    def snapshot_bytes(self) -> bytes:
        return self.state.to_checkpoint_bytes()

    def restore_in_place(self, data: bytes) -> None:
        restored = type(self.state).from_checkpoint_bytes(bytes(data))
        if self._branch_of(restored) != self.branch_id:
            raise CheckpointError("The snapshot belongs to another Branch")
        for name, value in vars(restored).items():
            if name == "kernel":
                _copy_kernel(self.state.kernel, value)
            else:
                setattr(self.state, name, value)


class TierLog:
    """The tier that steps now, the steps per tier, every change of tier and every restatement of the Branch."""

    RESTATEMENT = frozenset({"superseded_release", "release", "original_id", "correction_id", "event_type", "effective_from_utc",
                             "reason", "superseded_checkpoint", "earlier_checkpoint"})

    def __init__(self, branch_id: str, tier: str):
        self.branch_id, self.tier = branch_id, tier
        self.steps: dict[str, int] = {tiers.TIER_R: 0, tiers.TIER_C: 0}
        self.records: list[dict[str, Any]] = []
        self.restatements: list[dict[str, Any]] = []

    def snapshot_bytes(self) -> bytes:
        return _sealed({"schema": TIER_LOG_SCHEMA, "branch_id": self.branch_id, "tier": self.tier, "steps": self.steps,
                        "records": self.records, "restatements": self.restatements})

    @classmethod
    def _is_note(cls, note: Any) -> bool:
        """Tell whether ``restate`` could have written this note of a restatement."""
        from generators.world_checkpoint import EVENT_ORDER_PRIORITY

        if type(note) is not dict or set(note) != cls.RESTATEMENT or not all(_named(value) for value in note.values()) \
                or note["event_type"] not in EVENT_ORDER_PRIORITY:
            return False
        try:
            clocks.utc_z_to_micros(note["effective_from_utc"])
        except ValueError:
            return False
        return True

    def restore_in_place(self, data: bytes, branch_id: Optional[str] = None) -> None:
        record = _unsealed(data, TIER_LOG_SCHEMA, {"schema", "branch_id", "tier", "steps", "records", "restatements"})
        if record["tier"] not in (tiers.TIER_R, tiers.TIER_C) or type(record["records"]) is not list \
                or type(record["restatements"]) is not list \
                or not all(self._is_note(note) for note in record["restatements"]) \
                or type(record["steps"]) is not dict or set(record["steps"]) != {tiers.TIER_R, tiers.TIER_C} \
                or any(type(count) is not int or count < 0 for count in record["steps"].values()) \
                or any(type(item) is not dict or item.get("status") != tiers.PASS for item in record["records"]):
            raise CheckpointError("The snapshot does not hold a tier log in which every check held")
        if record["branch_id"] != (self.branch_id if branch_id is None else branch_id):
            raise CheckpointError("The snapshot belongs to another Branch")
        self.tier, self.steps, self.records = record["tier"], record["steps"], record["records"]
        self.restatements = record["restatements"]


# -- the commands this ticket applies ---------------------------------------------------------


def _exact_from_wire(value: Any) -> Any:
    """Read an exact quantity of a payload: a whole number, or ``"n/d"`` in lowest terms. Nothing stays nothing."""
    if value is None or type(value) is int:
        return value
    if type(value) is not str or value.count("/") != 1:
        raise ValueError("An exact quantity is a whole number or n/d")
    numerator, denominator = value.split("/")
    exact = Fraction(int(numerator), int(denominator))
    if f"{exact.numerator}/{exact.denominator}" != value:
        raise ValueError("An exact quantity is written in lowest terms")
    return exact


def _need(payload: Mapping[str, Any], *names: str) -> list[Any]:
    if set(payload) != set(names):
        raise ValueError(f"The payload has exactly the fields {sorted(names)}")
    return [payload[name] for name in names]


def _post_journal_entry(command: Mapping[str, Any], parts: Mapping[str, Any]) -> dict[str, Any]:
    (entry,) = _need(command["payload"], "entry")
    ledger, outbox = parts["subledger"], parts["finance_outbox"]
    held = len(ledger.entries)
    posted = ledger.post(entry)
    # The rows a fork inherits name its parent. An entry the Branch already held keeps the row it has.
    row = outbox.row_of(posted["idempotency_key"]) if len(ledger.entries) == held else None
    if row is None:
        row = outbox.enqueue(posted["idempotency_key"], posted)
    return {"entry_id": posted["entry_id"], "outbox_sequence": row["sequence"]}


def _record_inventory_movement(command: Mapping[str, Any], parts: Mapping[str, Any]) -> dict[str, Any]:
    kind, movement_id, product, quantity, cost, source_ref, provenance = _need(
        command["payload"], "kind", "movement_id", "product", "quantity", "unit_cost_cents", "source_ref", "provenance_class")
    ledger, at = parts["subledger"], command["effective_at_utc"]
    if kind == "RECEIPT":
        result = ledger.receive(movement_id=movement_id, product=product, quantity=_exact_from_wire(quantity), unit_cost_cents=_exact_from_wire(cost),
                                effective_at_utc=at, source_ref=source_ref, provenance_class=provenance)
    elif kind == "ISSUE" and cost is None:
        result = ledger.issue(movement_id=movement_id, product=product, quantity=_exact_from_wire(quantity), effective_at_utc=at,
                              source_ref=source_ref, provenance_class=provenance)
    else:
        raise ValueError("A movement is a RECEIPT, or an ISSUE that names no cost")
    rows = [parts["finance_outbox"].enqueue(entry["idempotency_key"], entry) for entry in result["entries"]]
    return {"movement_id": movement_id, "cost_status": result["cost_status"], "hold_id": result["hold_id"],
            "entry_ids": [entry["entry_id"] for entry in result["entries"]], "outbox_sequences": [row["sequence"] for row in rows]}


def _reserve_credit(command: Mapping[str, Any], parts: Mapping[str, Any]) -> dict[str, Any]:
    order_id, customer_id, order_cents = _need(command["payload"], "order_id", "customer_id", "order_cents")
    return parts["subledger"].reserve_credit(order_id=order_id, customer_id=customer_id, order_cents=order_cents,
                                             at_utc=command["effective_at_utc"])


def _request_resource(command: Mapping[str, Any], parts: Mapping[str, Any]) -> dict[str, Any]:
    (request,) = _need(command["payload"], "request")
    status = parts["resource_queue"].enqueue(request, command["effective_at_utc"])
    return {"request_id": request["request_id"], "status": status}


def _set_quality_hold(command: Mapping[str, Any], parts: Mapping[str, Any]) -> dict[str, Any]:
    lot_id, reason = _need(command["payload"], "lot_id", "reason")
    return parts["quality_holds"].set_hold(lot_id, command["effective_at_utc"], reason)


HANDLERS: dict[str, Callable[[Mapping[str, Any], Mapping[str, Any]], Any]] = {
    "POST_JOURNAL_ENTRY": _post_journal_entry, "RECORD_INVENTORY_MOVEMENT": _record_inventory_movement,
    "RESERVE_CREDIT": _reserve_credit, "REQUEST_RESOURCE": _request_resource, "SET_QUALITY_HOLD": _set_quality_hold,
}


# -- the checkpoint ---------------------------------------------------------------------------


class BranchCheckpoint:
    """The manifest of one Branch and the bytes of every part it seals."""

    def __init__(self, manifest: Mapping[str, Any], components: Mapping[str, bytes]):
        self.manifest = copy.deepcopy(dict(manifest))
        self.components = {name: bytes(data) for name, data in components.items()}
        problems = self.problems()
        if problems:
            raise CheckpointError("; ".join(problems))

    @staticmethod
    def seal(body: Mapping[str, Any], components: Mapping[str, bytes]) -> "BranchCheckpoint":
        manifest = {**body, "schema": CHECKPOINT_SCHEMA,
                    "components": {name: {"sha256": _sha256(data), "bytes": len(data)} for name, data in sorted(components.items())}}
        return BranchCheckpoint({**manifest, "manifest_sha256": _sha256(_canonical(manifest))}, components)

    def problems(self) -> list[str]:
        """Return every reason the manifest and the parts do not belong together."""
        manifest = self.manifest
        keys = {"schema", "branch_id", "at_utc", "tier", "scenario_windows", "outbox_head", "inputs", "components", "manifest_sha256"}
        if set(manifest) != keys or manifest["schema"] != CHECKPOINT_SCHEMA:
            return [f"manifest: expected exactly the fields of {CHECKPOINT_SCHEMA}"]
        found = []
        body = {key: value for key, value in manifest.items() if key != "manifest_sha256"}
        if manifest["manifest_sha256"] != _sha256(_canonical(body)):
            found.append("manifest: its SHA-256 does not match its content")
        listed = manifest["components"]
        if type(listed) is not dict or set(listed) != set(self.components):
            return found + ["components: the manifest and the parts do not name the same parts"]
        if not set(REQUIRED) | {"command_bus", "tier_log"} <= set(listed) or not set(listed) <= set(SEALED):
            found.append("components: a required part is missing, or a part is not one this runtime seals")
        for name, data in sorted(self.components.items()):
            if listed[name] != {"sha256": _sha256(data), "bytes": len(data)}:
                found.append(f"{name}: the bytes are not the bytes the manifest sealed")
        return found

    def to_bytes(self) -> bytes:
        """Return the manifest and every part as one canonical JSON document."""
        return _canonical({"manifest": self.manifest,
                           "components": {name: base64.b64encode(data).decode("ascii") for name, data in self.components.items()}})

    @classmethod
    def from_bytes(cls, data: Any) -> "BranchCheckpoint":
        try:
            if not isinstance(data, (bytes, bytearray)):
                raise CheckpointError("a checkpoint is bytes")
            record = json.loads(data)
            if type(record) is not dict or set(record) != {"manifest", "components"} or _canonical(record) != bytes(data):
                raise CheckpointError("the bytes are not a canonical checkpoint document")
            parts = {name: base64.b64decode(text, validate=True) for name, text in record["components"].items()}
            return cls(record["manifest"], parts)
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            if isinstance(exc, CheckpointError):
                raise
            raise CheckpointError(f"Malformed checkpoint: {exc}") from exc

    def write(self, path: str | Path) -> None:
        """Write the checkpoint as one file. The file appears whole or not at all."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".tmp")
        with open(temporary, "wb") as handle:
            handle.write(self.to_bytes())
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)

    @classmethod
    def read(cls, path: str | Path) -> "BranchCheckpoint":
        return cls.from_bytes(Path(path).read_bytes())


# -- the Branch -------------------------------------------------------------------------------


class BranchRuntime:
    """The kernel and the companions of one Branch, behind one clock and one command bus."""

    def __init__(self, *, kernel: Any, queue: resource_queue.ResourceQueue, subledger: sl.Subledger,
                 outbox: finance_outbox.FinanceOutbox, workforce_slice: Mapping[str, Any],
                 scenario_windows: Sequence[Sequence[str]] = (), paired: Any = None, interval: Any = None,
                 extra_handlers: Optional[Mapping[str, Callable[..., Any]]] = None,
                 extra_authorizers: Optional[Mapping[str, Callable[..., Any]]] = None):
        branch = kernel.state.branch_id
        self.branch_id = branch
        self.kernel, self.queue, self.subledger, self.outbox = kernel, queue, subledger, outbox
        self.paired, self.interval = paired, interval
        self.workforce_slice = copy.deepcopy(dict(workforce_slice))  # a fork and its parent never share it
        self.halted: Optional[dict[str, Any]] = None
        self.quality, self.lab = QualityHolds(branch), RecordCompanion(branch, "lab")
        self.commercial, self.tar = RecordCompanion(branch, "commercial"), RecordCompanion(branch, "tar")
        self.scenario_windows = [list(window) for window in scenario_windows]
        self._windows = [(clocks.utc_z_to_micros(start), clocks.utc_z_to_micros(end)) for start, end in self.scenario_windows]
        problems = tiers.window_problems(self._windows)
        if problems:
            raise ValueError("; ".join(problems))
        if any(part.branch_id != branch for part in (queue, subledger, outbox)):
            raise ValueError("The kernel and every companion belong to one Branch")
        if paired is not None and paired.kernel is not kernel:
            raise ValueError("The paired-transfer state wraps the kernel of this Branch")
        problems = self._clock_problems()
        if problems:
            raise ValueError("; ".join(problems))
        tier = tiers.tier_at(queue.now, self._windows)
        kernel.step_seconds = tiers.STEP_MICROS[tier] // tiers.SECOND
        self.tier_log = TierLog(branch, tier)
        self._extra = (dict(extra_handlers or {}), dict(extra_authorizers or {}))
        self.bus = sa.CommandBus(branch, self._bus_companions(), {**HANDLERS, "CLEAR_QUALITY_HOLD": self._clear_quality_hold,
                                                                  **self._extra[0]},
                                 {sa.RELEASE_AUTHORIZATION: self._release_in_force, **self._extra[1]},
                                 now_micros=lambda: kernel_micros(self.kernel))

    def _clock_problems(self) -> list[str]:
        """Return every part with a clock of its own that stands at another instant than the kernel."""
        found = {"resource queue": self.queue.now}
        if self.paired is not None:
            found["paired-transfer state"] = iso_micros(self.paired.clock_utc)
        if self.interval is not None:
            found["interval-control state"] = iso_micros(self.interval.clock_utc)
        now = kernel_micros(self.kernel)
        return [f"the {name} and the kernel do not stand at the same instant" for name, moment in found.items() if moment != now]

    # -- parts and writers --------------------------------------------------------------

    def parts(self) -> dict[str, Any]:
        """Return every sealed part by its name. The optional parts are present only when the Branch has them."""
        found = {
            "kernel": KernelCompanion(self.kernel), "quality_holds": self.quality, "lab": self.lab,
            "resource_queue": self.queue, "commercial": self.commercial, "tar": self.tar, "subledger": self.subledger,
            "finance_outbox": self.outbox,
        }
        if self.paired is not None:
            found["paired_transfer"] = StateCompanion(self.paired)
        if self.interval is not None:
            found["interval_control"] = StateCompanion(self.interval)
        return found

    def _bus_companions(self) -> dict[str, tuple[str, Any]]:
        return {name: (OWNERS[name], part) for name, part in self.parts().items()}

    def own(self, domain: str, name: str) -> Any:
        """Return a part to the domain that writes it. Any other domain is refused and sends a command.

        Finance posts through ``finance``. An entry it posts straight into the part has no outbox
        row, and the next checkpoint is refused.
        """
        if name not in OWNERS or not sa.is_domain(domain) or OWNERS[name] != domain or name not in self.parts():
            raise SingleWriterViolation(f"{domain} does not write {name}. It sends a command to the domain that does.")
        return {"kernel": self.kernel, "paired_transfer": self.paired, "interval_control": self.interval}.get(name) or self.parts()[name]

    def credit_status(self, customer_id: str) -> dict[str, Any]:
        """The copy of a customer's credit that Commercial and CRM may read. It cannot write through it."""
        return self.subledger.credit_status(customer_id)

    def _halt(self, reason: str, record: Optional[Mapping[str, Any]] = None) -> None:
        if self.halted is None:
            self.halted = {"at_utc": self.now_utc(), "reason": reason, "record": copy.deepcopy(record)}

    def _require_running(self) -> None:
        if self.halted is not None:
            raise BranchHalted(f"Branch {self.branch_id} stopped at {self.halted['at_utc']}: {self.halted['reason']}")

    def dispatch(self, envelope: Any) -> dict[str, Any]:
        self._require_running()
        try:
            return self.bus.dispatch(envelope)
        except BaseException as exc:  # the bus reports a refusal as a record, so this Branch is in an unknown state
            self._halt(f"{type(exc).__name__}: {exc}")
            raise

    def finance(self, work: Callable[[sl.Subledger], Any]) -> Any:
        """Let Finance write its own ledger, and give every entry it posts its outbox row.

        ``work`` gets the subledger. Each call it makes there posts as a whole or changes
        nothing. When ``work`` fails, the entries it posted before the failure stay, with their
        rows. When the rows cannot be written, the subledger goes back to what it was before
        ``work``, and the Branch stops, because the caller may have acted on what ``work`` did.
        """
        self._require_running()
        before, point = len(self.subledger.entries), self.subledger.undo_point()
        try:
            return work(self.subledger)
        finally:
            try:
                self.outbox.enqueue_all([(entry["idempotency_key"], entry) for entry in self.subledger.entries[before:]])
            except BaseException as exc:
                self.subledger.undo(point)
                self._halt(f"journal entries have no outbox row: {type(exc).__name__}: {exc}")
                raise

    @staticmethod
    def _outbox_problems(entries: Sequence[Mapping[str, Any]], rows: Sequence[Mapping[str, Any]]) -> list[str]:
        """Return every way the journal and the outbox rows differ. A fork keeps the rows of its parent, so the Branch name is left out."""
        if [entry["idempotency_key"] for entry in entries] != [row["idempotency_key"] for row in rows]:
            return ["the journal and the outbox do not hold the same entries in the same order"]
        return [f"the outbox row of {entry['entry_id']} holds another entry" for entry, row in zip(entries, rows)
                if {**json.loads(row["payload_json"]), "branch_id": None} != {**entry, "branch_id": None}]

    def draw_uniform(self, stream_key: str) -> float:
        """Draw one number from the named stream of the kernel. No other source of chance is used."""
        return self.kernel.draw_uniform(stream_key)

    # -- the quality hold ---------------------------------------------------------------

    def _release_in_force(self, command: Mapping[str, Any], parts: Mapping[str, Any]) -> bool:
        """True when the referenced record is a sound Release Authorization in force for the lot and disposition asked.

        The record must pass its schema. By the workforce slice, its issuer must have decided at a
        seat with the role it names when it was recorded: as the holder when present, or as the
        delegate of a holder who was out of office. Somebody who decides at both lab seats may
        name either role.
        """
        from integration.v2 import workforce

        payload, reference = command["payload"], command["authorization_ref"]
        release = parts["lab"].get(reference["id"])
        if release is None or set(payload) != {"lot_id", "disposition"}:
            return False
        if workforce.record_problems("release_authorization", release) or release["release_authorization_id"] != reference["id"]:
            return False
        if release["issuer_role"] not in workforce.deciding_roles(
                self.workforce_slice, "ISSUE_RELEASE_AUTHORIZATION", None, release["recorded_at_utc"],
                proposer_person_id=release["requested_by_person_id"], person_id=release["issuer_person_id"]):
            return False
        return authority.lot_release_in_force(
            [release], lot_id=payload["lot_id"], disposition=payload["disposition"],
            at=clocks.utc_z_to_micros(command["effective_at_utc"]),
            issuer_roles=workforce.issuer_roles(self.workforce_slice, "ISSUE_RELEASE_AUTHORIZATION")) is True

    def _clear_quality_hold(self, command: Mapping[str, Any], parts: Mapping[str, Any]) -> dict[str, Any]:
        from integration.v2 import workforce

        lot_id, disposition = _need(command["payload"], "lot_id", "disposition")
        release = parts["lab"].get(command["authorization_ref"]["id"])
        return parts["quality_holds"].clear(lot_id, disposition, command["effective_at_utc"], release,
                                            workforce.issuer_roles(self.workforce_slice, "ISSUE_RELEASE_AUTHORIZATION"))

    # -- the master clock ---------------------------------------------------------------

    def now_utc(self) -> str:
        return clocks.format_utc_z(self.kernel.state.current_time_utc)

    def _tank_masses(self) -> dict[str, float]:
        return {name: tank.mass_kg for name, tank in sorted(self.kernel.state.tanks.items())}

    def _totals(self) -> dict[str, Any]:
        """The conserved totals the kernel holds. It models mass only, so the others are nothing."""
        return {tiers.MASS: math.fsum(self._tank_masses().values()), tiers.CARBON: None, tiers.HYDROGEN: None,
                tiers.SULFUR: None, tiers.ENERGY: None}

    def _pending_sha256(self) -> str:
        return _sha256(_canonical({
            "queue": self.queue.state_digest(), "outbox": self.outbox.state_digest(),
            "subledger": self.subledger.state_digest(), "kernel_events": len(self.kernel._scheduled),
        }))

    def _enter_tier(self, tier: str) -> None:
        """Change the step of the kernel. Nothing else may change at a change of tier."""
        self.kernel.step_seconds = tiers.STEP_MICROS[tier] // tiers.SECOND
        self.tier_log.tier = tier

    def _handoff(self, tier: str) -> dict[str, Any]:
        """Change the tier. When a check does not hold, the Branch keeps the tier it had and stops."""
        before, pending, imbalance = self._totals(), self._pending_sha256(), sl.imbalance_cents(self.subledger.entries)
        leaving, step_seconds, tanks = self.tier_log.tier, self.kernel.step_seconds, self._tank_masses()
        record = None
        try:
            self._enter_tier(tier)
            record = tiers.handoff_record(
                at_utc=self.now_utc(), from_tier=leaving, to_tier=tier, before=before, after=self._totals(),
                gl_imbalance_before_cents=imbalance, gl_imbalance_after_cents=sl.imbalance_cents(self.subledger.entries),
                pending_before_sha256=pending, pending_after_sha256=self._pending_sha256(),
                mass_parts_before=tanks, mass_parts_after=self._tank_masses())
            tiers.require_pass(record)
        except BaseException as exc:
            self.tier_log.tier, self.kernel.step_seconds = leaving, step_seconds
            self._halt(f"{type(exc).__name__}: {exc}", record)
            raise
        self.tier_log.records.append(record)
        return record

    def _restatement_problems(self) -> list[str]:
        """Return every way a queued input breaks a restatement of this Branch.

        The kernel applies inputs of one instant and one priority in the order of their
        identifiers, and a correction takes the place of its original. A correction of a
        correction takes the place of the first original. The kernel keeps that place only for
        its own restatements, so here a correction is refused when its identifier puts it on
        the other side of another input of that instant. A superseded identifier is never used
        again.
        """
        from generators.world_checkpoint import EVENT_ORDER_PRIORITY

        found, state, place_of = [], self.kernel.state, {}
        for note in self.tier_log.restatements:
            place_of[note["correction_id"]] = place_of.get(note["original_id"], note["original_id"])
        superseded = {note["original_id"] for note in self.tier_log.restatements}
        for note in self.tier_log.restatements:
            original, correction = note["original_id"], note["correction_id"]
            if original in state.applied_events or original in state.rejected_events:
                found.append(f"{original} was superseded and was applied")
            if any(event.event_id == original for event in self.kernel._scheduled):
                found.append(f"{original} was superseded and is queued again")
            if correction in superseded:
                continue  # only the last correction of a chain has a place in the queue
            instant = (note["effective_from_utc"], EVENT_ORDER_PRIORITY[note["event_type"]])
            for event in self.kernel._scheduled:
                other = event.event_id
                if other != correction and (clocks.format_utc_z(event.effective_at_utc), event.priority) == instant \
                        and (other < correction) != (place_of.get(other, other) < place_of[correction]):
                    found.append(f"{correction} takes the place of {place_of[correction]} and lies on the other side of {other} at the "
                                 "same instant, so the correction would change the order")
        return found

    def _step_kernel(self, boundary: int) -> None:
        """Take one kernel step to ``boundary`` and check every tank against its flows."""
        kernel = self.kernel
        kernel.advance_to(kernel.state.current_time_utc)  # events due now change the flows before the step
        opening = {name: (tank.mass_kg, tank.inflow_kg_s, tank.outflow_kg_s, tank.loss_kg_s, tank.min_mass_kg, tank.max_mass_kg)
                   for name, tank in kernel.state.tanks.items()}
        seconds = (boundary - kernel_micros(kernel)) / tiers.SECOND
        kernel.advance_to(clocks.parse_utc_z(clocks.micros_to_utc_z(boundary)))
        for name, (mass, inflow, outflow, loss, low, high) in sorted(opening.items()):
            expected = tiers.expected_tank_mass(mass, inflow, outflow, loss, seconds, low, high)
            if not tiers.tank_step_holds(expected, kernel.state.tanks[name].mass_kg):
                raise tiers.TierHandoffViolation(
                    f"Tank {name} closed the step to {clocks.micros_to_utc_z(boundary)} at a mass its flows do not give")

    def advance_to(self, target_utc: str, next_control_interval_utc: Optional[str] = None) -> dict[str, int]:
        """Move the Branch to ``target_utc`` and return how many steps each tier took. A failed step stops the Branch.

        Product in transit reaches its tank only when Plant and Physics settles the arrival. So the
        Branch goes no further than the next arrival, and passes it after it is settled.
        """
        self._require_running()
        target = clocks.utc_z_to_micros(target_utc)
        control = None if next_control_interval_utc is None else clocks.utc_z_to_micros(next_control_interval_utc)
        if target < kernel_micros(self.kernel):
            raise ValueError("The master clock does not go back in time")
        arrivals = [] if self.paired is None else [iso_micros(entry.arrive_time_utc) for entry in self.paired.transit_queue]
        if arrivals and target > max(min(arrivals), kernel_micros(self.kernel)):
            raise ValueError(f"Product in transit arrives at {clocks.micros_to_utc_z(min(arrivals))}. "
                             "Plant and Physics settles that arrival before the Branch goes past it")
        try:
            return self._advance(target, control)
        except BaseException as exc:
            self._halt(f"{type(exc).__name__}: {exc}")
            raise

    def _advance(self, target: int, control: Optional[int]) -> dict[str, int]:
        taken = {tiers.TIER_R: 0, tiers.TIER_C: 0}
        while True:
            now = kernel_micros(self.kernel)
            if self.queue.now != now:
                raise tiers.TierHandoffViolation("The resource queue and the kernel no longer stand at the same instant")
            if self.paired is not None and iso_micros(self.paired.clock_utc) != now:
                raise tiers.TierHandoffViolation("The paired-transfer state and the kernel no longer stand at the same instant")
            tier = tiers.tier_at(now, self._windows)
            if tier != self.tier_log.tier:
                self._handoff(tier)
            if now == target:
                return taken
            problems = self._restatement_problems()
            if problems:
                raise ValueError("; ".join(problems))
            # Read only; the kernel has no public view of its queue. It is in time order, and the
            # inputs due now are applied before the step, so the boundary is the first one after now.
            world_event = next((moment for moment in (clocks.utc_z_to_micros(clocks.format_utc_z(event.effective_at_utc))
                                                      for event in self.kernel._scheduled) if moment > now), None)
            queue_event = self.queue.next_event_at()
            boundary = tiers.next_boundary(now, target, (
                world_event, tiers.next_grid(now, tiers.STEP_MICROS[tier]),
                None if queue_event is None else clocks.utc_z_to_micros(queue_event), control,
                tiers.next_tier_change(now, self._windows)))
            self._step_kernel(boundary)
            self.queue.advance_to(clocks.micros_to_utc_z(boundary))
            if self.paired is not None:  # it wraps this kernel, so the two have one clock
                self.paired.clock_utc = self.kernel.state.current_time_utc.isoformat()
            self.tier_log.steps[tier] += 1
            taken[tier] += 1

    def run_d_window(self, until_utc: str, u_schedule: Sequence[Sequence[float]], *, dt_seconds: float = 60.0,
                     simulate: Optional[Callable[..., Mapping[str, Any]]] = None) -> dict[str, Any]:
        """Integrate one Tier D window of the FCC from now and record its closure residuals.

        The window must lie inside an active scenario. Its totals are logged against the FCC
        control volume. They are not written into the tanks of the kernel. A residual past its
        tolerance stops the Branch.
        """
        self._require_running()
        now, until = kernel_micros(self.kernel), clocks.utc_z_to_micros(until_utc)
        if tiers.tier_at(now, self._windows) != tiers.TIER_C or tiers.next_tier_change(now, self._windows) < until or until <= now:
            raise ValueError("A Tier D window lies inside one active scenario, after now")
        if until - now != round(len(u_schedule) * dt_seconds * tiers.SECOND):
            raise ValueError("The input schedule does not span the window")
        if simulate is None:
            from generators.fcc_dynamic_dae import simulate_fcc_trajectory as simulate  # the solver loads only here
        trajectory = simulate(u_schedule, dt_seconds=dt_seconds)
        record = tiers.d_window_record(from_utc=self.now_utc(), until_utc=until_utc, residuals={
            name: trajectory.get(name) for name in tiers.D_WINDOW_RESIDUALS})
        try:
            tiers.require_pass(record)
        except tiers.TierHandoffViolation as exc:
            self._halt(f"{type(exc).__name__}: {exc}", record)
            raise
        self.tier_log.records.append(record)
        return record

    # -- checkpoint, restore, fork --------------------------------------------------------

    def checkpoint(self) -> BranchCheckpoint:
        """Seal the kernel and every companion at this instant under one manifest.

        A Branch that stopped is not sealed. Neither is one whose journal and outbox differ, or
        one of whose parts stands at another instant than the kernel, or whose queued inputs break
        one of its restatements.
        """
        self._require_running()
        problems = self._outbox_problems(self.subledger.entries, self.outbox.rows())
        problems += self._clock_problems() + self._restatement_problems()
        if problems:
            raise CheckpointError("; ".join(problems))
        components = {name: part.snapshot_bytes() for name, part in self.parts().items()}
        components["command_bus"] = self.bus.snapshot_bytes()
        components["tier_log"] = self.tier_log.snapshot_bytes()
        body = {
            "branch_id": self.branch_id, "at_utc": self.now_utc(), "tier": self.tier_log.tier,
            "scenario_windows": self.scenario_windows, "outbox_head": self.outbox.head(),
            "inputs": {"workforce_slice_sha256": _sha256(_canonical(self.workforce_slice))},
        }
        return BranchCheckpoint.seal(body, components)

    @classmethod
    def _build(cls, checkpoint: BranchCheckpoint, branch_id: Optional[str], outbox: finance_outbox.FinanceOutbox,
               workforce_slice: Mapping[str, Any], **extra: Any) -> "BranchRuntime":
        from generators.world_kernel import RefineryWorldKernel

        manifest, parts = checkpoint.manifest, checkpoint.components
        if manifest["inputs"] != {"workforce_slice_sha256": _sha256(_canonical(workforce_slice))}:
            raise CheckpointError("The workforce slice is not the one the checkpoint was sealed with")
        paired = interval = None
        if "paired_transfer" in parts:
            from generators.paired_transfer import PairedTransferState

            paired = PairedTransferState.from_checkpoint_bytes(parts["paired_transfer"], branch_id=branch_id)
            kernel = paired.kernel
            same = RefineryWorldKernel.from_checkpoint_bytes(parts["kernel"], branch_id=branch_id)
            if same.checkpoint_bytes() != kernel.checkpoint_bytes():
                raise CheckpointError("The paired-transfer state and the kernel of the checkpoint differ")
        else:
            kernel = RefineryWorldKernel.from_checkpoint_bytes(parts["kernel"], branch_id=branch_id)
        if "interval_control" in parts:
            from generators.time_grid_integrator import IntervalControlState

            interval = IntervalControlState.from_checkpoint_bytes(parts["interval_control"])
        queue = resource_queue.ResourceQueue.from_snapshot_bytes(parts["resource_queue"], branch_id)
        ledger = sl.Subledger.from_snapshot_bytes(parts["subledger"], branch_id)
        # A fork renames these three as it reads them, so the name each one was sealed with is read here.
        # The interval-control state records no Branch. Only the manifest ties it to this one.
        sealed_with = {"kernel": RefineryWorldKernel.from_checkpoint_bytes(parts["kernel"]).state.branch_id,
                       **{name: json.loads(parts[name])["branch_id"] for name in ("resource_queue", "subledger")}}
        strangers = sorted(name for name, sealed in sealed_with.items() if sealed != manifest["branch_id"])
        if strangers:
            raise CheckpointError(f"The manifest names another Branch than its {', '.join(strangers)}")
        try:
            sealed_box = finance_outbox.FinanceOutbox.read_snapshot(parts["finance_outbox"])
        except finance_outbox.OutboxError as exc:
            raise CheckpointError(str(exc)) from exc
        last = sealed_box["rows"][-1] if sealed_box["rows"] else {"sequence": 0, "row_sha256": finance_outbox.GENESIS}
        if sealed_box["branch_id"] != manifest["branch_id"] \
                or manifest["outbox_head"] != {"sequence": last["sequence"], "row_sha256": last["row_sha256"]}:
            raise CheckpointError("The outbox rows of the checkpoint do not end at the head its manifest records")
        problems = cls._outbox_problems(ledger.entries, sealed_box["rows"])
        if problems:
            raise CheckpointError("; ".join(problems))
        runtime = cls(kernel=kernel, queue=queue, subledger=ledger, outbox=outbox, workforce_slice=workforce_slice,
                      scenario_windows=manifest["scenario_windows"], paired=paired, interval=interval, **extra)
        for name, part in (("quality_holds", runtime.quality), ("lab", runtime.lab), ("commercial", runtime.commercial),
                           ("tar", runtime.tar), ("tier_log", runtime.tier_log)):
            part.restore_in_place(parts[name], manifest["branch_id"])
        runtime.bus.restore_in_place(parts["command_bus"], manifest["branch_id"])
        if runtime.now_utc() != manifest["at_utc"] or runtime.tier_log.tier != manifest["tier"]:
            raise CheckpointError("The parts do not stand at the instant and the tier of the manifest")
        problems = runtime._restatement_problems()
        if problems:
            raise CheckpointError("; ".join(problems))
        runtime._enter_tier(runtime.tier_log.tier)
        return runtime

    @classmethod
    def restore(cls, checkpoint: BranchCheckpoint, *, outbox_db_path: str | Path, workforce_slice: Mapping[str, Any],
                **extra: Any) -> "BranchRuntime":
        """Build the Branch of a checkpoint again. A database without the recorded outbox rows raises ``RecoveryGap``.

        A database with later rows is accepted. The Branch then posts the entries of those rows
        again, in their order, before any other entry, and delivers none of them until it has.
        """
        manifest = checkpoint.manifest
        outbox = finance_outbox.recovered(outbox_db_path, manifest["branch_id"], manifest["outbox_head"])
        try:
            return cls._build(checkpoint, None, outbox, workforce_slice, **extra)
        except BaseException:
            outbox.close()
            raise

    @classmethod
    def fork(cls, checkpoint: BranchCheckpoint, new_branch_id: str, *, outbox_db_path: str | Path,
             workforce_slice: Mapping[str, Any], **extra: Any) -> "BranchRuntime":
        """Build a new Branch from a checkpoint. Every part is cloned, or none is."""
        if not _named(new_branch_id) or new_branch_id == checkpoint.manifest["branch_id"]:
            raise CheckpointError("A fork needs a distinct Branch name")
        outbox = finance_outbox.FinanceOutbox(outbox_db_path, new_branch_id)
        try:
            if outbox.head()["sequence"] != 0:
                raise CheckpointError("The new Branch already has outbox rows")
            runtime = cls._build(checkpoint, new_branch_id, outbox, workforce_slice, **extra)
            runtime.bus.branch_id = new_branch_id
            outbox.adopt_fork(checkpoint.components["finance_outbox"])  # the one durable write, and the last step
            return runtime
        except BaseException:
            outbox.close()
            raise

    @classmethod
    def restate(cls, earlier: BranchCheckpoint, new_branch_id: str, *, original_id: str, correction: Any, reason: str,
                superseded_manifest_sha256: str, outbox_db_path: str | Path, workforce_slice: Mapping[str, Any],
                **extra: Any) -> "BranchRuntime":
        """Fork a new Branch at an earlier checkpoint with one corrected physical input in place of the original.

        Only a queued world event of the kernel is corrected this way: the correction has the
        same kind and the same effective time, and a new identifier. A wrong posting or a wrong
        order is corrected by a later record on its own Branch, never by a restatement. The
        identifier of the correction is new and sorts into the place of the original among the
        inputs of that instant. The new Branch stands at the earlier instant. The caller runs it
        forward, and every command after that instant is sent again. The notes of all
        restatements of the Branch are sealed in its tier log, in order.
        """
        from generators import world_checkpoint as cut

        if not (_named(reason) and _named(original_id) and type(superseded_manifest_sha256) is str
                and re.fullmatch("[0-9a-f]{64}", superseded_manifest_sha256)):
            raise ValueError("A restatement names its reason, the original input and the checkpoint it supersedes")
        if type(correction) is not cut.WorldEvent or correction.event_type not in cut.EVENT_ORDER_PRIORITY:
            raise ValueError("Only a physical input of the kernel is restated")
        runtime = cls.fork(earlier, new_branch_id, outbox_db_path=outbox_db_path, workforce_slice=workforce_slice, **extra)
        try:
            pending = runtime.kernel._scheduled
            original = next((event for event in pending if event.event_id == original_id), None)
            if original is None or original.effective_at_utc != correction.effective_at_utc \
                    or original.event_type != correction.event_type or correction.event_id == original_id:
                raise ValueError("A restatement replaces a queued input by one of the same kind and time under a new identifier")
            state, notes = runtime.kernel.state, runtime.tier_log.restatements
            if any(event.event_id == correction.event_id for event in pending) or correction.event_id in state.applied_events \
                    or correction.event_id in state.rejected_events or any(correction.event_id == note["original_id"] for note in notes):
                raise ValueError("The identifier of the correction was used before")
            pending.remove(original)
            notes.append({
                "superseded_release": earlier.manifest["branch_id"], "release": new_branch_id, "original_id": original_id,
                "correction_id": correction.event_id, "event_type": correction.event_type,
                "effective_from_utc": clocks.format_utc_z(correction.effective_at_utc),
                "reason": reason, "superseded_checkpoint": superseded_manifest_sha256,
                "earlier_checkpoint": earlier.manifest["manifest_sha256"],
            })
            runtime.kernel.schedule_event(correction)
            problems = runtime._restatement_problems()
            if problems:
                raise ValueError("; ".join(problems))
            runtime.kernel.state.validate()
        except BaseException:
            runtime.outbox.discard_rows()
            runtime.outbox.close()
            raise
        return runtime
