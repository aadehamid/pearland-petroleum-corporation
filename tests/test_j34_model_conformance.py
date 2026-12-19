#!/usr/bin/env python3
"""J34 (#152): Replay all eight registered Quint models against Python runtime code.

Covers V13 (witness & refusal replay + single-guard Python mutations), V07 (real
ppc-verification/1 gate integrity), V16 (PO-19 exhaustive BFS 80/308/1,292 + real
runtime mutants), V18 (PO-15 Sparkplug bd_seq/seq mod-256 wraps, quality/age/device
preservation, hardened raw check across all five traces, Condition 15.1 gap), and
V24 (PO-14 all 64 voting combos, all 16 independent C&E matrix cases, cross-SIF and
unauthorized-write invariance on the same IsolatedSafetyInstrumentedSystem instance,
4 real runtime negative controls, and two-way Condition 14.2 AST isolation).
"""
from __future__ import annotations

import ast
import math
from pathlib import Path
import unittest
from unittest import mock

from verification.quint import model_witnesses as mw

REPO_ROOT = Path(__file__).resolve().parents[1]


def _collect_imported_tokens(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    tokens: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                tokens.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                tokens.add(node.module)
            for alias in node.names:
                tokens.add(alias.name)
                if node.module:
                    tokens.add(f"{node.module}.{alias.name}")
    return tokens


def _build_valid_quint_report() -> dict[str, object]:
    from scripts import quint_checks

    expected = ["quint-cli", *mw.EXPECTED_MODEL_DEPTHS, *mw.ALL_REGISTERED_MUTANTS, "po09-traces"]
    results: dict[str, dict[str, object]] = {
        "quint-cli": {"status": "passed", "version": quint_checks.QUINT_VERSION},
        "po09-traces": {
            "status": "passed",
            "depth": 10,
            "traces": 32,
            "steps": 320,
            "version": quint_checks.QUINT_VERSION,
        },
    }
    for model, (inv, depth) in mw.EXPECTED_MODEL_DEPTHS.items():
        results[model] = {
            "status": "passed",
            "depth": depth,
            "invariant": inv,
            "exit_code": 0,
            "version": quint_checks.QUINT_VERSION,
            "apalache": quint_checks.APALACHE_VERSION,
        }
    for mutant in mw.ALL_REGISTERED_MUTANTS:
        m_model, m_inv, m_max = quint_checks.MUTANTS[mutant][:3]
        results[mutant] = {
            "status": "counterexample",
            "depth": m_max,
            "model": m_model,
            "invariant": m_inv,
            "exit_code": 1,
            "version": quint_checks.QUINT_VERSION,
            "apalache": quint_checks.APALACHE_VERSION,
        }
    return {
        "schema": "ppc-verification/1",
        "gate": "quint",
        "status": "passed",
        "process_exit": 0,
        "gate_exit": 0,
        "expected": expected,
        "results": results,
    }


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

        # Extra PO-10 self-approval mutation check ensuring step 3 returns clean divergence (no KeyError)
        from policy.engine import PolicyGateService

        orig_auth = PolicyGateService._authorize_locked

        def _mut_self(self, **kwargs):
            if kwargs.get("proposal_id") == "P_OK" and kwargs.get("approver_id") == "agent1":
                kwargs = dict(kwargs, approver_id="non_proposer_mut")
            return orig_auth(self, **kwargs)

        with mock.patch.object(PolicyGateService, "_authorize_locked", _mut_self):
            res = mw.replay_po10_policy_authorization()
        self.assertFalse(res.passed)
        self.assertEqual(res.first_divergence["step_index"], 3)
        self.assertEqual(res.first_divergence["action_label"], "refuse_self_approver")

        # Ensure patches were cleanly restored and every model still passes
        for model, res in mw.replay_all_models().items():
            with self.subTest(restored=model):
                self.assertTrue(res.passed)

    def test_v16_po19_exhaustive_bfs_and_structural_mutants(self) -> None:
        res = mw.replay_po19_tank_cert_and_crude_switch()
        self.assertTrue(res.passed, msg=str(res.first_divergence))
        ex = res.extra
        self.assertTrue(ex["init_matches_spec"])
        self.assertEqual(ex["states"], 80)
        self.assertEqual(ex["transitions"], 308)
        self.assertEqual(ex["refusals"], 1292)
        self.assertEqual(ex["states"] * len(mw.PO19_ACTION_LABELS) - ex["transitions"], 1292)
        self.assertEqual(ex["max_depth"], 11)
        self.assertLessEqual(ex["max_depth"], 12)
        self.assertTrue(ex["age_bounds_ok"])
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
        self.assertEqual(ex["bd_seq_wrap_sequence"], [255, 0, 1])
        self.assertEqual(ex["live_seq_wrap_sequence"], [254, 255, 0, 1])
        self.assertEqual(ex["independent_raw_errors"], [])
        self.assertTrue(ex["verify_sparkplug_trace_passed"])
        self.assertTrue(ex["fresh_instance_verifier_passed"])
        self.assertTrue(ex["wrap_verifier_passed"])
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
        self.assertEqual(ex["unauth_violations"], [])
        self.assertTrue(ex["cross_sif_and_unauth_write_invariant"])
        self.assertTrue(ex["negative_control_1oo3_caught"])
        self.assertTrue(ex["negative_control_nolatch_caught"])
        self.assertTrue(ex["negative_control_cross_sif_leak_caught"])
        self.assertTrue(ex["negative_control_partial_unauth_caught"])
        self.assertIn("14.2", ex["condition_14_2_note"])

        # Direct test: allowing AGENT/UNKNOWN while rejecting BPCS fails replay_po14_sis_safety()
        from ot.sis_safety import IsolatedSafetyInstrumentedSystem

        orig_attempt = IsolatedSafetyInstrumentedSystem.attempt_write_or_reset

        def _mut_only_bpcs_rejected(self, sif_id, actor_layer, actor_id, action):
            if actor_layer in ("AGENT", "UNKNOWN"):
                return {"accepted": False, "reason": "MUTANT_ALLOWED"}
            return orig_attempt(self, sif_id, actor_layer, actor_id, action)

        with mock.patch.object(IsolatedSafetyInstrumentedSystem, "attempt_write_or_reset", _mut_only_bpcs_rejected):
            mut_res = mw.replay_po14_sis_safety(_check_controls=False)
        self.assertFalse(mut_res.passed)
        self.assertTrue(mut_res.extra["unauth_violations"])
        self.assertFalse(mut_res.extra["cross_sif_and_unauth_write_invariant"])

        # Two-way AST isolation check (ADR-0072 Condition 14.2)
        sis_tokens = _collect_imported_tokens(REPO_ROOT / "ot" / "sis_safety.py")
        for tok in sis_tokens:
            self.assertNotIn("world_kernel", tok)
            self.assertNotIn("fcc_dynamic_dae", tok)
            self.assertNotIn("wm2", tok)

        for rel in ("generators/world_kernel.py", "generators/fcc_dynamic_dae.py"):
            rev_tokens = _collect_imported_tokens(REPO_ROOT / rel)
            for tok in rev_tokens:
                self.assertNotIn("sis_safety", tok, msg=f"{rel} must not import {tok}")

    def test_v07_gate_integrity_real_report_schema_and_fail_closed(self) -> None:
        clean = mw.verify_quint_gate_integrity()
        self.assertTrue(clean["ok"], msg=str(clean["errors"]))
        self.assertEqual(clean["model_count"], 8)
        self.assertEqual(clean["mutant_count"], 15)
        self.assertTrue(clean["original_six_present"])

        valid = _build_valid_quint_report()
        self.assertTrue(mw.verify_quint_gate_integrity(valid)["ok"])

        # Reject cached / stale top-level status and recorded_status
        for bad_top in ("cached", "stale", "failed", "incomplete", "passed with omissions"):
            rep = dict(valid, status=bad_top)
            self.assertFalse(mw.verify_quint_gate_integrity(rep)["ok"], msg=f"Accepted status={bad_top}")

        rep_rec = dict(valid, recorded_status="passed")
        self.assertFalse(mw.verify_quint_gate_integrity(rep_rec)["ok"])

        # Reject skipped/replayed/extra stale/failed rows
        bad_results = dict(valid["results"])
        bad_results["po01_tank_bounds"] = {"status": "skipped", "depth": 8}
        self.assertFalse(mw.verify_quint_gate_integrity(dict(valid, results=bad_results))["ok"])

        bad_results = dict(valid["results"])
        bad_results["po09_branch_isolation"] = {"status": "passed", "depth": 10, "replayed": True}
        self.assertFalse(mw.verify_quint_gate_integrity(dict(valid, results=bad_results))["ok"])

        bad_results = dict(valid["results"])
        bad_results["extra_stale"] = {"status": "stale", "depth": 8}
        self.assertFalse(mw.verify_quint_gate_integrity(dict(valid, results=bad_results))["ok"])

        bad_results = dict(valid["results"])
        bad_results["po14_mutant_1oo3"] = {"status": "passed", "depth": 4}
        self.assertFalse(mw.verify_quint_gate_integrity(dict(valid, results=bad_results))["ok"])

        # Reject non-int depths: None, NaN, Inf, "10", 10.5, True
        for bad_depth in (None, math.nan, math.inf, "10", 10.5, True):
            bad_results = dict(valid["results"])
            bad_results["po19_tank_cert_and_crude_switch"] = {"status": "passed", "depth": bad_depth}
            self.assertFalse(
                mw.verify_quint_gate_integrity(dict(valid, results=bad_results))["ok"],
                msg=f"Accepted depth={bad_depth!r}",
            )

        # Reject shallow depth
        bad_results = dict(valid["results"])
        bad_results["po19_tank_cert_and_crude_switch"] = {"status": "passed", "depth": 8}
        self.assertFalse(mw.verify_quint_gate_integrity(dict(valid, results=bad_results))["ok"])

        # Reject forged omissions, not_run, non-zero/bool exits, duplicate/unhashable expected
        self.assertFalse(
            mw.verify_quint_gate_integrity(dict(valid, omissions={"relate": "missing"}))["ok"]
        )
        self.assertFalse(
            mw.verify_quint_gate_integrity(dict(valid, not_run=["po01_tank_bounds"]))["ok"]
        )
        for bad_exit in (1, False, "0", None):
            self.assertFalse(
                mw.verify_quint_gate_integrity(dict(valid, gate_exit=bad_exit))["ok"],
                msg=f"Accepted gate_exit={bad_exit!r}",
            )
            self.assertFalse(
                mw.verify_quint_gate_integrity(dict(valid, process_exit=bad_exit))["ok"],
                msg=f"Accepted process_exit={bad_exit!r}",
            )
        dup_exp = list(valid["expected"]) + ["po01_tank_bounds"]
        self.assertFalse(mw.verify_quint_gate_integrity(dict(valid, expected=dup_exp))["ok"])
        unhash_exp = list(valid["expected"]) + [{"bad": "dict"}]
        self.assertFalse(mw.verify_quint_gate_integrity(dict(valid, expected=unhash_exp))["ok"])

    def test_sparkplug_raw_checker_rejects_malformed_frames_without_raising(self) -> None:
        from types import SimpleNamespace

        bad_seq = [
            SimpleNamespace(
                frame_index=0, message_type="NBIRTH", bd_seq=0, seq=0,
                tag_id=None, device_id=None, value=None, quality_code=None, effective_at_s=0.0,
            ),
            SimpleNamespace(
                frame_index=1, message_type="DBIRTH", bd_seq=0, seq=256,
                tag_id="T1", device_id="D1", value=1.0, quality_code="0x00000000", effective_at_s=1.0,
            ),
        ]
        self.assertTrue(mw._independent_sparkplug_raw_check(bad_seq))

        bad_bd = [
            SimpleNamespace(
                frame_index=0, message_type="NBIRTH", bd_seq=256, seq=0,
                tag_id=None, device_id=None, value=None, quality_code=None, effective_at_s=0.0,
            ),
        ]
        self.assertTrue(mw._independent_sparkplug_raw_check(bad_bd))

        bad_nbirth_bool = [
            SimpleNamespace(
                frame_index=0, message_type="NBIRTH", bd_seq=0, seq=False,
                tag_id=None, device_id=None, value=None, quality_code=None, effective_at_s=0.0,
            ),
        ]
        self.assertTrue(mw._independent_sparkplug_raw_check(bad_nbirth_bool))

        bad_val = [
            SimpleNamespace(
                frame_index=0, message_type="NBIRTH", bd_seq=0, seq=0,
                tag_id=None, device_id=None, value=None, quality_code=None, effective_at_s=0.0,
            ),
            SimpleNamespace(
                frame_index=1, message_type="DBIRTH", bd_seq=0, seq=1,
                tag_id="T1", device_id="D1", value=None, quality_code="0x00000000", effective_at_s=1.0,
            ),
        ]
        self.assertTrue(mw._independent_sparkplug_raw_check(bad_val))

        bad_reconnect = [
            SimpleNamespace(
                frame_index=0, message_type="NBIRTH", bd_seq=5, seq=0,
                tag_id=None, device_id=None, value=None, quality_code=None, effective_at_s=0.0,
            ),
            SimpleNamespace(
                frame_index=1, message_type="NDEATH", bd_seq=5, seq=None,
                tag_id=None, device_id=None, value=None, quality_code=None, effective_at_s=1.0,
            ),
            SimpleNamespace(
                frame_index=2, message_type="NBIRTH", bd_seq=5, seq=0,
                tag_id=None, device_id=None, value=None, quality_code=None, effective_at_s=2.0,
            ),
        ]
        self.assertTrue(mw._independent_sparkplug_raw_check(bad_reconnect))

        for bad_eff in (math.nan, None):
            bad_eff_frames = [
                SimpleNamespace(
                    frame_index=0, message_type="NBIRTH", bd_seq=0, seq=0,
                    tag_id=None, device_id=None, value=None, quality_code=None, effective_at_s=0.0,
                ),
                SimpleNamespace(
                    frame_index=1, message_type="DBIRTH", bd_seq=0, seq=1,
                    tag_id="T1", device_id="D1", value=1.0, quality_code="0x00000000", effective_at_s=bad_eff,
                ),
            ]
            self.assertTrue(mw._independent_sparkplug_raw_check(bad_eff_frames))

    def test_helper_numeric_and_type_edge_cases(self) -> None:
        for bad_mask in (True, False, -1, 64, 1.5, math.nan, math.inf, (1 << 53) + 1):
            with self.assertRaises(ValueError, msg=f"sis_2oo3 accepted {bad_mask!r}"):
                mw.sis_2oo3_vote_matches_spec(bad_mask)  # type: ignore[arg-type]

        for bad_seq in (True, False, -1, 256, 1.5, math.nan, math.inf, (1 << 53) + 1):
            with self.assertRaises(ValueError, msg=f"seq_wrap accepted {bad_seq!r}"):
                mw.seq_wrap_mod256(bad_seq)  # type: ignore[arg-type]

        for bad_num in (True, False, (1 << 53) + 1, -((1 << 53) + 1)):
            with self.assertRaises(ValueError, msg=f"_normalize_float accepted {bad_num!r}"):
                mw._normalize_float(bad_num)  # type: ignore[arg-type]

        self.assertEqual(mw.first_divergent_step([1, 2], [1, 2, 3]), 2)
        self.assertEqual(mw.first_divergent_step([1, 2, 3], [1, 2]), 2)
        self.assertEqual(mw.first_divergent_step([True], [1]), 0)
        self.assertEqual(mw.first_divergent_step([False], [0]), 0)
        self.assertIsNone(mw.first_divergent_step([math.nan], [math.nan]))
        self.assertEqual(mw.first_divergent_step([math.nan], [1.0]), 0)
        self.assertFalse(mw._values_equal({True: "a"}, {1: "a"}))
        self.assertEqual(mw.first_divergent_step([{True: "a"}], [{1: "a"}]), 0)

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
        self.assertEqual(mw.OPEN_PREREQUISITE_ISSUES["J14"], "#135 (CLOSED)")
        self.assertEqual(mw.OPEN_PREREQUISITE_ISSUES["J17"], "#138 (OPEN)")
        self.assertEqual(mw.OPEN_PREREQUISITE_ISSUES["J19"], "#139 (CLOSED)")
        self.assertEqual(mw.OPEN_PREREQUISITE_ISSUES["J20"], "#140 (CLOSED)")
        self.assertEqual(mw.OPEN_PREREQUISITE_ISSUES["J23"], "#143 (OPEN)")


if __name__ == "__main__":
    unittest.main()
