# Created by the meta-harness in run t-7a44fb0ad677:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""How long a goal has been running, worked out from recorded times.

The total comes only from records: the goal's started_at, its goal_changed events (status changes), its
planning runs (plan_requested), the reviews of its document (document_review_started) and its tasks' task_created
and task_status_changed events. Nothing is stored, so a reload or a restart of the service gives the same total.
The rule is in docs/technical-design.md.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from meta_harness.planner import goal_types, planning_spend

# While the goal has one of these statuses, time does not count.
STOPPED_STATUSES = frozenset({"paused", "met", "canceled"})
# A work task that has reached one of these holds no work. Only closed is done.
GONE = frozenset({"closed", "canceled"})
# A review of a goal's document starting (review_run.started for document_review.Document): a goal from a document
# starts its work with the review, before any plan, so its clock starts at its first review.
DOCUMENT_REVIEW_STARTED = "document_review_started"
EVENT_TYPES = ("goal_changed", "plan_requested", DOCUMENT_REVIEW_STARTED, "task_created", "task_status_changed")
# The records that start work: a planning run, and a review of the goal's document. Either starts the clock again
# after the last work task ended.
STARTS = ("plan_requested", DOCUMENT_REVIEW_STARTED)


def _time(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _status_change(event: dict) -> dict | None:
    change = ((event.get("payload") or {}).get("changes") or {}).get("status")
    return change if isinstance(change, dict) else None


def _planning_tasks(goal: dict, ordered: list[dict]) -> set[str]:
    """The goal's planning tasks, which are not work: those its planning runs started, its planning task now,
    and every task made as a planning type, such as a review of the plan, which records no planning run."""
    found: list[Any] = [(e.get("payload") or {}).get("task_id") for e in ordered if e["event_type"] == "plan_requested"]
    found += [
        e.get("task_id") or (e.get("payload") or {}).get("task_id")
        for e in ordered
        if e["event_type"] == "task_created"
        and (e.get("payload") or {}).get("task_type") in planning_spend.PLANNING_TYPES
    ]
    found.append(goal.get("plan_task_id"))
    return {str(task_id) for task_id in found if task_id}


def figure(goal: dict, events: list[dict], now: datetime) -> dict:
    """The goal's running time as of now.

    Returns running_seconds (None when the records are not enough), running_since (when the stretch now
    counting began, None when nothing counts) and running_as_of (now). goal: the goal row. events: the goal's
    events.
    """
    total, since = _total(goal, events, now)
    return {
        "running_seconds": None if total is None else round(total, 3),
        "running_since": since.isoformat() if since else None,
        "running_as_of": now.isoformat(),
    }


def _total(goal: dict, events: list[dict], now: datetime) -> tuple[float | None, datetime | None]:
    ordered = sorted((e for e in events if e.get("event_type") in EVENT_TYPES), key=lambda e: e.get("position") or 0)
    planning_tasks = _planning_tasks(goal, ordered)
    plan_times = [_time(e.get("time_utc")) for e in ordered if e["event_type"] == "plan_requested"]
    plan_times = [t for t in plan_times if t is not None]
    # A goal from a document reviews it, and may fix it, before its first plan: its first stage is its first review.
    review_times = [_time(e.get("time_utc")) for e in ordered if e["event_type"] == DOCUMENT_REVIEW_STARTED]
    work_starts = [t for t in (*plan_times, *review_times) if t is not None]
    started_at = _time(goal.get("started_at"))
    if goal_types.takes_in(goal):
        # A watching goal's first plan is saved with no planning run, and its intakes plan while it is active:
        # it starts when it starts, or at a planning run from before it watched.
        begins = [t for t in (*plan_times, started_at) if t is not None]
        start = min(begins) if begins else None
    elif work_starts:
        start = min(work_starts)
    elif goal.get("plan_task_id") or goal.get("plan_approved_at"):
        # Planned, with no planning run on record: counting from started_at would leave the planning out.
        return None, None
    else:
        start = started_at

    # Each status change must carry on from the one before it, and the last must be the goal's status now.
    # Otherwise a pause is missing from the records, and any figure would be a guess.
    status = goal.get("status")
    chain = [
        (c.get("from"), c.get("to")) for e in ordered if e["event_type"] == "goal_changed" if (c := _status_change(e))
    ]
    if any(a[1] != b[0] for a, b in zip(chain, chain[1:], strict=False)):
        return None, None
    if chain and chain[-1][1] != status:
        return None, None
    if start is None:
        # Never started: only a goal still saved, or canceled before it started, has nothing to count.
        return (0.0, None) if status in {"paused", "canceled"} else (None, None)
    if not chain and status not in {"reviewing", "planning", "active"}:
        return None, None

    current = chain[0][0] if chain else status
    open_work: set[str] = set()
    ended_done = False  # the last task to end ended done, and none is open
    started = False
    total = 0.0
    since: datetime | None = None
    cursor = start
    steps: list[tuple[datetime, int, dict | None]] = [(start, 0, None)]
    for e in ordered:
        t = _time(e.get("time_utc"))
        if t is not None:
            steps.append((t, 1, e))
    steps.sort(key=lambda s: (s[0], s[1]))

    def counts() -> bool:
        return started and current not in STOPPED_STATUSES and not ended_done

    for t, _, e in steps:
        if counts() and t > cursor:
            total += (t - cursor).total_seconds()
        cursor = max(cursor, t)
        if e is None:
            started = True
        elif e["event_type"] == "goal_changed":
            if change := _status_change(e):
                current = change.get("to")
        elif e["event_type"] in STARTS:
            ended_done = False  # a new planning run, or a review of the document, is work starting
        else:
            payload = e.get("payload") or {}
            task_id = e.get("task_id") or payload.get("task_id")
            if task_id and task_id not in planning_tasks:
                to = payload.get("to") if e["event_type"] == "task_status_changed" else payload.get("status")
                if to in GONE:
                    open_work.discard(task_id)
                    ended_done = to == "closed" and not open_work
                else:
                    open_work.add(task_id)
                    ended_done = False
        if not counts():
            since = None
        elif since is None:
            since = cursor
    if counts() and now > cursor:
        total += (now - cursor).total_seconds()
    return total, since if counts() else None


def give(goal: dict, read: Callable[..., dict[str, Any]], now: datetime | None = None) -> None:
    """Add the running time fields to the goal. read: the event client's read. A goal whose events cannot be
    read gets no figure, and the goal is still shown."""
    from meta_harness.events import pages

    now = now or datetime.now(UTC)
    try:
        found = pages.every(read, goal_id=goal["id"], event_type=",".join(EVENT_TYPES))
        goal.update(figure(goal, found, now))
    except Exception:  # noqa: BLE001 - a goal's page does not fail for want of its running time
        goal.update({"running_seconds": None, "running_since": None, "running_as_of": now.isoformat()})
