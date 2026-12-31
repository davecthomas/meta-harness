"""Check the log sink with the edge's existing Logs Viewer access, only for a planner probe."""

import re
import time
from typing import Any

import httpx
import jwt

from meta_harness import environment, remote, retrying
from meta_harness.edge import logs

HEADER = "X-MH-Log-Probe"
_AUDIT_ONLY = re.compile(
    r'NOT\s+LOG_ID\("(?:cloud|external)audit\.googleapis\.com/(?:activity|system_event|access_transparency)"\)',
    re.I,
)


def headers(key: str) -> dict[str, str]:
    """Never send the service key to the public console address."""
    claims = {"aud": f"mh-edge:logs:{environment.MH_PROJECT().strip()}", "exp": int(time.time()) + 60}
    return {HEADER: jwt.encode(claims, key, algorithm="HS256")}


def _complete(sink: Any, project: str) -> bool:
    """A matching request cannot rule out sampling. Accept only the default audit exclusions."""
    if not isinstance(sink, dict):
        return False
    exclusions = sink.get("exclusions", [])
    rule = sink.get("filter", "")
    return (
        sink.get("destination") == f"logging.googleapis.com/projects/{project}/locations/global/buckets/_Default"
        and sink.get("disabled", False) is False
        and isinstance(exclusions, list)
        and all(isinstance(item, dict) and item.get("disabled") is True for item in exclusions)
        and isinstance(rule, str)
        and all(_AUDIT_ONLY.fullmatch(term.strip()) for term in re.split(r"\s+AND\s+", rule) if term)
    )


async def check(ticket: str, key: str, transport: httpx.AsyncBaseTransport | None) -> bool | None:
    """Return no extra information on an ordinary health check, including on a bad ticket."""
    project = environment.MH_PROJECT().strip()
    if not ticket or not key.strip() or not re.fullmatch(r"[a-z0-9-]{1,63}", project):
        return None
    try:
        jwt.decode(
            ticket, key.strip(), algorithms=["HS256"], audience=f"mh-edge:logs:{project}", options={"require": ["exp"]}
        )
    except jwt.PyJWTError:
        return None
    try:
        async with remote.connect("google cloud", transport=transport, timeout=3, policy=retrying.QUICK) as cloud:
            token = await cloud.get(logs.METADATA_TOKEN, headers={"Metadata-Flavor": "Google"})
            bearer = token.get("access_token") if isinstance(token, dict) else None
            if not isinstance(bearer, str) or not re.fullmatch(r"[!-~]+", bearer):
                return False
            sink = await cloud.get(
                f"https://logging.googleapis.com/v2/projects/{project}/sinks/_Default", headers=remote.bearer(bearer)
            )
    except (remote.Refused, remote.Unreachable):
        return False
    return _complete(sink, project)
