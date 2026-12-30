# Created by Muxxy in run t-bf0b575da01a:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A spoken call to the planner's own routes, made through its client as the person speaking (spoken_calls.py): it
meets the same row rules, sysadmin checks and refusals as a call with the console's headers."""

import uuid

import httpx
import pytest
from fastapi.testclient import TestClient

from meta_harness import clients, remote, work
from meta_harness.planner.service import create_app
from .test_planner import Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db


def _console_headers(user: str, role: str) -> dict[str, str]:
    """The headers the edge sends for a signed-in console user."""
    return {"Authorization": "Bearer svc", "X-MH-Actor": user, "X-MH-Role": role}


def _person(name: str) -> str:
    return f"{name}-{uuid.uuid4().hex[:6]}@example.com"


@pytest.fixture
def planner(monkeypatch):
    """The planner's app, and its own client wired to it."""
    monkeypatch.setenv("MH_SERVICE_KEY", "svc")
    app = create_app(
        Events(), FakeTracker(), FakeTasks(), operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as console:

        def forward(request: httpx.Request) -> httpx.Response:
            answer = console.request(
                request.method, str(request.url), headers=dict(request.headers), content=request.content
            )
            return httpx.Response(
                answer.status_code, content=answer.content, headers={"content-type": "application/json"}
            )

        client = clients.planner()
        client.http = remote.connect_sync(
            "planner", "http://planner.test", remote.bearer("svc"), transport=httpx.MockTransport(forward)
        )
        yield console, client
    work.Work.from_request(None).begin()


def test_a_route_called_with_the_consoles_headers_and_through_call_gives_the_same_answer(planner):
    console, client = planner
    user = _person("ana")
    path = "/v1/goals"
    query = {"limit": 5}

    seen = console.get(path, params=query, headers=_console_headers(user, "user"))
    spoken = client.call(work.Work.as_user(user), "GET", path, query)

    assert seen.status_code == 200
    assert spoken == seen.json()


def test_a_sysadmins_call_to_a_sysadmins_route_is_answered_and_another_persons_is_refused_with_its_reason(planner):
    console, client = planner
    path = "/v1/sysadmin/health"
    root, user = _person("root"), _person("ana")

    answered = client.call(work.Work.as_user(root, "admin"), "GET", path, {})
    assert answered == console.get(path, headers=_console_headers(root, "admin")).json()

    refused = console.get(path, headers=_console_headers(user, "user"))
    assert refused.status_code == 403
    with pytest.raises(remote.Refused) as raised:
        client.call(work.Work.as_user(user), "GET", path, {})
    assert raised.value.status == 403
    assert raised.value.detail == refused.json()["detail"]
