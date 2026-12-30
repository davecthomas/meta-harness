# Created by Muxxy in run t-b7fe339b1c44:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The planner answers GET /v1/spoken, and marks its talk routes Unspoken."""

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from meta_harness import spoken
from meta_harness.planner.service import create_app

from .test_planner import Events, FakeTracker, _no_title, migrated  # noqa: F401 - migrated is a fixture
from .test_unstick import Tasks

pytestmark = pytest.mark.db


@pytest.fixture
def app(migrated):  # noqa: F811
    return create_app(
        Events(),
        FakeTracker(),
        Tasks(),
        operator_keys={"op-key": "dave"},
        service_keys={},
        sweep_seconds=0,
        titler=_no_title,
    )


def test_spoken_answers_a_hash_and_the_entries_the_planner_has_declared(app) -> None:
    with TestClient(app) as client:
        answer = client.get("/v1/spoken")
    assert answer.status_code == 200
    body = answer.json()
    paths = [e["path"] for e in body["entries"]]
    assert set(body) == {"hash", "entries"} and {"/v1/goals", "/v1/goals/draft-from-spec"} <= set(paths)


def test_the_talk_routes_are_unspoken(app) -> None:
    talk = [r for r in app.routes if isinstance(r, APIRoute) and r.path.startswith("/v1/me/talk")]
    assert {r.path for r in talk} == {"/v1/me/talk", "/v1/me/talk/log"}
    assert all(isinstance(spoken._entry_of(r), spoken.Unspoken) for r in talk)
