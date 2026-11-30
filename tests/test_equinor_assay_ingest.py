#!/usr/bin/env python3
"""Offline contract, parser, and vintage-integrity tests for Equinor OBSERVED crude assays (ADR-0076 D-10)."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import warnings

import openpyxl

from generators import equinor_assay_ingest as eq_ingest
from generators.wm3_plantwide_aging import (
    EQUINOR_BAKKEN_OBSERVED,
    EQUINOR_MARS_OBSERVED,
    EQUINOR_SGC_OBSERVED,
    load_equinor_observed_assays,
)


def _build_synthetic_equinor_xlsx(
    *,
    tan_val: object = 0.25,
    bad_yield_sum: bool = False,
    omit_summary_sheet: bool = False,
) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "OtherSheet" if omit_summary_sheet else "Summary"

    meta = [
        (15, "Name:", "TEST CRUDE 2026 01"),
        (16, "Reference:", "TESTCRUDE202601"),
        (17, "Traded Crude:", "Test Crude Blend"),
        (18, "Origin:", "United States of America"),
        (19, "Sample Date:", "01 January 2026"),
        (20, "Assay Date:", "10 January 2026"),
        (21, "Issue Date:", "15 January 2026"),
    ]
    for r, k, v in meta:
        ws.cell(r, 2, k)
        ws.cell(r, 3, v)

    mols = [
        (15, "methane + ethane", 0.03),
        (16, "propane", 0.45),
        (17, "isobutane", 0.30),
        (18, "n-butane", 1.22),
    ]
    for r, k, v in mols:
        ws.cell(r, 8, k)
        ws.cell(r, 12, v)

    wc = [
        (15, "Density @ 15°C (g/cc)", 0.868),
        (16, "API Gravity", 31.5),
        (17, "Total Sulphur (% wt)", 1.85),
        (18, "Pour Point (°C)", -25.0),
        (19, "Viscosity @ 20°C (cSt)", 22.0),
        (20, "Viscosity @ 40°C (cSt)", 11.5),
        (21, "Nickel (ppm)", 15.0),
        (22, "Vanadium (ppm)", 45.0),
        (23, "Total Nitrogen (ppm)", 1500.0),
        (24, "Total Acid Number (mgKOH/g)", tan_val),
        (25, "Mercaptan Sulphur (ppm)", 18.0),
        (26, "Hydrogen Sulphide (ppm)", 0.0),
        (27, "Reid Vapour Pressure (psi)", 7.2),
    ]
    for r, k, v in wc:
        ws.cell(r, 13, k)
        ws.cell(r, 17, v)

    ws.cell(35, 2, "Start (°C)")
    ws.cell(36, 2, "End (°C)")
    ws.cell(39, 2, "Yield (% wt)")
    ws.cell(42, 2, "Density @ 15°C (g/cc)")
    ws.cell(43, 2, "API Gravity")
    ws.cell(44, 2, "UOPK")
    ws.cell(47, 2, "Total Sulphur (% wt)")
    ws.cell(49, 2, "Total Nitrogen (ppm)")
    ws.cell(76, 2, "Hydrogen (% wt)")
    ws.cell(81, 2, "Micro Carbon Residue (% wt)")
    ws.cell(82, 2, "Rams. Carbon Residue (% wt)")
    ws.cell(81, 3, 5.0)
    ws.cell(82, 3, 4.4)

    yields = [2.0, 3.0, 5.0, 8.0, 7.0, 8.0, 8.0, 7.0, 3.0, 11.0, 8.0, 7.0, 23.0]
    if bad_yield_sum:
        yields[-1] += 5.0

    # Atmospheric resid col 13 = sum of vacuum cuts (cols 14..17)
    ws.cell(35, 13, 370)
    ws.cell(36, 13, "FBP")
    ws.cell(39, 13, sum(yields[9:]))

    for idx, (col, _lbl, start_c, end_c) in enumerate(eq_ingest.EXPECTED_TBP_CUTS):
        ws.cell(35, col, start_c)
        ws.cell(36, col, end_c)
        ws.cell(39, col, yields[idx])
        ws.cell(42, col, 0.72 + 0.025 * idx)
        ws.cell(43, col, 65.0 - 4.0 * idx)
        ws.cell(44, col, 11.8)
        ws.cell(47, col, 0.05 * idx)
        ws.cell(49, col, 100.0 * idx)
        if col not in (4, 17):
            ws.cell(76, col, 16.0 - 0.35 * idx)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


class TestEquinorAssayIngest(unittest.TestCase):
    def test_parse_valid_workbook_and_fail_closed_mutants(self) -> None:
        default_xlsx = _build_synthetic_equinor_xlsx()
        good = eq_ingest.parse_equinor_assay_xlsx(
            default_xlsx,
            assay_id="EQUINOR-OBSERVED-TESTCRUDE202601",
            expected_reference="TESTCRUDE202601",
        )
        self.assertEqual(good["provenance_class"], "OBSERVED")
        wm = good["derived_wm3_assay"]
        self.assertAlmostEqual(
            wm["c_wt_frac"] + wm["h_wt_frac"] + wm["s_wt_frac"] + wm["n_wt_frac"] + wm["o_wt_frac"],
            1.0,
            places=12,
        )
        self.assertAlmostEqual(sum(wm["cut_yields_wt_frac"]), 1.0, places=12)
        self.assertEqual(len(good["observed_tbp_cuts"]), 13)

        # Missing TAN ("-") vs other unreported tokens ("N/A", None) record accurate provenance
        no_tan = eq_ingest.parse_equinor_assay_xlsx(
            _build_synthetic_equinor_xlsx(tan_val="-"),
            assay_id="EQUINOR-OBSERVED-TESTCRUDE202601",
            expected_reference="TESTCRUDE202601",
        )
        self.assertIsNone(no_tan["observed_properties"]["total_acid_number_mg_koh_g"])
        self.assertAlmostEqual(no_tan["derived_wm3_assay"]["o_wt_frac"], 0.0015, places=8)
        self.assertIn("reported as '-'", no_tan["field_provenance"]["o_wt_frac"])
        self.assertFalse(no_tan["derived_wm3_assay"]["vr_550_fbp_h_clamped"])

        na_tan = eq_ingest.parse_equinor_assay_xlsx(
            _build_synthetic_equinor_xlsx(tan_val="N/A"),
            assay_id="EQUINOR-OBSERVED-TESTCRUDE202601",
            expected_reference="TESTCRUDE202601",
        )
        self.assertIn("unreported ('N/A')", na_tan["field_provenance"]["o_wt_frac"])
        self.assertNotIn("reported as '-'", na_tan["field_provenance"]["o_wt_frac"])

        empty_tan = eq_ingest.parse_equinor_assay_xlsx(
            _build_synthetic_equinor_xlsx(tan_val=None),
            assay_id="EQUINOR-OBSERVED-TESTCRUDE202601",
            expected_reference="TESTCRUDE202601",
        )
        self.assertIn("missing/empty", empty_tan["field_provenance"]["o_wt_frac"])

        # Extreme VR density triggering the [8.0, 12.5] clamp emits RuntimeWarning and sets vr_550_fbp_h_clamped=True
        wb_clamp = openpyxl.load_workbook(io.BytesIO(default_xlsx))
        ws_clamp = wb_clamp["Summary"]
        ws_clamp.cell(76, 14, 15.0)
        ws_clamp.cell(76, 15, 13.0)
        ws_clamp.cell(76, 16, 11.0)
        ws_clamp.cell(42, 17, 1.19)
        buf_clamp = io.BytesIO()
        wb_clamp.save(buf_clamp)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            clamped = eq_ingest.parse_equinor_assay_xlsx(
                buf_clamp.getvalue(),
                assay_id="EQUINOR-OBSERVED-TESTCRUDE202601",
                expected_reference="TESTCRUDE202601",
            )
        self.assertTrue(clamped["derived_wm3_assay"]["vr_550_fbp_h_clamped"])
        self.assertEqual(clamped["derived_wm3_assay"]["vr_550_fbp_estimated_h_wt_pct"], 8.0)
        self.assertTrue(any(issubclass(w.category, RuntimeWarning) for w in caught))

        # Fail-closed checks: wrong reference, missing Summary sheet, bad yield sum, empty bytes
        with self.assertRaises(ValueError):
            eq_ingest.parse_equinor_assay_xlsx(
                default_xlsx,
                assay_id="X",
                expected_reference="WRONGREF",
            )
        with self.assertRaises(ValueError):
            eq_ingest.parse_equinor_assay_xlsx(
                _build_synthetic_equinor_xlsx(omit_summary_sheet=True),
                assay_id="X",
            )
        with self.assertRaises(ValueError):
            eq_ingest.parse_equinor_assay_xlsx(
                _build_synthetic_equinor_xlsx(bad_yield_sum=True),
                assay_id="X",
            )
        with self.assertRaises(ValueError):
            eq_ingest.parse_equinor_assay_xlsx(b"", assay_id="X")

    def test_ingest_offline_upload_dry_run_and_hidden_bucket_refusal(self) -> None:
        raw_xlsx = _build_synthetic_equinor_xlsx()
        raw_sha = hashlib.sha256(raw_xlsx).hexdigest()
        cat = (
            {
                "assay_key": "test_crude",
                "assay_id": "EQUINOR-OBSERVED-TESTCRUDE202601",
                "expected_reference": "TESTCRUDE202601",
                "expected_sha256": raw_sha,
                "original_filename": "TEST CRUDE 2026 01.xlsx",
                "r2_filename": "TEST_CRUDE_2026_01.xlsx",
                "source_url": "https://example.invalid/test.xlsx",
            },
        )
        uploaded: dict[str, bytes] = {}

        def fake_upload(bucket: str, key: str, data: bytes, _ctype: str) -> tuple[str | None, bool]:
            uploaded[f"{bucket}/{key}"] = data
            return hashlib.md5(data).hexdigest(), True

        with tempfile.TemporaryDirectory(prefix="ppc-eq-ingest-") as td:
            out = Path(td) / "vintage.json"
            # Non-allowlisted bucket (including hidden bucket) MUST fail closed (ADR-0057)
            for bad_bucket in ("pearland-petroleum-hidden", "arbitrary-other-bucket"):
                with self.assertRaises(ValueError):
                    eq_ingest.ingest_equinor_assays(
                        catalog=cat,
                        http_get=lambda _u: raw_xlsx,
                        upload_fn=fake_upload,
                        target_bucket=bad_bucket,
                        output_path=out,
                    )
            self.assertFalse(out.exists())

            # Missing expected_sha256 MUST fail closed BEFORE any HTTP fetch or R2 upload
            unpinned_cat = ({k: v for k, v in cat[0].items() if k != "expected_sha256"},)
            with self.assertRaises(ValueError):
                eq_ingest.ingest_equinor_assays(
                    catalog=unpinned_cat,
                    http_get=lambda _u: raw_xlsx,
                    upload_fn=fake_upload,
                    output_path=out,
                )
            self.assertEqual(len(uploaded), 0)

            # Pinned SHA-256 mismatch MUST fail closed BEFORE any R2 upload occurs
            bad_cat = (
                dict(cat[0], expected_sha256="0" * 64),
            )
            with self.assertRaises(ValueError):
                eq_ingest.ingest_equinor_assays(
                    catalog=bad_cat,
                    http_get=lambda _u: raw_xlsx,
                    upload_fn=fake_upload,
                    output_path=out,
                )
            self.assertEqual(len(uploaded), 0)

            # Parse error on second file MUST abort BEFORE uploading the first file (two-phase staging)
            bad_xlsx = _build_synthetic_equinor_xlsx(bad_yield_sum=True)
            two_cat = (
                cat[0],
                dict(
                    cat[0],
                    assay_key="bad_second",
                    r2_filename="BAD.xlsx",
                    source_url="https://example.invalid/bad.xlsx",
                    expected_sha256=hashlib.sha256(bad_xlsx).hexdigest(),
                ),
            )
            with self.assertRaises(ValueError):
                eq_ingest.ingest_equinor_assays(
                    catalog=two_cat,
                    http_get=lambda u: bad_xlsx if "bad.xlsx" in u else raw_xlsx,
                    upload_fn=fake_upload,
                    output_path=out,
                )
            self.assertEqual(len(uploaded), 0)

            # Failed round-trip SHA-256 verification MUST fail closed
            with self.assertRaises(RuntimeError):
                eq_ingest.ingest_equinor_assays(
                    catalog=cat,
                    http_get=lambda _u: raw_xlsx,
                    upload_fn=lambda _b, _k, _d, _c: ("etag", False),
                    output_path=out,
                )

            # Successful offline upload
            m = eq_ingest.ingest_equinor_assays(
                vintage="2026-11-29",
                catalog=cat,
                http_get=lambda _u: raw_xlsx,
                upload_fn=fake_upload,
                output_path=out,
            )
            self.assertEqual(m["upload_status"], "UPLOADED_TO_R2")
            self.assertTrue(out.exists())
            self.assertIn("pearland-petroleum-corp/raw/external/equinor/vintage=2026-11-29/TEST_CRUDE_2026_01.xlsx", uploaded)
            self.assertIn("pearland-petroleum-corp/manifests/ingestion/equinor_crude_assays_vintage_2026-11-29.json", uploaded)

            # Dry run (default output_path=None) must NOT touch DEFAULT_VINTAGE_PATH
            golden_before = eq_ingest.DEFAULT_VINTAGE_PATH.read_bytes()
            dry = eq_ingest.ingest_equinor_assays(
                vintage="2026-11-29",
                catalog=cat,
                http_get=lambda _u: raw_xlsx,
                upload_fn=None,
            )
            self.assertEqual(dry["upload_status"], "LOCAL_DRY_RUN_NOT_UPLOADED")
            self.assertIsNone(dry["r2_bucket"])
            self.assertFalse(dry["objects"][0]["uploaded"])
            self.assertEqual(eq_ingest.DEFAULT_VINTAGE_PATH.read_bytes(), golden_before)

            # Dry run explicitly targeting DEFAULT_VINTAGE_PATH MUST fail closed
            with self.assertRaises(ValueError):
                eq_ingest.ingest_equinor_assays(
                    vintage="2026-11-29",
                    catalog=cat,
                    http_get=lambda _u: raw_xlsx,
                    upload_fn=None,
                    output_path=eq_ingest.DEFAULT_VINTAGE_PATH,
                )

            # CLI main(["--no-upload"]) leaves DEFAULT_VINTAGE_PATH untouched
            orig_defaults = eq_ingest.ingest_equinor_assays.__kwdefaults__
            assert orig_defaults is not None
            saved_kw = dict(orig_defaults)
            try:
                orig_defaults["catalog"] = cat
                orig_defaults["http_get"] = lambda _u: raw_xlsx
                rc = eq_ingest.main(["--no-upload"])
                self.assertEqual(rc, 0)
                self.assertEqual(eq_ingest.DEFAULT_VINTAGE_PATH.read_bytes(), golden_before)
                with self.assertRaises(ValueError):
                    eq_ingest.main(["--no-upload", "--output", str(eq_ingest.DEFAULT_VINTAGE_PATH)])
            finally:
                orig_defaults.update(saved_kw)

    def test_committed_equinor_vintage_manifest_integrity_and_wm3_binding(self) -> None:
        raw_text = eq_ingest.DEFAULT_VINTAGE_PATH.read_text(encoding="utf-8")
        for forbidden in ("SECRET_ACCESS_KEY", "API_TOKEN", "CLOUDFLARE_API_TOKEN", "pearland-petroleum-hidden"):
            self.assertNotIn(forbidden, raw_text)

        data = json.loads(raw_text)
        self.assertEqual(
            data["manifest_sha256"],
            eq_ingest.canonical_json_sha256(data, exclude_key="manifest_sha256"),
        )

        self.assertEqual(data["provenance_class"], "OBSERVED")
        self.assertEqual(data["upload_status"], "UPLOADED_TO_R2")
        self.assertEqual(data["r2_bucket"], "pearland-petroleum-corp")
        self.assertEqual(set(data["assays"].keys()), {"bakken", "mars", "southern_green_canyon"})
        committed_sha_by_key = {obj["assay_key"]: obj["sha256"] for obj in data["objects"]}
        self.assertEqual(len(eq_ingest.EQUINOR_ASSAY_CATALOG), 3)
        for item in eq_ingest.EQUINOR_ASSAY_CATALOG:
            pin = item.get("expected_sha256", "")
            self.assertEqual(len(pin), 64)
            self.assertEqual(pin, committed_sha_by_key[item["assay_key"]])
        for obj in data["objects"]:
            self.assertTrue(obj["uploaded"])
            self.assertTrue(obj["roundtrip_sha256_verified"])
            self.assertTrue(obj["r2_etag"])
            self.assertEqual(len(obj["sha256"]), 64)

        # Verify WM-3 loader binds identically to committed vintage and catches tampered digest
        loaded = load_equinor_observed_assays()
        self.assertEqual(loaded["bakken"], EQUINOR_BAKKEN_OBSERVED)
        self.assertEqual(loaded["mars"], EQUINOR_MARS_OBSERVED)
        self.assertEqual(loaded["southern_green_canyon"], EQUINOR_SGC_OBSERVED)
        self.assertEqual(EQUINOR_BAKKEN_OBSERVED.source_reference, "BAKKEN202207")
        self.assertEqual(EQUINOR_MARS_OBSERVED.source_reference, "MARS202503")
        self.assertEqual(EQUINOR_SGC_OBSERVED.source_reference, "SOUTHERNGREENCANYON202508")
        # Physical ordering: Bakken (light sweet) > Mars > SGC (heavy sour) in API; reverse in sulfur & V
        self.assertGreater(EQUINOR_BAKKEN_OBSERVED.api_gravity, EQUINOR_MARS_OBSERVED.api_gravity)
        self.assertGreater(EQUINOR_MARS_OBSERVED.api_gravity, EQUINOR_SGC_OBSERVED.api_gravity)
        self.assertLess(EQUINOR_BAKKEN_OBSERVED.s_wt_frac, EQUINOR_MARS_OBSERVED.s_wt_frac)
        self.assertLess(EQUINOR_MARS_OBSERVED.s_wt_frac, EQUINOR_SGC_OBSERVED.s_wt_frac)
        self.assertLess(EQUINOR_BAKKEN_OBSERVED.v_ppmw, EQUINOR_MARS_OBSERVED.v_ppmw)
        self.assertLess(EQUINOR_MARS_OBSERVED.v_ppmw, EQUINOR_SGC_OBSERVED.v_ppmw)

        with tempfile.TemporaryDirectory(prefix="ppc-eq-tamper-") as td:
            bad_path = Path(td) / "tampered.json"
            tampered = json.loads(raw_text)
            tampered["assays"]["mars"]["derived_wm3_assay"]["api_gravity"] += 1.0
            bad_path.write_text(json.dumps(tampered), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_equinor_observed_assays(bad_path)


if __name__ == "__main__":
    unittest.main()
