"""The open issues of a goal that nothing moves, found one by one from the records.

An issue is stuck when nothing in the records moves it and no need asks a person about it, for AFTER, whatever the rest
of its goal does. For an issue with no task its standing says what moves it (issue_standing.of). For one with a task
the task does (actions.moving). Muxxy has no next step for such an issue, which is its own fault: each is logged as a
defect, once, so System health lists it.

The time is a record. At the end of each sweep of a goal, which has just had its chance to move each issue, `look`
notes on the issue's link when it was first found still (`still_since`), and clears the note once something moves the
issue. So a restart of the planner loses no wait and two planners agree. The first sight counts as a change: a hold
lifted with no time recorded is never called stuck before the next sweep had its chance. A read (`needs`) only
compares that time with now, and writes nothing.

Muxxy takes the first step itself, once, before it asks (`steps_itself`): in a goal it plans without asking, it plans
the issue again, as the need's first button does (plan_issue_again.py). The need asks once that did not move the issue.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import psycopg

from meta_harness import db, errors
from meta_harness import said as plain_words
from meta_harness.planner import (
    aside,
    goal_types,
    issue_standing,
    plan_issue_again,
    plan_pass,
    plan_review,
    plans,
    store,
)
from meta_harness.tasks.client import TaskApiError
from meta_harness.trackers.base import TrackerError

# actions.py, needs.py, board.py and planning.py are imported where they are used: they read this module.

# How long nothing moves an issue before it is stuck: longer than a sweep (sweep.py) or a Task Manager pass takes to
# give it its next step, so an issue between two steps is never called stuck.
AFTER = timedelta(minutes=15)
# The columns of a link that hold what `look` found.
MARKS = ("still_since", "stuck_at", "stuck_step_at")


@dataclass(frozen=True)
class Still:
    """One open issue that nothing moves now. standing: what its records say moves it next, None for one with a task.
    task: the one it has."""

    link: dict[str, Any]
    standing: issue_standing.Standing | None
    task: dict[str, Any] | None


def _passed(value: str | None, now: datetime) -> bool:
    """Whether AFTER has passed since a time recorded on a link."""
    return bool(value) and now - datetime.fromisoformat(str(value)) >= AFTER


def still(
    goal: dict[str, Any],
    links: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    found: list[dict[str, Any]],
    records: issue_standing.Records,
    runs: Collection[plans.Run] = (),
) -> list[Still]:
    """The goal's open issues that nothing moves now, each from its own records. found: the goal's needs, any of which
    may ask about an issue already. runs: the goal's planning runs, which a need may ask about.

    Only an active goal gives its issues a next step, so only its issues can wait for one. A goal in planning, paused,
    out of budget or ended has a step of its own, which its page names. No other state of the goal is asked about here:
    a task that runs, a plan being written and an issue that moves each say nothing of the issue beside them."""
    from meta_harness.planner import actions

    if not goal.get("id") or goal.get("status") != "active":
        return []
    by_id = {task["id"]: task for task in tasks}
    each = []
    for link in links:
        if not issue_standing.open_work(goal, link):
            continue
        standing = issue_standing.of(goal, link, records)
        task = by_id.get(link.get("task_id") or "")
        waits = standing.still if standing is not None else task is None or not actions.moving(task)
        if waits and not _asked(link, standing, found, runs):
            each.append(Still(link, standing, task))
    return each


def _asked(
    link: dict[str, Any],
    standing: issue_standing.Standing | None,
    found: list[dict[str, Any]],
    runs: Collection[plans.Run],
) -> bool:
    """Whether a need other than this module's own asks a person about the issue: one that names it, its task or a
    planning run it was given to, or the one its standing waits on for all the goal's issues, such as the decision on
    its plan."""
    from meta_harness.planner import actions
    from meta_harness.planner import needs as all_needs

    others = [need for need in found if need["action"] != actions.STUCK_ISSUE]
    given_to = plans.given_to(runs, link["ref"])
    if any(actions.asks_about(need, link["ref"], link.get("task_id"), given_to) for need in others):
        return True
    return standing is not None and all_needs.for_all(standing.action, others) is not None


def records_of(goal: dict[str, Any], links: list[dict[str, Any]]) -> issue_standing.Records | None:
    """The records a read needs to say which of the goal's issues are stuck. None when none of them has waited, which
    is nearly always, and then nothing more is read."""
    return issue_standing.read(goal, links) if _any_waited(links) else None


def runs_of(goal: dict[str, Any], links: list[dict[str, Any]]) -> list[plans.Run]:
    """The goal's planning runs, which the same read needs (records_of): a need about one asks about the issues it was
    given. None are read when none of the goal's issues has waited."""
    if not _any_waited(links):
        return []
    with db.session(autocommit=True) as conn:
        return plans.runs(conn, goal["id"])


def _any_waited(links: list[dict[str, Any]]) -> bool:
    """Whether a sweep found any of the issues still."""
    return any(link.get("still_since") for link in links)


def needs(
    goal: dict[str, Any],
    links: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    found: list[dict[str, Any]],
    records: issue_standing.Records | None,
    now: datetime,
    runs: Collection[plans.Run] = (),
) -> list[dict[str, Any]]:
    """A need for each stuck issue of the goal that a person is asked about now, with the issue's ref. found: the goal's
    other needs. runs: its planning runs (runs_of)."""
    waited = [link for link in links if _asks(goal, link, now)]
    if not waited:
        return []
    records = records or issue_standing.Records({link["ref"]: link for link in links})
    return [_need(goal, each) for each in still(goal, waited, tasks, found, records, runs)]


def _asks(goal: dict[str, Any], link: dict[str, Any], now: datetime) -> bool:
    """Whether a person is asked about the issue now, once nothing moves it: it has waited AFTER, and Muxxy's own step
    was taken since or is not one it takes. A step that another plan of the goal keeps from starting is waited for as
    long again."""
    if not _passed(link.get("still_since"), now):
        return False
    return bool(link.get("stuck_step_at")) or not steps_itself(goal, link) or _passed(link.get("stuck_at"), now)


def steps_itself(goal: dict[str, Any], link: dict[str, Any]) -> bool:
    """Whether Muxxy plans a stuck issue again itself before it asks: in a goal whose issues it plans without asking,
    the rule issue_standing.lifter has for an issue that waits for a plan. Not for one with a task, whose own steps are
    the Task Manager's, with its limits."""
    if link.get("task_id") or not (goal_types.takes_in(goal) or aside.asks_nobody(goal)):
        return False
    return plan_issue_again.takes(goal, link)


def cause(each: Still) -> tuple[str, bool]:
    """Why nothing moves the issue, in one sentence, and whether that is Muxxy's own error: the step that never came,
    else the sentence of what holds the issue or stopped its task. An outside system that does not answer, a person's
    step and an issue left open after its work are not Muxxy's error."""
    from meta_harness.planner import board

    steps, standing, task = plain_words.STUCK_STEPS, each.standing, each.task
    if standing is not None:
        ours = standing.mover not in (issue_standing.OUTSIDE, issue_standing.PERSON)
        return steps.get(standing.mover) or issue_standing.why_held(each.link, standing) or steps[""], ours
    if task is None:
        return steps[""], True
    if task.get("status") == "closed":
        return steps["done"], False
    return plain_words.first(board.waits_said(task)) or steps[""], True


def _need(goal: dict[str, Any], each: Still) -> dict[str, Any]:
    """The need that asks a person about the stuck issue: its sentence names the issue, the cause and what Muxxy
    tried. held_buttons: what it offers, which the Board puts on the issue's row in place of its hold's own."""
    from meta_harness.planner import actions

    link, task = each.link, each.task or {}
    why, ours = cause(each)
    name = str(task.get("name") or task.get("title") or link.get("title") or link["ref"])
    return {
        "what": plain_words.stuck(name, why, tried=bool(link.get("stuck_step_at")), ours=ours),
        "ref": link["ref"],
        "action": actions.STUCK_ISSUE,
        "task_id": link.get("task_id") or "",
        "pr_url": task.get("pr_url") or "",
        "since": link["still_since"],
        "held_buttons": actions.stuck_buttons(goal, link, each.task),
    }


# What `look` writes. Each names the goal too, so it never reaches an issue that another goal took meanwhile.


def _found_still(conn: psycopg.Connection, goal_id: str, ref: str, now: datetime) -> None:
    """Notes that the issue was found still, unless that is noted already."""
    conn.execute(
        "UPDATE planner.issue_link SET still_since = %s WHERE ref = %s AND goal_id = %s AND still_since IS NULL",
        (now, ref, goal_id),
    )


def _found_stuck(conn: psycopg.Connection, goal_id: str, ref: str, now: datetime) -> bool:
    """Notes that the issue is stuck. Whether this is the first time since something last moved it."""
    done = conn.execute(
        "UPDATE planner.issue_link SET stuck_at = %s WHERE ref = %s AND goal_id = %s AND stuck_at IS NULL",
        (now, ref, goal_id),
    )
    return done.rowcount > 0


def _claim_step(conn: psycopg.Connection, goal_id: str, ref: str, now: datetime) -> bool:
    """Notes that Muxxy takes its own step on the stuck issue, before it takes it: so a planner that stops halfway, and
    a second one, never pay for it twice. Whether the step is this caller's to take."""
    done = conn.execute(
        "UPDATE planner.issue_link SET stuck_step_at = %s WHERE ref = %s AND goal_id = %s "
        "AND stuck_at IS NOT NULL AND stuck_step_at IS NULL",
        (now, ref, goal_id),
    )
    return done.rowcount > 0


def _found_moving(conn: psycopg.Connection, goal_id: str, ref: str) -> None:
    """Notes that the issue is not still now. If it was stuck, that is not over yet."""
    conn.execute("UPDATE planner.issue_link SET still_since = NULL WHERE ref = %s AND goal_id = %s", (ref, goal_id))


def _over(conn: psycopg.Connection, goal_id: str, ref: str) -> None:
    """Clears all that was noted, so a later wait of the issue is a new one."""
    conn.execute(
        "UPDATE planner.issue_link SET still_since = NULL, stuck_at = NULL, stuck_step_at = NULL "
        "WHERE ref = %s AND goal_id = %s",
        (ref, goal_id),
    )


def _mark(goal_id: str, tasks: Any, events: Any, at: datetime | None) -> str | None:
    """Notes what the goal's records say of each of its issues now, and says each change. Returns the issue Muxxy takes
    its own step on next, with that step claimed, or None."""
    from meta_harness.planner import actions, membership
    from meta_harness.planner import needs as all_needs

    with db.session(autocommit=True) as conn:
        goal = store.get(conn, goal_id)
        if goal["status"] != "active":
            return None
        runs = plans.runs(conn, goal_id)
    mine = membership.current(tasks.list(None, goal_id, None))
    rows = all_needs.goal_rows(goal)
    goal, found = all_needs.recorded(goal, mine, rows, len(rows.links) + len(mine) + all_needs.ALL)
    records = issue_standing.read(goal, rows.links)
    now_still = {each.link["ref"]: each for each in still(goal, rows.links, mine, found, records, runs)}
    stuck = []
    with db.session(autocommit=True) as conn:
        now = at or db.now(conn)
        for link in rows.links:
            ref = link["ref"]
            if ref not in now_still:
                if any(link.get(mark) for mark in MARKS):
                    _moved(conn, goal, link, records, events)
            elif not link["still_since"]:
                _found_still(conn, goal_id, ref, now)
            elif _passed(link["still_since"], now):
                if _found_stuck(conn, goal_id, ref, now):
                    link = {**link, "stuck_at": now.isoformat()}
                    actions.log_stuck(ref, goal_id)
                    _say(events, "issue_stuck", goal_id, ref, cause=cause(now_still[ref])[0])
                stuck.append(link)
        # A plan of the goal that is being written, or that waits for its decision, is not started over for one issue.
        if goal.get("plan_task_id") or (plan_pass.planning(goal) and records.step not in plan_pass.NO_RUN):
            return None
        due = (link["ref"] for link in stuck if not _asks(goal, link, now))
        return next((ref for ref in due if _claim_step(conn, goal_id, ref, now)), None)


def _moved(
    conn: psycopg.Connection,
    goal: dict[str, Any],
    link: dict[str, Any],
    records: issue_standing.Records,
    events: Any,
) -> None:
    """Clears what was noted on an issue that is still no longer, and says so of a stuck one that is still open work.
    While the planning run that Muxxy's own step started decides on the issue, it is not over: a run that leaves the
    issue as it was is asked about, and no second step is taken."""
    standing = issue_standing.of(goal, link, records)
    if link["stuck_step_at"] and standing is not None and standing.mover == issue_standing.PLANNING:
        _found_moving(conn, goal["id"], link["ref"])
        return
    _over(conn, goal["id"], link["ref"])
    if link["stuck_at"] and issue_standing.open_work(goal, link):
        _say(events, "issue_unstuck", goal["id"], link["ref"])


def _say(events: Any, event_type: str, goal_id: str, ref: str, **more: Any) -> None:
    events.emit(event_type, {"ref": ref, "goal_id": goal_id, **more}, actor="planner", tags={"goal_id": goal_id})


async def look(
    goal_id: str,
    tasks: Any,
    events: Any,
    plan: Callable[[str, str, str], Awaitable[dict[str, Any]]],
    now: datetime | None = None,
) -> str | None:
    """The planner's look at a goal it just swept: notes which issues nothing moves, logs each one that became stuck, and
    takes Muxxy's own step on the first that is due one. plan(goal_id, ref, who) plans one issue again
    (plan_issue_again.planner). now: the time, the database's when None. Returns what
    failed, if anything did: that step, or the read of the goal's tasks."""
    from meta_harness.planner import planning

    try:
        ref = await asyncio.to_thread(_mark, goal_id, tasks, events, now)
    except TaskApiError as err:
        return f"its stuck issues could not be looked for: {err}"
    if ref is None:
        return None
    try:
        done = await plan(goal_id, ref, plan_review.PLANNER)
        why = "" if done["lifted"] else " ".join(done.get("said") or [])
    except (errors.NotNow, planning.PlanError, TrackerError, TaskApiError) as err:
        done, why = {"lifted": False}, str(err)
    _say(events, "issue_planned_again", goal_id, ref, started=done["lifted"])
    return f"{ref} is stuck, and could not be planned again: {why}" if why else None
