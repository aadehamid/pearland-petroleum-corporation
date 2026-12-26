"""The World Model v2 semantic release: one graph, eight release gates, three engines.

Decision: ADR-0097 (four ontology layers, map before import, no ``owl:sameAs`` for identity,
eight gates and a loss report before each ``semantic_release``). Property ID: ``WM2-ONT-01``.

The release graph is the hand-written gate scenario, the Crosswalk Assertions of the seed
file, one answer record for each probe of the scenario, and the class memberships that follow
from ``rdfs:subClassOf`` in the bridge ontology. That last step is the whole reasoning
profile: nothing else is inferred, and :func:`build_release` stops when a file or the graph
holds an ``owl:imports`` statement.

Each gate is asked three ways. ``pyshacl`` validates the graph against the shapes, Oxigraph
answers the SPARQL queries, and Relate answers the Cypher queries over the property-graph
projection that :func:`project_lpg` makes. :func:`row_problems` compares an answer with the
rows written by hand in ``semantic/gates/v2/expected_rows.json``. :func:`loss_report` states
what the projection keeps, what it keeps only in its catalog and what it does not carry.

The rule that ties the engines together is this. On a graph that conforms to the shapes,
Oxigraph and Relate return the same rows, and the Python rules give the same answers where
one applies: ``authority.access_decision`` for the access probes and
``authority.lot_release_in_force`` for the lots, both of ``WM2-02``, and
``crosswalks.resolve`` of this ticket for the resolution probes. ``pyshacl`` refuses every
other graph. The engines read a value differently in a few ways: Relate holds two values of
one property as a list, an instant as text and a statement about a thing that is no record as
nothing at all, and the two rules of ``WM2-02`` compare a name after trimming it and folding
its letter case. ``crosswalks.resolve`` compares an identifier as written. The shapes therefore allow each value the gates read
once and with one datatype, they allow each name that the two rules of ``WM2-02`` fold in one
spelling, and they allow no subject that is no record.
``tests/test_wm2_03_semantic_release.py`` changes the graph one statement at a time to check
the rule, and ``tests/test_wm2_03_relate_live.py`` does the same with Relate itself.

The three graph packages are imported inside the functions that need them, so importing this
module needs none of them.
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from integration.v2 import authority, clocks, crosswalks

REPO_ROOT = Path(__file__).resolve().parents[2]
ONTOLOGY_PATH = REPO_ROOT / "semantic" / "ontology" / "v2" / "ppc_bridge.ttl"
SHAPES_PATH = REPO_ROOT / "semantic" / "shapes" / "v2" / "ppc_bridge.shacl.ttl"
GATES_DIR = REPO_ROOT / "semantic" / "gates" / "v2"
SCENARIO_PATH = GATES_DIR / "scenario.ttl"
EXPECTED_ROWS_PATH = GATES_DIR / "expected_rows.json"
SPARQL_DIR = GATES_DIR / "sparql"
CYPHER_DIR = GATES_DIR / "cypher"

BRIDGE = "https://ppc.local/ontology/bridge#"
RECORDS = "https://ppc.local/id/"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
XSD = "http://www.w3.org/2001/XMLSchema#"
REASONING_PROFILE = "rdfs:subClassOf closure of rdf:type over the bridge ontology, and nothing else"

# How a term of another namespace is named in the property graph. A bridge term keeps its bare
# local name. A term of a namespace that is not listed here is not projected and is reported.
LPG_PREFIXES: tuple[tuple[str, str], ...] = (
    (BRIDGE, ""),
    ("http://www.w3.org/ns/prov#", "prov_"),
    ("http://www.w3.org/2004/02/skos/core#", "skos_"),
    ("https://w3id.org/ds-bp/ontology/", "dsbp_"),
    ("http://www.w3.org/2002/07/owl#", "owl_"),
    ("http://www.w3.org/2000/01/rdf-schema#", "rdfs_"),
)
RELEASE_DIR = REPO_ROOT / "semantic" / "release" / "v2"
MANIFEST_PATH = RELEASE_DIR / "semantic_release.json"
LOSS_REPORT_PATH = RELEASE_DIR / "loss_report.json"
RELATE_EVIDENCE_PATH = RELEASE_DIR / "relate_evidence.json"
ADAPTER_PATH = REPO_ROOT / "semantic" / "adapters" / "v2" / "epm.adapter.json"
ADAPTER_SCHEMA_PATH = REPO_ROOT / "schemas" / "v2" / "semantic_adapter_v2.schema.json"
OWL_IMPORTS = "http://www.w3.org/2002/07/owl#imports"
# The shape that lets every value be stated once and with one datatype.
VALUE_SHAPE = "https://ppc.local/shapes/bridge#OneValueOneDatatypeOneSpelling"
MANIFEST_SCHEMA_PATH = REPO_ROOT / "schemas" / "v2" / "semantic_release.schema.json"
SEMANTIC_RELEASE_VERSION = "2.0.0"
PROPERTY_ID = "WM2-ONT-01"
# The exact versions the release is built and gated with. scripts/check.sh installs these.
ENGINE_PACKAGES: tuple[tuple[str, str], ...] = (("rdflib", "7.6.0"), ("pyshacl", "0.40.2"), ("pyoxigraph", "0.5.14"))
HOLDOUT_SPLIT = "r25_holdout"
OPEN_SPLITS: tuple[str, ...] = ("development", "validation")
RELATE_VERSION = "1.4.0"
# Cypher multiplies two decimals as binary floating-point numbers. An answer from Relate equals
# an expected decimal when the two agree to this many significant digits.
CYPHER_DECIMAL_DIGITS = 12

_ASSERTION_PROPERTIES: tuple[tuple[str, str], ...] = (
    ("assertion_id", "recordId"),
    ("source_system", "sourceSystem"),
    ("source_namespace", "sourceNamespace"),
    ("native_id", "nativeId"),
    ("canonical_ref", "canonicalRef"),
    ("mapping_relation", "mappingRelation"),
    ("status", "status"),
    ("steward_ref", "stewardRef"),
    ("decision_ref", "decisionRef"),
    ("provenance_class", "provenanceClass"),
    ("evidence_ref", "evidenceRef"),
)


# ---------------------------------------------------------------------------------------
# The release graph
# ---------------------------------------------------------------------------------------

def utc_text(literal: Any) -> str:
    """Return an ``xsd:dateTime`` literal as UTC ``Z`` text with six fractional digits."""
    value = literal.toPython()
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError(f"{literal!r} is not an instant with a time zone")
    return clocks.format_utc_z(value.astimezone(timezone.utc))


def _instant(text: str):
    import rdflib

    return rdflib.Literal(clocks.parse_utc_z(text))


def _load_turtle(path: Path):
    import rdflib

    graph = rdflib.Graph()
    graph.parse(path, format="turtle")
    return graph


def load_scenario(path: Path = SCENARIO_PATH):
    """Read the hand-written gate scenario."""
    return _load_turtle(path)


def load_ontology(path: Path = ONTOLOGY_PATH):
    """Read the bridge ontology."""
    return _load_turtle(path)


def add_assertions(graph: Any, seed: Mapping[str, Any]) -> None:
    """Add each Crosswalk Assertion of the seed to the graph as one record.

    The canonical reference stays a text. It is never made an IRI, so no engine can read a
    link from a native identifier to a canonical thing as an identity between two nodes.
    """
    import rdflib

    bridge = rdflib.Namespace(BRIDGE)
    for assertion in seed["assertions"]:
        node = rdflib.URIRef(f"{RECORDS}crosswalk-assertion/{assertion['assertion_id']}")
        graph.add((node, rdflib.RDF.type, bridge.CrosswalkAssertion))
        for field, name in _ASSERTION_PROPERTIES:
            graph.add((node, bridge[name], rdflib.Literal(assertion[field])))
        graph.add((node, bridge.validFromUtc, _instant(assertion["valid_from_utc"])))
        if assertion["valid_to_utc"] is not None:
            graph.add((node, bridge.validUntilUtc, _instant(assertion["valid_to_utc"])))


def _values(graph: Any, node: Any, name: str) -> list[Any]:
    import rdflib

    return [] if node is None else list(graph.objects(node, rdflib.URIRef(BRIDGE + name)))


def _one(graph: Any, node: Any, name: str) -> Any:
    """Return the value of a bridge property of a record, or ``None`` when it has none or more than one.

    The Python rules read a record the way the shapes allow it to be written. Two values of
    one property name no value, so a rule that needs the value fails closed. Picking one of
    the two would make the answer depend on the order the graph happens to return them in.
    """
    values = _values(graph, node, name)
    return values[0] if len(values) == 1 else None


def _text(graph: Any, node: Any, name: str) -> Optional[str]:
    """Return the one ``xsd:string`` value of a property, or ``None`` when the record holds no such value."""
    import rdflib

    value = _one(graph, node, name)
    if not isinstance(value, rdflib.Literal) or value.language is not None:
        return None
    if value.datatype is not None and str(value.datatype) != XSD + "string":
        return None
    return str(value)


def _clock(graph: Any, node: Any, name: str) -> Optional[str]:
    """Return the one instant of a property as UTC ``Z`` text, or ``None`` when the record holds no such instant."""
    import rdflib

    value = _one(graph, node, name)
    if not isinstance(value, rdflib.Literal) or str(value.datatype) != XSD + "dateTime":
        return None
    try:
        return utc_text(value)
    except (ValueError, OverflowError):
        return None


def _unreadable(graph: Any, node: Any, name: str) -> bool:
    """True when a record holds a clock property and :func:`_clock` cannot read one instant from it."""
    return bool(_values(graph, node, name)) and _clock(graph, node, name) is None


def _of_class(graph: Any, name: str) -> list[Any]:
    import rdflib

    return sorted(graph.subjects(rdflib.RDF.type, rdflib.URIRef(BRIDGE + name)))


def grant_records(graph: Any) -> list[dict[str, Any]]:
    """Return the Access Grants of the graph as the records ``authority.access_decision`` reads.

    A grant that holds only one of its two revocation instants has no known start of
    revocation, and neither has a grant with a revocation instant that cannot be read. Such an
    ALLOW grant is left out, so it gives nothing. Such a grant with any other effect is kept as
    not revoked, so it still denies. The SPARQL and Cypher queries apply the same rule to half
    a revocation, and a shape reports the record.

    A clock the graph does not hold as one instant is left out of the record. Nobody can tell
    when such a record holds, so ``authority.access_decision`` lets it allow nothing and lets
    it still deny. The end of validity is the one clock a grant may lack: without it the grant
    has no end. With an end that cannot be read, the field is left out and the grant is not
    open-ended.
    """
    records = []
    for node in _of_class(graph, "AccessGrant"):
        revoked = _clock(graph, node, "revocationRecordedAtUtc")
        effective = _clock(graph, node, "revocationEffectiveAtUtc")
        half = (revoked is None) != (effective is None) or any(
            _unreadable(graph, node, name) for name in ("revocationRecordedAtUtc", "revocationEffectiveAtUtc"))
        if half and _text(graph, node, "effect") == authority.ALLOW:
            continue
        record = {
            "record_kind": authority.ACCESS_GRANT,
            "grant_id": _text(graph, node, "recordId"),
            "principal": {"kind": "PERSON", "id": _text(graph, node, "principalPersonId")},
            "action": _text(graph, node, "action"),
            "resource": _text(graph, _one(graph, node, "ofDataset"), "recordId"),
            "channel": _text(graph, node, "channel"),
            "effect": _text(graph, node, "effect"),
            "revocation": None if half or revoked is None else {"recorded_at_utc": revoked, "effective_at_utc": effective},
        }
        record.update(_stored_clocks(graph, node))
        records.append(record)
    return records


def _stored_clocks(graph: Any, node: Any) -> dict[str, Optional[str]]:
    """Return the three clocks of a grant or a release, each only when the graph holds it as one instant."""
    clocks_found: dict[str, Optional[str]] = {}
    for field, name in (("recorded_at_utc", "recordedAtUtc"), ("valid_from_utc", "validFromUtc")):
        instant = _clock(graph, node, name)
        if instant is not None:
            clocks_found[field] = instant
    if not _unreadable(graph, node, "validUntilUtc"):
        clocks_found["valid_until_utc"] = _clock(graph, node, "validUntilUtc")
    return clocks_found


def split_readable(data_split: Any, include_holdout: Any) -> bool:
    """True when a dataset of this split may be read at all.

    The development and validation splits are open. The hold-out split is readable only when
    the request sets the flag to the boolean ``True``. Any other split name is closed.
    """
    if data_split in OPEN_SPLITS:
        return True
    return data_split == HOLDOUT_SPLIT and include_holdout is True


def access_answer(graph: Any, probe: Any) -> str:
    """Answer one access probe of the graph with ``ALLOW`` or ``DENY``.

    The grants are judged by ``authority.access_decision`` at the instant of the probe. The
    split rule of :func:`split_readable` is applied on top, so a grant on hold-out data opens
    nothing without the flag. A probe that does not name one instant is denied.
    """
    import rdflib

    dataset = _one(graph, probe, "ofDataset")
    flag = _one(graph, probe, "includeHoldout")
    asked_at = _clock(graph, probe, "atUtc")
    if asked_at is None:
        return authority.DENY
    at = clocks.utc_z_to_micros(asked_at)
    decision = authority.access_decision(
        grant_records(graph),
        person_id=_text(graph, probe, "principalPersonId"),
        role_names=[],
        action=_text(graph, probe, "action"),
        resource=_text(graph, dataset, "recordId"),
        channel=_text(graph, probe, "channel"),
        requested_cutoff=at,
        session_cutoff=at,
        session_expires_at=at + 1,
        server_now=at,
    )
    asked = flag.toPython() if isinstance(flag, rdflib.Literal) and str(flag.datatype) == XSD + "boolean" else None
    readable = split_readable(_text(graph, dataset, "dataSplit"), asked)
    return decision if readable else authority.DENY


def assertion_records(graph: Any) -> list[dict[str, Any]]:
    """Return the Crosswalk Assertions of the graph as the records ``crosswalks.resolve`` reads.

    The records are read back from the graph, so the Python rule judges the statements the
    other engines read. A start or an end of validity that cannot be read as one instant is
    left out, and ``crosswalks.resolve`` then leaves the identifier in doubt.
    """
    records = []
    for node in _of_class(graph, "CrosswalkAssertion"):
        record: dict[str, Any] = {field: _text(graph, node, name) for field, name in _ASSERTION_PROPERTIES}
        starts = _clock(graph, node, "validFromUtc")
        if starts is not None:
            record["valid_from_utc"] = starts
        if not _unreadable(graph, node, "validUntilUtc"):
            record["valid_to_utc"] = _clock(graph, node, "validUntilUtc")
        records.append(record)
    return records


def identity_answer(graph: Any, probe: Any, assertions: Optional[Sequence[Mapping[str, Any]]] = None) -> str:
    """Answer one resolution probe of the graph through ``crosswalks.resolve``.

    A probe that does not name one instant asks about no instant and stays ``UNRESOLVED``.
    """
    asked_at = _clock(graph, probe, "atUtc")
    return crosswalks.resolve(
        assertion_records(graph) if assertions is None else assertions,
        source_system=_text(graph, probe, "sourceSystem"),
        source_namespace=_text(graph, probe, "sourceNamespace"),
        native_id=_text(graph, probe, "nativeId"),
        at=None if asked_at is None else clocks.utc_z_to_micros(asked_at),
    )


def release_records(graph: Any) -> list[dict[str, Any]]:
    """Return the Release Authorizations of the graph as the records ``authority.lot_release_in_force`` reads.

    A release with half a revocation, or with a revocation instant that cannot be read, has
    no ``revocation`` field, so it is in force at no instant. A clock the graph does not hold
    as one instant is left out in the same way.
    """
    records = []
    for node in _of_class(graph, "ReleaseAuthorization"):
        revoked = _clock(graph, node, "revocationRecordedAtUtc")
        effective = _clock(graph, node, "revocationEffectiveAtUtc")
        half = (revoked is None) != (effective is None) or any(
            _unreadable(graph, node, name) for name in ("revocationRecordedAtUtc", "revocationEffectiveAtUtc"))
        record: dict[str, Any] = {
            "record_kind": authority.RELEASE_AUTHORIZATION,
            "lot_id": _text(graph, _one(graph, node, "forLot"), "recordId"),
            "disposition": _text(graph, node, "disposition"),
            "issuer_role": _text(graph, node, "issuerRole"),
            "issuer_person_id": _text(graph, node, "issuedBy"),
            "requested_by_person_id": _text(graph, node, "requestedBy"),
        }
        record.update(_stored_clocks(graph, node))
        if not half:
            record["revocation"] = None if revoked is None else {"recorded_at_utc": revoked, "effective_at_utc": effective}
        records.append(record)
    return records


def release_issuer_roles(graph: Any) -> list[str]:
    """Return the roles an Authority Policy of the graph lets issue a Release Authorization."""
    roles = set()
    for node in _of_class(graph, "AuthorityPolicy"):
        role = _text(graph, node, "roleName")
        if _text(graph, node, "authority") == "ISSUE_RELEASE_AUTHORIZATION" and role is not None:
            roles.add(role)
    return sorted(roles)


def release_answers(graph: Any, issuer_roles: Optional[Sequence[str]] = None) -> dict[str, bool]:
    """Answer, for each Lot of the graph, whether ``authority.lot_release_in_force`` clears it at its instant.

    ``issuer_roles`` are the roles that may issue a release. Without them the Authority
    Policies of the graph name the roles. A Lot without one identifier or one instant is left out.
    """
    roles = release_issuer_roles(graph) if issuer_roles is None else list(issuer_roles)
    releases = release_records(graph)
    answers = {}
    for lot in _of_class(graph, "Lot"):
        name, asked_at = _text(graph, lot, "recordId"), _clock(graph, lot, "atUtc")
        if name is None or asked_at is None:
            continue
        answers[name] = authority.lot_release_in_force(
            releases, lot_id=name, disposition=_text(graph, lot, "disposition"),
            at=clocks.utc_z_to_micros(asked_at), issuer_roles=roles)
    return answers


def add_answers(graph: Any) -> None:
    """Add one answer record for each probe of the graph, computed by the Python rules.

    A probe without one record identifier gets no answer, and a shape reports the probe.
    """
    import rdflib

    bridge = rdflib.Namespace(BRIDGE)
    assertions = assertion_records(graph)
    answers = (
        ("ResolutionProbe", "IdentityResolution", "identity-resolution", "IR-", bridge.resolvedRef,
         lambda probe: identity_answer(graph, probe, assertions)),
        ("AccessProbe", "AccessDecisionRecord", "access-decision", "AD-", bridge.decision,
         lambda probe: access_answer(graph, probe)),
    )
    for probe_class, answer_class, folder, prefix, answer_property, answer in answers:
        for probe in _of_class(graph, probe_class):
            name = _text(graph, probe, "recordId")
            if name is None:
                continue
            node = rdflib.URIRef(f"{RECORDS}{folder}/{name}")
            graph.add((node, rdflib.RDF.type, bridge[answer_class]))
            graph.add((node, bridge.recordId, rdflib.Literal(prefix + name)))
            graph.add((node, bridge.answersProbe, probe))
            graph.add((node, answer_property, rdflib.Literal(answer(probe))))
            graph.add((node, bridge.provenanceClass, rdflib.Literal("DERIVED")))


def add_class_closure(graph: Any, ontology: Any) -> None:
    """Give every record the classes that follow from ``rdfs:subClassOf`` in the ontology."""
    import rdflib

    for subject, cls in list(graph.subject_objects(rdflib.RDF.type)):
        for parent in ontology.transitive_objects(cls, rdflib.RDFS.subClassOf):
            graph.add((subject, rdflib.RDF.type, parent))


def stated_graph(scenario: Any = None, seed: Optional[Mapping[str, Any]] = None):
    """Build the graph of what was stated: the gate scenario and the Crosswalk Assertions of the seed.

    It holds no answer and no inferred class yet. :func:`release_graph` adds both.
    """
    import rdflib

    seed = crosswalks.load_seed() if seed is None else seed
    problems = crosswalks.seed_problems(seed)
    if problems:
        raise ValueError("; ".join(problems))
    graph = rdflib.Graph()
    for triple in (load_scenario() if scenario is None else scenario):
        graph.add(triple)
    add_assertions(graph, seed)
    return graph


def release_graph(scenario: Any = None, seed: Optional[Mapping[str, Any]] = None, ontology: Any = None, stated: Any = None):
    """Build the release graph. Each part can be replaced, which is how the controls change one.

    ``stated`` replaces the scenario and the seed together with a graph :func:`stated_graph`
    made, which is how the differential tests change one statement before the answers are computed.
    """
    graph = stated_graph(scenario, seed) if stated is None else stated
    add_answers(graph)
    add_class_closure(graph, load_ontology() if ontology is None else ontology)
    return graph


def _canonical_object(term: Any) -> tuple[str, str]:
    """Return one comparable form of an object: its kind and its value as text."""
    import rdflib

    if isinstance(term, rdflib.URIRef):
        return ("iri", str(term))
    if isinstance(term, rdflib.BNode):
        # The release graph holds no blank node. One that got in is kept apart from every text and IRI.
        return ("blank node", str(term))
    datatype = str(term.datatype) if term.datatype is not None else XSD + "string"
    if datatype == XSD + "dateTime":
        try:
            return (datatype, utc_text(term))
        except (ValueError, OverflowError):
            # No instant with a time zone. The text is kept as written, and a shape reports the record.
            return (datatype, str(term))
    if term.language is not None:
        return ("@" + term.language, str(term))
    return (datatype, str(term))


def canonical_triples(graph: Any) -> list[tuple[str, str, str, str]]:
    """Return the triples of the graph as sorted ``(subject, predicate, kind, value)`` rows."""
    return sorted((str(s), str(p)) + _canonical_object(o) for s, p, o in graph)


def graph_digest(graph: Any) -> str:
    """SHA-256 over :func:`canonical_triples`, one JSON line for each triple."""
    return _sha256_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in canonical_triples(graph)))


# ---------------------------------------------------------------------------------------
# Expected rows and the comparison
# ---------------------------------------------------------------------------------------

def load_expected(path: Path = EXPECTED_ROWS_PATH) -> dict[str, dict[str, Any]]:
    """Return the hand-written expectation of each query, by query name."""
    document = json.loads(path.read_text(encoding="utf-8"))
    found: dict[str, dict[str, Any]] = {}
    for gate_name, gate in document["gates"].items():
        for query_name, query in gate["queries"].items():
            if query_name in found:
                raise ValueError(f"Query {query_name!r} is named in two gates")
            found[query_name] = {"gate": gate_name, **query}
    return found


def load_expected_records(path: Path = EXPECTED_ROWS_PATH) -> dict[str, frozenset[str]]:
    """Return the classes the release graph must give each of its records, by the IRI of the record."""
    found: dict[str, frozenset[str]] = {}
    for classes, records in json.loads(path.read_text(encoding="utf-8"))["records"].items():
        for record in records:
            node = record if "://" in record else RECORDS + record  # an upstream concept keeps its own IRI
            if node in found:
                raise ValueError(f"Record {record!r} is listed twice")
            found[node] = frozenset(classes.split())
    return found


def record_problems(graph: Any, expected: Optional[Mapping[str, frozenset[str]]] = None) -> list[str]:
    """Return each record that the graph lacks, has besides the listed ones, or gives other classes.

    The shapes and the queries read the records of one class. They cannot see that a record
    left its class when no other record points to it, so the list of records is compared too.
    """
    from rdflib import RDF

    expected = load_expected_records() if expected is None else expected
    got = {str(node): frozenset(map(str, graph.objects(node, RDF.type))) for node in set(graph.subjects())}
    found = [f"record is missing: {node}" for node in expected.keys() - got.keys()]
    found += [f"record is not listed: {node}" for node in got.keys() - expected.keys()]
    found += [f"record has other classes: {node} is {' '.join(sorted(got[node])) or 'of no class'}"
              for node in expected.keys() & got.keys() if got[node] != expected[node]]
    return sorted(found)


def _finite_decimal(value: Any, source: str) -> Decimal:
    """Return a text or a whole number as a decimal, and refuse anything that is no finite number.

    ``Infinity`` and ``NaN`` are decimals to Python. Neither is an amount, and a comparison to
    a number of significant digits would take an infinite value as equal to every number.
    """
    try:
        number = Decimal(value)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{source} gave {value!r} in a decimal column, which is no number") from exc
    if not number.is_finite():
        raise ValueError(f"{source} gave {value!r} in a decimal column, which is no finite number")
    return number


def _typed(value: Any, datatype: str) -> Any:
    """Return an expected cell as the value an engine must give for it."""
    if value is None:
        return None
    if datatype == "decimal":
        if not isinstance(value, str):
            raise ValueError(f"Expected cell {value!r} is not written as decimal text")
        return _finite_decimal(value, "The expected rows")
    wanted = {"string": str, "integer": int, "boolean": bool}[datatype]
    # bool is a kind of int in Python, so the exact type is compared.
    if type(value) is not wanted:
        raise ValueError(f"Expected cell {value!r} is not written as {datatype}")
    return value


def expected_rows(query: Mapping[str, Any]) -> list[tuple[Any, ...]]:
    """Return the expected rows of one query as typed tuples."""
    datatypes = query["datatypes"]
    if len(datatypes) != len(query["columns"]):
        raise ValueError("A query needs one datatype for each column")
    rows = []
    for row in query["rows"]:
        if len(row) != len(datatypes):
            raise ValueError(f"Row {row!r} does not have one cell for each column")
        rows.append(tuple(_typed(cell, datatype) for cell, datatype in zip(row, datatypes)))
    return rows


def _cell_kind(value: Any) -> str:
    if value is None:
        return "null"
    return {str: "string", int: "integer", bool: "boolean", Decimal: "decimal"}.get(type(value), type(value).__name__)


def _same_cell(got: Any, wanted: Any, decimal_digits: Optional[int]) -> bool:
    if _cell_kind(got) != _cell_kind(wanted):
        return False
    if isinstance(wanted, Decimal):
        # An infinite value or NaN equals nothing, itself included.
        if not (got.is_finite() and wanted.is_finite()):
            return False
        if decimal_digits is not None:
            scale = max(abs(wanted), abs(got))
            return scale == 0 or abs(got - wanted) <= scale * Decimal(10) ** -decimal_digits
    return got == wanted


def row_problems(
    got: Sequence[Sequence[Any]], query: Mapping[str, Any], *, decimal_digits: Optional[int] = None
) -> list[str]:
    """Return every difference between an answer and the expected rows of a query.

    The answer must hold the expected rows and no other, each as often as expected, and every
    cell must have the expected datatype. Rows are compared in sorted order, so the order an
    engine returns them in does not count. ``decimal_digits`` is ``None`` for an exact
    comparison of decimals and a number of significant digits otherwise.
    """
    width = len(query["columns"])
    found = [f"row {row!r} has {len(row)} cells and the query has {width} columns" for row in got if len(row) != width]
    if found:
        return found
    return row_differences(got, expected_rows(query), decimal_digits=decimal_digits)


def row_differences(
    got: Sequence[Sequence[Any]], wanted: Sequence[Sequence[Any]], *, decimal_digits: Optional[int] = None
) -> list[str]:
    """Return every difference between two lists of typed rows, whatever order each is in.

    ``wanted`` is the side the wording calls expected. :func:`row_problems` passes the
    hand-written rows there. The tests that compare two engines pass the rows of Oxigraph.
    """
    found: list[str] = []

    def order(row: Sequence[Any]) -> tuple[Any, ...]:
        return tuple((_cell_kind(cell), "" if cell is None else str(cell)) for cell in row)

    got_sorted = sorted((tuple(row) for row in got), key=order)
    wanted_sorted = sorted((tuple(row) for row in wanted), key=order)
    if len(got_sorted) != len(wanted_sorted):
        found.append(f"{len(got_sorted)} rows returned and {len(wanted_sorted)} expected")
    unmatched = list(got_sorted)
    for row in wanted_sorted:
        match = next(
            (other for other in unmatched
             if len(other) == len(row) and all(_same_cell(a, b, decimal_digits) for a, b in zip(other, row))),
            None,
        )
        if match is None:
            found.append(f"expected row is missing: {_shown(row)}")
        else:
            unmatched.remove(match)
    found.extend(f"unexpected row: {_shown(row)}" for row in unmatched)
    return found


def _shown(row: Sequence[Any]) -> str:
    return "(" + ", ".join("null" if cell is None else f"{cell!s} [{_cell_kind(cell)}]" for cell in row) + ")"


# ---------------------------------------------------------------------------------------
# pyshacl
# ---------------------------------------------------------------------------------------

def shacl_violations(graph: Any, shapes_path: Path = SHAPES_PATH) -> list[tuple[str, str, str]]:
    """Validate the graph and return ``(shape, focus node, message)`` for each violation, sorted.

    No inference runs inside ``pyshacl``: the graph already holds its class closure, and the
    ontology is not mixed in, so a shape judges exactly the triples the other engines read.
    A graph that holds an ``xsd:decimal`` that is no finite number, such as ``NaN``, is
    refused for that alone.
    """
    import pyshacl
    import rdflib

    not_finite = sorted(
        (str(subject), str(predicate)) for subject, predicate, value in graph
        if isinstance(value, rdflib.Literal) and str(value.datatype) == XSD + "decimal"
        and not (isinstance(value.value, Decimal) and value.value.is_finite())
    )
    if not_finite:
        # pyshacl 0.40.2 raises when a range constraint meets such a value, so the graph is refused before
        # pyshacl runs. The finding carries the name of the shape whose pattern refuses the value.
        return [(VALUE_SHAPE, subject, f"{predicate} holds an xsd:decimal that is no finite number") for subject, predicate in not_finite]
    shapes = _load_turtle(shapes_path)
    _, report, _ = pyshacl.validate(graph, shacl_graph=shapes, inference="none", advanced=True, allow_warnings=False)
    sh = rdflib.Namespace("http://www.w3.org/ns/shacl#")
    found = []
    for result in report.subjects(rdflib.RDF.type, sh.ValidationResult):
        shape = report.value(result, sh.sourceShape)
        parent = next(iter(shapes.subjects(sh.property, shape)), None) or next(iter(shapes.subjects(sh.sparql, shape)), None)
        named = shape if isinstance(shape, rdflib.URIRef) else parent
        messages = sorted(str(message) for message in report.objects(result, sh.resultMessage))
        found.append((str(named), str(report.value(result, sh.focusNode)), messages[0] if messages else ""))
    return sorted(found)


# ---------------------------------------------------------------------------------------
# Oxigraph SPARQL
# ---------------------------------------------------------------------------------------

def oxigraph_store(graph: Any):
    """Load the release graph into an in-memory Oxigraph store."""
    import pyoxigraph

    store = pyoxigraph.Store()
    store.load(graph.serialize(format="nt", encoding="utf-8"), format=pyoxigraph.RdfFormat.N_TRIPLES)
    return store


def _sparql_value(term: Any) -> Any:
    import pyoxigraph

    if term is None:
        return None
    if not isinstance(term, pyoxigraph.Literal):
        raise ValueError(f"A gate query returned {term!r}, which is not a literal")
    datatype = term.datatype.value
    if datatype == XSD + "string":
        return term.value
    if datatype == XSD + "integer":
        return int(term.value)
    if datatype == XSD + "boolean":
        return term.value == "true"
    if datatype == XSD + "decimal":
        return _finite_decimal(term.value, "Oxigraph")
    raise ValueError(f"A gate query returned a value of datatype {datatype}")


def sparql_rows(store: Any, query_text: str, columns: Sequence[str]) -> list[tuple[Any, ...]]:
    """Run one SELECT query and return its rows as typed tuples in the order of ``columns``."""
    solutions = store.query(query_text)
    names = [variable.value for variable in solutions.variables]
    if names != list(columns):
        raise ValueError(f"The query selects {names} and the expected columns are {list(columns)}")
    return [tuple(_sparql_value(solution[name]) for name in names) for solution in solutions]


def sparql_gate_problems(graph: Any, expected: Optional[Mapping[str, Mapping[str, Any]]] = None) -> dict[str, list[str]]:
    """Run every SPARQL gate query on the graph and return the differences, by query name."""
    expected = load_expected() if expected is None else expected
    store = oxigraph_store(graph)
    found = {}
    for name, query in expected.items():
        text = (SPARQL_DIR / f"{name}.rq").read_text(encoding="utf-8")
        try:
            rows = sparql_rows(store, text, query["columns"])
        except ValueError as exc:
            found[name] = [f"Oxigraph returns a value its column cannot take: {exc}"]
            continue
        found[name] = row_problems(rows, query)
    return found


# ---------------------------------------------------------------------------------------
# The property-graph projection and its loss report
# ---------------------------------------------------------------------------------------

def _lpg_name(iri: str) -> Optional[str]:
    for namespace, prefix in LPG_PREFIXES:
        if iri.startswith(namespace):
            local = iri[len(namespace):]
            if local and all(part.isidentifier() for part in local.split("-")) and "/" not in local:
                return prefix + local.replace("-", "_")
    return None


def _lpg_value(term: Any) -> tuple[Any, str]:
    """Return a literal as a property value and the datatype the catalog keeps for it."""
    kind, value = _canonical_object(term)
    if kind == XSD + "boolean":
        return term.toPython() is True, kind
    if kind == XSD + "integer":
        return int(value), kind
    return value, kind


def project_lpg(graph: Any) -> dict[str, Any]:
    """Project the release graph to nodes, relationships and a catalog.

    A subject with a class is a node, and each class is a label. A statement between two nodes
    is a relationship. Every other statement is a property of its subject. ``xsd:dateTime`` is
    kept as UTC ``Z`` text of fixed width, ``xsd:decimal`` as its decimal text, and an IRI
    that names no node as its text. The catalog records, for each label, relationship type
    and property name, the IRI it stands for, and for each property the datatype of its
    values. With the catalog the graph can be rebuilt, which :func:`loss_report` checks.
    """
    import rdflib

    type_iri = rdflib.RDF.type
    node_iris = {str(subject) for subject in graph.subjects(type_iri, None) if isinstance(subject, rdflib.URIRef)}
    nodes: dict[str, dict[str, Any]] = {iri: {"iri": iri, "labels": set(), "properties": {}} for iri in node_iris}
    relationships: set[tuple[str, str, str]] = set()
    catalog: dict[str, dict[str, Any]] = {"labels": {}, "relationship_types": {}, "properties": {}}
    not_projected: list[dict[str, str]] = []

    def skip(subject: Any, predicate: Any, obj: Any, reason: str) -> None:
        not_projected.append({"subject": str(subject), "predicate": str(predicate), "object": str(obj), "reason": reason})

    for subject, predicate, obj in sorted(graph, key=lambda triple: tuple(str(part) for part in triple)):
        source = str(subject)
        if isinstance(subject, rdflib.BNode) or isinstance(obj, rdflib.BNode):
            skip(subject, predicate, obj, "a blank node is no record and no value")
            continue
        if source not in nodes:
            skip(subject, predicate, obj, "the subject has no class and so is no node")
            continue
        if predicate == type_iri:
            label = _lpg_name(str(obj))
            if label is None:
                skip(subject, predicate, obj, "the class is of a namespace the projection does not name")
                continue
            if catalog["labels"].setdefault(label, str(obj)) != str(obj):
                skip(subject, predicate, obj, "the label already stands for another class")
                continue
            nodes[source]["labels"].add(label)
            continue
        name = _lpg_name(str(predicate))
        if name is None:
            skip(subject, predicate, obj, "the predicate is of a namespace the projection does not name")
            continue
        if isinstance(obj, rdflib.URIRef) and str(obj) in nodes:
            if catalog["relationship_types"].setdefault(name, str(predicate)) != str(predicate):
                skip(subject, predicate, obj, "the relationship type already stands for another predicate")
                continue
            relationships.add((source, name, str(obj)))
            continue
        value, datatype = (str(obj), "iri") if isinstance(obj, rdflib.URIRef) else _lpg_value(obj)
        known = catalog["properties"].setdefault(name, {"iri": str(predicate), "datatype": datatype})
        if known["iri"] != str(predicate) or known["datatype"] != datatype:
            skip(subject, predicate, obj, "the property name already stands for another predicate or datatype")
            continue
        nodes[source]["properties"].setdefault(name, []).append(value)

    for node in nodes.values():
        node["labels"] = sorted(node["labels"])
        for name, values in node["properties"].items():
            ordered = sorted(values, key=lambda value: (type(value).__name__, str(value)))
            node["properties"][name] = ordered[0] if len(ordered) == 1 else ordered
            if len(ordered) > 1:
                catalog["properties"][name]["many"] = True
        node["properties"] = dict(sorted(node["properties"].items()))
    return {
        "nodes": [nodes[iri] for iri in sorted(nodes)],
        "relationships": [
            {"source": source, "type": name, "target": target} for source, name, target in sorted(relationships)
        ],
        "catalog": {key: dict(sorted(value.items())) for key, value in catalog.items()},
        "not_projected": not_projected,
    }


def lpg_digest(lpg: Mapping[str, Any]) -> str:
    """SHA-256 over the projection as JSON with sorted keys."""
    return _sha256_text(json.dumps(lpg, sort_keys=True, ensure_ascii=False, separators=(",", ":")))


def rebuild_triples(lpg: Mapping[str, Any]) -> list[tuple[str, str, str, str]]:
    """Rebuild canonical triples from a projection, using its catalog and nothing else."""
    catalog = lpg["catalog"]
    rows: list[tuple[str, str, str, str]] = []
    for node in lpg["nodes"]:
        for label in node["labels"]:
            rows.append((node["iri"], RDF_TYPE, "iri", catalog["labels"][label]))
        for name, stored in node["properties"].items():
            entry = catalog["properties"][name]
            for value in stored if isinstance(stored, list) else [stored]:
                text = ("true" if value else "false") if entry["datatype"] == XSD + "boolean" else str(value)
                rows.append((node["iri"], entry["iri"], entry["datatype"], text))
    for edge in lpg["relationships"]:
        rows.append((edge["source"], catalog["relationship_types"][edge["type"]], "iri", edge["target"]))
    return sorted(rows)


def loss_report(graph: Any, ontology: Any, lpg: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """State what the projection of the release graph to a property graph keeps and loses.

    ``round_trip`` compares the triples rebuilt from the projection with the triples of the
    graph. ``kept_only_in_catalog`` lists what a reader of the bare property graph cannot see
    without the catalog. ``not_carried`` lists what the property graph does not hold at all,
    and ``engine_limits`` what Relate does differently from the RDF engines.
    """
    lpg = project_lpg(graph) if lpg is None else lpg
    source = canonical_triples(graph)
    rebuilt = rebuild_triples(lpg)
    missing = sorted(set(source) - set(rebuilt))
    extra = sorted(set(rebuilt) - set(source))
    properties = lpg["catalog"]["properties"]
    by_datatype: dict[str, int] = {}
    for node in lpg["nodes"]:
        for name, stored in node["properties"].items():
            count = len(stored) if isinstance(stored, list) else 1
            by_datatype[properties[name]["datatype"]] = by_datatype.get(properties[name]["datatype"], 0) + count
    language_tagged = sum(1 for _, _, kind, _ in source if kind.startswith("@"))
    return {
        "schema_version": SEMANTIC_RELEASE_VERSION,
        "reasoning_profile": REASONING_PROFILE,
        "source": {
            "triples": len(source),
            "subjects": len({row[0] for row in source}),
            "class_statements": sum(1 for row in source if row[1] == RDF_TYPE),
            "statements_between_records": len(lpg["relationships"]),
            "literal_statements": sum(1 for row in source if row[2] != "iri"),
        },
        "property_graph": {
            "nodes": len(lpg["nodes"]),
            "relationships": len(lpg["relationships"]),
            "property_values": sum(by_datatype.values()),
            "labels": sorted(lpg["catalog"]["labels"]),
            "relationship_types": sorted(lpg["catalog"]["relationship_types"]),
        },
        "round_trip": {
            "triples_rebuilt": len(rebuilt),
            "triples_missing_after_rebuild": len(missing),
            "triples_added_by_rebuild": len(extra),
            "needs_the_catalog": True,
            "missing_examples": [list(row) for row in missing[:5]],
            "added_examples": [list(row) for row in extra[:5]],
        },
        "kept_only_in_catalog": [
            {"what": "The IRI of each label, relationship type and property name",
             "count": sum(len(lpg["catalog"][key]) for key in ("labels", "relationship_types", "properties")),
             "detail": "The property graph holds short names. The catalog maps each back to its IRI."},
            {"what": "The datatype of each property value",
             "count": sum(by_datatype.values()),
             "detail": "By datatype: " + ", ".join(f"{name.removeprefix(XSD)} {count}" for name, count in sorted(by_datatype.items()))},
        ],
        "not_carried": [
            {"what": "Statements the projection left out", "count": len(lpg["not_projected"]),
             "detail": "Each is listed with its reason in the projection under not_projected.",
             "examples": lpg["not_projected"][:5]},
            {"what": "Language tags", "count": language_tagged,
             "detail": "A language-tagged text would be rebuilt with its tag from the catalog datatype."},
            {"what": "Ontology statements", "count": len(ontology),
             "detail": "The property graph holds records only. The class closure was applied before the projection, so "
                       "labels carry every superclass, but owl:disjointWith, domains, ranges and comments are absent. "
                       "No engine enforces disjointness there: gate 4 lists the labels of each record instead."},
        ],
        "engine_limits": [
            {"what": "xsd:dateTime",
             "detail": "Kept as UTC text of the fixed form YYYY-MM-DDTHH:MM:SS.ffffffZ. Cypher compares the texts, "
                       "which orders instants correctly only because every value has this one form."},
            {"what": "xsd:decimal",
             "detail": "Kept as decimal text, so the source value is exact. Relate has no decimal type, and a Cypher "
                       f"product of two such values is a binary floating-point number. It is compared with the expected "
                       f"decimal to {CYPHER_DECIMAL_DIGITS} significant digits."},
            {"what": "owl:sameAs",
             "detail": "Would be projected as a relationship of type owl_sameAs between two nodes or as a property "
                       "owl_sameAs. The Cypher query of gate 5 looks for both."},
        ],
    }


# ---------------------------------------------------------------------------------------
# Relate Cypher
# ---------------------------------------------------------------------------------------

def _cypher_literal(value: Any) -> str:
    if isinstance(value, list):
        return "[" + ", ".join(_cypher_literal(item) for item in value) + "]"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    return json.dumps(value, ensure_ascii=True)


def cypher_seed(lpg: Mapping[str, Any]) -> str:
    """Return the Cypher statements that load a projection into an empty Relate database."""
    lines = []
    for node in lpg["nodes"]:
        labels = "".join(f":`{label}`" for label in node["labels"])
        fields = ", ".join(
            f"`{name}`: {_cypher_literal(value)}" for name, value in [("iri", node["iri"])] + list(node["properties"].items())
        )
        lines.append(f"CREATE ({labels} {{{fields}}});")
    for edge in lpg["relationships"]:
        lines.append(
            f"MATCH (a {{iri: {_cypher_literal(edge['source'])}}}), (b {{iri: {_cypher_literal(edge['target'])}}}) "
            f"CREATE (a)-[:`{edge['type']}`]->(b);"
        )
    return "\n".join(lines) + "\n"


def relate_binary() -> Optional[str]:
    """Return the path of the ``relate`` program, or ``None`` when it is not installed."""
    return shutil.which("relate")


def relate_version(binary: str) -> str:
    """Return the version number that ``relate --version`` prints."""
    output = subprocess.run([binary, "--version"], capture_output=True, text=True, check=True, timeout=60).stdout
    found = re.search(r"\bv(\d+\.\d+\.\d+)\b", output)
    if found is None:
        raise ValueError(f"relate --version printed no version number: {output.strip()!r}")
    return found.group(1)


def relate_load(binary: str, database: Path, seed_text: str) -> None:
    """Load the seed statements into a new Relate database folder."""
    subprocess.run(
        [binary, "query", "--database", str(database), "--mode", "jsonl"],
        input=seed_text, capture_output=True, text=True, check=True, timeout=300,
    )


def _cypher_value(value: Any, datatype: str) -> Any:
    """Return one cell of a Relate answer as the typed value of its column."""
    if value is None:
        return None
    if datatype == "decimal":
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise ValueError(f"Relate returned {value!r} in a decimal column")
        # Relate prints an infinite product as the text "Inf". Decimal would read that as a number.
        return _finite_decimal(value if isinstance(value, (str, int)) else repr(value), "Relate")
    return value


def cypher_query_text(name: str) -> str:
    """Return one Cypher gate query without its comment lines, as one command for Relate."""
    lines = (CYPHER_DIR / f"{name}.cypher").read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("//")).strip()


# ---------------------------------------------------------------------------------------
# The semantic release: its manifest, its loss report and the recorded Relate answers
# ---------------------------------------------------------------------------------------

def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _repo_path(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def json_text(document: Any) -> str:
    """The one text form of a release file: sorted keys, two spaces and a final newline."""
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def installed_engine_versions() -> dict[str, str]:
    """Return the installed version of each graph package the gates run on."""
    return {name: importlib.metadata.version(name) for name, _ in ENGINE_PACKAGES}


def engine_version_problems() -> list[str]:
    """Return each graph package whose installed version is not the version the release pins."""
    installed = installed_engine_versions()
    return [
        f"{name} {installed[name]} is installed and the semantic release pins {pinned}"
        for name, pinned in ENGINE_PACKAGES if installed[name] != pinned
    ]


def relate_evidence_key(lpg: Mapping[str, Any], expected: Optional[Mapping[str, Mapping[str, Any]]] = None) -> dict[str, Any]:
    """Return what a recorded Relate run is tied to: the seed statements and the text of each query."""
    expected = load_expected() if expected is None else expected
    return {
        "cypher_seed_sha256": _sha256_text(cypher_seed(lpg)),
        "query_sha256": {name: _sha256_text(cypher_query_text(name)) for name in sorted(expected)},
    }


def record_relate_evidence(binary: str, lpg: Mapping[str, Any]) -> dict[str, Any]:
    """Run every Cypher gate query on Relate and return the record of what it answered.

    The record keeps each cell as Relate returned it. It is written only by a run of the
    pinned Relate version, and :func:`relate_evidence_problems` reads it where Relate is not
    installed.
    """
    version = relate_version(binary)
    if version != RELATE_VERSION:
        raise ValueError(f"Relate {version} is installed and the semantic release pins {RELATE_VERSION}")
    expected = load_expected()
    with tempfile.TemporaryDirectory(prefix="ppc-wm2-03-relate-") as work:
        database = Path(work) / "relate-db"
        relate_load(binary, database, cypher_seed(lpg))
        raw = {name: relate_raw_rows(binary, database, cypher_query_text(name), query) for name, query in expected.items()}
    return {
        "schema_version": SEMANTIC_RELEASE_VERSION,
        "engine": "Relate",
        "relate_version": version,
        "provenance_class": "OBSERVED",
        **relate_evidence_key(lpg, expected),
        "rows": {name: raw[name] for name in sorted(raw)},
    }


def relate_raw_rows(binary: str, database: Path, query_text: str, query: Mapping[str, Any]) -> list[list[Any]]:
    """Run one read-only Cypher query and return its rows with each cell as Relate printed it."""
    output = subprocess.run(
        [binary, "query", "--database", str(database), "--read-only", "--mode", "jsonl", "--max-rows", "0",
         "--command", query_text],
        capture_output=True, text=True, check=True, timeout=300,
    ).stdout
    rows = []
    # One answer is one line. A text may hold a character such as U+2028 that splitlines would break at.
    for line in output.split("\n"):
        if not line.strip():
            continue
        record = json.loads(line)
        if list(record) != list(query["columns"]):
            raise ValueError(f"The query returns {list(record)} and the expected columns are {query['columns']}")
        rows.append([record[name] for name in query["columns"]])
    return rows


def typed_relate_rows(raw: Sequence[Sequence[Any]], query: Mapping[str, Any]) -> list[tuple[Any, ...]]:
    """Return recorded Relate rows as the typed tuples :func:`row_problems` compares."""
    return [tuple(_cypher_value(cell, datatype) for cell, datatype in zip(row, query["datatypes"])) for row in raw]


def relate_evidence_problems(
    evidence: Mapping[str, Any], lpg: Mapping[str, Any], expected: Optional[Mapping[str, Mapping[str, Any]]] = None
) -> dict[str, list[str]]:
    """Check a recorded Relate run against the present projection, queries and expected rows.

    The record counts only for the seed statements and query texts it was made from. A
    changed scenario, projection or query makes it stale, and a stale record answers nothing.
    The result has one entry for each query and one named ``record`` for the record itself.
    """
    expected = load_expected() if expected is None else expected
    key = relate_evidence_key(lpg, expected)
    found: dict[str, list[str]] = {"record": []}
    if evidence.get("relate_version") != RELATE_VERSION:
        found["record"].append(f"recorded with Relate {evidence.get('relate_version')} and the release pins {RELATE_VERSION}")
    if evidence.get("cypher_seed_sha256") != key["cypher_seed_sha256"]:
        found["record"].append("the record was made from other seed statements than the present projection gives")
    if sorted(evidence.get("rows", {})) != sorted(expected):
        found["record"].append("the record does not hold exactly the queries of the expected rows")
    for name, query in expected.items():
        if evidence.get("query_sha256", {}).get(name) != key["query_sha256"][name]:
            found[name] = ["the record was made from another text of this query"]
        elif name not in evidence.get("rows", {}):
            found[name] = ["the record holds no rows for this query"]
        else:
            try:
                rows = typed_relate_rows(evidence["rows"][name], query)
            except ValueError as exc:
                found[name] = [f"the record holds a value its column cannot take: {exc}"]
                continue
            found[name] = row_problems(rows, query, decimal_digits=CYPHER_DECIMAL_DIGITS)
    return found


def gate_results(graph: Any, lpg: Mapping[str, Any], relate_evidence: Mapping[str, Any]) -> dict[str, Any]:
    """Ask every gate of the three engines and return what each found.

    ``shacl`` lists the violations. ``records`` lists the records that are not the expected
    ones or have other classes. ``sparql`` and ``cypher_recorded`` list, for each query,
    the differences from the expected rows. A release needs every list to be empty.
    """
    return {
        "shacl": [list(row) for row in shacl_violations(graph)],
        "records": record_problems(graph),
        "sparql": sparql_gate_problems(graph),
        "cypher_recorded": relate_evidence_problems(relate_evidence, lpg),
    }


def gate_failures(results: Mapping[str, Any]) -> list[str]:
    """Return one line for each thing a gate found. An empty list means every gate passed."""
    found = [f"pyshacl: {shape} at {node}: {message}" for shape, node, message in results["shacl"]]
    found.extend(f"records: {problem}" for problem in results["records"])
    for engine, label in (("sparql", "Oxigraph SPARQL"), ("cypher_recorded", "Relate Cypher (recorded)")):
        for name, problems in sorted(results[engine].items()):
            found.extend(f"{label} {name}: {problem}" for problem in problems)
    return found


def import_statements(graphs: Mapping[str, Any]) -> list[str]:
    """Return every ``owl:imports`` statement of the named graphs, one line for each.

    ADR-0097 maps upstream terms before any import, so the bridge, its shapes, the scenario
    and the release graph hold no such statement. One would pull a whole upstream ontology
    into the release without a mapping decision.
    """
    import rdflib

    return sorted(
        f"{name}: {subject} imports {obj}"
        for name, graph in graphs.items()
        for subject, obj in graph.subject_objects(rdflib.URIRef(OWL_IMPORTS))
    )


def adapter_problems(adapter: Optional[Mapping[str, Any]] = None, root: Path = REPO_ROOT) -> list[str]:
    """Return every reason the v2 adapter record is no sound pin of an approved upstream release.

    The schema takes only a record with the status ``APPROVED_UPSTREAM_RELEASE``, 13 modules and
    no blanket import. Checked after the schema are that the mirrored package index is the pinned file and names the pinned
    commit, that the record pins exactly the modules the index lists with the digests the
    index gives, and that the v1 adapter record is byte-identical to the file it pins.
    """
    adapter = json.loads(ADAPTER_PATH.read_text(encoding="utf-8")) if adapter is None else adapter
    found = [f"the adapter record breaks its schema: {problem}"
             for problem in crosswalks.schema_problems(adapter, ADAPTER_SCHEMA_PATH, "<adapter>")]
    if found:
        return found
    upstream = adapter["approved_upstream_release"]
    mirror = root / upstream["package_index"]["mirror_path"]
    if not mirror.is_file():
        return found + ["the package index mirror is missing"]
    if _sha256_file(mirror) != upstream["package_index"]["sha256"]:
        return found + ["the package index mirror is not the pinned file"]
    index = json.loads(mirror.read_text(encoding="utf-8"))
    if index["commit"] != upstream["commit"]:
        found.append("the package index mirror names another commit than the adapter pins")
    listed = {entry["module"]: entry for entry in index["inputs"]}
    pinned = {entry["module"]: entry for entry in upstream["modules"]}
    if sorted(pinned) != sorted(index["modules"]) or sorted(pinned) != sorted(listed):
        found.append("the adapter does not pin exactly the modules the package index lists")
    else:
        for name, module in sorted(pinned.items()):
            records = index["packageRecords"][name]
            pin = (module["version"], module["path"], module["sha256"], module["shapes_sha256"], module["manifest_sha256"])
            if pin != (listed[name]["version"], listed[name]["path"], listed[name]["sha256"], records["shapes"]["sha256"],
                       records["manifest"]["sha256"]):
                found.append(f"the pin of the module {name} is not the one the package index lists")
    v1 = adapter["v1_adapter"]
    v1_path = root / v1["path"]
    if not v1_path.is_file() or _sha256_file(v1_path) != v1["sha256"]:
        found.append("the v1 adapter record changed")
    elif json.loads(v1_path.read_text(encoding="utf-8"))["maturity_status"] != v1["maturity_status"]:
        found.append("the v1 adapter record has another maturity status than the v2 record says")
    return found


def release_manifest(
    graph: Any, ontology: Any, lpg: Mapping[str, Any], report: Mapping[str, Any], relate_evidence: Mapping[str, Any],
    *, imports: Sequence[str] = (), adapter: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """Return the ``semantic_release`` manifest: what the release was built from, and its digests.

    The manifest is written only when every gate passed, so it states that as a fact about
    the digests it lists. ``scripts/build_semantic_release.py --check`` builds it again and
    compares, which fails when any input, any digest or any gate result has changed.
    ``imports`` are the ``owl:imports`` statements :func:`import_statements` found. The schema
    of the manifest takes only a release that found none.
    """
    seed = crosswalks.load_seed()
    adapter = json.loads(ADAPTER_PATH.read_text(encoding="utf-8")) if adapter is None else adapter
    upstream = adapter["approved_upstream_release"]
    expected = load_expected()
    document = json.loads(EXPECTED_ROWS_PATH.read_text(encoding="utf-8"))
    statuses = [assertion["status"] for assertion in seed["assertions"]]
    return {
        "schema_version": SEMANTIC_RELEASE_VERSION,
        "semantic_release_id": f"ppc-semantic-release-{SEMANTIC_RELEASE_VERSION}",
        "semantic_release_version": SEMANTIC_RELEASE_VERSION,
        "property_id": PROPERTY_ID,
        "decision_refs": ["ADR-0097"],
        "provenance_class": "DERIVED",
        "reasoning_profile": REASONING_PROFILE,
        "blanket_owl_imports": bool(imports),
        "upstream": {
            "adapter_path": _repo_path(ADAPTER_PATH),
            "adapter_sha256": _sha256_file(ADAPTER_PATH),
            "release_tag": upstream["release_tag"],
            "commit": upstream["commit"],
            "namespace": upstream["namespace"],
            "package_index_sha256": upstream["package_index"]["sha256"],
            "modules": len(upstream["modules"]),
        },
        "inputs": {
            "ontology": {"path": _repo_path(ONTOLOGY_PATH), "sha256": _sha256_file(ONTOLOGY_PATH), "triples": len(ontology)},
            "shapes": {"path": _repo_path(SHAPES_PATH), "sha256": _sha256_file(SHAPES_PATH)},
            "scenario": {"path": _repo_path(SCENARIO_PATH), "sha256": _sha256_file(SCENARIO_PATH)},
            "expected_rows": {"path": _repo_path(EXPECTED_ROWS_PATH), "sha256": _sha256_file(EXPECTED_ROWS_PATH)},
            "crosswalk_seed": {"path": _repo_path(crosswalks.SEED_PATH), "sha256": _sha256_file(crosswalks.SEED_PATH)},
            "sparql_queries": {name: _sha256_file(SPARQL_DIR / f"{name}.rq") for name in sorted(expected)},
            "cypher_queries": {name: _sha256_file(CYPHER_DIR / f"{name}.cypher") for name in sorted(expected)},
        },
        "crosswalk": {
            "crosswalk_release_id": seed["crosswalk_release_id"],
            "assertions": len(statuses),
            "by_status": {status: statuses.count(status) for status in sorted(set(statuses))},
            "rows_sha256": crosswalks.rows_digest(crosswalks.compile_rows(seed)),
        },
        "outputs": {
            "release_graph": {"triples": len(graph), "sha256": graph_digest(graph)},
            "property_graph": {"nodes": len(lpg["nodes"]), "relationships": len(lpg["relationships"]), "sha256": lpg_digest(lpg)},
            "cypher_seed_sha256": _sha256_text(cypher_seed(lpg)),
            "loss_report": {"path": _repo_path(LOSS_REPORT_PATH), "sha256": _sha256_text(json_text(report))},
            "relate_evidence": {"path": _repo_path(RELATE_EVIDENCE_PATH), "sha256": _sha256_text(json_text(relate_evidence))},
        },
        "engines": {
            "pyshacl": {"packages": {name: version for name, version in ENGINE_PACKAGES if name != "pyoxigraph"},
                        "inference": "none"},
            "oxigraph_sparql": {"packages": {"pyoxigraph": dict(ENGINE_PACKAGES)["pyoxigraph"]}},
            "relate_cypher": {"relate_version": RELATE_VERSION, "decimal_significant_digits": CYPHER_DECIMAL_DIGITS,
                              "run": "RECORDED"},
        },
        "gates": [
            {
                "gate": gate_name,
                "title": gate["title"],
                "queries": sorted(gate["queries"]),
                "expected_rows": sum(len(query["rows"]) for query in gate["queries"].values()),
                "pyshacl": "PASS",
                "oxigraph_sparql": "PASS",
                "relate_cypher": "PASS",
            }
            for gate_name, gate in document["gates"].items()
        ],
    }


def manifest_problems(manifest: Any) -> list[str]:
    """Return every way a manifest breaks ``schemas/v2/semantic_release.schema.json``."""
    return crosswalks.schema_problems(manifest, MANIFEST_SCHEMA_PATH, "<manifest>")


def build_release(
    relate_evidence: Optional[Mapping[str, Any]] = None, *, ontology: Any = None, adapter: Optional[Mapping[str, Any]] = None
) -> dict[str, Any]:
    """Build the release graph, ask every gate, and return the three release files.

    ``relate_evidence`` is the record of a Relate run. Without it the committed record is
    read. The result holds ``failures``, which is empty when every gate passed, and the
    ``manifest``, ``loss_report`` and ``relate_evidence`` documents. Besides the gates, the
    build fails on an adapter record :func:`adapter_problems` reports and on an ``owl:imports``
    statement in the ontology, the shapes, the scenario or the release graph. ``ontology`` and
    ``adapter`` replace the committed ones, which is how the tests show both failures. The
    manifest copies the upstream pins, so it is ``None`` when the adapter record is unsound.
    """
    ontology = load_ontology() if ontology is None else ontology
    scenario = load_scenario()
    graph = release_graph(scenario=scenario, ontology=ontology)
    lpg = project_lpg(graph)
    report = loss_report(graph, ontology, lpg)
    if relate_evidence is None:
        relate_evidence = json.loads(RELATE_EVIDENCE_PATH.read_text(encoding="utf-8"))
    failures = engine_version_problems() + gate_failures(gate_results(graph, lpg, relate_evidence))
    unsound_adapter = [f"adapter: {problem}" for problem in adapter_problems(adapter)]
    failures.extend(unsound_adapter)
    imports = import_statements(
        {"ontology": ontology, "shapes": _load_turtle(SHAPES_PATH), "scenario": scenario, "release graph": graph})
    failures.extend(f"owl:imports: {line}" for line in imports)
    round_trip = report["round_trip"]
    if round_trip["triples_missing_after_rebuild"] or round_trip["triples_added_by_rebuild"]:
        failures.append("loss report: the property graph does not rebuild the release graph exactly")
    if lpg["not_projected"]:
        failures.append(f"loss report: {len(lpg['not_projected'])} statements are not projected")
    manifest = None
    if not unsound_adapter:
        manifest = release_manifest(graph, ontology, lpg, report, relate_evidence, imports=imports, adapter=adapter)
        failures.extend(f"manifest: {problem}" for problem in manifest_problems(manifest))
    return {
        "failures": failures,
        "manifest": manifest,
        "loss_report": report,
        "relate_evidence": dict(relate_evidence),
        "property_graph": lpg,
    }
