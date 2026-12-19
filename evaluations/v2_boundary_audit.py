#!/usr/bin/env python3
"""WM-1a Hidden Realism Priors Loader & v2 Observable Leak-Audit Boundary (ADR-0070, ADR-0071).

Lives in evaluations/ (never in runtime ot/ or integration/ pipelines); enforced mechanically
by both physical_graph.py and the AST import scan in tests/test_wm1a_v2_tag_contract.py.
Extends v1 FORBIDDEN_OBSERVABLE_MARKERS without modifying evaluations/world_export_bundle_v1.py.
"""
from __future__ import annotations

import json
import zlib
from collections import deque
from pathlib import Path
from typing import Any

import jsonschema
import yaml

from evaluations.world_export_bundle_v1 import (
    FORBIDDEN_OBSERVABLE_MARKERS,
    _MAX_DECOMPRESSED_BYTES,
    _decode_one_layer,
    _decompress_all_members,
    _text_views_from_bytes,
)

# Limit all admitted work, including partial fragments. A synthetic inventory
# fixture produces over 4,000 distinct small candidates from one ordinary field.
_MAX_SCAN_BUFFERS = 8192
_MAX_SCAN_BYTES = _MAX_DECOMPRESSED_BYTES
_MAX_LAYERS = 8

REPO_ROOT = Path(__file__).resolve().parents[1]
REALISM_PRIORS_V2_PATH = REPO_ROOT / "evaluation" / "hidden" / "refinery_a_realism_priors_v2.yaml"
REALISM_PRIORS_V2_SCHEMA_PATH = REPO_ROOT / "schemas" / "v2" / "realism_priors_v2.schema.json"

V2_EXTRA_FORBIDDEN_MARKERS: tuple[str, ...] = (
    "realism_prior",
    "refinery_a_realism_priors_v2",
    "hidden_canary",
    "white_noise_pct_span",
    "static_bias_pct_span",
    "stiction_s_pct",
    "stiction_j_pct",
    "PPC_HIDDEN_WM2_BLIND_EVAL_KEY_DO_NOT_EXPORT",
    "REAL_CEP_FCC",
    "SYNTHETIC_PPC_WM2",
)


def load_hidden_realism_priors_v2(
    path: Path = REALISM_PRIORS_V2_PATH,
    schema_path: Path = REALISM_PRIORS_V2_SCHEMA_PATH,
) -> dict[str, Any]:
    """Load and validate the hidden realism priors (never call from observable export builders)."""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.validate(instance=data, schema=schema)
    return data


def v2_forbidden_observable_markers(
    hidden_priors_path: Path = REALISM_PRIORS_V2_PATH,
) -> tuple[str, ...]:
    """Return v2 leak-audit marker tuple extending v1 markers without mutating v1 constants."""
    priors = load_hidden_realism_priors_v2(hidden_priors_path)
    canary = str(priors["hidden_canary"])
    return tuple(dict.fromkeys((*FORBIDDEN_OBSERVABLE_MARKERS, *V2_EXTRA_FORBIDDEN_MARKERS, canary)))


def _partial_outputs(buf: bytes) -> set[bytes]:
    """Identify speculative decompression fragments from the frozen v1 decoder.

    v1 marks even complete raw DEFLATE members speculative. A complete stream
    can contain binary rather than text, so check EOF before discounting it.
    """
    members, exceeded, clean = _decompress_all_members(buf)
    if exceeded or clean:
        return set()
    partial = {data for data, speculative in members if speculative}
    # An EOF proves only that member complete, never the remaining bytes.
    # v1 also marks a concatenation speculative if trailing data fails.
    for mode in (16 + zlib.MAX_WBITS, zlib.MAX_WBITS, -zlib.MAX_WBITS):
        complete = []
        remaining = _MAX_DECOMPRESSED_BYTES
        tail = buf
        while partial and tail and remaining:
            decoder = zlib.decompressobj(mode)
            try:
                member = decoder.decompress(tail, remaining)
            except zlib.error:
                break
            if not decoder.eof or decoder.unconsumed_tail:
                break
            if member:
                complete.append(member)
                partial.discard(member)
                remaining -= len(member)
            tail = decoder.unused_data
        if len(complete) > 1:
            partial.discard(b"".join(complete))
    return partial


def scan_observable_bytes_v2(
    raw: bytes | str,
    markers: tuple[str, ...] | None = None,
) -> list[str]:
    """Scan raw observable bytes across encodings/compression/Parquet for v2 forbidden markers."""
    active_markers = markers if markers is not None else v2_forbidden_observable_markers()
    root = raw.encode("utf-8") if isinstance(raw, str) else raw
    budget_error = "DECOMPRESSION_BUDGET_EXCEEDED_UNSCANNED"
    remaining = _MAX_SCAN_BYTES - len(root)
    if remaining < 0:
        return [budget_error]
    queue = deque([(root, False, 0)])
    # Partial recovery costs zero layers. Process it before the next complete
    # layer, and retain the shallowest visit for each validation mode.
    best = {(root, False): 0}
    admitted = 1
    hits: dict[str, None] = {}
    while queue:
        buf, speculative, depth = queue.popleft()
        if best[buf, speculative] < depth or (speculative and best.get((buf, False), depth + 1) <= depth):
            continue
        # Only decide after all shallower work, including sibling fragments,
        # has had a chance to reach these same bytes within the limit.
        if depth > _MAX_LAYERS:
            hits["DECODE_DEPTH_EXCEEDED_UNSCANNED"] = None
            continue
        views = _text_views_from_bytes(buf)
        for marker in active_markers:
            needle = marker.lower()
            if any(needle in view for view in views):
                hits[marker] = None
        children, exceeded, corrupt = _decode_one_layer(buf, speculative=speculative)
        if exceeded:
            return [budget_error, *hits]
        if corrupt:
            hits["DECOMPRESSION_ERROR_UNSCANNED"] = None
        # Failed inflate attempts on ordinary text may still produce bytes.
        # Scan them, but do not mistake each fragment for a complete layer.
        fragments = _partial_outputs(buf) if children else set()
        for child, child_spec in children:
            child_depth = depth if child_spec and child in fragments else depth + 1
            # A direct visit also checks corruption. The reverse is not true.
            if best.get((child, False), child_depth + 1) <= child_depth:
                continue
            if child_spec and best.get((child, True), child_depth + 1) <= child_depth:
                continue
            remaining -= len(child)
            admitted += 1
            if admitted > _MAX_SCAN_BUFFERS or remaining < 0:
                return [budget_error, *hits]
            best[child, child_spec] = child_depth
            enqueue = queue.appendleft if child_depth == depth else queue.append
            enqueue((child, child_spec, child_depth))
    return list(hits)
