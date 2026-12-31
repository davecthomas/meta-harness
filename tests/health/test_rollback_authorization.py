# ruff: noqa: F811 - imported fixtures
"""Only the live rollback choice and the owner of the filing hold may take the next step."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import psycopg
import pytest

from meta_harness.health import authorization, decisions, filing, rules, selection, settings, store
from meta_harness.trackers.base import Issue

from .test_filing import HEALTH, Emitted, Model, Tracker, _file, _row, named_work, offline  # noqa: F401
from .test_filing_authorization import AUTO, REF, SIG, live  # noqa: F401
from .test_replay_guard import reset_switch  # noqa: F401
from .test_store import NOW, conn, migrated  # noqa: F401

pytestmark = pytest.mark.db


@pytest.fixture
def rollback(conn: psycopg.Connection, live: decisions.Record) -> selection.Command:
    run = uuid4()
    conn.execute(
        "UPDATE planner.health_generation SET live='legacy', run_id=%s, switched_at=%s",
        (run, NOW - timedelta(hours=3)),
    )
    [problem] = store.locked_problems(conn, [SIG], NOW)
    return selection.Command(selection=[selection.legacy_member(run, problem)])


def test_dismissal_during_lookup_stops_the_next_read_and_check(
    conn: psycopg.Connection, rollback: selection.Command
) -> None:
    tracker, model = Tracker(), Model()

    async def dismiss(repo: str, label: str) -> list[Issue]:
        store.dismiss(conn, SIG, "good", "Already fixed.", "admin", NOW)
        return []

    tracker.list_open = AsyncMock(side_effect=dismiss)
    tracker.ensure_label = AsyncMock()
    with authorization.selected(rollback), pytest.raises(store.Refused, match="changed"):
        _file(tracker, Emitted(), model)
    tracker.list_open.assert_awaited_once()
    tracker.ensure_label.assert_not_awaited()
    assert not model.asked and not tracker.created
    assert _row(conn)["state"] == rules.DISMISSED
    assert _row(conn)["filing_since"] is None


@pytest.mark.parametrize("changed", [replace(HEALTH, suggestions=False), replace(HEALTH, project="OTHER")])
def test_changed_settings_during_the_last_lookup_stop_label_creation(
    conn: psycopg.Connection, rollback: selection.Command, monkeypatch: pytest.MonkeyPatch, changed: settings.Settings
) -> None:
    tracker, model = Tracker(), Model()

    async def lookup(repo: str, label: str) -> list[Issue]:
        if label == settings.OLD_LABEL:
            monkeypatch.setattr(settings, "current", lambda: changed)
        return []

    tracker.list_open = AsyncMock(side_effect=lookup)
    tracker.ensure_label = AsyncMock()
    with authorization.selected(rollback), pytest.raises(store.Refused, match="changed"):
        _file(tracker, Emitted(), model)
    assert tracker.list_open.await_count == 2
    tracker.ensure_label.assert_not_awaited()
    assert not model.asked and not tracker.created
    assert _row(conn)["filing_since"] is None


def test_a_replacement_hold_during_tracker_checks_stops_the_paid_check(
    conn: psycopg.Connection, rollback: selection.Command
) -> None:
    tracker, model = Tracker(), Model()
    later = NOW + filing.FILING_HOLDS + timedelta(seconds=1)

    async def choices(setting: str, scope: dict) -> list[dict]:
        conn.execute("UPDATE planner.health_problem SET filing_since=%s WHERE signature=%s", (later, SIG))
        return []

    tracker.choices = AsyncMock(side_effect=choices)
    with authorization.selected(rollback), pytest.raises(store.Refused, match="changed"):
        _file(tracker, Emitted(), model)
    tracker.choices.assert_awaited_once()
    assert not model.asked and not tracker.created
    assert _row(conn)["filing_since"] == later


def test_a_new_episode_cannot_inherit_the_same_press(conn: psycopg.Connection, rollback: selection.Command) -> None:
    with authorization.selected(rollback):
        permit = filing._claim(SIG, NOW, "admin", HEALTH)
    permit.require(conn)
    conn.execute("UPDATE planner.health_problem SET first_seen=%s WHERE signature=%s", (NOW, SIG))
    with pytest.raises(authorization.Stale):
        permit.require(conn)


def test_a_sent_issue_cannot_gain_a_label_after_another_hold(
    conn: psycopg.Connection, rollback: selection.Command
) -> None:
    tracker = Tracker()
    conn.execute(
        "UPDATE planner.health_problem SET state='filed', issue_ref=%s, auto_failed_at=%s WHERE signature=%s",
        (REF, NOW - timedelta(hours=1), SIG),
    )
    (run,) = conn.execute("SELECT run_id FROM planner.health_generation").fetchone()
    [problem] = store.locked_problems(conn, [SIG], NOW)
    with authorization.selected(selection.Command(selection=[selection.legacy_member(run, problem)])):
        permit = authorization.obtain(SIG, "send", manual=True)
    _, sent = store.send(conn, SIG, NOW)
    permit.require(conn)
    conn.execute("UPDATE planner.health_problem SET auto_failed_at=%s WHERE signature=%s", (NOW, SIG))
    with authorization.working(permit), pytest.raises(authorization.Stale):
        asyncio.run(filing.send(tracker, sent))
    assert not tracker.relabeled


def test_a_queued_automatic_filing_cannot_start_in_manual_mode(rollback: selection.Command) -> None:
    tracker, model = Tracker(), Model()
    tracker.list_open = AsyncMock(return_value=[])
    assert asyncio.run(filing.file_due(tracker, Emitted(), AUTO, model.transport(), NOW)) == []
    tracker.list_open.assert_not_awaited()
    assert not model.asked and not tracker.created


def test_automatic_filing_stops_when_the_priority_falls_during_lookup(
    conn: psycopg.Connection, rollback: selection.Command, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker, model = Tracker(), Model()
    monkeypatch.setattr(settings, "current", lambda: AUTO)

    async def lower(repo: str, label: str) -> list[Issue]:
        conn.execute("UPDATE planner.health_problem SET priority='normal' WHERE signature=%s", (SIG,))
        return []

    tracker.list_open = AsyncMock(side_effect=lower)
    assert asyncio.run(filing.file_due(tracker, Emitted(), AUTO, model.transport(), NOW)) == []
    tracker.list_open.assert_awaited_once()
    assert not model.asked and not tracker.created
    assert _row(conn)["filing_since"] is None


def test_a_late_create_keeps_its_receipt_but_cannot_move_or_assign(
    conn: psycopg.Connection, rollback: selection.Command
) -> None:
    tracker, model = Tracker(), Model()
    create = tracker.create_issue

    async def dismiss(repo: str, title: str, body: str, labels: list[str]) -> Issue:
        issue = await create(repo, title, body, labels)
        store.dismiss(conn, SIG, "good", "Already fixed.", "admin", NOW)
        return issue

    tracker.create_issue = dismiss
    with authorization.selected(rollback):
        assert _file(tracker, Emitted(), model)["ref"] == REF
    assert len(model.asked) == len(tracker.created) == 1
    assert not tracker.ready and not tracker.assigned
    assert _row(conn)["state"] == rules.DISMISSED
    assert conn.execute("SELECT ref FROM planner.health_repair_issue").fetchall() == [(REF,)]


def test_a_late_create_keeps_its_receipt_without_releasing_a_replacement_hold(
    conn: psycopg.Connection, rollback: selection.Command
) -> None:
    tracker = Tracker()
    create = tracker.create_issue
    later = NOW + filing.FILING_HOLDS + timedelta(seconds=1)

    async def replace_hold(repo: str, title: str, body: str, labels: list[str]) -> Issue:
        issue = await create(repo, title, body, labels)
        conn.execute("UPDATE planner.health_problem SET filing_since=%s WHERE signature=%s", (later, SIG))
        return issue

    tracker.create_issue = replace_hold
    with authorization.selected(rollback), pytest.raises(store.Refused, match="changed"):
        _file(tracker, Emitted(), Model())
    row = _row(conn)
    assert row["filing_since"] == later
    assert row["issue_ref"] is None
    assert conn.execute("SELECT ref FROM planner.health_repair_issue").fetchall() == [(REF,)]
    assert not tracker.ready and not tracker.assigned


def test_a_late_filing_cannot_overwrite_a_new_issue_on_the_same_hold(
    conn: psycopg.Connection, rollback: selection.Command
) -> None:
    with authorization.selected(rollback):
        permit = filing._claim(SIG, NOW, "admin", HEALTH)
    conn.execute("UPDATE planner.health_problem SET issue_ref='jira:VL-101' WHERE signature=%s", (SIG,))
    with authorization.working(permit), pytest.raises(authorization.Stale):
        filing._record(SIG, REF, "", "admin", {}, NOW, True)
    assert _row(conn)["issue_ref"] == "jira:VL-101"
