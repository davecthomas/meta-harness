# ruff: noqa: F811 - imported fixtures
"""A missing tracker reply can confirm the original step, never authorize another."""

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

import psycopg
import pytest

from meta_harness.health import (
    authorization,
    decision_store,
    decisions,
    filing,
    fix_feed,
    rules,
    selection,
    settings,
    verifying,
)
from meta_harness.planner import filings
from meta_harness.trackers.base import DONE, Issue, TrackerError

from .test_filing import Emitted, Model, Tracker, _file, _row, named_work, offline  # noqa: F401
from .test_filing_authorization import REF, SIG, approved, live  # noqa: F401
from .test_store import NOW, conn, migrated  # noqa: F401

pytestmark = pytest.mark.db


class Lost(Tracker):
    async def set_status(self, ref: str, status: str) -> str:
        assert status == DONE
        self.close(ref, "done")
        return status

    async def comment(self, ref: str, body: str) -> str:
        await super().comment(ref, body)
        raise TrackerError("The tracker did not answer.")

    async def has_comment(self, ref: str, marker: str) -> bool:
        return any(key == ref and marker in body.splitlines() for key, body in self.comments)


@pytest.fixture
def merged(
    conn: psycopg.Connection, live: decisions.Record, approved: selection.Command, monkeypatch: pytest.MonkeyPatch
) -> Lost:
    tracker = Lost()
    with authorization.selected(approved):
        _file(tracker, Emitted(), Model())
    prior = decision_store.load(conn)[live.key]
    record = replace(prior, issue=REF, revision=3, step=decisions.Step("muxxy", "follow", "existing_work"))
    decision_store.save(conn, record, {}, prior, live=True)
    conn.execute(
        "UPDATE planner.health_problem SET state=%s, fix_sha='abc', deployed_at=%s, fix_merged_at=%s WHERE signature=%s",
        (rules.FIX_MERGED, NOW, NOW, SIG),
    )
    monkeypatch.setattr(fix_feed, "gate", Mock(return_value="verify"))
    return tracker


def test_an_accepted_comment_is_found_on_the_next_pass_without_another_post(
    conn: psycopg.Connection, merged: Lost
) -> None:
    asyncio.run(verifying.advance(merged, Emitted(), Mock(), NOW))
    assert _row(conn)["state"] == rules.FIX_MERGED
    (request,) = authorization.pending()
    assert request.lookup["marker"] in merged.comments[0][1].splitlines()
    asyncio.run(verifying.advance(merged, Emitted(), Mock(), NOW))
    assert _row(conn)["state"] == rules.VERIFIED
    assert _row(conn)["verified_commented"]
    assert len(merged.comments) == 1
    assert authorization.pending() == []


def test_a_missing_or_unreadable_comment_stays_held_and_visible_until_confirmed(
    conn: psycopg.Connection, merged: Lost, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    asyncio.run(verifying.advance(merged, Emitted(), Mock(), NOW))
    conn.execute("UPDATE planner.health_tracker_step SET started_at=now()-interval '1 hour' WHERE state='pending'")
    read = AsyncMock(side_effect=[False, TrackerError("Cannot read the comments."), True])
    monkeypatch.setattr(merged, "has_comment", read)
    asyncio.run(verifying.advance(merged, Emitted(), Mock(), NOW))
    asyncio.run(verifying.advance(merged, Emitted(), Mock(), NOW))
    assert _row(conn)["state"] == rules.FIX_MERGED
    assert "cannot confirm" in _row(conn)["fix_error"]
    assert caplog.text.count("System health cannot confirm the comment request") == 1
    assert _row(conn)["fix_tries"] == 0
    assert not _row(conn)["verified_commented"]
    assert len(authorization.pending()) == 1
    asyncio.run(verifying.advance(merged, Emitted(), Mock(), NOW))
    assert _row(conn)["state"] == rules.VERIFIED
    assert not _row(conn)["fix_error"]
    assert len(merged.comments) == 1


def test_a_lost_move_is_recorded_after_expiry_but_cannot_authorize_a_comment(
    conn: psycopg.Connection, merged: Lost, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def close(ref: str, status: str) -> str:
        merged.close(ref, "done")
        raise TrackerError("The tracker did not answer.")

    monkeypatch.setattr(merged, "set_status", close)
    asyncio.run(verifying.advance(merged, Emitted(), Mock(), NOW))
    (request,) = authorization.pending()
    assert request.step.startswith(f"verification:{DONE}:")
    monkeypatch.setattr(fix_feed, "gate", Mock(return_value="wait"))
    asyncio.run(verifying.advance(merged, Emitted(), Mock(), NOW))
    assert authorization.pending() == []
    assert merged.comments == []
    assert _row(conn)["state"] == rules.FIX_MERGED


def test_a_missing_reply_cannot_undo_a_persons_label_edit(
    conn: psycopg.Connection, merged: Lost, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def removed(ref: str, label: str) -> None:
        await Tracker.remove_label(merged, ref, label)
        raise TrackerError("The tracker did not answer.")

    monkeypatch.setattr(merged, "remove_label", removed)
    monkeypatch.setattr(fix_feed, "gate", Mock(return_value="regress"))
    merged.close(REF, "done")
    asyncio.run(verifying.advance(merged, Emitted(), Mock(), NOW))
    merged.issues[REF] = replace(merged.issues[REF], labels=[settings.LABEL])
    asyncio.run(verifying.advance(merged, Emitted(), Mock(), NOW))
    assert merged.relabeled == [(REF, "-", settings.LABEL)]
    assert len(authorization.pending()) == 1
    assert merged.reopened == [] and merged.comments == []


def test_a_confirmed_unlabel_cannot_reopen_after_the_decision_changes_during_the_read(
    conn: psycopg.Connection, merged: Lost, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def removed(ref: str, label: str) -> None:
        await Tracker.remove_label(merged, ref, label)
        raise TrackerError("The tracker did not answer.")

    async def read(ref: str) -> Issue:
        monkeypatch.setattr(fix_feed, "gate", Mock(return_value="wait"))
        return await Tracker.read(merged, ref)

    monkeypatch.setattr(merged, "remove_label", removed)
    monkeypatch.setattr(fix_feed, "gate", Mock(return_value="regress"))
    merged.close(REF, "done")
    asyncio.run(verifying.advance(merged, Emitted(), Mock(), NOW))
    assert len(authorization.pending()) == 1
    monkeypatch.setattr(merged, "read", read)
    asyncio.run(verifying.advance(merged, Emitted(), Mock(), NOW))
    assert authorization.pending() == []
    assert _row(conn)["issue_labeled"] is False
    assert merged.reopened == [] and merged.comments == []


def test_a_late_lookup_cannot_clear_a_new_attempt(conn: psycopg.Connection, merged: Lost) -> None:
    asyncio.run(verifying.advance(merged, Emitted(), Mock(), NOW))
    (old,) = authorization.pending()
    conn.execute(
        "UPDATE planner.health_tracker_step SET started_at=started_at+interval '1 minute' WHERE state='pending'"
    )
    authorization.checked(old, True)
    (current,) = authorization.pending()
    assert current.started_at != old.started_at


def test_a_lost_create_is_linked_even_when_the_original_approval_expired(
    conn: psycopg.Connection, live: decisions.Record, approved: selection.Command
) -> None:
    class LostCreate(Tracker):
        async def create_issue(self, repo: str, title: str, body: str, labels: list[str]) -> Issue:
            await super().create_issue(repo, title, body, labels)
            raise TrackerError("The tracker did not answer.")

    tracker = LostCreate()
    with authorization.selected(approved), pytest.raises(filing.FilingError):
        _file(tracker, Emitted(), Model())
    decision_store.invalidate(conn, [live.key], NOW)
    asyncio.run(filing.reconcile(tracker))
    assert authorization.pending() == []
    assert filings.filed_as(REF, filing.FILING_KEY)
    assert conn.execute("SELECT revision FROM planner.health_repair_issue WHERE ref=%s", (REF,)).fetchone() == (2,)
    assert tracker.ready == [] and tracker.assigned == []
