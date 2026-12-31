"""What counts as work for User activity and the Overview's rolling window: counts and sums only.

GET /v1/sysadmin/users/activity (sysadmin.py) serves each figure per bucket, from the first record to today, for
every console user with a record and for System, Muxxy's own goals (the sysadmin goals), which count toward no user:

- merged: pull requests merged, from the tasks' pull_request_merged events, counted by activity.merged_by_day as
  the Repos page's chart counts them;
- goals_started: goals started, on the day each first started (started_at), and apart by goal type
  (goal_types.type_from);
- documents_reviewed: reviews of a goal's document that read it through: each document_review_finished event whose
  state is not one of review_run.NOT_READ;
- goals_met: each goal_met event, as the Repos page's days of activity count them;
- tasks_run: the tasks of the person's goals, on the day each was made, as User statistics counts them;
- spend: what the person's work cost, from the daily costs User statistics adds up, on the costs' own day;
- active_users: 1 in a bucket where the person has any of the figures above or a recorded PR creation.
  System is no user, so never active.

A goal, its tasks and its costs count for whoever the goal is (sysadmin.WHOSE), as on User statistics. Days are in
the viewer's zone (tz), except spend, whose days the costs keep. The span and its buckets are series.span_of's, as
the Repos page's chart, so both follow one rule. The answer names users and counts: no goal, task or document.
"""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, tzinfo
from typing import Any

from meta_harness import code_hosts, owners
from meta_harness.costs import series
from meta_harness.planner import activity, goal_types, review_run
from meta_harness.planner.progress import EventReader
from meta_harness.tasks import performance

# How a figure's values read and add up: a number of things, dollars, or people active in a bucket, whose total
# over a span counts each person once.
COUNT, USD, USERS = "count", "usd", "users"


@dataclass(frozen=True)
class Figure:
    """One figure the tab draws: its key in the answer, its name, how it reads and whether it is served by goal
    type too."""

    key: str
    label: str
    unit: str
    by_type: bool = False


MERGED, CREATED, STARTED, REVIEWED, MET, TASKS, SPEND, ACTIVE = (
    "merged",
    "created_prs",
    "goals_started",
    "documents_reviewed",
    "goals_met",
    "tasks_run",
    "spend",
    "active_users",
)
# In the order the tab offers them.
FIGURES = (
    Figure(MERGED, "Pull requests merged", COUNT),
    Figure(STARTED, "Goals started", COUNT, by_type=True),
    Figure(REVIEWED, "Documents reviewed", COUNT),
    Figure(MET, "Goals met", COUNT),
    Figure(TASKS, "Tasks run", COUNT),
    Figure(SPEND, "Spend", USD),
    Figure(ACTIVE, "Active users", USERS),
)
# A known creation proves activity, but older merged PRs lack creation records. Only the rolling
# summary reports creation counts: it can say when the count is unknown.
DOINGS = tuple(figure.key for figure in FIGURES if figure.key != ACTIVE) + (CREATED,)
# The goal events the figures count.
GOAL_EVENTS = ("goal_met", "document_review_finished")
CREATION = "pull_request_created"
TASK_EVENTS = (*activity.MERGE_TYPES, CREATION)


@dataclass(frozen=True)
class Rows:
    """What the figures are made from, as sysadmin.rows reads it. people: every console user's email. goals: each
    goal's id, whose it is (who), started_at and the columns its type is read from. tasks: each task of a goal's id,
    who and created_at. spend: what each one's work cost each day (who, day, usd)."""

    people: set[str]
    goals: list[dict[str, Any]]
    tasks: list[dict[str, Any]]
    spend: list[dict[str, Any]]


class _Counts:
    """Each one's value per day of each figure, and of goals started by type, for the people asked about and
    System alone."""

    def __init__(self, people: set[str]) -> None:
        self.counted = people | {owners.SYSTEM}
        self.days: dict[str, dict[str, dict[date, float]]] = {}
        self.types: dict[str, dict[str, dict[date, float]]] = {}

    def add(self, who: str, figure: str, day: date, value: float, kind: str | None = None) -> None:
        if who not in self.counted or not value:
            return
        mine = self.days.setdefault(who, {}).setdefault(figure, {})
        mine[day] = mine.get(day, 0) + value
        if kind is not None:
            typed = self.types.setdefault(who, {}).setdefault(kind, {})
            typed[day] = typed.get(day, 0) + value


def _whose(task: dict[str, Any]) -> str:
    """Whose a task's work is: its goal's (sysadmin.WHOSE)."""
    return task["who"]


def creation(event: dict) -> tuple[str, datetime | None]:
    """The original creation, never the time Muxxy recorded, recovered or reopened the pull request."""
    payload = event.get("payload") or {}
    key = code_hosts.pull_key(payload.get("pr_url") or "")
    at = performance.time_of(payload.get("created_at"))
    return key, at.astimezone(UTC) if at and at.tzinfo else None


def timed_merge(event: dict) -> dict:
    """A sweep can discover an earlier merge. Its event carries the host's time when known."""
    at = (event.get("payload") or {}).get("merged_at")
    return {**event, "time_utc": at} if at else event


@dataclass(frozen=True)
class Doing:
    """One piece of work, before the chart groups it by day or the Overview applies its cutoff."""

    who: str
    figure: str
    at: datetime
    kind: str | None = None
    pull: str | None = None


def work(
    goals: list[dict], tasks: list[dict], goal_events: Iterable[dict], creations: Iterable[dict]
) -> Iterator[Doing]:
    """Work whose source is the same for both views. Merges and spend come in by day or by exact time."""
    for goal in goals:
        if goal.get("started_at"):
            kind = goal_types.type_from(goal, goal_types.kept_in(goal)).name
            yield Doing(goal["who"], STARTED, goal["started_at"], kind)
    for task in tasks:
        yield Doing(task["who"], TASKS, task["created_at"])
    whose_goal = {goal["id"]: goal["who"] for goal in goals}
    for event in goal_events:
        who = whose_goal.get(activity.goal_of(event))
        if who is None or not event.get("time_utc"):
            continue
        if event["event_type"] == "goal_met":
            yield Doing(who, MET, datetime.fromisoformat(event["time_utc"]))
        elif (event.get("payload") or {}).get("state") not in review_run.NOT_READ:
            yield Doing(who, REVIEWED, datetime.fromisoformat(event["time_utc"]))
    whose_task = {task["id"]: task["who"] for task in tasks}
    seen = set()
    for event in creations:
        key, at = creation(event)
        who = whose_task.get(event.get("task_id"))
        if who and key and at and key not in seen:
            seen.add(key)
            yield Doing(who, CREATED, at, pull=key)


def active(who: str, figure: str) -> bool:
    """An account is active for any of the figures, except System, which is never a person."""
    return who != owners.SYSTEM and figure in DOINGS


def _counted(rows: Rows, reader: EventReader, zone: tzinfo) -> _Counts:
    """Each figure per day for each one, from the rows and the events of their tasks and goals. The events are read
    for the whole deployment in two reads, the pull requests and the goals' events, of only the types counted."""
    counts = _Counts(rows.people)
    pulls = activity.task_events(reader, None, TASK_EVENTS) if rows.tasks else {}
    goals = activity.goal_events(reader, None, GOAL_EVENTS) if rows.goals else []
    created = (event for events in pulls.values() for event in events if event["event_type"] == CREATION)
    for one in work(rows.goals, rows.tasks, goals, created):
        counts.add(one.who, one.figure, one.at.astimezone(zone).date(), 1, one.kind)
    merges = {
        task_id: [timed_merge(e) for e in events if e["event_type"] in activity.MERGE_TYPES]
        for task_id, events in pulls.items()
    }
    for who, by_day in activity.merged_by_day(rows.tasks, merges, zone, _whose).items():
        for day, count in by_day.items():
            counts.add(who, MERGED, day, count)
    for cost in rows.spend:
        counts.add(cost["who"], SPEND, cost["day"], float(cost["usd"]))
    return counts


def _rounded(values: list[float], figure: str) -> list[float]:
    """A figure's values as served: dollars to the ten-thousandth, as every cost is, and counts as they are."""
    return [round(v, 4) for v in values] if figure == SPEND else values


def answer(rows: Rows, reader: EventReader, now: datetime | None = None, tz: str | None = None) -> dict[str, Any]:
    """Each one's figures per bucket, from the first day any figure counts to today in the viewer's zone (tz, UTC
    when none). The bucket follows the span (series.span_of). Each one served has a value of each figure in each
    bucket (values) and goals started by goal type (by_type), the people by email and System, as `system`, last.
    One with nothing in the span is left out. The figures and the goal types come with their names, in the order
    the tab offers them."""
    zone = activity.zone_of(tz)
    today = (now or datetime.now(UTC)).astimezone(zone).date()
    counts = _counted(rows, reader, zone)
    span = series.span_of((day for figures in counts.days.values() for days in figures.values() for day in days), today)
    served = []
    for who in sorted(counts.days, key=lambda w: (w == owners.SYSTEM, w)):
        mine = counts.days[who]
        values = {key: _rounded(span.fold(mine.get(key, {})), key) for key in DOINGS}
        # System is no user, so it is never an active one.
        is_active = [int(any(values[key][n] and active(who, key) for key in DOINGS)) for n in range(len(span.starts))]
        if not any(any(v) for v in values.values()):
            continue
        typed = {kind: span.fold(days) for kind, days in counts.types.get(who, {}).items()}
        served.append(
            {
                "user": who,
                "values": {f.key: is_active if f.key == ACTIVE else values[f.key] for f in FIGURES},
                "by_type": {STARTED: {kind: days for kind, days in typed.items() if any(days)}},
            }
        )
    return {
        **span.served(),
        "figures": [{"key": f.key, "label": f.label, "unit": f.unit, "by_type": f.by_type} for f in FIGURES],
        "goal_types": [{"key": kind.name, "label": goal_types.served(kind)["label"]} for kind in goal_types.TYPES],
        "users": served,
    }
