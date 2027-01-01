"""What the work costs: the numbers behind GET /v1/performance and the console's Performance page.

Over a time range it takes every task whose last run finished in the range, and from the events works out, for
each, what it cost (every run: task, review and fix), how long its runs took, and how far it succeeded. From
those: the cost per task, per pull request and per goal, each as an average and a median, and the key metric:

    dollar-hours per successfully completed task = Σi (Di × Hi) / Σi Ci

- Di, dollars for attempt i: its `attempt_finished` event's `spent_usd`, what the HTTP Gateway counted.
- Hi, hours for attempt i: from the run's `run_prompt` event, recorded as it starts, to its `attempt_finished`.
- Ci, success: the share of the task's checks that passed. Two are recorded, so two are counted: the code
  host's checks at the pull request's last checked head, and the merge. A task's acceptance checks run inside
  the review and are not recorded apart, so they are not a share of their own yet.

A deploy's smoke task is no work and is left out of everything. A goal's planning task is counted in its
goal's cost and in the total, and is not one of the tasks: it opens no pull request and has nothing to merge.

Beside it, since dollar-hours cannot say why it is high: the tries a merged task took to get to green, its own
runs and its fix runs (a review run checks the work and is not a try), and the share of merged tasks that got
there on the first try, with one run and no fix.

The average is that ratio over the range's tasks. The median is the middle task's own Σ(D × H), among the tasks
that merged. Spend on tasks that did not merge is the wasted spend. Nothing is stored: it is read from the
events each time (tasks/reviewers.py reads them the same way).

Each big figure also has a rate: how fast it moves per day or week, the slope of the trend line its chart draws
(series). The rank on the leaderboard has one too, from each bucket's place on the board (rates).
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from statistics import median
from typing import Any

from meta_harness.tasks import leaderboard

# The events a run is paired from (run_spans): it starts at its run_prompt and ends at its attempt_finished.
RUN_EVENT_TYPES = ("run_prompt", "attempt_finished")
EVENT_TYPES = ("attempt_finished", "run_prompt", "pull_request_opened", "pull_request_checks", "pull_request_merged")
CENT = Decimal("0.01")


def time_of(time_utc: Any) -> datetime | None:
    """An event's recorded time as a datetime, or None when it does not read as one."""
    try:
        return datetime.fromisoformat(str(time_utc).replace("Z", "+00:00"))
    except ValueError:
        return None


def run_of(event: dict) -> str:
    """The run an event names: its payload's run_id, else the event's own. Empty when it names none."""
    return str((event.get("payload") or {}).get("run_id") or event.get("run_id") or "")


@dataclass(frozen=True)
class RunSpan:
    """One run of a task, from its run_prompt to its attempt_finished."""

    task_id: str | None
    run_id: str
    # What the run is for, as its run_prompt names it: task (the coding run), review or fix. Empty when no
    # run_prompt was read for it.
    kind: str
    # When its run_prompt was recorded, and that time as the event gave it. None when no run_prompt was read.
    started: datetime | None
    started_utc: str | None
    # Its attempt_finished event and that event's time. None while the run goes on.
    ended: dict | None
    ended_at: datetime | None

    @property
    def seconds(self) -> float:
        """How long the run took, or 0 when its start or its end is not known."""
        if self.started is None or self.ended_at is None:
            return 0.0
        return max(0.0, (self.ended_at - self.started).total_seconds())


def run_spans(events: list[dict]) -> list[RunSpan]:
    """Every run in the events, the one pairing of run_prompt and attempt_finished that run times, steering and
    the cost figures all use, so they never disagree on what ran and for how long.

    A run is a task and a run id (run_of). It starts at its first run_prompt and ends at the next attempt_finished
    of the same run, so a run id used again after its run ended (a task sent back with no pull request numbers
    its runs from 1 again) is a new run. An attempt_finished with no run_prompt read for it is a run with no
    start. A run_prompt with nothing after it is a run going now. Finished runs come first, in the order they
    ended, then the runs going now, in the order they started."""
    going: dict[tuple[str | None, str], dict] = {}
    spans: list[RunSpan] = []

    def span(task_id: str | None, run: str, begun: dict | None, ended: dict | None) -> RunSpan:
        return RunSpan(
            task_id=task_id,
            run_id=run,
            kind=str((begun.get("payload") or {}).get("kind") or "") if begun else "",
            started=time_of(begun.get("time_utc")) if begun else None,
            started_utc=begun.get("time_utc") if begun else None,
            ended=ended,
            ended_at=time_of(ended.get("time_utc")) if ended else None,
        )

    for event in sorted(events, key=lambda e: e.get("position", 0)):
        task_id, run, kind = event.get("task_id"), run_of(event), event.get("event_type")
        if kind == "run_prompt" and run:
            going.setdefault((task_id, run), event)
        elif kind == "attempt_finished":
            spans.append(span(task_id, run, going.pop((task_id, run), None) if run else None, event))
    return spans + [span(task_id, run, begun, None) for (task_id, run), begun in going.items()]


def first_record(events: list[dict]) -> str | None:
    """The date (UTC) of the earliest event the page reads, or None with no event."""
    times = [at for at in (time_of(e.get("time_utc")) for e in events) if at]
    if not times:
        return None
    return (
        min(t if t.tzinfo else t.replace(tzinfo=timezone.utc) for t in times)
        .astimezone(timezone.utc)
        .date()
        .isoformat()
    )


def _usd(value: Any) -> Decimal:
    try:
        return Decimal(str(value or 0))
    except InvalidOperation:
        return Decimal(0)


def per_task(events: list[dict]) -> dict[str, dict]:
    """Each task's cost, hours, dollar-hours and success, from its events, with when its last run finished."""
    found: dict[str, dict] = defaultdict(
        lambda: {
            "usd": Decimal(0),
            "review_usd": Decimal(0),
            "hours": 0.0,
            "dollar_hours": 0.0,
            "runs": 0,
            "tries": 0,
            "pr": False,
            "checks": None,
            "merged": False,
            "last": None,
        }
    )
    for run in run_spans(events):
        if not run.task_id or run.ended is None:
            continue
        task, payload, at = found[run.task_id], run.ended.get("payload") or {}, run.ended_at
        usd = _usd(payload.get("spent_usd"))
        hours = run.seconds / 3600
        task["usd"] += usd
        if payload.get("tier") in ("review", "fix"):
            task["review_usd"] += usd
        task["hours"] += hours
        task["dollar_hours"] += float(usd) * hours
        task["runs"] += 1
        if payload.get("tier") != "review":
            task["tries"] += 1
        if at and (task["last"] is None or at > task["last"]):
            task["last"] = at
    for event in sorted(events, key=lambda e: e.get("position", 0)):
        task_id, payload, kind = event.get("task_id"), event.get("payload") or {}, event["event_type"]
        if not task_id:
            continue
        task = found[task_id]
        if kind == "pull_request_opened":
            task["pr"] = True
        elif kind == "pull_request_checks" and payload.get("state") in ("passed", "failed"):
            # The newest stands: the checks at the last head the task had checked.
            task["checks"] = payload["state"] == "passed"
        elif kind == "pull_request_merged":
            task["merged"] = True
            task["pr"] = True
    for task in found.values():
        # The share of its recorded checks that passed: the code host's checks, and the merge.
        task["success"] = (int(bool(task["checks"])) + int(task["merged"])) / 2
    return dict(found)


def _both(values: list[float]) -> dict[str, Any]:
    """The average and the median of some amounts, and how many there are. None with nothing to count."""
    if not values:
        return {"average": None, "median": None, "count": 0}
    return {"average": round(sum(values) / len(values), 4), "median": round(median(values), 4), "count": len(values)}


# Task types that are not work on a repo: a deploy's smoke task is left out, and a goal's planning task is only
# part of its goal's cost.
SMOKE, PLAN = "smoke", "plan"


def summary(
    events: list[dict],
    goals: dict[str, str | None],
    since: datetime,
    until: datetime,
    types: dict[str, str] | None = None,
    tasks_found: dict[str, dict] | None = None,
) -> dict:
    """The Performance page's numbers for the tasks whose last run finished in [since, until). goals: each
    task's goal, by task id (None for a task of no goal). types: each task's type, by task id. tasks_found:
    per_task(events) when the caller worked it out already, as `series` does once for every bucket."""
    types = types or {}
    ran = {
        task_id: task
        for task_id, task in (tasks_found if tasks_found is not None else per_task(events)).items()
        if task["last"] is not None and since <= task["last"] < until and task["runs"] and types.get(task_id) != SMOKE
    }
    planning = sum((t["usd"] for task_id, t in ran.items() if types.get(task_id) == PLAN), Decimal(0))
    tasks = {task_id: task for task_id, task in ran.items() if types.get(task_id) != PLAN}
    costs = [float(t["usd"]) for t in tasks.values()]
    with_pr = [float(t["usd"]) for t in tasks.values() if t["pr"]]
    by_goal: dict[str, float] = defaultdict(float)
    for task_id, task in ran.items():
        if goals.get(task_id):
            by_goal[goals[task_id]] += float(task["usd"])
    merged = [t for t in tasks.values() if t["merged"]]
    succeeded = sum(t["success"] for t in tasks.values())
    total = sum((t["usd"] for t in ran.values()), Decimal(0))
    wasted = sum((t["usd"] for t in tasks.values() if not t["merged"]), Decimal(0))
    review = sum((t["review_usd"] for t in tasks.values()), Decimal(0))
    return {
        "tasks": len(tasks),
        "merged": len(merged),
        "cost_per_task": _both(costs),
        "cost_per_pull_request": _both(with_pr),
        "cost_per_goal": _both(list(by_goal.values())),
        "dollar_hours_per_completed_task": {
            # Σ(D × H) over every attempt of the range's tasks, over Σ C: failed work counts against the number.
            "average": round(sum(t["dollar_hours"] for t in tasks.values()) / succeeded, 4) if succeeded else None,
            "median": round(median(t["dollar_hours"] for t in merged), 4) if merged else None,
            "count": len(merged),
        },
        # How many tries a merged task took: its own runs and its fix runs.
        "tries_to_green": _both([float(t["tries"]) for t in merged]),
        "first_try_green": {
            "rate": round(sum(1 for t in merged if t["tries"] <= 1) / len(merged), 4) if merged else None,
            "count": sum(1 for t in merged if t["tries"] <= 1),
            "of": len(merged),
        },
        "total_usd": str(total.quantize(CENT)),
        "wasted_usd": str(wasted.quantize(CENT)),
        "review_loop_usd": str(review.quantize(CENT)),
        "planning_usd": str(planning.quantize(CENT)),
        "hours": round(sum(t["hours"] for t in tasks.values()), 2),
    }


# The numbers a big figure on the Performance page shows over time, and which part of each is its value on a
# chart: the average for most, the rate for the share merged on the first try.
CHARTED = (
    "cost_per_task",
    "cost_per_pull_request",
    "cost_per_goal",
    "dollar_hours_per_completed_task",
    "tries_to_green",
    "first_try_green",
)
BUCKETS = {"day": 1, "week": 7}


def trend(values: list[float | None]) -> dict[str, float] | None:
    """The straight line that fits the values best (least squares), by their place: its slope per bucket and
    its value at the first bucket. None with fewer than two values to fit."""
    points = [(i, v) for i, v in enumerate(values) if v is not None]
    if len(points) < 2:
        return None
    n = len(points)
    mean_x = sum(x for x, _ in points) / n
    mean_y = sum(y for _, y in points) / n
    spread = sum((x - mean_x) ** 2 for x, _ in points)
    if spread == 0:
        return None
    slope = sum((x - mean_x) * (y - mean_y) for x, y in points) / spread
    return {"slope": round(slope, 6), "intercept": round(mean_y - slope * mean_x, 6)}


def series(
    events: list[dict],
    goals: dict[str, str | None],
    since: datetime,
    until: datetime,
    types: dict[str, str] | None = None,
    bucket: str = "day",
    tasks_found: dict[str, dict] | None = None,
) -> dict:
    """Each big Performance figure over [since, until), a day or a week at a time: for each bucket its average,
    median and count (the share and its count for the first-try figure), with the figure over the whole range
    and a trend line through the buckets' values. A bucket with no task has no value: it is a gap, not a zero.
    tasks_found: per_task(events) when the caller worked it out already.

    Raises:
        ValueError: bucket is not day or week.
    """
    if bucket not in BUCKETS:
        raise ValueError(f"bucket {bucket!r} is not one of {', '.join(BUCKETS)}")
    step = timedelta(days=BUCKETS[bucket])
    found = tasks_found if tasks_found is not None else per_task(events)
    starts: list[datetime] = []
    at = since
    while at < until:
        starts.append(at)
        at += step
    per_bucket = [summary(events, goals, start, min(start + step, until), types, found) for start in starts]
    whole = summary(events, goals, since, until, types, found)
    metrics: dict[str, dict] = {}
    for name in CHARTED:
        if name == "first_try_green":
            values = [b[name]["rate"] for b in per_bucket]
            metrics[name] = {"rate": values, "count": [b[name]["of"] for b in per_bucket], "overall": whole[name]}
        else:
            values = [b[name]["average"] for b in per_bucket]
            metrics[name] = {
                "average": values,
                "median": [b[name]["median"] for b in per_bucket],
                "count": [b[name]["count"] for b in per_bucket],
                "overall": whole[name],
            }
        metrics[name]["trend"] = trend(values)
    return {"bucket": bucket, "buckets": [start.date().isoformat() for start in starts], "metrics": metrics}


def rates(
    events: list[dict],
    goals: dict[str, str | None],
    since: datetime,
    until: datetime,
    types: dict[str, str] | None = None,
    bucket: str = "day",
    tasks_found: dict[str, dict] | None = None,
) -> dict[str, float | None]:
    """How fast each big figure moves per bucket, positive when it rises: the slope of the trend line its chart
    draws (series), so a figure's rate and its chart always agree. `rank` is the places on the leaderboard gained
    per bucket, from each bucket's average dollar-hours placed on the board, so a move toward first place is
    positive. None for a figure with no trend, such as one with a value in fewer than two buckets.

    Raises:
        ValueError: bucket is not day or week.
    """
    charted = series(events, goals, since, until, types, bucket, tasks_found)["metrics"]
    found: dict[str, float | None] = {
        name: metric["trend"]["slope"] if metric["trend"] else None for name, metric in charted.items()
    }
    places: list[float | None] = []
    for value in charted["dollar_hours_per_completed_task"]["average"]:
        place = leaderboard.board(value)["rank"] if value is not None else None
        places.append(float(place) if place is not None else None)
    line = trend(places)
    # A lower place is a better one: a falling place is places gained.
    found["rank"] = 0.0 - line["slope"] if line else None
    return found


def with_rates(
    events: list[dict],
    goals: dict[str, str | None],
    since: datetime,
    until: datetime,
    types: dict[str, str] | None = None,
    bucket: str = "day",
) -> dict:
    """The Performance page's numbers (summary) with how fast each moves (rates), worked out from one reading of
    the events, so the numbers and their rates are of the same tasks.

    Raises:
        ValueError: bucket is not day or week.
    """
    found = per_task(events)
    return {
        **summary(events, goals, since, until, types, found),
        "rates": rates(events, goals, since, until, types, bucket, found),
    }
