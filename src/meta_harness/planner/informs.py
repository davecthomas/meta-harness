"""The Inbox's items that inform: what Muxxy did on its own that a sysadmin should know, asking nothing.

    POST /v1/sysadmin/informs/read    marks items read for the sysadmin asking, so they leave their Inbox

GET /v1/needs serves them in `informs`, beside the needs and never counted with them (needs.py). Each is decided
here, from the events that record what happened, and the console draws what it is served: a link, no button
(docs/specs/system-health.md, Notifications). Only a sysadmin is served any: what they tell is the deployment's.

Each kind of item is one entry in BUILDERS, by the event that records it. `health_goal_started` is registered by
the story that starts sysadmin goals: until it emits one, its entry finds nothing.
"""

import logging
import threading
import time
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
# How long the items worked out from the events serve every sysadmin's poll before they are worked out again.
CACHED_SECONDS = 30.0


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
    # The issue as the filing recorded it, else as System health keeps it now.
    url = str(payload.get("url") or problem.get("issue_url") or "")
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
        at = datetime.fromisoformat(str(event["time_utc"]).replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return None
    return at if at.tzinfo is not None else at.replace(tzinfo=UTC)


def _problems(signatures: set[str]) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Finds each named problem's message and issue link, as System health keeps them, for an event's payload.

    An event from before signatures included the file names an older signature: the row moved from it holds the
    problem. Failing that, among the rows that share it as their template signature, the one whose issue the
    event names; when none does, the event says which problem only ambiguously, and no row is shown for it."""
    own: dict[str, dict[str, Any]] = {}
    moved: dict[str, dict[str, Any]] = {}
    shared: dict[str, list[dict[str, Any]]] = {}
    if signatures:
        named = sorted(signatures)
        with db.connect(autocommit=True) as conn:
            rows = conn.execute(
                "SELECT signature, template_signature, split_from, message, issue_url, issue_ref "
                "FROM planner.health_problem WHERE signature = ANY(%s) OR split_from = ANY(%s) "
                "OR template_signature = ANY(%s) ORDER BY last_seen",
                (named, named, named),
            ).fetchall()
        for signature, template, split_from, message, issue_url, issue_ref in rows:
            row = {"message": message, "issue_url": issue_url, "issue_ref": issue_ref}
            own[signature] = row
            if split_from:
                moved[split_from] = row
            if template:
                shared.setdefault(template, []).append(row)

    def found(payload: dict[str, Any]) -> dict[str, Any]:
        signature = str(payload.get("signature") or "")
        if signature in own:
            return own[signature]
        if signature in moved:
            return moved[signature]
        ref = str(payload.get("ref") or "")
        same = [row for row in shared.get(signature, []) if ref and row["issue_ref"] == ref]
        return same[0] if len(same) == 1 else {}

    return found


def _read(who: str, keys: list[str]) -> set[str]:
    """Which of the keys this user has read."""
    if not keys:
        return set()
    with db.connect(autocommit=True) as conn:
        rows = conn.execute(
            "SELECT key FROM planner.inbox_read WHERE operator = %s AND key = ANY(%s)", (who, keys)
        ).fetchall()
    return {row[0] for row in rows}


# The items as last worked out, and when: (monotonic time, items). Read and written under _lock.
_cached: tuple[float, list[dict[str, Any]]] | None = None
_lock = threading.Lock()


def forget() -> None:
    """Forgets the items worked out, so the next read works them out again: for tests."""
    global _cached
    with _lock:
        _cached = None


def _items(events: Any, now: datetime) -> list[dict[str, Any]]:
    """Every item of the last week, newest first, for any sysadmin: from the events that record what happened."""
    since = (now - KEPT).isoformat()
    page = events.read(0, NEWEST, before_position=2**62, event_type=",".join(BUILDERS), since=since)["events"]
    # An event with no readable time cannot be placed in the week, so it is left out.
    timed = [(event, at) for event in page if (at := _at(event)) is not None and now - at <= KEPT]
    problems = _problems({str((e.get("payload") or {}).get("signature") or "") for e, _ in timed} - {""})
    found: list[dict[str, Any]] = []
    for event, at in sorted(timed, key=lambda pair: pair[0]["position"], reverse=True):
        payload = event.get("payload") or {}
        signature = str(payload.get("signature") or "")
        problem = problems(payload)
        builder = BUILDERS.get(str(event.get("event_type") or ""))
        built = builder(payload, problem) if builder else None
        if built is None:
            continue
        title = (problem.get("message") or f"Problem {signature[:12]}")[:TITLE_CHARS]
        key = f"{event['event_type']}:{event['position']}"
        found.append({"key": key, "title": title, "href": "", "to": "", **built, "at": at.isoformat()})
    return found


def gather(events: Any, who: str, now: datetime | None = None) -> list[dict[str, Any]]:
    """The items that inform this user, newest first, less those they read. events: the event client.

    Each item: key, kind, title (the problem), what (one sentence on what happened), to (a console path) or href
    (a page outside the console), and at (when it happened). The items are worked out at most once in
    CACHED_SECONDS for every sysadmin, so each open console's poll does not read the events again."""
    global _cached
    with _lock:
        cached = _cached
    if cached is not None and time.monotonic() - cached[0] < CACHED_SECONDS:
        found = cached[1]
    else:
        found = _items(events, now or datetime.now(UTC))
        with _lock:
            _cached = (time.monotonic(), found)
    seen = _read(who, [item["key"] for item in found])
    return [item for item in found if item["key"] not in seen]


def mark_read(who: str, keys: list[str], now: datetime | None = None) -> int:
    """Marks the items read for this user, so they leave their Inbox, and forgets every read older than an item
    is listed, whose item no read serves any more. Returns how many were new."""
    keys = sorted({k for k in keys if k})
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.inbox_read WHERE read_at < %s", ((now or datetime.now(UTC)) - KEPT,))
        if not keys:
            return 0
        done = conn.execute(
            "INSERT INTO planner.inbox_read (operator, key) SELECT %s, unnest(%s::text[]) ON CONFLICT DO NOTHING",
            (who, keys),
        )
        return done.rowcount
