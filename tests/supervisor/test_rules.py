"""The supervisor's rules: every open task has someone who has it. These run without Postgres."""

import itertools
from collections.abc import Iterator

import pytest

from meta_harness import outside, said
from meta_harness.supervisor import failures, moves, pulls, rules
from meta_harness.supervisor.rules import (
    ACTIONS,
    ON_THE_PAGE,
    DEPENDENCIES,
    FAILURES,
    GOALS,
    MERGEABLE,
    OPEN_STATUSES,
    OWNERS,
    PULLS,
    SWEPT,
    WAITING_ON,
    WORKFLOWS,
    Facts,
    decide,
)
from meta_harness.tasks import store as task_store


def _with(facts: Facts, **changes: object) -> Facts:
    """The facts with some changed: `dataclasses.replace` without its checks. The tests walk millions of
    combinations, and replace's checks took most of their time, past CI's two-minute limit on a busy runner."""
    changed = object.__new__(Facts)
    changed.__dict__.update(facts.__dict__, **changes)
    return changed


def _base(goal: str) -> Iterator[Facts]:
    """Every combination of the facts every task has, for a goal that stands this way. How a pull request stands for
    a merge, and the supervisor's tries and waits, are read only for a parked task with an open pull request, so they
    are varied only there."""
    flags = (False, True)
    for status, workflow, pull, waiting_on, cancel, admitted, auto_merge in itertools.product(
        OPEN_STATUSES, WORKFLOWS, PULLS, WAITING_ON, flags, flags, flags
    ):
        base = Facts(status, workflow, pull, goal, waiting_on, cancel, admitted, auto_merge)
        if status in ("ready", "review_unresolved") and pull == "open":
            for how, left, stale in itertools.product(MERGEABLE, flags, flags):
                yield _with(base, mergeable=how, drives_left=left, stale=stale)
        else:
            yield base


def _every(goal: str) -> Iterator[Facts]:
    """Every combination of facts for a goal that stands this way, one at a time. Built as one list they held
    millions, 4 GB for each test that read it: two such tests on parallel workers in a 6 GB sandbox were killed
    (2026-11-29). One test walks them, once for each goal, since a walk of every goal's took 28 seconds alone and
    passed the two-minute limit on a busy runner (2026-12-21)."""
    flags = (False, True)
    yield from _base(goal)
    # Whether a failure was the system's, and when, is read only for a failed or unresolved task.
    for facts in _base(goal):
        if facts.status in ("failed", "review_unresolved"):
            for kind, due, old, strong, again, clean in itertools.product(FAILURES, flags, flags, flags, flags, flags):
                yield _with(
                    facts,
                    failure=kind,
                    retry_due=due,
                    failed_long_ago=old,
                    stronger_left=strong,
                    fix_again_left=again,
                    clean_review=clean and facts.status == "review_unresolved",
                )
    # Where its dependencies stand is read only for a blocked task.
    for facts in _base(goal):
        if facts.status == "blocked":
            for how in DEPENDENCIES:
                yield _with(facts, dependency=how, blocker="o/r#7")
    # Whether its spend limit may be raised is read only for a task held for budget.
    for facts in _base(goal):
        if facts.waiting_on == "budget":
            yield _with(facts, raise_left=True)
    # Whether GitHub Actions is down, and the wait for and restart of required checks that never started, are
    # read only for a pull request whose required checks are missing.
    for facts in _base(goal):
        if facts.mergeable == "checks_missing":
            for down, long, restarted in itertools.product(flags, flags, flags):
                yield _with(facts, actions_down=down, missing_long=long, checks_restarted=restarted, number=903)


def test_the_rules_cover_every_status_a_task_can_be_left_in():
    """A status added to the task service with no rule here fails this test: no task is left with no one."""
    assert set(OPEN_STATUSES) == set(task_store.TRANSITIONS) - {"closed"}
    assert set(WAITING_ON) == {"", *task_store.WAITING_ON}


def _owned_rightly(facts: Facts, decision) -> None:
    """Every decision has an owner who acts on it: an operator is told what to do, the supervisor does something,
    an outside system names itself and nobody is asked, and the others neither ask nor act."""
    assert decision.owner in OWNERS, facts
    assert decision.situation and decision.reason, facts
    if decision.owner == "operator":
        assert decision.ask, f"{facts}: an operator has it and is not told what to do"
        assert not decision.action
    elif decision.owner == "supervisor":
        assert decision.action in ACTIONS, f"{facts}: the supervisor has it and does nothing"
    elif decision.owner == "outside":
        assert decision.action == "wait" and decision.system and not decision.ask and not decision.moves, facts
    else:
        assert not decision.ask and not decision.action, facts


def _driven(facts: Facts, decision) -> None:
    """No task is left to a driver that is not there."""
    if decision.owner == "workflow":
        assert facts.workflow == "running", f"{facts}: left to a workflow that is gone or cannot be asked"
    if decision.owner == "scheduler":
        assert facts.status == "queued" and facts.goal in ("none", *SWEPT), facts
    if decision.owner == "planner" and facts.status in ("blocked", "ready", "review_unresolved"):
        # A parked task of a canceled goal, or of an issue its goal no longer holds, is left to nobody: nothing
        # more is done for it.
        ended = decision.situation == "goal_ended" and facts.goal in rules.STOPPED
        assert facts.goal in SWEPT or ended, f"{facts}: left to a sweep that does not cover its goal"


def _asked_with_a_button(decision) -> None:
    """A person is asked only for a decision that is theirs, and each ask comes with the button that acts on it:
    reading is never the action (docs/technical-design.md, How Muxxy decides)."""
    if decision.owner != "operator":
        return
    assert decision.moves or decision.situation in ON_THE_PAGE, f"{decision.situation}: an ask with no button"
    assert not decision.ask.startswith("Open"), f"{decision.situation}: {decision.ask}"


def _offered_rightly(facts: Facts, decision: rules.Decision) -> None:
    """Every move offered is a known one, only an operator is offered any, and none is a merge that cannot be done."""
    assert set(decision.moves) <= set(moves.MOVES), f"{facts}: {decision.moves}"
    if decision.owner != "operator":
        assert decision.moves == (), f"{facts}: moves offered to {decision.owner}"
    assert "merge_as_is" not in decision.moves or facts.mergeable != "conflict", (
        f"{facts}: a pull request that conflicts cannot merge as it is"
    )


def _step_owned_rightly(facts: Facts, decision: rules.Decision, seen: set[tuple[str, str]]) -> None:
    """The step a task's page names is owned by whoever the rules gave the task to. The step is worked out from the
    owner and the situation alone, so each pair is served once: `seen` holds the pairs the walk has checked."""
    if (decision.owner, decision.situation) in seen:
        return
    seen.add((decision.owner, decision.situation))
    standing = {"owner": decision.owner, "situation": decision.situation, "moves": list(decision.moves)}
    served = moves.served(standing, {"status": facts.status, "waiting_on": facts.waiting_on})
    assert served is not None, decision.situation
    assert served["step"]["owner"] == decision.owner, decision.situation
    assert served["step"]["name"], decision.situation


@pytest.mark.parametrize("goal", GOALS)
def test_every_combination_of_facts_has_an_owner_a_driver_and_for_a_person_a_button(goal):
    """The one walk over every combination of facts, with each check on each decision. Three walks of the same
    millions of decisions took three times as long, and pushed the coverage check past its limit (2026-12-02). So a
    new check of every decision is a function called here, and no test walks them again."""
    seen: set[tuple[str, str]] = set()
    for facts in _every(goal):
        decision = decide(facts)
        _owned_rightly(facts, decision)
        _driven(facts, decision)
        _asked_with_a_button(decision)
        _offered_rightly(facts, decision)
        _step_owned_rightly(facts, decision, seen)


def test_a_run_that_waits_for_a_free_sandbox_is_the_workflows_and_asks_nobody():
    for goal in ("active", "paused", None):
        held = decide(Facts("running", "running", goal=goal, waiting_on="sandbox"))
        assert (held.owner, held.situation, held.action) == ("workflow", "waiting_for_sandbox", ""), goal


def test_a_running_task_with_no_workflow_is_recovered_whatever_it_was_waiting_on():
    for workflow in ("ended", "none"):
        for waiting_on in WAITING_ON:
            for status in ("running", "taken_over"):
                decision = decide(Facts(status, workflow, waiting_on=waiting_on, cancel_requested=True))
                assert (decision.owner, decision.action) == ("supervisor", "recover")
    assert decide(Facts("running", "running")).owner == "workflow"
    unknown = decide(Facts("running", "unknown"))
    assert (unknown.owner, unknown.system, unknown.action) == ("outside", "temporal", "wait"), (
        "an unreachable Temporal moves no one, and is nobody's to act on"
    )
    assert decide(Facts("running", "running", waiting_on="budget")).situation == "budget_hold"


def test_a_queued_task_the_scheduler_started_and_lost_is_recovered_and_one_not_started_is_the_schedulers():
    assert decide(Facts("queued", "ended", goal="active", admitted=True)).action == "recover"
    assert decide(Facts("queued", "none", goal="active", admitted=True)).action == "recover"
    assert decide(Facts("queued", "running", goal="active", admitted=True)).owner == "workflow"
    assert decide(Facts("queued", goal="active")).owner == "scheduler"
    paused = decide(Facts("queued", goal="paused"))
    assert paused.owner == "operator" and "Resume the goal" in paused.ask


@pytest.mark.parametrize("status", ["queued", "blocked"])
def test_a_task_of_a_goal_reviewing_its_document_waits_for_the_review_with_its_own_kind(status):
    decision = decide(Facts(status, goal="reviewing"))

    assert (decision.owner, decision.situation, decision.kind) == ("operator", "goal_not_active", "goal_reviewing")
    assert decision.ask == rules.REVIEWING_ASK == said.KINDS["goal_reviewing"].next
    assert said.KINDS["goal_reviewing"].what == "The task's goal is still reviewing its document."
    assert decision.facts == {"goal": "reviewing"}


def test_a_task_of_an_ended_goal_that_has_not_started_is_canceled():
    for status in ("queued", "blocked"):
        for goal in ("canceled", "met"):
            decision = decide(Facts(status, goal=goal))
            assert (decision.owner, decision.action) == ("supervisor", "cancel_for_goal")
    assert decide(Facts("blocked", goal="active")).owner == "planner"
    assert decide(Facts("blocked")).owner == "operator", "a blocked task of no goal is released by no sweep"


def test_a_parked_task_whose_pull_request_ended_is_ended_by_the_sweep_or_by_the_supervisor():
    for status in ("ready", "review_unresolved"):
        for pull in ("merged", "closed"):
            assert decide(Facts(status, pull=pull, goal="active")).owner == "planner"
            for goal in ("none", "paused", "stalled", "met", "canceled", "planning"):
                decision = decide(Facts(status, pull=pull, goal=goal))
                assert (decision.owner, decision.action) == ("supervisor", "end_at_pull_request"), goal
    ready = decide(Facts("ready", pull="open", goal="active"))
    assert ready.owner == "operator" and ready.ask.startswith("Merge its pull request")
    assert "does not merge pull requests itself" in ready.reason
    assert decide(Facts("ready", pull="unknown", goal="none")).owner == "operator", "no one is moved on an unknown"


def _ready(how: str, **facts) -> Facts:
    return Facts("ready", pull="open", goal="active", auto_merge=True, mergeable=how, **facts)


def test_a_ready_task_of_a_goal_that_merges_by_itself_is_seen_through_its_merge():
    assert pulls.MERGEABLE == MERGEABLE
    assert (decide(_ready("clean")).owner, decide(_ready("clean")).action) == ("supervisor", "merge")
    conflict = decide(_ready("conflict"))
    assert (conflict.action, conflict.situation) == ("merge", "merge_conflict"), "the merge step fixes a conflict"
    assert decide(_ready("checks_failed")).action == "review", "failed checks go back through the review loop"
    for how in ("checks_pending", "unknown"):
        assert (decide(_ready(how)).owner, decide(_ready(how)).action) == ("supervisor", "wait")
        stale = decide(_ready(how, stale=True))
        assert stale.owner == "operator" and "has not changed in a day" in stale.reason
    blocked = decide(_ready("blocked"))
    assert blocked.owner == "operator" and "approval" in blocked.ask


def test_a_held_merge_is_asked_for_again_where_the_goal_merges_by_itself_once_per_commit():
    """Asking for it has another model review it for security. Held at that commit all the same, it is a
    person's."""
    held = _with(_ready("clean", held=failures.HELD_OPERATOR), auto_merge=True)
    assert (decide(held).owner, decide(held).action) == ("supervisor", "merge")
    again = decide(_with(held, merge_refused_at_head=True))
    assert (again.owner, again.situation) == ("operator", "merge_held")


def test_a_ready_task_held_for_an_operator_is_a_persons_where_a_person_merges():
    """Its pull request changes files that run with the control plane's authority."""
    for how in ("clean", "conflict", "checks_failed", "checks_pending"):
        held = decide(_with(_ready(how, held=failures.HELD_OPERATOR), auto_merge=False))
        assert (held.owner, held.situation, held.action) == ("operator", "merge_held", "")
        assert "Merge on the task's page" in held.ask
    assert moves.ranked("merge_held", _ready("clean", held=failures.HELD_OPERATOR)) == ("merge", "open_pull_request")


@pytest.mark.parametrize("autonomy", ["ask", "standard", "full", "yolo"])
def test_a_merge_a_security_review_refused_twice_is_a_persons_at_every_level(autonomy):
    """Sent back, it is refused again: one task was, through 13 runs. Nothing retries it, starts it over or sets
    it aside, and reading the change comes before Merge, so Unstick leaves it."""
    from meta_harness.planner import unstick_api

    for how in ("clean", "conflict", "checks_failed"):
        facts = _with(_ready(how, security_refused=True), auto_merge=True, autonomy=autonomy)
        asked = decide(facts)
        assert (asked.owner, asked.situation, asked.action) == ("operator", "security_refused", "")
        assert asked.kind == "security_refused" and "press Merge" in asked.ask
    first = moves.ranked("security_refused", facts)[0]
    assert first == "open_pull_request" and first not in unstick_api.STEPS


@pytest.mark.parametrize("autonomy", ["ask", "standard", "full", "yolo"])
@pytest.mark.parametrize("how", [how for how in MERGEABLE if how not in rules.REVIEW_STATES])
def test_a_ready_task_no_model_reviewed_is_a_persons_to_merge_at_every_level(autonomy, how):
    """It once merged by itself: every ready task was taken to have passed its review. A pull request that waits for a
    reviewer on GitHub waits for them first (tests/supervisor/test_waits_for_review.py)."""
    auto = autonomy in ("full", "yolo")
    facts = _with(_ready(how, unreviewed=True, autonomy=autonomy), auto_merge=auto)
    waits = decide(facts)
    assert (waits.owner, waits.situation, waits.action) == ("operator", "merge_unreviewed", "")
    assert "no model could review" in waits.reason and "press Merge" in waits.ask
    assert moves.ranked(waits.situation, facts) == ("open_pull_request", "merge")


def test_a_clean_pull_request_is_merged_whatever_the_tries_and_once_per_commit():
    merged = decide(_ready("clean", drives_left=False, head="95e21b3cb083aaaa"))
    assert (merged.owner, merged.action, merged.situation) == ("supervisor", "merge", "merge_due")
    assert merged.reason.endswith("at 95e21b3cb083"), "the commit is in the reason, so the ledger knows it was asked"
    refused = decide(_ready("clean", head="95e21b3cb083aaaa", merge_refused_at_head=True))
    assert (refused.owner, refused.situation) == ("operator", "merge_refused")
    assert moves.ranked("merge_refused", _ready("clean")) == ("merge", "open_pull_request")
    assert failures.from_words(
        '405: {"message":"Required status check \\"zero-cost\\" is in progress."}'
    ).merge_waits_on_checks
    assert not failures.from_words("405: At least 1 approving review is required").merge_waits_on_checks


def test_a_pull_request_going_nowhere_is_started_over_on_the_current_base_once_before_anyone_is_asked():
    """On 2026-11-22 three tasks sat unresolved behind conflicts their fix runs had not resolved, their tries
    used up, and six more waited on them: each needed a person to press Start over."""
    conflicted = Facts(
        "review_unresolved", pull="open", goal="active", mergeable="conflict", drives_left=False, start_over_left=True
    )
    over = decide(conflicted)
    assert (over.owner, over.action, over.situation) == ("supervisor", "start_over", "review_unresolved_conflict")
    # The reason says why. What the Task Manager then does is added once, where the task's status is written:
    # the two together once read "so it is started over…, so the Task Manager started it over…".
    assert "conflicts with the default branch" in over.reason and "started over" not in over.reason
    # A review that never came clean, with its fix rounds and its stronger model used: the same last step.
    spent = Facts("review_unresolved", pull="open", goal="active", mergeable="clean", start_over_left=True)
    assert decide(spent).action == "start_over"
    # A ready task whose conflict the fix runs did not resolve.
    assert decide(_ready("conflict", drives_left=False, start_over_left=True)).action == "start_over"

    # Once is all: after it, the task is an operator's, as before.
    assert decide(_with(conflicted, start_over_left=False)).owner == "operator"
    assert decide(_ready("conflict", drives_left=False)).situation == "merge_tries_used"
    # Tries it still has come first: a start-over is the last step, not the first.
    assert decide(_with(conflicted, drives_left=True)).action == "review"
    # A goal that asks first is offered it as the first button.
    asked = decide(_with(conflicted, autonomy="ask"))
    assert asked.owner == "operator" and asked.moves[0] == "start_over" and "start it over" in asked.ask
    # Not for a goal that is not being worked.
    assert decide(_with(conflicted, goal="paused")).action != "start_over"


def test_a_canceled_goal_asks_nothing_of_the_operator_and_stops_what_still_runs():
    """On 2026-11-22 a goal was canceled and the Overview still said 11 of its tasks needed the operator: one
    waited on a budget nobody would raise, and the rest had failed or were parked."""
    held = Facts("running", workflow="running", goal="canceled", waiting_on="budget", over_ceiling=True)
    stopped = decide(held)
    assert (stopped.owner, stopped.action, stopped.situation) == ("supervisor", "cancel_for_goal", "goal_ended")
    assert decide(Facts("running", workflow="running", goal="canceled")).action == "cancel_for_goal"
    assert decide(_with(held, cancel_requested=True)).owner == "workflow", "asked once, not each pass"
    for status in ("ready", "review_unresolved"):
        for how in ("clean", "conflict", "unknown"):
            parked = decide(Facts(status, pull="open", goal="canceled", auto_merge=True, mergeable=how))
            assert (parked.owner, parked.action, parked.moves) == ("planner", "", ()), (status, how)
            assert "its pull request stays open" in parked.reason
    assert decide(Facts("failed", goal="canceled")).owner == "planner"
    assert decide(Facts("canceled", pull="open", goal="canceled")).owner == "planner"
    # A task canceled by itself, in a goal still going, leaves its open pull request to the operator as before.
    assert decide(Facts("canceled", pull="open", goal="active")).owner == "operator"
    # Whether it left one is not known until GitHub answers, and its goal waits for that (planner/aside.py).
    assert decide(Facts("canceled", pull="unknown", goal="active")).facts == {"pull_unread": True}
    assert not decide(Facts("canceled", pull="none", goal="active")).facts
    # A goal completed by hand lets its running tasks finish, as its own dialog says.
    assert decide(Facts("running", workflow="running", goal="met")).owner == "workflow"


def test_a_task_nobody_has_is_said_to_be_over_not_the_planners():
    """Its record names the planner, whose sweep closes what is left of a goal. A reader was told 'the Goal
    Planner has it' of a canceled goal's task, which nobody has."""
    from meta_harness.supervisor.rules import over

    for facts in (
        Facts("canceled", goal="canceled"),
        Facts("canceled", pull="open", goal="canceled"),
        Facts("failed", goal="canceled"),
        Facts("ready", pull="open", goal="canceled"),
    ):
        decision = decide(facts)
        assert over(decision.owner, decision.situation), facts
    # A task the planner's sweep will move, and one the supervisor is stopping, are somebody's.
    waiting = decide(Facts("blocked", goal="active"))
    assert waiting.owner == "planner" and not over(waiting.owner, waiting.situation)
    stopping = decide(Facts("running", workflow="running", goal="canceled"))
    assert not over(stopping.owner, stopping.situation)


def test_a_hold_no_raise_can_lift_is_ended_not_waited_out():
    held = Facts("running", workflow="running", goal="active", waiting_on="budget", over_ceiling=True)
    ended = decide(held)
    assert (ended.owner, ended.action, ended.situation) == ("supervisor", "end_hold", "budget_hold_ceiling")
    # A goal that asks first leaves it to the operator, who is told why and what to do.
    asked = decide(_with(held, autonomy="ask"))
    assert (asked.owner, asked.situation) == ("operator", "budget_hold_ceiling")
    assert "End the task" in asked.ask and "cannot be raised" in asked.reason
    # A paused goal's task waits for the resume, when Muxxy ends the hold itself (VL-15209).
    # A paused goal's task held at its limit still asks: it keeps its slot and its repo-area lock while it waits.
    held_paused = decide(_with(held, goal="paused"))
    assert (held_paused.owner, held_paused.situation) == ("operator", "budget_hold_ceiling")
    # A raise that can be made still comes first.
    assert decide(_with(held, over_ceiling=False, raise_left=True)).action == "raise_limit"


def test_the_supervisors_own_tries_are_bounded_and_then_an_operator_is_asked():
    for how in ("conflict", "checks_failed"):
        spent = decide(_ready(how, drives_left=False))
        assert spent.owner == "operator" and spent.situation == "merge_tries_used"
        assert "as often as it may" in spent.reason


def test_a_goal_that_does_not_merge_by_itself_or_is_not_swept_leaves_its_ready_tasks_to_an_operator():
    assert decide(Facts("ready", pull="open", goal="active", mergeable="clean")).owner == "operator"
    for goal in ("paused", "stalled", "none"):
        assert decide(Facts("ready", pull="open", goal=goal, auto_merge=True, mergeable="clean")).owner == "operator"
    unresolved = decide(Facts("review_unresolved", pull="open", goal="active", auto_merge=True, mergeable="clean"))
    assert unresolved.owner == "operator", "a review that did not come clean is a person's call"


def test_how_a_pull_request_stands_for_a_merge_is_read_from_the_code_host():
    assert pulls.mergeable({"mergeable": False, "mergeable_state": "dirty"}, "passed") == "conflict"
    assert pulls.mergeable({"mergeable": True, "mergeable_state": "clean"}, "failed") == "checks_failed"
    assert pulls.mergeable({"mergeable": True, "mergeable_state": "blocked"}, "pending") == "checks_pending"
    assert pulls.mergeable({"mergeable": True, "mergeable_state": "blocked"}, "none") == "checks_pending", (
        "required checks that have not been created yet"
    )
    assert pulls.mergeable({"mergeable": True, "mergeable_state": "blocked"}, "passed") == "blocked"
    for state in ("clean", "unstable", "has_hooks", "behind"):
        assert pulls.mergeable({"mergeable": True, "mergeable_state": state}, "passed") == "clean"
    assert pulls.mergeable({"mergeable": None, "mergeable_state": "unknown"}, "passed") == "unknown"
    assert pulls.mergeable({"mergeable": True, "mergeable_state": "clean", "draft": True}, "passed") == "blocked"


def test_a_failure_on_the_systems_side_is_retried_after_a_wait_and_the_tasks_own_is_a_persons():
    for goal in ("none", "active", "budget_exhausted"):
        due = decide(Facts("failed", goal=goal, failure="transient", retry_due=True))
        assert (due.owner, due.action) == ("supervisor", "retry"), goal
        waiting = decide(Facts("failed", goal=goal, failure="transient"))
        assert (waiting.owner, waiting.action, waiting.situation) == ("supervisor", "wait", "retry_waiting")
    own = decide(Facts("failed", goal="active", failure="permanent", retry_due=True))
    assert own.owner == "operator" and "every step it takes by itself" in own.reason
    used = decide(Facts("failed", goal="active", failure="transient", retry_due=True, drives_left=False))
    assert used.owner == "operator" and used.situation == "failed_retries_used"
    old = decide(Facts("failed", goal="active", failure="transient", retry_due=True, failed_long_ago=True))
    assert old.owner == "operator" and old.situation == "failed_long_ago"
    # Once the goal resumes Muxxy retries it itself, so a paused goal's task asks only for the resume (VL-15209).
    paused = decide(Facts("failed", goal="paused", failure="transient", retry_due=True))
    assert paused.kind == rules.PAUSED_WAITS and paused.ask == "Resume the goal, and Muxxy goes on with it."
    assert decide(Facts("failed", goal="canceled", failure="transient", retry_due=True)).owner == "planner"


def test_a_review_loop_the_system_stopped_goes_back_through_it():
    stopped = Facts("review_unresolved", pull="open", goal="active", failure="transient", retry_due=True)
    assert (decide(stopped).owner, decide(stopped).action) == ("supervisor", "review")
    assert decide(_with(stopped, retry_due=False)).action == "wait"
    assert decide(_with(stopped, drives_left=False)).owner == "operator"
    assert decide(_with(stopped, failure="permanent")).owner == "operator", "its findings stand"


def test_only_the_named_failures_of_the_system_are_transient():
    transient = [
        "TaskFailed: run 1 on harness:pi-careful/claude:claude-opus-5-5 ended for good: run_harness failed (WorkerShutdown): WorkerShutdown: Worker is shutting down",
        "TaskFailed: every candidate failed (3 runs)",
        "TaskFailed: run 2 on harness:a/b:c ended for good: ended ERROR (model_error): the provider answered 529",
        "TaskFailed: run 1 on harness:a/b:c ended for good: run_harness failed (CodeHostError): GitHub answered 502: Bad Gateway",
        "TaskFailed: run 1 on harness:a/b:c ended for good: run_harness failed (SandboxUnavailable): docker did not start",
        "the review loop stopped: CodeHostError: GitHub API rate limit exceeded",
        "the review loop stopped: activity task timed out",
        "TaskFailed: none of the 3 attempts finished",
    ]
    permanent = [
        "TaskFailed: run 1 on harness:a/b:c ended for good: run_harness failed (HarnessConfigError): HarnessConfigError: the HTTP Gateway refused the run grant (422)",
        "TaskFailed: the task spent its $10.00 spend limit after 4 runs",
        "TaskFailed: run 2 finished, but pi changed nothing in o/r",
        "TaskFailed: run 1 on harness:a/b:c ended for good: ended ERROR (max_turns): out of turns",
        "the review loop used its 3 fix rounds",
        "deploy failed on the merge commit",
        "",
        None,
    ]
    # Workflows that keep ending without finishing are Temporal's or the worker's doing, not the task's.
    transient.append(
        "it has no RunTask workflow, for the 4th time: its workflows keep ending without finishing, so it was "
        "not started again"
    )
    for reason in transient:
        assert failures.kind(reason) == "transient", reason
    for reason in permanent:
        assert failures.kind(reason) == "permanent", reason
    # A reason that names the task's own limit is the task's, even with a system error beside it.
    assert failures.kind("the task spent its $10.00 spend limit after a GatewayUnavailable") == "permanent"


def test_a_blocked_task_behind_a_stuck_or_unheld_issue_is_an_operators_and_names_the_issue():
    stuck = decide(Facts("blocked", goal="active", dependency="stuck", blocker="o/r#7"))
    assert stuck.owner == "operator" and "it waits on o/r#7, whose task has stopped" in stuck.reason
    unheld = decide(Facts("blocked", goal="active", dependency="unheld", blocker="o/r#9"))
    assert unheld.owner == "operator" and "o/r#9, which is in no open goal" in unheld.reason
    assert decide(Facts("blocked", goal="active")).owner == "planner"


def test_a_task_that_failed_on_its_own_tries_a_stronger_model_once_before_anyone_is_asked():
    own = Facts("failed", goal="active", failure="permanent")
    assert decide(_with(own, stronger_left=True)).action == "retry_stronger"
    assert decide(own).owner == "operator", "once its stronger try is used, an operator decides"
    assert decide(_with(own, stronger_left=True, failed_long_ago=True)).owner == "operator"
    assert decide(_with(own, stronger_left=True, goal="paused")).owner == "operator"


def test_a_review_its_fixes_did_not_settle_gets_one_more_set_of_fix_rounds_before_anyone_is_asked():
    stuck = Facts("review_unresolved", pull="open", goal="active", failure="permanent")
    assert decide(_with(stuck, fix_again_left=True)).action == "fix_again"
    assert decide(stuck).situation == "review_unresolved"
    assert decide(_with(stuck, fix_again_left=True, drives_left=False)).owner == "operator"


def test_a_clean_review_a_conflict_kept_from_merging_goes_back_for_the_conflict_not_to_a_stronger_model():
    clean = Facts(
        "review_unresolved", pull="open", goal="active", failure="permanent", fix_again_left=True, clean_review=True
    )
    assert decide(clean).situation == "review_clean_conflict"
    assert decide(clean).action == "review", "a goal that does not merge by itself gets it back ready"
    assert decide(_with(clean, auto_merge=True)).action == "merge"
    spent = decide(_with(clean, drives_left=False))
    assert spent.owner == "operator" and spent.ask.startswith("Resolve the conflict and merge")


def test_the_reason_a_clean_review_blocked_by_a_conflict_leaves_is_read_as_one():
    from meta_harness.supervisor import failures

    reason = (
        "review round 11 by r came back clean at 06daae279d3d, but the pull request conflicts with its base. "
        "No fix round was left to resolve it: the loop used its 3 fix rounds"
    )
    assert failures.from_words(reason).clean_blocked and failures.kind(reason) == "permanent"
    assert not failures.from_words("the review loop used its 3 fix rounds").clean_blocked


def test_a_task_held_at_its_own_spend_limit_is_raised_once_within_bounds_then_its_operators():
    held = Facts("running", workflow="running", goal="active", waiting_on="budget")
    assert decide(_with(held, raise_left=True)).action == "raise_limit"
    assert decide(held).owner == "operator", "past the bounds, or once raised, an operator decides"


def test_a_task_the_kill_switch_stopped_is_the_operators_to_retry():
    for pull in ("none", "open", "unknown"):
        stopped = decide(Facts("canceled", pull=pull, goal="active", stopped_by_switch=True))
        assert (stopped.owner, stopped.situation, stopped.action) == ("operator", "stopped_by_switch", "")
        assert stopped.moves[0] == "retry"
    for pull, goal in (("merged", "active"), ("closed", "active"), ("none", "canceled"), ("none", "met")):
        assert decide(Facts("canceled", pull=pull, goal=goal, stopped_by_switch=True)).owner == "planner"


@pytest.mark.parametrize("autonomy", ["ask", "standard"])
def test_a_merge_that_was_asked_for_and_once_waited_for_the_base_is_seen_through(autonomy):
    """Its goal does not merge by itself, and nobody is asked a second time."""
    asked = _with(_ready("clean"), auto_merge=False, merge_asked=True, autonomy=autonomy)
    merges = decide(asked)
    assert (merges.owner, merges.action) == ("supervisor", "merge")
    never_asked = decide(_with(asked, merge_asked=False))
    assert (never_asked.owner, never_asked.action) == ("operator", "")


@pytest.mark.parametrize("autonomy", ["ask", "standard", "full", "yolo"])
def test_a_workflow_change_waits_for_its_operator_at_every_level(autonomy):
    facts = Facts("running", workflow="running", goal="active", waiting_on="workflow_change", autonomy=autonomy)
    held = decide(facts)
    assert (held.owner, held.situation, held.action) == ("operator", "workflow_change", "")
    assert "Approve and push" in held.ask


STUCK = (
    Facts("failed", goal="active"),
    Facts("failed", goal="active", failure="transient", drives_left=False),
    Facts("failed", goal="active", failure="transient", failed_long_ago=True),
    Facts("review_unresolved", pull="open", goal="active"),
    Facts("review_unresolved", "ended", "open", "active", number=1323, findings_open=1),
    Facts("review_unresolved", pull="open", goal="active", mergeable="conflict", drives_left=False),
    Facts("ready", pull="open", goal="active", auto_merge=True, mergeable="conflict", drives_left=False),
    Facts("ready", pull="open", goal="active", auto_merge=True, mergeable="clean", merge_refused_at_head=True),
    Facts("blocked", goal="active", dependency="stuck", blocker="o/r#7"),
    Facts("blocked", goal="active", dependency="unheld", blocker="o/r#7"),
)


@pytest.mark.parametrize("facts", STUCK)
def test_a_stuck_task_is_set_aside_where_nobody_is_asked_and_a_persons_where_one_is(facts):
    aside = decide(_with(facts, autonomy="full"))
    assert (aside.owner, aside.situation, aside.ask, aside.action) == ("planner", "set_aside", "", "")
    assert aside.kind == "set_aside"
    asked = decide(_with(facts, autonomy="standard"))
    assert asked.owner == "operator" and asked.ask
    assert (aside.reason, aside.moves) == (asked.reason, asked.moves), "it says why, and its owner may still act"
    spent = decide(_with(facts, autonomy="yolo", drives_left=False, fix_again_left=False))
    assert (spent.owner, spent.situation, spent.ask, spent.action) == ("planner", "set_aside", "", ""), "no move left"
    paused = decide(_with(facts, autonomy="yolo", goal="paused"))
    assert paused.situation != "set_aside", "only a goal that is running goes on without it"


def test_a_set_aside_review_keeps_its_open_finding_count_in_its_facts():
    spent = Facts("review_unresolved", pull="open", goal="active", autonomy="yolo", drives_left=False)
    aside = decide(_with(spent, findings_open=1))
    assert aside.situation == "set_aside"
    assert aside.facts["cause"] == "review_unresolved"
    assert aside.facts["findings_open"] == 1
    clean = decide(spent)
    assert "findings_open" not in clean.facts


# Dec 10: a YOLO goal's review stopped with one finding open after one round. Muxxy set the task aside, resuming
# the goal left it there, and its owner pressed Retry by hand.
UNSETTLED = Facts("review_unresolved", "ended", "open", "active", autonomy="yolo", number=1323, findings_open=1)


def test_at_yolo_a_review_with_tries_and_budget_left_takes_its_retry_move_and_asks_nobody():
    asked = decide(_with(UNSETTLED, autonomy="standard"))
    assert asked.owner == "operator" and asked.moves[0] == "retry", "the first button a person is offered"
    taken = decide(UNSETTLED)
    assert (taken.owner, taken.situation, taken.kind) == ("supervisor", "review_unresolved", "yolo_first_move")
    assert taken.action == "review", "Retry sends a task parked at its pull request back to review"
    assert not taken.ask and not taken.moves
    words = said.say(taken.reason, {"detail": "low"}, taken.kind, taken.facts).text
    assert words == "The review left one finding open. Muxxy will send it back through its review now.", words


def test_at_yolo_a_review_with_no_tries_left_is_set_aside_with_its_button():
    # A stronger model's fix rounds are one of the task's drives too: none is taken once its drives are used up.
    for first, spent in (
        ("retry", _with(UNSETTLED, drives_left=False)),
        ("retry_stronger", _with(UNSETTLED, drives_left=False, fix_again_left=True)),
    ):
        aside = decide(spent)
        assert (aside.owner, aside.situation, aside.action) == ("planner", "set_aside", "")
        asked = decide(_with(spent, autonomy="standard"))
        assert aside.moves == asked.moves and aside.moves[0] == first, "its owner may still press it"
    held = decide(_with(UNSETTLED, fits_budget=False))
    assert held.situation == "set_aside", "a move past the goal's budget is not taken"


def test_at_yolo_a_failed_task_runs_again_and_one_whose_cause_holds_is_set_aside():
    failed = Facts("failed", goal="active", autonomy="yolo")
    taken = decide(failed)
    assert (taken.owner, taken.action, taken.kind) == ("supervisor", "retry", "yolo_first_move")
    assert decide(_with(failed, lift="edit_issue")).situation == "set_aside", "a new run would stop the same way"
    down = decide(_with(failed, needs_down=("temporal",)))
    assert (down.owner, down.action) == ("outside", "wait"), "nothing that spends starts into an outage"


@pytest.mark.parametrize(
    "facts",
    [
        Facts("running", "running", goal="active", waiting_on="budget"),
        Facts("running", "running", goal="active", waiting_on="operator_review"),
        Facts("canceled", goal="active", stopped_by_switch=True),
        Facts("ready", pull="open", goal="active", auto_merge=True, mergeable="blocked"),
        Facts("ready", pull="open", goal="active", auto_merge=True, unreviewed=True),
        Facts("queued", goal="planning"),
    ],
    ids=["budget", "a person's review", "kill switch", "an approval GitHub wants", "no reviewer", "plan"],
)
def test_what_only_a_person_can_give_still_waits_for_one_at_every_level(facts):
    for autonomy in ("standard", "full", "yolo"):
        assert decide(_with(facts, autonomy=autonomy)).owner == "operator"


def test_every_step_is_tried_before_a_task_is_set_aside():
    failed = Facts("failed", goal="active", autonomy="yolo")
    assert decide(_with(failed, stronger_left=True)).action == "retry_stronger"
    unresolved = Facts("review_unresolved", pull="open", goal="active", autonomy="yolo", start_over_left=True)
    assert decide(_with(unresolved, fix_again_left=True)).action == "fix_again"
    assert decide(unresolved).action == "start_over"


def test_a_hold_for_a_tasks_own_limit_ends_where_nobody_is_asked_and_one_for_its_goals_budget_never_does():
    held = Facts("running", "running", goal="active", waiting_on="budget", own_limit=True)
    for autonomy in ("full", "yolo"):
        yolo = _with(held, autonomy=autonomy)
        assert decide(_with(yolo, raise_left=True)).action == "raise_limit", "a raise comes first"
        assert decide(yolo).action == "end_hold"
        assert decide(_with(yolo, own_limit=False)).owner == "operator", "the budget is the owner's"
    assert decide(_with(held, autonomy="standard")).owner == "operator"


def _names(decision: rules.Decision) -> str:
    """Everything a person reads of a decision: its reason, its ask and its said.py kind's sentence."""
    kind = said.KINDS[decision.kind]
    return " ".join((decision.reason, decision.ask, kind.what, kind.next)).lower()


@pytest.mark.parametrize("autonomy", ["ask", "standard"])
def test_a_budget_hold_names_only_the_one_budget_that_lifts_it(autonomy):
    task_hold = decide(
        Facts("running", "running", goal="active", waiting_on="budget", own_limit=True, autonomy=autonomy)
    )
    goal_hold = decide(Facts("running", "running", goal="active", waiting_on="budget", autonomy=autonomy))
    assert (task_hold.owner, task_hold.situation, task_hold.kind) == ("operator", "budget_hold", "budget_hold")
    assert (goal_hold.owner, goal_hold.situation, goal_hold.kind) == ("operator", "budget_hold", "budget_hold_goal")
    # A person told to raise the task's limit on a goal's hold, a parallel one above all, makes it worse.
    assert "spend limit" in _names(task_hold) and "budget" not in _names(task_hold).replace("spend limit", "")
    assert "goal's budget" in _names(goal_hold) and "limit" not in _names(goal_hold)


def _missing(**facts) -> Facts:
    return _ready("checks_missing", number=903, missing_checks=("console", "e2e"), **facts)


@pytest.mark.parametrize("autonomy", ["ask", "standard", "full", "yolo"])
def test_required_checks_that_never_started_in_an_actions_outage_are_waited_out_and_nobody_is_asked(autonomy):
    """PR #903, 2026-12-02: GitHub Actions was down, and the owner was asked to approve the pull request."""
    for long, restarted in itertools.product((False, True), (False, True)):
        waits = decide(_missing(actions_down=True, missing_long=long, checks_restarted=restarted, autonomy=autonomy))
        assert (waits.owner, waits.action, waits.situation) == ("outside", "wait", "waits_on_outside")
        assert waits.system == "github_actions" and waits.reason == outside.waits("github_actions")
        assert not waits.ask and not waits.moves


@pytest.mark.parametrize("autonomy", ["ask", "standard", "full", "yolo"])
def test_required_checks_that_never_started_during_actions_trouble_are_restarted_and_then_wait(autonomy):
    trouble = {"actions_trouble": True, "autonomy": autonomy}
    assert decide(_missing(**trouble)).situation == "checks_missing_waiting", "a late start gets its while"
    restart = decide(_missing(missing_long=True, **trouble))
    assert restart.action == "restart_checks" or restart.moves[0] == "restart_checks"
    for long in (False, True):
        waits = decide(_missing(missing_long=long, checks_restarted=True, **trouble))
        assert (waits.owner, waits.system, waits.ask, waits.moves) == ("outside", "github_actions", "", ())


@pytest.mark.parametrize("autonomy", ["ask", "standard", "full", "yolo"])
def test_what_githubs_trouble_stopped_asks_nobody_and_every_other_ask_stays(autonomy):
    """GitHub's trouble is no person's to end. A merge, a goal's own ask and a person's decision are still theirs."""
    used = {"failure": "transient", "drives_left": False, "autonomy": autonomy}
    failed = Facts("failed", goal="active", **used)
    assert decide(failed).owner in ("operator", "planner")
    waits = decide(_with(failed, trouble="github_api"))
    assert (waits.owner, waits.system, waits.ask) == ("outside", "github_api", "")
    assert waits.reason == outside.waits("github_api")

    stale = decide(_ready("checks_pending", stale=True, trouble="github_actions", autonomy=autonomy))
    assert (stale.owner, stale.system) == ("outside", "github_actions"), "a day of waiting on it is not theirs either"
    going = decide(_ready("checks_pending", trouble="github_actions", autonomy=autonomy))
    assert going.situation == "merge_waiting", "within the day the merge waits for its checks as usual"
    for facts in (
        Facts("ready", pull="open", goal="none", mergeable="checks_pending", autonomy=autonomy),
        Facts("failed", goal="active", permission="model_key", autonomy=autonomy),
        Facts("running", workflow="running", waiting_on="approval", goal="active", autonomy=autonomy),
    ):
        assert decide(_with(facts, trouble="github_actions")) == decide(facts), facts.status


def test_required_checks_that_never_started_are_waited_for_then_restarted_once_then_a_persons():
    waiting = decide(_missing())
    assert (waiting.owner, waiting.action, waiting.situation) == ("supervisor", "wait", "checks_missing_waiting")
    assert "pull request #903" in waiting.reason and "console, e2e" in waiting.reason

    restart = decide(_missing(missing_long=True))
    assert (restart.owner, restart.action, restart.situation) == ("supervisor", "restart_checks", "checks_missing")
    assert decide(_missing(checks_restarted=True)).action == "wait", "after the restart, another wait"

    asked = decide(_missing(missing_long=True, checks_restarted=True))
    assert (asked.owner, asked.situation) == ("operator", "checks_missing_restarted")
    assert asked.moves[0] == "restart_checks" and "pull request #903" in asked.ask and "console, e2e" in asked.ask
    assert "approv" not in asked.ask
    aside = decide(_missing(missing_long=True, checks_restarted=True, autonomy="yolo"))
    assert aside.situation == "set_aside" and aside.moves == asked.moves


def test_a_pull_request_github_blocks_for_missing_checks_is_not_read_as_a_rule_only_a_person_meets():
    blocked = {"mergeable": True, "mergeable_state": "blocked"}
    assert pulls.mergeable(blocked, "missing") == "checks_missing"
    assert pulls.mergeable(blocked, "passed") == "blocked", "every required check passed: a person's rule"
    assert pulls.mergeable({"mergeable": False, "mergeable_state": "dirty"}, "missing") == "conflict"
    assert decide(_ready("blocked", number=903)).ask.startswith("GitHub wants something only a person gives")


def test_a_paused_goals_task_that_muxxy_moves_itself_once_it_runs_asks_nothing_but_resume():
    """VL-15209: a paused YOLO goal asked its operator to decide three unresolved reviews, because every rule
    that lets the Task Manager act needs an active goal. Only the pause was the person's."""
    unresolved = Facts("review_unresolved", "ended", "open", "paused", autonomy="yolo", fix_again_left=True)
    decision = decide(unresolved)
    assert decision.kind == rules.PAUSED_WAITS and decision.situation == "goal_not_active"
    assert decision.owner == "operator" and decision.action == ""
    assert decide(_with(unresolved, goal="active")).owner == "supervisor"
    # The same with only the review's own retry left, which a YOLO goal takes once it resumes.
    paused = _with(UNSETTLED, goal="paused")
    assert decide(paused).kind == rules.PAUSED_WAITS
    resumed = decide(_with(paused, goal="active"))
    assert (resumed.owner, resumed.action, resumed.kind) == ("supervisor", "review", "yolo_first_move")

    # A decision that is a person's while the goal runs is still asked while it is paused.
    used_up = _with(unresolved, fix_again_left=False, start_over_left=False, autonomy="standard")
    assert decide(_with(used_up, goal="active")).owner == "operator"
    assert decide(used_up).kind != rules.PAUSED_WAITS


def test_a_paused_goal_reads_its_tasks_through_all_of_decide():
    """Review of VL-15209: a YOLO set-aside is Muxxy's, an Ask goal's asked-first step is the person's, and a stop
    a down system caused still waits for that system."""
    used_up = Facts(
        "review_unresolved",
        "ended",
        "open",
        "paused",
        autonomy="yolo",
        fix_again_left=False,
        start_over_left=False,
        drives_left=False,
    )
    assert decide(_with(used_up, goal="active")).owner == "planner"
    assert decide(used_up).kind == rules.PAUSED_WAITS

    asks = Facts("review_unresolved", "ended", "open", "paused", autonomy="ask", fix_again_left=True)
    assert decide(_with(asks, goal="active")).kind == "asked_first"
    assert decide(asks).kind != rules.PAUSED_WAITS

    down = Facts("failed", goal="paused", failure="transient", retry_due=True, outside="github_api")
    assert decide(down).owner == "outside"


def test_a_running_task_whose_pull_request_ended_outside_has_its_run_stopped_in_any_goal_and_any_wait():
    """On 2026-12-05 a person merged a held task's pull request on GitHub, and the Task Manager went on trying to
    raise its limit for a run that was never coming. On 2026-12-10 six pull requests of a goal merged on GitHub, and
    their tasks stayed running and held their paths."""
    for status in ("running", "taken_over"):
        for state in ("merged", "closed"):
            for goal in ("active", "paused", "budget_exhausted", "canceled", "none"):
                for waiting_on in rules.WAITING_ON:
                    for autonomy in ("ask", "standard", "full", "yolo"):
                        held = Facts(
                            status,
                            workflow="running",
                            pull=state,
                            waiting_on=waiting_on,
                            goal=goal,
                            autonomy=autonomy,
                            raise_left=True,
                            own_limit=True,
                            ended_outside=True,
                            number=1331,
                        )
                        decision = decide(held)
                        assert (decision.owner, decision.action, decision.kind) == (
                            "supervisor",
                            "stop_at_pull_request",
                            "pull_request_ended_running",
                        ), (status, state, goal, waiting_on, autonomy)
                        assert decision.facts == {"state": state, "number": 1331}
    still_open = Facts("running", workflow="running", waiting_on="budget", goal="active", raise_left=True)
    assert decide(still_open).action == "raise_limit"
    # A cancel already on its way ends the task as the person asked.
    asked = Facts("running", workflow="running", pull="merged", ended_outside=True, cancel_requested=True)
    assert decide(asked).situation == "stopping"


def test_a_queued_task_whose_pull_request_ended_outside_is_ended_unless_its_run_has_started():
    for state in ("merged", "closed"):
        for goal in ("active", "paused", "canceled", "met", "none"):
            queued = Facts("queued", pull=state, goal=goal, ended_outside=True)
            decision = decide(queued)
            assert (decision.owner, decision.action, decision.kind, decision.facts["state"]) == (
                "supervisor",
                "end_at_pull_request",
                "pull_request_ended",
                state,
            )
    # Started already: its run reads the pull request as it begins, and ends the task itself.
    started = Facts("queued", workflow="running", pull="merged", goal="active", admitted=True, ended_outside=True)
    assert decide(started).situation == "starting"


def test_a_pull_request_the_code_host_did_not_say_ended_stops_nothing():
    """ended_outside is read only with the pull request's end in hand."""
    for status in ("running", "queued"):
        assert decide(Facts(status, workflow="running", pull="open", goal="active", ended_outside=True)).action == ""


def test_a_held_pull_request_counts_as_ended_outside_once_it_settles_and_a_close_only_after_the_task_took_it_up():
    from datetime import UTC, datetime, timedelta

    from meta_harness.code_hosts import PullRequest

    now = datetime(2026, 12, 10, 15, 0, tzinfo=UTC)

    def pull(state: str, ended: datetime | None) -> PullRequest:
        return PullRequest("o/r", 7, "u", state, "h", "", ended.isoformat() if ended else "")

    taken_up = {"status_changed_at": (now - timedelta(hours=2)).isoformat(), "resume": "review"}
    late = now - timedelta(hours=1)
    early = now - timedelta(hours=3)
    assert pulls.ended_while_held(pull("merged", late), taken_up, now)
    assert pulls.ended_while_held(pull("closed", late), taken_up, now)
    # A merge from before a task was sent back to its pull request still ends it, as its run would; a close from
    # then does not: its run saw it, and starts fresh (an operator's Retry of a task whose pull request a person
    # closed).
    assert pulls.ended_while_held(pull("merged", early), taken_up, now)
    assert pulls.ended_while_held(pull("merged", early), {**taken_up, "resume": "merge"}, now)
    assert not pulls.ended_while_held(pull("closed", early), taken_up, now)
    # A task whose run started fresh holds the pull request that run opened: an end from before the run started is
    # an earlier pull request's, such as the merged one of a task whose issue was opened again.
    fresh_run = {**taken_up, "resume": None}
    assert not pulls.ended_while_held(pull("merged", early), fresh_run, now)
    assert pulls.ended_while_held(pull("merged", late), fresh_run, now)
    # A merge younger than SETTLES may be Muxxy's own, whose event is still on its way.
    fresh = now - pulls.SETTLES + timedelta(seconds=30)
    assert not pulls.ended_while_held(pull("merged", fresh), taken_up, now)
    assert not pulls.ended_while_held(pull("open", None), taken_up, now)
    assert not pulls.ended_while_held(None, taken_up, now)
    # GitHub's own form of the time.
    github = PullRequest("o/r", 7, "u", "merged", "h", "m", "2026-12-10T13:30:00Z")
    assert pulls.ended_while_held(github, taken_up, now)


def test_muxxy_merges_a_clean_ready_task_at_once_and_says_a_conflict_with_the_move_that_resolves_it():
    """VL-15239 held a System health fix's merge for off hours, and the fix met a merge conflict there. Muxxy
    merges a clean one as soon as it is ready, as any goal's, and resolves a conflict at once."""
    assert decide(_ready("clean")).action == "merge"
    assert decide(_ready("conflict")).action != "wait"
    assert decide(_ready("checks_failed")).action == "review"
    # A goal that leaves merging to a person asks for the merge.
    for autonomy in ("ask", "standard"):
        asks = decide(_with(_ready("clean", autonomy=autonomy), auto_merge=False))
        assert (asks.owner, asks.situation, asks.moves) == ("operator", "ready", ("merge",))
    # What a person must decide is still theirs.
    assert decide(_ready("clean", unreviewed=True)).owner == "operator"


def test_a_ready_task_a_person_merges_says_how_its_pull_request_stands_now():
    """VL-15336: "Merge it: its review passed" was said of a pull request that conflicted with main, with a Merge
    button that starts a fix run."""
    mine = lambda how: decide(_with(_ready(how, autonomy="standard"), auto_merge=False))  # noqa: E731
    clean = mine("clean")
    assert (clean.owner, clean.kind, clean.moves) == ("operator", "ready", ("merge",))
    conflict = mine("conflict")
    assert (conflict.owner, conflict.situation, conflict.kind) == ("operator", "ready", "ready_conflict")
    assert conflict.moves[0] == "resolve_and_merge" and conflict.ask.startswith("Resolve the conflict")
    failed = mine("checks_failed")
    assert (failed.owner, failed.kind, failed.moves[0]) == ("operator", "ready_checks_failed", "merge")


def test_a_task_whose_issue_left_its_goal_is_over_and_asks_nobody():
    failed = decide(Facts(status="failed", goal="left", failure="permanent"))
    assert (failed.owner, failed.situation, failed.kind) == ("planner", "failed_goal_ended", "failed_goal_ended")
    assert failed.facts["ended"] == "no longer holds its issue" and not failed.ask
    kept = decide(Facts(status="canceled", goal="left", pull="open"))
    assert (kept.owner, kept.kind) == ("planner", "issue_left_pull_open") and not kept.ask
    running = decide(Facts(status="running", goal="left", workflow="running"))
    assert (running.owner, running.action, running.kind) == ("supervisor", "cancel_for_goal", "issue_left_running")
