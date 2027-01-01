"""The goal list with a text (`GET /v1/goals?q=`) gives the goals closest to it in meaning (planner/goal_search.py). No
test calls the HTTP Gateway."""

import json
import uuid
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import goal_rows
from meta_harness import db, owners, work
from meta_harness.config import ai_models, kinds
from meta_harness.planner import goal_search, planning
from meta_harness.planner.service import create_app

from .test_planner import OPERATOR, Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401

WORDS = ("compaction", "context", "billing", "invoice", "login")
SMALL = "openai:text-embedding-3-small"


class Gateway(httpx.AsyncBaseTransport):
    """An embeddings endpoint: each text's vector counts a few words, so texts on one subject are close."""

    def __init__(self) -> None:
        self.asked: list[list[str]] = []
        self.down = False
        self.model = SMALL
        self.words: tuple[str, ...] = WORDS

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert request.url.path == "/v1/embeddings"
        assert f"{body['engine']}:{body['model']}" == self.model
        self.asked.append(body["inputs"])
        if self.down:
            return httpx.Response(400, json={"detail": "no such model"})
        vectors = [
            {"index": i, "embedding": [float(text.lower().count(word)) + 0.01 for word in self.words]}
            for i, text in enumerate(body["inputs"])
        ]
        return httpx.Response(200, json={"vectors": vectors, "engine": body["engine"], "model": body["model"]})


World = tuple[TestClient, Events, Gateway]


def _planner(events: Events, gateway: Gateway) -> FastAPI:
    return create_app(
        events, FakeTracker(), FakeTasks(), operator_keys={"op-key": "dave"}, service_keys={"edge-key": "edge"},
        sweep_seconds=0, titler=_no_title, gateway_transport=gateway,
    )  # fmt: skip


@pytest.fixture
def world(migrated, registry, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:  # noqa: F811
    """The planner with no goal another test left, for an operator's key and for users through the edge."""
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "k")
    with db.connect(autocommit=True) as conn:
        conn.execute("TRUNCATE planner.goal CASCADE")
    events, gateway = Events(), Gateway()
    with TestClient(_planner(events, gateway)) as client:
        yield client, events, gateway
    work.Work.from_request(None).begin()


def _user(name: str) -> str:
    return f"{name}-{uuid.uuid4().hex[:6]}@example.com"


def _as(user: str, role: str = "user") -> dict[str, str]:
    return {"Authorization": "Bearer edge-key", "X-MH-Actor": user, "X-MH-Role": role}


def _goal(statement: str, owner: str = "dave", **columns: Any) -> str:
    with db.connect(autocommit=True) as conn:
        return goal_rows.insert(conn, owner, statement=statement, **columns)


def _found(client: TestClient, q: str, who: dict[str, str] = OPERATOR, **params: Any) -> dict[str, Any]:
    answer = client.get("/v1/goals", params={"q": q, **params}, headers=who)
    assert answer.status_code == 200, answer.text
    return answer.json()


def _ids(found: dict[str, Any]) -> list[str]:
    return [goal["id"] for goal in found["goals"]]


def _vectors() -> dict[str, tuple[str, str]]:
    """Each kept vector's model and hash, by its goal."""
    with db.connect(autocommit=True) as conn:
        rows = conn.execute("SELECT goal_id, model, text_hash FROM planner.goal_embedding").fetchall()
    return {row[0]: (row[1], row[2]) for row in rows}


@pytest.mark.db
def test_a_search_gives_the_lists_own_rows_closest_first_each_with_its_similarity(world: World) -> None:
    client, events, gateway = world
    far = _goal("Billing sends each invoice once.")
    near = _goal("Runs keep their task when context compaction happens.")
    between = _goal("Show the billing period after compaction.")

    found = _found(client, "context compaction")

    assert _ids(found) == [near, between, far]
    assert (found["total"], found["offset"]) == (3, 0)
    scores = [goal["similarity"] for goal in found["goals"]]
    assert scores == sorted(scores, reverse=True) and scores[0] > 0.99 and 0 <= scores[-1] < 0.1
    assert scores == [round(score, 4) for score in scores]
    listed = {goal["id"]: goal for goal in client.get("/v1/goals", headers=OPERATOR).json()["goals"]}
    for goal in found["goals"]:
        assert {**listed[goal["id"]], "similarity": goal["similarity"]} == goal, "the same row the list shows"
    assert len(gateway.asked) == 1, "one call embeds the search and every goal"
    assert events.events == [], "a search writes nothing in a goal's history"


@pytest.mark.db
def test_a_search_gives_the_ten_closest_however_far_and_the_lists_page_and_order_do_not_apply(world: World) -> None:
    client, _, _ = world
    near = {_goal(f"Login works with passkey {n}.") for n in range(3)}
    for n in range(goal_search.MOST):
        _goal(f"Billing sends invoice {n}.")

    found = _found(client, "login", limit=2, offset=5, sort="created", descending="true")

    assert goal_search.MOST == 10 == len(found["goals"]) == found["total"]
    assert set(_ids(found)[:3]) == near
    assert found["goals"][-1]["similarity"] < 0.1, "there is no cut-off"


@pytest.mark.db
def test_the_lists_filters_narrow_a_search(world: World) -> None:
    client, _, _ = world
    root, ana = _user("root"), _user("ana")
    admin = _as(root, "admin")
    running, met = _goal("Fix the login.", root), _goal("Fix the login page.", root, status="met", goal_type="spec")
    hers = _goal("Fix the login form.", ana)
    system = _goal("Fix the login crash.", owners.SYSTEM, audience=owners.SYSADMIN)

    assert set(_ids(_found(client, "login", admin))) == {running, met, hers, system}
    assert _ids(_found(client, "login", admin, status="met,canceled")) == [met]
    assert _ids(_found(client, "login", admin, type="spec")) == [met]
    assert set(_ids(_found(client, "login", admin, mine="true"))) == {running, met, system}
    assert set(_ids(_found(client, "login", admin, system_health="false"))) == {running, met, hers}
    assert _ids(_found(client, "login", admin, system_health="true")) == [system]
    dev = _as(_user("dev"), "muxxy_dev")
    assert _ids(_found(client, "login", dev, system_health="true")) == [system], "a Muxxy dev reads those goals"
    assert _ids(_found(client, "login", dev, system_health="false")) == []


@pytest.mark.db
def test_a_search_never_gives_or_embeds_a_goal_its_reader_may_not_read(world: World) -> None:
    client, _, gateway = world
    ana, bo = _user("ana"), _user("bo")
    secret = "Ana's secret login launch."
    _goal(secret, ana)
    his = _goal("Billing sends each invoice once.", bo)

    assert _ids(_found(client, secret, _as(bo))) == [his]
    assert gateway.asked == [[secret, "Billing sends each invoice once."]]
    assert _ids(_found(client, secret, _as(_user("cy")))) == []
    assert len(gateway.asked) == 1, "with no goal to rank, no model is asked"


@pytest.mark.db
def test_a_goal_left_out_for_one_reader_is_the_closest_for_those_who_read_it(world: World) -> None:
    """The control for the test above: the goal is there to find, so only its reader's rule keeps it out."""
    client, _, _ = world
    ana = _user("ana")
    secret = "Ana's secret login launch."
    hers = _goal(secret, ana)
    _goal("Billing sends each invoice once.", _user("bo"))

    for who in (_as(ana), _as(_user("root"), "admin"), OPERATOR):
        assert _ids(_found(client, secret, who))[0] == hers


@pytest.mark.db
def test_a_goal_deleted_from_the_list_is_in_no_search(world: World) -> None:
    client, _, _ = world
    kept, gone = _goal("Fix the login."), _goal("Fix the login too.", status="canceled")
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET deleted_at = now() WHERE id = %s", (gone,))
    assert _ids(_found(client, "login")) == [kept]


@pytest.mark.db
def test_a_goal_with_no_words_is_left_out(world: World) -> None:
    client, _, gateway = world
    _goal(" ")
    titled = _goal("", title="Fix the login")
    assert _ids(_found(client, "login")) == [titled]
    assert gateway.asked == [["login", "Fix the login"]]


@pytest.mark.db
def test_a_vector_is_made_once_and_again_only_when_the_goals_text_changes(world: World) -> None:
    client, _, gateway = world
    one, two = _goal("Fix the login."), _goal("Fix the invoice.")
    _found(client, "login")
    first = _vectors()
    assert set(first) == {one, two} and {model for model, _ in first.values()} == {SMALL}

    _found(client, "invoice")
    assert gateway.asked[1:] == [["invoice"]], "vectors that are kept are used again"

    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET statement = 'Fix the billing.' WHERE id = %s", (one,))
    assert _ids(_found(client, "billing")) == [one, two]
    assert gateway.asked[2:] == [["billing", "Fix the billing."]]
    assert _vectors()[one] != first[one] and _vectors()[two] == first[two]


@pytest.mark.db
@pytest.mark.parametrize(
    ("model", "words"),
    [("voyage:voyage-4", tuple(reversed(WORDS))), ("openai:text-embedding-3-large", (*WORDS, "task"))],
    ids=["the same length", "a longer one"],
)
def test_a_new_model_makes_every_vector_again_before_ranking_and_a_failure_leaves_the_old_ones_unused(
    world: World, monkeypatch: pytest.MonkeyPatch, model: str, words: tuple[str, ...]
) -> None:
    client, _, gateway = world
    one, two = _goal("Fix the login."), _goal("Fix the invoice.")
    _found(client, "login")
    old = _vectors()
    document = {"jobs": {"similar_goals": {"models": [model]}}}
    monkeypatch.setattr(planning, "settings", lambda: ai_models.overlay("planning", {}, document))
    gateway.model, gateway.words, gateway.down = model, words, True
    failed = client.get("/v1/goals", params={"q": "Fix the invoice."}, headers=OPERATOR)
    assert failed.status_code == 502 and "goals" not in failed.json()
    assert _vectors() == old

    gateway.down = False
    found = _found(client, "Fix the invoice.")
    assert _ids(found) == [two, one] and found["goals"][0]["similarity"] == 1.0
    assert sorted(gateway.asked[-1]) == ["Fix the invoice.", "Fix the invoice.", "Fix the login."]
    assert {name for name, _ in _vectors().values()} == {model}
    _found(client, "invoice")
    assert gateway.asked[-1] == ["invoice"]


@pytest.mark.db
def test_a_search_keeps_the_vector_of_a_goal_its_reader_may_not_change_and_changes_nothing_of_it(world: World) -> None:
    client, events, gateway = world
    hers = _goal("Fix the login.", _user("ana"))
    system = _goal("Fix the login crash.", owners.SYSTEM, audience=owners.SYSADMIN)

    def rows() -> list[Any]:
        with db.connect(autocommit=True) as conn:
            return conn.execute("SELECT * FROM planner.goal ORDER BY id").fetchall()

    before = rows()
    read = _found(client, "login", _as(_user("root"), "admin"))["goals"]
    assert {goal["id"]: goal["access"] for goal in read}[hers] == "read"
    assert set(_vectors()) == {hers, system}
    # Kept for every reader: another who only reads one of them embeds the search alone.
    assert _ids(_found(client, "login", _as(_user("dev"), "muxxy_dev"))) == [system]
    assert gateway.asked[1:] == [["login"]]
    assert rows() == before and events.events == []


@pytest.mark.db
@pytest.mark.parametrize("q", ["", "   "])
def test_a_blank_search_is_the_list_as_it_is_without_one(world: World, q: str) -> None:
    client, _, gateway = world
    for n in range(12):
        _goal(f"Login {n}.")
    params = {"limit": 11, "offset": 1, "sort": "title"}
    plain = client.get("/v1/goals", params=params, headers=OPERATOR).json()
    assert _found(client, q, **params) == plain
    assert len(plain["goals"]) == 11 and plain["total"] == 12 and "similarity" not in plain["goals"][0]
    assert gateway.asked == [] and _vectors() == {}


@pytest.mark.db
def test_a_search_the_gateway_fails_says_why_and_the_next_one_works(world: World) -> None:
    client, _, gateway = world
    goal = _goal("Fix the login.")
    gateway.down = True
    failed = client.get("/v1/goals", params={"q": "login"}, headers=OPERATOR)
    assert failed.status_code == 502 and "goals" not in failed.json()
    assert failed.json()["detail"] == "The HTTP Gateway answered 400: no such model. Try again."
    assert _vectors() == {}
    gateway.down = False
    assert _ids(_found(client, "login")) == [goal]


@pytest.mark.db
def test_a_search_with_no_model_says_who_picks_one_and_a_saved_switch_that_is_off_is_ignored(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, gateway = world
    goal = _goal("Fix the login.")
    monkeypatch.setattr(planning, "settings", lambda: {"similar_goals": {"enabled": False}})
    assert _ids(_found(client, "login")) == [goal]
    monkeypatch.setattr(planning, "settings", lambda: {"similar_goals": {"model": ""}})
    asked = len(gateway.asked)
    failed = client.get("/v1/goals", params={"q": "login"}, headers=OPERATOR)
    assert failed.status_code == 409 and failed.json()["error"] == "NoModel"
    assert "A sysadmin picks one under Configuration, AI models." in failed.json()["detail"]
    assert len(gateway.asked) == asked


@pytest.mark.db
def test_a_search_takes_two_hundred_characters_at_most(world: World) -> None:
    client, _, _ = world
    _goal("Fix the login.")
    _found(client, "x" * goal_search.SEARCH_CHARS)
    longer = client.get("/v1/goals", params={"q": "x" * (goal_search.SEARCH_CHARS + 1)}, headers=OPERATOR)
    assert goal_search.SEARCH_CHARS == 200 and longer.status_code == 422


@pytest.mark.db
def test_a_person_can_say_a_search_of_their_goals(world: World) -> None:
    client, _, _ = world
    entry = next(e for e in client.get("/v1/spoken").json()["entries"] if e["id"] == "GET /v1/goals")
    assert entry["takes"]["q"] == {"kind": "words"} and not entry["changes"]
    assert {"find goals about {q}", "search my goals for {q}"} <= set(entry["phrases"])


# What a planning configuration may hold beside the model, from when it was saved: as it was served, and as no check
# would take it.
LEFT = [
    pytest.param({}, id="the model alone"),
    pytest.param({"enabled": True, "cutoff": 0.7, "most": 3}, id="beside other values"),
    pytest.param({"enabled": "no", "cutoff": 7, "most": None}, id="beside values that mean nothing"),
]


@pytest.mark.parametrize("left", LEFT)
def test_the_searchs_model_is_the_saved_one_whatever_is_saved_beside_it(
    monkeypatch: pytest.MonkeyPatch, left: dict[str, Any]
) -> None:
    saved = {**kinds.seed_planning(), "similar_goals": {"model": "voyage:voyage-4", **left}}
    monkeypatch.setattr(planning, "settings", lambda: saved)
    assert kinds.check_planning(saved) == []
    goal_search.check_settings()
    assert goal_search.embedding_model() == "voyage:voyage-4"


def test_a_configuration_that_names_no_model_uses_the_deployments(monkeypatch: pytest.MonkeyPatch) -> None:
    shipped = kinds.seed_planning()
    assert shipped["similar_goals"] == {"model": SMALL}
    monkeypatch.setattr(planning, "settings", lambda: {k: v for k, v in shipped.items() if k != "similar_goals"})
    goal_search.check_settings()
    assert goal_search.embedding_model() == SMALL


@pytest.mark.parametrize(
    ("setting", "says"),
    [
        ("openai", "similar_goals must be an object"),
        ({"model": "nope"}, "similar_goals.model must be <engine>:<model>"),
        ({"model": 5}, "similar_goals.model must be <engine>:<model>"),
    ],
)
def test_a_planning_configuration_with_a_model_the_search_cannot_use_says_what_to_write(
    setting: object, says: str
) -> None:
    reasons = kinds.check_planning({**kinds.seed_planning(), "similar_goals": setting})
    assert len(reasons) == 1 and reasons[0].startswith(says)


@pytest.mark.parametrize("model", ["", "nope"])
def test_the_planner_does_not_start_without_a_model_to_search_with(monkeypatch: pytest.MonkeyPatch, model: str) -> None:
    saved = {**kinds.seed_planning(), "similar_goals": {"model": model}}
    monkeypatch.setattr(planning, "settings", lambda: saved)
    with pytest.raises(RuntimeError, match="similar_goals.model must"):
        goal_search.check_settings()
    with pytest.raises(RuntimeError, match="similar_goals.model must"):
        _planner(Events(), Gateway())


@pytest.mark.parametrize(
    ("a", "b", "alike"),
    [
        ([1.0, 0.0], [1.0, 0.0], 1.0),
        ([1.0, 0.0], [0.0, 1.0], 0.0),
        ([1.0, 0.0], [-2.0, 0.0], -1.0),
        ([1.0], [1.0, 2.0], 0.0),
        ([0.0], [0.0], 0.0),
    ],
)
def test_cosine_is_how_alike_two_vectors_point_and_0_when_they_cannot_be_compared(
    a: list[float], b: list[float], alike: float
) -> None:
    assert goal_search.cosine(a, b) == alike
