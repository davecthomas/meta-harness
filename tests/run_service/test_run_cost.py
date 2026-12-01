# Created by the meta-harness in run t-412211533eb4:run-1 on harness:pi-careful/claude:claude-opus-5-5.

"""A run's recorded cost is what its grant spent, however the run ends.

Once the HTTP Gateway revokes a grant, it answers $0 for it. So the first answer that says what a run spent is
kept in the run service's store (run_cost), and a later revoke reads it back. The gateway here is a stand-in
behind the real retrying transport: no real gateway is called.
"""

import asyncio
import json
import logging
import uuid
from datetime import timedelta
from decimal import Decimal

import httpx
import pytest
from temporalio import activity
from temporalio.activity import _Definition
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment
from temporalio.worker import Worker

from meta_harness import db, migrations, retrying
from meta_harness.run_service import activities, run_grants
from meta_harness.run_service.shared import AttemptRecord, Candidate, HarnessRequest, RunTaskInput, TaskStatusRequest
from meta_harness.run_service.workflows import RunTask

from . import test_review_loop, test_workflow
from .test_replay import _task_activities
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

    def spend(self, run_id: str, usd: str) -> None:
        self.grants[run_id]["spent_usd"] = str(Decimal(self.grants[run_id]["spent_usd"]) + Decimal(usd))

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("no gateway", request=request)
        if request.method == "POST" and self.refuse is not None:
            return httpx.Response(self.refuse, json={"detail": "the grant request is refused"})
        if request.method == "POST":
            body = json.loads(request.content)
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


@pytest.fixture
def gateway(monkeypatch):
    fake = Gateway()

    def client() -> httpx.AsyncClient:
        transport = retrying.async_transport(httpx.MockTransport(fake.handle))
        return httpx.AsyncClient(base_url="http://gateway", transport=transport)

    monkeypatch.setattr(run_grants, "_client", client)

    async def released(tag: str, run_id: str, ref: str) -> None:
        return None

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


async def _cleanup(run_id: str) -> str | None:
    return (await ActivityEnvironment().run(activities.cleanup_run, run_id)).grant_spent_usd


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


async def _refused(gateway: Gateway, run_id: str, status: int) -> None:
    """A grant request the gateway refuses, then the revoke run_harness makes before it raises the failure."""
    gateway.refuse = status
    request = HarnessRequest(run_id=run_id, prompt="p", candidate=CANDIDATE, spend_limit_usd="5.00")
    with pytest.raises(ApplicationError) as refused:
        await activities._issue_grant("[test]", request, "run-task-test")
    assert refused.value.non_retryable and refused.value.type == "HarnessConfigError"
    assert run_id not in gateway.grants
    assert await activities._revoke_grant("[test]", run_id) == "0"


@pytest.mark.db
@pytest.mark.parametrize("status", [400, 401, 409, 422])
async def test_a_refused_grant_records_zero_and_clears_its_mark(gateway, store, status):
    run_id = _run_id()
    await _refused(gateway, run_id, status)

    assert Decimal(await _cleanup(run_id)) == 0, "a run the gateway gave no grant spent nothing"
    with db.connect() as conn:
        row = conn.execute("SELECT 1 FROM run_service.run_cost WHERE run_id = %s", (run_id,)).fetchone()
    assert row is None


@pytest.mark.db
async def test_a_refused_grant_after_a_live_one_still_counts_what_that_one_spent(gateway, store):
    run_id = _run_id()
    await _issued(gateway, run_id)
    gateway.spend(run_id, "1.20")
    gateway.refuse = 409
    request = HarnessRequest(run_id=run_id, prompt="p", candidate=CANDIDATE, spend_limit_usd="5.00")

    with pytest.raises(ApplicationError):
        await activities._issue_grant("[test]", request, "run-task-test")

    assert Decimal(await _cleanup(run_id)) == Decimal("1.20")


@pytest.fixture
def no_store(monkeypatch):
    def refused(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(db, "connect", refused)


async def test_with_no_store_a_run_that_never_had_a_grant_records_zero(gateway, no_store):
    # The zero-cost end-to-end check runs with no Postgres: a run whose sandbox never started had no grant.
    assert Decimal(await _cleanup(_run_id())) == 0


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


async def test_with_no_store_a_refused_grant_records_zero(gateway, no_store):
    run_id = _run_id()
    await _refused(gateway, run_id, 422)

    assert Decimal(await _cleanup(run_id)) == 0


async def test_a_refused_grant_counts_nothing_against_the_task(env, gateway, no_store, caplog):  # noqa: F811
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


async def test_a_canceled_run_records_what_it_spent_for_its_task_and_goal(env):  # noqa: F811 - the fixture
    script = test_review_loop.Script(cancel_runs=True, cleanup_cost="2.50")
    recorded: list[AttemptRecord] = []
    steps: list[str] = []
    base = [*script.activities(), *_task_activities(True, "g-1")]

    @activity.defn(name="record_attempt")
    async def record_attempt(record: AttemptRecord) -> None:
        recorded.append(record)
        steps.append("recorded")

    @activity.defn(name="set_task_status")
    async def set_task_status(request: TaskStatusRequest) -> str:
        steps.append(request.status)
        return request.status

    replaced = {"record_attempt", "set_task_status"}
    workers = [a for a in base if _Definition.from_callable(a).name not in replaced] + [record_attempt, set_task_status]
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
            id=f"run-task-cancel-{uuid.uuid4().hex[:8]}",
            task_queue=test_review_loop.QUEUE,
        )
        await asyncio.wait_for(script.started.wait(), timeout=30)
        await handle.cancel()
        with pytest.raises(WorkflowFailureError):
            await handle.result()

    assert [(r.task_id, r.attempt.attempt, r.attempt.spent_usd, r.attempt.decision) for r in recorded] == [
        ("t-cancel", 1, "2.50", "final")
    ]
    assert recorded[0].attempt.run_id.endswith(":run-1") and recorded[0].attempt.tier == "standard"
    assert steps == ["running", "recorded", "canceled"], "the run is counted before the task is marked canceled"
