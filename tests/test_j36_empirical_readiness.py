"""Unit tests for J36 / Issue #154 PO-12a / E7 empirical-review readiness package."""
from __future__ import annotations

import base64
import copy
import gzip
import hashlib
import json
import math
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock
import zlib

from evaluations.j36_empirical_readiness import (
    D03_MISSING_EQUINOR_VINTAGE_METADATA,
    D03_REQUIRED_FIELDS,
    FORMAL_E7_STATUS,
    PO12A_BENCHMARK_CASES,
    PO12A_HIGH_SEVERITY_MODE,
    PO12A_TOTAL_CRUDE_BBL_PER_DAY,
    READINESS_PACKAGE_STATUS,
    REPO_ROOT,
    _scan_bytes_for_markers_fallback,
    build_j36_readiness_package,
    check_formal_e7_eligibility,
    check_po12a_denominator,
    check_po12a_gas_yield_envelope,
    scan_j36_readiness_payload,
    validate_d03_cut_record,
    validate_d09_claim,
)

EQUINOR_VINTAGE_PATH = REPO_ROOT / "fixtures" / "golden" / "equinor_crude_assays_vintage.json"


def _valid_d03_record(*, cut_label: str = "370-450") -> dict:
    is_vr = cut_label.strip().upper() == "550-FBP"
    rec = {
        "cut_label": cut_label,
        "native_boiling_interval": (
            {"start_c": "550", "end_c": "FBP"}
            if is_vr
            else {"start_c": "370", "end_c": "450"}
        ),
        "mass_yield": 9.88,
        "s_n_h_coverage": {"S": "OBSERVED", "N": "OBSERVED", "H": "ESTIMATED" if is_vr else "OBSERVED"},
        "method_and_basis": "ASTM D2892 / wt%",
        "reporting_limit": "0.001 wt%",
        "uncertainty": "±0.05 wt%",
        "receipt_times": {"sampled_at_utc": "2026-12-01T00:00:00Z", "received_at_utc": "2026-12-02T00:00:00Z"},
        "custody": "Lab-Chain-001",
        "retest_reason": "NONE",
        "explicit_missingness": {"null_codes": {}},
        "oxygen_provenance": "ESTIMATED",
    }
    if is_vr:
        rec["vr_hydrogen_provenance"] = "ESTIMATED"
    return rec


def _reseal_digest(data: dict, digest_key: str) -> dict:
    body = {k: v for k, v in data.items() if k != digest_key}
    digest = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {**body, digest_key: digest}


def _copy_golden_fixtures(target_root: Path) -> Path:
    src = REPO_ROOT / "fixtures" / "golden"
    dst = target_root / "fixtures" / "golden"
    dst.mkdir(parents=True, exist_ok=True)
    for name in (
        "equinor_crude_assays_vintage.json",
        "wm2_e7_r2_publication_evidence.json",
        "wm3_blind_turing_attestation.json",
        "wm3_plantwide_validation_evidence.json",
    ):
        shutil.copy2(src / name, dst / name)
    return dst


def _valid_d09_claim(**overrides) -> dict:
    base = {
        "claim_id": "CLM-001",
        "label": "supported",
        "reviewer_id": "ENG-EXT-01",
        "reviewer_kind": "independent_process_engineer",
        "reviewed_at_utc": "2026-12-19T00:00:00Z",
        "author_overlap": False,
        "grants_formal_e7": False,
    }
    base.update(overrides)
    return base


class TestJ36EmpiricalReadiness(unittest.TestCase):
    def test_passing_control_readiness_package(self) -> None:
        pkg = build_j36_readiness_package(checked_revision="3635566")
        self.assertEqual(pkg["provenance_class"], "DERIVED")
        self.assertEqual(pkg["package_status"], READINESS_PACKAGE_STATUS)
        self.assertEqual(pkg["checked_revision"], "3635566")
        self.assertFalse(pkg["self_promoted_po12a"])
        self.assertFalse(pkg["self_promoted_e7"])

        # Canonical digest verifies cleanly.
        pkg_no_digest = {k: v for k, v in pkg.items() if k != "package_digest_sha256"}
        canonical = json.dumps(pkg_no_digest, sort_keys=True, separators=(",", ":")).encode("utf-8")
        self.assertEqual(pkg["package_digest_sha256"], hashlib.sha256(canonical).hexdigest())

        # All 5 PO-12a benchmark cases present with exact single narrow gas exception.
        bench = pkg["po12a_benchmark"]
        self.assertEqual(bench["provenance_class"], "SYNTHETIC")
        self.assertEqual(bench["case_count"], 5)
        rules = bench["restated_acceptance_rules"]
        self.assertEqual(rules["fcc_lco_wt_pct"], [14.0, 20.0])
        self.assertEqual(rules["fcc_slurry_wt_pct"], [5.0, 9.0])
        self.assertEqual(rules["max_relative_residual_tolerance"], 1e-9)
        self.assertNotIn("max_residual_tolerance_t_per_day", rules)
        mode_names = [c["mode_name"] for c in bench["cases"]]
        self.assertEqual(
            mode_names,
            [
                "train_nominal_design_blend",
                "train_uc1_compressor_derate_75pct",
                "holdout_uc4_heavy_sour_swing",
                "holdout_light_sweet_high_severity_fcc",
                "holdout_uc2_smr_h2_constrained",
            ],
        )
        exception_cases = [c for c in bench["cases"] if c["gas_yield_exception_applies"]]
        self.assertEqual(len(exception_cases), 1)
        self.assertEqual(exception_cases[0]["mode_name"], PO12A_HIGH_SEVERITY_MODE)
        self.assertEqual(exception_cases[0]["gas_yield_wt_pct_review005"], 22.09)
        self.assertEqual(bench["single_approved_exception"]["regression_envelope_wt_pct"], [21.94, 22.24])
        self.assertFalse(bench["single_approved_exception"]["generalization_permitted"])

        # Honest missing references and AI reviewer note.
        refs = {r["reference"]: r["status"] for r in pkg["missing_references_and_reviewer_notes"]}
        self.assertEqual(refs["Gary-Handwerk"], "MISSING")
        self.assertEqual(refs["Maples"], "MISSING")
        self.assertEqual(refs["GPSA"], "MISSING")
        self.assertEqual(refs["EIA PADD 3 processing gain"], "GLOSSARY_ONLY")
        self.assertEqual(refs["PPC-REVIEW-005 reviewer qualification"], "AI_REVIEWER_ONLY")

        # Staging public pack and single-reviewer Turing kept strictly separate from formal E7.
        e7_sep = pkg["e7_and_turing_separation"]
        self.assertEqual(e7_sep["formal_e7_status"], FORMAL_E7_STATUS)
        self.assertFalse(e7_sep["formal_e7_eligibility_check"]["formal_e7_eligible"])
        self.assertEqual(e7_sep["staging_public_pack"]["panel_id"], "PPC-E7-PANEL-WM2-20261129")
        self.assertEqual(e7_sep["staging_public_pack"]["panel_stage"], "STAGING_PUBLIC_BENCHMARK_PACK")
        self.assertEqual(e7_sep["staging_public_pack"]["formal_reviewer_count"], 0)
        self.assertFalse(e7_sep["staging_public_pack"]["formal_e7_protocol_qualified"])
        self.assertEqual(e7_sep["single_reviewer_turing"]["panel_id"], "PPC-WM3-TURING-20261129")
        self.assertEqual(e7_sep["single_reviewer_turing"]["reviewer_count"], 1)
        self.assertIn(
            "PROMOTED_PROVISIONAL_SINGLE_REVIEWER_TURING",
            e7_sep["single_reviewer_turing"]["wm3_gate_status"],
        )
        self.assertFalse(e7_sep["single_reviewer_turing"]["formal_e7_protocol_qualified"])

        # Both legacy tracked files flagged per ADR-0082:48 without reading contents.
        flagged = pkg["legacy_flagged_tracked_files"]
        self.assertEqual(len(flagged), 2)
        self.assertEqual(
            [f["flagged_path"] for f in flagged],
            [
                "evaluation/hidden/wm2_blind_eval_answer_key.json",
                "evaluation/hidden/refinery_a_realism_priors_v2.yaml",
            ],
        )
        for entry in flagged:
            self.assertEqual(entry["citation"], "ADR-0082:48")
            self.assertFalse(entry["contents_read"])

        # Explicit list of checks not run.
        self.assertGreaterEqual(len(pkg["checks_not_run"]), 3)
        self.assertTrue(any("NOT_RUN" in item for item in pkg["checks_not_run"]))

    def test_v25_denominator_rejects_drift_and_bad_types(self) -> None:
        self.assertTrue(check_po12a_denominator(PO12A_TOTAL_CRUDE_BBL_PER_DAY))
        self.assertTrue(check_po12a_denominator(180_000))
        self.assertFalse(check_po12a_denominator(180_001.0))
        self.assertFalse(check_po12a_denominator(179_999.0))
        self.assertFalse(check_po12a_denominator(180_000.0001))

        for bad in (True, False, float("nan"), float("inf"), float("-inf"), 0.0, -180_000.0, 2**53 + 1, "180000"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                check_po12a_denominator(bad)  # type: ignore[arg-type]

    def test_v25_gas_exception_cannot_be_generalized(self) -> None:
        # Passing controls.
        self.assertTrue(check_po12a_gas_yield_envelope("train_nominal_design_blend", 525.0, 6.5, 20.58))
        self.assertTrue(check_po12a_gas_yield_envelope(PO12A_HIGH_SEVERITY_MODE, 532.0, 7.0, 22.09))
        self.assertTrue(check_po12a_gas_yield_envelope(PO12A_HIGH_SEVERITY_MODE, 532.0, 7.0, 21.94))
        self.assertTrue(check_po12a_gas_yield_envelope(PO12A_HIGH_SEVERITY_MODE, 532.0, 7.0, 22.24))

        # First failing examples: wrong mode, wrong severity, drifted above/below envelope.
        self.assertFalse(check_po12a_gas_yield_envelope("train_nominal_design_blend", 525.0, 6.5, 22.09))
        self.assertFalse(check_po12a_gas_yield_envelope("train_nominal_design_blend", 532.0, 7.0, 22.09))
        self.assertFalse(check_po12a_gas_yield_envelope(PO12A_HIGH_SEVERITY_MODE, 525.0, 7.0, 22.09))
        self.assertFalse(check_po12a_gas_yield_envelope(PO12A_HIGH_SEVERITY_MODE, 532.0, 6.5, 22.09))
        self.assertFalse(check_po12a_gas_yield_envelope(PO12A_HIGH_SEVERITY_MODE, 532.0, 7.0, 22.30))
        self.assertFalse(check_po12a_gas_yield_envelope(PO12A_HIGH_SEVERITY_MODE, 532.0, 7.0, math.nextafter(22.24, math.inf)))
        self.assertFalse(check_po12a_gas_yield_envelope(PO12A_HIGH_SEVERITY_MODE, 532.0, 7.0, 20.58))

        for bad_gas in (True, float("nan"), float("inf"), -0.1, 100.1):
            with self.subTest(bad_gas=bad_gas), self.assertRaises(ValueError):
                check_po12a_gas_yield_envelope("train_nominal_design_blend", 525.0, 6.5, bad_gas)  # type: ignore[arg-type]

    def test_v25_formal_e7_eligibility_negative_controls(self) -> None:
        base_kwargs = dict(
            source_archive_public=False,
            labelled_normal_operation=True,
            reviewer_count=3,
            author_overlap=False,
            bucket_name="pearland-petroleum-hidden",
            key_prefix="evaluation/hidden/formal_e7/",
            has_secret_or_seed_marker=False,
        )
        ok = check_formal_e7_eligibility(**base_kwargs)
        self.assertTrue(ok["formal_e7_eligible"])
        self.assertEqual(ok["open_reason_codes"], [])

        cases = [
            ({"source_archive_public": True}, "PUBLIC_SOURCE_ARCHIVE"),
            ({"labelled_normal_operation": False}, "MISSING_LABELLED_NORMAL_OPERATION"),
            ({"reviewer_count": 2}, "INSUFFICIENT_REVIEWERS"),
            ({"reviewer_count": 1}, "INSUFFICIENT_REVIEWERS"),
            ({"reviewer_count": 0}, "INSUFFICIENT_REVIEWERS"),
            ({"author_overlap": True}, "AUTHOR_REVIEWER_OVERLAP"),
            ({"bucket_name": "pearland-petroleum-corp"}, "WRONG_BUCKET"),
            ({"key_prefix": "exports/world_bundle/e7_blind_panel/"}, "WRONG_KEY_PREFIX"),
            ({"key_prefix": "evaluation/hidden/../exports/"}, "INVALID_KEY_PREFIX"),
            ({"has_secret_or_seed_marker": True}, "SECRET_OR_SEED_MARKER_PRESENT"),
        ]
        for override, expected_reason in cases:
            kw = {**base_kwargs, **override}
            with self.subTest(override=override):
                res = check_formal_e7_eligibility(**kw)
                self.assertFalse(res["formal_e7_eligible"])
                self.assertIn(expected_reason, res["open_reason_codes"])

        # Reject bool and negative reviewer_count.
        for bad_count in (True, False, -1, 3.0):
            kw = {**base_kwargs, "reviewer_count": bad_count}
            with self.subTest(bad_count=bad_count), self.assertRaises(ValueError):
                check_formal_e7_eligibility(**kw)  # type: ignore[arg-type]

    def test_d03_cut_record_validator_and_provenance_rules(self) -> None:
        complete_vr = validate_d03_cut_record(_valid_d03_record(cut_label="550-FBP"))
        self.assertTrue(complete_vr["complete"])
        self.assertEqual(complete_vr["oxygen_provenance_status"], "ESTIMATED")
        self.assertEqual(complete_vr["vr_hydrogen_provenance_status"], "ESTIMATED")

        # Missing fields reported as MISSING without backfilling.
        incomplete = validate_d03_cut_record({"cut_label": "370-450", "mass_yield": 9.88})
        self.assertFalse(incomplete["complete"])
        for field in D03_REQUIRED_FIELDS:
            if field == "mass_yield":
                self.assertEqual(incomplete["field_status"][field], "PRESENT")
            else:
                self.assertEqual(incomplete["field_status"][field], "MISSING")
                self.assertIn(field, incomplete["missing_fields"])
        self.assertEqual(incomplete["oxygen_provenance_status"], "MISSING")

        # Non-ESTIMATED elemental O rejected.
        bad_o = _valid_d03_record()
        bad_o["oxygen_provenance"] = "OBSERVED"
        res_o = validate_d03_cut_record(bad_o)
        self.assertFalse(res_o["complete"])
        self.assertEqual(res_o["oxygen_provenance_status"], "INVALID")
        self.assertIn("OXYGEN_MUST_BE_ESTIMATED", res_o["violations"])

        # Non-ESTIMATED residual 550-FBP VR H rejected.
        bad_vr = _valid_d03_record(cut_label="550-FBP")
        bad_vr["vr_hydrogen_provenance"] = "OBSERVED"
        res_vr = validate_d03_cut_record(bad_vr)
        self.assertFalse(res_vr["complete"])
        self.assertEqual(res_vr["vr_hydrogen_provenance_status"], "INVALID")
        self.assertIn("VR_550_FBP_HYDROGEN_MUST_BE_ESTIMATED", res_vr["violations"])

        # 550-FBP requires s_n_h_coverage["H"] == "ESTIMATED".
        bad_vr_cov = _valid_d03_record(cut_label="550-FBP")
        bad_vr_cov["s_n_h_coverage"]["H"] = "OBSERVED"
        res_vr_cov = validate_d03_cut_record(bad_vr_cov)
        self.assertFalse(res_vr_cov["complete"])
        self.assertEqual(res_vr_cov["field_status"]["s_n_h_coverage"], "INVALID")
        self.assertIn("VR_550_FBP_COVERAGE_H_MUST_BE_ESTIMATED", res_vr_cov["violations"])

        # Non-finite, bool, and huge-int mass_yield report INVALID (not MISSING).
        for bad_my in (float("nan"), float("inf"), float("-inf"), True, 2**53 + 1):
            bad_rec = _valid_d03_record()
            bad_rec["mass_yield"] = bad_my
            with self.subTest(bad_my=bad_my):
                res_my = validate_d03_cut_record(bad_rec)
                self.assertFalse(res_my["complete"])
                self.assertEqual(res_my["field_status"]["mass_yield"], "INVALID")
                self.assertIn("INVALID_MASS_YIELD", res_my["violations"])
                self.assertNotIn("mass_yield", res_my["missing_fields"])

        # Nested nulls/blanks/invalid values inside s_n_h_coverage, native_boiling_interval, receipt_times.
        bad_cov_null = _valid_d03_record()
        bad_cov_null["s_n_h_coverage"]["N"] = None
        self.assertEqual(validate_d03_cut_record(bad_cov_null)["field_status"]["s_n_h_coverage"], "MISSING")

        bad_cov_blank = _valid_d03_record()
        bad_cov_blank["s_n_h_coverage"]["S"] = "  "
        self.assertEqual(validate_d03_cut_record(bad_cov_blank)["field_status"]["s_n_h_coverage"], "INVALID")

        bad_interval = _valid_d03_record()
        bad_interval["native_boiling_interval"] = {"start_c": 450.0, "end_c": 370.0}
        self.assertEqual(validate_d03_cut_record(bad_interval)["field_status"]["native_boiling_interval"], "INVALID")

        # Real Equinor symbolic and string numeric boiling endpoints are accepted.
        for label, start_ep, end_ep in (
            ("IBP-C4", "IBP", "C4"),
            ("C5-65", "C5", "65"),
            ("65-100", "65", "100"),
            ("550-FBP", "550", "FBP"),
        ):
            rec_ep = _valid_d03_record(cut_label=label)
            rec_ep["native_boiling_interval"] = {"start_c": start_ep, "end_c": end_ep}
            with self.subTest(label=label, start_ep=start_ep, end_ep=end_ep):
                res_ep = validate_d03_cut_record(rec_ep)
                self.assertTrue(res_ep["complete"], res_ep)
                self.assertEqual(res_ep["field_status"]["native_boiling_interval"], "PRESENT")

        # Reversed and zero-width boiling intervals rejected.
        for bad_start, bad_end in (("FBP", "IBP"), ("550", "550"), ("FBP", "FBP")):
            bad_sym = _valid_d03_record()
            bad_sym["native_boiling_interval"] = {"start_c": bad_start, "end_c": bad_end}
            with self.subTest(bad_start=bad_start, bad_end=bad_end):
                res_sym = validate_d03_cut_record(bad_sym)
                self.assertFalse(res_sym["complete"])
                self.assertEqual(res_sym["field_status"]["native_boiling_interval"], "INVALID")
                self.assertIn("INVALID_NATIVE_BOILING_INTERVAL", res_sym["violations"])

        # INVALID takes precedence over MISSING on partial malformed structured fields.
        for bad_iv in (
            {"start_c": None, "end_c": "NOT_A_TEMP"},
            {"start_c": float("nan"), "end_c": None},
        ):
            rec_iv = _valid_d03_record()
            rec_iv["native_boiling_interval"] = bad_iv
            with self.subTest(bad_iv=bad_iv):
                res_iv = validate_d03_cut_record(rec_iv)
                self.assertFalse(res_iv["complete"])
                self.assertEqual(res_iv["field_status"]["native_boiling_interval"], "INVALID")
                self.assertIn("INVALID_NATIVE_BOILING_INTERVAL", res_iv["violations"])

        rec_partial_cov = _valid_d03_record()
        rec_partial_cov["s_n_h_coverage"] = {"S": "GARBAGE", "N": True}
        res_pc = validate_d03_cut_record(rec_partial_cov)
        self.assertFalse(res_pc["complete"])
        self.assertEqual(res_pc["field_status"]["s_n_h_coverage"], "INVALID")
        self.assertIn("INVALID_S_N_H_COVERAGE", res_pc["violations"])

        # 550-FBP with missing S and non-ESTIMATED H must report INVALID (not MISSING).
        rec_vr_partial = _valid_d03_record(cut_label="550-FBP")
        rec_vr_partial["s_n_h_coverage"] = {"S": None, "N": "OBSERVED", "H": "OBSERVED"}
        res_vp = validate_d03_cut_record(rec_vr_partial)
        self.assertFalse(res_vp["complete"])
        self.assertEqual(res_vp["field_status"]["s_n_h_coverage"], "INVALID")
        self.assertIn("VR_550_FBP_COVERAGE_H_MUST_BE_ESTIMATED", res_vp["violations"])

        # Non-canonical s_n_h_coverage values rejected.
        for bad_cov in (
            {"S": "MISSING", "N": "MISSING", "H": "MISSING"},
            {"S": "not_measured", "N": "garbage", "H": "ESTIMATED"},
            {},
            123,
            True,
            "OBSERVED",
        ):
            rec_bc = _valid_d03_record()
            rec_bc["s_n_h_coverage"] = bad_cov
            with self.subTest(bad_cov=bad_cov):
                res_bc = validate_d03_cut_record(rec_bc)
                self.assertFalse(res_bc["complete"])
                self.assertEqual(res_bc["field_status"]["s_n_h_coverage"], "INVALID")
                self.assertIn("INVALID_S_N_H_COVERAGE", res_bc["violations"])

        # Malformed structured fields report INVALID (not MISSING).
        for field_name, bad_val, expected_viol in (
            ("native_boiling_interval", {}, "INVALID_NATIVE_BOILING_INTERVAL"),
            ("native_boiling_interval", [], "INVALID_NATIVE_BOILING_INTERVAL"),
            ("native_boiling_interval", float("nan"), "INVALID_NATIVE_BOILING_INTERVAL"),
            ("receipt_times", {}, "INVALID_RECEIPT_TIMES"),
            ("receipt_times", [], "INVALID_RECEIPT_TIMES"),
            ("receipt_times", "", "INVALID_RECEIPT_TIMES"),
        ):
            rec_inv = _valid_d03_record()
            rec_inv[field_name] = bad_val
            with self.subTest(field_name=field_name, bad_val=bad_val):
                res_inv = validate_d03_cut_record(rec_inv)
                self.assertFalse(res_inv["complete"])
                self.assertEqual(res_inv["field_status"][field_name], "INVALID")
                self.assertIn(expected_viol, res_inv["violations"])

        # Reject bool, blank, and None-only containers in the 6 metadata fields.
        for meta_field in (
            "method_and_basis",
            "reporting_limit",
            "uncertainty",
            "custody",
            "retest_reason",
            "explicit_missingness",
        ):
            for bad_meta in (False, True, "", "  ", [None], {"k": None}):
                rec_bm = _valid_d03_record()
                rec_bm[meta_field] = bad_meta
                with self.subTest(meta_field=meta_field, bad_meta=bad_meta):
                    res_bm = validate_d03_cut_record(rec_bm)
                    self.assertFalse(res_bm["complete"])
                    self.assertEqual(res_bm["field_status"][meta_field], "INVALID")
                    self.assertIn(f"INVALID_{meta_field.upper()}", res_bm["violations"])

        # cut_label required and case/whitespace normalized before 550-FBP VR enforcement.
        for bad_label in (None, "", "  ", 123):
            rec_bl = _valid_d03_record()
            rec_bl["cut_label"] = bad_label
            with self.subTest(bad_label=bad_label):
                res_bl = validate_d03_cut_record(rec_bl)
                self.assertFalse(res_bl["complete"])

        for variant in ("550-fbp", " 550-FBP ", " 550-fbp "):
            rec_var = _valid_d03_record(cut_label=variant)
            rec_var["s_n_h_coverage"]["H"] = "OBSERVED"
            rec_var["vr_hydrogen_provenance"] = "OBSERVED"
            with self.subTest(variant=variant):
                res_var = validate_d03_cut_record(rec_var)
                self.assertFalse(res_var["complete"])
                self.assertIn("VR_550_FBP_COVERAGE_H_MUST_BE_ESTIMATED", res_var["violations"])
                self.assertIn("VR_550_FBP_HYDROGEN_MUST_BE_ESTIMATED", res_var["violations"])

        # Conflicting vr_hydrogen_provenance vs hydrogen_provenance rejected.
        for vr_val, h_val in (("ESTIMATED", "OBSERVED"), (None, "OBSERVED"), (None, "ESTIMATED")):
            rec_conf = _valid_d03_record(cut_label="550-FBP")
            rec_conf["vr_hydrogen_provenance"] = vr_val
            rec_conf["hydrogen_provenance"] = h_val
            with self.subTest(vr_val=vr_val, h_val=h_val):
                res_conf = validate_d03_cut_record(rec_conf)
                self.assertFalse(res_conf["complete"])
                self.assertEqual(res_conf["vr_hydrogen_provenance_status"], "INVALID")
                self.assertIn("CONFLICTING_VR_HYDROGEN_PROVENANCE", res_conf["violations"])

        bad_receipts = _valid_d03_record()
        bad_receipts["receipt_times"] = {"sampled_at_utc": "not-a-timestamp"}
        self.assertEqual(validate_d03_cut_record(bad_receipts)["field_status"]["receipt_times"], "INVALID")

        for bad_rt in (
            {"": "2026-12-01T00:00:00Z"},
            {"  ": "2026-12-01T00:00:00Z"},
            {123: "2026-12-01T00:00:00Z"},
        ):
            rec_brt = _valid_d03_record()
            rec_brt["receipt_times"] = bad_rt
            with self.subTest(bad_rt=bad_rt):
                res_brt = validate_d03_cut_record(rec_brt)
                self.assertFalse(res_brt["complete"])
                self.assertEqual(res_brt["field_status"]["receipt_times"], "INVALID")
                self.assertIn("INVALID_RECEIPT_TIMES", res_brt["violations"])

    def test_d09_claim_validator_rules(self) -> None:
        for lbl in ("supported", "contradicted", "stale", "unknown"):
            self.assertTrue(validate_d09_claim(_valid_d09_claim(label=lbl)))

        # Invalid labels rejected.
        for bad_lbl in ("verified", "SUPPORTED", "accepted", "", None, 123):
            self.assertFalse(validate_d09_claim(_valid_d09_claim(label=bad_lbl)))

        # Missing reviewer metadata or author overlap rejected.
        self.assertFalse(validate_d09_claim(_valid_d09_claim(reviewer_id="")))
        self.assertFalse(validate_d09_claim(_valid_d09_claim(reviewer_kind="  ")))
        self.assertFalse(validate_d09_claim(_valid_d09_claim(reviewed_at_utc="not-a-timestamp")))
        self.assertFalse(validate_d09_claim(_valid_d09_claim(author_overlap=True)))

        # Granting formal E7 requires private rights-cleared normal-op ref and >= 3 reviewers.
        self.assertFalse(
            validate_d09_claim(
                _valid_d09_claim(
                    grants_formal_e7=True,
                    private_rights_cleared_normal_op_ref=False,
                    source_archive_public=False,
                    reviewer_count=3,
                )
            )
        )
        self.assertFalse(
            validate_d09_claim(
                _valid_d09_claim(
                    grants_formal_e7=True,
                    private_rights_cleared_normal_op_ref=True,
                    source_archive_public=True,
                    reviewer_count=3,
                )
            )
        )
        self.assertFalse(
            validate_d09_claim(
                _valid_d09_claim(
                    grants_formal_e7=True,
                    private_rights_cleared_normal_op_ref=True,
                    source_archive_public=False,
                    reviewer_count=2,
                )
            )
        )
        self.assertTrue(
            validate_d09_claim(
                _valid_d09_claim(
                    grants_formal_e7=True,
                    private_rights_cleared_normal_op_ref=True,
                    source_archive_public=False,
                    reviewer_count=3,
                )
            )
        )
        # Non-supported labels cannot grant formal E7 even when all other fields pass.
        for non_sup in ("contradicted", "stale", "unknown"):
            with self.subTest(non_sup=non_sup):
                self.assertFalse(
                    validate_d09_claim(
                        _valid_d09_claim(
                            label=non_sup,
                            grants_formal_e7=True,
                            private_rights_cleared_normal_op_ref=True,
                            source_archive_public=False,
                            reviewer_count=3,
                        )
                    )
                )

        # AI/LLM/automated reviewer kinds cannot grant formal E7.
        for non_human in ("ai_model", "llm", "automated", "synthetic", "agent", "ai_reviewer"):
            with self.subTest(non_human=non_human):
                self.assertFalse(
                    validate_d09_claim(
                        _valid_d09_claim(
                            reviewer_kind=non_human,
                            grants_formal_e7=True,
                            private_rights_cleared_normal_op_ref=True,
                            source_archive_public=False,
                            reviewer_count=3,
                        )
                    )
                )

    def test_live_equinor_d03_audit_matches_committed_vintage_readonly(self) -> None:
        raw_before = EQUINOR_VINTAGE_PATH.read_bytes()
        expected = json.loads(raw_before.decode("utf-8"))

        pkg = build_j36_readiness_package(checked_revision="3635566")
        audit = pkg["d03_equinor_audit"]
        self.assertEqual(audit["manifest_sha256"], expected["manifest_sha256"])
        self.assertEqual(audit["crude_count"], len(expected["assays"]))
        self.assertFalse(audit["backfill_performed"])
        self.assertEqual(audit["missing_d03_metadata_fields"], list(D03_MISSING_EQUINOR_VINTAGE_METADATA))

        for crude_key, assay in expected["assays"].items():
            cuts = assay["observed_tbp_cuts"]
            recomputed_nulls: dict[str, int] = {}
            for cut in cuts:
                for field, val in cut.items():
                    if val is None:
                        recomputed_nulls[field] = recomputed_nulls.get(field, 0) + 1
            reported = audit["crudes"][crude_key]
            self.assertEqual(reported["cut_count"], len(cuts))
            self.assertEqual(reported["cut_null_counts"], dict(sorted(recomputed_nulls.items())))
            self.assertTrue(reported["oxygen_marked_estimated"])
            self.assertTrue(reported["vr_550_fbp_h_marked_estimated"])
            self.assertFalse(reported["d03_complete"])

        self.assertTrue(audit["crudes"]["bakken"]["tan_mg_koh_g_missing"])
        self.assertFalse(audit["crudes"]["mars"]["tan_mg_koh_g_missing"])
        self.assertFalse(audit["crudes"]["southern_green_canyon"]["tan_mg_koh_g_missing"])

        # Committed vintage JSON byte-identical after audit.
        self.assertEqual(EQUINOR_VINTAGE_PATH.read_bytes(), raw_before)

    def test_leak_scanner_blocks_forbidden_holdout_markers(self) -> None:
        pkg = build_j36_readiness_package(checked_revision="3635566")
        self.assertEqual(scan_j36_readiness_payload(pkg), [])

        serialized = json.dumps(pkg)
        for forbidden_substr in ("seed_salt", "row_offset", "ground_truth_label", "salt_hex", "derived_seed"):
            self.assertNotIn(forbidden_substr, serialized.lower())

        for injected_key, injected_val in (
            ("seed_salt", "deadbeef"),
            ("row_offset", 42),
            ("wm2_answer_key", {"ep": "REAL"}),
            ("notes", "leaked answer_key payload here"),
            ("notes", "contains seed_salt token"),
            ("notes", "contains row_offset=123"),
            ("notes", "PPC_HIDDEN_WM2_BLIND_EVAL_KEY_DO_NOT_EXPORT"),
            ("notes", "contains blind_eval_key value"),
            ("notes", "contains realism_prior"),
            ("notes", "raw column Feature_01 leaked"),
            ("notes", "refinery_a_realism_priors_v2 leaked"),
            ("notes", "white_noise_pct_span leaked"),
            ("notes", "static_bias_pct_span leaked"),
            ("notes", "stiction_s_pct leaked"),
            ("notes", "stiction_j_pct leaked"),
            ("notes", "hidden_truth leaked"),
            ("notes", "canonical_world_snapshots leaked"),
            ("notes", "canonical_world_truth leaked"),
            ("notes", "evaluation_scoring_keys leaked"),
            ("raw_bytes", b"embedded blind_eval_key bytes"),
            ("raw_bytearray", bytearray(b"embedded realism_prior bytes")),
            ("tag_set", {"hidden_canary"}),
            ("tag_frozenset", frozenset({"REAL_CEP_FCC"})),
            ("b64_payload", base64.b64encode(b"hidden_scoring_key").decode("ascii")),
            ("hex_payload", b"canonical_world_truth".hex()),
            ("utf16_bytes", "blind_eval_key".encode("utf-16-le")),
            ("gzip_bytes", gzip.compress(b"white_noise_pct_span")),
            ("prefixed_b64", "x_" + base64.b64encode(b"hidden_scoring_key").decode("ascii")),
            ("odd_hex", "a" + b"canonical_world_truth".hex()),
            ("multiline_b64", "\n".join(base64.b64encode(b"hidden_scoring_key").decode("ascii")[i:i + 12] for i in range(0, 24, 12))),
            ("short_b64_seed_salt", "c2VlZF9zYWx0"),
            ("short_b64_salt_hex", "c2FsdF9oZXg="),
            ("short_b64_real_cep", "cmVhbF9jZXA="),
            ("short_b64_feature", "ZmVhdHVyZV8="),
            ("truncated_gzip", gzip.compress(b"hidden_scoring_key")[:-4]),
            ("hidden_bucket_uri", "r2://pearland-petroleum-hidden/e7_answer_key"),
        ):
            mutated = copy.deepcopy(pkg)
            mutated[injected_key] = injected_val
            with self.subTest(injected_key=injected_key, injected_val=injected_val):
                self.assertGreater(len(scan_j36_readiness_payload(mutated)), 0)

        # 5-layer base64 sits inside _MAX_FALLBACK_DEPTH=8 and decodes hidden_scoring_key.
        b64_5 = b"hidden_scoring_key"
        for _ in range(5):
            b64_5 = base64.b64encode(b64_5)
        mutated_5 = copy.deepcopy(pkg)
        mutated_5["notes"] = b64_5.decode("ascii")
        hits_5 = scan_j36_readiness_payload(mutated_5)
        self.assertTrue(any("hidden_scoring_key" in h for h in hits_5), hits_5)

        # Benign 9-layer stacks exceed _MAX_FALLBACK_DEPTH=8 and MUST explicitly emit
        # DECODE_DEPTH_EXCEEDED_UNSCANNED (never suppressed by sentinel text).
        benign_b64_9 = b"ordinary"
        benign_gz_9 = b"ordinary"
        benign_raw_9 = b"ordinary"
        benign_zlib_gap_9 = b"ordinary"
        for _ in range(9):
            benign_b64_9 = base64.b64encode(benign_b64_9)
            benign_gz_9 = gzip.compress(benign_gz_9)
            co = zlib.compressobj(wbits=-zlib.MAX_WBITS)
            benign_raw_9 = co.compress(benign_raw_9) + co.flush()
            benign_zlib_gap_9 = zlib.compress(benign_zlib_gap_9) + b"!"
        for label, raw_stack in (
            ("b64_9_with_sentinel_text", b"decode_depth_exceeded_unscanned " + benign_b64_9),
            ("gz_9", base64.b64encode(benign_gz_9)),
            ("raw_deflate_9", base64.b64encode(benign_raw_9)),
            ("zlib_gap_9", base64.b64encode(benign_zlib_gap_9)),
        ):
            with self.subTest(label=label):
                fb_hits = _scan_bytes_for_markers_fallback(raw_stack, ("hidden_scoring_key",))
                self.assertIn("DECODE_DEPTH_EXCEEDED_UNSCANNED", fb_hits, msg=f"{label}: {fb_hits}")
                mutated = copy.deepcopy(pkg)
                mutated["notes"] = raw_stack.decode("ascii")
                hits = scan_j36_readiness_payload(mutated)
                self.assertTrue(
                    any("DECODE_DEPTH_EXCEEDED_UNSCANNED" in h for h in hits),
                    msg=f"{label}: {hits}",
                )

        # Complete valid RFC 1952 gzip headers hiding secrets inside FEXTRA, FNAME, FCOMMENT,
        # concatenated members, garbage-prefixed members, and RFC 1952 FEXTRA subfields.
        hidden_gz = gzip.compress(b"hidden_scoring_key")
        clean_body = gzip.compress(b"ok")[10:]
        fextra_bytes = len(hidden_gz).to_bytes(2, "little") + hidden_gz
        gz_with_fextra = b"\x1f\x8b\x08\x04\x00\x00\x00\x00\x00\xff" + fextra_bytes + clean_body
        gz_with_fname = b"\x1f\x8b\x08\x08\x00\x00\x00\x00\x00\xff" + b"hidden_scoring_key\x00" + clean_body
        gz_with_fcomment = b"\x1f\x8b\x08\x10\x00\x00\x00\x00\x00\xff" + b"c2VlZF9zYWx0\x00" + clean_body
        co_sub = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        raw_secret = co_sub.compress(b"hidden_scoring_key") + co_sub.flush()
        subfield = b"PP" + len(raw_secret).to_bytes(2, "little") + raw_secret
        gz_with_subfield = (
            b"\x1f\x8b\x08\x04\x00\x00\x00\x00\x00\xff"
            + len(subfield).to_bytes(2, "little")
            + subfield
            + clean_body
        )
        concat_gz_fextra = gzip.compress(b"ok") + gz_with_fextra
        for label, gz_blob in (
            ("gzip_valid_fextra_nested_gz", base64.b64encode(gz_with_fextra).decode("ascii")),
            ("gzip_valid_fname_secret", base64.b64encode(gz_with_fname).decode("ascii")),
            ("gzip_valid_fcomment_b64", base64.b64encode(gz_with_fcomment).decode("ascii")),
            ("gzip_concat_fextra_raw", concat_gz_fextra),
            ("gzip_concat_fextra_b64", base64.b64encode(concat_gz_fextra).decode("ascii")),
            ("gzip_prefixed_bang_fextra_b64", base64.b64encode(b"!" + gz_with_fextra).decode("ascii")),
            ("gzip_fextra_subfield_raw_deflate", base64.b64encode(gz_with_subfield).decode("ascii")),
        ):
            mutated = copy.deepcopy(pkg)
            mutated["notes"] = gz_blob
            with self.subTest(label=label):
                hits = scan_j36_readiness_payload(mutated)
                self.assertGreater(len(hits), 0, msg=f"Missed {label}")
                self.assertTrue(
                    any("hidden_scoring_key" in h or "seed_salt" in h for h in hits),
                    msg=f"Unexpected hits for {label}: {hits}",
                )

        # Repeated unclosed/closed/flagless/2-byte gzip header bombs must hit budget fast through the
        # PUBLIC scan_j36_readiness_payload API (aborting before frozen v1/v2 loops).
        two_byte_magic_bomb = b"\x1f\x8b\x00\x00" * 100_000
        for label, bomb in (
            ("unclosed_fname_bomb", b"\x1f\x8b\x08\x08\x01\x01\x01\x01\x01\x01" * 5000),
            ("closed_fname_bomb", b"\x1f\x8b\x08\x08\x01\x01\x01\x01\x01\x01A\x00" * 50_000),
            ("flagless_gz_bomb", b"\x1f\x8b\x08\x00\x01\x01\x01\x01\x01\x01" * 50_000),
            ("two_byte_magic_bomb_raw", two_byte_magic_bomb),
            ("two_byte_magic_bomb_b64", base64.b64encode(two_byte_magic_bomb).decode("ascii")),
        ):
            with self.subTest(label=label):
                bomb_payload = copy.deepcopy(pkg)
                bomb_payload["notes"] = bomb
                bomb_hits = scan_j36_readiness_payload(bomb_payload)
                self.assertTrue(
                    any("DECOMPRESSION_BUDGET_EXCEEDED_UNSCANNED" in h for h in bomb_hits),
                    msg=f"{label}: {bomb_hits}",
                )

        # Gzip where emitted FNAME + decompressed body == 1_048_576 EXACTLY must fail closed on budget.
        exact_body_plain_len = 600_000
        exact_fname_len = 1_048_576 - exact_body_plain_len
        exact_gz_buf = (
            b"\x1f\x8b\x08\x08\x00\x00\x00\x00\x00\xff"
            + (b"F" * exact_fname_len)
            + b"\x00"
            + gzip.compress(b"Z" * exact_body_plain_len)[10:]
        )
        self.assertEqual(exact_fname_len + exact_body_plain_len, 1_048_576)
        exact_hits = _scan_bytes_for_markers_fallback(exact_gz_buf, ("hidden_scoring_key",))
        self.assertIn("DECOMPRESSION_BUDGET_EXCEEDED_UNSCANNED", exact_hits)

        # End-to-end zero-budget bypass regression: outer gzip FNAME with \n-wrapped (every 8 chars)
        # base64 of truncated zlib stream + benign body pushing total_bytes == 1_048_576 when
        # all queued offsets (0, 1, 2) are accounted for. Spy confirms remaining_bytes == 0 is hit.
        from evaluations import j36_empirical_readiness as _j36_mod
        trunc_zlib_secret = zlib.compress(b"hidden_scoring_key", level=3)[:-2]
        trunc_b64_raw = base64.b64encode(trunc_zlib_secret)
        wrapped_trunc_b64 = b"\n".join(
            trunc_b64_raw[i : i + 8] for i in range(0, len(trunc_b64_raw), 8)
        )
        # Offset 0 (24 B) + offset 1 (23 B) + offset 2 (22 B) = 69 B queued from wrapped_trunc_b64.
        queued_b64_bytes = 0
        for off in (0, 1, 2, 3):
            sub = trunc_b64_raw[off:]
            norm = sub.replace(b"-", b"+").replace(b"_", b"/").rstrip(b"=")
            if len(norm) % 4 == 1:
                continue
            padded = norm + b"=" * ((-len(norm)) % 4)
            try:
                dec = base64.b64decode(padded, validate=True)
            except ValueError:
                continue
            if len(dec) >= 8:
                queued_b64_bytes += len(dec)
        pad_body_len = 1_048_576 - len(wrapped_trunc_b64) - queued_b64_bytes
        e2e_zero_gz = (
            b"\x1f\x8b\x08\x08\x00\x00\x00\x00\x00\xff"
            + wrapped_trunc_b64
            + b"\x00"
            + gzip.compress(b"! " * (pad_body_len // 2) + (b"!" if pad_body_len % 2 else b""))[10:]
        )
        zero_rem_calls: list[tuple[int, bool]] = []
        orig_decomp = _j36_mod._decompress_members_fail_closed

        def _spy_decomp(*args, **kwargs):
            res = orig_decomp(*args, **kwargs)
            if kwargs.get("remaining_bytes") == 0:
                zero_rem_calls.append((0, res[1]))
            return res

        with mock.patch.object(_j36_mod, "_decompress_members_fail_closed", side_effect=_spy_decomp):
            e2e_fb_hits = _scan_bytes_for_markers_fallback(e2e_zero_gz, ("hidden_scoring_key",))
        self.assertIn("DECOMPRESSION_BUDGET_EXCEEDED_UNSCANNED", e2e_fb_hits)
        self.assertTrue(
            any(rem == 0 and b_exc for rem, b_exc in zero_rem_calls),
            msg=f"Expected remaining_bytes == 0 returning budget_exceeded=True, saw {zero_rem_calls}",
        )
        e2e_payload = copy.deepcopy(pkg)
        e2e_payload["notes"] = e2e_zero_gz
        e2e_hits = scan_j36_readiness_payload(e2e_payload)
        self.assertTrue(
            any(
                "DECOMPRESSION_BUDGET_EXCEEDED_UNSCANNED" in h or "hidden_scoring_key" in h
                for h in e2e_hits
            ),
            msg=f"Missed zero-budget truncated-zlib FNAME bypass: {e2e_hits}",
        )

        # Plain uncompressed 1 MiB ASCII text (including "x^2") must return [].
        plain_1mib = b"! " * 524_288
        self.assertEqual(len(plain_1mib), 1_048_576)
        self.assertEqual(_scan_bytes_for_markers_fallback(plain_1mib, ("hidden_scoring_key",)), [])

        plain_1mib_xcaret = (b"a " * 5) + b"x^2 " + (b"! " * 524_281)
        self.assertEqual(len(plain_1mib_xcaret), 1_048_576)
        self.assertEqual(_scan_bytes_for_markers_fallback(plain_1mib_xcaret, ("hidden_scoring_key",)), [])

        # Large ~1.04 MB ASCII with 10,000 "x^2 + " runs (raw and gzip-wrapped) stay O(N).
        # Raw returns []. Gzip-wrapped fails closed on output budget because the 1_040_000 B
        # child leaves only 8_576 B for 10,000 1-byte partial recoveries. A smaller gzip-wrapped
        # x^ run returns [] cleanly while still skipping frozen v1/v2 via saw_heavy_xcaret.
        big_xcaret = (b"x^2 + " * 10_000) + (b"! " * 490_000)
        self.assertLessEqual(len(big_xcaret), 1_048_576)
        big_xc_payload = copy.deepcopy(pkg)
        big_xc_payload["notes"] = big_xcaret
        self.assertEqual(scan_j36_readiness_payload(big_xc_payload), [])

        big_xc_gz_payload = copy.deepcopy(pkg)
        big_xc_gz_payload["notes"] = gzip.compress(big_xcaret)
        big_xc_gz_hits = scan_j36_readiness_payload(big_xc_gz_payload)
        self.assertTrue(
            any("DECOMPRESSION_BUDGET_EXCEEDED_UNSCANNED" in h for h in big_xc_gz_hits),
            msg=f"big_xcaret_gzip: {big_xc_gz_hits}",
        )

        med_xc_gz_bytes = gzip.compress((b"x^2 + " * 1000) + (b"! " * 20_000))
        med_xc_gz_payload = copy.deepcopy(pkg)
        med_xc_gz_payload["notes"] = med_xc_gz_bytes
        try:
            from evaluations import v2_boundary_audit as _v2_ba
        except ImportError:
            self.assertEqual(scan_j36_readiness_payload(med_xc_gz_payload), [])
        else:
            with mock.patch.object(
                _v2_ba,
                "scan_observable_bytes_v2",
                wraps=_v2_ba.scan_observable_bytes_v2,
            ) as _spy_v2:
                self.assertEqual(scan_j36_readiness_payload(med_xc_gz_payload), [])
                self.assertFalse(
                    any(c.args and c.args[0] == med_xc_gz_bytes for c in _spy_v2.call_args_list),
                    msg="Expected gzip-wrapped heavy x^ payload to skip scan_observable_bytes_v2",
                )

        # Heavy "x^" and non-zero offset corrupt-header raw-deflate recovery + PAR1 fail-closed.
        co_xc = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        raw_xc_secret = co_xc.compress(b"hidden_scoring_key") + co_xc.flush()
        corrupt_gz_prefixed = base64.b64encode(
            b"!" + b"\x1f\x8b\x09\x00\x00\x00\x00\x00\x00\xff" + raw_xc_secret
        ).decode("ascii")
        corrupt_2b_gz_prefixed = base64.b64encode(b"!" + b"\x1f\x8b" + raw_xc_secret).decode("ascii")
        b64_par1 = base64.b64encode(b"PAR1" + b"\x00" * 16 + b"PAR1").decode("ascii")
        for label, xc_bypass, expect_substr in (
            (
                "xcaret_corrupt_zlib_header",
                "x^" * 257 + " " + base64.b64encode(b"\x78\x00" + raw_xc_secret).decode("ascii"),
                "hidden_scoring_key",
            ),
            (
                "xcaret_corrupt_gzip_header",
                "x^" * 257 + " " + base64.b64encode(b"\x1f\x8b\x09\x00\x00\x00\x00\x00\x00\xff" + raw_xc_secret).decode("ascii"),
                "hidden_scoring_key",
            ),
            (
                "xcaret_corrupt_gzip_header_prefixed",
                "x^" * 257 + " " + corrupt_gz_prefixed,
                "hidden_scoring_key",
            ),
            (
                "xcaret_corrupt_2b_gzip_prefixed",
                "x^" * 257 + " " + corrupt_2b_gz_prefixed,
                "hidden_scoring_key",
            ),
            (
                "corrupt_gzip_header_prefixed_no_xcaret",
                corrupt_gz_prefixed,
                "hidden_scoring_key",
            ),
            (
                "corrupt_2b_gzip_prefixed_no_xcaret",
                corrupt_2b_gz_prefixed,
                "hidden_scoring_key",
            ),
            (
                "xcaret_b64_par1",
                "x^" * 257 + " " + b64_par1,
                "DECOMPRESSION_ERROR_UNSCANNED",
            ),
        ):
            xc_b_payload = copy.deepcopy(pkg)
            xc_b_payload["notes"] = xc_bypass
            with self.subTest(label=label):
                xc_b_hits = scan_j36_readiness_payload(xc_b_payload)
                self.assertTrue(
                    any(expect_substr in h for h in xc_b_hits),
                    msg=f"{label}: expected {expect_substr!r}, got {xc_b_hits}",
                )

        # Base64 PAR1 without "x^" * 257 always fails closed even when pyarrow is installed.
        par1_payload = copy.deepcopy(pkg)
        par1_payload["notes"] = b64_par1
        par1_hits = scan_j36_readiness_payload(par1_payload)
        self.assertTrue(
            any("DECOMPRESSION_ERROR_UNSCANNED" in h for h in par1_hits),
            msg=f"Expected unconditional PAR1 fail-closed, got {par1_hits}",
        )

        # Clean ASCII containing "PAR1" (including starting and ending with "PAR1") must not false-positive.
        for label, clean_par1_text in (
            ("par1_vs_par1", "PAR1 vs PAR1"),
            ("xcaret_param_par1", "x^2 + " * 257 + " parameter PAR1"),
            ("xcaret_two_par1_text", "x^2 + " * 257 + " PAR1 vs PAR1"),
            ("xcaret_bounded_par1_text", "PAR1 " + "x^2 + " * 257 + " PAR1"),
        ):
            clean_par1_payload = copy.deepcopy(pkg)
            clean_par1_payload["notes"] = clean_par1_text
            with self.subTest(label=label):
                self.assertEqual(scan_j36_readiness_payload(clean_par1_payload), [])

        # Repeated ASCII "x^2 + " must not trip _MAX_GZIP_MEMBER_STEPS.
        for reps in (260, 1000):
            xc_payload = copy.deepcopy(pkg)
            xc_payload["notes"] = "x^2 + " * reps
            with self.subTest(reps=reps):
                self.assertEqual(scan_j36_readiness_payload(xc_payload), [])

        # Valid empty gzip and zlib streams return [], while raw-deflate empty b"\x03\x00" fails closed.
        for label, empty_stream in (
            ("empty_gzip", gzip.compress(b"")),
            ("empty_zlib", zlib.compress(b"")),
        ):
            empty_payload = copy.deepcopy(pkg)
            empty_payload["notes"] = empty_stream
            with self.subTest(label=label):
                self.assertEqual(scan_j36_readiness_payload(empty_payload), [])
        self.assertEqual(
            _scan_bytes_for_markers_fallback(b"\x03\x00", ("hidden_scoring_key",)),
            ["DECOMPRESSION_ERROR_UNSCANNED"],
        )

        # _MAX_GZIP_MEMBER_STEPS must count each gzip member exactly once (129 ok, 257 over budget).
        from evaluations.j36_empirical_readiness import _decompress_members_fail_closed
        _, flag_129, clean_129 = _decompress_members_fail_closed(gzip.compress(b"a") * 129)
        self.assertFalse(flag_129)
        self.assertTrue(clean_129)
        self.assertEqual(_scan_bytes_for_markers_fallback(gzip.compress(b"a") * 129, ("hidden_scoring_key",)), [])
        _, flag_257, _ = _decompress_members_fail_closed(gzip.compress(b"a") * 257)
        self.assertTrue(flag_257)

        # Zero remaining budget must fail closed immediately on any stream without probing.
        co_zero = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        real_raw_secret = co_zero.compress(b"hidden_scoring_key") + co_zero.flush()
        _, zero_budget_flag, _ = _decompress_members_fail_closed(
            real_raw_secret,
            remaining_bytes=0,
        )
        self.assertTrue(zero_budget_flag)
        real_zlib_secret = zlib.compress(b"hidden_scoring_key", level=3)
        self.assertEqual(real_zlib_secret[:2], b"\x78\x5e")
        _, zero_zlib_flag, _ = _decompress_members_fail_closed(
            real_zlib_secret,
            remaining_bytes=0,
        )
        self.assertTrue(zero_zlib_flag)
        _, zero_trunc_flag, _ = _decompress_members_fail_closed(
            trunc_zlib_secret,
            remaining_bytes=0,
        )
        self.assertTrue(zero_trunc_flag)

        # Raw bytes and base64-wrapped valid gzip with corrupt/opaque FNAME, FCOMMENT, prefixed
        # raw-deflate FEXTRA subfield, or opaque/prefixed gzip BODY must fail closed.
        prefixed_raw = b"!" + raw_secret
        prefixed_sf = b"PP" + len(prefixed_raw).to_bytes(2, "little") + prefixed_raw
        gz_fname_opaque = b"\x1f\x8b\x08\x08\x00\x00\x00\x00\x00\xff" + b"\x78\x9cAABB\x00" + clean_body
        gz_fcomment_opaque = b"\x1f\x8b\x08\x10\x00\x00\x00\x00\x00\xff" + b"\x78\x9cAABB\x00" + clean_body
        gz_fextra_prefixed = (
            b"\x1f\x8b\x08\x04\x00\x00\x00\x00\x00\xff"
            + len(prefixed_sf).to_bytes(2, "little")
            + prefixed_sf
            + clean_body
        )
        gz_fextra_opaque_si = (
            b"\x1f\x8b\x08\x04\x00\x00\x00\x00\x00\xff"
            + len(b"\x78\x9c\x04\x00AABB").to_bytes(2, "little")
            + b"\x78\x9c\x04\x00AABB"
            + clean_body
        )
        gz_fextra_split_si = (
            b"\x1f\x8b\x08\x04\x00\x00\x00\x00\x00\xff"
            + len(b"hi\x00\x00dd\x00\x00en\x00\x00_s\x00\x00co\x00\x00ri\x00\x00ng\x00\x00_k\x00\x00ey\x00\x00").to_bytes(2, "little")
            + b"hi\x00\x00dd\x00\x00en\x00\x00_s\x00\x00co\x00\x00ri\x00\x00ng\x00\x00_k\x00\x00ey\x00\x00"
            + clean_body
        )
        gz_body_prefixed_raw = gzip.compress(b"!" + raw_secret)
        gz_body_opaque = gzip.compress(b"\x78\x9cAABB")
        zlib_body_prefixed_raw = zlib.compress(b"!" + raw_secret)
        zlib_body_opaque = zlib.compress(b"\x78\x9cAABB")
        fextra_split_payload = b"PP\x07\x00hidden_PP\x0b\x00scoring_key"
        gz_fextra_split_payload = (
            b"\x1f\x8b\x08\x04\x00\x00\x00\x00\x00\xff"
            + len(fextra_split_payload).to_bytes(2, "little")
            + fextra_split_payload
            + clean_body
        )
        fextra_split_b64 = b"PP\x06\x00c2VlZFPP\x06\x009zYWx0"
        gz_fextra_split_b64 = (
            b"\x1f\x8b\x08\x04\x00\x00\x00\x00\x00\xff"
            + len(fextra_split_b64).to_bytes(2, "little")
            + fextra_split_b64
            + clean_body
        )
        for label, payload_val in (
            ("raw_gz_fname_opaque", gz_fname_opaque),
            ("raw_gz_fcomment_opaque", gz_fcomment_opaque),
            ("raw_gz_fextra_prefixed_raw", gz_fextra_prefixed),
            ("raw_gz_fextra_opaque_si", gz_fextra_opaque_si),
            ("raw_gz_fextra_split_si", gz_fextra_split_si),
            ("raw_gz_fextra_split_payload", gz_fextra_split_payload),
            ("raw_gz_fextra_split_b64", gz_fextra_split_b64),
            ("b64_gz_fname_opaque", base64.b64encode(gz_fname_opaque).decode("ascii")),
            ("b64_gz_fcomment_opaque", base64.b64encode(gz_fcomment_opaque).decode("ascii")),
            ("b64_gz_fextra_prefixed_raw", base64.b64encode(gz_fextra_prefixed).decode("ascii")),
            ("b64_gz_fextra_opaque_si", base64.b64encode(gz_fextra_opaque_si).decode("ascii")),
            ("b64_gz_fextra_split_si", base64.b64encode(gz_fextra_split_si).decode("ascii")),
            ("b64_gz_fextra_split_payload", base64.b64encode(gz_fextra_split_payload).decode("ascii")),
            ("b64_gz_fextra_split_b64", base64.b64encode(gz_fextra_split_b64).decode("ascii")),
            ("b64_gz_body_prefixed_raw", base64.b64encode(gz_body_prefixed_raw).decode("ascii")),
            ("b64_gz_body_opaque", base64.b64encode(gz_body_opaque).decode("ascii")),
            ("b64_zlib_body_prefixed_raw", base64.b64encode(zlib_body_prefixed_raw).decode("ascii")),
            ("b64_zlib_body_opaque", base64.b64encode(zlib_body_opaque).decode("ascii")),
        ):
            mutated = copy.deepcopy(pkg)
            mutated["notes"] = payload_val
            with self.subTest(label=label):
                hits = scan_j36_readiness_payload(mutated)
                self.assertTrue(
                    any(
                        "DECOMPRESSION_ERROR_UNSCANNED" in h
                        or "hidden_scoring_key" in h
                        or "seed_salt" in h
                        for h in hits
                    ),
                    msg=f"{label}: {hits}",
                )

        # Benign base64-wrapped valid gzip and zlib bodies return [].
        for label, clean_stream in (
            ("clean_b64_gz", gzip.compress(b"clean text")),
            ("clean_b64_zlib", zlib.compress(b"clean text")),
        ):
            clean_b64_stream = copy.deepcopy(pkg)
            clean_b64_stream["notes"] = base64.b64encode(clean_stream).decode("ascii")
            with self.subTest(label=label):
                self.assertEqual(scan_j36_readiness_payload(clean_b64_stream), [])

        # Real 2060-byte gzip stream whose first 4 bytes (\x1f\x8b\x08\x08) superficially frame as an
        # RFC 1952 subfield (SI1=0x1f, SI2=0x8b, LEN=0x0808 -> 2056 bytes after the 4-byte header).
        # Deleting raw FEXTRA emission would strip the 4-byte gzip header and miss hidden_scoring_key.
        secret_body = gzip.compress(b"hidden_scoring_key")[10:]
        pad_fname_len = 2060 - 10 - 1 - len(secret_body)
        real_2060_gz = b"\x1f\x8b\x08\x08\x00\x00\x00\x00\x00\xff" + (b"A" * pad_fname_len) + b"\x00" + secret_body
        self.assertEqual(len(real_2060_gz), 2060)
        gz_nested_fextra = (
            b"\x1f\x8b\x08\x04\x00\x00\x00\x00\x00\xff"
            + len(real_2060_gz).to_bytes(2, "little")
            + real_2060_gz
            + clean_body
        )
        nested_payload = copy.deepcopy(pkg)
        nested_payload["notes"] = base64.b64encode(gz_nested_fextra).decode("ascii")
        nested_hits = scan_j36_readiness_payload(nested_payload)
        self.assertTrue(
            any("hidden_scoring_key" in h for h in nested_hits),
            msg=f"Missed nested 2060-byte gzip inside FEXTRA: {nested_hits}",
        )

        # Benign raw bytes gzip with clean FNAME, FCOMMENT, clean FEXTRA subfield, and empty PP\x00\x00 return [].
        benign_sf = b"PP" + len(b"meta").to_bytes(2, "little") + b"meta"
        benign_gz = (
            b"\x1f\x8b\x08\x1c\x00\x00\x00\x00\x00\xff"
            + len(benign_sf).to_bytes(2, "little")
            + benign_sf
            + b"report.txt\x00"
            + b"clean note\x00"
            + clean_body
        )
        benign_payload = copy.deepcopy(pkg)
        benign_payload["notes"] = benign_gz
        self.assertEqual(scan_j36_readiness_payload(benign_payload), [])

        empty_sf_gz = b"\x1f\x8b\x08\x04\x00\x00\x00\x00\x00\xff" + b"\x04\x00PP\x00\x00" + clean_body
        empty_sf_payload = copy.deepcopy(pkg)
        empty_sf_payload["notes"] = empty_sf_gz
        self.assertEqual(scan_j36_readiness_payload(empty_sf_payload), [])

        # Encoded and byte mapping keys are scanned just like values.
        for bad_key in (
            base64.b64encode(b"hidden_scoring_key").decode("ascii"),
            b"canonical_world_truth".hex(),
            "blind_eval_key".encode("utf-16-le"),
            "c2VlZF9zYWx0",
        ):
            mutated = copy.deepcopy(pkg)
            mutated[bad_key] = 1
            with self.subTest(bad_key=bad_key):
                self.assertGreater(len(scan_j36_readiness_payload(mutated)), 0)

        # Split gzip members, corrupt-CRC gzip wrapped in base64, = boundary, 11-char unpadded b64,
        # and corrupt zlib header must all fail closed.
        corrupt_crc_gz = bytearray(gzip.compress(b"c2VlZF9zYWx0"))
        corrupt_crc_gz[-5] ^= 0xFF
        for label, bad_val in (
            ("split_gzip_plaintext", gzip.compress(b"hidden_") + gzip.compress(b"scoring_key")),
            ("split_gzip_b64", gzip.compress(b"c2VlZF9") + gzip.compress(b"zYWx0")),
            ("b64_corrupt_crc_gzip", base64.b64encode(bytes(corrupt_crc_gz)).decode("ascii")),
            ("b64_after_equals", "token=aGlkZGVuX3Njb3Jpbmdfa2V5"),
            ("b64_padded_before_x", "c2FsdF9oZXg=x"),
            ("unpadded_11_salt_hex", "c2FsdF9oZXg"),
            ("unpadded_11_real_cep", "cmVhbF9jZXA"),
            ("unpadded_11_feature", "ZmVhdHVyZV8"),
            ("unpadded_11_punct", "(c2FsdF9oZXg)"),
            ("unpadded_11_prefix", "xc2FsdF9oZXg"),
            ("corrupt_zlib_header", b"\x78\x9c\x41\x41\x42\x42"),
            ("b64_garbage_prefix_gzip", base64.b64encode(b"!" + gzip.compress(b"hidden_scoring_key")).decode("ascii")),
            ("b64_gzip_gap_gzip", base64.b64encode(gzip.compress(b"ok") + b"!" + gzip.compress(b"c2VlZF9zYWx0")).decode("ascii")),
            (
                "b64_fextra_incomplete_gzip_prefix",
                base64.b64encode(
                    b"\x1f\x8b\x08\x04\x00\x00\x00\x00\x00\xff\xff\xff"
                    + gzip.compress(b"hidden_scoring_key")
                ).decode("ascii"),
            ),
            ("wrapped_b64_in_prose", "note: aGlkZGVu\nX3Njb3Jp\nbmdfa2V5"),
            ("wrapped_12char_b64_in_prose", "note: c2Vl\nZF9z\nYWx0"),
            ("wrapped_hex_in_prose", "note: 73656564\n5f73616c\n74"),
        ):
            mutated = copy.deepcopy(pkg)
            mutated["notes"] = bad_val
            with self.subTest(label=label):
                hits = scan_j36_readiness_payload(mutated)
                self.assertGreater(len(hits), 0, msg=f"Missed {label}")

        # Exact 1 MiB compressed stream must not crash decoder.flush(0) and fails closed because
        # popping the 1 MiB decompressed child enters _decompress_members_fail_closed with remaining_bytes == 0.
        exact_1mib_gz = gzip.compress(b"A" * 1_048_576)
        exact_1mib_payload = copy.deepcopy(pkg)
        exact_1mib_payload["notes"] = exact_1mib_gz
        exact_1mib_hits = scan_j36_readiness_payload(exact_1mib_payload)
        self.assertTrue(
            any("DECOMPRESSION_BUDGET_EXCEEDED_UNSCANNED" in h for h in exact_1mib_hits),
            msg=f"Expected budget sentinel, got {exact_1mib_hits}",
        )

        # Clean regression SHA-256, 40-hex commit SHA, and ~600-char prose string must not false-positive.
        clean_sha256_payload = copy.deepcopy(pkg)
        clean_sha256_payload["notes"] = "0275ced0dcedf4e1a567a5b19724241be382659a152c3b22ebfb8a914819a3cd"
        self.assertEqual(scan_j36_readiness_payload(clean_sha256_payload), [])

        clean_commit_payload = copy.deepcopy(pkg)
        clean_commit_payload["notes"] = "c49639c94077514c718d6b5f0b8639b403e7de18"
        self.assertEqual(scan_j36_readiness_payload(clean_commit_payload), [])

        clean_prose_payload = copy.deepcopy(pkg)
        clean_prose_payload["notes"] = (
            "This readiness package records the five approved benchmark operating modes, "
            "the restated processing-gain basis, the single narrow high-severity FCC gas "
            "yield regression envelope, and the Equinor crude assay cut-level audit. "
        ) * 3
        self.assertGreaterEqual(len(clean_prose_payload["notes"]), 600)
        self.assertEqual(scan_j36_readiness_payload(clean_prose_payload), [])

        # Clean BOM-less UTF-16-LE ASCII text and ASCII math starting with "x^" must not false-positive.
        clean_utf16 = copy.deepcopy(pkg)
        clean_utf16["notes"] = "clean refinery summary".encode("utf-16-le")
        self.assertEqual(scan_j36_readiness_payload(clean_utf16), [])

        clean_math = copy.deepcopy(pkg)
        clean_math["notes"] = "x^2 correlation check"
        self.assertEqual(scan_j36_readiness_payload(clean_math), [])

        # When v2_boundary_audit is importable, confirm scan_j36_readiness_payload actually invokes it.
        try:
            from evaluations import v2_boundary_audit
        except ImportError:
            pass
        else:
            with mock.patch.object(
                v2_boundary_audit,
                "scan_observable_bytes_v2",
                wraps=v2_boundary_audit.scan_observable_bytes_v2,
            ) as spy:
                self.assertEqual(scan_j36_readiness_payload(pkg), [])
                self.assertGreater(spy.call_count, 0)

        # Spoofed nested legacy_flagged_tracked_files path must NOT bypass the allowlist.
        spoofed = copy.deepcopy(pkg)
        spoofed["nested"] = {
            "legacy_flagged_tracked_files": [
                {"flagged_path": "evaluation/hidden/wm2_blind_eval_answer_key.json"}
            ]
        }
        self.assertGreater(len(scan_j36_readiness_payload(spoofed)), 0)

        # Top-level key literally mimicking the flattened path string must NOT bypass the allowlist.
        spoofed_flat = copy.deepcopy(pkg)
        spoofed_flat["legacy_flagged_tracked_files[0].flagged_path"] = (
            "evaluation/hidden/wm2_blind_eval_answer_key.json"
        )
        self.assertGreater(len(scan_j36_readiness_payload(spoofed_flat)), 0)

    def test_golden_fixture_tampering_and_leak_findings_fail_closed(self) -> None:
        # Digest mismatch fails closed.
        with tempfile.TemporaryDirectory(prefix="ppc-j36-digest-") as td:
            root = Path(td)
            dst = _copy_golden_fixtures(root)
            eq_path = dst / "equinor_crude_assays_vintage.json"
            eq = json.loads(eq_path.read_text(encoding="utf-8"))
            eq["assays"]["bakken"]["field_provenance"]["o_wt_frac"] = "OBSERVED"
            eq_path.write_text(json.dumps(eq), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "manifest_sha256 mismatch"):
                build_j36_readiness_package(checked_revision="3635566", repo_root=root)

        # Resealed Equinor provenance flip (ESTIMATED -> OBSERVED) still fails closed.
        with tempfile.TemporaryDirectory(prefix="ppc-j36-prov-") as td:
            root = Path(td)
            dst = _copy_golden_fixtures(root)
            eq_path = dst / "equinor_crude_assays_vintage.json"
            eq = json.loads(eq_path.read_text(encoding="utf-8"))
            eq["assays"]["bakken"]["field_provenance"]["o_wt_frac"] = "OBSERVED"
            eq_path.write_text(json.dumps(_reseal_digest(eq, "manifest_sha256")), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "o_wt_frac provenance must be marked ESTIMATED"):
                build_j36_readiness_package(checked_revision="3635566", repo_root=root)

        # Resealed missing cut endpoint fails closed.
        with tempfile.TemporaryDirectory(prefix="ppc-j36-cut-") as td:
            root = Path(td)
            dst = _copy_golden_fixtures(root)
            eq_path = dst / "equinor_crude_assays_vintage.json"
            eq = json.loads(eq_path.read_text(encoding="utf-8"))
            del eq["assays"]["mars"]["observed_tbp_cuts"][0]["start_c"]
            eq_path.write_text(json.dumps(_reseal_digest(eq, "manifest_sha256")), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "failed structural audit"):
                build_j36_readiness_package(checked_revision="3635566", repo_root=root)

        # Non-zero leak_scan_findings in resealed wm2_e7 flags SECRET_OR_SEED_MARKER_PRESENT.
        with tempfile.TemporaryDirectory(prefix="ppc-j36-leak-") as td:
            root = Path(td)
            dst = _copy_golden_fixtures(root)
            wm2_path = dst / "wm2_e7_r2_publication_evidence.json"
            wm2 = json.loads(wm2_path.read_text(encoding="utf-8"))
            wm2["leak_scan_findings"] = 2
            wm2_path.write_text(
                json.dumps(_reseal_digest(wm2, "evidence_digest_sha256")),
                encoding="utf-8",
            )
            pkg = build_j36_readiness_package(checked_revision="3635566", repo_root=root)
            reasons = pkg["e7_and_turing_separation"]["formal_e7_eligibility_check"]["open_reason_codes"]
            self.assertIn("SECRET_OR_SEED_MARKER_PRESENT", reasons)

        # upstream_archive_public_mit=None fails closed as public; non-bool raises ValueError.
        with tempfile.TemporaryDirectory(prefix="ppc-j36-pubmit-") as td:
            root = Path(td)
            dst = _copy_golden_fixtures(root)
            wm2_path = dst / "wm2_e7_r2_publication_evidence.json"
            wm2 = json.loads(wm2_path.read_text(encoding="utf-8"))
            wm2["source_archive_disclosure"]["upstream_archive_public_mit"] = None
            wm2_path.write_text(
                json.dumps(_reseal_digest(wm2, "evidence_digest_sha256")),
                encoding="utf-8",
            )
            pkg = build_j36_readiness_package(checked_revision="3635566", repo_root=root)
            self.assertTrue(pkg["e7_and_turing_separation"]["staging_public_pack"]["upstream_archive_public_mit"])
            self.assertIn(
                "PUBLIC_SOURCE_ARCHIVE",
                pkg["e7_and_turing_separation"]["formal_e7_eligibility_check"]["open_reason_codes"],
            )
            for non_bool in ("", 0, "false"):
                wm2["source_archive_disclosure"]["upstream_archive_public_mit"] = non_bool
                wm2_path.write_text(
                    json.dumps(_reseal_digest(wm2, "evidence_digest_sha256")),
                    encoding="utf-8",
                )
                with self.subTest(non_bool=non_bool), self.assertRaisesRegex(ValueError, "must be bool"):
                    build_j36_readiness_package(checked_revision="3635566", repo_root=root)

        # Zero-width boiling interval, omitted/malformed S/N/H, invalid receipt_times, and malformed metadata fail closed.
        for label, mutate in (
            (
                "zero_width_interval",
                lambda eq: eq["assays"]["bakken"]["observed_tbp_cuts"][1].update({"start_c": "550", "end_c": "550"}),
            ),
            (
                "omitted_sulphur",
                lambda eq: eq["assays"]["bakken"]["observed_tbp_cuts"][1].pop("sulphur_wt_pct"),
            ),
            (
                "malformed_hydrogen",
                lambda eq: eq["assays"]["bakken"]["observed_tbp_cuts"][1].update({"hydrogen_wt_pct": "-"}),
            ),
            (
                "bool_nitrogen",
                lambda eq: eq["assays"]["bakken"]["observed_tbp_cuts"][1].update({"nitrogen_ppm": True}),
            ),
            (
                "receipt_times_string",
                lambda eq: eq["assays"]["bakken"]["metadata"].update({"receipt_times": "TBD"}),
            ),
            (
                "receipt_times_int",
                lambda eq: eq["assays"]["bakken"]["metadata"].update({"receipt_times": 42}),
            ),
            (
                "receipt_times_bad_ts",
                lambda eq: eq["assays"]["bakken"]["metadata"].update({"receipt_times": {"sampled_at_utc": "not-a-timestamp"}}),
            ),
            (
                "receipt_times_null_ts",
                lambda eq: eq["assays"]["bakken"]["metadata"].update({"receipt_times": {"sampled_at_utc": None}}),
            ),
            (
                "metadata_bool",
                lambda eq: eq["assays"]["bakken"]["metadata"].update({"method_and_basis": False}),
            ),
            (
                "shadowed_malformed_metadata",
                lambda eq: (
                    eq["assays"]["bakken"].update({"method_and_basis": "ASTM D2892"}),
                    eq["assays"]["bakken"]["metadata"].update({"method_and_basis": False}),
                ),
            ),
            (
                "non_mapping_metadata",
                lambda eq: eq["assays"]["bakken"].update({"metadata": "not-a-dict"}),
            ),
            (
                "sulphur_above_100_wt_pct",
                lambda eq: eq["assays"]["bakken"]["observed_tbp_cuts"][1].update({"sulphur_wt_pct": 500.0}),
            ),
        ):
            with tempfile.TemporaryDirectory(prefix=f"ppc-j36-{label}-") as td:
                root = Path(td)
                dst = _copy_golden_fixtures(root)
                eq_path = dst / "equinor_crude_assays_vintage.json"
                eq = json.loads(eq_path.read_text(encoding="utf-8"))
                mutate(eq)
                eq_path.write_text(json.dumps(_reseal_digest(eq, "manifest_sha256")), encoding="utf-8")
                with self.subTest(label=label), self.assertRaisesRegex(ValueError, "failed structural audit"):
                    build_j36_readiness_package(checked_revision="3635566", repo_root=root)

        # Non-bool formal_e7_* flags in wm2_e7, wm3_turing, or wm3_val must raise ValueError.
        for filename, digest_key, mutate_fn in (
            (
                "wm2_e7_r2_publication_evidence.json",
                "evidence_digest_sha256",
                lambda d: d["source_archive_disclosure"].update({"formal_e7_protocol_qualified": "false"}),
            ),
            (
                "wm2_e7_r2_publication_evidence.json",
                "evidence_digest_sha256",
                lambda d: d["source_archive_disclosure"].update({"formal_e7_panel_executed": 0}),
            ),
            (
                "wm3_blind_turing_attestation.json",
                "evidence_digest_sha256",
                lambda d: d.update({"formal_e7_protocol_qualified": "false"}),
            ),
            (
                "wm3_plantwide_validation_evidence.json",
                "evidence_digest_sha256",
                lambda d: d.update({"formal_e7_blind_panel_executed": 0}),
            ),
            (
                "wm3_blind_turing_attestation.json",
                "evidence_digest_sha256",
                lambda d: d.pop("formal_e7_protocol_qualified"),
            ),
            (
                "wm3_plantwide_validation_evidence.json",
                "evidence_digest_sha256",
                lambda d: d.pop("formal_e7_blind_panel_executed"),
            ),
        ):
            with tempfile.TemporaryDirectory(prefix="ppc-j36-badbool-") as td:
                root = Path(td)
                dst = _copy_golden_fixtures(root)
                fpath = dst / filename
                data = json.loads(fpath.read_text(encoding="utf-8"))
                mutate_fn(data)
                fpath.write_text(json.dumps(_reseal_digest(data, digest_key)), encoding="utf-8")
                with self.subTest(filename=filename), self.assertRaisesRegex(ValueError, "must be bool"):
                    build_j36_readiness_package(checked_revision="3635566", repo_root=root)

        # String blocking_protocol_gaps and non-mapping hidden_answer_key_r2_publication fail closed.
        for label, mutate_fn, err_re in (
            (
                "blocking_gaps_str",
                lambda d: d["source_archive_disclosure"].update({"blocking_protocol_gaps": "gap"}),
                "blocking_protocol_gaps must be list",
            ),
            (
                "hidden_pub_not_mapping",
                lambda d: d.update({"hidden_answer_key_r2_publication": "invalid"}),
                "hidden_answer_key_r2_publication must be a mapping",
            ),
            (
                "e7_template_not_mapping",
                lambda d: d.update({"e7_protocol_template": []}),
                "e7_protocol_template must be a mapping",
            ),
        ):
            with tempfile.TemporaryDirectory(prefix=f"ppc-j36-{label}-") as td:
                root = Path(td)
                dst = _copy_golden_fixtures(root)
                fpath = dst / "wm2_e7_r2_publication_evidence.json"
                data = json.loads(fpath.read_text(encoding="utf-8"))
                mutate_fn(data)
                fpath.write_text(json.dumps(_reseal_digest(data, "evidence_digest_sha256")), encoding="utf-8")
                with self.subTest(label=label), self.assertRaisesRegex(ValueError, err_re):
                    build_j36_readiness_package(checked_revision="3635566", repo_root=root)

    def test_benchmark_cases_are_deep_copied(self) -> None:
        pkg1 = build_j36_readiness_package(checked_revision="3635566")
        digest1 = pkg1["package_digest_sha256"]
        original_light = pkg1["po12a_benchmark"]["cases"][0]["crude_charge_bbl_per_day"]["light"]
        pkg1["po12a_benchmark"]["cases"][0]["crude_charge_bbl_per_day"]["light"] = 999_999

        pkg2 = build_j36_readiness_package(checked_revision="3635566")
        self.assertEqual(pkg2["po12a_benchmark"]["cases"][0]["crude_charge_bbl_per_day"]["light"], original_light)
        self.assertEqual(PO12A_BENCHMARK_CASES[0]["crude_charge_bbl_per_day"]["light"], original_light)
        self.assertEqual(pkg2["package_digest_sha256"], digest1)


if __name__ == "__main__":
    unittest.main()
