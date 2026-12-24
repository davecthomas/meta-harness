"""The servers task sandboxes run on, for the Scale and cost page (docs/technical-design.md, Scale and cost): how each
stands and how many of its task sandboxes are in use (`servers`), and for a sysadmin the task in each one and what waits
for one (`with_tasks`). The servers and the slots are the scheduler's, and each task's row is the task service's."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from meta_harness import db, owners
from meta_harness.costs import api as costs_api
from meta_harness.planner import store as goal_store
from meta_harness.run_service.shared import is_base_checks
from meta_harness.scheduler import admission, slots
from meta_harness.scheduler import servers as listed
from meta_harness.work import Work


def _served(server: listed.Shown, held: list[slots.Held]) -> dict[str, Any]:
    """One server as every reader of the page gets it. Why it is not ready is the sysadmin's (with_tasks): it can name
    an image or a part of the deployment."""
    return {
        "name": server.name,
        "machine_type": server.machine_type,
        "room": server.room,
        "state": server.state,
        "in_use": len(held),
    }


def _read() -> list[tuple[listed.Shown, list[slots.Held]]]:
    """Each server with the slots held on it, the longest held first, as the deployment reads them: they are every
    user's."""
    with Work.for_deployment("the servers and what fills them").run(), db.session(autocommit=True) as conn:
        held = slots.in_use(conn)
        return [(server, [slot for slot in held if slot.server == server.key]) for server in listed.shown(conn)]


def servers() -> dict[str, Any]:
    """Each server, how it stands, its room and how many of its task sandboxes are in use. No task, title, repo or
    person."""
    return {"servers": [_served(server, held) for server, held in _read()]}


def with_tasks(tasks: Any) -> dict[str, Any]:
    """The same, with why a server is not ready, the task in each task sandbox (`runs`), and what waits for one, next to
    start first (`waiting`). It counts what waits as the page's tile does (slots.waits). tasks: the task service's
    client. It answers with the tasks whoever is asking may read, and a run whose task it leaves out has none."""
    found = _read()
    with Work.for_deployment("what waits for a task sandbox").run():
        runs = [run for run in slots.standing().waiting if not run.smoke]
        with db.session(autocommit=True) as conn:
            queued = slots.queued_for_one(conn)
    in_use = [slot for _, held in found for slot in held]
    ids = {slot.task_id for slot in in_use if slot.task_id} | {run.task_id for run in runs} | {*queued}
    # The task service lists them in the queue's own order, which the queued ones keep.
    rows = {task["id"]: task for task in tasks.of_ids(sorted(ids))}
    goal_ids = sorted({str(task["goal_id"]) for task in rows.values() if task.get("goal_id")})
    with db.session(autocommit=True) as conn:
        goals = goal_store.get_all(conn, goal_ids)
        names = costs_api.owner_names(conn, goals.values())
    owner_of = {
        task_id: owners.owner_of(goals[task["goal_id"]])
        for task_id, task in rows.items()
        if task.get("goal_id") in goals
    }

    def row(run_id: str, task_id: str | None, since: datetime | None) -> dict[str, Any]:
        task = rows.get(task_id or "")
        return {
            "run_id": run_id,
            "since": since.astimezone(UTC).isoformat() if since else None,
            "task": task,
            "owner": names.get(str(task.get("goal_id"))) if task else None,
        }

    line = _next_first(runs, [task for task_id, task in rows.items() if task_id in queued], owner_of, in_use)
    return {
        "servers": [
            {
                **_served(server, held),
                "why": server.why,
                "runs": [
                    {**row(slot.run_id, slot.task_id, slot.given_at), "base_check": is_base_checks(slot.run_id)}
                    for slot in held
                ],
            }
            for server, held in found
        ],
        "waiting": [
            row(turn.run_id, turn.task_id, turn.asked_at)
            if isinstance(turn, slots.WaitingRun)
            else row(turn["id"], turn["id"], queued[turn["id"]])
            for turn in line
        ],
    }


def _next_first(
    runs: list[slots.WaitingRun], queued: list[dict[str, Any]], owner_of: dict[str, str], in_use: Iterable[slots.Held]
) -> list[slots.WaitingRun | dict[str, Any]]:
    """What waits in the order the scheduler gives free places in (admission.fair_order). Each is counted as given
    before the next is picked, as a pass counts it, so this is the order they start in as places come free."""
    held: dict[str, int] = {}
    for who in filter(None, (owner_of.get(slot.task_id or "") for slot in in_use)):
        held[who] = held.get(who, 0) + 1
    line = []
    for turn in admission.fair_order(runs, queued, owner_of, held):
        line.append(turn)
        if who := owner_of.get(turn.task_id if isinstance(turn, slots.WaitingRun) else turn["id"]):
            held[who] = held.get(who, 0) + 1
    return line
