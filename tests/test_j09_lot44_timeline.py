#!/usr/bin/env python3
"""Tests for J09 / Issue #130: LOT-44 movement, release, and restated document timeline."""
from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from evaluations.j09_lot44_timeline import (
    REQUIRED_D01_FIELDS,
    build_j09_lot44_timeline_records,
    compute_lot_cover,
    is_document_visible_as_of,
    replay_j09_lot44_timeline,
    resolve_movement_receipt_visibility,
)
from evaluations.scenario_b_slice import evaluate_scenario_b_lot_gates, run_scenario_b_walkthrough
from lakehouse.delta.reader_as_of import (
    AccessGrant,
    DeliveryReceipt,
    PublicationRecord,
    ReleaseEvent,
    select_reader_as_of,
)

FROZEN_SCENARIO_B_SHA256 = "4e95eee45b8ac62aedbc1efef7e135a94cb3bd26144e959ab37918461b739e45"


class TestJ09Lot44Timeline(unittest.TestCase):
    def test_0807_movement_receipt_boundary_and_reader_as_of(self) -> None:
        cutoff = "2026-06-15T08:07:00Z"
        bundle = build_j09_lot44_timeline_records()
        by_key = {
            (r["recipient_role"], r["channel"]): r
            for r in bundle["movement_receipts"]
        }

        erp = by_key[("Planner", "erp-feed")]
        ece = by_key[("Analyst", "ece-interop")]
        none_rec = by_key[("Operator", "workspace")]

        self.assertEqual(
            resolve_movement_receipt_visibility(
                erp["delivered_at_utc"],
                cutoff,
                has_receipt=erp["has_receipt"],
                channel_matches=erp["channel_matches"],
            ),
            "RESOLVED",
        )
        self.assertEqual(
            resolve_movement_receipt_visibility(
                ece["delivered_at_utc"],
                cutoff,
                has_receipt=ece["has_receipt"],
                channel_matches=ece["channel_matches"],
            ),
            "UNRESOLVED",
        )
        self.assertEqual(
            resolve_movement_receipt_visibility(
                none_rec["delivered_at_utc"],
                cutoff,
                has_receipt=none_rec["has_receipt"],
                channel_matches=none_rec["channel_matches"],
            ),
            "UNRESOLVED",
        )
        # Mismatched channel or missing receipt fails closed even after delivery.
        self.assertEqual(
            resolve_movement_receipt_visibility(
                "2026-06-15T08:05:00Z",
                cutoff,
                has_receipt=True,
                channel_matches=False,
            ),
            "UNRESOLVED",
        )
        self.assertEqual(
            resolve_movement_receipt_visibility(
                "2026-06-15T08:05:00Z",
                cutoff,
                has_receipt=False,
                channel_matches=True,
            ),
            "UNRESOLVED",
        )
        # Offset-aware UTC equivalence avoids string-comparison bugs.
        self.assertEqual(
            resolve_movement_receipt_visibility(
                "2026-06-15T09:05:00+01:00",
                "2026-06-15T08:05:00Z",
                has_receipt=True,
                channel_matches=True,
            ),
            "RESOLVED",
        )
        self.assertEqual(
            resolve_movement_receipt_visibility(
                "2026-06-15T08:05:00",
                cutoff,
                has_receipt=True,
                channel_matches=True,
            ),
            "UNRESOLVED",
        )

        # Verify the same 08:07:00Z boundary through real INFO-001 §3 select_reader_as_of().
        pub = PublicationRecord(
            publication_id="S2-M1",
            subject_key="movement:TK-101H:LOT-44:S2-M1",
            branch_id="scn-b-s2",
            release_id="REL-S2-M1",
            supersession_ordinal=1,
            effective_at_utc="2026-06-15T08:00:00Z",
            recorded_at_utc="2026-06-15T08:05:00Z",
            published_at_utc="2026-06-15T08:05:00Z",
            allowed_roles=("Planner", "Analyst", "Operator"),
            supersedes_publication_id=None,
            payload={"movement_id": "S2-M1", "lot_id": "LOT-44", "physical_bbl": 500.0},
        )
        rel = ReleaseEvent(
            release_id="REL-S2-M1",
            status="PUBLISHED",
            published_at_utc="2026-06-15T08:05:00Z",
            delivered_at_utc="2026-06-15T08:05:00Z",
            authorized_at_utc="2026-06-15T08:05:00Z",
        )
        grants = [
            AccessGrant(
                role="Planner",
                channel="erp-feed",
                purpose="crude-disposition",
                valid_from_utc="2026-06-15T08:00:00Z",
                recorded_at_utc="2026-06-15T08:00:00Z",
                effect="ALLOW",
            ),
            AccessGrant(
                role="Analyst",
                channel="ece-interop",
                purpose="crude-disposition",
                valid_from_utc="2026-06-15T08:00:00Z",
                recorded_at_utc="2026-06-15T08:00:00Z",
                effect="ALLOW",
            ),
            AccessGrant(
                role="Operator",
                channel="workspace",
                purpose="crude-disposition",
                valid_from_utc="2026-06-15T08:00:00Z",
                recorded_at_utc="2026-06-15T08:00:00Z",
                effect="ALLOW",
            ),
        ]
        receipts = [
            DeliveryReceipt(
                publication_id="S2-M1",
                recipient_role="Planner",
                channel="erp-feed",
                delivered_at_utc="2026-06-15T08:05:00Z",
            ),
            DeliveryReceipt(
                publication_id="S2-M1",
                recipient_role="Analyst",
                channel="ece-interop",
                delivered_at_utc="2026-06-15T08:10:00Z",
            ),
        ]

        planner_view = select_reader_as_of(
            subject_key=pub.subject_key,
            branch_id="scn-b-s2",
            reader_role="Planner",
            reader_cutoff_utc=cutoff,
            publications=[pub],
            release_events=[rel],
            receipts=receipts,
            grants=grants,
            channel="erp-feed",
            purpose="crude-disposition",
        )
        analyst_view = select_reader_as_of(
            subject_key=pub.subject_key,
            branch_id="scn-b-s2",
            reader_role="Analyst",
            reader_cutoff_utc=cutoff,
            publications=[pub],
            release_events=[rel],
            receipts=receipts,
            grants=grants,
            channel="ece-interop",
            purpose="crude-disposition",
        )
        operator_view = select_reader_as_of(
            subject_key=pub.subject_key,
            branch_id="scn-b-s2",
            reader_role="Operator",
            reader_cutoff_utc=cutoff,
            publications=[pub],
            release_events=[rel],
            receipts=receipts,
            grants=grants,
            channel="workspace",
            purpose="crude-disposition",
        )

        self.assertEqual(planner_view["status"], "RESOLVED")
        self.assertEqual(planner_view["publication_id"], "S2-M1")
        self.assertEqual(analyst_view["status"], "UNRESOLVED")
        self.assertIsNone(analyst_view["payload"])
        self.assertEqual(operator_view["status"], "UNRESOLVED")
        self.assertIsNone(operator_view["payload"])

    def test_four_view_forward_and_reverse_replay(self) -> None:
        forward_cutoffs = [
            "2026-06-15T10:00:00Z",
            "2026-06-15T13:12:00Z",
            "2026-06-15T13:15:00Z",
            "2026-06-15T13:16:00Z",
        ]
        reverse_cutoffs = list(reversed(forward_cutoffs))

        fwd = replay_j09_lot44_timeline(forward_cutoffs)
        rev = replay_j09_lot44_timeline(reverse_cutoffs)

        # Forward and reverse replay are identical at every cutoff.
        self.assertEqual(set(fwd.keys()), set(rev.keys()))
        for c in forward_cutoffs:
            self.assertEqual(fwd[c], rev[c])

        # Returned structure is immutable.
        with self.assertRaises(TypeError):
            fwd["2026-06-15T10:00:00Z"]["usable_bbl"] = 999.0  # type: ignore[index]

        v1000 = fwd["2026-06-15T10:00:00Z"]
        v1312 = fwd["2026-06-15T13:12:00Z"]
        v1315 = fwd["2026-06-15T13:15:00Z"]
        v1316 = fwd["2026-06-15T13:16:00Z"]

        # Physical stock is 500 bbl in all four views.
        for view in (v1000, v1312, v1315, v1316):
            self.assertAlmostEqual(view["physical_bbl"], 500.0, places=9)

        # 10:00 and 13:12: 0 usable, 0 cover, no PDF, no S2-L2.
        for view in (v1000, v1312):
            self.assertEqual(view["usable_bbl"], 0.0)
            self.assertEqual(view["cover_days"], 0.0)
            self.assertEqual(view["cover_minutes"], 0.0)
            self.assertFalse(view["pdf_visible"])
            self.assertNotIn("S2-L2", view["visible_source_ids"])
            self.assertNotIn("S2-DOC-PDF-1", view["visible_source_ids"])

        self.assertEqual(v1000["visible_source_ids"], ("S2-M1", "S2-P1", "S2-L1"))
        self.assertEqual(v1312["visible_source_ids"], ("S2-M1", "S2-P1", "S2-L1", "S2-P2"))

        # 13:15: 500 usable, 4.0 min cover, PDF still hidden due to 13:16 indexing.
        self.assertAlmostEqual(v1315["usable_bbl"], 500.0, places=9)
        self.assertAlmostEqual(v1315["cover_days"], 500.0 / 180000.0, delta=1e-9)
        self.assertAlmostEqual(v1315["cover_minutes"], 4.0, delta=1e-9)
        self.assertFalse(v1315["pdf_visible"])
        self.assertEqual(v1315["visible_source_ids"], ("S2-M1", "S2-P1", "S2-L1", "S2-P2", "S2-L2"))

        # 13:16: 500 usable, 4.0 min cover, PDF visible.
        self.assertAlmostEqual(v1316["usable_bbl"], 500.0, places=9)
        self.assertAlmostEqual(v1316["cover_days"], 500.0 / 180000.0, delta=1e-9)
        self.assertAlmostEqual(v1316["cover_minutes"], 4.0, delta=1e-9)
        self.assertTrue(v1316["pdf_visible"])
        self.assertEqual(
            v1316["visible_source_ids"],
            ("S2-M1", "S2-P1", "S2-L1", "S2-P2", "S2-L2", "S2-DOC-PDF-1"),
        )

        # Clean rewind 13:16 -> 10:00 leaks zero future IDs.
        rewound = rev["2026-06-15T10:00:00Z"]
        for future_id in ("S2-P2", "S2-L2", "S2-DOC-PDF-1"):
            self.assertNotIn(future_id, rewound["visible_source_ids"])

    def test_late_indexing_withheld_receipt_and_invalid_s2_p2_fail_closed(self) -> None:
        doc = build_j09_lot44_timeline_records()["document_record"]

        # Delivered at 13:15, indexed at 13:16 -> hidden at 13:15 when require_indexed=True.
        self.assertFalse(
            is_document_visible_as_of(doc, "2026-06-15T13:15:00Z", require_indexed=True)
        )
        self.assertTrue(
            is_document_visible_as_of(doc, "2026-06-15T13:15:00Z", require_indexed=False)
        )
        self.assertTrue(
            is_document_visible_as_of(doc, "2026-06-15T13:16:00Z", require_indexed=True)
        )
        # Withheld receipt or unauthorized reader fails closed even at 13:16.
        self.assertFalse(
            is_document_visible_as_of(
                doc, "2026-06-15T13:16:00Z", require_indexed=True, has_receipt=False
            )
        )
        self.assertFalse(
            is_document_visible_as_of(
                doc, "2026-06-15T13:16:00Z", require_indexed=True, authorized=False
            )
        )
        # Missing/malformed timestamp fails closed.
        bad_doc = dict(doc, indexed_at_utc="2026-06-15T13:16:00")
        self.assertFalse(
            is_document_visible_as_of(bad_doc, "2026-06-15T13:16:00Z", require_indexed=True)
        )

        # Replay with withheld document receipt keeps PDF hidden at 13:16.
        no_rcpt = replay_j09_lot44_timeline(["2026-06-15T13:16:00Z"], doc_has_receipt=False)
        self.assertFalse(no_rcpt["2026-06-15T13:16:00Z"]["pdf_visible"])
        self.assertNotIn("S2-DOC-PDF-1", no_rcpt["2026-06-15T13:16:00Z"]["visible_source_ids"])

        # Invalid/delayed S2-P2 release fails closed on usable stock and cover.
        invalid_cases = [
            {"disposition_lot_id": "LOT-99"},
            {"disposition_status": "PENDING"},
            {"release_time_utc": "2026-06-15T14:00:00Z"},
            {"basis_denominator": 0.0},
        ]
        for overrides in invalid_cases:
            with self.subTest(overrides=overrides):
                views = replay_j09_lot44_timeline(
                    ["2026-06-15T13:15:00Z", "2026-06-15T13:16:00Z"],
                    s2_p2_overrides=overrides,
                )
                for cutoff in ("2026-06-15T13:15:00Z", "2026-06-15T13:16:00Z"):
                    self.assertAlmostEqual(views[cutoff]["physical_bbl"], 500.0, places=9)
                    self.assertEqual(views[cutoff]["usable_bbl"], 0.0)
                    self.assertEqual(views[cutoff]["cover_days"], 0.0)
                    self.assertEqual(views[cutoff]["cover_minutes"], 0.0)

    def test_compute_lot_cover_guards(self) -> None:
        days, mins = compute_lot_cover(500.0, 180000.0)
        self.assertAlmostEqual(days, 500.0 / 180000.0, delta=1e-12)
        self.assertAlmostEqual(mins, 4.0, delta=1e-12)

        bad_inputs = [
            (True, 180000.0),
            (500.0, True),
            (float("nan"), 180000.0),
            (500.0, float("inf")),
            (-1.0, 180000.0),
            (500.0, 0.0),
            (500.0, -10.0),
            (2**53 + 1, 180000.0),
            (500.0, 2**53 + 1),
            (1e308, 1e-10),
        ]
        for usable, denom in bad_inputs:
            with self.subTest(usable=usable, denom=denom):
                self.assertEqual(compute_lot_cover(usable, denom), (0.0, 0.0))

    def test_both_receipts_carry_the_scenario_measurement_policy(self) -> None:
        path = Path(__file__).resolve().parents[1] / "schemas" / "policy_thresholds.yaml"
        policy = yaml.safe_load(path.read_text())["measurement_basis"]
        bundle = build_j09_lot44_timeline_records()
        receipts = [r for r in bundle["movement_receipts"] if r["has_receipt"]]
        self.assertEqual(len(receipts), 2)
        for row, receipt in zip(bundle["records"][:2], receipts, strict=True):
            for record in (row, receipt):
                self.assertEqual(record["units"], policy["volume_unit"])
                self.assertEqual(record["quantity_basis"], "NET_STD_BBL_60F")
                for field in ("volume_reference_temperature_f", "volume_reference_pressure_psia"):
                    self.assertEqual(record[field], policy[field])
                self.assertEqual(record["physical_bbl"], 500.0)

    def test_invalid_receipt_holds_stock_even_with_a_passing_gate(self) -> None:
        at = "2026-06-15T13:16:00Z"
        receipts = build_j09_lot44_timeline_records()["movement_receipts"]
        custom = {"S2-L2": {"disposition": "RELEASE", "passed": True, "usable_bbl": 500.0}}
        for field, wrong in (
            ("units", "bbl"), ("units", "kg"), ("quantity_basis", None),
            ("quantity_basis", "bbl"), ("quantity_basis", "kg"), ("quantity_basis", " NET_STD_BBL_60F"),
            ("volume_reference_temperature_f", 15), ("volume_reference_pressure_psia", 14.7),
        ):
            changed = dict(receipts[0])
            if wrong is None:
                changed.pop(field, None)
            else:
                changed[field] = wrong
            for gate in (None, custom):
                with self.subTest(field=field, value=wrong, custom=bool(gate)):
                    result = replay_j09_lot44_timeline(
                        [at], movement_receipts=[changed, *receipts[1:]], lot_gates=gate,
                        s2_p2_overrides={"quantity_basis": "NET_STD_BBL_60F"},
                    )[at]
                    self.assertEqual(result["physical_bbl"], 500.0)
                    self.assertEqual(result["usable_bbl"], 0.0)
                    self.assertEqual(result["cover_minutes"], 0.0)

    def test_bad_movement_metadata_cannot_be_repaired_by_the_receipt_copy(self) -> None:
        at = "2026-06-15T13:15:00Z"
        data = build_j09_lot44_timeline_records()
        data["records"][0]["units"] = "bbl"
        with patch("evaluations.j09_lot44_timeline.build_j09_lot44_timeline_records", return_value=data):
            result = replay_j09_lot44_timeline([at])[at]
        self.assertEqual(result["physical_bbl"], 500.0)
        self.assertEqual(result["usable_bbl"], 0.0)

    def test_analyst_copy_cannot_replace_the_erp_receipt(self) -> None:
        at = "2026-06-15T13:16:00Z"
        erp, analyst, none = build_j09_lot44_timeline_records()["movement_receipts"]
        for key in ("branch_id", "movement_id", "tank_id", "lot_id", "receipt_id",
                    "source_id", "subject_key", "record_id", "revision_ordinal", "sample_id"):
            with self.subTest(field=key):
                result = replay_j09_lot44_timeline(
                    [at], movement_receipts=[erp | {key: "elsewhere"}, analyst, none])[at]
                self.assertEqual(result["movement_visibility_by_recipient"]["Planner:erp-feed"], "UNRESOLVED")
                self.assertEqual(result["physical_bbl"], 0.0)
                self.assertEqual(result["usable_bbl"], 0.0)
        other = replay_j09_lot44_timeline(
            [at], movement_receipts=[erp, analyst | {"units": "kg"}, none])[at]
        self.assertEqual(other["usable_bbl"], 500.0)

    def test_a_pdf_cannot_supply_a_release_or_change_the_recipient(self) -> None:
        doc = build_j09_lot44_timeline_records()["document_record"]
        before, after = "2026-06-15T13:12:00Z", "2026-06-15T13:16:00Z"
        early = {"delivered_at_utc": "2026-06-15T13:11:00Z", "indexed_at_utc": before}
        for change in (early, early | {"source_id": "S2-L2"}, {"recipient_role": "Analyst"},
                       {"branch_id": "other"}, {"lot_id": "LOT-99"}, {"receipt_id": None}):
            with self.subTest(change=change):
                result = replay_j09_lot44_timeline([before, after], doc_record=doc | change)
                self.assertEqual(result[before]["usable_bbl"], 0.0)
                self.assertNotIn("S2-L2", result[before]["visible_source_ids"])
                self.assertFalse(result[after]["pdf_visible"])
                self.assertEqual(result[after]["cover_minutes"], 4.0)

    def test_supplied_gates_cannot_overrule_the_assay_or_change_its_basis(self) -> None:
        held, released = "2026-06-15T12:00:00Z", "2026-06-15T13:16:00Z"
        passing = {"disposition": "RELEASE", "passed": True, "usable_bbl": 500.0}
        for gate_extra, overrides, expected in (
            ({}, {}, 500.0), ({"quantity_basis": "kg"}, {}, 0.0),
            ({}, {"quantity_basis": "kg"}, 0.0), ({}, {"disposition_status": "PENDING"}, 0.0),
            ({"usable_bbl": 1000.0}, {}, 0.0), ({"passed": False}, {}, 0.0),
        ):
            with self.subTest(gate=gate_extra, overrides=overrides):
                gates = {"S2-L1": passing, "S2-L2": passing | gate_extra}
                result = replay_j09_lot44_timeline(
                    [held, released], lot_gates=gates, s2_p2_overrides=overrides,
                )
                self.assertEqual(result[held]["usable_bbl"], 0.0)
                self.assertEqual(result[released]["usable_bbl"], expected)

    def test_direct_access_uses_the_delivery_not_search(self) -> None:
        times = ["13:14:59", "13:15:00", "13:15:59.999999", "13:16:00"]
        cutoffs = [f"2026-06-15T{t}Z" for t in times]
        for indexed, first in ((False, 1), (True, 3)):
            views = replay_j09_lot44_timeline(cutoffs, require_indexed=indexed)
            for n, at in enumerate(cutoffs):
                self.assertIs(views[at]["pdf_visible"], n >= first)
                self.assertEqual(views[at]["usable_bbl"], 500.0 if n >= 1 else 0.0)

    def test_flags_cannot_replace_a_failed_sulfur_measurement(self) -> None:
        _, gate, _, days = evaluate_scenario_b_lot_gates(
            500, max_crude_sulfur_wt_pct=2.60, s2_p2_sulfur_wt_pct=3.45,
            s2_p2_overrides={"assay_passed": True, "spec_gate_passed": True},
        )
        self.assertEqual(gate["physical_bbl"], 500.0)
        self.assertEqual(gate["usable_bbl"], 0.0)
        self.assertEqual(days, 0.0)
        self.assertIn("ASSAY_NOT_PASSED", gate["reasons"])
        self.assertIn("SPEC_GATE_NOT_PASSED", gate["reasons"])

    def test_no_rounding_or_nonfinite_receipt(self) -> None:
        for value in (499.999999, 500.01, 500.5, float("nan"), float("inf"), -float("inf"), True):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "500-barrel"):
                replay_j09_lot44_timeline(["2026-06-15T13:16:00Z"], physical_bbl=value)

    def test_an_assay_cannot_replace_the_receipt_or_the_disposition(self) -> None:
        at = "2026-06-15T13:16:00Z"
        for overrides in (
            {"quantity_bbl": 1000.0}, {"quantity_bbl": 250.0}, {"quantity_bbl": 500.01},
            {"quantity_bbl": float("nan")}, {"quantity_bbl": True},
            {"lot_id": "LOT-96", "sample_lot_id": "LOT-96", "disposition_lot_id": "LOT-96"},
            {"sample_id": "X", "disposition_sample_id": "X"},
            {"branch_id": "other", "disposition_branch_id": "other"},
            {"disposition_id": "DISP-S2-1"}, {"assay_revision": 1, "disposition_assay_revision": 1},
            {"route": "TK-601->CDU", "disposition_route": "TK-601->CDU"},
        ):
            with self.subTest(change=overrides):
                _, gate, _, days = evaluate_scenario_b_lot_gates(500, s2_p2_overrides=overrides)
                self.assertEqual(gate["physical_bbl"], 500.0)
                self.assertEqual(gate["disposition"], "QUALITY_HOLD")
                self.assertFalse(gate["passed"])
                self.assertEqual(gate["usable_bbl"], 0.0)
                self.assertEqual(days, 0.0)
                result = replay_j09_lot44_timeline([at], s2_p2_overrides=overrides)[at]
                self.assertEqual(result["physical_bbl"], 500.0)
                self.assertEqual(result["cover_minutes"], 0.0)
        _, gate, _, days = evaluate_scenario_b_lot_gates(500, s2_p2_overrides={"quantity_bbl": 500.0})
        self.assertEqual(gate["usable_bbl"], 500.0)
        self.assertEqual(days * 1440, 4.0)

    def test_release_cannot_increase_the_receipted_volume(self) -> None:
        custom = {"S2-L2": {"disposition": "RELEASE", "passed": True, "usable_bbl": 1000.0}}
        for gate in (None, custom):
            with self.subTest(custom=bool(gate)), self.assertRaisesRegex(ValueError, "physical volume"):
                replay_j09_lot44_timeline(["2026-06-15T13:16:00Z"], physical_bbl=1000.0, lot_gates=gate)

    def test_assay_override_cannot_replace_a_wrong_movement_basis(self) -> None:
        for unit in ("kg", "bbl"):
            first, second, cover1, cover2 = evaluate_scenario_b_lot_gates(
                500, receipt_basis=unit, s2_p2_overrides={"quantity_basis": "NET_STD_BBL_60F"},
            )
            for gate in (first, second):
                self.assertIn("UNSUPPORTED_QUANTITY_BASIS", gate["reasons"])
                self.assertEqual(gate["usable_bbl"], 0)
                self.assertEqual(gate["disposition"], "QUALITY_HOLD")
            self.assertEqual((cover1, cover2), (0, 0))

    def test_a_receipt_may_be_late_but_never_backdated(self) -> None:
        erp, analyst, none = build_j09_lot44_timeline_records()["movement_receipts"]
        early, late = "2026-06-15T08:07:00Z", "2026-06-15T08:12:00Z"
        for delivered, expected in (("2026-06-15T08:04:59Z", 0), (late, 500)):
            result = replay_j09_lot44_timeline(
                [late, early], movement_receipts=[erp | {"delivered_at_utc": delivered}, analyst, none])
            self.assertEqual(result[early]["physical_bbl"], 0.0)
            self.assertEqual(result[late]["physical_bbl"], expected)

    def test_search_needs_a_full_minute_after_delivery(self) -> None:
        doc = build_j09_lot44_timeline_records()["document_record"]
        at = "2026-06-15T13:17:00Z"
        for time, expected in (("13:15:00", False), ("13:15:59.999999", False),
                               ("13:16:00", True), ("13:17:00", True)):
            with self.subTest(indexed=time):
                changed = doc | {"indexed_at_utc": "2026-06-15T" + time + "Z"}
                self.assertIs(is_document_visible_as_of(changed, at), expected)
                result = replay_j09_lot44_timeline([at], doc_record=changed)[at]
                self.assertIs(result["pdf_visible"], expected)
                self.assertEqual(result["cover_minutes"], 4.0)
                self.assertTrue(is_document_visible_as_of(changed, at, require_indexed=False))

    def test_all_d01_metadata_fields_present_and_non_empty(self) -> None:
        bundle = build_j09_lot44_timeline_records()
        self.assertGreaterEqual(len(bundle["records"]), 7)
        for rec in bundle["records"]:
            for field in REQUIRED_D01_FIELDS:
                with self.subTest(record_id=rec["record_id"], field=field):
                    self.assertIn(field, rec)
                    val = rec[field]
                    self.assertIsNotNone(val)
                    if isinstance(val, str):
                        self.assertTrue(val.strip())
                    else:
                        self.assertIsInstance(val, int)
                        self.assertNotIsInstance(val, bool)
                        self.assertGreaterEqual(val, 1)
            self.assertEqual(rec["time_zone"], "UTC")

    def test_omitted_planner_receipt_and_duplicate_receipt_rows_fail_closed(self) -> None:
        bundle = build_j09_lot44_timeline_records()
        # Omitting Planner:erp-feed must NOT borrow Analyst:ece-interop's receipt.
        without_planner = [
            r for r in bundle["movement_receipts"]
            if not (r["recipient_role"] == "Planner" and r["channel"] == "erp-feed")
        ]
        views = replay_j09_lot44_timeline(
            ["2026-06-15T08:10:00Z", "2026-06-15T13:15:00Z"],
            movement_receipts=without_planner,
        )
        for cutoff in ("2026-06-15T08:10:00Z", "2026-06-15T13:15:00Z"):
            view = views[cutoff]
            self.assertEqual(view["physical_bbl"], 0.0)
            self.assertEqual(view["usable_bbl"], 0.0)
            self.assertEqual(view["cover_days"], 0.0)
            self.assertEqual(view["cover_minutes"], 0.0)
            self.assertNotIn("S2-M1", view["visible_source_ids"])
            self.assertEqual(view["movement_visibility_by_recipient"]["Analyst:ece-interop"], "RESOLVED")

        # Duplicate (recipient_role, channel) entries must fail closed instead of overwriting.
        dup_receipts = [
            bundle["movement_receipts"][0],
            dict(bundle["movement_receipts"][0], has_receipt=False, channel_matches=False),
        ]
        with self.assertRaises(ValueError):
            replay_j09_lot44_timeline(["2026-06-15T13:15:00Z"], movement_receipts=dup_receipts)

    def test_inverted_lifecycle_timestamps_fail_closed(self) -> None:
        doc = build_j09_lot44_timeline_records()["document_record"]
        inverted_cases = [
            ("recorded_gt_published", dict(doc, recorded_at_utc="2026-06-15T13:11:00Z", published_at_utc="2026-06-15T13:10:00Z")),
            ("published_gt_delivered", dict(doc, published_at_utc="2026-06-15T13:15:00Z", delivered_at_utc="2026-06-15T13:10:00Z")),
            ("delivered_gt_indexed", dict(doc, delivered_at_utc="2026-06-15T13:16:00Z", indexed_at_utc="2026-06-15T13:15:00Z")),
        ]
        for label, bad_doc in inverted_cases:
            with self.subTest(case=label):
                self.assertFalse(
                    is_document_visible_as_of(bad_doc, "2026-06-15T13:20:00Z", require_indexed=True)
                )
                self.assertFalse(
                    is_document_visible_as_of(bad_doc, "2026-06-15T13:20:00Z", require_indexed=False)
                )
                views = replay_j09_lot44_timeline(["2026-06-15T13:20:00Z"], doc_record=bad_doc)
                self.assertFalse(views["2026-06-15T13:20:00Z"]["pdf_visible"])
                self.assertNotIn("S2-DOC-PDF-1", views["2026-06-15T13:20:00Z"]["visible_source_ids"])

    def test_cover_overflow_and_delayed_valid_s2_p2_overrides_fail_closed(self) -> None:
        # nominal_bpd=1e-304 keeps cover_days finite but overflows cover_minutes inside compute_lot_cover;
        # replay must zero usable_bbl so (usable_bbl, cover_days, cover_minutes) stay consistent.
        overflow_views = replay_j09_lot44_timeline(
            ["2026-06-15T13:15:00Z"],
            physical_bbl=500.0,
            nominal_bpd=1e-304,
        )
        ov = overflow_views["2026-06-15T13:15:00Z"]
        self.assertEqual(ov["usable_bbl"], 0.0)
        self.assertEqual(ov["cover_days"], 0.0)
        self.assertEqual(ov["cover_minutes"], 0.0)

        # Custom passing lot_gates paired with invalid nominal_bpd must also zero usable_bbl.
        custom_gates = {
            "S2-L2": {"disposition": "RELEASE", "passed": True, "usable_bbl": 500.0}
        }
        bad_denom_views = replay_j09_lot44_timeline(
            ["2026-06-15T13:15:00Z"],
            lot_gates=custom_gates,
            physical_bbl=500.0,
            nominal_bpd=0.0,
        )
        bd = bad_denom_views["2026-06-15T13:15:00Z"]
        self.assertEqual(bd["usable_bbl"], 0.0)
        self.assertEqual(bd["cover_days"], 0.0)
        self.assertEqual(bd["cover_minutes"], 0.0)

        # A valid delayed S2-P2 release (both release_time_utc and as_of_utc shifted to 14:00/14:05)
        # must NOT leak into 13:15:00Z, and MUST become visible at 14:05:00Z.
        delayed_overrides = {
            "release_time_utc": "2026-06-15T14:00:00Z",
            "as_of_utc": "2026-06-15T14:05:00Z",
        }
        delayed_views = replay_j09_lot44_timeline(
            ["2026-06-15T13:15:00Z", "2026-06-15T14:05:00Z"],
            s2_p2_overrides=delayed_overrides,
        )
        v_early = delayed_views["2026-06-15T13:15:00Z"]
        self.assertNotIn("S2-L2", v_early["visible_source_ids"])
        self.assertEqual(v_early["usable_bbl"], 0.0)
        self.assertEqual(v_early["cover_days"], 0.0)
        self.assertEqual(v_early["cover_minutes"], 0.0)

        v_late = delayed_views["2026-06-15T14:05:00Z"]
        self.assertIn("S2-L2", v_late["visible_source_ids"])
        self.assertAlmostEqual(v_late["usable_bbl"], 500.0, places=9)
        self.assertAlmostEqual(v_late["cover_minutes"], 4.0, delta=1e-9)

    def test_frozen_scenario_b_evidence_digest_unchanged(self) -> None:
        ev = run_scenario_b_walkthrough()
        self.assertEqual(ev["evidence_sha256"], FROZEN_SCENARIO_B_SHA256)


if __name__ == "__main__":
    unittest.main()
