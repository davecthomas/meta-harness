"""A request wakes the real room. Only the model, code host and other services are fakes."""

import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from psycopg import Connection

from meta_harness.chatroom import changes, model, repos, service
from meta_harness.config import skills
from test_agents import LABELS, MODEL, OPENING, REPLY, TICKETS, Room
from test_notes import REPO, SECRET, Records, records as records
from test_service import URL, client as client

pytestmark = pytest.mark.db
ON = {"enabled": True, "generation": 0, "model": MODEL, "request_id": "on"}
QUESTION = {"repo": REPO, "kind": "message", "text": "Can a receipt arrive late?", "ask": 3, "request_id": "ask"}


@pytest.fixture
def speakers(client: TestClient, conn: Connection, monkeypatch: pytest.MonkeyPatch) -> Room:
    room = Room()
    client.headers["X-MH-Actor"] = room.owner
    conn.execute(
        "INSERT INTO planner.console_user(email, invited_by, status) VALUES (%s, 'test', 'active')", (room.owner,)
    )
    monkeypatch.setattr(model, "status", lambda owner: room.settings.copy())
    monkeypatch.setattr(model, "ask", room.ask)
    scopes = {s["repo_name"]: s for s in (TICKETS, LABELS)}
    monkeypatch.setattr(repos, "resolve", AsyncMock(side_effect=scopes.__getitem__))
    return room


def _enable(client: TestClient, speakers: Room) -> None:
    response = client.put(f"{URL}/agents", json=ON)
    assert response.status_code == 200, response.text
    assert response.json()["enabled"] and response.json()["generation"] == 1
    assert len(speakers.calls) == 4
    assert all(repo == "" and set(data) == {"names", "voices"} for repo, data in speakers.calls)
    speakers.calls.clear()


def test_only_the_owner_opts_in_and_repeating_consent_never_buys_more_names(client: TestClient, speakers: Room) -> None:
    before = client.get(f"{URL}/room").json()
    assert before["agents_available"] and not before["enabled"] and before["agents"] == []
    assert client.post(f"{URL}/entries", json=QUESTION).status_code == 422
    assert client.put(f"{URL}/agents", json={**ON, "model": "old"}).status_code == 409
    assert not speakers.calls

    _enable(client, speakers)
    seats = client.put(f"{URL}/agents", json=ON).json()["agents"]
    assert len({s["name"] for s in seats}) == len({s["voice"] for s in seats}) == 4
    assert {s["voice"]: s["skill"] for s in seats} == {
        "Skeptic": skills.shipped_text("chat-skeptic"),
        "Enthusiast": skills.shipped_text("chat-enthusiast"),
        "Historian": skills.shipped_text("chat-historian"),
        "Minimalist": skills.shipped_text("chat-minimalist"),
    }
    other = {"X-MH-Actor": f"other-{speakers.owner}", "X-MH-Role": "admin"}
    room = client.get(f"{URL}/room", headers=other).json()
    assert not room["enabled"] and room["agents"] == []
    assert client.put(f"{URL}/agents", json={"enabled": False, "generation": 0}).status_code == 409
    off = client.put(f"{URL}/agents", json={"enabled": False, "generation": 1}).json()
    assert not off["enabled"] and off["agents"] == seats and not speakers.calls


def test_retry_setup_is_an_explicit_one_time_request(client: TestClient, speakers: Room) -> None:
    speakers.answers = [{}]
    assert client.put(f"{URL}/agents", json=ON).status_code == 200
    assert client.get(f"{URL}/room").json()["setup_failed"] and len(speakers.calls) == 1
    retry = {"generation": 1, "request_id": "retry"}
    for _ in range(2):
        assert client.post(f"{URL}/agents/retry", json=retry).status_code == 200
    room = client.get(f"{URL}/room").json()
    assert not room["setup_failed"] and len(room["agents"]) == 4 and len(speakers.calls) == 5


def test_a_fallback_edit_requires_the_full_new_order_even_when_the_first_model_stays(
    client: TestClient, speakers: Room
) -> None:
    _enable(client, speakers)
    order = f"{MODEL}, provider:backup, provider:other"
    speakers.settings["model"] = order
    room = client.get(f"{URL}/room").json()
    assert not room["enabled"] and room["problem"] == model.MODEL_CHANGED
    enable = {**ON, "request_id": "again", "generation": room["generation"]}
    assert client.put(f"{URL}/agents", json=enable).status_code == 409
    assert client.put(f"{URL}/agents", json={**enable, "model": order}).json()["enabled"]
    speakers.settings["model"] = f"{MODEL}, provider:other, provider:backup"
    assert not client.get(f"{URL}/room").json()["enabled"]
    assert not speakers.calls


def test_one_answer_from_the_named_seat_even_when_the_question_is_sent_twice(
    client: TestClient, speakers: Room
) -> None:
    _enable(client, speakers)
    speakers.answers = [REPLY]
    question = client.post(f"{URL}/entries", json=QUESTION).json()
    assert client.post(f"{URL}/entries", json=QUESTION).json()["id"] == question["id"]
    original, reply = client.get(f"{URL}/entries", params={"thread_of": question["id"]}).json()["entries"]
    assert original["reply_state"] == "answered"
    assert (reply["seat"], reply["parent_id"], reply["text"]) == (3, original["id"], REPLY["text"])
    [(repo, prompt)] = speakers.calls
    assert (repo, prompt["seat"], prompt["sources"][0]["text"]) == (REPO, 3, QUESTION["text"])


def test_failed_answer_shows_the_state_without_the_private_error(
    client: TestClient, speakers: Room, caplog: pytest.LogCaptureFixture
) -> None:
    _enable(client, speakers)

    async def fail() -> None:
        raise RuntimeError("private model input")

    speakers.during = fail
    assert client.post(f"{URL}/entries", json=QUESTION).status_code == 200
    page = client.get(f"{URL}/entries")
    [question] = page.json()["entries"]
    assert question["reply_state"] == "failed" and len(speakers.calls) == 1
    assert "private model input" not in page.text + caplog.text


def test_comparison_shares_only_the_selected_insights_and_stop_keeps_the_thread(
    client: TestClient, speakers: Room
) -> None:
    def insight(repo: str, text: str) -> dict:
        body = {"repo": repo, "kind": "insight", "text": text, "evidence": "Retry test", "why": "Print once."}
        return client.post(f"{URL}/entries", json={**body, "request_id": uuid4().hex}).json()

    insight(REPO, "Receipt history")
    first = insight(REPO, "Private receipt")
    second = insight(LABELS["repo_name"], "Public receipt")
    _enable(client, speakers)
    pair = {"first_id": first["id"], "second_id": second["id"], "request_id": "pair"}
    root = client.post(f"{URL}/comparisons", json=pair).json()
    [(repo, prompt)] = speakers.calls
    assert repo == "" and [s["text"] for s in prompt["sources"]] == [root["text"], first["text"], second["text"]]
    stop = f"{URL}/comparisons/{root['id']}/stop"
    stopped = client.post(stop).json()
    assert stopped["pair"]["stopped_at"] and client.post(stop).json() == stopped
    assert client.post(f"{URL}/entries", json={**QUESTION, "parent_id": root["id"]}).status_code == 409
    assert client.get(f"{URL}/entries", params={"thread_of": root["id"]}).json()["entries"] == [stopped]
    assert len(speakers.calls) == 1
    public = {**QUESTION, "repo": LABELS["repo_name"], "request_id": "public"}
    assert client.post(f"{URL}/entries", json=public).status_code == 200
    [(repo, prompt)] = speakers.calls[1:]
    assert repo == public["repo"] and first["text"] not in str(prompt)


@pytest.mark.parametrize(
    ("path", "fields"),
    [("offer", {"repo": REPO}), ("notes", {"generation": 1, "start_event_id": "start", "text": SECRET})],
)
def test_only_a_service_acting_for_itself_can_hand_off_a_note(client: TestClient, path: str, fields: dict) -> None:
    body = {"task_id": "task", "run_id": "run", **fields}
    browser = client.post(f"{URL}/{path}", json=body)
    assert browser.status_code == 403 and SECRET not in browser.text
    client.headers.clear()
    anonymous = client.post(f"{URL}/{path}", json=body)
    assert anonymous.status_code == 401 and SECRET not in anonymous.text


def test_a_service_note_reaches_the_goal_owners_speaker_once_without_returning_room_content(
    records: Records, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    ask = AsyncMock(side_effect=[OPENING, {"tool": "quiet"}])
    monkeypatch.setattr(model, "ask", ask)
    monkeypatch.setattr(model, "status", lambda owner: {"model": "speaker", "problem": None, "day": {}, "month": {}})
    monkeypatch.setattr(changes, "announce", AsyncMock())
    owner = {"X-MH-Actor": records.owner, "X-MH-Role": "user"}
    ids = {"task_id": records.task_id, "run_id": records.run_id}
    start = records.start()
    with TestClient(service.create_app(service_keys={"test-key": "worker"})) as http:
        http.headers["Authorization"] = "Bearer test-key"
        offer = http.post(f"{URL}/offer", json={**ids, "repo": REPO}).json()
        assert offer == {"start_event_id": start, "generation": 1}
        assert http.get(f"{URL}/room", headers=owner).json()["tasks"] == [
            {"id": records.task_id, "repo": REPO, "title": "Receipt"}
        ]
        records.add("file_changed", {"path": "test_receipt.py"})
        note = {**ids, **offer, "text": f"Ticket 41 printed twice. {SECRET}"}
        invalid = http.post(f"{URL}/notes", json={**note, "owner": "someone@example.org"})
        assert invalid.status_code == 422 and SECRET not in invalid.text
        ask.assert_not_awaited()
        for _ in range(2):
            sent = http.post(f"{URL}/notes", json=note)
            assert sent.status_code == 204 and not sent.content
        page = http.get(f"{URL}/entries", headers=owner)
    first, follow_up = ask.await_args_list
    assert first.args[0] == records.owner and first.args[2] == REPO
    assert json.loads(first.args[4])["note"] == "Ticket 41 printed twice. [redacted]"
    assert "note" not in json.loads(follow_up.args[4]) and "Ticket 41" not in follow_up.args[4]
    [entry] = page.json()["entries"]
    assert (entry["text"], entry["seat"], entry["source_role"]) == (OPENING["text"], OPENING["seat"], "worker")
    assert entry["task_id"] == records.task_id and entry["source"]["run_id"] == records.run_id
    assert entry["source"]["files"] == ["test_receipt.py"]
    assert "Ticket 41" not in page.text + caplog.text and start not in page.text
    assert "Private prompt" not in str(ask.await_args_list)
    assert SECRET not in page.text + caplog.text + str(ask.await_args_list)


@pytest.mark.parametrize(
    ("kind", "template", "role", "event", "payload"),
    [
        ("", "plan-v1", "planner", "plan_summarized", {"summary": "No receipt on retry.", "notes": ["Private step"]}),
        (
            "plan_review",
            "plan-review-v1",
            "plan reviewer",
            "review_submitted",
            {"findings": [{"body": "No receipt on retry."}]},
        ),
        (
            "document_review",
            "document-review-v1",
            "document reviewer",
            "review_submitted",
            {"findings": [{"body": "No receipt on retry."}]},
        ),
    ],
)
def test_architects_discuss_a_planning_note_without_a_user_post_or_edit(
    records: Records,
    conn: Connection,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    template: str,
    role: str,
    event: str,
    payload: dict,
) -> None:
    records.planning(conn, kind)
    start = records.start("task", template)
    opening = {**OPENING, "text": f"The {role} flagged a missing receipt on retry."}
    ask = AsyncMock(side_effect=[opening, REPLY, {"tool": "quiet"}])
    monkeypatch.setattr(model, "ask", ask)
    monkeypatch.setattr(model, "status", lambda owner: {"model": "speaker", "problem": None, "day": {}, "month": {}})
    monkeypatch.setattr(changes, "announce", AsyncMock())
    owner = {"X-MH-Actor": records.owner, "X-MH-Role": "user"}
    ids = {"task_id": records.task_id, "run_id": records.run_id}
    with TestClient(service.create_app(service_keys={"test-key": "worker"})) as http:
        http.headers["Authorization"] = "Bearer test-key"
        offer = http.post(f"{URL}/offer", json={**ids, "repo": REPO}).json()
        assert offer == {"start_event_id": start, "generation": 1}
        records.add(event, payload)
        records.end()
        sent = http.post(f"{URL}/notes", json={**ids, **offer, "text": f"Private note {SECRET}"})
        assert sent.status_code == 204 and not sent.content
        [latest] = http.get(f"{URL}/entries", headers=owner).json()["entries"]
        thread = http.get(f"{URL}/entries", params={"thread_of": latest["root_id"]}, headers=owner)
    first, reply = thread.json()["entries"]
    assert first["source_role"] == role and first["source"]["run_id"] == records.run_id
    assert first["evidence"] == "No receipt on retry." and first["source"]["files"] == []
    assert reply["parent_id"] == first["id"] and reply["text"] == REPLY["text"]
    assert reply["seat"] and reply["seat"] != first["seat"]
    initial, follow_up, quiet = ask.await_args_list
    assert json.loads(initial.args[4])["sources"] == [{"number": 1, "role": role, "text": first["evidence"]}]
    assert "Private note" not in thread.text + follow_up.args[4] + quiet.args[4]
    assert "Private prompt" not in str(ask.await_args_list)
    assert "Private step" not in str(ask.await_args_list)
    assert SECRET not in thread.text + str(ask.await_args_list)
