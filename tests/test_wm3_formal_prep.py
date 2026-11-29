#!/usr/bin/env python3
"""WM-3 Formal-Verification Preparation Tests (PO-19, PO-20, E7, Hold-Out C/H/S/N/O).

Strictly verifies ADR-0073 compliance: ZERO WM-3 model code in generators/ while WM-2 gate is HELD.
"""
from __future__ import annotations

import hashlib
import re
import unittest
from pathlib import Path

from evaluations.wm3_acceptance_checks import (
    build_po20_non_triggered_exit_report,
    clopper_pearson_ci,
    evaluate_e7_blind_panel_results,
    validate_po20_exit_report,
    verify_wm3_holdout_crude_element_balance,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_valid_e7_protocol() -> dict:
    return {
        "reviewer_ids": ["ENG-PROC-01", "ENG-CTRL-02", "ENG-PROC-03"],
        "model_author_ids": ["AUTHOR-PPC-01"],
        "episode_ids": [f"EP-{i:02d}" for i in range(1, 21)],
        "preregistered_seed_salt_sha256": [
            hashlib.sha256(f"salt-{i}".encode("utf-8")).hexdigest() for i in range(1, 11)
        ],
        "answer_key_r2_bucket": "pearland-petroleum-hidden",
        "answer_key_prefix": "evaluation/hidden/wm3_e7_answer_key.json",
        "base_rate_withheld": True,
        "synthetic_burn_in_days": 14,
        "episode_duration_days": 6,
    }


def _make_judgments(protocol: dict, correct_count: int, *, all_synthetic: bool = False) -> list[dict]:
    rows = []
    idx = 0
    for r in protocol["reviewer_ids"]:
        for ep in protocol["episode_ids"]:
            truth = "SYNTHETIC" if all_synthetic else ("REAL" if int(ep.split("-")[1]) <= 10 else "SYNTHETIC")
            pred = truth if idx < correct_count else ("SYNTHETIC" if truth == "REAL" else "REAL")
            rows.append({
                "reviewer_id": r,
                "episode_id": ep,
                "predicted_label": pred,
                "ground_truth_label": truth,
            })
            idx += 1
    return rows


class TestWM3FormalPrep(unittest.TestCase):
    def test_adr0073_zero_wm3_model_code_in_generators(self) -> None:
        # Recursive regex scan over generators/**/*.py confirming ZERO WM-3 model code exists while WM-2 is HELD
        wm3_patterns = (
            re.compile(r"ebert.?panchal", re.IGNORECASE),
            re.compile(r"\bwabt\b", re.IGNORECASE),
            re.compile(r"\becat\b", re.IGNORECASE),
            re.compile(r"peng.?robinson", re.IGNORECASE),
            re.compile(r"fouling", re.IGNORECASE),
            re.compile(r"wm.?3", re.IGNORECASE),
            re.compile(r"plantwide.?aging", re.IGNORECASE),
            re.compile(r"crude.?switch.?thermo", re.IGNORECASE),
        )
        py_files = sorted((REPO_ROOT / "generators").rglob("*.py"))
        self.assertGreaterEqual(len(py_files), 1, "Expected Python files under generators/")
        for py_file in py_files:
            text = py_file.read_text(encoding="utf-8")
            for pat in wm3_patterns:
                self.assertIsNone(pat.search(text), f"Found WM-3 pattern {pat.pattern!r} in {py_file}")

        # Verify PO-19 Quint spec and all 3 registered PO-19 mutants in check_quint.sh
        qnt = REPO_ROOT / "verification" / "quint" / "po19_tank_cert_and_crude_switch.qnt"
        self.assertTrue(qnt.exists())
        check_qnt = (REPO_ROOT / "scripts" / "check_quint.sh").read_text(encoding="utf-8")
        self.assertIn("verification/quint/po19_tank_cert_and_crude_switch.qnt:safety_all:10", check_qnt)
        self.assertIn("po19_mutant_close_before_open", check_qnt)
        self.assertIn("po19_mutant_uncertified_feed", check_qnt)
        self.assertIn("po19_mutant_double_switch", check_qnt)

    def test_e7_clopper_pearson_exact_and_fail_closed_protocol(self) -> None:
        # Exact Clopper-Pearson formula check: upper bound for k=0, n=60, alpha=0.05 equals 1 - 0.025**(1/60)
        lo0, hi0 = clopper_pearson_ci(0, 60, alpha=0.05)
        self.assertEqual(lo0, 0.0)
        self.assertAlmostEqual(hi0, 1.0 - (0.025 ** (1.0 / 60.0)), places=12)

        lo1, hi1 = clopper_pearson_ci(60, 60, alpha=0.05)
        self.assertAlmostEqual(lo1, 0.025 ** (1.0 / 60.0), places=12)
        self.assertEqual(hi1, 1.0)

        proto = _make_valid_e7_protocol()
        # 36/60 = 60.0% passes
        res_pass = evaluate_e7_blind_panel_results(proto, _make_judgments(proto, 36))
        self.assertTrue(res_pass["protocol_valid"], res_pass)
        self.assertTrue(res_pass["passed"], res_pass)
        self.assertEqual(res_pass["total_judgments"], 60)

        # 37/60 = 61.67% fails (> 60% owner threshold)
        res_fail = evaluate_e7_blind_panel_results(proto, _make_judgments(proto, 37))
        self.assertTrue(res_fail["protocol_valid"])
        self.assertFalse(res_fail["passed"])

        # Mutant: all-synthetic ground truth key rejected
        res_all_syn = evaluate_e7_blind_panel_results(proto, _make_judgments(proto, 30, all_synthetic=True))
        self.assertFalse(res_all_syn["protocol_valid"])
        self.assertFalse(res_all_syn["passed"])

        # Mutant: inconsistent ground truth label for same episode across reviewers rejected
        bad_j = _make_judgments(proto, 30)
        bad_j[0]["ground_truth_label"] = "SYNTHETIC"
        res_incons = evaluate_e7_blind_panel_results(proto, bad_j)
        self.assertFalse(res_incons["protocol_valid"])

        # Mutant: missing model_author_ids rejected
        proto_no_auth = dict(proto, model_author_ids=[])
        self.assertFalse(evaluate_e7_blind_panel_results(proto_no_auth, _make_judgments(proto, 30))["protocol_valid"])

        # Mutant: string "false" for base_rate_withheld rejected (no truthy bool coercion!)
        proto_str = dict(proto, base_rate_withheld="false")
        self.assertFalse(evaluate_e7_blind_panel_results(proto_str, _make_judgments(proto, 30))["protocol_valid"])

    def test_wm3_holdout_crude_chsno_balance_and_mutants(self) -> None:
        good_window = [
            {
                "control_volume_id": "CDU-100-HOLDOUT-CRUDE-SWITCH",
                "mass_thru_kg": 1_000_000.0,
                "balances": {
                    "mass": {"in_kg": 1_000_000.0, "out_kg": 995_000.0, "accum_kg": 4_500.0, "loss_kg": 500.0},
                    "C": {"in_kg": 850_000.0, "out_kg": 845_750.0, "accum_kg": 3_825.0, "loss_kg": 425.0},
                    "H": {"in_kg": 125_000.0, "out_kg": 124_375.0, "accum_kg": 562.5, "loss_kg": 62.5},
                    "S": {"in_kg": 18_000.0, "out_kg": 17_910.0, "accum_kg": 81.0, "loss_kg": 9.0},
                    "N": {"in_kg": 3_000.0, "out_kg": 2_985.0, "accum_kg": 13.5, "loss_kg": 1.5},
                    "O": {"in_kg": 4_000.0, "out_kg": 3_980.0, "accum_kg": 18.0, "loss_kg": 2.0},
                },
            }
        ]
        ok = verify_wm3_holdout_crude_element_balance(good_window)
        self.assertTrue(ok["passed"], ok)

        # Mutant 1: non-conserving sulfur (+0.05 kg error -> 5e-8 > 1e-9) fails
        bad_s = [
            {
                "control_volume_id": "CDU-100-SULFUR-MUTANT",
                "mass_thru_kg": 1_000_000.0,
                "balances": {
                    **good_window[0]["balances"],
                    "S": {"in_kg": 18_000.0, "out_kg": 17_910.05, "accum_kg": 81.0, "loss_kg": 9.0},
                },
            }
        ]
        self.assertFalse(verify_wm3_holdout_crude_element_balance(bad_s)["passed"])

        # Mutant 2: inflated mass_thru_kg attempting to mask residual fails
        inflated = [dict(good_window[0], mass_thru_kg=1e12)]
        self.assertFalse(verify_wm3_holdout_crude_element_balance(inflated)["passed"])

    def test_po20_non_triggered_and_triggered_branches(self) -> None:
        rep = build_po20_non_triggered_exit_report()
        self.assertTrue(validate_po20_exit_report(rep)["valid"])

        # Missing boolean keys must fail closed (not default into non-triggered)
        self.assertFalse(validate_po20_exit_report({"po_id": "PO-20", "canonical_truth_write_prohibited": True})["valid"])

        # Valid triggered surrogate exit report passes
        valid_surr = {
            "po_id": "PO-20",
            "surrogate_shipped": True,
            "po20_triggered": True,
            "po20_register_status": "accepted with conditions",
            "surrogate_artifacts": ["surrogate_v1.onnx"],
            "canonical_truth_write_prohibited": True,
            "output_provenance_class": "ESTIMATED",
            "out_of_box_refused": True,
            "yields_in_unit_interval": True,
            "max_yield_sum_error": 1e-7,
            "mean_error_pct_span": 0.45,
            "max_error_pct_span": 1.15,
            "temperatures_within_eu_range": True,
        }
        self.assertTrue(validate_po20_exit_report(valid_surr)["valid"])

        # Mutants on non-triggered branch: wrong status, non-empty artifacts, triggered=True -> all fail
        self.assertFalse(validate_po20_exit_report(dict(rep, po20_register_status="accepted"))["valid"])
        self.assertFalse(validate_po20_exit_report(dict(rep, surrogate_artifacts=["x.onnx"]))["valid"])
        self.assertFalse(validate_po20_exit_report(dict(rep, po20_triggered=True))["valid"])

        # Mutants on triggered branch: pin every registered PO-20 upper limit (1e-6, 1.0%, 2.0%) plus lower/flag bounds
        self.assertFalse(validate_po20_exit_report(dict(valid_surr, max_yield_sum_error=1.1e-6))["valid"])
        self.assertFalse(validate_po20_exit_report(dict(valid_surr, mean_error_pct_span=1.01))["valid"])
        self.assertFalse(validate_po20_exit_report(dict(valid_surr, max_error_pct_span=2.01))["valid"])
        self.assertFalse(validate_po20_exit_report(dict(valid_surr, mean_error_pct_span=-0.1))["valid"])
        self.assertFalse(validate_po20_exit_report(dict(valid_surr, yields_in_unit_interval=False))["valid"])
        self.assertFalse(validate_po20_exit_report(dict(valid_surr, temperatures_within_eu_range=False))["valid"])
        self.assertFalse(validate_po20_exit_report(dict(valid_surr, out_of_box_refused=False))["valid"])
        self.assertFalse(validate_po20_exit_report(dict(valid_surr, output_provenance_class="SYNTHETIC"))["valid"])
        self.assertFalse(validate_po20_exit_report(dict(valid_surr, canonical_truth_write_prohibited=False))["valid"])


if __name__ == "__main__":
    unittest.main()
