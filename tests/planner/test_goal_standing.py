"""A goal's standing, from its current tasks and its needs (planner/goal_standing.py). These run without Postgres."""

from unittest.mock import Mock

import pytest

from meta_harness import said
from meta_harness.planner import goal_standing, needs
from meta_harness.planner.goal_standing import STATES
from meta_harness.supervisor import moves, rules
from meta_harness.supervisor.remedies import raise_limit

NEED = {"what": "Merge the pull request.", "ref": "github:o/r#1", "action": "merge", "task_id": "b"}


def _task(task_id: str, status: str, owner: str | None, situation: str = "x"):
    standing = (
        None
        if owner is None
        else {
            "owner": owner,
            "situation": situation,
            "reason": "why",
            "ask": "do",
            "since": "2026-11-12T10:00:00+00:00",
        }
    )
    return {"id": task_id, "title": f"Task {task_id}", "status": status, "standing": standing}


def _never() -> list[dict]:
    raise AssertionError("a goal whose work moves does not read its needs")


def test_an_active_goal_with_a_task_being_worked_is_moving_and_does_not_read_its_needs():
    found = goal_standing.of("active", [_task("a", "running", "workflow"), _task("b", "failed", "operator")], _never)
    assert (found["state"], found["moving"]) == ("moving", 1)


def test_a_goal_with_nothing_moving_waits_on_you_exactly_when_its_needs_ask_for_something():
    tasks = [_task("b", "failed", "operator"), _task("done", "closed", None), _task("gone", "canceled", "planner")]

    found = goal_standing.of("active", tasks, lambda: [NEED, {**NEED, "task_id": None, "action": "split"}])

    assert found["state"] == "needs_you"
    assert found["reason"] == "nothing in it is moving, and it needs you for 2 things"
    assert found["said"]["text"].startswith("Nothing in it is moving, and it needs you for 2 things.")
    asked_nothing = goal_standing.of("active", tasks, list)
    assert asked_nothing["state"] == "idle", "a task its needs do not ask about waits on nobody: its issue left"


def test_a_goal_that_is_not_running_is_held_and_says_how_to_start_it_and_an_ended_one_is_done():
    found = goal_standing.of("paused", [_task("a", "queued", "operator", "goal_not_active")], _never)
    assert (found["state"], found["reason"], found["ask"]) == (
        "held",
        "it is paused",
        "Resume the goal to let its tasks start.",
    )
    assert found["said"]["text"] == "It is paused. Resume the goal to let its tasks start."
    assert found["said"]["raw_by"] == "muxxy"
    assert "Raise its budget" in goal_standing.of("budget_exhausted", [], _never)["ask"]
    assert "Approve its plan" in goal_standing.of("planning", [], list)["ask"]
    for status in ("met", "canceled"):
        assert goal_standing.of(status, [_task("a", "failed", "operator")], _never)["state"] == "done"


@pytest.mark.parametrize(
    ("reason", "text"),
    [
        ("Too much spend", 'The Muxxy sysadmin stopped this goal for this reason: "Too much spend".'),
        (
            "It works on\n the wrong repo.",
            'The Muxxy sysadmin stopped this goal for this reason: "It works on the wrong repo."',
        ),
    ],
)
def test_a_goal_a_sysadmin_stopped_says_their_reason_in_the_notices_sentence_while_it_stays_paused(reason, text):
    found = goal_standing.of(
        "paused", [_task("a", "queued", "operator", "goal_not_active")], _never, sysadmin_stop=reason
    )
    assert found["state"] == "sysadmin_stopped" and found["state"] in STATES
    assert found["reason"] == said.sysadmin_stopped(reason)
    assert found["said"]["text"] == f"{text} Resume the goal to let its tasks start.", "one stop, the quote's own"
    # The sysadmin who reads another user's goal may not resume it: the line tells them no step to take.
    theirs = goal_standing.of("paused", [], _never, sysadmin_stop=reason, resumes=False)
    assert theirs["said"]["text"] == text and theirs["ask"] == ""
    assert goal_standing.of("active", [], list, sysadmin_stop=reason)["state"] != "sysadmin_stopped"


# What a planning goal says of itself while Muxxy writes its plan (stages.Plan.standing).
PLANNING = goal_standing.OfStage("approve_plan", said.stage("plan", "works"), said.stage("plan", "works"), "plan")
# The need of a plan that waits for its owner, as the list of needs serves it.
APPROVE = {"what": "The plan is ready. None of its tasks start until you approve it.", "action": "approve_plan"}


def test_a_goal_being_planned_waits_on_you_only_when_its_plan_does():
    waiting = goal_standing.of("planning", [], lambda: [{**APPROVE, "goal_id": "g"}], PLANNING)
    assert (waiting["state"], waiting["reason"], waiting["stage"]) == ("needs_you", APPROVE["what"], "plan")
    assert waiting["need"] == {"action": "approve_plan", "key": "approve_plan:g"}, "the line draws its button"
    assert goal_standing.of("planning", [], list)["state"] == "held"


def test_a_goal_whose_plan_muxxy_writes_says_so_and_what_comes_next():
    writing = goal_standing.of("planning", [], list, PLANNING)

    assert (writing["state"], writing["reason"], writing["ask"], writing["stage"]) == (
        "held",
        "Muxxy is writing the plan",
        "It shows on the Plan tab when it is ready, for you to approve.",
        "plan",
    )
    assert writing["need"] is None, "nothing to press"
    yolo = goal_standing.OfStage("approve_plan", said.stage("plan", "yolo"), said.stage("plan", "yolo"), "plan")
    assert goal_standing.of("planning", [], list, yolo)["ask"] == "Muxxy approves it itself, then starts its tasks."
    for state, reason in (("approving", "Muxxy is creating the plan's tasks"), ("reviewing", "a second model")):
        stage = goal_standing.OfStage("approve_plan", said.stage("plan", state), said.stage("plan", state), "plan")
        assert goal_standing.of("planning", [], list, stage)["reason"].startswith(reason)


def test_a_goal_with_nothing_left_is_idle_and_a_task_not_looked_at_yet_counts_as_moving():
    assert goal_standing.of("active", [_task("a", "closed", None)], list)["state"] == "idle"
    assert goal_standing.of("active", [_task("new", "queued", None)], _never)["state"] == "moving"
    assert all(
        goal_standing.of(s, [], list)["state"] in STATES for s in ("active", "paused", "planning", "stalled", "met")
    )


@pytest.mark.parametrize(
    "links",
    [
        [],
        [{"ref": "mh:i-1", "state": "closed"}],
        [{"ref": "mh:i-1", "state": "open", "split_into": ["mh:i-2"]}, {"ref": "mh:i-2", "state": "closed"}],
    ],
)
def test_a_watch_between_issues_stays_open_without_a_need(links: list[dict]) -> None:
    standing = goal_standing.of("active", [], list, watch_links=links)
    assert standing["state"] == "watching" and standing["state"] in STATES
    assert standing["said"]["text"] == "Watching for new issues."
    assert standing["need"] is None and not standing["ask"]


def test_a_watch_never_hides_a_need_or_hold() -> None:
    assert goal_standing.of("active", [], lambda: [NEED], watch_links=[])["state"] == "needs_you"
    held = goal_standing.of("active", [], list, left_to_sysadmin=lambda: needs.WORKFLOWS, watch_links=[])
    assert held["state"] == "waits_sysadmin"
    assert goal_standing.of("paused", [], _never, watch_links=[])["state"] == "held"
    assert goal_standing.of("active", [_task("a", "failed", "operator")], list, watch_links=[])["state"] == "idle"


WATCH = {"id": "g-1", "status": "active", "watch": {"since": "2026-12-01"}, "access": "read"}


@pytest.mark.parametrize(
    ("links", "expected"),
    [
        ([], "watching"),
        ([{"ref": "mh:i-1", "state": "open", "task_id": None}], "idle"),
        ([{"ref": "mh:i-1", "state": "open", "held_kind": "no_repo"}], "idle"),
    ],
)
def test_a_watch_checks_even_untasked_issues_from_the_same_read_as_its_needs(
    monkeypatch: pytest.MonkeyPatch, links: list[dict], expected: str
) -> None:
    rows = needs.GoalRows(links, None, [], True, None)
    read = Mock(return_value=rows)
    asked = Mock(return_value=[])
    monkeypatch.setattr(needs, "goal_rows", read)
    monkeypatch.setattr(needs, "of_goal", asked)
    monkeypatch.setattr(needs, "left_to_sysadmin", Mock(return_value=""))

    assert goal_standing.of_goal(WATCH, [], watch_interval=lambda: 300)["state"] == expected
    read.assert_called_once_with(WATCH)
    asked.assert_called_once_with(WATCH, [], rows=rows)


@pytest.mark.parametrize(
    ("change", "failed", "interval"),
    [
        ({"watch": {"stopped_at": "2026-12-02"}}, False, 300),
        ({"intake_at": "2026-12-02"}, False, 300),
        ({}, True, 300),
        ({}, False, 0),
    ],
)
def test_a_watch_that_stopped_is_planning_or_failed_never_says_it_is_waiting_for_issues(
    monkeypatch: pytest.MonkeyPatch, change: dict, failed: bool, interval: float
) -> None:
    monkeypatch.setattr(needs, "of_goal", Mock(return_value=[]))
    monkeypatch.setattr(needs, "left_to_sysadmin", Mock(return_value=""))
    standing = goal_standing.of_goal({**WATCH, **change}, [], sweep_failed=failed, watch_interval=lambda: interval)
    assert standing["state"] == "idle"


# The Task Manager's record of a task whose step it claims: a raise of a held task's limit, or a retry.
CLAIMS = {
    "raise": ({"owner": "supervisor", "situation": "budget_hold_raise", "reason": "it may be raised"}, "running"),
    "retry": ({"owner": "supervisor", "situation": "retry_due", "reason": "it failed outside"}, "failed"),
}


def _claimed(claim: str, late: bool) -> dict:
    """A task as the Task API serves it while the Task Manager claims its step, or once that is 2 minutes late."""
    record, status = CLAIMS[claim]
    record = {**record, "ask": None, "moves": [], "since": "2026-11-12T10:00:00+00:00"}
    task = {"id": claim, "title": f"Task {claim}", "status": status}
    if claim == "raise":
        manager = {"raising": False, "says": raise_limit.NOT_RAISED} if late else {"raising": True, "says": "x"}
        task |= {"waiting_on": "budget", "budget_request": {"for": "task", "manager": manager}}
    else:
        task["retry"] = {"coming": not late, "says": "", "until": None, "reason": rules.NOT_RETRIED if late else ""}
    return {**task, "standing": moves.served(record, task)}


@pytest.mark.parametrize("claim", sorted(CLAIMS))
def test_a_task_whose_claimed_step_ran_out_stops_moving_and_the_goal_waits_on_what_its_needs_ask(claim: str):
    assert goal_standing.of("active", [_claimed(claim, late=False)], _never)["state"] == "moving"
    late = goal_standing.of("active", [_claimed(claim, late=True)], lambda: [{**NEED, "task_id": claim}])
    assert (late["state"], late["moving"]) == ("needs_you", 0)


# What a goal in its improve stage says of itself (stages.Improve.standing).
IMPROVING = goal_standing.OfStage(
    "improve_again", said.stage("improve", "waits"), said.stage("improve", "works"), "improve"
)


def test_a_reviewing_goal_says_what_its_tasks_need_and_that_it_is_fixing_its_document():
    fix = _task("b", "ready", "operator", "improve_merge_held")

    waiting = goal_standing.of("reviewing", [fix], lambda: [{**NEED, "action": "retry"}], IMPROVING)

    assert (waiting["state"], waiting["reason"]) == ("needs_you", NEED["what"]), "the banner says what the list asks"
    assert waiting["need"] == {"action": "retry", "key": "retry:b"}, "and draws its button"
    two = goal_standing.of(
        "reviewing", [fix, _task("c", "ready", "operator")], lambda: [NEED, {**NEED, "task_id": "c"}]
    )
    assert (two["state"], two["reason"]) == ("needs_you", "it needs you for 2 things")
    fixing = goal_standing.of("reviewing", [_task("b", "running", "workflow")], list, IMPROVING)
    assert (fixing["state"], fixing["reason"], fixing["stage"]) == (
        "held",
        "Muxxy is fixing the document in a pull request",
        "improve",
    )
    asked = goal_standing.of("reviewing", [], lambda: [{"action": "improve_again"}], IMPROVING)
    assert (asked["state"], asked["reason"]) == ("needs_you", "the document's fix did not land"), "its stage's need"
    assert goal_standing.of("reviewing", [], list)["reason"] == said.REVIEWING_HELD[0]


def test_a_fix_that_waits_for_its_merge_says_so_and_names_the_merge_whose_button_the_line_draws():
    fix = _task("b", "ready", "operator", "improve_merge_held")
    pull = goal_standing.OfStage(
        "improve_again",
        said.stage("improve", "waits"),
        said.stage("improve", "pull", 1858),
        "improve",
        said.stage("improve", "merge", 1858),
    )

    waiting = goal_standing.of("reviewing", [fix], lambda: [NEED], pull)

    assert (waiting["state"], waiting["stage"]) == ("needs_you", "improve")
    assert waiting["said"]["text"] == (
        "Muxxy's fix of the document waits for you to merge pull request #1858. "
        "Once it merges, Muxxy reviews the document again."
    )
    assert waiting["need"] == {"action": "merge", "key": "merge:b"}
    two = goal_standing.of(
        "reviewing", [fix, _task("c", "ready", "operator")], lambda: [NEED, {**NEED, "task_id": "c"}]
    )
    assert two["need"] is None, "with two, the line names neither: Needs you lists them"
