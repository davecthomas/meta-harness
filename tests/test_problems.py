"""A service's errors reach the sysadmin as something that needs them (meta_harness/problems.py)."""

import logging
import time
from datetime import UTC, datetime

import jsonschema

from meta_harness import problems, remote
from meta_harness.events import types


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
        self.events.append({"position": len(self.events) + 1, "event_type": kind, "payload": payload, "time_utc": at})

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
        return [e["payload"] for e in self.events]


def _restarted(log: Log, clock: list[float], wall: list[float], service: str = "planner") -> problems.Reporter:
    return problems.Reporter(
        service, log.emit, clock=lambda: clock[0], wall=lambda: wall[0], read=log.read, flush=log.flush
    )


def test_a_restarted_reporter_holds_a_problem_its_service_sent_within_the_hour():
    """The hold lived in the process's memory, so the first repeat after each deploy's restart was sent at once:
    restarts added sightings of a problem that happened no more often."""
    clock, wall = [0.0], [1_000_000.0]
    log = Log(wall)
    _restarted(log, clock, wall).emit(_record(logging.ERROR, "could not read %s", "g-1"))
    assert len(log.events) == 1

    # Ten minutes on, a deploy restarts the service: a new process, whose clock starts again.
    clock[0], wall[0] = 0.0, 1_000_600.0
    after = _restarted(log, clock, wall)
    after.emit(_record(logging.ERROR, "could not read %s", "g-2"))
    assert len(log.events) == 1, "held: the service sent this problem ten minutes ago"

    # The hour counts from the send before the restart.
    clock[0], wall[0] = 3000.0, 1_003_600.0
    after.emit(_record(logging.ERROR, "could not read %s", "g-3"))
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

    reporter.close()

    assert len(log.events) == 2, "one event for what the problem held"
    held = log.sent()[1]
    assert held["count"] == 2 and held["named"] == ["t-000000000001", "t-000000000002"]
    assert held["held_since"].startswith("1970-01-12T13:47:40")
    assert held["signature"] == log.sent()[0]["signature"] and held["level"] == "WARNING"
    jsonschema.validate(held, types.by_key()[(problems.EVENT, problems.VERSION)].json_schema)
    assert log.flushed == 1, "it is sent before the process ends"

    reporter.close()
    assert len(log.events) == 2, "closing again sends nothing more"


def test_a_reporter_whose_event_read_fails_starts_empty_and_still_sends():
    sent: list[dict] = []

    def read(*args: object, **filters: str) -> dict:
        raise remote.Unreachable("events", "GET /v1/events")

    reporter = problems.Reporter("planner", lambda kind, payload, **fields: sent.append(payload), read=read)
    reporter.emit(_record(logging.ERROR, "could not read %s", "g-1"))

    assert len(sent) == 1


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
    assert fields["schema_version"] == problems.VERSION == 6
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
