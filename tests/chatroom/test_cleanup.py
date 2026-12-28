"""The signed-in owner previews whole threads, then confirms exactly the ones to remove."""

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from psycopg import errors as pg_errors

from meta_harness import db, outbound
from meta_harness.chatroom import changes, drafts, store, turns
from meta_harness.planner import decisions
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
    return {"root_id": entry["root_id"], "seen": entry["seq"], "personal": False, "decision": False, "draft": ""}


def _select_all(preview: dict) -> dict:
    keys = ("root_id", "seen", "personal", "decision", "draft")
    return {"confirm": True, "threads": [{key: row[key] for key in keys} for row in preview["threads"]]}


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
                "second_repo_name": None,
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


def test_select_all_includes_the_owners_posts_replies_and_chat_decisions(client: TestClient, owner: str) -> None:
    with db.session(Work.from_request(owner, "user")) as conn:
        first = _post(conn, owner)
        joined = _post(conn, owner, seat=2)
        _post(conn, owner, parent_id=joined["id"])
        proposal = _post(conn, owner, "proposal", seat=1)
        _decide(conn, owner, proposal, proposal["seq"])
    preview = client.get(CLEANUP).json()
    assert [(t["personal"], t["decision"]) for t in preview["threads"]] == [(True, False), (True, False), (True, True)]
    assert client.post(CLEANUP, json=_select_all(preview)).json() == {
        "deleted": [first["id"], joined["id"], proposal["id"]]
    }
    assert client.get(CLEANUP).json() == {"threads": []}


def test_an_old_console_cannot_delete_the_posts_it_promised_to_keep(client: TestClient, owner: str) -> None:
    with db.session(Work.from_request(owner, "user")) as conn:
        entry = _post(conn, owner)
    old = {"root_id": entry["id"], "seen": entry["seq"]}
    assert client.post(CLEANUP, json={"confirm": True, "threads": [old]}).status_code == 422
    assert client.post(CLEANUP, json={"confirm": True, "threads": [_choice(entry)]}).status_code == 409
    assert client.get(f"{URL}/entries").json()["entries"] == [entry]


def test_repo_adr_keeps_its_rule_but_no_link_to_the_deleted_chat(client: TestClient, owner: str) -> None:
    with db.session(Work.from_request(owner, "user")) as conn:
        root = _post(conn, owner)
    repo = f"org/{root['id']}"
    record = decisions.New(
        root["id"], repo, "Receipts", "Keep receipts.", "Audits.", "Keep all receipts.", owner, post=root["id"]
    )
    saved = decisions.save(record)
    assert client.post(CLEANUP, json=_select_all(client.get(CLEANUP).json())).status_code == 200
    [adr] = decisions.listed([repo], owner)[0]["decisions"]
    assert (adr["id"], adr["rule"], adr["post"]) == (saved, record.rule, "")


def test_a_stopped_comparison_on_either_tab_protects_sources_only_while_kept(client: TestClient, owner: str) -> None:
    with db.session(Work.from_request(owner, "user")) as conn:
        first = _post(conn, owner, "insight", seat=1)
        second = _post(conn, owner, "insight", seat=2, **PARCELS)
        pair = store.compare(conn, owner, first["id"], second["id"], "pair")
        store.stop(conn, owner, pair["id"])
    assert client.post(CLEANUP, json={"confirm": True, "threads": [_choice(first)]}).status_code == 409
    assert client.post(CLEANUP, json={"confirm": True, "threads": [_choice(second)]}).status_code == 409
    preview = client.get(CLEANUP, params={"repo_id": PARCELS["repo_id"]}).json()
    assert preview["threads"][1]["second_repo_name"] == PARCELS["repo_name"]
    assert client.post(CLEANUP, json=_select_all(preview)).json() == {"deleted": [second["id"], pair["id"]]}
    assert client.get(f"{URL}/entries").json()["entries"] == [first]


def test_a_citation_in_another_thread_protects_the_whole_source_thread(client: TestClient, owner: str) -> None:
    with db.session(Work.from_request(owner, "user")) as conn:
        root = _post(conn, owner, seat=2)
        reply = _post(conn, owner, seat=1, parent_id=root["id"])
        citing = _post(conn, owner, seat=3, source={"entries": [reply["id"]]})
    assert [t["root_id"] for t in client.get(CLEANUP).json()["threads"]] == [root["id"], citing["id"]]
    assert client.post(CLEANUP, json={"confirm": True, "threads": [_choice(reply)]}).status_code == 409
    assert client.get(f"{URL}/entries").json()["entries"] == [citing, reply]


def test_select_all_removes_all_three_layers_of_citations_in_one_batch(client: TestClient, owner: str) -> None:
    with db.session(Work.from_request(owner, "user")) as conn:
        oldest = [_post(conn, owner, seat=1) for _ in range(5)]
        middle = [_post(conn, owner, seat=2, source={"entries": [oldest[i % 5]["id"]]}) for i in range(9)]
        newest = [_post(conn, owner, seat=3, source={"entries": [middle[i % 9]["id"]]}) for i in range(23)]
    batch = _select_all(client.get(CLEANUP).json())
    assert len(batch["threads"]) == 37
    assert client.post(CLEANUP, json=batch).json() == {"deleted": [p["id"] for p in oldest + middle + newest]}
    assert client.get(CLEANUP).json() == {"threads": []}
    assert client.get(f"{URL}/entries").json()["entries"] == []


def test_select_all_has_no_500_thread_cutoff(client: TestClient, owner: str) -> None:
    with db.session(Work.from_request(owner, "user")) as conn:
        store.lock(conn, owner)
        conn.execute(
            """INSERT INTO chatroom.chat_entry
                   (owner, id, root_id, request_id, seq, repo_id, repo_name, account_id, visibility, kind, text, seat)
               SELECT %s, id, id, id, n, 'github:12', 'kiteyard/tickets', '1', 'private', 'message', 'Receipt', 1
                 FROM (SELECT n, lpad(n::text, 32, '0') AS id FROM generate_series(1, 501) n) posts""",
            (owner,),
        )
        conn.execute("UPDATE chatroom.chat_room SET revision = 501 WHERE owner = %s", (owner,))
    batch = _select_all(client.get(CLEANUP).json())
    assert len(client.post(CLEANUP, json=batch).json()["deleted"]) == 501
    assert client.get(CLEANUP).json() == {"threads": []}


@pytest.mark.parametrize("state", ["queued", "claimed"])
def test_cleanup_cancels_a_pending_reply(client: TestClient, owner: str, state: str) -> None:
    with db.session(Work.from_request(owner, "user")) as conn:
        root = _post(conn, owner, seat=2)
        turn = _turn(conn, owner, root, state=state)
    assert client.post(CLEANUP, json=_select_all(client.get(CLEANUP).json())).json() == {"deleted": [root["id"]]}
    with db.session(Work.from_request(owner, "user")) as conn:
        assert not conn.execute("SELECT 1 FROM chatroom.chat_turn WHERE id = %s", (turn,)).fetchone()


def test_a_draft_started_after_preview_cancels_deletion_even_without_a_new_post(client: TestClient, owner: str) -> None:
    with db.session(Work.from_request(owner, "user")) as conn:
        root = _post(conn, owner, seat=2)
        reply = _post(conn, owner, parent_id=root["id"], seat=1)
    assert client.get(CLEANUP).json()["threads"][0]["seen"] == reply["seq"]
    with db.session(Work.from_request(owner, "user")) as conn:
        store.lock(conn, owner)
        drafts.begin(conn, owner, reply["id"], "draft", "")
    assert client.post(CLEANUP, json={"confirm": True, "threads": [_choice(reply)]}).status_code == 409
    assert client.get(f"{URL}/entries").json()["entries"] == [reply]
    preview = client.get(CLEANUP).json()
    assert preview["threads"][0]["draft"]
    assert client.post(CLEANUP, json=_select_all(preview)).json() == {"deleted": [root["id"]]}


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


@pytest.mark.parametrize("seat", [1, None])
def test_a_post_still_rejects_an_ordinary_delete(owner: str, seat: int | None) -> None:
    with db.session(Work.from_request(owner, "user")) as conn:
        entry = _post(conn, owner, seat=seat)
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
