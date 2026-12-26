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
- `semantic/gates/v2/` holds the gate scenario, the SPARQL and Cypher queries, the expected rows, `relate_broken_gates.json` and `sweep_record.json`.
- `semantic/adapters/v2/epm.adapter.json` pins the upstream release `downstream-ontology-1.0.1`.

## The gates

Eight release gates and one unit-conversion rule must pass before the build writes anything. Each is asked three ways:

1. `pyshacl` validates the release graph against the shapes.
2. Oxigraph answers the SPARQL queries.
3. Relate answers the Cypher queries on the property graph that the release graph is projected to.

The answers are compared with `semantic/gates/v2/expected_rows.json`. The coding agent worked those rows out from the scenario and wrote them by hand. No program writes or changes them, and no person has checked them row by row. The file also lists the 150 records of the release graph. The coding agent printed that list from the graph once and compared it with the scenario, and no person has checked it.

The build also stops when the ontology, the shapes, the scenario or the release graph holds an `owl:imports` statement, and when the adapter record is no sound pin of the upstream release.

## One rule for all engines

The three engines and the Python rules of `WM2-02` read a value in different ways. Relate holds two values of one property as a list, compares an instant as text and holds no statement about a thing without a class. Those Python rules trim a name and fold its letter case, and the resolver of this ticket compares an identifier as written. So the release rests on one rule:

> On a graph that conforms to the shapes, `pyshacl`, Oxigraph, Relate and the Python rules give the same answers, and the property graph carries the whole graph. `pyshacl` refuses every other graph.

The stored answers have a rule of their own. They are computed from the statements, so the shapes compute them again. Each probe requires the class of its answer, because the shapes find an answer by its class. A test changes each of the 34 stored answers in seven ways, and `pyshacl` refuses all 238 graphs.

Four shapes that apply to every record carry most of the rule for all engines. Every subject is a record with a class and one identifier. An identifier names one record. A closed shape lists every property a record may state besides its class and its identifier. It lets a record link to several records, unless the shape of its class says otherwise. It allows every other value once and with one datatype, and a pattern gives the form of each of those values except a label. And a class table says which classes may state each property and which class each link points at. The rules of a gate find a record by its class, so without that table a record of another class could state the same properties and meet none of the rules. A test fails when a property has no line in the table. The shapes of the gates carry the rest of the rule. One refuses a capital letter in a Dataset identifier, because `access_decision` folds its letter case. Others refuse a grant, a lot, an assertion or a probe that leaves out a value the rules need.

The record of the sweep also gives every other class to a record of each pattern, where a pattern is a set of classes with the properties the record states and the properties that point to it. That is 925 changed graphs, and `pyshacl` refuses 922. The other three turn the Potential Exposure of the scenario into a concept or an Option, and the Ledger Entry that no Period Close includes into a Period Close. These records state nothing that belongs to their class alone, so the shapes accept them. The build stops on them because `expected_rows.json` also lists every record of the release graph with its classes, and a record that is missing, added or of another class is a finding.

A sweep tests the rule. It changes one statement of the stated graph at a time, in 9593 ways, and asks `pyshacl` about each changed graph. `pyshacl` refuses 6965 of them. On each of the other 2628 the Python rules, Oxigraph and Relate must agree, and they do. `semantic/gates/v2/sweep_record.json` is the record of that run. It names the SHA-256 of the ontology, of the shapes, of each query, of the Python rule modules and of the list of changes. The tests run a sample of 595 changes on every run and fail when the record is of another state of those files.

The sweep changes one statement at a time. It takes its values from the graph, from other spellings of them and from the word `UNRESOLVED`. It does not try two changes together, except for the changes of class above and the deliberate breaks in the tests.

## Check the release

```
uv run --no-project --python 3.12 --with rdflib==7.6.0 --with pyshacl==0.40.2 --with pyoxigraph==0.5.14 \
  --with jsonschema --with referencing --with pyyaml --with deltalake --with pyarrow \
  python3 scripts/build_semantic_release.py --check
```

`scripts/check.sh` runs this command and then the tests in `tests/test_wm2_03_semantic_release.py` and `tests/test_wm2_03_mutation_controls.py`.

## Relate

Relate is a program outside the Python packages, and CI does not install it. CI reads three recorded runs in its place:

- `relate_evidence.json` for the sound release graph.
- `semantic/gates/v2/relate_broken_gates.json` for each of the 90 broken gates that the property graph can show.
- `semantic/gates/v2/sweep_record.json` for the whole sweep.

Each of the first two names the SHA-256 of the seed statements and of each Cypher query it was made from. If the scenario, a broken gate, the projection or a query changes, the record is stale and the tests fail until someone records a new run. The sweep record is stale after a change to the ontology, the shapes, a query, the scenario, the Crosswalk Assertions or one of `integration/v2/semantic_release.py`, `crosswalks.py`, `authority.py` and `clocks.py`.

Where Relate v1.4.0 is installed, `scripts/check.sh` also runs `tests/test_wm2_03_relate_live.py`. That file asks Relate itself and compares its answers with both records. It runs the sample of the sweep with Relate. It also makes 12 changes to a Cypher rule, the scenario or the reader of Relate's answers, one at a time in a disposable copy, and requires a test that asks Relate to fail each time.

## After a change

If you change the ontology, the shapes, the scenario, the Crosswalk Assertions, a query or the projection, do these steps on a machine with Relate v1.4.0. Use the same `uv run` options as above.

1. If the change is meant to change an answer, edit `semantic/gates/v2/expected_rows.json` by hand first. A new record also needs a line in its list of records.
2. Run `python3 scripts/build_semantic_release.py --record-relate`. It writes all three files in this folder, and it writes nothing if a gate finds something.
3. Run `python3 -m tests.test_wm2_03_relate_live --record`. It writes `semantic/gates/v2/relate_broken_gates.json`.
4. Run `python3 -m tests.test_wm2_03_relate_live --sweep`. It takes about nine minutes on 24 processors. It writes `semantic/gates/v2/sweep_record.json` only when no two engines disagree, and it prints each disagreement otherwise. A disagreement means a shape is missing: tighten the shapes until `pyshacl` refuses that graph, or change the engines until they agree.
5. If the counts of the sweep changed, update `STATED_STATEMENTS`, `CHANGES_BY_KIND` and `SAMPLED_AND_ACCEPTED` in `tests/test_wm2_03_semantic_release.py`.
6. Run `scripts/check.sh`.

A change to `integration/v2/authority.py`, `clocks.py`, `crosswalks.py` or `semantic_release.py` that changes no answer still needs steps 4 and 6. The sweep compares those rules with the graph engines, and its record names the SHA-256 of each of the four files.

A change to the meaning of a term, a new upstream release or a new gate also needs a new `semantic_release_version` in `integration/v2/semantic_release.py`.
