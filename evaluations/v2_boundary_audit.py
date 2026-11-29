#!/usr/bin/env python3
"""WM-1a Hidden Realism Priors Loader & v2 Observable Leak-Audit Boundary (ADR-0070, ADR-0071).

Lives in evaluations/ (never in runtime ot/ or integration/ pipelines); enforced mechanically
by both physical_graph.py and the AST import scan in tests/test_wm1a_v2_tag_contract.py.
Extends v1 FORBIDDEN_OBSERVABLE_MARKERS without modifying evaluations/world_export_bundle_v1.py.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import yaml

from evaluations.world_export_bundle_v1 import (
    FORBIDDEN_OBSERVABLE_MARKERS,
    _decode_variants_for_scan,
)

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


def scan_observable_bytes_v2(
    raw: bytes | str,
    markers: tuple[str, ...] | None = None,
) -> list[str]:
    """Scan raw observable bytes across encodings/compression/Parquet for v2 forbidden markers."""
    active_markers = markers if markers is not None else v2_forbidden_observable_markers()
    views, budget_exceeded, corrupt_unscanned, depth_exceeded = _decode_variants_for_scan(raw)
    hits: list[str] = []
    if budget_exceeded:
        hits.append("DECOMPRESSION_BUDGET_EXCEEDED_UNSCANNED")
    if corrupt_unscanned:
        hits.append("DECOMPRESSION_ERROR_UNSCANNED")
    if depth_exceeded:
        hits.append("DECODE_DEPTH_EXCEEDED_UNSCANNED")
    for marker in active_markers:
        m_low = marker.lower()
        if any(m_low in v for v in views):
            hits.append(marker)
    return hits
