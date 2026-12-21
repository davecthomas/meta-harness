"""The moves an operator is offered, best first, from where the pull request really stands."""

import dataclasses

import pytest

from meta_harness.supervisor import moves, rules
from meta_harness.supervisor.rules import Facts, decide

from .test_rules import _every

# The task behind PR #437 as the supervisor found it: twelve reviews, four of them clean, the last with two
# findings, a pull request that conflicts with its base, a stronger model already tried, no tries left.
STUCK = Facts(
    "review_unresolved",
    pull="open",
    goal="active",
    mergeable="conflict",
    drives_left=False,
    reviews=12,
    clean_reviews=4,
    findings_open=2,
)


def test_a_conflicting_pull_request_is_offered_resolve_and_merge_first_and_never_a_merge_as_it_is():
    decision = decide(STUCK)

    assert (decision.owner, decision.situation) == ("operator", "review_unresolved_conflict")
    assert decision.moves == ("resolve_and_merge", "start_over", "cancel")
    assert "conflicts with the default branch" in decision.reason and decision.ask.startswith(
        "Resolve the conflict and merge"
    )
    assert decision.saw == "4 of its 12 reviews passed, and the last left 2 findings open"


def test_the_supervisor_resolves_a_conflict_itself_while_it_has_tries():
    decision = decide(dataclasses.replace(STUCK, drives_left=True))

    assert (decision.owner, decision.action) == ("supervisor", "review")
    assert decision.moves == (), "moves are an operator's"


def test_an_unsettled_review_with_no_conflict_is_offered_a_stronger_model_first_while_one_has_not_tried():
    open_findings = dataclasses.replace(STUCK, mergeable="clean")

    assert decide(open_findings).moves == ("retry", "merge_as_is", "start_over", "cancel")
    untried = decide(dataclasses.replace(open_findings, fix_again_left=True))
    assert untried.moves == ("retry_stronger", "retry", "merge_as_is", "start_over", "cancel")


def test_a_review_that_passed_the_commit_the_pull_request_is_at_is_offered_its_merge():
    passed = dataclasses.replace(STUCK, clean_review=True, mergeable="clean")

    decision = decide(passed)

    assert decision.moves == ("merge", "cancel") and decision.ask == "Merge it: its review passed."
    conflicting = decide(dataclasses.replace(passed, mergeable="conflict"))
    assert conflicting.moves == ("resolve_and_merge", "cancel")


def test_a_ready_task_is_offered_its_merge_and_one_the_code_host_refuses_its_pull_request_first():
    ready = Facts("ready", pull="open", goal="active")
    assert decide(ready).moves == ("merge",)
    refused = dataclasses.replace(ready, auto_merge=True, mergeable="blocked")
    assert decide(refused).moves == ("open_pull_request", "merge")


@pytest.mark.parametrize("goal", rules.GOALS)
def test_every_move_offered_is_a_known_one_and_only_an_operator_is_offered_any(goal):
    for facts in _every(goal):
        decision = decide(facts)
        assert set(decision.moves) <= set(moves.MOVES), f"{facts}: {decision.moves}"
        if decision.owner != "operator":
            assert decision.moves == (), f"{facts}: moves offered to {decision.owner}"
        assert "merge_as_is" not in decision.moves or facts.mergeable != "conflict", (
            f"{facts}: a pull request that conflicts cannot merge as it is"
        )


def test_a_budget_hold_offers_one_raise_that_never_asks_a_person_to_pick_a_budget():
    # The page's panel draws the one control its hold names (budget_request.for): the task's limit or the goal's.
    for own_limit in (False, True):
        held = decide(Facts("running", "running", goal="active", waiting_on="budget", own_limit=own_limit))
        assert held.moves == ("raise_task_budget", "end_task")
    raise_it = moves.MOVES["raise_task_budget"]
    assert " or " not in raise_it and "the budget the task's hold names" in raise_it


def test_the_account_of_one_review_reads_plainly_and_a_task_with_none_has_no_account():
    one = Facts("ready", pull="open", goal="active", reviews=1, clean_reviews=1)
    assert moves.account(one) == "its review passed"
    assert moves.account(dataclasses.replace(one, clean_reviews=0, findings_open=1)) == "its review left 1 finding open"
    assert moves.account(Facts("ready", pull="open")) == "" and moves.account(Facts("failed", reviews=3)) == ""


def test_a_tasks_reviews_are_counted_from_its_events_and_an_unread_event_service_gives_none():
    from meta_harness.supervisor.loop import Reviews, reviews_seen

    class Events:
        def __init__(self, found):
            self.found = found

        def read(self, from_position, limit, **filters):
            assert filters == {"task_id": "t-1", "event_type": "pull_request_reviewed"}
            if isinstance(self.found, Exception):
                raise self.found
            return {"events": [{"payload": p} for p in self.found]}

    changes = {"verdict": "changes", "findings": 2, "head_sha": "e1e9"}
    clean = {"verdict": "clean", "findings": 0, "head_sha": "06da"}
    assert reviews_seen(Events([changes, clean, changes]), "t-1") == Reviews(rounds=3, clean=1, findings_open=2)
    assert reviews_seen(Events([changes, clean]), "t-1") == Reviews(rounds=2, clean=1, clean_head="06da")
    assert reviews_seen(Events([]), "t-1") == Reviews()
    assert reviews_seen(Events(RuntimeError("unreachable")), "t-1") == Reviews()


def test_a_task_out_of_turns_on_the_strongest_model_is_the_planners_to_split_while_it_may():
    too_large = Facts("failed", goal="active", failure="permanent", split_left=True)

    decision = decide(too_large)

    assert (decision.owner, decision.situation) == ("planner", "failed_too_large")
    assert "Goal Planner splits its issue" in decision.reason and decision.moves == ()
    spent = decide(dataclasses.replace(too_large, split_left=False))
    assert (spent.owner, spent.moves) == ("operator", ("retry", "cancel"))
    assert spent.ask == "Retry it, or cancel it if you no longer want the work."
    # A stronger model not yet tried comes first: the split is for when the strongest has run out.
    assert decide(dataclasses.replace(too_large, stronger_left=True)).action == "retry_stronger"


def test_a_run_out_of_turns_or_time_is_read_from_its_reason():
    from meta_harness.supervisor import failures

    assert failures.from_words(
        "run 1 on harness:pi-careful/claude:opus ended for good: ended ERROR (max_turns): x"
    ).out_of_run
    assert failures.from_words("ended ERROR (max_minutes)").out_of_run
    assert not failures.from_words("ended ERROR (spend_limit)").out_of_run and not failures.from_words(None).out_of_run


def test_a_goal_that_asks_first_is_offered_the_action_the_supervisor_would_take_as_its_first_button():
    to_merge = Facts("ready", pull="open", goal="active", auto_merge=True, mergeable="clean")
    assert decide(to_merge).action == "merge", "a standard goal's merge is the supervisor's"

    asked = decide(dataclasses.replace(to_merge, autonomy="ask"))

    assert (asked.owner, asked.action) == ("operator", "")
    assert asked.moves[0] == "merge" and asked.moves[-1] == "cancel"
    assert asked.ask == "I would merge its pull request. Its goal asks before I act, so the first button does it."
    conflicting = decide(dataclasses.replace(to_merge, autonomy="ask", mergeable="conflict"))
    assert conflicting.moves[0] == "resolve_and_merge"
    stronger = Facts("failed", goal="active", failure="permanent", stronger_left=True, autonomy="ask")
    assert decide(stronger).moves[0] == "retry_stronger" and decide(stronger).owner == "operator"


def test_a_goal_that_asks_first_still_gets_its_housekeeping_done():
    gone = Facts("running", workflow="none", goal="active", autonomy="ask")
    assert decide(gone).action == "recover", "recovering a task with no workflow is no decision"
    waiting = Facts("failed", goal="active", failure="transient", autonomy="ask")
    assert decide(waiting).action == "wait"


def test_a_closed_task_gets_a_standing_with_its_step_in_the_past_tense():
    served = moves.served(None, {"status": "closed"})

    assert served is not None
    assert served["step"] == {"name": "Closed", "owner": ""}
    assert served["moves"] == [] and served["recommended"] is None
    assert moves.served(None, {"status": "running"}) is None


# The Task Manager keeps a task's record until its next pass forgets it: a task closed in between still has the
# record of its last live step.
STALE = {"owner": "operator", "situation": "failed", "moves": ["retry", "cancel"], "ask": "Retry it.", "attempts": 0}
CLOSED = {"id": "t-1", "status": "closed", "pr_url": "https://github.com/o/r/pull/1"}


def test_a_closed_task_stands_closed_whatever_record_the_task_manager_still_holds():
    from meta_harness import said

    stale = {**STALE, "said": said.served("the task failed")}

    assert moves.served(stale, CLOSED) == moves.served(None, CLOSED)


def test_a_closed_task_stands_closed_when_the_records_cannot_be_read():
    from meta_harness.supervisor import standing

    # An unreadable table gives every task a record that waits on the database.
    assert moves.served(standing.unread(), CLOSED) == moves.served(None, CLOSED)


def test_unstick_takes_no_step_for_a_closed_task_with_a_stale_record():
    from meta_harness.planner import unstick_api

    # The goal's Unstick reads every task's record, closed ones too, and would try a retry the Task API refuses.
    task = CLOSED | {"standing": moves.served(STALE, CLOSED)}

    # Which tasks Unstick looks at is the needs list's to say, and a closed task is never in it. Given one anyway,
    # it takes no step for it.
    assert unstick_api.plan([task])["moves"] == []


@pytest.mark.parametrize("goal", rules.GOALS)
def test_the_standings_step_owner_is_the_owner_of_every_situation_the_rules_return(goal):
    seen = set()
    for facts in _every(goal):
        decision = decide(facts)
        if (decision.owner, decision.situation) in seen:
            continue
        seen.add((decision.owner, decision.situation))
        standing = {"owner": decision.owner, "situation": decision.situation, "moves": list(decision.moves)}
        served = moves.served(standing, {"status": facts.status, "waiting_on": facts.waiting_on})
        assert served["step"]["owner"] == decision.owner, decision.situation
        assert served["step"]["name"], decision.situation


def test_a_step_muxxy_has_offers_no_move_of_its_own():
    waiting = {"owner": "supervisor", "situation": "merge_waiting", "moves": ["merge"], "since": "", "attempts": 0}
    assert moves.served(waiting, {"id": "t-1", "status": "ready"})["moves"] == ["cancel"]


def test_a_served_standing_carries_the_panel_within_its_budget():
    from meta_harness import said

    reason = "the review loop ended without a clean review and " * 12
    stood = {"owner": "supervisor", "situation": "merge_ready", "attempts": 3, "moves": [], "said": said.served(reason)}
    out = moves.served(stood, {"id": "t-1", "status": "review_unresolved"})
    panel = out["panel"]
    assert panel["opening"] == "I have this one."
    assert len(panel["opening"].split()) + len(panel["said"]["wordings"]["casual.low"].split()) <= said.WORDS["low"]
    # A running task's panel says the task's own status sentence.
    running = {
        "id": "t-1",
        "status": "running",
        "status_reason": "the agent is working",
        "said": said.served("the agent is working"),
    }
    out = moves.served({**stood, "owner": "workflow", "situation": "running"}, running)
    assert out["panel"]["opening"] == "Nothing for you to do: the task is running."
    assert "agent is working" in out["panel"]["said"]["text"].lower()


UNSETTLED = dataclasses.replace(STUCK, mergeable="clean", drives_left=True, fix_again_left=True)


def test_an_unresolved_review_with_tries_and_budget_left_gets_its_retry_move():
    assert moves.taken_at_yolo("review_unresolved", UNSETTLED) == "retry_stronger"
    assert moves.taken_at_yolo("review_unresolved", dataclasses.replace(UNSETTLED, fix_again_left=False)) == "retry"


def test_no_tries_left_or_a_move_past_the_goal_budget_takes_nothing():
    spent = dataclasses.replace(UNSETTLED, drives_left=False, fix_again_left=False)
    assert moves.taken_at_yolo("review_unresolved", spent) is None
    assert moves.taken_at_yolo("review_unresolved", dataclasses.replace(UNSETTLED, fits_budget=False)) is None


def test_merge_and_cancel_are_never_taken_at_yolo_even_when_first_offered():
    clean = dataclasses.replace(UNSETTLED, mergeable="clean", clean_review=True)
    assert moves.ranked("review_clean_conflict", clean)[0] == "merge"
    assert moves.taken_at_yolo("review_clean_conflict", clean) is None
    assert moves.ranked("blocked_no_goal", clean) == ("cancel",)
    assert moves.taken_at_yolo("blocked_no_goal", clean) is None
