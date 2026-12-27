"""A request wakes the real room. Only the model, code host and other services are fakes."""

import asyncio
import json
from dataclasses import asdict
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from psycopg import Connection

from meta_harness import ai, call_provenance, db, outbound, passes
from meta_harness.chatroom import agents, changes, jobs, model, notes, repos, service, store
from meta_harness.config import skills
from test_agents import LABELS, MODEL, OPENING, REPLY, TICKETS, Room
from test_notes import REPO, SECRET, Records, records as records, wrote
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


def test_the_named_seat_answers_once_and_another_seat_replies_even_when_the_question_is_sent_twice(
    client: TestClient, speakers: Room
) -> None:
    _enable(client, speakers)
    speakers.answers = [REPLY, {**REPLY, "text": "Does the printer keep a log?"}]
    question = client.post(f"{URL}/entries", json=QUESTION).json()
    assert client.post(f"{URL}/entries", json=QUESTION).json()["id"] == question["id"]
    original, reply, successor = client.get(f"{URL}/entries", params={"thread_of": question["id"]}).json()["entries"]
    assert original["reply_state"] == "answered"
    assert (reply["seat"], reply["parent_id"], reply["text"]) == (3, original["id"], REPLY["text"])
    assert successor["seat"] in (1, 2, 4) and successor["parent_id"] == reply["id"]
    first, second, _ = speakers.calls
    for (repo, prompt), entry in ((first, original), (second, reply)):
        assert (repo, prompt["sources"][0]["text"]) == (REPO, entry["text"])
    assert first[1]["seat"] == 3


def test_a_plain_message_is_answered_only_when_it_asks_any_agent(
    client: TestClient, speakers: Room, conn: Connection
) -> None:
    plain = {k: v for k, v in QUESTION.items() if k != "ask"}
    asking = {**plain, "ask_any": True, "request_id": "any"}
    off = client.post(f"{URL}/entries", json=asking)
    assert off.status_code == 422 and off.json()["detail"] == store.NO_REPLIES
    _enable(client, speakers)
    insight = {**asking, "kind": "insight", "evidence": "Retry test", "why": "Print once."}
    for refused, says in (({**asking, "ask": 3}, "one agent or any agent"), (insight, "Post a message")):
        answer = client.post(f"{URL}/entries", json=refused)
        assert answer.status_code == 422 and says in answer.json()["detail"]
    assert client.get(f"{URL}/entries").json()["entries"] == []
    assert client.post(f"{URL}/entries", json=plain).json()["reply_state"] is None
    assert not speakers.calls

    speakers.answers = [{**REPLY, "seat": 2}]
    message = client.post(f"{URL}/entries", json=asking).json()
    assert (message["reply_state"], message["reply_seat"]) == ("pending", None)
    assert client.post(f"{URL}/entries", json=asking).json()["id"] == message["id"]
    original, reply = client.get(f"{URL}/entries", params={"thread_of": message["id"]}).json()["entries"]
    assert (original["reply_state"], original["reply_seat"], reply["seat"]) == ("answered", 2, 2)
    # Only automatic and note turns take a slot, so the reply to the answer has the thread's first.
    turns = conn.execute(
        "SELECT kind, parent_id, trigger_key FROM chatroom.chat_turn WHERE owner = %s AND kind <> 'name' "
        "ORDER BY kind DESC",
        (speakers.owner,),
    ).fetchall()
    assert turns == [
        ("direct", message["id"], f"direct:{message['id']}"),
        ("auto", reply["id"], f"auto:{message['id']}:1"),
    ]


@pytest.mark.parametrize(
    ("answer", "failure"),
    [
        (RuntimeError("Private words?"), "RuntimeError"),
        ({**REPLY, "text": "Private words?", "ask": 3}, "Rejected (ask)"),
        # A needed field left out is named, by the room's own name for it.
        (
            {"tool": "chat_reply", "parent": 1, "kind": "insight", "text": "Private words?"},
            "Rejected (fields: sources, why)",
        ),
        # An answer cut off at its token limit: the log says so, since more room is the fix.
        (ai.AiError("Private words?", finish="length"), "AiError (length)"),
        (ai.AiError("Private words?"), "AiError"),
    ],
)
def test_failed_answer_shows_the_state_without_the_private_error(
    client: TestClient, speakers: Room, caplog: pytest.LogCaptureFixture, answer: dict | Exception, failure: str
) -> None:
    _enable(client, speakers)

    async def fail() -> None:
        assert isinstance(answer, Exception)
        raise answer

    if isinstance(answer, dict):
        speakers.answers = [answer, answer]
    else:
        speakers.during = fail
    # A broken rule is told once and asked again. A failed call is not.
    tries = 2 if isinstance(answer, dict) else 1
    assert client.post(f"{URL}/entries", json=QUESTION).status_code == 200
    page = client.get(f"{URL}/entries")
    [question] = page.json()["entries"]
    assert question["reply_state"] == "failed" and len(speakers.calls) == tries
    assert "Private words?" not in page.text + caplog.text
    [logged] = [record for record in caplog.records if record.msg == "Chatroom %s failed: %s"]
    assert logged.args == ("direct", failure)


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
    for asking in (QUESTION, {**QUESTION, "ask": None, "ask_any": True}):
        assert client.post(f"{URL}/entries", json={**asking, "parent_id": root["id"]}).status_code == 409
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


def _saved_source(conn: Connection, entry_id: str) -> dict:
    """What a post keeps of where its evidence came from, more than the API returns."""
    return conn.execute("SELECT source FROM chatroom.chat_entry WHERE id = %s", (entry_id,)).fetchone()[0]


def test_a_service_note_reaches_the_goal_owners_speaker_once_without_returning_room_content(
    records: Records, conn: Connection, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    ask = AsyncMock(side_effect=[wrote(OPENING), ai.AiError("No answer is left.")])
    monkeypatch.setattr(model, "ask", ask)
    monkeypatch.setattr(model, "status", lambda owner: {"model": "speaker", "problem": None, "day": {}, "month": {}})
    monkeypatch.setattr(changes, "announce", AsyncMock())
    owner = {"X-MH-Actor": records.owner, "X-MH-Role": "user"}
    ids = {"task_id": records.task_id, "run_id": records.run_id}
    start = records.start()
    with TestClient(service.create_app(service_keys={"test-key": "worker"})) as http:
        http.headers["Authorization"] = "Bearer test-key"
        assert http.get(f"{URL}/room", headers=owner).json()["activity"] == "no_run"
        offer = http.post(f"{URL}/offer", json={**ids, "repo": REPO}).json()
        assert offer == {"start_event_id": start, "generation": 1}
        room = http.get(f"{URL}/room", headers=owner).json()
        assert room["activity"] == "waiting"
        assert room["tasks"] == [{"id": records.task_id, "repo": REPO, "title": "Receipt"}]
        call = records.answer(1)
        records.add("file_changed", {"path": "test_receipt.py"})
        records.answer(2)
        note = {**ids, **offer, "text": f"Ticket 41 printed twice. {SECRET}"}
        invalid = http.post(f"{URL}/notes", json={**note, "owner": "someone@example.org"})
        assert invalid.status_code == 422 and SECRET not in invalid.text
        ask.assert_not_awaited()
        for _ in range(2):
            sent = http.post(f"{URL}/notes", json=note)
            assert sent.status_code == 204 and not sent.content
        status = http.get(f"{URL}/room", headers=owner)
        assert status.json()["activity"] == "answered"
        assert "Ticket 41" not in status.text and start not in status.text
        page = http.get(f"{URL}/entries", headers=owner)
    first, follow_up = ask.await_args_list
    assert first.args[0] == records.owner and first.args[2] == REPO
    assert json.loads(first.args[4])["note"] == "Ticket 41 printed twice. [redacted]"
    assert "note" not in json.loads(follow_up.args[4]) and "Ticket 41" not in follow_up.args[4]
    [entry] = page.json()["entries"]
    assert (entry["text"], entry["seat"], entry["source_role"]) == (OPENING["text"], OPENING["seat"], "worker")
    assert entry["task_id"] == records.task_id and entry["source"]["run_id"] == records.run_id
    assert entry["source"]["files"] == ["test_receipt.py"]
    # The room keeps the model call behind the record it cited, and the one that wrote the post. The page names both, and
    # the architects get the first one's exact version and its time. Neither gets the provider's own ID for an answer.
    saved, made_by = _saved_source(conn, entry["id"]), asdict(wrote(OPENING)[1])
    assert saved["call"] == call and saved["made_by"] == made_by
    assert entry["source"]["provenance"] == call_provenance.shown(call)
    assert entry["provenance"] == call_provenance.shown(made_by)
    [record, *_] = json.loads(first.args[4])["sources"]
    assert (record["model_version"], record["at"]) == (call["model_version"], call["at"])
    asked = str(ask.await_args_list)
    assert call["request_id"] not in asked and made_by["request_id"] not in asked
    assert call["response_id"] not in page.text + asked
    # Each turn's own call is recorded for the task and the goal it is about. A follow-up on the thread is about none.
    assert first.kwargs == {"goal_id": records.goal["id"], "task_id": records.task_id} and not follow_up.kwargs
    assert "Ticket 41" not in page.text + caplog.text and start not in page.text
    assert "Private prompt" not in str(ask.await_args_list)
    assert SECRET not in page.text + caplog.text + str(ask.await_args_list)


@pytest.mark.parametrize("private_note", [True, False])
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
async def test_architects_discuss_a_planning_note_without_a_user_post_or_edit(
    records: Records,
    conn: Connection,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    template: str,
    role: str,
    event: str,
    payload: dict,
    private_note: bool,
) -> None:
    records.planning(conn, kind)
    start = records.start("task", template)
    opening = {**OPENING, "text": f"The {role} flagged a missing receipt on retry."}
    ask = AsyncMock(side_effect=[wrote(opening), wrote(REPLY, "b"), ai.AiError("No answer is left.")])
    monkeypatch.setattr(model, "ask", ask)
    monkeypatch.setattr(model, "status", lambda owner: {"model": "speaker", "problem": None, "day": {}, "month": {}})
    monkeypatch.setattr(changes, "announce", AsyncMock())
    owner = {"X-MH-Actor": records.owner, "X-MH-Role": "user"}
    ids = {"task_id": records.task_id, "run_id": records.run_id}
    with TestClient(service.create_app(service_keys={"test-key": "worker"})) as http:
        http.headers["Authorization"] = "Bearer test-key"
        offer = http.post(f"{URL}/offer", json={**ids, "repo": REPO}).json()
        assert offer == {"start_event_id": start, "generation": 1}
        # The report names the call that made it, which stands even over a later one.
        call = records.answer(1)
        records.answer(2)
        report = records.add(event, {**payload, "call": call})
        wake = passes.Woken.by({**report, "goal_id": records.goal["id"]})
        if private_note:
            records.end()
            sent = http.post(f"{URL}/notes", json={**ids, **offer, "text": f"Private note {SECRET}"})
            assert sent.status_code == 204 and not sent.content
        await jobs.follow(wake)
        await jobs.follow(wake)
        assert ask.await_count == 3
        if not private_note:
            assert http.get(f"{URL}/room", headers=owner).json()["tasks"][0]["id"] == records.task_id
            assert not await records.send(start, "This must not buy another turn.")
        [latest] = http.get(f"{URL}/entries", headers=owner).json()["entries"]
        thread = http.get(f"{URL}/entries", params={"thread_of": latest["root_id"]}, headers=owner)
    first, reply = thread.json()["entries"]
    assert first["source_role"] == role and first["source"]["run_id"] == records.run_id
    assert first["evidence"] == "No receipt on retry." and first["source"]["files"] == []
    saved = _saved_source(conn, first["id"])
    assert saved["call"] == call and saved["made_by"]["request_id"] == "a" * 32
    # A reply to a post cites no run, so it keeps only the call that wrote it.
    replied = _saved_source(conn, reply["id"])
    assert "call" not in replied and replied["made_by"]["request_id"] == "b" * 32
    assert reply["parent_id"] == first["id"] and reply["text"] == REPLY["text"]
    assert reply["seat"] and reply["seat"] != first["seat"]
    initial, follow_up, last = ask.await_args_list
    made = {"model_version": call["model_version"], "at": call["at"]}
    assert json.loads(initial.args[4])["sources"] == [{"number": 1, "role": role, "text": first["evidence"], **made}]
    assert "Private note" not in thread.text + follow_up.args[4] + last.args[4]
    assert "Private prompt" not in str(ask.await_args_list)
    assert "Private step" not in str(ask.await_args_list)
    assert SECRET not in thread.text + str(ask.await_args_list)


async def test_a_quote_is_redacted_and_its_wording_never_holds_the_post_back(
    records: Records, conn: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The quote is the run's own words. Only what the architect wrote has to pass the writing check."""
    summary = (
        "The plan keeps one receipt for each order across every retry so that a printer which restarts in the middle "
        "of a job never prints the same ticket twice for one clerk"
    )
    with pytest.raises(outbound.Blocked):
        await model.prepare(f"{summary}.")
    records.planning(conn, "")
    start = records.start("task", "plan-v1")
    assert await records.offer() and await records.send(start)
    records.add("plan_summarized", {"summary": f"{summary}. {SECRET}"})
    monkeypatch.setattr(model, "ask", AsyncMock(side_effect=[wrote(OPENING), ai.AiError("No answer is left.")]))
    monkeypatch.setattr(model, "status", lambda owner: {"model": "speaker", "problem": None})
    with records.work.run():
        await agents.run(records.owner, "user")
        with db.session() as owned:
            [post] = store.entries(owned, records.owner)["entries"]
    assert post["text"] == OPENING["text"] and post["evidence"] == f"{summary}. [redacted]"


async def test_live_events_start_and_continue_a_discussion_before_the_worker_finishes(
    records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise the service's actual event subscription, without a private frame, a timer or a user post."""
    records.start()
    assert await records.offer()
    first = {**OPENING, "text": "The worker plans to keep receipts across retries."}
    ask = AsyncMock(
        side_effect=[wrote(first), wrote(REPLY), ai.AiError("No answer is left."), wrote({"tool": "quiet"})]
    )
    monkeypatch.setattr(model, "ask", ask)
    monkeypatch.setattr(model, "status", lambda owner: {"model": "speaker", "problem": None})
    monkeypatch.setattr(changes, "announce", AsyncMock())
    monkeypatch.setattr(service.following, "start", lambda *args: [])
    ready = asyncio.Event()
    follow = jobs.follow

    async def on_event(woken: passes.Woken) -> None:
        if woken.by_timer:
            ready.set()
            return
        await follow(woken)

    monkeypatch.setattr(jobs, "follow", on_event)
    app = service.create_app(service_keys={"test-key": "worker"}, follow=True)
    step = {"step": f"Keep receipts across retries. {SECRET}", "status": "pending"}
    with records.work.run():
        async with app.router.lifespan_context(app):
            await asyncio.wait_for(ready.wait(), timeout=5)
            assert set(passes.status("Chatroom recovery").on) == {*notes.SOURCES, "attempt_finished"}
            # An image from before the calls had names.
            records.add("model_call", {"turn": 1, "engine": "claude", "model": "claude-haiku-4-5"})
            plan = records.add("plan_updated", {"steps": [step]})
            passes.hear({**plan, "goal_id": records.goal["id"]})
            await passes.settled()
            assert ask.await_count == 3
            with db.session() as conn:
                [latest] = store.entries(conn, records.owner)["entries"]
                opening, reply = store.entries(conn, records.owner, thread_of=latest["root_id"])["entries"]
                assert "call" not in _saved_source(conn, opening["id"])
            assert opening["text"] == first["text"] and reply["text"] == REPLY["text"]
            assert opening["seat"] != reply["seat"]
            assert opening["source"]["run_id"] == records.run_id
            assert opening["evidence"] == "Planned work: Keep receipts across retries. [redacted]"

            repeated = records.add("plan_updated", {"steps": [{**step, "status": "in_progress"}]})
            passes.hear({**repeated, "goal_id": records.goal["id"]})
            await passes.settled()
            assert ask.await_count == 3

            records.add("file_changed", {"path": "receipt.py"})
            changed = records.add("plan_updated", {"steps": [{**step, "status": "done"}]})
            passes.hear({**changed, "goal_id": records.goal["id"]})
            await passes.settled()
            assert ask.await_count == 4 and "receipt.py" in ask.call_args.args[4]
            assert SECRET not in str(ask.await_args_list)
            assert notes.active(records.owner)[0]["id"] == records.task_id
