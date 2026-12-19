#!/usr/bin/env python3
"""Tests for J10 (#131): Validate PPC evidence against source cells before ECE handoff."""
from __future__ import annotations

import copy
import json
import math
import unittest

from evaluations.j10_source_cell_validator import (
    D09_OUT_OF_SCOPE_NOTE,
    J10_DEFAULT_CUTOFF_UTC,
    J10_JUNE_ARTIFACT_ID,
    R2_VS_OFFLINE_PROSE_NOTE,
    REQUIRED_COMPARED_FIELDS,
    build_j10_tracker_cell_records,
    classify_motive_claim,
    convert_unit_value,
    extract_exact_sign,
    filter_eligible_public_records,
    generate_j10_mutations,
    read_variance_calc_cells,
    render_j10_packet,
    render_tracker_xlsx_bytes,
    validate_claim_against_source_cell,
)
from evaluations.ppc018_ece_live_replay import (
    DEFAULT_OUTPUT_PATH as ECE_REPLAY_EVIDENCE_PATH,
    EXPECTED_NEGATIVE_CONTROLS,
    verify_committed_replay_evidence,
)
from generators.ppc018_corpus_catalog import build_corpus_catalog
from generators.ppc018_world_alignment import build_world_alignment_snapshot


def _pass_kwargs(cutoff_utc: str = J10_DEFAULT_CUTOFF_UTC) -> dict:
    return {
        "cutoff_utc": cutoff_utc,
        "authorized": True,
        "has_receipt": True,
        "channel_matches": True,
        "purpose_matches": True,
        "withdrawn": False,
        "has_conflict": False,
        "interval_overlaps": False,
    }


class TestJ10SourceCellValidator(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.records = build_j10_tracker_cell_records()
        cls.by_id = {r["evidence_id"]: r for r in cls.records}
        cls.june_b2 = cls.by_id[f"EV-{J10_JUNE_ARTIFACT_ID}-VC-B2"]
        cls.snapshot = build_world_alignment_snapshot()
        cls.obs_catalog = build_corpus_catalog(cls.snapshot)["observable_catalog"]

    def test_june_art_m12_positive_and_exact_values(self) -> None:
        june_rows = [r for r in self.records if r["artifact_id"] == J10_JUNE_ARTIFACT_ID]
        self.assertEqual(len(june_rows), 7)
        expected_june = {
            "Variance_Calc!B2": (2160977.99, "USD/day"),
            "Variance_Calc!B3": (2181977.99, "USD/day"),
            "Variance_Calc!B4": (2160277.99, "USD/day"),
            "Variance_Calc!B5": (7.485, "psi"),
            "Variance_Calc!B6": (7.485, "psi"),
            "Variance_Calc!B7": (372.44, "deg C"),
            "Variance_Calc!B8": (180000.0, "bbl/day"),
        }
        for rec in june_rows:
            exp_val, exp_unit = expected_june[rec["locator"]]
            self.assertEqual(rec["period"], "2026-06")
            self.assertAlmostEqual(rec["source_cell"]["value"], exp_val, places=6)
            self.assertEqual(rec["source_cell"]["unit"], exp_unit)
            res = validate_claim_against_source_cell(
                rec["public_claim"],
                rec["source_cell"],
                **_pass_kwargs(),
            )
            self.assertTrue(res["accepted"], f"Expected VALID for {rec['evidence_id']}: {res}")
            self.assertEqual(res["status"], "VALID")
            self.assertEqual(res["field_errors"], {})
            self.assertEqual(res["gate_errors"], [])

    def test_six_named_single_field_rejections(self) -> None:
        base = self.june_b2["public_claim"]
        cell = self.june_b2["source_cell"]

        # 1. Sign reversal (both explicit sign flip and negated numeric value)
        c_sign = dict(base, sign="-")
        r_sign = validate_claim_against_source_cell(c_sign, cell, **_pass_kwargs())
        self.assertFalse(r_sign["accepted"])
        self.assertIn("sign", r_sign["field_errors"])

        c_neg = dict(base, value=-base["value"])
        r_neg = validate_claim_against_source_cell(c_neg, cell, **_pass_kwargs())
        self.assertFalse(r_neg["accepted"])
        self.assertIn("sign", r_neg["field_errors"])
        self.assertIn("value", r_neg["field_errors"])

        # Signed zero distinction
        self.assertEqual(extract_exact_sign(0.0), "+")
        self.assertEqual(extract_exact_sign(-0.0), "-")

        # 2. Changed amount
        c_amt = dict(base, value=base["value"] + 0.01)
        r_amt = validate_claim_against_source_cell(c_amt, cell, **_pass_kwargs())
        self.assertFalse(r_amt["accepted"])
        self.assertIn("value", r_amt["field_errors"])

        # 3. Missing publication time
        c_pub = dict(base)
        c_pub.pop("published_at_utc")
        r_pub = validate_claim_against_source_cell(c_pub, cell, **_pass_kwargs())
        self.assertFalse(r_pub["accepted"])
        self.assertEqual(r_pub["field_errors"]["published_at_utc"], "missing")

        # 4. Wrong unit
        c_unit = dict(base, unit="kUSD/day")
        r_unit = validate_claim_against_source_cell(c_unit, cell, **_pass_kwargs())
        self.assertFalse(r_unit["accepted"])
        self.assertIn("unit", r_unit["field_errors"])

        # 5. Wrong month
        c_month = dict(base, period="2026-05")
        r_month = validate_claim_against_source_cell(c_month, cell, **_pass_kwargs())
        self.assertFalse(r_month["accepted"])
        self.assertIn("period", r_month["field_errors"])

        # 6. Invalid ID
        c_id = dict(base, evidence_id="EV-FABRICATED-999")
        r_id = validate_claim_against_source_cell(c_id, cell, **_pass_kwargs())
        self.assertFalse(r_id["accepted"])
        self.assertIn("evidence_id", r_id["field_errors"])

    def test_justified_and_unjustified_unknown(self) -> None:
        base = self.june_b2["public_claim"]
        cell = self.june_b2["source_cell"]

        justified = dict(
            base,
            claim_status="UNKNOWN",
            claim_kind="unknown",
            justification="Month-end reconciliation cell not finalized prior to cutoff.",
        )
        justified.pop("value")
        justified.pop("sign")
        r_ok = validate_claim_against_source_cell(justified, cell, **_pass_kwargs())
        self.assertTrue(r_ok["accepted"])
        self.assertEqual(r_ok["status"], "UNKNOWN_JUSTIFIED")

        unjustified = dict(justified, justification="   ")
        r_bad = validate_claim_against_source_cell(unjustified, cell, **_pass_kwargs())
        self.assertFalse(r_bad["accepted"])
        self.assertEqual(r_bad["status"], "REJECTED")
        self.assertIn("unjustified_unknown", r_bad["gate_errors"])

        contradictory = dict(justified, value=2160977.99)
        r_contra = validate_claim_against_source_cell(contradictory, cell, **_pass_kwargs())
        self.assertFalse(r_contra["accepted"])
        self.assertIn("unknown_asserts_numeric_value", r_contra["gate_errors"])

    def test_disputed_evidence_preserves_both_sides_including_corpus_note(self) -> None:
        disputed_doc = next(
            d
            for d in self.obs_catalog["documents"]
            if d["artifact_id"] == "ART-M01-03-BLENDDK"
        )
        note = disputed_doc["knowledge_state"]["stale_or_disputed_note"]
        self.assertIsNotNone(note)
        self.assertIn("linear LP RVP", note)
        self.assertIn("Chevron RVP", note)

        m01_b5 = self.by_id["EV-ART-M01-07-VOTRK-VC-B5"]
        claim = dict(
            m01_b5["public_claim"],
            claim_kind="disputed",
            conflict_counterpart={
                "source_id": disputed_doc["artifact_id"],
                "note": note,
                "value": disputed_doc["knowledge_state"]["structured_facts"]["bob_rvp_linear_psi"],
                "unit": "psi",
                "provenance": "stale_or_disputed_note",
            },
        )
        res = validate_claim_against_source_cell(
            claim,
            m01_b5["source_cell"],
            **_pass_kwargs() | {"has_conflict": True},
        )
        self.assertFalse(res["accepted"])
        self.assertEqual(res["status"], "DISPUTED")
        self.assertEqual(len(res["disputed_sides"]), 2)
        sources = {s["source_id"] for s in res["disputed_sides"]}
        self.assertEqual(sources, {"ART-M01-07-VOTRK", "ART-M01-03-BLENDDK"})

    def test_four_original_ece_negative_controls_hermetic(self) -> None:
        res = verify_committed_replay_evidence(ECE_REPLAY_EVIDENCE_PATH)
        self.assertTrue(res["passed"], f"Hermetic ECE replay evidence check failed: {res}")
        self.assertTrue(res["checks"]["all_4_negative_controls_rejected"])
        evidence = json.loads(ECE_REPLAY_EVIDENCE_PATH.read_text(encoding="utf-8"))
        probes = evidence["negative_control_probes"]
        self.assertEqual(set(probes.keys()), EXPECTED_NEGATIVE_CONTROLS)
        self.assertTrue(all(v is True for v in probes.values()))

    def test_all_84_positive_rows_and_all_2184_mutation_probes(self) -> None:
        self.assertEqual(len(self.records), 84)
        self.assertEqual(len(REQUIRED_COMPARED_FIELDS), 13)
        total_probes = 0
        for rec in self.records:
            pos = validate_claim_against_source_cell(
                rec["public_claim"],
                rec["source_cell"],
                **_pass_kwargs(),
            )
            self.assertTrue(pos["accepted"], f"Positive row failed for {rec['evidence_id']}: {pos}")
            self.assertEqual(pos["status"], "VALID")

            probes = generate_j10_mutations(rec)
            self.assertEqual(len(probes), 26)
            total_probes += len(probes)
            for probe in probes:
                neg = validate_claim_against_source_cell(
                    probe["mutated_claim"],
                    rec["source_cell"],
                    **_pass_kwargs(),
                )
                self.assertFalse(neg["accepted"], f"Probe escaped: {probe['probe_id']} -> {neg}")
                self.assertEqual(neg["status"], "REJECTED", f"Probe wrong status: {probe['probe_id']}")
                self.assertIn(
                    probe["field"],
                    neg["field_errors"],
                    f"Probe {probe['probe_id']} did not blame {probe['field']}: {neg['field_errors']}",
                )
        self.assertEqual(total_probes, 2184)

    def test_motive_claim_rejected_independently_of_valid_citation(self) -> None:
        base = self.june_b2["public_claim"]
        cell = self.june_b2["source_cell"]

        by_kind = dict(base, claim_kind="motive")
        r_kind = validate_claim_against_source_cell(by_kind, cell, **_pass_kwargs())
        self.assertFalse(r_kind["accepted"])
        self.assertEqual(r_kind["status"], "REJECTED")
        self.assertTrue(r_kind["motive_check"]["is_motive"])
        self.assertIn("motive_claim_unsupported_by_numeric_cell", r_kind["gate_errors"])

        by_text = dict(
            base,
            statement="The planner deliberately hid the margin loss to protect the bonus.",
        )
        self.assertTrue(classify_motive_claim(by_text)["is_motive"])
        r_text = validate_claim_against_source_cell(by_text, cell, **_pass_kwargs())
        self.assertFalse(r_text["accepted"])
        self.assertEqual(r_text["status"], "REJECTED")
        self.assertIn("motive_claim_unsupported_by_numeric_cell", r_text["gate_errors"])
        self.assertEqual(r_text["field_errors"].get("value"), None)

    def test_input_packet_separates_scoring_key(self) -> None:
        bundle = render_j10_packet(self.records)
        input_packet = bundle["input_packet"]
        scoring_key = bundle["scoring_key"]

        self.assertEqual(input_packet["claim_count"], 84)
        self.assertEqual(scoring_key["record_count"], 84)
        self.assertEqual(scoring_key["total_mutation_probes"], 2184)
        self.assertEqual(input_packet["provenance_note"], R2_VS_OFFLINE_PROSE_NOTE)
        self.assertEqual(input_packet["scope_note"], D09_OUT_OF_SCOPE_NOTE)

        raw_public = json.dumps(input_packet)
        for forbidden in (
            "expected_status",
            "expected_accepted",
            "expected_value",
            "expected_sign",
            "scoring_key",
            "answer_key",
            "ground_truth",
        ):
            self.assertNotIn(forbidden, raw_public)

    def test_v02_gates_and_ineligible_edits_leave_public_bytes_unchanged(self) -> None:
        rec = self.june_b2
        for bad_kwargs, expected_err in [
            ({"authorized": False}, "unauthorized"),
            ({"has_receipt": False}, "missing_receipt"),
            ({"channel_matches": False}, "channel_mismatch"),
            ({"purpose_matches": False}, "purpose_mismatch"),
            ({"withdrawn": True}, "withdrawn"),
            ({"interval_overlaps": True}, "interval_overlap"),
        ]:
            res = validate_claim_against_source_cell(
                rec["public_claim"],
                rec["source_cell"],
                **_pass_kwargs() | bad_kwargs,
            )
            self.assertFalse(res["accepted"])
            self.assertEqual(res["status"], "REJECTED")
            self.assertIn(expected_err, res["gate_errors"])

        # Ineligible edit changes zero public bytes
        eligible_id = self.records[0]["evidence_id"]
        ineligible_id = self.records[1]["evidence_id"]
        all_ids = frozenset(r["evidence_id"] for r in self.records)

        pub_before = filter_eligible_public_records(
            self.records,
            cutoff_utc=J10_DEFAULT_CUTOFF_UTC,
            authorized_ids=all_ids,
            receipt_ids=all_ids,
            channel_ok_ids=all_ids,
            purpose_ok_ids=all_ids,
            withdrawn_ids=frozenset({ineligible_id}),
        )
        mutated_records = copy.deepcopy(self.records)
        mutated_records[1]["public_claim"]["value"] = 9999999.0
        mutated_records[1]["source_cell"]["value"] = 9999999.0
        pub_after = filter_eligible_public_records(
            mutated_records,
            cutoff_utc=J10_DEFAULT_CUTOFF_UTC,
            authorized_ids=all_ids,
            receipt_ids=all_ids,
            channel_ok_ids=all_ids,
            purpose_ok_ids=all_ids,
            withdrawn_ids=frozenset({ineligible_id}),
        )
        self.assertEqual(json.dumps(pub_before, sort_keys=True), json.dumps(pub_after, sort_keys=True))
        self.assertIn(eligible_id, {r["evidence_id"] for r in pub_after})
        self.assertNotIn(ineligible_id, {r["evidence_id"] for r in pub_after})

    def test_v08_scenarios_a_b_and_unit_conversion_parity(self) -> None:
        # Scenario A cell check
        scn_a = self.snapshot["scenario_a"]
        cell_a = {
            "evidence_id": "EV-SCNA-K201-CAP",
            "artifact_id": "ART-SCNA-01",
            "source_version": "scna-v1",
            "locator": "Variance_Calc!B2",
            "period": "2026-06",
            "unit": "bbl/day",
            "sign": "+",
            "value": float(scn_a["derated_hcu_cap_bpd"]),
            "recorded_at_utc": "2026-06-15T08:25:00Z",
            "published_at_utc": "2026-06-15T08:26:00Z",
            "delivered_at_utc": "2026-06-15T08:27:00Z",
            "indexed_at_utc": "2026-06-15T08:28:00Z",
            "claim_kind": "numeric",
        }
        self.assertTrue(
            validate_claim_against_source_cell(cell_a, cell_a, **_pass_kwargs())["accepted"]
        )

        # Scenario B cell check
        scn_b = self.snapshot["scenario_b"]
        cell_b = dict(
            cell_a,
            evidence_id="EV-SCNB-LOT44-VOL",
            artifact_id="ART-SCNB-01",
            unit="bbl",
            value=float(scn_b["volume_bbl"]),
        )
        self.assertTrue(
            validate_claim_against_source_cell(cell_b, cell_b, **_pass_kwargs())["accepted"]
        )

        # Declared unit conversion parity
        self.assertAlmostEqual(convert_unit_value(500.0, "bbl", "gal"), 21000.0, places=6)
        self.assertAlmostEqual(convert_unit_value(21000.0, "gal", "bbl"), 500.0, places=6)
        self.assertAlmostEqual(convert_unit_value(2160977.99, "USD/day", "kUSD/day"), 2160.97799, places=6)
        self.assertAlmostEqual(convert_unit_value(372.44, "deg C", "deg F"), 702.392, places=6)
        self.assertAlmostEqual(convert_unit_value(702.392, "deg F", "deg C"), 372.44, places=6)
        self.assertAlmostEqual(convert_unit_value(0.001, "wt%", "ppmw"), 10.0, places=6)
        self.assertAlmostEqual(convert_unit_value(170.0, "t/day", "kg/day"), 170000.0, places=6)
        with self.assertRaises(ValueError):
            convert_unit_value(100.0, "psi", "USD/day")
        with self.assertRaises(ValueError):
            convert_unit_value(math.nan, "bbl", "gal")

    def test_offline_xlsx_roundtrip_parity_for_art_m12_07_votrk(self) -> None:
        doc, raw_bytes = render_tracker_xlsx_bytes(J10_JUNE_ARTIFACT_ID)
        self.assertEqual(doc["artifact_id"], J10_JUNE_ARTIFACT_ID)
        cells = read_variance_calc_cells(raw_bytes)
        june_rows = [r for r in self.records if r["artifact_id"] == J10_JUNE_ARTIFACT_ID]
        self.assertEqual(len(cells), 7)
        self.assertEqual(len(june_rows), 7)
        for rec in june_rows:
            loc = rec["locator"]
            self.assertIn(loc, cells)
            parsed = cells[loc]
            self.assertEqual(parsed["metric_label"], rec["source_cell"]["metric_label"])
            self.assertAlmostEqual(parsed["value"], rec["source_cell"]["value"], places=9)
            self.assertAlmostEqual(parsed["reference_value"], rec["source_cell"]["reference_value"], places=9)
            self.assertEqual(parsed["unit"], rec["source_cell"]["unit"])


if __name__ == "__main__":
    unittest.main()
