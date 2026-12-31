"""Planning one issue of a goal again: what Plan again on an issue does, and what Muxxy does itself for a stuck one.

An issue no plan decides on now is kept from its next planning run by what is recorded on its link: a hold, a reason it
was refused for, an earlier plan's decision, or a task that ended. So this frees the issue of them first (`free`, or
plan_holds.lift for a plan's problem, which frees the issues that wait on it too). Then it saves the change the run
reads (goal_changes.add) and starts the run (goal_changes_apply): a goal that takes in its issues opens its intake, and
any other goes back to planning.

A run that did not start, or that was not given the issue (plan_holds.in_run), decides nothing about it. So each thing
the issue was freed of is put back, and its owner keeps the reason and the button.

Who may be planned again: an issue left for a person (person_steps.py), one its plan had a problem with (plan_holds.py)
and one that nothing moves (stuck.py). `takes` leaves out an issue that a run would not plan, or must not.

The route is person_hold_api.py. stuck.py takes the same step itself, once, before it asks a person.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, NamedTuple

import psycopg

from meta_harness import access_levels, db, errors
from meta_harness.planner import (
    goal_changes,
    goal_moves,
    goal_types,
    link_changes,
    person_steps,
    plan_holds,
    plan_pass,
    plans,
    splits,
    store,
)
from meta_harness.supervisor import failures
from meta_harness.tasks import store as task_store

log = logging.getLogger(__name__)

# The holds no planning run settles. One with no repo has a stand-in on its link, which a run would work in. One from
# somebody without write access is read by a person before Muxxy works from its words.
NOT_PLANNED = (store.NO_REPO, "outsider", "reread")


class Freed(NamedTuple):
    """What kept the issue from a plan, as it was, so that `put_back` can write it again whole."""

    task_id: str | None
    planned_at: datetime | None
    refused_reason: str | None
    held_reason: str | None
    held_kind: str | None
    held_system: str | None
    held_fix_at: str | None
    held_repo: str | None


def takes(goal: dict[str, Any], link: dict[str, Any], task: dict[str, Any] | None = None) -> bool:
    """Whether Plan again can plan the issue: the goal may be planned again, no hold keeps the issue from a run
    (NOT_PLANNED), and it has no task, or one that ended with its work not done, which is made over (tasks renew). task:
    the issue's, when it has one. A task that is only stopped has steps of its own."""
    if not (goal_types.takes_in(goal) or plan_pass.planning(goal) or goal_moves.replannable(goal)):
        return False
    if failures.hold_of(link) in NOT_PLANNED or link.get("split_into"):
        return False
    return not link.get("task_id") or bool(task) and (task or {}).get("status") in task_store.RENEWABLE


def free(conn: psycopg.Connection, goal_id: str, ref: str, task_id: str | None = None) -> Freed | None:
    """Clears what keeps the issue from its goal's next plan and returns it as it was. None, changing nothing, unless the
    goal holds the issue open and it waits for a person or nothing moves it (stuck.py), with the task the caller read."""
    with conn.transaction():
        row = conn.execute(
            "SELECT task_id, planned_at, refused_reason, held_reason, held_kind, held_system, held_fix_at, held_repo "
            "FROM planner.issue_link WHERE ref = %s AND goal_id = %s AND state = 'open' AND NOT dropped "
            "AND split_into IS NULL AND task_id IS NOT DISTINCT FROM %s "
            "AND (still_since IS NOT NULL OR held_kind = %s) FOR UPDATE",
            (ref, goal_id, task_id, person_steps.HOLD),
        ).fetchone()
        if row is None:
            return None
        conn.execute(
            "UPDATE planner.issue_link SET task_id = NULL, planned_at = NULL, refused_reason = NULL, "
            "held_reason = NULL, held_kind = NULL, held_system = NULL, held_fix_at = NULL, held_repo = NULL "
            "WHERE ref = %s",
            (ref,),
        )
        return Freed(*row)


def put_back(
    conn: psycopg.Connection,
    goal_id: str,
    ref: str,
    was: Freed,
    changed: list[link_changes.Change] | None = None,
) -> bool:
    """Writes back what the issue was freed of (`free`), when no planning run was given it. Leaves an issue that got a
    task, left the goal, was split or took another hold meanwhile. Returns whether it is back. changed: as
    `store.add_refs` takes it."""
    with conn.transaction(), link_changes.noting(conn, ref, changed):
        done = conn.execute(
            "UPDATE planner.issue_link SET task_id = %s, planned_at = %s, refused_reason = %s, held_reason = %s, "
            "held_kind = %s, held_system = %s, held_fix_at = %s, held_repo = %s "
            "WHERE ref = %s AND goal_id = %s AND state = 'open' AND NOT dropped AND task_id IS NULL "
            "AND split_into IS NULL AND (held_kind IS NULL OR held_kind = %s)",
            (*was, ref, goal_id, plan_holds.UNPLANNED),
        )
        return done.rowcount > 0


def note(ref: str, held_kind: str | None) -> str:
    """The change the planning run is asked to take in: the issue, free to plan again."""
    if held_kind == plan_holds.HOLD:
        return plan_holds.note(ref)
    why = "waited for a person" if held_kind == person_steps.HOLD else "nothing moved"
    return f"Plan again {plans.listed([splits.short(ref)])}, which {why}."


def kept(ref: str, held: bool) -> str:
    """What Plan again says when no planning run was given the issue, so it stays as it was."""
    if held:
        return plan_holds.kept(ref)
    return f"{splits.short(ref)} still waits. Press Plan again once a planning run can start."


def _refused(ref: str) -> errors.NotNow:
    return errors.NotNow(
        f"{ref} is not waiting to be planned again in this goal. Reload the page to see where it stands"
    )


def planner(
    load: store.Load, tasks: Any, events: Any, apply_change: Callable[..., Awaitable[list[str]]]
) -> Callable[[str, str, str], Awaitable[dict[str, Any]]]:
    """Returns plan(goal_id, ref, who). apply_change(goal_id, who, text, one_issue=True) starts the planning run the
    saved change asks for and returns why none started (goal_changes_apply.applier)."""

    def waiting(goal: dict[str, Any], ref: str) -> dict[str, Any]:
        """The issue's link when it waits for Plan again. Raises NotNow for any other."""
        with db.session(autocommit=True) as conn:
            link = store.link(conn, ref)
        if not link or link["goal_id"] != goal["id"] or link["state"] != "open" or link.get("dropped"):
            raise _refused(ref)
        if not (link.get("still_since") or link.get("held_kind") in (person_steps.HOLD, plan_holds.HOLD)):
            raise _refused(ref)
        task = tasks.get(link["task_id"]) if link.get("task_id") else None
        if not takes(goal, link, task):
            if failures.hold_of(link) == store.NO_REPO:
                raise errors.NotNow(
                    f"Muxxy does not know which repo {splits.short(ref)}'s work is in, so it cannot plan it. Name the "
                    "repo in the issue"
                )
            raise _refused(ref)
        return link

    def lift(goal_id: str, link: dict[str, Any]) -> tuple[list[plan_holds.Lifted], Freed | None]:
        """Frees the issue. The holds of its plan's problem, with those that waited on it, or what else it was kept by."""
        with db.session(autocommit=True) as conn:
            if link.get("held_kind") == plan_holds.HOLD:
                return plan_holds.lift(conn, goal_id, link["ref"]), None
            return [], free(conn, goal_id, link["ref"], link.get("task_id"))

    def settle(
        goal_id: str, ref: str, lifted: list[plan_holds.Lifted], freed: Freed | None, who: str, failed: bool
    ) -> bool:
        """Puts back what the issue was freed of, unless the planning run now under way was given it. A hold whose own
        issue that run was given stays lifted. Then says which stayed lifted and which are back, one event for each.
        Returns whether the issue is as it was."""
        changed: list[link_changes.Change] = []
        with db.session(autocommit=True) as conn:
            given = not failed and plan_holds.in_run(conn, goal_id, ref)
            if freed is not None:
                back = [ref] if not given and put_back(conn, goal_id, ref, freed, changed) else []
            elif failed:
                back = plan_holds.restore(conn, goal_id, lifted, changed)
            elif given:
                back = []
            else:
                left = [hold for hold in lifted if not plan_holds.in_run(conn, goal_id, hold.ref)]
                back = plan_holds.restore(conn, goal_id, left, changed)
        if freed is not None and freed.held_reason:
            lifted = [plan_holds.Lifted(ref, freed.held_reason, None, False)]
        plan_holds.record(events, goal_id, [hold for hold in lifted if hold.ref not in back], who)
        link_changes.record(events, changed, who)
        return ref in back

    async def plan(goal_id: str, ref: str, who: str) -> dict[str, Any]:
        """Frees the issue and starts the planning run that decides on it. Answers the ref, whether it stayed free
        (`lifted`), and why no run started when none did (`said`).

        Raises:
            NotNow: The goal has ended or cannot be planned now, or the issue does not wait to be planned again.
        """
        goal = await asyncio.to_thread(load, goal_id, access_levels.CHANGE)
        if goal["status"] in goal_changes.CLOSED:
            raise errors.NotNow(
                f"this goal is {goal['status']}, so nothing in it can be planned again. Reopen it first"
            )
        if not (goal_types.takes_in(goal) or plan_pass.planning(goal) or goal_moves.replannable(goal)):
            raise errors.NotNow(
                f"this goal is {goal['status']}, so it cannot be planned again now. Reload the page to see what it can do"
            )
        link = await asyncio.to_thread(waiting, goal, ref)
        lifted, freed = await asyncio.to_thread(lift, goal_id, link)
        if not lifted and freed is None:
            raise _refused(ref)
        try:
            asked = await asyncio.to_thread(goal_changes.add, goal_id, note(ref, link.get("held_kind")), who, events)
            said = await apply_change(goal_id, who, asked["text"], one_issue=True)
        except Exception:
            await asyncio.to_thread(settle, goal_id, ref, lifted, freed, who, True)
            raise
        restored = await asyncio.to_thread(settle, goal_id, ref, lifted, freed, who, bool(said))
        if restored:
            said = [*said, kept(ref, bool(link.get("held_reason")))]
        if said:
            log.warning(
                "goal %s: %s was freed to plan again, but no planning run started: %s",
                goal_id,
                ref,
                " ".join(said),
                extra={"problem": "work"},
            )
        return {"ref": ref, "lifted": not restored, **({"said": said} if said else {})}

    return plan
