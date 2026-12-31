# Created by the meta-harness in run t-08ea31be07bf:run-1 on harness:pi-careful/claude:claude-opus-5-5.

"""POST /v1/goals/enrich and its accept path, over a fake HTTP Gateway and a store that keeps one goal."""

import contextlib
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from meta_harness import ai, retrying
from meta_harness.planner import enrich, store
from meta_harness.planner import service as planner_service
from meta_harness.planner.service import create_app
from meta_harness.run_service import writing

from .test_goal_patch import read_without_a_database

OPERATOR = {"Authorization": "Bearer op-key"}
# A regular console user, as the edge names them: held to their own goals by the row rules.
PAT = {"Authorization": "Bearer svc-key", "X-MH-Actor": "pat@example.com", "X-MH-Role": "user"}
REPO = "davecthomas/meta-harness"
STATEMENT = "Make the goal page faster."
ANSWER = {
    "statement": "Make the goal page load in under a second. Out of scope: the board. Covers github:o/r#1.",
    "added": [{"what": "A testable outcome", "why": "The statement named no check."}],
    "questions": ["Is one second the right target?"],
}


class Events:
    def __init__(self):
        self.events = []

    def emit(self, event_type, payload=None, actor=None, **fields):
        self.events.append((event_type, payload or {}, actor))

    def read(self, **query):
        return {"events": [], "next_position": None}


class Pool:
    @contextlib.contextmanager
    def connection(self):
        yield None

    def close(self):
        pass


@contextlib.contextmanager
def no_database(*args, **kwargs):
    yield None


class Gateway:
    """A fake HTTP Gateway: answers each /v1/structured call from its list, and keeps what it was asked."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.asked: list[dict] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/structured"
        self.asked.append(json.loads(request.content))
        status, body = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(body, bytes):
            return httpx.Response(status, content=body)
        return httpx.Response(status, json=body)


def ok(data=None, usd="0.004"):
    return 200, {"data": data or ANSWER, "finish_reason": "complete", "usd_cost": usd}


@pytest.fixture
def world(monkeypatch):
    """The planner over one goal, a fake gateway and a writing pass that drops "really "."""
    goal = {
        "id": "g-1",
        "title": "Faster goal page",
        "statement": STATEMENT,
        "status": "active",
        "label": "speed",
        "repos": [REPO],
        "tracker": "jira",
        "tracker_settings": {"project": "VL"},
        "created_by": "owner",
    }
    saved: list[dict] = []

    def get(conn, goal_id):
        if goal_id != goal["id"]:
            raise store.NotFound(goal_id)
        return dict(goal)

    def update(conn, goal_id, only_if=None, dropped=None, **fields):
        if only_if is not None and goal["status"] != only_if:
            return dict(goal), {}
        before = {k: goal[k] for k, v in fields.items() if goal[k] != v}
        goal.update(fields)
        saved.append(fields)
        return dict(goal), before

    async def check_all(texts, transport=None, **how):
        outcomes = []
        for text in texts:
            cleaned = text.replace("really ", "")
            kept = cleaned != text
            outcomes.append(
                writing.Outcome(
                    text=cleaned,
                    findings=int(kept),
                    rewritten=kept,
                    kept=kept,
                    before=text if kept else "",
                    model="claude:rewriter" if kept else "",
                    usd_cost="0.001" if kept else "0",
                )
            )
        return outcomes

    async def no_wait(seconds):
        return None

    monkeypatch.setattr(planner_service.db, "pool", lambda url=None: Pool())
    monkeypatch.setattr(enrich.db, "session", no_database)
    read_without_a_database(monkeypatch)
    monkeypatch.setattr(store, "get", get)
    monkeypatch.setattr(store, "update", update)
    monkeypatch.setattr(writing, "check_all", check_all)
    monkeypatch.setattr(retrying, "_async_sleep", no_wait)
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "gateway-key")
    gateway = Gateway(ok())
    real = enrich.propose
    monkeypatch.setattr(enrich, "propose", lambda known: real(known, transport=httpx.MockTransport(gateway.handle)))
    events = Events()
    app = create_app(
        events, None, None, operator_keys={"op-key": "dave"}, service_keys={"svc-key": "edge"}, sweep_seconds=0
    )
    with TestClient(app) as client:
        yield client, goal, gateway, events, saved


def test_a_proposal_answers_a_richer_statement_and_saves_nothing(world, spend_in_memory):
    client, goal, gateway, events, saved = world
    gateway.responses = [ok({**ANSWER, "statement": "Make it really fast. " + ANSWER["statement"]})]

    answered = client.post(
        "/v1/goals/enrich",
        json={"statement": STATEMENT, "goal_id": "g-1", "issues": [{"ref": "github:o/r#1", "title": "Slow page"}]},
        headers=OPERATOR,
    )

    assert answered.status_code == 200, answered.text
    proposal = answered.json()
    # The writing pass ran on what the model wrote.
    assert proposal["statement"] == "Make it fast. " + ANSWER["statement"]
    assert proposal["added"] == ANSWER["added"] and proposal["questions"] == ANSWER["questions"]
    assert proposal["model"] == "claude:claude-haiku-4-5"
    # The goal is as it was, and nothing was recorded on it.
    assert saved == [] and goal["statement"] == STATEMENT and events.events == []
    # What the model read: the statement, the issues sent, and what the goal says of the rest.
    asked = gateway.asked[0]
    assert (asked["engine"], asked["model"]) == ("claude", "claude-haiku-4-5")
    assert STATEMENT in asked["prompt"] and "github:o/r#1" in asked["prompt"]
    assert '"project": "VL"' in asked["prompt"] and '"label": "speed"' in asked["prompt"]
    # The model is told what the planner settles, so it asks none of it, and how many questions it may ask.
    assert "ask nothing the planner can find or decide" in asked["system_prompt"]
    assert "Most statements need no question" in asked["system_prompt"]
    assert asked["response_schema"]["properties"]["questions"]["description"].startswith("At most 2 questions")
    # The model call's own record, which the Costs page counts, names the goal: only the request's body does.
    [tried] = spend_in_memory.tries
    assert (tried.purpose, str(tried.usd), tried.goal_id, tried.repo) == ("write", "0.004", "g-1", REPO)


@pytest.mark.parametrize("sent, shown", [(0, 0), (1, 1), (2, 2), (5, 2), (10, 2)])
def test_a_proposal_asks_two_questions_at_most(world, spend_in_memory, sent, shown):
    """Nothing has read the repository when these are asked, and none has a button: a person sees the first
    two, however many the model sent."""
    client, _, gateway, _, _ = world
    questions = [f"Does it mean reading {n}?" for n in range(sent)]
    gateway.responses = [ok({**ANSWER, "questions": questions})]

    answered = client.post("/v1/goals/enrich", json={"statement": STATEMENT}, headers=OPERATOR)

    assert answered.status_code == 200, answered.text
    assert answered.json()["questions"] == questions[:shown]


def test_a_proposal_for_no_goal_is_a_cost_of_no_goal_and_of_its_repo(world, spend_in_memory):
    client, _, _, _, saved = world

    answered = client.post("/v1/goals/enrich", json={"statement": STATEMENT, "repos": [REPO]}, headers=PAT)

    assert answered.status_code == 200, answered.text
    assert saved == []
    assert [(t.purpose, t.goal_id, t.repo, t.payer) for t in spend_in_memory.tries] == [
        ("write", "", REPO, "pat@example.com")
    ]


def test_a_proposal_for_an_unknown_goal_is_404_and_asks_no_model(world):
    client, _, gateway, _, _ = world

    answered = client.post("/v1/goals/enrich", json={"statement": STATEMENT, "goal_id": "g-x"}, headers=OPERATOR)

    assert answered.status_code == 404 and gateway.asked == []


def test_a_model_that_fails_after_its_retries_answers_502_and_leaves_the_goal_as_it_was(world):
    client, goal, gateway, events, saved = world
    gateway.responses = [(503, {"detail": "busy"})]

    answered = client.post("/v1/goals/enrich", json={"statement": STATEMENT, "goal_id": "g-1"}, headers=OPERATOR)

    assert answered.status_code == 502
    assert "could not propose a statement" in answered.json()["detail"] and "Try again" in answered.json()["detail"]
    # Retried before it was reported.
    assert len(gateway.asked) == retrying.DEFAULT.attempts
    assert saved == [] and goal["statement"] == STATEMENT and events.events == []


def test_a_model_that_does_not_finish_answers_502(world):
    client, _, gateway, _, saved = world
    gateway.responses = [(200, {"data": None, "finish_reason": "length"})]

    answered = client.post("/v1/goals/enrich", json={"statement": STATEMENT}, headers=OPERATOR)

    assert answered.status_code == 502 and "did not finish (length)" in answered.json()["detail"]
    assert saved == []


@pytest.mark.parametrize(
    "answer",
    [
        (200, b"not json"),
        (200, [1, 2]),
    ],
)
def test_malformed_model_output_answers_502(world, answer):
    client, _, gateway, _, saved = world
    gateway.responses = [answer]

    answered = client.post("/v1/goals/enrich", json={"statement": STATEMENT}, headers=OPERATOR)

    assert answered.status_code == 502
    assert saved == []


def test_a_statement_no_answer_gives_is_muxxys_fault_and_says_what_to_do(world):
    client, _, gateway, _, saved = world
    gateway.responses = [ok({**ANSWER, "questions": 5})] * ai.ASKS

    answered = client.post("/v1/goals/enrich", json={"statement": STATEMENT}, headers=OPERATOR)

    assert (answered.status_code, answered.json()["kind"]) == (500, "fault")
    assert answered.json()["detail"] == (
        "could not propose a statement: Muxxy could not use the model's answer after 3 tries. Each of these must be a "
        "list: questions. Try again, or write the statement yourself"
    )
    assert saved == []


def test_accept_saves_the_edited_statement_and_records_goal_changed_with_the_user(world):
    client, goal, _, events, saved = world
    edited = "Make the goal page load in under two seconds."

    accepted = client.post("/v1/goals/g-1/enrich/accept", json={"statement": edited}, headers=OPERATOR)

    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["statement"] == edited == goal["statement"]
    assert saved == [{"statement": edited}]
    [(kind, payload, actor)] = events.events
    assert kind == "goal_changed" and actor == "dave"
    assert payload["changes"] == {"statement": {"from": STATEMENT, "to": edited}} and payload["enriched"] is True


def test_accept_of_the_same_statement_records_nothing(world):
    client, _, _, events, _ = world

    accepted = client.post("/v1/goals/g-1/enrich/accept", json={"statement": STATEMENT}, headers=OPERATOR)

    assert accepted.status_code == 200 and events.events == []


@pytest.mark.parametrize("status", ["met", "canceled"])
def test_accept_refuses_a_goal_that_has_ended(world, status):
    client, goal, _, events, saved = world
    goal["status"] = status

    accepted = client.post("/v1/goals/g-1/enrich/accept", json={"statement": "New."}, headers=OPERATOR)

    assert accepted.status_code == 409 and "reopen" in accepted.json()["detail"]
    assert saved == [] and events.events == [] and goal["statement"] == STATEMENT


def test_goal_enrich_settings_are_checked(monkeypatch):
    enrich.check_settings()
    shipped = enrich.settings()
    for bad, named in (({**shipped, "max_issues": 0}, "max_issues"), ({**shipped, "model": ""}, "model")):
        monkeypatch.setattr(enrich, "settings", lambda bad=bad: bad)
        with pytest.raises(RuntimeError, match=f"goal_enrich.{named}"):
            enrich.check_settings()


def test_the_model_is_given_only_the_facts_the_goal_has():
    """Given an empty title, label and list of issues, the model wrote into the statement that the goal had none."""
    bare = enrich.prompt(enrich.Known(statement="Show a throbbing indicator.", repos=["acme/web"]), 5).text
    assert json.loads(bare.split("--- facts ---")[1].split("--- end of facts ---")[0]) == {"repos": ["acme/web"]}

    issue = {"ref": "jira:WEB-11", "title": "Saving twice makes two records", "body": "Two orders are created."}
    whole = enrich.Known(
        statement="Fix saving.",
        title="Save bugs",
        repos=["acme/web"],
        tracker="jira",
        project="WEB",
        label="save-bugs",
        issues=[issue],
    )
    given = json.loads(enrich.prompt(whole, 5).text.split("--- facts ---")[1].split("--- end of facts ---")[0])
    assert given == {
        "title": "Save bugs",
        "repos": ["acme/web"],
        "tracker": "jira",
        "project": "WEB",
        "label": "save-bugs",
        "issues": [issue],
    }


def test_a_long_statement_is_cut_at_a_sentence():
    text = "One sentence. " * 400
    cut = enrich.fitted(text)
    assert len(cut) <= enrich.STATEMENT_CHARS and cut.endswith(".")
