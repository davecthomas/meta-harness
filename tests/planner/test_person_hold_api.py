# Created by the meta-harness in run t-91252669fd45:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Plan again on one issue held for a step only a person can take (planner/person_hold_api.py)."""

import asyncio

import pytest

from meta_harness import db
from meta_harness.planner import actions, store

from .test_intake import CHECKS, _approve, _ends, _joins, _made, _planning, _turn_of_plan  # noqa: F401
from .test_intake import client, parts, budgets_stop, yolo_offered  # noqa: F401
from .test_label_watch import _link
from .test_planner import OPERATOR, _label, migrated, registry  # noqa: F401
from .test_planning import _labeled, _plan, planned, untracked  # noqa: F401

# Fixtures come from the files they are imported from, so a test's parameter shares their name.
# ruff: noqa: F811
pytestmark = pytest.mark.db
REASON_FOR_PERSON = "Needs a person: grant the GitHub App the code scanning permission. Where: github_app"


def _url(goal: dict, ref: str) -> str:
    return f"/v1/goals/{goal['id']}/issues/{ref.replace('#', '%23')}/plan-again"


def test_the_card_of_a_person_held_issue_offers_plan_again_beside_done():
    assert "plan_again_issue" in actions.LIFT_BUTTONS["do_step"]
    assert "step_done" in actions.LIFT_BUTTONS["do_step"]


def test_plan_again_on_a_person_held_issue_lifts_its_hold_and_sends_the_goal_back_to_planning(planned):
    client, events, github, tasks, _ = planned
    goal, (grant, other) = _labeled(client, github, ["Grant the permission", "Fix the footer"])
    _plan(
        client,
        events,
        tasks,
        goal,
        [
            ("issue_planned", {"ref": grant, "decision": "leave_out", "reason": REASON_FOR_PERSON}),
            ("issue_planned", {"ref": other, "decision": "keep", "reason": "Ready."}),
        ],
    )
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    assert _held(grant) == "person"

    again = client.post(_url(goal, grant), headers=OPERATOR)

    assert again.status_code == 200, again.text
    assert again.json()["lifted"] is True
    assert _held(grant) is None
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["status"] == "planning"
    [run] = [
        t
        for t in tasks.tasks.values()
        if t.get("goal_id") == goal["id"] and t["task_type"] == "plan" and t["status"] == "queued"
    ]
    assert f"## {grant} " in run["description"] and f"## {other} " not in run["description"]


@pytest.mark.overlapping
def test_an_approval_answers_once_its_tasks_are_made_so_plan_again_plans_only_the_held_issue(planned, monkeypatch):
    """The approval used to answer before the sweep that made its tasks, and a Plan again pressed in that moment
    planned the issue the plan kept a second time. Here no work behind a request ends before the next request
    (`overlapping`), and the old sweep behind the approval never runs."""
    from meta_harness import passes

    client, events, github, tasks, _ = planned
    goal, (grant, other) = _labeled(client, github, ["Grant the permission", "Fix the footer"])
    _plan(
        client,
        events,
        tasks,
        goal,
        [
            ("issue_planned", {"ref": grant, "decision": "leave_out", "reason": REASON_FOR_PERSON}),
            ("issue_planned", {"ref": other, "decision": "keep", "reason": "Ready."}),
        ],
    )
    started = passes.once

    def never(name, work, everywhere=False):
        if name == "start of a goal":
            work.close()
            return started(name, asyncio.sleep(0))
        return started(name, work, everywhere=everywhere)

    monkeypatch.setattr(passes, "once", never)
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    assert any(t.get("external_ref") == other for t in tasks.tasks.values()), "the approval made its task"

    assert client.post(_url(goal, grant), headers=OPERATOR).status_code == 200

    [run] = [
        t
        for t in tasks.tasks.values()
        if t.get("goal_id") == goal["id"] and t["task_type"] == "plan" and t["status"] == "queued"
    ]
    assert f"## {grant} " in run["description"] and f"## {other} " not in run["description"]


def test_a_goal_that_stops_after_its_plan_planned_again_is_given_the_issues_its_plan_kept_to_revise(planned):
    client, events, github, tasks, _ = planned
    goal, (header, footer) = _labeled(client, github, ["Fix the header", "Fix the footer"], stops_after="plan")
    _plan(
        client,
        events,
        tasks,
        goal,
        [
            ("issue_planned", {"ref": header, "decision": "keep", "reason": "Ready."}),
            ("issue_planned", {"ref": footer, "decision": "keep", "reason": "Ready."}),
        ],
    )
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200

    again = client.post(f"/v1/goals/{goal['id']}/replan", json={"note": "Leave the footer out."}, headers=OPERATOR)

    assert again.status_code == 202, again.text
    runs = [t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"] and t["task_type"] == "plan"]
    newest = max(runs, key=lambda t: t["external_ref"])
    # A paused plan-only goal has no tasks: what its plan kept is still the plan's to change.
    assert f"## {footer} " in newest["description"], "the revision is given the issue it is asked to leave out"


def test_plan_again_on_an_issue_that_is_not_held_for_a_person_is_refused(planned):
    client, events, github, tasks, _ = planned
    goal, (grant, other) = _labeled(client, github, ["Grant the permission", "Fix the footer"])
    _plan(
        client,
        events,
        tasks,
        goal,
        [
            ("issue_planned", {"ref": grant, "decision": "leave_out", "reason": REASON_FOR_PERSON}),
            ("issue_planned", {"ref": other, "decision": "keep", "reason": "Ready."}),
        ],
    )
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200

    refused = client.post(_url(goal, other), headers=OPERATOR)

    assert refused.status_code == 409, refused.text
    assert _held(grant) == "person", "the other issue's hold stays"
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["status"] == "active"
    unknown = client.post(_url(goal, "github:o/r#999999"), headers=OPERATOR)
    assert unknown.status_code == 409


def test_plan_again_on_a_closed_goal_is_refused(planned):
    client, events, github, tasks, _ = planned
    goal, (grant,) = _labeled(client, github, ["Grant the permission"])
    _plan(
        client,
        events,
        tasks,
        goal,
        [("issue_planned", {"ref": grant, "decision": "leave_out", "reason": REASON_FOR_PERSON})],
    )
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    assert client.post(f"/v1/goals/{goal['id']}/cancel", headers=OPERATOR).status_code == 200

    refused = client.post(_url(goal, grant), headers=OPERATOR)

    assert refused.status_code == 409, refused.text
    assert _held(grant) == "person"


def test_plan_again_on_a_watching_goal_lifts_the_hold_and_runs_its_intake_again(client, parts):
    events, tracker, tasks = parts
    label = _label()
    goal = _made(client, label)
    ref = _joins(client, tracker, label)
    [run] = _planning(tasks, goal)
    _ends(events, run, [("issue_planned", {"ref": ref, "decision": "leave_out", "reason": REASON_FOR_PERSON})])
    _turn_of_plan(client, goal)
    _approve(client, goal)
    assert _link(ref)["held_kind"] == "person"
    assert len(_planning(tasks, goal)) == 1

    again = client.post(_url(goal, ref), headers=OPERATOR)

    assert again.status_code == 200, again.text
    assert _link(ref)["held_kind"] is None
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["status"] == "active"
    assert db_goal_intake(goal), "its intake is open again"


def db_goal_intake(goal: dict) -> bool:
    with db.session(autocommit=True) as conn:
        return bool(store.get(conn, goal["id"]).get("intake_at"))


def _held(ref: str) -> str | None:
    with db.session(autocommit=True) as conn:
        found = store.link(conn, ref)
    return found["held_kind"] if found else None
