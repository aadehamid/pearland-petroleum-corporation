#!/usr/bin/env python3
"""WM-1a verification tests for v2 observable tag contract & hidden realism-prior boundary (ADR-0070, ADR-0071)."""
from __future__ import annotations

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


class TestWM1aV2TagContractAndBoundary(unittest.TestCase):
    def test_slice1_v1_ot_tags_byte_identical_condition_3_1(self):
        self.assertEqual(verify_slice1_ot_tags_v1_unchanged(), SLICE1_OT_TAGS_V1_SHA256)

    def test_v2_observable_schema_closed_key_list_condition_3_2(self):
        v2 = load_observable_ot_tags_v2()
        self.assertEqual(v2["schema_version"], "2.0.0")
        schema = json.loads(OT_TAGS_V2_SCHEMA_PATH.read_text(encoding="utf-8"))

        # Injecting any realism-prior key into observable v2 MUST fail schema validation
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

        # Every v1 tag must appear in v2 with identical values for every v1 key
        self.assertEqual(len(v1["tags"]), 22)
        for t1 in v1["tags"]:
            tid = t1["tag_id"]
            self.assertIn(tid, v2_by_id)
            t2 = v2_by_id[tid]
            for k, val in t1.items():
                self.assertEqual(t2.get(k), val, f"v1 key {k!r} drifted for {tid}")

        # Every v2 tag must bind to equipment (or parent_unit) in refinery_a_design_basis.yaml
        for t2 in v2["tags"]:
            eq_id = t2["equipment_id"]
            parent_id = t2.get("parent_unit")
            self.assertTrue(
                eq_id in valid_equipment or (parent_id in valid_equipment),
                f"Tag {t2['tag_id']} binds to unknown equipment {eq_id!r} / parent {parent_id!r}",
            )

    def test_e4_static_alarm_priority_mix_and_compression_bounds(self):
        v2 = load_observable_ot_tags_v2()
        e4 = evaluate_e4_alarm_priority_mix(v2)
        self.assertTrue(e4["passed"], f"E4 failed: {e4}")
        self.assertEqual(e4["counts"], {"LOW": 48, "MEDIUM": 9, "HIGH": 3})
        for tag in v2["tags"]:
            self.assertGreaterEqual(tag["comp_dev_pct"], 1.0)
            self.assertLessEqual(tag["comp_dev_pct"], 2.0)
            self.assertLessEqual(tag["comp_max_seconds"], 28800)

    def test_hidden_priors_valid_and_four_mechanical_leak_checks_condition_3_4_and_3_6(self):
        v2 = load_observable_ot_tags_v2()
        priors = load_hidden_realism_priors_v2()
        schema = json.loads(REALISM_PRIORS_V2_SCHEMA_PATH.read_text(encoding="utf-8"))
        jsonschema.validate(instance=priors, schema=schema)

        # Every v2 tag has a matching hidden prior entry
        v2_ids = {t["tag_id"] for t in v2["tags"]}
        prior_ids = {p["tag_id"] for p in priors["tag_priors"]}
        self.assertEqual(v2_ids, prior_ids)

        # Control loop shares inside ADR-0070/0071 bands (5-15% manual; 20-40% poor of auto)
        loops = priors["control_loops"]
        manual = [l for l in loops if l["mode"] == "MANUAL"]
        auto = [l for l in loops if l["mode"] != "MANUAL"]
        poor = [l for l in auto if l["health_label"] == "poor_oscillating"]
        self.assertGreaterEqual(100.0 * len(manual) / len(loops), 5.0)
        self.assertLessEqual(100.0 * len(manual) / len(loops), 15.0)
        self.assertGreaterEqual(100.0 * len(poor) / len(auto), 20.0)
        self.assertLessEqual(100.0 * len(poor) / len(auto), 40.0)

        # Check 3.6(2): No observable export builder reads any path under evaluation/hidden/
        v1_exporter = (REPO_ROOT / "evaluations" / "world_export_bundle_v1.py").read_text(encoding="utf-8")
        self.assertNotIn("refinery_a_realism_priors_v2", v1_exporter)
        self.assertNotIn("load_hidden_realism_priors_v2", v1_exporter)

        # Check 3.6(3): v2 marker list extends v1 markers without mutating FORBIDDEN_OBSERVABLE_MARKERS
        v2_markers = v2_forbidden_observable_markers()
        for m in FORBIDDEN_OBSERVABLE_MARKERS:
            self.assertIn(m, v2_markers)
        self.assertIn("realism_prior", v2_markers)
        self.assertIn(priors["hidden_canary"], v2_markers)
        self.assertNotIn("realism_prior", FORBIDDEN_OBSERVABLE_MARKERS)

        # Observable v2 YAML itself must have ZERO v2 forbidden markers
        obs_bytes = OT_TAGS_V2_PATH.read_bytes()
        hits = scan_observable_bytes_v2(obs_bytes, markers=v2_markers)
        self.assertEqual(hits, [], f"Forbidden markers leaked into observable v2 tags: {hits}")

        # Scanning hidden priors YAML MUST trigger forbidden markers (proves scanner works!)
        hidden_bytes = REALISM_PRIORS_V2_PATH.read_bytes()
        hidden_hits = scan_observable_bytes_v2(hidden_bytes, markers=v2_markers)
        self.assertGreater(len(hidden_hits), 0)
        self.assertIn(priors["hidden_canary"], hidden_hits)


if __name__ == "__main__":
    unittest.main()
