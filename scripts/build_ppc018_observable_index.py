#!/usr/bin/env python3
"""Deterministically build the observable-only PPC-018 catalog index for runtime API serving.

Keeps runtime `api/` cleanly separated from `generators/` (ADR-0057 / ADR-0060 physical_graph.py)
by materializing a compact, zero-hidden-truth, gzipped JSON index at:
  fixtures/golden/ppc018_observable_catalog_index.json.gz
"""
from __future__ import annotations

import gzip
import io
import json
from pathlib import Path
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from evaluations.wp7c_enterprise_apps_live_seed import scan_for_hidden_leaks
from generators.ppc018_corpus_catalog import build_corpus_catalog
from generators.ppc018_world_alignment import build_world_alignment_snapshot

DEFAULT_OUTPUT_PATH = REPO_ROOT / "fixtures" / "golden" / "ppc018_observable_catalog_index.json.gz"


def build_observable_catalog_index_payload() -> dict[str, Any]:
    snapshot = build_world_alignment_snapshot()
    built = build_corpus_catalog(snapshot)
    docs: list[dict[str, Any]] = []
    for raw_doc in built["observable_catalog"]["documents"]:
        doc = dict(raw_doc)
        doc["access_tier"] = "observable"
        docs.append(doc)

    payload: dict[str, Any] = {
        "schema_version": "ppc018.observable_catalog_index.v1",
        "provenance_class": "SYNTHETIC",
        "catalog_digest_sha256": str(built["catalog_digest_sha256"]),
        "document_count": len(docs),
        "documents": docs,
    }
    leaks = scan_for_hidden_leaks(payload)
    if leaks:
        raise RuntimeError(f"Forbidden hidden-truth token(s) in observable catalog index: {leaks[:5]}")
    return payload


def write_observable_catalog_index(output_path: Path = DEFAULT_OUTPUT_PATH) -> Path:
    payload = build_observable_catalog_index_payload()
    raw_json = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, compresslevel=9, mtime=0) as gz:
        gz.write(raw_json)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(buf.getvalue())
    return output_path


def main() -> int:
    out = write_observable_catalog_index()
    print(f"Wrote {out} ({out.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
