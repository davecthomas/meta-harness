"""The planner's passes that events wake (passes.every `on`): what a request changed is acted on at once, with no wait
for the timer."""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from meta_harness import passes
from meta_harness.events import following
from meta_harness.events.following import Follower
from meta_harness.planner import former_devs, label_watch, pull_history
from meta_harness.planner.service import create_app
from meta_harness.trackers import accounts

from .test_muxxy_devs import _people
from .test_planner import OPERATOR, Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db

ROOT, PAT = "dave@example.com", "pat@example.com"
WOKEN = {former_devs.NAME, "label watch", "tracker sign-in check"}


class Log(Events):
    """The event log, whose every event the planner's follower hears as it is recorded."""

    def __init__(self) -> None:
        super().__init__()
        self.follower = Follower("planner", None)  # type: ignore[arg-type]

    def emit(self, event_type: str, payload: dict[str, Any] | None = None, **fields: Any) -> str:
        event_id = super().emit(event_type, payload, **fields)
        event = {"event_id": event_id, "event_type": event_type, "payload": payload or {}, "goal_id": None, **fields}
        self.follower.hear(event)
        return event_id


@pytest.fixture
def turns(monkeypatch) -> dict[str, int]:
    """How many times each woken pass did its work, whose own work these tests do not look at."""
    found = dict.fromkeys(WOKEN | {"PR history"}, 0)

    def counted(name: str) -> Any:
        async def turn(*args: Any) -> None:
            found[name] += 1

        return turn

    monkeypatch.setattr(former_devs, "turn", counted(former_devs.NAME))
    monkeypatch.setattr(label_watch, "turn", counted("label watch"))
    monkeypatch.setattr(accounts, "turn", counted("tracker sign-in check"))
    monkeypatch.setattr(pull_history, "turn", counted("PR history"))
    return found


@pytest.fixture
def log() -> Log:
    return Log()


@pytest.fixture
def client(migrated, registry, turns, monkeypatch, log) -> Iterator[TestClient]:  # noqa: F811
    monkeypatch.setattr(passes, "_statuses", {})
    monkeypatch.setattr(following, "start", lambda *args: None)
    for how in ("every", "on"):
        start = getattr(passes, how)

        def only_the_woken(name: str, *args: Any, start: Any = start, **kwargs: Any) -> Any:
            return start(name, *args, **kwargs) if name in turns or name == "user activity" else None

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
        made.portal.call(passes.settled)
        yield made
    _people()


def _by_event() -> dict[str, int]:
    return {name: passes.status(name).by_event for name in WOKEN}


def test_the_planner_checks_pr_history_at_startup_without_a_page_view(
    client: TestClient, turns: dict[str, int]
) -> None:
    assert turns["PR history"] == 1


def test_a_role_taken_away_wakes_the_pass_that_ends_a_former_muxxy_devs_work(client, turns):
    before, did = _by_event(), dict(turns)
    answer = client.patch(f"/v1/admin/users/{PAT}", json={"role": "user"}, headers=OPERATOR)
    assert answer.status_code == 200, answer.text
    assert _by_event() == {**before, former_devs.NAME: before[former_devs.NAME] + 1}
    # Once by the press, which starts it at once, and once by the event, which finishes what the press could not.
    assert turns[former_devs.NAME] == did[former_devs.NAME] + 2


def test_a_saved_configuration_wakes_the_label_watch_and_the_tracker_sign_in_check(client, turns):
    before, did = _by_event(), dict(turns)
    document = client.get("/v1/config/system_health", headers=OPERATOR).json()["document"]
    answer = client.put("/v1/config/system_health", json={"document": document}, headers=OPERATOR)
    assert answer.status_code == 200, answer.text
    for name in ("label watch", "tracker sign-in check"):
        assert _by_event()[name] == before[name] + 1 and turns[name] == did[name] + 1
    assert _by_event()[former_devs.NAME] == before[former_devs.NAME]


@pytest.mark.parametrize(
    "kind",
    ["goal_created", "pull_request_created", "pull_request_merged", "pull_request_checks_restarted", "task_created"],
)
def test_private_work_prompts_one_refresh_without_a_name_or_work_id(client: TestClient, log: Log, kind: str) -> None:
    start = len(log.events)
    client.portal.call(log.follower.hear, {"event_id": "private", "event_type": kind, "goal_id": "g-private"})
    client.portal.call(passes.settled)
    assert log.events[start:] == [("user_activity_changed", {})]


def test_the_page_of_passes_can_say_what_wakes_each(client):
    shown = {each["name"]: each for each in passes.statuses()}
    assert shown[former_devs.NAME]["on"] == ["user_role_changed", "user_deprovisioned"]
    assert shown["label watch"]["on"] == ["config_changed", "goal_watch_set"]
