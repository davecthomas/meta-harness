# Created by the meta-harness in run t-985626e1477c:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The follow-up issues stuck before their pick-up status, and the two moves a person makes on each."""

import asyncio
import uuid
from typing import Any
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from meta_harness import fallback
from meta_harness.planner import filings
from meta_harness.planner.service import create_app
from meta_harness.trackers import TrackerError
from meta_harness.trackers.base import MOVED, UNSET, Ready

from .test_planner import OPERATOR, Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401

REPO = "o/stuck"
PICKUP = "Ready for Development"


class StatusTracker(FakeTracker):
    """A tracker whose issues have a status, and that moves and closes them as a person asks."""

    def __init__(self) -> None:
        super().__init__()
        self.moved: list[str] = []
        self.closed: list[str] = []
        self.refuse: str | None = None
        self.unset = False
        # Where the planner records its events, for a test that reads the retry list.
        self.events: Any = None

    def file(self, status: str) -> str:
        number = 1_000_000 + uuid.uuid4().int % 10**12
        ref = self.add(REPO, number, title=f"Follow-up {number}")
        issue = self.issues[ref]
        issue.status = status
        issue.awaits_status = "" if status == PICKUP else PICKUP
        key = f"follow-ups:{uuid.uuid4()}"
        filings._start(key, REPO, "")
        filings._filed(key, ref)
        return ref

    def url(self, ref: str) -> str:
        return f"https://tracker.test/{ref}"

    async def make_ready(self, ref: str) -> Ready:
        if self.refuse:
            raise TrackerError(self.refuse, retryable=False, status=400)
        if self.unset:
            return Ready(UNSET, "trackers.jira.projects.VL.pickup_status", "The project has no pick-up status.")
        self.moved.append(ref)
        self.issues[ref].status = PICKUP
        self.issues[ref].awaits_status = ""
        return Ready(MOVED)

    async def close_unplanned(self, ref: str) -> bool:
        self.closed.append(ref)
        self.issues[ref].state = "closed"
        return True


@pytest.fixture
def world(migrated, monkeypatch):  # noqa: F811
    tracker, events = StatusTracker(), Events()
    # What needs the operator, fresh: a press on a project with no pick-up status lists it (filings.move).
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    tracker.events = events
    app = create_app(
        events,
        tracker,
        FakeTasks(),
        operator_keys={"op-key": "dave"},
        service_keys={},
        sweep_seconds=0,
        titler=_no_title,
    )
    with TestClient(app) as client:
        yield client, tracker


def _listed(client: TestClient) -> dict[str, dict]:
    answer = client.get("/v1/trackers/stuck-follow-ups", headers=OPERATOR)
    assert answer.status_code == 200, answer.text
    return {issue["ref"]: issue for issue in answer.json()["issues"]}


def test_an_open_follow_up_in_draft_is_listed_and_one_in_the_pick_up_status_is_not(world):
    client, tracker = world
    draft, ready = tracker.file("Draft"), tracker.file(PICKUP)

    listed = _listed(client)

    assert draft in listed and ready not in listed
    row = listed[draft]
    assert row["status"] == "Draft" and row["pickup_status"] == PICKUP
    assert row["url"] == f"https://tracker.test/{draft}" and row["filed_at"] and row["title"]


def test_a_closed_follow_up_and_an_issue_no_follow_up_filing_names_are_not_listed(world):
    client, tracker = world
    closed = tracker.file("Draft")
    tracker.issues[closed].state = "closed"
    other = tracker.add(REPO, 7_000_000 + uuid.uuid4().int % 10**9)
    tracker.issues[other].status, tracker.issues[other].awaits_status = "Draft", PICKUP

    listed = _listed(client)

    assert closed not in listed and other not in listed


def test_the_move_send_moves_the_issue_and_it_leaves_the_list(world):
    client, tracker = world
    ref = tracker.file("Draft")

    answer = client.post(f"/v1/trackers/stuck-follow-ups/{quote(ref)}/ready", headers=OPERATOR)

    assert answer.status_code == 200, answer.text
    assert answer.json() == {"ref": ref, "moved": True}
    assert tracker.moved == [ref] and ref not in _listed(client)


def _asked(client: TestClient) -> set[str]:
    """The issues Needs you asks a sysadmin to move."""
    needs = client.get("/v1/needs", headers=OPERATOR).json()["needs"]
    return {n["ref"] for n in needs if n["action"] == "move_filed_issue"}


def test_a_move_send_that_works_takes_the_issue_off_needs_you_at_once(world):
    """The issue stayed on Needs you after the press moved it, until the next recheck ten minutes later."""
    client, tracker = world
    ref = tracker.file("Draft")
    tracker.refuse = "no transition from Draft to Ready for Development"
    filings.install(tracker.events)
    try:
        asyncio.run(filings.settle(tracker, ref))
        assert ref in _asked(client)
        tracker.refuse = None

        answer = client.post(f"/v1/trackers/stuck-follow-ups/{quote(ref)}/ready", headers=OPERATOR)

        assert answer.status_code == 200, answer.text
        assert ref not in _asked(client) and ref not in _listed(client)
    finally:
        filings.install(None)


def test_a_refused_move_send_puts_the_issue_on_the_retry_list(world):
    client, tracker = world
    ref = tracker.file("Draft")
    tracker.refuse = "no transition from Draft to Ready for Development"
    filings.install(tracker.events)
    try:
        answer = client.post(f"/v1/trackers/stuck-follow-ups/{quote(ref)}/ready", headers=OPERATOR)
    finally:
        filings.install(None)

    assert answer.status_code == 502
    [waiting] = [item for item in filings.unmoved(tracker.events) if item["ref"] == ref]
    assert waiting["state"] == filings.REFUSED and tracker.refuse in waiting["reason"]


def test_the_close_send_closes_the_issue(world):
    client, tracker = world
    ref = tracker.file("Draft")

    answer = client.post(f"/v1/trackers/stuck-follow-ups/{quote(ref)}/close", headers=OPERATOR)

    assert answer.status_code == 200, answer.text
    assert answer.json() == {"ref": ref, "closed": True}
    assert tracker.closed == [ref] and ref not in _listed(client)


def test_a_refused_move_returns_the_trackers_reason(world):
    client, tracker = world
    ref = tracker.file("Draft")
    tracker.refuse = "no transition from Draft to Ready for Development"

    answer = client.post(f"/v1/trackers/stuck-follow-ups/{quote(ref)}/ready", headers=OPERATOR)

    assert answer.status_code == 502
    assert tracker.refuse in answer.json()["detail"]
    assert tracker.moved == [] and ref in _listed(client)


def test_a_project_with_no_pick_up_status_says_so_on_a_move(world):
    client, tracker = world
    ref = tracker.file("Draft")
    tracker.unset = True

    answer = client.post(f"/v1/trackers/stuck-follow-ups/{quote(ref)}/ready", headers=OPERATOR)

    assert answer.status_code == 409 and "no pick-up status" in answer.json()["detail"]


def test_an_issue_with_no_follow_up_filing_is_not_moved_or_closed_here(world):
    client, tracker = world
    other = tracker.add(REPO, 8_000_000 + uuid.uuid4().int % 10**9)

    for move in ("ready", "close"):
        assert client.post(f"/v1/trackers/stuck-follow-ups/{quote(other)}/{move}", headers=OPERATOR).status_code == 404
    assert tracker.moved == [] and tracker.closed == []
