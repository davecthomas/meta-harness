"""Each logged problem kept for a week, read from its events once each (VL-15200)."""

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
    return {
        "position": position,
        "time_utc": (NOW - timedelta(hours=hours_ago)).isoformat(),
        "payload": {
            "service": "planner",
            "level": "WARNING",
            "signature": signature,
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


def test_a_sweep_that_cannot_read_says_so_and_never_raises(caplog):
    class Down:
        def read(self, *args, **kwargs):
            raise ConnectionError("the event service is down")

    with caplog.at_level("ERROR"):
        store.sweep(Down())
    assert any("system health could not be worked out this pass" in r.getMessage() for r in caplog.records)
