"""An open issue that nothing moves is stuck, whatever the rest of its goal does (planner/stuck.py).

2026-12-31: a goal took in two issues, the model call before their planning run failed, and no run started. For hours
their cards said "Queued". Nothing called them stuck, since the check looked at the whole goal and a task of it ran.
These tests give each issue's recorded time and run without Postgres. test_stuck_look.py has what the planner records."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from meta_harness.planner import actions, board, issue_standing, plan_pass, stuck

from .test_board import _row, _run

GOAL = {
    "id": "g-0123456789ab",
    "label": "mh:x",
    "status": "active",
    "autonomy": "standard",
    "plan_approved_at": "2026-12-10T09:00:00+00:00",
}
READ = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
LATER = READ + stuck.AFTER


def _issue(ref: str, title: str, task_id: str | None = None, **more: object) -> dict:
    return {
        "ref": ref,
        "state": "open",
        "task_id": task_id,
        "title": title,
        "still_since": READ.isoformat(),
        **more,
    }


def _task(task_id: str, status: str, **more: object) -> dict:
    return {
        "id": task_id,
        "name": f"Task {task_id}",
        "status": status,
        "status_changed_at": "2026-12-10T10:00:00+00:00",
        **more,
    }


def _found(links: list[dict], tasks: list[dict], goal: dict = GOAL, now: datetime = LATER, **more: Any) -> list[dict]:
    """The needs that a read of the goal finds for its stuck issues."""
    return [n for n in actions.for_goal(goal, links, tasks, now=now, **more) if n["action"] == actions.STUCK_ISSUE]


def _refs(*args: Any, **more: Any) -> list[str]:
    return [need["ref"] for need in _found(*args, **more)]


# A goal whose one task was canceled and whose second issue never got a task: nothing moves either on.
LINKS = [_issue("jira:VL-1", "Add a cache", "t-1"), _issue("jira:VL-2", "Fix the login")]
TASKS = [_task("t-1", "canceled")]
BUTTONS = ["plan_again_issue", "open_issue", "remove_issue"]
OURS = "This is Muxxy's own error."


def test_each_stuck_issue_is_a_need_with_its_cause_and_its_buttons():
    [first, second] = _found(LINKS, TASKS)

    assert (first["ref"], first["task_id"], second["ref"], second["task_id"]) == ("jira:VL-1", "t-1", "jira:VL-2", "")
    assert second["asks"] == "Decide on this stuck issue" and second["goal_id"] == GOAL["id"]
    assert second["what"] == f"Fix the login is stuck. Muxxy did not make a task for it. {OURS}"
    assert first["held_buttons"] == second["held_buttons"] == BUTTONS
    assert second["since"] == READ.isoformat(), "it says how long the issue has waited"


@pytest.mark.parametrize("beside", ["running", "queued", "ready"])
def test_an_issue_is_stuck_while_another_task_of_its_goal_moves(beside: str):
    """The goal of 2026-12-31: one of its tasks ran, so nothing said that its other issues had no next step."""
    links = [_issue("jira:VL-1", "Add a cache", "t-1", still_since=None), LINKS[1]]
    assert _refs(links, [_task("t-1", beside, pr_url="https://github.com/o/r/pull/7")]) == ["jira:VL-2"]


def test_an_issue_is_stuck_while_another_issue_of_its_goal_is_planned():
    goal = {**GOAL, "watch": {"stopped_at": None}, "plan_task_id": "t-9", "intake_at": READ.isoformat()}
    planned = _issue("jira:VL-3", "Add a page", held_reason="it waits", held_kind="after_plan", still_since=None)
    dead = _issue("jira:VL-2", "Fix it", held_reason="no repo", held_kind="no_repo", self_filed=True)
    records = issue_standing.Records({}, plan_pass.DRAFT, "t-9", frozenset({"jira:VL-3"}))

    assert _refs([planned, dead], [], goal, records=records) == ["jira:VL-2"]


def test_an_issue_the_planning_run_was_given_is_not_stuck():
    """Its last plan decided on it, and the run now under way decides again."""
    goal = {**GOAL, "watch": {"stopped_at": None}, "plan_task_id": "t-9", "intake_at": READ.isoformat()}
    tried = _issue("jira:VL-2", "Fix the login", stuck_step_at=READ.isoformat())
    given = issue_standing.Records({}, plan_pass.DRAFT, "t-9", frozenset({"jira:VL-2"}))

    assert _refs([tried], [], goal, records=given) == []
    others = issue_standing.Records({}, plan_pass.DRAFT, "t-9", frozenset({"jira:VL-3"}))
    assert _refs([tried], [], goal, records=others) == ["jira:VL-2"], "the run decides on other issues alone"


def test_an_issue_a_need_about_its_planning_run_asks_about_gets_no_need_beside_it():
    """The need is on the card of each issue the run was given (actions.asks_about). One its plan created is not held up
    by the run."""
    asks = {"ref": "", "task_id": "t-9", "action": "open_task", "what": "", "pr_url": ""}
    run = _run("t-9", given="jira:VL-1", created="jira:VL-2")

    assert _refs(LINKS, TASKS, limits=[asks], runs=[run]) == ["jira:VL-2"]
    assert _refs(LINKS, TASKS, limits=[asks]) == ["jira:VL-1", "jira:VL-2"], "a need about another task"


def test_an_issue_is_stuck_once_nothing_moved_it_for_the_whole_wait():
    assert _refs(LINKS, TASKS, now=LATER - timedelta(seconds=1)) == [], "a sweep may still move it"
    assert _refs(LINKS, TASKS, now=LATER) == ["jira:VL-1", "jira:VL-2"]
    unseen = [{**link, "still_since": None} for link in LINKS]
    assert _refs(unseen, TASKS, now=LATER + timedelta(days=1)) == [], "no sweep has found it still yet"


def test_a_need_says_what_holds_the_issue_and_calls_only_muxxys_part_its_error():
    """The cause is the hold's own sentence, a task's own line, or the step that never came."""
    dead = _issue("jira:VL-2", "Fix it", held_reason="no repo", held_kind="no_repo", self_filed=True)
    assert (
        _found([dead], [])[0]["what"]
        == f"Fix it is stuck. Muxxy doesn't know which repo this issue's work is in. {OURS}"
    )

    watching = {**GOAL, "watch": {"stopped_at": None}}
    due = _issue(
        "jira:VL-3", "Add a page", held_reason="it waits", held_kind="after_plan", stuck_step_at=READ.isoformat()
    )
    assert _found([due], [], watching)[0]["what"] == (
        "Add a page is stuck. Muxxy did not start a planning run for it. "
        f"Muxxy tried to plan it again, and that did not help. {OURS}"
    )

    unnamed = _issue("jira:VL-4", "Fix the build", held_reason="it did not answer", held_kind="outside")
    [need] = _found([unnamed], [])
    assert need["what"].startswith("Fix the build is stuck. This issue waits on "), need["what"]
    assert OURS not in need["what"], "a system outside Muxxy failed"

    done = _found([_issue("jira:VL-5", "Add a log", "t-5")], [_task("t-5", "closed")])
    assert done[0]["what"] == "Task t-5 is stuck. Its task is done, but the issue is still open."
    assert done[0]["held_buttons"] == ["open_issue", "remove_issue"], "a run has nothing left to plan in it"


def test_a_goal_that_plans_without_asking_asks_only_once_its_own_step_did_not_help():
    """Muxxy plans the issue again itself first (stuck.look), so nobody is asked before that."""
    for goal in ({**GOAL, "watch": {"stopped_at": None}}, {**GOAL, "autonomy": "yolo"}):
        found_now = [_issue("jira:VL-2", "Fix the login", stuck_at=LATER.isoformat())]
        assert _refs(found_now, [], goal) == [], "its own step comes first"
        tried = [{**found_now[0], "stuck_step_at": LATER.isoformat()}]
        assert _refs(tried, [], goal) == ["jira:VL-2"]
        # Another plan of the goal kept that step from starting for as long again, so its owner is asked.
        assert _refs(found_now, [], goal, now=LATER + stuck.AFTER) == ["jira:VL-2"]
    # A task's own steps are the Task Manager's, and a goal that asks its owner is asked at once.
    assert _refs(LINKS[:1], TASKS, {**GOAL, "autonomy": "yolo"}) == ["jira:VL-1"]
    assert _refs(LINKS[1:], []) == ["jira:VL-2"]


def test_an_issue_no_run_can_plan_offers_no_plan_again():
    """A run would work in the stand-in repo on its link."""
    dead = _issue("jira:VL-2", "Fix it", held_reason="no repo", held_kind="no_repo", self_filed=True)
    [need] = _found([dead], [], {**GOAL, "autonomy": "yolo"})
    assert need["held_buttons"] == ["open_issue", "remove_issue"], "and Muxxy tries nothing itself first"


# What the Task Manager and the sweep say of a task a person canceled (planner/aside.py).
GIVEN_UP = {"goal_ended": "", "standing": {"owner": "planner", "situation": "canceled", "reason": "it was canceled"}}


def test_a_goal_whose_every_task_was_canceled_asks_one_question():
    """It cannot end, since it got nothing done, and nothing in it moves. A person canceled its tasks, so it is not stuck
    by any fault of Muxxy's, and what to do with the goal is asked once, not for each task."""
    links = [_issue(f"jira:VL-{n}", f"Fix {n}", f"t-{n}", set_aside="its task was canceled") for n in (1, 2)]
    tasks = [_task(f"t-{n}", "canceled", **GIVEN_UP) for n in (1, 2)]

    [need] = actions.for_goal(GOAL, links, tasks, now=READ)

    assert (need["action"], need["issues"]) == (actions.STUCK, ["jira:VL-1", "jira:VL-2"])
    assert need["what"] == actions.ALL_CANCELED
    assert [n["what"] for n in actions.for_goal(GOAL, links, tasks, now=LATER)] == [actions.ALL_CANCELED]
    # A goal that still watches its label waits for the next issue. One that stopped watching asks as any other does.
    watching = {**GOAL, "watch": {"stopped_at": None}}
    assert actions.for_goal(watching, links, tasks, now=LATER) == []
    stopped = {**GOAL, "watch": {"stopped_at": "2026-12-10T09:00:00+00:00"}}
    assert [n["what"] for n in actions.for_goal(stopped, links, tasks, now=LATER)] == [actions.ALL_CANCELED]
    # With one done, the goal ends, and nothing is asked.
    done = [_issue("jira:VL-1", "Fix 1", "t-1", state="closed"), links[1]]
    assert actions.for_goal(GOAL, done, [_task("t-1", "closed"), tasks[1]], now=LATER) == []


ASKED = {"owner": "operator", "situation": "failed", "reason": "it failed on its own work", "moves": ["retry"]}
TASK_MANAGERS = {"owner": "supervisor", "situation": "retrying", "reason": "it retries"}
SET_ASIDE = {"owner": "planner", "situation": "set_aside", "reason": "every step was tried"}
OUTSIDE = {"owner": "outside", "situation": "waits_on_outside", "reason": "GitHub is down", "system": "github_api"}
BLOCKED = {"owner": "planner", "situation": "blocked", "reason": "it waits on other issues"}
WAITED = {"reason_kind": "run_error", "reason_facts": {"cause": "model_error"}, "status_reason": "model_error: down"}


@pytest.mark.parametrize(
    "task",
    [
        _task("t-1", "running"),
        _task("t-1", "queued"),
        _task("t-1", "taken_over"),
        _task("t-1", "failed", standing=TASK_MANAGERS),
        _task("t-1", "failed", standing=OUTSIDE),
        _task("t-1", "ready", pr_url="https://github.com/o/r/pull/7"),
        _task("t-1", "blocked", standing=BLOCKED),
        # A cause Muxxy waits out (failures.Read.lift), whatever the Task Manager last said of it.
        _task("t-1", "failed", standing=SET_ASIDE, **WAITED),
        # Not looked at yet, or changed since it last was: the Task Manager's next pass decides.
        _task("t-1", "blocked"),
        _task("t-1", "failed", standing={**SET_ASIDE, "checked_at": "2026-12-10T09:30:00+00:00"}),
    ],
    ids=[
        "running",
        "queued",
        "taken_over",
        "retrying",
        "outside",
        "ready",
        "waits_on_issues",
        "waits_out_its_cause",
        "unread",
        "changed_since_read",
    ],
)
def test_an_issue_is_not_stuck_while_its_task_runs_waits_its_turn_is_asked_or_waited_on(task: dict):
    assert _refs(LINKS, [task]) == ["jira:VL-2"], "only the issue beside it, which has no task"


def test_an_issue_a_system_outside_muxxy_holds_is_waited_on():
    held = _issue(
        "jira:VL-2", "Fix the login", held_reason="GitHub did not answer", held_kind="outside", held_system="github_api"
    )
    assert _refs([held], []) == []


def test_only_open_work_of_an_active_goal_is_stuck():
    aside = [_issue("jira:VL-1", "Add a cache", "t-1", set_aside=True)]
    assert _refs(aside, [_task("t-1", "failed", standing=SET_ASIDE)]) == [], "the goal goes on without it"
    assert _refs([{**LINKS[0], "state": "closed"}], TASKS) == []
    for status in ("paused", "planning", "met", "canceled"):
        assert _refs(LINKS, TASKS, {**GOAL, "status": status}) == [], status


# A task whose run needs a change that has not merged (failures.Read.unmerged), which the Task Manager waits for.
NEEDS_WORK = {
    "reason_kind": "needs_work",
    "reason_facts": {"run": 1, "change": "the pagination API"},
    "status_reason": "run 1 needs work that is not on the base branch yet: the pagination API",
}
WAITS_FOR_WORK = {"owner": "supervisor", "situation": "waits_for_work", "reason": "it waits for the change"}
STALE = {"owner": "operator", "situation": "waits_for_work_stale", "reason": "it waited a day", "moves": ["retry"]}


def test_a_wait_for_a_change_moves_only_until_it_goes_stale():
    """The Task Manager's wait for a change moves the goal on. Once that wait went stale (rules.GOES_STALE), it
    does not: a person is asked, or the task is set aside."""
    assert actions.moving(_task("t-1", "failed", standing=WAITS_FOR_WORK, **NEEDS_WORK))
    assert not actions.moving(_task("t-1", "failed", standing=STALE, **NEEDS_WORK))
    assert not actions.moving(_task("t-1", "failed", standing=SET_ASIDE, **NEEDS_WORK))
    assert actions.moving(_task("t-1", "failed", **NEEDS_WORK)), "not looked at yet: the next pass decides"
    for_a_sandbox = {"waiting_on": "sandbox", "reason_kind": "waiting_for_sandbox"}
    assert actions.moving(_task("t-1", "running", **for_a_sandbox)), "its next run starts by itself"
    asks = {"owner": "operator", "situation": "budget_hold", "reason": "it needs more", "moves": ["raise_budget"]}
    assert not actions.moving(_task("t-1", "running", waiting_on="budget", standing=asks))
    assert _refs(LINKS[:1], [_task("t-1", "failed", standing=WAITS_FOR_WORK, **NEEDS_WORK)]) == []


def test_a_goal_held_only_by_a_stale_wait_asks_for_it_or_shows_as_stuck():
    stale = _task("t-1", "failed", standing=STALE, **NEEDS_WORK)
    [need] = actions.for_goal(GOAL, LINKS[:1], [stale], now=LATER)
    assert (need["action"], need["task_id"]) == ("retry", "t-1"), "the person is asked, with Retry as the button"

    aside = _task("t-1", "failed", standing=SET_ASIDE, **NEEDS_WORK)
    [stopped] = _found(LINKS[:1], [aside], {**GOAL, "autonomy": "full"})
    assert stopped["ref"] == "jira:VL-1", "nothing asks for it and nothing moves it"
    assert stopped["what"].startswith("Task t-1 is stuck. "), stopped["what"]


PROBLEM = 'Muxxy could not plan it: "Fix the login" waits on something that isn\'t in the plan.'


@pytest.mark.parametrize("autonomy", ["standard", "cautious", "full"])
def test_a_set_aside_issue_held_for_a_plan_problem_is_a_need_and_in_needs_attention(autonomy: str):
    goal = {**GOAL, "autonomy": autonomy}
    held = _issue("jira:VL-2", "Fix the login", held_reason=PROBLEM, held_kind="plan_problem", set_aside=PROBLEM)
    links = [_issue("jira:VL-1", "Add a cache", "t-1"), held]
    tasks = [_task("t-1", "running")]

    [need] = actions.for_goal(goal, links, tasks, now=LATER)
    assert (need["ref"], need["action"]) == ("jira:VL-2", "edit_issue")
    assert actions.held_view(held)["held_buttons"] == ["plan_again_issue", "open_issue"]

    row = _row("jira:VL-2", held_reason=PROBLEM, held_kind="plan_problem", set_aside=PROBLEM)
    placed = board.place(goal, [row, _row("jira:VL-1", task_id="t-1")], tasks, [need])
    by_ref = {r["ref"]: r for r in placed}
    assert by_ref["jira:VL-2"]["column"] == "attention"
    assert by_ref["jira:VL-1"]["column"] != "attention"


def test_a_set_aside_issue_muxxy_lifts_itself_is_not_a_need():
    after_plan = _issue(
        "jira:VL-2", "Fix the login", held_reason="it joined after the plan", held_kind="after_plan", set_aside="x"
    )
    assert actions.for_goal({**GOAL, "autonomy": "full"}, [after_plan], [_task("t-1", "running")], now=LATER) == []
