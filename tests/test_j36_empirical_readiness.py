"""Unit tests for J36 / Issue #154 PO-12a / E7 empirical-review readiness package."""
from __future__ import annotations

import copy
import hashlib
import json
import math
from pathlib import Path
import unittest

from evaluations.j36_empirical_readiness import (
    D03_MISSING_EQUINOR_VINTAGE_METADATA,
    D03_REQUIRED_FIELDS,
    FORMAL_E7_STATUS,
    PO12A_BENCHMARK_CASES,
    PO12A_HIGH_SEVERITY_MODE,
    PO12A_TOTAL_CRUDE_BBL_PER_DAY,
    READINESS_PACKAGE_STATUS,
    REPO_ROOT,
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
    is_vr = cut_label == "550-FBP"
    rec = {
        "cut_label": cut_label,
        "native_boiling_interval": {"start_c": 370.0, "end_c": 450.0} if not is_vr else {"start_c": 550.0, "end_c": 800.0},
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

        # Legacy tracked file flagged without reading contents.
        flagged = pkg["legacy_flagged_tracked_files"]
        self.assertEqual(len(flagged), 1)
        self.assertEqual(flagged[0]["flagged_path"], "evaluation/hidden/wm2_blind_eval_answer_key.json")
        self.assertEqual(flagged[0]["citation"], "ADR-0082:48")
        self.assertFalse(flagged[0]["contents_read"])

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

        bad_interval_str = _valid_d03_record()
        bad_interval_str["native_boiling_interval"] = {"start_c": "370", "end_c": "450"}
        self.assertEqual(validate_d03_cut_record(bad_interval_str)["field_status"]["native_boiling_interval"], "INVALID")

        bad_receipts = _valid_d03_record()
        bad_receipts["receipt_times"] = {"sampled_at_utc": "not-a-timestamp"}
        self.assertEqual(validate_d03_cut_record(bad_receipts)["field_status"]["receipt_times"], "INVALID")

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
            ("raw_bytes", b"embedded blind_eval_key bytes"),
            ("raw_bytearray", bytearray(b"embedded realism_prior bytes")),
            ("tag_set", {"hidden_canary"}),
            ("tag_frozenset", frozenset({"REAL_CEP_FCC"})),
        ):
            mutated = copy.deepcopy(pkg)
            mutated[injected_key] = injected_val
            with self.subTest(injected_key=injected_key, injected_val=injected_val):
                self.assertGreater(len(scan_j36_readiness_payload(mutated)), 0)

        # Spoofed nested legacy_flagged_tracked_files path must NOT bypass the allowlist.
        spoofed = copy.deepcopy(pkg)
        spoofed["nested"] = {
            "legacy_flagged_tracked_files": [
                {"flagged_path": "evaluation/hidden/wm2_blind_eval_answer_key.json"}
            ]
        }
        self.assertGreater(len(scan_j36_readiness_payload(spoofed)), 0)


if __name__ == "__main__":
    unittest.main()
