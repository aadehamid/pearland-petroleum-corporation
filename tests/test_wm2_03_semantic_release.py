"""World Model v2 semantic release: adapter pins, Crosswalk Assertions and the eight release gates (issue 266).

Property ID: ``WM2-ONT-01``. Decision: ADR-0097.

The oracle is ``semantic/gates/v2/expected_rows.json``. A person wrote those rows from the
scenario, and no program wrote or changed them. Each gate is asked three ways: ``pyshacl``
validates the release graph against the shapes, Oxigraph answers the SPARQL queries and Relate
answers the Cypher queries. The tests then break each gate on purpose, one change at a time,
and require the shape of that gate and the rows of that gate to show it.

Relate is a program outside the Python packages, and CI does not install it. This file
therefore reads what a Relate v1.4.0 run returned: ``semantic/release/v2/relate_evidence.json``
for the sound release graph and ``semantic/gates/v2/relate_broken_gates.json`` for each broken
gate. Both records are tied by SHA-256 to the seed statements and the Cypher texts they were
made from, so a changed scenario, fixture, projection or query makes them stale.
``tests/test_wm2_03_relate_live.py`` runs Relate itself and writes the second record.
"""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from dataclasses import dataclass, field
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

import rdflib
from rdflib.namespace import OWL, RDF

from integration.v2 import authority as au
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
    are computed, or in the finished release graph, which is how a stored answer is changed.
    ``shapes`` are the shapes that must report it and no other shape may. ``rows`` gives, for
    each SPARQL and Cypher query that must show the change, a text one of its differences
    from the expected rows must hold.
    """
    name: str
    stage: str
    change: Callable[[rdflib.Graph], None]
    shapes: frozenset[str]
    rows: dict[str, str] = field(default_factory=dict)

    def graph(self) -> rdflib.Graph:
        if self.stage == "scenario":
            scenario = sr.load_scenario()
            self.change(scenario)
            return sr.release_graph(scenario=scenario)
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


def drop_record(path: str) -> Callable[[rdflib.Graph], None]:
    return lambda graph: graph.remove((rec(path), None, None))


def second_answer(graph: rdflib.Graph) -> None:
    node = rec("access-decision/P6-01-again")
    graph.add((node, RDF.type, B.AccessDecisionRecord))
    graph.add((node, B.recordId, rdflib.Literal("AD-P6-01-again")))
    graph.add((node, B.answersProbe, rec("access-probe/P6-01")))
    graph.add((node, B.decision, rdflib.Literal("ALLOW")))
    graph.add((node, B.provenanceClass, rdflib.Literal("DERIVED")))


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
           frozenset({"Gate1DecisionHasCutoffAndDecider", "Gate1ImplementedInstructionValidAtCutoff"})),
    # Gate 5
    Broken("owl:sameAs links a native tag to a canonical tag", "release", same_as, frozenset({"Gate5NoSameAs"}),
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
    Broken("a Potential Exposure carries an amount", "scenario", amount_on_the_exposure,
           frozenset({"Gate7PotentialExposureHasNoAmount"}),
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
           {"close_entries": "unexpected row: (PC-2026-06-CANONICAL [string], LE-0004 [string], fork-ulsd-split-01 [string], LEAK [string])"}),
    Broken("an entry of scn-c-harvey-2017 leaks into the close of the Canonical World", "scenario", include("PC-2026-06-CANONICAL", "LE-0003"),
           frozenset({"Gate8CloseIncludesOnlyItsOwnLine"}),
           {"close_entries": "unexpected row: (PC-2026-06-CANONICAL [string], LE-0003 [string], scn-c-harvey-2017 [string], LEAK [string])"}),
    Broken("an entry of a sibling Branch leaks into the close of a fork", "scenario", include("PC-2026-06-FORK", "LE-0003"),
           frozenset({"Gate8CloseIncludesOnlyItsOwnLine"}),
           {"close_entries": "unexpected row: (PC-2026-06-FORK [string], LE-0003 [string], scn-c-harvey-2017 [string], LEAK [string])"}),
    Broken("owl:sameAs links two records", "release", same_as_between_records, frozenset({"Gate5NoSameAs"}),
           {"same_as_links": "unexpected row: (https://ppc.local/id/lot/LOT-44 [string], https://ppc.local/id/lot/LOT-51 [string])"}),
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
           {"close_entries": "expected row is missing: (PC-2026-06-CANONICAL [string], LE-0002 [string]"}),
    Broken("a unit has no code", "scenario", drop("unit/P1", "unitCode"), frozenset({"UnitShape"}),
           {"unit_conversions": "expected row is missing"}),
    # The unit rule
    Broken("a unit conversion has no factor", "scenario", drop("unit-conversion/ppmw-to-P1", "factor"),
           frozenset({"UnitConversionShape"}), {"unit_conversions": "expected row is missing"}),
    Broken("an observation has no unit", "scenario", drop("observation/OBS-0001", "inUnit"),
           frozenset({"ObservationShape"}), {"unit_conversions": "expected row is missing"}),
)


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
# A statement about a thing that is no record is not projected, so the property graph cannot show it.
# The loss report lists it, and the release stops there.
NOT_PROJECTED = "owl:sameAs links a native tag to a canonical tag"
PROJECTED = tuple(broken for broken in BROKEN if broken.name != NOT_PROJECTED)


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

    def test_nothing_imports_the_upstream_ontology(self):
        self.assertIs(ADAPTER["import_policy"]["blanket_owl_imports"], False)
        for path in (sr.ONTOLOGY_PATH, sr.SHAPES_PATH, sr.SCENARIO_PATH):
            graph = rdflib.Graph().parse(path, format="turtle")
            self.assertEqual(list(graph.triples((None, OWL.imports, None))), [], f"{path.name} imports an ontology")
        self.assertEqual(list(release().triples((None, OWL.imports, None))), [])


class CrosswalkTests(unittest.TestCase):
    """Crosswalk Assertions resolve a native identifier only when exactly one accepted assertion in force names one reference."""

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
        for other in ("Instruction", "Decision"):
            self.assertTrue(self.disjoint("Option", other), f"Option is not disjoint with {other}")
            self.assertNotIn(other, self.superclasses("Option"), f"Option is a kind of {other}")
            self.assertNotIn("Option", self.superclasses(other), f"{other} is a kind of Option")
        self.assertTrue(self.disjoint("Instruction", "Decision"))
        self.assertTrue(self.disjoint("AssayResult", "ReleaseAuthorization"), "an Assay Result may be a Release Authorization")
        self.assertTrue(self.disjoint("PotentialExposure", "QuantifiedImpact"), "a Potential Exposure may be a Quantified Impact")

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
        in_graph = {str(graph.value(policy, B.roleName)) for policy in graph.subjects(RDF.type, B.AuthorityPolicy)
                    if str(graph.value(policy, B.authority)) == "ISSUE_RELEASE_AUTHORIZATION"}
        self.assertEqual(in_graph, set(roles), "the scenario and the workforce slice name other issuer roles")

        def clock(node, name):
            value = graph.value(node, B[name])
            return None if value is None else clocks.format_utc_z(value.toPython())

        releases = []
        for node in graph.subjects(RDF.type, B.ReleaseAuthorization):
            revoked = clock(node, "revocationRecordedAtUtc")
            releases.append({
                "record_kind": au.RELEASE_AUTHORIZATION, "lot_id": str(graph.value(graph.value(node, B.forLot), B.recordId)),
                "disposition": str(graph.value(node, B.disposition)), "issuer_role": str(graph.value(node, B.issuerRole)),
                "issuer_person_id": str(graph.value(node, B.issuedBy)), "requested_by_person_id": str(graph.value(node, B.requestedBy)),
                "recorded_at_utc": clock(node, "recordedAtUtc"), "valid_from_utc": clock(node, "validFromUtc"),
                "valid_until_utc": clock(node, "validUntilUtc"),
                "revocation": None if revoked is None else {"recorded_at_utc": revoked, "effective_at_utc": clock(node, "revocationEffectiveAtUtc")},
            })
        self.assertEqual(len(releases), 2)
        answers = {}
        for lot in graph.subjects(RDF.type, B.Lot):
            answers[str(graph.value(lot, B.recordId))] = au.lot_release_in_force(
                releases, lot_id=str(graph.value(lot, B.recordId)), disposition=str(graph.value(lot, B.disposition)),
                at=clocks.utc_z_to_micros(clock(lot, "atUtc")), issuer_roles=roles)
        self.assertEqual(answers, {row[0]: row[3] for row in EXPECTED["lot_states"]["rows"]},
                         "authority.lot_release_in_force and the hand-written rows disagree")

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


class BrokenGateTests(unittest.TestCase):
    """One test for each broken gate and engine. The methods are added below the class."""

    def shapes_report(self, name: str) -> None:
        broken = BROKEN_BY_NAME[name]
        self.assertEqual(sorted(violated_shapes(broken_graph(name))), sorted(broken.shapes), f"pyshacl on: {name}")

    def rows_show(self, name: str, problems: dict[str, list[str]], engine: str) -> None:
        broken = BROKEN_BY_NAME[name]
        changed = changed_queries(problems)
        self.assertEqual(sorted(changed), sorted(broken.rows), f"{engine}, the queries whose rows changed on: {name}")
        for query, text in broken.rows.items():
            self.assertTrue(any(text in problem for problem in changed[query]), f"{engine} {query} on: {name}: {changed[query]}")

    def sparql_shows(self, name: str) -> None:
        self.rows_show(name, sr.sparql_gate_problems(broken_graph(name), EXPECTED), "Oxigraph")

    def recorded_cypher_shows(self, name: str) -> None:
        problems = sr.relate_evidence_problems(recorded_broken_run(name), sr.project_lpg(broken_graph(name)), EXPECTED)
        self.assertEqual(problems.pop("record"), [], f"the recorded Relate run of the broken gate is stale: {name}")
        self.rows_show(name, problems, "Relate (recorded)")

    def test_the_record_of_the_broken_gates_holds_each_projected_gate_once(self):
        record = json_file(BROKEN_RELATE_PATH)
        sound = json_file(sr.RELATE_EVIDENCE_PATH)
        self.assertEqual(sorted(record["fixtures"]), sorted(broken.name for broken in PROJECTED))
        self.assertEqual(len(PROJECTED), len(BROKEN) - 1)
        self.assertEqual((record["relate_version"], record["provenance_class"]), (sr.RELATE_VERSION, "OBSERVED"))
        self.assertEqual(record["sound_cypher_seed_sha256"], sound["cypher_seed_sha256"],
                         "the broken gates were recorded against another sound graph than the recorded one")
        self.assertEqual(record["query_sha256"], sound["query_sha256"])
        for broken in PROJECTED:
            entry = record["fixtures"][broken.name]
            self.assertEqual(sorted(entry["changed_rows"]), sorted(broken.rows), broken.name)
            self.assertNotEqual(entry["cypher_seed_sha256"], sound["cypher_seed_sha256"], broken.name)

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
        if name != NOT_PROJECTED:
            setattr(BrokenGateTests, f"test_relate_recorded__{slug(name)}", lambda self, name=name: self.recorded_cypher_shows(name))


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
        graph = broken_graph(NOT_PROJECTED)
        lpg = sr.project_lpg(graph)
        self.assertEqual([(row["predicate"], row["reason"]) for row in lpg["not_projected"]],
                         [(str(OWL.sameAs), "the subject has no class and so is no node")])
        report = sr.loss_report(graph, sr.load_ontology(), lpg)
        self.assertEqual(report["round_trip"]["triples_missing_after_rebuild"], 1, "a dropped statement is not counted as lost")
        # Between two records the same statement is carried, and the Cypher gate query finds it.
        carried = sr.project_lpg(broken_graph("owl:sameAs links two records"))
        self.assertEqual(carried["not_projected"], [])
        self.assertIn("owl_sameAs", {relationship["type"] for relationship in carried["relationships"]})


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

    def test_a_finding_of_any_engine_stops_the_release(self):
        clean = {"shacl": [], "sparql": {name: [] for name in EXPECTED}, "cypher_recorded": {"record": [], **{name: [] for name in EXPECTED}}}
        self.assertEqual(sr.gate_failures(clean), [])
        self.assertEqual(sr.gate_failures({**clean, "shacl": [["shape", "node", "message"]]}), ["pyshacl: shape at node: message"])
        self.assertEqual(sr.gate_failures({**clean, "sparql": {**clean["sparql"], "lot_states": ["unexpected row"]}}),
                         ["Oxigraph SPARQL lot_states: unexpected row"])
        self.assertEqual(sr.gate_failures({**clean, "cypher_recorded": {**clean["cypher_recorded"], "record": ["stale"]}}),
                         ["Relate Cypher (recorded) record: stale"])
        graph = broken_graph("owl:sameAs links two records")
        failures = sr.gate_failures(sr.gate_results(graph, sr.project_lpg(graph), self.evidence))
        self.assertTrue(any("Gate5NoSameAs" in line for line in failures), failures)
        self.assertTrue(any(line.startswith("Oxigraph SPARQL same_as_links") for line in failures), failures)
        self.assertTrue(any(line.startswith("Relate Cypher (recorded) record") for line in failures), failures)


if __name__ == "__main__":
    unittest.main()
