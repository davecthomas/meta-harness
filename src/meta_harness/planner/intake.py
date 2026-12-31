# Created by the meta-harness in run t-0a58c4559386:run-1 on harness:pi-careful/claude:claude-opus-5-5.

"""A watching goal's intake: its new issues planned while the goal stays active (the design, "The intake").

A watching goal (watch.py) takes in issues while it works. An issue no plan decided on never becomes a task
(store.plan_covers), so each new one needs a plan. An intake is that planning run, and the plan it writes,
for a goal that stays `active` throughout: its queued tasks start, its sweep runs and its budget is checked
as on any other minute. `planner.goal.intake_at` holds when the open intake started, and while it is set
`plan_pass.planning` says the goal has a plan in the making.

- The sweep starts one (`due`, then `start`) when it held an issue no plan decided on, the goal has no open
  intake and no planning task, and it is inside its budget. Every autonomy level does. It also starts again the
  run of an intake a planner that stopped left starting (`stranded`).
- The run plans the goal's open issues no plan decided on that joined before the intake started (`refs`), at
  most the planning configuration's `max_issues`, oldest first, in the repos those issues name. An issue that
  joins while one is open waits for the next.
- Plan again runs the open intake again with the person's note (`again`), and moves no status.
- Approving the plan applies it, ends the intake (`close`) and sweeps the goal.
- A plan with a problem the planner could not fix goes on without the issues it is about, which stay held until
  their text changes or a person presses Plan again (plan_holds.py). With no part sound, the intake ends.
"""

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

import psycopg

from meta_harness import db, errors

# planning.py is imported where it is used: the sweep reads HELD, and planning.py imports the sweep.
from meta_harness.planner import goal_types, person_steps, plan_holds, planning_spend, plans, store

log = logging.getLogger("meta_harness.planner")

# Why an issue waits while its goal's intake plans it, or until the next intake does. Written to the issue's
# tracker too (tracker_replies.py).
HELD = "Muxxy is planning it."

# When this planner process started. An intake opens before its planning task is recorded, so one opened before
# this process with no task and no plan of its own was being started by a planner that stopped. The planner is one
# process, and its sweep lock keeps two starts of one goal apart (service.sweep_one), so no start of this
# process is in flight for it. intake_at comes from the database's clock (db.now), as an issue's first_seen_at
# and a plan's created_at do, so `begin` reads this one from it too as the planner starts. The process's own
# clock stands in until then, and when the database cannot be read.
SINCE = datetime.now(UTC)


def begin() -> None:
    """Reads SINCE from the database as the planner starts (service.create_app), so `stranded` compares intake_at
    with a time from the same clock."""
    global SINCE
    try:
        with db.session(autocommit=True) as conn:
            SINCE = db.now(conn)
    except Exception as err:  # noqa: BLE001 - the process's own start time still finds a stranded intake
        log.error(
            "could not read the database's time as the planner started: %s. The planner uses its own clock for "
            "its start time until it restarts",
            err,
            extra={"problem": "outside"},
        )


def opened_at(goal: dict[str, Any]) -> datetime | None:
    """When the goal's open intake started; None when none is open."""
    at = goal.get("intake_at")
    if not at:
        return None
    found = at if isinstance(at, datetime) else datetime.fromisoformat(str(at).replace("Z", "+00:00"))
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def due(goal: dict[str, Any], latest: dict[str, Any] | None) -> bool:
    """Whether an intake may start for the goal now: its issues come in by a watch (goal_types.takes_in), it is
    active, it has no open intake, or only one left stranded (latest: the goal's newest plan), no planning task, and
    its budget is not spent."""
    return (
        goal_types.takes_in(goal)
        and goal["status"] == "active"
        and (opened_at(goal) is None or stranded(goal, latest))
        and not goal.get("plan_task_id")
        and planning_spend.over_budget(goal) is None
    )


def starting(goal: dict[str, Any], plan: dict[str, Any] | None) -> bool:
    """Whether the goal's open intake has no planning task and no plan of its own yet: its run is starting, and
    `plan`, the goal's newest, is the one approved before it. That plan is no decision of this intake's, so
    nothing offers it for approval: approving it would end the intake, and the run that then starts would leave
    a planning task on an active goal with no intake, which the planner never collects (plan_pass.STARTING)."""
    since = opened_at(goal)
    if since is None or goal.get("plan_task_id") or plan is None:
        return False
    made = _created(plan)
    return made is not None and made < since


def stranded(goal: dict[str, Any], plan: dict[str, Any] | None) -> bool:
    """Whether the goal's open intake was left starting by a planner that stopped (SINCE): it opened before this
    process, and has no planning task and no plan of its own. Nothing else starts its run, and its issues stay
    held for it, so the sweep starts the run again (`start`). plan: the goal's newest."""
    since = opened_at(goal)
    return since is not None and since < SINCE and _has_no_run(goal, plan)


def _has_no_run(goal: dict[str, Any], plan: dict[str, Any] | None) -> bool:
    """Whether the goal's open intake has no planning task and no plan of its own: no run of it is recorded. plan: the
    goal's newest."""
    if opened_at(goal) is None or goal.get("plan_task_id"):
        return False
    return plan is None or starting(goal, plan)


def refs(conn: psycopg.Connection, goal: dict[str, Any], most: int) -> list[str]:
    """The issues the goal's intake plans: its open ones that no plan decided on, have a repo and no task, oldest
    first and at most `most`. While an intake is open, only those that joined before it started: the rest go
    into the next one."""
    since = opened_at(goal)
    found = []
    for link in store.links(conn, goal["id"]):
        if link["state"] != "open" or link["task_id"] or link.get("split_into") is not None or not link["repo"]:
            continue
        # An issue a plan left for a person was decided on: its step stands until a person does it.
        if link.get("held_kind") == person_steps.HOLD:
            continue
        # An issue held for its repo has a stand-in repo on its link, which a run would work in: it is planned once
        # its text names its repo and the hold lifts (store.place_link).
        if link.get("held_kind") == store.NO_REPO:
            continue
        # An issue an earlier intake could not plan waits for its text to change or a person's Plan again.
        if link.get("held_kind") == plan_holds.HOLD:
            continue
        if since is not None and datetime.fromisoformat(link["first_seen_at"]) > since:
            continue
        if store.plan_covers(conn, goal["id"], link["ref"]):
            continue
        found.append(link["ref"])
    return found[:most]


def most() -> int:
    """How many issues one intake plans: as many as a planning run is shown (the planning configuration)."""
    from meta_harness.planner import planning

    return int(planning.settings().get("max_issues", planning.MAX_ISSUES))


def _open(goal_id: str) -> datetime:
    """Opens an intake for the goal now, by the database's time, and returns that time."""
    with db.session(autocommit=True) as conn, conn.transaction():
        at = db.now(conn)
        store.set_intake(conn, goal_id, at)
    return at


def close(goal_id: str) -> None:
    """Ends the goal's open intake, once its plan is approved or its run did not start."""
    with db.session(autocommit=True) as conn:
        store.set_intake(conn, goal_id, None)


def _close_unless_recorded(goal_id: str) -> None:
    """Ends the goal's open intake unless the goal records its planning task. An intake closed on a recorded
    task leaves an active goal with a run nothing collects (plan_pass.planning), and its issues held for good."""
    with db.session(autocommit=True) as conn:
        if not store.get(conn, goal_id).get("plan_task_id"):
            store.set_intake(conn, goal_id, None)


async def start(goal: dict[str, Any], tasks: Any, events: Any, issues_of: Any) -> dict | None:
    """Opens an intake for the goal and starts its planning run, as Muxxy's own. A stranded intake keeps the
    time it opened, so its run plans the issues it was opened for. issues_of(goal): the issues the run plans
    (service.issues_to_plan), read for the goal with its intake open. Returns the planning task, or None when
    no issue is left to plan, and then no intake stays open.

    A start that fails ends the intake only when the goal records no planning task, so the next sweep starts a
    new one. A start the planner's stop cancels (a deploy) keeps the intake open, as a planner that was killed
    leaves it, so the next planner goes on with the work: its plan turn collects a recorded run, and its sweep
    starts an unrecorded one again (stranded).

    Raises:
        PlanError: The run could not start, or no planning run may start for the goal now.
        TrackerError: The goal's tracker could not be read.
    """
    from meta_harness.planner import plan_review, planning

    at = opened_at(goal) or _open(goal["id"])
    opened = {**goal, "intake_at": at.isoformat()}
    try:
        issues = await issues_of(opened)
        if not issues:
            close(goal["id"])
            return None
        return await planning.start(opened, tasks, events, plan_review.PLANNER, issues=issues, unasked=True)
    except asyncio.CancelledError:
        # Only the planner's stop cancels a sweep. Reading the goal here would race the thread that records the
        # run, which a cancel does not stop. Left open, the intake is safe either way: a recorded run is a draft
        # the next planner collects, and an unrecorded one is stranded, so its run starts again and finds the
        # task this start made (one planning task per plan asked for, planning.start).
        raise
    except BaseException:
        await asyncio.shield(asyncio.to_thread(_close_unless_recorded, goal["id"]))
        raise


def again(goal_id: str) -> dict:
    """Plan again on a watching goal: its open intake, or a new one, runs again. No status moves. An intake whose run
    never started opens again now, so the run takes in the issues that joined since. Returns the goal with its intake
    open.

    Raises:
        NotNow: No issue of the goal waits for a plan.
    """
    with db.session(autocommit=True) as conn:
        goal = store.get(conn, goal_id)
        kept = opened_at(goal) is not None and not _has_no_run(goal, plans.latest(conn, goal_id))
        opened = goal if kept else {**goal, "intake_at": db.now(conn).isoformat()}
        if not refs(conn, opened, most()):
            raise errors.NotNow("No new issue waits for a plan, so there is nothing to plan again.")
        if opened is not goal:
            store.set_intake(conn, goal_id, opened_at(opened))
            goal = store.get(conn, goal_id)
    return goal


def back(goal_id: str) -> dict:
    """A Plan again whose run did not start: an intake that has no plan of its own yet ends, so the next sweep
    starts a new one. One whose plan waits stays open with it. Returns the goal."""
    with db.session(autocommit=True) as conn:
        goal = store.get(conn, goal_id)
        since, latest = opened_at(goal), plans.latest(conn, goal_id)
        made = _created(latest or {})
        if since is not None and (made is None or made < since):
            store.set_intake(conn, goal_id, None)
            goal = store.get(conn, goal_id)
    return goal


def _created(plan: dict[str, Any]) -> datetime | None:
    at = plan.get("created_at")
    if not at:
        return None
    found = at if isinstance(at, datetime) else datetime.fromisoformat(str(at).replace("Z", "+00:00"))
    return found if found.tzinfo else found.replace(tzinfo=UTC)
