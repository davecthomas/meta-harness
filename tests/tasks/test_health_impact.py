"""The task owner confirms or releases a block in the transaction that moves the task."""

from unittest.mock import Mock, call

import pytest
from fastapi.testclient import TestClient
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from meta_harness import db, migrations, remote
from meta_harness.run_service import task_activities
from meta_harness.run_service.shared import StatusReceipt, TaskStatusRequest
from meta_harness.tasks.client import NAMED_AT_ONCE, TaskClient

from .test_retry_keeps_work import OUT_OF_TURNS, SYSTEM_DOWN
from .test_task_service import CALLER_KEY, SERVICE_KEY, RecordedEvents, _as, _task
from .test_task_service import api, events, migrated  # noqa: F401

pytestmark = pytest.mark.db

SERVICE = _as(SERVICE_KEY)
CALLER = _as(CALLER_KEY)
READ = "/v1/tasks/health-impact"
OPERATION = {"failure_id": "execution:1", "scoped_key": "worker:timeout", "cause": "TimeoutError"}


@pytest.fixture
def running(api: TestClient) -> dict:  # noqa: F811
    made = api.post("/v1/tasks", json=_task(), headers=CALLER).json()
    return api.post(f"/v1/tasks/{made['id']}/status", json={"status": "running"}, headers=SERVICE).json()


def _link(task: dict) -> dict:
    return {**OPERATION, "attempt": task["retries"], "revision": task["status_revision"]}


def _read(client: TestClient, task: dict) -> dict:
    [current] = client.get(READ, params={"ids": task["id"]}, headers=SERVICE).json()["tasks"]
    return current


async def test_a_retried_activity_recognizes_its_own_write_but_cannot_restore_a_released_block(
    api: TestClient,  # noqa: F811
    running: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = TaskClient("http://tasks.test", SERVICE_KEY)
    api.headers.update(SERVICE)
    client.http = remote.SyncRemote("tasks", api)
    monkeypatch.setattr(task_activities, "_tasks", lambda: client)
    request = TaskStatusRequest(
        running["id"],
        "failed",
        **SYSTEM_DOWN,
        health_failure={**OPERATION, "final_attempt": 5},
        attempt=running["retries"],
        status_revision=running["status_revision"],
    )
    run = ActivityEnvironment().run
    receipt = await run(task_activities.set_task_status, request)
    assert receipt == StatusReceipt(running["retries"], running["status_revision"] + 1)
    assert await run(task_activities.set_task_status, request) == receipt
    assert _read(api, running)["failure_id"] == OPERATION["failure_id"]
    assert api.post(f"/v1/tasks/{running['id']}/cancel", json={}, headers=CALLER).is_success
    with pytest.raises(ApplicationError) as refused:
        await run(task_activities.set_task_status, request)
    assert refused.value.non_retryable and _read(api, running)["cause"] is None


def test_a_stop_keeps_one_operation_through_a_revision_and_rejects_the_old_write(
    api: TestClient,  # noqa: F811
    running: dict,
    events: RecordedEvents,  # noqa: F811
) -> None:
    path = f"/v1/tasks/{running['id']}/status"
    body = {"status": "failed", **SYSTEM_DOWN, "health_impact": _link(running)}
    failed = api.post(path, json=body, headers=SERVICE).json()
    block = _read(api, failed)
    assert block["stop_id"] and block["blocked_at"]
    assert block == {
        **OPERATION,
        "task_id": running["id"],
        "goal_id": None,
        "attempt": 0,
        "revision": failed["status_revision"],
        "stop_id": block["stop_id"],
        "blocked_at": block["blocked_at"],
    }
    assert api.post(path, json=body, headers=SERVICE).status_code == 409
    revised = api.post(path, json={**body, "health_impact": _link(failed)}, headers=SERVICE).json()
    assert revised["status_changed_at"] == failed["status_changed_at"]
    assert revised["status_revision"] == failed["status_revision"] + 1
    assert _read(api, revised) == {**block, "revision": revised["status_revision"]}
    assert events.types(running["id"]).count("task_impact_changed") == 2
    with db.connect() as conn:
        assert conn.execute(
            "SELECT i.stop_id, s.cause FROM tasks.health_impact i JOIN tasks.stop s ON s.id = i.stop_id "
            "WHERE i.task_id = %s",
            (running["id"],),
        ).fetchall() == [(block["stop_id"], "TimeoutError")]


@pytest.mark.parametrize(
    ("action", "headers", "move"),
    [
        ("retry", CALLER, {}),
        ("restart", CALLER, {}),
        ("drive", SERVICE, {"action": "retry", "why": "its worker stopped", "spent_usd": "0"}),
    ],
)
def test_a_send_back_releases_the_link_and_fences_the_previous_attempt(
    api: TestClient,  # noqa: F811
    running: dict,
    action: str,
    headers: dict,
    move: dict,
    events: RecordedEvents,  # noqa: F811
) -> None:
    path = f"/v1/tasks/{running['id']}"
    body = {
        "status": "failed",
        **SYSTEM_DOWN,
        "health_impact": _link(running),
        "pr_url": "https://github.com/o/r/pull/1",
    }
    assert api.post(path + "/status", json=body, headers=SERVICE).is_success
    sent = api.post(path + "/" + action, json=move, headers=headers)
    assert sent.status_code == 202, sent.text
    assert events.types(running["id"]).count("task_impact_changed") == 2
    again = api.post(path + "/status", json={"status": "running"}, headers=SERVICE).json()
    assert again["retries"] == running["retries"] + 1
    assert api.post(path + "/status", json=body, headers=SERVICE).status_code == 409
    body["health_impact"]["revision"] = again["status_revision"]
    assert api.post(path + "/status", json=body, headers=SERVICE).status_code == 409
    body["health_impact"]["attempt"] = again["retries"]
    assert api.post(path + "/status", json=body, headers=SERVICE).status_code == 409
    assert _read(api, running)["cause"] is None
    with db.connect() as conn:
        assert conn.execute(
            "SELECT revision, released_at >= blocked_at FROM tasks.health_impact WHERE task_id = %s", (running["id"],)
        ).fetchall() == [(sent.json()["status_revision"], True)]


def test_old_status_writes_work_before_the_final_migration_grants(running: dict) -> None:
    migration = next(m for m in migrations.discover()["tasks"] if m.version == 30)
    with db.connect() as conn, conn.transaction(force_rollback=True):
        # Replay just the task migration without row_rules.apply, as a rolling deploy does.
        conn.execute("REVOKE ALL ON tasks.health_impact FROM muxxy_app")
        assert not conn.execute(
            "SELECT has_any_column_privilege('muxxy_app', 'tasks.health_impact', 'UPDATE')"
        ).fetchone()[0]
        conn.execute(migration.path.read_text())
        conn.execute("SET LOCAL ROLE muxxy_app")
        assert conn.execute(
            "UPDATE tasks.task SET status = 'running' WHERE id = %s RETURNING status_revision", (running["id"],)
        ).fetchone() == (running["status_revision"] + 1,)
        assert conn.execute(
            "UPDATE tasks.task SET cancel_requested = true WHERE id = %s RETURNING status_revision", (running["id"],)
        ).fetchone() == (running["status_revision"] + 2,)


def test_a_wait_is_visible_without_a_stop_or_link_even_if_the_event_is_lost(
    api: TestClient,  # noqa: F811
    running: dict,
    events: RecordedEvents,  # noqa: F811
) -> None:
    path = f"/v1/tasks/{running['id']}"
    waiting = {"status": "running", "waiting_on": "sandbox", **SYSTEM_DOWN}
    held = api.post(path + "/status", json=waiting, headers=SERVICE).json()
    events.events.clear()
    [block] = [t for t in api.get(READ, headers=SERVICE).json()["tasks"] if t["task_id"] == running["id"]]
    assert block["cause"] == "TimeoutError" and block["stop_id"] is None and block["failure_id"] is None
    assert api.post(path + "/status", json={**waiting, "health_impact": _link(held)}, headers=SERVICE).is_success
    linked = _read(api, held)
    assert linked["blocked_at"] == block["blocked_at"] and linked["failure_id"] == OPERATION["failure_id"]
    assert api.post(path + "/recover", json={"why": "its workflow ended"}, headers=SERVICE).is_success
    assert _read(api, held)["cause"] is None


def test_a_cancel_request_releases_the_wait_and_fences_an_in_flight_failure(
    api: TestClient,  # noqa: F811
    running: dict,
) -> None:
    path = f"/v1/tasks/{running['id']}"
    waiting = {"status": "running", "waiting_on": "sandbox", **SYSTEM_DOWN, "health_impact": _link(running)}
    held = api.post(path + "/status", json=waiting, headers=SERVICE).json()
    assert _read(api, held)["failure_id"] == OPERATION["failure_id"]
    assert api.post(path + "/cancel", json={}, headers=CALLER).is_success
    assert _read(api, held)["cause"] is None
    late = {"status": "failed", **SYSTEM_DOWN, "health_impact": _link(held)}
    assert api.post(path + "/status", json=late, headers=SERVICE).status_code == 409


def test_a_resumed_wait_cannot_be_restored_by_an_earlier_status_or_a_legacy_writer(
    api: TestClient,  # noqa: F811
    running: dict,
) -> None:
    path = f"/v1/tasks/{running['id']}/status"
    waiting = {"status": "running", "waiting_on": "sandbox", **SYSTEM_DOWN, "health_impact": _link(running)}
    held = api.post(path, json=waiting, headers=SERVICE).json()
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE tasks.task SET status = 'running', waiting_on = NULL, reason_kind = NULL, reason_facts = NULL "
            "WHERE id = %s",
            (held["id"],),
        )
        assert conn.execute(
            "SELECT released_at IS NOT NULL FROM tasks.health_impact WHERE task_id = %s", (held["id"],)
        ).fetchone() == (True,)
    assert api.post(path, json={**waiting, "health_impact": _link(held)}, headers=SERVICE).status_code == 409
    assert _read(api, held)["cause"] is None


def test_two_operations_on_one_stop_leave_one_current_block(api: TestClient, running: dict) -> None:  # noqa: F811
    path = f"/v1/tasks/{running['id']}/status"
    first = {"status": "failed", **SYSTEM_DOWN, "health_impact": _link(running)}
    failed = api.post(path, json=first, headers=SERVICE).json()
    stop = _read(api, failed)["stop_id"]
    second = {
        **_link(failed),
        "failure_id": "execution:2",
        "scoped_key": "worker:planner",
        "cause": "PlannerUnavailable",
    }
    body = {**first, "reason_kind": "run_error", "reason_facts": {"cause": second["cause"]}, "health_impact": second}
    assert api.post(path, json=body, headers=SERVICE).is_success
    current = _read(api, failed)
    assert current["failure_id"] == "execution:2" and current["stop_id"] == stop
    with db.connect() as conn:
        assert conn.execute(
            "SELECT failure_id, released_at IS NULL FROM tasks.health_impact WHERE task_id = %s ORDER BY failure_id",
            (failed["id"],),
        ).fetchall() == [("execution:1", False), ("execution:2", True)]


@pytest.mark.parametrize(
    ("bad", "code"), [({"failure_id": ""}, 422), ({"revision": "1"}, 422), ({"cause": "ServiceLost"}, 409)]
)
def test_a_bad_link_leaves_the_task_and_stop_unchanged(
    api: TestClient,  # noqa: F811
    running: dict,
    bad: dict,
    code: int,
) -> None:
    path = f"/v1/tasks/{running['id']}/status"
    body = {"status": "failed", **SYSTEM_DOWN, "health_impact": {**_link(running), **bad}}
    assert api.post(path, json=body, headers=SERVICE).status_code == code
    assert _read(api, running)["revision"] == running["status_revision"]
    with db.connect() as conn:
        assert conn.execute("SELECT 1 FROM tasks.stop WHERE task_id = %s", (running["id"],)).fetchone() is None


@pytest.mark.parametrize("status", ["blocked", "failed"])
def test_a_missing_record_cannot_hide_a_block(api: TestClient, running: dict, status: str) -> None:  # noqa: F811
    # An old task writer knows the cause but neither the link nor the revision.
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE tasks.task SET status = %s, reason_kind = 'run_system_down', "
            """reason_facts = '{"cause": "TimeoutError"}' WHERE id = %s""",
            (status, running["id"]),
        )
    [block] = [t for t in api.get(READ, headers=SERVICE).json()["tasks"] if t["task_id"] == running["id"]]
    assert block["cause"] == "TimeoutError" and block["scoped_key"] is None
    assert block["revision"] == running["status_revision"] + 1


def test_a_new_cause_releases_the_link_and_the_old_operation_cannot_take_it_back(
    api: TestClient,  # noqa: F811
    running: dict,
) -> None:
    path = f"/v1/tasks/{running['id']}/status"
    body = {"status": "failed", **SYSTEM_DOWN, "health_impact": _link(running)}
    assert api.post(path, json=body, headers=SERVICE).is_success
    changed = api.post(path, json={"status": "failed", **OUT_OF_TURNS}, headers=SERVICE).json()
    assert _read(api, changed)["cause"] is None
    assert api.post(path, json={**body, "health_impact": _link(changed)}, headers=SERVICE).status_code == 409
    assert _read(api, changed)["revision"] == changed["status_revision"]
    with db.connect() as conn:
        assert conn.execute("SELECT cause FROM tasks.stop WHERE task_id = %s", (running["id"],)).fetchall() == [
            ("max_turns",)
        ]


@pytest.mark.parametrize(
    ("suffix", "body", "headers"), [("/status", {"status": "closed"}, SERVICE), ("/cancel", {}, CALLER)]
)
def test_a_task_that_ends_releases_its_block(
    api: TestClient,  # noqa: F811
    running: dict,
    suffix: str,
    body: dict,
    headers: dict,
) -> None:
    path = f"/v1/tasks/{running['id']}"
    failed = {"status": "failed", **SYSTEM_DOWN, "health_impact": _link(running)}
    assert api.post(path + "/status", json=failed, headers=SERVICE).is_success
    assert api.post(path + suffix, json=body, headers=headers).is_success
    assert _read(api, running)["cause"] is None


@pytest.mark.parametrize("hold", ["budget", "review", "operator_review", "workflow_change"])
def test_a_hold_for_a_person_is_not_a_block(api: TestClient, running: dict, hold: str) -> None:  # noqa: F811
    body = {"status": "running", "waiting_on": hold, **SYSTEM_DOWN, "health_impact": _link(running)}
    assert api.post(f"/v1/tasks/{running['id']}/status", json=body, headers=SERVICE).is_success
    assert _read(api, running)["cause"] is None


@pytest.mark.parametrize("headers", [CALLER, {**SERVICE, "X-MH-Role": "admin", "X-MH-Actor": "ops"}])
def test_only_services_supply_and_read_links(api: TestClient, running: dict, headers: dict) -> None:  # noqa: F811
    body = {"status": "failed", **SYSTEM_DOWN, "health_impact": _link(running)}
    assert api.post(f"/v1/tasks/{running['id']}/status", json=body, headers=headers).status_code == 403
    assert api.get(READ, headers=headers).status_code == 403
    assert _read(api, running)["cause"] is None


def test_the_task_client_batches_rechecks_and_discovers_new_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TaskClient("http://tasks.test", "key")
    sent = Mock(return_value={"tasks": [{"task_id": "t"}]})
    monkeypatch.setattr(client, "_call", sent)
    ids = [str(i) for i in range(NAMED_AT_ONCE)]
    assert client.health_impact() == [{"task_id": "t"}]
    assert client.health_impact(ids + ["last"]) == [{"task_id": "t"}, {"task_id": "t"}]
    assert client.health_impact([]) == []
    assert sent.call_args_list == [
        call("GET", READ),
        call("GET", READ, params={"ids": ",".join(ids)}),
        call("GET", READ, params={"ids": "last"}),
    ]
