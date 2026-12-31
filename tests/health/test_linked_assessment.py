# ruff: noqa: F811 - imported fixtures
"""A backfilled repair needs a new code check, not a new issue."""

import asyncio
from datetime import datetime
from unittest.mock import Mock
from uuid import uuid4

import psycopg
import pytest

from meta_harness.health import (
    assess,
    authorization,
    decision_store,
    decisions,
    dispatch,
    evidence,
    filing,
    policy,
    preview,
    rules,
    service,
    settings,
    store,
    switch,
    trial,
)
from meta_harness.planner import filings
from meta_harness.trackers.base import Issue

from .test_filing import Emitted, Model, Tracker, named_work, offline  # noqa: F401
from .test_filing_authorization import AUTO
from .test_store import conn, migrated  # noqa: F401
from .test_switch import NOW, START, ready  # noqa: F401

pytestmark = pytest.mark.db
LATER = NOW + decisions.MINUTE
REF = "VL-1"
FAILURES = (
    policy.Occurrence(NOW - decisions.MINUTE, "one", ("t-1", "t-2", "t-3")),
    policy.Occurrence(NOW, "two"),
)


def _inputs(conn: psycopg.Connection, now: datetime, failures: tuple[policy.Occurrence, ...]) -> service.Inputs:
    facts = policy.SignalEvidence("defect", now, START, now + decisions.MINUTE, failures=failures)
    signal = service.Signal("planner", facts, "sig")
    return service.Inputs({"scope": signal}, store.candidates(conn, now), now, True, True)


@pytest.fixture
def switched(ready: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> Tracker:
    ready.execute("UPDATE planner.health_problem SET kind='defect', state='filed' WHERE signature='sig'")
    asyncio.run(assess.checked(store.one(ready, "sig", NOW), {}, None, Model().transport(), NOW))
    old = store._row(ready, "sig")["assessment"]
    assert old["verdict"] == rules.BUG and not {"generation", "key", "episode"}.intersection(old)
    monkeypatch.setattr(settings, "current", lambda: AUTO)
    monkeypatch.setattr(settings, "snapshot", Mock(return_value=AUTO))
    ready.execute(
        "UPDATE planner.health_generation SET trial_policy=%s", (trial.version(AUTO.lines, filing.mode(AUTO)),)
    )
    monkeypatch.setattr(evidence, "gather", Mock(return_value=_inputs(ready, NOW, FAILURES)))
    plan = switch.inspect(ready, now=NOW)
    run = uuid4()
    preview.prepare(ready, plan, run, plan.digest(), "pat", NOW)
    switch.apply(ready, run, "pat", now=NOW)
    record = decision_store.load(ready)["scope"]
    assert record.decision.priority == rules.HIGH
    assert ready.execute("SELECT ref, episode, inventory_run FROM planner.health_repair_issue").fetchall() == [
        (REF, record.episode, run)
    ]
    clock = Mock(wraps=datetime)
    clock.now.return_value = LATER
    monkeypatch.setattr(authorization, "datetime", clock)
    monkeypatch.setattr(dispatch, "datetime", clock)
    tracker = Tracker()
    tracker.issues[REF] = Issue(REF, AUTO.repo, 1, "Update failed", "", [settings.LABEL], "open")
    return tracker


def _turn(conn: psycopg.Connection, failures: tuple[policy.Occurrence, ...], now: datetime = LATER) -> decisions.Record:
    with conn.transaction():
        generation = decision_store.generation(conn, lock=True)
        inputs = _inputs(conn, now, failures)
        service.commit(conn, generation, inputs, decision_store.load(conn), AUTO.lines, filing.mode(AUTO), now)
    return decision_store.load(conn)["scope"]


def test_only_a_later_failure_can_pay_for_a_check_before_retrying_the_same_issue(
    conn: psycopg.Connection, switched: Tracker
) -> None:
    model, events = Model(), Emitted()
    _turn(conn, FAILURES, NOW + decisions.MINUTE / 2)
    assert asyncio.run(filing.file_due(switched, events, AUTO, model.transport(), LATER)) == []
    assert not model.asked and not switched.reads
    with pytest.raises(authorization.Stale):
        filings.permit_for(REF)

    fresh = (*FAILURES, policy.Occurrence(LATER, "three"))
    record = _turn(conn, fresh)
    assert record.step.claim == "assess" and not dispatch.permitted(conn, REF)
    with pytest.raises(authorization.Stale):
        filings.permit_for(REF)
    assert asyncio.run(filing.file_due(switched, events, AUTO, model.transport(), LATER)) == []
    saved = store._row(conn, "sig")["assessment"]
    assert (saved["generation"], saved["key"], saved["episode"]) == (decisions.GENERATION, "scope", str(record.episode))
    with pytest.raises(authorization.Stale):
        filings.permit_for(REF)
    assert asyncio.run(filing.file_due(switched, events, AUTO, model.transport(), LATER)) == []
    assert _turn(conn, fresh).step.action == "follow"
    assert filings.permit_for(REF).action == "retry"
    assert asyncio.run(filing.file_due(switched, events, AUTO, model.transport(), LATER)) == []
    assert len(model.asked) == 1 and not switched.created and not switched.reopened
    assert [kind for kind, _ in events.emitted] == [assess.CHECKED]


def test_a_decision_alone_cannot_pay_for_a_linked_check_without_the_filing_claim(
    conn: psycopg.Connection, switched: Tracker
) -> None:
    _turn(conn, (*FAILURES, policy.Occurrence(LATER, "three")))
    model = Model()
    with authorization.working(authorization.obtain("sig", "assess")), pytest.raises(authorization.Stale):
        asyncio.run(assess.checked(store.one(conn, "sig", LATER), {}, None, model.transport(), LATER))
    assert not model.asked


def test_a_tracker_close_blocks_a_linked_check_without_filing_or_reopening(
    conn: psycopg.Connection, switched: Tracker
) -> None:
    _turn(conn, (*FAILURES, policy.Occurrence(LATER, "three")))
    switched.close(REF, "done")
    model = Model()
    asyncio.run(filing.file_due(switched, Emitted(), AUTO, model.transport(), LATER))
    assert switched.reads == 1 and not model.asked and not switched.created and not switched.reopened


def test_a_new_hold_blocks_a_linked_check_even_before_the_next_decision(
    conn: psycopg.Connection, switched: Tracker
) -> None:
    fresh = (*FAILURES, policy.Occurrence(LATER, "three"))
    _turn(conn, fresh)
    conn.execute("UPDATE planner.health_problem SET auto_failed_at=%s WHERE signature='sig'", (NOW,))
    model = Model()
    asyncio.run(filing.file_due(switched, Emitted(), AUTO, model.transport(), LATER))
    assert not model.asked and not switched.reads
    assert _turn(conn, fresh).step.claim == "recheck"


def test_an_inconclusive_linked_check_waits_for_material_evidence(
    conn: psycopg.Connection, switched: Tracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    fresh = (*FAILURES, policy.Occurrence(LATER, "three"))
    _turn(conn, fresh)
    model = Model(verdict=rules.UNSURE)
    asyncio.run(filing.file_due(switched, Emitted(), AUTO, model.transport(), LATER))
    assert _turn(conn, fresh).step == decisions.REASSESS
    asyncio.run(filing.file_due(switched, Emitted(), AUTO, model.transport(), LATER))
    assert len(model.asked) == 1 and not dispatch.permitted(conn, REF)
    monkeypatch.setattr(assess, "source", lambda path: "changed")
    model.verdict = rules.BUG
    asyncio.run(filing.file_due(switched, Emitted(), AUTO, model.transport(), LATER))
    assert len(model.asked) == 2 and not switched.created
    assert _turn(conn, fresh).step.action == "follow"
    assert filings.permit_for(REF).action == "retry"


def test_a_different_episode_on_the_repair_link_blocks_even_a_fresh_check(
    conn: psycopg.Connection, switched: Tracker
) -> None:
    _turn(conn, (*FAILURES, policy.Occurrence(LATER, "three")))
    conn.execute("UPDATE planner.health_repair_issue SET episode=%s", (uuid4(),))
    model = Model()
    asyncio.run(filing.file_due(switched, Emitted(), AUTO, model.transport(), LATER))
    assert not model.asked and not switched.created
    assert store._row(conn, "sig")["filing_since"] is None
