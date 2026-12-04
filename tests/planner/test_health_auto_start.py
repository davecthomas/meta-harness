"""Automatic start: with auto_start high, a sweep starts a sysadmin goal on each filed high defect while every limit
holds, and a limit that stops a start says which (health/starting.py, VL-15206)."""

import threading
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from meta_harness import db, owners
from meta_harness.health import fixing, rules, starting, store
from meta_harness.planner import actions
from meta_harness.planner import store as planner_store
from meta_harness.planner.store import OPEN_GOAL_STATUSES

from .test_health_fix import HEALTH, _filed, _row, slots  # noqa: F401
from .test_planner import Events, migrated  # noqa: F401

pytestmark = pytest.mark.db

AUTO = replace(HEALTH, auto_start="high")


def _quiet() -> None:
    """No other test's problems, open sysadmin goals, automatic starts or System health costs: each is a limit."""
    with db.connect(autocommit=True) as conn:
        conn.execute("TRUNCATE planner.health_problem, planner.health_sighting, planner.health_auto_start")
        conn.execute(
            "UPDATE planner.goal SET status = 'canceled' WHERE audience = %s AND status = ANY(%s)",
            (owners.SYSADMIN, list(OPEN_GOAL_STATUSES)),
        )
        conn.execute("DELETE FROM costs.daily_cost WHERE operator = %s", (owners.SYSTEM,))


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    _quiet()
    yield
    _quiet()


@pytest.fixture(autouse=True)
def switch_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """The kill switch off, without touching the table other tests read."""
    monkeypatch.setattr(starting, "switch_holds", lambda: None)


def _needs(auto: str = "high") -> list[dict[str, Any]]:
    with db.connect(autocommit=True) as conn:
        rows = store.listed(conn)
    return [n for n in actions.for_health(rows, "ask", "", auto) if n["action"] == "start_health_goal"]


def test_a_filed_high_defect_starts_on_its_own_and_records_it_for_the_inbox() -> None:
    events = Events()
    signature, ref = _filed()
    assert _needs() == []
    [goal_id] = starting.run(events, AUTO)
    row = _row(signature)
    assert (row["state"], row["goal_id"], row["goal_started_by"], row["auto_held"]) == (
        rules.FIXING, goal_id, fixing.AUTO_START, None,
    )  # fmt: skip
    started = [
        (p, f)
        for p, f in ((e["payload"], e) for e in events.stored.values())
        if f["event_type"] == "health_goal_started"
    ]
    assert [p for p, _ in started] == [{"signature": signature, "goal_id": goal_id, "ref": ref, "by": "auto_start"}]
    assert started[0][1]["actor"] == owners.SYSTEM
    with db.connect(autocommit=True) as conn:
        assert planner_store.get(conn, goal_id)["status"] == "active"
        assert conn.execute(
            "SELECT signature FROM planner.health_auto_start WHERE goal_id = %s", (goal_id,)
        ).fetchone() == (signature,)
    # A second pass starts nothing more.
    assert starting.run(events, AUTO) == []


def test_with_auto_start_off_nothing_starts_and_turning_it_off_stops_nothing_running() -> None:
    signature, _ = _filed()
    assert starting.run(Events(), HEALTH) == []
    assert _row(signature)["state"] == rules.FILED
    assert [n["signature"] for n in _needs("off")] == [signature]
    assert "Start a goal to fix it" in _needs("off")[0]["what"]
    [goal_id] = starting.run(Events(), AUTO)
    assert starting.run(Events(), HEALTH) == []
    with db.connect(autocommit=True) as conn:
        assert planner_store.get(conn, goal_id)["status"] == "active"
    assert _row(signature)["state"] == rules.FIXING


def test_open_sysadmin_goals_at_system_parallel_hold_the_start_and_say_so(monkeypatch: pytest.MonkeyPatch) -> None:
    from meta_harness.config import store as config_store

    monkeypatch.setattr(config_store, "system_parallel", lambda: 1)
    first, _ = _filed(filed_at=datetime.now(UTC) - timedelta(hours=2))
    second, _ = _filed(filed_at=datetime.now(UTC) - timedelta(hours=1))
    [goal_id] = starting.run(Events(), AUTO)
    assert _row(first)["goal_id"] == goal_id
    held = _row(second)["auto_held"]
    assert "1 System health goal is open, the most system_parallel (1) allows" in held
    [need] = _needs()
    assert (
        need["signature"] == second and "did not start on its own" in need["what"] and "system_parallel" in need["what"]
    )
    assert actions.said(need, {}, None, None, None) == need["what"]
    # A goal still waiting on its plan counts as open.
    with db.connect(autocommit=True) as conn:
        planner_store.update(conn, goal_id, status="planning")
    assert starting.run(Events(), AUTO) == []
    assert "system_parallel" in _row(second)["auto_held"]


def test_starts_per_day_holds_the_start_and_says_so() -> None:
    first, _ = _filed(filed_at=datetime.now(UTC) - timedelta(hours=2))
    second, _ = _filed(filed_at=datetime.now(UTC) - timedelta(hours=1))
    assert len(starting.run(Events(), replace(AUTO, starts_per_day=1))) == 1
    assert _row(first)["state"] == rules.FIXING
    assert (
        "1 fix started on their own in the last 24 hours, the most starts_per_day (1) allows"
        in _row(second)["auto_held"]
    )
    # A start older than 24 hours no longer counts.
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.health_auto_start SET started_at = now() - interval '25 hours'")
    assert len(starting.run(Events(), replace(AUTO, starts_per_day=1))) == 1
    assert _row(second)["state"] == rules.FIXING


def test_the_months_spend_holds_a_start_that_could_pass_monthly_budget() -> None:
    signature, _ = _filed()
    events = Events()
    # A draft this month cost $3, and a sysadmin goal's run $1: with $27.50 for a new goal ($25 and its 10% overage),
    # $30 would be passed.
    events.emit(
        "health_issue_filed",
        {"signature": "s", "ref": "r", "by": "x", "usd_cost": "3.00"},
        time_utc=datetime.now(UTC).isoformat(),
    )
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO costs.daily_cost (day, source, item, operator, usd) VALUES (%s, 'model', 'task', %s, 1)",
            (datetime.now(UTC).date(), owners.SYSTEM),
        )
    assert starting.run(events, replace(AUTO, monthly_budget=Decimal("30"))) == []
    held = _row(signature)["auto_held"]
    assert "System health spent $4.00 of its $30.00 monthly_budget this month" in held and "$27.50" in held
    assert "Raise monthly_budget" in _needs()[0]["what"]
    # Under the cap it starts.
    assert len(starting.run(events, replace(AUTO, monthly_budget=Decimal("32")))) == 1


def test_an_open_goals_unspent_budget_counts_against_the_month() -> None:
    first, _ = _filed(filed_at=datetime.now(UTC) - timedelta(hours=2))
    second, _ = _filed(filed_at=datetime.now(UTC) - timedelta(hours=1))
    # Room for one goal's $27.50, not two.
    assert len(starting.run(Events(), replace(AUTO, monthly_budget=Decimal("50")))) == 1
    assert "open goals may spend $27.50 more" in _row(second)["auto_held"]


def test_a_spend_that_cannot_be_read_holds_every_start() -> None:
    class Unreadable(Events):
        def read(self, *args: Any, **kwargs: Any) -> dict:
            raise RuntimeError("the event service is down")

    signature, _ = _filed()
    assert starting.run(Unreadable(), AUTO) == []
    assert "could not be read: the event service is down" in _row(signature)["auto_held"]


def test_the_kill_switch_holds_every_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(starting, "switch_holds", lambda: "the kill switch is on, so nothing starts on its own")
    signature, _ = _filed()
    assert starting.run(Events(), AUTO) == []
    assert "kill switch is on" in _row(signature)["auto_held"]
    assert "kill switch" in _needs()[0]["what"]


def test_the_kill_switch_reads_off_as_shipped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()
    assert starting.switch_holds() is None


def test_a_regressed_problem_never_starts_on_its_own() -> None:
    signature, _ = _filed(regressed_count=1, regressed_seen=4, fix_sha="m" * 40)
    assert starting.run(Events(), AUTO) == []
    assert _row(signature)["state"] == rules.FILED
    [need] = _needs()
    assert "after its fix was deployed" in need["what"]


def test_a_problem_dismissed_once_never_starts_on_its_own() -> None:
    signature, _ = _filed()
    with db.connect(autocommit=True) as conn:
        store.dismiss(conn, signature, "day", "later", "root@example.com")
        store.undismiss(conn, signature)
        conn.execute("UPDATE planner.health_problem SET state = 'filed' WHERE signature = %s", (signature,))
    assert starting.run(Events(), AUTO) == []
    assert "dismissed it before" in _row(signature)["auto_held"]


def test_the_health_codes_own_problem_never_starts_and_asks_nothing() -> None:
    signature, _ = _filed(logger="meta_harness.health.filing")
    assert starting.run(Events(), AUTO) == []
    assert _row(signature)["state"] == rules.FILED and _row(signature)["auto_held"] is None
    assert _needs() == []


def test_concurrent_sweeps_start_one_goal_per_problem_and_respect_the_limits() -> None:
    _filed(filed_at=datetime.now(UTC) - timedelta(hours=2))
    _filed(filed_at=datetime.now(UTC) - timedelta(hours=1))
    started: list[str] = []
    barrier = threading.Barrier(4)

    def sweep() -> None:
        barrier.wait()
        started.extend(starting.run(Events(), replace(AUTO, starts_per_day=1)))

    threads = [threading.Thread(target=sweep) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(started) == 1
    with db.connect(autocommit=True) as conn:
        assert conn.execute("SELECT count(*) FROM planner.health_auto_start").fetchone() == (1,)


def test_with_auto_start_on_the_health_page_says_it_and_needs_you_asks_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from meta_harness.health import settings as health_settings
    from meta_harness.planner.service import create_app

    from .test_health_fix import ROOT
    from .test_planner import FakeTasks, FakeTracker, _no_title

    monkeypatch.setattr(health_settings, "current", lambda: AUTO)
    signature, _ = _filed()
    app = create_app(
        Events(), FakeTracker(), FakeTasks(), operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as http:
        page = http.get("/v1/sysadmin/health", headers=ROOT).json()
        assert page["auto_start"] == "high"
        assert next(p for p in page["problems"] if p["signature"] == signature)["auto_held"] == ""
        needs = http.get("/v1/needs", headers=ROOT).json()["needs"]
        assert not [n for n in needs if n["action"] == "start_health_goal"]
