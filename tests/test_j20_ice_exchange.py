"""Hermetic verification tests for J20 (#140): 22-tag PPC -> ICE exchange crosswalk and rules."""
from __future__ import annotations

import ast
import math
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from evaluations.j20_ice_exchange_verification import (
    _verify_live_ice_broker_exchange,
    run_j20_verification,
)
from ot.j20_ice_crosswalk import (
    ICE_DYNAMIC_ALIAS_NOTE,
    LatestSampleStore,
    LatestSampleStoreError,
    NATIVE_UNIT_FAMILIES,
    PPC_V1_SEQ_WRAP_NOTE,
    build_refinery_a_crosswalk,
    compare_raw_and_severity,
    convert_tag_value,
    map_raw_status_to_severity,
    next_bd_seq,
    next_sparkplug_seq,
    verify_sparkplug_session_frames,
)
from ot.sparkplug_ice_pipeline import SparkplugOTPublisher

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestJ20IceCrosswalk(unittest.TestCase):
    def test_crosswalk_22_tags_7_units_and_cadences(self) -> None:
        rows = build_refinery_a_crosswalk()
        self.assertEqual(len(rows), 22)
        self.assertEqual([r["destination_alias"] for r in rows], list(range(1, 23)))
        self.assertEqual(len({r["source_id"] for r in rows}), 22)
        self.assertEqual(len({r["uns_topic"] for r in rows}), 22)

        unit_pairs = {(r["source_unit"], r["canonical_unit"]) for r in rows}
        expected_pairs = {(src, canon) for _n, src, canon, _f in NATIVE_UNIT_FAMILIES}
        self.assertEqual(unit_pairs, expected_pairs)
        self.assertEqual(len(unit_pairs), 7)

        cadence_1s = [r for r in rows if r["sample_seconds"] == 1]
        cadence_60s = [r for r in rows if r["sample_seconds"] == 60]
        self.assertEqual(len(cadence_1s), 3)
        self.assertEqual(len(cadence_60s), 19)

        expected_factors = {src: factor for _n, src, _c, factor in NATIVE_UNIT_FAMILIES}
        for row in rows:
            self.assertEqual(row["datatype"], "Double")
            self.assertEqual(len(row["uns_topic"].split("/")), 7)
            self.assertEqual(
                row["quality_map"],
                {"0x00000000": "Good", "0x40000000": "Uncertain", "0x80000000": "Bad"},
            )
            self.assertAlmostEqual(row["factor"], expected_factors[row["source_unit"]], places=15)
            lo, hi = row["eu_range"]
            self.assertAlmostEqual(row["deadband_eu"], (hi - lo) * row["deadband_pct"] / 100.0, places=12)
            self.assertEqual(row["ice_dynamic_alias_note"], ICE_DYNAMIC_ALIAS_NOTE)

    def test_convert_tag_value_validation(self) -> None:
        self.assertAlmostEqual(convert_tag_value(140.0, 100.0), 14000.0, places=9)
        for bad_val in (True, False, float("nan"), float("inf"), "12"):
            with self.assertRaises(ValueError):
                convert_tag_value(bad_val, 1.0)  # type: ignore[arg-type]
        for bad_factor in (True, 0.0, -1.0, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                convert_tag_value(1.0, bad_factor)  # type: ignore[arg-type]

    def test_seq_and_bd_seq_wrap_vs_ppc_v1_discrepancy(self) -> None:
        self.assertEqual(next_sparkplug_seq(254), 255)
        self.assertEqual(next_sparkplug_seq(255), 0)
        self.assertEqual(next_sparkplug_seq(0), 1)
        self.assertEqual(next_bd_seq(0), 1)
        self.assertEqual(next_bd_seq(255), 0)
        for bad in (True, False, -1, 256, 1.0):
            with self.assertRaises(ValueError):
                next_sparkplug_seq(bad)  # type: ignore[arg-type]
            with self.assertRaises(ValueError):
                next_bd_seq(bad)  # type: ignore[arg-type]

        # Document and prove PPC v1 ot/sparkplug_ice_pipeline.py wraps 255 -> 1 instead of 255 -> 0.
        pub = SparkplugOTPublisher({"site_id": "SITE-REF-A", "tags": []})
        pub.seq = 255
        v1_next = pub._next_data_seq()
        self.assertEqual(v1_next, 1)
        self.assertNotEqual(v1_next, next_sparkplug_seq(255))
        self.assertIn("1..255", PPC_V1_SEQ_WRAP_NOTE)

    def test_latest_sample_store_reload_history_and_corruption(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store_path = Path(td) / "store.json"
            s1 = LatestSampleStore(store_path)
            ok = s1.record(
                tag_id="REFA.HCU.PI_4103.PV",
                value=14000.0,
                unit="KPA",
                raw_status="0x00000000",
                recorded_at_utc="2026-12-19T00:00:00Z",
                published_at_utc="2026-12-19T00:00:01Z",
                seq=1,
                bd_seq=0,
                is_historical=False,
            )
            self.assertTrue(ok)

            # Historical sample must never overwrite live state.
            hist_ok = s1.record(
                tag_id="REFA.HCU.PI_4103.PV",
                value=9999.0,
                unit="KPA",
                raw_status="0x80000000",
                recorded_at_utc="2026-12-18T00:00:00Z",
                published_at_utc="2026-12-19T00:00:02Z",
                seq=2,
                bd_seq=0,
                is_historical=True,
            )
            self.assertFalse(hist_ok)

            # Fresh instance reloads identical live state.
            s2 = LatestSampleStore(store_path)
            loaded = s2.get("REFA.HCU.PI_4103.PV")
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded["value"], 14000.0)
            self.assertEqual(loaded["raw_status"], "0x00000000")
            self.assertEqual(loaded["severity"], "Good")

            # Corrupt JSON fails closed.
            corrupt_path = Path(td) / "corrupt.json"
            corrupt_path.write_text("{not valid json", encoding="utf-8")
            with self.assertRaises(LatestSampleStoreError):
                LatestSampleStore(corrupt_path)

            # 309-digit integer fails closed with LatestSampleStoreError (not OverflowError) and sets corrupt=True.
            huge_int_path = Path(td) / "huge_int.json"
            huge_int_path.write_text(
                '{"schema_version":"1.0.0","samples":{"T":{"value":' + ("9" * 310) + ',"unit":"KPA",'
                '"raw_status":"0x00000000","severity":"Good",'
                '"recorded_at_utc":"2026-12-19T00:00:00Z","published_at_utc":"2026-12-19T00:00:01Z",'
                '"seq":1,"bd_seq":0}}}',
                encoding="utf-8",
            )
            huge_store = LatestSampleStore.__new__(LatestSampleStore)
            huge_store.path = huge_int_path
            huge_store.corrupt = False
            huge_store.error = None
            huge_store._samples = {}
            with self.assertRaises(LatestSampleStoreError):
                huge_store._load()
            self.assertTrue(huge_store.corrupt)

            # Persist failure leaves in-memory state consistent with disk.
            with mock.patch.object(s2, "_persist", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    s2.record(
                        tag_id="REFA.HCU.PI_4103.PV",
                        value=15555.0,
                        unit="KPA",
                        raw_status="0x00000000",
                        recorded_at_utc="2026-12-19T00:01:00Z",
                        published_at_utc="2026-12-19T00:01:01Z",
                        seq=3,
                        bd_seq=0,
                        is_historical=False,
                    )
            after_fail = s2.get("REFA.HCU.PI_4103.PV")
            assert after_fail is not None
            self.assertEqual(after_fail["value"], 14000.0)

            # Underscore hex strings fail closed to Bad and fail severity="Good" validation.
            for bad_hex in ("0x8000_000", "0x4000_000", "0x_0000000"):
                bad_hex_path = Path(td) / f"bad_{bad_hex}.json"
                bad_hex_path.write_text(
                    '{"schema_version":"1.0.0","samples":{"T":{"value":1.0,"unit":"KPA",'
                    f'"raw_status":"{bad_hex}","severity":"Good",'
                    '"recorded_at_utc":"2026-12-19T00:00:00Z","published_at_utc":"2026-12-19T00:00:01Z",'
                    '"seq":1,"bd_seq":0}}}',
                    encoding="utf-8",
                )
                with self.assertRaises(LatestSampleStoreError):
                    LatestSampleStore(bad_hex_path)

            # Severity mismatch fails closed.
            bad_sev_path = Path(td) / "bad_sev.json"
            bad_sev_path.write_text(
                '{"schema_version":"1.0.0","samples":{"T":{"value":1.0,"unit":"KPA",'
                '"raw_status":"0x80000000","severity":"Good",'
                '"recorded_at_utc":"2026-12-19T00:00:00Z","published_at_utc":"2026-12-19T00:00:01Z",'
                '"seq":1,"bd_seq":0}}}',
                encoding="utf-8",
            )
            with self.assertRaises(LatestSampleStoreError):
                LatestSampleStore(bad_sev_path)

    def test_raw_code_vs_severity_divergence_and_transitions(self) -> None:
        self.assertEqual(map_raw_status_to_severity("0x00000000"), "Good")
        self.assertEqual(map_raw_status_to_severity("0x40000000"), "Uncertain")
        self.assertEqual(map_raw_status_to_severity("0x80000000"), "Bad")
        self.assertEqual(map_raw_status_to_severity("0x80010000"), "Bad")
        self.assertEqual(map_raw_status_to_severity("not-a-code"), "Bad")
        # PEP 515 underscore hex literals must fail closed to Bad (never parse as 28-bit Good).
        self.assertEqual(map_raw_status_to_severity("0x8000_000"), "Bad")
        self.assertEqual(map_raw_status_to_severity("0x4000_000"), "Bad")
        self.assertEqual(map_raw_status_to_severity("0x_0000000"), "Bad")

        ref = [(0.0, 100.0, "0x00000000"), (60.0, 100.0, "0x80000000"), (120.0, 100.0, "0x00000000")]
        obs_subcode = [(0.0, 100.0, "0x00000000"), (60.0, 100.0, "0x80010000"), (120.0, 100.0, "0x00000000")]
        subcode_res = compare_raw_and_severity(ref, obs_subcode)
        self.assertEqual(subcode_res["raw_quality_mismatch_count"], 1)
        self.assertEqual(subcode_res["severity_quality_mismatch_count"], 0)
        self.assertTrue(subcode_res["raw_subcode_loss_detected"])

        obs_dropped = [(0.0, 100.0, "0x00000000"), (60.0, 100.0, "0x00000000"), (120.0, 100.0, "0x00000000")]
        dropped_res = compare_raw_and_severity(ref, obs_dropped)
        self.assertEqual(dropped_res["raw_quality_mismatch_count"], 1)
        self.assertEqual(dropped_res["severity_quality_mismatch_count"], 1)
        self.assertFalse(dropped_res["raw_subcode_loss_detected"])

    def test_session_verifier_negative_controls(self) -> None:
        base = "spBv1.0/pearland-petroleum:refinery_a"
        uns = "pearland-petroleum/refinery_a/area-hcu/hcu-4b/reactor/4B/h2-partial-pressure"

        # 1. Skip NBIRTH before DBIRTH/DDATA.
        r_no_nbirth = verify_sparkplug_session_frames(
            [{"frame_type": "DBIRTH", "topic": f"{base}/DBIRTH/edge/4B", "retain": False, "seq": 1, "device_id": "4B"}]
        )
        self.assertFalse(r_no_nbirth["passed"])

        # 2. DDATA before DBIRTH.
        r_no_dbirth = verify_sparkplug_session_frames(
            [
                {"frame_type": "NBIRTH", "topic": f"{base}/NBIRTH/edge", "retain": False, "seq": 0, "bd_seq": 0},
                {"frame_type": "DDATA", "topic": f"{base}/DDATA/edge/4B", "retain": False, "seq": 1, "device_id": "4B"},
            ]
        )
        self.assertFalse(r_no_dbirth["passed"])

        # 3. retain=True on DDATA.
        r_retain_ddata = verify_sparkplug_session_frames(
            [
                {"frame_type": "NBIRTH", "topic": f"{base}/NBIRTH/edge", "retain": False, "seq": 0, "bd_seq": 0},
                {"frame_type": "DBIRTH", "topic": f"{base}/DBIRTH/edge/4B", "retain": False, "seq": 1, "device_id": "4B"},
                {"frame_type": "DDATA", "topic": f"{base}/DDATA/edge/4B", "retain": True, "seq": 2, "device_id": "4B"},
            ]
        )
        self.assertFalse(r_retain_ddata["passed"])

        # 4. Mismatched NDEATH bd_seq.
        r_bad_ndeath = verify_sparkplug_session_frames(
            [
                {"frame_type": "NBIRTH", "topic": f"{base}/NBIRTH/edge", "retain": False, "seq": 0, "bd_seq": 0},
                {"frame_type": "NDEATH", "topic": f"{base}/NDEATH/edge", "retain": False, "bd_seq": 5},
            ]
        )
        self.assertFalse(r_bad_ndeath["passed"])

        # 5. Re-birthing an already-born device without DDEATH.
        r_rebirth_no_ddeath = verify_sparkplug_session_frames(
            [
                {"frame_type": "NBIRTH", "topic": f"{base}/NBIRTH/edge", "retain": False, "seq": 0, "bd_seq": 0},
                {"frame_type": "DBIRTH", "topic": f"{base}/DBIRTH/edge/4B", "retain": False, "seq": 1, "device_id": "4B", "metrics": ["4B/a"]},
                {"frame_type": "DBIRTH", "topic": f"{base}/DBIRTH/edge/4B", "retain": False, "seq": 2, "device_id": "4B", "metrics": ["4B/a", "4B/b"]},
            ]
        )
        self.assertFalse(r_rebirth_no_ddeath["passed"])

        # 6. Historical sample published onto retained UNS topic.
        r_hist_uns = verify_sparkplug_session_frames(
            [{"frame_type": "UNS", "topic": uns, "retain": True, "is_historical": True, "value": 123.0}]
        )
        self.assertFalse(r_hist_uns["passed"])

        # 6b. Malformed UNS topics with empty segments must fail 7-level check.
        for bad_uns in ("/a//b/c/d/e/f/g/", "a/b/c/d/e/f/", "a/b//d/e/f/g"):
            r_bad_uns = verify_sparkplug_session_frames(
                [{"frame_type": "UNS", "topic": bad_uns, "retain": True, "is_historical": False, "value": 1.0}]
            )
            self.assertFalse(r_bad_uns["passed"], msg=f"Expected failure for {bad_uns!r}")

        # 6c. DDATA(is_historical=True) with NO later UNS write leaves live_uns_state untouched.
        r_hist_ddata = verify_sparkplug_session_frames(
            [
                {"frame_type": "NBIRTH", "topic": f"{base}/NBIRTH/edge", "retain": False, "seq": 0, "bd_seq": 0},
                {"frame_type": "DBIRTH", "topic": f"{base}/DBIRTH/edge/4B", "retain": False, "seq": 1, "device_id": "4B", "metrics": ["4B/p"]},
                {"frame_type": "DDATA", "topic": f"{base}/DDATA/edge/4B", "retain": False, "seq": 2, "device_id": "4B", "metrics": ["4B/p"], "is_historical": False, "uns_topic": uns, "value": 14002.0},
                {"frame_type": "DDATA", "topic": f"{base}/DDATA/edge/4B", "retain": False, "seq": 3, "device_id": "4B", "metrics": ["4B/p"], "is_historical": True, "uns_topic": uns, "value": 9999.0},
            ]
        )
        self.assertTrue(r_hist_ddata["passed"])
        self.assertEqual(r_hist_ddata["live_uns_state"][uns], 14002.0)
        self.assertEqual(r_hist_ddata["historical_count"], 1)

        # 6d. DDATA carrying an undeclared metric not in DBIRTH fails (requires DDEATH + expanded DBIRTH).
        r_undeclared = verify_sparkplug_session_frames(
            [
                {"frame_type": "NBIRTH", "topic": f"{base}/NBIRTH/edge", "retain": False, "seq": 0, "bd_seq": 0},
                {"frame_type": "DBIRTH", "topic": f"{base}/DBIRTH/edge/4B", "retain": False, "seq": 1, "device_id": "4B", "metrics": ["4B/p"]},
                {"frame_type": "DDATA", "topic": f"{base}/DDATA/edge/4B", "retain": False, "seq": 2, "device_id": "4B", "metrics": ["4B/p", "4B/new_metric"]},
            ]
        )
        self.assertFalse(r_undeclared["passed"])

        # 6e. bd_seq 255 -> 0 wrap through verify_sparkplug_session_frames.
        r_bd_wrap = verify_sparkplug_session_frames(
            [
                {"frame_type": "NBIRTH", "topic": f"{base}/NBIRTH/edge", "retain": False, "seq": 0, "bd_seq": 255},
                {"frame_type": "NDEATH", "topic": f"{base}/NDEATH/edge", "retain": False, "bd_seq": 255},
                {"frame_type": "NBIRTH", "topic": f"{base}/NBIRTH/edge", "retain": False, "seq": 0, "bd_seq": 0},
            ]
        )
        self.assertTrue(r_bd_wrap["passed"])
        self.assertEqual(r_bd_wrap["bd_seq_wraps_observed"], 1)

        # 7. Wrong seq wrap (255 -> 1 instead of 255 -> 0).
        frames = [
            {"frame_type": "NBIRTH", "topic": f"{base}/NBIRTH/edge", "retain": False, "seq": 0, "bd_seq": 0},
            {"frame_type": "DBIRTH", "topic": f"{base}/DBIRTH/edge/4B", "retain": False, "seq": 1, "device_id": "4B"},
        ]
        for s in range(2, 256):
            frames.append({"frame_type": "DDATA", "topic": f"{base}/DDATA/edge/4B", "retain": False, "seq": s, "device_id": "4B"})
        frames.append({"frame_type": "DDATA", "topic": f"{base}/DDATA/edge/4B", "retain": False, "seq": 1, "device_id": "4B"})
        r_wrong_wrap = verify_sparkplug_session_frames(frames)
        self.assertFalse(r_wrong_wrap["passed"])

        # 8. Isolated topic-to-session, wildcard, device_id coercion, and identity negative controls.
        r_wrong_device_only = verify_sparkplug_session_frames(
            [
                {"frame_type": "NBIRTH", "topic": f"{base}/NBIRTH/edge", "retain": False, "seq": 0, "bd_seq": 0},
                {"frame_type": "DBIRTH", "topic": f"{base}/DBIRTH/edge/OTHER", "retain": False, "seq": 1, "device_id": "4B"},
            ]
        )
        self.assertFalse(r_wrong_device_only["passed"])
        r_wrong_group_only = verify_sparkplug_session_frames(
            [
                {"frame_type": "NBIRTH", "topic": f"{base}/NBIRTH/edge", "retain": False, "seq": 0, "bd_seq": 0},
                {"frame_type": "DBIRTH", "topic": "spBv1.0/wrong/DBIRTH/edge/4B", "retain": False, "seq": 1, "device_id": "4B"},
            ]
        )
        self.assertFalse(r_wrong_group_only["passed"])
        r_wrong_edge = verify_sparkplug_session_frames(
            [
                {"frame_type": "NBIRTH", "topic": f"{base}/NBIRTH/edge", "retain": False, "seq": 0, "bd_seq": 0},
                {"frame_type": "DBIRTH", "topic": f"{base}/DBIRTH/wrong-edge/4B", "retain": False, "seq": 1, "device_id": "4B"},
            ]
        )
        self.assertFalse(r_wrong_edge["passed"])
        r_wrong_verb = verify_sparkplug_session_frames(
            [
                {"frame_type": "NBIRTH", "topic": f"{base}/NBIRTH/edge", "retain": False, "seq": 0, "bd_seq": 0},
                {"frame_type": "DBIRTH", "topic": f"{base}/DDATA/edge/4B", "retain": False, "seq": 1, "device_id": "4B"},
            ]
        )
        self.assertFalse(r_wrong_verb["passed"])
        r_rebirth_hijack = verify_sparkplug_session_frames(
            [
                {"frame_type": "NBIRTH", "topic": f"{base}/NBIRTH/edge", "retain": False, "seq": 0, "bd_seq": 0},
                {"frame_type": "NBIRTH", "topic": "spBv1.0/other/NBIRTH/edge2", "retain": False, "seq": 0, "bd_seq": 0},
            ]
        )
        self.assertFalse(r_rebirth_hijack["passed"])
        r_reconnect_hijack = verify_sparkplug_session_frames(
            [
                {"frame_type": "NBIRTH", "topic": f"{base}/NBIRTH/edge", "retain": False, "seq": 0, "bd_seq": 0},
                {"frame_type": "NDEATH", "topic": f"{base}/NDEATH/edge", "retain": False, "bd_seq": 0},
                {"frame_type": "NBIRTH", "topic": "spBv1.0/other/NBIRTH/edge2", "retain": False, "seq": 0, "bd_seq": 1},
            ]
        )
        self.assertFalse(r_reconnect_hijack["passed"])
        for bad_topic in (
            f"{base}/NBIRTH/ ",
            f"{base}/NBIRTH/#",
            "spBv1.0/+/NBIRTH/edge",
        ):
            r_bad_t = verify_sparkplug_session_frames(
                [{"frame_type": "NBIRTH", "topic": bad_topic, "retain": False, "seq": 0, "bd_seq": 0}]
            )
            self.assertFalse(r_bad_t["passed"], bad_topic)
        r_none_dev = verify_sparkplug_session_frames(
            [
                {"frame_type": "NBIRTH", "topic": f"{base}/NBIRTH/edge", "retain": False, "seq": 0, "bd_seq": 0},
                {"frame_type": "DBIRTH", "topic": f"{base}/DBIRTH/edge/None", "retain": False, "seq": 1, "device_id": None},
            ]
        )
        self.assertFalse(r_none_dev["passed"])
        r_padded_dev = verify_sparkplug_session_frames(
            [
                {"frame_type": "NBIRTH", "topic": f"{base}/NBIRTH/edge", "retain": False, "seq": 0, "bd_seq": 0},
                {"frame_type": "DBIRTH", "topic": f"{base}/DBIRTH/edge/4B", "retain": False, "seq": 1, "device_id": " 4B "},
            ]
        )
        self.assertFalse(r_padded_dev["passed"])

    def test_evaluation_report_sections_and_honest_untested_states(self) -> None:
        report = run_j20_verification(capture_path=None, run_live_ice=False)
        self.assertEqual(set(report.keys()), {"schema_version", "issue", "json_transport_smoke", "site_wire_capture"})

        smoke = report["json_transport_smoke"]
        self.assertEqual(smoke["status"], "LOCAL_CHECKS_ONLY_LIVE_ICE_UNTESTED")
        self.assertTrue(smoke["local_checks_passed"])
        self.assertFalse(smoke["live_ice_verified"])
        self.assertEqual(len(smoke["conversion_ledger"]), 22)
        self.assertEqual(smoke["ppc_adapter_replay"]["replayed_count"], 22)
        self.assertTrue(smoke["ppc_adapter_replay"]["raw_hex_rejected"])
        self.assertEqual(smoke["tag_count"], 22)
        self.assertEqual(smoke["cadence_counts"], {"1s": 3, "60s": 19})
        self.assertTrue(smoke["all_values_within_eu_range"])
        self.assertEqual(smoke["tk101_raw_value"], 6500.0)
        self.assertEqual(len(smoke["unit_family_checks"]), 7)
        self.assertTrue(all(smoke["unit_family_checks"].values()))
        self.assertTrue(smoke["persistence_reload_ok"])
        self.assertTrue(smoke["seq_wrap_ok"])
        self.assertTrue(smoke["bd_seq_wrap_ok"])
        self.assertEqual(smoke["bad_subcode_distinction_check"]["raw_quality_mismatch_count"], 1)
        self.assertEqual(smoke["bad_subcode_distinction_check"]["severity_quality_mismatch_count"], 0)
        self.assertTrue(smoke["bad_subcode_distinction_check"]["raw_subcode_loss_detected"])
        self.assertEqual(smoke["leak_check"]["finding_count"], 0)
        self.assertEqual(smoke["live_ice_probe"]["status"], "UNTESTED_NOT_REQUESTED")

        # Tampered conversion factor in units.yaml must fail independent physical reference check.
        with tempfile.TemporaryDirectory() as td:
            tampered_units = Path(td) / "units.yaml"
            orig_units = (REPO_ROOT / "semantic" / "adapters" / "contracts" / "ice" / "units.yaml").read_text(encoding="utf-8")
            tampered_units.write_text(orig_units.replace("conversion_to_canonical: 100.0", "conversion_to_canonical: 10.0", 1), encoding="utf-8")
            tampered_report = run_j20_verification(units_path=tampered_units, run_live_ice=False)
            self.assertFalse(tampered_report["json_transport_smoke"]["unit_family_checks"]["BAR->KPA"])
            self.assertEqual(tampered_report["json_transport_smoke"]["status"], "FAILED")

        capture = report["site_wire_capture"]
        self.assertEqual(capture["status"], "UNTESTED_CAPTURE_UNAVAILABLE")
        self.assertFalse(capture["wire_compatibility_claimed"])

    def test_optional_live_ice_reports_untested_when_repo_or_broker_missing(self) -> None:
        with mock.patch(
            "evaluations.wp7a_sibling_runtime_interop.discover_sibling_repos",
            return_value=({}, {"ice": "directory_not_found:industrial-context-engineering"}),
        ):
            r_no_repo = run_j20_verification(run_live_ice=True)
            self.assertEqual(
                r_no_repo["json_transport_smoke"]["live_ice_probe"]["status"],
                "UNTESTED_SIBLING_REPO_UNAVAILABLE",
            )
            self.assertEqual(
                r_no_repo["json_transport_smoke"]["status"],
                "LOCAL_CHECKS_ONLY_LIVE_ICE_UNTESTED",
            )

        with (
            mock.patch(
                "evaluations.wp7a_sibling_runtime_interop.discover_sibling_repos",
                return_value=({"ice": Path("/nonexistent/ice")}, {}),
            ),
            mock.patch(
                "evaluations.wp7a_sibling_runtime_interop.find_mosquitto_binary",
                return_value=None,
            ),
        ):
            r_no_broker = run_j20_verification(run_live_ice=True)
            self.assertEqual(
                r_no_broker["json_transport_smoke"]["live_ice_probe"]["status"],
                "UNTESTED_BROKER_UNAVAILABLE",
            )
            self.assertEqual(
                r_no_broker["json_transport_smoke"]["status"],
                "LOCAL_CHECKS_ONLY_LIVE_ICE_UNTESTED",
            )

    def test_verify_live_ice_broker_exchange_requires_decoded_payload_fidelity(self) -> None:
        import copy

        crosswalk = build_refinery_a_crosswalk()
        base_ts_ms = 1764460800000
        observations = [
            {"plc_tag": row["source_id"], "timestamp_utc_ms": base_ts_ms + idx * 1000}
            for idx, row in enumerate(crosswalk)
        ]
        converted_by_tag = {
            row["source_id"]: {
                "canonical_value": convert_tag_value(float(row["eu_range"][0]) + 1.0, float(row["factor"]))
            }
            for row in crosswalk
        }
        uns_payloads = {
            row["uns_topic"]: {
                "value": converted_by_tag[row["source_id"]]["canonical_value"],
                "unit": row["canonical_unit"],
                "quality": "Good",
                "timestamp_utc_ms": base_ts_ms + idx * 1000,
            }
            for idx, row in enumerate(crosswalk)
        }
        ddata_metrics = {
            row["sparkplug_metric_path"]: {
                "group_id": "pearland-petroleum:refinery_a",
                "edge_node_id": "edge-ref-a",
                "device_id": row["equipment_id"],
                "metric": {
                    "kind": "process",
                    "name": row["sparkplug_metric_path"],
                    "alias": idx + 1,
                    "datatype": "Double",
                    "unit": row["canonical_unit"],
                    "quality": "Good",
                    "is_historical": False,
                    "timestamp_utc_ms": base_ts_ms + idx * 1000,
                },
            }
            for idx, row in enumerate(crosswalk)
        }
        valid_data = {
            "conformed_count": 22,
            "published_count": 22,
            "retained_sparkplug_operational_count": 0,
            "retained_uns_topic_count": 22,
            "retained_uns_topics": sorted(uns_payloads.keys()),
            "retained_uns_payloads": copy.deepcopy(uns_payloads),
            "retained_uns_decode_errors": [],
            "live_uns_payloads": copy.deepcopy(uns_payloads),
            "live_uns_decode_errors": [],
            "live_ddata_metrics": copy.deepcopy(ddata_metrics),
            "live_ddata_decode_errors": [],
            "retained_state_count": 1,
        }
        ok = _verify_live_ice_broker_exchange(
            valid_data,
            crosswalk=crosswalk,
            converted_by_tag=converted_by_tag,
            observations=observations,
        )
        self.assertTrue(ok["passed"])

        sample_topic = crosswalk[0]["uns_topic"]
        sample_mpath = crosswalk[0]["sparkplug_metric_path"]

        # Mutated retained UNS value fails
        d_val = copy.deepcopy(valid_data)
        d_val["retained_uns_payloads"][sample_topic]["value"] += 1.0
        r_val = _verify_live_ice_broker_exchange(d_val, crosswalk=crosswalk, converted_by_tag=converted_by_tag, observations=observations)
        self.assertFalse(r_val["passed"])
        self.assertFalse(r_val["retained_uns_value_match"])

        # Wrong retained UNS unit fails
        d_unit = copy.deepcopy(valid_data)
        d_unit["retained_uns_payloads"][sample_topic]["unit"] = "BAD_UNIT"
        r_unit = _verify_live_ice_broker_exchange(d_unit, crosswalk=crosswalk, converted_by_tag=converted_by_tag, observations=observations)
        self.assertFalse(r_unit["passed"])
        self.assertFalse(r_unit["retained_uns_unit_match"])

        # Non-GOOD retained UNS quality fails
        d_qual = copy.deepcopy(valid_data)
        d_qual["retained_uns_payloads"][sample_topic]["quality"] = "BAD"
        r_qual = _verify_live_ice_broker_exchange(d_qual, crosswalk=crosswalk, converted_by_tag=converted_by_tag, observations=observations)
        self.assertFalse(r_qual["passed"])
        self.assertFalse(r_qual["retained_uns_quality_good"])

        # Wrong or bool retained UNS timestamp fails
        d_ts = copy.deepcopy(valid_data)
        d_ts["retained_uns_payloads"][sample_topic]["timestamp_utc_ms"] += 500
        r_ts = _verify_live_ice_broker_exchange(d_ts, crosswalk=crosswalk, converted_by_tag=converted_by_tag, observations=observations)
        self.assertFalse(r_ts["passed"])
        self.assertFalse(r_ts["retained_uns_timestamp_match"])

        d_bool_ts = copy.deepcopy(valid_data)
        d_bool_ts["retained_uns_payloads"][sample_topic]["timestamp_utc_ms"] = True
        r_bool_ts = _verify_live_ice_broker_exchange(d_bool_ts, crosswalk=crosswalk, converted_by_tag=converted_by_tag, observations=observations)
        self.assertFalse(r_bool_ts["passed"])
        self.assertFalse(r_bool_ts["retained_uns_timestamp_match"])

        # Retained JSON decode error fails
        d_err = copy.deepcopy(valid_data)
        d_err["retained_uns_decode_errors"] = [f"{sample_topic}: Expecting value"]
        r_err = _verify_live_ice_broker_exchange(d_err, crosswalk=crosswalk, converted_by_tag=converted_by_tag, observations=observations)
        self.assertFalse(r_err["passed"])
        self.assertFalse(r_err["decode_ok"])

        # Mutated live UNS payload fails
        d_live = copy.deepcopy(valid_data)
        d_live["live_uns_payloads"][sample_topic]["value"] += 1.0
        r_live = _verify_live_ice_broker_exchange(d_live, crosswalk=crosswalk, converted_by_tag=converted_by_tag, observations=observations)
        self.assertFalse(r_live["passed"])
        self.assertFalse(r_live["live_uns_value_match"])

        # Missing or mutated live DDATA metric fails
        d_dd_miss = copy.deepcopy(valid_data)
        del d_dd_miss["live_ddata_metrics"][sample_mpath]
        r_dd_miss = _verify_live_ice_broker_exchange(d_dd_miss, crosswalk=crosswalk, converted_by_tag=converted_by_tag, observations=observations)
        self.assertFalse(r_dd_miss["passed"])
        self.assertFalse(r_dd_miss["live_ddata_all_matched"])

        d_dd_ts = copy.deepcopy(valid_data)
        d_dd_ts["live_ddata_metrics"][sample_mpath]["metric"]["timestamp_utc_ms"] += 1
        r_dd_ts = _verify_live_ice_broker_exchange(d_dd_ts, crosswalk=crosswalk, converted_by_tag=converted_by_tag, observations=observations)
        self.assertFalse(r_dd_ts["passed"])
        self.assertFalse(r_dd_ts["live_ddata_fields_match"])

        # Unexpected DDATA property (e.g. injected value=-999.0 violating additionalProperties=false) fails
        d_dd_val = copy.deepcopy(valid_data)
        d_dd_val["live_ddata_metrics"][sample_mpath]["metric"]["value"] = -999.0
        r_dd_val = _verify_live_ice_broker_exchange(d_dd_val, crosswalk=crosswalk, converted_by_tag=converted_by_tag, observations=observations)
        self.assertFalse(r_dd_val["passed"])
        self.assertFalse(r_dd_val["live_ddata_no_unexpected_keys"])

        # Historical flag or wrong device routing on live DDATA fails
        d_dd_hist = copy.deepcopy(valid_data)
        d_dd_hist["live_ddata_metrics"][sample_mpath]["metric"]["is_historical"] = True
        r_dd_hist = _verify_live_ice_broker_exchange(d_dd_hist, crosswalk=crosswalk, converted_by_tag=converted_by_tag, observations=observations)
        self.assertFalse(r_dd_hist["passed"])
        self.assertFalse(r_dd_hist["live_ddata_fields_match"])

        d_dd_route = copy.deepcopy(valid_data)
        d_dd_route["live_ddata_metrics"][sample_mpath]["device_id"] = "WRONG-DEVICE"
        r_dd_route = _verify_live_ice_broker_exchange(d_dd_route, crosswalk=crosswalk, converted_by_tag=converted_by_tag, observations=observations)
        self.assertFalse(r_dd_route["passed"])
        self.assertFalse(r_dd_route["live_ddata_routing_match"])

        # Schema-invalid DDATA quality casing ("GOOD" instead of "Good") fails
        d_dd_qcase = copy.deepcopy(valid_data)
        d_dd_qcase["live_ddata_metrics"][sample_mpath]["metric"]["quality"] = "GOOD"
        r_dd_qcase = _verify_live_ice_broker_exchange(d_dd_qcase, crosswalk=crosswalk, converted_by_tag=converted_by_tag, observations=observations)
        self.assertFalse(r_dd_qcase["passed"])
        self.assertFalse(r_dd_qcase["live_ddata_fields_match"])

        # Duplicate alias across DDATA metrics fails
        second_mpath = crosswalk[1]["sparkplug_metric_path"]
        d_dd_alias = copy.deepcopy(valid_data)
        d_dd_alias["live_ddata_metrics"][second_mpath]["metric"]["alias"] = d_dd_alias["live_ddata_metrics"][sample_mpath]["metric"]["alias"]
        r_dd_alias = _verify_live_ice_broker_exchange(d_dd_alias, crosswalk=crosswalk, converted_by_tag=converted_by_tag, observations=observations)
        self.assertFalse(r_dd_alias["passed"])
        self.assertFalse(r_dd_alias["live_ddata_aliases_unique"])

        # Non-empty live_ddata_decode_errors fails
        d_dd_err = copy.deepcopy(valid_data)
        d_dd_err["live_ddata_decode_errors"] = ["spBv1.0/x/DDATA/e/d: JSON body routing mismatch"]
        r_dd_err = _verify_live_ice_broker_exchange(d_dd_err, crosswalk=crosswalk, converted_by_tag=converted_by_tag, observations=observations)
        self.assertFalse(r_dd_err["passed"])
        self.assertFalse(r_dd_err["decode_ok"])

    def test_ast_no_forbidden_imports_in_j20_crosswalk(self) -> None:
        forbidden = ("generators", "world_kernel", "evaluation", "hidden")
        py_file = REPO_ROOT / "ot" / "j20_ice_crosswalk.py"
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    for tok in forbidden:
                        self.assertNotIn(tok, alias.name.lower())
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    for tok in forbidden:
                        self.assertNotIn(tok, node.module.lower())
                for alias in node.names:
                    for tok in forbidden:
                        self.assertNotIn(tok, alias.name.lower())


if __name__ == "__main__":
    unittest.main()
