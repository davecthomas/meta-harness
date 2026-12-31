"""What moves an open issue with no task next is decided once (planner/issue_standing.py), and every reader agrees with
it: the needs, the stuck check, the Board and the goal's line.

2026-12-31: a goal took in two issues Muxxy could not make ready. For 25 minutes each card said "Queued: waiting for
its turn", the goal's line said that nothing waited on its owner, and no card offered a button. Three places had
worked out by themselves whether the issue moved, and they disagreed. These tests run without Postgres."""

from typing import Any

import pytest

from meta_harness.planner import actions, issue_standing, plan_pass
from meta_harness.planner.issue_standing import (
    BUILD,
    GOAL,
    ISSUES,
    MOVERS,
    MUXXY,
    NOBODY,
    OUTSIDE,
    PERSON,
    PLANNING,
    START,
    Records,
)
from meta_harness.supervisor import failures

from .test_lifts import _held

REF = "mh:i-1"
NO_HOLD = ""
# The goals whose kind changes the answer: one that takes in its issues by its watch, one that asks nobody, and one
# that asks its owner.
GOALS: dict[str, dict[str, Any]] = {
    "takes_in": {"autonomy": "standard", "watch": {"since": "2026-12-01"}},
    "asks_nobody": {"autonomy": "yolo"},
    "asks_owner": {"autonomy": "standard"},
}
# What moves an issue with each kind of hold next in an active goal, and the need a person answers. A split issue's
# parts do its work, so it has no standing.
ANSWERS: dict[str, tuple[str, str] | None] = {
    NO_HOLD: (START, ""),
    "reread": (PERSON, "read_then_run"),
    "no_repo": (PERSON, "edit_issue"),
    "outsider": (PERSON, "read_then_run"),
    "access": (PERSON, "grant_github"),
    "outside": (OUTSIDE, ""),
    "copy": (PERSON, "remove_or_run"),
    "after_plan": (PLANNING, ""),
    "size": (PERSON, "split_or_run"),
    "gaps": (MUXXY, ""),
    "split": None,
    "by_plan": None,
    "person": (PERSON, "do_step"),
    "plan_problem": (PERSON, "edit_issue"),
}
# Where the kind of goal changes that answer: its owner plans again only in a goal that asks them.
BY_GOAL = {("asks_owner", "after_plan"): (PERSON, "plan_or_run")}
TABLE = [(goal, status, kind) for goal in GOALS for status in ("active", "paused") for kind in ANSWERS]


def _goal(kind: str = "asks_owner", status: str = "active", **fields: Any) -> dict[str, Any]:
    return {"id": "g-1", "status": status, "label": "mh:x", **GOALS[kind], **fields}


def _link(hold: str = NO_HOLD, **fields: Any) -> dict[str, Any]:
    link = _held(hold, REF) if hold else {"ref": REF, "state": "open", "task_id": None}
    return {"repo": "o/r", "title": "Fix the login page", **link, **fields}


def _expected(goal: str, status: str, hold: str) -> tuple[str, str] | None:
    """The mover and the need for one row of the table. A paused goal is what holds each of its issues."""
    answer = BY_GOAL.get((goal, hold)) or ANSWERS[hold]
    return (GOAL, "") if answer and status == "paused" else answer


def test_the_table_has_every_kind_of_hold():
    assert set(ANSWERS) == {NO_HOLD, *failures.HOLDS}, "say what moves an issue with the new hold"


@pytest.mark.parametrize(("goal", "status", "hold"), TABLE)
def test_what_moves_an_issue_with_no_task_next(goal: str, status: str, hold: str):
    found = issue_standing.of(_goal(goal, status), _link(hold))

    assert (found and (found.mover, found.action)) == _expected(goal, status, hold)
    if found:
        assert found.mover in MOVERS
        assert found.says and not found.says.endswith("."), "a card's line has no stop"
        assert found.said["text"].endswith(".")
        assert "queued" not in f"{found.says} {found.said['text']}".lower()


@pytest.mark.parametrize(
    ("fields", "why"),
    [
        ({"state": "closed"}, "it is closed"),
        ({"set_aside": "it was canceled"}, "its goal goes on without it"),
        ({"awaits_status": "Ready", "status_choice": "leave_out"}, "its owner left it out"),
        ({"split_into": ["mh:i-8"]}, "its parts do its work"),
        ({"task_id": "t-1"}, "its task has a standing of its own"),
    ],
)
def test_an_issue_that_is_no_open_work_has_no_standing(fields: dict[str, Any], why: str):
    assert issue_standing.of(_goal(), _link(**fields)) is None, why
    assert issue_standing.of(_goal(status="canceled"), _link()) is None, "its goal ended"


# The rest of what the records say, beside the hold and the kind of goal: the goal, the issue, the records, and the
# mover, the start of its sentence and what it names.
INTAKE = {"intake_at": "2026-12-31T10:00:00+00:00"}
WRITING = Records(step=plan_pass.DRAFT, run="t-plan", given=frozenset({REF}))
WRITTEN = Records(step=plan_pass.DECISION, run="t-plan", given=frozenset({REF}))
CASES = {
    "its intake is due": (_goal("takes_in"), _link("after_plan"), Records(), PLANNING, "Muxxy is planning", {"next_pass": True}),
    "a run is planning it": (
        _goal("takes_in", plan_task_id="t-plan", **INTAKE), _link("after_plan"), WRITING, PLANNING, "Muxxy is planning", {"run": "t-plan"},
    ),
    "a run is planning others": (
        _goal("takes_in", plan_task_id="t-plan", **INTAKE), _link("after_plan"), Records(step=plan_pass.DRAFT, run="t-plan"), PLANNING, "Muxxy is planning", {"run": ""},
    ),
    "its plan waits for approval": (
        _goal("takes_in", **INTAKE), _link("after_plan"), WRITTEN, PERSON, "This issue's plan is ready.", {"action": "approve_plan", "run": "t-plan"},
    ),
    "another plan waits for approval": (
        _goal("takes_in", **INTAKE), _link("after_plan"), Records(step=plan_pass.DECISION, run="t-plan"), PERSON, "This issue is not in the plan", {"action": "approve_plan", "run": ""},
    ),
    "its goal is being planned": (_goal(status="planning"), _link(), Records(), PLANNING, "Muxxy is planning", {"next_pass": False}),
    "its goal is planned again": (_goal(status="planning"), _link("after_plan"), Records(), PLANNING, "Muxxy is planning", {}),
    "its goal waits for a choice": (
        _goal(status="planning"), _link(), Records(step=plan_pass.CHOICE), PERSON, "Some issues aren't ready.", {"action": "choose_issues"},
    ),
    "its goal has no money to plan": (
        _goal("takes_in", max_usd="5", spent_usd="5"), _link("after_plan"), Records(), GOAL, "Its goal is out of budget.", {},
    ),
    "its goal is out of budget": (_goal(status="budget_exhausted"), _link(), Records(), GOAL, "Its goal is out of budget.", {}),
    "its goal is stalled": (_goal(status="stalled"), _link(), Records(), GOAL, "Its goal is stalled.", {}),
    "a person's step while its goal is stalled": (_goal(status="stalled"), _link("copy"), Records(), PERSON, "This issue is the same work", {}),
    "a split try is left": (
        _goal(), _link("size", tries_again_at=""), Records(), MUXXY, "This issue is too large for one pull request. Muxxy splits it", {"next_pass": True},
    ),
    "Muxxy's next try has a time": (
        _goal(), _link("gaps", tries_again_at="2026-12-31T10:20:00+00:00"), Records(), MUXXY,
        "Muxxy could not get this issue ready to run yet. It tries again at 10:20 UTC", {"due": "2026-12-31T10:20:00+00:00", "next_pass": False},
    ),
    "it waits on another issue": (
        _goal(), _link(depends_on=["mh:i-2", "mh:i-3"]), Records({"mh:i-2": {"state": "open"}, "mh:i-3": {"state": "closed"}}), ISSUES,
        "This issue waits on another issue.", {"waits_for": ("mh:i-2",)},
    ),
    "it waits on a held issue": (
        _goal(), _link("plan_problem", held_cause="held_wait:mh:i-2"), Records(), ISSUES, "Muxxy could not plan this issue", {"waits_for": ("mh:i-2",), "next_pass": False},
    ),
    "its status is not the pick-up status": (
        _goal(), _link(awaits_status="Ready", tracker_status="Draft"), Records(), PERSON, "1 issue isn't in Ready.", {"action": "choose_issues"},
    ),
    "Muxxy refused it": (_goal(), _link(refused_reason="the issue has no ## acceptance checks"), Records(), PERSON, "", {"action": "open_issue"}),
    "Muxxy filed it and cannot start it": (_goal(), _link("no_repo", self_filed=True), Records(), NOBODY, "Muxxy doesn't know which repo", {}),
    "a hold with no recorded kind": (_goal(), _link(held_reason="something held it"), Records(), PERSON, "", {"action": "open_issue"}),
}  # fmt: skip


@pytest.mark.parametrize("case", CASES)
def test_the_records_beside_the_hold_change_what_moves_it(case: str):
    goal, link, records, mover, says, names = CASES[case]

    found = issue_standing.of(goal, link, records)

    assert found is not None and found.mover == mover
    assert found.said["text"].startswith(says)
    assert {name: getattr(found, name) for name in names} == names


def test_an_issue_of_a_goal_that_only_planned_waits_for_build_this_plan(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(issue_standing.goal_moves, "planned_only", lambda goal: True)
    monkeypatch.setattr(issue_standing.goal_moves, "stopped_after_stage", lambda goal: True)

    built = issue_standing.of(_goal(status="paused"), _link())
    asked = issue_standing.of(_goal(status="paused"), _link("copy"))

    assert built and (built.mover, built.says) == (BUILD, "Waits for Build this plan")
    assert asked and asked.mover == PERSON, "its owner's step comes first, and the needs ask for it"


def test_every_need_a_standing_names_is_one_the_needs_can_ask():
    """A person's step names the need that lifts it, so a page draws that need's button and works out none."""
    for goal in GOALS:
        for hold in ANSWERS:
            found = issue_standing.of(_goal(goal), _link(hold))
            assert found is None or (found.mover == PERSON) == bool(found.action)
            assert found is None or not found.action or found.action in actions.ASKS
