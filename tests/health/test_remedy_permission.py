# ruff: noqa: F811 - imported fixtures
"""A stopped repair cannot pay for a split or prerequisite on replay, or continue after losing permission."""

from dataclasses import replace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import psycopg
import pytest

from meta_harness.health import authorization, decision_store, decisions, repair_inventory, settings
from meta_harness.planner import (
    assignees,
    auto_split,
    first_changes,
    goal_issue,
    issue_builder,
    remedy_permission,
    split_issue,
    splits,
    store,
)
from meta_harness.supervisor import ledger
from meta_harness.tasks import store as tasks
from meta_harness.trackers.base import Issue

from .test_decision_history import MINUTE, NOW
from .test_dispatch import linked  # noqa: F401
from .test_filing import Emitted, Tracker, named_work  # noqa: F401
from .test_replay_guard import _switch, reset_switch  # noqa: F401
from .test_store import conn, migrated  # noqa: F401

pytestmark = pytest.mark.db
GOAL = {"id": "g-repair", "status": "active", "audience": "sysadmin", "watch": True, "label": settings.LABEL}
PART = {"title": "Read both formats", "what": "Read old rows.", "paths": ["src"], "checks": ["make test"]}
PARTS = [(PART["title"], "Read old rows.\n\nPaths: src\n\n## Acceptance checks\n\n- make test")]


@pytest.fixture
def stopped(conn: psycopg.Connection, linked: dict, monkeypatch: pytest.MonkeyPatch) -> dict:
    """A failed task on an earlier split part, with a new failure after it stopped."""
    task_id, ref = linked["id"], linked["external_ref"]
    conn.execute("TRUNCATE planner.health_tracker_step")
    tasks.set_status(conn, task_id, "running")
    tasks.set_status(conn, task_id, "failed")
    conn.execute("UPDATE tasks.task SET status_changed_at=%s WHERE id=%s", (NOW - MINUTE, task_id))
    prior = decision_store.load(conn)["scope"]
    fresh = replace(prior, decision=replace(prior.decision, last_failure=NOW))
    decision_store.save(conn, fresh, {}, prior, live=True)
    _switch(conn, decisions.GENERATION, NOW - 2 * MINUTE)
    link = {"ref": ref, "task_id": task_id, "state": "open", "repo": linked["repo"], "goal_id": GOAL["id"]}
    issue = Issue(ref, linked["repo"], 1, "Fix it", "", [settings.LABEL], "open")
    monkeypatch.setattr(store, "links", Mock(return_value=[link]))
    monkeypatch.setattr(store, "link", Mock(return_value=link))
    monkeypatch.setattr(store, "get", Mock(return_value=GOAL))
    monkeypatch.setattr(auto_split, "as_approved", AsyncMock(return_value=issue))
    monkeypatch.setattr(first_changes, "as_approved", AsyncMock(return_value=issue))
    monkeypatch.setattr(ledger, "write", Mock())
    monkeypatch.setattr(splits, "write", AsyncMock(return_value=({"parts": [PART]}, "test:write", "0.01")))
    monkeypatch.setattr(splits, "plain", AsyncMock(return_value=[("Read both formats", "Read old rows.", "")]))
    return {**tasks.get(conn, task_id), "status_reason": "ended ERROR (max_turns): limit", "complexity": "high"}


@pytest.mark.parametrize("policy", [decisions.GENERATION, "legacy"])
async def test_replayed_repairs_cannot_draft_or_file_split_parts(
    conn: psycopg.Connection, stopped: dict, policy: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _switch(conn, policy, NOW)
    api, tracker = Mock(), Tracker()
    api.list.return_value = [stopped]
    monkeypatch.setattr(tracker, "ensure_label", AsyncMock())
    monkeypatch.setattr(issue_builder, "checked", AsyncMock())
    monkeypatch.setattr(store, "claim_split", Mock(return_value=True))
    assert await auto_split.run(GOAL, tracker, Emitted(), api) == []
    link = store.link(conn, stopped["external_ref"])
    with pytest.raises(authorization.Stale):
        await splits.draft(await auto_split.as_approved(GOAL, link, tracker), [])
    with pytest.raises(authorization.Stale):
        await split_issue.split_issue(GOAL, link, PARTS, tracker, Emitted(), "operator", stopped["id"])
    splits.write.assert_not_awaited()
    store.claim_split.assert_not_called()
    tracker.ensure_label.assert_not_awaited()
    issue_builder.checked.assert_not_awaited()
    ledger.write.assert_not_called()
    api.set_status.assert_not_called()


async def test_an_eligible_issue_alone_cannot_retry_a_failed_task(conn: psycopg.Connection, stopped: dict) -> None:
    conn.execute("UPDATE tasks.task SET status_changed_at=%s WHERE id=%s", (NOW, stopped["id"]))
    api = Mock()
    api.list.return_value = [stopped]
    assert await auto_split.run(GOAL, Tracker(), Emitted(), api) == []
    splits.write.assert_not_awaited()
    ledger.write.assert_not_called()


async def test_a_switch_during_the_split_model_call_stops_the_writing_pass(
    conn: psycopg.Connection, stopped: dict
) -> None:
    def switch(*_: object, **__: object) -> tuple:
        _switch(conn, decisions.GENERATION, NOW)
        return splits.write.return_value

    api = Mock()
    api.list.return_value = [stopped]
    splits.write.side_effect = switch
    assert await auto_split.run(GOAL, Tracker(), Emitted(), api) == []
    splits.write.assert_awaited_once()
    splits.plain.assert_not_awaited()
    api.set_status.assert_not_called()
    ledger.write.assert_not_called()


async def test_a_changed_attempt_cannot_use_the_draft_even_if_the_issue_is_still_eligible(
    conn: psycopg.Connection, stopped: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    def retry(*_: object) -> list:
        conn.execute("UPDATE tasks.task SET retries=retries+1 WHERE id=%s", (stopped["id"],))
        return splits.plain.return_value

    api = Mock()
    api.list.return_value = [stopped]
    splits.plain.side_effect = retry
    monkeypatch.setattr(auto_split, "split_issue", AsyncMock())
    assert await auto_split.run(GOAL, Tracker(), Emitted(), api) == []
    splits.plain.assert_awaited_once()
    auto_split.split_issue.assert_not_awaited()
    ledger.write.assert_not_called()


async def test_a_switch_while_ensuring_the_label_releases_the_claim_without_writing(
    conn: psycopg.Connection, stopped: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker = Tracker()
    link = store.link(conn, stopped["external_ref"])
    tracker.issues[link["ref"]] = await auto_split.as_approved(GOAL, link, tracker)
    monkeypatch.setattr(tracker, "ensure_label", AsyncMock(side_effect=lambda *_: _switch(conn, "legacy", NOW)))
    monkeypatch.setattr(store, "claim_split", Mock(return_value=True))
    monkeypatch.setattr(split_issue, "record", Mock())
    monkeypatch.setattr(issue_builder, "checked", AsyncMock())
    with pytest.raises(authorization.Stale):
        await split_issue.split_issue(GOAL, link, PARTS, tracker, Emitted(), "operator", stopped["id"])
    tracker.ensure_label.assert_awaited_once()
    issue_builder.checked.assert_not_awaited()
    assert split_issue.record.call_args.args[3] == []


async def test_a_nested_builder_rechecks_the_stopped_attempt_after_pickup_lookup(
    conn: psycopg.Connection, stopped: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref = stopped["external_ref"]
    draft = issue_builder.Draft("part", stopped["repo"], "Split", "Part", goal=GOAL, split_from=ref)
    tracker = Tracker()

    def changed(*args: object) -> None:
        conn.execute("UPDATE tasks.task SET retries=retries+1 WHERE id=%s", (stopped["id"],))

    monkeypatch.setattr(issue_builder.ready, "chosen", AsyncMock(side_effect=changed))
    monkeypatch.setattr(issue_builder, "_write", AsyncMock())
    async with remedy_permission.remedy(ref, GOAL, stopped["id"], stopped):
        with pytest.raises(authorization.Stale):
            await issue_builder.write(draft, tracker, Emitted())
    issue_builder.ready.chosen.assert_awaited_once()
    issue_builder._write.assert_not_awaited()


async def test_a_task_change_during_account_lookup_prevents_assignment(
    conn: psycopg.Connection, stopped: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    def changed(*args: object) -> assignees.Who:
        conn.execute("UPDATE tasks.task SET retries=retries+1 WHERE id=%s", (stopped["id"],))
        return assignees.Who("pat")

    ref = stopped["external_ref"]
    tracker = AsyncMock()
    monkeypatch.setattr(assignees, "person_for", AsyncMock(side_effect=changed))
    async with remedy_permission.remedy(ref, GOAL, stopped["id"], stopped):
        with pytest.raises(authorization.Stale):
            await assignees.assign_new(GOAL, tracker, ref, Emitted())
    tracker.assign.assert_not_awaited()


@pytest.mark.parametrize(("step", "writes"), [("checked", 0), ("write", 1)])
async def test_a_switch_during_the_last_part_cannot_leave_an_empty_claim_or_announce_the_split(
    conn: psycopg.Connection, stopped: dict, monkeypatch: pytest.MonkeyPatch, step: str, writes: int
) -> None:
    tracker = Tracker()
    link = store.link(conn, stopped["external_ref"])
    tracker.issues[link["ref"]] = await auto_split.as_approved(GOAL, link, tracker)
    monkeypatch.setattr(store, "claim_split", Mock(return_value=True))
    monkeypatch.setattr(split_issue, "record", Mock())
    monkeypatch.setattr(issue_builder, "checked", AsyncMock(return_value=PARTS[0][1]))
    monkeypatch.setattr(issue_builder, "write", AsyncMock())
    getattr(issue_builder, step).side_effect = lambda *_: _switch(conn, "legacy", NOW)
    with pytest.raises(authorization.Stale):
        await split_issue.split_issue(GOAL, link, PARTS, tracker, Emitted(), "operator", stopped["id"])
    assert issue_builder.write.await_count == writes
    assert split_issue.record.call_args.args[3] == []
    assert not tracker.comments


@pytest.fixture
def prerequisite(stopped: dict, monkeypatch: pytest.MonkeyPatch) -> Mock:
    api = Mock()
    api.list.return_value = [{**stopped, "reason_kind": "needs_work", "reason_facts": {"change": "read old rows"}}]
    monkeypatch.setattr(first_changes.goal_issue, "file", AsyncMock(return_value="jira:VL-3"))
    monkeypatch.setattr(store, "add_plan_wait", Mock())
    return api


async def test_a_replayed_prerequisite_never_asks_the_model(conn: psycopg.Connection, prerequisite: Mock) -> None:
    _switch(conn, decisions.GENERATION, NOW)
    assert await first_changes.look(GOAL, Tracker(), Emitted(), prerequisite) == []
    splits.write.assert_not_awaited()
    prerequisite.set_waits_on.assert_not_called()
    ledger.write.assert_not_called()


async def test_a_switch_after_drafting_a_prerequisite_prevents_filing_and_changing_waits(
    conn: psycopg.Connection, prerequisite: Mock
) -> None:
    def rollback(*_: object) -> list:
        _switch(conn, "legacy", NOW)
        return splits.plain.return_value

    splits.write.return_value = (PART, "test:write", "0.01")
    splits.plain.side_effect = rollback
    assert await first_changes.look(GOAL, Tracker(), Emitted(), prerequisite) == []
    splits.plain.assert_awaited_once()
    first_changes.goal_issue.file.assert_not_awaited()
    store.add_plan_wait.assert_not_called()
    prerequisite.set_waits_on.assert_not_called()
    ledger.write.assert_not_called()


async def test_a_live_repair_can_file_its_prerequisite_and_wait_for_it(prerequisite: Mock) -> None:
    splits.write.return_value = (PART, "test:write", "0.01")
    assert await first_changes.look(GOAL, Tracker(), Emitted(), prerequisite) == ["jira:VL-3"]
    first_changes.goal_issue.file.assert_awaited_once()
    assert (
        first_changes.goal_issue.file.await_args.kwargs["prerequisite_for"]
        == prerequisite.list.return_value[0]["external_ref"]
    )
    store.add_plan_wait.assert_called_once()
    prerequisite.set_waits_on.assert_called_once()
    assert authorization.active() is None


async def test_an_applied_unrelated_review_keeps_the_issue_splittable(
    conn: psycopg.Connection, stopped: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref = stopped["external_ref"]
    conn.execute("DELETE FROM planner.health_repair_issue WHERE ref=%s", (ref,))
    conn.execute("DELETE FROM planner.health_repair_task WHERE task_id=%s", (stopped["id"],))
    row = {"id": f"issue:{ref}", "reviewable": True, "evidence": uuid4().hex}
    repair_inventory.resolve(conn, row, None, "admin", NOW)
    api = Mock()
    api.list.return_value = [stopped]
    monkeypatch.setattr(auto_split, "split_issue", AsyncMock(return_value=["jira:VL-3"]))
    assert await auto_split.run(GOAL, Tracker(), Emitted(), api) == []
    splits.write.assert_not_awaited()
    conn.execute("UPDATE planner.health_repair_review SET applied_by=%s WHERE evidence=%s", (uuid4(), row["evidence"]))
    assert await auto_split.run(GOAL, Tracker(), Emitted(), api) == [ref]
    splits.write.assert_awaited_once()
    api.set_status.assert_called_once()


async def test_a_prerequisite_keeps_the_review_of_its_own_issue_only(
    conn: psycopg.Connection, stopped: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref = stopped["external_ref"]
    conn.execute("DELETE FROM planner.health_repair_issue WHERE ref=%s", (ref,))
    conn.execute("DELETE FROM planner.health_repair_task WHERE task_id=%s", (stopped["id"],))
    row = {"id": f"issue:{ref}", "reviewable": True, "evidence": uuid4().hex}
    repair_inventory.resolve(conn, row, None, "admin", NOW)
    conn.execute("UPDATE planner.health_repair_review SET applied_by=%s WHERE evidence=%s", (uuid4(), row["evidence"]))
    tracker = Tracker()
    monkeypatch.setattr(tracker, "ensure_label", AsyncMock())
    monkeypatch.setattr(issue_builder.ready, "chosen", AsyncMock())
    monkeypatch.setattr(issue_builder, "_write", AsyncMock(return_value=Mock(issues=[Mock(ref="jira:VL-3")])))
    args = (GOAL, tracker, Emitted(), stopped["repo"], "first", "Fix it", "First", "planner")
    async with remedy_permission.remedy(ref, GOAL, stopped["id"], stopped):
        assert await goal_issue.file(*args, prerequisite_for=ref) == "jira:VL-3"
        with pytest.raises(authorization.Stale):
            await goal_issue.file(*args, prerequisite_for="jira:other")
    issue_builder._write.assert_awaited_once()
    tracker.ensure_label.assert_awaited_once()
