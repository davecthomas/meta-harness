"""Open SSE tails stop promptly when a user is deprovisioned or loses role access."""

import json
import threading
import time
import uuid
from typing import Any

import httpx
import pytest
import uvicorn

from meta_harness import cli, db
from meta_harness.events import service as events_service
from meta_harness.events.client import EventClient, new_event
from meta_harness.events.service import create_app
import goal_rows

from .test_event_service import AUTH, KEYS, _free_port, _service_key, _wait_for, migrated  # noqa: F401

pytestmark = pytest.mark.db


def _email(name: str) -> str:
    return f"{name}-{uuid.uuid4().hex[:6]}@example.com"


def _db_role(role: str) -> tuple[str, bool]:
    return ("admin" if role == "admin" else "user"), role == "muxxy_dev"


def _seed_user(email: str, role: str = "user", status: str = "active") -> None:
    kept, muxxy_dev = _db_role(role)
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.console_user (email, role, muxxy_dev, status, invited_by) "
            "VALUES (%s, %s, %s, %s, 'root@example.com') "
            "ON CONFLICT (email) DO UPDATE SET role = EXCLUDED.role, muxxy_dev = EXCLUDED.muxxy_dev, "
            "status = EXCLUDED.status",
            (email.lower(), kept, muxxy_dev, status),
        )


def _set_user(email: str, *, role: str | None = None, status: str | None = None) -> None:
    with db.connect(autocommit=True) as conn:
        if role is not None:
            kept, muxxy_dev = _db_role(role)
            conn.execute(
                "UPDATE planner.console_user SET role = %s, muxxy_dev = %s WHERE email = %s",
                (kept, muxxy_dev, email.lower()),
            )
        if status is not None:
            conn.execute("UPDATE planner.console_user SET status = %s WHERE email = %s", (status, email.lower()))


class _LiveTail:
    """Opens one raw SSE GET /v1/events/tail request in a background thread without auto-reconnecting."""

    def __init__(self, url: str, headers: dict[str, str], params: dict[str, Any]) -> None:
        self.url = url
        self.headers = headers
        self.params = params
        self.events: list[dict[str, Any]] = []
        self.status: int | None = None
        self.opened = threading.Event()
        self.closed = threading.Event()
        self.error: Exception | None = None
        self._stop = threading.Event()
        self._client = httpx.Client(timeout=httpx.Timeout(10.0, read=None))
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            with self._client.stream(
                "GET", f"{self.url}/v1/events/tail", headers=self.headers, params=self.params
            ) as r:
                self.status = r.status_code
                if r.status_code != 200:
                    self.opened.set()
                    return
                for line in r.iter_lines():
                    if self._stop.is_set():
                        return
                    if line == ": tail open":
                        self.opened.set()
                    elif line.startswith("data: "):
                        self.events.append(json.loads(line[6:]))
        except Exception as err:  # noqa: BLE001
            if not self._stop.is_set():
                self.error = err
            self.opened.set()
        finally:
            self.closed.set()

    def stop(self) -> None:
        self._stop.set()
        self._client.close()
        self._thread.join(5)


class _EventServer:
    def __init__(self) -> None:
        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.server = uvicorn.Server(
            uvicorn.Config(
                create_app(service_keys=KEYS),
                host="127.0.0.1",
                port=self.port,
                log_level="warning",
                timeout_graceful_shutdown=cli.GRACE_SECONDS,
            )
        )
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.tails: list[_LiveTail] = []

    def __enter__(self) -> "_EventServer":
        self.thread.start()
        _wait_for(lambda: self.server.started, timeout=10)
        return self

    def open_tail(self, user: str, role: str, **params: Any) -> _LiveTail:
        headers = {**AUTH, "X-MH-Actor": user, "X-MH-Role": role}
        tail = _LiveTail(self.url, headers, params)
        self.tails.append(tail)
        assert tail.opened.wait(5), "tail did not open"
        return tail

    def emit(self, *events: dict[str, Any]) -> None:
        client = EventClient(self.url, source="test")
        try:
            client.append(list(events))
        finally:
            client.close()

    def __exit__(self, *exc: object) -> None:
        for tail in self.tails:
            tail.stop()
        ended = threading.Event()

        def close_all() -> None:
            for conn in list(self.server.server_state.connections):
                conn.transport.close()
            ended.set()

        self.server.servers[0].get_loop().call_soon_threadsafe(close_all)
        ended.wait(5)
        self.server.should_exit = True
        self.thread.join(10)


def test_deprovisioned_users_open_sse_stream_closes_and_gets_no_later_events():
    ana, bo = _email("ana"), _email("bo")
    _seed_user(ana, role="user", status="active")
    _seed_user(bo, role="user", status="active")
    run, ana_goal, bo_goal = f"run-{uuid.uuid4().hex[:8]}", f"g-{uuid.uuid4().hex[:12]}", f"g-{uuid.uuid4().hex[:12]}"
    with db.connect(autocommit=True) as conn:
        goal_rows.insert(conn, ana, goal_id=ana_goal)
        goal_rows.insert(conn, bo, goal_id=bo_goal)

    with _EventServer() as server:
        # Mixed case actor header verifies case-insensitive matching against console_user.
        ana_tail = server.open_tail(ana.upper(), "user", run_id=run)
        bo_tail = server.open_tail(bo, "user", run_id=run)
        assert ana_tail.status == 200 and bo_tail.status == 200

        server.emit(
            new_event("debug_ping", "test", {"n": 1}, run_id=run, tags={"goal_id": ana_goal}),
            new_event("debug_ping", "test", {"n": 2}, run_id=run, tags={"goal_id": bo_goal}),
        )
        _wait_for(lambda: [e["payload"]["n"] for e in ana_tail.events] == [1])
        _wait_for(lambda: [e["payload"]["n"] for e in bo_tail.events] == [2])

        _set_user(ana, status="deprovisioned")
        server.emit(
            new_event("user_deprovisioned", "test", {"email": ana}),
            new_event("debug_ping", "test", {"n": 3}, run_id=run, tags={"goal_id": ana_goal}),
            new_event("debug_ping", "test", {"n": 4}, run_id=run, tags={"goal_id": bo_goal}),
        )

        assert ana_tail.closed.wait(3), "deprovisioned user's SSE stream did not close"
        _wait_for(lambda: [e["payload"]["n"] for e in bo_tail.events] == [2, 4])
        assert not bo_tail.closed.is_set(), "unaffected user's SSE stream closed"
        assert [e["payload"]["n"] for e in ana_tail.events] == [1], "deprovisioned user received post-revocation event"

        reopen = server.open_tail(ana, "user", run_id=run)
        assert reopen.status == 403, "already-deprovisioned user must be refused on new stream open"


def test_demoted_admins_open_sse_stream_closes_and_reconnect_gets_regular_scope():
    ada, carol = _email("ada"), _email("carol")
    _seed_user(ada, role="admin", status="active")
    _seed_user(carol, role="admin", status="active")
    run, ada_goal = f"run-{uuid.uuid4().hex[:8]}", f"g-{uuid.uuid4().hex[:12]}"
    with db.connect(autocommit=True) as conn:
        goal_rows.insert(conn, ada, goal_id=ada_goal)

    with _EventServer() as server:
        ada_raw = server.open_tail(ada, "admin", run_id=run)
        ada_shown = server.open_tail(ada.upper(), "admin", run_id=run, shown="true")
        carol_raw = server.open_tail(carol, "admin", run_id=run)

        admin_before = {"signature": "meta_harness.planner:a", "state": "filed", "from": "fixing", "reason": "x"}
        server.emit(new_event("health_problem_changed", "test", admin_before, run_id=run))
        _wait_for(lambda: len(ada_raw.events) == 1 and len(ada_shown.events) == 1 and len(carol_raw.events) == 1)

        _set_user(ada, role="user")
        admin_after = {"signature": "meta_harness.planner:b", "state": "filed", "from": "fixing", "reason": "y"}
        server.emit(
            new_event("user_role_changed", "test", {"email": ada, "from": "admin", "to": "user"}),
            new_event("health_problem_changed", "test", admin_after, run_id=run),
        )

        assert ada_raw.closed.wait(3), "demoted admin's raw SSE stream did not close"
        assert ada_shown.closed.wait(3), "demoted admin's shown SSE stream did not close"
        _wait_for(lambda: len(carol_raw.events) == 2)
        assert not carol_raw.closed.is_set(), "other admin's SSE stream closed"
        assert len(ada_raw.events) == 1 and len(ada_shown.events) == 1, "demoted admin received post-demotion event"

        # Reconnecting as regular user (or even with a stale admin header) gets regular-user scope only.
        reconnected_user = server.open_tail(ada, "user", run_id=run, from_position=-1)
        reconnected_stale_admin = server.open_tail(ada, "admin", run_id=run, from_position=-1)
        assert reconnected_user.status == 200 and reconnected_stale_admin.status == 200

        admin_later = {"signature": "meta_harness.planner:c", "state": "filed", "from": "fixing", "reason": "z"}
        server.emit(
            new_event("health_problem_changed", "test", admin_later, run_id=run),
            new_event("debug_ping", "test", {"n": 9}, run_id=run, tags={"goal_id": ada_goal}),
        )
        _wait_for(lambda: [e["event_type"] for e in reconnected_user.events] == ["debug_ping"])
        _wait_for(lambda: [e["event_type"] for e in reconnected_stale_admin.events] == ["debug_ping"])
        assert all(e["event_type"] != "health_problem_changed" for e in reconnected_user.events)
        assert all(e["event_type"] != "health_problem_changed" for e in reconnected_stale_admin.events)


def test_demoted_muxxy_dev_open_sse_stream_closes_and_reconnect_gets_regular_scope():
    dev1, dev2 = _email("dev1"), _email("dev2")
    _seed_user(dev1, role="muxxy_dev", status="active")
    _seed_user(dev2, role="muxxy_dev", status="active")
    run = f"run-{uuid.uuid4().hex[:8]}"
    dev1_goal, sys_goal = f"g-{uuid.uuid4().hex[:12]}", f"g-{uuid.uuid4().hex[:12]}"
    with db.connect(autocommit=True) as conn:
        goal_rows.insert(conn, dev1, goal_id=dev1_goal)
        goal_rows.insert(conn, "system", goal_id=sys_goal, audience="sysadmin")

    with _EventServer() as server:
        dev1_raw = server.open_tail(dev1, "muxxy_dev", run_id=run)
        dev1_shown = server.open_tail(dev1.upper(), "muxxy_dev", run_id=run, shown="true")
        dev2_raw = server.open_tail(dev2, "muxxy_dev", run_id=run)

        server.emit(new_event("needs_changed", "test", {"goal_id": sys_goal}, run_id=run, tags={"goal_id": sys_goal}))
        _wait_for(lambda: len(dev1_raw.events) == 1 and len(dev1_shown.events) == 1 and len(dev2_raw.events) == 1)

        _set_user(dev1, role="user")
        server.emit(
            new_event("user_role_changed", "test", {"email": dev1, "from": "muxxy_dev", "to": "user"}),
            new_event("needs_changed", "test", {"goal_id": sys_goal}, run_id=run, tags={"goal_id": sys_goal}),
        )

        assert dev1_raw.closed.wait(3), "demoted muxxy_dev's raw SSE stream did not close"
        assert dev1_shown.closed.wait(3), "demoted muxxy_dev's shown SSE stream did not close"
        _wait_for(lambda: len(dev2_raw.events) == 2)
        assert not dev2_raw.closed.is_set(), "other muxxy_dev's SSE stream closed"
        assert len(dev1_raw.events) == 1 and len(dev1_shown.events) == 1, "demoted muxxy_dev got post-demotion event"

        # Reconnecting as regular user (or with a stale muxxy_dev header) gets regular-user scope only.
        reconnected_user = server.open_tail(dev1, "user", run_id=run, from_position=-1)
        reconnected_stale_dev = server.open_tail(dev1, "muxxy_dev", run_id=run, from_position=-1)
        assert reconnected_user.status == 200 and reconnected_stale_dev.status == 200

        server.emit(
            new_event("needs_changed", "test", {"goal_id": sys_goal}, run_id=run, tags={"goal_id": sys_goal}),
            new_event("debug_ping", "test", {"n": 11}, run_id=run, tags={"goal_id": dev1_goal}),
        )
        _wait_for(lambda: [e["event_type"] for e in reconnected_user.events] == ["debug_ping"])
        _wait_for(lambda: [e["event_type"] for e in reconnected_stale_dev.events] == ["debug_ping"])
        assert all(e["event_type"] != "needs_changed" for e in reconnected_user.events)
        assert all(e["event_type"] != "needs_changed" for e in reconnected_stale_dev.events)


def test_demoted_admin_to_muxxy_dev_closes_open_sse_stream_and_reconnect_downgrades_to_muxxy_dev():
    ada = _email("ada")
    _seed_user(ada, role="admin", status="active")
    run, sys_goal = f"run-{uuid.uuid4().hex[:8]}", f"g-{uuid.uuid4().hex[:12]}"
    with db.connect(autocommit=True) as conn:
        goal_rows.insert(conn, "system", goal_id=sys_goal, audience="sysadmin")

    with _EventServer() as server:
        ada_admin = server.open_tail(ada, "admin", run_id=run)
        admin_before = {"signature": "meta_harness.planner:m1", "state": "filed", "from": "fixing", "reason": "x"}
        server.emit(new_event("health_problem_changed", "test", admin_before, run_id=run))
        _wait_for(lambda: len(ada_admin.events) == 1)

        _set_user(ada, role="muxxy_dev")
        admin_after = {"signature": "meta_harness.planner:m2", "state": "filed", "from": "fixing", "reason": "y"}
        server.emit(new_event("health_problem_changed", "test", admin_after, run_id=run))
        assert ada_admin.closed.wait(3), "admin demoted to muxxy_dev must close open SSE stream"
        assert len(ada_admin.events) == 1

        # Reconnecting with stale admin header downgrades to muxxy_dev: sees system goal, not admin-only health.
        reconnected = server.open_tail(ada, "admin", run_id=run, from_position=-1)
        assert reconnected.status == 200
        admin_later = {"signature": "meta_harness.planner:m3", "state": "filed", "from": "fixing", "reason": "z"}
        server.emit(
            new_event("health_problem_changed", "test", admin_later, run_id=run),
            new_event("debug_ping", "test", {"n": 12}, run_id=run, tags={"goal_id": sys_goal}),
        )
        _wait_for(lambda: [e["event_type"] for e in reconnected.events] == ["debug_ping"])
        assert all(e["event_type"] != "health_problem_changed" for e in reconnected.events)

        # A second demotion from muxxy_dev to user closes that downgraded stream too.
        _set_user(ada, role="user")
        server.emit(new_event("debug_ping", "test", {"n": 13}, run_id=run, tags={"goal_id": sys_goal}))
        assert reconnected.closed.wait(3), "downgraded muxxy_dev stream must close on second demotion to user"
        assert [e["payload"]["n"] for e in reconnected.events] == [12]


def test_promoting_a_user_or_changing_another_user_leaves_open_sse_streams_open():
    pat, dev, sam = _email("pat"), _email("dev"), _email("sam")
    _seed_user(pat, role="user", status="active")
    _seed_user(dev, role="muxxy_dev", status="active")
    _seed_user(sam, role="admin", status="active")
    run, pat_goal, dev_goal = f"run-{uuid.uuid4().hex[:8]}", f"g-{uuid.uuid4().hex[:12]}", f"g-{uuid.uuid4().hex[:12]}"
    with db.connect(autocommit=True) as conn:
        goal_rows.insert(conn, pat, goal_id=pat_goal)
        goal_rows.insert(conn, dev, goal_id=dev_goal)

    with _EventServer() as server:
        pat_tail = server.open_tail(pat, "user", run_id=run)
        dev_tail = server.open_tail(dev, "muxxy_dev", run_id=run)
        _set_user(pat, role="muxxy_dev")
        _set_user(dev, role="admin")
        _set_user(sam, status="deprovisioned")
        server.emit(
            new_event("user_role_changed", "test", {"email": pat, "from": "user", "to": "muxxy_dev"}),
            new_event("user_role_changed", "test", {"email": dev, "from": "muxxy_dev", "to": "admin"}),
            new_event("user_deprovisioned", "test", {"email": sam}),
            new_event("debug_ping", "test", {"n": 7}, run_id=run, tags={"goal_id": pat_goal}),
            new_event("debug_ping", "test", {"n": 8}, run_id=run, tags={"goal_id": dev_goal}),
        )
        _wait_for(lambda: [e["payload"]["n"] for e in pat_tail.events] == [7])
        _wait_for(lambda: [e["payload"]["n"] for e in dev_tail.events] == [8])
        assert not pat_tail.closed.is_set()
        assert not dev_tail.closed.is_set()


def test_deprovision_without_event_still_blocks_later_events_and_closes_stream():
    ana = _email("ana")
    _seed_user(ana, role="user", status="active")
    run, ana_goal = f"run-{uuid.uuid4().hex[:8]}", f"g-{uuid.uuid4().hex[:12]}"
    with db.connect(autocommit=True) as conn:
        goal_rows.insert(conn, ana, goal_id=ana_goal)

    with _EventServer() as server:
        ana_tail = server.open_tail(ana, "user", run_id=run)
        server.emit(new_event("debug_ping", "test", {"n": 1}, run_id=run, tags={"goal_id": ana_goal}))
        _wait_for(lambda: [e["payload"]["n"] for e in ana_tail.events] == [1])

        _set_user(ana, status="deprovisioned")
        # No user_deprovisioned event emitted; another goal event arrives and wakes the tail.
        server.emit(new_event("debug_ping", "test", {"n": 2}, run_id=run, tags={"goal_id": ana_goal}))
        assert ana_tail.closed.wait(3), "stream did not close on DB deprovision"
        assert [e["payload"]["n"] for e in ana_tail.events] == [1]


def test_idle_sse_stream_closes_at_poll_interval_when_deprovisioned_without_any_event(monkeypatch):
    monkeypatch.setattr(events_service, "POLL_SECONDS", 0.05)
    ana = _email("ana")
    _seed_user(ana, role="user", status="active")
    run = f"run-{uuid.uuid4().hex[:8]}"

    with _EventServer() as server:
        ana_tail = server.open_tail(ana, "user", run_id=run)
        _set_user(ana, status="deprovisioned")
        assert ana_tail.closed.wait(3), "idle stream did not close on poll after DB deprovision"
        assert ana_tail.events == []
        time.sleep(0.05)
        assert ana_tail.error is None
