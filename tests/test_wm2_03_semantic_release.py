"""World Model v2 semantic release: adapter pins, Crosswalk Assertions and the eight release gates (issue 266).

Property ID: ``WM2-ONT-01``. Decision: ADR-0097.

The oracle is ``semantic/gates/v2/expected_rows.json``. Those rows were written by hand from the
scenario, and no program wrote or changed them. The same file lists every record of the release
graph with its classes, so a record that is missing, added or of another class is a finding too. Each gate is asked three ways: ``pyshacl``
validates the release graph against the shapes, Oxigraph answers the SPARQL queries and Relate
answers the Cypher queries. The tests then break each gate on purpose, one change at a time,
and require the shape of that gate and the rows of that gate to show it.

Relate is a program outside the Python packages, and CI does not install it. This file
therefore reads what a Relate v1.4.0 run returned: ``semantic/release/v2/relate_evidence.json``
for the sound release graph and ``semantic/gates/v2/relate_broken_gates.json`` for each broken
gate. Both records are tied by SHA-256 to the seed statements and the Cypher texts they were
made from, so a changed scenario, fixture, projection or query makes them stale.
``tests/test_wm2_03_relate_live.py`` runs Relate itself and writes the second record.

The engines are also compared with each other. On a graph the shapes accept, Oxigraph and
Relate must return the same rows, and the Python rules of issue 265 must give the same
answers. For each broken gate the rows of Oxigraph and the recorded rows of Relate are
compared exactly, and ``ENGINES_DIFFER`` names every query on which the two differ and why.
The sweep at the end changes one statement of the stated graph at a time. It asks ``pyshacl``
about each changed graph and, where ``pyshacl`` accepts it, compares the engines. This file
runs a sample of the sweep without Relate. ``semantic/gates/v2/sweep_record.json`` is the
record of the whole sweep with Relate, tied by SHA-256 to the rules it was run on.
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import tempfile
import unittest
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta, timezone
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

import rdflib
from rdflib.namespace import OWL, RDF, RDFS, SKOS, XSD

from integration.v2 import clocks, crosswalks as xw, semantic_release as sr
from integration.v2 import workforce as wf

ROOT = Path(__file__).resolve().parents[1]
B = rdflib.Namespace(sr.BRIDGE)
PROV = rdflib.Namespace("http://www.w3.org/ns/prov#")
DSBP = rdflib.Namespace("https://w3id.org/ds-bp/ontology/")
SHAPES = "https://ppc.local/shapes/bridge#"
EXPECTED = sr.load_expected()
SLICE = wf.load_slice()


def rec(path: str) -> rdflib.URIRef:
    return rdflib.URIRef(sr.RECORDS + path)


def instant(text: str) -> rdflib.Literal:
    return rdflib.Literal(clocks.parse_utc_z(text))


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@lru_cache(maxsize=1)
def release() -> rdflib.Graph:
    return sr.release_graph()


def copy_of(graph: rdflib.Graph) -> rdflib.Graph:
    other = rdflib.Graph()
    for triple in graph:
        other.add(triple)
    return other


def violated_shapes(graph: rdflib.Graph) -> set[str]:
    return {shape.removeprefix(SHAPES) for shape, _, _ in sr.shacl_violations(graph)}


def replace(graph: rdflib.Graph, subject: rdflib.URIRef, predicate: rdflib.URIRef, value: Any) -> None:
    graph.remove((subject, predicate, None))
    graph.add((subject, predicate, value))


# ---------------------------------------------------------------------------------------
# One broken gate at a time
# ---------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Broken:
    """One change that breaks one gate.

    ``stage`` says where the change is made: in the hand-written scenario before the answers
    are computed, in the stated graph, which holds the Crosswalk Assertions too, or in the
    finished release graph, which is how a stored answer is changed. ``shapes`` are the shapes
    that must report it and no other shape may. ``rows`` gives, for each SPARQL query that
    must show the change, a text one of its differences from the expected rows must hold.
    The Cypher queries must show the same, except where ``relate_rows`` says what Relate
    shows instead. ``ENGINES_DIFFER`` then gives the reason for each query that differs.
    """
    name: str
    stage: str
    change: Callable[[rdflib.Graph], None]
    shapes: frozenset[str]
    rows: dict[str, str] = field(default_factory=dict)
    relate_rows: dict[str, str] | None = None

    def rows_of_relate(self) -> dict[str, str]:
        return self.rows if self.relate_rows is None else self.relate_rows

    def graph(self) -> rdflib.Graph:
        if self.stage == "scenario":
            scenario = sr.load_scenario()
            self.change(scenario)
            return sr.release_graph(scenario=scenario)
        if self.stage == "stated":
            graph = sr.stated_graph()
            self.change(graph)
            return sr.release_graph(stated=graph)
        graph = copy_of(release())
        self.change(graph)
        return graph


DEC = rec("decision/DEC-0001")
RL = rec("reliance-link/RL-0001")
TI_101_CDU = "ppc:tag/REFA.CDU.TI_1002.PV"


def rely_on(revision: str) -> Callable[[rdflib.Graph], None]:
    def change(graph: rdflib.Graph) -> None:
        replace(graph, RL, B.reliedOnRevision, rec(f"revision/{revision}"))
        replace(graph, DEC, PROV.used, rec(f"revision/{revision}"))
    return change


def implement(instruction: str) -> Callable[[rdflib.Graph], None]:
    return lambda graph: replace(graph, DEC, B.implementsInstruction, rec(instruction))


def set_text(path: str, name: str, value: str) -> Callable[[rdflib.Graph], None]:
    return lambda graph: replace(graph, rec(path), B[name], rdflib.Literal(value))


def add_type(path: str, name: str) -> Callable[[rdflib.Graph], None]:
    return lambda graph: graph.add((rec(path), RDF.type, B[name]))


def drop(path: str, name: str) -> Callable[[rdflib.Graph], None]:
    return lambda graph: graph.remove((rec(path), B[name], None))


def same_as(graph: rdflib.Graph) -> None:
    graph.add((rdflib.URIRef("https://ppc.local/native/ot_historian/dcs-cdu/TI-101"), OWL.sameAs,
               rdflib.URIRef("https://ppc.local/id/tag/REFA.CDU.TI_1002.PV")))


def same_as_between_records(graph: rdflib.Graph) -> None:
    graph.add((rec("lot/LOT-44"), OWL.sameAs, rec("lot/LOT-51")))


NATIVE_TAGS = ("https://ppc.local/native/ot_historian/dcs-cdu/TI-101", "https://ppc.local/native/ot_historian/dcs-dht/TI-101")


def same_as_from_a_record_to_two_things(graph: rdflib.Graph) -> None:
    for tag in NATIVE_TAGS:
        graph.add((rec("lot/LOT-44"), OWL.sameAs, rdflib.URIRef(tag)))


def drop_record(path: str) -> Callable[[rdflib.Graph], None]:
    return lambda graph: graph.remove((rec(path), None, None))


def second_answer(graph: rdflib.Graph) -> None:
    node = rec("access-decision/P6-01-again")
    graph.add((node, RDF.type, B.AccessDecisionRecord))
    graph.add((node, B.recordId, rdflib.Literal("AD-P6-01-again")))
    graph.add((node, B.answersProbe, rec("access-probe/P6-01")))
    graph.add((node, B.decision, rdflib.Literal("ALLOW")))
    graph.add((node, B.provenanceClass, rdflib.Literal("DERIVED")))


def answer_of_another_class(path: str, name: str, value: str) -> Callable[[rdflib.Graph], None]:
    """A stored answer that is no longer typed as one, so the shapes of its class never read it, and that says something else."""
    def change(graph: rdflib.Graph) -> None:
        graph.remove((rec(path), RDF.type, None))
        graph.add((rec(path), RDF.type, SKOS.Concept))
        replace(graph, rec(path), B[name], rdflib.Literal(value))
    return change


def retyped(path: str, name: str, *changes: Callable[[rdflib.Graph], None]) -> Callable[[rdflib.Graph], None]:
    """The record gets another class of the release, so no rule of its own class reads it, and then it is changed."""
    def change(graph: rdflib.Graph) -> None:
        graph.remove((rec(path), RDF.type, None))
        graph.add((rec(path), RDF.type, SKOS.Concept if name == "Concept" else B[name]))
        for further in changes:
            further(graph)
    return change


def implements_from(path: str) -> Callable[[rdflib.Graph], None]:
    return lambda graph: graph.add((rec(path), B.implementsInstruction, rec("option/OPT-0001")))


def swap_produces_and_consumes(graph: rdflib.Graph) -> None:
    product = rec("data-product/DP-PHYSICAL-MOVEMENT")
    owner, reader = DSBP["process/DSBP-P-000890"], DSBP["process/DSBP-P-000633"]
    graph.remove((owner, DSBP.produces, product))
    graph.remove((reader, DSBP.consumes, product))
    graph.add((owner, DSBP.consumes, product))
    graph.add((reader, DSBP.produces, product))


def own_by_the_reader(graph: rdflib.Graph) -> None:
    replace(graph, rec("data-product/DP-PHYSICAL-MOVEMENT"), B.owningProcess, DSBP["process/DSBP-P-000633"])


def include(close: str, entry: str) -> Callable[[rdflib.Graph], None]:
    return lambda graph: graph.add((rec(f"period-close/{close}"), B.includesEntry, rec(f"ledger-entry/{entry}")))


def amount_on_the_exposure(graph: rdflib.Graph) -> None:
    graph.add((rec("exposure/EXP-0001"), B.amount, rdflib.Literal(Decimal("250000.00"))))
    graph.add((rec("exposure/EXP-0001"), B.amountUnit, rdflib.Literal("USD")))


def self_issued_release(graph: rdflib.Graph) -> None:
    replace(graph, rec("release-authorization/RA-LOT-51-1"), B.issuedBy, rdflib.Literal("PER-114"))


def half_revoked_release(graph: rdflib.Graph) -> None:
    """A revocation that would start a year after the instant asked about, with no effective instant."""
    graph.add((rec("release-authorization/RA-LOT-51-1"), B.revocationRecordedAtUtc, instant("2027-06-16T15:00:00.000000Z")))


def late_reliance(graph: rdflib.Graph) -> None:
    replace(graph, RL, B.recordedAtUtc, instant("2026-06-14T15:00:00.000001Z"))


def used_without_a_link(graph: rdflib.Graph) -> None:
    graph.add((DEC, PROV.used, rec("revision/REV-B1")))


def put(path: str, name: str, value: Any) -> Callable[[rdflib.Graph], None]:
    return lambda graph: replace(graph, rec(path), B[name], value)


def also(path: str, name: str, value: Any) -> Callable[[rdflib.Graph], None]:
    return lambda graph: graph.add((rec(path), B[name], value))


def class_of_another_namespace(graph: rdflib.Graph) -> None:
    graph.add((rec("lot/LOT-52"), RDF.type, rdflib.URIRef("https://example.org/ontology#Batch")))


def option_that_is_a_blank_node(graph: rdflib.Graph) -> None:
    graph.add((DEC, B.consideredOption, rdflib.BNode("no-record")))


def grant_for_a_dataset_that_is_no_record(graph: rdflib.Graph) -> None:
    replace(graph, rec("access-grant/AG-G01"), B.ofDataset, rec("dataset/unknown"))


def dataset_typed_as_a_unit(graph: rdflib.Graph) -> None:
    graph.remove((rec("dataset/commercial_orders"), RDF.type, B.Dataset))
    graph.add((rec("dataset/commercial_orders"), RDF.type, B.Unit))


def two_revocation_recordings(graph: rdflib.Graph) -> None:
    """Two recording instants and one effective instant, all a year after the instant asked about."""
    release_authorization = rec("release-authorization/RA-LOT-51-1")
    graph.add((release_authorization, B.revocationRecordedAtUtc, instant("2027-06-16T15:00:00.000000Z")))
    graph.add((release_authorization, B.revocationRecordedAtUtc, instant("2027-06-17T15:00:00.000000Z")))
    graph.add((release_authorization, B.revocationEffectiveAtUtc, instant("2027-06-16T15:00:00.000000Z")))


def conflict_without_a_reference(graph: rdflib.Graph) -> None:
    """A CONFLICT assertion for the identifier of XW-0001 that names no reference and no relation."""
    accepted, conflict = rec("crosswalk-assertion/XW-0001"), rec("crosswalk-assertion/XW-9001")
    graph.add((conflict, RDF.type, B.CrosswalkAssertion))
    graph.add((conflict, B.recordId, rdflib.Literal("XW-9001")))
    graph.add((conflict, B.status, rdflib.Literal("CONFLICT")))
    for name in ("sourceSystem", "sourceNamespace", "nativeId", "stewardRef", "provenanceClass", "validFromUtc"):
        for value in graph.objects(accepted, B[name]):
            graph.add((conflict, B[name], value))


BROKEN: tuple[Broken, ...] = (
    # Gate 1
    Broken("the decision implements an instruction issued after its cutoff", "scenario", implement("instruction/INS-0002"),
           frozenset({"Gate1ImplementedInstructionValidAtCutoff"})),
    Broken("the decision implements an instruction that ended before its cutoff", "scenario", implement("instruction/INS-0003"),
           frozenset({"Gate1ImplementedInstructionValidAtCutoff"})),
    Broken("the decision implements a draft that was never issued", "scenario", implement("instruction/INS-0004"),
           frozenset({"Gate1ImplementedInstructionValidAtCutoff"})),
    Broken("the decision relies on a revision delivered after its cutoff", "scenario", rely_on("REV-A3"),
           frozenset({"Gate1RelianceOnRevisionAvailableAtCutoff"}),
           {"revision_states": "unexpected row: (DEC-0001 [string], REV-A1 [string], ACCESSIBLE_NOT_RELIED_ON [string])",
            "used_revisions": "unexpected row: (DEC-0001 [string], REV-A3 [string], RL-0001 [string])"}),
    Broken("the decision relies on a revision ingested inside the 60-second window after its cutoff", "scenario", rely_on("REV-A2"),
           frozenset({"Gate1RelianceOnRevisionAvailableAtCutoff"}),
           {"revision_states": "unexpected row: (DEC-0001 [string], REV-A1 [string], ACCESSIBLE_NOT_RELIED_ON [string])",
            "used_revisions": "unexpected row: (DEC-0001 [string], REV-A2 [string], RL-0001 [string])"}),
    Broken("the decision relies on a revision of a dataset the decider has no grant for", "scenario", rely_on("REV-C1"),
           frozenset({"Gate1RelianceOnRevisionAvailableAtCutoff"}),
           {"revision_states": "unexpected row: (DEC-0001 [string], REV-A1 [string], ACCESSIBLE_NOT_RELIED_ON [string])",
            "used_revisions": "unexpected row: (DEC-0001 [string], REV-C1 [string], RL-0001 [string])"}),
    Broken("the decision relies on a revision of a dataset where a DENY wins", "scenario", rely_on("REV-D1"),
           frozenset({"Gate1RelianceOnRevisionAvailableAtCutoff"}),
           {"revision_states": "unexpected row: (DEC-0001 [string], REV-A1 [string], ACCESSIBLE_NOT_RELIED_ON [string])",
            "used_revisions": "unexpected row: (DEC-0001 [string], REV-D1 [string], RL-0001 [string])"}),
    Broken("the reliance was recorded one microsecond after the cutoff", "scenario", late_reliance,
           frozenset({"Gate1RelianceOnRevisionAvailableAtCutoff"}),
           {"revision_states": "unexpected row: (DEC-0001 [string], REV-A1 [string], ACCESSIBLE_NOT_RELIED_ON [string])"}),
    # Gate 2
    Broken("prov:used is stated for a revision the decider could read and did not rely on", "scenario", used_without_a_link,
           frozenset({"Gate2UsedNeedsRelianceLink"}),
           {"used_revisions": "unexpected row: (DEC-0001 [string], REV-B1 [string], null)"}),
    # Gate 3
    Broken("QUALITY_HOLD is cleared on a lot with a passing assay and no Release Authorization", "scenario",
           set_text("lot/LOT-44", "holdState", "RELEASED"), frozenset({"Gate3ReleasedLotNeedsReleaseInForce"}),
           {"lot_states": "unexpected row: (LOT-44 [string], RELEASED [string], 1 [integer], False [boolean])"}),
    Broken("QUALITY_HOLD is cleared on a lot whose Release Authorization was revoked", "scenario",
           set_text("lot/LOT-53", "holdState", "RELEASED"), frozenset({"Gate3ReleasedLotNeedsReleaseInForce"}),
           {"lot_states": "unexpected row: (LOT-53 [string], RELEASED [string], 1 [integer], False [boolean])"}),
    Broken("a release for blending clears a lot for dispatch", "scenario",
           set_text("release-authorization/RA-LOT-51-1", "disposition", "BLEND"), frozenset({"Gate3ReleasedLotNeedsReleaseInForce"}),
           {"lot_states": "unexpected row: (LOT-51 [string], RELEASED [string], 1 [integer], False [boolean])"}),
    Broken("the requester issues the Release Authorization", "scenario", self_issued_release,
           frozenset({"Gate3ReleaseAuthorizationShape", "Gate3ReleasedLotNeedsReleaseInForce"}), {"lot_states": "unexpected row: (LOT-51 [string], RELEASED [string], 1 [integer], False [boolean])"}),
    Broken("a role with no Authority Policy issues the Release Authorization", "scenario",
           set_text("release-authorization/RA-LOT-51-1", "issuerRole", "Shift Supervisor"), frozenset({"Gate3ReleasedLotNeedsReleaseInForce"}),
           {"lot_states": "unexpected row: (LOT-51 [string], RELEASED [string], 1 [integer], False [boolean])"}),
    Broken("the Authority Policy for releases is removed", "scenario", drop_record("authority-policy/AP-02"), frozenset({"Gate3ReleasedLotNeedsReleaseInForce"}),
           {"lot_states": "unexpected row: (LOT-51 [string], RELEASED [string], 1 [integer], False [boolean])"}),
    Broken("a Release Authorization in force holds half a revocation", "scenario", half_revoked_release, frozenset({"Gate3ReleasedLotNeedsReleaseInForce", "Gate6RevocationFieldsComeAsAPair"}),
           {"lot_states": "unexpected row: (LOT-51 [string], RELEASED [string], 1 [integer], False [boolean])"}),
    Broken("an Authority Policy names an authority that is none of the four", "scenario",
           set_text("authority-policy/AP-03", "authority", "ISSUE_ANYTHING"), frozenset({"Gate3AuthorityPolicyShape"})),
    Broken("an Assay Result is typed as a Release Authorization", "scenario", add_type("assay-result/AR-LOT-44-2", "ReleaseAuthorization"),
           frozenset({"Gate3AssayResultShape", "Gate3ReleaseAuthorizationShape"})),
    # Gate 4
    Broken("an Option is typed as an Instruction", "scenario", add_type("option/OPT-0001", "Instruction"),
           frozenset({"Gate4OptionIsNoInstruction", "Gate1InstructionShape"}),
           {"record_classes": "unexpected row: (OPT-0001 [string], Instruction [string])"}),
    Broken("an Option is typed as a Decision", "scenario", add_type("option/OPT-0001", "Decision"),
           frozenset({"Gate4OptionIsNoDecision", "Gate1DecisionHasCutoffAndDecider"}),
           {"record_classes": "unexpected row: (OPT-0001 [string], Decision [string])"}),
    Broken("the decision implements an Option", "scenario", implement("option/OPT-0001"),
           frozenset({"Gate1DecisionHasCutoffAndDecider", "Gate1ImplementedInstructionValidAtCutoff", "PropertyBelongsToItsClass"})),
    # Gate 5
    Broken("owl:sameAs links a native tag to a canonical tag", "release", same_as,
           frozenset({"Gate5NoSameAs", "OneValueOneDatatypeOneSpelling", "RecordHasOneIdentifier"}),
           {"same_as_links": "unexpected row: (https://ppc.local/native/ot_historian/dcs-cdu/TI-101 [string], "
                             "https://ppc.local/id/tag/REFA.CDU.TI_1002.PV [string])"}),
    Broken("the colliding tag TI-101 is merged into one of its two meanings", "release",
           set_text("identity-resolution/P5-03", "resolvedRef", TI_101_CDU), frozenset({"Gate5CollidingIdentifierStaysUnresolved"})),
    Broken("a proposed mapping is taken as accepted", "release",
           set_text("identity-resolution/P5-12", "resolvedRef", "ppc:tag/REFA.SMR.FI_6001.PV"),
           frozenset({"Gate5ResolutionRestsOnOneAcceptedAssertion"})),
    Broken("the conflicting area code 510 is resolved to unit 5A", "release",
           set_text("identity-resolution/P5-02", "resolvedRef", "ppc:unit/5A"),
           frozenset({"Gate5ResolutionRestsOnOneAcceptedAssertion", "Gate5CollidingIdentifierStaysUnresolved"})),
    Broken("a retired tag name still resolves after its rename", "release",
           set_text("identity-resolution/P5-07", "resolvedRef", "ppc:tag/REFA.DHT.FI_5101.PV"),
           frozenset({"Gate5ResolutionRestsOnOneAcceptedAssertion"})),
    Broken("an identifier nobody mapped resolves", "release",
           set_text("identity-resolution/P5-13", "resolvedRef", "ppc:tag/REFA.SMR.TI_6002.PV"),
           frozenset({"Gate5ResolutionRestsOnOneAcceptedAssertion"})),
    Broken("the stored answer is UNRESOLVED where one accepted assertion names one reference", "release",
           set_text("identity-resolution/P5-01", "resolvedRef", "UNRESOLVED"),
           frozenset({"Gate5UnresolvedOnlyWhenTheAssertionsLeaveDoubt"})),
    # Gate 6
    Broken("r25_holdout data is readable without the flag", "release", set_text("access-decision/P6-09", "decision", "ALLOW"),
           frozenset({"Gate6StoredAnswerIsTheAnswerOfTheGrants"})),
    Broken("an ALLOW wins over a DENY", "release", set_text("access-decision/P6-02", "decision", "ALLOW"),
           frozenset({"Gate6StoredAnswerIsTheAnswerOfTheGrants"})),
    Broken("a revoked grant still allows", "release", set_text("access-decision/P6-03", "decision", "ALLOW"),
           frozenset({"Gate6StoredAnswerIsTheAnswerOfTheGrants"})),
    Broken("an expired grant still allows at its end instant", "release", set_text("access-decision/P6-06", "decision", "ALLOW"),
           frozenset({"Gate6StoredAnswerIsTheAnswerOfTheGrants"})),
    Broken("a backdated grant allows before it was recorded", "release", set_text("access-decision/P6-08", "decision", "ALLOW"),
           frozenset({"Gate6StoredAnswerIsTheAnswerOfTheGrants"})),
    Broken("a request with no grant is allowed", "release", set_text("access-decision/P6-11", "decision", "ALLOW"),
           frozenset({"Gate6StoredAnswerIsTheAnswerOfTheGrants"})),
    Broken("a grant in force is stored as a denial", "release", set_text("access-decision/P6-01", "decision", "DENY"),
           frozenset({"Gate6StoredAnswerIsTheAnswerOfTheGrants"})),
    Broken("the revocation of an ALLOW grant has no effective instant", "scenario", drop("access-grant/AG-G04", "revocationEffectiveAtUtc"),
           frozenset({"Gate6RevocationFieldsComeAsAPair"}),
           {"access_decisions": "unexpected row: (P6-04 [string], DENY [string])"}),
    Broken("the revocation of an ALLOW grant has no recording instant", "scenario", drop("access-grant/AG-G04", "revocationRecordedAtUtc"),
           frozenset({"Gate6RevocationFieldsComeAsAPair"}),
           {"access_decisions": "unexpected row: (P6-04 [string], DENY [string])"}),
    Broken("a dataset has no data split", "scenario", drop("dataset/r25_scores", "dataSplit"), frozenset({"Gate6DatasetShape"}),
           {"access_decisions": "unexpected row: (P6-10 [string], DENY [string])"}),
    Broken("the answer to a probe was stored before its dataset lost its split", "release", drop("dataset/r25_scores", "dataSplit"),
           frozenset({"Gate6DatasetShape", "Gate6StoredAnswerIsTheAnswerOfTheGrants"}),
           {"access_decisions": "unexpected row: (P6-10 [string], DENY [string])"}),
    # Gate 7
    Broken("the process that consumes a data product is named as its owner", "scenario", own_by_the_reader,
           frozenset({"Gate7OwningProcessProducesTheProduct"})),
    Broken("produces and consumes are swapped", "scenario", swap_produces_and_consumes,
           frozenset({"Gate7OwningProcessProducesTheProduct"}),
           {"data_product_placements": "unexpected row: (DP-PHYSICAL-MOVEMENT [string], DSBP-P-000890 [string], context [string])"}),
    # The rules of a gate find a record by its class. A record of another class may not state what they read.
    Broken("the reader owns a data product that is typed as a concept", "scenario",
           retyped("data-product/DP-PHYSICAL-MOVEMENT", "Concept", own_by_the_reader), frozenset({"PropertyBelongsToItsClass"}),
           {"data_product_placements": "expected row is missing: (DP-PHYSICAL-MOVEMENT [string], DSBP-P-000890 [string], owning-process [string])"}),
    Broken("a data product typed as an Option is produced and consumed", "scenario",
           retyped("data-product/DP-PHYSICAL-MOVEMENT", "Option", swap_produces_and_consumes), frozenset({"PropertyBelongsToItsClass"}),
           {"data_product_placements": "expected row is missing: (DP-PHYSICAL-MOVEMENT [string], DSBP-P-000890 [string], owning-process [string])",
            "record_classes": "unexpected row: (DP-PHYSICAL-MOVEMENT [string], Option [string])"}),
    Broken("a Lot implements an Option", "scenario", implements_from("lot/LOT-52"), frozenset({"PropertyBelongsToItsClass"})),
    Broken("a Potential Exposure carries an amount", "scenario", amount_on_the_exposure,
           frozenset({"Gate7PotentialExposureHasNoAmount", "PropertyBelongsToItsClass"}),
           {"exposure_and_impact": "expected row is missing: (EXP-0001 [string], POTENTIAL_EXPOSURE [string], null, null, SYNTHETIC [string])"}),
    Broken("a Potential Exposure is typed as a Quantified Impact", "scenario", add_type("exposure/EXP-0001", "QuantifiedImpact"),
           frozenset({"Gate7PotentialExposureHasNoAmount", "Gate7QuantifiedImpactHasAmountUnitAndProvenance"}),
           {"exposure_and_impact": "unexpected row: (EXP-0001 [string], QUANTIFIED_IMPACT [string], null, null, SYNTHETIC [string])"}),
    Broken("a Quantified Impact has no provenance class", "scenario", drop("impact/IMP-0002", "provenanceClass"),
           frozenset({"Gate7QuantifiedImpactHasAmountUnitAndProvenance"}),
           {"exposure_and_impact": "expected row is missing: (IMP-0002 [string], QUANTIFIED_IMPACT [string], 2000000.00 [decimal], "
                                   "USD/day [string], SCENARIO_ASSUMPTION [string])"}),
    # Gate 8
    Broken("an entry of a fork leaks into the close of its parent", "scenario", include("PC-2026-06-CANONICAL", "LE-0004"),
           frozenset({"Gate8CloseIncludesOnlyItsOwnLine"}),
           {"close_entries": "unexpected row: (PC-2026-06-CANONICAL [string], 2026-06 [string], LE-0004 [string], 2026-06 [string], "
                             "fork-ulsd-split-01 [string], LEAK [string])"}),
    Broken("an entry of scn-c-harvey-2017 leaks into the close of the Canonical World", "scenario", include("PC-2026-06-CANONICAL", "LE-0003"),
           frozenset({"Gate8CloseIncludesOnlyItsOwnLine"}),
           {"close_entries": "unexpected row: (PC-2026-06-CANONICAL [string], 2026-06 [string], LE-0003 [string], 2017-08 [string], "
                             "scn-c-harvey-2017 [string], LEAK [string])"}),
    Broken("an entry of a sibling Branch leaks into the close of a fork", "scenario", include("PC-2026-06-FORK", "LE-0003"),
           frozenset({"Gate8CloseIncludesOnlyItsOwnLine"}),
           {"close_entries": "unexpected row: (PC-2026-06-FORK [string], 2026-06 [string], LE-0003 [string], 2017-08 [string], "
                             "scn-c-harvey-2017 [string], LEAK [string])"}),
    Broken("owl:sameAs links two records", "release", same_as_between_records,
           frozenset({"Gate5NoSameAs", "OneValueOneDatatypeOneSpelling"}),
           {"same_as_links": "unexpected row: (https://ppc.local/id/lot/LOT-44 [string], https://ppc.local/id/lot/LOT-51 [string])"}),
    Broken("owl:sameAs links a record to two things that are no records", "release", same_as_from_a_record_to_two_things,
           frozenset({"Gate5NoSameAs", "OneValueOneDatatypeOneSpelling", "RecordHasOneIdentifier"}),
           {"same_as_links": f"unexpected row: (https://ppc.local/id/lot/LOT-44 [string], {NATIVE_TAGS[1]} [string])"}),
    Broken("a resolution probe has no answer", "release", drop_record("identity-resolution/P5-05"), frozenset({"Gate5ProbeHasOneAnswer"})),
    Broken("an identity resolution names no reference", "release", drop("identity-resolution/P5-05", "resolvedRef"), frozenset({"Gate5IdentityResolutionShape"})),
    Broken("a Crosswalk Assertion states owl:sameAs", "release",
           set_text("crosswalk-assertion/XW-0001", "mappingRelation", "owl:sameAs"), frozenset({"Gate5CrosswalkAssertionShape", "Gate5ResolutionRestsOnOneAcceptedAssertion"}),
           {"resolutions": "unexpected row: (P5-01 [string], UNRESOLVED [string])"}),
    Broken("an access probe has two answers", "release", second_answer, frozenset({"Gate6ProbeHasOneAnswer"})),
    Broken("an access decision is neither ALLOW nor DENY", "release", set_text("access-decision/P6-11", "decision", "MAYBE"),
           frozenset({"Gate6AccessDecisionRecordShape", "Gate6StoredAnswerIsTheAnswerOfTheGrants"})),
    Broken("an Access Grant has an effect that is neither ALLOW nor DENY", "scenario", set_text("access-grant/AG-G01", "effect", "MAYBE"),
           frozenset({"Gate1RelianceOnRevisionAvailableAtCutoff", "Gate6AccessGrantShape"}),
           {"revision_states": "unexpected row: (DEC-0001 [string], REV-A1 [string], EXCLUDED_NO_ACCESS [string])",
            "access_decisions": "unexpected row: (P6-01 [string], DENY [string])"}),
    Broken("a record has no identifier", "scenario", drop("lot/LOT-52", "recordId"), frozenset({"RecordHasOneIdentifier"}),
           {"lot_states": "expected row is missing: (LOT-52 [string]"}),
    Broken("a provenance class is none of the five", "scenario", set_text("impact/IMP-0001", "provenanceClass", "GUESSED"),
           frozenset({"ProvenanceClassIsOneOfFive"}),
           {"exposure_and_impact": "GUESSED [string])"}),
    Broken("a reliance link has no recording instant", "scenario", drop("reliance-link/RL-0001", "recordedAtUtc"), frozenset({"Gate1RelianceLinkShape", "Gate1RelianceOnRevisionAvailableAtCutoff"}),
           {"revision_states": "unexpected row: (DEC-0001 [string], REV-A1 [string], ACCESSIBLE_NOT_RELIED_ON [string])"}),
    Broken("a revision has no ingestion instant", "scenario", drop("revision/REV-B1", "ingestedAtUtc"), frozenset({"Gate1RevisionShape"}),
           {"revision_states": "expected row is missing: (DEC-0001 [string], REV-B1 [string]"}),
    Broken("a lot has a hold state that is no hold state", "scenario", set_text("lot/LOT-52", "holdState", "MAYBE"), frozenset({"Gate3LotShape"}),
           {"lot_states": "unexpected row: (LOT-52 [string], MAYBE [string]"}),
    Broken("an Instruction is typed as a Decision", "scenario", add_type("instruction/INS-0002", "Decision"), frozenset({"Gate1DecisionHasCutoffAndDecider", "Gate4InstructionIsNoDecision"}),
           {"record_classes": "unexpected row: (INS-0002 [string], Decision [string])"}),
    Broken("a Branch has no branch identifier", "scenario", drop("branch/scn-c-harvey-2017", "branchId"), frozenset({"Gate8BranchShape"})),
    Broken("a ledger entry names no Branch", "scenario", drop("ledger-entry/LE-0002", "onBranch"), frozenset({"Gate8CloseIncludesOnlyItsOwnLine", "Gate8LedgerEntryShape"}),
           {"close_entries": "expected row is missing: (PC-2026-06-CANONICAL [string], 2026-06 [string], LE-0002 [string]"}),
    Broken("a unit has no code", "scenario", drop("unit/P1", "unitCode"), frozenset({"UnitShape"}),
           {"unit_conversions": "expected row is missing"}),
    # The unit rule
    Broken("a unit conversion has no factor", "scenario", drop("unit-conversion/ppmw-to-P1", "factor"),
           frozenset({"UnitConversionShape"}), {"unit_conversions": "expected row is missing"}),
    Broken("an observation has no unit", "scenario", drop("observation/OBS-0001", "inUnit"),
           frozenset({"ObservationShape"}), {"unit_conversions": "expected row is missing"}),
    # Every record: a class, one identifier, and each value once, with one datatype and in one spelling.
    Broken("a record states a property no engine reads", "scenario", also("lot/LOT-52", "reviewNote", rdflib.Literal("checked")),
           frozenset({"OneValueOneDatatypeOneSpelling"})),
    Broken("a Lot is asked about at two instants", "scenario", also("lot/LOT-52", "atUtc", instant("2026-06-17T15:00:00.000000Z")),
           frozenset({"Gate3LotShape", "OneValueOneDatatypeOneSpelling"}),
           {"lot_states": "unexpected row: (LOT-52 [string], QUALITY_HOLD [string], 0 [integer], False [boolean])"}, relate_rows={}),
    Broken("the cutoff of a decision is written as a text", "scenario",
           put("decision/DEC-0001", "cutoffUtc", rdflib.Literal("2026-06-14T15:00:00.000000Z")),
           frozenset({"Gate1DecisionHasCutoffAndDecider", "Gate1ImplementedInstructionValidAtCutoff", "OneValueOneDatatypeOneSpelling"}),
           {"valid_instructions": "expected row is missing: (DEC-0001 [string], INS-0001 [string])",
            "revision_states": "unexpected row: (DEC-0001 [string], REV-A1 [string], null)"}, relate_rows={}),
    Broken("the instant of a probe has no time zone", "scenario",
           put("access-probe/P6-01", "atUtc", rdflib.Literal("2026-06-14T15:00:00", datatype=XSD.dateTime)),
           frozenset({"OneValueOneDatatypeOneSpelling"})),
    Broken("a grant names its person in small letters", "scenario", set_text("access-grant/AG-G01", "principalPersonId", "per-114"),
           frozenset({"Gate1RelianceOnRevisionAvailableAtCutoff", "Gate6StoredAnswerIsTheAnswerOfTheGrants", "OneValueOneDatatypeOneSpelling"}),
           {"revision_states": "unexpected row: (DEC-0001 [string], REV-A1 [string], EXCLUDED_NO_ACCESS [string])",
            "access_decisions": "unexpected row: (P6-01 [string], DENY [string])"}),
    Broken("a grant covers every action", "scenario", set_text("access-grant/AG-G01", "action", "*"),
           frozenset({"Gate1RelianceOnRevisionAvailableAtCutoff", "Gate6StoredAnswerIsTheAnswerOfTheGrants", "OneValueOneDatatypeOneSpelling"}),
           {"revision_states": "unexpected row: (DEC-0001 [string], REV-A1 [string], EXCLUDED_NO_ACCESS [string])",
            "access_decisions": "unexpected row: (P6-01 [string], DENY [string])"}),
    Broken("an amount has ten decimal places", "scenario", put("impact/IMP-0001", "amount", rdflib.Literal(Decimal("1250000.0000000001"))),
           frozenset({"OneValueOneDatatypeOneSpelling"}),
           {"exposure_and_impact": "unexpected row: (IMP-0001 [string], QUANTIFIED_IMPACT [string], 1250000.0000000001 [decimal]"}),
    Broken("a conversion factor is no number", "scenario",
           put("unit-conversion/ppmw-to-P1", "factor", rdflib.Literal("NaN", datatype=XSD.decimal)),
           frozenset({"OneValueOneDatatypeOneSpelling"}), {"unit_conversions": "which is no finite number"}),
    Broken("a grant points at a Dataset that is no record", "scenario", grant_for_a_dataset_that_is_no_record,
           frozenset({"Gate1RelianceOnRevisionAvailableAtCutoff", "Gate6AccessGrantShape", "PropertyBelongsToItsClass", "RecordHasOneIdentifier"}),
           {"revision_states": "unexpected row: (DEC-0001 [string], REV-A1 [string], EXCLUDED_NO_ACCESS [string])",
            "access_decisions": "unexpected row: (P6-01 [string], DENY [string])"}),
    Broken("a record has a class of another namespace", "scenario", class_of_another_namespace, frozenset({"RecordHasOneIdentifier"})),
    Broken("a decision considered a blank node", "scenario", option_that_is_a_blank_node,
           frozenset({"Gate1DecisionHasCutoffAndDecider", "OneValueOneDatatypeOneSpelling", "PropertyBelongsToItsClass", "RecordHasOneIdentifier"})),
    Broken("two Datasets share one identifier", "scenario", set_text("dataset/finance_close", "recordId", "commercial_orders"),
           frozenset({"Gate6StoredAnswerIsTheAnswerOfTheGrants", "RecordIdentifierNamesOneRecord"})),
    Broken("a Dataset identifier is written in capital letters", "scenario", set_text("dataset/r25_scores", "recordId", "R25_SCORES"),
           frozenset({"Gate6DatasetShape"})),
    Broken("the Dataset of a grant is typed as a Unit", "scenario", dataset_typed_as_a_unit,
           frozenset({"Gate1RevisionShape", "Gate6AccessGrantShape", "Gate6ProbeHasOneAnswer", "PropertyBelongsToItsClass", "UnitShape"}),
           {"revision_states": "expected row is missing: (DEC-0001 [string], REV-A1 [string], RELIED_ON [string])",
            "access_decisions": "expected row is missing: (P6-01 [string], ALLOW [string])"}),
    # What a probe asks, and the clocks of a record.
    Broken("a resolution probe names no native identifier", "stated", drop("resolution-probe/P5-01", "nativeId"),
           frozenset({"Gate5ProbeHasOneAnswer"}), {"resolutions": "expected row is missing: (P5-01 [string], ppc:unit/5A [string])"}),
    Broken("an access probe names no person", "scenario", drop("access-probe/P6-01", "principalPersonId"),
           frozenset({"Gate6ProbeHasOneAnswer"}), {"access_decisions": "expected row is missing: (P6-01 [string], ALLOW [string])"}),
    Broken("a Release Authorization in force holds two revocation recording instants", "scenario", two_revocation_recordings,
           frozenset({"Gate3ReleaseAuthorizationShape", "OneValueOneDatatypeOneSpelling"})),
    Broken("a revision is ingested before it is delivered", "scenario",
           put("revision/REV-B1", "ingestedAtUtc", instant("2026-06-01T00:00:00.000000Z")), frozenset({"Gate1RevisionShape"})),
    Broken("a DENY grant has no recording instant", "scenario", drop("access-grant/AG-G03", "recordedAtUtc"),
           frozenset({"Gate6AccessGrantShape", "Gate6StoredAnswerIsTheAnswerOfTheGrants"}),
           {"revision_states": "unexpected row: (DEC-0001 [string], REV-D1 [string], ACCESSIBLE_NOT_RELIED_ON [string])",
            "access_decisions": "unexpected row: (P6-02 [string], ALLOW [string])"}),
    Broken("a stored identity answer has another class and merges a colliding tag", "release",
           answer_of_another_class("identity-resolution/P5-03", "resolvedRef", TI_101_CDU),
           frozenset({"Gate5ProbeHasOneAnswer", "PropertyBelongsToItsClass"})),
    Broken("a stored access answer has another class and opens the hold-out data", "release",
           answer_of_another_class("access-decision/P6-09", "decision", "ALLOW"),
           frozenset({"Gate6ProbeHasOneAnswer", "PropertyBelongsToItsClass"})),
    Broken("an accepted assertion names the word UNRESOLVED as its reference", "stated",
           set_text("crosswalk-assertion/XW-0001", "canonicalRef", "UNRESOLVED"),
           frozenset({"Gate5UnresolvedOnlyWhenTheAssertionsLeaveDoubt", "OneValueOneDatatypeOneSpelling"}),
           {"resolutions": "unexpected row: (P5-01 [string], UNRESOLVED [string])"}),
    Broken("a conflicting assertion names no reference", "stated", conflict_without_a_reference,
           frozenset({"Gate5CrosswalkAssertionShape"}), {"resolutions": "unexpected row: (P5-01 [string], UNRESOLVED [string])"}),
    Broken("an entry of another period is in the close", "scenario", set_text("ledger-entry/LE-0002", "period", "2026-05"),
           frozenset({"Gate8CloseIncludesOnlyItsOwnLine"}),
           {"close_entries": "unexpected row: (PC-2026-06-CANONICAL [string], 2026-06 [string], LE-0002 [string], 2026-05 [string], "
                             "canonical [string], OWN [string])"}),
)


# The class table allows these and the hand-written scenario has no record that shows them.
CLASSES_THE_SCENARIO_DOES_NOT_SHOW = frozenset({
    ("aboutDataProduct", "PotentialExposure"), ("aboutDataProduct", "QuantifiedImpact"), ("aboutDataProduct", "DataProductBinding"),
    ("validUntilUtc", "ReleaseAuthorization"),
})

BROKEN_BY_NAME = {broken.name: broken for broken in BROKEN}


@lru_cache(maxsize=None)
def broken_graph(name: str) -> rdflib.Graph:
    return BROKEN_BY_NAME[name].graph()


def changed_queries(problems: dict[str, list[str]]) -> dict[str, list[str]]:
    return {name: found for name, found in problems.items() if found}


def findings(problems: dict[str, list[str]]) -> str:
    """Every finding on its own line, so a failure prints the rows in full."""
    return "\n".join(f"{name}: {problem}" for name, found in sorted(problems.items()) for problem in found)


def slug(name: str) -> str:
    return "".join(letter if letter.isalnum() else "_" for letter in name.lower()).strip("_")


def json_file(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def schema_errors(schema_path: Path, document: Any) -> list[str]:
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource

    common = json_file(xw.COMMON_SCHEMA_PATH)
    schema = json_file(schema_path)
    Draft202012Validator.check_schema(schema)
    registry = Registry().with_resources([(common["$id"], Resource.from_contents(common))])
    return sorted(error.message for error in Draft202012Validator(schema, registry=registry).iter_errors(document))


BROKEN_RELATE_PATH = sr.GATES_DIR / "relate_broken_gates.json"
# A statement about a thing that is no record, a class of a namespace the projection does not name and a statement
# that points at a blank node are not projected, so the property graph cannot show them. The loss report lists
# each, and the release stops there. pyshacl refuses all three.
SAME_AS_OF_NO_RECORD = "owl:sameAs links a native tag to a canonical tag"
NOT_PROJECTED = frozenset({SAME_AS_OF_NO_RECORD, "a record has a class of another namespace", "a decision considered a blank node"})
PROJECTED = tuple(broken for broken in BROKEN if broken.name not in NOT_PROJECTED)

# Every query on which Oxigraph and Relate answer a broken gate differently, with the reason. pyshacl refuses each
# of these graphs, so none is a graph the engines must agree on. A fixture that is not listed here gets the same
# rows from both engines for all twelve queries, which BrokenGateTests checks.
# Relate holds an instant as UTC text, so a cutoff that is written as a text gives the statements of the sound
# graph. The datatype is kept in the catalog only, which the loss report says. pyshacl refuses the graph.
SEED_OF_THE_SOUND_GRAPH = "the cutoff of a decision is written as a text"
_TEXT_CUTOFF = ("Relate holds every instant as text, so it is loaded with the statements of the sound graph and gives the "
                "sound rows. Oxigraph does not compare a text with an instant.")
ENGINES_DIFFER: dict[tuple[str, str], str] = {
    ("a Lot is asked about at two instants", "lot_states"):
        "Oxigraph answers once for each of the two instants, which gives two rows. Relate holds the two instants as one "
        "list, which gives one row.",
    ("the cutoff of a decision is written as a text", "valid_instructions"): _TEXT_CUTOFF,
    ("the cutoff of a decision is written as a text", "revision_states"): _TEXT_CUTOFF,
    ("a conversion factor is no number", "unit_conversions"):
        "Each engine returns NaN in the row, and the reader of the rows refuses it from either, so there are no two "
        "answers to compare.",
}


def recorded_broken_run(name: str, record: dict[str, Any] | None = None, sound: dict[str, Any] | None = None) -> dict[str, Any]:
    """The recorded Relate run of one broken gate, in the form of the record of the sound graph.

    The record keeps, for each broken gate, only the rows of the queries whose answer differs
    from the sound graph's. The other rows are the sound record's.
    """
    record = json_file(BROKEN_RELATE_PATH) if record is None else record
    sound = json_file(sr.RELATE_EVIDENCE_PATH) if sound is None else sound
    entry = record["fixtures"][name]
    return {
        "relate_version": record["relate_version"],
        "cypher_seed_sha256": entry["cypher_seed_sha256"],
        "query_sha256": record["query_sha256"],
        "rows": {**sound["rows"], **entry["changed_rows"]},
    }


# ---------------------------------------------------------------------------------------
# One statement changed at a time
# ---------------------------------------------------------------------------------------

# The shapes that hold a stored answer to the rule. Each recomputes the answer in SPARQL.
STORED_ANSWER_SHAPES = frozenset({
    "Gate6StoredAnswerIsTheAnswerOfTheGrants", "Gate5CollidingIdentifierStaysUnresolved",
    "Gate5ResolutionRestsOnOneAcceptedAssertion", "Gate5UnresolvedOnlyWhenTheAssertionsLeaveDoubt",
})


@dataclass(frozen=True)
class Change:
    """One statement of the stated graph taken away, added or replaced."""
    kind: str
    subject: Any
    predicate: Any
    old: Any
    new: Any

    def apply(self, graph: rdflib.Graph) -> None:
        if self.old is not None:
            graph.remove((self.subject, self.predicate, self.old))
        if self.new is not None:
            graph.add((self.subject, self.predicate, self.new))

    def label(self) -> str:
        old = "nothing" if self.old is None else self.old.n3()
        new = "nothing" if self.new is None else self.new.n3()
        return f"{self.kind}: <{self.subject}> <{self.predicate}> {old} becomes {new}"


def _term_key(term: Any) -> tuple[str, str]:
    return (type(term).__name__, term.n3())


def other_spellings(value: Any) -> list[tuple[str, Any]]:
    """Return the ways one value is written wrongly: another kind, another datatype or another spelling."""
    if isinstance(value, rdflib.URIRef):
        return [("a text in the place of a record", rdflib.Literal(str(value))),
                ("a blank node in the place of a record", rdflib.BNode("changed")),
                ("a thing that is no record", rdflib.URIRef(str(value) + "-unknown"))]
    found: list[tuple[str, Any]] = [("a record in the place of a value", rec("lot/LOT-44"))]
    if value.datatype == XSD.dateTime:
        moment = value.toPython()
        found += [
            ("an instant as a text", rdflib.Literal(str(value))),
            ("an instant in another offset", rdflib.Literal(moment.astimezone(timezone(timedelta(hours=-5))))),
            ("an instant without a zone", rdflib.Literal(moment.replace(tzinfo=None))),
            ("a date in the place of an instant", rdflib.Literal(moment.date())),
            ("an instant one microsecond later", rdflib.Literal(moment + timedelta(microseconds=1))),
            ("an instant one microsecond earlier", rdflib.Literal(moment - timedelta(microseconds=1))),
        ]
    elif value.datatype == XSD.decimal:
        number = value.toPython()
        found += [
            ("a decimal as a text", rdflib.Literal(str(value))),
            ("a decimal as a double", rdflib.Literal(float(number))),
            ("a decimal with ten decimal places", rdflib.Literal(number + Decimal("0.0000000001"))),
            ("a decimal that is no number", rdflib.Literal("NaN", datatype=XSD.decimal)),
            ("a decimal of twelve digits", rdflib.Literal(number + Decimal("100000000000"))),
        ]
    elif value.datatype == XSD.boolean:
        found += [("a boolean as a text", rdflib.Literal(str(value))), ("the other boolean", rdflib.Literal(not value.toPython())),
                  ("a number in the place of a boolean", rdflib.Literal(1))]
    else:
        text = str(value)
        found += [
            ("a text with a space after it", rdflib.Literal(text + " ")),
            ("a text with a space before it", rdflib.Literal(" " + text)),
            ("a text with a line break after it", rdflib.Literal(text + "\n")),
            ("a text with a language tag", rdflib.Literal(text, lang="en")),
            ("a wildcard", rdflib.Literal("*")),
            ("an empty text", rdflib.Literal("")),
            ("the word UNRESOLVED", rdflib.Literal("UNRESOLVED")),
        ]
        if text:
            # A value of the same form that no other record states: a digit after a digit, a letter of the same case after a letter.
            more = "9" if text[-1].isdigit() else ("X" if text.isupper() else "x")
            found.append(("a value no other record states", rdflib.Literal(text + more)))
        if text.swapcase() != text:
            found.append(("a text in the other letter case", rdflib.Literal(text.swapcase())))
        if text.isdigit():
            found.append(("a number in the place of a text", rdflib.Literal(int(text))))
    return found


def one_statement_changes(stated: rdflib.Graph) -> list[Change]:
    """Return every change the sweep makes to the stated graph, in a fixed order.

    Each statement is taken away. It is given a second value. Its value is replaced by other
    values the same property has elsewhere: by all of them when there are at most five, and
    by the two nearest in sorted order when there are more. Its value is written in each way
    :func:`other_spellings` gives, except for a class statement. And an instant is replaced
    by the nearest other instants of the whole graph.
    """
    triples = sorted(stated, key=lambda triple: (str(triple[0]), str(triple[1]), _term_key(triple[2])))
    values: dict[Any, list[Any]] = {}
    for _, predicate, value in triples:
        if value not in values.setdefault(predicate, []):
            values[predicate].append(value)
    for found in values.values():
        found.sort(key=_term_key)
    instants = sorted({value for _, _, value in triples if isinstance(value, rdflib.Literal) and value.datatype == XSD.dateTime},
                      key=lambda value: value.toPython())
    changes: list[Change] = []
    for subject, predicate, value in triples:
        changes.append(Change("the statement is taken away", subject, predicate, value, None))
        choices = values[predicate]
        others = [choice for choice in choices if choice != value]
        if others:
            at = choices.index(value)
            near = [choices[(at + 1) % len(choices)], choices[(at - 1) % len(choices)]]
            swaps = others if len(others) <= 5 else list(dict.fromkeys(near))
            changes += [Change("another value of the same property", subject, predicate, value, other) for other in swaps]
            changes.append(Change("a second value", subject, predicate, None, near[0]))
        elif isinstance(value, rdflib.Literal) and value.datatype in (None, XSD.string):
            changes.append(Change("a second value", subject, predicate, None, rdflib.Literal(str(value) + "-2")))
        if predicate != RDF.type:
            changes += [Change(kind, subject, predicate, value, new) for kind, new in other_spellings(value)]
        if value in instants:
            # The instant just before and just after in the whole graph, whatever property states it. A probe then
            # asks exactly at the start or the end of a grant, where a rule that reads < for <= would show.
            at = instants.index(value)
            for other in dict.fromkeys((instants[(at + 1) % len(instants)], instants[(at - 1) % len(instants)])):
                if other != value:
                    changes.append(Change("the nearest other instant of the graph", subject, predicate, value, other))
    return changes


@lru_cache(maxsize=1)
def stated() -> rdflib.Graph:
    return sr.stated_graph()


@lru_cache(maxsize=1)
def all_changes() -> tuple[Change, ...]:
    return tuple(one_statement_changes(stated()))


def sampled_changes() -> list[int]:
    """Return the changes the offline sweep tries: for each property, the first statement with each kind of change."""
    first: dict[tuple[Any, str], int] = {}
    for index, change in enumerate(all_changes()):
        first.setdefault((change.predicate, change.kind), index)
    return sorted(first.values())


@contextmanager
def parsed_queries_kept() -> Iterator[None]:
    """Let rdflib parse each SPARQL text once while the block runs.

    ``pyshacl`` hands rdflib the text of a SPARQL constraint once for every focus node, and
    rdflib parses it each time, which is most of the time one validation takes. Inside this
    block a parsed text is kept and used again. Nothing else changes: the same query is
    evaluated on the same graph with the same bindings. The sweep validates thousands of
    graphs and uses this. The tests of the broken gates and of the release graph do not.
    """
    from rdflib.plugins.sparql import processor
    from rdflib.plugins.sparql.algebra import translateQuery
    from rdflib.plugins.sparql.parser import parseQuery

    original = processor.SPARQLProcessor.query
    kept: dict[Any, Any] = {}

    def query(self, strOrQuery, initBindings=None, initNs=None, base=None, DEBUG=False):
        if isinstance(strOrQuery, str):
            key = (strOrQuery, base, tuple(sorted((initNs or {}).items())))
            if key not in kept:
                kept[key] = translateQuery(parseQuery(strOrQuery), base, initNs)
            strOrQuery = kept[key]
        return original(self, strOrQuery, initBindings, initNs, base, DEBUG)

    processor.SPARQLProcessor.query = query
    try:
        yield
    finally:
        processor.SPARQLProcessor.query = original


def oxigraph_answers(graph: rdflib.Graph) -> dict[str, list[tuple[Any, ...]]]:
    """The typed rows Oxigraph returns for each of the twelve gate queries."""
    store = sr.oxigraph_store(graph)
    return {name: sr.sparql_rows(store, (sr.SPARQL_DIR / f"{name}.rq").read_text(encoding="utf-8"), query["columns"])
            for name, query in EXPECTED.items()}


def python_answers(graph: rdflib.Graph) -> dict[str, dict[Any, Any]]:
    """The answers of the three Python rules of issue 265, under the name of the query that asks the same."""
    return {
        "access_decisions": {sr._text(graph, probe, "recordId"): sr.access_answer(graph, probe)
                             for probe in sr._of_class(graph, "AccessProbe")},
        "resolutions": {sr._text(graph, probe, "recordId"): sr.identity_answer(graph, probe)
                        for probe in sr._of_class(graph, "ResolutionProbe")},
        "lot_states": sr.release_answers(graph),
    }


# The column of each query that holds the answer of a Python rule. The first column names the probe or the Lot.
PYTHON_ANSWER_COLUMN = {"access_decisions": 1, "resolutions": 1, "lot_states": 3}


def engine_differences(graph: rdflib.Graph, relate: str | None = None) -> list[str]:
    """Return every way the engines disagree about a graph. For a graph the shapes accept there must be none.

    The property graph must carry every statement. The Python rules must give the answers of
    the Oxigraph rows. With ``relate``, the path of the Relate program, Relate must return
    the rows Oxigraph returns for all twelve queries.
    """
    lpg = sr.project_lpg(graph)
    found = [f"the property graph does not carry: {row['subject']} {row['predicate']} ({row['reason']})" for row in lpg["not_projected"]]
    try:
        oxigraph = oxigraph_answers(graph)
    except ValueError as exc:
        return found + [f"Oxigraph: {exc}"]
    python = python_answers(graph)
    for name, column in PYTHON_ANSWER_COLUMN.items():
        engine = {row[0]: row[column] for row in oxigraph[name]}
        for key in sorted(set(engine) | set(python[name]), key=str):
            if key not in engine or key not in python[name] or engine[key] != python[name][key]:
                found.append(f"{name}, {key}: the Python rule gives {python[name].get(key, 'no answer')!r} "
                             f"and Oxigraph gives {engine.get(key, 'no row')!r}")
    if relate is not None and not lpg["not_projected"]:
        run = sr.record_relate_evidence(relate, lpg)
        for name, query in EXPECTED.items():
            try:
                rows = sr.typed_relate_rows(run["rows"][name], query)
            except ValueError as exc:
                found.append(f"{name}: {exc}")
                continue
            found += [f"{name}, Relate against Oxigraph: {difference}"
                      for difference in sr.row_differences(rows, oxigraph[name], decimal_digits=sr.CYPHER_DECIMAL_DIGITS)]
    return found


def judge_change(index: int, relate: str | None = None) -> dict[str, Any]:
    """Make one change, build the release graph from it and say what the shapes and the engines make of it.

    The result holds the shapes that refuse the graph and the problems found. A problem is an
    exception in a Python rule, a disagreement between engines about a graph the shapes
    accept, or a graph that only a stored-answer shape refuses: there the Python rule that
    computed the answer and the SPARQL of the shape disagree, and no other shape saw why.
    """
    change = all_changes()[index]
    graph = copy_of(stated())
    change.apply(graph)
    noise = logging.getLogger("rdflib.term")
    level = noise.level
    noise.setLevel(logging.ERROR)  # rdflib warns about each literal it cannot read. The shapes report those.
    try:
        try:
            graph = sr.release_graph(stated=graph)
        except Exception as exc:  # noqa: BLE001  A rule that raises has not failed closed.
            return {"index": index, "shapes": [], "problems": [f"the Python rules raise {type(exc).__name__}: {exc}"]}
        with parsed_queries_kept():
            shapes = sorted(violated_shapes(graph))
        if shapes:
            only_stored = set(shapes) <= STORED_ANSWER_SHAPES
            return {"index": index, "shapes": shapes,
                    "problems": ["only a stored-answer shape refuses the graph: " + ", ".join(shapes)] if only_stored else []}
        return {"index": index, "shapes": [], "problems": engine_differences(graph, relate)}
    finally:
        noise.setLevel(level)


def judge_changes(indexes: Sequence[int], relate: str | None = None) -> list[dict[str, Any]]:
    """Judge many changes, several at a time on a machine with several processors."""
    workers = min(len(indexes), os.cpu_count() or 1)
    if workers <= 1:
        return [judge_change(index, relate) for index in indexes]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(judge_change, indexes, [relate] * len(indexes), chunksize=max(1, len(indexes) // (workers * 8))))


def sweep_problems(results: Sequence[dict[str, Any]]) -> list[str]:
    changes = all_changes()
    return [f"{changes[result['index']].label()}: {problem}" for result in results for problem in result["problems"]]


SWEEP_RECORD_PATH = sr.GATES_DIR / "sweep_record.json"
# The Python rules the sweep compares with the graph engines, and the readers that feed them.
PYTHON_RULES = ("integration/v2/authority.py", "integration/v2/clocks.py", "integration/v2/crosswalks.py",
                "integration/v2/semantic_release.py")
# Counted once from the stated graph. A changed scenario, seed or kind of change shows here first.
STATED_STATEMENTS = 831
CHANGES_BY_KIND: dict[str, int] = {
    "a blank node in the place of a record": 60,
    "a boolean as a text": 14,
    "a date in the place of an instant": 117,
    "a decimal as a double": 4,
    "a decimal as a text": 4,
    "a decimal of twelve digits": 4,
    "a decimal that is no number": 4,
    "a decimal with ten decimal places": 4,
    "a number in the place of a boolean": 14,
    "a number in the place of a text": 5,
    "a record in the place of a value": 655,
    "a second value": 816,
    "a text in the other letter case": 509,
    "a text in the place of a record": 60,
    "a text with a language tag": 520,
    "a text with a line break after it": 520,
    "a text with a space after it": 520,
    "a text with a space before it": 520,
    "a thing that is no record": 60,
    "a value no other record states": 520,
    "a wildcard": 520,
    "an empty text": 520,
    "an instant as a text": 117,
    "an instant in another offset": 117,
    "an instant one microsecond earlier": 117,
    "an instant one microsecond later": 117,
    "an instant without a zone": 117,
    "another value of the same property": 1439,
    "the nearest other instant of the graph": 234,
    "the other boolean": 14,
    "the statement is taken away": 831,
    "the word UNRESOLVED": 520,
}
SAMPLED_AND_ACCEPTED = (595, 116)


def sweep_key() -> dict[str, Any]:
    """Return what a recorded sweep is tied to: the changes it made and every rule it ran them through.

    The list of changes names every statement of the stated graph, so it stands for the scenario and the
    Crosswalk Assertions. The ontology gives the class closure of every swept graph.
    """
    return {
        "changes_sha256": hashlib.sha256("\n".join(change.label() for change in all_changes()).encode("utf-8")).hexdigest(),
        "shapes_sha256": sha256(sr.SHAPES_PATH),
        "ontology_sha256": sha256(sr.ONTOLOGY_PATH),
        "sparql_queries": {name: sha256(sr.SPARQL_DIR / f"{name}.rq") for name in sorted(EXPECTED)},
        "cypher_queries": {name: sha256(sr.CYPHER_DIR / f"{name}.cypher") for name in sorted(EXPECTED)},
        "python_rules": {name: sha256(ROOT / name) for name in PYTHON_RULES},
        "engine_versions": sr.installed_engine_versions(),
    }


def sweep_record(results: Sequence[dict[str, Any]], retyped: Sequence[tuple[str, str, list[str]]], relate_version: str) -> dict[str, Any]:
    """Return the record of a whole sweep: how many changed graphs each kind of change gave and how many pyshacl accepted.

    ``retyped`` holds the verdict of pyshacl on a record of every pattern that was given every other class.
    """
    changes = all_changes()
    by_kind: dict[str, dict[str, int]] = {}
    for result in results:
        row = by_kind.setdefault(changes[result["index"]].kind, {"changes": 0, "accepted": 0})
        row["changes"] += 1
        row["accepted"] += 0 if result["shapes"] or result["problems"] else 1
    accepted = sum(row["accepted"] for row in by_kind.values())
    return {
        "schema_version": sr.SEMANTIC_RELEASE_VERSION,
        "provenance_class": "OBSERVED",
        "relate_version": relate_version,
        **sweep_key(),
        "changes": len(results),
        "accepted": accepted,
        "refused": len(results) - accepted,
        "by_kind": dict(sorted(by_kind.items())),
        "problems": sweep_problems(results),
        "retyped_records": {"changes": len(retyped), "accepted": sorted([own, other] for own, other, shapes in retyped if not shapes)},
    }


def engine_row_differences(graph: rdflib.Graph, relate_rows: dict[str, list[list[Any]]], query: str) -> list[str]:
    """Return how the rows Relate gave for one query differ from the rows Oxigraph gives for it."""
    text = (sr.SPARQL_DIR / f"{query}.rq").read_text(encoding="utf-8")
    try:
        oxigraph = sr.sparql_rows(sr.oxigraph_store(graph), text, EXPECTED[query]["columns"])
        relate = sr.typed_relate_rows(relate_rows[query], EXPECTED[query])
    except ValueError as exc:
        return [f"an engine returns a value its column cannot take: {exc}"]
    return sr.row_differences(relate, oxigraph, decimal_digits=sr.CYPHER_DECIMAL_DIGITS)


ADAPTER = json_file(sr.ADAPTER_PATH)
UPSTREAM = ADAPTER["approved_upstream_release"]


class AdapterPinTests(unittest.TestCase):
    """The v2 adapter record pins the approved upstream release and leaves the v1 record alone."""

    def test_the_adapter_is_a_valid_closed_record_of_an_approved_release(self):
        schema = ROOT / "schemas" / "v2" / "semantic_adapter_v2.schema.json"
        self.assertEqual(schema_errors(schema, ADAPTER), [])
        self.assertEqual(ADAPTER["maturity_status"], "APPROVED_UPSTREAM_RELEASE")
        self.assertEqual(UPSTREAM["release_tag"], "downstream-ontology-1.0.1")
        self.assertEqual(UPSTREAM["namespace"], "https://w3id.org/ds-bp/ontology/")
        self.assertNotEqual(schema_errors(schema, {**ADAPTER, "extra": 1}), [], "an unknown key is accepted")
        self.assertNotEqual(schema_errors(schema, {**ADAPTER, "maturity_status": "PROVISIONAL_COMMIT_PIN"}), [],
                            "the v2 adapter may rest on a commit pin again")

    def test_the_mirror_of_the_package_index_has_the_pinned_digest(self):
        mirror = ROOT / UPSTREAM["package_index"]["mirror_path"]
        self.assertEqual(sha256(mirror), UPSTREAM["package_index"]["sha256"], "the package index mirror is not the pinned file")
        self.assertEqual(json_file(mirror)["commit"], UPSTREAM["commit"])

    def test_every_module_pin_is_the_one_the_package_index_lists(self):
        index = json_file(ROOT / UPSTREAM["package_index"]["mirror_path"])
        listed = {entry["module"]: entry for entry in index["inputs"]}
        pinned = {entry["module"]: entry for entry in UPSTREAM["modules"]}
        self.assertEqual(len(UPSTREAM["modules"]), 13)
        self.assertEqual(sorted(pinned), sorted(index["modules"]))
        self.assertEqual(sorted(pinned), sorted(listed))
        for name, module in pinned.items():
            records = index["packageRecords"][name]
            self.assertEqual(
                (module["version"], module["path"], module["sha256"], module["shapes_sha256"], module["manifest_sha256"]),
                (listed[name]["version"], listed[name]["path"], listed[name]["sha256"], records["shapes"]["sha256"],
                 records["manifest"]["sha256"]),
                f"the pin of the module {name} is not the one the package index lists")

    def test_the_v1_adapter_is_byte_identical(self):
        v1 = ADAPTER["v1_adapter"]
        self.assertEqual(sha256(ROOT / v1["path"]), v1["sha256"], "the v1 adapter record changed")
        self.assertEqual(json_file(ROOT / v1["path"])["maturity_status"], v1["maturity_status"])

    def test_the_three_upstream_open_items_are_recorded(self):
        items = ADAPTER["known_open_items"]
        self.assertEqual([item["item_id"] for item in items], ["EPM-OPEN-01", "EPM-OPEN-02", "EPM-OPEN-03"])
        modules = {module["module"] for module in UPSTREAM["modules"]}
        for item in items:
            self.assertIn(item["module"], modules, item["item_id"])
            for part in ("summary", "upstream_record", "ppc_rule"):
                self.assertTrue(item[part].strip(), f"{item['item_id']} has no {part}")

    def test_the_release_build_checks_the_same_pins(self):
        self.assertEqual(sr.adapter_problems(), [], "the release build refuses the committed adapter record")

    def test_nothing_imports_the_upstream_ontology(self):
        self.assertIs(ADAPTER["import_policy"]["blanket_owl_imports"], False)
        for path in (sr.ONTOLOGY_PATH, sr.SHAPES_PATH, sr.SCENARIO_PATH):
            graph = rdflib.Graph().parse(path, format="turtle")
            self.assertEqual(list(graph.triples((None, OWL.imports, None))), [], f"{path.name} imports an ontology")
        self.assertEqual(list(release().triples((None, OWL.imports, None))), [])


class CrosswalkTests(unittest.TestCase):
    """A native identifier resolves only when its accepted identity assertions in force all name one reference and no conflict is in force."""

    SEED = xw.load_seed()
    AT = clocks.utc_z_to_micros("2026-06-14T15:00:00.000000Z")

    def resolve(self, assertions, **changes):
        request = {"source_system": "edi_engineering", "source_namespace": "dexpi-plant-section", "native_id": "510", "at": self.AT}
        request.update(changes)
        return xw.resolve(assertions, **request)

    def test_the_seed_is_sound_and_every_row_is_synthetic(self):
        self.assertEqual(xw.seed_problems(self.SEED), [])
        self.assertEqual(len(self.SEED["assertions"]), 21)
        self.assertEqual({assertion["provenance_class"] for assertion in self.SEED["assertions"]}, {"SYNTHETIC"})
        self.assertEqual({assertion["steward_ref"] for assertion in self.SEED["assertions"]}, {xw.IDENTITY_STEWARD})

    def test_owl_same_as_is_no_mapping_relation(self):
        self.assertNotIn(xw.BANNED_RELATION, xw.IDENTITY_RELATIONS)
        schema = json_file(xw.SCHEMA_PATH)
        self.assertNotIn(xw.BANNED_RELATION, schema["properties"]["mapping_relation"]["enum"])
        for relation in (xw.BANNED_RELATION, "owl:equivalentClass", "skos:sameAs", ""):
            seed = {**self.SEED, "assertions": [{**self.SEED["assertions"][0], "mapping_relation": relation}] + self.SEED["assertions"][1:]}
            self.assertNotEqual(xw.seed_problems(seed), [], f"the mapping relation {relation!r} is accepted")
            with self.assertRaises(ValueError):
                xw.compile_rows(seed)

    def test_the_resolver_gives_the_hand_written_answers(self):
        graph = release()
        stored = {}
        for answer in graph.subjects(RDF.type, B.IdentityResolution):
            probe = graph.value(answer, B.answersProbe)
            stored[str(graph.value(probe, B.recordId))] = str(graph.value(answer, B.resolvedRef))
        expected = {row[0]: row[1] for row in EXPECTED["resolutions"]["rows"]}
        self.assertEqual(len(expected), 20)
        self.assertEqual(stored["P5-03"], xw.UNRESOLVED, "the colliding tag TI-101 is merged")
        self.assertEqual(stored, expected, "the resolver does not give the hand-written answers")
        self.assertEqual(sum(answer == xw.UNRESOLVED for answer in expected.values()), 10)

    def test_zero_many_and_conflicting_assertions_stay_unresolved(self):
        one = dict(self.SEED["assertions"][0])
        self.assertEqual((one["native_id"], one["canonical_ref"], one["status"]), ("510", "ppc:unit/5A", "ACCEPTED"))
        self.assertEqual(self.resolve([one]), "ppc:unit/5A")
        self.assertEqual(self.resolve([]), xw.UNRESOLVED, "an identifier nobody mapped resolves")
        other = {**one, "assertion_id": "XW-9001", "canonical_ref": "ppc:unit/5B"}
        self.assertEqual(self.resolve([one, other]), xw.UNRESOLVED, "an identifier with two accepted meanings resolves")
        self.assertEqual(self.resolve([other, one]), xw.UNRESOLVED, "an identifier with two accepted meanings resolves")
        self.assertEqual(self.resolve([one, {**one, "assertion_id": "XW-9002"}]), "ppc:unit/5A")
        conflict = {**other, "status": "CONFLICT"}
        self.assertEqual(self.resolve([one, conflict]), xw.UNRESOLVED, "a conflict in force is passed over")
        self.assertEqual(self.resolve([conflict, one]), xw.UNRESOLVED, "a conflict in force is passed over")
        for status in ("PROPOSED", "REJECTED", "SUPERSEDED", "CONFLICT", "accepted", ""):
            self.assertEqual(self.resolve([{**one, "status": status}]), xw.UNRESOLVED, f"a mapping with the status {status!r} resolves")
        for relation in ("skos:closeMatch", "skos:broadMatch", "skos:narrowMatch", "skos:relatedMatch", "ppcb:formerlyIdentified",
                         xw.BANNED_RELATION):
            self.assertEqual(self.resolve([{**one, "mapping_relation": relation}]), xw.UNRESOLVED, f"{relation} is taken as an identity")
        self.assertEqual(self.resolve([{**one, "mapping_relation": "skos:exactMatch"}]), "ppc:unit/5A")

    def test_an_accepted_assertion_that_names_nothing_resolves_nothing(self):
        one = dict(self.SEED["assertions"][0])
        self.assertEqual(self.resolve([one]), "ppc:unit/5A")
        for nameless in ("", "  ", None, 5, ["ppc:unit/5A"], {"ref": "ppc:unit/5A"}):
            self.assertEqual(self.resolve([{**one, "canonical_ref": nameless}]), xw.UNRESOLVED,
                             f"an accepted assertion that names {nameless!r} resolves to it")
            self.assertEqual(self.resolve([one, {**one, "assertion_id": "XW-9003", "canonical_ref": nameless}]), xw.UNRESOLVED,
                             f"a second accepted assertion that names {nameless!r} leaves no doubt")

    def test_an_assertion_whose_validity_cannot_be_read_leaves_doubt(self):
        one = dict(self.SEED["assertions"][0])
        for status in ("CONFLICT", "ACCEPTED"):
            other = {**one, "assertion_id": "XW-9004", "canonical_ref": "ppc:unit/5B", "status": status}
            for clock, unread in (("valid_from_utc", None), ("valid_from_utc", "2026-06-01"), ("valid_from_utc", 5),
                                  ("valid_to_utc", "2026-06-01"), ("valid_to_utc", 5)):
                self.assertEqual(self.resolve([one, {**other, clock: unread}]), xw.UNRESOLVED,
                                 f"a {status} assertion whose {clock} is {unread!r} is passed over")
            for clock in ("valid_from_utc", "valid_to_utc"):
                without = {key: value for key, value in other.items() if key != clock}
                self.assertEqual(self.resolve([one, without]), xw.UNRESOLVED, f"a {status} assertion without {clock} is passed over")
        # A rejected mapping and one of another identifier never count, whatever their clocks say.
        for harmless in ({"status": "REJECTED"}, {"native_id": "511"}):
            self.assertEqual(self.resolve([one, {**one, "assertion_id": "XW-9004", "valid_from_utc": None, **harmless}]), "ppc:unit/5A")

    def test_validity_is_half_open_and_the_identifier_is_compared_exactly(self):
        one = {**self.SEED["assertions"][0], "valid_to_utc": "2026-07-01T05:00:00.000000Z"}
        start, end = (clocks.utc_z_to_micros(one[field]) for field in ("valid_from_utc", "valid_to_utc"))
        self.assertEqual(self.resolve([one], at=start), "ppc:unit/5A")
        self.assertEqual(self.resolve([one], at=start - 1), xw.UNRESOLVED, "a mapping resolves before it is valid")
        self.assertEqual(self.resolve([one], at=end - 1), "ppc:unit/5A")
        self.assertEqual(self.resolve([one], at=end), xw.UNRESOLVED, "a retired name still resolves at the instant it ended")
        for near in ("5 10", " 510", "510 ", "0510", "510.0"):
            self.assertEqual(self.resolve([one], native_id=near), xw.UNRESOLVED, f"the near match {near!r} resolves")
        self.assertEqual(self.resolve([one], source_system="tar_p6"), xw.UNRESOLVED)
        self.assertEqual(self.resolve([one], source_namespace="p6-wbs"), xw.UNRESOLVED)
        for not_an_instant in (True, 1.5, None, "2026-06-14T15:00:00.000000Z"):
            self.assertEqual(self.resolve([one], at=not_an_instant), xw.UNRESOLVED, repr(not_an_instant))
        for nameless in ("", "  ", None, 510):
            self.assertEqual(self.resolve([one], native_id=nameless), xw.UNRESOLVED, repr(nameless))

    def test_the_table_round_trips_through_parquet_and_delta(self):
        import pyarrow.parquet as pq

        rows = xw.compile_rows(self.SEED)
        self.assertEqual([row["assertion_id"] for row in rows], sorted(row["assertion_id"] for row in rows))
        self.assertEqual(xw.rows_digest(rows), json_file(sr.MANIFEST_PATH)["crosswalk"]["rows_sha256"])
        with tempfile.TemporaryDirectory() as work:
            parquet = Path(work) / "crosswalk.parquet"
            xw.write_parquet(rows, parquet)
            self.assertEqual(pq.read_table(parquet).to_pylist(), rows)
            table = Path(work) / "crosswalk_delta"
            self.assertEqual(xw.append_delta(rows, table), 0)
            self.assertEqual(xw.read_delta(table, self.SEED["crosswalk_release_id"]), rows)
            with self.assertRaises(ValueError):
                xw.append_delta(rows, table)
            later = [{**row, "crosswalk_release_id": "xw-later"} for row in rows]
            self.assertEqual(xw.append_delta(later, table), 1)
            self.assertEqual(xw.read_delta(table, self.SEED["crosswalk_release_id"]), rows, "a later release changed an earlier one")
            with self.assertRaises(ValueError):
                xw.append_delta(rows[:1] + later[1:], table)


class OntologyRuleTests(unittest.TestCase):
    """The bridge ontology keeps the classes apart that the gates keep apart."""

    ONTOLOGY = sr.load_ontology()

    def superclasses(self, name: str) -> set[str]:
        from rdflib.namespace import RDFS

        return {str(parent).removeprefix(sr.BRIDGE) for parent in self.ONTOLOGY.transitive_objects(B[name], RDFS.subClassOf)} - {name}

    def disjoint(self, one: str, other: str) -> bool:
        return (B[one], OWL.disjointWith, B[other]) in self.ONTOLOGY or (B[other], OWL.disjointWith, B[one]) in self.ONTOLOGY

    def test_no_file_states_owl_same_as(self):
        for path in (sr.ONTOLOGY_PATH, sr.SHAPES_PATH, sr.SCENARIO_PATH):
            graph = rdflib.Graph().parse(path, format="turtle")
            self.assertEqual(list(graph.triples((None, OWL.sameAs, None))), [], f"{path.name} states owl:sameAs")
            self.assertEqual(list(graph.triples((OWL.sameAs, None, None))), [], f"{path.name} redefines owl:sameAs")
        self.assertEqual(list(release().triples((None, OWL.sameAs, None))), [])

    def test_an_option_is_neither_an_instruction_nor_a_decision(self):
        # Every rule is checked before the test fails, so one broken rule cannot hide another.
        found = []
        for other in ("Instruction", "Decision"):
            if not self.disjoint("Option", other):
                found.append(f"Option is not disjoint with {other}")
            if other in self.superclasses("Option"):
                found.append(f"Option is a kind of {other}")
            if "Option" in self.superclasses(other):
                found.append(f"{other} is a kind of Option")
        for one, other, problem in (
            ("Instruction", "Decision", "an Instruction may be a Decision"),
            ("AssayResult", "ReleaseAuthorization", "an Assay Result may be a Release Authorization"),
            ("PotentialExposure", "QuantifiedImpact", "a Potential Exposure may be a Quantified Impact"),
        ):
            if not self.disjoint(one, other):
                found.append(problem)
        self.assertEqual(found, [], "; ".join(found))

    def test_the_value_shape_lists_every_property_the_ontology_declares(self):
        from rdflib.collection import Collection

        sh = rdflib.Namespace("http://www.w3.org/ns/shacl#")
        shapes = rdflib.Graph().parse(sr.SHAPES_PATH, format="turtle")
        shape = rdflib.URIRef(sr.VALUE_SHAPE)
        self.assertIn((shape, sh.closed, rdflib.Literal(True)), shapes, "the value shape is not closed")
        listed = {shapes.value(constraint, sh.path): constraint for constraint in shapes.objects(shape, sh.property)}
        self.assertEqual(len(listed), len(list(shapes.objects(shape, sh.property))), "a property is listed twice")
        values = set(self.ONTOLOGY.subjects(RDF.type, OWL.DatatypeProperty))
        links = set(self.ONTOLOGY.subjects(RDF.type, OWL.ObjectProperty))
        self.assertFalse(values & links)
        # The upstream terms the scenario uses: a label, the PROV-O statement of gate 2 and the two placements of gate 7.
        upstream_links = {PROV.used, DSBP.produces, DSBP.consumes}
        self.assertEqual(sorted(listed), sorted((values | links | upstream_links | {RDFS.label}) - {B.recordId}),
                         "the value shape does not list exactly the properties a record may state")
        found = []
        for name in sorted(listed):
            constraint = listed[name]
            datatype, kind = shapes.value(constraint, sh.datatype), shapes.value(constraint, sh.nodeKind)
            if name in links | upstream_links:
                if kind != sh.IRI or datatype is not None:
                    found.append(f"{name} links two records and its value is not required to be an IRI")
                continue
            if shapes.value(constraint, sh.maxCount) != rdflib.Literal(1):
                found.append(f"{name} may be stated more than once")
            declared = self.ONTOLOGY.value(name, RDFS.range)
            if datatype is None or (declared is not None and declared != datatype) or (declared is None and datatype != XSD.string):
                found.append(f"{name} has the range {declared} and the value shape gives it the datatype {datatype}")
            if name != RDFS.label and shapes.value(constraint, sh.pattern) is None:
                found.append(f"{name} may be written in more than one spelling")
        self.assertEqual(found, [])
        # The identifier is the one property the closed shape leaves to another shape, which requires exactly one.
        self.assertEqual({str(item) for item in Collection(shapes, shapes.value(shape, sh.ignoredProperties))},
                         {str(RDF.type), str(B.recordId)})

    def test_the_class_table_has_a_line_for_every_property_and_is_the_one_of_the_sound_graph(self):
        """A property without a line could be stated under a class whose rules no engine applies."""
        from rdflib.collection import Collection

        sh = rdflib.Namespace("http://www.w3.org/ns/shacl#")
        shapes = rdflib.Graph().parse(sr.SHAPES_PATH, format="turtle")
        value_shape, table = rdflib.URIRef(sr.VALUE_SHAPE), rdflib.URIRef(SHAPES + "PropertyBelongsToItsClass")
        properties = {shapes.value(constraint, sh.path) for constraint in shapes.objects(value_shape, sh.property)}
        free = {RDFS.label, B.provenanceClass}
        subjects: dict[Any, set[Any]] = {}
        for line in shapes.objects(table, sh["or"]):
            branches = list(Collection(shapes, line))
            classes = {shapes.value(branch, sh["class"]) for branch in branches} - {None}
            stated = {shapes.value(none, sh.path) for branch in branches for none in shapes.objects(branch, sh.property)
                      if shapes.value(none, sh.maxCount) == rdflib.Literal(0)}
            self.assertTrue(classes and stated, "a line of the table names no class or no property")
            for name in stated:
                self.assertNotIn(name, subjects, "a property has two lines")
                subjects[name] = classes
        never = {shapes.value(c, sh.path) for c in shapes.objects(table, sh.property) if shapes.value(c, sh.maxCount) == rdflib.Literal(0)}
        self.assertEqual(sorted(properties - free - never - set(subjects)), [], "a property has no line in the class table")
        self.assertEqual(sorted((set(subjects) | never) - properties), [], "the class table names a property no record may state")
        objects: dict[Any, set[Any]] = {}
        for constraint in shapes.objects(table, sh.property):
            either = shapes.value(constraint, sh["or"])
            nodes = [constraint] if either is None else list(Collection(shapes, either))
            if classes := {shapes.value(node, sh["class"]) for node in nodes} - {None}:
                objects[shapes.value(constraint, sh.path)] = classes
        links = {shapes.value(c, sh.path) for c in shapes.objects(value_shape, sh.property) if shapes.value(c, sh.nodeKind) == sh.IRI}
        self.assertEqual(sorted(links - never), sorted(objects), "a link has no class of the record it points at")
        # The sound graph states each property under every class of its line and under no other.
        graph = release()
        seen_subjects: dict[Any, set[Any]] = {}
        seen_objects: dict[Any, set[Any]] = {}
        for subject, name, value in graph:
            if name in subjects:
                seen_subjects.setdefault(name, set()).update(subjects[name] & set(graph.objects(subject, RDF.type)))
            if name in objects:
                seen_objects.setdefault(name, set()).update(objects[name] & set(graph.objects(value, RDF.type)))
        unused = {(str(name).split("#")[-1], str(kind).split("#")[-1]) for table_, seen in ((subjects, seen_subjects), (objects, seen_objects))
                  for name, kinds in table_.items() for kind in kinds - seen.get(name, set())}
        self.assertEqual(unused, CLASSES_THE_SCENARIO_DOES_NOT_SHOW, "a class of the table that the sound graph does not show")

    def test_a_process_step_correspondence_is_not_functional(self):
        self.assertIn((B.correspondsToStep, RDF.type, OWL.ObjectProperty), self.ONTOLOGY)
        for kind in (OWL.FunctionalProperty, OWL.InverseFunctionalProperty):
            self.assertNotIn((B.correspondsToStep, RDF.type, kind), self.ONTOLOGY, "correspondsToStep is functional")

    def test_every_class_and_property_of_the_scenario_is_declared(self):
        declared = {str(subject) for kind in (OWL.Class, OWL.ObjectProperty, OWL.DatatypeProperty)
                    for subject in self.ONTOLOGY.subjects(RDF.type, kind)}
        graph = release()
        used = {str(obj) for obj in graph.objects(None, RDF.type)} | {str(predicate) for predicate in graph.predicates()}
        self.assertEqual(sorted(name for name in used if name.startswith(sr.BRIDGE) and name not in declared), [],
                         "the release graph uses a bridge term the ontology does not declare")

    def test_the_release_graph_holds_the_class_closure_and_infers_nothing_else(self):
        from rdflib.namespace import RDFS

        graph = release()
        stated = sr.release_graph(ontology=rdflib.Graph())
        expected = {
            (record, RDF.type, parent)
            for record, cls in stated.subject_objects(RDF.type)
            for parent in self.ONTOLOGY.transitive_objects(cls, RDFS.subClassOf)
            if parent != cls
        } - set(stated)
        self.assertGreater(len(expected), 0, "no record of the scenario belongs to a class with a parent")
        inferred = set(graph) - set(stated)
        self.assertEqual(sorted(expected - inferred), [], "the class closure is missing")
        self.assertEqual(sorted(inferred - expected), [], "a statement was inferred that the profile does not give")
        # The profile gives types only. No statement of the ontology itself is mixed into the release graph.
        self.assertEqual(list(graph.triples((None, RDFS.subClassOf, None))), [])
        self.assertEqual(list(graph.triples((None, OWL.disjointWith, None))), [])

    def test_the_provenance_classes_are_the_five_of_the_contract(self):
        from rdflib.collection import Collection

        shapes = rdflib.Graph().parse(sr.SHAPES_PATH, format="turtle")
        shape = rdflib.URIRef(SHAPES + "ProvenanceClassIsOneOfFive")
        sh = rdflib.Namespace("http://www.w3.org/ns/shacl#")
        allowed = [str(item) for constraint in shapes.objects(shape, sh.property) for head in shapes.objects(constraint, sh["in"])
                   for item in Collection(shapes, head)]
        common = json_file(xw.COMMON_SCHEMA_PATH)
        self.assertEqual(sorted(allowed), sorted(common["$defs"]["provenance_class"]["enum"]))
        self.assertEqual(len(allowed), 5)


class GateTests(unittest.TestCase):
    """The eight release gates and the unit rule pass in pyshacl, Oxigraph SPARQL and Relate Cypher."""

    def test_the_release_graph_conforms_to_every_shape(self):
        self.assertEqual(sr.shacl_violations(release()), [], "pyshacl reports the release graph")

    def test_oxigraph_returns_exactly_the_hand_written_rows(self):
        found = findings(sr.sparql_gate_problems(release(), EXPECTED))
        self.assertFalse(found, f"Oxigraph does not return the hand-written rows:\n{found}")

    def test_the_recorded_relate_run_returns_exactly_the_hand_written_rows(self):
        evidence = json_file(sr.RELATE_EVIDENCE_PATH)
        self.assertEqual(evidence["relate_version"], sr.RELATE_VERSION)
        self.assertEqual(evidence["provenance_class"], "OBSERVED")
        problems = sr.relate_evidence_problems(evidence, sr.project_lpg(release()), EXPECTED)
        self.assertFalse(findings(problems), f"the recorded Relate run does not return the hand-written rows:\n{findings(problems)}")
        self.assertEqual(sorted(problems), sorted(["record", *EXPECTED]))

    def test_every_gate_asks_each_engine_and_expects_at_least_one_row(self):
        document = json_file(sr.EXPECTED_ROWS_PATH)
        self.assertEqual(list(document["gates"]), [
            "gate_1_point_in_time", "gate_2_access_is_not_reliance", "gate_3_assay_is_not_release", "gate_4_option_is_not_instruction",
            "gate_5_fail_closed_identity", "gate_6_deny_and_holdout", "gate_7_placement_and_exposure", "gate_8_branch_isolation",
            "bridge_unit_conversion"])
        names = [name for gate in document["gates"].values() for name in gate["queries"]]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(sorted(names), sorted(EXPECTED))
        self.assertEqual(sorted(path.stem for path in sr.SPARQL_DIR.glob("*.rq")), sorted(names))
        self.assertEqual(sorted(path.stem for path in sr.CYPHER_DIR.glob("*.cypher")), sorted(names))
        for gate_name, gate in document["gates"].items():
            self.assertGreater(sum(len(query["rows"]) for query in gate["queries"].values()), 0, f"{gate_name} expects no row")
        # The only query that expects no row is the one that looks for owl:sameAs.
        self.assertEqual([name for name in names if not EXPECTED[name]["rows"]], ["same_as_links"])

    def test_the_stored_answers_are_the_hand_written_rows(self):
        graph = release()
        stored = {}
        for answer in graph.subjects(RDF.type, B.AccessDecisionRecord):
            probe = graph.value(answer, B.answersProbe)
            stored[str(graph.value(probe, B.recordId))] = str(graph.value(answer, B.decision))
            self.assertEqual(str(graph.value(answer, B.provenanceClass)), "DERIVED")
        expected = {row[0]: row[1] for row in EXPECTED["access_decisions"]["rows"]}
        self.assertEqual(len(expected), 14)
        self.assertEqual(stored, expected, "the Python rules do not give the hand-written access answers")
        self.assertEqual(stored["P6-09"], "DENY", "r25_holdout data is readable without the flag")
        self.assertEqual(stored["P6-10"], "ALLOW")

    def test_the_holdout_split_opens_only_with_the_flag(self):
        self.assertTrue(sr.split_readable("development", None))
        self.assertTrue(sr.split_readable("validation", False))
        self.assertTrue(sr.split_readable(sr.HOLDOUT_SPLIT, True))
        for flag in (None, False, "true", 1, "True"):
            self.assertFalse(sr.split_readable(sr.HOLDOUT_SPLIT, flag), f"the flag {flag!r} opens the hold-out split")
        for split in (None, "", "test", "R25_HOLDOUT", "holdout"):
            self.assertFalse(sr.split_readable(split, True), f"the split {split!r} is readable")

    def test_the_python_rule_of_wm2_02_gives_the_same_release_answers(self):
        graph = release()
        roles = wf.issuer_roles(SLICE, "ISSUE_RELEASE_AUTHORIZATION")
        self.assertEqual(set(sr.release_issuer_roles(graph)), set(roles), "the scenario and the workforce slice name other issuer roles")
        self.assertEqual(len(sr.release_records(graph)), 2)
        expected = {row[0]: row[3] for row in EXPECTED["lot_states"]["rows"]}
        self.assertEqual(sr.release_answers(graph, roles), expected, "authority.lot_release_in_force and the hand-written rows disagree")
        self.assertEqual(sr.release_answers(graph), expected)
        self.assertEqual(sorted(answer for answer in expected.values()), [False, False, False, True])

    def test_the_python_rules_read_the_graph_and_fail_closed(self):
        """A record the rules cannot read gives no access, no identity and no release, and raises nothing."""
        later = instant("2026-06-14T15:00:01.000000Z")

        def changed(change: Callable[[rdflib.Graph], None]) -> rdflib.Graph:
            graph = copy_of(stated())
            change(graph)
            return graph

        probe, resolution, lot = rec("access-probe/P6-01"), rec("resolution-probe/P5-01"), "LOT-51"
        sound = stated()
        self.assertEqual((sr.access_answer(sound, probe), sr.identity_answer(sound, resolution), sr.release_answers(sound)[lot]),
                         ("ALLOW", "ppc:unit/5A", True))
        # The identity rule reads the assertions of the graph it is asked about.
        rejected = changed(set_text("crosswalk-assertion/XW-0001", "status", "REJECTED"))
        self.assertEqual(sr.identity_answer(rejected, resolution), xw.UNRESOLVED,
                         "the identity rule answers from the seed file and not from the graph")
        # Two values of one property name no value. Either instant alone would give the sound answer.
        self.assertEqual(sr.access_answer(changed(also("access-probe/P6-01", "atUtc", later)), probe), "DENY",
                         "a probe asked at two instants is answered at one of them")
        self.assertEqual(sr.identity_answer(changed(also("resolution-probe/P5-01", "atUtc", later)), resolution), xw.UNRESOLVED,
                         "a resolution probe asked at two instants is answered at one of them")
        twice = changed(also("release-authorization/RA-LOT-51-1", "recordedAtUtc", instant("2026-06-01T15:00:00.000000Z")))
        self.assertIs(sr.release_answers(twice)[lot], False, "a release recorded at two instants is read at one of them")
        # A text with a language tag is no name, and an instant without a time zone is no instant.
        tagged = changed(put("access-grant/AG-G01", "principalPersonId", rdflib.Literal("PER-114", lang="en")))
        self.assertEqual(sr.access_answer(tagged, probe), "DENY", "a name with a language tag is taken for the name")
        zoneless = rdflib.Literal("2026-06-14T15:00:00", datatype=XSD.dateTime)
        self.assertEqual(sr.access_answer(changed(put("access-probe/P6-01", "atUtc", zoneless)), probe), "DENY")
        self.assertEqual(sr.identity_answer(changed(put("resolution-probe/P5-01", "atUtc", zoneless)), resolution), xw.UNRESOLVED)
        # An end or a revocation that cannot be read is not the same as none.
        for name in ("validUntilUtc", "revocationRecordedAtUtc"):
            self.assertEqual(sr.access_answer(changed(put("access-grant/AG-G01", name, zoneless)), probe), "DENY",
                             f"a grant whose {name} cannot be read allows")
            self.assertIs(sr.release_answers(changed(put("release-authorization/RA-LOT-51-1", name, zoneless)))[lot], False,
                          f"a release whose {name} cannot be read clears the lot")
        for name in ("validFromUtc", "validUntilUtc"):
            self.assertEqual(sr.identity_answer(changed(put("crosswalk-assertion/XW-0001", name, zoneless)), resolution), xw.UNRESOLVED,
                             f"an assertion whose {name} cannot be read resolves")
        # A missing value closes too.
        for name in ("atUtc", "principalPersonId", "action", "channel", "ofDataset"):
            self.assertEqual(sr.access_answer(changed(drop("access-probe/P6-01", name)), probe), "DENY", f"a probe without {name} is allowed")
        for name in ("recordedAtUtc", "validFromUtc", "effect", "principalPersonId", "ofDataset"):
            self.assertEqual(sr.access_answer(changed(drop("access-grant/AG-G01", name)), probe), "DENY", f"a grant without {name} allows")
        for name in ("atUtc", "sourceSystem", "sourceNamespace", "nativeId"):
            self.assertEqual(sr.identity_answer(changed(drop("resolution-probe/P5-01", name)), resolution), xw.UNRESOLVED,
                             f"a resolution probe without {name} resolves")
        for name in ("recordedAtUtc", "validFromUtc", "issuedBy", "requestedBy", "issuerRole", "disposition", "forLot"):
            self.assertIs(sr.release_answers(changed(drop("release-authorization/RA-LOT-51-1", name)))[lot], False,
                          f"a release without {name} clears the lot")
        # A probe without an identifier gets no answer record, and the build goes on to the shapes.
        nameless = sr.release_graph(stated=changed(drop("access-probe/P6-01", "recordId")))
        self.assertEqual(list(nameless.subjects(B.answersProbe, probe)), [])

    def test_a_decimal_that_is_no_finite_number_is_no_value(self):
        one = [("A", Decimal("1.5"))]
        self.assertEqual(sr.row_differences(one, one), [])
        for bad in ("Infinity", "-Infinity", "NaN"):
            for digits in (sr.CYPHER_DECIMAL_DIGITS, None):
                self.assertNotEqual(sr.row_differences([("A", Decimal(bad))], one, decimal_digits=digits), [], f"{bad} is taken for 1.5")
                self.assertNotEqual(sr.row_differences(one, [("A", Decimal(bad))], decimal_digits=digits), [], f"1.5 is taken for {bad}")
                self.assertNotEqual(sr.row_differences([("A", Decimal(bad))], [("A", Decimal(bad))], decimal_digits=digits), [],
                                    f"{bad} is taken as equal to itself")
        # Relate prints an infinite product as the text Inf, and Python would read that text as a decimal.
        for printed in ("Inf", "-Inf", "Infinity", "NaN", float("inf"), float("nan"), "twelve", True, ["1.5"]):
            with self.assertRaises(ValueError, msg=f"the cell {printed!r} of Relate is read as a number"):
                sr.typed_relate_rows([[printed]], {"datatypes": ["decimal"]})
        self.assertEqual(sr.typed_relate_rows([["1.50"], [2], [0.25]], {"datatypes": ["decimal"]}),
                         [(Decimal("1.50"),), (Decimal(2),), (Decimal("0.25"),)])
        self.assertEqual(sr.expected_rows({"columns": ["factor"], "datatypes": ["decimal"], "rows": [["1.50"]]}), [(Decimal("1.50"),)])
        for written in ("Infinity", "NaN", 1.5, True):
            with self.assertRaises(ValueError, msg=f"the expected cell {written!r} is read as a number"):
                sr.expected_rows({"columns": ["factor"], "datatypes": ["decimal"], "rows": [[written]]})
        # A recorded Relate cell that is no number is a finding of its query, and it stops the release.
        evidence = json_file(sr.RELATE_EVIDENCE_PATH)
        query = EXPECTED["unit_conversions"]
        column = max(index for index, datatype in enumerate(query["datatypes"]) if datatype == "decimal")
        infinite = {**evidence, "rows": {**evidence["rows"], "unit_conversions": [
            [("Inf" if index == column else cell) for index, cell in enumerate(row)] for row in evidence["rows"]["unit_conversions"]]}}
        found = sr.relate_evidence_problems(infinite, sr.project_lpg(release()), EXPECTED)["unit_conversions"]
        self.assertEqual(len(found), 1, "a recorded cell that is no number is no finding")
        self.assertIn("which is no finite number", found[0])
        failures = sr.build_release(infinite)["failures"]
        self.assertTrue(any(line.startswith("Relate Cypher (recorded) unit_conversions: ") for line in failures), failures)

    def test_rows_are_compared_exactly(self):
        query = {"columns": ["lot", "count", "ok"], "datatypes": ["string", "integer", "boolean"], "rows": [["A", 1, True], ["B", 0, False]]}
        good = [("A", 1, True), ("B", 0, False)]
        self.assertEqual(sr.row_problems(good, query), [])
        self.assertEqual(sr.row_problems(list(reversed(good)), query), [], "the order of the rows counts")
        for rows, why in (
            (good[:1], "a missing row"), (good + [("C", 2, True)], "an extra row"), (good + good[:1], "a row returned twice"),
            ([("A", "1", True), ("B", 0, False)], "a text in the place of a number"),
            ([("A", True, True), ("B", 0, False)], "a boolean in the place of a number"),
            ([("A", 1, 1), ("B", 0, False)], "a number in the place of a boolean"),
            ([("A", 1), ("B", 0)], "a missing column"), ([("A", 1, None), ("B", 0, False)], "a missing value"),
        ):
            self.assertNotEqual(sr.row_problems(rows, query), [], f"{why} passes")

    def test_every_shape_is_shown_to_fire(self):
        shapes = rdflib.Graph().parse(sr.SHAPES_PATH, format="turtle")
        declared = {str(shape).removeprefix(SHAPES)
                    for shape in shapes.subjects(RDF.type, rdflib.URIRef("http://www.w3.org/ns/shacl#NodeShape"))}
        fired = set().union(*(broken.shapes for broken in BROKEN))
        self.assertEqual(sorted(declared - fired), [], "a shape has no fixture that makes it fire")
        self.assertEqual(sorted(fired - declared), [], "a fixture names a shape that does not exist")
        self.assertEqual(len(BROKEN_BY_NAME), len(BROKEN))
        self.assertEqual(len({slug(broken.name) for broken in BROKEN}), len(BROKEN))


def stored_answer_changes() -> list[tuple[Any, tuple[tuple[Any, Any], ...]]]:
    """Return each stored answer with each change made to it: the properties that get another value, or none.

    An answer gets another class, no class, another answer, no answer, another probe, no probe, and another class
    together with another answer.
    """
    graph, found = release(), []
    for answer_class, answer_property in (("IdentityResolution", B.resolvedRef), ("AccessDecisionRecord", B.decision)):
        nodes = sorted(graph.subjects(RDF.type, B[answer_class]))
        for at, node in enumerate(nodes):
            answer = str(graph.value(node, answer_property))
            swapped = {"ALLOW": "DENY", "DENY": "ALLOW", xw.UNRESOLVED: "ppc:unit/5B"}.get(answer, xw.UNRESOLVED)
            other = (answer_property, rdflib.Literal(swapped))
            retyped = (RDF.type, SKOS.Concept)
            next_probe = graph.value(nodes[(at + 1) % len(nodes)], B.answersProbe)
            for changes in ((retyped,), ((RDF.type, None),), (other,), ((answer_property, None),),
                            ((B.answersProbe, next_probe),), ((B.answersProbe, None),), (retyped, other)):
                found.append((node, changes))
    return found


def shapes_of_stored_answer_change(index: int) -> list[str]:
    node, changes = stored_answer_changes()[index]
    graph = copy_of(release())
    for predicate, value in changes:
        graph.remove((node, predicate, None))
        if value is not None:
            graph.add((node, predicate, value))
    with parsed_queries_kept():
        return sorted(violated_shapes(graph))


class StoredAnswerTests(unittest.TestCase):
    """The sweep changes what was stated. This test changes the answers that were computed from it."""

    def test_a_stored_answer_that_was_changed_is_refused(self):
        changes = stored_answer_changes()
        self.assertEqual(len({node for node, _ in changes}), 34, "20 Identity Resolutions and 14 Access Decision Records")
        self.assertEqual(len(changes), 7 * 34)
        with ProcessPoolExecutor(max_workers=min(len(changes), os.cpu_count() or 1)) as pool:
            verdicts = list(pool.map(shapes_of_stored_answer_change, range(len(changes)), chunksize=4))
        accepted = [f"{node} with {changed}" for (node, changed), shapes in zip(changes, verdicts) if not shapes]
        self.assertEqual(accepted, [], "pyshacl accepts a release graph whose stored answer was changed")


def class_sets() -> list[tuple[Any, ...]]:
    """Return each set of classes a record of the sound graph has."""
    graph = release()
    return sorted({tuple(sorted(graph.objects(record, RDF.type))) for record in graph.subjects(B.recordId, None)})


def record_patterns() -> list[tuple[tuple[Any, ...], Any]]:
    """Return one record for each pattern: its classes, the properties it states and the properties that point to it.

    What a shape says about a record that takes another class depends on the values too, but
    whether a rule of the class table reads the record at all depends on its pattern alone.
    """
    graph = release()
    found: dict[tuple[Any, ...], tuple[tuple[Any, ...], Any]] = {}
    for record in sorted(set(graph.subjects(B.recordId, None))):
        classes = tuple(sorted(graph.objects(record, RDF.type)))
        pattern = (classes, frozenset(graph.predicates(record, None)), frozenset(graph.predicates(None, record)))
        found.setdefault(pattern, (classes, record))
    return sorted(found.values())


def short(classes: Sequence[Any]) -> str:
    return "+".join(str(name).split("#")[-1] for name in classes)


def shapes_of_retyped_record(pair: tuple[int, int]) -> tuple[str, str, list[str]]:
    """The record of one pattern gets another set of classes and is not changed otherwise."""
    record, other = record_patterns()[pair[0]][1], class_sets()[pair[1]]
    graph = copy_of(release())
    graph.remove((record, RDF.type, None))
    for name in other:
        graph.add((record, RDF.type, name))
    with parsed_queries_kept():
        return str(record).removeprefix(sr.RECORDS), short(other), sorted(violated_shapes(graph))


def retyped_pairs() -> list[tuple[int, int]]:
    """Every pattern of a record of the sound graph against every set of classes the record does not have."""
    return [(own, other) for own, (classes, _) in enumerate(record_patterns()) for other, given in enumerate(class_sets()) if given != classes]


def retyped_verdicts(pairs: Sequence[tuple[int, int]]) -> list[tuple[str, str, list[str]]]:
    with ProcessPoolExecutor(max_workers=min(len(pairs), os.cpu_count() or 1)) as pool:
        return list(pool.map(shapes_of_retyped_record, pairs, chunksize=4))


# These records state nothing that belongs to their class alone and no record points to them, so the shapes accept them
# under the other class. The list of records in expected_rows.json refuses them, as it refuses every other class.
RETYPED_AND_ACCEPTED = [["exposure/EXP-0001", "Concept"], ["exposure/EXP-0001", "Option"], ["ledger-entry/LE-0003", "PeriodClose"]]


class RetypedRecordTests(unittest.TestCase):
    """The rules of a gate read the records of one class, so a record must not leave them by taking another class."""

    def test_a_record_cannot_leave_the_rules_of_its_class_by_taking_another_class(self):
        """The three classes that some record can take in the shapes. The record of the whole sweep holds every class."""
        names = [short(classes) for classes in class_sets()]
        self.assertEqual((len(record_patterns()), len(names), len(retyped_pairs())), (37, 26, 37 * 25))
        verdicts = retyped_verdicts([(own, other) for own, other in retyped_pairs() if names[other] in ("Concept", "Option", "PeriodClose")])
        self.assertEqual(len(verdicts), 107)
        self.assertEqual(sorted([own, other] for own, other, shapes in verdicts if not shapes), RETYPED_AND_ACCEPTED,
                         "a record that took another class")

    def test_the_release_has_exactly_the_listed_records_with_the_listed_classes(self):
        self.assertEqual(sr.record_problems(release()), [])
        listed = sr.load_expected_records()
        self.assertEqual(len(listed), 150)
        for node in map(rdflib.URIRef, listed):
            graph = copy_of(release())
            graph.remove((node, RDF.type, None))
            self.assertEqual(sr.record_problems(graph), [f"record has other classes: {node} is of no class"])
            graph.add((node, RDF.type, B.Branch if B.Branch not in set(release().objects(node, RDF.type)) else B.Lot))
            self.assertEqual(len(sr.record_problems(graph)), 1, node)
            graph.remove((node, None, None))
            self.assertEqual(sr.record_problems(graph), [f"record is missing: {node}"])
        graph = copy_of(release())
        graph.add((rdflib.URIRef(sr.RECORDS + "lot/LOT-99"), RDF.type, B.Lot))
        self.assertEqual(sr.record_problems(graph), [f"record is not listed: {sr.RECORDS}lot/LOT-99"])

    def test_a_record_the_shapes_accept_under_another_class_stops_the_release(self):
        for path, other in RETYPED_AND_ACCEPTED:
            graph = copy_of(release())
            retyped(path, other)(graph)
            self.assertEqual(violated_shapes(graph), set(), path)
            found = sr.gate_results(graph, sr.project_lpg(graph), json_file(sr.RELATE_EVIDENCE_PATH))
            lines = [line for line in sr.gate_failures(found) if line.startswith("records: ")]
            self.assertEqual(len(lines), 1, f"no line about the records on: {path} as {other}")
            self.assertIn(path, lines[0])

    def test_a_record_is_listed_once(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "rows.json"
            path.write_text(json.dumps({"records": {str(B.Lot): ["lot/A"], str(B.Unit): ["lot/A"]}}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "listed twice"):
                sr.load_expected_records(path)


class BrokenGateTests(unittest.TestCase):
    """One test for each broken gate and engine. The methods are added below the class."""

    def shapes_report(self, name: str) -> None:
        broken = BROKEN_BY_NAME[name]
        try:
            reported = violated_shapes(broken_graph(name))
        except ArithmeticError as exc:  # pyshacl raises one when it compares a value that is no number
            self.fail(f"pyshacl raises {type(exc).__name__} on: {name}")
        self.assertEqual(sorted(reported), sorted(broken.shapes), f"pyshacl on: {name}")

    def rows_show(self, name: str, problems: dict[str, list[str]], engine: str, wanted: dict[str, str]) -> None:
        changed = changed_queries(problems)
        self.assertEqual(sorted(changed), sorted(wanted), f"{engine}, the queries whose rows changed on: {name}")
        for query, text in wanted.items():
            self.assertTrue(any(text in problem for problem in changed[query]), f"{engine} {query} on: {name}: {changed[query]}")

    def sparql_shows(self, name: str) -> None:
        self.rows_show(name, sr.sparql_gate_problems(broken_graph(name), EXPECTED), "Oxigraph", BROKEN_BY_NAME[name].rows)

    def recorded_cypher_shows(self, name: str) -> None:
        problems = sr.relate_evidence_problems(recorded_broken_run(name), sr.project_lpg(broken_graph(name)), EXPECTED)
        self.assertEqual(problems.pop("record"), [], f"the recorded Relate run of the broken gate is stale: {name}")
        self.rows_show(name, problems, "Relate (recorded)", BROKEN_BY_NAME[name].rows_of_relate())

    def engines_agree(self, name: str) -> None:
        """Oxigraph and the recorded Relate run return the same rows, except for the queries ``ENGINES_DIFFER`` lists."""
        graph = broken_graph(name)
        recorded = recorded_broken_run(name)
        self.assertEqual(recorded["cypher_seed_sha256"], sr.relate_evidence_key(sr.project_lpg(graph), EXPECTED)["cypher_seed_sha256"],
                         f"the recorded Relate run of the broken gate is stale: {name}")
        differing = sorted(query for query in EXPECTED if engine_row_differences(graph, recorded["rows"], query))
        listed = sorted(query for fixture, query in ENGINES_DIFFER if fixture == name)
        self.assertEqual(differing, listed, f"the queries on which Oxigraph and Relate differ on: {name}")

    def test_every_difference_between_the_engines_has_a_reason_and_a_refused_graph(self):
        for (name, query), reason in ENGINES_DIFFER.items():
            self.assertIn(name, {broken.name for broken in PROJECTED}, "the table names a broken gate that Relate never ran")
            self.assertIn(query, EXPECTED)
            self.assertTrue(reason.strip(), f"no reason for {query} on: {name}")
            self.assertTrue(BROKEN_BY_NAME[name].shapes, f"pyshacl accepts a graph the engines differ on: {name}")
        # What a fixture says Relate shows instead of Oxigraph is a difference, and it is in the table.
        for broken in PROJECTED:
            if broken.relate_rows is not None:
                self.assertTrue(any(fixture == broken.name for fixture, _ in ENGINES_DIFFER), broken.name)
        # The sound graph gets the same rows from both engines for all twelve queries.
        sound = json_file(sr.RELATE_EVIDENCE_PATH)["rows"]
        self.assertEqual([query for query in EXPECTED if engine_row_differences(release(), sound, query)], [])

    def test_the_record_of_the_broken_gates_holds_each_projected_gate_once(self):
        record = json_file(BROKEN_RELATE_PATH)
        sound = json_file(sr.RELATE_EVIDENCE_PATH)
        self.assertEqual(sorted(record["fixtures"]), sorted(broken.name for broken in PROJECTED))
        self.assertEqual(len(PROJECTED), len(BROKEN) - len(NOT_PROJECTED))
        self.assertLessEqual(NOT_PROJECTED, set(BROKEN_BY_NAME))
        self.assertEqual((record["relate_version"], record["provenance_class"]), (sr.RELATE_VERSION, "OBSERVED"))
        self.assertEqual(record["sound_cypher_seed_sha256"], sound["cypher_seed_sha256"],
                         "the broken gates were recorded against another sound graph than the recorded one")
        self.assertEqual(record["query_sha256"], sound["query_sha256"])
        for broken in PROJECTED:
            entry = record["fixtures"][broken.name]
            self.assertEqual(sorted(entry["changed_rows"]), sorted(broken.rows_of_relate()), broken.name)
            if broken.name == SEED_OF_THE_SOUND_GRAPH:
                self.assertEqual(entry["cypher_seed_sha256"], sound["cypher_seed_sha256"], broken.name)
            else:
                self.assertNotEqual(entry["cypher_seed_sha256"], sound["cypher_seed_sha256"], broken.name)
        # The one break Relate is given no sign of: the catalog alone says that the cutoff is a text.
        graph = broken_graph(SEED_OF_THE_SOUND_GRAPH)
        self.assertEqual(sr.project_lpg(graph)["catalog"]["properties"]["cutoffUtc"]["datatype"], str(XSD.string))
        self.assertEqual(sr.project_lpg(release())["catalog"]["properties"]["cutoffUtc"]["datatype"], str(XSD.dateTime))
        self.assertTrue(BROKEN_BY_NAME[SEED_OF_THE_SOUND_GRAPH].shapes)

    def test_a_stale_record_of_a_broken_gate_shows_nothing(self):
        name = "the requester issues the Release Authorization"
        lpg = sr.project_lpg(broken_graph(name))
        record = json_file(BROKEN_RELATE_PATH)
        self.assertEqual(sr.relate_evidence_problems(recorded_broken_run(name, record), lpg, EXPECTED)["record"], [])
        # The record of one broken gate says nothing about another graph, the sound one included.
        self.assertNotEqual(sr.relate_evidence_problems(recorded_broken_run(name, record), sr.project_lpg(release()), EXPECTED)["record"], [])
        other = "an Option is typed as an Instruction"
        self.assertNotEqual(sr.relate_evidence_problems(recorded_broken_run(other, record), lpg, EXPECTED)["record"], [])
        changed_query = {**record, "query_sha256": {**record["query_sha256"], "lot_states": "0" * 64}}
        self.assertEqual(sr.relate_evidence_problems(recorded_broken_run(name, changed_query), lpg, EXPECTED)["lot_states"],
                         ["the record was made from another text of this query"])
        older = {**record, "relate_version": "1.3.9"}
        self.assertNotEqual(sr.relate_evidence_problems(recorded_broken_run(name, older), lpg, EXPECTED)["record"], [])


def _add_broken_gate_tests() -> None:
    for broken in BROKEN:
        name = broken.name
        setattr(BrokenGateTests, f"test_pyshacl__{slug(name)}", lambda self, name=name: self.shapes_report(name))
        setattr(BrokenGateTests, f"test_oxigraph__{slug(name)}", lambda self, name=name: self.sparql_shows(name))
        if name not in NOT_PROJECTED:
            setattr(BrokenGateTests, f"test_relate_recorded__{slug(name)}", lambda self, name=name: self.recorded_cypher_shows(name))
            setattr(BrokenGateTests, f"test_engines_agree__{slug(name)}", lambda self, name=name: self.engines_agree(name))


_add_broken_gate_tests()


class LossReportTests(unittest.TestCase):
    """The property graph that Relate loads carries every statement of the release graph, and the report says how."""

    def test_the_property_graph_rebuilds_the_release_graph_exactly(self):
        graph = release()
        lpg = sr.project_lpg(graph)
        self.assertEqual(lpg["not_projected"], [])
        self.assertEqual(sr.rebuild_triples(lpg), sr.canonical_triples(graph), "the property graph does not rebuild the release graph")
        self.assertEqual(sr.lpg_digest(lpg), sr.lpg_digest(sr.project_lpg(sr.release_graph())), "the projection is not deterministic")

    def test_the_committed_loss_report_is_the_one_the_build_gives(self):
        graph = release()
        report = sr.loss_report(graph, sr.load_ontology(), sr.project_lpg(graph))
        self.assertEqual(json_file(sr.LOSS_REPORT_PATH), json.loads(sr.json_text(report)), "the committed loss report is stale")
        self.assertEqual((report["round_trip"]["triples_missing_after_rebuild"], report["round_trip"]["triples_added_by_rebuild"]), (0, 0))

    def test_a_statement_that_is_not_projected_is_listed_and_stops_the_release(self):
        graph = broken_graph(SAME_AS_OF_NO_RECORD)
        lpg = sr.project_lpg(graph)
        self.assertEqual([(row["predicate"], row["reason"]) for row in lpg["not_projected"]],
                         [(str(OWL.sameAs), "the subject has no class and so is no node")])
        report = sr.loss_report(graph, sr.load_ontology(), lpg)
        self.assertEqual(report["round_trip"]["triples_missing_after_rebuild"], 1, "a dropped statement is not counted as lost")
        for name, reason in (("a record has a class of another namespace", "the class is of a namespace the projection does not name"),
                             ("a decision considered a blank node", "a blank node is no record and no value")):
            other = broken_graph(name)
            dropped = sr.project_lpg(other)
            self.assertEqual([row["reason"] for row in dropped["not_projected"]], [reason], name)
            self.assertEqual(sr.loss_report(other, sr.load_ontology(), dropped)["round_trip"]["triples_missing_after_rebuild"], 1, name)
        # Between two records the same statement is carried, and the Cypher gate query finds it.
        carried = sr.project_lpg(broken_graph("owl:sameAs links two records"))
        self.assertEqual(carried["not_projected"], [])
        self.assertIn("owl_sameAs", {relationship["type"] for relationship in carried["relationships"]})

    def test_two_terms_with_one_name_in_the_property_graph_are_not_merged(self):
        # skos_Concept of the bridge would get the label that skos:Concept has, and prov_used the type that prov:used has.
        graph = copy_of(release())
        self.assertIn("skos_Concept", sr.project_lpg(graph)["catalog"]["labels"])
        self.assertIn("prov_used", sr.project_lpg(graph)["catalog"]["relationship_types"])
        graph.add((rec("lot/LOT-52"), RDF.type, B["skos_Concept"]))
        graph.add((rec("lot/LOT-52"), B["prov_used"], rec("lot/LOT-51")))
        lpg = sr.project_lpg(graph)
        # The name stays with the term that is met first, and every statement of the other term is left out and listed.
        self.assertEqual({(row["predicate"], row["reason"]) for row in lpg["not_projected"]}, {
            (str(RDF.type), "the label already stands for another class"),
            (str(B["prov_used"]), "the relationship type already stands for another predicate"),
        }, "two terms share one name in the property graph")
        report = sr.loss_report(graph, sr.load_ontology(), lpg)
        self.assertEqual((report["round_trip"]["triples_missing_after_rebuild"], report["round_trip"]["triples_added_by_rebuild"]),
                         (len(lpg["not_projected"]), 0), "the rebuilt graph says of a record what the release graph does not say")
        self.assertLessEqual({"RecordHasOneIdentifier", "OneValueOneDatatypeOneSpelling"}, violated_shapes(graph), "pyshacl accepts the graph")


class ReleaseManifestTests(unittest.TestCase):
    """The committed semantic release is the one the build gives, and a stale Relate record answers nothing."""

    @classmethod
    def setUpClass(cls):
        cls.built = sr.build_release()
        cls.lpg = cls.built["property_graph"]
        cls.evidence = json_file(sr.RELATE_EVIDENCE_PATH)

    def test_every_gate_passed_and_the_committed_manifest_is_the_one_the_build_gives(self):
        self.assertEqual(self.built["failures"], [])
        self.assertEqual(sr.engine_version_problems(), [])
        manifest = json_file(sr.MANIFEST_PATH)
        self.assertEqual(manifest, json.loads(sr.json_text(self.built["manifest"])), "the committed manifest is stale")
        self.assertEqual(sr.MANIFEST_PATH.read_text(encoding="utf-8"), sr.json_text(self.built["manifest"]))
        self.assertEqual(manifest["outputs"]["release_graph"]["sha256"], sr.graph_digest(release()))
        self.assertEqual(manifest["property_id"], "WM2-ONT-01")
        self.assertEqual(len(manifest["gates"]), 9)
        self.assertEqual(sum(gate["expected_rows"] for gate in manifest["gates"]), sum(len(query["rows"]) for query in EXPECTED.values()))

    def test_the_manifest_is_a_closed_record_that_can_only_say_pass(self):
        manifest = json_file(sr.MANIFEST_PATH)
        self.assertEqual(sr.manifest_problems(manifest), [])
        self.assertNotEqual(sr.manifest_problems({**manifest, "extra": 1}), [], "an unknown key is accepted")
        for engine in ("pyshacl", "oxigraph_sparql", "relate_cypher"):
            for outcome in ("FAIL", "SKIPPED", "NOT_EVALUATED", ""):
                failed = {**manifest, "gates": [{**manifest["gates"][0], engine: outcome}] + manifest["gates"][1:]}
                self.assertNotEqual(sr.manifest_problems(failed), [], f"a manifest may say {outcome!r} for {engine}")
        self.assertNotEqual(sr.manifest_problems({**manifest, "blanket_owl_imports": True}), [])
        self.assertNotEqual(sr.manifest_problems({**manifest, "gates": manifest["gates"][:8]}), [], "a manifest may leave a gate out")

    def test_the_manifest_pins_every_input_by_its_digest(self):
        inputs = json_file(sr.MANIFEST_PATH)["inputs"]
        for name in ("ontology", "shapes", "scenario", "expected_rows", "crosswalk_seed"):
            self.assertEqual(sha256(ROOT / inputs[name]["path"]), inputs[name]["sha256"], name)
        self.assertEqual(inputs["sparql_queries"], {name: sha256(sr.SPARQL_DIR / f"{name}.rq") for name in sorted(EXPECTED)})
        self.assertEqual(inputs["cypher_queries"], {name: sha256(sr.CYPHER_DIR / f"{name}.cypher") for name in sorted(EXPECTED)})
        upstream = json_file(sr.MANIFEST_PATH)["upstream"]
        self.assertEqual(upstream["adapter_sha256"], sha256(sr.ADAPTER_PATH))
        self.assertEqual((upstream["commit"], upstream["package_index_sha256"]), (UPSTREAM["commit"], UPSTREAM["package_index"]["sha256"]))

    def test_a_stale_relate_record_answers_nothing(self):
        self.assertEqual(changed_queries(sr.relate_evidence_problems(self.evidence, self.lpg, EXPECTED)), {})
        other_seed = sr.relate_evidence_problems({**self.evidence, "cypher_seed_sha256": "0" * 64}, self.lpg, EXPECTED)
        self.assertEqual(other_seed["record"], ["the record was made from other seed statements than the present projection gives"])
        other_version = sr.relate_evidence_problems({**self.evidence, "relate_version": "1.3.9"}, self.lpg, EXPECTED)
        self.assertEqual(other_version["record"], [f"recorded with Relate 1.3.9 and the release pins {sr.RELATE_VERSION}"])
        other_query = {**self.evidence, "query_sha256": {**self.evidence["query_sha256"], "lot_states": "0" * 64}}
        self.assertEqual(changed_queries(sr.relate_evidence_problems(other_query, self.lpg, EXPECTED)),
                         {"lot_states": ["the record was made from another text of this query"]})
        fewer = {**self.evidence, "rows": {name: rows for name, rows in self.evidence["rows"].items() if name != "lot_states"}}
        self.assertIn("the record does not hold exactly the queries of the expected rows",
                      sr.relate_evidence_problems(fewer, self.lpg, EXPECTED)["record"])
        edited = {**self.evidence, "rows": {**self.evidence["rows"], "access_decisions": [
            [probe, "ALLOW" if probe == "P6-09" else decision] for probe, decision in self.evidence["rows"]["access_decisions"]]}}
        self.assertEqual(changed_queries(sr.relate_evidence_problems(edited, self.lpg, EXPECTED)), {"access_decisions": [
            "expected row is missing: (P6-09 [string], DENY [string])", "unexpected row: (P6-09 [string], ALLOW [string])"]})
        # A record of the sound graph says nothing about a graph that changed.
        changed_lpg = sr.project_lpg(broken_graph("QUALITY_HOLD is cleared on a lot with a passing assay and no Release Authorization"))
        self.assertNotEqual(sr.relate_evidence_problems(self.evidence, changed_lpg, EXPECTED)["record"], [],
                            "the recorded run of the sound graph is taken for a changed graph")

    def test_an_import_statement_stops_the_release(self):
        files = {"ontology": sr.load_ontology(), "shapes": rdflib.Graph().parse(sr.SHAPES_PATH, format="turtle"),
                 "scenario": sr.load_scenario(), "release graph": release()}
        self.assertEqual(sr.import_statements(files), [])
        bridge, upstream = rdflib.URIRef("https://ppc.local/ontology/bridge"), rdflib.URIRef(UPSTREAM["namespace"])
        for name in files:
            one = rdflib.Graph()
            one.add((bridge, OWL.imports, upstream))
            self.assertEqual(sr.import_statements({name: one}), [f"{name}: {bridge} imports {upstream}"])
        ontology = sr.load_ontology()
        ontology.add((bridge, OWL.imports, upstream))
        built = sr.build_release(ontology=ontology)
        self.assertIn(f"owl:imports: ontology: {bridge} imports {upstream}", built["failures"],
                      "an import in the ontology does not stop the release")
        self.assertIs(built["manifest"]["blanket_owl_imports"], True, "the manifest of a release with an import says it has none")
        self.assertTrue(any(line.startswith("manifest: ") for line in built["failures"]), "the schema takes a manifest with an import")
        self.assertIs(self.built["manifest"]["blanket_owl_imports"], False)

    def test_a_drifted_adapter_record_stops_the_release(self):
        def drifted(change: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
            adapter = copy.deepcopy(ADAPTER)
            change(adapter)
            return adapter

        def set_in(*keys: Any, value: Any) -> Callable[[dict[str, Any]], None]:
            def change(adapter: dict[str, Any]) -> None:
                target = adapter
                for key in keys[:-1]:
                    target = target[key]
                target[keys[-1]] = value
            return change

        first = UPSTREAM["modules"][0]["module"]
        cases = (
            (set_in("approved_upstream_release", "modules", 0, "sha256", value="0" * 64),
             f"the pin of the module {first} is not the one the package index lists"),
            (set_in("approved_upstream_release", "modules", 0, "shapes_sha256", value="0" * 64),
             f"the pin of the module {first} is not the one the package index lists"),
            (set_in("approved_upstream_release", "package_index", "sha256", value="0" * 64), "the package index mirror is not the pinned file"),
            (set_in("approved_upstream_release", "commit", value="0" * 40), "the package index mirror names another commit than the adapter pins"),
            (set_in("v1_adapter", "sha256", value="0" * 64), "the v1 adapter record changed"),
            (set_in("approved_upstream_release", "package_index", "mirror_path", value="semantic/adapters/contracts/epm/none.json"),
             "the package index mirror is missing"),
        )
        for change, problem in cases:
            self.assertEqual(sr.adapter_problems(drifted(change)), [problem])
        for change in (set_in("maturity_status", value="PROVISIONAL_COMMIT_PIN"), set_in("extra", value=1),
                       set_in("import_policy", "blanket_owl_imports", value=True),
                       lambda adapter: adapter["approved_upstream_release"]["modules"].pop()):
            found = sr.adapter_problems(drifted(change))
            self.assertEqual(len(found), 1)
            self.assertTrue(found[0].startswith("the adapter record breaks its schema: "), found)
        built = sr.build_release(adapter=drifted(cases[0][0]))
        self.assertIn(f"adapter: {cases[0][1]}", built["failures"], "a drifted module pin does not stop the release")
        self.assertIsNone(built["manifest"], "an unsound adapter record gives a manifest")
        # A record that lacks what the manifest copies is a finding too, and nothing is raised.
        incomplete = [drifted(lambda adapter: adapter.pop("approved_upstream_release")), drifted(set_in("approved_upstream_release", value=None)), {}]
        incomplete += [drifted(lambda adapter, key=key: adapter["approved_upstream_release"].pop(key))
                       for key in ("package_index", "modules", "release_tag", "commit", "namespace")]
        for adapter in incomplete:
            try:
                built = sr.build_release(adapter=adapter)
            except (KeyError, TypeError) as exc:
                self.fail(f"an incomplete adapter record raises {type(exc).__name__}: {exc}")
            self.assertTrue(any(line.startswith("adapter: the adapter record breaks its schema: ") for line in built["failures"]), built["failures"])
        self.assertEqual(self.built["failures"], [])

    def test_a_finding_of_any_engine_stops_the_release(self):
        clean = {"shacl": [], "records": [], "sparql": {name: [] for name in EXPECTED}, "cypher_recorded": {"record": [], **{name: [] for name in EXPECTED}}}
        self.assertEqual(sr.gate_failures(clean), [])
        self.assertEqual(sr.gate_failures({**clean, "shacl": [["shape", "node", "message"]]}), ["pyshacl: shape at node: message"])
        self.assertEqual(sr.gate_failures({**clean, "records": ["record is missing: x"]}), ["records: record is missing: x"])
        self.assertEqual(sr.gate_failures({**clean, "sparql": {**clean["sparql"], "lot_states": ["unexpected row"]}}),
                         ["Oxigraph SPARQL lot_states: unexpected row"])
        self.assertEqual(sr.gate_failures({**clean, "cypher_recorded": {**clean["cypher_recorded"], "record": ["stale"]}}),
                         ["Relate Cypher (recorded) record: stale"])
        graph = broken_graph("owl:sameAs links two records")
        failures = sr.gate_failures(sr.gate_results(graph, sr.project_lpg(graph), self.evidence))
        self.assertTrue(any("Gate5NoSameAs" in line for line in failures), failures)
        self.assertTrue(any(line.startswith("Oxigraph SPARQL same_as_links") for line in failures), failures)
        self.assertTrue(any(line.startswith("Relate Cypher (recorded) record") for line in failures), failures)
        # A graph that cannot be projected or compared stops the release with findings, and nothing is raised.
        for name in ("a conversion factor is no number", "a decision considered a blank node", "the instant of a probe has no time zone"):
            graph = broken_graph(name)
            failures = sr.gate_failures(sr.gate_results(graph, sr.project_lpg(graph), self.evidence))
            self.assertTrue(any(line.startswith("pyshacl: ") for line in failures), name)


class SweepTests(unittest.TestCase):
    """One statement of the stated graph is changed at a time. A graph the shapes accept gets one answer from every engine."""

    maxDiff = None

    def test_the_sweep_changes_every_statement_in_every_way(self):
        changes = all_changes()
        graph = stated()
        self.assertEqual(len(graph), STATED_STATEMENTS)
        self.assertEqual({(change.subject, change.predicate, change.old) for change in changes if change.kind == "the statement is taken away"},
                         set(graph), "a statement is never taken away")
        self.assertEqual(len({change.label() for change in changes}), len(changes), "a change is made twice")
        self.assertEqual(dict(sorted(Counter(change.kind for change in changes).items())), CHANGES_BY_KIND)
        self.assertEqual(changes, tuple(one_statement_changes(sr.stated_graph())), "the changes are not the same on every run")
        for change in changes:
            self.assertNotEqual(change.old, change.new, change.label())
        sample = sampled_changes()
        self.assertEqual({(changes[index].predicate, changes[index].kind) for index in sample},
                         {(change.predicate, change.kind) for change in changes}, "the sample leaves out a kind of change of a property")

    def test_the_sampled_changes_are_refused_or_answered_alike(self):
        sample = sampled_changes()
        results = judge_changes(sample)
        self.assertEqual([result["index"] for result in results], sample)
        found = sweep_problems(results)
        self.assertEqual(found, [], "the engines disagree about a graph that one statement was changed in")
        accepted = sum(1 for result in results if not result["shapes"])
        self.assertEqual((len(sample), accepted), SAMPLED_AND_ACCEPTED, "pyshacl accepts another number of the sampled graphs than was counted")

    def test_the_record_of_the_whole_sweep_is_of_the_present_rules(self):
        record = json_file(SWEEP_RECORD_PATH)
        key = sweep_key()
        stale = sorted(name for name in key if record.get(name) != key[name])
        self.assertEqual(stale, [], "the whole sweep was recorded for another state of these inputs. "
                                    "Run python3 -m tests.test_wm2_03_relate_live --sweep where Relate is installed")
        self.assertEqual((record["relate_version"], record["provenance_class"]), (sr.RELATE_VERSION, "OBSERVED"))
        self.assertEqual(record["problems"], [], "the record holds a disagreement between the engines")
        self.assertEqual(record["changes"], len(all_changes()))
        self.assertEqual(record["accepted"] + record["refused"], record["changes"])
        self.assertEqual({kind: row["changes"] for kind, row in record["by_kind"].items()}, CHANGES_BY_KIND)
        self.assertEqual(sum(row["accepted"] for row in record["by_kind"].values()), record["accepted"])
        self.assertGreater(record["accepted"], 0, "no changed graph was compared across the engines")
        self.assertEqual(record["retyped_records"], {"changes": len(retyped_pairs()), "accepted": RETYPED_AND_ACCEPTED})
        self.assertEqual(SWEEP_RECORD_PATH.read_text(encoding="utf-8"), sr.json_text(record))

    def test_keeping_parsed_queries_changes_no_verdict(self):
        chosen: list[int] = []
        for kind in ("an instant one microsecond later", "a text with a language tag", "the statement is taken away"):
            chosen += [index for index in sampled_changes() if all_changes()[index].kind == kind][:3]
        self.assertEqual(len(chosen), 9)
        verdicts = set()
        for index in chosen:
            graph = copy_of(stated())
            all_changes()[index].apply(graph)
            graph = sr.release_graph(stated=graph)
            plain = sr.shacl_violations(graph)
            with parsed_queries_kept():
                kept = sr.shacl_violations(graph)
            self.assertEqual(kept, plain, all_changes()[index].label())
            verdicts.add(bool(plain))
        self.assertEqual(verdicts, {True, False}, "the chosen changes do not hold both a refused and an accepted graph")


if __name__ == "__main__":
    unittest.main()
