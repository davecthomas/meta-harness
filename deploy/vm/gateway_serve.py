"""Serves the HTTP Gateway on a port a second gateway can hold at the same time (docs/specs/deploys-disrupt-no-work.md).

An update starts the new gateway beside the running one (deploy/vm/services.sh, swap_gateway). Both listen with
SO_REUSEPORT, and the kernel shares new calls between them. Told to stop, the old one closes its socket at once,
so new calls go to the new one, and finishes the calls it has. The socket listens only once the app has started,
so no call waits on a gateway that is still starting.

Each slot also listens on a port of its own, on loopback only, so an update reads the new slot's /health and never
the old one's. The unit runs it with the gateway's own Python, from the gateway's release
(deploy/vm/units/mh-gateway@.service):

    python -P gateway_serve.py PORT GRACE [--own PORT] [--app MODULE:FACTORY]
"""

import argparse
import socket

import uvicorn

APP = "ai_api_unified_http.app:create_app"


def _socket(host: str, port: int, shared: bool) -> socket.socket:
    """A bound socket, not yet listening: uvicorn listens once the app has started."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if shared:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    sock.bind((host, port))
    return sock


def main(port: int, grace: int, own: int | None = None, app: str = APP) -> None:
    """Serves APP's factory on PORT, beside any other server that listens there with SO_REUSEPORT, and on OWN, a
    loopback port no other gateway holds. Told to stop, it waits up to GRACE seconds for running calls: the harness
    sets no limit on a model turn."""
    sockets = [_socket("0.0.0.0", port, shared=True)]
    if own is not None:
        sockets.append(_socket("127.0.0.1", own, shared=False))
    uvicorn.Server(uvicorn.Config(app, factory=True, timeout_graceful_shutdown=grace)).run(sockets=sockets)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Serves the HTTP Gateway beside another on the same port.")
    parser.add_argument("port", type=int)
    parser.add_argument("grace", type=int)
    parser.add_argument("--own", type=int, default=None)
    parser.add_argument("--app", default=APP)
    given = parser.parse_args()
    main(given.port, given.grace, given.own, given.app)
