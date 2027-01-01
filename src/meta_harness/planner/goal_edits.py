# Created by the meta-harness in run t-077e392e44cb:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""What a change to a goal would do, said before it is saved.

    GET /v1/goals/{id}/change   what a save of this change does to the goal's tasks, issues and plan

The Change goal page shows the answer first. `what_happens` is the one function that decides: the save
(planner/goal_save.py) calls it too, so the page never says one thing while the save does another. It
reads only: it changes no row, records no event and calls no model.
"""

from meta_harness import spoken
import asyncio
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import psycopg
from fastapi import Depends, FastAPI, Query
from pydantic import BaseModel

from meta_harness import access_levels, db, errors, owners, shown, work
from meta_harness import said as plain_words
from meta_harness.planner import (
    actions,
    board,
    goal_changes,
    goal_moves,
    goal_types,
    plan_api,
    plans,
    planning,
    repo_pick,
    store,
)
from meta_harness.tasks import rows as task_rows
from meta_harness.tasks import store as task_store

# The statuses of a task that has started: it runs, a person took it over, or it waits on an open pull request.
STARTED = (*shown.LIVE, "ready", "review_unresolved")
# The statuses of a task that has not started.
NOT_STARTED = ("queued", "blocked")

NO_REPO = "a goal needs at least one repo: pick one"
NO_LABEL = "a goal with no picked issues needs a label: pick its issues first"


@dataclass
class Change:
    """A change as the page has it."""

    repos: list[str]
    label: str = ""
    refs: list[str] = field(default_factory=list)
    described: bool = False
    # Issues the goal holds that the save takes out of it.
    drop: list[str] = field(default_factory=list)


def _names(repos: list[str] | None) -> set[str]:
    return {name.lower() for name in repos or []}


def _spelled(names: list[str], wanted: set[str]) -> list[str]:
    return sorted(name for name in names if name.lower() in wanted)


def _running(conn: psycopg.Connection, goal_id: str, removed: set[str]) -> list[dict]:
    rows = task_store.in_repos(conn, goal_id, list(removed), list(STARTED))
    return [{"task_id": i, "title": t, "repo": r, "status": s, "pr_url": p} for i, t, r, s, p in rows]


def _not_started(conn: psycopg.Connection, goal_id: str, removed: set[str]) -> list[dict]:
    """The goal's issues in a removed repo whose work has not started. `created` is the rule cancel_issues.py
    reads from the record: the plans' created issues and the parts of a split. An issue only its own text says
    the goal made is not read here, since that needs the tracker."""
    created = plans.created_refs(conn, goal_id)
    links = store.links(conn, goal_id)
    for link in links:
        created.update(link.get("split_into") or [])
    states = dict(
        conn.execute(
            "SELECT l.ref, t.status FROM planner.issue_link l "
            f"JOIN ({task_rows.TASKS_TO_JOIN}) t ON t.id = l.task_id WHERE l.goal_id = %s",
            (goal_id,),
        ).fetchall()
    )
    found = []
    for link in links:
        if (link["repo"] or "").lower() not in removed or link.get("held_kind") == store.NO_REPO:
            continue
        if link.get("task_id") and states.get(link["ref"]) not in NOT_STARTED:
            continue
        found.append(
            {
                "ref": link["ref"],
                "title": link.get("title") or link["ref"],
                "repo": link["repo"],
                "created": link["ref"] in created,
            }
        )
    return found


def _dropping(conn: psycopg.Connection, goal_id: str, refs: list[str]) -> list[dict]:
    """The goal's issues the change takes out, each with what that does to its task (board.remove_effect), the
    sentence Remove from the goal says. A ref the goal does not hold is left out: it is already gone."""
    wanted = set(refs)
    links = [link for link in store.links(conn, goal_id) if link["ref"] in wanted]
    ids = [link["task_id"] for link in links if link.get("task_id")]
    tasks = task_store.rows_of(conn, ids)
    found = []
    for link in links:
        effect = board.remove_effect(link, tasks.get(link.get("task_id") or ""))
        found.append({"ref": link["ref"], "title": link.get("title") or link["ref"], **effect})
    return found


def _kept(goal: dict) -> str:
    """Why a save only keeps the change for the next planning run, by the goal's state."""
    if goal["status"] == goal_types.REVIEWING:
        return plain_words.REVIEW_FIRST
    if goal["status"] == "budget_exhausted" or goal_moves.budget_state(goal) == "blocked":
        return (
            "The goal's budget stopped it. If the new budget lets it go on, the save plans the goal again. "
            "Until then the change waits for the next planning run."
        )
    if goal["status"] == "paused":
        return "The goal is paused, so the save keeps the change. The next planning run includes it."
    return f"The goal is {goal['status']}, so the save keeps the change. The next planning run includes it."


def plan_of(goal: dict, change: Change, same: bool) -> dict:
    """What the save does to the plan, by goal_changes_apply: a planning goal, or one replannable, takes a run."""
    if same and not change.refs and not change.drop and not change.described:
        return {"plan": "none", "why": None}
    if not (goal["status"] == "planning" or goal_moves.replannable(goal)):
        return {"plan": "kept", "why": _kept(goal)}
    if goal.get("plan_task_id"):
        return {"plan": "waits", "why": "A planning run is drafting. The change waits for its plan."}
    return {"plan": "now", "why": None}


def _refused(
    conn: psycopg.Connection, goal: dict, change: Change, now: set[str], same: bool, unreachable: str | None
) -> list[str]:
    """Each reason the save would refuse the change, in the save's words (store.update and the route's repos)."""
    refused = []
    # A watching goal's repos are the ones its issues are in, so it may have none yet (watch.py).
    if not now and not goal_types.takes_in(goal):
        refused.append(NO_REPO)
    if unreachable:
        refused.append(unreachable)
    label = (change.label or "").strip()
    moved = label != (goal.get("label") or "") or now != _names(goal["repos"])
    if moved and not label and not change.refs:
        picked = conn.execute(
            "SELECT 1 FROM planner.issue_link WHERE goal_id = %s AND picked AND NOT dropped "
            "AND (task_id IS NOT NULL OR lower(repo) = ANY(%s) OR held_kind = %s) LIMIT 1",
            (goal["id"], list(now), store.NO_REPO),
        ).fetchone()
        if picked is None:
            refused.append(NO_LABEL)
    return refused


def what_happens(conn: psycopg.Connection, goal: dict, change: Change, unreachable: str | None = None) -> dict:
    """What saving the change would do. Reads only. unreachable: why the person may not push to a repo they
    keep (the route's own check, which needs their GitHub connection), as the save words it. A met or canceled
    goal takes no change (goal_changes.GoalClosed)."""
    if goal["status"] in goal_changes.CLOSED:
        raise goal_changes.GoalClosed("this goal is closed: reopen it first, then change it")
    before, now = _names(goal["repos"]), _names(change.repos)
    removed = before - now
    label = (change.label or "").strip()
    same = before == now and label == (goal.get("label") or "")
    return {
        "removed": _spelled(goal["repos"], removed),
        "added": sorted({name for name in change.repos if name.lower() in now - before}, key=str.lower),
        "running": _running(conn, goal["id"], removed),
        "dropped": _dropping(conn, goal["id"], change.drop),
        "not_started": _not_started(conn, goal["id"], removed),
        **plan_of(goal, change, same),
        "planning_usd": plan_api._planning_usd(),
        "refused": _refused(conn, goal, change, now, same, unreachable),
    }


class PickIn(BaseModel):
    """The description as the page holds it, which may not be saved yet."""

    statement: str


def _list(text: str) -> list[str]:
    return [part.strip() for part in text.split(",") if part.strip()]


def register(app: FastAPI, operator: Callable[..., str], goal_repos: Callable[..., Awaitable[Any]]) -> None:
    """Adds the route. goal_repos(names, who, goal) is the save's check of the repos a person may name for the goal."""

    def read(goal_id: str, change: Change, unreachable: str | None) -> dict:
        with db.session(autocommit=True) as conn:
            return what_happens(conn, store.get(conn, goal_id), change, unreachable)

    def current(goal_id: str, wanted: str = access_levels.READ) -> dict:
        """The goal, for whoever is asking to do what they want with it (store.held)."""
        with db.session(autocommit=True) as conn:
            return store.held(conn, goal_id, wanted)

    @app.get(
        "/v1/goals/{goal_id}/change",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "It previews a change from the Edit goal form's fields, and that page asks it as the form fills in.",
                never=spoken.Never.FORM,
            )
        ),
    )
    async def preview(
        goal_id: str,
        repos: str = Query(""),
        refs: str = Query(""),
        label: str = Query(""),
        described: bool = Query(False),
        drop: str = Query(""),
        who: str = Depends(operator),
    ) -> dict:
        """Say what saving this change would do: the repos it takes away and adds, the tasks that go on and the
        issues not started in a removed repo, the issues `drop` takes out with what that does to their tasks, what happens to the plan, and why the save would refuse it. Changes
        nothing. 409 for a met or canceled goal."""
        change = Change(_list(repos), label, _list(refs), described, _list(drop))
        goal = await asyncio.to_thread(current, goal_id)
        if goal["status"] in goal_changes.CLOSED:
            raise goal_changes.GoalClosed("this goal is closed: reopen it first, then change it")
        unreachable = None
        if change.repos:
            try:
                await goal_repos(change.repos, who, goal)
            except (errors.YoursToFix, errors.SettingError) as err:
                unreachable = str(err)
        return owners.spend_shown(goal, await asyncio.to_thread(read, goal_id, change, unreachable))

    @app.post(
        "/v1/goals/{goal_id}/repos/pick",
        openapi_extra=spoken.route(spoken.Unspoken("It picks repos for a description typed in the Edit goal form.")),
    )
    async def pick_again(goal_id: str, body: PickIn, who: str = Depends(operator)) -> dict:
        """Pick the goal's repos again for the description sent, and save nothing. Answers {repos: {name:
        reason, said}; `said` is the no_repo_found sentence, set only when Muxxy found none. 409 for a met or canceled goal.
        The pick runs a model call the goal's owner pays for, so only whoever may change the goal asks for one."""
        goal = await asyncio.to_thread(current, goal_id, access_levels.CHANGE)
        if goal["status"] in goal_changes.CLOSED:
            raise goal_changes.GoalClosed("this goal is closed: reopen it first, then change it")
        try:
            with work.Work.for_goal(goal).run():
                picked = await repo_pick.pick({**goal, "statement": body.statement})
        except planning.PlanError as err:
            raise errors.YoursToFix(str(err)) from err
        if picked:
            return {"repos": picked}
        return {"repos": {}, "said": actions.said({"action": "no_repo_found"}, goal, None, None, None)}
