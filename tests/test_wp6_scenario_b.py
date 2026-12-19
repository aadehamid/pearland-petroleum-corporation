#!/usr/bin/env python3
"""Tests for WP-6 Scenario B (S2-* crude-quality rejection & delayed lab correction restatement)."""
from __future__ import annotations

from pathlib import Path
import unittest

import yaml

from evaluations.scenario_b_slice import run_scenario_b_walkthrough

REPO_ROOT = Path(__file__).resolve().parents[1]
EPM_BINDINGS_PATH = REPO_ROOT / "semantic" / "mappings" / "epm_kpi_bindings.yaml"


class TestWP6ScenarioB(unittest.TestCase):
    def test_scenario_b_s2_timeline_idempotency_and_zero_temporal_leakage(self):
        ev = run_scenario_b_walkthrough()
        self.assertEqual(ev["qualification_verdict"], "QUALIFIED_PROVISIONAL")
        self.assertEqual(ev["provenance_class"], "SYNTHETIC")

        # INT-RETRY-01 & EQ-02: Crash Point 1 + duplicate S2-M1 yields exactly 500 bbl in TK-101H, never 1000 bbl
        self.assertAlmostEqual(ev["tank_tk101h_bbl"], 500.0, places=9)
        self.assertAlmostEqual(ev["tank_mass_residual_kg"], 0.0, places=9)
        self.assertEqual(ev["delta_movement_row_count"], 1)
        self.assertEqual(ev["quarantine_count"], 1)
        self.assertEqual(ev["m1_outcomes"]["first"], "APPLIED")
        self.assertEqual(ev["m1_outcomes"]["duplicate"], "IDEMPOTENT_DUPLICATE")
        self.assertEqual(ev["m1_outcomes"]["conflict"], "CONFLICT_QUARANTINED")
        self.assertEqual(ev["m1_outcomes"]["delta_publish"], "PUBLISHED")
        self.assertEqual(ev["m1_outcomes"]["delta_publish_retry"], "IDEMPOTENT_ALREADY_PUBLISHED")
        self.assertEqual(ev["watermarks"]["published_seq"], 1)

        # Every emitted KPI row MUST come from semantic/mappings/epm_kpi_bindings.yaml (ADR-0060 Q1)
        epm_doc = yaml.safe_load(EPM_BINDINGS_PATH.read_text(encoding="utf-8"))
        registered_kpis = {
            (b["kpi"], b["measure_class"], b["epm_artifact"])
            for b in epm_doc["bindings"]
            if "kpi" in b
        }
        self.assertEqual(len(ev["kpi_rows"]), 2)
        for row in ev["kpi_rows"]:
            self.assertIn((row["kpi_name"], row["measure_class"], row["epm_artifact"]), registered_kpis)

        # Sharp SCENARIO-001 §3 boundary probes with independent assay vs analytical-release clocks:
        # 09:25 (S2-P1 published 09:20, delivered 09:30; S2-L1 delivered 09:50) -> both UNRESOLVED
        self.assertEqual(ev["pre_receipt_0925"]["status"], "UNRESOLVED")
        self.assertIsNone(ev["pre_receipt_0925"]["payload"])
        self.assertEqual(ev["pre_receipt_0925"]["release_status"], "UNRESOLVED")
        self.assertIsNone(ev["pre_receipt_0925"]["release_id"])

        # 09:47 (S2-P1 delivered 09:30 <= 09:47; S2-L1 published 09:45, delivered 09:50 > 09:47):
        # assay MUST resolve as S2-P1 / QUALITY_HOLD while analytical release stays UNRESOLVED
        self.assertEqual(ev["pre_release_delivery_0947"]["status"], "RESOLVED")
        self.assertEqual(ev["pre_release_delivery_0947"]["publication_id"], "S2-P1")
        self.assertEqual(ev["pre_release_delivery_0947"]["payload"]["disposition"], "QUALITY_HOLD")
        self.assertEqual(ev["pre_release_delivery_0947"]["release_status"], "UNRESOLVED")
        self.assertIsNone(ev["pre_release_delivery_0947"]["release_id"])

        # 10:00 decision S2-D1 sees failed S2-P1 + S2-L1 with exact canonical effective/published times
        self.assertEqual(ev["decision_s2_d1_1000"]["status"], "RESOLVED")
        self.assertEqual(ev["decision_s2_d1_1000"]["publication_id"], "S2-P1")
        self.assertEqual(ev["decision_s2_d1_1000"]["release_status"], "RESOLVED")
        self.assertEqual(ev["decision_s2_d1_1000"]["release_id"], "S2-L1")
        self.assertEqual(ev["decision_s2_d1_1000"]["effective_at_utc"], "2026-06-15T08:00:00Z")
        self.assertEqual(ev["decision_s2_d1_1000"]["published_at_utc"], "2026-06-15T09:20:00Z")
        self.assertEqual(ev["decision_s2_d1_1000"]["payload"]["disposition"], "QUALITY_HOLD")

        # 13:12 (S2-P2 delivered 13:00 <= 13:12; S2-L2 published 13:10, delivered 13:15 > 13:12):
        # assay MUST resolve as S2-P2 / RELEASE while analytical release stays S2-L1
        self.assertEqual(ev["pre_release_1312"]["status"], "RESOLVED")
        self.assertEqual(ev["pre_release_1312"]["publication_id"], "S2-P2")
        self.assertEqual(ev["pre_release_1312"]["payload"]["disposition"], "RELEASE")
        self.assertEqual(ev["pre_release_1312"]["release_status"], "RESOLVED")
        self.assertEqual(ev["pre_release_1312"]["release_id"], "S2-L1")

        # 13:15 sees restated passing S2-P2 + S2-L2
        self.assertEqual(ev["restated_1315"]["status"], "RESOLVED")
        self.assertEqual(ev["restated_1315"]["publication_id"], "S2-P2")
        self.assertEqual(ev["restated_1315"]["release_status"], "RESOLVED")
        self.assertEqual(ev["restated_1315"]["release_id"], "S2-L2")
        self.assertEqual(ev["restated_1315"]["effective_at_utc"], "2026-06-15T08:00:00Z")
        self.assertEqual(ev["restated_1315"]["published_at_utc"], "2026-06-15T12:30:00Z")
        self.assertEqual(ev["restated_1315"]["payload"]["disposition"], "RELEASE")

        # Replay at 10:00 after 13:15 restatement reproduces S2-D1 identically with ZERO leakage of S2-P2/S2-L2
        self.assertTrue(ev["replay_exact_match"])

        # Unauthorized role sees opaque UNRESOLVED with zero payload disclosure
        self.assertEqual(ev["unauthorized_view"]["status"], "UNRESOLVED")
        self.assertIsNone(ev["unauthorized_view"]["payload"])
        self.assertEqual(ev["unauthorized_view"]["release_status"], "UNRESOLVED")
        self.assertIsNone(ev["unauthorized_view"]["release_id"])

        # Determinism check: second independent run produces identical evidence SHA-256
        report: dict = {}
        ev2 = run_scenario_b_walkthrough(gate_report=report)
        self.assertEqual(ev["evidence_sha256"], ev2["evidence_sha256"])

        # J08 (#129): physical and usable balances at both S2-L1 and S2-L2 match the release gate.
        self.assertEqual(report["lot_release_gates"]["S2-L1"]["disposition"], "QUALITY_HOLD")
        self.assertEqual(report["lot_release_gates"]["S2-L2"]["disposition"], "RELEASE")
        self.assertAlmostEqual(report["balances"]["S2-L1"]["physical_bbl"], 500.0, places=9)
        self.assertEqual(report["balances"]["S2-L1"]["usable_bbl"], 0.0)
        self.assertAlmostEqual(report["balances"]["S2-L2"]["physical_bbl"], 500.0, places=9)
        self.assertAlmostEqual(report["balances"]["S2-L2"]["usable_bbl"], 500.0, places=9)
        kpis_by_rel = {r["release_id"]: r["value"] for r in ev["kpi_rows"]}
        self.assertEqual(kpis_by_rel["S2-L1"], 0.0)
        self.assertAlmostEqual(kpis_by_rel["S2-L2"], 500.0 / 180000.0, places=12)

        # Custom positive basis_denominator flows consistently through gate validation and KPI calculation.
        custom_report: dict = {}
        custom_ev = run_scenario_b_walkthrough(
            s2_p2_overrides={"basis_denominator": 90000.0}, gate_report=custom_report
        )
        custom_kpis = {r["release_id"]: r["value"] for r in custom_ev["kpi_rows"]}
        self.assertAlmostEqual(custom_kpis["S2-L2"], 500.0 / 90000.0, places=12)

    def test_scenario_b_blocks_usable_stock_on_invalid_s2_p2_release(self):
        cases = [
            ("wrong_lot", {"disposition_lot_id": "LOT-99"}, "LOT_MISMATCH"),
            ("passing_assay_alone", {"disposition_status": "PENDING"}, "MISSING_INDEPENDENT_RELEASE"),
            ("failed_retest", {"is_retest_failed": True}, "FAILED_RETEST"),
            ("stale_certificate", {"certificate_stale": True}, "STALE_CERTIFICATE"),
            ("missing_method", {"observed_methods": ("ASTM_D4294",)}, "MISSING_REQUIRED_METHOD"),
            ("wrong_revision", {"disposition_assay_revision": 1}, "REVISION_MISMATCH"),
            ("zero_denominator", {"basis_denominator": 0.0}, "INVALID_BASIS_DENOMINATOR"),
            ("changed_quantity", {"quantity_bbl": 1000.0}, "RECEIPT_QUANTITY_MISMATCH"),
            ("wrong_basis", {"quantity_basis": "kg"}, "UNSUPPORTED_QUANTITY_BASIS"),
            ("ulsd_grade_on_cdu_route", {"grade": "ULSD", "treatment": "DHT_HYDROTREATED", "disposition_treatment": "DHT_HYDROTREATED"}, "FORBIDDEN_ROUTE"),
        ]
        for label, overrides, expected_reason in cases:
            with self.subTest(case=label):
                report: dict = {}
                ev = run_scenario_b_walkthrough(s2_p2_overrides=overrides, gate_report=report)
                gate = report["lot_release_gates"]["S2-L2"]
                self.assertEqual(gate["disposition"], "QUALITY_HOLD")
                self.assertIn(expected_reason, gate["reasons"])
                self.assertAlmostEqual(report["balances"]["S2-L2"]["physical_bbl"], 500.0, places=9)
                self.assertEqual(report["balances"]["S2-L2"]["usable_bbl"], 0.0)
                kpis_by_rel = {r["release_id"]: r["value"] for r in ev["kpi_rows"]}
                self.assertEqual(kpis_by_rel["S2-L1"], 0.0)
                self.assertEqual(kpis_by_rel["S2-L2"], 0.0)
                self.assertEqual(ev["pre_release_1312"]["payload"]["disposition"], "QUALITY_HOLD")
                self.assertEqual(ev["restated_1315"]["payload"]["disposition"], "QUALITY_HOLD")
                self.assertEqual(ev["restated_1315"]["release_payload"]["lot_disposition"], "QUALITY_HOLD")

    def test_evaluate_scenario_b_lot_gates_numeric_boundaries(self):
        from evaluations.scenario_b_slice import evaluate_scenario_b_lot_gates

        # Exact crude sulfur limit passes.
        _, ok_gate, _, ok_days = evaluate_scenario_b_lot_gates(500.0, max_crude_sulfur_wt_pct=2.60, s2_p2_sulfur_wt_pct=2.60)
        self.assertEqual(ok_gate["disposition"], "RELEASE")
        self.assertAlmostEqual(ok_days, 500.0 / 180000.0, places=12)

        # Every invalid sulfur or limit input fails closed without overflowing.
        invalid_cases = [
            ("over_limit", {"max_crude_sulfur_wt_pct": 2.60, "s2_p2_sulfur_wt_pct": 2.60 + 1e-9}),
            ("negative_sulfur", {"max_crude_sulfur_wt_pct": 2.60, "s2_p2_sulfur_wt_pct": -0.1}),
            ("nan_sulfur", {"max_crude_sulfur_wt_pct": 2.60, "s2_p2_sulfur_wt_pct": float("nan")}),
            ("inf_sulfur", {"max_crude_sulfur_wt_pct": 2.60, "s2_p2_sulfur_wt_pct": float("inf")}),
            ("inf_limit", {"max_crude_sulfur_wt_pct": float("inf"), "s2_p2_sulfur_wt_pct": 3.45}),
            ("bool_limit", {"max_crude_sulfur_wt_pct": True, "s2_p2_sulfur_wt_pct": 1.0}),
            ("huge_int_sulfur", {"max_crude_sulfur_wt_pct": 2.60, "s2_p2_sulfur_wt_pct": 10**400}),
            ("precision_loss_int", {"max_crude_sulfur_wt_pct": 2**53, "s2_p2_sulfur_wt_pct": 2**53 + 1}),
        ]
        for label, kw in invalid_cases:
            with self.subTest(case=label):
                _, l2_gate, _, l2_days = evaluate_scenario_b_lot_gates(500.0, **kw)
                self.assertEqual(l2_gate["disposition"], "QUALITY_HOLD")
                self.assertEqual(l2_gate["usable_bbl"], 0.0)
                self.assertEqual(l2_days, 0.0)

        # Overflowing cover-days quotient fails closed instead of emitting inf.
        _, ov_gate, _, ov_days = evaluate_scenario_b_lot_gates(
            1e300,
            s2_p2_overrides={"basis_denominator": 1e-300},
        )
        self.assertEqual(ov_gate["disposition"], "QUALITY_HOLD")
        self.assertIn("INVALID_COVER_DAYS", ov_gate["reasons"])
        self.assertEqual(ov_gate["usable_bbl"], 0.0)
        self.assertEqual(ov_days, 0.0)


if __name__ == "__main__":
    unittest.main()
