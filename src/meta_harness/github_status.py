"""Whether GitHub Actions is up, from GitHub's public status page.

A pull request whose required checks never started is not something a person can fix while GitHub Actions
itself is down: GitHub starts no workflow then, and a restart of the checks only starts none again. The Task
Manager reads this before it restarts a pull request's checks or asks anyone about them, and waits out an
outage instead (supervisor/rules.py, checks_outage).

The status page is public and needs no credential. A page that cannot be read, or that does not list Actions,
reads as up: the checks are then judged as they were before this was read, and nothing waits on a guess.
"""

import logging
import time

import httpx

from meta_harness import retrying

log = logging.getLogger("meta_harness.github_status")

COMPONENTS_URL = "https://www.githubstatus.com/api/v2/components.json"
ACTIONS = "Actions"
OPERATIONAL = "operational"
# How long one reading of the status page stands, so a pass over many tasks reads it once.
FRESH_SECONDS = 60.0

_read: tuple[float, bool] | None = None


async def actions_down(transport: httpx.AsyncBaseTransport | None = None) -> bool:
    """Whether GitHub's status page says GitHub Actions is not operational: a partial or major outage,
    degraded performance or maintenance. False when the page cannot be read or does not list Actions."""
    global _read
    if _read is not None and time.monotonic() - _read[0] < FRESH_SECONDS:
        return _read[1]
    down = await _actions_down(transport)
    _read = (time.monotonic(), down)
    return down


def forget() -> None:
    """Drop the last reading, so the next call reads the page again."""
    global _read
    _read = None


async def _actions_down(transport: httpx.AsyncBaseTransport | None) -> bool:
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(5.0, connect=3.0),
            transport=retrying.async_transport(transport, policy=retrying.QUICK),
        ) as http:
            response = await http.get(COMPONENTS_URL)
        response.raise_for_status()
        components = response.json().get("components") or []
    except (httpx.HTTPError, ValueError, AttributeError) as err:
        log.warning("GitHub's status page could not be read, so GitHub Actions is taken as up: %s", err)
        return False
    for component in components:
        if isinstance(component, dict) and component.get("name") == ACTIONS:
            status = str(component.get("status") or OPERATIONAL)
            if status != OPERATIONAL:
                log.warning("GitHub's status page says GitHub Actions is %s", status)
            return status != OPERATIONAL
    return False
