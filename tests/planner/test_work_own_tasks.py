# Created by the meta-harness in run t-95218a78cc79:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A goal's progress serves the goal's own tasks, the ones no issue holds, beside its issues."""

import pytest

from . import document_reviews
from .test_planner import OPERATOR, migrated, registry  # noqa: F401
from .test_planning import _feature, world  # noqa: F401


def _served(client, goal: dict) -> dict:
    return client.get(f"/v1/goals/{goal['id']}/issues", headers=OPERATOR).json()


@pytest.mark.db
def test_a_document_goal_that_is_reviewing_serves_its_review_task_as_running(world):  # noqa: F811
    client, _, _, tasks = world
    goal = document_reviews.goal(client)
    review = document_reviews.task_of(tasks, goal)
    review["status"] = "running"

    served = _served(client, goal)

    [row] = served["own_tasks"]
    assert (row["task_id"], row["stage"], row["column"]) == (review["id"], "Review", "running")
    assert row["opens"] == {"kind": "task", "task_id": review["id"]}
    assert served["issues"] == []


@pytest.mark.db
def test_a_goal_whose_planner_is_writing_its_plan_serves_its_planning_task(world):  # noqa: F811
    client, _, _, tasks = world
    goal = _feature(client)
    task = next(t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"])
    task["status"] = "running"

    [row] = _served(client, goal)["own_tasks"]

    assert (row["task_id"], row["stage"], row["column"]) == (task["id"], "Plan", "running")
