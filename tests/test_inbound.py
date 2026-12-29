"""A route returns data or raises an error of the family (AGENTS.md).

The error's kind sets the status (errors.py) and one translator answers for every service (said.install_scrubber),
so a route that builds an `HTTPException` decides again what the error's class already says. No route does:
it raises the error itself, with `inbound.found` for a row that is not there.
"""

import re
from pathlib import Path

from fastapi import Depends, FastAPI, WebSocket
from fastapi.testclient import TestClient

from meta_harness import errors, inbound, said, work

SRC = Path(__file__).resolve().parents[1] / "src" / "meta_harness"
# The translator's own modules, which pass a framework error through.
EDGE = {"said.py", "inbound.py"}


def test_no_file_builds_an_http_error() -> None:
    found = sorted(
        str(p.relative_to(SRC))
        for p in SRC.rglob("*.py")
        if str(p.relative_to(SRC)) not in EDGE and "HTTPException(" in p.read_text()
    )
    assert not found, f"raise an error of the family and let its kind set the status: {found}"


def test_a_callers_websocket_is_read_only_through_inbound() -> None:
    """A route takes the caller's WebSocket with `inbound.accept` and reads the `Socket` it gives, where a
    caller who has gone is a value and never an exception to catch in each route."""
    own = re.compile(
        r"WebSocketDisconnect|\.send_(?:bytes|text|json)\(|\.receive_(?:bytes|text|json)\(|websocket\.accept\("
    )
    found = sorted(
        str(p.relative_to(SRC)) for p in SRC.rglob("*.py") if p.name != "inbound.py" and own.search(p.read_text())
    )
    assert not found, f"take the socket with inbound.accept and use the Socket it gives: {found}"


def test_a_callers_socket_passes_text_and_bytes_and_says_when_the_caller_has_gone() -> None:
    app = FastAPI()
    heard: list[str | bytes | None] = []

    @app.websocket("/echo")
    async def echo(websocket: WebSocket) -> None:
        caller = await inbound.accept(websocket)
        while (frame := await caller.receive()) is not None:
            heard.append(frame)
            await caller.send(frame)
        heard.append(None)
        # A frame for a caller who has gone, and a second close, are harmless.
        await caller.send("late")
        await caller.close()

    with TestClient(app).websocket_connect("/echo") as ws:
        ws.send_text("words")
        assert ws.receive_text() == "words"
        ws.send_bytes(b"\x01")
        assert ws.receive_bytes() == b"\x01"
        ws.close()
    assert heard == ["words", b"\x01", None]

    @app.websocket("/shut")
    async def shut(websocket: WebSocket) -> None:
        caller = await inbound.accept(websocket)
        await caller.close(4403, "not allowed")
        assert caller.gone and await caller.receive() is None

    with TestClient(app).websocket_connect("/shut") as ws:
        assert ws.receive() == {"type": "websocket.close", "code": 4403, "reason": "not allowed"}


def test_only_the_shared_dependency_and_the_edge_read_who_is_calling() -> None:
    readers = sorted(
        str(p.relative_to(SRC))
        for p in SRC.rglob("*.py")
        if 'alias="X-MH-' in p.read_text() or "alias=owners." in p.read_text()
    )
    assert [r for r in readers if not r.startswith("edge/")] == ["auth.py", "inbound.py"]


def test_each_refusal_kind_answers_with_its_status_and_what_it_carries() -> None:
    app = FastAPI()
    said.install_scrubber(app)
    raised = {
        "reasons": inbound.Refused(["tiers: no default", "repos: one is missing"]),
        "large": inbound.TooLarge("the recording is too long"),
        "many": inbound.TooMany("the limit is reached", 90),
        "soon": inbound.NotReady("there is no narrative to show yet"),
        "role": inbound.NotAllowed("only an admin may do this"),
    }

    @app.get("/{which}")
    def route(which: str) -> dict:
        raise raised[which]

    client = TestClient(app)
    listed = client.get("/reasons")
    assert listed.status_code == 422
    assert listed.json()["detail"] == {"reasons": ["tiers: no default", "repos: one is missing"]}
    assert client.get("/large").status_code == 413
    limited = client.get("/many")
    assert (limited.status_code, limited.headers["Retry-After"]) == (429, "90")
    assert limited.json()["detail"] == "the limit is reached"
    assert client.get("/soon").status_code == 503
    assert client.get("/role").status_code == 403


def test_found_answers_the_standard_not_found() -> None:
    assert inbound.found({"id": 1}, "task") == {"id": 1}
    try:
        inbound.found(None, "task")
    except errors.NotThere as err:
        assert str(err) == "no such task" and err.answers_with == 404
    else:
        raise AssertionError("a missing row raised nothing")


def test_a_read_that_fails_answers_502_with_what_to_do_and_a_refusal_passes_through() -> None:
    try:
        with inbound.reading("the goal's tasks", "Reload the page to try again"):
            raise RuntimeError("connection refused")
    except errors.OutsideError as err:
        assert str(err) == "could not read the goal's tasks: connection refused. Reload the page to try again"
        assert err.answers() == 502
    else:
        raise AssertionError("a failed read raised nothing")
    try:
        with inbound.reading("the task", "Try again"):
            raise errors.NotThere("no such task")
    except errors.NotThere as err:
        assert err.answers() == 404


def test_only_the_edge_says_a_request_came_through_a_connected_app() -> None:
    """The edge names a role on everything it forwards. A service's own call that names an app is not believed, and a
    name with any letter arrives as the app gave it."""
    app = FastAPI()
    calling = inbound.identify({"svc": "edge"}, {"op": "dave"})

    @app.get("/through")
    async def through(who: inbound.Caller = Depends(calling)) -> dict[str, str]:
        return {"app": work.current().app, "theirs": work.from_app(who.actor), "planners": work.from_app("planner")}

    client, named = TestClient(app), inbound.app_header("Café 助手")
    edge = {"Authorization": "Bearer svc", "X-MH-Actor": "ana@example.com", "X-MH-Role": "user"}
    none = {"app": "", "theirs": "", "planners": ""}
    assert client.get("/through", headers={**edge, **named}).json() == {
        **none,
        "app": "Café 助手",
        "theirs": "Café 助手",
    }
    assert client.get("/through", headers=edge).json() == none
    assert client.get("/through", headers={"Authorization": "Bearer svc", **named}).json() == none
    assert client.get("/through", headers={"Authorization": "Bearer op", **named}).json() == none
