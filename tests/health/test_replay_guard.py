# ruff: noqa: F811 - imported fixtures
"""A switch in either direction needs a later failure, not a newer evaluation of the old one."""

import asyncio
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import psycopg
import pytest

from meta_harness import errors
from meta_harness.health import (
    authorization,
    decision_store,
    decisions,
    dispatch,
    filing,
    fix_feed,
    repair_inventory,
    replay_guard,
    rules,
    selection,
    settings,
    store,
    verifying,
)
from meta_harness.health.latency import Sample
from meta_harness.planner import filings, issue_builder
from meta_harness.tasks import store as tasks
from meta_harness.trackers.base import Issue

from . import test_verifying as fixes
from .test_decision_history import NOW as START
from .test_dispatch import linked  # noqa: F401
from .test_filing import HEALTH, Emitted, Tracker, _file, _row, named_work  # noqa: F401
from .test_filing_authorization import AUTO, REF, SIG, approved, live  # noqa: F401
from .test_store import NOW, Events, conn, migrated, problem  # noqa: F401
from .test_summary import Model, _run, offline  # noqa: F401
from .test_tracker_reconciliation import Lost, merged  # noqa: F401

pytestmark = pytest.mark.db
CUTOFF = NOW - timedelta(hours=2)


@pytest.fixture(autouse=True)
def reset_switch(conn: psycopg.Connection) -> Iterator[None]:
    yield
    conn.execute("UPDATE planner.health_generation SET live='legacy', run_id=NULL, switched_at=NULL")


def _switch(conn: psycopg.Connection, live: str, cutoff: datetime = CUTOFF) -> None:
    conn.execute("UPDATE planner.health_generation SET live=%s, run_id=%s, switched_at=%s", (live, uuid4(), cutoff))


def test_the_fallback_checks_for_seven_days_without_publishing_or_losing_repairs(conn: psycopg.Connection) -> None:
    _switch(conn, decisions.GENERATION, NOW)
    store.ingest(conn, Events([problem(1, 3, SIG, mark="setup")]), now=NOW)
    conn.execute("UPDATE planner.health_problem SET issue_ref=%s WHERE signature=%s", (REF, SIG))
    check = Mock(return_value=rules.CauseCheck(False, "The permission is back."))
    changed: list[dict] = []
    store.refresh(conn, now=NOW + timedelta(days=6), check=check, changed=changed)
    assert not store._row(conn, SIG)["applies"]
    assert changed == []
    check.assert_called_once()
    store.refresh(conn, now=NOW + timedelta(days=7), check=check, changed=changed)
    check.assert_called_once()
    assert store._row(conn, SIG)["issue_ref"] == REF
    assert changed == []


@pytest.mark.parametrize("last", [None, CUTOFF - decisions.MINUTE, CUTOFF])
def test_a_replayed_high_defect_cannot_pay_for_a_check_or_summary(
    conn: psycopg.Connection, live: decisions.Record, last: datetime | None
) -> None:
    _switch(conn, decisions.GENERATION)
    item = replace(live, decision=replace(live.decision, last_failure=last))
    decision_store.save(conn, item, {}, live, live=True)
    model, tracker = Model(), Tracker()
    assert asyncio.run(filing.file_due(tracker, Emitted(), HEALTH, model.transport(), NOW)) == []
    assert _run(model) == []
    assert not model.asked and not tracker.created
    with pytest.raises(authorization.Stale):
        authorization.obtain(SIG, "assess")


def test_a_later_failure_allows_the_existing_decision_to_check_and_file(
    conn: psycopg.Connection, live: decisions.Record, monkeypatch: pytest.MonkeyPatch
) -> None:
    _switch(conn, decisions.GENERATION)
    monkeypatch.setattr(settings, "current", lambda: AUTO)
    item = replace(live, decision=replace(live.decision, last_failure=CUTOFF + decisions.MINUTE))
    decision_store.save(conn, item, {}, live, live=True)
    tracker, model = Tracker(), Model()
    assert asyncio.run(filing.file_due(tracker, Emitted(), AUTO, model.transport(), NOW)) == []
    assert len(model.asked) == 1
    ready = replace(item, step=decisions.Step("muxxy", "file"), revision=2)
    decision_store.save(conn, ready, {}, item, live=True)
    assert asyncio.run(filing.file_due(tracker, Emitted(), AUTO, model.transport(), NOW)) == [REF]


def test_only_a_current_explicit_command_can_file_without_a_later_failure(
    conn: psycopg.Connection, live: decisions.Record, approved: selection.Command
) -> None:
    _switch(conn, decisions.GENERATION)
    tracker, model = Tracker(), Model()
    with pytest.raises(errors.NotNow):
        _file(tracker, Emitted(), model)
    current = decision_store.load(conn)[live.key]
    with authorization.selected(selection.Command(selection=[selection.member(current)])):
        assert _file(tracker, Emitted(), model)["ref"] == REF
    with pytest.raises(authorization.Stale):
        filings.permit_for(REF)
    assert not model.asked


def test_provisional_traffic_alone_cannot_lift_the_hold(conn: psycopg.Connection, live: decisions.Record) -> None:
    _switch(conn, decisions.GENERATION)
    generation = decision_store.generation(conn)
    sample = Sample(10, 10, 1, frozenset(), CUTOFF, NOW, 0)
    recent = replace(live.decision, sample=sample)
    item = replace(
        live, kind="latency", decision=recent, settled=replace(recent, sample=replace(sample, last_slow=CUTOFF))
    )
    assert not replay_guard.fresh(item, generation)
    assert replay_guard.fresh(replace(item, settled=recent), generation)


def test_rollback_ignores_deploy_noise_and_the_exact_boundary_but_allows_new_failures(
    conn: psycopg.Connection, live: decisions.Record, monkeypatch: pytest.MonkeyPatch
) -> None:
    _switch(conn, "legacy")
    monkeypatch.setattr(settings, "current", lambda: AUTO)
    conn.execute(
        "INSERT INTO planner.health_deploy (deploy_id, commit, started_at) VALUES ('restart', 'abc', %s)",
        (CUTOFF + decisions.MINUTE,),
    )
    fixes._sighting(conn, CUTOFF + 2 * decisions.MINUTE, signature=SIG, position=3)
    tracker, model = Tracker(), Model()
    assert asyncio.run(filing.file_due(tracker, Emitted(), AUTO, model.transport(), NOW)) == []
    assert _row(conn)["auto_seen_at"] is None
    with pytest.raises(authorization.Stale):
        authorization.obtain(SIG, "summary")
    with pytest.raises(authorization.Stale):
        authorization.obtain(SIG, "file", manual=True)
    assert not model.asked
    store.ingest(conn, Events([problem(4, 0.5, SIG, mark="defect")]), now=NOW)
    assert asyncio.run(filing.file_due(tracker, Emitted(), AUTO, model.transport(), NOW)) == [REF]
    assert len(model.asked) == 1
    assert conn.execute("SELECT ref, episode FROM planner.health_repair_issue").fetchall() == [(REF, live.episode)]


def test_a_switch_back_to_the_same_policy_invalidates_an_outstanding_permit(
    conn: psycopg.Connection, live: decisions.Record
) -> None:
    _switch(conn, "legacy", CUTOFF - decisions.MINUTE)
    permit = authorization.obtain(SIG, "summary")
    _switch(conn, decisions.GENERATION)
    _switch(conn, "legacy")
    fixes._sighting(conn, NOW - decisions.MINUTE, signature=SIG, position=3)
    with pytest.raises(authorization.Stale):
        permit.require(conn)
    authorization.obtain(SIG, "summary").require(conn)


def test_a_passing_clock_finishes_a_pending_fix_without_a_new_failure(conn: psycopg.Connection, merged: Lost) -> None:
    _switch(conn, decisions.GENERATION)
    asyncio.run(verifying.advance(merged, Emitted(), Mock(), NOW))
    # The tracker accepted the comment but lost the reply. The next pass confirms it.
    asyncio.run(verifying.advance(merged, Emitted(), Mock(), NOW))
    assert merged.issues[REF].state == "closed" and len(merged.comments) == 1
    assert _row(conn)["state"] == rules.VERIFIED


@pytest.mark.parametrize("action", ["assess", "regress"])
def test_a_replayed_failure_cannot_pay_for_a_check_or_reopen_a_fix(
    conn: psycopg.Connection, merged: Lost, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    _switch(conn, decisions.GENERATION)
    monkeypatch.setattr(fix_feed, "gate", Mock(return_value=action))
    with pytest.raises(authorization.Stale):
        verifying._permission(_row(conn), NOW)
    assert _row(conn)["filing_since"] is None


def test_rollback_keeps_pending_verification_through_the_last_quiet_hour(
    conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "current", lambda: HEALTH)
    fixes._merged(conn, deployed_at=NOW - timedelta(hours=25))
    conn.execute("UPDATE planner.health_cursor SET read_through=%s", (NOW - timedelta(hours=2),))
    _switch(conn, "legacy")
    tracker = fixes.Tracker(state="open")
    fixes._advance(tracker, fixes.Events(), fixes.Host())
    assert not tracker.moves and not tracker.comments
    conn.execute("UPDATE planner.health_cursor SET read_through=%s", (NOW,))
    fixes._advance(tracker, fixes.Events(), fixes.Host())
    assert tracker.moves == [(fixes.REF, fixes.DONE)]
    assert fixes._row(conn)["state"] == rules.VERIFIED


def test_a_failure_before_rollback_neither_verifies_nor_reopens_the_fix(
    conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "current", lambda: HEALTH)
    fixes._merged(conn, deployed_at=NOW - timedelta(hours=25))
    fixes._sighting(conn, CUTOFF)
    conn.execute("UPDATE planner.health_cursor SET read_through=%s", (NOW,))
    _switch(conn, "legacy")
    tracker = fixes.Tracker()
    fixes._advance(tracker, fixes.Events(), fixes.Host())
    assert not tracker.moves and not tracker.comments
    assert fixes._row(conn)["state"] == rules.FIX_MERGED


@pytest.mark.parametrize("policy", [decisions.GENERATION, "legacy"])
def test_a_pending_deploy_can_be_found_without_refiling_an_old_merge(
    conn: psycopg.Connection, merged: Lost, monkeypatch: pytest.MonkeyPatch, policy: str
) -> None:
    _switch(conn, policy)
    conn.execute(
        "UPDATE planner.health_problem SET deployed_at=NULL, fix_merged_at=%s WHERE signature=%s",
        (NOW - verifying.STALE, SIG),
    )
    monkeypatch.setattr(fix_feed, "gate", Mock(return_value="legacy" if policy == "legacy" else "wait"))
    monkeypatch.setattr(verifying, "deploy", AsyncMock(return_value=verifying.Deploy(NOW, "Deploy", "")))
    asyncio.run(verifying.advance(merged, Emitted(), Mock(), NOW))
    row = _row(conn)
    assert (row["state"], row["deployed_at"]) == (rules.FIX_MERGED, NOW)
    assert not merged.reopened and not merged.comments


@pytest.mark.parametrize("change", ["rollback", "replacement"])
def test_a_deploy_lookup_cannot_update_verification_after_a_change(
    conn: psycopg.Connection, merged: Lost, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    _switch(conn, decisions.GENERATION)
    conn.execute("UPDATE planner.health_problem SET deployed_at=NULL WHERE signature=%s", (SIG,))
    monkeypatch.setattr(fix_feed, "gate", Mock(return_value="wait"))

    def changed(*args: object) -> verifying.Deploy:
        if change == "rollback":
            _switch(conn, "legacy")
        else:
            conn.execute("UPDATE planner.health_problem SET fix_sha='another' WHERE signature=%s", (SIG,))
        return verifying.Deploy(NOW, "Deploy", "")

    deploy = AsyncMock(side_effect=changed)
    monkeypatch.setattr(verifying, "deploy", deploy)
    asyncio.run(verifying.advance(merged, Emitted(), Mock(), NOW))
    deploy.assert_awaited_once()
    assert _row(conn)["deployed_at"] is None


@pytest.mark.parametrize("policy", [decisions.GENERATION, "legacy"])
def test_a_replayed_split_stays_held_at_intake_retry_and_start_but_not_an_unrelated_task(
    conn: psycopg.Connection, linked: dict, policy: str
) -> None:
    _switch(conn, policy, START - decisions.MINUTE)
    assert dispatch.live(conn)
    ref = linked["external_ref"]
    assert not dispatch.permitted(conn, ref)
    with pytest.raises(errors.NotNow):
        dispatch.guard_task([ref])
    with pytest.raises(authorization.Stale):
        filings.permit_for(ref)
    assert dispatch.check(conn, linked["id"], 0, linked["status_revision"], "claim")["state"] == "held"
    ordinary, _ = tasks.create(
        conn, "ops", tasks.NewTask(f"jira:{uuid4()}", "test/ordinary", "bug", 0, "Other", "Fix", ["Test"])
    )
    assert dispatch.check(conn, ordinary["id"], 0, ordinary["status_revision"], "claim")["state"] == "ordinary"
    assert filings.permit_for(ordinary["external_ref"]) is None


def test_a_start_claim_cannot_survive_a_switch_even_when_the_same_decision_is_eligible(
    conn: psycopg.Connection, linked: dict
) -> None:
    item = decision_store.load(conn)["scope"]
    current = replace(item, decision=replace(item.decision, last_failure=START))
    decision_store.save(conn, current, {}, item, live=True)
    _switch(conn, decisions.GENERATION, START - 2 * decisions.MINUTE)
    task, revision = linked["id"], linked["status_revision"]
    token = dispatch.check(conn, task, 0, revision, "claim")["claim"]
    _switch(conn, decisions.GENERATION, START - decisions.MINUTE)
    assert dispatch.check(conn, task, 0, revision, "consume", UUID(token))["state"] == "held"


@pytest.fixture
def send(conn: psycopg.Connection, linked: dict) -> authorization.Permit:
    _switch(conn, decisions.GENERATION, START)
    prior = decision_store.load(conn)["scope"]
    [item] = decisions.grouped({prior.key: replace(prior, step=decisions.Step("person", "send"))}, {prior.key: prior})
    decision_store.save(conn, item, {}, prior, live=True)
    conn.execute(
        "UPDATE planner.health_problem SET assessment=assessment || jsonb_build_object('generation', %s::text) "
        "WHERE signature=%s",
        (decisions.GENERATION, SIG),
    )
    with authorization.selected(selection.Command(selection=[selection.member(item)])):
        return authorization.obtain(SIG, "send", manual=True)


def test_send_can_retry_one_canceled_attempt_but_cannot_free_the_next(
    conn: psycopg.Connection, linked: dict, send: authorization.Permit
) -> None:
    task = linked["id"]
    tasks.set_status(conn, task, "canceled")
    ended = tasks.get(conn, task)
    assert dispatch.check(conn, task, 0, ended["status_revision"], "retry")["state"] == "held"
    with authorization.working(send):
        dispatch.sent_retry(ended, "jira:VL-2")
    assert dispatch.check(conn, task, 0, ended["status_revision"], "retry")["state"] == "allowed"
    conn.execute(
        "UPDATE tasks.task SET status='queued', retries=1, status_revision=status_revision+1 WHERE id=%s", (task,)
    )
    revision = tasks.get(conn, task)["status_revision"]
    assert dispatch.check(conn, task, 1, revision, "check")["state"] == "allowed"
    assert not dispatch.permitted(conn, linked["external_ref"])
    conn.execute("UPDATE tasks.task SET retries=2 WHERE id=%s", (task,))
    assert dispatch.check(conn, task, 2, revision, "claim")["state"] == "held"


def test_send_never_overrides_a_failed_repair_without_new_evidence(
    conn: psycopg.Connection, linked: dict, send: authorization.Permit
) -> None:
    task = linked["id"]
    tasks.set_status(conn, task, "running")
    tasks.set_status(conn, task, "failed")
    with authorization.working(send), pytest.raises(errors.NotNow, match="new evidence"):
        dispatch.sent_retry(tasks.get(conn, task), "jira:VL-2")
    assert conn.execute("SELECT sent_attempt FROM planner.health_repair_task WHERE task_id=%s", (task,)).fetchone() == (
        None,
    )


def test_only_an_applied_review_exempts_an_unlinked_issue(conn: psycopg.Connection, linked: dict) -> None:
    ref, task, revision = linked["external_ref"], linked["id"], linked["status_revision"]
    _switch(conn, "legacy")
    conn.execute("DELETE FROM planner.health_repair_issue WHERE ref=%s", (ref,))
    conn.execute("DELETE FROM planner.health_repair_task WHERE task_id=%s", (task,))
    conn.execute("UPDATE planner.health_problem SET fix_task_id=%s WHERE signature=%s", (task, SIG))
    row = {"id": f"issue:{ref}", "reviewable": True, "evidence": uuid4().hex}
    with conn.transaction(force_rollback=True):
        repair_inventory.resolve(conn, row, None, "admin", START)
        with pytest.raises(authorization.Stale):
            authorization.for_issue(conn, ref, health=True)
        assert dispatch.check(conn, task, 0, revision, "check")["state"] == "held"
        conn.execute(
            "UPDATE planner.health_repair_review SET applied_by=%s WHERE evidence=%s", (uuid4(), row["evidence"])
        )
        assert authorization.for_issue(conn, ref, health=True) is None
        assert dispatch.check(conn, task, 0, revision, "check")["state"] == "ordinary"


def test_a_legacy_repair_needs_a_later_sighting_and_keeps_its_holds(conn: psycopg.Connection, linked: dict) -> None:
    ref, task, revision = linked["external_ref"], linked["id"], linked["status_revision"]
    _switch(conn, "legacy", START - decisions.MINUTE)
    fixes._sighting(conn, START, signature=SIG, position=3)
    assert dispatch.permitted(conn, ref)
    permit = filings.permit_for(ref)
    assert permit is not None
    assert dispatch.check(conn, task, 0, revision, "check")["state"] == "allowed"
    conn.execute("UPDATE planner.health_problem SET auto_failed_at=%s WHERE signature=%s", (START, SIG))
    with pytest.raises(authorization.Stale):
        permit.require(conn)
    assert dispatch.check(conn, task, 0, revision, "claim")["state"] == "held"


@pytest.mark.parametrize(("priority", "verdict"), [("normal", "bug"), ("high", "unsure"), ("high", "not_a_bug")])
def test_a_later_sighting_cannot_override_rollback_priority_or_assessment(
    conn: psycopg.Connection, linked: dict, priority: str, verdict: str
) -> None:
    _switch(conn, "legacy", START - decisions.MINUTE)
    fixes._sighting(conn, START, signature=SIG, position=3)
    ref, task, revision = linked["external_ref"], linked["id"], linked["status_revision"]
    permit = filings.permit_for(ref)
    assert permit is not None
    token = dispatch.check(conn, task, 0, revision, "claim")["claim"]
    conn.execute(
        "UPDATE planner.health_problem SET priority=%s, assessment=jsonb_build_object('verdict',%s::text) "
        "WHERE signature=%s",
        (priority, verdict, SIG),
    )
    assert not dispatch.permitted(conn, ref)
    with pytest.raises(authorization.Stale):
        permit.require(conn)
    assert dispatch.check(conn, task, 0, revision, "consume", UUID(token))["state"] == "held"
    dispatch.settle(conn, UUID(token), False)
    assert dispatch.check(conn, task, 0, revision, "claim")["state"] == "held"


@pytest.mark.parametrize("field", ["generation", "key", "episode"])
def test_rollback_rejects_a_verdict_for_a_different_repair(conn: psycopg.Connection, linked: dict, field: str) -> None:
    _switch(conn, "legacy", START - decisions.MINUTE)
    fixes._sighting(conn, START, signature=SIG, position=3)
    conn.execute('UPDATE planner.health_problem SET assessment=\'{"verdict":"bug"}\' WHERE signature=%s', (SIG,))
    assert dispatch.permitted(conn, linked["external_ref"])
    conn.execute(
        "UPDATE planner.health_problem SET assessment=assessment || jsonb_build_object(%s::text,'other') "
        "WHERE signature=%s",
        (field, SIG),
    )
    assert not dispatch.permitted(conn, linked["external_ref"])


@pytest.mark.parametrize("state", ["open", "closed"])
async def test_a_rollback_filing_retry_leaves_started_and_closed_parts_alone(
    conn: psycopg.Connection, linked: dict, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    _switch(conn, "legacy", START - decisions.MINUTE)
    fixes._sighting(conn, START, signature=SIG, position=3)
    ref = linked["external_ref"]
    key = f"split:{ref}"
    filings._start(key, HEALTH.repo, "")
    filings._filed(key, ref)
    tracker = Tracker()
    tracker.issues[ref] = Issue(
        ref, HEALTH.repo, 100, "Repair", "", [settings.LABEL], state, in_progress=state == "open"
    )
    monkeypatch.setattr(issue_builder.muxxy_devs, "kept", Mock(return_value=True))
    monkeypatch.setattr(issue_builder, "_ready", AsyncMock(side_effect=AssertionError("already filed")))
    draft = issue_builder.Draft(key, HEALTH.repo, "Repair", "Fix it", split_from=ref)
    result = await issue_builder.write(draft, tracker, Emitted())
    assert result.issues[0].ref == ref
    assert tracker.ready == []
    assert tracker.created == []


def test_a_rollback_retry_leaves_an_issue_in_progress(conn: psycopg.Connection, linked: dict) -> None:
    _switch(conn, "legacy", START - decisions.MINUTE)
    fixes._sighting(conn, START, signature=SIG, position=3)
    ref = linked["external_ref"]
    assert filings.permit_for(ref) is not None
    tracker = Tracker()
    tracker.issues[ref] = Issue(ref, HEALTH.repo, 100, "Repair", "", [settings.LABEL], "open", in_progress=True)
    events = Mock()
    events.read.return_value = {"events": [{"position": 1, "payload": {"ref": ref, "state": filings.REFUSED}}]}
    assert asyncio.run(filings.recheck(tracker, events)) == []
    assert tracker.ready == []


def test_a_rollback_move_cannot_follow_a_different_episode(conn: psycopg.Connection, linked: dict) -> None:
    _switch(conn, "legacy", START - decisions.MINUTE)
    fixes._sighting(conn, START, signature=SIG, position=3)
    permit = filings.permit_for(linked["external_ref"])
    assert permit is not None
    item = decision_store.load(conn)["scope"]
    decision_store.save(conn, replace(item, episode=uuid4()), {}, item, live=False)
    with pytest.raises(authorization.Stale):
        permit.require(conn)


def test_rollback_does_not_stop_an_attempt_temporal_already_received(conn: psycopg.Connection, linked: dict) -> None:
    task, revision = linked["id"], linked["status_revision"]
    token = dispatch.check(conn, task, 0, revision, "claim")["claim"]
    assert dispatch.check(conn, task, 0, revision, "consume", UUID(token))["state"] == "sending"
    _switch(conn, "legacy", START)
    assert dispatch.check(conn, task, 0, revision, "running")["state"] == "allowed"
    dispatch.settle(conn, UUID(token), True)
    assert dispatch.check(conn, task, 0, revision, "running")["state"] == "allowed"
