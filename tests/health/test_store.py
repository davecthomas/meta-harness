"""Each logged problem kept for a week, read from its events once each (VL-15200)."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from meta_harness import db, migrations, problems
from meta_harness.health import rules, store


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
    """The event service's read of service_problem events, after a position, a page at a time."""

    def __init__(self, events: list[dict]):
        self.events = events
        self.reads = 0

    def read(self, from_position: int = 0, limit: int = 500, **filters: str) -> dict:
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
        conn.execute("TRUNCATE planner.health_problem, planner.health_sighting")
        conn.execute("UPDATE planner.health_cursor SET position = 0")
        yield conn


def test_each_event_is_read_once_and_a_version_1_event_names_what_its_message_names(conn):
    events = Events([problem(1, 3), problem(2, 2, logger="meta_harness.planner", path="src/x.py", line=7, named=[])])
    assert store.ingest(conn, events) == 2
    assert store.ingest(conn, events) == 0
    rows = conn.execute("SELECT named FROM planner.health_sighting ORDER BY position").fetchall()
    # Version 1 has no `named`, so it is read from the message; version 2 says what it named.
    assert [r[0] for r in rows] == [["g-073fb2a27c1c"], []]
    row = conn.execute("SELECT logger, path, line, first_seen, last_seen FROM planner.health_problem").fetchone()
    assert row[:3] == ("meta_harness.planner", "src/x.py", 7)
    assert row[3] < row[4]


def test_a_backlog_is_read_a_page_at_a_time(conn, monkeypatch):
    monkeypatch.setattr(store, "PAGE", 2)
    events = Events([problem(n, 1) for n in range(1, 6)])
    assert store.ingest(conn, events) == 5
    assert conn.execute("SELECT position FROM planner.health_cursor").fetchone()[0] == 5


def test_a_sweep_works_out_kinds_and_priority_and_forgets_what_is_older_than_a_week(conn):
    events = Events(
        [
            problem(1, 1, "sig-work", named=["t-61885281a206"], logger="l", path="p", line=1),
            problem(2, 1, "sig-loud", level="ERROR", count=30, named=[], logger="l", path="p", line=2),
            problem(3, 1, "sig-setup", mark="setup", named=[], logger="l", path="p", line=3),
            problem(4, 24 * 9, "sig-old", named=[], logger="l", path="p", line=4),
        ]
    )
    store.ingest(conn, events)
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
    monkeypatch.setattr(store, "refresh", lambda conn, outage, lines, suggestions: worked.append(True) or [])
    with caplog.at_level("WARNING"):
        store.sweep(Down())
    assert worked == [True]
    assert any("system health read no new problems this pass" in r.getMessage() for r in caplog.records)


def test_an_event_too_new_to_have_settled_waits_for_the_next_sweep(conn):
    events = Events([problem(1, 1), problem(2, 0.001), problem(3, 1)])
    assert store.ingest(conn, events, now=NOW) == 1
    assert conn.execute("SELECT position FROM planner.health_cursor").fetchone()[0] == 1
    assert store.ingest(conn, events, now=NOW + timedelta(minutes=5)) == 2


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


def test_a_held_burst_counts_when_it_happened_not_when_it_was_sent(conn):
    burst = problem(1, 1, count=30, logger="l", path="p", line=1, named=[])
    burst["payload"]["held_since"] = (NOW - timedelta(days=5)).isoformat()
    store.ingest(conn, Events([burst]), now=NOW)
    rows = conn.execute("SELECT at, count FROM planner.health_sighting ORDER BY at").fetchall()
    assert [(at.date(), count) for at, count in rows] == [
        ((NOW - timedelta(days=5)).date(), 29),
        ((NOW - timedelta(hours=1)).date(), 1),
    ]
    found = {p["signature"]: p for p in store.refresh(conn, now=NOW)}
    assert found["sig-a"]["priority"] == rules.NORMAL


def test_a_sweep_works_out_priority_with_the_sysadmins_lines_and_suggestions(conn, monkeypatch):
    given: list[tuple[rules.Lines, bool]] = []
    monkeypatch.setattr(store, "refresh", lambda conn, outage, lines, suggestions: given.append((lines, suggestions)))
    store.sweep(Events([]), lines=rules.Lines(per_day=5, spread=2, hours=3), suggestions=False)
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


def test_a_row_keyed_before_signatures_held_the_file_moves_whole_with_what_names_it(conn):
    """VL-15223: production's rows carry sysadmin choices, an issue and a goal. Each moves to the signature version 3
    sends for it, so no choice is lost and its issue is found again by its template signature."""
    conn.execute("TRUNCATE planner.health_auto_start, planner.health_spend")
    conn.execute(
        "INSERT INTO planner.health_problem (signature, service, logger, level, path, line, message, first_seen, "
        "last_seen, state, kind_chosen, dismissed_for, dismissed_reason, issue_ref, goal_id, regressed_count) "
        "VALUES ('old-a', 'planner', 'l', 'ERROR', 'src/a.py', 3, 'boom', %s, %s, 'dismissed', 'setup', 'good', "
        "'not ours', 'jira:VL-9', 'g-000000000abc', 2), "
        "('old-none', 'planner', 'l', 'ERROR', '', NULL, 'boom', %s, %s, 'seen', NULL, NULL, NULL, NULL, NULL, 0)",
        (NOW, NOW, NOW, NOW),
    )
    conn.execute(
        "INSERT INTO planner.health_sighting (signature, position, at, service, level, count) "
        "VALUES ('old-a', 1, %s, 'planner', 'ERROR', 4)",
        (NOW,),
    )
    conn.execute(
        "INSERT INTO planner.health_auto_start (goal_id, signature, started_at) VALUES ('g-x', 'old-a', %s)", (NOW,)
    )
    conn.execute("INSERT INTO planner.health_spend (at, signature, what, usd) VALUES (%s, 'old-a', 'draft', 1)", (NOW,))
    goal = f"g-{uuid.uuid4().hex[:12]}"
    conn.execute(
        "INSERT INTO planner.goal (id, created_by, statement, repos, label, modality, modality_source, status, "
        "source, audience) VALUES (%s, 'root', 'fix', ARRAY['o/muxxy'], 'l', 'standard', 'default', 'active', "
        "ARRAY['system_health', 'old-a'], 'sysadmin')",
        (goal,),
    )
    try:
        assert store.resign(conn) == 1
        assert store.resign(conn) == 0, "a moved row is never moved again"
        new = problems.with_path("old-a", "src/a.py")
        moved = store.one(conn, new, NOW)["row"]
        assert moved["template_signature"] == "old-a"
        assert (moved["state"], moved["kind_chosen"], moved["dismissed_reason"], moved["issue_ref"]) == (
            "dismissed", "setup", "not ours", "jira:VL-9",
        )  # fmt: skip
        assert (moved["goal_id"], moved["regressed_count"], moved["first_seen"]) == ("g-000000000abc", 2, NOW)
        for table in ("health_sighting", "health_auto_start", "health_spend"):
            assert conn.execute(f"SELECT signature FROM planner.{table}").fetchall() == [(new,)], table
        assert conn.execute("SELECT source FROM planner.goal WHERE id = %s", (goal,)).fetchone() == (
            ["system_health", new],
        )
        # A row with no path keeps its signature, as a version 1 event with none does.
        kept = conn.execute(
            "SELECT signature, template_signature FROM planner.health_problem WHERE signature = 'old-none'"
        ).fetchone()
        assert kept == ("old-none", "old-none")
        assert conn.execute("SELECT 1 FROM planner.health_problem WHERE signature = 'old-a'").fetchone() is None
    finally:
        conn.execute("DELETE FROM planner.goal WHERE id = %s", (goal,))
        conn.execute("TRUNCATE planner.health_auto_start, planner.health_spend")
