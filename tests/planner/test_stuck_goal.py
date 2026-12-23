"""An active goal whose open issues nothing moves on is a need, and each stuck issue is logged as Muxxy's error.

Nothing moves an issue on when no task of its goal runs or waits its turn, nothing in the goal is asked of a
person, and nothing waits on a system or a cause Muxxy watches. Muxxy has no next step for it, which is its own
fault: the need names each one, and System health lists the error logged for each."""

import logging
from datetime import UTC, datetime, timedelta

import pytest

from meta_harness.planner import actions, board

from .test_board import _row

GOAL = {
    "id": "g-0123456789ab",
    "label": "mh:x",
    "status": "active",
    "autonomy": "standard",
    "updated_at": "2026-12-10T09:00:00+00:00",
}
READ = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
LATER = READ + actions.STUCK_AFTER


@pytest.fixture(autouse=True)
def fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test starts with no goal found standing still and nothing logged."""
    monkeypatch.setattr(actions, "_still", actions.StandingStill())


def _issue(ref: str, title: str, task_id: str | None = None, **more: object) -> dict:
    return {
        "ref": ref,
        "state": "open",
        "task_id": task_id,
        "title": title,
        "first_seen_at": "2026-12-10T08:00:00+00:00",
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


def _stuck(links: list[dict], tasks: list[dict], goal: dict = GOAL) -> list[dict]:
    """The goal's stuck-goal needs at its second read, once it could have stood still long enough."""
    actions.for_goal(goal, links, tasks, now=READ)
    return [need for need in actions.for_goal(goal, links, tasks, now=LATER) if need["action"] == actions.STUCK]


def _errors(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno == logging.ERROR and "is stuck" in r.getMessage()]


# A goal whose one task was canceled and whose second issue never got a task: nothing moves either on.
LINKS = [_issue("jira:VL-1", "Add a cache", "t-1"), _issue("jira:VL-2", "Fix the login")]
TASKS = [_task("t-1", "canceled")]


def test_a_goal_that_stands_still_names_each_stuck_issue_and_logs_each_once(caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.ERROR, logger="meta_harness.planner")

    assert actions.for_goal(GOAL, LINKS, TASKS, now=READ) == [], "first found standing still: it may move at once"
    assert _errors(caplog) == []
    [need] = actions.for_goal(GOAL, LINKS, TASKS, now=LATER)

    assert (need["action"], need["asks"], need["goal_id"]) == (actions.STUCK, "Decide on stuck issues", GOAL["id"])
    assert need["issues"] == ["jira:VL-1", "jira:VL-2"]
    assert need["what"] == (
        "This goal is stuck: Muxxy has no next step for Task t-1 and Fix the login. Muxxy logged this as its own error."
    )
    logged = _errors(caplog)
    assert [r.args for r in logged] == [("jira:VL-1", GOAL["id"]), ("jira:VL-2", GOAL["id"])]
    assert {r.problem for r in logged} == {"defect"}, "Muxxy's own fault, which System health lists"

    assert actions.for_goal(GOAL, LINKS, TASKS, now=LATER + timedelta(hours=2))[0]["action"] == actions.STUCK
    assert len(_errors(caplog)) == 2, "each stuck issue is logged once while its goal stands still"


def test_a_goal_that_moves_and_stands_still_again_is_logged_again(caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.ERROR, logger="meta_harness.planner")
    assert _stuck(LINKS, TASKS)
    assert actions.for_goal(GOAL, LINKS, [_task("t-1", "running")], now=LATER) == [], "it moves"

    again = LATER + timedelta(minutes=1)
    assert actions.for_goal(GOAL, LINKS, TASKS, now=again) == [], "its wait starts again"
    [need] = actions.for_goal(GOAL, LINKS, TASKS, now=again + actions.STUCK_AFTER)
    assert need["action"] == actions.STUCK
    assert len(_errors(caplog)) == 4


def test_a_recent_change_is_not_standing_still():
    """A task that just stopped, or an issue that just joined, is between two of Muxxy's steps."""
    just = (LATER - timedelta(minutes=5)).isoformat()
    assert _stuck(LINKS, [_task("t-1", "canceled", status_changed_at=just)]) == []
    assert _stuck([*LINKS, _issue("jira:VL-3", "New", first_seen_at=just)], TASKS) == []
    assert _stuck(LINKS, TASKS, {**GOAL, "updated_at": just}) == [], "the goal was resumed just now"


# What the Task Manager and the sweep say of a task a person canceled (planner/aside.py).
GIVEN_UP = {"goal_ended": "", "standing": {"owner": "planner", "situation": "canceled", "reason": "it was canceled"}}


def test_a_goal_whose_every_task_was_canceled_asks_one_question_and_logs_no_error(caplog: pytest.LogCaptureFixture):
    """It cannot end, since it got nothing done, and nothing in it moves. A person canceled its tasks, so it is not stuck
    by any fault of Muxxy's, and what to do with the goal is asked once, not for each task."""
    caplog.set_level(logging.ERROR, logger="meta_harness.planner")
    links = [_issue(f"jira:VL-{n}", f"Fix {n}", f"t-{n}", set_aside="its task was canceled") for n in (1, 2)]
    tasks = [_task(f"t-{n}", "canceled", **GIVEN_UP) for n in (1, 2)]

    [need] = actions.for_goal(GOAL, links, tasks, now=READ)

    assert (need["action"], need["issues"]) == (actions.STUCK, ["jira:VL-1", "jira:VL-2"])
    assert need["what"] == actions.ALL_CANCELED
    assert [n["what"] for n in actions.for_goal(GOAL, links, tasks, now=LATER)] == [actions.ALL_CANCELED]
    assert _errors(caplog) == []
    # A goal that still watches its label waits for the next issue. One that stopped watching asks as any other does.
    watching = {**GOAL, "watch": {"stopped_at": None}}
    assert actions.for_goal(watching, links, tasks, now=LATER) == []
    stopped = {**GOAL, "watch": {"stopped_at": "2026-12-10T09:00:00+00:00"}}
    assert [n["what"] for n in actions.for_goal(stopped, links, tasks, now=LATER)] == [actions.ALL_CANCELED]
    # With one done, the goal ends, and nothing is asked.
    done = [_issue("jira:VL-1", "Fix 1", "t-1", state="closed"), links[1]]
    assert actions.for_goal(GOAL, done, [_task("t-1", "closed"), tasks[1]], now=LATER) == []


def test_a_goal_with_no_recorded_time_is_never_stuck():
    plain = {key: value for key, value in GOAL.items() if key != "updated_at"}
    links = [{key: value for key, value in link.items() if key != "first_seen_at"} for link in LINKS]
    tasks = [{"id": "t-1", "status": "canceled"}]
    assert _stuck(links, tasks, plain) == []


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
def test_nothing_is_stuck_while_a_task_runs_waits_its_turn_is_asked_or_waited_on(
    task: dict, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.ERROR, logger="meta_harness.planner")
    assert _stuck(LINKS, [task]) == []
    assert _errors(caplog) == []


def test_an_issue_a_system_outside_muxxy_holds_is_waited_on():
    held = _issue(
        "jira:VL-2", "Fix the login", held_reason="GitHub did not answer", held_kind="outside", held_system="github_api"
    )
    assert _stuck([LINKS[0], held], TASKS) == []


def test_only_open_work_of_an_active_goal_is_stuck():
    aside = [_issue("jira:VL-1", "Add a cache", "t-1", set_aside=True)]
    assert _stuck(aside, [_task("t-1", "failed", standing=SET_ASIDE)]) == [], "the goal goes on without it"
    assert _stuck([{**LINKS[0], "state": "closed"}], TASKS) == []
    for status in ("paused", "planning", "met", "canceled"):
        assert _stuck(LINKS, TASKS, {**GOAL, "status": status}) == [], status
    assert _stuck(LINKS, TASKS, {**GOAL, "plan_task_id": "t-9"}) == [], "its planner task is at work"


def test_the_need_and_its_sentence_without_names():
    assert actions.ASKS[actions.STUCK] == "Decide on stuck issues"
    said = actions.said({"action": actions.STUCK}, GOAL, None, None, None)
    assert said == "This goal is stuck: Muxxy has no next step for its open issues. Muxxy logged this as its own error."
    assert actions.stuck_said(["A", "B", "C"]).startswith("This goal is stuck: Muxxy has no next step for A, B and C.")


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
    assert _stuck(LINKS[:1], [_task("t-1", "failed", standing=WAITS_FOR_WORK, **NEEDS_WORK)]) == []


def test_a_goal_held_only_by_a_stale_wait_asks_for_it_or_shows_as_stuck():
    stale = _task("t-1", "failed", standing=STALE, **NEEDS_WORK)
    [need] = actions.for_goal(GOAL, LINKS[:1], [stale], now=LATER)
    assert (need["action"], need["task_id"]) == ("retry", "t-1"), "the person is asked, with Retry as the button"

    aside = _task("t-1", "failed", standing=SET_ASIDE, **NEEDS_WORK)
    [stuck] = _stuck(LINKS[:1], [aside], {**GOAL, "autonomy": "full"})
    assert stuck["issues"] == ["jira:VL-1"], "nothing asks for it and nothing moves it"


def test_a_goal_with_another_need_still_lists_its_stuck_issue(caplog: pytest.LogCaptureFixture):
    """A failed task asks its person to retry. The second issue has no task and nothing moves it."""
    caplog.set_level(logging.ERROR, logger="meta_harness.planner")
    tasks = [_task("t-1", "failed", standing=ASKED)]
    actions.for_goal(GOAL, LINKS, tasks, now=READ)
    found = actions.for_goal(GOAL, LINKS, tasks, now=LATER)

    assert [need["action"] for need in found] == ["retry", actions.STUCK]
    assert found[1]["issues"] == ["jira:VL-2"], "the issue the retry asks about is not stuck"
    assert [r.args for r in _errors(caplog)] == [("jira:VL-2", GOAL["id"])]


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
