"""Two gateways on one port, as an update swaps them (deploy/vm/gateway_serve.py): the old one, told to stop,
finishes the call it has, and the new one takes the next call."""

import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

LAUNCHER = Path(__file__).resolve().parents[1] / "deploy" / "vm" / "gateway_serve.py"

APP = """
import asyncio
import os

from fastapi import FastAPI


def create_app() -> FastAPI:
    app = FastAPI()

    @app.get("/who")
    async def who() -> dict:
        return {"pid": os.getpid()}

    @app.post("/slow")
    async def slow() -> dict:
        await asyncio.sleep(2)
        return {"pid": os.getpid()}

    return app
"""

pytestmark = pytest.mark.skipif(not hasattr(socket, "SO_REUSEPORT"), reason="needs SO_REUSEPORT")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _gateway(tmp_path: Path, port: int, *own: str) -> subprocess.Popen:
    """A gateway serving the test's app on PORT, started as the unit starts one, once it has started."""
    process = subprocess.Popen(
        [sys.executable, "-P", str(LAUNCHER), str(port), "10", "--app", "app:create_app", *own],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(tmp_path)},
        stderr=subprocess.PIPE,
        text=True,
    )
    for line in process.stderr:
        if "Application startup complete" in line:
            # Read on, or a full pipe stops the server.
            threading.Thread(target=process.stderr.read, daemon=True).start()
            return process
    raise AssertionError(f"the gateway did not start: {process.wait()}")


def test_the_old_gateway_finishes_its_call_and_the_new_one_takes_the_next(tmp_path):
    (tmp_path / "app.py").write_text(APP)
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    old = _gateway(tmp_path, port)
    new = None
    try:
        answers: list[httpx.Response] = []
        running = threading.Thread(target=lambda: answers.append(httpx.post(f"{url}/slow", timeout=10)))
        running.start()
        time.sleep(0.3)

        new = _gateway(tmp_path, port)
        old.send_signal(signal.SIGTERM)
        time.sleep(0.3)
        after = httpx.get(f"{url}/who", timeout=5).json()

        running.join(10)
        assert after == {"pid": new.pid}, "the new gateway takes the next call"
        assert [answer.json() for answer in answers] == [{"pid": old.pid}], "the old one finishes its call"
        # uvicorn ends by raising the signal it was stopped with, which systemd takes as a clean stop.
        assert old.wait(10) in (0, -signal.SIGTERM)
    finally:
        for process in (old, new):
            if process and process.poll() is None:
                process.kill()


def test_each_gateway_answers_on_its_own_port_where_an_update_reads_its_health(tmp_path):
    """On the shared port the kernel may hand a call to either one."""
    (tmp_path / "app.py").write_text(APP)
    port, first_own, second_own = _free_port(), _free_port(), _free_port()
    first = _gateway(tmp_path, port, "--own", str(first_own))
    second = None
    try:
        second = _gateway(tmp_path, port, "--own", str(second_own))

        assert httpx.get(f"http://127.0.0.1:{first_own}/who", timeout=5).json() == {"pid": first.pid}
        assert httpx.get(f"http://127.0.0.1:{second_own}/who", timeout=5).json() == {"pid": second.pid}
    finally:
        for process in (first, second):
            if process and process.poll() is None:
                process.kill()
