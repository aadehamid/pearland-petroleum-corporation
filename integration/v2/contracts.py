"""Validation and read-only projections for the PPC World Model v2 schemas.

Decisions: ADR-0097 (one Draft 2020-12 canonical superset schema with closed keys and
derived consumer views) and ADR-0098 (additive 2.0.0 action, outbox and saga contracts,
server-enforced separation of proposer and approver). Property ID: ``WM2-SCH-01``.

JSON Schema checks the closed keys, types and enums. The checks it cannot express are made
here: each timestamp is a real instant that the Chicago rule covers, each clock set is in
order, a derived Chicago value matches its UTC clock, the three authority lists share no
identifier, and the approver is not the proposer. ``problems`` returns every finding and an
empty list means the record is valid.

Actor identifiers are canonical ``workforce_v2`` identifiers. Resolving the several native
handles one person has in the source systems to that identifier is the job of the workforce
slice (ADR-0093) and happens before a record reaches this module. Two handles of one person
that were not resolved cannot be told apart here.
"""
from __future__ import annotations

import copy
import json
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping

from integration.v2 import clocks

SCHEMA_DIR = Path(__file__).resolve().parents[2] / "schemas" / "v2"
SCHEMA_VERSION = "2.0.0"
SCHEMA_NAMES: tuple[str, ...] = (
    "canonical_superset",
    "outbox_entry",
    "action_proposal",
    "action_authorization",
    "action_receipt",
    "writeback_step_receipt",
)
_SUPPORT_SCHEMAS: tuple[str, ...] = ("common", "workforce_v2_role")
_AUTHORITY_LISTS = ("access_grant_ids", "release_authorization_ids", "operational_permit_ids")
_CLOCK_SECTIONS = {
    "event": clocks.EVENT_QUERY_CLOCKS,
    "artifact": clocks.ARTIFACT_LIFECYCLE_CLOCKS,
}


@lru_cache(maxsize=None)
def _schema(name: str) -> Mapping[str, Any]:
    if name not in SCHEMA_NAMES + _SUPPORT_SCHEMAS:
        raise ValueError(f"Unknown v2 schema {name!r}")
    return json.loads((SCHEMA_DIR / f"{name}.schema.json").read_text(encoding="utf-8"))


def load_schema(name: str) -> dict[str, Any]:
    """Return a copy of one schema. A caller that edits it changes nothing here."""
    return copy.deepcopy(_schema(name))


@lru_cache(maxsize=None)
def _validator(name: str):
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource

    resources = []
    for other in SCHEMA_NAMES + _SUPPORT_SCHEMAS:
        schema = _schema(other)
        Draft202012Validator.check_schema(schema)
        resources.append((schema["$id"], Resource.from_contents(schema)))
    return Draft202012Validator(_schema(name), registry=Registry().with_resources(resources))


def _timestamp_problems(value: Any, path: str) -> list[str]:
    """Check every ``*_utc`` string in the record, at any depth.

    An instant must also be one the Chicago rule covers (2007 to 9998), so that every valid
    record can be shown in site time and no derived value goes unchecked.
    """
    found: list[str] = []
    if isinstance(value, Mapping):
        for key in sorted(value):
            child = f"{path}.{key}" if path else str(key)
            if isinstance(key, str) and key.endswith("_utc") and isinstance(value[key], str):
                try:
                    clocks.project_chicago(value[key])
                except ValueError as exc:
                    found.append(f"{child}: {exc}")
            else:
                found.extend(_timestamp_problems(value[key], child))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found.extend(_timestamp_problems(item, f"{path}[{index}]"))
    return found


def _superset_problems(record: Mapping[str, Any]) -> list[str]:
    found: list[str] = []
    for section, allowed in _CLOCK_SECTIONS.items():
        body = record.get(section)
        if isinstance(body, Mapping):
            named = {key: body[key] for key in body if key.endswith("_utc")}
            found.extend(f"{section}.{text}" for text in clocks.clock_problems(named, allowed))
    contract = record.get("contract")
    if isinstance(contract, Mapping):
        try:
            recorded = clocks.utc_z_to_micros(contract["recorded_at_utc"])
            if clocks.utc_z_to_micros(contract["delivered_at_utc"]) < recorded:
                found.append("contract.delivered_at_utc: earlier than recorded_at_utc")
        except (KeyError, ValueError):
            pass  # the timestamp and schema checks report these
    authority = record.get("authority")
    if isinstance(authority, Mapping):
        seen: dict[str, str] = {}
        for name in _AUTHORITY_LISTS:
            for identifier in authority.get(name, ()):
                if identifier in seen:
                    found.append(f"authority.{name}: {identifier!r} is also listed in {seen[identifier]}")
                seen.setdefault(identifier, name)
    projection = record.get("site_projection")
    if isinstance(projection, Mapping):
        for key in sorted(projection.get("clocks", {})):
            section, _, local_name = key.partition(".")
            utc_name = local_name[: -len("_chicago")] + "_utc"
            source = record.get(section)
            utc_value = source.get(utc_name) if isinstance(source, Mapping) else None
            if not isinstance(utc_value, str):
                found.append(f"site_projection.clocks.{key}: no {section}.{utc_name} to derive it from")
                continue
            try:
                expected = clocks.project_chicago(utc_value)
            except ValueError as exc:
                found.append(f"site_projection.clocks.{key}: {section}.{utc_name} cannot be shown in site time: {exc}")
                continue
            given = projection["clocks"][key]
            if given.get("local") != expected.local or given.get("fold") != expected.fold:
                found.append(
                    f"site_projection.clocks.{key}: expected {expected.local} with fold {expected.fold}"
                )
    return found


def same_actor(first: Any, second: Any) -> bool:
    """True when two actor identifiers name one actor. Letter case and outer spaces do not count."""
    if not isinstance(first, str) or not isinstance(second, str):
        return first == second
    return first.strip().casefold() == second.strip().casefold()


def _order_problem(record: Mapping[str, Any], later: str, earlier: str, strict: bool) -> list[str]:
    """Report ``later`` when it does not follow ``earlier``. Missing or null clocks are skipped."""
    first, second = record.get(earlier), record.get(later)
    if not isinstance(first, str) or not isinstance(second, str):
        return []
    try:
        gap = clocks.utc_z_to_micros(second) - clocks.utc_z_to_micros(first)
    except ValueError:
        return []  # the timestamp check reports the value
    if gap < 0:
        return [f"{later}: earlier than {earlier}"]
    return [f"{later}: not later than {earlier}"] if strict and gap == 0 else []


def _proposal_problems(record: Mapping[str, Any]) -> list[str]:
    return _order_problem(record, "expires_at_utc", "knowledge_cutoff_utc", strict=True)


def _outbox_problems(record: Mapping[str, Any]) -> list[str]:
    return _order_problem(record, "published_at_utc", "created_at_utc", strict=False)


def _authorization_problems(record: Mapping[str, Any]) -> list[str]:
    found: list[str] = []
    if same_actor(record.get("proposer_actor_id"), record.get("approver_actor_id")):
        found.append("approver_actor_id: the approver is the proposer")
    if record.get("approver_is_human") is not True:
        found.append("approver_is_human: must be true")
    found.extend(_order_problem(record, "authorization_expiry_utc", "authorized_at_utc", strict=True))
    return found


_SEMANTIC_CHECKS = {
    "canonical_superset": _superset_problems,
    "outbox_entry": _outbox_problems,
    "action_proposal": _proposal_problems,
    "action_authorization": _authorization_problems,
}


def problems(name: str, record: Any) -> list[str]:
    """Return every reason the record fails schema ``name``. An empty list means it is valid."""
    if name not in SCHEMA_NAMES:
        raise ValueError(f"Unknown v2 schema {name!r}")
    found = sorted(
        f"{'.'.join(str(part) for part in error.absolute_path) or '<record>'}: {error.message}"
        for error in _validator(name).iter_errors(record)
    )
    if not isinstance(record, Mapping):
        return found or ["<record>: expected an object"]
    found.extend(_timestamp_problems(record, ""))
    if not found and name in _SEMANTIC_CHECKS:
        found.extend(_SEMANTIC_CHECKS[name](record))
    return found


# A proposal in one of these states can carry no approval. PROHIBITED actions are never
# approvable and an escalated proposal needs a new decision (ADR-0056, policy/engine.py).
# DENIED and EXPIRED are terminal (ADR-0098).
UNAPPROVABLE_AUTHORITY_CLASSES = frozenset({"PROHIBITED", "ESCALATE"})
UNAPPROVABLE_STATUSES = frozenset({"DENIED", "EXPIRED", "ESCALATED"})


def authorization_binding_problems(proposal: Mapping[str, Any], authorization: Mapping[str, Any]) -> list[str]:
    """Return every reason this 2.0.0 authorization does not approve this 2.0.0 proposal.

    An empty list means an APPROVED decision by a different human actor, signed while the
    proposal was open, names this proposal, its payload digest, its branch, its proposer, its
    policy version and its approver role. ``acting_for_assignment_id`` is not compared: on the
    proposal it records who the proposer acts for, and on the authorization who the approver
    acts for (ADR-0093). The free-text ``scope`` is not compared either, because no decision
    record defines how it relates to the proposal.
    """
    found = [f"proposal.{text}" for text in problems("action_proposal", proposal)]
    found.extend(f"authorization.{text}" for text in problems("action_authorization", authorization))
    if found:
        return found
    pairs = (
        ("proposal_id", "proposal_id"),
        ("payload_digest", "proposal_payload_digest"),
        ("branch_id", "branch_id"),
        ("policy_version", "policy_version"),
    )
    for proposal_key, authorization_key in pairs:
        if proposal[proposal_key] != authorization[authorization_key]:
            found.append(f"authorization.{authorization_key}: differs from proposal.{proposal_key}")
    if not same_actor(proposal["proposer_actor_id"], authorization["proposer_actor_id"]):
        found.append("authorization.proposer_actor_id: differs from proposal.proposer_actor_id")
    if same_actor(proposal["proposer_actor_id"], authorization["approver_actor_id"]):
        found.append("authorization.approver_actor_id: the approver is the proposer of the proposal")
    if proposal["approver_role"] != authorization["approver_role"]:
        found.append("authorization.approver_role: differs from proposal.approver_role")
    if authorization["decision"] != "APPROVED":
        found.append("authorization.decision: a denial approves nothing")
    if proposal["authority_class"] in UNAPPROVABLE_AUTHORITY_CLASSES:
        found.append(f"proposal.authority_class: {proposal['authority_class']} cannot be approved")
    if proposal["status"] in UNAPPROVABLE_STATUSES:
        found.append(f"proposal.status: {proposal['status']} cannot be approved")
    signed = clocks.utc_z_to_micros(authorization["authorized_at_utc"])
    if signed >= clocks.utc_z_to_micros(proposal["expires_at_utc"]):
        found.append("authorization.authorized_at_utc: the proposal had expired")
    if signed < clocks.utc_z_to_micros(proposal["knowledge_cutoff_utc"]):
        found.append("authorization.authorized_at_utc: earlier than proposal.knowledge_cutoff_utc")
    return found


def projection_names() -> tuple[str, ...]:
    return tuple(sorted(_schema("canonical_superset")["x-ppc-projections"]))


def _projection(view: str) -> Mapping[str, Any]:
    views = _schema("canonical_superset")["x-ppc-projections"]
    if view not in views:
        raise ValueError(f"Unknown projection {view!r}")
    return views[view]


def expected_keys(view: str) -> frozenset[str]:
    """Closed key set of one consumer view, derived from the superset schema."""
    return frozenset(_projection(view)["keys"])


def _chicago_seconds(ts_utc: str) -> str:
    """Render a UTC Z clock as a Chicago wall time with offset, to the second."""
    shown = clocks.project_chicago(ts_utc)
    stamp, fraction = shown.local[:19], shown.local[20:26]
    if fraction != "000000":
        raise ValueError(f"{ts_utc} has a fraction of a second and the consumer format has none")
    return stamp + shown.utc_offset


def project(view: str, record: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return the read-only consumer view of a valid superset record."""
    found = problems("canonical_superset", record)
    if found:
        raise ValueError("; ".join(found))
    spec = _projection(view)
    source = record.get(spec["source"])
    if not isinstance(source, Mapping):
        raise ValueError(f"The record has no {spec['source']} section")
    out: dict[str, Any] = {}
    for target, origin in spec["keys"].items():
        value = source[origin]
        if origin.endswith("_utc") and spec["time"] == "chicago_offset_seconds":
            value = _chicago_seconds(value)
        out[target] = value
    return MappingProxyType(out)
