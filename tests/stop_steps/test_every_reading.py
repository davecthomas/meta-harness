"""Every reading of a stop, in every state (tests/stop_steps/cases.py), against one recorded file, and the rules that
hold over all of them."""

import json
from dataclasses import replace

import pytest

from meta_harness.stop_steps import conditions, decide, steps, table
from meta_harness.stop_steps.facts import Facts

from . import cases
from .cases import Case

EVERY = cases.every()
# What a rule under Before any step may put first, whatever the row lists.
_BY_A_RULE = {
    steps.OPEN_PULL_REQUEST,
    steps.START_OVER,
    steps.MERGE,
    steps.REVIEW_AGAIN,
    steps.RUN_AGAIN,
    steps.RAISE_GOAL_BUDGET,
    steps.OPEN_SETTING,
}


def _failing(broken: list[Case]) -> str:
    return "; ".join(f"{case.reading}, {case.state}: {case.next.names}, own {case.next.own!r}" for case in broken[:8])


def _starts(found: decide.Next) -> bool:
    return any(steps.starts(name) for name in (*found.names, found.own) if name)


def test_facts_that_nobody_gave_start_and_merge_nothing():
    found = [
        replace(case, next=decide.offered(case.stop, Facts(now=case.facts.now, status=case.facts.status)))
        for case in EVERY
        if case.state in ("first", "unread for hours")
    ]
    broken = [case for case in found if _starts(case.next)]
    assert len(found) > 100 and not broken, _failing(broken)


def test_a_failure_that_nothing_has_read_starts_nothing_whatever_its_pull_request_says():
    found = [case for case in EVERY if case.reading == table.UNREAD and case.state != "unread for hours"]
    broken = [case for case in found if _starts(case.next)]
    assert {"review passed", "somebody pushed", "pull request closed"} <= {case.state for case in found}
    assert not broken, _failing(broken)


def test_every_reading_in_every_state_gives_what_is_recorded():
    now, then = cases.recorded(EVERY), json.loads(cases.RECORDED.read_text())
    assert now == then, (
        "What a stopped task is offered changed. When that is meant, run `uv run python -m tests.stop_steps.cases` "
        "and read what changed in tests/stop_steps/every_reading.json"
    )


def test_every_case_is_there():
    assert len(EVERY) > 1500 and {case.reading for case in EVERY} == set(cases.READINGS)


def test_a_task_whose_goal_or_issue_ended_its_work_has_no_step():
    ended = [case for case in EVERY if case.state in cases.ENDED]
    assert {case.state for case in ended} == set(cases.ENDED)
    broken = [case for case in ended if case.next.steps or case.next.own or case.next.who not in ("goal", "wait")]
    assert not broken, _failing(broken)


def _acts(case: Case) -> set[str]:
    """The steps that act on the case's condition. On an open pull request a stronger model fixes that."""
    listed = set(conditions.CONDITIONS[case.next.condition].steps)
    return listed | {steps.FIX_STRONGER} if case.has_pull and steps.STRONGER in listed else listed


def test_each_step_offered_acts_on_what_stopped_the_task_or_a_rule_names_it():
    judged = [case for case in EVERY if case.next.condition != conditions.HELD]
    broken = [case for case in judged if set(case.next.names) - _acts(case) - _BY_A_RULE]
    assert not broken, _failing(broken)


def test_no_step_is_offered_twice_and_none_that_was_tried():
    twice = [case for case in EVERY if len(set(case.next.names)) < len(case.next.names)]
    assert not twice, _failing(twice)
    once = {
        steps.RUN_AGAIN,
        steps.STRONGER,
        steps.FIX_STRONGER,
        steps.FIX_AGAIN,
        steps.REVIEW_AGAIN,
        steps.RERUN_CHECK,
        steps.SPEND_AGAIN,
        steps.RESOLVE_AND_MERGE,
        steps.MERGE_AS_IS,
    }
    again = [case for case in EVERY if case.state.startswith("again after ")]
    broken = [case for case in again if (case.state.removeprefix("again after ")) in once & set(case.next.names)]
    assert again and not broken, _failing(broken)


@pytest.mark.parametrize("state", ("no room", "no room at the ceiling"))
def test_no_run_is_offered_that_the_goal_has_no_room_for(state):
    found = [case for case in EVERY if case.state == state]
    broken = [case for case in found if _starts(case.next)]
    assert found and not broken, _failing(broken)


@pytest.mark.parametrize("state", ("system down", "switch on", "goal paused"))
def test_no_run_is_offered_while_none_can_start(state):
    found = [case for case in EVERY if case.state == state]
    broken = [case for case in found if any(steps.starts(name) for name in (*case.next.names, case.next.own) if name)]
    assert found and not broken, _failing(broken)


def test_what_could_not_be_read_is_never_over_and_starts_nothing():
    found = [case for case in EVERY if case.state == "unreadable"]
    broken = [
        case
        for case in found
        if case.next.state != conditions.UNREADABLE
        or not case.next.unread
        or any(steps.starts(name) for name in (*case.next.names, case.next.own) if name)
    ]
    assert found and not broken, _failing(broken)


def test_no_step_is_one_its_route_refuses():
    broken = []
    for case in EVERY:
        names, facts = {*case.next.names, case.next.own}, case.facts
        merges = names & {steps.MERGE, steps.MERGE_AS_IS, steps.RESOLVE_AND_MERGE}
        if merges and (facts.status != "review_unresolved" or facts.pull != "open"):
            broken.append(case)
        elif steps.START_OVER in names and not (facts.pull and facts.muxxys):
            broken.append(case)
        elif names & {steps.SPLIT, steps.EDIT_ISSUE} and (facts.pull or not facts.issue):
            broken.append(case)
    assert not broken, _failing(broken)


def test_nothing_merges_unreviewed():
    broken = [
        case for case in EVERY if steps.MERGE in (*case.next.names, case.next.own) and not case.facts.review_passed
    ]
    assert not broken, _failing(broken)
    passed = [case for case in EVERY if case.state == "checks passed, no review"]
    by_checks = [case for case in passed if case.next.condition == conditions.CHECK_FAILING]
    assert by_checks and all(case.next.own == steps.REVIEW_AGAIN for case in by_checks)


def test_a_change_whose_security_review_did_not_pass_is_never_merged():
    found = [case for case in EVERY if case.state == "review passed, security review did not"]
    merges = {steps.MERGE, steps.MERGE_AS_IS}
    broken = [case for case in found if merges & {*case.next.names, case.next.own}]
    assert found and not broken, _failing(broken)


def test_there_is_always_a_step_an_owner_or_a_named_wait():
    broken = []
    for case in EVERY:
        found = case.next
        named = found.waits_for or found.unread or found.says in (decide.SWITCHED_OFF, decide.SPLITTING)
        nobodys = found.says == decide.NEW_TASK and not case.facts.issue
        if not (found.steps or found.own or found.who == decide.GOAL or named or nobodys):
            broken.append(case)
    assert not broken, _failing(broken)


def test_muxxy_starts_nothing_at_ask_or_after_a_persons_cancel():
    found = [case for case in EVERY if case.facts.asks or case.facts.ended_by == "person"]
    broken = [case for case in found if case.next.own not in ("", steps.END_MERGED)]
    assert found and not broken, _failing(broken)
