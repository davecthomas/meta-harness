"""Real questions people ask Muxxy aloud, each with the call that answers it and a fact its answer must hold
(talk_questions.json). Each call runs in a conversation with the planner's own service, over the real event service and
task service, with no model. A kind of thing with no question here fails, so a new row of `things.ROWS` comes with one.

An entry of the file holds:
  `question`  what the person says;
  `after`     the call made just before, for a question about what was last spoken of;
  `tool`, `input`  the call that answers it;
  `fact`      what the answer holds: a path into it and the value there. A step is a key, a place in a list, or the
              `kind` of the one meant in a list;
  `events`    what happened for this question alone, beside the file's own `work`.
"""

import json
import uuid
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

import goal_rows
import httpx
import jsonschema
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from meta_harness import db, remote
from meta_harness.events import service as event_service
from meta_harness.events.client import EventClient, new_event
from meta_harness.planner import store, talk_api, talk_tools, things
from meta_harness.planner.service import create_app
from meta_harness.tasks import service as task_service
from meta_harness.tasks.client import TaskClient

from .test_planner import _no_title, migrated, registry  # noqa: F401 - fixtures
from .test_planning import WritingTracker
from .test_talk_service import Asking, _talk

FILE = json.loads(Path(__file__).with_name("talk_questions.json").read_text())
KEY = {"Authorization": "Bearer key"}
type Ask = Callable[..., list[tuple[dict, bool]]]


def _kind(asked: dict[str, Any]) -> str:
    """The row of the table a question's call is answered from, "" for what is new."""
    return asked["input"].get("kind", "") if asked["tool"] == "look" else asked["tool"]


def _unasked(kinds: Iterable[str]) -> set[str]:
    """The kinds no question in the file asks about."""
    return set(kinds) - {_kind(asked) for asked in FILE["questions"]}


def _at(answer: Any, path: str) -> Any:
    """What an answer holds at a path, or the whole answer when it holds nothing there, so a failed test shows it."""
    held = answer
    for step in path.split("."):
        try:
            if isinstance(held, dict):
                held = held[step]
            else:
                held = held[int(step)] if step.isdigit() else next(one for one in held if one["kind"] == step)
        except (KeyError, IndexError, StopIteration):
            return answer
    return held


def _did(events: EventClient, owner: str, asked: dict[str, Any] | None = None) -> None:
    """Writes the file's work, and what happened for one question, as this person's own."""
    work = {**FILE["work"], "events": [*FILE["work"]["events"], *(asked or {}).get("events", [])]}
    told = json.dumps(work)
    for each in (*(one["id"] for one in (*work["goals"], *work["tasks"])), *(one["ref"] for one in work["issues"])):
        # Another person has a goal, a task and an issue of the same name, so each has ids of its own.
        told = told.replace(f'"{each}"', f'"{each}-{uuid.uuid4().hex[:8]}"')
    work = json.loads(told)
    with db.connect(autocommit=True) as conn:
        for goal in work["goals"]:
            goal_rows.insert(conn, owner, **{("goal_id" if key == "id" else key): goal[key] for key in goal})
        for task in work["tasks"]:
            conn.execute(
                "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, "
                "description, acceptance_checks, status, pr_url, status_changed_at) VALUES (%(id)s, 'planner', "
                "%(id)s, 'acme/web', 'feature', %(goal_id)s, %(priority)s, %(title)s, 'Do it.', '[]', %(status)s, "
                "%(pr_url)s, %(status_changed_at)s)",
                task,
            )
        for issue in work["issues"]:
            told = {key: issue[key] for key in ("task_id", "title")}
            store.save_link(conn, issue["ref"], issue["goal_id"], "acme/web", issue["state"], [], **told)
            at = (issue["last_seen_at"], issue["ref"])
            conn.execute("UPDATE planner.issue_link SET last_seen_at = %s WHERE ref = %s", at)
        recorded = [
            *(_reviewed(conn, one) for one in work["reviews"]),
            *(_updated(conn, one) for one in work["updates"]),
        ]
    events.append(
        [
            new_event(one["type"], "test", one["payload"], task_id=one.get("task"), time_utc=one["at"])
            for one in (*work["events"], *recorded)
        ]
    )


def _reviewed(conn: psycopg.Connection, one: dict[str, Any]) -> dict[str, Any]:
    """Writes a finished review of a goal's plan or document, each problem it found still open and one that blocks.
    Returns the event that records it."""
    findings = [
        {"id": f"f-{n}", "severity": "blocking", "says": "It names no test.", "status": "open"}
        for n in range(one["problems"])
    ]
    conn.execute(
        f"INSERT INTO planner.{one['of']}_review (goal_id, version, round, task_id, reviewer, state, findings) "
        "VALUES (%s, %s, %s, 't-1', 'a:b', 'done', %s)",
        (one["goal_id"], one["version"], one["round"], Jsonb(findings)),
    )
    told = {"state": "done", "findings": one["problems"], "blocking": one["problems"]}
    payload = {**{key: one[key] for key in ("goal_id", "version", "round")}, **told}
    return {"type": f"{one['of']}_review_finished", "at": one["at"], "payload": payload}


def _updated(conn: psycopg.Connection, one: dict[str, Any]) -> dict[str, Any]:
    """Writes one of a goal's updates as it was saved. Returns the event that records it."""
    conn.execute(
        "INSERT INTO planner.goal_update (goal_id, number, digest, headline, body, created_at) "
        "VALUES (%(goal_id)s, %(number)s, %(number)s::text, %(headline)s, 'More.', %(at)s)",
        one,
    )
    payload = {"goal_id": one["goal_id"], "number": one["number"], "model": "m", "usd_cost": "0"}
    return {"type": "goal_update_written", "at": one["at"], "payload": payload}


@pytest.fixture
def events() -> Iterator[EventClient]:
    """The planner's client of the real event service."""
    with TestClient(event_service.create_app(service_keys={"key": "planner"}), headers=KEY) as http:
        client = EventClient("http://events.test", source="test")
        client.http = remote.SyncRemote("events", http)
        yield client
        client.close()


@pytest.fixture
def ask(migrated, registry, events, monkeypatch) -> Iterator[Ask]:  # noqa: F811
    """Makes calls in one conversation of a person's with the planner, which reads the real event and task services."""
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "k")
    monkeypatch.setattr(talk_api, "_filed", lambda: {"engine": "openai-realtime", "model": "gpt-talk"})
    asking: list[Asking] = []

    def gateway(request: httpx.Request) -> httpx.Response:
        if request.headers.get("upgrade") == "websocket":
            return httpx.Response(101, extensions={remote.WIRE: asking[-1].wire})
        return httpx.Response(404, json={"detail": "not in this test"})

    tasks = TaskClient("http://tasks.test", "key")
    with TestClient(
        task_service.create_app(events, caller_keys={}, service_keys={"key": "planner"}), headers=KEY
    ) as at:
        tasks.http = remote.SyncRemote("tasks", at)
        app = create_app(
            events, WritingTracker(), tasks, operator_keys={}, service_keys={"key": "edge"}, sweep_seconds=0,
            titler=_no_title, gateway_transport=httpx.MockTransport(gateway),
        )  # fmt: skip
        with TestClient(app) as client:

            def made(who: str, *calls: dict[str, Any], role: str = "user") -> list[tuple[dict, bool]]:
                headers = {**KEY, "X-MH-Actor": who, "X-MH-Role": role}
                return _talk(client, asking, [(call["tool"], call["input"]) for call in calls], headers)

            yield made


def _person() -> str:
    return f"ana-{uuid.uuid4().hex[:6]}@example.com"


@pytest.mark.db
def test_the_call_for_each_question_gives_the_fact_that_answers_it(ask: Ask, events: EventClient) -> None:
    """One planner answers them all, each from a person of its own, so what one question adds reaches no other."""
    schemas = {one["name"]: one["input_schema"] for one in talk_tools.schemas()}
    found = {}
    for asked in FILE["questions"]:
        jsonschema.validate(asked["input"], schemas[asked["tool"]])
        ana = _person()
        _did(events, ana, asked)
        answer, _ = ask(ana, *([asked["after"]] if "after" in asked else []), asked)[-1]
        found[asked["question"]] = {path: _at(answer, path) for path in asked["fact"]}
    assert found == {asked["question"]: asked["fact"] for asked in FILE["questions"]}


def test_every_kind_of_thing_has_a_question_and_one_with_none_is_named() -> None:
    assert _unasked(["", *things.ROWS]) == set(), "add a question to tests/planner/talk_questions.json"
    assert _unasked([*things.ROWS, "a new kind"]) == {"a new kind"}


@pytest.mark.db
def test_a_person_is_told_of_no_one_elses_work(ask: Ask, events: EventClient) -> None:
    """Every read is made as the person who talks, so another person's goal, and what belongs to it, gives nothing."""
    ana, bo = _person(), _person()
    _did(events, ana)
    kinds = ("", *things.ROWS)
    looks = [{"tool": "look", "input": {"kind": kind} if kind else {}} for kind in kinds]
    named = {"tool": "look", "input": {"kind": "checks", "of": "Export button"}}

    hers, his = ask(ana, *looks, named), ask(bo, *looks, named)

    assert all(answer["things"] and not failed for answer, failed in hers), "each finds something of hers"
    assert [answer["things"] for answer, _ in his[:-1]] == [[] for _ in kinds]
    assert his[-1][0]["found"] == 0


@pytest.mark.db
def test_the_last_task_is_never_a_deploys_smoke_task(ask: Ask, events: EventClient) -> None:
    """A sysadmin reads the smoke tasks. The Tasks page leaves them out, and so does a conversation."""
    root = _person()
    with db.connect(autocommit=True) as conn:
        # A sysadmin reads every person's tasks, so the ones other tests left are made older than these.
        conn.execute("UPDATE tasks.task SET status_changed_at = '2026-01-01'")
        conn.execute(
            "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, priority, title, description, "
            "acceptance_checks, status, status_changed_at) VALUES (%(id)s, 'deploy', %(id)s, 'acme/web', 'smoke', 0, "
            "'Smoke', 'Do it.', '[]', 'closed', '2026-12-30')",
            {"id": f"t-{uuid.uuid4().hex[:12]}"},
        )
    _did(events, root)

    found, last = ask(
        root, {"tool": "look", "input": {"kind": "task"}}, {"tool": "task", "input": {"name": "most recent"}},
        role="admin",
    )  # fmt: skip

    assert found[0]["things"][0]["name"] == last[0]["title"] == "Add the button"
