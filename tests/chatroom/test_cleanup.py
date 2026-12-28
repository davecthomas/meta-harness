"""The signed-in owner previews whole threads, then confirms exactly the ones to remove."""

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from psycopg import errors as pg_errors

from meta_harness import db, outbound
from meta_harness.chatroom import changes, drafts, store, turns
from meta_harness.work import Work
from test_service import URL, client as client
from test_store import PARCELS, TICKETS, _agents, _decide, _post, _run, _turn

pytestmark = pytest.mark.db
CLEANUP = f"{URL}/cleanup"


@pytest.fixture
def owner(client: TestClient) -> str:
    name = client.headers["X-MH-Actor"]
    with db.session(Work.from_request(name, "user")) as conn:
        _agents(conn, name)
    return name


def _choice(entry: dict) -> dict:
    return {"root_id": entry["root_id"], "seen": entry["seq"]}


def test_delete_only_selected_threads_and_keep_the_run_from_reporting_again(
    client: TestClient, owner: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    announce = AsyncMock()
    monkeypatch.setattr(changes, "announce", announce)
    with db.session(Work.from_request(owner, "user")) as conn:
        _run(conn, owner)
        conn.execute("UPDATE chatroom.chat_room SET enabled_at = to_timestamp(0) WHERE owner = %s", (owner,))
        root = _post(conn, owner, "proposal", seat=1, subject=outbound.trusted("Lost receipt"))
        reply = _post(conn, owner, seat=2, parent_id=root["id"], source={"entries": [root["id"]]})
        _turn(conn, owner, root, state="done")
        note = _turn(conn, owner, root, kind="note", state="done")
        conn.execute(
            "UPDATE chatroom.chat_turn SET source_key = 'start', entry_id = %s, start_event_id = 'start' "
            "WHERE owner = %s AND id = %s",
            (root["id"], owner, note),
        )
        other = _post(conn, owner, seat=3, **PARCELS)
        keep = _post(conn, owner, seat=4, **PARCELS)
    preview = client.get(CLEANUP, params={"repo_id": TICKETS["repo_id"]}).json()
    assert preview == {
        "threads": [
            {
                **_choice(reply),
                "repo_name": TICKETS["repo_name"],
                "subject": "Lost receipt",
                "at": reply["at"],
                "posts": 2,
                "text": root["text"],
                "kind": "proposal",
                "why": root["why"],
                "alternative": root["alternative"],
            }
        ]
    }
    batch = {"confirm": True, "threads": [_choice(reply), _choice(other)]}
    answer = client.post(CLEANUP, json=batch)
    assert answer.json() == {"deleted": [root["id"], other["id"]]}
    announce.assert_awaited_once_with(owner)
    assert client.get(f"{URL}/entries").json()["entries"] == [keep]
    assert client.get(f"{URL}/entries", params={"thread_of": reply["id"]}).status_code == 404
    assert client.post(CLEANUP, json=batch).status_code == 409
    with db.session(Work.from_request(owner, "user")) as conn:
        room = store.lock(conn, owner)
        assert room["revision"] == keep["seq"] + 1
        assert turns.queue_notes(conn, room, [("start", "start")]) == 0
        assert conn.execute(
            "SELECT source_key, root_id, parent_id, entry_id FROM chatroom.chat_turn WHERE owner = %s", (owner,)
        ).fetchall() == [("start", None, None, None)]


def test_never_offer_a_persons_conversation_or_a_decision(client: TestClient, owner: str) -> None:
    with db.session(Work.from_request(owner, "user")) as conn:
        _post(conn, owner)
        joined = _post(conn, owner, seat=2)
        _post(conn, owner, parent_id=joined["id"])
        proposal = _post(conn, owner, "proposal", seat=1)
        _decide(conn, owner, proposal, proposal["seq"])
    assert client.get(CLEANUP).json() == {"threads": []}


def test_a_comparison_protects_both_sources_even_after_it_stops(client: TestClient, owner: str) -> None:
    with db.session(Work.from_request(owner, "user")) as conn:
        first = _post(conn, owner, "insight", seat=1)
        second = _post(conn, owner, "insight", seat=2, **PARCELS)
        pair = store.compare(conn, owner, first["id"], second["id"], "pair")
        store.stop(conn, owner, pair["id"])
    assert client.get(CLEANUP).json() == {"threads": []}


def test_a_citation_in_another_thread_protects_the_whole_source_thread(client: TestClient, owner: str) -> None:
    with db.session(Work.from_request(owner, "user")) as conn:
        root = _post(conn, owner, seat=2)
        reply = _post(conn, owner, seat=1, parent_id=root["id"])
        citing = _post(conn, owner, seat=3, source={"entries": [reply["id"]]})
    [candidate] = client.get(CLEANUP).json()["threads"]
    assert candidate["root_id"] == citing["id"]
    assert client.post(CLEANUP, json={"confirm": True, "threads": [_choice(reply)]}).status_code == 409


@pytest.mark.parametrize("state", ["queued", "claimed"])
def test_a_pending_reply_keeps_the_thread(client: TestClient, owner: str, state: str) -> None:
    with db.session(Work.from_request(owner, "user")) as conn:
        _turn(conn, owner, _post(conn, owner, seat=2), state=state)
    assert client.get(CLEANUP).json() == {"threads": []}


def test_a_draft_started_after_preview_cancels_deletion_even_without_a_new_post(client: TestClient, owner: str) -> None:
    with db.session(Work.from_request(owner, "user")) as conn:
        root = _post(conn, owner, seat=2)
        reply = _post(conn, owner, parent_id=root["id"], seat=1)
    assert client.get(CLEANUP).json()["threads"][0]["seen"] == reply["seq"]
    with db.session(Work.from_request(owner, "user")) as conn:
        store.lock(conn, owner)
        drafts.begin(conn, owner, reply["id"], "draft", "")
    assert client.post(CLEANUP, json={"confirm": True, "threads": [_choice(reply)]}).status_code == 409
    assert client.get(CLEANUP).json() == {"threads": []}
    assert client.get(f"{URL}/entries").json()["entries"] == [reply]


def test_one_new_agent_reply_cancels_the_entire_batch(client: TestClient, owner: str) -> None:
    with db.session(Work.from_request(owner, "user")) as conn:
        first = _post(conn, owner, seat=2)
        second = _post(conn, owner, seat=3)
        latest = _post(conn, owner, seat=1, parent_id=second["id"])
    batch = {"confirm": True, "threads": [_choice(first), _choice(second)]}
    assert client.post(CLEANUP, json=batch).status_code == 409
    assert client.get(f"{URL}/entries").json()["entries"] == [latest, first]


@pytest.mark.parametrize("confirm", [False, "true", 1, None])
def test_deletion_needs_an_explicit_yes(client: TestClient, owner: str, confirm: object) -> None:
    with db.session(Work.from_request(owner, "user")) as conn:
        entry = _post(conn, owner, seat=2)
    assert client.post(CLEANUP, json={"confirm": confirm, "threads": [_choice(entry)]}).status_code == 422
    assert client.get(f"{URL}/entries").json()["entries"] == [entry]


def test_an_agent_post_still_rejects_an_ordinary_delete(owner: str) -> None:
    with db.session(Work.from_request(owner, "user")) as conn:
        entry = _post(conn, owner, seat=1)
        with pytest.raises(pg_errors.CheckViolation), conn.transaction():
            conn.execute("DELETE FROM chatroom.chat_entry WHERE owner = %s AND id = %s", (owner, entry["id"]))
        assert store.get(conn, owner, entry["id"]) == entry


def test_a_repeated_thread_cannot_stand_in_for_a_second_selection(client: TestClient, owner: str) -> None:
    with db.session(Work.from_request(owner, "user")) as conn:
        entry = _post(conn, owner, seat=2)
    batch = {"confirm": True, "threads": [_choice(entry), _choice(entry)]}
    assert client.post(CLEANUP, json=batch).status_code == 422
    assert client.get(f"{URL}/entries").json()["entries"] == [entry]


def test_even_an_admin_cannot_preview_or_remove_another_persons_posts(client: TestClient, owner: str) -> None:
    with db.session(Work.from_request(owner, "user")) as conn:
        entry = _post(conn, owner, seat=2)
    admin = {"X-MH-Actor": f"other-{owner}", "X-MH-Role": "admin"}
    assert client.get(CLEANUP, headers=admin).json() == {"threads": []}
    batch = {"confirm": True, "threads": [_choice(entry)]}
    assert client.post(CLEANUP, headers=admin, json=batch).status_code == 409
    assert client.get(f"{URL}/entries").json()["entries"] == [entry]
    del client.headers["X-MH-Actor"]
    del client.headers["X-MH-Role"]
    assert client.get(CLEANUP).status_code == 403
    assert client.post(CLEANUP, json=batch).status_code == 403
