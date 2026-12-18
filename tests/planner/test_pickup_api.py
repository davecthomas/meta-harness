# Created by the meta-harness in run t-5f6f9e6d59ca:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The route that tells the console a project's pick-up state (planner/pickup_api.py)."""

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meta_harness.planner import pickup_api
from meta_harness.trackers.base import CHOSEN, NO_STATUS, UNSET, Pickup

SAID = "The Jira project VL has no pick-up status. A sysadmin chooses one under Configuration"


class Fake:
    """A tracker bound to a project, with the pick-up state it reads."""

    def __init__(self, found: Pickup) -> None:
        self.found = found

    async def ready_status(self) -> Pickup:
        return self.found


def client(found: Pickup, seen: list[Any]) -> TestClient:
    app = FastAPI()

    def bound(scheme: str | None, names: list[str], settings: dict | None) -> Fake:
        seen.append((scheme, names, settings))
        return Fake(found)

    app.include_router(pickup_api.router(lambda: "operator", bound))
    return TestClient(app)


@pytest.mark.parametrize(
    "found",
    [
        Pickup(NO_STATUS),
        Pickup(UNSET, setting="trackers.jira.projects.VL.pickup_status", said=SAID),
        Pickup(CHOSEN, status="Ready for Development", setting="trackers.jira.projects.VL.pickup_status"),
    ],
    ids=["no statuses", "not chosen", "chosen"],
)
def test_the_route_answers_each_pickup_state(found: Pickup) -> None:
    seen: list[Any] = []
    answer = client(found, seen).get("/v1/trackers/jira/pickup", params={"project": "VL"})
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"state": found.state, "status": found.status, "said": found.said}
    assert seen == [("jira", [], {"project": "VL"})]


def test_a_tracker_with_no_such_read_has_no_statuses() -> None:
    app = FastAPI()
    app.include_router(pickup_api.router(lambda: "operator", lambda *_: object()))
    answer = TestClient(app).get("/v1/trackers/github/pickup")
    assert answer.json() == {"state": NO_STATUS, "status": "", "said": ""}
