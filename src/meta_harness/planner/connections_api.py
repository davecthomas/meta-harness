"""The routes of the apps a person connected to Muxxy (planner/connections.py, docs/specs/connect-apps.md).

For the edge alone, with its service key and no person named, since it signs the tokens and holds no database:

    POST   /v1/connections               make one for the person who pressed Allow
    POST   /v1/connections/{id}/redeem   trade its code, once
    POST   /v1/connections/{id}/rotate   replace its refresh token
    POST   /v1/connections/{id}/stands   whose it is, when it still stands
    POST   /v1/connections/{id}/goal     take a place among the person's ten goals a day
    DELETE /v1/connections/{id}/goal     give that place back

The edge forwards none of these from a browser, and a request that names a person is refused here too. The edge
sends only hashes: no token reaches the planner.

For the signed-in person, on Settings:

    GET    /v1/me/connections        their connected apps
    DELETE /v1/me/connections/{id}   disconnect one, at once
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from typing import Any

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from meta_harness import inbound, owners, spoken
from meta_harness import work as works
from meta_harness.events.client import Events
from meta_harness.planner import connections

# A SHA-256 in hex.
_HASH = Field(pattern=r"^[0-9a-f]{64}$")
EDGE_ONLY = spoken.Unspoken("The edge calls this as an app signs in, never a person.")


class MakeIn(BaseModel):
    owner: str = Field(min_length=3, max_length=320)
    # The name the app gave itself, which the edge has cut to length.
    app: str = Field(min_length=1, max_length=80)


class RedeemIn(BaseModel):
    # The client the code was given to: its refresh tokens work for no other.
    client_hash: str = _HASH
    refresh_hash: str = _HASH


class RotateIn(BaseModel):
    client_hash: str = _HASH
    old_hash: str = _HASH
    new_hash: str = _HASH


def _service_only() -> None:
    """Refuses a request made for a person: these routes hand out and end what signs a person's app in."""
    if owners.asking() is not None:
        raise inbound.NotAllowed("only a control-plane service may ask this")


def _served(row: dict[str, Any]) -> dict[str, Any]:
    """A connection as Settings lists it."""
    used = row["last_used_at"]
    return {
        "id": row["id"],
        "app": row["app"],
        "created_at": row["created_at"].isoformat(),
        "last_used_at": used.isoformat() if used else None,
    }


def register(app: FastAPI, operator: Callable[..., str], events: Events) -> None:
    """Adds the routes of a person's connected apps. An app that connects, one that is used for the first time, and one
    its person disconnects, is recorded as that person's doing."""

    def run[T](what: Callable[..., T], *args: Any) -> T:
        with app.state.pool.connection() as conn:
            return what(conn, *args)

    def mine() -> dict[str, Any]:
        owner = (works.current().for_user or "").strip().lower()
        return {"connections": [_served(row) for row in run(connections.of, owner)] if owner else []}

    @app.post("/v1/connections", openapi_extra=spoken.route(EDGE_ONLY))
    async def make(body: MakeIn, who: str = Depends(operator)) -> dict:
        """Makes a connection for the person who pressed Allow: `{id}`."""
        _service_only()
        return {"id": await asyncio.to_thread(run, connections.make, body.owner, body.app)}

    @app.post("/v1/connections/{connection_id}/redeem", openapi_extra=spoken.route(EDGE_ONLY))
    async def redeem(connection_id: str, body: RedeemIn, who: str = Depends(operator)) -> dict:
        """Trades the connection's code for its first refresh token, once: `{redeemed}`."""
        _service_only()
        made = await asyncio.to_thread(run, connections.redeem, connection_id, body.client_hash, body.refresh_hash)
        if made is not None:
            # The app is connected once it holds its tokens: Allow alone gives it none.
            events.emit("app_connected", {"app": made.app, "connection": connection_id}, actor=made.owner)
        return {"redeemed": made is not None}

    @app.post("/v1/connections/{connection_id}/rotate", openapi_extra=spoken.route(EDGE_ONLY))
    async def rotate(connection_id: str, body: RotateIn, who: str = Depends(operator)) -> dict:
        """Replaces the connection's refresh token: `{owner}`, null when the old token is refused."""
        _service_only()
        owner = await asyncio.to_thread(
            run, connections.rotate, connection_id, body.client_hash, body.old_hash, body.new_hash
        )
        return {"owner": owner}

    @app.post("/v1/connections/{connection_id}/stands", openapi_extra=spoken.route(EDGE_ONLY))
    async def stands(connection_id: str, who: str = Depends(operator)) -> dict:
        """Whose the connection is and its app's name, when it still stands: `{owner, app}`, null when it does not."""
        _service_only()
        found = await asyncio.to_thread(run, connections.stands, connection_id)
        if found and found.first_use:
            # Settings says "Not used yet" until then.
            events.emit("app_first_used", {"app": found.app, "connection": connection_id}, actor=found.owner)
        return {"owner": found.owner if found else None, "app": found.app if found else None}

    @app.post("/v1/connections/{connection_id}/goal", openapi_extra=spoken.route(EDGE_ONLY))
    async def take_goal(connection_id: str, who: str = Depends(operator)) -> dict:
        """Takes a place among the ten goals its owner's apps may make in a day: `{place}`, when it was taken,
        or null when none is left."""
        _service_only()
        place = await asyncio.to_thread(run, connections.take_goal, connection_id)
        return {"place": place.isoformat() if place else None}

    @app.delete("/v1/connections/{connection_id}/goal", openapi_extra=spoken.route(EDGE_ONLY))
    async def give_back_goal(connection_id: str, place: datetime, who: str = Depends(operator)) -> dict:
        """Gives back the place that was taken then, for a goal the planner refused."""
        _service_only()
        await asyncio.to_thread(run, connections.give_back_goal, connection_id, place)
        return {"given_back": True}

    @app.get(
        "/v1/me/connections",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "Settings lists the apps a person connected, and disconnects one.", never=spoken.Never.SETTINGS
            )
        ),
    )
    async def my_connections(who: str = Depends(operator)) -> dict:
        """The caller's connected apps, newest first: `{connections: [{id, app, created_at, last_used_at}]}`."""
        return await asyncio.to_thread(mine)

    @app.delete(
        "/v1/me/connections/{connection_id}",
        openapi_extra=spoken.route(
            spoken.Unspoken("A person disconnects an app on Settings, where they see which one it is.")
        ),
    )
    async def disconnect(connection_id: str, who: str = Depends(operator)) -> dict:
        """Disconnects one of the caller's apps, at once, and answers the ones still connected."""
        owner = (works.current().for_user or "").strip().lower()
        ended = await asyncio.to_thread(run, connections.end, owner, connection_id) if owner else None
        inbound.found(ended, "connected app")
        events.emit("app_disconnected", {"app": ended, "connection": connection_id}, actor=owner)
        return await asyncio.to_thread(mine)
