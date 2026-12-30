"""The caller's work that an outside system can touch: each task, issue and repo, with the system that holds it now
and the systems its current step works through. One reading, for the count of what an outage holds
(planner/outside_api.py) and for which pages say a system is down or has trouble (planner/conditions.py).

A task is held when the Task Manager or the scheduler found it to wait on a system (needs.held_by). It uses a system
when its step goes through it: a task whose pull request waits for checks uses GitHub Actions, and one that waits to
start uses GitHub's Git. A task that runs its agent does not use GitHub Actions, so an outage there is not its news.
"""

import logging
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from meta_harness import db, shown
from meta_harness.planner import needs, store
from meta_harness.run_service import base_repair
from meta_harness.supervisor import failures

log = logging.getLogger("meta_harness.planner")

# The tasks a system can hold: every one that is not over, and a failed one, which waits for the system that
# failed it to come back (shown.of_task).
WAITING = [*shown.NOT_OVER, "failed"]
ACTIONS = "github_actions"
# The systems a pull request is read and changed through.
PULLS = ("github_api", "github_pulls")
GIT = "github_git"
# What a model's work goes through.
MODELS = ("model_provider", "model_gateway", "sandbox_host")
# A tracker's system, by the start of an issue's reference.
TRACKERS = {"github": "tracker_github_issues", "jira": "tracker_jira"}


@dataclass(frozen=True)
class Piece:
    """One piece of the caller's work. held: the system it waits on now, or "". uses: the systems its step goes
    through. task, repo: which it is; an issue with no task yet has neither. goals: the goals it is part of."""

    held: str = ""
    uses: frozenset[str] = frozenset()
    task: str = ""
    repo: str = ""
    goals: tuple[str, ...] = ()

    def touched_by(self, system: str) -> bool:
        """Whether an outage or trouble of this system is this work's news."""
        return bool(system) and (self.held == system or system in self.uses)


def uses(task: dict[str, Any]) -> frozenset[str]:
    """The outside systems the task's current step goes through. None for a task that is over."""
    if str(task.get("status") or "") in shown.OVER:
        return frozenset()
    found: set[str] = set()
    if shown.waits_for_checks(task):
        found.add(ACTIONS)
    if task.get("pr_url"):
        found.update(PULLS)
    elif task.get("status") in ("queued", "running"):
        found.add(GIT)
    if shown.working(task):
        found.update(MODELS)
    if tracker := TRACKERS.get(str(task.get("external_ref") or "").partition(":")[0]):
        found.add(tracker)
    return frozenset(found)


def pieces(tasks: Any) -> list[Piece]:
    """Every piece of the caller's open work. tasks: the Task API client, which lists only what the caller may see,
    as the goals' own row rules do. What cannot be read is left out: which systems are down still stands."""
    found: list[Piece] = []
    for name, read in (("tasks", lambda: _tasks(tasks)), ("issues and repos", _goals)):
        try:
            found += read()
        except Exception as err:  # noqa: BLE001 - which systems are down is still the answer
            log.info("the %s an outage holds could not be read, and are read again at the next read: %s", name, err)
    return found


def _tasks(tasks: Any) -> Iterator[Piece]:
    for task in tasks.list(WAITING, None, None):
        goal = str(task.get("goal_id") or "")
        yield Piece(needs.held_by(task) or "", uses(task), task=str(task["id"]), goals=(goal,) if goal else ())


def _goals() -> Iterator[Piece]:
    """The issues with no task yet of every goal that runs, and each of those goals' repos once."""
    of_repo: dict[str, list[str]] = {}
    with db.session(autocommit=True) as conn:
        goals = store.list_goals(conn, list(store.RUNNING_GOAL_STATUSES))
        for goal in goals:
            for name in goal.get("repos") or []:
                of_repo.setdefault(str(name).lower(), []).append(str(goal["id"]))
            for link in store.links(conn, goal["id"]):
                if link.get("state") == "open" and not link.get("task_id"):
                    yield Piece(failures.system_of(link) or "", goals=(str(goal["id"]),))
    for repo, goal_ids in sorted(of_repo.items()):
        base = base_repair.current(repo) or {}
        waits = base.get("state") in (base_repair.RUNNING, base_repair.RERUNNING)
        on = frozenset({ACTIONS} if waits else ())
        yield Piece(str(base.get("held_by") or ""), on, repo=repo, goals=tuple(goal_ids))
