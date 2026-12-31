"""Which parts of GitHub are up, from GitHub's public status page.

A pull request whose required checks never started is not something a person can fix while GitHub Actions
itself is down: GitHub starts no workflow then, and a restart of the checks only starts none again. The same
holds for every part of GitHub Muxxy works through: its API, pull requests, Git and issues. Muxxy polls GitHub and uses no webhooks. The
registry of outside systems (outside.py) reads each part here, and the Task Manager, the planner and the
scheduler wait out an outage instead of retrying into it or asking a person about it.

The status page is public and needs no credential. A page that cannot be read, or that does not list a part,
reads as up: the work is then judged as it was before this was read, and nothing waits on a guess.
"""

import logging
import time

import httpx

from meta_harness import remote

log = logging.getLogger("meta_harness.github_status")

COMPONENTS_URL = "https://www.githubstatus.com/api/v2/components.json"
ACTIONS = "Actions"
# The parts of GitHub the status page lists that Muxxy works through.
COMPONENTS = ("Actions", "Pull Requests", "API Requests", "Git Operations", "Issues")
OPERATIONAL = "operational"
# The one status that says a part is down. Any other that is not operational is trouble (outside.py State.trouble).
MAJOR_OUTAGE = "major_outage"
# The trouble in which some of the work a part runs fails for its own reasons (outside.py State.partial).
PARTIAL_OUTAGE = "partial_outage"
# How long one reading of the status page stands, so a pass over many tasks reads it once.
FRESH_SECONDS = 60.0

_read: tuple[float, dict[str, str]] | None = None


async def components(transport: httpx.AsyncBaseTransport | None = None) -> dict[str, str]:
    """Each listed part of GitHub that is not operational, with the status the page gives it: a partial or
    major outage, degraded performance or maintenance. Empty when all are up or the page cannot be read."""
    global _read
    if _read is not None and time.monotonic() - _read[0] < FRESH_SECONDS:
        return dict(_read[1])
    found = await _components(transport)
    _read = (time.monotonic(), found)
    return dict(found)


async def actions_down(transport: httpx.AsyncBaseTransport | None = None) -> bool:
    """Whether GitHub's status page says GitHub Actions has a major outage. False for anything less, and when the
    page cannot be read or does not list Actions."""
    return (await components(transport)).get(ACTIONS) == MAJOR_OUTAGE


def forget() -> None:
    """Drop the last reading, so the next call reads the page again."""
    global _read
    _read = None


async def _components(transport: httpx.AsyncBaseTransport | None) -> dict[str, str]:
    try:
        async with remote.connect("github status", transport=transport, timeout=5.0) as page:
            listed = (await page.get(COMPONENTS_URL)).get("components") or []
    except (remote.Unreachable, remote.Refused, AttributeError) as err:
        log.warning(
            "GitHub's status page could not be read, so GitHub is taken as up; it is read again: %s",
            err,
            extra={"problem": "outside"},
        )
        return {}
    found: dict[str, str] = {}
    for component in listed:
        if not isinstance(component, dict) or component.get("name") not in COMPONENTS:
            continue
        status = str(component.get("status") or OPERATIONAL)
        if status != OPERATIONAL:
            log.info("GitHub's status page says %s is %s", component["name"], status)
            found[str(component["name"])] = status
    return found
