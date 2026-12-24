"""The drain (scheduler/drain.py): how it starts and ends, and whose it is."""

import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from click.testing import CliRunner, Result
from fastapi.testclient import TestClient

from meta_harness import cli, clients, db, smoke
from meta_harness.costs import restart
from meta_harness.scheduler import drain, slots
from meta_harness.scheduler.admission import kill_switch, set_draining, set_kill_switch
from meta_harness.scheduler.service import create_app

from .test_admission import Tasks, _admission, migrated, repo  # noqa: F401

pytestmark = pytest.mark.db

ADA = "ada@example.com"


class Events:
    """The event client a deploy's command uses, which keeps each change of the switch and who made it."""

    def __init__(self) -> None:
        self.changes: list[tuple[str, str, str]] = []

    def emit(self, event_type: str, payload: dict[str, Any] | None = None, **fields: Any) -> str:
        if event_type == "kill_switch_changed" and payload is not None:
            assert set(payload) == {"engaged", "reason", "mode"}, "an event's schema never changes"
            self.changes.append((payload["mode"], fields["actor"], payload["reason"]))
        return "1"

    def flush(self, timeout: float = 10.0) -> bool:
        return True

    def close(self, timeout: float = 10.0) -> None:
        pass


@pytest.fixture(autouse=True)
def nothing_on(repo) -> Iterator[None]:  # noqa: F811
    """Each test starts and ends with the switch off, no slot held and no ask."""

    def clear() -> None:
        set_draining(False, "test", "reset")
        set_kill_switch(False, "test", "reset")
        with db.connect(autocommit=True) as conn:
            for table in ("scheduler.sandbox_slot", "scheduler.repo_area_lock", "costs.size_ask"):
                conn.execute(f"DELETE FROM {table}")

    clear()
    yield
    clear()


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> Events:
    sent = Events()
    monkeypatch.setattr(clients, "events", lambda source="unknown": sent)
    return sent


def _mh(*args: str) -> Result:
    result = CliRunner().invoke(cli.main, args)
    assert result.exit_code == 0, result.output
    return result


def _until() -> datetime | None:
    until = kill_switch()["drain_until"]
    return datetime.fromisoformat(until) if until else None


def _past_its_end() -> None:
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE scheduler.kill_switch SET drain_until = now() - interval '1 second'")


async def test_a_drain_past_its_end_time_ends_at_the_next_pass_and_tasks_start(repo, events, caplog):  # noqa: F811
    tasks = Tasks()
    queued = tasks.add(repo)
    admission, started = _admission(tasks, events=events)
    _mh("scheduler", "drain", "on", "--minutes", "210")

    with caplog.at_level(logging.ERROR, logger="meta_harness.scheduler"):
        await admission.pass_once()
        assert kill_switch()["draining"] is True and started == [], "before its end time it stays"
        assert not caplog.records

        _past_its_end()
        await admission.pass_once()
        await admission.pass_once()

    assert started == [queued], "the pass that ends the drain admits tasks too"
    switch = kill_switch()
    assert (switch["draining"], switch["drain_until"], switch["changed_by"]) == (False, None, "scheduler")
    assert [r.getMessage() for r in caplog.records] == [
        "the drain ended by itself at its end time: the deploy that started it did not end it. Open that deploy's run "
        "on GitHub, under Actions, to see where it stopped"
    ]
    assert events.changes == [
        ("drain", "deploy", "a deploy replaces the server"),
        ("off", "scheduler", "the drain reached its end time"),
    ]


async def test_a_drain_an_admin_sets_has_no_end_time_and_stays(repo, events):  # noqa: F811
    admission, _ = _admission(Tasks(), events=events)
    app = create_app(admission, interval=0, operator_keys={"op-key": ADA}, service_keys={})
    headers = {"Authorization": "Bearer op-key"}
    # A deploy's drain is on already: the admin's takes its end time away, since only a person ends theirs.
    _mh("scheduler", "drain", "on", "--minutes", "210")
    with TestClient(app) as client:
        served = client.get("/v1/kill-switch", headers=headers).json()
        assert datetime.fromisoformat(served["drain_until"]) > datetime.now(UTC) + timedelta(minutes=209)
        drained = client.post("/v1/kill-switch", json={"mode": "drain", "reason": "a check"}, headers=headers).json()
        assert (drained["draining"], drained["drain_until"], drained["changed_by"]) == (True, None, ADA)

        await admission.pass_once()
        assert kill_switch()["draining"] is True

        assert client.post("/v1/kill-switch", json={"mode": "off"}, headers=headers).json()["draining"] is False
    assert [mode for mode, *_ in events.changes] == ["drain", "drain", "off"]


def test_a_deploy_never_takes_over_or_ends_a_drain_a_person_set(events):
    set_draining(True, ADA, "a check of the disk")
    before = kill_switch()

    on = _mh("scheduler", "drain", "on", "--minutes", "210")
    assert kill_switch() == before
    off = _mh("scheduler", "drain", "off")
    assert kill_switch() == before and events.changes == []
    for said in (on.output, off.output):
        assert "a person set this drain" in said and ADA not in said, "the deploy's log is public"
    assert drain.a_persons()


def test_a_deploy_ends_its_own_drain_and_gives_it_a_new_end_time(events):
    _mh("scheduler", "drain", "on", "--minutes", "5")
    first = _until()
    _mh("scheduler", "drain", "on", "--minutes", "210")
    second = _until()
    assert first and second and second - first > timedelta(minutes=200)
    assert not drain.a_persons()

    assert _mh("scheduler", "drain", "off", "--reason", "the deploy stopped").output == "draining: False\n"
    assert (kill_switch()["draining"], _until()) == (False, None)
    _mh("scheduler", "drain", "off")
    assert events.changes[-1] == ("off", "deploy", "the deploy stopped"), "with no drain on, off changes nothing"
    assert len(events.changes) == 3


@pytest.mark.parametrize("engaged", [True, False])
def test_a_person_who_turns_the_kill_switch_on_or_off_leaves_a_deploys_drain_the_deploys(events, engaged):
    """The switch names whoever changed it last, so the person's name replaced the deploy's on its drain."""
    _mh("scheduler", "drain", "on", "--minutes", "210")
    set_kill_switch(engaged, ADA, "stop everything")
    assert kill_switch()["changed_by"] == ADA and not drain.a_persons()

    _mh("scheduler", "drain", "off")
    assert (kill_switch()["draining"], kill_switch()["engaged"]) == (False, engaged)


def test_the_sandboxes_a_deploy_waits_for_are_the_slots_held():
    assert _mh("scheduler", "sandboxes").output == ""
    slots.ask("t-1:run-1", "t-1")
    slots.ask("t-2:run-3", "t-2")
    slots.ask("b-1")
    slots.release("t-2:run-3")
    slots.keep("t-4", "mh-server-1")
    assert _mh("scheduler", "sandboxes").output == (
        "run t-1:run-1  task t-1  main server\nrun b-1  no task  main server\nrun t-4  task t-4  server mh-server-1\n"
    )


def _ask(when_quiet: bool) -> None:
    with db.connect(autocommit=True) as conn:
        restart.ask(conn, "n2-highmem-32", ADA, datetime.now(UTC), when_quiet=when_quiet)


def _tries() -> int:
    with db.connect(autocommit=True) as conn:
        found = restart.open_ask(conn)
    assert found is not None, "the ask stays open"
    return found.tries


def test_an_ask_for_a_quiet_moment_moves_no_vm_while_a_sandbox_is_alive(events):
    _ask(when_quiet=True)
    slots.ask("t-1:run-1", "t-1")
    assert _mh("deploy", "size", "--minutes", "210").output.strip() == ""
    assert _tries() == 0 and kill_switch()["draining"] is False and events.changes == []


def test_a_sandbox_that_starts_as_the_drain_does_ends_the_drain_and_the_ask_waits(events, monkeypatch):
    _ask(when_quiet=True)
    start = drain.start

    def start_late(*args: Any) -> bool:
        started = start(*args)
        slots.ask("t-1:run-1", "t-1")
        return started

    monkeypatch.setattr(drain, "start", start_late)
    assert _mh("deploy", "size", "--minutes", "210").output.strip() == ""
    assert _tries() == 0 and kill_switch()["draining"] is False
    assert [mode for mode, *_ in events.changes] == ["drain", "off"]


def test_an_ask_for_a_quiet_moment_moves_the_vm_when_no_sandbox_is_alive_and_the_drain_stays_on(events):
    _ask(when_quiet=True)
    slots.ask("t-1:run-1", "t-1")
    slots.release("t-1:run-1")
    assert _mh("deploy", "size", "--minutes", "210").output == "n2-highmem-32\n"
    until = _until()
    assert _tries() == 1 and kill_switch()["draining"] is True
    assert until and until > datetime.now(UTC) + timedelta(minutes=209)
    assert [(mode, by) for mode, by, _ in events.changes] == [("drain", "deploy")]


def test_an_ask_for_a_quiet_moment_waits_for_a_deploy_that_can_give_its_drain_an_end(events):
    """A deploy from before this one, run again, gives no minutes: its drain would have no end time."""
    _ask(when_quiet=True)
    assert _mh("deploy", "size").output.strip() == ""
    assert _tries() == 0 and kill_switch()["draining"] is False


@pytest.mark.parametrize("minutes", [(), ("--minutes", "210")])
def test_an_ask_that_does_not_wait_is_read_as_before(events, minutes):
    _ask(when_quiet=False)
    slots.ask("t-1:run-1", "t-1")
    assert _mh("deploy", "size", *minutes).output == "n2-highmem-32\n"
    assert _tries() == 1 and kill_switch()["draining"] is False and events.changes == []


@pytest.mark.parametrize(
    ("by", "until", "held"),
    [(ADA, None, smoke.PERSON_DRAINS), ("deploy", timedelta(hours=1), smoke.DRAINING), (None, None, "")],
)
def test_the_smoke_task_says_whose_drain_keeps_it_from_running(monkeypatch, by, until, held):
    """After a VM boot a deploy's own drain still on is a failed deploy, and a person's drain is their choice."""
    if by:
        set_draining(True, by, "a reason", datetime.now(UTC) + until if until else None)
    seen: list[str] = []
    monkeypatch.setattr(clients, "tasks", lambda: None)
    monkeypatch.setattr(smoke, "run", lambda *args: seen.append(args[-1]) or 0)
    smoke.main()
    assert seen == [held]
