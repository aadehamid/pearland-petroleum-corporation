#!/usr/bin/env python3
"""Unit and real-vintage tests for J15 crude inlet reconciliation (PPC issue #136)."""
from __future__ import annotations

from dataclasses import FrozenInstanceError
import json
from pathlib import Path
import sys
import unittest

import yaml

from generators import crude_inlet_reconciliation as j15

REPO_ROOT = Path(__file__).resolve().parent.parent
EQUINOR_VINTAGE_PATH = REPO_ROOT / "fixtures" / "golden" / "equinor_crude_assays_vintage.json"
DESIGN_BASIS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_design_basis.yaml"

_EQUINOR_DATES_UTC: dict[str, tuple[str, str, str]] = {
    "EQUINOR-OBSERVED-BAKKEN202207": (
        "2022-07-15T00:00:00Z",
        "2022-07-27T00:00:00Z",
        "2022-10-25T00:00:00Z",
    ),
    "EQUINOR-OBSERVED-MARS202503": (
        "2025-03-24T00:00:00Z",
        "2025-04-17T00:00:00Z",
        "2025-04-28T00:00:00Z",
    ),
    "EQUINOR-OBSERVED-SOUTHERNGREENCANYON202508": (
        "2025-08-08T00:00:00Z",
        "2025-09-11T00:00:00Z",
        "2025-09-11T00:00:00Z",
    ),
}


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
    sample_utc, assay_utc, issue_utc = _EQUINOR_DATES_UTC[entry["assay_id"]]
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
        sample_time_utc=sample_utc,
        assay_time_utc=assay_utc,
        issue_time_utc=issue_utc,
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

        # Shuffled cut_rows produce the exact same canonical SHA-256
        snap_reversed = j15.freeze_crude_assay_snapshot(
            assay_id=mars["assay_id"],
            assay_version="2026-11-29",
            split_role="CALIBRATION",
            mass_basis="MASS_WT_FRAC",
            bulk_measured=dict(bulk),
            native_intervals=list(reversed(intervals)),
            cut_rows=list(reversed(cuts)),
            field_provenance=dict(prov),
            sample_time_utc="2025-03-24T00:00:00Z",
            assay_time_utc="2025-04-17T00:00:00Z",
            issue_time_utc="2025-04-28T00:00:00Z",
            received_at_utc="2026-11-29T23:11:28Z",
            custody="Equinor public assay archive",
            retest_reason="initial receipt",
        )
        self.assertEqual(snap_reversed.content_sha256, orig_sha)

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

    def test_snapshot_direct_init_provenance_utc_json_and_intervals(self) -> None:
        nested_els = {"s": 0.02, "c": 0.85}
        cut_rows = [{"cut_label": "A", "start_c": 65, "end_c": 100, "element_wt_frac": nested_els}]
        bulk = {"s_wt_frac": 0.02}
        prov = {"s_wt_frac": "OBSERVED"}
        methods = {"s_wt_frac": "ASTM D4294"}
        snap = j15.freeze_crude_assay_snapshot(
            assay_id="DIRECT-OK",
            assay_version="1",
            split_role="CALIBRATION",
            mass_basis="MASS_WT_FRAC",
            bulk_measured=bulk,
            native_intervals=[("A", "65", "100")],
            cut_rows=cut_rows,
            field_provenance=prov,
            method_by_property=methods,
            reporting_limits={"s_wt_frac": 0.0005},
            uncertainty={"s_wt_frac": 0.001},
        )
        # Nested element_wt_frac is supported, case-normalized, and deep-frozen
        self.assertEqual(snap.cut_rows[0]["element_wt_frac"]["S"], 0.02)
        with self.assertRaises(TypeError):
            snap.cut_rows[0]["element_wt_frac"]["S"] = 0.5  # type: ignore[index]

        # Direct instantiation deep-freezes mutable inputs and enforces content_sha256
        mutable_bulk = {"s_wt_frac": 0.02}
        mutable_cuts = [{"cut_label": "A", "start_c": 65, "end_c": 100, "element_wt_frac": {"s": 0.02, "c": 0.85}}]
        direct = j15.FrozenCrudeAssaySnapshot(
            assay_id="DIRECT-OK",
            assay_version="1",
            content_sha256=snap.content_sha256,
            split_role="CALIBRATION",
            mass_basis="MASS_WT_FRAC",
            bulk_measured=mutable_bulk,
            native_intervals=(("A", "65", "100"),),
            cut_rows=tuple(mutable_cuts),
            field_provenance={"s_wt_frac": "OBSERVED"},
            method_by_property={"s_wt_frac": "ASTM D4294"},
            reporting_limits={"s_wt_frac": 0.0005},
            uncertainty={"s_wt_frac": 0.001},
            sample_time_utc=None,
            assay_time_utc=None,
            issue_time_utc=None,
            received_at_utc=None,
            custody=None,
            retest_reason=None,
            missingness_records=(),
            coverage_wt_pct={},
        )
        mutable_bulk["s_wt_frac"] = 0.99
        mutable_cuts[0]["element_wt_frac"]["s"] = 0.99
        self.assertEqual(direct.bulk_measured["s_wt_frac"], 0.02)
        self.assertEqual(direct.cut_rows[0]["element_wt_frac"]["S"], 0.02)

        with self.assertRaises(ValueError):
            j15.FrozenCrudeAssaySnapshot(
                assay_id="DIRECT-OK",
                assay_version="1",
                content_sha256="0" * 64,
                split_role="CALIBRATION",
                mass_basis="MASS_WT_FRAC",
                bulk_measured={"s_wt_frac": 0.02},
                native_intervals=(("A", "65", "100"),),
                cut_rows=({"cut_label": "A", "start_c": 65, "end_c": 100},),
                field_provenance={"s_wt_frac": "OBSERVED"},
                method_by_property={},
                reporting_limits={},
                uncertainty={},
                sample_time_utc=None,
                assay_time_utc=None,
                issue_time_utc=None,
                received_at_utc=None,
                custody=None,
                retest_reason=None,
                missingness_records=(),
                coverage_wt_pct={},
            )

        # Reject non-UTC locale strings, missing provenance, bad method_by_property,
        # non-finite JSON, mismatched endpoints, and key collisions
        base = dict(
            assay_id="BAD",
            assay_version="1",
            split_role="CALIBRATION",
            mass_basis="MASS_WT_FRAC",
            bulk_measured={"s_wt_frac": 0.02},
            native_intervals=[("A", "65", "100")],
            cut_rows=[{"cut_label": "A", "start_c": 65, "end_c": 100}],
            field_provenance={"s_wt_frac": "OBSERVED"},
        )
        for bad_kwargs in (
            {"sample_time_utc": "15 juli 2022"},
            {"assay_time_utc": "2025-04-17"},
            {"issue_time_utc": "2025-04-28T00:00:00"},  # naive
            {"received_at_utc": 12345},
            {"field_provenance": {"api_gravity": "OBSERVED"}},  # missing s_wt_frac
            {"method_by_property": {"s_wt_frac": 42}},  # non-string
            {"method_by_property": {"s_wt_frac": "A", " s_wt_frac ": "B"}},  # strip collision
            {"reporting_limits": {"s_wt_frac": float("nan")}},
            {"uncertainty": {"s_wt_frac": float("inf")}},
            {"missingness_records": [{"cut_label": "A", "reporting_limit": float("inf")}]},
            {"cut_rows": [{"cut_label": "A", "start_c": 70, "end_c": 100}]},  # endpoint mismatch
            {"cut_rows": [{"cut_label": "A", " start_c ": 999, " end_c ": None}]},  # padded mismatch + None
            {"cut_rows": [{"cut_label": "A", " start_c ": "GARBAGE"}]},  # padded invalid endpoint
            {"bulk_measured": {"s_wt_frac": 0.02, " s_wt_frac": 0.03}},  # strip collision
            {"bulk_measured": {"s_wt_frac": 10**400}},  # huge int -> ValueError, not OverflowError
        ):
            with self.subTest(bad_kwargs=bad_kwargs):
                with self.assertRaises(ValueError):
                    j15.freeze_crude_assay_snapshot(**{**base, **bad_kwargs})

    def test_bulk_sulfur_perturbation_with_fixed_cuts_flags_discrepancy(self) -> None:
        inlet_kg = 1_000_000.0
        cuts = [
            {"cut_label": "LIGHT", "yield_wt_frac": 0.40, "s_wt_frac": 0.005},
            {"cut_label": "HEAVY", "yield_wt_frac": 0.60, "s_wt_frac": 0.030},
        ]
        matched = j15.reconcile_crude_inlet_vs_cuts(
            inlet_mass_kg=inlet_kg,
            bulk_element_wt_frac={"S": 0.020},
            cut_rows=cuts,
            sulfur_tol_wt_frac=1e-9,
        )
        self.assertTrue(matched["reconciled"])
        self.assertFalse(matched["bulk_vs_cuts_discrepancy"])
        self.assertAlmostEqual(matched["sulfur_residual_kg"], 0.0, places=9)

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

    def test_reconcile_rejects_impossible_cuts_sums_collisions_and_overflow(self) -> None:
        # Negative + high cut sulfur canceling in sum must fail
        with self.assertRaises(ValueError):
            j15.reconcile_crude_inlet_vs_cuts(
                inlet_mass_kg=100.0,
                bulk_element_wt_frac={"S": 0.02},
                cut_rows=[
                    {"cut_label": "A", "yield_wt_frac": 0.5, "s_wt_frac": -0.5},
                    {"cut_label": "B", "yield_wt_frac": 0.5, "s_wt_frac": 0.54},
                ],
            )

        # Cut sulfur_wt_pct > 100% must fail
        with self.assertRaises(ValueError):
            j15.reconcile_crude_inlet_vs_cuts(
                inlet_mass_kg=100.0,
                bulk_element_wt_frac={"S": 0.02},
                cut_rows=[
                    {"cut_label": "A", "yield_wt_frac": 0.5, "sulfur_wt_pct": 150.0},
                    {"cut_label": "B", "yield_wt_frac": 0.5, "sulfur_wt_pct": -146.0},
                ],
            )

        # Bulk / loss / cut element sums > 1.0 must fail
        with self.assertRaises(ValueError):
            j15.reconcile_crude_inlet_vs_cuts(
                inlet_mass_kg=100.0,
                bulk_element_wt_frac={"C": 0.9, "H": 0.9, "S": 0.9},
                cut_rows=[{"cut_label": "A", "yield_wt_frac": 1.0, "c_wt_frac": 0.9, "h_wt_frac": 0.9, "s_wt_frac": 0.9}],
            )
        with self.assertRaises(ValueError):
            j15.reconcile_crude_inlet_vs_cuts(
                inlet_mass_kg=100.0,
                bulk_element_wt_frac={"S": 0.02},
                cut_rows=[{"cut_label": "A", "yield_wt_frac": 1.0, "element_wt_frac": {"c": 0.7, "h": 0.4, "s": 0.02}}],
            )

        # Case-colliding keys rejected in bulk, loss, and cut element_wt_frac
        with self.assertRaises(ValueError):
            j15.reconcile_crude_inlet_vs_cuts(
                inlet_mass_kg=100.0,
                bulk_element_wt_frac={"s": 0.01, "S": 0.02},
                cut_rows=[{"cut_label": "A", "yield_wt_frac": 1.0, "s_wt_frac": 0.02}],
            )
        with self.assertRaises(ValueError):
            j15.reconcile_crude_inlet_vs_cuts(
                inlet_mass_kg=100.0,
                bulk_element_wt_frac={"S": 0.02},
                loss_element_wt_frac={"s": 0.01, "S": 0.02},
                cut_rows=[{"cut_label": "A", "yield_wt_frac": 1.0, "s_wt_frac": 0.02}],
            )
        with self.assertRaises(ValueError):
            j15.reconcile_crude_inlet_vs_cuts(
                inlet_mass_kg=100.0,
                bulk_element_wt_frac={"S": 0.02},
                cut_rows=[{"cut_label": "A", "yield_wt_frac": 1.0, "element_wt_frac": {"s": 0.01, "S": 0.02}}],
            )

        # Conflicting mass/yield and sulfur keys on same cut row rejected
        with self.assertRaises(ValueError):
            j15.reconcile_crude_inlet_vs_cuts(
                inlet_mass_kg=100.0,
                bulk_element_wt_frac={"S": 0.02},
                cut_rows=[{"cut_label": "A", "mass_kg": 100.0, "yield_wt_frac": 1.0, "s_wt_frac": 0.02}],
            )
        with self.assertRaises(ValueError):
            j15.reconcile_crude_inlet_vs_cuts(
                inlet_mass_kg=100.0,
                bulk_element_wt_frac={"S": 0.02},
                cut_rows=[{"cut_label": "A", "mass_kg": 100.0, "s_wt_frac": 0.02, "sulfur_wt_pct": 2.0}],
            )
        with self.assertRaises(ValueError):
            j15.reconcile_crude_inlet_vs_cuts(
                inlet_mass_kg=100.0,
                bulk_element_wt_frac={"S": 0.02},
                cut_rows=[{"cut_label": "A", "mass_kg": 100.0, "sulfur_wt_pct": 2.0, "sulphur_wt_pct": 2.0}],
            )

        # Overflowed mass tolerance or cut sum raises ValueError
        with self.assertRaises(ValueError):
            j15.reconcile_crude_inlet_vs_cuts(
                inlet_mass_kg=1e300,
                bulk_element_wt_frac={"S": 0.02},
                cut_rows=[{"cut_label": "A", "yield_wt_frac": 0.5, "s_wt_frac": 0.02}],
                mass_tol_frac=1e20,
            )
        with self.assertRaises(ValueError):
            j15.reconcile_crude_inlet_vs_cuts(
                inlet_mass_kg=100.0,
                bulk_element_wt_frac={"S": 0.02},
                cut_rows=[
                    {"cut_label": "A", "mass_kg": sys.float_info.max, "s_wt_frac": 0.02},
                    {"cut_label": "B", "mass_kg": sys.float_info.max, "s_wt_frac": 0.02},
                ],
            )

    def test_real_design_basis_medium_sour_sulfur_discrepancy(self) -> None:
        design_basis = yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))
        medium = next(a for a in design_basis["crude_assays"] if a["id"] == "ASSAY-MEDIUM-SOUR")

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
            sulfur_tol_wt_frac=1e-6,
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
        mars_rho_g_cc = mars["observed_properties"]["density_15c_g_cc"]
        sgc_rho_g_cc = sgc["observed_properties"]["density_15c_g_cc"]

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
            donor_density_15c_g_cc=mars_rho_g_cc,
        )
        self.assertAlmostEqual(
            leg1["transfer_kg"] + leg1["remaining_donor_mass_kg"],
            mars_mass,
            delta=1e-12,
        )
        for el in j15.TRACKED_ELEMENTS:
            self.assertAlmostEqual(
                leg1["transferred_elements_kg"][el] + leg1["remaining_donor_elements_kg"][el],
                mars_els[el],
                delta=1e-12,
            )
        expected_vol = 250_000.0 / (mars_rho_g_cc * 1000.0)
        self.assertAlmostEqual(leg1["transfer_volume_m3"], expected_vol, places=9)

        # Verify sg_60_60 uses PPC EQ-01 / WM-3 999.016 kg/m^3 basis
        sg_60_60 = 141.5 / (mars["observed_properties"]["api_gravity"] + 131.5)
        sg_leg = j15.transfer_donor_mass_and_elements(
            mars_mass,
            mars_els,
            250_000.0,
            donor_sg_60_60=sg_60_60,
        )
        self.assertAlmostEqual(sg_leg["transfer_volume_m3"], 250_000.0 / (sg_60_60 * 999.016), places=9)

        with self.assertRaises(ValueError):
            j15.transfer_donor_mass_and_elements(
                mars_mass,
                mars_els,
                100.0,
                donor_sg_60_60=sg_60_60,
                donor_density_15c_g_cc=mars_rho_g_cc,
            )

        # Step 2: Receive into SGC tank, then reject over-export beyond actual donor inlet mass
        combined_mass = sgc_mass + leg1["transfer_kg"]
        combined_els = {el: sgc_els[el] + leg1["transferred_elements_kg"][el] for el in j15.TRACKED_ELEMENTS}
        blend_vol_m3 = (sgc_mass / (sgc_rho_g_cc * 1000.0)) + (leg1["transfer_kg"] / (mars_rho_g_cc * 1000.0))
        blend_rho_g_cc = (combined_mass / blend_vol_m3) / 1000.0

        with self.assertRaises(ValueError):
            j15.transfer_donor_mass_and_elements(
                combined_mass,
                combined_els,
                combined_mass + 1.0,
                donor_density_15c_g_cc=blend_rho_g_cc,
            )

        with self.assertRaises(ValueError):
            j15.transfer_donor_mass_and_elements(
                combined_mass,
                combined_els,
                300_000.0,
                donor_inlet_limit_kg=leg1["transfer_kg"],
            )

        # Sequential exports decrement remaining_donor_inlet_limit_kg so two 200k exports from 250k fail on leg 2
        leg2 = j15.transfer_donor_mass_and_elements(
            combined_mass,
            combined_els,
            200_000.0,
            donor_inlet_limit_kg=leg1["transfer_kg"],
            donor_density_15c_g_cc=blend_rho_g_cc,
        )
        self.assertAlmostEqual(leg2["remaining_donor_inlet_limit_kg"], 50_000.0, places=9)
        self.assertAlmostEqual(leg2["transfer_volume_m3"], 200_000.0 / (blend_rho_g_cc * 1000.0), places=9)
        for el in j15.TRACKED_ELEMENTS:
            self.assertAlmostEqual(
                leg2["transferred_elements_kg"][el] + leg2["remaining_donor_elements_kg"][el],
                combined_els[el],
                delta=1e-12,
            )

        with self.assertRaises(ValueError):
            j15.transfer_donor_mass_and_elements(
                leg2["remaining_donor_mass_kg"],
                leg2["remaining_donor_elements_kg"],
                200_000.0,
                donor_inlet_limit_kg=leg2["remaining_donor_inlet_limit_kg"],
            )

        # Reject case-colliding element keys, unknown elements, and overflowed element sum
        with self.assertRaises(ValueError):
            j15.transfer_donor_mass_and_elements(1000.0, {"s": 10.0, "S": 20.0}, 100.0)
        with self.assertRaises(ValueError):
            j15.transfer_donor_mass_and_elements(1000.0, {"Fe": 10.0}, 100.0)
        with self.assertRaises(ValueError):
            j15.transfer_donor_mass_and_elements(
                sys.float_info.max,
                {"C": sys.float_info.max, "H": sys.float_info.max},
                1.0,
            )
        # Empty and sub-kg donors must not hold or transfer element mass above total mass
        with self.assertRaises(ValueError):
            j15.transfer_donor_mass_and_elements(0.0, {"S": 1e-9}, 0.0)
        with self.assertRaises(ValueError):
            j15.transfer_donor_mass_and_elements(1e-12, {"S": 1e-9}, 1e-12)

    def test_explicit_provenance_for_estimated_o_vr_h_and_residual_c(self) -> None:
        vintage = _load_vintage()
        bakken = vintage["assays"]["bakken"]
        snap = _snapshot_from_equinor_entry(bakken, split_role="CALIBRATION")

        self.assertTrue(snap.field_provenance["o_wt_frac"].startswith("ESTIMATED"))
        self.assertIn("TAN reported as '-'", snap.field_provenance["o_wt_frac"])
        self.assertIn("ESTIMATED 550-FBP VR H", snap.field_provenance["h_wt_frac"])
        self.assertTrue(snap.field_provenance["c_wt_frac"].startswith("DERIVED"))
        self.assertIn("elemental closure", snap.field_provenance["c_wt_frac"])

    def test_holdout_exclusion_rejects_sgc_in_calibration_and_all_bypasses(self) -> None:
        vintage = _load_vintage()
        bakken_snap = _snapshot_from_equinor_entry(vintage["assays"]["bakken"], split_role="CALIBRATION")
        mars_snap = _snapshot_from_equinor_entry(vintage["assays"]["mars"], split_role="CALIBRATION")
        sgc_snap = _snapshot_from_equinor_entry(vintage["assays"]["southern_green_canyon"], split_role="HOLDOUT")
        sgc_id = "EQUINOR-OBSERVED-SOUTHERNGREENCANYON202508"

        j15.assert_no_holdout_in_calibration([bakken_snap, mars_snap], {sgc_id})

        with self.assertRaises(ValueError):
            j15.assert_no_holdout_in_calibration([bakken_snap, mars_snap, sgc_snap], {sgc_id})

        sgc_mislabelled = _snapshot_from_equinor_entry(
            vintage["assays"]["southern_green_canyon"],
            split_role="CALIBRATION",
        )
        with self.assertRaises(ValueError):
            j15.assert_no_holdout_in_calibration([bakken_snap, sgc_mislabelled], {sgc_id})

        # Bypass 1: str / bytes / Mapping passed as holdout_ids or assays
        with self.assertRaises(ValueError):
            j15.assert_no_holdout_in_calibration([sgc_id], sgc_id)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            j15.assert_no_holdout_in_calibration(sgc_id, {sgc_id})  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            j15.assert_no_holdout_in_calibration([bakken_snap], {sgc_id: True})  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            j15.assert_no_holdout_in_calibration({"assay_id": sgc_id}, {sgc_id})  # type: ignore[arg-type]

        # Bypass 2: Case-variant assay ID
        with self.assertRaises(ValueError):
            j15.assert_no_holdout_in_calibration(
                [{"assay_id": sgc_id.lower(), "split_role": "CALIBRATION"}],
                {sgc_id},
            )

        # Bypass 3: Unrecognized / missing-value split_role values on Mapping inputs
        for bad_role in ("HOLD_OUT", "HOLD-OUT", "TEST", "VALIDATION", "", None, 123):
            with self.subTest(bad_role=bad_role):
                with self.assertRaises(ValueError):
                    j15.assert_no_holdout_in_calibration(
                        [{"assay_id": "EQUINOR-OBSERVED-MARS202503", "split_role": bad_role}],
                        {sgc_id},
                    )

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

        # Python 3.12 fsum parity check: [1.0, 1.5e-16, 1.5e-16] must give 100% without ValueError
        fsum_cuts = [
            {"cut_label": "A", "yield_wt_pct": 1.0, "sulphur_wt_pct": 1.0, "nitrogen_ppm": 10.0, "hydrogen_wt_pct": 12.0},
            {"cut_label": "B", "yield_wt_pct": 1.5e-16, "sulphur_wt_pct": 1.0, "nitrogen_ppm": 10.0, "hydrogen_wt_pct": 12.0},
            {"cut_label": "C", "yield_wt_pct": 1.5e-16, "sulphur_wt_pct": 1.0, "nitrogen_ppm": 10.0, "hydrogen_wt_pct": 12.0},
        ]
        fsum_res = j15.build_d03_coverage_and_missingness(fsum_cuts)
        for prop in j15.D03_CUT_PROPERTIES:
            self.assertEqual(fsum_res["coverage_wt_pct"][prop], 100.0)

        # Duplicate cut_label and out-of-range cut property values rejected
        with self.assertRaises(ValueError):
            j15.build_d03_coverage_and_missingness([
                {"cut_label": "DUP", "yield_wt_pct": 50.0, "sulphur_wt_pct": 1.0},
                {"cut_label": "DUP", "yield_wt_pct": 50.0, "sulphur_wt_pct": 1.0},
            ])
        for bad_cut in (
            {"cut_label": "NEG-S", "yield_wt_pct": 10.0, "sulphur_wt_pct": -0.1},
            {"cut_label": "HI-S", "yield_wt_pct": 10.0, "sulphur_wt_pct": 101.0},
            {"cut_label": "HI-H", "yield_wt_pct": 10.0, "hydrogen_wt_pct": 120.0},
            {"cut_label": "NEG-N", "yield_wt_pct": 10.0, "nitrogen_ppm": -1.0},
            {"cut_label": "HI-N", "yield_wt_pct": 10.0, "nitrogen_ppm": 1_000_001.0},
        ):
            with self.subTest(bad_cut=bad_cut):
                with self.assertRaises(ValueError):
                    j15.build_d03_coverage_and_missingness([bad_cut])

        # Huge int raises ValueError (not OverflowError)
        with self.assertRaises(ValueError):
            j15.compute_weighted_coverage_pct(10**400, 1.0)

        # Missing token classification incl. leading-decimal and scientific notation
        self.assertEqual(j15.classify_missing_token("<0.1"), "BELOW_REPORTING_LIMIT")
        self.assertEqual(j15.classify_missing_token("<.1"), "BELOW_REPORTING_LIMIT")
        self.assertEqual(j15.classify_missing_token("<1e-3"), "BELOW_REPORTING_LIMIT")
        self.assertEqual(j15.classify_missing_token("<2.5E+02"), "BELOW_REPORTING_LIMIT")
        self.assertEqual(j15.classify_missing_token("-"), "NOT_REPORTED_DASH")
        self.assertEqual(j15.classify_missing_token("N/A"), "NOT_AVAILABLE")
        self.assertEqual(j15.classify_missing_token(""), "MISSING_EMPTY")
        self.assertEqual(j15.classify_missing_token(None), "MISSING_EMPTY")
        self.assertEqual(j15.classify_missing_token(1.23), "PRESENT_NUMERIC")
        for bad_tok in (True, "<", "<.", "<-1", "<1e", "<1e309", "<1e500", "nan", "inf"):
            with self.subTest(bad_tok=bad_tok):
                with self.assertRaises(ValueError):
                    j15.classify_missing_token(bad_tok)

        # D03 missingness records retain <1e-3 / <0.1 reporting limit, receipt time, custody, and retest reason
        mars_entry = vintage["assays"]["mars"]
        raw_tokens = {
            ("IBP-C4", "sulphur_wt_pct"): "<.1",
            ("IBP-C4", "nitrogen_ppm"): "-",
            ("550-FBP", "hydrogen_wt_pct"): "N/A",
            ("C5-65", "nitrogen_ppm"): "<1e-3",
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
        self.assertEqual(miss_by_key[("IBP-C4", "sulphur_wt_pct")]["raw_token"], "<.1")
        self.assertAlmostEqual(miss_by_key[("IBP-C4", "sulphur_wt_pct")]["reporting_limit"], 0.1, places=12)
        self.assertEqual(miss_by_key[("IBP-C4", "nitrogen_ppm")]["classification"], "NOT_REPORTED_DASH")
        self.assertEqual(miss_by_key[("550-FBP", "hydrogen_wt_pct")]["classification"], "NOT_AVAILABLE")
        self.assertEqual(miss_by_key[("C5-65", "nitrogen_ppm")]["classification"], "BELOW_REPORTING_LIMIT")
        self.assertAlmostEqual(miss_by_key[("C5-65", "nitrogen_ppm")]["reporting_limit"], 1e-3, places=12)

    def test_eq04_cut_shift_keeps_frozen_measured_bulk_inlet_and_exposes_discrepancy(self) -> None:
        from generators import equations as eq
        from generators.world_kernel import evaluate_refinery_plant_snapshot

        basis = yaml.safe_load((REPO_ROOT / "fixtures" / "golden" / "refinery_a_design_basis.yaml").read_text(encoding="utf-8"))
        assays_by_id = {str(a["id"]): a for a in basis["crude_assays"]}

        nom = eq.cdu_vdu_cut_split({"ASSAY-MEDIUM-SOUR": 1000.0}, assays_by_id)
        shifted_pts = (40.0, 95.0, 185.0, 250.0, 370.0, 575.0)
        shifted = eq.cdu_vdu_cut_split(
            {"ASSAY-MEDIUM-SOUR": 1000.0},
            assays_by_id,
            cut_points_c=shifted_pts,
        )

        # Frozen measured bulk inlet (16.0 t/d) and snapshot digest cannot be rewritten by cut-point shift.
        self.assertAlmostEqual(nom["measured_bulk_sulfur_t_per_day"], 16.0, places=9)
        self.assertAlmostEqual(shifted["measured_bulk_sulfur_t_per_day"], 16.0, places=9)
        self.assertEqual(
            nom["frozen_assay_digests"]["ASSAY-MEDIUM-SOUR"],
            shifted["frozen_assay_digests"]["ASSAY-MEDIUM-SOUR"],
        )
        self.assertEqual(nom["inlet_sulfur_basis"], "measured_bulk_discrepancy")
        self.assertEqual(shifted["inlet_sulfur_basis"], "measured_bulk_discrepancy")

        # Mutating TBP curve changes frozen_assay_digests even when bulk sulfur stays fixed.
        import copy

        mut_assays = copy.deepcopy(assays_by_id)
        mut_assays["ASSAY-MEDIUM-SOUR"]["tbp_points_vol_pct_c"][5][0] += 2.0
        mut_res = eq.cdu_vdu_cut_split({"ASSAY-MEDIUM-SOUR": 1000.0}, mut_assays)
        self.assertNotEqual(
            mut_res["frozen_assay_digests"]["ASSAY-MEDIUM-SOUR"],
            nom["frozen_assay_digests"]["ASSAY-MEDIUM-SOUR"],
        )

        # Chained overlap draining a thin cut below its pre-overlap mass fails closed (OutOfEnvelopeError).
        with self.assertRaises(eq.OutOfEnvelopeError):
            eq.cdu_vdu_cut_split(
                {"ASSAY-HEAVY-SOUR": 1000.0},
                assays_by_id,
                cut_points_c=(40.0, 85.0, 175.0, 240.0, 360.0, 565.0),
                overlap_shifts=(-0.005, -0.015, 0.020, 0.0, 0.0, 0.0, 0.0),
            )

        # Mixed assays (one missing target_sulfur_wt_pct) preserve proven False discrepancy.
        no_bulk = copy.deepcopy(assays_by_id["ASSAY-LIGHT-SWEET"])
        no_bulk.pop("target_sulfur_wt_pct")
        mixed_assays = {"ASSAY-MEDIUM-SOUR": assays_by_id["ASSAY-MEDIUM-SOUR"], "NO-BULK": no_bulk}
        mixed = eq.cdu_vdu_cut_split({"ASSAY-MEDIUM-SOUR": 500.0, "NO-BULK": 500.0}, mixed_assays)
        self.assertIsNone(mixed["measured_bulk_sulfur_t_per_day"])
        self.assertIs(mixed["independent_bulk_sulfur_reconciled"], False)
        self.assertEqual(mixed["inlet_sulfur_basis"], "partial_measured_bulk_discrepancy")

        # Fail-closed input validation: bool/NaN/Inf/overflow feed_t, blank split_role, annotated/invalid provenance.
        for bad_feed in (True, False, float("nan"), float("inf"), 10**400):
            with self.assertRaises(ValueError):
                eq.cdu_vdu_cut_split({"ASSAY-MEDIUM-SOUR": bad_feed}, assays_by_id)
        # Cut-derived-only assay (no target_sulfur_wt_pct) still validates sg_60_60 and sulfur_wt_pct.
        for field, bad_val in (
            ("sg_60_60", True),
            ("sg_60_60", float("nan")),
            ("sg_60_60", 0.0),
            ("sulfur_wt_pct", False),
            ("sulfur_wt_pct", float("nan")),
            ("sulfur_wt_pct", 101.0),
        ):
            bad_no_bulk = copy.deepcopy(no_bulk)
            bad_no_bulk["cuts"][0][field] = bad_val
            with self.assertRaises(ValueError):
                eq.cdu_vdu_cut_split({"NO-BULK": 1000.0}, {"NO-BULK": bad_no_bulk})
        # Zero-slack overlap bound catches +5e-13 excess strictly inside the old 1e-12 slack window.
        heavy = eq.cdu_vdu_cut_split(
            {"ASSAY-HEAVY-SOUR": 1000.0},
            assays_by_id,
            cut_points_c=(40.0, 85.0, 175.0, 240.0, 360.0, 565.0),
        )
        avail_1 = heavy["cuts"]["LSR"]["mass_t_per_day"] / 1000.0
        with self.assertRaises(eq.OutOfEnvelopeError):
            eq.cdu_vdu_cut_split(
                {"ASSAY-HEAVY-SOUR": 1000.0},
                assays_by_id,
                cut_points_c=(40.0, 85.0, 175.0, 240.0, 360.0, 565.0),
                overlap_shifts=(avail_1 + 5e-13, -avail_1, -5e-13, 0.0, 0.0, 0.0, 0.0),
            )
        # NaN in cut_points_c, nominal_cut_points_c, column_loss_wt_frac, or overlap_shifts fails closed.
        with self.assertRaises(ValueError):
            eq.cdu_vdu_cut_split(
                {"ASSAY-MEDIUM-SOUR": 1000.0},
                assays_by_id,
                cut_points_c=(float("nan"), 85.0, 175.0, 240.0, 360.0, 565.0),
            )
        with self.assertRaises(ValueError):
            eq.cdu_vdu_cut_split(
                {"ASSAY-MEDIUM-SOUR": 1000.0},
                assays_by_id,
                overlap_shifts=(float("nan"), 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
            )
        # Cut 6 (VACUUM_RESIDUE) stays bounded in [0, 100] wt% sulfur even when sum(deltas) == -4.99e-13.
        thin_vr = copy.deepcopy(no_bulk)
        thin_vr["tbp_points_vol_pct_c"] = [
            [0.0, -40.0], [5.0, 30.0], [15.0, 85.0], [30.0, 175.0],
            [45.0, 240.0], [70.0, 360.0], [99.5, 565.0], [100.0, 700.0],
        ]
        thin_vr["cuts"][6]["sulfur_wt_pct"] = 4.0
        vr_nom = eq.cdu_vdu_cut_split({"THIN-VR": 1000.0}, {"THIN-VR": thin_vr})
        avail_6 = vr_nom["cuts"]["VACUUM_RESIDUE"]["mass_t_per_day"] / 1000.0
        vr_shift = eq.cdu_vdu_cut_split(
            {"THIN-VR": 1000.0},
            {"THIN-VR": thin_vr},
            overlap_shifts=(0.0, 0.0, 0.0, 0.0, 0.0, avail_6 - 5e-13, -avail_6 + 1e-15),
        )
        self.assertLessEqual(vr_shift["cuts"]["VACUUM_RESIDUE"]["sulfur_wt_pct"], 4.0 + 1e-9)
        self.assertGreaterEqual(vr_shift["cuts"]["VACUUM_RESIDUE"]["sulfur_wt_pct"], 0.0)
        bad_role = copy.deepcopy(assays_by_id)
        bad_role["ASSAY-MEDIUM-SOUR"]["split_role"] = ""
        with self.assertRaises(ValueError):
            eq.cdu_vdu_cut_split({"ASSAY-MEDIUM-SOUR": 1000.0}, bad_role)
        bad_prov = copy.deepcopy(assays_by_id)
        bad_prov["ASSAY-MEDIUM-SOUR"]["provenance_class"] = "UNKNOWN"
        with self.assertRaises(ValueError):
            eq.cdu_vdu_cut_split({"ASSAY-MEDIUM-SOUR": 1000.0}, bad_prov)
        obs_prov = copy.deepcopy(assays_by_id)
        obs_prov["ASSAY-MEDIUM-SOUR"]["provenance_class"] = "OBSERVED (ASTM D4294)"
        obs_res = eq.cdu_vdu_cut_split({"ASSAY-MEDIUM-SOUR": 1000.0}, obs_prov)
        self.assertNotEqual(
            obs_res["frozen_assay_digests"]["ASSAY-MEDIUM-SOUR"],
            nom["frozen_assay_digests"]["ASSAY-MEDIUM-SOUR"],
        )

        # Cut-derived inlet sulfur moves with the +10 C shift, while EQ-04's cut-split residual stays ~0.
        self.assertAlmostEqual(nom["cut_derived_inlet_sulfur_t_per_day"], 16.014288, places=4)
        self.assertAlmostEqual(shifted["cut_derived_inlet_sulfur_t_per_day"], 15.522941, places=4)
        self.assertAlmostEqual(nom["sulfur_residual_t_per_day"], 0.0, places=9)
        self.assertAlmostEqual(shifted["sulfur_residual_t_per_day"], 0.0, places=9)

        # Independent measured-bulk reconciliation catches the discrepancy on BOTH nominal and shifted cuts.
        self.assertFalse(nom["independent_bulk_sulfur_reconciled"])
        self.assertFalse(shifted["independent_bulk_sulfur_reconciled"])
        self.assertGreater(abs(nom["measured_bulk_sulfur_residual_t_per_day"]), 0.01)
        self.assertGreater(abs(shifted["measured_bulk_sulfur_residual_t_per_day"]), 0.45)

        # Follow donor mass and sulfur across a shifted-cut transfer without mutating the frozen snapshot.
        ago_mass_kg = shifted["cuts"]["AGO"]["mass_t_per_day"] * 1000.0
        ago_s_kg = ago_mass_kg * (shifted["cuts"]["AGO"]["sulfur_wt_pct"] / 100.0)
        xfer = j15.transfer_donor_mass_and_elements(
            ago_mass_kg,
            {"S": ago_s_kg, "C": ago_mass_kg * 0.85, "H": ago_mass_kg * 0.12},
            10_000.0,
            donor_inlet_limit_kg=ago_mass_kg,
        )
        self.assertAlmostEqual(xfer["remaining_donor_mass_kg"] + xfer["transfer_kg"], ago_mass_kg, places=6)
        self.assertAlmostEqual(
            xfer["transferred_elements_kg"]["S"] + xfer["remaining_donor_elements_kg"]["S"],
            ago_s_kg,
            places=6,
        )
        self.assertAlmostEqual(xfer["remaining_donor_inlet_limit_kg"], ago_mass_kg - 10_000.0, places=6)

        # Live world_kernel surfaces the independent measured-bulk sulfur residual and flag.
        snap = evaluate_refinery_plant_snapshot(
            basis,
            crude_feeds_bbl_per_day={"ASSAY-MEDIUM-SOUR": 100_000.0},
        )
        pb = snap["plant_balance"]
        self.assertIsNotNone(pb["cdu_measured_bulk_sulfur_t_per_day"])
        self.assertIsNotNone(pb["cdu_measured_bulk_sulfur_residual_t_per_day"])
        self.assertIs(pb["cdu_independent_bulk_sulfur_reconciled"], False)


if __name__ == "__main__":
    unittest.main()
