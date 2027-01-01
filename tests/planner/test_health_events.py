"""The Health page's Events part: whether events arrive, whether any was lost, and what each pass did
(health/event_checks.py)."""

import logging
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import ModuleType
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from meta_harness import db, passes, problems, signals
from meta_harness.costs import autoscale
from meta_harness.events import client as event_client, following
from meta_harness.health import decisions, event_checks

from .test_health_api import ROOT, _as, client  # noqa: F401
from .test_planner import migrated  # noqa: F401

pytestmark = pytest.mark.db

URL = "/v1/sysadmin/health/events"
LOST = "events this service recorded were lost: 3, from Dec 22, 2026, 3:04 PM CST to 3:05 PM CST (task_created)"


@pytest.fixture(autouse=True)
def fresh(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No check has run and no pass has started, whatever tests before this one left."""
    monkeypatch.setattr(following, "_checked", None)
    monkeypatch.setattr(passes, "_statuses", {})
    yield


def _read(http: TestClient, who: dict[str, str] = ROOT) -> dict[str, Any]:
    answer = http.get(URL, headers=who)
    assert answer.status_code == 200, answer.text
    return answer.json()


def _problem(signature: str, path: str, message: str, ago: timedelta = timedelta(minutes=5)) -> str:
    """A problem System health keeps of a line logged from this file. Returns when it was last seen."""
    seen = datetime.now(UTC) - ago
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.health_problem (signature, service, logger, level, path, line, message, mark, "
            "first_seen, last_seen) VALUES (%s, 'planner', 'x', 'ERROR', %s, 7, %s, 'outside', %s, %s)",
            (signature, path, message, seen, seen),
        )
    return seen.isoformat()


def test_each_line_is_good_while_its_check_finds_nothing(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC)
    monkeypatch.setattr(following, "_checked", following.Check(now, 0.31))
    found = _read(client)
    assert found["arrival"] == {"good": True, "at": now.isoformat(), "seconds": 0.31, "says": "", "signature": ""}
    assert found["loss"] == {"good": True, "at": None, "says": "", "signature": ""}


@pytest.mark.parametrize("live", ["legacy", decisions.GENERATION])
def test_the_answer_keeps_a_changes_line_for_a_console_from_before_the_watch_was_removed(
    conn: psycopg.Connection, live: str
) -> None:
    """Without the line, a console loaded before this change goes blank on the Health page: it reads `good` of it. A
    deploy moves the planner before the console, so a page loaded in between is such a console too."""
    with conn.transaction(force_rollback=True):
        conn.execute("UPDATE planner.health_generation SET live = %s", (live,))
        found = event_checks.read(conn)
    assert found.keys() == {"arrival", "loss", "changes", "passes"}
    assert found["changes"] == {"good": None, "at": None, "says": "", "signature": ""}


def test_a_line_whose_check_has_not_answered_yet_is_neither(client: TestClient) -> None:  # noqa: F811
    found = _read(client)
    assert (found["arrival"]["good"], found["arrival"]["seconds"], found["arrival"]["at"]) == (None, None, None)


def test_an_event_that_did_not_come_back_gives_its_problem_and_its_card(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC)
    monkeypatch.setattr(following, "_checked", following.Check(now, None))
    # Before System health has read the line, the page still says what is wrong, with no card to open.
    first = _read(client)["arrival"]
    assert first == {
        "good": False,
        "at": now.isoformat(),
        "seconds": None,
        "says": event_checks.NOT_BACK,
        "signature": "",
    }
    _problem("sig-old", event_checks.ARRIVAL, "an older one", timedelta(hours=3))
    seen = _problem("sig-late", event_checks.ARRIVAL, "an event the planner sent did not come back in 30 seconds")
    line = _read(client)["arrival"]
    assert (line["good"], line["says"], line["signature"], line["at"]) == (
        False, "an event the planner sent did not come back in 30 seconds", "sig-late", seen,
    )  # fmt: skip
    # Once one comes back the line is good again, though the problem stays on the page for its week.
    monkeypatch.setattr(following, "_checked", following.Check(now, 0.2))
    assert _read(client)["arrival"]["good"] is True


def test_a_lost_event_of_the_last_day_gives_its_problem_and_its_card(client: TestClient) -> None:  # noqa: F811
    _problem("sig-day-old", event_checks.LOSS, LOST, timedelta(hours=25))
    assert _read(client)["loss"]["good"] is True, "more than a day ago"
    seen = _problem("sig-lost", event_checks.LOSS, LOST)
    # A dismissal says the sysadmin knows of it. The event is still lost.
    assert client.post("/v1/sysadmin/health/sig-lost/dismiss", json={"for": "week", "reason": "x"}, headers=ROOT)
    assert _read(client)["loss"] == {"good": False, "at": seen, "says": LOST, "signature": "sig-lost"}


@pytest.mark.parametrize(
    ("module", "path"),
    [(following, event_checks.ARRIVAL), (event_client, event_checks.LOSS)],
)
def test_each_check_is_known_by_the_file_system_health_keeps_for_what_it_logs(module: ModuleType, path: str) -> None:
    record = logging.LogRecord("x", logging.ERROR, str(module.__file__), 1, "m", (), None)
    assert problems.where(record) == path


def test_each_pass_with_another_name_on_the_page_is_one_a_service_starts() -> None:
    assert event_checks.NAMES.keys() <= signals.passes_declared().keys()


def test_each_pass_says_what_wakes_it_or_why_no_event_can_and_what_it_did(client: TestClient) -> None:  # noqa: F811
    started = time.time()
    watch = passes.status("label watch")
    watch.on, watch.by_event, watch.by_timer, watch.last_started = ("config_changed",), 3, 12, started
    turn = passes.status("sweep")
    turn.why, turn.by_timer, turn.last_error = "It reads every goal at each turn.", 4, "no room"
    # A part of a turn waits for nothing of its own.
    passes.status("sweep of one goal")
    assert _read(client)["passes"] == [
        {
            "name": "goal turn",
            "on": [],
            "why": "It reads every goal at each turn.",
            "by_event": 0,
            "by_timer": 4,
            "last_ran": None,
            "last_error": "no room",
        },
        {
            "name": "label watch",
            "on": ["config_changed"],
            "why": "",
            "by_event": 3,
            "by_timer": 12,
            "last_ran": datetime.fromtimestamp(started, UTC).isoformat(),
            "last_error": "",
        },
    ]


def test_the_pass_that_plans_the_servers_reads_so_and_keeps_the_name_its_problems_are_known_by(
    client: TestClient,  # noqa: F811
) -> None:
    """A pass logs its failures under its own name, so another name would give its problem another signature."""
    assert autoscale.NAME == "VM size plan"
    passes.status(autoscale.NAME).why = "It counts the days."
    assert [one["name"] for one in _read(client)["passes"]] == ["server plan"]


def test_a_user_is_not_served_the_part_and_a_muxxy_dev_who_reads_the_page_is(client: TestClient) -> None:  # noqa: F811
    assert client.get(URL, headers=_as("ana@example.com")).status_code == 403
    assert client.get(URL, headers=_as("dev@example.com", "muxxy_dev")).status_code == 200
