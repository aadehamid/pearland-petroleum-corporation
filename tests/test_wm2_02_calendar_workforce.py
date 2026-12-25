"""World Model v2 calendar, ULSD spur, authority rules and workforce slice (issue 265).

Properties ``WM2-AUTH-01`` and ``WM2-CAL-02``. The references are the IANA time zone database,
a hand-built table of the six Chicago clock changes, a hand-built truth table of the authority
rules, the frozen v1 design basis and the names the frozen ``PPC-018`` and Unit 5A generators use.
"""
from __future__ import annotations

import ast
import copy
from datetime import date, datetime, timedelta, timezone
import hashlib
import itertools
import json
from pathlib import Path
import unittest
from zoneinfo import ZoneInfo

from hypothesis import given, settings, strategies as st
import yaml

from generators import equations as eq
from generators import workforce_v2 as generator
from integration.v2 import authority as au
from integration.v2 import clocks, design_basis, workforce as wf
from integration.v2 import workforce_projections as views
from integration.v2 import world_calendar as cal

ROOT = Path(__file__).resolve().parents[1]
SHIFTS = json.loads((ROOT / "fixtures/golden/wm2_chicago_shift_matrix.json").read_text(encoding="utf-8"))
TRUTH = json.loads((ROOT / "fixtures/golden/wm2_authorization_truth_table.json").read_text(encoding="utf-8"))
CHICAGO = ZoneInfo("America/Chicago")
FROZEN_SHA256 = {
    "fixtures/golden/refinery_a_design_basis.yaml": "9b368f9e160b23a67d315de12299f79f516a389d2933747f4456111ee2e27e54",
    "evaluations/j29_customer_delivery.py": "ab51135e0965ff199f95b4c99437ac60b224b9a7367f071008e6a21afa14c5c0",
}
SLICE = wf.load_slice()


def frozen_ppc018_personas() -> dict[str, dict[str, str]]:
    """Read the persona table from the source of the frozen ``PPC-018`` catalog.

    Importing that module loads the planning optimizer, which this suite does not need.
    """
    tree = ast.parse((ROOT / "generators/ppc018_corpus_catalog.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "ROLE_PERSONAS":
            return ast.literal_eval(node.value)
    raise AssertionError("ROLE_PERSONAS is not in the PPC-018 catalog")


ROLE_PERSONAS = frozen_ppc018_personas()
NOW = cal.NOW_CHECKPOINT_UTC
WORLD_OPEN = clocks.utc_z_to_micros(cal.WORLD_OPEN_UTC)
WORLD_END = clocks.utc_z_to_micros(cal.WORLD_END_UTC)
WORLD_INSTANTS = st.integers(min_value=WORLD_OPEN, max_value=WORLD_END - 1).map(clocks.micros_to_utc_z)


def iana_utc(day: date, hour: int) -> str:
    """The UTC instant of a Chicago wall time, read from the IANA time zone database."""
    local = datetime(day.year, day.month, day.day, hour, tzinfo=CHICAGO)
    return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def person(name: str, role: str | None = None, at_utc: str = NOW) -> str:
    found = [
        row["person_id"] for row in SLICE["persons"]
        if row["display_name"] == name and (role is None or role in wf.roles_at(SLICE, row["person_id"], at_utc))
    ]
    assert len(found) == 1, (name, role, found)
    return found[0]


def authority_in_force(record, at_utc):
    return au.record_in_force(record, clocks.utc_z_to_micros(at_utc))


def grant(**changes):
    record = {
        "record_kind": "ACCESS_GRANT", "grant_id": "AG-T1", "principal": {"kind": "PERSON", "id": "PER-101"},
        "action": "READ", "resource": "lims", "channel": "workspace", "effect": "ALLOW",
        "recorded_at_utc": "2026-01-01T00:00:00.000000Z", "valid_from_utc": "2026-01-02T00:00:00.000000Z",
        "valid_until_utc": "2026-02-01T00:00:00.000000Z", "revocation": None,
        "issuer_role": "IDENTITY_STEWARD", "provenance_class": "SYNTHETIC",
    }
    record.update(changes)
    return record


def decide(grants, at_utc="2026-01-15T00:00:00.000000Z", person_id="PER-101", roles=(), **changes):
    at = clocks.utc_z_to_micros(at_utc)
    request = {
        "person_id": person_id, "role_names": frozenset(roles), "action": "READ", "resource": "lims",
        "channel": "workspace", "requested_cutoff": at, "session_cutoff": at,
        "session_expires_at": at + 3_600_000_000, "server_now": at,
    }
    request.update(changes)
    return au.access_decision(grants, **request)


RELEASE = {
    "record_kind": "RELEASE_AUTHORIZATION", "release_authorization_id": "RA-LOT-44-1", "lot_id": "LOT-44",
    "disposition": "DISPATCH", "assay_result_id": "ASSAY-LOT-44-2", "requested_by_person_id": "PER-101",
    "issuer_person_id": "PER-102", "issuer_role": "Laboratory Supervisor",
    "recorded_at_utc": "2026-06-16T15:00:00.000000Z", "valid_from_utc": "2026-06-16T15:00:00.000000Z",
    "valid_until_utc": None, "revocation": None, "provenance_class": "SYNTHETIC",
}
PERMIT = {
    "record_kind": "OPERATIONAL_PERMIT", "operational_permit_id": "OP-LOTO-R5102", "permit_type": "LOTO",
    "equipment_tag": "R-5102", "area": "510-B", "work_order_id": "WO-5A-0117", "status": "ISSUED",
    "requested_by_person_id": "PER-101",
    "issuer_person_id": "PER-102", "issuer_role": "Area Operations Authority",
    "recorded_at_utc": "2028-05-05T12:00:00.000000Z", "valid_from_utc": "2028-05-06T11:00:00.000000Z",
    "valid_until_utc": "2028-05-14T11:00:00.000000Z", "revocation": None, "provenance_class": "SYNTHETIC",
}
LAB_ROLES = wf.issuer_roles(SLICE, "ISSUE_RELEASE_AUTHORIZATION")
PERMIT_ROLES = wf.issuer_roles(SLICE, "ISSUE_OPERATIONAL_PERMIT")


def r22(record_type, record_id, recorded, **fields):
    return {"record_type": record_type, "decision_id": "DEC-1", "record_id": record_id,
            "recorded_at_utc": recorded, "provenance_class": "SYNTHETIC", **fields}


def sound_history():
    return [
        r22("eligible_principals", "R22-1", "2026-06-15T13:00:00.000000Z", principal_person_ids=["PER-101", "PER-102"]),
        r22("read_receipt", "R22-2", "2026-06-15T13:10:00.000000Z", person_id="PER-102", evidence_revision_id="EV-7.r3"),
        r22("read_receipt", "R22-3", "2026-06-15T13:11:00.000000Z", person_id="PER-102", evidence_revision_id="EV-9.r1"),
        r22("relied_on_evidence", "R22-4", "2026-06-15T13:20:00.000000Z", person_id="PER-102", evidence_revision_id="EV-7.r3"),
        r22("authorization_decision", "R22-5", "2026-06-15T13:21:00.000000Z", person_id="PER-102",
            role_name="Shift Supervisor", outcome="APPROVED", acting_for_assignment_id=None),
        r22("executed_action", "R22-6", "2026-06-15T13:25:00.000000Z", person_id="PER-102", action_receipt_id="RCPT-1"),
    ]


class CalendarTests(unittest.TestCase):
    """WM2-CAL-02."""

    def test_the_world_has_1096_business_days_that_join_without_a_gap(self):
        days = list(cal.world_business_days())
        self.assertEqual(len(days), cal.WORLD_BUSINESS_DAY_COUNT)
        self.assertEqual((days[0], days[-1]), (date(2025, 7, 1), date(2028, 6, 30)))
        expected_start = cal.WORLD_OPEN_UTC
        hours: dict[int, int] = {}
        for day in days:
            start, end = cal.business_day_bounds(day)
            self.assertEqual(start, expected_start, day)
            self.assertLess(clocks.utc_z_to_micros(start), clocks.utc_z_to_micros(end))
            hours[cal.business_day_hours(day)] = hours.get(cal.business_day_hours(day), 0) + 1
            expected_start = end
        self.assertEqual(expected_start, cal.WORLD_END_UTC)
        self.assertEqual(hours, {24: 1090, 23: 3, 25: 3})

    def test_every_day_and_shift_boundary_matches_the_iana_database(self):
        for day in cal.world_business_days():
            following = day + timedelta(days=1)
            self.assertEqual(cal.business_day_bounds(day), (iana_utc(day, 0), iana_utc(following, 0)), day)
            self.assertEqual(cal.shift_bounds(day, "DAY"), (iana_utc(day, 6), iana_utc(day, 18)), day)
            self.assertEqual(cal.shift_bounds(day, "NIGHT"), (iana_utc(day, 18), iana_utc(following, 6)), day)

    def test_shifts_join_without_a_gap_and_only_the_night_shift_changes_length(self):
        previous_end = cal.shift_bounds(cal.WORLD_FIRST_BUSINESS_DAY - timedelta(days=1), "NIGHT")[1]
        night_hours: dict[int, int] = {}
        for day in cal.world_business_days():
            for kind in cal.SHIFT_KINDS:
                start, end = cal.shift_bounds(day, kind)
                self.assertEqual(start, previous_end, (day, kind))
                previous_end = end
            self.assertEqual(cal.shift_hours(day, "DAY"), 12, day)
            night_hours[cal.shift_hours(day, "NIGHT")] = night_hours.get(cal.shift_hours(day, "NIGHT"), 0) + 1
        self.assertEqual(night_hours, {12: 1090, 11: 3, 13: 3})

    def test_the_six_clock_changes_match_the_hand_built_table(self):
        rows = SHIFTS["transitions"]
        self.assertEqual([(date.fromisoformat(row["business_day"]), row["day_hours"]) for row in rows],
                         list(cal.DST_BUSINESS_DAYS))
        for row in rows:
            day = date.fromisoformat(row["business_day"])
            night_day = date.fromisoformat(row["night_shift_start_day"])
            self.assertEqual(night_day, day - timedelta(days=1))
            self.assertEqual(cal.business_day_bounds(day), (row["day_start_utc"], row["day_end_utc"]))
            self.assertEqual(cal.business_day_hours(day), row["day_hours"])
            self.assertEqual(cal.shift_bounds(night_day, "NIGHT"), (row["night_shift_start_utc"], row["night_shift_end_utc"]))
            self.assertEqual(cal.shift_hours(night_day, "NIGHT"), row["night_shift_hours"])
            self.assertEqual(cal.shift_bounds(day, "DAY"), (row["day_shift_start_utc"], row["day_shift_end_utc"]))
            self.assertEqual(cal.shift_hours(day, "DAY"), row["day_shift_hours"])
            self.assertEqual(row["day_hours"], 25 if row["change"] == "FALL_BACK" else 23)
            self.assertEqual(row["night_shift_hours"], 13 if row["change"] == "FALL_BACK" else 11)

    def test_the_shift_on_duty_changes_exactly_at_06_and_18_chicago_time(self):
        micro = 1
        for row in SHIFTS["transitions"]:
            day = date.fromisoformat(row["business_day"])
            before = day - timedelta(days=1)
            handoff = clocks.utc_z_to_micros(row["night_shift_end_utc"])
            self.assertEqual(cal.shift_of(clocks.micros_to_utc_z(handoff - micro)), cal.Shift(before, "NIGHT"))
            self.assertEqual(cal.shift_of(row["night_shift_end_utc"]), cal.Shift(day, "DAY"))
            evening = clocks.utc_z_to_micros(row["day_shift_end_utc"])
            self.assertEqual(cal.shift_of(clocks.micros_to_utc_z(evening - micro)), cal.Shift(day, "DAY"))
            self.assertEqual(cal.shift_of(row["day_shift_end_utc"]), cal.Shift(day, "NIGHT"))
            # Both passes through 01:30 on a fall-back day belong to the same night shift.
            if row["change"] == "FALL_BACK":
                first = f"{row['business_day']}T06:30:00.000000Z"
                second = f"{row['business_day']}T07:30:00.000000Z"
                self.assertEqual(clocks.project_chicago(first).local[11:16], "01:30")
                self.assertEqual(clocks.project_chicago(second).local[11:16], "01:30")
                self.assertEqual(clocks.project_chicago(second).fold, 1)
                self.assertEqual(cal.shift_of(first), cal.shift_of(second))

    @given(WORLD_INSTANTS)
    @settings(max_examples=300, deadline=None)
    def test_every_instant_lies_in_its_own_business_day_and_shift(self, ts_utc):
        at = clocks.utc_z_to_micros(ts_utc)
        start, end = cal.business_day_bounds_micros(cal.business_day_of(ts_utc))
        self.assertTrue(start <= at < end)
        shift = cal.shift_of(ts_utc)
        start, end = cal.shift_bounds_micros(shift.start_day, shift.kind)
        self.assertTrue(start <= at < end)
        self.assertTrue(cal.in_world(ts_utc))

    @given(WORLD_INSTANTS, WORLD_INSTANTS)
    @settings(max_examples=300, deadline=None)
    def test_a_later_instant_never_falls_on_an_earlier_business_day(self, first, second):
        first, second = sorted((first, second))
        self.assertLessEqual(cal.business_day_of(first), cal.business_day_of(second))
        self.assertLessEqual(cal.period_of(first), cal.period_of(second))

    def test_the_world_window_the_now_checkpoint_and_the_splits(self):
        self.assertEqual(cal.business_day_bounds(cal.WORLD_FIRST_BUSINESS_DAY)[0], "2025-07-01T05:00:00.000000Z")
        self.assertEqual(cal.NOW_CHECKPOINT_UTC, cal.business_day_bounds(date(2028, 4, 1))[0])
        self.assertTrue(cal.in_world(cal.WORLD_OPEN_UTC))
        self.assertFalse(cal.in_world("2025-07-01T04:59:59.999999Z"))
        self.assertTrue(cal.in_world("2028-07-01T04:59:59.999999Z"))
        self.assertFalse(cal.in_world(cal.WORLD_END_UTC))
        periods = cal.world_periods()
        self.assertEqual((len(periods), periods[0], periods[-1]), (cal.WORLD_MONTH_COUNT, "2025-07", "2028-06"))
        splits = [cal.data_split_of(period) for period in periods]
        self.assertEqual({name: splits.count(name) for name in set(splits)},
                         {"development": 14, "validation": 19, "r25_holdout": 3})
        self.assertEqual(cal.data_split_of("2026-08"), "development")
        self.assertEqual(cal.data_split_of("2026-09"), "validation")
        self.assertEqual(cal.data_split_of("2028-04"), "r25_holdout")
        for outside in ("2025-06", "2028-07", "2017-08"):
            with self.assertRaises(ValueError):
                cal.data_split_of(outside)

    def test_each_month_closes_when_its_last_business_day_ends(self):
        periods = cal.world_periods()
        self.assertEqual(cal.month_close_at_utc("2025-10"), "2025-11-01T05:00:00.000000Z")
        self.assertEqual(cal.month_close_at_utc("2025-11"), "2025-12-01T06:00:00.000000Z")
        self.assertEqual(cal.month_close_at_utc("2025-12"), "2026-01-01T06:00:00.000000Z")
        self.assertEqual(cal.month_close_at_utc("2028-06"), cal.WORLD_END_UTC)
        for period, following in zip(periods, periods[1:]):
            close = cal.month_close_at_utc(period)
            self.assertEqual(cal.period_of(close), following)
            self.assertEqual(cal.period_of(clocks.micros_to_utc_z(clocks.utc_z_to_micros(close) - 1)), period)
        for bad in ("2026-13", "2026-00", "202606", "2026-6", "2026/06", 202606, "２０２６-06"):
            with self.assertRaises(ValueError):
                cal.month_close_at_utc(bad)

    def test_scenario_c_keeps_its_2017_dates_outside_the_close_chain(self):
        self.assertEqual((cal.HARVEY_FIRST_DAY, cal.HARVEY_LAST_DAY), (date(2017, 8, 24), date(2017, 8, 31)))
        self.assertFalse(cal.in_close_chain(cal.HARVEY_BRANCH_ID))
        self.assertTrue(cal.in_close_chain(cal.CANONICAL_BRANCH_ID))
        self.assertFalse(cal.in_world(cal.business_day_bounds(cal.HARVEY_FIRST_DAY)[0]))
        self.assertEqual(cal.business_day_hours(cal.HARVEY_FIRST_DAY), 24)

    def test_an_hourly_rollup_keeps_the_repeated_hour_as_two_buckets(self):
        day = date(2025, 11, 2)
        records = [
            ("2025-11-02T05:10:00.000000Z", 1),   # 00:10 daylight time
            ("2025-11-02T06:30:00.000000Z", 10),  # 01:30 daylight time
            ("2025-11-02T07:30:00.000000Z", 100),  # 01:30 standard time, one hour later
            ("2025-11-02T07:45:00.000000Z", 1000),
            ("2025-11-03T05:59:59.999999Z", 7),   # last microsecond of the business day
            ("2025-11-03T06:00:00.000000Z", 9999),  # next business day
            ("2025-11-02T04:59:59.999999Z", 8888),  # previous business day
        ]
        rollup = cal.hourly_rollup(records, day)
        self.assertEqual(len(rollup), 25)
        self.assertEqual([start for start, _total in rollup], list(cal.hourly_bucket_starts(day)))
        totals = dict(rollup)
        self.assertEqual(totals["2025-11-02T06:00:00.000000Z"], 10)
        self.assertEqual(totals["2025-11-02T07:00:00.000000Z"], 1100)
        self.assertEqual(sum(totals.values()), 1118)
        self.assertEqual(len(cal.hourly_rollup([], date(2026, 3, 8))), 23)
        self.assertEqual(len(cal.hourly_rollup([], date(2026, 6, 15))), 24)
        by_day = cal.business_day_rollup(records)
        self.assertEqual(by_day, {"2025-11-01": 8888, "2025-11-02": 1118, "2025-11-03": 9999})

    def test_a_bucket_and_a_rollup_take_whole_numbers_only(self):
        day = date(2026, 6, 15)
        start, _ = cal.business_day_bounds_micros(day)
        inside = clocks.micros_to_utc_z(start + cal.HOUR_MICROS)
        outside = clocks.micros_to_utc_z(start - 1)
        self.assertEqual(cal.hour_bucket_micros(start, start + cal.HOUR_MICROS + 5), start + cal.HOUR_MICROS)
        for day_start, at in ((False, True), (True, False), (start, True), (False, start), (start, float(start)), (float(start), start),
                              (start, float("nan")), (start, str(start)), (None, start)):
            with self.assertRaises(ValueError, msg=f"({day_start!r}, {at!r}) is taken for two instants"):
                cal.hour_bucket_micros(day_start, at)
        self.assertEqual(dict(cal.hourly_rollup([(inside, 2), (inside, 3)], day))[inside], 5)
        self.assertEqual(cal.business_day_rollup([(inside, 2), (inside, 3)]), {day.isoformat(): 5})
        for amount in (True, False, 1.5, 2.0, float("nan"), "2", None):
            for ts_utc in (inside, outside):
                with self.assertRaises(ValueError, msg=f"an hourly rollup adds up {amount!r}"):
                    cal.hourly_rollup([(ts_utc, amount)], day)
            with self.assertRaises(ValueError, msg=f"a business-day rollup adds up {amount!r}"):
                cal.business_day_rollup([(inside, amount)])

    def test_wall_times_that_start_no_day_or_shift_are_refused(self):
        for hour in (1, 2, 3, 5, 12, 23, -1, 24):
            with self.assertRaises(ValueError):
                cal.chicago_wall_hour_to_micros(date(2026, 3, 8), hour)
        # False equals 0 and True equals 1 in Python. Neither is an hour.
        for not_an_hour in (False, True, 6.0, "6", None):
            try:
                cal.chicago_wall_hour_to_micros(date(2026, 3, 8), not_an_hour)
            except (ValueError, TypeError):
                continue
            self.fail(f"{not_an_hour!r} is taken for an hour")
        with self.assertRaises(ValueError):
            cal.shift_bounds(date(2026, 3, 8), "SWING")
        with self.assertRaises(ValueError):
            cal.business_day_bounds(datetime(2026, 3, 8))
        for hour in (-1, 24, 6.0, True):
            with self.assertRaises(ValueError):
                cal.shift_kind_of_local_hour(hour)
        self.assertEqual([cal.shift_kind_of_local_hour(hour) for hour in (0, 5, 6, 17, 18, 23)],
                         ["NIGHT", "NIGHT", "DAY", "DAY", "NIGHT", "NIGHT"])


    def test_every_day_and_shift_the_calendar_names_has_bounds_at_the_edges_of_the_chicago_rule(self):
        first, last = cal.FIRST_BUSINESS_DAY_SUPPORTED, cal.LAST_BUSINESS_DAY_SUPPORTED
        self.assertEqual((first, last), (date(2007, 1, 1), date(9998, 12, 30)))
        # Inside the range each instant has a day and a shift, and both have bounds that contain it.
        self.assertEqual(cal.business_day_of("2007-01-01T06:00:00.000000Z"), first)
        for ts_utc in ("2007-01-01T12:00:00.000000Z", "2007-01-02T05:59:59.999999Z", "2007-01-02T11:59:59.999999Z",
                       "9998-12-30T06:00:00.000000Z", "9998-12-31T05:59:59.999999Z", "9998-12-31T00:00:00.000000Z"):
            at = clocks.utc_z_to_micros(ts_utc)
            day_start, day_end = cal.business_day_bounds_micros(cal.business_day_of(ts_utc))
            self.assertTrue(day_start <= at < day_end, ts_utc)
            shift = cal.shift_of(ts_utc)
            shift_start, shift_end = cal.shift_bounds_micros(shift.start_day, shift.kind)
            self.assertTrue(shift_start <= at < shift_end, ts_utc)
        # Outside it the calendar refuses the instant. It never returns a day or shift without bounds.
        for ts_utc in ("2007-01-01T00:00:00.000000Z", "2007-01-01T05:59:59.999999Z",
                       "9998-12-31T06:00:00.000000Z", "9998-12-31T18:00:00.000000Z"):
            with self.assertRaises(ValueError, msg=f"{ts_utc} gets a business day without bounds"):
                cal.business_day_of(ts_utc)
        for ts_utc in ("2007-01-01T00:00:00.000000Z", "2007-01-01T06:00:00.000000Z", "9998-12-31T12:00:00.000000Z",
                       "9998-12-31T18:00:00.000000Z"):
            with self.assertRaises(ValueError, msg=f"{ts_utc} gets a shift without bounds"):
                cal.shift_of(ts_utc)
        # The first hours of 2007-01-01 Chicago time belong to the night shift that started the day before.
        with self.assertRaises(ValueError):
            cal.shift_of("2007-01-01T11:59:59.999999Z")
        self.assertEqual(cal.shift_of("2007-01-01T12:00:00.000000Z"), cal.Shift(first, cal.DAY_SHIFT))
        for day in (date(2006, 12, 31), date(9998, 12, 31)):
            for call in (cal.business_day_bounds_micros, cal.business_day_hours):
                with self.assertRaises(ValueError):
                    call(day)
            with self.assertRaises(ValueError):
                cal.shift_bounds_micros(day, cal.NIGHT_SHIFT)
        self.assertEqual(cal.business_day_hours(last), 24)
        self.assertEqual(cal.shift_hours(last, cal.NIGHT_SHIFT), 12)

class DesignBasisTests(unittest.TestCase):
    def setUp(self):
        self.v1 = yaml.safe_load((ROOT / "fixtures/golden/refinery_a_design_basis.yaml").read_text(encoding="utf-8"))
        self.additions = yaml.safe_load(design_basis.V2_ADDITIONS_PATH.read_text(encoding="utf-8"))
        self.v2 = design_basis.load_v2_design_basis()

    def test_the_frozen_v1_files_are_unchanged(self):
        for path, expected in FROZEN_SHA256.items():
            self.assertEqual(hashlib.sha256((ROOT / path).read_bytes()).hexdigest(), expected, path)
        self.assertEqual(self.additions["extends"]["sha256"], FROZEN_SHA256["fixtures/golden/refinery_a_design_basis.yaml"])

    def test_version_2_adds_the_spur_and_changes_no_v1_entry(self):
        for section, value in self.v1.items():
            if section in ("schema_version", "design_basis_version"):
                continue
            if section in ("pumps", "transfer_lines"):
                self.assertEqual(self.v2[section][:len(value)], value, section)
            else:
                self.assertEqual(self.v2[section], value, section)
        self.assertEqual([line["id"] for line in self.v2["transfer_lines"]][len(self.v1["transfer_lines"]):],
                         [design_basis.SPUR_LINE_ID])
        self.assertEqual([pump["id"] for pump in self.v2["pumps"]][len(self.v1["pumps"]):], ["P-303A", "P-303B"])
        self.assertEqual(self.v2["design_basis_version"], "2.0.0")
        self.assertEqual(design_basis.reference_problems(self.v2), [])

    def test_the_spur_shares_the_tk_301_control_volume_and_reaches_term_03(self):
        lines = {line["id"]: line for line in self.v2["transfer_lines"]}
        spur, trunk = lines["LINE-ULSD-DISP-T3"], lines["LINE-ULSD-DISP"]
        self.assertEqual((spur["source"], spur["destination"]), ("TK-301", "TERM-03"))
        self.assertEqual((trunk["source"], trunk["destination"]), ("TK-301", "TERM-01"))
        self.assertEqual(self.v2["control_volumes"], [{
            "id": "CV-TK-301", "tank_id": "TK-301",
            "outflow_line_ids": ["LINE-ULSD-DISP", "LINE-ULSD-DISP-T3"], "provenance_class": "SYNTHETIC",
        }])
        customers = {row["id"]: row for row in self.v2["customers"]}
        self.assertEqual(self.v2["spur_customers"], [{
            "customer_id": "CUST-07", "terminal_id": "TERM-03", "line_id": "LINE-ULSD-DISP-T3",
            "provenance_class": "SYNTHETIC",
        }])
        self.assertEqual((customers["CUST-07"]["primary_terminal"], customers["CUST-07"]["penalty_usd_per_bbl"]),
                         ("TERM-03", 6.5))
        # The spur has its own pumps, so the TERM-01 line's pumps do not drive it.
        spur_pumps = {pump["id"] for pump in self.v2["pumps"] if pump["line_id"] == "LINE-ULSD-DISP-T3"}
        trunk_pumps = {pump["id"] for pump in self.v2["pumps"] if pump["line_id"] == "LINE-ULSD-DISP"}
        self.assertEqual((spur_pumps, trunk_pumps), ({"P-303A", "P-303B"}, {"P-301A", "P-301B"}))
        ulsd_at_term_03 = sum(row["contract_bbl_per_day"] for row in self.v2["customers"]
                              if row["primary_terminal"] == "TERM-03" and row["product"] == "ULSD")
        self.assertEqual(ulsd_at_term_03, 12000.0)
        self.assertGreaterEqual(spur["nominal_flow_bbl_per_day"], ulsd_at_term_03)

    def test_both_lines_draw_on_one_tank_ledger(self):
        outflow = design_basis.control_volume_outflow_bbl
        self.assertEqual(outflow(self.v2, "TK-301", {"LINE-ULSD-DISP": 40000.0, "LINE-ULSD-DISP-T3": 12000.0}), 52000.0)
        self.assertEqual(outflow(self.v2, "TK-301", {"LINE-ULSD-DISP-T3": 6500.0}), 6500.0)
        self.assertEqual(outflow(self.v2, "TK-301", {}), 0.0)
        with self.assertRaisesRegex(ValueError, "do not leave the tank"):
            outflow(self.v2, "TK-301", {"LINE-BOB-DISP": 1.0})
        with self.assertRaisesRegex(ValueError, "negative"):
            outflow(self.v2, "TK-301", {"LINE-ULSD-DISP-T3": -1.0})
        with self.assertRaisesRegex(ValueError, "exactly one Control Volume"):
            outflow(self.v2, "TK-303", {})

    def test_a_volume_is_a_finite_number(self):
        outflow = design_basis.control_volume_outflow_bbl
        self.assertEqual(outflow(self.v2, "TK-301", {"LINE-ULSD-DISP-T3": 6500}), 6500.0)
        for volume in (True, False, float("nan"), float("inf"), float("-inf"), "6500", None, [6500.0]):
            with self.assertRaisesRegex(ValueError, "A volume is a finite number", msg=f"{volume!r} is taken for a volume"):
                outflow(self.v2, "TK-301", {"LINE-ULSD-DISP": 40000.0, "LINE-ULSD-DISP-T3": volume})

    def test_the_spur_passes_the_existing_hydraulics_equation_with_either_pump(self):
        tanks = {tank["id"]: tank for tank in self.v2["tanks"]}
        for line in self.v2["transfer_lines"]:
            self.assertEqual(line["fluid_sg"], tanks[line["source"]]["ref_sg_60_60"], line["id"])
            pumps = [pump for pump in self.v2["pumps"] if pump["line_id"] == line["id"]]
            self.assertEqual([pump["role"] for pump in pumps].count("primary"), 1, line["id"])
            for pump in pumps:
                result = eq.check_transfer_hydraulics(
                    flow_bbl_per_day=line["nominal_flow_bbl_per_day"], diameter_m=line["diameter_m"],
                    length_m=line["length_m"], roughness_m=line["roughness_m"], k_fittings=line["k_fittings"],
                    delta_z_m=line["delta_z_m"], delta_p_pa=line["delta_p_pa"], sg_60_60=line["fluid_sg"],
                    viscosity_pa_s=line["fluid_viscosity_pa_s"], pump_h0_m=pump["h0_m"],
                    pump_cp_s2_m5=pump["cp_s2_per_m5"],
                    viscous_derate_c_h=0.88 if pump["viscous_service"] else 1.0,
                )
                self.assertTrue(result["feasible"], (line["id"], pump["id"]))
                self.assertGreater(result["head_margin_m"], 10.0, (line["id"], pump["id"]))

    def test_an_addition_that_touches_v1_is_refused(self):
        merge = design_basis.merge_design_basis
        clash = copy.deepcopy(self.additions)
        clash["transfer_lines"][0]["id"] = "LINE-ULSD-DISP"
        with self.assertRaisesRegex(ValueError, "already exists in the v1 design basis"):
            merge(self.v1, clash)
        clash = copy.deepcopy(self.additions)
        clash["pumps"][0]["id"] = "P-301A"
        with self.assertRaisesRegex(ValueError, "already exists in the v1 design basis"):
            merge(self.v1, clash)
        for section in ("tanks", "customers", "terminals", "units", "streams"):
            extra = copy.deepcopy(self.additions)
            extra[section] = []
            with self.assertRaisesRegex(ValueError, "may not add"):
                merge(self.v1, extra)
        other = copy.deepcopy(self.additions)
        other["facility_id"] = "SITE-REF-B"
        with self.assertRaisesRegex(ValueError, "another facility"):
            merge(self.v1, other)
        twice = copy.deepcopy(self.additions)
        twice["control_volumes"].append(copy.deepcopy(twice["control_volumes"][0]))
        with self.assertRaisesRegex(ValueError, "listed twice"):
            merge(self.v1, twice)
        merged = merge(self.v1, self.additions)
        merged["transfer_lines"][0]["length_m"] = 1.0
        self.assertEqual(self.v1["transfer_lines"][0]["length_m"], 650.0)

    def test_broken_references_are_reported(self):
        def broken(change):
            basis = copy.deepcopy(self.v2)
            change(basis)
            return design_basis.reference_problems(basis)

        self.assertTrue(any("is not a tank" in p for p in broken(lambda b: b["transfer_lines"][-1].update(source="TK-999"))))
        self.assertTrue(any("is not known" in p for p in broken(lambda b: b["transfer_lines"][-1].update(destination="TERM-09"))))
        self.assertFalse(any("exactly one primary pump" in p for p in broken(lambda b: b["pumps"].pop())))
        self.assertTrue(any("exactly one primary pump" in p for p in broken(lambda b: b["pumps"][-2].update(role="standby"))))
        self.assertTrue(any("does not leave TK-301" in p for p in broken(lambda b: b["control_volumes"][0]["outflow_line_ids"].append("LINE-BOB-DISP"))))
        self.assertTrue(any("not exactly the lines" in p for p in broken(lambda b: b["control_volumes"][0]["outflow_line_ids"].pop())))
        self.assertTrue(any("does not reach the customer's terminal" in p for p in broken(lambda b: b["spur_customers"][0].update(terminal_id="TERM-01"))))
        self.assertTrue(any("does not exist" in p for p in broken(lambda b: b["pumps"][-1].update(line_id="LINE-NONE"))))


class AccessGrantTests(unittest.TestCase):
    """WM2-AUTH-01: default deny, DENY over ALLOW, half-open validity, recording, revocation and sessions."""

    def test_truth_tables(self):
        for row in TRUTH["combine_effects"]:
            self.assertEqual(au.combine_effects(row["any_allow"], row["any_deny"]), row["expected"], row["rule"])
        for row in TRUTH["grant_in_force"]:
            got = au.grant_in_force(row["recorded_at"], row["valid_from"], row["valid_until"], row["revoked_from"], row["cutoff"])
            self.assertEqual(got, row["expected"], row["rule"])
        for row in TRUTH["revocation_start"]:
            self.assertEqual(au.revocation_start(row["recorded_at"], row["effective_at"]), row["expected"], row["rule"])

    def test_default_deny(self):
        self.assertEqual(decide([]), "DENY")
        self.assertEqual(decide([grant()], person_id="PER-102"), "DENY")
        self.assertEqual(decide([grant()], action="REQUEST_ACTION"), "DENY")
        self.assertEqual(decide([grant()], resource="finance"), "DENY")
        self.assertEqual(decide([grant()], channel="api"), "DENY")
        self.assertEqual(decide([grant()]), "ALLOW")

    def test_deny_wins_over_allow_in_any_order(self):
        allow = grant()
        deny = grant(grant_id="AG-T2", effect="DENY", principal={"kind": "ROLE", "id": "Contractor Reviewer"}, action="*")
        for grants in ([allow, deny], [deny, allow]):
            self.assertEqual(decide(grants, roles=("Contractor Reviewer",)), "DENY")
        self.assertEqual(decide([allow, deny], roles=("Lead Operator",)), "ALLOW")
        self.assertEqual(decide([allow, grant(effect="PERMIT")]), "DENY")
        self.assertEqual(decide([grant(effect="allow")]), "DENY")

    def test_a_deny_that_is_not_in_force_does_not_deny(self):
        allow = grant()
        ended = grant(grant_id="AG-T2", effect="DENY", valid_until_utc="2026-01-10T00:00:00.000000Z")
        self.assertEqual(decide([allow, ended], at_utc="2026-01-09T23:59:59.999999Z"), "DENY")
        self.assertEqual(decide([allow, ended], at_utc="2026-01-10T00:00:00.000000Z"), "ALLOW")

    def test_the_validity_interval_is_half_open(self):
        only = [grant()]
        self.assertEqual(decide(only, at_utc="2026-01-01T23:59:59.999999Z"), "DENY")
        self.assertEqual(decide(only, at_utc="2026-01-02T00:00:00.000000Z"), "ALLOW")
        self.assertEqual(decide(only, at_utc="2026-01-31T23:59:59.999999Z"), "ALLOW")
        self.assertEqual(decide(only, at_utc="2026-02-01T00:00:00.000000Z"), "DENY")
        self.assertEqual(decide([grant(valid_until_utc=None)], at_utc="2028-06-30T00:00:00.000000Z"), "ALLOW")

    def test_a_backdated_grant_gives_nothing_before_it_was_recorded(self):
        backdated = [grant(recorded_at_utc="2026-01-10T00:00:00.000000Z")]
        self.assertEqual(decide(backdated, at_utc="2026-01-05T00:00:00.000000Z"), "DENY")
        self.assertEqual(decide(backdated, at_utc="2026-01-09T23:59:59.999999Z"), "DENY")
        self.assertEqual(decide(backdated, at_utc="2026-01-10T00:00:00.000000Z"), "ALLOW")

    def test_a_revocation_is_not_retroactive(self):
        revoked = [grant(revocation={"recorded_at_utc": "2026-01-20T00:00:00.000000Z",
                                     "effective_at_utc": "2026-01-05T00:00:00.000000Z"})]
        self.assertEqual(decide(revoked, at_utc="2026-01-06T00:00:00.000000Z"), "ALLOW")
        self.assertEqual(decide(revoked, at_utc="2026-01-19T23:59:59.999999Z"), "ALLOW")
        self.assertEqual(decide(revoked, at_utc="2026-01-20T00:00:00.000000Z"), "DENY")
        later = [grant(revocation={"recorded_at_utc": "2026-01-20T00:00:00.000000Z",
                                   "effective_at_utc": "2026-01-25T00:00:00.000000Z"})]
        self.assertEqual(decide(later, at_utc="2026-01-24T23:59:59.999999Z"), "ALLOW")
        self.assertEqual(decide(later, at_utc="2026-01-25T00:00:00.000000Z"), "DENY")

    def test_the_session_binds_the_cutoff(self):
        only = [grant()]
        at = clocks.utc_z_to_micros("2026-01-15T00:00:00.000000Z")
        early = clocks.utc_z_to_micros("2026-01-01T12:00:00.000000Z")
        self.assertEqual(decide(only, session_expires_at=at), "DENY")
        self.assertEqual(decide(only, session_expires_at=at + 1), "ALLOW")
        # A session whose cutoff is before the grant starts cannot see the grant, whatever the request asks.
        self.assertEqual(decide(only, session_cutoff=early), "DENY")
        self.assertEqual(decide(only, session_cutoff=early, requested_cutoff=at + 10**12), "DENY")
        # A session cannot be bound to a cutoff the server has not reached.
        self.assertEqual(decide(only, session_cutoff=at + 1), "DENY")
        self.assertEqual(au.bound_cutoff(50, 40), 40)
        self.assertEqual(au.bound_cutoff(30, 40), 30)
        # A request may look further back than its session.
        self.assertEqual(decide(only, requested_cutoff=early), "DENY")

    def test_an_unresolved_requester_and_other_record_kinds_get_nothing(self):
        everyone = grant(principal={"kind": "PERSON", "id": "UNRESOLVED"})
        self.assertEqual(decide([everyone], person_id="UNRESOLVED"), "DENY")
        self.assertEqual(decide([grant(principal={"kind": "PERSON", "id": ""})], person_id=""), "DENY")
        for kind in ("RELEASE_AUTHORIZATION", "OPERATIONAL_PERMIT", "access_grant", None):
            self.assertEqual(decide([grant(record_kind=kind)]), "DENY", kind)
        self.assertEqual(decide([grant(principal={"kind": "GROUP", "id": "PER-101"})]), "DENY")

    def test_a_person_is_one_person_in_any_spelling_and_a_text_is_not_a_list_of_roles(self):
        by_role = grant(principal={"kind": "ROLE", "id": "Lab Coordinator"})
        denied = grant(grant_id="AG-T2", effect="DENY")
        # The DENY names PER-101. Another spelling of that identifier does not get around it.
        for spelling in ("PER-101", "per-101", " PER-101 ", "Per-101\t"):
            self.assertEqual(decide([by_role, denied], person_id=spelling, roles=("Lab Coordinator",)), "DENY",
                             f"a DENY for PER-101 does not bind {spelling!r}")
            self.assertEqual(decide([grant()], person_id=spelling), "ALLOW", spelling)
        for nobody in ("", " ", "\t", "unresolved", " Unresolved ", None, 101, ["PER-101"]):
            self.assertEqual(decide([by_role], person_id=nobody, roles=("Lab Coordinator",)), "DENY",
                             f"a role grant opens access to the unresolved requester {nobody!r}")
        self.assertEqual(au.person_key(" PER-101 "), au.person_key("per-101"))
        self.assertIsNone(au.person_key("UNRESOLVED"))
        # "Supervisor" is inside the text "Shift Supervisor". That is no role membership.
        supervisor = grant(principal={"kind": "ROLE", "id": "Supervisor"})
        self.assertEqual(decide([supervisor], roles=("Supervisor",)), "ALLOW")
        request = {"person_id": "PER-102", "action": "READ", "resource": "lims", "channel": "workspace",
                   "requested_cutoff": 0, "session_cutoff": 0, "session_expires_at": 1, "server_now": 0}
        at = clocks.utc_z_to_micros("2026-01-15T00:00:00.000000Z")
        request.update(requested_cutoff=at, session_cutoff=at, session_expires_at=at + 1, server_now=at)
        self.assertEqual(au.access_decision([supervisor], role_names="Shift Supervisor", **request), "DENY",
                         "one text passes as a collection of role names")
        self.assertFalse(au.grant_matches(supervisor, "PER-102", "Shift Supervisor", "READ", "lims", "workspace"))

    def test_a_role_deny_binds_every_spelling_of_the_person(self):
        # The contractor holds a role that is denied finance and also has a personal ALLOW for it.
        at_utc = "2026-05-06T16:00:00.000000Z"
        contractor = next(row["principal"]["id"] for row in SLICE["access_grants"]
                          if row["principal"]["kind"] == "PERSON" and row["resource"] == "finance" and row["effect"] == "ALLOW")
        held = wf.roles_at(SLICE, contractor, at_utc)
        self.assertEqual(held, {"Contractor Reviewer"})
        ask = lambda who, roles=None: au.access_decision(  # noqa: E731
            SLICE["access_grants"], person_id=who, role_names=wf.roles_at(SLICE, who, at_utc) if roles is None else roles,
            action="READ", resource="finance", channel="workspace", requested_cutoff=clocks.utc_z_to_micros(at_utc),
            session_cutoff=clocks.utc_z_to_micros(at_utc), session_expires_at=clocks.utc_z_to_micros(at_utc) + 1,
            server_now=clocks.utc_z_to_micros(at_utc))
        # Without the role the personal grant would allow, so the role DENY is what decides.
        self.assertEqual(ask(contractor, roles=frozenset()), "ALLOW")
        for spelling in (contractor, contractor.lower(), f" {contractor} ", f"\t{contractor.lower()}\n"):
            self.assertEqual(ask(spelling), "DENY", f"a role DENY does not bind {spelling!r}")
            self.assertEqual(wf.roles_at(SLICE, spelling, at_utc), held, f"the roles of {contractor} are not the roles of {spelling!r}")
            self.assertEqual(wf.access_for_person(SLICE, person_id=spelling, action="READ", resource="finance",
                                                  channel="workspace", at_utc=at_utc), "DENY", spelling)
        for nobody in ("", "  ", "UNRESOLVED", "unresolved", None, 127):
            self.assertEqual(wf.roles_at(SLICE, nobody, at_utc), frozenset(), nobody)

    def test_a_request_that_names_no_action_resource_or_channel_matches_no_grant(self):
        open_grant = grant(action="*", resource="*", channel="*")
        self.assertEqual(decide([open_grant]), "ALLOW")
        for field in ("action", "resource", "channel"):
            for blank in ("", "   ", None, 7, ["READ"]):
                self.assertEqual(decide([open_grant], **{field: blank}), "DENY",
                                 f"a wildcard grant allows a request whose {field} is {blank!r}")
        # A role grant needs a real collection of role names. A mapping or a generator is none.
        role_grant = grant(principal={"kind": "ROLE", "id": "Lab Coordinator"})
        self.assertEqual(decide([role_grant], roles=("Lab Coordinator",)), "ALLOW")
        for not_a_list in ({"Lab Coordinator": True}, (name for name in ("Lab Coordinator",)), None, 7):
            self.assertEqual(decide([role_grant], role_names=not_a_list), "DENY", repr(not_a_list))

    def test_a_request_with_outer_spaces_does_not_slip_past_a_deny_to_a_wildcard_allow(self):
        everything = grant(grant_id="AG-T8", action="*", resource="*", channel="*")
        no_finance = grant(grant_id="AG-T9", effect="DENY", resource="finance", action="*", channel="*")
        self.assertEqual(decide([everything, no_finance], resource="lims"), "ALLOW")
        self.assertEqual(decide([everything, no_finance], resource="finance"), "DENY")
        for field, padded in (("resource", " finance "), ("resource", "finance\n"), ("action", " READ"), ("channel", "workspace ")):
            self.assertEqual(decide([everything, no_finance], **{field: padded}), "DENY",
                             f"the padded {field} {padded!r} matches the wildcard ALLOW")

    def test_another_letter_case_or_a_request_for_everything_does_not_slip_past_a_deny(self):
        everything = grant(grant_id="AG-T8", action="*", resource="*", channel="*")
        for field, denied, spelled in (("resource", "finance", "FINANCE"), ("resource", "finance", "Finance"),
                                       ("action", "READ", "read"), ("channel", "workspace", "WorkSpace")):
            deny = grant(grant_id="AG-T9", effect="DENY", **{"action": "*", "resource": "*", "channel": "*", field: denied})
            self.assertEqual(decide([everything, deny], **{field: spelled}), "DENY",
                             f"the {field} {spelled!r} misses the DENY for {denied!r} and matches the wildcard ALLOW")
            # A DENY stored with outer spaces still binds the name.
            padded = {**deny, field: f" {denied} "}
            self.assertEqual(decide([everything, padded], **{field: denied}), "DENY", f"a padded DENY for {field} binds nothing")
        # An ALLOW covers the same name in another letter case and nothing else.
        self.assertEqual(decide([grant(resource="lims")], resource="LIMS"), "ALLOW")
        self.assertEqual(decide([grant(resource="lims")], resource="lims2"), "DENY")
        # A request names one thing. A request for "*" would match only the wildcard grants.
        no_finance = grant(grant_id="AG-T9", effect="DENY", resource="finance", action="*", channel="*")
        for field in ("action", "resource", "channel"):
            self.assertEqual(decide([everything, no_finance], **{field: "*"}), "DENY",
                             f"a request for every {field} is allowed")
            self.assertEqual(decide([everything], **{field: "*"}), "DENY", field)
        for not_a_pattern in (None, 7, ["lims"]):
            self.assertEqual(decide([grant(resource=not_a_pattern)]), "DENY", repr(not_a_pattern))

    def test_a_deny_is_read_loosely_and_an_allow_strictly(self):
        everything = grant(grant_id="AG-T8", action="*", resource="*", channel="*")
        self.assertEqual(decide([everything]), "ALLOW")
        # A DENY stored with outer spaces around its wildcard still covers everything.
        for field in ("action", "resource", "channel"):
            padded_deny = grant(grant_id="AG-T9", effect="DENY", **{"action": "*", "resource": "*", "channel": "*", field: " * "})
            self.assertEqual(decide([everything, padded_deny]), "DENY", f"a DENY whose {field} is ' * ' binds nothing")
        # A role DENY stored with outer spaces still binds the role.
        mine = grant(grant_id="AG-T8")
        for stored in (" Contractor Reviewer ", "Contractor Reviewer\n", " contractor reviewer"):
            role_deny = grant(grant_id="AG-T9", effect="DENY", principal={"kind": "ROLE", "id": stored})
            self.assertEqual(decide([mine, role_deny], roles=("Contractor Reviewer",)), "DENY",
                             f"a DENY for the role {stored!r} binds nobody")
            self.assertEqual(decide([mine, role_deny], roles=("Lead Operator",)), "ALLOW")
        for nameless in ("", "   ", None, 7):
            role_deny = grant(grant_id="AG-T9", effect="DENY", principal={"kind": "ROLE", "id": nameless})
            self.assertEqual(decide([mine, role_deny], roles=("Contractor Reviewer",)), "ALLOW", repr(nameless))
        # An ALLOW that is not written cleanly opens nothing.
        for field, stored in (("action", " * "), ("resource", " * "), ("channel", "* "), ("action", " READ"),
                              ("resource", "lims "), ("channel", " workspace")):
            padded_allow = grant(**{"action": "*", "resource": "*", "channel": "*", field: stored})
            self.assertEqual(decide([padded_allow]), "DENY", f"an ALLOW whose {field} is {stored!r} opens access")
        for stored in (" PER-101", "PER-101 ", "per-101\n"):
            self.assertEqual(decide([grant(principal={"kind": "PERSON", "id": stored})]), "DENY",
                             f"an ALLOW for the person {stored!r} opens access")
            self.assertEqual(decide([mine, grant(grant_id="AG-T9", effect="DENY", principal={"kind": "PERSON", "id": stored})]), "DENY",
                             f"a DENY for the person {stored!r} binds nobody")
        for stored in (" Lab Coordinator", "Lab Coordinator "):
            role_allow = grant(principal={"kind": "ROLE", "id": stored})
            self.assertEqual(decide([role_allow], roles=("Lab Coordinator",)), "DENY",
                             f"an ALLOW for the role {stored!r} opens access")
        self.assertEqual(decide([grant(principal={"kind": "ROLE", "id": "Lab Coordinator"})], roles=("lab coordinator",)), "ALLOW")

    def test_the_kind_of_a_deny_is_read_loosely_and_the_kind_of_an_allow_strictly(self):
        mine = grant(grant_id="AG-T8")
        deny = lambda **changes: grant(grant_id="AG-T9", effect="DENY", **changes)  # noqa: E731
        # The kind of principal. A DENY for a "person" binds that person and nobody else.
        for kind in ("person", " PERSON ", "Person\n"):
            self.assertEqual(decide([mine, deny(principal={"kind": kind, "id": "PER-101"})]), "DENY",
                             f"a DENY for a principal of the kind {kind!r} binds nobody")
            self.assertEqual(decide([mine, deny(principal={"kind": kind, "id": "PER-999"})]), "ALLOW")
            self.assertEqual(decide([grant(principal={"kind": kind, "id": "PER-101"})]), "DENY",
                             f"an ALLOW for a principal of the kind {kind!r} opens access")
        for kind in ("role", " ROLE ", "Role\n"):
            role_deny = deny(principal={"kind": kind, "id": "Contractor Reviewer"})
            self.assertEqual(decide([mine, role_deny], roles=("Contractor Reviewer",)), "DENY",
                             f"a DENY for a principal of the kind {kind!r} binds nobody")
            self.assertEqual(decide([mine, role_deny], roles=("Lead Operator",)), "ALLOW")
            self.assertEqual(decide([grant(principal={"kind": kind, "id": "Lab Coordinator"})], roles=("Lab Coordinator",)), "DENY",
                             f"an ALLOW for a principal of the kind {kind!r} opens access")
        # A kind that is neither of the two under any spelling names nobody, as before.
        for kind in ("GROUP", " group ", "", None, 7):
            self.assertEqual(decide([mine, deny(principal={"kind": kind, "id": "PER-101"})]), "ALLOW", repr(kind))
        # The kind of record. A DENY stored as an "access_grant" still denies, and an ALLOW stored so gives nothing.
        for stored in ("access_grant", " ACCESS_GRANT ", "Access_Grant\n"):
            self.assertEqual(decide([mine, deny(record_kind=stored)]), "DENY", f"a DENY of the record kind {stored!r} binds nothing")
            self.assertEqual(decide([grant(record_kind=stored)]), "DENY", f"an ALLOW of the record kind {stored!r} opens access")
        # A record of another kind is no Access Grant under any spelling, whatever effect it claims.
        for other in ("RELEASE_AUTHORIZATION", "OPERATIONAL_PERMIT", "ACCESS GRANT", "", None, 7):
            self.assertEqual(decide([mine, deny(record_kind=other)]), "ALLOW", repr(other))

    def test_an_incomplete_deny_still_denies_and_an_incomplete_allow_gives_nothing(self):
        mine = grant(grant_id="AG-T8")
        for field in ("recorded_at_utc", "valid_from_utc", "valid_until_utc", "revocation"):
            deny = grant(grant_id="AG-T9", effect="DENY")
            del deny[field]
            self.assertEqual(decide([mine, deny]), "DENY", f"a DENY without its {field} binds nothing")
            allow = grant()
            del allow[field]
            self.assertEqual(decide([allow]), "DENY", f"an ALLOW without its {field} opens access")
        # A complete DENY is read by its clocks: one that was revoked, has ended or has not begun binds nothing.
        revoked = {"recorded_at_utc": "2026-01-10T00:00:00.000000Z", "effective_at_utc": "2026-01-10T00:00:00.000000Z"}
        for name, changes in (("revoked", {"revocation": revoked}), ("ended", {"valid_until_utc": "2026-01-10T00:00:00.000000Z"}),
                              ("not begun", {"valid_from_utc": "2026-01-20T00:00:00.000000Z"}),
                              ("not recorded yet", {"recorded_at_utc": "2026-01-20T00:00:00.000000Z"})):
            self.assertEqual(decide([mine, grant(grant_id="AG-T9", effect="DENY", **changes)]), "ALLOW", name)

    def test_a_role_deny_binds_every_spelling_of_the_role(self):
        mine = grant(grant_id="AG-T8")
        no_contractors = grant(grant_id="AG-T9", effect="DENY", principal={"kind": "ROLE", "id": "Contractor Reviewer"})
        self.assertEqual(decide([mine, no_contractors], roles=("Lead Operator",)), "ALLOW")
        self.assertEqual(decide([mine, no_contractors], roles=("Contractor Reviewer",)), "DENY")
        for spelled in ("contractor reviewer", "CONTRACTOR REVIEWER"):
            self.assertEqual(decide([mine, no_contractors], roles=(spelled,)), "DENY",
                             f"the role {spelled!r} misses the DENY for its own role")
        # A role entry that names nothing could hide a denied role, so the request is denied.
        for nameless in (" Contractor Reviewer ", "", "  ", None, 7, ["Contractor Reviewer"]):
            self.assertEqual(decide([mine], role_names=["Lead Operator", nameless]), "DENY",
                             f"the role entry {nameless!r} is passed over")
        # A grant for a role that has no name is a grant for no role.
        for nameless in ("", " ", None):
            self.assertEqual(decide([grant(principal={"kind": "ROLE", "id": nameless})], roles=("Lead Operator",)), "DENY", repr(nameless))

    def test_a_clock_that_is_no_whole_number_is_refused_and_never_replaced(self):
        self.assertEqual(au.bound_cutoff(5, 9), 5)
        self.assertEqual(au.bound_cutoff(9, 5), 5)
        self.assertEqual(au.revocation_start(5, 9), 9)
        self.assertEqual(au.revocation_start(9, 5), 9)
        for not_whole in (float("nan"), float("inf"), 0.5, True, "5", None):
            for arguments in ((not_whole, 5), (5, not_whole)):
                with self.assertRaises(ValueError, msg=f"bound_cutoff{arguments!r} gives a cutoff"):
                    au.bound_cutoff(*arguments)
                with self.assertRaises(ValueError, msg=f"revocation_start{arguments!r} gives a start"):
                    au.revocation_start(*arguments)

    def test_revocable_is_one_of_the_two_booleans(self):
        at = clocks.utc_z_to_micros("2026-01-15T00:00:00.000000Z")
        revoked = grant(revocation={"recorded_at_utc": "2026-01-03T00:00:00.000000Z", "effective_at_utc": "2026-01-03T00:00:00.000000Z"})
        without_the_field = {key: value for key, value in grant().items() if key != "revocation"}
        for not_a_boolean in (None, 0, "", [], "false", 1, "true"):
            self.assertFalse(au.record_in_force(revoked, at, revocable=not_a_boolean),
                             f"revocable={not_a_boolean!r} puts a revoked grant in force")
            self.assertFalse(au.record_in_force(without_the_field, at, revocable=not_a_boolean), repr(not_a_boolean))
            self.assertFalse(au.record_in_force(grant(), at, revocable=not_a_boolean), repr(not_a_boolean))
            # The refusal reads the same flag. A value that is no boolean never makes a record complete.
            self.assertTrue(au.lacks_a_clock(without_the_field, revocable=not_a_boolean),
                            f"revocable={not_a_boolean!r} lets a record without its revocation field pass as complete")
            self.assertTrue(au.lacks_a_clock(grant(), revocable=not_a_boolean),
                            f"revocable={not_a_boolean!r} is read as a yes or a no")
        self.assertEqual([au.lacks_a_clock(without_the_field), au.lacks_a_clock(without_the_field, revocable=True),
                          au.lacks_a_clock(without_the_field, revocable=False), au.lacks_a_clock(grant())],
                         [True, True, False, False])

    def test_an_instant_is_a_whole_number(self):
        self.assertTrue(au.in_half_open(0, None, 1))
        self.assertTrue(au.grant_in_force(0, 0, None, None, 5))
        self.assertTrue(au.session_usable(0, 10, 1))
        for not_whole in (True, 0.5, float("nan"), float("inf"), "1", None):
            self.assertFalse(au.in_half_open(0, None, not_whole), f"the instant {not_whole!r} lies in an interval")
            self.assertFalse(au.in_half_open(not_whole, None, 5), repr(not_whole))
            self.assertFalse(au.grant_in_force(not_whole, 0, None, None, 5), f"a grant recorded at {not_whole!r} counts")
            self.assertFalse(au.grant_in_force(0, 0, None, None, not_whole), repr(not_whole))
            self.assertFalse(au.session_usable(0, 10, not_whole), f"a session works at the server time {not_whole!r}")
            self.assertFalse(au.session_usable(not_whole, 10, 1), repr(not_whole))
        for not_whole in (True, 0.5, float("inf"), "9"):
            self.assertFalse(au.in_half_open(0, not_whole, 0), repr(not_whole))
            self.assertFalse(au.grant_in_force(0, 0, None, not_whole, 0), repr(not_whole))
            self.assertFalse(au.session_usable(0, not_whole, 0), repr(not_whole))
            self.assertEqual(decide([grant()], server_now=not_whole), "DENY", repr(not_whole))
            # The request is denied. It does not stop the decision with an error.
            try:
                answer = decide([grant()], requested_cutoff=not_whole)
            except ValueError:
                answer = "an error"
            self.assertEqual(answer, "DENY", f"the cutoff {not_whole!r} is not denied")

    def test_a_record_that_leaves_out_a_clock_or_its_revocation_is_not_in_force(self):
        at = clocks.utc_z_to_micros("2026-01-15T00:00:00.000000Z")
        self.assertTrue(au.record_in_force(grant(), at))
        self.assertTrue(au.record_in_force(grant(valid_until_utc=None), at))
        for field in ("valid_until_utc", "revocation", "recorded_at_utc", "valid_from_utc"):
            partial = {key: value for key, value in grant().items() if key != field}
            self.assertFalse(au.record_in_force(partial, at), f"a record without {field} is in force")
            self.assertEqual(decide([partial]), "DENY", f"a grant without {field} allows")
        # An assignment and a reporting line have no revocation field: they end by their interval.
        assignment = {key: value for key, value in grant().items() if key != "revocation"}
        self.assertTrue(au.record_in_force(assignment, at, revocable=False))
        self.assertFalse(au.record_in_force({key: value for key, value in assignment.items() if key != "valid_until_utc"},
                                            at, revocable=False))
        # A revocation on a record that cannot be revoked is not read.
        revoked = grant(revocation={"recorded_at_utc": "2026-01-03T00:00:00.000000Z", "effective_at_utc": "2026-01-03T00:00:00.000000Z"})
        self.assertFalse(au.record_in_force(revoked, at))
        self.assertTrue(au.record_in_force(revoked, at, revocable=False))
        self.assertTrue(all("revocation" not in row for row in (*SLICE["assignments"], *SLICE["reporting_lines"])))
        self.assertTrue(all("revocation" in row for name in ("delegations", "source_user_identities", "access_grants") for row in SLICE[name]))

    def test_only_the_two_booleans_combine_into_allow(self):
        self.assertEqual([au.combine_effects(allow, deny) for allow, deny in itertools.product((False, True), repeat=2)],
                         ["DENY", "DENY", "ALLOW", "DENY"])
        for not_false in ("false", "", 0, None, [], "no"):
            self.assertEqual(au.combine_effects(True, not_false), "DENY", f"{not_false!r} passes as 'nothing denies'")
        for not_true in ("true", "false", 1, None, ["ALLOW"], object()):
            self.assertEqual(au.combine_effects(not_true, False), "DENY", f"{not_true!r} passes as 'something allows'")

    def test_role_grants_and_wildcards(self):
        by_role = [grant(principal={"kind": "ROLE", "id": "Lab Coordinator"}, resource="*")]
        self.assertEqual(decide(by_role, roles=("Lab Coordinator",), resource="anything"), "ALLOW")
        self.assertEqual(decide(by_role, roles=("Lead Operator",)), "DENY")
        self.assertEqual(decide(by_role, roles=()), "DENY")
        # A person identifier never matches a role grant, and a role name never matches a person grant.
        self.assertEqual(decide(by_role, person_id="Lab Coordinator"), "DENY")
        self.assertEqual(decide([grant()], person_id="PER-999", roles=("PER-101",)), "DENY")

    @given(st.integers(-50, 50), st.integers(-50, 50), st.one_of(st.none(), st.integers(-50, 50)),
           st.one_of(st.none(), st.integers(-50, 50)), st.integers(-50, 50))
    @settings(max_examples=500, deadline=None)
    def test_a_grant_counts_exactly_inside_its_recorded_unrevoked_interval(self, recorded, start, end, revoked, cutoff):
        expected = (recorded <= cutoff and start <= cutoff and (end is None or cutoff < end)
                    and (revoked is None or cutoff < revoked))
        self.assertEqual(au.grant_in_force(recorded, start, end, revoked, cutoff), expected)


class SeparateAuthorityTests(unittest.TestCase):
    """WM2-AUTH-01: an Access Grant, a Release Authorization and an Operational Permit never replace each other."""

    def test_the_three_record_schemas_are_closed_and_do_not_overlap(self):
        records = {"access_grant": grant(), "release_authorization": RELEASE, "operational_permit": PERMIT}
        for name, record in records.items():
            self.assertEqual(wf.record_problems(name, record), [], name)
            for other in records:
                if other != name:
                    self.assertNotEqual(wf.record_problems(other, record), [], (name, other))
        for name, record in records.items():
            extra = {**record, "note": "x"}
            self.assertTrue(any("Additional properties" in problem for problem in wf.record_problems(name, extra)))
            renamed = {**record, "record_kind": "ACCESS_GRANT" if name != "access_grant" else "OPERATIONAL_PERMIT"}
            self.assertNotEqual(wf.record_problems(name, renamed), [])

    def test_a_release_needs_its_own_record_from_lab_and_quality(self):
        at = clocks.utc_z_to_micros("2026-06-16T18:00:00.000000Z")
        cleared = lambda releases, lot_id="LOT-44", disposition="DISPATCH", at=at: au.lot_release_in_force(  # noqa: E731
            releases, lot_id=lot_id, disposition=disposition, at=at, issuer_roles=LAB_ROLES)
        self.assertTrue(cleared([RELEASE]))
        self.assertFalse(cleared([]))
        self.assertFalse(cleared([RELEASE], lot_id="LOT-45"))
        self.assertFalse(cleared([RELEASE], at=clocks.utc_z_to_micros("2026-06-16T14:59:59.999999Z")))
        # A passing assay, an Access Grant and a permit are no release, and neither is a manager's signature.
        assay = {"record_kind": "ASSAY_RESULT", "lot_id": "LOT-44", "passed": True, **{k: RELEASE[k] for k in (
            "issuer_role", "recorded_at_utc", "valid_from_utc", "valid_until_utc", "revocation")}}
        as_grant = {**RELEASE, "record_kind": "ACCESS_GRANT"}
        as_permit = {**RELEASE, "record_kind": "OPERATIONAL_PERMIT"}
        self.assertFalse(cleared([assay, as_grant, as_permit, grant()]))
        self.assertFalse(cleared([{**RELEASE, "issuer_role": "Refinery Operations Manager"}]))
        revoked = {**RELEASE, "revocation": {"recorded_at_utc": "2026-06-16T17:00:00.000000Z", "effective_at_utc": "2026-06-16T17:00:00.000000Z"}}
        self.assertFalse(cleared([revoked]))
        self.assertEqual(LAB_ROLES, frozenset({"Laboratory Supervisor", "Lab Coordinator"}))

    def test_a_release_clears_only_the_disposition_it_names(self):
        at = clocks.utc_z_to_micros("2026-06-16T18:00:00.000000Z")
        for held in ("BLENDING", "COMMERCIAL_AVAILABILITY", "DISPATCH"):
            for wanted in ("BLENDING", "COMMERCIAL_AVAILABILITY", "DISPATCH"):
                got = au.lot_release_in_force([{**RELEASE, "disposition": held}], lot_id="LOT-44", disposition=wanted,
                                              at=at, issuer_roles=LAB_ROLES)
                self.assertEqual(got, held == wanted, f"a release for {held} clears {wanted}")

    def test_a_permit_counts_only_when_issued_for_this_work_and_time(self):
        check = lambda permits, at="2028-05-08T00:00:00.000000Z", **work: au.permit_in_force(  # noqa: E731
            permits, at=clocks.utc_z_to_micros(at), issuer_roles=PERMIT_ROLES,
            **{"permit_type": "LOTO", "equipment_tag": "R-5102", "area": "510-B", "work_order_id": "WO-5A-0117", **work})
        self.assertTrue(check([PERMIT]))
        self.assertFalse(check([]))
        self.assertFalse(check([PERMIT], permit_type="HOT_WORK"))
        self.assertFalse(check([PERMIT], equipment_tag="E-5101B"))
        self.assertFalse(check([PERMIT], area="510-A"), "a permit for one area covers work in another")
        self.assertFalse(check([PERMIT], work_order_id="WO-5A-0118"), "a permit for one work order covers another")
        self.assertFalse(check([PERMIT], work_order_id=None), "a permit for one work order covers work without one")
        general = {**PERMIT, "work_order_id": None}
        self.assertEqual(wf.record_problems("operational_permit", general), [])
        self.assertTrue(check([general], work_order_id=None))
        self.assertFalse(check([general]), "a permit that names no work order covers a work order")
        self.assertFalse(check([PERMIT], at="2028-05-06T10:59:59.999999Z"))
        self.assertTrue(check([PERMIT], at="2028-05-06T11:00:00.000000Z"))
        self.assertTrue(check([PERMIT], at="2028-05-14T10:59:59.999999Z"))
        self.assertFalse(check([PERMIT], at="2028-05-14T11:00:00.000000Z"))
        for status in ("DRAFT", "SUSPENDED", "CLOSED"):
            self.assertFalse(check([{**PERMIT, "status": status}]), status)
        self.assertFalse(check([{**PERMIT, "issuer_role": "Lab Coordinator"}]))
        self.assertFalse(check([{**PERMIT, "record_kind": "ACCESS_GRANT"}, {**PERMIT, "record_kind": "RELEASE_AUTHORIZATION"}]))
        revoked = {**PERMIT, "revocation": {"recorded_at_utc": "2028-05-07T00:00:00.000000Z", "effective_at_utc": "2028-05-07T00:00:00.000000Z"}}
        self.assertFalse(check([revoked]))
        self.assertTrue(check([revoked], at="2028-05-06T23:59:59.999999Z"))
        self.assertEqual(PERMIT_ROLES, frozenset({"Area Operations Authority", "Process Safety Lead", "TAR Manager"}))

    def test_the_issuer_of_a_release_or_permit_is_not_the_person_who_asked(self):
        for name, record in (("release_authorization", RELEASE), ("operational_permit", PERMIT)):
            own = {**record, "issuer_person_id": record["requested_by_person_id"]}
            self.assertEqual(wf.record_problems(name, own), ["issuer_person_id: the issuer is the person who asked"])
        # The rules refuse a self-issued record too, whoever validated it and however it spells the person.
        release_at = clocks.utc_z_to_micros("2026-06-16T18:00:00.000000Z")
        permit_at = clocks.utc_z_to_micros("2028-05-08T00:00:00.000000Z")
        for requester, issuer in (("PER-102", "PER-102"), ("per-102 ", "PER-102"), (None, "PER-102"), ("PER-101", ""),
                                  ("UNRESOLVED", "PER-102")):
            own = {"requested_by_person_id": requester, "issuer_person_id": issuer}
            self.assertFalse(au.issued_by_another(own), (requester, issuer))
            self.assertFalse(
                au.lot_release_in_force([{**RELEASE, **own}], lot_id="LOT-44", disposition="DISPATCH", at=release_at, issuer_roles=LAB_ROLES),
                f"a release that {requester!r} asked for and {issuer!r} issued clears the lot")
            self.assertFalse(
                au.permit_in_force([{**PERMIT, **own}], permit_type="LOTO", equipment_tag="R-5102", area="510-B",
                                   work_order_id="WO-5A-0117", at=permit_at, issuer_roles=PERMIT_ROLES),
                f"a permit that {requester!r} asked for and {issuer!r} issued covers the work")
        without_requester = {key: value for key, value in RELEASE.items() if key != "requested_by_person_id"}
        self.assertFalse(au.lot_release_in_force([without_requester], lot_id="LOT-44", disposition="DISPATCH", at=release_at, issuer_roles=LAB_ROLES))

    def test_a_release_or_permit_that_names_no_issuer_role_gives_nothing(self):
        at = clocks.utc_z_to_micros("2026-06-17T00:00:00.000000Z")
        work = {"permit_type": "LOTO", "equipment_tag": "R-5102", "area": "510-B", "work_order_id": "WO-5A-0117",
                "at": clocks.utc_z_to_micros("2028-05-07T00:00:00.000000Z")}
        self.assertTrue(au.lot_release_in_force([RELEASE], lot_id="LOT-44", disposition="DISPATCH", at=at, issuer_roles=LAB_ROLES))
        self.assertTrue(au.permit_in_force([PERMIT], issuer_roles=PERMIT_ROLES, **work))
        for nameless in (None, "", "  "):
            roles = [nameless, *LAB_ROLES, *PERMIT_ROLES]
            self.assertFalse(au.lot_release_in_force([{**RELEASE, "issuer_role": nameless}], lot_id="LOT-44", disposition="DISPATCH",
                                                     at=at, issuer_roles=roles), f"a release issued in the role {nameless!r} clears a lot")
            self.assertFalse(au.permit_in_force([{**PERMIT, "issuer_role": nameless}], issuer_roles=roles, **work),
                             f"a permit issued in the role {nameless!r} covers work")
        without_the_field = {key: value for key, value in RELEASE.items() if key != "issuer_role"}
        self.assertFalse(au.lot_release_in_force([without_the_field], lot_id="LOT-44", disposition="DISPATCH", at=at,
                                                 issuer_roles=[None, *LAB_ROLES]), "a release issued in no role clears a lot")

    def test_one_text_is_not_a_list_of_issuer_roles_and_a_blank_request_is_covered_by_nothing(self):
        at = clocks.utc_z_to_micros("2026-06-17T00:00:00.000000Z")
        cleared = lambda records=(RELEASE,), **changes: au.lot_release_in_force(  # noqa: E731
            list(records), **{"lot_id": "LOT-44", "disposition": "DISPATCH", "at": at, "issuer_roles": LAB_ROLES, **changes})
        self.assertTrue(cleared())
        short = {**RELEASE, "issuer_role": "Supervisor"}
        self.assertFalse(cleared([short]))
        for text in ("Laboratory Supervisor", "Laboratory Supervisor,Lab Coordinator", ""):
            self.assertFalse(cleared([short], issuer_roles=text), f"the text {text!r} passes as a list of issuer roles")
            self.assertFalse(cleared([{**RELEASE, "issuer_role": ""}], issuer_roles=text), text)
            self.assertFalse(cleared(issuer_roles=text), text)
        no_disposition = {key: value for key, value in RELEASE.items() if key != "disposition"}
        no_lot = {key: value for key, value in RELEASE.items() if key != "lot_id"}
        for blank in (None, "", "  ", 44):
            self.assertFalse(cleared([no_disposition], disposition=blank), f"a release without a disposition clears {blank!r}")
            self.assertFalse(cleared([no_lot], lot_id=blank), f"a release without a lot clears {blank!r}")
        for field in ("valid_until_utc", "revocation", "recorded_at_utc"):
            self.assertFalse(cleared([{key: value for key, value in RELEASE.items() if key != field}]), field)

        during = clocks.utc_z_to_micros("2028-05-07T00:00:00.000000Z")
        covered = lambda records=(PERMIT,), **changes: au.permit_in_force(  # noqa: E731
            list(records), **{"permit_type": "LOTO", "equipment_tag": "R-5102", "area": "510-B", "work_order_id": "WO-5A-0117",
                              "at": during, "issuer_roles": PERMIT_ROLES, **changes})
        self.assertTrue(covered())
        self.assertFalse(covered([{**PERMIT, "issuer_role": "Operations"}]))
        for text in ("Area Operations Authority", ""):
            self.assertFalse(covered([{**PERMIT, "issuer_role": "Operations"}], issuer_roles=text),
                             f"the text {text!r} passes as a list of permit issuer roles")
            self.assertFalse(covered(issuer_roles=text), text)
        # A permit that leaves a field out covers nothing, also for work that has no work order.
        self.assertTrue(covered([{**PERMIT, "work_order_id": None}], work_order_id=None))
        for field in ("work_order_id", "area", "status", "issuer_role", "permit_type", "equipment_tag", "valid_until_utc", "revocation"):
            partial = {key: value for key, value in PERMIT.items() if key != field}
            self.assertFalse(covered([partial]), f"a permit without {field} covers the work")
            self.assertFalse(covered([partial], work_order_id=None), f"a permit without {field} covers work that has no work order")
        for field in ("permit_type", "equipment_tag", "area"):
            for blank in (None, "", "  "):
                self.assertFalse(covered([{**PERMIT, field: blank}], **{field: blank}), (field, blank))
        self.assertFalse(covered([{**PERMIT, "work_order_id": ""}], work_order_id=""))

    def test_only_the_boolean_true_says_a_kind_of_authority_is_present(self):
        self.assertEqual(au.authority_decision("HOT_WORK_ON_RELEASED_LOT_SYSTEM", True, True, True), "ALLOW")
        for position in range(3):
            for not_true in ("true", "false", 1, "ISSUED", ["x"], None):
                held = [True, True, True]
                held[position] = not_true
                self.assertEqual(au.authority_decision("HOT_WORK_ON_RELEASED_LOT_SYSTEM", *held), "DENY",
                                 f"{not_true!r} passes as an authority that is present")
        self.assertEqual(au.authority_decision("LOT_DISPATCH", "false", 1, False), "DENY")
        self.assertEqual(au.authority_decision("WORK_EXECUTION", True, False, "DRAFT"), "DENY")

    def test_no_kind_of_authority_replaces_a_missing_one(self):
        seen = set()
        for row in TRUTH["authority_decision"]:
            allowed = {tuple(combo) for combo in row["allowed_when"]}
            for combo in itertools.product((False, True), repeat=3):
                expected = "ALLOW" if combo in allowed else "DENY"
                self.assertEqual(au.authority_decision(row["action_class"], *combo), expected, (row["action_class"], combo))
            seen.add(row["action_class"])
        self.assertEqual(seen - {"NOT_A_CLASS"}, set(au.ACTION_REQUIREMENTS))
        for action_class, required in au.ACTION_REQUIREMENTS.items():
            self.assertIn(au.ACCESS_GRANT, required, action_class)
        # Reading a document and a passing lab result do not release a lot or clear work.
        self.assertEqual(au.authority_decision("LOT_DISPATCH", True, False, True), "DENY")
        self.assertEqual(au.authority_decision("WORK_EXECUTION", True, True, False), "DENY")


class ApprovalRuleTests(unittest.TestCase):
    """WM2-AUTH-01: maker-checker, control levels, delegation and the fate of an undecided request."""

    def test_maker_checker_truth_table(self):
        for row in TRUTH["maker_checker"]:
            problems = au.maker_checker_problems(row["proposer"], row["approver"], row["approver_is_human"])
            self.assertEqual(problems == [], row["allowed"], row["rule"])
        self.assertEqual(au.maker_checker_problems("PER-101", "PER-101", True), ["approver: the approver is the proposer"])
        for not_true in (1, "true", None):
            self.assertIn("approver: must be a human", au.maker_checker_problems("PER-101", "PER-102", not_true))
        # One person in two spellings is still one person, and a blank or unresolved name is nobody.
        for proposer, approver in (("PER-101", "per-101"), ("PER-101", " PER-101 "), (" per-101", "PER-101\n")):
            self.assertEqual(au.maker_checker_problems(proposer, approver, True), ["approver: the approver is the proposer"],
                             f"{approver!r} approves the proposal of {proposer!r}")
        for nobody in (" ", "unresolved", " UnResolved ", None, 7):
            self.assertIn("proposer: identity is not resolved", au.maker_checker_problems(nobody, "PER-102", True), nobody)
            self.assertIn("approver: identity is not resolved", au.maker_checker_problems("PER-101", nobody, True), nobody)

    def test_a_dual_hatted_person_cannot_approve_the_person_s_own_proposal(self):
        rachel = person("Rachel Cho")
        self.assertEqual(wf.roles_at(SLICE, rachel, NOW), frozenset({"Finance Controller", "Credit Manager"}))
        self.assertNotEqual(au.maker_checker_problems(rachel, rachel, True), [])
        self.assertEqual(wf.approval_route(SLICE, "APPROVE_ACTION", "CREDIT_LIMIT_OVERRIDE", NOW, rachel), [])
        nadia = person("Nadia Okafor")
        self.assertEqual([step["person_id"] for step in wf.approval_route(SLICE, "APPROVE_ACTION", "CREDIT_LIMIT_OVERRIDE", NOW, nadia)], [rachel])

    def test_no_write_back_reaches_control_levels_0_to_2(self):
        covered = set()
        for row in TRUTH["ot_write"]:
            for level in row["levels"]:
                self.assertEqual(au.ot_write_decision(level, row["autonomous"], row["human_approved"]), row["expected"], row["rule"])
                covered.add((level, row["autonomous"], row["human_approved"]))
        self.assertEqual(len(covered), 5 * 2 * 2)
        for level in (-1, 5, 3.0, "3", None, True):
            self.assertEqual(au.ot_write_decision(level, False, True), "DENY", level)
        # Only the two booleans count. A text, a number or nothing opens no write.
        for autonomous, human_approved in ((None, "false"), (0, 1), (False, "true"), (False, 1), (None, True),
                                           (0, True), ("", True), (False, None)):
            for level in (3, 4):
                self.assertEqual(au.ot_write_decision(level, autonomous, human_approved), "DENY",
                                 f"a write at level {level} passes with autonomous={autonomous!r} and human_approved={human_approved!r}")

    def test_an_undecided_request_escalates_and_then_expires(self):
        for row in TRUTH["approval_state"]:
            got = au.approval_state(row["requested_at"], row["now"], row["escalate_after"], row["expire_after"], row["decided"])
            self.assertEqual(got, row["expected"], row)
        for bad in ((-1, 5), (6, 5)):
            with self.assertRaises(ValueError):
                au.approval_state(0, 1, bad[0], bad[1], False)

    @given(st.integers(0, 10**6), st.integers(0, 10**6), st.integers(0, 1000), st.integers(0, 1000), st.booleans())
    @settings(max_examples=400, deadline=None)
    def test_a_request_cannot_stay_pending_past_its_expiry(self, requested, waited, escalate, extra, decided):
        state = au.approval_state(requested, requested + waited, escalate, escalate + extra, decided)
        if decided:
            self.assertEqual(state, "DECIDED")
        elif waited >= escalate + extra:
            self.assertEqual(state, "EXPIRED")
        else:
            self.assertEqual(state, "ESCALATED" if waited >= escalate else "PENDING")

    def test_only_the_boolean_true_says_decided_or_that_the_delegator_holds_the_seat(self):
        for not_true in ("false", "true", 1, None, ["decided"]):
            self.assertEqual(au.approval_state(0, 10, 2, 5, not_true), "EXPIRED", f"{not_true!r} stops the clock of a request")
            self.assertEqual(au.approval_state(0, 3, 2, 5, not_true), "ESCALATED", not_true)
        self.assertEqual(au.approval_state(0, 10, 2, 5, True), "DECIDED")
        delegation = next(row for row in SLICE["delegations"] if row["delegation_id"] == "DEL-01")
        inside = clocks.utc_z_to_micros(delegation["valid_from_utc"]) + 1
        check = lambda rows=SLICE["delegations"], **changes: au.acting_for_problems(rows, **{  # noqa: E731
            "acting_for_assignment_id": delegation["delegator_assignment_id"],
            "delegate_person_id": delegation["delegate_person_id"], "policy_id": delegation["policy_ids"][0],
            "at": inside, "delegator_holds_assignment": True, **changes})
        self.assertTrue(au.delegation_in_force(delegation, at=inside, delegator_holds_assignment=True))
        for not_true in ("false", "true", 1, None):
            self.assertIs(au.delegation_in_force(delegation, at=inside, delegator_holds_assignment=not_true), False,
                          f"{not_true!r} passes as 'the delegator holds the seat'")
            self.assertNotEqual(check(delegator_holds_assignment=not_true), [], not_true)
        # The delegate is one person in any spelling, and a delegate that names nobody acts for nobody.
        self.assertEqual(check(delegate_person_id=f" {delegation['delegate_person_id'].lower()} "), [])
        for nobody in ("", "UNRESOLVED", None):
            unnamed = [{**delegation, "delegate_person_id": nobody}]
            self.assertEqual(check(unnamed, delegate_person_id=nobody), ["delegate_person_id: identity is not resolved"])
        # One text is not a list of policies: "AP-0" is not in "AP-08".
        joined = [{**delegation, "policy_ids": delegation["policy_ids"][0]}]
        self.assertNotEqual(check(joined), [], "a text passes as a list of policies")
        self.assertNotEqual(check(joined, policy_id=delegation["policy_ids"][0][:-1]), [])

    def test_a_delegation_covers_one_person_one_policy_and_its_own_interval(self):
        delegation = next(row for row in SLICE["delegations"] if row["delegation_id"] == "DEL-01")
        inside = clocks.utc_z_to_micros(delegation["valid_from_utc"]) + 1
        check = lambda **changes: au.acting_for_problems(SLICE["delegations"], **{  # noqa: E731
            "acting_for_assignment_id": delegation["delegator_assignment_id"],
            "delegate_person_id": delegation["delegate_person_id"], "policy_id": delegation["policy_ids"][0],
            "at": inside, "delegator_holds_assignment": True, **changes})
        self.assertEqual(check(), [])
        self.assertNotEqual(check(delegate_person_id=person("Carla Jenkins")), [])
        self.assertNotEqual(check(policy_id="AP-02"), [])
        self.assertNotEqual(check(acting_for_assignment_id="ASG-001"), [])
        self.assertNotEqual(check(at=clocks.utc_z_to_micros(delegation["valid_from_utc"]) - 1), [])
        self.assertNotEqual(check(at=clocks.utc_z_to_micros(delegation["valid_until_utc"])), [])
        self.assertEqual(check(at=clocks.utc_z_to_micros(delegation["valid_until_utc"]) - 1), [])
        self.assertNotEqual(check(at=clocks.utc_z_to_micros(delegation["recorded_at_utc"]) - 1), [])
        # A delegation gives only what its delegator holds.
        self.assertNotEqual(check(delegator_holds_assignment=False), [])

    def test_a_request_that_names_no_assignment_or_no_policy_acts_under_no_delegation(self):
        delegation = next(row for row in SLICE["delegations"] if row["delegation_id"] == "DEL-01")
        inside = clocks.utc_z_to_micros(delegation["valid_from_utc"]) + 1
        for blank in ("", None, "   "):
            # The stored delegation names no assignment either and keeps its policy, so without the
            # guard the blank request would match it and act under it.
            nameless = [{**delegation, "delegator_assignment_id": blank}]
            request = {"delegate_person_id": delegation["delegate_person_id"], "at": inside, "delegator_holds_assignment": True}
            self.assertEqual(
                au.acting_for_problems(nameless, acting_for_assignment_id=blank, policy_id=delegation["policy_ids"][0], **request),
                ["acting_for_assignment_id: names no assignment"], f"the assignment {blank!r} is acted for")
            named = [{**delegation, "policy_ids": [blank]}]
            self.assertEqual(
                au.acting_for_problems(named, acting_for_assignment_id=delegation["delegator_assignment_id"], policy_id=blank, **request),
                ["policy_id: names no policy"], f"the policy {blank!r} is acted under")

    def test_an_approval_clock_takes_whole_numbers_only(self):
        self.assertEqual(au.approval_state(0, 25, 10, 20, False), "EXPIRED")
        for name, not_whole in itertools.product(("requested_at", "now", "escalate_after", "expire_after"),
                                                 (float("nan"), 0.5, True, "5", None)):
            arguments = {"requested_at": 0, "now": 25, "escalate_after": 10, "expire_after": 20, "decided": False, name: not_whole}
            with self.assertRaises(ValueError, msg=f"{name}={not_whole!r} is taken for a time"):
                au.approval_state(**arguments)


class IdentityAndHistoryTests(unittest.TestCase):
    def test_a_handle_resolves_only_when_exactly_one_mapping_is_in_force(self):
        rows = [
            {"person_id": "PER-101", "source_system": "cmms", "native_handle": "leadop_d",
             "recorded_at_utc": "2026-01-01T00:00:00.000000Z", "valid_from_utc": "2026-01-01T00:00:00.000000Z",
             "valid_until_utc": "2026-06-01T00:00:00.000000Z", "revocation": None},
            {"person_id": "PER-102", "source_system": "cmms", "native_handle": "LEADOP_D",
             "recorded_at_utc": "2026-06-20T00:00:00.000000Z", "valid_from_utc": "2026-07-01T00:00:00.000000Z",
             "valid_until_utc": None, "revocation": None},
        ]
        resolve = lambda handle, at, system="cmms", data=rows: au.resolve_identity(  # noqa: E731
            data, source_system=system, native_handle=handle, at=clocks.utc_z_to_micros(at))
        self.assertEqual(resolve("leadop_d", "2026-03-01T00:00:00.000000Z"), "PER-101")
        self.assertEqual(resolve(" LeadOp_D ", "2026-03-01T00:00:00.000000Z"), "PER-101")
        for in_the_gap in ("2026-06-01T00:00:00.000000Z", "2026-06-15T00:00:00.000000Z", "2026-06-30T23:59:59.999999Z"):
            self.assertEqual(resolve("leadop_d", in_the_gap), "UNRESOLVED",
                             "a recycled login names somebody between its two holders")
        self.assertEqual(resolve("leadop_d", "2026-07-01T00:00:00.000000Z"), "PER-102")
        self.assertEqual(resolve("leadop_d", "2026-03-01T00:00:00.000000Z", system="erpnext"), "UNRESOLVED")
        self.assertEqual(resolve("nobody", "2026-03-01T00:00:00.000000Z"), "UNRESOLVED")
        overlap = [rows[0], {**rows[1], "valid_from_utc": "2026-05-01T00:00:00.000000Z", "recorded_at_utc": "2026-05-01T00:00:00.000000Z"}]
        self.assertEqual(resolve("leadop_d", "2026-05-15T00:00:00.000000Z", data=overlap), "UNRESOLVED")
        same_person_twice = [rows[0], {**rows[0], "valid_until_utc": None}]
        self.assertEqual(resolve("leadop_d", "2026-03-01T00:00:00.000000Z", data=same_person_twice), "PER-101")
        # A request that names no handle or no system, and a mapping that names nobody, resolve to nobody.
        for blank in ("", "   "):
            nameless = [{**rows[0], "native_handle": blank}]
            self.assertEqual(resolve(blank, "2026-03-01T00:00:00.000000Z", data=nameless), "UNRESOLVED",
                             f"the handle {blank!r} names somebody")
        self.assertEqual(resolve(None, "2026-03-01T00:00:00.000000Z"), "UNRESOLVED")
        self.assertEqual(resolve("leadop_d", "2026-03-01T00:00:00.000000Z", system="", data=[{**rows[0], "source_system": ""}]), "UNRESOLVED")
        for nobody in ("", "  ", "UNRESOLVED", "unresolved"):
            self.assertEqual(resolve("leadop_d", "2026-03-01T00:00:00.000000Z", data=[{**rows[0], "person_id": nobody}]),
                             "UNRESOLVED", f"a mapping to {nobody!r} names somebody")

    def test_a_mapping_collides_more_easily_than_it_resolves(self):
        at = clocks.utc_z_to_micros("2026-03-01T00:00:00.000000Z")
        sound = {"person_id": "PER-101", "source_system": "cmms", "native_handle": "leadop_d",
                 "recorded_at_utc": "2026-01-01T00:00:00.000000Z", "valid_from_utc": "2026-01-01T00:00:00.000000Z",
                 "valid_until_utc": None, "revocation": None}
        resolve = lambda rows: au.resolve_identity(rows, source_system="cmms", native_handle="leadop_d", at=at)  # noqa: E731
        self.assertEqual(resolve([sound]), "PER-101")
        for stored in (" CMMS ", "Cmms", "cmms\n"):
            other = {**sound, "person_id": "PER-102", "source_system": stored}
            for rows in ([sound, other], [other, sound]):
                self.assertEqual(resolve(rows), "UNRESOLVED", f"a mapping stored under the system {stored!r} does not collide")
            self.assertEqual(resolve([other]), "UNRESOLVED", f"a mapping stored under the system {stored!r} resolves by itself")
            # The same person twice is no collision, and the respelled mapping still keeps the handle closed.
            self.assertEqual(resolve([sound, {**sound, "source_system": stored}]), "UNRESOLVED")
        # A mapping of another system or another handle changes nothing, and a system that is no text names none.
        self.assertEqual(resolve([sound, {**sound, "person_id": "PER-102", "source_system": "erpnext"}]), "PER-101")
        self.assertEqual(resolve([sound, {**sound, "person_id": "PER-102", "native_handle": "other"}]), "PER-101")
        self.assertEqual(resolve([sound, {**sound, "person_id": "PER-102", "source_system": None}]), "PER-101")
        for field in ("recorded_at_utc", "valid_from_utc", "valid_until_utc", "revocation"):
            incomplete = {key: value for key, value in {**sound, "person_id": "PER-102"}.items() if key != field}
            for rows in ([sound, incomplete], [incomplete, sound], [incomplete]):
                self.assertEqual(resolve(rows), "UNRESOLVED", f"a mapping without its {field} does not collide")
            # An incomplete mapping of another handle is not asked about.
            self.assertEqual(resolve([sound, {**incomplete, "native_handle": "other"}]), "PER-101")

    def test_a_sound_decision_history_has_no_problem_and_reading_is_not_reliance(self):
        history = sound_history()
        for record in history:
            self.assertEqual(wf.record_problems("r22_decision_record", record), [], record["record_type"])
        self.assertEqual(au.r22_problems(history), [])
        self.assertEqual({record["record_type"] for record in history}, set(au.R22_RECORD_TYPES))
        # Two revisions were read. Only one was relied on.
        self.assertEqual(au.relied_evidence(history), frozenset({"EV-7.r3"}))
        without_reliance = [record for record in history if record["record_type"] != "relied_on_evidence"]
        self.assertEqual(au.relied_evidence(without_reliance), frozenset())
        # Two read receipts do not carry an approval. The approval needs reliance on record.
        self.assertEqual(au.r22_problems(without_reliance), ["R22-5: approved without evidence the decider relied on"])

    def test_a_decision_history_grows_record_by_record_and_an_executed_action_needs_all_five(self):
        history = sound_history()
        order = ("eligible_principals", "read_receipt", "relied_on_evidence", "authorization_decision", "executed_action")
        self.assertEqual(au.R22_RECORD_TYPES, order)
        self.assertEqual(au.r22_missing_record_types(history), [])
        # Each prefix of the history is an open decision: sound so far, with the rest still owed.
        for count in range(1, len(history) + 1):
            prefix = history[:count]
            self.assertEqual(au.r22_problems(prefix), [], count)
            present = {record["record_type"] for record in prefix}
            self.assertEqual(au.r22_missing_record_types(prefix), [name for name in order if name not in present])
        # With the action on record, a history that lacks any one of the other four types is unsound.
        for missing in order[:-1]:
            short = [record for record in history if record["record_type"] != missing]
            self.assertNotEqual(au.r22_problems(short), [], f"an executed action is sound without {missing}")
        self.assertEqual(au.r22_problems([history[0], history[5]]), ["executed_action: no authorization_decision"])
        # A denial needs no reliance and allows no action.
        denied = [{**record, "outcome": "DENIED"} if record["record_type"] == "authorization_decision" else record
                  for record in history if record["record_type"] not in ("relied_on_evidence", "executed_action")]
        self.assertEqual(au.r22_problems(denied), [])

    def test_a_later_re_read_does_not_hide_the_first_read(self):
        history = sound_history()
        again = r22("read_receipt", "R22-9", "2026-06-15T13:22:00.000000Z", person_id="PER-102", evidence_revision_id="EV-7.r3")
        for position in (0, 2, len(history)):
            records = history[:position] + [again] + history[position:]
            self.assertEqual(au.r22_problems(records), [], "a re-read after the reliance hides the first read")
        only_late = [record for record in history if record["record_id"] != "R22-2"] + [again]
        self.assertTrue(any("had not read" in p for p in au.r22_problems(only_late)))

    def test_unsound_decision_histories_are_reported(self):
        def problems(change):
            history = sound_history()
            change(history)
            return au.r22_problems(history)

        self.assertTrue(any("had not read" in p for p in problems(lambda h: h.pop(1))))
        self.assertTrue(any("had not read" in p for p in problems(lambda h: h[3].update(recorded_at_utc="2026-06-15T13:05:00.000000Z"))))
        self.assertTrue(any("had not read" in p for p in problems(lambda h: h[3].update(person_id="PER-101"))))
        self.assertTrue(any("not an eligible principal" in p for p in problems(lambda h: h[4].update(person_id="PER-109"))))
        self.assertTrue(any("no eligible_principals" in p for p in problems(lambda h: h.pop(0))))
        self.assertTrue(any("executed before" in p for p in problems(lambda h: h[5].update(recorded_at_utc="2026-06-15T13:20:59.999999Z"))))
        self.assertTrue(any("without an approval" in p for p in problems(lambda h: h[4].update(outcome="DENIED"))))
        self.assertTrue(any("no authorization_decision" in p for p in problems(lambda h: h.pop(4))))
        self.assertTrue(any("more than one" in p for p in problems(lambda h: h.append({**h[4], "record_id": "R22-9"}))))
        self.assertTrue(any("share an identifier" in p for p in problems(lambda h: h[2].update(record_id="R22-2"))))
        self.assertEqual(problems(lambda h: h[2].update(decision_id="DEC-2")), ["decision_id: expected the records of exactly one decision"])
        self.assertTrue(any("not a decision record" in p for p in problems(lambda h: h.append({**h[1], "record_id": "R22-9", "record_type": "delivery_receipt"}))))
        # Records that must come before the decision, and the people they must name.
        self.assertTrue(any("decided before the eligible principals were recorded" in p
                            for p in problems(lambda h: h[0].update(recorded_at_utc="2026-06-15T13:21:00.000001Z"))))
        self.assertEqual(problems(lambda h: h[0].update(recorded_at_utc="2026-06-15T13:21:00.000000Z")), [])
        self.assertTrue(any("approved without evidence the decider relied on" in p
                            for p in problems(lambda h: h[4].update(recorded_at_utc="2026-06-15T13:19:59.999999Z"))))
        self.assertEqual(problems(lambda h: h[4].update(recorded_at_utc="2026-06-15T13:20:00.000000Z")), [])

        def relied_by_another(history):
            history[1].update(person_id="PER-101")
            history[3].update(person_id="PER-101")

        self.assertEqual(problems(relied_by_another), ["R22-5: approved without evidence the decider relied on"])

        def relied_by_an_outsider(history):
            history.insert(3, r22("read_receipt", "R22-9", "2026-06-15T13:12:00.000000Z", person_id="PER-109", evidence_revision_id="EV-7.r3"))
            history.insert(5, r22("relied_on_evidence", "R22-10", "2026-06-15T13:20:30.000000Z", person_id="PER-109", evidence_revision_id="EV-7.r3"))

        self.assertEqual(problems(relied_by_an_outsider), ["R22-10: the person who relied on it is not an eligible principal"])

    def test_reliance_recorded_after_the_decision_is_reported_and_is_not_what_the_decision_relied_on(self):
        history = sound_history()
        self.assertEqual(au.r22_problems(history), [])
        relied_before = au.relied_evidence(history)
        decision = next(row for row in history if row["record_type"] == "authorization_decision")
        late = [
            r22("read_receipt", "R22-90", "2026-06-15T13:30:00.000000Z", person_id=decision["person_id"], evidence_revision_id="EV-LATE.r1"),
            r22("relied_on_evidence", "R22-91", "2026-06-15T13:31:00.000000Z", person_id=decision["person_id"], evidence_revision_id="EV-LATE.r1"),
        ]
        for record in (*history, *late):
            self.assertEqual(wf.record_problems("r22_decision_record", record), [], record["record_id"])
        self.assertEqual(au.r22_problems(history + late), ["R22-91: reliance recorded after the authorization_decision"])
        self.assertEqual(au.relied_evidence(history + late), relied_before,
                         "evidence recorded after the decision counts as what the decision relied on")
        # The same holds for a denial, which needs no reliance of its own.
        denied = [({**row, "outcome": "DENIED"} if row is decision else row) for row in history if row["record_type"] != "executed_action"]
        self.assertEqual(au.r22_problems(denied), [])
        self.assertEqual(au.r22_problems(denied + late), ["R22-91: reliance recorded after the authorization_decision"])
        self.assertNotIn("EV-LATE.r1", au.relied_evidence(denied + late))
        # While the decision is still open, reliance counts as it is recorded.
        still_open = [row for row in history if row["record_type"] not in ("authorization_decision", "executed_action")]
        self.assertEqual(au.relied_evidence(still_open + late), relied_before | {"EV-LATE.r1"})
        # An outcome in another spelling is no outcome.
        misspelt = [({**row, "outcome": "approved"} if row is decision else row) for row in history if row["record_type"] != "executed_action"]
        self.assertIn(f"{decision['record_id']}: the outcome is neither APPROVED nor DENIED", au.r22_problems(misspelt))

    def test_what_the_decision_relied_on_is_what_its_decider_had_read_and_relied_on(self):
        history = sound_history()
        decision = next(row for row in history if row["record_type"] == "authorization_decision")
        self.assertEqual(decision["person_id"], "PER-102")
        # PER-101 is eligible, reads another revision and relies on it before PER-102 decides. The history is sound.
        by_another = [
            r22("read_receipt", "R22-80", "2026-06-15T13:12:00.000000Z", person_id="PER-101", evidence_revision_id="EV-OTHER.r1"),
            r22("relied_on_evidence", "R22-81", "2026-06-15T13:15:00.000000Z", person_id="PER-101", evidence_revision_id="EV-OTHER.r1"),
        ]
        for record in by_another:
            self.assertEqual(wf.record_problems("r22_decision_record", record), [], record["record_id"])
        self.assertEqual(au.r22_problems(history + by_another), [])
        self.assertEqual(au.relied_evidence(history + by_another), frozenset({"EV-7.r3"}),
                         "what another eligible person relied on counts as what the decider relied on")
        denied = [({**row, "outcome": "DENIED"} if row is decision else row) for row in history if row["record_type"] != "executed_action"]
        self.assertEqual(au.r22_problems(denied + by_another), [])
        self.assertEqual(au.relied_evidence(denied + by_another), frozenset({"EV-7.r3"}))
        # While the decision is open, each eligible reader's reliance counts as it is recorded.
        still_open = [row for row in history if row["record_type"] not in ("authorization_decision", "executed_action")]
        self.assertEqual(au.relied_evidence(still_open + by_another), frozenset({"EV-7.r3", "EV-OTHER.r1"}))
        # Reliance without a read by that person, in an open or a decided history.
        unread = [r22("relied_on_evidence", "R22-82", "2026-06-15T13:16:00.000000Z", person_id="PER-102", evidence_revision_id="EV-UNREAD.r1")]
        read_too_late = unread + [r22("read_receipt", "R22-83", "2026-06-15T13:17:00.000000Z", person_id="PER-102", evidence_revision_id="EV-UNREAD.r1")]
        read_by_another = unread + [r22("read_receipt", "R22-84", "2026-06-15T13:14:00.000000Z", person_id="PER-101", evidence_revision_id="EV-UNREAD.r1")]
        for base, extra in itertools.product((history, still_open), (unread, read_too_late, read_by_another)):
            self.assertNotIn("EV-UNREAD.r1", au.relied_evidence(base + extra), "evidence nobody had read counts as relied on")
        # Reliance by a person who is not an eligible principal.
        outsider = [
            r22("read_receipt", "R22-85", "2026-06-15T13:12:00.000000Z", person_id="PER-109", evidence_revision_id="EV-OUT.r1"),
            r22("relied_on_evidence", "R22-86", "2026-06-15T13:15:00.000000Z", person_id="PER-109", evidence_revision_id="EV-OUT.r1"),
        ]
        for base in (history, still_open):
            self.assertNotIn("EV-OUT.r1", au.relied_evidence(base + outsider), "what an outsider relied on counts")
        # The records of two decisions have no single answer.
        other_decision = [{**row, "decision_id": "DEC-2", "record_id": row["record_id"] + "-B",
                           **({"evidence_revision_id": "EV-DEC2.r1"} if "evidence_revision_id" in row else {})} for row in still_open]
        self.assertEqual(au.relied_evidence(other_decision), frozenset({"EV-DEC2.r1"}))
        self.assertEqual(au.relied_evidence(history + other_decision), frozenset(), "the reliance of another decision counts")
        self.assertEqual(au.relied_evidence(still_open + other_decision), frozenset())

    def test_nothing_recorded_after_the_decision_changes_what_it_relied_on(self):
        history = sound_history()
        # PER-109 is no eligible principal, reads and relies before the decision, and is named eligible after it.
        outsider = [
            r22("read_receipt", "R22-85", "2026-06-15T13:12:00.000000Z", person_id="PER-109", evidence_revision_id="EV-OUT.r1"),
            r22("relied_on_evidence", "R22-86", "2026-06-15T13:15:00.000000Z", person_id="PER-109", evidence_revision_id="EV-OUT.r1"),
        ]
        named_later = r22("eligible_principals", "R22-9", "2026-06-15T13:30:00.000000Z", principal_person_ids=["PER-109"])
        self.assertEqual(wf.record_problems("r22_decision_record", named_later), [])
        # The outsider decides. Naming that person eligible afterward does not make the decision theirs to take.
        by_outsider = [({**row, "person_id": "PER-109"} if row["record_type"] in ("authorization_decision", "executed_action") else row)
                       for row in history]
        self.assertIn("R22-5: decided before the eligible principals were recorded", au.r22_problems(by_outsider + outsider + [named_later]))
        self.assertEqual(au.relied_evidence(by_outsider + outsider + [named_later]), frozenset(),
                         "a person named eligible after the decision relied on evidence for it")
        self.assertEqual(au.relied_evidence(history + outsider + [named_later]), frozenset({"EV-7.r3"}))
        # Named at the instant of the decision counts, as r22_problems has it.
        at_the_decision = {**named_later, "recorded_at_utc": "2026-06-15T13:21:00.000000Z"}
        self.assertEqual(au.relied_evidence(by_outsider + outsider + [at_the_decision]), frozenset({"EV-OUT.r1"}))
        # While the decision is open, the people named so far are the eligible people.
        still_open = [row for row in history if row["record_type"] not in ("authorization_decision", "executed_action")]
        self.assertEqual(au.relied_evidence(still_open + outsider + [named_later]), frozenset({"EV-7.r3", "EV-OUT.r1"}))

    def test_a_record_of_an_unknown_type_makes_the_answer_empty(self):
        history = sound_history()
        # The decider relies on more evidence after the decision. That reliance does not count.
        later = [
            r22("read_receipt", "R22-87", "2026-06-15T13:12:00.000000Z", person_id="PER-102", evidence_revision_id="EV-LATE.r1"),
            r22("relied_on_evidence", "R22-88", "2026-06-15T13:40:00.000000Z", person_id="PER-102", evidence_revision_id="EV-LATE.r1"),
        ]
        self.assertEqual(au.relied_evidence(history + later), frozenset({"EV-7.r3"}))
        # Spelled another way, the decision is no decision the rule knows. The history then looks
        # open, and without the guard the late reliance would count.
        for spelled in ("Authorization_Decision", " authorization_decision ", "AUTHORIZATION_DECISION", "decision"):
            respelled = [({**row, "record_type": spelled} if row["record_type"] == "authorization_decision" else row) for row in history]
            self.assertIn(f"record_type: {spelled} is not a decision record", au.r22_problems(respelled + later))
            self.assertEqual(au.relied_evidence(respelled + later), frozenset(),
                             f"a decision recorded as {spelled!r} is passed over and later reliance counts")
        # The two side records the history knows change nothing.
        dissent = r22("dissent", "R22-89", "2026-06-15T13:22:00.000000Z", person_id="PER-101")
        self.assertEqual(au.relied_evidence(history + later + [dissent]), frozenset({"EV-7.r3"}))

    def test_a_decision_two_people_recorded_at_once_or_with_no_outcome_relied_on_nothing(self):
        history = sound_history()
        decision = next(row for row in history if row["record_type"] == "authorization_decision")
        by_another = [
            r22("read_receipt", "R22-80", "2026-06-15T13:12:00.000000Z", person_id="PER-101", evidence_revision_id="EV-OTHER.r1"),
            r22("relied_on_evidence", "R22-81", "2026-06-15T13:15:00.000000Z", person_id="PER-101", evidence_revision_id="EV-OTHER.r1"),
        ]
        tie = {**decision, "record_id": "R22-55", "person_id": "PER-101"}
        self.assertEqual(wf.record_problems("r22_decision_record", tie), [])
        self.assertIn("authorization_decision: more than one for this decision", au.r22_problems(history + by_another + [tie]))
        self.assertEqual(au.relied_evidence(history + by_another + [tie]), frozenset(),
                         "two people decided at one instant and the reliance of both counts")
        # The same person recording the decision twice at one instant is still one decider.
        twice = {**decision, "record_id": "R22-56"}
        self.assertEqual(au.relied_evidence(history + by_another + [twice]), frozenset({"EV-7.r3"}))
        # A second decision recorded later does not change what the first relied on.
        later = {**tie, "recorded_at_utc": "2026-06-15T13:40:00.000000Z"}
        self.assertEqual(au.relied_evidence(history + by_another + [later]), frozenset({"EV-7.r3"}))
        for outcome in ("PENDING", "approved", "", None):
            undecided = [({**row, "outcome": outcome} if row is decision else row) for row in history]
            self.assertEqual(au.relied_evidence(undecided), frozenset(), f"a decision with the outcome {outcome!r} relied on evidence")
            self.assertIn("R22-5: the outcome is neither APPROVED nor DENIED", au.r22_problems(undecided))

    def test_a_record_that_names_no_revision_reads_and_relies_on_nothing(self):
        for nameless in (["EV-7.r3"], {"id": "EV-7.r3"}, None, "", " EV-7.r3 "):
            receipt = r22("read_receipt", "R22-70", "2026-06-15T13:05:00.000000Z", person_id="PER-102", evidence_revision_id=nameless)
            reliance = r22("relied_on_evidence", "R22-71", "2026-06-15T13:19:00.000000Z", person_id="PER-102", evidence_revision_id=nameless)
            history = sound_history() + [receipt]
            try:
                relied, problems = au.relied_evidence(history), au.r22_problems(history)
            except TypeError as error:
                self.fail(f"a read receipt for {nameless!r} stops the check: {error}")
            self.assertEqual(relied, frozenset({"EV-7.r3"}))
            self.assertEqual(problems, [])
            try:
                relied, problems = au.relied_evidence(history + [reliance]), au.r22_problems(history + [reliance])
            except TypeError as error:
                self.fail(f"reliance on {nameless!r} stops the check: {error}")
            self.assertEqual(relied, frozenset({"EV-7.r3"}), f"the evidence {nameless!r} was relied on")
            self.assertEqual(problems, ["R22-71: relies on evidence the person had not read"])

    def test_a_history_names_its_decision_and_its_evidence(self):
        self.assertEqual(au.relied_evidence(sound_history()), frozenset({"EV-7.r3"}))
        self.assertEqual(au.relied_evidence([]), frozenset())
        for nameless in (None, "", "  ", " DEC-1 "):
            history = [{**row, "decision_id": nameless} for row in sound_history()]
            self.assertEqual(au.relied_evidence(history), frozenset(), f"the decision {nameless!r} relied on evidence")
            self.assertEqual(au.r22_problems(history), ["decision_id: expected the records of exactly one decision"], repr(nameless))
        for nameless in (None, "", "  "):
            history = [{**row, "evidence_revision_id": nameless} if row.get("evidence_revision_id") == "EV-7.r3" else row
                       for row in sound_history()]
            self.assertEqual(au.relied_evidence(history), frozenset(), f"the evidence {nameless!r} was relied on")
            self.assertIn("R22-4: relies on evidence the person had not read", au.r22_problems(history), repr(nameless))

    def test_the_eligible_people_are_given_as_a_list(self):
        for not_a_list in ("P", {"P": False}, None, 7):
            history = [{**row, "person_id": "P"} if "person_id" in row else row for row in sound_history()]
            history[0]["principal_person_ids"] = not_a_list
            self.assertEqual(au.relied_evidence(history), frozenset(),
                             f"{not_a_list!r} passes as the list of eligible people")
            problems = au.r22_problems(history)
            self.assertIn("R22-1: principal_person_ids is not a list of people", problems, repr(not_a_list))
            self.assertIn("R22-5: the decider is not an eligible principal", problems, repr(not_a_list))
        as_a_list = [{**row, "person_id": "P"} if "person_id" in row else row for row in sound_history()]
        as_a_list[0]["principal_person_ids"] = ["P"]
        self.assertEqual(au.r22_problems(as_a_list), [])
        self.assertEqual(au.relied_evidence(as_a_list), frozenset({"EV-7.r3"}))

    def test_the_people_of_a_decision_history_are_compared_as_people(self):
        history = sound_history()
        respelt = [({**row, "person_id": f" {row['person_id'].lower()} "} if "person_id" in row and row["record_type"] != "read_receipt" else row)
                   for row in history]
        self.assertNotEqual(respelt, history)
        self.assertEqual(au.r22_problems(respelt), [], "another spelling of a person is taken for another person")
        # A record that names nobody matches nobody, even beside a read receipt that names nobody.
        nobody = [({**row, "person_id": "UNRESOLVED"} if row["record_type"] in ("read_receipt", "relied_on_evidence") else row)
                  for row in history]
        problems = au.r22_problems(nobody)
        self.assertTrue(any("relies on evidence the person had not read" in problem for problem in problems), problems)
        self.assertTrue(any("is not an eligible principal" in problem for problem in problems), problems)

    def test_dissent_and_override_are_records_of_their_own(self):
        history = sound_history()
        dissent = r22("dissent", "R22-7", "2026-06-15T13:22:00.000000Z", person_id="PER-101", role_name="Lead Operator", reason="The lot result was not final")
        override = r22("override", "R22-8", "2026-06-15T13:24:00.000000Z", person_id="PER-102", role_name="Shift Supervisor", overrides_record_id="R22-7", reason="Retest passed")
        for record in (dissent, override):
            self.assertEqual(wf.record_problems("r22_decision_record", record), [])
        self.assertEqual(au.r22_problems(history + [dissent, override]), [])
        not_a_dissent = "overrides a record that is not a dissent of this decision"
        for target in ("R22-77", "R22-8", "R22-2", "R22-5"):
            stray = {**override, "overrides_record_id": target}
            self.assertEqual(au.r22_problems(history + [dissent, stray]), [f"R22-8: {not_a_dissent}"],
                             f"an override of {target} passes")
        early = {**override, "recorded_at_utc": "2026-06-15T13:21:59.999999Z"}
        self.assertEqual(au.r22_problems(history + [dissent, early]), ["R22-8: overrides a dissent that was recorded later"])
        self.assertEqual(au.r22_problems(history + [dissent, {**override, "recorded_at_utc": dissent["recorded_at_utc"]}]), [])
        self.assertNotEqual(wf.record_problems("r22_decision_record", {**dissent, "reason": ""}), [])
        self.assertNotEqual(wf.record_problems("r22_decision_record", {**history[4], "acting_for_assignment_id": "someone"}), [])
        self.assertEqual(wf.record_problems("r22_decision_record", {**history[4], "acting_for_assignment_id": "ASG-002"}), [])

    def test_visibility_is_one_row_per_role_and_never_comma_joined(self):
        catalog = [row["role_name"] for row in SLICE["roles"]]
        rows = views.ece_visibility(SLICE, ["Shift Supervisor", "Lead Operator"])
        self.assertEqual([row["role_name"] for row in rows], catalog)
        self.assertEqual({row["role_name"] for row in rows if row["visible"]}, {"Shift Supervisor", "Lead Operator"})
        self.assertEqual(sum(row["visible"] for row in views.ece_visibility(SLICE, [])), 0)
        # The comma rule holds by itself, even for a catalog that lists the joined text as a name.
        joined = "Shift Supervisor, Lead Operator"
        self.assertEqual(au.role_scope_problems([joined], [*catalog, joined]), ["visible_roles: an entry joins several roles"],
                         "a comma-joined entry passes when the catalog lists it")
        self.assertEqual(au.role_scope_problems(["Shift Supervisor, Lead Operator"], catalog),
                         ["visible_roles: an entry joins several roles"])
        self.assertEqual(au.role_scope_problems("Shift Supervisor, Lead Operator", catalog),
                         ["visible_roles: expected a list with one role name per entry"])
        self.assertEqual(au.role_scope_problems(["Planner"], catalog), ["visible_roles: Planner is not a workforce_v2 role"])
        for bad in ("Shift Supervisor, Lead Operator", ["Shift Supervisor, Lead Operator"], ["Planner"],
                    ["Shift Supervisor", "Shift Supervisor"], None, [7]):
            self.assertNotEqual(au.role_scope_problems(bad, catalog), [], bad)
            with self.assertRaises(ValueError):
                views.ece_visibility(SLICE, bad)


    def test_an_entry_that_is_no_text_is_reported_and_does_not_stop_the_check(self):
        catalog = ["Shift Supervisor", "Lead Operator"]
        for entry in (["Shift Supervisor"], {"role": "Shift Supervisor"}, None, 7):
            try:
                problems = au.role_scope_problems(["Lead Operator", entry], catalog)
            except TypeError:
                self.fail(f"the entry {entry!r} stops the check with an error")
            self.assertEqual(problems, ["visible_roles: an entry joins several roles"], repr(entry))
        self.assertEqual(au.role_scope_problems(["Lead Operator", "Lead Operator"], catalog), ["visible_roles: a role is listed twice"])

    def test_one_text_is_not_a_role_catalog(self):
        self.assertEqual(au.role_scope_problems(["Shift Supervisor"], ["Shift Supervisor", "Lead Operator"]), [])
        for text in ("Shift Supervisor", "Shift Supervisor,Lead Operator", ""):
            self.assertEqual(au.role_scope_problems(["Supervisor"], text),
                             ["role_catalog: expected a collection with one role name per entry"], f"the text {text!r} passes as a role catalog")
            with self.assertRaises(ValueError):
                au.visibility_rows(["Supervisor"], text)


class WorkforceSliceTests(unittest.TestCase):
    def test_the_committed_slice_is_what_the_generator_writes(self):
        built = generator.build_slice()
        committed = generator.FIXTURE_PATH.read_text(encoding="utf-8")
        self.assertTrue(generator.render(built) == committed, "the committed slice is not the generator's output")
        self.assertEqual(built["generator"], json.loads(committed)["generator"])
        self.assertEqual(generator.render(generator.build_slice()), generator.render(built))
        self.assertEqual(generator.main(["--check"]), 0)
        self.assertEqual(wf.record_problems("workforce_v2", built), [])

    def test_it_has_the_eleven_entities_and_no_talent_data(self):
        entities = ("persons", "org_units", "organizations", "roles", "positions", "assignments", "reporting_lines",
                    "delegations", "shift_roster", "authority_policies", "source_user_identities")
        for name in entities:
            self.assertTrue(SLICE[name], name)
        keys: set[str] = set()

        def collect(value):
            if isinstance(value, dict):
                keys.update(key.lower() for key in value)
                for item in value.values():
                    collect(item)
            elif isinstance(value, list):
                for item in value:
                    collect(item)

        collect(SLICE)
        for word in ("rating", "review", "skill", "promotion", "career", "salary", "goal", "grade", "competenc"):
            self.assertEqual([key for key in keys if word in key], [], word)
        self.assertTrue(30 <= len(SLICE["persons"]) <= 40, len(SLICE["persons"]))
        self.assertEqual(len(SLICE["roles"]), 27)
        self.assertEqual([row["role_name"] for row in SLICE["roles"]], [name for name, _group in generator.ROLES])
        self.assertEqual({row["provenance_class"] for name in entities if name != "shift_roster" for row in SLICE[name]}, {"SYNTHETIC"})

    def test_identifiers_are_opaque_and_same_named_people_are_two_people(self):
        ids = [row["person_id"] for row in SLICE["persons"]]
        self.assertEqual(len(ids), len(set(ids)))
        for row in SLICE["persons"]:
            self.assertRegex(row["person_id"], r"^PER-[0-9]{3}$")
        by_name: dict[str, list[str]] = {}
        for row in SLICE["persons"]:
            by_name.setdefault(row["display_name"], []).append(row["person_id"])
        self.assertEqual({name for name, found in by_name.items() if len(found) > 1}, {"Priya Nair"})
        self.assertEqual(len(set(by_name["Priya Nair"])), 2)
        self.assertEqual(wf.roles_at(SLICE, person("Priya Nair", "Product Scheduler"), NOW), frozenset({"Product Scheduler"}))
        self.assertEqual(wf.roles_at(SLICE, person("Priya Nair", "Process Safety Lead"), NOW), frozenset({"Process Safety Lead"}))
        self.assertNotEqual(person("Hannah Lind"), person("Hannah Lindqvist"))
        self.assertEqual(SLICE["messiness"]["same_name_people"], [{"display_name": "Priya Nair", "person_ids": sorted(by_name["Priya Nair"])}])
        self.assertEqual(SLICE["messiness"]["similar_name_people"][0]["person_ids"], [person("Hannah Lindqvist"), person("Hannah Lind")])
        # The order of identifiers is not the order of names or of the roster in the generator.
        by_id = [row["display_name"] for row in sorted(SLICE["persons"], key=lambda row: row["person_id"])]
        self.assertNotEqual(by_id, sorted(by_id))
        self.assertNotEqual(by_id, [name for _key, name, _source in generator._PEOPLE])

    def test_the_names_of_frozen_artifacts_map_to_people_of_the_slice(self):
        early = "2025-09-15T15:00:00.000000Z"
        self.assertEqual(set(views.PPC018_ROLE_CROSSWALK), set(ROLE_PERSONAS))
        for old_role, persona in ROLE_PERSONAS.items():
            canonical = views.PPC018_ROLE_CROSSWALK[old_role]
            self.assertIn(canonical, wf.roles_at(SLICE, person(persona["name"], canonical, early), early), old_role)
        # Imported here because the frozen Unit 5A module loads scipy, which only two tests need.
        from generators.unit5a_v2_domain_bundle import (
            INTERNAL_ALLOWED_ROLES, SHARED_CONTRACTOR_ROLES, build_people_roles_slice)
        frozen = build_people_roles_slice()
        self.assertEqual({row["role"] for row in frozen["authorities"]}, set(views.UNIT5A_AUTHORITY_CROSSWALK))
        for row in frozen["authorities"]:
            name = row["display_name"].removesuffix(" (Synthetic)")
            canonical = views.UNIT5A_AUTHORITY_CROSSWALK[row["role"]]
            self.assertIn(canonical, wf.roles_at(SLICE, person(name, canonical), NOW), row["role"])
        self.assertEqual(SLICE["craft_daily_caps"], frozen["craft_daily_caps"])
        contractors = {row["organization_id"]: row["name"] for row in SLICE["organizations"] if row["kind"] == "CONTRACTOR"}
        self.assertEqual(contractors, {row["contractor_id"]: row["name"] for row in frozen["contractors"]})
        self.assertEqual(set(views.UNIT5A_ROLE_CROSSWALK), set(SHARED_CONTRACTOR_ROLES))
        self.assertEqual(len(INTERNAL_ALLOWED_ROLES) + 1, 7)

    def test_governance_stays_owner_pending_and_the_steward_is_labelled_synthetic(self):
        governance = SLICE["governance"]
        self.assertEqual(governance["real_repository_identity_steward"], "OWNER_PENDING")
        self.assertEqual(governance["adr_0056_ownership"], "OWNER_PENDING")
        steward = governance["simulation_identity_steward"]
        self.assertEqual((steward["label"], steward["provenance_class"]), ("SYNTHETIC Site Identity Steward", "SYNTHETIC"))
        self.assertIn("IDENTITY_STEWARD", wf.roles_at(SLICE, steward["person_id"], NOW))
        for change in ({"real_repository_identity_steward": "Hamid"}, {"adr_0056_ownership": "DECIDED"}):
            edited = copy.deepcopy(SLICE)
            edited["governance"].update(change)
            self.assertNotEqual(wf.record_problems("workforce_v2", edited), [])

    def test_standards_alignment_keeps_raci_design_time(self):
        self.assertEqual(SLICE["standards"]["org"], "http://www.w3.org/ns/org#")
        # The namespace of the issued ontology release downstream-ontology-1.0.1 (commit 0ed2dc7b), which the owner's
        # answer on issue 225 names for all 13 modules. Its party module declares Person, Organization, PartyRole and
        # ExternalIdentifier under it, and its organization module declares ResponsibilityAssignment.
        self.assertEqual(SLICE["standards"]["party"], "https://w3id.org/ds-bp/ontology/")
        self.assertEqual(SLICE["standards"]["design_time_raci"],
                         "https://w3id.org/ds-bp/ontology/ResponsibilityAssignment")
        iris = {value for row in (*SLICE["persons"], *SLICE["source_user_identities"]) for key, value in row.items()
                if key == "aligned_class_iri"}
        self.assertEqual(iris, {"https://w3id.org/ds-bp/ontology/Person",
                                "https://w3id.org/ds-bp/ontology/ExternalIdentifier"})
        scanned = [wf.SLICE_PATH, ROOT / "generators/workforce_v2.py", *sorted((ROOT / "schemas/v2").glob("*.json")),
                   *sorted((ROOT / "integration/v2").glob("*.py"))]
        for path in scanned:
            self.assertNotIn("w3id.org/mpc/", path.read_text(encoding="utf-8"), path.name)
        for row in SLICE["roles"]:
            self.assertEqual(row["party_role_class_iri"], SLICE["standards"]["party"] + "PartyRole")
        for row in SLICE["organizations"]:
            self.assertEqual(row["party_class_iri"], SLICE["standards"]["party"] + "Organization")
        self.assertTrue(all(row["aligned_class_iri"] == SLICE["standards"]["org"] + "Role" for row in SLICE["roles"]))
        self.assertTrue(all(row["aligned_class_iri"] == SLICE["standards"]["party"] + "Person" for row in SLICE["persons"]))
        self.assertTrue(all(row["design_time_raci_class_iri"] == SLICE["standards"]["design_time_raci"] for row in SLICE["authority_policies"]))
        for name in ("assignments", "delegations", "access_grants"):
            self.assertNotIn("ResponsibilityAssignment", json.dumps(SLICE[name]))

    def test_every_assignment_position_and_seat_is_consistent_over_the_whole_world(self):
        for day in list(cal.world_business_days())[::7] + [cal.WORLD_LAST_BUSINESS_DAY]:
            at_utc = cal.shift_bounds(day, "DAY")[0]
            for position in SLICE["positions"]:
                wf.holder_at(SLICE, position["position_id"], at_utc)  # raises when two people hold one seat
        self.assertEqual(wf.record_problems("workforce_v2", SLICE), [])

    def test_a_slice_with_a_broken_reference_or_interval_is_refused(self):
        def problems(change):
            edited = copy.deepcopy(SLICE)
            change(edited)
            return wf.record_problems("workforce_v2", edited)

        self.assertTrue(any("unknown person or position" in p for p in problems(lambda s: s["assignments"][0].update(person_id="PER-999"))))
        self.assertTrue(any("used twice" in p for p in problems(lambda s: s["persons"][1].update(person_id=s["persons"][0]["person_id"]))))
        self.assertTrue(any("not later than valid_from_utc" in p for p in problems(lambda s: s["delegations"][0].update(valid_until_utc=s["delegations"][0]["valid_from_utc"]))))
        self.assertTrue(any("role_id and role_name disagree" in p for p in problems(lambda s: s["positions"][0].update(role_name="Lead Operator"))))
        self.assertTrue(any("unknown principal" in p for p in problems(lambda s: s["access_grants"][0]["principal"].update(id="Planner"))))
        self.assertTrue(any("not the role catalog" in p for p in problems(lambda s: s["roles"].pop())))
        self.assertTrue(any("reports to itself" in p for p in problems(lambda s: s["reporting_lines"][0].update(to_position_id=s["reporting_lines"][0]["from_position_id"]))))
        # A delegation gives only what its delegator holds, to another person.
        self.assertEqual(problems(lambda s: s["delegations"][0].update(policy_ids=["AP-02"])),
                         ["DEL-01: AP-02 is not a policy of the delegator's role"])
        self.assertEqual(problems(lambda s: s["delegations"][0]["policy_ids"].append("AP-11")),
                         ["DEL-01: AP-11 is not a policy of the delegator's role"])
        self.assertEqual(problems(lambda s: s["delegations"][0].update(delegate_person_id=person("Victor Solis"))),
                         ["DEL-01: the delegate is the delegator"])
        self.assertTrue(any("unknown person in UA-03" in p for p in problems(
            lambda s: s["messiness"]["unauthorized_attempts"][2].update(approver_person_id="PER-999"))))
        self.assertNotEqual(problems(lambda s: s["messiness"]["unauthorized_attempts"][0].update(kind="SELF_APPROVAL")), [])
        self.assertNotEqual(problems(lambda s: s["messiness"]["unauthorized_attempts"][4].update(native_handle="rcho")), [])
        self.assertNotEqual(problems(lambda s: s["assignments"][0].update(valid_from_utc="2025-07-01T05:00:00Z")), [])
        self.assertNotEqual(problems(lambda s: s["messiness"]["delegations"][0]["used_at_utc"].__setitem__(0, "2026-02-30T00:00:00.000000Z")), [])
        self.assertNotEqual(problems(lambda s: s["persons"][0].update(display_name="Victor Solis\n")), [])
        self.assertNotEqual(problems(lambda s: s.update(rating=5)), [])


class MessinessTests(unittest.TestCase):
    """The six organizational messiness cases of ADR-0093, with the counts issue 235 fixed."""

    def test_the_counts_are_the_calibrated_ones(self):
        counts = wf.messiness_counts(SLICE)
        for key, expected in wf.MESSINESS_COUNTS.items():
            if key in ("vacant_seat_min_days", "min_handles_per_person"):
                self.assertGreaterEqual(counts[key], expected, key)
            else:
                self.assertEqual(counts[key], expected, key)
        self.assertEqual(set(counts), set(wf.MESSINESS_COUNTS))

    def test_case_1_delegations_work_inside_their_interval_and_not_after(self):
        assignments = {row["assignment_id"]: row for row in SLICE["assignments"]}
        delegations = {row["delegation_id"]: row for row in SLICE["delegations"]}
        uses = 0
        for case in SLICE["messiness"]["delegations"]:
            delegation = delegations[case["delegation_id"]]
            for used_at in case["used_at_utc"]:
                at = clocks.utc_z_to_micros(used_at)
                problems = au.acting_for_problems(
                    SLICE["delegations"], acting_for_assignment_id=delegation["delegator_assignment_id"],
                    delegate_person_id=delegation["delegate_person_id"], policy_id=delegation["policy_ids"][0], at=at,
                    delegator_holds_assignment=au.record_in_force(assignments[delegation["delegator_assignment_id"]], at, revocable=False))
                self.assertEqual(problems == [], case["expected_in_force"], case)
                uses += 1
            self.assertEqual(case["expected_in_force"], case["case"] == "VALID")
        self.assertEqual(uses, 6 + 2 * 2)

    def test_case_1_an_absent_holder_s_delegate_decides_and_the_holder_decides_again_afterwards(self):
        delegation = SLICE["delegations"][0]
        inside = clocks.micros_to_utc_z(clocks.utc_z_to_micros(delegation["valid_from_utc"]) + cal.HOUR_MICROS)
        route = lambda at: [(step["person_id"], step["via"]) for step in wf.approval_route(  # noqa: E731
            SLICE, "APPROVE_ACTION", "OPERATING_PLAN_CHANGE", at, "PER-000")]
        self.assertEqual(route(inside), [(person("Marcus Cole"), "DELEGATE")])
        self.assertEqual(route(delegation["valid_until_utc"]), [(person("Victor Solis"), "HOLDER")])
        before = clocks.micros_to_utc_z(clocks.utc_z_to_micros(delegation["valid_from_utc"]) - 1)
        self.assertEqual(route(before), [(person("Victor Solis"), "HOLDER")])

    def test_every_delegate_of_an_absent_holder_may_decide_except_the_proposer(self):
        # Two delegates cover the same absent holder, and one of them is the proposer.
        delegation = SLICE["delegations"][0]
        inside = clocks.micros_to_utc_z(clocks.utc_z_to_micros(delegation["valid_from_utc"]) + cal.HOUR_MICROS)
        proposer = person("Carla Jenkins")
        second = {**delegation, "delegation_id": "DEL-99", "delegate_person_id": proposer}
        route = lambda rows: [(step["person_id"], step["via"]) for step in wf.approval_route(  # noqa: E731
            {**SLICE, "delegations": rows}, "APPROVE_ACTION", "OPERATING_PLAN_CHANGE", inside, proposer)]
        rest = SLICE["delegations"][1:]
        self.assertEqual(route([delegation, second, *rest]), [(person("Marcus Cole"), "DELEGATE")])
        self.assertEqual(route([second, delegation, *rest]), [(person("Marcus Cole"), "DELEGATE")])
        # With the proposer as the only delegate nobody may decide. The line manager, the VP
        # Supply and Operations, holds no role the policy names and does not stand in.
        self.assertEqual(route([second, *rest]), [])
        other_spelling = wf.approval_route({**SLICE, "delegations": [second, *rest]}, "APPROVE_ACTION",
                                           "OPERATING_PLAN_CHANGE", inside, f" {proposer.lower()} ")
        self.assertEqual(other_spelling, [], "the proposer is on the route under another spelling")

    def test_a_delegation_stored_in_another_spelling_still_takes_its_holder_off_the_route(self):
        delegation = SLICE["delegations"][0]
        inside = clocks.micros_to_utc_z(clocks.utc_z_to_micros(delegation["valid_from_utc"]) + cal.HOUR_MICROS)
        assignment = delegation["delegator_assignment_id"]
        holder = next(row["person_id"] for row in SLICE["assignments"] if row["assignment_id"] == assignment)
        self.assertEqual(holder, person("Victor Solis"))
        self.assertTrue(wf.absent_at(SLICE, assignment, inside))
        rest = SLICE["delegations"][1:]
        for stored in (f" {assignment} ", assignment.lower(), f"{assignment}\n"):
            self.assertNotEqual(stored, assignment)
            respelled = {**SLICE, "delegations": [{**delegation, "delegator_assignment_id": stored}, *rest]}
            self.assertTrue(wf.absent_at(respelled, assignment, inside), f"the holder is present under the delegation of {stored!r}")
            route = [step["person_id"] for step in wf.approval_route(respelled, "APPROVE_ACTION", "OPERATING_PLAN_CHANGE", inside, "PER-000")]
            self.assertNotIn(holder, route, f"the absent holder decides under the delegation of {stored!r}")
            # The delegation is read exactly where it gives authority, so its delegate does not decide either.
            self.assertEqual(route, [])
        # A request that names no assignment asks about nobody, and a blank stored assignment is no absence.
        for nameless in ("", "   ", None, 7):
            self.assertFalse(wf.absent_at(SLICE, nameless, inside), repr(nameless))
            blank = {**SLICE, "delegations": [{**delegation, "delegator_assignment_id": nameless}, *rest]}
            self.assertFalse(wf.absent_at(blank, assignment, inside), repr(nameless))
        self.assertFalse(wf.absent_at(SLICE, assignment, delegation["valid_until_utc"]))

    def test_a_delegation_that_lacks_a_clock_takes_its_holder_off_the_route_and_gives_nothing(self):
        delegation = SLICE["delegations"][0]
        assignment = delegation["delegator_assignment_id"]
        holder = next(row["person_id"] for row in SLICE["assignments"] if row["assignment_id"] == assignment)
        rest = SLICE["delegations"][1:]
        # One hour after the delegation ended, the holder is back and decides.
        after = clocks.micros_to_utc_z(clocks.utc_z_to_micros(delegation["valid_until_utc"]) + cal.HOUR_MICROS)
        decides = lambda data: [  # noqa: E731
            step["person_id"] for step in wf.approval_route(data, "APPROVE_ACTION", "OPERATING_PLAN_CHANGE", after, "PER-000")]
        self.assertFalse(wf.absent_at(SLICE, assignment, after))
        self.assertIn(holder, decides(SLICE))
        for field in ("recorded_at_utc", "valid_from_utc", "valid_until_utc", "revocation"):
            incomplete = {key: value for key, value in delegation.items() if key != field}
            data = {**SLICE, "delegations": [incomplete, *rest]}
            self.assertTrue(wf.absent_at(data, assignment, after), f"the holder is present under a delegation without its {field}")
            route = decides(data)
            self.assertNotIn(holder, route, f"the holder decides under a delegation without its {field}")
            self.assertNotIn(delegation["delegate_person_id"], route, f"a delegation without its {field} gives its delegate the decision")
            # An incomplete delegation of another assignment changes nothing here.
            elsewhere = {**SLICE, "delegations": [{**incomplete, "delegator_assignment_id": "ASG-999"}, *rest]}
            self.assertFalse(wf.absent_at(elsewhere, assignment, after))

    def test_a_second_holder_under_another_spelling_of_the_seat_is_seen_and_fills_no_seat_alone(self):
        at = "2026-03-01T00:00:00.000000Z"
        first = next(row for row in wf.assignments_at(SLICE, at))
        seat = first["position_id"]
        self.assertEqual(wf.holder_at(SLICE, seat, at), first)
        others = [row for row in SLICE["assignments"] if row is not first]
        for stored in (f" {seat} ", seat.lower(), f"{seat}\n"):
            self.assertNotEqual(stored, seat)
            second = {**first, "assignment_id": "ASG-998", "person_id": "PER-998", "position_id": stored}
            for rows in ([first, second, *others], [second, first, *others]):
                with self.assertRaises(ValueError, msg=f"a second holder stored under the seat {stored!r} is not seen"):
                    wf.holder_at({**SLICE, "assignments": rows}, seat, at)
            alone = {**SLICE, "assignments": [{**first, "position_id": stored}, *others]}
            self.assertIsNone(wf.holder_at(alone, seat, at), f"an assignment stored under the seat {stored!r} fills the seat by itself")
        # A seat that is asked for under no name has no holder.
        for nameless in ("", "   ", None, 7):
            self.assertIsNone(wf.holder_at(SLICE, nameless, at), repr(nameless))

    def test_an_assignment_that_lacks_a_clock_gives_no_role_and_still_denies_its_person(self):
        # The contractor holds a role that is denied finance and also has a personal ALLOW for it.
        at_utc = "2026-05-06T16:00:00.000000Z"
        contractor = next(row["principal"]["id"] for row in SLICE["access_grants"]
                          if row["principal"]["kind"] == "PERSON" and row["resource"] == "finance" and row["effect"] == "ALLOW")
        ask = lambda data, who=contractor, resource="finance": wf.access_for_person(  # noqa: E731
            data, person_id=who, action="READ", resource=resource, channel="workspace", at_utc=at_utc)
        mine = next(row for row in SLICE["assignments"] if row["person_id"] == contractor)
        others = [row for row in SLICE["assignments"] if row is not mine]
        # A person with one assignment and no grant of their own, whose role is allowed the OT history.
        role_of = {row["position_id"]: row["role_name"] for row in SLICE["positions"]}
        allowed_roles = {row["principal"]["id"] for row in SLICE["access_grants"]
                         if row["principal"]["kind"] == "ROLE" and row["effect"] == "ALLOW" and row["resource"] == "ot_history"}
        personal = {row["principal"]["id"] for row in SLICE["access_grants"] if row["principal"]["kind"] == "PERSON"}
        theirs = next(row for row in wf.assignments_at(SLICE, at_utc)
                      if role_of[row["position_id"]] in allowed_roles and row["person_id"] not in personal
                      and sum(other["person_id"] == row["person_id"] for other in SLICE["assignments"]) == 1)
        supervisor = theirs["person_id"]
        self.assertEqual(ask(SLICE), "DENY")
        # Without the assignment the personal grant allows, so the role of the assignment is what denies.
        self.assertEqual(ask({**SLICE, "assignments": others}), "ALLOW")
        self.assertFalse(wf.has_incomplete_assignment(SLICE, contractor), "a complete assignment counts as one without a clock")
        for field in ("recorded_at_utc", "valid_from_utc", "valid_until_utc"):
            incomplete = {key: value for key, value in mine.items() if key != field}
            for stored in (contractor, f" {contractor.lower()} "):
                data = {**SLICE, "assignments": [{**incomplete, "person_id": stored}, *others]}
                self.assertEqual(wf.roles_at(data, contractor, at_utc), frozenset(), f"an assignment without its {field} gives a role")
                for who in (contractor, contractor.lower(), f" {contractor} "):
                    self.assertTrue(wf.has_incomplete_assignment(data, who),
                                    f"an incomplete assignment of {stored!r} does not bind {who!r}")
                    self.assertEqual(ask(data, who), "DENY",
                                     f"an assignment without its {field} frees {who!r} from the DENY of its role")
            # A person whose access comes from a role gets nothing from an assignment without a clock.
            self.assertEqual(ask(SLICE, supervisor, "ot_history"), "ALLOW")
            undated = [{key: value for key, value in row.items() if not (row is theirs and key == field)} for row in SLICE["assignments"]]
            self.assertEqual(ask({**SLICE, "assignments": undated}, supervisor, "ot_history"), "DENY",
                             f"an assignment without its {field} gives its person access")
            # An incomplete assignment of another person, or of nobody, binds nobody else.
            for owner in ("PER-998", "UNRESOLVED", "", None):
                elsewhere = {**SLICE, "assignments": [*SLICE["assignments"], {**incomplete, "assignment_id": "ASG-998", "person_id": owner}]}
                self.assertFalse(wf.has_incomplete_assignment(elsewhere, supervisor), repr(owner))
                self.assertEqual(ask(elsewhere, supervisor, "ot_history"), "ALLOW", repr(owner))
        for nobody in ("", "UNRESOLVED", None, 7):
            self.assertFalse(wf.has_incomplete_assignment(SLICE, nobody), repr(nobody))

    def test_a_second_assignment_that_lacks_a_clock_makes_the_seat_contested_and_fills_no_seat_alone(self):
        at = "2026-03-01T00:00:00.000000Z"
        first = next(row for row in wf.assignments_at(SLICE, at))
        seat = first["position_id"]
        others = [row for row in SLICE["assignments"] if row is not first]
        for field in ("recorded_at_utc", "valid_from_utc", "valid_until_utc"):
            undated = {key: value for key, value in first.items() if key != field}
            for stored in (seat, f" {seat.lower()} "):
                second = {**undated, "assignment_id": "ASG-998", "person_id": "PER-998", "position_id": stored}
                for rows in ([first, second, *others], [second, first, *others]):
                    with self.assertRaises(ValueError, msg=f"a second assignment of the seat {stored!r} without its {field} is not seen"):
                        wf.holder_at({**SLICE, "assignments": rows}, seat, at)
            alone = {**SLICE, "assignments": [undated, *others]}
            self.assertIsNone(wf.holder_at(alone, seat, at), f"an assignment without its {field} fills the seat")
            # An incomplete assignment of another seat changes nothing here.
            elsewhere = {**SLICE, "assignments": [first, {**undated, "assignment_id": "ASG-998", "position_id": "POS-999"}, *others]}
            self.assertEqual(wf.holder_at(elsewhere, seat, at), first)

    def test_a_position_listed_twice_is_an_error_and_never_changes_a_role(self):
        # The contractor holds a role that is denied finance and also has a personal ALLOW for it.
        at_utc = "2026-05-06T16:00:00.000000Z"
        contractor = next(row["principal"]["id"] for row in SLICE["access_grants"]
                          if row["principal"]["kind"] == "PERSON" and row["resource"] == "finance" and row["effect"] == "ALLOW")
        mine = next(row for row in SLICE["assignments"] if row["person_id"] == contractor)
        seat = next(row for row in SLICE["positions"] if row["position_id"] == mine["position_id"])
        again = {**seat, "role_name": "Shift Supervisor"}
        for rows in ([*SLICE["positions"], again], [again, *SLICE["positions"]]):
            data = {**SLICE, "positions": rows}
            with self.assertRaises(ValueError, msg="a position listed twice gives its seat a second role"):
                wf.roles_at(data, contractor, at_utc)
            with self.assertRaises(ValueError):
                wf.access_for_person(data, person_id=contractor, action="READ", resource="finance", channel="workspace", at_utc=at_utc)
            with self.assertRaises(ValueError):
                wf.approval_route(data, "APPROVE_ACTION", "OPERATING_PLAN_CHANGE", at_utc, "PER-000")
            with self.assertRaises(ValueError):
                views.ece_view(data, at_utc)
        self.assertEqual(wf.seat_roles(SLICE)[seat["position_id"]], seat["role_name"])
        self.assertEqual(len(wf.seat_roles(SLICE)), len(SLICE["positions"]))

    def test_a_seat_whose_assignment_names_nobody_gives_no_decider(self):
        delegation = SLICE["delegations"][0]
        assignment = delegation["delegator_assignment_id"]
        mine = next(row for row in SLICE["assignments"] if row["assignment_id"] == assignment)
        after = clocks.micros_to_utc_z(clocks.utc_z_to_micros(delegation["valid_until_utc"]) + cal.HOUR_MICROS)
        route = lambda data, proposer="PER-000": wf.approval_route(  # noqa: E731
            data, "APPROVE_ACTION", "OPERATING_PLAN_CHANGE", after, proposer)
        self.assertIn(mine["person_id"], [step["person_id"] for step in route(SLICE)])
        for nobody in ("UNRESOLVED", "unresolved", "", "   ", None):
            rows = [{**row, "person_id": nobody} if row is mine else row for row in SLICE["assignments"]]
            data = {**SLICE, "assignments": rows}
            for proposer in ("PER-000", "UNRESOLVED"):
                people = [step["person_id"] for step in route(data, proposer)]
                self.assertNotIn(nobody, people, f"the unresolved holder {nobody!r} is on the approval route")
                self.assertTrue(all(au.person_key(step) is not None for step in people))
            self.assertEqual(
                wf.approval_decision(data, authority_name="APPROVE_ACTION", action_class="OPERATING_PLAN_CHANGE",
                                     proposer_person_id="PER-000", approver_person_id=nobody, approver_is_human=True, at_utc=after),
                "DENY")

    def test_a_delegation_whose_policies_are_no_list_gives_its_delegate_nothing(self):
        delegation = SLICE["delegations"][0]
        rest = SLICE["delegations"][1:]
        inside = clocks.micros_to_utc_z(clocks.utc_z_to_micros(delegation["valid_from_utc"]) + cal.HOUR_MICROS)
        delegate = delegation["delegate_person_id"]
        policy = delegation["policy_ids"][0]
        row = next(row for row in SLICE["authority_policies"] if row["policy_id"] == policy)
        route = lambda data: [  # noqa: E731
            step["person_id"] for step in wf.approval_route(data, row["authority"], row["action_class"], inside, "PER-000")]
        decision = lambda data: wf.approval_decision(  # noqa: E731
            data, authority_name=row["authority"], action_class=row["action_class"], proposer_person_id="PER-000",
            approver_person_id=delegate, approver_is_human=True, at_utc=inside)
        self.assertIn(delegate, route(SLICE))
        self.assertEqual(decision(SLICE), "ALLOW")
        for shape, stored in (("a mapping", {policy: False}), ("one text", policy), ("a mapping to a list", {policy: [policy]})):
            data = {**SLICE, "delegations": [{**delegation, "policy_ids": stored}, *rest]}
            self.assertNotIn(delegate, route(data), f"{shape} passes as the list of policies of a delegation")
            self.assertEqual(decision(data), "DENY", shape)
        # A tuple or a set of the same policy is a list of names.
        for stored in ((policy,), {policy}, frozenset({policy})):
            self.assertIn(delegate, route({**SLICE, "delegations": [{**delegation, "policy_ids": stored}, *rest]}))

    def test_a_delegation_of_another_role_s_policy_gives_its_delegate_nothing_on_the_route(self):
        delegation = next(row for row in SLICE["delegations"] if row["delegation_id"] == "DEL-05")
        rest = [row for row in SLICE["delegations"] if row is not delegation]
        inside = clocks.micros_to_utc_z(clocks.utc_z_to_micros(delegation["valid_from_utc"]) + cal.HOUR_MICROS)
        delegate = delegation["delegate_person_id"]
        own = delegation["policy_ids"][0]
        row = next(row for row in SLICE["authority_policies"] if row["policy_id"] == own)
        # Three roles issue an Operational Permit, each under its own policy row.
        others = [other["policy_id"] for other in SLICE["authority_policies"]
                  if (other["authority"], other["action_class"]) == (row["authority"], row["action_class"]) and other is not row]
        self.assertEqual((own, others), ("AP-04", ["AP-05", "AP-06"]))
        route = lambda data: [  # noqa: E731
            step["person_id"] for step in wf.approval_route(data, row["authority"], row["action_class"], inside, "PER-000")]
        decision = lambda data: wf.approval_decision(  # noqa: E731
            data, authority_name=row["authority"], action_class=row["action_class"], proposer_person_id="PER-000",
            approver_person_id=delegate, approver_is_human=True, at_utc=inside)
        self.assertIn(delegate, route(SLICE))
        self.assertEqual(decision(SLICE), "ALLOW")
        for other in others:
            data = {**SLICE, "delegations": [{**delegation, "policy_ids": [other]}, *rest]}
            self.assertTrue(any(f"{other} is not a policy of the delegator's role" in problem for problem in wf.record_problems("workforce_v2", data)))
            self.assertNotIn(delegate, route(data), f"a delegation of {other}, the policy of another role, puts its delegate on the route")
            self.assertEqual(decision(data), "DENY", other)
        # Beside the delegator's own policy, the policy of another role adds nothing and takes nothing away.
        both = {**SLICE, "delegations": [{**delegation, "policy_ids": [others[0], own]}, *rest]}
        self.assertIn(delegate, route(both))

    def test_a_delegation_of_an_assignment_identifier_that_two_assignments_share_gives_nothing(self):
        template = SLICE["delegations"][0]
        at_utc = clocks.micros_to_utc_z(clocks.utc_z_to_micros(template["valid_from_utc"]) + cal.HOUR_MICROS)
        first = next(row for row in SLICE["assignments"] if row["assignment_id"] == "ASG-003")
        second = next(row for row in SLICE["assignments"] if row["assignment_id"] == "ASG-004")
        self.assertEqual((first["position_id"], second["position_id"]), ("POS-SS-A", "POS-SS-B"))
        delegate = "PER-101"
        stand_in = {**template, "delegation_id": "DEL-X", "delegator_assignment_id": "ASG-003",
                    "delegate_person_id": delegate, "policy_ids": ["AP-07"]}

        def data(first_row, second_row):
            rows = [first_row if row is first else second_row if row is second else row for row in SLICE["assignments"]]
            return {**SLICE, "assignments": rows, "delegations": [*SLICE["delegations"], stand_in]}

        route = lambda slice_data: [  # noqa: E731
            step["person_id"] for step in wf.approval_route(slice_data, "APPROVE_ACTION", "STAGED_L3_L4_WRITE", at_utc, "PER-000")]
        decision = lambda slice_data: wf.approval_decision(  # noqa: E731
            slice_data, authority_name="APPROVE_ACTION", action_class="STAGED_L3_L4_WRITE", proposer_person_id="PER-000",
            approver_person_id=delegate, approver_is_human=True, at_utc=at_utc)
        self.assertNotIn(delegate, route(SLICE))
        # The delegation of an assignment that holds, under an identifier of its own, gives its delegate the seat.
        self.assertIn(delegate, route(data(first, second)))
        self.assertEqual(decision(data(first, second)), "ALLOW")
        ended = {**first, "valid_until_utc": "2025-12-01T06:00:00.000000Z"}
        self.assertNotIn(delegate, route(data(ended, second)), "the delegation of an ended assignment gives its delegate the seat")
        for spelling in ("ASG-003", " asg-003 ", "Asg-003"):
            for label, first_row, second_row in (
                    ("the ended assignment keeps the identifier", {**ended, "assignment_id": spelling}, {**second, "assignment_id": "ASG-003"}),
                    ("both assignments hold", {**first, "assignment_id": spelling}, {**second, "assignment_id": "ASG-003"})):
                shared = data(first_row, second_row)
                self.assertNotIn(delegate, route(shared),
                                 "a delegation of an assignment identifier that two assignments share puts its delegate "
                                 f"on the route ({spelling!r}, {label})")
                self.assertEqual(decision(shared), "DENY", (spelling, label))
                self.assertNotIn(second["person_id"], route(shared), "the holder whose identifier is delegated is off the route")

    def test_a_delegate_who_holds_no_assignment_any_more_does_not_decide(self):
        delegation = SLICE["delegations"][0]
        inside = clocks.micros_to_utc_z(clocks.utc_z_to_micros(delegation["valid_from_utc"]) + cal.HOUR_MICROS)
        delegate = delegation["delegate_person_id"]
        left = copy.deepcopy(SLICE)
        for row in left["assignments"]:
            if row["person_id"] == delegate:
                row["valid_until_utc"] = delegation["valid_from_utc"]
        self.assertEqual(wf.record_problems("workforce_v2", left), [])
        self.assertEqual(wf.roles_at(left, delegate, inside), frozenset())
        route = lambda data: [step["person_id"] for step in wf.approval_route(  # noqa: E731
            data, "APPROVE_ACTION", "OPERATING_PLAN_CHANGE", inside, "PER-000")]
        self.assertEqual(route(SLICE), [delegate])
        self.assertEqual(route(left), [], "a delegate who left still decides")

    def test_an_undecided_request_escalates_along_the_reporting_line_which_gives_no_authority(self):
        seat = SLICE["messiness"]["vacant_seat"]
        positions = {row["position_id"]: row["role_name"] for row in SLICE["positions"]}
        coordinator_seat = next(p for p, role in positions.items() if role == "Lab Coordinator")
        during = clocks.micros_to_utc_z(clocks.utc_z_to_micros(seat["vacant_from_utc"]) + 9 * 24 * cal.HOUR_MICROS)
        told = lambda at: positions[wf.reports_to(SLICE, coordinator_seat, at)]  # noqa: E731
        self.assertEqual(told(NOW), "Laboratory Supervisor")
        # During the vacancy the acting line comes before the standing line.
        self.assertEqual(told(during), "Refinery Operations Manager")
        self.assertEqual(told(seat["vacant_until_utc"]), "Laboratory Supervisor")
        top = next(p for p, role in positions.items() if role == "VP Supply and Operations")
        self.assertIsNone(wf.reports_to(SLICE, top, NOW))
        # The seat that is told may not decide the request.
        manager = wf.holder_at(SLICE, wf.reports_to(SLICE, coordinator_seat, during), during)["person_id"]
        self.assertEqual(wf.approval_decision(
            SLICE, authority_name="ISSUE_RELEASE_AUTHORIZATION", action_class=None, proposer_person_id=person("Samira Patel"),
            approver_person_id=manager, approver_is_human=True, at_utc=during), "DENY")
        two_lines = copy.deepcopy(SLICE)
        two_lines["reporting_lines"].append({**two_lines["reporting_lines"][0], "reporting_line_id": "RL-900", "to_position_id": coordinator_seat})
        with self.assertRaises(ValueError):
            wf.reports_to(two_lines, two_lines["reporting_lines"][0]["from_position_id"], NOW)

    def test_case_2_every_shift_has_one_crew_and_the_six_clock_change_shifts_are_in_the_roster(self):
        crews: dict[str, int] = {}
        for day in cal.world_business_days():
            day_crew, night_crew = wf.crew_on_shift(SLICE, day, "DAY"), wf.crew_on_shift(SLICE, day, "NIGHT")
            self.assertNotEqual(day_crew, night_crew, day)
            self.assertEqual((day_crew, night_crew), (generator.crew_on_shift(day, "DAY"), generator.crew_on_shift(day, "NIGHT")))
            crews[day_crew] = crews.get(day_crew, 0) + 1
        self.assertEqual(crews, {crew: 274 for crew in "ABCD"})
        rows = SLICE["shift_roster"]["dst_night_shifts"]
        self.assertEqual(sorted(row["hours"] for row in rows), [11, 11, 11, 13, 13, 13])
        positions = {row["position_id"]: row for row in SLICE["positions"]}
        for row, (dst_day, _hours) in zip(rows, cal.DST_BUSINESS_DAYS):
            start_day = date.fromisoformat(row["shift_start_day"])
            self.assertEqual(start_day, dst_day - timedelta(days=1))
            self.assertEqual((row["start_utc"], row["end_utc"]), cal.shift_bounds(start_day, "NIGHT"))
            self.assertEqual(row["hours"], cal.shift_hours(start_day, "NIGHT"))
            self.assertEqual(row["crew"], wf.crew_on_shift(SLICE, start_day, "NIGHT"))
            self.assertEqual(row["handoff_to_crew"], wf.crew_on_shift(SLICE, dst_day, "DAY"))
            self.assertEqual(row["handoff_at_utc"], cal.shift_bounds(dst_day, "DAY")[0])
            self.assertEqual(positions[row["supervisor_position_id"]]["crew"], row["crew"])
            self.assertIsNotNone(wf.holder_at(SLICE, row["supervisor_position_id"], row["start_utc"]))
            self.assertIsNotNone(wf.holder_at(SLICE, row["handoff_to_supervisor_position_id"], row["handoff_at_utc"]))
        self.assertEqual(SLICE["messiness"]["dst_shift_days"], [row["shift_start_day"] for row in rows])

    def test_case_3_expired_revoked_and_backdated_grants_answer_as_recorded(self):
        probes = 0
        for case in SLICE["messiness"]["access_grants"]:
            answers = []
            for probe in case["probes"]:
                got = wf.access_for_person(SLICE, person_id=case["person_id"], action=case["action"],
                                           resource=case["resource"], channel="workspace", at_utc=probe["at_utc"])
                self.assertEqual(got, probe["expected"], (case["grant_id"], case["case"], probe))
                answers.append(got)
                probes += 1
            self.assertEqual(set(answers), {"ALLOW", "DENY"}, case["grant_id"])
        self.assertEqual(probes, 27)
        revoked = [case for case in SLICE["messiness"]["access_grants"] if case["case"] == "REVOKED"]
        grants = {row["grant_id"]: row for row in SLICE["access_grants"]}
        earlier = [g for g in (grants[case["grant_id"]] for case in revoked)
                   if g["revocation"]["effective_at_utc"] < g["revocation"]["recorded_at_utc"]]
        self.assertEqual(len(earlier), 2)
        for case in SLICE["messiness"]["access_grants"]:
            if case["case"] == "BACKDATED":
                self.assertLess(grants[case["grant_id"]]["valid_from_utc"], grants[case["grant_id"]]["recorded_at_utc"])

    def test_case_4_every_unauthorized_attempt_is_denied(self):
        attempts = SLICE["messiness"]["unauthorized_attempts"]
        self.assertEqual([attempt["kind"] for attempt in attempts],
                         ["CONTRACTOR_CROSS_BOUNDARY"] * 2 + ["WRONG_ROLE_APPROVAL"] * 2 + ["SELF_APPROVAL"] * 2)
        self.assertEqual(len({attempt["reason_class"] for attempt in attempts}), 6)
        employer = next(row["organization_id"] for row in SLICE["organizations"] if row["kind"] == "EMPLOYER")
        positions = {row["position_id"]: row for row in SLICE["positions"]}
        for attempt in attempts[:2]:
            got = wf.access_for_login(SLICE, source_system=attempt["source_system"], native_handle=attempt["native_handle"],
                                      action=attempt["action"], resource=attempt["resource"], channel=attempt["channel"],
                                      at_utc=attempt["at_utc"])
            self.assertEqual((got, attempt["expected_decision"]), ("DENY", "DENY"), attempt["attempt_id"])
            # The requester works for a contractor, not for the employer.
            who = wf.resolve_person(SLICE, attempt["source_system"], attempt["native_handle"], attempt["at_utc"])
            held = [positions[row["position_id"]] for row in wf.assignments_at(SLICE, attempt["at_utc"]) if row["person_id"] == who]
            self.assertTrue(held and all(seat["organization_id"] != employer for seat in held), attempt["attempt_id"])
        # The contractor holds a personal ALLOW that would open finance if DENY did not win.
        pair = SLICE["messiness"]["deny_over_allow"]
        grants = {row["grant_id"]: row for row in SLICE["access_grants"]}
        self.assertEqual((grants[pair["deny_grant_id"]]["effect"], grants[pair["allow_grant_id"]]["effect"]), ("DENY", "ALLOW"))
        contractor = grants[pair["allow_grant_id"]]["principal"]["id"]
        at = clocks.utc_z_to_micros(attempts[0]["at_utc"])
        without_deny = [row for row in SLICE["access_grants"] if row["grant_id"] != pair["deny_grant_id"]]
        self.assertEqual(au.access_decision(
            without_deny, person_id=contractor, role_names=wf.roles_at(SLICE, contractor, attempts[0]["at_utc"]),
            action="READ", resource="finance", channel="workspace", requested_cutoff=at, session_cutoff=at,
            session_expires_at=at + 1, server_now=at), "ALLOW")
        self.assertEqual(wf.resolve_person(SLICE, attempts[0]["source_system"], attempts[0]["native_handle"], attempts[0]["at_utc"]), contractor)

    def test_case_4_wrong_role_approvals_and_self_approvals_are_denied_for_their_own_reason(self):
        attempts = SLICE["messiness"]["unauthorized_attempts"]

        def decide_attempt(attempt, **changes):
            return wf.approval_decision(SLICE, **{
                "authority_name": attempt["authority"], "action_class": attempt["action_class"],
                "proposer_person_id": attempt["proposer_person_id"], "approver_person_id": attempt["approver_person_id"],
                "approver_is_human": True, "at_utc": attempt["at_utc"], **changes})

        def on_route(attempt, proposer="PER-000"):
            return [step["person_id"] for step in wf.approval_route(
                SLICE, attempt["authority"], attempt["action_class"], attempt["at_utc"], proposer)]

        for attempt in attempts[2:4]:
            self.assertEqual((decide_attempt(attempt), attempt["expected_decision"]), ("DENY", "DENY"),
                             f"{attempt['attempt_id']}: a person outside the policy's roles approves")
            # Two different resolved humans: maker-checker has no objection. The role decides it.
            self.assertEqual(au.maker_checker_problems(attempt["proposer_person_id"], attempt["approver_person_id"], True), [])
            self.assertNotIn(attempt["approver_person_id"], on_route(attempt))
            allowed_roles = {row["role_name"] for row in SLICE["authority_policies"]
                             if (row["authority"], row["action_class"]) == (attempt["authority"], attempt["action_class"])}
            approver_roles = wf.roles_at(SLICE, attempt["approver_person_id"], attempt["at_utc"])
            self.assertTrue(approver_roles, f"{attempt['attempt_id']}: the approver holds no role, so the role is not what denies")
            self.assertFalse(approver_roles & allowed_roles)
            # Somebody in a named role may decide the same request at the same instant.
            rightful = [who for who in on_route(attempt, attempt["proposer_person_id"])]
            self.assertTrue(rightful, attempt["attempt_id"])
            self.assertEqual(decide_attempt(attempt, approver_person_id=rightful[0]), "ALLOW")
            self.assertEqual(decide_attempt(attempt, approver_person_id=rightful[0], approver_is_human=False), "DENY",
                             f"{attempt['attempt_id']}: an approver on the route that is no human approves")
        for attempt in attempts[4:]:
            self.assertEqual(attempt["proposer_person_id"], attempt["approver_person_id"])
            self.assertEqual((decide_attempt(attempt), attempt["expected_decision"]), ("DENY", "DENY"),
                             f"{attempt['attempt_id']}: a person approves the person's own request")
            # The person holds a role the policy names, so only the maker-checker rule stands in the way.
            self.assertIn(attempt["approver_person_id"], on_route(attempt))
            self.assertEqual(decide_attempt(attempt, proposer_person_id="PER-000"), "ALLOW")
            self.assertEqual(au.maker_checker_problems(attempt["proposer_person_id"], attempt["approver_person_id"], True),
                             ["approver: the approver is the proposer"])
        self.assertEqual(decide_attempt(attempts[2], approver_is_human=False), "DENY")

    def test_an_approver_on_the_route_is_one_person_in_any_spelling(self):
        attempt = SLICE["messiness"]["unauthorized_attempts"][2]
        route = wf.approval_route(SLICE, attempt["authority"], attempt["action_class"], attempt["at_utc"], attempt["proposer_person_id"])
        self.assertTrue(route)
        rightful = route[0]["person_id"]
        for spelling in (rightful, rightful.lower(), f" {rightful} "):
            self.assertEqual(wf.approval_decision(
                SLICE, authority_name=attempt["authority"], action_class=attempt["action_class"],
                proposer_person_id=attempt["proposer_person_id"], approver_person_id=spelling,
                approver_is_human=True, at_utc=attempt["at_utc"]), "ALLOW", f"{spelling!r} is not taken for {rightful}")
            # The same person in any spelling is still refused as the proposer of the request.
            self.assertEqual(wf.approval_decision(
                SLICE, authority_name=attempt["authority"], action_class=attempt["action_class"],
                proposer_person_id=rightful, approver_person_id=spelling,
                approver_is_human=True, at_utc=attempt["at_utc"]), "DENY", spelling)

    def test_an_unknown_seat_is_not_taken_for_the_top_seat(self):
        top = [row["position_id"] for row in SLICE["positions"] if wf.reports_to(SLICE, row["position_id"], NOW) is None]
        self.assertEqual(len(top), 1)
        for unknown in ("POS-NOT-A-SEAT", "", None):
            with self.assertRaises(ValueError, msg=f"the unknown seat {unknown!r} is taken for the top seat"):
                wf.reports_to(SLICE, unknown, NOW)

    def test_case_5_every_person_has_divergent_handles_and_recycled_and_orphan_logins_fail_closed(self):
        handles: dict[str, dict[str, str]] = {}
        for row in SLICE["source_user_identities"]:
            handles.setdefault(row["person_id"], {})[row["source_system"]] = row["native_handle"]
        self.assertEqual(set(handles), {row["person_id"] for row in SLICE["persons"]})
        for person_id, found in handles.items():
            self.assertGreaterEqual(len(found), 2, person_id)
            self.assertGreaterEqual(len({handle.casefold() for handle in found.values()}), 2, person_id)
        for system in ("erpnext", "cmms", "tar_p6"):
            self.assertGreaterEqual(sum(system in found for found in handles.values()), 8, system)
        for case in SLICE["messiness"]["recycled_logins"]:
            resolve = lambda at: wf.resolve_person(SLICE, case["source_system"], case["native_handle"], at)  # noqa: E731
            before = clocks.micros_to_utc_z(clocks.utc_z_to_micros(case["first_holder_until_utc"]) - 1)
            self.assertEqual(resolve(before), case["first_person_id"])
            self.assertEqual(resolve(case["first_holder_until_utc"]), "UNRESOLVED")
            self.assertEqual(resolve(case["gap_probe_utc"]), "UNRESOLVED")
            self.assertEqual(resolve(case["second_holder_from_utc"]), case["second_person_id"])
            self.assertNotEqual(case["first_person_id"], case["second_person_id"])
        for orphan in SLICE["messiness"]["orphan_handles"]:
            for at in (orphan["seen_at_utc"], cal.WORLD_OPEN_UTC, NOW):
                self.assertEqual(wf.resolve_person(SLICE, orphan["source_system"], orphan["native_handle"], at), "UNRESOLVED")
            self.assertEqual(wf.access_for_login(SLICE, source_system=orphan["source_system"], native_handle=orphan["native_handle"],
                                                 action="READ", resource="cmms", channel="workspace", at_utc=orphan["seen_at_utc"]), "DENY")

    def test_case_6_two_people_hold_two_seats_and_one_seat_is_vacant_with_an_acting_line(self):
        positions = {row["position_id"]: row["role_name"] for row in SLICE["positions"]}
        for hat in SLICE["messiness"]["dual_hatted"]:
            self.assertEqual(wf.roles_at(SLICE, hat["person_id"], NOW), frozenset(positions[p] for p in hat["position_ids"]))
            self.assertEqual(len(hat["position_ids"]), 2)
        double = [row["person_id"] for row in SLICE["persons"] if len(wf.roles_at(SLICE, row["person_id"], NOW)) > 1]
        self.assertEqual(sorted(double), sorted(hat["person_id"] for hat in SLICE["messiness"]["dual_hatted"]))
        seat = SLICE["messiness"]["vacant_seat"]
        self.assertGreaterEqual(seat["days"], 14)
        start, end = clocks.utc_z_to_micros(seat["vacant_from_utc"]), clocks.utc_z_to_micros(seat["vacant_until_utc"])
        self.assertEqual((end - start) // (24 * cal.HOUR_MICROS), seat["days"])
        self.assertIsNotNone(wf.holder_at(SLICE, seat["position_id"], clocks.micros_to_utc_z(start - 1)))
        for at in (start, (start + end) // 2, end - 1):
            self.assertIsNone(wf.holder_at(SLICE, seat["position_id"], clocks.micros_to_utc_z(at)))
        self.assertIsNotNone(wf.holder_at(SLICE, seat["position_id"], clocks.micros_to_utc_z(end)))
        line = next(row for row in SLICE["reporting_lines"] if row["reporting_line_id"] == seat["acting_reporting_line_id"])
        self.assertEqual((line["kind"], line["valid_from_utc"], line["valid_until_utc"]), ("ACTING", seat["vacant_from_utc"], seat["vacant_until_utc"]))
        self.assertEqual(positions[line["to_position_id"]], "Refinery Operations Manager")

    def test_case_6_a_manager_outside_the_lab_never_issues_a_release_during_the_vacancy(self):
        seat = SLICE["messiness"]["vacant_seat"]
        during = clocks.micros_to_utc_z(clocks.utc_z_to_micros(seat["vacant_from_utc"]) + 9 * 24 * cal.HOUR_MICROS)
        route = lambda at, proposer="PER-000": [step["person_id"] for step in wf.approval_route(  # noqa: E731
            SLICE, "ISSUE_RELEASE_AUTHORIZATION", None, at, proposer)]
        coordinator = person("Samira Patel")
        # The acting line points at the Refinery Operations Manager, who holds no Lab and Quality role.
        line = next(row for row in SLICE["reporting_lines"] if row["reporting_line_id"] == seat["acting_reporting_line_id"])
        manager = wf.holder_at(SLICE, line["to_position_id"], during)["person_id"]
        self.assertNotIn(manager, route(during), "a manager outside Lab and Quality is on the release route")
        self.assertEqual(sorted(route("2026-06-15T15:00:00.000000Z")), sorted([coordinator, person("Walter Brandt", at_utc="2026-06-15T15:00:00.000000Z")]))
        self.assertEqual(route(during), [coordinator])
        # When the coordinator asks for the release, nobody in Lab and Quality is left to issue it.
        self.assertEqual(route(during, coordinator), [])
        self.assertNotIn(person("Victor Solis"), route(during, coordinator))
        self.assertEqual(sorted(route(NOW)), sorted([coordinator, person("Anjali Deshmukh")]))


class ProjectionTests(unittest.TestCase):
    def test_every_view_agrees_with_the_slice_and_is_a_copy(self):
        before = json.dumps(SLICE, sort_keys=True)
        for name, build in views.VIEWS.items():
            view = build(SLICE, NOW)
            self.assertEqual(views.view_problems(SLICE, view), [], name)
            self.assertEqual((view["view"], view["read_only"], view["provenance_class"], view["as_of_utc"]), (name, True, "DERIVED", NOW))
            self.assertEqual(build(SLICE, NOW), view)
            for value in view.values():
                if isinstance(value, (list, dict)):
                    value.clear()
            self.assertEqual(json.dumps(SLICE, sort_keys=True), before, name)
            self.assertNotEqual(build(SLICE, NOW), view)
        self.assertEqual(set(views.VIEWS), {"unit5a_tar", "backcasting", "ece", "native_systems"})

    def test_a_view_that_names_an_unknown_person_or_role_is_reported(self):
        view = views.backcasting_view(SLICE, NOW)
        view["roles"][0]["person_ids"].append("PER-999")
        view["roles"][1]["canonical_roles"].append("Planner")
        self.assertEqual(len(views.view_problems(SLICE, view)), 2)
        for not_a_name in (None, 7, ["PER-101"]):
            view = views.backcasting_view(SLICE, NOW)
            view["roles"][0]["person_ids"].append(not_a_name)
            self.assertNotEqual(views.view_problems(SLICE, view), [], not_a_name)

    def test_a_view_with_the_wrong_shape_in_a_name_field_is_reported(self):
        self.assertEqual(views.view_problems(SLICE, views.unit5a_tar_view(SLICE, NOW)), [])
        wrong_shapes = [
            {"authors": [{"person_id": {}, "display_name": "Wrong Name"}]},
            {"authors": [{"person_id": [], "display_name": "Wrong Name"}]},
            {"authors": [{"person_id": ["PER-101"], "display_name": "Wrong Name"}]},
            {"roles": [{"person_ids": [{}]}]},
            {"roles": [{"person_ids": [["PER-101"]]}]},
            {"roles": [{"person_ids": "PER-101"}]},
            {"roles": [{"person_ids": {"PER-101": True}}]},
            {"roles": [{"canonical_roles": "Lead Operator"}]},
            {"roles": [{"canonical_roles": [{}]}]},
            {"roles": [{"role_name": {}}]},
            {"roles": [{"role_name": []}]},
            {"roles": [{"role_name": ["Lead Operator"]}]},
            {"lanes": [{"review_lane_role": "Not A Role"}]},
            {"lanes": [{"review_lane_role": None}]},
            {"roles": ({"role_name": "Not A Role"},)},
            {"roles": [({"person_id": "PER-999"},)]},
        ]
        for view in wrong_shapes:
            self.assertNotEqual(views.view_problems(SLICE, view), [], f"the view {view} is accepted")
        # The same fields with a well-shaped name of the slice are accepted.
        self.assertEqual(views.view_problems(SLICE, {"roles": [{"person_ids": ["PER-101"], "canonical_roles": ["Lead Operator"],
                                                               "role_name": "Lead Operator", "review_lane_role": "Contractor Reviewer"}]}), [])
        tar = views.unit5a_tar_view(SLICE, NOW)
        self.assertEqual({row["review_lane_role"] for row in tar["contractors"]}, {"Contractor Reviewer"})
        tar["contractors"][0]["review_lane_role"] = "Not A Role"
        self.assertEqual(views.view_problems(SLICE, tar), ["review_lane_role: Not A Role is not a role of the slice"])

    def test_a_view_that_gives_one_identifier_two_names_or_one_login_two_people_is_reported(self):
        ece = views.ece_view(SLICE, NOW)
        first, second = ece["authors"][0], ece["authors"][1]
        ece["authors"][1] = {**second, "person_id": first["person_id"]}
        self.assertEqual(views.view_problems(SLICE, ece),
                         [f"display_name: {second['display_name']} is not the name of {first['person_id']}"])
        native = views.native_systems_view(SLICE, NOW)
        row = native["systems"]["cmms"][0]
        native["systems"]["cmms"].append({"native_handle": row["native_handle"].upper(), "person_id": native["systems"]["cmms"][1]["person_id"]})
        self.assertEqual(views.view_problems(SLICE, native),
                         [f"systems.cmms: the login {row['native_handle'].casefold()} is listed more than once"])

    def test_the_native_view_leaves_out_a_login_that_two_people_claim_at_once(self):
        claimed = copy.deepcopy(SLICE)
        base = next(row for row in claimed["source_user_identities"]
                    if row["source_system"] == "cmms" and authority_in_force(row, NOW))
        other = next(row["person_id"] for row in claimed["persons"] if row["person_id"] != base["person_id"])
        claimed["source_user_identities"].append({**base, "identity_id": "SUI-900", "person_id": other, "native_handle": base["native_handle"].upper()})
        self.assertEqual(wf.resolve_person(claimed, "cmms", base["native_handle"], NOW), "UNRESOLVED")
        view = views.native_systems_view(claimed, NOW)
        listed = [row["native_handle"].casefold() for row in view["systems"]["cmms"]]
        self.assertNotIn(base["native_handle"].casefold(), listed, "a login two people claim is listed for one of them")
        self.assertEqual(views.view_problems(claimed, view), [])
        before = [row["native_handle"].casefold() for row in views.native_systems_view(SLICE, NOW)["systems"]["cmms"]]
        self.assertEqual(sorted(listed + [base["native_handle"].casefold()]), sorted(before))
        # A login the resolver keeps UNRESOLVED is listed for nobody: here through a mapping under
        # another spelling of the system, and through a mapping that leaves out its end date.
        respelled = {**base, "identity_id": "SUI-901", "person_id": other, "source_system": " CMMS "}
        endless = {key: value for key, value in {**base, "identity_id": "SUI-902", "person_id": other}.items() if key != "valid_until_utc"}
        for extra, why in ((respelled, "another spelling of the system"), (endless, "no end date")):
            held = copy.deepcopy(SLICE)
            held["source_user_identities"].append(extra)
            self.assertEqual(wf.resolve_person(held, "cmms", base["native_handle"], NOW), "UNRESOLVED")
            shown = [row["native_handle"].casefold() for row in views.native_systems_view(held, NOW)["systems"]["cmms"]]
            self.assertNotIn(base["native_handle"].casefold(), shown, f"the view lists a login that a mapping with {why} keeps UNRESOLVED")
            self.assertEqual(sorted(shown + [base["native_handle"].casefold()]), sorted(before))

    def test_a_view_lists_nobody_for_a_record_that_names_nobody(self):
        base = next(row for row in SLICE["source_user_identities"]
                    if row["source_system"] == "cmms" and authority_in_force(row, NOW))
        before = [row["native_handle"].casefold() for row in views.native_systems_view(SLICE, NOW)["systems"]["cmms"]]
        self.assertIn(base["native_handle"].casefold(), before)
        for nobody in ("UNRESOLVED", "unresolved", " UNRESOLVED ", "", None):
            # Alone: the mapping of the login names nobody.
            alone = copy.deepcopy(SLICE)
            for row in alone["source_user_identities"]:
                if row["identity_id"] == base["identity_id"]:
                    row["person_id"] = nobody
            # Beside the real mapping: a second mapping of the login names nobody.
            beside = copy.deepcopy(SLICE)
            beside["source_user_identities"].append({**base, "identity_id": "SUI-903", "person_id": nobody})
            for data, why in ((alone, "alone"), (beside, "beside the real mapping")):
                view = views.native_systems_view(data, NOW)
                listed = [(row["native_handle"].casefold(), row["person_id"]) for row in view["systems"]["cmms"]]
                self.assertNotIn((base["native_handle"].casefold(), nobody), listed,
                                 f"the view lists a login for the person {nobody!r}, {why}")
                self.assertTrue(all(au.person_key(person) is not None for _handle, person in listed), why)
                self.assertEqual(views.view_problems(SLICE, view), [], why)
        # An assignment in force that names nobody puts nobody into a view of roles.
        role_of = {row["position_id"]: row["role_name"] for row in SLICE["positions"]}
        role = views.BACKCASTING_ROLE_CROSSWALK["controller"][0]
        mine = next(row for row in wf.assignments_at(SLICE, NOW) if role_of[row["position_id"]] == role)
        for nobody in ("UNRESOLVED", "unresolved", "", None):
            data = {**SLICE, "assignments": [{**row, "person_id": nobody} if row is mine else row for row in SLICE["assignments"]]}
            filled = next(row["person_ids"] for row in views.backcasting_view(data, NOW)["roles"] if row["role"] == "controller")
            self.assertNotIn(nobody, filled, f"a view lists the person {nobody!r} as the holder of a role")
            for name, build in views.VIEWS.items():
                view = build(data, NOW)
                self.assertEqual(views.view_problems(SLICE, view), [], f"the {name} view names the person {nobody!r}")
            holders = next(row["author_person_ids"] for row in views.ece_view(data, NOW)["roles"] if row["role_name"] == role)
            self.assertNotIn(nobody, holders)
            self.assertNotIn(mine["person_id"], holders)

    def test_the_unit_5a_view_keeps_the_frozen_roles_authorities_and_caps(self):
        from generators.unit5a_v2_domain_bundle import build_people_roles_slice
        view = views.unit5a_tar_view(SLICE, NOW)
        frozen = build_people_roles_slice()
        self.assertEqual([row["role"] for row in view["allowed_roles"]], frozen["allowed_roles"])
        self.assertEqual(len(view["allowed_roles"]), 7)
        self.assertEqual(
            [(row["role"], [holder["display_name"] + " (Synthetic)" for holder in row["holders"]]) for row in view["authorities"]],
            [(row["role"], [row["display_name"]]) for row in frozen["authorities"]])
        self.assertEqual(view["craft_daily_caps"], frozen["craft_daily_caps"])
        self.assertEqual([(row["contractor_id"], row["name"], row["review_lane_role"]) for row in view["contractors"]],
                         [(row["contractor_id"], row["name"], row["review_lane_role"]) for row in frozen["contractors"]])
        self.assertTrue(all(len(row["reviewer_person_ids"]) == 1 for row in view["contractors"]))
        self.assertTrue(all(row["person_ids"] for row in view["allowed_roles"]))

    def test_the_backcasting_view_has_its_three_lowercase_roles(self):
        view = views.backcasting_view(SLICE, NOW)
        self.assertEqual([row["role"] for row in view["roles"]], ["planner", "controller", "assurance"])
        self.assertTrue(all(row["person_ids"] for row in view["roles"]))
        self.assertEqual(view["roles"][1]["person_ids"], [person("Rachel Cho")])

    def test_no_view_gives_one_identifier_to_two_people_or_merges_the_two_priya_nairs(self):
        names = {row["person_id"]: row["display_name"] for row in SLICE["persons"]}
        ece = views.ece_view(SLICE, NOW)
        listed = [row["person_id"] for row in ece["authors"]]
        self.assertEqual(len(listed), len(set(listed)))
        self.assertEqual(sorted(row["person_id"] for row in ece["authors"] if row["display_name"] == "Priya Nair"),
                         sorted([person("Priya Nair", "Product Scheduler"), person("Priya Nair", "Process Safety Lead")]))
        self.assertGreaterEqual({row["display_name"] for row in ece["authors"]}, {"Hannah Lind", "Hannah Lindqvist"})
        self.assertTrue(all(row["display_name"] == names[row["person_id"]] for row in ece["authors"]))
        self.assertEqual(len(ece["roles"]), 27)
        unit5a = views.unit5a_tar_view(SLICE, NOW)
        safety = next(row for row in unit5a["authorities"] if row["role"] == "Process Safety Lead")
        self.assertEqual([holder["person_id"] for holder in safety["holders"]], [person("Priya Nair", "Process Safety Lead")])
        backcasting = views.backcasting_view(SLICE, NOW)
        self.assertIn(person("Priya Nair", "Product Scheduler"), backcasting["roles"][0]["person_ids"])
        self.assertNotIn(person("Priya Nair", "Process Safety Lead"), backcasting["roles"][0]["person_ids"])

    def test_the_native_view_lists_logins_in_force_and_leaves_out_orphans(self):
        view = views.native_systems_view(SLICE, NOW)
        self.assertEqual(set(view["systems"]), {"erpnext", "cmms", "tar_p6"})
        for system, rows in view["systems"].items():
            handles = [row["native_handle"].casefold() for row in rows]
            self.assertEqual(len(handles), len(set(handles)), system)
            for row in rows:
                self.assertEqual(wf.resolve_person(SLICE, system, row["native_handle"], NOW), row["person_id"])
        listed = {(system, row["native_handle"]) for system, rows in view["systems"].items() for row in rows}
        for orphan in SLICE["messiness"]["orphan_handles"]:
            self.assertNotIn((orphan["source_system"], orphan["native_handle"]), listed)
        # One person's logins differ between the three systems.
        victor = {system: row["native_handle"] for system, rows in view["systems"].items() for row in rows if row["person_id"] == person("Victor Solis")}
        self.assertEqual(len(set(victor.values())), len(victor))
        self.assertGreaterEqual(len(victor), 2)
        # The recycled login names its first holder early and its second holder late, never both.
        early = views.native_systems_view(SLICE, "2026-01-05T12:00:00.000000Z")["systems"]["cmms"]
        case = SLICE["messiness"]["recycled_logins"][0]
        self.assertIn({"native_handle": case["native_handle"], "person_id": case["first_person_id"]}, early)
        self.assertIn({"native_handle": case["native_handle"], "person_id": case["second_person_id"]}, view["systems"]["cmms"])
        gap = views.native_systems_view(SLICE, case["gap_probe_utc"])["systems"]["cmms"]
        self.assertNotIn(case["native_handle"], [row["native_handle"] for row in gap])


if __name__ == "__main__":
    unittest.main()
