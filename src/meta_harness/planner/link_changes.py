"""What a write changes of an issue's link that other parts of Muxxy act on, and the event that says each change.

Pages and background passes act on a few of a link's fields: which goal has the issue, whether it left, whether it is
open, and what holds it. Each hears of a change by its event (events/announced.py). So a function that writes one of
these fields takes `changed`, a list it adds each change to (`noting`). The code that called it hands the list to
`record` once the write is saved, and `record` alone decides which event says which change.

`noting` reads the link before and after the write, so a write that finds the link as it leaves it adds nothing and
no event is sent for it: the sweep writes the same hold over and over.

Three changes are said elsewhere, once each: an issue that left its goal (`membership.left`), a hold that plan_holds
lifted (`plan_holds.record`), and an issue the sweep found closed on its tracker (`sweep._closed`).
"""

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any, NamedTuple

import psycopg

from meta_harness.events.client import Events


class Link(NamedTuple):
    """The fields of an issue's link that others act on, and why it is held."""

    goal_id: str
    state: str
    dropped: bool
    held_kind: str | None
    held_cause: str | None
    held_reason: str | None


class Change(NamedTuple):
    """One write's change to an issue's link. was: the link before it; None when the issue had none, or had one of a
    goal the asker may not see."""

    ref: str
    was: Link | None
    now: Link


def _read(conn: psycopg.Connection, ref: str) -> Link | None:
    """The link, locked, so no other write comes between the read before a write and the one after it."""
    row = conn.execute(
        "SELECT goal_id, state, dropped, held_kind, held_cause, held_reason FROM planner.issue_link "
        "WHERE ref = %s FOR UPDATE",
        (ref,),
    ).fetchone()
    return Link(*row) if row else None


@contextmanager
def noting(conn: psycopg.Connection, ref: str, changed: list[Change] | None) -> Iterator[None]:
    """Adds what the block changes of the issue's link to `changed`, in the caller's transaction. Adds nothing when the
    block fails, when it leaves the link as it was, and when it leaves the issue with no link. changed: None from a
    caller that says the change another way, which reads nothing."""
    if changed is None:
        yield
        return
    was = _read(conn, ref)
    yield
    now = _read(conn, ref)
    if now is not None and now != was:
        changed.append(Change(ref, was, now))


def _said(change: Change) -> Iterator[tuple[str, dict[str, Any]]]:
    """Each event that says part of the change, with what its payload holds beside the issue and the goal."""
    from meta_harness.planner import plan_holds  # it imports the store, which imports this module

    now = change.now
    # Another goal's link of the issue says nothing of this goal's: the goal takes the issue as new.
    was = change.was if change.was and change.was.goal_id == now.goal_id else None
    if not now.dropped and (was is None or was.dropped):
        yield "issue_added", {}
    elif was and was.state == "closed" and now.state == "open":
        yield "issue_reopened", {}
    if was and was.state == "open" and now.state == "closed":
        yield "issue_closed", {}
    held = (was.held_kind, was.held_cause) if was else (None, None)
    if now.held_kind and (now.held_kind, now.held_cause) != held:
        # Only this kind of hold writes its cause. Another kind leaves the last one in its column (plan_holds.awaited).
        cause = now.held_cause if now.held_kind == plan_holds.HOLD else None
        yield "issue_held", {"held_kind": now.held_kind, **({"held_cause": cause} if cause else {})}
    elif was and was.held_kind and not now.held_kind:
        yield "issue_released", {"held_reason": was.held_reason}


def record(events: Events, changed: Iterable[Change], who: str) -> None:
    """Sends the event of each change: `issue_added`, `issue_reopened`, `issue_closed`, `issue_held` or
    `issue_released`. Called once the write is saved, so whoever hears an event reads what it says. who: the person or
    the service that made the change."""
    for change in changed:
        goal_id = change.now.goal_id
        for event_type, said in _said(change):
            events.emit(
                event_type, {"ref": change.ref, "goal_id": goal_id, **said}, actor=who, tags={"goal_id": goal_id}
            )
