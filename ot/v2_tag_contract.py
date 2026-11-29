#!/usr/bin/env python3
"""Refinery A v2 Observable OT Tag Contract Loader & E4 Checker (ADR-0070, ADR-0071).

Observable-only OT contract module: reads ONLY fixtures/golden/refinery_a_ot_tags_v2.yaml
and schemas/v2/ot_tags_v2.schema.json. Never accesses hidden realism priors or canonical truth.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import jsonschema
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]

SLICE1_OT_TAGS_V1_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_ot_tags.yaml"
SLICE1_OT_TAGS_V1_SHA256 = "80579952798a6103d3d74afcd873a24d1fb0e66aae91875a05bd68179c567cb4"

OT_TAGS_V2_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_ot_tags_v2.yaml"
OT_TAGS_V2_SCHEMA_PATH = REPO_ROOT / "schemas" / "v2" / "ot_tags_v2.schema.json"
DESIGN_BASIS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_design_basis.yaml"


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_slice1_ot_tags_v1_unchanged(path: Path = SLICE1_OT_TAGS_V1_PATH) -> str:
    digest = file_sha256(path)
    if digest != SLICE1_OT_TAGS_V1_SHA256:
        raise ValueError(
            f"Slice 1 v1 OT tag fixture mutated: expected {SLICE1_OT_TAGS_V1_SHA256}, got {digest}"
        )
    return digest


def load_observable_ot_tags_v2(
    path: Path = OT_TAGS_V2_PATH,
    schema_path: Path = OT_TAGS_V2_SCHEMA_PATH,
) -> dict[str, Any]:
    """Load and strictly validate the observable v2 OT tag contract (closed key list)."""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.validate(instance=data, schema=schema)
    return data


def evaluate_e4_alarm_priority_mix(ot_v2: dict[str, Any]) -> dict[str, Any]:
    """Check ADR-0071 E4 static configured alarm priority mix (LOW 80±5%, MEDIUM 15±5%, HIGH 5±2%)."""
    counts = {"LOW": 0, "MEDIUM": 0, "HIGH": 0}
    by_console: dict[str, int] = {}
    for tag in ot_v2.get("tags", []):
        for alm in tag.get("alarms", []):
            counts[alm["priority"]] += 1
            cid = alm["console_id"]
            by_console[cid] = by_console.get(cid, 0) + 1
    total = sum(counts.values())
    if total == 0:
        return {"total_alarms": 0, "passed": False, "counts": counts, "percentages": {}, "by_console": by_console}
    pcts = {k: round(100.0 * v / total, 2) for k, v in counts.items()}
    passed = (
        75.0 <= pcts["LOW"] <= 85.0
        and 10.0 <= pcts["MEDIUM"] <= 20.0
        and 3.0 <= pcts["HIGH"] <= 7.0
    )
    return {
        "total_alarms": total,
        "counts": counts,
        "percentages": pcts,
        "by_console": by_console,
        "e2_gated_consoles": [c for c, n in sorted(by_console.items()) if n >= 150],
        "passed": passed,
    }
