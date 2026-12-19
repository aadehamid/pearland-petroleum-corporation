#!/usr/bin/env python3
"""J34 (#152): Replay all eight registered Quint models against Python runtime code.

Covers V13 (witness & refusal replay + single-guard Python mutations), V07 (gate integrity),
V16 (PO-19 exhaustive BFS 80/308/1,292 + structural mutants), V18 (PO-15 Sparkplug mod-256,
quality/age/device preservation, independent raw check, Condition 15.1 gap), and V24 (PO-14
all 64 voting combos, all 16 C&E matrix cases, unrelated controller invariance, 2 negative
controls, and Condition 14.2 isolation).
"""
from __future__ import annotations

import ast
from pathlib import Path
import unittest

from verification.quint import model_witnesses as mw

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestJ34ModelConformance(unittest.TestCase):
    def test_all_eight_models_replay_cleanly(self) -> None:
        results = mw.replay_all_models()
        self.assertEqual(set(results), set(mw.EXPECTED_MODEL_DEPTHS))
        for name, res in results.items():
            with self.subTest(model=name):
                self.assertTrue(
                    res.passed,
                    msg=f"{name} diverged at {res.first_divergence}",
                )
                self.assertIsNone(res.first_divergence)
                self.assertGreaterEqual(len(res.actual_trace), 2)
                self.assertTrue(res.uncovered_or_abstracted_labels)

    def test_all_eight_single_guard_python_mutations_fail_first_divergent_step(self) -> None:
        expected_first_steps = {
            "po01_tank_bounds": (4, "refuse_negative_inflow"),
            "po03_idempotency": (2, "deliver_event_tampered_conflict"),
            "po08_noninterference": (3, "deny_beats_allow"),
            "po09_branch_isolation": (6, "drawExtra"),
            "po10_policy_authorization": (2, "refuse_agent_approver"),
            "po14_sis_safety": (0, "scan_single_violation_0bad"),
            "po15_sparkplug_lifecycle": (3, "publish_bad_bypasses_deadband"),
            "po19_tank_cert_and_crude_switch": (0, "bfs_exhaustive_state_count"),
        }
        for model, (exp_idx, exp_label) in expected_first_steps.items():
            with self.subTest(model=model):
                probe = mw.run_guard_mutation_probe(model)
                self.assertTrue(probe["mutation_detected"], msg=f"Mutation undetected for {model}")
                div = probe["first_divergence"]
                self.assertIsNotNone(div)
                self.assertEqual(div["step_index"], exp_idx)
                self.assertEqual(div["action_label"], exp_label)
                self.assertNotEqual(div["expected"], div["actual"])

        # Ensure patches were cleanly restored and every model still passes
        for model, res in mw.replay_all_models().items():
            with self.subTest(restored=model):
                self.assertTrue(res.passed)

    def test_v16_po19_exhaustive_bfs_and_structural_mutants(self) -> None:
        res = mw.replay_po19_tank_cert_and_crude_switch()
        self.assertTrue(res.passed, msg=str(res.first_divergence))
        ex = res.extra
        self.assertEqual(ex["states"], 80)
        self.assertEqual(ex["transitions"], 308)
        self.assertEqual(ex["refusals"], 1292)
        self.assertEqual(ex["states"] * len(mw.PO19_ACTION_LABELS) - ex["transitions"], 1292)
        self.assertEqual(ex["max_depth"], 11)
        self.assertLessEqual(ex["max_depth"], 12)
        self.assertTrue(ex["terminal_by_age_4"])
        self.assertEqual(ex["mismatch_count"], 0)
        self.assertTrue(ex["mutant_swap_same_counts"])
        self.assertTrue(ex["mutant_swap_detected"])
        self.assertTrue(ex["mutant_forbidden_detected"])
        self.assertTrue(ex["mutant_cycle_detected"])

    def test_v18_po15_sparkplug_mod256_raw_check_and_condition_15_1(self) -> None:
        res = mw.replay_po15_sparkplug_lifecycle()
        self.assertTrue(res.passed, msg=str(res.first_divergence))
        ex = res.extra
        self.assertEqual(ex["wrap_checks_mod256"], {0: 1, 254: 255, 255: 0})
        self.assertEqual(ex["live_seq_wrap_sequence"], [255, 0, 1])
        self.assertEqual(ex["independent_raw_errors"], [])
        self.assertTrue(ex["verify_sparkplug_trace_passed"])
        self.assertTrue(ex["fresh_instance_verifier_passed"])
        self.assertIn("restart with buffer", ex["condition_15_1_open_note"].lower())
        self.assertIn("15.1", ex["condition_15_1_open_note"])
        self.assertIn(
            "restart_with_buffer_not_modeled_in_qnt_adr0072_15_1",
            res.uncovered_or_abstracted_labels,
        )

    def test_v24_po14_all_64_votes_16_ce_cases_and_condition_14_2_isolation(self) -> None:
        res = mw.replay_po14_sis_safety()
        self.assertTrue(res.passed, msg=str(res.first_divergence))
        ex = res.extra
        self.assertEqual(ex["vote_combinations_checked"], 64)
        self.assertEqual(ex["vote_mismatches"], [])
        self.assertEqual(ex["ce_matrix_cases_checked"], 16)
        self.assertEqual(ex["ce_mismatches"], [])
        self.assertTrue(ex["unrelated_controller_state_invariant"])
        self.assertTrue(ex["negative_control_1oo3_caught"])
        self.assertTrue(ex["negative_control_nolatch_caught"])
        self.assertIn("14.2", ex["condition_14_2_note"])

        # AST check: ot/sis_safety.py stays strictly isolated from world_kernel and wm2
        tree = ast.parse((REPO_ROOT / "ot" / "sis_safety.py").read_text(encoding="utf-8"))
        imports: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.add(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module)
        for mod in imports:
            self.assertNotIn("world_kernel", mod)
            self.assertNotIn("wm2", mod)

    def test_v07_gate_integrity_and_skipped_never_marked_live(self) -> None:
        clean = mw.verify_quint_gate_integrity()
        self.assertTrue(clean["ok"], msg=str(clean["errors"]))
        self.assertEqual(clean["model_count"], 8)
        self.assertEqual(clean["mutant_count"], 15)
        self.assertTrue(clean["original_six_present"])

        # Build a valid synthetic report and verify it passes
        valid_cases: dict[str, dict[str, object]] = {}
        for model, (_inv, depth) in mw.EXPECTED_MODEL_DEPTHS.items():
            valid_cases[model] = {"status": "passed", "depth": depth}
        for mutant in mw.ALL_REGISTERED_MUTANTS:
            valid_cases[mutant] = {"status": "counterexample", "depth": 4}
        self.assertTrue(mw.verify_quint_gate_integrity({"cases": valid_cases})["ok"])

        # Skipped, replayed, reduced depth, or missing mutant must all fail closed
        bad_skipped = dict(valid_cases, po01_tank_bounds={"status": "skipped", "depth": 8})
        self.assertFalse(mw.verify_quint_gate_integrity({"cases": bad_skipped})["ok"])

        bad_replayed = dict(
            valid_cases,
            po09_branch_isolation={"status": "passed", "depth": 10, "replayed": True},
        )
        self.assertFalse(mw.verify_quint_gate_integrity({"cases": bad_replayed})["ok"])

        bad_depth = dict(valid_cases, po19_tank_cert_and_crude_switch={"status": "passed", "depth": 8})
        self.assertFalse(mw.verify_quint_gate_integrity({"cases": bad_depth})["ok"])

        bad_mutant = dict(valid_cases, po14_mutant_1oo3={"status": "passed", "depth": 4})
        self.assertFalse(mw.verify_quint_gate_integrity({"cases": bad_mutant})["ok"])

    def test_registry_reports_uncovered_labels_and_prerequisite_status(self) -> None:
        self.assertEqual(len(mw.MODEL_REGISTRY), 8)
        for name, entry in mw.MODEL_REGISTRY.items():
            with self.subTest(model=name):
                self.assertTrue((REPO_ROOT / entry.qnt_path).is_file())
                self.assertEqual(
                    (entry.invariant, entry.min_depth),
                    mw.EXPECTED_MODEL_DEPTHS[name],
                )
                self.assertGreater(len(entry.uncovered_or_abstracted_labels), 0)
        self.assertEqual(mw.OPEN_PREREQUISITE_ISSUES["J14"], "#135 (OPEN)")
        self.assertEqual(mw.OPEN_PREREQUISITE_ISSUES["J17"], "#138 (OPEN)")
        self.assertEqual(mw.OPEN_PREREQUISITE_ISSUES["J19"], "#139 (OPEN)")
        self.assertEqual(mw.OPEN_PREREQUISITE_ISSUES["J20"], "#140 (OPEN)")
        self.assertEqual(mw.OPEN_PREREQUISITE_ISSUES["J23"], "#143 (OPEN)")


if __name__ == "__main__":
    unittest.main()
