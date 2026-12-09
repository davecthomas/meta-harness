# Created by the meta-harness in run t-916694509d50:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A goal that continues an earlier one: the link to it, and the record of it that its planning run reads.

A goal made from New goal with `follows` set (GoalIn) records the goal it continues in `from_goal`, as a goal
started from a next step does (next_steps.py). Its page links back, and its planning task is told what the
earlier goal was, what it merged and how it ended (config/prompts/plan-goal-continues.txt), so the new goal
builds on that work and does not repeat it.
"""

from typing import Any

from meta_harness import db, prompts
from meta_harness.planner import store

# How much of the earlier goal's statement the planning run is given.
STATEMENT_CHARS = 1500
# How many of its merged pull requests are listed.
MAX_PULL_REQUESTS = 30


def merged(tasks: Any, goal_id: str) -> list[str]:
    """The pull requests the goal's tasks merged. The Task API closes a task only when its pull request merges."""
    found = [t["pr_url"] for t in tasks.list(None, goal_id, None) if t.get("pr_url") and t.get("status") == "closed"]
    return list(dict.fromkeys(found))[:MAX_PULL_REQUESTS]


def record(goal: dict, tasks: Any) -> str:
    """The earlier goal's record: how it ended, and the pull requests it merged."""
    urls = merged(tasks, goal["id"])
    lines = [f"Outcome: the goal is {goal['status']}."]
    lines.append("Merged pull requests:" if urls else "It merged no pull requests.")
    lines.extend(f"- {url}" for url in urls)
    return "\n".join(lines)


def record_link(goal_id: str, from_goal: str) -> None:
    """Record that a goal continues another, with no next step behind it."""
    with db.session(autocommit=True) as conn, conn.transaction():
        conn.execute("UPDATE planner.goal SET from_goal = %s WHERE id = %s", (from_goal, goal_id))


def block(goal: dict, tasks: Any) -> prompts.Prompt | None:
    """The planning prompt's part about the goal this one continues, or None when it continues none or the
    earlier goal can no longer be read."""
    with db.session(autocommit=True) as conn:
        row = conn.execute("SELECT from_goal FROM planner.goal WHERE id = %s", (goal["id"],)).fetchone()
        if not row or not row[0]:
            return None
        try:
            earlier = store.get(conn, row[0])
        except store.NotFound:
            return None
    return prompts.render(
        "plan-goal-continues",
        title=earlier.get("title") or earlier["statement"][:80],
        statement=earlier["statement"][:STATEMENT_CHARS],
        record=record(earlier, tasks),
    )
