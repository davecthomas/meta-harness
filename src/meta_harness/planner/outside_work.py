"""The caller's work that an outside system can touch: each task, issue and repo, with the system that holds it now
and the systems its current step works through. One reading, for the count of what an outage holds
(planner/outside_api.py) and for which pages say a system is down or has trouble (planner/conditions.py).

A task is held when the Task Manager or the scheduler found it to wait on a system (needs.held_by). It uses a system
when its step goes through it now: a task whose pull request waits for checks uses GitHub Actions, and one that waits
to start uses GitHub's Git. A task a model works on uses only what the model's work goes through, so an outage at
GitHub or in its tracker is not its news. Where an issue came from says nothing: its tracker is used only while an
update of the issue is owed to it (tracker_progress.owed).
"""

import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import psycopg

from meta_harness import db, errors, shown
from meta_harness.planner import needs, store, tracker_progress
from meta_harness.run_service import base_repair
from meta_harness.supervisor import failures
from meta_harness.trackers.base import Tracker, TrackerError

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
# What `pieces` fails with when the work cannot be read now. The caller says so: a part of the work is never given as
# all of it, since a page would then take away a notice that still holds.
UNREAD = (psycopg.Error, errors.OutsideError)


class StandingsUnread(errors.OutsideError):
    """The Task API could not read who has each task, so it stood them all as waiting on Muxxy's database
    (standing.unread): what each really waits on is not known."""


# The tracker a goal's issues are in (sweep.goal_tracker).
TrackerOf = Callable[[dict[str, Any]], Tracker]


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
    if shown.working(task):
        return frozenset(MODELS)
    found: set[str] = set()
    if shown.waits_for_checks(task):
        found.add(ACTIONS)
    if task.get("pr_url"):
        found.update(PULLS)
    elif task.get("status") in ("queued", "running"):
        found.add(GIT)
    return frozenset(found)


def pieces(tasks: Any, tracker_of: TrackerOf | None = None) -> list[Piece]:
    """Every piece of the caller's open work. tasks: the Task API client, which lists only what the caller may see,
    as the goals' own row rules do. tracker_of: gives a goal's tracker, to find the updates owed to it; with none,
    they are not looked for.

    Raises:
        One of UNREAD: some of the work could not be read.
    """
    mine = {str(task["id"]): task for task in tasks.list(WAITING, None, None)}
    if any((task.get("standing") or {}).get("unread") for task in mine.values()):
        raise StandingsUnread("who has each task could not be read")
    return [*_tasks(mine), *_goals(mine, tracker_of)]


def _tasks(mine: dict[str, dict[str, Any]]) -> Iterator[Piece]:
    for task_id, task in mine.items():
        goal = str(task.get("goal_id") or "")
        yield Piece(needs.held_by(task) or "", uses(task), task=task_id, goals=(goal,) if goal else ())


def _owed(
    goal: dict[str, Any], links: list[dict], mine: dict[str, dict[str, Any]], tracker_of: TrackerOf
) -> Iterator[Piece]:
    """The goal's tasks whose issue's tracker has not been told yet how the task stands: that update goes through it."""
    told = [(link, mine[str(link["task_id"])]) for link in links if str(link.get("task_id") or "") in mine]
    if not told:
        return
    try:
        tracker = tracker_of(goal)
    except TrackerError as err:
        # A tracker that is not connected is told nothing, whatever its status.
        log.info("%s: no update is owed to its tracker, which is not there: %s", goal["id"], err)
        return
    for link, task in told:
        system = TRACKERS.get(str(link["ref"]).partition(":")[0])
        if system and tracker_progress.owed(tracker, link, task) is not None:
            yield Piece(uses=frozenset({system}), task=str(task["id"]), goals=(str(goal["id"]),))


def _goals(mine: dict[str, dict[str, Any]], tracker_of: TrackerOf | None) -> Iterator[Piece]:
    """The issues with no task yet of every goal that runs, the updates owed to their trackers, and each of those
    goals' repos once."""
    of_repo: dict[str, list[str]] = {}
    with db.session(autocommit=True) as conn:
        goals = store.list_goals(conn, list(store.RUNNING_GOAL_STATUSES))
        for goal in goals:
            for name in goal.get("repos") or []:
                of_repo.setdefault(str(name).lower(), []).append(str(goal["id"]))
            links = store.links(conn, goal["id"])
            for link in links:
                if link.get("state") == "open" and not link.get("task_id"):
                    yield Piece(failures.system_of(link) or "", goals=(str(goal["id"]),))
            if tracker_of is not None:
                yield from _owed(goal, links, mine, tracker_of)
    for repo, goal_ids in sorted(of_repo.items()):
        base = base_repair.current(repo) or {}
        waits = base.get("state") in (base_repair.RUNNING, base_repair.RERUNNING)
        on = frozenset({ACTIONS} if waits else ())
        yield Piece(str(base.get("held_by") or ""), on, repo=repo, goals=tuple(goal_ids))
