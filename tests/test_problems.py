"""A service's errors reach the sysadmin as something that needs them (meta_harness/problems.py)."""

import logging
import time

from meta_harness import problems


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


def test_each_reported_problem_is_something_the_sysadmin_is_told_of_with_the_logs_one_press_away():
    from meta_harness.planner import actions

    found = [
        {
            "signature": "abc",
            "service": "planner",
            "level": "ERROR",
            "message": "could not read goal g-1: timeout. Reload the page.",
            "count": 4,
        },
        {
            "signature": "def",
            "service": "tasks",
            "level": "WARNING",
            "message": "no billing export table yet",
            "count": 1,
        },
    ]

    first, second = actions.for_problems(found)

    assert first["action"] == "fix_problem" and first["asks"] == "Check an error"
    assert (
        first["what"]
        == "The planner reported an error 4 times in the last day: could not read goal g-1: timeout. Reload the page."
    )
    assert first["search"] == "could not read goal g-1: timeout. Reload the page" and first["signature"] == "abc"
    assert second["what"] == "The tasks reported a warning once in the last day: no billing export table yet."
    assert actions.for_problems([]) == []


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
    assert fields["schema_version"] == problems.VERSION == 2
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
