#!/usr/bin/env python3
"""Unit and real-vintage tests for J15 crude inlet reconciliation (PPC issue #136)."""
from __future__ import annotations

from dataclasses import FrozenInstanceError
import json
from pathlib import Path
import unittest

import yaml

from generators import crude_inlet_reconciliation as j15

REPO_ROOT = Path(__file__).resolve().parent.parent
EQUINOR_VINTAGE_PATH = REPO_ROOT / "fixtures" / "golden" / "equinor_crude_assays_vintage.json"
DESIGN_BASIS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_design_basis.yaml"


def _load_vintage() -> dict:
    return json.loads(EQUINOR_VINTAGE_PATH.read_text(encoding="utf-8"))


def _snapshot_from_equinor_entry(
    entry: dict,
    *,
    split_role: str,
    assay_version: str = "2026-11-29",
    received_at_utc: str = "2026-11-29T23:11:28Z",
    custody: str = "Equinor public assay -> pearland-petroleum-corp R2 vintage",
    retest_reason: str | None = None,
    raw_tokens: dict | None = None,
) -> j15.FrozenCrudeAssaySnapshot:
    wm = entry["derived_wm3_assay"]
    obs = entry["observed_properties"]
    cuts = entry["observed_tbp_cuts"]
    intervals = [(c["cut_label"], str(c["start_c"]), str(c["end_c"])) for c in cuts]
    d03 = j15.build_d03_coverage_and_missingness(cuts, raw_tokens=raw_tokens)
    return j15.freeze_crude_assay_snapshot(
        assay_id=entry["assay_id"],
        assay_version=assay_version,
        split_role=split_role,
        mass_basis="MASS_WT_FRAC",
        bulk_measured={
            "api_gravity": obs["api_gravity"],
            "density_15c_g_cc": obs["density_15c_g_cc"],
            "c_wt_frac": wm["c_wt_frac"],
            "h_wt_frac": wm["h_wt_frac"],
            "s_wt_frac": wm["s_wt_frac"],
            "n_wt_frac": wm["n_wt_frac"],
            "o_wt_frac": wm["o_wt_frac"],
        },
        native_intervals=intervals,
        cut_rows=cuts,
        field_provenance=entry["field_provenance"],
        method_by_property={
            "s_wt_frac": "ASTM D4294 / Equinor Summary Total Sulphur",
            "n_wt_frac": "ASTM D4629 / Equinor Summary Total Nitrogen",
            "density_15c_g_cc": "ASTM D4052 / Equinor Summary Density @ 15C",
            "observed_tbp_cuts": "ASTM D2892 + ASTM D5236",
        },
        reporting_limits={"hydrogen_wt_pct": 0.1, "nitrogen_ppm": 0.5, "sulphur_wt_pct": 0.0005},
        uncertainty={"s_wt_frac_rel": 0.02, "n_wt_frac_rel": 0.05, "h_wt_frac_abs_wt_pct": 0.15},
        sample_time_utc=entry["metadata"]["sample_date"],
        assay_time_utc=entry["metadata"]["assay_date"],
        issue_time_utc=entry["metadata"]["issue_date"],
        received_at_utc=received_at_utc,
        custody=custody,
        retest_reason=retest_reason,
        missingness_records=d03["missingness_records"],
        coverage_wt_pct=d03["coverage_wt_pct"],
    )


class TestJ15CrudeInletReconciliation(unittest.TestCase):
    def test_freeze_before_shift_is_immutable_and_validates_inputs(self) -> None:
        vintage = _load_vintage()
        mars = vintage["assays"]["mars"]
        obs = mars["observed_properties"]
        wm = mars["derived_wm3_assay"]
        cuts = json.loads(json.dumps(mars["observed_tbp_cuts"]))
        intervals = [(c["cut_label"], str(c["start_c"]), str(c["end_c"])) for c in cuts]
        bulk = {"s_wt_frac": wm["s_wt_frac"], "api_gravity": obs["api_gravity"]}
        prov = dict(mars["field_provenance"])

        snap = j15.freeze_crude_assay_snapshot(
            assay_id=mars["assay_id"],
            assay_version="2026-11-29",
            split_role="CALIBRATION",
            mass_basis="MASS_WT_FRAC",
            bulk_measured=bulk,
            native_intervals=intervals,
            cut_rows=cuts,
            field_provenance=prov,
            sample_time_utc="2025-03-24T00:00:00Z",
            assay_time_utc="2025-04-17T00:00:00Z",
            issue_time_utc="2025-04-28T00:00:00Z",
            received_at_utc="2026-11-29T23:11:28Z",
            custody="Equinor public assay archive",
            retest_reason="initial receipt",
        )
        orig_sha = snap.content_sha256
        orig_bulk_s = snap.bulk_measured["s_wt_frac"]
        orig_cut_y = snap.cut_rows[0]["yield_wt_pct"]

        # Mutate caller's dicts/lists (simulating downstream cut shifting)
        bulk["s_wt_frac"] = 0.99
        cuts[0]["yield_wt_pct"] = 99.0
        intervals[0] = ("IBP-C4", "IBP", "100")

        self.assertEqual(snap.content_sha256, orig_sha)
        self.assertEqual(snap.bulk_measured["s_wt_frac"], orig_bulk_s)
        self.assertEqual(snap.cut_rows[0]["yield_wt_pct"], orig_cut_y)

        # Direct mutation on snapshot raises FrozenInstanceError / TypeError
        with self.assertRaises(FrozenInstanceError):
            snap.assay_version = "mutated"  # type: ignore[misc]
        with self.assertRaises(TypeError):
            snap.bulk_measured["s_wt_frac"] = 0.5  # type: ignore[index]
        with self.assertRaises(TypeError):
            snap.cut_rows[0]["yield_wt_pct"] = 0.5  # type: ignore[index]

        # Wrong mass basis rejected
        with self.assertRaises(ValueError):
            j15.freeze_crude_assay_snapshot(
                assay_id="BAD",
                assay_version="1",
                split_role="CALIBRATION",
                mass_basis="VOL_FRAC",
                bulk_measured={"s_wt_frac": 0.02},
                native_intervals=[("A", "65", "100")],
                cut_rows=[{"cut_label": "A", "yield_wt_pct": 100.0}],
                field_provenance={"s_wt_frac": "OBSERVED"},
            )

        # Overlapping intervals rejected
        with self.assertRaises(ValueError):
            j15.freeze_crude_assay_snapshot(
                assay_id="OVERLAP",
                assay_version="1",
                split_role="CALIBRATION",
                mass_basis="MASS_WT_FRAC",
                bulk_measured={"s_wt_frac": 0.02},
                native_intervals=[("A", "65", "150"), ("B", "100", "200")],
                cut_rows=[
                    {"cut_label": "A", "yield_wt_pct": 50.0},
                    {"cut_label": "B", "yield_wt_pct": 50.0},
                ],
                field_provenance={"s_wt_frac": "OBSERVED"},
            )

        # Non-finite bulk measurement rejected
        with self.assertRaises(ValueError):
            j15.freeze_crude_assay_snapshot(
                assay_id="NAN",
                assay_version="1",
                split_role="CALIBRATION",
                mass_basis="MASS_WT_FRAC",
                bulk_measured={"s_wt_frac": float("nan")},
                native_intervals=[("A", "65", "100")],
                cut_rows=[{"cut_label": "A", "yield_wt_pct": 100.0}],
                field_provenance={"s_wt_frac": "OBSERVED"},
            )

    def test_bulk_sulfur_perturbation_with_fixed_cuts_flags_discrepancy(self) -> None:
        inlet_kg = 1_000_000.0
        cuts = [
            {"cut_label": "LIGHT", "yield_wt_frac": 0.40, "s_wt_frac": 0.005},
            {"cut_label": "HEAVY", "yield_wt_frac": 0.60, "s_wt_frac": 0.030},
        ]
        # True cut-weighted S = 0.4*0.005 + 0.6*0.030 = 0.020 (20,000 kg)
        matched = j15.reconcile_crude_inlet_vs_cuts(
            inlet_mass_kg=inlet_kg,
            bulk_element_wt_frac={"S": 0.020},
            cut_rows=cuts,
            sulfur_tol_wt_frac=1e-9,
        )
        self.assertTrue(matched["reconciled"])
        self.assertFalse(matched["bulk_vs_cuts_discrepancy"])
        self.assertAlmostEqual(matched["sulfur_residual_kg"], 0.0, places=9)

        # Perturb bulk sulfur to 0.025 (25,000 kg) while holding cut shares fixed
        perturbed = j15.reconcile_crude_inlet_vs_cuts(
            inlet_mass_kg=inlet_kg,
            bulk_element_wt_frac={"S": 0.025},
            cut_rows=cuts,
            sulfur_tol_wt_frac=1e-6,
        )
        self.assertFalse(perturbed["reconciled"])
        self.assertTrue(perturbed["bulk_vs_cuts_discrepancy"])
        self.assertAlmostEqual(perturbed["sulfur_residual_kg"], -5000.0, places=6)
        self.assertAlmostEqual(perturbed["sulfur_delta_wt_frac"], -0.005, places=9)

        delta = j15.reconcile_bulk_sulfur_delta(0.025, 0.020, tol_wt_frac=1e-6)
        self.assertFalse(delta["reconciled"])
        self.assertTrue(delta["bulk_vs_cuts_discrepancy"])
        self.assertAlmostEqual(delta["delta_wt_frac"], -0.005, places=9)

    def test_real_design_basis_medium_sour_sulfur_discrepancy(self) -> None:
        design_basis = yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))
        medium = next(a for a in design_basis["crude_assays"] if a["id"] == "ASSAY-MEDIUM-SOUR")

        # Convert volumetric cuts to mass-weighted cuts using sg_60_60
        cut_masses = [c["vol_pct"] * c["sg_60_60"] for c in medium["cuts"]]
        total_mass = sum(cut_masses)
        cut_rows = [
            {
                "cut_label": c["name"],
                "mass_kg": m,
                "sulfur_wt_pct": c["sulfur_wt_pct"],
            }
            for c, m in zip(medium["cuts"], cut_masses)
        ]

        res = j15.reconcile_crude_inlet_vs_cuts(
            inlet_mass_kg=total_mass,
            bulk_element_wt_frac={"S": medium["target_sulfur_wt_pct"] / 100.0},
            cut_rows=cut_rows,
            sulfur_tol_wt_frac=1e-6,  # 1e-4 wt% = 1e-6 wt frac
        )
        cut_weighted_s_wt_pct = (res["cuts_element_kg"]["S"] / total_mass) * 100.0
        self.assertAlmostEqual(medium["target_sulfur_wt_pct"], 1.60, places=6)
        self.assertAlmostEqual(cut_weighted_s_wt_pct, 1.601429, places=5)
        self.assertFalse(res["reconciled"])
        self.assertTrue(res["bulk_vs_cuts_discrepancy"])
        self.assertGreater(res["sulfur_residual_kg"], 0.0)

    def test_similar_equinor_grades_donor_transfer_conservation_and_chain_bound(self) -> None:
        vintage = _load_vintage()
        mars = vintage["assays"]["mars"]
        sgc = vintage["assays"]["southern_green_canyon"]
        mars_wm = mars["derived_wm3_assay"]
        sgc_wm = sgc["derived_wm3_assay"]

        # Distinct measured bulk loads for two similar Gulf Coast sour crudes
        self.assertNotEqual(mars_wm["api_gravity"], sgc_wm["api_gravity"])
        self.assertNotEqual(mars_wm["s_wt_frac"], sgc_wm["s_wt_frac"])
        self.assertNotEqual(mars_wm["n_wt_frac"], sgc_wm["n_wt_frac"])
        self.assertNotEqual(mars_wm["v_ppmw"], sgc_wm["v_ppmw"])

        mars_mass = 1_000_000.0
        mars_els = {
            "C": mars_mass * mars_wm["c_wt_frac"],
            "H": mars_mass * mars_wm["h_wt_frac"],
            "S": mars_mass * mars_wm["s_wt_frac"],
            "N": mars_mass * mars_wm["n_wt_frac"],
            "O": mars_mass * mars_wm["o_wt_frac"],
        }
        sgc_mass = 500_000.0
        sgc_els = {
            "C": sgc_mass * sgc_wm["c_wt_frac"],
            "H": sgc_mass * sgc_wm["h_wt_frac"],
            "S": sgc_mass * sgc_wm["s_wt_frac"],
            "N": sgc_mass * sgc_wm["n_wt_frac"],
            "O": sgc_mass * sgc_wm["o_wt_frac"],
        }

        # Step 1: Mars transfers 250,000 kg (mass + C/H/S/N/O) to SGC blend tank
        leg1 = j15.transfer_donor_mass_and_elements(
            mars_mass,
            mars_els,
            250_000.0,
            donor_sg=mars["observed_properties"]["density_15c_g_cc"],
        )
        self.assertAlmostEqual(
            leg1["transfer_kg"] + leg1["remaining_donor_mass_kg"],
            mars_mass,
            delta=1e-12,
        )
        for el in ("C", "H", "S", "N", "O"):
            self.assertAlmostEqual(
                leg1["transferred_elements_kg"][el] + leg1["remaining_donor_elements_kg"][el],
                mars_els[el],
                delta=1e-12,
            )
        expected_vol = 250_000.0 / (mars["observed_properties"]["density_15c_g_cc"] * 1000.0)
        self.assertAlmostEqual(leg1["transfer_volume_m3"], expected_vol, places=9)

        # Step 2: Receive into SGC tank, then reject over-export beyond actual donor inlet mass
        combined_mass = sgc_mass + leg1["transfer_kg"]
        combined_els = {el: sgc_els[el] + leg1["transferred_elements_kg"][el] for el in ("C", "H", "S", "N", "O")}

        with self.assertRaises(ValueError):
            j15.transfer_donor_mass_and_elements(
                combined_mass,
                combined_els,
                combined_mass + 1.0,
                donor_sg=sgc["observed_properties"]["density_15c_g_cc"],
            )

        # Chained receive-then-over-export bound by actual Mars inlet leg (250,000 kg)
        with self.assertRaises(ValueError):
            j15.transfer_donor_mass_and_elements(
                combined_mass,
                combined_els,
                300_000.0,
                donor_inlet_limit_kg=leg1["transfer_kg"],
            )

        # Valid bounded export within inlet limit conserves all 5 elements
        leg2 = j15.transfer_donor_mass_and_elements(
            combined_mass,
            combined_els,
            200_000.0,
            donor_inlet_limit_kg=leg1["transfer_kg"],
            donor_sg=sgc["observed_properties"]["density_15c_g_cc"],
        )
        for el in ("C", "H", "S", "N", "O"):
            self.assertAlmostEqual(
                leg2["transferred_elements_kg"][el] + leg2["remaining_donor_elements_kg"][el],
                combined_els[el],
                delta=1e-12,
            )

    def test_explicit_provenance_for_estimated_o_vr_h_and_residual_c(self) -> None:
        vintage = _load_vintage()
        bakken = vintage["assays"]["bakken"]
        snap = _snapshot_from_equinor_entry(bakken, split_role="CALIBRATION")

        self.assertTrue(snap.field_provenance["o_wt_frac"].startswith("ESTIMATED"))
        self.assertIn("TAN reported as '-'", snap.field_provenance["o_wt_frac"])
        self.assertIn("ESTIMATED 550-FBP VR H", snap.field_provenance["h_wt_frac"])
        self.assertTrue(snap.field_provenance["c_wt_frac"].startswith("DERIVED"))
        self.assertIn("elemental closure", snap.field_provenance["c_wt_frac"])

    def test_holdout_exclusion_rejects_sgc_in_calibration(self) -> None:
        vintage = _load_vintage()
        bakken_snap = _snapshot_from_equinor_entry(vintage["assays"]["bakken"], split_role="CALIBRATION")
        mars_snap = _snapshot_from_equinor_entry(vintage["assays"]["mars"], split_role="CALIBRATION")
        sgc_snap = _snapshot_from_equinor_entry(vintage["assays"]["southern_green_canyon"], split_role="HOLDOUT")
        sgc_id = "EQUINOR-OBSERVED-SOUTHERNGREENCANYON202508"

        # Clean calibration set passes
        j15.assert_no_holdout_in_calibration([bakken_snap, mars_snap], {sgc_id})

        # Holdout snapshot rejected
        with self.assertRaises(ValueError):
            j15.assert_no_holdout_in_calibration([bakken_snap, mars_snap, sgc_snap], {sgc_id})

        # Even if labeled CALIBRATION, matching holdout ID is rejected
        sgc_mislabelled = _snapshot_from_equinor_entry(
            vintage["assays"]["southern_green_canyon"],
            split_role="CALIBRATION",
        )
        with self.assertRaises(ValueError):
            j15.assert_no_holdout_in_calibration([bakken_snap, sgc_mislabelled], {sgc_id})

    def test_d03_coverage_missingness_tokens_and_metadata(self) -> None:
        vintage = _load_vintage()
        expected = {
            "bakken": (97.38, 58.76, 90.40),
            "mars": (98.72, 78.64, 68.99),
            "southern_green_canyon": (98.34, 79.13, 67.88),
        }
        for key, (exp_s, exp_n, exp_h) in expected.items():
            entry = vintage["assays"][key]
            d03 = j15.build_d03_coverage_and_missingness(entry["observed_tbp_cuts"])
            cov = d03["coverage_wt_pct"]
            self.assertAlmostEqual(cov["sulphur_wt_pct"], exp_s, places=2)
            self.assertAlmostEqual(cov["nitrogen_ppm"], exp_n, places=2)
            self.assertAlmostEqual(cov["hydrogen_wt_pct"], exp_h, places=2)

        # Missing token classification preserves reporting limits and missingness kinds
        self.assertEqual(j15.classify_missing_token("<0.1"), "BELOW_REPORTING_LIMIT")
        self.assertEqual(j15.classify_missing_token("-"), "NOT_REPORTED_DASH")
        self.assertEqual(j15.classify_missing_token("N/A"), "NOT_AVAILABLE")
        self.assertEqual(j15.classify_missing_token(""), "MISSING_EMPTY")
        self.assertEqual(j15.classify_missing_token(None), "MISSING_EMPTY")
        self.assertEqual(j15.classify_missing_token(1.23), "PRESENT_NUMERIC")
        with self.assertRaises(ValueError):
            j15.classify_missing_token(True)

        # D03 missingness records retain <0.1 reporting limit, receipt time, custody, and retest reason
        mars_entry = vintage["assays"]["mars"]
        raw_tokens = {
            ("IBP-C4", "sulphur_wt_pct"): "<0.1",
            ("IBP-C4", "nitrogen_ppm"): "-",
            ("550-FBP", "hydrogen_wt_pct"): "N/A",
        }
        snap = _snapshot_from_equinor_entry(
            mars_entry,
            split_role="CALIBRATION",
            received_at_utc="2026-11-29T23:15:00Z",
            custody="Lab -> Tankage Custody Transfer #42",
            retest_reason="Duplicate sulfur check after vessel discharge",
            raw_tokens=raw_tokens,
        )
        self.assertEqual(snap.received_at_utc, "2026-11-29T23:15:00Z")
        self.assertEqual(snap.custody, "Lab -> Tankage Custody Transfer #42")
        self.assertEqual(snap.retest_reason, "Duplicate sulfur check after vessel discharge")

        miss_by_key = {(r["cut_label"], r["property"]): r for r in snap.missingness_records}
        self.assertEqual(miss_by_key[("IBP-C4", "sulphur_wt_pct")]["classification"], "BELOW_REPORTING_LIMIT")
        self.assertEqual(miss_by_key[("IBP-C4", "sulphur_wt_pct")]["raw_token"], "<0.1")
        self.assertAlmostEqual(miss_by_key[("IBP-C4", "sulphur_wt_pct")]["reporting_limit"], 0.1, places=12)
        self.assertEqual(miss_by_key[("IBP-C4", "nitrogen_ppm")]["classification"], "NOT_REPORTED_DASH")
        self.assertEqual(miss_by_key[("550-FBP", "hydrogen_wt_pct")]["classification"], "NOT_AVAILABLE")
        self.assertEqual(miss_by_key[("C5-65", "nitrogen_ppm")]["classification"], "MISSING_EMPTY")


if __name__ == "__main__":
    unittest.main()
