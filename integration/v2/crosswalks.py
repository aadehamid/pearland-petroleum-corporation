"""Crosswalk Assertions: what a native identifier of a source system stands for.

Decisions: ADR-0097 (no ``owl:sameAs`` between a native identifier and a canonical reference,
fail closed to ``UNRESOLVED``) and ADR-0056 (the Identity Steward decides a mapping).
Property ID: ``WM2-ONT-01``.

A Crosswalk Assertion is one dated statement of the Identity Steward. The seed file
``semantic/crosswalks/v2/crosswalk_assertions.yaml`` holds them and is reviewed in Git.
:func:`resolve` answers one question: what does this native identifier stand for at this
instant? It gives a canonical reference only when the assertions leave no doubt, and
``UNRESOLVED`` in every other case. It never picks one of several candidates, never matches a
near spelling and holds no confidence score.

:func:`compile_rows` turns the seed into the rows of the versioned table, and
:func:`rows_digest` is the SHA-256 the semantic release pins for them.
"""
from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

from integration.v2 import authority, clocks

REPO_ROOT = Path(__file__).resolve().parents[2]
SEED_PATH = REPO_ROOT / "semantic" / "crosswalks" / "v2" / "crosswalk_assertions.yaml"
SCHEMA_PATH = REPO_ROOT / "schemas" / "v2" / "crosswalk_assertion.schema.json"
COMMON_SCHEMA_PATH = REPO_ROOT / "schemas" / "v2" / "common.schema.json"
SCHEMA_VERSION = "2.0.0"

UNRESOLVED = authority.UNRESOLVED
ACCEPTED = "ACCEPTED"
CONFLICT = "CONFLICT"
IDENTITY_STEWARD = "IDENTITY_STEWARD"
# The two relations that say "this identifier is that thing". A close, broad, narrow or related
# match says the two are near each other, and ppcb:formerlyIdentified says the name is retired.
IDENTITY_RELATIONS: tuple[str, ...] = ("ppcb:identifies", "skos:exactMatch")
BANNED_RELATION = "owl:sameAs"

ROW_FIELDS: tuple[str, ...] = (
    "assertion_id",
    "source_system",
    "source_namespace",
    "native_id",
    "canonical_ref",
    "mapping_relation",
    "valid_from_utc",
    "valid_to_utc",
    "status",
    "steward_ref",
    "decision_ref",
    "provenance_class",
    "evidence_ref",
)
TABLE_FIELDS: tuple[str, ...] = ("crosswalk_release_id",) + ROW_FIELDS
_SEED_KEYS = {"schema_version", "crosswalk_release_id", "steward_ref", "assertions"}


def load_seed(path: Path = SEED_PATH) -> dict[str, Any]:
    """Read the seed file."""
    import yaml

    return yaml.safe_load(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def _validator(schema_path: Path):
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource

    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    common = json.loads(COMMON_SCHEMA_PATH.read_text(encoding="utf-8"))
    for item in (schema, common):
        Draft202012Validator.check_schema(item)
    registry = Registry().with_resources([(common["$id"], Resource.from_contents(common))])
    return Draft202012Validator(schema, registry=registry)


def schema_problems(document: Any, schema_path: Path, label: str) -> list[str]:
    """Return every way a document breaks a v2 schema, as sorted ``path: message`` lines.

    ``label`` stands for the path of a problem that concerns the whole document.
    """
    return sorted(
        f"{'/'.join(str(part) for part in error.absolute_path) or label}: {error.message}"
        for error in _validator(schema_path).iter_errors(document)
    )


def _named(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _micros(value: Any) -> Optional[int]:
    return None if value is None else clocks.utc_z_to_micros(value)


def assertion_problems(assertion: Any) -> list[str]:
    """Return every reason one assertion is not a valid Crosswalk Assertion."""
    found = schema_problems(assertion, SCHEMA_PATH, "<assertion>")
    if found or not isinstance(assertion, Mapping):
        return found
    try:
        valid_from = _micros(assertion["valid_from_utc"])
        valid_to = _micros(assertion["valid_to_utc"])
    except ValueError as exc:
        return [f"valid_from_utc/valid_to_utc: {exc}"]
    if valid_to is not None and valid_to <= valid_from:
        found.append("valid_to_utc: not later than valid_from_utc")
    return found


def seed_problems(seed: Any) -> list[str]:
    """Return every reason the seed is not a valid set of Crosswalk Assertions.

    Checked are the keys of the file, each assertion against the schema, that each interval is
    not empty, that every assertion names the steward of the file, and that the identifiers are
    unique and in ascending order, so that a review reads the file in one order.
    """
    if not isinstance(seed, Mapping):
        return ["<seed>: expected a mapping"]
    found = [f"<seed>: unexpected key {key!r}" for key in sorted(set(seed) - _SEED_KEYS, key=str)]
    found.extend(f"<seed>: missing key {key!r}" for key in sorted(_SEED_KEYS - set(seed)))
    if found:
        return found
    if seed["schema_version"] != SCHEMA_VERSION:
        found.append(f"schema_version: expected {SCHEMA_VERSION!r}")
    if not _named(seed["crosswalk_release_id"]):
        found.append("crosswalk_release_id: expected a name")
    if seed["steward_ref"] != IDENTITY_STEWARD:
        found.append(f"steward_ref: expected {IDENTITY_STEWARD!r}")
    assertions = seed["assertions"]
    if not isinstance(assertions, list) or not assertions:
        return found + ["assertions: expected a list with at least one assertion"]
    for index, assertion in enumerate(assertions):
        found.extend(f"assertions[{index}]: {problem}" for problem in assertion_problems(assertion))
    if found:
        return found
    identifiers = [assertion["assertion_id"] for assertion in assertions]
    if len(set(identifiers)) != len(identifiers):
        found.append("assertions: an assertion_id is used twice")
    if identifiers != sorted(identifiers):
        found.append("assertions: not in ascending order of assertion_id")
    return found


def _in_force(assertion: Mapping[str, Any], at: int) -> bool:
    """True when ``at`` lies in the validity of the assertion. One that lacks a clock is in force at no instant."""
    if _lacks_a_clock(assertion):
        return False
    return authority.in_half_open(_micros(assertion["valid_from_utc"]), _micros(assertion["valid_to_utc"]), at)


def _counts(assertion: Mapping[str, Any]) -> bool:
    """True for a status and a relation that decide an identity while the assertion is in force."""
    return assertion["status"] == CONFLICT or (
        assertion["status"] == ACCEPTED and assertion["mapping_relation"] in IDENTITY_RELATIONS)


def _lacks_a_clock(assertion: Mapping[str, Any]) -> bool:
    """True when the start of validity is missing or no instant, or the end is missing or is neither an instant nor null.

    Nobody can tell when such an assertion holds.
    """
    try:
        start = _micros(assertion["valid_from_utc"])
        _micros(assertion["valid_to_utc"])
    except (KeyError, TypeError, ValueError, AttributeError):
        return True
    return start is None


def resolve(
    assertions: Iterable[Mapping[str, Any]],
    *,
    source_system: str,
    source_namespace: str,
    native_id: str,
    at: int,
) -> str:
    """Return the canonical reference a native identifier stands for at ``at``, or ``UNRESOLVED``.

    The identifier resolves only when every assertion that counts names the same canonical
    reference. An assertion counts when it has this source system, this namespace and this
    exact native identifier, its status is ``ACCEPTED``, its relation is one of
    :data:`IDENTITY_RELATIONS` and ``valid_from_utc <= at < valid_to_utc``. A ``CONFLICT``
    assertion in force for the same identifier makes the answer ``UNRESOLVED`` whatever else
    is accepted. So an identifier nobody mapped, one with two accepted meanings, a retired
    name, a proposed or rejected mapping and a near match all give ``UNRESOLVED``. So does an
    identifier with an accepted assertion whose canonical reference is no text or a blank one:
    the answer is a reference or ``UNRESOLVED`` and never an empty text. An accepted or a
    conflicting assertion of the identifier whose validity cannot be read leaves doubt at every
    instant, because nobody can tell when it holds.

    The native identifier is compared exactly. Tag names and codes differ by letter case in
    real systems, and a match on another spelling would be a guess.
    """
    wanted = (source_system, source_namespace, native_id)
    if not all(_named(part) for part in wanted) or isinstance(at, bool) or not isinstance(at, int):
        return UNRESOLVED
    found: set[str] = set()
    for assertion in assertions:
        key = (assertion["source_system"], assertion["source_namespace"], assertion["native_id"])
        if key == wanted and _counts(assertion) and _lacks_a_clock(assertion):
            return UNRESOLVED
        if key != wanted or not _in_force(assertion, at):
            continue
        if assertion["status"] == CONFLICT:
            return UNRESOLVED
        if assertion["status"] == ACCEPTED and assertion["mapping_relation"] in IDENTITY_RELATIONS:
            reference = assertion["canonical_ref"]
            # An accepted assertion that names nothing, such as a blank text, leaves doubt like a second meaning does.
            if not _named(reference):
                return UNRESOLVED
            found.add(reference)
    return next(iter(found)) if len(found) == 1 else UNRESOLVED


def compile_rows(seed: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return the rows of the crosswalk table for one seed, in ascending order of assertion.

    Every row carries the release identifier of its seed, so the rows of two releases can stand
    in one table. A seed with a problem is refused.
    """
    problems = seed_problems(seed)
    if problems:
        raise ValueError("; ".join(problems))
    release = seed["crosswalk_release_id"]
    return [
        {"crosswalk_release_id": release, **{field: assertion[field] for field in ROW_FIELDS}}
        for assertion in seed["assertions"]
    ]


def rows_digest(rows: Sequence[Mapping[str, Any]]) -> str:
    """SHA-256 over the rows, each as one line of JSON with sorted keys."""
    text = "".join(json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n" for row in rows)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _arrow_table(rows: Sequence[Mapping[str, Any]]):
    import pyarrow as pa

    schema = pa.schema([pa.field(name, pa.string(), nullable=name == "valid_to_utc") for name in TABLE_FIELDS])
    return pa.Table.from_pylist([{name: row[name] for name in TABLE_FIELDS} for row in rows], schema=schema)


def write_parquet(rows: Sequence[Mapping[str, Any]], path: Path) -> None:
    """Write the rows to one Parquet file. Every column is text and only ``valid_to_utc`` may be null."""
    import pyarrow.parquet as pq

    pq.write_table(_arrow_table(rows), path)


def append_delta(rows: Sequence[Mapping[str, Any]], table_path: Path) -> int:
    """Append one crosswalk release to the Delta table and return the table version it made.

    A release that is already in the table is refused, so one release identifier names one set
    of rows for good.
    """
    from deltalake import DeltaTable, write_deltalake

    releases = {row["crosswalk_release_id"] for row in rows}
    if len(releases) != 1:
        raise ValueError("The rows of exactly one crosswalk release are appended at a time")
    if DeltaTable.is_deltatable(str(table_path)):
        stored = DeltaTable(str(table_path)).to_pyarrow_table(columns=["crosswalk_release_id"])
        if releases & set(stored.column("crosswalk_release_id").to_pylist()):
            raise ValueError(f"Crosswalk release {next(iter(releases))!r} is already in the table")
    write_deltalake(str(table_path), _arrow_table(rows), mode="append")
    return DeltaTable(str(table_path)).version()


def read_delta(table_path: Path, crosswalk_release_id: str) -> list[dict[str, Any]]:
    """Return the rows of one release from the Delta table, in ascending order of assertion."""
    from deltalake import DeltaTable

    rows = DeltaTable(str(table_path)).to_pyarrow_table().to_pylist()
    return sorted(
        (row for row in rows if row["crosswalk_release_id"] == crosswalk_release_id),
        key=lambda row: row["assertion_id"],
    )
