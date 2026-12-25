"""PO-09. The next transition depends on the whole committed cut."""

import copy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import math
import subprocess
import sys
import unittest
from unittest.mock import patch

from generators import equations as eq
from scripts.verification_report import TIMEOUT_EXIT
from verification.quint import po09_trace
from generators.world_kernel import (
    EVENT_ORDER_PRIORITY,
    RefineryWorldKernel,
    TankState,
    WorldEvent,
    WorldState,
    paired_rng,
)

T0 = datetime(2026, 6, 15, 8, tzinfo=timezone.utc)
MINUTE = timedelta(minutes=1)


def feed(event_id="feed", at=T0 + MINUTE, value=32000.0):
    return WorldEvent(event_id, at, "HCU_FEED_SETPOINT", {"requested_feed_bbl_per_day": value})


def world():
    state = WorldState("world-v1.0.0", "parent", 42, T0)
    state.tanks["A"] = TankState("A", 0, 5000, 0.88, 500.0, inflow_kg_s=0.125)
    return RefineryWorldKernel(state, step_seconds=30)


def active():
    kernel = world()
    kernel.schedule_event(WorldEvent("cap", T0, "HCU_COMPRESSOR_DERATE", {"compressor_circ_fraction": 0.75}))
    kernel.schedule_event(feed())
    kernel.advance_to(T0)
    return kernel


class TestCheckpointRecovery(unittest.TestCase):
    def test_a_simulation_that_reaches_its_time_limit_exits_with_the_timeout_status(self):
        # A real process and a real time limit: the stand-in for Quint sleeps past it.
        sleeper = [sys.executable, "-c", "import time; time.sleep(30)"]
        self.assertEqual(po09_trace.main(sleeper, timeout=0.5), TIMEOUT_EXIT, "time limit not reported")
        # A simulation that ends without traces failed. It did not run out of time.
        with self.assertRaisesRegex(ValueError, "Missing PO-09 traces"):
            po09_trace.main([sys.executable, "-c", "pass"])

    def test_identity_precision_queue_and_envelope(self):
        initial = active().checkpoint()
        self.assertEqual(RefineryWorldKernel.from_checkpoint(initial).checkpoint(), initial)
        for field, mutate in {
            "branch": lambda c: setattr(c["state"], "branch_id", "edited"),
            "seed": lambda c: setattr(c["state"], "root_seed", 43),
            "tank": lambda c: setattr(c["state"].tanks["A"], "tank_id", "B"),
            "mass": lambda c: setattr(c["state"].tanks["A"], "mass_kg", 501.0),
            "ulp": lambda c: setattr(c["state"].tanks["A"], "mass_kg", math.nextafter(500.0, math.inf)),
            "cap": lambda c: setattr(c["state"], "hcu_compressor_circ_fraction", math.nextafter(0.75, 0.0)),
            "history": lambda c: c["state"].history[0].update(status="INFEASIBLE"),
            "map key": lambda c: c["state"].tanks.update(B=c["state"].tanks.pop("A")),
            "queue": lambda c: c["scheduled"].clear(),
            "time": lambda c: setattr(c["scheduled"][0], "effective_at_utc", T0),
            "pending": lambda c: c["scheduled"][0].payload.update(requested_feed_bbl_per_day=24000),
            "id": lambda c: setattr(c["scheduled"][0], "event_id", "another"),
            "step": lambda c: c.update(step_seconds=30.5),
            "mode": lambda c: c.update(fixture_mode="false"),
            "provenance": lambda c: c.update(provenance_class="LIVE"),
        }.items():
            with self.subTest(field=field), self.assertRaises(ValueError):
                damaged = copy.deepcopy(initial)
                mutate(damaged)
                RefineryWorldKernel.from_checkpoint(damaged, branch_id="legitimate-child")
        with patch.dict(EVENT_ORDER_PRIORITY, HCU_FEED_SETPOINT=0), self.assertRaises(ValueError):
            RefineryWorldKernel.from_checkpoint(initial)

    def test_bad_inputs_never_publish_a_checkpoint_or_partial_flow(self):
        for change in (
            lambda s: setattr(s.tanks["A"], "tank_id", "B"),
            lambda s: setattr(s.tanks["A"], "mass_kg", math.inf),
            lambda s: setattr(s.tanks["A"], "mass_kg", -0.01),
            lambda s: setattr(s.tanks["A"], "sg_60_60", 0),
            lambda s: setattr(s, "hcu_planned_feed_bbl_per_day", math.nan),
            lambda s: setattr(s, "hcu_compressor_circ_fraction", 1.1),
            lambda s: setattr(s, "root_seed", True),
            lambda s: setattr(s, "branch_id", ""),
            lambda s: setattr(s, "current_time_utc", T0.replace(tzinfo=None)),
        ):
            k = world()
            change(k.state)
            with self.assertRaises(ValueError):
                k.checkpoint()
        for bad in (-1.0, math.nan, math.inf, True, "32000", 2**53 + 1, 10**400):
            k = world()
            before = k.checkpoint()
            with self.subTest(value=bad), self.assertRaises(eq.OutOfEnvelopeError):
                eq.hcu_evaluate(bad)
            with self.assertRaises(ValueError):
                k.schedule_event(feed(value=bad))
            with self.assertRaises(ValueError):
                k.schedule_event(WorldEvent("flow", T0, "TANK_FLOW_SCHEDULE", {
                    "tank_id": "A", "inflow_kg_s": 1.0, "outflow_kg_s": bad,
                }))
            self.assertEqual(k.checkpoint(), before)
        self.assertEqual(eq.hcu_evaluate(0.0)["actual_feed_bbl_per_day"], 0)

    def test_request_quantity_and_provenance_must_round_trip(self):
        k = world()
        with self.assertRaises(ValueError):
            k.schedule_event(replace(feed(), provenance_class="OTHER"))
        k.schedule_event(feed(value=2**53))
        [receipt] = k.advance_to(T0 + MINUTE)
        self.assertEqual(receipt["status"], "INFEASIBLE")
        self.assertEqual(receipt["requested_bbl_per_day"], receipt["request"]["payload"]["requested_feed_bbl_per_day"])
        data = k.checkpoint_bytes()
        self.assertEqual(RefineryWorldKernel.from_checkpoint_bytes(data).checkpoint_bytes(), data)

    def test_pending_accepted_and_rejected_ids_remain_bound(self):
        for value, expected in ((24000, "APPLIED"), (50000, "INFEASIBLE")):
            k = world()
            request = feed(value=value)
            k.schedule_event(request)
            # Neither the caller's original dict nor its returned receipt can edit the ledger.
            request.payload["requested_feed_bbl_per_day"] = 30000
            original = feed(value=value)
            k.schedule_event(original)
            self.assertEqual(len(k.checkpoint()["scheduled"]), 1)
            conflicts = [
                feed(value=value + 1),
                feed(at=T0 + 2 * MINUTE, value=value),
                replace(original, provenance_class="SYNTHETIC"),
                WorldEvent("feed", original.effective_at_utc, "SMR_TURNDOWN", {"smr_h2_t_per_day": 90.0}),
            ]
            for event in conflicts:
                with self.assertRaisesRegex(ValueError, "Conflicting reuse of a pending event ID"):
                    k.schedule_event(event)
            [receipt] = k.advance_to(T0 + 2 * MINUTE)
            self.assertEqual(receipt["status"], expected)
            receipt["status"] = "EDITED"
            saved = k.checkpoint()
            restored = RefineryWorldKernel.from_checkpoint(saved)
            retry = restored.schedule_event(original)
            self.assertEqual(retry, saved["state"].history[-1])
            self.assertEqual(retry["status"], expected)
            retry["status"] = "EDITED"
            for event in conflicts:
                with self.assertRaisesRegex(ValueError, "Conflicting reuse of a committed event ID"):
                    restored.schedule_event(event)
            self.assertEqual(restored.checkpoint(), saved)
            with self.assertRaises(ValueError):
                RefineryWorldKernel.from_checkpoint(saved, "child").schedule_event(original)

    def test_late_events_and_reordering_committed_causes_are_rejected(self):
        k = world()
        k.schedule_event(feed(at=T0))
        k.advance_to(T0)
        with self.assertRaises(ValueError):
            k.schedule_event(WorldEvent("cap", T0, "HCU_COMPRESSOR_DERATE", {"compressor_circ_fraction": 0.75}))
        k.advance_to(T0 + MINUTE)
        with self.assertRaisesRegex(ValueError, "restatement"):
            k.schedule_event(feed("late", at=T0))
        with self.assertRaises(ValueError):
            k.schedule_event(feed("naive", at=T0.replace(tzinfo=None)))
        self.assertEqual(len(k.state.history), 1)

    def test_restart_in_clean_interpreter_reproduces_the_next_transition_and_draw(self):
        k = active()
        k.draw_uniform("storm")
        k.draw_uniform("shipping")
        k.state.tanks["A"].mass_kg = math.nextafter(500.0, math.inf)
        data = k.checkpoint_bytes()
        self.assertEqual(RefineryWorldKernel.from_checkpoint_bytes(data).checkpoint_bytes(), data)
        script = """
from datetime import timedelta
from generators.world_kernel import RefineryWorldKernel
import sys
k = RefineryWorldKernel.from_checkpoint_bytes(sys.stdin.buffer.read())
k.advance_to(k.state.current_time_utc + timedelta(seconds=75))
print(k.draw_uniform("storm"), flush=True)
sys.stdout.buffer.write(k.checkpoint_bytes())
"""
        restart = subprocess.run([sys.executable, "-B", "-c", script], input=data, capture_output=True, check=True)
        number, after = restart.stdout.split(b"\n", 1)
        [result] = k.advance_to(T0 + timedelta(seconds=75))
        self.assertEqual(result["status"], "INFEASIBLE")
        self.assertEqual(float(number), k.draw_uniform("storm"))
        self.assertEqual(after, k.checkpoint_bytes())
        # Compare the single-division oracle within one rounding unit. The two
        # three-step trajectories above must match byte for byte.
        direct = 30000 * 75 / 86400
        self.assertAlmostEqual(k.state.hcu_cumulative_processed_bbl, direct, delta=math.ulp(direct))
        current = k.checkpoint_bytes()
        self.assertEqual(RefineryWorldKernel.from_checkpoint_bytes(current).checkpoint_bytes(), current)

    def test_invalid_wire_never_coerces_a_different_state(self):
        k = active()
        k.draw_uniform("weather")
        data = k.checkpoint_bytes()
        for old, new in (
            (b'"schema":"ppc-local-cut/2"', b'"schema":"ppc-local-cut/1"'),
            (b'"weather":1', b'"wind":1'),
            (b'"weather":1', b'"weather":2'),
            (b'"generator":"PCG64"', b'"generator":"default"'),
            (b'"step_seconds":30', b'"step_seconds":50,"step_seconds":30'),
            (b'"mass_kg":500.0', b'"mass_kg":NaN'),
            (b'"mass_kg":500.0', b'"mass_kg":500.00000000000006'),
            (b'"priority":1', b'"priority":0'),
            (b'"fixture_mode":true', b'"fixture_mode":1'),
        ):
            self.assertIn(old, data)
            with self.subTest(old=old, new=new), self.assertRaises(ValueError):
                RefineryWorldKernel.from_checkpoint_bytes(data.replace(old, new, 1))

    def test_sibling_and_grandchild_actions_preserve_every_parent_step(self):
        parent, control = active(), active()
        for k in (parent, control):
            k.draw_uniform("weather")
        saved = parent.checkpoint()
        previous = copy.deepcopy(saved)
        a = RefineryWorldKernel.from_checkpoint(saved, "a")
        b = RefineryWorldKernel.from_checkpoint(saved, "b")

        def assert_parent():
            self.assertEqual(parent.checkpoint_bytes(), control.checkpoint_bytes())
            self.assertEqual(saved, previous)
            self.assertEqual(parent.state.history[:1], saved["state"].history)

        assert_parent()
        for index, branch in enumerate((a, b)):
            branch.schedule_event(feed(f"child-{index}", T0 + 2 * MINUTE, 20000 + index))
            branch.draw_uniform("maintenance")
            branch.advance_to(T0 + MINUTE)
            self.assertEqual(branch.state.history[:1], saved["state"].history)
            assert_parent()
        untouched_a, untouched_b = a.checkpoint_bytes(), b.checkpoint_bytes()
        grandchild = RefineryWorldKernel.from_checkpoint_bytes(untouched_a, "grandchild")
        grandchild.schedule_event(feed("new", T0 + 3 * MINUTE, 25000))
        grandchild.draw_uniform("turnaround")
        grandchild.state.tanks["A"].mass_kg += 100.0
        grandchild.advance_to(T0 + 3 * MINUTE)
        self.assertEqual(a.checkpoint_bytes(), untouched_a)
        self.assertEqual(b.checkpoint_bytes(), untouched_b)
        self.assertEqual(grandchild.state.history[:2], a.state.history)
        assert_parent()
        expected = paired_rng(42, "weather").random(5)
        for m in range(1, 5):
            for branch in (a, b):
                branch.advance_to(T0 + m * MINUTE)
                self.assertEqual(branch.draw_uniform("weather"), expected[m])
                assert_parent()
            parent.advance_to(T0 + m * MINUTE)
            control.advance_to(T0 + m * MINUTE)
            self.assertEqual(parent.draw_uniform("weather"), expected[m])
            control.draw_uniform("weather")
            self.assertEqual(grandchild.draw_uniform("weather"), expected[m])
            assert_parent()
        self.assertEqual([k.state.hcu_planned_feed_bbl_per_day for k in (parent, a, b, grandchild)],
                         [36000, 20000, 20001, 25000])
        with self.assertRaises(ValueError):
            RefineryWorldKernel.from_checkpoint(grandchild.checkpoint(), "parent")

    def test_restatement_reproduces_original_before_correcting_a_separate_release(self):
        k = active()
        earlier = k.checkpoint()
        k.advance_to(T0 + 3 * MINUTE)
        original = k.checkpoint_bytes()
        args = dict(superseded_release="release-1", new_release="release-2", original_id="feed",
                    correction=feed("feed-corrected", value=24000), reason="Corrected driving input")
        branch = k.restate(earlier, **args)
        self.assertEqual(branch.state.branch_id, "release-2")
        self.assertIn("feed", k.state.rejected_events)
        self.assertIn("feed-corrected", branch.state.applied_events)
        self.assertNotIn("feed", branch.state.rejected_events)
        self.assertLess(branch.state.hcu_cumulative_processed_bbl, k.state.hcu_cumulative_processed_bbl)
        info = branch.state.lineage[-1]["restatement"]
        self.assertEqual(info["superseded_release"], "release-1")
        self.assertEqual(info["effective_from"], (T0 + MINUTE).isoformat())
        self.assertEqual(info["through"], (T0 + 3 * MINUTE).isoformat())
        self.assertEqual(k.restate(earlier, **args).checkpoint_bytes(), branch.checkpoint_bytes())
        for changes in (dict(new_release="release-1"), dict(reason=""), dict(correction=feed(value=24000)),
                        dict(correction=feed("new", T0, 24000))):
            with self.assertRaises(ValueError):
                k.restate(earlier, **{**args, **changes})
        unrelated = active()
        unrelated.state.root_seed += 1
        for wrong in (k.checkpoint(), unrelated.checkpoint()):
            with self.assertRaises(ValueError):
                k.restate(wrong, **args)
        self.assertEqual(k.checkpoint_bytes(), original)

    def test_correction_keeps_its_same_time_position_and_reserves_the_original_id(self):
        k = world()
        k.schedule_event(feed("first", value=21000))
        k.schedule_event(feed("later", value=25000))
        earlier = k.checkpoint()
        k.advance_to(T0 + 3 * MINUTE)
        before = k.checkpoint_bytes()
        for original, new, rate in (("first", "revision", 21000), ("later", "amendment", 25000)):
            with self.subTest(original=original):
                corrected = feed(new, value=rate)
                b = k.restate(earlier, original_id=original, correction=corrected, reason="Reissued input",
                              superseded_release="v1", new_release="v2")
                self.assertEqual(b.state.hcu_cumulative_processed_bbl, k.state.hcu_cumulative_processed_bbl)
                self.assertEqual(b.state.hcu_planned_feed_bbl_per_day, 25000)
                ids = [new if key == original else key for key in ("first", "later")]
                self.assertEqual([r["event_id"] for r in b.state.history], ids)
                snapshot = b.checkpoint_bytes()
                resumed = RefineryWorldKernel.from_checkpoint_bytes(snapshot)
                self.assertEqual(resumed.schedule_event(corrected)["event_id"], new)
                with self.assertRaises(ValueError):
                    resumed.schedule_event(feed(original, T0 + 4 * MINUTE))
                self.assertEqual(resumed.checkpoint_bytes(), snapshot)
                child = RefineryWorldKernel.from_checkpoint_bytes(snapshot, "child")
                self.assertEqual(child.state.history, b.state.history)
                self.assertEqual(k.checkpoint_bytes(), before)

    def test_successive_restatements_bind_the_corrected_history(self):
        k = world()
        k.schedule_event(feed("one", value=20000))
        k.schedule_event(feed("two", T0 + 3 * MINUTE, 22000))
        for number, key in enumerate(("one", "two"), 1):
            earlier = k.checkpoint()
            k.advance_to(T0 + 2 * number * MINUTE)
            k = k.restate(earlier, original_id=key, superseded_release=f"v{number}",
                          new_release=f"v{number + 1}", reason="Revised feed",
                          correction=feed(f"{key}-new", T0 + (2 * number - 1) * MINUTE, 23000))
            k = RefineryWorldKernel.from_checkpoint_bytes(k.checkpoint_bytes())
        self.assertEqual([r["event_id"] for r in k.state.history], ["one-new", "two-new"])
        for field, value in (
            ("original_id", "two-new"), ("correction_id", "missing"), ("reason", ""),
            ("release", "v2"), ("through", (T0 + 5 * MINUTE).isoformat()),
            ("effective_from", T0.isoformat()), ("superseded_checkpoint", "broken"),
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                bad = RefineryWorldKernel.from_checkpoint(k.checkpoint())
                bad.state.lineage[-1]["restatement"][field] = value
                bad.checkpoint()

    def test_second_correction_cannot_reuse_or_misname_a_release(self):
        k = world()
        k.schedule_event(feed("one", value=20000))
        k.schedule_event(feed("two", T0 + 3 * MINUTE, 22000))
        initial = k.checkpoint()
        k.advance_to(T0 + 2 * MINUTE)
        v2 = k.restate(initial, original_id="one", superseded_release="v1", new_release="v2",
                       correction=feed("one-new", value=21000), reason="Correct the first input")
        earlier = v2.checkpoint()
        v2.advance_to(T0 + 4 * MINUTE)
        before = v2.checkpoint_bytes()
        for old, new in (("v2", "v1"), ("other", "v3")):
            with self.subTest(old=old, new=new), self.assertRaises(ValueError):
                v2.restate(earlier, original_id="two", superseded_release=old, new_release=new,
                           correction=feed("two-new", T0 + 3 * MINUTE, 24000), reason="Correct the second input")
            self.assertEqual(v2.checkpoint_bytes(), before)
        with self.assertRaises(ValueError):
            RefineryWorldKernel.from_checkpoint(earlier, "v1")
        # A separate scenario can have its own release name.
        scenario = RefineryWorldKernel.from_checkpoint(earlier, "branch")
        cut = scenario.checkpoint()
        scenario.advance_to(T0 + 4 * MINUTE)
        for old in ("v2", "parent"):
            with self.subTest(old=old), self.assertRaises(ValueError):
                scenario.restate(cut, original_id="two", superseded_release=old,
                                 new_release="v3", correction=feed("two-new", T0 + 3 * MINUTE, 24000),
                                 reason="Correct the scenario input")
        revised = scenario.restate(cut, original_id="two", superseded_release="scenario-release",
                                    new_release="v3", correction=feed("two-new", T0 + 3 * MINUTE, 24000),
                                    reason="Correct the scenario input")
        revised.state.lineage[-1]["restatement"]["release"] = "v1"
        with self.assertRaises(ValueError):
            revised.checkpoint()

    def test_identity_must_have_one_lossless_wire_encoding(self):
        k = world()
        k.state.branch_id = "\U0001F600"
        ckpt = k.checkpoint()
        k.schedule_event(feed("test-\U0001F600"))
        data = k.checkpoint_bytes()
        self.assertEqual(RefineryWorldKernel.from_checkpoint_bytes(data).state.branch_id, k.state.branch_id)
        # JSON escapes collapse two surrogate code points and one Unicode character.
        other = "\ud83d\ude00"
        self.assertNotEqual(other, k.state.branch_id)
        self.assertEqual(json.dumps(other), json.dumps(k.state.branch_id))
        ckpt["state"].branch_id = other
        with self.assertRaises(ValueError):
            RefineryWorldKernel.from_checkpoint(ckpt)
        with self.assertRaises(ValueError):
            k.schedule_event(feed("test-" + other))
        self.assertEqual(k.checkpoint_bytes(), data)

    def test_rejected_event_keys_cannot_change_type_or_unicode_form_on_restore(self):
        for key, alias in (("test-\U0001f600", "test-\ud83d\ude00"), ("1", 1), ("true", True), ("null", None)):
            with self.subTest(key=key):
                k = world()
                k.schedule_event(feed(key, T0, 50000))
                [rejected] = k.advance_to(T0)
                self.assertEqual(rejected["status"], "INFEASIBLE")
                after = RefineryWorldKernel.from_checkpoint_bytes(k.checkpoint_bytes())
                with self.assertRaisesRegex(ValueError, "Conflicting reuse"):
                    after.schedule_event(feed(key, value=24000))
                ckpt = k.checkpoint()
                failures = ckpt["state"].rejected_events
                failures[alias] = failures.pop(key)
                with self.assertRaises(ValueError):
                    RefineryWorldKernel.from_checkpoint(ckpt)

    def test_history_and_top_level_branch_are_also_unicode_identities(self):
        k = world()
        k.state.branch_id = "\U0001f600"
        k.schedule_event(feed(at=T0))
        k.advance_to(T0)
        for part in ("branch", "request"):
            with self.subTest(part=part):
                ckpt = k.checkpoint()
                target = ckpt if part == "branch" else ckpt["state"].history[0]["request"]
                target["branch_id"] = "\ud83d\ude00"
                with self.assertRaises(ValueError):
                    RefineryWorldKernel.from_checkpoint(ckpt)

    def test_extra_fields_cannot_enter_committed_history_or_lineage(self):
        k = world()
        k.schedule_event(feed())
        initial = k.checkpoint()
        k.advance_to(T0 + 2 * MINUTE)
        v2 = k.restate(initial, original_id="feed", superseded_release="v1", new_release="v2",
                       correction=feed("new", value=21000), reason="Revised input")
        for part in ("history", "link", "correction"):
            with self.subTest(part=part):
                branch = RefineryWorldKernel.from_checkpoint_bytes(v2.checkpoint_bytes())
                link = branch.state.lineage[0]
                row = {"history": branch.state.history[0], "link": link, "correction": link["restatement"]}[part]
                row["unregistered"] = "unexpected"
                with self.assertRaises(ValueError):
                    branch.checkpoint_bytes()

    def test_exact_tank_contact_is_a_valid_recovery_boundary(self):
        k = world()
        tank = k.state.tanks["A"]
        tank.inflow_kg_s, tank.outflow_kg_s = 0.01, 20.0
        k.advance_to(T0 + timedelta(seconds=30))
        self.assertEqual(tank.mass_kg, 0.0)
        data = k.checkpoint_bytes()
        self.assertEqual(RefineryWorldKernel.from_checkpoint_bytes(data).checkpoint_bytes(), data)
        result = eq.step_tank_with_exact_crossing(500, 0, 1000, 0.01, 20, 30)
        self.assertAlmostEqual(result.crossing_time_s, 500 / 19.99)
        self.assertAlmostEqual(result.accepted_outflow_kg, 500.3)
        self.assertLessEqual(abs(result.mass_residual_kg), math.ulp(500.3))

    def test_derived_overflow_does_not_commit_a_partial_clock_step(self):
        k = world()
        k.state.tanks["B"] = TankState("B", 0, 5000, 0.88, 500.0, 1e308, 1e308)
        before = copy.deepcopy(k.state)
        with self.assertRaises(ValueError):
            k.advance_to(T0 + MINUTE)
        self.assertEqual(k.state, before)

    def test_winter_zero_offset_is_not_a_fixed_utc_clock(self):
        from zoneinfo import ZoneInfo
        london = datetime(2026, 3, 29, 0, 59, tzinfo=ZoneInfo("Europe/London"))
        self.assertEqual(london.utcoffset(), timedelta(0))
        k = world()
        with self.assertRaises(ValueError):
            k.advance_to(london)
        with self.assertRaises(ValueError):
            k.schedule_event(feed(at=london))
        k.state.current_time_utc = london
        with self.assertRaises(ValueError):
            k.checkpoint()
        k = RefineryWorldKernel(world().state, step_seconds=10**14)
        self.assertEqual(k.advance_to(T0 + MINUTE), [])
        self.assertEqual(k.state.current_time_utc, T0 + MINUTE)

    def test_invalid_collections_lineage_and_rejection_cannot_be_published(self):
        for changes in (dict(history={}), dict(lineage=[{}]), dict(tanks=[]), dict(stream_positions=[])):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                RefineryWorldKernel(WorldState("v1", "branch", 0, T0, **changes))
        for field, bad in (("requested_bbl_per_day", -3), ("binding_constraint", "bogus"),
                           ("event_type", "SMR_TURNDOWN"), ("max_permitted_bbl_per_day", 40000)):
            k = active()
            k.advance_to(T0 + MINUTE)
            result = k.state.history[-1]
            self.assertIsNot(result, k.state.rejected_events["feed"])
            result[field] = bad
            k.state.rejected_events["feed"][field] = bad
            with self.subTest(field=field), self.assertRaises(ValueError):
                k.checkpoint_bytes()

    def test_po09_projection_detects_drift_in_the_running_kernel(self):
        k = po09_trace.start()
        po09_trace.tick(k, 24000)
        expected = dict(rev=1, cap=24, processed=1200, pending=False, seed=42, weather=1, extra=0)
        po09_trace.compare(k, expected, "left")
        for key, value in dict(rev=2, cap=30, processed=50, pending=True, seed=43, weather=0, extra=1).items():
            with self.subTest(field=key), self.assertRaises(ValueError):
                po09_trace.compare(k, {**expected, key: value}, "left")
        with self.assertRaises(ValueError):
            po09_trace.replay([{"mbt::actionTaken": "init"}])
