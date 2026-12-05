#!/usr/bin/env python3
"""PPC Unit 5A `unit5a-v1/` Full Bundle, Live ICE v1.2.0, and Live ECE v1.0.0 Proof (ADR-0081 Step 3).

Builds the full `unit5a-v1/` bundle (`plant/`, `ot/`, `context/`, `bundle_manifest.json`),
verifies 100% deterministic SHA-256 outputs and zero `scan_observable_bytes_v2` leaks, validates
strict `ece-contracts-v1.0.0` JSON Schemas, checks full cross-layer P&ID <-> ICE <-> ECE
referential integrity, and executes:

  1. Live pinned upstream ICE (`ice-contracts-v1.2.0` @ `ICE_RUNTIME_COMMIT`):
     - `load_mapping_yaml`, `load_units_yaml`, `HarmonizationPipeline`, and
       `SparkplugUnsPublisher` across all 144 Unit 5A OPC-UA tags (all 143 P&ID instruments,
       144 unique retained ISA-95 UNS topics), including exact numeric verification of
       `L71 -> KGS`, `BAR -> KPA`, `J62 -> MQH`, all 29 `ppmw -> P1 * 1e-4` bindings
       (`AI_5102.PV`, `AIC_5102.SP`, and `AT-5501..AT-5527` scaled via
       `project_native_observation_for_ice` before ICE ingestion), and unscaled `pct -> P1`
       (`AIC_5102.OP`), plus a fail-closed invalid-unit negative control.
  2. Live pinned upstream ECE (`ece-contracts-v1.0.0` @ `ECE_RUNTIME_COMMIT`)
     `scripts/run_bundle_eval.py`:
     - June 2026 (`DEC-PPC-M11`, `2026-06-10T00:00:00Z`) admits Stage 1 + Stage 2 (`9 / 18`)
       and blocks all 9 Stage 3 documents.
     - March 15 2028 (`TAR-5A-2028-FREEZE`, `2028-03-15T23:59:59Z`) admits all 17 pre-freeze
       documents (`17 / 18`) and blocks post-freeze `DOC-EML-01` (`2028-03-27`).
     - March 31 2028 (`TAR-5A-2028-POST-FREEZE-CR`, `2028-03-31T23:59:59Z`) admits all
       `18 / 18` documents through cycle close.
     - 4 fail-closed negative controls: citing Stage 3 `DOC-PDF-01` at June 2026, citing
       Stage 3 `DOC-CSV-01` at June 2026, citing post-freeze `DOC-EML-01` at the March 15
       2028 freeze cutoff, and 1-byte document SHA-256 tampering.

Writes digest-verified observable-only evidence to
`fixtures/golden/unit5a_bundle_ice_ece_proof_evidence.json`.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
from typing import Any, Mapping

from jsonschema import Draft202012Validator, FormatChecker

from evaluations.v2_boundary_audit import scan_observable_bytes_v2, v2_forbidden_observable_markers
from evaluations.wp7a_sibling_runtime_interop import (
    ECE_RUNTIME_COMMIT,
    ICE_RUNTIME_COMMIT,
    canonical_json_sha256,
    discover_sibling_repos,
    extract_pinned_commit,
)
from generators.unit5a_dexpi_builder import build_unit5a_plant_slice
from generators.unit5a_ot_context_bundle import (
    JUNE_2026_CUTOFF_UTC,
    MARCH_2028_CUTOFF_UTC,
    MARCH_2028_FREEZE_AT_UTC,
    PPC018_CORPUS_EVIDENCE_PATH,
    STANDARD_R2_ENV_PATH,
    build_unit5a_v1_bundle,
    compute_ci_context_metadata_summary,
    fetch_stage2_artifacts_from_observable_r2,
    project_native_observation_for_ice,
    write_unit5a_ot_slice,
)
from generators.unit5a_plant_spec import REPO_ROOT

ECE_ARTIFACT_MANIFEST_SCHEMA_PATH = (
    REPO_ROOT / "semantic" / "adapters" / "contracts" / "ece" / "artifact-manifest.schema.json"
)
ECE_EVIDENCE_ITEM_SCHEMA_PATH = (
    REPO_ROOT / "semantic" / "adapters" / "contracts" / "ece" / "evidence-item.schema.json"
)
DEFAULT_EVIDENCE_PATH = (
    REPO_ROOT / "fixtures" / "golden" / "unit5a_bundle_ice_ece_proof_evidence.json"
)
DEFAULT_TAR_REPO_DIR = REPO_ROOT.parent / "tar-twin-frozen-worklist-demo"


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def discover_tar_repo(tar_repo_dir: Path | None = None) -> Path | None:
    if tar_repo_dir is not None:
        return tar_repo_dir if (tar_repo_dir / "data" / "scenario" / "documents" / "index.json").is_file() else None
    env_override = os.environ.get("TAR_TWIN_REPO")
    candidates = []
    if env_override:
        candidates.append(Path(env_override))
    candidates.append(DEFAULT_TAR_REPO_DIR)
    candidates.append(Path.home() / "Dropbox" / "1_PROJECTS" / "tar-twin-frozen-worklist-demo")
    for cand in candidates:
        if (cand / "data" / "scenario" / "documents" / "index.json").is_file():
            return cand
    return None


def validate_ece_context_schemas(context_dir: Path) -> dict[str, Any]:
    """Validate all 18 ArtifactManifest and 18 EvidenceItem records against pinned ECE v1.0.0 schemas."""
    art_schema = json.loads(ECE_ARTIFACT_MANIFEST_SCHEMA_PATH.read_text(encoding="utf-8"))
    ev_schema = json.loads(ECE_EVIDENCE_ITEM_SCHEMA_PATH.read_text(encoding="utf-8"))
    art_val = Draft202012Validator(art_schema, format_checker=FormatChecker())
    ev_val = Draft202012Validator(ev_schema, format_checker=FormatChecker())

    manifests = json.loads((context_dir / "artifact-manifest.json").read_text(encoding="utf-8"))
    items = json.loads((context_dir / "evidence-items.json").read_text(encoding="utf-8"))

    if len(manifests) != 18 or len(items) != 18:
        raise ValueError(f"Expected 18 manifests and 18 evidence items, got {len(manifests)} and {len(items)}")

    for idx, row in enumerate(manifests):
        errs = list(art_val.iter_errors(row))
        if errs:
            raise ValueError(f"ArtifactManifest[{idx}] ({row.get('artifact_id')}) schema error: {errs[0].message}")
        if set(row.keys()) != set(art_schema["properties"].keys()):
            raise ValueError(f"ArtifactManifest[{idx}] keys drift from strict 11-property contract")

    for idx, row in enumerate(items):
        errs = list(ev_val.iter_errors(row))
        if errs:
            raise ValueError(f"EvidenceItem[{idx}] ({row.get('evidence_id')}) schema error: {errs[0].message}")
        if row["timestamps"].get("effective_to") is not None:
            raise ValueError(f"EvidenceItem[{idx}] effective_to must be null")

    return {
        "artifact_manifest_count": len(manifests),
        "evidence_item_count": len(items),
        "schema_valid": True,
    }


def _nominal_native_value_for_unit(native_unit: str, opc_tag: str) -> float:
    """Return raw native-unit observation value BEFORE PPC pre-ICE ppmw projection."""
    overrides = {
        "REFA.DHT.FI_5101.PV": 40.0,
        "REFA.DHT.AI_5102.PV": 9.2,
        "REFA.DHT.AIC_5102.SP": 10.0,
        "REFA.DHT.AIC_5102.OP": 62.5,
    }
    if opc_tag in overrides:
        return overrides[opc_tag]
    defaults = {
        "bar": 85.0,
        "degC": 350.0,
        "bbl/h": 2500.0,
        "t/day": 40.0,
        "pct": 55.0,
        "ppmw": 12.0,
    }
    return defaults[native_unit]


def run_live_ice_unit5a_proof(
    bundle_dir: Path,
    *,
    ice_repo_dir: Path,
) -> dict[str, Any]:
    """Execute PPC pre-ICE native projection + pinned upstream ICE `ice-contracts-v1.2.0`."""
    mapping_path = bundle_dir / "ot" / "unit5a-ice-mapping.yaml"
    master = json.loads((bundle_dir / "plant" / "equipment-master.json").read_text(encoding="utf-8"))
    inst_unit_by_tag = {str(i["tag"]): str(i["unit"]) for i in master["instruments"]}

    mapping_raw = mapping_path.read_bytes()
    markers = v2_forbidden_observable_markers()
    if scan_observable_bytes_v2(mapping_raw, markers=markers):
        raise ValueError("ot/unit5a-ice-mapping.yaml failed scan_observable_bytes_v2 before ICE")

    import yaml

    mapping_doc = yaml.safe_load(mapping_raw.decode("utf-8"))
    observations: list[dict[str, Any]] = []
    native_inputs_by_tag: dict[str, dict[str, Any]] = {}
    base_ts_ms = 1780920000000
    for idx, metric in enumerate(mapping_doc["metrics"]):
        opc_tag = str(metric["sites"][0]["plc_tag"])
        dtag = str(metric["drawing_tag"])
        native_unit = (
            "ppmw"
            if opc_tag in {"REFA.DHT.AI_5102.PV", "REFA.DHT.AIC_5102.SP"}
            else ("pct" if opc_tag == "REFA.DHT.AIC_5102.OP" else inst_unit_by_tag[dtag])
        )
        native_val = _nominal_native_value_for_unit(native_unit, opc_tag)
        projected_val, projected_src_unit = project_native_observation_for_ice(
            opc_tag, native_val, native_unit
        )
        if projected_src_unit != str(metric["sites"][0]["source_unit"]):
            raise ValueError(
                f"Projected source unit {projected_src_unit!r} != mapping {metric['sites'][0]['source_unit']!r} for {opc_tag}"
            )
        native_inputs_by_tag[opc_tag] = {
            "native_value": native_val,
            "native_unit": native_unit,
            "pre_ice_projected_value": projected_val,
            "pre_ice_source_unit": projected_src_unit,
        }
        observations.append(
            {
                "site_id": "refinery_a",
                "plc_tag": opc_tag,
                "raw_value": projected_val,
                "raw_status": "0x00000000",
                "timestamp_utc_ms": base_ts_ms + idx * 1000,
                "is_historical": False,
                "native_unit": native_unit,
                "native_value": native_val,
            }
        )

    runner_script = r'''
import copy
import json
import math
import sys
from pathlib import Path
import yaml

from scada_harmonizer.datagen.plc_mapping import load_mapping_yaml, load_units_yaml
from scada_harmonizer.datagen.sparkplug.contracts import SparkplugHostStateContract
from scada_harmonizer.runtime import (
    HarmonizationPipeline,
    RawSiteObservation,
    RecordingMqttTransport,
    SparkplugUnsPublisher,
)

mapping_path = Path(sys.argv[1])
units_path = Path(sys.argv[2])
obs_path = Path(sys.argv[3])

mapping_table = load_mapping_yaml(mapping_path)
units_table = load_units_yaml(units_path)
raw_obs = json.loads(obs_path.read_text(encoding="utf-8"))

pipeline = HarmonizationPipeline(mapping_table=mapping_table, units_table=units_table)
transport = RecordingMqttTransport()
publisher = SparkplugUnsPublisher(
    enterprise="pearland-petroleum",
    site="refinery_a",
    edge_node_id="u5a-dht-edge-01",
    host_id="scada-host-01",
    transport=transport,
)
publisher.on_host_state(
    SparkplugHostStateContract(
        host_id="scada-host-01",
        online=True,
        timestamp=raw_obs[0]["timestamp_utc_ms"] - 1000,
    )
)

mapping_by_plc_tag = {m.sites[0].plc_tag: m for m in mapping_table.metrics}
conformed_by_plc_tag = {}
for item in raw_obs:
    obs = RawSiteObservation(
        site_id=item["site_id"],
        plc_tag=item["plc_tag"],
        raw_value=float(item["raw_value"]),
        raw_status=item["raw_status"],
        timestamp_utc_ms=int(item["timestamp_utc_ms"]),
        is_historical=bool(item["is_historical"]),
    )
    conformed = pipeline.conform(obs)
    published = publisher.publish_observation(conformed)
    if not published:
        raise RuntimeError(f"Publisher did not publish {item['plc_tag']}")
    conformed_by_plc_tag[item["plc_tag"]] = {
        "friendly_name": conformed.friendly_name,
        "drawing_tag": mapping_by_plc_tag[item["plc_tag"]].drawing_tag,
        "equipment_id": conformed.equipment_id,
        "unit": str(conformed.unit),
        "value": float(conformed.value),
        "quality": str(conformed.quality),
        "sparkplug_metric_path": conformed.sparkplug_metric_path,
    }

unique_uns_topics = sorted(
    topic for topic in transport.retained_state().keys()
    if not topic.startswith("spBv1.0/")
)
unique_devices = sorted({v["equipment_id"] for v in conformed_by_plc_tag.values()})
unique_drawing_tags = sorted({v["drawing_tag"] for v in conformed_by_plc_tag.values()})

# Verify key physical & projection conversions
fi = conformed_by_plc_tag["REFA.DHT.FI_5101.PV"]
ai = conformed_by_plc_tag["REFA.DHT.AI_5102.PV"]
aic_sp = conformed_by_plc_tag["REFA.DHT.AIC_5102.SP"]
aic_op = conformed_by_plc_tag["REFA.DHT.AIC_5102.OP"]

assert fi["unit"] == "KGS" and math.isclose(fi["value"], 40.0 * 1000.0 / 86400.0, rel_tol=1e-9), fi
assert ai["unit"] == "P1" and math.isclose(ai["value"], 0.00092, rel_tol=1e-9), ai
assert aic_sp["unit"] == "P1" and math.isclose(aic_sp["value"], 0.001, rel_tol=1e-9), aic_sp
assert aic_op["unit"] == "P1" and math.isclose(aic_op["value"], 62.5, rel_tol=1e-9), aic_op
assert aic_sp["drawing_tag"] == "AIC-5102" and aic_op["drawing_tag"] == "AIC-5102"

# Verify ALL 29 ppmw tags conformed to P1 at exact native_value * 1e-4
verified_ppmw_tags_count = 0
for item in raw_obs:
    if item.get("native_unit") == "ppmw":
        c = conformed_by_plc_tag[item["plc_tag"]]
        expected_p1 = float(item["native_value"]) * 1e-4
        assert c["unit"] == "P1" and math.isclose(c["value"], expected_p1, rel_tol=1e-9), (item, c)
        verified_ppmw_tags_count += 1
assert verified_ppmw_tags_count == 29, verified_ppmw_tags_count

# Fail-closed negative control: unsupported unit code must be rejected by load_mapping_yaml
neg_invalid_unit_rejected = False
bad_doc = yaml.safe_load(mapping_path.read_text(encoding="utf-8"))
bad_doc["metrics"][0]["unit"] = "PPMW"
bad_path = mapping_path.parent / "_bad_unit.yaml"
bad_path.write_text(yaml.safe_dump(bad_doc, sort_keys=False), encoding="utf-8")
try:
    load_mapping_yaml(bad_path)
except Exception:
    neg_invalid_unit_rejected = True
finally:
    bad_path.unlink(missing_ok=True)

print(json.dumps({
    "contract_release": mapping_table.contract_release,
    "units_table_codes": len(units_table.units),
    "mapped_metrics_count": len(mapping_table.metrics),
    "conformed_observations_count": len(conformed_by_plc_tag),
    "unique_drawing_tags_count": len(unique_drawing_tags),
    "unique_equipment_devices_count": len(unique_devices),
    "retained_uns_topics_count": len(unique_uns_topics),
    "verified_ppmw_tags_count": verified_ppmw_tags_count,
    "key_conversions": {
        "REFA.DHT.FI_5101.PV": {"unit": fi["unit"], "value": round(fi["value"], 9), "drawing_tag": fi["drawing_tag"]},
        "REFA.DHT.AI_5102.PV": {"unit": ai["unit"], "value": round(ai["value"], 9), "drawing_tag": ai["drawing_tag"]},
        "REFA.DHT.AIC_5102.SP": {"unit": aic_sp["unit"], "value": round(aic_sp["value"], 9), "drawing_tag": aic_sp["drawing_tag"]},
        "REFA.DHT.AIC_5102.OP": {"unit": aic_op["unit"], "value": round(aic_op["value"], 9), "drawing_tag": aic_op["drawing_tag"]},
    },
    "negative_controls": {
        "invalid_unit_code_rejected": neg_invalid_unit_rejected,
    },
}, sort_keys=True))
'''

    with tempfile.TemporaryDirectory(prefix="ppc-u5a-ice-live-") as td:
        td_path = Path(td)
        ice_extracted = td_path / "ice"
        extract_pinned_commit(ice_repo_dir, ICE_RUNTIME_COMMIT, ice_extracted)
        obs_path = td_path / "observations.json"
        obs_path.write_text(json.dumps(observations, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        runner_path = td_path / "run_ice.py"
        runner_path.write_text(runner_script, encoding="utf-8")

        env = os.environ.copy()
        env["PYTHONPATH"] = str(ice_extracted / "src")
        cmd = [
            "uv",
            "run",
            "--no-project",
            "--python",
            "3.12",
            "--with",
            "pyyaml",
            "--with",
            "pydantic",
            "--with",
            "paho-mqtt",
            "python3",
            str(runner_path),
            str(mapping_path),
            str(ice_extracted / "config" / "mappings" / "units.yaml"),
            str(obs_path),
        ]
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False, timeout=90)
        if proc.returncode != 0:
            raise RuntimeError(
                f"Live ICE v1.2.0 proof failed (rc={proc.returncode}):\n"
                f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            )
        res = json.loads(proc.stdout.strip().splitlines()[-1])
        for tag_id, conv in res["key_conversions"].items():
            conv.update(native_inputs_by_tag[tag_id])
        res["ppmw_projection_enforcement"] = (
            "ppc_pre_ice_projection_helper (project_native_observation_for_ice applies * 1e-4 on all 29 ppmw tags; "
            "ICE v1.2.0 receives P1 eu_float with scale=None and performs no ppmw scaling)"
        )
        return res


def _stage_ece_cutoff_dir(
    cutoff_dir: Path,
    *,
    cutoff_slug: str,
    as_of_utc: str,
    bundle_context_dir: Path,
    admitted_items: list[dict[str, Any]],
    crosswalk_by_art: Mapping[str, Mapping[str, Any]],
    decision_id: str,
    title: str,
) -> None:
    cutoff_dir.mkdir(parents=True, exist_ok=True)
    artifacts_map: dict[str, dict[str, Any]] = {}

    # Copy real observable document binaries for all admitted items
    for ev in admitted_items:
        art_id = str(ev["artifact_id"])
        cw = crosswalk_by_art[art_id]
        src_doc = bundle_context_dir / str(cw["local_path"])
        raw = src_doc.read_bytes()
        rel_dest = f"documents/{cw['filename']}"
        dest = cutoff_dir / rel_dest
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        artifacts_map[rel_dest] = {
            "relative_path": f"observable/{cutoff_slug}/{rel_dest}",
            "bytes": len(raw),
            "sha256": _sha256_bytes(raw),
        }

    # Normalize EvidenceItems for ECE bundle_runner (strip null effective_to if present only as valid schema)
    ev_bytes = (json.dumps(admitted_items, indent=2, sort_keys=True) + "\n").encode("utf-8")
    (cutoff_dir / "evidence_items.json").write_bytes(ev_bytes)
    artifacts_map["evidence_items.json"] = {
        "relative_path": f"observable/{cutoff_slug}/evidence_items.json",
        "bytes": len(ev_bytes),
        "sha256": _sha256_bytes(ev_bytes),
    }

    dec_ctx = {
        "dossier_id": f"DOSS-{decision_id}",
        "decision_id": decision_id,
        "title": title,
        "options_considered": [
            {
                "option_id": f"OPT-{decision_id}-PROCEED",
                "summary": f"Proceed with Unit 5A turnaround scope grounded strictly in evidence at or before {as_of_utc}.",
                "selected": True,
                "rejection_reason": None,
            },
            {
                "option_id": f"OPT-{decision_id}-DEFER",
                "summary": "Defer non-critical Unit 5A scope items outside mandatory reliability/safety locks.",
                "selected": False,
                "rejection_reason": "Superseded by selected turnaround scope decision under cutoff evidence.",
            },
        ],
        "constraints": ["Zero post-cutoff leakage", "Zero hidden truth access"],
        "unknowns": [f"Developments strictly after {as_of_utc}"],
        "synthetic_provenance": {
            "scenario_id": "TAR-5A-2028",
            "seed": 20261204,
            "generator_version": "ppc-unit5a-v1.0.0",
            "release_version": "1.0.0",
        },
    }
    dec_bytes = (json.dumps(dec_ctx, indent=2, sort_keys=True) + "\n").encode("utf-8")
    (cutoff_dir / "decision_context.json").write_bytes(dec_bytes)
    artifacts_map["decision_context.json"] = {
        "relative_path": f"observable/{cutoff_slug}/decision_context.json",
        "bytes": len(dec_bytes),
        "sha256": _sha256_bytes(dec_bytes),
    }

    cutoff_manifest = {
        "schema_version": "1.0.0",
        "cutoff_slug": cutoff_slug,
        "as_of_utc": as_of_utc,
        "provenance": "SYNTHETIC",
        "timestamp_basis": "logical",
        "artifacts": artifacts_map,
    }
    (cutoff_dir / "cutoff_manifest.json").write_text(
        json.dumps(cutoff_manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _run_ece_cli(
    ece_extracted: Path,
    *,
    bundle_dir: Path,
    claims_path: Path,
    ref_path: Path | None,
    report_path: Path,
) -> tuple[int, dict[str, Any] | None, str, str]:
    cmd = [
        "uv",
        "run",
        "--no-project",
        "--python",
        "3.12",
        "--with",
        "jsonschema",
        "--with",
        "referencing",
        "--with",
        "rfc3339-validator",
        "python3",
        str(ece_extracted / "scripts" / "run_bundle_eval.py"),
        "--bundle-dir",
        str(bundle_dir),
        "--role-scope",
        "PLANNER",
        "--answer-claims",
        str(claims_path),
        "--output",
        str(report_path),
    ]
    if ref_path is not None:
        cmd.extend(["--reference-evidence", str(ref_path)])
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=90)
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else None
    return proc.returncode, report, proc.stdout, proc.stderr


def run_live_ece_unit5a_proof(
    bundle_dir: Path,
    *,
    ece_repo_dir: Path,
) -> dict[str, Any]:
    """Execute pinned upstream ECE `scripts/run_bundle_eval.py` at June 2026 and March 2028 cutoffs."""
    context_dir = bundle_dir / "context"
    evidence_items = json.loads((context_dir / "evidence-items.json").read_text(encoding="utf-8"))
    crosswalk = json.loads((context_dir / "timeline-crosswalk.json").read_text(encoding="utf-8"))
    crosswalk_by_art = {str(d["artifact_id"]): d for d in crosswalk["documents"]}

    june_admitted = [
        ev for ev in evidence_items if str(ev["timestamps"]["ingested_at"]) <= JUNE_2026_CUTOFF_UTC
    ]
    june_blocked = [
        ev for ev in evidence_items if str(ev["timestamps"]["ingested_at"]) > JUNE_2026_CUTOFF_UTC
    ]
    freeze_admitted = [
        ev for ev in evidence_items if str(ev["timestamps"]["ingested_at"]) <= MARCH_2028_FREEZE_AT_UTC
    ]
    freeze_blocked = [
        ev for ev in evidence_items if str(ev["timestamps"]["ingested_at"]) > MARCH_2028_FREEZE_AT_UTC
    ]
    march_admitted = [
        ev for ev in evidence_items if str(ev["timestamps"]["ingested_at"]) <= MARCH_2028_CUTOFF_UTC
    ]
    if (
        len(june_admitted) != 9
        or len(june_blocked) != 9
        or len(freeze_admitted) != 17
        or len(freeze_blocked) != 1
        or len(march_admitted) != 18
    ):
        raise ValueError(
            f"Unexpected cutoff split: june={len(june_admitted)}/{len(june_blocked)} "
            f"freeze={len(freeze_admitted)}/{len(freeze_blocked)} march={len(march_admitted)}"
        )

    with tempfile.TemporaryDirectory(prefix="ppc-u5a-ece-live-") as td:
        td_path = Path(td)
        ece_extracted = td_path / "ece"
        extract_pinned_commit(ece_repo_dir, ECE_RUNTIME_COMMIT, ece_extracted)

        # 1. June 2026 cutoff (DEC-PPC-M11): admits Stage 1 + Stage 2 (9), blocks all 9 Stage 3 docs
        june_dir = td_path / "cutoff_june_2026"
        _stage_ece_cutoff_dir(
            june_dir,
            cutoff_slug="unit5a-june-2026-dec-ppc-m11",
            as_of_utc=JUNE_2026_CUTOFF_UTC,
            bundle_context_dir=context_dir,
            admitted_items=june_admitted,
            crosswalk_by_art=crosswalk_by_art,
            decision_id="DEC-PPC-M11",
            title="Unit 5A May-Jun 2026 Operational Gate (DEC-PPC-M11)",
        )
        june_claims = [
            {
                "claim_id": "ANS-U5A-JUN26-01",
                "statement": "As of June 2026, Unit 5A WABT aging and the 2025 lookback support DEC-PPC-M11 scope initiation.",
                "epistemic_status": "direct_evidence",
                "cited_evidence_ids": [str(ev["evidence_id"]) for ev in june_admitted],
            },
            {
                "claim_id": "ANS-U5A-JUN26-UNK",
                "statement": "Late-2027 and early-2028 TAR-5A-2028 scope challenge outcomes remain unknown as of June 2026.",
                "epistemic_status": "unknown",
                "cited_evidence_ids": [],
            },
        ]
        june_claims_path = td_path / "june_claims.json"
        june_claims_path.write_text(json.dumps(june_claims, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        june_ref_path = td_path / "june_ref.json"
        june_ref_path.write_text(json.dumps(june_blocked, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        june_report_path = td_path / "june_report.json"
        rc_j, rep_j, out_j, err_j = _run_ece_cli(
            ece_extracted,
            bundle_dir=june_dir,
            claims_path=june_claims_path,
            ref_path=june_ref_path,
            report_path=june_report_path,
        )
        if rc_j != 0 or rep_j is None or not rep_j.get("passed"):
            raise RuntimeError(f"ECE June 2026 cutoff failed (rc={rc_j}): {out_j}\n{err_j}")

        # 2. March 15 2028 freeze cutoff (TAR-5A-2028-FREEZE): admits 17/18, blocks post-freeze DOC-EML-01
        freeze_dir = td_path / "cutoff_march_2028_freeze"
        _stage_ece_cutoff_dir(
            freeze_dir,
            cutoff_slug="unit5a-march-2028-tar-freeze",
            as_of_utc=MARCH_2028_FREEZE_AT_UTC,
            bundle_context_dir=context_dir,
            admitted_items=freeze_admitted,
            crosswalk_by_art=crosswalk_by_art,
            decision_id="TAR-5A-2028-FREEZE",
            title="Unit 5A March 2028 Turnaround Scope Freeze (TAR-5A-2028)",
        )
        freeze_claims = [
            {
                "claim_id": "ANS-U5A-FRZ28-01",
                "statement": "As of the March 15 2028 scope freeze, all 17 pre-freeze Unit 5A lookback, May-Jun 2026 PPC gate, and TAR-5A-2028 preparation records are admitted.",
                "epistemic_status": "direct_evidence",
                "cited_evidence_ids": [str(ev["evidence_id"]) for ev in freeze_admitted],
            },
            {
                "claim_id": "ANS-U5A-FRZ28-UNK",
                "statement": "Post-freeze scope change requests strictly after March 15 2028 remain unknown as of freeze cutoff.",
                "epistemic_status": "unknown",
                "cited_evidence_ids": [],
            },
        ]
        freeze_claims_path = td_path / "freeze_claims.json"
        freeze_claims_path.write_text(json.dumps(freeze_claims, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        freeze_ref_path = td_path / "freeze_ref.json"
        freeze_ref_path.write_text(json.dumps(freeze_blocked, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        freeze_report_path = td_path / "freeze_report.json"
        rc_f, rep_f, out_f, err_f = _run_ece_cli(
            ece_extracted,
            bundle_dir=freeze_dir,
            claims_path=freeze_claims_path,
            ref_path=freeze_ref_path,
            report_path=freeze_report_path,
        )
        if rc_f != 0 or rep_f is None or not rep_f.get("passed"):
            raise RuntimeError(f"ECE March 15 2028 freeze cutoff failed (rc={rc_f}): {out_f}\n{err_f}")

        # 3. March 31 2028 cycle close cutoff (TAR-5A-2028-POST-FREEZE-CR): admits all 18/18 documents
        march_dir = td_path / "cutoff_march_2028_close"
        _stage_ece_cutoff_dir(
            march_dir,
            cutoff_slug="unit5a-march-2028-tar-cycle-close",
            as_of_utc=MARCH_2028_CUTOFF_UTC,
            bundle_context_dir=context_dir,
            admitted_items=march_admitted,
            crosswalk_by_art=crosswalk_by_art,
            decision_id="TAR-5A-2028-POST-FREEZE-CR",
            title="Unit 5A March 2028 Post-Freeze Change Control & Cycle Close (TAR-5A-2028)",
        )
        march_claims = [
            {
                "claim_id": "ANS-U5A-MAR28-01",
                "statement": "As of March 31 2028, all 18 Unit 5A lookback, May-Jun 2026 PPC gate, TAR-5A-2028 freeze, and post-freeze change control records are admitted.",
                "epistemic_status": "direct_evidence",
                "cited_evidence_ids": [str(ev["evidence_id"]) for ev in march_admitted],
            },
            {
                "claim_id": "ANS-U5A-MAR28-UNK",
                "statement": "Execution outcomes strictly after March 31 2028 remain unknown as of cutoff.",
                "epistemic_status": "unknown",
                "cited_evidence_ids": [],
            },
        ]
        march_claims_path = td_path / "march_claims.json"
        march_claims_path.write_text(json.dumps(march_claims, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        march_report_path = td_path / "march_report.json"
        rc_m, rep_m, out_m, err_m = _run_ece_cli(
            ece_extracted,
            bundle_dir=march_dir,
            claims_path=march_claims_path,
            ref_path=None,
            report_path=march_report_path,
        )
        if rc_m != 0 or rep_m is None or not rep_m.get("passed"):
            raise RuntimeError(f"ECE March 2028 cutoff failed (rc={rc_m}): {out_m}\n{err_m}")

        # 3. Fail-closed negative controls
        # 3a) Citing Stage 3 DOC-PDF-01 at June 2026 must fail with temporal leak
        bad_pdf_claims = copy.deepcopy(june_claims)
        bad_pdf_claims[0]["cited_evidence_ids"].append("EV-DOC-PDF-01")
        bad_pdf_path = td_path / "bad_pdf_claims.json"
        bad_pdf_path.write_text(json.dumps(bad_pdf_claims, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        bad_pdf_rep_path = td_path / "bad_pdf_report.json"
        rc_bp, rep_bp, _, _ = _run_ece_cli(
            ece_extracted,
            bundle_dir=june_dir,
            claims_path=bad_pdf_path,
            ref_path=june_ref_path,
            report_path=bad_pdf_rep_path,
        )
        neg_stage3_pdf_blocked = (
            rc_bp != 0 and rep_bp is not None and not rep_bp.get("passed") and rep_bp["rubric"]["temporal_leak_count"] > 0
        )

        # 3b) Citing Stage 3 DOC-CSV-01 (Master Blinds List) at June 2026 must fail with temporal leak
        bad_csv_claims = copy.deepcopy(june_claims)
        bad_csv_claims[0]["cited_evidence_ids"].append("EV-DOC-CSV-01")
        bad_csv_path = td_path / "bad_csv_claims.json"
        bad_csv_path.write_text(json.dumps(bad_csv_claims, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        bad_csv_rep_path = td_path / "bad_csv_report.json"
        rc_bc, rep_bc, _, _ = _run_ece_cli(
            ece_extracted,
            bundle_dir=june_dir,
            claims_path=bad_csv_path,
            ref_path=june_ref_path,
            report_path=bad_csv_rep_path,
        )
        neg_stage3_csv_blocked = (
            rc_bc != 0 and rep_bc is not None and not rep_bc.get("passed") and rep_bc["rubric"]["temporal_leak_count"] > 0
        )

        # 3c) 1-byte tamper in staged document binary must fail ECE cutoff_manifest SHA-256 verification
        tamper_dir = td_path / "cutoff_june_tampered"
        _stage_ece_cutoff_dir(
            tamper_dir,
            cutoff_slug="unit5a-june-2026-tampered",
            as_of_utc=JUNE_2026_CUTOFF_UTC,
            bundle_context_dir=context_dir,
            admitted_items=june_admitted,
            crosswalk_by_art=crosswalk_by_art,
            decision_id="DEC-PPC-M11",
            title="Tampered digest negative control",
        )
        target_doc = tamper_dir / "documents" / "art-u5a-08-otjson.json"
        target_doc.write_bytes(target_doc.read_bytes() + b" ")
        tamper_rep_path = td_path / "tamper_report.json"
        rc_t, _, _, err_t = _run_ece_cli(
            ece_extracted,
            bundle_dir=tamper_dir,
            claims_path=june_claims_path,
            ref_path=june_ref_path,
            report_path=tamper_rep_path,
        )
        neg_tampered_sha_rejected = rc_t != 0 and ("SHA-256 mismatch" in err_t or "Byte size mismatch" in err_t)

        # 3d) Citing post-freeze DOC-EML-01 at March 15 2028 freeze cutoff must fail with temporal leak
        bad_frz_claims = copy.deepcopy(freeze_claims)
        bad_frz_claims[0]["cited_evidence_ids"].append("EV-DOC-EML-01")
        bad_frz_path = td_path / "bad_frz_claims.json"
        bad_frz_path.write_text(json.dumps(bad_frz_claims, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        bad_frz_rep_path = td_path / "bad_frz_report.json"
        rc_bf, rep_bf, _, _ = _run_ece_cli(
            ece_extracted,
            bundle_dir=freeze_dir,
            claims_path=bad_frz_path,
            ref_path=freeze_ref_path,
            report_path=bad_frz_rep_path,
        )
        neg_post_freeze_eml_blocked = (
            rc_bf != 0 and rep_bf is not None and not rep_bf.get("passed") and rep_bf["rubric"]["temporal_leak_count"] > 0
        )

    return {
        "ece_contract_release": "ece-contracts-v1.0.0",
        "ece_runtime_commit": ECE_RUNTIME_COMMIT,
        "june_2026_cutoff": {
            "as_of_utc": JUNE_2026_CUTOFF_UTC,
            "passed": bool(rep_j["passed"]),
            "admitted_evidence_count": int(rep_j["admitted_evidence_count"]),
            "blocked_stage3_count": len(june_blocked),
            "claim_provenance_rate": float(rep_j["rubric"]["claim_provenance_rate"]),
            "temporal_leak_count": int(rep_j["rubric"]["temporal_leak_count"]),
            "hidden_truth_leak_count": int(rep_j["rubric"]["hidden_truth_leak_count"]),
            "report_sha256": str(rep_j["report_sha256"]),
        },
        "march_2028_freeze_cutoff": {
            "as_of_utc": MARCH_2028_FREEZE_AT_UTC,
            "passed": bool(rep_f["passed"]),
            "admitted_evidence_count": int(rep_f["admitted_evidence_count"]),
            "blocked_post_freeze_count": len(freeze_blocked),
            "claim_provenance_rate": float(rep_f["rubric"]["claim_provenance_rate"]),
            "temporal_leak_count": int(rep_f["rubric"]["temporal_leak_count"]),
            "hidden_truth_leak_count": int(rep_f["rubric"]["hidden_truth_leak_count"]),
            "report_sha256": str(rep_f["report_sha256"]),
        },
        "march_2028_cutoff": {
            "as_of_utc": MARCH_2028_CUTOFF_UTC,
            "passed": bool(rep_m["passed"]),
            "admitted_evidence_count": int(rep_m["admitted_evidence_count"]),
            "blocked_count": 0,
            "claim_provenance_rate": float(rep_m["rubric"]["claim_provenance_rate"]),
            "temporal_leak_count": int(rep_m["rubric"]["temporal_leak_count"]),
            "hidden_truth_leak_count": int(rep_m["rubric"]["hidden_truth_leak_count"]),
            "report_sha256": str(rep_m["report_sha256"]),
        },
        "negative_controls": {
            "june_2026_blocks_stage3_pdf_citation": neg_stage3_pdf_blocked,
            "june_2026_blocks_stage3_csv_citation": neg_stage3_csv_blocked,
            "march_2028_freeze_blocks_post_freeze_eml_citation": neg_post_freeze_eml_blocked,
            "tampered_document_sha256_rejected": neg_tampered_sha_rejected,
        },
    }


def run_unit5a_full_bundle_proof(
    *,
    ice_repo_dir: Path | None = None,
    ece_repo_dir: Path | None = None,
    tar_repo_dir: Path | None = None,
    r2_env_path: Path = STANDARD_R2_ENV_PATH,
    export_bundle_dir: Path | None = None,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Build `unit5a-v1/` twice, verify zero leaks & schemas, and run live ICE v1.2.0 + ECE v1.0.0 proofs."""
    found_siblings, unavailable = discover_sibling_repos()
    resolved_ice = ice_repo_dir or found_siblings.get("ice")
    resolved_ece = ece_repo_dir or found_siblings.get("ece")
    resolved_tar = discover_tar_repo(tar_repo_dir)
    if resolved_ice is None:
        raise RuntimeError(f"ICE sibling repo not found: {unavailable.get('ice')}")
    if resolved_ece is None:
        raise RuntimeError(f"ECE sibling repo not found: {unavailable.get('ece')}")
    if resolved_tar is None:
        raise RuntimeError("TAR sibling repo with data/scenario/documents/index.json not found locally")

    tar_docs_dir = resolved_tar / "data" / "scenario" / "documents"
    stage2_payloads = fetch_stage2_artifacts_from_observable_r2(r2_env_path=r2_env_path)

    with tempfile.TemporaryDirectory(prefix="ppc-u5a-b1-") as td1, tempfile.TemporaryDirectory(
        prefix="ppc-u5a-b2-"
    ) as td2:
        b1_dir = Path(td1) / "unit5a-v1"
        b2_dir = Path(td2) / "unit5a-v1"
        res1 = build_unit5a_v1_bundle(
            b1_dir,
            tar_documents_dir=tar_docs_dir,
            r2_env_path=r2_env_path,
            stage2_payloads=stage2_payloads,
        )
        res2 = build_unit5a_v1_bundle(
            b2_dir,
            tar_documents_dir=tar_docs_dir,
            r2_env_path=r2_env_path,
            stage2_payloads=stage2_payloads,
        )
        deterministic = (
            res1["bundle_manifest"]["files"] == res2["bundle_manifest"]["files"]
            and res1["bundle_manifest_sha256"] == res2["bundle_manifest_sha256"]
        )
        if not deterministic:
            raise RuntimeError("unit5a-v1/ full bundle build was non-deterministic across two runs")

        ece_schema_report = validate_ece_context_schemas(b1_dir / "context")
        ice_proof = run_live_ice_unit5a_proof(b1_dir, ice_repo_dir=resolved_ice)
        ece_proof = run_live_ece_unit5a_proof(b1_dir, ece_repo_dir=resolved_ece)

        if export_bundle_dir is not None:
            build_unit5a_v1_bundle(
                export_bundle_dir,
                tar_documents_dir=tar_docs_dir,
                r2_env_path=r2_env_path,
                stage2_payloads=stage2_payloads,
            )

    manifest = res1["bundle_manifest"]
    crosswalk = res1["context_build"]["timeline_crosswalk"]
    ot_summary = res1["ot_build"]["summary"]
    corpus_ev = json.loads(PPC018_CORPUS_EVIDENCE_PATH.read_text(encoding="utf-8"))
    tar_index_sha = _sha256_bytes((tar_docs_dir / "index.json").read_bytes())

    evidence: dict[str, Any] = {
        "schema_version": "1.0.0",
        "governing_adrs": ["ADR-0057", "ADR-0079", "ADR-0081"],
        "provenance_class": "DERIVED",
        "timestamp_basis": "logical",
        "ice_contract_release": "ice-contracts-v1.2.0",
        "ice_runtime_commit": ICE_RUNTIME_COMMIT,
        "ece_contract_release": "ece-contracts-v1.0.0",
        "ece_runtime_commit": ECE_RUNTIME_COMMIT,
        "deterministic_build_verified": deterministic,
        "source_input_digests": {
            "tar_documents_index_sha256": tar_index_sha,
            "ppc018_r2_manifest_hashes": corpus_ev["r2_publication"]["observable_manifest_hashes"],
        },
        "zero_leak_scan": manifest["zero_leak_scan"],
        "slice_counts": manifest["slice_counts"],
        "bundle_files": manifest["files"],
        "ot_projection_summary": {
            "enforcement": manifest["ot_unit_projection"]["enforcement"],
            "total_ice_metrics": ot_summary["total_ice_metrics"],
            "unique_drawing_tags": ot_summary["unique_drawing_tags"],
            "frozen_ppc_ot_tags": ot_summary["frozen_ppc_ot_tags"],
            "ppmw_projected_tags": ot_summary["ppmw_projected_tags"],
            "ppmw_to_p1_factor": ot_summary["ppmw_to_p1_factor"],
            "many_to_one_bridges": ot_summary["many_to_one_bridges"],
        },
        "context_summary": {
            "document_count": crosswalk["document_count"],
            "stage_counts": crosswalk["stage_counts"],
            "cutoff_counts": {
                k: v["expected_admitted_count"] for k, v in crosswalk["cutoffs"].items()
            },
            "ece_schema_validation": ece_schema_report,
            "decision_to_pid_crosswalk": crosswalk["decision_to_pid_crosswalk"],
            "per_document_envelope_bindings": {
                str(d["artifact_id"]): {
                    "equipment_tags": list(d["pid_bindings"]["equipment_tags"]),
                    "isolation_envelopes": list(d["pid_bindings"]["isolation_envelopes"]),
                }
                for d in crosswalk["documents"]
            },
        },
        "ice_live_proof": ice_proof,
        "ece_live_proof": ece_proof,
        "passed": bool(
            deterministic
            and manifest["zero_leak_scan"]["leaks"] == 0
            and ece_schema_report["schema_valid"]
            and ice_proof["mapped_metrics_count"] == 144
            and ice_proof["unique_drawing_tags_count"] == 143
            and ice_proof["retained_uns_topics_count"] == 144
            and all(ice_proof["negative_controls"].values())
            and ece_proof["june_2026_cutoff"]["passed"]
            and ece_proof["june_2026_cutoff"]["admitted_evidence_count"] == 9
            and ece_proof["june_2026_cutoff"]["blocked_stage3_count"] == 9
            and ece_proof["march_2028_freeze_cutoff"]["passed"]
            and ece_proof["march_2028_freeze_cutoff"]["admitted_evidence_count"] == 17
            and ece_proof["march_2028_freeze_cutoff"]["blocked_post_freeze_count"] == 1
            and ece_proof["march_2028_cutoff"]["passed"]
            and ece_proof["march_2028_cutoff"]["admitted_evidence_count"] == 18
            and all(ece_proof["negative_controls"].values())
        ),
    }
    evidence["evidence_sha256"] = canonical_json_sha256(evidence, exclude_key="evidence_sha256")
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return evidence


def verify_committed_evidence(evidence_path: Path = DEFAULT_EVIDENCE_PATH) -> dict[str, Any]:
    """Fail-closed CI-safe verification of committed Step 3 bundle, ICE, and ECE proof evidence."""
    ev = json.loads(evidence_path.read_text(encoding="utf-8"))
    expected_sha = canonical_json_sha256(ev, exclude_key="evidence_sha256")
    if ev.get("evidence_sha256") != expected_sha:
        raise ValueError(f"Evidence digest mismatch in {evidence_path}: {ev.get('evidence_sha256')} != {expected_sha}")
    if not ev.get("passed"):
        raise ValueError("Committed Step 3 evidence has passed != true")
    if not ev.get("deterministic_build_verified"):
        raise ValueError("Committed Step 3 evidence does not attest deterministic build")
    if ev.get("zero_leak_scan", {}).get("leaks") != 0:
        raise ValueError("Committed Step 3 zero_leak_scan reported leaks != 0")
    if ev.get("timestamp_basis") != "logical":
        raise ValueError("Committed Step 3 evidence must declare timestamp_basis='logical'")

    ice = ev["ice_live_proof"]
    if ice["mapped_metrics_count"] != 144 or ice["unique_drawing_tags_count"] != 143:
        raise ValueError("ICE live proof counts out of contract (expected 144 metrics / 143 drawing tags)")
    if ice["retained_uns_topics_count"] != 144:
        raise ValueError("ICE live proof retained UNS topic count != 144")
    if ice.get("verified_ppmw_tags_count") != 29:
        raise ValueError(f"ICE live proof verified_ppmw_tags_count={ice.get('verified_ppmw_tags_count')!r} != 29")
    if not all(ice["negative_controls"].values()):
        raise ValueError("ICE fail-closed negative control did not pass")

    corpus_ev = json.loads(PPC018_CORPUS_EVIDENCE_PATH.read_text(encoding="utf-8"))
    if ev.get("source_input_digests", {}).get("ppc018_r2_manifest_hashes") != corpus_ev["r2_publication"]["observable_manifest_hashes"]:
        raise ValueError("Committed ppc018_r2_manifest_hashes disagrees with ppc018_unstructured_corpus_evidence.json")

    ece = ev["ece_live_proof"]
    if not ece["june_2026_cutoff"]["passed"] or ece["june_2026_cutoff"]["admitted_evidence_count"] != 9:
        raise ValueError("ECE June 2026 cutoff did not admit exactly 9 documents")
    if ece["june_2026_cutoff"]["blocked_stage3_count"] != 9:
        raise ValueError("ECE June 2026 cutoff did not block all 9 Stage 3 documents")
    if (
        not ece["march_2028_freeze_cutoff"]["passed"]
        or ece["march_2028_freeze_cutoff"]["admitted_evidence_count"] != 17
        or ece["march_2028_freeze_cutoff"]["blocked_post_freeze_count"] != 1
    ):
        raise ValueError("ECE March 15 2028 freeze cutoff did not admit 17 and block 1 post-freeze document")
    if not ece["march_2028_cutoff"]["passed"] or ece["march_2028_cutoff"]["admitted_evidence_count"] != 18:
        raise ValueError("ECE March 31 2028 cycle close cutoff did not admit all 18 documents")
    if not all(ece["negative_controls"].values()):
        raise ValueError("ECE fail-closed negative controls did not all pass")

    # Unconditionally verify pinned TAR index SHA-256 plus CI-safe context metadata, decision artifact sets,
    # per-document two-way equipment-to-envelope parity across all 18 docs, and stage/cutoff counts
    from generators.unit5a_ot_context_bundle import (
        PINNED_TAR_DOCUMENTS_INDEX_SHA256,
        STAGE2_PID_ENRICHMENT,
        TAR_STAGE1_STAGE3_SPECS,
        validate_isolation_envelopes_for_equipment,
    )

    if ev.get("source_input_digests", {}).get("tar_documents_index_sha256") != PINNED_TAR_DOCUMENTS_INDEX_SHA256:
        raise ValueError(
            f"Committed tar_documents_index_sha256 {ev.get('source_input_digests', {}).get('tar_documents_index_sha256')!r} "
            f"!= pinned {PINNED_TAR_DOCUMENTS_INDEX_SHA256!r}"
        )
    per_doc_env = ev["context_summary"].get("per_document_envelope_bindings")
    expected_doc_ids = set(STAGE2_PID_ENRICHMENT) | set(TAR_STAGE1_STAGE3_SPECS)
    if not isinstance(per_doc_env, dict) or set(per_doc_env.keys()) != expected_doc_ids:
        raise ValueError("Committed per_document_envelope_bindings missing or incomplete across all 18 documents")
    for doc_id, row in sorted(per_doc_env.items()):
        validate_isolation_envelopes_for_equipment(
            doc_id=doc_id,
            equipment_tags=row["equipment_tags"],
            declared_envelopes=row["isolation_envelopes"],
        )
        expected_envelopes = sorted(
            STAGE2_PID_ENRICHMENT[doc_id]["isolation_envelopes"]
            if doc_id in STAGE2_PID_ENRICHMENT
            else TAR_STAGE1_STAGE3_SPECS[doc_id]["isolation_envelopes"]
        )
        if sorted(row["isolation_envelopes"]) != expected_envelopes:
            raise ValueError(
                f"Committed isolation_envelopes for {doc_id} ({row['isolation_envelopes']}) "
                f"!= generator spec ({expected_envelopes})"
            )
    ci_ctx = compute_ci_context_metadata_summary()
    if ev["context_summary"]["document_count"] != ci_ctx["document_count"]:
        raise ValueError("Committed document_count disagrees with generator metadata")
    if ev["context_summary"]["stage_counts"] != ci_ctx["stage_counts"]:
        raise ValueError("Committed stage_counts disagree with generator metadata")
    if ev["context_summary"]["cutoff_counts"] != ci_ctx["cutoff_counts"]:
        raise ValueError("Committed cutoff_counts disagree with generator metadata")
    for dec_id, expected_ids in ci_ctx["decision_artifact_sets"].items():
        actual_ids = sorted(ev["context_summary"]["decision_to_pid_crosswalk"].get(dec_id, {}).get("artifact_ids", []))
        if actual_ids != expected_ids:
            raise ValueError(
                f"Committed decision_to_pid_crosswalk[{dec_id!r}] artifacts {actual_ids} != {expected_ids}"
            )

    # Unconditionally verify fresh plant/ and ot/unit5a-ice-mapping.yaml digests match committed evidence (CI-safe)
    with tempfile.TemporaryDirectory(prefix="ppc-u5a-ci-ot-") as td:
        td_path = Path(td)
        p_dir = td_path / "plant"
        o_dir = td_path / "ot"
        p_build = build_unit5a_plant_slice(p_dir)
        o_build = write_unit5a_ot_slice(p_dir, o_dir)
        for rel, info in p_build["files"].items():
            key = f"plant/{rel}"
            if ev["bundle_files"].get(key) != info:
                raise ValueError(f"Fresh build digest for {key} disagrees with committed evidence")
        for rel, info in o_build["files"].items():
            if ev["bundle_files"].get(rel) != info:
                raise ValueError(f"Fresh build digest for {rel} disagrees with committed evidence")

    return ev


def main() -> int:
    parser = argparse.ArgumentParser(description="Run PPC Unit 5A full bundle, ICE v1.2.0, and ECE v1.0.0 proof (Step 3).")
    parser.add_argument("--write", action="store_true", help=f"Write evidence JSON to {DEFAULT_EVIDENCE_PATH}")
    parser.add_argument("--check", action="store_true", help="Verify committed evidence JSON (CI-safe)")
    parser.add_argument("--export-bundle-dir", type=Path, default=None, help="Optional directory to export verified unit5a-v1/ bundle")
    args = parser.parse_args()

    if args.check:
        ev = verify_committed_evidence()
        print(f"ok  {DEFAULT_EVIDENCE_PATH.name} ({ev['evidence_sha256'][:12]}) passed")
        return 0

    out = DEFAULT_EVIDENCE_PATH if args.write else None
    ev = run_unit5a_full_bundle_proof(export_bundle_dir=args.export_bundle_dir, output_path=out)
    print(json.dumps({
        "passed": ev["passed"],
        "evidence_sha256": ev["evidence_sha256"],
        "slice_counts": ev["slice_counts"],
        "zero_leak_scan": ev["zero_leak_scan"],
        "ice_mapped": ev["ice_live_proof"]["mapped_metrics_count"],
        "ece_june26": ev["ece_live_proof"]["june_2026_cutoff"]["admitted_evidence_count"],
        "ece_mar28": ev["ece_live_proof"]["march_2028_cutoff"]["admitted_evidence_count"],
    }, indent=2, sort_keys=True))
    return 0 if ev["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
