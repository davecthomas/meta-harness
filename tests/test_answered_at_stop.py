"""A request a service's stop cuts short is answered as one (inbound.answered_at_stop), on a real uvicorn server: a
deploy restarts each service, and uvicorn answers a request still running after its grace with a 500."""

import asyncio
import socket
import threading
import time

import httpx
import uvicorn
from fastapi import FastAPI

from meta_harness import inbound, retrying


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_a_request_a_stop_cuts_short_is_a_503_marked_restarting():
    app = FastAPI()
    running = threading.Event()

    @app.post("/v1/goals/draft")
    async def slow() -> dict:
        running.set()
        await asyncio.sleep(30)
        return {"title": "never"}

    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(
            inbound.answered_at_stop(app),
            host="127.0.0.1",
            port=port,
            timeout_graceful_shutdown=0.2,
            log_level="critical",
        )
    )
    serving = threading.Thread(target=server.run, daemon=True)
    serving.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    answers: list[httpx.Response] = []
    asking = threading.Thread(
        target=lambda: answers.append(httpx.post(f"http://127.0.0.1:{port}/v1/goals/draft", json={}, timeout=10))
    )
    asking.start()
    assert running.wait(5)

    server.should_exit = True
    asking.join(10)
    serving.join(10)

    [answer] = answers
    assert answer.status_code == 503 and answer.headers[retrying.RESTARTING] == "1"
    assert "restarting" in answer.json()["detail"]


def test_every_service_is_served_with_its_stop_answered():
    from pathlib import Path

    cli = (Path(inbound.__file__).parent / "cli.py").read_text()
    assert "uvicorn.run(" not in cli, "every service is served through _run"
    assert cli.count("_served(") == 2 and "handover.serve(_served(app)," in cli
    assert cli.count("    _run(") == 7, (
        "the event, task and planner services, Chatroom, the edge, the sandbox agent and the scheduler"
    )
