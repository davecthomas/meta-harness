"""An app's sign-in and its tools through the real edge and the real planner (docs/specs/connect-apps.md). The other
tests of a connected app stand in for the planner, so only these fail when the two disagree about a route, a field or
who is asking."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from meta_harness import db
from meta_harness.config import store as config_store
from meta_harness.edge import app as edge
from meta_harness.planner.service import create_app

from planner.test_planner import REPO, Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401
from . import connecting
from .connecting import DAVE, FROM_CONSOLE, KEY, ORIGIN, SERVICE_KEY, asked, connected, refreshed, signed_in, tool

pytestmark = pytest.mark.db


@pytest.fixture
def client(migrated: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:  # noqa: F811
    """An edge with Google sign-in on, whose planner is the real one over Postgres."""
    monkeypatch.setattr(config_store, "budget_policy", lambda fresh=False: "block")
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.app_connection")
    planner = create_app(
        Events(), FakeTracker(), FakeTasks(), operator_keys={}, service_keys={SERVICE_KEY: "console"},
        sweep_seconds=0, titler=_no_title,
    )  # fmt: skip
    (tmp_path / "index.html").write_text("<div id=root></div>")
    with TestClient(planner) as behind:

        def network(request: httpx.Request) -> httpx.Response:
            sent = behind.request(
                request.method, request.url.raw_path.decode(), content=request.content, headers=dict(request.headers)
            )
            return httpx.Response(sent.status_code, content=sent.content, headers={"content-type": "application/json"})

        app = edge.create_app(
            dist=tmp_path, service_key=SERVICE_KEY, transport=httpx.MockTransport(network), operators={DAVE},
            google_client_id="client-1", session_key=KEY, console_origin=ORIGIN, verify_google=lambda token: token,
            stream_origin="https://edge-123.us-central1.run.app", identity="",
        )  # fmt: skip
        with TestClient(app, base_url="https://testserver", follow_redirects=False) as front:
            yield front


def test_an_app_signs_in_makes_a_goal_refreshes_and_is_disconnected(client: TestClient) -> None:
    app = connected(client)
    token = app["access_token"]

    assert REPO in tool(client, token, "list_repos")["text"]
    made = tool(
        client, token, "create_goal", {"start": "description", "statement": "Tidy it", "repos": [REPO], "max_usd": 5}
    )
    assert not made["refused"], made["text"]
    assert made["facts"]["started"] is True and made["facts"]["max_usd"] == "5"
    assert made["facts"]["id"] in [each["id"] for each in tool(client, token, "list_goals")["facts"]["goals"]]

    renewed = refreshed(client, app["client_id"], app["refresh_token"]).json()
    assert asked(client, renewed["access_token"], "tools/list").status_code == 200

    # The person disconnects it on Settings, and both access tokens stop at once, an hour before they end.
    signed_in(client)
    (listed,) = client.get("/v1/me/connections").json()["connections"]
    assert client.delete(f"/v1/me/connections/{listed['id']}", headers=FROM_CONSOLE).json() == {"connections": []}
    client.cookies.clear()
    assert asked(client, token, "tools/list").status_code == 401
    assert asked(client, renewed["access_token"], "tools/list").status_code == 401
    assert refreshed(client, app["client_id"], renewed["refresh_token"]).json()["error"] == "invalid_grant"


def test_a_code_used_twice_ends_the_connection_the_planner_keeps(client: TestClient) -> None:
    verifier, challenge = connecting.pkce()
    app_id = connecting.client_id(client)
    code = connecting.allowed(signed_in(client), connecting.sealed(client, app_id, challenge))["code"]
    client.cookies.clear()
    first = connecting.traded(client, app_id, code, verifier).json()
    assert asked(client, first["access_token"], "tools/list").status_code == 200

    assert connecting.traded(client, app_id, code, verifier).json()["error"] == "invalid_grant"
    assert asked(client, first["access_token"], "tools/list").status_code == 401
