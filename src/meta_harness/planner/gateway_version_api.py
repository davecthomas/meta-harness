"""Which HTTP Gateway runs, and which ai-api-unified library it was built with, for the console's footer.

    GET /v1/version/gateway    {"gateway": "3.2.0", "library": "4.22.0"}

The gateway names both in its own health answer, so this says what runs, never what deploy/vm/gateway.ref asks for:
the two differ while an update is under way and after one that went back. The planner answers because the edge runs
outside the server and cannot reach the gateway. The edge answers `/v1/version`, Muxxy's own version, by itself.
"""

from collections.abc import Callable

from meta_harness import spoken
import httpx
from fastapi import Depends, FastAPI

from meta_harness import environment, remote, retrying

# The gateway answers this from memory, on the same server. A footer is not worth a longer wait.
TIMEOUT_SECONDS = 5.0


def register(app: FastAPI, operator: Callable[..., str], transport: httpx.AsyncBaseTransport | None = None) -> None:
    """Adds the route. transport: a test's stand-in for the gateway."""

    @app.get(
        "/v1/version/gateway",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Tells you the version of the gateway and of its ai-api-unified library.",
                (
                    "which gateway version is running",
                    "what version is the gateway",
                    "show the gateway version",
                ),
            )
        ),
    )
    async def gateway_version(who: str = Depends(operator)) -> dict[str, str | None]:
        """The version of the gateway that runs and of its ai-api-unified library. Each is null when the gateway
        does not name it, and both are where no gateway is set up. 502 when the gateway cannot be read."""
        url = environment.GATEWAY_URL().rstrip("/")
        if not url:
            return {"gateway": None, "library": None}
        async with remote.connect(
            "gateway", url, transport=transport, timeout=TIMEOUT_SECONDS, policy=retrying.QUICK
        ) as gateway:
            found = await gateway.get("/health")
        said = found if isinstance(found, dict) else {}
        return {"gateway": said.get("service_version") or None, "library": said.get("library_version") or None}
