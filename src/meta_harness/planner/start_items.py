"""Start one goal from items of another goal's What's left: its follow-ups, the issues it left, and the planner's
suggestions, in any mix.

    POST /v1/goals/{id}/whats-left/goal            start a goal from the items given
    POST /v1/goals/{id}/next-steps/{step}/goal     start a goal from one suggestion, planned and built

The body names each item by its key, as the next-steps read gives it: a suggestion's `id`, an issue's `ref`. What
the item is comes from a fresh look (`Starts._chosen`), and an item is refused by the read's own answer
(whats_left.startable), so the page and the start never disagree.

The new goal takes the first goal's repos, tracker and settings (next_steps.fields_for) and holds each issue as a
picked issue. `fields` says how it is planned: a goal of issues alone is planned from them, and one with a
suggestion in it is planned from its statement too, with the issues as the ones it already holds. The body names
the stage the goal stops after (`stops_after`), and the goal is made with it as POST /v1/goals makes one
(goal_types.for_new): "Plan it first" is a stop after plan, so its approved plan's issues are created and it stops
until Build this plan. A body that names no stop is "Plan it first".

The items are recorded in the transaction that saves the goal (started_items.py), whose key lets one item start
one goal. So pressing Start twice, in two tabs or on two services at once, makes one goal, and a save that fails
records nothing.
"""

from meta_harness import spoken
import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import psycopg
from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from meta_harness import access_levels, errors
from meta_harness.planner import goal_types, next_steps, started_items, store, whats_left
from meta_harness.planner.started_items import Item
from meta_harness.trackers import registry as tracker_registry

# How long a goal's statement may be (service.GoalIn), and how much of an issue's title it names.
STATEMENT_CHARS = 4000
TITLE_CHARS = 120
# Keeps what a goal was started from, in the transaction that saves it: (connection, the new goal's id).
Record = Callable[[psycopg.Connection, str], None]
# What makes a goal: (its fields, who asked, what records its items) to the goal made. It holds every issue it was
# given, or is not made.
Maker = Callable[[dict[str, Any], str, Record], Awaitable[dict[str, Any]]]


class StartIn(BaseModel):
    """Which items start the goal, and how."""

    # Each item's key in the next-steps read: a suggestion's id, or an issue's ref.
    items: list[str] = Field(min_length=1, max_length=50)
    # The stage the goal stops after, one its type offers: plan is "Plan it first", so the plan's issues are created
    # and nothing is built until Build this plan, and build is "Plan and build". Left out: "Plan it first", as a start
    # from What's left always was.
    stops_after: goal_types.Stop = "plan"


def _title(item: Item) -> str:
    """The item's title on one line. "" for an issue whose title is not known, which the read shows by its ref."""
    return "" if item.title == item.key else " ".join(item.title.split())


def _issues(goal: dict, items: list[Item]) -> str:
    """The part of a statement that names the issues and the goal they came from."""
    these = "this issue" if len(items) == 1 else "these issues"
    lines = [f"- {item.key}{f': {title[:TITLE_CHARS]}' if (title := _title(item)) else ''}" for item in items]
    return f"Do the work of {these}, left from {_from(goal)}:\n\n" + "\n".join(lines)


def _suggestions(goal: dict, items: list[Item], beside_issues: bool) -> str:
    """The part of a statement that gives each suggestion's own statement."""
    lines = [f"- {_title(item)}: {item.shown['statement']}" for item in items]
    first = (
        "Also do this work, which no issue covers yet" if beside_issues else f"Do this work, next after {_from(goal)}"
    )
    return f"{first}:\n\n" + "\n".join(lines)


def _from(goal: dict) -> str:
    return f'the goal "{store.goal_title(goal.get("title"), goal["statement"])}" ({goal["id"]})'


def fields(goal: dict, items: list[Item], stop: str | None) -> dict[str, Any]:
    """The fields of the goal these items start. One suggestion by itself is the goal it always started. A goal of
    several items has no title here, so the planner writes one. stop: the stage it stops after, which the goal's
    type checks as it is made (goal_types.for_new); None for its type's last stage.

    How it is planned: `fix` plans the picked issues and nothing else, and spends nothing when none is open.
    `feature` plans the statement, with the picked issues listed as the goal's own, so a suggestion is planned
    beside them and no issue is written twice. A goal with no outside tracker is always planned from its statement.

    Raises:
        YoursToFix: The items together are longer than a goal's statement may be.
    """
    issues = [item for item in items if item.kind != started_items.STEP]
    steps = [item for item in items if item.kind == started_items.STEP]
    if len(items) == 1 and steps:
        statement = steps[0].shown["statement"]
    else:
        parts = [_issues(goal, issues)] if issues else []
        parts += [_suggestions(goal, steps, bool(issues))] if steps else []
        statement = "\n\n".join(parts)
        if len(statement) > STATEMENT_CHARS:
            raise errors.YoursToFix(
                "these items are too much for one goal. Pick fewer of them, and start the rest after"
            )
    made = next_steps.fields_for(goal, {"title": _title(items[0]) if len(items) == 1 else "", "statement": statement})
    no_tracker = goal.get("tracker") == tracker_registry.OWN.scheme
    return {
        **made,
        "refs": [item.key for item in issues],
        "modality": "feature" if steps or no_tracker else "fix",
        "stops_after": stop,
    }


def _already(goal_id: str, keys: list[str]) -> str | None:
    """The goal that exactly these items started, or None when none of them started one.

    Raises:
        NotNow: One of them started a goal by itself or with other items.
    """
    begun = started_items.of(goal_id)
    found = [begun[key] for key in keys if key in begun]
    if not found:
        return None
    first = found[0]
    together = {key for key, one in begun.items() if one.goal_id == first.goal_id}
    if first.goal and together == set(keys):
        return first.goal["id"]
    name = first.item.title or first.item.key
    if not first.goal:
        raise errors.NotNow(f'another person already started a goal from "{name}". Leave it out')
    said = f'"{name}" already started goal {first.goal["id"]} ({first.goal["title"]}). Follow its work there'
    raise errors.NotNow(f"{said}, and leave it out of this one" if len(keys) > 1 else said)


def _gone(key: str) -> errors.NotNow:
    """The refusal of an item the list no longer has. An issue's ref names its tracker first, and a step's id does
    not."""
    if ":" in key:
        return errors.NotNow(
            f"{key} is no longer in what's left: the goal has changed since. Reload the page to see what is left now"
        )
    return errors.NotNow(
        "that next step is no longer suggested: the goal has changed since. Reload the page to see the "
        "steps suggested now"
    )


class Starts:
    """Starts goals from a goal's items. make: what makes a goal, as POST /v1/goals does (Maker)."""

    def __init__(self, tracker: Any, tasks: Any, events: Any, make: Maker) -> None:
        self.tracker, self.tasks, self.events, self.make = tracker, tasks, events, make

    async def _chosen(self, goal: dict, keys: list[str]) -> list[Item]:
        """The items as they are now, in the order given, issues read from their tracker again.

        Raises:
            NotNow: One is no longer in the list, or no goal can be started from it.
            OutsideError: One is not in the list, and the follow-ups could not be read to tell.
        """
        kept = await asyncio.to_thread(next_steps.stored, goal["id"])
        found = {
            step["id"]: Item(
                started_items.STEP,
                step["id"],
                step["title"],
                step["why"],
                {name: step[name] for name in ("statement", "repos", "done") if name in step},
            )
            for step in (kept or {}).get("steps") or []
        }
        refs = [key for key in keys if key not in found]
        if refs:
            groups = await whats_left.of_goal(goal, self.tracker, self.tasks, self.events, {}, only=refs)
            # An issue in both groups is recorded as a left one: its record is the one the new goal takes away.
            shown = {item["ref"]: item for item in [*groups["follow_ups"], *groups["left"]]}
            for ref in refs:
                if ref not in shown:
                    raise errors.OutsideError(groups["unread"]) if groups["unread"] else _gone(ref)
                if not shown[ref]["can_start"]:
                    name = shown[ref]["title"] or ref
                    raise errors.NotNow(f'no goal can be started from "{name}". {shown[ref]["why_not"]}')
            left = {item["ref"]: whats_left.left_item(item) for item in groups["left"]}
            for item in groups["follow_ups"]:
                found[item["ref"]] = Item(started_items.FOLLOW_UP, item["ref"], item["title"])
            found.update(left)
        return [found[key] for key in keys]

    async def start(self, goal: dict, given: list[str], stop: str | None, who: str) -> dict[str, Any]:
        """Starts one goal from the items with these keys. Returns its id, and whether the same items had started
        it before. stop: the stage it stops after (fields). who: the person who asked."""
        # In one order, so two starts at once wait for each other's items and never both.
        keys = sorted(set(given))
        if before := await asyncio.to_thread(_already, goal["id"], keys):
            return {"goal_id": before, "already": True}
        try:
            items = await self._chosen(goal, keys)
            made = await self.make(fields(goal, items, stop), who, self._recording(goal, items))
        except errors.YoursToFix:
            # A start of the same items at the same moment may have made the goal first: this one answers with it.
            if before := await asyncio.to_thread(_already, goal["id"], keys):
                return {"goal_id": before, "already": True}
            raise
        return {"goal_id": made["id"], "already": False}

    @staticmethod
    def _recording(goal: dict, items: list[Item]) -> Record:
        """What records these items, and the goal they are on, in the transaction that saves the goal they start."""
        step = next((item.key for item in items if item.kind == started_items.STEP), None)

        def record(conn: psycopg.Connection, started_goal: str) -> None:
            started_items.record(conn, goal["id"], items, started_goal)
            # The release before this one reads a started step from here while a deploy runs both, and the new
            # goal's page and its planning read the goal it continues (next_steps.continues, follow_on.block).
            conn.execute(
                "UPDATE planner.goal SET from_goal = %s, from_step = %s WHERE id = %s", (goal["id"], step, started_goal)
            )

        return record


def register(app: FastAPI, operator: Callable[..., str], load: store.Load, starts: Starts) -> None:
    """Adds the routes. load(goal_id, wanted) reads the goal or answers 404, and 403 for one the caller may only read:
    a start takes items of the goal, each of which starts one goal (started_items.py), so it changes the goal."""

    @app.post(
        "/v1/goals/{goal_id}/whats-left/goal",
        status_code=201,
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "It starts a goal from items ticked in a goal's What's left list, and a person ticks them on the goal page."
            )
        ),
    )
    async def start_from_items(goal_id: str, body: StartIn, who: str = Depends(operator)) -> dict:
        """Starts one goal from one or more items of the goal's What's left. The same items again answer with the
        goal they started."""
        goal = await asyncio.to_thread(load, goal_id, access_levels.CHANGE)
        return await starts.start(goal, body.items, body.stops_after, who)

    @app.post(
        "/v1/goals/{goal_id}/next-steps/{step}/goal",
        status_code=201,
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "It starts a goal from one next step, and a person presses Start on that step on the goal page."
            )
        ),
    )
    async def start_from_step(goal_id: str, step: str, who: str = Depends(operator)) -> dict:
        """Starts a goal from one next step, planned and built. A step starts one goal: asking again answers with
        it."""
        goal = await asyncio.to_thread(load, goal_id, access_levels.CHANGE)
        return await starts.start(goal, [step], goal_types.BUILD, who)
