"""Which issues a goal holds, and the one way an issue leaves it.

An issue's link (`planner.issue_link`) is the record of whether a goal holds it: a removed link is one the goal
no longer holds, and its label does not bring it back. Every way out of a goal ends here, so the task of an issue
that leaves is handled by one rule (`end_task`) and the leaving is recorded once (`left`): a person removing the
issue, Change goal's save, the goal's repos changing, a split undone, the tracker closing the issue, and a task the
sweep made for an issue the goal stopped covering meanwhile.

A task that has ended keeps its status when its issue leaves: the task machine lets `failed` become only `queued`
or `closed`, and `closed` would say the work was done. Spend and history keep counting it, by its `goal_id`.
"""

from collections.abc import Iterable, Mapping
from typing import Any, Literal

from meta_harness import db, errors, inbound, shown, work
from meta_harness.events.client import Events
from meta_harness.planner import store
from meta_harness.stop_steps import stops
from meta_harness.stop_steps.stops import EndedBy
from meta_harness.tasks.client import TaskApiError, TaskClient

# What happens to a live task whose pull request is open, by why its issue leaves:
#   refuse  a person removing the issue is told the pull request waits to merge, unless they force it
#   cancel  the task is canceled, and its pull request stays open for the person
#   keep    the task is left alone: its own merge closes the issue (the tracker closed it some other way)
PullRequest = Literal["refuse", "cancel", "keep"]


def end_task(
    tasks: TaskClient, task: dict, why: str, who: str, ended_by: EndedBy, pull_request: PullRequest = "refuse"
) -> str | None:
    """Ends the task of an issue that leaves its goal, by the one rule: every task but a closed or canceled one is
    canceled, and those keep their status. Returns the id of the task canceled, or None. ended_by: what the task's
    record says ended it, which decides who may start it again.

    Raises:
        NotNow: The task's pull request is open and `pull_request` is "refuse".
        OutsideError: The Task API refused the cancel.
    """
    if task.get("status") not in shown.CANCELABLE:
        return None
    if task.get("pr_url") and pull_request != "cancel":
        if pull_request == "keep":
            return None
        raise errors.NotNow(
            f"its task {task['id']} has pull request {task['pr_url']} open and waiting to merge. Removing the "
            "issue cancels the task and leaves the pull request open. Reload the page, then remove it again"
        )
    try:
        tasks.cancel(task["id"], why, who, ended_by=ended_by)
    except TaskApiError as err:
        raise errors.OutsideError(f"could not cancel the issue's task: {err}. Try again") from err
    return task["id"]


def left(events: Events, goal_id: str, refs: list[str], who: str) -> None:
    """Records that each issue left the goal (`issue_dropped`): the one place the event is sent from."""
    for ref in refs:
        events.emit("issue_dropped", {"ref": ref, "goal_id": goal_id}, actor=who, tags={"goal_id": goal_id})


def leave(
    goal_id: str, ref: str, force: bool, who: str, tasks: TaskClient, events: Events, ended_by: EndedBy = stops.PERSON
) -> dict:
    """Takes an issue out of the goal, whether or not it has a task yet: its task is ended by `end_task`, its
    link is marked removed, the leaving is recorded, and a plan that waits stops deciding on it.

    The goal holds the issue no longer: its label never takes it in again, it does not count toward the goal
    being met, and another goal may take it. Nothing changes on the tracker. A task with a pull request open is
    refused (409) unless `force` is set; with it the task is canceled and the pull request is left open for the
    person. Adding the issue back (`POST /v1/goals/{id}/issues`, `store.add_refs`) holds it again. ended_by: what takes
    the issue out, which is a person unless the caller is Muxxy itself."""
    # planning imports the sweep, which imports this module.
    from meta_harness.planner import planning

    with db.session(work.current(), autocommit=True) as conn:
        link = store.link(conn, ref)
    if link is None or link["goal_id"] != goal_id or link.get("dropped"):
        raise errors.NotThere(f"{ref} is not one of this goal's issues. Reload the page to see the issues it has")
    ended = None
    if link["task_id"]:
        with inbound.reading("the issue's task", "Try again"):
            task = tasks.get(link["task_id"])
        why = f"its issue was removed from goal {goal_id}"
        ended = end_task(tasks, task, why, who, ended_by, "cancel" if force else "refuse")
    with db.session(work.current(), autocommit=True) as conn:
        store.drop_ref(conn, goal_id, ref)
    left(events, goal_id, [ref], who)
    planning.follow(goal_id, who, events)
    return {"goal_id": goal_id, "dropped": ref, "task_canceled": ended}


def gone(tasks: list[dict]) -> set[str]:
    """The ids of the tasks whose issue left the goal the task was made for: the goal removed the issue, or
    another goal holds it now. One read of the links, for any number of tasks of any goals. A task with no issue
    (a planning run's) or whose issue no goal has a link for is not among them."""
    refs = {t["external_ref"] for t in tasks if t.get("goal_id") and t.get("external_ref")}
    if not refs:
        return set()
    with db.session(work.current(), autocommit=True) as conn:
        rows = conn.execute(
            "SELECT ref, goal_id, dropped FROM planner.issue_link WHERE ref = ANY(%s)", (list(refs),)
        ).fetchall()
    holder = {ref: (goal_id, dropped) for ref, goal_id, dropped in rows}
    return {
        t["id"]
        for t in tasks
        if (found := holder.get(t.get("external_ref") or "")) and (found[0] != t.get("goal_id") or found[1])
    }


def current(tasks: list[dict]) -> list[dict]:
    """The tasks that are still their goal's work: every reader of a goal's current work (what needs a person,
    its standing, its progress, the Task Manager's moves) takes its tasks through here. Spend and history read
    every task by its goal_id."""
    left = gone(tasks)
    return [t for t in tasks if t["id"] not in left]


def builds(issues: Mapping[str, str | None], tasks: Iterable[dict[str, Any]]) -> dict[str, str | None]:
    """The build of each of a goal's issues, the task that builds it, by ref; None for one with none. issues: each with
    the task its link names. tasks: every task the goal made.

    An issue planned again has a link with no task. Its build is then the goal's task with its ref: an issue is one
    task, whatever became of it. The Board's cards (board.place) and an issue's page (lanes.py) both read this."""
    made = {task.get("external_ref"): task["id"] for task in tasks}
    return {ref: task_id or made.get(ref) for ref, task_id in issues.items()}


def removed(goal_id: str) -> list[dict[str, Any]]:
    """The issues taken out of the goal, by a person or by its plan, newest first, each with its title as the
    goal last read it: what the goal's page offers to add back."""
    with db.session(work.current(), autocommit=True) as conn:
        return store.removed_links(conn, goal_id)
