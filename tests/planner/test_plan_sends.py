"""Each plan send answers the plan as it stands once the send is done: the same as a read of the plan made right
after it, though the goal changed while the send ran. The console shows that answer at once, with no second read
(`shows` in console/src/client.ts)."""

import asyncio

import pytest

from meta_harness import db
from meta_harness.planner import store, suggestions

from .test_plan_review import ORDER, _ends, _review
from .test_planner import OPERATOR, migrated, registry  # noqa: F401 - fixtures
from .test_planning import _feature, _planned, draft, world  # noqa: F401 - fixtures
from .test_suggestions import Assessor, _start, waiting  # noqa: F401 - fixtures

pytestmark = pytest.mark.db

RENAMED = "mh:renamed-meanwhile"
GAP = "How many exports a day the team expects is not known."


def _meanwhile(monkeypatch, events, goal_id: str, recorded: str) -> None:
    """Another person changes the goal's label while the send runs: as the send records `recorded`."""
    emit = events.emit

    def emitted(event_type: str, *args, **kwargs):
        if event_type == recorded:
            with db.connect(autocommit=True) as conn:
                store.update(conn, goal_id, label=RENAMED)
        return emit(event_type, *args, **kwargs)

    monkeypatch.setattr(events, "emit", emitted)


def _as_read_after(client, goal_id: str, answer) -> None:
    assert answer.status_code == 200, answer.text
    after = client.get(f"/v1/goals/{goal_id}/plan", headers=OPERATOR).json()
    assert after["label"] == RENAMED, "the change made meanwhile is the goal's now"
    assert answer.json() == after


def _with_gap(client, events, tasks) -> dict:
    """A goal in planning whose planning task ended with two tasks and an open question."""
    goal = _feature(client)
    task = next(t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"])
    for each in (draft("store"), draft("api")):
        events.emit("issue_drafted", each, task_id=task["id"])
    events.emit("plan_summarized", {"summary": "Store, then api.", "gaps": [GAP]}, task_id=task["id"])
    task["status"] = "closed"
    assert client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).json()["plan"]["gaps"] == [GAP]
    return goal


def test_saving_a_plan_answers_the_plan_as_read_after_it(world, monkeypatch):  # noqa: F811
    client, events, _, tasks = world
    goal = _with_gap(client, events, tasks)
    _meanwhile(monkeypatch, events, goal["id"], "plan_saved")

    saved = client.put(f"/v1/goals/{goal['id']}/plan", json={"drafts": [draft("store")]}, headers=OPERATOR)

    _as_read_after(client, goal["id"], saved)


def test_dismissing_a_gap_answers_the_plan_as_read_after_it(world, monkeypatch):  # noqa: F811
    client, events, _, tasks = world
    goal = _with_gap(client, events, tasks)
    _meanwhile(monkeypatch, events, goal["id"], "plan_gap_dismissed")

    dismissed = client.post(
        f"/v1/goals/{goal['id']}/plan/gaps/dismiss", json={"version": 1, "gap": GAP}, headers=OPERATOR
    )

    _as_read_after(client, goal["id"], dismissed)


def test_dismissing_a_review_finding_answers_the_plan_as_read_after_it(world, monkeypatch):  # noqa: F811
    client, events, _, tasks = world
    goal = _feature(client, autonomy="ask", adversarial_review=True)
    _planned(client, events, tasks, goal, [draft("store"), draft("api")])
    review = _review(client, tasks, events, goal)
    _ends(client, tasks, events, goal, review, {"verdict": "changes", "summary": "", "findings": [ORDER]})
    _meanwhile(monkeypatch, events, goal["id"], "plan_findings_settled")

    dismissed = client.post(f"/v1/goals/{goal['id']}/plan/review/findings/r1-1/dismiss", headers=OPERATOR)

    _as_read_after(client, goal["id"], dismissed)


def test_dismissing_the_planners_fix_answers_the_plan_as_read_after_it(world, monkeypatch, waiting):  # noqa: F811
    client, events, _, tasks = world
    goal = _with_gap(client, events, tasks)
    plan = client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).json()["plan"]
    task = _start(goal, plan, tasks, events, Assessor([{"gap": GAP, "change": "Plan for 100 a day."}]))
    for each in (draft("store"), draft("api", ("store",))):
        events.emit("issue_drafted", each, task_id=task["id"])
    events.emit("plan_summarized", {"summary": "Store, then api.", "gaps": []}, task_id=task["id"])
    task["status"] = "closed"
    assert asyncio.run(suggestions.collect(goal, tasks, events))["status"] == "open"
    _meanwhile(monkeypatch, events, goal["id"], "plan_fix_dismissed")

    dismissed = client.post(f"/v1/goals/{goal['id']}/suggestion/dismiss", headers=OPERATOR)

    _as_read_after(client, goal["id"], dismissed)
