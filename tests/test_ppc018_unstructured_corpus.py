#!/usr/bin/env python3
"""Hermetic CI verification tests for PPC-018 12-Month Native Unstructured Evidence Corpus.

Runs completely offline with zero Kimi CLI or R2 credentials required:
1. Verifies live PPC world-model alignment snapshot (real seasonal BOB/ULSD RELEASE compliance
   with zero cap overrides)
2. Verifies 384-doc / 26-decision / 13-family / 12-format / 8-locator / 44-batch catalog
   invariants, monotonic INFO-001 timestamps, canonical Scenario B times (09:45Z / 12:30Z),
   accurate Scenario C OBSERVED vs SYNTHETIC/DERIVED provenance tagging, and zero hidden truth in Git
3. Verifies byte-for-byte deterministic re-render SHA-256 identity across all 12 native formats
   (offline self-contained Plotly HTML, unit-aware XLSX summary rules, non-trivial variance formulas)
4. Renders, round-trip parses, and validates a representative slice covering all 12 formats,
   all 8 ECE locator kinds, corpus-backed INFO-001 §3 replay, and 6 positive controls
5. Tests fail-closed negative mutations: within-batch future facts (Monthly, ScnB, ScnC),
   post-cutoff dossier citations, ungrounded invented-number narrative, missing world anchor,
   tampered cache entry, prompt spec guard exclusion, deep nested JSON leaks (depth 6 & >16),
   corrupted binaries, and unsafe `--scratch-dir` paths
6. Audits the committed digest-verified `fixtures/golden/ppc018_unstructured_corpus_evidence.json`
   (including live Kimi authoring counts, reconciled R2 prefix count == 384, HTTP 403 proof,
   catalog digest, renderer versions, and fail-closed tamper detection).
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import openpyxl

from evaluations.ppc018_corpus_validator import (
    EVIDENCE_PATH,
    _safe_temp_scratch_dir,
    build_and_validate_ppc018_corpus,
    check_artifact_world_alignment,
    scan_observable_for_leaks,
    verify_hidden_ledger_artifact_references,
    verify_observable_dossiers_cutoff_compliance,
)
from generators import ppc018_kimi_author as kimi_author
from generators.ppc018_corpus_catalog import (
    ECE_LOCATOR_KINDS,
    FORMAT_MEDIA_TYPES,
    PPC018_ARTIFACT_FAMILIES,
    build_corpus_catalog,
)
from generators.ppc018_kimi_author import (
    KIMI_MODEL,
    _cache_file_path,
    _doc_facts_sha256,
    _doc_prompt_spec,
    _load_verified_keyed_cache,
    build_deterministic_ci_narrative,
)
from generators.ppc018_native_renderers import (
    parse_and_extract_native_artifact,
    render_native_artifact,
)
from generators.ppc018_world_alignment import (
    build_world_alignment_snapshot,
    canonical_json_sha256,
)
from lakehouse.delta.reader_as_of import parse_utc_timestamp


class TestPPC018UnstructuredCorpus(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.snapshot = build_world_alignment_snapshot()
        cls.built_catalog = build_corpus_catalog(cls.snapshot)
        cls.obs_catalog = cls.built_catalog["observable_catalog"]

    def test_world_alignment_snapshot_and_compliant_seasonal_blends(self) -> None:
        snap = self.snapshot
        self.assertEqual(len(snap["months"]), 12)
        self.assertEqual(snap["months"][0]["ym"], "2025-07")
        self.assertEqual(snap["months"][-1]["ym"], "2026-06")
        for m in snap["months"]:
            self.assertEqual(m["blending"]["bob_release_status"], "RELEASE")
            self.assertEqual(m["blending"]["ulsd_release_status"], "RELEASE")
            self.assertLessEqual(m["blending"]["bob_rvp_chevron_psi"], m["blending"]["bob_rvp_cap_psi"])
            self.assertGreater(m["blending"]["bob_rvp_chevron_psi"], m["blending"]["bob_rvp_linear_psi"])
        self.assertEqual(snap["nominal_crude_charge_bpd"], 180000.0)
        self.assertEqual(snap["scenario_a"]["derated_hcu_cap_bpd"], 30000.0)
        self.assertAlmostEqual(snap["scenario_b"]["volume_bbl"], 500.0, places=4)
        self.assertAlmostEqual(snap["scenario_b"]["mass_kg"], 69170.84, places=1)
        self.assertAlmostEqual(snap["scenario_c"]["observed_vintage"]["eia_padd3_util_trough_pct"], 60.7, places=2)
        self.assertAlmostEqual(snap["scenario_c"]["pymc_median_curtailment_frac"], 0.371404, places=5)
        self.assertGreater(snap["unit_5a_turnaround"]["daily_outage_margin_delta_usd"], 1_900_000.0)
        wabts = [m["aging"]["unit_5a_wabt_c"] for m in snap["months"]]
        self.assertEqual(wabts, sorted(wabts))
        self.assertLess(wabts[-1], 385.0)

    def test_catalog_invariants_zero_hidden_truth_and_canonical_timestamps(self) -> None:
        self.assertNotIn("hidden_ledger", self.built_catalog)
        cat = self.obs_catalog
        docs = cat["documents"]
        docs_by_id = {d["artifact_id"]: d for d in docs}
        self.assertEqual(len(docs), 384)
        self.assertEqual(cat["decision_count"], 26)
        self.assertEqual(cat["batch_count"], 44)
        self.assertEqual({d["artifact_family"] for d in docs}, set(PPC018_ARTIFACT_FAMILIES))
        self.assertEqual({d["file_format"] for d in docs}, set(FORMAT_MEDIA_TYPES))
        self.assertEqual({d["locator_kind"] for d in docs}, set(ECE_LOCATOR_KINDS))
        self.assertEqual(len({d["artifact_id"] for d in docs}), 384)
        self.assertEqual(len({d["relative_path"] for d in docs}), 384)

        # Canonical Scenario B published timestamps match PPC-SCENARIO-001 / scenario_b_slice.py
        self.assertEqual(docs_by_id["ART-SCNB-06-KPIRPT"]["timestamps"]["published_at"], "2026-06-15T09:45:00Z")
        self.assertEqual(docs_by_id["ART-SCNB-12-LIMS2CSV"]["timestamps"]["published_at"], "2026-06-15T12:30:00Z")
        self.assertEqual(docs_by_id["ART-SCNB-04-LIMSCSV"]["knowledge_state"]["structured_facts"]["lab_assay_status"], "ASSAY_S2_P1_QUALITY_HOLD")
        self.assertEqual(docs_by_id["ART-SCNB-12-LIMS2CSV"]["knowledge_state"]["structured_facts"]["lab_assay_status"], "ASSAY_S2_P2_RELEASED")

        for d in docs:
            ts = d["timestamps"]
            t_auth = parse_utc_timestamp(ts["authored_at"])
            t_rec = parse_utc_timestamp(ts["recorded_at"])
            t_pub = parse_utc_timestamp(ts["published_at"])
            t_deliv = parse_utc_timestamp(ts["delivered_at"])
            t_ing = parse_utc_timestamp(ts["ingested_at"])
            self.assertLessEqual(t_auth, t_rec, d["artifact_id"])
            self.assertLessEqual(t_rec, t_pub, d["artifact_id"])
            self.assertLessEqual(t_pub, t_deliv, d["artifact_id"])
            self.assertLessEqual(t_deliv, t_ing, d["artifact_id"])
            if d["batch_key"] == "SCNC_PRE24":
                self.assertNotIn("OBSERVED", d["value_provenance_classes"])
            elif d["scenario_id"] == "SCN-C-HARVEY-2017":
                self.assertIn("OBSERVED", d["value_provenance_classes"])

    def test_byte_identical_determinism_and_unit_aware_xlsx_formulas(self) -> None:
        docs = self.obs_catalog["documents"]
        docs_by_id = {d["artifact_id"]: d for d in docs}
        seen: dict[str, dict] = {}
        for d in docs:
            if d["file_format"] not in seen:
                seen[d["file_format"]] = d
        self.assertEqual(set(seen.keys()), set(FORMAT_MEDIA_TYPES))
        digest = self.snapshot["alignment_digest_sha256"]

        for fmt, d in sorted(seen.items()):
            narr = build_deterministic_ci_narrative(d)
            b1 = render_native_artifact(d, narr, digest)
            b2 = render_native_artifact(d, narr, digest)
            self.assertEqual(hashlib.sha256(b1).hexdigest(), hashlib.sha256(b2).hexdigest(), f"Non-deterministic {fmt}")
            parsed = parse_and_extract_native_artifact(fmt, b1, doc=d)
            self.assertTrue(parsed["ok"], f"{fmt}: {parsed}")
            if fmt == "plotly_html":
                self.assertTrue(parsed["stats"]["offline_self_contained"])
                self.assertNotIn(b'src="https://cdn.plot.ly', b1)
            if fmt == "xlsx":
                wb = openpyxl.load_workbook(io.BytesIO(b1), data_only=False)
                ws = wb["Variance_Calc"]
                checked_rows = 0
                for row in ws.iter_rows(min_row=2, values_only=True):
                    if row[0]:
                        checked_rows += 1
                        self.assertNotEqual(row[1], row[2], f"Trivial self-subtracting variance row: {row}")
                        self.assertTrue(str(row[3]).startswith("="))
                self.assertGreaterEqual(checked_rows, 1)

        # Heterogeneous blend sheet and Scenario B event timeline must NOT aggregate mixed units / repeated lots
        for aid in ("ART-M01-06-BLEND", "ART-SCNB-07-INVXLSX", "ART-U5A-03-XLSX"):
            d = docs_by_id[aid]
            raw = render_native_artifact(d, build_deterministic_ci_narrative(d), digest)
            wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=False)
            col1 = [row[0] for row in wb["Structured_Data"].iter_rows(values_only=True)]
            self.assertNotIn("SUMMARY (Formula)", col1, f"{aid} should not aggregate heterogeneous/timeline rows")

    def test_hermetic_slice_covers_12_formats_8_locators_and_corpus_replay(self) -> None:
        docs = self.obs_catalog["documents"]
        picked: list[dict] = []
        picked_ids: set[str] = set()
        for fmt in sorted(FORMAT_MEDIA_TYPES):
            d = next(x for x in docs if x["file_format"] == fmt)
            if d["artifact_id"] not in picked_ids:
                picked.append(d)
                picked_ids.add(d["artifact_id"])
        for loc in ECE_LOCATOR_KINDS:
            if not any(x["locator_kind"] == loc for x in picked):
                d = next(x for x in docs if x["locator_kind"] == loc)
                picked.append(d)
                picked_ids.add(d["artifact_id"])
        for d in docs:
            if d.get("publication_binding") and d["artifact_id"] not in picked_ids:
                picked.append(d)
                picked_ids.add(d["artifact_id"])

        res = build_and_validate_ppc018_corpus(
            author_mode="deterministic_ci_fixture",
            subset_docs=picked,
            output_dir=None,
        )
        val = res["validation"]
        self.assertEqual(val["documents_rendered_and_parsed"], len(picked))
        self.assertEqual(val["parse_failures_count"], 0)
        self.assertEqual(val["world_model_alignment_failures_count"], 0)
        self.assertEqual(val["observable_dossier_cutoff_violations_count"], 0)
        self.assertTrue(val["observable_leak_scan_passed"])
        self.assertEqual(val["observable_leak_findings_count"], 0)
        self.assertTrue(val["info001_reader_as_of_replay"]["passed"])
        self.assertEqual(val["info001_reader_as_of_replay"]["corpus_publications_replayed"], 7)
        self.assertTrue(val["positive_control_probes"]["passed"])
        self.assertEqual(len(val["positive_control_probes"]["probes"]), 6)

    def test_fail_closed_negative_mutations(self) -> None:
        docs_by_id = {d["artifact_id"]: d for d in self.obs_catalog["documents"]}

        # 1. Malformed native binaries fail closed
        for fmt in ("pdf", "docx", "pptx", "xlsx", "json", "chat_json", "plotly_html", "vtt", "eml"):
            parsed = parse_and_extract_native_artifact(fmt, b"corrupted-not-valid-native-file")
            self.assertFalse(parsed["ok"], f"{fmt} should fail closed on corrupted bytes")

        # 2. Within-batch future fact leaks fail closed across Monthly, Scenario B, and Scenario C
        m01_pre = docs_by_id["ART-M01-05-ECON"]
        m01_actual = self.snapshot["months"][0]["economics_usd_per_day"]["pi_actual"]
        errs_m01 = check_artifact_world_alignment(
            m01_pre,
            {"ok": True, "extracted_text": f"{m01_pre['artifact_id']} 2025-07-12 Actual Realized Margin {m01_actual:,.2f}"},
        )
        self.assertTrue(any("post_cutoff" in e for e in errs_m01), errs_m01)

        scnb_0805 = docs_by_id["ART-SCNB-01-RCPT"]
        errs_b1 = check_artifact_world_alignment(
            scnb_0805,
            {"ok": True, "extracted_text": f"{scnb_0805['artifact_id']} 2026-06-15 500 QUALITY_HOLD S2-P1"},
        )
        self.assertTrue(any("post_cutoff" in e for e in errs_b1), errs_b1)

        scnb_1230 = docs_by_id["ART-SCNB-11-EML"]
        errs_b2 = check_artifact_world_alignment(
            scnb_1230,
            {"ok": True, "extracted_text": f"{scnb_1230['artifact_id']} 2026-06-15 500 S2-L2 0.002778"},
        )
        self.assertTrue(any("post_cutoff" in e for e in errs_b2), errs_b2)

        scnc_early = docs_by_id["ART-SCNC-09-NOAA23"]
        errs_c1 = check_artifact_world_alignment(
            scnc_early,
            {"ok": True, "extracted_text": f"{scnc_early['artifact_id']} 2017-08-26 approach 142.5 km pymc 0.371404"},
        )
        self.assertTrue(any("post_cutoff" in e for e in errs_c1), errs_c1)

        scnc_aug31_am = docs_by_id["ART-SCNC-19-EIA"]
        errs_c2 = check_artifact_world_alignment(
            scnc_aug31_am,
            {"ok": True, "extracted_text": f"{scnc_aug31_am['artifact_id']} 2017-08-31 floor 105,000 bpd trough 60.7%"},
        )
        self.assertTrue(any("post_cutoff" in e for e in errs_c2), errs_c2)

        # 3. Ungrounded / invented-number narrative fails closed (even when containing single-digit '6')
        scna_doc = docs_by_id["ART-SCNA-01-HANDOVER"]
        invented_narr = {
            "summary": "Unit 6 reported completely invented throughput 999,888 and fictional pressure 777.77.",
            "body_paragraphs": ["Invented metric 444,333.", "Another fictional metric 555,222."],
            "bullet_points": ["Check item 6.", "Check item 9."],
        }
        errs_ungrounded = check_artifact_world_alignment(
            scna_doc,
            {"ok": True, "extracted_text": f"{scna_doc['artifact_id']} 2026-06-15 36000 5203.3 125"},
            narrative=invented_narr,
        )
        self.assertTrue(any("narrative_ungrounded" in e for e in errs_ungrounded), errs_ungrounded)

        # 4. Missing world anchor fails closed
        errs_missing = check_artifact_world_alignment(scna_doc, {"ok": True, "extracted_text": "blank text without anchors"})
        self.assertTrue(any("missing_world_anchor" in e for e in errs_missing), errs_missing)

        # 5. Prompt spec strictly excludes validation_guards / forbidden_future_tokens
        spec = _doc_prompt_spec(scnb_0805)
        self.assertNotIn("validation_guards", spec)
        self.assertNotIn("forbidden_future_tokens", spec)
        self.assertNotIn("forbidden_future_numbers", spec)

        # 6. Tampered cache entry (mismatched facts_sha256 or model) is rejected
        with tempfile.TemporaryDirectory() as tmpd:
            cache_dir = Path(tmpd)
            fsha = _doc_facts_sha256(scnb_0805)
            target = _cache_file_path(cache_dir, scnb_0805["artifact_id"], KIMI_MODEL, fsha)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                json.dumps(
                    {
                        "artifact_id": scnb_0805["artifact_id"],
                        "model": "wrong-model",
                        "facts_sha256": fsha,
                        "narrative": build_deterministic_ci_narrative(scnb_0805),
                    }
                ),
                encoding="utf-8",
            )
            loaded, _ = _load_verified_keyed_cache(cache_dir, [scnb_0805], KIMI_MODEL)
            self.assertNotIn(scnb_0805["artifact_id"], loaded)

        # 7. Post-cutoff observable_as_of dossier citation fails closed
        bad_dos = {
            "dossier_id": "DOS-OBS-TEST",
            "dossier_visibility": "observable_as_of",
            "cutoff_at": "2026-06-15T08:25:00Z",
            "claims": [{"supporting_evidence_ids": ["EV-ART-SCNA-29-RCA-DOCX"]}],
        }
        dos_errs = verify_observable_dossiers_cutoff_compliance([bad_dos], docs_by_id)
        self.assertTrue(any("post-cutoff citation" in e for e in dos_errs), dos_errs)

        # 8. Deep nested JSON leak (depth 6) & excessive depth (>16) fail closed
        canary = "PPC018-CANARY-UNITTEST-9876543210"
        deep6 = {"a": {"b": {"c": {"d": {"e": {"f": [canary]}}}}}}
        self.assertTrue(scan_observable_for_leaks(rendered_records=[], observable_manifests={"m": deep6}, salted_canary=canary))

        nested_18: dict = {"leaf": "ok"}
        for _ in range(18):
            nested_18 = {"nest": nested_18}
        f18 = scan_observable_for_leaks(rendered_records=[], observable_manifests={"m": nested_18}, salted_canary=canary)
        self.assertTrue(any("decode_depth_exceeded_unscanned" in f for f in f18), f18)

        # 9. Unsafe --scratch-dir outside OS temp dir rejected
        with self.assertRaises(ValueError):
            _safe_temp_scratch_dir(str(Path(__file__).resolve().parent))

        # 10. Grounding gate counts distinct numeric values (two renderings of one number,
        # rounded-token overlap like 5.3 matching 5.3 & 5.35, and sign/decimal boundary substrings must fail)
        single_val_narr = {
            "summary": "Unit 4B hydrocracker feed target is 36000 bbl/d (36,000 bpd) as of cutoff.",
            "body_paragraphs": ["Repeated rate 36000.0 bbl/d only.", "Confirmed 36,000.00 bpd target."],
            "bullet_points": ["Hold 36000 bbl/d.", "Verify 36,000 bpd."],
        }
        errs_single_val = check_artifact_world_alignment(
            scna_doc,
            {"ok": True, "extracted_text": f"{scna_doc['artifact_id']} 2026-06-15 36000 5203.3 125"},
            narrative=single_val_narr,
        )
        self.assertTrue(any("narrative_ungrounded" in e for e in errs_single_val), errs_single_val)

        m01_lpbc = docs_by_id["ART-M01-01-LPBC"]
        overlap_narr = {
            "summary": "FCC coke yield held at 5.3 wt% as of cutoff.",
            "body_paragraphs": ["No additional figures reported.", "Holding steady at 5.3 wt%."],
            "bullet_points": ["Monitor 5.3 wt% coke.", "Await close."],
        }
        errs_overlap = check_artifact_world_alignment(
            m01_lpbc,
            {"ok": True, "extracted_text": f"{m01_lpbc['artifact_id']} 2025-07-05 180000 180,000 36000 7.8 5.3"},
            narrative=overlap_narr,
        )
        self.assertTrue(any("narrative_ungrounded" in e for e in errs_overlap), errs_overlap)

        boundary_narr = {
            "summary": "Offset -125.00 and drift 170.4321 only.",
            "body_paragraphs": ["Ratio .125 and .170 only.", "No valid operating targets listed."],
            "bullet_points": ["Check -125.00 sensor.", "Verify .170 ratio."],
        }
        errs_boundary = check_artifact_world_alignment(
            m01_lpbc,
            {"ok": True, "extracted_text": f"{m01_lpbc['artifact_id']} 2025-08-01 180000 180,000 36000 7.8"},
            narrative=boundary_narr,
        )
        self.assertTrue(any("narrative_ungrounded" in e for e in errs_boundary), errs_boundary)

        # Two precisions of one fact (17383.3 and 17383.28 -> single lp_calibration_effect_usd_per_day) must fail
        two_precision_one_fact_narr = {
            "summary": "LP calibration effect printed as 17383.3 (exact 17383.28 USD/day).",
            "body_paragraphs": ["Single metric 17383.28 only.", "Rounded 17383.3 only."],
            "bullet_points": ["Track 17383.28.", "Confirm 17383.3."],
        }
        errs_two_prec = check_artifact_world_alignment(
            m01_lpbc,
            {"ok": True, "extracted_text": f"{m01_lpbc['artifact_id']} 2025-08-01 180000 180,000 36000 7.8"},
            narrative=two_precision_one_fact_narr,
        )
        self.assertTrue(any("narrative_ungrounded" in e for e in errs_two_prec), errs_two_prec)

        # Hyphen range (5.3-7.8) counts both distinct numbers, while Unicode minus normalizes to ASCII hyphen
        range_narr = {
            "summary": "Operating window 5.3-7.8 confirmed at close.",
            "body_paragraphs": ["Bounds stayed within 5.3-7.8.", "No deviations recorded."],
            "bullet_points": ["Hold 5.3-7.8.", "Archive close."],
        }
        errs_range = check_artifact_world_alignment(
            m01_lpbc,
            {"ok": True, "extracted_text": f"{m01_lpbc['artifact_id']} 2025-08-01 180000 180,000 36000 7.8"},
            narrative=range_narr,
        )
        self.assertFalse(any("narrative_ungrounded" in e for e in errs_range), errs_range)
        self.assertEqual(kimi_author._sanitize_ascii_punctuation("\u2212125.00"), "-125.00")

        two_distinct_narr = {
            "summary": "Unit 4B hydrocracker feed target is 36,000 bbl/d with discharge head 5203.3.",
            "body_paragraphs": ["Feed rate 36,000 bbl/d.", "Polytropic head 5203.3."],
            "bullet_points": ["Hold 36,000 bbl/d.", "Watch 5203.3 head."],
        }
        errs_two_vals = check_artifact_world_alignment(
            scna_doc,
            {"ok": True, "extracted_text": f"{scna_doc['artifact_id']} 2026-06-15 36000 5203.3 125"},
            narrative=two_distinct_narr,
        )
        self.assertFalse(any("narrative_ungrounded" in e for e in errs_two_vals), errs_two_vals)

        # 11. Prompt-template version bump invalidates keyed cache entries
        with tempfile.TemporaryDirectory() as tmpd:
            cache_dir = Path(tmpd)
            old_sha = _doc_facts_sha256(scnb_0805)
            target = _cache_file_path(cache_dir, scnb_0805["artifact_id"], KIMI_MODEL, old_sha)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                json.dumps(
                    {
                        "artifact_id": scnb_0805["artifact_id"],
                        "model": KIMI_MODEL,
                        "facts_sha256": old_sha,
                        "narrative": build_deterministic_ci_narrative(scnb_0805),
                    }
                ),
                encoding="utf-8",
            )
            loaded_same, _ = _load_verified_keyed_cache(cache_dir, [scnb_0805], KIMI_MODEL)
            self.assertIn(scnb_0805["artifact_id"], loaded_same)
            with mock.patch.object(kimi_author, "PROMPT_TEMPLATE_VERSION", "ppc018-kimi-prompt-v9.9-test"):
                new_sha = _doc_facts_sha256(scnb_0805)
                self.assertNotEqual(old_sha, new_sha)
                loaded_bumped, _ = _load_verified_keyed_cache(cache_dir, [scnb_0805], KIMI_MODEL)
                self.assertNotIn(scnb_0805["artifact_id"], loaded_bumped)

        # 12. Hidden-ledger artifact references fail closed on unknown, empty, or missing lists (validator + author)
        valid_ids = set(docs_by_id.keys())
        sample_id = next(iter(sorted(valid_ids)))
        self.assertEqual(
            verify_hidden_ledger_artifact_references(
                {
                    "contradictions_hidden": [{"contradiction_id": "C1", "artifact_ids": [sample_id]}],
                    "golden_evaluation_questions": [{"question_id": "Q1", "expected_evidence_artifacts": [sample_id]}],
                },
                valid_ids,
            ),
            [],
        )
        missing_lists_errs = verify_hidden_ledger_artifact_references({}, valid_ids)
        self.assertEqual(len(missing_lists_errs), 2, missing_lists_errs)
        bad_hidden_errs = verify_hidden_ledger_artifact_references(
            {
                "contradictions_hidden": [
                    {"contradiction_id": "C1", "artifact_ids": ["ART-DOES-NOT-EXIST"]},
                    {"contradiction_id": "C2", "artifact_ids": []},
                    {"contradiction_id": "C3", "artifact_ids": [12345]},
                ],
                "golden_evaluation_questions": [
                    {"question_id": "Q1", "expected_evidence_artifacts": ["ART-FAKE-999"]},
                    {"question_id": "Q2", "expected_evidence_artifacts": []},
                ],
            },
            valid_ids,
        )
        self.assertEqual(len(bad_hidden_errs), 5, bad_hidden_errs)

        # Live author path rejects bogus artifact IDs across retries
        bogus_ledger_json = json.dumps(
            {
                "decisions_hidden": [
                    {"decision_id": d["decision_id"], "scenario_id": d["scenario_id"], "canonical_rationale": "r", "actual_outcome_summary": "o"}
                    for d in self.obs_catalog["decisions_observable"]
                ],
                "contradictions_hidden": [
                    {"contradiction_id": f"C{i}", "scenario_id": "S", "classification": "temporal", "summary": "s", "artifact_ids": ["ART-BOGUS"], "true_resolution": "t"}
                    for i in range(8)
                ],
                "golden_evaluation_questions": [
                    {"question_id": f"Q{i}", "as_of_utc": "2026-01-01T00:00:00Z", "question": "q", "expected_answer_summary": "a", "expected_evidence_artifacts": [sample_id]}
                    for i in range(5)
                ],
            }
        )
        with mock.patch.object(kimi_author, "_invoke_kimi_cli", return_value=bogus_ledger_json) as mock_cli:
            with self.assertRaises(RuntimeError):
                kimi_author.author_hidden_evaluation_ledger(
                    snapshot=self.snapshot,
                    decisions_observable=self.obs_catalog["decisions_observable"],
                    author_mode="kimi_3_1_pro",
                    valid_artifact_ids=valid_ids,
                )
            self.assertEqual(mock_cli.call_count, 3)

    def test_pre_close_partition_scenario_c_batches_and_derived_hobby_fields(self) -> None:
        docs = self.obs_catalog["documents"]
        forbidden_pre_fact_keys = {
            "pi_actual_usd_per_day",
            "actual_realized_margin_usd_per_day",
            "post_close_backcast_usd_per_day",
            "realized_margin_variance_usd_per_day",
        }
        for m in self.snapshot["months"]:
            code = m["code"]
            year, month_num = (int(p) for p in m["ym"].split("-"))
            next_ym = f"{year + 1}-01" if month_num == 12 else f"{year}-{month_num + 1:02d}"

            pre_docs = [d for d in docs if d["batch_key"] == f"MONTH_{code}_PRE"]
            close_docs = [d for d in docs if d["batch_key"] == f"MONTH_{code}_CLOSE"]
            self.assertGreater(len(pre_docs), 0, f"Missing PRE docs for {code}")
            self.assertGreater(len(close_docs), 0, f"Missing CLOSE docs for {code}")

            for d in pre_docs:
                authored_date = d["timestamps"]["authored_at"][:10]
                self.assertTrue(authored_date.startswith(f"{m['ym']}-"), f"{d['artifact_id']}: {authored_date}")
                day = int(authored_date[-2:])
                self.assertGreaterEqual(day, 5, d["artifact_id"])
                self.assertLessEqual(day, 24, d["artifact_id"])
                facts = d["knowledge_state"]["structured_facts"]
                self.assertEqual(facts.get("phase"), "pre_month_end_close", d["artifact_id"])
                self.assertTrue(forbidden_pre_fact_keys.isdisjoint(facts.keys()), d["artifact_id"])
                self.assertFalse(any("actual" in k.lower() for k in facts), f"Actual key in PRE {d['artifact_id']}: {list(facts)}")
                # Confirm no PRE document embeds its own forbidden future numbers in nested facts or table rows
                leaf_floats: list[float] = []

                def _collect_floats(obj: object) -> None:
                    if isinstance(obj, bool):
                        return
                    if isinstance(obj, (int, float)):
                        leaf_floats.append(float(obj))
                    elif isinstance(obj, dict):
                        for val in obj.values():
                            _collect_floats(val)
                    elif isinstance(obj, list):
                        for item in obj:
                            _collect_floats(item)

                _collect_floats(d["knowledge_state"])
                for fnum in (d.get("validation_guards") or {}).get("forbidden_future_numbers") or []:
                    target_val = float(fnum)
                    self.assertFalse(
                        any(abs(lf - target_val) < 0.005 for lf in leaf_floats),
                        f"{d['artifact_id']} leaked forbidden future number {target_val} in PRE knowledge_state",
                    )

            for d in close_docs:
                authored_date = d["timestamps"]["authored_at"][:10]
                self.assertIn(authored_date, {f"{next_ym}-01", f"{next_ym}-02"}, f"{d['artifact_id']}: {authored_date}")

        expected_scnc_batch_dates = {
            "SCNC_PRE24": {"2017-08-24"},
            "SCNC_LF26_EARLY": {"2017-08-26"},
            "SCNC_LF26_PYMC": {"2017-08-26"},
            "SCNC_POST31_AM": {"2017-08-31"},
            "SCNC_POST31_SEV": {"2017-08-31"},
            "SCNC_POST31_UC4": {"2017-08-31"},
            "SCNC_RETRO_EARLY": {"2017-09-01", "2017-09-07", "2017-09-12"},
            "SCNC_RETRO_POSTEIA": {"2017-09-14", "2017-09-20", "2017-09-25"},
        }
        scnc_docs = [d for d in docs if d["scenario_id"] == "SCN-C-HARVEY-2017"]
        self.assertEqual({d["batch_key"] for d in scnc_docs}, set(expected_scnc_batch_dates.keys()))
        for batch_key, expected_dates in expected_scnc_batch_dates.items():
            bdocs = [d for d in scnc_docs if d["batch_key"] == batch_key]
            self.assertEqual({d["timestamps"]["authored_at"][:10] for d in bdocs}, expected_dates, batch_key)

        hobby_docs = [
            d for d in scnc_docs
            if "derived_hobby_5day_prcp_mm" in d["knowledge_state"]["structured_facts"]
            or "derived_hobby_peak_wsf2_kt" in d["knowledge_state"]["structured_facts"]
        ]
        self.assertGreater(len(hobby_docs), 0, "Expected Scenario C docs carrying derived_hobby_* fields")
        for d in hobby_docs:
            self.assertNotIn(d["batch_key"], {"SCNC_PRE24", "SCNC_LF26_EARLY", "SCNC_LF26_PYMC"}, d["artifact_id"])
            self.assertIn("DERIVED", d["value_provenance_classes"], d["artifact_id"])
            facts = d["knowledge_state"]["structured_facts"]
            if "derived_hobby_5day_prcp_mm" in facts:
                self.assertGreater(float(facts["derived_hobby_5day_prcp_mm"]), 0.0)
            if "derived_hobby_peak_wsf2_kt" in facts:
                self.assertGreater(float(facts["derived_hobby_peak_wsf2_kt"]), 0.0)

    def test_committed_evidence_file_integrity_and_kimi_r2_proof(self) -> None:
        self.assertTrue(EVIDENCE_PATH.exists(), f"Missing evidence file: {EVIDENCE_PATH}")
        raw_text = EVIDENCE_PATH.read_text(encoding="utf-8")
        self.assertNotIn("/Users/", raw_text)
        self.assertNotIn("SECRET_ACCESS_KEY", raw_text)

        ev = json.loads(raw_text)
        recorded_sha = ev.pop("evidence_sha256")
        computed_sha = canonical_json_sha256(ev)
        self.assertEqual(recorded_sha, computed_sha)
        self.assertEqual(ev["provenance_class"], "SYNTHETIC")
        self.assertEqual(ev["catalog_digest_sha256"], self.built_catalog["catalog_digest_sha256"])
        for pkg in ("reportlab", "pypdf", "python-docx", "python-pptx", "openpyxl", "plotly"):
            self.assertIn(pkg, ev["renderer_library_versions"])

        tampered = copy.deepcopy(ev)
        tampered["corpus_summary"]["document_count"] = 383
        self.assertNotEqual(recorded_sha, canonical_json_sha256(tampered))

        self.assertEqual(ev["authoring"]["author_mode"], "kimi_3_1_pro")
        self.assertEqual(ev["authoring"]["author_model"], KIMI_MODEL)
        self.assertEqual(ev["authoring"]["authored_count"], 384)
        self.assertEqual(ev["authoring"]["kimi_authored_total"], 384)
        self.assertEqual(ev["world_model_alignment"]["alignment_digest_sha256"], self.snapshot["alignment_digest_sha256"])
        self.assertTrue(ev["world_model_alignment"]["all_12_months_bob_and_ulsd_release_compliant"])

        self.assertEqual(ev["corpus_summary"]["document_count"], 384)
        self.assertEqual(ev["corpus_summary"]["decision_count"], 26)
        self.assertEqual(ev["corpus_summary"]["batch_count"], 44)
        self.assertEqual(len(ev["corpus_summary"]["by_format"]), 12)
        self.assertEqual(len(ev["corpus_summary"]["by_family"]), 13)
        self.assertEqual(len(ev["corpus_summary"]["by_locator_kind"]), 8)
        self.assertGreaterEqual(ev["corpus_summary"]["xlsx_variance_formula_count"], 400)

        vg = ev["validation_gates"]
        self.assertTrue(vg["roundtrip_parse_passed"])
        self.assertEqual(vg["parse_failures_count"], 0)
        self.assertTrue(vg["world_model_alignment_passed"])
        self.assertEqual(vg["world_model_alignment_failures_count"], 0)
        self.assertEqual(vg["observable_dossier_cutoff_violations_count"], 0)
        self.assertTrue(vg["observable_leak_scan_passed"])
        self.assertEqual(vg["observable_leak_findings_count"], 0)
        self.assertGreaterEqual(vg["hidden_fingerprints_scanned_count"], 50)
        self.assertTrue(vg["info001_reader_as_of_replay"]["passed"])
        self.assertEqual(vg["info001_reader_as_of_replay"]["corpus_publications_replayed"], 7)
        self.assertTrue(vg["positive_control_probes"]["passed"])
        self.assertEqual(len(vg["positive_control_probes"]["probes"]), 6)
        self.assertEqual(vg["ece_contracts_validated"]["artifact_manifests"], 384)
        self.assertEqual(vg["ece_contracts_validated"]["evidence_items"], 384)
        self.assertEqual(vg["ece_contracts_validated"]["observable_decision_dossiers"], 26)
        self.assertEqual(vg["ece_contracts_validated"]["hidden_canonical_dossiers"], 26)
        self.assertEqual(vg["ece_contracts_validated"]["dataset_manifests"], 1)

        r2 = ev["r2_publication"]
        self.assertEqual(r2["observable_bucket"], "pearland-petroleum-corp")
        self.assertEqual(r2["observable_native_artifacts_uploaded"], 384)
        self.assertEqual(r2["observable_prefix_reconciled_object_count"], 384)
        self.assertEqual(r2["observable_manifests_uploaded"], 6)
        self.assertNotIn("manifests/generation/ppc018/v1.0.0/world_alignment_snapshot.json", r2["observable_manifest_hashes"])
        self.assertEqual(len(r2["observable_12_format_readback_verified"]), 12)
        self.assertEqual(r2["hidden_bucket"], "pearland-petroleum-hidden")
        iso = r2["hidden_bucket_credential_boundary_proof"]
        self.assertEqual(iso["status"], "PASSED")
        self.assertGreaterEqual(len(iso["checks"]), 2)
        for chk in iso["checks"]:
            self.assertEqual(chk["http_status"], 403)
            self.assertEqual(chk["result"], "PASS_DENIED")


if __name__ == "__main__":
    unittest.main()
