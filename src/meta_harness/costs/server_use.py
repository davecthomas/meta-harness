"""The servers task sandboxes run on, for the Scale and cost page (docs/technical-design.md, Scale and cost): how each
stands, what it costs per month and how many of its task sandboxes are in use (`servers`), and for a sysadmin the task in each one and what waits
for one (`with_tasks`). The servers and the slots are the scheduler's, and each task's row is the task service's."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from meta_harness import db, owners
from meta_harness.costs import added
from meta_harness.costs import api as costs_api
from meta_harness.planner import store as goal_store
from meta_harness.run_service.shared import CONTROL, is_base_checks
from meta_harness.scheduler import admission, slots
from meta_harness.scheduler import servers as listed
from meta_harness.tasks.client import queue_order
from meta_harness.work import Work


# How many of what waits the page lists. The whole line can be hundreds long, and only its start is about to run.
WAITING_LISTED = 50


@dataclass(frozen=True)
class _Use:
    """The servers and what fills them, all at one moment: each server with the places held on it, the longest held
    first, and what waits for one, the runs of started tasks and the queued tasks, each with since when."""

    servers: list[tuple[listed.Shown, list[slots.Held]]]
    runs: list[slots.WaitingRun]
    queued: dict[str, datetime]
    # What the main server's disks hold, which its cost counts.
    disk_gib: float

    @property
    def held(self) -> list[slots.Held]:
        return [slot for _, held in self.servers for slot in held]


def _read() -> _Use:
    """What fills the servers now, as the deployment reads it: it is every user's. All of it is read as of one moment,
    so a run that gives its place up meanwhile is not read as in a task sandbox and as waiting for one too. The places
    are put by server first and each such server is asked for, so a place held is always on a server that is shown."""
    with (
        Work.for_deployment("the servers and what fills them").run(),
        db.session(autocommit=True) as conn,
        conn.transaction(),
    ):
        # Every read below is of the same moment. Without this, each would be of its own.
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        held: dict[str, list[slots.Held]] = {}
        for slot in slots.in_use(conn):
            held.setdefault(slot.server, []).append(slot)
        return _Use(
            servers=[(server, held.get(server.key, [])) for server in listed.shown(conn, held)],
            runs=[run for run in slots.waiting_runs(conn) if not run.smoke],
            queued=slots.queued_for_one(conn),
            disk_gib=listed.disk_gib(conn),
        )


def _served(use: _Use) -> list[dict[str, Any]]:
    """Each server as every reader of the page gets it. Why it is not ready is the sysadmin's (with_tasks): it can name
    an image or a part of the deployment."""
    budget = added.budget()

    def usd_per_month(server: listed.Shown) -> float | None:
        """What it costs, None when its machine type has no price."""
        if server.key == CONTROL:
            return added.together(budget, server.machine_type, use.disk_gib, {})
        cost = budget.cost({server.key: server.machine_type})
        return None if cost is None else float(cost)

    return [
        {
            # Its name in Google Cloud, which Remove and Keep it send (by_hand.py).
            "key": server.key,
            "name": server.name,
            "machine_type": server.machine_type,
            "room": server.room,
            "state": server.state,
            "in_use": len(held),
            "usd_per_month": usd_per_month(server),
        }
        for server, held in use.servers
    ]


def servers() -> dict[str, Any]:
    """Each server, how it stands, its room, what it costs and how many of its task sandboxes are in use. No task, title,
    repo or person."""
    return {"servers": _served(_read())}


def with_tasks(tasks: Any) -> dict[str, Any]:
    """The same, with why a server is not ready, the task in each task sandbox (`runs`), the first WAITING_LISTED of what
    waits for one, next to start first (`waiting`), and how many wait in all (`waiting_total`), counted as the page's
    tile counts it (slots.waits). tasks: the task service's client. It answers with the tasks whoever is asking may read.
    A run or a queued task it leaves out has a row with no task."""
    use = _read()
    ids = {slot.task_id for slot in use.held if slot.task_id} | {run.task_id for run in use.runs} | {*use.queued}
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

    queued = sorted((rows[task_id] for task_id in use.queued if task_id in rows), key=queue_order)
    line = [
        (turn.run_id, turn.task_id, turn.asked_at)
        if isinstance(turn, slots.WaitingRun)
        else (turn["id"], turn["id"], use.queued[turn["id"]])
        for turn in _next_first(use.runs, queued, owner_of, use.held)
    ]
    # A task the task service leaves out has no priority or owner to give it a turn by, so it comes last.
    unread = sorted((since, task_id) for task_id, since in use.queued.items() if task_id not in rows)
    line += [(task_id, task_id, since) for since, task_id in unread]
    return {
        "servers": [
            {
                **served,
                "why": server.why,
                "runs": [
                    {**row(slot.run_id, slot.task_id, slot.given_at), "base_check": is_base_checks(slot.run_id)}
                    for slot in held
                ],
            }
            for served, (server, held) in zip(_served(use), use.servers, strict=True)
        ],
        "waiting": [row(*waits) for waits in line[:WAITING_LISTED]],
        "waiting_total": len(line),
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
