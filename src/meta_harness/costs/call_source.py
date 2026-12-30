"""What Muxxy's own model calls cost, harvested from the rows they leave.

Every call a Muxxy service makes to a model goes through ai.py, and spend.py saves a row for each try of it that was
sent, whatever became of it: `planner.model_spend`. This source counts each row once, and is the only one that counts
those calls: a rewrite made inside another call, an answer the feature rejected and a try that failed are each a row.
A run's calls and the router's classifier leave no row, and are counted from their events (model_source.py).

It counts the calls saved since `counted_from`. One saved before it is counted from its event (model_source.py) or its
line in the HTTP Gateway's cost file (gateway_source.py).
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

from meta_harness import goal_repos, spend
from meta_harness.costs import activity, model_source, store
from meta_harness.costs.store import Cost
from meta_harness.run_service import writing

# The harvest of the rows into the daily table, and its own harvest into the hourly one.
SOURCE = "calls"
HOURS = "call_hours"
PAGE = 2000
# How long a planner has run before it sets when the count from the rows begins. By then no copy of the code before it
# makes a call or harvests: a deploy replaces every service, and goes back to the commit before when it fails, in less.
SETTLED = timedelta(hours=1)
# How far ahead it sets that moment: longer than a harvest takes, so none that began with no moment set reads past it.
AHEAD = timedelta(minutes=10)
# Each purpose's kind on the Costs page (ai.py), for a call that names no event.
KINDS = {
    "talk": "talk",
    "speech": "talk",
    # Agent Chat's two jobs. No service makes these calls now, and what they cost still counts.
    "chatroom": "chatroom",
    "decision": "chatroom",
    "clean_up": "writing",
    "writing": "writing",
    "plan": "planning",
    "plan_review": "planning",
    "size": "planning",
    "write": "planning",
    "lessons": "planning",
    "embed": "planning",
    "similar_goals": "planning",
    "talk_find": "talk",
    "report": "narratives",
    "narratives": "narratives",
    "pr_review": "review",
    "health_issue": "health",
    "health_check": "health",
}


def counted_from(conn: psycopg.Connection, settled: bool) -> datetime | None:
    """When the count from the rows begins, or None while that is not set. settled: whether this planner has run for
    SETTLED, so it sets the moment unless one is set. It is set once, so every harvest counts by the same one."""
    if settled:
        conn.execute("INSERT INTO costs.calls_counted_from (at) VALUES (now() + %s) ON CONFLICT DO NOTHING", (AHEAD,))
    row = conn.execute("SELECT at FROM costs.calls_counted_from").fetchone()
    return row[0] if row else None


def what(tried: spend.Try) -> tuple[str, str]:
    """The call's kind of cost and its activity: its event's, or its purpose's when it names none. A rewrite is a
    writing cost whatever event it was made inside, since the event is for the call whose answer it cleans."""
    if tried.event in activity.OF_EVENT and tried.purpose != writing.SPEND:
        return model_source.kind_of_event(tried.event), activity.OF_EVENT[tried.event]
    return KINDS.get(tried.purpose, tried.purpose), activity.of_workflow(tried.purpose)


def cost_of(
    row: spend.Saved, task: Callable[[str], dict[str, Any] | None], goal: Callable[[str], dict[str, Any] | None]
) -> Cost:
    """The row as a cost. The repo and the user are its task's or its goal's, as for a run's cost, and the call's own
    repo and payer when it is of neither. task, goal: read one by its id, or None when it is gone."""
    tried = row.tried
    spec = task(tried.task_id) or {}
    goal_id = tried.goal_id or str(spec.get("goal_id") or "")
    owner = goal(goal_id) or {}
    engine, model = model_source.model_of(tried.call.served_by or tried.model)
    kind, did = what(tried)
    return Cost(
        day=row.at.astimezone(UTC).date(),
        at=row.at,
        source=model_source.SOURCE,
        item=kind,
        activity=did,
        usd=tried.usd,
        goal_id=goal_id,
        task_id=tried.task_id,
        repo=model_source.code_host_repo(
            spec.get("repo") or goal_repos.item_repo(owner.get("repos") or []) or tried.repo
        ),
        model=model,
        engine=engine,
        operator=owner.get("created_by") or spec.get("caller") or tried.payer or "",
    )


def harvest(
    conn: psycopg.Connection,
    since: datetime | None,
    task: Callable[[str], dict[str, Any] | None],
    goal: Callable[[str], dict[str, Any] | None],
    hourly: bool = False,
) -> int:
    """Harvest every row saved since the last harvest. conn: one that reads as the deployment (spend.saved). since:
    `counted_from`. hourly: into the hourly table, as the HOURS harvest. Returns how many rows were counted."""
    if since is None:
        return 0
    name, counted = (HOURS if hourly else SOURCE), 0
    with conn.transaction():
        store.lock(conn, name)
        # Reading starts a margin below the last harvest's end, since a row can commit after one with a higher id, and
        # a row already counted is skipped.
        after = max(0, store.position(conn, name) - store.MARGIN)
        while rows := spend.saved(conn, since, after, PAGE):
            fresh = store.claim(conn, name, [(f"call:{row.id}", row.id) for row in rows])
            found = [cost_of(row, task, goal) for row in rows if f"call:{row.id}" in fresh]
            after = rows[-1].id
            store.add(conn, name, [cost for cost in found if cost.usd], after, hourly=hourly)
            counted += len(found)
    return counted
