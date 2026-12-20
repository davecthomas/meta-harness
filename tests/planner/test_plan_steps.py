# Created by the meta-harness in run t-d6e287836f92:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A goal's plan before its Plan stage: its stages up to its stop, each with where it stands (plan_steps.py)."""

import pytest

from . import document_reviews
from .document_reviews import OPERATOR
from .test_planner import migrated, registry  # noqa: F401
from .test_planning import world  # noqa: F401


def _plan(client, goal: dict) -> dict:
    return client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).json()


@pytest.mark.db
def test_a_reviewing_document_goal_serves_its_stages_up_to_its_stop(world):  # noqa: F811
    client, *_ = world
    goal = document_reviews.goal(client, stop="improve")

    served = _plan(client, goal)

    assert served["plan"] is None
    steps = served["decision"]["steps"]
    assert [(s["stage"], s["state"], s["stop"]) for s in steps] == [
        ("review", "working", False),
        ("improve", "next", True),
        ("plan", "not_reached", False),
        ("build", "not_reached", False),
    ]
    assert "Review is under way" in served["decision"]["says"]
    assert "stops after Improve" in served["decision"]["says"]


@pytest.mark.db
def test_a_goal_from_issues_with_no_plan_still_has_no_plan(world, real_plans):  # noqa: F811
    client, *_ = world
    made = client.post(
        "/v1/goals",
        json={"statement": "Fix bugs", "repos": [document_reviews.REPO], "label": "bug-x"},
        headers=OPERATOR,
    )
    served = _plan(client, made.json())
    assert served["decision"]["says"] == "This goal has no plan."
    assert "steps" not in served["decision"]
