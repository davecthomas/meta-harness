# ruff: noqa: F811 - imported fixtures
"""A tracker reply may arrive after the decision changes. It never permits another step."""

import asyncio
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import psycopg
import pytest

from meta_harness.health import authorization, decision_store, decisions, dispatch, filing, selection, settings, store
from meta_harness.health import repair_inventory
from meta_harness.planner import completing, filings, issue_builder, sizing, splits
from meta_harness.trackers.base import Issue, Ready, TrackerError

from .test_decision_history import HIGH, MINUTE
from .test_filing import HEALTH, Emitted, Model, Tracker, _file, _row, _seed, named_work, offline  # noqa: F401
from .test_store import NOW, conn, migrated  # noqa: F401

pytestmark = pytest.mark.db
SIG = "sig-loud"
REF = "jira:VL-100"
AUTO = replace(HEALTH, file_issues="automatic")


@pytest.fixture
def live(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> Iterator[decisions.Record]:
    clock = Mock(wraps=datetime)
    clock.now.return_value = NOW
    monkeypatch.setattr(authorization, "datetime", clock)
    monkeypatch.setattr(dispatch, "datetime", clock)
    monkeypatch.setattr(selection, "datetime", clock)
    monkeypatch.setattr(settings, "current", lambda: HEALTH)
    conn.execute(
        "TRUNCATE planner.health_tracker_step, planner.health_repair_issue, planner.health_decision, planner.health_transition"
    )
    _seed(conn)
    first = decisions.result(
        "planner:problem",
        "planner",
        "defect",
        replace(HIGH, end=NOW),
        None,
        NOW,
        NOW + MINUTE,
        row=store.one(conn, SIG, NOW),
        signature=SIG,
        filing="ask",
        confirmed=True,
    )
    record = decisions.grouped({first.key: first}, {})[0]
    decision_store.save(conn, record, {}, None, live=True)
    conn.execute("UPDATE planner.health_generation SET live=%s, completed_at=%s", (decisions.GENERATION, NOW))
    try:
        yield record
    finally:
        conn.execute("UPDATE planner.health_generation SET live='legacy', completed_at=NULL")
        conn.execute(
            "TRUNCATE planner.health_tracker_step, planner.health_repair_issue, planner.health_decision, planner.health_transition"
        )


@pytest.fixture
def approved(conn: psycopg.Connection, live: decisions.Record) -> selection.Command:
    model = Model()
    assert asyncio.run(filing.file_due(Tracker(), Emitted(), HEALTH, model.transport(), NOW)) == []
    assert len(model.asked) == 1
    current = decisions.result(
        live.key,
        "planner",
        "defect",
        live.decision,
        live,
        NOW,
        NOW + MINUTE,
        row=store.one(conn, SIG, NOW),
        signature=SIG,
        filing="ask",
        confirmed=True,
    )
    record = decisions.grouped({live.key: current}, {live.key: live})[0]
    assert record.step.action == "file"
    decision_store.save(conn, record, {}, live, live=True)
    return selection.Command(selection=[selection.member(record)])


def test_a_selection_expires_before_the_claim_and_is_not_inherited_by_the_next_call(
    conn: psycopg.Connection, live: decisions.Record, approved: selection.Command
) -> None:
    tracker, model = Tracker(), Model()
    with authorization.selected(approved):
        decision_store.invalidate(conn, [live.key], NOW)
        with pytest.raises(store.Refused, match="changed"):
            _file(tracker, Emitted(), model)
    with pytest.raises(store.Refused, match="changed"):
        _file(tracker, Emitted(), model)
    assert tracker.created == [] and model.asked == []
    assert _row(conn)["filing_since"] is None


def test_a_later_episode_cannot_use_the_previous_verdict(
    conn: psycopg.Connection, live: decisions.Record, approved: selection.Command
) -> None:
    conn.execute("UPDATE planner.health_problem SET assessment=assessment-'episode' WHERE signature=%s", (SIG,))
    tracker, model = Tracker(), Model()
    with authorization.selected(approved), pytest.raises(store.Refused, match="changed"):
        _file(tracker, Emitted(), model)
    assert tracker.created == [] and model.asked == []


def test_a_settings_change_during_preparation_blocks_the_next_paid_step(
    monkeypatch: pytest.MonkeyPatch, approved: selection.Command
) -> None:
    async def changed(*args: Any, **kwargs: Any) -> dict[str, str]:
        monkeypatch.setattr(settings, "current", lambda: replace(HEALTH, suggestions=False))
        return {"acceptance_checks": "- Run the tests."}

    monkeypatch.setattr(completing, "complete", changed)
    size = AsyncMock()
    monkeypatch.setattr(sizing, "size_issue", size)
    tracker = Tracker()
    with authorization.selected(approved), pytest.raises(store.Refused, match="changed"):
        _file(tracker, Emitted(), Model())
    size.assert_not_awaited()
    assert tracker.created == []


def test_automatic_filing_waits_for_the_decision_after_the_check(
    conn: psycopg.Connection, live: decisions.Record, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "current", lambda: AUTO)
    model, tracker = Model(), Tracker()
    assert asyncio.run(filing.file_due(tracker, Emitted(), AUTO, model.transport(), NOW)) == []
    assert len(model.asked) == 1 and tracker.created == []
    authorized = replace(live, revision=2, step=decisions.Step("muxxy", "file", "confirmed"))
    decision_store.save(conn, authorized, {}, live, live=True)
    assert asyncio.run(filing.file_due(tracker, Emitted(), AUTO, model.transport(), NOW)) == [REF]
    assert len(model.asked) == 1 and tracker.ready == [REF] and tracker.assigned == [(REF, HEALTH.assignee)]
    assert asyncio.run(filing.file_due(tracker, Emitted(), AUTO, model.transport(), NOW)) == []
    assert len(tracker.created) == 1


def test_expiry_during_creation_keeps_the_first_split_part_without_moving_or_assigning_it(
    conn: psycopg.Connection, live: decisions.Record, approved: selection.Command, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def size_issue(issue: Issue) -> sizing.Sized:
        size = "small" if splits.is_part(issue.body) else "large"
        return sizing.parse({"size": size, "reasons": [], "missing": [], "split": []}, issue, "test:sizer", "0")

    class Expiring(Tracker):
        async def create_issue(self, repo: str, title: str, body: str, labels: list[str]) -> Issue:
            made = await super().create_issue(repo, title, body, labels)
            decision_store.invalidate(conn, [live.key], NOW)
            return made

    monkeypatch.setattr(sizing, "size_issue", size_issue)
    tracker = Expiring()
    with authorization.selected(approved), pytest.raises(store.Refused, match="changed"):
        _file(tracker, Emitted(), Model())
    assert len(tracker.created) == 1 and tracker.ready == [] and tracker.assigned == []
    assert conn.execute("SELECT ref, scoped_key, episode, revision FROM planner.health_repair_issue").fetchall() == [
        (REF, live.key, live.episode, 2)
    ]
    assert filings.filed_as(REF, filing.FILING_KEY)
    assert not dispatch.permitted(conn, REF)


def test_expiry_after_move_preserves_the_receipt_and_stops_assignment(
    conn: psycopg.Connection, live: decisions.Record, approved: selection.Command
) -> None:
    class Expiring(Tracker):
        async def make_ready(self, ref: str) -> Ready:
            answer = await super().make_ready(ref)
            decision_store.invalidate(conn, [live.key], NOW)
            return answer

    tracker = Expiring()
    with authorization.selected(approved):
        assert _file(tracker, Emitted(), Model())["ref"] == REF
    assert tracker.ready == [REF] and tracker.assigned == []
    assert conn.execute("SELECT target,state FROM planner.health_tracker_step WHERE step='move'").fetchall() == [
        (REF, "done")
    ]


def test_a_live_label_and_a_retry_event_do_not_move_an_expired_issue(
    conn: psycopg.Connection, live: decisions.Record, approved: selection.Command, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker = Tracker()
    move = AsyncMock(side_effect=TrackerError("The project refused the move."))
    monkeypatch.setattr(tracker, "make_ready", move)
    with authorization.selected(approved):
        _file(tracker, Emitted(), Model())
    assert settings.LABEL in tracker.issues[REF].labels
    events = Mock()
    events.read.return_value = {"events": [{"position": 1, "payload": {"ref": REF, "state": filings.REFUSED}}]}
    decision_store.invalidate(conn, [live.key], NOW)
    assert filings.unmoved(events) == []
    assert asyncio.run(filings.recheck(tracker, events)) == []
    with pytest.raises(authorization.Stale):
        asyncio.run(filings.move_chosen(tracker, REF))
    move.assert_awaited_once_with(REF)


def test_an_unbound_builder_cannot_pay_for_a_health_draft(live: decisions.Record) -> None:
    tracker = Tracker()
    draft = issue_builder.Draft(f"{filing.FILING_KEY}{SIG}", HEALTH.repo, "Fix", "Why")
    with pytest.raises(authorization.Stale):
        asyncio.run(issue_builder.write(draft, tracker, Emitted()))
    assert tracker.created == []


def test_a_lost_reply_is_recovered_by_mark_even_after_a_person_removes_the_label(
    conn: psycopg.Connection, approved: selection.Command
) -> None:
    class Lost(Tracker):
        async def create_issue(self, repo: str, title: str, body: str, labels: list[str]) -> Issue:
            await super().create_issue(repo, title, body, labels)
            raise TrackerError("The tracker did not answer.")

    tracker = Lost()
    with authorization.selected(approved):
        with pytest.raises(filing.FilingError):
            _file(tracker, Emitted(), Model())
        tracker.issues[REF] = replace(tracker.issues[REF], labels=[])
        assert _file(tracker, Emitted(), Model())["ref"] == REF
    assert len(tracker.created) == 1
    assert tracker.relabeled == []
    assert tracker.ready == [REF]
    assert conn.execute("SELECT state FROM planner.health_tracker_step WHERE step='create'").fetchall() == [("done",)]


@pytest.mark.parametrize("label", [settings.LABEL, settings.OLD_LABEL])
def test_a_label_without_a_filing_cannot_turn_a_retry_event_into_a_move(
    conn: psycopg.Connection, live: decisions.Record, label: str
) -> None:
    tracker = Tracker()
    tracker.issues[REF] = Issue(REF, HEALTH.repo, 100, "An unrelated issue", "", [label], "open")
    events = Mock()
    events.read.return_value = {"events": [{"position": 1, "payload": {"ref": REF, "state": filings.REFUSED}}]}
    assert asyncio.run(filings.recheck(tracker, events)) == []
    assert tracker.ready == []
    review = {"id": f"issue:{REF}", "reviewable": True, "evidence": uuid4().hex}
    repair_inventory.resolve(conn, review, None, "pat", NOW)
    try:
        assert asyncio.run(filings.recheck(tracker, events)) == []
        conn.execute(
            "UPDATE planner.health_repair_review SET applied_by=%s WHERE evidence=%s", (uuid4(), review["evidence"])
        )
        assert asyncio.run(filings.recheck(tracker, events)) == [REF]
        assert tracker.ready == [REF]
    finally:
        conn.execute("DELETE FROM planner.health_repair_review WHERE evidence=%s", (review["evidence"],))


def test_follow_retries_failed_assignment_once_without_repeating_the_move(
    conn: psycopg.Connection, approved: selection.Command, live: decisions.Record, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker = Tracker()
    assign = AsyncMock(side_effect=[TrackerError("Assignment refused."), True])
    monkeypatch.setattr(tracker, "assign", assign)
    with authorization.selected(approved):
        _file(tracker, Emitted(), Model())
    prior = decision_store.load(conn)[live.key]
    follow = replace(prior, issue=REF, revision=3, step=decisions.Step("muxxy", "follow", "existing_work"))
    decision_store.save(conn, follow, {}, prior, live=True)
    events = Mock()
    events.read.return_value = {"events": []}
    asyncio.run(filings.recheck(tracker, events))
    asyncio.run(filings.recheck(tracker, events))
    assert assign.await_count == 2
    assert tracker.ready == [REF]
    assert conn.execute("SELECT revision, state FROM planner.health_tracker_step WHERE step='assign'").fetchall() == [
        (3, "done")
    ]


def test_expiry_while_reading_the_issue_blocks_send_and_a_return_to_the_goal(
    conn: psycopg.Connection, approved: selection.Command, live: decisions.Record, monkeypatch: pytest.MonkeyPatch
) -> None:
    from meta_harness.planner import take_back

    class Expiring(Tracker):
        async def read(self, ref: str) -> Issue:
            decision_store.invalidate(conn, [live.key], NOW)
            return await super().read(ref)

    tracker = Expiring()
    with authorization.selected(approved):
        _file(tracker, Emitted(), Model())
    tracker.issues[REF] = replace(tracker.issues[REF], labels=[])
    prior = decision_store.load(conn)[live.key]
    send = replace(prior, issue=REF, revision=3, step=decisions.Step("person", "send", "new_failure_after_repair"))
    decision_store.save(conn, send, {}, prior, live=True)
    row = _row(conn)
    take = AsyncMock()
    monkeypatch.setattr(take_back, "take_back", take)
    monkeypatch.setattr(filing, "_left_out_goal", lambda goal, ref: ({"id": goal}, HEALTH.repo))
    with authorization.selected(selection.Command(selection=[selection.member(send)])):
        with authorization.working(authorization.obtain(SIG, "send", manual=True)):
            with pytest.raises(authorization.Stale):
                asyncio.run(filing.send(tracker, row))
            with pytest.raises(authorization.Stale):
                asyncio.run(filing.take_back_sent(tracker, Emitted(), {**row, "plan_left_out": {"goal_id": "g-1"}}))
    assert tracker.relabeled == []
    take.assert_not_awaited()


def test_expiry_after_the_label_change_keeps_it_but_blocks_reopening(
    conn: psycopg.Connection, live: decisions.Record, approved: selection.Command, monkeypatch: pytest.MonkeyPatch
) -> None:
    from meta_harness.health import fix_feed, verifying

    class Expiring(Tracker):
        async def remove_label(self, ref: str, label: str) -> None:
            await super().remove_label(ref, label)
            decision_store.invalidate(conn, [live.key], NOW)

    tracker = Expiring()
    with authorization.selected(approved):
        _file(tracker, Emitted(), Model())
    tracker.close(REF, "done")
    prior = decision_store.load(conn)[live.key]
    record = replace(prior, issue=REF, revision=3, step=decisions.Step("muxxy", "follow", "existing_work"))
    decision_store.save(conn, record, {}, prior, live=True)
    problem = {**_row(conn), "fix_sha": "abc", "deployed_at": NOW}
    monkeypatch.setattr(fix_feed, "gate", Mock(return_value="regress"))
    with authorization.working(authorization.Permit(SIG, "regress", record, verification=problem)):
        with pytest.raises(authorization.Stale):
            asyncio.run(verifying._reopen(tracker, problem, "The failure returned."))
    assert tracker.relabeled == [(REF, "-", settings.LABEL)]
    assert tracker.reopened == [] and tracker.comments == []
    assert conn.execute("SELECT state FROM planner.health_tracker_step WHERE step LIKE 'unlabel:%'").fetchall() == [
        ("done",)
    ]


def test_follow_retries_a_refused_send_but_preserves_a_later_label_edit(
    conn: psycopg.Connection, approved: selection.Command, live: decisions.Record, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker = Tracker()
    with authorization.selected(approved):
        _file(tracker, Emitted(), Model())
    tracker.issues[REF] = replace(tracker.issues[REF], labels=[])
    prior = decision_store.load(conn)[live.key]
    send = replace(prior, issue=REF, revision=3, step=decisions.Step("person", "send", "new_failure_after_repair"))
    decision_store.save(conn, send, {}, prior, live=True)
    with monkeypatch.context() as patch:
        patch.setattr(tracker, "add_label", AsyncMock(side_effect=TrackerError("Label refused.", retryable=False)))
        with authorization.selected(selection.Command(selection=[selection.member(send)])):
            with pytest.raises(filing.FilingError):
                asyncio.run(filing.send(tracker, _row(conn)))
    follow = replace(send, revision=4, step=decisions.Step("muxxy", "follow", "existing_work"))
    decision_store.save(conn, follow, {}, send, live=True)
    conn.execute("UPDATE planner.health_problem SET issue_read_at=NULL WHERE signature=%s", (SIG,))
    asyncio.run(filing.follow(tracker, NOW))
    assert tracker.relabeled == [(REF, "+", settings.LABEL)]
    tracker.issues[REF] = replace(tracker.issues[REF], labels=[])
    conn.execute("UPDATE planner.health_problem SET issue_read_at=NULL WHERE signature=%s", (SIG,))
    asyncio.run(filing.follow(tracker, NOW))
    assert tracker.relabeled == [(REF, "+", settings.LABEL)]
