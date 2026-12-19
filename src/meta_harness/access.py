"""Live access checks for long-lived console connections (SSE event streams and Talk WebSockets).

The edge checks a user's access list and role when a connection opens, while a stream or spoken conversation
can stay open for up to an hour. Both `events/service.py` and `planner/talk.py` use this module to read the
current row in `planner.console_user` so a deprovisioned user or demoted admin loses access promptly.
"""

from __future__ import annotations

import enum

import psycopg


class Standing(enum.StrEnum):
    """Where a console user stands against the identity and role a live connection opened with."""

    ALLOWED = "allowed"
    UNKNOWN = "unknown"
    DEPROVISIONED = "deprovisioned"
    DEMOTED = "demoted"


class Revoked(enum.StrEnum):
    """Why a live console connection must end now."""

    DEPROVISIONED = "deprovisioned"
    DEMOTED = "demoted"


def standing(conn: psycopg.Connection, user: str | None, admin: bool) -> Standing:
    """Current access standing for `(user, admin)` from `planner.console_user`."""
    if not user or not user.strip():
        return Standing.UNKNOWN
    row = conn.execute(
        "SELECT role, status FROM planner.console_user WHERE lower(email) = %s",
        (user.strip().lower(),),
    ).fetchone()
    if row is None:
        return Standing.UNKNOWN
    role, status = row
    if status == "deprovisioned":
        return Standing.DEPROVISIONED
    if admin and role != "admin":
        return Standing.DEMOTED
    return Standing.ALLOWED


class Guard:
    """Tracks one live console connection's access over its lifetime.

    Remembers whether `planner.console_user` held a row when the connection opened: a user with no row
    (as in local dev or isolated tests without seeded users) stays allowed unless another signal revokes
    them, whereas a known user whose row disappears is treated as deprovisioned.
    """

    def __init__(self, user: str | None, admin: bool) -> None:
        self.user = user.strip().lower() if user and user.strip() else None
        self.admin = admin
        self.known_at_open = False

    def open(self, conn: psycopg.Connection) -> Standing:
        """Check access at connection open and record whether this user is in `planner.console_user`."""
        now = standing(conn, self.user, self.admin)
        self.known_at_open = now is not Standing.UNKNOWN
        return now

    def revoked(self, conn: psycopg.Connection) -> Revoked | None:
        """Why this connection must end now, or None when it may continue."""
        if not self.user:
            return None
        now = standing(conn, self.user, self.admin)
        if now is Standing.DEPROVISIONED:
            return Revoked.DEPROVISIONED
        if now is Standing.DEMOTED:
            return Revoked.DEMOTED
        if self.known_at_open and now is Standing.UNKNOWN:
            return Revoked.DEPROVISIONED
        return None
