# Created by the meta-harness in run t-95218a78cc79:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A goal's progress serves the goal's own tasks, the ones no issue's card shows, beside its issues."""

from collections.abc import Callable

import pytest

from meta_harness.planner import store

from . import document_reviews
from .test_lanes import Served, s  # noqa: F401
from .test_planner import OPERATOR, migrated, registry  # noqa: F401
from .test_planning import REPO, _feature, world  # noqa: F401

# Fixtures come from the files they are imported from, so a test's parameter shares their name.
# ruff: noqa: F811


def _served(client, goal: dict) -> dict:
    return client.get(f"/v1/goals/{goal['id']}/issues", headers=OPERATOR).json()


@pytest.mark.db
def test_a_document_goal_that_is_reviewing_serves_its_review_task_as_running(world):
    client, _, _, tasks = world
    goal = document_reviews.goal(client)
    review = document_reviews.task_of(tasks, goal)
    review["status"] = "running"

    served = _served(client, goal)

    [row] = served["own_tasks"]
    assert (row["task_id"], row["stage"], row["column"]) == (review["id"], "Review", "running")
    assert row["opens"] == {"kind": "task", "to": f"/tasks/{review['id']}", "task_id": review["id"]}
    assert served["issues"] == []


@pytest.mark.db
def test_a_goal_whose_planner_is_writing_its_plan_serves_its_planning_task(world):
    client, _, _, tasks = world
    goal = _feature(client)
    task = next(t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"])
    task["status"] = "running"

    [row] = _served(client, goal)["own_tasks"]

    assert (row["task_id"], row["stage"], row["column"]) == (task["id"], "Plan", "running")


def _given(s: Served, given: str, holds: str = "") -> None:
    """A run given these issues writes a plan, which is reviewed. The goal has a link for some of them."""
    s.run("run", given)
    s.review("its-review")
    for name in holds.split():
        s.holds(name)


def _split(s: Served) -> None:
    _given(s, "a", holds="a")
    s.approve("p q")
    s.split("a", "p q")


def _left_out(s: Served) -> None:
    _given(s, "a", holds="a")
    store.plan_leave_out(s.conn, s.goal, s.ref("a"), REPO)


def _taken_by_another_goal(s: Served) -> None:
    """The link the issue has is another goal's."""
    first = s.goal
    _given(s, "a")
    s.goal = s._goal()
    s.holds("a")
    s.goal = first


CARDS = ["its-review", "run"]


@pytest.mark.db
@pytest.mark.parametrize(
    ("story", "cards"),
    [
        pytest.param(lambda s: _given(s, ""), CARDS, id="given no issue"),
        pytest.param(lambda s: s.begins("run", "a"), CARDS, id="under way, its issue with no link yet"),
        pytest.param(lambda s: _given(s, "a"), CARDS, id="given an issue with no link yet"),
        pytest.param(lambda s: _given(s, "a b", holds="a"), CARDS, id="given two issues, one with no link yet"),
        pytest.param(lambda s: _given(s, "a b", holds="a b"), [], id="given issues the goal has"),
        pytest.param(_split, [], id="its issue was split"),
        pytest.param(_left_out, [], id="its issue was left out"),
        pytest.param(_taken_by_another_goal, CARDS, id="its issue is another goal's"),
    ],
)
def test_a_planning_run_has_a_card_only_until_the_goal_has_each_issue_it_was_given(
    s: Served,
    story: Callable[[Served], None],
    cards: list[str],
):
    """The card of an issue opens the run that plans it, so a card for the run beside it showed the same work twice. The
    review of its plan follows it. Every other task of the goal's own keeps its card."""
    s.task("run")
    s.task("its-review", ref="plan-review:g:1", kind="plan_review")
    s.task("replaced-review", ref="plan-review:g:1", kind="plan_review")
    s.task("fix-nobody-applied")
    s.task("document-review", ref="document-review:g:1", kind="document_review")
    story(s)

    found = sorted(row["task_id"] for row in s.board()["own_tasks"])

    assert found == sorted([*cards, "replaced-review", "fix-nobody-applied", "document-review"])
