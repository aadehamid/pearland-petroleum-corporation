"""Offline verification tests for PR-7.1 Hurricane Harvey OBSERVED vintage & SCN-C oracle (ADR-0077 D-14)."""
from __future__ import annotations

import gzip
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator, FormatChecker
import yaml

from generators.harvey_vintage_ingest import (
    DEFAULT_OPERATIONAL_BUCKET,
    DEFAULT_VINTAGE_PATH,
    HARVEY_SOURCE_CATALOG,
    haversine_km,
    ingest_harvey_vintage,
    load_pinned_harvey_vintage,
    main as harvey_ingest_main,
    parse_ncei_hobby_csv,
    parse_nhc_best_track_gz,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = REPO_ROOT / "schemas" / "scenario_case.schema.json"
MANIFEST_PATH = REPO_ROOT / "fixtures" / "golden" / "scn_c_harvey_manifest.json"
ORACLE_PATH = REPO_ROOT / "fixtures" / "golden" / "scn_c_harvey_oracle.json"
DESIGN_BASIS_PATH = REPO_ROOT / "fixtures" / "golden" / "refinery_a_design_basis.yaml"


class TestHarveyVintageAndScnCOracle(unittest.TestCase):
    def test_committed_harvey_vintage_sha256_and_observed_values(self) -> None:
        vintage = load_pinned_harvey_vintage(DEFAULT_VINTAGE_PATH)
        self.assertEqual(vintage["upload_status"], "UPLOADED_TO_R2")
        self.assertEqual(vintage["r2_bucket"], DEFAULT_OPERATIONAL_BUCKET)
        self.assertEqual(vintage["provenance_class"], "OBSERVED")

        # Every catalog entry pin matches the committed vintage digest
        catalog_by_key = {entry["source_key"]: entry for entry in HARVEY_SOURCE_CATALOG}
        self.assertEqual(set(vintage["sources"].keys()), set(catalog_by_key.keys()))
        for key, entry in catalog_by_key.items():
            src = vintage["sources"][key]
            self.assertTrue(entry["expected_sha256"])
            self.assertEqual(src["sha256"], entry["expected_sha256"])
            self.assertTrue(src["roundtrip_verified"])
            self.assertEqual(src["provenance_class"], "OBSERVED")
            self.assertTrue(src["r2_uri"].startswith(f"s3://{DEFAULT_OPERATIONAL_BUCKET}/raw/external/"))

        # Check exact primary OBSERVED/DERIVED Harvey physical and market numbers
        nhc = vintage["sources"]["nhc_best_track"]["parsed"]["derived_summary"]
        self.assertEqual(nhc["peak_vmax_kt"], 115)
        self.assertEqual(nhc["peak_mslp_mb"], 937)
        self.assertEqual(nhc["peak_timestamp_utc"], "2017-08-26T03:00:00Z")
        self.assertAlmostEqual(nhc["southeast_texas_stall_hours"], 96.0, places=2)
        self.assertAlmostEqual(nhc["closest_approach_km_to_pearland"], 142.5, places=1)

        ncei = vintage["sources"]["ncei_hobby_daily"]["parsed"]["derived_summary"]
        self.assertAlmostEqual(ncei["cumulative_5day_prcp_mm"], 940.0, places=2)
        self.assertAlmostEqual(ncei["peak_daily_prcp_mm"], 306.6, places=2)
        self.assertAlmostEqual(ncei["peak_wsf2_kt"], 31.3, places=1)

        util = vintage["sources"]["eia_padd3_utilization"]["parsed"]["derived_summary"]
        self.assertAlmostEqual(util["pre_harvey_baseline_value"], 96.0, places=2)
        self.assertAlmostEqual(util["trough_value"], 60.7, places=2)
        self.assertAlmostEqual(util["drop_from_baseline_abs"], -35.3, places=2)

        crude = vintage["sources"]["eia_padd3_crude_input"]["parsed"]["derived_summary"]
        self.assertAlmostEqual(crude["pre_harvey_baseline_value"], 9293.0, places=1)
        self.assertAlmostEqual(crude["trough_value"], 5721.0, places=1)
        self.assertAlmostEqual(crude["drop_from_baseline_abs"], -3572.0, places=1)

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

        with self.assertRaisesRegex(ValueError, "SHA-256 pin mismatch"):
            ingest_harvey_vintage(
                fetch_fn=lambda _url: b"tampered-bytes",
                upload_fn=fake_upload,
            )
        self.assertEqual(uploads, [])

    def test_dry_run_cannot_overwrite_golden_fixture(self) -> None:
        with self.assertRaisesRegex(ValueError, "Refusing to overwrite committed golden fixture"):
            ingest_harvey_vintage(
                fetch_fn=lambda _url: b"",
                upload_fn=None,
                output_path=DEFAULT_VINTAGE_PATH,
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

    def test_parsers_reject_wrong_storm_or_station(self) -> None:
        bad_atcf = gzip.compress(b"AL, 11, 2017082500, , BEST, 0, 250N, 944W, 80, 973, HU\n")
        with self.assertRaisesRegex(ValueError, "Unexpected ATCF storm"):
            parse_nhc_best_track_gz(bad_atcf)
        bad_csv = b'"STATION","DATE","AWND","PRCP","WSF2"\n"USW00099999","2017-08-26","7.1","306.6","16.1"\n'
        with self.assertRaisesRegex(ValueError, "Unexpected NCEI station"):
            parse_ncei_hobby_csv(bad_csv)

    def test_haversine_sanity(self) -> None:
        self.assertAlmostEqual(haversine_km(29.5636, -95.2860, 29.5636, -95.2860), 0.0, places=6)
        dist = haversine_km(28.0, -96.9, 29.5636, -95.2860)
        self.assertGreater(dist, 200.0)
        self.assertLess(dist, 260.0)

    def test_scn_c_manifest_validates_against_scenario_case_schema(self) -> None:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        Draft202012Validator(schema, format_checker=FormatChecker()).validate(manifest)

        vintage = load_pinned_harvey_vintage(DEFAULT_VINTAGE_PATH)
        self.assertEqual(manifest["case_id"], "SCN-C-HARVEY-2017")
        self.assertEqual(manifest["lifecycle_status"], "FROZEN")
        self.assertIn(vintage["manifest_sha256"], manifest["public_source_vintage"])
        self.assertEqual(manifest["use_case_ids"], ["UC-4", "UC-5"])

    def test_scn_c_oracle_independent_arithmetic_matches_design_basis_and_vintage(self) -> None:
        vintage = load_pinned_harvey_vintage(DEFAULT_VINTAGE_PATH)
        oracle = json.loads(ORACLE_PATH.read_text(encoding="utf-8"))
        db = yaml.safe_load(DESIGN_BASIS_PATH.read_text(encoding="utf-8"))

        # Check pinned vintage digest binding
        self.assertEqual(oracle["pinned_harvey_vintage"]["manifest_sha256"], vintage["manifest_sha256"])

        # Recompute ULSD demand & penalties independently from refinery_a_design_basis.yaml
        ulsd_by_term: dict[str, float] = {}
        penalty_by_term: dict[str, float] = {}
        gas_total = 0.0
        for cust in db["customers"]:
            term = cust["primary_terminal"]
            q = float(cust["contract_bbl_per_day"])
            p = float(cust["penalty_usd_per_bbl"])
            if cust["product"] == "ULSD":
                ulsd_by_term[term] = ulsd_by_term.get(term, 0.0) + q
                penalty_by_term[term] = penalty_by_term.get(term, 0.0) + q * p
            else:
                gas_total += q

        total_ulsd = sum(ulsd_by_term.values())
        total_pen = sum(penalty_by_term.values())
        base = oracle["refinery_a_commercial_baseline"]
        self.assertAlmostEqual(base["ulsd_committed_demand_bbl_per_day"], total_ulsd, places=4)
        self.assertAlmostEqual(base["gasoline_committed_demand_bbl_per_day"], gas_total, places=4)
        self.assertAlmostEqual(base["ulsd_100pct_shortfall_penalty_usd_per_day"], total_pen, places=2)
        self.assertEqual(base["ulsd_demand_by_terminal_bbl_per_day"], ulsd_by_term)

        # Recompute usable TK-301 + TK-302 refinery ULSD buffer independently
        tk_buf = sum(
            float(tk["initial_bbl"]) - float(tk["working_min_bbl"])
            for tk in db["tanks"]
            if tk["id"] in ("TK-301", "TK-302")
        )
        self.assertAlmostEqual(base["ulsd_refinery_usable_buffer_bbl"], tk_buf, places=4)

        # Independently check every reference curtailment realization
        cust03_daily_vol = 7500.0
        cust03_daily_pen = 7500.0 * 11.00
        horizon_days = int(base["horizon_days"])
        horizon_vol = total_ulsd * horizon_days
        for _name, case in oracle["reference_realizations"].items():
            f = float(case["curtailment_fraction"])
            self.assertAlmostEqual(case["effective_crude_charge_bbl_per_day"], 180000.0 * (1.0 - f), places=4)
            self.assertAlmostEqual(case["ulsd_production_bbl_per_day"], total_ulsd * (1.0 - f), places=4)
            daily_def = total_ulsd * f
            self.assertAlmostEqual(case["daily_ulsd_deficit_bbl_per_day"], daily_def, places=4)
            five_day_draw = daily_def * horizon_days
            self.assertAlmostEqual(case["five_day_refinery_buffer_draw_bbl"], five_day_draw, places=4)
            self.assertLessEqual(five_day_draw, tk_buf)

            t3_days = float(case["term03_truck_outage_days"])
            t2_days = float(case["term02_marine_outage_days"])
            unserved = t3_days * ulsd_by_term["TERM-03"] + t2_days * cust03_daily_vol
            expected_otif = ((horizon_vol - unserved) / horizon_vol) * 100.0
            expected_pen = t3_days * penalty_by_term["TERM-03"] + t2_days * cust03_daily_pen
            self.assertAlmostEqual(case["unserved_ulsd_contract_bbl"], unserved, places=4)
            self.assertAlmostEqual(case["expected_otif_pct"], expected_otif, places=4)
            self.assertAlmostEqual(case["expected_customer_penalty_usd"], expected_pen, places=2)


if __name__ == "__main__":
    unittest.main()
