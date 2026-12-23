"""The egress proxy, run as its container runs it: a retired proxy takes no new egress connection and keeps the
ones it has open, so a replacement beside it cuts no sandbox's work (stack.sh start_egress). And its control
listener binds its address on the ordinary network, whatever its hostname resolves to."""

import http.server
import importlib.util
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import types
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


def _proxy_with(monkeypatch, *, leaves_by: str | None, hostname_is: str):
    """The proxy's module on a machine whose route out leaves by one address (None: it has no route out) and whose
    hostname resolves to another. Only the module's own view of `socket` changes."""
    spec = importlib.util.spec_from_file_location("egress_proxy_under_test", PROXY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    asked = []

    class Datagram:
        def __init__(self, family, kind) -> None:
            assert (family, kind) == (socket.AF_INET, socket.SOCK_DGRAM), "a datagram socket sends nothing to connect"

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> None:
            pass

        def connect(self, address) -> None:
            asked.append(address)
            if leaves_by is None:
                raise OSError(101, "Network is unreachable")

        def getsockname(self):
            return (leaves_by, 40000)

    fake = types.SimpleNamespace(
        socket=Datagram,
        AF_INET=socket.AF_INET,
        SOCK_DGRAM=socket.SOCK_DGRAM,
        gethostname=lambda: "7753c3fc5ed7",
        gethostbyname=lambda name: hostname_is,
    )
    monkeypatch.setattr(module, "socket", fake)
    return module, asked


def test_the_control_listener_binds_the_address_the_route_out_leaves_by(monkeypatch):
    """Docker started the proxy again with the VM, on its ordinary network and on three runs' networks. Its
    hostname was its address on a run's network, the listener bound there, and the worker reached no sandbox:
    every run stopped with "the harness server was not ready within 1 min"."""
    module, asked = _proxy_with(monkeypatch, leaves_by="172.18.0.2", hostname_is="172.24.0.2")
    assert module.ordinary_address() == "172.18.0.2"
    assert asked == [module.ROUTE_OUT]


def test_a_proxy_with_no_route_out_binds_its_hostnames_address_and_says_so(monkeypatch, capsys):
    module, _asked = _proxy_with(monkeypatch, leaves_by=None, hostname_is="172.18.0.2")
    assert module.ordinary_address() == "172.18.0.2"
    assert "no route out" in capsys.readouterr().out
