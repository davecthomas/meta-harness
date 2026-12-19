"""A spec goal's document review, driven as its run would: for the tests of what comes before and after it."""

from typing import Any

from meta_harness.planner import document_review

from .test_planner import OPERATOR

CLEAN: dict[str, Any] = {"verdict": "clean", "summary": "Nothing blocks.", "findings": []}


def task_of(tasks: Any, goal: dict) -> dict:
    """The goal's document review that has not ended."""
    return next(
        t
        for t in tasks.tasks.values()
        if t.get("goal_id") == goal["id"] and document_review.is_review(t) and t["status"] in ("queued", "running")
    )


def turn(client: Any) -> None:
    """The planner's pass: every reviewing goal's turn, then every planning goal's, as the pass runs them."""
    client.portal.call(client.app.state.reviews_turn)
    client.portal.call(client.app.state.plans_turn)


def ends(client: Any, events: Any, tasks: Any, goal: dict, review: dict | None = None, status: str = "closed") -> dict:
    """The goal's document review ends having recorded this (clean when left out), and the planner's pass reads it.
    Returns the goal as its page then reads it."""
    task = task_of(tasks, goal)
    events.emit("review_submitted", review if review is not None else CLEAN, task_id=task["id"])
    task["status"] = status
    turn(client)
    return client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()


def passed(client: Any, events: Any, tasks: Any, goal: dict) -> dict:
    """A spec goal reviews its document first (goal_types.SPEC): its review finds nothing that blocks, and the goal
    goes on to its plan, whose first planning run starts."""
    moved = ends(client, events, tasks, goal)
    assert moved["status"] == "planning", moved["status"]
    return moved
