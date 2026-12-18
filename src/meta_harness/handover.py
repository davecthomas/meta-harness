"""Serves an app on a port its next copy can hold at the same time, so a deploy hands the port over with no gap
(docs/technical-design.md, "Deploys").

A deploy starts the new copy beside the running one (deploy/vm/services.sh, swap_slot). Both listen with
SO_REUSEPORT, and the kernel shares new calls between them. Told to stop, the old one closes its socket at once, so
new calls go to the new one, and finishes the calls it has. A call still waiting to be accepted moves to the new one
too (deploy/vm/boot.sh sets tcp_migrate_req). The socket listens only once the app has started, so no call waits on
a copy that is still starting. Each copy also listens on a port of its own, on loopback only, where a deploy reads
the new copy's /health and never the old one's.

Muxxy's services serve through it with `mh <service> serve --own PORT` (cli.py). The HTTP Gateway's image holds no
meta-harness, so a gateway slot runs this file as a script, with the gateway's own Python
(deploy/vm/units/mh-gateway@.service). It imports nothing but the standard library and uvicorn:

    python -P handover.py PORT GRACE [--own PORT] [--app MODULE:FACTORY]
"""

import argparse
import socket
import sys
from typing import Any

import uvicorn

GATEWAY = "ai_api_unified_http.app:create_app"
# The status uvicorn.run exits with when the app never started.
STARTUP_FAILED = 3


def _socket(host: str, port: int, shared: bool) -> socket.socket:
    """A bound socket, not yet listening: uvicorn listens once the app has started."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if shared:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    sock.bind((host, port))
    return sock


def serve(app: Any, host: str, port: int, grace: int, own: int | None = None, **config: Any) -> None:
    """Serves APP on HOST:PORT. With OWN, PORT is shared with any other copy that listens there with SO_REUSEPORT,
    and OWN is a loopback port this copy holds alone; without it, the copy holds PORT alone, as any server does.
    Told to stop, it waits up to GRACE seconds for running calls. CONFIG goes to uvicorn as it is."""
    sockets = [_socket(host, port, shared=own is not None)]
    if own is not None:
        sockets.append(_socket("127.0.0.1", own, shared=False))
    server = uvicorn.Server(uvicorn.Config(app, timeout_graceful_shutdown=grace, **config))
    server.run(sockets=sockets)
    if not server.started:
        # The app never started: exit as uvicorn.run does, so systemd and Cloud Run see a failure.
        sys.exit(STARTUP_FAILED)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Serves an app beside its next copy on the same port.")
    parser.add_argument("port", type=int)
    parser.add_argument("grace", type=int)
    parser.add_argument("--own", type=int, default=None)
    parser.add_argument("--app", default=GATEWAY)
    given = parser.parse_args()
    serve(given.app, "0.0.0.0", given.port, given.grace, given.own, factory=True)
