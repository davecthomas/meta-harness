"""Whose GitHub access a goal uses, as the goal page shows it, and an operator taking a goal over.

A goal acts as the operator who created it once they had connected GitHub (meta_harness.acting). Another
operator can take it over ("Act as me"): from then on the goal uses their connection, so each of its repos must
be one they can push to. A goal the read rule (acting.of) would never let act as the caller is not taken over: a
Muxxy dev's on Muxxy's own repo, which works as the GitHub App, and a sysadmin's connection on another person's goal.
"""

from __future__ import annotations

from meta_harness import spoken
from meta_harness import errors
import asyncio
from collections.abc import Callable
from typing import Any

import httpx
from fastapi import Depends, FastAPI

from meta_harness import access_levels, acting, local_repos, owners
from meta_harness.planner import github_api, muxxy_devs, reach, store

# Why a goal on Muxxy's own repo cannot act as the caller, and why another person's goal cannot act as a sysadmin.
WORKS_AS_APP = (
    "This goal works on {repo}, Muxxy's own repo, as Muxxy's GitHub App, so it needs no one's GitHub access. "
    "Leave it as it is"
)
NOT_YOUR_GOAL = (
    "This goal is {owner}'s, and only your own goals can use your GitHub connection. Ask {owner} to connect GitHub "
    "in Settings and press Act as me"
)


def _why_not(goal: dict, who: str) -> str:
    """Why the goal could not act as this person, by the read rule itself; "" when it could."""
    if acting.of({**goal, "acts_as": who}) == who:
        return ""
    if muxxy_devs.works_on_muxxy(goal):
        return WORKS_AS_APP.format(repo=muxxy_devs.own_repo())
    return NOT_YOUR_GOAL.format(owner=owners.owner_of(goal))


def shown(goal: dict, who: str) -> dict[str, Any]:
    """What the goal page says of whose GitHub access the goal uses. Never a token."""
    acts_as = acting.of(goal) or None
    row = github_api.row_of(acts_as) if acts_as else None
    mine = github_api.row_of(who)
    return {
        "acts_as": acts_as,
        # The GitHub account its pull requests come from; None for the GitHub App.
        "login": row["login"] if row and row["login"] else None,
        # connected, broken, or none when the operator has disconnected: the goal stops where it next needs GitHub.
        "state": (row["state"] if row and row["state"] != "pending" else "none") if acts_as else None,
        "mine": bool(acts_as) and acts_as == who,
        # Whether the caller could take the goal over: they have a working connection, it is not theirs yet, and the
        # goal may act as them.
        "can_take": bool(mine and mine["state"] == "connected") and acts_as != who and not _why_not(goal, who),
    }


ACTS_AS_SPOKEN = spoken.Spoken(
    "Says whose GitHub connection the goal uses and whether it may act as you.",
    ("who does the goal act as", "whose GitHub does the goal use", "does the goal act as me"),
    takes={"goal_id": spoken.Input.goal()},
)

ACT_AS_ME_SPOKEN = spoken.Spoken(
    "Makes the goal use your GitHub connection from now on.",
    ("make the goal act as me", "use my GitHub for the goal", "let the goal act as me on GitHub"),
    takes={"goal_id": spoken.Input.goal()},
)


def register(
    app: FastAPI,
    operator: Callable[..., str],
    load: store.Load,
    events: Any,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    @app.get("/v1/goals/{goal_id}/acts-as", openapi_extra=spoken.route(ACTS_AS_SPOKEN))
    def acts_as(goal_id: str, who: str = Depends(operator)) -> dict:
        return shown(load(goal_id), who)

    @app.post("/v1/goals/{goal_id}/act-as-me", openapi_extra=spoken.route(ACT_AS_ME_SPOKEN))
    async def act_as_me(goal_id: str, who: str = Depends(operator)) -> dict:
        """The goal uses the caller's GitHub connection from now on. 409 when they have none; 422 when the goal may
        not act as them, or they cannot push to one of its repos."""
        goal = await asyncio.to_thread(load, goal_id, access_levels.CHANGE)
        if why := await asyncio.to_thread(_why_not, goal, who):
            raise errors.YoursToFix(why)
        if not await asyncio.to_thread(acting.connected, who):
            raise errors.NotNow("you have not connected GitHub. Connect it in Settings")
        found = await reach.reachable(who, transport=transport)
        pushable = {r["name"].lower() for r in found["repos"] if r["access"] == "write"}
        missing = [r for r in goal["repos"] if not local_repos.is_local(r) and r.lower() not in pushable]
        if missing:
            raise errors.YoursToFix(
                f"your GitHub connection cannot push to {', '.join(missing)}, which this goal changes. Get push "
                "access to it, or add the account that owns it under GitHub in Settings"
            )
        was = acting.stored(goal)
        if was != who:
            await asyncio.to_thread(acting.set_for, goal_id, who)
            events.emit("goal_acts_as_changed", {"goal_id": goal_id, "acts_as": who, "was": was}, actor=who)
        return await asyncio.to_thread(shown, {**goal, "acts_as": who}, who)
