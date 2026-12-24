"""A run that was started again counts all it spent: each of its grants on its own, and the run as their sum.

A run whose failure was on Muxxy's side is taken up again under its run id. Its grant is revoked by then, so it gets
another, which counts from $0. The gateway here is test_run_cost.py's stand-in: no real gateway is called.
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from temporalio.exceptions import ApplicationError

from meta_harness import db, remote
from meta_harness.run_service import activities, fake_gateway

from .test_run_cost import (  # noqa: F401 - gateway, no_store and store are fixtures
    Gateway,
    Harness,
    _cleanup,
    _issued,
    _kept,
    _recorded,
    _run_id,
    _started,
    gateway,
    no_store,
    store,
)


async def _spent(gateway: Gateway, run_id: str, usd: str) -> str | None:  # noqa: F811 - the fixture's value
    """One go of the run: it gets a grant, spends on it, and its grant is revoked. Returns what the run spent."""
    await _issued(gateway, run_id)
    gateway.spend(run_id, usd)
    return await activities._revoke_grant("[test]", run_id)


def _grants(run_id: str) -> list[Decimal | None]:
    """What each of the run's grants spent, as the store has it, the earliest first."""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT spent_usd FROM run_service.run_grant WHERE run_id = %s ORDER BY expires_at", (run_id,)
        ).fetchall()
    return [spent for (spent,) in rows]


def _worker_restarts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(activities, "_COSTS_HERE", {})


@pytest.mark.db
async def test_two_grants_of_one_run_add_up(gateway, store):  # noqa: F811
    run_id = _run_id()
    assert Decimal(await _spent(gateway, run_id, "4.00")) == 4

    # The next one spent less than the first, whose cost it must neither replace nor hide behind.
    assert Decimal(await _spent(gateway, run_id, "0.75")) == Decimal("4.75")

    assert _grants(run_id) == [Decimal("4.00"), Decimal("0.75")]
    assert _kept(run_id) == Decimal("4.75"), "every reader of run_cost reads the sum"
    assert Decimal(await _cleanup(run_id)) == Decimal("4.75")


@pytest.mark.db
async def test_a_grant_that_many_answers_tell_of_counts_once_as_the_most_that_one_said(gateway, store):  # noqa: F811
    run_id = _run_id()
    await _issued(gateway, run_id)
    gateway.spend(run_id, "1.00")
    gateway.silent = {"DELETE"}
    assert Decimal(await activities._revoke_grant("[test]", run_id)) == 1
    gateway.spend(run_id, "1.50")
    assert Decimal(await activities._revoke_grant("[test]", run_id)) == Decimal("2.50")
    await _issued(gateway, run_id)
    ends = activities._expiry(gateway.grants[run_id])

    await activities._keep_cost("[test]", run_id, ends, Decimal("2.00"))
    await activities._keep_cost("[test]", run_id, ends, None)
    assert _grants(run_id) == [Decimal("2.50")], "neither lowers what the store has"
    assert activities._COSTS_HERE[run_id] == {ends: Decimal("2.50")}, "nor what this worker has"
    gateway.silent = set()

    assert Decimal(await _cleanup(run_id)) == Decimal("2.50")
    assert _grants(run_id) == [Decimal("2.50")]


@pytest.mark.db
async def test_a_second_grant_whose_revoke_lost_its_reply_still_adds_up(gateway, store):  # noqa: F811
    run_id = _run_id()
    await _spent(gateway, run_id, "4.00")
    gateway.lose_next_reply = True

    assert Decimal(await _spent(gateway, run_id, "0.75")) == Decimal("4.75")
    assert _grants(run_id) == [Decimal("4.00"), Decimal("0.75")]


@pytest.mark.db
async def test_a_revoke_after_a_failed_read_counts_for_the_runs_latest_grant(  # noqa: F811
    gateway,  # noqa: F811
    store,  # noqa: F811
    monkeypatch,
):
    run_id = _run_id()
    await _spent(gateway, run_id, "4.00")
    await _issued(gateway, run_id)
    gateway.spend(run_id, "0.75")
    # Only the store knows the grants, and only the DELETE says what the latest one spent.
    _worker_restarts(monkeypatch)
    gateway.silent = {"GET"}

    assert Decimal(await activities._revoke_grant("[test]", run_id)) == Decimal("4.75")
    assert _grants(run_id) == [Decimal("4.00"), Decimal("0.75")]


@pytest.mark.db
async def test_a_run_with_a_grant_whose_cost_nobody_knows_has_an_unknown_cost(gateway, store, caplog):  # noqa: F811
    run_id = _run_id()
    await _spent(gateway, run_id, "4.00")
    await _issued(gateway, run_id)
    gateway.spend(run_id, "0.75")
    gateway.down = True

    with caplog.at_level(logging.ERROR):
        assert await _cleanup(run_id) is None, "the $4.00 it is known to have spent is not all of it"
    assert any(run_id in r.getMessage() and "whole spend limit" in r.getMessage() for r in caplog.records)
    assert _kept(run_id) is None

    gateway.down = False
    assert Decimal(await _cleanup(run_id)) == Decimal("4.75"), "the next answer says it"
    assert _kept(run_id) == Decimal("4.75")


@pytest.mark.db
async def test_a_cost_from_before_grants_were_kept_counts_as_one_earlier_grant(gateway, store):  # noqa: F811
    run_id = _run_id()
    with db.connect() as conn:
        conn.execute("INSERT INTO run_service.run_cost (run_id, spent_usd) VALUES (%s, 4.00)", (run_id,))
    assert Decimal(await _cleanup(run_id)) == 4, "with no other grant, it is what the run spent"

    assert Decimal(await _spent(gateway, run_id, "0.75")) == Decimal("4.75")

    assert Decimal(gateway.asked[-1]["spend_limit_usd"]) == 1
    assert _grants(run_id) == [Decimal("4.00"), Decimal("0.75")]
    assert _kept(run_id) == Decimal("4.75")


@pytest.mark.db
async def test_each_next_grant_gets_what_the_ones_before_it_left(gateway, store, monkeypatch):  # noqa: F811
    run_id = _run_id()
    await _spent(gateway, run_id, "2.40")
    _worker_restarts(monkeypatch)
    await _spent(gateway, run_id, "1.10")
    await _issued(gateway, run_id)

    assert [Decimal(asked["spend_limit_usd"]) for asked in gateway.asked] == [
        Decimal("5.00"),
        Decimal("2.60"),
        Decimal("1.50"),
    ]


@pytest.mark.db
async def test_a_grant_that_is_still_live_is_asked_for_with_the_limit_it_has(gateway, store):  # noqa: F811
    run_id = _run_id()
    await _spent(gateway, run_id, "4.00")
    await _issued(gateway, run_id)
    gateway.spend(run_id, "0.75")

    # The run's activity is tried again. Any other limit would be refused with a 409, which ends the run.
    await _issued(gateway, run_id)

    assert [Decimal(asked["spend_limit_usd"]) for asked in gateway.asked] == [5, 1, 1]
    assert len(_grants(run_id)) == 2, "it is the same grant"
    assert _kept(run_id) is None, "the run goes on spending on it, so what it said so far is not its cost"
    assert Decimal(await activities._revoke_grant("[test]", run_id)) == Decimal("4.75")


@pytest.mark.db
async def test_a_gateway_that_cannot_say_whether_the_grant_is_live_is_asked_again(gateway, store):  # noqa: F811
    run_id = _run_id()
    await _issued(gateway, run_id)
    gateway.silent = {"GET"}

    with pytest.raises(ApplicationError) as failure:
        await _issued(gateway, run_id)

    assert not failure.value.non_retryable and failure.value.type == "GatewayUnavailable"
    assert len(gateway.asked) == 1, "a limit that is only guessed could be refused for good"


@pytest.mark.db
async def test_a_next_grant_that_is_refused_leaves_the_cost_of_the_one_before(gateway, store):  # noqa: F811
    run_id = _run_id()
    await _spent(gateway, run_id, "4.00")
    gateway.refuse = 422

    with pytest.raises(ApplicationError):
        await _issued(gateway, run_id)

    assert Decimal(await activities._revoke_grant("[test]", run_id)) == 4
    assert _grants(run_id) == [Decimal("4.00")]


@pytest.mark.db
async def test_a_run_with_nothing_left_of_its_limit_ends_on_its_spend_limit(gateway, store, monkeypatch):  # noqa: F811
    run_id = _run_id()
    harness = Harness(monkeypatch, run_id)
    with pytest.raises(ApplicationError):
        await harness.follow(attempt=3)
    gateway.spend(run_id, "5.00")
    await _cleanup(run_id)

    async def started(*args: object, **fields: object) -> bool:
        raise AssertionError("the run was started with nothing left to spend")

    monkeypatch.setattr(activities, "_start_or_reattach", started)
    result = await harness.follow()

    assert (result.status, result.end_reason) == ("ERROR", "spend_limit")
    assert "nothing left of its $5.00 spend limit" in (result.error or "")
    assert Decimal(result.grant_spent_usd) == 5
    assert len(gateway.asked) == 1 and run_id not in gateway.grants
    with db.connect() as conn:
        kept = conn.execute(
            "SELECT turns, earlier_turns, stopped_at IS NOT NULL FROM run_service.run_cost WHERE run_id = %s", (run_id,)
        ).fetchone()
    assert kept == (0, 2, True), "the turns of its earlier go still count"


@pytest.mark.db
async def test_a_run_whose_earlier_grant_ended_with_an_unknown_cost_gets_no_other(gateway, store):  # noqa: F811
    run_id = _run_id()
    await _issued(gateway, run_id)
    # It expired while the gateway could not be asked. It may have spent all of the limit.
    del gateway.grants[run_id]

    again = await activities._issue_grant("[test]", _started(run_id), "run-task-test")

    assert again is None and len(gateway.asked) == 1


@pytest.mark.db
async def test_a_run_that_ended_in_its_sandbox_is_read_though_nothing_is_left_of_its_limit(  # noqa: F811
    gateway,  # noqa: F811
    store,  # noqa: F811
    monkeypatch,
):
    """Its worker stopped after it revoked the grant and before it returned the result."""
    run_id = _run_id()
    await _spent(gateway, run_id, "5.00")
    harness = Harness(monkeypatch, run_id)
    harness.then = "finished"

    async def lease(*args: object, **fields: object) -> SimpleNamespace:
        return SimpleNamespace(created=False, url="http://box")

    async def reattached(*args: object, **fields: object) -> bool:
        return True

    monkeypatch.setattr(activities, "_lease", lease)
    monkeypatch.setattr(activities, "_start_or_reattach", reattached)
    result = await harness.follow({"last_event_id": 0, "started": True})

    assert (result.status, result.end_reason, result.turns) == ("FINISHED", "completed", 2)
    assert Decimal(result.grant_spent_usd) == 5 and len(gateway.asked) == 1


@pytest.mark.parametrize(
    ("refusal", "known"),
    [(None, True), (remote.Refused("harness", "GET /usage", 404, "no run"), False)],
)
async def test_a_sandbox_that_is_still_there_says_whether_it_has_the_run(monkeypatch, refusal, known):
    async def get(path: str, params: dict[str, str]) -> dict:
        assert (path, params) == ("/usage", {"run_id": "t-1:run-1"})
        if refusal is not None:
            raise refusal
        return {}

    @asynccontextmanager
    async def client(box: object) -> AsyncIterator[SimpleNamespace]:
        yield SimpleNamespace(get=get)

    monkeypatch.setattr(activities.harness_client, "client", client)

    assert await activities._has_run(SimpleNamespace(url="http://box"), "t-1:run-1") is known


async def test_with_no_store_the_workers_own_copy_adds_the_grants_up(gateway, no_store):  # noqa: F811
    run_id = _run_id()
    assert Decimal(await _spent(gateway, run_id, "4.00")) == 4
    assert Decimal(await _spent(gateway, run_id, "0.75")) == Decimal("4.75")

    assert Decimal(gateway.asked[-1]["spend_limit_usd"]) == 1
    await _issued(gateway, run_id)
    gateway.down = True
    assert await _cleanup(run_id) is None, "nobody knows what the third one spent"


@pytest.mark.db
async def test_a_store_that_goes_down_as_the_run_goes_on_loses_no_earlier_grant(  # noqa: F811
    gateway,  # noqa: F811
    store,  # noqa: F811
    monkeypatch,
):
    run_id = _run_id()
    await _spent(gateway, run_id, "4.00")
    # Another worker takes the run up, so only the store tells it of the first grant.
    _worker_restarts(monkeypatch)
    await _issued(gateway, run_id)
    gateway.spend(run_id, "0.75")

    def refused(*args: object, **fields: object) -> None:
        raise OSError("connection refused")

    monkeypatch.setattr(db, "session", refused)

    assert Decimal(await activities._revoke_grant("[test]", run_id)) == Decimal("4.75")


def test_the_fake_gateways_next_grant_starts_from_zero_and_expires_later():
    grants = fake_gateway.Grants()
    body = {"run_id": "r-1", "engine": "claude", "model": "m", "spend_limit_usd": "5.00", "ttl_seconds": 60}
    first = grants.issue(body)[1]
    grants.charge(grants.grants["r-1"])
    again = grants.issue(body)[1]
    grants.revoke("r-1")
    following = grants.issue(body)[1]

    assert (again["created"], again["expires_at"]) == (False, first["expires_at"])
    assert Decimal(again["spent_usd"]) > 0
    assert (following["created"], following["spent_usd"]) == (True, "0")
    assert datetime.fromisoformat(following["expires_at"]) > datetime.fromisoformat(first["expires_at"])
    assert datetime.fromisoformat(first["expires_at"]) > datetime.now(UTC)
