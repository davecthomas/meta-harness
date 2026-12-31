"""The stored fields other parts of Muxxy act on, the event that announces a change to each, and the watch that finds
a change none announced.

Pages and background passes do not read these fields on a pace of their own: an event tells them to look again. So a
write that changes one and records no event leaves a page showing what is no longer true, and a goal or a task
waiting for work that nothing starts. `FIELDS` says, for each field, which events announce it and which functions
may write it; `tests/events/test_announced.py` fails any other function that writes one.

A writer can still forget its event, and a process that dies loses the ones it held. So the planner compares two
readings of these fields each minute (`watch`). A change that no event announced is logged as a defect of Muxxy's,
and a `change_found` event names the row, so the pages and passes hear of it after all. The watch never records the
missing event itself: a late one would count twice in a reader that keeps a record of each.
"""

import asyncio
import logging
import threading
from collections.abc import Iterable
from typing import Any, NamedTuple

from meta_harness import db, shown
from meta_harness.events.client import Events
from meta_harness.health import scheduled
from meta_harness.work import Work

# The planner's logger, since the watch is its pass: what this package logs is left out of System health
# (problems.SKIPPED).
log = logging.getLogger("meta_harness.planner")

LINK, GOAL, TASK = "planner.issue_link", "planner.goal", "tasks.task"
STOP = "tasks.stop"


class Field(NamedTuple):
    """One announced field. events: the types that announce a change to it. writers: each function that may write it,
    as file:function under src/meta_harness. A function that makes the row is one too: the row's own event says it.
    what: what such an event says of this field, when one type announces several. An event of the same row that says
    something else announces nothing of it."""

    table: str
    column: str
    events: tuple[str, ...]
    writers: tuple[str, ...]
    what: tuple[str, ...] = ()


# Which goal has an issue, whether it is still in that goal, and whether it is open.
_PLACE = ("issue_closed", "issue_dropped", "issue_added", "issue_joined", "issue_reopened")
_HOLD = ("issue_released", "issue_held")
# What is noted on a stop after it was written. The stop itself, and what answers it, are written with the task's
# status, which task_status_changed tells.
NOTED = ("task_stop_changed",)

FIELDS = (
    Field(
        LINK,
        "state",
        _PLACE,
        (
            "planner/store.py:_add_ref",
            "planner/store.py:_plan_row",
            "planner/store.py:bind_task",
            "planner/store.py:close_link",
            "planner/store.py:reopen_link",
            "planner/store.py:save_link",
            "planner/store.py:save_sizing",
            "planner/store.py:set_link_state",
        ),
    ),
    Field(
        LINK,
        "dropped",
        _PLACE,
        (
            "planner/store.py:_add_ref",
            "planner/store.py:hold_for_repo",
            "planner/store.py:mark_removed",
            "planner/store.py:move_link",
            "planner/store.py:plan_for_person",
            "planner/store.py:plan_keep",
            "planner/store.py:plan_leave_out",
            "planner/store.py:plan_split",
            "planner/store.py:update",
        ),
    ),
    Field(
        LINK,
        "goal_id",
        _PLACE,
        (
            "planner/store.py:_add_ref",
            "planner/store.py:_plan_row",
            "planner/store.py:bind_task",
            "planner/store.py:save_link",
            "planner/store.py:save_sizing",
        ),
    ),
    Field(
        LINK,
        "held_kind",
        _HOLD,
        (
            "planner/issue_repo.py:lift_person_hold",
            "planner/plan_holds.py:_lift",
            "planner/plan_holds.py:hold",
            "planner/plan_holds.py:restore",
            "planner/plan_issue_again.py:free",
            "planner/plan_issue_again.py:put_back",
            "planner/store.py:_add_ref",
            "planner/store.py:claim_rest",
            "planner/store.py:hold_for_repo",
            "planner/store.py:place_link",
            "planner/store.py:plan_for_person",
            "planner/store.py:plan_keep",
            "planner/store.py:plan_split",
            "planner/store.py:ran_for_person",
            "planner/store.py:record_split",
            "planner/store.py:release_for_task",
            "planner/store.py:reopen_link",
            "planner/store.py:run_anyway",
            "planner/store.py:set_link_held",
            "planner/undo_split.py:_record",
        ),
    ),
    Field(
        LINK,
        "held_cause",
        _HOLD,
        ("planner/plan_holds.py:_lift", "planner/plan_holds.py:hold", "planner/plan_holds.py:restore"),
    ),
    Field(GOAL, "status", ("goal_changed", "goal_met"), ("planner/store.py:create", "planner/store.py:update")),
    Field(
        TASK,
        "status",
        ("task_status_changed",),
        (
            "tasks/store.py:_remake",
            "tasks/store.py:create",
            "tasks/store.py:drive",
            "tasks/store.py:recover",
            "tasks/store.py:requeue",
            "tasks/store.py:set_status",
        ),
    ),
    Field(STOP, "pressed_step", NOTED, ("stop_steps/stops.py:press",), ("pressed",)),
    Field(
        STOP,
        "splitting_at",
        NOTED,
        ("stop_steps/stops.py:end_split", "stop_steps/stops.py:start_split"),
        ("splitting", "split_ended"),
    ),
    Field(STOP, "fixed_at", NOTED, ("stop_steps/stops.py:fix",), ("fixed",)),
)

# How often the planner compares two readings.
EVERY_SECONDS = 60.0
CHECK = scheduled.Check("planner", "announced changes", EVERY_SECONDS, 120.0)
# The event that tells every page and pass of a change that no event announced.
FOUND = "change_found"
READS = Work.for_deployment("the watch for changes no event announced")
# A position past every event, and the most events one read of the log answers.
_LAST_POSITION = 2**62
_PAGE = 5000


class Row(NamedTuple):
    """One row's announced fields at a reading. ended: no reading after this one looks at the row again. An issue
    ends with its goal, and a stop once its task starts again or stops anew. task_id: the task a stop is of."""

    fields: dict[str, Any]
    ended: bool
    goal_id: str | None
    task_id: str | None = None


class Reading(NamedTuple):
    """position: the newest event before the rows were read, so the event of any later change comes after it."""

    position: int
    rows: dict[tuple[str, str], Row]


class Change(NamedTuple):
    """A field that differs between two readings, and where in the log its event would come after. task_id: the task
    the row is, or is a stop of."""

    field: Field
    row: str
    goal_id: str | None
    after: int
    task_id: str | None = None


# The last reading, None before the first, and the changes that had no event at the last turn.
_last: Reading | None = None
_waiting: list[Change] = []
_lock = threading.Lock()


async def check(events: Events) -> None:
    """Measure the comparison. The first reading alone cannot confirm delivery."""
    async with CHECK.observe() as result:
        missing = await asyncio.to_thread(watch, events, result)
        if missing:
            result.passed = False


def watch(events: Events, result: scheduled.Result | None = None) -> list[Change]:
    """One turn of the planner's watch (`passes.every`): compares the announced fields with the reading before, and
    returns the changes that no event announced, each logged and recorded as `change_found`.

    An event is sent once its write is saved, and may arrive after this turn read the write. So a change with no
    event waits one turn, and is reported only if it still has none. The first turn after a start only takes a
    reading. A turn that cannot read the rows or the log raises and changes nothing, so the next turn compares with
    the same reading."""
    global _last, _waiting
    with _lock:
        now = _read(events, _last)
        if _last is None:
            _last = now
            if result is not None:
                result.passed = None
            return []
        found = _changes(_last, now)
        said = _said(events, [*_waiting, *found])
        missing = [change for change in _waiting if not _announced(change, said)]
        _last, _waiting = now, [change for change in found if not _announced(change, said)]
    for change in missing:
        _report(events, change)
    return missing


def forget() -> None:
    """Forgets the last reading: a test starts from none."""
    global _last, _waiting
    with _lock:
        _last, _waiting = None, []


def _read(events: Events, before: Reading | None) -> Reading:
    """The announced fields of every goal, of each issue of an open goal, of each task that is not over, and of the
    stops of each stopped task of an open goal: a fix is marked on the one that stands, which may be older than its
    cancel. A row the reading before held as open is read whatever became of it, so the change that ended it is seen. A
    stop goes by its own id: by its task's, a new stop would look like the one before it with its press taken back."""
    # Each imports this package.
    from meta_harness.planner import store
    from meta_harness.stop_steps import stops
    from meta_harness.tasks import rows as task_rows
    from meta_harness.tasks import store as task_store

    newest = int(events.read(limit=1, before_position=_LAST_POSITION).get("latest_position") or 0)
    held: dict[str, list[str]] = {LINK: [], TASK: [], STOP: []}
    for (table, name), row in (before.rows if before else {}).items():
        if table in held and not row.ended:
            held[table].append(name)
    rows: dict[tuple[str, str], Row] = {}
    with READS.run(), db.session(READS, autocommit=True) as conn:
        for goal_id, status in store.every_goal_status(conn):
            rows[GOAL, goal_id] = Row({"status": status}, False, goal_id)
        links = store.announced_links(conn, list(store.OPEN_GOAL_STATUSES), held[LINK])
        for ref, goal_id, status, state, dropped, held_kind, held_cause in links:
            fields = {
                "goal_id": goal_id,
                "state": state,
                "dropped": dropped,
                "held_kind": held_kind,
                "held_cause": held_cause,
            }
            rows[LINK, ref] = Row(fields, status not in store.OPEN_GOAL_STATUSES, goal_id)
        tasks = task_store.announced_tasks(conn, list(shown.OVER), held[TASK])
        for task_id, status, goal_id in tasks:
            rows[TASK, task_id] = Row({"status": status}, status in shown.OVER, goal_id, task_id)
        noted = conn.execute(
            f"WITH stopped AS (SELECT t.id FROM ({task_rows.TASKS_TO_JOIN}) t "
            f"JOIN ({store.GOALS_TO_JOIN}) g ON g.id = t.goal_id "
            "WHERE t.status = ANY(%s) AND g.status = ANY(%s)) "
            "SELECT s.id::text, s.task_id, t.goal_id, s.task_id IN (SELECT id FROM stopped), s.pressed_step, "
            f"s.splitting_at, s.fixed_at FROM ({stops.STOPS_TO_JOIN}) s "
            f"JOIN ({task_rows.TASKS_TO_JOIN}) t ON t.id = s.task_id "
            "WHERE s.task_id IN (SELECT id FROM stopped) OR s.id = ANY(%s)",
            (list(stops.STOPPED), list(store.OPEN_GOAL_STATUSES), [int(stop) for stop in held[STOP]]),
        )
        for stop, task_id, goal_id, stopped, pressed, splitting, fixed in noted:
            fields = {"pressed_step": pressed, "splitting_at": splitting, "fixed_at": fixed}
            rows[STOP, stop] = Row(fields, not stopped, goal_id, task_id)
    return Reading(newest, rows)


def _changes(before: Reading, now: Reading) -> list[Change]:
    """Each announced field that differs in a row both readings hold."""
    found = []
    for (table, name), row in now.rows.items():
        was = before.rows.get((table, name))
        if was is None or was.fields == row.fields:
            continue
        # An issue another goal has now is new to that goal: its old goal's hold ended with the move.
        moved = table == LINK and was.goal_id != row.goal_id
        for field in FIELDS:
            if field.table != table or was.fields[field.column] == row.fields[field.column]:
                continue
            if moved and field.events == _HOLD and row.fields["held_kind"] is None:
                continue
            found.append(Change(field, name, row.goal_id, before.position, row.task_id))
    return found


def _said(events: Events, changes: Iterable[Change]) -> dict[tuple[str, str, str], int]:
    """The newest position of each event that may announce one of the changes, by its type, the row it names and what
    it says of it: one entry for whatever it says (""), and one for the `what` it gives. Reads the log only when
    something changed."""
    changes = list(changes)
    if not changes:
        return {}
    position = min(change.after for change in changes)
    types = ",".join(sorted({event for change in changes for event in change.field.events}))
    said: dict[tuple[str, str, str], int] = {}
    while True:
        page = events.read(position, _PAGE, event_type=types)["events"]
        for event in page:
            payload = event.get("payload") or {}
            for name in (event.get("task_id"), payload.get("goal_id"), payload.get("ref"), payload.get("stop")):
                if name:
                    for what in {"", str(payload.get("what") or "")}:
                        said[event["event_type"], name, what] = event["position"]
        if len(page) < _PAGE:
            return said
        position = page[-1]["position"]


def _announced(change: Change, said: dict[tuple[str, str, str], int]) -> bool:
    field = change.field
    return any(
        said.get((event, change.row, what), 0) > change.after for event in field.events for what in field.what or ("",)
    )


def _report(events: Events, change: Change) -> None:
    """Logs a change that no event announced, for whoever repairs the code, and tells the pages and passes of it."""
    field = change.field
    log.warning(
        "%s.%s of %s changed and none of its events came: %s. Muxxy told the pages and passes that use it. Find the "
        "function that wrote it, listed in events/announced.py, and make it send its event. A service that stops "
        "right after a write also loses its event, and that needs no fix",
        field.table,
        field.column,
        change.row,
        ", ".join(field.events),
        extra={"problem": "defect"},
    )
    task = change.task_id
    payload = {"table": field.table, "field": field.column, "row": change.row, "missing": list(field.events)}
    if change.goal_id:
        payload["goal_id"] = change.goal_id
    if field.table == LINK:
        # As each issue event names it, so a pass woken by this one looks at the issue and at what waits on it.
        payload["ref"] = change.row
    events.emit(
        FOUND,
        {**payload, "task_id": task} if task else payload,
        task_id=task,
        actor="planner",
        tags={"goal_id": change.goal_id} if change.goal_id else {},
    )
