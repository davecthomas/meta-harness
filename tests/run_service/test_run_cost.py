# Created by the meta-harness in run t-412211533eb4:run-1 on harness:pi-careful/claude:claude-opus-5-5.

"""A run's recorded cost is what its grant spent, however the run ends.

Once the HTTP Gateway revokes a grant, it answers $0 for it. So the first answer that says what a run spent is
kept in the run service's store (run_cost), and a later revoke reads it back. The gateway here is a stand-in
behind the real retrying transport: no real gateway is called.
"""

import asyncio
import json
import logging
import os
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
from psycopg.rows import dict_row
from temporalio import activity
from temporalio.activity import _Definition
from temporalio.client import WorkflowFailureError, WorkflowHistory
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment
from temporalio.worker import Worker

from meta_harness import db, migrations, outside, remote
from meta_harness.run_service import activities, guidance, run_grants, sandbox, task_activities, workflows
from meta_harness.run_service.shared import (
    Attempt,
    AttemptRecord,
    Candidate,
    CleanupResult,
    HarnessRequest,
    HarnessResult,
    RouteRequest,
    RouteResult,
    RunTaskInput,
    TaskSpec,
    TaskStatusRequest,
)
from meta_harness.run_service.workflows import RunTask

from . import test_review_loop, test_workflow
from .test_replay import HISTORIES, _public, _task_activities
from .test_review_loop import env  # noqa: F401 - env is a fixture

CANDIDATE = Candidate(
    label="harness:pi-lean/claude:sonnet",
    profile_name="pi-lean",
    engine="claude",
    model="sonnet",
    profile={"name": "pi-lean", "tools": ["read"], "max_turns": 10, "max_minutes": 30, "image": "x"},
)


class Gateway:
    """The HTTP Gateway's run grants, in memory. A revoked grant is gone, and revoking it again answers $0."""

    def __init__(self) -> None:
        self.grants: dict[str, dict] = {}
        self.down = False
        # The next DELETE is acted on, and its reply is lost on the way back.
        self.lose_next_reply = False
        self.deletes = 0
        # A status the gateway refuses each grant request with, and makes no grant.
        self.refuse: int | None = None
        # Each grant request's body, in order.
        self.asked: list[dict] = []

    def spend(self, run_id: str, usd: str) -> None:
        self.grants[run_id]["spent_usd"] = str(Decimal(self.grants[run_id]["spent_usd"]) + Decimal(usd))

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("no gateway", request=request)
        if request.method == "POST" and self.refuse is not None:
            return httpx.Response(self.refuse, json={"detail": "the grant request is refused"})
        if request.method == "POST":
            body = json.loads(request.content)
            self.asked.append(body)
            grant = self.grants.setdefault(
                body["run_id"], {"run_id": body["run_id"], "spent_usd": "0", "spend_limit_usd": body["spend_limit_usd"]}
            )
            return httpx.Response(
                200,
                json={
                    **grant,
                    "created": True,
                    "grant_key": "k",
                    "engine": body["engine"],
                    "model": body["model"],
                    "expires_at": "later",
                },
            )
        run_id = request.url.path.rsplit("/", 1)[1]
        if request.method == "GET":
            grant = self.grants.get(run_id)
            return httpx.Response(200, json=grant) if grant else httpx.Response(404, json={"detail": "no grant"})
        self.deletes += 1
        grant = self.grants.pop(run_id, None)
        if self.lose_next_reply:
            self.lose_next_reply = False
            raise httpx.ReadError("the reply was lost", request=request)
        spent = grant["spent_usd"] if grant else "0"
        return httpx.Response(200, json={"run_id": run_id, "revoked": grant is not None, "spent_usd": spent})


class EventService:
    """The event service that a cleanup counts a run's turns in. read: how it answers a read. sent: whether this
    worker's events have all reached it. asked: what was asked of it, in order, with the seconds each had."""

    def __init__(self, read: Callable[..., dict] = lambda *place, **filters: {"events": []}, sent: bool = True) -> None:
        self.read, self.sent = read, sent
        self.asked: list[tuple[str, float]] = []

    def emit(self, *said: object, **fields: object) -> None:
        """An event the run service sends as it goes. No test here reads one."""

    def flush(self, timeout: float = 10.0) -> bool:
        self.asked.append(("flush", timeout))
        return self.sent

    @contextmanager
    def reading_within(self, seconds: float) -> Iterator[Callable[..., dict]]:
        self.asked.append(("read", seconds))
        yield self.read


@pytest.fixture
def gateway(monkeypatch):
    """The HTTP Gateway, with a sandbox that is removed at once and an event service that has no events."""
    fake = Gateway()
    _event_service(monkeypatch)

    def client() -> remote.Remote:
        return remote.connect("gateway", "http://gateway", transport=httpx.MockTransport(fake.handle))

    monkeypatch.setattr(run_grants, "_client", client)

    async def released(tag: str, run_id: str, ref: str) -> str:
        return ""

    monkeypatch.setattr(activities, "_release", released)
    return fake


@pytest.fixture
def store():
    try:
        with db.connect() as conn:
            migrations.apply(conn)
    except Exception as err:  # noqa: BLE001 - no Postgres: these tests skip
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


def _run_id() -> str:
    return f"run-task-{uuid.uuid4().hex[:8]}:run-1"


async def _issued(gateway: Gateway, run_id: str, limit: str = "5.00") -> None:
    request = HarnessRequest(run_id=run_id, prompt="p", candidate=CANDIDATE, spend_limit_usd=limit)
    await activities._issue_grant("[test]", request, "run-task-test")
    assert run_id in gateway.grants


async def _cleaned(run_id: str) -> CleanupResult:
    """Cleans up the run in the time the workflow gives a cleanup."""
    cleanup = ActivityEnvironment()
    cleanup.info = replace(cleanup.info, start_to_close_timeout=workflows.CLEANUP_TIMEOUT)
    return await cleanup.run(activities.cleanup_run, run_id)


async def _cleanup(run_id: str) -> str | None:
    return (await _cleaned(run_id)).grant_spent_usd


def _kept(run_id: str) -> Decimal | None:
    with db.connect() as conn:
        row = conn.execute("SELECT spent_usd FROM run_service.run_cost WHERE run_id = %s", (run_id,)).fetchone()
    return row[0] if row else None


@pytest.mark.db
async def test_a_run_that_fails_with_no_retry_after_spending_records_what_it_spent(gateway, store):
    run_id = _run_id()
    await _issued(gateway, run_id)
    gateway.spend(run_id, "2.40")

    # run_harness revokes the grant before it raises the failure, and the workflow's cleanup_run revokes again.
    await activities._revoke_grant("[test]", run_id)
    spent = await _cleanup(run_id)

    assert Decimal(spent) == Decimal("2.40")
    assert _kept(run_id) == Decimal("2.40")


@pytest.mark.db
async def test_a_revoke_whose_first_reply_is_lost_records_what_the_run_spent(gateway, store):
    run_id = _run_id()
    await _issued(gateway, run_id)
    gateway.spend(run_id, "1.75")
    gateway.lose_next_reply = True

    spent = await activities._revoke_grant("[test]", run_id)

    assert gateway.deletes == 2, "the retrying client sent the DELETE again and was told $0"
    assert Decimal(spent) == Decimal("1.75")
    assert Decimal(await _cleanup(run_id)) == Decimal("1.75")


@pytest.mark.db
async def test_a_run_whose_cost_cannot_be_learned_returns_none_and_the_log_names_it(gateway, store, caplog):
    run_id = _run_id()
    await _issued(gateway, run_id)
    gateway.spend(run_id, "3.00")
    gateway.down = True

    with caplog.at_level(logging.ERROR):
        spent = await _cleanup(run_id)

    assert spent is None, "a grant no one learned the cost of is never counted as $0"
    assert any(run_id in r.getMessage() and "whole spend limit" in r.getMessage() for r in caplog.records)


@pytest.mark.db
async def test_a_second_revoke_that_answers_zero_does_not_lower_the_cost(gateway, store):
    run_id = _run_id()
    await _issued(gateway, run_id)
    gateway.spend(run_id, "4.10")
    assert Decimal(await activities._revoke_grant("[test]", run_id)) == Decimal("4.10")

    # A grant issued again under the same run id, and revoked having spent nothing, answers revoked $0.
    await _issued(gateway, run_id)
    again = await activities._revoke_grant("[test]", run_id)

    assert Decimal(again) == Decimal("4.10")
    assert _kept(run_id) == Decimal("4.10")


@pytest.mark.db
async def test_a_run_that_spent_nothing_records_zero(gateway, store):
    run_id = _run_id()
    await _issued(gateway, run_id)

    assert Decimal(await activities._revoke_grant("[test]", run_id)) == 0
    assert Decimal(await _cleanup(run_id)) == 0


@pytest.mark.db
async def test_a_run_that_never_had_a_grant_records_zero(gateway, store):
    # A run whose clone failed: cleanup_run finds no grant written down and none on the gateway.
    assert Decimal(await _cleanup(_run_id())) == 0


async def _refused(gateway: Gateway, run_id: str, status: int) -> str | None:
    """A grant request the gateway refuses, then the revoke run_harness makes before it raises the failure.
    Returns what that revoke answered."""
    gateway.refuse = status
    request = HarnessRequest(run_id=run_id, prompt="p", candidate=CANDIDATE, spend_limit_usd="5.00")
    with pytest.raises(ApplicationError) as refused:
        await activities._issue_grant("[test]", request, "run-task-test")
    assert refused.value.non_retryable and refused.value.type == "HarnessConfigError"
    assert run_id not in gateway.grants
    return await activities._revoke_grant("[test]", run_id)


@pytest.mark.db
@pytest.mark.parametrize("status", [400, 401, 409, 422])
async def test_a_refused_grant_records_zero_and_clears_its_mark(gateway, store, status):
    run_id = _run_id()
    assert await _refused(gateway, run_id, status) == "0"

    assert Decimal(await _cleanup(run_id)) == 0, "a run the gateway gave no grant spent nothing"
    with db.connect() as conn:
        row = conn.execute("SELECT 1 FROM run_service.run_cost WHERE run_id = %s", (run_id,)).fetchone()
    assert row is None


@pytest.mark.db
@pytest.mark.parametrize("status", [409, 424])
async def test_a_refused_grant_after_a_live_one_still_counts_what_that_one_spent(gateway, store, status):
    run_id = _run_id()
    await _issued(gateway, run_id)
    gateway.spend(run_id, "1.20")
    gateway.refuse = status
    request = HarnessRequest(run_id=run_id, prompt="p", candidate=CANDIDATE, spend_limit_usd="5.00")

    with pytest.raises(ApplicationError):
        await activities._issue_grant("[test]", request, "run-task-test")

    assert Decimal(await _cleanup(run_id)) == Decimal("1.20")


@pytest.fixture
def no_store(monkeypatch):
    def refused(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(db, "session", refused)


async def test_with_no_store_a_run_this_worker_forgot_returns_none_and_never_zero(
    gateway, no_store, monkeypatch, caplog
):
    run_id = _run_id()
    await _issued(gateway, run_id)
    gateway.spend(run_id, "3.00")
    # run_harness revoked the grant, so the gateway now answers $0 for it. Then a deploy restarted the worker,
    # and its copy of the cost went with it.
    await activities._revoke_grant("[test]", run_id)
    monkeypatch.setattr(activities, "_COSTS_HERE", {})

    with caplog.at_level(logging.WARNING):
        spent = await _cleanup(run_id)

    assert spent is None, "a run that spent $3.00 is never counted as $0"
    assert any(run_id in r.getMessage() and "whole spend limit" in r.getMessage() for r in caplog.records)
    assert not any("counts $0" in r.getMessage() for r in caplog.records)


async def test_with_no_store_a_run_with_no_grant_on_the_gateway_returns_none(gateway, no_store):
    # Only the store says a run never had a grant: the gateway answers the same for one revoked before.
    assert await _cleanup(_run_id()) is None


async def test_with_no_store_a_failed_run_records_what_it_spent(gateway, no_store):
    run_id = _run_id()
    await _issued(gateway, run_id)
    gateway.spend(run_id, "2.40")

    await activities._revoke_grant("[test]", run_id)

    assert Decimal(await _cleanup(run_id)) == Decimal("2.40"), "this worker kept the cost the first revoke learned"


async def test_with_no_store_a_run_whose_cost_is_unknown_returns_none(gateway, no_store):
    run_id = _run_id()
    await _issued(gateway, run_id)
    gateway.down = True

    assert await _cleanup(run_id) is None


async def test_with_no_store_a_refused_grant_returns_none(gateway, no_store):
    # With no store, an earlier attempt's grant for the run could have been revoked unseen.
    run_id = _run_id()
    assert await _refused(gateway, run_id, 422) is None

    assert await _cleanup(run_id) is None


@pytest.mark.db
async def test_a_refused_grant_counts_nothing_against_the_task(env, gateway, store, caplog):  # noqa: F811
    # The real grant request, revoke and cleanup_run, against a gateway that refuses the grant.
    gateway.refuse = 422
    script = test_workflow.Script(ends={})
    base = script.activities()

    @activity.defn(name="run_harness")
    async def run_harness(request: HarnessRequest) -> None:
        try:
            await activities._issue_grant("[test]", request, activity.info().workflow_id)
        except ApplicationError as err:
            await activities._revoke_grant("[test]", request.run_id)
            raise err

    replaced = {"run_harness", "cleanup_run"}
    workers = [a for a in base if _Definition.from_callable(a).name not in replaced]
    with caplog.at_level(logging.ERROR), pytest.raises(WorkflowFailureError) as failure:
        async with Worker(
            env.client,
            task_queue=test_workflow.QUEUE,
            workflows=[RunTask],
            activities=[*workers, run_harness, activities.cleanup_run],
        ):
            await env.client.execute_workflow(
                RunTask.run,
                RunTaskInput(task="Fix the bug.", spend_limit_usd="5.00"),
                id=f"run-task-test-{uuid.uuid4().hex[:8]}",
                task_queue=test_workflow.QUEUE,
            )

    attempts = failure.value.cause.details[0]
    assert [(a["decision"], a["spent_usd"]) for a in attempts] == [("final", "0")]
    assert not any("whole spend limit" in r.getMessage() for r in caplog.records)


async def test_a_run_whose_cost_is_unknown_counts_its_whole_spend_limit(env, caplog):  # noqa: F811 - the fixture
    first, second = test_workflow.TIERS["standard"]
    script = test_workflow.Script(ends={second.label: ("FINISHED", "completed")}, service_lost={first.label})
    script.cleanup_cost = None

    with caplog.at_level(logging.ERROR), pytest.raises(WorkflowFailureError) as failure:
        await test_workflow._run(env, script, spend="5.00")

    attempts = failure.value.cause.details[0]
    assert [(a["run_id"].rsplit(":", 1)[1], a["spent_usd"]) for a in attempts] == [("run-1", "5.00")]
    assert "spent its $5.00 spend limit" in str(failure.value.cause)
    assert any(":run-1" in r.getMessage() and "whole spend limit $5.00" in r.getMessage() for r in caplog.records), (
        "the error names the run"
    )


async def _canceled(
    env,  # noqa: F811 - the fixture
    record_fails: int = 0,
    cleanup_fails: bool = False,
    workflow_id: str = "",
    **as_it_ends: object,
) -> tuple[list[AttemptRecord], list[str], test_review_loop.Script, WorkflowHistory]:
    """Starts a task whose run goes on until it is canceled, and cancels it. record_fails: how many times
    record_attempt fails before it stores the record, as while the database is down. cleanup_fails: cleanup_run
    fails each time it is tried. as_it_ends: how the run ends when it ends on its own as the cancel comes (Script).
    Returns the attempts recorded, the steps in order, the script and the history."""
    script = test_review_loop.Script(cancel_runs=True, cleanup_cost="2.50", cleanup_turns=4, **as_it_ends)
    recorded: list[AttemptRecord] = []
    steps: list[str] = []
    tries = 0
    base = [*script.activities(), *_task_activities(True, "g-1")]

    @activity.defn(name="record_attempt")
    async def record_attempt(record: AttemptRecord) -> None:
        nonlocal tries
        tries += 1
        if tries <= record_fails:
            raise ApplicationError("the database cannot be reached", type="OperationalError")
        recorded.append(record)
        steps.append("recorded")

    @activity.defn(name="set_task_status")
    async def set_task_status(request: TaskStatusRequest) -> str:
        steps.append(request.status)
        return request.status

    @activity.defn(name="cleanup_run")
    async def cleanup_run(run_id: str) -> CleanupResult:
        raise ApplicationError("the run's sandbox could not be removed", type="SandboxError")

    replaced = {"record_attempt", "set_task_status", *({"cleanup_run"} if cleanup_fails else set())}
    workers = [a for a in base if _Definition.from_callable(a).name not in replaced] + [record_attempt, set_task_status]
    if cleanup_fails:
        workers.append(cleanup_run)
    async with Worker(
        env.client,
        task_queue=test_review_loop.QUEUE,
        workflows=[RunTask],
        activities=workers,
        max_heartbeat_throttle_interval=timedelta(milliseconds=50),
    ):
        handle = await env.client.start_workflow(
            RunTask.run,
            RunTaskInput(task="", repo="", task_id="t-cancel"),
            id=workflow_id or f"run-task-cancel-{uuid.uuid4().hex[:8]}",
            task_queue=test_review_loop.QUEUE,
        )
        await asyncio.wait_for(script.started.wait(), timeout=30)
        await handle.cancel()
        with pytest.raises(WorkflowFailureError):
            await handle.result()
        history = await handle.fetch_history()
    return recorded, steps, script, history


async def test_a_canceled_run_records_what_it_spent_for_its_task_and_goal(env):  # noqa: F811 - the fixture
    recorded, steps, _, _ = await _canceled(env)

    assert [(r.task_id, r.attempt.attempt, r.attempt.spent_usd, r.attempt.decision) for r in recorded] == [
        ("t-cancel", 1, "2.50", "final")
    ]
    assert recorded[0].attempt.run_id.endswith(":run-1") and recorded[0].attempt.tier == "standard"
    assert recorded[0].turns == 4, "it has no result to say its turns, so its cleanup does"
    assert recorded[0].ended_on == "", "only the cancel ended it"
    assert steps == ["running", "recorded", "canceled"], "the run is counted before the task is marked canceled"


async def test_a_canceled_runs_record_waits_out_a_long_outage_and_keeps_its_cost(env):  # noqa: F811 - the fixture
    # More failures than the ten tries a record once had: the record is late, and its cost is still counted.
    recorded, steps, _, _ = await _canceled(env, record_fails=12)

    assert [(r.attempt.attempt, r.attempt.spent_usd) for r in recorded] == [(1, "2.50")]
    assert steps == ["running", "recorded", "canceled"]


async def test_a_canceled_run_whose_cleanup_fails_counts_its_whole_spend_limit(env, caplog):  # noqa: F811
    path = HISTORIES / "patched-canceled-cleanup-cost.json"
    with caplog.at_level(logging.ERROR):
        recorded, steps, script, history = await _canceled(
            env, cleanup_fails=True, workflow_id="run-task-patched-canceled-cleanup-cost"
        )

    limit = script.runs[0].spend_limit_usd
    assert [(r.attempt.attempt, r.attempt.spent_usd, r.turns) for r in recorded] == [(1, limit, None)]
    assert steps == ["running", "recorded", "canceled"]
    assert any(":run-1" in r.getMessage() and "whole spend limit" in r.getMessage() for r in caplog.records)
    if os.environ.get("MH_RECORD_HISTORIES") and not path.exists():
        path.write_text(_public(history.to_json()))


@pytest.mark.parametrize(("cleanup_fails", "spent"), [(False, "2.50"), (True, "1.00")])
async def test_a_cancel_that_meets_a_finished_run_counts_what_its_result_says(
    env,  # noqa: F811 - the fixture
    cleanup_fails: bool,
    spent: str,
):
    """The run finished as its task was canceled, so the workflow holds its result: its turns, and what it cost. A
    cleanup that fails does not make a run whose cost is known count its whole spend limit."""
    recorded, steps, _, _ = await _canceled(env, cleanup_fails=cleanup_fails, cancel_finishes=True)

    assert [(r.attempt.spent_usd, r.turns, r.ended_on) for r in recorded] == [(spent, 3, "completed")]
    assert steps == ["running", "recorded", "canceled"]


async def test_a_cancel_that_meets_a_run_that_failed_says_what_it_failed_on(env):  # noqa: F811 - the fixture
    """What an outage ended is no run that its task's cancel cut short, though both stop as the cancel comes."""
    recorded, _, _, _ = await _canceled(env, cancel_ends_as="HarnessUnavailable")

    assert [(r.attempt.spent_usd, r.turns, r.ended_on) for r in recorded] == [("2.50", 4, "HarnessUnavailable")]


async def test_a_runs_record_waits_out_a_long_outage_and_the_task_goes_on(env):  # noqa: F811 - the fixture
    script = test_review_loop.Script(verdicts=[test_review_loop.CLEAN])
    recorded: list[AttemptRecord] = []
    tries = 0
    base = [*script.activities(), *_task_activities(True, "")]

    @activity.defn(name="record_attempt")
    async def record_attempt(record: AttemptRecord) -> None:
        nonlocal tries
        tries += 1
        if tries <= 12:
            raise ApplicationError("the database cannot be reached", type="OperationalError")
        recorded.append(record)

    workers = [a for a in base if _Definition.from_callable(a).name != "record_attempt"] + [record_attempt]
    async with Worker(env.client, task_queue=test_review_loop.QUEUE, workflows=[RunTask], activities=workers):
        await env.client.execute_workflow(
            RunTask.run,
            RunTaskInput(task="", repo="", task_id="t-outage"),
            id=f"run-task-outage-{uuid.uuid4().hex[:8]}",
            task_queue=test_review_loop.QUEUE,
        )

    assert recorded and recorded[0].attempt.run_id.endswith(":run-1"), "the task's own run is counted"


def _event_service(monkeypatch, *answers: Callable[..., dict], sent: bool = True) -> EventService:
    """Puts an event service in place of the real one: with no answer given, it has no events."""
    fake = EventService(*answers, sent=sent)
    monkeypatch.setattr(activities.events, "client", lambda: fake)
    return fake


def _three_turns(after: int, limit: int, **filters: str) -> dict:
    return {"events": [{"position": n} for n in (1, 2, 3)]}


async def test_a_cleanup_counts_the_turns_of_its_run_once_its_last_events_are_sent(gateway, no_store, monkeypatch):
    run_id = _run_id()
    await _issued(gateway, run_id)
    wanted: list[dict[str, str]] = []

    def read(after: int, limit: int, **filters: str) -> dict:
        wanted.append(filters)
        return _three_turns(after, limit, **filters)

    service = _event_service(monkeypatch, read)

    cleaned = await _cleaned(run_id)

    assert cleaned.turns == 3
    assert wanted == [{"run_id": run_id, "event_type": "turn_finished"}], "a turn it was stopped in is not counted"
    assert [what for what, _ in service.asked] == ["flush", "read"], "an event still waiting would not be counted"


async def test_a_cleanup_that_could_not_send_the_runs_last_events_counts_no_turns(
    gateway, no_store, monkeypatch, caplog
):
    """The event service answers a read, but this worker still holds events it could not send. Those it has may be
    fewer than the run's turns, and a count that is too low reads as a run that did no work."""
    run_id = _run_id()
    await _issued(gateway, run_id)
    _event_service(monkeypatch, _three_turns, sent=False)

    with caplog.at_level(logging.WARNING):
        cleaned = await _cleaned(run_id)

    assert cleaned.turns is None and cleaned.grant_spent_usd == "0"
    assert any(run_id in r.getMessage() and "were not sent" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize(
    ("took", "most"),
    [
        pytest.param(0, activities.TURNS_SECONDS, id="the whole of it"),
        pytest.param(50, 5.0, id="what is left once the cost is read"),
        pytest.param(58, None, id="none is left"),
    ],
)
async def test_a_cleanup_counts_turns_only_in_the_time_it_has_left_after_the_cost(
    gateway, no_store, monkeypatch, took: int, most: float | None
):
    """The cleanup has 60 seconds. Reading the cost may take most of them, and a cleanup that runs out of time loses a
    cost it has read: the run then counts its whole spend limit."""
    run_id = _run_id()
    await _issued(gateway, run_id)
    gateway.spend(run_id, "2.40")
    service = _event_service(monkeypatch, _three_turns)
    revoke, clock = activities._revoke_grant, SimpleNamespace(now=0.0)

    async def slow_revoke(tag: str, run_id: str) -> str | None:
        spent = await revoke(tag, run_id)
        clock.now += took
        return spent

    monkeypatch.setattr(activities, "_revoke_grant", slow_revoke)
    monkeypatch.setattr(activities, "time", SimpleNamespace(monotonic=lambda: clock.now))

    cleaned = await _cleaned(run_id)

    assert Decimal(cleaned.grant_spent_usd) == Decimal("2.40")
    assert cleaned.turns == (None if most is None else 3)
    assert [seconds for _, seconds in service.asked] == ([] if most is None else [most / 2, most])


@pytest.mark.db
async def test_a_cleanup_takes_the_turns_that_the_runs_own_result_said(gateway, store, monkeypatch):
    """The run ended and said its turns, and its activity failed after that: they are not counted again."""
    run_id = _run_id()
    await _issued(gateway, run_id)
    service = _event_service(monkeypatch, _three_turns)
    await activities._keep_end("[test]", run_id, {"time": "2026-01-02T03:04:05Z", "data": {"turns": 7}})

    cleaned = await _cleaned(run_id)

    assert cleaned.turns == 7 and service.asked == []


@pytest.mark.parametrize("slow", [False, True])
async def test_an_event_service_that_does_not_answer_costs_a_cleanup_only_the_turns(
    gateway, no_store, monkeypatch, caplog, slow
):
    run_id = _run_id()
    await _issued(gateway, run_id)
    gateway.spend(run_id, "2.40")
    late = threading.Event()

    def read(after: int, limit: int, **filters: str) -> dict:
        if slow:
            late.wait(30)
        raise RuntimeError("the event service is down")

    _event_service(monkeypatch, read)
    if slow:
        monkeypatch.setattr(activities, "TURNS_SECONDS", 0.05)

    with caplog.at_level(logging.WARNING):
        cleaned = await _cleaned(run_id)
    late.set()

    assert cleaned.turns is None and Decimal(cleaned.grant_spent_usd) == Decimal("2.40")
    why = "no answer in time" if slow else "the event service is down"
    assert any(run_id in r.getMessage() and why in r.getMessage() for r in caplog.records)


def _started(run_id: str, repo: str = "") -> HarnessRequest:
    return HarnessRequest(run_id=run_id, prompt="p", candidate=CANDIDATE, spend_limit_usd="5.00", repo=repo)


def _recorded(run_id: str, turns: int | None = None, ended_on: str = "") -> dict:
    """Records the run as one its task's cancel ended, and returns its row."""
    canceled = Attempt(1, "standard", CANDIDATE.label, run_id, "final", "canceled", "2.40")
    task_activities._insert_run(AttemptRecord(f"t-{uuid.uuid4().hex[:8]}", canceled, CANDIDATE, None, turns, ended_on))
    with db.connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            "SELECT turns, started_at, stopped_at, base_sha, limits, ended_on, ended_at FROM run_service.run "
            "WHERE id = %s",
            (run_id,),
        ).fetchone()


def _times(run_id: str) -> tuple:
    """When the run started and when it stopped, as its run_cost row has them now."""
    with db.connect() as conn:
        return conn.execute(
            "SELECT started_at, stopped_at FROM run_service.run_cost WHERE run_id = %s", (run_id,)
        ).fetchone()


@pytest.mark.db
async def test_a_canceled_runs_record_says_what_it_started_from_what_it_was_allowed_and_what_it_used(
    gateway, store, monkeypatch
):
    run_id = _run_id()
    await _issued(gateway, run_id)
    bases = ["b1", "b2"]

    async def base_of(git) -> str:
        return bases.pop(0)

    monkeypatch.setattr(guidance, "base_of", base_of)
    await activities._keep_start("[test]", _started(run_id, "owner/repo"), "run-task-test", 8)
    # The activity is tried again after its worker stopped: the run it takes up began once.
    await activities._keep_start("[test]", _started(run_id, "owner/repo"), "run-task-test", 16)
    await _cleanup(run_id)

    run = _recorded(run_id, turns=4, ended_on="HarnessUnavailable")

    assert (run["turns"], run["base_sha"], run["ended_on"]) == (4, "b1", "HarnessUnavailable")
    assert run["limits"] == {"turns": 10, "minutes": 30, "usd": "5.00", "disk_gb": 8}
    assert run["started_at"] < run["stopped_at"] < run["ended_at"]


@pytest.mark.db
async def test_a_run_worked_from_its_agents_start_to_its_first_stop(gateway, store):
    """Its record is written later: a parallel attempt's waits for the attempts beside it. And its grant is asked for
    earlier. Neither wait is time that it worked."""
    run_id = _run_id()
    await _issued(gateway, run_id)
    assert _times(run_id) == (None, None), "it has its grant, and its agent has not started"

    await activities._keep_start("[test]", _started(run_id), "run-task-test", 8)
    started, stopped = _times(run_id)
    assert started is not None and stopped is None

    await activities._keep_end("[test]", run_id, {"time": "2099-01-02T03:04:05Z", "data": {"turns": 7}})
    said = _times(run_id)[1]
    assert said.year == 2099, "the run's own last event says when it ended"
    await _cleanup(run_id)
    assert _times(run_id) == (started, said), "its cleanup, which comes later, changes neither"


@pytest.mark.db
async def test_a_run_taken_up_again_is_going_again(gateway, store):
    """A failure on Muxxy's side stops a run, and the same run is then taken up again. It started once, and it stops
    when it stops for good."""
    run_id = _run_id()
    await _issued(gateway, run_id)
    await activities._keep_start("[test]", _started(run_id), "run-task-test", 8)
    started = _times(run_id)[0]
    await activities._keep_end("[test]", run_id, {"time": "2026-01-02T03:04:05Z", "data": {"turns": 7}})

    await activities._keep_start("[test]", _started(run_id), "run-task-test", 8)

    assert _times(run_id) == (started, None)
    assert activities._kept_turns(run_id) is None, "nor has it said its turns yet"


@pytest.mark.db
async def test_a_run_whose_grant_the_store_could_not_mark_keeps_its_start(store):
    """The store was down as the run got its grant, and is back as its agent starts."""
    run_id = _run_id()

    await activities._keep_start("[test]", _started(run_id), "run-task-test", 8)

    run = _recorded(run_id)
    assert run["started_at"] is not None and run["limits"]["turns"] == 10


@pytest.mark.db
async def test_a_run_whose_base_cannot_be_read_keeps_the_rest_of_its_start(gateway, store, monkeypatch, caplog):
    run_id = _run_id()
    await _issued(gateway, run_id)

    async def base_of(git) -> str:
        raise sandbox.SandboxError("the clone is gone")

    monkeypatch.setattr(guidance, "base_of", base_of)
    with caplog.at_level(logging.WARNING):
        await activities._keep_start("[test]", _started(run_id, "owner/repo"), "run-task-test", 8)

    run = _recorded(run_id)
    assert run["base_sha"] is None and run["limits"]["disk_gb"] == 8 and run["started_at"] is not None
    assert any(run_id in r.getMessage() and "the clone is gone" in r.getMessage() for r in caplog.records)


@pytest.mark.db
def test_a_run_from_before_its_start_was_kept_is_recorded_with_none(store):
    run = _recorded(_run_id())

    assert (run["turns"], run["started_at"], run["stopped_at"], run["base_sha"], run["limits"]) == (None,) * 5
    assert run["ended_on"] is None, "only its task's cancel ended it"


async def test_a_run_starts_when_the_store_cannot_keep_what_it_started_from(no_store, caplog):
    run_id = _run_id()

    with caplog.at_level(logging.WARNING):
        await activities._keep_start("[test]", _started(run_id), "run-task-test", 8)

    assert any(run_id in r.getMessage() and "started from" in r.getMessage() for r in caplog.records)


# The real _release, which the gateway fixture replaces with one that does nothing.
_RELEASE = activities._release


@pytest.fixture
def stuck_sandbox(monkeypatch):
    """The real _release, with a Docker that cannot remove the run's sandbox."""

    async def destroy(run_id: str, ref: str) -> bool:
        raise sandbox.SandboxError("the docker command is not installed")

    monkeypatch.setattr(activities, "_release", _RELEASE)
    monkeypatch.setattr(activities.sandbox, "destroy", destroy)


async def test_a_sandbox_that_cannot_be_removed_keeps_the_cost_cleanup_read(gateway, no_store, stuck_sandbox, caplog):
    run_id = _run_id()
    await _issued(gateway, run_id)
    gateway.spend(run_id, "2.40")
    await activities._revoke_grant("[test]", run_id)

    with caplog.at_level(logging.ERROR):
        cleaned = await _cleaned(run_id)

    assert Decimal(cleaned.grant_spent_usd) == Decimal("2.40"), "the cost read before the sandbox's removal is kept"
    assert "docker command is not installed" in cleaned.sandbox_left
    assert any(run_id in r.getMessage() and "left running" in r.getMessage() for r in caplog.records)


async def test_a_sandbox_whose_removal_hangs_keeps_the_cost_cleanup_read(gateway, no_store, monkeypatch):
    run_id = _run_id()
    await _issued(gateway, run_id)
    gateway.spend(run_id, "1.10")

    async def destroy(run_id: str, ref: str) -> bool:
        await asyncio.sleep(60)
        return True

    monkeypatch.setattr(activities, "_release", _RELEASE)
    monkeypatch.setattr(activities.sandbox, "destroy", destroy)
    monkeypatch.setattr(activities, "RELEASE_SECONDS", 0.05)

    cleaned = await _cleaned(run_id)

    assert Decimal(cleaned.grant_spent_usd) == Decimal("1.10")
    assert "did not finish within" in cleaned.sandbox_left


async def test_a_sandbox_removal_that_fails_with_no_message_says_so_and_only_the_log_names_the_class(
    gateway, no_store, monkeypatch, caplog
):
    run_id = _run_id()
    await _issued(gateway, run_id)

    async def destroy(run_id: str, ref: str) -> bool:
        raise OSError()

    monkeypatch.setattr(activities, "_release", _RELEASE)
    monkeypatch.setattr(activities.sandbox, "destroy", destroy)

    with caplog.at_level(logging.ERROR):
        cleaned = await _cleaned(run_id)

    assert cleaned.sandbox_left == activities.RELEASE_FAILED
    assert "OSError" not in cleaned.sandbox_left, "the class name is for the log, not the task's reason"
    assert any(run_id in r.getMessage() and "OSError" in r.getMessage() for r in caplog.records)


async def test_a_failed_run_whose_sandbox_removal_fails_records_the_cost_cleanup_read(
    env,  # noqa: F811 - the fixture
    gateway,
    no_store,
    stuck_sandbox,
):
    # The real grant, revoke and cleanup_run: the first run spends $2.40, loses its database, and its sandbox cannot
    # be removed. The task goes on to the next candidate as after any failed run.
    first, second = test_workflow.TIERS["standard"]
    script = test_workflow.Script(ends={second.label: ("FINISHED", "completed")})
    by_name = {_Definition.from_callable(a).name: a for a in script.activities()}

    @activity.defn(name="run_harness")
    async def run_harness(request: HarnessRequest) -> HarnessResult:
        if request.candidate.label != first.label:
            return await by_name["run_harness"](request)
        await activities._issue_grant("[test]", request, activity.info().workflow_id)
        gateway.spend(request.run_id, "2.40")
        await activities._revoke_grant("[test]", request.run_id)
        raise ApplicationError("the run's database stopped", type="ServiceLost", non_retryable=True)

    workers = [a for name, a in by_name.items() if name not in ("run_harness", "cleanup_run")]
    async with Worker(
        env.client,
        task_queue=test_workflow.QUEUE,
        workflows=[RunTask],
        activities=[*workers, run_harness, activities.cleanup_run],
    ):
        result = await env.client.execute_workflow(
            RunTask.run,
            RunTaskInput(task="Fix the bug.", spend_limit_usd="5.00"),
            id=f"run-task-test-{uuid.uuid4().hex[:8]}",
            task_queue=test_workflow.QUEUE,
        )

    assert [(a.decision, a.spent_usd) for a in result.attempts] == [("next_candidate", "2.40"), ("finished", "1.00")]
    assert "its task sandbox was left" in result.attempts[0].detail


async def _cleanup_fails(
    env,  # noqa: F811 - the fixture
    fails: Callable[[HarnessRequest], bool],
    attempts: int = 1,
    workflow_id: str = "",
    unclosed: Callable[[str], bool] = lambda run_id: True,
    ends_on: tuple[str, ...] = (),
) -> tuple[list[AttemptRecord], list[TaskStatusRequest], list[str], WorkflowHistory, BaseException | None]:
    """Runs a Task API task whose runs that `fails` picks lose their database. The cleanup of each run `unclosed`
    picks fails every try, as when Docker does not answer; any other cleanup reads $0.50 and 6 turns. attempts: how
    many attempts run at once, on the author's and a reviewer's pair. ends_on: the end reason of each run in turn, which
    then gives a result and loses nothing. Returns the attempts recorded, the statuses
    written, the runs cleanup was tried on, the history and the workflow's failure (None when it ended well)."""
    script = test_review_loop.Script(verdicts=[test_review_loop.CLEAN])
    recorded: list[AttemptRecord] = []
    statuses: list[TaskStatusRequest] = []
    cleaned: list[str] = []
    base = [*script.activities(), *_task_activities(True, "")]
    by_name = {_Definition.from_callable(a).name: a for a in base}

    @activity.defn(name="load_task")
    async def load_task(task_id: str) -> TaskSpec:
        spec = await by_name["load_task"](task_id)
        spec.attempts = attempts
        return spec

    @activity.defn(name="route")
    async def route(request: RouteRequest) -> RouteResult:
        result = await by_name["route"](request)
        result.candidates = [test_review_loop.AUTHOR, test_review_loop.REVIEWER_B][: max(attempts, 1)]
        return result

    @activity.defn(name="run_harness")
    async def run_harness(request: HarnessRequest) -> HarnessResult:
        if fails(request) and not ends_on:
            raise ApplicationError("the run's database stopped", type="ServiceLost", non_retryable=True)
        result = await by_name["run_harness"](request)
        if not fails(request):
            return result
        return replace(result, status="ERROR", end_reason=ends_on[int(request.run_id.rsplit("-", 1)[1]) - 1])

    @activity.defn(name="cleanup_run")
    async def cleanup_run(run_id: str) -> CleanupResult:
        cleaned.append(run_id)
        if unclosed(run_id):
            raise ApplicationError("docker did not answer", type="SandboxError")
        return CleanupResult(grant_spent_usd="0.50", turns=6)

    @activity.defn(name="record_attempt")
    async def record_attempt(record: AttemptRecord) -> None:
        recorded.append(record)

    @activity.defn(name="set_task_status")
    async def set_task_status(request: TaskStatusRequest) -> str:
        statuses.append(request)
        return request.status

    replaced = [load_task, route, run_harness, cleanup_run, record_attempt, set_task_status]
    names = {_Definition.from_callable(a).name for a in replaced}
    failure: BaseException | None = None
    async with Worker(
        env.client,
        task_queue=test_review_loop.QUEUE,
        workflows=[RunTask],
        activities=[*(a for name, a in by_name.items() if name not in names), *replaced],
    ):
        handle = await env.client.start_workflow(
            RunTask.run,
            RunTaskInput(task="", repo="", task_id="t-unclosed"),
            id=workflow_id or f"run-task-unclosed-{uuid.uuid4().hex[:8]}",
            task_queue=test_review_loop.QUEUE,
        )
        try:
            await handle.result()
        except WorkflowFailureError as err:
            failure = err
        history = await handle.fetch_history()
    return recorded, statuses, cleaned, history, failure


async def test_a_failed_run_whose_cleanup_fails_counts_its_whole_limit_and_names_the_cleanup(env, caplog):  # noqa: F811
    path = HISTORIES / "patched-failed-cleanup-cost.json"
    with caplog.at_level(logging.ERROR):
        recorded, statuses, cleaned, history, failure = await _cleanup_fails(
            env, lambda request: True, workflow_id="run-task-patched-failed-cleanup-cost"
        )

    assert failure is not None
    assert [(r.attempt.attempt, r.attempt.spent_usd, r.attempt.decision) for r in recorded] == [(1, "10.00", "final")]
    assert "docker did not answer" in recorded[0].attempt.detail
    assert {run_id.rsplit(":", 1)[1] for run_id in cleaned} == {"run-1"}, "no other run starts into the used-up limit"
    end = statuses[-1]
    assert (end.status, end.reason_kind, end.reason_facts) == (
        "failed",
        "run_cleanup_failed",
        {"run": 1, "usd": "$10.00"},
    )
    assert "whole $10.00 spend limit" in end.reason
    assert any(":run-1" in r.getMessage() and "whole spend limit" in r.getMessage() for r in caplog.records)
    if os.environ.get("MH_RECORD_HISTORIES") and not path.exists():
        path.write_text(_public(history.to_json()))


async def test_one_parallel_attempt_whose_cleanup_fails_leaves_the_others_result_in_place(env):  # noqa: F811
    author = test_review_loop.AUTHOR.label
    recorded, statuses, _, _, failure = await _cleanup_fails(
        env, lambda request: request.candidate.label == author, attempts=2
    )

    assert failure is None, "the other attempt finished, and the task goes on with it"
    first_two = sorted(recorded[:2], key=lambda r: r.attempt.attempt)
    assert [(r.attempt.candidate, r.attempt.decision, Decimal(r.attempt.spent_usd)) for r in first_two] == [
        (author, "final", Decimal("5.00")),
        (test_review_loop.REVIEWER_B.label, "finished", Decimal("1.00")),
    ]
    assert all(s.reason_kind != "run_cleanup_failed" for s in statuses)


async def test_parallel_attempts_that_all_fail_name_the_cleanup_that_failed(env):  # noqa: F811 - the fixture
    recorded, statuses, _, _, failure = await _cleanup_fails(
        env, lambda request: True, attempts=2, unclosed=lambda run_id: run_id.endswith(":run-2")
    )

    assert failure is not None
    assert sorted((r.attempt.attempt, Decimal(r.attempt.spent_usd)) for r in recorded) == [
        (1, Decimal("0.50")),
        (2, Decimal("5.00")),
    ]
    assert sorted((r.attempt.attempt, r.turns, r.ended_on) for r in recorded) == [
        (1, 6, "ServiceLost"),
        (2, None, "ServiceLost"),
    ], "a run that failed has no result, so its cleanup says its turns"
    end = statuses[-1]
    assert (end.status, end.reason_kind, end.reason_facts["run"]) == ("failed", "run_cleanup_failed", 2)
    assert end.reason_facts["attempts"] == [1, 2], "both ended with it"


@pytest.mark.parametrize(
    ("ends_on", "cause"),
    [
        pytest.param((), "ServiceLost", id="each on an error"),
        pytest.param(("max_turns", "max_turns"), "max_turns", id="each with a result"),
    ],
)
async def test_parallel_attempts_that_all_fail_are_named_with_the_cause_they_share(
    env,  # noqa: F811 - the fixture
    ends_on: tuple[str, ...],
    cause: str,
):
    """Their stop is read later by what each one ended on, and only this workflow knows which runs they were."""
    recorded, statuses, _, _, failure = await _cleanup_fails(
        env, lambda request: True, attempts=2, unclosed=lambda run_id: False, ends_on=ends_on
    )

    assert failure is not None and len(recorded) == 2
    end = statuses[-1]
    assert (end.status, end.reason_kind) == ("failed", "no_attempt_finished")
    assert end.reason_facts == {"count": 2, "attempts": [1, 2], "attempts_cause": cause}


async def test_a_review_run_whose_cleanup_fails_ends_the_task_and_counts_its_whole_limit(env):  # noqa: F811
    recorded, statuses, _, _, failure = await _cleanup_fails(env, lambda request: request.prompt == "review")

    assert failure is not None
    assert [(r.attempt.tier, r.attempt.spent_usd, r.attempt.decision) for r in recorded] == [
        ("standard", "1.00", "finished"),
        ("review", "9.00", "final"),
    ]
    end = statuses[-1]
    assert (end.status, end.reason_kind, end.reason_facts) == (
        "failed",
        "run_cleanup_failed",
        {"run": 2, "usd": "$9.00"},
    )


@pytest.mark.db
async def test_a_run_grant_names_the_goals_owner_by_id_and_the_tasks_repo(gateway, store, monkeypatch):
    """The gateway's cost records name a run's calls by its grant: the user it is for and the repo."""
    from meta_harness import user_keys

    async def who_pays(task_id: str) -> dict:
        return {"owner": "ana@example.com", "profile_id": "u-ana"}

    monkeypatch.setattr(activities, "_who_pays", who_pays)
    request = HarnessRequest(
        run_id=_run_id(), prompt="p", candidate=CANDIDATE, spend_limit_usd="5.00", repo="acme/web", task_id="t-1"
    )
    await activities._issue_grant("[test]", request, "run-task-test")

    asked = gateway.asked[-1]
    assert asked["caller_id"] == user_keys.caller_id("ana@example.com")
    assert asked["tags"][user_keys.PROJECT_TAG] == "acme/web"
    assert asked["profile_id"] == "u-ana"


async def test_a_424_missing_key_refusal_forgets_the_grant_mark_and_raises_no_model_key(gateway, monkeypatch):
    rows: dict[str, Decimal | None] = {}
    gave_up: list[tuple[str, str]] = []
    monkeypatch.setattr(activities, "_COSTS_HERE", {})
    monkeypatch.setattr(db, "session", lambda *args, **kwargs: test_workflow.memory_cost_store(rows))
    monkeypatch.setattr(outside, "gave_up", lambda system, detail="": gave_up.append((system, detail)))

    run_id = _run_id()
    gateway.refuse = 424
    request = HarnessRequest(run_id=run_id, prompt="p", candidate=CANDIDATE, spend_limit_usd="4.00")
    with pytest.raises(ApplicationError) as refused:
        await activities._issue_grant("[test]", request, "run-task-test")

    assert refused.value.non_retryable and refused.value.type == "NoModelKey"
    assert run_id not in activities._COSTS_HERE and run_id not in rows
    assert gave_up == []
    assert await activities._revoke_grant("[test]", run_id) == "0"

    live_id = _run_id()
    gateway.refuse = None
    await _issued(gateway, live_id, limit="4.00")
    gateway.spend(live_id, "1.20")
    gateway.refuse = 424
    with pytest.raises(ApplicationError) as after_live:
        await activities._issue_grant(
            "[test]", HarnessRequest(run_id=live_id, prompt="p", candidate=CANDIDATE, spend_limit_usd="4.00"), "w"
        )
    assert after_live.value.non_retryable and after_live.value.type == "NoModelKey"
    assert Decimal(await activities._revoke_grant("[test]", live_id)) == Decimal("1.20")
    assert gave_up == []

    outage_id = _run_id()
    gateway.refuse = 503
    outage_req = HarnessRequest(run_id=outage_id, prompt="p", candidate=CANDIDATE, spend_limit_usd="4.00")
    with pytest.raises(ApplicationError) as down:
        await activities._issue_grant("[test]", outage_req, "run-task-test")
    assert not down.value.non_retryable and down.value.type == "GatewayUnavailable"
    assert [system for system, _ in gave_up] == ["model_gateway"]


@pytest.mark.db
async def test_a_424_refused_grant_records_zero_and_clears_its_db_mark(gateway, store, monkeypatch):
    gave_up: list[tuple[str, str]] = []
    monkeypatch.setattr(outside, "gave_up", lambda system, detail="": gave_up.append((system, detail)))
    run_id = _run_id()
    gateway.refuse = 424
    request = HarnessRequest(run_id=run_id, prompt="p", candidate=CANDIDATE, spend_limit_usd="5.00")

    with pytest.raises(ApplicationError) as refused:
        await activities._issue_grant("[test]", request, "run-task-test")

    assert refused.value.non_retryable and refused.value.type == "NoModelKey"
    assert gave_up == []
    assert await activities._revoke_grant("[test]", run_id) == "0"
    assert Decimal(await _cleanup(run_id)) == 0
    with db.connect() as conn:
        row = conn.execute("SELECT 1 FROM run_service.run_cost WHERE run_id = %s", (run_id,)).fetchone()
    assert row is None
