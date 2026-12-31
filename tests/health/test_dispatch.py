# ruff: noqa: F811 - the conn and api fixtures come from the health store and task service tests.
"""A repair needs a live decision and one dispatch per attempt, even when Temporal loses the reply."""

import asyncio
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import psycopg
import pytest
from click.testing import CliRunner
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from temporalio.service import RPCError, RPCStatusCode

from meta_harness import cli, clients, errors, inbound, said
from meta_harness.health import authorization, decision_store, decisions, dispatch, repair_inventory, settings
from meta_harness.planner import health_dispatch_api
from meta_harness.planner.client import GoalsClient
from meta_harness.run_service import start
from meta_harness.scheduler import admission, slots
from meta_harness.tasks import store
from tasks.test_task_service import CALLER_KEY, SERVICE_KEY, _as, api, events  # noqa: F401

from .test_decision_history import HIGH, MINUTE, NOW
from .test_filing import HEALTH, _seed
from .test_store import conn, migrated  # noqa: F401

pytestmark = pytest.mark.db


@pytest.fixture
def linked(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict]:
    _seed(conn)
    clock = Mock(wraps=datetime)
    clock.now.return_value = NOW
    monkeypatch.setattr(dispatch, "datetime", clock)
    monkeypatch.setattr(authorization, "datetime", clock)
    monkeypatch.setattr(settings, "current", lambda: HEALTH)
    conn.execute("TRUNCATE planner.health_repair_issue, planner.health_repair_task, planner.health_start")
    conn.execute("TRUNCATE planner.health_decision, planner.health_transition")
    conn.execute("DELETE FROM scheduler.repo_area_lock")
    conn.execute("DELETE FROM scheduler.sandbox_slot")
    task, _ = store.create(
        conn, "ops", store.NewTask(f"jira:VL-{uuid4().hex}", "test/repair", "bug", 0, "A bug", "Fix it", ["Test"])
    )
    # This task is for the first split part, not the last one shown on the card.
    record = decisions.result(
        "scope",
        "planner",
        "defect",
        HIGH,
        None,
        NOW,
        NOW + MINUTE,
        row={"issue": {"ref": "jira:VL-2"}},
        signature="sig-loud",
        filing="automatic",
        confirmed=True,
    )
    conn.execute(
        "UPDATE planner.health_problem SET state='filed', issue_ref = %s, assessment = %s WHERE signature = %s",
        (record.issue, Jsonb({"verdict": "bug", "episode": str(record.episode), "key": record.key}), record.signature),
    )
    try:
        with conn.transaction():
            conn.execute(
                "UPDATE planner.health_generation SET live = %s, completed_at = %s", (decisions.GENERATION, NOW)
            )
            decision_store.save(conn, record, {}, None, live=True)
            dispatch.attach_issue(conn, record, task["external_ref"])
            dispatch.attach_issue(conn, record, "jira:VL-2")
            dispatch.attach_task(conn, task["id"], [task["external_ref"]])
        yield task
    finally:
        conn.execute(
            "UPDATE planner.health_generation SET live='legacy', completed_at=NULL, run_id=NULL, switched_at=NULL"
        )
        conn.execute("DELETE FROM scheduler.repo_area_lock WHERE task_id = %s", (task["id"],))
        slots.drop_kept(task["id"])


@pytest.fixture
def routes() -> Iterator[TestClient]:
    app = FastAPI()
    said.install_scrubber(app)
    health_dispatch_api.register(
        app, inbound.identify({"key": "scheduler"}, {"operator": "person"}, always_a_user=True)
    )
    with TestClient(app) as client:
        yield client


@pytest.fixture
def planner(routes: TestClient, monkeypatch: pytest.MonkeyPatch) -> GoalsClient:
    def call(method: str, path: str, **kwargs: Any) -> dict:
        response = routes.request(method, path, headers=_as("key"), **kwargs)
        assert response.status_code == 200, response.text
        return response.json()

    client = clients.planner()
    monkeypatch.setattr(client, "_call", call)
    monkeypatch.setattr(clients, "planner", lambda: client)
    return client


@pytest.fixture
def temporal(monkeypatch: pytest.MonkeyPatch) -> Mock:
    temporal = Mock()
    temporal.start_workflow = AsyncMock(side_effect=TimeoutError())
    temporal.get_workflow_handle.return_value.describe = AsyncMock(side_effect=TimeoutError())
    monkeypatch.setattr(start, "client", AsyncMock(return_value=temporal))
    return temporal


@pytest.fixture
def scheduler(linked: dict, planner: GoalsClient, temporal: Mock) -> admission.Admission:
    tasks = Mock()
    tasks.list.side_effect = lambda statuses, *_: [linked] if "queued" in statuses else []
    tasks.get.return_value = linked
    return admission.Admission(tasks, planner, Mock(), AsyncMock(), max_running=1)


def test_only_a_service_can_claim_or_reconcile(routes: TestClient) -> None:
    assert routes.get("/v1/health-start", headers=_as("operator")).status_code == 403
    browser = _as("key") | {"X-MH-Role": "admin", "X-MH-Actor": "user@example.org"}
    assert routes.get("/v1/health-start", headers=browser).status_code == 403


def test_a_second_start_can_wait_when_the_scheduler_already_started_the_task(
    conn: psycopg.Connection, linked: dict, temporal: Mock
) -> None:
    task_id = linked["id"]
    conn.execute("UPDATE planner.health_generation SET live='legacy'")
    temporal.start_workflow.side_effect = None
    temporal.start_workflow.return_value.id = task_id
    assert asyncio.run(start.start(task_id)) == task_id
    store.set_status(conn, task_id, "running")
    with pytest.raises(start.AlreadyStarted):
        asyncio.run(start.start(task_id))
    temporal.start_workflow.assert_awaited_once()


def test_run_start_wait_joins_a_running_workflow_without_starting_another(
    conn: psycopg.Connection, linked: dict, temporal: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_id = linked["id"]
    conn.execute("UPDATE planner.health_generation SET live='legacy'")
    store.set_status(conn, task_id, "running")
    wait = AsyncMock(return_value=(Mock(attempts=[], spent_usd="0"), "completed"))
    monkeypatch.setattr(start, "wait", wait)
    tasks = Mock()
    tasks.get.return_value = {"status": "ready", "pr_url": None}
    monkeypatch.setattr(clients, "tasks", Mock(return_value=tasks))
    result = CliRunner().invoke(cli.main, ["run", "start", task_id, "--wait"], catch_exceptions=False)
    assert result.exit_code == 0
    assert f"task {task_id} is ready" in result.output
    wait.assert_awaited_once_with(task_id)
    temporal.start_workflow.assert_not_awaited()


def test_a_canceled_queue_entry_is_not_an_existing_workflow(
    conn: psycopg.Connection, linked: dict, temporal: Mock
) -> None:
    conn.execute("UPDATE planner.health_generation SET live='legacy'")
    conn.execute("UPDATE tasks.task SET cancel_requested=true WHERE id=%s", (linked["id"],))
    with pytest.raises(errors.NotNow, match="repair changed"):
        asyncio.run(start.start(linked["id"]))
    temporal.start_workflow.assert_not_awaited()


def test_a_lost_legacy_reply_holds_the_switch_until_the_repair_leaves_the_queue(
    conn: psycopg.Connection, linked: dict, temporal: Mock
) -> None:
    task_id = linked["id"]
    conn.execute("UPDATE planner.health_generation SET live='legacy'")
    with pytest.raises(TimeoutError):
        asyncio.run(start.start(task_id))
    temporal.start_workflow.assert_awaited_once()
    records = decision_store.load(conn)
    rows = {row["id"]: row for row in repair_inventory.inventory(conn, records, NOW)}
    assert rows[f"task:{task_id}"]["blocked"]
    assert "queued repair" in rows[f"task:{task_id}"]["reason"]
    store.set_status(conn, task_id, "running")
    rows = {row["id"]: row for row in repair_inventory.inventory(conn, records, NOW)}
    assert not rows[f"task:{task_id}"]["blocked"]


def test_a_receipt_cannot_move_to_another_task_scope_or_episode(conn: psycopg.Connection, linked: dict) -> None:
    ref = linked["external_ref"]
    item = decision_store.load(conn)["scope"]
    dispatch.attach_issue(conn, item, ref)
    dispatch.attach_task(conn, linked["id"], [ref])
    assert dispatch.permitted(conn, ref)
    assert not dispatch.permitted(conn, "jira:label-only")
    with pytest.raises(errors.NotNow):
        dispatch.attach_issue(conn, replace(item, key="other"), ref)
    with pytest.raises(errors.NotNow):
        dispatch.attach_task(conn, linked["id"], ["jira:VL-2"])
    decision_store.save(conn, replace(item, episode=uuid4()), {}, item, live=True)
    assert not dispatch.permitted(conn, ref)


def test_a_plan_binds_all_parts_and_keeps_the_receipt_if_expiry_races_creation(
    conn: psycopg.Connection, linked: dict
) -> None:
    refs = [linked["external_ref"], "jira:VL-2"]
    dispatch.guard_task(refs)
    item = decision_store.load(conn)["scope"]
    expired = replace(item, decision=replace(item.decision, status="expired"))
    decision_store.save(conn, expired, {}, item, live=True)
    with pytest.raises(errors.NotNow, match=dispatch.EXPIRED):
        dispatch.guard_task(refs, "plan-task")
    assert dispatch._refs(conn, "plan-task") == sorted(refs)


def test_an_unverified_part_holds_the_whole_intake(conn: psycopg.Connection, linked: dict) -> None:
    with pytest.raises(errors.NotNow, match=dispatch.MISSING):
        dispatch.guard_task([linked["external_ref"], "jira:label-only"])
    with pytest.raises(errors.NotNow, match=dispatch.MISSING):
        dispatch.guard_task([])


def test_only_one_consumption_for_the_exact_task_and_attempt(planner: GoalsClient, linked: dict) -> None:
    claim = planner.health_start(linked, "claim")["claim"]
    assert planner.health_start(linked, "claim")["state"] == "held"
    assert planner.health_start(linked | {"retries": 1}, "consume", claim)["state"] == "held"
    assert planner.health_start(linked, "consume", str(uuid4()))["state"] == "held"
    assert planner.health_start(linked, "consume", claim)["state"] == "sending"
    assert planner.health_start(linked, "consume", claim)["state"] == "held"
    planner.health_outcome(claim, True)
    planner.health_outcome(claim, True)
    assert planner.health_start(linked, "claim")["reason"] == dispatch.DUPLICATE


def test_a_new_decision_revision_invalidates_the_intent(
    conn: psycopg.Connection, linked: dict, planner: GoalsClient
) -> None:
    claim = planner.health_start(linked, "claim")["claim"]
    item = decision_store.load(conn)["scope"]
    decision_store.save(conn, replace(item, revision=item.revision + 1), {}, item, live=True)
    assert planner.health_start(linked, "consume", claim)["state"] == "held"


def test_a_repair_cannot_start_when_only_provisional_traffic_is_high(
    conn: psycopg.Connection, linked: dict, planner: GoalsClient
) -> None:
    claim = planner.health_start(linked, "claim")["claim"]
    prior = decision_store.load(conn)["scope"]
    pending = decisions.result(
        prior.key,
        "edge",
        "latency",
        replace(HIGH, reason="slow", slow_priority="high"),
        prior,
        NOW,
        NOW + MINUTE,
        row={"goal_id": "g-1", "issue": {"ref": prior.issue}},
        signature=prior.signature,
        filing="automatic",
        settled=replace(HIGH, status="watching", priority=None),
        confirmed=False,
    )
    decision_store.save(conn, pending, {}, prior, live=True)
    assert not dispatch.permitted(conn, linked["external_ref"])
    assert planner.health_start(linked, "consume", claim)["state"] == "held"
    planner.health_outcome(claim, False)
    assert planner.health_start(linked, "claim")["state"] == "held"


def test_a_hold_applies_before_the_next_sweep(conn: psycopg.Connection, linked: dict, planner: GoalsClient) -> None:
    claim = planner.health_start(linked, "claim")["claim"]
    conn.execute("UPDATE planner.health_problem SET auto_failed_at = now() WHERE signature = 'sig-loud'")
    assert planner.health_start(linked, "consume", claim)["state"] == "held"


def test_an_unlinked_part_is_never_treated_as_ordinary(
    conn: psycopg.Connection, planner: GoalsClient, linked: dict
) -> None:
    conn.execute("DELETE FROM planner.health_repair_task WHERE task_id = %s", (linked["id"],))
    assert planner.health_start(linked, "claim")["reason"] == dispatch.MISSING
    conn.execute("UPDATE planner.health_generation SET live = 'legacy'")
    assert planner.health_start(linked, "check")["state"] == "ordinary"


def test_a_direct_retry_requires_new_evidence(
    conn: psycopg.Connection, linked: dict, planner: GoalsClient, api: TestClient
) -> None:
    store.set_status(conn, linked["id"], "running")
    store.set_status(conn, linked["id"], "failed")
    response = api.post(f"/v1/tasks/{linked['id']}/retry", headers=_as(CALLER_KEY))
    assert response.status_code == 409
    assert "new evidence" in response.json()["detail"]
    assert store.get(conn, linked["id"])["retries"] == 0


def test_no_unclaimed_run_via_status(linked: dict, planner: GoalsClient, api: TestClient) -> None:
    response = api.post(f"/v1/tasks/{linked['id']}/status", headers=_as(SERVICE_KEY), json={"status": "running"})
    assert response.status_code == 409


async def test_an_overdue_decision_releases_both_reservations_before_dispatch(
    conn: psycopg.Connection,
    scheduler: admission.Admission,
    temporal: Mock,
    linked: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keep = slots.keep

    def overdue(task_id: str, server: str) -> None:
        keep(task_id, server)
        decision_store.invalidate(conn, ["scope"], NOW)

    monkeypatch.setattr(slots, "keep", overdue)
    result = await scheduler.pass_once()
    assert linked["id"] in result.held and not result.started
    assert not admission.admitted(conn) and not slots.standing().held
    temporal.start_workflow.assert_not_awaited()


async def test_a_lost_answer_keeps_the_reservation_until_the_original_attempt_is_found(
    conn: psycopg.Connection,
    scheduler: admission.Admission,
    temporal: Mock,
    linked: dict,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await scheduler.pass_once()
    task_id = linked["id"]
    assert temporal.start_workflow.await_args.kwargs["memo"]["health_attempt"] == 0
    conn.execute("UPDATE planner.health_start SET claimed_at = now() - interval '1 hour'")
    conn.execute("UPDATE scheduler.sandbox_slot SET given_at = now() - interval '1 day'")
    item = decision_store.load(conn)["scope"]
    decision_store.save(conn, replace(item, decision=replace(HIGH, status="expired")), {}, item, live=True)
    await scheduler.pass_once()
    assert "cannot confirm" in caplog.text
    assert slots.standing().held == {task_id: 1}
    assert admission.admitted(conn) == [(task_id,)]
    temporal.get_workflow_handle.return_value.describe = AsyncMock(
        return_value=Mock(memo=AsyncMock(return_value={"health_attempt": 0}))
    )
    await scheduler.pass_once()
    temporal.get_workflow_handle.assert_called_with(task_id)
    temporal.start_workflow.assert_awaited_once()
    scheduler.tasks.set_status.assert_not_called()
    assert conn.execute("SELECT state FROM planner.health_start").fetchone() == ("accepted",)


async def test_a_confirmed_non_start_reauthorizes_the_same_workflow_id(
    conn: psycopg.Connection, scheduler: admission.Admission, temporal: Mock, linked: dict
) -> None:
    await scheduler.pass_once()
    temporal.get_workflow_handle.return_value.describe.side_effect = RPCError("gone", RPCStatusCode.NOT_FOUND, b"")
    temporal.start_workflow.side_effect = None
    temporal.start_workflow.return_value = Mock(id=linked["id"])
    assert (await scheduler.pass_once()).started == [linked["id"]]
    assert conn.execute("SELECT workflow_id, state FROM planner.health_start ORDER BY claimed_at").fetchall() == [
        (linked["id"], "absent"),
        (linked["id"], "accepted"),
    ]


@pytest.mark.parametrize("status", ["queued", "blocked"])
async def test_a_replayed_expired_split_retires_even_without_a_later_failure(
    conn: psycopg.Connection, scheduler: admission.Admission, temporal: Mock, linked: dict, status: str
) -> None:
    conn.execute("UPDATE planner.health_generation SET run_id=%s, switched_at=%s", (uuid4(), NOW))
    store.set_status(conn, linked["id"], status)
    linked.update(store.get(conn, linked["id"]))
    scheduler.tasks.list.side_effect = lambda statuses, *_: [linked] if status in statuses else []
    item = decision_store.load(conn)["scope"]
    decision_store.save(conn, replace(item, decision=replace(HIGH, status="expired")), {}, item, live=False)
    assert dispatch.check(conn, linked["id"], 0, linked["status_revision"], "check")["state"] == "expired"
    await scheduler.pass_once()
    scheduler.tasks.set_status.assert_called_once()
    assert scheduler.tasks.set_status.call_args.args == (linked["id"], "canceled", dispatch.EXPIRED)
    temporal.start_workflow.assert_not_awaited()


async def test_a_non_start_after_expiry_retires_the_task_without_a_second_attempt(
    conn: psycopg.Connection, scheduler: admission.Admission, temporal: Mock, linked: dict
) -> None:
    await scheduler.pass_once()
    item = decision_store.load(conn)["scope"]
    decision_store.save(conn, replace(item, decision=replace(HIGH, status="expired")), {}, item, live=True)
    temporal.get_workflow_handle.return_value.describe.side_effect = RPCError("gone", RPCStatusCode.NOT_FOUND, b"")
    await scheduler.pass_once()
    scheduler.tasks.set_status.assert_called_once()
    assert scheduler.tasks.set_status.call_args.args == (linked["id"], "canceled", dispatch.EXPIRED)
    assert scheduler.tasks.set_status.call_args.kwargs["seen"].retries == 0
    assert not admission.admitted(conn) and not slots.standing().held
    temporal.start_workflow.assert_awaited_once()


async def test_an_earlier_closed_workflow_does_not_confirm_a_retry(temporal: Mock) -> None:
    temporal.get_workflow_handle.return_value.describe = AsyncMock(
        return_value=Mock(close_time=NOW, memo=AsyncMock(return_value={"health_attempt": 1}))
    )
    assert not await start.accepted("t-retry", 2)
    assert await start.accepted("t-retry", 1)
