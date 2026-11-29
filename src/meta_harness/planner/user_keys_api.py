"""A user's own model provider keys: see which are set, set one, and remove one.

    GET    /v1/me/keys                 whether users' keys are on, and for each provider whether the caller's is set
    PUT    /v1/me/keys/{provider}      set the caller's key for a provider: {key}
    DELETE /v1/me/keys/{provider}      remove it

A key goes straight to the secret store (meta_harness.user_keys) and is never returned, logged or put in an
event. After a change the caller's model profile is registered with the HTTP Gateway again, so the next call
made for their work uses the keys they have now.
"""

import logging
import os
from collections.abc import Callable
from typing import Any

import httpx
from fastapi import Depends, FastAPI, HTTPException
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

from meta_harness import db, retrying, user_keys

log = logging.getLogger("meta_harness.planner")


class KeyIn(BaseModel):
    key: str = Field(min_length=1, max_length=500)


class ProfileError(RuntimeError):
    """A user's model profile could not be registered with the gateway. The message says what to do."""


def held(email: str) -> dict[str, dict[str, Any]]:
    """The keys a user has set, by provider: {hint, set_at, credential_ref}."""
    with db.connect(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT provider, credential_ref, hint, set_at FROM planner.user_key WHERE email = %s",
            (email.strip().lower(),),
        )
        return {
            row["provider"]: {
                "hint": row["hint"],
                "set_at": row["set_at"].isoformat(),
                "credential_ref": row["credential_ref"],
            }
            for row in cur.fetchall()
        }


def _record(email: str, provider: str, ref: str, hint: str) -> None:
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.user_key (email, provider, credential_ref, hint) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (email, provider) DO UPDATE SET credential_ref = EXCLUDED.credential_ref, "
            "hint = EXCLUDED.hint, set_at = now()",
            (email.strip().lower(), provider, ref, hint),
        )


def _forget(email: str, provider: str) -> bool:
    with db.connect(autocommit=True) as conn:
        gone = conn.execute(
            "DELETE FROM planner.user_key WHERE email = %s AND provider = %s", (email.strip().lower(), provider)
        )
        return gone.rowcount == 1


async def register(email: str, transport: httpx.AsyncBaseTransport | None = None) -> str | None:
    """Registers the user's model profile with the HTTP Gateway, from the keys they have set now. Returns the
    profile's hash, or None when the user has no key and so no profile. Registering the same profile again
    changes nothing at the gateway.

    Raises:
        ProfileError: The gateway is not set up, could not be reached, or refused the profile.
    """
    providers = sorted(held(email))
    if not providers:
        return None
    url, key = os.environ.get("GATEWAY_URL", "").rstrip("/"), os.environ.get("GATEWAY_API_KEY", "")
    if not url or not key:
        raise ProfileError("set GATEWAY_URL and GATEWAY_API_KEY in the planner's environment")
    document = user_keys.profile(email, providers)
    try:
        async with httpx.AsyncClient(timeout=30.0, transport=retrying.async_transport(transport)) as client:
            answer = await client.put(
                f"{url}/v1/model-profiles/{user_keys.user_id(email)}",
                json=document,
                headers={"Authorization": f"Bearer {key}"},
            )
    except httpx.HTTPError as err:
        raise ProfileError(f"the HTTP Gateway could not be reached ({type(err).__name__}). Try again") from err
    if answer.status_code != 200:
        try:
            said = answer.json()
        except ValueError:
            said = {}
        why = str(said.get("detail") or said.get("error") or answer.text)[:300]
        raise ProfileError(f"the HTTP Gateway refused the keys ({answer.status_code}): {why}")
    return str(answer.json().get("content_hash") or "")


def register_routes(
    app: FastAPI,
    operator: Callable[..., str],
    events: Any,
    transport: httpx.AsyncBaseTransport | None = None,
    store_transport: httpx.BaseTransport | None = None,
) -> None:
    """Adds the routes. transport: the gateway's, for tests. store_transport: the secret store's, for tests."""

    def shown(email: str) -> dict:
        mine = held(email)
        return {
            "enabled": user_keys.enabled(),
            "keys": [
                {
                    "provider": provider,
                    "name": user_keys.NAMES[provider],
                    "set": provider in mine,
                    "hint": mine.get(provider, {}).get("hint", ""),
                    "set_at": mine.get(provider, {}).get("set_at"),
                }
                for provider in user_keys.PROVIDERS
            ],
        }

    def known(provider: str) -> str:
        if provider not in user_keys.PROVIDERS:
            raise HTTPException(
                status_code=404, detail=f"{provider} is not a provider. Use one of {', '.join(user_keys.PROVIDERS)}"
            )
        return provider

    def on() -> None:
        if not user_keys.enabled():
            raise HTTPException(
                status_code=409,
                detail=(
                    "users' own model keys are not turned on in this deployment, and every run uses the "
                    f"deployment's keys. An admin sets {user_keys.SETTING}, then deploys"
                ),
            )

    @app.get("/v1/me/keys")
    def my_keys(who: str = Depends(operator)) -> dict:
        """Whether users' own keys are on, and which of the caller's are set. Never a key."""
        return shown(who)

    @app.put("/v1/me/keys/{provider}")
    async def set_key(provider: str, body: KeyIn, who: str = Depends(operator)) -> dict:
        """Store the caller's key for a provider, replacing any they had."""
        known(provider)
        on()
        try:
            key = user_keys.check(body.key)
            ref = user_keys.store(who, provider, key, store_transport)
        except user_keys.KeyError_ as err:
            raise HTTPException(status_code=422, detail=str(err)) from err
        _record(who, provider, ref, user_keys.hint(key))
        events.emit("user_key_set", {"provider": provider}, actor=who)
        try:
            await register(who, transport)
        except ProfileError as err:
            # The key is stored. The gateway reads it at the next call, which registers the profile again.
            log.error("planner: %s's model profile could not be registered after a key change: %s", who, err)
            raise HTTPException(
                status_code=502, detail=f"the key is saved, and the HTTP Gateway could not check it yet: {err}"
            ) from err
        return shown(who)

    @app.delete("/v1/me/keys/{provider}")
    async def remove_key(provider: str, who: str = Depends(operator)) -> dict:
        """Remove the caller's key for a provider. Removing one that is not set changes nothing."""
        known(provider)
        on()
        try:
            user_keys.remove(who, provider, store_transport)
        except user_keys.KeyError_ as err:
            raise HTTPException(status_code=502, detail=str(err)) from err
        if _forget(who, provider):
            events.emit("user_key_removed", {"provider": provider}, actor=who)
        try:
            await register(who, transport)
        except ProfileError as err:
            log.error("planner: %s's model profile could not be registered after a key change: %s", who, err)
        return shown(who)
