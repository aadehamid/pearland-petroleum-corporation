#!/usr/bin/env python3
"""WM-1c verification: SDT Historian (C4), ISA-18.2 Alarms (E2/E3/E4), ASTM LIMS (E6),
06:00/18:00 Shift Handover & CMMS, Sparkplug B Outages (PO-15/FV10), and `asyncua` OPC UA DA/Events.
"""
from __future__ import annotations

import asyncio
import dataclasses
import math
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from hypothesis import given, settings, strategies as st

from evaluations.v2_boundary_audit import load_hidden_realism_priors_v2
from generators.lims_and_ops import (
    AstmLimsSimulator,
    evaluate_lims_astm_e6,
    generate_correlated_cmms_work_orders,
    generate_shift_handover_logs,
)
from ot.alarm_manager import (
    AlarmConfig,
    ISA182AlarmManager,
    STATE_ACK_ACTIVE,
    STATE_NORMAL,
    STATE_RTN_UNACK,
    STATE_SHELVED,
    STATE_SUPPRESSED,
    STATE_UNACK_ACTIVE,
    detect_isa182_floods,
)
from ot.opcua_sparkplug_v2 import (
    QUALITY_BAD,
    QUALITY_GOOD,
    QUALITY_UNCERTAIN,
    SparkplugBOutagePublisherV2,
    run_opcua_da_and_ac_loopback,
    verify_sparkplug_trace,
)
from ot.sdt_historian import (
    CompressionConfig,
    HistorianSample,
    SwingingDoorCompressor,
    TwoStageHistorianCompressor,
    postgres_sdt_archive_ddl,
    read_sdt_parquet_archive,
    verify_sdt_bounds,
    write_sdt_parquet_archive,
)
from ot.v2_tag_contract import load_observable_ot_tags_v2


class TestWM1cSdtAlarmsLimsAndOt(unittest.TestCase):
    def test_c4_all_v2_tags_compression_config_and_two_stage_parquet_archive(self):
        v2 = load_observable_ot_tags_v2()
        for tag in v2["tags"]:
            cfg = CompressionConfig.from_v2_tag(tag)
            self.assertGreaterEqual(cfg.comp_dev_pct, 2.0 * cfg.exception_dev_pct - 1e-12)

        # Invalid strict budget (comp_dev < 2 * exc_dev) and exc_max > comp_max MUST raise
        with self.assertRaises(ValueError):
            bad_cfg = CompressionConfig("REFA.BAD.PV", 0.0, 100.0, exception_dev_pct=1.0, comp_dev_pct=1.5, comp_max_seconds=300)
            TwoStageHistorianCompressor(bad_cfg, strict_comp_dev_budget=True)
        with self.assertRaises(ValueError):
            CompressionConfig("REFA.BAD2.PV", 0.0, 100.0, exception_dev_pct=0.2, comp_dev_pct=1.0, comp_max_seconds=300, exc_max_seconds=900)
        with self.assertRaises(ValueError):
            SwingingDoorCompressor(1.0, 300).compress(
                [HistorianSample("REFA.DUP.PV", 60.0, 10.0), HistorianSample("REFA.DUP.PV", 60.0, 20.0)]
            )

        fcc_tag = next(t for t in v2["tags"] if t["tag_id"] == "REFA.FCC.TI_4002.PV")
        cfg = CompressionConfig.from_v2_tag(fcc_tag)
        pipe = TwoStageHistorianCompressor(cfg, strict_comp_dev_budget=True)

        # 24h at 60 s with slow sine + step + flat tail exceeding CompMax (28800 s) + brief BAD fault
        raw: list[HistorianSample] = []
        for k in range(1440):
            t = float(k * 60)
            if k < 400:
                v = 525.0 + 3.0 * math.sin(2.0 * math.pi * k / 180.0)
            elif k < 600:
                v = 532.0 + 0.05 * math.sin(k)
            else:
                v = 525.0  # flat for 14 hours (> CompMax = 8 hours)
            q = QUALITY_BAD if 450 <= k <= 454 else QUALITY_GOOD
            raw.append(HistorianSample(cfg.tag_id, t, v, q))

        archived, stats = pipe.compress(raw)
        audit = verify_sdt_bounds(raw, archived, cfg.comp_dev_eu, cfg.comp_max_seconds)
        self.assertTrue(audit["passed"], f"C4 failed: {audit}")
        self.assertGreater(stats["compression_ratio"], 5.0)
        self.assertLessEqual(audit["max_abs_error_eu"], cfg.comp_dev_eu + 1e-9)
        self.assertLessEqual(audit["max_archive_gap_seconds"], cfg.comp_max_seconds + 1e-9)

        # Mutant check: dropping interior archived points MUST fail verify_sdt_bounds
        mutant_archived = [archived[0], archived[-1]]
        mut_audit = verify_sdt_bounds(raw, mutant_archived, cfg.comp_dev_eu, cfg.comp_max_seconds)
        self.assertFalse(mut_audit["passed"])

        # PostgreSQL 17 DDL check (including default partition) + Parquet archive roundtrip
        ddl = postgres_sdt_archive_ddl()
        self.assertIn("CREATE TABLE IF NOT EXISTS ot_historian_sdt_archive", ddl)
        self.assertIn("PARTITION BY RANGE (archived_at_utc)", ddl)
        self.assertIn("ot_historian_sdt_archive_default", ddl)
        with tempfile.TemporaryDirectory() as td:
            manifest = write_sdt_parquet_archive(
                archived,
                Path(td),
                epoch_start_utc=datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc),
            )
            self.assertEqual(manifest["row_count"], len(archived))
            self.assertEqual(len(manifest["sha256"]), 64)
            reloaded = read_sdt_parquet_archive(Path(td) / manifest["file"])
            self.assertEqual(len(reloaded), len(archived))
            for a, b in zip(archived, reloaded):
                self.assertEqual(a.tag_id, b.tag_id)
                self.assertAlmostEqual(a.t_seconds, b.t_seconds, places=6)
                self.assertAlmostEqual(a.value, b.value, places=9)
                self.assertEqual(a.quality_code, b.quality_code)

    @settings(derandomize=True, max_examples=200, deadline=None)
    @given(
        values=st.lists(
            st.floats(min_value=-100.0, max_value=100.0, allow_nan=False, allow_infinity=False),
            min_size=5,
            max_size=60,
        ),
        comp_dev=st.floats(min_value=0.05, max_value=10.0, allow_nan=False, allow_infinity=False),
    )
    def test_c4_hypothesis_sdt_exact_reconstruction_and_compmax_bound(
        self, values: list[float], comp_dev: float
    ):
        comp_max = 300
        raw = [HistorianSample("REFA.TEST.SDT.PV", float(i * 60), v, QUALITY_GOOD) for i, v in enumerate(values)]
        sdt = SwingingDoorCompressor(comp_dev_eu=comp_dev, comp_max_seconds=comp_max)
        archived = sdt.compress(raw)
        audit = verify_sdt_bounds(raw, archived, comp_dev_eu=comp_dev, comp_max_seconds=comp_max)
        self.assertTrue(audit["passed"], f"SDT C4 violated: {audit}")

        cfg = CompressionConfig(
            tag_id="REFA.TEST.SDT.PV",
            eu_min=-100.0,
            eu_max=100.0,
            exception_dev_pct=0.25 * (comp_dev / 200.0) * 100.0,
            comp_dev_pct=(comp_dev / 200.0) * 100.0,
            comp_max_seconds=comp_max,
        )
        pipe = TwoStageHistorianCompressor(cfg, strict_comp_dev_budget=True)
        arch2, _ = pipe.compress(raw)
        audit2 = verify_sdt_bounds(raw, arch2, comp_dev_eu=comp_dev, comp_max_seconds=comp_max)
        self.assertTrue(audit2["passed"], f"Two-stage C4 violated: {audit2}")

    def test_isa182_alarm_lifecycle_deadband_delays_shelve_flood_standing_chatter_and_e4(self):
        v2 = load_observable_ot_tags_v2()
        mgr = ISA182AlarmManager.from_v2_tag_contract(v2)

        # ALM-003 on REFA.CDU.TI_1002.PV: HI setpoint=385.0, deadband=2.0, on_delay=15s, off_delay=15s
        tag = "REFA.CDU.TI_1002.PV"
        aid = "ALM-003"
        self.assertEqual(mgr.get_state(aid), STATE_NORMAL)

        # Brief 10s excursion (< 15s on_delay) MUST NOT activate
        mgr.process_sample(tag, 0.0, 386.0)
        mgr.process_sample(tag, 10.0, 386.0)
        self.assertEqual(mgr.get_state(aid), STATE_NORMAL)
        mgr.process_sample(tag, 12.0, 380.0)

        # Sustained >= 15s violation activates UNACK_ACTIVE
        mgr.process_sample(tag, 20.0, 386.0)
        self.assertEqual(mgr.get_state(aid), STATE_NORMAL)
        mgr.process_sample(tag, 35.0, 386.5)
        self.assertEqual(mgr.get_state(aid), STATE_UNACK_ACTIVE)

        # Bad quality sample freezes process transitions
        mgr.process_sample(tag, 40.0, 250.0, quality_code=QUALITY_BAD)
        self.assertEqual(mgr.get_state(aid), STATE_UNACK_ACTIVE)

        # Value inside deadband (384.0 > 383.0) MUST NOT clear
        mgr.process_sample(tag, 50.0, 384.0)
        mgr.process_sample(tag, 80.0, 384.0)
        self.assertEqual(mgr.get_state(aid), STATE_UNACK_ACTIVE)

        # Drop below 383.0 for >= 15s -> RTN_UNACK; ack -> NORMAL
        mgr.process_sample(tag, 100.0, 382.5)
        mgr.process_sample(tag, 115.0, 382.5)
        self.assertEqual(mgr.get_state(aid), STATE_RTN_UNACK)
        mgr.acknowledge(aid, "OP-01", 120.0)
        self.assertEqual(mgr.get_state(aid), STATE_NORMAL)

        # Reactivate -> Acknowledge -> Clear path (NORMAL -> UNACK_ACTIVE -> ACK_ACTIVE -> NORMAL)
        mgr.process_sample(tag, 200.0, 387.0)
        mgr.process_sample(tag, 215.0, 387.0)
        self.assertEqual(mgr.get_state(aid), STATE_UNACK_ACTIVE)
        mgr.acknowledge(aid, "OP-01", 220.0)
        self.assertEqual(mgr.get_state(aid), STATE_ACK_ACTIVE)
        mgr.process_sample(tag, 240.0, 382.0)
        mgr.process_sample(tag, 255.0, 382.0)
        self.assertEqual(mgr.get_state(aid), STATE_NORMAL)

        # Shelve while condition becomes active -> expires even on Bad quality sample AND emits ACTIVATED
        mgr.shelve(aid, "OP-01", 300.0, duration_seconds=600.0)
        self.assertEqual(mgr.get_state(aid), STATE_SHELVED)
        mgr.process_sample(tag, 400.0, 388.0)
        mgr.process_sample(tag, 420.0, 388.0)
        self.assertEqual(mgr.get_state(aid), STATE_SHELVED)
        exp_evs = mgr.process_sample(tag, 900.0, 0.0, quality_code=QUALITY_BAD)
        self.assertEqual(mgr.get_state(aid), STATE_UNACK_ACTIVE)
        self.assertIn("ACTIVATED", [e.event_type for e in exp_evs])

        # Also test clock tick() expiring a shelve with no incoming sample
        mgr.shelve(aid, "OP-01", 910.0, duration_seconds=100.0)
        tick_evs = mgr.tick(1010.0)
        self.assertEqual(mgr.get_state(aid), STATE_UNACK_ACTIVE)
        self.assertIn("ACTIVATED", [e.event_type for e in tick_evs])

        # Suppress / unsuppress sets activated_at_s and emits ACTIVATED so standing counts it
        mgr.suppress(aid, "OP-01", 1020.0)
        self.assertEqual(mgr.get_state(aid), STATE_SUPPRESSED)
        mgr.unsuppress(aid, "OP-01", 1030.0)
        self.assertEqual(mgr.get_state(aid), STATE_UNACK_ACTIVE)

        kpis = mgr.evaluate_isa182_kpis(start_s=0.0, end_s=100000.0)
        self.assertTrue(kpis["e4_priority_mix_passed"])
        self.assertEqual(kpis["configured_priority_pct"], {"LOW": 80.0, "MEDIUM": 15.0, "HIGH": 5.0})
        self.assertTrue(kpis["e2_report_only_due_to_tag_count"])
        self.assertTrue(kpis["e3_flood_bins_under_1pct"])
        self.assertIn(aid, kpis["standing_alarm_ids"])

        # E4 negative check: 76/15/9% (HIGH = 9% > 7%) MUST fail E4 (PPC-REVIEW-004 5 +/- 2%)
        bad_mix = (
            [AlarmConfig(f"L{i}", "T1", "CDU", "HI", 10.0, "LOW", 1.0, 0, 0, "C1") for i in range(76)]
            + [AlarmConfig(f"M{i}", "T1", "CDU", "HI", 20.0, "MEDIUM", 1.0, 0, 0, "C1") for i in range(15)]
            + [AlarmConfig(f"H{i}", "T1", "CDU", "HI", 30.0, "HIGH", 1.0, 0, 0, "C1") for i in range(9)]
        )
        bad_kpis = ISA182AlarmManager(bad_mix).evaluate_isa182_kpis(0.0, 86400.0)
        self.assertFalse(bad_kpis["e4_priority_mix_passed"])

        # Flood detector unit check: 12 activations in 300 s starts flood; clears once < 5 in 10 min
        flood_ts = [100.0 + 25.0 * i for i in range(12)]
        episodes = detect_isa182_floods(flood_ts, console_id="CONSOLE-CONVERSION-H2", end_s=2000.0)
        self.assertEqual(len(episodes), 1)
        self.assertEqual(episodes[0]["peak_alarms_per_10min"], 12)

        # Chattering check: >= 3 activations of ALM-048 within 60 s
        chatter_mgr = ISA182AlarmManager.from_v2_tag_contract(v2)
        ctag = "REFA.FCC.PDI_4004.PV"
        t_cur = 0.0
        for _ in range(3):
            chatter_mgr.process_sample(ctag, t_cur, 2.0)
            chatter_mgr.process_sample(ctag, t_cur + 5.0, 2.0)
            chatter_mgr.process_sample(ctag, t_cur + 6.0, 4.0)
            chatter_mgr.process_sample(ctag, t_cur + 11.0, 4.0)
            t_cur += 15.0
        ckpis = chatter_mgr.evaluate_isa182_kpis(start_s=0.0, end_s=86400.0)
        self.assertIn("ALM-048", ckpis["chattering_alarm_ids"])

    def test_e6_astm_lims_shift_handover_dst_and_cmms_correlation(self):
        priors = load_hidden_realism_priors_v2()
        res = evaluate_lims_astm_e6(
            lims_methods=priors["lims_methods"],
            seeds=priors["validation_seeds"],
            samples_per_method=250,
        )
        self.assertTrue(res["passed"], f"E6 failed: {res}")
        self.assertEqual(res["timestamp_violations"], 0)
        self.assertEqual(res["turnaround_violations"], 0)
        self.assertGreater(res["retest_events_observed"], 0)
        for mid, mres in res["methods"].items():
            self.assertTrue(mres["passed"], f"E6 method {mid} failed: {mres}")

        # Verify standing-alarm CMMS uses LAST activation (not an earlier cleared activation on day 0!)
        v2 = load_observable_ot_tags_v2()
        mgr = ISA182AlarmManager.from_v2_tag_contract(v2)
        # Repeat alarm on CDU
        t_cur = 3600.0
        for _ in range(4):
            mgr.process_sample("REFA.CDU.TI_1002.PV", t_cur, 390.0)
            mgr.process_sample("REFA.CDU.TI_1002.PV", t_cur + 20.0, 390.0)
            mgr.process_sample("REFA.CDU.TI_1002.PV", t_cur + 40.0, 370.0)
            mgr.process_sample("REFA.CDU.TI_1002.PV", t_cur + 60.0, 370.0)
            t_cur += 1800.0
        # ALM-007 activates & clears on day 0, then stands from day 3 (t = 259200s) past day 4
        mgr.process_sample("REFA.FCC.TI_4002.PV", 100.0, 550.0)
        mgr.process_sample("REFA.FCC.TI_4002.PV", 120.0, 550.0)
        mgr.acknowledge("ALM-007", "OP-01", 130.0)
        mgr.process_sample("REFA.FCC.TI_4002.PV", 200.0, 520.0)
        mgr.process_sample("REFA.FCC.TI_4002.PV", 220.0, 520.0)
        mgr.process_sample("REFA.FCC.TI_4002.PV", 259200.0, 550.0)
        mgr.process_sample("REFA.FCC.TI_4002.PV", 259220.0, 550.0)
        kpis = mgr.evaluate_isa182_kpis(start_s=0.0, end_s=400000.0)

        epoch = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)
        wos = generate_correlated_cmms_work_orders(
            alarm_events=mgr.events,
            standing_alarm_ids=kpis["standing_alarm_ids"],
            epoch_start_utc=epoch,
        )
        reasons = {w["trigger_reason"] for w in wos}
        self.assertIn("REPEAT_ALARM", reasons)
        self.assertIn("STANDING_ALARM_OVER_24H", reasons)
        for wo in wos:
            created = datetime.fromisoformat(wo["created_at_utc"].replace("Z", "+00:00"))
            trigger_dt = epoch + timedelta(seconds=float(wo["trigger_at_s"]))
            self.assertGreater(created, trigger_dt)
        standing_wo = next(w for w in wos if w["trigger_reason"] == "STANDING_ALARM_OVER_24H")
        self.assertEqual(standing_wo["trigger_at_s"], 259220.0)
        self.assertTrue(standing_wo["created_at_utc"].startswith("2026-06-05"))

        # June shift handovers correlated to active alarms, LIMS approvals, and human-rounded setpoints
        lims_sim = AstmLimsSimulator(priors["lims_methods"], root_seed=2026112901)
        lims_recs = [
            rec
            for h in range(0, 28, 4)
            for rec in lims_sim.draw_sample("ASTM_D2699", "TK-201", 91.5, epoch + timedelta(hours=h))
        ]
        june_shifts = generate_shift_handover_logs(
            start_utc=epoch,
            num_shifts=4,
            alarm_events=mgr.events,
            lims_records=lims_recs,
            root_seed=2026112901,
            epoch_start_utc=epoch,
        )
        self.assertEqual(len(june_shifts), 4)
        for sh in june_shifts:
            dt_local = datetime.fromisoformat(sh["handover_local_time"]).astimezone(ZoneInfo("America/Chicago"))
            self.assertIn(dt_local.hour, (6, 18))
            self.assertEqual(dt_local.minute, 0)
            for trim in sh["operator_setpoint_trims"]:
                rem = abs((trim["setpoint_eu"] / trim["increment"]) - round(trim["setpoint_eu"] / trim["increment"]))
                self.assertLess(rem, 1e-6)
        self.assertGreater(sum(s["alarms_activated_in_shift"] for s in june_shifts), 0)
        self.assertGreater(sum(s["approved_lims_count"] for s in june_shifts), 0)

        # Shift handovers crossing spring-forward DST (2026-03-08) and fall-back DST (2026-11-01)
        for start_dt in (
            datetime(2026, 3, 7, 18, 0, tzinfo=timezone.utc),
            datetime(2026, 10, 31, 18, 0, tzinfo=timezone.utc),
        ):
            shifts = generate_shift_handover_logs(
                start_utc=start_dt,
                num_shifts=4,
                alarm_events=mgr.events,
                lims_records=lims_recs,
                root_seed=2026112901,
                epoch_start_utc=epoch,
            )
            for sh in shifts:
                dt_local = datetime.fromisoformat(sh["handover_local_time"]).astimezone(ZoneInfo("America/Chicago"))
                self.assertIn(dt_local.hour, (6, 18))
                self.assertEqual(dt_local.minute, 0)

    @settings(derandomize=True, max_examples=200, deadline=None)
    @given(
        actions=st.lists(
            st.tuples(
                st.sampled_from(["CONNECT", "DISCONNECT", "SAMPLE_CDU_F", "SAMPLE_CDU_T", "SAMPLE_FCC_T"]),
                st.floats(min_value=10.0, max_value=500.0, allow_nan=False, allow_infinity=False),
                st.sampled_from([QUALITY_GOOD, QUALITY_UNCERTAIN, QUALITY_BAD]),
            ),
            min_size=5,
            max_size=35,
        )
    )
    def test_po15_hypothesis_sparkplug_session_and_tag_dbirth_invariants(self, actions):
        v2 = load_observable_ot_tags_v2()
        pub = SparkplugBOutagePublisherV2(v2)
        tag_map = {
            "SAMPLE_CDU_F": "REFA.CDU.FI_1001.PV",
            "SAMPLE_CDU_T": "REFA.CDU.TI_1002.PV",
            "SAMPLE_FCC_T": "REFA.FCC.TI_4002.PV",
        }
        expected_observed: set[tuple[str, float, str, float]] = set()
        latest_by_tag: dict[str, tuple[float, str, float]] = {}
        t = 0.0
        for act, val, qual in actions:
            t += 10.0
            if act == "CONNECT":
                was_offline = not pub.online
                out = pub.connect(now_s=t)
                if was_offline:
                    # Rebirth DBIRTH frames MUST match the latest real observation per tag
                    for f in out:
                        if f.message_type == "DBIRTH" and f.tag_id is not None:
                            self.assertEqual((f.value, f.quality_code, f.effective_at_s), latest_by_tag[f.tag_id])
            elif act == "DISCONNECT":
                pub.disconnect_outage(now_s=t, emit_ddeath=True)
            else:
                tid = tag_map[act]
                expected_observed.add((tid, float(val), qual, t))
                latest_by_tag[tid] = (float(val), qual, t)
                emitted = pub.publish_sample(tid, val, qual, effective_at_s=t)
                # Online Bad and Uncertain samples MUST always bypass deadband and emit immediately
                if pub.online and qual != QUALITY_GOOD:
                    self.assertEqual(len(emitted), 1)
                    self.assertEqual(emitted[0].quality_code, qual)

        audit = verify_sparkplug_trace(pub.frames, observed_samples=expected_observed)
        self.assertTrue(audit["passed"], f"PO-15 Hypothesis violation: {audit}")

    def test_po15_sparkplug_same_device_tags_bdseq_wrap_mutants_and_asyncua_loopback(self):
        v2 = load_observable_ot_tags_v2()
        pub = SparkplugBOutagePublisherV2(v2)
        pub.connect(now_s=0.0)

        # Two tags on the SAME device (CDU): BOTH MUST receive DBIRTH before any DDATA!
        f1 = pub.publish_sample("REFA.CDU.FI_1001.PV", 5000.0, QUALITY_GOOD, 10.0)
        f2 = pub.publish_sample("REFA.CDU.TI_1002.PV", 350.0, QUALITY_GOOD, 20.0)
        self.assertEqual(f1[0].message_type, "DBIRTH")
        self.assertEqual(f2[0].message_type, "DBIRTH")

        # Deadband suppression + Bad/Uncertain bypass + seq > 255 wraparound
        self.assertEqual(pub.publish_sample("REFA.CDU.TI_1002.PV", 350.05, QUALITY_GOOD, 30.0), [])
        self.assertEqual(pub.publish_sample("REFA.CDU.TI_1002.PV", 350.05, QUALITY_BAD, 40.0)[0].quality_code, QUALITY_BAD)
        self.assertEqual(pub.publish_sample("REFA.CDU.TI_1002.PV", 350.05, QUALITY_UNCERTAIN, 50.0)[0].quality_code, QUALITY_UNCERTAIN)
        for i in range(260):
            pub.publish_sample("REFA.CDU.FI_1001.PV", 4000.0 + (i % 2) * 500.0, QUALITY_GOOD, 60.0 + i)

        # Outage -> offline sample -> reconnect
        pub.disconnect_outage(now_s=400.0, emit_ddeath=True)
        self.assertEqual(pub.publish_sample("REFA.CDU.TI_1002.PV", 355.0, QUALITY_GOOD, 450.0), [])
        rebirth = pub.connect(now_s=500.0)
        self.assertEqual(rebirth[0].message_type, "NBIRTH")
        self.assertEqual(rebirth[0].bd_seq, 1)

        audit = verify_sparkplug_trace(pub.frames, observed_samples=pub.observed_samples)
        self.assertTrue(audit["passed"], f"PO-15 trace failed: {audit}")

        # Verify bdSeq wraps cleanly 255 -> 0
        wrap_pub = SparkplugBOutagePublisherV2(v2)
        for s_idx in range(258):
            wrap_pub.connect(now_s=float(s_idx * 10))
            wrap_pub.disconnect_outage(now_s=float(s_idx * 10 + 5))
        self.assertTrue(verify_sparkplug_trace(wrap_pub.frames)["passed"])
        self.assertEqual(wrap_pub.bd_seq, 1)  # 0..255, 0, 1

        # 6 PO-15 Mutant checks
        ndeath_idx = next(i for i, f in enumerate(pub.frames) if f.message_type == "NDEATH")
        ddata_idx = next(i for i, f in enumerate(pub.frames) if f.message_type == "DDATA")
        rebirth_nbirth_idx = next(i for i, f in enumerate(pub.frames) if f.message_type == "NBIRTH" and i > 0)
        rebirth_dbirth_idx = next(i for i, f in enumerate(pub.frames) if f.message_type == "DBIRTH" and i > rebirth_nbirth_idx)

        # Mutant 1: skip NBIRTH on reconnect (registered PO-15 mutant)
        mut_skip_nbirth = [f for i, f in enumerate(pub.frames) if i != rebirth_nbirth_idx]
        self.assertFalse(verify_sparkplug_trace(mut_skip_nbirth, observed_samples=pub.observed_samples)["passed"])

        # Mutant 2: mismatched NDEATH bdSeq
        mut_bd = list(pub.frames)
        mut_bd[ndeath_idx] = dataclasses.replace(mut_bd[ndeath_idx], bd_seq=99)
        self.assertFalse(verify_sparkplug_trace(mut_bd, observed_samples=pub.observed_samples)["passed"])

        # Mutant 3: DDATA for tag without prior DBIRTH in session (keeping seq continuous!)
        mut_no_tag_birth = list(pub.frames)
        mut_no_tag_birth[2] = dataclasses.replace(mut_no_tag_birth[2], message_type="DDATA")
        res_no_tag_birth = verify_sparkplug_trace(mut_no_tag_birth)
        self.assertFalse(res_no_tag_birth["passed"])
        self.assertTrue(any("without prior DBIRTH in session" in v for v in res_no_tag_birth["violations"]))

        # Mutant 4: invalid quality code 0xDEADBEEF
        mut_qual = list(pub.frames)
        mut_qual[ddata_idx] = dataclasses.replace(mut_qual[ddata_idx], quality_code="0xDEADBEEF")
        self.assertFalse(verify_sparkplug_trace(mut_qual)["passed"])

        # Mutant 5: invented rebirth payload value (999.0 never observed)
        mut_inv_val = list(pub.frames)
        mut_inv_val[rebirth_dbirth_idx] = dataclasses.replace(mut_inv_val[rebirth_dbirth_idx], value=999.0)
        self.assertFalse(verify_sparkplug_trace(mut_inv_val, observed_samples=pub.observed_samples)["passed"])

        # Mutant 6: DDATA while offline
        mut_offline = list(pub.frames)
        mut_offline.insert(ndeath_idx + 1, dataclasses.replace(pub.frames[ddata_idx], frame_index=9999))
        self.assertFalse(verify_sparkplug_trace(mut_offline, observed_samples=pub.observed_samples)["passed"])

        # Real `asyncua` OPC UA DA + Event loopback (with SourceTimestamp & unwritten tag BadWaitingForInitialData)
        mgr = ISA182AlarmManager.from_v2_tag_contract(v2)
        mgr.process_sample("REFA.FCC.TI_4002.PV", 0.0, 550.0)
        evs = mgr.process_sample("REFA.FCC.TI_4002.PV", 20.0, 550.0)
        ts_ref = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
        loopback = asyncio.run(
            run_opcua_da_and_ac_loopback(
                v2_tag_contract=v2,
                tag_updates=[
                    ("REFA.FCC.TI_4002.PV", 550.0, QUALITY_GOOD, ts_ref),
                    ("REFA.CDU.FI_1001.PV", 0.0, QUALITY_BAD, ts_ref),
                ],
                alarm_events=evs,
                unwritten_probe_tag="REFA.HCU.TI_4102.PV",
            )
        )
        self.assertEqual(loopback["node_count"], 47)
        self.assertAlmostEqual(loopback["reads"]["REFA.FCC.TI_4002.PV"]["value"], 550.0, places=6)
        self.assertTrue(loopback["reads"]["REFA.FCC.TI_4002.PV"]["is_good"])
        self.assertEqual(loopback["reads"]["REFA.FCC.TI_4002.PV"]["source_timestamp_utc"], "2026-06-01T12:00:00Z")
        self.assertTrue(loopback["reads"]["REFA.CDU.FI_1001.PV"]["is_bad"])
        self.assertTrue(loopback["reads"]["REFA.HCU.TI_4102.PV"]["is_bad"])
        self.assertEqual(loopback["reads"]["REFA.HCU.TI_4102.PV"]["status_name"], "BadWaitingForInitialData")
        self.assertGreaterEqual(len(loopback["alarm_events_received"]), 1)
        self.assertEqual(loopback["alarm_events_received"][0]["tag_id"], "REFA.FCC.TI_4002.PV")
        self.assertEqual(loopback["alarm_events_received"][0]["event_type"], "ACTIVATED")

        # Regression: browse paths must match asyncua 2.2.0 (unprefixed tag names in namespace 0).
        async def _verify_browse_paths() -> list[str]:
            from asyncua import Client, ua
            from ot.opcua_sparkplug_v2 import RefineryOpcUaLoopbackServer

            async with RefineryOpcUaLoopbackServer(v2) as srv:
                async with Client(srv.endpoint_url) as client:
                    ns_idx = await client.get_namespace_index(srv.namespace_uri)
                    folder = await client.nodes.objects.get_child_from_string(f"{ns_idx}:RefineryA_OT_Tags")
                    resolved: list[str] = []
                    for tag in v2["tags"]:
                        tid = str(tag["tag_id"])
                        child = await folder.get_child(
                            ua.RelativePath.from_browse_names([ua.QualifiedName(tid, 0)])
                        )
                        self.assertEqual(child.nodeid, ua.NodeId(tid, ns_idx))
                        resolved.append(tid)
                    return resolved

        self.assertEqual(len(asyncio.run(_verify_browse_paths())), 47)


if __name__ == "__main__":
    unittest.main()
