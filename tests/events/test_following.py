"""A service's one way to hear the event log (events/following.py): the follower, and the check that it hears."""

import asyncio
import json
import logging
import time
import uuid
from collections.abc import AsyncGenerator, Collection
from typing import Any

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, kept, migrations, passes, problems, remote
from meta_harness.events import following, types
from meta_harness.events.client import EventClient, new_event
from meta_harness.events.following import Follower
from meta_harness.health import scheduled

from .test_event_service import _free_port, _parsed, _Server, _wait_for


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(passes, "_statuses", {})
    monkeypatch.setattr(following, "_checked", None)
    kept.reset()
    yield
    kept.reset()


def _event(event_type: str = "issue_closed", goal: str | None = "g-1", **fields: Any) -> dict:
    return {"event_id": uuid.uuid4().hex, "event_type": event_type, "goal_id": goal, "payload": {}, **fields}


@pytest.fixture
def migrated() -> None:
    try:
        with db.connect() as conn:
            migrations.apply(conn)
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


class Clock:
    """The follower's clock, which a test moves on."""

    def __init__(self) -> None:
        self.ahead = 0.0

    def monotonic(self) -> float:
        return time.monotonic() + self.ahead


class Log:
    """The event service's stream, which a test writes line by line and may lose. A connection sends what is written
    after its start, and says first where it starts."""

    def __init__(self, newest: int = 0) -> None:
        self.newest = newest
        self.rows: list[tuple[int, dict]] = []
        self.asked: list[tuple[int, frozenset[str], float]] = []
        self.lines: asyncio.Queue[str | Exception] = asyncio.Queue()
        # Set while a connection has sent all that was written before it.
        self.open = asyncio.Event()

    def write(self, event: dict, position: int | None = None) -> dict:
        self.newest = max(self.newest, position or self.newest + 1)
        self.rows.append((position or self.newest, event))
        for line in (f"id: {position or self.newest}", "event: event", f"data: {json.dumps(event)}", ""):
            self.lines.put_nowait(line)
        return event

    def lose(self) -> None:
        self.open.clear()
        self.lines.put_nowait(remote.Unreachable("events", "GET /v1/events/tail"))

    async def read(self) -> None:
        """Waits until a connection has sent every line written so far, and the follower has taken each."""
        await self.open.wait()
        await self.lines.join()

    async def live(self, from_position: int, types: Collection[str], quiet: float) -> AsyncGenerator[str, None]:
        self.asked.append((from_position, frozenset(types), quiet))
        start = self.newest if from_position < 0 else from_position
        yield ": tail open"
        yield f"id: {start}"
        for position, event in self.rows if from_position >= 0 else []:
            if position > start:
                yield f"id: {position}"
                yield f"data: {json.dumps(event)}"
        self.open.set()
        while True:
            line = await self.lines.get()
            if isinstance(line, Exception):
                self.lines.task_done()
                raise line
            yield line
            self.lines.task_done()


async def test_a_lost_connection_goes_on_a_thousand_positions_back_and_hands_each_event_out_once(monkeypatch):
    heard: list[str] = []
    monkeypatch.setattr(passes, "hear", lambda event: heard.append(event["event_id"]))
    log = Log(newest=5_000)
    follower = Follower("test", log)

    turn = asyncio.ensure_future(follower.turn())
    await log.read()
    first = [log.write(_event())["event_id"] for _ in range(3)]
    log.lose()
    await turn
    assert heard == first

    # A connection starts no earlier than the first one did, so no history from before the service is heard.
    log.lose()
    await follower.turn()
    assert heard == first, "an event sent again is handed out once"

    far = log.write(_event(), position=9_000)["event_id"]
    log.lose()
    await follower.turn()
    # It committed while no connection was open, after a later position had been heard.
    late = log.write(_event(), position=8_500)["event_id"]
    log.lose()
    await follower.turn()
    assert heard == [*first, far, late]
    assert [start for start, *_ in log.asked] == [-1, 5_000, 5_000, 8_000]
    assert {quiet for *_, quiet in log.asked} == {15.0}


async def test_it_asks_for_what_kept_answers_and_passes_want_and_again_once_a_pass_wants_more():
    log = Log()
    follower = Follower("test", log)
    turn = asyncio.ensure_future(follower.turn())
    await log.read()
    [(_, asked, _)] = log.asked
    assert asked == {*types.naming(), "debug_ping"} and "tool_call" not in asked

    async def looks(woken: passes.Woken) -> None:
        return None

    # The planner's passes start once it leads, after its follower has connected.
    pass_ = passes.every("a late pass", 3600, looks, on=("tool_call",))
    log.lines.put_nowait(": keepalive")
    await turn
    log.lose()
    await follower.turn()
    start, asked, _ = log.asked[1]
    assert "tool_call" in asked and start == 0, "and goes on from where it was, so nothing between is missed"
    await passes.ended(pass_)


async def test_a_pass_with_no_timer_looks_again_once_the_log_is_first_heard_and_not_after_a_lost_connection():
    """A first connection sends only what is written after it. What was written since the pass's first look, as in a
    deploy that restarts the event service too, wakes nothing. A later connection goes on from where the last was."""

    class Down(Log):
        up = asyncio.Event()

        async def live(self, *args: Any) -> AsyncGenerator[str, None]:
            await self.up.wait()
            async for line in super().live(*args):
                yield line

    looks: asyncio.Queue[passes.Woken] = asyncio.Queue()
    log = Down(newest=7)
    follower = Follower("test", log)
    started = [
        passes.every(passes.FOLLOWING, 0, follower.turn, everywhere=True, why="It is what hears the events."),
        passes.on("frees waiters", looks.put, on=("issue_closed",)),
    ]
    try:
        assert (await looks.get()).by_timer
        log.up.set()
        assert (await looks.get()).by_timer
        await log.read()
        log.lose()
        await log.read()
        log.write(_event())
        assert not (await looks.get()).by_timer and looks.empty()
        assert [start for start, *_ in log.asked] == [-1, 7]
    finally:
        await passes.ended(*started)


async def test_a_late_event_wakes_its_pass_and_one_that_comes_twice_wakes_it_once():
    woken: list[passes.Woken] = []

    async def turn(why: passes.Woken) -> None:
        woken.append(why)

    follower = Follower("test", Log())
    pass_ = passes.every("frees waiters", 3600, turn, on=("issue_closed",))
    try:
        # Its first turn is the timer's, and answers what came before it.
        follower.hear(_event())
        await passes.settled()
        newer, late = _event(goal="g-newer", position=12), _event(goal="g-late", position=11)
        for event in (newer, late, late, newer):
            follower.hear(event)
            await passes.settled()
        assert [why.goals for why in woken if not why.everything] == [{"g-newer"}, {"g-late"}]
    finally:
        await passes.ended(pass_)


async def test_kept_answers_are_dropped_by_what_it_hears_and_not_served_while_the_log_cannot_be_read():
    answers, builds = kept.Answers(), []

    def ask() -> int:
        return answers.answer(("k",), "admin", lambda: (builds.append(1) or len(builds), True), kinds=("repo",))

    log = Log()
    follower = Follower("test", log)
    turn = asyncio.ensure_future(follower.turn())
    await log.read()
    assert [ask(), ask()] == [1, 1], "the log is heard, though it has said nothing yet"
    log.write(_event("goal_titled"))
    await log.read()
    assert ask() == 1, "a goal's change is none of what the answer names"
    log.write(_event("base_check_ran"))
    await log.read()
    assert [ask(), ask()] == [2, 2]

    log.lose()
    await turn
    assert [ask(), ask()] == [3, 4], "a change may be missed now, so nothing kept is served"
    turn = asyncio.ensure_future(follower.turn())
    await log.read()
    assert [ask(), ask()] == [5, 5]
    await passes.ended(turn)


def _reported(caplog) -> list[str]:
    """What System health would list of what was logged."""
    return [record.getMessage() for record in caplog.records if problems.reportable(record)]


async def test_a_loss_the_next_connection_mends_is_reported_nowhere(caplog, monkeypatch):
    """The event service restarts at every deploy, and answers again in a few seconds."""
    monkeypatch.setattr(following, "AGAIN_SECONDS", 0.01)
    log = Log()
    follower = Follower("planner", log)
    with caplog.at_level(logging.WARNING):
        pass_ = passes.every("following events", follower.pace, follower.turn, why="It is what hears the events.")
        for _ in range(3):
            await log.read()
            log.lose()
        await log.read()
        await passes.ended(pass_)
    assert len(log.asked) == 4
    assert [r.levelname for r in caplog.records] == ["WARNING"] * 3
    assert "the planner lost its connection to the event stream" in caplog.records[0].getMessage()
    assert _reported(caplog) == [] and passes.status("following events").failures == 0


async def test_a_stream_unheard_past_its_time_is_a_failed_pass_that_waits_longer_until_it_is_heard(caplog, monkeypatch):
    now = Clock()
    monkeypatch.setattr(following, "time", now)
    log = Log()
    follower = Follower("planner", log)

    async def loses() -> None:
        log.lose()
        await passes.part("following events", follower.turn)

    with caplog.at_level(logging.WARNING):
        # It has heard nothing yet, not even a first line, so its time counts from its first turn.
        monkeypatch.setattr(log, "live", _down)
        await loses()
        now.ahead = following.LOST_SECONDS - 1
        await loses()
        assert _reported(caplog) == [] and follower.pace() == following.AGAIN_SECONDS
        now.ahead = following.LOST_SECONDS + 1
        for _ in range(3):
            await loses()
    assert passes.status("following events").failing == 3 and follower.pace() == following.FAILING_SECONDS
    said = _reported(caplog)
    assert len(said) == 4 and len([line for line in said if "so kept answers are built again" in line]) == 1

    monkeypatch.undo()
    log = follower.stream = Log()
    turn = asyncio.ensure_future(follower.turn())
    await log.read()
    assert follower.pace() == following.AGAIN_SECONDS, "one line is enough: the stream is heard again"
    await passes.ended(turn)


async def _down(from_position: int, types: Collection[str], quiet: float) -> AsyncGenerator[str, None]:
    raise remote.Unreachable("events", "GET /v1/events/tail")
    yield ""


async def test_an_error_of_muxxys_own_is_reported_at_once():
    """Tried again, it would come again at the same event, and nobody would hear of it."""

    async def broken(from_position: int, types: Collection[str], quiet: float) -> AsyncGenerator[str, None]:
        yield "data: not an event"

    log = Log()
    log.live = broken  # type: ignore[method-assign]
    with pytest.raises(json.JSONDecodeError):
        await Follower("planner", log).turn()


# The check of a service's own events


class Sends:
    """A service's event client, which gives each event it is told to the follower, or to nobody."""

    def __init__(self, follower: Follower | None = None) -> None:
        self.follower, self.sent = follower, []

    def emit(self, event_type: str, payload: dict | None = None, **fields: Any) -> str:
        self.sent.append((event_type, payload))
        if self.follower is not None:
            self.follower.hear({"event_type": event_type, "payload": payload, **fields})
        return fields["event_id"]

    def read(self, *args: Any, **filters: str) -> dict[str, Any]:
        return {"events": []}


async def test_a_check_keeps_how_long_its_event_took_to_come_back():
    follower = Follower("planner", Log())
    follower._open.set()
    assert following.last_check() is None
    sends = Sends(follower)
    await follower.check(sends)
    found = following.last_check()
    assert found is not None and found.seconds is not None and 0 <= found.seconds < 5
    assert sends.sent == [("debug_ping", {"n": 1, "note": "events check: planner"})]


async def test_an_event_that_does_not_come_back_is_a_problem_that_names_the_service(monkeypatch, caplog):
    monkeypatch.setattr(following, "CHECK_WAIT_SECONDS", 0.01)
    sends = Sends()
    with caplog.at_level(logging.ERROR):
        await Follower("planner", Log()).check(sends)
    assert len(sends.sent) == 1
    found = following.last_check()
    assert found is not None and found.seconds is None
    [line] = caplog.records
    assert "the planner sent did not come back" in line.getMessage() and line.problem == "outside"
    assert problems.reportable(line), "System health lists it"


# Who follows


def test_the_two_passes_that_follow_the_log_run_in_every_copy_and_say_why_no_event_wakes_them(monkeypatch):
    started: list[tuple[str, bool, dict]] = []
    monkeypatch.setattr(
        passes, "every", lambda name, seconds, turn, everywhere=False, **said: started.append((name, everywhere, said))
    )
    following.start("planner", Sends(), Log())
    assert [(name, everywhere) for name, everywhere, _ in started] == [
        ("following events", True),
        ("events check", True),
    ]
    assert all(said["why"] for *_, said in started)


@pytest.mark.db
async def test_a_timeout_records_a_failed_run_without_sending_an_event_about_it(
    migrated: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    turns: dict[str, Any] = {}
    monkeypatch.setattr(passes, "every", lambda name, seconds, turn, **kwargs: turns.update({name: turn}))
    monkeypatch.setattr(following, "CHECK_WAIT_SECONDS", 0.01)
    service = str(uuid.uuid4())
    sends = Sends()
    following.start(service, sends, Log())
    await turns["events check"]()

    with db.session() as conn:
        [result] = [check for check in scheduled.coverage(conn) if check.service == service]
    assert result.passed is False and result.failures == 1
    assert result.interval_seconds == following.CHECK_SECONDS
    assert sends.sent == [("debug_ping", {"n": 1, "note": f"events check: {service}"})]


@pytest.mark.db
def test_a_served_task_service_follows_the_log_and_a_tests_own_does_not(migrated, monkeypatch):
    from click.testing import CliRunner

    from meta_harness import cli
    from meta_harness.tasks import service

    apps, followed = [], []
    monkeypatch.setattr(cli, "_serve_logs", lambda name: None)
    monkeypatch.setattr(cli, "_check_event_key", lambda: None)
    monkeypatch.setattr(cli, "_run", lambda app, *args: apps.append(app))
    monkeypatch.setattr(following, "start", lambda service, events, stream: followed.append(service) or [])
    monkeypatch.setenv("MH_SERVICE_KEYS", "svc:a-long-service-key")
    served = CliRunner().invoke(cli.main, ["tasks", "serve"])
    assert served.exit_code == 0, served.output
    for app, who in ((apps[0], ["task service"]), (service.create_app(Sends(), service_keys={"k": "svc"}), [])):  # type: ignore[arg-type]
        followed.clear()
        with TestClient(app):
            pass
        assert followed == who


# With the event service


@pytest.fixture
def served(migrated, monkeypatch):
    monkeypatch.setenv("MH_SERVICE_KEY", "test-service-key")
    with _Server() as server:
        yield server


@pytest.mark.db
async def test_an_event_a_service_records_wakes_its_pass_with_the_goal_of_the_task_it_names(served, monkeypatch):
    """The whole way: the client's outbox, the event service, its live stream, the follower and the pass."""
    goal, task = f"g-{uuid.uuid4().hex[:8]}", f"t-{uuid.uuid4().hex[:8]}"
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, max_usd, status, title, description) "
            "VALUES (%s, 'test', %s, 'o/r', 'fix', %s, 1, 'queued', 'A task', 'A task')",
            (task, f"ref-{task}", goal),
        )
    client = EventClient(served.url, source="test")
    checked, woken = asyncio.Event(), asyncio.Event()
    seen: list[passes.Woken] = []

    async def turn(why: passes.Woken) -> None:
        seen.append(why)
        if task in why.tasks:
            woken.set()

    follower = Follower("test", client)

    async def check() -> None:
        await follower.check(client)
        checked.set()

    monkeypatch.setattr(following, "AGAIN_SECONDS", 0.01)
    started = [
        passes.every("following events", 0.01, follower.turn, everywhere=True, why="It is what hears the events."),
        passes.every("events check", 3600, check, everywhere=True, why="It is what checks that an event arrives."),
        passes.every("a pass", 3600, turn, on=("tool_call",)),
    ]
    try:
        await asyncio.wait_for(checked.wait(), 20)
        found = following.last_check()
        assert found is not None and found.seconds is not None and found.seconds < 20
        client.emit("tool_call", {}, task_id=task)
        await asyncio.wait_for(woken.wait(), 20)
        assert seen[-1] == passes.Woken(
            goals=frozenset({goal}), tasks=frozenset({task}), types=frozenset({"tool_call"})
        )
    finally:
        await passes.ended(*started)
        client.close()
        with db.connect(autocommit=True) as conn:
            conn.execute("DELETE FROM tasks.task WHERE id = %s", (task,))


@pytest.mark.db
async def test_a_restart_of_the_event_service_is_reported_nowhere_and_events_wake_passes_after_it(
    migrated, caplog, monkeypatch
):
    monkeypatch.setenv("MH_SERVICE_KEY", "test-service-key")
    port, goals, woken = _free_port(), [], asyncio.Event()
    client = EventClient(f"http://127.0.0.1:{port}", source="test")
    follower = Follower("test", client)

    async def turn(why: passes.Woken) -> None:
        goals.extend(why.goals)
        woken.set()

    async def wakes(goal: str) -> None:
        client.emit("debug_ping", {"n": 1}, tags={"goal_id": goal})
        while goal not in goals:
            woken.clear()
            await woken.wait()

    started: list[asyncio.Task[Any]] = []
    with caplog.at_level(logging.WARNING):
        try:
            with _Server(port):
                started += [
                    passes.every("following events", follower.pace, follower.turn, why="It is what hears the events."),
                    passes.every("a pass", 3600, turn, on=("debug_ping",)),
                ]
                await asyncio.wait_for(follower._open.wait(), 20)
                await asyncio.wait_for(wakes("g-before"), 20)
            with _Server(port):
                await asyncio.wait_for(wakes("g-after"), 20)
                await passes.ended(*started)
        finally:
            await passes.ended(*started)
            client.close()
    assert any("lost its connection to the event stream" in r.getMessage() for r in caplog.records)
    assert _reported(caplog) == [] and passes.status("following events").failures == 0


@pytest.mark.db
def test_a_connection_that_goes_silent_is_tried_again_before_it_is_reported():
    """Its quiet time ends before the time after which a lost stream is reported, so the next connection is made."""
    assert following.QUIET_SECONDS < following.LOST_SECONDS


async def test_a_stream_that_sends_nothing_for_its_quiet_time_or_that_ends_is_lost(served):
    client = EventClient(served.url, source="test")
    try:
        # The keepalive comes every 5 seconds, so a shorter quiet time runs out first.
        with pytest.raises(remote.Unreachable):
            [line async for line in client.live(-1, {"debug_ping"}, quiet=0.2)]
        lines = client.live(-1, {"debug_ping"}, quiet=30)
        assert await anext(lines) == ": tail open"
        await asyncio.to_thread(served._end_streams)
        with pytest.raises(remote.Unreachable):
            [line async for line in lines]
    finally:
        client.close()


@pytest.mark.db
def test_the_event_service_gives_each_event_its_goal_only_when_asked(served):
    from meta_harness.events import store

    goal, task, run = f"g-{uuid.uuid4().hex[:8]}", f"t-{uuid.uuid4().hex[:8]}", f"run-{uuid.uuid4().hex[:8]}"
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, max_usd, status, title, description) "
            "VALUES (%s, 'test', %s, 'o/r', 'fix', %s, 1, 'queued', 'A task', 'A task')",
            (task, f"ref-{task}", goal),
        )
        try:
            made = [
                new_event("debug_ping", "test", {"n": 1}, run_id=run, tags={"goal_id": goal}),
                new_event(
                    "goal_titled",
                    "test",
                    {"goal_id": goal, "title": "A goal", "model": "m", "usd_cost": "0"},
                    run_id=run,
                ),
                new_event("debug_ping", "test", {"n": 3}, run_id=run, task_id=task),
                new_event("debug_ping", "test", {"n": 4}, run_id=run),
            ]
            told = served.tail(run, pick=lambda e: e, goals="true")
            plain = served.tail(run, pick=lambda e: e)
            store.append(conn, [store.NewEvent(**_parsed(event)) for event in made])
            _wait_for(lambda: len(told.received) == 4 and len(plain.received) == 4)
        finally:
            conn.execute("DELETE FROM tasks.task WHERE id = %s", (task,))
    assert [event["goal_id"] for event in told.received] == [goal, goal, goal, None]
    assert all("payload" in event for event in told.received), "each is the whole event"
    assert not any("goal_id" in event for event in plain.received)
