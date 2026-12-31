"""What a goal that asks nobody goes on without.

At Assertive and YOLO the goal's owner asked not to be asked. So what would wait for them is set aside: a task
the Task Manager has tried every step on (supervisor/rules.py, SET_ASIDE), and an issue held for a person to
decide about, such as a copy or an outsider's. The goal finishes the rest, and lists what it set aside, each
with why. Nothing is lost: the issue stays open, and a person can act on it at any time, which takes it back.

Access only a person can give is never set aside. They are told at once.

At every level, a goal goes on without an issue whose task was canceled (`canceled`). Whoever canceled the task, or
closed its pull request without merging it, answered for that issue, so nothing more is asked about it.

A goal that got nothing done is not met, whatever it set aside: it stays open, and its owner is asked about what
Muxxy set aside. When every task of it was canceled, that is one question about the goal, and none for a goal that
still watches its label (actions.canceled_need).
"""

from typing import Any

from meta_harness import db, said
from meta_harness.planner import splits
from meta_harness.planner.store import MERGES_ITSELF, autonomy_of
from meta_harness.supervisor import failures, moves
from meta_harness.supervisor.rules import SET_ASIDE, over

# Part of the reason of each hold that only access lifts (sweep.py). It is asked for at once, at every level.
ACCESS = "Muxxy may not change a workflow file"
EVENT = "issue_set_aside"
# A task in one of these has stopped. In any other it is at work, whatever the Task Manager last said of it: a
# retry queues it before the next pass looks.
STOPPED = ("failed", "review_unresolved", "ready", "blocked")


def asks_nobody(goal: dict[str, Any]) -> bool:
    """Whether the goal's level leaves a person's decisions to the end of the goal."""
    return autonomy_of(goal) in MERGES_ITSELF


def canceled(task: dict[str, Any] | None) -> bool:
    """Whether the task was canceled and nothing is left to do for it, as the Task Manager found (rules.over) and the
    task's page says. Not one the kill switch stopped, or one whose pull request is still open or could not be read: a
    person is asked about those. Nor one its goal's end took along (`goal_ended`): a goal that is active again was
    reopened or resumed, and nobody answered for that issue. A task that does not say, from a task service of before
    that was kept, is not gone on without either."""
    if task is None or task.get("status") != "canceled" or task.get("goal_ended") != "":
        return False
    standing = task.get("standing") or {}
    if standing.get("pull_unread"):
        return False
    return over(standing.get("owner") or "", standing.get("situation") or "") and not moves.behind(standing, task)


def may_note(goal: dict[str, Any], links: list[dict[str, Any]]) -> bool:
    """Whether `note` could change any of the goal's issues, so its tasks are worth reading: the goal asks nobody,
    an issue is set aside now, or an open issue has a task, which may have been canceled."""
    return asks_nobody(goal) or any(
        link.get("set_aside") or (link.get("task_id") and link["state"] == "open") for link in links
    )


def why(link: dict[str, Any], task: dict[str, Any] | None, goal: dict[str, Any]) -> str | None:
    """Why the goal goes on without the issue; None when it does not. task: the issue's, when it has one."""
    if link["state"] != "open" or link.get("dropped") or splits.is_replaced(link):
        return None
    if link.get("task_id") and canceled(task):
        return said.TASK_CANCELED
    if not asks_nobody(goal):
        return None
    if link.get("task_id"):
        standing = (task or {}).get("standing") or {}
        stopped = (task or {}).get("status") in STOPPED
        return standing["reason"] if stopped and standing.get("situation") == SET_ASIDE else None
    held = link.get("held_reason") or link.get("refused_reason")
    # An issue that waits on a system outside Muxxy is not set aside: it runs when that system is back.
    if failures.system_of(link):
        return None
    if not held:
        return None
    # One that joined after the plan waits for Plan again, which Muxxy presses itself for a goal that asks nobody. So
    # does one an earlier release held as not made ready, from the next sweep on (taking_in.py).
    kept = ("access", "after_plan", "person", "gaps")
    return None if link.get("held_reason") and failures.hold_of(link) in kept else held


def nothing_done(links: list[dict[str, Any]]) -> bool:
    """Whether everything the goal has is set aside and none of it was done: then its owner is asked after all."""
    working = [link for link in links if not splits.is_replaced(link)]
    return bool(working) and all(link["state"] == "open" and link.get("set_aside") for link in working)


def note(goal: dict[str, Any], links: list[dict[str, Any]], tasks: list[dict[str, Any]], events: Any) -> list[dict]:
    """Keeps why each of the goal's issues is set aside, as its task and its hold stand now, and records each
    one newly set aside. Returns the links as they are kept."""
    by_id = {task["id"]: task for task in tasks}
    kept = []
    for link in links:
        reason = why(link, by_id.get(link.get("task_id") or ""), goal)
        if reason != link.get("set_aside"):
            with db.session(autocommit=True) as conn:
                wrote = conn.execute(
                    # Only over what was read: a person may have taken the issue back since (aside_api.py).
                    "UPDATE planner.issue_link SET set_aside = %s WHERE ref = %s AND goal_id = %s "
                    "AND set_aside IS NOT DISTINCT FROM %s::text AND task_id IS NOT DISTINCT FROM %s::text",
                    (reason, link["ref"], goal["id"], link.get("set_aside"), link.get("task_id")),
                )
            if wrote.rowcount != 1:
                kept.append(link)
                continue
            if reason and not link.get("set_aside"):
                events.emit(
                    EVENT,
                    {"ref": link["ref"], "goal_id": goal["id"], "reason": reason},
                    actor="planner",
                    tags={"goal_id": goal["id"]},
                )
        kept.append({**link, "set_aside": reason})
    return kept
