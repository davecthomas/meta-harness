"""The runs behind one issue of a goal: every planning run that planned it, and its build.

    GET /v1/goals/{id}/lanes?issue=<ref>      the issue's planning runs, its build, and why the goal no longer has it
    GET /v1/goals/{id}/lanes?run=<task id>    the same, for a planning run given one issue; any other run alone

Muxxy plans an issue in one task and builds it in another, and a task's page shows both. Which runs planned an issue is
plans.runs_of's to say. This adds what a page needs beside them: when each ran, and each issue's title and build.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import psycopg
from fastapi import Depends, FastAPI

from meta_harness import db, inbound, said, shown, spoken
from meta_harness.planner import left_out, planning_spend, plans, review_run, store
from meta_harness.tasks import kinds
from meta_harness.tasks.client import TaskClient
from meta_harness.trackers import refs as tracker_refs

UNSPOKEN = spoken.Unspoken(
    "It finds the runs behind an issue for the page that draws them. Muxxy says where each task stands.",
    answered_by="task",
)


@dataclass(frozen=True)
class _Goal:
    """One goal's tasks, and what its records say of its issues."""

    conn: psycopg.Connection
    id: str
    # Every task the goal made, by its id.
    tasks: dict[str, dict[str, Any]]

    def issues(self, titles: dict[str, str]) -> dict[str, dict[str, Any]]:
        """Each of these issues, by its ref, with its title and its build, the task that builds it. titles: each with
        the title to show when the goal has none for it now.

        A build is the link's task. An issue planned again has a link with no task, and its build is then the goal's
        task with its ref: an issue is one task, whatever became of it."""
        by_ref = {task.get("external_ref"): task["id"] for task in self.tasks.values()}
        links = self.links(titles)
        return {
            ref: {
                "ref": ref,
                "title": links.get(ref, {}).get("title") or title or None,
                "task_id": links.get(ref, {}).get("task_id") or by_ref.get(ref),
            }
            for ref, title in titles.items()
        }

    def links(self, wanted: dict[str, str]) -> dict[str, dict[str, Any]]:
        """The links of these issues that are the goal's, one it let go among them, by ref. Another goal's is not."""
        held = store.links_of(self.conn, list(wanted))
        return {ref: link for ref, link in held.items() if link["goal_id"] == self.id}

    def runs(self, found: list[plans.Run]) -> list[dict[str, Any]]:
        """The planning runs as the answer gives them. A run starts when its task is made, as planning counts its
        runs, and ends when its task does."""
        titles: dict[str, str] = {}
        for run in found:
            titles = dict.fromkeys(run.created, "") | titles | run.given
        issues = self.issues(titles)
        served = []
        for run in found:
            task = self.tasks.get(run.task_id, {})
            ended = task.get("status") in shown.RUN_ENDED
            served.append(
                {
                    "task_id": run.task_id,
                    "kind": run.kind,
                    "version": run.version,
                    "started_at": task.get("created_at"),
                    "ended_at": task.get("status_changed_at") if ended else None,
                    "given": [issues[ref] for ref in run.given],
                    "created": [issues[ref] for ref in run.created],
                }
            )
        return served

    def issue(self, ref: str, runs: list[plans.Run]) -> dict[str, Any]:
        """The answer for one issue, with the runs that planned it. Raises inbound.Missing for an issue the goal never
        held and no run of it was given."""
        link = self.links({ref: ""}).get(ref)
        moved = next((row for row in store.moved_from(self.conn, self.id) if row["ref"] == ref), None)
        inbound.found(link or moved or runs or None, "issue in this goal")
        then = next((run.given[ref] for run in reversed(runs) if ref in run.given), "")
        found = self.issues({ref: (moved or {}).get("title") or then})[ref]
        return {
            "issue": {"ref": ref, "title": found["title"]},
            "task_id": found["task_id"],
            "runs": self.runs(runs),
            "left": self._left(ref, link, moved),
        }

    def _left(self, ref: str, link: dict[str, Any] | None, moved: dict[str, Any] | None) -> str | None:
        """Why the goal no longer has the issue, in one sentence. None while it has it, and for an issue its plan has
        not taken in yet. A plan that leaves an issue out dates its link (planned_at), and adding the issue back takes
        the date off, so what a plan said of it before that is not why it left."""
        if (link is None and moved is None) or (link and not link["dropped"]):
            return None
        added_back = link is not None and not link["planned_at"]
        return ("" if added_back else left_out.why(self.conn, self.id, ref)) or said.LEFT_GOAL

    def run(self, task_id: str) -> dict[str, Any]:
        """The answer for one planning run: its issue's when it was given one, else the run with the reviews of its
        plan. A review answers as the run whose plan it read. Raises inbound.Missing for a task that is no planning run
        of the goal."""
        every = plans.runs(self.conn, self.id)
        run = inbound.found(
            next((each for each in every if each.task_id == task_id), None) or self._unrecorded(task_id, every),
            "planning run in this goal",
        )
        if len(run.given) == 1:
            [ref] = run.given
            return self.issue(ref, plans.of_issue(every, ref))
        return {"runs": self.runs([each for each in every if each.plan_of == run.plan_of] or [run])}

    def _unrecorded(self, task_id: str, every: list[plans.Run]) -> plans.Run | None:
        """The planning run to answer for a task of the goal that its plans and reviews do not name. A review that a
        later one of the same version replaced answers as the run whose plan it read. A run that drafts a fix nobody
        has applied stands alone. None for a task that plans nothing."""
        task = self.tasks.get(task_id, {})
        if kinds.of(task) == kinds.PLAN_REVIEW:
            version = review_run.version_of(task["external_ref"]) or 0
            return next((each for each in reversed(every) if 0 < (each.version or 0) <= version), None)
        if kinds.of(task) or task.get("task_type") not in planning_spend.PLANNING_TYPES:
            return None
        return plans.Run(task_id, plans.PLAN_RUN, None, {}, (), frozenset(), task_id)


def register(app: FastAPI, operator: Callable[..., str], load: store.Load, tasks: TaskClient) -> None:
    """Adds the route."""

    @app.get("/v1/goals/{goal_id}/lanes", openapi_extra=spoken.route(UNSPOKEN))
    def lanes(goal_id: str, issue: str = "", run: str = "", who: str = Depends(operator)) -> dict[str, Any]:
        """The runs behind one issue of the goal, or behind one of its planning runs.

        For an issue: `issue` (its ref and title), `task_id` (its build, or null), `runs` (the planning runs that
        planned it, oldest first, each followed by the reviews of its plan) and `left` (why the goal no longer has it,
        or null). Each run has its `task_id`, `kind` (plan or plan_review), `version`, `started_at`, `ended_at`, and the
        issues it was `given` and has `created`, each with its ref, title and build (`task_id`). A planning run that was
        given one issue gives that issue's answer. Any other run gives `runs` alone.

        404 for an issue or a planning run that is not this goal's."""
        if bool(issue) == bool(run):
            raise inbound.Refused(["Give issue or run, and only one of the two."])
        load(goal_id)
        with inbound.reading("the goal's tasks", "Reload the page to try again"):
            # Every task, one whose issue left the goal too: what built an issue before is part of its story.
            every = tasks.list(None, goal_id, None)
        with db.session(autocommit=True) as conn:
            goal = _Goal(conn, goal_id, {task["id"]: task for task in every})
            if run:
                return goal.run(run)
            ref = tracker_refs.full(issue)
            return goal.issue(ref, plans.runs_of(conn, goal_id, ref))
