# Created by the meta-harness in run t-c74b0c748e22:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The sweep records the issues a blocked task still waits for (planner/sweep.py `_release_unblocked`)."""

import pytest

from .test_planner import REPO, _goal, _label, _number, _sweep, api, migrated, parts, registry  # noqa: F401

pytestmark = pytest.mark.db


def _blocked_on_two(api, parts):  # noqa: F811 - the fixtures
    events, tracker, tasks = parts
    label = _label()
    goal = _goal(api, label)
    n = _number()
    first = tracker.add(REPO, n, labels=[label])
    second = tracker.add(REPO, n + 1, labels=[label])
    third = tracker.add(REPO, n + 2, body=f"Depends on: #{n}, #{n + 1}", labels=[label])
    _sweep(api, goal)
    task = next(t for t in tasks.tasks.values() if t["external_ref"] == third)
    assert task["status"] == "blocked"
    return goal, tracker, task, first, second


async def test_a_closed_dependency_leaves_waits_on_and_the_task_stays_blocked(api, parts):  # noqa: F811
    goal, tracker, task, first, second = _blocked_on_two(api, parts)
    assert task.get("waits_on") is None
    tracker.issues[first].state = "closed"
    _sweep(api, goal)
    assert task["waits_on"] == [second]
    assert task["status"] == "blocked"


async def test_the_last_dependency_closing_queues_the_task(api, parts):  # noqa: F811
    goal, tracker, task, first, second = _blocked_on_two(api, parts)
    tracker.issues[first].state = "closed"
    _sweep(api, goal)
    tracker.issues[second].state = "closed"
    _sweep(api, goal)
    assert task["status"] == "queued"


async def test_waits_on_is_written_only_when_it_changed(api, parts):  # noqa: F811
    goal, tracker, task, first, second = _blocked_on_two(api, parts)
    _, _, tasks = parts
    writes = []
    original = tasks.set_waits_on
    tasks.set_waits_on = lambda task_id, refs: writes.append(refs) or original(task_id, refs)
    _sweep(api, goal)
    assert writes == [], "nothing closed"
    tracker.issues[first].state = "closed"
    _sweep(api, goal)
    _sweep(api, goal)
    assert writes == [[second]]
