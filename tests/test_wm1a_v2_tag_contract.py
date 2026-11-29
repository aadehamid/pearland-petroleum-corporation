#!/usr/bin/env python3
"""WM-1a verification tests for v2 observable tag contract & hidden realism-prior boundary (ADR-0070, ADR-0071)."""
from __future__ import annotations

import ast
import copy
import json
import unittest
from pathlib import Path

import jsonschema
import yaml

from evaluations.v2_boundary_audit import (
    REALISM_PRIORS_V2_PATH,
    REALISM_PRIORS_V2_SCHEMA_PATH,
    load_hidden_realism_priors_v2,
    scan_observable_bytes_v2,
    v2_forbidden_observable_markers,
)
from evaluations.world_export_bundle_v1 import FORBIDDEN_OBSERVABLE_MARKERS
from ot.v2_tag_contract import (
    DESIGN_BASIS_PATH,
    OT_TAGS_V2_PATH,
    OT_TAGS_V2_SCHEMA_PATH,
    REPO_ROOT,
    SLICE1_OT_TAGS_V1_PATH,
    SLICE1_OT_TAGS_V1_SHA256,
    evaluate_e4_alarm_priority_mix,
    load_observable_ot_tags_v2,
    verify_slice1_ot_tags_v1_unchanged,
)


def _find_hidden_prior_access_violations(src: str, filename: str = "<snippet>") -> list[str]:
    """Detect any static or dynamic access to hidden realism priors in runtime pipeline source."""
    violations: list[str] = []
    forbidden_tokens = (
        "refinery_a_realism_priors_v2",
        "v2_boundary_audit",
        "load_hidden_realism_priors_v2",
        "REALISM_PRIORS_V2_PATH",
    )
    for tok in forbidden_tokens:
        if tok in src:
            violations.append(f"{filename}: forbidden token {tok!r}")
    tree = ast.parse(src, filename=filename)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if "v2_boundary_audit" in alias.name:
                    violations.append(f"{filename}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if "v2_boundary_audit" in mod:
                violations.append(f"{filename}: from {mod} import ...")
            for alias in node.names:
                if alias.name in forbidden_tokens:
                    violations.append(f"{filename}: from {mod} import {alias.name}")
    return violations


class TestWM1aV2TagContractAndBoundary(unittest.TestCase):
    def test_slice1_v1_ot_tags_byte_identical_condition_3_1(self):
        self.assertEqual(verify_slice1_ot_tags_v1_unchanged(), SLICE1_OT_TAGS_V1_SHA256)

    def test_v2_observable_schema_closed_key_list_condition_3_2(self):
        v2 = load_observable_ot_tags_v2()
        self.assertEqual(v2["schema_version"], "2.0.0")
        schema = json.loads(OT_TAGS_V2_SCHEMA_PATH.read_text(encoding="utf-8"))

        mutated = copy.deepcopy(v2)
        mutated["tags"][0]["white_noise_pct_span"] = 0.5
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(instance=mutated, schema=schema)

        mutated_top = copy.deepcopy(v2)
        mutated_top["hidden_canary"] = "LEAK"
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(instance=mutated_top, schema=schema)

    def test_all_22_v1_tags_identical_and_bound_to_design_basis_condition_3_3(self):
        v1 = yaml.safe_load(SLICE1_OT_TAGS_V1_PATH.read_text(encoding="utf-8"))
        v2 = load_observable_ot_tags_v2()
        db = yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))

        valid_equipment = (
            {u["id"] for u in db["units"]}
            | {t["id"] for t in db["tanks"]}
            | {p["id"] for p in db["pumps"]}
        )
        v2_by_id = {t["tag_id"]: t for t in v2["tags"]}
        self.assertEqual(len(v2_by_id), len(v2["tags"]), "Duplicate tag_id in v2 contract")

        self.assertEqual(len(v1["tags"]), 22)
        for t1 in v1["tags"]:
            tid = t1["tag_id"]
            self.assertIn(tid, v2_by_id)
            t2 = v2_by_id[tid]
            for k, val in t1.items():
                self.assertEqual(t2.get(k), val, f"v1 key {k!r} drifted for {tid}")

        for t2 in v2["tags"]:
            eq_id = t2["equipment_id"]
            parent_id = t2.get("parent_unit")
            self.assertTrue(
                eq_id in valid_equipment or (parent_id in valid_equipment),
                f"Tag {t2['tag_id']} binds to unknown equipment {eq_id!r} / parent {parent_id!r}",
            )

    def test_alarm_ordering_direction_uniqueness_and_e4_mix(self):
        v2 = load_observable_ot_tags_v2()
        priors = load_hidden_realism_priors_v2()
        e4 = evaluate_e4_alarm_priority_mix(v2)
        self.assertTrue(e4["passed"], f"E4 failed: {e4}")
        self.assertEqual(e4["counts"], {"LOW": 48, "MEDIUM": 9, "HIGH": 3})

        seen_alarm_ids: set[str] = set()
        for tag in v2["tags"]:
            self.assertGreaterEqual(tag["comp_dev_pct"], 1.0)
            self.assertLessEqual(tag["comp_dev_pct"], 2.0)
            self.assertLessEqual(tag["comp_max_seconds"], 28800)

            lo, hi = float(tag["eu_range"][0]), float(tag["eu_range"][1])
            by_dir: dict[str, float] = {}
            for alm in tag["alarms"]:
                self.assertNotIn(alm["alarm_id"], seen_alarm_ids)
                seen_alarm_ids.add(alm["alarm_id"])
                d = alm["direction"]
                self.assertNotIn(d, by_dir, f"Duplicate {d} alarm on {tag['tag_id']}")
                sp = float(alm["setpoint"])
                self.assertGreater(sp, lo, f"Alarm {alm['alarm_id']} below eu_range on {tag['tag_id']}")
                self.assertLess(sp, hi, f"Alarm {alm['alarm_id']} above eu_range on {tag['tag_id']}")
                by_dir[d] = sp

            # Strictly LOLO < LO < HI < HIHI whenever multiple directions are configured
            ordered_vals = [by_dir[d] for d in ("LOLO", "LO", "HI", "HIHI") if d in by_dir]
            for prev, nxt in zip(ordered_vals, ordered_vals[1:]):
                self.assertLess(prev, nxt, f"Alarm setpoints out of order on {tag['tag_id']}: {by_dir}")

        # Verify SIS trip setpoints sit strictly outside BPCS alarm setpoints
        v2_by_id = {t["tag_id"]: t for t in v2["tags"]}
        sis_tag_map = {
            "SIF-FCC-REGEN-HIHI": "REFA.FCC.TI_4003.PV",
            "SIF-FCC-SVDP-LOLO": "REFA.FCC.PDI_4004.PV",
            "SIF-HCU-BED-HIHI": "REFA.HCU.TI_4102.PV",
            "SIF-FCC-WGC-HIHI": "REFA.FCC.PI_4007.PV",
        }
        for fn in priors["sis_config"]["functions"]:
            tid = sis_tag_map[fn["sif_id"]]
            tag_alarms = {a["direction"]: float(a["setpoint"]) for a in v2_by_id[tid]["alarms"]}
            if fn["direction"] == "HIHI":
                for d in ("HI", "HIHI"):
                    if d in tag_alarms:
                        self.assertGreater(fn["trip_setpoint"], tag_alarms[d], f"SIS {fn['sif_id']} inside {d} alarm")
            else:
                for d in ("LO", "LOLO"):
                    if d in tag_alarms:
                        self.assertLess(fn["trip_setpoint"], tag_alarms[d], f"SIS {fn['sif_id']} inside {d} alarm")

    def test_control_loop_tags_unique_and_unit_matched(self):
        v2 = load_observable_ot_tags_v2()
        priors = load_hidden_realism_priors_v2()
        v2_by_id = {t["tag_id"]: t for t in v2["tags"]}

        seen_pv: set[str] = set()
        seen_sp: set[str] = set()
        seen_op: set[str] = set()
        self.assertEqual(len(priors["control_loops"]), 10)
        for loop in priors["control_loops"]:
            pv_id, sp_id, op_id = loop["pv_tag_id"], loop["sp_tag_id"], loop["op_tag_id"]
            self.assertIn(pv_id, v2_by_id)
            self.assertIn(sp_id, v2_by_id)
            self.assertIn(op_id, v2_by_id)
            self.assertNotIn(pv_id, seen_pv, f"Shared PV tag across loops: {pv_id}")
            self.assertNotIn(sp_id, seen_sp, f"Shared SP tag across loops: {sp_id}")
            self.assertNotIn(op_id, seen_op, f"Shared OP tag across loops: {op_id}")
            seen_pv.add(pv_id)
            seen_sp.add(sp_id)
            seen_op.add(op_id)
            self.assertEqual(
                v2_by_id[sp_id]["native_unit"],
                v2_by_id[pv_id]["native_unit"],
                f"Loop {loop['loop_id']} SP unit != PV unit",
            )
            self.assertEqual(v2_by_id[op_id]["native_unit"], "pct", f"Loop {loop['loop_id']} OP unit != pct")

    def test_hidden_priors_valid_and_four_mechanical_leak_checks_condition_3_4_and_3_6(self):
        v2 = load_observable_ot_tags_v2()
        priors = load_hidden_realism_priors_v2()
        schema = json.loads(REALISM_PRIORS_V2_SCHEMA_PATH.read_text(encoding="utf-8"))
        jsonschema.validate(instance=priors, schema=schema)

        self.assertGreater(priors["sis_config"]["unplanned_trips_per_year"], 0.0)

        v2_ids = {t["tag_id"] for t in v2["tags"]}
        prior_ids = {p["tag_id"] for p in priors["tag_priors"]}
        self.assertEqual(v2_ids, prior_ids)

        loops = priors["control_loops"]
        manual = [l for l in loops if l["mode"] == "MANUAL"]
        auto = [l for l in loops if l["mode"] != "MANUAL"]
        poor = [l for l in auto if l["health_label"] == "poor_oscillating"]
        self.assertGreaterEqual(100.0 * len(manual) / len(loops), 5.0)
        self.assertLessEqual(100.0 * len(manual) / len(loops), 15.0)
        self.assertGreaterEqual(100.0 * len(poor) / len(auto), 20.0)
        self.assertLessEqual(100.0 * len(poor) / len(auto), 40.0)

        # Check 3.6(2): AST + token scan across all runtime pipeline folders and observable export builders
        pipeline_dirs = ("ot", "integration", "lakehouse", "api", "apps", "automation", "source-systems")
        scan_paths: list[Path] = []
        for d in pipeline_dirs:
            root_d = REPO_ROOT / d
            if root_d.exists():
                scan_paths.extend(sorted(root_d.rglob("*.py")))
        scan_paths.append(REPO_ROOT / "evaluations" / "world_export_bundle_v1.py")

        for py_path in scan_paths:
            src = py_path.read_text(encoding="utf-8")
            rel = str(py_path.relative_to(REPO_ROOT))
            self.assertEqual(_find_hidden_prior_access_violations(src, rel), [])

        # Negative self-tests: prove all bypass import forms are caught fail-closed
        for bad_snippet in (
            "from evaluations import v2_boundary_audit\n",
            "import evaluations\nx = evaluations.v2_boundary_audit.load_hidden_realism_priors_v2()\n",
            "import importlib\nmod = importlib.import_module('evaluations.v2_boundary_audit')\n",
        ):
            self.assertGreater(
                len(_find_hidden_prior_access_violations(bad_snippet)),
                0,
                f"Scanner missed bypass form: {bad_snippet!r}",
            )

        # Check 3.6(3): v2 marker list extends v1 markers without mutating FORBIDDEN_OBSERVABLE_MARKERS
        v2_markers = v2_forbidden_observable_markers()
        for m in FORBIDDEN_OBSERVABLE_MARKERS:
            self.assertIn(m, v2_markers)
        self.assertIn("realism_prior", v2_markers)
        self.assertIn(priors["hidden_canary"], v2_markers)
        self.assertNotIn("realism_prior", FORBIDDEN_OBSERVABLE_MARKERS)

        obs_bytes = OT_TAGS_V2_PATH.read_bytes()
        hits = scan_observable_bytes_v2(obs_bytes, markers=v2_markers)
        self.assertEqual(hits, [], f"Forbidden markers leaked into observable v2 tags: {hits}")

        hidden_bytes = REALISM_PRIORS_V2_PATH.read_bytes()
        hidden_hits = scan_observable_bytes_v2(hidden_bytes, markers=v2_markers)
        self.assertGreater(len(hidden_hits), 0)
        self.assertIn(priors["hidden_canary"], hidden_hits)


if __name__ == "__main__":
    unittest.main()
