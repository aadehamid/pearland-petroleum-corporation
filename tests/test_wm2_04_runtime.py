"""WM2-04 (issue 267, ADR-0094, property WM2-RUN-01): the runtime of one Branch.

The command bus and the single-writer matrix, the resource queue, the durable finance outbox,
the fidelity tiers, the composite checkpoint and the quality hold. The subledger has its own
file, ``tests/test_wm2_04_subledger.py``.
"""
from __future__ import annotations

import ast
import copy
import json
import math
import shutil
import sqlite3
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from hypothesis import given, settings, strategies as st

from generators import realism_skin, world_checkpoint as cut
from generators.paired_transfer import PairedTransferState
from generators.time_grid_integrator import IntervalControlState
from generators.v2 import branch_runtime as br
from generators.world_kernel import RefineryWorldKernel, TankState, WorldEvent, WorldState
from integration.outbox_inbox_service import AtomicStagingInboxService
from integration.v2 import authority, clocks, fidelity_tiers as ft, finance_outbox as fo
from integration.v2 import resource_queue as rq, runtime_records as rr, state_authority as sa, subledger as sl, workforce, world_calendar
from tests import test_j13_paired_transfers as j13

ROOT = Path(__file__).resolve().parents[1]
T0 = "2026-05-06T16:00:00.000000Z"
SLICE = workforce.load_slice()
COMPANION_MODULES = ("state_authority", "resource_queue", "finance_outbox", "fidelity_tiers", "subledger", "runtime_records")
RUNTIME_PATHS = ("generators/v2/branch_runtime.py", *(f"integration/v2/{name}.py" for name in COMPANION_MODULES))


def at(hours: int, minutes: int = 0) -> str:
    return clocks.micros_to_utc_z(clocks.utc_z_to_micros(T0) + hours * rq.HOUR + minutes * rq.MINUTE)


def kernel(branch: str = "main") -> RefineryWorldKernel:
    state = WorldState("world-v2.0.0", branch, 42, clocks.parse_utc_z(T0))
    state.tanks["TK-301"] = TankState("TK-301", 0, 5000, 0.85, 400000.0, inflow_kg_s=2.5, outflow_kg_s=1.0)
    state.tanks["TK-201"] = TankState("TK-201", 0, 5000, 0.92, 730000.0, inflow_kg_s=30.0)
    return RefineryWorldKernel(state, step_seconds=3600)


def queue(branch: str = "main") -> rq.ResourceQueue:
    return rq.ResourceQueue(branch, rq.baseline_resources(SLICE["craft_daily_caps"]), T0)


def receipt(key: str = "k-m1", movement: str = "M1", cost="100/3", source=sa.PLANT_PHYSICS, at_utc: str = T0) -> dict:
    return sa.command("RECORD_INVENTORY_MOVEMENT", idempotency_key=key, effective_at_utc=at_utc, source_domain=source, payload={
        "kind": "RECEIPT", "movement_id": movement, "product": "ULSD", "quantity": 3, "unit_cost_cents": cost,
        "source_ref": "RUN-1", "provenance_class": "SYNTHETIC"})


class Box:
    """A companion of one value, for the tests of the command bus."""

    def __init__(self, value: int = 0):
        self.value = value

    def snapshot_bytes(self) -> bytes:
        return json.dumps({"value": self.value}).encode()

    def restore_in_place(self, data: bytes) -> None:
        self.value = json.loads(data)["value"]


class WithDatabase(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.mkdtemp(prefix="wm2-04-")
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.db = str(Path(self.folder) / "branch.sqlite")
        self._open: list[fo.FinanceOutbox] = []
        self.addCleanup(lambda: [box.close() for box in self._open])

    def outbox(self, branch: str = "main", db: str | None = None) -> fo.FinanceOutbox:
        box = fo.FinanceOutbox(db or self.db, branch)
        self._open.append(box)
        return box

    def runtime(self, branch: str = "main", windows=((2, 3),), **extra) -> br.BranchRuntime:
        return br.BranchRuntime(
            kernel=kernel(branch), queue=queue(branch), subledger=sl.Subledger(branch, "2026-05"), outbox=self.outbox(branch),
            workforce_slice=SLICE, scenario_windows=[[at(start), at(end)] for start, end in windows], **extra)


# ---------------------------------------------------------------------------------------------
# The single-writer matrix and the command envelope
# ---------------------------------------------------------------------------------------------


class RuntimeRecordsTests(unittest.TestCase):
    def test_a_sealed_record_is_the_canonical_record_with_the_digest_of_its_content(self):
        payloads = ({"schema": "s/1", "branch_id": "main", "rows": [{"n": 1, "text": "é\"}"}]},  # every key sorts before the seal
                    {"schema": "s/1", "tier": "R", "steps": {"R": 2}},                          # two keys sort after the seal
                    {"state_digest": "claimed", "rows": []}, {"zeta": None}, {"a": {}}, {})
        for payload in payloads:
            sealed = rr.sealed(payload)
            self.assertEqual(sealed, rr.canonical({**payload, "state_digest": rr.digest(payload)}), payload)
            self.assertEqual(json.loads(sealed)["state_digest"], rr.digest(payload), payload)
        self.assertEqual(rr.canonical({"b": 1, "a": [1.5, None, "é"]}), '{"a":[1.5,null,"é"],"b":1}'.encode("utf-8"))
        with self.assertRaises(ValueError):
            rr.canonical({"a": float("nan")})

    def test_a_name_is_plain_text_without_outer_spaces(self):
        class Text(str):
            pass
        self.assertTrue(rr.named("main") and rr.named("a b"))
        for value in ("", " main", "main ", "\tmain", None, 1, True, b"main", ["main"], Text("main")):
            self.assertFalse(rr.named(value), repr(value))
        self.assertEqual(rr.PROVENANCE_CLASSES, ("OBSERVED", "DERIVED", "ESTIMATED", "SYNTHETIC", "SCENARIO_ASSUMPTION"))
        self.assertIs(sl.PROVENANCE_CLASSES, rr.PROVENANCE_CLASSES)


class StateAuthorityTests(unittest.TestCase):
    def bus(self, handlers=None, authorizers=None):
        self.plant, self.finance = Box(), Box()
        return sa.CommandBus("main", {"plant": (sa.PLANT_PHYSICS, self.plant), "finance": (sa.FINANCE_GL, self.finance)},
                             handlers or {}, authorizers or {})

    def command(self, **changes):
        base = sa.command("RESERVE_CREDIT", idempotency_key="k1", effective_at_utc=T0, source_domain=sa.COMMERCIAL_CRM,
                          payload={"order_id": "ORD-1"})
        return {**base, **changes}

    def test_there_are_nine_domains_and_each_kind_of_state_has_one_writer(self):
        self.assertEqual(len(sa.DOMAINS), 9)
        self.assertEqual(len(set(sa.DOMAINS)), 9)
        self.assertEqual(set(sa.STATE_OWNER.values()), set(sa.DOMAINS), "every domain writes something")
        for kind, owner in sa.STATE_OWNER.items():
            self.assertEqual([domain for domain in sa.DOMAINS if sa.may_write(domain, kind)], [owner], kind)
        self.assertEqual(sa.STATE_OWNER["RELEASE_AUTHORIZATION"], sa.LAB_QUALITY)
        self.assertEqual(sa.STATE_OWNER["QUALITY_HOLD_FLAG"], sa.PLANT_PHYSICS)
        self.assertEqual(sa.STATE_OWNER["CREDIT_LIMIT"], sa.FINANCE_GL)

    def test_a_writer_is_named_exactly_and_everything_else_writes_nothing(self):
        for domain, kind in ((" FINANCE_GL", "JOURNAL_ENTRY"), ("finance_gl", "JOURNAL_ENTRY"), ("FINANCE_GL", "journal_entry"),
                             ("FINANCE_GL", "NO_SUCH_STATE"), (None, "JOURNAL_ENTRY"), ("FINANCE_GL", None), (["FINANCE_GL"], "JOURNAL_ENTRY"),
                             (sa.COMMERCIAL_CRM, "CREDIT_LIMIT"), (sa.LAB_QUALITY, "QUALITY_HOLD_FLAG")):
            self.assertFalse(sa.may_write(domain, kind), (domain, kind))

    def test_every_command_type_writes_only_state_of_the_domain_it_goes_to(self):
        for name, (sources, target, gate, writes) in sa.COMMAND_TYPES.items():
            self.assertTrue(writes, name)
            self.assertTrue(all(sa.may_write(target, kind) for kind in writes), name)
            self.assertNotIn(target, sources, name)
            self.assertIn(gate, (None, *sa.GATE_KINDS), name)

    def test_a_command_has_exactly_the_five_envelope_fields_its_type_and_its_payload(self):
        sound = self.command()
        self.assertEqual(sa.command_problems(sound), [])
        self.assertEqual(set(sound) - {"schema", "command_type", "payload"},
                         {"idempotency_key", "effective_at_utc", "source_domain", "target_domain", "authorization_ref"})
        for name in sound:
            missing = {key: value for key, value in sound.items() if key != name}
            self.assertTrue(sa.command_problems(missing), name)
        self.assertTrue(sa.command_problems({**sound, "extra": 1}), "a command with an extra field was accepted")
        for change in ({"idempotency_key": ""}, {"idempotency_key": " k1"}, {"idempotency_key": 7},
                       {"effective_at_utc": "2026-05-06T16:00:00Z"}, {"effective_at_utc": None},
                       {"source_domain": sa.FINANCE_GL}, {"source_domain": sa.LAB_QUALITY}, {"source_domain": "commercial_crm"},
                       {"target_domain": sa.PLANT_PHYSICS}, {"command_type": "NO_SUCH_COMMAND"}, {"command_type": None},
                       {"payload": []}, {"payload": {"amount": float("nan")}}, {"payload": {"amount": 1.5e400}},
                       {"payload": {"when": object()}}, {"schema": "ppc-command/2"},
                       {"authorization_ref": {"kind": sa.ACCESS_GRANT, "id": "G-1"}}):
            self.assertTrue(sa.command_problems(self.command(**change)), change)

    def test_a_gated_command_needs_a_reference_of_its_own_kind_and_an_ungated_one_carries_none(self):
        gated = sa.command("CLEAR_QUALITY_HOLD", idempotency_key="k9", effective_at_utc=T0, source_domain=sa.LAB_QUALITY,
                           payload={"lot_id": "LOT-1", "disposition": "DISPATCH"},
                           authorization_ref={"kind": sa.RELEASE_AUTHORIZATION, "id": "REL-1"})
        self.assertEqual(sa.command_problems(gated), [])
        for reference in (None, {}, {"kind": sa.RELEASE_AUTHORIZATION}, {"kind": sa.ACCESS_GRANT, "id": "REL-1"},
                          {"kind": sa.RELEASE_AUTHORIZATION, "id": ""}, {"kind": sa.RELEASE_AUTHORIZATION, "id": " REL-1"},
                          {"kind": sa.RELEASE_AUTHORIZATION, "id": "REL-1", "extra": 1}, "REL-1"):
            self.assertTrue(sa.command_problems({**gated, "authorization_ref": reference}), reference)
        self.assertEqual({name for name, route in sa.COMMAND_TYPES.items() if route[2] is not None},
                         {"CLEAR_QUALITY_HOLD", "START_PERMITTED_WORK", "RECORD_DELIVERY_RECEIPT"})

    def test_a_refused_command_leaves_a_rejection_record_and_changes_nothing(self):
        bus = self.bus({"RESERVE_CREDIT": lambda command, parts: setattr(parts["finance"], "value", 9)})
        record = bus.dispatch(self.command(source_domain=sa.LAB_QUALITY))
        self.assertEqual(record["status"], sa.REJECTED, "a domain that does not send the command had it applied")
        self.assertIn("LAB_QUALITY does not send RESERVE_CREDIT", record["reasons"][0])
        self.assertEqual((self.plant.value, self.finance.value), (0, 0))
        self.assertEqual(bus.dispatch("not a command")["status"], sa.REJECTED)
        self.assertEqual(len(bus.rejections()), 2)
        self.assertEqual(bus.receipts, {})

    def test_a_command_without_a_handler_is_rejected(self):
        record = self.bus().dispatch(self.command())
        self.assertEqual(record["status"], sa.REJECTED)
        self.assertIn("no handler", record["reasons"][0])

    def test_the_same_command_applies_once_and_a_key_with_other_content_is_quarantined(self):
        def handler(command, parts):
            parts["finance"].value += 1
            return {"value": parts["finance"].value}

        bus = self.bus({"RESERVE_CREDIT": handler})
        first, again = bus.dispatch(self.command()), bus.dispatch(self.command())
        self.assertEqual(first, again, "the same command was applied a second time")
        self.assertEqual((first["status"], self.finance.value), (sa.APPLIED, 1))
        other = bus.dispatch(self.command(payload={"order_id": "ORD-2"}))
        self.assertEqual(other["status"], sa.QUARANTINED, "a key used for another command was not quarantined")
        self.assertEqual(self.finance.value, 1)

    def test_a_handler_that_fails_is_rolled_back_to_the_bytes_before_the_command(self):
        def handler(command, parts):
            parts["finance"].value = 5
            raise RuntimeError("late failure")

        bus = self.bus({"RESERVE_CREDIT": handler})
        before = (self.plant.snapshot_bytes(), self.finance.snapshot_bytes())
        record = bus.dispatch(self.command())
        self.assertEqual(record["status"], sa.ROLLED_BACK)
        self.assertEqual((self.plant.snapshot_bytes(), self.finance.snapshot_bytes()), before,
                         "a handler that failed left its change behind")
        self.assertNotIn("k1", bus.receipts)
        self.assertEqual(bus.dispatch(self.command())["status"], sa.ROLLED_BACK, "a rolled-back key may be tried again")

    def test_a_command_that_changes_state_of_another_domain_is_rolled_back(self):
        def handler(command, parts):
            parts["finance"].value = 1
            parts["plant"].value = 1

        bus = self.bus({"RESERVE_CREDIT": handler})
        record = bus.dispatch(self.command())
        self.assertEqual(record["status"], sa.ROLLED_BACK, "a command changed state of another domain and was applied")
        self.assertIn("single writer: the command for FINANCE_GL changed state of another domain: plant (PLANT_PHYSICS)", record["reasons"][0])
        self.assertEqual((self.plant.value, self.finance.value), (0, 0))

    def test_a_companion_that_cannot_be_restored_stops_the_branch(self):
        class Stuck(Box):
            def restore_in_place(self, data: bytes) -> None:
                pass

        def handler(command, parts):
            parts["finance"].value = 3
            raise RuntimeError("fails")

        bus = sa.CommandBus("main", {"finance": (sa.FINANCE_GL, Stuck())}, {"RESERVE_CREDIT": handler}, {})
        with self.assertRaisesRegex(sa.RollbackFailure, "differ from their bytes before the command",
                                    msg="a companion that was not restored let the Branch go on"):
            bus.dispatch(self.command())

    def test_a_gated_command_applies_only_when_its_authorizer_says_true(self):
        gated = sa.command("CLEAR_QUALITY_HOLD", idempotency_key="k9", effective_at_utc=T0, source_domain=sa.LAB_QUALITY,
                           payload={"lot_id": "LOT-1", "disposition": "DISPATCH"},
                           authorization_ref={"kind": sa.RELEASE_AUTHORIZATION, "id": "REL-1"})
        handler = {"CLEAR_QUALITY_HOLD": lambda command, parts: setattr(parts["plant"], "value", 1)}

        def fails(command, parts):
            raise KeyError("no such release")

        for answer in (False, None, 1, "ALLOW", [True]):
            bus = self.bus(handler, {sa.RELEASE_AUTHORIZATION: lambda command, parts, answer=answer: answer})
            self.assertEqual(bus.dispatch(gated)["status"], sa.REJECTED, f"the authorizer answered {answer!r}")
            self.assertEqual(self.plant.value, 0)
        self.assertEqual(self.bus(handler).dispatch(gated)["status"], sa.REJECTED, "no authorizer at all")
        refused = self.bus(handler, {sa.RELEASE_AUTHORIZATION: fails}).dispatch(gated)
        self.assertEqual(refused["status"], sa.REJECTED, "an authorizer that failed opened the gate")
        self.assertIn("could not be checked (KeyError)", refused["reasons"][0])
        bus = self.bus(handler, {sa.RELEASE_AUTHORIZATION: lambda command, parts: True})
        self.assertEqual(bus.dispatch(gated)["status"], sa.APPLIED)
        self.assertEqual(self.plant.value, 1)

    def test_an_authorizer_that_writes_is_undone_and_its_command_is_refused(self):
        gated = sa.command("CLEAR_QUALITY_HOLD", idempotency_key="k9", effective_at_utc=T0, source_domain=sa.LAB_QUALITY,
                           payload={"lot_id": "LOT-1", "disposition": "DISPATCH"},
                           authorization_ref={"kind": sa.RELEASE_AUTHORIZATION, "id": "REL-1"})
        seen = []

        def writes(answer, part="finance"):
            def authorizer(command, parts):
                parts[part].value = 7
                command["payload"]["lot_id"] = "LOT-2"
                if isinstance(answer, Exception):
                    raise answer
                return answer
            return authorizer

        for answer in (True, False, KeyError("no such release")):
            bus = self.bus({"CLEAR_QUALITY_HOLD": lambda command, parts: seen.append(command)}, {sa.RELEASE_AUTHORIZATION: writes(answer)})
            record = bus.dispatch(gated)
            self.assertEqual((record["status"], self.finance.value), (sa.REJECTED, 0), f"an authorizer that answered {answer!r} left its change behind")
            self.assertIn("the check of the RELEASE_AUTHORIZATION changed state: finance", record["reasons"][0])
        self.assertEqual(seen, [], "a command ran after its authorizer wrote")
        bus = self.bus({"CLEAR_QUALITY_HOLD": lambda command, parts: None}, {sa.RELEASE_AUTHORIZATION: writes(False, "plant")})
        self.assertEqual(bus.dispatch(gated)["status"], sa.REJECTED)
        self.assertEqual(self.plant.value, 0, "a refused command left the change of its authorizer behind")

        def renames(command, parts):
            command["payload"]["lot_id"] = "LOT-2"
            return True

        bus = self.bus({"CLEAR_QUALITY_HOLD": lambda command, parts: seen.append(command["payload"]["lot_id"])}, {sa.RELEASE_AUTHORIZATION: renames})
        self.assertEqual((bus.dispatch(gated)["status"], seen), (sa.APPLIED, ["LOT-1"]), "an authorizer changed the command the handler got")

    def test_the_command_log_is_restored_only_from_its_own_canonical_bytes(self):
        bus = self.bus({"RESERVE_CREDIT": lambda command, parts: None})
        bus.dispatch(self.command())
        bus.dispatch(self.command(source_domain=sa.LAB_QUALITY, idempotency_key="k2"))
        data = bus.snapshot_bytes()
        fresh = self.bus()
        fresh.restore_in_place(data)
        self.assertEqual(fresh.snapshot_bytes(), data)
        self.assertEqual(sorted(fresh.receipts), ["k1"])
        with self.assertRaises(ValueError):
            fresh.restore_in_place(data.replace(b'"APPLIED"', b'"REJECTED"'))
        with self.assertRaises(ValueError):
            fresh.restore_in_place(data + b" ")
        with self.assertRaisesRegex(ValueError, "another Branch", msg="the command log of another Branch was restored"):
            sa.CommandBus("other", {}, {}, {}).restore_in_place(data)


# ---------------------------------------------------------------------------------------------
# The resource queue
# ---------------------------------------------------------------------------------------------


def names(events, resource_id=None):
    return [(event["event"], event["request_id"], event["at_utc"][11:16]) for event in events
            if resource_id is None or event["resource_id"] == resource_id]


class ResourceQueueTests(unittest.TestCase):
    def truck(self, name, **more):
        return rq.request(name, "RACK-TERM-02", service_micros=45 * rq.MINUTE, source_ref="ORD-" + name, **more)

    def sample(self, name, priority="STANDARD", hours=4):
        return rq.request(name, "LAB-REF-A", service_micros=hours * rq.HOUR, source_ref="LOT-" + name, priority_class=priority)

    def test_the_baseline_resources_are_the_ones_the_owner_fixed(self):
        table = {spec["resource_id"]: spec for spec in rq.baseline_resources(SLICE["craft_daily_caps"])}
        self.assertEqual({name: len(spec["slots"]) for name, spec in table.items()}, {
            "RACK-TERM-01": 4, "RACK-TERM-02": 2, "RACK-TERM-03": 6, "LAB-REF-A": 3, "MAINT-REF-A": 4,
            "APPROVAL-OPERATIONAL": 1, "APPROVAL-COMMERCIAL": 1, "BERTH-01": 1, "PIPELINE-SCHEDULER": 1, "RAIL-RACK-01": 1})
        self.assertEqual(table["RACK-TERM-01"]["service_bounds_micros"], [45 * rq.MINUTE, 45 * rq.MINUTE])
        self.assertEqual(table["RACK-TERM-01"]["free_wait_micros"], 2 * rq.HOUR)
        self.assertEqual(table["LAB-REF-A"]["slots"], ["STANDARD", "STANDARD", "RUSH"])
        self.assertEqual((table["LAB-REF-A"]["escalate_after_micros"]["STANDARD"], table["LAB-REF-A"]["escalate_after_micros"]["RUSH"]),
                         (6 * rq.HOUR, 2 * rq.HOUR))
        self.assertEqual((rq.lab_service_micros("STANDARD"), rq.lab_service_micros("STANDARD", True), rq.lab_service_micros("RUSH")),
                         (4 * rq.HOUR, 6 * rq.HOUR, 1 * rq.HOUR))
        maintenance = table["MAINT-REF-A"]
        self.assertEqual((maintenance["service_bounds_micros"], maintenance["lead_micros"], maintenance["escalate_after_micros"]["STANDARD"]),
                         ([12 * rq.HOUR, 12 * rq.HOUR], 2 * rq.HOUR, 4 * rq.HOUR))
        self.assertEqual(maintenance["daily_caps"], SLICE["craft_daily_caps"])
        self.assertEqual(table["APPROVAL-OPERATIONAL"]["escalate_after_micros"]["STANDARD"], 4 * rq.HOUR)
        self.assertEqual(table["APPROVAL-COMMERCIAL"]["escalate_after_micros"]["STANDARD"], 24 * rq.HOUR)
        self.assertEqual((table["BERTH-01"]["service_bounds_micros"], table["BERTH-01"]["free_wait_micros"]),
                         ([6 * rq.HOUR, 18 * rq.HOUR], 6 * rq.HOUR))
        self.assertEqual((table["RAIL-RACK-01"]["max_units"], table["RAIL-RACK-01"]["service_bounds_micros"]), (4, [8 * rq.HOUR, 8 * rq.HOUR]))
        self.assertTrue(all(spec["provenance_class"] == "SCENARIO_ASSUMPTION" and not rq.spec_problems(spec) for spec in table.values()))

    def test_requests_are_served_by_priority_then_arrival_time_then_arrival_number(self):
        self.assertEqual(sorted([rq.order_key(5, 10, 3), rq.order_key(4, 99, 9), rq.order_key(5, 10, 2), rq.order_key(5, 9, 7)]),
                         [(4, 99, 9), (5, 9, 7), (5, 10, 2), (5, 10, 3)], "requests are ordered by priority first")
        q = queue()
        for name in ("T1", "T2", "T3", "T4"):
            q.enqueue(self.truck(name), T0)
        q.enqueue(self.truck("T5"), at(0, 10))
        self.assertEqual(q.waiting("RACK-TERM-02"), ["T3", "T4", "T5"], "a request that waits is not among the requests a step reads")
        q.advance_to(at(3))
        self.assertEqual([entry for entry in names(q.events) if entry[0] == rq.STARTED],
                         [("STARTED", "T1", "16:00"), ("STARTED", "T2", "16:00"), ("STARTED", "T3", "16:45"),
                          ("STARTED", "T4", "16:45"), ("STARTED", "T5", "17:30")])
        with self.assertRaises(ValueError):
            rq.order_key(True, 1, 1)

    def test_a_step_reads_every_request_that_has_not_left_and_the_record_says_when_one_is_missing(self):
        q = queue()
        for name in ("T1", "T2", "T3"):
            q.enqueue(self.truck(name), T0)
        q.advance_to(at(0, 50))
        self.assertEqual({name: q.status(name) for name in q.requests}, {"T1": rq.COMPLETED, "T2": rq.COMPLETED, "T3": rq.IN_SERVICE})
        self.assertEqual(sorted(q._open), ["T3"], "a request that left is still read at every step")
        self.assertEqual(q.accounting_problems(), [])
        twin = rq.ResourceQueue.from_snapshot_bytes(q.snapshot_bytes())
        self.assertEqual(sorted(twin._open), ["T3"], "a restored queue reads other requests than the queue it was saved from")
        del q._open["T3"]
        self.assertEqual(q.accounting_problems(), ["a request that has not left is missing from the requests a step reads"],
                         "a request no step reads any more was not reported")

    def test_the_rush_lane_serves_rush_work_only_and_a_rush_sample_may_use_a_standard_lane(self):
        self.assertTrue(rq.slot_serves("STANDARD", "RUSH") and rq.slot_serves("RUSH", "RUSH") and rq.slot_serves("RUSH", "SAFETY"))
        self.assertFalse(rq.slot_serves("RUSH", "STANDARD") or rq.slot_serves("RUSH", "rush") or rq.slot_serves(None, "RUSH"),
                         "the rush lane took work that is not rush work")
        q = queue()
        for name in ("S1", "S2", "S3"):
            q.enqueue(self.sample(name), T0)
        self.assertEqual([q.status(name) for name in ("S1", "S2", "S3")], [rq.IN_SERVICE, rq.IN_SERVICE, rq.WAITING])
        self.assertEqual(q.enqueue(self.sample("R1", "RUSH", 1), T0), rq.IN_SERVICE)
        self.assertEqual(q.requests["R1"]["serving_slot"], 2)
        other = queue()
        self.assertEqual(other.enqueue(self.sample("R1", "RUSH", 1), T0), rq.IN_SERVICE)
        self.assertEqual(other.requests["R1"]["serving_slot"], 0, "a free standard lane takes a rush sample")

    def test_only_safety_trip_breakdown_and_quality_hold_interrupt_work(self):
        self.assertFalse(rq.interrupts("RUSH", "STANDARD"), "rush work interrupted standard work")
        for arriving in rq.PRIORITY:
            for working in rq.PRIORITY:
                self.assertEqual(rq.interrupts(arriving, working),
                                 arriving in ("SAFETY", "TRIP", "BREAKDOWN", "QUALITY_HOLD") and working in ("RUSH", "STANDARD"),
                                 f"{arriving} arrives while {working} is worked on")
        self.assertFalse(rq.interrupts("QUALITY_HOLD", "standard"))
        q = queue()
        for name in ("S1", "S2"):
            q.enqueue(self.sample(name), T0)
        q.enqueue(self.sample("R1", "RUSH", 1), T0)
        self.assertEqual(q.enqueue(self.sample("R2", "RUSH", 1), at(0, 10)), rq.WAITING, "rush work waits for a lane")
        self.assertEqual(q.enqueue(self.sample("H1", "QUALITY_HOLD", 1), at(0, 30)), rq.IN_SERVICE)
        self.assertEqual(names(q.events)[-4:], [("ENQUEUED", "H1", "16:30"), ("PREEMPTED", "S2", "16:30"),
                                                ("REQUEUED", "S2", "16:30"), ("STARTED", "H1", "16:30")],
                         "the least urgent work that started last gives way")
        self.assertEqual(q.requests["S2"]["remaining_micros"], 3 * rq.HOUR + 30 * rq.MINUTE,
                         "interrupted work lost the time it had been served")
        self.assertEqual(q.waiting("LAB-REF-A"), ["R2", "S2"], "the interrupted sample waits in its own place, behind rush work")
        self.assertEqual(q.enqueue(self.sample("H2", "SAFETY", 1), at(0, 40)), rq.IN_SERVICE)
        self.assertEqual(names(q.events_of("S1"))[-2:], [("PREEMPTED", "S1", "16:40"), ("REQUEUED", "S1", "16:40")])
        self.assertEqual(q.enqueue(self.sample("H3", "TRIP", 1), at(0, 50)), rq.IN_SERVICE)
        self.assertEqual(names(q.events_of("R1"))[-2:], [("PREEMPTED", "R1", "16:50"), ("REQUEUED", "R1", "16:50")])
        self.assertEqual(q.requests["R1"]["remaining_micros"], 10 * rq.MINUTE)
        self.assertEqual(q.enqueue(self.sample("H4", "BREAKDOWN", 1), at(0, 55)), rq.WAITING, "interrupts do not interrupt each other")
        q.advance_to(at(12))
        self.assertEqual({name: q.status(name) for name in q.requests}, dict.fromkeys(q.requests, rq.COMPLETED))
        served = {name: 0 for name in q.requests}
        opened = {}
        for event in q.events:
            moment = clocks.utc_z_to_micros(event["at_utc"])
            if event["event"] == rq.STARTED:
                opened[event["request_id"]] = moment
            elif event["event"] in (rq.PREEMPTED, rq.COMPLETED):
                served[event["request_id"]] += moment - opened.pop(event["request_id"])
        self.assertEqual(served, {name: item["service_micros"] for name, item in q.requests.items()},
                         "interrupted work is served for exactly the time it asked for")
        self.assertEqual(q.accounting_problems(), [])

    def one_slot(self, **spec):
        return rq.ResourceQueue("main", [rq.resource("BERTH", "BERTH", ["STANDARD"], shortest=1, longest=100 * rq.HOUR, **spec)], T0)

    def ship(self, name, hours, priority="STANDARD", **more):
        return rq.request(name, "BERTH", service_micros=hours * rq.HOUR, source_ref="NOR-" + name, priority_class=priority, **more)

    def test_interrupted_work_goes_on_past_its_patience_and_its_window(self):
        for label, limit in (("patience", {"patience_micros": 30 * rq.MINUTE}), ("window", {"window_until_utc": at(0, 30)}),
                             ("window with a second chance", {"window_until_utc": at(0, 30), "requeue_on_missed_window": True})):
            q = self.one_slot()
            self.assertEqual(q.enqueue(self.ship("S1", 4, **limit), T0), rq.IN_SERVICE)
            q.enqueue(self.ship("H1", 1, "QUALITY_HOLD"), at(1))
            self.assertEqual((q.status("S1"), q.next_event_at()), (rq.WAITING, at(2)), label)
            twin = rq.ResourceQueue.from_snapshot_bytes(q.snapshot_bytes())
            for each in (q, twin):
                each.advance_to(at(9))
                self.assertEqual(names(each.events_of("S1")), [
                    ("ENQUEUED", "S1", "16:00"), ("STARTED", "S1", "16:00"), ("PREEMPTED", "S1", "17:00"), ("REQUEUED", "S1", "17:00"),
                    ("STARTED", "S1", "18:00"), ("COMPLETED", "S1", "21:00")], f"work that had started left by its {label}")
                self.assertEqual(each.accounting_problems(), [])

    def test_the_time_a_request_is_served_is_no_wait_and_no_wait_is_charged_twice(self):
        q = self.one_slot(free_wait=6 * rq.HOUR, escalate_after={"STANDARD": 5 * rq.HOUR})
        q.enqueue(self.ship("V1", 20), T0)
        q.enqueue(self.ship("H1", 1, "QUALITY_HOLD"), at(8))
        q.advance_to(at(9))
        started = [event["detail"] for event in q.events_of("V1") if event["event"] == rq.STARTED]
        self.assertEqual([(row["waited_micros"], row["chargeable_wait_micros"]) for row in started], [(0, 0), (rq.HOUR, 0)],
                         "eight hours at the berth were charged as a wait")
        self.assertNotIn(rq.ESCALATED, [event["event"] for event in q.events_of("V1")], "a request escalated by the time it was served")
        q.enqueue(self.ship("H2", 8, "SAFETY"), at(10))  # a wait of nine hours in all, three of them past the free time
        q.enqueue(self.ship("H3", 1, "TRIP"), at(19))    # one more hour, all of it past the free time
        q.advance_to(at(60))
        started = [event["detail"] for event in q.events_of("V1") if event["event"] == rq.STARTED]
        self.assertEqual([(row["waited_micros"] // rq.HOUR, row["chargeable_wait_micros"] // rq.HOUR) for row in started],
                         [(0, 0), (1, 0), (9, 3), (10, 1)], "a wait that an earlier start charged was charged again")
        self.assertEqual(sum(row["chargeable_wait_micros"] for row in started), rq.chargeable_wait_micros(10 * rq.HOUR, 6 * rq.HOUR))
        self.assertEqual([name for name in names(q.events_of("V1")) if name[0] == rq.ESCALATED], [("ESCALATED", "V1", "06:00")],
                         "the wait passes five hours at 06:00, four hours into the second wait")
        self.assertEqual((q.status("V1"), q.accounting_problems()), (rq.COMPLETED, []))
        q.requests["V1"]["waited_micros"] += 1
        self.assertEqual(q.accounting_problems(), ["V1: its wait is not the time its events say it spent in the queue"],
                         "a wait that its events do not give was not reported")

    def test_the_record_says_when_work_that_had_started_left_as_if_it_never_had(self):
        q = self.one_slot()
        q.enqueue(self.ship("S1", 4), T0)
        q.enqueue(self.ship("H1", 1, "QUALITY_HOLD"), at(1))
        item = q.requests["S1"]
        q._event(rq.TIMED_OUT, item, q.now)
        item.update(status=rq.TIMED_OUT, waiting_since_micros=None)
        self.assertIn("S1: a request that had started left as if it never had", q.accounting_problems(),
                      "work that had started timed out and the record did not say so")

    def test_a_request_that_balks_or_runs_out_of_patience_leaves_with_an_event(self):
        q = queue()
        for name in ("T1", "T2", "T3"):
            q.enqueue(self.truck(name), T0)
        self.assertEqual(q.enqueue(self.truck("T4", balk_at_waiting=1), T0), rq.BALKED)
        self.assertEqual(names(q.events_of("T4")), [("BALKED", "T4", "16:00")])
        self.assertEqual(q.enqueue(self.truck("T5", balk_at_waiting=2), T0), rq.WAITING)
        q.enqueue(self.truck("T6", patience_micros=45 * rq.MINUTE), T0)
        q.enqueue(self.truck("T7", patience_micros=45 * rq.MINUTE + 1), T0)
        self.assertEqual(q.next_event_at(), at(0, 45))
        q.advance_to(at(4))
        self.assertEqual(q.status("T6"), rq.TIMED_OUT, "the slot that opens at its deadline comes too late")
        self.assertEqual(names(q.events_of("T6"))[-1], ("TIMED_OUT", "T6", "16:45"), "a request ran out of patience without an event")
        self.assertEqual(q.events_of("T6")[-1]["detail"], {"waited_micros": 45 * rq.MINUTE}, "patience ends at its last instant")
        self.assertEqual(q.status("T7"), rq.TIMED_OUT)
        self.assertEqual(q.events_of("T7")[-1]["detail"], {"waited_micros": 45 * rq.MINUTE + 1})
        self.assertEqual(q.accounting_problems(), [])
        self.assertTrue(rq.left_waiting(10, 0, 10) and not rq.left_waiting(9, 0, 10) and not rq.left_waiting(10**9, 0, None))

    def test_a_missed_window_is_an_event_and_a_requeued_request_keeps_its_place_and_its_wait(self):
        q = queue()
        for name in ("T1", "T2"):
            q.enqueue(self.truck(name), T0)
        q.enqueue(self.truck("T3", window_until_utc=at(0, 45)), T0)
        q.enqueue(self.truck("T4", window_until_utc=at(0, 30), requeue_on_missed_window=True), T0)
        q.enqueue(self.truck("T5", not_before_utc=at(3), window_until_utc=at(3, 30)), T0)
        q.advance_to(at(6))
        self.assertEqual(q.status("T3"), rq.MISSED_WINDOW, "the window is half-open: a slot at its end is too late")
        self.assertEqual(names(q.events_of("T4")), [("ENQUEUED", "T4", "16:00"), ("MISSED_WINDOW", "T4", "16:30"),
                                                    ("REQUEUED", "T4", "16:30"), ("STARTED", "T4", "16:45"), ("COMPLETED", "T4", "17:30")],
                         "a window that closed was not reported at the instant it closed")
        started = [event for event in q.events_of("T4") if event["event"] == rq.STARTED][0]["detail"]
        self.assertEqual((started["waited_micros"], started["chargeable_wait_micros"]), (45 * rq.MINUTE, 0))
        self.assertEqual(names(q.events_of("T5"))[1], ("STARTED", "T5", "19:00"))
        self.assertTrue(rq.may_start(5, 5, 6) and not rq.may_start(6, 5, 6) and not rq.may_start(4, 5, None),
                        "a request may start only inside its half-open window")
        self.assertEqual((rq.chargeable_wait_micros(3 * rq.HOUR, 2 * rq.HOUR), rq.chargeable_wait_micros(rq.HOUR, 2 * rq.HOUR)), (rq.HOUR, 0))
        self.assertEqual(q.accounting_problems(), [])

    def test_a_wait_past_the_free_time_is_chargeable(self):
        q = queue()
        ship = lambda name: rq.request(name, "BERTH-01", service_micros=8 * rq.HOUR, source_ref="NOR-" + name)
        q.enqueue(ship("V1"), T0)
        q.enqueue(ship("V2"), T0)
        q.advance_to(at(17))
        started = [event for event in q.events_of("V2") if event["event"] == rq.STARTED][0]
        self.assertEqual(started["detail"]["waited_micros"], 8 * rq.HOUR)
        self.assertEqual(started["detail"]["chargeable_wait_micros"], 2 * rq.HOUR, "laytime runs from the notice plus six hours")

    def test_a_waiting_request_escalates_once_and_stays_in_the_queue(self):
        q = queue()
        for name in ("S1", "S2", "S3"):
            q.enqueue(self.sample(name, hours=6), T0)
        q.enqueue(self.sample("R1", "RUSH", 6), T0)
        q.enqueue(self.sample("R2", "RUSH", 1), T0)
        q.advance_to(at(13))
        self.assertEqual([entry for entry in names(q.events) if entry[0] == rq.ESCALATED],
                         [("ESCALATED", "R2", "18:00"), ("ESCALATED", "S3", "22:00")], "a request escalates once")
        self.assertEqual((q.status("R2"), q.status("S3")), (rq.COMPLETED, rq.COMPLETED))

    def test_maintenance_waits_for_its_permit_lead_and_for_the_daily_cap_of_its_craft(self):
        craft = sorted(SLICE["craft_daily_caps"])[0]
        cap = SLICE["craft_daily_caps"][craft]
        q = rq.ResourceQueue("main", [rq.resource("MAINT", "MAINTENANCE", ["STANDARD"] * (cap + 1), shortest=12 * rq.HOUR,
                                                  longest=12 * rq.HOUR, lead=2 * rq.HOUR, daily_caps={craft: cap})], T0)
        for index in range(cap + 1):
            q.enqueue(rq.request(f"W{index}", "MAINT", service_micros=12 * rq.HOUR, source_ref="WO", group=craft), T0)
        self.assertEqual({q.status(name) for name in q.requests}, {rq.WAITING}, "nothing starts before the permit lead")
        q.advance_to(at(2))
        self.assertEqual(sorted(q.status(f"W{index}") for index in range(cap + 1)), [rq.IN_SERVICE] * cap + [rq.WAITING],
                         "more work started than the daily cap of the craft allows")
        day_end = world_calendar.business_day_bounds(world_calendar.business_day_of(at(2)))[1]
        self.assertEqual(q.next_event_at(), day_end, "the cap opens again when the next business day starts")
        q.advance_to(day_end)
        self.assertEqual(q.status(f"W{cap}"), rq.IN_SERVICE)
        with self.assertRaisesRegex(ValueError, "names none of them"):
            q.enqueue(rq.request("WX", "MAINT", service_micros=12 * rq.HOUR, source_ref="WO"), day_end)

    def test_a_request_the_resource_cannot_take_is_refused_before_it_is_recorded(self):
        q = queue()
        sound = self.truck("T1")
        for change in ({"resource_id": "RACK-TERM-09"}, {"service_micros": 30 * rq.MINUTE}, {"service_micros": True},
                       {"priority_class": "URGENT"}, {"priority_class": ["RUSH"]}, {"units": 0}, {"patience_micros": 0},
                       {"balk_at_waiting": -1}, {"window_until_utc": "2026-05-06"}, {"requeue_on_missed_window": 1},
                       {"request_id": " T1"}, {"source_ref": ""}, {"group": ""}, {"extra": 1}):
            with self.assertRaises(ValueError, msg=change):
                q.enqueue({**sound, **change}, T0)
        with self.assertRaisesRegex(ValueError, "at most 4"):
            q.enqueue(rq.request("C1", "RAIL-RACK-01", service_micros=8 * rq.HOUR, source_ref="RAIL", units=5), T0)
        self.assertEqual(q.requests, {})
        q.enqueue(sound, T0)
        with self.assertRaisesRegex(ValueError, "already on this queue"):
            q.enqueue(sound, T0)
        with self.assertRaisesRegex(ValueError, "before the time"):
            q.enqueue(self.truck("T2"), "2026-05-06T15:59:59.999999Z")
        with self.assertRaises(ValueError):
            q.advance_to("2026-05-06T15:00:00.000000Z")

    def test_the_snapshot_restores_the_same_queue_and_edited_bytes_are_refused(self):
        q = queue()
        for name in ("S1", "S2", "S3"):
            q.enqueue(self.sample(name), T0)
        q.enqueue(self.sample("H1", "QUALITY_HOLD", 1), at(0, 30))
        q.enqueue(self.truck("T1", balk_at_waiting=0), at(1))
        data = q.snapshot_bytes()
        twin = rq.ResourceQueue.from_snapshot_bytes(data)
        self.assertEqual(twin.snapshot_bytes(), data)
        q.advance_to(at(30))
        twin.advance_to(at(30))
        self.assertEqual(twin.snapshot_bytes(), q.snapshot_bytes())
        fork = rq.ResourceQueue.from_snapshot_bytes(data, "what-if")
        self.assertEqual((fork.branch_id, fork.state_digest() == rq.ResourceQueue.from_snapshot_bytes(data).state_digest()), ("what-if", False))
        record = json.loads(data)
        del record["state_digest"]

        def resealed(change) -> bytes:
            edited = copy.deepcopy(record)
            change(edited)
            return rq._canonical({**edited, "state_digest": rq._digest(edited)})

        self.assertEqual(rq.ResourceQueue.from_snapshot_bytes(resealed(lambda r: None)).snapshot_bytes(), data)
        by_id = {item["request_id"]: index for index, item in enumerate(record["requests"])}
        edits = {
            "a request dropped from the queue": lambda r: r["requests"].pop(by_id["S3"]),
            "an event dropped from the log": lambda r: r["events"].pop(),
            "a waiting request marked completed": lambda r: r["requests"][by_id["S3"]].update(status="COMPLETED", remaining_micros=0),
            "two requests in one slot": lambda r: r["requests"][by_id["S1"]].update(serving_slot=r["requests"][by_id["H1"]]["serving_slot"]),
            "a standard sample in the rush lane": lambda r: r["requests"][by_id["S1"]].update(serving_slot=2),
            "an arrival counter set back": lambda r: r.update(arrivals=r["arrivals"] - 1),
            "a request ahead of its arrival": lambda r: r["requests"][by_id["S3"]].update(enqueued_at_micros=10**18),
            "a wait that was made shorter": lambda r: r["requests"][by_id["S3"]].update(waiting_since_micros=r["requests"][by_id["S3"]]["waiting_since_micros"] + 1),
            "a waiting request without the start of its wait": lambda r: r["requests"][by_id["S3"]].update(waiting_since_micros=None),
            "a wait nobody had": lambda r: r["requests"][by_id["S1"]].update(waited_micros=5),
            "an unknown field": lambda r: r.update(extra=1),
        }
        for label, change in edits.items():
            with self.assertRaises(ValueError, msg=label):
                rq.ResourceQueue.from_snapshot_bytes(resealed(change))
        with self.assertRaises(ValueError):
            rq.ResourceQueue.from_snapshot_bytes(data[:-1] + b" }")

    @settings(max_examples=60, deadline=None)
    @given(st.lists(st.tuples(st.integers(0, 600), st.sampled_from(sorted(rq.PRIORITY)), st.integers(1, 6),
                              st.one_of(st.none(), st.integers(1, 300)), st.one_of(st.none(), st.integers(0, 3)),
                              st.one_of(st.none(), st.integers(0, 400)), st.booleans()), max_size=14),
           st.integers(0, 1000))
    def test_no_request_is_dropped_whatever_arrives(self, arrivals, cut):
        q = queue()
        clock = 0
        for index, (gap, priority, hours, patience, balk, window, again) in enumerate(arrivals):
            clock += gap
            q.enqueue(rq.request(f"S{index}", "LAB-REF-A", service_micros=hours * rq.HOUR, source_ref="LOT", priority_class=priority,
                                 patience_micros=None if patience is None else patience * rq.MINUTE, balk_at_waiting=balk,
                                 window_until_utc=None if window is None else at(0, clock + window), requeue_on_missed_window=again),
                      at(0, clock))
            self.assertEqual(q.accounting_problems(), [])
        q.advance_to(at(0, clock + cut))
        twin = rq.ResourceQueue.from_snapshot_bytes(q.snapshot_bytes())
        q.advance_to(at(400))
        twin.advance_to(at(400))
        self.assertEqual(q.snapshot_bytes(), twin.snapshot_bytes(), "a queue that was saved and restored goes on the same way")
        self.assertEqual(q.accounting_problems(), [])
        self.assertEqual(len(q.requests), len(arrivals))
        self.assertTrue(all(q.status(name) in rq.TERMINAL for name in q.requests), "after 400 hours every request has left with a record")
        for name in q.requests:
            happened = [event["event"] for event in q.events_of(name)]
            if rq.STARTED in happened:
                self.assertEqual(happened[-1], rq.COMPLETED, "work that had started was not finished")
        self.assertIsNone(q.next_event_at())


# ---------------------------------------------------------------------------------------------
# The durable finance outbox
# ---------------------------------------------------------------------------------------------


class Finance:
    """A finance system that fails the way the test says."""

    def __init__(self, failures=()):
        self.failures, self.posted = list(failures), []

    def __call__(self, request):
        if self.failures:
            failure = self.failures.pop(0)
            if isinstance(failure, BaseException):
                raise failure
            if failure is not None:
                return failure
        self.posted.append(request["idempotency_key"])
        return {"finance_posting_id": f"FIN-{len(self.posted)}"}


class FinanceOutboxTests(WithDatabase):
    def test_the_outbox_lives_in_the_write_ahead_database_of_the_inbox_service(self):
        inbox = AtomicStagingInboxService(self.db)
        self.addCleanup(inbox.close)
        box = fo.FinanceOutbox.beside(inbox, "main")
        self._open.append(box)
        self.assertEqual(box.conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        box.enqueue("k1", {"entry_id": "JE-1"})
        tables = {row[0] for row in sqlite3.connect(self.db).execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"finance_outbox_v2", "inbox_receipts", "silver_staging"} <= tables)

    def test_the_same_key_and_payload_is_one_row_and_another_payload_is_refused(self):
        box = self.outbox()
        first, again = box.enqueue("k1", {"entry_id": "JE-1", "cents": 5}), box.enqueue("k1", {"cents": 5, "entry_id": "JE-1"})
        self.assertEqual(first, again)
        with self.assertRaisesRegex(fo.OutboxError, "another payload", msg="an idempotency key took a second payload"):
            box.enqueue("k1", {"entry_id": "JE-1", "cents": 6})
        for key, payload in (("", {}), (" k", {}), ("k2", []), ("k2", {"x": float("nan")}), ("k2", {"x": (1, 2)}), ("k2", {1: 2})):
            with self.assertRaises(fo.OutboxError, msg=(key, payload)):
                box.enqueue(key, payload)
        self.assertEqual(box.counts(), {"PENDING": 1, "POSTED": 0, "DEAD_LETTERED": 0})
        self.assertEqual(box.head(), {"sequence": 1, "row_sha256": first["row_sha256"]})

    def test_a_transient_error_keeps_the_order_and_any_other_error_dead_letters_the_row(self):
        box = self.outbox()
        for index in (1, 2, 3, 4):
            box.enqueue(f"k{index}", {"entry_id": f"JE-{index}"})
        finance = Finance([ConnectionError("down")])
        self.assertEqual([(o["idempotency_key"], o["status"]) for o in box.deliver(finance)], [("k1", "PENDING")],
                         "a row overtook the row that could not be sent")
        self.assertEqual(finance.posted, [], "nothing overtakes the row that could not be sent")
        finance = Finance([None, ValueError("account closed"), {"status": "ok"}, TimeoutError("slow")])
        outcomes = box.deliver(finance)
        status = {o["idempotency_key"]: o["status"] for o in outcomes}
        self.assertEqual(status.get("k2"), "DEAD_LETTERED", "an error that is not transient was tried again")
        self.assertEqual(status.get("k3"), "DEAD_LETTERED", "an answer without a posting identifier was taken as posted")
        self.assertEqual([(o["idempotency_key"], o["status"]) for o in outcomes],
                         [("k1", "POSTED"), ("k2", "DEAD_LETTERED"), ("k3", "DEAD_LETTERED"), ("k4", "PENDING")])
        self.assertEqual([row["last_error"] for row in box.dead_letters()],
                         ["NON_TRANSIENT: ValueError", "NO_POSTING_ID: the finance system gave no posting identifier"])
        self.assertEqual(box.deliver(Finance())[0]["status"], "POSTED")
        self.assertEqual(box.counts(), {"PENDING": 0, "POSTED": 2, "DEAD_LETTERED": 2})
        self.assertEqual([row["attempts"] for row in box.rows()], [2, 1, 1, 2])
        self.assertEqual(box.deliver(Finance()), [], "a posted or dead-lettered row is not sent again")
        self.assertEqual(fo.chain_problems("main", box.rows()), [])

    def test_rows_survive_a_process_that_stops_without_closing_the_database(self):
        box = fo.FinanceOutbox(self.db, "main")
        box.enqueue("k1", {"entry_id": "JE-1"})
        box.enqueue("k2", {"entry_id": "JE-2"})
        box.deliver(Finance())
        head = box.head()
        copied = str(Path(self.folder) / "crashed")
        shutil.copytree(self.folder, copied, ignore=shutil.ignore_patterns("crashed"))  # the files as a crash leaves them
        self.assertTrue((Path(copied) / "branch.sqlite-wal").exists(), "the rows are still in the write-ahead log")
        survivor = fo.recovered(str(Path(copied) / "branch.sqlite"), "main", head)
        self._open.append(survivor)
        self.assertEqual([row["status"] for row in survivor.rows()], ["POSTED", "POSTED"])
        self.assertEqual(survivor.head(), head)
        box.close()

    def test_a_restored_database_without_the_recorded_tail_raises_recovery_gap(self):
        box = self.outbox()
        box.enqueue("k1", {"entry_id": "JE-1"})
        box.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        backup = str(Path(self.folder) / "backup.sqlite")
        shutil.copyfile(self.db, backup)
        box.enqueue("k2", {"entry_id": "JE-2"})
        box.enqueue("k3", {"entry_id": "JE-3"})
        head = box.head()
        box.require_tail(head)
        box.require_tail({"sequence": 2, "row_sha256": box.rows()[1]["row_sha256"]})
        with self.assertRaises(fo.RecoveryGap, msg="a restored database without the recorded tail was accepted") as caught:
            fo.recovered(backup, "main", head)
        self.assertEqual(caught.exception.code, "RECOVERY_GAP")
        self.assertIn("RECOVERY_GAP: the checkpoint recorded outbox row 3 of Branch main, and the restored database ends at row 1",
                      str(caught.exception))
        with self.assertRaisesRegex(fo.RecoveryGap, "is not the row the checkpoint recorded",
                                    msg="a tail row of other content was accepted"):
            box.require_tail({"sequence": 3, "row_sha256": "0" * 64})
        with self.assertRaises(fo.RecoveryGap):
            self.outbox("other").require_tail(head)
        for wrong in (None, {}, {"sequence": -1, "row_sha256": "x"}, {"sequence": "3", "row_sha256": head["row_sha256"]},
                      {"sequence": 0, "row_sha256": head["row_sha256"]}):
            with self.assertRaises(fo.OutboxError, msg=wrong):
                box.require_tail(wrong)

    def test_several_rows_are_added_together_or_not_at_all(self):
        box, one_by_one = self.outbox(), self.outbox("main", str(Path(self.folder) / "single.sqlite"))
        items = [(f"k{index}", {"entry_id": f"JE-{index}"}) for index in (1, 2, 3)]
        rows = box.enqueue_all(items)
        self.assertEqual(rows, [one_by_one.enqueue(key, payload) for key, payload in items])
        self.assertEqual(box.rows(), rows)
        self.assertEqual(box.enqueue_all([]), [])
        with self.assertRaisesRegex(fo.OutboxError, "another payload"):
            box.enqueue_all([("k4", {"entry_id": "JE-4"}), ("k1", {"entry_id": "JE-9"})])
        self.assertEqual((box.rows(), self.outbox().rows()), (rows, rows), "a row was kept from a group that was refused")
        self.assertEqual([row["sequence"] for row in box.enqueue_all([items[2], ("k4", {"entry_id": "JE-4"})])], [3, 4])

    def test_an_edited_or_missing_row_breaks_the_chain(self):
        box = self.outbox()
        for index in (1, 2, 3):
            box.enqueue(f"k{index}", {"entry_id": f"JE-{index}"})
        box.conn.execute("UPDATE finance_outbox_v2 SET payload_json = ? WHERE sequence = 2", ('{"entry_id":"JE-9"}',))
        with self.assertRaisesRegex(fo.OutboxError, "row 2: the payload is not canonical JSON with its SHA-256",
                                    msg="an edited payload kept the chain"):
            box.require_tail(box.head())
        other = self.outbox("second")
        for index in (1, 2, 3):
            other.enqueue(f"k{index}", {"entry_id": f"JE-{index}"})
        other.conn.execute("DELETE FROM finance_outbox_v2 WHERE branch_id = 'second' AND sequence = 2")
        with self.assertRaisesRegex(fo.OutboxError, "row 2: the sequence is not 2"):
            other.require_tail(other.head())
        other.conn.execute("UPDATE finance_outbox_v2 SET sequence = 2 WHERE branch_id = 'second' AND sequence = 3")
        with self.assertRaisesRegex(fo.OutboxError, "row 2: the chain is broken", msg="a row was deleted, the next one took its number and nobody noticed"):
            other.require_tail(other.head())
        self.assertEqual(fo.row_sha256("main", 1, "k1", "a" * 64, fo.GENESIS) == fo.row_sha256("other", 1, "k1", "a" * 64, fo.GENESIS), False)

    def test_the_snapshot_restores_the_rows_in_place_and_a_fork_gets_its_own_chain(self):
        box = self.outbox()
        box.enqueue("k1", {"entry_id": "JE-1"})
        box.deliver(Finance())
        data = box.snapshot_bytes()
        box.enqueue("k2", {"entry_id": "JE-2"})
        box.deliver(Finance([ValueError("no")]))
        box.restore_in_place(data)
        self.assertEqual(box.snapshot_bytes(), data)
        child = self.outbox("what-if")
        child.adopt_fork(data)
        self.assertEqual(child.state_digest(), box.state_digest())
        self.assertNotEqual(child.head()["row_sha256"], box.head()["row_sha256"])
        self.assertEqual(fo.chain_problems("what-if", child.rows()), [])
        child.enqueue("k2", {"entry_id": "JE-2b"})
        self.assertEqual(box.snapshot_bytes(), data, "the parent does not see the rows of its fork")
        with self.assertRaisesRegex(fo.OutboxError, "empty outbox"):
            child.adopt_fork(data)
        with self.assertRaisesRegex(fo.OutboxError, "another Branch"):
            child.restore_in_place(data)
        with self.assertRaises(fo.OutboxError):
            box.restore_in_place(data.replace(b'"POSTED"', b'"PENDING"'))


# ---------------------------------------------------------------------------------------------
# The fidelity tiers
# ---------------------------------------------------------------------------------------------


def totals(mass=1000.0, **more):
    return {ft.MASS: mass, ft.CARBON: None, ft.HYDROGEN: None, ft.SULFUR: None, ft.ENERGY: None, **more}


def handoff(before=None, after=None, **more):
    values = {"gl_imbalance_before_cents": 0, "gl_imbalance_after_cents": 0, "pending_before_sha256": "a" * 64,
              "pending_after_sha256": "a" * 64, **more}
    return ft.handoff_record(at_utc=T0, from_tier="R", to_tier="C", before=before or totals(), after=after or totals(), **values)


class FidelityTierTests(unittest.TestCase):
    def test_tier_r_steps_one_hour_and_tier_c_one_minute_on_an_absolute_grid(self):
        self.assertEqual(ft.STEP_MICROS, {"R": 3_600_000_000, "C": 60_000_000})
        now = clocks.utc_z_to_micros("2026-05-06T16:20:30.000000Z")
        self.assertEqual(clocks.micros_to_utc_z(ft.next_grid(now, ft.STEP_MICROS["R"])), "2026-05-06T17:00:00.000000Z")
        self.assertEqual(clocks.micros_to_utc_z(ft.next_grid(now, ft.STEP_MICROS["C"])), "2026-05-06T16:21:00.000000Z")
        on_grid = clocks.utc_z_to_micros(T0)
        self.assertEqual(ft.next_grid(on_grid, ft.STEP_MICROS["R"]), on_grid + ft.STEP_MICROS["R"])
        periods = world_calendar.world_periods()
        first = clocks.utc_z_to_micros(world_calendar.business_day_bounds(next(world_calendar.world_business_days()))[0])
        last = clocks.utc_z_to_micros(world_calendar.month_close_at_utc(periods[-1]))
        self.assertEqual(len(periods), 36)
        self.assertEqual((last - first) % ft.STEP_MICROS["R"], 0, "the world starts and ends on the one hour grid")
        self.assertLessEqual(abs((last - first) // ft.STEP_MICROS["R"] - 26_280), 24, "36 months are about 26,280 one hour steps")

    def test_tier_c_runs_inside_a_scenario_window_and_tier_r_outside(self):
        hour = ft.STEP_MICROS["R"]
        windows = [(2 * hour, 3 * hour), (5 * hour, 7 * hour)]
        self.assertEqual([ft.tier_at(t * hour, windows) for t in (0, 2, 3, 4, 5, 6, 7)], ["R", "C", "R", "R", "C", "C", "R"])
        self.assertEqual(ft.tier_at(3 * hour - 1, windows), "C")
        self.assertEqual([ft.next_tier_change(t * hour, windows) for t in (0, 2, 3, 6, 7)], [2 * hour, 3 * hour, 5 * hour, 7 * hour, None])
        self.assertEqual(ft.next_tier_change(0, [(hour, 2 * hour), (2 * hour, 3 * hour)]), hour)
        self.assertEqual(ft.next_tier_change(hour, [(hour, 2 * hour), (2 * hour, 3 * hour)]), 3 * hour, "two windows that touch are one stretch of Tier C")
        for wrong in ([(2, 1)], [(0, 30_000_000)], [(0,)], [(0.0, 60_000_000.0)], "windows", [(True, 60_000_000)]):
            self.assertTrue(ft.window_problems(wrong), wrong)
            with self.assertRaises(ValueError):
                ft.tier_at(0, wrong)

    def test_the_master_clock_stops_at_the_earliest_boundary_after_now(self):
        self.assertEqual(ft.next_boundary(10, 100, (50, None, 30, 70)), 30)
        self.assertEqual(ft.next_boundary(10, 100, (10, 5, None)), 100, "a boundary that is not after now is left out")
        self.assertEqual(ft.next_boundary(10, 20, (50,)), 20)
        for now, target, candidates in ((10, 10, ()), (10, 9, ()), (10, 20, (15.5,)), (10.0, 20, ()), (10, 20, ("15",))):
            with self.assertRaises(ValueError):
                ft.next_boundary(now, target, candidates)

    def test_a_handoff_holds_at_the_tolerance_and_stops_the_run_just_past_it(self):
        self.assertEqual(ft.RELATIVE_TOLERANCE, {"mass_kg": 1e-6, "carbon_kg": 1e-6, "hydrogen_kg": 1e-6, "sulfur_kg": 1e-6, "energy_j": 1e-4},
                         "the handoff tolerances are not the ones the ticket fixes")
        self.assertEqual(ft.GL_TOLERANCE_CENTS, 0)
        every = dict.fromkeys(ft.RELATIVE_TOLERANCE, 1_000_000.0)
        held = handoff(every, {**every, ft.MASS: 1_000_001.0, ft.ENERGY: 1_000_100.0})
        self.assertEqual((held["status"], held["violations"], held["not_evaluated"]), (ft.PASS, [], []))
        ft.require_pass(held)
        for name, jump in ((ft.MASS, 1.01), (ft.CARBON, 1.01), (ft.HYDROGEN, -1.01), (ft.SULFUR, 1.01), (ft.ENERGY, 100.01)):
            record = handoff(every, {**every, name: every[name] + jump})
            self.assertEqual((record["status"], record["violations"]), (ft.VIOLATION, [name]), name)
            with self.assertRaisesRegex(ft.TierHandoffViolation, name):
                ft.require_pass(record)

    def test_a_number_that_is_not_finite_or_a_side_that_is_missing_is_a_violation(self):
        for after in (float("nan"), float("inf"), -float("inf"), None, "1000.0", True):
            record = handoff(totals(1000.0), totals(after))
            self.assertEqual((record["status"], record["violations"]), (ft.VIOLATION, [ft.MASS]), f"the total after is {after!r}")
        self.assertEqual(handoff(totals(None), totals(1000.0))["violations"], [ft.MASS])
        self.assertEqual(ft.relative_jump(0.0, 5e-7), 5e-7, "a total below one is measured against one")
        self.assertTrue(math.isinf(ft.relative_jump(float("nan"), 1.0)))

    def test_a_quantity_no_tier_models_is_reported_as_not_evaluated_and_never_as_a_pass(self):
        record = handoff()
        self.assertEqual(record["status"], ft.PASS)
        self.assertEqual(record["not_evaluated"], ["carbon_kg", "energy_j", "hydrogen_kg", "sulfur_kg"])
        self.assertEqual({row["quantity"]: row["status"] for row in record["quantities"]},
                         {"mass_kg": "PASS", "carbon_kg": "NOT_EVALUATED", "energy_j": "NOT_EVALUATED",
                          "hydrogen_kg": "NOT_EVALUATED", "sulfur_kg": "NOT_EVALUATED"})
        with self.assertRaises(ValueError):
            handoff({ft.MASS: 1.0}, {ft.MASS: 1.0})
        with self.assertRaises(ValueError):
            ft.handoff_record(at_utc=T0, from_tier="R", to_tier="R", before=totals(), after=totals(), gl_imbalance_before_cents=0,
                              gl_imbalance_after_cents=0, pending_before_sha256="a" * 64, pending_after_sha256="a" * 64)

    def test_the_ledger_may_move_by_zero_cents_and_the_pending_state_by_nothing(self):
        for change in ({"gl_imbalance_before_cents": 1, "gl_imbalance_after_cents": 0}, {"gl_imbalance_before_cents": -1, "gl_imbalance_after_cents": 0},
                       {"gl_imbalance_after_cents": 1}, {"gl_imbalance_after_cents": -1}, {"gl_imbalance_before_cents": 1, "gl_imbalance_after_cents": 1},
                       {"gl_imbalance_after_cents": 0.0}, {"gl_imbalance_after_cents": None}, {"gl_imbalance_after_cents": False}):
            self.assertEqual(handoff(**change)["violations"], ["gl_cents"], change)
        for change in ({"pending_after_sha256": "b" * 64}, {"pending_after_sha256": None}, {"pending_before_sha256": "", "pending_after_sha256": ""}):
            self.assertEqual(handoff(**change)["violations"], ["pending_state"], change)

    def test_a_tier_d_window_holds_only_when_every_closure_residual_is_inside_its_tolerance(self):
        sound = {"max_mass_rel_residual": 1e-6, "carbon_rel_residual": 0.0, "hydrogen_rel_residual": 3e-9,
                 "sulfur_rel_residual": 1e-7, "energy_rel_residual": 1e-4}
        record = ft.d_window_record(from_utc=T0, until_utc=at(1), residuals=sound)
        self.assertEqual((record["status"], record["tier"]), (ft.PASS, "D"))
        for name, value in (("max_mass_rel_residual", 1.0000001e-6), ("carbon_rel_residual", 2e-6), ("hydrogen_rel_residual", float("nan")),
                            ("sulfur_rel_residual", None), ("energy_rel_residual", 1.01e-4), ("energy_rel_residual", -1e-9)):
            broken = ft.d_window_record(from_utc=T0, until_utc=at(1), residuals={**sound, name: value})
            self.assertEqual((broken["status"], broken["violations"]), (ft.VIOLATION, [name]), (name, value))
            with self.assertRaises(ft.TierHandoffViolation):
                ft.require_pass(broken)
        with self.assertRaises(ValueError):
            ft.d_window_record(from_utc=T0, until_utc=at(1), residuals={"max_mass_rel_residual": 0.0})
        with self.assertRaises(ft.TierHandoffViolation, msg="a record without a status passed"):
            ft.require_pass({})

    def test_the_mass_a_tank_must_hold_follows_from_its_flows_alone(self):
        self.assertEqual(ft.expected_tank_mass(100.0, 2.0, 0.5, 0.25, 60.0, 0.0, 500.0), 175.0)
        self.assertEqual(ft.expected_tank_mass(100.0, 20.0, 0.0, 0.0, 60.0, 0.0, 500.0), 500.0, "a full tank takes no more")
        self.assertEqual(ft.expected_tank_mass(100.0, 0.0, 20.0, 0.0, 60.0, 10.0, 500.0), 10.0, "a tank is not drawn below its heel")
        self.assertTrue(ft.tank_step_holds(1_000_000.0, 1_000_001.0) and not ft.tank_step_holds(1_000_000.0, 1_000_001.1))
        for wrong in ((float("nan"), 0, 0, 0, 1, 0, 1), (1, 0, 0, 0, -1, 0, 1), (1, 0, 0, 0, 1, 2, 1), ("1", 0, 0, 0, 1, 0, 1)):
            with self.assertRaises(ValueError):
                ft.expected_tank_mass(*wrong)

    @settings(max_examples=200, deadline=None)
    @given(st.floats(min_value=-1e15, max_value=1e15, allow_nan=False, allow_infinity=False), st.integers(0, 2**32), st.integers(1, 5))
    def test_the_null_skin_gives_the_truth_exactly(self, truth, seed, steps):
        model = realism_skin.TagSensorModel(realism_skin.TagSensorPriors(tag_id="REFA.TEST.NULL.PV", eu_min=0.0, eu_max=600.0), root_seed=seed)
        self.assertTrue(model.is_null_skin())
        for _ in range(steps):
            sample = model.step(truth)
            self.assertEqual(abs(sample.measured_value - sample.truth_value), 0.0)
            self.assertEqual(sample.measured_value, truth)


# ---------------------------------------------------------------------------------------------
# The Branch: clock, commands, checkpoint, fork, quality hold
# ---------------------------------------------------------------------------------------------


def holder_of(roles, when: str, besides=()) -> tuple[str, str]:
    """Return a person of the slice who holds one of the roles at an instant, and that role."""
    for person in sorted({row["person_id"] for row in SLICE["assignments"]} - set(besides)):
        held = workforce.roles_at(SLICE, person, when) & set(roles)
        if held:
            return person, sorted(held)[0]
    raise AssertionError(f"nobody in the slice holds one of {sorted(roles)} at {when}")


LAB_ROLES = workforce.issuer_roles(SLICE, "ISSUE_RELEASE_AUTHORIZATION")
ISSUER, ISSUER_ROLE = holder_of(LAB_ROLES, at(-2))
OUTSIDER, OUTSIDER_ROLE = holder_of(set(SLICE_ROLE_NAMES := {row["role_name"] for row in SLICE["roles"]}) - set(LAB_ROLES), at(-2))
REQUESTER = sorted({row["person_id"] for row in SLICE["assignments"]} - {ISSUER, OUTSIDER})[0]


def release(lot="LOT-1", disposition="DISPATCH", **changes) -> dict:
    base = {
        "record_kind": authority.RELEASE_AUTHORIZATION, "release_authorization_id": "RA-1", "lot_id": lot,
        "disposition": disposition, "assay_result_id": "ASSAY-1", "requested_by_person_id": REQUESTER,
        "issuer_person_id": ISSUER, "issuer_role": ISSUER_ROLE, "valid_from_utc": at(-2), "valid_until_utc": None,
        "recorded_at_utc": at(-2), "revocation": None, "provenance_class": "SYNTHETIC",
    }
    return {**base, **changes}


class BranchRuntimeTests(WithDatabase):
    def clear(self, key="k-clear", lot="LOT-1", disposition="DISPATCH", ref="RA-1", when=T0, source=sa.LAB_QUALITY):
        return sa.command("CLEAR_QUALITY_HOLD", idempotency_key=key, effective_at_utc=when, source_domain=source,
                          payload={"lot_id": lot, "disposition": disposition},
                          authorization_ref={"kind": sa.RELEASE_AUTHORIZATION, "id": ref})

    def hold(self, runtime, lot="LOT-1"):
        return runtime.dispatch(sa.command("SET_QUALITY_HOLD", idempotency_key="k-hold-" + lot, effective_at_utc=T0,
                                           source_domain=sa.LAB_QUALITY, payload={"lot_id": lot, "reason": "ASSAY_PENDING"}))

    def test_the_clock_stops_at_every_boundary_and_changes_tier_at_the_scenario_window(self):
        runtime = self.runtime()
        self.assertEqual((runtime.tier_log.tier, runtime.kernel.step_seconds), ("R", 3600))
        runtime.dispatch(sa.command("REQUEST_RESOURCE", idempotency_key="k-load", effective_at_utc=T0, source_domain=sa.COMMERCIAL_CRM,
                                    payload={"request": rq.request("LOAD-1", "RACK-TERM-01", service_micros=45 * rq.MINUTE, source_ref="ORD-1")}))
        runtime.kernel.schedule_event(WorldEvent("derate", clocks.parse_utc_z(at(1, 20)), "HCU_COMPRESSOR_DERATE", {"compressor_circ_fraction": 0.8}))
        taken = runtime.advance_to(at(4))
        self.assertEqual(taken, {"R": 5, "C": 60}, "16:45 queue, 17:00 grid, 17:20 event, 18:00 window, then 60 minutes, then 20:00")
        self.assertEqual([(r["from_tier"], r["to_tier"], r["at_utc"], r["status"]) for r in runtime.tier_log.records],
                         [("R", "C", at(2), "PASS"), ("C", "R", at(3), "PASS")])
        self.assertEqual(runtime.tier_log.records[0]["not_evaluated"], ["carbon_kg", "energy_j", "hydrogen_kg", "sulfur_kg"])
        self.assertEqual((runtime.queue.status("LOAD-1"), runtime.queue.now, runtime.kernel.step_seconds),
                         (rq.COMPLETED, clocks.utc_z_to_micros(at(4)), 3600))
        self.assertEqual(runtime.kernel.state.hcu_condition, "DERATED")
        self.assertEqual(runtime.advance_to(at(4)), {"R": 0, "C": 0})
        with self.assertRaises(ValueError):
            runtime.advance_to(at(3))

    def test_a_run_that_stops_and_goes_on_is_the_same_run(self):
        whole = self.runtime("main")
        whole.advance_to(at(5))
        self.db = str(Path(self.folder) / "second.sqlite")
        stepped = self.runtime("main")
        for stop in (at(0, 7), at(1, 59), at(2), at(2, 30), at(3, 1), at(5)):
            stepped.advance_to(stop)
        self.assertEqual(stepped.tier_log.steps["C"], whole.tier_log.steps["C"])
        self.assertEqual(stepped.queue.snapshot_bytes(), whole.queue.snapshot_bytes())
        self.assertEqual(stepped.tier_log.records, whole.tier_log.records)
        for name, tank in whole.kernel.state.tanks.items():
            self.assertTrue(ft.tank_step_holds(tank.mass_kg, stepped.kernel.state.tanks[name].mass_kg), name)

    def test_every_tank_closes_each_step_at_the_mass_its_flows_give(self):
        runtime = self.runtime()
        runtime.advance_to(at(6))
        full = runtime.kernel.state.tanks["TK-201"]
        self.assertEqual(full.mass_kg, full.max_mass_kg, "the tank filled inside a step and the check still held")
        other = runtime.kernel.state.tanks["TK-301"]
        self.assertAlmostEqual(other.mass_kg, 400000.0 + 1.5 * 6 * 3600, places=6)

        original = RefineryWorldKernel.advance_to

        def leaking(kernel_self, target):
            outcome = original(kernel_self, target)
            if target > clocks.parse_utc_z(at(6)):
                kernel_self.state.tanks["TK-301"].mass_kg *= 1 - 2e-6
            return outcome

        runtime.kernel.advance_to = lambda target: leaking(runtime.kernel, target)
        with self.assertRaisesRegex(ft.TierHandoffViolation, "Tank TK-301 closed the step .* at a mass its flows do not give",
                                    msg="a tank that lost mass inside a step went unnoticed"):
            runtime.advance_to(at(7))
        with self.assertRaisesRegex(br.BranchHalted, "Tank TK-301", msg="the Branch went on after a step that did not close"):
            runtime.advance_to(at(8))

    def test_an_input_due_now_does_not_hide_a_later_one(self):
        def flow(name, when, rate):
            return WorldEvent(name, clocks.parse_utc_z(when), "TANK_FLOW_SCHEDULE", {"tank_id": "TK-301", "inflow_kg_s": rate})

        runtime = self.runtime(windows=())
        for event in (flow("now", T0, 3.0), flow("also-now", T0, 4.0), flow("later", at(0, 20), 1.0)):
            runtime.kernel.schedule_event(event)
        try:
            taken = runtime.advance_to(at(1))
        except ft.TierHandoffViolation as exc:
            self.fail(f"a sound run was stopped, because an input due now hid the next one: {exc}")
        self.assertEqual(taken, {"R": 2, "C": 0}, "the clock stops at 16:20 and at 17:00")
        self.assertAlmostEqual(runtime.kernel.state.tanks["TK-301"].mass_kg, 400000.0 + 1200 * (3.0 - 1.0) + 2400 * (1.0 - 1.0), places=6)

    def test_a_jump_at_a_change_of_tier_stops_the_run(self):
        class Jumps(br.BranchRuntime):
            factor = 1.0

            def _enter_tier(self, tier):
                super()._enter_tier(tier)
                self.kernel.state.tanks["TK-301"].mass_kg *= self.factor

        def run(factor):
            self.db = str(Path(self.folder) / f"jump-{factor}.sqlite")
            runtime = Jumps(kernel=kernel(), queue=queue(), subledger=sl.Subledger("main", "2026-05"), outbox=self.outbox(),
                            workforce_slice=SLICE, scenario_windows=[[at(2), at(3)]])
            runtime.factor = factor
            return runtime

        small = run(1 + 5e-7)
        small.advance_to(at(2, 1))
        self.assertEqual(small.tier_log.records[0]["status"], "PASS")
        large = run(1 + 2e-6)
        with self.assertRaisesRegex(ft.TierHandoffViolation, "mass_kg:TK-301", msg="a tank jumped at the change of tier and the run went on"):
            large.advance_to(at(2, 1))
        moved = handoff(mass_parts_before={"A": 600.0e6, "B": 400.0e6}, mass_parts_after={"A": 599.0e6, "B": 401.0e6})
        self.assertEqual(moved["violations"], ["mass_kg:A", "mass_kg:B"], "the total is the same and each tank moved")
        self.assertEqual(handoff(mass_parts_before={"A": 1.0}, mass_parts_after={"A": 1.0, "B": 0.5})["violations"], ["mass_kg:B"])
        self.assertEqual(large.tier_log.records, [], "a handoff that did not hold is not recorded as taken")
        self.assertEqual((large.tier_log.tier, large.kernel.step_seconds), ("R", 3600), "the Branch changed its tier at a handoff that did not hold")
        self.assertEqual((large.halted["at_utc"], large.halted["record"]["status"], large.halted["record"]["violations"]),
                         (at(2), "VIOLATION", ["mass_kg:TK-301"]), "the record of the handoff that did not hold is kept")
        for label, action in {"a step": lambda: large.advance_to(at(2, 1)), "a command": lambda: large.dispatch(receipt()),
                              "a checkpoint": large.checkpoint, "a posting": lambda: large.finance(lambda ledger: None),
                              "a Tier D window": lambda: large.run_d_window(at(2, 1), [[1.0, 0.5]])}.items():
            with self.assertRaisesRegex(br.BranchHalted, "stopped at 2026-05-06T18:00:00.000000Z", msg=f"a Branch that stopped took {label}"):
                action()

    def test_a_tier_d_window_is_logged_with_its_residuals_and_a_residual_past_tolerance_stops_the_run(self):
        runtime = self.runtime()
        sound = {"max_mass_rel_residual": 2e-9, "carbon_rel_residual": 1e-9, "hydrogen_rel_residual": 1e-9,
                 "sulfur_rel_residual": 1e-9, "energy_rel_residual": 5e-6, "t_rxr_c": [525.0]}
        schedule = [[1.0, 0.5]] * 30
        with self.assertRaisesRegex(ValueError, "inside one active scenario", msg="a Tier D window started outside a scenario"):
            runtime.run_d_window(at(0, 30), schedule, simulate=lambda *a, **k: sound)
        runtime.advance_to(at(2))
        record = runtime.run_d_window(at(2, 30), schedule, simulate=lambda u, dt_seconds: sound)
        self.assertEqual((record["status"], record["tier"], record["from_utc"], record["until_utc"]), ("PASS", "D", at(2), at(2, 30)))
        self.assertEqual(runtime.tier_log.records[-1], record)
        for wrong_until, wrong_schedule in ((at(3, 30), [[1.0, 0.5]] * 90), (at(2, 30), schedule[:-1]), (at(2), [])):
            with self.assertRaises(ValueError):
                runtime.run_d_window(wrong_until, wrong_schedule, simulate=lambda u, dt_seconds: sound)
        self.assertEqual(len([r for r in runtime.tier_log.records if r.get("tier") == "D"]), 1)
        checkpoint = runtime.checkpoint()
        for name in ft.D_WINDOW_RESIDUALS:
            again = br.BranchRuntime.restore(checkpoint, outbox_db_path=self.db, workforce_slice=SLICE)
            self._open.append(again.outbox)
            with self.assertRaisesRegex(ft.TierHandoffViolation, name):
                again.run_d_window(at(2, 30), schedule, simulate=lambda u, dt_seconds, name=name: {**sound, name: 2e-4})
            self.assertEqual((again.halted["record"]["violations"], len(again.tier_log.records)), ([name], len(runtime.tier_log.records)))
            with self.assertRaises(br.BranchHalted, msg="the Branch went on after a Tier D window that did not hold"):
                again.advance_to(at(2, 30))

    def test_every_draw_comes_from_the_kernel_and_a_fork_draws_the_same_numbers(self):
        runtime = self.runtime()
        first = [runtime.draw_uniform("lab/scatter"), runtime.draw_uniform("lab/scatter"), runtime.draw_uniform("rack/arrivals")]
        self.assertEqual(runtime.kernel.state.stream_positions, {"lab/scatter": 2, "rack/arrivals": 1})
        self.db = str(Path(self.folder) / "again.sqlite")
        again = self.runtime()
        self.assertEqual([again.draw_uniform("rack/arrivals"), again.draw_uniform("lab/scatter"), again.draw_uniform("lab/scatter")],
                         [first[2], first[0], first[1]], "a stream does not depend on the draws of another stream")

    def test_no_runtime_module_reads_the_host_clock_or_another_source_of_chance(self):
        banned = {"random", "time", "secrets", "uuid", "simpy", "mesa", "idaes", "eventsourcing", "stockpyl", "helics", "python_accounting"}
        for name in RUNTIME_PATHS:
            tree = ast.parse((ROOT / name).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                imported = [alias.name.split(".")[0] for alias in node.names] if isinstance(node, ast.Import) else \
                    [(node.module or "").split(".")[0]] if isinstance(node, ast.ImportFrom) else []
                self.assertFalse(set(imported) & banned, (name, imported))
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                        and node.func.attr in ("now", "utcnow", "today", "urandom", "time", "monotonic", "perf_counter"):
                    self.fail(f"{name} reads the host clock or the host's randomness: {node.func.attr}")
        for name in COMPANION_MODULES:
            tree = ast.parse((ROOT / "integration" / "v2" / f"{name}.py").read_text(encoding="utf-8"))
            imported = {(node.module or "").split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)} | \
                {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
            self.assertFalse(imported & {"numpy", "casadi", "generators"}, name)
        check = (ROOT / "scripts" / "check.sh").read_text(encoding="utf-8").lower()
        for package in ("idaes", "eventsourcing", "mesa", "stockpyl", "helics", "simpy", "python-accounting"):
            self.assertNotIn(package, check, package)

    def test_a_domain_writes_only_its_own_parts_and_commercial_reads_credit_as_a_copy(self):
        runtime = self.runtime()
        self.assertIs(runtime.own(sa.FINANCE_GL, "subledger"), runtime.subledger)
        self.assertIs(runtime.own(sa.PLANT_PHYSICS, "kernel"), runtime.kernel)
        self.assertIs(runtime.own(sa.LAB_QUALITY, "lab"), runtime.lab)
        for domain, name in ((sa.COMMERCIAL_CRM, "subledger"), (sa.LAB_QUALITY, "quality_holds"), (sa.PLANT_PHYSICS, "lab"),
                             (sa.FINANCE_GL, "kernel"), ("finance_gl", "subledger"), (sa.FINANCE_GL, "no_such_part"),
                             (sa.PLANT_PHYSICS, "paired_transfer"), (None, "subledger")):
            with self.assertRaisesRegex(br.SingleWriterViolation, "sends a command", msg=f"{domain} was handed {name}"):
                runtime.own(domain, name)
        self.assertEqual(set(br.OWNERS.values()) <= set(sa.DOMAINS), True)
        runtime.own(sa.FINANCE_GL, "subledger").set_credit_limit("CUST-07", 100_000)
        status = runtime.credit_status("CUST-07")
        status["limit_cents"] = 10**12
        self.assertEqual(runtime.credit_status("CUST-07")["limit_cents"], 100_000)
        decided = runtime.dispatch(sa.command("RESERVE_CREDIT", idempotency_key="k-credit", effective_at_utc=T0, source_domain=sa.COMMERCIAL_CRM,
                                              payload={"order_id": "ORD-1", "customer_id": "CUST-07", "order_cents": 150_000}))
        self.assertEqual((decided["status"], decided["effects"]["status"], decided["effects"]["decision"]), (sa.APPLIED, "HELD", "DENY"))
        refused = runtime.dispatch(sa.command("RESERVE_CREDIT", idempotency_key="k-credit-2", effective_at_utc=T0, source_domain=sa.FINANCE_GL,
                                              payload={"order_id": "ORD-2", "customer_id": "CUST-07", "order_cents": 1}))
        self.assertEqual(refused["status"], sa.REJECTED)

    def test_a_movement_posts_its_entry_and_its_outbox_row_together_or_not_at_all(self):
        runtime = self.runtime()
        applied = runtime.dispatch(receipt())
        self.assertEqual((applied["status"], applied["effects"]["cost_status"], applied["effects"]["outbox_sequences"]), (sa.APPLIED, "VALUED", [1]),
                         "a movement posted its entry without its outbox row")
        self.assertEqual([row["idempotency_key"] for row in runtime.outbox.rows()], ["movement:M1"], "the outbox holds one row for the entry")
        self.assertEqual(runtime.outbox.rows()[0]["idempotency_key"], "movement:M1")
        before = runtime.checkpoint().to_bytes()
        def disk_full(key, payload):
            raise sqlite3.OperationalError("database or disk is full")

        runtime.outbox.enqueue = disk_full
        failed = runtime.dispatch(receipt("k-m2", "M2"))
        self.assertEqual((failed["status"], failed["reasons"]), (sa.ROLLED_BACK, ["handler: OperationalError: database or disk is full"]))
        del runtime.outbox.enqueue
        self.assertNotIn("JE-M2", [entry["entry_id"] for entry in runtime.subledger.entries])
        after = runtime.checkpoint()
        self.assertEqual({name: data for name, data in after.components.items() if name != "command_bus"},
                         {name: data for name, data in br.BranchCheckpoint.from_bytes(before).components.items() if name != "command_bus"})
        unknown = runtime.dispatch(receipt("k-m3", "M3", cost=None))
        self.assertEqual((unknown["effects"]["cost_status"], unknown["effects"]["outbox_sequences"]), ("UNKNOWN_COST", []))
        self.assertEqual(runtime.subledger.close_period("2026-05")["status"], sl.BLOCKED)
        for payload in ({"kind": "ISSUE", "unit_cost_cents": 5}, {"kind": "TRANSFER"}, {"quantity": 1.5}, {"quantity": "6/4"}):
            wrong = receipt("k-bad", "M9")
            wrong["payload"].update(payload)
            self.assertEqual(runtime.dispatch(wrong)["status"], sa.ROLLED_BACK, payload)

    def test_finance_posts_its_own_entries_with_their_outbox_rows(self):
        runtime = self.runtime()
        same = lambda: self.assertEqual([entry["idempotency_key"] for entry in runtime.subledger.entries],
                                        [row["idempotency_key"] for row in runtime.outbox.rows()], "an entry has no outbox row")
        runtime.dispatch(receipt("k-m1", "M1", cost=None))
        runtime.dispatch(receipt("k-m2", "M2"))
        self.assertEqual(runtime.outbox.rows(), [], "both receipts wait for the cost of the first")
        posted = runtime.finance(lambda ledger: ledger.resolve_cost("HOLD-M1", 40))
        self.assertEqual([entry["entry_id"] for entry in posted], ["JE-M1", "JE-M2"])
        same()

        def entry(name, cents, kind="FINAL", reverses=None):
            debit, credit = (max(cents, 0), max(-cents, 0))
            return {"entry_id": name, "idempotency_key": "key:" + name, "branch_id": "main", "period": "2026-05", "effective_at_utc": T0,
                    "kind": kind, "currency": "USD", "reverses": reverses, "source_ref": "INV-1", "provenance_class": "SYNTHETIC",
                    "lines": [{"account": "1200-ACCOUNTS-RECEIVABLE:CUST-07", "debit_cents": debit, "credit_cents": credit},
                              {"account": "4000-REVENUE", "debit_cents": credit, "credit_cents": debit}]}

        runtime.finance(lambda ledger: ledger.post(entry("P", 100, "PROVISIONAL")))
        runtime.finance(lambda ledger: ledger.finalize("P", entry("R", -100, "REVERSAL", "P"), entry("F", 120)))
        same()

        def half(ledger):
            ledger.post(entry("G", 5))
            ledger.post(entry("G", 6))

        with self.assertRaisesRegex(sl.SubledgerError, "used for another entry"):
            runtime.finance(half)
        same()
        self.assertEqual(runtime.subledger.entries[-1]["entry_id"], "G")
        sound = runtime.checkpoint()
        restored = br.BranchRuntime.fork(sound, "what-if", outbox_db_path=self.db, workforce_slice=SLICE)
        self._open.append(restored.outbox)
        self.assertEqual(restored.checkpoint().manifest["outbox_head"]["sequence"], 6)
        entries, rows = runtime.subledger.entries, runtime.outbox.rows()
        self.assertEqual(br.BranchRuntime._outbox_problems(entries, rows), [])
        other = [{**rows[0], "payload_json": rows[1]["payload_json"]}, *rows[1:]]
        self.assertEqual(br.BranchRuntime._outbox_problems(entries, other), ["the outbox row of JE-M1 holds another entry"],
                         "a row that holds another entry was not reported")

        runtime.own(sa.FINANCE_GL, "subledger").post(entry("H", 7))
        with self.assertRaisesRegex(br.CheckpointError, "do not hold the same entries", msg="an entry without an outbox row was sealed"):
            runtime.checkpoint()
        restored.outbox.enqueue("key:X", {"entry_id": "X"})
        with self.assertRaisesRegex(br.CheckpointError, "do not hold the same entries", msg="an outbox row without an entry was sealed"):
            restored.checkpoint()

    def test_a_posting_whose_row_cannot_be_written_stops_the_branch(self):
        runtime = self.runtime()

        def disk_full(items):
            raise sqlite3.OperationalError("database or disk is full")

        runtime.dispatch(receipt("k-m1", "M1", cost=None))
        runtime.outbox.enqueue_all = disk_full
        with self.assertRaises(sqlite3.OperationalError):
            runtime.finance(lambda ledger: ledger.resolve_cost("HOLD-M1", 40))
        del runtime.outbox.enqueue_all
        with self.assertRaisesRegex(br.BranchHalted, "no outbox row", msg="the Branch went on with an entry that has no outbox row"):
            runtime.dispatch(receipt("k-m2", "M2"))

        self.db = str(Path(self.folder) / "undone.sqlite")
        runtime = self.runtime()
        runtime.dispatch(receipt("k-m1", "M1", cost=None))
        runtime.dispatch(receipt("k-m2", "M2"))
        before, ledger = runtime.subledger.snapshot_bytes(), runtime.subledger

        def everything(books):
            books.set_credit_limit("CUST-07", 1_000)
            books.reserve_credit(order_id="ORD-1", customer_id="CUST-07", order_cents=5, at_utc=T0)
            books.receive(movement_id="M3", product="ULSD", quantity=1, unit_cost_cents=None, effective_at_utc=T0, source_ref="RUN-1",
                          provenance_class="SYNTHETIC")
            books.resolve_cost("HOLD-M1", 40)

        runtime.outbox.enqueue_all = disk_full
        with self.assertRaises(sqlite3.OperationalError):
            runtime.finance(everything)
        self.assertIs(runtime.subledger, ledger)
        self.assertEqual(ledger.snapshot_bytes(), before, "an entry whose outbox row could not be written stayed in the subledger")
        self.assertEqual([posted["entry_id"] for posted in ledger.resolve_cost("HOLD-M1", 40)], ["JE-M1", "JE-M2"],
                         "a subledger that was put back does not go on as before")

    def test_rows_written_after_the_checkpoint_wait_until_their_entries_are_posted_again(self):
        runtime = self.runtime()
        runtime.dispatch(receipt())
        checkpoint = runtime.checkpoint()
        runtime.dispatch(receipt("k-m2", "M2"))
        runtime.dispatch(receipt("k-m3", "M3"))
        chain = runtime.outbox.rows()
        runtime.outbox.close()
        again = br.BranchRuntime.restore(checkpoint, outbox_db_path=self.db, workforce_slice=SLICE)
        self._open.append(again.outbox)
        finance = Finance()
        again.outbox.deliver(finance)
        self.assertEqual(finance.posted, ["movement:M1"], "a row was delivered whose entry the journal does not hold")
        self.assertEqual([row["idempotency_key"] for row in again.outbox.rows_to_post_again()], ["movement:M2", "movement:M3"],
                         "a restore lost rows the finance system may have")
        self.assertEqual(again.checkpoint().manifest["outbox_head"], checkpoint.manifest["outbox_head"])
        self.assertEqual(again.outbox.counts(), {"PENDING": 0, "POSTED": 1, "DEAD_LETTERED": 0})
        for wrong in (receipt("k-m9", "M9"), receipt("k-m3", "M3")):
            refused = again.dispatch(wrong)
            self.assertEqual(refused["status"], sa.ROLLED_BACK, "another entry was posted before the ones the database already holds")
            self.assertIn("posts the entry of row 2 again before any other new entry", refused["reasons"][0])
            self.assertEqual(len(again.outbox.rows_to_post_again()), 2, "a rollback deleted rows from after the checkpoint")
        self.assertEqual(again.dispatch(receipt("k-m2", "M2"))["effects"]["outbox_sequences"], [2])
        again.checkpoint()
        self.assertEqual(again.dispatch(receipt("k-m3", "M3"))["status"], sa.APPLIED)
        self.assertEqual([row["row_sha256"] for row in again.outbox.rows()], [row["row_sha256"] for row in chain], "a row was written twice")
        self.assertEqual(again.outbox.rows_to_post_again(), [])
        self.assertEqual(again.dispatch(receipt("k-m9", "M9"))["effects"]["outbox_sequences"], [4])
        again.outbox.deliver(finance)
        self.assertEqual(finance.posted, ["movement:M1", "movement:M2", "movement:M3", "movement:M9"])
        again.checkpoint()

    def test_a_command_takes_effect_at_the_instant_the_branch_stands_at(self):
        def load(key, when):
            return sa.command("REQUEST_RESOURCE", idempotency_key=key, effective_at_utc=when, source_domain=sa.COMMERCIAL_CRM,
                              payload={"request": rq.request(key, "RACK-TERM-01", service_micros=45 * rq.MINUTE, source_ref="ORD-1")})

        runtime = self.runtime()
        applied = runtime.dispatch(load("L-1", T0))
        for key, when in (("L-2", at(1)), ("L-3", at(-1))):
            refused = runtime.dispatch(load(key, when))
            self.assertEqual((refused["status"], clocks.micros_to_utc_z(runtime.queue.now)), (sa.REJECTED, T0), "a command moved the queue off the clock of the Branch")
            self.assertEqual(refused["reasons"], ["effective_at_utc: not the instant the Branch stands at"])
        runtime.advance_to(at(1))
        self.assertEqual(runtime.dispatch(load("L-1", T0)), applied, "a command sent again later gets its first answer")
        runtime.own(sa.SUPPLY_CHAIN_LOGISTICS, "resource_queue").advance_to(at(2))
        with self.assertRaisesRegex(br.CheckpointError, "resource queue and the kernel", msg="a queue ahead of the kernel was sealed"):
            runtime.checkpoint()

    def test_a_backdated_command_does_not_use_a_release_that_has_ended(self):
        runtime = self.runtime()
        runtime.own(sa.LAB_QUALITY, "lab").put("RA-1", release(valid_until_utc=at(0, 30)))
        self.hold(runtime)
        runtime.advance_to(at(1))
        for key, when in (("k-late", at(1)), ("k-back", T0)):
            self.assertEqual(runtime.dispatch(self.clear(key, when=when))["status"], sa.REJECTED, "a backdated command used a release that has ended")
        self.assertEqual(runtime.quality.state_of("LOT-1", "DISPATCH"), br.QUALITY_HOLD)

    def test_a_rollback_that_fails_stops_the_branch(self):
        runtime = self.runtime()
        runtime.outbox.enqueue = lambda key, payload: (_ for _ in ()).throw(sqlite3.OperationalError("disk"))
        runtime.subledger.restore_in_place = lambda data: None
        with self.assertRaises(sa.RollbackFailure):
            runtime.dispatch(receipt())
        with self.assertRaisesRegex(br.BranchHalted, "RollbackFailure", msg="the Branch went on with half of its state restored"):
            runtime.advance_to(at(1))

    def test_a_delegate_issues_a_release_while_the_holder_is_out_of_office(self):
        people = copy.deepcopy(dict(SLICE))
        seat = next(row for row in people["assignments"] if row["person_id"] == ISSUER and row["valid_from_utc"] <= at(-2))
        policy = next(row["policy_id"] for row in people["authority_policies"]
                      if row["authority"] == "ISSUE_RELEASE_AUTHORIZATION" and row["role_name"] == ISSUER_ROLE)
        people["delegations"].append({**copy.deepcopy(people["delegations"][0]), "delegation_id": "DEL-90", "delegator_assignment_id": seat["assignment_id"],
                                      "delegate_person_id": OUTSIDER, "policy_ids": [policy], "recorded_at_utc": at(-30),
                                      "valid_from_utc": at(-20), "valid_until_utc": at(20)})
        with_absence = br.BranchRuntime(kernel=kernel(), queue=queue(), subledger=sl.Subledger("main", "2026-05"), outbox=self.outbox(),
                                        workforce_slice=people)
        for runtime, by_holder, by_delegate in ((with_absence, sa.REJECTED, sa.APPLIED), (self.present(), sa.APPLIED, sa.REJECTED)):
            for lot, person, expected in (("LOT-1", ISSUER, by_holder), ("LOT-2", OUTSIDER, by_delegate)):
                self.hold(runtime, lot)
                runtime.lab.put("RA-1", release(lot=lot, issuer_person_id=person))
                self.assertEqual(runtime.dispatch(self.clear("k-" + lot, lot=lot))["status"], expected,
                                 "the holder decides when present, and the delegate decides when the holder is out of office")

    def test_somebody_who_stands_in_for_another_seat_keeps_the_role_of_their_own(self):
        people = copy.deepcopy(dict(SLICE))
        policies = {row["role_name"]: row["policy_id"] for row in people["authority_policies"] if row["authority"] == "ISSUE_RELEASE_AUTHORIZATION"}
        seats = workforce.seat_roles(people)
        (absent, absent_role), (present, present_role) = sorted(
            ((row, seats[row["position_id"]]) for row in workforce.assignments_at(people, at(-2)) if seats[row["position_id"]] in LAB_ROLES),
            key=lambda pair: pair[0]["position_id"])
        requester = next(row["person_id"] for row in people["assignments"] if row["person_id"] not in (absent["person_id"], present["person_id"]))
        people["delegations"].append({**copy.deepcopy(people["delegations"][0]), "delegation_id": "DEL-91", "delegator_assignment_id": absent["assignment_id"],
                                      "delegate_person_id": present["person_id"], "policy_ids": [policies[absent_role]],
                                      "recorded_at_utc": at(-30), "valid_from_utc": at(-20), "valid_until_utc": at(20)})
        runtime = br.BranchRuntime(kernel=kernel(), queue=queue(), subledger=sl.Subledger("main", "2026-05"), outbox=self.outbox(), workforce_slice=people)
        cases = ((present["person_id"], present_role, requester, sa.APPLIED), (present["person_id"], absent_role, requester, sa.APPLIED),
                 (absent["person_id"], absent_role, requester, sa.REJECTED), (present["person_id"], present_role, present["person_id"], sa.REJECTED))
        for index, (issuer, role, asked_by, expected) in enumerate(cases):
            lot = f"LOT-{index}"
            self.hold(runtime, lot)
            runtime.lab.put("RA-1", release(lot=lot, issuer_person_id=issuer, issuer_role=role, requested_by_person_id=asked_by))
            self.assertEqual(runtime.dispatch(self.clear("k-" + lot, lot=lot))["status"], expected,
                             f"somebody who decides at two seats may name either role: {cases[index]}")

    def present(self):
        self.db = str(Path(self.folder) / "present.sqlite")
        return self.runtime()

    def test_a_lot_leaves_quality_hold_only_by_a_release_authorization_in_force(self):
        runtime = self.runtime()
        self.assertEqual(self.hold(runtime)["status"], sa.APPLIED)
        self.assertEqual(runtime.quality.state_of("LOT-1", "DISPATCH"), br.QUALITY_HOLD)
        lab = runtime.own(sa.LAB_QUALITY, "lab")
        lab.put("ASSAY-1", {"record_kind": "ASSAY_RESULT", "lot_id": "LOT-1", "outcome": "PASS", "recorded_at_utc": at(-1)})
        self.assertEqual(workforce.record_problems("release_authorization", release()), [])
        cases = {
            "no release at all": ("RA-1", None),
            "a passing assay is not a release": ("ASSAY-1", None),
            "the requester issued it": ("RA-1", release(requested_by_person_id=ISSUER)),
            "it is for another lot": ("RA-1", release(lot="LOT-2")),
            "it is for blending, not dispatch": ("RA-1", release(disposition="BLENDING")),
            "it is not valid yet": ("RA-1", release(valid_from_utc=at(1))),
            "it was recorded after the command": ("RA-1", release(recorded_at_utc=at(1))),
            "it ended": ("RA-1", release(valid_until_utc=T0)),
            "it was revoked": ("RA-1", release(revocation={"recorded_at_utc": at(-1), "effective_at_utc": at(-1)})),
            "a role without the authority issued it": ("RA-1", release(issuer_person_id=OUTSIDER, issuer_role=OUTSIDER_ROLE)),
            "its issuer does not hold the role it names": ("RA-1", release(issuer_person_id=OUTSIDER)),
            "it lacks a field of its schema": ("RA-1", {k: v for k, v in release().items() if k != "assay_result_id"}),
            "it is stored under another identifier": ("RA-2", release()),
        }
        for index, (label, (ref, record)) in enumerate(cases.items()):
            if record is not None:
                lab.put(ref, record)
            refused = runtime.dispatch(self.clear(f"k-{index}", ref=ref))
            self.assertEqual(refused["status"], sa.REJECTED, label)
            self.assertEqual(runtime.quality.state_of("LOT-1", "DISPATCH"), br.QUALITY_HOLD, label)
        with self.assertRaises(PermissionError, msg="an assay result cleared a lot"):
            runtime.quality.clear("LOT-1", "DISPATCH", T0, {"record_kind": "ASSAY_RESULT", "lot_id": "LOT-1"}, LAB_ROLES)
        with self.assertRaises(PermissionError, msg="a release its requester issued cleared a lot"):
            runtime.quality.clear("LOT-1", "DISPATCH", T0, release(requested_by_person_id=ISSUER), LAB_ROLES)
        lab.put("RA-1", release())
        self.assertEqual(runtime.dispatch(self.clear(source=sa.PLANT_PHYSICS, key="k-wrong-source"))["status"], sa.REJECTED)
        cleared = runtime.dispatch(self.clear())
        self.assertEqual(cleared["status"], sa.APPLIED)
        self.assertEqual(runtime.quality.state_of("LOT-1", "DISPATCH"), br.RELEASED)
        self.assertEqual(runtime.quality.state_of("LOT-1", "BLENDING"), br.QUALITY_HOLD, "a release clears only its own disposition")
        self.assertEqual(runtime.quality.lots["LOT-1"]["released_for"]["DISPATCH"]["release_authorization_id"], "RA-1")
        self.assertEqual(runtime.quality.state_of("LOT-9", "DISPATCH"), br.QUALITY_HOLD, "an unknown lot is not released")
        self.assertIn("ISSUE_RELEASE_AUTHORIZATION", {policy["authority"] for policy in SLICE["authority_policies"]})

    def checkpointed(self):
        runtime = self.runtime()
        runtime.own(sa.FINANCE_GL, "subledger").set_credit_limit("CUST-07", 100_000)
        runtime.dispatch(receipt())
        self.hold(runtime)
        runtime.own(sa.COMMERCIAL_CRM, "commercial").put("ORD-1", {"customer_id": "CUST-07", "product": "ULSD"})
        runtime.own(sa.MAINTENANCE_TAR, "tar").put("WO-1", {"equipment_tag": "P-101A"})
        runtime.dispatch(sa.command("REQUEST_RESOURCE", idempotency_key="k-load", effective_at_utc=T0, source_domain=sa.COMMERCIAL_CRM,
                                    payload={"request": rq.request("LOAD-1", "RACK-TERM-01", service_micros=45 * rq.MINUTE, source_ref="ORD-1")}))
        runtime.outbox.deliver(Finance())
        runtime.advance_to(at(2, 30))
        return runtime, runtime.checkpoint()

    def test_one_manifest_seals_the_kernel_and_every_companion(self):
        runtime, checkpoint = self.checkpointed()
        manifest = checkpoint.manifest
        self.assertEqual(manifest["schema"], "ppc-branch-checkpoint/1")
        self.assertEqual(sorted(manifest["components"]), ["command_bus", "commercial", "finance_outbox", "kernel", "lab", "quality_holds",
                                                          "resource_queue", "subledger", "tar", "tier_log"])
        self.assertEqual((manifest["at_utc"], manifest["tier"], manifest["outbox_head"]["sequence"]), (at(2, 30), "C", 1))
        data = checkpoint.to_bytes()
        self.assertEqual(br.BranchCheckpoint.from_bytes(data).to_bytes(), data)
        target = Path(self.folder) / "checkpoints" / "main.json"
        checkpoint.write(target)
        self.assertEqual(br.BranchCheckpoint.read(target).manifest, manifest)
        self.assertEqual([path.name for path in target.parent.iterdir()], ["main.json"], "no half-written file stays behind")
        runtime.outbox.close()
        restored = br.BranchRuntime.restore(checkpoint, outbox_db_path=self.db, workforce_slice=SLICE)
        self._open.append(restored.outbox)
        self.assertEqual(restored.checkpoint().to_bytes(), data)
        restored.advance_to(at(5))
        self.assertEqual(restored.tier_log.records[-1]["to_tier"], "R")

    def test_a_checkpoint_whose_parts_do_not_belong_together_is_refused(self):
        runtime, checkpoint = self.checkpointed()
        record = json.loads(checkpoint.to_bytes())
        self.db = str(Path(self.folder) / "foreign.sqlite")
        other = self.runtime("main", windows=())
        self.db = str(Path(self.folder) / "branch.sqlite")
        foreign = other.checkpoint().components

        def refused(label, manifest=None, components=None):
            with self.assertRaises(br.CheckpointError, msg=label):
                br.BranchCheckpoint(manifest or checkpoint.manifest, components or checkpoint.components)

        refused("a part replaced by the same part of another run", components={**checkpoint.components, "subledger": foreign["subledger"]})
        refused("a part left out", components={k: v for k, v in checkpoint.components.items() if k != "tar"})
        refused("a part added", components={**checkpoint.components, "extra": b"{}"})
        refused("one byte of a part changed", components={**checkpoint.components, "kernel": checkpoint.components["kernel"] + b" "})
        refused("the instant of the manifest changed", manifest={**checkpoint.manifest, "at_utc": at(9)})
        refused("the outbox head changed", manifest={**checkpoint.manifest, "outbox_head": {"sequence": 0, "row_sha256": fo.GENESIS}})
        refused("a field added to the manifest", manifest={**checkpoint.manifest, "note": "x"})
        with self.assertRaises(br.CheckpointError):
            br.BranchCheckpoint.from_bytes(checkpoint.to_bytes() + b"\n")
        with self.assertRaises(br.CheckpointError):
            br.BranchCheckpoint.from_bytes(json.dumps(record).encode())
        resealed = br.BranchCheckpoint.seal({k: v for k, v in checkpoint.manifest.items() if k not in ("schema", "components", "manifest_sha256")},
                                            {**checkpoint.components, "subledger": foreign["subledger"]})
        runtime.outbox.close()
        with self.assertRaises((br.CheckpointError, ValueError), msg="a checkpoint sealed again at another instant was restored"):
            br.BranchRuntime.restore(br.BranchCheckpoint.seal(
                {**{k: v for k, v in checkpoint.manifest.items() if k not in ("schema", "components", "manifest_sha256")}, "at_utc": at(9)},
                checkpoint.components), outbox_db_path=self.db, workforce_slice=SLICE)
        with self.assertRaisesRegex(br.CheckpointError, "workforce slice", msg="a Branch was restored with another workforce slice"):
            br.BranchRuntime.restore(checkpoint, outbox_db_path=self.db, workforce_slice={**SLICE, "craft_daily_caps": {}})
        def reseal(components, **manifest):
            body = {k: v for k, v in checkpoint.manifest.items() if k not in ("schema", "components", "manifest_sha256")}
            return br.BranchCheckpoint.seal({**body, **manifest}, components)

        child = br.BranchRuntime.fork(checkpoint, "what-if", outbox_db_path=str(Path(self.folder) / "forked.sqlite"), workforce_slice=SLICE)
        self._open.append(child.outbox)
        forked = child.checkpoint().components["finance_outbox"]  # the same entries, in the chain of another Branch
        sealed_rows = json.loads(checkpoint.components["finance_outbox"])
        del sealed_rows["state_digest"]
        for label, part in {"bytes that are no outbox": b"{}", "the outbox of another run": foreign["finance_outbox"],
                            "the outbox of its fork": forked, "the outbox of another Branch": br._sealed({**sealed_rows, "branch_id": "other", "rows": []})}.items():
            with self.assertRaises(br.CheckpointError, msg=f"a Branch was restored from {label}"):
                br.BranchRuntime.restore(reseal({**checkpoint.components, "finance_outbox": part}), outbox_db_path=self.db, workforce_slice=SLICE)
        with self.assertRaisesRegex(br.CheckpointError, "same entries", msg="a Branch was restored without the entries of its outbox rows"):
            br.BranchRuntime.restore(resealed, outbox_db_path=self.db, workforce_slice=SLICE)
        self.assertEqual(resealed.problems(), [], "a new seal over other parts is a sound document, and is another checkpoint")
        self.assertNotEqual(resealed.manifest["manifest_sha256"], checkpoint.manifest["manifest_sha256"])

    def test_the_interval_control_state_stands_at_the_instant_of_the_kernel(self):
        def interval(when):
            return IntervalControlState(clock_utc=clocks.parse_utc_z(when).isoformat(), tank_masses_kg={"TK-301": 1.0}, tank_bounds_kg={"TK-301": (0.0, 2.0)})

        with self.assertRaisesRegex(ValueError, "same instant", msg="an interval-control state of another instant was taken"):
            self.runtime(interval=interval(at(1)))
        runtime = self.runtime(interval=interval(T0))
        checkpoint = runtime.checkpoint()
        restored = br.BranchRuntime.restore(checkpoint, outbox_db_path=self.db, workforce_slice=SLICE)
        self._open.append(restored.outbox)
        self.assertEqual(restored.interval.to_checkpoint_bytes(), runtime.interval.to_checkpoint_bytes())
        body = {k: v for k, v in checkpoint.manifest.items() if k not in ("schema", "components", "manifest_sha256")}
        late = br.BranchCheckpoint.seal(body, {**checkpoint.components, "interval_control": interval(at(1)).to_checkpoint_bytes()})
        with self.assertRaisesRegex(ValueError, "same instant"):
            br.BranchRuntime.restore(late, outbox_db_path=self.db, workforce_slice=SLICE)
        runtime.advance_to(at(1))
        with self.assertRaisesRegex(br.CheckpointError, "same instant", msg="parts of two instants were sealed together"):
            runtime.checkpoint()

    def test_the_paired_transfer_state_and_the_kernel_have_one_clock(self):
        route = j13._route_spec("R-1", "TK-SRC", "TERM-01", transit_delay_s=3600.0)
        first = clocks.parse_utc_z(T0) - timedelta(seconds=60)
        state = PairedTransferState(j13._make_kernel({"TK-SRC": (0, 5000, 400000.0), "TERM-01": (0, 5000, 300000.0)}, branch_id="main", start_time=first))
        papers = {**j13._valid_j08_kwargs(branch_id="main"), "assay_time_utc": "2026-05-06T10:00:00Z", "disposition_time_utc": "2026-05-06T10:30:00Z",
                  "release_time_utc": "2026-05-06T11:00:00Z", "as_of_utc": "2026-05-06T11:30:00Z"}

        def transfer(paired, legs):
            with tempfile.TemporaryDirectory() as folder:
                registry = j13.EDIAdoptionRegistry(db_path=Path(folder) / "edi.sqlite")
                try:
                    j13._adopt_test_cfg0(registry, Path(folder), branch_id="main", effective_at_utc="2026-05-01T00:00:00Z", known_at_utc="2026-05-01T00:00:00Z")
                    return j13.apply_transfer_batch(paired, legs, routes={"R-1": route}, edi_registry=registry, world_id=j13.WORLD_ID, branch_id="main")
                finally:
                    registry.close()

        sent = transfer(state, [j13._cert_leg("MV-1", route, 1.0, 60.0, 0.0, certification_kwargs=papers, branch_id="main")])
        self.assertEqual((sent["status"], len(state.transit_queue)), ("COMMITTED", 1), sent)
        arrives = clocks.format_utc_z(j13.datetime.fromisoformat(state.transit_queue[0].arrive_time_utc))

        def branch(paired, when=T0):
            return br.BranchRuntime(kernel=paired.kernel, queue=rq.ResourceQueue("main", rq.baseline_resources(SLICE["craft_daily_caps"]), when),
                                    subledger=sl.Subledger("main", "2026-05"), outbox=self.outbox(), workforce_slice=SLICE, paired=paired)

        with self.assertRaisesRegex(ValueError, "same instant", msg="a paired-transfer state of another instant was taken"):
            other = PairedTransferState(j13._make_kernel({"TK-SRC": (0, 5000, 400000.0)}, branch_id="main", start_time=clocks.parse_utc_z(T0)),
                                        clock_utc=first.isoformat())
            branch(other)
        runtime = branch(state)
        with self.assertRaisesRegex(ValueError, "settles that arrival", msg="the Branch went past product in transit"):
            runtime.advance_to(at(3))
        self.assertIsNone(runtime.halted, "a refusal before anything moved stopped the Branch")
        try:
            runtime.advance_to(arrives)
        except ft.TierHandoffViolation as exc:
            self.fail(f"the paired-transfer clock stayed behind the kernel: {exc}")
        self.assertEqual(clocks.format_utc_z(j13.datetime.fromisoformat(state.clock_utc)), arrives)
        before = runtime.kernel.state.tanks["TERM-01"].mass_kg
        checkpoint = runtime.checkpoint()
        restored = br.BranchRuntime.restore(checkpoint, outbox_db_path=self.db, workforce_slice=SLICE)
        self._open.append(restored.outbox)
        self.assertEqual(restored.checkpoint().to_bytes(), checkpoint.to_bytes())
        settled = transfer(runtime.own(sa.PLANT_PHYSICS, "paired_transfer"), [])
        self.assertEqual((settled["status"], state.transit_queue, runtime.now_utc()), ("COMMITTED", [], arrives), settled)
        self.assertAlmostEqual(runtime.kernel.state.tanks["TERM-01"].mass_kg - before, 60.0)
        runtime.advance_to(at(5))
        runtime.checkpoint()
        state.clock_utc = clocks.parse_utc_z(at(4)).isoformat()
        with self.assertRaisesRegex(br.CheckpointError, "same instant", msg="a paired-transfer state of another instant was sealed"):
            runtime.checkpoint()
        with self.assertRaisesRegex(ft.TierHandoffViolation, "paired-transfer state", msg="the Branch moved on with two clocks"):
            runtime.advance_to(at(6))

    def test_an_entry_a_fork_inherited_keeps_the_outbox_row_it_has(self):
        def entry(branch, name="JE-1", cents=70):
            return {"entry_id": name, "idempotency_key": f"key:{name}", "branch_id": branch, "period": "2026-05", "effective_at_utc": T0,
                    "kind": "FINAL", "currency": "USD", "reverses": None, "source_ref": "SRC-1", "provenance_class": "SYNTHETIC",
                    "lines": [{"account": "1100-CASH", "debit_cents": cents, "credit_cents": 0},
                              {"account": "3000-EQUITY", "debit_cents": 0, "credit_cents": cents}]}

        def post(runtime, key, record):
            return runtime.dispatch(sa.command("POST_JOURNAL_ENTRY", idempotency_key=key, effective_at_utc=T0, source_domain=sa.COMMERCIAL_CRM,
                                               payload={"entry": record}))

        runtime = self.runtime()
        runtime.finance(lambda books: books.post(entry("main")))
        self.assertEqual(post(runtime, "k-1", entry("main"))["effects"], {"entry_id": "JE-1", "outbox_sequence": 1})
        child = br.BranchRuntime.fork(runtime.checkpoint(), "what-if", outbox_db_path=self.db, workforce_slice=SLICE)
        self._open.append(child.outbox)
        again = post(child, "k-2", entry("what-if"))
        self.assertEqual((again["status"], again.get("effects")), (sa.APPLIED, {"entry_id": "JE-1", "outbox_sequence": 1}),
                         "a fork refused an entry it already holds")
        self.assertEqual(post(child, "k-3", entry("what-if", cents=71))["status"], sa.ROLLED_BACK, "the key was used for another entry")
        self.assertEqual(post(child, "k-4", entry("what-if", "JE-2"))["effects"]["outbox_sequence"], 2)
        self.assertEqual((len(child.subledger.entries), len(child.outbox.rows())), (2, 2))
        child.checkpoint()

    def test_a_part_is_put_back_only_to_a_snapshot_that_could_be_its_own(self):
        runtime = self.runtime()
        self.db = str(Path(self.folder) / "other.sqlite")
        other = self.runtime("what-if")
        for name in ("kernel", "tar", "subledger", "finance_outbox", "tier_log"):
            part = runtime.tier_log if name == "tier_log" else runtime.parts()[name]
            foreign = other.tier_log if name == "tier_log" else other.parts()[name]
            with self.assertRaisesRegex(ValueError, "another Branch", msg=f"the {name} of another Branch was put back"):
                part.restore_in_place(foreign.snapshot_bytes())
        pairs = [br.StateCompanion(PairedTransferState(kernel(branch))) for branch in ("main", "what-if")]
        with self.assertRaisesRegex(ValueError, "another Branch", msg="the paired_transfer of another Branch was put back"):
            pairs[0].restore_in_place(pairs[1].snapshot_bytes())
        note = {name: "x" for name in br.TierLog.RESTATEMENT} | {"event_type": sorted(cut.EVENT_ORDER_PRIORITY)[0], "effective_from_utc": at(1)}
        sealed = json.loads(runtime.tier_log.snapshot_bytes())
        del sealed["state_digest"]
        runtime.tier_log.restore_in_place(rr.sealed({**sealed, "restatements": [note]}))
        for wrong in ({"event_type": "NO_SUCH_EVENT"}, {"effective_from_utc": "yesterday"}):
            forged = {**note, **wrong}
            with self.assertRaises(br.CheckpointError, msg=f"a note of a restatement with {sorted(wrong)[0]} of no kind was put back"):
                runtime.tier_log.restore_in_place(rr.sealed({**sealed, "restatements": [forged]}))

    def test_rows_that_stay_in_the_database_follow_the_rows_put_back(self):
        box = self.outbox()
        for name in ("a", "b", "c"):
            box.enqueue(f"key:{name}", {"n": name})
        diverged = self.outbox(db=str(Path(self.folder) / "diverged.sqlite"))
        diverged.enqueue("key:z", {"n": "z"})
        head = {"sequence": 1, "row_sha256": box.rows()[0]["row_sha256"]}
        own = self.outbox(db=str(Path(self.folder) / "own.sqlite"))
        own.enqueue("key:a", {"n": "a"})
        box.close()
        again = fo.recovered(self.db, "main", head)
        self._open.append(again)
        with self.assertRaisesRegex(fo.OutboxError, "do not follow", msg="rows of another run were put before the rows that stay"):
            again.restore_in_place(diverged.snapshot_bytes())
        again.restore_in_place(own.snapshot_bytes())
        self.assertEqual(fo.chain_problems("main", again._all_rows()), [])
        self.assertEqual(len(again.rows_to_post_again()), 2)

    def test_a_restore_onto_a_database_that_lost_outbox_rows_raises_recovery_gap(self):
        runtime, _ = self.checkpointed()
        runtime.outbox.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        backup = str(Path(self.folder) / "backup.sqlite")
        shutil.copyfile(self.db, backup)
        runtime.dispatch(receipt("k-m2", "M2", at_utc=at(2, 30)))
        checkpoint = runtime.checkpoint()
        self.assertEqual(checkpoint.manifest["outbox_head"]["sequence"], 2)
        with self.assertRaisesRegex(fo.RecoveryGap, "RECOVERY_GAP: the checkpoint recorded outbox row 2 of Branch main",
                                    msg="a Branch was restored onto a database that lost outbox rows"):
            br.BranchRuntime.restore(checkpoint, outbox_db_path=backup, workforce_slice=SLICE)
        runtime.outbox.close()
        again = br.BranchRuntime.restore(checkpoint, outbox_db_path=self.db, workforce_slice=SLICE)
        self._open.append(again.outbox)
        self.assertEqual(again.outbox.head(), checkpoint.manifest["outbox_head"])

    def test_a_fork_clones_every_part_at_once_and_leaves_its_parent_alone(self):
        runtime, checkpoint = self.checkpointed()
        data = checkpoint.to_bytes()
        child = br.BranchRuntime.fork(checkpoint, "what-if", outbox_db_path=self.db, workforce_slice=SLICE)
        self._open.append(child.outbox)
        self.assertEqual((child.branch_id, child.queue.branch_id, child.subledger.branch_id, child.outbox.branch_id, child.bus.branch_id,
                          child.quality.branch_id, child.commercial.branch_id, child.tar.branch_id, child.lab.branch_id, child.tier_log.branch_id),
                         ("what-if",) * 10)
        self.assertEqual(child.kernel.state.lineage[-1]["branch"], "main")
        self.assertEqual(child.kernel.state.digest(), runtime.kernel.state.digest())
        for name in ("subledger", "quality", "commercial", "tar", "lab", "outbox"):
            self.assertEqual(getattr(child, name).state_digest(), getattr(runtime, name).state_digest(), name)
        self.assertEqual(child.queue.events, runtime.queue.events)
        self.assertEqual(child.bus.records, runtime.bus.records)
        self.assertEqual(child.tier_log.records, runtime.tier_log.records)
        self.assertEqual(child.now_utc(), runtime.now_utc())
        self.assertEqual(child.dispatch(receipt())["status"], sa.APPLIED, "the fork knows the commands its parent applied")
        self.assertEqual(len(child.subledger.entries), len(runtime.subledger.entries))
        child.dispatch(receipt("k-m2", "M2", at_utc=at(2, 30)))
        child.advance_to(at(6))
        child.own(sa.COMMERCIAL_CRM, "commercial").put("ORD-2", {"customer_id": "CUST-07"})
        child.workforce_slice["craft_daily_caps"].clear()
        self.assertTrue(runtime.workforce_slice["craft_daily_caps"] and SLICE["craft_daily_caps"], "a fork shares its workforce slice with its parent")
        self.assertEqual(runtime.checkpoint().to_bytes(), data, "nothing the fork does reaches its parent")
        for name, database in (("a database without the Branch", str(Path(self.folder) / "empty.sqlite")), ("the database of the Branch", self.db)):
            with self.assertRaisesRegex(ValueError, "distinct Branch name", msg=f"the runtime did not refuse the name of the parent on {name}") as caught:
                br.BranchRuntime.fork(checkpoint, "main", outbox_db_path=database, workforce_slice=SLICE)
            self.assertIsInstance(caught.exception, br.CheckpointError)
        with self.assertRaisesRegex(br.CheckpointError, "already has outbox rows"):
            br.BranchRuntime.fork(checkpoint, "what-if", outbox_db_path=self.db, workforce_slice=SLICE)

    def test_a_fork_that_cannot_clone_one_part_clones_none(self):
        runtime, checkpoint = self.checkpointed()
        broken = dict(checkpoint.components)
        record = json.loads(broken["tar"])
        del record["state_digest"]
        record["kind"] = "commercial"
        broken["tar"] = br._sealed(record)
        bad = br.BranchCheckpoint.seal({k: v for k, v in checkpoint.manifest.items() if k not in ("schema", "components", "manifest_sha256")}, broken)
        with self.assertRaises(br.CheckpointError):
            br.BranchRuntime.fork(bad, "what-if", outbox_db_path=self.db, workforce_slice=SLICE)
        rows = sqlite3.connect(self.db).execute("SELECT COUNT(*) FROM finance_outbox_v2 WHERE branch_id = 'what-if'").fetchone()[0]
        self.assertEqual(rows, 0, "the one durable write of a fork is its last step")

    def test_a_fork_takes_no_part_of_another_branch(self):
        _, checkpoint = self.checkpointed()
        self.db = str(Path(self.folder) / "other.sqlite")
        make, self.runtime = self.runtime, lambda: make("other")
        _, foreign = self.checkpointed()
        del self.runtime
        body = {k: v for k, v in checkpoint.manifest.items() if k not in ("schema", "components", "manifest_sha256")}
        self.assertEqual({**foreign.manifest, **{k: checkpoint.manifest[k] for k in ("branch_id", "outbox_head", "components", "manifest_sha256")}},
                         checkpoint.manifest, "the two Branches stand at the same instant with the same content")
        for number, name in enumerate(sorted(checkpoint.components)):
            mixed = br.BranchCheckpoint.seal(body, {**checkpoint.components, name: foreign.components[name]})
            database = str(Path(self.folder) / f"mixed-{number}.sqlite")
            with self.assertRaises(ValueError, msg=f"a fork took the {name} of another Branch"):
                self._open.append(br.BranchRuntime.fork(mixed, "what-if", outbox_db_path=database, workforce_slice=SLICE).outbox)
        self._open.append(br.BranchRuntime.fork(checkpoint, "what-if", outbox_db_path=str(Path(self.folder) / "sound.sqlite"), workforce_slice=SLICE).outbox)
        main = queue()
        with self.assertRaisesRegex(ValueError, "another Branch", msg="a queue took the snapshot of another Branch"):
            main.restore_in_place(queue("other").snapshot_bytes())
        self.assertEqual(main.branch_id, "main")
        with self.assertRaisesRegex(ValueError, "distinct Branch name"):
            rq.ResourceQueue.from_snapshot_bytes(main.snapshot_bytes(), "main")

    def test_a_restatement_replaces_one_queued_physical_input_on_a_new_branch(self):
        runtime = self.runtime()
        original = WorldEvent("feed-1", clocks.parse_utc_z(at(1)), "HCU_FEED_SETPOINT", {"requested_feed_bbl_per_day": 32000.0})
        runtime.kernel.schedule_event(original)
        earlier = runtime.checkpoint()
        runtime.advance_to(at(2))
        superseded = runtime.checkpoint().manifest["manifest_sha256"]
        correction = WorldEvent("feed-1r", clocks.parse_utc_z(at(1)), "HCU_FEED_SETPOINT", {"requested_feed_bbl_per_day": 30000.0})
        arguments = dict(original_id="feed-1", correction=correction, reason="Meter factor corrected",
                         superseded_manifest_sha256=superseded, outbox_db_path=self.db, workforce_slice=SLICE)
        try:
            restated = br.BranchRuntime.restate(earlier, "release-2", **arguments)
        except ValueError as exc:
            self.fail(f"a sound restatement was refused: {exc}")
        self._open.append(restated.outbox)
        self.assertEqual((restated.branch_id, restated.now_utc()), ("release-2", T0))
        (note,) = restated.tier_log.restatements
        self.assertEqual((note["superseded_release"], note["release"], note["original_id"], note["correction_id"], note["superseded_checkpoint"],
                          note["earlier_checkpoint"], note["effective_from_utc"]),
                         ("main", "release-2", "feed-1", "feed-1r", superseded, earlier.manifest["manifest_sha256"], at(1)))
        self.assertEqual(json.loads(restated.checkpoint().components["tier_log"])["restatements"], [note])
        restated.advance_to(at(2))
        self.assertIn("feed-1r", restated.kernel.state.applied_events)
        self.assertNotIn("feed-1", restated.kernel.state.applied_events, "the original input was applied beside its correction")
        self.assertEqual((restated.kernel.state.hcu_planned_feed_bbl_per_day, runtime.kernel.state.hcu_planned_feed_bbl_per_day), (30000.0, 32000.0))
        wrong = {
            "the same identifier": dict(correction=WorldEvent("feed-1", correction.effective_at_utc, "HCU_FEED_SETPOINT", correction.payload)),
            "another time": dict(correction=WorldEvent("feed-1x", clocks.parse_utc_z(at(1, 1)), "HCU_FEED_SETPOINT", correction.payload)),
            "another kind": dict(correction=WorldEvent("feed-1y", correction.effective_at_utc, "HCU_COMPRESSOR_DERATE", {"compressor_circ_fraction": 0.9})),
            "an input that is not queued": dict(original_id="feed-0"),
            "no reason": dict(reason=""),
            "a journal entry instead of a physical input": dict(correction={"entry_id": "JE-1"}),
            "no superseded checkpoint": dict(superseded_manifest_sha256="abc"),
            "a superseded checkpoint that is no SHA-256": dict(superseded_manifest_sha256="z" * 64),
        }
        for index, (label, change) in enumerate(wrong.items()):
            with self.assertRaises(ValueError, msg=label):
                br.BranchRuntime.restate(earlier, f"release-x{index}", **{**arguments, **change})
        rows = sqlite3.connect(self.db).execute("SELECT DISTINCT branch_id FROM finance_outbox_v2").fetchall()
        self.assertEqual(rows, [], "a restatement that was refused leaves no rows of its Branch")

    def test_a_correction_keeps_the_place_of_its_original_and_retires_its_identifier(self):
        def feed(name, rate, when=at(1)):
            return WorldEvent(name, clocks.parse_utc_z(when), "HCU_FEED_SETPOINT", {"requested_feed_bbl_per_day": rate})

        runtime = self.runtime()
        for event in (feed("feed-a", 32000.0), feed("feed-c", 31000.0)):
            runtime.kernel.schedule_event(event)
        earlier = runtime.checkpoint()

        def restate(checkpoint, branch, original, correction):
            made = br.BranchRuntime.restate(checkpoint, branch, original_id=original, correction=correction, reason="Meter factor corrected",
                                            superseded_manifest_sha256="a" * 64, outbox_db_path=self.db, workforce_slice=SLICE)
            self._open.append(made.outbox)
            return made

        with self.assertRaisesRegex(ValueError, "would change the order", msg="a correction moved past an input of the same instant"):
            restate(earlier, "r-1", "feed-a", feed("feed-z", 30000.0))
        with self.assertRaisesRegex(ValueError, "used before", msg="a correction took the identifier of a queued input, and that input was lost"):
            restate(earlier, "r-2", "feed-a", feed("feed-c", 31000.0))
        first = restate(earlier, "r-3", "feed-a", feed("feed-a2", 30000.0))
        second = restate(first.checkpoint(), "r-4", "feed-a2", feed("feed-a3", 29000.0))
        self.assertEqual([(note["original_id"], note["correction_id"], note["release"]) for note in second.tier_log.restatements],
                         [("feed-a", "feed-a2", "r-3"), ("feed-a2", "feed-a3", "r-4")], "a second restatement keeps the note of the first")
        with self.assertRaisesRegex(ValueError, "used before"):
            restate(second.checkpoint(), "r-5", "feed-a3", feed("feed-a", 29000.0))
        second.advance_to(at(2))
        self.assertEqual([row["event_id"] for row in second.kernel.state.history], ["feed-a3", "feed-c"])
        for label, event, words in (("a superseded input came back", feed("feed-a", 32000.0), "queued again"),
                                    ("a new input took the place of the original", feed("feed-a1", 32000.0), "would change the order")):
            branch = restate(earlier, "r-" + event.event_id, "feed-a", feed("feed-a2", 30000.0))
            sound = branch.checkpoint()
            branch.kernel.schedule_event(event)
            with self.assertRaisesRegex(br.CheckpointError, words, msg=f"{label} and was sealed"):
                branch.checkpoint()
            kernel_part = branch.kernel.checkpoint_bytes()
            forged = br.BranchCheckpoint.seal({k: v for k, v in sound.manifest.items() if k not in ("schema", "components", "manifest_sha256")},
                                              {**sound.components, "kernel": kernel_part})
            with self.assertRaisesRegex(br.CheckpointError, words, msg=f"{label} and was restored"):
                br.BranchRuntime.restore(forged, outbox_db_path=self.db, workforce_slice=SLICE)
            try:
                branch.advance_to(at(1))
            except ValueError as exc:
                self.assertIn(words, str(exc))
            self.assertNotIn(event.event_id, branch.kernel.state.applied_events, f"{label} and was applied")
            self.assertIsNotNone(branch.halted, label)

    def test_a_chain_of_corrections_is_judged_by_the_place_of_its_first_original(self):
        def feed(name, rate):
            return WorldEvent(name, clocks.parse_utc_z(at(1)), "HCU_FEED_SETPOINT", {"requested_feed_bbl_per_day": rate})

        def run(number, peer, *names):
            """Restate the first name by the second, that by the third and so on, beside one other input of the same instant."""
            self.db = str(Path(self.folder) / f"chain-{number}.sqlite")
            runtime = self.runtime()
            for event in (feed(names[0], 32000.0), feed(peer, 31000.0)):
                runtime.kernel.schedule_event(event)
            for step, (old, new) in enumerate(zip(names, names[1:])):
                runtime = br.BranchRuntime.restate(runtime.checkpoint(), f"r-{step}", original_id=old, correction=feed(new, 30000.0 - step),
                                                   reason="Meter factor corrected", superseded_manifest_sha256="a" * 64, outbox_db_path=self.db,
                                                   workforce_slice=SLICE)
                self._open.append(runtime.outbox)
            runtime.advance_to(at(2))
            return [row["event_id"] for row in runtime.kernel.state.history]

        for number, (peer, names, expected) in enumerate((
                ("feed-c", ("feed-a", "feed-a3", "feed-a2"), ["feed-a2", "feed-c"]),
                ("feed-a", ("feed-z", "feed-m", "feed-p"), ["feed-a", "feed-p"]))):
            try:
                self.assertEqual(run(number, peer, *names), expected)
            except ValueError as exc:
                self.fail(f"a sound chain of corrections was refused: {exc}")
        with self.assertRaisesRegex(ValueError, "would change the order", msg="the second correction of a chain moved past another input"):
            run(9, "feed-c", "feed-a", "feed-a3", "feed-d")


if __name__ == "__main__":
    unittest.main()
