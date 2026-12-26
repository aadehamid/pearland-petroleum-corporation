"""Run the World Model v2 semantic release negative controls on a disposable copy (issue 266).

Each control changes one piece of the shipped rules, shapes, queries, ontology or records in a
temporary copy of the files it needs, runs the test that should notice, and requires that
test to fail by assertion. The change is then undone and the same test must pass. The working
tree is never changed, and that holds for the v1 adapter record, which one control edits in
the copy only.

The engine is the one issue 264 added in ``scripts/wm2_mutation_controls.py``: a control that
cannot be applied exactly once, a test that errors instead of failing, a test that still passes
on the changed copy, or a test that fails without printing the text the control expects is
reported as a failed control.

The controls in ``LIVE_CONTROLS`` change a Cypher rule, the scenario or the reader of
Relate's answers, and need Relate itself to notice, through
``tests/test_wm2_03_relate_live.py``. They run only with ``--live``, on a machine where the
pinned Relate version is installed. CI does not install Relate and runs the others.

Usage: python3 -m scripts.wm2_03_mutation_controls [--evidence DIR] [--live]
  --evidence DIR  Also save the output of each changed and restored run in DIR, as
                  <control>.changed.log and <control>.restored.log.
  --live          Also run the controls that need Relate.
"""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from scripts.wm2_mutation_controls import Control, run_control

ROOT = Path(__file__).resolve().parents[1]
SUITE = "tests.test_wm2_03_semantic_release"
COPIED = (
    "integration/__init__.py", "integration/v2", "schemas/v2", "fixtures/golden/workforce_v2.json", "semantic",
    "tests/test_wm2_03_semantic_release.py", "tests/test_wm2_03_relate_live.py",
)

SCENARIO = "semantic/gates/v2/scenario.ttl"
ONTOLOGY = "semantic/ontology/v2/ppc_bridge.ttl"
SHAPES = "semantic/shapes/v2/ppc_bridge.shacl.ttl"
RELEASE = "integration/v2/semantic_release.py"
CROSSWALKS = "integration/v2/crosswalks.py"
SPARQL = "semantic/gates/v2/sparql"

PYSHACL = f"{SUITE}.GateTests.test_the_release_graph_conforms_to_every_shape"
OXIGRAPH = f"{SUITE}.GateTests.test_oxigraph_returns_exactly_the_hand_written_rows"
RECORDED = f"{SUITE}.GateTests.test_the_recorded_relate_run_returns_exactly_the_hand_written_rows"
STORED = f"{SUITE}.GateTests.test_the_stored_answers_are_the_hand_written_rows"
RESOLVER = f"{SUITE}.CrosswalkTests.test_the_resolver_gives_the_hand_written_answers"
FAIL_CLOSED = f"{SUITE}.CrosswalkTests.test_zero_many_and_conflicting_assertions_stay_unresolved"
STALE = f"{SUITE}.ReleaseManifestTests.test_a_stale_relate_record_answers_nothing"

CANONICAL_BRANCH = '<branch/canonical> a ppcb:Branch ; ppcb:recordId "canonical" ; ppcb:branchId "canonical" .\n'
SAME_AS = CANONICAL_BRANCH + "<lot/LOT-44> <http://www.w3.org/2002/07/owl#sameAs> <lot/LOT-51> .\n"
FOR_HOLDOUT = '(?open || (?holdout && ?flag = true))'
OPTION = '<option/OPT-0001> a ppcb:Option ;'
OPTION_AS_INSTRUCTION = '<option/OPT-0001> a ppcb:Option, ppcb:Instruction ;'
LOT_ON_HOLD = '<lot/LOT-44> a ppcb:Lot ; ppcb:recordId "LOT-44" ; ppcb:disposition "DISPATCH" ; ppcb:holdState "QUALITY_HOLD"'
LOT_CLEARED = '<lot/LOT-44> a ppcb:Lot ; ppcb:recordId "LOT-44" ; ppcb:disposition "DISPATCH" ; ppcb:holdState "RELEASED"'
SWEEP = f"{SUITE}.SweepTests"
PYTHON_RULES = f"{SUITE}.GateTests.test_the_python_rules_read_the_graph_and_fail_closed"
DECIMALS = f"{SUITE}.GateTests.test_a_decimal_that_is_no_finite_number_is_no_value"
IMPORTS = f"{SUITE}.ReleaseManifestTests.test_an_import_statement_stops_the_release"
ADAPTER = f"{SUITE}.ReleaseManifestTests.test_a_drifted_adapter_record_stops_the_release"
OPTION_RULE = f"{SUITE}.OntologyRuleTests.test_an_option_is_neither_an_instruction_nor_a_decision"


def slug(name: str) -> str:
    return "".join(letter if letter.isalnum() else "_" for letter in name.lower()).strip("_")


def broken(engine: str, name: str) -> str:
    """The test that asks one engine about one broken gate of the suite."""
    return f"{SUITE}.BrokenGateTests.test_{engine}__{slug(name)}"


def deactivated(shape: str, gate: str, name: str) -> Control:
    """A control that switches one shape off. The broken gate it reports must then go unreported."""
    header = f"ppcs:{shape} a sh:NodeShape ;\n"
    return Control(f"shape-switched-off-{shape}", f"{gate} is reported by the shape {shape}",
                   SHAPES, header, f"ppcs:{shape} a sh:NodeShape ; sh:deactivated true ;\n",
                   broken("pyshacl", name), f"pyshacl on: {name}")


CONTROLS = (
    # The five changes issue 266 names.
    Control("same-as-injected", "owl:sameAs in the release graph fails gate 5 in pyshacl",
            SCENARIO, CANONICAL_BRANCH, SAME_AS, PYSHACL, "Gate5NoSameAs"),
    Control("same-as-injected-oxigraph", "owl:sameAs in the release graph fails gate 5 in Oxigraph SPARQL",
            SCENARIO, CANONICAL_BRANCH, SAME_AS, OXIGRAPH,
            "unexpected row: (https://ppc.local/id/lot/LOT-44 [string], https://ppc.local/id/lot/LOT-51 [string])"),
    Control("option-typed-as-instruction", "An Option typed as an Instruction fails gate 4 in pyshacl",
            SCENARIO, OPTION, OPTION_AS_INSTRUCTION, PYSHACL, "Gate4OptionIsNoInstruction"),
    Control("option-typed-as-instruction-oxigraph", "An Option typed as an Instruction fails gate 4 in Oxigraph SPARQL",
            SCENARIO, OPTION, OPTION_AS_INSTRUCTION, OXIGRAPH, "unexpected row: (OPT-0001 [string], Instruction [string])"),
    Control("quality-hold-cleared-without-a-release",
            "A passing Assay Result does not clear QUALITY_HOLD without a Release Authorization in pyshacl",
            SCENARIO, LOT_ON_HOLD, LOT_CLEARED, PYSHACL, "Gate3ReleasedLotNeedsReleaseInForce"),
    Control("quality-hold-cleared-without-a-release-oxigraph",
            "A passing Assay Result does not clear QUALITY_HOLD without a Release Authorization in Oxigraph SPARQL",
            SCENARIO, LOT_ON_HOLD, LOT_CLEARED, OXIGRAPH,
            "unexpected row: (LOT-44 [string], RELEASED [string], 1 [integer], False [boolean])"),
    Control("holdout-read-without-the-flag", "r25_holdout data is not readable without the flag in the Python rule",
            RELEASE, "    return data_split == HOLDOUT_SPLIT and include_holdout is True\n", "    return data_split == HOLDOUT_SPLIT\n",
            STORED, "'P6-09': 'ALLOW'"),
    Control("holdout-read-without-the-flag-oxigraph", "r25_holdout data is not readable without the flag in Oxigraph SPARQL",
            f"{SPARQL}/access_decisions.rq", FOR_HOLDOUT, "(?open || ?holdout)", OXIGRAPH,
            "unexpected row: (P6-09 [string], ALLOW [string])"),
    Control("holdout-read-without-the-flag-pyshacl", "The shape of gate 6 holds a stored answer to the hold-out rule",
            SHAPES, FOR_HOLDOUT, "(?open || ?holdout)", broken("pyshacl", "r25_holdout data is readable without the flag"),
            "pyshacl on: r25_holdout data is readable without the flag"),
    Control("colliding-tag-merged", "A native identifier with two accepted meanings stays UNRESOLVED in the Python rule",
            CROSSWALKS, "    return next(iter(found)) if len(found) == 1 else UNRESOLVED\n",
            "    return sorted(found)[0] if found else UNRESOLVED\n", RESOLVER, "the colliding tag TI-101 is merged"),
    Control("colliding-tag-merged-pyshacl", "An answer that merges a native identifier with two accepted meanings fails gate 5 in pyshacl",
            CROSSWALKS, "    return next(iter(found)) if len(found) == 1 else UNRESOLVED\n",
            "    return sorted(found)[0] if found else UNRESOLVED\n", PYSHACL, "Gate5CollidingIdentifierStaysUnresolved"),
    Control("colliding-tag-merged-oxigraph", "A native identifier with two accepted meanings stays UNRESOLVED in Oxigraph SPARQL",
            f"{SPARQL}/resolutions.rq", "?candidates = 1 && !?conflict", "?candidates >= 1 && !?conflict", OXIGRAPH,
            "unexpected row: (P5-03 [string], ppc:tag/"),
    # Fail-closed identity in the resolver.
    Control("conflict-passed-over", "A CONFLICT assertion in force makes the answer UNRESOLVED",
            CROSSWALKS, '        if assertion["status"] == CONFLICT:\n            return UNRESOLVED\n', "",
            FAIL_CLOSED, "a conflict in force is passed over"),
    Control("unaccepted-mapping-resolves", "Only an ACCEPTED assertion resolves an identifier",
            CROSSWALKS, '        if assertion["status"] == ACCEPTED and assertion["mapping_relation"] in IDENTITY_RELATIONS:\n',
            '        if assertion["mapping_relation"] in IDENTITY_RELATIONS:\n', FAIL_CLOSED, "a mapping with the status 'PROPOSED' resolves"),
    Control("near-match-taken-as-identity", "A near, broader or former match is no identity",
            CROSSWALKS, '        if assertion["status"] == ACCEPTED and assertion["mapping_relation"] in IDENTITY_RELATIONS:\n',
            '        if assertion["status"] == ACCEPTED:\n', FAIL_CLOSED, "skos:closeMatch is taken as an identity"),
    Control("mapping-resolves-outside-its-validity", "An assertion resolves only inside its half-open validity interval",
            CROSSWALKS, "        if key != wanted or not _in_force(assertion, at):\n", "        if key != wanted:\n",
            f"{SUITE}.CrosswalkTests.test_validity_is_half_open_and_the_identifier_is_compared_exactly",
            "a mapping resolves before it is valid"),
    Control("same-as-allowed-as-a-mapping-relation", "owl:sameAs is no mapping relation of a Crosswalk Assertion",
            "schemas/v2/crosswalk_assertion.schema.json", '"ppcb:identifies", "ppcb:formerlyIdentified"]',
            '"ppcb:identifies", "ppcb:formerlyIdentified", "owl:sameAs"]',
            f"{SUITE}.CrosswalkTests.test_owl_same_as_is_no_mapping_relation", "'owl:sameAs' unexpectedly found"),
    # The bridge ontology.
    Control("option-no-longer-disjoint", "An Option is disjoint with Instruction and with Decision",
            ONTOLOGY, "    owl:disjointWith ppcb:Instruction, ppcb:Decision ;\n", "",
            OPTION_RULE, " : Option is not disjoint with Instruction; Option is not disjoint with Decision"),
    Control("option-made-a-kind-of-decision", "An Option is a kind of neither an Instruction nor a Decision",
            ONTOLOGY, "ppcb:Option a owl:Class ;\n", "ppcb:Option a owl:Class ;\n    rdfs:subClassOf ppcb:Decision ;\n",
            OPTION_RULE, " : Option is a kind of Decision"),
    Control("upstream-ontology-imported", "The bridge imports no ontology",
            ONTOLOGY, "ppcb:Option a owl:Class ;\n",
            "<https://ppc.local/ontology/bridge> owl:imports <https://w3id.org/ds-bp/ontology/> .\n\nppcb:Option a owl:Class ;\n",
            f"{SUITE}.AdapterPinTests.test_nothing_imports_the_upstream_ontology", "ppc_bridge.ttl imports an ontology"),
    Control("step-correspondence-made-functional", "A process step may correspond to more than one upstream step",
            ONTOLOGY, "ppcb:correspondsToStep a owl:ObjectProperty ;", "ppcb:correspondsToStep a owl:ObjectProperty, owl:FunctionalProperty ;",
            f"{SUITE}.OntologyRuleTests.test_a_process_step_correspondence_is_not_functional", "correspondsToStep is functional"),
    Control("class-closure-left-out", "The release graph holds the rdfs:subClassOf closure of its types, the declared reasoning profile",
            RELEASE, "    add_class_closure(graph, load_ontology() if ontology is None else ontology)\n", "",
            f"{SUITE}.OntologyRuleTests.test_the_release_graph_holds_the_class_closure_and_infers_nothing_else",
            "the class closure is missing"),
    Control("ontology-mixed-into-the-release-graph", "No statement of the ontology is inferred into the release graph",
            RELEASE, "            graph.add((subject, rdflib.RDF.type, parent))\n",
            "            graph.add((subject, rdflib.RDF.type, parent))\n            graph.add((cls, rdflib.RDFS.subClassOf, parent))\n",
            f"{SUITE}.OntologyRuleTests.test_the_release_graph_holds_the_class_closure_and_infers_nothing_else",
            "a statement was inferred that the profile does not give"),
    # The adapter pins.
    Control("module-pin-drifts", "Every module pin of the v2 adapter is the one the package index lists",
            "semantic/adapters/v2/epm.adapter.json", "28e6d5cea1df6d1192d1ebf56f85288c65b0aaaf6ef91e782d162bc005dfe1dc",
            "18e6d5cea1df6d1192d1ebf56f85288c65b0aaaf6ef91e782d162bc005dfe1dc",
            f"{SUITE}.AdapterPinTests.test_every_module_pin_is_the_one_the_package_index_lists",
            "the pin of the module core is not the one the package index lists"),
    Control("package-index-mirror-edited", "The mirror of the upstream package index has the pinned SHA-256",
            "semantic/adapters/contracts/epm/downstream-ontology-1.0.1/package-index.json",
            '"release": "Downstream Oil and Gas Business Process Ontology 1.0"', '"release": "Downstream Oil and Gas Business Process Ontology 1.1"',
            f"{SUITE}.AdapterPinTests.test_the_mirror_of_the_package_index_has_the_pinned_digest",
            "the package index mirror is not the pinned file"),
    Control("v1-adapter-edited", "The v1 adapter record is byte-identical",
            "semantic/adapters/epm.adapter.json", '"maturity_status": "PROVISIONAL_COMMIT_PIN"', '"maturity_status": "APPROVED_UPSTREAM_RELEASE"',
            f"{SUITE}.AdapterPinTests.test_the_v1_adapter_is_byte_identical", "the v1 adapter record changed"),
    # One shape for each gate. Without it the broken gate goes unreported.
    deactivated("Gate1RelianceOnRevisionAvailableAtCutoff", "Reliance on a revision that was not available at the cutoff",
                "the decision relies on a revision delivered after its cutoff"),
    deactivated("Gate2UsedNeedsRelianceLink", "prov:used without a Reliance Link",
                "prov:used is stated for a revision the decider could read and did not rely on"),
    Control("self-issued-release-passes-the-shape", "A release that its requester issued clears no lot in the shape of gate 3",
            SHAPES, "              FILTER(?issuer != ?requester)\n", "", broken("pyshacl", "the requester issues the Release Authorization"),
            "pyshacl on: the requester issues the Release Authorization"),
    deactivated("Gate4OptionIsNoInstruction", "An Option typed as an Instruction", "an Option is typed as an Instruction"),
    deactivated("Gate5NoSameAs", "owl:sameAs between two records", "owl:sameAs links two records"),
    deactivated("Gate5CollidingIdentifierStaysUnresolved", "A stored answer that merges a colliding identifier",
                "the colliding tag TI-101 is merged into one of its two meanings"),
    deactivated("Gate7PotentialExposureHasNoAmount", "A Potential Exposure with an amount", "a Potential Exposure carries an amount"),
    deactivated("Gate8CloseIncludesOnlyItsOwnLine", "An entry of another Branch in a period close",
                "an entry of a fork leaks into the close of its parent"),
    # The rule of each SPARQL gate query. The scenario holds a row that only the rule keeps right.
    Control("ended-instruction-still-valid", "An instruction that ended by the cutoff is not valid at the cutoff",
            f"{SPARQL}/valid_instructions.rq", "  FILTER NOT EXISTS { ?i ppcb:validUntilUtc ?until . FILTER(?until <= ?cutoff) }\n", "",
            OXIGRAPH, "unexpected row: (DEC-0001 [string], INS-0003 [string])"),
    Control("revision-ingested-after-the-cutoff-counts", "A revision ingested after the cutoff was not available to the decision",
            f"{SPARQL}/revision_states.rq", '       IF(?ingested > ?cutoff, "EXCLUDED_INGESTED_AFTER_CUTOFF",\n',
            '       IF(false, "EXCLUDED_INGESTED_AFTER_CUTOFF",\n', OXIGRAPH, "unexpected row: (DEC-0001 [string], REV-A2 [string]"),
    Control("allow-wins-over-deny-oxigraph", "A DENY in force wins over an ALLOW in the SPARQL gate",
            f"{SPARQL}/access_decisions.rq", "IF(?allowed && !?denied && ", "IF(?allowed && ", OXIGRAPH,
            "unexpected row: (P6-02 [string], ALLOW [string])"),
    Control("revoked-release-clears-a-lot-oxigraph", "A revoked Release Authorization clears no lot in the SPARQL gate",
            f"{SPARQL}/lot_states.rq", "      FILTER(!BOUND(?rrec) || ?cutoff < ?rrec || ?cutoff < ?reff)\n", "", OXIGRAPH,
            "unexpected row: (LOT-53 [string], QUALITY_HOLD [string], 1 [integer], True [boolean])"),
    Control("self-issued-release-clears-a-lot-oxigraph", "A release that its requester issued clears no lot in the SPARQL gate",
            f"{SPARQL}/lot_states.rq", "      FILTER(?issuer != ?requester)\n", "",
            broken("oxigraph", "the requester issues the Release Authorization"),
            "Oxigraph, the queries whose rows changed on: the requester issues the Release Authorization"),
    Control("consuming-process-shown-as-owner", "A process that consumes a data product is its context and not its owner",
            f"{SPARQL}/data_product_placements.rq", '{ ?proc dsbp:consumes ?dp . BIND("context" AS ?placement) }',
            '{ ?proc dsbp:consumes ?dp . BIND("owning-process" AS ?placement) }', OXIGRAPH,
            "unexpected row: (DP-PHYSICAL-MOVEMENT [string], DSBP-P-000633 [string], owning-process [string])"),
    Control("ancestry-read-backward", "A fork sees the entries of its parent and a parent sees none of its fork",
            f"{SPARQL}/close_entries.rq", "EXISTS { ?cb ppcb:parentBranch+ ?eb }", "EXISTS { ?eb ppcb:parentBranch+ ?cb }", OXIGRAPH,
            "LEAK [string])"),
    Control("unit-conversion-inverted", "A converted value is the source value times the factor of the conversion edge",
            f"{SPARQL}/unit_conversions.rq", "BIND(?source_value * ?factor AS ?converted_value)", "BIND(?source_value / ?factor AS ?converted_value)",
            OXIGRAPH, "unexpected row: (OBS-0001 [string]"),
    # The Python rules of the release.
    Control("half-revoked-allow-still-allows", "An ALLOW grant with half a revocation gives nothing in the stored answer",
            RELEASE, '        if half and _text(graph, node, "effect") == authority.ALLOW:\n            continue\n', "",
            broken("pyshacl", "the revocation of an ALLOW grant has no effective instant"),
            "pyshacl on: the revocation of an ALLOW grant has no effective instant"),
    Control("relate-record-reused-for-a-changed-graph", "A recorded Relate run counts only for the graph it was made from",
            RELEASE, '    if evidence.get("cypher_seed_sha256") != key["cypher_seed_sha256"]:\n'
                     '        found["record"].append("the record was made from other seed statements than the present projection gives")\n', "",
            STALE, "the record was made from other seed statements than the present projection gives"),
    Control("relate-record-reused-for-a-changed-query", "A recorded Relate run counts only for the query text it was made from",
            RELEASE, '        if evidence.get("query_sha256", {}).get(name) != key["query_sha256"][name]:\n'
                     '            found[name] = ["the record was made from another text of this query"]\n        elif name not in',
            "        if name not in", STALE, "the record was made from another text of this query"),
    Control("changed-graph-rides-on-the-recorded-run", "A changed scenario makes the recorded Relate run stale",
            SCENARIO, CANONICAL_BRANCH, SAME_AS, RECORDED, "the record was made from other seed statements than the present projection gives"),
    Control("unprojected-statement-not-listed", "A statement the property graph cannot carry is listed in the loss report",
            RELEASE, '        not_projected.append({"subject": str(subject), "predicate": str(predicate), "object": str(obj), "reason": reason})\n',
            "        return\n",
            f"{SUITE}.LossReportTests.test_a_statement_that_is_not_projected_is_listed_and_stops_the_release",
            "the subject has no class and so is no node"),
    Control("shape-finding-does-not-stop-the-release", "A finding of pyshacl stops the release",
            RELEASE, '    found = [f"pyshacl: {shape} at {node}: {message}" for shape, node, message in results["shacl"]]\n', "    found = []\n",
            f"{SUITE}.ReleaseManifestTests.test_a_finding_of_any_engine_stops_the_release", "pyshacl: shape at node: message"),
    Control("committed-manifest-stale", "The committed manifest is the one the build gives",
            "semantic/release/v2/semantic_release.json", '"triples": 1030', '"triples": 1031',
            f"{SUITE}.ReleaseManifestTests.test_every_gate_passed_and_the_committed_manifest_is_the_one_the_build_gives",
            "the committed manifest is stale"),
    Control("cypher-rule-changed-without-a-new-relate-run", "A changed Cypher query makes the recorded Relate run stale",
            "semantic/gates/v2/cypher/lot_states.cypher", "      AND g.issuedBy <> g.requestedBy\n", "", RECORDED,
            "lot_states: the record was made from another text of this query"),
    Control("broken-gate-record-of-another-relate-version", "The recorded runs of the broken gates count only for the pinned Relate version",
            "semantic/gates/v2/relate_broken_gates.json", '"relate_version": "1.4.0"', '"relate_version": "1.3.9"',
            f"{SUITE}.BrokenGateTests.test_the_record_of_the_broken_gates_holds_each_projected_gate_once", "('1.3.9', 'OBSERVED')"),
    Control("scenario-names-another-issuer-role", "The gate scenario names the issuer roles of the workforce slice",
            SCENARIO, 'ppcb:roleName "Lab Coordinator"', 'ppcb:roleName "Shift Supervisor"',
            f"{SUITE}.GateTests.test_the_python_rule_of_wm2_02_gives_the_same_release_answers",
            "the scenario and the workforce slice name other issuer roles"),
    Control("committed-loss-report-stale", "The committed loss report is the one the build gives",
            "semantic/release/v2/loss_report.json", '"triples_missing_after_rebuild": 0', '"triples_missing_after_rebuild": 1',
            f"{SUITE}.LossReportTests.test_the_committed_loss_report_is_the_one_the_build_gives", "the committed loss report is stale"),
    Control("fork-entry-in-the-parent-close", "An entry of a fork in the close of its parent fails gate 8",
            SCENARIO, "    ppcb:includesEntry <ledger-entry/LE-0001>, <ledger-entry/LE-0002> .\n",
            "    ppcb:includesEntry <ledger-entry/LE-0001>, <ledger-entry/LE-0002>, <ledger-entry/LE-0004> .\n# moved\n",
            PYSHACL, "Gate8CloseIncludesOnlyItsOwnLine"),
)


NEW_CONTROLS = (
    # One value, one datatype and one spelling: the Python readers.
    Control("two-values-read-as-one", "A property with two values names no value to the Python rules",
            RELEASE, "    return values[0] if len(values) == 1 else None\n", "    return values[0] if values else None\n",
            PYTHON_RULES, "a probe asked at two instants is answered at one of them"),
    Control("language-tagged-name-read", "A text with a language tag is no name to the Python rules",
            RELEASE, "    if not isinstance(value, rdflib.Literal) or value.language is not None:\n        return None\n",
            "    if not isinstance(value, rdflib.Literal):\n        return None\n",
            PYTHON_RULES, "a name with a language tag is taken for the name"),
    Control("identity-read-from-the-seed-file", "The identity rule reads the Crosswalk Assertions of the graph it is asked about",
            RELEASE, "        assertion_records(graph) if assertions is None else assertions,\n",
            '        crosswalks.load_seed()["assertions"],\n',
            PYTHON_RULES, "the identity rule answers from the seed file and not from the graph"),
    Control("unnamed-reference-resolves", "An accepted assertion whose canonical reference is no named text resolves nothing",
            CROSSWALKS, "            if not _named(reference):\n                return UNRESOLVED\n", "",
            f"{SUITE}.CrosswalkTests.test_an_accepted_assertion_that_names_nothing_resolves_nothing",
            "an accepted assertion that names '' resolves to it"),
    Control("assertion-without-a-clock-passed-over", "An assertion whose validity cannot be read leaves its identifier in doubt",
            CROSSWALKS, "        if key == wanted and _counts(assertion) and _lacks_a_clock(assertion):\n            return UNRESOLVED\n", "",
            f"{SUITE}.CrosswalkTests.test_an_assertion_whose_validity_cannot_be_read_leaves_doubt",
            "a CONFLICT assertion whose valid_from_utc is None is passed over"),
    Control("unreadable-end-read-as-no-end", "An end of validity that cannot be read is not the same as no end",
            RELEASE, '    if not _unreadable(graph, node, "validUntilUtc"):\n'
                     '        clocks_found["valid_until_utc"] = _clock(graph, node, "validUntilUtc")\n',
            '    clocks_found["valid_until_utc"] = _clock(graph, node, "validUntilUtc")\n',
            PYTHON_RULES, "a grant whose validUntilUtc cannot be read allows"),
    Control("unreadable-assertion-end-read-as-no-end", "An assertion whose end of validity cannot be read resolves nothing",
            RELEASE, '        if not _unreadable(graph, node, "validUntilUtc"):\n'
                     '            record["valid_to_utc"] = _clock(graph, node, "validUntilUtc")\n',
            '        record["valid_to_utc"] = _clock(graph, node, "validUntilUtc")\n',
            PYTHON_RULES, "an assertion whose validUntilUtc cannot be read resolves"),
    # A decimal that is no finite number.
    Control("not-a-number-reaches-pyshacl", "A graph with a decimal that is no number is refused before pyshacl compares it",
            RELEASE, "    if not_finite:\n", "    if False:\n",
            broken("pyshacl", "a conversion factor is no number"), "pyshacl raises InvalidOperation on: a conversion factor is no number"),
    Control("unreadable-oxigraph-answer-is-no-finding", "An answer of Oxigraph that its column cannot take is a finding",
            RELEASE, '            found[name] = [f"Oxigraph returns a value its column cannot take: {exc}"]\n',
            "            found[name] = []\n", broken("oxigraph", "a conversion factor is no number"),
            "Oxigraph, the queries whose rows changed on: a conversion factor is no number"),
    Control("unreadable-relate-cell-is-no-finding", "A recorded cell of Relate that its column cannot take is a finding",
            RELEASE, '                found[name] = [f"the record holds a value its column cannot take: {exc}"]\n',
            "                found[name] = []\n", DECIMALS, "a recorded cell that is no number is no finding"),
    Control("infinite-cell-read-as-a-number", "A cell of Relate that is no finite number is refused",
            RELEASE, '    if not number.is_finite():\n'
                     '        raise ValueError(f"{source} gave {value!r} in a decimal column, which is no finite number")\n', "",
            DECIMALS, "the cell 'Inf' of Relate is read as a number"),
    Control("infinite-value-equals-any-number", "An infinite value equals no number in the comparison of rows",
            RELEASE, "        if not (got.is_finite() and wanted.is_finite()):\n            return False\n", "",
            DECIMALS, "Infinity is taken for 1.5"),
    Control("expected-decimal-written-as-a-number", "An expected decimal is written as decimal text",
            RELEASE, '        if not isinstance(value, str):\n'
                     '            raise ValueError(f"Expected cell {value!r} is not written as decimal text")\n', "",
            DECIMALS, "the expected cell 1.5 is read as a number"),
    # Imports and the adapter record stop the release.
    Control("import-does-not-stop-the-release", "An owl:imports statement stops the release",
            RELEASE, '    failures.extend(f"owl:imports: {line}" for line in imports)\n', "",
            IMPORTS, "an import in the ontology does not stop the release"),
    Control("import-not-said-in-the-manifest", "The manifest says whether the release holds an owl:imports statement",
            RELEASE, '        "blanket_owl_imports": bool(imports),\n', '        "blanket_owl_imports": False,\n',
            IMPORTS, "the manifest of a release with an import says it has none"),
    Control("drifted-adapter-does-not-stop-the-release", "An adapter record that is no sound pin stops the release",
            RELEASE, "    failures.extend(unsound_adapter)\n", "",
            ADAPTER, "a drifted module pin does not stop the release"),
    Control("module-pin-not-compared-by-the-release", "The release build compares every module pin with the package index",
            RELEASE, '                found.append(f"the pin of the module {name} is not the one the package index lists")\n',
            "                pass\n", ADAPTER, "is not the one the package index lists"),
    Control("two-classes-under-one-label", "Two classes never share one label in the property graph",
            RELEASE, '            if catalog["labels"].setdefault(label, str(obj)) != str(obj):\n'
                     '                skip(subject, predicate, obj, "the label already stands for another class")\n'
                     '                continue\n', '            catalog["labels"][label] = str(obj)\n',
            f"{SUITE}.LossReportTests.test_two_terms_with_one_name_in_the_property_graph_are_not_merged",
            "two terms share one name in the property graph"),
    Control("two-predicates-under-one-relationship-type", "Two predicates never share one relationship type in the property graph",
            RELEASE, '            if catalog["relationship_types"].setdefault(name, str(predicate)) != str(predicate):\n'
                     '                skip(subject, predicate, obj, "the relationship type already stands for another predicate")\n'
                     '                continue\n', '            catalog["relationship_types"][name] = str(predicate)\n',
            f"{SUITE}.LossReportTests.test_two_terms_with_one_name_in_the_property_graph_are_not_merged",
            "two terms share one name in the property graph"),
    Control("blank-node-kept-as-a-text", "A statement that points at a blank node is listed as not projected",
            RELEASE, "        if isinstance(subject, rdflib.BNode) or isinstance(obj, rdflib.BNode):\n",
            "        if isinstance(subject, rdflib.BNode):\n",
            f"{SUITE}.LossReportTests.test_a_statement_that_is_not_projected_is_listed_and_stops_the_release",
            "a decision considered a blank node"),
    # The shapes that let the engines be compared.
    deactivated("RecordHasOneIdentifier", "A class of a namespace the property graph does not name",
                "a record has a class of another namespace"),
    deactivated("RecordIdentifierNamesOneRecord", "Two Datasets with one identifier", "two Datasets share one identifier"),
    deactivated("PropertyBelongsToItsClass", "A record that states what the rules of another class read",
                "the reader owns a data product that is typed as a concept"),
    Control("property-without-a-class", "The class table has a line for the owning process of a data product",
            SHAPES, "    sh:or ( [ sh:class ppcb:DataProductBinding ]\n            [ sh:property [ sh:path ppcb:owningProcess ; sh:maxCount 0 ] ] ) ;\n", "",
            f"{SUITE}.OntologyRuleTests.test_the_class_table_has_a_line_for_every_property_and_is_the_one_of_the_sound_graph",
            "a property has no line in the class table"),
    Control("property-of-one-class-too-many", "The class table allows no class that no record shows",
            SHAPES, "    sh:or ( [ sh:class ppcb:DataProductBinding ]\n            [ sh:property [ sh:path ppcb:owningProcess",
            "    sh:or ( [ sh:class ppcb:DataProductBinding ] [ sh:class skos:Concept ]\n            [ sh:property [ sh:path ppcb:owningProcess",
            f"{SUITE}.OntologyRuleTests.test_the_class_table_has_a_line_for_every_property_and_is_the_one_of_the_sound_graph",
            "a class of the table that the sound graph does not show"),
    Control("link-to-a-record-of-any-class", "A produced product is a Data Product Binding, so the rules of gate 7 read it",
            SHAPES, "sh:path dsbp:produces ; sh:class ppcb:DataProductBinding ;", "sh:path dsbp:produces ;",
            f"{SUITE}.OntologyRuleTests.test_the_class_table_has_a_line_for_every_property_and_is_the_one_of_the_sound_graph",
            "a link has no class of the record it points at"),
    Control("retyped-record-accepted", "The shapes refuse a record that takes another class, except three changes that the list of records stops",
            SHAPES, "ppcs:PropertyBelongsToItsClass a sh:NodeShape ;\n", "ppcs:PropertyBelongsToItsClass a sh:NodeShape ; sh:deactivated true ;\n",
            f"{SUITE}.RetypedRecordTests.test_a_record_cannot_leave_the_rules_of_its_class_by_taking_another_class", "a record that took another class"),
    Control("record-list-not-asked", "The release build compares the records of the graph with the listed ones",
            RELEASE, '        "records": record_problems(graph),\n', '        "records": [],\n',
            f"{SUITE}.RetypedRecordTests.test_a_record_the_shapes_accept_under_another_class_stops_the_release", "no line about the records on: "),
    Control("record-classes-not-compared", "A listed record has exactly the listed classes",
            RELEASE, "if got[node] != expected[node]]", "if not got[node]]",
            f"{SUITE}.RetypedRecordTests.test_the_release_has_exactly_the_listed_records_with_the_listed_classes", "AssertionError: 0 != 1"),
    Control("record-that-is-gone-not-noticed", "Every listed record is in the release graph",
            RELEASE, 'for node in expected.keys() - got.keys()]', 'for node in ()]',
            f"{SUITE}.RetypedRecordTests.test_the_release_has_exactly_the_listed_records_with_the_listed_classes", "record is missing: "),
    Control("product-class-not-read-by-oxigraph", "Oxigraph and Relate place only Data Product Bindings",
            f"{SPARQL}/data_product_placements.rq", "  ?dp a ppcb:DataProductBinding ; ppcb:recordId ?data_product .\n", "  ?dp ppcb:recordId ?data_product .\n",
            broken("engines_agree", "a data product typed as an Option is produced and consumed"),
            "the queries on which Oxigraph and Relate differ on: a data product typed as an Option is produced and consumed"),
    deactivated("OneValueOneDatatypeOneSpelling", "A property no engine reads", "a record states a property no engine reads"),
    Control("person-written-in-any-spelling", "A person identifier has one spelling, so the Python rule and the graph engines read one person",
            SHAPES, r'    sh:property [ sh:path ppcb:principalPersonId ; sh:maxCount 1 ; sh:datatype xsd:string ; sh:pattern "^PER-[0-9]+$(?![\\s\\S])" ;',
            "    sh:property [ sh:path ppcb:principalPersonId ; sh:maxCount 1 ; sh:datatype xsd:string ;",
            broken("pyshacl", "a grant names its person in small letters"), "pyshacl on: a grant names its person in small letters"),
    Control("wildcard-channel-accepted", "A grant for every channel is refused, because only the Python rule reads a wildcard",
            SHAPES, r'    sh:property [ sh:path ppcb:channel ; sh:maxCount 1 ; sh:datatype xsd:string ; sh:pattern "^[a-z][a-z0-9_]*$(?![\\s\\S])" ;',
            "    sh:property [ sh:path ppcb:channel ; sh:maxCount 1 ; sh:datatype xsd:string ;",
            f"{SWEEP}.test_the_sampled_changes_are_refused_or_answered_alike", "only a stored-answer shape refuses the graph"),
    Control("second-revocation-instant-accepted", "A Release Authorization has at most one revocation recording instant",
            SHAPES, '    sh:property [ sh:path ppcb:revocationRecordedAtUtc ; sh:maxCount 1 ; sh:datatype xsd:dateTime ;\n'
                    '                  sh:message "A Release Authorization has at most one revocation recording instant." ] ;\n', "",
            broken("pyshacl", "a Release Authorization in force holds two revocation recording instants"),
            "pyshacl on: a Release Authorization in force holds two revocation recording instants"),
    Control("resolution-probe-without-a-native-identifier", "A resolution probe names exactly one native identifier",
            SHAPES, '    sh:property [ sh:path ppcb:nativeId ; sh:minCount 1 ; sh:maxCount 1 ; sh:datatype xsd:string ; sh:minLength 1 ;\n'
                    '                  sh:message "A resolution probe names exactly one native identifier." ] ;\n', "",
            broken("pyshacl", "a resolution probe names no native identifier"), "pyshacl on: a resolution probe names no native identifier"),
    Control("access-probe-without-a-person", "An access probe names exactly one person",
            SHAPES, '    sh:property [ sh:path ppcb:principalPersonId ; sh:minCount 1 ; sh:maxCount 1 ; sh:datatype xsd:string ; sh:minLength 1 ;\n'
                    '                  sh:message "An access probe names exactly one person." ] ;\n', "",
            broken("pyshacl", "an access probe names no person"), "pyshacl on: an access probe names no person"),
    Control("revision-ingested-before-its-delivery", "An Artifact Revision is ingested at or after its delivery",
            SHAPES, "sh:path ppcb:deliveredAtUtc ; sh:lessThanOrEquals ppcb:ingestedAtUtc ;", "sh:path ppcb:deliveredAtUtc ;",
            broken("pyshacl", "a revision is ingested before it is delivered"), "pyshacl on: a revision is ingested before it is delivered"),
    Control("conflict-needs-a-reference-in-the-shape", "A CONFLICT assertion counts in the shape of gate 5 whatever else it states",
            SHAPES, "              OPTIONAL { ?b ppcb:canonicalRef ?other }\n", "              ?b ppcb:canonicalRef ?other .\n",
            broken("pyshacl", "a conflicting assertion names no reference"), "pyshacl on: a conflicting assertion names no reference"),
    Control("dataset-identifier-in-any-letter-case", "A Dataset identifier is written in small letters",
            SHAPES, r'    sh:property [ sh:path ppcb:recordId ; sh:pattern "^[a-z][a-z0-9_]*$(?![\\s\\S])" ;',
            "    sh:property [ sh:path ppcb:recordId ;",
            broken("pyshacl", "a Dataset identifier is written in capital letters"),
            "pyshacl on: a Dataset identifier is written in capital letters"),
    # A stored answer is read by its class, so the probe holds the class of its answer.
    Control("identity-answer-of-any-class", "The answer of a resolution probe is an Identity Resolution, so its shapes read it",
            SHAPES, "sh:minCount 1 ; sh:maxCount 1 ; sh:class ppcb:IdentityResolution ;", "sh:minCount 1 ; sh:maxCount 1 ;",
            broken("pyshacl", "a stored identity answer has another class and merges a colliding tag"),
            "pyshacl on: a stored identity answer has another class and merges a colliding tag"),
    Control("access-answer-of-any-class", "The answer of an access probe is an Access Decision Record, so its shapes read it",
            SHAPES, "sh:minCount 1 ; sh:maxCount 1 ; sh:class ppcb:AccessDecisionRecord ;", "sh:minCount 1 ; sh:maxCount 1 ;",
            broken("pyshacl", "a stored access answer has another class and opens the hold-out data"),
            "pyshacl on: a stored access answer has another class and opens the hold-out data"),
    Control("unresolved-taken-as-a-reference", "The word UNRESOLVED is no canonical reference of a Crosswalk Assertion",
            SHAPES, 'sh:path ppcb:canonicalRef ; sh:maxCount 1 ; sh:datatype xsd:string ; sh:pattern "^ppc:',
            'sh:path ppcb:canonicalRef ; sh:maxCount 1 ; sh:datatype xsd:string ; sh:pattern "^UNRESOLVED$|^ppc:',
            broken("pyshacl", "an accepted assertion names the word UNRESOLVED as its reference"),
            "pyshacl on: an accepted assertion names the word UNRESOLVED as its reference"),
    Control("manifest-of-an-unsound-adapter", "The release build reports an incomplete adapter record and does not copy pins from it",
            RELEASE, "    if not unsound_adapter:\n        manifest = release_manifest(", "    if True:\n        manifest = release_manifest(",
            ADAPTER, "an unsound adapter record gives a manifest"),
    # The queries: the rows show both periods, and both engines read the same classes.
    Control("entry-shown-with-the-period-of-its-close", "The rows of gate 8 show the period of each entry",
            f"{SPARQL}/close_entries.rq", "  ?e ppcb:recordId ?entry ; ppcb:period ?entry_period ; ppcb:onBranch ?eb .\n",
            "  ?e ppcb:recordId ?entry ; ppcb:onBranch ?eb .\n  BIND(?close_period AS ?entry_period)\n",
            broken("oxigraph", "an entry of another period is in the close"),
            "Oxigraph, the queries whose rows changed on: an entry of another period is in the close"),
    Control("dataset-class-not-read-by-oxigraph", "Oxigraph and Relate read the same classes, so both leave out a probe whose Dataset is none",
            f"{SPARQL}/access_decisions.rq", "  ?ds a ppcb:Dataset .\n", "",
            broken("engines_agree", "the Dataset of a grant is typed as a Unit"),
            "the queries on which Oxigraph and Relate differ on: the Dataset of a grant is typed as a Unit"),
    # The record of the whole sweep.
    Control("sweep-record-of-another-relate-version", "The record of the whole sweep counts only for the pinned Relate version",
            "semantic/gates/v2/sweep_record.json", '"relate_version": "1.4.0"', '"relate_version": "1.3.9"',
            f"{SWEEP}.test_the_record_of_the_whole_sweep_is_of_the_present_rules", "('1.3.9', 'OBSERVED')"),
    Control("shape-changed-without-a-new-sweep", "A changed shape makes the record of the whole sweep stale",
            SHAPES, "# Every record: the four shapes that let the engines be compared\n",
            "# Every record: the four shapes that let the engines be compared.\n",
            f"{SWEEP}.test_the_record_of_the_whole_sweep_is_of_the_present_rules",
            "the whole sweep was recorded for another state of these inputs"),
)
CONTROLS = (*CONTROLS, *NEW_CONTROLS)


LIVE = "tests.test_wm2_03_relate_live.LiveRelateTests"
LIVE_SOUND = f"{LIVE}.test_2_relate_returns_the_recorded_rows_of_the_sound_graph"
LIVE_BROKEN = f"{LIVE}.test_3_relate_returns_the_recorded_rows_of_every_broken_gate"
ACCESS_CYPHER = "semantic/gates/v2/cypher/access_decisions.cypher"

LIVE_CONTROLS = (
    Control("live-deny-no-longer-wins", "Relate itself answers that a DENY wins over an ALLOW",
            ACCESS_CYPHER, "    WHEN allowed AND NOT denied\n", "    WHEN allowed\n", LIVE_SOUND,
            "Relate returns other rows than the recorded ones for: access_decisions"),
    Control("live-holdout-read-without-the-flag", "Relate itself keeps r25_holdout data closed without the flag",
            ACCESS_CYPHER,
            '      AND (ds.dataSplit IN ["development", "validation"] OR (ds.dataSplit = "r25_holdout" AND p.includeHoldout = true))\n',
            '      AND (ds.dataSplit IN ["development", "validation"] OR ds.dataSplit = "r25_holdout")\n', LIVE_SOUND,
            "Relate returns other rows than the recorded ones for: access_decisions"),
    Control("live-self-issued-release-clears-a-lot", "Relate itself answers that a requester cannot issue their own release",
            "semantic/gates/v2/cypher/lot_states.cypher", "      AND g.issuedBy <> g.requestedBy\n", "", LIVE_BROKEN,
            "broken_gate='the requester issues the Release Authorization'"),
    # The other three changes issue 266 names, on Relate itself.
    Control("live-same-as-injected", "Relate itself finds owl:sameAs in the release graph",
            SCENARIO, CANONICAL_BRANCH, SAME_AS, LIVE_SOUND, "Relate returns other rows than the recorded ones for: same_as_links"),
    Control("live-option-typed-as-instruction", "Relate itself shows an Option that is typed as an Instruction",
            SCENARIO, OPTION, OPTION_AS_INSTRUCTION, LIVE_SOUND, "Relate returns other rows than the recorded ones for: record_classes"),
    Control("live-quality-hold-cleared-without-a-release", "Relate itself shows a lot that is cleared with no release in force",
            SCENARIO, LOT_ON_HOLD, LOT_CLEARED, LIVE_SOUND, "Relate returns other rows than the recorded ones for: lot_states"),
    Control("live-colliding-tag-merged", "Relate itself leaves a native identifier with two accepted meanings UNRESOLVED",
            "semantic/gates/v2/cypher/resolutions.cypher", "    WHEN size(refs) = 1 AND NOT EXISTS {\n",
            "    WHEN size(refs) >= 1 AND NOT EXISTS {\n", LIVE_SOUND, "Relate returns other rows than the recorded ones for: resolutions"),
    # The guards that make Relate leave out the rows Oxigraph leaves out, and the reader of Relate's answers.
    Control("live-row-for-a-unit-without-a-code", "Relate itself returns no conversion row for a unit without a code",
            "semantic/gates/v2/cypher/unit_conversions.cypher",
            "WHERE o.recordId IS NOT NULL AND o.sourceValue IS NOT NULL AND u.unitCode IS NOT NULL AND k.factor IS NOT NULL\n"
            "  AND t.unitCode IS NOT NULL\n", "", LIVE_BROKEN, "broken_gate='a unit has no code'"),
    Control("live-row-for-a-probe-without-a-person", "Relate itself returns no access row for a probe that names no person",
            ACCESS_CYPHER, "WHERE p.recordId IS NOT NULL AND p.principalPersonId IS NOT NULL AND p.action IS NOT NULL",
            "WHERE p.recordId IS NOT NULL AND p.action IS NOT NULL", LIVE_BROKEN, "broken_gate='an access probe names no person'"),
    Control("live-row-for-a-probe-without-an-identifier", "Relate itself returns no resolution row for a probe that names no native identifier",
            "semantic/gates/v2/cypher/resolutions.cypher", " AND p.nativeId IS NOT NULL\n", "\n", LIVE_BROKEN,
            "broken_gate='a resolution probe names no native identifier'"),
    Control("live-same-as-list-not-unwound", "Relate itself returns one row for each owl:sameAs statement of a record",
            "semantic/gates/v2/cypher/same_as_links.cypher", "UNWIND s.owl_sameAs AS object\nRETURN s.iri AS subject, object\n",
            "RETURN s.iri AS subject, s.owl_sameAs AS object\n", LIVE_BROKEN,
            "broken_gate='owl:sameAs links a record to two things that are no records'"),
    Control("live-answer-cut-at-a-line-separator", "An answer of Relate is read one line at a time, and a line ends only at a line feed",
            RELEASE, '    for line in output.split("\\n"):\n', "    for line in output.splitlines():\n",
            f"{LIVE}.test_6_a_text_with_a_line_separator_comes_back_from_relate_whole",
            "the answer of Relate is cut at a line separator inside a text"),
)


def make_copy(target: Path, root: Path = ROOT) -> None:
    for name in COPIED:
        source, destination = root / name, target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, destination, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(source, destination)
    subprocess.run(["git", "init", "--quiet", str(target)], check=True, capture_output=True)


def run_all(controls=CONTROLS, root: Path = ROOT, evidence: Path | None = None) -> dict[str, str]:
    results = {}
    with tempfile.TemporaryDirectory(prefix="ppc-wm2-03-controls-") as tmp:
        copy = Path(tmp)
        make_copy(copy, root)
        for control in controls:
            results[control.name] = run_control(control, copy, evidence)
    return results


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    evidence = None
    live = "--live" in args
    args = [arg for arg in args if arg != "--live"]
    if args[:1] == ["--evidence"] and len(args) == 2:
        evidence = Path(args[1])
        evidence.mkdir(parents=True, exist_ok=True)
    elif args:
        print(__doc__, file=sys.stderr)
        return 2
    chosen = (*CONTROLS, *LIVE_CONTROLS) if live else CONTROLS
    results = run_all(controls=chosen, evidence=evidence)
    for control in chosen:
        problem = results[control.name]
        print(f"  {'FAIL' if problem else 'ok  '}  {control.name} · {control.claim}" + (f" · {problem}" if problem else ""))
    failed = sum(bool(problem) for problem in results.values())
    print(f"{len(results) - failed} of {len(results)} negative controls failed before the change was undone "
          "and passed after it.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
