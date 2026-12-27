"""Chatroom's private log, including requests that overlap or arrive a second time."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from psycopg import Connection, errors as pg_errors, sql

from meta_harness import call_provenance, db, errors, inbound, migrations, outbound, row_rules
from meta_harness.chatroom import drafts, store
from meta_harness.planner import muxxy_devs
from meta_harness.work import Work

pytestmark = pytest.mark.db
TICKETS = {"repo_id": "github:12", "repo_name": "kiteyard/tickets", "account_id": "1", "visibility": "private"}
PARCELS = {"repo_id": "github:23", "repo_name": "kiteyard/parcels", "account_id": "1", "visibility": "public"}


@pytest.fixture
def owner(conn: Connection) -> str:
    migrations.apply(conn)
    return f"nell-{uuid4().hex}@example.com"


@pytest.fixture
def room(owner: str) -> Iterator[Connection]:
    with db.session(Work.from_request(owner, "user")) as conn:
        yield conn


def _post(conn: Connection, owner: str, kind: str = "message", **fields: object) -> dict:
    post = {**TICKETS, "request_id": uuid4().hex, "kind": kind, "text": outbound.trusted("Was it printed twice?")}
    if kind == "insight":
        post.update(evidence=outbound.trusted("Reconnect test"), why=outbound.trusted("One order got two tickets."))
    if kind == "proposal":
        post.update(alternative=outbound.trusted("Keep retrying."), why=outbound.trusted("Avoid duplicate tickets."))
    return store.append(conn, owner, {**post, **fields})


def _decide(
    conn: Connection,
    owner: str,
    proposal: dict,
    seen: int,
    verdict: str = "accept",
    why: str = "The receipt may be lost.",
    request_id: str | None = None,
) -> dict:
    return store.decide(
        conn,
        owner,
        proposal["id"],
        verdict,
        outbound.trusted("Ask the clerk."),
        outbound.trusted(why),
        seen,
        request_id or uuid4().hex,
    )


def _agents(conn: Connection, owner: str) -> None:
    store.lock(conn, owner)
    conn.execute("UPDATE chatroom.chat_room SET enabled = true WHERE owner = %s", (owner,))
    for seat, (name, voice) in enumerate(
        (("Pip", "Enthusiast"), ("Flint", "Skeptic"), ("Snip", "Minimalist"), ("Quill", "Historian")), 1
    ):
        conn.execute(
            "INSERT INTO chatroom.chat_seat (owner, seat, name, voice) VALUES (%s, %s, %s, %s)",
            (owner, seat, name, voice),
        )


def _turn(conn: Connection, owner: str, parent: dict, kind: str = "auto", state: str = "queued") -> str:
    turn = uuid4().hex
    conn.execute(
        "INSERT INTO chatroom.chat_turn (owner, id, trigger_key, generation, root_id, parent_id, kind, state) "
        "VALUES (%s, %s, %s, 0, %s, %s, %s, %s)",
        (owner, turn, turn, parent["root_id"], parent["id"], kind, state),
    )
    return turn


def _states(conn: Connection, owner: str) -> dict:
    return dict(conn.execute("SELECT id, state FROM chatroom.chat_turn WHERE owner = %s", (owner,)))


def _compare(conn: Connection, owner: str) -> tuple[dict, dict, dict]:
    a = _post(conn, owner, "insight")
    b = _post(conn, owner, "insight", **PARCELS)
    return a, b, store.compare(conn, owner, a["id"], b["id"], "pair")


def _run(room: Connection, owner: str) -> None:
    room.execute(
        "INSERT INTO chatroom.chat_run (owner, start_event_id, run_id, task_id, repo_id, account_id, visibility, role, "
        "generation, started_at) VALUES (%s, 'start', 'run', 'task', 'github:12', '1', 'private', 'worker', 0, now())",
        (owner,),
    )


def test_every_room_table_is_private_even_on_a_wide_read(conn: Connection, room: Connection, owner: str) -> None:
    assert migrations.apply(conn) == []
    tables = {
        name
        for (name,) in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'chatroom' AND tablename <> 'schema_migrations'"
        )
    }
    assert {f"chatroom.{name}" for name in tables} <= set(row_rules.BY_OWNER)
    _agents(room, owner)
    first, _, pair = _compare(room, owner)
    _turn(room, owner, pair)
    proposal = _post(room, owner, "proposal", parent_id=first["id"])
    _run(room, owner)
    room.execute("INSERT INTO chatroom.chat_note (owner, start_event_id, text) VALUES (%s, 'start', 'note')", (owner,))
    drafts.begin(room, owner, proposal["id"], "ask", "Keep it to paper tickets.")
    room.commit()
    for role in ("user", "admin"):
        other = f"{role}-{uuid4().hex}@example.com"
        with db.session(Work.from_request(other, role, reading=True)) as stranger:
            for table in tables:
                read = sql.SQL("SELECT owner FROM chatroom.{}").format(sql.Identifier(table))
                assert room.execute(read).fetchall()
                assert not stranger.execute(read).fetchall()
            page = store.entries(stranger, other, words="tickets", through=0)
            assert page["entries"] == [] and page["newer_count"] == page["revision"] == 0
            assert store.overview(stranger, other) == {"revision": 0, "repos": []}
            with pytest.raises(inbound.NotAllowed):
                store.overview(stranger, owner)
            with pytest.raises(inbound.NotAllowed):
                _post(stranger, owner)
            with pytest.raises(inbound.Missing):
                _post(stranger, other, parent_id=first["id"])
            with pytest.raises(inbound.Missing):
                store.scope(stranger, other, first["id"])
            with pytest.raises(inbound.Missing):
                _decide(stranger, other, proposal, proposal["seq"])
            with pytest.raises(inbound.Missing):
                store.compare(stranger, other, first["id"], pair["id"], "pair")


@pytest.mark.parametrize("who", ["", "system", "planner"])
def test_nobody_and_service_work_have_no_room(owner: str, who: str) -> None:
    with db.session(Work.as_user(who)) as conn:
        with pytest.raises(inbound.NotAllowed):
            store.lock(conn, who)
        with pytest.raises(inbound.NotAllowed):
            store.entries(conn, owner)


def test_overview_does_not_create_a_room_or_require_an_entry(room: Connection, owner: str) -> None:
    assert store.overview(room, owner) == {"revision": 0, "repos": []}
    assert not room.execute("SELECT 1 FROM chatroom.chat_room WHERE owner = %s", (owner,)).fetchone()
    store.lock(room, owner)
    store.bump(room, owner)
    assert store.overview(room, owner) == {"revision": 1, "repos": []}


def test_overview_keeps_the_latest_spelling_for_each_historical_repo_id(room: Connection, owner: str) -> None:
    first, second, pair = _compare(room, owner)
    _post(room, owner, parent_id=first["id"], repo_name="kiteyard/Printing")
    _post(room, owner, repo_id="github:34")
    store.stop(room, owner, pair["id"])
    assert store.overview(room, owner) == {
        "revision": 6,
        "repos": [
            {"repo_id": second["repo_id"], "repo_name": second["repo_name"]},
            {"repo_id": first["repo_id"], "repo_name": "kiteyard/Printing"},
            {"repo_id": "github:34", "repo_name": first["repo_name"]},
        ],
    }


def test_a_failed_invitation_rolls_back_the_post_and_revision(room: Connection, owner: str) -> None:
    assert store.lock(room, owner)["enabled"] is False
    with pytest.raises(RuntimeError), room.transaction():
        question = _post(room, owner)
        _turn(room, owner, question)
        raise RuntimeError("invitation failed")
    assert not _states(room, owner)
    assert store.entries(room, owner)["revision"] == 0
    assert _post(room, owner)["seq"] == 1


def test_note_attribution_requires_the_exact_attempt_and_keeps_internal_ids_private(
    room: Connection, owner: str
) -> None:
    _agents(room, owner)
    _run(room, owner)
    source = {"role": "worker", "task_id": "task", "run_id": "run", "files": ["print.py"], "event_ids": ["hidden"]}
    note = {"source": source, "start_event_id": "start", "seat": 2, "note_type": "discovery"}
    entry = _post(room, owner, "insight", **note)
    assert (entry["source_role"], entry["task_id"], entry["seat"]) == ("worker", "task", 2)
    assert entry["source"] == {"files": ["print.py"], "run_id": "run"}
    assert "start_event_id" not in entry and entry["provenance"] is None
    for change in (
        {"source": {**source, "role": "reviewer"}},
        {"source": {**source, "task_id": "different"}},
        {"start_event_id": "other"},
        {"visibility": "public"},
        PARCELS,
    ):
        with pytest.raises(errors.NotNow):
            _post(room, owner, "insight", **{**note, **change})
    room.execute("UPDATE chatroom.chat_room SET generation = generation + 1 WHERE owner = %s", (owner,))
    with pytest.raises(errors.NotNow):
        _post(room, owner, "insight", **note)


def test_a_post_serves_the_call_that_wrote_it_and_the_runs_call_and_nothing_more_of_its_source(
    room: Connection, owner: str
) -> None:
    def call(n: int) -> dict:
        return {
            "model_version": f"claude-haiku-4-5-2025100{n}",
            "served_by": "claude:claude-haiku-4-5",
            "at": "2026-12-26T15:04:05Z",
            "request_id": str(n) * 32,
            "response_id": f"msg_{n}",
            "prompt": "Private prompt",
        }

    _agents(room, owner)
    _run(room, owner)
    run = {"role": "worker", "task_id": "task", "run_id": "run", "files": [], "event_ids": ["hidden"]}
    note = {"start_event_id": "start", "seat": 2, "note_type": "discovery"}
    entry = _post(room, owner, "insight", source={**run, "call": call(1), "made_by": call(2)}, **note)
    assert entry["provenance"] == call_provenance.shown(call(2))
    assert entry["source"] == {"files": [], "run_id": "run", "provenance": call_provenance.shown(call(1))}
    # A reply cites posts and no run. It still names the call that wrote it.
    reply = _post(room, owner, parent_id=entry["id"], seat=3, source={"entries": [entry["id"]], "made_by": call(3)})
    assert reply["provenance"] == call_provenance.shown(call(3)) and "source" not in reply
    served = str([entry, reply])
    assert not [word for word in ("msg_", "Private prompt", "hidden", "made_by") if word in served]


async def test_only_the_redacted_text_is_stored_and_searchable(room: Connection, owner: str) -> None:
    token = "ghp_" + "m" * 36
    context = outbound.Context(outbound.OWN, outbound.COMMENT, outbound.PERSON, redact=True)
    checked = await outbound.prepare(f"Look at {token}", context)
    entry = _post(room, owner, text=checked)
    assert entry["text"] == "Look at [redacted]"
    assert store.entries(room, owner, words="redacted")["entries"] == [entry]
    assert not store.entries(room, owner, words=token)["entries"]
    checked.report[0].error = "failed"
    with pytest.raises(errors.Fault):
        _post(room, owner, text=checked)
    assert store.lock(room, owner)["revision"] == 1


def test_only_checked_fields_can_be_saved_and_retries_use_the_checked_values(room: Connection, owner: str) -> None:
    for key in store.LIMITS:
        with pytest.raises(TypeError, match="outbound"):
            _post(room, owner, **{key: "unchecked"})
        with pytest.raises(errors.YoursToFix, match="characters"):
            _post(room, owner, **{key: outbound.trusted("x" * (store.LIMITS[key] + 1))})
    entry = _post(room, owner, request_id="key")
    assert _post(room, owner, request_id="key") == entry
    assert store.lock(room, owner)["revision"] == entry["seq"]
    for change in ({"text": outbound.trusted("Private words")}, {"ask": 1}, {"category": "Testing"}, PARCELS):
        with pytest.raises(errors.NotNow, match="already exists") as refused:
            _post(room, owner, request_id="key", **change)
        assert "Private words" not in str(refused.value)
    assert store.scope(room, owner, entry["id"]) == TICKETS
    assert not {"account_id", "owner", "request_id", "visibility", "start_event_id"} & entry.keys()


@pytest.mark.parametrize(
    ("kind", "change"),
    [
        ("decision", {}),
        ("message", {"category": "Other"}),
        ("message", {"text": outbound.trusted(" ")}),
        ("message", {"ask": 1}),
        ("insight", {"evidence": None}),
        ("insight", {"why": None}),
        ("proposal", {"alternative": None}),
        ("proposal", {"why": None}),
        ("proposal", {"ask": 1}),
    ],
)
def test_a_post_must_have_its_own_required_fields(room: Connection, owner: str, kind: str, change: dict) -> None:
    with pytest.raises(errors.YoursToFix):
        _post(room, owner, kind, **change)
    assert not store.entries(room, owner)["entries"]


def test_replies_keep_their_repo_and_labels_even_after_a_rename(room: Connection, owner: str) -> None:
    root = _post(room, owner, subject=outbound.trusted("Two tickets"), category="Reliability")
    for change in (
        {"category": "Reliability"},
        {"subject": outbound.trusted("New")},
        {"topic": outbound.trusted("New")},
        {"visibility": "public"},
        {"account_id": "2"},
        {"repo_id": "github:987"},
    ):
        with pytest.raises(errors.YoursToFix):
            _post(room, owner, parent_id=root["id"], **change)
    reply = _post(room, owner, parent_id=root["id"], repo_name="kiteyard/printing")
    assert (reply["subject"], reply["category"], reply["topic"]) == ("Two tickets", "Reliability", None)
    assert store.get(room, owner, root["id"])["repo_name"] == TICKETS["repo_name"]
    assert store.entries(room, owner, repo_id="github:987")["entries"] == []
    assert store.entries(room, owner, repo_id=root["repo_id"])["entries"] == [reply]


def test_a_decision_needs_the_last_objection_but_no_activity_in_another_thread(room: Connection, owner: str) -> None:
    proposal = _post(room, owner, "proposal")
    assert proposal["state"] == "open" and proposal["verdict_choices"] == ["accept", "decline"]
    objection = _post(room, owner, parent_id=proposal["id"])
    with pytest.raises(errors.NotNow, match="latest replies"):
        _decide(room, owner, proposal, proposal["seq"])
    _post(room, owner)
    result = _decide(room, owner, proposal, objection["seq"], request_id="rule")
    ruling = result["decision"]
    assert ruling["state"] == "accepted" and ruling["seat"] is None
    assert ruling["proposal_id"] == ruling["parent_id"] == proposal["id"]
    [settled] = result["affected"]
    assert settled == {**proposal, "state": "settled", "verdict_choices": []}
    correction = _post(room, owner, parent_id=ruling["id"])
    assert correction["root_id"] == proposal["id"]
    assert _decide(room, owner, proposal, objection["seq"], request_id="rule") == result
    with pytest.raises(errors.NotNow, match="already exists"):
        _decide(room, owner, proposal, objection["seq"], verdict="decline", request_id="rule")
    with pytest.raises(errors.NotNow, match="latest replies"):
        _decide(room, owner, proposal, correction["seq"], verdict="decline")
    for statement in ("UPDATE chatroom.chat_entry SET text = 'edited'", "DELETE FROM chatroom.chat_entry"):
        with pytest.raises(pg_errors.CheckViolation), room.transaction():
            room.execute(statement + " WHERE owner = %s AND id = %s", (owner, proposal["id"]))
    assert store.get(room, owner, proposal["id"]) == settled


def test_a_decision_starts_from_any_post_but_a_decision_and_only_an_open_proposal_can_be_declined(
    room: Connection, owner: str
) -> None:
    insight = _post(room, owner, "insight")
    with pytest.raises(errors.YoursToFix, match="Choose a proposal"):
        _decide(room, owner, insight, insight["seq"], verdict="decline")
    made = _decide(room, owner, insight, insight["seq"])
    ruling = made["decision"]
    assert (ruling["parent_id"], ruling["proposal_id"], ruling["state"]) == (insight["id"], None, "accepted")
    assert made["affected"] == [], "the post it came from stays as it was"
    with pytest.raises(errors.YoursToFix, match="a decision already"):
        _decide(room, owner, ruling, ruling["seq"])

    proposal = _post(room, owner, "proposal")
    settled = _decide(room, owner, proposal, proposal["seq"])["decision"]
    declined = _post(room, owner, "proposal")
    ended = _decide(room, owner, declined, declined["seq"], verdict="decline")["decision"]
    with pytest.raises(errors.YoursToFix, match="Choose an accepted decision"):
        store.links(room, owner, ended["id"], "accept", None, again=True)
    again = _decide(room, owner, proposal, settled["seq"])["decision"]
    assert (settled["proposal_id"], again["proposal_id"]) == (proposal["id"], None), "a proposal is settled once"
    assert again["parent_id"] == proposal["id"]


@pytest.mark.overlapping
def test_two_tabs_can_only_save_one_ruling(room: Connection, owner: str) -> None:
    proposal = _post(room, owner, "proposal")
    room.commit()
    opened = Barrier(2)

    def save(verdict: str) -> str:
        with db.session(Work.as_user(owner)) as tab:
            seen = store.entries(tab, owner, thread_of=proposal["id"])["thread_seq"]
            opened.wait(timeout=10)
            try:
                _decide(tab, owner, proposal, seen, verdict)
                return "saved"
            except errors.NotNow:
                return "conflict"

    with ThreadPoolExecutor(max_workers=2) as tabs:
        assert sorted(tabs.map(save, ["accept", "decline"])) == ["conflict", "saved"]
    page = store.entries(room, owner, view="log")
    assert [e["kind"] for e in page["entries"]] == ["decision", "proposal"]
    assert page["revision"] == 2


def test_only_automatic_turns_below_the_settled_proposal_stop(room: Connection, owner: str) -> None:
    first = _post(room, owner, "proposal")
    branch = _post(room, owner, parent_id=first["id"])
    nested = _post(room, owner, "proposal", parent_id=branch["id"])
    newest = _post(room, owner, parent_id=nested["id"])
    expected = {
        _turn(room, owner, first): "skipped",
        _turn(room, owner, branch, state="claimed"): "skipped",
        _turn(room, owner, branch, kind="direct"): "queued",
        _turn(room, owner, newest, state="claimed"): "claimed",
        _turn(room, owner, first, state="done"): "done",
    }
    _decide(room, owner, first, newest["seq"])
    assert _states(room, owner) == expected
    assert store.get(room, owner, nested["id"]) == nested


def test_only_a_current_acceptance_can_be_replaced_and_the_whole_chain_survives(room: Connection, owner: str) -> None:
    proposal = _post(room, owner, "proposal")
    first = _decide(room, owner, proposal, proposal["seq"])["decision"]

    def change(target: dict) -> dict:
        return _post(room, owner, "proposal", parent_id=target["id"], replaces_id=target["id"])

    declined = change(first)
    no = _decide(room, owner, declined, declined["seq"], "decline", "A restart would lose the queue.")["decision"]
    assert no["state"] == "declined" and no["replaces_id"] is None
    assert store.get(room, owner, first["id"]) == first
    with pytest.raises(errors.YoursToFix, match="accepted decision"):
        change(no)
    one, other = change(first), change(first)
    answer = _decide(room, owner, one, other["seq"], why="A stable reference prevents retries.")
    second = answer["decision"]
    assert {e["id"] for e in answer["affected"]} == {first["id"], one["id"], other["id"]}
    assert second["replaces_id"] == first["id"]
    assert store.get(room, owner, first["id"]) == {**first, "replaced_by": second["id"]}
    assert store.get(room, owner, other["id"]) == {**other, "verdict_choices": ["decline"]}
    with pytest.raises(errors.NotNow, match="newer decision"):
        _decide(room, owner, other, second["seq"])
    with pytest.raises(errors.NotNow, match="newer decision"):
        change(first)
    _decide(room, owner, other, second["seq"], "decline", "The printer cannot remember.")
    next_choice = change(second)
    third = _decide(room, owner, next_choice, next_choice["seq"])["decision"]
    assert store.get(room, owner, second["id"]) == {**second, "replaced_by": third["id"]}
    assert store.entries(room, owner, view="log", words="restart")["entries"] == [no]
    assert store.entries(room, owner, view="log", words="reference")["entries"][0]["id"] == second["id"]


def test_an_owner_can_settle_an_agents_proposal_with_agents_off(room: Connection, owner: str) -> None:
    _agents(room, owner)
    proposal = _post(room, owner, "proposal", seat=1)
    room.execute("UPDATE chatroom.chat_room SET enabled = false WHERE owner = %s", (owner,))
    generated = outbound.trusted("I accept.")
    generated.context = outbound.Context(outbound.OWN, outbound.COMMENT, outbound.GENERATED, redact=True)
    with pytest.raises(inbound.NotAllowed):
        store.decide(room, owner, proposal["id"], "accept", generated, outbound.trusted("Yes."), proposal["seq"], "bot")
    result = _decide(room, owner, proposal, proposal["seq"])
    assert result["decision"]["seat"] is None
    assert result["affected"][0]["seat"] == 1


def test_labels_and_log_search_match_all_whole_words_on_one_post(room: Connection, owner: str) -> None:
    labels = {"subject": outbound.trusted("Two tickets"), "category": "Reliability", "topic": outbound.trusted("Retry")}
    root = _post(room, owner, text=outbound.trusted("Only the root says printer."), **labels)
    fact = _post(room, owner, "insight", parent_id=root["id"])
    proposal = _post(room, owner, "proposal", parent_id=fact["id"])
    ruling = _decide(room, owner, proposal, proposal["seq"])["decision"]
    other = _post(room, owner, "insight", **labels, **PARCELS)
    _post(room, owner, "insight", category="Testing")
    args = {"view": "log", "category": "Reliability", "words": "RETRY two"}
    assert [e["id"] for e in store.entries(room, owner, **args)["entries"]] == [
        other["id"],
        ruling["id"],
        proposal["id"],
        fact["id"],
    ]
    assert store.entries(room, owner, **args, repo_id=root["repo_id"], kind="decision")["entries"] == [ruling]
    assert store.entries(room, owner, view="log", words="printer")["entries"] == []
    assert store.entries(room, owner, words="retry printed Reconnect order", repo_id=root["repo_id"])["entries"] == [
        fact
    ]
    assert store.entries(room, owner, words="retry TICKETS duplicate retrying")["entries"][0]["id"] == proposal["id"]
    assert store.entries(room, owner, words="Ticket")["entries"] == []
    assert store.entries(room, owner, words="receipt reconnect")["entries"] == []
    with pytest.raises(errors.YoursToFix, match="category"):
        store.entries(room, owner, category="Unknown")


def test_page_the_latest_match_per_thread_not_the_latest_30_posts(room: Connection, owner: str) -> None:
    roots = [_post(room, owner, "insight") for _ in range(32)]
    last = _post(room, owner, "insight", parent_id=roots[0]["id"])
    _post(room, owner, parent_id=roots[0]["id"])
    page = store.entries(room, owner, kind="insight")
    assert page["entries"] == [last, *roots[-1:2:-1]]
    assert page["through"] == last["seq"]
    _post(room, owner, "insight", parent_id=roots[1]["id"])
    _post(room, owner, "insight", parent_id=roots[1]["id"])
    older = store.entries(room, owner, kind="insight", through=page["through"], before=page["before"])
    assert older["entries"] == roots[2:0:-1] and older["before"] is None
    assert older["newer_count"] == 2
    log = store.entries(room, owner, view="log", through=page["through"])
    assert log["entries"] == page["entries"]
    assert (
        store.entries(room, owner, view="log", through=log["through"], before=log["before"])["entries"] == roots[2::-1]
    )


def test_a_pinned_thread_keeps_its_page_and_counts_a_burst(room: Connection, owner: str) -> None:
    proposal = _post(room, owner, "proposal", text=outbound.trusted("Keep the receipt.\nIt helps with returns."))
    replies = [_post(room, owner, parent_id=proposal["id"]) for _ in range(31)]
    top = store.entries(room, owner, thread_of=proposal["id"])
    assert top["entries"] == replies[1:] and top["proposal"] == proposal
    assert top["entries"][0]["opening_line"] == "Keep the receipt."
    [latest] = store.entries(room, owner)["entries"]
    assert latest["opening_line"] == "Keep the receipt." and latest["text"] == replies[-1]["text"]
    for _ in range(45):
        newest = _post(room, owner, parent_id=replies[0]["id"])
    _post(room, owner)
    pinned = store.entries(
        room,
        owner,
        view="log",
        thread_of=replies[0]["id"],
        through=top["through"],
        kind="decision",
        category="Reliability",
        repo_id=PARCELS["repo_id"],
        words="unrelated",
    )
    assert pinned["entries"] == top["entries"] and pinned["before"] == top["before"]
    assert pinned["newer_count"] == 45 and pinned["thread_seq"] == newest["seq"]
    older = store.entries(room, owner, thread_of=proposal["id"], through=top["through"], before=top["before"])
    assert older["entries"] == [proposal, replies[0]]
    assert older["thread_seq"] == newest["seq"] and older["before"] is None


def test_comparisons_reject_ineligible_sources_and_reused_requests(
    room: Connection, owner: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b, root = _compare(room, owner)
    mixed = _post(room, owner, "insight", parent_id=root["id"])
    for entry in (mixed, root, _post(room, owner, "insight", **PARCELS), _post(room, owner, "proposal")):
        with pytest.raises(errors.YoursToFix):
            store.compare(room, owner, entry["id"], b["id"], "different")
    with pytest.raises(errors.NotNow, match="already exists"):
        store.compare(room, owner, b["id"], a["id"], "pair")
    with pytest.raises(errors.NotNow, match="already exists"):
        _post(room, owner, request_id="pair", text=outbound.trusted(root["text"]))
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: TICKETS["repo_name"])
    monkeypatch.setattr(muxxy_devs, "bound", lambda owner, conn: True)
    with pytest.raises(errors.YoursToFix, match="own repo"):
        store.compare(room, owner, a["id"], b["id"], "different")


def test_comparison_scope_survives_a_stop_without_leaking_into_other_threads(room: Connection, owner: str) -> None:
    _agents(room, owner)
    a, b, root = _compare(room, owner)
    grant = root["pair"]
    assert root["root_id"] == root["id"] and root["parent_id"] is None
    assert grant == {
        "first_id": a["id"],
        "second_id": b["id"],
        "second_repo_id": b["repo_id"],
        "second_repo_name": b["repo_name"],
        "stopped_at": None,
    }
    reply = _post(room, owner, parent_id=root["id"], seat=2, source={"entries": [a["id"], b["id"]]})
    proposal = _post(room, owner, "proposal", parent_id=reply["id"])
    ruling = _decide(room, owner, proposal, proposal["seq"])["decision"]
    for repo in (a, b):
        assert store.entries(room, owner, repo_id=repo["repo_id"], kind="decision")["entries"] == [ruling]
    assert ruling["pair"] == grant
    with pytest.raises(errors.YoursToFix, match="in this thread"):
        _post(room, owner, "proposal", parent_id=a["id"], replaces_id=ruling["id"])
    unrelated = _post(room, owner, "insight")
    for parent, cited in ((root, unrelated), (unrelated, reply), (a, b)):
        with pytest.raises(errors.YoursToFix, match="source"):
            _post(room, owner, parent_id=parent["id"], seat=1, source={"entries": [cited["id"]]})
    turns = {
        _turn(room, owner, root): "skipped",
        _turn(room, owner, reply, kind="direct", state="claimed"): "skipped",
        _turn(room, owner, unrelated): "queued",
    }
    stopped = store.stop(room, owner, root["id"])
    assert stopped["pair"]["stopped_at"]
    assert _states(room, owner) == turns
    assert store.stop(room, owner, root["id"]) == stopped
    assert store.compare(room, owner, a["id"], b["id"], "pair") == stopped
    assert store.lock(room, owner)["revision"] == unrelated["seq"] + 1
    assert store.get(room, owner, ruling["id"])["pair"] == stopped["pair"]
    with pytest.raises(errors.NotNow, match="no longer read"):
        _post(room, owner, parent_id=reply["id"], seat=3)
    assert _post(room, owner, parent_id=ruling["id"])["pair"] == stopped["pair"]
