"""Comprehensive tests for J29 (#148): customer delivery and corrected settlement."""
from __future__ import annotations

import copy
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from evaluations.j29_customer_delivery import (
    APPROVAL_STATUS,
    BRANCH_ID,
    CLASSIFICATION,
    CUSTOMER_ID,
    LOT_ID,
    ORDER_ID,
    OWNER_PENDING,
    PERIOD_YM,
    REQUIRED_BASIS,
    REQUIRED_CURRENCY,
    SITE_ID,
    TERMINAL_ID,
    WORLD_ID,
    build_j29_delivery_source,
    build_j29_evidence_package,
    check_cumulative_release_draw,
    check_decision_view_immutability,
    check_duplicate_charge_guard,
    check_unit_scope,
    compare_before_after_replacement,
    encode_canonical_ascii,
    reconcile_split_delivery_cents,
    replay_j29_delivery,
    run_j29_r01_r05_controls,
    run_j29_r11_t30_recovery_check,
    run_j29_t58_t60_checks,
    run_j29_v05_paired_transfer_check,
    validate_r01_r05_bundle,
)

ORACLE_PATH = Path(
    "/Users/hamidadesokan/Dropbox/1_PROJECTS/downstream-backcasting/verification/oracle.py"
)


def _load_external_oracle():
    if not ORACLE_PATH.exists():
        return None
    try:
        import z3  # noqa: F401
    except ImportError:
        return None
    spec = importlib.util.spec_from_file_location("downstream_backcasting_oracle", ORACLE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _has_recovery_deps() -> bool:
    return all(
        importlib.util.find_spec(pkg) is not None for pkg in ("deltalake", "duckdb", "pyarrow")
    )


class TestJ29CanonicalAndOracleParity(unittest.TestCase):
    def test_deterministic_canonical_ascii_and_distinct_ids(self):
        s1 = build_j29_delivery_source()
        s2 = build_j29_delivery_source()
        raw1 = encode_canonical_ascii(s1)
        raw2 = encode_canonical_ascii(s2)
        self.assertEqual(raw1, raw2)
        raw1.decode("ascii")
        self.assertEqual(s1["scope"]["world"], WORLD_ID)
        self.assertEqual(s1["scope"]["branch"], BRANCH_ID)
        self.assertEqual(s1["scope"]["period"], PERIOD_YM)
        self.assertEqual(s1["scope"]["order"], ORDER_ID)
        self.assertEqual(s1["scope"]["customer"], CUSTOMER_ID)
        self.assertEqual(s1["scope"]["terminal"], TERMINAL_ID)
        self.assertEqual(s1["scope"]["site"], SITE_ID)
        self.assertEqual(s1["scope"]["classification"], CLASSIFICATION)
        self.assertNotEqual(s1["scope"]["period"], "2026-09")
        self.assertNotEqual(s1["rack"]["lot"], "LOT-44")
        self.assertEqual(s1["rack"]["lot"], LOT_ID)
        for forbidden in ("signature", "signer_name", "custodian", "approved_by", "access_grant_id"):
            self.assertNotIn(forbidden, s1["scope"])
            self.assertNotIn(forbidden, s1)

    def test_oracle_replay_parity_unchanged(self):
        raw = encode_canonical_ascii(build_j29_delivery_source())
        local = replay_j29_delivery(raw)
        self.assertEqual(local["net_cents"], 4_200_000)
        self.assertEqual(local["contribution_cents"], 550_500)
        self.assertEqual(local["books"]["issued"]["revenue_cents"], 4_300_000)
        self.assertEqual(local["books"]["issued"]["contribution_cents"], 650_500)
        self.assertEqual(local["books"]["corrected"]["revenue_cents"], 4_200_000)
        self.assertEqual(local["books"]["corrected"]["receivable_cents"], 4_200_000)
        self.assertEqual(local["books"]["paid"]["cash_cents"], 4_200_000)
        self.assertEqual(local["books"]["paid"]["receivable_cents"], 0)

        oracle = _load_external_oracle()
        if oracle is None:
            self.skipTest("downstream-backcasting oracle.py or z3 not available in this env")
        ext = oracle.replay(raw)
        self.assertEqual(ext["mass_kg_fraction"], local["mass_kg_fraction"])
        self.assertEqual(ext["net_cents"], local["net_cents"])
        self.assertEqual(ext["contribution_cents"], local["contribution_cents"])
        self.assertEqual(ext["books"], local["books"])
        self.assertGreater(ext["minimum_late_seconds"], 0)
        self.assertEqual(ext["minimum_late_seconds"], 1800)


class TestJ29NegativeControls(unittest.TestCase):
    def setUp(self):
        self.source = build_j29_delivery_source()

    def _assert_rejected(self, mutated):
        with self.assertRaises(ValueError):
            replay_j29_delivery(encode_canonical_ascii(mutated))

    def test_unit_scope_rejections(self):
        for bad in (
            None,
            "not-a-dict",
            {"basis": "kg", "currency": REQUIRED_CURRENCY},
            {"basis": "bbl", "currency": REQUIRED_CURRENCY},
            {"basis": "NET_STD_BBL_60F", "currency": REQUIRED_CURRENCY},
            {"basis": REQUIRED_BASIS + " ", "currency": REQUIRED_CURRENCY},
            {"basis": REQUIRED_BASIS, "currency": "USD"},
            {"basis": REQUIRED_BASIS, "currency": "EUR"},
            {"basis": REQUIRED_BASIS, "currency": None},
            {"basis": REQUIRED_BASIS, "currency": REQUIRED_CURRENCY + " "},
        ):
            ok, reasons = check_unit_scope(bad)
            self.assertFalse(ok)
            self.assertTrue(reasons)

        bad_basis = copy.deepcopy(self.source)
        bad_basis["scope"]["basis"] = "kg"
        self._assert_rejected(bad_basis)

        bad_curr = copy.deepcopy(self.source)
        bad_curr["scope"]["currency"] = "USD"
        self._assert_rejected(bad_curr)

    def test_non_chicago_timestamp_rejected(self):
        mutated = copy.deepcopy(self.source)
        mutated["invoice"]["at"] = "2026-06-15T19:00:00Z"
        mutated["invoice"]["recorded"] = "2026-06-15T19:00:00Z"
        mutated["invoice"]["delivered"] = "2026-06-15T19:00:00Z"
        self._assert_rejected(mutated)

    def test_missing_allocation_rejected(self):
        mutated = copy.deepcopy(self.source)
        mutated["invoice"]["allocations"].pop()
        self._assert_rejected(mutated)

    def test_duplicate_posting_rejected(self):
        mutated = copy.deepcopy(self.source)
        mutated["postings"].append(dict(mutated["postings"][0]))
        self._assert_rejected(mutated)

    def test_bad_credit_date_rejected(self):
        mutated = copy.deepcopy(self.source)
        mutated["credit"]["effective"] = "2026-06-14T12:00:00-05:00"
        self._assert_rejected(mutated)

    def test_replacement_cannot_replenish_used_entitlement(self):
        # 200 already used under cap 220; replacement sets cumulative cap to 399 (< 400).
        allowed, after, new_used, left = check_cumulative_release_draw(
            opening_bbl=1200,
            heel_bbl=80,
            stock_bbl=1000,
            used_bbl=200,
            old_cap_bbl=220,
            new_cap_bbl=399,
            request_bbl=200,
        )
        self.assertFalse(allowed)
        self.assertEqual(after, 1000)
        self.assertEqual(new_used, 200)
        self.assertEqual(left, 199)

        mutated = copy.deepcopy(self.source)
        mutated["grants"][1]["cumulative_bbl"] = 399
        self._assert_rejected(mutated)

    def test_freight_offset_does_not_hide_waiting_charge(self):
        mutated = copy.deepcopy(self.source)
        mutated["receipts"][1]["freight_cents"] = 30_500
        mutated["receipts"][1]["waiting_cents"] = 19_000
        self.assertEqual(
            mutated["receipts"][1]["freight_cents"] + mutated["receipts"][1]["waiting_cents"],
            self.source["receipts"][1]["freight_cents"] + self.source["receipts"][1]["waiting_cents"],
        )
        self.assertNotEqual(
            mutated["receipts"][1]["waiting_cents"],
            self.source["receipts"][1]["waiting_cents"],
        )
        # Reconcile keeps freight_base and waiting separate.
        rec_orig = reconcile_split_delivery_cents(200, 200, 10_500, 10_750, 8_900, 40_000, 0, 40_000, 9_500)
        rec_off = reconcile_split_delivery_cents(200, 200, 10_500, 10_750, 8_900, 40_000, 0, 30_500, 19_000)
        self.assertEqual(rec_orig["transport_total_cents"], rec_off["transport_total_cents"])
        self.assertNotEqual(rec_orig["waiting_cents"], rec_off["waiting_cents"])

    def test_duplicate_charge_guard_rejects_duplicate_receipt_charge_and_bad_shape(self):
        self.assertTrue(
            check_duplicate_charge_guard(
                [
                    {"receipt_id": "POD-2901-1", "charge_type": "freight_base", "cents": 40_000},
                    {"receipt_id": "POD-2901-1", "charge_type": "waiting", "cents": 0},
                ]
            )
        )
        with self.assertRaises(ValueError):
            check_duplicate_charge_guard(
                [
                    {"receipt_id": "POD-2901-2", "charge_type": "waiting", "cents": 9_500},
                    {"receipt_id": "POD-2901-2", "charge_type": "waiting", "cents": 9_500},
                ]
            )
        with self.assertRaises(ValueError):
            check_duplicate_charge_guard(
                [
                    {"source": "S1", "debit": "a", "credit": "b", "receipt_id": "R1", "charge_type": "waiting"},
                    {"source": "S2", "debit": "c", "credit": "d", "receipt_id": "R1", "charge_type": "waiting"},
                ]
            )
        with self.assertRaises(ValueError):
            check_duplicate_charge_guard([{"unknown": 1}])

    def test_strict_bool_huge_int_and_non_mutation_guards(self):
        with self.assertRaises(ValueError):
            check_cumulative_release_draw(True, 0, 1, 0, 1, 1, 1)
        with self.assertRaises(ValueError):
            check_cumulative_release_draw(10**400, 0, 10**400, 0, 10**400, 10**400, 1)
        with self.assertRaises(ValueError):
            reconcile_split_delivery_cents(True, 200, 10_500, 10_750, 8_900, 0, 0, 0, 0)
        with self.assertRaises(ValueError):
            reconcile_split_delivery_cents(200, 200, 10_500, 10_750, 8_900, 10**400, 0, 0, 0)
        with self.assertRaises(ValueError):
            reconcile_split_delivery_cents(200, 200, 10_500, 10_750, 8_900, 0, 0, 0, 0, replacement_qty_bbl=True)
        r03_bad_bool = validate_r01_r05_bundle(
            {
                "basis": REQUIRED_BASIS,
                "currency": REQUIRED_CURRENCY,
                "world": WORLD_ID,
                "branch": BRANCH_ID,
                "period": PERIOD_YM,
                "order": ORDER_ID,
                "lot": LOT_ID,
                "classification": CLASSIFICATION,
            },
            {"a": "0" * 64},
            {"a": "0" * 64},
            grant_ok=1,
            cell_checks=[True],
            model_run_ok=True,
        )
        self.assertFalse(r03_bad_bool["passed"])
        self.assertFalse(r03_bad_bool["checks"]["R03"])
        self.assertIn("R03_GRANT_INVALID", r03_bad_bool["rejections"])

        scope_copy = copy.deepcopy(self.source["scope"])
        check_unit_scope(scope_copy)
        self.assertEqual(scope_copy, self.source["scope"])

        source_before = copy.deepcopy(self.source)
        check_decision_view_immutability(self.source, "2026-06-15T17:00:00-05:00")
        self.assertEqual(self.source, source_before)


class TestJ29ReplacementIsolationAndImmutability(unittest.TestCase):
    def test_before_after_replacement_and_control_line_isolation(self):
        control_line = {"order_id": "ORD-CONTROL-999", "bbl": 150, "contribution_cents": 225_000}
        control_snapshot = copy.deepcopy(control_line)
        comp = compare_before_after_replacement(
            qty_a_bbl=200,
            qty_b_bbl=200,
            agreed_cents_bbl=10_500,
            invoiced_cents_bbl=10_750,
            cost_cents_bbl=8_900,
            freight_a_cents=40_000,
            waiting_a_cents=0,
            freight_b_cents=40_000,
            waiting_b_cents=9_500,
            replacement_qty_bbl=200,
            replacement_extra_cents_bbl=400,
            control_line=control_line,
        )
        self.assertTrue(comp["matches_replacement_cost"])
        self.assertEqual(comp["delta_contribution_cents"], -80_000)
        self.assertEqual(comp["before"]["corrected_contribution_cents"], 550_500)
        self.assertEqual(comp["after"]["corrected_contribution_cents"], 470_500)
        self.assertTrue(comp["control_line_unchanged"])
        self.assertEqual(control_line, control_snapshot)

    def test_issued_decision_view_immutable_after_later_credit(self):
        source = build_j29_delivery_source()
        issued_cutoff = source["positions"][0]["at"]
        corrected_cutoff = source["positions"][1]["at"]
        paid_cutoff = source["positions"][2]["at"]

        v_issued = check_decision_view_immutability(source, issued_cutoff)
        v_corrected = check_decision_view_immutability(source, corrected_cutoff)
        v_paid = check_decision_view_immutability(source, paid_cutoff)

        # Mutating future credit/payment events delivered after issued_cutoff cannot alter issued view.
        altered = copy.deepcopy(source)
        altered["credit"]["amount_cents"] = 250_000
        altered["payment"]["amount_cents"] = 3_950_000
        v_issued_after = check_decision_view_immutability(altered, issued_cutoff)
        self.assertEqual(v_issued, v_issued_after)
        self.assertEqual(v_issued["revenue_cents"], 4_300_000)
        self.assertFalse(v_issued["credit_visible"])
        self.assertTrue(v_corrected["credit_visible"])
        self.assertEqual(v_corrected["revenue_cents"], 4_200_000)
        self.assertTrue(v_paid["payment_visible"])
        self.assertEqual(v_paid["cash_cents"], 4_200_000)
        self.assertEqual(v_paid["receivable_cents"], 0)


class TestJ29HarnessControlsAndRecovery(unittest.TestCase):
    def test_v05_paired_transfers_and_rollback(self):
        res = run_j29_v05_paired_transfer_check()
        self.assertTrue(res["all_ok"], msg=res)
        self.assertTrue(res["passing_batch"]["committed"])
        self.assertTrue(res["mass_closed"])
        self.assertFalse(res["negative_controls"]["atomic_rollback"]["committed"])
        self.assertEqual(
            res["negative_controls"]["over_source"]["failure_reason"],
            "INSUFFICIENT_SOURCE_STOCK",
        )
        self.assertEqual(
            res["negative_controls"]["over_dest"]["failure_reason"],
            "DESTINATION_CAPACITY_EXCEEDED",
        )
        self.assertEqual(
            res["negative_controls"]["sulfur_shift"]["failure_reason"],
            "SULFUR_CONSERVATION_VIOLATION",
        )

    def test_r01_r05_controls(self):
        res = run_j29_r01_r05_controls()
        self.assertTrue(res["all_controls_ok"], msg=res)
        self.assertTrue(res["passing_sample"]["passed"])
        for rule in ("R01", "R02", "R03", "R04", "R05"):
            case = res["failing_controls"][rule]
            self.assertFalse(case["result"]["passed"])
            self.assertFalse(case["result"]["checks"][rule])

    def test_t58_t60_checks(self):
        res = run_j29_t58_t60_checks()
        self.assertTrue(res["all_ok"], msg=res)
        self.assertTrue(res["T58"]["ok"])
        self.assertTrue(res["T59"]["ok"])
        self.assertTrue(res["T60"]["ok"])

    def test_r11_t30_recovery_and_evidence_package(self):
        if not _has_recovery_deps():
            self.skipTest("deltalake/duckdb/pyarrow not available in this interpreter")
        with tempfile.TemporaryDirectory(prefix="ppc-test-j29-") as tmp:
            rec = run_j29_r11_t30_recovery_check(tmp)
            self.assertTrue(rec["all_ok"], msg=rec)
            self.assertEqual(len(rec["cases"]), 4)
            self.assertEqual(rec["missing_leg_check"]["status"], "BALANCE_WITHHELD")
            self.assertEqual(rec["missing_leg_check"]["missing_keys"], ["DK-J29-LOAD-2"])

            pkg = build_j29_evidence_package(Path(tmp) / "pkg")
            self.assertEqual(pkg["classification"], CLASSIFICATION)
            self.assertEqual(pkg["approval_status"], APPROVAL_STATUS)
            self.assertEqual(pkg["governance"]["custodians"], OWNER_PENDING)
            self.assertEqual(pkg["governance"]["signatories"], OWNER_PENDING)
            self.assertEqual(pkg["governance"]["inspection_permission"], OWNER_PENDING)
            self.assertEqual(pkg["governance"]["signatures"], OWNER_PENDING)
            self.assertTrue(pkg["r01_r05_controls"]["all_controls_ok"])
            self.assertTrue(pkg["v05_paired_transfers"]["all_ok"])
            self.assertTrue(pkg["r11_t30_recovery"]["all_ok"])
            self.assertTrue(pkg["t58_t60_checks"]["all_ok"])
            self.assertTrue(pkg["checks_not_run"])


class TestJ29CrossHairModule(unittest.TestCase):
    def test_crosshair_check_j29_delivery_clean(self):
        repo_root = Path(__file__).resolve().parents[1]
        cmd = [
            "uv",
            "run",
            "--no-project",
            "--python",
            "3.12",
            "--with",
            "crosshair-tool==0.0.118",
            "--with",
            "z3-solver==5.5.0.0",
            "python",
            "-m",
            "crosshair",
            "check",
            "--report_all",
            "--per_condition_timeout=10",
            "verification.crosshair.check_j29_delivery",
        ]
        proc = subprocess.run(
            cmd,
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + "\n" + proc.stderr)
        self.assertNotIn("contain no checkable functions", proc.stdout + proc.stderr)
        self.assertNotIn("error:", proc.stdout.lower())


if __name__ == "__main__":
    unittest.main()
