"""The values the edge signs for a connected app, and its refresh tokens (docs/specs/connect-apps.md).

Each signed value is of one kind: an app's client id, the sealed request the Allow page is opened with, the code
an app trades, or the access token that opens `/mcp`. A kind has its own key, derived from MH_SESSION_KEY under
the kind's label, and the value names its kind, which the reader requires. So no value of one kind is read as
another, and none is read as a console session: `session_claims` takes a token with no `scope` as a session, so
one signed with the session's own key would open the whole console.

A refresh token is not signed. It is the connection's id and a secret, and the planner keeps only its hash.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import time
from typing import Any

import jwt

# The kinds of value the edge signs.
CLIENT, REQUEST, CODE, ACCESS = "client", "request", "code", "access"
# A client id is all Muxxy holds of an app, so it never ends. Every other kind does.
KINDS = (CLIENT, REQUEST, CODE, ACCESS)
# A refresh token: the connection's id as the planner makes it, a dot, and 32 bytes written for an address.
_REFRESH = re.compile(r"([0-9a-f]{32})\.[A-Za-z0-9_-]{43}")


class Signer:
    """Signs and reads the edge's values for connected apps, each kind under its own key."""

    def __init__(self, session_key: str) -> None:
        if not session_key:
            raise ValueError("a connected app's values need MH_SESSION_KEY to derive their keys from")
        self._root = session_key.encode()

    def key(self, label: str) -> bytes:
        """The key for one label: never the session's own, and never another label's."""
        return hmac.new(self._root, b"connect:" + label.encode(), hashlib.sha256).digest()

    def sign(self, kind: str, claims: dict[str, Any], seconds: int | None) -> str:
        """A signed value of this kind holding the claims, good for `seconds`; None for one that never ends."""
        issued = int(time.time())
        held = {**claims, "scope": f"connect:{kind}", "iat": issued}
        if seconds is not None:
            held["exp"] = issued + seconds
        return jwt.encode(held, self.key(kind), algorithm="HS256")

    def read(self, kind: str, token: str) -> dict[str, Any] | None:
        """What a value of this kind holds, or None when it is missing, forged, ended, or of another kind. Only a
        client id may lack an end."""
        if not token or kind not in KINDS:
            return None
        needs = [] if kind == CLIENT else ["exp"]
        try:
            # Another copy of the edge may have signed it a moment ago by its own clock, so `iat` is not checked.
            held = jwt.decode(
                token, self.key(kind), algorithms=["HS256"], options={"require": needs, "verify_iat": False}
            )
        except jwt.PyJWTError:
            return None
        return held if held.get("scope") == f"connect:{kind}" else None


def new_refresh(connection_id: str) -> str:
    """A first refresh token for a connection."""
    return f"{connection_id}.{secrets.token_urlsafe(32)}"


def next_refresh(signer: Signer, token: str) -> str:
    """The refresh token that replaces this one. It is worked out from the old one with a key of the server's, so
    an app that refreshes twice with one token, or lost the first answer, gets the same one both times."""
    made = hmac.new(signer.key("refresh"), token.encode(), hashlib.sha256).digest()
    return f"{token.partition('.')[0]}.{base64.urlsafe_b64encode(made).decode().rstrip('=')}"


def connection_of(token: str) -> str | None:
    """The id of the connection a refresh token names, or None for text that is not a refresh token of Muxxy's."""
    shaped = _REFRESH.fullmatch(token)
    return shaped.group(1) if shaped else None


def hashed(token: str) -> str:
    """What the planner keeps of a refresh token."""
    return hashlib.sha256(token.encode()).hexdigest()
