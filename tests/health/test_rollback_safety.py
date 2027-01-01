# ruff: noqa: F811 - imported fixtures
"""A rollback can change requests for help, but cannot hide a confirmed block."""

from datetime import datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

import psycopg
import pytest

from meta_harness import errors
from meta_harness.events import following
from meta_harness.health import (
    brief,
    decision_store,
    decisions,
    delivery,
    evidence,
    impact_feed,
    policy,
    presentation,
    preview,
    rules,
    service,
    switch,
)
from meta_harness.planner import actions

from .test_switch import day_six, ready  # noqa: F401
from .test_switch import NOW

pytestmark = pytest.mark.db


def _inputs(now: datetime, tasks: tuple[str, ...]) -> service.Inputs:
    setup = policy.SignalEvidence("setup", now, now, now + decisions.MINUTE, checked_at=now, passed=False)
    impact = policy.SignalEvidence(
        "impact", now, now, now + decisions.MINUTE, blocked=tasks, checked_at=now, passed=not tasks
    )
    signals = {
        "scope": service.Signal("planner", setup, "sig", "config:repos"),
        "worker:fault": service.Signal(impact_feed.SOURCE, impact),
    }
    return service.Inputs(signals, {}, now, True, True)


def _rollback(conn: psycopg.Connection, now: datetime) -> preview.Preview:
    plan = switch.inspect(conn, now=now)
    assert plan.rollback
    run = uuid4()
    preview.prepare(conn, plan, run, plan.digest(), "pat", now)
    switch.apply(conn, run, "pat", now=now)
    assert decision_store.generation(conn).rolled_back
    return plan


def _commit(conn: psycopg.Connection, inputs: service.Inputs, now: datetime) -> None:
    with conn.transaction():
        generation = decision_store.generation(conn, lock=True)
        service.commit(conn, generation, inputs, decision_store.load(conn), rules.Lines(), "automatic", now)


def test_the_initial_comparison_cannot_publish_even_a_critical_decision(ready: psycopg.Connection) -> None:
    _commit(ready, _inputs(NOW, ("t-a", "t-b", "t-c")), NOW)
    assert decision_store.load(ready)["worker:fault"].decision.priority == "critical"
    assert not ready.execute("SELECT FROM planner.health_transition WHERE pending").fetchall()
    assert not ready.execute("SELECT FROM planner.health_notice").fetchall()
    assert not any(row.get("safety_only") for row in presentation.listed(ready, now=NOW))


def test_task_only_block_survives_in_preview_page_and_brief(
    ready: psycopg.Connection, day_six: datetime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(evidence, "gather", Mock(return_value=_inputs(day_six, ("t-a",))))
    clock = Mock(wraps=datetime)
    clock.now.return_value = day_six
    monkeypatch.setattr(presentation, "datetime", clock)
    plan = _rollback(ready, day_six)
    [block] = [row for row in plan.sources["problems"] if row["id"] == "decision:worker:fault"]
    assert block["tasks"] == ["t-a"] and block["safety"] == "high" and not block["blocked"]
    assert plan.counts()["after"] == 0
    found, _ = presentation.page(ready)
    [card] = [row for row in found if row.get("safety_only")]
    assert card["priority"] == "high" and card["applies"]
    assert card["tasks"] == card["blocked"] == ["t-a"]
    assert not card["attention"] and card["buttons"] == card["selection"] == []
    assert actions.for_health(found, "off") == []
    assert brief.read(ready)["lines"][0]["service"] == impact_feed.SOURCE
    assert delivery.notices(ready, "pat", day_six) == []
    monkeypatch.setattr(following, "hears", lambda: False)
    assert brief.read(ready)["incomplete"]
    [stale] = [row for row in presentation.listed(ready, now=clock.now.return_value) if row.get("safety_only")]
    assert stale["freshness"] == "unknown" and stale["priority"] is None


def test_a_missing_owner_block_refuses_rollback(
    ready: psycopg.Connection, day_six: datetime, monkeypatch: pytest.MonkeyPatch
) -> None:
    block = impact_feed.Block(task_id="t-missing", revision=2, attempt=1, cause="failure", blocked_at=day_six)
    monkeypatch.setattr(impact_feed, "current", Mock(return_value=[block]))
    plan = switch.inspect(ready, now=day_six)
    [missing] = [row for row in plan.sources["problems"] if row["blocked"]]
    assert missing["key"] == "unlinked:t-missing" and missing["reason"] == "missing_block"
    with pytest.raises(errors.NotNow, match="records still need review"):
        preview.prepare(ready, plan, uuid4(), plan.digest(), "pat", day_six)


def test_new_rollback_escalation_notifies_once_and_release_refreshes_readers(
    ready: psycopg.Connection, day_six: datetime
) -> None:
    _rollback(ready, day_six)
    now = day_six + timedelta(seconds=5)
    _commit(ready, _inputs(now, ("t-a", "t-b", "t-c")), now)
    [notice] = delivery.notices(ready, "pat", now)
    assert notice["title"] == "System health: critical problem"
    events = Mock()
    events.append.return_value = [1]
    delivery.publish(events)
    [change] = events.append.call_args.args[0]
    assert change["payload"]["reason"] == "blocked"
    now += timedelta(seconds=5)
    _commit(ready, _inputs(now, ("t-a", "t-b", "t-d")), now)
    assert delivery.notices(ready, "pat", now) == [notice]
    delivery.publish(events)
    now += timedelta(seconds=5)
    _commit(ready, _inputs(now, ()), now)
    assert delivery.notices(ready, "pat", now) == []
    assert not any(row.get("safety_only") for row in presentation.listed(ready, now=now))
    delivery.publish(events)
    assert events.append.call_count == 3
    [release] = events.append.call_args.args[0]
    assert release["payload"]["state"] == "expired"
    assert ready.execute("SELECT action FROM planner.health_notice WHERE suppressed_by IS NULL").fetchall() == [
        ("safety",)
    ]


def test_rollback_safety_card_does_not_replace_legacy_asks(ready: psycopg.Connection, day_six: datetime) -> None:
    _rollback(ready, day_six)
    ready.execute(
        "INSERT INTO planner.health_problem (signature,service,level,message,kind,priority,first_seen,last_seen) "
        "VALUES ('other','planner','ERROR','other','defect','high',%s,%s)",
        (day_six, day_six),
    )
    _commit(ready, _inputs(day_six, ("t-a",)), day_six)
    rows = presentation.listed(ready, now=day_six)
    [ask] = actions.for_health(rows, "off")
    assert ask["signature"] == "health:high" and ask["title"] == "1 high-priority problem in System health"


def test_a_new_critical_permission_block_only_sends_the_safety_alert(
    ready: psycopg.Connection, day_six: datetime
) -> None:
    _rollback(ready, day_six)
    setup = policy.SignalEvidence(
        "setup",
        day_six,
        day_six,
        day_six + decisions.MINUTE,
        checked_at=day_six,
        passed=False,
        blocked=("t-a", "t-b", "t-c"),
    )
    signal = service.Signal("planner", setup, "sig", "config:repos")
    _commit(ready, service.Inputs({"scope": signal}, {}, day_six, True, True), day_six)
    assert decision_store.load(ready)["scope"].step.action == "settings"
    assert ready.execute("SELECT action FROM planner.health_notice WHERE peak='critical'").fetchall() == [("safety",)]
    [notice] = delivery.notices(ready, "pat", day_six)
    assert notice["title"] == "System health: critical problem"
