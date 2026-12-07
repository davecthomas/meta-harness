"""What a goal that asks nobody goes on without.

At Assertive and YOLO the goal's owner asked not to be asked. So what would wait for them is set aside: a task
the Task Manager has tried every step on (supervisor/rules.py, SET_ASIDE), and an issue held for a person to
decide about, such as a copy or an outsider's. The goal finishes the rest, and lists what it set aside, each
with why. Nothing is lost: the issue stays open, and a person can act on it at any time, which takes it back.

Access only a person can give is never set aside. They are told at once.

A goal that got nothing done is not met, whatever it set aside: it stays open, and its owner is asked.
"""

from typing import Any

from meta_harness import db
from meta_harness.config.kinds import remedy_tries
from meta_harness.planner import splits
from meta_harness.planner.store import MERGES_ITSELF, autonomy_of
from meta_harness.run_service import routing
from meta_harness.supervisor import failures, ledger
from meta_harness.supervisor.rules import SET_ASIDE

# Part of the reason of each hold that only access lifts (sweep.py). It is asked for at once, at every level.
ACCESS = "Muxxy may not change a workflow file"
EVENT = "issue_set_aside"
# A task in one of these has stopped. In any other it is at work, whatever the Task Manager last said of it: a
# retry queues it before the next pass looks.
STOPPED = ("failed", "review_unresolved", "ready", "blocked")
# How the reason of a hold for an issue's size starts (sizing.hold_reason). Such an issue is split, then run.
LARGE = "sized large"


def asks_nobody(goal: dict[str, Any]) -> bool:
    """Whether the goal's level leaves a person's decisions to the end of the goal."""
    return autonomy_of(goal) in MERGES_ITSELF


def why(link: dict[str, Any], task: dict[str, Any] | None, goal: dict[str, Any]) -> str | None:
    """Why the goal goes on without the issue; None when it does not. task: the issue's, when it has one."""
    if not asks_nobody(goal) or link["state"] != "open" or link.get("dropped") or splits.is_replaced(link):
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
    # One that joined after the plan waits for Plan again, which Muxxy presses itself for a goal that asks nobody.
    kept = ("access", "size", "after_plan", "person")
    return None if link.get("held_reason") and failures.hold_of(link) in kept else held


def hold_kind(size: str | None) -> str:
    """What holds an issue sizing.hold_reason held: its size when it was sized large, else its gaps."""
    return "size" if size == "large" else "gaps"


def runs_anyway(goal: dict[str, Any], ref: str, kind: str) -> bool:
    """Whether an issue a person would decide about for its size or its gaps (kind, failures.HOLDS) runs as it
    is. A large one is first the planner's to split (auto_split.py), and runs once that has been tried."""
    if not asks_nobody(goal):
        return False
    return kind != "size" or ledger.tries_for_issue(ref, "auto_split") >= remedy_tries(
        routing.task_policy(), "auto_split"
    )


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
