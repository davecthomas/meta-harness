"""The Inbox's items that inform: what Muxxy did on its own that a sysadmin should know, asking nothing.

    POST /v1/sysadmin/informs/read    marks items read for the sysadmin asking, so they leave their Inbox

GET /v1/needs serves them in `informs`, beside the needs and never counted with them (needs.py). Each is decided
here, from the events that record what happened, and the console draws what it is served: a link, no button
(docs/specs/system-health.md, Notifications). Only a sysadmin is served any: what they tell is the deployment's.

Each kind of item is one entry in BUILDERS, by the event that records it. `health_goal_started` is registered by
the story that starts sysadmin goals: until it emits one, its entry finds nothing.
"""

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from meta_harness import db

log = logging.getLogger("meta_harness.planner")

# How far back an item is listed: a week, as long as System health keeps a problem.
KEPT = timedelta(days=7)
# The newest events read for them: more than a week of automatic filings and starts, which their limits cap.
NEWEST = 200
# Who acted, in the events, when System health acted with no person (health/filing.py, the automatic start).
FILED_ON_ITS_OWN = "automatic"
STARTED_ON_ITS_OWN = "auto_start"
# The Health page, where an item goes when its own link is not known.
HEALTH_PAGE = "/sysadmin/health"
TITLE_CHARS = 120


def _issue_filed(payload: dict[str, Any], problem: dict[str, Any]) -> dict[str, Any] | None:
    """An issue System health filed, or linked a problem to, with no person asking. One a sysadmin filed is theirs
    already, and informs nobody."""
    if payload.get("by") != FILED_ON_ITS_OWN:
        return None
    what = (
        "System health found this problem's open issue and linked the problem to it."
        if payload.get("linked")
        else "System health filed an issue for this problem."
    )
    url = problem.get("issue_url") or ""
    return {"kind": "issue_filed", "what": what, "href": url, "to": "" if url else HEALTH_PAGE}


def _goal_started(payload: dict[str, Any], problem: dict[str, Any]) -> dict[str, Any] | None:
    """A sysadmin goal System health started by itself, under its automatic start setting."""
    goal_id = str(payload.get("goal_id") or "")
    if payload.get("by") != STARTED_ON_ITS_OWN or not goal_id:
        return None
    return {
        "kind": "goal_started",
        "what": "System health started a goal to fix this problem.",
        "to": f"/goals/{goal_id}",
    }


# Each kind of item, by the event that records what happened.
BUILDERS: dict[str, Callable[[dict[str, Any], dict[str, Any]], dict[str, Any] | None]] = {
    "health_issue_filed": _issue_filed,
    "health_goal_started": _goal_started,
}


def _at(event: dict[str, Any]) -> datetime | None:
    """When the event happened, or None when it does not say."""
    try:
        return datetime.fromisoformat(str(event["time_utc"]).replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return None


def _problems(signatures: set[str]) -> dict[str, dict[str, Any]]:
    """Each named problem's message and issue link, as System health keeps them."""
    if not signatures:
        return {}
    with db.connect(autocommit=True) as conn:
        rows = conn.execute(
            "SELECT signature, message, issue_url FROM planner.health_problem WHERE signature = ANY(%s)",
            (sorted(signatures),),
        ).fetchall()
    return {row[0]: {"message": row[1], "issue_url": row[2]} for row in rows}


def _read(who: str, keys: list[str]) -> set[str]:
    """Which of the keys this user has read."""
    if not keys:
        return set()
    with db.connect(autocommit=True) as conn:
        rows = conn.execute(
            "SELECT key FROM planner.inbox_read WHERE operator = %s AND key = ANY(%s)", (who, keys)
        ).fetchall()
    return {row[0] for row in rows}


def gather(events: Any, who: str, now: datetime | None = None) -> list[dict[str, Any]]:
    """The items that inform this user, newest first, less those they read. events: the event client.

    Each item: key, kind, title (the problem), what (one sentence on what happened), to (a console path) or href
    (a page outside the console), and at (when it happened)."""
    now = now or datetime.now(UTC)
    page = events.read(0, NEWEST, before_position=2**62, event_type=",".join(BUILDERS))["events"]
    recent = [e for e in page if (at := _at(e)) is None or now - at <= KEPT]
    problems = _problems({str((e.get("payload") or {}).get("signature") or "") for e in recent} - {""})
    found = []
    for event in sorted(recent, key=lambda e: e["position"], reverse=True):
        payload = event.get("payload") or {}
        signature = str(payload.get("signature") or "")
        problem = problems.get(signature, {})
        built = BUILDERS[event["event_type"]](payload, problem) if event["event_type"] in BUILDERS else None
        if built is None:
            continue
        at = _at(event)
        title = (problem.get("message") or f"Problem {signature[:12]}")[:TITLE_CHARS]
        found.append(
            {
                "key": f"{event['event_type']}:{event['position']}",
                "title": title,
                "href": "",
                "to": "",
                **built,
                "at": at.isoformat() if at else "",
            }
        )
    seen = _read(who, [item["key"] for item in found])
    return [item for item in found if item["key"] not in seen]


def mark_read(who: str, keys: list[str]) -> int:
    """Marks the items read for this user, so they leave their Inbox. Returns how many were new."""
    keys = sorted({k for k in keys if k})
    if not keys:
        return 0
    with db.connect(autocommit=True) as conn:
        done = conn.execute(
            "INSERT INTO planner.inbox_read (operator, key) SELECT %s, unnest(%s::text[]) ON CONFLICT DO NOTHING",
            (who, keys),
        )
        return done.rowcount
