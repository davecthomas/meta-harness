"""What comes next for a stopped task, where a rule before any step or what was tried decides (stop_steps/decide.py).
The rows themselves are in tests/stop_steps/every_reading.json."""

from dataclasses import replace
from datetime import timedelta
from typing import Any

from meta_harness.stop_steps import conditions, decide, steps, table
from meta_harness.stop_steps.decide import offered
from meta_harness.stop_steps.facts import Change

from .cases import known, stopped

NONE = frozenset[str]()


def _answered(minute: int, reading: str, has_pull: bool, step: str, who: str, **fields: Any):
    stop = stopped(reading, has_pull, minute, answered_by=step, answered_who=who, **fields)
    return replace(stop, answered_at=stop.at)


# What was tried.


def test_a_step_a_person_used_is_not_offered_again_and_muxxys_own_retry_leaves_theirs():
    stop = stopped("sandbox_broke", False, 60)
    own = _answered(0, "sandbox_broke", False, steps.RUN_AGAIN, "muxxy")
    theirs = _answered(0, "sandbox_broke", False, steps.RUN_AGAIN, "pat")
    assert offered(stop, known(stop, own_left=NONE, streak=(own, stop))).names == (steps.RUN_AGAIN,)
    found = offered(stop, known(stop, own_left=NONE, streak=(theirs, stop)))
    assert (found.says, found.names, found.who) == ("muxxy_failed", (steps.SETTING_FIXED,), "sysadmin")


def test_a_fix_tried_on_other_work_is_offered_again():
    stop = stopped("fix_rounds_used", True, 60)
    before = _answered(0, "fix_rounds_used", True, steps.FIX_AGAIN, "pat")
    assert steps.FIX_AGAIN not in offered(stop, known(stop, streak=(before, stop))).names
    other = replace(before, work_sha="other")
    assert steps.FIX_AGAIN in offered(stop, known(stop, streak=(other, stop))).names


def test_a_start_canceled_before_it_was_tried_comes_first_again():
    stop = _answered(0, "sandbox_blocked", False, steps.SETTING_FIXED, "pat")
    canceled = {"status": "canceled", "ended_by": "person", "own_left": NONE}
    early = known(stop, after=({"id": "r2", "turns": 3},), **canceled)
    assert offered(stop, early).names[0] == steps.SETTING_FIXED
    assert offered(stop, replace(early, after=({"id": "r2", "turns": 90},))).names[0] == steps.EDIT_ISSUE


# A condition that is over.


def test_a_condition_that_is_over_starts_the_task_unless_a_person_has_to_say_so():
    stop = stopped("NoModelKey", False)
    over = known(stop, has_key=True)
    assert offered(stop, over).own == steps.RUN_AGAIN
    canceled = replace(over, status="canceled", ended_by="person")
    for facts in (replace(over, asks=True), canceled):
        found = offered(stop, facts)
        assert (found.own, found.names) == ("", (steps.RUN_AGAIN,))
        assert offered(stop, replace(facts, press=steps.ADD_MODEL_KEY)).own == steps.RUN_AGAIN, "a press asked for it"
    by_goal = replace(over, status="canceled", ended_by="goal")
    assert offered(stop, by_goal).own == steps.RUN_AGAIN, "the goal's cancel was no decision about the task"


def test_a_sysadmins_press_starts_no_task_that_a_person_canceled():
    stop = replace(stopped("NotAMuxxyDev", False))
    facts = known(stop, muxxy_dev=True, status="canceled", ended_by="person", press=steps.MAKE_MUXXY_DEV)
    assert (offered(stop, facts).own, offered(stop, facts).names) == ("", (steps.RUN_AGAIN,))


def test_new_words_run_from_the_start_only_where_words_can_help():
    stop = stopped("max_turns", False)
    assert offered(stop, known(stop, new_words=True)).own == steps.RUN_NEW_TEXT
    stop = stopped("NoModelKey", False)
    assert offered(stop, known(stop, new_words=True)).names == (steps.ADD_MODEL_KEY,)


# The change it needs merged first.


def test_a_task_that_needs_a_change_asks_a_person_only_once_nothing_is_left_to_wait_for():
    stop = stopped("needs_work", False)
    looks = known(stop, change=Change(looks=True))
    assert offered(stop, looks).own == steps.FIND_CHANGE

    found = offered(stop, replace(looks, change=Change()))
    assert (found.waits_for, found.names) == (("default_branch",), ())
    later = replace(looks, change=Change(), now=stop.at + timedelta(days=2))
    found = offered(stop, later)
    assert found.names == (steps.EDIT_ISSUE, steps.RUN_AGAIN)
    assert found.steps[1].label == "The change it needs is merged, run it again"


def test_an_unrelated_merge_starts_nothing_while_an_issue_makes_the_change_or_may():
    stop = stopped("needs_work", False)

    def own(**change: Any) -> str:
        return offered(stop, known(stop, change=Change(merged=True, **change))).own

    assert own(waits=("o/r#2",)) == ""
    assert own(looks=True) == steps.FIND_CHANGE
    assert own() == steps.RUN_AGAIN


def test_an_issue_that_nothing_will_close_is_linked_to_its_own_stopped_task_or_its_goal():
    stop = stopped("needs_work", False)
    [link] = offered(stop, known(stop, change=Change(waits=("o/r#2",), way="o/r#2", way_task="t-2"))).steps
    assert (link.step, link.about) == (steps.OPEN_GOAL, "t-2")
    [link] = offered(stop, known(stop, change=Change(waits=("o/r#2",), way="o/r#2"))).steps
    assert link.about == "o/r#2"


def test_a_change_needed_on_a_pull_request_offers_no_start_over():
    # It would begin from a base that has no such change, and stop the same way.
    stop = stopped("needs_work", True)
    found = offered(stop, known(stop, change=Change(), now=stop.at + timedelta(days=2)))
    assert found.names == (steps.OPEN_PULL_REQUEST, steps.RUN_AGAIN)


def test_a_closed_pull_request_starts_over_only_once_no_change_is_waited_for():
    stop = stopped("needs_work", True)
    closed = known(stop, pull="closed", change=Change(waits=("o/r#2",)))
    assert (offered(stop, closed).names, offered(stop, closed).waits_for) == ((), ("o/r#2",))
    looks = offered(stop, replace(closed, change=Change(looks=True)))
    assert (looks.own, looks.names) == (steps.FIND_CHANGE, ())
    asked = replace(closed, change=Change(), now=stop.at + timedelta(days=2))
    assert offered(stop, asked).names == (steps.START_OVER,)


def test_a_review_that_was_the_whole_task_is_not_paid_for_twice():
    stop = stopped("fix_rounds_used", True)
    found = offered(stop, known(stop, review_only=True, review_passed=True, muxxys=False))
    assert (found.own, found.names) == ("", (steps.OPEN_PULL_REQUEST,))


# A failure that nothing has read.


def test_a_failure_nothing_has_read_is_unknown_after_an_hour_unless_a_key_is_what_it_lacks():
    stop = stopped(table.UNREAD, False)
    soon, later = known(stop), known(stop, now=stop.at + timedelta(hours=2))
    assert (offered(stop, soon).names, offered(stop, soon).unread) == ((), ("model",))
    assert (offered(stop, later).reads_as, offered(stop, later).names) == (table.UNKNOWN, (steps.RUN_AGAIN,))
    assert offered(stop, replace(later, has_key=False)).names == (steps.ADD_MODEL_KEY,)


# More than one rule at once.


def test_the_goals_room_is_decided_last():
    stop = stopped("max_turns", False)
    facts = known(stop, room=False, stronger=False, too_big=True, own_left=NONE)
    found = offered(stop, facts)
    assert (found.names, found.short) == ((steps.SPLIT, steps.EDIT_ISSUE), "goal"), "its first step starts no run"
    stop = stopped("spend_limit_used", True)
    merges = offered(stop, known(stop, room=False, review_passed=True, own_left=NONE))
    assert merges.names[0] == steps.MERGE, "a merge runs no model"


def test_a_task_whose_steps_all_rest_on_what_could_not_be_read_says_so():
    stop = stopped("spend_limit_used", False)
    found = offered(stop, known(stop, unread=frozenset({"room"}), own_left=NONE))
    assert (found.says, found.names, found.unread, found.who) == (decide.NOT_READ, (), ("room",), decide.WAIT)


def test_a_split_under_way_cannot_be_canceled_and_a_canceled_task_only_to_take_a_press_back():
    stop = stopped("max_turns", False)
    assert offered(stop, known(stop)).cancel and not offered(stop, known(stop, splitting=True)).cancel
    canceled = known(stop, status="canceled")
    assert not offered(stop, canceled).cancel and offered(stop, replace(canceled, press=steps.EDIT_ISSUE)).cancel


def test_a_step_names_who_may_press_it():
    stop = stopped("sandbox_blocked", False)
    assert {each.step: each.by for each in offered(stop, known(stop)).steps} == {
        steps.EDIT_ISSUE: "person",
        steps.ALLOW_IN_SANDBOX: "sysadmin",
        steps.SETTING_FIXED: "sysadmin",
    }


def test_a_condition_is_judged_by_the_most_the_run_was_allowed():
    stop = stopped("DiskLimit", False, limits={"a": {"disk_gb": 10}, "b": {"disk_gb": 20}})
    assert offered(stop, known(stop, disk_gb=15)).state == conditions.HOLDS
    assert offered(stop, known(stop, disk_gb=30)).state == conditions.OVER
    unsaid = stopped("DiskLimit", False, limits={})
    assert offered(unsaid, known(unsaid, disk_gb=30)).state == conditions.UNREADABLE
