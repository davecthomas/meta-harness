"""A test client's request ends once the work behind it has ended (tests/settling.py, passes.settled)."""

import asyncio

import pytest
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.testclient import TestClient

from meta_harness import passes


def _app(done: list[str]) -> FastAPI:
    """An app whose request and whose session's end each start work that ends a moment later."""
    app = FastAPI()

    async def later(what: str) -> None:
        await asyncio.sleep(0.2)
        done.append(what)

    @app.post("/approve")
    async def approve() -> dict:
        passes.once("work behind a request", later("approved"))
        return {"ok": True}

    @app.websocket("/talk")
    async def talk(socket: WebSocket) -> None:
        await socket.accept()
        try:
            while True:
                await socket.receive_text()
        except WebSocketDisconnect:
            passes.once("a line kept after the talk", later("kept"))

    return app


def test_a_request_answers_once_the_work_behind_it_has_ended() -> None:
    done: list[str] = []
    assert TestClient(_app(done)).post("/approve").status_code == 200
    assert done == ["approved"], "the next read sees what the request started, without waiting by hand"


def test_a_client_that_runs_its_app_s_lifespan_waits_too() -> None:
    done: list[str] = []
    with TestClient(_app(done)) as client:
        client.post("/approve")
        assert done == ["approved"]


def test_a_session_ends_once_the_work_its_close_started_has_ended() -> None:
    done: list[str] = []
    with TestClient(_app(done)).websocket_connect("/talk") as socket:
        socket.send_text("hello")
    assert done == ["kept"], "a closed session's last line is kept before the test reads it"


@pytest.mark.overlapping
def test_a_test_that_overlaps_requests_on_purpose_gets_its_answer_first() -> None:
    done: list[str] = []
    with TestClient(_app(done)) as client:
        client.post("/approve")
        assert done == [], "without the wait, the answer comes before the work: what made tests pass by timing"


async def test_settled_names_the_work_still_running_when_it_gives_up() -> None:
    hold = asyncio.Event()
    task = passes.once("a pass that never ends", hold.wait())
    with pytest.raises(TimeoutError, match="a pass that never ends"):
        await passes.settled(0.05)
    hold.set()
    await task
