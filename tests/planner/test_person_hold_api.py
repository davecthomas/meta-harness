# Created by the meta-harness in run t-91252669fd45:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Plan again on one issue: one held for a step only a person can take, and one that nothing moves
(planner/person_hold_api.py, planner/plan_issue_again.py)."""

import asyncio

import pytest

from meta_harness import db
from meta_harness.planner import planning, store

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


# What can be recorded on an issue that nothing moves (planner/stuck.py): why no plan or task of the goal has it.
STILL = {
    "a hold for a plan that no intake makes": {"held_reason": "it joined after the plan", "held_kind": "after_plan"},
    "a hold Muxxy could not lift": {"held_reason": "too large", "held_kind": "size", "planned_at": "2026-12-31"},
    "a plan's decision that gave it no task": {"planned_at": "2026-12-31"},
    "a reason it was refused for": {"refused_reason": "the issue has no acceptance checks"},
}


def _stuck(client, parts, monkeypatch, **recorded) -> tuple[dict, str]:
    """A watching goal with an issue that nothing moves, and what is recorded on it."""
    _, tracker, _ = parts

    async def fails(*args, **more):
        raise planning.PlanError("no model answered")

    with monkeypatch.context() as failing:
        failing.setattr(planning, "start", fails)
        goal = _made(client, label := _label())
        ref = _joins(client, tracker, label)
    fields = {"held_reason": None, "held_kind": None, "still_since": "2026-12-31", **recorded}
    with db.session(autocommit=True) as conn:
        conn.execute(
            f"UPDATE planner.issue_link SET {', '.join(f'{name} = %s' for name in fields)} WHERE ref = %s",
            (*fields.values(), ref),
        )
    return goal, ref


@pytest.mark.parametrize("recorded", STILL.values(), ids=STILL)
def test_plan_again_on_an_issue_nothing_moves_starts_an_intake_that_plans_it(client, parts, monkeypatch, recorded):
    events, _, tasks = parts
    goal, ref = _stuck(client, parts, monkeypatch, **recorded)
    assert _planning(tasks, goal) == []
    before = _released(events)

    again = client.post(_url(goal, ref), headers=OPERATOR)

    assert (again.status_code, again.json().get("lifted")) == (200, True), again.text
    [run] = _planning(tasks, goal)
    assert f"## {ref} " in run["description"]
    assert db_goal_intake(goal) and _link(ref)["refused_reason"] is None
    assert _released(events)[len(before) :] == ([ref] if "held_kind" in recorded else []), "a hold's end is told once"


def test_plan_again_on_an_issue_whose_task_was_canceled_plans_it_and_leaves_the_task(client, parts, monkeypatch):
    _, _, tasks = parts
    goal, ref = _stuck(client, parts, monkeypatch, planned_at="2026-12-31")
    task = tasks.create(goal_id=goal["id"], task_type="bug", external_ref=ref, description="Do it.")
    tasks.tasks[task["id"]]["status"] = "canceled"
    with db.session(autocommit=True) as conn:
        conn.execute("UPDATE planner.issue_link SET task_id = %s WHERE ref = %s", (task["id"], ref))

    again = client.post(_url(goal, ref), headers=OPERATOR)

    assert (again.status_code, again.json().get("lifted")) == (200, True), again.text
    [run] = _planning(tasks, goal)
    assert f"## {ref} " in run["description"] and _link(ref)["task_id"] is None


def _released(events) -> list[str]:
    """The issues whose hold was said to be over, in order."""
    return [body["ref"] for kind, body in events.events if kind == "issue_released"]


@pytest.mark.parametrize("recorded", STILL.values(), ids=STILL)
def test_plan_again_whose_run_cannot_start_leaves_the_issue_as_it_was_and_says_why(
    client, parts, monkeypatch, recorded
):
    goal, ref = _stuck(client, parts, monkeypatch, **recorded)
    before, released = _link(ref), _released(parts[0])

    async def fails(*args, **more):
        raise planning.PlanError("no model answered")

    monkeypatch.setattr(planning, "start", fails)
    again = client.post(_url(goal, ref), headers=OPERATOR)

    assert (again.status_code, again.json()["lifted"]) == (200, False), again.text
    assert "no model answered" in " ".join(again.json()["said"])
    assert _link(ref) == before, "its reason and its button stay"
    assert _released(parts[0]) == released, "no hold is said to be over"


def test_plan_again_on_an_issue_with_no_known_repo_says_to_name_it(client, parts, monkeypatch):
    """Its link has a stand-in repo, which a planning run would work in."""
    _, _, tasks = parts
    goal, ref = _stuck(client, parts, monkeypatch, held_reason="no repo", held_kind=store.NO_REPO)

    refused = client.post(_url(goal, ref), headers=OPERATOR)

    assert refused.status_code == 409 and "Name the repo in the issue" in refused.text
    assert _held(ref) == store.NO_REPO and _planning(tasks, goal) == []


def db_goal_intake(goal: dict) -> bool:
    with db.session(autocommit=True) as conn:
        return bool(store.get(conn, goal["id"]).get("intake_at"))


def _held(ref: str) -> str | None:
    with db.session(autocommit=True) as conn:
        found = store.link(conn, ref)
    return found["held_kind"] if found else None
