"""Two copies of a server on one port, as an update swaps them (src/meta_harness/handover.py): the old one, told
to stop, finishes the call it has, and the new one takes the next call. The HTTP Gateway runs the file as a script,
and Muxxy's services through `mh <service> serve --own`."""

import ast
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

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "src" / "meta_harness" / "handover.py"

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


def _gateway(tmp_path: Path, port: int) -> tuple[subprocess.Popen, int]:
    """A copy serving the test's app on PORT, and on an own port it returns, started as a slot's unit starts one,
    once it has started."""
    own = _free_port()
    process = subprocess.Popen(
        [sys.executable, "-P", str(LAUNCHER), str(port), "10", "--app", "app:create_app", "--own", str(own)],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(tmp_path)},
        stderr=subprocess.PIPE,
        text=True,
    )
    for line in process.stderr:
        if "Application startup complete" in line:
            # Read on, or a full pipe stops the server.
            threading.Thread(target=process.stderr.read, daemon=True).start()
            return process, own
    raise AssertionError(f"the gateway did not start: {process.wait()}")


def test_the_old_gateway_finishes_its_call_and_the_new_one_takes_the_next(tmp_path):
    (tmp_path / "app.py").write_text(APP)
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    old, _ = _gateway(tmp_path, port)
    new = None
    try:
        answers: list[httpx.Response] = []
        running = threading.Thread(target=lambda: answers.append(httpx.post(f"{url}/slow", timeout=10)))
        running.start()
        time.sleep(0.3)

        new, _ = _gateway(tmp_path, port)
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
    port = _free_port()
    first, first_own = _gateway(tmp_path, port)
    second = None
    try:
        second, second_own = _gateway(tmp_path, port)

        assert httpx.get(f"http://127.0.0.1:{first_own}/who", timeout=5).json() == {"pid": first.pid}
        assert httpx.get(f"http://127.0.0.1:{second_own}/who", timeout=5).json() == {"pid": second.pid}
    finally:
        for process in (first, second):
            if process and process.poll() is None:
                process.kill()


def test_a_server_with_no_own_port_holds_its_port_alone(tmp_path):
    """Two copies share a port only when both say so: a second `mh planner serve` on a developer's machine fails
    rather than taking half the calls."""
    from meta_harness import handover

    port = _free_port()
    alone = handover._socket("127.0.0.1", port, shared=False)
    alone.listen()
    try:
        with pytest.raises(OSError):
            handover._socket("127.0.0.1", port, shared=True)
    finally:
        alone.close()


def test_the_launcher_imports_nothing_the_gateways_image_lacks():
    """A gateway slot runs the file with the gateway's own Python, which has no meta-harness."""
    tree = ast.parse(LAUNCHER.read_text())
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in (node.names if isinstance(node, ast.Import) else [ast.alias(node.module or "")])
    }
    assert imported <= {"argparse", "socket", "sys", "typing", "uvicorn"}, imported


def test_every_service_on_the_vm_serves_through_the_launcher_and_the_ones_with_work_of_their_own_bid_to_lead():
    """The planner's own work and the scheduler's admission run in one copy only (passes.lead); the event and
    task services have none."""
    cli = (ROOT / "src" / "meta_harness" / "cli.py").read_text()
    for name in ("events", "tasks", "planner", "scheduler"):
        body = cli.split(f"def {name}_serve(")[1].split("\n\n\n")[0]
        assert "own: int | None" in body and "_run(" in body and ", own)" in body, name
    assert "create_app(events_client, tracker, tasks_client, lead=True)" in cli
    assert "create_app(_admission(), lead=True)" in cli


def test_a_copy_whose_app_never_starts_exits_with_a_failure(tmp_path):
    """systemd and Cloud Run read the exit: one that said success hid a service that never started."""
    (tmp_path / "app.py").write_text(
        "from contextlib import asynccontextmanager\n"
        "from fastapi import FastAPI\n\n\n"
        "@asynccontextmanager\n"
        "async def broken(app):\n"
        "    raise RuntimeError('no database')\n"
        "    yield\n\n\n"
        "def create_app() -> FastAPI:\n"
        "    return FastAPI(lifespan=broken)\n"
    )
    run = subprocess.run(
        [sys.executable, "-P", str(LAUNCHER), str(_free_port()), "1", "--app", "app:create_app"],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert run.returncode == 3, run.stderr[-500:]
