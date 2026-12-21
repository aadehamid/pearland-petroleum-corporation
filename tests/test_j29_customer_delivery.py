"""Comprehensive tests for J29 (#148): customer delivery and corrected settlement."""
from __future__ import annotations

import ast
import copy
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch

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
    SHORTFALL_PENALTY_CENTS_BBL,
    SITE_ID,
    TERMINAL_ID,
    WORLD_ID,
    _build_j29_short_delivery_source,
    build_j29_delivery_source,
    check_cumulative_release_draw,
    check_decision_view_immutability,
    check_duplicate_charge_guard,
    check_scope_compatibility,
    check_unit_scope,
    compare_before_after_replacement,
    encode_canonical_ascii,
    format_canonical_utc,
    parse_j29_source,
    reconcile_partial_service_order,
    reconcile_split_delivery_cents,
    replay_j29_delivery,
    replay_j29_partial_service,
    validate_r01_r05_bundle,
    verify_j29_causality,
    verify_j29_positions,
    verify_j29_quality_and_identity,
    verify_j29_tickets_exact,
)
from evaluations.j29_harness import (
    _resolve_checked_revision,
    _verify_grant_chain_ok,
    build_j29_evidence_package,
    evaluate_t60_decision_view,
    run_j29_r01_r05_controls,
    run_j29_r11_t30_recovery_check,
    run_j29_t58_t60_checks,
    run_j29_v05_paired_transfer_check,
)

from scripts.verification_report import _oracle_git_state

_ORACLE_KEYS = (
    "revenue_cents",
    "cost_cents",
    "freight_cents",
    "cash_cents",
    "receivable_cents",
    "contribution_cents",
)


def _discover_oracle_path() -> Path | None:
    if "BACKCASTING_ORACLE_PATH" in os.environ:
        env_override = os.environ["BACKCASTING_ORACLE_PATH"].strip()
        if not env_override:
            raise FileNotFoundError("BACKCASTING_ORACLE_PATH is set but empty")
        candidate = Path(env_override)
        if not candidate.exists():
            raise FileNotFoundError(
                f"BACKCASTING_ORACLE_PATH points to missing file: {candidate}"
            )
        return candidate
    sibling = Path(__file__).resolve().parents[2] / "downstream-backcasting" / "verification" / "oracle.py"
    return sibling if sibling.exists() else None


def _load_external_oracle():
    oracle_path = _discover_oracle_path()
    if oracle_path is None:
        return None
    import z3  # noqa: F401
    spec = importlib.util.spec_from_file_location("downstream_backcasting_oracle", oracle_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _valid_manifest() -> dict[str, object]:
    return {
        **build_j29_delivery_source()["scope"],
        "lot": LOT_ID,
        "scope_collision": False,
        "grant_backdated": False,
        "grant_revoked": False,
    }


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

    def test_local_replay_values_and_separate_waiting(self):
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
        for stage in ("issued", "corrected", "paid"):
            self.assertEqual(local["books"][stage]["base_freight_cents"], 80_000)
            self.assertEqual(local["books"][stage]["waiting_cents"], 9_500)
            self.assertEqual(local["books"][stage]["freight_cents"], 89_500)

    def test_external_oracle_replay_parity_unchanged(self):
        import hashlib
        import subprocess
        oracle_path = _discover_oracle_path()
        if oracle_path is None:
            self.skipTest("downstream-backcasting sibling oracle.py not present")
        resolved_oracle = oracle_path.resolve()
        raw = encode_canonical_ascii(build_j29_delivery_source())
        oracle_rev, oracle_dirty = _oracle_git_state(resolved_oracle)
        # Populate live_evidence before oracle.replay(raw) and assertions so failed runs
        # still identify the exact oracle file and inputs that were tested.
        self.live_evidence = {
            "oracle_path": str(resolved_oracle),
            "oracle_sha256": hashlib.sha256(resolved_oracle.read_bytes()).hexdigest(),
            "oracle_git_revision": oracle_rev,
            "oracle_git_dirty": oracle_dirty,
            "input_digests": {
                "full_source_sha256": hashlib.sha256(raw).hexdigest(),
                "j29_module_sha256": hashlib.sha256(
                    (Path(__file__).resolve().parents[1] / "evaluations" / "j29_customer_delivery.py").read_bytes()
                ).hexdigest(),
            },
        }
        import z3  # noqa: F401
        spec = importlib.util.spec_from_file_location("downstream_backcasting_oracle", resolved_oracle)
        oracle = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(oracle)
        local = replay_j29_delivery(raw)
        ext = oracle.replay(raw)
        self.assertEqual(ext["mass_kg_fraction"], local["mass_kg_fraction"])
        self.assertEqual(ext["net_cents"], local["net_cents"])
        self.assertEqual(ext["contribution_cents"], local["contribution_cents"])
        for stage in ("issued", "corrected", "paid"):
            local_oracle_view = {k: local["books"][stage][k] for k in _ORACLE_KEYS}
            self.assertEqual(ext["books"][stage], local_oracle_view)
        self.assertGreater(ext["minimum_late_seconds"], 0)
        self.assertEqual(ext["minimum_late_seconds"], 1800)

    def test_missing_backcasting_oracle_path_env_fails_closed(self):
        with patch.dict(os.environ, {"BACKCASTING_ORACLE_PATH": "/nonexistent/oracle.py"}):
            with self.assertRaises(FileNotFoundError):
                _discover_oracle_path()
        with patch.dict(os.environ, {"BACKCASTING_ORACLE_PATH": "   "}):
            with self.assertRaises(FileNotFoundError):
                _discover_oracle_path()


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

    def test_ulsd_quality_specs_lot_customer_receipt_and_history_collisions(self):
        # Off-spec ULSD fields (including ASTM D975 S15 Cetane Index / aromatics rule and 100% cap).
        for field, bad_val in (
            ("sulfur_micro_ppmw", 15_000_001),
            ("sulfur_micro_ppmw", -1),
            ("sulfur_micro_ppmw", True),
            ("flash_mc", 51_999),
            ("cetane_milli", 39_999),
            ("cloud_mc", -4_999),
            ("aromatics_milli_pct", 150_000),
            ("untreated_lco", True),
            ("untreated_lco", 0),
        ):
            with self.subTest(field=field, bad_val=bad_val):
                m = copy.deepcopy(self.source)
                m["assays"][0][field] = bad_val
                self._assert_rejected(m)

        m_idx_arom = copy.deepcopy(self.source)
        m_idx_arom["assays"][0]["index_milli"] = 30_000
        m_idx_arom["assays"][0]["aromatics_milli_pct"] = 50_000
        self._assert_rejected(m_idx_arom)

        # Invalid event IDs (empty string or non-string) must fail verify_j29_causality.
        m_empty_id = copy.deepcopy(self.source)
        m_empty_id["rack"]["id"] = ""
        self._assert_rejected(m_empty_id)

        m_int_id = copy.deepcopy(self.source)
        m_int_id["positions"][2]["id"] = 123
        self._assert_rejected(m_int_id)

        # Positive ASTM D975 S15 boundary cases.
        for idx_val, arom_val in ((39_999, 35_000), (40_000, 35_001)):
            with self.subTest(d975_boundary=(idx_val, arom_val)):
                m_ok = copy.deepcopy(self.source)
                m_ok["assays"][0]["index_milli"] = idx_val
                m_ok["assays"][0]["aromatics_milli_pct"] = arom_val
                replay_j29_delivery(encode_canonical_ascii(m_ok))

        # Event timestamps outside scope.period (2026-06) must fail specifically on period check.
        def _replace_june_with(obj, target_ym: str):
            if isinstance(obj, str):
                return obj.replace("2026-06-", f"{target_ym}-")
            if isinstance(obj, list):
                return [_replace_june_with(item, target_ym) for item in obj]
            if isinstance(obj, dict):
                return {k: _replace_june_with(v, target_ym) for k, v in obj.items()}
            return obj

        m_all_sep = _replace_june_with(copy.deepcopy(self.source), "2026-09")
        m_all_sep["scope"]["period"] = "2026-06"
        with self.assertRaisesRegex(ValueError, "period"):
            replay_j29_delivery(encode_canonical_ascii(m_all_sep))

        m_sep_ts = copy.deepcopy(self.source)
        m_sep_ts["contract"]["at"] = "2026-09-14T15:30:00-05:00"
        m_sep_ts["contract"]["recorded"] = "2026-09-14T15:30:00-05:00"
        m_sep_ts["contract"]["delivered"] = "2026-09-14T15:30:00-05:00"
        with self.assertRaisesRegex(ValueError, "period"):
            replay_j29_delivery(encode_canonical_ascii(m_sep_ts))

        m_pay_sep = copy.deepcopy(self.source)
        m_pay_sep["payment"]["delivered"] = "2026-09-21T13:10:00-05:00"
        with self.assertRaisesRegex(ValueError, "period"):
            replay_j29_delivery(encode_canonical_ascii(m_pay_sep))

        m_pos_sep = copy.deepcopy(self.source)
        m_pos_sep["positions"][2]["delivered"] = "2026-09-21T17:00:00-05:00"
        with self.assertRaisesRegex(ValueError, "period"):
            replay_j29_delivery(encode_canonical_ascii(m_pos_sep))

        m_rack_dec = copy.deepcopy(self.source)
        m_rack_dec["rack"]["at"] = "2025-12-15T06:00:00-06:00"
        with self.assertRaisesRegex(ValueError, "period"):
            replay_j29_delivery(encode_canonical_ascii(m_rack_dec))

        for label, mutate in (
            ("contract.due", lambda s: s["contract"].__setitem__("due", "2026-09-15T11:30:00-05:00")),
            ("lab_order.due", lambda s: s["lab_order"].__setitem__("due", "2026-09-15T09:00:00-05:00")),
            ("proposal.retry", lambda s: s["proposal"].__setitem__("retry", "2026-09-15T11:00:00-05:00")),
            ("credit.effective", lambda s: s["credit"].__setitem__("effective", "2026-09-15T14:00:00-05:00")),
            ("schedule[0].first_slot", lambda s: s["schedule"][0].__setitem__("first_slot", "2026-09-15T08:30:00-05:00")),
            ("schedule[0].second_slot", lambda s: s["schedule"][0].__setitem__("second_slot", "2026-09-15T09:15:00-05:00")),
            ("assays[0].sampled", lambda s: s["assays"][0].__setitem__("sampled", "2026-09-15T07:00:00-05:00")),
            ("assays[0].expected", lambda s: s["assays"][0].__setitem__("expected", "2026-09-15T08:05:00-05:00")),
        ):
            with self.subTest(period_field=label):
                m_fld = copy.deepcopy(self.source)
                mutate(m_fld)
                with self.assertRaisesRegex(ValueError, "period"):
                    replay_j29_delivery(encode_canonical_ascii(m_fld))

        # Scope binding mismatches (order, site, commodity).
        for field, bad_val in (
            ("order", "ORD-OTHER"),
            ("site", "SITE-REF-B"),
            ("commodity", "JET-A"),
        ):
            with self.subTest(scope_binding=field, bad_val=bad_val):
                m = copy.deepcopy(self.source)
                m["scope"][field] = bad_val
                self._assert_rejected(m)

        # Mismatched lot across records.
        for path in ("lab_order", "assays", "grants", "loads"):
            with self.subTest(lot_mismatch=path):
                m = copy.deepcopy(self.source)
                if isinstance(m[path], list):
                    m[path][0]["lot"] = "LOT-OTHER"
                else:
                    m[path]["lot"] = "LOT-OTHER"
                self._assert_rejected(m)

        # History collisions (case-insensitive LOT-44, 2026-09, M12, SCN-B, wrong classification).
        for bad_lot in ("LOT-44", "lot-44", " Lot-44 "):
            m = copy.deepcopy(self.source)
            m["rack"]["lot"] = bad_lot
            m["lab_order"]["lot"] = bad_lot
            for group in ("assays", "grants", "loads"):
                for row in m[group]:
                    row["lot"] = bad_lot
            self._assert_rejected(m)

        for field, bad_val in (
            ("period", "2026-09"),
            ("period", "2025-12"),
            ("period", "2026-09-trial"),
            ("period", "\u0662\u0660\u0662\u0666-09"),
            ("period", "\uff12\uff10\uff12\uff15-12"),
            ("branch", "ops-2026-06"),
            ("branch", "OPS-2026-06"),
            ("branch", "scn-b-s2"),
            ("classification", "OBSERVED"),
        ):
            with self.subTest(scope_field=field, bad_val=bad_val):
                m = copy.deepcopy(self.source)
                m["scope"][field] = bad_val
                self._assert_rejected(m)

        # Rejected receipt and mismatched customer.
        m_rej = copy.deepcopy(self.source)
        m_rej["receipts"][1]["status"] = "rejected"
        self._assert_rejected(m_rej)

        for target in ("receipts", "invoice", "payment"):
            m_cust = copy.deepcopy(self.source)
            if isinstance(m_cust[target], list):
                m_cust[target][0]["customer"] = "CUST-OTHER"
            else:
                m_cust[target]["customer"] = "CUST-OTHER"
            self._assert_rejected(m_cust)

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

    def test_freight_offset_cannot_hide_waiting_charge(self):
        hide_in_base = copy.deepcopy(self.source)
        hide_in_base["receipts"][1]["freight_cents"] = 49_500
        hide_in_base["receipts"][1]["waiting_cents"] = 0
        self._assert_rejected(hide_in_base)

        shift_to_waiting = copy.deepcopy(self.source)
        shift_to_waiting["receipts"][1]["freight_cents"] = 30_500
        shift_to_waiting["receipts"][1]["waiting_cents"] = 19_000
        self._assert_rejected(shift_to_waiting)

        # Cross-leg $95 offset keeping order-wide base freight (80,000) and waiting (9,500) totals equal.
        cross_leg_offset = copy.deepcopy(self.source)
        cross_leg_offset["receipts"][0]["freight_cents"] = 30_500
        cross_leg_offset["receipts"][0]["waiting_cents"] = 9_500
        cross_leg_offset["receipts"][1]["freight_cents"] = 49_500
        cross_leg_offset["receipts"][1]["waiting_cents"] = 0
        self._assert_rejected(cross_leg_offset)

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

    def test_strict_bool_huge_int_and_replacement_bound_guards(self):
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
        with self.assertRaises(ValueError):
            reconcile_split_delivery_cents(200, 200, 10_500, 10_750, 8_900, 0, 0, 0, 0, replacement_qty_bbl=401, replacement_extra_cents_bbl=10)

        scope_copy = copy.deepcopy(self.source["scope"])
        check_unit_scope(scope_copy)
        self.assertEqual(scope_copy, self.source["scope"])

        source_before = copy.deepcopy(self.source)
        check_decision_view_immutability(parse_j29_source(self.source), "2026-06-15T17:00:00-05:00")
        self.assertEqual(self.source, source_before)

    def test_r01_r05_strict_bools_collisions_and_unsafe_filenames(self):
        base_files = {"j29.json": "0" * 64}
        base_manifest = _valid_manifest()
        exp_scope = build_j29_delivery_source()["scope"]

        for bad_flag in (1, "true", "REVOKED", None):
            with self.subTest(bad_flag=bad_flag):
                res_sc = validate_r01_r05_bundle(
                    {**base_manifest, "scope_collision": bad_flag},
                    base_files, base_files, True, [True], True,
                    expected_scope=exp_scope, expected_lot=LOT_ID,
                )
                self.assertFalse(res_sc["passed"])
                self.assertFalse(res_sc["checks"]["R02"])

                res_gb = validate_r01_r05_bundle(
                    {**base_manifest, "grant_backdated": bad_flag},
                    base_files, base_files, True, [True], True,
                    expected_scope=exp_scope, expected_lot=LOT_ID,
                )
                self.assertFalse(res_gb["passed"])
                self.assertFalse(res_gb["checks"]["R03"])

                res_gr = validate_r01_r05_bundle(
                    {**base_manifest, "grant_revoked": bad_flag},
                    base_files, base_files, True, [True], True,
                    expected_scope=exp_scope, expected_lot=LOT_ID,
                )
                self.assertFalse(res_gr["passed"])
                self.assertFalse(res_gr["checks"]["R03"])

        for bad_lot in ("LOT-44", "lot-44"):
            res_lot = validate_r01_r05_bundle(
                {**base_manifest, "lot": bad_lot}, base_files, base_files, True, [True], True,
                expected_scope=exp_scope, expected_lot=LOT_ID,
            )
            self.assertFalse(res_lot["checks"]["R02"])

        for bad_branch in ("ops-2026-06", "scn-b-s2"):
            res_br = validate_r01_r05_bundle(
                {**base_manifest, "branch": bad_branch}, base_files, base_files, True, [True], True,
                expected_scope=exp_scope, expected_lot=LOT_ID,
            )
            self.assertFalse(res_br["checks"]["R02"])

        for bad_period in (
            "2026-09",
            "2025-12",
            "2026-09-trial",
            "2026-13",
            "\u0662\u0660\u0662\u0666-09",
            "\uff12\uff10\uff12\uff15-12",
        ):
            res_pd = validate_r01_r05_bundle(
                {**base_manifest, "period": bad_period}, base_files, base_files, True, [True], True,
                expected_scope=exp_scope, expected_lot=LOT_ID,
            )
            self.assertFalse(res_pd["checks"]["R02"])

        for bad_name in (
            "../escape.json",
            "/abs.json",
            "dir\\file.json",
            "bad\x00.json",
            " lead.json",
            "",
            "./j29.json",
            "dir/./j29.json",
            "dir//j29.json",
            "j29.json/",
        ):
            with self.subTest(bad_name=bad_name):
                bad_map = {bad_name: "0" * 64}
                res_fn = validate_r01_r05_bundle(
                    base_manifest, bad_map, bad_map, True, [True], True,
                    expected_scope=exp_scope, expected_lot=LOT_ID,
                )
                self.assertFalse(res_fn["passed"])
                self.assertFalse(res_fn["checks"]["R01"])

        alias_map = {"j29.json": "a" * 64, "./j29.json": "b" * 64}
        res_alias = validate_r01_r05_bundle(
            base_manifest, alias_map, alias_map, True, [True], True,
            expected_scope=exp_scope, expected_lot=LOT_ID,
        )
        self.assertFalse(res_alias["passed"])
        self.assertFalse(res_alias["checks"]["R01"])

        r03_bad_bool = validate_r01_r05_bundle(
            base_manifest, base_files, base_files, grant_ok=1, cell_checks=[True], model_run_ok=True,
            expected_scope=exp_scope, expected_lot=LOT_ID,
        )
        self.assertFalse(r03_bad_bool["passed"])
        self.assertIn("R03_GRANT_INVALID", r03_bad_bool["rejections"])

        r05_bad_bool = validate_r01_r05_bundle(
            base_manifest, base_files, base_files, grant_ok=True, cell_checks=[True], model_run_ok=1,
            expected_scope=exp_scope, expected_lot=LOT_ID,
        )
        self.assertFalse(r05_bad_bool["passed"])
        self.assertFalse(r05_bad_bool["checks"]["R05"])


class TestJ29ReplacementIsolationAndImmutability(unittest.TestCase):
    def test_before_after_replacement_and_control_line_isolation(self):
        control_line = {
            "order_id": "ORD-CONTROL-999",
            "qty_a_bbl": 100,
            "qty_b_bbl": 50,
            "agreed_cents_bbl": 10_400,
            "invoiced_cents_bbl": 10_400,
            "cost_cents_bbl": 8_900,
            "freight_a_cents": 20_000,
            "waiting_a_cents": 0,
            "freight_b_cents": 10_000,
            "waiting_b_cents": 0,
        }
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
        self.assertEqual(comp["control_line_before"]["corrected_contribution_cents"], 195_000)
        self.assertEqual(comp["control_line_after"]["corrected_contribution_cents"], 195_000)
        self.assertTrue(comp["control_line_unchanged"])
        self.assertEqual(control_line, control_snapshot)

    def test_partial_service_physical_replay_and_strict_full_rejection(self):
        short_source = _build_j29_short_delivery_source(120)
        short_raw = encode_canonical_ascii(short_source)
        res = replay_j29_partial_service(short_raw)
        self.assertEqual(res["contract_bbl"], 400)
        self.assertEqual(res["delivered_bbl"], 320)
        self.assertEqual(res["shortfall_bbl"], 80)
        self.assertFalse(res["service_complete"])
        self.assertEqual(res["delivered_base_freight_cents"], 64_000)
        self.assertEqual(res["waiting_cents"], 9_500)
        self.assertEqual(res["transport_total_cents"], 73_500)
        self.assertEqual(res["delivered_revenue_cents"], 320 * 10_500)
        self.assertEqual(res["delivered_cost_cents"], 320 * 8_900)
        self.assertEqual(res["books"]["issued"]["revenue_cents"], 320 * 10_750)
        self.assertEqual(res["books"]["corrected"]["revenue_cents"], 320 * 10_500)
        self.assertEqual(res["books"]["paid"]["cash_cents"], 320 * 10_500)
        self.assertEqual(res["classification"], CLASSIFICATION)

        # Canonical full-delivery replay MUST still reject short delivery.
        with self.assertRaises(ValueError):
            replay_j29_delivery(short_raw)

        # Over-delivered physical ticket (320 delivered on 300 contract) is now blocked at the grant ceiling too.
        over_source = copy.deepcopy(short_source)
        over_source["contract"]["bbl"] = 300
        with self.assertRaisesRegex(ValueError, "cumulative_bbl must be <= 300"):
            replay_j29_partial_service(encode_canonical_ascii(over_source))

        # Corrupted invoice total, empty postings, and stale 400-bbl positions must fail partial replay.
        bad_inv = copy.deepcopy(short_source)
        bad_inv["invoice"]["total_cents"] += 100
        with self.assertRaises(ValueError):
            replay_j29_partial_service(encode_canonical_ascii(bad_inv))

        empty_postings = copy.deepcopy(short_source)
        empty_postings["postings"] = []
        with self.assertRaises(ValueError):
            replay_j29_partial_service(encode_canonical_ascii(empty_postings))

        stale_positions = copy.deepcopy(short_source)
        stale_positions["positions"] = build_j29_delivery_source()["positions"]
        with self.assertRaises(ValueError):
            replay_j29_partial_service(encode_canonical_ascii(stale_positions))

        # Unvalidated raw dicts are rejected by direct verify_j29_positions; invalid shapes fail replay.
        over_pos = copy.deepcopy(short_source)
        over_pos["contract"]["bbl"] = 300
        over_pos["contract"]["planned_freight_cents"] = 60_000
        with self.assertRaisesRegex(ValueError, "expected validated J29Source"):
            verify_j29_positions(over_pos, allow_partial=True)
        with self.assertRaisesRegex(ValueError, "GRANT-2901-S2.cumulative_bbl must be <= 300"):
            replay_j29_partial_service(encode_canonical_ascii(over_pos))

        empty_rcpts = copy.deepcopy(short_source)
        empty_rcpts["receipts"] = []
        with self.assertRaisesRegex(ValueError, "expected validated J29Source"):
            verify_j29_positions(empty_rcpts, allow_partial=True)
        with self.assertRaisesRegex(ValueError, "receipts must be a list of length 2"):
            replay_j29_partial_service(encode_canonical_ascii(empty_rcpts))

        zero_freight_short = copy.deepcopy(short_source)
        zero_freight_short["contract"]["planned_freight_cents"] = 0
        for r in zero_freight_short["receipts"]:
            r["freight_cents"] = 0
        with self.assertRaisesRegex(ValueError, "expected validated J29Source"):
            verify_j29_positions(zero_freight_short, allow_partial=False)
        with self.assertRaisesRegex(ValueError, "order reconciliation"):
            replay_j29_delivery(encode_canonical_ascii(zero_freight_short))

    def test_partial_service_before_after_full_and_partial_restoration(self):
        control_line = {
            "order_id": "ORD-CONTROL-999",
            "qty_a_bbl": 100,
            "qty_b_bbl": 50,
            "agreed_cents_bbl": 10_400,
            "invoiced_cents_bbl": 10_400,
            "cost_cents_bbl": 8_900,
            "freight_a_cents": 20_000,
            "waiting_a_cents": 0,
            "freight_b_cents": 10_000,
            "waiting_b_cents": 0,
        }
        full = compare_before_after_replacement(
            qty_a_bbl=200,
            qty_b_bbl=120,
            agreed_cents_bbl=10_500,
            invoiced_cents_bbl=10_750,
            cost_cents_bbl=8_900,
            freight_a_cents=40_000,
            waiting_a_cents=0,
            freight_b_cents=24_000,
            waiting_b_cents=9_500,
            replacement_qty_bbl=80,
            replacement_extra_cents_bbl=500,
            control_line=control_line,
            contract_bbl=400,
            shortfall_penalty_cents_bbl=650,
        )
        self.assertEqual(full["before"]["fulfilled_qty_bbl"], 320)
        self.assertEqual(full["before"]["remaining_shortfall_bbl"], 80)
        self.assertFalse(full["before"]["service_restored"])
        self.assertEqual(full["before"]["freight_cents"], 64_000)
        self.assertEqual(full["before"]["waiting_cents"], 9_500)
        self.assertEqual(full["before"]["shortfall_penalty_cents"], 52_000)
        self.assertEqual(full["after"]["fulfilled_qty_bbl"], 400)
        self.assertEqual(full["after"]["remaining_shortfall_bbl"], 0)
        self.assertTrue(full["after"]["service_restored"])
        self.assertEqual(full["after"]["freight_cents"], 64_000)
        self.assertEqual(full["after"]["waiting_cents"], 9_500)
        self.assertEqual(full["after"]["shortfall_penalty_cents"], 0)
        self.assertEqual(full["after"]["replacement_extra_cents"], 40_000)
        self.assertEqual(full["delta_fulfilled_bbl"], 80)
        self.assertEqual(full["delta_shortfall_bbl"], -80)
        self.assertTrue(full["service_restored_after"])
        self.assertEqual(full["premium_less_penalty_cents"], -12_000)
        self.assertEqual(full["net_restoration_cost_cents"], 700_000)
        self.assertEqual(full["delta_contribution_cents"], 140_000)
        self.assertTrue(full["matches_exact_restoration_bridge"])
        self.assertTrue(full["control_line_unchanged"])

        partial = compare_before_after_replacement(
            qty_a_bbl=200,
            qty_b_bbl=120,
            agreed_cents_bbl=10_500,
            invoiced_cents_bbl=10_750,
            cost_cents_bbl=8_900,
            freight_a_cents=40_000,
            waiting_a_cents=0,
            freight_b_cents=24_000,
            waiting_b_cents=9_500,
            replacement_qty_bbl=50,
            replacement_extra_cents_bbl=500,
            control_line=control_line,
            contract_bbl=400,
            shortfall_penalty_cents_bbl=650,
        )
        self.assertEqual(partial["after"]["fulfilled_qty_bbl"], 370)
        self.assertEqual(partial["after"]["remaining_shortfall_bbl"], 30)
        self.assertFalse(partial["after"]["service_restored"])
        self.assertEqual(partial["after"]["shortfall_penalty_cents"], 19_500)
        self.assertEqual(partial["after"]["replacement_extra_cents"], 25_000)
        self.assertEqual(partial["premium_less_penalty_cents"], -7_500)
        self.assertEqual(partial["net_restoration_cost_cents"], 437_500)
        self.assertTrue(partial["matches_exact_restoration_bridge"])
        self.assertTrue(partial["control_line_unchanged"])

        # Negative controls on reconcile_partial_service_order.
        with self.assertRaises(ValueError):
            reconcile_partial_service_order(400, 401, 0, 10_500, 8_900, 0, 0)
        with self.assertRaises(ValueError):
            reconcile_partial_service_order(400, 320, 81, 10_500, 8_900, 0, 0)
        with self.assertRaises(ValueError):
            reconcile_partial_service_order(400, 320, -1, 10_500, 8_900, 0, 0)
        with self.assertRaises(ValueError):
            reconcile_partial_service_order(True, 0, 0, 10_500, 8_900, 0, 0)
        with self.assertRaises(ValueError):
            reconcile_partial_service_order(400, 320, 0, 10_500, 8_900, 0, 0, shortfall_penalty_cents_bbl=True)

        # shortfall_penalty_cents_bbl must be validated unconditionally when contract_bbl is None.
        for bad_penalty in (650, -100, True):
            with self.subTest(bad_penalty=bad_penalty), self.assertRaises(ValueError):
                compare_before_after_replacement(
                    qty_a_bbl=200,
                    qty_b_bbl=200,
                    agreed_cents_bbl=10_500,
                    invoiced_cents_bbl=10_750,
                    cost_cents_bbl=8_900,
                    freight_a_cents=40_000,
                    waiting_a_cents=0,
                    freight_b_cents=40_000,
                    waiting_b_cents=9_500,
                    replacement_qty_bbl=0,
                    replacement_extra_cents_bbl=0,
                    control_line=control_line,
                    shortfall_penalty_cents_bbl=bad_penalty,
                )

    def test_issued_decision_view_immutable_and_reads_credit_amount(self):
        source = build_j29_delivery_source()
        parsed_source = parse_j29_source(source)
        issued_cutoff = source["positions"][0]["at"]
        corrected_cutoff = source["positions"][1]["at"]
        paid_cutoff = source["positions"][2]["at"]

        v_issued = check_decision_view_immutability(parsed_source, issued_cutoff)
        v_corrected = check_decision_view_immutability(parsed_source, corrected_cutoff)
        v_paid = check_decision_view_immutability(parsed_source, paid_cutoff)

        # Mutating future credit/payment events delivered after issued_cutoff cannot alter issued view,
        # while corrected view MUST reflect credit["amount_cents"] directly.
        altered = copy.deepcopy(source)
        altered["credit"]["amount_cents"] = 250_000
        altered["dispute"]["contested_cents"] = 250_000
        altered["payment"]["amount_cents"] = 4_050_000
        parsed_altered = parse_j29_source(altered)
        v_issued_after = check_decision_view_immutability(parsed_altered, issued_cutoff)
        v_corrected_after = check_decision_view_immutability(parsed_altered, corrected_cutoff)
        self.assertEqual(v_issued, v_issued_after)
        self.assertEqual(v_issued["revenue_cents"], 4_300_000)
        self.assertFalse(v_issued["credit_visible"])
        self.assertTrue(v_corrected["credit_visible"])
        self.assertEqual(v_corrected["revenue_cents"], 4_200_000)
        self.assertEqual(v_corrected_after["revenue_cents"], 4_050_000)
        self.assertTrue(v_paid["payment_visible"])
        self.assertEqual(v_paid["cash_cents"], 4_200_000)
        self.assertEqual(v_paid["receivable_cents"], 0)

        # Before contract delivery, pricing terms are withheld as None.
        v_pre = check_decision_view_immutability(parsed_source, "2026-06-14T12:00:00-05:00")
        self.assertFalse(v_pre["contract_visible"])
        self.assertIsNone(v_pre["revenue_cents"])

        # Strict int guard on agreed_cents_bbl.
        for bad_rate in (True, 10500.0):
            bad_src = copy.deepcopy(source)
            bad_src["contract"]["agreed_cents_bbl"] = bad_rate
            with self.assertRaises(ValueError):
                check_decision_view_immutability(parse_j29_source(bad_src), issued_cutoff)

    def test_evaluate_t60_decision_view_direct(self):
        source = parse_j29_source(build_j29_delivery_source())
        rat_meta = {
            "order": source.scope["order"],
            "branch": source.scope["branch"],
            "recipient": "rack-scheduler",
            "decision_id": "DEC-J29-SLOT-2",
            "seen_at": "2026-06-15T16:05:00-05:00",
        }
        messages = [
            {"msg_id": "M1", "is_copy": False, "kind": "order", "delivered": "2026-06-14T15:30:00-05:00", "seen": True},
            {"msg_id": "M1", "is_copy": True, "kind": "order", "delivered": "2026-06-14T15:31:00-05:00", "seen": True},
            {"msg_id": "M2", "is_copy": False, "kind": "rationale", "delivered": "2026-06-15T16:00:00-05:00", "present": True, "seen": True, "rationale_text": "Delayed confirmatory sample", **rat_meta},
        ]
        res = evaluate_t60_decision_view(messages, source, "2026-06-15T17:00:00-05:00")
        self.assertEqual(res["original_count"], 2)
        self.assertEqual(res["ignored_copies"], 1)
        self.assertTrue(res["reliance_complete"])
        self.assertEqual(res["visible_originals"], ("M1", "M2"))

        # Unseen rationale cannot establish reliance_complete.
        unseen_rat = evaluate_t60_decision_view(
            [{"msg_id": "R0", "is_copy": False, "kind": "rationale", "delivered": "2026-06-15T13:00:00-05:00", "present": True, "seen": False, "rationale_text": "Change the slot.", **rat_meta, "seen_at": "2026-06-15T13:05:00-05:00"}],
            source,
            "2026-06-15T17:00:00-05:00",
        )
        self.assertIn("R0", unseen_rat["absent_rationales"])
        self.assertFalse(unseen_rat["reliance_complete"])

        # Future objection delivered after cutoff cannot alter earlier reliance_complete or view digest.
        seen_rat_msg = {"msg_id": "R0", "is_copy": False, "kind": "rationale", "delivered": "2026-06-15T13:00:00-05:00", "present": True, "seen": True, "rationale_text": "Change the slot.", **rat_meta, "seen_at": "2026-06-15T13:05:00-05:00"}
        future_obj = {"msg_id": "X2", "is_copy": False, "kind": "objection", "delivered": "2026-06-16T09:00:00-05:00", "seen": False}
        without_future = evaluate_t60_decision_view([seen_rat_msg], source, "2026-06-15T17:00:00-05:00")
        with_future = evaluate_t60_decision_view([seen_rat_msg, future_obj], source, "2026-06-15T17:00:00-05:00")
        self.assertTrue(without_future["reliance_complete"])
        self.assertTrue(with_future["reliance_complete"])
        self.assertEqual(with_future["late_objections"], ("X2",))
        self.assertEqual(with_future["unseen_objections"], ())
        self.assertEqual(with_future["decision_view"]["view_sha256"], without_future["decision_view"]["view_sha256"])

        # Changing visible grant cap, rack stock, invoice/credit/payment/position metadata, or scope MUST change view_sha256.
        raw_base = build_j29_delivery_source()
        v_orig = check_decision_view_immutability(source, "2026-06-15T09:09:00-05:00")
        changed_grant = copy.deepcopy(raw_base)
        changed_grant["grants"][0]["cumulative_bbl"] = 350
        self.assertNotEqual(
            v_orig["view_sha256"],
            check_decision_view_immutability(parse_j29_source(changed_grant), "2026-06-15T09:09:00-05:00")["view_sha256"],
        )
        changed_rack = copy.deepcopy(raw_base)
        changed_rack["rack"]["opening_bbl"] = 1300
        self.assertNotEqual(
            v_orig["view_sha256"],
            check_decision_view_immutability(parse_j29_source(changed_rack), "2026-06-15T09:09:00-05:00")["view_sha256"],
        )
        v_issued = check_decision_view_immutability(source, "2026-06-15T17:00:00-05:00")
        bad_inv = copy.deepcopy(raw_base)
        bad_inv["invoice"]["price_cents_bbl"] = 10_800
        self.assertNotEqual(v_issued["view_sha256"], check_decision_view_immutability(parse_j29_source(bad_inv), "2026-06-15T17:00:00-05:00")["view_sha256"])
        v_corr = check_decision_view_immutability(source, "2026-06-17T17:00:00-05:00")
        bad_pos = copy.deepcopy(raw_base)
        bad_pos["positions"][0]["revision"] = "tampered"
        self.assertNotEqual(v_corr["view_sha256"], check_decision_view_immutability(parse_j29_source(bad_pos), "2026-06-17T17:00:00-05:00")["view_sha256"])
        v_scope = copy.deepcopy(raw_base)
        v_scope["scope"]["terminal"] = "TERM-01"
        self.assertNotEqual(v_issued["view_sha256"], check_decision_view_immutability(parse_j29_source(v_scope), "2026-06-15T17:00:00-05:00")["view_sha256"])
        # Strict recursive numeric and key guards reject bool on numeric keys, float, oversized nested int, and non-string keys.
        for label, mut in [
            ("grant_bool", lambda d: d["grants"][0].__setitem__("cumulative_bbl", True)),
            ("contract_float", lambda d: d["contract"].__setitem__("bbl", 200.0)),
            ("nested_huge_int", lambda d: d["invoice"]["allocations"][0].__setitem__("cost_cents", 10**400)),
            ("non_string_key", lambda d: d["invoice"]["allocations"][0].__setitem__(1, "bad")),
        ]:
            bad = copy.deepcopy(raw_base)
            mut(bad)
            with self.subTest(label=label), self.assertRaises(ValueError):
                parse_j29_source(bad)

        # Late rationale and undelivered rationale must mark reliance incomplete.
        late_rat = evaluate_t60_decision_view(
            [{"msg_id": "R1", "is_copy": False, "kind": "rationale", "delivered": "2026-06-15T18:00:00-05:00", "present": True, "seen": True, "rationale_text": "Too late"}],
            source,
            "2026-06-15T17:00:00-05:00",
        )
        self.assertIn("R1", late_rat["late_messages"])
        self.assertFalse(late_rat["reliance_complete"])

        undelivered_rat = evaluate_t60_decision_view(
            [{"msg_id": "R2", "is_copy": False, "kind": "rationale", "delivered": None, "present": True, "seen": True, "rationale_text": "Undelivered"}],
            source,
            "2026-06-15T17:00:00-05:00",
        )
        self.assertIn("R2", undelivered_rat["late_messages"])
        self.assertFalse(undelivered_rat["reliance_complete"])

        # Zero-rationale batches must return reliance_complete == False.
        for batch in (
            [],
            [{"msg_id": "O1", "is_copy": False, "kind": "order", "delivered": "2026-06-14T15:30:00-05:00"}],
        ):
            zero_rat = evaluate_t60_decision_view(batch, source, "2026-06-15T17:00:00-05:00")
            self.assertFalse(zero_rat["has_visible_rationale"])
            self.assertFalse(zero_rat["reliance_complete"])

        # Non-lowercase / unknown kinds must raise ValueError.
        for bad_kind in ("Objection", "Rationale", "Proposal", "other"):
            with self.subTest(bad_kind=bad_kind), self.assertRaises(ValueError):
                evaluate_t60_decision_view(
                    [{"msg_id": "K1", "is_copy": False, "kind": bad_kind, "delivered": "2026-06-14T15:30:00-05:00"}],
                    source,
                    "2026-06-15T17:00:00-05:00",
                )

        # Duplicate original msg_id with is_copy=False must raise ValueError.
        with self.assertRaises(ValueError):
            evaluate_t60_decision_view(
                [
                    {"msg_id": "M-DUP", "is_copy": False, "kind": "order", "delivered": "2026-06-14T15:30:00-05:00"},
                    {"msg_id": "M-DUP", "is_copy": False, "kind": "order", "delivered": "2026-06-14T15:31:00-05:00"},
                ],
                source,
                "2026-06-15T17:00:00-05:00",
            )


class TestJ29HarnessControlsAndRecovery(unittest.TestCase):
    def test_resolve_checked_revision_fails_closed_on_git_error(self):
        with patch("evaluations.j29_harness.subprocess.check_output", side_effect=OSError("git missing")):
            with self.assertRaises(RuntimeError):
                _resolve_checked_revision()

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
        self.assertIn("R03_GRANT_INVALID", res["failing_controls"]["R03"]["result"]["rejections"])
        self.assertNotIn("R03_GRANT_BACKDATED", res["failing_controls"]["R03"]["result"]["rejections"])

        # Empty grants/loads and out-of-window load times must fail _verify_grant_chain_ok.
        empty_grants = copy.deepcopy(build_j29_delivery_source())
        empty_grants["grants"] = []
        self.assertFalse(_verify_grant_chain_ok(empty_grants))

        empty_loads = copy.deepcopy(build_j29_delivery_source())
        empty_loads["loads"] = []
        self.assertFalse(_verify_grant_chain_ok(empty_loads))

        out_of_window = copy.deepcopy(build_j29_delivery_source())
        out_of_window["loads"][0]["at"] = "2026-06-15T10:46:00-05:00"
        self.assertFalse(_verify_grant_chain_ok(out_of_window))

        late_delivery = copy.deepcopy(build_j29_delivery_source())
        late_delivery["grants"][0]["delivered"] = "2026-06-15T08:31:00-05:00"
        self.assertFalse(_verify_grant_chain_ok(late_delivery))

        wrong_grant_id = copy.deepcopy(build_j29_delivery_source())
        wrong_grant_id["loads"][0]["grant"] = "GRANT-2901-2"
        self.assertFalse(_verify_grant_chain_ok(wrong_grant_id))

        mismatched_len = copy.deepcopy(build_j29_delivery_source())
        mismatched_len["loads"].pop()
        self.assertFalse(_verify_grant_chain_ok(mismatched_len))

        backdated_before_assay = copy.deepcopy(build_j29_delivery_source())
        backdated_before_assay["grants"][0]["at"] = "2026-06-15T08:00:00-05:00"
        backdated_before_assay["grants"][0]["valid_from"] = "2026-06-15T08:00:00-05:00"
        self.assertFalse(_verify_grant_chain_ok(backdated_before_assay))

        wrong_contract_order = copy.deepcopy(build_j29_delivery_source())
        wrong_contract_order["grants"][0]["order"] = "ORD-OTHER"
        wrong_contract_order["loads"][0]["order"] = "ORD-OTHER"
        self.assertFalse(_verify_grant_chain_ok(wrong_contract_order))

        dup_grant_id = copy.deepcopy(build_j29_delivery_source())
        dup_grant_id["grants"][1]["id"] = dup_grant_id["grants"][0]["id"]
        dup_grant_id["grants"][1]["replaces"] = dup_grant_id["grants"][0]["id"]
        dup_grant_id["loads"][1]["grant"] = dup_grant_id["grants"][0]["id"]
        self.assertFalse(_verify_grant_chain_ok(dup_grant_id))

        for bad_source in (None, "not-a-mapping", {}, {"grants": "abc", "loads": "def", "assays": [], "rack": {}, "contract": {}}):
            self.assertFalse(_verify_grant_chain_ok(bad_source))

        bad_assay_lot = copy.deepcopy(build_j29_delivery_source())
        bad_assay_lot["assays"][0]["lot"] = "LOT-OTHER"
        self.assertFalse(_verify_grant_chain_ok(bad_assay_lot))

        backdated_assay_del = copy.deepcopy(build_j29_delivery_source())
        backdated_assay_del["assays"][0]["delivered"] = "2026-06-15T08:01:00-05:00"
        self.assertFalse(_verify_grant_chain_ok(backdated_assay_del))

        backdated_contract_del = copy.deepcopy(build_j29_delivery_source())
        backdated_contract_del["contract"]["delivered"] = "2026-06-14T15:29:00-05:00"
        self.assertFalse(_verify_grant_chain_ok(backdated_contract_del))

        for bad_scope in (None, {}, {"order": "ORD-OTHER"}):
            bad_scope_src = copy.deepcopy(build_j29_delivery_source())
            bad_scope_src["scope"] = bad_scope
            self.assertFalse(_verify_grant_chain_ok(bad_scope_src))

        dup_load_id = copy.deepcopy(build_j29_delivery_source())
        dup_load_id["loads"][1]["id"] = dup_load_id["loads"][0]["id"]
        self.assertFalse(_verify_grant_chain_ok(dup_load_id))

        backdated_load_del = copy.deepcopy(build_j29_delivery_source())
        backdated_load_del["loads"][0]["delivered"] = "2026-06-15T08:59:00-05:00"
        self.assertFalse(_verify_grant_chain_ok(backdated_load_del))

        off_spec_assay = copy.deepcopy(build_j29_delivery_source())
        off_spec_assay["assays"][0]["sulfur_micro_ppmw"] = 15_000_001
        self.assertFalse(_verify_grant_chain_ok(off_spec_assay))

        reused_assay = copy.deepcopy(build_j29_delivery_source())
        reused_assay["grants"][1]["sample"] = reused_assay["grants"][0]["sample"]
        self.assertFalse(_verify_grant_chain_ok(reused_assay))

        bad_rack_clock = copy.deepcopy(build_j29_delivery_source())
        bad_rack_clock["rack"]["delivered"] = "2026-06-15T05:59:00-05:00"
        self.assertFalse(_verify_grant_chain_ok(bad_rack_clock))

        opening_over_max = copy.deepcopy(build_j29_delivery_source())
        opening_over_max["rack"]["max_bbl"] = opening_over_max["rack"]["opening_bbl"] - 1
        self.assertFalse(_verify_grant_chain_ok(opening_over_max))

        used_over_contract = copy.deepcopy(build_j29_delivery_source())
        used_over_contract["contract"]["bbl"] = 350
        self.assertFalse(_verify_grant_chain_ok(used_over_contract))

        zero_contract_bbl = copy.deepcopy(build_j29_delivery_source())
        zero_contract_bbl["contract"]["bbl"] = 0
        self.assertFalse(_verify_grant_chain_ok(zero_contract_bbl))

        empty_rack_id = copy.deepcopy(build_j29_delivery_source())
        empty_rack_id["rack"]["id"] = ""
        self.assertFalse(_verify_grant_chain_ok(empty_rack_id))

        cross_entity_id = copy.deepcopy(build_j29_delivery_source())
        cross_entity_id["loads"][0]["id"] = cross_entity_id["grants"][0]["id"]
        self.assertFalse(_verify_grant_chain_ok(cross_entity_id))

    def test_t58_t60_checks(self):
        from unittest.mock import patch
        from evaluations import j29_harness as j29h

        exp_pop = [
            f"2026-06-15:{ORDER_ID}:GRANT-2901-1:POD-2901-1",
            f"2026-06-15:{ORDER_ID}:GRANT-2901-2:POD-2901-2",
            "2026-06-16:NO_ACTIVITY",
        ]
        inact = [{"date": "2026-06-16", "status": "NO_ACTIVITY", "source": "external-test-log"}]
        res = run_j29_t58_t60_checks(expected_population=exp_pop, inactive_confirmations=inact)
        self.assertTrue(res["all_ok"], msg=res)
        self.assertTrue(res["T58"]["ok"])
        self.assertTrue(res["T58"]["baseline_ok"])
        self.assertTrue(res["T58"]["late_grant_after_loading_start_rejected"])
        self.assertTrue(res["T58"]["waiting_hidden_in_base_freight_rejected"])
        self.assertTrue(res["T58"]["base_freight_shifted_to_waiting_rejected"])
        self.assertTrue(res["T59"]["ok"])
        self.assertEqual(res["T59"]["missing_expectation"]["status"], "UNKNOWN")
        self.assertEqual(res["T59"]["duplicate_expected"]["status"], "BALANCE_WITHHELD")
        self.assertTrue(res["T60"]["ok"])
        self.assertTrue(res["T60"]["future_does_not_change_earlier_reliance"])

        # Omitting external population / inactivity confirmation returns UNKNOWN (never self-generates June 16).
        missing_ext = run_j29_t58_t60_checks()
        self.assertFalse(missing_ext["all_ok"])
        self.assertEqual(missing_ext["T59"]["status"], "UNKNOWN")

        # Substituting POD-2901-2 -> POD-2901-9 must fail T59 coverage (BALANCE_WITHHELD).
        import json
        swapped = json.loads(
            encode_canonical_ascii(build_j29_delivery_source()).replace(b"POD-2901-2", b"POD-2901-9")
        )
        with patch.object(j29h, "build_j29_delivery_source", return_value=swapped):
            bad_cov = run_j29_t58_t60_checks(expected_population=exp_pop, inactive_confirmations=inact)
            self.assertEqual(bad_cov["T59"]["complete_population"]["status"], "BALANCE_WITHHELD")
            self.assertFalse(bad_cov["all_ok"])

        # Rejected receipt passed directly to T58 must fail T58 (cannot pass via unrelated error).
        rejected = build_j29_delivery_source()
        rejected["receipts"][1]["status"] = "rejected"
        with patch.object(j29h, "build_j29_delivery_source", return_value=rejected):
            bad_t58 = run_j29_t58_t60_checks(expected_population=exp_pop, inactive_confirmations=inact)
            self.assertFalse(bad_t58["T58"]["baseline_ok"])
            self.assertFalse(bad_t58["T58"]["ok"])

    def test_review_2026_12_20_invalid_object_and_clock_regressions(self):
        import json
        from evaluations import j29_customer_delivery as j29
        from evaluations import j29_harness as j29h

        base = build_j29_delivery_source()
        short = j29._build_j29_short_delivery_source(120)
        self.assertNotEqual(short["scope"]["branch"], base["scope"]["branch"])
        self.assertNotEqual(short["schedule"][0]["id"], base["schedule"][0]["id"])

        for name, mutate, fn in [
            ("grant_above_contract_full", lambda d: d["grants"][1].__setitem__("cumulative_bbl", 401), replay_j29_delivery),
            ("grant_above_contract_short", lambda d: d["grants"][1].__setitem__("cumulative_bbl", 401), replay_j29_partial_service),
            ("null_truck_full", lambda d: d["loads"][0].__setitem__("truck", None), replay_j29_delivery),
            ("empty_truck_short", lambda d: d["loads"][0].__setitem__("truck", "   "), replay_j29_partial_service),
            ("bad_assay_resolution_full", lambda d: d["assays"][0].__setitem__("resolution", "ppm;degC;index;percent"), replay_j29_delivery),
            ("bad_assay_resolution_short", lambda d: d["assays"][0].__setitem__("resolution", "ppm;degC;index;percent"), replay_j29_partial_service),
            ("bad_assay_method_full", lambda d: d["assays"][0].__setitem__("method", "unverified-guess"), replay_j29_delivery),
            ("bad_assay_method_short", lambda d: d["assays"][0].__setitem__("method", "unverified-guess"), replay_j29_partial_service),
            ("cancelled_schedule_full", lambda d: d["schedule"][1].__setitem__("state", "cancelled"), replay_j29_delivery),
            ("cancelled_schedule_short", lambda d: d["schedule"][1].__setitem__("state", "cancelled"), replay_j29_partial_service),
            ("bad_schedule_authority_full", lambda d: d["schedule"][0].__setitem__("authority", "customer"), replay_j29_delivery),
            ("bad_schedule_authority_short", lambda d: d["schedule"][0].__setitem__("authority", "customer"), replay_j29_partial_service),
            ("wrong_grant_role_full", lambda d: d["grants"][1].__setitem__("authority", "planner"), replay_j29_delivery),
            ("wrong_grant_role_short", lambda d: d["grants"][1].__setitem__("authority", "planner"), replay_j29_partial_service),
            ("schedule_draw_mismatch_full", lambda d: d["schedule"][0].__setitem__("first_bbl", 1), replay_j29_delivery),
            ("schedule_draw_mismatch_short", lambda d: d["schedule"][0].__setitem__("first_bbl", 1), replay_j29_partial_service),
            ("rejected_contract_full", lambda d: d["contract"].__setitem__("title", "rejected"), replay_j29_delivery),
            ("rejected_contract_short", lambda d: d["contract"].__setitem__("title", "rejected"), replay_j29_partial_service),
            ("draft_contract_full", lambda d: d["contract"].__setitem__("title", "draft"), replay_j29_delivery),
            ("canceled_contract_full", lambda d: d["contract"].__setitem__("title", "canceled"), replay_j29_delivery),
            ("short_loads_raises_value_error", lambda d: d["loads"].pop(), replay_j29_delivery),
        ]:
            cand = copy.deepcopy(short if fn is replay_j29_partial_service else base)
            mutate(cand)
            with self.subTest(name=name), self.assertRaises(ValueError):
                fn(encode_canonical_ascii(cand))

        # _verify_grant_chain_ok agrees on authority and opening - heel ceiling.
        bad_auth = copy.deepcopy(base)
        bad_auth["grants"][1]["authority"] = "planner"
        self.assertFalse(_verify_grant_chain_ok(bad_auth))
        over_heel = copy.deepcopy(base)
        over_heel["contract"]["bbl"] = 1200
        over_heel["grants"][1]["cumulative_bbl"] = 1150  # > opening(1200) - heel(80) == 1120
        self.assertFalse(_verify_grant_chain_ok(over_heel))

        # validate_r01_r05_bundle fails closed on non-mapping expected_scope.
        non_map = j29.validate_r01_r05_bundle(
            _valid_manifest(),
            {"j29.json": "a" * 64},
            {"j29.json": "a" * 64},
            grant_ok=True,
            cell_checks=[True],
            model_run_ok=True,
            expected_scope="not-a-mapping",
        )
        self.assertFalse(non_map["passed"])
        self.assertFalse(non_map["checks"]["R02"])

        # Recovery events match LOAD-2901-1/2 effective and recorded UTC times, and default bbl from source.
        ev1 = j29h._make_recovery_event(1)
        ev2 = j29h._make_recovery_event(2)
        ev_short_2 = j29h._make_recovery_event(2, source=short)
        self.assertEqual(ev1["effective_at_utc"], "2026-06-15T14:00:00Z")
        self.assertEqual(ev1["recorded_at_utc"], "2026-06-15T14:00:00Z")
        self.assertEqual(ev2["effective_at_utc"], "2026-06-15T16:30:00Z")
        self.assertEqual(ev2["recorded_at_utc"], "2026-06-15T16:30:00Z")
        self.assertEqual(json.loads(ev_short_2["payload_json"])["bbl"], 120)

        # Unrelated manifest fails R01-R05 controls.
        unrelated = dict(j29h._expected_j29_manifest(), world="WORLD-X", period="2026-05", branch="BRANCH-X", order="ORDER-X")
        with patch.object(j29h, "_expected_j29_manifest", return_value=unrelated):
            r_bad = j29h.run_j29_r01_r05_controls()
            self.assertFalse(r_bad["all_controls_ok"])
            self.assertFalse(r_bad["passing_sample"]["checks"]["R02"])

    def test_r11_t30_recovery_and_evidence_package(self):
        with tempfile.TemporaryDirectory(prefix="ppc-test-j29-") as tmp:
            rec = run_j29_r11_t30_recovery_check(tmp)
            self.assertTrue(rec["all_ok"], msg=rec)
            self.assertEqual(len(rec["cases"]), 4)
            for case in rec["cases"]:
                first = case["retry_order"][0]
                self.assertTrue(case["staged_provenance_ok"])
                self.assertTrue(case["staged_clocks_ok"])
                self.assertEqual(case["seq_after_first"], first)
                self.assertEqual(
                    case["second_publish_status"],
                    "PUBLISHED" if first == 1 else "IDEMPOTENT_ALREADY_PUBLISHED",
                )
                self.assertTrue(case["delta_after_first"]["ok"])
                self.assertTrue(case["delta_pre_retry"]["ok"])
                self.assertTrue(case["delta_post_retry"]["ok"])
                self.assertEqual(case["delta_post_retry"]["log_count"], 2)
                self.assertTrue(case["delta_post_retry"]["provenance_ok"])
                self.assertTrue(case["delta_after_reopen"]["ok"])
            self.assertEqual(rec["missing_leg_check"]["status"], "BALANCE_WITHHELD")
            self.assertEqual(
                rec["missing_leg_check"]["missing_keys"],
                [f"DK:{BRANCH_ID}:LOAD-2901-2"],
            )
            self.assertTrue(all(s["ok"] for s in rec["shared_db_isolation_checks"]))
            self.assertEqual(len(rec["shared_db_isolation_checks"]), 2)

            pkg = build_j29_evidence_package(Path(tmp) / "pkg")
            self.assertEqual(pkg["classification"], CLASSIFICATION)
            self.assertEqual(pkg["approval_status"], APPROVAL_STATUS)
            self.assertIsInstance(pkg["checked_revision_dirty"], bool)
            self.assertEqual(pkg["governance"]["custodians"], OWNER_PENDING)
            self.assertEqual(pkg["governance"]["signatories"], OWNER_PENDING)
            self.assertEqual(pkg["governance"]["inspection_permission"], OWNER_PENDING)
            self.assertEqual(pkg["governance"]["signatures"], OWNER_PENDING)
            self.assertTrue(pkg["r01_r05_controls"]["all_controls_ok"])
            self.assertTrue(pkg["r01_r05_controls"]["unrelated_manifest_rejected"])
            self.assertTrue(pkg["v05_paired_transfers"]["all_ok"])
            self.assertTrue(pkg["v05_paired_transfers"]["per_node_ok"])
            self.assertEqual(pkg["v05_paired_transfers"]["rack_closing_bbl"], 800)
            self.assertNotIn("TK-REF-A-ULSD", pkg["v05_paired_transfers"]["passing_batch"]["final_balances_kg"])
            self.assertTrue(pkg["v05_paired_transfers"]["customer_legs_closed"])
            self.assertEqual(len(pkg["v05_paired_transfers"]["customer_leg_timestamps_utc"]), 2)
            self.assertEqual(
                pkg["v05_paired_transfers"]["negative_controls"]["atomic_rollback"]["rolled_back_legs"],
                ["LEG-DISP-LOAD-2901-1", "LEG-DISP-LOAD-2901-2-FAIL"],
            )
            self.assertTrue(pkg["r11_t30_recovery"]["all_ok"])
            self.assertTrue(pkg["t58_t60_checks"]["all_ok"])
            self.assertTrue(pkg["t58_t60_checks"]["T58"]["duplicate_leg_rejected"])
            self.assertTrue(pkg["t58_t60_checks"]["T58"]["duplicate_posting_rejected"])
            self.assertIn("short_source_bytes_sha256", pkg)
            self.assertIn("history_scope_note", pkg)
            self.assertEqual(pkg["shared_backcasting_control"]["order_id"], "ORD-CTRL-01")
            self.assertEqual(pkg["shared_backcasting_control"]["corrected_contribution_cents"], 280_000)
            self.assertTrue(pkg["shared_backcasting_control"]["control_line_unchanged"])
            sub_recs = pkg["partial_service_comparison"]["substitute_purchase_records"]
            self.assertNotEqual(sub_recs["full_80_bbl"]["branch"], sub_recs["partial_50_bbl"]["branch"])
            for rec_item in (sub_recs["full_80_bbl"], sub_recs["partial_50_bbl"]):
                self.assertEqual(rec_item["record_type"], "COUNTERFACTUAL_RESTORATION_CALCULATION")
                self.assertFalse(rec_item["is_source_transaction"])
                self.assertEqual(rec_item["evidence_status"], "UNAPPROVED_COUNTERFACTUAL_NO_SOURCE_RECORDS")
                self.assertEqual(rec_item["order_id"], ORDER_ID)
                self.assertEqual(rec_item["source_order_id"], ORDER_ID)
                self.assertEqual(rec_item["shortfall_penalty_cents_bbl"], SHORTFALL_PENALTY_CENTS_BBL)
                self.assertIsNone(rec_item["purchase_order_id"])
                self.assertIsNone(rec_item["supplier_lot_id"])
                self.assertIsNone(rec_item["assay_clearance_id"])
                self.assertIsNone(rec_item["receipt_id"])
                self.assertIsNone(rec_item["penalty_posting_id"])
                self.assertIsNone(rec_item["revised_close_id"])
            self.assertEqual(
                sub_recs["full_80_bbl"]["short_source_bytes_sha256"],
                pkg["short_source_bytes_sha256"],
            )
            # Reconcile prior_close (POS-2901-S3, 438_500) + counterfactual_postings == revised_close_contribution_cents.
            prior_contrib = pkg["short_delivery_replay"]["books"]["paid"]["contribution_cents"]
            self.assertEqual(prior_contrib, 438_500)
            for rec_item in (sub_recs["full_80_bbl"], sub_recs["partial_50_bbl"]):
                sales = sum(p["cents"] for p in rec_item["counterfactual_postings"] if p["credit"] == "sales")
                costs = sum(p["cents"] for p in rec_item["counterfactual_postings"] if p["debit"] in ("cost", "penalty"))
                self.assertEqual(prior_contrib + sales - costs, rec_item["revised_close_contribution_cents"])
            self.assertEqual(pkg["short_delivery_replay"]["delivered_bbl"], 320)
            self.assertEqual(pkg["short_delivery_replay"]["shortfall_bbl"], 80)
            self.assertTrue(pkg["partial_service_comparison"]["full_restoration"]["service_restored_after"])
            self.assertFalse(pkg["partial_service_comparison"]["partial_restoration"]["service_restored_after"])
            self.assertTrue(pkg["checks_not_run"])


class TestJ29CrossHairModule(unittest.TestCase):
    def test_crosshair_check_j29_delivery_clean(self):
        repo_root = Path(__file__).resolve().parents[1]
        ch_path = repo_root / "verification" / "crosshair" / "check_j29_delivery.py"
        ch_src = ch_path.read_text(encoding="utf-8")
        expected_post_lines: dict[int, str] = {}
        for node in ast.parse(ch_src).body:
            if isinstance(node, ast.FunctionDef) and node.name.startswith("prop_"):
                doc = ast.get_docstring(node, clean=False)
                self.assertIsNotNone(doc, msg=f"Missing docstring in {node.name}")
                doc_node = node.body[0]
                fn_post_lines = []
                for offset, doc_line in enumerate(doc.splitlines()):
                    if doc_line.lstrip().startswith("post:"):
                        lineno = doc_node.lineno + offset
                        fn_post_lines.append(lineno)
                        expected_post_lines[lineno] = node.name
                self.assertTrue(fn_post_lines, msg=f"{node.name} missing post:")
        self.assertEqual(len(expected_post_lines), 14)

        cmd = [
            "uv",
            "run",
            "--quiet",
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
            "--per_condition_timeout=30",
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
        stderr_lower = proc.stderr.lower()
        self.assertNotIn("error:", stderr_lower, msg=proc.stderr)
        self.assertNotIn("traceback", stderr_lower, msg=proc.stderr)

        confirmed_lines: list[int] = []
        line_re = re.compile(
            r"^(?:.*/)?verification/crosshair/check_j29_delivery\.py:(\d+): info: Confirmed over all paths\.$"
        )
        for raw_line in proc.stdout.splitlines():
            if not raw_line.strip():
                continue
            match = line_re.fullmatch(raw_line)
            self.assertIsNotNone(match, msg=f"Unexpected CrossHair output line: {raw_line!r}")
            confirmed_lines.append(int(match.group(1)))

        self.assertEqual(len(confirmed_lines), len(set(confirmed_lines)), msg=f"Duplicate line in {confirmed_lines}")
        self.assertEqual(sorted(confirmed_lines), sorted(expected_post_lines.keys()), msg=proc.stdout)


class TestJ29HardeningTicket201(unittest.TestCase):
    def test_pure_stdlib_boundary_enforced(self):
        path = Path(__file__).resolve().parents[1] / "evaluations" / "j29_customer_delivery.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        forbidden = {"os", "subprocess", "tempfile", "pathlib", "sys", "deltalake", "duckdb", "pyarrow", "z3", "numpy", "pandas"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(alias.name.split(".")[0], forbidden)
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertNotIn(node.module.split(".")[0], forbidden)

    def test_closed_schema_and_raw_dict_rejection(self):
        base = build_j29_delivery_source()
        for label, mutate in [
            ("top_extra", lambda d: d.__setitem__("unexpected", 1)),
            ("scope_extra", lambda d: d["scope"].__setitem__("extra", "x")),
            ("contract_extra", lambda d: d["contract"].__setitem__("extra", "x")),
            ("contract_missing_penalty", lambda d: d["contract"].pop("shortfall_penalty_cents_bbl")),
            ("proposal_extra", lambda d: d["proposal"].__setitem__("extra", True)),
            ("load_extra", lambda d: d["loads"][0].__setitem__("extra", 1)),
            ("posting_extra", lambda d: d["postings"][0].__setitem__("extra", 1)),
            ("cust_07_collision", lambda d: d["scope"].__setitem__("customer", "CUST-07")),
            ("wrong_penalty", lambda d: d["contract"].__setitem__("shortfall_penalty_cents_bbl", 725)),
        ]:
            cand = copy.deepcopy(base)
            mutate(cand)
            with self.subTest(label=label), self.assertRaises(ValueError):
                parse_j29_source(cand)

        cutoff = "2026-06-15T17:00:00-05:00"
        for fn in (
            lambda d: verify_j29_quality_and_identity(d),
            lambda d: verify_j29_causality(d),
            lambda d: verify_j29_tickets_exact(d),
            lambda d: verify_j29_positions(d),
            lambda d: check_decision_view_immutability(d, cutoff),
            lambda d: evaluate_t60_decision_view([], d, cutoff),
        ):
            with self.assertRaisesRegex(ValueError, "expected validated J29Source"):
                fn(base)

        # J29Source is deeply immutable (blocks nested mutation via _data) and rejects whitespace in positions/postings.
        parsed = parse_j29_source(base)
        with self.assertRaises(TypeError):
            parsed._data["grants"][1]["cumulative_bbl"] = 1
        with self.assertRaises(TypeError):
            parsed._data["scope"]["customer"] = "CUST-07"
        ws_posting = copy.deepcopy(base)
        ws_posting["postings"][0]["debit"] = " cost "
        with self.assertRaises(ValueError):
            parse_j29_source(ws_posting)
        ws_position = copy.deepcopy(base)
        ws_position["positions"][0]["id"] = " POS-1 "
        with self.assertRaises(ValueError):
            parse_j29_source(ws_position)

    def test_recheck_witnesses_ticket_201(self):
        from evaluations import j29_harness as j29h

        full = build_j29_delivery_source()
        short = _build_j29_short_delivery_source(120)
        self.assertEqual(full["contract"]["shortfall_penalty_cents_bbl"], SHORTFALL_PENALTY_CENTS_BBL)
        self.assertEqual(short["contract"]["shortfall_penalty_cents_bbl"], SHORTFALL_PENALTY_CENTS_BBL)

        # no_early_credit
        early = copy.deepcopy(full)
        early["credit"]["delivered"] = "2026-06-15T16:59:00-05:00"
        with self.assertRaisesRegex(ValueError, "source clocks"):
            parse_j29_source(early)
        with self.assertRaisesRegex(ValueError, "expected validated J29Source"):
            check_decision_view_immutability(early, "2026-06-15T17:00:00-05:00")

        # proposal_must_be_conditional & source states & slot_sequence
        for label, target, field, bad_val in [
            ("proposal_status", "proposal", "status", "executed"),
            ("proposal_conditional", "proposal", "conditional", False),
            ("pending_status", "pending", "status", "released"),
            ("lab_order_request", "lab_order", "request", "cancelled"),
            ("dispute_reason", "dispute", "reason", "quantity"),
            ("slot_1", "loads", "slot", 1),
            ("slot_3", "loads", "slot", 3),
        ]:
            for doc in (full, short):
                mut = copy.deepcopy(doc)
                node = mut["loads"][1] if target == "loads" else mut[target]
                node[field] = bad_val
                with self.subTest(label=label, branch=doc["scope"]["branch"]), self.assertRaises(ValueError):
                    parse_j29_source(mut)

        # Two-step clearance (Q9) on both full and short, plus short <= 20 bbl guard.
        for doc in (full, short):
            mut = copy.deepcopy(doc)
            mut["grants"][0]["cumulative_bbl"] = 400
            with self.assertRaisesRegex(ValueError, "two-step clearance"):
                parse_j29_source(mut)
        for small_bbl in (1, 10, 20):
            small_short = _build_j29_short_delivery_source(small_bbl)
            replay_j29_partial_service(encode_canonical_ascii(small_short))
            self.assertLess(small_short["grants"][0]["cumulative_bbl"], 200 + small_bbl)

        # same_terminal & consistent_scope & CUST-07 in R02
        ok, reasons = check_scope_compatibility(full["scope"], short["scope"], allow_different_branch=True)
        self.assertTrue(ok, msg=reasons)
        for field, bad_val in [("purpose", "real-dispatch"), ("contract", "WITHDRAWN"), ("terminal", "TERM-01")]:
            bad_scope = {**short["scope"], field: bad_val}
            ok, reasons = check_scope_compatibility(full["scope"], bad_scope, allow_different_branch=True)
            self.assertFalse(ok)
            self.assertIn(f"MISMATCH_{field.upper()}", reasons)
        r02_cust07 = validate_r01_r05_bundle(
            {**j29h._expected_j29_manifest(), "customer": "CUST-07"},
            {"j29.json": "a" * 64}, {"j29.json": "a" * 64}, True, [True], True,
            expected_scope=full["scope"], expected_lot=LOT_ID,
        )
        self.assertFalse(r02_cust07["passed"])
        self.assertIn("R02_CUSTOMER_COLLISION", r02_cust07["rejections"])

        # Microsecond UTC precision preserved (Q8)
        frac = copy.deepcopy(full)
        frac["loads"][1]["recorded"] = frac["loads"][1]["delivered"] = "2026-06-15T11:30:00.750000-05:00"
        parse_j29_source(frac)
        ev = j29h._make_recovery_event(2, source=frac)
        self.assertEqual(ev["recorded_at_utc"], "2026-06-15T16:30:00.75Z")
        self.assertEqual(format_canonical_utc("2026-06-15T16:30:00.750000Z"), "2026-06-15T16:30:00.75Z")

    def test_hypothesis_j29_closed_schema_and_microseconds(self):
        from hypothesis import given, settings, strategies as st

        @settings(max_examples=40, deadline=None)
        @given(st.integers(min_value=1, max_value=200))
        def check_short_variant(second_bbl: int) -> None:
            short = _build_j29_short_delivery_source(second_bbl)
            res = replay_j29_partial_service(encode_canonical_ascii(short))
            self.assertEqual(res["delivered_bbl"], 200 + second_bbl)
            self.assertEqual(res["shortfall_bbl"], 200 - second_bbl)
            self.assertLess(short["grants"][0]["cumulative_bbl"], 200 + second_bbl)

        @settings(max_examples=40, deadline=None)
        @given(st.integers(min_value=0, max_value=999_999))
        def check_utc_microsecond_roundtrip(micro: int) -> None:
            ts = f"2026-06-15T16:30:00.{micro:06d}Z"
            canon = format_canonical_utc(ts)
            self.assertEqual(format_canonical_utc(canon), canon)
            if micro == 0:
                self.assertEqual(canon, "2026-06-15T16:30:00Z")
            else:
                self.assertFalse(canon.endswith("0Z"))

        @settings(max_examples=40, deadline=None)
        @given(st.text(min_size=1, max_size=12))
        def check_extra_scope_key_rejected(extra_key: str) -> None:
            base = build_j29_delivery_source()
            if extra_key in base["scope"]:
                return
            base["scope"][extra_key] = "unexpected"
            with self.assertRaises(ValueError):
                parse_j29_source(base)

        check_short_variant()
        check_utc_microsecond_roundtrip()
        check_extra_scope_key_rejected()


class TestJ29HardeningTicket202(unittest.TestCase):
    def test_v05_derives_per_node_balances_from_source(self):
        from fractions import Fraction
        from evaluations.j29_customer_delivery import LOAD_BBL, LOAD_MASS_KG_EXACT
        from evaluations import j29_harness as j29h

        full = build_j29_delivery_source()
        plus100 = copy.deepcopy(full)
        plus100["rack"]["opening_bbl"] += 100
        for row in plus100["loads"]:
            row["remaining_bbl"] += 100
        short = _build_j29_short_delivery_source(120)

        v_full = j29h.run_j29_v05_paired_transfer_check(full)
        v_plus100 = j29h.run_j29_v05_paired_transfer_check(plus100)
        v_short = j29h.run_j29_v05_paired_transfer_check(short)

        for label, res, exp_rack_bbl, exp_cust_bbl in (
            ("full", v_full, 800, 400),
            ("plus100", v_plus100, 900, 400),
            ("short", v_short, 880, 320),
        ):
            with self.subTest(case=label):
                self.assertTrue(res["all_ok"], msg=res)
                self.assertTrue(res["per_node_ok"])
                self.assertEqual(res["rack_closing_bbl"], exp_rack_bbl)
                self.assertNotIn("TK-REF-A-ULSD", res["passing_batch"]["final_balances_kg"])
                expected_cust_kg = round(float(exp_cust_bbl * Fraction(LOAD_MASS_KG_EXACT) / LOAD_BBL), 6)
                self.assertAlmostEqual(
                    res["passing_batch"]["final_balances_kg"][CUSTOMER_ID],
                    expected_cust_kg,
                    places=5,
                )
        self.assertGreater(
            v_plus100["passing_batch"]["final_balances_kg"]["TERM-03"],
            v_full["passing_batch"]["final_balances_kg"]["TERM-03"],
        )

    def test_recovery_branch_isolation_and_microsecond_roundtrip(self):
        from contextlib import closing
        from evaluations import j29_harness as j29h
        from integration.outbox_inbox_service import AtomicStagingInboxService

        full = build_j29_delivery_source()
        full["loads"][1]["recorded"] = full["loads"][1]["delivered"] = "2026-06-15T11:30:00.750000-05:00"
        short = _build_j29_short_delivery_source(120)

        for first, second in ((full, short), (short, full)):
            with tempfile.TemporaryDirectory(prefix="ppc-j29-iso-") as tmp:
                with closing(AtomicStagingInboxService(Path(tmp) / "shared.db")) as db:
                    outcomes = [
                        db.consume_event(j29h._make_recovery_event(k, source=doc)).status
                        for doc in (first, second)
                        for k in (1, 2)
                    ]
                    self.assertEqual(outcomes, ["APPLIED", "APPLIED", "APPLIED", "APPLIED"])
                    self.assertEqual(db.staging_count(), 4)
                    self.assertEqual(db.quarantine_count(), 0)
                    row = db.conn.execute(
                        "SELECT recorded_at_utc FROM silver_staging WHERE delivery_key = ?",
                        (f"DK:{full['scope']['branch']}:LOAD-2901-2",),
                    ).fetchone()
                    self.assertEqual(row[0], "2026-06-15T16:30:00.75Z")

    def test_substitute_order_collision_with_control_rejected(self):
        import json
        from evaluations import j29_harness as j29h

        full = build_j29_delivery_source()
        short = _build_j29_short_delivery_source(120)
        swapped = json.loads(encode_canonical_ascii(short).replace(full["contract"]["id"].encode("ascii"), b"ORD-CTRL-01"))
        with tempfile.TemporaryDirectory(prefix="ppc-j29-sub-") as tmp:
            with patch.object(j29h, "_build_j29_short_delivery_source", return_value=swapped):
                with self.assertRaisesRegex(ValueError, "does not match parent order|collides with control order"):
                    j29h.build_j29_evidence_package(tmp)


class TestJ29HardeningTicket203(unittest.TestCase):
    def test_r01_r05_requires_external_full_scope_and_lot(self):
        manifest = _valid_manifest()
        files = {"j29.json": "0" * 64}
        scope = build_j29_delivery_source()["scope"]
        res_missing = validate_r01_r05_bundle(manifest, files, files, True, [True], True)
        self.assertFalse(res_missing["passed"])
        self.assertIn("R02_MISSING_EXPECTED_SCOPE", res_missing["rejections"])
        self.assertIn("R02_MISSING_EXPECTED_LOT", res_missing["rejections"])
        for key, bad_val in [
            ("terminal", "TERM-01"),
            ("site", "SITE-REF-B"),
            ("customer", "OTHER"),
            ("contract", "WITHDRAWN"),
            ("purpose", "another-purpose"),
        ]:
            with self.subTest(field=key):
                res = validate_r01_r05_bundle(
                    {**manifest, key: bad_val}, files, files, True, [True], True,
                    expected_scope=scope, expected_lot=LOT_ID,
                )
                self.assertFalse(res["passed"])
                self.assertFalse(res["checks"]["R02"])

    def test_t59_rejects_duplicate_expected_keys(self):
        from evaluations.j29_harness import _check_expected_delivery_keys

        res = _check_expected_delivery_keys(
            ["2026-06-15:ORD:G1:POD-1", "2026-06-15:ORD:G1:POD-1"],
            ["2026-06-15:ORD:G1:POD-1"],
        )
        self.assertEqual(res["status"], "BALANCE_WITHHELD")
        self.assertEqual(res["duplicate_expected_keys"], ["2026-06-15:ORD:G1:POD-1"])

    def test_t60_attribution_timeliness_and_digest(self):
        parsed = parse_j29_source(build_j29_delivery_source())
        cutoff = "2026-06-15T17:00:00-05:00"
        base_msg = {
            "msg_id": "WHY-1",
            "kind": "rationale",
            "is_copy": False,
            "present": True,
            "seen": True,
            "rationale_text": "Wait for clearance.",
            "order": parsed.scope["order"],
            "branch": parsed.scope["branch"],
            "recipient": "rack-scheduler",
            "decision_id": "DEC-J29-SLOT-2",
            "delivered": "2026-06-15T09:04:00-05:00",
            "seen_at": "2026-06-15T09:05:00-05:00",
        }
        good = evaluate_t60_decision_view([base_msg], parsed, cutoff, expected_recipient="rack-scheduler", expected_decision_id="DEC-J29-SLOT-2")
        self.assertTrue(good["reliance_complete"])
        flipped = evaluate_t60_decision_view([{**base_msg, "rationale_text": "Do not wait."}], parsed, cutoff)
        self.assertNotEqual(good["snapshot_sha256"], flipped["snapshot_sha256"])
        for label, patch_msg in [
            ("wrong_order", {"order": "ORD-CTRL-01"}),
            ("wrong_branch", {"branch": "other-branch"}),
            ("next_day_seen_at", {"seen_at": "2026-06-16T09:05:00-05:00"}),
            ("seen_before_delivered", {"seen_at": "2026-06-15T09:00:00-05:00"}),
            ("missing_decision_id", {"decision_id": None}),
            ("wrong_recipient", {"recipient": "other"}),
        ]:
            with self.subTest(case=label):
                bad = evaluate_t60_decision_view(
                    [{**base_msg, **patch_msg}], parsed, cutoff,
                    expected_recipient="rack-scheduler", expected_decision_id="DEC-J29-SLOT-2",
                )
                self.assertFalse(bad["reliance_complete"])
                self.assertIn("WHY-1", bad["unattributed_rationales"])

    def test_saved_oracle_stripped_digests_flips_stale(self):
        import json
        from scripts import verification_report as vr

        with tempfile.TemporaryDirectory(prefix="ppc-vr-j29-") as tmp:
            root = Path(tmp)
            oracle = root / "oracle.py"
            oracle.write_bytes(b"def replay(x): return {}\n")
            mod = root / "evaluations" / "j29_customer_delivery.py"
            mod.parent.mkdir(parents=True)
            mod.write_bytes(b"# module\n")
            oracle_sha = vr.sha256(oracle.read_bytes())
            mod_sha = vr.sha256(mod.read_bytes())
            with (
                patch.object(vr, "ROOT", root),
                patch.object(vr, "git", side_effect=lambda *a: str(root / "runs") if "--git-path" in a else ("a" * 40 if "HEAD" in a else "")),
                patch.object(vr, "tree_digest", return_value="d" * 64),
            ):
                p = vr.start("checks", ["j29-oracle-live"])
                vr.record(
                    p, "j29-oracle-live", status="passed", tool="Python", version="3.12",
                    command=["python3", "-m", "unittest"],
                    inputs={"evaluations/j29_customer_delivery.py": mod_sha},
                    started_ns=0,
                    oracle_path=str(oracle),
                    oracle_sha256=oracle_sha,
                    oracle_git_revision=None,
                    oracle_git_dirty=None,
                    input_digests={"full_source_sha256": "1" * 64, "j29_module_sha256": mod_sha},
                )
                vr.finish(p, 0)
                self.assertEqual(vr.read_saved(p)["status"], "cached")
                data = json.loads(p.read_text(encoding="utf-8"))
                data["results"]["j29-oracle-live"].pop("input_digests")
                p.write_text(json.dumps(data), encoding="utf-8")
                self.assertEqual(vr.read_saved(p)["status"], "stale")
                data["results"]["j29-oracle-live"]["input_digests"] = {"full_source_sha256": "1" * 64, "j29_module_sha256": mod_sha}
                data["results"]["j29-oracle-live"]["input_sha256"] = {}
                p.write_text(json.dumps(data), encoding="utf-8")
                self.assertEqual(vr.read_saved(p)["status"], "stale")


if __name__ == "__main__":
    unittest.main()
