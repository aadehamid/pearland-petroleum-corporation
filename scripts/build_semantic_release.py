"""Build or check the World Model v2 semantic release (issue 266, ADR-0097, property WM2-ONT-01).

A semantic release is the bridge ontology, its shapes, the Crosswalk Assertions and the gate
scenario, with the SHA-256 of each and of the graph they give. The build asks the eight
release gates of three engines first and writes nothing when one of them finds something.
It also writes nothing when the ontology, the shapes, the scenario or the release graph holds
an ``owl:imports`` statement, or when the adapter record is no sound pin of the upstream
release (``semantic_release.adapter_problems``).

Usage: python3 scripts/build_semantic_release.py --write | --check | --record-relate
  --write          Ask every gate, then write semantic/release/v2/semantic_release.json and
                   loss_report.json. The Relate answers come from relate_evidence.json.
  --check          Build the same files in memory and compare them with the committed ones.
                   Where Relate of the pinned version is installed, also run the Cypher
                   queries on it and compare the answers with the recorded ones.
  --record-relate  Run the Cypher queries on Relate of the pinned version, write
                   relate_evidence.json, then do what --write does.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from integration.v2 import semantic_release as sr  # noqa: E402

FILES = (("manifest", sr.MANIFEST_PATH), ("loss_report", sr.LOSS_REPORT_PATH), ("relate_evidence", sr.RELATE_EVIDENCE_PATH))


def live_relate_problems(built: dict) -> list[str]:
    """Run the Cypher gates on Relate, when the pinned version is installed, and compare with the record."""
    binary = sr.relate_binary()
    if binary is None:
        print("note  Relate is not installed. The Cypher gates were read from the recorded run.")
        return []
    version = sr.relate_version(binary)
    if version != sr.RELATE_VERSION:
        print(f"note  Relate {version} is installed and the release pins {sr.RELATE_VERSION}. "
              "The Cypher gates were read from the recorded run.")
        return []
    live = sr.record_relate_evidence(binary, built["property_graph"])
    if live != built["relate_evidence"]:
        return ["Relate Cypher (live): the answers of this run are not the recorded answers"]
    print(f"ok    Relate {version} gave the recorded answers to {len(live['rows'])} Cypher queries.")
    return []


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args not in (["--write"], ["--check"], ["--record-relate"]):
        print(__doc__, file=sys.stderr)
        return 2
    mode = args[0]
    evidence = None
    if mode == "--record-relate":
        binary = sr.relate_binary()
        if binary is None:
            print("FAIL  Relate is not installed, so no run can be recorded.", file=sys.stderr)
            return 1
        evidence = sr.record_relate_evidence(binary, sr.project_lpg(sr.release_graph()))
    built = sr.build_release(evidence)
    failures = list(built["failures"])
    if mode == "--check":
        failures += live_relate_problems(built)
    if failures:
        for line in failures:
            print(f"FAIL  {line}", file=sys.stderr)
        print(f"{len(failures)} findings. No release file was written.", file=sys.stderr)
        return 1
    texts = {name: sr.json_text(built[name]) for name, _ in FILES}
    if mode == "--check":
        stale = [path for name, path in FILES if not path.is_file() or path.read_text(encoding="utf-8") != texts[name]]
        for path in stale:
            print(f"FAIL  {path.relative_to(ROOT)} is not what the build gives. Run --write and review the change.", file=sys.stderr)
        if stale:
            return 1
    else:
        sr.RELEASE_DIR.mkdir(parents=True, exist_ok=True)
        for name, path in FILES:
            if name == "relate_evidence" and mode == "--write":
                continue
            path.write_text(texts[name], encoding="utf-8")
    manifest = built["manifest"]
    print(f"ok    {manifest['semantic_release_id']}: {len(manifest['gates'])} gate groups pass in pyshacl, Oxigraph SPARQL "
          f"and Relate Cypher. Release graph {manifest['outputs']['release_graph']['sha256'][:12]}, "
          f"{manifest['outputs']['release_graph']['triples']} triples.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
