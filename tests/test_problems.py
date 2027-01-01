"""A service's errors reach the sysadmin as something that needs them (meta_harness/problems.py)."""

import asyncio
import logging
import time
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, Mock

import jsonschema
import pytest

from meta_harness import cli, fallback, outside, passes, problems, remote
from meta_harness.edge import slow
from meta_harness.events import problem, store, types


def _reporter(clock=None):
    sent: list[dict] = []
    clock = clock or [0.0]
    reporter = problems.Reporter(
        "planner", lambda kind, payload, **fields: sent.append(payload), clock=lambda: clock[0]
    )
    return reporter, sent, clock


def _record(level: int, msg: str, *args, name: str = "meta_harness.planner") -> logging.LogRecord:
    return logging.LogRecord(name, level, __file__, 1, msg, args, None)


def test_an_error_is_sent_on_with_what_it_said():
    reporter, sent, _ = _reporter()

    reporter.emit(_record(logging.ERROR, "could not read %s: %s. Reload the page", "goal g-1", "timeout"))

    assert len(sent) == 1
    assert sent[0]["service"] == "planner" and sent[0]["level"] == "ERROR" and sent[0]["count"] == 1
    assert sent[0]["message"] == "could not read goal g-1: timeout. Reload the page"


def test_the_same_problem_is_sent_once_an_hour_with_how_often_it_happened_whatever_its_values():
    reporter, sent, clock = _reporter()
    for goal in ("g-1", "g-2", "g-3"):
        reporter.emit(_record(logging.ERROR, "could not read %s", goal))
    assert len(sent) == 1, "one line of code, one problem: not three"

    clock[0] = problems.HOLD_SECONDS + 1
    reporter.emit(_record(logging.ERROR, "could not read %s", "g-4"))

    assert len(sent) == 2 and sent[1]["count"] == 3, "the two held back, and this one"
    assert sent[0]["signature"] == sent[1]["signature"]


def test_a_retry_warning_stays_in_the_logs_and_a_warning_that_something_is_set_up_wrong_is_sent():
    reporter, sent, _ = _reporter()

    reporter.emit(
        _record(logging.WARNING, "GET %s: ConnectError; try 1 of 5 failed, trying again in 0.4s", "/v1/tasks")
    )
    reporter.emit(_record(logging.INFO, "started"))
    assert sent == [], "a retry that may yet work needs nobody"

    reporter.emit(_record(logging.WARNING, "could not harvest cloud costs: %s has no billing export table yet", "ds"))
    assert [p["level"] for p in sent] == ["WARNING"]


def test_reporting_never_reports_itself_and_never_raises():
    sent: list[dict] = []

    def emit(kind, payload, **fields):
        sent.append(payload)
        # The event client logs while it sends: that record must not come back as another report.
        reporter.emit(_record(logging.ERROR, "inner"))
        raise RuntimeError("the event service is down")

    reporter = problems.Reporter("tasks", emit)
    reporter.emit(_record(logging.ERROR, "outer"))
    reporter.emit(_record(logging.ERROR, "from the event client", name="meta_harness.events.client"))

    assert [p["message"] for p in sent] == ["outer"]


def test_installing_twice_leaves_one_reporter():
    root = logging.getLogger()
    before = [h for h in root.handlers if isinstance(h, problems.Reporter)]
    try:
        problems.install("planner", lambda *a, **k: None)
        second = problems.install("planner", lambda *a, **k: None)
        assert [h for h in root.handlers if isinstance(h, problems.Reporter)] == [second]
    finally:
        for handler in [h for h in root.handlers if isinstance(h, problems.Reporter)]:
            root.removeHandler(handler)
        for handler in before:
            root.addHandler(handler)


class Log:
    """The event service in memory: what a Reporter sends, stamped with when it was sent, read back as the service
    reads it (`event_type` and `since` filters)."""

    def __init__(self, wall: list[float]) -> None:
        self.wall = wall
        self.events: list[dict] = []
        self.flushed = 0

    def emit(self, kind: str, payload: dict, **fields: object) -> None:
        at = datetime.fromtimestamp(self.wall[0], UTC).isoformat()
        self.events.append(
            {
                "position": len(self.events) + 1,
                "event_type": kind,
                "payload": payload,
                "time_utc": at,
                "source": payload["service"] if kind == "settings_checked" else payload["source_id"],
                **fields,
            }
        )

    def read(self, from_position: int = 0, limit: int = 500, before_position: int | None = None, **filters: str):
        since = datetime.fromisoformat(filters["since"]) if "since" in filters else None
        found = [
            e
            for e in self.events
            if e["event_type"] == filters.get("event_type")
            and (since is None or datetime.fromisoformat(e["time_utc"]) >= since)
        ]
        return {"events": found[-limit:]}

    def flush(self, timeout: float = 10.0) -> bool:
        self.flushed += 1
        return True

    def sent(self) -> list[dict]:
        return [e["payload"] for e in self.events if e["event_type"] == problems.EVENT]

    def intervals(self) -> list[dict]:
        return [e["payload"] for e in self.events if e["event_type"] == problem.INTERVAL]


def _restarted(log: Log, clock: list[float], wall: list[float], service: str = "planner") -> problems.Reporter:
    return problems.Reporter(
        service, log.emit, clock=lambda: clock[0], wall=lambda: wall[0], read=log.read, flush=log.flush
    )


def test_edge_repeats_flush_on_the_next_minute_without_a_timer() -> None:
    clock, wall = [0.0], [1_000_000.0]
    log = Log(wall)
    reporter = _restarted(log, clock, wall, "console")
    with problem.operation():
        reporter.emit(_record(logging.WARNING, "cannot read %s", "first"))
    clock[0], wall[0] = 30, 1_000_030
    with problem.operation():
        reporter.emit(_record(logging.WARNING, "cannot read %s", "second"))
    assert len(log.events) == 1
    clock[0], wall[0] = 60, 1_000_060
    with problem.operation():
        reporter.emit(_record(logging.WARNING, "cannot read %s", "third"))
    assert [p["count"] for p in log.sent()] == [1, 2]
    earlier, later = log.events[1]["tags"]["health_operations"]
    assert earlier[0] == log.sent()[1]["first_at"] and later[0] == log.sent()[1]["last_at"]
    assert earlier[1] != later[1]


def test_one_log_call_keeps_separate_batches_for_two_dependencies() -> None:
    reporter, sent, _ = _reporter()
    api = _record(logging.ERROR, "Request failed: %s", outside.mark("timeout", "github_api"))
    actions = _record(logging.ERROR, "Request failed: %s", outside.mark("timeout", "github_actions"))
    api.problem = actions.problem = "outside"
    reporter.emit(api)
    reporter.emit(actions)
    assert [p["message"] for p in sent] == [api.getMessage(), actions.getMessage()]


@pytest.mark.parametrize(
    ("service", "logger", "level"),
    [
        ("planner", "meta_harness.planner", logging.ERROR),
        ("console", slow.MANY, logging.WARNING),
        ("console", slow.PAGES, logging.WARNING),
    ],
)
def test_a_restarted_reporter_holds_a_problem_its_service_sent_within_the_hour(
    service: str, logger: str, level: int
) -> None:
    """The hold lived in the process's memory, so the first repeat after each deploy's restart was sent at once:
    restarts added sightings of a problem that happened no more often."""
    clock, wall = [0.0], [1_000_000.0]
    log = Log(wall)
    _restarted(log, clock, wall, service).emit(_record(level, "could not read %s", "g-1", name=logger))
    assert len(log.events) == 1

    # Ten minutes on, a deploy restarts the service: a new process, whose clock starts again.
    clock[0], wall[0] = 0.0, 1_000_600.0
    after = _restarted(log, clock, wall, service)
    after.emit(_record(level, "could not read %s", "g-2", name=logger))
    assert len(log.events) == 1, "held: the service sent this problem ten minutes ago"

    # The hour counts from the send before the restart.
    clock[0], wall[0] = 3000.0, 1_003_600.0
    after.emit(_record(level, "could not read %s", "g-3", name=logger))
    assert len(log.events) == 2 and log.sent()[1]["count"] == 2, "the one held across the restart, and this one"


def test_another_service_s_send_of_the_same_problem_holds_nothing_here():
    clock, wall = [0.0], [1_000_000.0]
    log = Log(wall)
    _restarted(log, clock, wall, service="tasks").emit(_record(logging.ERROR, "could not read %s", "g-1"))

    wall[0] = 1_000_060.0
    _restarted(log, clock, wall).emit(_record(logging.ERROR, "could not read %s", "g-1"))

    assert [p["service"] for p in log.sent()] == ["tasks", "planner"]


def test_closing_a_reporter_sends_what_it_held_so_a_deploy_loses_no_count():
    """Every service stops on a deploy. The records held since the last send were never sent, so System health
    undercounted them."""
    clock, wall = [0.0], [1_000_000.0]
    log = Log(wall)
    reporter = _restarted(log, clock, wall)
    reporter.emit(_record(logging.WARNING, "task %s could not be read", "t-000000000000"))
    for n in (1, 2):
        clock[0], wall[0] = 60.0 * n, 1_000_000.0 + 60 * n
        reporter.emit(_record(logging.WARNING, "task %s could not be read", f"t-00000000000{n}"))
    assert len(log.events) == 1

    wall[0] += 3 * 86400
    reporter.close()

    assert len(log.events) == 2, "one event for what the problem held"
    held = log.sent()[1]
    assert held["count"] == 2 and held["named"] == ["t-000000000001", "t-000000000002"]
    assert held["held_since"].startswith("1970-01-12T13:47:40")
    assert held["first_at"] == held["held_since"]
    assert held["last_at"] == "1970-01-12T13:48:40+00:00"
    assert held["earlier_named"] == ["t-000000000001"] and held["last_named"] == ["t-000000000002"]
    assert held["observation_id"] == log.events[1]["event_id"] != log.events[0]["event_id"]
    assert held["source_id"] == log.sent()[0]["source_id"] == "planner"
    assert held["signature"] == log.sent()[0]["signature"] and held["level"] == "WARNING"
    jsonschema.validate(held, types.by_key()[(problems.EVENT, problems.VERSION)].json_schema)
    assert log.flushed == 1, "it is sent before the process ends"

    reporter.close()
    assert len(log.events) == 2, "closing again sends nothing more"
    assert problems.recent(log, now=wall[0]) == []
    _restarted(log, clock, wall).emit(_record(logging.WARNING, "task %s could not be read", "t-000000000003"))
    assert len(log.events) == 3, "a delayed shutdown delivery does not start a fresh hold"


def test_a_reporter_whose_event_read_fails_starts_empty_and_still_sends():
    sent: list[dict] = []

    def read(*args: object, **filters: str) -> dict:
        raise remote.Unreachable("events", "GET /v1/events")

    reporter = problems.Reporter("planner", lambda kind, payload, **fields: sent.append(payload), read=read)
    reporter.emit(_record(logging.ERROR, "could not read %s", "g-1"))

    assert len(sent) == 1


@pytest.mark.parametrize("lead", [False, True])
async def test_each_scheduler_copy_reports_pending_records_every_minute(
    monkeypatch: pytest.MonkeyPatch, lead: bool
) -> None:
    from meta_harness.scheduler.service import create_app

    clock, wall = [0.0], [1_000_000.0]
    log = Log(wall)
    reporter = _restarted(log, clock, wall, "scheduler")
    monkeypatch.setattr(fallback, "_resend", None)
    monkeypatch.setattr(logging.getLogger(), "handlers", [reporter])
    every = Mock(return_value=None)
    monkeypatch.setattr(passes, "every", every)
    monkeypatch.setattr(passes, "_bids", AsyncMock())
    app = create_app(Mock(), interval=0, operator_keys={}, service_keys={}, lead=lead)
    cli._served(app)
    async with app.router.lifespan_context(app):
        every.assert_called_once()
        name, seconds, turn = every.call_args.args
        assert (name, seconds) == ("problem reports", 60)
        assert every.call_args.kwargs["everywhere"] and every.call_args.kwargs["why"]
        reporter.emit(_record(logging.ERROR, "failed %s", "first"))
        clock[0], wall[0] = 15, 1_000_015
        reporter.emit(_record(logging.ERROR, "failed %s", "second"))
        clock[0], wall[0] = 60, 1_000_060
        await turn()
        await turn()
        [settings] = log.read(event_type="settings_checked")["events"]
        assert settings["payload"] == fallback.checked("scheduler")
        assert [p["count"] for p in log.sent()] == [1, 1]
        assert log.sent()[1]["last_at"] == datetime.fromtimestamp(1_000_015, UTC).isoformat()
        assert log.flushed == 0
        clock[0], wall[0] = 3600, 1_003_600
        reporter.emit(_record(logging.ERROR, "failed %s", "third"))
        assert [p["count"] for p in log.sent()] == [1, 1, 1], "the timer did not extend the hourly hold"
        reporter.emit(_record(logging.ERROR, "failed %s", "held at stop"))
    assert log.sent()[-1]["message"] == "failed held at stop"
    assert reporter not in logging.getLogger().handlers
    assert log.flushed == 1
    reporter.close()
    assert len(log.sent()) == 4 and log.flushed == 1
    started, busy, idle, stopped = log.intervals()
    assert started["observations"] == idle["observations"] == []
    assert busy["since"] == started["through"] and busy["through"] == idle["since"]
    assert set(busy["observations"]) == {log.sent()[0]["observation_id"], log.sent()[1]["observation_id"]}
    assert stopped["stopped"] and not stopped["incomplete"]
    assert stopped["process_id"] == started["process_id"]
    assert set(stopped["observations"]) == {log.sent()[2]["observation_id"], log.sent()[3]["observation_id"]}
    store.validate(store.NewEvent(uuid.uuid4(), problem.INTERVAL, 1, datetime.now(UTC), "scheduler", payload=busy))


async def test_a_running_service_sends_its_settings_once_however_long_it_runs_and_again_for_a_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from meta_harness.tasks import service

    wall = [1_000_000.0]
    log = Log(wall)
    reporter = _restarted(log, [0.0], wall, "tasks")
    monkeypatch.setattr(logging.getLogger(), "handlers", [reporter])
    monkeypatch.setattr(fallback, "_resend", None)
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(service.db, "pool", Mock())
    every = Mock(return_value=None)
    monkeypatch.setattr(passes, "every", every)
    fallback.defaulted("MH_WAIT", "-1", 1, "positive")
    app = service.create_app(Mock(), caller_keys={"key": "caller"}, service_keys={})
    cli._served(app)
    async with app.router.lifespan_context(app):
        name, seconds, turn = every.call_args.args
        assert (name, seconds) == ("problem reports", 60)
        for seconds in (60, 300, 86400):
            wall[0] += seconds
            await turn()
        [started] = log.read(event_type="settings_checked")["events"]
        assert started["payload"] == fallback.checked("tasks")
        assert [entry["setting"] for entry in started["payload"]["defaulted"]] == ["MH_WAIT"]
        fallback.defaulted("MH_LATER", "-1", 1, "positive")
        wall[0] += 60
        await turn()
    _, changed = log.read(event_type="settings_checked")["events"]
    assert changed["payload"] == fallback.checked("tasks") and len(changed["payload"]["defaulted"]) == 2


def test_a_restart_batches_repeated_defaults_by_setting_without_changing_the_signature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from meta_harness.health import setup_feed

    wall = [1_000_000.0]
    log = Log(wall)
    first = _restarted(log, [0.0], wall)
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(fallback.log, "handlers", [first])
    fallback.defaulted("MH_FIRST", "bad", 1, "positive")
    fallback.defaulted("MH_MIDDLE", "bad", 1, "positive")
    fallback.defaulted("MH_LAST", "bad", 1, "positive")
    first.close()
    assert [p["fix_at"] for p in log.sent()] == ["environment:MH_FIRST", "environment:MH_MIDDLE", "environment:MH_LAST"]
    assert {p["signature"] for p in log.sent()} == {setup_feed.FALLBACK}

    wall[0] += 60
    restarted = _restarted(log, [0.0], wall)
    monkeypatch.setattr(fallback.log, "handlers", [restarted])
    fallback.defaulted("MH_FIRST", "-1", 1, "positive")
    fallback.defaulted("MH_MIDDLE", "-1", 1, "positive")
    fallback.defaulted("MH_LAST", "-1", 1, "positive")
    assert len(log.sent()) == 3
    restarted.close()
    assert [(p["fix_at"], p["count"]) for p in log.sent()[3:]] == [
        ("environment:MH_FIRST", 1),
        ("environment:MH_MIDDLE", 1),
        ("environment:MH_LAST", 1),
    ]


async def test_interval_overflow_records_a_gap_and_a_restart_has_a_new_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wall = [1_000_000.0]
    log = Log(wall)
    reporter = _restarted(log, [0.0], wall)
    monkeypatch.setattr(problem, "MAX_RECEIPTS", 1)
    reporter.emit(_record(logging.ERROR, "first"))
    reporter.emit(_record(logging.ERROR, "another"))
    await reporter.report()
    reporter.close()
    restarted = _restarted(log, [0.0], wall)
    await restarted.report()
    busy, stopped, started = log.intervals()
    assert len(log.sent()) == 2
    assert busy["incomplete"] and len(busy["observations"]) == 1
    assert stopped["stopped"] and stopped["process_id"] != started["process_id"]
    assert not started["incomplete"]
    restarted.close()


async def test_worker_flushes_records_logged_while_temporal_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    from meta_harness.run_service import worker

    wall = [1_000_000.0]
    log = Log(wall)
    reporter = _restarted(log, [0.0], wall, "run service")
    monkeypatch.setattr(logging.getLogger(), "handlers", [reporter])
    monkeypatch.setattr(worker, "_configure_logging", lambda: None)
    monkeypatch.setattr(worker.routing, "validate", lambda: [])
    monkeypatch.setattr(worker, "events", Mock())
    monkeypatch.setattr(fallback, "_resend", None)
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setenv("MH_SCHEDULER_URL", "nowhere")
    monkeypatch.setattr(worker.Client, "connect", AsyncMock())
    monkeypatch.setattr(asyncio.get_running_loop(), "add_signal_handler", lambda sig, stop: stop())
    monkeypatch.setattr(passes, "every", Mock(return_value=None))
    running = MagicMock()
    running.__aenter__.side_effect = lambda: reporter.emit(_record(logging.ERROR, "failed %s", "first"))
    running.__aexit__.side_effect = lambda *exc: reporter.emit(_record(logging.ERROR, "failed %s", "at stop"))
    monkeypatch.setattr(worker, "Worker", Mock(return_value=running))

    await worker.main()

    assert [p["message"] for p in log.sent() if p["logger"] == "meta_harness.planner"] == [
        "failed first",
        "failed at stop",
    ]
    assert log.flushed == 1
    # Its settings go out once, under the name System health knows it by, with the bad one it read as it started.
    [settings] = log.read(event_type="settings_checked")["events"]
    assert settings["payload"]["service"] == "worker"
    assert [entry["setting"] for entry in settings["payload"]["defaulted"]] == ["MH_SCHEDULER_URL"]
    worker.events.emit.assert_not_called()


def test_a_busy_batch_stays_bounded_and_starts_the_next_one_with_fresh_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(problems, "BATCH_RECORDS", 2)
    reporter, sent, _ = _reporter()
    reporter.emit(_record(logging.ERROR, "failed %s", "first"))
    reporter.emit(_record(logging.ERROR, "failed %s", "t-111111111111"))
    reporter.emit(_record(logging.ERROR, "failed %s", "t-111111111111"))
    assert [p["count"] for p in sent] == [1, 2]
    assert sent[1]["earlier_named"] == sent[1]["last_named"] == ["t-111111111111"]
    reporter.emit(_record(logging.ERROR, "failed %s", "t-222222222222"))
    reporter.close()
    assert sent[2]["named"] == ["t-222222222222"]
    assert len({p["observation_id"] for p in sent}) == 3


def test_out_of_order_records_keep_creation_times_and_the_newest_message() -> None:
    reporter, sent, _ = _reporter()
    reporter.emit(_record(logging.ERROR, "failed %s", "first"))
    newer = _record(logging.ERROR, "failed %s", "t-222222222222")
    older = _record(logging.ERROR, "failed %s", "t-111111111111")
    newer.created, older.created = 200, 100
    reporter.emit(newer)
    reporter.emit(older)
    reporter.close()
    held = sent[1]
    assert held["first_at"] == datetime.fromtimestamp(100, UTC).isoformat()
    assert held["last_at"] == datetime.fromtimestamp(200, UTC).isoformat()
    assert held["last_named"] == ["t-222222222222"] and held["message"] == newer.getMessage()


def test_installing_again_sends_what_the_first_reporter_held():
    root = logging.getLogger()
    before = [h for h in root.handlers if isinstance(h, problems.Reporter)]
    log = Log([time.time()])
    try:
        first = problems.install("planner", log.emit, log.read, log.flush)
        for goal in ("g-1", "g-2"):
            first.emit(_record(logging.ERROR, "could not read %s", goal))
        assert len(log.events) == 1

        problems.install("planner", log.emit, log.read, log.flush)

        assert [p["count"] for p in log.sent()] == [1, 1], "the held record is sent, not lost"
    finally:
        for handler in [h for h in root.handlers if isinstance(h, problems.Reporter)]:
            root.removeHandler(handler)
        for handler in before:
            root.addHandler(handler)


class Events:
    def __init__(self, events):
        self.events = events

    def read(self, from_position, limit, before_position=None, event_type=None):
        return {"events": [e for e in self.events if e["event_type"] == event_type]}


def test_the_days_problems_are_one_entry_each_newest_first_and_an_old_one_is_over():
    now = time.time()

    def at(seconds_ago: float) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - seconds_ago))

    def event(position, signature, count, seconds_ago, message="it broke"):
        payload = {"service": "planner", "level": "ERROR", "signature": signature, "message": message, "count": count}
        return {"position": position, "event_type": problems.EVENT, "payload": payload, "time_utc": at(seconds_ago)}

    found = problems.recent(
        Events(
            [event(1, "a", 2, 7200), event(2, "b", 1, 3600), event(3, "a", 5, 60), event(4, "old", 9, 3 * 24 * 3600)]
        ),
        now,
    )

    assert [(p["signature"], p["count"]) for p in found] == [("a", 7), ("b", 1)]


def test_a_reported_problem_is_no_need_and_is_listed_on_the_health_page():
    """A log line is a fact about the deployment: the Health page lists it, and Needs you asks only for decisions
    (docs/technical-design.md). tests/planner/test_needs.py serves one and finds no need for it."""
    import inspect

    from meta_harness.planner import actions, health_api, needs

    assert "fix_problem" not in actions.ASKS and not hasattr(actions, "for_problems")
    assert "problems.recent" not in inspect.getsource(needs)
    assert "/v1/sysadmin/health" in inspect.getsource(health_api)


def test_version_2_says_where_it_was_logged_its_mark_and_the_tasks_and_goals_it_named():
    """System health keeps each problem for a week from these (meta_harness/health, VL-15200)."""
    sent: list[tuple[dict, dict]] = []
    reporter = problems.Reporter("planner", lambda kind, payload, **fields: sent.append((payload, fields)))
    record = logging.LogRecord(
        "meta_harness.planner",
        logging.WARNING,
        "/srv/mh/src/meta_harness/planner/updates.py",
        42,
        "goal %s and task %s could not be written",
        ("g-073fb2a27c1c", "t-61885281a206"),
        None,
    )
    record.problem = "setup"

    reporter.emit(record)

    payload, fields = sent[0]
    assert fields["schema_version"] == problems.VERSION == 7
    assert payload["first_at"] == payload["last_at"]
    assert "frames" not in payload, "a record that carries no exception names no frames"
    assert payload["logger"] == "meta_harness.planner"
    assert (payload["path"], payload["line"]) == ("src/meta_harness/planner/updates.py", 42)
    assert payload["mark"] == "setup"
    assert payload["named"] == ["g-073fb2a27c1c", "t-61885281a206"]
    # A mark that is not a kind is left out.
    other = logging.LogRecord("meta_harness.x", logging.ERROR, "/x.py", 1, "boom", (), None)
    other.problem = "urgent"
    reporter.emit(other)
    assert "mark" not in sent[1][0] and sent[1][0]["named"] == []


def test_a_held_hour_sends_every_id_it_named_and_when_it_began():
    """Review of VL-15200: the ids held records named were lost, and their count was stamped with the send."""
    sent: list[dict] = []
    clock, wall = [0.0], [1_000_000.0]
    reporter = problems.Reporter(
        "planner", lambda kind, payload, **fields: sent.append(payload), clock=lambda: clock[0], wall=lambda: wall[0]
    )
    for n in range(3):
        clock[0], wall[0] = 60.0 * n, 1_000_000.0 + 60 * n
        reporter.emit(_record(logging.WARNING, "task %s could not be read", f"t-00000000000{n}"))
    clock[0] = problems.HOLD_SECONDS + 1
    reporter.emit(_record(logging.WARNING, "task %s could not be read", "t-000000000009"))

    assert len(sent) == 2
    held = sent[1]
    assert held["count"] == 3 and held["named"] == ["t-000000000001", "t-000000000002", "t-000000000009"]
    assert held["held_since"].startswith("1970-01-12T13:47:40")
    assert held["earlier_named"] == ["t-000000000001", "t-000000000002"]
    assert held["last_named"] == ["t-000000000009"]


@pytest.mark.parametrize(
    "change",
    [
        {"count": 0},
        {"count": problems.BATCH_RECORDS + 1},
        {"count": True},
        {"count": 1.5},
        {"observation_id": "bad"},
        {"source_id": "tasks"},
        {"signature": " "},
        {"last_at": "2026-02-30T00:00:00Z"},
        {"first_at": "2026-01-01T01:00:00"},
        {"first_at": "2026-01-01T01:00:00Z", "count": 2},
        {"last_at": "2026-01-01T02:00:00Z", "count": 2},
        {"last_at": "2026-01-01T00:01:00Z"},
        {"last_named": ["t-000000000001"]},
    ],
)
def test_the_event_service_validates_new_observations_beside_old_reports(change: dict) -> None:
    when = datetime(2026, 1, 1, tzinfo=UTC)
    wall = [when.timestamp()]
    log = Log(wall)
    _restarted(log, [0.0], wall, "run service").emit(_record(logging.ERROR, "failed"))
    [payload] = log.sent()
    assert payload["source_id"] == "worker"
    event = store.NewEvent(uuid.uuid4(), problems.EVENT, 7, when + timedelta(minutes=5), "worker", payload=payload)
    store.validate(event)
    event.payload = {**payload, **change}
    with pytest.raises(store.RejectedEvent):
        store.validate(event)


def test_a_version_6_writer_still_needs_no_observation_fields() -> None:
    payload = dict(
        service="tasks",
        level="ERROR",
        signature="sig",
        template_signature="tmpl",
        logger="l",
        message="failed",
        count=1,
        named=[],
        path="p",
        line=1,
    )
    event = store.NewEvent(uuid.uuid4(), problems.EVENT, 6, datetime.now(UTC), "tasks", payload=payload)
    store.validate(event)
    event.schema_version = 7
    with pytest.raises(store.RejectedEvent):
        store.validate(event)


def test_two_files_logging_the_same_words_under_one_logger_are_two_problems():
    """VL-15223: the signature was the logger and the template alone, so two files became one problem whose counts
    added up and whose file flipped. Each is sent at once, and both carry the template signature they share."""
    sent: list[dict] = []
    reporter = problems.Reporter("planner", lambda kind, payload, **fields: sent.append(payload))
    for path in ("/srv/mh/src/meta_harness/planner/a.py", "/srv/mh/src/meta_harness/planner/b.py"):
        reporter.emit(
            logging.LogRecord("meta_harness.planner", logging.ERROR, path, 7, "could not read %s", ("x",), None)
        )

    assert len(sent) == 2, "the second file's record is not held behind the first's"
    first, second = sent
    assert first["signature"] != second["signature"]
    assert first["template_signature"] == second["template_signature"]
    # System health works a version 2 event's signature out the same way, from its template signature and path.
    assert first["signature"] == problems.with_path(first["template_signature"], first["path"])


def test_an_exception_s_type_says_its_cause_whatever_block_caught_it():
    """A catch-all block cannot know whether its database or Muxxy's code failed; the exception it logs does
    (VL-15329)."""
    import httpx
    import psycopg

    def logged(err: BaseException, said: str = "defect") -> str | None:
        record = logging.LogRecord("meta_harness.x", logging.ERROR, "x.py", 1, "failed: %s", (err,), None)
        record.problem = said
        return problems.mark(record)

    assert logged(psycopg.OperationalError("connection refused")) == "outside"
    assert logged(httpx.ConnectError("refused")) == "outside"
    assert logged(TimeoutError()) == "outside"
    assert logged(KeyError("owner"), said="outside") == "defect"
    assert logged(psycopg.errors.UndefinedColumn("no column"), said="outside") == "defect"
    # A type that says nothing of its cause leaves the call's own mark.
    assert logged(RuntimeError("odd"), said="work") == "work"
    assert logged(ValueError("odd"), said="outside") == "outside"


def _fails() -> None:
    raise ValueError("no such plan")


def test_a_record_that_carries_an_exception_says_where_it_was_raised_the_innermost_frame_last():
    """The line that logs a failure only reports it: a filed issue names a cause from where the exception was
    raised (health/filing.py)."""
    sent: list[dict] = []
    reporter = problems.Reporter("planner", lambda kind, payload, **fields: sent.append(payload))
    try:
        _fails()
    except ValueError as err:
        caught = (type(err), err, err.__traceback__)
    record = logging.LogRecord(
        "meta_harness.planner",
        logging.ERROR,
        "/srv/mh/src/meta_harness/planner/updates.py",
        42,
        "it failed",
        (),
        caught,
    )

    reporter.emit(record)

    frames = sent[0]["frames"]
    assert frames[-1].endswith(" in _fails") and frames[-1].startswith("test_problems.py:")
    assert frames[0].endswith(
        " in test_a_record_that_carries_an_exception_says_where_it_was_raised_the_innermost_frame_last"
    )
    assert len(frames) <= problems.FRAMES and all(len(frame) <= problems.FRAME_CHARS for frame in frames)


def _wraps() -> None:
    try:
        _fails()
    except ValueError as err:
        raise RuntimeError("the plan could not be read") from err


def test_an_exception_raised_from_another_is_followed_to_where_the_first_was_raised():
    sent: list[dict] = []
    reporter = problems.Reporter("planner", lambda kind, payload, **fields: sent.append(payload))
    try:
        _wraps()
    except RuntimeError as err:
        # Logged as a value, as `log.error("...: %s", err)` does.
        record = logging.LogRecord("meta_harness.planner", logging.ERROR, "/srv/x.py", 1, "it failed: %s", (err,), None)

    reporter.emit(record)

    names = [frame.rsplit(" in ", 1)[1] for frame in sent[0]["frames"]]
    assert names[-3:] == ["_wraps", "_wraps", "_fails"], "the wrapper's raise, its call, then the first raise"


def test_a_frame_names_muxxys_files_from_src_and_a_librarys_from_its_package():
    assert problems._file("/srv/mh/src/meta_harness/planner/store.py") == "src/meta_harness/planner/store.py"
    assert problems._file("/srv/venv/lib/python3.12/site-packages/httpx/_client.py") == "httpx/_client.py"
    assert problems._file("/usr/lib/python3.12/asyncio/tasks.py") == "tasks.py"
    raised = [
        "src/meta_harness/planner/sweep.py:10 in run",
        "src/meta_harness/db.py:88 in session",
        "psycopg/x.py:5 in f",
    ]
    # The innermost frame in Muxxy's own code is where a fault in Muxxy most likely is.
    assert problems.own_frame(raised) == ("src/meta_harness/db.py", 88)
    assert problems.own_frame(["psycopg/x.py:5 in f"]) is None and problems.own_frame([]) is None


def _temporal(workflow: str, run: str, path: str = "/srv/mh/src/meta_harness/run_service/a.py", line: int = 7):
    message = f"Failed activation on workflow Workflow with ID {workflow} and run ID {run}"
    return logging.LogRecord("temporalio.worker._workflow_instance", logging.ERROR, path, line, message, (), None)


def test_one_log_line_with_its_values_in_the_message_is_one_problem():
    """Temporal builds its message with an f-string, so each workflow and run gave a signature of its own."""
    one = _temporal("wf-1", "7d1c0c1e-2f4a-4a58-9a7b-0f6d3b1a2c3d")
    two = _temporal("wf-2", "11111111-2222-3333-4444-555555555555")
    assert problems.signature(one) == problems.signature(two)
    assert problems.masked(one.msg) == "Failed activation on workflow Workflow with ID # and run ID #"


def test_two_log_lines_in_one_file_are_two_problems():
    one = _temporal("wf-1", "r1")
    other = _record(logging.ERROR, "Failed to start the worker", name=one.name)
    other.pathname = one.pathname
    assert problems.signature(one) != problems.signature(other)
    again = _record(logging.ERROR, "Failed to stop the worker", name=one.name)
    again.pathname = one.pathname
    assert problems.signature(other) != problems.signature(again)
