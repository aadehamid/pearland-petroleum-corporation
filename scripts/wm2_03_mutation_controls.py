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

The controls in ``LIVE_CONTROLS`` change a Cypher rule and need Relate itself to notice,
through ``tests/test_wm2_03_relate_live.py``. They run only with ``--live``, on a machine
where the pinned Relate version is installed. CI does not install Relate and runs the others.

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
    Control("option-typed-as-instruction", "An Option typed as an Instruction fails gate 4",
            SCENARIO, '<option/OPT-0001> a ppcb:Option ;', '<option/OPT-0001> a ppcb:Option, ppcb:Instruction ;',
            PYSHACL, "Gate4OptionIsNoInstruction"),
    Control("quality-hold-cleared-without-a-release", "A passing Assay Result does not clear QUALITY_HOLD without a Release Authorization",
            SCENARIO, '<lot/LOT-44> a ppcb:Lot ; ppcb:recordId "LOT-44" ; ppcb:disposition "DISPATCH" ; ppcb:holdState "QUALITY_HOLD"',
            '<lot/LOT-44> a ppcb:Lot ; ppcb:recordId "LOT-44" ; ppcb:disposition "DISPATCH" ; ppcb:holdState "RELEASED"',
            PYSHACL, "Gate3ReleasedLotNeedsReleaseInForce"),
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
    Control("option-made-a-kind-of-decision", "An Option is disjoint with Instruction and Decision and is a kind of neither",
            ONTOLOGY, "    owl:disjointWith ppcb:Instruction, ppcb:Decision ;\n", "    rdfs:subClassOf ppcb:Decision ;\n",
            f"{SUITE}.OntologyRuleTests.test_an_option_is_neither_an_instruction_nor_a_decision", "Option is not disjoint with Instruction"),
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
