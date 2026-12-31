# ruff: noqa: F811 - imported fixtures
"""A live sweep pays for new evidence, never for an old answer or an unconfirmed return."""

import asyncio
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import Mock

import psycopg
import pytest

from meta_harness.health import (
    assess,
    authorization,
    decision_store,
    decisions,
    dispatch,
    filing,
    fix_feed,
    policy,
    rules,
    service,
    settings,
    store,
    verifying,
)

from .test_filing import HEALTH, Emitted, Model, Tracker, _row, named_work, offline  # noqa: F401
from .test_filing_authorization import REF, SIG, live  # noqa: F401
from .test_store import NOW, conn, migrated  # noqa: F401
from .test_verifying import SHA, Host, Tracker as IssueTracker

pytestmark = pytest.mark.db
LATER = NOW + 5 * decisions.MINUTE


@pytest.mark.parametrize("verdict", [rules.UNSURE, rules.NOT_A_BUG])
def test_changed_evidence_rechecks_once_then_waits_for_a_filing_decision(
    conn: psycopg.Connection, live: decisions.Record, verdict: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker, events, model = Tracker(), Emitted(), Model(verdict=verdict)
    assert asyncio.run(filing.file_due(tracker, events, HEALTH, model.transport(), NOW)) == []
    current = decisions.result(
        live.key,
        live.source,
        live.kind,
        live.decision,
        live,
        NOW,
        NOW + decisions.MINUTE,
        row=store.one(conn, SIG, NOW),
        signature=SIG,
        filing="ask",
        confirmed=True,
    )
    [record] = decisions.grouped({live.key: current}, {live.key: live})
    assert record.step.action == "recheck"
    decision_store.save(conn, record, {}, live, live=True)
    conn.execute("UPDATE planner.health_problem SET last_seen=%s WHERE signature=%s", (NOW, SIG))
    assert filing._due(NOW, "ask") == []
    assert asyncio.run(filing.file_due(tracker, events, HEALTH, model.transport(), NOW)) == []
    assert len(model.asked) == 1

    conn.execute("UPDATE planner.health_sighting SET count=45 WHERE signature=%s", (SIG,))
    assert asyncio.run(filing.file_due(tracker, events, HEALTH, model.transport(), NOW)) == []
    assert len(model.asked) == 2 and _row(conn)["assessment"]["week"] == 45
    assert filing._due(NOW, "ask") == []

    monkeypatch.setattr(assess, "source", lambda path: "changed")
    model.verdict = rules.BUG
    assert asyncio.run(filing.file_due(tracker, events, HEALTH, model.transport(), NOW)) == []
    assert len(model.asked) == 3 and _row(conn)["assessment"]["verdict"] == rules.BUG
    assert filing._due(NOW, "ask") == [] and tracker.created == []


@pytest.fixture
def deployed(conn: psycopg.Connection, live: decisions.Record, monkeypatch: pytest.MonkeyPatch) -> Iterator[Model]:
    model = Model()
    assert asyncio.run(filing.file_due(Tracker(), Emitted(), HEALTH, model.transport(), NOW)) == []
    assert len(model.asked) == 1
    conn.execute(
        "TRUNCATE planner.health_verification, planner.health_report, planner.health_repair_task, planner.health_start"
    )
    conn.execute(
        "UPDATE planner.health_problem SET state=%s, issue_ref=%s, fix_sha=%s, fix_task_id='t-1', "
        "fix_merged_at=%s, deploy_check='Deploy', deployed_at=%s, last_seen=%s WHERE signature=%s",
        (rules.FIX_MERGED, REF, SHA, NOW + decisions.MINUTE, NOW + 2 * decisions.MINUTE, LATER, SIG),
    )
    dispatch.attach_issue(conn, live, REF)
    dispatch.attach_task(conn, "t-1", [REF])
    clock = Mock(wraps=datetime)
    clock.now.return_value = LATER
    monkeypatch.setattr(authorization, "datetime", clock)
    ask = filing.ai.ask

    async def fake(*args: Any, **kwargs: Any) -> Any:
        kwargs["transport"] = model.transport()
        return await ask(*args, **kwargs)

    monkeypatch.setattr(filing.ai, "ask", fake)
    yield model
    conn.execute("TRUNCATE planner.health_verification, planner.health_repair_task, planner.health_start")


def _observe(
    conn: psycopg.Connection, live: decisions.Record, first: datetime, *, another: datetime | None = None
) -> decisions.Record:
    now = another or LATER
    failures = (policy.Occurrence(first, "one"), policy.Occurrence(LATER, "two"))
    if another:
        failures += (policy.Occurrence(another, "three"),)
    facts = policy.SignalEvidence(
        "defect",
        now,
        NOW - timedelta(days=7),
        now + decisions.MINUTE,
        failures=failures,
    )
    inputs = service.Inputs(
        {live.key: service.Signal(live.source, facts, SIG)}, {SIG: store.one(conn, SIG, now)}, now, True, True
    )
    with conn.transaction():
        generation = decision_store.generation(conn, lock=True)
        service.commit(conn, generation, inputs, {live.key: live}, HEALTH.lines, "ask", now)
    return decision_store.load(conn)[live.key]


@pytest.mark.parametrize("state", [rules.FIX_MERGED, rules.VERIFIED])
def test_a_confirmed_regression_gets_a_new_verdict_before_it_can_reopen_once(
    conn: psycopg.Connection, live: decisions.Record, deployed: Model, state: str
) -> None:
    verified = LATER - 2 * decisions.MINUTE if state == rules.VERIFIED else None
    conn.execute(
        "UPDATE planner.health_problem SET state=%s, verified_at=%s WHERE signature=%s", (state, verified, SIG)
    )
    current = _observe(conn, live, LATER - decisions.MINUTE)
    assert current.episode == live.episode and current.step == decisions.REGRESSION
    assert fix_feed.gate(conn, _row(conn), LATER) == "assess"
    assert filing._due(LATER, "ask") == []
    tracker, events = IssueTracker(), Emitted()
    asyncio.run(verifying.advance(tracker, events, Host(), LATER))
    saved = _row(conn)["assessment"]
    assert len(deployed.asked) == 2 and SHA in deployed.asked[-1]["prompt"]
    assert (saved["key"], saved["episode"], saved["at"]) == (live.key, str(live.episode), LATER.isoformat())
    assert tracker.moves == [] and fix_feed.gate(conn, _row(conn), LATER) == "regress"
    asyncio.run(verifying.advance(tracker, events, Host(), LATER))
    asyncio.run(verifying.advance(tracker, events, Host(), LATER))
    assert len(deployed.asked) == 2 and tracker.state == "open"
    assert len(tracker.comments) == 1 and _row(conn)["regressed_count"] == 1
    assert _row(conn)["state"] == rules.FILED and store.auto_hold(_row(conn))


def test_a_predeploy_failure_cannot_help_pay_for_a_regression_check(
    conn: psycopg.Connection, live: decisions.Record, deployed: Model
) -> None:
    current = _observe(conn, live, NOW + decisions.MINUTE)
    assert current.decision.status == "active"
    assert fix_feed.gate(conn, _row(conn), LATER) == "wait"
    tracker = IssueTracker()
    asyncio.run(verifying.advance(tracker, Emitted(), Host(), LATER))
    assert len(deployed.asked) == 1 and tracker.moves == []


def test_a_new_failure_invalidates_the_paid_call_before_it_starts_even_at_the_same_revision(
    conn: psycopg.Connection, live: decisions.Record, deployed: Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = _observe(conn, live, LATER - decisions.MINUTE)
    after = LATER + timedelta(seconds=10)
    prepare = filing.within

    def reset(*args: Any, **kwargs: Any) -> Any:
        _observe(conn, current, LATER - decisions.MINUTE, another=after)
        clock = Mock(wraps=datetime)
        clock.now.return_value = after
        monkeypatch.setattr(authorization, "datetime", clock)
        return prepare(*args, **kwargs)

    monkeypatch.setattr(filing, "within", reset)
    tracker = IssueTracker()
    asyncio.run(verifying.advance(tracker, Emitted(), Host(), LATER))
    latest = decision_store.load(conn)[live.key]
    assert latest.evaluated_at == after and latest.revision == current.revision
    assert len(deployed.asked) == 1 and _row(conn)["filing_since"] is None
    monkeypatch.setattr(filing, "within", prepare)
    asyncio.run(verifying.advance(tracker, Emitted(), Host(), after))
    assert len(deployed.asked) == 2 and tracker.moves == []
    assert fix_feed.gate(conn, _row(conn), after) == "regress"


def test_a_regression_rechecks_only_on_change_and_never_while_checks_are_off(
    conn: psycopg.Connection, live: decisions.Record, deployed: Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    _observe(conn, live, LATER - decisions.MINUTE)
    tracker = IssueTracker()
    deployed.verdict = rules.UNSURE
    asyncio.run(verifying.advance(tracker, Emitted(), Host(), LATER))
    asyncio.run(verifying.advance(tracker, Emitted(), Host(), LATER))
    assert len(deployed.asked) == 2 and _row(conn)["assessment"]["verdict"] == rules.UNSURE
    monkeypatch.setattr(assess, "source", lambda path: "changed")
    monkeypatch.setattr(settings, "current", lambda: replace(HEALTH, suggestions=False))
    asyncio.run(verifying.advance(tracker, Emitted(), Host(), LATER))
    assert len(deployed.asked) == 2 and tracker.moves == []
    monkeypatch.setattr(settings, "current", lambda: HEALTH)
    deployed.verdict = rules.BUG
    asyncio.run(verifying.advance(tracker, Emitted(), Host(), LATER))
    assert len(deployed.asked) == 3 and fix_feed.gate(conn, _row(conn), LATER) == "regress"
