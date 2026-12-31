"""Only uninterrupted comparisons on one policy count toward a switch."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from meta_harness import migrations
from meta_harness.health import continuity, decision_store, decisions, report_feed, rules, service, store, trial

pytestmark = pytest.mark.db
NOW = datetime(2026, 12, 31, tzinfo=UTC)
START = NOW - timedelta(weeks=4)
VERSION = trial.version(rules.Lines(), "ask")
READY = decision_store.Generation("legacy", NOW, NOW, True, START, trial_policy=VERSION)
FACTS = {"blocks": {}, "current": [], "proposed": []}


@pytest.fixture
def saved(conn: psycopg.Connection) -> psycopg.Connection:
    migrations.apply(conn)
    conn.execute(
        "TRUNCATE planner.health_comparison, planner.health_ask_audit, planner.health_ask_attempt, planner.health_followup"
    )
    conn.execute(
        "INSERT INTO planner.health_comparison (generation, started_at, sampled_at, complete, facts) "
        "VALUES (%s,%s,%s,true,%s)",
        (decisions.GENERATION, START, NOW, Jsonb(FACTS)),
    )
    return conn


def test_a_changed_priority_rule_starts_its_own_comparison(saved: psycopg.Connection) -> None:
    with saved.transaction(force_rollback=True):
        saved.execute("TRUNCATE planner.health_comparison")
        saved.execute("UPDATE planner.health_generation SET live='legacy', completed_at=NULL, complete_since=NULL")
        first = service.Inputs({}, {}, NOW, True, True)
        service.commit(saved, decision_store.generation(saved), first, {}, rules.Lines(), "ask", NOW)
        previous = decision_store.generation(saved)
        assert previous.trial_policy == VERSION
        later = NOW + decisions.MINUTE
        service.commit(saved, previous, replace(first, reader_at=later), {}, rules.Lines(hours=7), "ask", later)
        assert decision_store.generation(saved).complete_since == later


def test_the_rolling_floor_can_move_but_cannot_hide_a_retained_gap(saved: psycopg.Connection) -> None:
    floor = NOW - store.WEEK
    span = report_feed.Coverage(floor, NOW, NOW + decisions.STALL, True)
    with saved.transaction(force_rollback=True):
        saved.execute("UPDATE planner.health_generation SET live='legacy', complete_since=%s", (START,))
        continuity.save(saved, continuity.Sources({"worker": (floor - decisions.MINUTE, NOW - decisions.MINUTE)}))
        assert continuity.check(saved, {"worker": span}, NOW).continuous
        gap = replace(span, since=floor + timedelta.resolution)
        assert not continuity.check(saved, {"worker": gap}, NOW).continuous


def test_a_late_gap_breaks_the_trial_and_backfill_cannot_restore_the_clock(saved: psycopg.Connection) -> None:
    floor = NOW - store.WEEK
    span = report_feed.Coverage(floor, NOW, NOW + decisions.STALL, True)
    with saved.transaction(force_rollback=True):
        saved.execute("TRUNCATE planner.health_comparison")
        saved.execute(
            "UPDATE planner.health_generation SET live='legacy', completed_at=%s, complete_since=%s, trial_policy=%s",
            (NOW - decisions.MINUTE, START, VERSION),
        )
        continuity.save(saved, continuity.Sources({"worker": (floor - decisions.MINUTE, NOW - decisions.MINUTE)}))
        gap = replace(span, since=NOW - timedelta(days=2))
        late = continuity.check(saved, {"worker": gap}, NOW)
        assert not late.continuous
        inputs = service.Inputs({}, {}, NOW, True, True, source_spans=late)
        service.commit(saved, decision_store.generation(saved), inputs, {}, rules.Lines(), "ask", NOW)
        interrupted = decision_store.generation(saved)
        assert interrupted.complete_since is None

        later = NOW + decisions.MINUTE
        recovered = continuity.check(saved, {"worker": replace(span, since=later - store.WEEK)}, later)
        service.commit(saved, interrupted, replace(inputs, source_spans=recovered), {}, rules.Lines(), "ask", later)
        assert decision_store.generation(saved).complete_since == later


def test_an_old_trial_without_source_proof_cannot_continue(saved: psycopg.Connection) -> None:
    with saved.transaction(force_rollback=True):
        saved.execute(
            "UPDATE planner.health_generation SET live='legacy', complete_since=%s, trial_sources=NULL", (START,)
        )
        span = report_feed.Coverage(NOW - store.WEEK, NOW, NOW + decisions.MINUTE, True)
        assert not continuity.check(saved, {"worker": span}, NOW).continuous


def test_each_feed_must_still_cover_its_own_frontier(saved: psycopg.Connection) -> None:
    slow = NOW - 3 * decisions.MINUTE
    span = report_feed.Coverage(slow, NOW, NOW + decisions.MINUTE, True)
    with saved.transaction(force_rollback=True):
        saved.execute("UPDATE planner.health_generation SET live='legacy', complete_since=%s", (START,))
        continuity.save(saved, continuity.Sources({"tasks": (slow, slow), "console": (slow, NOW)}))
        spans = {"tasks": span, "console": replace(span, quiet_through=NOW - timedelta.resolution)}
        assert not continuity.check(saved, spans, NOW).continuous
        assert not continuity.check(saved, {"tasks": span}, NOW).continuous
        assert continuity.check(saved, {"tasks": span, "console": span}, NOW).continuous


def test_a_short_trial_or_different_filing_rule_cannot_switch(saved: psycopg.Connection) -> None:
    short = replace(READY, complete_since=START + timedelta.resolution)
    assert trial.refusal(saved, short, VERSION, NOW)
    assert trial.refusal(saved, READY, trial.version(rules.Lines(), "automatic"), NOW)


@pytest.mark.parametrize(
    "facts",
    [
        {**FACTS, "blocks": None},
        {**FACTS, "blocks": {"task": {"detected": False}}},
        {"blocks": {}},
    ],
)
def test_four_weeks_on_the_clock_cannot_hide_a_missing_read_or_block(saved: psycopg.Connection, facts: dict) -> None:
    saved.execute("UPDATE planner.health_comparison SET facts=%s", (Jsonb(facts),))
    assert "gap or missed" in trial.refusal(saved, READY, VERSION, NOW)


def test_a_gap_at_the_stall_boundary_breaks_coverage(saved: psycopg.Connection) -> None:
    assert trial._covered(saved, START, NOW)
    saved.execute("UPDATE planner.health_comparison SET sampled_at=%s", (NOW - decisions.STALL,))
    saved.execute(
        "INSERT INTO planner.health_comparison (generation, started_at, sampled_at, complete, facts) "
        "VALUES (%s,%s,%s,true,%s)",
        (decisions.GENERATION, NOW, NOW, Jsonb(FACTS)),
    )
    assert not trial._covered(saved, START, NOW)


def test_rollback_expires_at_seven_days(saved: psycopg.Connection) -> None:
    live = replace(READY, live=decisions.GENERATION, run_id=uuid4(), switched_at=NOW - timedelta(days=6))
    assert trial.refusal(saved, live, VERSION, NOW) == ""
    expired = replace(live, switched_at=NOW - timedelta(days=7))
    assert "seven days" in trial.refusal(saved, expired, VERSION, NOW)
