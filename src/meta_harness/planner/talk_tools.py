"""What Muxxy can find out in a spoken conversation (docs/technical-design.md, "Talk with Muxxy").

The model answers a person only from what these tools return. Each runs as the person in the conversation, under
the request's `Work`, so it returns only what that person may see. A tool is its schema, which the model is
told, and the coroutine that answers a call. A new tool is a new entry in `TOOLS`.

What needs the person comes from the one list that decides it (planner/needs.py), never from a goal's or a
task's own fields.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from meta_harness import errors, passes
from meta_harness.planner import needs as needs_list

log = logging.getLogger("meta_harness.planner.talk")


@dataclass
class Session:
    """What one conversation's tools share: the clients they read through, and what Muxxy has said so far."""

    # The Task API client and the event client, as the needs list reads them.
    tasks: Any
    events: Any = None
    # Where each need Muxxy described stood in the list, by its key: where "next" goes on from once the person
    # has dealt with that need and it has left the list.
    told: dict[str, int] = field(default_factory=dict)
    # Each tool the model called, in order, for the conversation's one log line.
    called: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Tool:
    # What the model is told of it: its name, when to call it and what it takes (the gateway's `tools`).
    schema: dict[str, Any]
    # Answers one call with data for the model.
    run: Callable[[Session, dict[str, Any]], Awaitable[dict[str, Any]]]

    @property
    def name(self) -> str:
        return str(self.schema["name"])


NEEDS_SCHEMA: dict[str, Any] = {
    "name": "needs",
    "description": (
        "What needs the person now: how many things, and one of them. Call it with no input for the first. Call "
        "it with `after`, the key of the need you described last, for the one after it. `need` is null when "
        "there is no other."
    ),
    "input_schema": {
        "type": "object",
        "properties": {"after": {"type": "string", "description": "The key of the need you described last."}},
        "additionalProperties": False,
    },
}


def _heard(need: dict[str, Any]) -> dict[str, Any]:
    """One need as the model is given it: its key to ask for the next by, the goal it is about, its sentence
    as a page draws it (without an outside system's own error text) and what the person can do about it."""
    return {
        "key": need["key"],
        "goal": need.get("goal") or "",
        "about": need.get("title") or "",
        "says": (need.get("said") or {}).get("text") or need.get("what") or "",
        "can": need.get("asks") or "",
    }


async def needs(session: Session, given: dict[str, Any]) -> dict[str, Any]:
    """How many things need the person, and one of them: the first, or the one after the need `after` names."""
    found = await asyncio.to_thread(needs_list.gather, session.tasks, session.events)
    keys = [need["key"] for need in found]
    after = str(given.get("after") or "")
    at = 0
    if after in keys:
        at = keys.index(after) + 1
    elif after in session.told:
        # That need was dealt with and left the list, so the one after it now stands where it stood.
        at = session.told[after]
    if at >= len(found):
        return {"count": len(found), "need": None}
    session.told[keys[at]] = at
    return {"count": len(found), "position": at + 1, "need": _heard(found[at])}


TOOLS: tuple[Tool, ...] = (Tool(NEEDS_SCHEMA, needs),)
BY_NAME = {tool.name: tool for tool in TOOLS}
# Said to the model when a tool failed in a way that has no words of its own.
NOT_NOW = "That could not be read. Tell the person so, and that they can ask again."


def schemas() -> list[dict[str, Any]]:
    """Every tool as the model is told of it."""
    return [tool.schema for tool in TOOLS]


async def answer(session: Session, name: str, given: Any) -> tuple[dict[str, Any], bool]:
    """A tool call's result and whether it is an error, as the gateway's `tool_result` takes them. A tool that
    does not exist and one that failed are answered as errors and never raised: the gateway ends a conversation
    whose call goes unanswered."""
    session.called.append(name)
    tool = BY_NAME.get(name)
    if tool is None:
        return {"error": f"There is no tool named {name}."}, True
    taken = given if isinstance(given, dict) else {}
    try:
        return await passes.run(f"talk: the {name} tool", lambda: tool.run(session, taken)), False
    except errors.MuxxyError as err:
        return {"error": str(err)}, True
    except Exception:  # noqa: BLE001 - recorded and logged by passes.run; the conversation goes on
        return {"error": NOT_NOW}, True
