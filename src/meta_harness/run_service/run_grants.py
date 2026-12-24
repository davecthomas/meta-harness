"""Issues, reads and revokes run grants on ai-api-unified-http (the HTTP Gateway).

A run grant is the HTTP Gateway's record of what one run may do: one engine
and model, a spend limit, and an expiry. Issuing one returns a grant key. The
worker hands only the grant key to the harness server, so pi never sees the
gateway's API key, cannot pick its own model, and stops at the spend limit.

The worker authenticates with GATEWAY_API_KEY. run_harness, the design's run
service run activity, asks for each run's grant and revokes it.

Environment: GATEWAY_URL (default http://localhost:8080), GATEWAY_API_KEY.
"""

from typing import Any

from meta_harness import remote
from meta_harness import errors
from meta_harness import environment

GATEWAY_URL = environment.GATEWAY_URL() or "http://localhost:8080"
REQUEST_TIMEOUT_SECONDS = 10.0


class RunGrantError(errors.OutsideError, RuntimeError):
    """The HTTP Gateway refused or could not serve a run-grant request."""

    def __init__(self, message: str, status: int | None) -> None:
        super().__init__(message)
        self.status = status


def gateway_key() -> str | None:
    return environment.GATEWAY_API_KEY()


def _client() -> remote.Remote:
    return remote.connect("gateway", GATEWAY_URL, remote.bearer(gateway_key() or ""), timeout=REQUEST_TIMEOUT_SECONDS)


async def issue(
    run_id: str,
    engine: str,
    model: str,
    spend_limit_usd: str,
    ttl_seconds: int,
    workflow_id: str,
    tags: dict[str, str],
    profile_id: str | None = None,
    caller_id: str | None = None,
) -> dict[str, Any]:
    """POST /v1/run-grants. Asking again for a live run returns a new key for the same grant. profile_id: the
    model profile of the user whose keys pay for the run; None for the deployment's own keys. caller_id: the
    user the run is for (user_keys.user_id), whom the gateway's cost records name; None for the deployment's own
    work. The repo goes in tags, as `project`."""
    body = {
        "run_id": run_id,
        "engine": engine,
        "model": model,
        "spend_limit_usd": spend_limit_usd,
        "ttl_seconds": ttl_seconds,
        "workflow_id": workflow_id,
        "session_id": workflow_id,
        "tags": tags,
    }
    if profile_id:
        body["profile_id"] = profile_id
    if caller_id:
        body["caller_id"] = caller_id
    try:
        async with _client() as gateway:
            return await gateway.post("/v1/run-grants", json=body)
    except remote.Unreachable as err:
        raise RunGrantError(f"no HTTP Gateway at {GATEWAY_URL}: {err}", None) from err
    except remote.Refused as err:
        raise RunGrantError(f"the HTTP Gateway refused the run grant ({err.status}): {err.detail}", err.status) from err


async def read(run_id: str) -> dict[str, Any] | None:
    """GET /v1/run-grants/{run_id}, or None when the run has no live grant."""
    try:
        async with _client() as gateway:
            return await gateway.get(f"/v1/run-grants/{run_id}")
    except remote.Unreachable as err:
        raise RunGrantError(f"no HTTP Gateway at {GATEWAY_URL}: {err}", None) from err
    except remote.Refused as err:
        if err.status == 404:
            return None
        raise RunGrantError(
            f"the HTTP Gateway did not read the run grant ({err.status}): {err.detail}", err.status
        ) from err


async def get(run_id: str) -> dict[str, Any] | None:
    """read(), or None too when the gateway cannot say."""
    try:
        return await read(run_id)
    except RunGrantError:
        return None


async def revoke(run_id: str) -> dict[str, Any]:
    """DELETE /v1/run-grants/{run_id}. Revoking a grant that is gone succeeds with revoked false."""
    try:
        async with _client() as gateway:
            return await gateway.delete(f"/v1/run-grants/{run_id}")
    except remote.Unreachable as err:
        raise RunGrantError(f"no HTTP Gateway at {GATEWAY_URL}: {err}", None) from err
    except remote.Refused as err:
        raise RunGrantError(
            f"the HTTP Gateway did not revoke the run grant ({err.status}): {err.detail}", err.status
        ) from err
