"""The decision form through the interface the console uses: the ask, the draft and the save (chatroom/decisions.py).
Only the model, the code host and the planner are fakes."""

import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from psycopg import Connection

from meta_harness import ai, call_provenance, clients, db, errors, owners, prompts, skill_chain
from meta_harness.call_provenance import CallProvenance
from meta_harness.chatroom import changes, cleanup, decisions, drafts, jobs, model, repos, store
from meta_harness.planner import decisions as repo_decisions
from meta_harness.planner.decisions_api import DecisionIn
from meta_harness.tasks.client import TaskApiError
from meta_harness.work import Work
from test_adr import ANSWER, FILE
from test_service import PROPOSAL, TICKETS, URL, client as client

pytestmark = pytest.mark.db
MODEL = "strong-model"
REPO = TICKETS["repo_name"]
LABELS = {"repo_id": "github:2", "repo_name": "org/labels", "account_id": "1", "visibility": "public"}
CALL = CallProvenance(request_id="call-1")
INSIGHT = {
    "repo": REPO,
    "kind": "insight",
    "text": "A retry printed twice.",
    "evidence": "Test",
    "why": "Lost receipt.",
}


class Form:
    """One owner's room with agents on, and what left it."""

    def __init__(self, http: TestClient, conn: Connection) -> None:
        self.http, self.conn = http, conn
        self.owner = str(http.headers["X-MH-Actor"])
        self.settings: dict[str, Any] = {"model": MODEL, "problem": None, "day": {}, "month": {}}
        self.over: str | None = None
        self.answer: dict[str, Any] | Exception = ANSWER
        self.during: Callable[[], Awaitable[None]] | None = None
        self.told: list[dict[str, Any]] = []
        self.saved: list[dict[str, Any]] = []
        self.refusal: TaskApiError | None = None
        self.agents(True)

    def agents(self, on: bool) -> None:
        with db.session(Work.from_request(self.owner, "user")) as conn:
            store.lock(conn, self.owner)
            conn.execute(
                "UPDATE chatroom.chat_room SET enabled = %s, confirmed_model = %s, enabled_at = now() WHERE owner = %s",
                (on, MODEL, self.owner),
            )

    async def call(
        self,
        job: str,
        kind: model.Call,
        owner: str,
        role: str,
        repo: str,
        confirmed: str,
        system: prompts.Prompt,
        records: prompts.Prompt,
        schema: dict,
        *,
        chain: Callable[[], Sequence[skill_chain.Link]],
    ) -> tuple[dict, CallProvenance]:
        assert (job, kind, owner, repo, confirmed) == (model.DECISION, model.WRITE, self.owner, REPO, MODEL)
        assert owners.asking() == owner
        self.told.append(json.loads(records.text.strip().splitlines()[-1]))
        if self.during:
            await self.during()
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer, CALL

    def decide_for_repo(self, person: str, **decision: Any) -> str:
        assert person == self.owner
        DecisionIn.model_validate(decision)
        if self.refusal:
            raise self.refusal
        self.saved.append(decision)
        return f"repo-{decision['key']}"

    def post(self, **fields: object) -> dict:
        answer = self.http.post(f"{URL}/entries", json={**INSIGHT, "request_id": uuid4().hex, **fields})
        assert answer.status_code == 200, answer.text
        return answer.json()

    def ask(self, entry: dict, note: str = "", status: int = 200, **fields: object) -> dict:
        body = {"request_id": uuid4().hex, "note": note, "model": MODEL, **fields}
        answer = self.http.post(f"{URL}/entries/{entry['id']}/draft", json=body)
        assert answer.status_code == status, answer.text
        return answer.json()

    def read(self, entry: dict) -> dict:
        answer = self.http.get(f"{URL}/entries/{entry['id']}/draft")
        assert answer.status_code == 200, answer.text
        return answer.json()

    def save(self, entry: dict, status: int = 200, **fields: object) -> dict:
        body = {"request_id": uuid4().hex, "seen": self.thread(entry)["thread_seq"], **fields}
        answer = self.http.post(f"{URL}/entries/{entry['id']}/decision", json=body)
        assert answer.status_code == status, answer.text
        return answer.json()

    def thread(self, entry: dict) -> dict:
        return self.http.get(f"{URL}/entries", params={"thread_of": entry["id"]}).json()


@pytest.fixture
def form(client: TestClient, conn: Connection, monkeypatch: pytest.MonkeyPatch) -> Form:
    room = Form(client, conn)
    monkeypatch.setattr(model, "status", lambda owner, job=model.JOB: {**room.settings, "job": job})
    monkeypatch.setattr(model, "over", lambda owner: room.over)
    monkeypatch.setattr(model, "call", room.call)
    monkeypatch.setattr(clients, "planner", lambda: room)
    scopes = {scope["repo_name"]: scope for scope in (TICKETS, LABELS)}
    monkeypatch.setattr(repos, "resolve", AsyncMock(side_effect=scopes.__getitem__))
    monkeypatch.setattr(repo_decisions, "standing", lambda repo: repo_decisions.Standing("AGENTS.md", FILE, []))
    return room


def test_an_ask_answers_while_the_model_writes_and_keeps_a_draft_that_is_no_post(form: Form) -> None:
    entry = form.post()
    empty = {"draft": None, "writing": False, "failed": None}
    assert form.read(entry) == {"problem": None, "model": MODEL, "adds": True, "file": "AGENTS.md", **empty}
    asked = form.ask(entry, "Keep it to paper tickets.")
    assert asked["writing"] and asked["draft"] is None, "the answer came before the model's"
    after = form.read(entry)
    draft = after["draft"]
    assert not after["writing"] and draft["title"] == ANSWER["title"] and draft["file"] == "AGENTS.md"
    assert draft["provenance"] == call_provenance.shown(asdict(CALL)) and "request_id" not in draft
    [told] = form.told
    assert told["note"] == "Keep it to paper tickets." and "before" not in told
    assert form.thread(entry)["entries"] == [entry], "a draft is no post"
    turns = form.conn.execute("SELECT count(*) FROM chatroom.chat_turn WHERE owner = %s", (form.owner,)).fetchone()
    assert turns == (0,) and not form.saved, "no architect is invited and nothing is decided"


def test_the_same_ask_sent_again_makes_no_second_call_and_a_change_sends_the_last_answer(form: Form) -> None:
    entry = form.post()
    for _ in range(2):
        form.ask(entry, request_id="ask")
    assert len(form.told) == 1
    form.conn.execute(
        "UPDATE chatroom.chat_draft SET started_at = now() + interval '1 hour' WHERE owner = %s", (form.owner,)
    )
    form.answer = {**ANSWER, "title": "A clerk confirms paper reprints"}
    form.ask(entry, "Say paper.")
    assert form.told[1]["before"]["title"] == ANSWER["title"] and form.told[1]["note"] == "Say paper."
    assert form.read(entry)["draft"]["title"] == "A clerk confirms paper reprints", "whatever the clock said"


@pytest.mark.parametrize(
    ("error", "says"),
    [
        (ai.AiError("Private words?", finish="length"), decisions.UNWRITABLE),
        (RuntimeError("Private words?"), decisions.UNWRITABLE),
        (errors.NotNow(model.ADR_CHANGED), model.ADR_CHANGED),
    ],
)
def test_a_failed_ask_keeps_the_last_answer_and_says_why_without_a_private_word(
    form: Form, caplog: pytest.LogCaptureFixture, error: Exception, says: str
) -> None:
    entry = form.post()
    form.ask(entry)
    form.answer = error
    form.ask(entry, "Shorter.")
    after = form.read(entry)
    assert (after["failed"], after["writing"], after["draft"]["title"]) == (says, False, ANSWER["title"])
    assert "Private words?" not in caplog.text
    form.answer = {**ANSWER, "against_lines": [99]}
    form.ask(entry)
    assert form.read(entry)["failed"] == decisions.UNWRITABLE
    form.answer = ANSWER
    form.ask(entry)
    assert form.read(entry)["failed"] is None


async def test_an_ask_a_restart_cut_off_reads_as_failed_and_can_be_asked_again(form: Form) -> None:
    entry = form.post()
    form.conn.execute(
        "INSERT INTO planner.console_user(email, invited_by, status) VALUES (%s, 'test', 'active')", (form.owner,)
    )
    with db.session(Work.from_request(form.owner, "user")) as conn:
        store.lock(conn, form.owner)
        drafts.begin(conn, form.owner, entry["id"], "ask", "")
    form.ask(entry, status=409)
    await jobs.resume(replies=False)
    assert form.read(entry)["writing"], "one still being written is left alone"
    form.conn.execute(
        "UPDATE chatroom.chat_draft SET started_at = now() - %s WHERE owner = %s", (drafts.CUT_OFF * 2, form.owner)
    )
    await jobs.resume(replies=False)
    assert form.read(entry)["failed"] == drafts.RESTARTED and not form.read(entry)["writing"]
    form.ask(entry)
    assert form.read(entry)["draft"]


def test_the_form_says_why_the_adr_agent_cannot_write_and_an_ask_then_buys_nothing(
    form: Form, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = form.post()
    form.ask(entry)
    form.over = "The spend limit on your Agent Chat is reached."
    assert form.read(entry)["problem"] == form.over and form.read(entry)["draft"], "a written one can still be saved"
    form.settings["problem"] = "Add a key for Anthropic in Settings to use agents."
    assert form.read(entry)["problem"] == form.settings["problem"]
    form.agents(False)
    assert form.read(entry)["problem"] == decisions.OFF
    assert form.ask(entry, status=422)["detail"] == decisions.OFF
    form.agents(True)
    form.over = form.settings["problem"] = None
    assert form.ask(entry, status=422, model="older-model")["detail"] == model.ADR_CHANGED
    monkeypatch.setattr(repos, "resolve", AsyncMock(side_effect=errors.NotNow("gone")))
    lost = form.read(entry)
    assert lost["problem"] == repos.ACCESS and not lost["adds"]
    assert len(form.told) == 1


def test_a_save_takes_its_words_from_the_draft_and_never_from_the_request(form: Form) -> None:
    entry = form.post()
    form.answer = {**ANSWER, "against_lines": [4], "view": "decided", "said_by_line": 5}
    form.ask(entry)
    draft = form.read(entry)["draft"]
    made = form.save(entry, draft=draft["id"], add=True, lines=[4], text="My own words.", why="Mine.")["decision"]
    assert (made["text"], made["why"]) == (ANSWER["stands"], ANSWER["why"])
    assert (made["title"], made["rule"], made["decision_id"]) == (
        ANSWER["title"],
        ANSWER["rule"],
        f"repo-{draft['id']}",
    )
    assert made["parent_id"] == entry["id"] and made["proposal_id"] is None and made["seat"] is None
    assert made["provenance"] == call_provenance.shown(asdict(CALL))
    [saved] = form.saved
    assert saved == {
        "key": draft["id"],
        "repo": REPO,
        **{key: ANSWER[key] for key in ("title", "stands", "why", "rule")},
        "heading": "Printing",
        "said_by": "Name each printer.",
        "replaces": [],
        "lines": ["Retry a failed print twice."],
        "post": entry["id"],
        "made_by": asdict(CALL),
    }
    assert form.read(entry)["draft"] is None, "the next decision on this post starts empty"
    assert form.save(entry, status=409, draft=draft["id"])["detail"] == drafts.SAVED


def test_a_save_with_the_box_clear_reaches_no_other_service(form: Form) -> None:
    entry = form.post()
    form.ask(entry)
    made = form.save(entry, draft=form.read(entry)["draft"]["id"])["decision"]
    assert made["state"] == "accepted" and made["decision_id"] is None and not form.saved


def test_cleanup_while_the_planner_saves_leaves_no_broken_adr_link(form: Form, monkeypatch: pytest.MonkeyPatch) -> None:
    entry = form.post()
    form.ask(entry)
    draft = form.read(entry)["draft"]["id"]
    repo = f"org/{entry['id']}"

    async def late_save(owner: str, scope: dict, decision: dict) -> str:
        with db.session() as conn:
            [row] = cleanup.candidates(conn, owner)
        selected = cleanup.Thread(**{key: row[key] for key in cleanup.Thread.model_fields})
        cleanup.delete(owner, cleanup.Selection(threads=[selected], confirm=True))
        return repo_decisions.save(repo_decisions.New(**decision, repo=repo, decided_by=owner))

    monkeypatch.setattr(decisions, "_add", late_save)
    assert "repo saved the ADR" in form.save(entry, status=409, draft=draft, add=True)["detail"]
    [saved] = repo_decisions.listed([repo], form.owner)[0]["decisions"]
    assert saved["post"] == ""


def test_the_same_save_sent_again_makes_one_decision(form: Form) -> None:
    entry = form.post(kind="proposal", alternative="Retry.", evidence="")
    form.ask(entry)
    save = {"request_id": "save", "seen": entry["seq"], "draft": form.read(entry)["draft"]["id"], "add": True}
    first = form.save(entry, **save)
    assert form.save(entry, **save) == first and len(form.saved) == 1
    assert first["decision"]["proposal_id"] == entry["id"] and first["affected"][0]["state"] == "settled"
    assert len(form.thread(entry)["entries"]) == 2


@pytest.mark.parametrize(
    ("refusal", "status", "says"),
    [
        (TaskApiError(409, repo_decisions.TAKEN), 422, repo_decisions.TAKEN),
        (TaskApiError(403, "Choose a repo you can push to."), 422, "Choose a repo you can push to."),
        (TaskApiError(500, "Private words?"), 502, ""),
    ],
)
def test_a_save_the_planner_refuses_leaves_nothing_in_the_room(
    form: Form, refusal: TaskApiError, status: int, says: str
) -> None:
    entry = form.post()
    form.ask(entry)
    form.refusal = refusal
    draft = form.read(entry)["draft"]["id"]
    assert says in form.save(entry, status=status, draft=draft, add=True)["detail"]
    assert form.thread(entry)["entries"] == [entry] and form.read(entry)["draft"]["id"] == draft
    form.refusal = None
    assert form.save(entry, draft=draft, add=True)["decision"]["decision_id"]


def test_a_repo_the_owner_can_no_longer_reach_refuses_the_save_and_does_not_call_the_thread_changed(
    form: Form, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = form.post()
    form.ask(entry)
    monkeypatch.setattr(repos, "check", AsyncMock(side_effect=errors.NotNow(repos.ACCESS)))
    answer = form.save(entry, status=422, draft=form.read(entry)["draft"]["id"], add=True)
    assert answer["detail"] == repos.ACCESS and not form.saved


def test_a_save_names_only_what_the_adr_agent_named(form: Form) -> None:
    entry = form.post()
    form.answer = {**ANSWER, "against_lines": [4]}
    form.ask(entry)
    draft = form.read(entry)["draft"]["id"]
    for named in ({"lines": [5]}, {"replaces": ["another"]}):
        assert form.save(entry, status=422, draft=draft, add=True, **named)["detail"] == decisions.NOT_NAMED
    assert form.save(entry, status=422, draft=draft, verdict="decline")["detail"] == decisions.OWN_WORDS
    assert form.save(entry, status=422, add=True, text="Ask.", why="Lost.")["detail"] == drafts.UNWRITTEN
    other = form.post()
    form.save(other, status=404, draft=draft)
    assert not form.saved


def test_a_reply_nobody_read_stops_a_save_before_the_planner(form: Form) -> None:
    entry = form.post()
    form.ask(entry)
    seen = entry["seq"]
    form.post(parent_id=entry["id"])
    answer = form.save(entry, status=409, draft=form.read(entry)["draft"]["id"], add=True, seen=seen)
    assert answer["detail"] == store.CHANGED and not form.saved


def test_a_decision_from_before_goes_into_the_adr_and_a_change_of_it_replaces_it_there(
    form: Form, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = form.post()
    old = form.save(entry, text="Ask the clerk.", why="Lost receipt.")["decision"]
    assert old["decision_id"] is None and old["title"] is None
    form.ask(old)
    draft = form.read(old)["draft"]["id"]
    assert form.save(old, status=422, draft=draft)["detail"] == decisions.IN_ROOM
    save = {"request_id": "add", "draft": draft, "add": True}
    made = form.save(old, **save)
    added, [before] = made["decision"], made["affected"]
    assert (added["text"], added["why"], added["rule"]) == (ANSWER["stands"], ANSWER["why"], ANSWER["rule"])
    assert (added["decision_id"], added["replaces_id"]) == (f"repo-{draft}", old["id"]) and added["provenance"]
    assert before == {**old, "replaced_by": added["id"]}, "a post keeps its words, and the new one replaces it"
    assert form.save(old, **save) == made and len(form.saved) == 1
    assert len(form.thread(entry)["entries"]) == 3, "the same save sent again adds no other decision"
    assert form.ask(added, status=409)["detail"] == decisions.IN_ADR
    assert form.ask(old, status=409)["detail"] == store.CHANGED

    current = {"id": f"repo-{draft}", "title": "Ask", "stands": "Ask.", "rule": "Ask.", "decided_at": "2026-12-01"}
    standing = repo_decisions.Standing("AGENTS.md", FILE, [current])
    monkeypatch.setattr(repo_decisions, "standing", lambda repo: standing)
    change = form.post(
        kind="proposal", alternative="Retry.", evidence="", parent_id=added["id"], replaces_id=added["id"]
    )
    form.ask(change)
    assert form.told[-1]["changes"] == 1
    replaced = form.save(change, draft=form.read(change)["draft"]["id"], add=True)["decision"]
    assert replaced["replaces_id"] == added["id"] and form.saved[-1]["replaces"] == [f"repo-{draft}"]


def test_a_comparison_needs_both_repos_and_a_stopped_one_is_no_longer_read(
    form: Form, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = form.post(), form.post(repo=LABELS["repo_name"], text="A label printed twice.")
    with db.session(Work.from_request(form.owner, "user")) as conn:
        root = store.compare(conn, form.owner, first["id"], second["id"], "pair")
    form.ask(root)
    assert [post["text"] for post in form.told[0]["thread"]] == [first["text"], second["text"], root["text"]]
    checked = AsyncMock(side_effect=lambda scope: scope)
    monkeypatch.setattr(repos, "check", checked)
    form.read(root)
    assert [call.args[0]["repo_name"] for call in checked.await_args_list] == [REPO, LABELS["repo_name"]]
    assert form.http.post(f"{URL}/comparisons/{root['id']}/stop").status_code == 200
    stopped = form.read(root)
    assert stopped["problem"] == store.STOPPED and stopped["adds"] and stopped["draft"]


def test_nobody_else_reads_or_asks_for_a_draft(form: Form) -> None:
    entry = form.post()
    form.ask(entry)
    form.http.headers.update({"X-MH-Actor": f"admin-{uuid4().hex}@example.org", "X-MH-Role": "admin"})
    path = f"{URL}/entries/{entry['id']}"
    assert form.http.get(f"{path}/draft").status_code == 404
    assert form.http.post(f"{path}/draft", json={"request_id": "other", "model": MODEL}).status_code == 404
    ruling = {"request_id": "other", "seen": entry["seq"], "text": "Ask.", "why": "Lost."}
    assert form.http.post(f"{path}/decision", json=ruling).status_code == 404


def test_every_step_of_an_ask_tells_the_console(form: Form) -> None:
    announce = changes.announce
    assert isinstance(announce, AsyncMock)
    entry = form.post()
    announce.reset_mock()
    before = form.http.get(f"{URL}/room").json()["revision"]
    form.ask(entry)
    assert form.http.get(f"{URL}/room").json()["revision"] == before + 2 and announce.await_count == 2


def test_a_console_from_before_still_settles_a_proposal(form: Form) -> None:
    entry = form.http.post(f"{URL}/entries", json=PROPOSAL).json()
    ruling = {"request_id": "old", "verdict": "decline", "text": "Not now.", "why": "Rare.", "seen": entry["seq"]}
    answer = form.http.post(f"{URL}/proposals/{entry['id']}/decision", json=ruling)
    assert answer.json()["decision"]["state"] == "declined"
