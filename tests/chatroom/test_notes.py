"""A note follows one live, consenting start, even if the task runs again under the same ID."""

import asyncio
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from psycopg import Connection

from meta_harness import clients, code_hosts, errors, migrations, owners, passes
from meta_harness.call_provenance import CallProvenance
from meta_harness.chatroom import agents, changes, jobs, model, notes, reports, repos, tools, voices
from meta_harness.events import pages
from meta_harness.events.client import new_event, stable_event_id
from meta_harness.outbound import credentials
from meta_harness.planner import store as goals
from meta_harness.run_service import run_provenance
from meta_harness.tasks import store as tasks
from meta_harness.tasks.service import create_app
from meta_harness.work import Work

pytestmark = pytest.mark.db
REPO = "kite/tickets"
ABOUT = {"id": 12, "full_name": REPO, "owner": {"id": 9}, "visibility": "private"}
OPERATOR = "operator@example.org"
SECRET = "ghp_" + "x" * 36


def wrote(answer: dict, call: str = "a") -> tuple[dict, CallProvenance]:
    """An architect's answer with the model call that wrote it, as model.ask returns them."""
    return answer, CallProvenance(call * 32, "anthropic", "claude-haiku-4-5-20251001", "claude:claude-haiku-4-5")


class Records:
    """The service clients see only the goal owner's records. No test calls a service or the code host."""

    def __init__(self, conn: Connection) -> None:
        self.owner = f"nell-{uuid4().hex}@example.org"
        self.work = Work.as_user(self.owner)
        conn.execute(
            "INSERT INTO planner.console_user(email, invited_by, status) VALUES (%s, 'test', 'active')", (self.owner,)
        )
        self.goal = goals.create(conn, OPERATOR, goals.NewGoal("Print once", [REPO], None, owner=self.owner))
        self.goal["acts_as"] = OPERATOR
        self.task, _ = tasks.create(
            conn,
            OPERATOR,
            tasks.NewTask(f"issue:{uuid4().hex}", REPO, "bug", 0, "Print once", "", [], goal_id=self.goal["id"]),
            internal=True,
        )
        self.task_id = self.task["id"]
        self.run_id = f"{self.task_id}:run-1"
        conn.execute("UPDATE tasks.task SET name = 'Receipt' WHERE id = %s", (self.task_id,))
        self.task, _ = tasks.set_status(conn, self.task_id, "running")
        conn.execute(
            "INSERT INTO chatroom.chat_room(owner,enabled,enabled_at,generation,confirmed_model) "
            "VALUES (%s,true,now()-interval '1 minute',1,'speaker')",
            (self.owner,),
        )
        for seat, name, voice in zip(voices.SEATS, ("Pip", "Snip", "Quill", "Flint"), voices.VOICES, strict=True):
            conn.execute(
                "INSERT INTO chatroom.chat_seat(owner, seat, name, voice) VALUES (%s,%s,%s,%s)",
                (self.owner, seat, name, voice),
            )
        self.history: list[dict] = []
        self.reads: list[int] = []
        self.scope = repos.scope_of(ABOUT)
        self.at = datetime.now(UTC) - timedelta(seconds=30)

    def service(self, *, strict: bool) -> "Records":
        assert strict and owners.asking() == self.owner
        return self

    def get(self, key: str) -> dict:
        return {self.task_id: self.task, self.goal["id"]: self.goal}[key]

    def events(self, source: str) -> "Records":
        assert source == "chatroom" and owners.asking() == self.owner
        return self

    def read(self, after: int, limit: int, **filters: str) -> dict:
        self.reads.append(after)
        return {
            "events": [
                e
                for e in self.history
                if e["position"] > after and all(e[k] in v.split(",") for k, v in filters.items())
            ][:limit]
        }

    def close(self) -> None:
        pass

    async def resolve(self, name: str) -> dict:
        assert owners.asking() == self.owner and name == REPO
        return self.scope

    def add(self, kind: str, payload: dict) -> dict:
        self.at += timedelta(seconds=1)
        event = new_event(
            kind,
            "run",
            payload,
            time_utc=self.at.isoformat(),
            position=len(self.history) + 1,
            task_id=self.task_id,
            run_id=self.run_id,
        )
        self.history.append(event)
        return event

    def start(self, kind: str = "task", template: str = "repo-task-v7") -> str:
        origin = run_provenance.TaskOrigin(
            self.task_id,
            self.goal["id"],
            self.task["external_ref"],
            task_type=self.task["task_type"],
            repo=self.task["repo"],
            retries=self.task["retries"],
        )
        made = run_provenance.build(origin, self.run_id, kind, "sample-model", template)
        self.add("run_provenance", made)["event_id"] = stable_event_id(self.run_id, "run_provenance", made["workflow"])
        start = self.add(
            "run_prompt", {"kind": kind, "template": template, "run_id": self.run_id, "prompt": "Private prompt"}
        )
        start["event_id"] = stable_event_id(self.run_id, "run_prompt", made["workflow"])
        return start["event_id"]

    def answer(self, n: int) -> dict:
        """The run's nth model call answers. Returns the call as its event names it."""
        call = {
            "request_id": str(n) * 32,
            "provider": "anthropic",
            "model_version": "claude-haiku-4-5-20251001",
            "served_by": "claude:claude-haiku-4-5",
            "response_id": f"msg_{n}",
            "fell_back": False,
            "at": self.at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        self.add("model_call", {"turn": n, "engine": "claude", "model": "claude-haiku-4-5", **call})
        return call

    def end(self) -> dict:
        return self.add("attempt_finished", {"attempt": 1, "candidate": "sample-model"})

    def ask_for_rules(self, **ask: object) -> dict:
        """Muxxy asks the run to write rules. In production this follows the run's prompt, as it does here."""
        about = {"run_id": self.run_id, "file": "AGENTS.md", "missing": False, "learned": [], "standard": []}
        return self.add("guidance_write_asked", about | ask)

    def opened(self, conn: Connection) -> dict:
        """The task's pull request opens. Returns what a summary the run wrote for it says besides its text."""
        conn.execute("UPDATE tasks.task SET pr_url = 'pr:123' WHERE id = %s", (self.task_id,))
        self.task = tasks.get(conn, self.task_id)
        return {"source": "run", "pr_url": "pr:123"}

    def planning(self, conn: Connection, kind: str) -> None:
        conn.execute("UPDATE tasks.task SET task_type = 'plan', kind = %s WHERE id = %s", (kind, self.task_id))
        self.task = tasks.get(conn, self.task_id)

    async def offer(self) -> dict:
        return await notes.offer(self.task_id, self.run_id, REPO)

    async def send(self, start: str, text: str = "One order printed twice.") -> str | None:
        return await notes.receive(self.task_id, self.run_id, start, 1, text)


@pytest.fixture
def records(conn: Connection, monkeypatch: pytest.MonkeyPatch) -> Iterator[Records]:
    migrations.apply(conn)
    with Work.for_deployment("worker handoff").run():
        records = Records(conn)

        async def about(host: code_hosts.GitHub, name: str) -> dict:
            assert host.acts_as == OPERATOR and name == REPO
            return ABOUT

        monkeypatch.setattr(clients, "tasks", records.service)
        monkeypatch.setattr(clients, "planner", records.service)
        monkeypatch.setattr(clients, "events", records.events)
        monkeypatch.setattr(repos, "resolve", records.resolve)
        monkeypatch.setattr(code_hosts.GitHub, "about", about)
        yield records


async def test_one_redacted_note_per_start_and_one_turn_even_on_repeated_wakes(
    records: Records, conn: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = records.start()
    assert await records.offer() == await records.offer() == {"start_event_id": start, "generation": 1}
    assert owners.asking() is None
    calls = [records.send(start, f"Receipt {SECRET}") for _ in range(2)]
    assert set(await asyncio.gather(*calls)) == {records.owner, None}
    assert not await records.send(start, "Replace this")
    assert conn.execute("SELECT text FROM chatroom.chat_note WHERE owner = %s", (records.owner,)).fetchall() == [
        ("Receipt [redacted]",)
    ]
    ask = AsyncMock(return_value=wrote({"signal": "routine", "tool": "quiet"}))
    monkeypatch.setattr(model, "ask", ask)
    monkeypatch.setattr(model, "status", lambda _: {"problem": None, "model": "speaker"})
    with records.work.run():
        await agents.run(records.owner, "user")
        assert not ask.called
        file = records.add("file_changed", {"path": "tickets.py"})
        await agents.run(records.owner, "user")
        await agents.run(records.owner, "user")
    assert ask.await_count == 1
    prompt = json.loads(ask.call_args.args[4])
    assert prompt["turn"] == "note" and prompt["note"] == "Receipt [redacted]"
    assert prompt["sources"][0]["path"] == file["payload"]["path"]
    assert "Private prompt" not in str(prompt)
    assert not await records.send(start)
    assert conn.execute(
        "SELECT n.text,t.source_key,t.outcome FROM chatroom.chat_note n JOIN chatroom.chat_turn t "
        "USING(owner,start_event_id) WHERE owner = %s",
        (records.owner,),
    ).fetchall() == [(None, start, "quiet")]


async def test_invalid_or_unchecked_input_never_takes_the_one_place(
    records: Records, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    start = records.start()
    assert await records.offer()
    for text in ("", " \n", "\x00", "\ud800", "a" * 301):
        assert not await records.send(start, text)

    def broken(text: str) -> None:
        raise ValueError(text)

    with monkeypatch.context() as patch:
        patch.setattr(credentials, "redact", broken)
        assert not await records.send(start, "secret scanner input")
    assert "secret scanner input" not in caplog.text
    assert await records.send(start, "a" * 300) == records.owner


@pytest.mark.parametrize(
    "why", ["blank", "system", "missing", "deprovisioned", "off", "seats", "multi", "reads", "unrelated", "ended"]
)
async def test_ineligible_task_never_reaches_event_or_repo_reads(records: Records, conn: Connection, why: str) -> None:
    records.start()
    if why in ("blank", "system", "missing"):
        conn.execute(
            "UPDATE planner.goal SET owner = %s WHERE id = %s", ("  " if why == "blank" else why, records.goal["id"])
        )
    elif why == "deprovisioned":
        conn.execute("UPDATE planner.console_user SET status = 'deprovisioned' WHERE email = %s", (records.owner,))
    elif why == "off":
        conn.execute("UPDATE chatroom.chat_room SET enabled = false WHERE owner = %s", (records.owner,))
    elif why == "seats":
        conn.execute("DELETE FROM chatroom.chat_seat WHERE owner = %s AND seat = 4", (records.owner,))
    elif why == "multi":
        conn.execute(
            "UPDATE planner.goal SET repos = array_append(repos, 'kite/labels') WHERE id = %s", (records.goal["id"],)
        )
    elif why == "reads":
        conn.execute("UPDATE tasks.task SET reads = ARRAY['kite/labels'] WHERE id = %s", (records.task_id,))
    elif why == "unrelated":
        conn.execute("UPDATE tasks.task SET repo = 'kite/labels' WHERE id = %s", (records.task_id,))
    else:
        conn.execute("UPDATE tasks.task SET status = 'closed' WHERE id = %s", (records.task_id,))
    assert await records.offer() == {}
    assert not records.reads


@pytest.mark.parametrize(
    "why",
    [
        "plan",
        "security",
        "other_owner",
        "other_repo",
        "finished",
        "ambiguous",
        "old",
        "different_host",
        "wrong_issue",
        "wrong_start",
        "wrong_origin",
        "wrong_workflow",
        "wrong_candidate",
    ],
)
async def test_offer_needs_a_unique_eligible_start_and_the_original_scope(
    records: Records, conn: Connection, why: str
) -> None:
    if why == "old":
        records.at -= timedelta(minutes=2)
    if why == "security":
        records.start("review", "security-v2")
    else:
        records.start()
    if why == "plan":
        records.task["task_type"] = "plan"
    elif why == "other_owner":
        records.goal["owner"] = OPERATOR
    elif why == "other_repo":
        records.history[0]["payload"]["repo"] = "kite/labels"
    elif why == "finished":
        records.end()
    elif why == "ambiguous":
        records.task["retries"] += 1
        conn.execute("UPDATE tasks.task SET retries = 1 WHERE id = %s", (records.task_id,))
        records.start()
    elif why == "different_host":
        records.scope["repo_id"] = "github:13"
    elif why == "wrong_issue":
        records.history[0]["payload"]["issue"] = "another issue"
    elif why == "wrong_start":
        records.history[1]["event_id"] = str(uuid4())
    elif why == "wrong_origin":
        records.history[0]["event_id"] = str(uuid4())
    elif why == "wrong_workflow":
        records.history[0]["payload"]["workflow"] = 2
    elif why == "wrong_candidate":
        records.history[0]["payload"]["candidate"] = ""
    assert await records.offer() == {}
    assert not conn.execute("SELECT 1 FROM chatroom.chat_run WHERE owner = %s", (records.owner,)).fetchone()


async def test_delivery_is_bound_to_owner_start_and_generation(records: Records, conn: Connection) -> None:
    start = records.start()
    assert not await records.send(start)
    as_operator = Work.for_deployment("worker handoff").acting(OPERATOR)
    for caller in (records.work, Work.as_user(" "), Work.for_goal(records.goal), as_operator):
        with caller.run():
            assert not await records.offer()
    assert await records.offer()
    assert not await records.send("unknown")
    assert not await notes.receive(records.task_id, "other", start, 1, "Wrong run")
    assert not await notes.receive(records.task_id, records.run_id, start, 2, "Wrong generation")
    records.scope["visibility"] = "public"
    assert not await records.send(start)
    assert not await records.offer()
    records.scope["visibility"] = "private"
    conn.execute("UPDATE chatroom.chat_room SET generation = generation + 2 WHERE owner = %s", (records.owner,))
    assert not await records.send(start)
    assert not await records.offer()


async def test_offer_uses_the_task_apis_actual_fields(records: Records, conn: Connection) -> None:
    """Read a retry through the in-process Task API, including its status, type and extra reads."""
    conn.execute("UPDATE tasks.task SET retries = 1 WHERE id = %s", (records.task_id,))
    app = create_app(records, caller_keys={}, service_keys={"test-key": "chatroom"})
    with TestClient(app) as client, records.work.run():
        response = client.get(
            f"/v1/tasks/{records.task_id}", headers={"Authorization": "Bearer test-key", **owners.for_headers()}
        )
        assert response.status_code == 200, response.text
        records.task = response.json()
    assert (records.task["task_type"], records.task["reads"], records.task["retries"]) == ("bug", [], 1)
    start = records.start()
    assert (await records.offer())["start_event_id"] == start
    assert await records.send(start) == records.owner


@pytest.mark.parametrize(
    ("kind", "run_kind", "template"),
    [
        ("", "task", "repo-task-v7"),
        ("", "task", "plan-review-v1"),
        ("plan_review", "task", "plan-v1"),
        ("plan_review", "task", "document-review-v1"),
        ("document_review", "review", "document-review-v1"),
        ("document_review", "review", "review-v9"),
        ("document_fix", "task", "plan-v1"),
    ],
)
async def test_planning_requires_the_matching_task_and_prompt(
    records: Records, conn: Connection, kind: str, run_kind: str, template: str
) -> None:
    records.planning(conn, kind)
    records.start(run_kind, template)
    assert not await records.offer()


async def test_planner_can_cite_only_the_latest_summary_and_gaps_during_its_attempt(
    records: Records, conn: Connection
) -> None:
    records.planning(conn, "")
    start = records.start("task", "plan-v1")
    assert await records.offer()
    records.add("file_changed", {"path": "ignore.py"})
    records.add("review_submitted", {"findings": [{"body": "Not the planner's finding."}]})
    records.add("issue_drafted", {"body": "Private draft."})
    assert await records.send(start) == records.owner
    with records.work.run():
        assert not await notes.evidence(records.owner, start)
        records.add("plan_summarized", {"summary": "Superseded."})
        final = records.add(
            "plan_summarized",
            {
                "summary": f"Store receipts. {SECRET}",
                "gaps": ["", "Retention?", "Retention?"],
                "choices": [{"options": ["Private option."]}],
                "notes": ["Private steps."],
            },
        )
        records.end()
        records.add("plan_summarized", {"summary": "After the attempt."})
        summary, gap = await notes.evidence(records.owner, start)
    assert summary["text"] == "Store receipts. [redacted]"
    assert gap["text"] == "Open gap: Retention?"
    assert summary["event_id"] == gap["event_id"] == final["event_id"]
    assert summary["path"] == gap["path"] == ""
    assert summary["role"] == gap["role"] == "planner"


@pytest.mark.parametrize("finish", ["attempt", "refreshed", "closed", "closed_without_event"])
async def test_final_review_note_can_follow_the_end_but_not_open_a_new_offer(
    records: Records, conn: Connection, finish: str
) -> None:
    start = records.start("review", "review-v9")
    assert await records.offer()
    records.add("review_submitted", {"findings": [{"path": "empty.py"}, {"body": "Print only once."}]})
    if finish != "closed_without_event":
        records.end()
    if finish.startswith("closed"):
        records.task, _ = tasks.set_status(conn, records.task_id, "closed")
    if finish in ("refreshed", "closed"):
        with records.work.run():
            await notes.refresh(records.owner)
    assert not await records.offer()
    assert await records.send(start) == records.owner
    assert not await records.send(start)
    with records.work.run():
        assert not notes.active(records.owner)
        [source] = await notes.evidence(records.owner, start)
        assert source["text"] == "Print only once." and source["role"] == "reviewer"


async def test_task_can_finish_and_refresh_during_delivery(
    records: Records, conn: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = records.start()
    assert await records.offer()

    async def finish(scope: dict) -> None:
        records.end()
        records.task, _ = tasks.set_status(conn, records.task_id, "closed")
        await notes.refresh(records.owner)

    monkeypatch.setattr(repos, "check", finish)
    assert await records.send(start) == records.owner


@pytest.mark.parametrize("finish", ["attempt", "closed", "refreshed", "closed_without_event"])
async def test_delivery_grace_is_bounded_even_before_refresh_or_after_a_later_closure(
    records: Records, conn: Connection, finish: str
) -> None:
    conn.execute(
        "UPDATE chatroom.chat_room SET enabled_at = now()-interval '1 hour' WHERE owner = %s", (records.owner,)
    )
    records.at -= timedelta(minutes=3)
    start = records.start()
    assert await records.offer()
    if finish != "closed_without_event":
        records.end()
    if finish == "closed":
        records.task, _ = tasks.set_status(conn, records.task_id, "closed")
    elif finish == "closed_without_event":
        conn.execute(
            "UPDATE tasks.task SET status = 'closed', status_changed_at = now()-interval '3 minutes' WHERE id = %s",
            (records.task_id,),
        )
        records.task = tasks.get(conn, records.task_id)
    elif finish == "refreshed":
        with records.work.run():
            await notes.refresh(records.owner)
    assert not await records.send(start)


@pytest.mark.parametrize("change", ["retry", "new_start", "wrong_end", "consent", "scope", "owner", "reads", "cancel"])
async def test_grace_does_not_admit_a_stale_or_changed_attempt(records: Records, conn: Connection, change: str) -> None:
    start = records.start()
    assert await records.offer()
    end = records.end()
    if change in ("retry", "new_start"):
        conn.execute("UPDATE tasks.task SET retries = 1 WHERE id = %s", (records.task_id,))
        records.task = tasks.get(conn, records.task_id)
        if change == "new_start":
            records.start()
            assert await records.offer()
    elif change == "wrong_end":
        end["payload"]["candidate"] = "other-model"
    elif change == "consent":
        conn.execute("UPDATE chatroom.chat_room SET generation = generation + 2 WHERE owner = %s", (records.owner,))
    elif change == "scope":
        records.scope["visibility"] = "public"
    elif change == "owner":
        conn.execute("UPDATE planner.goal SET owner = %s WHERE id = %s", (OPERATOR, records.goal["id"]))
    elif change == "reads":
        conn.execute("UPDATE tasks.task SET reads = ARRAY['kite/labels'] WHERE id = %s", (records.task_id,))
    elif change == "cancel":
        records.task, _ = tasks.set_status(conn, records.task_id, "canceled")
    assert not await records.send(start)
    assert not conn.execute("SELECT 1 FROM chatroom.chat_note WHERE owner = %s", (records.owner,)).fetchone()


async def test_a_late_finding_must_have_been_recorded_during_the_review(records: Records) -> None:
    start = records.start("review", "review-v9")
    assert await records.offer() and await records.send(start)
    records.add("file_changed", {"path": "not-a-finding.py"})
    recorded = records.at
    records.end()
    records.task["pr_url"] = "pr:123"
    records.add("pull_request_summary", {"source": "run", "pr_url": "pr:123", "text": "Not a finding."})
    records.add("review_submitted", {"findings": [{"body": "After the review."}]})
    with records.work.run():
        assert not await notes.evidence(records.owner, start)
        finding = {"body": "a" * 286 + " " + SECRET}
        late = records.add("review_submitted", {"findings": [finding]})
        late["time_utc"] = recorded.isoformat()
        [source] = await notes.evidence(records.owner, start)
        assert source["path"] == "" and source["text"].endswith(" [redacted]")
        assert source["event_id"] == late["event_id"]


async def test_consent_can_change_during_the_host_check(
    records: Records, conn: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = records.start()
    assert await records.offer()

    async def revoke(scope: dict) -> None:
        conn.execute("UPDATE chatroom.chat_room SET enabled = false WHERE owner = %s", (records.owner,))

    monkeypatch.setattr(repos, "check", revoke)
    assert not await records.send(start)
    assert not conn.execute("SELECT 1 FROM chatroom.chat_note WHERE owner = %s", (records.owner,)).fetchone()


async def test_reused_run_id_keeps_each_attempt_and_its_sources_separate_across_pages(
    records: Records, conn: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pages, "PAGE", 2)
    first = records.start()
    assert await records.offer() and await records.send(first)
    file = records.add("file_changed", {"path": "first.py"})
    records.end()
    records.task["retries"] = 1
    conn.execute("UPDATE tasks.task SET retries = 1 WHERE id = %s", (records.task_id,))
    second = records.start("review", "review-v9")
    assert (await records.offer())["start_event_id"] == second
    assert await records.send(second)
    records.add("pull_request_summary", {"source": "run", "text": "Late first.py summary."})
    records.add("file_changed", {"path": "wrong.py"})
    review = records.add("review_submitted", {"findings": [{"path": "second.py", "body": f"Check {SECRET}."}]})
    records.add("review_submitted", review["payload"])
    with records.work.run():
        [worker] = await notes.evidence(records.owner, first)
        assert worker["event_id"] == file["event_id"] and worker["path"] == "first.py"
        [reviewer] = await notes.evidence(records.owner, second)
        assert reviewer["event_id"] == review["event_id"] and reviewer["text"] == "Check [redacted]."
        assert reviewer["path"] == "second.py" and reviewer["role"] == "reviewer"
        assert reviewer["goal_id"] == records.goal["id"] and reviewer["issue"] == records.task["external_ref"]
        assert reviewer["model"] == "sample-model" and reviewer["at"] == review["time_utc"]
        assert reviewer["task_id"] == records.task_id and reviewer["run_id"] == records.run_id
        assert max(records.reads) >= 8
        await notes.refresh(records.owner)
        assert notes.active(records.owner) == [{"id": records.task_id, "title": "Receipt", "repo": REPO}]
        records.end()
        await notes.refresh(records.owner)
        assert not notes.active(records.owner)
    assert not await notes.evidence(records.owner, first)


async def test_each_record_names_the_last_model_call_answered_before_it(records: Records, conn: Connection) -> None:
    start = records.start()
    assert await records.offer() and await records.send(start)
    records.add("file_changed", {"path": "before.py"})
    first = records.answer(1)
    during = records.at
    second = records.answer(2)
    records.add("model_call", {"turn": 3, "error": "The provider failed.", **first, "request_id": "f" * 32})
    records.add("file_changed", {"path": "second.py"})
    # The event service can receive an event late. The time it was recorded decides.
    records.add("file_changed", {"path": "first.py"})["time_utc"] = during.isoformat()
    third = records.answer(3)
    records.end()
    records.add("pull_request_summary", {**records.opened(conn), "text": "Prints once."})
    with records.work.run():
        found = await notes.evidence(records.owner, start)
        assert {s["path"]: s.get("call") for s in found} == {
            "before.py": None,
            "second.py": second,
            "first.py": first,
            "": third,
        }
        # A retry under the same run ID has made no call yet, so its record names none of the earlier attempt's.
        conn.execute("UPDATE tasks.task SET retries = 1, status = 'running' WHERE id = %s", (records.task_id,))
        records.task = tasks.get(conn, records.task_id)
    retry = records.start()
    assert await records.offer() and await records.send(retry)
    records.add("file_changed", {"path": "retry.py"})
    with records.work.run():
        [source] = await notes.evidence(records.owner, retry)
    assert source["path"] == "retry.py" and "call" not in source


async def test_recheck_blocks_a_changed_source_or_lost_access(
    records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = records.start()
    assert await records.offer() and await records.send(start)
    records.add("file_changed", {"path": "check.py"})
    records.end()
    records.task["pr_url"] = "pr:123"
    summary = {"source": "run", "pr_url": records.task["pr_url"], "fix_round": 0}
    records.add("pull_request_summary", {**summary, "source": "files", "text": "check.py is a fallback"})
    records.add("pull_request_summary", {**summary, "pr_url": "pr:456", "text": "Other check.py"})
    records.add("pull_request_summary", {**summary, "text": "No path here."})
    records.add("pull_request_summary", {**summary, "text": "Wrong path: lib/check.py."})
    records.add("pull_request_summary", {**summary, "text": "Changed check.py"})
    with records.work.run():
        items = await notes.evidence(records.owner, start)
        assert [(s["path"], s["text"]) for s in items] == [
            ("check.py", "check.py"),
            ("", "No path here."),
            ("", "Wrong path: lib/check.py."),
            ("check.py", "Changed check.py"),
        ]
        prompt, _ = tools.Invitation([], None, "note", items).request()
        assert [s["number"] for s in json.loads(prompt)["sources"]] == [1, 2, 3, 4]
        records.task["reads"] = ["kite/labels"]
        assert not await notes.evidence(records.owner, start)
        records.task["reads"] = []
        records.history[0]["payload"]["candidate"] = "changed"
        assert not await notes.evidence(records.owner, start)
        records.history[0]["payload"]["candidate"] = "sample-model"
        monkeypatch.setattr(repos, "resolve", AsyncMock(side_effect=errors.NotNow()))
        assert not await notes.evidence(records.owner, start)


@pytest.mark.parametrize(("status", "retries"), [("closed", 0), ("running", 1)])
async def test_task_ending_expires_presence_without_an_end_event(
    records: Records, conn: Connection, status: str, retries: int
) -> None:
    records.start()
    assert await records.offer()
    with Work.as_user("other@example.org", "admin").run():
        assert not notes.active(records.owner)
    with records.work.run():
        assert notes.active(records.owner)
        conn.execute(
            "UPDATE tasks.task SET status = %s, retries = %s WHERE id = %s", (status, retries, records.task_id)
        )
        assert not notes.active(records.owner)
        await notes.refresh(records.owner)
        await notes.refresh(records.owner)
    assert conn.execute(
        "SELECT ended_at IS NOT NULL FROM chatroom.chat_run WHERE owner = %s", (records.owner,)
    ).fetchall() == [(True,)]


async def test_a_reassigned_task_cannot_bring_a_run_to_another_room(records: Records, conn: Connection) -> None:
    start = records.start()
    assert await records.offer() and await records.send(start)
    records.add("file_changed", {"path": "private.py"})
    conn.execute("UPDATE planner.goal SET owner = %s WHERE id = %s", (OPERATOR, records.goal["id"]))
    with records.work.run():
        assert not notes.active(records.owner)
        assert not await notes.evidence(records.owner, start)
    with Work.as_user(OPERATOR, "admin").run():
        assert not notes.active(OPERATOR)
        assert not await notes.evidence(OPERATOR, start)


@pytest.fixture
def listening(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    ask = AsyncMock(return_value=wrote({"signal": "routine", "tool": "quiet"}))
    monkeypatch.setattr(model, "ask", ask)
    monkeypatch.setattr(model, "status", lambda _: {"problem": None, "model": "speaker", "day": {}, "month": {}})
    monkeypatch.setattr(changes, "announce", AsyncMock())
    return ask


async def test_planning_can_raise_a_tradeoff_then_a_summary_before_the_attempt_ends(
    records: Records, conn: Connection, listening: AsyncMock
) -> None:
    records.planning(conn, "")
    records.start("task", "plan-v1")
    assert await records.offer()
    wake = passes.Woken(tasks=frozenset({records.task_id}))
    records.add("issue_drafted", {"body": "Private draft."})
    records.add("issue_planned", {"ref": "a", "decision": "keep", "reason": "Unchanged."})
    await jobs.follow(wake)
    listening.assert_not_awaited()
    records.add("issue_planned", {"ref": "a", "decision": "split", "reason": "Separate storage from printing."})
    await jobs.follow(wake)
    listening.assert_awaited_once()
    records.add("plan_summarized", {"summary": "Persist the receipt before printing."})
    await jobs.follow(wake)
    await jobs.follow(wake)
    decision, summary = listening.await_args_list
    assert "Separate storage from printing." in decision.args[4]
    assert "Persist the receipt before printing." in summary.args[4]
    assert "Private draft" not in str(listening.await_args_list)


@pytest.mark.parametrize(
    ("files", "text", "path"),
    [
        (["api/receipt.py"], "Keep the receipt ID in api/receipt.py.", "api/receipt.py"),
        (["api/receipt.py"], "Check receipt.py.", None),
        ([], "Keep the receipt ID across retries.", None),
    ],
)
async def test_summary_after_presence_ends_requires_a_run_authored_report_for_the_same_pull(
    records: Records, conn: Connection, listening: AsyncMock, files: list[str], text: str, path: str | None
) -> None:
    records.start()
    assert await records.offer()
    wake = passes.Woken(tasks=frozenset({records.task_id}))
    for file in files:
        records.add("file_changed", {"path": file})
    records.end()
    await jobs.follow(wake)
    with records.work.run():
        assert not notes.active(records.owner)
        assert agents.status(records.owner)["activity"] == "no_report"
    summary = {**records.opened(conn), "text": text}
    records.add("pull_request_summary", {**summary, "pr_url": "pr:456"})
    records.add("pull_request_summary", {**summary, "source": "files"})
    records.add("pull_request_summary", {**summary, "text": " "})
    await jobs.follow(wake)
    listening.assert_not_awaited()
    records.add("pull_request_summary", summary)
    await jobs.follow(wake)
    await jobs.follow(wake)
    listening.assert_awaited_once()
    [source] = json.loads(listening.call_args.args[4])["sources"]
    assert source["text"] == text and source.get("path") == path
    with records.work.run():
        assert agents.status(records.owner)["activity"] == "quiet"


async def test_a_change_to_the_rules_muxxy_asked_for_is_one_report_with_each_rule_and_its_origin(
    records: Records, conn: Connection, listening: AsyncMock
) -> None:
    start = records.start()
    assert await records.offer()
    wake = passes.Woken(tasks=frozenset({records.task_id}))
    learned = [
        {"text": "Run make check.", "tasks": ["t-3"]},
        {"text": f"Keep receipts. {SECRET}", "tasks": ["t-4", "t-5", "t-6", "t-7", "t-8"]},
    ]
    ask = records.ask_for_rules(missing=True, learned=learned, standard=["Do the whole task.", "Reuse code."])
    records.add("file_changed", {"path": "receipt.py"})
    await jobs.follow(wake)
    listening.assert_not_awaited()
    file = records.add("file_changed", {"path": "AGENTS.md"})
    await jobs.follow(wake)
    await jobs.follow(wake)
    listening.assert_awaited_once()
    changed = "The worker changed the repository's rules in AGENTS.md."
    said = [
        changed,
        "The repository had no AGENTS.md or CLAUDE.md. Muxxy asked the worker to add a short AGENTS.md.",
        "Rule learned from task t-3: Run make check.",
        "Rule learned from tasks t-4, t-5, t-6 and 2 more: Keep receipts. [redacted]",
        "Muxxy asked the worker to add 2 of its standard design and scope rules where AGENTS.md lacks them.",
    ]
    prompt = json.loads(listening.call_args.args[4])
    assert prompt["note"] == changed
    assert [source["text"] for source in prompt["sources"]] == said

    records.end()
    lines = "Prints once.\n\n- Added AGENTS.md with two rules.\n- See MY_AGENTS.md.\n- Muxxy asked for `AGENTS.md`."
    summary = records.add("pull_request_summary", {**records.opened(conn), "text": lines})
    assert await records.send(start)
    with records.work.run():
        found = await notes.evidence(records.owner, start, report_key=stable_event_id(start, "rules"))
        assert [s["text"] for s in found] == [*said, "- Added AGENTS.md with two rules. - Muxxy asked for `AGENTS.md`."]
        assert [s["event_id"] for s in found] == [file["event_id"], *[ask["event_id"]] * 4, summary["event_id"]]
        assert {s["path"] for s in found} == {"AGENTS.md"}
        private = await notes.evidence(records.owner, start)
    assert [(s["path"], s["text"]) for s in private[:2]] == [("receipt.py", "receipt.py"), ("AGENTS.md", changed)]
    await jobs.follow(wake)
    assert listening.await_count == 2, "the note has its own turn, and the rules are never reported twice"


@pytest.mark.parametrize(
    ("path", "counts"),
    [
        ("AGENTS.md", True),
        ("CLAUDE.md", True),
        ("console/AGENTS.md", True),
        ("MY_AGENTS.md", False),
        ("AGENTS.md.bak", False),
        ("AGENTS.md/receipt.py", False),
    ],
)
async def test_rules_changed_unasked_wait_for_the_workers_own_summary(
    records: Records, conn: Connection, path: str, counts: bool
) -> None:
    start = records.start()
    assert await records.offer()
    file = records.add("file_changed", {"path": path})
    records.end()
    summary = {**records.opened(conn), "text": f"Prints once.\nSays in {path} to keep receipts."}
    records.add("pull_request_summary", {**summary, "pr_url": "pr:456"})
    records.add("pull_request_summary", {**summary, "source": "files"})
    key = stable_event_id(start, "rules")
    with records.work.run():
        assert not await notes.evidence(records.owner, start, report_key=key)
        own = records.add("pull_request_summary", summary)
        found = await notes.evidence(records.owner, start, report_key=key)
    changed = (path, f"The worker changed the repository's rules in {path}.", file["event_id"])
    said = (path, f"Says in {path} to keep receipts.", own["event_id"])
    assert [(s["path"], s["text"], s["event_id"]) for s in found] == ([changed, said] if counts else [])


async def test_rules_written_through_the_shell_are_reported_once_the_summary_arrives(
    records: Records, conn: Connection
) -> None:
    start = records.start()
    assert await records.offer()
    ask = records.ask_for_rules(file="CLAUDE.md", learned=[{"text": "Run make check.", "tasks": []}])
    records.end()
    key = stable_event_id(start, "rules")
    with records.work.run():
        assert not await notes.evidence(records.owner, start, report_key=key)
        records.add("pull_request_summary", {**records.opened(conn), "text": "Prints once."})
        found = await notes.evidence(records.owner, start, report_key=key)
    assert [(s["path"], s["text"], s["event_id"]) for s in found] == [
        ("CLAUDE.md", "Muxxy asked the worker to write the repository's rules in CLAUDE.md.", ask["event_id"]),
        ("CLAUDE.md", "Rule learned from earlier work: Run make check.", ask["event_id"]),
    ]


async def test_rules_people_decided_are_reported_with_the_name_of_each_decision(
    records: Records, conn: Connection
) -> None:
    start = records.start()
    assert await records.offer()
    decided = [{"id": "d-1", "title": "Receipts stay", "text": "Keep every receipt."}]
    learned = [{"text": "Run make check.", "tasks": ["t-3"]}]
    records.ask_for_rules(learned=learned, decisions=decided)
    records.end()
    records.add("pull_request_summary", {**records.opened(conn), "text": "Prints once."})
    with records.work.run():
        found = await notes.evidence(records.owner, start, report_key=stable_event_id(start, "rules"))
    assert [source["text"] for source in found[1:]] == [
        'Rule from the decision "Receipts stay": Keep every receipt.',
        "Rule learned from task t-3: Run make check.",
    ]


def test_a_completed_step_backed_by_a_rules_file_says_the_rules_changed() -> None:
    def event(kind: str, payload: dict) -> dict:
        return {"event_type": kind, "payload": payload}

    done = event("plan_updated", {"steps": [{"step": "Add the rule", "status": "done"}]})
    edits = [event("file_changed", {"path": path}) for path in ("AGENTS.md", "receipt.py")]
    [items] = reports.work("start", [*edits, done]).values()
    assert [(path, text) for _, path, text in items] == [
        ("", "Reported complete: Add the rule"),
        ("AGENTS.md", "The worker changed the repository's rules in AGENTS.md."),
        ("receipt.py", "receipt.py"),
    ]


@pytest.mark.parametrize("role", ["worker", "planner", "reviewer"])
async def test_only_a_worker_that_changed_or_was_asked_for_the_rules_reports_them(
    records: Records, conn: Connection, role: str
) -> None:
    if role == "worker":
        start = records.start()
    elif role == "reviewer":
        start = records.start("review", "review-v9")
    else:
        records.planning(conn, "")
        start = records.start("task", "plan-v1")
    assert await records.offer()
    if role != "worker":
        records.ask_for_rules()
        records.add("file_changed", {"path": "AGENTS.md"})
    records.add("file_changed", {"path": "receipt.py"})
    records.end()
    records.add("pull_request_summary", {**records.opened(conn), "text": "Follows AGENTS.md."})
    with records.work.run():
        assert not await notes.evidence(records.owner, start, report_key=stable_event_id(start, "rules"))


async def test_a_review_whose_call_failed_still_waits_to_be_discussed_and_shows_nothing_private(
    records: Records, listening: AsyncMock
) -> None:
    listening.side_effect = errors.OutsideError(SECRET)
    records.start("review", "review-v9")
    assert await records.offer()
    records.add("review_submitted", {"findings": [{"body": "Receipt IDs can collide."}]})
    with records.work.run():
        await notes.refresh(records.owner)
        assert agents.status(records.owner)["activity"] == "pending"
        await agents.run(records.owner, "user")
        status = agents.status(records.owner)
        assert status["activity"] == "pending"
        assert SECRET not in str(status) and "Receipt IDs" not in str(status)
    listening.assert_awaited_once()


@pytest.mark.parametrize(
    ("summary", "generation", "outcome"),
    [
        ("The retry keeps one receipt.", 1, "quiet"),
        # The private note was wiped, and a changed file alone is nothing to discuss.
        ("", 1, "unverified"),
        # The room was turned off and on since, so it no longer has consent for this one.
        ("The retry keeps one receipt.", 0, "failed"),
    ],
)
async def test_an_update_lost_before_there_were_tries_is_discussed_when_its_run_left_a_result(
    records: Records,
    conn: Connection,
    listening: AsyncMock,
    summary: str,
    generation: int,
    outcome: str,
) -> None:
    start = records.start()
    assert await records.offer()
    assert await records.send(start, "Two copies reached the printer.")
    records.add("file_changed", {"path": "receipt.py"})
    records.end()
    if summary:
        records.add("pull_request_summary", {**records.opened(conn), "text": summary})
    with records.work.run():
        await agents.run(records.owner, "user")
    listening.reset_mock()
    # What a lost update left before the migration.
    conn.execute(
        "UPDATE chatroom.chat_turn SET state = 'skipped', outcome = 'failed', generation = %s WHERE owner = %s",
        (generation, records.owner),
    )
    conn.execute(
        "UPDATE chatroom.chat_note SET state = 'skipped', text = NULL WHERE owner = %s",
        (records.owner,),
    )
    repair = (migrations.PACKAGE_DIR / "chatroom" / "migrations" / "0003_lost_updates.sql").read_text()
    conn.execute("SET search_path TO chatroom, public")
    conn.execute(repair[repair.index("UPDATE chat_turn") :])
    conn.execute("RESET search_path")
    with records.work.run():
        await agents.run(records.owner, "user")
    asked = [json.loads(call.args[4]) for call in listening.await_args_list]
    assert [data["note"] for data in asked] == ([summary] if outcome == "quiet" else [])
    assert conn.execute("SELECT outcome FROM chatroom.chat_turn WHERE owner = %s", (records.owner,)).fetchall() == [
        (outcome,)
    ]


async def test_a_live_plan_and_the_private_note_cannot_consume_each_others_turn(
    records: Records, listening: AsyncMock
) -> None:
    start = records.start()
    assert await records.offer()
    wake = passes.Woken(tasks=frozenset({records.task_id}))
    records.add("plan_updated", {"steps": [{"step": "Store receipts", "status": "in_progress"}]})
    await jobs.follow(wake)
    assert await records.send(start, "Two copies reached the printer.")
    records.add("file_changed", {"path": "receipt.py"})
    await jobs.follow(wake)
    records.add("plan_updated", {"steps": [{"step": "Use a single receipt ID", "status": "in_progress"}]})
    await jobs.follow(wake)
    plan, note, revision = listening.await_args_list
    assert "Store receipts" in plan.args[4]
    assert json.loads(note.args[4])["note"] == "Two copies reached the printer."
    assert "Use a single receipt ID" in revision.args[4] and "Two copies" not in revision.args[4]


@pytest.mark.parametrize("change", ["cancel", "access", "owner", "generation", "provenance", "retry"])
async def test_queued_work_is_verified_again_before_an_automatic_turn(
    records: Records, conn: Connection, listening: AsyncMock, change: str
) -> None:
    records.start()
    assert await records.offer()
    records.add("plan_updated", {"steps": [{"step": "Store receipts", "status": "pending"}]})
    with records.work.run():
        await notes.refresh(records.owner)
    assert conn.execute("SELECT state FROM chatroom.chat_turn WHERE owner = %s", (records.owner,)).fetchall() == [
        ("queued",)
    ]
    if change == "cancel":
        records.task, _ = tasks.set_status(conn, records.task_id, "canceled")
    elif change == "access":
        records.scope["visibility"] = "public"
    elif change == "owner":
        conn.execute("UPDATE planner.goal SET owner = %s WHERE id = %s", (OPERATOR, records.goal["id"]))
    elif change == "generation":
        conn.execute("UPDATE chatroom.chat_room SET generation = 2 WHERE owner = %s", (records.owner,))
    elif change == "provenance":
        records.history[0]["payload"]["repo"] = "other/repo"
    else:
        conn.execute("UPDATE tasks.task SET retries = 1 WHERE id = %s", (records.task_id,))
        records.task = tasks.get(conn, records.task_id)
    with records.work.run():
        await agents.run(records.owner, "user")
    listening.assert_not_awaited()
