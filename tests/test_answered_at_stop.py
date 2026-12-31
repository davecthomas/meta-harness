"""A request a service's stop cuts short is answered as one (inbound.answered_at_stop), on a real uvicorn server: a
deploy restarts each service, and uvicorn answers a request still running after its grace with a 500."""

import asyncio
import logging
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import uvicorn
from fastapi import FastAPI

from meta_harness import cli, inbound, passes, problems, retrying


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
    assert cli.count("    _run(") == 6, (
        "the event, task and planner services, the edge, the sandbox agent and the scheduler"
    )


def test_uvicorn_flushes_the_edge_before_it_raises_sigterm_again() -> None:
    """A child runs the real signal handler: neither an atexit hook nor a finally around serve can save it."""
    stopped = subprocess.run([sys.executable, __file__], capture_output=True, text=True, timeout=20)
    assert stopped.returncode == -signal.SIGTERM, stopped.stderr
    assert stopped.stdout.splitlines() == ["failure first", "failure at shutdown", "flushed"]


if __name__ == "__main__":
    # No requests or background timer: the last log line comes from the app's own teardown.
    problems.install(
        "console",
        lambda kind, payload, **fields: print(payload["message"], flush=True),
        flush=lambda timeout: print("flushed", flush=True),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        logging.warning("failure %s", "first")
        yield
        assert not passes.statuses()
        logging.warning("failure %s", "at shutdown")

    class Stopping(uvicorn.Server):
        async def main_loop(self) -> None:
            signal.raise_signal(signal.SIGTERM)

    uvicorn.Server = Stopping
    cli._run(FastAPI(lifespan=lifespan), "127.0.0.1", 0, None)
