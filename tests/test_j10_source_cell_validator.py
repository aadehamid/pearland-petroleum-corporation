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

        # Signed zero distinction both in helper and directly through validator
        self.assertEqual(extract_exact_sign(0.0), "+")
        self.assertEqual(extract_exact_sign(-0.0), "-")
        zero_cell = dict(cell, value=0.0, sign="+")
        zero_ok = dict(base, value=0.0, sign="+")
        zero_neg = dict(base, value=-0.0, sign="+")
        self.assertTrue(validate_claim_against_source_cell(zero_ok, zero_cell, **_pass_kwargs())["accepted"])
        r_zero = validate_claim_against_source_cell(zero_neg, zero_cell, **_pass_kwargs())
        self.assertFalse(r_zero["accepted"])
        self.assertIn("sign", r_zero["field_errors"])
        self.assertIn("value", r_zero["field_errors"])
        neg_zero_cell = dict(cell, value=-0.0, sign="-")
        neg_zero_ok = dict(base, value=-0.0, sign="-")
        self.assertTrue(
            validate_claim_against_source_cell(neg_zero_ok, neg_zero_cell, **_pass_kwargs())["accepted"]
        )

        # Unhashable sign fails closed without raising TypeError
        for bad_sign in (["+"], {"sign": "+"}):
            r_unhash = validate_claim_against_source_cell(dict(base, sign=bad_sign), cell, **_pass_kwargs())
            self.assertFalse(r_unhash["accepted"])
            self.assertEqual(r_unhash["field_errors"].get("sign"), "invalid_sign")
            r_src_unhash = validate_claim_against_source_cell(base, dict(cell, sign=bad_sign), **_pass_kwargs())
            self.assertFalse(r_src_unhash["accepted"])
            self.assertEqual(r_src_unhash["field_errors"].get("sign"), "source_invalid_sign")

        # Negative huge integer fails closed
        r_neg_huge = validate_claim_against_source_cell(
            dict(base, value=-(2**53 + 1)), cell, **_pass_kwargs()
        )
        self.assertFalse(r_neg_huge["accepted"])
        self.assertEqual(r_neg_huge["field_errors"].get("value"), "invalid_numeric")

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

        # Neutral mention of "motive" in UNKNOWN justification must still be accepted
        neutral = dict(justified, justification="Cannot determine motive from cell values.")
        r_neutral = validate_claim_against_source_cell(neutral, cell, **_pass_kwargs())
        self.assertTrue(r_neutral["accepted"])
        self.assertEqual(r_neutral["status"], "UNKNOWN_JUSTIFIED")

        # Motive accusation inside UNKNOWN justification must be rejected
        motive_just = dict(justified, justification="The planner deliberately hid the margin loss.")
        r_motive_just = validate_claim_against_source_cell(motive_just, cell, **_pass_kwargs())
        self.assertFalse(r_motive_just["accepted"])
        self.assertIn("motive_claim_unsupported_by_numeric_cell", r_motive_just["gate_errors"])

        # UNKNOWN path rejects malformed source_cell with claim_kind == "motive"
        r_motive_src = validate_claim_against_source_cell(
            justified,
            dict(cell, claim_kind="motive"),
            **_pass_kwargs(),
        )
        self.assertFalse(r_motive_src["accepted"])
        self.assertIn("claim_kind", r_motive_src["field_errors"])

        # Conflicting evidence with UNKNOWN preserves DISPUTED sides instead of returning UNKNOWN_JUSTIFIED
        r_conflict_unk = validate_claim_against_source_cell(
            justified,
            cell,
            **_pass_kwargs() | {"has_conflict": True},
        )
        self.assertFalse(r_conflict_unk["accepted"])
        self.assertEqual(r_conflict_unk["status"], "DISPUTED")
        self.assertEqual(len(r_conflict_unk["disputed_sides"]), 2)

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

        # Non-boolean has_conflict fails closed
        for bad_flag in (1, "true", None):
            r_bad_flag = validate_claim_against_source_cell(
                m01_b5["public_claim"],
                m01_b5["source_cell"],
                **_pass_kwargs() | {"has_conflict": bad_flag},
            )
            self.assertFalse(r_bad_flag["accepted"])
            self.assertEqual(r_bad_flag["status"], "REJECTED")
            self.assertIn("invalid_has_conflict", r_bad_flag["gate_errors"])

        # Fabricated, empty, empty-container, or falsified-source disputed_sides fail closed
        for bad_sides in (
            [{}, {}],
            [{"note": []}, {"source_id": "ART-M01-07-VOTRK", "locator": m01_b5["source_cell"]["locator"], "value": m01_b5["source_cell"]["value"], "unit": m01_b5["source_cell"]["unit"]}],
            [{"source_id": "OTHER-A", "note": "x"}, {"source_id": "OTHER-B", "note": "y"}],
            [
                {"source_id": "ART-M01-07-VOTRK", "locator": m01_b5["source_cell"]["locator"], "value": 999.0, "unit": m01_b5["source_cell"]["unit"]},
                {"source_id": "ART-M01-03-BLENDDK", "note": "competing"},
            ],
            [
                {"source_id": "ART-M01-07-VOTRK", "locator": m01_b5["source_cell"]["locator"], "value": m01_b5["source_cell"]["value"], "unit": "bar"},
                {"source_id": "ART-M01-03-BLENDDK", "note": "competing"},
            ],
        ):
            bad_claim = dict(claim, disputed_sides=bad_sides)
            r_bad_sides = validate_claim_against_source_cell(
                bad_claim,
                m01_b5["source_cell"],
                **_pass_kwargs() | {"has_conflict": True},
            )
            self.assertFalse(r_bad_sides["accepted"])
            self.assertIn("invalid_disputed_sides", r_bad_sides["gate_errors"])

        # Empty, blank, duplicate (ignoring provenance/blank fields), or non-Mapping conflict_counterpart fails closed
        base_dup = {
            "source_id": m01_b5["source_cell"]["artifact_id"],
            "locator": m01_b5["source_cell"]["locator"],
            "value": m01_b5["source_cell"]["value"],
            "unit": m01_b5["source_cell"]["unit"],
        }
        dup_other_prov = dict(base_dup, provenance="conflicting_source")
        dup_blank_note = dict(base_dup, note="   ")
        for bad_cp in ({}, {"note": "   "}, {"note": []}, base_dup, dup_other_prov, dup_blank_note, 123, "bad"):
            bad_cp_claim = dict(claim, conflict_counterpart=bad_cp)
            r_bad_cp = validate_claim_against_source_cell(
                bad_cp_claim,
                m01_b5["source_cell"],
                **_pass_kwargs() | {"has_conflict": True},
            )
            self.assertFalse(r_bad_cp["accepted"], f"Expected reject for conflict_counterpart={bad_cp!r}")
            self.assertIn("invalid_disputed_sides", r_bad_cp["gate_errors"])

        # Flipped explicit sign on disputed_sides primary entry fails closed
        flipped_sign_side_claim = dict(
            m01_b5["public_claim"],
            claim_kind="disputed",
            disputed_sides=[
                {
                    "source_id": m01_b5["source_cell"]["artifact_id"],
                    "locator": m01_b5["source_cell"]["locator"],
                    "value": m01_b5["source_cell"]["value"],
                    "unit": m01_b5["source_cell"]["unit"],
                    "sign": "-",
                },
                {"source_id": "ART-M01-03-BLENDDK", "note": "competing"},
            ],
        )
        r_flipped_side = validate_claim_against_source_cell(
            flipped_sign_side_claim,
            m01_b5["source_cell"],
            **_pass_kwargs() | {"has_conflict": True},
        )
        self.assertFalse(r_flipped_side["accepted"])
        self.assertIn("invalid_disputed_sides", r_flipped_side["gate_errors"])

        # Signed zero mismatch in disputed_sides primary entry fails closed
        pos_zero_cell = dict(m01_b5["source_cell"], value=0.0, sign="+")
        neg_zero_side_claim = dict(
            m01_b5["public_claim"],
            value=0.0,
            sign="+",
            claim_kind="disputed",
            disputed_sides=[
                {"source_id": pos_zero_cell["artifact_id"], "locator": pos_zero_cell["locator"], "value": -0.0, "unit": pos_zero_cell["unit"]},
                {"source_id": "ART-M01-03-BLENDDK", "note": "competing"},
            ],
        )
        r_neg_zero_side = validate_claim_against_source_cell(
            neg_zero_side_claim,
            pos_zero_cell,
            **_pass_kwargs() | {"has_conflict": True},
        )
        self.assertFalse(r_neg_zero_side["accepted"])
        self.assertIn("invalid_disputed_sides", r_neg_zero_side["gate_errors"])

        # Invalid claim_kind values rejected on standard numeric, UNKNOWN, and DISPUTED paths
        r_bogus = validate_claim_against_source_cell(
            dict(m01_b5["public_claim"], claim_kind="bogus"),
            dict(m01_b5["source_cell"], claim_kind="bogus"),
            **_pass_kwargs(),
        )
        self.assertFalse(r_bogus["accepted"])
        self.assertIn("claim_kind", r_bogus["field_errors"])

        r_match_unk = validate_claim_against_source_cell(
            dict(m01_b5["public_claim"], claim_kind="unknown"),
            dict(m01_b5["source_cell"], claim_kind="unknown"),
            **_pass_kwargs(),
        )
        self.assertFalse(r_match_unk["accepted"])
        self.assertIn("claim_kind", r_match_unk["field_errors"])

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
            statement="The planner hid the margin loss.",
        )
        self.assertTrue(classify_motive_claim(by_text)["is_motive"])
        r_text = validate_claim_against_source_cell(by_text, cell, **_pass_kwargs())
        self.assertFalse(r_text["accepted"])
        self.assertEqual(r_text["status"], "REJECTED")
        self.assertIn("motive_claim_unsupported_by_numeric_cell", r_text["gate_errors"])
        self.assertEqual(r_text["field_errors"].get("value"), None)

        by_conflict_note = dict(
            base,
            claim_kind="disputed",
            conflict_note="The planner deliberately hid the margin loss.",
        )
        r_note = validate_claim_against_source_cell(
            by_conflict_note,
            cell,
            **_pass_kwargs() | {"has_conflict": True},
        )
        self.assertFalse(r_note["accepted"])
        self.assertEqual(r_note["status"], "REJECTED")
        self.assertIn("motive_claim_unsupported_by_numeric_cell", r_note["gate_errors"])

        # Present-tense motive verb rejected
        by_present = dict(base, statement="The planner hides the margin loss.")
        r_present = validate_claim_against_source_cell(by_present, cell, **_pass_kwargs())
        self.assertFalse(r_present["accepted"])
        self.assertIn("motive_claim_unsupported_by_numeric_cell", r_present["gate_errors"])

        # Motive text nested inside conflict_counterpart and disputed_sides rejected
        by_cp = dict(
            base,
            claim_kind="disputed",
            conflict_counterpart={
                "source_id": "ART-M12-03-BLENDDK",
                "note": "The planner deliberately hid the margin loss.",
            },
        )
        r_cp = validate_claim_against_source_cell(by_cp, cell, **_pass_kwargs() | {"has_conflict": True})
        self.assertFalse(r_cp["accepted"])
        self.assertIn("motive_claim_unsupported_by_numeric_cell", r_cp["gate_errors"])

        by_ds = dict(
            base,
            claim_kind="disputed",
            disputed_sides=[
                {"source_id": cell["artifact_id"], "locator": cell["locator"], "value": cell["value"], "unit": cell["unit"]},
                {"source_id": "ART-M12-03-BLENDDK", "note": "The planner conceals the variance."},
            ],
        )
        r_ds = validate_claim_against_source_cell(by_ds, cell, **_pass_kwargs() | {"has_conflict": True})
        self.assertFalse(r_ds["accepted"])
        self.assertIn("motive_claim_unsupported_by_numeric_cell", r_ds["gate_errors"])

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

        # Cutoff filtering excludes post-cutoff M02..M12 claims from both packet and scoring key
        m01_only = render_j10_packet(self.records, cutoff_utc="2025-09-01T00:00:00Z")
        self.assertEqual(m01_only["input_packet"]["claim_count"], 7)
        self.assertEqual(m01_only["scoring_key"]["record_count"], 7)
        self.assertEqual(m01_only["scoring_key"]["total_mutation_probes"], 7 * 26)
        self.assertEqual(
            {c["artifact_id"] for c in m01_only["input_packet"]["claims"]},
            {"ART-M01-07-VOTRK"},
        )

        # Caller-injected scoring/expected keys are stripped at top level and in nested conflict objects
        leaky_records = copy.deepcopy(self.records[:1])
        leaky_records[0]["public_claim"]["expected_status"] = "LEAK"
        leaky_records[0]["public_claim"]["scoring_key"] = "LEAK"
        leaky_records[0]["public_claim"]["conflict_counterpart"] = {
            "source_id": "ALT",
            "note": "ok",
            "expected_value": 123.0,
        }
        leaky_records[0]["public_claim"]["disputed_sides"] = [
            {"source_id": "ALT", "note": "ok", "scoring_key": "LEAK"}
        ]
        stripped = render_j10_packet(leaky_records)
        stripped_raw = json.dumps(stripped["input_packet"])
        self.assertNotIn("expected_status", stripped_raw)
        self.assertNotIn("expected_value", stripped_raw)
        self.assertNotIn("scoring_key", stripped_raw)

        # Wrapper ID mismatch raises ValueError in render_j10_packet
        bad_wrap = copy.deepcopy(self.records[:1])
        bad_wrap[0]["evidence_id"] = "EV-SPOOFED"
        with self.assertRaises(ValueError):
            render_j10_packet(bad_wrap)

        # Duplicate evidence_id raises ValueError instead of silent overwrite
        dup_records = [copy.deepcopy(self.records[0]), copy.deepcopy(self.records[0])]
        with self.assertRaises(ValueError):
            render_j10_packet(dup_records)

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

        # Mismatched wrapper evidence_id cannot smuggle a denied claim past V02 gates
        spoofed = copy.deepcopy(self.records[1])
        spoofed["evidence_id"] = eligible_id
        pub_spoof = filter_eligible_public_records(
            [spoofed],
            cutoff_utc=J10_DEFAULT_CUTOFF_UTC,
            authorized_ids=frozenset({eligible_id}),
            receipt_ids=frozenset({eligible_id}),
            channel_ok_ids=frozenset({eligible_id}),
            purpose_ok_ids=frozenset({eligible_id}),
            withdrawn_ids=frozenset({ineligible_id}),
        )
        self.assertEqual(pub_spoof, ())

        # Extra injected non-public keys are scrubbed by filter_eligible_public_records
        extra = copy.deepcopy(self.records[0])
        extra["public_claim"]["expected_status"] = "LEAK"
        extra["public_claim"]["scoring_key"] = "LEAK"
        pub_scrubbed = filter_eligible_public_records(
            [extra],
            cutoff_utc=J10_DEFAULT_CUTOFF_UTC,
            authorized_ids=frozenset({eligible_id}),
            receipt_ids=frozenset({eligible_id}),
            channel_ok_ids=frozenset({eligible_id}),
            purpose_ok_ids=frozenset({eligible_id}),
        )
        self.assertEqual(len(pub_scrubbed), 1)
        self.assertNotIn("expected_status", pub_scrubbed[0])
        self.assertNotIn("scoring_key", pub_scrubbed[0])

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

    def test_offline_xlsx_roundtrip_parity_across_all_12_votrk_workbooks(self) -> None:
        artifact_ids = sorted({r["artifact_id"] for r in self.records})
        self.assertEqual(len(artifact_ids), 12)
        total_verified = 0
        for art_id in artifact_ids:
            doc, raw_bytes = render_tracker_xlsx_bytes(art_id)
            self.assertEqual(doc["artifact_id"], art_id)
            cells = read_variance_calc_cells(raw_bytes)
            art_rows = [r for r in self.records if r["artifact_id"] == art_id]
            self.assertEqual(len(cells), 7)
            self.assertEqual(len(art_rows), 7)
            for rec in art_rows:
                loc = rec["locator"]
                self.assertIn(loc, cells)
                parsed = cells[loc]
                self.assertEqual(parsed["metric_label"], rec["source_cell"]["metric_label"])
                self.assertAlmostEqual(parsed["value"], rec["source_cell"]["value"], places=9)
                self.assertAlmostEqual(parsed["reference_value"], rec["source_cell"]["reference_value"], places=9)
                self.assertEqual(parsed["unit"], rec["source_cell"]["unit"])
                total_verified += 1
        self.assertEqual(total_verified, 84)


if __name__ == "__main__":
    unittest.main()
