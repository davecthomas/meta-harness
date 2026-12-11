"""A goal's row is built in one place (planner/service.py `rows`): the goal list and a goal's own read serve the
same row, so a page that reads one goal can put its row into every list that holds the goal
(docs/technical-design.md, "Console rules", Updates)."""

import pytest

from meta_harness.planner import cost_facts

from .test_goal_budget import _goal, _spend, world  # noqa: F401 - fixtures
from .test_planner import OPERATOR, migrated, registry  # noqa: F401 - fixtures

pytestmark = pytest.mark.db


def _listed(client, goal_id: str) -> dict:
    found = client.get("/v1/goals", params={"limit": 1000}, headers=OPERATOR).json()["goals"]
    [row] = [goal for goal in found if goal["id"] == goal_id]
    return row


def _alone(client, goal_id: str) -> dict:
    return client.get(f"/v1/goals/{goal_id}", headers=OPERATOR).json()


def _same_row(client, goal_id: str, what: str) -> None:
    """The goal's own read holds every field of its row in the list, with the same value."""
    listed, alone = _listed(client, goal_id), _alone(client, goal_id)
    assert set(listed) - set(alone) == set(), f"{what}: the list holds what the goal's own read lacks"
    assert {key: alone[key] for key in listed} == listed, what


def test_the_list_and_the_goals_own_read_serve_the_same_row(world):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client, tracker)
    _same_row(client, goal["id"], "an active goal whose tasks wait")

    _spend(events, tasks, goal, "3.00", status="running")
    _same_row(client, goal["id"], "a goal with a task at work and money spent")

    _spend(events, tasks, goal, "9.00", status="failed")
    _same_row(client, goal["id"], "a goal past its budget with a failed task")

    paused = client.post(f"/v1/goals/{goal['id']}/pause", headers=OPERATOR)
    assert paused.status_code == 200, paused.text
    _same_row(client, goal["id"], "a paused goal")

    canceled = client.post(f"/v1/goals/{goal['id']}/cancel", headers=OPERATOR)
    assert canceled.status_code == 200, canceled.text
    _same_row(client, goal["id"], "a canceled goal")


def test_a_goal_read_alone_reads_its_own_open_tasks_and_the_list_reads_them_once_for_all(world, monkeypatch):  # noqa: F811
    client, _, tracker, _ = world
    goal = _goal(client, tracker)
    _goal(client, tracker)
    asked: list[str | None] = []
    every_task = cost_facts.every_task

    def counted(tasks, goal_id=None, statuses=None):
        # The goal costs' own read of every task (no statuses) is not a read of the open tasks.
        if statuses is not None:
            asked.append(goal_id)
        return every_task(tasks, goal_id, statuses)

    monkeypatch.setattr(cost_facts, "every_task", counted)
    _listed(client, goal["id"])
    assert asked.count(None) == 1 and goal["id"] not in asked, "the list reads every goal's open tasks in one read"
    asked.clear()
    _alone(client, goal["id"])
    assert None not in asked, "one goal's read asked for every goal's tasks"
