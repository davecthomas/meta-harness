"""What `stop_steps.of` reads of a stopped task from Muxxy's own records, and what it says it could not read."""

import logging
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import goal_rows
import psycopg
import pytest
import starts
from psycopg.types.json import Jsonb

from meta_harness import db, outside, stop_steps
from meta_harness.planner import store as goals
from meta_harness.run_service import goal_grants
from meta_harness.stop_steps import facts, steps, stops
from meta_harness.stop_steps.decide import Next
from meta_harness.stop_steps.facts import Facts
from meta_harness.stop_steps.stops import Commits, Ended
from meta_harness.tasks import store
from meta_harness.work import Work

from . import test_stops
from .test_stops import PR, _event, _Events, _new, _run, migrated  # noqa: F401

pytestmark = pytest.mark.db

ISSUE = "github:o/r#1"


@pytest.fixture(autouse=True)
def asked_by_the_deployment(monkeypatch):
    """Whoever asks, a test's own work ends with it. Each user pays with the deployment's keys unless a test says
    otherwise."""
    from meta_harness.run_service import routing

    monkeypatch.setattr(routing, "runs_on", lambda tier, email: True)
    with Work.for_deployment("a test").run():
        yield


def _held(conn: psycopg.Connection, status: str = "active", **goal: Any) -> tuple[str, str, str]:
    """A running task of an issue in a goal: the goal's id, the issue's ref and the task's id."""
    ref = f"{ISSUE}{uuid.uuid4().int % 10**9}"
    goal_id = goal_rows.insert(conn, "pat@example.com", status=status, repos=["o/r"], label=None, **goal)
    task_id = _new(conn, goal_id=goal_id)
    conn.execute("UPDATE tasks.task SET external_ref = %s WHERE id = %s", (ref, task_id))
    goals.save_link(conn, ref, goal_id, "o/r", "open", [], task_id=task_id)
    store.set_status(conn, task_id, "running")
    return goal_id, ref, task_id


def _ends(conn: psycopg.Connection, task_id: str, kind: str = "max_turns", **said: Any) -> None:
    store.set_status(conn, task_id, "failed", f"it met {kind}", reason_kind=kind, **said)


def _parks(conn: psycopg.Connection, task_id: str, kind: str = "fix_rounds_used", head: str = "head") -> None:
    store.set_status(conn, task_id, "running", pr_url=PR, head_sha="opened")
    pull = Commits(head, head)
    store.set_status(conn, task_id, "review_unresolved", f"it met {kind}", reason_kind=kind, pull=pull)


def _again(conn: psycopg.Connection, task_id: str) -> None:
    starts.requeue(conn, task_id, "retry", None, "pat")
    store.set_status(conn, task_id, "running")


def _of(conn: psycopg.Connection, task_id: str, *events: dict[str, Any], client: Any = None, later: int = 0) -> Next:
    now = test_stops.NOW + timedelta(minutes=later)
    return stop_steps.of([store.get(conn, task_id)], client or _Events(*events), now)[task_id]


def _facts(conn: psycopg.Connection, task_id: str, *events: dict[str, Any], client: Any = None) -> Facts:
    return facts.read([store.get(conn, task_id)], client or _Events(*events), test_stops.NOW)[task_id][1]


def _review(task_id: str, minutes: float, head: str, verdict: str = "clean", **said: Any) -> dict[str, Any]:
    return _event(task_id, "pull_request_reviewed", minutes, head_sha=head, verdict=verdict, **said)


# The case the spec starts from.


def test_vl_16755_is_offered_a_split_and_an_edit_and_no_run(conn):
    goal_id, ref, task_id = _held(conn, max_usd=100, autonomy="assertive")
    events = [_event(task_id, "task_routed", -200, tier="standard")]
    _run(conn, task_id, 1, 2, turns=81, spent_usd="6.10")
    _ends(conn, task_id)
    starts.drive(conn, task_id, "retry", "a stronger model", 0, complexity="high")
    events += [_event(task_id, "task_routed", -140, tier="complex")]
    _run(conn, task_id, 3, 60, turns=152, route_tier="complex", spent_usd="14.20", end_reason="run_canceled")
    store.set_status(conn, task_id, "running")
    store.request_cancel(conn, task_id, "stop", ended=Ended("person", "pat"))
    store.set_status(conn, task_id, "canceled", "the task was canceled", reason_kind="run_canceled")
    events += [_event(task_id, "attempt_finished", -5, spent_usd="97.86")]

    found = _of(conn, task_id, *events)
    assert found.stop is not None and (found.reads_as, found.stop.answered_by) == ("max_turns", steps.STRONGER)
    assert found.names == (steps.SPLIT, steps.EDIT_ISSUE)
    assert not any(steps.starts(name) for name in found.names) and found.own == ""
    assert (found.short, found.unread) == ("ceiling", ()), "and what the goal has left covers no run"


# Whose task it is.


def test_a_task_that_never_ran_is_offered_its_first_run(conn):
    _, _, task_id = _held(conn)
    store.request_cancel(conn, task_id, "stop", ended=Ended("person", "pat"))
    store.set_status(conn, task_id, "canceled", "the task was canceled")
    [offered] = _of(conn, task_id).steps
    assert (offered.step, offered.label) == (steps.RUN_AGAIN, "Run it")


def test_a_canceled_healthy_task_goes_on_from_its_work_while_muxxy_keeps_it(conn):
    _, _, task_id = _held(conn)
    _run(conn, task_id, -30, -10, turns=20)
    store.request_cancel(conn, task_id, "stop", ended=Ended("person", "pat"))
    store.set_status(conn, task_id, "canceled", "the task was canceled", reason_kind="run_canceled")
    assert _of(conn, task_id).names == (steps.RUN_AGAIN, steps.RUN_FROM_START)
    assert _of(conn, task_id, later=60 * 24 * 3).names == (steps.RUN_FROM_START,)


def test_the_work_of_a_canceled_task_is_kept_from_when_it_was_canceled(conn):
    _, _, task_id = _held(conn)
    _run(conn, task_id, -60 * 24 * 9, -60 * 24 * 8, turns=20)
    store.request_cancel(conn, task_id, "stop", ended=Ended("person", "pat"))
    store.set_status(conn, task_id, "canceled", "the task was canceled", reason_kind="run_canceled")
    assert _of(conn, task_id).names == (steps.RUN_AGAIN, steps.RUN_FROM_START), "it waited a week for an approval"


def test_the_kill_switch_stops_every_start_while_the_scheduler_drains_too(conn, monkeypatch):
    from meta_harness.scheduler import admission

    _, _, task_id = _held(conn)
    _ends(conn, task_id, "sandbox_broke")
    monkeypatch.setattr(admission, "kill_switch_state", lambda: (False, True))
    assert _of(conn, task_id).own == steps.RUN_AGAIN, "a drain alone ends by itself"
    monkeypatch.setattr(admission, "kill_switch_state", lambda: (True, True))
    assert (_of(conn, task_id).own, _of(conn, task_id).says) == ("", "switched_off")


@pytest.mark.parametrize(
    ("change", "says"),
    (
        ("UPDATE planner.issue_link SET dropped = true WHERE ref = %(ref)s", "issue_left"),
        ("UPDATE planner.goal SET status = 'canceled' WHERE id = %(goal)s", "goal_canceled"),
        ("UPDATE planner.goal SET status = 'met' WHERE id = %(goal)s", "goal_met"),
        ("UPDATE planner.issue_link SET split_into = '{github:o/r#8}' WHERE ref = %(ref)s", "split"),
    ),
)
def test_a_task_whose_issue_or_goal_ended_its_work_has_no_step(conn, change, says):
    goal_id, ref, task_id = _held(conn)
    _ends(conn, task_id)
    conn.execute(change, {"ref": ref, "goal": goal_id})
    found = _of(conn, task_id)
    assert (found.says, found.names, found.own) == (says, (), "")


def test_an_issue_another_goal_took_links_to_that_goal(conn):
    _, ref, task_id = _held(conn)
    _ends(conn, task_id)
    other = goal_rows.insert(conn, "sam@example.com", repos=["o/r"], label=None)
    conn.execute("UPDATE planner.issue_link SET goal_id = %s WHERE ref = %s", (other, ref))
    found = _of(conn, task_id)
    assert (found.says, found.waits_for, found.names) == ("issue_left", (other,), ())


def test_a_paused_goal_keeps_the_steps_that_start_no_run(conn):
    _, _, task_id = _held(conn, "paused")
    _ends(conn, task_id, "DiskLimit")
    found = _of(conn, task_id)
    assert found.names == (steps.EDIT_ISSUE, steps.RAISE_DISK) and found.says == "DiskLimit"
    _, _, broke = _held(conn, "paused")
    _ends(conn, broke, "sandbox_broke")
    found = _of(conn, broke)
    assert (found.says, found.names, found.own, found.who) == ("goal_waits", (), "", "goal")


# Its pull request.


def test_a_merged_pull_request_ends_the_task_and_a_closed_one_starts_it_over(conn):
    _, _, merged = _held(conn)
    _parks(conn, merged)
    goals.save_pull_request_end(conn, merged, PR, "merged")
    assert _of(conn, merged).own == steps.END_MERGED

    _, _, closed = _held(conn)
    _parks(conn, closed)
    goals.save_pull_request_end(conn, closed, PR, "closed")
    found = _of(conn, closed)
    assert (found.says, found.names) == ("pull_closed", (steps.START_OVER,))


def test_a_merge_comes_first_only_at_the_commit_a_review_passed(conn):
    _, _, task_id = _held(conn)
    _parks(conn, task_id)
    assert _of(conn, task_id, _review(task_id, 1, "head")).names[0] == steps.MERGE
    assert _of(conn, task_id, _review(task_id, 1, "older")).names[0] != steps.MERGE
    brought = _event(task_id, "base_brought_in", 2, head_sha="head", review_stands=True)
    assert _of(conn, task_id, _review(task_id, 1, "older"), brought).names[0] == steps.MERGE, "the same work"
    held = _event(task_id, "security_reviewed", 3, passed=False)
    names = _of(conn, task_id, _review(task_id, 1, "head"), held).names
    assert not {steps.MERGE, steps.MERGE_AS_IS} & set(names), "its security review did not pass"


def test_the_verdict_of_a_person_stands_though_their_event_was_heard_before_the_agents(conn):
    """Two services tell of a review, so what they told arrives in either order."""
    _, _, task_id = _held(conn)
    _parks(conn, task_id)
    found = _review(task_id, 1, "head", "clean", round=1, findings=0)
    theirs = [
        _event(task_id, "operator_review_claimed", 2),
        _event(task_id, "operator_review_submitted", 3, verdict="changes", kept=0, findings=1),
    ]
    assert not _facts(conn, task_id, *theirs, found).review_passed
    assert _facts(conn, task_id, found).review_passed


def test_a_review_that_an_approver_asked_to_have_again_passed_nothing(conn, monkeypatch):
    from meta_harness.tasks import approvals

    _, _, task_id = _held(conn)
    _parks(conn, task_id)
    asked = {"round_asked_at": test_stops.NOW - timedelta(minutes=5)}
    monkeypatch.setattr(approvals.muxxy_devs, "holds_changes", lambda: True)
    monkeypatch.setattr(approvals, "for_tasks", lambda conn, ids: dict.fromkeys(ids, asked))
    assert not _facts(conn, task_id, _review(task_id, -10, "head")).review_passed
    assert _facts(conn, task_id, _review(task_id, -1, "head")).review_passed
    asked["round_asked_at"] = test_stops.NOW
    assert _facts(conn, task_id, _review(task_id, -10, "head")).review_passed, "that start is what this is asked of"


def test_a_review_asked_for_before_the_start_that_is_looked_back_at_counts_when_that_start_asks_again(
    conn, monkeypatch
):
    """The approval keeps the last ask, which is then that start."""
    from meta_harness.tasks import approvals

    _, _, task_id = _held(conn)
    _parks(conn, task_id)
    row, at = store.rows_of(conn, [task_id])[task_id], test_stops.NOW + timedelta(minutes=1)
    held = [True]
    monkeypatch.setattr(approvals.muxxy_devs, "holds_changes", lambda: held[0])
    monkeypatch.setattr(approvals, "for_tasks", lambda conn, ids: dict.fromkeys(ids, {"round_asked_at": at}))

    def passed(*events: dict[str, Any]) -> bool:
        return facts.just_before(row, _Events(_review(task_id, -10, "head"), *events), at)[1].review_passed

    assert passed() and not passed(_event(task_id, "approval_review_asked", -5))
    assert passed(_event(task_id, "approval_review_asked", 1)), "that start's own"
    assert not passed(_event(task_id, "approval_given", -5, yolo=True)), "an approval at YOLO asks for one more round"
    assert passed(_event(task_id, "approval_given", -5, yolo=False))
    held[0] = False
    assert passed(_event(task_id, "approval_review_asked", -5)), "nobody waits for an approver here"


def test_events_that_came_late_are_read_past_a_page_that_ends_after_the_moment_asked_for(monkeypatch):
    late = [_event("t-1", "turn_finished", minute) for minute in (-3, 5, 6, -2, -1)]
    client = _Events(*late)
    heard = facts.Heard(client, [], until=test_stops.NOW)
    filters = {"task_id": "t-1", "event_type": "turn_finished"}
    pages, after = [], 0
    while (page := heard.read(after, 2, **filters)["events"]) and len(pages) < 5:
        pages.append([each["position"] for each in page])
        after = page[-1]["position"]
        if len(page) < 2:
            break
    assert pages == [[1, 4], [5]]


def test_work_pushed_since_the_stop_is_reviewed_first(conn):
    _, _, task_id = _held(conn)
    _parks(conn, task_id)
    assert _of(conn, task_id).names[0] != steps.REVIEW_AGAIN
    store.pull_stands(conn, task_id, PR, Commits("head2", "work2"))
    assert _of(conn, task_id).names[0] == steps.REVIEW_AGAIN


# What the steps change.


def test_a_stronger_model_is_offered_until_one_has_tried(conn):
    _, _, task_id = _held(conn, autonomy="ask")
    routed = _event(task_id, "task_routed", -20, tier="standard")
    _run(conn, task_id, 1, 2)
    _ends(conn, task_id)
    assert _of(conn, task_id, routed).names == (steps.STRONGER,)
    again = _event(task_id, "task_routed", -10, tier="complex")
    assert _of(conn, task_id, routed, again).names == (steps.SPLIT, steps.EDIT_ISSUE)


def test_a_task_held_to_its_tier_is_never_offered_a_stronger_model(conn, monkeypatch):
    from meta_harness.run_service import routing

    def names(**columns: Any) -> tuple[str, ...]:
        _, _, task_id = _held(conn, autonomy="ask")
        for name, value in columns.items():
            conn.execute(f"UPDATE tasks.task SET {name} = %s WHERE id = %s", (value, task_id))
        _run(conn, task_id, 1, 2)
        _ends(conn, task_id)
        return _of(conn, task_id, _event(task_id, "task_routed", -20, tier="standard")).names

    assert names(max_tier="standard") == (steps.SPLIT, steps.EDIT_ISSUE)
    monkeypatch.setattr(routing, "runs_on", lambda tier, email: tier != "complex")
    assert names() == (steps.SPLIT, steps.EDIT_ISSUE), "nor one whose keys run no model of the stronger tier"


def test_a_pinned_task_that_was_never_routed_has_nothing_stronger_and_can_be_split(conn):
    _, _, task_id = _held(conn, autonomy="ask")
    conn.execute("UPDATE tasks.task SET pin = 'harness:p/m' WHERE id = %s", (task_id,))
    _run(conn, task_id, 1, 2, route_tier="pinned")
    _ends(conn, task_id)
    found = _of(conn, task_id)
    assert (found.names, found.unread) == ((steps.SPLIT, steps.EDIT_ISSUE), ())


def test_muxxy_sends_no_task_back_that_used_its_sizes_turns(conn):
    _, ref, task_id = _held(conn)
    conn.execute("UPDATE planner.issue_link SET size = 'small' WHERE ref = %s", (ref,))
    routed = _event(task_id, "task_routed", -20, tier="standard")
    _parks(conn, task_id)
    assert _of(conn, task_id, routed).own == steps.FIX_STRONGER
    used = (
        _event(task_id, "run_finished", -5, "r-1", turns=100_000),
        _event(task_id, "attempt_finished", -4, "r-1", spent_usd="1"),
    )
    found = _of(conn, task_id, routed, *used)
    assert found.own == "" and steps.FIX_STRONGER in found.names, "a person may still choose to"


def test_the_spend_steps_name_the_tasks_own_amounts_and_stop_at_the_ceiling(conn, monkeypatch):
    from meta_harness.config import store as config

    _, _, task_id = _held(conn)
    conn.execute("UPDATE tasks.task SET max_usd = 5 WHERE id = %s", (task_id,))
    _run(conn, task_id, 1, 2)
    _ends(conn, task_id, "spend_limit_used")
    amounts = {each.step: each.usd for each in _of(conn, task_id).steps}
    assert amounts == {steps.SPEND_AGAIN: "5.00", steps.SPEND_MORE: "10.00"}
    monkeypatch.setattr(config, "task_spend_ceiling", lambda: Decimal(5))
    assert _of(conn, task_id).names == (steps.SPEND_AGAIN,)


def test_a_goal_with_no_room_offers_its_budget_first_and_only_a_sysadmin_at_the_ceiling(conn):
    def found(budget: int) -> Next:
        _, _, task_id = _held(conn, max_usd=budget)
        _run(conn, task_id, 1, 2, spent_usd="2")
        _ends(conn, task_id, "spend_limit_used")
        # The goal may pass its budget by a tenth, so this leaves $1 for a run that cost $2.
        return _of(conn, task_id, _event(task_id, "attempt_finished", -5, spent_usd=str(budget * 1.1 - 1)))

    assert (found(10).names, found(10).short) == ((steps.RAISE_GOAL_BUDGET,), "goal")
    at_ceiling = found(100)
    assert (at_ceiling.names, at_ceiling.short, at_ceiling.who) == ((steps.OPEN_SETTING,), "ceiling", "sysadmin")


def test_a_task_that_was_just_started_again_takes_no_room_from_itself(conn):
    """Its new run may hold its share of the goal, and have spent some, by the time this is asked."""
    goal_id, _, task_id = _held(conn, max_usd=10)
    _run(conn, task_id, 1, 2, spent_usd="2")
    _ends(conn, task_id, "spend_limit_used")
    before = store.rows_of(conn, [task_id])[task_id]
    room = facts.read([before], _Events(), test_stops.NOW)[task_id][1].share
    _again(conn, task_id)
    [stop] = [each for each in stops.saved(conn, [task_id])[task_id] if each.answered_at]
    goal_grants.reserve(conn, task_id, goal_id, Decimal(4))
    spent_since = _event(task_id, "attempt_finished", 60, spent_usd="3")
    assert room is not None and facts.just_before(before, _Events(spent_since), stop.answered_at)[1].share == room


def test_what_a_goals_other_tasks_did_after_a_start_is_none_of_what_was_known_before_it(conn, monkeypatch):
    from meta_harness.supervisor import first_change

    monkeypatch.setattr(first_change, "due", lambda goal, task: False)
    goal_id, _, task_id = _held(conn, max_usd=10)
    other = _new(conn, goal_id=goal_id)
    store.set_status(conn, other, "running")
    store.set_status(conn, other, "ready", pr_url=PR)
    conn.execute("UPDATE tasks.task SET repo = 'o/after' WHERE id = ANY(%s)", ([other, task_id],))
    _needs(conn, task_id)
    before = store.rows_of(conn, [task_id])[task_id]
    _again(conn, task_id)
    store.set_status(conn, other, "closed", "its pull request merged", reason_kind="merged")
    [stop] = [each for each in stops.saved(conn, [task_id])[task_id] if each.answered_at]

    assert stop.answered_at is not None

    def known(at: datetime) -> tuple[bool, Decimal | None]:
        told = _event(other, "pull_request_merged", 0), _event(other, "attempt_finished", 0, spent_usd="3")
        events = _Events(*(each | {"time_utc": at.isoformat(), "source": "run"} for each in told))
        found = facts.just_before(before, events, stop.answered_at)[1]
        return found.change.merged, found.share

    while_stopped = stop.at + (stop.answered_at - stop.at) / 2
    (merged, left), (merged_since, left_then) = known(while_stopped), known(stop.answered_at)
    assert (merged, merged_since) == (True, False)
    assert (left, left_then) == (Decimal(8), Decimal(10)), "a tenth over its budget, less what was spent by then"


def test_a_task_of_the_same_goal_that_started_meanwhile_holds_its_share(conn):
    """Both were stopped when the page asked for both."""
    goal_id, _, task_id = _held(conn, max_usd=10)
    _ends(conn, task_id, "sandbox_broke")
    beside = _new(conn, goal_id=goal_id)
    store.set_status(conn, beside, "running")
    _ends(conn, beside, "sandbox_broke")
    asked = [store.get(conn, each) for each in (task_id, beside)]
    alone = facts.read(asked, _Events(), test_stops.NOW)[task_id][1].share
    _again(conn, beside)
    goal_grants.reserve(conn, beside, goal_id, Decimal(6))
    found = facts.read(asked, _Events(), test_stops.NOW)
    assert list(found) == [task_id] and alone is not None
    assert found[task_id][1].share is not None and found[task_id][1].share < alone


# What only a person can give.


def test_a_key_that_has_come_starts_the_task(conn, monkeypatch):
    from meta_harness.run_service import routing

    _, _, task_id = _held(conn)
    _ends(conn, task_id, "NoModelKey")
    assert _of(conn, task_id).own == steps.RUN_AGAIN
    monkeypatch.setattr(routing, "runs_on", lambda tier, email: False)
    found = _of(conn, task_id)
    assert (found.names, found.own) == ((steps.ADD_MODEL_KEY,), "")


def test_a_pinned_task_needs_a_key_for_its_own_pair(conn, monkeypatch):
    from meta_harness.run_service import routing

    _, _, task_id = _held(conn)
    conn.execute("UPDATE tasks.task SET pin = 'harness:p/m' WHERE id = %s", (task_id,))
    _ends(conn, task_id, "NoModelKey")
    monkeypatch.setattr(routing, "pin_runs_on", lambda pin, email: False)
    assert _of(conn, task_id).names == (steps.ADD_MODEL_KEY,)
    monkeypatch.undo()
    conn.execute("UPDATE tasks.task SET pin = 'no pair' WHERE id = %s", (task_id,))
    found = _of(conn, task_id)
    assert found.own == "" and "key" in found.unread, "a pin that names no pair says nothing of a key"


def test_an_unread_failure_waits_from_when_a_model_could_first_read_it(conn, monkeypatch):
    from meta_harness.planner import updates, user_keys_api

    _, _, task_id = _held(conn)
    store.set_status(conn, task_id, "failed", "something new went wrong", reason_kind="new_code")
    standing, held = [user_keys_api.NONE], {}
    monkeypatch.setattr(updates, "settings", lambda: {"model": "claude:claude-haiku-5-5"})
    monkeypatch.setattr(user_keys_api, "standing", lambda email: standing[0])
    monkeypatch.setattr(user_keys_api, "held", lambda email: held)
    assert _of(conn, task_id, later=300).names == (steps.ADD_MODEL_KEY,)
    standing[0], held["anthropic"] = "profile", {"set_at": (test_stops.NOW + timedelta(minutes=290)).isoformat()}
    assert (_of(conn, task_id, later=300).reads_as, _of(conn, task_id, later=300).names) == ("unread", ())
    assert _of(conn, task_id, later=360).reads_as == "unknown"
    outside.gave_up("model_provider")
    outside.gave_up("model_provider")
    outside.gave_up("model_provider")
    assert _of(conn, task_id, later=360).reads_as == "unread", "no model answers now"


@pytest.mark.parametrize("configured", ("the models of its own job", "the model that writes updates"))
def test_a_key_counts_for_an_unread_failure_only_when_a_model_that_reads_those_runs_on_it(
    conn, monkeypatch, configured: str
):
    from meta_harness.config import ai_models
    from meta_harness.planner import updates, user_keys_api

    _, _, task_id = _held(conn)
    store.set_status(conn, task_id, "failed", "something new went wrong", reason_kind="new_code")

    def at(minutes: float) -> dict[str, str]:
        return {"set_at": (test_stops.NOW + timedelta(minutes=minutes)).isoformat()}

    held = {"openai": at(-900)}
    job = {"report": ["claude:claude-haiku-5-5"]} if configured.endswith("job") else {}
    monkeypatch.setattr(ai_models, "call_models", job.get)
    monkeypatch.setattr(updates, "settings", lambda: {"model": "openai:gpt" if job else "claude:claude-haiku-5-5"})
    monkeypatch.setattr(user_keys_api, "standing", lambda email: user_keys_api.PROFILE)
    monkeypatch.setattr(user_keys_api, "held", lambda email: held)
    assert _of(conn, task_id, later=300).names == (steps.ADD_MODEL_KEY,), "that key pays for another provider's models"
    held["anthropic"] = at(200)
    since = _facts(conn, task_id).readable_since
    assert since is not None and since.isoformat() == held["anthropic"]["set_at"]
    held["openai"] = at(290)
    assert _facts(conn, task_id).readable_since == since, "a key for something else changes nothing"


def test_a_task_that_used_no_connection_says_nothing_of_one(conn):
    _, _, task_id = _held(conn)
    store.set_status(conn, task_id, "failed", "pat has no working GitHub connection. Connect GitHub again")
    found = _of(conn, task_id)
    assert (found.own, found.names) == ("", (steps.RECONNECT_GITHUB,)) and "github" in found.unread


def test_what_github_said_counts_only_for_the_stop_and_the_condition_it_was_asked_of(conn):
    _, _, task_id = _held(conn)
    _parks(conn, task_id, "check_limit_low")
    stopped = _of(conn, task_id).stop
    conn.execute(
        "INSERT INTO supervisor.standing (task_id, owner, situation, reason) VALUES (%s, 'supervisor', 'x', 'x')",
        (task_id,),
    )

    def own(at: datetime, condition: str, over: bool, minutes_ago: int = 1) -> tuple[str, bool]:
        asked_at = test_stops.NOW - timedelta(minutes=minutes_ago)
        said = {"stop": at.isoformat(), "condition": condition, "over": over, "at": asked_at.isoformat()}
        conn.execute("UPDATE supervisor.standing SET answer = %s WHERE task_id = %s", (Jsonb(said), task_id))
        found = _of(conn, task_id)
        return found.own, "answer" in found.unread

    assert "answer" in _of(conn, task_id).unread, "GitHub was not asked yet"
    assert own(stopped.at, "check_limit_low", True) == (steps.RERUN_CHECK, False)
    assert own(stopped.at, "check_limit_low", False) == ("", False)
    assert own(stopped.at - timedelta(minutes=5), "check_limit_low", True) == ("", True)
    assert own(stopped.at, "conflict", True) == ("", True)
    assert own(stopped.at, "check_limit_low", True, minutes_ago=14) == (steps.RERUN_CHECK, False)
    assert own(stopped.at, "check_limit_low", True, minutes_ago=16) == ("", True), "GitHub was not asked for a while"
    assert own(stopped.at, "check_limit_low", False, minutes_ago=16) == ("", False)


def test_a_github_connection_that_works_again_starts_the_task(conn, monkeypatch):
    from meta_harness import acting
    from meta_harness.planner import github_api

    _, _, task_id = _held(conn)
    store.set_status(conn, task_id, "failed", "pat has no working GitHub connection. Connect GitHub again")
    monkeypatch.setattr(acting, "of_task_row", lambda task: "pat@example.com")
    monkeypatch.setattr(github_api, "row_of", lambda identity: {"state": "expired"})
    assert _of(conn, task_id).names == (steps.RECONNECT_GITHUB,)
    monkeypatch.setattr(github_api, "row_of", lambda identity: {"state": "connected"})
    assert _of(conn, task_id).own == steps.RUN_AGAIN


def test_more_disk_than_the_run_had_starts_the_task(conn, monkeypatch):
    from meta_harness.run_service import disk_watch

    _, _, task_id = _held(conn)
    _run(conn, task_id, 1, 2)
    _ends(conn, task_id, "DiskLimit")
    assert _of(conn, task_id).names == (steps.EDIT_ISSUE, steps.RAISE_DISK)
    monkeypatch.setattr(disk_watch, "limit_gb", lambda: 20)
    assert _of(conn, task_id).own == steps.RUN_AGAIN


# The change it needs merged first.


def _needs(conn: psycopg.Connection, task_id: str, *refs: str) -> None:
    said = {"needs": "the new column", "repo": "o/r"}
    store.set_status(
        conn, task_id, "failed", "it needs another change first", reason_kind="needs_work", reason_facts=said
    )
    if refs:
        store.set_waits_on(conn, task_id, list(refs))


def test_a_task_waits_for_the_issue_that_makes_its_change_and_starts_when_that_closes(conn):
    goal_id, _, task_id = _held(conn)
    _, first, _ = _held(conn)
    _needs(conn, task_id, first)
    found = _of(conn, task_id)
    assert (found.condition, found.waits_for, found.names, found.who) == (
        "change_not_merged",
        (first.removeprefix("github:"),),
        (),
        "wait",
    )
    conn.execute("UPDATE planner.issue_link SET state = 'closed' WHERE ref = %s", (first,))
    assert _of(conn, task_id).own == steps.RUN_AGAIN


def test_a_task_that_waits_for_one_a_person_canceled_links_to_it(conn):
    _, _, task_id = _held(conn)
    _, first, other = _held(conn)
    _needs(conn, task_id, first)
    store.request_cancel(conn, other, "stop", ended=Ended("person", "pat"))
    store.set_status(conn, other, "canceled", "the task was canceled")
    [link] = _of(conn, task_id).steps
    assert (link.step, link.about) == (steps.OPEN_GOAL, other)


def test_a_merge_counts_from_when_it_was_told_and_not_from_when_its_task_closed(conn, monkeypatch):
    from meta_harness.supervisor import first_change

    monkeypatch.setattr(first_change, "due", lambda goal, task: False)
    _, _, other = _held(conn)
    store.set_status(conn, other, "ready", pr_url=PR)
    _, _, task_id = _held(conn)
    conn.execute("UPDATE tasks.task SET repo = 'o/merges' WHERE id = ANY(%s)", ([other, task_id],))
    _needs(conn, task_id)
    store.set_status(conn, other, "closed", "its pull request merged", reason_kind="merged")
    ours = {"source": "run"}
    assert _of(conn, task_id, _event(other, "pull_request_merged", -5) | ours).own == ""
    assert _of(conn, task_id, _event(other, "pull_request_merged", 5) | ours).own == steps.RUN_AGAIN


def test_a_merge_that_was_found_later_counts_from_when_it_happened_and_only_when_that_is_known(conn, monkeypatch):
    """The planner may find a merge made by hand long after it, and tells of it then."""
    from meta_harness.supervisor import first_change

    monkeypatch.setattr(first_change, "due", lambda goal, task: False)
    _, _, other = _held(conn)
    store.set_status(conn, other, "ready", pr_url=PR)
    _, _, task_id = _held(conn)
    conn.execute("UPDATE tasks.task SET repo = 'o/found' WHERE id = ANY(%s)", ([other, task_id],))
    _run(conn, task_id, 1, 2, base_sha="m1")
    _needs(conn, task_id)
    store.set_status(conn, other, "closed", "its pull request merged", reason_kind="merged")

    def own(merge_sha: str, merged: float | None) -> str:
        said = {} if merged is None else {"merged_at": (test_stops.NOW + timedelta(minutes=merged)).isoformat()}
        found = _event(other, "pull_request_merged", 5, merge_sha=merge_sha, **said)
        return _of(conn, task_id, found | {"source": "planner"}).own

    assert own("m2", 4) == steps.RUN_AGAIN
    assert own("m1", 4) == "", "the stopped run began from it"
    assert own("m0", -60) == "", "the base had gone on from it when the stopped run began"
    assert own("m2", None) == "", "no record says when"
    # A person canceled that task before this one stopped, and merged its pull request after: no row of a task moves.
    conn.execute("UPDATE tasks.task SET updated_at = %s WHERE id = %s", (test_stops.NOW - timedelta(hours=1), other))
    assert own("m2", 4) == ""
    goals.save_pull_request_end(conn, other, PR, "merged")
    assert own("m2", 4) == steps.RUN_AGAIN


def test_a_task_that_stops_again_while_it_is_read_is_read_again(conn, monkeypatch):
    _, _, task_id = _held(conn)
    _, first, _ = _held(conn)
    _needs(conn, task_id)
    conn.execute("UPDATE tasks.task SET waits_on = '{}' WHERE id = %s", (task_id,))
    then = store.get(conn, task_id)
    _again(conn, task_id)
    _needs(conn, task_id, first)
    found = stop_steps.of([then], _Events(), test_stops.NOW)[task_id]
    assert (found.own, found.waits_for) == ("", (first.removeprefix("github:"),)), (
        "the caller's row is of the stop before"
    )

    rows, reads = store.rows_of, []

    def moves(connection: psycopg.Connection, task_ids: list[str]) -> dict[str, dict[str, Any]]:
        reads.append(task_ids)
        if len(reads) == 1:
            _again(conn, task_id)
            _ends(conn, task_id, "sandbox_broke")
        return rows(connection, task_ids)

    monkeypatch.setattr(store, "rows_of", moves)
    assert _of(conn, task_id).reads_as == "sandbox_broke" and len(reads) == 2


def test_the_events_of_a_task_that_stops_again_while_it_is_read_are_read_again_too(conn):
    """Its second run may have spent what the goal had left."""
    _, _, task_id = _held(conn, max_usd=10)
    _ends(conn, task_id, "sandbox_broke")
    then = store.get(conn, task_id)
    events = _Events()

    class Moves:
        """The event service, whose first answer is from before the task ran again and stopped."""

        def read(self, *args: Any, **filters: str) -> dict[str, Any]:
            page = events.read(*args, **filters)
            if not events.events:
                _again(conn, task_id)
                _ends(conn, task_id, "sandbox_broke")
                events.events.append({"position": 1, **_event(task_id, "attempt_finished", 0, spent_usd="11")})
            return page

    found = facts.read([then], Moves(), test_stops.NOW)[task_id][1]
    assert found.share == 0 and len(found.streak) == 2


def test_two_tasks_that_wait_for_each_other_each_offer_the_goal(conn):
    _, one, first = _held(conn)
    _, two, second = _held(conn)
    _needs(conn, first, two)
    _needs(conn, second, one)
    with db.connect(autocommit=True) as saved:
        for task_id in (first, second):
            saved.execute(
                "INSERT INTO supervisor.standing (task_id, owner, situation, reason) VALUES (%s, 'operator', 'x', 'y')",
                (task_id,),
            )
    read = stop_steps.of([store.get(conn, first), store.get(conn, second)], _Events(), test_stops.NOW)
    assert [found.names for found in read.values()] == [(steps.OPEN_GOAL,)] * 2
    assert read[first].steps[0].about == two.removeprefix("github:"), "neither has a step to link to"


# What could not be read.


class _Down:
    def read(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        raise OSError("the event service does not answer")


class _Counted(_Events):
    """The event service, which counts the reads and fails for some tasks."""

    def __init__(self, *events: dict[str, Any], fails_for: str = "") -> None:
        super().__init__(*events)
        self.reads, self.fails_for = 0, fails_for

    def read(self, from_position: int = 0, limit: int = 500, **filters: str) -> dict[str, Any]:
        self.reads += 1
        if self.fails_for and self.fails_for in filters["task_id"]:
            raise OSError("the event service does not answer")
        return super().read(from_position, limit, **filters)


def test_many_tasks_are_read_together(conn, monkeypatch):
    from meta_harness.planner import membership
    from meta_harness.scheduler import admission

    goal_id, _, first = _held(conn, max_usd=50)
    tasks = [first]
    for _ in range(8):
        _, ref, task_id = _held(conn)
        conn.execute("UPDATE tasks.task SET goal_id = %s WHERE id = %s", (goal_id, task_id))
        conn.execute("UPDATE planner.issue_link SET goal_id = %s WHERE ref = %s", (goal_id, ref))
        tasks.append(task_id)
    for task_id in tasks:
        _run(conn, task_id, 1, 2)
        _ends(conn, task_id)
    counts: dict[str, int] = {}
    for module, name in (
        (goals, "get_all"),
        (goals, "links_of"),
        (membership, "gone"),
        (admission, "kill_switch_state"),
        (outside, "observed"),
    ):

        def counted(*args: Any, _name: str = name, _reads: Any = getattr(module, name), **kwargs: Any) -> Any:
            counts[_name] = counts.get(_name, 0) + 1
            return _reads(*args, **kwargs)

        monkeypatch.setattr(module, name, counted)
    client = _Counted(*(_event(task_id, "task_routed", -20, tier="standard") for task_id in tasks))
    found = stop_steps.of([store.get(conn, task_id) for task_id in tasks], client, test_stops.NOW)
    assert [each.own for each in found.values()] == [steps.STRONGER] * 9
    assert client.reads == 1 and set(counts.values()) == {1} and len(counts) == 5


def test_events_that_fail_for_some_tasks_leave_the_answers_of_the_others(conn, monkeypatch):
    from meta_harness.events import pages

    monkeypatch.setattr(pages, "IDS_PER_READ", 1)
    tasks = [_held(conn)[2] for _ in range(3)]
    for task_id in tasks:
        _ends(conn, task_id)
    client = _Counted(*(_event(each, "task_routed", -20, tier="standard") for each in tasks), fails_for=tasks[1])
    found = stop_steps.of([store.get(conn, task_id) for task_id in tasks], client, test_stops.NOW)
    assert [found[task_id].own for task_id in tasks] == [steps.STRONGER, "", steps.STRONGER]
    assert "reviews" in found[tasks[1]].unread and not found[tasks[0]].unread


def test_a_task_in_the_way_that_whoever_asks_may_not_see_leaves_every_answer(conn):
    _, _, task_id = _held(conn)
    _, first, other = _held(conn)
    _needs(conn, task_id, first)
    store.request_cancel(conn, other, "stop", ended=Ended("person", "pat"))
    store.set_status(conn, other, "canceled", "the task was canceled")
    row = store.get(conn, task_id)
    with Work.as_user("sam@example.com").run():
        [link] = stop_steps.of([row], _Events(), test_stops.NOW)[task_id].steps
    assert (link.step, link.about) == (steps.OPEN_GOAL, first.removeprefix("github:"))


def test_an_event_that_was_not_read_for_every_task_is_asked_of_the_event_service(conn):
    client = _Counted(_event("t-1", "task_routed", -20, tier="standard"), _event("t-1", "budget_raised", -10))
    heard = facts.Heard(client, ["t-1"])
    assert client.reads == 1
    assert len(heard.read(task_id="t-1", event_type="task_routed")["events"]) == 1 == client.reads
    assert len(heard.read(task_id="t-1", event_type="budget_raised")["events"]) == 1, "none is not what was heard"


def test_todays_steps_are_those_of_the_page_with_what_the_task_manager_says_it_does(conn, monkeypatch):
    from meta_harness.supervisor import standing
    from meta_harness.tasks import service

    _, _, task_id = _held(conn)
    _ends(conn, task_id, "sandbox_broke")
    record = {"owner": "manager", "situation": "failed", "status": "failed", "moves": [], "checked_at": None}
    monkeypatch.setattr(standing, "for_tasks", lambda conn, ids: dict.fromkeys(ids, record))
    late = {"coming": False, "reason": "It did not come. It is up to you now."}
    monkeypatch.setattr(service, "retry_coming", lambda task, record, now=None: late)
    assert facts.today([store.get(conn, task_id)])[task_id][0] == steps.RUN_AGAIN, "its retry is 2 minutes late"


def test_with_no_events_a_canceled_task_offers_nothing_and_says_so(conn, caplog):
    _, _, task_id = _held(conn)
    _ends(conn, task_id)
    store.request_cancel(conn, task_id, "stop", ended=Ended("person", "pat"))
    with caplog.at_level(logging.INFO):
        found = _of(conn, task_id, client=_Down())
    assert (found.says, found.names, found.unread) == ("not_read", (), ("stops",))
    said = [each for each in caplog.records if "does not answer" in each.getMessage()]
    assert said and {each.levelno for each in said} == {logging.INFO}, "nothing acts on it yet, so it is no problem"


def test_with_no_events_a_failed_task_offers_no_run_and_names_what_is_missing(conn):
    _, _, task_id = _held(conn, max_usd=50)
    _run(conn, task_id, 1, 2)
    _ends(conn, task_id, "spend_limit_used")
    found = _of(conn, task_id, client=_Down())
    assert not any(steps.starts(name) for name in found.names) and "room" in found.unread


@pytest.mark.parametrize(
    ("place", "name", "unread"),
    (
        ("meta_harness.planner.membership.gone", "goal", "goal"),
        ("meta_harness.planner.store.links_of", "issue", "issue"),
        ("meta_harness.planner.store.pull_request_ends", "pull", "pull"),
        ("meta_harness.scheduler.admission.kill_switch_state", "switch", "switch"),
        ("meta_harness.outside.observed", "systems", "systems"),
        ("meta_harness.run_service.goal_grants.outstanding", "room", "room"),
    ),
)
def test_a_fact_that_cannot_be_read_is_named_and_no_run_is_offered(conn, monkeypatch, place, name, unread):
    def fails(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("no answer")

    _, _, task_id = _held(conn, max_usd=50)
    _parks(conn, task_id)
    monkeypatch.setattr(place, fails)
    found = _of(conn, task_id)
    assert unread in found.unread and found.own == ""
    assert not any(steps.starts(each) for each in found.names)


def test_an_outage_that_other_services_may_have_seen_is_not_taken_for_none(conn, monkeypatch):
    _, _, task_id = _held(conn)
    _ends(conn, task_id, "sandbox_broke")
    assert _of(conn, task_id).own == steps.RUN_AGAIN
    outside.install(lambda *args, **kwargs: None, _Down().read)
    found = _of(conn, task_id)
    assert (found.own, found.names) == ("", ()) and "systems" in found.unread


def test_only_stopped_tasks_are_answered_for(conn):
    _, _, running = _held(conn)
    assert stop_steps.of([store.get(conn, running)], _Events(), test_stops.NOW) == {} == stop_steps.of([], _Events())
