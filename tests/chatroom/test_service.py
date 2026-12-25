"""The signed-in room through the same HTTP interface the console uses."""

from collections.abc import Iterator
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from psycopg import Connection

from meta_harness import errors, migrations
from meta_harness.chatroom import changes, repos, service

pytestmark = pytest.mark.db
URL = "/v1/chatroom"
TICKETS = {"repo_id": "github:1", "repo_name": "org/tickets", "account_id": "1", "visibility": "private"}
PROPOSAL = {
    "repo": "org/tickets",
    "kind": "proposal",
    "subject": "Duplicate prints",
    "text": "Ask the clerk to reprint.",
    "alternative": "Retry the order.",
    "why": "One receipt can get lost.",
    "category": "Reliability",
    "request_id": "print",
}


@pytest.fixture
def client(conn: Connection, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    migrations.apply(conn)
    monkeypatch.setattr(changes, "announce", AsyncMock())
    monkeypatch.setattr(repos, "resolve", AsyncMock(return_value=TICKETS))
    with TestClient(service.create_app(service_keys={"test-key": "edge"})) as http:
        http.headers.update(
            {"Authorization": "Bearer test-key", "X-MH-Actor": f"nell-{uuid4().hex}@example.org", "X-MH-Role": "user"}
        )
        yield http


def test_private_proposal_to_decision_after_repo_access_ends(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert client.get("/health").json()["status"] == "ok"
    assert client.get(f"{URL}/room").json()["repos"] == []
    entry = client.post(f"{URL}/entries", json=PROPOSAL).json()
    assert entry["verdict_choices"] == ["accept", "decline"]
    assert "owner" not in entry and "account_id" not in entry
    assert client.post(f"{URL}/entries", json=PROPOSAL).json() == entry
    assert client.get(f"{URL}/room").json()["repos"] == [{"repo_id": "github:1", "repo_name": "org/tickets"}]
    page = client.post(f"{URL}/search", json={"view": "log", "words": "receipt prints"}).json()
    assert page["entries"] == [entry]
    thread = client.get(f"{URL}/entries", params={"thread_of": entry["id"]}).json()
    assert thread["thread_seq"] == entry["seq"]
    monkeypatch.setattr(repos, "resolve", AsyncMock(side_effect=errors.NotNow("gone")))
    decision = {
        "request_id": "decision",
        "seen": entry["seq"],
        "text": "Ask first.",
        "why": "Lost receipt.",
        "verdict": "accept",
    }
    path = f"{URL}/proposals/{entry['id']}/decision"
    answer = client.post(path, json=decision).json()
    assert answer["decision"]["state"] == "accepted"
    assert answer["affected"][0]["state"] == "settled"
    assert client.post(path, json=decision).json() == answer
    assert len(client.get(f"{URL}/entries?view=log&category=Reliability").json()["entries"]) == 2


def test_a_different_admin_cannot_read_or_answer_the_proposal(client: TestClient) -> None:
    entry = client.post(f"{URL}/entries", json=PROPOSAL).json()
    client.headers.update({"X-MH-Actor": "another-admin@example.org", "X-MH-Role": "admin"})
    assert client.post(f"{URL}/search", json={"words": "clerk"}).json()["entries"] == []
    assert client.get(f"{URL}/entries", params={"thread_of": entry["id"]}).status_code == 404
    assert client.post(f"{URL}/entries", json={**PROPOSAL, "parent_id": entry["id"]}).status_code == 404


def test_service_keys_alone_cannot_open_a_room(client: TestClient) -> None:
    del client.headers["X-MH-Actor"]
    del client.headers["X-MH-Role"]
    assert client.get(f"{URL}/room").status_code == 403
    assert client.post(f"{URL}/entries", json=PROPOSAL).status_code == 403


def test_request_cannot_choose_the_speaker_or_echo_private_fields(client: TestClient) -> None:
    response = client.post(f"{URL}/entries", json={**PROPOSAL, "seat": 2, "owner": "private@example.org"})
    assert response.status_code == 422
    assert "private@example.org" not in response.text
    assert client.get(f"{URL}/entries").json()["entries"] == []


def test_reply_checks_the_parent_scope_and_never_changes_its_repo(client: TestClient) -> None:
    entry = client.post(f"{URL}/entries", json=PROPOSAL).json()
    reply = {"parent_id": entry["id"], "text": "What about offline?", "kind": "message", "request_id": "reply"}
    assert client.post(f"{URL}/entries", json={**reply, "repo": "org/other"}).status_code == 422
    saved = client.post(f"{URL}/entries", json={**reply, "repo": "org/tickets"}).json()
    assert saved["root_id"] == entry["id"] and saved["category"] == "Reliability"
    assert client.get(f"{URL}/entries").json()["entries"] == [saved]
