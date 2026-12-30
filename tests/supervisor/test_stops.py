"""Each stuck stop is one log line whose template names its cause. A stop is the task's own state, so the line
is INFO with no problem mark, and System health never lists it."""

import logging

from meta_harness import problems
from meta_harness.supervisor import stops
from meta_harness.supervisor.rules import Facts, decide


def test_a_stop_is_logged_at_info_with_its_cause_and_no_problem_mark(caplog):
    caplog.set_level(logging.INFO, logger="meta_harness.supervisor")
    stops.logged("t-0123456789ab", "review_unresolved", "its fix rounds did not settle the review")
    stops.logged("t-0123456789ab", "merge_tries_used", "it kept coming back")

    first, second = caplog.records
    assert [r.levelno for r in caplog.records] == [logging.INFO, logging.INFO]
    assert first.getMessage().startswith("a task stopped stuck (review_unresolved): t-0123456789ab, because")
    assert first.msg != second.msg, "the template holds the cause"
    assert not hasattr(first, "problem") and problems.mark(first) is None


def test_a_stop_reaches_no_problem_report(caplog):
    """The reporter takes warnings and errors, so a stop is never a sighting System health counts."""
    caplog.set_level(logging.WARNING, logger="meta_harness.supervisor")
    stops.logged("t-0123456789ab", "review_unresolved", "its fix rounds did not settle the review")

    assert caplog.records == []


def test_a_set_aside_or_a_stuck_situation_a_person_has_is_a_stop_and_one_the_task_manager_acts_on_is_not():
    assert stops.stopped("planner", "set_aside", "set_aside")
    assert stops.stopped("operator", "merge_tries_used", "merge_tries_used")
    assert not stops.stopped("supervisor", "review_clean_conflict", "review_clean_conflict"), "it merges it"
    assert not stops.stopped("operator", "merge_waiting", "merge_waiting")
    assert not stops.stopped("operator", "failed", "failed_goal_held"), "its goal's resume moves it"


class Log:
    """What records events, for a stop."""

    def __init__(self) -> None:
        self.recorded: list[tuple[str, dict, dict]] = []

    def emit(self, event_type: str, payload: dict | None = None, **fields: object) -> str:
        self.recorded.append((event_type, payload or {}, fields))
        return "id"

    def read(
        self, from_position: int = 0, limit: int = 500, before_position: int | None = None, **filters: str
    ) -> dict:
        return {"events": []}


def test_a_stop_is_recorded_with_its_goals_owner_its_cause_and_what_happened(caplog):
    """The Inbox tells a sysadmin of it, so the reason is the sentence that says what happened, with nothing to
    press."""
    caplog.set_level(logging.INFO, logger="meta_harness.supervisor")
    task = {"id": "t-0123456789ab", "title": "Fix the login page on phones", "name": "Fix the login page"}
    events, stuck = Log(), {"pull": "open", "goal": "active", "mergeable": "clean", "drives_left": False}
    facts = Facts("review_unresolved", autonomy="yolo", findings_open=2, **stuck)

    stops.recorded(events, task, {"id": "g-1", "owner": "Ana@example.com"}, decide(facts))

    [(event_type, payload, fields)] = events.recorded
    assert event_type == "task_stopped" and fields == {"actor": "supervisor"}
    assert payload == {
        "task": "t-0123456789ab",
        "title": "Fix the login page",
        "goal": "g-1",
        "goal_owner": "ana@example.com",
        "cause": "review_unresolved",
        "reason": "The review left 2 findings open.",
    }
    assert [r.levelno for r in caplog.records] == [logging.INFO], "logged too, and no problem"


def test_a_stop_of_a_task_of_no_goal_names_no_owner():
    events = Log()
    facts = Facts("review_unresolved", pull="open", goal="none", mergeable="clean", drives_left=False)
    stops.recorded(events, {"id": "t-1", "title": "Smoke"}, None, decide(facts))
    assert (events.recorded[0][1]["goal"], events.recorded[0][1]["goal_owner"]) == ("", "")
