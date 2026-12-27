# Created by the meta-harness in run t-d6aea830ffc4:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A question about a task is answered from its record, for the task's work, and both are recorded."""

import json
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from meta_harness import ai, db, migrations, spend
from meta_harness.call_provenance import CallProvenance
from meta_harness.tasks import questions
from meta_harness.tasks.service import create_app

pytestmark = pytest.mark.db

KEY = "caller-key"
OTHER = "other-key"


class RecordedEvents:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict, dict]] = []

    def emit(self, event_type, payload=None, **fields):
        self.events.append((event_type, payload or {}, fields))
        return str(uuid.uuid4())

    def read(self, from_position=0, limit=500, before_position=None, **filters):
        wanted = filters.get("event_type", "").split(",")
        return {
            "events": [
                {"event_type": t, "payload": p, **f}
                for t, p, f in self.events
                if t in wanted and f.get("task_id") == filters.get("task_id")
            ]
        }


@pytest.fixture(scope="module", autouse=True)
def migrated():
    try:
        with db.connect() as conn:
            migrations.apply(conn)
            conn.commit()
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


@pytest.fixture
def events() -> RecordedEvents:
    return RecordedEvents()


@pytest.fixture
def api(events):
    with TestClient(create_app(events, caller_keys={KEY: "ops", OTHER: "someone"}, service_keys={})) as client:
        yield client


def _as(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"}


def _task(api) -> dict:
    body = {
        "external_ref": f"ref-{uuid.uuid4().hex[:8]}",
        "repo": "davecthomas/meta-harness",
        "task_type": "bug",
        "title": "Fix the thing",
        "description": "It is broken.",
        "acceptance_checks": ["make test"],
    }
    return api.post("/v1/tasks", json=body, headers=_as(KEY)).json()


@pytest.fixture
def asked(monkeypatch):
    """The model call, replaced: what it was given, and an answer."""
    calls: list[dict] = []

    async def fake(work, job, model, system, prompt, schema, **kwargs):
        calls.append({"work": work, "job": job, "model": model, "prompt": prompt.text, "kwargs": kwargs})
        return ai.Answer(
            data={"answer": "It waits for the checks on its pull request.", "in_record": True},
            model=model,
            usd="0.01",
            raw={},
            call=CallProvenance(request_id="a" * 32),
        )

    monkeypatch.setattr(questions.ai, "ask", fake)
    return calls


def test_a_question_about_a_task_waiting_for_checks_is_answered_from_its_record(api, events, asked):
    task = _task(api)
    events.emit("pull_request_opened", {"pr_url": "https://example.test/pr/1"}, task_id=task["id"])
    events.emit("pull_request_checks", {"head_sha": "abc1234", "state": "none"}, task_id=task["id"])

    reply = api.post(
        f"/v1/tasks/{task['id']}/questions", json={"question": "What is it waiting for?"}, headers=_as(KEY)
    )

    assert reply.status_code == 200, reply.text
    assert reply.json()["answer"] == "It waits for the checks on its pull request."
    call = asked[0]  # the writing pass asks after it
    assert call["job"] == "report" and call["model"]
    # The call is for this task's work, and someone pays for it.
    assert call["work"].named is False and call["work"].payer_named is True
    shown = json.loads(call["prompt"].split("--- the task's record ---\n")[1].split("\n--- end of the record")[0])
    assert shown["issue"]["title"] == "Fix the thing"
    assert [e["what"] for e in shown["events"]][-2:] == ["pull_request_opened", "pull_request_checks"]
    assert "What is it waiting for?" in call["prompt"]
    types = [t for t, _, f in events.events if f.get("task_id") == task["id"] and t.startswith("task_question")]
    assert types == ["task_question_asked", "task_question_answered"]


def test_a_question_about_a_task_with_more_than_5000_events_reads_its_newest(api, events, asked):
    task = _task(api)
    for n in range(5100):
        events.emit("turn_finished", {"turn": n}, task_id=task["id"])
    recorded = [{"event_type": t, "payload": p, "position": n, **f} for n, (t, p, f) in enumerate(events.events, 1)]

    def read(from_position=0, limit=500, before_position=None, **filters):
        """The event service's answer: at most `limit` after from_position, or the last `limit` before
        before_position."""
        found = [e for e in recorded if e["position"] > from_position]
        if before_position is not None:
            return {"events": [e for e in found if e["position"] < before_position][-limit:]}
        return {"events": found[:limit]}

    events.read = read
    reply = api.post(f"/v1/tasks/{task['id']}/questions", json={"question": "Where is it?"}, headers=_as(KEY))

    assert reply.status_code == 200, reply.text
    shown = json.loads(asked[0]["prompt"].split("--- the task's record ---\n")[1].split("\n--- end of the record")[0])
    turns = [json.loads(e["detail"])["turn"] for e in shown["events"]]
    assert turns == list(range(5100 - questions.MOST_EVENTS, 5100))


def test_the_answer_event_keeps_the_question_the_model_and_the_cost(api, events, asked):
    task = _task(api)
    reply = api.post(f"/v1/tasks/{task['id']}/questions", json={"question": "Why?"}, headers=_as(KEY))
    [(_, payload, _)] = [e for e in events.events if e[0] == "task_question_answered"]
    assert payload["question"] == "Why?" and payload["usd_cost"] == "0.01" and payload["model"]
    assert payload["request_id"] == "a" * 32 and "request_id" not in reply.json()


def _over_limit() -> spend.OverLimit:
    limit = spend.Limit(
        name="a test",
        says="Model calls",
        window_says="today",
        raise_it="Raise it in Settings.",
        purposes=(),
        since=spend.day,
        most=lambda: Decimal("1"),
    )
    return spend.OverLimit(limit, Decimal("1"), Decimal("1"))


@pytest.mark.parametrize(
    ("failure", "status"),
    [(_over_limit(), 409), (ai.AiError("The model did not answer."), 502)],
    ids=["spend limit", "model failed"],
)
def test_a_question_the_model_never_answers_leaves_no_trace_in_the_tasks_history(
    api, events, monkeypatch, failure, status
):
    task = _task(api)

    async def refused(*args, **kwargs):
        raise failure

    monkeypatch.setattr(questions.ai, "ask", refused)
    reply = api.post(f"/v1/tasks/{task['id']}/questions", json={"question": "Why?"}, headers=_as(KEY))

    assert reply.status_code == status, reply.text
    assert str(failure).split(":")[0] in reply.text
    assert [t for t, _, f in events.events if f.get("task_id") == task["id"] and t.startswith("task_question")] == []


def test_a_question_is_recorded_only_once_its_answer_exists_and_just_before_it(api, events, monkeypatch):
    task = _task(api)
    seen: list[str] = []

    async def fake(work, job, model, system, prompt, schema, **kwargs):
        seen.extend(t for t, _, f in events.events if f.get("task_id") == task["id"])
        return ai.Answer(data={"answer": "It waits.", "in_record": True}, model=model, usd="0.01", raw={})

    monkeypatch.setattr(questions.ai, "ask", fake)
    reply = api.post(f"/v1/tasks/{task['id']}/questions", json={"question": "Where is it?"}, headers=_as(KEY))

    assert reply.status_code == 200, reply.text
    # While the model answered, the history held no question.
    assert "task_question_asked" not in seen
    mine = [(t, p, f) for t, p, f in events.events if f.get("task_id") == task["id"]]
    assert [t for t, _, _ in mine[-2:]] == ["task_question_asked", "task_question_answered"]
    (_, asked_payload, asked_fields), (_, answered_payload, answered_fields) = mine[-2:]
    assert asked_payload == {"question": "Where is it?"} and asked_fields["actor"] == "ops"
    assert answered_payload["answer"] and answered_fields["actor"] == "muxxy"


def test_an_empty_question_is_refused_and_another_callers_task_is_not_there(api, asked):
    task = _task(api)
    assert api.post(f"/v1/tasks/{task['id']}/questions", json={"question": "  "}, headers=_as(KEY)).status_code == 422
    assert api.post(f"/v1/tasks/{task['id']}/questions", json={"question": "Hi"}, headers=_as(OTHER)).status_code == 404
    assert asked == []
