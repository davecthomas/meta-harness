"""The planner's passes that events wake (passes.on, passes.every): what a request changed is acted on at once, with no
wait for a timer."""

import functools
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from meta_harness import passes
from meta_harness.events import following
from meta_harness.events.following import Follower
from meta_harness.health import brief
from meta_harness.planner import activity_changes, former_devs, label_watch, milestones, shipped
from meta_harness.planner.service import create_app
from meta_harness.trackers import accounts

from .test_muxxy_devs import _people
from .test_planner import OPERATOR, Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db

ROOT, PAT = "dave@example.com", "pat@example.com"
# The jobs that only events wake, each with its events, and the two that keep a timer as well.
ONLY_EVENTS = {
    former_devs.NAME: ("user_role_changed", "user_deprovisioned"),
    "milestones": ("pull_request_merged", "goal_met"),
    "shipped version": ("merge_checks",),
}
WOKEN = {*ONLY_EVENTS, "label watch", "tracker sign-in check"}


class Log(Events):
    """The event log, whose every event the planner's follower hears as it is recorded."""

    def __init__(self) -> None:
        super().__init__()
        self.follower = Follower("planner", None)  # type: ignore[arg-type]

    def emit(self, event_type: str, payload: dict[str, Any] | None = None, **fields: Any) -> str:
        event_id = super().emit(event_type, payload, **fields)
        event = {"event_type": event_type, "payload": payload or {}, "goal_id": None, **fields, "event_id": event_id}
        self.follower.hear(event)
        return event_id


@pytest.fixture
def turns(monkeypatch) -> dict[str, int]:
    """How many times each woken pass did its work, whose own work these tests do not look at."""
    found = dict.fromkeys(WOKEN, 0)

    def counted(name: str) -> Any:
        async def turn(*args: Any) -> None:
            found[name] += 1

        return turn

    monkeypatch.setattr(former_devs, "turn", counted(former_devs.NAME))
    monkeypatch.setattr(label_watch, "turn", counted("label watch"))
    monkeypatch.setattr(accounts, "check", counted("tracker sign-in check"))
    monkeypatch.setattr(shipped, "record", counted("shipped version"))

    def read(*args: Any) -> int:
        found["milestones"] += 1
        return 0

    monkeypatch.setattr(milestones, "turn", read)
    return found


@pytest.fixture
def waits() -> dict[str, Any]:
    """What each pass with no timer is given to say how long it waits (passes.on `wait`), by its name."""
    return {}


@pytest.fixture
def log() -> Log:
    return Log()


@pytest.fixture
def client(migrated, registry, turns, waits, monkeypatch, log) -> Iterator[TestClient]:  # noqa: F811
    monkeypatch.setattr(passes, "_statuses", {})
    timer = passes.every

    async def hears() -> None:
        """The test hands the follower each event itself (Log)."""

    monkeypatch.setattr(
        following,
        "start",
        lambda *args: timer(passes.FOLLOWING, 3600, hears, everywhere=True, why="A test's own follower."),
    )
    for how in ("every", "on"):
        start = getattr(passes, how)

        def only_the_woken(name: str, *args: Any, start: Any = start, **kwargs: Any) -> Any:
            if name not in turns and name not in ("user activity", "health brief"):
                return None
            waits[name] = kwargs.get("wait")
            return start(name, *args, **kwargs)

        monkeypatch.setattr(passes, how, only_the_woken)
    _people((ROOT, "admin", False, "active"), (PAT, "user", True, "active"))
    app = create_app(
        log,
        FakeTracker(),  # type: ignore[arg-type]
        FakeTasks(),  # type: ignore[arg-type]
        operator_keys={"op-key": ROOT}, service_keys={"svc": "console"},
        sweep_seconds=60, titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as made:
        assert made.portal is not None
        # Each pass's first turn is the timer's, and answers whatever came before it.
        made.portal.call(log.follower.hear, {"event_id": "a", "event_type": "config_changed", "goal_id": None})
        made.portal.call(log.follower.hear, {"event_id": "b", "event_type": "user_role_changed", "goal_id": None})
        # The turn of this one ends after the first look at the brief of Muxxy's problems, which tells what it says.
        made.portal.call(log.follower.hear, {"event_id": "c", "event_type": "health_problem_changed", "goal_id": None})
        made.portal.call(passes.settled)
        yield made
    _people()


def _by_event() -> dict[str, int]:
    return {name: passes.status(name).by_event for name in WOKEN}


@pytest.mark.parametrize("name", ONLY_EVENTS)
def test_a_job_that_only_events_wake_runs_as_the_planner_starts_and_then_for_its_own_events_alone(
    client: TestClient, turns: dict[str, int], log: Log, name: str
) -> None:
    assert passes.status(name).by_timer == 1, "it looks at everything as it starts"
    for event_type in (*(each for types in ONLY_EVENTS.values() for each in types), "task_status_changed"):
        did = turns[name]
        client.portal.call(log.follower.hear, {"event_id": event_type, "event_type": event_type, "goal_id": None})
        client.portal.call(passes.settled)
        assert turns[name] == did + (event_type in ONLY_EVENTS[name]), event_type
    assert passes.status(name).by_timer == 1, "and no clock starts a turn of it"


def test_the_milestones_are_woken_by_each_event_its_turn_reads() -> None:
    assert set(ONLY_EVENTS["milestones"]) == milestones.MILESTONES.keys()


def test_only_the_shipped_version_looks_again_with_no_event_and_only_while_a_merge_waits_for_its_version(
    client: TestClient, log: Log, waits: dict[str, Any]
) -> None:
    assert {name for name, wait in waits.items() if wait is not None} == {"shipped version"}
    left = waits["shipped version"]
    assert left() is None
    merge, now = {"merge_sha": "a" * 40}, datetime.now(UTC).isoformat()
    log.emit("merge_checks", merge, task_id="t-1", time_utc=now)
    assert left() == 300
    log.emit("shipped_version", merge, task_id="t-1", time_utc=now)
    assert left() is None


def test_a_role_taken_away_wakes_the_pass_that_ends_a_former_muxxy_devs_work(client, turns):
    before, did = _by_event(), dict(turns)
    answer = client.patch(f"/v1/admin/users/{PAT}", json={"role": "user"}, headers=OPERATOR)
    assert answer.status_code == 200, answer.text
    assert _by_event() == {**before, former_devs.NAME: before[former_devs.NAME] + 1}
    # Once by the press, which starts it at once, and once by the event, which finishes what the press could not.
    assert turns[former_devs.NAME] == did[former_devs.NAME] + 2


@pytest.mark.parametrize(
    ("kind", "woken"),
    [("system_health", {"label watch"}), ("trackers", {"label watch", "tracker sign-in check"})],
)
def test_a_saved_configuration_wakes_the_label_watch_and_one_of_the_trackers_their_sign_in_check(
    client, turns, kind, woken
):
    before, did = _by_event(), dict(turns)
    document = client.get(f"/v1/config/{kind}", headers=OPERATOR).json()["document"]
    answer = client.put(f"/v1/config/{kind}", json={"document": document}, headers=OPERATOR)
    assert answer.status_code == 200, answer.text
    assert _by_event() == {name: count + (name in woken) for name, count in before.items()}
    assert turns == {name: count + (name in woken) for name, count in did.items()}


@pytest.mark.parametrize(
    "kind",
    ["goal_created", "pull_request_created", "pull_request_merged", "pull_request_checks_restarted", "task_created"],
)
def test_private_work_prompts_one_refresh_without_a_name_or_work_id(client: TestClient, log: Log, kind: str) -> None:
    start = len(log.events)
    client.portal.call(log.follower.hear, {"event_id": "private", "event_type": kind, "goal_id": "g-private"})
    client.portal.call(passes.settled)
    assert log.events[start:] == [("user_activity_changed", {})]
    assert passes.status("user activity").by_timer == 1, "and no clock starts a turn of it"


async def test_a_look_at_everything_says_nothing_changed(log: Log) -> None:
    await activity_changes.notify(log, passes.Woken(everything=True))
    assert log.events == []


def test_everyone_is_told_when_what_the_brief_of_muxxys_problems_says_changed(client, log, monkeypatch):
    """Only a sysadmin hears of a problem. Everyone else's page of the brief is told that it says something else, which a
    problem logged once more does not."""
    line = {"kind": "defect", "service": "planner", "state": "seen", "count": 1, "last_seen": "2026-12-20T10:00:00Z"}
    says = {"lines": [line], "incomplete": False}

    def told(event_type: str) -> list[tuple[str, dict[str, Any]]]:
        start = len(log.events)
        event = {"event_id": uuid.uuid4().hex, "event_type": event_type, "goal_id": None}
        client.portal.call(log.follower.hear, event)
        client.portal.call(passes.settled)
        return log.events[start:]

    monkeypatch.setattr(brief, "read", lambda conn: says)
    changed = [("muxxy_health_changed", {"part": "problems"})]
    assert told("health_problem_changed") == changed
    line["last_seen"] = "2026-12-20T11:00:00Z"
    assert told("health_problem_checked") == []
    line["state"] = "fixing"
    assert told("health_problem_changed") == changed
    says["incomplete"] = True
    assert told("health_problem_changed") == changed
    assert told("task_created") == [("user_activity_changed", {})]


def test_the_page_of_passes_can_say_what_wakes_each(client):
    shown = {each["name"]: each for each in passes.statuses()}
    assert shown[former_devs.NAME]["on"] == ["user_role_changed", "user_deprovisioned"]
    assert shown["label watch"]["on"] == ["config_changed", "goal_watch_set"]
