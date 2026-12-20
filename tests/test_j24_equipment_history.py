"""Tests for J24 equipment and catalyst history across restarts and month boundaries (#144)."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import unittest

from generators import equipment_history as eh

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_d05(campaign_id: str = "unit5a-v2-2027-2028", on_stream_hours: float = 720.0) -> eh.D05Record:
    return eh.D05Record(
        campaign_id=eh.ProvenanceField(campaign_id, "SYNTHETIC"),
        on_stream_hours=eh.ProvenanceField(on_stream_hours, "DERIVED"),
        event_intervals=eh.ProvenanceField(
            [
                {
                    "start_utc": "2028-02-01T00:00:00Z",
                    "end_utc": "2028-02-02T00:00:00Z",
                    "event_type": "ONLINE_MONITORING",
                }
            ],
            "OBSERVED",
        ),
        limit_revision=eh.ProvenanceField("IOW-REV-2027.1", "SYNTHETIC"),
        missing_data_duration_h=eh.ProvenanceField(0.5, "ESTIMATED"),
        calibration_ref=eh.ProvenanceField("CAL-TT-5202-2027", "OBSERVED"),
        measurement_uncertainty=eh.ProvenanceField(0.8, "ESTIMATED"),
        finding_ref=eh.ProvenanceField("FND-5A-2028-004", "SYNTHETIC"),
        disposition=eh.ProvenanceField("RETAIN_IN_SCOPE", "SCENARIO_ASSUMPTION"),
        changed_scope=eh.ProvenanceField("R-5102 quench tray weld overlay", "SCENARIO_ASSUMPTION"),
        post_work_outcome=eh.ProvenanceField("WABT restored to 335.0 C SOR", "SYNTHETIC"),
    )


def _seed_ledger() -> eh.EquipmentHistoryLedger:
    ledger = eh.EquipmentHistoryLedger()
    r5102 = eh.EquipmentState(
        state_id="st-init-r5102",
        equipment_id="R-5102",
        unit_id="5A",
        campaign_id="unit5a-v2-2027-2028",
        stream_id="IOW-5A-R5102-WABT",
        campaign_index=1,
        campaign_hours=17500.0,
        cumulative_operating_hours=17500.0,
        as_of_utc="2028-01-01T00:00:00Z",
        producer_id="wm3.HydroprocessingWABTAgingModel",
        wabt_c=366.5,
        sor_wabt_c=335.0,
        eor_wabt_c=385.0,
        provenance_class="SYNTHETIC",
        d05_record=_make_d05(),
    )
    r5101 = eh.EquipmentState(
        state_id="st-init-r5101",
        equipment_id="R-5101",
        unit_id="5A",
        campaign_id="unit5a-v2-2027-2028",
        stream_id="IOW-5A-R5101-WABT",
        campaign_index=1,
        campaign_hours=17500.0,
        cumulative_operating_hours=17500.0,
        as_of_utc="2028-01-01T00:00:00Z",
        producer_id="wm3.HydroprocessingWABTAgingModel",
        wabt_c=359.7,
        sor_wabt_c=335.0,
        eor_wabt_c=385.0,
        provenance_class="SYNTHETIC",
    )
    e101 = eh.EquipmentState(
        state_id="st-init-e101",
        equipment_id="E-101",
        unit_id="CDU-100",
        campaign_id="wm3-180d",
        stream_id="CDU-PREHEAT-RF",
        campaign_index=1,
        campaign_hours=2400.0,
        cumulative_operating_hours=9600.0,
        as_of_utc="2028-01-01T00:00:00Z",
        producer_id="wm3.EbertPanchalPreheatTrain",
        rf_m2_k_w=0.0024,
        provenance_class="SYNTHETIC",
    )
    fcc = eh.EquipmentState(
        state_id="st-init-fcc",
        equipment_id="FCC-4A",
        unit_id="4A",
        campaign_id="wm3-180d",
        stream_id="FCC-ECAT-STATE",
        campaign_index=1,
        campaign_hours=1200.0,
        cumulative_operating_hours=14200.0,
        as_of_utc="2028-01-01T00:00:00Z",
        producer_id="wm3.FCCEcatDeactivationModel",
        ni_ppmw=450.0,
        v_ppmw=950.0,
        activity=0.72,
        ecat_age_hours=1200.0,
        provenance_class="SYNTHETIC",
    )
    ledger = ledger.register_equipment(r5102)
    ledger = ledger.register_equipment(r5101)
    ledger = ledger.register_equipment(e101)
    ledger = ledger.register_equipment(fcc)
    return ledger


class TestCalendarIntervalsAndDriftAudit(unittest.TestCase):
    def test_exact_calendar_month_hours(self) -> None:
        self.assertEqual(eh.calendar_month_hours(2026, 2), 672)
        self.assertEqual(eh.calendar_month_hours(2028, 2), 696)
        self.assertEqual(eh.calendar_month_hours(2027, 4), 720)
        self.assertEqual(eh.calendar_month_hours(2028, 1), 744)
        for bad_y, bad_m in ((True, 2), (2028, False), (0, 1), (10000, 1), (2028, 0), (2028, 13)):
            with self.subTest(y=bad_y, m=bad_m), self.assertRaises(ValueError):
                eh.calendar_month_hours(bad_y, bad_m)

    def test_rejects_fixed_730_and_720_in_february(self) -> None:
        with self.assertRaises(ValueError):
            eh.validate_monthly_step_hours("2026-02", 720.0)
        with self.assertRaises(ValueError):
            eh.validate_monthly_step_hours("2026-02", 730.0)
        with self.assertRaises(ValueError):
            eh.validate_monthly_step_hours("2028-02", 730.0)
        with self.assertRaises(ValueError):
            eh.validate_monthly_step_hours("2028-02", 720.0)
        self.assertEqual(eh.validate_monthly_step_hours("2026-02", 672.0), 672)
        self.assertEqual(eh.validate_monthly_step_hours("2028-02", 696.0), 696)

    def test_month_boundary_schedules_sum_to_exact_utc(self) -> None:
        sched_p018 = eh.month_boundary_schedule("2025-07", 12)
        self.assertEqual(len(sched_p018), 12)
        self.assertEqual(sum(m["hours"] for m in sched_p018), 8760)
        self.assertEqual(
            eh.exact_interval_hours(sched_p018[0]["start_utc"], sched_p018[-1]["end_utc"]),
            8760.0,
        )
        sched_u5a = eh.month_boundary_schedule("2027-04", 12)
        self.assertEqual(len(sched_u5a), 12)
        self.assertEqual(sum(m["hours"] for m in sched_u5a), 8784)
        self.assertEqual(
            eh.exact_interval_hours(sched_u5a[0]["start_utc"], sched_u5a[-1]["end_utc"]),
            8784.0,
        )

    def test_read_only_drift_audit_frozen_generators(self) -> None:
        drift = eh.audit_fixed_step_calendar_drift(REPO_ROOT)
        self.assertEqual(drift["audit_mode"], "READ_ONLY")
        u5a = drift["unit5a_v2_domain_bundle"]
        self.assertEqual(u5a["fixed_step_hours"], 730.0)
        self.assertEqual(u5a["fixed_total_hours"], 8760.0)
        self.assertEqual(u5a["exact_total_hours"], 8784.0)
        self.assertEqual(u5a["total_drift_hours"], -24.0)
        p018 = drift["ppc018_world_alignment"]
        self.assertEqual(p018["fixed_step_hours"], 720.0)
        self.assertEqual(p018["fixed_total_hours"], 8640.0)
        self.assertEqual(p018["exact_total_hours"], 8760.0)
        self.assertEqual(p018["total_drift_hours"], -120.0)


class TestNumericAndTimestampValidation(unittest.TestCase):
    def test_strict_numeric_helpers_reject_bool_nan_inf_huge_int(self) -> None:
        for bad in (True, False, float("nan"), float("inf"), float("-inf"), (1 << 53) + 1, -(1 << 53) - 1, "1.0"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                eh.require_finite_number(bad)
        for bad_i in (True, False, 1.0, (1 << 53) + 1, -(1 << 53) - 1):
            with self.subTest(bad_i=bad_i), self.assertRaises(ValueError):
                eh.require_exact_int(bad_i)
        self.assertEqual(eh.require_exact_int(1 << 53), 1 << 53)
        self.assertEqual(eh.require_finite_number(-(1 << 53)), float(-(1 << 53)))

    def test_strict_utc_parsing_rejects_naive_non_utc_fold1_and_submicro(self) -> None:
        naive = datetime(2028, 2, 1, 0, 0, 0)
        non_utc = datetime(2028, 2, 1, 0, 0, 0, tzinfo=timezone(timedelta(hours=2)))
        fold1 = datetime(2028, 2, 1, 0, 0, 0, tzinfo=timezone.utc, fold=1)
        for bad in (
            naive,
            non_utc,
            fold1,
            "2028-02-01T00:00:00",
            "2028-02-01T00:00:00+02:00",
            "2028-02-01T00:00:00-05:00",
            "2028-02-01T00:00:00.1234567Z",
            " 2028-02-01T00:00:00Z",
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                eh.parse_strict_utc(bad)
        self.assertEqual(eh.format_canonical_utc("2028-02-01T00:00:00+00:00"), "2028-02-01T00:00:00Z")
        self.assertEqual(eh.format_canonical_utc("2028-02-01T00:00:00.120000Z"), "2028-02-01T00:00:00.12Z")
        self.assertEqual(eh.format_canonical_utc("0001-01-01T00:00:00Z"), "0001-01-01T00:00:00Z")


class TestLedgerLifecycleRestartAndIsolation(unittest.TestCase):
    def test_uninterrupted_restart_subprocess_and_fork_agree_bit_identically(self) -> None:
        key = ("5A", "unit5a-v2-2027-2028", "R-5102")
        base = _seed_ledger()

        # Uninterrupted run: Jan (744 h) -> Feb 2028 leap month (696 h) -> Mar (744 h)
        uninterrupted = base.advance_interval(
            key,
            start_utc="2028-01-01T00:00:00Z",
            end_utc="2028-02-01T00:00:00Z",
            producer_id="wm3.HydroprocessingWABTAgingModel",
            quantity_updates={"wabt_c": 368.1},
        )
        uninterrupted = uninterrupted.advance_interval(
            key,
            start_utc="2028-02-01T00:00:00Z",
            end_utc="2028-03-01T00:00:00Z",
            producer_id="wm3.HydroprocessingWABTAgingModel",
            quantity_updates={"wabt_c": 369.7},
        )
        uninterrupted = uninterrupted.advance_interval(
            key,
            start_utc="2028-03-01T00:00:00Z",
            end_utc="2028-04-01T00:00:00Z",
            producer_id="wm3.HydroprocessingWABTAgingModel",
            quantity_updates={"wabt_c": 371.4},
        )

        # Restart across the leap-February boundary inside a clean Python subprocess.
        mid = base.advance_interval(
            key,
            start_utc="2028-01-01T00:00:00Z",
            end_utc="2028-02-01T00:00:00Z",
            producer_id="wm3.HydroprocessingWABTAgingModel",
            quantity_updates={"wabt_c": 368.1},
        )
        mid_bytes = mid.to_checkpoint_bytes()
        script = (
            "import sys; "
            "from generators.equipment_history import EquipmentHistoryLedger; "
            "raw = sys.stdin.buffer.read(); "
            "l = EquipmentHistoryLedger.from_checkpoint_bytes(raw); "
            "k = ('5A', 'unit5a-v2-2027-2028', 'R-5102'); "
            "l = l.advance_interval(k, start_utc='2028-02-01T00:00:00Z', end_utc='2028-03-01T00:00:00Z', "
            "producer_id='wm3.HydroprocessingWABTAgingModel', quantity_updates={'wabt_c': 369.7}); "
            "l = l.advance_interval(k, start_utc='2028-03-01T00:00:00Z', end_utc='2028-04-01T00:00:00Z', "
            "producer_id='wm3.HydroprocessingWABTAgingModel', quantity_updates={'wabt_c': 371.4}); "
            "sys.stdout.buffer.write(l.to_checkpoint_bytes())"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            input=mid_bytes,
            capture_output=True,
            cwd=REPO_ROOT,
            check=True,
        )
        restarted_bytes = proc.stdout
        self.assertEqual(restarted_bytes, uninterrupted.to_checkpoint_bytes())
        self.assertEqual(
            hashlib.sha256(restarted_bytes).hexdigest(),
            hashlib.sha256(uninterrupted.to_checkpoint_bytes()).hexdigest(),
        )
        # Child fork diverges without mutating parent checkpoint.
        child = mid.advance_interval(
            key,
            start_utc="2028-02-01T00:00:00Z",
            end_utc="2028-03-01T00:00:00Z",
            producer_id="wm3.HydroprocessingWABTAgingModel",
            quantity_updates={"wabt_c": 370.5},
        )
        self.assertEqual(mid.to_checkpoint_bytes(), mid_bytes)
        self.assertNotEqual(child.checkpoint_digest(), uninterrupted.checkpoint_digest())
        self.assertEqual(
            uninterrupted.get_state(key).campaign_hours,
            17500.0 + 744.0 + 696.0 + 744.0,
        )

    def test_offline_interval_requires_explicit_flag(self) -> None:
        key = ("5A", "unit5a-v2-2027-2028", "R-5102")
        base = _seed_ledger()
        with self.assertRaises(ValueError):
            base.advance_interval(
                key,
                start_utc="2028-01-01T00:00:00Z",
                end_utc="2028-01-05T00:00:00Z",
                producer_id="wm3.HydroprocessingWABTAgingModel",
                on_stream_hours=0.0,
            )
        offline = base.advance_interval(
            key,
            start_utc="2028-01-01T00:00:00Z",
            end_utc="2028-01-05T00:00:00Z",
            producer_id="wm3.HydroprocessingWABTAgingModel",
            on_stream_hours=0.0,
            allow_offline=True,
        )
        self.assertEqual(offline.get_state(key).campaign_hours, 17500.0)
        self.assertEqual(offline.get_state(key).as_of_utc, "2028-01-05T00:00:00Z")

    def test_cleaning_archives_and_isolates_target_equipment(self) -> None:
        e101_key = ("CDU-100", "wm3-180d", "E-101")
        r5102_key = ("5A", "unit5a-v2-2027-2028", "R-5102")
        base = _seed_ledger()
        before_other = base.get_state(r5102_key).to_dict()
        for bad_rec in (0.0, -0.1, 1.01, float("nan"), True):
            with self.subTest(bad_rec=bad_rec), self.assertRaises(ValueError):
                base.clean_exchanger(
                    e101_key,
                    recovery_fraction=bad_rec,
                    event_utc="2028-01-02T00:00:00Z",
                    producer_id="ops.cleaning",
                )
        cleaned = base.clean_exchanger(
            e101_key,
            recovery_fraction=0.75,
            event_utc="2028-01-02T00:00:00Z",
            producer_id="ops.cleaning",
        )
        st = cleaned.get_state(e101_key)
        self.assertAlmostEqual(st.rf_m2_k_w, 0.0006, places=12)
        self.assertEqual(st.campaign_hours, 2400.0)
        self.assertEqual(st.cumulative_operating_hours, 9600.0)
        self.assertEqual(len(cleaned.archived_snapshots), 1)
        self.assertEqual(cleaned.archived_snapshots[0].snapshot.rf_m2_k_w, 0.0024)
        self.assertEqual(cleaned.get_state(r5102_key).to_dict(), before_other)

    def test_replacement_archives_resets_only_target_and_preserves_cumulative(self) -> None:
        r5102_key = ("5A", "unit5a-v2-2027-2028", "R-5102")
        r5101_key = ("5A", "unit5a-v2-2027-2028", "R-5101")
        e101_key = ("CDU-100", "wm3-180d", "E-101")
        fcc_key = ("4A", "wm3-180d", "FCC-4A")
        base = _seed_ledger()
        untouched_before = {
            k: base.get_state(k).to_dict() for k in (r5101_key, e101_key, fcc_key)
        }
        replaced = base.replace_catalyst_or_regenerate(
            r5102_key,
            event_utc="2028-04-01T00:00:00Z",
            producer_id="tar.unit5a.reload",
        )
        st = replaced.get_state(r5102_key)
        self.assertEqual(st.campaign_index, 2)
        self.assertEqual(st.campaign_hours, 0.0)
        self.assertEqual(st.cumulative_operating_hours, 17500.0)
        self.assertEqual(st.wabt_c, 335.0)
        self.assertEqual(len(replaced.archived_campaigns), 1)
        self.assertEqual(replaced.archived_campaigns[0].snapshot.campaign_hours, 17500.0)
        self.assertEqual(replaced.archived_campaigns[0].snapshot.wabt_c, 366.5)
        for k, before_dict in untouched_before.items():
            self.assertEqual(replaced.get_state(k).to_dict(), before_dict)

    def test_rejects_silent_age_reset(self) -> None:
        key = ("5A", "unit5a-v2-2027-2028", "R-5102")
        base = _seed_ledger()
        with self.assertRaises(ValueError):
            base.advance_interval(
                key,
                start_utc="2028-01-01T00:00:00Z",
                end_utc="2028-02-01T00:00:00Z",
                producer_id="wm3.HydroprocessingWABTAgingModel",
                quantity_updates={"campaign_hours": 100.0},
            )
        with self.assertRaises(ValueError):
            base.advance_interval(
                key,
                start_utc="2028-01-01T00:00:00Z",
                end_utc="2028-02-01T00:00:00Z",
                producer_id="wm3.HydroprocessingWABTAgingModel",
                quantity_updates={"cumulative_operating_hours": 1000.0},
            )
        prev = base.get_state(key)
        regressed = eh.EquipmentState(
            **{**prev.to_dict(), "campaign_hours": 0.0, "d05_record": prev.d05_record}
        )
        with self.assertRaises(ValueError):
            eh.assert_no_silent_age_reset(prev, regressed)

    def test_rejects_operating_hours_overrides_in_quantity_updates(self) -> None:
        base = _seed_ledger()
        r5102_key = ("5A", "unit5a-v2-2027-2028", "R-5102")
        fcc_key = ("4A", "wm3-180d", "FCC-4A")
        for key, bad_updates in (
            (r5102_key, {"campaign_hours": 17500.0}),
            (r5102_key, {"campaign_hours": 99999.0}),
            (r5102_key, {"cumulative_operating_hours": 17500.0}),
            (r5102_key, {"cumulative_operating_hours": 99999.0}),
            (fcc_key, {"ecat_age_hours": 1200.0}),
            (fcc_key, {"ecat_age_hours": 5000.0}),
        ):
            with self.subTest(key=key, bad_updates=bad_updates), self.assertRaises(ValueError):
                base.advance_interval(
                    key,
                    start_utc="2028-01-01T00:00:00Z",
                    end_utc="2028-02-01T00:00:00Z",
                    producer_id="wm3.test",
                    quantity_updates=bad_updates,
                )

    def test_to_dict_returns_deep_copies_without_mutating_ledger(self) -> None:
        base = _seed_ledger()
        key = ("5A", "unit5a-v2-2027-2028", "R-5102")
        before_digest = base.checkpoint_digest()
        d = base.get_state(key).to_dict()
        d["d05_record"]["event_intervals"]["value"].append(
            {
                "start_utc": "2028-02-03T00:00:00Z",
                "end_utc": "2028-02-04T00:00:00Z",
                "event_type": "TAMPERED",
            }
        )
        cleaned = base.clean_exchanger(
            ("CDU-100", "wm3-180d", "E-101"),
            recovery_fraction=0.5,
            event_utc="2028-01-02T00:00:00Z",
            producer_id="ops.cleaning",
        )
        cleaned_digest = cleaned.checkpoint_digest()
        arch_d = cleaned.archived_snapshots[0].to_dict()
        arch_d["details"]["rf_after_m2_k_w"] = 999.0
        self.assertEqual(base.checkpoint_digest(), before_digest)
        self.assertEqual(cleaned.checkpoint_digest(), cleaned_digest)


class TestSingleProducerRegistryAndSeparation(unittest.TestCase):
    def test_dual_fcc_producers_and_conflicts_rejected_idempotent_allowed(self) -> None:
        fcc_key = ("4A", "wm3-180d", "FCC-4A")
        base = _seed_ledger()
        after = base.advance_interval(
            fcc_key,
            start_utc="2028-01-01T00:00:00Z",
            end_utc="2028-02-01T00:00:00Z",
            producer_id="wm3.FCCEcatDeactivationModel",
            quantity_updates={"activity": 0.71, "ni_ppmw": 460.0, "v_ppmw": 965.0},
        )
        # Idempotent same-producer same-payload retry returns unchanged ledger.
        retried = after.advance_interval(
            fcc_key,
            start_utc="2028-01-01T00:00:00Z",
            end_utc="2028-02-01T00:00:00Z",
            producer_id="wm3.FCCEcatDeactivationModel",
            quantity_updates={"activity": 0.71, "ni_ppmw": 460.0, "v_ppmw": 965.0},
        )
        self.assertEqual(retried.to_checkpoint_bytes(), after.to_checkpoint_bytes())

        # Competing FCC producers on overlapping interval must fail.
        for competing in ("equations.fcc_evaluate", "fcc_dynamic_dae.simulate_fcc_trajectory"):
            with self.subTest(producer=competing), self.assertRaises(ValueError):
                after.advance_interval(
                    fcc_key,
                    start_utc="2028-01-15T00:00:00Z",
                    end_utc="2028-02-15T00:00:00Z",
                    producer_id=competing,
                    quantity_updates={"activity": 0.70},
                )

        # Same producer with conflicting payload on same interval must fail.
        with self.assertRaises(ValueError):
            after.advance_interval(
                fcc_key,
                start_utc="2028-01-01T00:00:00Z",
                end_utc="2028-02-01T00:00:00Z",
                producer_id="wm3.FCCEcatDeactivationModel",
                quantity_updates={"activity": 0.69, "ni_ppmw": 460.0, "v_ppmw": 965.0},
            )

        # Half-open touching interval [Feb 1, Mar 1) succeeds.
        next_m = after.advance_interval(
            fcc_key,
            start_utc="2028-02-01T00:00:00Z",
            end_utc="2028-03-01T00:00:00Z",
            producer_id="wm3.FCCEcatDeactivationModel",
            quantity_updates={"activity": 0.70},
        )
        self.assertFalse(eh.intervals_overlap(0, 10, 10, 20))
        self.assertEqual(next_m.get_state(fcc_key).as_of_utc, "2028-03-01T00:00:00Z")

    def test_unit5a_history_separation_and_isolation(self) -> None:
        audit = eh.audit_unit5a_history_separation(REPO_ROOT)
        self.assertEqual(audit["status"], "SEPARATE_HISTORIES_REQUIRED")
        self.assertIs(audit["lineage_merge_approved"], False)
        self.assertEqual(audit["sulfur_sensitivity"]["HydroprocessingWABTConfig_default"], 0.22)
        self.assertEqual(audit["sulfur_sensitivity"]["ppc018_world_alignment_5A_effective"], 0.22)
        self.assertEqual(audit["sulfur_sensitivity"]["unit5a_v2_domain_bundle_5A"], 0.20)
        self.assertEqual(audit["sulfur_sensitivity"]["wm3_plantwide_campaign_5A"], 0.20)
        self.assertEqual(audit["r5101_flat_offset_c"], -6.8)
        self.assertEqual(audit["fixed_step_hours"]["ppc018_world_alignment"], 720.0)
        self.assertEqual(audit["fixed_step_hours"]["unit5a_v2_domain_bundle"], 730.0)
        self.assertGreaterEqual(len(audit["flags"]), 5)

        # Distinct Unit 5A campaign keys stay isolated in the ledger even on the same UTC interval.
        ledger = eh.EquipmentHistoryLedger()
        for cid, eq_id, wabt in (
            ("wm3-180d", "R-5102", 345.0),
            ("ppc018-2025-2026", "R-5102", 357.0),
            ("unit5a-v2-2027-2028", "R-5102", 366.5),
            ("unit5a-v2-2027-2028", "R-5101", 359.7),
        ):
            ledger = ledger.register_equipment(
                eh.EquipmentState(
                    state_id=f"st-{cid}-{eq_id}",
                    equipment_id=eq_id,
                    unit_id="5A",
                    campaign_id=cid,
                    stream_id=f"S-{cid}-{eq_id}",
                    campaign_index=1,
                    campaign_hours=100.0,
                    cumulative_operating_hours=100.0,
                    as_of_utc="2027-04-01T00:00:00Z",
                    producer_id="wm3.HydroprocessingWABTAgingModel",
                    wabt_c=wabt,
                    sor_wabt_c=335.0,
                    eor_wabt_c=385.0,
                )
            )
        ledger = ledger.advance_interval(
            ("5A", "ppc018-2025-2026", "R-5102"),
            start_utc="2027-04-01T00:00:00Z",
            end_utc="2027-05-01T00:00:00Z",
            producer_id="wm3.HydroprocessingWABTAgingModel",
            quantity_updates={"wabt_c": 358.3},
        )
        ledger = ledger.advance_interval(
            ("5A", "unit5a-v2-2027-2028", "R-5102"),
            start_utc="2027-04-01T00:00:00Z",
            end_utc="2027-05-01T00:00:00Z",
            producer_id="wm3.HydroprocessingWABTAgingModel",
            quantity_updates={"wabt_c": 367.8},
        )
        self.assertEqual(len(ledger.states), 4)
        self.assertEqual(ledger.get_state(("5A", "ppc018-2025-2026", "R-5102")).wabt_c, 358.3)
        self.assertEqual(ledger.get_state(("5A", "unit5a-v2-2027-2028", "R-5102")).wabt_c, 367.8)

    def test_idempotent_retry_with_d05_and_mismatched_retry_rejected(self) -> None:
        key = ("5A", "unit5a-v2-2027-2028", "R-5102")
        d05_a = _make_d05(on_stream_hours=744.0)
        d05_b = _make_d05(on_stream_hours=740.0)
        base = _seed_ledger()
        after = base.advance_interval(
            key,
            start_utc="2028-01-01T00:00:00Z",
            end_utc="2028-02-01T00:00:00Z",
            producer_id="wm3.HydroprocessingWABTAgingModel",
            quantity_updates={"wabt_c": 368.1},
            provenance_class="SYNTHETIC",
            d05_record=d05_a,
        )
        # Exact retry WITH identical d05_record succeeds idempotently.
        retried = after.advance_interval(
            key,
            start_utc="2028-01-01T00:00:00Z",
            end_utc="2028-02-01T00:00:00Z",
            producer_id="wm3.HydroprocessingWABTAgingModel",
            quantity_updates={"wabt_c": 368.1},
            provenance_class="SYNTHETIC",
            d05_record=d05_a,
        )
        self.assertEqual(retried.to_checkpoint_bytes(), after.to_checkpoint_bytes())

        # Mismatched retries must all raise ValueError.
        for label, kwargs in (
            ("changed_provenance", {"provenance_class": "DERIVED", "quantity_updates": {"wabt_c": 368.1}, "d05_record": d05_a}),
            ("changed_on_stream", {"on_stream_hours": 700.0, "quantity_updates": {"wabt_c": 368.1}, "d05_record": d05_a}),
            ("dropped_d05", {"quantity_updates": {"wabt_c": 368.1}, "d05_record": None}),
            ("changed_d05", {"quantity_updates": {"wabt_c": 368.1}, "d05_record": d05_b}),
            ("omitted_quantity", {"quantity_updates": {}, "d05_record": d05_a}),
            ("flipped_allow_offline", {"quantity_updates": {"wabt_c": 368.1}, "d05_record": d05_a, "allow_offline": True}),
        ):
            with self.subTest(case=label), self.assertRaises(ValueError):
                after.advance_interval(
                    key,
                    start_utc="2028-01-01T00:00:00Z",
                    end_utc="2028-02-01T00:00:00Z",
                    producer_id="wm3.HydroprocessingWABTAgingModel",
                    **kwargs,
                )


class TestCheckpointCorruptionAndD05(unittest.TestCase):
    def test_corrupt_checkpoint_digest_nan_duplicate_key_and_lineage_rejected(self) -> None:
        base = _seed_ledger()
        raw = base.to_checkpoint_bytes()
        env = json.loads(raw.decode("utf-8"))

        # 1. Tampered payload with stale digest.
        bad_payload = copy.deepcopy(env)
        bad_payload["payload"]["states"][0]["campaign_hours"] = 1.0
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(json.dumps(bad_payload))

        # 2. Bad digest string.
        bad_digest = copy.deepcopy(env)
        bad_digest["digest_sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(json.dumps(bad_digest))

        # 3. NaN JSON constant rejected.
        nan_text = raw.decode("utf-8").replace("17500.0", "NaN", 1)
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(nan_text)

        # 4. Duplicate JSON key rejected.
        dup_text = raw.decode("utf-8").replace(
            '"schema_version":"ppc.equipment_history.v1"',
            '"schema_version":"ppc.equipment_history.v1","schema_version":"ppc.equipment_history.v1"',
            1,
        )
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(dup_text)

        # 5. Naive timestamp inside payload (with recomputed digest) still rejected.
        naive_env = copy.deepcopy(env)
        naive_env["payload"]["states"][0]["as_of_utc"] = "2028-01-01T00:00:00"
        naive_env["digest_sha256"] = hashlib.sha256(
            json.dumps(naive_env["payload"], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(json.dumps(naive_env))

        # 6. Broken lineage sequence (with recomputed digest) rejected.
        def _resign(envelope: dict) -> str:
            envelope["digest_sha256"] = hashlib.sha256(
                json.dumps(envelope["payload"], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            return json.dumps(envelope)

        lin_env = copy.deepcopy(env)
        lin_env["payload"]["lineage_events"][0]["seq"] = 99
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(lin_env))

        # 7. Boolean seq in lineage_events rejected.
        for bad_seq in (False, True):
            bool_seq_env = copy.deepcopy(env)
            bool_seq_env["payload"]["lineage_events"][0]["seq"] = bad_seq
            with self.subTest(bad_seq=bad_seq), self.assertRaises(ValueError):
                eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(bool_seq_env))

        # 8. Naive timestamp in lineage_events rejected.
        naive_lin = copy.deepcopy(env)
        naive_lin["payload"]["lineage_events"][0]["as_of_utc"] = "2028-01-01T00:00:00"
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(naive_lin))

        # 9. Missing parent_checkpoint_digest for seq > 0 rejected.
        no_parent_lin = copy.deepcopy(env)
        no_parent_lin["payload"]["lineage_events"][1]["parent_checkpoint_digest"] = None
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(no_parent_lin))

        # 10. Non-canonical payloads (unsorted states, +00:00 timestamp) rejected even if re-signed.
        unsorted_env = copy.deepcopy(env)
        unsorted_env["payload"]["states"] = list(reversed(unsorted_env["payload"]["states"]))
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(unsorted_env))

        offset_env = copy.deepcopy(env)
        offset_env["payload"]["states"][0]["as_of_utc"] = "2028-01-01T00:00:00+00:00"
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(offset_env))

        # 11. Duplicate producer write record on load rejected.
        advanced = base.advance_interval(
            ("5A", "unit5a-v2-2027-2028", "R-5102"),
            start_utc="2028-01-01T00:00:00Z",
            end_utc="2028-02-01T00:00:00Z",
            producer_id="wm3.HydroprocessingWABTAgingModel",
            quantity_updates={"wabt_c": 368.1},
        )
        dup_wr_env = json.loads(advanced.to_checkpoint_bytes().decode("utf-8"))
        dup_wr_env["payload"]["producer_writes"].append(
            copy.deepcopy(dup_wr_env["payload"]["producer_writes"][0])
        )
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(dup_wr_env))

        # 12. ArchivedRecord details: non-mapping raises ValueError; |int| > 2**53 rejected.
        cleaned = base.clean_exchanger(
            ("CDU-100", "wm3-180d", "E-101"),
            recovery_fraction=0.5,
            event_utc="2028-01-02T00:00:00Z",
            producer_id="ops.cleaning",
        )
        arch_dict = cleaned.archived_snapshots[0].to_dict()
        bad_non_map = copy.deepcopy(arch_dict)
        bad_non_map["details"] = ["not", "a", "mapping"]
        with self.assertRaises(ValueError):
            eh.ArchivedRecord.from_dict(bad_non_map)
        bad_big_int = copy.deepcopy(arch_dict)
        bad_big_int["details"]["corrupt_count"] = (1 << 53) + 1
        with self.assertRaises(ValueError):
            eh.ArchivedRecord.from_dict(bad_big_int)

    def test_lineage_event_non_mapping_schema_offline_and_canonical_numbers(self) -> None:
        base = _seed_ledger()
        advanced = base.advance_interval(
            ("5A", "unit5a-v2-2027-2028", "R-5102"),
            start_utc="2028-01-01T00:00:00Z",
            end_utc="2028-02-01T00:00:00Z",
            producer_id="wm3.HydroprocessingWABTAgingModel",
            quantity_updates={"wabt_c": 368.1},
        )
        env = json.loads(advanced.to_checkpoint_bytes().decode("utf-8"))

        def _resign(envelope: dict) -> str:
            envelope["digest_sha256"] = hashlib.sha256(
                json.dumps(envelope["payload"], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            return json.dumps(envelope)

        # Non-mapping lineage entries raise ValueError (not TypeError) on load and construction.
        for bad_entries in ([None], [123], [True]):
            bad_env = copy.deepcopy(env)
            bad_env["payload"]["lineage_events"] = bad_entries
            with self.subTest(bad_entries=bad_entries), self.assertRaises(ValueError):
                eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(bad_env))
        for bad_direct in ((None,), (123,), ([["seq", 0]],)):
            with self.subTest(bad_direct=bad_direct), self.assertRaises(ValueError):
                eh.EquipmentHistoryLedger(lineage_events=bad_direct)  # type: ignore[arg-type]

        # Offline-interval invariant: on_stream_hours == 0.0 with allow_offline=False rejected on load.
        bad_offline = copy.deepcopy(env)
        bad_offline["payload"]["lineage_events"][-1]["on_stream_hours"] = 0.0
        bad_offline["payload"]["lineage_events"][-1]["allow_offline"] = False
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(bad_offline))

        # Missing required keys rejected.
        for missing_key in ("allow_offline", "d05_digest"):
            miss_env = copy.deepcopy(env)
            del miss_env["payload"]["lineage_events"][-1][missing_key]
            with self.subTest(missing_key=missing_key), self.assertRaises(ValueError):
                eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(miss_env))
        miss_parent0 = copy.deepcopy(env)
        del miss_parent0["payload"]["lineage_events"][0]["parent_checkpoint_digest"]
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(miss_parent0))

        # Extra unknown key rejected.
        extra_env = copy.deepcopy(env)
        extra_env["payload"]["lineage_events"][0]["extra_field"] = "injected"
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(extra_env))

        # Non-canonical numbers (int instead of float, -0.0) rejected.
        int_hours_env = copy.deepcopy(env)
        int_hours_env["payload"]["lineage_events"][-1]["elapsed_utc_hours"] = 744
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(int_hours_env))

        neg_zero_env = copy.deepcopy(env)
        neg_zero_env["payload"]["lineage_events"][-1]["on_stream_hours"] = -0.0
        neg_zero_env["payload"]["lineage_events"][-1]["allow_offline"] = True
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(neg_zero_env))

    def test_strict_allow_offline_non_mapping_updates_and_producer_provenance_conflict(self) -> None:
        base = _seed_ledger()
        key = ("5A", "unit5a-v2-2027-2028", "R-5102")
        for bad_flag in ("false", 1):
            with self.subTest(bad_flag=bad_flag), self.assertRaises(ValueError):
                base.advance_interval(
                    key,
                    start_utc="2028-01-01T00:00:00Z",
                    end_utc="2028-01-02T00:00:00Z",
                    producer_id="wm3.HydroprocessingWABTAgingModel",
                    on_stream_hours=0.0,
                    allow_offline=bad_flag,  # type: ignore[arg-type]
                )
        with self.assertRaises(ValueError):
            base.advance_interval(
                key,
                start_utc="2028-01-01T00:00:00Z",
                end_utc="2028-02-01T00:00:00Z",
                producer_id="wm3.HydroprocessingWABTAgingModel",
                quantity_updates=[("wabt_c", 368.1)],  # type: ignore[arg-type]
            )
        digest = "a" * 64
        existing = (
            eh.ProducerWriteRecord(
                unit_id="5A",
                campaign_id="unit5a-v2-2027-2028",
                equipment_id="R-5102",
                quantity="wabt_c",
                producer_id="wm3.HydroprocessingWABTAgingModel",
                start_utc="2028-01-01T00:00:00Z",
                end_utc="2028-02-01T00:00:00Z",
                payload_digest=digest,
                provenance_class="SYNTHETIC",
            ),
        )
        mismatched = eh.ProducerWriteRecord(
            unit_id="5A",
            campaign_id="unit5a-v2-2027-2028",
            equipment_id="R-5102",
            quantity="wabt_c",
            producer_id="wm3.HydroprocessingWABTAgingModel",
            start_utc="2028-01-01T00:00:00Z",
            end_utc="2028-02-01T00:00:00Z",
            payload_digest=digest,
            provenance_class="DERIVED",
        )
        with self.assertRaises(ValueError):
            eh.check_producer_write(existing, mismatched)

    def test_d05_record_validation(self) -> None:
        rec = _make_d05()
        roundtrip = eh.D05Record.from_dict(rec.to_dict())
        self.assertEqual(roundtrip.to_dict(), rec.to_dict())

        # Invalid provenance class rejected.
        bad = copy.deepcopy(rec.to_dict())
        bad["disposition"]["provenance_class"] = "GUESSED"
        with self.assertRaises(ValueError):
            eh.D05Record.from_dict(bad)

        # Missing required field rejected.
        missing = copy.deepcopy(rec.to_dict())
        del missing["post_work_outcome"]
        with self.assertRaises(ValueError):
            eh.D05Record.from_dict(missing)

    def test_neon_high_round3_regressions(self) -> None:
        # 1. advance_interval rejects silent exchanger cleaning, silent WABT reset, and SOR/EOR mutation.
        e101 = eh.EquipmentState(
            state_id="s-e101",
            equipment_id="E-101",
            unit_id="1A",
            campaign_id="camp-1",
            stream_id="crude-preheat",
            campaign_index=1,
            campaign_hours=100.0,
            cumulative_operating_hours=100.0,
            as_of_utc="2026-01-01T00:00:00Z",
            producer_id="prod",
            parent_checkpoint_digest=None,
            provenance_class="SYNTHETIC",
            rf_m2_k_w=0.0024,
        )
        l_ex = eh.EquipmentHistoryLedger().register_equipment(e101)
        with self.assertRaises(ValueError):
            l_ex.advance_interval(
                e101.key,
                start_utc="2026-01-01T00:00:00Z",
                end_utc="2026-01-02T00:00:00Z",
                on_stream_hours=24.0,
                producer_id="prod",
                quantity_updates={"rf_m2_k_w": 0.0},
                provenance_class="SYNTHETIC",
            )
        r5102 = eh.EquipmentState(
            state_id="s-r5102",
            equipment_id="R-5102",
            unit_id="5A",
            campaign_id="camp-1",
            stream_id="hdt-bed",
            campaign_index=1,
            campaign_hours=100.0,
            cumulative_operating_hours=100.0,
            as_of_utc="2026-01-01T00:00:00Z",
            producer_id="prod",
            parent_checkpoint_digest=None,
            provenance_class="SYNTHETIC",
            wabt_c=366.5,
            sor_wabt_c=335.0,
            eor_wabt_c=380.0,
        )
        l_rx = eh.EquipmentHistoryLedger().register_equipment(r5102)
        with self.assertRaises(ValueError):
            l_rx.advance_interval(
                r5102.key,
                start_utc="2026-01-01T00:00:00Z",
                end_utc="2026-01-02T00:00:00Z",
                on_stream_hours=24.0,
                producer_id="prod",
                quantity_updates={"wabt_c": 335.0},
                provenance_class="SYNTHETIC",
            )
        with self.assertRaises(ValueError):
            l_rx.advance_interval(
                r5102.key,
                start_utc="2026-01-01T00:00:00Z",
                end_utc="2026-01-02T00:00:00Z",
                on_stream_hours=24.0,
                producer_id="prod",
                quantity_updates={"eor_wabt_c": 400.0},
                provenance_class="SYNTHETIC",
            )

        # 2. Negative zero normalizes to +0.0 before digesting so retry with +0.0 is idempotent.
        e_zero = eh.EquipmentState(
            state_id="s-ez",
            equipment_id="E-102",
            unit_id="1A",
            campaign_id="camp-1",
            stream_id="crude-preheat-2",
            campaign_index=1,
            campaign_hours=0.0,
            cumulative_operating_hours=0.0,
            as_of_utc="2026-01-01T00:00:00Z",
            producer_id="prod",
            parent_checkpoint_digest=None,
            provenance_class="SYNTHETIC",
            rf_m2_k_w=0.0,
        )
        l_z = eh.EquipmentHistoryLedger().register_equipment(e_zero).advance_interval(
            e_zero.key,
            start_utc="2026-01-01T00:00:00Z",
            end_utc="2026-01-02T00:00:00Z",
            on_stream_hours=24.0,
            producer_id="prod",
            quantity_updates={"rf_m2_k_w": -0.0},
            provenance_class="SYNTHETIC",
        )
        l_z_retry = l_z.advance_interval(
            e_zero.key,
            start_utc="2026-01-01T00:00:00Z",
            end_utc="2026-01-02T00:00:00Z",
            on_stream_hours=24.0,
            producer_id="prod",
            quantity_updates={"rf_m2_k_w": 0.0},
            provenance_class="SYNTHETIC",
        )
        self.assertEqual(l_z_retry.checkpoint_digest(), l_z.checkpoint_digest())

        # 3. check_producer_write scans past an earlier idempotent match to catch a later conflict.
        w_ok = eh.ProducerWriteRecord(
            unit_id="1A",
            campaign_id="c1",
            equipment_id="E-101",
            quantity="rf_m2_k_w",
            producer_id="p1",
            start_utc="2026-01-01T00:00:00Z",
            end_utc="2026-01-02T00:00:00Z",
            payload_digest="a" * 64,
            provenance_class="SYNTHETIC",
        )
        w_bad = eh.ProducerWriteRecord(
            unit_id="1A",
            campaign_id="c1",
            equipment_id="E-101",
            quantity="rf_m2_k_w",
            producer_id="p2",
            start_utc="2026-01-01T12:00:00Z",
            end_utc="2026-01-02T12:00:00Z",
            payload_digest="b" * 64,
            provenance_class="SYNTHETIC",
        )
        with self.assertRaises(ValueError):
            eh.check_producer_write((w_ok, w_bad), w_ok)

        # 4. assert_no_silent_age_reset rejects erasing/adding tracked fields (including ecat_age_hours and ni_ppmw).
        from dataclasses import replace as dc_replace
        with self.assertRaises(ValueError):
            eh.assert_no_silent_age_reset(e101, dc_replace(e101, rf_m2_k_w=None))
        with self.assertRaises(ValueError):
            eh.assert_no_silent_age_reset(r5102, dc_replace(r5102, wabt_c=None))
        fcc_st = dc_replace(e101, ecat_age_hours=12.0, ni_ppmw=100.0)
        with self.assertRaises(ValueError):
            eh.assert_no_silent_age_reset(fcc_st, dc_replace(fcc_st, ecat_age_hours=None))
        with self.assertRaises(ValueError):
            eh.assert_no_silent_age_reset(fcc_st, dc_replace(fcc_st, ni_ppmw=None))
        with self.assertRaises(ValueError):
            eh.assert_no_silent_age_reset(e101, dc_replace(e101, ni_ppmw=50.0))

        # 5. Direct EquipmentHistoryLedger construction rejects stripped history, tampered state values/metadata,
        # list aliasing, untracked/bogus producer_writes quantities, and non-None genesis parent_checkpoint_digest.
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger(states=((e101.key, e101),))
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger(
                states=l_z.states,
                producer_writes=(),
                lineage_events=l_z.lineage_events,
            )
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger(
                states=((e_zero.key, dc_replace(l_z.get_state(e_zero.key), producer_id="rogue")),),
                producer_writes=l_z.producer_writes,
                lineage_events=l_z.lineage_events,
            )
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger(
                states=((e_zero.key, dc_replace(l_z.get_state(e_zero.key), campaign_hours=0.0)),),
                producer_writes=l_z.producer_writes,
                lineage_events=l_z.lineage_events,
            )
        bogus_wr = eh.ProducerWriteRecord(
            unit_id=e_zero.unit_id,
            campaign_id=e_zero.campaign_id,
            equipment_id=e_zero.equipment_id,
            quantity="wabt_c",
            producer_id="prod",
            start_utc="2026-01-01T00:00:00Z",
            end_utc="2026-01-02T00:00:00Z",
            payload_digest="c" * 64,
            provenance_class="SYNTHETIC",
        )
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger(
                states=l_z.states,
                producer_writes=(*l_z.producer_writes, bogus_wr),
                lineage_events=l_z.lineage_events,
            )
        with self.assertRaises(ValueError):
            l_ex.replace_catalyst_or_regenerate(
                e101.key,
                event_utc="2026-01-02T00:00:00Z",
                producer_id="prod",
            )
        bad_gen_ev = copy.deepcopy(dict(l_z.lineage_events[0]))
        bad_gen_ev["parent_checkpoint_digest"] = "0" * 64
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger(
                states=l_z.states,
                producer_writes=l_z.producer_writes,
                lineage_events=(bad_gen_ev, *l_z.lineage_events[1:]),
            )
        # List aliasing and generator inputs materialize safely as immutable tuples.
        st_list = list(l_z.states)
        wr_list = list(l_z.producer_writes)
        l_list = eh.EquipmentHistoryLedger(states=st_list, producer_writes=wr_list, lineage_events=list(l_z.lineage_events))
        st_list.clear()
        wr_list.clear()
        self.assertEqual(l_list.checkpoint_digest(), l_z.checkpoint_digest())
        l_gen = eh.EquipmentHistoryLedger(
            states=(p for p in l_z.states),
            producer_writes=(w for w in l_z.producer_writes),
            lineage_events=(e for e in l_z.lineage_events),
        )
        self.assertIsInstance(l_gen.states, tuple)
        self.assertIsInstance(l_gen.producer_writes, tuple)
        self.assertEqual(l_gen.checkpoint_digest(), l_z.checkpoint_digest())
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger(lineage_events=({"seq": 0, "action": "BOGUS"},))

    def test_round6_clean_exchanger_validation_regressions(self) -> None:
        from dataclasses import replace as dc_replace

        def _resign_bytes(ledger: eh.EquipmentHistoryLedger, mutator) -> bytes:
            env = json.loads(ledger.to_checkpoint_bytes().decode("utf-8"))
            mutator(env["payload"])
            env["digest_sha256"] = hashlib.sha256(
                json.dumps(env["payload"], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            return json.dumps(env).encode("utf-8")

        # 1. CLEAN_EXCHANGER on equipment with rf_m2_k_w=None and missing/None rf_after_m2_k_w rejected.
        no_rf = eh.EquipmentState(
            state_id="st-no-rf",
            equipment_id="R-5102",
            unit_id="5A",
            campaign_id="c-norf",
            stream_id="S-1",
            campaign_index=1,
            campaign_hours=100.0,
            cumulative_operating_hours=100.0,
            as_of_utc="2028-01-01T00:00:00Z",
            producer_id="prod",
            wabt_c=350.0,
            sor_wabt_c=335.0,
            eor_wabt_c=385.0,
        )
        l_norf = eh.EquipmentHistoryLedger().register_equipment(no_rf)
        bad_arch = eh.ArchivedRecord(
            archive_id="clean-bogus-0001",
            reason="CLEANING",
            archived_at_utc="2028-01-02T00:00:00Z",
            producer_id="ops.clean",
            snapshot=no_rf,
            details={
                "recovery_fraction": 1.0,
                "rf_before_m2_k_w": None,
                "rf_after_m2_k_w": None,
                "provenance_class": "SYNTHETIC",
            },
        )
        bad_st = dc_replace(no_rf, state_id="st-bad-clean", as_of_utc="2028-01-02T00:00:00Z", producer_id="ops.clean", parent_checkpoint_digest=l_norf.checkpoint_digest())
        bad_ev = {
            "seq": 1,
            "action": "CLEAN_EXCHANGER",
            "key": list(no_rf.key),
            "state_id": "st-bad-clean",
            "archive_id": "clean-bogus-0001",
            "as_of_utc": "2028-01-02T00:00:00Z",
            "d05_digest": None,
            "producer_id": "ops.clean",
            "parent_checkpoint_digest": l_norf.checkpoint_digest(),
            "provenance_class": "SYNTHETIC",
        }
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger(
                states=((no_rf.key, bad_st),),
                archived_snapshots=(bad_arch,),
                lineage_events=(*l_norf.lineage_events, bad_ev),
            )

        # 2. Full-clean rf_after_m2_k_w=False (bool == 0.0) rejected on direct construction and checkpoint load.
        both = eh.EquipmentState(
            state_id="st-both",
            equipment_id="E-5101",
            unit_id="5A",
            campaign_id="c-clean",
            stream_id="S-BOTH",
            campaign_index=1,
            campaign_hours=100.0,
            cumulative_operating_hours=100.0,
            as_of_utc="2028-01-01T00:00:00Z",
            producer_id="prod",
            rf_m2_k_w=0.002,
            wabt_c=350.0,
            sor_wabt_c=335.0,
            eor_wabt_c=385.0,
            ecat_age_hours=100.0,
        )
        cleaned = eh.EquipmentHistoryLedger().register_equipment(both).clean_exchanger(
            both.key,
            recovery_fraction=1.0,
            event_utc="2028-01-02T00:00:00Z",
            producer_id="ops.clean",
        )
        c_arch = cleaned.archived_snapshots[0]
        bool_arch = dc_replace(c_arch, details={**c_arch.details, "rf_after_m2_k_w": False})
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger(
                states=cleaned.states,
                archived_snapshots=(bool_arch,),
                lineage_events=cleaned.lineage_events,
            )
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(
                _resign_bytes(cleaned, lambda p: p["archived_snapshots"][0]["details"].__setitem__("rf_after_m2_k_w", False))
            )

        # 3. Forged recovery_fraction (out of range) and increasing rf rejected.
        for bad_details in (
            {**c_arch.details, "recovery_fraction": 1.5},
            {**c_arch.details, "recovery_fraction": 0.0},
            {**c_arch.details, "rf_after_m2_k_w": 0.005},
        ):
            with self.subTest(bad_details=bad_details), self.assertRaises(ValueError):
                eh.EquipmentHistoryLedger(
                    states=cleaned.states,
                    archived_snapshots=(dc_replace(c_arch, details=bad_details),),
                    lineage_events=cleaned.lineage_events,
                )

        # 4. Tampered untouched fields after CLEAN_EXCHANGER rejected.
        cur_st = cleaned.get_state(both.key)
        for bad_field in (
            {"stream_id": "S-TAMPER"},
            {"wabt_c": 335.0},
            {"ecat_age_hours": None},
        ):
            with self.subTest(bad_field=bad_field), self.assertRaises(ValueError):
                eh.EquipmentHistoryLedger(
                    states=((both.key, dc_replace(cur_st, **bad_field)),),
                    archived_snapshots=cleaned.archived_snapshots,
                    lineage_events=cleaned.lineage_events,
                )

        # 5. Non-latest forged CLEAN_EXCHANGER and carried-forward rf tamper after CLEAN_EXCHANGER rejected.
        after_adv = cleaned.advance_interval(
            both.key,
            start_utc="2028-01-02T00:00:00Z",
            end_utc="2028-01-03T00:00:00Z",
            producer_id="prod",
            quantity_updates={"wabt_c": 351.0},
        )
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(
                _resign_bytes(after_adv, lambda p: p["archived_snapshots"][0]["details"].__setitem__("recovery_fraction", 2.0))
            )
        adv_st = after_adv.get_state(both.key)
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger(
                states=((both.key, dc_replace(adv_st, rf_m2_k_w=0.001)),),
                producer_writes=after_adv.producer_writes,
                archived_snapshots=after_adv.archived_snapshots,
                lineage_events=after_adv.lineage_events,
            )

    def test_round6_replace_catalyst_validation_and_sor_wabt_regressions(self) -> None:
        from dataclasses import replace as dc_replace

        def _resign_bytes(ledger: eh.EquipmentHistoryLedger, mutator) -> bytes:
            env = json.loads(ledger.to_checkpoint_bytes().decode("utf-8"))
            mutator(env["payload"])
            env["digest_sha256"] = hashlib.sha256(
                json.dumps(env["payload"], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            return json.dumps(env).encode("utf-8")

        base = _seed_ledger()
        fcc_key = ("4A", "wm3-180d", "FCC-4A")
        r5102_key = ("5A", "unit5a-v2-2027-2028", "R-5102")
        e101_key = ("CDU-100", "wm3-180d", "E-101")

        # 1. FCC replacement erasing ecat_age_hours (1200.0 -> None) rejected.
        rep_fcc = base.replace_catalyst_or_regenerate(
            fcc_key,
            event_utc="2028-01-02T00:00:00Z",
            producer_id="ops.fcc",
            new_activity=0.98,
        )
        m = rep_fcc._state_map()
        m[fcc_key] = dc_replace(m[fcc_key], ecat_age_hours=None)
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger(
                states=tuple(sorted(m.items())),
                producer_writes=rep_fcc.producer_writes,
                archived_campaigns=rep_fcc.archived_campaigns,
                lineage_events=rep_fcc.lineage_events,
            )

        # 2. R-5102 replacement injecting ecat_age_hours (None -> 0.0), mutating untouched fields, or flipping tracked fields rejected.
        rep_r = base.replace_catalyst_or_regenerate(
            r5102_key,
            event_utc="2028-01-02T00:00:00Z",
            producer_id="ops.r5102",
        )
        for bad_patch in (
            {"ecat_age_hours": 0.0},
            {"stream_id": "S-TAMPER"},
            {"sor_wabt_c": 330.0},
            {"wabt_c": None},
            {"activity": 0.9},
        ):
            mr = rep_r._state_map()
            mr[r5102_key] = dc_replace(mr[r5102_key], **bad_patch)
            with self.subTest(bad_patch=bad_patch), self.assertRaises(ValueError):
                eh.EquipmentHistoryLedger(
                    states=tuple(sorted(mr.items())),
                    producer_writes=rep_r.producer_writes,
                    archived_campaigns=rep_r.archived_campaigns,
                    lineage_events=rep_r.lineage_events,
                )

        # 3. Forged replacement archive details (prior_campaign_hours mismatch, bool prior_campaign_index) rejected.
        r_arch = rep_r.archived_campaigns[0]
        for bad_det in (
            {**r_arch.details, "prior_campaign_hours": 1.0},
            {**r_arch.details, "prior_campaign_index": True},
        ):
            with self.subTest(bad_det=bad_det), self.assertRaises(ValueError):
                eh.EquipmentHistoryLedger(
                    states=rep_r.states,
                    producer_writes=rep_r.producer_writes,
                    archived_campaigns=(dc_replace(r_arch, details=bad_det),),
                    lineage_events=rep_r.lineage_events,
                )

        # 4. Direct-constructed replacement on pure exchanger E-101 rejected.
        e101_st = base.get_state(e101_key)
        e_only = eh.EquipmentHistoryLedger().register_equipment(e101_st)
        e_arch = eh.ArchivedRecord(
            archive_id="camp-e101-bad",
            reason="REPLACEMENT_OR_REGENERATION",
            archived_at_utc="2028-01-02T00:00:00Z",
            producer_id="ops.bad",
            snapshot=e101_st,
            details={
                "prior_campaign_index": 1,
                "prior_campaign_hours": e101_st.campaign_hours,
                "preserved_cumulative_operating_hours": e101_st.cumulative_operating_hours,
                "provenance_class": "SYNTHETIC",
            },
        )
        e_after = dc_replace(
            e101_st,
            state_id="st-e-after",
            campaign_index=2,
            campaign_hours=0.0,
            as_of_utc="2028-01-02T00:00:00Z",
            producer_id="ops.bad",
            parent_checkpoint_digest=e_only.checkpoint_digest(),
        )
        e_ev = {
            "seq": 1,
            "action": "REPLACE_CATALYST_OR_REGENERATE",
            "key": list(e101_key),
            "state_id": "st-e-after",
            "archive_id": "camp-e101-bad",
            "prior_campaign_index": 1,
            "new_campaign_index": 2,
            "as_of_utc": "2028-01-02T00:00:00Z",
            "d05_digest": None,
            "producer_id": "ops.bad",
            "parent_checkpoint_digest": e_only.checkpoint_digest(),
            "provenance_class": "SYNTHETIC",
        }
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger(
                states=((e101_key, e_after),),
                archived_campaigns=(e_arch,),
                lineage_events=(*e_only.lineage_events, e_ev),
            )

        # 5. campaign_index regression (2 -> 1) or jump (2 -> 99) after subsequent ADVANCE_INTERVAL rejected.
        rep_then_adv = rep_r.advance_interval(
            r5102_key,
            start_utc="2028-01-02T00:00:00Z",
            end_utc="2028-01-03T00:00:00Z",
            producer_id="prod",
            quantity_updates={"wabt_c": 336.0},
        )
        for bad_idx in (1, 99):
            mi = rep_then_adv._state_map()
            mi[r5102_key] = dc_replace(mi[r5102_key], campaign_index=bad_idx)
            with self.subTest(bad_idx=bad_idx), self.assertRaises(ValueError):
                eh.EquipmentHistoryLedger(
                    states=tuple(sorted(mi.items())),
                    producer_writes=rep_then_adv.producer_writes,
                    archived_campaigns=rep_then_adv.archived_campaigns,
                    lineage_events=rep_then_adv.lineage_events,
                )

        # 6. Non-contiguous successive replacements (1 -> 2 then 3 -> 4) rejected.
        rep_twice = rep_r.replace_catalyst_or_regenerate(
            r5102_key,
            event_utc="2028-01-03T00:00:00Z",
            producer_id="ops.r5102",
        )
        with self.assertRaises(ValueError):
            def _bump_second_rep(p: dict) -> None:
                p["archived_campaigns"][1]["snapshot"]["campaign_index"] = 3
                p["archived_campaigns"][1]["details"]["prior_campaign_index"] = 3
                p["lineage_events"][-1]["prior_campaign_index"] = 3
                p["lineage_events"][-1]["new_campaign_index"] = 4
                for s in p["states"]:
                    if s["equipment_id"] == "R-5102":
                        s["campaign_index"] = 4
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign_bytes(rep_twice, _bump_second_rep))

        # 7. sor_wabt_c=335.0 with wabt_c=None rejected (both new_wabt_c=None and new_wabt_c=335.0).
        bound_only = eh.EquipmentState(
            state_id="st-bound-only",
            equipment_id="R-5199",
            unit_id="5A",
            campaign_id="c-bound",
            stream_id="S-BOUND",
            campaign_index=1,
            campaign_hours=100.0,
            cumulative_operating_hours=100.0,
            as_of_utc="2028-01-01T00:00:00Z",
            producer_id="prod",
            sor_wabt_c=335.0,
            eor_wabt_c=385.0,
            wabt_c=None,
        )
        l_bound = eh.EquipmentHistoryLedger().register_equipment(bound_only)
        for nw in (None, 335.0):
            with self.subTest(new_wabt_c=nw), self.assertRaises(ValueError):
                l_bound.replace_catalyst_or_regenerate(
                    bound_only.key,
                    event_utc="2028-01-02T00:00:00Z",
                    producer_id="ops.bad",
                    new_wabt_c=nw,
                )

    def test_round6_multi_interval_carry_forward_and_parent_digest_regressions(self) -> None:
        from dataclasses import replace as dc_replace

        def _resign_bytes(ledger: eh.EquipmentHistoryLedger, mutator) -> bytes:
            env = json.loads(ledger.to_checkpoint_bytes().decode("utf-8"))
            mutator(env["payload"])
            env["digest_sha256"] = hashlib.sha256(
                json.dumps(env["payload"], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            return json.dumps(env).encode("utf-8")

        fcc_key = ("4A", "wm3-180d", "FCC-4A")
        d05_a = _make_d05(campaign_id="wm3-180d", on_stream_hours=744.0)
        d05_b = _make_d05(campaign_id="wm3-180d", on_stream_hours=696.0)
        base = _seed_ledger()
        m1 = base.advance_interval(
            fcc_key,
            start_utc="2028-01-01T00:00:00Z",
            end_utc="2028-02-01T00:00:00Z",
            producer_id="wm3.FCCEcatDeactivationModel",
            quantity_updates={"activity": 0.71, "ni_ppmw": 460.0, "v_ppmw": 965.0},
            d05_record=d05_a,
        )
        m2 = m1.advance_interval(
            fcc_key,
            start_utc="2028-02-01T00:00:00Z",
            end_utc="2028-03-01T00:00:00Z",
            producer_id="wm3.FCCEcatDeactivationModel",
            quantity_updates={"activity": 0.70},
            d05_record=None,
        )
        st2 = m2.get_state(fcc_key)
        for bad_patch in (
            {"ni_ppmw": 450.0},
            {"v_ppmw": 950.0},
            {"d05_record": None},
            {"d05_record": d05_b},
            {"parent_checkpoint_digest": "0" * 64},
        ):
            mm = m2._state_map()
            mm[fcc_key] = dc_replace(st2, **bad_patch)
            with self.subTest(direct_patch=bad_patch), self.assertRaises(ValueError):
                eh.EquipmentHistoryLedger(
                    states=tuple(sorted(mm.items())),
                    producer_writes=m2.producer_writes,
                    archived_snapshots=m2.archived_snapshots,
                    archived_campaigns=m2.archived_campaigns,
                    lineage_events=m2.lineage_events,
                )
        for label, field_val in (
            ("ni_ppmw", 450.0),
            ("v_ppmw", 950.0),
            ("d05_record_none", None),
            ("d05_record_forged", d05_b.to_dict()),
            ("parent_checkpoint_digest", "0" * 64),
        ):
            f_name = "d05_record" if label.startswith("d05_record") else label
            def _mut(p: dict, fn: str = f_name, fv=field_val) -> None:
                for s in p["states"]:
                    if s["equipment_id"] == "FCC-4A":
                        s[fn] = fv
            with self.subTest(checkpoint_tamper=label), self.assertRaises(ValueError):
                eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign_bytes(m2, _mut))

        # d05_record carry-forward across REPLACE_CATALYST_OR_REGENERATE(d05_record=None) also enforced.
        rep = m2.replace_catalyst_or_regenerate(
            fcc_key,
            event_utc="2028-03-02T00:00:00Z",
            producer_id="ops.fcc",
            new_activity=0.98,
            d05_record=None,
        )
        mr = rep._state_map()
        mr[fcc_key] = dc_replace(mr[fcc_key], d05_record=None)
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger(
                states=tuple(sorted(mr.items())),
                producer_writes=rep.producer_writes,
                archived_campaigns=rep.archived_campaigns,
                lineage_events=rep.lineage_events,
            )

    def test_round7_archive_snapshot_and_operating_hour_regressions(self) -> None:
        def _resign(ledger: eh.EquipmentHistoryLedger, mutator) -> bytes:
            env = json.loads(ledger.to_checkpoint_bytes().decode("utf-8"))
            mutator(env["payload"])
            env["digest_sha256"] = hashlib.sha256(
                json.dumps(env["payload"], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            return json.dumps(env).encode("utf-8")

        def _wdig(unit_id: str, camp_id: str, eq_id: str, qty: str, val: float) -> str:
            return hashlib.sha256(
                json.dumps(
                    {"unit_id": unit_id, "campaign_id": camp_id, "equipment_id": eq_id, "quantity": qty, "value": val},
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                ).encode("utf-8")
            ).hexdigest()

        # 1. Cleaning increases fouling via mutated c_rec.snapshot (re-signed).
        e101 = eh.EquipmentState(
            state_id="st-e101-r7",
            equipment_id="E-101",
            unit_id="CDU-100",
            campaign_id="c-r7",
            stream_id="S-R7",
            campaign_index=1,
            campaign_hours=100.0,
            cumulative_operating_hours=100.0,
            as_of_utc="2028-01-01T00:00:00Z",
            producer_id="prod",
            rf_m2_k_w=0.0024,
        )
        l_clean = (
            eh.EquipmentHistoryLedger()
            .register_equipment(e101)
            .advance_interval(
                e101.key,
                start_utc="2028-01-01T00:00:00Z",
                end_utc="2028-01-02T00:00:00Z",
                producer_id="prod",
                quantity_updates={"rf_m2_k_w": 0.0030},
            )
            .clean_exchanger(e101.key, recovery_fraction=0.5, event_utc="2028-01-02T00:00:00Z", producer_id="ops")
        )
        def _clean_raises_rf(p: dict) -> None:
            p["archived_snapshots"][0]["snapshot"]["rf_m2_k_w"] = 0.5
            p["archived_snapshots"][0]["details"]["rf_before_m2_k_w"] = 0.5
            p["archived_snapshots"][0]["details"]["rf_after_m2_k_w"] = 0.25
            p["states"][0]["rf_m2_k_w"] = 0.25
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(l_clean, _clean_raises_rf))

        # 2. REPLACE -> CLEAN wiping cumulative_operating_hours rejected.
        combo = eh.EquipmentState(
            state_id="st-combo-r7",
            equipment_id="R-5105",
            unit_id="5A",
            campaign_id="c-combo",
            stream_id="S-COMBO",
            campaign_index=1,
            campaign_hours=100.0,
            cumulative_operating_hours=100.0,
            as_of_utc="2028-01-01T00:00:00Z",
            producer_id="prod",
            rf_m2_k_w=0.0020,
            wabt_c=350.0,
            sor_wabt_c=335.0,
            eor_wabt_c=385.0,
        )
        l_rc = (
            eh.EquipmentHistoryLedger()
            .register_equipment(combo)
            .replace_catalyst_or_regenerate(combo.key, event_utc="2028-01-02T00:00:00Z", producer_id="ops")
            .clean_exchanger(combo.key, recovery_fraction=0.5, event_utc="2028-01-03T00:00:00Z", producer_id="ops")
        )
        def _wipe_cum(p: dict) -> None:
            p["archived_snapshots"][0]["snapshot"]["cumulative_operating_hours"] = 0.0
            p["states"][0]["cumulative_operating_hours"] = 0.0
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(l_rc, _wipe_cum))

        # 3. CLEAN -> CLEAN increasing rf_m2_k_w above prior rf_after_m2_k_w rejected.
        l_cc = l_clean.clean_exchanger(
            e101.key, recovery_fraction=0.5, event_utc="2028-01-03T00:00:00Z", producer_id="ops"
        )
        def _cc_increase(p: dict) -> None:
            p["archived_snapshots"][1]["snapshot"]["rf_m2_k_w"] = 0.010
            p["archived_snapshots"][1]["details"]["rf_before_m2_k_w"] = 0.010
            p["archived_snapshots"][1]["details"]["rf_after_m2_k_w"] = 0.005
            p["states"][0]["rf_m2_k_w"] = 0.005
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(l_cc, _cc_increase))

        # 4. Forged r_rec.snapshot.campaign_hours / wabt_c after ADVANCE_INTERVAL rejected.
        base = _seed_ledger()
        r5102_key = ("5A", "unit5a-v2-2027-2028", "R-5102")
        l_ar = base.advance_interval(
            r5102_key,
            start_utc="2028-01-01T00:00:00Z",
            end_utc="2028-02-01T00:00:00Z",
            producer_id="wm3.HydroprocessingWABTAgingModel",
            quantity_updates={"wabt_c": 368.1},
        ).replace_catalyst_or_regenerate(r5102_key, event_utc="2028-02-01T00:00:00Z", producer_id="ops")
        def _forge_camp(p: dict) -> None:
            p["archived_campaigns"][0]["snapshot"]["campaign_hours"] = 0.0
            p["archived_campaigns"][0]["details"]["prior_campaign_hours"] = 0.0
            p["archived_campaigns"][0]["snapshot"]["wabt_c"] = 335.0
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(l_ar, _forge_camp))

        # 5. REPLACE -> ADVANCE(+24) dropping prior 17500 cumulative hours rejected.
        l_ra = base.replace_catalyst_or_regenerate(
            r5102_key, event_utc="2028-01-02T00:00:00Z", producer_id="ops"
        ).advance_interval(
            r5102_key,
            start_utc="2028-01-02T00:00:00Z",
            end_utc="2028-01-03T00:00:00Z",
            producer_id="prod",
            quantity_updates={"wabt_c": 336.0},
        )
        def _drop_prior_cum(p: dict) -> None:
            for s in p["states"]:
                if s["equipment_id"] == "R-5102":
                    s["cumulative_operating_hours"] = 24.0
            for w in p["producer_writes"]:
                if w["equipment_id"] == "R-5102" and w["quantity"] == "cumulative_operating_hours":
                    w["payload_digest"] = _wdig("5A", "unit5a-v2-2027-2028", "R-5102", "cumulative_operating_hours", 24.0)
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(l_ra, _drop_prior_cum))

        # 6. Zero-hour ADVANCE_INTERVAL despite positive on_stream_hours=744.0 rejected.
        e_zero = eh.EquipmentState(
            state_id="st-zero-r7",
            equipment_id="E-999",
            unit_id="CDU-100",
            campaign_id="c-zero-r7",
            stream_id="S-Z",
            campaign_index=1,
            campaign_hours=0.0,
            cumulative_operating_hours=0.0,
            as_of_utc="2028-01-01T00:00:00Z",
            producer_id="prod",
            rf_m2_k_w=0.001,
        )
        l_zadv = eh.EquipmentHistoryLedger().register_equipment(e_zero).advance_interval(
            e_zero.key,
            start_utc="2028-01-01T00:00:00Z",
            end_utc="2028-02-01T00:00:00Z",
            producer_id="prod",
        )
        def _zero_adv_hours(p: dict) -> None:
            p["states"][0]["campaign_hours"] = 0.0
            p["states"][0]["cumulative_operating_hours"] = 0.0
            for w in p["producer_writes"]:
                if w["quantity"] in ("campaign_hours", "cumulative_operating_hours"):
                    w["payload_digest"] = _wdig("CDU-100", "c-zero-r7", "E-999", w["quantity"], 0.0)
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(l_zadv, _zero_adv_hours))

        # 7. ADVANCE_INTERVAL decreasing rf_m2_k_w below post-clean floor rejected.
        l_ca = l_clean.advance_interval(
            e101.key,
            start_utc="2028-01-02T00:00:00Z",
            end_utc="2028-01-03T00:00:00Z",
            producer_id="prod",
            quantity_updates={"rf_m2_k_w": 0.0020},
        )
        def _drop_rf(p: dict) -> None:
            p["states"][0]["rf_m2_k_w"] = 0.0005
            for w in p["producer_writes"]:
                if w["quantity"] == "rf_m2_k_w" and w["start_utc"] == "2028-01-02T00:00:00Z":
                    w["payload_digest"] = _wdig("CDU-100", "c-r7", "E-101", "rf_m2_k_w", 0.0005)
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(l_ca, _drop_rf))

        # 8. Negative zero (-0.0) in ArchivedRecord.details rejected directly and on re-signed load.
        l_full_clean = eh.EquipmentHistoryLedger().register_equipment(e101).clean_exchanger(
            e101.key, recovery_fraction=1.0, event_utc="2028-01-02T00:00:00Z", producer_id="ops"
        )
        with self.assertRaises(ValueError):
            eh.ArchivedRecord.from_dict(
                {**l_full_clean.archived_snapshots[0].to_dict(), "details": {**l_full_clean.archived_snapshots[0].details, "rf_after_m2_k_w": -0.0}}
            )
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(
                _resign(l_full_clean, lambda p: p["archived_snapshots"][0]["details"].__setitem__("rf_after_m2_k_w", -0.0))
            )

        # Negative zero in REPLACE details (prior_campaign_hours / preserved_cumulative_operating_hours).
        e_cat_zero = eh.EquipmentState(
            state_id="st-cat-zero",
            equipment_id="R-5109",
            unit_id="5A",
            campaign_id="c-cz",
            stream_id="S-CZ",
            campaign_index=1,
            campaign_hours=0.0,
            cumulative_operating_hours=0.0,
            as_of_utc="2028-01-01T00:00:00Z",
            producer_id="prod",
            wabt_c=335.0,
            sor_wabt_c=335.0,
            eor_wabt_c=385.0,
        )
        l_rep_zero = eh.EquipmentHistoryLedger().register_equipment(e_cat_zero).replace_catalyst_or_regenerate(
            e_cat_zero.key, event_utc="2028-01-02T00:00:00Z", producer_id="ops"
        )
        for bad_k in ("prior_campaign_hours", "preserved_cumulative_operating_hours"):
            with self.subTest(bad_k=bad_k), self.assertRaises(ValueError):
                eh.EquipmentHistoryLedger.from_checkpoint_bytes(
                    _resign(l_rep_zero, lambda p, k=bad_k: p["archived_campaigns"][0]["details"].__setitem__(k, -0.0))
                )

    def test_round7_d05_campaign_index_and_sor_wabt_positive_path(self) -> None:
        from dataclasses import replace as dc_replace

        def _resign(ledger: eh.EquipmentHistoryLedger, mutator) -> bytes:
            env = json.loads(ledger.to_checkpoint_bytes().decode("utf-8"))
            mutator(env["payload"])
            env["digest_sha256"] = hashlib.sha256(
                json.dumps(env["payload"], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            return json.dumps(env).encode("utf-8")

        base = _seed_ledger()
        r5102_key = ("5A", "unit5a-v2-2027-2028", "R-5102")
        r5101_key = ("5A", "unit5a-v2-2027-2028", "R-5101")
        e101_key = ("CDU-100", "wm3-180d", "E-101")
        forged_d05 = _make_d05(on_stream_hours=123.0)

        # 1. REGISTER(d05) -> REPLACE(d05=None): wiping or forging st.d05_record rejected.
        rep_r = base.replace_catalyst_or_regenerate(
            r5102_key, event_utc="2028-01-02T00:00:00Z", producer_id="ops", d05_record=None
        )
        for bad_d05 in (None, forged_d05):
            mr = rep_r._state_map()
            mr[r5102_key] = dc_replace(mr[r5102_key], d05_record=bad_d05)
            with self.subTest(bad_d05=bad_d05 is None), self.assertRaises(ValueError):
                eh.EquipmentHistoryLedger(
                    states=tuple(sorted(mr.items())),
                    producer_writes=rep_r.producer_writes,
                    archived_campaigns=rep_r.archived_campaigns,
                    lineage_events=rep_r.lineage_events,
                )

        # 2. REGISTER(d05=None) -> ADVANCE(d05=None): injecting st.d05_record rejected.
        adv_no_d05 = base.advance_interval(
            r5101_key,
            start_utc="2028-01-01T00:00:00Z",
            end_utc="2028-01-02T00:00:00Z",
            producer_id="prod",
            quantity_updates={"wabt_c": 360.0},
            d05_record=None,
        )
        m_inj = adv_no_d05._state_map()
        m_inj[r5101_key] = dc_replace(m_inj[r5101_key], d05_record=forged_d05)
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger(
                states=tuple(sorted(m_inj.items())),
                producer_writes=adv_no_d05.producer_writes,
                lineage_events=adv_no_d05.lineage_events,
            )

        # 3. REGISTER -> CLEAN -> ADVANCE jumping campaign_index rejected.
        l_ca = (
            eh.EquipmentHistoryLedger()
            .register_equipment(base.get_state(e101_key))
            .clean_exchanger(e101_key, recovery_fraction=0.5, event_utc="2028-01-01T00:00:00Z", producer_id="ops")
            .advance_interval(e101_key, start_utc="2028-01-01T00:00:00Z", end_utc="2028-01-02T00:00:00Z", producer_id="prod")
        )
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger(
                states=((e101_key, dc_replace(l_ca.get_state(e101_key), campaign_index=99)),),
                producer_writes=l_ca.producer_writes,
                archived_snapshots=l_ca.archived_snapshots,
                lineage_events=l_ca.lineage_events,
            )

        # 4. REGISTER -> ADVANCE tampering campaign_index rejected.
        m_ci = adv_no_d05._state_map()
        m_ci[r5101_key] = dc_replace(m_ci[r5101_key], campaign_index=4)
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger(
                states=tuple(sorted(m_ci.items())),
                producer_writes=adv_no_d05.producer_writes,
                lineage_events=adv_no_d05.lineage_events,
            )

        # 5. REPLACE(1 -> 2) -> CLEAN(snapshot.campaign_index=99) -> ADVANCE(st.campaign_index=2) rejected.
        combo = eh.EquipmentState(
            state_id="st-combo-ci",
            equipment_id="R-5110",
            unit_id="5A",
            campaign_id="c-ci",
            stream_id="S-CI",
            campaign_index=1,
            campaign_hours=100.0,
            cumulative_operating_hours=100.0,
            as_of_utc="2028-01-01T00:00:00Z",
            producer_id="prod",
            rf_m2_k_w=0.002,
            wabt_c=350.0,
            sor_wabt_c=335.0,
            eor_wabt_c=385.0,
        )
        l_rca = (
            eh.EquipmentHistoryLedger()
            .register_equipment(combo)
            .replace_catalyst_or_regenerate(combo.key, event_utc="2028-01-02T00:00:00Z", producer_id="ops")
            .clean_exchanger(combo.key, recovery_fraction=0.5, event_utc="2028-01-02T00:00:00Z", producer_id="ops")
            .advance_interval(combo.key, start_utc="2028-01-02T00:00:00Z", end_utc="2028-01-03T00:00:00Z", producer_id="prod")
        )
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(
                _resign(l_rca, lambda p: p["archived_snapshots"][0]["snapshot"].__setitem__("campaign_index", 99))
            )

        # 6. Positive path: sor_wabt_c=335.0, wabt_c=None, activity=0.72 replaces activity and keeps wabt_c=None.
        act_with_bounds = eh.EquipmentState(
            state_id="st-act-bounds",
            equipment_id="R-5120",
            unit_id="5A",
            campaign_id="c-act",
            stream_id="S-ACT",
            campaign_index=1,
            campaign_hours=100.0,
            cumulative_operating_hours=100.0,
            as_of_utc="2028-01-01T00:00:00Z",
            producer_id="prod",
            sor_wabt_c=335.0,
            eor_wabt_c=385.0,
            wabt_c=None,
            activity=0.72,
        )
        rep_pos = (
            eh.EquipmentHistoryLedger()
            .register_equipment(act_with_bounds)
            .replace_catalyst_or_regenerate(
                act_with_bounds.key,
                event_utc="2028-01-02T00:00:00Z",
                producer_id="ops",
                new_activity=0.98,
            )
        )
        st_pos = rep_pos.get_state(act_with_bounds.key)
        self.assertIsNone(st_pos.wabt_c)
        self.assertEqual(st_pos.activity, 0.98)
        self.assertEqual(st_pos.campaign_index, 2)
        self.assertEqual(st_pos.campaign_hours, 0.0)
        self.assertEqual(st_pos.cumulative_operating_hours, 100.0)

    def test_round8_exact_hours_and_offline_write_digests(self) -> None:
        def _resign(ledger: eh.EquipmentHistoryLedger, mutator) -> bytes:
            env = json.loads(ledger.to_checkpoint_bytes().decode("utf-8"))
            mutator(env["payload"])
            env["digest_sha256"] = hashlib.sha256(
                json.dumps(env["payload"], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            return json.dumps(env).encode("utf-8")

        def _wdig(unit_id: str, camp_id: str, eq_id: str, qty: str, val: float) -> str:
            return hashlib.sha256(
                json.dumps(
                    {"unit_id": unit_id, "campaign_id": camp_id, "equipment_id": eq_id, "quantity": qty, "value": val},
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                ).encode("utf-8")
            ).hexdigest()

        base = _seed_ledger()
        fcc_key = ("4A", "wm3-180d", "FCC-4A")
        r5102_key = ("5A", "unit5a-v2-2027-2028", "R-5102")

        # 1. Sub-tolerance 1e-9 tampering on post-replace campaign_hours and ecat_age_hours rejected.
        rep_fcc = base.replace_catalyst_or_regenerate(
            fcc_key, event_utc="2028-01-02T00:00:00Z", producer_id="ops", new_activity=0.98
        ).advance_interval(
            fcc_key,
            start_utc="2028-01-02T00:00:00Z",
            end_utc="2028-01-03T00:00:00Z",
            producer_id="prod",
            on_stream_hours=1.0,
        )
        for qty, bad_val in (("campaign_hours", 1.0 - 1e-9), ("ecat_age_hours", 1.0 - 1e-9)):
            def _subtol_fcc(p: dict, q: str = qty, bv: float = bad_val) -> None:
                for s in p["states"]:
                    if s["equipment_id"] == "FCC-4A":
                        s[q] = bv
                for w in p["producer_writes"]:
                    if w["equipment_id"] == "FCC-4A" and w["quantity"] == q:
                        w["payload_digest"] = _wdig("4A", "wm3-180d", "FCC-4A", q, bv)
            with self.subTest(qty=qty), self.assertRaises(ValueError):
                eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(rep_fcc, _subtol_fcc))

        # 2. Sub-tolerance 17499.99999 vs 17500.0 rejected.
        rep_r = base.replace_catalyst_or_regenerate(
            r5102_key, event_utc="2028-01-02T00:00:00Z", producer_id="ops"
        ).advance_interval(
            r5102_key,
            start_utc="2028-01-02T00:00:00Z",
            end_utc="2028-01-02T00:00:00.000002Z",
            producer_id="prod",
            on_stream_hours=0.0,
            allow_offline=True,
        )
        def _subtol_cum(p: dict) -> None:
            for s in p["states"]:
                if s["equipment_id"] == "R-5102":
                    s["cumulative_operating_hours"] = 17499.99999
            for w in p["producer_writes"]:
                if w["equipment_id"] == "R-5102" and w["quantity"] == "cumulative_operating_hours":
                    w["payload_digest"] = _wdig("5A", "unit5a-v2-2027-2028", "R-5102", "cumulative_operating_hours", 17499.99999)
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(rep_r, _subtol_cum))

        # 3. 2-microsecond positive UTC interval kept at 0.0 rejected.
        e_zero = eh.EquipmentState(
            state_id="st-us-r8",
            equipment_id="E-801",
            unit_id="CDU-100",
            campaign_id="c-us",
            stream_id="S-US",
            campaign_index=1,
            campaign_hours=0.0,
            cumulative_operating_hours=0.0,
            as_of_utc="2028-01-01T00:00:00Z",
            producer_id="prod",
            rf_m2_k_w=0.001,
        )
        l_us = eh.EquipmentHistoryLedger().register_equipment(e_zero).advance_interval(
            e_zero.key,
            start_utc="2028-01-01T00:00:00Z",
            end_utc="2028-01-01T00:00:00.000002Z",
            producer_id="prod",
        )
        def _us_zero(p: dict) -> None:
            p["states"][0]["campaign_hours"] = 0.0
            p["states"][0]["cumulative_operating_hours"] = 0.0
            for w in p["producer_writes"]:
                if w["quantity"] in ("campaign_hours", "cumulative_operating_hours"):
                    w["payload_digest"] = _wdig("CDU-100", "c-us", "E-801", w["quantity"], 0.0)
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(l_us, _us_zero))

        # 4. Backward 17499.999995 on 17500.0 + 1e-5 rejected.
        rep_r_sm = base.replace_catalyst_or_regenerate(
            r5102_key, event_utc="2028-01-02T00:00:00Z", producer_id="ops"
        ).advance_interval(
            r5102_key,
            start_utc="2028-01-02T00:00:00Z",
            end_utc="2028-01-02T00:00:01Z",
            producer_id="prod",
            on_stream_hours=1e-5,
        )
        def _back_cum(p: dict) -> None:
            for s in p["states"]:
                if s["equipment_id"] == "R-5102":
                    s["cumulative_operating_hours"] = 17499.999995
            for w in p["producer_writes"]:
                if w["equipment_id"] == "R-5102" and w["quantity"] == "cumulative_operating_hours":
                    w["payload_digest"] = _wdig("5A", "unit5a-v2-2027-2028", "R-5102", "cumulative_operating_hours", 17499.999995)
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(rep_r_sm, _back_cum))

        # 5. Offline ADVANCE_INTERVAL (0.0 h) tampering operating-hour write digests AND state rejected.
        l_off = base.advance_interval(
            r5102_key,
            start_utc="2028-01-01T00:00:00Z",
            end_utc="2028-02-01T00:00:00Z",
            producer_id="wm3.HydroprocessingWABTAgingModel",
            quantity_updates={"wabt_c": 368.1},
        ).advance_interval(
            r5102_key,
            start_utc="2028-02-01T00:00:00Z",
            end_utc="2028-02-02T00:00:00Z",
            producer_id="wm3.HydroprocessingWABTAgingModel",
            on_stream_hours=0.0,
            allow_offline=True,
        )
        for label, bad_fields in (
            ("campaign_hours", {"campaign_hours": 744.0}),
            ("both_744", {"campaign_hours": 744.0, "cumulative_operating_hours": 744.0}),
            ("cum_inflated", {"cumulative_operating_hours": 19000.0}),
        ):
            def _tamper_off(p: dict, bf: dict[str, float] = bad_fields) -> None:
                for s in p["states"]:
                    if s["equipment_id"] == "R-5102":
                        for k, v in bf.items():
                            s[k] = v
                for w in p["producer_writes"]:
                    if (
                        w["equipment_id"] == "R-5102"
                        and w["start_utc"] == "2028-02-01T00:00:00Z"
                        and w["quantity"] in bf
                    ):
                        w["payload_digest"] = _wdig("5A", "unit5a-v2-2027-2028", "R-5102", w["quantity"], bf[w["quantity"]])
            with self.subTest(case=label), self.assertRaisesRegex(
                ValueError, r"Anchored ADVANCE_INTERVAL .* write digest for .* disagrees with expected"
            ):
                eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(l_off, _tamper_off))

        # 6. ARCHIVE -> ADVANCE(0.0h, forged write digest) -> ADVANCE(online) caught before overwriting writes.
        l_aoo = (
            base.replace_catalyst_or_regenerate(r5102_key, event_utc="2028-01-02T00:00:00Z", producer_id="ops")
            .advance_interval(
                r5102_key,
                start_utc="2028-01-02T00:00:00Z",
                end_utc="2028-01-03T00:00:00Z",
                producer_id="prod",
                on_stream_hours=0.0,
                allow_offline=True,
            )
            .advance_interval(
                r5102_key,
                start_utc="2028-01-03T00:00:00Z",
                end_utc="2028-01-04T00:00:00Z",
                producer_id="prod",
                on_stream_hours=24.0,
            )
        )
        def _tamper_mid_off(p: dict) -> None:
            for w in p["producer_writes"]:
                if (
                    w["equipment_id"] == "R-5102"
                    and w["start_utc"] == "2028-01-02T00:00:00Z"
                    and w["quantity"] == "campaign_hours"
                ):
                    w["payload_digest"] = _wdig("5A", "unit5a-v2-2027-2028", "R-5102", "campaign_hours", 99.0)
        with self.assertRaisesRegex(
            ValueError, r"Anchored ADVANCE_INTERVAL .* write digest for campaign_hours disagrees with expected"
        ):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(l_aoo, _tamper_mid_off))

        # 7. EquipmentState.from_dict rejects -0.0 in serialized dicts.
        neg_state_dict = {**base.get_state(r5102_key).to_dict(), "campaign_hours": -0.0}
        with self.assertRaises(ValueError):
            eh.EquipmentState.from_dict(neg_state_dict)

        # 8. Silent age reset without replacement (17500 -> +24 -> +24 forged to 48.0).
        l_two = base.advance_interval(
            r5102_key,
            start_utc="2028-01-01T00:00:00Z",
            end_utc="2028-01-02T00:00:00Z",
            producer_id="prod",
            on_stream_hours=24.0,
        ).advance_interval(
            r5102_key,
            start_utc="2028-01-02T00:00:00Z",
            end_utc="2028-01-03T00:00:00Z",
            producer_id="prod",
            on_stream_hours=24.0,
        )
        def _reset_no_rep(p: dict) -> None:
            for s in p["states"]:
                if s["equipment_id"] == "R-5102":
                    s["campaign_hours"] = 48.0
                    s["cumulative_operating_hours"] = 48.0
            for w in p["producer_writes"]:
                if (
                    w["equipment_id"] == "R-5102"
                    and w["start_utc"] == "2028-01-02T00:00:00Z"
                    and w["quantity"] in ("campaign_hours", "cumulative_operating_hours")
                ):
                    w["payload_digest"] = _wdig("5A", "unit5a-v2-2027-2028", "R-5102", w["quantity"], 48.0)
        with self.assertRaisesRegex(
            ValueError, r"Anchored ADVANCE_INTERVAL .* write digest for .* disagrees with expected"
        ):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(l_two, _reset_no_rep))

        # 9. Online interval stall (17524.0 -> 17524.0 on +24h interval).
        def _stall_online(p: dict) -> None:
            for s in p["states"]:
                if s["equipment_id"] == "R-5102":
                    s["campaign_hours"] = 17524.0
                    s["cumulative_operating_hours"] = 17524.0
            for w in p["producer_writes"]:
                if (
                    w["equipment_id"] == "R-5102"
                    and w["start_utc"] == "2028-01-02T00:00:00Z"
                    and w["quantity"] in ("campaign_hours", "cumulative_operating_hours")
                ):
                    w["payload_digest"] = _wdig("5A", "unit5a-v2-2027-2028", "R-5102", w["quantity"], 17524.0)
        with self.assertRaisesRegex(
            ValueError, r"Anchored ADVANCE_INTERVAL .* write digest for .* disagrees with expected 17548\.0"
        ):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(l_two, _stall_online))

        # 10. Offline tamper right after REGISTER (REGISTER -> ADVANCE(0.0h, forged 99.0) -> ADVANCE(24.0h)).
        l_reg_off = base.advance_interval(
            r5102_key,
            start_utc="2028-01-01T00:00:00Z",
            end_utc="2028-01-02T00:00:00Z",
            producer_id="prod",
            on_stream_hours=0.0,
            allow_offline=True,
        ).advance_interval(
            r5102_key,
            start_utc="2028-01-02T00:00:00Z",
            end_utc="2028-01-03T00:00:00Z",
            producer_id="prod",
            on_stream_hours=24.0,
        )
        def _tamper_reg_off(p: dict) -> None:
            for w in p["producer_writes"]:
                if (
                    w["equipment_id"] == "R-5102"
                    and w["start_utc"] == "2028-01-01T00:00:00Z"
                    and w["quantity"] == "campaign_hours"
                ):
                    w["payload_digest"] = _wdig("5A", "unit5a-v2-2027-2028", "R-5102", "campaign_hours", 99.0)
        with self.assertRaisesRegex(
            ValueError, r"Anchored ADVANCE_INTERVAL .* write digest for campaign_hours disagrees with expected 17500\.0"
        ):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(l_reg_off, _tamper_reg_off))

        # 11. ecat_age_hours offline tamper on FCC caught by genesis anchor.
        l_fcc_off = base.advance_interval(
            fcc_key,
            start_utc="2028-01-01T00:00:00Z",
            end_utc="2028-01-02T00:00:00Z",
            producer_id="wm3.FCCEcatDeactivationModel",
            on_stream_hours=0.0,
            allow_offline=True,
        )
        def _tamper_fcc_ecat(p: dict) -> None:
            for s in p["states"]:
                if s["equipment_id"] == "FCC-4A":
                    s["ecat_age_hours"] = 1300.0
            for w in p["producer_writes"]:
                if w["equipment_id"] == "FCC-4A" and w["quantity"] == "ecat_age_hours":
                    w["payload_digest"] = _wdig("4A", "wm3-180d", "FCC-4A", "ecat_age_hours", 1300.0)
        with self.assertRaisesRegex(
            ValueError, r"Anchored ADVANCE_INTERVAL .* write digest for ecat_age_hours disagrees with expected 1200\.0"
        ):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(l_fcc_off, _tamper_fcc_ecat))

    def test_round8_exact_fields_carry_forward_across_archives(self) -> None:
        def _resign(ledger: eh.EquipmentHistoryLedger, mutator) -> bytes:
            env = json.loads(ledger.to_checkpoint_bytes().decode("utf-8"))
            mutator(env["payload"])
            env["digest_sha256"] = hashlib.sha256(
                json.dumps(env["payload"], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            return json.dumps(env).encode("utf-8")

        def _wdig(unit_id: str, camp_id: str, eq_id: str, qty: str, val: float) -> str:
            return hashlib.sha256(
                json.dumps(
                    {"unit_id": unit_id, "campaign_id": camp_id, "equipment_id": eq_id, "quantity": qty, "value": val},
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                ).encode("utf-8")
            ).hexdigest()

        combo = eh.EquipmentState(
            state_id="st-combo-r8",
            equipment_id="R-5130",
            unit_id="5A",
            campaign_id="c-r8",
            stream_id="S-R8",
            campaign_index=1,
            campaign_hours=100.0,
            cumulative_operating_hours=100.0,
            as_of_utc="2028-01-01T00:00:00Z",
            producer_id="prod",
            rf_m2_k_w=0.0020,
            wabt_c=350.0,
            sor_wabt_c=335.0,
            eor_wabt_c=385.0,
            ni_ppmw=400.0,
            activity=0.75,
        )
        base_c = eh.EquipmentHistoryLedger().register_equipment(combo)

        # 1. REGISTER -> REPLACE -> CLEAN mutating c_rec.snapshot.rf_m2_k_w rejected.
        l_rc = base_c.replace_catalyst_or_regenerate(
            combo.key, event_utc="2028-01-02T00:00:00Z", producer_id="ops"
        ).clean_exchanger(combo.key, recovery_fraction=0.5, event_utc="2028-01-03T00:00:00Z", producer_id="ops")
        def _mut_rc_rf(p: dict) -> None:
            p["archived_snapshots"][0]["snapshot"]["rf_m2_k_w"] = 0.0080
            p["archived_snapshots"][0]["details"]["rf_before_m2_k_w"] = 0.0080
            p["archived_snapshots"][0]["details"]["rf_after_m2_k_w"] = 0.0040
            p["states"][0]["rf_m2_k_w"] = 0.0040
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(l_rc, _mut_rc_rf))

        # 2. REGISTER -> REPLACE -> ADVANCE (no rf write) mutating st.rf_m2_k_w rejected.
        l_ra = base_c.replace_catalyst_or_regenerate(
            combo.key, event_utc="2028-01-02T00:00:00Z", producer_id="ops"
        ).advance_interval(
            combo.key,
            start_utc="2028-01-02T00:00:00Z",
            end_utc="2028-01-03T00:00:00Z",
            producer_id="prod",
            quantity_updates={"wabt_c": 336.0},
        )
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(
                _resign(l_ra, lambda p: p["states"][0].__setitem__("rf_m2_k_w", 0.0050))
            )

        # 3. ADVANCE(rf=0.0030) -> REPLACE -> ADVANCE(rf=0.0010) rejected (rf fell below pre-replace floor).
        l_ara = (
            base_c.advance_interval(
                combo.key,
                start_utc="2028-01-01T00:00:00Z",
                end_utc="2028-01-02T00:00:00Z",
                producer_id="prod",
                quantity_updates={"rf_m2_k_w": 0.0030},
            )
            .replace_catalyst_or_regenerate(combo.key, event_utc="2028-01-02T00:00:00Z", producer_id="ops")
            .advance_interval(
                combo.key,
                start_utc="2028-01-02T00:00:00Z",
                end_utc="2028-01-03T00:00:00Z",
                producer_id="prod",
                quantity_updates={"rf_m2_k_w": 0.0035},
            )
        )
        def _drop_rf_post_rep(p: dict) -> None:
            p["states"][0]["rf_m2_k_w"] = 0.0010
            for w in p["producer_writes"]:
                if w["quantity"] == "rf_m2_k_w" and w["start_utc"] == "2028-01-02T00:00:00Z":
                    w["payload_digest"] = _wdig("5A", "c-r8", "R-5130", "rf_m2_k_w", 0.0010)
        with self.assertRaises(ValueError):
            eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(l_ara, _drop_rf_post_rep))

        # 4. REGISTER -> CLEAN -> CLEAN mutating wabt_c (upward to 360.0) / ni_ppmw / activity rejected.
        l_cc = base_c.clean_exchanger(
            combo.key, recovery_fraction=0.5, event_utc="2028-01-02T00:00:00Z", producer_id="ops"
        ).clean_exchanger(combo.key, recovery_fraction=0.5, event_utc="2028-01-03T00:00:00Z", producer_id="ops")
        for field, val in (("wabt_c", 360.0), ("ni_ppmw", 500.0), ("activity", 0.65)):
            def _mut_cc(p: dict, f: str = field, v: float = val) -> None:
                p["archived_snapshots"][1]["snapshot"][f] = v
                p["states"][0][f] = v
            with self.subTest(field=field), self.assertRaisesRegex(
                ValueError, rf"\.{field}={val!r} disagrees with carried-forward archive value"
            ):
                eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(l_cc, _mut_cc))

        # 5. REGISTER -> CLEAN -> REPLACE forging r1.snapshot upward (wabt_c 360.0) or mutating activity/ni_ppmw rejected.
        l_cr = base_c.clean_exchanger(
            combo.key, recovery_fraction=0.5, event_utc="2028-01-02T00:00:00Z", producer_id="ops"
        ).replace_catalyst_or_regenerate(combo.key, event_utc="2028-01-03T00:00:00Z", producer_id="ops")
        for field, val in (("wabt_c", 360.0), ("activity", 0.80), ("ni_ppmw", 450.0)):
            def _mut_cr(p: dict, f: str = field, v: float = val) -> None:
                p["archived_campaigns"][0]["snapshot"][f] = v
            with self.subTest(cr_field=field), self.assertRaisesRegex(
                ValueError, rf"\.{field}={val!r} disagrees with carried-forward archive value"
            ):
                eh.EquipmentHistoryLedger.from_checkpoint_bytes(_resign(l_cr, _mut_cr))

        # 6. REGISTER -> CLEAN -> ADVANCE (only rf write) mutating wabt_c (upward to 360.0) / activity rejected.
        l_ca = base_c.clean_exchanger(
            combo.key, recovery_fraction=0.5, event_utc="2028-01-01T00:00:00Z", producer_id="ops"
        ).advance_interval(
            combo.key,
            start_utc="2028-01-01T00:00:00Z",
            end_utc="2028-01-02T00:00:00Z",
            producer_id="prod",
            quantity_updates={"rf_m2_k_w": 0.0015},
        )
        for field, val in (("wabt_c", 360.0), ("activity", 0.65)):
            with self.subTest(ca_field=field), self.assertRaisesRegex(
                ValueError, rf"\.{field}={val!r} disagrees with carried-forward archive value"
            ):
                eh.EquipmentHistoryLedger.from_checkpoint_bytes(
                    _resign(l_ca, lambda p, f=field, v=val: p["states"][0].__setitem__(f, v))
                )


if __name__ == "__main__":
    unittest.main()
