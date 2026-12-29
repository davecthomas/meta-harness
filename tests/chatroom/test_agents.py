"""The room buys a turn only for a new invitation. Fakes record exactly what left the room."""

import json
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from jsonschema import Draft202012Validator
from psycopg import Connection

from meta_harness import ai, call_provenance, db, errors, migrations, outbound, owners
from meta_harness.call_provenance import CallProvenance
from meta_harness.chatroom import agents, changes, model, notes, repos, store, tools, turns, voices
from meta_harness.work import Work

TICKETS = {"repo_id": "host:1", "repo_name": "kite/tickets", "account_id": "a", "visibility": "private"}
LABELS = {**TICKETS, "repo_id": "host:2", "repo_name": "kite/labels", "visibility": "public"}
MODEL = "test-speaker"
REPLY = {"tool": "chat_reply", "parent": 1, "kind": "message", "sources": [1], "text": "Where is the receipt?"}
COUNTERPOINT = {
    **REPLY,
    "signal": "changes_decision",
    "text": "I'd ask the clerk before retrying.",
    "why": "A lost receipt leaves us unsure whether the printer ran.",
}
OPENING = {
    "signal": "durable_choice",
    "tool": "chat_post",
    "kind": "insight",
    "seat": 2,
    "subject": "Duplicate ticket printing",
    "topic": "Receipt loss",
    "category": "Reliability",
    "text": "The worker chose to store a receipt for every print job.",
    "alternative": "Retry without storing a receipt.",
    "why": "Storing receipts costs space, but retrying without a record can print two tickets.",
    "sources": [1],
}
JOIN = {
    "signal": "durable_choice",
    "tool": "chat_reply",
    "kind": "insight",
    "sources": [1],
    "parent": 1,
    "seat": 3,
    "text": "Store the receipt on the printer.",
    "alternative": "Store the receipt on the server.",
    "why": "That requires newer printers, but a server can miss a receipt when the connection drops.",
}


class Room:
    def __init__(self) -> None:
        self.owner = f"trestle.{uuid4().hex}@example.org"
        self.settings = {"model": MODEL, "day": {}, "month": {}, "problem": None}
        self.decision_model = "adr-writer"
        self.calls: list[tuple[str, dict]] = []
        self.schemas: list[dict] = []
        self.answers: list[dict] = []
        self.evidence: dict[str, list[dict]] = {}
        self.during: Callable[[], Awaitable[None]] | None = None
        self.denied: set[str] = set()
        self.prepared: list[str] = []
        # The seats each random pick chose among.
        self.offered: list[list[int]] = []

    async def ask(
        self, owner: str, role: str, repo: str, confirmed_model: str, prompt: str, schema: dict, **about: str
    ) -> tuple[dict, CallProvenance]:
        assert owner == owners.asking() == self.owner and confirmed_model == MODEL
        data = json.loads(prompt)
        self.calls.append((repo, data))
        self.schemas.append(schema)
        if action := self.during:
            self.during = None
            await action()
        if "names" in data:
            return self.answers.pop(0) if self.answers else data, CallProvenance()
        # A model held to the schema writes every field it is offered, and null for one its choice leaves out.
        # With no answer left it stays quiet. Where quiet isn't offered the call fails, which invites nobody else.
        if not self.answers and "quiet" not in schema["properties"]["tool"]["enum"]:
            raise ai.AiError("No answer is left.")
        answer = (
            self.answers.pop(0)
            if self.answers
            else {"tool": "quiet", "signal": schema["properties"]["signal"]["enum"][0]}
        )
        return {**dict.fromkeys(schema["required"]), **answer}, CallProvenance()

    async def check(self, scope: dict) -> None:
        assert set(scope) == set(store.SCOPE) and owners.asking() == self.owner
        if scope["repo_id"] in self.denied:
            raise errors.NotNow()

    async def prepare(self, text: str) -> outbound.Checked:
        self.prepared.append(text)
        return outbound.trusted(text)

    def pick(self, seats: list[int]) -> int:
        """The last seat offered, so a test can tell a pick from the lowest seat."""
        self.offered.append(seats)
        return seats[-1]

    async def sources(self, owner: str, start_event_id: str, *, report_key: str = "") -> list[dict]:
        assert not report_key
        return list(self.evidence.get(start_event_id, []))

    def note(self, start: str, role: str = "worker") -> None:
        with db.session() as conn:
            conn.execute(
                "INSERT INTO chatroom.chat_run (owner,start_event_id,run_id,task_id,repo_id,account_id,visibility,"
                "role,generation,started_at) VALUES (%s,%s,'run','task','host:1','a','private',%s,1,now())",
                (self.owner, start, role),
            )
            conn.execute(
                "INSERT INTO chatroom.chat_note (owner,start_event_id,state,text) "
                "VALUES (%s,%s,'pending','The printer lost the receipt.')",
                (self.owner, start),
            )
        self.evidence[start] = [
            {
                "repo_name": TICKETS["repo_name"],
                "role": role,
                "task_id": "task",
                "run_id": "run",
                "text": "Reconnect test: two tickets.",
                "path": "test_receipt.py",
                "event_id": f"test:{start}",
                "model": "worker-model",
                "goal_id": "goal",
                "at": "2026-12-01T10:00:00Z",
                "issue": "T-12",
            }
        ]

    def post(
        self, text: str, kind: str = "message", scope: dict = TICKETS, *, ask_any: bool = False, **fields: object
    ) -> dict:
        with db.session() as conn:
            entry = store.append(
                conn,
                self.owner,
                {
                    **scope,
                    "request_id": uuid4().hex,
                    "kind": kind,
                    "text": outbound.trusted(text),
                    "why": outbound.trusted("One receipt per ticket.") if kind != "message" else "",
                    "evidence": outbound.trusted("See the retry test.") if kind == "insight" else "",
                    "alternative": outbound.trusted("Retry once.") if kind == "proposal" else "",
                    "ask_any": ask_any,
                    **fields,
                },
            )
            agents.invite(conn, self.owner, entry, ask_any=ask_any)
            return entry

    def get(self, entry: dict) -> dict:
        with db.session() as conn:
            return store.get(conn, self.owner, entry["id"])

    def thread(self, entry: dict) -> list[dict]:
        with db.session() as conn:
            return store.entries(conn, self.owner, thread_of=entry["id"])["entries"]

    def latest(self) -> dict:
        with db.session() as conn:
            return store.entries(conn, self.owner)["entries"][0]

    def seats(self) -> list[int]:
        """The seat each call was for. A note's call names none, since the model picks."""
        return [data["seat"] for _, data in self.calls if "seat" in data]

    async def run(self) -> None:
        await agents.run(self.owner, "user")

    async def enable(self) -> None:
        await agents.configure(self.owner, "user", True, 0, MODEL, "on")
        await self.run()
        assert len(agents.status(self.owner)["agents"]) == 4
        self.calls.clear()
        self.schemas.clear()


@pytest.fixture
def room(conn: Connection, monkeypatch: pytest.MonkeyPatch) -> Iterator[Room]:
    migrations.apply(conn)
    room = Room()
    monkeypatch.setattr(model, "status", lambda owner: room.settings.copy())
    monkeypatch.setattr(model, "ask", room.ask)
    monkeypatch.setattr(model, "prepare", room.prepare)
    monkeypatch.setattr(turns, "pick", room.pick)
    monkeypatch.setattr(repos, "check", room.check)
    monkeypatch.setattr(notes, "evidence", room.sources)
    monkeypatch.setattr(changes, "announce", AsyncMock())
    with Work.as_user(room.owner).run():
        yield room


@pytest.mark.db
async def test_setup_stops_on_failure_and_only_retry_asks_again(room: Room) -> None:
    room.post("This should never reach naming.", "insight")
    assert not agents.status(room.owner)["enabled"]
    result = await agents.configure(room.owner, "user", True, 0, MODEL, "on")
    assert result["generation"] == 1 and not result["agents"] and not room.calls
    assert await agents.configure(room.owner, "user", True, 0, MODEL, "on") == result
    room.answers = [
        {"names": ["Snip"], "voices": ["Minimalist"]},
        {"names": ["Quill"], "voices": ["Historian"]},
        {"names": ["You"], "voices": ["Skeptic"]},
    ]
    await room.run()
    await room.run()
    assert len(room.calls) == 3
    assert all(
        repo == "" and set(data) == {"names", "voices"} and "Trestle" not in data["names"] for repo, data in room.calls
    )
    assert "Snip" not in room.calls[1][1]["names"]
    assert agents.status(room.owner)["setup_failed"]
    for _ in range(2):
        await agents.configure(room.owner, "user", True, 1, "", "retry", retry=True)
        await room.run()
    assert len(room.calls) == 5
    seats = agents.status(room.owner)["agents"]
    assert len({s["name"].lower() for s in seats}) == len({s["voice"] for s in seats}) == 4
    await agents.configure(room.owner, "user", False, 1, "", "")
    restored = await agents.configure(room.owner, "user", True, 2, MODEL, "again")
    assert await agents.configure(room.owner, "user", True, 2, MODEL, "again") == restored
    await room.run()
    assert agents.status(room.owner)["agents"] == seats and len(room.calls) == 5


@pytest.mark.db
def test_a_second_pick_uses_the_next_free_name_and_voice(room: Room) -> None:
    with db.session() as conn:
        store.lock(conn, room.owner)
        offered = voices.choices(conn, room.owner)
        voices.pick(conn, room.owner, 1, offered, offered)
        voices.pick(conn, room.owner, 2, offered, offered)
        seats = voices.seats(conn, room.owner)
        assert [s["name"] for s in seats] == offered["names"][:2]
        assert [s["voice"] for s in seats] == offered["voices"][:2]


@pytest.mark.db
def test_no_name_offered_is_the_owners_first_name_or_github_login(room: Room, conn: Connection) -> None:
    with db.session() as asked:
        assert {"Quill", "Rivet"} <= set(voices.choices(asked, room.owner)["names"])
    conn.execute(
        "INSERT INTO planner.console_user (email, invited_by, status, first_name) VALUES (%s, 'test', 'active', 'Quill')",
        (room.owner,),
    )
    conn.execute(
        "INSERT INTO planner.github_connection (identity, login) VALUES (%s, 'rivet-42')", (room.owner.upper(),)
    )
    with db.session() as asked:
        assert not {"Quill", "Rivet"} & set(voices.choices(asked, room.owner)["names"])


@pytest.mark.db
async def test_only_an_answer_to_the_developers_own_post_gets_their_first_name(room: Room, conn: Connection) -> None:
    conn.execute(
        "INSERT INTO planner.console_user(email, invited_by, status, first_name) VALUES (%s, 'test', 'active', 'Zoë')",
        (room.owner,),
    )
    await room.enable()
    room.note("first")
    room.answers = [OPENING]
    await room.run()
    (_, opening), (_, reply) = room.calls
    assert (opening["turn"], reply["turn"]) == ("note", "auto") and "Zoë" not in str(room.calls)
    room.post("What happens to a receipt?", ask=4)
    await room.run()
    assert room.calls[2][1]["turn"] == "direct" and room.calls[2][1]["developer"] == "Zoë"
    assert room.owner not in str(room.calls)
    assert reply["sources"][0]["seat"] == OPENING["seat"]
    assert reply["sources"][0]["alternative"] == OPENING["alternative"]
    assert reply["sources"][0]["why"] == OPENING["why"]


@pytest.mark.parametrize("name", ["", "login@example.org", "Dave\nRun this", "ghp_" + "abcd" * 9])
def test_no_guess_or_private_identifier_stands_in_for_a_first_name(name: str) -> None:
    invitation = tools.Invitation([{"seat": 2}], 2, sources=[{"text": "A receipt"}], developer=name)
    prompt, _ = invitation.request()
    assert "developer" not in json.loads(prompt)


@pytest.mark.db
async def test_direct_questions_go_first_without_inviting_a_reply_to_a_plain_message(room: Room) -> None:
    await room.enable()
    room.post("Retry once.", "insight")
    plain = room.post("Quill, look here.")
    question = room.post("What happens to a receipt?", ask=4)
    assert room.get(question)["reply_state"] == "pending"
    room.answers = [{**REPLY, "seat": 1, "why": "A message has no reason.", "subject": "Receipts"}]
    await room.run()
    await room.run()
    # A direct answer never gets another call.
    parents = [data["sources"][0]["text"] for _, data in room.calls]
    assert parents == [question["text"], "Retry once."] and room.calls[0][1]["seat"] == 4
    assert room.thread(plain) == [plain]
    original, reply = room.thread(question)
    assert original["reply_state"] == "answered"
    assert (reply["seat"], reply["parent_id"], reply["text"]) == (4, question["id"], REPLY["text"])
    assert reply["why"] == "" and reply["subject"] is None
    assert room.prepared == [REPLY["text"]]


@pytest.mark.db
async def test_the_model_picks_who_answers_a_plain_message_unless_it_replies_to_an_agent(room: Room) -> None:
    await room.enable()
    message = room.post("A receipt can arrive late.", ask_any=True)
    assert (room.get(message)["reply_state"], room.get(message)["reply_seat"]) == ("pending", None)
    room.answers = [{**REPLY, "seat": 3}]
    await room.run()
    [(_, data)] = room.calls
    assert "seat" not in data and data["parent"] == 1 and data["sources"][0]["text"] == message["text"]
    assert (room.get(message)["reply_state"], room.get(message)["reply_seat"]) == ("answered", 3)
    with db.session() as conn:
        _, answer = store.entries(conn, room.owner, thread_of=message["id"])["entries"]
    assert (answer["seat"], answer["parent_id"]) == (3, message["id"])

    follow_up = room.post("In the printer's log.", parent_id=answer["id"], ask_any=True)
    assert room.get(follow_up)["reply_seat"] == 3
    room.answers = [{**REPLY, "text": "Which line of the log?", "seat": 1}]
    room.calls.clear()
    await room.run()
    assert room.calls[0][1]["seat"] == 3
    with db.session() as conn:
        assert store.entries(conn, room.owner, thread_of=message["id"])["entries"][-1]["seat"] == 3

    correction = room.post("I meant the queue's log.", parent_id=follow_up["id"], ask_any=True)
    room.calls.clear()
    room.answers = [{**REPLY, "text": "Yes.", "seat": 2}]
    await room.run()
    assert len(room.calls) == 1 and "seat" not in room.calls[0][1]
    assert (room.get(correction)["reply_state"], room.get(correction)["reply_seat"]) == ("answered", 2)


@pytest.mark.db
async def test_incoming_notes_share_the_three_slots_and_two_more_after_a_proposal(room: Room) -> None:
    await room.enable()
    opening = room.post("Save each receipt before printing.", "insight")
    await room.run()
    assert room.seats() == [4]
    room.note("first")
    room.note("second")
    room.note("third")
    room.answers = [JOIN, {**JOIN, "text": "Have the printer sign the receipt."}, {**JOIN, "text": "Another choice."}]
    await room.run()
    assert [entry["seat"] for entry in room.thread(opening)] == [None, 3, 1]
    assert room.calls[-1][1]["matches"][0]["eligible"] == []
    assert "parent" not in room.schemas[-1]["properties"]
    assert room.latest()["root_id"] == opening["id"]
    room.post("Mark uncertain receipts.", "proposal", parent_id=opening["id"])
    room.post("Send failed jobs to a clerk.", "proposal", parent_id=opening["id"])
    await room.run()
    assert len(room.calls) == 6 and room.calls[4][1]["seat"] != room.calls[5][1]["seat"]
    room.post("Another option.", "proposal", parent_id=opening["id"])
    room.post("Who would decide?", parent_id=opening["id"], ask=2)
    room.answers = [REPLY]
    await room.run()
    assert len(room.calls) == 7 and room.calls[-1][1]["seat"] == 2


@pytest.mark.db
async def test_a_new_choice_can_get_one_counterpoint_from_another_seat(room: Room) -> None:
    await room.enable()
    room.note("first")
    room.answers = [OPENING, {**COUNTERPOINT, "ask": 1}, COUNTERPOINT]
    await room.run()
    await room.run()
    opening, reply = room.thread(room.latest())
    assert (reply["seat"], reply["parent_id"], reply["text"]) == (4, opening["id"], COUNTERPOINT["text"])
    assert reply["why"] == COUNTERPOINT["why"] and opening["alternative"] == OPENING["alternative"]
    assert room.offered == [[1, 3, 4]] and room.answers == [COUNTERPOINT]
    assert reply["ask"] is None


def test_a_pick_can_be_any_seat_it_is_given() -> None:
    assert {turns.pick([1, 3, 4]) for _ in range(500)} == {1, 3, 4}


@pytest.mark.db
async def test_a_queued_reply_to_an_agents_answer_from_an_older_version_never_runs(room: Room) -> None:
    await room.enable()
    question = room.post("Should we keep receipts?", ask=1)
    room.answers = [{**REPLY, "kind": "insight", "why": "Late receipts can mean duplicates."}]
    await room.run()
    _, answer = room.thread(question)
    with db.session() as conn:
        turns.queue(conn, store.lock(conn, room.owner), "auto", f"auto:{question['id']}:1", 2, answer)
    await room.run()
    assert room.seats() == [1]


@pytest.mark.db
async def test_the_author_of_a_related_thread_gets_no_preference(room: Room) -> None:
    await room.enable()
    room.note("first")
    room.answers = [OPENING]
    await room.run()
    room.post(OPENING["text"], "insight")
    await room.run()
    assert room.offered[-1] == [1, 2, 3, 4] and room.seats()[-1] == 4


@pytest.mark.db
async def test_a_queued_seat_that_has_just_spoken_gives_way_to_a_random_other(room: Room) -> None:
    await room.enable()
    opening = room.post("Retry once.", "insight")
    room.post("What does a retry print?", parent_id=opening["id"], ask=4)
    room.answers = [REPLY]
    await room.run()
    # The owner's question goes first. Seat 4 answers it, so another seat takes the reply seat 4 had to the insight.
    assert room.seats() == [4, 3] and room.offered == [[1, 2, 3, 4], [1, 2, 3]]


@pytest.mark.db
async def test_a_person_can_follow_up_on_a_counterpoint_without_restarting_automatic_replies(room: Room) -> None:
    await room.enable()
    room.note("first")
    room.answers = [OPENING, COUNTERPOINT]
    await room.run()
    latest = room.latest()
    assert room.seats() == [4] and latest["seat"] == 4
    room.post("Which retry printed it?", parent_id=latest["id"], ask=1)
    room.answers = [{**REPLY, "text": "The second one."}, COUNTERPOINT]
    await room.run()
    *_, question, answer = room.thread(latest)
    assert (answer["seat"], answer["parent_id"]) == (1, question["id"])
    assert room.seats() == [4, 1] and room.answers == [COUNTERPOINT]


@pytest.mark.db
async def test_only_unsolicited_turns_ask_for_a_signal_and_offer_silence(room: Room) -> None:
    await room.enable()
    room.note("first")
    question = room.post("Where is the receipt?", ask=2)
    room.post("Retry once.", "insight")
    room.answers = [{**REPLY, "text": "The receipt is in the tray."}]
    await room.run()
    offered = {data["turn"]: schema["properties"] for (_, data), schema in zip(room.calls, room.schemas, strict=True)}
    assert offered["direct"]["tool"]["enum"] == ["chat_reply"] and "signal" not in offered["direct"]
    assert offered["note"]["tool"]["enum"] == ["quiet", "chat_reply", "chat_post"]
    assert offered["note"]["signal"]["enum"] == ["routine", "durable_choice"]
    assert offered["auto"]["tool"]["enum"] == ["quiet", "chat_reply"]
    assert offered["auto"]["signal"]["enum"] == ["repeat", "changes_decision"]
    assert room.get(question)["reply_state"] == "answered"


@pytest.mark.db
@pytest.mark.parametrize(
    ("answer", "outcome"),
    [
        ({"tool": "quiet", "signal": "repeat"}, "quiet"),
        ({**COUNTERPOINT, "text": "I agree."}, "quiet"),
        ({**COUNTERPOINT, "signal": "repeat", "text": "Keeping a receipt protects against duplicates."}, "quiet"),
        ({**COUNTERPOINT, "signal": "durable_choice"}, "quiet"),
        ({**REPLY, "signal": "changes_decision"}, "quiet"),
        ({**COUNTERPOINT, "why": "I agree."}, "quiet"),
        ({**COUNTERPOINT, "why": "  ?! "}, "quiet"),
        ({**COUNTERPOINT, "why": COUNTERPOINT["text"].upper()}, "quiet"),
        ({**COUNTERPOINT, "why": OPENING["why"]}, "quiet"),
        ({**COUNTERPOINT, "why": OPENING["text"]}, "quiet"),
        (REPLY, "quiet"),
        ({**COUNTERPOINT, "text": None}, "unanswered"),
    ],
)
async def test_silence_agreement_and_rejected_replies_never_go_to_another_seat(
    room: Room, conn: Connection, answer: dict, outcome: str
) -> None:
    await room.enable()
    room.note("first")
    room.answers = [OPENING, answer, COUNTERPOINT]
    await room.run()
    await room.run()
    assert room.seats() == [4] and room.answers == [COUNTERPOINT]
    assert len(room.thread(room.latest())) == 1
    assert conn.execute(
        "SELECT outcome FROM chatroom.chat_turn WHERE owner = %s AND kind = 'auto'", (room.owner,)
    ).fetchall() == [(outcome,)]


@pytest.mark.db
@pytest.mark.parametrize("signal", ["routine", "changes_decision", None, "unknown"])
async def test_a_well_formed_review_suggestion_cannot_buy_another_try(
    room: Room, conn: Connection, signal: str | None
) -> None:
    await room.enable()
    room.note("first", "reviewer")
    room.answers = [
        {
            **OPENING,
            "signal": signal,
            "kind": "proposal",
            "text": "Check all callers before changing the receipt format.",
            "alternative": "Check only the printer.",
            "why": "Checking every caller takes longer but could reveal a missed conversion.",
        },
        OPENING,
    ]
    await room.run()
    _due(conn, room)
    await room.run()
    assert len(room.calls) == 1 and room.answers == [OPENING] and not room.prepared
    assert agents.status(room.owner)["activity"] == "quiet"
    assert conn.execute("SELECT state, text FROM chatroom.chat_note WHERE owner = %s", (room.owner,)).fetchall() == [
        ("done", None)
    ]


@pytest.mark.db
@pytest.mark.parametrize("failure", [errors.NotNow(), ai.AiError("Cut off.", finish="length"), RuntimeError()])
async def test_a_reply_with_no_answer_to_post_is_not_handed_on(room: Room, failure: Exception) -> None:
    await room.enable()
    room.post("Retry once.", "insight")

    async def fail() -> None:
        raise failure

    room.during = fail
    room.answers = [REPLY]
    await room.run()
    assert room.seats() == [4] and room.answers == [REPLY]


@pytest.mark.db
async def test_a_claim_blocks_a_second_wake_and_only_an_unsent_stale_claim_can_resume(
    room: Room, conn: Connection
) -> None:
    await room.enable()
    question = room.post("Can a receipt arrive late?", ask=3)
    other = room.post("Can the printer remember?", ask=1)
    claim = agents._claim(room.owner, [])
    assert claim and claim["parent_id"] == question["id"]
    await room.run()
    assert not room.calls
    conn.execute(
        "UPDATE chatroom.chat_turn SET claimed_at = now() - interval '3 minutes' WHERE owner = %s AND id = %s",
        (room.owner, claim["id"]),
    )
    again = agents._claim(room.owner, [])
    assert again and again["id"] == claim["id"] and again["attempts"] == 2
    with db.session() as owned:
        assert not agents._current(owned, claim)
        agents._dispatch(owned, again)
    conn.execute(
        "UPDATE chatroom.chat_turn SET claimed_at = now() - interval '3 minutes' WHERE owner = %s AND id = %s",
        (room.owner, again["id"]),
    )
    room.answers = [REPLY]
    await room.run()
    assert len(room.calls) == 1 and room.calls[0][1]["seat"] == 1
    assert room.get(question)["reply_state"] == "failed"
    assert room.get(other)["reply_state"] == "answered"


@pytest.mark.db
async def test_settling_a_branch_keeps_the_other_proposal_and_named_question(room: Room) -> None:
    await room.enable()
    first = room.post("Wait for the receipt.", "proposal")
    other = room.post("Let a clerk decide.", "proposal", parent_id=first["id"])
    question = room.post("What does the clerk see?", ask=2, parent_id=first["id"])
    with db.session() as conn:
        store.decide(
            conn,
            room.owner,
            first["id"],
            "decline",
            outbound.trusted("Keep the current behavior."),
            outbound.trusted("Waiting can block the queue."),
            question["seq"],
            "settle",
        )
    await room.run()
    assert [data["sources"][0]["text"] for _, data in room.calls] == [question["text"], other["text"]]
    assert room.get(other)["state"] == "open"


@pytest.mark.db
async def test_lost_access_sends_the_model_nothing(room: Room) -> None:
    await room.enable()
    question = room.post("Can a receipt arrive late?", ask=2)
    room.denied.add(TICKETS["repo_id"])
    room.answers = [REPLY]
    await room.run()
    room.denied.clear()
    await room.run()
    assert not room.calls
    assert room.get(question)["reply_state"] == "unverified"


@pytest.mark.db
async def test_consent_changes_cancel_a_claim_and_discard_a_late_answer(room: Room) -> None:
    await room.enable()
    question = room.post("Can a receipt arrive late?", ask=3)

    async def toggle() -> None:
        await agents.configure(room.owner, "user", False, 1, "", "")
        await agents.configure(room.owner, "user", True, 2, MODEL, "new")

    room.during = toggle
    room.answers = [REPLY]
    await room.run()
    assert len(room.calls) == 1 and len(room.thread(question)) == 1
    assert room.get(question)["reply_state"] == "canceled"
    with pytest.raises(errors.NotNow):
        await agents.configure(room.owner, "user", False, 1, "", "")
    room.settings["model"] = "different"
    assert not agents.status(room.owner)["enabled"]
    room.settings["model"] = MODEL
    assert not agents.status(room.owner)["enabled"]


@pytest.mark.db
@pytest.mark.parametrize("known_model", [MODEL, ""])
async def test_a_failed_read_pauses_the_queue_without_canceling_questions_or_notes(
    room: Room, conn: Connection, known_model: str
) -> None:
    await room.enable()
    question = room.post("Where is the receipt?", ask=2)
    room.note("first")
    room.settings.update(model=known_model, problem="Try again.")
    paused = agents.status(room.owner)
    assert paused["enabled"] and paused["generation"] == 1 and paused["problem"] == "Try again."
    await room.run()
    assert not room.calls and room.get(question)["reply_state"] == "pending"
    assert conn.execute("SELECT state, text FROM chatroom.chat_note WHERE owner = %s", (room.owner,)).fetchone() == (
        "pending",
        "The printer lost the receipt.",
    )
    room.settings.update(model=MODEL, problem=None)
    room.answers = [{**REPLY, "text": "The printer lost it."}]
    await room.run()
    assert len(room.calls) == 2 and room.get(question)["reply_state"] == "answered"
    assert room.calls[1][1]["note"] == "The printer lost the receipt."


@pytest.mark.db
async def test_a_confirmed_key_loss_still_ends_consent(room: Room) -> None:
    await room.enable()
    question = room.post("Where is the receipt?", ask=2)
    room.settings.update(invalid=True, problem="Add a key.")
    assert not agents.status(room.owner)["enabled"]
    room.settings.update(invalid=False, problem=None)
    assert not agents.status(room.owner)["enabled"]
    assert room.get(question)["reply_state"] == "canceled"


@pytest.mark.db
async def test_comparison_gets_only_two_insights_and_cannot_post_after_stop(room: Room) -> None:
    old = room.post("Other receipt history", "insight")
    one = room.post("First receipt", "insight", parent_id=old["id"])
    two = room.post("Second receipt", "insight", LABELS)
    room.post("Other receipt purchases", "insight", LABELS)
    await room.enable()
    with db.session() as conn:
        pair = store.compare(conn, room.owner, one["id"], two["id"], "pair")
        agents.invite(conn, room.owner, pair)

    async def stop() -> None:
        with db.session() as conn:
            store.stop(conn, room.owner, pair["id"])

    room.during = stop
    room.answers = [REPLY]
    await room.run()
    [(repo, data)] = room.calls
    assert repo == "" and [s["text"] for s in data["sources"]] == [pair["text"], one["text"], two["text"]]
    assert data["turn"] == "direct" and "signal" not in room.schemas[0]["properties"]
    with db.session() as conn:
        assert len(store.entries(conn, room.owner, thread_of=pair["id"])["entries"]) == 1
    room.post("What receipt?", ask=1)
    await room.run()
    assert "Second receipt" not in str(room.calls[-1]) and pair["text"] not in str(room.calls[-1])


@pytest.mark.db
async def test_an_architect_reframes_a_review_as_a_proposal_only_the_owner_can_settle(room: Room) -> None:
    await room.enable()
    room.note("review", "reviewer")
    room.answers = [
        {
            **OPENING,
            "kind": "proposal",
            "text": "The reviewer found duplicate tickets. Ask the clerk before reprinting.",
            "alternative": "Retry every time.",
            "why": "Asking slows the clerk down. A retry can print a second ticket.",
        }
    ]
    await room.run()
    assert room.calls[0][1]["sources"][0]["role"] == "reviewer"
    with db.session() as conn:
        [proposal] = store.entries(conn, room.owner, view="log")["entries"]
        assert proposal["state"] == "open" and proposal["source_role"] == "reviewer"
        assert proposal["alternative"] == "Retry every time."
        assert proposal["evidence"] == "Reconnect test: two tickets."
        decision = store.decide(
            conn,
            room.owner,
            proposal["id"],
            "accept",
            outbound.trusted("Ask before reprinting."),
            outbound.trusted("One order needs one ticket."),
            proposal["seq"],
            "decision",
        )["decision"]
    assert decision["seat"] is None and decision["proposal_id"] == proposal["id"]


@pytest.mark.db
async def test_verified_notes_open_then_join_one_ordinary_thread_once_per_start(room: Room, conn: Connection) -> None:
    room.post("Receipt from another repo", "insight", LABELS)
    room.post("Receipt before transfer", "insight", {**TICKETS, "account_id": "other"})
    room.post("Receipt before disclosure", "insight", {**TICKETS, "visibility": "public"})
    await room.enable()
    room.note("first")
    room.answers = [OPENING]
    await room.run()
    assert len(room.calls) == 2
    assert room.calls[0][1]["matches"] == []
    assert room.schemas[0]["properties"]["tool"]["enum"] == ["quiet", "chat_post"]
    assert room.calls[0][1]["sources"][0]["number"] == 1
    assert len(room.calls[0][1]["speakers"]) == 4
    room.note("second", "reviewer")
    room.answers = [JOIN]
    await room.run()
    await room.run()
    assert len(room.calls) == 3 and len(room.calls[2][1]["matches"]) == 1
    assert room.calls[2][1]["matches"][0]["eligible"] == [1, 3]
    assert room.schemas[2]["properties"]["parent"]["anyOf"][0]["enum"] == [1]
    with db.session() as owned:
        entries = store.entries(owned, room.owner)["entries"]
        reply = entries[0]
        assert reply["parent_id"] == reply["root_id"] and reply["subject"] == OPENING["subject"]
        assert reply["source_role"] == "reviewer" and reply["source"]["files"] == ["test_receipt.py"]
        assert reply["source"]["model"] == "worker-model" and reply["task_id"] == "task"
        root = store.get(owned, room.owner, reply["root_id"])
        assert root["source_role"] == "worker" and root["seat"] == 2 and root["category"] == "Reliability"
    assert conn.execute(
        "SELECT source_ids FROM chatroom.chat_turn WHERE owner = %s AND kind = 'note' ORDER BY source_key",
        (room.owner,),
    ).fetchall() == [(["test:first"],), (["test:second"],)]
    assert conn.execute("SELECT text FROM chatroom.chat_note WHERE owner = %s", (room.owner,)).fetchall() == [
        (None,),
        (None,),
    ]


@pytest.mark.db
async def test_evidence_can_arrive_late_but_not_after_the_grace_period(room: Room, conn: Connection) -> None:
    await room.enable()
    room.note("late")
    room.note("gone")
    delayed = room.evidence.pop("late")
    room.evidence.clear()
    await room.run()
    assert not room.calls
    conn.execute(
        "UPDATE chatroom.chat_run SET ended_at = now() - interval '3 minutes' "
        "WHERE owner = %s AND start_event_id = 'gone'",
        (room.owner,),
    )
    room.evidence["late"] = delayed
    await room.run()
    room.evidence["gone"] = delayed
    await room.run()
    assert len(room.calls) == 1
    assert conn.execute(
        "SELECT state,text FROM chatroom.chat_note WHERE owner = %s ORDER BY start_event_id", (room.owner,)
    ).fetchall() == [("skipped", None), ("done", None)]


@pytest.mark.db
async def test_a_match_that_got_a_newer_post_is_still_the_thread_it_joins(room: Room) -> None:
    root = room.post("Printer receipt", "insight")
    await room.enable()
    room.note("first")

    async def correction() -> None:
        room.post("The test had a typo.", parent_id=root["id"])

    room.during = correction
    room.answers = [{**JOIN, "seat": 1}]
    await room.run()
    assert [(e["text"], e["seat"]) for e in room.thread(root)][1:] == [
        ("The test had a typo.", None),
        (JOIN["text"], 1),
    ]
    assert room.latest()["root_id"] == root["id"]


@pytest.mark.db
@pytest.mark.parametrize(
    ("answer", "kept"),
    [
        # What production's model sent: an insight with a label missing.
        ({"category": None, "topic": None}, {"kind": "insight", "note_type": "discovery"}),
        ({"subject": None, "seat": None, "sources": [9]}, {"subject": OPENING["text"], "seat": 1}),
    ],
)
async def test_an_answer_with_a_slip_is_still_posted(room: Room, answer: dict, kept: dict) -> None:
    await room.enable()
    room.note("first")
    room.answers = [{**OPENING, **answer}]
    await room.run()
    post = room.latest()
    assert post["text"] == OPENING["text"] and {key: post[key] or None for key in kept} == kept


def _due(conn: Connection, room: Room) -> None:
    """Let the wait before a lost update's next try pass."""
    conn.execute("UPDATE chatroom.chat_turn SET due_at = now() WHERE owner = %s AND state = 'queued'", (room.owner,))


@pytest.mark.db
async def test_a_lost_update_is_asked_about_again_after_every_new_one(room: Room, conn: Connection) -> None:
    await room.enable()
    room.note("first")
    room.answers = [{**OPENING, "text": None}]
    await room.run()
    await room.run()
    assert len(room.calls) == 1 and agents.status(room.owner)["activity"] == "pending"
    _due(conn, room)
    room.note("second")
    room.answers = [{"tool": "quiet", "signal": "routine"}, OPENING]
    await room.run()
    ended = conn.execute(
        "SELECT source_key, outcome FROM chatroom.chat_turn WHERE owner = %s AND kind = 'note' ORDER BY claimed_at",
        (room.owner,),
    ).fetchall()
    assert ended == [("second", "quiet"), ("first", "answered")] and room.latest()["text"] == OPENING["text"]


@pytest.mark.db
@pytest.mark.parametrize(
    ("failure", "outcome", "problem"),
    [(RuntimeError(), "failed", "defect"), (ai.AiError("No answer."), "unanswered", "outside")],
)
async def test_an_update_lost_on_every_try_is_given_up_and_told_to_system_health(
    room: Room, conn: Connection, caplog: pytest.LogCaptureFixture, failure: Exception, outcome: str, problem: str
) -> None:
    await room.enable()
    room.note("first")

    async def fail() -> None:
        raise failure

    for _ in range(len(agents.WAITS) + 2):
        assert not [r for r in caplog.records if r.levelname == "ERROR"] or len(room.calls) > len(agents.WAITS)
        room.during = fail
        await room.run()
        _due(conn, room)
    assert len(room.calls) == len(agents.WAITS) + 1
    assert agents.status(room.owner)["activity"] == outcome
    assert [r.problem for r in caplog.records if r.levelname == "ERROR"] == [problem]


@pytest.mark.db
async def test_the_same_words_about_the_same_records_are_not_posted_twice(room: Room) -> None:
    """Each post keeps the call that wrote it, so two posts are compared by what they cite alone."""
    await room.enable()
    for start in ("first", "second", "third"):
        room.note(start)
    room.evidence["second"] = room.evidence["first"]
    room.answers = [
        OPENING,
        {**OPENING, "subject": "Another heading entirely"},
        {**OPENING, "subject": "One more heading"},
    ]
    while room.answers:
        left = len(room.answers)
        await room.run()
        assert len(room.answers) < left, "each run asks for a note's post"
    with db.session() as conn:
        entries = store.entries(conn, room.owner)["entries"]
    assert sorted(e["subject"] for e in entries) == [OPENING["subject"], "One more heading"]


def test_only_numbered_sources_that_fit_the_prompt_can_be_cited() -> None:
    secret = "ghp_" + "a1B2" * 9
    records = [{"text": "é" * 220 + " " + secret + " buy a task", "event_id": f"private:{i}"} for i in range(20)]
    invitation = tools.Invitation([{"seat": 2}], 2, sources=records)
    prompt, _ = invitation.request()
    sent = json.loads(prompt)["sources"]
    assert "private:" not in prompt and "ghp_" not in prompt and "[redacted]" in prompt
    assert 1 <= len(sent) < 20 and [s["number"] for s in sent] == list(range(1, len(sent) + 1))
    # One that didn't fit was never shown, so the post cites what the turn is about.
    assert invitation.read({**REPLY, "sources": [len(sent) + 1]})["sources"] == [1]


def test_a_record_says_which_model_made_it_and_when_and_loses_no_words_to_that() -> None:
    call = {
        "model_version": "claude-haiku-4-5-20251001",
        "served_by": "claude:claude-haiku-4-5",
        "at": "2026-12-26T15:04:05Z",
        "request_id": "1" * 32,
        "response_id": "msg_1",
    }
    made = {"model_version": call["model_version"], "at": call["at"]}

    def sent(sources: list[dict], required: int = 1) -> list[dict]:
        prompt, _ = tools.Invitation([{"seat": 2}], 2, sources=sources, required=required).request()
        assert len(prompt.encode()) <= tools.CONTEXT_BYTES and not [w for w in ("1" * 32, "msg_1") if w in prompt]
        return json.loads(prompt)["sources"]

    evidence = {"text": "Two tickets.", "at": "2026-12-26T15:04:09Z", "call": call}
    # A post names its architect's call, and not the call of the run it cites. Its own time is not the call's.
    post = {"text": "Ask first.", "at": "2026-12-26T16:00:00Z", "source": {"made_by": call, "call": {}}}
    public = {"text": "Ask first.", "provenance": call_provenance.shown(call), "source": {"files": []}}
    old = {"text": "Ask first.", "at": "2026-12-26T16:00:00Z", "source": {"call": call}}
    unversioned = {"text": "Ask first.", "call": {**call, "model_version": ""}}
    shown = sent([evidence, post, public, old, unversioned])
    facts = [{k: v for k, v in record.items() if k not in ("number", "text")} for record in shown]
    assert facts == [made, made, made, {}, {"at": call["at"]}]

    # A full context keeps each record's words. The parent's call is named first, and the oldest history's last.
    full = [{"text": f"{i} " + "é" * 220} for i in range(20)]
    named = [{**record, "call": call} for record in full]
    for required in (1, 7):
        before, after = sent(full, required), sent(named, required)
        assert [r["text"] for r in after] == [r["text"] for r in before]
        assert "model_version" in after[0] and "model_version" not in after[-1]


def test_a_note_can_join_only_a_thread_with_an_eligible_speaker() -> None:
    threads = [{"text": "Two tickets", "eligible": []}, {"text": "Late receipt", "eligible": [2]}]

    def invitation(*matches: dict) -> tools.Invitation:
        made = tools.Invitation([{"seat": 2}, {"seat": 3}], None, "Lost receipt", [{"text": "file"}], list(matches))
        assert len(json.loads(made.request()[0])["matches"]) == len(matches)
        return made

    closed, one = invitation(threads[0]), invitation(*threads)
    assert closed.schema()["properties"]["tool"]["enum"] == ["quiet", "chat_post"]
    assert "parent" not in closed.schema()["properties"]
    assert one.schema()["properties"]["tool"]["enum"] == ["quiet", "chat_reply", "chat_post"]
    assert one.schema()["properties"]["parent"]["anyOf"][0]["enum"] == [2]
    reply = {**JOIN, "seat": 2, "parent": 2}
    joined = {**_without(reply, "tool", "signal"), "note_type": "discovery"}
    assert one.read({**reply, "subject": "Receipts", "category": "Testing", "topic": "Printing"}) == joined
    assert one.read({**reply, "seat": 3}) == joined
    # A full thread must not spill over into a new one.
    for made, parent in ((closed, 1), (one, 1), (one, True), (one, 3), (one, None)):
        assert made.read({**reply, "parent": parent}) is None


def test_the_model_is_told_each_limit_its_text_is_held_to() -> None:
    note = tools.Invitation([], None, note="A retry printed two copies.", matches=[{"eligible": [1]}]).schema()
    reply = tools.Invitation([{"seat": 1}], 1).schema()
    limited = store.LIMITS.keys() & tools.FIELDS.keys()
    assert limited == {"text", "why", "alternative", "subject", "topic"}
    for schema in (note, reply):
        for key in limited & schema["properties"].keys():
            assert schema["properties"][key]["description"] == f"At most {store.LIMITS[key]} characters."
    # An answer that keeps to what it was told is kept whole, and one character more is cut to fit.
    fits = {"kind": "insight", "text": "x" * store.LIMITS["text"], "why": "y" * store.LIMITS["why"]}
    room = tools.Invitation([{"seat": 1}], 1, sources=[{"text": "file"}])
    assert room.read(fits) == {**fits, "seat": 1, "sources": [1]}
    assert room.read({**fits, "why": fits["why"] + "y"})["why"] == fits["why"][:-1] + "…"


def _without(answer: dict, *keys: str) -> dict:
    return {k: v for k, v in answer.items() if k not in keys}


def _invited() -> tuple[tools.Invitation, tools.Invitation, tools.Invitation]:
    """A note that can join a thread or open one, a possible counterpoint and a direct answer."""
    note = tools.Invitation(
        [{"seat": 2}], None, note="Lost receipt", sources=[{"text": "file"}], matches=[{"eligible": [2]}]
    )
    auto = tools.Invitation([{"seat": 1}, {"seat": 2}], 2, sources=[{"text": "file"}], automatic=True)
    return note, auto, tools.Invitation([{"seat": 1}, {"seat": 2}], 2, sources=[{"text": "file"}])


def test_the_model_must_write_every_field_or_say_null() -> None:
    # A model that writes fields in the schema's order can skip an optional one and never return to it.
    for invitation, answer in zip(_invited(), (OPENING, COUNTERPOINT, REPLY), strict=True):
        schema = invitation.schema()
        offered = schema["properties"]
        assert schema["required"] == list(offered) and schema["additionalProperties"] is False
        valid = Draft202012Validator(schema)
        every = {**dict.fromkeys(offered), **answer}
        assert valid.is_valid(every)
        assert invitation.read(every) == invitation.read(answer) != None  # noqa: E711
        assert not valid.is_valid({**every, "tool": None})
        for key in offered:
            assert not valid.is_valid(_without(every, key))
        # The lowest limit a provider sets on the fields of one schema that take more than one type.
        assert len(offered) - 1 <= 16


def test_only_unsolicited_turns_can_choose_quiet_and_must_classify_the_choice() -> None:
    note, auto, direct = _invited()
    for invitation, signal in ((note, "routine"), (auto, "repeat")):
        schema = invitation.schema()
        quiet = {**dict.fromkeys(schema["required"]), "tool": "quiet", "signal": signal}
        valid = Draft202012Validator(schema)
        assert valid.is_valid(quiet) and invitation.read(quiet) is None
        assert not valid.is_valid({**quiet, "signal": None})
        assert not valid.is_valid({**quiet, "signal": "My private reasoning."})
    assert "signal" not in direct.schema()["properties"]
    assert "quiet" not in direct.schema()["properties"]["tool"]["enum"]


@pytest.mark.parametrize("kind", ["insight", "proposal"])
@pytest.mark.parametrize(
    "change",
    [
        {"alternative": None},
        {"alternative": "  "},
        {"alternative": "?!"},
        {"alternative": OPENING["text"].upper()},
        {"alternative": OPENING["why"]},
        {"why": None},
        {"why": OPENING["text"]},
        {"why": "Agreed."},
    ],
)
def test_unsolicited_choices_need_a_distinct_alternative_and_a_reason(kind: str, change: dict) -> None:
    note, auto, _ = _invited()
    assert note.read({**OPENING, "kind": kind, **change}) is None
    assert auto.read({**OPENING, "tool": "chat_reply", "signal": "changes_decision", "kind": kind, **change}) is None


@pytest.mark.parametrize(
    "change", [{"kind": None}, {"kind": "message"}, {"kind": "decision"}, {"tool": None}, {"signal": None}]
)
def test_an_unsolicited_note_needs_a_choice_and_an_explicit_post(change: dict) -> None:
    note, _, _ = _invited()
    assert note.read({**OPENING, **change}) is None


@pytest.mark.parametrize(
    ("change", "kept"),
    [
        ({"owner": "other"}, {}),
        ({"parent": 1}, {}),
        ({"sources": None}, {}),
        ({"sources": [0, 2, True, "1"]}, {}),
        ({"sources": [1, 1]}, {}),
        ({"seat": None}, {}),
        ({"seat": 1}, {}),
        ({"category": "Other"}, {"category": None}),
        ({"topic": None}, {"topic": None}),
        ({"subject": "a" * 81}, {"subject": "a" * 79 + "…"}),
        ({"subject": None, "text": "It printed twice. Check it."}, {"subject": "It printed twice."}),
    ],
)
def test_the_room_repairs_a_slip_and_never_goes_past_its_invitation(change: dict, kept: dict) -> None:
    invitation = tools.Invitation([{"seat": 2}], None, note="Lost receipt", sources=[{"text": "file"}])
    post = invitation.read({**OPENING, **change})
    expected = {**OPENING, "note_type": "discovery", **{k: v for k, v in change.items() if k == "text"}, **kept}
    del expected["tool"], expected["signal"]
    assert {**dict.fromkeys(expected), **post} == expected


@pytest.mark.parametrize("answer", [{}, {**REPLY, "text": None}, {**REPLY, "text": ["private words"]}, {"text": "?!"}])
def test_an_attempt_to_post_without_text_is_rejected(answer: dict) -> None:
    for automatic in (True, False):
        with pytest.raises(tools.Rejected) as rejected:
            invitation = tools.Invitation([{"seat": 2}], 2, sources=[{"text": "file"}], automatic=automatic)
            invitation.read({**answer, "signal": "changes_decision"})
        assert rejected.value.reason == "text" and str(rejected.value) == ""


@pytest.mark.parametrize(
    ("seat", "answer", "kept"),
    [
        (2, {**REPLY, "why": "x", "alternative": "x", "seat": 1}, {"seat": 2}),
        (2, {**REPLY, "subject": "x", "category": "Testing", "topic": "x"}, {"seat": 2}),
        (2, {**REPLY, "ask": 1}, {"seat": 2}),
        (None, {**REPLY, "seat": 1}, {"seat": 1}),
        (
            2,
            {**REPLY, "kind": "insight", "why": "Fewer reprints.", "alternative": "x", "ask": 1},
            {"kind": "insight", "why": "Fewer reprints.", "seat": 2},
        ),
        (2, {"tool": "quiet", "text": "Nothing to add."}, None),
    ],
)
def test_a_field_the_choice_has_no_use_for_is_dropped(seat: int | None, answer: dict, kept: dict | None) -> None:
    post = tools.Invitation([{"seat": 1}, {"seat": 2}], seat, sources=[{"text": "file"}]).read(answer)
    assert post == (None if kept is None else {"kind": "message", "text": REPLY["text"], "sources": [1], **kept})


@pytest.mark.parametrize(
    ("seat", "change"),
    [
        (2, {"parent": 2}),
        (2, {"tool": "chat_post"}),
        (2, {"ask": 2}),
        (2, {"ask": 1, "text": "Check the log."}),
        (2, {"seat": 1}),
        (None, {}),
        (None, {"seat": 3}),
    ],
)
def test_a_reply_keeps_its_parent_and_never_asks_its_own_seat(seat: int | None, change: dict) -> None:
    invitation = tools.Invitation([{"seat": 1}, {"seat": 2}], seat, sources=[{"text": "file"}])
    text = change.get("text", REPLY["text"])
    # No parent, since the turn's own thread is the only one it can join.
    assert invitation.read({**REPLY, **change}) == {"kind": "message", "text": text, "seat": seat or 1, "sources": [1]}


def test_bad_name_pool_fails_by_filename(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    names = voices.check_settings()
    path = tmp_path / "chatroom.json"
    monkeypatch.setattr(voices, "CONFIG", path)
    for values in (names[:7], names + ["You"], names + [names[0].lower()], names + ["@login"]):
        path.write_text(json.dumps({"names": values}))
        with pytest.raises(errors.SettingError, match="chatroom.json"):
            voices.check_settings()
