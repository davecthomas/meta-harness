"""The Inbox's items that inform: what happened that a sysadmin should know, asking nothing, such as an issue
System health filed on its own, a user's first sign-in, a task that stopped in another user's goal or a server
Muxxy added or removed by itself.

    POST /v1/sysadmin/informs/read    marks items read for the sysadmin asking, so they leave their Inbox

GET /v1/needs serves them in `informs`, beside the needs and never counted with them (needs.py). Each is decided
here, from the events that record what happened, and the console draws what it is served: a link, no button
(docs/technical-design.md, "Needs and reports"). An item marked `notify` also shows as a notification on every
open console the moment it arrives. Only a sysadmin is served any: what they tell is the deployment's.

Each kind of item is one entry in BUILDERS, by the event that records it.
"""

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from meta_harness import db, display, kept, owners
from meta_harness.config import model_alerts
from meta_harness.costs import machine
from meta_harness.events.types import CHANGES
from meta_harness.health import decision_store, delivery, store as health_store
from meta_harness.planner import actions

log = logging.getLogger("meta_harness.planner")

# How far back an item is listed: a week, as long as System health keeps a problem.
KEPT = delivery.KEPT
# The newest events of each kind read for them, and the most items served. Each kind is read by itself, so a week of
# many stopped tasks does not hide an issue filed.
NEWEST = 200
# Who acted, in the events, when System health filed with no person (health/filing.py).
FILED_ON_ITS_OWN = delivery.AUTOMATIC
# The Health page, where an item goes when its own link is not known.
HEALTH_PAGE = "/sysadmin/health"
# The Users page, where a user's first sign-in goes.
USERS_PAGE = "/sysadmin/users"
# The Scale and cost page, where a change of the servers goes.
SCALE_PAGE = "/sysadmin/scale"
TITLE_CHARS = 120
# Whose work an item is about. That person has it in what needs them, so `gather` leaves it out of their own Inbox.
# No console is served this field.
OWNER = "owner"
# How long the items worked out from the events serve every sysadmin's poll at most. An event of a kind they are
# made from drops them before that (KINDS).
CACHED_SECONDS = 30.0


def _issue_filed(payload: dict[str, Any], problem: dict[str, Any]) -> dict[str, Any]:
    """An automatic filing or link. The event read leaves out issues a sysadmin filed."""
    what = (
        "System health found this problem's open issue and linked the problem to it."
        if payload.get("linked")
        else "System health filed an issue for this problem."
    )
    # The issue as the filing recorded it, else as System health keeps it now.
    url = str(payload.get("url") or problem.get("issue_url") or "")
    return {"kind": "issue_filed", "what": what, "href": url, "to": "" if url else HEALTH_PAGE}


def _first_sign_in(payload: dict[str, Any], problem: dict[str, Any]) -> dict[str, Any] | None:
    """A user signed in for the first time: named by their first name and email, or their email alone when Google
    gave no name. It links to the Users page, and shows as a notification on every open console."""
    email = str(payload.get("email") or "")
    if not email:
        return None
    name = str(payload.get("first_name") or "").strip()
    who = f"{name} ({email})" if name else email
    return {
        "kind": "first_sign_in",
        "title": f"{who} signed in to Muxxy for the first time.",
        "what": "",
        "to": USERS_PAGE,
        "notify": True,
    }


def _model_changed(payload: dict[str, Any], problem: dict[str, Any]) -> dict[str, Any]:
    """Keep the work and date from the notice, even after a sysadmin replaces the model."""
    title, what = actions.model_said(payload["model"], payload["standing"], payload["sunset_date"], payload["used_by"])
    return {
        "kind": model_alerts.CHANGED,
        "title": title,
        "what": what,
        "to": "/config?kind=ai_models#models-to-replace",
        "notify": True,
    }


def _task_stopped(payload: dict[str, Any], problem: dict[str, Any]) -> dict[str, Any] | None:
    """A task stopped stuck in a user's goal (supervisor/stops.py): who owns the goal, which task and why. It links
    to the task, and shows as a notification on every open console. A task of no goal, or of a goal Muxxy runs on
    itself, is no other user's: the sysadmins have it in what needs them. `gather` leaves out the reader's own."""
    owner = str(payload.get("goal_owner") or "").strip().lower()
    if not owner or owners.is_system(owner):
        return None
    named = str(payload.get("title") or payload.get("task"))[:TITLE_CHARS]
    return {
        "kind": "task_stopped",
        "title": f"{owner}'s task stopped: {named}",
        "what": str(payload.get("reason") or ""),
        "to": f"/tasks/{payload.get('task')}",
        "notify": True,
        OWNER: owner,
    }


def _servers_changed(payload: dict[str, Any], problem: dict[str, Any]) -> dict[str, Any] | None:
    """Muxxy by itself added servers for task sandboxes, removed some, or put new ones in the place of others: how many
    task sandboxes all the servers run now and ran before, and how much more or less they cost per month. It links to
    Scale and cost, and shows as a notification on every open console. A change a person asked for informs nobody, and
    neither does one nobody asked for, such as a server deleted by hand. An event of the main server alone, from before
    servers were added, keeps its own words (`_vm_resized`).

    More servers come only from auto-scaling, so the title names it. With auto-scaling off, Muxxy still removes a server
    to fit the limit and replaces one that stays down (costs/autoscale.py), and the event does not say how the switch
    stood, so any other change names Muxxy."""
    now, before = set(payload.get("servers") or {}), set(payload.get("from_servers") or {})
    if now == before:
        return _vm_resized(payload)
    if payload.get("asked_by") != machine.AUTO:
        return None
    added, removed = len(now - before), len(before - now)
    grew = added > removed
    done = _added_and_removed(added, removed)
    runs = _runs("Muxxy" if grew else "It", payload.get("slots"), payload.get("from_slots"))
    return {
        "kind": "servers_changed",
        "title": f"{'Auto-scaling' if grew else 'Muxxy'} {done}.{runs}",
        "what": _cost_change("The servers now cost", payload.get("usd_per_month"), payload.get("from_usd_per_month")),
        "to": SCALE_PAGE,
        "notify": True,
    }


def _added_and_removed(added: int, removed: int) -> str:
    """What was done to the servers: "added a server", "removed 2 servers", or "replaced a server" for as many of each."""

    def servers(count: int) -> str:
        return "a server" if count == 1 else f"{display.number(count)} servers"

    if added == removed:
        return f"replaced {servers(added)}"
    done = [f"{did} {servers(count)}" for did, count in (("added", added), ("removed", removed)) if count]
    return " and ".join(done)


def _runs(who: str, now: int | None, before: int | None) -> str:
    """How many task sandboxes the servers run at once now, against before. "" while either is not known. who: "Muxxy", or
    "It" after a sentence that names Muxxy."""
    if not now or not before:
        return ""
    if now == before:
        return f" {who} can still run {machine.task_sandboxes(now)}."
    way = "up" if now > before else "down"
    return f" {who} can now run {machine.task_sandboxes(now)}, {way} from {display.number(before)}."


def _vm_resized(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Auto-scaling moved the main server to another machine type, as it did before it added servers: how many task
    sandboxes it ran and runs, and how much more or less it costs per month. The machine types stand for the numbers
    when one is not known or both are the same. It links to Scale and cost, and shows as a notification on every open
    console. The ask was auto-scaling's too when a sysadmin pressed a button for the size it picked, so the title names
    auto-scaling and never says nobody pressed anything. A resize a person asked for, one nobody asked for and a change
    of run slots alone inform nobody."""
    size, before = payload.get("machine_type"), payload.get("from_machine_type")
    if payload.get("asked_by") != machine.AUTO or not size or not before or size == before:
        return None
    slots, had = payload.get("slots"), payload.get("from_slots")
    told = f"{machine.task_sandboxes(had)} to {display.number(slots)}" if slots and had and slots != had else ""
    return {
        "kind": "vm_resized",
        "title": f"Auto-scaling resized the server from {told or f'{before} to {size}'}.",
        "what": _cost_change("The server now costs", payload.get("usd_per_month"), payload.get("from_usd_per_month")),
        "to": SCALE_PAGE,
        "notify": True,
    }


def _cost_change(costs: str, now: float | None, before: float | None) -> str:
    """How much more or less the servers cost per month than before, in whole dollars. "" when either cost is not known,
    or when they are the same to the dollar. costs: the sentence's start, "The servers now cost"."""
    if now is None or before is None:
        return ""
    more = Decimal(str(now)) - Decimal(str(before))
    amount = display.money_whole(abs(more))
    if amount == display.money_whole(0):
        return ""
    return f"{costs} about {amount} {'more' if more > 0 else 'less'} per month."


# Each kind of item, by the event that records what happened.
BUILDERS: dict[str, Callable[[dict[str, Any], dict[str, Any]], dict[str, Any] | None]] = {
    "health_issue_filed": _issue_filed,
    "user_first_sign_in": _first_sign_in,
    "task_stopped": _task_stopped,
    "machine_size_changed": _servers_changed,
    model_alerts.CHANGED: _model_changed,
}
# The kinds of change that drop the items worked out: those of the events they are made from (events/types.py).
KINDS = tuple(sorted({kind for event_type in BUILDERS for kind in CHANGES[event_type]}))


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
        with db.session(autocommit=True) as conn:
            rows = health_store.by_signatures(conn, sorted(signatures))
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
    with db.session(autocommit=True) as conn:
        rows = conn.execute(
            "SELECT key FROM planner.inbox_read WHERE operator = %s AND key = ANY(%s)", (who, keys)
        ).fetchall()
    return {row[0] for row in rows}


# The items as last worked out, the same for every sysadmin (kept.py).
_answers = kept.Answers()


def forget() -> None:
    """Forgets the items worked out, so the next read works them out again: for tests."""
    _answers.forget()


def _recent(events: Any, event_type: str, since: str) -> list[dict[str, Any]]:
    """Page past retired filings before counting the newest events for the Inbox."""
    before = 2**62
    found = []
    while len(found) < NEWEST:
        page = events.read(0, NEWEST, before_position=before, event_type=event_type, since=since)["events"]
        if event_type != "health_issue_filed" or not page:
            return found + page
        with db.session(autocommit=True) as conn:
            retired = delivery.historical(conn, [event["position"] for event in page])
        found.extend(
            event
            for event in page
            if event["position"] not in retired and (event.get("payload") or {}).get("by") == FILED_ON_ITS_OWN
        )
        if len(page) < NEWEST:
            break
        before = min(event["position"] for event in page)
    return found


def _items(events: Any, now: datetime) -> list[dict[str, Any]]:
    """Every item of the last week, newest first, for any sysadmin: from the events that record what happened."""
    since = (now - KEPT).isoformat()
    page = [event for event_type in BUILDERS for event in _recent(events, event_type, since)]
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
        found.append({"key": key, "title": title, "href": "", "to": "", "notify": False, **built, "at": at.isoformat()})
    return found


def health(who: str, now: datetime | None = None) -> list[dict[str, Any]]:
    """Read urgent notices locally, even when event delivery is the problem."""
    with db.session() as conn:
        items = delivery.notices(conn, who, now or datetime.now(UTC))
    seen = _read(who, [item["key"] for item in items])
    return [item for item in items if item["key"] not in seen][:NEWEST]


def gather(events: Any, who: str, now: datetime | None = None) -> list[dict[str, Any]]:
    """The items that inform this user, newest first, less those they read and those about their own work. events:
    the event client.

    Each item: key, kind, title (what it is about), what (one sentence on what happened, or none), to (a console
    path) or href (a page outside the console), notify (shown as a notification the moment it arrives), and at (when
    it happened). The items are worked out once for every sysadmin and kept until an event of a kind they are made
    from (KINDS), or CACHED_SECONDS at most, so each open console's read does not read the events again."""
    with db.session(autocommit=True) as conn:
        run_id = decision_store.generation(conn).run_id
    found = _answers.answer(
        ("items", run_id),
        kept.audience(True, ""),
        lambda: (_items(events, now or datetime.now(UTC)), True),
        kinds=KINDS,
        seconds=CACHED_SECONDS,
    )
    others = [item for item in found if item.get(OWNER) != who]
    seen = _read(who, [item["key"] for item in others])
    items = [
        {field: value for field, value in item.items() if field != OWNER} for item in others if item["key"] not in seen
    ]
    return (health(who, now) + items)[:NEWEST]


def mark_read(who: str, keys: list[str], now: datetime | None = None) -> int:
    """Marks the items read for this user, so they leave their Inbox, and forgets every read older than an item
    is listed, whose item no read serves any more. Returns how many were new."""
    keys = sorted({k for k in keys if k})
    with db.session(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.inbox_read WHERE read_at < %s", ((now or datetime.now(UTC)) - KEPT,))
        if not keys:
            return 0
        done = conn.execute(
            "INSERT INTO planner.inbox_read (operator, key) SELECT %s, unnest(%s::text[]) ON CONFLICT DO NOTHING",
            (who, keys),
        )
        return done.rowcount
