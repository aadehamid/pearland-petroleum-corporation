# World Model v2 semantic release

This folder holds the published record of the World Model v2 semantic release (issue 266, `ADR-0097`, property `WM2-ONT-01`). A semantic release is the PPC bridge ontology, its shapes, the Crosswalk Assertions and the gate scenario, each with its SHA-256, and the graph they give together.

## The files

| File | What it holds | Who writes it |
|---|---|---|
| `semantic_release.json` | The manifest: the release version, the pinned upstream ontology release, the SHA-256 of every input and output, the engine versions and the result of each gate. | `scripts/build_semantic_release.py --write` |
| `loss_report.json` | What the property graph keeps of the RDF release graph, what it keeps only in a catalog, and what it does not carry. | `scripts/build_semantic_release.py --write` |
| `relate_evidence.json` | The rows Relate v1.4.0 returned for the 12 Cypher gate queries on the sound release graph. | `scripts/build_semantic_release.py --record-relate` |

The inputs are in other folders:

- `semantic/ontology/v2/ppc_bridge.ttl` is the bridge ontology.
- `semantic/shapes/v2/ppc_bridge.shacl.ttl` holds the shapes that `pyshacl` checks.
- `semantic/crosswalks/v2/crosswalk_assertions.yaml` holds the Crosswalk Assertion seeds.
- `semantic/gates/v2/` holds the gate scenario, the SPARQL and Cypher queries, the expected rows and `relate_broken_gates.json`.
- `semantic/adapters/v2/epm.adapter.json` pins the upstream release `downstream-ontology-1.0.1`.

## The gates

Eight release gates and one unit-conversion rule must pass before the build writes anything. Each is asked three ways:

1. `pyshacl` validates the release graph against the shapes.
2. Oxigraph answers the SPARQL queries.
3. Relate answers the Cypher queries on the property graph that the release graph is projected to.

The answers are compared with `semantic/gates/v2/expected_rows.json`. A person wrote those rows from the scenario. No program writes or changes them.

## Check the release

```
uv run --no-project --python 3.12 --with rdflib==7.6.0 --with pyshacl==0.40.2 --with pyoxigraph==0.5.14 \
  --with jsonschema --with referencing --with pyyaml --with deltalake --with pyarrow \
  python3 scripts/build_semantic_release.py --check
```

`scripts/check.sh` runs this command and then the tests in `tests/test_wm2_03_semantic_release.py` and `tests/test_wm2_03_mutation_controls.py`.

## Relate

Relate is a program outside the Python packages, and CI does not install it. CI reads two recorded runs in its place:

- `relate_evidence.json` for the sound release graph.
- `semantic/gates/v2/relate_broken_gates.json` for each of the 64 broken gates that the property graph can show.

Each record names the SHA-256 of the seed statements and of each Cypher query it was made from. If the scenario, a broken gate, the projection or a query changes, the record is stale and the tests fail until someone records a new run.

Where Relate v1.4.0 is installed, `scripts/check.sh` also runs `tests/test_wm2_03_relate_live.py`. That file asks Relate itself and compares its answers with both records. It also changes three Cypher rules, one at a time in a disposable copy, and requires Relate to give other answers each time.

## After a change

If you change the ontology, the shapes, the scenario, the Crosswalk Assertions, a query or the projection, do these steps on a machine with Relate v1.4.0. Use the same `uv run` options as above.

1. If the change is meant to change an answer, edit `semantic/gates/v2/expected_rows.json` by hand first.
2. Run `python3 scripts/build_semantic_release.py --record-relate`. It writes all three files in this folder, and it writes nothing if a gate finds something.
3. Run `python3 -m tests.test_wm2_03_relate_live --record`. It writes `semantic/gates/v2/relate_broken_gates.json`.
4. Run `scripts/check.sh`.

A change to the meaning of a term, a new upstream release or a new gate also needs a new `semantic_release_version` in `integration/v2/semantic_release.py`.
