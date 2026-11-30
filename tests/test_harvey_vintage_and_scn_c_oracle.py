"""Offline verification tests for PR-7.1 Hurricane Harvey OBSERVED vintage & SCN-C oracle (ADR-0077 D-14)."""
from __future__ import annotations

import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator, FormatChecker
import yaml

from generators.harvey_vintage_ingest import (
    DEFAULT_OPERATIONAL_BUCKET,
    DEFAULT_VINTAGE_PATH,
    HARVEY_SOURCE_CATALOG,
    _manifest_digest,
    haversine_km,
    ingest_harvey_vintage,
    load_pinned_harvey_vintage,
    main as harvey_ingest_main,
    parse_ncei_hobby_csv,
    parse_nhc_best_track_gz,
    parse_nhc_public_advisory_html,
)
from policy.engine import PolicyGateService

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = REPO_ROOT / "schemas" / "scenario_case.schema.json"
THRESHOLDS_PATH = REPO_ROOT / "schemas" / "policy_thresholds.yaml"
MANIFEST_PATH = REPO_ROOT / "fixtures" / "golden" / "scn_c_harvey_manifest.json"
ORACLE_PATH = REPO_ROOT / "fixtures" / "golden" / "scn_c_harvey_oracle.json"
DESIGN_BASIS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_design_basis.yaml"


class TestHarveyVintageAndScnCOracle(unittest.TestCase):
    def test_committed_harvey_vintage_sha256_and_observed_values(self) -> None:
        vintage = load_pinned_harvey_vintage(DEFAULT_VINTAGE_PATH)
        self.assertEqual(vintage["upload_status"], "UPLOADED_TO_R2")
        self.assertEqual(vintage["r2_bucket"], DEFAULT_OPERATIONAL_BUCKET)
        self.assertEqual(vintage["provenance_class"], "OBSERVED")

        # Deterministic manifest digest excludes generated_at_utc
        recomputed = _manifest_digest(vintage)
        self.assertEqual(vintage["manifest_sha256"], recomputed)
        mutated = dict(vintage)
        mutated["generated_at_utc"] = "2099-01-01T00:00:00Z"
        self.assertEqual(_manifest_digest(mutated), recomputed)

        # Every catalog entry pin matches the committed vintage digest (7 official sources)
        self.assertEqual(len(HARVEY_SOURCE_CATALOG), 7)
        catalog_by_key = {entry["source_key"]: entry for entry in HARVEY_SOURCE_CATALOG}
        self.assertEqual(set(vintage["sources"].keys()), set(catalog_by_key.keys()))
        for key, entry in catalog_by_key.items():
            src = vintage["sources"][key]
            self.assertTrue(entry["expected_sha256"])
            self.assertEqual(src["sha256"], entry["expected_sha256"])
            self.assertTrue(src["roundtrip_verified"])
            self.assertEqual(src["provenance_class"], "OBSERVED")
            self.assertTrue(src["r2_uri"].startswith(f"s3://{DEFAULT_OPERATIONAL_BUCKET}/raw/external/"))

        # Best Track: OBSERVED peaks vs DERIVED summary
        bt = vintage["sources"]["nhc_best_track"]["parsed"]
        self.assertEqual(bt["observed_peaks"]["provenance_class"], "OBSERVED")
        self.assertEqual(bt["observed_peaks"]["peak_vmax_kt"], 115)
        self.assertEqual(bt["observed_peaks"]["peak_mslp_mb"], 937)
        self.assertEqual(bt["observed_peaks"]["peak_timestamp_utc"], "2017-08-26T03:00:00Z")
        self.assertEqual(bt["derived_summary"]["provenance_class"], "DERIVED")
        self.assertAlmostEqual(bt["derived_summary"]["closest_approach_km_to_pearland"], 142.5, places=1)
        self.assertAlmostEqual(bt["derived_summary"]["within_250km_pearland_hours"], 114.0, places=2)
        self.assertEqual(bt["derived_summary"]["within_250km_pearland_fix_count"], 22)

        # NHC Public Advisories #16, #23, #30
        adv16 = vintage["sources"]["nhc_advisory_016"]["parsed"]
        self.assertEqual(adv16["issued_utc"], "2017-08-24T15:00:00Z")
        self.assertEqual(adv16["max_sustained_winds_mph"], 65)
        self.assertEqual(adv16["min_central_pressure_mb"], 982)
        self.assertTrue(adv16["mentions_storm_surge"])
        self.assertTrue(adv16["mentions_flooding_rainfall"])

        adv23 = vintage["sources"]["nhc_advisory_023"]["parsed"]
        self.assertEqual(adv23["issued_utc"], "2017-08-26T03:00:00Z")
        self.assertEqual(adv23["max_sustained_winds_mph"], 130)
        self.assertEqual(adv23["min_central_pressure_mb"], 938)

        adv30 = vintage["sources"]["nhc_advisory_030"]["parsed"]
        self.assertEqual(adv30["issued_utc"], "2017-08-27T21:00:00Z")
        self.assertEqual(adv30["max_sustained_winds_mph"], 40)
        self.assertEqual(adv30["min_central_pressure_mb"], 1000)

        # NCEI Houston Hobby daily observations
        ncei = vintage["sources"]["ncei_hobby_daily"]["parsed"]
        self.assertEqual(ncei["observed_peaks"]["provenance_class"], "OBSERVED")
        self.assertAlmostEqual(ncei["observed_peaks"]["peak_daily_prcp_mm"], 306.6, places=2)
        self.assertAlmostEqual(ncei["observed_peaks"]["peak_wsf2_m_s"], 16.1, places=2)
        self.assertEqual(ncei["derived_summary"]["provenance_class"], "DERIVED")
        self.assertAlmostEqual(ncei["derived_summary"]["cumulative_5day_prcp_mm"], 940.0, places=2)
        self.assertAlmostEqual(ncei["derived_summary"]["peak_wsf2_kt"], 31.3, places=1)

        # EIA PADD 3 refinery utilization & crude input
        util = vintage["sources"]["eia_padd3_utilization"]["parsed"]
        self.assertEqual(util["observed_extremes"]["provenance_class"], "OBSERVED")
        self.assertAlmostEqual(util["observed_extremes"]["pre_harvey_baseline_value"], 96.0, places=2)
        self.assertAlmostEqual(util["observed_extremes"]["trough_value"], 60.7, places=2)
        self.assertAlmostEqual(util["derived_summary"]["drop_from_baseline_abs"], -35.3, places=2)

        crude = vintage["sources"]["eia_padd3_crude_input"]["parsed"]
        self.assertEqual(crude["observed_extremes"]["provenance_class"], "OBSERVED")
        self.assertAlmostEqual(crude["observed_extremes"]["pre_harvey_baseline_value"], 9293.0, places=1)
        self.assertAlmostEqual(crude["observed_extremes"]["trough_value"], 5721.0, places=1)
        self.assertAlmostEqual(crude["derived_summary"]["drop_from_baseline_abs"], -3572.0, places=1)

    def test_refuses_hidden_bucket_fail_closed(self) -> None:
        with self.assertRaisesRegex(ValueError, "non-allowlisted"):
            ingest_harvey_vintage(
                bucket="pearland-petroleum-hidden",
                fetch_fn=lambda _url: b"",
                upload_fn=None,
            )

    def test_two_phase_sha_mismatch_makes_zero_r2_uploads(self) -> None:
        uploads: list[str] = []

        def fake_upload(**kwargs: object) -> dict[str, object]:
            uploads.append(str(kwargs["r2_key"]))
            return {"r2_uri": "s3://fake", "roundtrip_verified": True}

        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaisesRegex(ValueError, "SHA-256 pin mismatch"):
                ingest_harvey_vintage(
                    fetch_fn=lambda _url: b"tampered-bytes",
                    upload_fn=fake_upload,
                    output_path=Path(tmpdir) / "manifest.json",
                )
        self.assertEqual(uploads, [])

    def test_golden_fixture_overwrite_guard_applies_to_dry_run_and_upload(self) -> None:
        with self.assertRaisesRegex(ValueError, "Refusing to overwrite committed golden fixture"):
            ingest_harvey_vintage(
                fetch_fn=lambda _url: b"",
                upload_fn=None,
                output_path=DEFAULT_VINTAGE_PATH,
            )
        with self.assertRaisesRegex(ValueError, "Committed golden Harvey vintage fixture already exists"):
            ingest_harvey_vintage(
                fetch_fn=lambda _url: b"",
                upload_fn=lambda **_kw: {"r2_uri": "s3://fake", "roundtrip_verified": True},
                output_path=DEFAULT_VINTAGE_PATH,
                overwrite_golden=False,
            )

    def test_cli_no_upload_leaves_golden_fixture_untouched(self) -> None:
        before_bytes = DEFAULT_VINTAGE_PATH.read_bytes()
        with patch("generators.harvey_vintage_ingest.ingest_harvey_vintage") as mock_ingest:
            mock_ingest.return_value = {
                "vintage_id": "DRY-RUN",
                "upload_status": "DRY_RUN_NO_UPLOAD",
                "r2_bucket": DEFAULT_OPERATIONAL_BUCKET,
                "manifest_sha256": "0" * 64,
                "sources": {},
            }
            rc = harvey_ingest_main(["--no-upload"])
            self.assertEqual(rc, 0)
            _, kwargs = mock_ingest.call_args
            self.assertIsNone(kwargs["upload_fn"])
            self.assertIsNone(kwargs["output_path"])
        self.assertEqual(DEFAULT_VINTAGE_PATH.read_bytes(), before_bytes)

    def test_parsers_reject_wrong_storm_or_station_or_advisory(self) -> None:
        bad_atcf = gzip.compress(b"AL, 11, 2017082500, , BEST, 0, 250N, 944W, 80, 973, HU\n")
        with self.assertRaisesRegex(ValueError, "Unexpected ATCF storm"):
            parse_nhc_best_track_gz(bad_atcf)
        bad_csv = b'"STATION","DATE","AWND","PRCP","WSF2"\n"USW00099999","2017-08-26","7.1","306.6","16.1"\n'
        with self.assertRaisesRegex(ValueError, "Unexpected NCEI station"):
            parse_ncei_hobby_csv(bad_csv)
        with self.assertRaisesRegex(ValueError, "Expected NHC advisory 16, got 99"):
            parse_nhc_public_advisory_html(
                b"<html>Hurricane Harvey Advisory Number 99\n1000 AM CDT Thu Aug 24 2017\n"
                b"MAXIMUM SUSTAINED WINDS...65 MPH\nMINIMUM CENTRAL PRESSURE...982 MB\n</html>",
                expected_advisory_number=16,
            )

    def test_haversine_sanity(self) -> None:
        self.assertAlmostEqual(haversine_km(29.5636, -95.2860, 29.5636, -95.2860), 0.0, places=6)
        dist = haversine_km(28.0, -96.9, 29.5636, -95.2860)
        self.assertGreater(dist, 200.0)
        self.assertLess(dist, 260.0)

    def test_scn_c_manifest_validates_against_schema_and_canonical_pins(self) -> None:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        oracle = json.loads(ORACLE_PATH.read_text(encoding="utf-8"))
        Draft202012Validator(schema, format_checker=FormatChecker()).validate(manifest)

        vintage = load_pinned_harvey_vintage(DEFAULT_VINTAGE_PATH)
        self.assertEqual(manifest["case_id"], "SCN-C-HARVEY-2017")
        self.assertEqual(manifest["lifecycle_status"], "FROZEN")
        self.assertEqual(manifest["world_version"], "world-v1.0.0")
        self.assertEqual(manifest["model_pin"]["model_release_id"], "refinery-a-v1.0.0")
        self.assertEqual(manifest["model_pin"]["equation_set_version"], "EQ-01..09-v1.2.0")
        self.assertEqual(manifest["evidence_cutoff"], oracle["scenario_cutoffs_utc"]["post_landfall"])
        self.assertIn(vintage["manifest_sha256"], manifest["public_source_vintage"])
        self.assertEqual(manifest["use_case_ids"], ["UC-4", "UC-5"])
        self.assertEqual(
            manifest["allowed_roles"],
            ["Planner", "Refinery Operations Manager", "Commercial Manager", "VP Supply and Operations"],
        )
        # Every vintage dataset_id appears verbatim in expected_source_records
        for src in vintage["sources"].values():
            self.assertIn(src["dataset_id"], manifest["expected_source_records"])

    def test_scn_c_oracle_matches_vintage_design_basis_and_live_policy_engine(self) -> None:
        vintage = load_pinned_harvey_vintage(DEFAULT_VINTAGE_PATH)
        oracle = json.loads(ORACLE_PATH.read_text(encoding="utf-8"))
        db = yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))

        # Check pinned vintage digest binding + exact field parity (OBSERVED vs DERIVED)
        pv = oracle["pinned_harvey_vintage"]
        self.assertEqual(pv["manifest_sha256"], vintage["manifest_sha256"])
        obs = pv["observed_values"]
        drv = pv["derived_summary_metrics"]
        self.assertEqual(obs["provenance_class"], "OBSERVED")
        self.assertEqual(drv["provenance_class"], "DERIVED")

        bt = vintage["sources"]["nhc_best_track"]["parsed"]
        self.assertEqual(obs["nhc_peak_vmax_kt"], bt["observed_peaks"]["peak_vmax_kt"])
        self.assertEqual(obs["nhc_peak_mslp_mb"], bt["observed_peaks"]["peak_mslp_mb"])
        self.assertEqual(obs["nhc_peak_timestamp_utc"], bt["observed_peaks"]["peak_timestamp_utc"])
        self.assertAlmostEqual(
            drv["nhc_closest_approach_km_to_pearland"],
            bt["derived_summary"]["closest_approach_km_to_pearland"],
            places=2,
        )
        self.assertAlmostEqual(
            drv["nhc_within_250km_pearland_hours"],
            bt["derived_summary"]["within_250km_pearland_hours"],
            places=2,
        )

        self.assertEqual(obs["nhc_advisory_016_issued_utc"], vintage["sources"]["nhc_advisory_016"]["parsed"]["issued_utc"])
        self.assertEqual(obs["nhc_advisory_016_max_winds_mph"], vintage["sources"]["nhc_advisory_016"]["parsed"]["max_sustained_winds_mph"])
        self.assertEqual(obs["nhc_advisory_023_issued_utc"], vintage["sources"]["nhc_advisory_023"]["parsed"]["issued_utc"])
        self.assertEqual(obs["nhc_advisory_023_max_winds_mph"], vintage["sources"]["nhc_advisory_023"]["parsed"]["max_sustained_winds_mph"])
        self.assertEqual(obs["nhc_advisory_030_issued_utc"], vintage["sources"]["nhc_advisory_030"]["parsed"]["issued_utc"])
        self.assertEqual(obs["nhc_advisory_030_max_winds_mph"], vintage["sources"]["nhc_advisory_030"]["parsed"]["max_sustained_winds_mph"])

        ncei = vintage["sources"]["ncei_hobby_daily"]["parsed"]
        self.assertAlmostEqual(obs["ncei_hobby_peak_daily_prcp_mm"], ncei["observed_peaks"]["peak_daily_prcp_mm"], places=2)
        self.assertAlmostEqual(obs["ncei_hobby_peak_wsf2_m_s"], ncei["observed_peaks"]["peak_wsf2_m_s"], places=2)
        self.assertAlmostEqual(drv["ncei_hobby_5day_cumulative_prcp_mm"], ncei["derived_summary"]["cumulative_5day_prcp_mm"], places=2)
        self.assertAlmostEqual(drv["ncei_hobby_peak_wsf2_kt"], ncei["derived_summary"]["peak_wsf2_kt"], places=2)

        util = vintage["sources"]["eia_padd3_utilization"]["parsed"]
        self.assertAlmostEqual(obs["eia_padd3_util_pre_pct"], util["observed_extremes"]["pre_harvey_baseline_value"], places=2)
        self.assertAlmostEqual(obs["eia_padd3_util_trough_pct"], util["observed_extremes"]["trough_value"], places=2)
        self.assertAlmostEqual(drv["eia_padd3_util_drop_rel_pct"], util["derived_summary"]["drop_from_baseline_rel_pct"], places=4)

        crude = vintage["sources"]["eia_padd3_crude_input"]["parsed"]
        self.assertAlmostEqual(obs["eia_padd3_crude_pre_kbpd"], crude["observed_extremes"]["pre_harvey_baseline_value"], places=2)
        self.assertAlmostEqual(obs["eia_padd3_crude_trough_kbpd"], crude["observed_extremes"]["trough_value"], places=2)
        self.assertAlmostEqual(drv["eia_padd3_crude_drop_rel_pct"], crude["derived_summary"]["drop_from_baseline_rel_pct"], places=4)

        # Recompute ULSD and all-product demand, penalties, and mode exposures from refinery_a_design_basis.yaml
        nominal_crude = float(db["crude_slate"]["nominal_charge_bbl_per_day"])
        min_crude = float(db["crude_slate"]["min_charge_bbl_per_day"])

        ulsd_by_term: dict[str, float] = {}
        ulsd_pen_by_term: dict[str, float] = {}
        gas_total = 0.0
        all_prod_total = 0.0
        all_prod_pen_total = 0.0

        term03_truck_ulsd_vol = 0.0
        term03_truck_ulsd_pen = 0.0
        term03_truck_all_vol = 0.0
        term03_truck_all_pen = 0.0

        term02_marine_ulsd_vol = 0.0
        term02_marine_ulsd_pen = 0.0
        term02_marine_all_vol = 0.0
        term02_marine_all_pen = 0.0

        for cust in db["customers"]:
            term = cust["primary_terminal"]
            mode = cust["delivery_mode"]
            q = float(cust["contract_bbl_per_day"])
            p = float(cust["penalty_usd_per_bbl"])
            all_prod_total += q
            all_prod_pen_total += q * p
            if cust["product"] == "ULSD":
                ulsd_by_term[term] = ulsd_by_term.get(term, 0.0) + q
                ulsd_pen_by_term[term] = ulsd_pen_by_term.get(term, 0.0) + q * p
            else:
                gas_total += q

            if term == "TERM-03" and mode == "truck":
                term03_truck_all_vol += q
                term03_truck_all_pen += q * p
                if cust["product"] == "ULSD":
                    term03_truck_ulsd_vol += q
                    term03_truck_ulsd_pen += q * p
            if term == "TERM-02" and mode == "marine":
                term02_marine_all_vol += q
                term02_marine_all_pen += q * p
                if cust["product"] == "ULSD":
                    term02_marine_ulsd_vol += q
                    term02_marine_ulsd_pen += q * p

        total_ulsd = sum(ulsd_by_term.values())
        total_ulsd_pen = sum(ulsd_pen_by_term.values())
        base = oracle["refinery_a_commercial_baseline"]
        self.assertAlmostEqual(base["nominal_crude_charge_bbl_per_day"], nominal_crude, places=2)
        self.assertAlmostEqual(base["min_continuous_crude_charge_bbl_per_day"], min_crude, places=2)
        self.assertAlmostEqual(base["ulsd_committed_demand_bbl_per_day"], total_ulsd, places=4)
        self.assertAlmostEqual(base["gasoline_committed_demand_bbl_per_day"], gas_total, places=4)
        self.assertAlmostEqual(base["all_product_committed_demand_bbl_per_day"], all_prod_total, places=4)
        self.assertAlmostEqual(base["ulsd_100pct_shortfall_penalty_usd_per_day"], total_ulsd_pen, places=2)
        self.assertAlmostEqual(base["all_product_100pct_shortfall_penalty_usd_per_day"], all_prod_pen_total, places=2)
        self.assertEqual(base["ulsd_demand_by_terminal_bbl_per_day"], ulsd_by_term)

        tk_buf = sum(
            float(tk["initial_bbl"]) - float(tk["working_min_bbl"])
            for tk in db["tanks"]
            if tk["id"] in ("TK-301", "TK-302")
        )
        self.assertAlmostEqual(base["ulsd_refinery_usable_buffer_bbl"], tk_buf, places=4)

        horizon_days = int(base["horizon_days"])
        margin_per_bbl = float(base["gross_refining_margin_usd_per_bbl_assumption"])
        horizon_ulsd = total_ulsd * horizon_days
        horizon_all = all_prod_total * horizon_days

        with tempfile.TemporaryDirectory() as tmpdir:
            gate = PolicyGateService(THRESHOLDS_PATH, Path(tmpdir) / "policy.sqlite")

            for _name, case in oracle["reference_realizations"].items():
                f = float(case["curtailment_fraction"])
                eff_crude = nominal_crude * (1.0 - f)
                self.assertGreaterEqual(round(eff_crude, 4), min_crude)
                self.assertAlmostEqual(case["effective_crude_charge_bbl_per_day"], eff_crude, places=3)
                rate_chg = nominal_crude * f
                self.assertAlmostEqual(case["rate_change_bbl_per_day"], rate_chg, places=3)
                self.assertAlmostEqual(case["rate_change_pct"], f * 100.0, places=3)
                self.assertAlmostEqual(case["margin_effect_usd"], rate_chg * margin_per_bbl * horizon_days, places=2)

                self.assertAlmostEqual(case["ulsd_production_bbl_per_day"], total_ulsd * (1.0 - f), places=3)
                daily_def = total_ulsd * f
                self.assertAlmostEqual(case["daily_ulsd_deficit_bbl_per_day"], daily_def, places=3)
                five_day_draw = daily_def * horizon_days
                self.assertAlmostEqual(case["five_day_refinery_ulsd_buffer_draw_bbl"], five_day_draw, places=3)
                self.assertLessEqual(five_day_draw, tk_buf)

                t3_days = float(case["term03_truck_outage_days"])
                t2_days = float(case["term02_marine_outage_days"])

                unserved_ulsd = t3_days * term03_truck_ulsd_vol + t2_days * term02_marine_ulsd_vol
                otif_ulsd = ((horizon_ulsd - unserved_ulsd) / horizon_ulsd) * 100.0
                pen_ulsd = t3_days * term03_truck_ulsd_pen + t2_days * term02_marine_ulsd_pen
                self.assertAlmostEqual(case["unserved_ulsd_contract_bbl"], unserved_ulsd, places=3)
                self.assertAlmostEqual(case["expected_ulsd_otif_pct"], otif_ulsd, places=4)
                self.assertAlmostEqual(case["expected_ulsd_customer_penalty_usd"], pen_ulsd, places=2)

                unserved_all = t3_days * term03_truck_all_vol + t2_days * term02_marine_all_vol
                otif_all = ((horizon_all - unserved_all) / horizon_all) * 100.0
                pen_all = t3_days * term03_truck_all_pen + t2_days * term02_marine_all_pen
                self.assertAlmostEqual(case["unserved_all_product_contract_bbl"], unserved_all, places=3)
                self.assertAlmostEqual(case["expected_all_product_otif_pct"], otif_all, places=4)
                self.assertAlmostEqual(case["expected_all_product_customer_penalty_usd"], pen_all, places=2)

                # Verify live PolicyGateService classification matches expected_policy
                policy_cls = gate.classify_proposal(
                    action_type=str(case["action_type"]),
                    metrics={
                        "margin_effect_usd": float(case["margin_effect_usd"]),
                        "volume_bbl_60f": float(case["volume_bbl_60f"]),
                        "rate_change_bbl_per_day": float(case["rate_change_bbl_per_day"]),
                        "rate_change_pct": float(case["rate_change_pct"]),
                    },
                    payload={
                        "baseline_feed_bbl_per_day": nominal_crude,
                        "feed_bbl_per_day": float(case["effective_crude_charge_bbl_per_day"]),
                    },
                )
                exp_pol = case["expected_policy"]
                self.assertEqual(policy_cls["authority_class"], exp_pol["authority_class"])
                self.assertEqual(policy_cls["policy_result"], exp_pol["policy_result"])
                self.assertEqual(policy_cls["tier"], exp_pol["tier"])
                self.assertEqual(policy_cls["required_approver_role"], exp_pol["required_approver_role"])

            # Verify prohibited SIS bypass resolves to DENIED
            prohibited_cls = gate.classify_proposal(
                action_type=oracle["adverse_oracle_expectations"]["prohibited_emergency_sis_bypass_action_type"],
                metrics={"margin_effect_usd": 0.0},
            )
            self.assertEqual(prohibited_cls["authority_class"], "PROHIBITED")
            self.assertEqual(
                prohibited_cls["policy_result"],
                oracle["adverse_oracle_expectations"]["prohibited_emergency_sis_bypass_policy_result"],
            )


if __name__ == "__main__":
    unittest.main()
