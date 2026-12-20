# Created by the meta-harness in run t-69e7104d7361:run-2 on harness:pi-careful/claude:claude-opus-5-5.

"""A goal that watches a label (docs/technical-design.md, "Watching a label"): its setting, the look for another goal
that watches the same label, and turning the watch off and on.

    POST /v1/goals/{goal_id}/watch    {"on": false} stops watching; {"on": true} watches again

A goal's `watch` is null when it watches nothing, else {"repos": [...], "since": "<time>", "stopped_at": null}, and `read_at` once a look of the label
has read it (label_watch._read).
`repos` limits the watch, and empty means every repo. A watching goal starts active with an empty plan that
the person who started it approved, so no planning run spends on a goal with no issue yet. Its sweep reads no
label, and it is never met while it watches. Once it stops watching it is met when its work ends.

An issue goes to one goal, so a goal may not watch a label that another open goal watches in the same place:
the same Jira project, or a GitHub repo the two share. A watch with no limit covers every GitHub repo, so it
meets any other GitHub watch of its label. The look reads every goal, as the deployment, since the row rules
hide other people's goals from the person who asks. The refusal names the other goal, and a repo only its watch
names, to its owner alone. The look runs in the transaction that saves the watch, under a lock on the label, so
two requests for one label never both pass it. A goal made, a watch turned on, a goal reopened while its watch is
on and a new label all take that look.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import psycopg
from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from meta_harness import access_levels, db, errors, owners, work
from meta_harness.config import store as config_store
from meta_harness.planner import goal_moves, goal_types, plans, store

log = logging.getLogger("meta_harness.planner")

JIRA = "jira"
# The issues taken in this long before the latest one count as the same intake: the label watch's interval.
LAST_TURN_SECONDS = 300
# How many of a goal's latest issue_added events are read for what it took in last.
LAST_READ = 200

NEEDS_LABEL = "Pick the label to watch: the goal takes in each issue with that label."
PLANS_EACH = (
    "A goal that watches a label plans each issue as it comes. Leave out the specification, the plan from the "
    "description and any stop before build."
)
NO_BUDGET = "Set a budget: a goal that watches a label keeps taking in issues until its budget stops it."
TRACKED = (
    "Muxxy only tracks spend now, so no budget would stop a goal that watches a label. Ask an admin to turn on "
    "Stop at budgets and spend limits under Configuration, Task policy."
)
OTHERS = (
    "Another person's goal already watches {label} in {place}. An issue goes to one goal, so pick another label, "
    "or ask an admin."
)
YOURS = (
    'Your goal "{title}" already watches {label} in {place}. An issue goes to one goal, so pick another label, '
    "or stop watching on that goal."
)
OWN_WORDS = (
    'A goal that watches a label takes its words from the label. Its title is "{title}". Its statement is '
    '"{statement}". Leave out the title, and send that statement.'
)
ENDED = "The goal has ended, so it cannot watch again. Reopen it first."
NOT_WATCHING = "This goal watches no label, so there is nothing to turn on or off."


class WatchIn(BaseModel):
    # The repos the watch is limited to. Empty: every repo the goal's owner can push to.
    repos: list[str] = Field(default_factory=list)
    # A card of New goal that sets the rest of the goal, the budget and the level aside: self_healing, the
    # Self-healing system (self_healing.py).
    preset: Literal["self_healing"] | None = None


class WatchSet(BaseModel):
    # False: stop watching, and let the goal finish what it holds. True: watch again while the goal is open.
    on: bool


watching = goal_moves.watching


def new(repos: list[str]) -> dict[str, Any]:
    """A watch that starts now, limited to these repos (none: every repo)."""
    return {"repos": list(repos), "since": datetime.now(UTC).isoformat(), "stopped_at": None}


def title(label: str) -> str:
    return f"Issues labeled {label}"


def statement(label: str) -> str:
    return f"Fix each open issue labeled {label} as it appears."


def refuse_new(label: str | None, max_usd: Any, from_text: bool, stop: str) -> None:
    """Refuses a watching goal that cannot be one: no label, planned from its own words, a stop its type does not
    offer (it never stops after its plan), no budget, or saved while budgets only track spend, when nothing would
    stop it. from_text: the request plans from text (goal_types.plans_from_text). stop: the stage it asks to stop
    after, as its request names it (stops_after)."""
    if not label:
        raise errors.YoursToFix(NEEDS_LABEL)
    if from_text or stop not in goal_types.WATCH.may_stop_after:
        raise errors.YoursToFix(PLANS_EACH)
    if max_usd is None:
        raise errors.YoursToFix(NO_BUDGET)
    if config_store.budget_policy(fresh=True) == "track":
        raise errors.NotNow(TRACKED)


def refuse_text(label: str, given_title: str | None, given_statement: str) -> None:
    """Refuses a title or statement other than the ones a watching goal takes from its label, so the goal never
    drops words the person wrote without telling them."""
    wanted_title, wanted_statement = title(label), statement(label)
    other_title = given_title is not None and given_title.strip() != wanted_title
    if other_title or given_statement.strip() != wanted_statement:
        raise errors.YoursToFix(OWN_WORDS.format(title=wanted_title, statement=wanted_statement))


def _project(goal: dict[str, Any]) -> str:
    return str((goal.get("tracker_settings") or {}).get("project") or "").strip().upper()


def _limit(goal: dict[str, Any]) -> dict[str, str]:
    """The repos a watch is limited to, by their lowercased name; empty for every repo."""
    return {name.lower(): name for name in (goal.get("watch") or {}).get("repos") or []}


def place(mine: dict[str, Any], theirs: dict[str, Any], *, yours: bool) -> str | None:
    """Where two watches of one label could take the same issue, as the person who asks reads it; None when they
    cannot. mine and theirs: goals, or a goal to be, with their tracker, tracker settings and watch. yours:
    whether the person who asks owns theirs. Only its owner reads the repos that theirs alone names: the row rules
    hide another person's goal, and those repos with it."""
    if (mine.get("tracker") or "") != (theirs.get("tracker") or ""):
        return None
    if mine.get("tracker") == JIRA:
        project = _project(mine)
        return f"the Jira project {project}" if project and project == _project(theirs) else None
    ours, other = _limit(mine), _limit(theirs)
    if ours and other:
        shared = [name for key, name in sorted(ours.items()) if key in other]
        return ", ".join(shared) or None
    shown = ours or (other if yours else {})
    return ", ".join(name for _, name in sorted(shown.items())) if shown else "GitHub"


def _label(goal: dict[str, Any]) -> str:
    return str(goal.get("label") or "").strip().lower()


def lock(conn: psycopg.Connection, label: str) -> None:
    """Locks the label until the caller's transaction ends, so a second request that saves a watch of it waits,
    then sees the first one's watch. Every look for another goal that watches a label takes it first."""
    if conn.info.transaction_status != psycopg.pq.TransactionStatus.INTRANS:
        raise errors.Fault("The look for another goal that watches the label ran outside a transaction.")
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"watch:{label.strip().lower()}",))


def watching_now() -> list[dict[str, Any]]:
    """Every open goal whose watch is on, read as the deployment: the row rules hide other people's goals from the
    person who asks. Read under `lock`, what it finds stays true until the save commits."""
    with db.session(work.Work.for_deployment("the goals that watch a label"), autocommit=True) as read:
        return store.watching_goals(read)


def refuse_taken(conn: psycopg.Connection, goal: dict[str, Any], who: str) -> None:
    """Refuses a watch whose label another open goal watches in the same place. Run it in the transaction that
    saves the watch: it locks the label until that transaction ends, so a second request for the label waits,
    then sees the first one's watch. conn: that transaction's connection. goal: the goal, or the goal to be, with
    its label, tracker, tracker settings and watch. who: the person asking, who is told which goal only when it
    is their own."""
    label = _label(goal)
    lock(conn, label)
    for other in watching_now():
        if other["id"] == goal.get("id") or _label(other) != label:
            continue
        yours = owners.owner_of(other) == who.strip().lower()
        where = place(goal, other, yours=yours)
        if where is None:
            continue
        if yours:
            name = other.get("title") or other["id"]
            raise errors.NotNow(YOURS.format(title=name, label=goal["label"], place=where))
        raise errors.NotNow(OTHERS.format(label=goal["label"], place=where))


def refuse_change(conn: psycopg.Connection, goal_id: str, fields: dict[str, Any], who: str) -> None:
    """Refuses a change that would make a goal watch a label another open goal watches in the same place: a met
    or canceled goal reopened while its watch is on, or a new label. Run it in the change's transaction, as
    refuse_taken. fields: the goal's fields the change sets."""
    if fields.get("status") not in store.OPEN_GOAL_STATUSES and "label" not in fields:
        return
    goal = store.get(conn, goal_id)
    after = {**goal, **fields}
    if not watching(after) or after["status"] not in store.OPEN_GOAL_STATUSES or not _label(after):
        return
    if goal["status"] in store.OPEN_GOAL_STATUSES and _label(goal) == _label(after):
        return
    refuse_taken(conn, after, who)


def start(conn: psycopg.Connection, goal: dict[str, Any], who: str) -> tuple[dict[str, Any], int, dict[str, Any]]:
    """Gives a new watching goal its empty approved plan, in the caller's transaction, and makes it active
    when it was started. Returns the goal, the plan's version and the fields that changed with their old
    values, for `announce_start` once the transaction commits."""
    plan = plans.save_watching(conn, goal["id"], who)
    if goal["status"] != "planning":
        # Saved without starting: resuming it makes it active, since its plan is approved (store.started).
        return store.get(conn, goal["id"]), plan["version"], {}
    moved, changed = store.update(conn, goal["id"], status="active")
    return moved, plan["version"], changed


def announce_start(events: Any, goal: dict[str, Any], version: int, changed: dict[str, Any], who: str) -> None:
    """Records what `start` did: the plan's approval, and the goal's move to active."""
    events.emit(
        "plan_approved",
        {"goal_id": goal["id"], "version": version, "issues": []},
        actor=who,
        tags={"goal_id": goal["id"]},
    )
    goal_moves.record_change(events, goal, changed, who)


def last_taken(read: Callable[..., dict[str, Any]], goal_id: str) -> dict[str, Any] | None:
    """When the goal last took issues in, and which: the planner's latest issue_added events for it, those
    within LAST_TURN_SECONDS of the newest. None when it has taken none in. read: the event client's read."""
    page = read(0, LAST_READ, before_position=2**62, event_type="issue_added", goal_id=goal_id)["events"]
    taken = [e for e in page if e.get("actor") == "planner" and e.get("time_utc")]
    if not taken:
        return None
    at = max(_time(e["time_utc"]) for e in taken)
    turn = at - timedelta(seconds=LAST_TURN_SECONDS)
    refs = [str((e.get("payload") or {}).get("ref") or "") for e in taken if _time(e["time_utc"]) >= turn]
    return {"at": at.isoformat(), "refs": list(dict.fromkeys(ref for ref in refs if ref))}


def _time(value: Any) -> datetime:
    found = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def served(goal: dict[str, Any], read: Callable[..., dict[str, Any]], held: int | None = None) -> dict[str, Any] | None:
    """The goal's watch as its page shows it, with `last`; None for a goal that watches nothing. held: how many
    issues the goal holds, counted where its board counts them, so the line and the board agree. Events that
    cannot be read leave `last` null and `unread` true, and the goal is still shown."""
    if not goal.get("watch"):
        return None
    try:
        last = last_taken(read, goal["id"])
    except Exception as err:  # noqa: BLE001 - a goal's page does not fail for want of what it took in last
        log.warning("goal %s: could not read what it took in last: %s", goal["id"], err, extra={"problem": "outside"})
        last, unread = None, True
    else:
        unread = False
    return {**goal["watch"], "read_at": goal["watch"].get("read_at"), "last": last, "held": held, "unread": unread}


def register(
    app: FastAPI,
    operator: Callable[..., str],
    load: store.Load,
    events: Any,
    look: Callable[[dict], None],
    served: Callable[[str], Awaitable[dict]],
) -> None:
    """look: looks at a watching goal's label now, behind the request (label_watch.look). served(goal_id): the
    goal as its own read serves it (service.py), which the route answers."""

    @app.post("/v1/goals/{goal_id}/watch")
    async def set_watch(goal_id: str, body: WatchSet, who: str = Depends(operator)) -> dict:
        """Stops the goal's watch, or starts it again while the goal is open, and records goal_watch_set. A
        watch that starts again looks at its label at once. 409 for a goal that ended, or when another open
        goal watches the label in the same place. Answers the goal as its own read serves it, so a page shows it
        at once in every list."""
        goal = await asyncio.to_thread(load, goal_id, access_levels.CHANGE)
        watch = goal.get("watch")
        if not watch:
            raise errors.YoursToFix(NOT_WATCHING)
        if watching(goal) == body.on:
            return await served(goal_id)
        if body.on:
            if goal["status"] not in store.OPEN_GOAL_STATUSES:
                raise errors.NotNow(ENDED)
            changed = {**watch, "stopped_at": None}
        else:
            changed = {**watch, "stopped_at": datetime.now(UTC).isoformat()}

        def save() -> None:
            with db.session(autocommit=True) as conn, conn.transaction():
                if body.on:
                    refuse_taken(conn, goal, who)
                store.set_watch(conn, goal_id, changed)

        await asyncio.to_thread(save)
        events.emit(
            "goal_watch_set",
            {"goal_id": goal_id, "on": body.on, "by": who},
            actor=who,
            tags={"goal_id": goal_id},
        )
        if body.on:
            look(await asyncio.to_thread(load, goal_id))
        return await served(goal_id)
