"""What a goal that asks nobody goes on without (planner/aside.py), and when it is met all the same."""

import pytest

from meta_harness.planner import aside, issue_task

from .test_goal_met import Tasks, Tracker, _check, _goal, _issue, store  # noqa: F401 - a fixture

STUCK = {"id": "t-1", "status": "failed", "standing": {"situation": "set_aside", "reason": "every try failed"}}
YOLO = {"id": "g-1", "autonomy": "yolo"}


def _link(ref: str = "a", **fields) -> dict:
    return {"ref": ref, "state": "open", **fields}


@pytest.mark.parametrize("level", ["full", "yolo"])
def test_a_task_out_of_tries_and_an_issue_held_for_a_person_are_set_aside_with_why(level):
    goal = {"autonomy": level}
    assert aside.why(_link(task_id="t-1"), STUCK, goal) == "every try failed"
    assert aside.why(_link(held_reason="it is the same work as #4"), None, goal) == "it is the same work as #4"
    assert aside.why(_link(refused_reason="no checks"), None, goal) == "no checks"


CANCELED = {
    "id": "t-1",
    "status": "canceled",
    "status_reason": "canceled from the console",
    "goal_ended": "",
    "standing": {"owner": "planner", "situation": "canceled", "reason": "the task was canceled"},
}


@pytest.mark.parametrize("level", ["ask", "standard", "full", "yolo"])
def test_an_issue_whose_task_was_canceled_is_gone_on_without_at_every_level(level):
    assert aside.why(_link(task_id="t-1"), CANCELED, {"autonomy": level}) == "its task was canceled"
    closed = {**CANCELED, "status_reason": "its pull request was closed without merging"}
    assert aside.why(_link(task_id="t-1"), closed, {"autonomy": level}) == "its task was canceled"


@pytest.mark.parametrize(
    "task",
    [
        {**CANCELED, "standing": {"owner": "operator", "situation": "stopped_by_switch"}},
        {**CANCELED, "standing": {"owner": "operator", "situation": "canceled_with_pull_request"}},
        {**CANCELED, "standing": None},
        {**CANCELED, "standing": {**CANCELED["standing"], "pull_unread": True}},
        {**CANCELED, "goal_ended": "canceled"},
        {**CANCELED, "goal_ended": "met"},
        {key: value for key, value in CANCELED.items() if key != "goal_ended"},
        {**CANCELED, "status": "queued"},
        {
            **CANCELED,
            "status_changed_at": "2026-12-10T10:00:00+00:00",
            "standing": {**CANCELED["standing"], "checked_at": "2026-12-10T09:00:00+00:00"},
        },
    ],
    ids=[
        *("kill_switch", "open_pull_request", "not_looked_at", "pull_request_unread", "goals_cancel"),
        *("goal_completed", "task_service_of_before", "back_at_work", "changed_since_read"),
    ],
)
def test_a_canceled_task_somebody_still_has_to_answer_for_is_not_gone_on_without(task):
    assert aside.why(_link(task_id="t-1"), task, {"autonomy": "standard"}) is None


def test_a_goals_tasks_are_read_only_when_something_may_be_set_aside():
    standard = {"autonomy": "standard"}
    assert not aside.may_note(standard, [_link(), {**_link(task_id="t-1"), "state": "closed"}])
    assert aside.may_note(standard, [_link(task_id="t-1")])
    assert aside.may_note(standard, [_link(set_aside="every try failed")])
    assert aside.may_note(YOLO, [])


def test_nothing_is_set_aside_where_a_person_is_asked_or_the_work_goes_on():
    for level in ("ask", "standard"):
        assert aside.why(_link(task_id="t-1"), STUCK, {"autonomy": level}) is None
    working = {**STUCK, "standing": {"situation": "working", "reason": "the task is running"}}
    assert aside.why(_link(task_id="t-1"), working, YOLO) is None
    assert aside.why(_link(task_id="t-1"), None, YOLO) is None, "a task not looked at yet is not stuck"
    assert aside.why(_link(), None, YOLO) is None, "it has not started, and nothing holds it"
    closed = {**_link(held_reason="x"), "state": "closed"}
    for other in (closed, _link(held_reason="x", dropped=True), _link(held_reason="x", split_into=["b"])):
        assert aside.why(other, None, YOLO) is None


def test_a_set_aside_task_that_muxxy_moves_at_yolo_keeps_no_set_aside_reason():
    """At YOLO the next pass takes the move left on a task set aside, such as once its goal resumes: the reason
    it was set aside goes with it."""
    from meta_harness.supervisor.rules import Facts, decide

    taken = decide(Facts("review_unresolved", "ended", "open", "active", autonomy="yolo"))
    assert taken.owner == "supervisor"
    standing = {"owner": taken.owner, "situation": taken.situation, "reason": taken.reason}
    moved = {"id": "t-1", "status": "review_unresolved", "standing": standing}
    assert aside.why(_link(task_id="t-1", set_aside="every try failed"), moved, YOLO) is None


def test_access_only_a_person_can_give_is_asked_for_and_never_set_aside():
    from pathlib import Path

    assert aside.why(_link(held_reason=f"it changes ci.yml, and {aside.ACCESS}: reconnect"), None, YOLO) is None
    assert aside.ACCESS in Path(issue_task.__file__).read_text(), "the hold's words and this must stay the same"


async def test_a_goal_is_met_without_what_it_set_aside_and_says_how_much(store):  # noqa: F811
    store["links"] = [{"ref": "a", "state": "closed"}, _link("b", set_aside="every try failed", task_id="t-1")]
    result, events = await _check(_goal(), tasks=Tasks([{"id": "t-1", "status": "review_unresolved"}]))
    assert result.met
    assert events.events[1][1]["reason"] == "it finished what it could and set 1 issue aside"


async def test_work_that_goes_on_beside_what_is_set_aside_keeps_the_goal_open(store):  # noqa: F811
    store["links"] = [{"ref": "a", "state": "closed"}, _link("b", set_aside="why", task_id="t-1")]
    running = [{"id": "t-1", "status": "review_unresolved"}, {"id": "t-2", "status": "running"}]
    result, _ = await _check(_goal(), tasks=Tasks(running))
    assert not result.met
    store["links"].append(_link("c"))
    result, _ = await _check(_goal())
    assert not result.met, "an issue it has still to do"


async def test_a_goal_that_got_nothing_done_is_never_met(store):  # noqa: F811
    store["links"] = [_link("a", set_aside="why"), _link("b", set_aside="why")]
    result, _ = await _check(_goal())
    assert not result.met and store["updates"] == []
    assert aside.nothing_done(store["links"])
    assert not aside.nothing_done([*store["links"], {"ref": "c", "state": "closed"}])
    assert not aside.nothing_done([_link("a")])


async def test_an_issue_set_aside_does_not_keep_the_goal_open_by_its_label(store):  # noqa: F811
    held = {**_link(_issue(5).ref, set_aside="a copy"), "goal_id": _goal()["id"]}
    store["links"] = [{"ref": "a", "state": "closed"}, held]
    store["others"] = {held["ref"]: held}
    result, _ = await _check(_goal(), tracker=Tracker([_issue(5)]))
    assert result.met


def test_a_large_issue_muxxy_could_not_split_is_set_aside_and_one_it_could_not_make_ready_waits_for_its_plan():
    large = "it is too large for one run, and Muxxy could not split it: no parts. Press Split, or Run as one task"
    assert aside.why(_link(held_reason=large, held_kind="size"), None, YOLO) == large
    gaps = "Muxxy could not fill in what it lacks: busy. It tries again at 10:20 UTC, or you can add it yourself"
    assert aside.why(_link(held_reason=gaps, held_kind="gaps"), None, YOLO) is None, "the next sweep has it planned"
    for kind, reason in (("size", large), ("gaps", gaps)):
        assert aside.why(_link(held_reason=reason, held_kind=kind), None, {"autonomy": "standard"}) is None


async def test_a_set_aside_task_that_is_at_work_again_keeps_the_goal_open(store):  # noqa: F811
    store["links"] = [{"ref": "a", "state": "closed"}, _link("b", set_aside="why", task_id="t-1")]
    result, _ = await _check(_goal(), tasks=Tasks([{"id": "t-1", "status": "queued"}]))
    assert not result.met
