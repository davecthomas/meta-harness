"""Serves the HTTP Gateway on a port a second gateway can hold at the same time (docs/specs/deploys-disrupt-no-work.md).

An update starts the new gateway beside the running one (deploy/vm/services.sh, swap_gateway). Both listen with
SO_REUSEPORT, and the kernel shares new calls between them. Told to stop, the old one closes its socket at once,
so new calls go to the new one, and finishes the calls it has. The socket listens only once the app has started,
so no call waits on a gateway that is still starting.

The unit runs it with the gateway's own Python (deploy/vm/units/mh-gateway@.service):

    python -P gateway_serve.py PORT GRACE [APP]
"""

import socket
import sys

import uvicorn

APP = "ai_api_unified_http.app:create_app"


def main(port: int, grace: int, app: str = APP) -> None:
    """Serves APP's factory on PORT, beside any other server that listens there with SO_REUSEPORT. Told to stop,
    it waits up to GRACE seconds for running calls: the harness sets no limit on a model turn."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    sock.bind(("0.0.0.0", port))
    uvicorn.Server(uvicorn.Config(app, factory=True, timeout_graceful_shutdown=grace)).run(sockets=[sock])


if __name__ == "__main__":
    main(int(sys.argv[1]), int(sys.argv[2]), *sys.argv[3:4])
