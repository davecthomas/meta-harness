"""What the cost service asks of the planner about each task: its issue's labels and its pull request's outcome.

Costs are recorded by task (costs/model_source.py), but a label or an outcome is not a cost's: an issue is
relabeled and a pull request merges long after its runs cost what they cost. So they are looked up when costs
are asked for, never stored on a cost row: the labels from the planner's own issue links, which each sweep
refreshes (sweep.py), and the outcome from the own events of the pull request the task holds now,
`pull_request_merged` and `pull_request_closed`, which the run workflow or the planner's sweep records when either
sees the pull request end. The task's status is not the outcome: an operator can cancel a task and leave its pull request open, and
the sweep keeps reading such a pull request until it merges or closes, and records that end then. A goal the
timed sweep no longer covers, met or canceled, is followed up the same way, labels included
(sweep.follow_up_goal).
"""

from typing import Any, Protocol

import psycopg

from meta_harness.planner import store

# A pull request's end, as its events record it.
END_EVENTS = {"pull_request_merged": "merged", "pull_request_closed": "closed"}
EVENTS_PER_READ = 5000
# The most tasks one Task API page lists.
TASKS_PER_PAGE = 1000


class EventReader(Protocol):
    def read(
        self, from_position: int = 0, limit: int = 500, before_position: int | None = None, **filters: str
    ) -> dict[str, Any]: ...


class TaskPages(Protocol):
    def page(
        self,
        statuses: list[str] | None = None,
        goal_id: str | None = None,
        limit: int = 25,
        offset: int = 0,
        brief: bool = False,
        pr: bool | None = None,
    ) -> dict: ...


def every_task(
    tasks: TaskPages,
    goal_id: str | None = None,
    statuses: list[str] | None = None,
    brief: bool = False,
    pr: bool | None = None,
) -> list[dict]:
    """Every task the Task API holds, of the goal and in the statuses when given, page after page: one page is
    only the first thousand, by priority then age, and leaves out the newest once there are more. brief: each task's
    own facts alone (tasks/store.py BRIEF), which a count of every task reads: in full, every task is megabytes. pr:
    only the tasks with a pull request, or only those without."""
    found: dict[str, dict] = {}
    offset = 0
    while True:
        page = tasks.page(statuses, goal_id, TASKS_PER_PAGE, offset, brief=brief, pr=pr)
        batch = page.get("tasks") or []
        for task in batch:
            found.setdefault(task["id"], task)
        offset += len(batch)
        if not batch or offset >= int(page.get("total") or 0):
            return list(found.values())


def pull_request_ends(reader: EventReader) -> dict[tuple[str, str], str]:
    """For each pull request that ended, by its task and its address, how: merged or closed (without merging). A
    task reopened or started over has a second pull request, whose end is its own: the first one's merge is not
    the outcome of a task whose new pull request is still open."""
    ends: dict[tuple[str, str], str] = {}
    position = 0
    while True:
        page = reader.read(from_position=position, limit=EVENTS_PER_READ, event_type=",".join(END_EVENTS))
        events = page.get("events") or []
        for event in sorted(events, key=lambda e: e["position"]):
            if event.get("task_id"):
                pr_url = str((event.get("payload") or {}).get("pr_url") or "")
                ends[(event["task_id"], pr_url)] = END_EVENTS[event["event_type"]]
        if len(events) < EVENTS_PER_READ:
            return ends
        position = max(e["position"] for e in events)


def outcome(task: dict, ended: str | None = None) -> str:
    """merged, closed (without merging), open (not yet either), or none (no pull request was opened): one of
    the cost API's OUTCOMES (costs/api.py). ended is how the pull request's events say it ended, if they do.
    Without one, a closed task's pull request merged (the Task API closes a task only on its merge), and any
    other task's is still open, a canceled one's included."""
    if not task.get("pr_url"):
        return "none"
    if ended:
        return ended
    return "merged" if task.get("status") == "closed" else "open"


def ended(ends: dict[tuple[str, str], str], task: dict) -> str | None:
    """How the pull request the task holds now ended, merged or closed, by ENDS (pull_request_ends); None when its
    end is not recorded."""
    return ends.get((task["id"], str(task.get("pr_url") or "")))


def task_facts(
    conn: psycopg.Connection, tasks: list[dict], ends: dict[tuple[str, str], str]
) -> dict[str, dict[str, Any]]:
    """For each task, its issue's labels, its outcome, given how each ended pull request ended, and its title. A
    task made from no issue has no labels; one the Task API did not list has no outcome, and so matches no outcome
    filter."""
    facts: dict[str, dict[str, Any]] = {
        task["id"]: {"labels": [], "outcome": outcome(task, ended(ends, task)), "title": task.get("title")}
        for task in tasks
        if task.get("id")
    }
    for task_id, labels in store.task_labels(conn).items():
        facts.setdefault(task_id, {"labels": [], "outcome": None})["labels"] = labels
    return facts
