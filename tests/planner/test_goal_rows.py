"""A goal's row is built in one place (planner/service.py `rows`): the goal list and a goal's own read serve the
same row, so a page that reads one goal can put its row into every list that holds the goal
(docs/technical-design.md, "Console rules", Updates)."""

import pytest

from meta_harness.planner import cost_facts

from .test_goal_budget import _goal, _spend, world  # noqa: F401 - fixtures
from .test_planner import OPERATOR, _label, migrated, registry  # noqa: F401 - fixtures
from .test_watch import _made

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


def test_a_watching_goals_list_row_never_takes_away_what_its_own_read_says_it_holds(world):  # noqa: F811
    """The console puts a goal's row over its page's read, key by key. What only the page serves was once inside the
    row's own `watch`, so opening the Goals list made the page say the goal had taken in no issues."""
    client, events, *_ = world
    goal = _made(client, _label())
    _same_row(client, goal["id"], "a goal that watches a label")
    page = {**_alone(client, goal["id"]), **_listed(client, goal["id"])}
    assert page["took_in"] == {"last": None, "held": 0, "unread": False}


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


# What says when a read was made: two reads a moment apart differ there, whatever the goal.
MOMENT = ("running_as_of", "running_seconds")


def _same_as_its_read(client, goal_id: str, answer, what: str) -> None:
    """A send's answer holds every field the goal's own read serves, with the same value: the console puts it
    into every list that holds the goal (`row` in console/src/client.ts)."""
    assert answer.status_code == 200, f"{what}: {answer.text}"
    sent, alone = answer.json(), _alone(client, goal_id)
    assert set(alone) - set(sent) == set(), f"{what}: the answer lacks what the goal's own read serves"
    assert {key: sent[key] for key in alone if key not in MOMENT} == {
        key: value for key, value in alone.items() if key not in MOMENT
    }, what


def test_each_send_that_changes_a_goal_answers_the_goals_own_read(world):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client, tracker)
    _spend(events, tasks, goal, "3.00", status="running")
    path = f"/v1/goals/{goal['id']}"

    _same_as_its_read(client, goal["id"], client.patch(path, json={"max_usd": "12"}, headers=OPERATOR), "a budget")
    accepted = client.post(f"{path}/enrich/accept", json={"statement": "Fix things well."}, headers=OPERATOR)
    _same_as_its_read(client, goal["id"], accepted, "an accepted statement")
    turned = client.put(f"{path}/plan/review-setting", json={"on": True}, headers=OPERATOR)
    _same_as_its_read(client, goal["id"], turned, "the plan review turned on")
    asked = client.post(f"{path}/changes", json={"text": "Also export to CSV."}, headers=OPERATOR)
    _same_as_its_read(client, goal["id"], asked, "a described change")


def test_turning_a_goals_watch_off_answers_the_goals_own_read(world):  # noqa: F811
    client, *_ = world
    goal = _made(client, _label())

    off = client.post(f"/v1/goals/{goal['id']}/watch", json={"on": False}, headers=OPERATOR)

    _same_as_its_read(client, goal["id"], off, "a watch turned off")
    again = client.post(f"/v1/goals/{goal['id']}/watch", json={"on": False}, headers=OPERATOR)
    _same_as_its_read(client, goal["id"], again, "a watch that was off already")


def test_the_goal_list_serves_active_at_on_each_open_goal(world):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client, tracker)
    row = _listed(client, goal["id"])
    assert row["active_at"] >= row["updated_at"]
