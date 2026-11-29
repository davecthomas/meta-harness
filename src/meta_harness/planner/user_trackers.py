"""A user's own sign-in to a tracker: Jira, as the account and API token they give.

    GET    /v1/me/trackers          for each tracker a user signs in to: whether theirs is set, and as whom
    PUT    /v1/me/trackers/jira     set the caller's Jira account and API token: {account, token}
    DELETE /v1/me/trackers/jira     remove them

A user's goal reads and writes Jira as that user (docs/specs/multi-user.md). GitHub Issues needs nothing here:
a goal already works on GitHub as its creator, through their GitHub connection.

The token goes to the secret store, as a model key does (meta_harness.user_keys), and is never returned, logged
or put in an event. The Jira adapter asks `signin` whose account to use for the work it is doing.
"""

import logging
import re
import time
from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

from meta_harness import db, user_keys

log = logging.getLogger("meta_harness.planner")

JIRA = "jira"
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
CONNECT = "Connect your Jira account in Settings, under Jira, then try again"
# How long a user's sign-in is remembered, so a sweep's many calls to Jira do not read the store for each.
HELD_SECONDS = 60.0
_held: dict[str, tuple[float, tuple[str, str] | None]] = {}


class JiraIn(BaseModel):
    account: str = Field(min_length=3, max_length=320)
    token: str = Field(min_length=1, max_length=500)


def connection(email: str) -> dict[str, Any] | None:
    """A user's Jira sign-in as recorded: {account, hint, set_at}. None when they have set none."""
    with db.connect(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT account, hint, set_at FROM planner.user_tracker WHERE email = %s AND tracker = %s",
            (email.strip().lower(), JIRA),
        )
        row = cur.fetchone()
    return {"account": row["account"], "hint": row["hint"], "set_at": row["set_at"].isoformat()} if row else None


def forget(email: str | None = None) -> None:
    """Drops what is remembered of a user's sign-in, or of every user's: one was just set or removed."""
    if email is None:
        _held.clear()
    else:
        _held.pop(email.strip().lower(), None)


def signin(standing: Callable[[str | None], str]) -> Callable[[], tuple[str, str] | None]:
    """How the Jira adapter learns whose account to use: a function answering (account, token) for the user the
    work is for, or None for the deployment's own account. standing: how that user's work is paid for
    (user_keys_api.standing), which also says whose account a user with none of their own uses.

    The answer follows the rule for model keys: a user's own sign-in when they set one; the deployment's for
    the deployment's own work and for an admin with none; and a refusal for any other user with none.
    """

    def mine() -> tuple[str, str] | None:
        who = user_keys.payer()
        if not who or not user_keys.enabled():
            return None
        kept = _held.get(who)
        if kept and time.monotonic() - kept[0] < HELD_SECONDS:
            return kept[1]
        found = connection(who)
        if found is None:
            if standing(who) != "deployment" and not _is_admin(who):
                from meta_harness.trackers.base import TrackerError

                raise TrackerError(f"{who} has not connected a Jira account. {CONNECT}", retryable=False)
            answer = None
        else:
            token = user_keys.read(who, JIRA)
            answer = (found["account"], token) if token else None
        _held[who] = (time.monotonic(), answer)
        return answer

    return mine


def _is_admin(email: str) -> bool:
    with db.connect(autocommit=True) as conn:
        row = conn.execute(
            "SELECT 1 FROM planner.console_user WHERE email = %s AND role = 'admin' AND status <> 'deprovisioned'",
            (email.strip().lower(),),
        ).fetchone()
    return row is not None


def register(app: FastAPI, operator: Callable[..., str], events: Any, store_transport: Any = None) -> None:
    """Adds the routes. store_transport: the secret store's, for tests."""

    def shown(email: str) -> dict:
        found = connection(email)
        return {
            "enabled": user_keys.enabled(),
            "jira": {
                "set": found is not None,
                "account": (found or {}).get("account", ""),
                "hint": (found or {}).get("hint", ""),
                "set_at": (found or {}).get("set_at"),
            },
        }

    def on() -> None:
        if not user_keys.enabled():
            raise HTTPException(
                status_code=409,
                detail=(
                    "users' own sign-ins are not turned on in this deployment, and Jira is read with the "
                    f"deployment's account. An admin sets {user_keys.SETTING}, then deploys"
                ),
            )

    @app.get("/v1/me/trackers")
    def my_trackers(who: str = Depends(operator)) -> dict:
        """Whether users' own sign-ins are on, and the caller's Jira account when they set one. Never a token."""
        return shown(who)

    @app.put("/v1/me/trackers/jira")
    def set_jira(body: JiraIn, who: str = Depends(operator)) -> dict:
        """Store the caller's Jira account and API token, replacing any they had."""
        on()
        account = body.account.strip().lower()
        if not EMAIL.match(account):
            raise HTTPException(
                status_code=422, detail="the Jira account is its email address, such as name@example.com"
            )
        try:
            token = user_keys.check(body.token)
            ref = user_keys.store(who, JIRA, token, store_transport)
        except user_keys.KeyError_ as err:
            raise HTTPException(status_code=422, detail=str(err)) from err
        with db.connect(autocommit=True) as conn:
            conn.execute(
                "INSERT INTO planner.user_tracker (email, tracker, account, credential_ref, hint) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (email, tracker) DO UPDATE SET account = EXCLUDED.account, "
                "credential_ref = EXCLUDED.credential_ref, hint = EXCLUDED.hint, set_at = now()",
                (who.strip().lower(), JIRA, account, ref, user_keys.hint(token)),
            )
        forget(who)
        events.emit("user_tracker_set", {"tracker": JIRA}, actor=who)
        return shown(who)

    @app.delete("/v1/me/trackers/jira")
    def remove_jira(who: str = Depends(operator)) -> dict:
        """Remove the caller's Jira sign-in. Removing one that is not set changes nothing."""
        on()
        try:
            user_keys.remove(who, JIRA, store_transport)
        except user_keys.KeyError_ as err:
            raise HTTPException(status_code=502, detail=str(err)) from err
        with db.connect(autocommit=True) as conn:
            gone = conn.execute(
                "DELETE FROM planner.user_tracker WHERE email = %s AND tracker = %s", (who.strip().lower(), JIRA)
            )
        forget(who)
        if gone.rowcount == 1:
            events.emit("user_tracker_removed", {"tracker": JIRA}, actor=who)
        return shown(who)
