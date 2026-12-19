#!/usr/bin/env python3
"""J08 (#129) / PO-07 release eligibility, unrounded limits, nonfinite guards, and lot-binding tests."""
from __future__ import annotations

from itertools import product
import math
import unittest

from hypothesis import given, settings, strategies as st

from generators import equations as eq


def _valid_lot_kwargs() -> dict:
    return {
        "lot_id": "LOT-44",
        "sample_lot_id": "LOT-44",
        "sample_id": "S2-SMP-1",
        "assay_revision": 2,
        "disposition_lot_id": "LOT-44",
        "disposition_sample_id": "S2-SMP-1",
        "disposition_assay_revision": 2,
        "disposition_id": "DISP-S2-2",
        "disposition_status": "RELEASE",
        "branch_id": "scn-b-s2",
        "disposition_branch_id": "scn-b-s2",
        "route": "TK-301->TERM-01",
        "disposition_route": "TK-301->TERM-01",
        "treatment": "DHT_HYDROTREATED",
        "disposition_treatment": "DHT_HYDROTREATED",
        "grade": "ULSD",
        "required_methods": ("ASTM_D5453", "ASTM_D613", "ASTM_D93"),
        "observed_methods": ("ASTM_D5453", "ASTM_D613", "ASTM_D93", "ASTM_D2500"),
        "quantity_bbl": 500.0,
        "basis_denominator": 180000.0,
        "quantity_basis": "NET_STD_BBL_60F",
        "assay_passed": True,
        "spec_gate_passed": True,
        "assay_time_utc": "2026-06-15T12:00:00Z",
        "disposition_time_utc": "2026-06-15T12:30:00Z",
        "release_time_utc": "2026-06-15T13:00:00Z",
        "as_of_utc": "2026-06-15T13:15:00Z",
        "is_retest_failed": False,
        "is_superseded": False,
        "is_disputed": False,
        "certificate_stale": False,
    }


class TestJ08LotReleaseEligibility(unittest.TestCase):
    def test_ulsd_unrounded_boundaries_and_nonfinite_rejection(self) -> None:
        # Exact passing boundary values -> RELEASE
        self.assertEqual(
            eq.evaluate_ulsd_release(15.0, 52.0, 40.0, 40.0, 35.0, -5.0, -5.0)["disposition"],
            "RELEASE",
        )
        # Just past each unrounded limit -> QUALITY_HOLD
        eps = 1e-9
        hold_cases = [
            ("sulfur_over", (15.0 + eps, 52.0, 40.0, 40.0, 35.0, -5.0, -5.0)),
            ("flash_under", (15.0, 52.0 - eps, 40.0, 40.0, 35.0, -5.0, -5.0)),
            ("cetane_num_under", (15.0, 52.0, 40.0 - eps, 40.0, 35.0, -5.0, -5.0)),
            ("ci_and_arom_fail", (15.0, 52.0, 40.0, 40.0 - eps, 35.0 + eps, -5.0, -5.0)),
            ("cloud_over", (15.0, 52.0, 40.0, 40.0, 35.0, -5.0 + eps, -5.0)),
            ("negative_sulfur", (-eps, 52.0, 40.0, 40.0, 35.0, -5.0, -5.0)),
            ("negative_cetane", (10.0, 52.0, -1.0, 40.0, 35.0, -5.0, -5.0)),
            ("arom_over_100", (10.0, 52.0, 40.0, 45.0, 100.1, -5.0, -5.0)),
            ("arom_negative", (10.0, 52.0, 40.0, 45.0, -0.1, -5.0, -5.0)),
            ("ci_negative", (10.0, 52.0, 40.0, -1.0, 20.0, -5.0, -5.0)),
            ("bool_sulfur", (True, 52.0, 40.0, 40.0, 35.0, -5.0, -5.0)),
            ("huge_int_overflow", (10**400, 52.0, 40.0, 40.0, 35.0, -5.0, -5.0)),
            ("int_precision_loss_cloud", (10.0, 52.0, 40.0, 40.0, 35.0, 2**53 + 1, 2**53)),
            ("falsy_none_lco_flag", (10.0, 52.0, 40.0, 40.0, 35.0, -5.0, -5.0, None)),
            ("falsy_zero_lco_flag", (10.0, 52.0, 40.0, 40.0, 35.0, -5.0, -5.0, 0)),
        ]
        for label, args in hold_cases:
            with self.subTest(case=label):
                res = eq.evaluate_ulsd_release(*args)
                self.assertEqual(res["disposition"], "QUALITY_HOLD", res)
                self.assertFalse(res["passed"])

        # Non-finite values on every parameter must hold (never bypass comparisons via NaN/inf).
        nan = float("nan")
        inf = float("inf")
        ninf = float("-inf")
        base = [10.0, 60.0, 44.0, 45.0, 25.0, -10.0, -5.0]
        for idx in range(len(base)):
            for bad in (nan, inf, ninf):
                mut = list(base)
                mut[idx] = bad
                with self.subTest(idx=idx, bad=bad):
                    res = eq.evaluate_ulsd_release(*mut)
                    self.assertEqual(res["disposition"], "QUALITY_HOLD", res)

    def test_bob_unrounded_boundaries_grade_and_nonfinite_rejection(self) -> None:
        # Exact passing boundary values for REGULAR and PREMIUM -> RELEASE
        self.assertEqual(
            eq.evaluate_bob_and_e10_release(
                "REGULAR", 84.2, 6.4, 6.4, 80.0, premium_pool_vol_frac=0.10, annual_avg_sulfur_ppmw=10.0
            )["disposition"],
            "RELEASE",
        )
        self.assertEqual(
            eq.evaluate_bob_and_e10_release(
                "PREMIUM", 88.6, 6.4, 6.4, 80.0, premium_pool_vol_frac=0.10, annual_avg_sulfur_ppmw=10.0
            )["disposition"],
            "RELEASE",
        )

        # No +1e-9 slack on unrounded regulatory caps, plus invalid grade/ethanol/negatives.
        hold_cases = [
            ("unknown_grade", dict(grade="UNKNOWN", bob_aki=86.0, bob_rvp_psi=6.2, bob_rvp_max_psi=6.4, sulfur_ppmw=8.0)),
            ("lowercase_grade", dict(grade="regular", bob_aki=86.0, bob_rvp_psi=6.2, bob_rvp_max_psi=6.4, sulfur_ppmw=8.0)),
            ("pool_over_unrounded", dict(grade="PREMIUM", bob_aki=89.0, bob_rvp_psi=6.2, bob_rvp_max_psi=6.4, sulfur_ppmw=8.0, premium_pool_vol_frac=0.10 + 5e-10)),
            ("annual_s_over_unrounded", dict(grade="REGULAR", bob_aki=86.0, bob_rvp_psi=6.2, bob_rvp_max_psi=6.4, sulfur_ppmw=15.0, annual_avg_sulfur_ppmw=10.0 + 5e-10)),
            ("rvp_over", dict(grade="REGULAR", bob_aki=86.0, bob_rvp_psi=6.4 + 1e-9, bob_rvp_max_psi=6.4, sulfur_ppmw=8.0)),
            ("sulfur_over_80", dict(grade="REGULAR", bob_aki=86.0, bob_rvp_psi=6.2, bob_rvp_max_psi=6.4, sulfur_ppmw=80.0 + 1e-9)),
            ("sulfur_neg", dict(grade="REGULAR", bob_aki=86.0, bob_rvp_psi=6.2, bob_rvp_max_psi=6.4, sulfur_ppmw=-1.0)),
            ("rvp_neg", dict(grade="REGULAR", bob_aki=86.0, bob_rvp_psi=-0.1, bob_rvp_max_psi=6.4, sulfur_ppmw=8.0)),
            ("ethanol_neg", dict(grade="REGULAR", bob_aki=86.0, bob_rvp_psi=6.2, bob_rvp_max_psi=6.4, sulfur_ppmw=8.0, ethanol_vol_frac=-0.01)),
            ("ethanol_over_1", dict(grade="REGULAR", bob_aki=86.0, bob_rvp_psi=6.2, bob_rvp_max_psi=6.4, sulfur_ppmw=8.0, ethanol_vol_frac=1.01)),
            ("sulfur_nan", dict(grade="PREMIUM", bob_aki=88.6, bob_rvp_psi=0.0, bob_rvp_max_psi=0.0, sulfur_ppmw=float("nan"))),
            ("pool_nan", dict(grade="PREMIUM", bob_aki=89.0, bob_rvp_psi=6.2, bob_rvp_max_psi=6.4, sulfur_ppmw=8.0, premium_pool_vol_frac=float("nan"))),
            ("annual_s_nan", dict(grade="REGULAR", bob_aki=86.0, bob_rvp_psi=6.2, bob_rvp_max_psi=6.4, sulfur_ppmw=8.0, annual_avg_sulfur_ppmw=float("nan"))),
            ("huge_int_bob", dict(grade="REGULAR", bob_aki=86.0, bob_rvp_psi=6.2, bob_rvp_max_psi=10**400, sulfur_ppmw=8.0)),
            ("int_precision_loss_rvp", dict(grade="REGULAR", bob_aki=86.0, bob_rvp_psi=2**53 + 1, bob_rvp_max_psi=2**53, sulfur_ppmw=8.0)),
            ("falsy_none_lsr_flag", dict(grade="REGULAR", bob_aki=86.0, bob_rvp_psi=6.2, bob_rvp_max_psi=6.4, sulfur_ppmw=8.0, contains_untreated_lsr=None)),
            ("falsy_empty_lsr_flag", dict(grade="REGULAR", bob_aki=86.0, bob_rvp_psi=6.2, bob_rvp_max_psi=6.4, sulfur_ppmw=8.0, contains_untreated_lsr="")),
        ]
        for label, kwargs in hold_cases:
            with self.subTest(case=label):
                res = eq.evaluate_bob_and_e10_release(**kwargs)
                self.assertEqual(res["disposition"], "QUALITY_HOLD", res)
                self.assertFalse(res["passed"])

    def test_blend_sulfur_and_density_reject_misaligned_and_invalid_inputs(self) -> None:
        with self.assertRaises(eq.InsufficientInputError):
            eq.blend_sulfur_ppmw([100.0, 50.0], [10.0])
        with self.assertRaises(eq.InsufficientInputError):
            eq.blend_sulfur_ppmw([100.0], [-1.0])
        with self.assertRaises(eq.InsufficientInputError):
            eq.blend_sulfur_ppmw([100.0], [float("nan")])
        with self.assertRaises(eq.InsufficientInputError):
            eq.blend_density_ideal_kg_m3([100.0, 50.0], [800.0])
        with self.assertRaises(eq.InsufficientInputError):
            eq.blend_density_ideal_kg_m3([100.0], [float("inf")])
        with self.assertRaises(eq.InsufficientInputError):
            eq.blend_sulfur_ppmw([10**400], [10.0])
        # Extreme finite magnitudes stay finite and accurate via max-mass scaling.
        self.assertAlmostEqual(eq.blend_sulfur_ppmw([1e200], [1e200]), 1e200, delta=1e185)
        self.assertAlmostEqual(eq.blend_sulfur_ppmw([1e308, 1.0], [10.0, 10.0]), 10.0, places=9)
        self.assertAlmostEqual(eq.blend_density_ideal_kg_m3([1e-300], [1e300]), 1e300, delta=1e285)
        self.assertAlmostEqual(eq.blend_density_ideal_kg_m3([1e300], [1e-300]), 1e-300, delta=1e-315)
        self.assertAlmostEqual(eq.blend_sulfur_ppmw([100.0, 5.0], [10.0, 100.0]), 100.0 / 7.0, places=12)

    def test_lot_release_eligibility_matrix_and_physical_vs_usable_balance(self) -> None:
        # Positive control: valid independent release frees the full 500 bbl.
        ok = eq.evaluate_lot_release_eligibility(**_valid_lot_kwargs())
        self.assertEqual(ok["disposition"], "RELEASE")
        self.assertTrue(ok["passed"])
        self.assertEqual(ok["physical_bbl"], 500.0)
        self.assertEqual(ok["usable_bbl"], 500.0)

        # Positive control: crude feedstock lot on TK-101H->CDU with crude assay verification passes.
        crude_kw = _valid_lot_kwargs()
        crude_kw.update(
            route="TK-101H->CDU",
            disposition_route="TK-101H->CDU",
            grade="CRUDE_FEEDSTOCK",
            treatment="CRUDE_ASSAY_VERIFIED",
            disposition_treatment="CRUDE_ASSAY_VERIFIED",
            required_methods=("ASTM_D4294", "ASTM_D2892"),
            observed_methods=("ASTM_D4294", "ASTM_D2892"),
        )
        crude_ok = eq.evaluate_lot_release_eligibility(**crude_kw)
        self.assertEqual(crude_ok["disposition"], "RELEASE")
        self.assertEqual(crude_ok["usable_bbl"], 500.0)

        invalid_bases = {
            "UNSUPPORTED_QUANTITY_BASIS": ("kg", "bbl", "NET_STD_BBL_15C", "net_std_bbl_60f", "\x00", "NET_STD_BBL_60F\x00"),
            "MISSING_OR_PADDED_QUANTITY_BASIS": (None, False, 60, [], "", "   ", "NET_STD_BBL_60F "),
        }
        for lot, (reason, bases) in product((_valid_lot_kwargs(), crude_kw), invalid_bases.items()):
            for basis in bases:
                with self.subTest(grade=lot["grade"], basis=basis):
                    held = eq.evaluate_lot_release_eligibility(**{**lot, "quantity_basis": basis})
                    self.assertEqual(held["disposition"], "QUALITY_HOLD")
                    self.assertFalse(held["passed"])
                    self.assertEqual(held["reasons"], [reason])
                    self.assertEqual(held["physical_bbl"], 500.0)
                    self.assertEqual(held["usable_bbl"], 0.0)

        # Negative matrix: every invalid condition preserves physical_bbl while setting usable_bbl = 0.0.
        cases = [
            ("passing_assay_alone", {"disposition_status": "PENDING"}, "MISSING_INDEPENDENT_RELEASE", 500.0),
            ("wrong_sample_lot", {"sample_lot_id": "LOT-99"}, "LOT_MISMATCH", 500.0),
            ("wrong_disposition_lot", {"disposition_lot_id": "LOT-99"}, "LOT_MISMATCH", 500.0),
            ("wrong_sample_id", {"disposition_sample_id": "S2-OTHER"}, "SAMPLE_MISMATCH", 500.0),
            ("wrong_revision", {"disposition_assay_revision": 1}, "REVISION_MISMATCH", 500.0),
            ("wrong_branch", {"disposition_branch_id": "other-branch"}, "BRANCH_MISMATCH", 500.0),
            ("missing_method", {"observed_methods": ("ASTM_D5453",)}, "MISSING_REQUIRED_METHOD", 500.0),
            ("padded_lot_id", {"lot_id": " LOT-44 "}, "MISSING_OR_PADDED_LOT_ID", 500.0),
            ("zero_denominator", {"basis_denominator": 0.0}, "INVALID_BASIS_DENOMINATOR", 500.0),
            ("nan_denominator", {"basis_denominator": float("nan")}, "INVALID_BASIS_DENOMINATOR", 500.0),
            ("huge_int_quantity", {"quantity_bbl": 10**400}, "INVALID_QUANTITY", 0.0),
            ("bool_disposition_rev", {"assay_revision": 1, "disposition_assay_revision": True}, "REVISION_MISMATCH", 500.0),
            ("float_disposition_rev", {"assay_revision": 2, "disposition_assay_revision": 2.0}, "REVISION_MISMATCH", 500.0),
            ("failed_retest", {"is_retest_failed": True}, "FAILED_RETEST", 500.0),
            ("superseded_result", {"is_superseded": True}, "SUPERSEDED_RESULT", 500.0),
            ("disputed_lot", {"is_disputed": True}, "DISPUTED_LOT", 500.0),
            ("stale_certificate", {"certificate_stale": True}, "STALE_CERTIFICATE", 500.0),
            ("untreated_lco_ulsd", {"treatment": "UNTREATED_LCO", "disposition_treatment": "UNTREATED_LCO"}, "FORBIDDEN_TREATMENT", 500.0),
            ("untreated_lco_lower", {"treatment": "untreated_lco", "disposition_treatment": "untreated_lco"}, "FORBIDDEN_TREATMENT", 500.0),
            ("unhydrotreated_lco_ulsd", {"treatment": "UNHYDROTREATED_LCO", "disposition_treatment": "UNHYDROTREATED_LCO"}, "FORBIDDEN_TREATMENT", 500.0),
            ("unapproved_treatment", {"treatment": "MYSTERY_BLEND", "disposition_treatment": "MYSTERY_BLEND"}, "UNAPPROVED_TREATMENT", 500.0),
            ("untreated_lsr_bob", {"grade": "REGULAR", "treatment": "UNTREATED_LSR", "disposition_treatment": "UNTREATED_LSR"}, "FORBIDDEN_TREATMENT", 500.0),
            ("route_mismatch", {"disposition_route": "TK-101H->BYPASS"}, "ROUTE_MISMATCH", 500.0),
            ("forbidden_route", {"route": "BYPASS_DHT", "disposition_route": "BYPASS_DHT"}, "FORBIDDEN_ROUTE", 500.0),
            ("ulsd_on_cdu_route", {"route": "TK-101H->CDU", "disposition_route": "TK-101H->CDU"}, "FORBIDDEN_ROUTE", 500.0),
            ("ulsd_on_spaced_cdu_route", {"route": "TK-101H -> CDU", "disposition_route": "TK-101H -> CDU"}, "FORBIDDEN_ROUTE", 500.0),
            ("ulsd_on_vdu_route", {"route": "TK-101H->VDU", "disposition_route": "TK-101H->VDU"}, "FORBIDDEN_ROUTE", 500.0),
            ("ulsd_on_4b_route", {"route": "TK-101H->4B", "disposition_route": "TK-101H->4B"}, "FORBIDDEN_ROUTE", 500.0),
            ("ulsd_no_arrow_route", {"route": "CDU", "disposition_route": "CDU"}, "FORBIDDEN_ROUTE", 500.0),
            (
                "crude_on_terminal_route",
                {
                    "grade": "CRUDE_FEEDSTOCK",
                    "treatment": "CRUDE_ASSAY_VERIFIED",
                    "disposition_treatment": "CRUDE_ASSAY_VERIFIED",
                    "required_methods": ("ASTM_D4294", "ASTM_D2892"),
                    "observed_methods": ("ASTM_D4294", "ASTM_D2892"),
                },
                "FORBIDDEN_ROUTE",
                500.0,
            ),
            (
                "crude_on_spaced_terminal_route",
                {
                    "route": "TK-301 -> TERM-01",
                    "disposition_route": "TK-301 -> TERM-01",
                    "grade": "CRUDE_FEEDSTOCK",
                    "treatment": "CRUDE_ASSAY_VERIFIED",
                    "disposition_treatment": "CRUDE_ASSAY_VERIFIED",
                    "required_methods": ("ASTM_D4294", "ASTM_D2892"),
                    "observed_methods": ("ASTM_D4294", "ASTM_D2892"),
                },
                "FORBIDDEN_ROUTE",
                500.0,
            ),
            (
                "crude_on_ft_route",
                {
                    "route": "TK-101H->FT",
                    "disposition_route": "TK-101H->FT",
                    "grade": "CRUDE_FEEDSTOCK",
                    "treatment": "CRUDE_ASSAY_VERIFIED",
                    "disposition_treatment": "CRUDE_ASSAY_VERIFIED",
                    "required_methods": ("ASTM_D4294", "ASTM_D2892"),
                    "observed_methods": ("ASTM_D4294", "ASTM_D2892"),
                },
                "FORBIDDEN_ROUTE",
                500.0,
            ),
            (
                "crude_on_bl_route",
                {
                    "route": "TK-101H->BL",
                    "disposition_route": "TK-101H->BL",
                    "grade": "CRUDE_FEEDSTOCK",
                    "treatment": "CRUDE_ASSAY_VERIFIED",
                    "disposition_treatment": "CRUDE_ASSAY_VERIFIED",
                    "required_methods": ("ASTM_D4294", "ASTM_D2892"),
                    "observed_methods": ("ASTM_D4294", "ASTM_D2892"),
                },
                "FORBIDDEN_ROUTE",
                500.0,
            ),
            ("treatment_mismatch", {"disposition_treatment": "HCU_HYDROTREATED"}, "TREATMENT_MISMATCH", 500.0),
            ("corrupt_required_methods", {"required_methods": ("ASTM_D5453", "", None)}, "INVALID_REQUIRED_METHODS", 500.0),
            ("string_required_methods", {"required_methods": "ASTM_D5453", "observed_methods": "MAST_345D"}, "INVALID_REQUIRED_METHODS", 500.0),
            ("none_observed_methods", {"observed_methods": None}, "INVALID_OBSERVED_METHODS", 500.0),
            ("release_after_as_of", {"release_time_utc": "2026-06-15T13:15:01Z"}, "INVALID_RELEASE_TIMELINE", 500.0),
            ("submicrosecond_ts", {"release_time_utc": "2026-06-15T13:00:00.1234567Z"}, "INVALID_RELEASE_TIMESTAMP", 500.0),
            ("spec_gate_failed", {"spec_gate_passed": False}, "SPEC_GATE_NOT_PASSED", 500.0),
            ("nan_quantity", {"quantity_bbl": float("nan")}, "INVALID_QUANTITY", 0.0),
            ("zero_quantity", {"quantity_bbl": 0.0}, "INVALID_QUANTITY", 0.0),
        ]
        for label, overrides, expected_reason, expected_phys in cases:
            with self.subTest(case=label):
                kwargs = _valid_lot_kwargs()
                kwargs.update(overrides)
                res = eq.evaluate_lot_release_eligibility(**kwargs)
                self.assertEqual(res["disposition"], "QUALITY_HOLD", res)
                self.assertFalse(res["passed"])
                self.assertIn(expected_reason, res["reasons"])
                self.assertEqual(res["physical_bbl"], expected_phys)
                self.assertEqual(res["usable_bbl"], 0.0)

    @settings(max_examples=200, deadline=None)
    @given(
        sulfur=st.floats(allow_nan=True, allow_infinity=True),
        flash=st.floats(allow_nan=True, allow_infinity=True),
        cetane_n=st.floats(allow_nan=True, allow_infinity=True),
        cetane_i=st.one_of(st.none(), st.floats(allow_nan=True, allow_infinity=True)),
        arom=st.one_of(st.none(), st.floats(allow_nan=True, allow_infinity=True)),
        cloud=st.floats(allow_nan=True, allow_infinity=True),
        cloud_max=st.floats(allow_nan=True, allow_infinity=True),
    )
    def test_hypothesis_ulsd_release_never_releases_invalid_or_nonfinite(
        self,
        sulfur: float,
        flash: float,
        cetane_n: float,
        cetane_i: float | None,
        arom: float | None,
        cloud: float,
        cloud_max: float,
    ) -> None:
        res = eq.evaluate_ulsd_release(sulfur, flash, cetane_n, cetane_i, arom, cloud, cloud_max)
        if res["disposition"] == "RELEASE":
            self.assertTrue(all(math.isfinite(x) for x in (sulfur, flash, cetane_n, cloud, cloud_max)))
            self.assertTrue(0.0 <= sulfur <= 15.0)
            self.assertGreaterEqual(flash, 52.0)
            self.assertGreaterEqual(cetane_n, 40.0)
            self.assertLessEqual(cloud, cloud_max)
            if cetane_i is not None:
                self.assertTrue(math.isfinite(cetane_i) and cetane_i >= 0.0)
            if arom is not None:
                self.assertTrue(math.isfinite(arom) and 0.0 <= arom <= 100.0)


if __name__ == "__main__":
    unittest.main()
