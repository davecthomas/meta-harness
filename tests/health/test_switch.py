"""A reviewed switch rechecks every source before it retires a single notice."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

import psycopg
import pytest

from meta_harness import errors, migrations
from meta_harness.events import store as events
from meta_harness.health import (
    cutoffs,
    decision_store,
    decisions,
    evidence,
    impact_feed,
    notice_inventory,
    policy,
    preview,
    rules,
    service,
    settings,
    switch,
)
from meta_harness.planner import filings

pytestmark = pytest.mark.db
NOW = datetime(2026, 12, 23, tzinfo=UTC)
START = NOW - policy.SignalPolicy().window
CONFIG = settings.Settings(False, "ask", "jira", "VL", "Bug", "", "test/repo", rules.Lines())


@pytest.fixture
def ready(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> Iterator[psycopg.Connection]:
    migrations.apply(conn)
    monkeypatch.setattr(settings, "snapshot", Mock(return_value=CONFIG))
    monkeypatch.setattr(cutoffs, "check", Mock(return_value=({"reports": NOW.isoformat()}, "")))
    events.sync_registry(conn)
    conn.execute(
        "TRUNCATE planner.health_problem, planner.health_decision, planner.health_transition, planner.health_notice, "
        "planner.health_comparison, planner.health_filed_receipt, planner.health_repair_issue, planner.health_switch, "
        "planner.health_followup, "
        "planner.health_repair_task, planner.health_tracker_step, planner.health_repair_review, "
        "planner.filing, planner.goal, tasks.task, events.event CASCADE"
    )
    conn.execute(
        "UPDATE planner.health_generation SET live='legacy', run_id=NULL, switched_at=NULL, completed_at=%s, "
        "delivery_ok=true, complete_since=NULL",
        (NOW,),
    )
    conn.execute(
        "INSERT INTO planner.health_problem (signature,service,level,message,kind,first_seen,last_seen,issue_ref) "
        "VALUES ('sig','planner','ERROR','private','setup',%s,%s,'VL-1')",
        (NOW, NOW),
    )
    events.append(
        conn,
        [
            events.NewEvent(
                uuid4(),
                "health_issue_filed",
                1,
                NOW - timedelta(days=10),
                "planner",
                payload={"signature": "sig", "ref": "VL-1", "by": "automatic"},
            )
        ],
    )
    signal = service.Signal(
        "planner",
        policy.SignalEvidence("setup", NOW, START, NOW + decisions.MINUTE, checked_at=NOW, passed=False),
        "sig",
        "config:repos",
    )
    monkeypatch.setattr(evidence, "gather", Mock(return_value=service.Inputs({"scope": signal}, {}, NOW, True, True)))
    try:
        yield conn
    finally:
        conn.execute(
            "UPDATE planner.health_generation SET live='legacy', run_id=NULL, switched_at=NULL, completed_at=NULL, "
            "complete_since=NULL, delivery_ok=false"
        )
        conn.execute(
            "TRUNCATE planner.health_problem, planner.health_decision, planner.health_transition, planner.health_notice, "
            "planner.health_comparison, planner.health_filed_receipt, planner.health_repair_issue, "
            "planner.health_switch, events.event CASCADE"
        )


def test_reviewed_repair_and_notice_share_an_episode_without_notifying(ready: psycopg.Connection) -> None:
    assert not ready.execute("SELECT 1 FROM planner.health_comparison").fetchall()
    plan = switch.inspect(ready, now=NOW)
    assert not plan.refusal
    run = uuid4()
    preview.prepare(ready, plan, run, plan.digest(), "pat", NOW)
    assert ready.execute("SELECT * FROM planner.health_filed_receipt").fetchall() == []
    switch.apply(ready, run, "pat", now=NOW)
    assert decision_store.generation(ready).run_id == run
    assert decision_store.generation(ready).live == decisions.GENERATION
    record = decision_store.load(ready)["scope"]
    assert ready.execute("SELECT episode,run_id FROM planner.health_filed_receipt").fetchall() == [
        (record.episode, run)
    ]
    assert ready.execute("SELECT episode FROM planner.health_repair_issue").fetchall() == [(record.episode,)]
    assert ready.execute("SELECT suppressed_by FROM planner.health_notice").fetchall() == [(run,)]
    assert not ready.execute("SELECT 1 FROM planner.health_transition WHERE pending").fetchall()


def test_a_current_block_missing_from_the_preview_stops_the_switch(
    ready: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    block = impact_feed.Block(task_id="t-missing", revision=2, attempt=1, cause="failure", blocked_at=NOW)
    monkeypatch.setattr(impact_feed, "current", Mock(return_value=[block]))
    plan = switch.inspect(ready, now=NOW)
    assert any(row["reason"] == "missing_block" for row in plan.sources["problems"])
    with pytest.raises(errors.NotNow, match="records still need review"):
        preview.prepare(ready, plan, uuid4(), plan.digest(), "pat", NOW)


def test_a_late_notice_invalidates_the_review_before_the_switch(ready: psycopg.Connection) -> None:
    plan = switch.inspect(ready, now=NOW)
    run = uuid4()
    preview.prepare(ready, plan, run, plan.digest(), "pat", NOW)
    events.append(
        ready,
        [
            events.NewEvent(
                uuid4(),
                "health_issue_filed",
                1,
                NOW - timedelta(days=11),
                "planner",
                payload={"signature": "sig", "ref": "VL-1", "by": "automatic"},
            )
        ],
    )
    with pytest.raises(errors.NotNow, match="cleanup changed"):
        switch.apply(ready, run, "pat", now=NOW)
    assert decision_store.generation(ready).run_id is None
    assert not ready.execute("SELECT 1 FROM planner.health_repair_issue").fetchall()
    assert not ready.execute("SELECT 1 FROM planner.health_filed_receipt").fetchall()


def test_a_gap_after_approval_stops_even_an_unchanged_inventory(
    ready: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = switch.inspect(ready, now=NOW)
    run = uuid4()
    preview.prepare(ready, plan, run, plan.digest(), "pat", NOW)
    monkeypatch.setattr(cutoffs, "check", Mock(return_value=({}, "Missing report")))
    with pytest.raises(errors.NotNow, match="Missing report"):
        switch.apply(ready, run, "pat", now=NOW)
    assert decision_store.generation(ready).live == "legacy"
    assert not ready.execute("SELECT 1 FROM planner.health_filed_receipt").fetchall()


def test_the_tracker_cannot_change_between_approval_and_apply(
    ready: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = switch.inspect(ready, now=NOW)
    run = uuid4()
    preview.prepare(ready, plan, run, plan.digest(), "pat", NOW)
    monkeypatch.setattr(settings, "snapshot", Mock(return_value=replace(CONFIG, project="OTHER")))
    with pytest.raises(errors.NotNow, match="cleanup changed"):
        switch.apply(ready, run, "pat", now=NOW)
    assert decision_store.generation(ready).live == "legacy"


def test_a_choice_after_review_requires_new_approval(ready: psycopg.Connection) -> None:
    plan = switch.inspect(ready, now=NOW)
    run = uuid4()
    preview.prepare(ready, plan, run, plan.digest(), "pat", NOW)
    ready.execute("UPDATE planner.health_problem SET kind_chosen='setup',kind_chosen_by='lee' WHERE signature='sig'")
    with pytest.raises(errors.NotNow, match="cleanup changed"):
        switch.apply(ready, run, "pat", now=NOW)
    assert decision_store.generation(ready).live == "legacy"
    assert ready.execute("SELECT kind_chosen_by FROM planner.health_problem").fetchone() == ("lee",)


@pytest.fixture
def day_six(ready: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> datetime:
    plan = switch.inspect(ready, now=NOW)
    run = uuid4()
    preview.prepare(ready, plan, run, plan.digest(), "pat", NOW)
    switch.apply(ready, run, "pat", now=NOW)
    later = NOW + timedelta(days=6)
    ready.execute("UPDATE planner.health_generation SET completed_at=%s", (later,))
    ready.execute("UPDATE planner.health_problem SET kind_chosen='setup',kind_chosen_by='lee' WHERE signature='sig'")
    signal = service.Signal(
        "planner",
        policy.SignalEvidence("setup", later, NOW, later + decisions.MINUTE, checked_at=later, passed=False),
        "sig",
        "config:repos",
    )
    monkeypatch.setattr(evidence, "gather", Mock(return_value=service.Inputs({"scope": signal}, {}, later, True, True)))
    return later


def test_rollback_needs_its_own_review_and_keeps_the_new_choice_and_link(
    ready: psycopg.Connection, day_six: datetime
) -> None:
    before = decision_store.load(ready)["scope"]
    plan = switch.inspect(ready, now=day_six)
    assert plan.rollback and plan.prior_run
    [ask] = [row for row in plan.sources["problems"] if row["id"].startswith("ask:")]
    assert ask["before"] == "check_health" and ask["after"] is None
    assert (plan.counts()["before"], plan.counts()["after"]) == (1, 0)
    run = uuid4()
    preview.prepare(ready, plan, run, plan.digest(), "pat", day_six)
    with pytest.raises(errors.NotNow):
        switch.apply(ready, run, "lee", now=day_six)
    switch.apply(ready, run, "pat", now=day_six)
    generation = decision_store.generation(ready)
    assert generation.live == "legacy" and generation.run_id == run != plan.prior_run
    assert decision_store.load(ready)["scope"].revision > before.revision
    assert ready.execute("SELECT kind_chosen_by FROM planner.health_problem").fetchone() == ("lee",)
    assert ready.execute("SELECT episode FROM planner.health_repair_issue").fetchall() == [(before.episode,)]
    assert ready.execute("SELECT run_id FROM planner.health_filed_receipt").fetchall() == [(plan.prior_run,)]


def test_approval_on_day_six_cannot_extend_the_rollback_deadline(ready: psycopg.Connection, day_six: datetime) -> None:
    plan = switch.inspect(ready, now=day_six)
    run = uuid4()
    preview.prepare(ready, plan, run, plan.digest(), "pat", day_six)
    deadline = NOW + timedelta(days=7)
    ready.execute("UPDATE planner.health_generation SET completed_at=%s", (deadline,))
    with pytest.raises(errors.NotNow, match="seven days"):
        switch.apply(ready, run, "pat", now=deadline)
    assert decision_store.generation(ready).run_id == plan.prior_run


def test_a_reviewed_unrelated_filing_keeps_its_ordinary_pickup_action(
    ready: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Mock(wraps=datetime)
    clock.now.return_value = NOW
    monkeypatch.setattr(switch, "datetime", clock)
    ready.execute("INSERT INTO planner.filing (key,repo,ref) VALUES ('system-health:old','test/repo','VL-2')")
    first = switch.inspect(ready, now=NOW)
    with pytest.raises(errors.NotNow):
        switch.resolve(ready, first.digest(), "issue:VL-2", "nonexistent", "pat")
    switch.resolve(ready, first.digest(), "issue:VL-2", None, "pat")
    plan = switch.inspect(ready, now=NOW)
    assert plan.digest() != first.digest()
    with pytest.raises(errors.NotNow):
        switch.resolve(ready, first.digest(), "issue:VL-2", "scope", "pat")
    run = uuid4()
    preview.prepare(ready, plan, run, plan.digest(), "pat", NOW)
    switch.apply(ready, run, "pat", now=NOW)
    assert filings._repairs(["VL-1", "VL-2"]) == {"VL-1"}


def test_failure_while_seeding_notices_rolls_back_links(
    ready: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = switch.inspect(ready, now=NOW)
    run = uuid4()
    preview.prepare(ready, plan, run, plan.digest(), "pat", NOW)
    monkeypatch.setattr(notice_inventory, "apply", Mock(side_effect=RuntimeError("interrupted")))
    with pytest.raises(RuntimeError, match="interrupted"):
        switch.apply(ready, run, "pat", now=NOW)
    assert not ready.execute("SELECT 1 FROM planner.health_repair_issue").fetchall()
    assert decision_store.generation(ready).live == "legacy"
    assert ready.execute("SELECT applied_at FROM planner.health_switch").fetchall() == [(None,)]
