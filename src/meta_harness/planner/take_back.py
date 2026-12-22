# Created by the meta-harness in run t-ae79794d908d:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Taking issues back into a goal: the part Add back (`POST /v1/goals/{goal_id}/issues`) and System health share.

Holding the refs makes each issue the goal's again, so it is no longer listed under Removed (`membership.removed`),
and records `issue_added` for each. Each issue a person or System health picked then moves to its project's pick-up
status, so the goal takes it in as it takes an issue that is ready.
"""

import asyncio
from typing import Any

import psycopg

from meta_harness import db, work
from meta_harness.events.client import Events
from meta_harness.planner import link_changes, ready, store


def hold(
    conn: psycopg.Connection,
    goal_id: str,
    who: str,
    pairs: list[tuple[str, str]],
    events: Events,
    said: list[str],
    picked: bool = True,
) -> list[str]:
    """Holds each (ref, repo) pair for the goal and records `issue_added` for each one held that it did not hold
    before (`store.add_refs`). Returns those refs. conn saves each step as it ends, so an event finds what it says.
    `said` gets a sentence for each issue left out or moved. picked: whether a person read the issues, so none is held
    for one to read."""
    changed: list[link_changes.Change] = []
    added = store.add_refs(conn, goal_id, pairs, said, picked=picked, changed=changed)
    link_changes.record(events, changed, who)
    return added


async def pick_up(tracker: Any, added: list[str]) -> list[str]:
    """Moves each issue just added to its project's pick-up status. Returns a sentence for each that did not
    move (`ready.move_picked`)."""
    return await ready.move_picked(tracker, added)


async def take_back(goal: dict, who: str, pairs: list[tuple[str, str]], events: Events, tracker: Any) -> list[str]:
    """Holds the pairs for the goal and moves each to its pick-up status, for a caller with no route of its own:
    System health taking back an issue a plan left out. The goal's own sweep takes them in. Returns the refs now
    held that were not.

    Raises:
        GoalError: Another open goal holds a ref (`store.add_refs`, with no `said` to take the sentence).
    """
    from meta_harness.planner.sweep import goal_tracker

    def held() -> list[str]:
        with db.session(work.current(), autocommit=True) as conn:
            return hold(conn, goal["id"], who, pairs, events, [])

    added = await asyncio.to_thread(held)
    await pick_up(goal_tracker(tracker, goal), added)
    return added
