"""What the tools at `/mcp` share (connect_goals.py, connect_plans.py, connect_progress.py, connect_merge.py; docs/specs/connect-apps.md): how a tool asks
the planner as the person, what it answers, where a console page is, and the one way a tool runs.

A tool runs within the time a tool has, since Firebase Hosting ends a request at 60 seconds. The planner's own
refusal is passed on as written. The log names the person, the tool and how it ended, and nothing a tool was sent
or answered.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from mcp.server.mcpserver import Context
from mcp_types import CallToolResult, TextContent

from meta_harness import inbound, remote, retrying
from meta_harness.edge.connect_mcp import Caller, caller_of
from meta_harness.edge.connect_oauth import PlannerAway

log = logging.getLogger("meta_harness.edge")

# The longest a tool waits. Firebase Hosting ends a request at 60 seconds.
WAIT_SECONDS = 40.0
# A goal's id as the planner makes one (planner/store.py): nothing that could name another address.
GOAL_ID = re.compile(r"g-[0-9a-z]{1,40}")

# The levels of autonomy at which a goal merges its pull requests with nobody asked, least to most.
MERGES_ITSELF = ("full", "yolo")

TOO_SLOW = "Muxxy took too long to answer, and created nothing. Try again in a minute."
NO_SUCH_GOAL = "You have no goal with this id. Call list_goals to see your goals."


class AsThePerson:
    """The planner, asked as the person an app is connected for, with their role, as the console's requests are, and
    with the app's name, so the history tells what the app did from what the person did in Muxxy."""

    def __init__(self, planner: remote.Remote, service_key: str) -> None:
        self._planner = planner
        self._signed = remote.bearer(service_key)

    async def ask(self, caller: Caller, method: str, path: str, once: bool = False, **sent: Any) -> Any:
        """The planner's answer to one call.

        once: the call changes something, so it is not sent again once the planner may have acted on it. The tool
            says it may have happened instead.

        Raises:
            remote.Refused: The planner refused, with its words in `detail`.
            remote.Unreachable: It gave no answer.
        """
        headers = {**self._signed, "X-MH-Actor": caller.who, "X-MH-Role": caller.role}
        headers |= inbound.app_header(caller.app)
        if once:
            sent["extensions"] = {retrying.ONCE: True}
        return await self._planner.call(method, path, headers=headers, **sent)

    async def own_goal(self, caller: Caller, goal: str) -> dict[str, Any] | None:
        """The goal with this id when the person owns it, read before anything else a tool does. None for an id
        that is no goal's, a goal that is not there and a goal that is someone else's: the three are answered the
        same (NO_SUCH_GOAL), so an app learns nothing of a goal that is not the person's."""
        if not GOAL_ID.fullmatch(goal):
            return None
        try:
            found = await self.ask(caller, "GET", f"/v1/goals/{goal}")
        except remote.Refused as err:
            if err.status in (403, 404):
                return None
            raise
        if not isinstance(found, dict) or str(found.get("owner") or "").lower() != caller.who.lower():
            return None
        return found

    async def may_use(self, caller: Caller, level: str) -> bool:
        """Whether the person's apps may act on a goal at this level of autonomy (`reaches`). The person saves theirs in
        the console, and an app has no way to."""
        return reaches(saved_level(await self.ask(caller, "GET", "/v1/me/settings")), level)


def saved_level(settings: dict[str, Any]) -> str:
    """How much the person's new goals do without asking, as they saved it (planner/settings.py `PlannerDefaults`).
    It is also the most their connected apps may use. Settings that name none mean Standard."""
    saved = settings.get("planner") or {}
    return str(saved.get("autonomy") or ("full" if saved.get("auto_merge") else "standard"))


def reaches(saved: str, level: str) -> bool:
    """Whether an app may act at this level for a person who saved that one. A person merges what a goal below
    Assertive makes, so an app may use those levels for anyone. It uses Assertive and YOLO up to the saved level."""
    if level not in MERGES_ITSELF:
        return True
    return saved in MERGES_ITSELF and MERGES_ITSELF.index(level) <= MERGES_ITSELF.index(saved)


@dataclass
class Said:
    """What a tool answers: text for the app's model, the same facts as data, and how it ended, for the log."""

    text: str
    facts: dict[str, Any] | None = None
    refused: bool = False
    ended: str = ""


def refused(text: str, ended: str = "refused") -> Said:
    """A tool's refusal, with how it ended for the log."""
    return Said(text, refused=True, ended=ended)


def too_slow() -> Said:
    """What a tool answers when its time ran out before it sent anything that changes something."""
    return refused(TOO_SLOW, "too slow")


def page(console: str, context: Context, path: str) -> str:
    """A console page's address. console: the console's address, or "" for the address the request came to."""
    base = console or str(getattr(context.request_context.request, "base_url", "")).rstrip("/")
    return f"{base}{path}"


async def run(
    name: str, context: Context, work: Callable[[Caller], Awaitable[Said]], late: Callable[[], Said] = too_slow
) -> CallToolResult:
    """Runs one tool for whoever called it, within the time a tool has, and writes down how it ended.

    late: what to answer when the time ran out.
    """
    caller = caller_of(context)
    try:
        async with asyncio.timeout(WAIT_SECONDS):
            said = await work(caller)
    except TimeoutError:
        said = late()
    except remote.Refused as err:
        # The planner's own refusal, passed on as written.
        said = refused(err.detail or str(err))
    except (remote.Unreachable, PlannerAway) as err:
        said = refused(str(err), "no answer")
    log.info("%s's app ran %s: %s", caller.who, name, said.ended)
    return CallToolResult(content=[TextContent(text=said.text)], structured_content=said.facts, is_error=said.refused)
