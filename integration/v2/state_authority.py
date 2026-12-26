"""The nine-domain single-writer matrix and the cross-domain command envelope of PPC World Model v2.

Decision: ADR-0094. Property ID: ``WM2-RUN-01``.

Each kind of state has one domain that writes it. Another domain changes it only by sending
a command, and the command bus of the Branch applies the command or records why it did not.
The rules, each of which fails closed:

* A command is a record with exactly the fields of ``ppc-command/1``. Five of them are the
  typed envelope: ``idempotency_key``, ``effective_at_utc``, ``source_domain``,
  ``target_domain`` and ``authorization_ref``.
* A command type names the domains that may send it, the one domain that receives it and the
  kinds of state it writes, all of which the receiving domain owns.
* A gated command carries a reference to the record that authorizes it: an Access Grant, a
  Release Authorization or an Operational Permit. The bus asks the authorizer of that kind,
  and only the boolean ``True`` lets the command through. A command that is not gated carries
  ``None``.
* A command that is refused leaves a rejection record. A key that comes back with other
  content is quarantined. Neither changes any state.
* A handler that fails, or that changes state of a domain other than the receiving one, is
  undone: every companion is put back in place to the bytes it had before the command.
"""
from __future__ import annotations

import copy
import json
import math
from typing import Any, Callable, Mapping, Optional, Protocol, Sequence

from integration.v2 import clocks
from integration.v2.authority import ACCESS_GRANT, OPERATIONAL_PERMIT, RELEASE_AUTHORIZATION
from integration.v2.runtime_records import canonical as _canonical, digest as _digest, named as _named, sealed as _sealed

COMMAND_SCHEMA = "ppc-command/1"
BUS_SCHEMA = "ppc-command-bus/1"

PLANT_PHYSICS = "PLANT_PHYSICS"
ENGINEERING_CONFIG = "ENGINEERING_CONFIG"
COMMERCIAL_CRM = "COMMERCIAL_CRM"
SUPPLY_CHAIN_LOGISTICS = "SUPPLY_CHAIN_LOGISTICS"
MAINTENANCE_TAR = "MAINTENANCE_TAR"
WORKFORCE_AUTHORITY = "WORKFORCE_AUTHORITY"
FINANCE_GL = "FINANCE_GL"
ACCESS_GRANTS = "ACCESS_GRANTS"
LAB_QUALITY = "LAB_QUALITY"
DOMAINS: tuple[str, ...] = (
    PLANT_PHYSICS, ENGINEERING_CONFIG, COMMERCIAL_CRM, SUPPLY_CHAIN_LOGISTICS, MAINTENANCE_TAR,
    WORKFORCE_AUTHORITY, FINANCE_GL, ACCESS_GRANTS, LAB_QUALITY,
)

# Kind of state -> the one domain that writes it.
STATE_OWNER: dict[str, str] = {
    "TANK_INVENTORY": PLANT_PHYSICS, "UNIT_STATE": PLANT_PHYSICS, "UTILITY_HEADER": PLANT_PHYSICS,
    "TRANSIT_BUCKET": PLANT_PHYSICS, "QUALITY_HOLD_FLAG": PLANT_PHYSICS,
    "DESIGN_BASIS": ENGINEERING_CONFIG, "TAG_DEFINITION": ENGINEERING_CONFIG,
    "CUSTOMER_ORDER": COMMERCIAL_CRM, "CONTRACT": COMMERCIAL_CRM, "PRICING_FORMULA": COMMERCIAL_CRM,
    "DELIVERY_COMMITMENT": COMMERCIAL_CRM,
    "NOMINATION": SUPPLY_CHAIN_LOGISTICS, "SLOT_RESERVATION": SUPPLY_CHAIN_LOGISTICS,
    "TRANSIT_SCHEDULE": SUPPLY_CHAIN_LOGISTICS, "RESOURCE_QUEUE": SUPPLY_CHAIN_LOGISTICS,
    "WORK_ORDER": MAINTENANCE_TAR, "CRITICAL_PATH_TASK": MAINTENANCE_TAR, "OPERATIONAL_PERMIT": MAINTENANCE_TAR,
    "ASSIGNMENT": WORKFORCE_AUTHORITY, "DELEGATION": WORKFORCE_AUTHORITY, "SHIFT_ROSTER": WORKFORCE_AUTHORITY,
    "AUTHORITY_POLICY": WORKFORCE_AUTHORITY,
    "JOURNAL_ENTRY": FINANCE_GL, "VALUATION_LAYER": FINANCE_GL, "UNKNOWN_COST_HOLD": FINANCE_GL,
    "CREDIT_LIMIT": FINANCE_GL, "RECEIVABLE": FINANCE_GL, "CREDIT_HOLD": FINANCE_GL, "FINANCE_OUTBOX": FINANCE_GL,
    "ACCESS_GRANT": ACCESS_GRANTS, "REVOCATION": ACCESS_GRANTS, "DELIVERY_RECEIPT": ACCESS_GRANTS,
    "READER_CUTOFF": ACCESS_GRANTS,
    "SAMPLE": LAB_QUALITY, "ASSAY_RESULT": LAB_QUALITY, "RELEASE_AUTHORIZATION": LAB_QUALITY,
}

# A gate is one of the three authority records of ``integration/v2/authority.py``.
GATE_KINDS: tuple[str, ...] = (ACCESS_GRANT, RELEASE_AUTHORIZATION, OPERATIONAL_PERMIT)

# Command type -> (domains that may send it, the domain that receives it, its gate or None,
# the kinds of state it writes).
COMMAND_TYPES: dict[str, tuple[frozenset[str], str, Optional[str], tuple[str, ...]]] = {
    "SET_QUALITY_HOLD": (frozenset({LAB_QUALITY}), PLANT_PHYSICS, None, ("QUALITY_HOLD_FLAG",)),
    "CLEAR_QUALITY_HOLD": (frozenset({LAB_QUALITY}), PLANT_PHYSICS, RELEASE_AUTHORIZATION, ("QUALITY_HOLD_FLAG",)),
    "TRANSFER_PRODUCT": (frozenset({SUPPLY_CHAIN_LOGISTICS}), PLANT_PHYSICS, None, ("TANK_INVENTORY", "TRANSIT_BUCKET")),
    "START_PERMITTED_WORK": (frozenset({MAINTENANCE_TAR}), PLANT_PHYSICS, OPERATIONAL_PERMIT, ("UNIT_STATE",)),
    "POST_JOURNAL_ENTRY": (frozenset({COMMERCIAL_CRM, SUPPLY_CHAIN_LOGISTICS, MAINTENANCE_TAR, PLANT_PHYSICS}),
                           FINANCE_GL, None, ("JOURNAL_ENTRY", "RECEIVABLE", "FINANCE_OUTBOX")),
    "RECORD_INVENTORY_MOVEMENT": (frozenset({PLANT_PHYSICS, SUPPLY_CHAIN_LOGISTICS}), FINANCE_GL, None,
                                  ("VALUATION_LAYER", "JOURNAL_ENTRY", "UNKNOWN_COST_HOLD", "FINANCE_OUTBOX")),
    "RESERVE_CREDIT": (frozenset({COMMERCIAL_CRM}), FINANCE_GL, None, ("CREDIT_HOLD",)),
    "REQUEST_RESOURCE": (frozenset({COMMERCIAL_CRM, LAB_QUALITY, MAINTENANCE_TAR, PLANT_PHYSICS}),
                         SUPPLY_CHAIN_LOGISTICS, None, ("RESOURCE_QUEUE", "SLOT_RESERVATION")),
    "RECORD_DELIVERY_RECEIPT": (frozenset({COMMERCIAL_CRM, FINANCE_GL, LAB_QUALITY, MAINTENANCE_TAR,
                                           SUPPLY_CHAIN_LOGISTICS}), ACCESS_GRANTS, ACCESS_GRANT, ("DELIVERY_RECEIPT",)),
}

APPLIED = "APPLIED"
REJECTED = "REJECTED"
QUARANTINED = "QUARANTINED"
ROLLED_BACK = "ROLLED_BACK"

_ENVELOPE_KEYS = {
    "schema", "command_type", "idempotency_key", "effective_at_utc", "source_domain", "target_domain",
    "authorization_ref", "payload",
}
_REF_KEYS = {"kind", "id"}


class RollbackFailure(RuntimeError):
    """A companion could not be put back to its bytes. The Branch must not go on."""


class Companion(Protocol):
    """State of one domain that the bus can save and put back in place."""

    def snapshot_bytes(self) -> bytes: ...

    def restore_in_place(self, data: bytes) -> None: ...


def is_domain(value: Any) -> bool:
    """True for the exact name of one of the nine domains."""
    return type(value) is str and value in DOMAINS


def may_write(domain: Any, state_kind: Any) -> bool:
    """True only when the domain is the one writer of that kind of state.

    A second spelling of a domain or of a kind of state, a kind nobody owns and a value that
    is no text all give ``False``. Every domain may read.
    """
    if not is_domain(domain) or type(state_kind) is not str:
        return False
    return STATE_OWNER.get(state_kind) == domain


def _json_problems(value: Any, path: str, depth: int = 0) -> list[str]:
    """Return why a value is not plain JSON data that has one canonical form."""
    if depth > 12:
        return [f"{path}: nested too deep"]
    if value is None or type(value) in (str, bool, int):
        return []
    if type(value) is float:
        return [] if math.isfinite(value) else [f"{path}: not a finite number"]
    if type(value) is list:
        return [problem for index, item in enumerate(value) for problem in _json_problems(item, f"{path}/{index}", depth + 1)]
    if type(value) is dict:
        found = []
        for key, item in value.items():
            if type(key) is not str:
                found.append(f"{path}: a key is no text")
            else:
                found.extend(_json_problems(item, f"{path}/{key}", depth + 1))
        return found
    return [f"{path}: {type(value).__name__} is not JSON data"]


def command_problems(envelope: Any) -> list[str]:
    """Return every reason a record is not a command this Branch may apply.

    This checks the shape, the route and the presence of the authorization reference. Whether
    the referenced record is in force is asked of the authorizer when the bus applies the
    command.
    """
    if type(envelope) is not dict:
        return ["command: expected a record"]
    if set(envelope) != _ENVELOPE_KEYS:
        return [f"command: expected exactly the fields {sorted(_ENVELOPE_KEYS)}"]
    found = []
    if envelope["schema"] != COMMAND_SCHEMA:
        found.append(f"schema: expected {COMMAND_SCHEMA}")
    if not _named(envelope["idempotency_key"]):
        found.append("idempotency_key: expected a name without outer spaces")
    try:
        clocks.utc_z_to_micros(envelope["effective_at_utc"])
    except (ValueError, TypeError):
        found.append("effective_at_utc: expected a UTC instant with a Z and six decimals")
    for name in ("source_domain", "target_domain"):
        if not is_domain(envelope[name]):
            found.append(f"{name}: expected one of the nine domains")
    found.extend(_json_problems(envelope["payload"], "payload"))
    if type(envelope["payload"]) is not dict:
        found.append("payload: expected a record")
    command_type = envelope["command_type"]
    route = COMMAND_TYPES.get(command_type) if type(command_type) is str else None
    reference = envelope["authorization_ref"]
    if route is None:
        found.append("command_type: not a command type of this runtime")
        return found
    sources, target, gate, _writes = route
    if is_domain(envelope["source_domain"]) and envelope["source_domain"] not in sources:
        found.append(f"source_domain: {envelope['source_domain']} does not send {command_type}")
    if is_domain(envelope["target_domain"]) and envelope["target_domain"] != target:
        found.append(f"target_domain: {command_type} goes to {target}")
    if envelope["source_domain"] == envelope["target_domain"]:
        found.append("target_domain: a domain changes its own state without a command")
    if gate is None:
        if reference is not None:
            found.append(f"authorization_ref: {command_type} is not gated and carries no reference")
    elif type(reference) is not dict or set(reference) != _REF_KEYS:
        found.append(f"authorization_ref: {command_type} needs a reference to a {gate} with a kind and an id")
    elif reference["kind"] != gate or not _named(reference["id"]):
        found.append(f"authorization_ref: {command_type} is gated by a {gate} that is named")
    return found


def command(command_type: str, *, idempotency_key: str, effective_at_utc: str, source_domain: str,
            payload: Mapping[str, Any], authorization_ref: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """Build a command for the receiving domain of its type. It is checked when it is dispatched."""
    route = COMMAND_TYPES.get(command_type) if type(command_type) is str else None
    return {
        "schema": COMMAND_SCHEMA, "command_type": command_type, "idempotency_key": idempotency_key,
        "effective_at_utc": effective_at_utc, "source_domain": source_domain,
        "target_domain": route[1] if route else None,
        "authorization_ref": None if authorization_ref is None else dict(authorization_ref),
        "payload": copy.deepcopy(dict(payload)) if isinstance(payload, Mapping) else payload,
    }


Handler = Callable[[Mapping[str, Any], Mapping[str, Any]], Any]
Authorizer = Callable[[Mapping[str, Any], Mapping[str, Any]], Any]


class CommandBus:
    """Applies the commands of one Branch, one at a time, or records why it did not.

    ``companions`` maps a name to the pair of the domain that owns the state and the object
    that holds it. ``handlers`` maps a command type to the function that applies it, and
    ``authorizers`` maps a kind of gate to the function that says whether the referenced
    record is in force for the command. Both get their own copy of the command and the
    companions. An authorizer that changes a companion is undone and its command is refused.
    ``now_micros`` gives the instant the Branch stands at. A command that takes effect later is
    refused, because a handler could move one part ahead of the others. One that takes effect
    earlier is refused too, because it could use an authorization that has ended since. A
    command that was applied before is still answered with its record.
    """

    def __init__(self, branch_id: str, companions: Mapping[str, tuple[str, Companion]],
                 handlers: Mapping[str, Handler], authorizers: Mapping[str, Authorizer],
                 now_micros: Optional[Callable[[], int]] = None):
        if not _named(branch_id):
            raise ValueError("A command bus belongs to a named Branch")
        for name, pair in companions.items():
            if not _named(name) or type(pair) is not tuple or len(pair) != 2 or not is_domain(pair[0]):
                raise ValueError("A companion has a name and the domain that owns its state")
        if set(handlers) - set(COMMAND_TYPES) or set(authorizers) - set(GATE_KINDS):
            raise ValueError("A handler or an authorizer is for a command type or a gate this runtime does not have")
        self.branch_id = branch_id
        self._owners = {name: pair[0] for name, pair in companions.items()}
        self._companions = {name: pair[1] for name, pair in companions.items()}
        self._handlers = dict(handlers)
        self._authorizers = dict(authorizers)
        self._now_micros = now_micros
        self.receipts: dict[str, dict[str, Any]] = {}
        self.records: list[dict[str, Any]] = []

    # -- records ------------------------------------------------------------------------

    def _record(self, status: str, envelope: Any, reasons: Sequence[str], effects: Any = None) -> dict[str, Any]:
        try:
            content = _digest(envelope)
        except (TypeError, ValueError):
            content = None
        key = envelope.get("idempotency_key") if type(envelope) is dict else None
        record = {
            "sequence": len(self.records) + 1, "status": status, "idempotency_key": key if type(key) is str else None,
            "command_type": envelope.get("command_type") if type(envelope) is dict and type(envelope.get("command_type")) is str else None,
            "command_sha256": content, "reasons": list(reasons), "effects": effects,
        }
        self.records.append(record)
        return copy.deepcopy(record)

    def rejections(self) -> list[dict[str, Any]]:
        """Return every command that was not applied, with its reasons."""
        return [copy.deepcopy(record) for record in self.records if record["status"] != APPLIED]

    # -- dispatch -----------------------------------------------------------------------

    def _snapshots(self) -> dict[str, bytes]:
        return {name: companion.snapshot_bytes() for name, companion in self._companions.items()}

    def _changed(self, before: Mapping[str, bytes]) -> list[str]:
        """Return the companions whose bytes differ from an earlier snapshot."""
        after = self._snapshots()
        return sorted(name for name in before if after[name] != before[name])

    def _restore(self, before: Mapping[str, bytes]) -> None:
        """Put every companion back in place, then check each one byte for byte."""
        try:
            for name, companion in self._companions.items():
                companion.restore_in_place(before[name])
            changed = self._changed(before)
        except Exception as exc:  # the Branch cannot go on with half of its state restored
            raise RollbackFailure(f"A companion could not be restored: {type(exc).__name__}") from exc
        if changed:
            raise RollbackFailure(f"After the rollback these companions differ from their bytes before the command: {changed}")

    def dispatch(self, envelope: Any) -> dict[str, Any]:
        """Apply one command and return its record. A command that is not applied changes nothing."""
        problems = command_problems(envelope)
        if problems:
            return self._record(REJECTED, envelope, problems)
        key, content = envelope["idempotency_key"], _digest(envelope)
        known = self.receipts.get(key)
        if known is not None:
            if known["command_sha256"] == content:
                return copy.deepcopy(known)
            return self._record(QUARANTINED, envelope, ["idempotency_key: the key was used for another command"])
        if self._now_micros is not None and clocks.utc_z_to_micros(envelope["effective_at_utc"]) != self._now_micros():
            return self._record(REJECTED, envelope, ["effective_at_utc: not the instant the Branch stands at"])
        command_type = envelope["command_type"]
        _sources, target, gate, writes = COMMAND_TYPES[command_type]
        if any(not may_write(target, kind) for kind in writes):
            return self._record(REJECTED, envelope, [f"command_type: {command_type} writes state that {target} does not own"])
        handler = self._handlers.get(command_type)
        if handler is None:
            return self._record(REJECTED, envelope, [f"command_type: this Branch has no handler for {command_type}"])
        before = self._snapshots()
        if gate is not None:
            unchecked: list[str] = []
            authorizer = self._authorizers.get(gate)
            try:
                allowed = authorizer(copy.deepcopy(envelope), self._companions) if authorizer is not None else False
            except Exception as exc:
                allowed = False
                unchecked = [f"authorization_ref: the {gate} could not be checked ({type(exc).__name__})"]
            changed = self._changed(before)
            if changed:  # an authorizer answers a question. It writes nothing.
                self._restore(before)
                return self._record(REJECTED, envelope, [f"authorization_ref: the check of the {gate} changed state: {', '.join(changed)}"])
            if allowed is not True:
                return self._record(REJECTED, envelope, unchecked or [f"authorization_ref: no {gate} in force covers the command"])
        try:
            effects = handler(copy.deepcopy(envelope), self._companions)
            unreadable = _json_problems(effects, "effects")
            if unreadable:
                raise ValueError("; ".join(unreadable))
        except RollbackFailure:
            raise
        except Exception as exc:
            self._restore(before)
            return self._record(ROLLED_BACK, envelope, [f"handler: {type(exc).__name__}: {exc}"])
        strangers = [name for name in self._changed(before) if self._owners[name] != target]
        if strangers:
            self._restore(before)
            return self._record(ROLLED_BACK, envelope, [
                f"single writer: the command for {target} changed state of another domain: "
                + ", ".join(f"{name} ({self._owners[name]})" for name in strangers)])
        record = self._record(APPLIED, envelope, [], effects)
        self.receipts[key] = record
        return copy.deepcopy(record)

    # -- snapshot -----------------------------------------------------------------------

    def snapshot_bytes(self) -> bytes:
        """Return the receipts and records as canonical JSON with their SHA-256."""
        payload = {"schema": BUS_SCHEMA, "branch_id": self.branch_id, "records": self.records,
                   "applied_keys": sorted(self.receipts)}
        return _sealed(payload)

    def restore_in_place(self, data: bytes, branch_id: Optional[str] = None) -> None:
        """Put the receipts and records back to a snapshot of the named Branch: this one, or its parent for a fork."""
        try:
            record = json.loads(data)
            claimed = record.pop("state_digest")
            if _canonical({**record, "state_digest": claimed}) != bytes(data) or claimed != _digest(record) \
                    or set(record) != {"schema", "branch_id", "records", "applied_keys"} or record["schema"] != BUS_SCHEMA:
                raise ValueError("The command log is not canonical or its digest does not match")
            if record["branch_id"] != (self.branch_id if branch_id is None else branch_id):
                raise ValueError("The command log belongs to another Branch")
            records, keys = record["records"], record["applied_keys"]
            applied = {row["idempotency_key"]: row for row in records if row["status"] == APPLIED}
            if [row["sequence"] for row in records] != list(range(1, len(records) + 1)) or sorted(applied) != keys \
                    or len(applied) != sum(row["status"] == APPLIED for row in records) \
                    or any(row["status"] not in (APPLIED, REJECTED, QUARANTINED, ROLLED_BACK) for row in records):
                raise ValueError("The command log does not hold together")
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            raise ValueError(f"Malformed command log: {exc}") from exc
        self.records = records
        self.receipts = {key: copy.deepcopy(row) for key, row in applied.items()}
