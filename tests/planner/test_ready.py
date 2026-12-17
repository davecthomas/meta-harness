"""Issues in another status than their project asks for (planner/ready.py). A goal asks its owner about those
issues and no others, and only when it has some. The issue builder moves each issue Muxxy creates for a goal to that
status (tests/planner/test_issue_builder.py)."""

import dataclasses
from collections.abc import Callable

import pytest

from meta_harness.planner import filings, ready, splits
from meta_harness.trackers import TrackerError
from meta_harness.trackers.base import MOVED, Ready
from meta_harness.planner.sweep import issues_done

from .test_planner import OPERATOR, migrated, registry  # noqa: F401
from .test_planning import _feature, _labeled, _planned, draft, planned, untracked, world  # noqa: F401

READY = "Ready for Development"


@pytest.fixture
def make(planned) -> Callable:  # noqa: F811
    """Makes a goal over an issue for each title, planned as Muxxy plans it. One whose title starts with Draft is
    in Draft, and waits."""
    return _making(planned)


@pytest.fixture
def make_running(untracked) -> Callable:  # noqa: F811
    """make, for a goal whose plan was approved as it is (conftest.plans_approved_as_is)."""
    return _making(untracked)


def _making(made) -> Callable:
    client, _, github, _, _ = made
    listing, reading = github.list_open, github.read

    def marked(issue):
        if issue.title.startswith("Draft"):
            return dataclasses.replace(issue, status="Draft", awaits_status=READY)
        return dataclasses.replace(issue, status=READY, awaits_status="")

    async def list_open(repo, label):
        return [marked(issue) for issue in await listing(repo, label)]

    async def read(ref):
        return marked(await reading(ref))

    github.list_open, github.read = list_open, read
    return lambda titles, **fields: _labeled(client, github, titles, **fields)


def _asked(client, goal: dict) -> list[dict]:
    needs = client.get("/v1/needs", headers=OPERATOR).json()["needs"]
    return [n for n in needs if n["goal_id"] == goal["id"] and n["action"] == "choose_issues"]


def _plan_tasks(tasks, goal: dict) -> list[dict]:
    return [t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"] and t["task_type"] == "plan"]


def _choose(client, goal: dict, **choice: list[str]):
    return client.post(f"/v1/goals/{goal['id']}/issues/statuses", json=choice, headers=OPERATOR)


def test_a_goal_whose_issues_are_all_ready_asks_nothing_and_is_planned_at_once(planned, make):  # noqa: F811
    client, _, _, tasks, _ = planned
    goal, _ = make(["One", "Two"])
    assert _asked(client, goal) == []
    assert len(_plan_tasks(tasks, goal)) == 1


def test_a_goal_asks_about_only_the_issues_that_are_not_ready_and_waits_to_be_planned(planned, make):  # noqa: F811
    client, _, _, tasks, _ = planned
    goal, (_, waiting) = make(["One", "Draft two"])
    [need] = _asked(client, goal)
    assert need["what"] == (
        f"1 issue isn't in {READY}. Choose whether to include it anyway. Planning starts after you choose."
    )
    assert _plan_tasks(tasks, goal) == []
    with ready.db.connect(autocommit=True) as conn:
        assert [link["ref"] for link in ready.undecided(ready.store.links(conn, goal["id"]))] == [waiting]


@pytest.mark.parametrize("choice", ["include", "leave_out"])
def test_the_choice_starts_planning_with_the_ready_issues_and_the_included_ones(planned, make, choice):  # noqa: F811
    client, events, _, tasks, _ = planned
    goal, (first, waiting) = make(["One", "Draft two"])
    answered = _choose(client, goal, **{choice: [waiting]})
    assert answered.status_code == 200, answered.text
    assert _asked(client, goal) == []
    [task] = _plan_tasks(tasks, goal)
    assert first in task["description"]
    assert (waiting in task["description"]) is (choice == "include")
    assert "issue_statuses_chosen" in events.types()


def test_an_issue_that_becomes_ready_is_no_longer_asked_about(planned, make):  # noqa: F811
    client, _, github, _, _ = planned
    goal, (_, waiting) = make(["One", "Draft two"])
    ready.record(goal, [])
    assert _asked(client, goal) == [] and waiting in github.issues


def test_a_choice_is_one_answer_for_an_issue_that_waits(planned, make):  # noqa: F811
    client = planned[0]
    goal, (first, waiting) = make(["One", "Draft two"])
    assert _choose(client, goal).status_code == 422
    assert _choose(client, goal, include=[waiting], leave_out=[waiting]).status_code == 422
    refused = _choose(client, goal, include=[waiting, first])
    assert refused.status_code == 409 and "no longer waits for a status" in refused.json()["detail"]
    assert len(_asked(client, goal)) == 1, "one refused choice saves none of them"


WAITING = {"ref": "jira:X-1", "state": "open", "awaits_status": READY, "tracker_status": "Draft"}


@pytest.mark.parametrize("settled", ready.SETTLED)
def test_one_picked_run_anyway_planned_or_under_way_waits_for_no_status(settled: str) -> None:
    assert ready.waiting(WAITING) and not ready.waiting({**WAITING, settled: "yes"})


def test_a_goal_is_met_without_the_issues_left_out_and_a_yolo_goal_without_any_that_wait() -> None:
    done = {"ref": "jira:X-2", "state": "closed"}
    assert not issues_done([done, WAITING], {"autonomy": "full"}), "nobody has chosen yet"
    assert issues_done([done, {**WAITING, "status_choice": "leave_out"}], {"autonomy": "full"})
    assert issues_done([done, WAITING], {"autonomy": "yolo"})
    assert not issues_done([done, {**WAITING, "status_choice": "include"}], {"autonomy": "yolo"})
    assert not issues_done([WAITING], {"autonomy": "yolo"}), "a goal with nothing it works on is not met"


def test_a_yolo_goal_is_planned_at_once_without_the_issues_that_are_not_ready_and_asks_nothing(
    planned,  # noqa: F811
    make,
    monkeypatch,
):
    from meta_harness.config import store as config_store

    current = config_store.current_document
    modes = {"autonomy_modes": ["full", "yolo"]}
    monkeypatch.setattr(
        config_store,
        "current_document",
        lambda kind: {**current(kind), **modes} if kind == "task_policy" else current(kind),
    )
    client, _, _, tasks, _ = planned
    goal, (first, waiting) = make(["One", "Draft two"], autonomy="yolo")
    [task] = _plan_tasks(tasks, goal)
    assert first in task["description"] and waiting not in task["description"]
    assert _asked(client, goal) == []
    shown = client.get(f"/v1/goals/{goal['id']}/issues", headers=OPERATOR).json()["issues"]
    [listed] = [issue for issue in shown if issue["waits_for_status"]]
    assert (listed["ref"], listed["tracker_status"], listed["awaits_status"]) == (waiting, "Draft", READY)


def test_a_sweep_starts_only_the_ready_issues_and_an_included_one_at_the_next(untracked, make_running):  # noqa: F811
    client, _, _, tasks, _ = untracked
    goal, (first, waiting) = make_running(["One", "Draft two"])
    assert goal["status"] == "active"

    def started() -> set[str]:
        assert client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR).status_code == 200
        return {t["external_ref"] for t in tasks.tasks.values() if t.get("goal_id") == goal["id"]}

    assert started() == {first}
    [need] = _asked(client, goal)
    assert need["what"] == f"1 issue isn't in {READY}. Choose whether to include it anyway."
    assert _choose(client, goal, include=[waiting]).status_code == 200
    assert started() == {first, waiting}
    assert _asked(client, goal) == []


COMPLETE = "Build it.\n\nPaths: src/a.py\n\n## Acceptance checks\n\n- make test"


def _asks_for(tracker, moves: list[str], refuses: bool = False) -> None:
    """The tracker's project asks for a status. The issues moved to it are kept in moves."""

    async def ready_status() -> str:
        return READY

    async def make_ready(ref: str) -> Ready:
        if refuses:
            raise TrackerError("its workflow has no move to Ready. Move the issue in Jira", retryable=False)
        moves.append(ref)
        return Ready(MOVED, "trackers.jira.projects.VL.pickup_status")

    tracker.ready_status, tracker.make_ready = ready_status, make_ready


def test_a_plans_complete_issues_are_moved_to_the_status_once_they_are_made(world):  # noqa: F811
    client, events, tracker, tasks = world
    moves: list[str] = []
    _asks_for(tracker, moves)
    goal = _feature(client)
    _planned(client, events, tasks, goal, [draft("store", body=COMPLETE), draft("api", ("store",), body=COMPLETE)])
    approved = client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR)
    assert approved.status_code == 200, approved.text
    assert moves == [issue.ref for issue in tracker.created] and len(moves) == 2


def test_an_incomplete_task_is_not_created_and_the_refusal_says_what_it_lacks(world):  # noqa: F811
    client, events, tracker, tasks = world
    moves: list[str] = []
    _asks_for(tracker, moves)
    goal = _feature(client)
    _planned(client, events, tasks, goal, [draft("store", body=COMPLETE), draft("api")])
    refused = client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR)
    assert refused.status_code == 409
    assert "the task api lacks a Paths: line. Edit it to add what it lacks" in refused.json()["detail"]
    assert tracker.created == [] and moves == []


def test_an_issue_the_tracker_will_not_move_stays_the_goals_and_its_page_says_what_to_do(world):  # noqa: F811
    client, events, tracker, tasks = world
    _asks_for(tracker, [], refuses=True)
    goal = _feature(client)
    _planned(client, events, tasks, goal, [draft("store", body=COMPLETE)])
    filings.install(events)
    try:
        assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    finally:
        filings.install(None)
    [made] = tracker.created
    # On the one retry list, which the goal's page reads for its own issues (filings.unmoved_of).
    [said] = filings.unmoved_of(events, [{"ref": made.ref, "state": "open"}])
    assert said["ref"] == made.ref and "Move the issue in Jira" in said["reason"]
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["status"] == "active"


def test_the_page_asks_once_for_the_open_issues_that_were_not_moved() -> None:
    found = [{"ref": "jira:X-1", "reason": "no such move. Move it in Jira"}, {"ref": "jira:X-2", "reason": "same"}]
    [need] = ready.needs(found, [])
    assert need["ref"] == "jira:X-1" and "Move it in Jira" in need["what"] and "1 more" in need["what"]
    assert ready.needs(found[:1], [{"ref": "jira:X-1"}]) == []
    assert ready.needs(None, []) == []


async def test_where_no_status_is_asked_for_nothing_is_required() -> None:
    assert await ready.asked_for(object()) == ""


def test_what_a_splits_part_or_a_plans_task_lacks_is_said_in_its_own_words():
    assert splits.lacking("Fix it.") == ["an acceptance check under '## Acceptance checks'", "a 'Paths:' line"]
    assert splits.lacking("Fix it.\n\n## Tests\n\n- make test") == ["a 'Paths:' line"]
    assert splits.lacking("Fix it.\n\nPaths: src\n\n## Acceptance checks\n\n- make test") == []
    drafts = [
        {"draft_id": "api", "body": "Build api."},
        {"draft_id": "ui", "body": "Build ui.\n\nPaths: console/src"},
        {"draft_id": "docs", "body": "Paths: docs\n\n## Done when\n\n- the page reads right"},
    ]
    assert ready.incomplete(drafts) == [
        "the task api lacks acceptance checks and a Paths: line. Edit it to add what it lacks",
        "the task ui lacks acceptance checks. Edit it to add what it lacks",
    ]
