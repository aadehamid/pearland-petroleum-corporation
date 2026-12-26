"""``ppc-resource-queue/1``: the finite resources people and product wait for in PPC World Model v2.

Decision: ADR-0094. Property ID: ``WM2-RUN-01``.

A resource is a rack, a lab, a maintenance crew pool, an approval queue, a berth, a pipeline
scheduler or a rail rack. It has a fixed number of slots, and a request waits until one of
them is free. The rules:

* Waiting requests are served in the order ``(priority, enqueued_at_utc, slot)``. ``slot`` is
  the arrival number of the request on this Branch, so two requests never tie.
* Work is not interrupted, with one exception. A request of class ``SAFETY``, ``TRIP``,
  ``BREAKDOWN`` or ``QUALITY_HOLD`` interrupts work of class ``RUSH`` or ``STANDARD`` when no
  slot is free. The interrupted work goes back to its place in the queue with the time it
  still needs.
* No request is dropped without a record. A request ends as ``COMPLETED``, ``BALKED``,
  ``TIMED_OUT`` or ``MISSED_WINDOW``, or it is still waiting or in service. Every change of
  state writes an event.
* A request starts in the half-open interval from its earliest start to the end of its
  window. A request that has a patience leaves when it has waited that long. Both end with
  the first start: work that was interrupted always goes on.
* A wait is time in the queue. The time a request was served before an interruption is no
  wait. Each start charges the part of the wait past the free time that no earlier start of
  the request charged.
* Nothing here draws a random number or reads the host clock. The master clock asks
  ``next_event_at()`` and calls ``advance_to()``.

Times in records are UTC ``Z`` text with six decimals. Inside, they are whole microseconds.
"""
from __future__ import annotations

import copy
import heapq
import json
from typing import Any, Mapping, Optional, Sequence

from integration.v2 import clocks, world_calendar
from integration.v2.runtime_records import PROVENANCE_CLASSES, canonical as _canonical, digest as _digest, named as _named, sealed as _sealed

SCHEMA = "ppc-resource-queue/1"

MINUTE = 60_000_000
HOUR = 60 * MINUTE

PRIORITY: dict[str, int] = {"SAFETY": 0, "TRIP": 1, "BREAKDOWN": 2, "QUALITY_HOLD": 3, "RUSH": 4, "STANDARD": 5}
INTERRUPT_CLASSES: frozenset[str] = frozenset({"SAFETY", "TRIP", "BREAKDOWN", "QUALITY_HOLD"})

WAITING = "WAITING"
IN_SERVICE = "IN_SERVICE"
COMPLETED = "COMPLETED"
BALKED = "BALKED"
TIMED_OUT = "TIMED_OUT"
MISSED_WINDOW = "MISSED_WINDOW"
TERMINAL: frozenset[str] = frozenset({COMPLETED, BALKED, TIMED_OUT, MISSED_WINDOW})
STATUSES: frozenset[str] = TERMINAL | {WAITING, IN_SERVICE}

ENQUEUED = "ENQUEUED"
STARTED = "STARTED"
ESCALATED = "ESCALATED"
PREEMPTED = "PREEMPTED"
REQUEUED = "REQUEUED"
EVENTS: frozenset[str] = frozenset({ENQUEUED, STARTED, COMPLETED, BALKED, TIMED_OUT, ESCALATED, PREEMPTED, REQUEUED, MISSED_WINDOW})

_SPEC_KEYS = {
    "resource_id", "kind", "slots", "service_bounds_micros", "lead_micros", "free_wait_micros",
    "escalate_after_micros", "daily_caps", "max_units", "provenance_class",
}
_REQUEST_KEYS = {
    "request_id", "resource_id", "priority_class", "service_micros", "not_before_utc", "window_until_utc",
    "patience_micros", "balk_at_waiting", "requeue_on_missed_window", "group", "units", "source_ref",
}
_KINDS = ("RACK", "LAB", "MAINTENANCE", "APPROVAL", "BERTH", "PIPELINE", "RAIL")


# -- pure rules -----------------------------------------------------------------------------


def _whole(value: Any) -> bool:
    return type(value) is int


def order_key(priority: int, enqueued_at_micros: int, slot: int) -> tuple[int, int, int]:
    """Return the place of a waiting request: priority, then arrival time, then arrival number."""
    if not (_whole(priority) and _whole(enqueued_at_micros) and _whole(slot)):
        raise ValueError("The order of a request is three whole numbers")
    return (priority, enqueued_at_micros, slot)


def slot_serves(slot_class: str, priority_class: str) -> bool:
    """True when a slot kept for ``slot_class`` or more urgent work may serve the request."""
    if type(slot_class) is not str or type(priority_class) is not str or slot_class not in PRIORITY or priority_class not in PRIORITY:
        return False
    return PRIORITY[priority_class] <= PRIORITY[slot_class]


def interrupts(arriving_class: str, working_class: str) -> bool:
    """True when an arriving request may interrupt work in progress."""
    if type(arriving_class) is not str or type(working_class) is not str:
        return False
    return arriving_class in INTERRUPT_CLASSES and working_class in PRIORITY and working_class not in INTERRUPT_CLASSES


def chargeable_wait_micros(waited_micros: int, free_wait_micros: int) -> int:
    """Return the part of a wait that is past the free time. Demurrage is charged on it."""
    if not (_whole(waited_micros) and _whole(free_wait_micros)) or waited_micros < 0 or free_wait_micros < 0:
        raise ValueError("A wait and its free time are whole microseconds, not negative")
    return max(0, waited_micros - free_wait_micros)


def may_start(now: int, earliest: int, window_until: Optional[int]) -> bool:
    """True when ``now`` is in the half-open interval in which the request may start."""
    if not (_whole(now) and _whole(earliest)) or not (window_until is None or _whole(window_until)):
        raise ValueError("The instants of a start are whole microseconds")
    return earliest <= now and (window_until is None or now < window_until)


def left_waiting(now: int, enqueued_at: int, patience: Optional[int]) -> bool:
    """True when a request that has a patience has waited that long."""
    if not (_whole(now) and _whole(enqueued_at)) or not (patience is None or _whole(patience)):
        raise ValueError("The instants of a wait are whole microseconds")
    return patience is not None and now - enqueued_at >= patience


def spec_problems(spec: Any) -> list[str]:
    """Return every reason a record is not a resource this queue can run."""
    if type(spec) is not dict or set(spec) != _SPEC_KEYS:
        return [f"resource: expected exactly the fields {sorted(_SPEC_KEYS)}"]
    found = []
    if not _named(spec["resource_id"]):
        found.append("resource_id: expected a name without outer spaces")
    if spec["kind"] not in _KINDS:
        found.append(f"kind: expected one of {list(_KINDS)}")
    slots = spec["slots"]
    if type(slots) is not list or not slots or any(type(item) is not str or item not in PRIORITY for item in slots):
        found.append("slots: expected a list of at least one priority class")
    bounds = spec["service_bounds_micros"]
    if type(bounds) is not list or len(bounds) != 2 or not all(_whole(item) for item in bounds) or not 0 < bounds[0] <= bounds[1]:
        found.append("service_bounds_micros: expected the shortest and the longest service, both above zero")
    for name in ("lead_micros", "free_wait_micros"):
        if not _whole(spec[name]) or spec[name] < 0:
            found.append(f"{name}: expected whole microseconds, not negative")
    for name, keys, low in (("escalate_after_micros", PRIORITY, 1), ("daily_caps", None, 0)):
        table = spec[name]
        if type(table) is not dict or any(not _named(key) or (keys is not None and key not in keys) or not _whole(value) or value < low
                                          for key, value in table.items()):
            found.append(f"{name}: expected a table of whole numbers of at least {low}")
    if spec["max_units"] is not None and (not _whole(spec["max_units"]) or spec["max_units"] < 1):
        found.append("max_units: expected a whole number above zero, or nothing")
    if spec["provenance_class"] not in PROVENANCE_CLASSES:
        found.append("provenance_class: expected one of the five provenance classes")
    return found


def request_problems(request: Any, spec: Optional[Mapping[str, Any]]) -> list[str]:
    """Return every reason a record is not a request the resource can take."""
    if type(request) is not dict or set(request) != _REQUEST_KEYS:
        return [f"request: expected exactly the fields {sorted(_REQUEST_KEYS)}"]
    found = []
    for name in ("request_id", "resource_id", "source_ref"):
        if not _named(request[name]):
            found.append(f"{name}: expected a name without outer spaces")
    if type(request["priority_class"]) is not str or request["priority_class"] not in PRIORITY:
        found.append(f"priority_class: expected one of {sorted(PRIORITY, key=PRIORITY.get)}")
    for name in ("not_before_utc", "window_until_utc"):
        if request[name] is not None:
            try:
                clocks.utc_z_to_micros(request[name])
            except (ValueError, TypeError):
                found.append(f"{name}: expected a UTC instant with a Z and six decimals, or nothing")
    if request["patience_micros"] is not None and (not _whole(request["patience_micros"]) or request["patience_micros"] < 1):
        found.append("patience_micros: expected whole microseconds above zero, or nothing")
    if request["balk_at_waiting"] is not None and (not _whole(request["balk_at_waiting"]) or request["balk_at_waiting"] < 0):
        found.append("balk_at_waiting: expected a whole number, not negative, or nothing")
    if type(request["requeue_on_missed_window"]) is not bool:
        found.append("requeue_on_missed_window: expected true or false")
    if request["group"] is not None and not _named(request["group"]):
        found.append("group: expected a name, or nothing")
    if not _whole(request["units"]) or request["units"] < 1:
        found.append("units: expected a whole number above zero")
    if not _whole(request["service_micros"]) or request["service_micros"] < 1:
        found.append("service_micros: expected whole microseconds above zero")
    if spec is None:
        found.append("resource_id: not a resource of this queue")
    elif not found:
        low, high = spec["service_bounds_micros"]
        if not low <= request["service_micros"] <= high:
            found.append(f"service_micros: this resource serves for {low} to {high} microseconds")
        if spec["max_units"] is not None and request["units"] > spec["max_units"]:
            found.append(f"units: this resource takes at most {spec['max_units']} at a time")
        if not any(slot_serves(slot, request["priority_class"]) for slot in spec["slots"]):
            found.append("priority_class: no slot of this resource serves this class")
        if spec["daily_caps"] and request["group"] not in spec["daily_caps"]:
            found.append("group: this resource caps each group per day, and the request names none of them")
    return found


def resource(resource_id: str, kind: str, slots: Sequence[str], *, shortest: int, longest: int, lead: int = 0,
             free_wait: int = 0, escalate_after: Optional[Mapping[str, int]] = None,
             daily_caps: Optional[Mapping[str, int]] = None, max_units: Optional[int] = None,
             provenance_class: str = "SCENARIO_ASSUMPTION") -> dict[str, Any]:
    """Build a resource record. ``slots`` names, per slot, the least urgent class it serves."""
    return {
        "resource_id": resource_id, "kind": kind, "slots": list(slots), "service_bounds_micros": [shortest, longest],
        "lead_micros": lead, "free_wait_micros": free_wait, "escalate_after_micros": dict(escalate_after or {}),
        "daily_caps": dict(daily_caps or {}), "max_units": max_units, "provenance_class": provenance_class,
    }


def baseline_resources(craft_daily_caps: Mapping[str, int]) -> list[dict[str, Any]]:
    """Return the resources of the v2 baseline (issue 223, ADR-0103). Each value is a scenario assumption.

    Racks have four bays at TERM-01, two at TERM-02 and six at TERM-03, a 45 minute slot and two
    free hours of waiting. The lab has two standard lanes and one rush lane, and it escalates
    a standard sample after six hours and a rush sample after two. Maintenance has four crew
    slots of twelve hours, a two hour permit lead and the daily craft caps of the workforce
    slice. Approval queues escalate after four hours (operational) and 24 hours (commercial),
    counted as elapsed hours. One berth serves six to eighteen hours with six free hours from
    the notice of readiness. One pipeline scheduler and one rail rack of four cars with an
    eight hour cycle complete the list.
    """
    everyone = {name: 4 * HOUR for name in PRIORITY}
    racks = [resource(f"RACK-{terminal}", "RACK", ["STANDARD"] * bays, shortest=45 * MINUTE, longest=45 * MINUTE,
                      free_wait=2 * HOUR) for terminal, bays in (("TERM-01", 4), ("TERM-02", 2), ("TERM-03", 6))]
    return racks + [
        resource("LAB-REF-A", "LAB", ["STANDARD", "STANDARD", "RUSH"], shortest=1 * HOUR, longest=6 * HOUR,
                 escalate_after={**{name: 2 * HOUR for name in PRIORITY}, "STANDARD": 6 * HOUR}),
        resource("MAINT-REF-A", "MAINTENANCE", ["STANDARD"] * 4, shortest=12 * HOUR, longest=12 * HOUR, lead=2 * HOUR,
                 escalate_after=everyone, daily_caps=craft_daily_caps),
        resource("APPROVAL-OPERATIONAL", "APPROVAL", ["STANDARD"], shortest=1, longest=30 * 24 * HOUR, escalate_after=everyone),
        resource("APPROVAL-COMMERCIAL", "APPROVAL", ["STANDARD"], shortest=1, longest=30 * 24 * HOUR,
                 escalate_after={name: 24 * HOUR for name in PRIORITY}),
        resource("BERTH-01", "BERTH", ["STANDARD"], shortest=6 * HOUR, longest=18 * HOUR, free_wait=6 * HOUR),
        resource("PIPELINE-SCHEDULER", "PIPELINE", ["STANDARD"], shortest=1, longest=30 * 24 * HOUR),
        resource("RAIL-RACK-01", "RAIL", ["STANDARD"], shortest=8 * HOUR, longest=8 * HOUR, max_units=4),
    ]


def lab_service_micros(priority_class: str, retest: bool = False) -> int:
    """Return the lab turnaround of the baseline: one hour for a rush sample, four hours otherwise, plus two for a retest."""
    if priority_class not in PRIORITY or type(retest) is not bool:
        raise ValueError("A lab sample has a priority class and a retest flag")
    base = 4 * HOUR if priority_class == "STANDARD" else 1 * HOUR
    return base + (2 * HOUR if retest else 0)


def request(request_id: str, resource_id: str, *, service_micros: int, source_ref: str, priority_class: str = "STANDARD",
            not_before_utc: Optional[str] = None, window_until_utc: Optional[str] = None,
            patience_micros: Optional[int] = None, balk_at_waiting: Optional[int] = None,
            requeue_on_missed_window: bool = False, group: Optional[str] = None, units: int = 1) -> dict[str, Any]:
    """Build a request record. The queue checks it when it arrives."""
    return {
        "request_id": request_id, "resource_id": resource_id, "priority_class": priority_class,
        "service_micros": service_micros, "not_before_utc": not_before_utc, "window_until_utc": window_until_utc,
        "patience_micros": patience_micros, "balk_at_waiting": balk_at_waiting,
        "requeue_on_missed_window": requeue_on_missed_window, "group": group, "units": units, "source_ref": source_ref,
    }


# -- the queue ------------------------------------------------------------------------------


class ResourceQueue:
    """The resources of one Branch, the requests on them and the record of what happened."""

    def __init__(self, branch_id: str, resources: Sequence[Mapping[str, Any]], start_at_utc: str):
        if not _named(branch_id):
            raise ValueError("A resource queue belongs to a named Branch")
        self.branch_id = branch_id
        self.resources: dict[str, dict[str, Any]] = {}
        for spec in resources:
            problems = spec_problems(spec)
            if problems or spec["resource_id"] in self.resources:
                raise ValueError("; ".join(problems) or f"{spec['resource_id']}: the resource is listed twice")
            self.resources[spec["resource_id"]] = copy.deepcopy(dict(spec))
        self.now = clocks.utc_z_to_micros(start_at_utc)
        self.requests: dict[str, dict[str, Any]] = {}
        # The requests that have not left. A step reads these and not every request the Branch ever had.
        # Each reader still checks the status, so a request that left and is still listed changes nothing.
        self._open: dict[str, dict[str, Any]] = {}
        self.events: list[dict[str, Any]] = []
        self.arrivals = 0
        self.day_starts: dict[str, int] = {}
        self._waiting: dict[str, list[tuple[int, int, int, str]]] = {name: [] for name in self.resources}

    # -- reading ------------------------------------------------------------------------

    def _key(self, item: Mapping[str, Any]) -> tuple[int, int, int, str]:
        return (*order_key(PRIORITY[item["priority_class"]], item["enqueued_at_micros"], item["slot"]), item["request_id"])

    def _earliest(self, item: Mapping[str, Any]) -> int:
        lead = self.resources[item["resource_id"]]["lead_micros"]
        asked = item["not_before_micros"]
        return max(item["enqueued_at_micros"] + lead, asked if asked is not None else item["enqueued_at_micros"])

    def _free_slots(self, resource_id: str) -> list[int]:
        busy = {item["serving_slot"] for item in self._open.values()
                if item["resource_id"] == resource_id and item["status"] == IN_SERVICE}
        return [index for index in range(len(self.resources[resource_id]["slots"])) if index not in busy]

    def _day_key(self, item: Mapping[str, Any], at: int) -> str:
        day = world_calendar.business_day_of(clocks.micros_to_utc_z(at))
        return f"{item['resource_id']}|{item['group']}|{day.isoformat()}"

    def _capped_until(self, item: Mapping[str, Any], at: int) -> Optional[int]:
        """Return when the daily cap of the request's group opens again, or nothing when it is open."""
        caps = self.resources[item["resource_id"]]["daily_caps"]
        if not caps or item["counted_day"] is not None:
            return None
        if self.day_starts.get(self._day_key(item, at), 0) < caps[item["group"]]:
            return None
        return world_calendar.business_day_bounds_micros(world_calendar.business_day_of(clocks.micros_to_utc_z(at)))[1]

    @staticmethod
    def _waited(item: Mapping[str, Any], at: int) -> int:
        """Return the time the request has spent in the queue up to ``at``, without the time it was served."""
        since = item["waiting_since_micros"]
        return item["waited_micros"] + (0 if since is None else at - since)

    def _stops_waiting(self, item: dict[str, Any], at: int) -> int:
        waited = self._waited(item, at)
        item.update(waited_micros=waited, waiting_since_micros=None)
        return waited

    @staticmethod
    def _open_window(item: Mapping[str, Any]) -> Optional[int]:
        """Return the end of the window the request must still start in. Interrupted work has started already."""
        return None if item["preemptions"] else item["window_until_micros"]

    def waiting(self, resource_id: str) -> list[str]:
        """Return the waiting requests of a resource in the order they will be served."""
        return [key[3] for key in sorted(self._key(item) for item in self._open.values()
                                         if item["resource_id"] == resource_id and item["status"] == WAITING)]

    def status(self, request_id: str) -> str:
        return self.requests[request_id]["status"]

    def events_of(self, request_id: str) -> list[dict[str, Any]]:
        return [copy.deepcopy(event) for event in self.events if event["request_id"] == request_id]

    def next_event_at(self) -> Optional[str]:
        """Return the next instant at which this queue changes without a new request, or nothing."""
        at = self._next_micros()
        return None if at is None else clocks.micros_to_utc_z(at)

    def _next_micros(self) -> Optional[int]:
        times = []
        for item in self._open.values():
            if item["status"] == IN_SERVICE:
                times.append(item["ends_at_micros"])
            elif item["status"] == WAITING:
                spec = self.resources[item["resource_id"]]
                if item["patience_micros"] is not None and not item["preemptions"]:
                    times.append(item["enqueued_at_micros"] + item["patience_micros"])
                if self._open_window(item) is not None:
                    times.append(self._open_window(item))
                after = spec["escalate_after_micros"].get(item["priority_class"])
                if after is not None and not item["escalated"]:
                    times.append(item["waiting_since_micros"] + after - item["waited_micros"])
                if self._earliest(item) > self.now:
                    times.append(self._earliest(item))
                capped = self._capped_until(item, self.now)
                if capped is not None:
                    times.append(capped)
        later = [at for at in times if at > self.now]
        return min(later) if later else None

    # -- writing ------------------------------------------------------------------------

    def _event(self, name: str, item: Mapping[str, Any], at: int, **detail: Any) -> None:
        self.events.append({
            "sequence": len(self.events) + 1, "at_utc": clocks.micros_to_utc_z(at), "event": name,
            "request_id": item["request_id"], "resource_id": item["resource_id"], "detail": detail,
        })

    def enqueue(self, record: Mapping[str, Any], at_utc: str) -> str:
        """Take a request at ``at_utc`` and return its status: waiting, in service or balked."""
        at = clocks.utc_z_to_micros(at_utc)
        if at < self.now:
            raise ValueError("A request cannot arrive before the time this queue has reached")
        spec = self.resources.get(record.get("resource_id")) if type(record) is dict and _named(record.get("resource_id")) else None
        problems = request_problems(record, spec)
        if not problems and record["request_id"] in self.requests:
            problems = [f"request_id: {record['request_id']} is already on this queue"]
        if problems:
            raise ValueError("; ".join(problems))
        self.advance_to(at_utc)
        self.arrivals += 1
        item = {
            **copy.deepcopy(record), "enqueued_at_micros": at, "slot": self.arrivals, "status": WAITING,
            "not_before_micros": None if record["not_before_utc"] is None else clocks.utc_z_to_micros(record["not_before_utc"]),
            "window_until_micros": None if record["window_until_utc"] is None else clocks.utc_z_to_micros(record["window_until_utc"]),
            "remaining_micros": record["service_micros"], "serving_slot": None, "started_at_micros": None,
            "ends_at_micros": None, "escalated": False, "missed_windows": 0, "preemptions": 0, "counted_day": None,
            "waiting_since_micros": at, "waited_micros": 0,
        }
        self.requests[item["request_id"]] = item
        self._open[item["request_id"]] = item
        ahead = len(self.waiting(item["resource_id"])) - 1
        if item["balk_at_waiting"] is not None and ahead >= item["balk_at_waiting"]:
            item["status"] = BALKED
            self._stops_waiting(item, at)
            self._event(BALKED, item, at, waiting_ahead=ahead, balk_at_waiting=item["balk_at_waiting"])
            return BALKED
        self._event(ENQUEUED, item, at, priority_class=item["priority_class"], slot=item["slot"], waiting_ahead=ahead)
        heapq.heappush(self._waiting[item["resource_id"]], self._key(item))
        self._process(at)
        return item["status"]

    def advance_to(self, at_utc: str) -> list[dict[str, Any]]:
        """Move this queue to ``at_utc`` and return the events that happened on the way."""
        target = clocks.utc_z_to_micros(at_utc)
        if target < self.now:
            raise ValueError("A resource queue does not go back in time")
        before = len(self.events)
        while True:
            at = self._next_micros()
            if at is None or at > target:
                break
            self._process(at)
        self.now = target
        return copy.deepcopy(self.events[before:])

    def _process(self, at: int) -> None:
        self.now = at
        working = sorted((item for item in self._open.values() if item["status"] == IN_SERVICE and item["ends_at_micros"] <= at),
                         key=lambda item: (item["ends_at_micros"], item["resource_id"], item["serving_slot"]))
        for item in working:
            slot, ended = item["serving_slot"], item["ends_at_micros"]
            item.update(status=COMPLETED, remaining_micros=0, serving_slot=None, started_at_micros=None, ends_at_micros=None)
            self._event(COMPLETED, item, ended, serving_slot=slot)
        for item in sorted((item for item in self._open.values() if item["status"] == WAITING), key=self._key):
            waited = self._waited(item, at)
            if not item["preemptions"] and left_waiting(at, item["enqueued_at_micros"], item["patience_micros"]):
                item["status"] = TIMED_OUT
                self._stops_waiting(item, at)
                self._event(TIMED_OUT, item, at, waited_micros=waited)
                continue
            if self._open_window(item) is not None and at >= self._open_window(item):
                item["missed_windows"] += 1
                self._event(MISSED_WINDOW, item, at, waited_micros=waited, window_until_utc=item["window_until_utc"])
                if not item["requeue_on_missed_window"]:
                    item["status"] = MISSED_WINDOW
                    self._stops_waiting(item, at)
                    continue
                item["window_until_micros"] = None
                self._event(REQUEUED, item, at, reason="MISSED_WINDOW")
            after = self.resources[item["resource_id"]]["escalate_after_micros"].get(item["priority_class"])
            if after is not None and not item["escalated"] and waited >= after:
                item["escalated"] = True
                self._event(ESCALATED, item, at, waited_micros=waited, escalate_after_micros=after)
        for resource_id in sorted(self.resources):
            self._start_what_can_start(resource_id, at)
        self._open = {name: item for name, item in self._open.items() if item["status"] not in TERMINAL}

    def _start_what_can_start(self, resource_id: str, at: int) -> None:
        heap, held = self._waiting[resource_id], []
        slots = self.resources[resource_id]["slots"]
        while heap:
            key = heapq.heappop(heap)
            item = self.requests[key[3]]
            if item["status"] != WAITING or key != self._key(item):
                continue
            if not may_start(at, self._earliest(item), self._open_window(item)) or self._capped_until(item, at) is not None:
                held.append(key)
                continue
            free = [index for index in self._free_slots(resource_id) if slot_serves(slots[index], item["priority_class"])]
            if not free:
                victims = sorted((other for other in self._open.values()
                                  if other["resource_id"] == resource_id and other["status"] == IN_SERVICE
                                  and interrupts(item["priority_class"], other["priority_class"])
                                  and slot_serves(slots[other["serving_slot"]], item["priority_class"])),
                                 key=lambda other: (-PRIORITY[other["priority_class"]], -other["started_at_micros"], -other["slot"]))
                if not victims:
                    held.append(key)
                    continue
                victim = victims[0]
                free = [victim["serving_slot"]]
                victim["remaining_micros"] = victim["ends_at_micros"] - at
                victim["preemptions"] += 1
                victim.update(status=WAITING, serving_slot=None, started_at_micros=None, ends_at_micros=None, waiting_since_micros=at)
                self._event(PREEMPTED, victim, at, by_request_id=item["request_id"], remaining_micros=victim["remaining_micros"])
                self._event(REQUEUED, victim, at, reason="PREEMPTED")
                held.append(self._key(victim))
            free_wait, earlier = self.resources[resource_id]["free_wait_micros"], item["waited_micros"]
            waited = self._stops_waiting(item, at)
            if self.resources[resource_id]["daily_caps"] and item["counted_day"] is None:
                item["counted_day"] = self._day_key(item, at)
                self.day_starts[item["counted_day"]] = self.day_starts.get(item["counted_day"], 0) + 1
            item.update(status=IN_SERVICE, serving_slot=free[0], started_at_micros=at, ends_at_micros=at + item["remaining_micros"])
            self._event(STARTED, item, at, serving_slot=free[0], waited_micros=waited,
                        chargeable_wait_micros=chargeable_wait_micros(waited, free_wait) - chargeable_wait_micros(earlier, free_wait),
                        ends_at_utc=clocks.micros_to_utc_z(item["ends_at_micros"]))
        for key in held:
            heapq.heappush(heap, key)

    # -- the record holds together --------------------------------------------------------

    def accounting_problems(self) -> list[str]:
        """Return every way the events and the requests disagree. No request leaves without a record."""
        found = []
        by_request: dict[str, list[str]] = {}
        moments: dict[str, list[int]] = {}
        for index, event in enumerate(self.events, 1):
            if event["sequence"] != index or event["event"] not in EVENTS:
                found.append(f"event {index}: out of sequence or of an unknown kind")
            by_request.setdefault(event["request_id"], []).append(event["event"])
            moments.setdefault(event["request_id"], []).append(clocks.utc_z_to_micros(event["at_utc"]))
        if set(by_request) != set(self.requests):
            found.append("requests: the events and the requests do not name the same requests")
        if any(item["status"] not in TERMINAL and self._open.get(name) is not item for name, item in self.requests.items()):
            found.append("a request that has not left is missing from the requests a step reads")
        if sorted(item["slot"] for item in self.requests.values()) != list(range(1, self.arrivals + 1)):
            found.append("requests: the arrival numbers are not 1 to the number of arrivals")
        for request_id, item in sorted(self.requests.items()):
            names = by_request.get(request_id, [])
            status = item["status"]
            leaving = [name for name in names if name in (COMPLETED, BALKED, TIMED_OUT)]
            if status not in STATUSES:
                found.append(f"{request_id}: unknown status")
            elif status == BALKED:
                if names != [BALKED]:
                    found.append(f"{request_id}: a balked request has one event")
                continue
            elif not names or names[0] != ENQUEUED or names.count(ENQUEUED) != 1:
                found.append(f"{request_id}: the first event of a request is its arrival, once")
            elif names.count(MISSED_WINDOW) != item["missed_windows"]:
                found.append(f"{request_id}: its missed windows and its events do not agree")
            elif status in TERMINAL and (names[-1] != status or leaving != ([] if status == MISSED_WINDOW else [status])):
                found.append(f"{request_id}: a request that left has its leaving as its last event, once")
            elif status not in TERMINAL and leaving:
                found.append(f"{request_id}: a request that is still here has an event that says it left")
            if STARTED in names and any(name in (TIMED_OUT, MISSED_WINDOW) for name in names[names.index(STARTED):]):
                found.append(f"{request_id}: a request that had started left as if it never had")
            since, waited = None, 0
            for name, moment in zip(names, moments.get(request_id, [])):
                if name in (ENQUEUED, PREEMPTED):
                    since = moment
                elif since is not None and (name in (STARTED, TIMED_OUT) or (name == MISSED_WINDOW and status == MISSED_WINDOW)):
                    since, waited = None, waited + moment - since
            if (since, waited) != (item["waiting_since_micros"], item["waited_micros"]):
                found.append(f"{request_id}: its wait is not the time its events say it spent in the queue")
            starts, interrupted = names.count(STARTED), names.count(PREEMPTED)
            wanted = interrupted + (1 if status in (IN_SERVICE, COMPLETED) else 0)
            if starts != wanted or interrupted != item["preemptions"]:
                found.append(f"{request_id}: its starts, interruptions and status do not agree")
        for resource_id, spec in sorted(self.resources.items()):
            serving = [item for item in self.requests.values() if item["resource_id"] == resource_id and item["status"] == IN_SERVICE]
            used = [item["serving_slot"] for item in serving]
            if len(set(used)) != len(used) or any(not _whole(index) or not 0 <= index < len(spec["slots"]) for index in used):
                found.append(f"{resource_id}: two requests share a slot, or a slot does not exist")
            elif any(not slot_serves(spec["slots"][item["serving_slot"]], item["priority_class"]) for item in serving):
                found.append(f"{resource_id}: a slot serves a class it is not kept for")
        return found

    # -- snapshot -----------------------------------------------------------------------

    def _payload(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA, "branch_id": self.branch_id, "now_utc": clocks.micros_to_utc_z(self.now),
            "resources": [self.resources[name] for name in sorted(self.resources)],
            "requests": [self.requests[name] for name in sorted(self.requests)],
            "events": self.events, "arrivals": self.arrivals, "day_starts": self.day_starts,
        }

    def snapshot_bytes(self) -> bytes:
        """Return the whole queue as canonical JSON with its SHA-256."""
        return _sealed(self._payload())

    def state_digest(self) -> str:
        return _digest(self._payload())

    def restore_in_place(self, data: bytes) -> None:
        """Replace this queue by a snapshot of its own Branch, after checking that the snapshot holds together."""
        other = ResourceQueue.from_snapshot_bytes(data)
        if other.branch_id != self.branch_id:
            raise ValueError("The snapshot belongs to another Branch")
        self.__dict__.update(other.__dict__)

    @classmethod
    def from_snapshot_bytes(cls, data: bytes, branch_id: Optional[str] = None) -> "ResourceQueue":
        """Read a snapshot. A new ``branch_id`` makes the copy the queue of a fork."""
        try:
            if not isinstance(data, (bytes, bytearray)):
                raise ValueError("a snapshot is bytes")
            record = json.loads(data)
            claimed = record.pop("state_digest")
            if _canonical({**record, "state_digest": claimed}) != bytes(data) or claimed != _digest(record):
                raise ValueError("the bytes are not canonical or the digest does not match")
            if set(record) != {"schema", "branch_id", "now_utc", "resources", "requests", "events", "arrivals", "day_starts"} \
                    or record["schema"] != SCHEMA:
                raise ValueError(f"expected a {SCHEMA} snapshot")
            if branch_id is not None and branch_id == record["branch_id"]:
                raise ValueError("a fork needs a distinct Branch name")
            queue = cls(record["branch_id"] if branch_id is None else branch_id, record["resources"], record["now_utc"])
            if [spec["resource_id"] for spec in record["resources"]] != sorted(queue.resources):
                raise ValueError("the resources are not in order")
            if not _whole(record["arrivals"]) or type(record["day_starts"]) is not dict \
                    or any(not _whole(count) or count < 1 for count in record["day_starts"].values()):
                raise ValueError("the counters are not whole numbers")
            queue.arrivals, queue.day_starts, queue.events = record["arrivals"], record["day_starts"], record["events"]
            for item in record["requests"]:
                queue._take_restored(item)
            if [item["request_id"] for item in record["requests"]] != sorted(queue.requests):
                raise ValueError("the requests are not in order")
            problems = queue.accounting_problems()
            if problems:
                raise ValueError("; ".join(problems))
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            raise ValueError(f"Malformed resource-queue snapshot: {exc}") from exc
        return queue

    def _take_restored(self, item: Any) -> None:
        extra = {"enqueued_at_micros", "slot", "status", "not_before_micros", "window_until_micros", "remaining_micros",
                 "serving_slot", "started_at_micros", "ends_at_micros", "escalated", "missed_windows", "preemptions", "counted_day",
                 "waiting_since_micros", "waited_micros"}
        if type(item) is not dict or set(item) != _REQUEST_KEYS | extra:
            raise ValueError("a request does not have exactly its fields")
        record = {key: item[key] for key in _REQUEST_KEYS}
        problems = request_problems(record, self.resources.get(item["resource_id"]) if _named(item["resource_id"]) else None)
        if problems or item["request_id"] in self.requests:
            raise ValueError("; ".join(problems) or "a request is listed twice")
        whole = ("enqueued_at_micros", "slot", "remaining_micros", "missed_windows", "preemptions", "waited_micros")
        if any(not _whole(item[name]) or item[name] < 0 for name in whole) or type(item["escalated"]) is not bool \
                or item["status"] not in STATUSES or item["enqueued_at_micros"] > self.now \
                or (item["counted_day"] is not None and item["counted_day"] not in self.day_starts):
            raise ValueError(f"{item['request_id']}: a field of its state is not what the queue writes")
        asked = None if item["not_before_utc"] is None else clocks.utc_z_to_micros(item["not_before_utc"])
        window = None if item["window_until_utc"] is None else clocks.utc_z_to_micros(item["window_until_utc"])
        if item["not_before_micros"] != asked or item["window_until_micros"] not in (window, None) \
                or (item["window_until_micros"] is None and window is not None and not item["missed_windows"]):
            raise ValueError(f"{item['request_id']}: its times do not match the request")
        serving = item["status"] == IN_SERVICE
        times = (item["serving_slot"], item["started_at_micros"], item["ends_at_micros"])
        if serving != all(_whole(value) for value in times) or (not serving and any(value is not None for value in times)):
            raise ValueError(f"{item['request_id']}: only a request in service has a slot and its two times")
        if serving and not (item["started_at_micros"] <= self.now < item["ends_at_micros"]
                            and item["ends_at_micros"] - item["started_at_micros"] == item["remaining_micros"] > 0):
            raise ValueError(f"{item['request_id']}: its service does not span the time of the snapshot")
        if not 0 <= item["remaining_micros"] <= item["service_micros"] or (item["status"] == COMPLETED) != (item["remaining_micros"] == 0):
            raise ValueError(f"{item['request_id']}: the time it still needs does not match its status")
        since = item["waiting_since_micros"]
        if (item["status"] == WAITING) != _whole(since) or (since is not None and (not _whole(since) or since > self.now)):
            raise ValueError(f"{item['request_id']}: only a waiting request has the instant its wait began")
        self.requests[item["request_id"]] = item
        if item["status"] not in TERMINAL:
            self._open[item["request_id"]] = item
        if item["status"] == WAITING:
            heapq.heappush(self._waiting[item["resource_id"]], self._key(item))
