"""Each logged problem kept for a week, read from its events once each (VL-15200)."""

import logging
import uuid
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from meta_harness import db, migrations, problems
from meta_harness.health import deploys, feeds, rules, store
import goal_rows


@pytest.fixture(scope="module", autouse=True)
def migrated():
    """The planner's tables, or a skip when no Postgres is at MH_DATABASE_URL."""
    try:
        with db.connect() as conn:
            migrations.apply(conn)
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


NOW = datetime(2026, 12, 4, 12, tzinfo=UTC)


class Events:
    """The event service's read of service_problem events, after a position, a page at a time, and of the
    deploy_window events the VM sent (health/deploys.py)."""

    def __init__(self, events: list[dict], windows: list[dict] | None = None):
        self.events = events
        self.windows = windows or []
        self.reads = 0
        self.told: list[dict] = []

    def emit(self, kind: str, payload: dict, **fields: str) -> None:
        if kind == feeds.CHANGED:
            self.told.append(payload)

    def read(self, from_position: int = 0, limit: int = 500, **filters: str) -> dict:
        if filters == {"event_type": deploys.EVENT}:
            return {"events": [e for e in self.windows if e["position"] > from_position][:limit]}
        self.reads += 1
        assert filters == {"event_type": problems.EVENT}
        return {"events": [e for e in self.events if e["position"] > from_position][:limit]}


def problem(position: int, hours_ago: float, signature: str = "sig-a", **payload) -> dict:
    """A service_problem event as version 3 sends it; a payload's own fields replace the defaults."""
    return {
        "position": position,
        "time_utc": (NOW - timedelta(hours=hours_ago)).isoformat(),
        "payload": {
            "service": "planner",
            "level": "WARNING",
            "signature": signature,
            "template_signature": f"template-{signature}",
            "message": "goal g-073fb2a27c1c could not write its update",
            "count": 1,
            **payload,
        },
    }


@pytest.fixture
def conn():
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "TRUNCATE planner.health_problem, planner.health_sighting, planner.health_deploy, planner.health_observation"
        )
        conn.execute("UPDATE planner.health_cursor SET position = 0, deploy_position = 0")
        # Each problem's filing key (filing.FILING_KEY): the tests use the same signatures, each with a new tracker.
        conn.execute("DELETE FROM planner.filing WHERE key LIKE 'system-health:%'")
        yield conn


def test_each_event_is_read_once_and_a_version_1_event_names_what_its_message_names(conn):
    events = Events([problem(1, 3), problem(2, 2, logger="meta_harness.planner", path="src/x.py", line=7, named=[])])
    assert store.ingest(conn, events, now=NOW) == 2
    assert store.ingest(conn, events, now=NOW) == 0
    rows = conn.execute("SELECT named FROM planner.health_sighting ORDER BY position").fetchall()
    # Version 1 has no `named`, so it is read from the message; version 2 says what it named.
    assert [r[0] for r in rows] == [["g-073fb2a27c1c"], []]
    row = conn.execute("SELECT logger, path, line, first_seen, last_seen FROM planner.health_problem").fetchone()
    assert row[:3] == ("meta_harness.planner", "src/x.py", 7)
    assert row[3] < row[4]


def test_a_backlog_is_read_a_page_at_a_time(conn, monkeypatch):
    monkeypatch.setattr(store, "PAGE", 2)
    events = Events([problem(n, 1) for n in range(1, 6)])
    assert store.ingest(conn, events, now=NOW) == 5
    assert conn.execute("SELECT position FROM planner.health_cursor").fetchone()[0] == 5


def test_a_sweep_works_out_kinds_and_priority_and_forgets_what_is_older_than_a_week(conn):
    events = Events(
        [
            problem(1, 1, "sig-work", named=["t-61885281a206"], logger="l", path="p", line=1),
            problem(2, 1, "sig-loud", level="ERROR", count=30, named=[], logger="l", path="p", line=2, mark="defect"),
            problem(3, 1, "sig-setup", mark="setup", named=[], logger="l", path="p", line=3),
            problem(4, 24 * 9, "sig-old", named=[], logger="l", path="p", line=4),
        ]
    )
    store.ingest(conn, events, now=NOW)
    found = {p["signature"]: p for p in store.refresh(conn, now=NOW)}
    assert "sig-old" not in found
    assert (found["sig-work"]["kind"], found["sig-work"]["priority"]) == (rules.WORK, rules.NORMAL)
    assert (found["sig-loud"]["kind"], found["sig-loud"]["priority"]) == (rules.DEFECT, rules.HIGH)
    assert found["sig-setup"]["kind"] == rules.SETUP
    # What was worked out is kept, so the next sweep starts from it.
    kept = conn.execute("SELECT priority, high_by FROM planner.health_problem WHERE signature = 'sig-loud'").fetchone()
    assert kept == (rules.HIGH, rules.BY_LINES)
    # An outside system's outage behind a problem makes it one.
    outage = {p["signature"]: p for p in store.refresh(conn, outage=lambda p: p["signature"] == "sig-work", now=NOW)}
    assert outage["sig-work"]["kind"] == rules.OUTAGE


def test_a_sweep_that_cannot_read_still_works_out_what_it_keeps_and_never_raises(conn, caplog, monkeypatch):
    class Down:
        def read(self, *args, **kwargs):
            raise ConnectionError("the event service is down")

    worked: list[bool] = []
    monkeypatch.setattr(store, "refresh", lambda conn, outage, lines, suggestions, **more: worked.append(True) or [])
    with caplog.at_level("WARNING"):
        store.sweep(Down(), now=NOW)
    assert worked == [True]
    assert any("system health read no new problems this pass" in r.getMessage() for r in caplog.records)


def test_an_event_too_new_to_have_settled_waits_for_the_next_sweep(conn):
    events = Events([problem(1, 1), problem(2, 0.001), problem(3, 1)])
    assert store.ingest(conn, events, now=NOW) == 1
    assert conn.execute("SELECT position FROM planner.health_cursor").fetchone()[0] == 1
    assert store.ingest(conn, events, now=NOW + timedelta(minutes=5)) == 2


def test_a_bad_clock_cannot_stall_the_page_or_hide_a_real_failure(conn: psycopg.Connection) -> None:
    future = {**problem(1, 0), "time_utc": "2099-12-31T00:00:00Z"}
    bad_id = batch(2, 1, NOW - timedelta(hours=1), NOW - timedelta(hours=1))
    bad_id["payload"]["observation_id"] += "\n"
    events = Events([future, bad_id, problem(3, 1), problem(4, -1 / 60)])
    assert store.ingest(conn, events, now=NOW) == 3
    assert conn.execute("SELECT position FROM planner.health_sighting").fetchall() == [(3,)]
    assert store.ingest(conn, events, now=NOW + timedelta(minutes=2)) == 1
    assert conn.execute("SELECT position FROM planner.health_sighting ORDER BY position").fetchall() == [(3,), (4,)]


def test_an_event_older_than_a_week_or_with_no_time_counts_for_nothing_and_is_passed(conn):
    unreadable = {**problem(2, 1, "sig-b"), "time_utc": "not a time"}
    events = Events([problem(1, 24 * 9, "sig-a"), unreadable, problem(3, 1, "sig-c")])
    assert store.ingest(conn, events, now=NOW) == 3
    kept = [r[0] for r in conn.execute("SELECT signature FROM planner.health_problem ORDER BY signature")]
    assert kept == ["sig-c"]
    assert conn.execute("SELECT position FROM planner.health_cursor").fetchone()[0] == 3


def test_a_version_2_event_sets_the_mark_and_clears_one_its_call_dropped(conn):
    marked = problem(1, 2, logger="l", path="p", line=1, mark="setup", named=[])
    store.ingest(conn, Events([marked]), now=NOW)
    assert conn.execute("SELECT mark FROM planner.health_problem").fetchone()[0] == "setup"
    # A version 1 event says nothing of a mark, and leaves it.
    store.ingest(conn, Events([marked, problem(2, 1.5)]), now=NOW)
    assert conn.execute("SELECT mark FROM planner.health_problem").fetchone()[0] == "setup"
    store.ingest(
        conn, Events([marked, problem(2, 1.5), problem(3, 1, logger="l", path="p", line=1, named=[])]), now=NOW
    )
    assert conn.execute("SELECT mark FROM planner.health_problem").fetchone()[0] is None


def test_a_problem_unseen_for_a_week_is_over(conn):
    store.ingest(conn, Events([problem(1, 24 * 6.5, "sig-going", named=["t-61885281a206"])]), now=NOW)
    found = {p["signature"]: p for p in store.refresh(conn, now=NOW)}
    assert found["sig-going"]["kind"] == rules.WORK
    assert store.refresh(conn, now=NOW + timedelta(days=1)) == []


def batch(position: int, count: int, first: datetime, last: datetime) -> dict:
    """A version 7 report, delivered ten minutes ago."""
    event = problem(
        position,
        1 / 6,
        "a" * 24,
        template_signature="b" * 16,
        logger="l",
        path="p",
        line=1,
        named=[],
        observation_id=str(uuid.uuid4()),
        source_id="planner",
        first_at=first.isoformat(),
        last_at=last.isoformat(),
        count=count,
        earlier_named=[],
        last_named=[],
    )
    return {**event, "schema_version": 7, "source": "planner"}


def test_a_held_burst_counts_when_it_happened_not_when_it_was_sent(conn):
    burst = batch(1, 30, NOW - timedelta(days=5), NOW - timedelta(hours=1))
    store.ingest(conn, Events([burst]), now=NOW)
    rows = conn.execute("SELECT at, count FROM planner.health_sighting ORDER BY at").fetchall()
    assert [(at.date(), count) for at, count in rows] == [
        ((NOW - timedelta(days=5)).date(), 29),
        ((NOW - timedelta(hours=1)).date(), 1),
    ]
    found = {p["signature"]: p for p in store.refresh(conn, now=NOW)}
    assert found["a" * 24]["priority"] == rules.NORMAL


@pytest.mark.parametrize("count", [1, 5])
def test_an_old_writer_s_held_batch_proves_no_occurrence_at_delivery(conn, count: int) -> None:
    first = NOW - timedelta(days=3)
    old = {**problem(1, 0.5, count=count, held_since=first.isoformat()), "schema_version": 6}
    store.ingest(conn, Events([old]), now=NOW)
    assert conn.execute("SELECT at, count FROM planner.health_sighting").fetchall() == [(first, count)]
    assert store.seen_after(conn, "sig-a", NOW - timedelta(days=1)) == []


def test_a_shutdown_three_days_later_and_a_retry_add_no_occurrence(conn) -> None:
    first, last = NOW - timedelta(days=3, minutes=1), NOW - timedelta(days=3)
    delivered = NOW - timedelta(minutes=5)
    wall = [first.timestamp()]
    sent: list[dict] = []

    def emit(kind: str, payload: dict, **fields: object) -> None:
        sent.append({"payload": payload, "source": "planner", "time_utc": delivered.isoformat(), **fields})

    reporter = problems.Reporter("planner", emit, clock=lambda: 0, wall=lambda: wall[0])
    reporter.emit(logging.LogRecord("logger", logging.WARNING, "p", 1, "lost %s", ("initial",), None))
    reporter.emit(logging.LogRecord("logger", logging.WARNING, "p", 1, "lost %s", ("t-111111111111",), None))
    wall[0] = last.timestamp()
    reporter.emit(logging.LogRecord("logger", logging.WARNING, "p", 1, "lost %s", ("t-222222222222",), None))
    wall[0] = delivered.timestamp()
    reporter.close()
    held = sent[1]
    events = Events([{**held, "position": 1}])
    assert store.ingest(conn, events, now=NOW) == 1
    events.events.append({**held, "position": 2, "event_id": str(uuid.uuid4())})
    assert store.ingest(conn, events, now=NOW) == 1
    assert conn.execute("SELECT at, count, named FROM planner.health_sighting ORDER BY at").fetchall() == [
        (first, 1, ["t-111111111111"]),
        (last, 1, ["t-222222222222"]),
    ]
    assert conn.execute(
        "SELECT source_id, position, reported_at, received_at FROM planner.health_observation"
    ).fetchall() == [("planner", 1, delivered, NOW)]
    [row] = store.refresh(conn, now=NOW)
    assert (row["first_seen"], row["last_seen"], row["applies"]) == (first, last, False)
    assert store.seen_after(conn, row["signature"], NOW - timedelta(days=1)) == []


def test_late_evidence_cannot_replace_a_newer_report_from_an_old_writer(conn) -> None:
    last = NOW - timedelta(days=3)
    held = batch(2, 1, last, last)
    held["payload"].update(message="old", mark="defect", frames=["old"])
    newer = problem(1, 1, "a" * 24, message="new", mark="setup", logger="l", frames=["new"])
    store.ingest(conn, Events([newer, held]), now=NOW)
    assert conn.execute(
        "SELECT first_seen, last_seen, message, mark, frames FROM planner.health_problem"
    ).fetchone() == (last, NOW - timedelta(hours=1), "new", "setup", ["new"])


def test_late_exceptions_follow_their_own_clock_when_the_newest_message_has_no_frames(conn: psycopg.Connection) -> None:
    newest = problem(1, 1, "a" * 24, message="latest message")
    old = problem(2, 4, "a" * 24, frames=["old"])
    later = NOW - timedelta(hours=2)
    raised = batch(3, 1, later, later)
    raised["payload"]["frames"] = ["latest exception"]
    out_of_order = problem(4, 3, "a" * 24, frames=["older exception"])
    store.ingest(conn, Events([newest, old, raised, out_of_order]), now=NOW)
    assert conn.execute("SELECT message, frames, frames_at FROM planner.health_problem").fetchone() == (
        "latest message",
        ["latest exception"],
        later,
    )


def test_a_frameless_message_cannot_redate_frames_from_before_the_upgrade(conn: psycopg.Connection) -> None:
    legacy = problem(1, 4, "a" * 24, frames=["legacy"])
    store.ingest(conn, Events([legacy]), now=NOW)
    conn.execute("UPDATE planner.health_problem SET frames_at = NULL")
    latest = problem(2, 1, "a" * 24, message="latest")
    late = problem(3, 2, "a" * 24, frames=["newer frames"])
    store.ingest(conn, Events([latest, late]), now=NOW)
    assert conn.execute("SELECT message, frames, frames_at FROM planner.health_problem").fetchone() == (
        "latest",
        ["newer frames"],
        NOW - timedelta(hours=2),
    )


def test_invalid_unknown_and_expired_observations_do_not_block_the_next_report(conn) -> None:
    old, last = NOW - timedelta(days=8), NOW - timedelta(hours=1)
    bad = batch(1, 1, last, last)
    bad["payload"]["count"] = 0
    unknown = {**batch(2, 1, last, last), "schema_version": 8}
    events = Events([bad, unknown, batch(3, 1, old, old), batch(4, 1, last, last)])
    assert store.ingest(conn, events, now=NOW) == 4
    assert conn.execute("SELECT position FROM planner.health_sighting").fetchall() == [(4,)]
    assert conn.execute("SELECT position FROM planner.health_observation").fetchall() == [(4,)]
    store.refresh(conn, now=NOW + store.WEEK)
    assert conn.execute("SELECT count(*) FROM planner.health_observation").fetchone() == (0,)


def test_a_sweep_works_out_priority_with_the_sysadmins_lines_and_suggestions(conn, monkeypatch):
    given: list[tuple[rules.Lines, bool]] = []
    monkeypatch.setattr(
        store, "refresh", lambda conn, outage, lines, suggestions, **more: given.append((lines, suggestions))
    )
    store.sweep(Events([]), lines=rules.Lines(per_day=5, spread=2, hours=3), suggestions=False, now=NOW)
    assert given == [(rules.Lines(per_day=5, spread=2, hours=3), False)]


def test_a_version_2_event_is_kept_under_the_signature_version_3_sends_for_it(conn):
    """VL-15223: a service still running the old code during a deploy sends the template signature alone."""
    old = problem(1, 1, "tmpl", logger="l", path="src/a.py", line=1, named=[])
    del old["payload"]["template_signature"]
    first = problem(2, 1, problems.with_path("tmpl", "src/a.py"), logger="l", path="src/a.py", line=1, named=[])
    first["payload"]["template_signature"] = "tmpl"
    other = problem(3, 1, problems.with_path("tmpl", "src/b.py"), logger="l", path="src/b.py", line=1, named=[])
    other["payload"]["template_signature"] = "tmpl"
    v1 = problem(4, 1, "sig-v1")
    del v1["payload"]["template_signature"]
    store.ingest(conn, Events([old, first, other, v1]), now=NOW)
    rows = dict(conn.execute("SELECT signature, template_signature FROM planner.health_problem").fetchall())
    assert rows == {
        problems.with_path("tmpl", "src/a.py"): "tmpl",
        problems.with_path("tmpl", "src/b.py"): "tmpl",
        "sig-v1": "sig-v1",
    }
    counts = dict(conn.execute("SELECT signature, sum(count) FROM planner.health_sighting GROUP BY 1").fetchall())
    assert counts[problems.with_path("tmpl", "src/a.py")] == 2, "the two files' counts never add up"


# Signatures from before version 3: 16 hex digits.
OLD_A, OLD_NONE = "a" * 16, "b" * 16


def _old_row(conn, signature: str, path: str, **columns) -> None:
    """A row as the code before version 3 kept it: no template signature."""
    values = {
        "signature": signature, "service": "planner", "logger": "l", "level": "ERROR", "path": path, "line": 3,
        "message": "boom", "first_seen": NOW - timedelta(hours=5), "last_seen": NOW - timedelta(hours=1),
        **columns,
    }  # fmt: skip
    names = ", ".join(values)
    marks = ", ".join(["%s"] * len(values))
    conn.execute(f"INSERT INTO planner.health_problem ({names}) VALUES ({marks})", list(values.values()))


@pytest.fixture
def goal(conn):
    """A System health goal made for OLD_A, and the tables resign moves with a row, empty."""
    conn.execute("TRUNCATE planner.health_spend")
    made = f"g-{uuid.uuid4().hex[:12]}"
    goal_rows.insert(
        conn,
        "root",
        goal_id=made,
        statement="fix",
        repos=["o/muxxy"],
        label="l",
        modality="standard",
        modality_source="default",
        source=["system_health", OLD_A],
        audience="sysadmin",
        owner=None,
    )
    yield made
    conn.execute("DELETE FROM planner.goal WHERE id = %s", (made,))
    conn.execute("TRUNCATE planner.health_spend")


def test_a_row_keyed_before_signatures_held_the_file_moves_whole_with_what_names_it(conn, goal):
    """VL-15223: production's rows carry sysadmin choices, an issue and a goal. Each moves to the signature version 3
    sends for it, so no choice is lost and its issue is found again by its template signature."""
    _old_row(
        conn, OLD_A, "src/a.py", state="dismissed", kind_chosen="setup", dismissed_for="good",
        dismissed_reason="not ours", issue_ref="jira:VL-9", goal_id="g-000000000abc", regressed_count=2,
    )  # fmt: skip
    _old_row(conn, OLD_NONE, "")
    conn.execute(
        "INSERT INTO planner.health_sighting (signature, position, at, service, level, count) "
        "VALUES (%s, 1, %s, 'planner', 'ERROR', 4)",
        (OLD_A, NOW),
    )
    conn.execute(
        "INSERT INTO planner.health_spend (at, signature, what, usd) VALUES (%s, %s, 'draft', 1)", (NOW, OLD_A)
    )
    assert store.resign(conn) == 1
    assert store.resign(conn) == 0, "a moved row is never moved again"
    new = problems.with_path(OLD_A, "src/a.py")
    moved = store.one(conn, new, NOW)["row"]
    assert (moved["template_signature"], moved["split_from"]) == (OLD_A, OLD_A)
    assert (moved["state"], moved["kind_chosen"], moved["dismissed_reason"], moved["issue_ref"]) == (
        "dismissed", "setup", "not ours", "jira:VL-9",
    )  # fmt: skip
    assert (moved["goal_id"], moved["regressed_count"]) == ("g-000000000abc", 2)
    for table in ("health_sighting", "health_spend"):
        assert conn.execute(f"SELECT signature FROM planner.{table}").fetchall() == [(new,)], table
    assert conn.execute("SELECT source FROM planner.goal WHERE id = %s", (goal,)).fetchone() == (
        ["system_health", new],
    )
    # A row with no path keeps its signature, as a version 1 event with none does.
    kept = conn.execute(
        "SELECT signature, template_signature FROM planner.health_problem WHERE signature = %s", (OLD_NONE,)
    ).fetchone()
    assert kept == (OLD_NONE, OLD_NONE)
    assert conn.execute("SELECT 1 FROM planner.health_problem WHERE signature = %s", (OLD_A,)).fetchone() is None


def test_a_row_the_old_planner_keyed_by_a_version_3_signature_is_never_worked_out_again(conn):
    """Review of VL-15223: the old planner ingests version 3 events during a deploy and leaves their template
    signature empty. Such a row keeps its signature, and its next event fills the template signature."""
    v3 = problems.with_path(OLD_A, "src/a.py")
    _old_row(conn, v3, "src/a.py")
    assert store.resign(conn) == 0
    assert conn.execute("SELECT 1 FROM planner.health_problem WHERE signature = %s", (v3,)).fetchone()
    event = problem(1, 1, v3, logger="l", path="src/a.py", line=3, named=[], template_signature=OLD_A)
    store.ingest(conn, Events([event]), now=NOW)
    rows = conn.execute("SELECT signature, template_signature FROM planner.health_problem").fetchall()
    assert rows == [(v3, OLD_A)]


def test_two_rows_of_one_problem_are_merged_keeping_every_choice(conn, goal):
    """Review of VL-15223: when the old planner already made a row under the new signature, the moved row merges
    into it: the sysadmin's choices, the issue and the fix stay, with every sighting and what names the problem."""
    new = problems.with_path(OLD_A, "src/a.py")
    _old_row(
        conn, OLD_A, "src/a.py", state="dismissed", kind_chosen="setup", kind_chosen_by="root",
        dismissed_for="good", dismissed_reason="not ours", dismissed_at=NOW - timedelta(days=2),
        first_dismissed_at=NOW - timedelta(days=3), issue_ref="jira:VL-9", issue_url="https://t/VL-9",
        fix_sha="abc", regressed_count=2, auto_failed_at=NOW - timedelta(days=4),
        first_seen=NOW - timedelta(days=5), last_seen=NOW - timedelta(hours=3),
    )  # fmt: skip
    _old_row(conn, new, "src/a.py", message="boom again", regressed_count=1, last_seen=NOW - timedelta(minutes=5))
    conn.execute("UPDATE planner.health_problem SET template_signature = NULL WHERE signature = %s", (new,))
    for signature, position in ((OLD_A, 1), (new, 2)):
        conn.execute(
            "INSERT INTO planner.health_sighting (signature, position, at, service, level, count) "
            "VALUES (%s, %s, %s, 'planner', 'ERROR', 3)",
            (signature, position, NOW - timedelta(hours=1)),
        )
    conn.execute(
        "INSERT INTO planner.health_spend (at, signature, what, usd) VALUES (%s, %s, 'draft', 1)", (NOW, OLD_A)
    )
    assert store.resign(conn) == 1
    rows = conn.execute("SELECT signature FROM planner.health_problem").fetchall()
    assert rows == [(new,)]
    row = store.one(conn, new, NOW)["row"]
    assert (row["state"], row["kind_chosen"], row["dismissed_for"], row["dismissed_reason"]) == (
        "dismissed", "setup", "good", "not ours",
    )  # fmt: skip
    assert (row["issue_ref"], row["issue_url"], row["fix_sha"]) == ("jira:VL-9", "https://t/VL-9", "abc")
    assert (row["regressed_count"], row["first_dismissed_at"], row["auto_failed_at"]) == (
        2, NOW - timedelta(days=3), NOW - timedelta(days=4),
    )  # fmt: skip
    assert (row["first_seen"], row["last_seen"]) == (NOW - timedelta(days=5), NOW - timedelta(minutes=5))
    assert (row["message"], row["template_signature"], row["split_from"]) == ("boom again", OLD_A, OLD_A)
    assert conn.execute("SELECT sum(count) FROM planner.health_sighting WHERE signature = %s", (new,)).fetchone() == (
        6,
    )
    for table in ("health_spend",):
        assert conn.execute(f"SELECT signature FROM planner.{table}").fetchall() == [(new,)], table
    assert conn.execute("SELECT source FROM planner.goal WHERE id = %s", (goal,)).fetchone() == (
        ["system_health", new],
    )


def test_another_file_logging_the_same_template_keeps_what_the_sysadmin_settled(conn):
    """Review of VL-15223: a problem dismissed for good, or kept from starting a fix on its own, never comes back
    as new because another file logged the same words."""
    _old_row(
        conn, OLD_A, "src/a.py", state="dismissed", kind_chosen="setup", kind_chosen_by="root",
        dismissed_for="good", dismissed_reason="not ours", dismissed_by="root", dismissed_at=NOW - timedelta(days=1),
        first_dismissed_at=NOW - timedelta(days=1), regressed_count=1, auto_failed_at=NOW - timedelta(days=2),
    )  # fmt: skip
    other = problems.with_path(OLD_A, "src/b.py")
    event = problem(1, 1, other, logger="l", path="src/b.py", line=9, named=[], template_signature=OLD_A)
    store.ingest(conn, Events([event]), now=NOW)
    row = store.one(conn, other, NOW)["row"]
    assert (row["state"], row["kind_chosen"], row["dismissed_for"], row["dismissed_reason"]) == (
        "dismissed", "setup", "good", "not ours",
    )  # fmt: skip
    assert (row["first_dismissed_at"], row["regressed_count"], row["auto_failed_at"]) == (
        NOW - timedelta(days=1), 1, NOW - timedelta(days=2),
    )  # fmt: skip
    assert row["split_from"] is None and row["issue_ref"] is None
    # A dismissal for a time is the sysadmin's for that file alone.
    conn.execute("TRUNCATE planner.health_problem, planner.health_sighting")
    conn.execute("UPDATE planner.health_cursor SET position = 0")
    _old_row(conn, OLD_A, "src/a.py", state="dismissed", dismissed_for="day", dismissed_until=NOW + timedelta(days=1))
    store.ingest(conn, Events([event]), now=NOW)
    assert store.one(conn, other, NOW)["row"]["state"] == rules.SEEN


def test_a_call_naming_the_old_signature_finds_the_moved_row(conn):
    """Review of VL-15223: a Health page opened before the deploy still names the old signature."""
    _old_row(conn, OLD_A, "src/a.py", state="suggested")
    store.resign(conn)
    store.dismiss(conn, OLD_A, "week", "seen enough", "root", NOW)
    new = problems.with_path(OLD_A, "src/a.py")
    assert store.one(conn, OLD_A, NOW)["signature"] == new
    assert store.one(conn, new, NOW)["row"]["dismissed_reason"] == "seen enough"


def test_a_failed_move_is_logged_and_the_ingest_goes_on(conn, monkeypatch, caplog):
    def broken(conn):
        raise RuntimeError("the table is locked")

    monkeypatch.setattr(store, "_resign", broken)
    with caplog.at_level("ERROR"):
        assert store.ingest(conn, Events([problem(1, 1)]), now=NOW) == 1
    [record] = [r for r in caplog.records if r.levelname == "ERROR"]
    assert "could not move the problems" in record.getMessage() and record.problem == "defect"


def test_a_problem_says_what_the_tasks_it_named_spent(conn, monkeypatch):
    """Stuck tasks with one cause are one problem, with what they cost together (supervisor/stops.py)."""
    from decimal import Decimal

    one, two = "t-0123456789ab", "t-ba9876543210"
    events = Events([problem(1, 2, named=[one]), problem(2, 1, named=[two])])
    store.ingest(conn, events, now=NOW)
    asked = []

    def spent(conn, task_ids):
        asked.append(task_ids)
        return {one: Decimal("1.25"), two: Decimal("2.50")}

    monkeypatch.setattr(store, "_spent", spent)
    [shown] = store.listed(conn, now=NOW)
    assert shown["tasks"] == [one, two] and shown["tasks_usd"] == "3.75"
    assert asked == [[one, two]]


def test_a_preview_says_which_defects_other_lines_would_make_high_and_saves_nothing(conn):
    events = Events(
        [
            problem(1, 1, "sig-five", count=5, named=[], logger="l", path="p", line=1, mark="defect"),
            problem(2, 1, "sig-one", named=[], logger="l", path="p", line=2, mark="defect"),
            problem(3, 1, "sig-work", count=50, named=["t-61885281a206"], logger="l", path="p", line=3),
        ]
    )
    store.ingest(conn, events, now=NOW)
    store.refresh(conn, now=NOW)
    shipped = store.preview(conn, rules.Lines(), NOW)
    assert shipped == {"high": [], "defects": 2, "earlier": 0}
    lower = store.preview(conn, rules.Lines(per_day=5), NOW)
    assert [(p["signature"], p["high_now"]) for p in lower["high"]] == [("sig-five", False)]
    # A defect the Health page still shows as high from earlier is counted beside what the lines make high: the
    # settings once said 0 of the week's defects were high while the Health page showed 6 (2026-12-05).
    conn.execute("UPDATE planner.health_problem SET priority = 'high' WHERE signature = 'sig-one'")
    assert store.preview(conn, rules.Lines(), NOW)["earlier"] == 1
    conn.execute("UPDATE planner.health_problem SET priority = 'normal' WHERE signature = 'sig-one'")
    # Nothing was saved: the problem is as the sweep left it.
    assert conn.execute("SELECT priority FROM planner.health_problem WHERE signature = 'sig-five'").fetchone() == (
        rules.NORMAL,
    )


def test_a_warning_three_tasks_shared_is_kept_as_a_pattern_and_offers_no_fix(conn):
    events = Events(
        [problem(n, n, "sig-shared", named=[f"t-{n}"], message=f"task t-{n} is review_unresolved") for n in (1, 2, 3)]
        + [
            problem(
                4,
                1,
                "sig-own",
                level="ERROR",
                named=[],
                message="the planner could not read its settings",
                mark="defect",
            )
        ]
    )
    store.ingest(conn, events, now=NOW)
    found = {p["signature"]: p for p in store.refresh(conn, now=NOW)}
    shared, own = found["sig-shared"], found["sig-own"]
    assert (shared["kind"], shared["shared_work"], store.pattern(shared)) == (rules.DEFECT, True, True)
    assert "send" not in store.buttons(shared) and "file_issue" in store.buttons(shared)
    assert (own["shared_work"], store.pattern(own)) == (False, False) and "file_issue" in store.buttons(own)
    kept = conn.execute("SELECT shared_work FROM planner.health_problem WHERE signature = 'sig-shared'").fetchone()
    assert kept[0] is True


def test_a_setup_problem_logged_with_a_destination_is_served_with_it_and_one_without_is_served_as_before(conn):
    named = problem(1, 2, "sig-a", logger="l", path="p", line=1, mark="setup", named=[], fix_at="github_app")
    plain = problem(2, 2, "sig-b", logger="l", path="q", line=1, mark="setup", named=[])
    store.ingest(conn, Events([named, plain]), now=NOW)
    store.refresh(conn, now=NOW)
    served = {p["signature"]: p for p in store.listed(conn, now=NOW)}
    assert served["sig-a"]["fix_at"] == "github_app"
    assert served["sig-b"]["fix_at"] is None
    # An event from an older service, mid-deploy, leaves the destination in place.
    store.ingest(conn, Events([named, plain, problem(3, 1, "sig-a", logger="l", path="p", line=1, named=[])]), now=NOW)
    assert (
        conn.execute("SELECT fix_at FROM planner.health_problem WHERE signature = 'sig-a'").fetchone()[0]
        == "github_app"
    )


def window(
    position: int, hours_ago: float, state: str, commit: str = "c1", outcome: str = "", deploy_id: str = ""
) -> dict:
    """A deploy_window event the VM's update sent: its start and end share the id, by default one from the commit."""
    return {
        "position": position,
        "time_utc": (NOW - timedelta(hours=hours_ago)).isoformat(),
        "payload": {"state": state, "deploy_id": deploy_id or f"d-{commit}", "commit": commit, "outcome": outcome},
    }


def test_a_problem_seen_only_while_a_deploy_restarted_the_services_is_the_deploys_and_never_a_defect(conn):
    """docs/technical-design.md, "Deploys": a deploy's interruptions never reach the sysadmin as Muxxy's defects."""
    started, ended = window(1, 3, deploys.STARTED), window(2, 2.9, deploys.ENDED, outcome="updated")
    events = Events(
        [problem(1, 2.95, "sig-cut", level="ERROR", count=40, mark="defect", named=[], logger="l", path="p", line=1)],
        [started, ended],
    )
    assert deploys.ingest(conn, events, NOW) == 2
    store.ingest(conn, events, now=NOW)

    found = {p["signature"]: p for p in store.refresh(conn, now=NOW)}

    cut = found["sig-cut"]
    assert (cut["kind"], cut["priority"], cut["state"]) == (rules.DEPLOY, rules.NORMAL, rules.SEEN)
    assert not store.attention({**cut, "buttons": store.buttons(cut)})
    assert "file_issue" not in store.buttons(cut) and "send" not in store.buttons(cut)


def test_a_problem_only_deploys_caused_is_the_deploys_again_once_a_sysadmin_takes_a_choice_back(conn):
    """The page works one problem out again at once, as the next sweep would."""
    events = Events(
        [problem(1, 2.95, "sig-cut", level="ERROR", count=40, mark="defect", named=[], logger="l", path="p", line=1)],
        [window(1, 3, deploys.STARTED), window(2, 2.9, deploys.ENDED)],
    )
    deploys.ingest(conn, events, NOW)
    store.ingest(conn, events, now=NOW)
    store.refresh(conn, now=NOW)

    def shown() -> tuple[str, str, str]:
        [row] = store.listed(conn, now=NOW)
        return row["kind"], row["priority"], row["state"]

    store.choose_kind(conn, "sig-cut", rules.DEFECT, "root@example.com", now=NOW)
    assert shown()[0] == rules.DEFECT
    store.choose_kind(conn, "sig-cut", None, "root@example.com", now=NOW)

    assert shown() == (rules.DEPLOY, rules.NORMAL, rules.SEEN)


def test_a_deploy_event_that_commits_after_a_later_one_was_read_is_still_read(conn):
    """The log gives positions before it commits, so an event can appear behind one already read. Neither is read
    until a minute has gone by, as service_problem events are."""
    late, newer = window(1, 0.5 / 60, deploys.STARTED), window(2, 0.4 / 60, deploys.ENDED)
    assert deploys.ingest(conn, Events([], [newer]), NOW) == 0, "it may have one behind it that has not committed"
    assert deploys.ingest(conn, Events([], [late, newer]), NOW + store.SETTLED) == 2
    [only] = deploys.windows(conn, NOW - timedelta(days=7))
    assert only.end < only.start + deploys.LONGEST, "its end was paired with its start"


def test_a_problem_that_goes_on_after_the_deploy_is_judged_by_what_came_after(conn):
    events = Events(
        [
            problem(1, 2.95, "sig-on", level="ERROR", mark="defect", named=[], logger="l", path="p", line=1),
            problem(2, 1, "sig-on", level="ERROR", mark="defect", named=[], logger="l", path="p", line=1),
        ],
        [window(1, 3, deploys.STARTED), window(2, 2.9, deploys.ENDED)],
    )
    deploys.ingest(conn, events, NOW)
    store.ingest(conn, events, now=NOW)

    found = {p["signature"]: p for p in store.refresh(conn, now=NOW)}

    assert found["sig-on"]["kind"] == rules.DEFECT


def test_an_end_closes_its_own_deploy_and_a_window_reaches_a_little_past_it(conn):
    deploys.ingest(
        conn,
        Events(
            [],
            [
                window(1, 5, deploys.STARTED, "c1"),
                window(2, 4.9, deploys.ENDED, "c1"),
                window(3, 3, deploys.STARTED, "c2"),
                window(4, 2.8, deploys.ENDED, "c2", "rolled_back"),
            ],
        ),
        NOW,
    )

    found = sorted(deploys.windows(conn, NOW - timedelta(days=7)), key=lambda w: w.start)

    assert [(w.start, w.end) for w in found] == [
        (NOW - timedelta(hours=5), NOW - timedelta(hours=4.9) + deploys.AFTER),
        (NOW - timedelta(hours=3), NOW - timedelta(hours=2.8) + deploys.AFTER),
    ]
    assert conn.execute("SELECT outcome FROM planner.health_deploy WHERE commit = 'c2'").fetchone() == ("rolled_back",)


def test_an_end_whose_start_never_came_closes_no_other_deploy(conn):
    """Review of VL-15388: an older deploy's lost end once let a later rollback's end stretch its window over hours of
    real defects."""
    events = Events(
        [problem(1, 5, "sig-real", level="ERROR", count=30, mark="defect", named=[], logger="l", path="p", line=1)],
        [window(1, 10, deploys.STARTED, "c1"), window(2, 1, deploys.ENDED, "c2", "rolled_back")],
    )
    deploys.ingest(conn, events, NOW)
    store.ingest(conn, events, now=NOW)

    (only,) = deploys.windows(conn, NOW - timedelta(days=7))
    found = {p["signature"]: p for p in store.refresh(conn, now=NOW)}

    assert only.end - only.start == deploys.LONGEST
    assert (found["sig-real"]["kind"], found["sig-real"]["priority"]) == (rules.DEFECT, rules.HIGH)


def test_a_window_lasts_no_longer_than_an_update_runs_whenever_its_end_came(conn):
    deploys.ingest(conn, Events([], [window(1, 10, deploys.STARTED), window(2, 1, deploys.ENDED)]), NOW)

    (only,) = deploys.windows(conn, NOW - timedelta(days=7))

    assert only.end - only.start == deploys.LONGEST + deploys.AFTER


def test_a_problem_that_goes_on_for_hours_still_goes_on_across_a_deploy():
    """Review of VL-15388: dropping a deploy's sightings broke a streak, and a defect fell from high to normal."""
    seen = [rules.Sighting(NOW - timedelta(minutes=80 * n), "planner", "ERROR", 1) for n in range(8)]
    found = [deploys.Window(NOW - timedelta(minutes=165), NOW - timedelta(minutes=150))]

    assert deploys.outside(seen, found) != seen
    assert rules.hours_on_end(deploys.bridged(seen, found), NOW) == rules.hours_on_end(seen, NOW)
    assert sum(s.count for s in deploys.bridged(seen, found)) == len(seen) - 1


@pytest.mark.parametrize(("start", "end"), [(180, 140), (160, 100), (180, 100), (180, 170), (130, 100)])
def test_held_records_overlapping_a_restart_cannot_count_outside_it(start: int, end: int) -> None:
    found = [deploys.Window(NOW - timedelta(minutes=170), NOW - timedelta(minutes=130))]
    held = rules.Sighting(
        NOW - timedelta(minutes=start), "planner", "ERROR", 9, ("t-111111111111",), until=NOW - timedelta(minutes=end)
    )
    assert deploys.outside([held], found) == []
    [bridge] = deploys.bridged([held], found)
    assert (bridge.at, bridge.count, bridge.named) == (held.at, 0, ())


def test_a_legacy_batch_across_a_restart_keeps_its_count_and_ids_only_in_history(conn: psycopg.Connection) -> None:
    first = NOW - timedelta(hours=4)
    names = ["t-111111111111", "t-222222222222", "t-333333333333"]
    old = problem(1, 2.95, count=20, held_since=first.isoformat(), named=names, mark="defect")
    old["schema_version"] = 6
    # The window can arrive after the problem report.
    store.ingest(conn, Events([old]), now=NOW)
    deploys.ingest(conn, Events([], [window(1, 3, deploys.STARTED), window(2, 2.9, deploys.ENDED)]), NOW)
    [row] = store.refresh(conn, now=NOW)
    assert (row["kind"], row["priority"], row["last_seen"]) == (rules.DEPLOY, rules.NORMAL, first)
    assert store.seen_after(conn, "sig-a", NOW - timedelta(hours=5)) == []
    history = store.one(conn, "sig-a", NOW)
    assert history["counts"]["day"] == 20 and history["tasks"] == names


def test_only_the_last_record_after_a_restart_counts_for_priority_and_verification(conn: psycopg.Connection) -> None:
    last = NOW - timedelta(hours=1)
    held = batch(1, 20, NOW - timedelta(hours=2.95), last)
    earlier = ["t-111111111111"]
    held["payload"].update(mark="defect", named=earlier, earlier_named=earlier)
    events = Events([held], [window(1, 3, deploys.STARTED), window(2, 2.9, deploys.ENDED)])
    deploys.ingest(conn, events, NOW)
    store.ingest(conn, events, NOW)
    [row] = store.refresh(conn, now=NOW)
    assert (row["kind"], row["priority"]) == (rules.DEFECT, rules.NORMAL)
    assert store.preview(conn, rules.Lines(), NOW) == {"high": [], "defects": 1, "earlier": 0}
    assert store.seen_after(conn, row["signature"], NOW - timedelta(hours=4)) == [
        rules.Sighting(last, "planner", "WARNING", 1)
    ]
    assert store.one(conn, row["signature"], NOW)["counts"]["day"] == 20, "history keeps the full batch"


def test_two_individually_timed_records_can_be_split_at_a_deploy(conn: psycopg.Connection) -> None:
    first = NOW - timedelta(hours=4)
    held = batch(1, 2, first, NOW - timedelta(hours=2.95))
    events = Events([held], [window(1, 3, deploys.STARTED), window(2, 2.9, deploys.ENDED)])
    deploys.ingest(conn, events, NOW)
    store.ingest(conn, events, NOW)
    assert store.seen_after(conn, held["payload"]["signature"], NOW - timedelta(hours=5)) == [
        rules.Sighting(first, "planner", "WARNING", 1)
    ]


def test_a_held_record_keeps_when_it_last_happened(conn):
    burst = batch(1, 5, NOW - timedelta(hours=2), NOW - timedelta(hours=1))
    store.ingest(conn, Events([burst]), now=NOW)

    seen = store.seen_after(conn, "a" * 24, NOW - timedelta(hours=3))

    assert sorted((s.at, s.until, s.count) for s in seen) == [
        (NOW - timedelta(hours=2), NOW - timedelta(hours=1), 4),
        (NOW - timedelta(hours=1), None, 1),
    ]


def test_what_a_deploy_logged_never_counts_after_a_fix_or_a_closed_issue(conn):
    """Review of VL-15388: a sighting inside a later deploy's window marked a fix regressed and reopened issues."""
    events = Events(
        [
            problem(1, 2.95, "sig-fixed", level="ERROR", mark="defect", named=[], logger="l", path="p", line=1),
            problem(2, 1, "sig-back", level="ERROR", mark="defect", named=[], logger="l", path="p", line=1),
        ],
        [window(1, 3, deploys.STARTED), window(2, 2.9, deploys.ENDED)],
    )
    deploys.ingest(conn, events, NOW)
    store.ingest(conn, events, now=NOW)

    assert store.seen_after(conn, "sig-fixed", NOW - timedelta(hours=4)) == []
    assert [s.at for s in store.seen_after(conn, "sig-back", NOW - timedelta(hours=4))] == [NOW - timedelta(hours=1)]


def test_a_filed_problem_keeps_its_kind_while_only_deploys_log_it(conn):
    events = Events(
        [problem(1, 2.95, "sig-filed", level="ERROR", count=40, mark="defect", named=[], logger="l", path="p", line=1)],
        [window(1, 3, deploys.STARTED), window(2, 2.9, deploys.ENDED)],
    )
    deploys.ingest(conn, events, NOW)
    store.ingest(conn, events, now=NOW)
    conn.execute("UPDATE planner.health_problem SET state = %s, kind = %s", (rules.FILED, rules.DEFECT))

    found = {p["signature"]: p for p in store.refresh(conn, now=NOW)}

    assert (found["sig-filed"]["kind"], found["sig-filed"]["state"]) == (rules.DEFECT, rules.FILED)


def test_a_deploys_problem_whose_step_failed_still_needs_a_sysadmin():
    cut = {"state": rules.SEEN, "kind": rules.DEPLOY, "message": "x", "buttons": [], "priority": rules.NORMAL}

    assert not store.attention(cut)
    assert store.attention({**cut, "filing_error": "the tracker refused it"})


def test_a_problem_kept_under_a_signature_made_from_a_message_with_its_values_keeps_its_sightings_and_issue(conn, goal):
    """Two rows of one Temporal line (one per workflow) move to the one signature made from the message with its
    values replaced, merged, each keeping its sightings and the issue."""
    logger, path = "temporalio.worker", "src/a.py"
    first = "Failed activation on workflow W with ID wf-1 and run ID 7d1c0c1e"
    second = "Failed activation on workflow W with ID wf-2 and run ID 9a9a9a9a"
    olds = [problems.with_path(problems.hashed(logger, text), path) for text in (first, second)]
    new = problems.with_path(problems.hashed(logger, problems.masked(first)), path)
    assert olds[0] != olds[1] and problems.masked(first) == problems.masked(second)
    _old_row(conn, olds[0], path, logger=logger, message=first, samples=[first], issue_ref="jira:VL-9")
    _old_row(conn, olds[1], path, logger=logger, message=second, samples=[second])
    # A row whose log call had values of its own: its signature is not its message's, so it stays.
    other = problems.with_path(problems.hashed(logger, "could not read %s"), path)
    _old_row(conn, other, path, logger=logger, message="could not read 7", samples=["could not read 7"])
    for position, signature in enumerate(olds, 1):
        conn.execute(
            "INSERT INTO planner.health_sighting (signature, position, at, service, level, count) "
            "VALUES (%s, %s, %s, 'planner', 'ERROR', 3)",
            (signature, position, NOW - timedelta(hours=1)),
        )
    assert store.resign(conn) == 2
    assert store.resign(conn) == 0, "a moved row is never moved again"
    kept = {r[0] for r in conn.execute("SELECT signature FROM planner.health_problem").fetchall()}
    assert kept == {new, other}
    row = store.one(conn, new, NOW)["row"]
    assert row["issue_ref"] == "jira:VL-9" and row["split_from"] in olds
    assert conn.execute("SELECT sum(count) FROM planner.health_sighting WHERE signature = %s", (new,)).fetchone() == (
        6,
    )
    assert store.current(conn, olds[0]) == new or store.current(conn, olds[1]) == new


def _in_window(conn, mark: str, signature: str) -> dict:
    """One problem seen only inside a deploy window, with the given mark, after a sweep."""
    events = Events(
        [problem(1, 2.95, signature, mark=mark, named=[], logger="l", path="p", line=1)],
        [window(1, 3, deploys.STARTED), window(2, 2.9, deploys.ENDED, outcome="updated")],
    )
    deploys.ingest(conn, events, NOW)
    store.ingest(conn, events, now=NOW)
    return {p["signature"]: p for p in store.refresh(conn, now=NOW)}[signature]


def test_a_setup_problem_seen_only_inside_a_deploy_window_is_still_setup_and_needs_attention(conn):
    found = _in_window(conn, "setup", "sig-setup")

    assert found["kind"] == rules.SETUP
    assert store.attention({**found, "buttons": store.buttons(found)})


def test_a_defect_seen_only_inside_a_deploy_window_is_still_the_deploys(conn):
    found = _in_window(conn, "defect", "sig-defect")

    assert found["kind"] == rules.DEPLOY


def test_a_setup_problem_whose_cause_check_passes_no_longer_applies_and_needs_no_attention(conn):
    _in_window(conn, "setup", "sig-setup")

    (found,) = store.refresh(
        conn, now=NOW + timedelta(hours=2), check=lambda p: rules.CauseCheck(False, "fixed"), changed=[]
    )

    assert found["kind"] == rules.SETUP and found["applies"] is False
    assert not store.attention({**found, "buttons": store.buttons(found)})
