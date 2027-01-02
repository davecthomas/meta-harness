"""What the console tells one person once: the celebration of a milestone, or a notice they close.

    GET  /v1/me/notices        the signed-in person's notices that are due, oldest first
    POST /v1/me/notices/seen   marks one of them seen: the console showed it, or the person closed it

Each notice is a row of `planner.user_notice`, kept under its person, whose row rule lets each person read only
their own (row_rules.py). It is due from when it is added until a console marks it seen, on whichever device the
person opens a page first, so it shows once. `milestones.py` adds a person's milestones: their first merged pull
request and their first goal met. `trust.py` adds the one a Muxxy dev gets the first time they are trusted. A
sysadmin's Stop of one of their goals adds a notice that names the reason (goal_moves.stop), and a sysadmin's
replacement of AI models adds one for each person whose goals ran on a replaced model (model_swaps.py). Every
other notice for one person is added the same way (`add`), with its kind in KINDS, and the console reads it with
the same read and marks it with the same send.

Each kind says the line that names it and whether the console celebrates it, with the octopus and confetti
(console/src/features/celebrate). A celebrated notice is marked seen as it shows; any other stays until the person
closes it. The console draws what it is served and decides nothing.
"""

from meta_harness import spoken
import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from fastapi import Depends, FastAPI
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from meta_harness import db, said
from meta_harness import work as works
from meta_harness.work import Work

# The milestones, each a kind of notice and its key: a person has one of each.
FIRST_MERGE = "first_merge"
FIRST_GOAL_MET = "first_goal_met"
# A Muxxy dev is trusted for the first time (trust.py tell). One who drops and climbs back has this one already.
TRUSTED = "trusted"
# A sysadmin stopped one of the person's goals: its key names the goal and the stop, so each stop is told.
GOAL_STOPPED = "goal_stopped"
# A sysadmin replaced models that the person's goals underway ran on: its key names the saved version, so each
# replacement is told once (model_swaps.py).
MODELS_REPLACED = "models_replaced"
# A notice is added for its person by whatever finds it, such as a pass that acts for nobody or a sysadmin's
# request. A write that returns its row is held to the read rule, so it is written as the deployment's own work.
ADDS = Work.for_deployment("notices: add one for a person")


@dataclass(frozen=True)
class Kind:
    """One kind of notice: the line that names it, before the label it links, and whether it is celebrated. says: the
    line, or what makes it from the notice's facts, for a line that names them. event: the event type that records
    what it tells of (signals.py)."""

    says: str | Callable[[dict[str, Any]], str]
    celebrate: bool
    event: str

    def line(self, facts: dict[str, Any]) -> str:
        """The line of one notice of this kind, from its facts."""
        return self.says(facts) if callable(self.says) else self.says


KINDS: dict[str, Kind] = {
    FIRST_MERGE: Kind("Your first pull request on Muxxy merged:", True, "pull_request_merged"),
    FIRST_GOAL_MET: Kind("You met your first goal on Muxxy:", True, "goal_met"),
    TRUSTED: Kind(
        "You are a trusted Muxxy dev. Your changes to Muxxy now merge on their own at YOLO.",
        True,
        "trust_level_changed",
    ),
    GOAL_STOPPED: Kind(lambda facts: said.sysadmin_stopped(str(facts.get("reason") or "")), False, "goal_changed"),
    MODELS_REPLACED: Kind(lambda facts: said.models_replaced(facts.get("swaps") or []), False, "config_changed"),
}


def _owner(work: Work) -> str:
    """The person whose notices these are: the one the work is for, "" for work that names nobody."""
    return (work.for_user or "").strip().lower()


def add(
    events: Any,
    owner: str,
    key: str,
    kind: str,
    link: str = "",
    facts: dict[str, Any] | None = None,
    due_at: datetime | None = None,
) -> bool:
    """Adds a notice for one person, due from due_at (now when not given), and tells that person's console. A key
    the person has already, seen or not, adds nothing, so each key is told once. Returns whether it was added.

    owner: the person's email; key: what makes it once for them; kind: one of KINDS; link: the page or the outside
    address its line links to; facts: what its line names, such as `label`, the words of its link."""
    if kind not in KINDS:
        raise ValueError(f"{kind!r} is no kind of notice: add it to notices.KINDS first")
    owner = owner.strip().lower()
    with db.session(ADDS, autocommit=True) as conn:
        added = conn.execute(
            "INSERT INTO planner.user_notice (owner, key, kind, link, facts, due_at) "
            "VALUES (%s, %s, %s, %s, %s, COALESCE(%s, now())) ON CONFLICT (owner, key) DO NOTHING RETURNING key",
            (owner, key, kind, link, Jsonb(facts or {}), due_at),
        ).fetchone()
    if added is None:
        return False
    events.emit("user_notice_due", {"owner": owner, "kind": kind, "key": key}, actor="planner")
    return True


def has(owner: str, key: str) -> bool:
    """Whether the person has a notice by this key, seen or not."""
    with db.session(ADDS, autocommit=True) as conn:
        found = conn.execute(
            "SELECT 1 FROM planner.user_notice WHERE owner = %s AND key = %s", (owner.strip().lower(), key)
        ).fetchone()
    return found is not None


def _served(row: dict[str, Any]) -> dict[str, Any]:
    """A notice as the console draws it: its line, the label it links and where, and whether it is celebrated."""
    kind = KINDS[row["kind"]]
    return {
        "key": row["key"],
        "kind": row["kind"],
        "says": kind.line(row["facts"] or {}),
        "label": str((row["facts"] or {}).get("label") or ""),
        "link": row["link"],
        "celebrate": kind.celebrate,
        "due_at": row["due_at"].isoformat(),
    }


def due(work: Work) -> list[dict[str, Any]]:
    """The person's notices that are due, oldest first. A kind this code does not know, which a newer release
    added, waits for the release that knows it."""
    owner = _owner(work)
    if not owner:
        return []
    with db.session(work, autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            "SELECT key, kind, link, facts, due_at FROM planner.user_notice WHERE owner = %s AND seen_at IS NULL "
            "ORDER BY due_at, key",
            (owner,),
        ).fetchall()
    return [_served(row) for row in rows if row["kind"] in KINDS]


def mark_seen(work: Work, key: str) -> list[dict[str, Any]]:
    """Marks the person's notice by this key seen, and gives the notices still due. One seen already, or not
    theirs, changes nothing: a send that came twice marks it once."""
    owner = _owner(work)
    if owner:
        with db.session(work, autocommit=True) as conn:
            conn.execute(
                "UPDATE planner.user_notice SET seen_at = now() WHERE owner = %s AND key = %s AND seen_at IS NULL",
                (owner, key),
            )
    return due(work)


class Seen(BaseModel):
    key: str = Field(min_length=1, max_length=200)


def register(app: FastAPI, operator: Callable[..., str]) -> None:
    """Adds the routes of the signed-in person's own notices."""

    @app.get(
        "/v1/me/notices",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "The console shows a notice as a banner when it is due, so a person never asks for the list."
            )
        ),
    )
    async def my_notices(who: str = Depends(operator)) -> dict:
        """The caller's notices that are due, oldest first, each with its line and whether it is celebrated."""
        return {"notices": await asyncio.to_thread(due, works.current())}

    @app.post(
        "/v1/me/notices/seen",
        openapi_extra=spoken.route(
            spoken.Unspoken("The console marks a notice seen when the person closes its banner.")
        ),
    )
    async def seen(body: Seen, who: str = Depends(operator)) -> dict:
        """Marks one of the caller's notices seen, so no page on any device shows it again, and answers the
        notices still due."""
        return {"notices": await asyncio.to_thread(mark_seen, works.current(), body.key)}
