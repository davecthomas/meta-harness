# Created by Muxxy in run t-0cfdf34512da:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""spoken.py: the entries a route declares, the hash, the sysadmin mark and the phrase rules."""

from __future__ import annotations

import pytest
from fastapi import Depends, FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from meta_harness import access_levels, spoken
from meta_harness.spoken import BadEntry, Input, Never, Spoken, Unspoken

PHRASES = ("pause {goal}", "hold off on {goal}", "stop starting tasks on {goal}")
PAUSE = Spoken("Pauses the goal.", PHRASES, takes={"goal_id": Input.goal()})


def _admin_path() -> str:
    """A path the table gives to the admin alone, found in the table so the test follows it."""
    for path in access_levels.PATHS:
        asked = access_levels.asks("GET", path)
        if asked and spoken._sysadmins_only("GET", path):
            return path
    raise AssertionError("no admin-only path")


def _app(says: str = "Pauses the goal.") -> FastAPI:
    app = FastAPI()

    @app.post("/v1/goals/{goal_id}/pause", openapi_extra=spoken.route(Spoken(says, PHRASES, {"goal_id": Input.goal()})))
    def pause(goal_id: str) -> dict:
        return {}

    @app.get("/v1/signin", openapi_extra=spoken.route(Unspoken("Signing in is not spoken.")))
    def signin() -> dict:
        return {}

    @app.get("/v1/diff", openapi_extra=spoken.route(Unspoken("It is a diff.", never=Never.TOO_LONG)))
    def diff() -> dict:
        return {}

    @app.get("/v1/list", openapi_extra=spoken.route(Unspoken("A page lists it.", answered_by="task")))
    def listed() -> dict:
        return {}

    @app.get("/v1/plain")
    def plain() -> dict:
        return {}

    @app.post("/v1/flagged", openapi_extra=spoken.route(Spoken("Does a thing.", PHRASES, admin=True)))
    def flagged() -> dict:
        return {}

    @app.get(_admin_path(), openapi_extra=spoken.route(Spoken("Reads a thing.", PHRASES)))
    def table_admin() -> dict:
        return {}

    spoken.register(app, "planner")
    return app


def _by_id(found: list[dict]) -> dict[str, dict]:
    return {each["id"]: each for each in found}


def test_spoken_route_is_listed_with_its_words() -> None:
    body = TestClient(_app()).get("/v1/spoken").json()
    pause = _by_id(body["entries"])["POST /v1/goals/{goal_id}/pause"]
    assert (pause["method"], pause["path"], pause["phrases"]) == ("POST", "/v1/goals/{goal_id}/pause", list(PHRASES))
    assert pause["takes"] == {"goal_id": {"kind": "goal"}}
    assert pause["changes"] is True
    assert body["entries"] == spoken.entries(_app(), "planner")


def test_unspoken_and_wordless_routes_are_left_out() -> None:
    ids = set(_by_id(spoken.entries(_app(), "planner")))
    closed = {"GET /v1/signin", "GET /v1/diff", "GET /v1/list", "GET /v1/spoken"}
    assert ids.isdisjoint({*closed, "GET /v1/plain"})


def test_a_closed_route_gives_one_of_answered_by_and_never() -> None:
    with pytest.raises(BadEntry):
        Unspoken("A page lists it.", answered_by="task", never=Never.FORM)


def test_sysadmin_mark() -> None:
    found = _by_id(spoken.entries(_app(), "planner"))
    assert found["POST /v1/flagged"]["admin"] is True
    assert found[f"GET {_admin_path()}"]["admin"] is True
    assert found["POST /v1/goals/{goal_id}/pause"]["admin"] is False


def test_hash_is_stable_and_follows_the_words() -> None:
    first = TestClient(_app()).get("/v1/spoken").json()["hash"]
    assert first == TestClient(_app()).get("/v1/spoken").json()["hash"]
    assert first != TestClient(_app("Pauses it.")).get("/v1/spoken").json()["hash"]


def test_service_dependency_is_not_callable() -> None:
    def service_only() -> None:
        return None

    def service() -> None:
        return None

    app = FastAPI()

    @app.get("/a")
    def a(who: None = Depends(service_only)) -> dict:
        return {}

    @app.get("/b")
    def b(who: None = Depends(service)) -> dict:
        return {}

    @app.get("/c")
    def c() -> dict:
        return {}

    by_name = {one.endpoint.__name__: spoken.callable(one) for one in app.routes if isinstance(one, APIRoute)}
    assert (by_name["a"], by_name["b"], by_name["c"]) == (False, False, True)


def _entry(**over: object) -> dict:
    return {"says": "Pauses the goal.", "phrases": list(PHRASES)} | over


@pytest.mark.parametrize(
    "change",
    [
        {"phrases": ["pause {goal}", "hold {goal}"]},
        {"phrases": [f"say {n}" for n in range(7)]},
        {"says": ""},
        {"phrases": ["pause {goal}", "hold {goal}", "x" * 81]},
        {"phrases": ["pause {goal}", "hold {goal}", "pause g-0123456789ab"]},
        {"phrases": ["pause {goal}", "hold {goal}", "open /v1/goals"]},
        {"phrases": ["pause {goal}", "hold {goal}", "open https://example.com"]},
        {"phrases": ["pause {goal}", "hold {goal}", "stop fix/the-bug"]},
    ],
)
def test_phrase_rules_refuse(change: dict) -> None:
    assert spoken.problems(_entry(**change))


def test_phrase_rules_pass_a_valid_entry() -> None:
    assert spoken.problems(_entry()) == []
    assert spoken.problems(_entry(phrases=["x" * 80, "a", "b"])) == []


def test_two_routes_with_one_function_name_have_different_ids() -> None:
    app = FastAPI()
    for path in ("/v1/a", "/v1/b"):

        def read() -> dict:
            return {}

        app.add_api_route(path, read, methods=["GET"], openapi_extra=spoken.route(Spoken("Reads.", PHRASES)))
    ids = [each["id"] for each in spoken.entries(app, "planner")]
    assert sorted(ids) == ["GET /v1/a", "GET /v1/b"]
    assert len(set(ids)) == len(ids)


def test_a_route_of_an_included_router_is_listed() -> None:
    from fastapi import APIRouter

    router = APIRouter()
    router.add_api_route("/v1/inc", lambda: {}, methods=["GET"], openapi_extra=spoken.route(Spoken("Reads.", PHRASES)))
    app = FastAPI()
    app.include_router(router)
    assert [each["id"] for each in spoken.entries(app, "planner")] == ["GET /v1/inc"]


def test_asks_first_is_served_and_part_of_the_hash() -> None:
    def served(asks: dict) -> list[dict]:
        app = FastAPI()
        entry = Spoken("Ends it.", PHRASES, {"action": Input.words()}, at_once=True, asks_first=asks)
        app.post("/v1/x", openapi_extra=spoken.route(entry))(lambda: {})
        return spoken.entries(app, "planner")

    found, plain = served({"action": ("end",)}), served({})
    assert found[0]["asks_first"] == {"action": ["end"]} and plain[0]["asks_first"] == {}
    assert spoken.hash_of(found) != spoken.hash_of(plain)


def test_an_asks_first_name_that_is_not_taken_is_refused() -> None:
    with pytest.raises(spoken.BadEntry):
        Spoken("Ends it.", PHRASES, {"goal_id": Input.goal()}, asks_first={"action": ("end",)})
