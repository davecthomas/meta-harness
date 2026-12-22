"""A person's milestones on Muxxy: their first merged pull request and their first goal met, each celebrated once.

Muxxy's own records decide them: the `pull_request_merged` events that the merged pull requests are counted from
(planner/activity.py MERGE_TYPES), and the `goal_met` events. A goal's work is its owner's, or its creator's where
it names none (owners.owner_of). A sysadmin goal is Muxxy's own work and nobody's milestone.

A pass reads the event log from where it last read (`planner.milestone_read`), so each event is read once and no
page a person opens reads any. The first milestone of a kind it finds for a person adds that person's notice
(notices.py), and a later one adds nothing: a person has one notice of each milestone. The console reads the
notices that are due and celebrates each once.

The migration that made the notices kept every milestone reached before it as seen, and started the pass after the
newest event then, so nobody is celebrated for a first merge from before this release.
"""

import logging
from collections import OrderedDict
from datetime import UTC, datetime
from typing import Any

from meta_harness import db, owners
from meta_harness.planner import notices, store
from meta_harness.tasks.client import TaskApiError

log = logging.getLogger("meta_harness.planner")

# Each milestone, by the event that reaches it.
MILESTONES = {notices.KINDS[kind].event: kind for kind in (notices.FIRST_MERGE, notices.FIRST_GOAL_MET)}
# How often the pass reads the log: a celebration shows this long after its milestone at most.
EVERY_SECONDS = 15.0
EVENTS_PER_READ = 500
# How far before where it last read each turn starts. An event can commit after one with a higher position that a
# read already passed, as the event service's tail allows for (events/service.py REREAD_WINDOW). An event read
# again is known by its id, and a notice is added once for its key either way.
REREAD = 1000
# The ids of the events read lately, the newest last, so an event read again is passed over.
HANDLED_MOST = 5000
_handled: OrderedDict[str, None] = OrderedDict()


def forget() -> None:
    """Forgets the events read lately: for tests."""
    _handled.clear()


def _at(event: dict[str, Any]) -> datetime | None:
    """When the event happened, or None when it does not say."""
    try:
        at = datetime.fromisoformat(str(event["time_utc"]).replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return None
    return at if at.tzinfo is not None else at.replace(tzinfo=UTC)


def _task(tasks: Any, task_id: str | None) -> dict[str, Any] | None:
    """The task a merge is of, or None for a merge of no task, or of one the Task API no longer has."""
    if not task_id:
        return None
    try:
        return tasks.get(task_id)
    except TaskApiError as err:
        if err.status == 404:
            return None
        raise


def _goal(goal_id: str) -> dict[str, Any] | None:
    """The goal with this id, or None when there is none."""
    if not goal_id:
        return None
    with db.session(autocommit=True) as conn:
        try:
            return store.get(conn, goal_id)
        except store.NotFound:
            return None


def _whose(goal: dict[str, Any] | None) -> str:
    """The person a goal's milestones are: its owner, or "" for no goal and for a sysadmin goal, Muxxy's own."""
    if goal is None or owners.for_sysadmin(goal):
        return ""
    owner = owners.owner_of(goal)
    return "" if owners.is_system(owner) else owner


def _reach(event: dict[str, Any], events: Any, tasks: Any) -> bool:
    """Adds the notice of the milestone this event reaches, when it is the first of its kind for the goal's person.
    Returns whether it added one."""
    kind = MILESTONES[str(event.get("event_type") or "")]
    payload, tags = event.get("payload") or {}, event.get("tags") or {}
    task = None
    if kind == notices.FIRST_MERGE:
        # The goal sweep names the goal on the merges it records; the run's merge names only its task.
        goal_id = str(tags.get("goal_id") or "")
        if not goal_id:
            task = _task(tasks, event.get("task_id"))
            goal_id = str((task or {}).get("goal_id") or "")
    else:
        goal_id = str(payload.get("goal_id") or tags.get("goal_id") or "")
    goal = _goal(goal_id)
    owner = _whose(goal)
    if goal is None or not owner or notices.has(owner, kind):
        return False
    if kind == notices.FIRST_MERGE:
        task = task or _task(tasks, event.get("task_id"))
        link, label = str(payload.get("pr_url") or ""), str((task or {}).get("title") or "")
    else:
        link, label = f"/goals/{goal['id']}", store.goal_title(goal.get("title"), goal.get("statement") or "")
    return notices.add(events, owner, kind, kind, link, {"label": label}, due_at=_at(event))


def _read_to(conn: Any, position: int) -> None:
    conn.execute("UPDATE planner.milestone_read SET position = %s WHERE position < %s", (position, position))


def turn(events: Any, tasks: Any) -> int:
    """One turn of the pass: reads the merges and the goals met since the last turn, adds each person's first of
    each, and moves where it read to. An event that cannot be read through, such as when the Task API is down,
    ends the turn, and the next turn starts from it. Returns how many notices it added. events: the event client;
    tasks: the Task API client."""
    with db.session(autocommit=True) as conn:
        found = conn.execute("SELECT position FROM planner.milestone_read").fetchone()
    if found is None:
        log.error(
            "the milestones pass has no place in the event log to start from, so Muxxy celebrates no one's "
            "milestones. Run mh migrate, which records that place",
            extra={"problem": "defect"},
        )
        return 0
    read_to = int(found[0])
    added = 0
    start = max(0, read_to - REREAD)
    try:
        while True:
            page = events.read(from_position=start, limit=EVENTS_PER_READ, event_type=",".join(MILESTONES))
            batch = page.get("events") or []
            for event in batch:
                seen = str(event.get("event_id") or event["position"])
                if seen not in _handled:
                    added += _reach(event, events, tasks)
                    _handled[seen] = None
                    while len(_handled) > HANDLED_MOST:
                        _handled.popitem(last=False)
                read_to = max(read_to, int(event["position"]))
            if len(batch) < EVENTS_PER_READ:
                # Every event to the newest was read: the next turn starts from there.
                read_to = max(read_to, int(page.get("latest_position") or 0))
                break
            start = int(batch[-1]["position"])
    finally:
        with db.session(autocommit=True) as conn:
            _read_to(conn, read_to)
    return added
