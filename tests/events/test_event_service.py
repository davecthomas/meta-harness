import asyncio
import contextlib
import logging
import socket
import threading
import time
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterator
from typing import Any

import pytest
import uvicorn
from fastapi.testclient import TestClient

from meta_harness import cli, db, migrations, problems, remote, work
from meta_harness.events import service, store
from meta_harness.events.client import EventClient, new_event
from meta_harness.events.service import create_app

pytestmark = pytest.mark.db


@pytest.fixture(scope="module", autouse=True)
def migrated():
    try:
        with db.connect() as conn:
            migrations.apply(conn)
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


KEYS = {"test-service-key": "test"}
AUTH = {"Authorization": "Bearer test-service-key"}


@pytest.fixture(autouse=True)
def _service_key(monkeypatch) -> None:
    """The event client sends the service key from its environment."""
    monkeypatch.setenv("MH_SERVICE_KEY", "test-service-key")


def test_every_route_but_health_takes_a_service_key(monkeypatch):
    """Events hold run prompts, and an appended event is taken as fact by the audit record and a goal's spend."""
    with TestClient(create_app(service_keys=KEYS)) as http:
        assert http.get("/health").status_code == 200
        wrong = {"Authorization": "Bearer not-a-key"}
        for headers in ({}, wrong):
            assert http.get("/v1/events", headers=headers).status_code == 401
            assert http.post("/v1/events", json={"events": []}, headers=headers).status_code == 401
            assert http.get("/v1/events/tail", headers=headers).status_code == 401
    monkeypatch.delenv("MH_SERVICE_KEYS", raising=False)
    with pytest.raises(RuntimeError, match="MH_SERVICE_KEYS is not set"):
        create_app()


@pytest.fixture
def run_id() -> str:
    return f"test-run-{uuid.uuid4().hex[:8]}"


def _ping(run_id: str, n: int, **fields) -> dict:
    return new_event("debug_ping", "test", {"n": n}, run_id=run_id, **fields)


def test_append_is_idempotent_on_event_id(run_id):
    with TestClient(create_app(service_keys=KEYS), headers=AUTH) as http:
        event = _ping(run_id, 1)
        first = http.post("/v1/events", json={"events": [event]}).json()["positions"]
        again = http.post("/v1/events", json={"events": [event]}).json()["positions"]
        assert first == again
        stored = http.get("/v1/events", params={"run_id": run_id}).json()["events"]
        assert len(stored) == 1


def test_the_event_log_accepts_both_problem_writers_and_rejects_a_bad_interval(run_id: str) -> None:
    reports: list[dict] = []

    def emit(kind: str, payload: dict, **fields: Any) -> None:
        reports.append(new_event(kind, "worker", payload, run_id=run_id, **fields))

    reporter = problems.Reporter("run service", emit)
    reporter.emit(logging.LogRecord("worker", logging.WARNING, "p", 1, "failed", (), None))
    [report] = reports
    old = new_event(
        problems.EVENT,
        "worker",
        {
            "service": "run service",
            "level": "WARNING",
            "signature": "sig",
            "template_signature": "tmpl",
            "message": "failed",
            "logger": "worker",
            "path": "p",
            "line": 1,
            "count": 1,
            "named": [],
        },
        schema_version=6,
        run_id=run_id,
    )
    with TestClient(create_app(service_keys=KEYS), headers=AUTH) as http:
        response = http.post("/v1/events", json={"events": [old, report, report]})
        first, second, retry = response.json()["positions"]
        assert first < second == retry
        stored = http.get("/v1/events", params={"run_id": run_id}).json()["events"]
        assert [e["schema_version"] for e in stored] == [6, 7]
        assert stored[1]["event_id"] == report["payload"]["observation_id"]
        future = "9999-12-31T00:00:00Z"
        assert http.post("/v1/events", json={"events": [{**old, "time_utc": future}]}).status_code == 422
        assert http.post("/v1/events", json={"events": [{**report, "time_utc": future}]}).status_code == 422
        report["payload"]["last_at"] = "9999-12-31T00:00:00Z"
        assert http.post("/v1/events", json={"events": [report]}).status_code == 422


def test_an_unknown_type_or_bad_payload_is_rejected_whole(run_id):
    with TestClient(create_app(service_keys=KEYS), headers=AUTH) as http:
        unknown = new_event("no_such_type", "test", {}, run_id=run_id)
        bad = new_event("debug_ping", "test", {"n": "one"}, run_id=run_id)
        assert http.post("/v1/events", json={"events": [_ping(run_id, 1), unknown]}).status_code == 422
        assert http.post("/v1/events", json={"events": [bad]}).status_code == 422
        assert http.get("/v1/events", params={"run_id": run_id}).json()["events"] == []


def test_read_filters_and_pages_in_position_order(run_id):
    with TestClient(create_app(service_keys=KEYS), headers=AUTH) as http:
        http.post("/v1/events", json={"events": [_ping(run_id, n) for n in range(1, 6)]})
        http.post("/v1/events", json={"events": [_ping("someone-else", 99)]})
        page = http.get("/v1/events", params={"run_id": run_id, "limit": 3}).json()
        assert [e["payload"]["n"] for e in page["events"]] == [1, 2, 3]
        rest = http.get("/v1/events", params={"run_id": run_id, "from_position": page["next_position"]}).json()
        assert [e["payload"]["n"] for e in rest["events"]] == [4, 5]


def test_read_since_a_time_leaves_out_what_came_before(run_id: str) -> None:
    from datetime import UTC, datetime, timedelta

    old = _ping(run_id, 1)
    old["time_utc"] = (datetime.now(UTC) - timedelta(days=8)).isoformat()
    with TestClient(create_app(service_keys=KEYS), headers=AUTH) as http:
        http.post("/v1/events", json={"events": [old, _ping(run_id, 2)]})
        since = (datetime.now(UTC) - timedelta(days=7)).isoformat()
        page = http.get("/v1/events", params={"run_id": run_id, "since": since}).json()
        assert [e["payload"]["n"] for e in page["events"]] == [2]


def test_the_goals_asked_about_are_given_with_each_candidate_a_run_of_theirs_started_on() -> None:
    """What the planner asks after a model is replaced (planner/model_swaps.py): a run is known from its start."""
    from datetime import UTC, datetime, timedelta

    from meta_harness.run_service import run_provenance

    mine, other = f"g-{uuid.uuid4().hex[:8]}", f"g-{uuid.uuid4().hex[:8]}"
    opus, sonnet = "harness:pi-lean/claude:claude-opus-5-5", "harness:pi-careful/claude:claude-sonnet-5-5"
    now = datetime.now(UTC)

    def started(goal: str, candidate: str, attempt: int, at: datetime = now) -> store.NewEvent:
        task = f"t-{goal}"
        origin = run_provenance.TaskOrigin(task_id=task, goal_id=goal)
        made = run_provenance.build(origin, f"{task}:run-{attempt}", "task", candidate, "repo-task-v7", "standard")
        return store.NewEvent(uuid.uuid4(), run_provenance.EVENT_TYPE, 1, at, "run", task_id=task, payload=made)

    with db.connect(autocommit=True) as conn:
        store.sync_registry(conn)
        store.append(
            conn,
            [
                started(mine, opus, 1),
                started(mine, opus, 2),
                started(mine, sonnet, 3, now - timedelta(days=8)),
                started(other, sonnet, 1),
                store.NewEvent(**_parsed(_ping("a-run", 1, tags={"goal_id": mine}))),
            ],
        )
        week = now - timedelta(days=7)

        assert store.started_on(conn, [mine], week) == [(mine, opus)], "each pair once, and only a run's start"
        assert sorted(store.started_on(conn, [mine, other], now - timedelta(days=9))) == sorted(
            [(mine, opus), (mine, sonnet), (other, sonnet)]
        ), "every goal asked about, from the time given"
        assert store.started_on(conn, [], week) == []
        # The store holds a console user to the goals they may read, as it does for every read.
        with work.Work.from_request("ana@example.com", "user").run():
            assert store.started_on(conn, [mine], week) == []


def test_the_outbox_drops_only_the_rejected_event(run_id):
    with _Server() as server:
        client = EventClient(server.url, source="test")
        client.emit("debug_ping", {"n": 1}, run_id=run_id)
        client.emit("debug_ping", {"n": "bad"}, run_id=run_id)
        client.emit("debug_ping", {"n": 3}, run_id=run_id)
        assert client.flush(10)
        stored = client.read(run_id=run_id)["events"]
        client.close()
        assert [e["payload"]["n"] for e in stored] == [1, 3]
        assert client.rejected == 1


def test_a_late_commit_reaches_the_tail(run_id):
    """A row that commits after a higher position is re-read from the window, not lost."""
    with _Server() as server:
        reader = server.tail(run_id)
        with db.connect() as early, db.connect() as late:
            early_tx = early.transaction()
            early_tx.__enter__()
            store.append(early, [store.NewEvent(**_parsed(_ping(run_id, 1)))])
            store.append(late, [store.NewEvent(**_parsed(_ping(run_id, 2)))])
            late.commit()
            _wait_for(lambda: reader.received == [2])
            early_tx.__exit__(None, None, None)
            early.commit()
        _wait_for(lambda: sorted(reader.received) == [1, 2])


def test_tail_keeps_going_across_an_event_service_restart(run_id):
    port = _free_port()
    with _Server(port) as server:
        # Not this server's reader: it outlives this server, and the next one stops it.
        reader = _Tail(server.url, run_id)
        producer = EventClient(server.url, source="test")
        for n in range(1, 4):
            producer.emit("debug_ping", {"n": n}, run_id=run_id)
        assert producer.flush(10)
        _wait_for(lambda: reader.received == [1, 2, 3])
    # The event service has stopped and ended the reader's stream. The outbox holds these until it is back.
    for n in range(4, 7):
        producer.emit("debug_ping", {"n": n}, run_id=run_id)
    time.sleep(1)
    with _Server(port) as again:
        again.readers.append(reader)
        assert producer.flush(30)
        _wait_for(lambda: reader.received == [1, 2, 3, 4, 5, 6], timeout=30)
        producer.close()
    assert reader.streams == 2, "4 to 6 came on a second stream, so the reader reconnected"


async def test_an_open_stream_with_nothing_new_says_so_and_reads_no_log(run_id, monkeypatch):
    monkeypatch.setattr(service, "KEEPALIVE_SECONDS", 0.02)
    reads = _counted_reads(monkeypatch)
    async with _stream(run_id) as (_, lines):
        opened = [await anext(lines) for _ in range(6)]
    assert opened == [": tail open\n\n", *[": keepalive\n\n"] * 5]
    assert len(reads) == 1, "it read the log as it opened, and not again for any line"


async def test_a_commit_while_a_stream_reads_the_log_is_read_next(run_id, monkeypatch):
    """The stream hears of it before it waits for news, and with no keepalive due nothing else would wake it."""
    monkeypatch.setattr(service, "KEEPALIVE_SECONDS", 3600.0)
    async with _stream(run_id) as (signal, lines):

        def commit_meanwhile(n: int) -> None:
            if n == 1:
                before = signal.heard
                _commit(run_id, 1)
                _wait_for(lambda: signal.heard > before)

        reads = _counted_reads(monkeypatch, commit_meanwhile)
        assert await anext(lines) == ": tail open\n\n"
        assert '"n": 1' in await asyncio.wait_for(anext(lines), 10)
    assert len(reads) == 2


async def test_a_commit_while_the_service_hears_of_none_reaches_the_stream_once_it_hears_again(
    run_id, monkeypatch, caplog
):
    monkeypatch.setattr(service, "KEEPALIVE_SECONDS", 3600.0)
    read = asyncio.Event()
    loop = asyncio.get_running_loop()
    _counted_reads(monkeypatch, lambda n: loop.call_soon_threadsafe(read.set))
    async with _stream(run_id) as (_, lines):
        assert await anext(lines) == ": tail open\n\n"
        following = asyncio.create_task(anext(lines))
        await read.wait()
        with db.connect(autocommit=True) as conn:
            conn.execute(
                "SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity "
                "WHERE datname = current_database() AND query = %s",
                (f"LISTEN {store.NOTIFY_CHANNEL}",),
            )
        _commit(run_id, 1)
        assert '"n": 1' in await asyncio.wait_for(following, 10)
    [lost] = [r for r in caplog.records if r.name == service.log.name]
    assert lost.levelno == logging.WARNING and "connects again" in lost.getMessage()


def test_neither_a_read_nor_the_tail_sends_the_providers_id_for_an_answer(run_id):
    """The row keeps it. A reader gets the rest of the call, and the gateway's request id finds its record."""
    call = {"request_id": "a" * 32, "model_version": "claude-haiku-4-5-20251001", "response_id": "msg_1"}
    kept = {key: value for key, value in call.items() if key != "response_id"}
    with _Server() as server:
        tail = server.tail(run_id, pick=lambda e: e["payload"])
        producer = EventClient(server.url, source="test")
        producer.emit("model_call", {"latency_ms": 5, **call}, run_id=run_id)
        producer.emit("review_submitted", {"summary": "Fine.", "call": call}, run_id=run_id)
        producer.emit("plan_summarized", {"summary": "Two tasks.", "call": call}, run_id=run_id)
        producer.emit("model_call", {"latency_ms": 6}, run_id=run_id)
        assert producer.flush(10)
        _wait_for(lambda: len(tail.received) == 4)
        read = [e["payload"] for e in producer.read(run_id=run_id)["events"]]
        producer.close()
    assert tail.received == read
    assert read[0] == {"latency_ms": 5, **kept} and read[3] == {"latency_ms": 6}
    assert [payload["call"] for payload in read[1:3]] == [kept, kept]
    with db.connect() as conn:
        rows = conn.execute("SELECT payload::text FROM events.event WHERE run_id = %s", (run_id,)).fetchall()
    assert sum("msg_1" in payload for (payload,) in rows) == 3


def test_a_stream_asked_for_what_changed_sends_only_that_and_one_not_asked_is_as_before(run_id):
    """`shown=true` on the tail: the events that change something a page shows, each with its kinds."""
    with _Server() as server:
        told = server.tail(run_id, pick=lambda e: e, shown="true")
        every = server.tail(run_id, pick=lambda e: e["event_type"])
        producer = EventClient(server.url, source="test")
        producer.emit("debug_ping", {"n": 1}, run_id=run_id)
        producer.emit("kill_switch_changed", {"engaged": True, "reason": "a test"}, run_id=run_id)
        producer.emit("tool_call", {}, run_id=run_id)
        assert producer.flush(10)
        _wait_for(lambda: len(every.received) == 3 and len(told.received) == 1)
        producer.close()
    assert every.received == ["debug_ping", "kill_switch_changed", "tool_call"]
    [changed] = told.received
    assert changed["event_type"] == "kill_switch_changed" and changed["changes"] == ["config"]
    assert "payload" not in changed and "payload" in store.COLUMNS


# Helpers


class _Connected:
    """A request whose caller stays."""

    async def is_disconnected(self) -> bool:
        return False


@contextlib.asynccontextmanager
async def _stream(run_id: str) -> AsyncIterator[tuple[service.CommitSignal, AsyncGenerator[str]]]:
    """One run's tail as the event service makes it, line by line, once the service hears of each commit."""
    app = create_app(service_keys=KEYS)
    async with app.router.lifespan_context(app):
        signal: service.CommitSignal = app.state.signal
        await signal.wait(0, 10)
        lines = service._tail(app, _Connected(), {"run_id": run_id}, 0, work.Work.for_deployment("a test"))
        try:
            yield signal, lines
        finally:
            await lines.aclose()


def _counted_reads(monkeypatch: pytest.MonkeyPatch, after: Callable[[int], object] = lambda n: None) -> list[int]:
    """The reads of the log the service makes from now on, numbered from 1. after: what each does once it has read."""
    reads: list[int] = []
    real = store.read

    def read(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        found = real(*args, **kwargs)
        reads.append(len(reads) + 1)
        after(reads[-1])
        return found

    monkeypatch.setattr(store, "read", read)
    return reads


def _commit(run_id: str, n: int) -> None:
    """Stores an event over a connection of its own, as another copy of the service does."""
    with db.connect() as conn:
        store.append(conn, [store.NewEvent(**_parsed(_ping(run_id, n)))])
        conn.commit()


class _Server:
    """The event service on a real port, in a thread, so a test can stop and restart it. It is served as production
    serves it (cli.GRACE_SECONDS). It stops at once: it stops its readers, ends every open stream as a restart does, and
    waits for its thread to end."""

    def __init__(self, port: int | None = None) -> None:
        self.port = port or _free_port()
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
        # The readers this server stops when it stops.
        self.readers: list[_Tail] = []

    def __enter__(self) -> "_Server":
        self.thread.start()
        _wait_for(lambda: self.server.started, timeout=10)
        return self

    def tail(self, run_id: str, pick: Callable[[dict[str, Any]], Any] | None = None, **asked: str) -> "_Tail":
        """A reader of this server's tail, which the server stops when it stops."""
        reader = _Tail(self.url, run_id, pick, **asked)
        self.readers.append(reader)
        return reader

    def __exit__(self, *exc: object) -> None:
        for reader in self.readers:
            reader.stop()
        self._end_streams()
        self.server.should_exit = True
        self.thread.join(10)
        ended = [reader.join() for reader in self.readers]
        if exc[0] is None:
            assert not self.thread.is_alive(), "the event service did not stop"
            assert all(ended), "a tail reader did not stop"

    def _end_streams(self) -> None:
        """Closes every open connection now, as a restart or a lost network ends a stream. Without this the
        server waits for each stream to end, for as long as cli.GRACE_SECONDS lets it."""
        ended = threading.Event()

        def end() -> None:
            for connection in list(self.server.server_state.connections):
                connection.transport.close()
            ended.set()

        # On the server's own loop: its connections are not safe to touch from this thread.
        self.server.servers[0].get_loop().call_soon_threadsafe(end)
        assert ended.wait(5), "the event service did not end its streams"


class _Stopped(Exception):
    """The reader was stopped, so it opens no stream again."""


class _Tail:
    """A reader of the event service's tail in a thread, as a page or a service keeps one open. Each event it reads
    goes into `received` through pick (the payload's n by default). `streams` counts the streams it opened."""

    def __init__(
        self, url: str, run_id: str, pick: Callable[[dict[str, Any]], Any] | None = None, **asked: str
    ) -> None:
        self.client = EventClient(url)
        self.received: list[Any] = []
        self.streams = 0
        self.stopped = threading.Event()
        self.pick = pick or (lambda event: event["payload"]["n"])
        opened = self.client.http.lines

        def lines(path: str, **kwargs: Any) -> Iterator[str]:
            if self.stopped.is_set():
                raise _Stopped
            for n, line in enumerate(opened(path, **kwargs)):
                self.streams += n == 0
                yield line

        self.client.http.lines = lines
        self.thread = threading.Thread(target=self._follow, args=(run_id, asked), daemon=True)
        self.thread.start()
        _wait_for(lambda: self.streams == 1)

    def _follow(self, run_id: str, asked: dict[str, str]) -> None:
        try:
            for event in self.client.tail(run_id=run_id, **asked):
                self.received.append(self.pick(event))
        except _Stopped:
            return

    def stop(self) -> None:
        """Opens no stream again: the reader ends when its open stream does."""
        self.stopped.set()

    def join(self) -> bool:
        """Waits for the reader to end, then closes its client. True when it ended."""
        self.thread.join(5)
        self.client.close()
        return not self.thread.is_alive()


def _parsed(event: dict) -> dict:
    from datetime import datetime

    return {**event, "event_id": uuid.UUID(event["event_id"]), "time_utc": datetime.fromisoformat(event["time_utc"])}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_for(condition, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.05)
    raise AssertionError("timed out waiting")


def test_a_refused_batch_is_dropped_with_what_to_do_and_later_events_still_go(monkeypatch, caplog):
    """A wrong service key made the outbox send one batch forever, and log that the service was unreachable."""
    import httpx

    from meta_harness.events import client as events_client

    asked: list[int] = []
    answers = [401, 200]

    def handle(request: httpx.Request) -> httpx.Response:
        status = answers[0] if len(asked) == 0 else answers[-1]
        asked.append(status)
        return httpx.Response(status, json={"detail": "unknown API key"} if status == 401 else {"positions": [1]})

    made = EventClient("http://events.test", source="test")
    made.http = remote.connect_sync("events", "http://events.test", transport=httpx.MockTransport(handle))

    with caplog.at_level("ERROR", logger=events_client.log.name):
        made.emit("debug_ping", {"n": 1})
        assert made.flush(5)
        made.emit("debug_ping", {"n": 2})
        assert made.flush(5)
    made.close()

    assert asked == [401, 200], "the refused batch is sent once, and the next one is not held behind it"
    assert made.rejected == 1
    [line] = [r.getMessage() for r in caplog.records if "refused" in r.getMessage()]
    assert "with 401" in line and "MH_SERVICE_KEY" in line and "restart it" in line


def test_a_service_with_no_key_to_send_stops_at_startup_by_name(monkeypatch):
    from meta_harness.events.client import check_service_key

    monkeypatch.setenv("MH_SERVICE_KEYS", "svc:a-long-service-key")
    monkeypatch.delenv("MH_SERVICE_KEY", raising=False)
    with pytest.raises(RuntimeError, match="MH_SERVICE_KEY is not set while MH_SERVICE_KEYS is"):
        check_service_key()

    monkeypatch.setenv("MH_SERVICE_KEY", "a-long-service-key")
    check_service_key()
    # A local stack that sets no keys at all takes calls without one.
    monkeypatch.delenv("MH_SERVICE_KEYS")
    monkeypatch.delenv("MH_SERVICE_KEY")
    check_service_key()


def test_a_goals_stream_holds_its_own_events_and_its_tasks_events_from_now_on(run_id):
    goal, other, task = f"g-{uuid.uuid4().hex[:8]}", f"g-{uuid.uuid4().hex[:8]}", f"t-{uuid.uuid4().hex[:8]}"
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, max_usd, status, title, description) "
            "VALUES (%s, 'test', %s, 'o/r', 'fix', %s, 1, 'queued', 'A task', 'A task')",
            (task, f"ref-{task}", goal),
        )
    try:
        with TestClient(create_app(service_keys=KEYS), headers=AUTH) as http:
            http.post(
                "/v1/events",
                json={
                    "events": [
                        new_event("debug_ping", "test", {"n": 1}, run_id=run_id, tags={"goal_id": goal}),
                        new_event("debug_ping", "test", {"n": 2}, run_id=run_id, tags={"goal_id": other}),
                        # A run's event names its task, not the goal: it is the goal's all the same.
                        new_event("debug_ping", "test", {"n": 3}, run_id=run_id, task_id=task),
                    ]
                },
            )
            mine = http.get("/v1/events", params={"goal_id": goal, "run_id": run_id}).json()["events"]
            assert [e["payload"]["n"] for e in mine] == [1, 3]
            both = http.get("/v1/events", params={"goal_id": f"{goal},{other}", "run_id": run_id}).json()["events"]
            assert [e["payload"]["n"] for e in both] == [1, 2, 3]
    finally:
        with db.connect(autocommit=True) as conn:
            conn.execute("DELETE FROM tasks.task WHERE id = %s", (task,))
