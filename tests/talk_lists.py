"""The goal list and the task list over rows a test holds, as the services order and narrow them, for a test of a
conversation's tools with no database. The lists' own tests, and tests/planner/test_talk_questions.py, use the real
ones."""

from collections.abc import Callable
from typing import Any

from meta_harness import shown

SMOKE = "smoke"


def goal_page(goals: list[dict]) -> Callable[..., dict]:
    """What `goals_page` in planner/service.py answers with these goals."""
    by = {"started": lambda goal: goal.get("started_at") or goal.get("created_at") or "",
          "created": lambda goal: goal.get("created_at") or ""}  # fmt: skip

    def page(
        *, limit: int, sort: str, descending: bool, statuses: list[str] | None = None,
        of_type: str = "", ids: list[str] | None = None, started: bool = False,
    ) -> dict:  # fmt: skip
        fits = [
            dict(goal)
            for goal in goals
            if (not statuses or goal["status"] in statuses)
            and (not of_type or goal.get("type") == of_type)
            and (ids is None or goal["id"] in ids)
            and (not started or goal.get("started_at"))
        ]
        fits.sort(key=by[sort], reverse=descending)
        return {"goals": fits[:limit], "total": len(fits)}

    return page


def newest_tasks(rows: list[dict], limit: int, goal_id: str | None = None, stage: str | None = None) -> dict[str, Any]:
    """What `TaskClient.newest` answers with these tasks."""
    fits = [
        dict(row)
        for row in rows
        if row.get("task_type") != SMOKE and goal_id in (None, row.get("goal_id")) and stage in (None, shown.stage(row))
    ]
    fits.sort(key=lambda row: row.get("status_changed_at") or "", reverse=True)
    return {"tasks": fits[:limit], "total": len(fits)}
