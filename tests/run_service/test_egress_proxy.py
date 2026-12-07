"""The egress proxy, run as its container runs it: a retired proxy takes no new egress connection and keeps the
ones it has open, so a replacement beside it cuts no sandbox's work (stack.sh start_egress)."""

import http.server
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

PROXY = Path(__file__).resolve().parents[2] / "samples" / "temporal-run-task" / "egress-proxy" / "proxy.py"

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="needs SIGUSR1")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _connect(port: int) -> socket.socket:
    return socket.create_connection(("127.0.0.1", port), timeout=5)


def _ask(conn: socket.socket, upstream: int) -> bytes:
    conn.sendall(f"GET http://127.0.0.1:{upstream}/ HTTP/1.1\r\nHost: 127.0.0.1:{upstream}\r\n\r\n".encode())
    answer = b""
    while chunk := conn.recv(4096):
        answer += chunk
    return answer


@pytest.fixture
def upstream():
    class Ok(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Ok)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()


@pytest.fixture
def proxy(upstream):
    egress, control = _free_port(), _free_port()
    env = {
        **os.environ,
        "EGRESS_PORT": str(egress),
        "CONTROL_PORT": str(control),
        "CONTROL_BIND": "127.0.0.1",
        "EGRESS_ALLOW": f"127.0.0.1:{upstream}",
        "CONTROL_ALLOW": f"127.0.0.1:{upstream}",
    }
    process = subprocess.Popen([sys.executable, "-u", str(PROXY)], env=env, stdout=subprocess.PIPE, text=True)
    for line in process.stdout:
        if "control listener" in line:
            break
    yield process, egress, control
    process.kill()
    process.wait()


def test_a_retired_proxy_refuses_new_egress_and_finishes_what_it_has_open(proxy, upstream):
    process, egress, control = proxy
    assert b"200" in _ask(_connect(egress), upstream)
    held = _connect(egress)

    process.send_signal(signal.SIGUSR1)
    for _ in range(50):
        try:
            _connect(egress).close()
        except ConnectionError:
            # Refused; a connect the listener's queue held as it closed is reset instead.
            break
        time.sleep(0.05)
    else:
        pytest.fail("the retired proxy still takes new egress connections")

    assert b"200" in _ask(held, upstream), "a connection open before it retired goes on"
    assert b"200" in _ask(_connect(control), upstream), "the worker still reaches sandboxes through it"
    assert process.poll() is None, "it runs on until the deploy removes it"
