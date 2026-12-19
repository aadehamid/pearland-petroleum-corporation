#!/usr/bin/env python3
"""Unit and integration tests for J26 June 2026 (M12) movement and finance ledger."""
from __future__ import annotations

from dataclasses import replace
import json
import math
import unittest

from evaluations.j26_june_ledger import (
    D01MovementRecord,
    D07CommercialJoinRecord,
    D08UtilityCostFactorRecord,
    JUNE_2026_PERIOD_CODE,
    JUNE_2026_YM,
    MAX_SAFE_INT,
    OWNER_STATUS_CONFIRMED,
    OWNER_STATUS_PENDING,
    ProvisionalDifference,
    TransferLeg,
    add_cents_exact,
    apply_paired_transfer_batch,
    build_june_2026_ledger_export,
    canonical_json_sha256,
    check_control_volume_balance,
    compute_line_total_cents,
    parse_utc_strict,
    rebuild_ledger_from_transactions,
    require_strict_finite_real,
    require_strict_int,
    run_j26_v06_ledger_check,
    validate_june_2026_anchor,
)


def _sample_d01(**overrides) -> D01MovementRecord:
    base = dict(
        lot_id="LOT-44",
        movement_id="S2-M1",
        sample_id="S2-P1",
        disposition_id="DISP-S2-1",
        revision=1,
        recipient_role="Supply Planner",
        recipient_id="planner_1",
        receipt_id="RCPT-1",
        effective_at_utc="2026-06-15T08:00:00Z",
        recorded_at_utc="2026-06-15T08:05:00Z",
        published_at_utc="2026-06-15T09:20:00Z",
        delivered_at_utc="2026-06-15T09:30:00Z",
        indexed_at_utc="2026-06-15T09:31:00Z",
        source_system="logistics_sqlite",
        branch_id="scn-b-s2",
        time_zone="UTC",
        unit="NET_STD_BBL_60F",
        provenance_class="SYNTHETIC",
        quantity_num=500,
        quantity_den=1,
        unit_cost_cents=7050,
        release_id="REL-S2-P1",
    )
    base.update(overrides)
    return D01MovementRecord(**base)


def _sample_d07(**overrides) -> D07CommercialJoinRecord:
    base = dict(
        nomination_id="NOM-01",
        confirmed_delivery_id="CDEL-01",
        time_window_start_utc="2026-06-15T00:00:00Z",
        time_window_end_utc="2026-06-16T00:00:00Z",
        eligible_stock_id="TK-301",
        substitution_id=None,
        service_shortfall_bbl=0.0,
        benchmark_price_cents_per_bbl=10400,
        settlement_id="SETTLE-01",
        invoice_id="INV-01",
        posting_revision=1,
        outcome_kind="REALIZED_OUTCOME",
        receipt_id="RCPT-INV-01",
        recorded_at_utc="2026-06-16T02:00:00Z",
        published_at_utc="2026-06-16T02:10:00Z",
        delivered_at_utc="2026-06-16T02:20:00Z",
        indexed_at_utc="2026-06-16T02:21:00Z",
        quantity_num=100,
        quantity_den=1,
    )
    base.update(overrides)
    return D07CommercialJoinRecord(**base)


class TestJ26CalendarAndRecords(unittest.TestCase):
    def test_m12_is_june_2026_not_m06(self) -> None:
        from evaluations.j26_june_ledger import load_monthly_operating_calendar

        by_code = {m["code"]: m["ym"] for m in load_monthly_operating_calendar()}
        self.assertEqual(by_code["M06"], "2025-12")
        self.assertEqual(by_code["M12"], "2026-06")
        validate_june_2026_anchor(JUNE_2026_PERIOD_CODE, JUNE_2026_YM)
        for code, ym in (("M06", "2025-12"), ("M06", "2026-06"), ("M12", "2025-12"), ("M11", "2026-05")):
            with self.subTest(code=code, ym=ym), self.assertRaises(ValueError):
                validate_june_2026_anchor(code, ym)

    def test_strict_numeric_and_utc_edges(self) -> None:
        for bad in (True, False, math.nan, math.inf, -math.inf, MAX_SAFE_INT + 1, -(MAX_SAFE_INT + 1), 10**400, "1"):
            with self.subTest(bad_real=bad), self.assertRaises(ValueError):
                require_strict_finite_real("x", bad)
        for bad in (True, False, 1.5, MAX_SAFE_INT + 1, -(MAX_SAFE_INT + 1), 10**400, "1"):
            with self.subTest(bad_int=bad), self.assertRaises(ValueError):
                require_strict_int("n", bad)
        self.assertEqual(add_cents_exact(101, 202), 303)
        with self.assertRaises(ValueError):
            add_cents_exact(MAX_SAFE_INT, 1)

        dt = parse_utc_strict("2026-06-15T08:00:00.123456+02:00")
        self.assertEqual(dt.isoformat(), "2026-06-15T06:00:00.123456+00:00")
        for bad_ts in ("2026-06-15T08:00:00", "2026-06-15T08:00:00.1234567Z", "not-a-date"):
            with self.subTest(bad_ts=bad_ts), self.assertRaises(ValueError):
                parse_utc_strict(bad_ts)

    def test_d01_d07_d08_validation_and_outcome_separation(self) -> None:
        rec = _sample_d01()
        self.assertEqual(rec.tx_key, ("D01_MOVEMENT", "S2-M1", 1))
        # Out-of-order lifecycle timestamps fail closed.
        with self.assertRaises(ValueError):
            _sample_d01(published_at_utc="2026-06-15T09:40:00Z", delivered_at_utc="2026-06-15T09:30:00Z")
        with self.assertRaises(ValueError):
            _sample_d01(effective_at_utc="2026-06-15T10:00:00Z")
        with self.assertRaises(ValueError):
            _sample_d01(period_code="M06", period_ym="2025-12")
        with self.assertRaises(ValueError):
            _sample_d01(time_zone="America/Chicago")
        with self.assertRaises(ValueError):
            _sample_d01(unit="BARRELS")

        d07_real = _sample_d07(outcome_kind="REALIZED_OUTCOME")
        d07_fcst = _sample_d07(invoice_id="FCST-01", outcome_kind="FORECAST_PROBABILITY")
        self.assertNotEqual(d07_real.outcome_kind, d07_fcst.outcome_kind)
        with self.assertRaises(ValueError):
            _sample_d07(outcome_kind="BLENDED")
        with self.assertRaises(ValueError):
            _sample_d07(time_window_start_utc="2026-06-16T00:00:00Z", time_window_end_utc="2026-06-15T00:00:00Z")

        d08 = D08UtilityCostFactorRecord(
            factor_id="UTIL-M12-TEST",
            period_code="M12",
            period_ym="2026-06",
            revision=1,
            effective_at_utc="2026-06-01T00:00:00Z",
            recorded_at_utc="2026-06-01T01:00:00Z",
            published_at_utc="2026-06-01T02:00:00Z",
            utility_name="H2",
            specific_factor_value=2.8907,
            specific_factor_basis="t_H2/kbbl_VGO",
            specific_factor_provenance="DERIVED",
            fuel_energy_content_mmbtu_per_unit=5.61,
            fuel_energy_provenance="ESTIMATED",
            purchased_qty=100.0,
            purchased_unit="t",
            purchased_price_cents_per_unit=None,
            purchased_provenance="ESTIMATED",
            sulfur_recovery_wt_pct=99.2,
            sulfur_recovery_provenance="SYNTHETIC",
            residual_stream_kg=420.0,
            residual_stream_basis="MEASURED",
            residual_stream_provenance="OBSERVED",
            availability_calendar_hours=720.0,
            availability_provenance="SYNTHETIC",
            opening_stock_qty=230000.0,
            opening_stock_unit="NET_STD_BBL_60F",
            opening_stock_provenance="SYNTHETIC",
        )
        self.assertIsNone(d08.purchased_price_cents_per_unit)
        with self.assertRaises(ValueError):
            replace(d08, sulfur_recovery_wt_pct=101.0)
        with self.assertRaises(ValueError):
            replace(d08, availability_calendar_hours=721.0)
        with self.assertRaises(ValueError):
            replace(d08, purchased_unit="GAL")
        with self.assertRaises(ValueError):
            replace(d08, opening_stock_unit="BBL")


class TestJ26RebuildNegativeControls(unittest.TestCase):
    def test_rebuild_forbids_report_endpoints_and_variance_calc(self) -> None:
        for hint in ("/api/v1/reports/june", "Variance_Calc!D12", "summary_report_endpoint"):
            with self.subTest(hint=hint), self.assertRaises(ValueError):
                rebuild_ledger_from_transactions(
                    [_sample_d01()], cutoff_utc="2026-06-30T23:59:59Z", source_endpoint_hint=hint
                )

    def test_duplicate_exact_and_conflicting_never_double_counted(self) -> None:
        r1 = _sample_d01()
        exact = rebuild_ledger_from_transactions([r1, r1], cutoff_utc="2026-06-30T23:59:59Z")
        self.assertFalse(exact["reconciled"])
        self.assertEqual(exact["status"], "FAIL_CLOSED")
        self.assertEqual(len(exact["active_realized_transactions"]), 1)
        self.assertEqual(exact["settled_total_cents"], 500 * 7050)
        self.assertEqual(exact["duplicate_events"][0]["kind"], "DUPLICATE_EXACT")

        r1_conflict = replace(r1, unit_cost_cents=9999)
        conflict = rebuild_ledger_from_transactions(
            [r1, r1_conflict], cutoff_utc="2026-06-30T23:59:59Z"
        )
        self.assertFalse(conflict["reconciled"])
        self.assertEqual(conflict["duplicate_events"][0]["kind"], "DUPLICATE_CONFLICT")
        self.assertEqual(len(conflict["active_realized_transactions"]), 0)
        self.assertEqual(conflict["known_realized_subtotal_cents"], 0)
        self.assertEqual(conflict["provisional_differences"][0]["reason_code"], "DUPLICATE_CONFLICT")
        self.assertEqual(
            conflict["provisional_differences"][0]["owner_confirmation_status"],
            OWNER_STATUS_PENDING,
        )

    def test_missing_receipt_and_delayed_posting(self) -> None:
        no_rcpt = _sample_d01(receipt_id=None)
        # Missing receipt + delayed posting both force settled_total_cents=None
        res_rcpt = rebuild_ledger_from_transactions([no_rcpt], cutoff_utc="2026-06-30T23:59:59Z")
        self.assertFalse(res_rcpt["reconciled"])
        self.assertIsNone(res_rcpt["settled_total_cents"])
        self.assertEqual(res_rcpt["known_realized_subtotal_cents"], 0)
        self.assertEqual(len(res_rcpt["missing_receipts"]), 1)
        self.assertEqual(len(res_rcpt["active_realized_transactions"]), 0)

        # Mixed ledger keeps known subtotal while keeping settled_total_cents=None
        valid_line = _sample_d01(movement_id="S2-M-OK", receipt_id="RCPT-OK", quantity_num=10, unit_cost_cents=1000)
        mixed = rebuild_ledger_from_transactions([valid_line, no_rcpt], cutoff_utc="2026-06-30T23:59:59Z")
        self.assertFalse(mixed["reconciled"])
        self.assertIsNone(mixed["settled_total_cents"])
        self.assertEqual(mixed["known_realized_subtotal_cents"], 10000)

        unlinked = rebuild_ledger_from_transactions(
            [_sample_d01(receipt_id="RCPT-UNKNOWN")],
            cutoff_utc="2026-06-30T23:59:59Z",
            expected_receipt_ids={"RCPT-1"},
        )
        self.assertFalse(unlinked["reconciled"])
        self.assertEqual(len(unlinked["missing_receipts"]), 1)

        late = _sample_d01(
            delivered_at_utc="2026-07-05T10:00:00Z",
            indexed_at_utc="2026-07-05T10:01:00Z",
        )
        res_late = rebuild_ledger_from_transactions([late], cutoff_utc="2026-06-30T23:59:59Z")
        self.assertFalse(res_late["reconciled"])
        self.assertEqual(len(res_late["delayed_postings"]), 1)
        self.assertEqual(len(res_late["active_realized_transactions"]), 0)

    def test_correction_preserves_history_and_counts_only_active_revision(self) -> None:
        r1 = _sample_d01(revision=1, quantity_num=500, unit_cost_cents=7000)
        r2 = _sample_d01(
            revision=2,
            receipt_id="RCPT-2",
            quantity_num=500,
            unit_cost_cents=7050,
            recorded_at_utc="2026-06-15T12:00:00Z",
            published_at_utc="2026-06-15T12:30:00Z",
            delivered_at_utc="2026-06-15T13:00:00Z",
            indexed_at_utc="2026-06-15T13:01:00Z",
            supersedes_id="S2-M1",
            supersedes_revision=1,
        )
        res = rebuild_ledger_from_transactions([r1, r2], cutoff_utc="2026-06-15T23:59:59Z")
        self.assertTrue(res["reconciled"])
        self.assertEqual(len(res["history_transactions"]), 2)
        self.assertEqual(len(res["active_realized_transactions"]), 1)
        self.assertEqual(res["active_realized_transactions"][0]["revision"], 2)
        self.assertEqual(res["settled_total_cents"], 500 * 7050)

    def test_unknown_cost_stays_none_and_provisional_refuses_self_settle(self) -> None:
        total, status = compute_line_total_cents(125, 1, None)
        self.assertIsNone(total)
        self.assertEqual(status, "UNKNOWN_COST")

        res = rebuild_ledger_from_transactions(
            [_sample_d01(unit_cost_cents=None)], cutoff_utc="2026-06-30T23:59:59Z"
        )
        self.assertFalse(res["reconciled"])
        self.assertIsNone(res["settled_total_cents"])
        self.assertEqual(res["unknown_cost_line_count"], 1)

        with self.assertRaises(ValueError):
            ProvisionalDifference(
                item_id="P-1",
                record_type="D01_MOVEMENT",
                source_id="S2-M1",
                revision=1,
                reason_code="UNKNOWN_COST",
                detail="No cost",
                expected_cents=None,
                observed_cents=None,
                settled=True,
            )
        confirmed = ProvisionalDifference(
            item_id="P-1",
            record_type="D01_MOVEMENT",
            source_id="S2-M1",
            revision=1,
            reason_code="UNKNOWN_COST",
            detail="Confirmed by owners",
            expected_cents=100,
            observed_cents=100,
            owner_confirmation_status=OWNER_STATUS_CONFIRMED,
            owner_confirmation_ref="PLAN-FIN-2026-07-02",
            settled=True,
        )
        self.assertTrue(confirmed.settled)

        # Fabricated confirmation without ref must fail even when settled=False
        for bad_ref in (None, "", "   "):
            with self.subTest(bad_ref=bad_ref), self.assertRaises(ValueError):
                ProvisionalDifference(
                    item_id="P-2",
                    record_type="D01_MOVEMENT",
                    source_id="S2-M1",
                    revision=1,
                    reason_code="UNKNOWN_COST",
                    detail="No ref",
                    expected_cents=None,
                    observed_cents=None,
                    owner_confirmation_status=OWNER_STATUS_CONFIRMED,
                    owner_confirmation_ref=bad_ref,
                    settled=False,
                )

    def test_supersession_guards_cycles_forks_cross_outcome_and_conflicted_child(self) -> None:
        # Self-supersession and inverted/equal ordinal rejected at construction
        with self.assertRaises(ValueError):
            _sample_d01(revision=1, supersedes_id="S2-M1", supersedes_revision=1)
        with self.assertRaises(ValueError):
            _sample_d01(revision=2, supersedes_id="S2-M1", supersedes_revision=3)
        with self.assertRaises(ValueError):
            _sample_d07(posting_revision=1, supersedes_id="INV-01", supersedes_revision=1)

        # Cross-class record_type collision & blank release_id rejected
        with self.assertRaises(ValueError):
            _sample_d01(record_type="D07_COMMERCIAL_JOIN")
        with self.assertRaises(ValueError):
            _sample_d01(release_id="   ")
        with self.assertRaises(ValueError):
            _sample_d07(record_type="D01_MOVEMENT")
        with self.assertRaises(ValueError):
            _sample_d07(release_id="")

        # Cycle across two distinct source IDs
        c1 = _sample_d01(movement_id="CYC-A", revision=2, receipt_id="R-CA", supersedes_id="CYC-B", supersedes_revision=1)
        c2 = _sample_d01(movement_id="CYC-B", revision=1, receipt_id="R-CB", supersedes_id="CYC-A", supersedes_revision=2)
        cyc = rebuild_ledger_from_transactions([c1, c2], cutoff_utc="2026-06-30T23:59:59Z")
        self.assertFalse(cyc["reconciled"])
        self.assertIsNone(cyc["settled_total_cents"])
        self.assertTrue(any(i.startswith("INVALID_SUPERSESSION_CYCLE:") for i in cyc["issues"]))
        self.assertEqual(len(cyc["active_realized_transactions"]), 0)

        # Cross-outcome supersession (FORECAST superseding REALIZED)
        o_real = _sample_d07(invoice_id="INV-X", posting_revision=1, outcome_kind="REALIZED_OUTCOME", receipt_id="R1")
        o_fcst = _sample_d07(
            invoice_id="INV-X", posting_revision=2, outcome_kind="FORECAST_PROBABILITY",
            receipt_id="R2", supersedes_id="INV-X", supersedes_revision=1,
        )
        cross = rebuild_ledger_from_transactions([o_real, o_fcst], cutoff_utc="2026-06-30T23:59:59Z")
        self.assertFalse(cross["reconciled"])
        self.assertIsNone(cross["settled_total_cents"])
        self.assertTrue(any(i.startswith("INVALID_SUPERSESSION_CROSS_OUTCOME:") for i in cross["issues"]))
        self.assertEqual(len(cross["active_forecast_transactions"]), 0)

        # Forked supersession excludes both competing children
        parent = _sample_d01(movement_id="FK-P", revision=1, receipt_id="R-P", quantity_num=10, unit_cost_cents=100)
        ch_a = _sample_d01(movement_id="FK-A", revision=2, receipt_id="R-A", quantity_num=10, unit_cost_cents=200, supersedes_id="FK-P", supersedes_revision=1)
        ch_b = _sample_d01(movement_id="FK-B", revision=2, receipt_id="R-B", quantity_num=10, unit_cost_cents=300, supersedes_id="FK-P", supersedes_revision=1)
        fork = rebuild_ledger_from_transactions([parent, ch_a, ch_b], cutoff_utc="2026-06-30T23:59:59Z")
        self.assertFalse(fork["reconciled"])
        self.assertIsNone(fork["settled_total_cents"])
        self.assertEqual(len(fork["active_realized_transactions"]), 0)
        self.assertTrue(any(i.startswith("INVALID_SUPERSESSION_FORK:") for i in fork["issues"]))
        self.assertTrue(any(p["reason_code"] == "INVALID_SUPERSESSION_FORK" for p in fork["provisional_differences"]))

        # Conflicted child never supersedes its valid parent
        ok_p = _sample_d01(movement_id="CP-1", revision=1, receipt_id="R-P1", quantity_num=10, unit_cost_cents=100)
        bad_c1 = _sample_d01(movement_id="CP-1", revision=2, receipt_id="R-C2", quantity_num=10, unit_cost_cents=200, supersedes_id="CP-1", supersedes_revision=1)
        bad_c2 = _sample_d01(movement_id="CP-1", revision=2, receipt_id="R-C2", quantity_num=10, unit_cost_cents=999, supersedes_id="CP-1", supersedes_revision=1)
        conf_child = rebuild_ledger_from_transactions([ok_p, bad_c1, bad_c2], cutoff_utc="2026-06-30T23:59:59Z")
        self.assertFalse(conf_child["reconciled"])
        self.assertIsNone(conf_child["settled_total_cents"])
        self.assertEqual([t["revision"] for t in conf_child["active_realized_transactions"]], [1])
        self.assertEqual(conf_child["superseded_keys"], [])

    def test_round2_cutoff_parent_leak_transitive_quarantine_and_conflicted_parent(self) -> None:
        # 1(a): Pre-cutoff child superseding post-cutoff delayed parent
        late_p = _sample_d01(
            movement_id="LP-1", revision=1, receipt_id="R-LP1",
            delivered_at_utc="2026-07-02T00:00:00Z", indexed_at_utc="2026-07-02T00:01:00Z",
        )
        early_c = _sample_d01(
            movement_id="LP-1", revision=2, receipt_id="R-LP2",
            supersedes_id="LP-1", supersedes_revision=1,
        )
        r_late = rebuild_ledger_from_transactions([late_p, early_c], cutoff_utc="2026-06-30T23:59:59Z")
        self.assertFalse(r_late["reconciled"])
        self.assertIsNone(r_late["settled_total_cents"])
        self.assertEqual(r_late["active_realized_transactions"], [])
        self.assertTrue(any(i.startswith("INVALID_SUPERSESSION_MISSING_PARENT:") for i in r_late["issues"]))

        # 1(b): Two eligible children forking from a missing-receipt parent
        miss_p = _sample_d01(movement_id="MP-1", revision=1, receipt_id=None)
        mf_a = _sample_d01(movement_id="MP-A", revision=2, receipt_id="R-MFA", supersedes_id="MP-1", supersedes_revision=1)
        mf_b = _sample_d01(movement_id="MP-B", revision=2, receipt_id="R-MFB", supersedes_id="MP-1", supersedes_revision=1)
        r_mf = rebuild_ledger_from_transactions([miss_p, mf_a, mf_b], cutoff_utc="2026-06-30T23:59:59Z")
        self.assertFalse(r_mf["reconciled"])
        self.assertIsNone(r_mf["settled_total_cents"])
        self.assertEqual(r_mf["active_realized_transactions"], [])
        self.assertEqual(
            sum(1 for i in r_mf["issues"] if i.startswith("INVALID_SUPERSESSION_MISSING_PARENT:")),
            2,
        )

        # 1(c): FORECAST_PROBABILITY superseding missing-receipt REALIZED_OUTCOME
        miss_real = _sample_d07(invoice_id="MR-1", posting_revision=1, outcome_kind="REALIZED_OUTCOME", receipt_id=None)
        fcst_child = _sample_d07(
            invoice_id="MR-1", posting_revision=2, outcome_kind="FORECAST_PROBABILITY",
            receipt_id="R-FC", supersedes_id="MR-1", supersedes_revision=1,
        )
        r_mr = rebuild_ledger_from_transactions([miss_real, fcst_child], cutoff_utc="2026-06-30T23:59:59Z")
        self.assertFalse(r_mr["reconciled"])
        self.assertIsNone(r_mr["settled_total_cents"])
        self.assertEqual(r_mr["active_forecast_transactions"], [])
        self.assertTrue(any(i.startswith("INVALID_SUPERSESSION_MISSING_PARENT:") for i in r_mr["issues"]))

        # 2(a): Child of conflicted parent never supersedes parent
        cp_a = _sample_d01(movement_id="CF-P", revision=1, receipt_id="R-CF1", unit_cost_cents=100)
        cp_b = _sample_d01(movement_id="CF-P", revision=1, receipt_id="R-CF1", unit_cost_cents=200)
        cp_c = _sample_d01(movement_id="CF-C", revision=2, receipt_id="R-CFC", supersedes_id="CF-P", supersedes_revision=1)
        r_cp = rebuild_ledger_from_transactions([cp_a, cp_b, cp_c], cutoff_utc="2026-06-30T23:59:59Z")
        self.assertFalse(r_cp["reconciled"])
        self.assertIsNone(r_cp["settled_total_cents"])
        self.assertEqual(r_cp["active_realized_transactions"], [])
        self.assertEqual(r_cp["superseded_keys"], [])
        self.assertTrue(any(i.startswith("INVALID_SUPERSESSION_CONFLICTED_PARENT:") for i in r_cp["issues"]))

        # 2(b): Cycle tail C -> A <-> B
        cyc_a = _sample_d01(movement_id="CT-A", revision=2, receipt_id="R-CTA", supersedes_id="CT-B", supersedes_revision=1)
        cyc_b = _sample_d01(movement_id="CT-B", revision=1, receipt_id="R-CTB", supersedes_id="CT-A", supersedes_revision=2)
        cyc_tail = _sample_d01(movement_id="CT-C", revision=3, receipt_id="R-CTC", supersedes_id="CT-A", supersedes_revision=2)
        r_ct = rebuild_ledger_from_transactions([cyc_a, cyc_b, cyc_tail], cutoff_utc="2026-06-30T23:59:59Z")
        self.assertFalse(r_ct["reconciled"])
        self.assertIsNone(r_ct["settled_total_cents"])
        self.assertEqual(r_ct["active_realized_transactions"], [])
        self.assertTrue(any(i.startswith("INVALID_SUPERSESSION_EXCLUDED_ANCESTOR:") for i in r_ct["issues"]))

        # 2(c): Grandchild of fork P <- A <- G and P <- B
        fp = _sample_d01(movement_id="FG-P", revision=1, receipt_id="R-FGP")
        fa = _sample_d01(movement_id="FG-A", revision=2, receipt_id="R-FGA", supersedes_id="FG-P", supersedes_revision=1)
        fb = _sample_d01(movement_id="FG-B", revision=2, receipt_id="R-FGB", supersedes_id="FG-P", supersedes_revision=1)
        fg = _sample_d01(movement_id="FG-G", revision=3, receipt_id="R-FGG", supersedes_id="FG-A", supersedes_revision=2)
        r_fg = rebuild_ledger_from_transactions([fp, fa, fb, fg], cutoff_utc="2026-06-30T23:59:59Z")
        self.assertFalse(r_fg["reconciled"])
        self.assertIsNone(r_fg["settled_total_cents"])
        self.assertEqual(r_fg["active_realized_transactions"], [])
        self.assertTrue(any(i.startswith("INVALID_SUPERSESSION_EXCLUDED_ANCESTOR:") for i in r_fg["issues"]))

        # 2(d): Child of missing-parent record G -> C -> M(missing)
        mc = _sample_d01(movement_id="MM-C", revision=2, receipt_id="R-MMC", supersedes_id="MM-MISSING", supersedes_revision=1)
        mg = _sample_d01(movement_id="MM-G", revision=3, receipt_id="R-MMG", supersedes_id="MM-C", supersedes_revision=2)
        r_mm = rebuild_ledger_from_transactions([mc, mg], cutoff_utc="2026-06-30T23:59:59Z")
        self.assertFalse(r_mm["reconciled"])
        self.assertIsNone(r_mm["settled_total_cents"])
        self.assertEqual(r_mm["active_realized_transactions"], [])
        self.assertTrue(any(i.startswith("INVALID_SUPERSESSION_EXCLUDED_ANCESTOR:") for i in r_mm["issues"]))

    def test_forecast_probability_never_mixed_into_realized_total(self) -> None:
        real = _sample_d07(invoice_id="INV-REAL", outcome_kind="REALIZED_OUTCOME", quantity_num=10, benchmark_price_cents_per_bbl=10000)
        fcst = _sample_d07(invoice_id="INV-FCST", outcome_kind="FORECAST_PROBABILITY", quantity_num=99, benchmark_price_cents_per_bbl=20000, receipt_id="RCPT-2")
        res = rebuild_ledger_from_transactions([real, fcst], cutoff_utc="2026-06-30T23:59:59Z")
        self.assertTrue(res["reconciled"])
        self.assertEqual(res["settled_total_cents"], 100000)
        self.assertEqual(res["forecast_total_cents"], 1980000)
        self.assertEqual(len(res["active_realized_transactions"]), 1)
        self.assertEqual(len(res["active_forecast_transactions"]), 1)


class TestJ26V05V06AndExport(unittest.TestCase):
    def test_v05_tolerance_and_batch_scenarios(self) -> None:
        # 1e-9 * max(1.0, throughput_kg) boundary
        ok = check_control_volume_balance(1000.0, 999.999999, 0.0, 0.0, throughput_kg=1000.0)
        self.assertTrue(ok["balanced"])
        bad = check_control_volume_balance(1000.0, 999.999998, 0.0, 0.0, throughput_kg=1000.0)
        self.assertFalse(bad["balanced"])

        init = {"TK-101H": 10000.0, "TK-102": 5000.0, "TK-103": 2000.0}
        # Limited end -> rollback
        lim = apply_paired_transfer_batch(
            init,
            [
                TransferLeg(
                    leg_id="LIM", movement_id="M1", from_node="TK-101H", to_node="TK-102",
                    debit_kg=1000.0, credit_kg=1000.0, transit_delta_kg=0.0, loss_kg=0.0,
                    sulfur_in_wt_pct=1.0, sulfur_out_wt_pct=1.0, destination_capacity_kg=5500.0,
                )
            ],
        )
        self.assertFalse(lim["committed"])
        self.assertEqual(lim["failure_reason"], "DESTINATION_CAPACITY_EXCEEDED")
        self.assertEqual(lim["final_balances_kg"], init)

        # Delayed movement -> in-transit bucket, destination untouched
        delayed = apply_paired_transfer_batch(
            init,
            [
                TransferLeg(
                    leg_id="DEL", movement_id="M2", from_node="TK-101H", to_node="TK-102",
                    debit_kg=1000.0, credit_kg=0.0, transit_delta_kg=1000.0, loss_kg=0.0,
                    sulfur_in_wt_pct=1.0, sulfur_out_wt_pct=1.0, transit_delayed=True,
                )
            ],
        )
        self.assertTrue(delayed["committed"])
        self.assertEqual(delayed["final_balances_kg"]["TK-102"], 5000.0)
        self.assertEqual(delayed["final_balances_kg"]["IN_TRANSIT:M2"], 1000.0)

        # Diverted movement -> credits TK-103
        div = apply_paired_transfer_batch(
            init,
            [
                TransferLeg(
                    leg_id="DIV", movement_id="M3", from_node="TK-101H", to_node="TK-102",
                    debit_kg=500.0, credit_kg=500.0, transit_delta_kg=0.0, loss_kg=0.0,
                    sulfur_in_wt_pct=1.0, sulfur_out_wt_pct=1.0, diverted_to="TK-103",
                )
            ],
        )
        self.assertTrue(div["committed"])
        self.assertEqual(div["final_balances_kg"]["TK-103"], 2500.0)
        self.assertEqual(len(div["diverted_movements"]), 1)

        # Sulfur change -> rollback
        sulf = apply_paired_transfer_batch(
            init,
            [
                TransferLeg(
                    leg_id="SULF", movement_id="M4", from_node="TK-101H", to_node="TK-102",
                    debit_kg=1000.0, credit_kg=1000.0, transit_delta_kg=0.0, loss_kg=0.0,
                    sulfur_in_wt_pct=1.0, sulfur_out_wt_pct=1.5,
                )
            ],
        )
        self.assertFalse(sulf["committed"])
        self.assertEqual(sulf["failure_reason"], "SULFUR_CONSERVATION_VIOLATION")
        self.assertEqual(sulf["final_balances_kg"], init)

        # Failed second leg -> atomic rollback of leg 1 too
        fail2 = apply_paired_transfer_batch(
            init,
            [
                TransferLeg(
                    leg_id="L1", movement_id="M5A", from_node="TK-101H", to_node="TK-102",
                    debit_kg=1000.0, credit_kg=1000.0, transit_delta_kg=0.0, loss_kg=0.0,
                    sulfur_in_wt_pct=1.0, sulfur_out_wt_pct=1.0,
                ),
                TransferLeg(
                    leg_id="L2", movement_id="M5B", from_node="TK-101H", to_node="TK-102",
                    debit_kg=500.0, credit_kg=500.0, transit_delta_kg=0.0, loss_kg=0.0,
                    sulfur_in_wt_pct=1.0, sulfur_out_wt_pct=1.0, force_failure="SECOND_LEG_CRASH",
                ),
            ],
        )
        self.assertFalse(fail2["committed"])
        self.assertEqual(fail2["failed_leg_id"], "L2")
        self.assertEqual(fail2["rolled_back_legs"], ["L1", "L2"])
        self.assertEqual(fail2["final_balances_kg"], init)

    def test_v05_self_transfer_negative_transit_and_sulfur_bypass(self) -> None:
        from unittest.mock import patch
        import evaluations.j26_june_ledger as ledger_mod

        # Finding 2: check_control_volume_balance delegates to check_paired_transfer_tolerance
        with patch.object(
            ledger_mod,
            "check_paired_transfer_tolerance",
            wraps=ledger_mod.check_paired_transfer_tolerance,
        ) as spy:
            res = ledger_mod.check_control_volume_balance(1000.0, 1000.0, 0.0, 0.0)
            self.assertTrue(res["balanced"])
            self.assertEqual(spy.call_count, 1)

        init = {"TK-101H": 10000.0, "TK-102": 5000.0}
        # Finding 3: self-transfer conserves mass (no +500 kg phantom gain)
        self_ok = apply_paired_transfer_batch(
            init,
            [
                TransferLeg(
                    leg_id="SELF-1", movement_id="MS1", from_node="TK-101H", to_node="TK-102",
                    debit_kg=500.0, credit_kg=500.0, transit_delta_kg=0.0, loss_kg=0.0,
                    sulfur_in_wt_pct=1.0, sulfur_out_wt_pct=1.0, diverted_to="TK-101H",
                )
            ],
        )
        self.assertTrue(self_ok["committed"])
        self.assertEqual(self_ok["final_balances_kg"]["TK-101H"], 10000.0)

        # Finding 3: self-transfer with loss preserves exact loss
        self_loss = apply_paired_transfer_batch(
            init,
            [
                TransferLeg(
                    leg_id="SELF-2", movement_id="MS2", from_node="TK-101H", to_node="TK-102",
                    debit_kg=500.0, credit_kg=450.0, transit_delta_kg=0.0, loss_kg=50.0,
                    sulfur_in_wt_pct=1.0, sulfur_out_wt_pct=1.0, diverted_to="TK-101H",
                )
            ],
        )
        self.assertTrue(self_loss["committed"])
        self.assertEqual(self_loss["final_balances_kg"]["TK-101H"], 9950.0)

        # Finding 4: negative IN_TRANSIT drawdown rejected
        neg_transit = apply_paired_transfer_batch(
            init,
            [
                TransferLeg(
                    leg_id="NT-1", movement_id="MT1", from_node="TK-101H", to_node="TK-102",
                    debit_kg=0.0, credit_kg=1000.0, transit_delta_kg=-1000.0, loss_kg=0.0,
                    sulfur_in_wt_pct=1.0, sulfur_out_wt_pct=1.0,
                )
            ],
        )
        self.assertFalse(neg_transit["committed"])
        self.assertEqual(neg_transit["failure_reason"], "NEGATIVE_IN_TRANSIT_BALANCE")
        self.assertEqual(neg_transit["final_balances_kg"], init)

        # Finding 4: sulfur bypass via negative transit_delta fails sulfur closure
        sulfur_bypass = apply_paired_transfer_batch(
            {**init, "IN_TRANSIT:MT2": 1000.0},
            [
                TransferLeg(
                    leg_id="SB-1", movement_id="MT2", from_node="TK-101H", to_node="TK-102",
                    debit_kg=0.0, credit_kg=1000.0, transit_delta_kg=-1000.0, loss_kg=0.0,
                    sulfur_in_wt_pct=0.0, sulfur_out_wt_pct=50.0,
                )
            ],
        )
        self.assertFalse(sulfur_bypass["committed"])
        self.assertEqual(sulfur_bypass["failure_reason"], "SULFUR_CONSERVATION_VIOLATION")

        # Finding 4: valid transit release commits cleanly
        release_ok = apply_paired_transfer_batch(
            {**init, "IN_TRANSIT:MT3": 1000.0},
            [
                TransferLeg(
                    leg_id="TR-OK", movement_id="MT3", from_node="TK-101H", to_node="TK-102",
                    debit_kg=0.0, credit_kg=1000.0, transit_delta_kg=-1000.0, loss_kg=0.0,
                    sulfur_in_wt_pct=1.45, sulfur_out_wt_pct=1.45,
                )
            ],
        )
        self.assertTrue(release_ok["committed"])
        self.assertEqual(release_ok["final_balances_kg"]["IN_TRANSIT:MT3"], 0.0)
        self.assertEqual(release_ok["final_balances_kg"]["TK-102"], 6000.0)

        # Round-2 Finding 3: physical endpoints cannot alias reserved IN_TRANSIT: prefix
        for kwargs in (
            {"from_node": "IN_TRANSIT:M1"},
            {"to_node": "IN_TRANSIT:M1"},
            {"diverted_to": "IN_TRANSIT:M1"},
            {"diverted_to": " IN_TRANSIT:M1"},
        ):
            base = dict(
                leg_id="ALIAS", movement_id="M1", from_node="TK-101H", to_node="TK-102",
                debit_kg=100.0, credit_kg=100.0, transit_delta_kg=0.0, loss_kg=0.0,
                sulfur_in_wt_pct=1.0, sulfur_out_wt_pct=1.0,
            )
            base.update(kwargs)
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                TransferLeg(**base)

    def test_v06_lazy_lp_and_backcast_check(self) -> None:
        v06 = run_j26_v06_ledger_check()
        self.assertTrue(v06["zero_infeasible_recommended"])
        self.assertTrue(v06["calibration_separated"])
        self.assertTrue(v06["currency_reconciled_exact_cents"])
        self.assertEqual(v06["cent_identity_residual"], 0)
        self.assertEqual(v06["cases"]["36k_under_30k"]["lp_status"], "INFEASIBLE")
        self.assertEqual(v06["cases"]["h2cont_75_edge"]["forced_26k_lp_status"], "INFEASIBLE")
        self.assertFalse(v06["cases"]["h2cont_75_edge"]["wp1_closed_loop_feasible"])
        self.assertFalse(v06["cases"]["summer_chevron_rvp_780"]["wp1_closed_loop_feasible"])
        self.assertTrue(v06["cases"]["demo_backcast_unchanged_calibration"]["recal_closed_loop_feasible"])
        self.assertEqual(
            v06["cases"]["demo_backcast_unchanged_calibration"]["lp_calibration_effect_cents"],
            -4821712,
        )

    def test_june_2026_export_digest_and_json_safety(self) -> None:
        exp = build_june_2026_ledger_export()
        self.assertTrue(exp["read_only"])
        self.assertEqual(exp["period_anchor"]["period_code"], "M12")
        self.assertEqual(exp["period_anchor"]["period_ym"], "2026-06")
        self.assertEqual(exp["period_anchor"]["calendar_trap_guard"]["m06_actual_ym"], "2025-12")
        self.assertEqual(exp["owner_confirmation_status"], OWNER_STATUS_PENDING)
        self.assertIsNone(exp["transaction_once_rebuild"]["settled_total_cents"])
        self.assertFalse(exp["transaction_once_rebuild"]["reconciled"])
        self.assertTrue(exp["passing_control"]["v05_committed"])
        self.assertTrue(exp["passing_control"]["v05_second_leg_rolled_back"])
        self.assertTrue(exp["passing_control"]["v06_zero_infeasible_recommended"])
        self.assertTrue(exp["passing_control"]["v06_currency_reconciled_exact_cents"])
        self.assertRegex(exp["checked_revision"], r"^[0-9a-f]{40}$")
        self.assertEqual(exp["scenario_anchors"]["M12"]["artifacts"], ["ART-M12-07-VOTRK"])

        # Canonical Scenario B S2-M1 timeline: rev 1 (no REL-S2-P1) delivered 08:10Z, rev 2 (REL-S2-L2) recorded 13:05Z delivered 13:15Z.
        d01_by_rev = {(r["movement_id"], r["revision"]): r for r in exp["d01_movements"]}
        self.assertEqual(d01_by_rev[("S2-M1", 1)]["delivered_at_utc"], "2026-06-15T08:10:00Z")
        self.assertEqual(d01_by_rev[("S2-M1", 1)]["sample_id"], "S2-SMP-1")
        self.assertIsNone(d01_by_rev[("S2-M1", 1)]["release_id"])
        self.assertEqual(d01_by_rev[("S2-M1", 2)]["recorded_at_utc"], "2026-06-15T13:05:00Z")
        self.assertEqual(d01_by_rev[("S2-M1", 2)]["delivered_at_utc"], "2026-06-15T13:15:00Z")
        self.assertEqual(d01_by_rev[("S2-M1", 2)]["sample_id"], "S2-SMP-2")
        self.assertEqual(d01_by_rev[("S2-M1", 2)]["release_id"], "REL-S2-L2")
        # M12-ADJ-01 published 2026-07-01T15:00:00Z matches ART-M12-07-VOTRK (MONTH_M12_CLOSE).
        self.assertEqual(d01_by_rev[("M12-ADJ-01", 1)]["release_id"], "ART-M12-07-VOTRK")
        self.assertEqual(d01_by_rev[("M12-ADJ-01", 1)]["published_at_utc"], "2026-07-01T15:00:00Z")

        # Cutoff at 08:30Z must leak zero post-cutoff IDs, themes, or V06 results anywhere in JSON.
        early_exp = build_june_2026_ledger_export(cutoff_utc="2026-06-15T08:30:00Z")
        early_json = json.dumps(early_exp, allow_nan=False)
        for forbidden in (
            "REL-S2-P1",
            "REL-S2-L2",
            "S2-SMP-2",
            "M12-ADJ-01",
            "M12-MV-ULSD-01",
            "INV-M12-ULSD-01",
            "FCST-M12-H2CONT-01",
            "ART-SCNA-09-MEMO",
            "ART-M12-07-VOTRK",
            "LOT-44 hold",
            "h2cont",
            "backcast",
            "10729439",
            "-4821712",
        ):
            self.assertNotIn(forbidden, early_json)
        self.assertIsNone(early_exp["v06_checks"])
        self.assertIsNone(early_exp["passing_control"]["v06_zero_infeasible_recommended"])
        self.assertIsNone(early_exp["scenario_anchors"]["SCN-A"]["event_date"])
        self.assertTrue(early_exp["transaction_once_rebuild"]["reconciled"])
        self.assertEqual(len(early_exp["d01_movements"]), 1)
        self.assertIsNone(early_exp["d01_movements"][0]["release_id"])
        self.assertEqual(early_exp["d07_commercial_joins"], [])
        self.assertEqual(len(early_exp["movement_commercial_joins"]), 1)
        early_join = early_exp["movement_commercial_joins"][0]
        self.assertEqual(early_join["movement_id"], "S2-M1")
        self.assertEqual(early_join["join_status"], "INTERNAL_RECEIPT_NO_D07_INVOICE")
        self.assertEqual(early_join["d01_revisions"], [1])
        self.assertEqual(early_join["d01_release_ids"], [None])
        self.assertIsNone(early_join["eligible_stock_id"])
        self.assertIsNone(early_join["posting_revision"])
        self.assertIsNone(early_join["invoice_id"])
        self.assertIsNone(early_join["settlement_id"])
        self.assertIn("visible at this cutoff", early_join["join_note"])
        self.assertEqual(early_exp["passing_control"]["id"], "S2-M1-R1")
        self.assertIsNone(early_exp["first_failing_example"])

        # Shared cutoff predicate matches rebuild inside [delivered_at_utc, indexed_at_utc) windows.
        for ts, expected_d01_n, expected_d07_n in (
            ("2026-06-15T08:10:00Z", 0, 0),
            ("2026-06-15T13:15:00Z", 2, 0),
            ("2026-06-16T02:20:00Z", 3, 1),
        ):
            with self.subTest(cutoff=ts):
                snap = build_june_2026_ledger_export(cutoff_utc=ts)
                self.assertEqual(len(snap["d01_movements"]), expected_d01_n)
                self.assertEqual(len(snap["d07_commercial_joins"]), expected_d07_n)
                self.assertEqual(snap["transaction_once_rebuild"]["delayed_postings"], [])

        # June 15 14:41Z and June 16 02:20Z must not leak D+7 backcast (2026-06-22T15:00:00Z) or M12 close theme (2026-07-01T15:00:00Z).
        for mid_ts in ("2026-06-15T14:41:00Z", "2026-06-16T02:20:00Z"):
            with self.subTest(mid_cutoff=mid_ts):
                mid_exp = build_june_2026_ledger_export(cutoff_utc=mid_ts)
                mid_json = json.dumps(mid_exp, allow_nan=False)
                self.assertIsNone(mid_exp["v06_checks"])
                self.assertEqual(mid_exp["period_anchor"]["theme"], "June 2026 (M12)")
                self.assertEqual(mid_exp["passing_control"]["id"], "S2-M1-R2")
                mid_joins = {(j["movement_id"], j["branch_id"]): j for j in mid_exp["movement_commercial_joins"]}
                self.assertIsNone(mid_joins[("M12-MV-ULSD-01", "ops-2026-06")]["eligible_stock_id"])
                self.assertIsNone(mid_joins[("M12-MV-ULSD-01", "ops-2026-06")]["posting_revision"])
                self.assertIn("visible at this cutoff", mid_joins[("M12-MV-ULSD-01", "ops-2026-06")]["join_note"])
                self.assertNotIn("source repo", mid_joins[("M12-MV-ULSD-01", "ops-2026-06")]["join_note"])
                for forbidden_mid in ("backcast", "-4821712", "10729439"):
                    self.assertNotIn(forbidden_mid, mid_json.lower())
        # June 22 15:00:59Z stays withheld (60s indexing lag); 15:01:00Z unlocks V06 D+7 backcast.
        jun22_pre = build_june_2026_ledger_export(cutoff_utc="2026-06-22T15:00:59Z")
        self.assertIsNone(jun22_pre["v06_checks"])
        jun22_exp = build_june_2026_ledger_export(cutoff_utc="2026-06-22T15:01:00Z")
        self.assertIsNotNone(jun22_exp["v06_checks"])
        self.assertEqual(jun22_exp["period_anchor"]["theme"], "June 2026 (M12)")
        # July 1 15:05:59Z still hides M12 close theme until M12-ADJ-01 is indexed at 15:06:00Z.
        jul1_pre = build_june_2026_ledger_export(cutoff_utc="2026-07-01T15:05:59Z")
        self.assertEqual(jul1_pre["period_anchor"]["theme"], "June 2026 (M12)")
        jul1_post = build_june_2026_ledger_export(cutoff_utc="2026-07-01T15:06:00Z")
        self.assertIn("fiscal year backcast", jul1_post["period_anchor"]["theme"].lower())

        # June 30 cutoff excludes M12-ADJ-01, ART-M12-07-VOTRK, and fiscal-year close theme everywhere; pre-June-1 hides D08/V05/V06/dates.
        june30_exp = build_june_2026_ledger_export(cutoff_utc="2026-06-30T23:59:59Z")
        june30_json = json.dumps(june30_exp, allow_nan=False)
        self.assertNotIn("M12-ADJ-01", june30_json)
        self.assertNotIn("ART-M12-07-VOTRK", june30_json)
        self.assertEqual(june30_exp["period_anchor"]["theme"], "June 2026 (M12)")
        self.assertNotIn("fiscal year backcast", june30_json.lower())
        pre_d08 = build_june_2026_ledger_export(cutoff_utc="2026-05-31T23:59:59Z")
        pre_json = json.dumps(pre_d08, allow_nan=False)
        self.assertEqual(pre_d08["d08_utility_cost_factors"], [])
        self.assertEqual(pre_d08["movement_commercial_joins"], [])
        self.assertEqual(pre_d08["passing_control"]["id"], "NONE_VISIBLE_AT_CUTOFF")
        self.assertIsNone(pre_d08["v05_checks"])
        self.assertIsNone(pre_d08["v06_checks"])
        for forbidden_pre in ("S2-M1", "2026-06-15", "TK-101H", "69170.84", "LOT-44", "h2cont"):
            self.assertNotIn(forbidden_pre, pre_json)

        # V05 passing control matches EQ-01 mass (500 bbl @ SG 0.871 = 69,170.84 kg) into TK-101H.
        pb = exp["v05_checks"]["passing_batch"]
        leg_chk = pb["leg_checks"][0]
        self.assertEqual(leg_chk["leg_id"], "LEG-S2-M1")
        self.assertEqual(leg_chk["destination"], "TK-101H")
        self.assertAlmostEqual(pb["final_balances_kg"]["TK-101H"], 50000.0 + 69170.84, places=2)
        self.assertAlmostEqual(pb["final_balances_kg"]["OFFSITE_CRUDE_RECEIPT"], 100000.0 - 69170.84, places=2)

        # Every visible D01 physical (movement_id, branch_id) has a matching row in
        # movement_commercial_joins, and passing_control pairs only a realized movement
        # with its own invoice (no cross-wiring).
        join_keys = [(j["movement_id"], j["branch_id"]) for j in exp["movement_commercial_joins"]]
        self.assertEqual(len(join_keys), len(set(join_keys)))
        joins_by_mv = {(j["movement_id"], j["branch_id"]): j for j in exp["movement_commercial_joins"]}
        self.assertEqual(
            set(joins_by_mv.keys()),
            {(r["movement_id"], r["branch_id"]) for r in exp["d01_movements"]},
        )
        self.assertEqual(exp["passing_control"]["id"], "M12-MV-ULSD-01-R1+INV-M12-ULSD-01")
        self.assertNotIn("S2-M1-R2+INV-M12-ULSD-01", exp["passing_control"]["id"])

        mv_ulsd = joins_by_mv[("M12-MV-ULSD-01", "ops-2026-06")]
        self.assertEqual(mv_ulsd["join_status"], "JOINED_D07")
        self.assertEqual(mv_ulsd["eligible_stock_id"], "TK-301")
        self.assertEqual(mv_ulsd["posting_revision"], 1)
        self.assertEqual(mv_ulsd["invoice_id"], "INV-M12-ULSD-01")
        self.assertEqual(mv_ulsd["settlement_id"], "SETTLE-M12-01")
        self.assertEqual(mv_ulsd["d01_revisions"], [1])

        mv_s2 = joins_by_mv[("S2-M1", "scn-b-s2")]
        self.assertEqual(mv_s2["join_status"], "INTERNAL_RECEIPT_NO_D07_INVOICE")
        self.assertEqual(mv_s2["d01_lot_ids"], ["LOT-44"])
        self.assertIsNone(mv_s2["eligible_stock_id"])
        self.assertIsNone(mv_s2["posting_revision"])
        self.assertEqual(mv_s2["d01_revisions"], [1, 2])
        self.assertEqual(mv_s2["d01_release_ids"], [None, "REL-S2-L2"])
        self.assertIsNone(mv_s2["invoice_id"])
        self.assertIsNone(mv_s2["settlement_id"])

        mv_adj = joins_by_mv[("M12-ADJ-01", "ops-2026-06")]
        self.assertEqual(mv_adj["join_status"], "UNMATCHED_NO_D07_COMMERCIAL_RECORD")
        self.assertEqual(mv_adj["d01_lot_ids"], ["LOT-M12-UNPRICED"])
        self.assertIsNone(mv_adj["eligible_stock_id"])
        self.assertIsNone(mv_adj["posting_revision"])
        self.assertEqual(mv_adj["d01_revisions"], [1])
        self.assertIsNone(mv_adj["invoice_id"])
        self.assertIsNone(mv_adj["settlement_id"])

        # Positive control: valid same-branch causal D07 -> D01 join reconciles.
        d01_ok = _sample_d01(movement_id="MV-OK", branch_id="ops-2026-06", delivered_at_utc="2026-06-15T10:00:00Z", indexed_at_utc="2026-06-15T10:01:00Z")
        d07_ok = _sample_d07(movement_id="MV-OK", branch_id="ops-2026-06", delivered_at_utc="2026-06-16T02:20:00Z", indexed_at_utc="2026-06-16T02:21:00Z")
        ok_reb = rebuild_ledger_from_transactions(
            [d01_ok, d07_ok],
            cutoff_utc="2026-07-02T23:59:59Z",
            expected_receipt_ids={d01_ok.receipt_id, d07_ok.receipt_id},
        )
        self.assertTrue(ok_reb["reconciled"])
        self.assertIsNotNone(ok_reb["settled_total_cents"])
        d01_ok_cents = d01_ok.quantity_num * d01_ok.unit_cost_cents

        # Negative controls: unknown, cross-branch, future D01 -> quarantined by (invoice_id, revision) and excluded from subtotal.
        # Valid forecast alongside an invalid-join realized D07 keeps its valid forecast_total_cents (outcome isolation).
        fcst_ok = _sample_d07(nomination_id="FCST-OK", invoice_id="INV-FCST-OK", receipt_id="R-FOK", outcome_kind="FORECAST_PROBABILITY", movement_id=None, quantity_num=10, benchmark_price_cents_per_bbl=10000)
        for label, d07_bad in (
            ("unknown", _sample_d07(nomination_id="NOM-BAD-1", invoice_id="INV-BAD-1", receipt_id="R-B1", movement_id="UNKNOWN-MOVEMENT")),
            ("cross_branch", _sample_d07(nomination_id="NOM-BAD-2", invoice_id="INV-BAD-2", receipt_id="R-B2", movement_id="MV-OK", branch_id="other-branch")),
            ("future_d01", _sample_d07(nomination_id="NOM-BAD-3", invoice_id="INV-BAD-3", receipt_id="R-B3", movement_id="MV-OK", branch_id="ops-2026-06", recorded_at_utc="2026-06-15T09:00:00Z", published_at_utc="2026-06-15T09:10:00Z", delivered_at_utc="2026-06-15T09:20:00Z", indexed_at_utc="2026-06-15T09:21:00Z")),
        ):
            with self.subTest(bad_join=label):
                bad_reb = rebuild_ledger_from_transactions(
                    [d01_ok, d07_bad, fcst_ok],
                    cutoff_utc="2026-07-02T23:59:59Z",
                    expected_receipt_ids={d01_ok.receipt_id, d07_bad.receipt_id, fcst_ok.receipt_id},
                )
                self.assertFalse(bad_reb["reconciled"])
                self.assertIsNone(bad_reb["settled_total_cents"])
                self.assertTrue(any(i.startswith("INVALID_MOVEMENT_JOIN:") for i in bad_reb["issues"]))
                self.assertNotIn(
                    (d07_bad.invoice_id, d07_bad.posting_revision),
                    {(r["source_id"], r["revision"]) for r in bad_reb["active_realized_transactions"]},
                )
                self.assertEqual(bad_reb["known_realized_subtotal_cents"], d01_ok_cents)
                self.assertEqual(bad_reb["forecast_total_cents"], 100000)

        # Phase-order check: D07 joined to a D01 quarantined by missing-parent supersession MUST fail join.
        d01_bad_sup = _sample_d01(
            movement_id="MV-Q",
            revision=2,
            receipt_id="R-MVQ2",
            branch_id="ops-2026-06",
            supersedes_id="MV-Q",
            supersedes_revision=1,
            delivered_at_utc="2026-06-15T10:00:00Z",
            indexed_at_utc="2026-06-15T10:01:00Z",
        )
        d07_to_q = _sample_d07(
            nomination_id="NOM-Q",
            invoice_id="INV-Q",
            receipt_id="R-INVQ",
            movement_id="MV-Q",
            branch_id="ops-2026-06",
            delivered_at_utc="2026-06-16T02:20:00Z",
            indexed_at_utc="2026-06-16T02:21:00Z",
        )
        q_reb = rebuild_ledger_from_transactions(
            [d01_bad_sup, d07_to_q],
            cutoff_utc="2026-07-02T23:59:59Z",
            expected_receipt_ids={d01_bad_sup.receipt_id, d07_to_q.receipt_id},
        )
        self.assertTrue(any(i.startswith("INVALID_MOVEMENT_JOIN:") for i in q_reb["issues"]))
        self.assertEqual(q_reb["active_realized_transactions"], [])
        self.assertEqual(q_reb["known_realized_subtotal_cents"], 0)

        # Invalid-join forecast AND cross-branch-superseded forecast both null forecast_total_cents.
        bad_fcst = _sample_d07(nomination_id="FCST-BAD", invoice_id="INV-FCST-BAD", receipt_id="R-FB", outcome_kind="FORECAST_PROBABILITY", movement_id="UNKNOWN-MOVEMENT")
        fcst_reb = rebuild_ledger_from_transactions(
            [d01_ok, bad_fcst],
            cutoff_utc="2026-07-02T23:59:59Z",
            expected_receipt_ids={d01_ok.receipt_id, bad_fcst.receipt_id},
        )
        self.assertEqual(fcst_reb["active_forecast_transactions"], [])
        self.assertIsNone(fcst_reb["forecast_total_cents"])

        xb_fcst_child = _sample_d07(
            nomination_id="FCST-OK",
            invoice_id="INV-FCST-OK",
            posting_revision=2,
            receipt_id="R-FXB2",
            outcome_kind="FORECAST_PROBABILITY",
            movement_id=None,
            branch_id="other-branch",
            supersedes_id="INV-FCST-OK",
            supersedes_revision=1,
        )
        fxb_reb = rebuild_ledger_from_transactions(
            [d01_ok, fcst_ok, xb_fcst_child],
            cutoff_utc="2026-07-02T23:59:59Z",
            expected_receipt_ids={d01_ok.receipt_id, fcst_ok.receipt_id, xb_fcst_child.receipt_id},
        )
        self.assertTrue(any(i.startswith("INVALID_SUPERSESSION_CROSS_BRANCH:") for i in fxb_reb["issues"]))
        self.assertIsNone(fxb_reb["forecast_total_cents"])

        # Invalid-join child must NOT supersede valid parent; cross-branch supersession is quarantined and excluded.
        bad_child = _sample_d07(nomination_id=d07_ok.nomination_id, invoice_id=d07_ok.invoice_id, posting_revision=2, receipt_id="R-C2", movement_id="BOGUS", branch_id="ops-2026-06", supersedes_id=d07_ok.invoice_id, supersedes_revision=1)
        sup_reb = rebuild_ledger_from_transactions(
            [d01_ok, d07_ok, bad_child],
            cutoff_utc="2026-07-02T23:59:59Z",
            expected_receipt_ids={d01_ok.receipt_id, d07_ok.receipt_id, bad_child.receipt_id},
        )
        self.assertIn((d07_ok.invoice_id, 1), {(r["source_id"], r["revision"]) for r in sup_reb["active_realized_transactions"]})
        self.assertNotIn((bad_child.invoice_id, 2), {(r["source_id"], r["revision"]) for r in sup_reb["active_realized_transactions"]})
        self.assertEqual(sup_reb["superseded_keys"], [])

        xb_child = _sample_d07(nomination_id=d07_ok.nomination_id, invoice_id=d07_ok.invoice_id, posting_revision=2, receipt_id="R-XB2", movement_id=None, branch_id="other-branch", supersedes_id=d07_ok.invoice_id, supersedes_revision=1)
        xb_reb = rebuild_ledger_from_transactions(
            [d01_ok, d07_ok, xb_child],
            cutoff_utc="2026-07-02T23:59:59Z",
            expected_receipt_ids={d01_ok.receipt_id, d07_ok.receipt_id, xb_child.receipt_id},
        )
        self.assertTrue(any(i.startswith("INVALID_SUPERSESSION_CROSS_BRANCH:") for i in xb_reb["issues"]))
        self.assertNotIn((xb_child.invoice_id, 2), {(r["source_id"], r["revision"]) for r in xb_reb["active_realized_transactions"]})
        self.assertEqual(xb_reb["known_realized_subtotal_cents"], d01_ok_cents + d07_ok.quantity_num * d07_ok.benchmark_price_cents_per_bbl)
        self.assertEqual(xb_reb["superseded_keys"], [])

        # Reverse cross-outcome supersession (REALIZED -> FORECAST) fails BOTH settled and forecast totals closed.
        rev_real = _sample_d07(nomination_id="REV-X", invoice_id="INV-REV-X", posting_revision=2, receipt_id="R-REV-R", outcome_kind="REALIZED_OUTCOME", supersedes_id="INV-FCST-REV", supersedes_revision=1, movement_id=None, benchmark_price_cents_per_bbl=10000)
        rev_fcst = _sample_d07(nomination_id="FCST-REV", invoice_id="INV-FCST-REV", posting_revision=1, receipt_id="R-REV-F", outcome_kind="FORECAST_PROBABILITY", movement_id=None, benchmark_price_cents_per_bbl=10000)
        rev_xo = rebuild_ledger_from_transactions(
            [rev_fcst, rev_real],
            cutoff_utc="2026-07-02T23:59:59Z",
            expected_receipt_ids={"R-REV-F", "R-REV-R"},
        )
        self.assertFalse(rev_xo["reconciled"])
        self.assertTrue(any(i.startswith("INVALID_SUPERSESSION_CROSS_OUTCOME:") for i in rev_xo["issues"]))
        self.assertIsNone(rev_xo["settled_total_cents"])
        self.assertIsNone(rev_xo["forecast_total_cents"])

        # Compound fault: cross-outcome supersession with bogus movement_id or missing receipt still nulls BOTH totals (both input orders).
        for bad_mv, exp_rcpts in (("BOGUS", {"R-REV-F", "R-REV-R"}), (None, {"R-REV-F"})):
            rev_real_bad = _sample_d07(nomination_id="REV-X", invoice_id="INV-REV-X", posting_revision=2, receipt_id="R-REV-R", outcome_kind="REALIZED_OUTCOME", supersedes_id="INV-FCST-REV", supersedes_revision=1, movement_id=bad_mv, benchmark_price_cents_per_bbl=10000)
            for seq in ([rev_fcst, rev_real_bad], [rev_real_bad, rev_fcst]):
                xo_bad = rebuild_ledger_from_transactions(seq, cutoff_utc="2026-07-02T23:59:59Z", expected_receipt_ids=exp_rcpts)
                self.assertIsNone(xo_bad["settled_total_cents"])
                self.assertIsNone(xo_bad["forecast_total_cents"])
            fwd_real = _sample_d07(nomination_id="FWD-X", invoice_id="INV-FWD-R", posting_revision=1, receipt_id="R-FWD-R", outcome_kind="REALIZED_OUTCOME", movement_id=None, benchmark_price_cents_per_bbl=10000)
            fwd_fcst_bad = _sample_d07(nomination_id="FWD-F", invoice_id="INV-FWD-F", posting_revision=2, receipt_id="R-FWD-F", outcome_kind="FORECAST_PROBABILITY", supersedes_id="INV-FWD-R", supersedes_revision=1, movement_id=bad_mv, benchmark_price_cents_per_bbl=10000)
            fwd_rcpts = {"R-FWD-R", "R-FWD-F"} if bad_mv == "BOGUS" else {"R-FWD-R"}
            for seq in ([fwd_real, fwd_fcst_bad], [fwd_fcst_bad, fwd_real]):
                xo_fwd = rebuild_ledger_from_transactions(seq, cutoff_utc="2026-07-02T23:59:59Z", expected_receipt_ids=fwd_rcpts)
                self.assertIsNone(xo_fwd["settled_total_cents"])
                self.assertIsNone(xo_fwd["forecast_total_cents"])
        # Delayed cross-outcome child (both directions, both orders) also nulls BOTH totals.
        late_fcst = _sample_d07(nomination_id="FWD-F", invoice_id="INV-FWD-F", posting_revision=2, receipt_id="R-FWD-F", outcome_kind="FORECAST_PROBABILITY", supersedes_id="INV-FWD-R", supersedes_revision=1, movement_id=None, delivered_at_utc="2026-07-05T10:00:00Z", indexed_at_utc="2026-07-05T10:01:00Z", benchmark_price_cents_per_bbl=10000)
        fwd_real_ok = _sample_d07(nomination_id="FWD-X", invoice_id="INV-FWD-R", posting_revision=1, receipt_id="R-FWD-R", outcome_kind="REALIZED_OUTCOME", movement_id=None, benchmark_price_cents_per_bbl=10000)
        for seq in ([fwd_real_ok, late_fcst], [late_fcst, fwd_real_ok]):
            xo_late = rebuild_ledger_from_transactions(seq, cutoff_utc="2026-07-02T23:59:59Z", expected_receipt_ids={"R-FWD-R", "R-FWD-F"})
            self.assertIsNone(xo_late["settled_total_cents"])
            self.assertIsNone(xo_late["forecast_total_cents"])
        late_real = _sample_d07(nomination_id="REV-X", invoice_id="INV-REV-X", posting_revision=2, receipt_id="R-REV-R", outcome_kind="REALIZED_OUTCOME", supersedes_id="INV-FCST-REV", supersedes_revision=1, movement_id="BOGUS", delivered_at_utc="2026-07-05T10:00:00Z", indexed_at_utc="2026-07-05T10:01:00Z", benchmark_price_cents_per_bbl=10000)
        for seq in ([rev_fcst, late_real], [late_real, rev_fcst]):
            xo_late_rev = rebuild_ledger_from_transactions(seq, cutoff_utc="2026-07-02T23:59:59Z", expected_receipt_ids={"R-REV-F"})
            self.assertIsNone(xo_late_rev["settled_total_cents"])
            self.assertIsNone(xo_late_rev["forecast_total_cents"])

        # Cross-outcome DUPLICATE_CONFLICT nulls forecast_total_cents regardless of input order.
        r_real = _sample_d07(nomination_id="DUP-N", invoice_id="INV-DUP", posting_revision=1, receipt_id="R-DUP1", outcome_kind="REALIZED_OUTCOME", movement_id=None, quantity_num=10, benchmark_price_cents_per_bbl=10000)
        r_fcst = _sample_d07(nomination_id="DUP-N", invoice_id="INV-DUP", posting_revision=1, receipt_id="R-DUP1", outcome_kind="FORECAST_PROBABILITY", movement_id=None, quantity_num=10, benchmark_price_cents_per_bbl=10000)
        for ordered in ([r_real, r_fcst, fcst_ok], [r_fcst, r_real, fcst_ok]):
            dup_reb = rebuild_ledger_from_transactions(
                ordered,
                cutoff_utc="2026-07-02T23:59:59Z",
                expected_receipt_ids={"R-DUP1", fcst_ok.receipt_id},
            )
            self.assertIsNone(dup_reb["forecast_total_cents"])

        # Depth-2 forked D01 chain quarantines ancestor GP, forked parent P, and both children so GP never resurrects.
        fk_gp = _sample_d01(movement_id="MV-FK", revision=1, receipt_id="R-FKGP", branch_id="ops-2026-06", recorded_at_utc="2026-06-15T08:50:00Z", published_at_utc="2026-06-15T08:55:00Z", delivered_at_utc="2026-06-15T09:00:00Z", indexed_at_utc="2026-06-15T09:01:00Z")
        fk_p = _sample_d01(movement_id="MV-FK", revision=2, receipt_id="R-FKP", branch_id="ops-2026-06", supersedes_id="MV-FK", supersedes_revision=1, delivered_at_utc="2026-06-15T10:00:00Z", indexed_at_utc="2026-06-15T10:01:00Z")
        fk_a = _sample_d01(movement_id="MV-FK", revision=3, receipt_id="R-FKA", branch_id="ops-2026-06", supersedes_id="MV-FK", supersedes_revision=2, quantity_num=501, delivered_at_utc="2026-06-15T10:02:00Z", indexed_at_utc="2026-06-15T10:03:00Z")
        fk_b = _sample_d01(movement_id="MV-FK", revision=4, receipt_id="R-FKB", branch_id="ops-2026-06", supersedes_id="MV-FK", supersedes_revision=2, quantity_num=502, delivered_at_utc="2026-06-15T10:02:00Z", indexed_at_utc="2026-06-15T10:03:00Z")
        fk_d07 = _sample_d07(nomination_id="NOM-FK", invoice_id="INV-FK", receipt_id="R-FKD", movement_id="MV-FK", branch_id="ops-2026-06", delivered_at_utc="2026-06-16T02:20:00Z", indexed_at_utc="2026-06-16T02:21:00Z")
        fk_reb = rebuild_ledger_from_transactions(
            [fk_gp, fk_p, fk_a, fk_b, fk_d07],
            cutoff_utc="2026-07-02T23:59:59Z",
            expected_receipt_ids={"R-FKGP", "R-FKP", "R-FKA", "R-FKB", "R-FKD"},
        )
        self.assertEqual(fk_reb["superseded_keys"], [])
        self.assertEqual(fk_reb["active_realized_transactions"], [])
        self.assertTrue(any(i.startswith("INVALID_SUPERSESSION_FORK_ANCESTOR:") for i in fk_reb["issues"]))
        self.assertTrue(any(i.startswith("INVALID_MOVEMENT_JOIN:") for i in fk_reb["issues"]))
        fork_diff_revs = {(d["source_id"], d["revision"], d["reason_code"]) for d in fk_reb["provisional_differences"]}
        self.assertIn(("MV-FK", 1, "INVALID_SUPERSESSION_FORK_ANCESTOR"), fork_diff_revs)
        self.assertIn(("MV-FK", 2, "INVALID_SUPERSESSION_FORK"), fork_diff_revs)
        self.assertIn(("MV-FK", 3, "INVALID_SUPERSESSION_FORK"), fork_diff_revs)
        self.assertIn(("MV-FK", 4, "INVALID_SUPERSESSION_FORK"), fork_diff_revs)

        # Active FORECAST_PROBABILITY line with UNKNOWN_COST records ProvisionalDifference without nulling realized total.
        fcst_unk = _sample_d07(nomination_id="FCST-UNK", invoice_id="INV-FCST-UNK", receipt_id="R-FUNK", outcome_kind="FORECAST_PROBABILITY", movement_id=None, benchmark_price_cents_per_bbl=None)
        funk_reb = rebuild_ledger_from_transactions(
            [d01_ok, fcst_unk],
            cutoff_utc="2026-07-02T23:59:59Z",
            expected_receipt_ids={d01_ok.receipt_id, fcst_unk.receipt_id},
        )
        self.assertFalse(funk_reb["reconciled"])
        self.assertEqual(funk_reb["status"], "FAIL_CLOSED")
        self.assertIsNone(funk_reb["forecast_total_cents"])
        self.assertEqual(funk_reb["settled_total_cents"], d01_ok_cents)
        self.assertTrue(any(i.startswith("UNKNOWN_COST_FORECAST:") for i in funk_reb["issues"]))
        self.assertTrue(any(d["reason_code"] == "UNKNOWN_COST_FORECAST" for d in funk_reb["provisional_differences"]))

        # Forecast-only missing-receipt exception fails closed and nulls forecast_total_cents without nulling realized total.
        fcst_miss = _sample_d07(nomination_id="FCST-MISS", invoice_id="INV-FCST-MISS", receipt_id="R-MISSING", outcome_kind="FORECAST_PROBABILITY", movement_id=None, benchmark_price_cents_per_bbl=10000)
        fmiss_reb = rebuild_ledger_from_transactions(
            [d01_ok, fcst_miss],
            cutoff_utc="2026-07-02T23:59:59Z",
            expected_receipt_ids={d01_ok.receipt_id},
        )
        self.assertFalse(fmiss_reb["reconciled"])
        self.assertIsNone(fmiss_reb["forecast_total_cents"])
        self.assertEqual(fmiss_reb["settled_total_cents"], d01_ok_cents)
        self.assertTrue(any(d["reason_code"] == "MISSING_RECEIPT" for d in fmiss_reb["provisional_differences"]))

        # Override leaves checked_revision_dirty=None unless explicitly attested; dirty without SHA or invalid type rejected.
        from unittest.mock import patch
        import subprocess
        override_exp = build_june_2026_ledger_export(checked_revision="a" * 40)
        self.assertIsNone(override_exp["checked_revision_dirty"])
        self.assertTrue(build_june_2026_ledger_export(checked_revision="a" * 40, checked_revision_dirty=True)["checked_revision_dirty"])
        self.assertFalse(build_june_2026_ledger_export(checked_revision="a" * 40, checked_revision_dirty=False)["checked_revision_dirty"])
        with self.assertRaises(ValueError):
            build_june_2026_ledger_export(checked_revision="a" * 40, checked_revision_dirty="yes")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            build_june_2026_ledger_export(checked_revision_dirty=True)
        with self.assertRaises(ValueError):
            build_june_2026_ledger_export(checked_revision_dirty="yes")  # type: ignore[arg-type]
        self.assertIsInstance(exp["checked_revision_dirty"], bool)
        with self.assertRaises(ValueError):
            build_june_2026_ledger_export(checked_revision="feat/j26-june-ledger")
        with self.assertRaises(ValueError):
            _sample_d07(movement_id="  ")
        with patch("subprocess.check_output", side_effect=[("b" * 40) + "\n", " M dirty.py\n"]):
            dirty_exp = build_june_2026_ledger_export()
            self.assertTrue(dirty_exp["checked_revision_dirty"])
        with patch("subprocess.check_output", side_effect=[("c" * 40) + "\n", ""]):
            clean_exp = build_june_2026_ledger_export()
            self.assertFalse(clean_exp["checked_revision_dirty"])
        with patch("subprocess.check_output", side_effect=subprocess.SubprocessError("no git")):
            with self.assertRaises(RuntimeError):
                build_june_2026_ledger_export()

        digest = exp["export_sha256"]
        copy = dict(exp)
        copy.pop("export_sha256")
        self.assertEqual(digest, canonical_json_sha256(copy))
        # Strict JSON serializability (allow_nan=False).
        json.dumps(exp, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
