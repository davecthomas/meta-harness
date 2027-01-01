# ruff: noqa: F811 - the conn fixture is imported from test_store
"""A paid check or summary belongs to the decision that selected it, even across a switch."""

import asyncio
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime
from typing import Any
from unittest.mock import Mock
from uuid import UUID

import psycopg
import pytest

from meta_harness import prompts
from meta_harness.events import following
from meta_harness.health import assess, authorization, decision_store, decisions, filing, policy, settings, store
from meta_harness.run_service import writing

from .test_filing import HEALTH, Emitted
from .test_store import NOW, conn, migrated  # noqa: F401
from .test_summary import Model, _row, _run, _seed, _spent, named_work, offline  # noqa: F401

pytestmark = pytest.mark.db
SIGNATURE = "sig-loud"


@pytest.fixture
def live(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> Iterator[decisions.Record]:
    _seed(conn)
    clock = Mock(wraps=datetime)
    clock.now.return_value = NOW
    monkeypatch.setattr(authorization, "datetime", clock)
    monkeypatch.setattr(settings, "current", lambda: HEALTH)
    conn.execute("TRUNCATE planner.health_decision, planner.health_transition")
    record = decisions.result(
        "planner:problem",
        "planner",
        "defect",
        policy.Decision(1, "active", "block", NOW, "high"),
        None,
        NOW,
        NOW + decisions.MINUTE,
        row=store.one(conn, SIGNATURE, NOW),
        signature=SIGNATURE,
        filing="ask",
        confirmed=True,
    )
    [record] = decisions.grouped({record.key: record}, {})
    decision_store.save(conn, record, {}, None, live=False)
    try:
        conn.execute("UPDATE planner.health_generation SET live=%s, completed_at=%s", (decisions.GENERATION, NOW))
        yield record
    finally:
        conn.execute("UPDATE planner.health_generation SET live='legacy', completed_at=NULL")


def test_a_new_episode_requires_its_own_check_and_filing_reuses_it(
    conn: psycopg.Connection, live: decisions.Record
) -> None:
    problem = store.one(conn, SIGNATURE, NOW)
    model = Model()
    conn.execute("UPDATE planner.health_generation SET live='legacy'")
    asyncio.run(assess.checked(problem, {}, None, model.transport(), NOW))
    conn.execute("UPDATE planner.health_generation SET live=%s", (decisions.GENERATION,))
    with authorization.working(authorization.obtain(SIGNATURE, "assess")):
        check, paid = asyncio.run(assess.checked(problem, {}, None, model.transport(), NOW))
    assert paid and len(model.asked) == 2
    saved = _row(conn)["assessment"]
    assert (saved["generation"], saved["key"], saved["episode"], saved["revision"], saved["action"]) == (
        decisions.GENERATION,
        live.key,
        str(live.episode),
        live.revision,
        "assess",
    )
    ready = replace(live, revision=live.revision + 1, step=decisions.Step("person", "file"))
    decision_store.save(conn, ready, {}, live, live=False)
    with authorization.working(authorization.Permit(SIGNATURE, "file", ready, HEALTH)):
        assert asyncio.run(assess.checked(problem, {}, None, model.transport(), NOW)) == (check, False)
    assert len(model.asked) == 2


def test_an_unversioned_check_never_selects_the_latest_episode(
    conn: psycopg.Connection, live: decisions.Record
) -> None:
    model = Model()
    with pytest.raises(authorization.Stale):
        asyncio.run(assess.checked(store.one(conn, SIGNATURE, NOW), {}, None, model.transport(), NOW))
    assert model.asked == []


@pytest.mark.parametrize("step", [decisions.Step("person", "assess"), decisions.Step("muxxy", "follow")])
def test_other_actions_cannot_pay_for_a_check(
    conn: psycopg.Connection, live: decisions.Record, step: decisions.Step
) -> None:
    changed = replace(live, step=step)
    decision_store.save(conn, changed, {}, live, live=False)
    model = Model()
    with (
        authorization.working(authorization.Permit(SIGNATURE, "assess", changed, HEALTH)),
        pytest.raises(authorization.Stale),
    ):
        asyncio.run(assess.checked(store.one(conn, SIGNATURE, NOW), {}, None, model.transport(), NOW))
    assert model.asked == []


def test_a_second_scope_invalidates_an_existing_claim_and_blocks_summaries(
    conn: psycopg.Connection, live: decisions.Record
) -> None:
    permit = authorization.obtain(SIGNATURE, "assess")
    decision_store.save(conn, replace(live, key="other", members=("other",)), {}, None, live=False)
    model = Model()
    with authorization.working(permit), pytest.raises(authorization.Stale):
        asyncio.run(assess.checked(store.one(conn, SIGNATURE, NOW), {}, None, model.transport(), NOW))
    assert _run(model) == []
    assert model.asked == [] and _spent(conn) == []


def test_an_unheard_event_stream_blocks_both_calls_even_with_an_earlier_claim(
    conn: psycopg.Connection, live: decisions.Record, monkeypatch: pytest.MonkeyPatch
) -> None:
    permit = authorization.obtain(SIGNATURE, "assess")
    monkeypatch.setattr(following, "hears", lambda: False)
    model = Model()
    with authorization.working(permit), pytest.raises(authorization.Stale):
        asyncio.run(assess.checked(store.one(conn, SIGNATURE, NOW), {}, None, model.transport(), NOW))
    assert _run(model) == [] and model.asked == []


def test_the_summary_keeps_its_episode_but_a_new_episode_needs_another(
    conn: psycopg.Connection, live: decisions.Record
) -> None:
    model = Model()
    assert _run(model) == [SIGNATURE]
    assert _row(conn)["summary_basis"]["episode"] == str(live.episode)
    assert _run(model) == []
    newer = replace(live, episode=UUID(int=42), revision=live.revision + 1)
    decision_store.save(conn, newer, {}, live, live=False)
    assert _run(model) == [SIGNATURE]
    assert _row(conn)["summary_basis"]["episode"] == str(newer.episode)


def test_a_revision_change_during_preparation_stops_both_calls(
    conn: psycopg.Connection, live: decisions.Record, monkeypatch: pytest.MonkeyPatch
) -> None:
    within = filing.within

    def changed(*args: Any, **kwargs: Any) -> prompts.Prompt:
        decision_store.save(conn, replace(live, revision=live.revision + 1), {}, live, live=False)
        return within(*args, **kwargs)

    model = Model()
    monkeypatch.setattr(filing, "within", changed)
    with authorization.working(authorization.obtain(SIGNATURE, "assess")), pytest.raises(authorization.Stale):
        asyncio.run(assess.checked(store.one(conn, SIGNATURE, NOW), {}, None, model.transport(), NOW))
    decision_store.save(conn, live, {}, live, live=False)
    assert _run(model) == []
    assert model.asked == [] and _spent(conn) == []


@pytest.mark.parametrize("fail", [False, True])
def test_a_switch_during_a_legacy_call_keeps_the_cost_but_not_the_answer_or_failure(
    conn: psycopg.Connection, live: decisions.Record, monkeypatch: pytest.MonkeyPatch, offline: list[str], fail: bool
) -> None:
    structured = filing.structured

    async def switch(*args: Any, **kwargs: Any) -> tuple[dict, str, str]:
        try:
            return await structured(*args, **kwargs)
        finally:
            conn.execute("UPDATE planner.health_generation SET live=%s", (decisions.GENERATION,))

    monkeypatch.setattr(filing, "structured", switch)
    model, events = Model(fail=fail), Emitted()
    conn.execute("UPDATE planner.health_generation SET live='legacy'")
    with pytest.raises(authorization.Stale):
        asyncio.run(assess.checked(store.one(conn, SIGNATURE, NOW), {}, events, model.transport(), NOW))
    assert events.emitted == []
    conn.execute("UPDATE planner.health_generation SET live='legacy'")
    assert _run(model) == []
    assert len(model.asked) == 2 and len(_spent(conn)) == 1
    assert offline == [], "no writing pass after a switch"
    row = _row(conn)
    assert row["assessment"] is None and row["check_failed_at"] is None
    assert row["summary"] is None and row["summary_failed_at"] is None


def test_a_revision_change_in_the_writing_pass_discards_the_result(
    conn: psycopg.Connection, live: decisions.Record, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def changed(texts: list[str], **kwargs: Any) -> list[None]:
        decision_store.invalidate(conn, [live.key], NOW)
        return [None] * len(texts)

    monkeypatch.setattr(writing, "check_all", changed)
    model, events = Model(), Emitted()
    with authorization.working(authorization.obtain(SIGNATURE, "assess")), pytest.raises(authorization.Stale):
        asyncio.run(assess.checked(store.one(conn, SIGNATURE, NOW), {}, events, model.transport(), NOW))
    assert events.emitted == [] and _row(conn)["assessment"] is None
    decision_store.save(conn, live, {}, live, live=False)
    assert _run(model) == []
    assert len(model.asked) == 2 and len(_spent(conn)) == 1
    assert _row(conn)["summary"] is None
