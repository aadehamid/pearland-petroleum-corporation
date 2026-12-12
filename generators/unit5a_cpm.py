"""Pure replay of a PPC-issued shift network. No external services or schedule writes."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from graphlib import TopologicalSorter


@dataclass
class Window:
    load: dict[int, int]  # Inclusive staffed shifts. Keys are in time order.
    drivers: tuple[str, ...]
    float_shifts: int | None = None  # Only the unchanged issue has a backward pass.

    @property
    def first(self) -> int:
        return next(iter(self.load))

    @property
    def last(self) -> int:
        return next(reversed(self.load))


def rotation(shift: int) -> str:
    return "day" if shift % 2 else "night"


def _graph(network, tasks):
    before = {key: {} for key in tasks}
    after = {key: [] for key in tasks}
    for edge in network["links"]:
        u, v = edge["predecessor"], edge["successor"]
        if (u not in tasks or v not in tasks or u in before[v] or edge["kind"] not in ("FS", "SS")
                or type(edge["lag"]) is not int or edge["lag"] < 0 or not edge["reason"].strip()):
            raise ValueError("Invalid or duplicate dependency")
        before[v][u] = edge
        after[u].append(v)
    if ([k for k in tasks if not before[k]] != [network["start_activity"]]
            or [k for k in tasks if not after[k]] != [network["handback_activity"]]):
        raise ValueError("Each activity needs a path from the outage start through handback")
    return tuple(TopologicalSorter(before).static_order()), before, after


def _release(edge, slot):
    if edge["kind"] == "FS":
        return slot.last + 1 + edge["lag"]
    # For a partial handoff both the elapsed lag and the work threshold apply.
    threshold = edge.get("required_person_shifts", 0)
    earliest = slot.first + edge["lag"]
    if not threshold:
        return earliest
    for shift, people in slot.load.items():
        threshold -= people
        if threshold <= 0:
            return max(earliest, shift + 1)
    raise ValueError("Partial handoff exceeds the planned work")


def _staffing_trial(task, start, effort, lost, pattern):
    rule = task.get("reduced_coverage")
    if not rule or pattern not in ("day", "night", "both") or type(lost) is not int or lost < 1:
        raise ValueError("No issued productivity basis for that crew change")
    crews = rule["crews_per_shift"]
    if lost > crews:
        raise ValueError("The loss exceeds the assigned crews")
    if lost == crews and pattern == "both":
        raise ValueError("No coverage remains. Handback needs a replacement or recovery date.")
    load = {}
    # Even if only one crew remains on alternate shifts it can work one unit per day.
    for shift in range(start, start + 2 * effort):
        available = crews - lost if pattern in ("both", rotation(shift)) else crews
        if available:
            load[shift] = min(effort, available * rule["people_per_crew"])
            effort -= load[shift]
            if not effort:
                return load
    raise ValueError("No feasible coverage for the remaining work")


def solve(network: dict, activities: list[dict], *, basis: str = "current",
          delay: tuple[str, int] | None = None,
          loss: tuple[str, int, str] | None = None) -> dict[str, Window]:
    """Use only durations from the issue. Rebuild every start from explicit constraints.

    A delay postpones one start by elapsed shifts. A loss removes equal-sized
    crews from one or both rotations until the assigned effort is complete.
    Trials hold the rest of the plan fixed except where dependencies force moves.
    """
    rows = {r["activity_id"]: r for r in activities}
    tasks = {t["activity_id"]: t for t in network["tasks"]}
    if (basis not in ("baseline", "current") or len(rows) != len(activities)
            or len(tasks) != len(network["tasks"]) or rows.keys() != tasks.keys()):
        raise ValueError("The complete matching activity set is required")
    if delay and (delay[0] not in tasks or type(delay[1]) is not int or delay[1] < 0):
        raise ValueError("A delay needs a scheduled activity and whole elapsed shifts")
    if loss and (loss[0] not in tasks or delay):
        raise ValueError("Choose one assigned activity and one change")
    order, before, after = _graph(network, tasks)
    plan = {}
    for key in order:
        task, row = tasks[key], rows[key]
        step = network["calendar_steps"][task["calendar_id"]]
        span = row[basis + "_finish_shift"] - row[basis + "_start_shift"]
        if step not in (1, 2) or span < 0 or span % step:
            raise ValueError("Inconsistent working calendar")
        releases = {u: _release(link, plan[u]) for u, link in before[key].items()}
        start = max([task["not_before_shift"], *releases.values()])
        drivers = tuple(u for u in releases if releases[u] == start)
        start += -start % step
        if delay and delay[0] == key:
            if delay[1]:
                drivers = ()
            start += delay[1]
            start += -start % step
        people = row["headcount_per_shift"]
        if loss and loss[0] == key:
            load = _staffing_trial(task, start, (span // step + 1) * people, loss[1], loss[2])
        else:
            load = dict.fromkeys(range(start, start + span + 1, step), people)
        plan[key] = Window(load, drivers)

    if delay or loss:
        return plan

    # In the issued plan each release moves with its predecessor. Round
    # latest starts down to the previous working shift on split calendars.
    latest = {}
    for key in reversed(order):
        slot = plan[key]
        step = network["calendar_steps"][tasks[key]["calendar_id"]]
        limit = min((latest[v] - (_release(before[v][key], slot) - slot.first)
                     for v in after[key]), default=slot.first)
        latest[key] = limit - limit % step
        slot.float_shifts = latest[key] - slot.first
    return plan


def capacity_gaps(plan: dict[str, Window], activities: list[dict], caps: dict[str, int],
                  total_shifts: int) -> list[dict]:
    """Count uncovered person-shifts against each day's two-rotation cap within the issue."""
    demand = Counter()
    for row in activities:
        for shift, people in plan[row["activity_id"]].load.items():
            if shift <= total_shifts:
                demand[(shift + 1) // 2, row["primary_craft"]] += people
    return [{"day": day, "trade": trade, "demand": n, "cap": caps[trade], "unfilled": n - caps[trade]}
            for (day, trade), n in sorted(demand.items()) if n > caps[trade]]
