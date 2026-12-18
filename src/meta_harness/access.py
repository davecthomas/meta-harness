"""Live access checks for long-lived console connections (SSE event streams and Talk WebSockets).

The edge checks a user's access list and role when a connection opens, while a stream or spoken conversation
can stay open for up to an hour. Both `events/service.py` and `planner/talk.py` use this module to read the
current row in `planner.console_user` so a deprovisioned user or one whose role dropped (`admin` or `muxxy_dev`)
loses access promptly.
"""

from __future__ import annotations

import enum

import psycopg

from meta_harness import access_levels
from meta_harness.planner import rows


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


def _lost_access(opened_role: str, current_role: str) -> bool:
    """Whether `current_role` holds a lower level than `opened_role` in any area of the access table."""
    opened = access_levels.role_of(opened_role)
    current = access_levels.role_of(current_role)
    if opened == current:
        return False
    return any(
        not access_levels.at_least(area.get(current, access_levels.NONE), area.get(opened, access_levels.NONE))
        for area in access_levels.TABLE.values()
    )


def _lookup(conn: psycopg.Connection, user: str | None, role: str) -> tuple[Standing, str | None]:
    if not user or not user.strip():
        return Standing.UNKNOWN, None
    row = rows.role_and_status(conn, user.strip())
    if row is None:
        return Standing.UNKNOWN, None
    if row["status"] == "deprovisioned":
        return Standing.DEPROVISIONED, None
    normalized = access_levels.role_of(row["role"])
    if _lost_access(role, normalized):
        return Standing.DEMOTED, normalized
    return Standing.ALLOWED, normalized


def standing(conn: psycopg.Connection, user: str | None, role: str = access_levels.USER) -> Standing:
    """Current access standing for `(user, role)` from `planner.console_user`."""
    return _lookup(conn, user, role)[0]


class Guard:
    """Tracks one live console connection's access over its lifetime.

    Remembers whether `planner.console_user` held a row when the connection opened: a user with no row
    (as in local dev or isolated tests without seeded users) stays allowed, whereas a known user whose row
    disappears is treated as deprovisioned.
    """

    def __init__(
        self,
        user: str | None,
        role: str = access_levels.USER,
        *,
        known_at_open: bool = False,
    ) -> None:
        self.user = user.strip().lower() if user and user.strip() else None
        self.role = access_levels.role_of(role) if self.user else ""
        self.known_at_open = known_at_open
        self.current_role: str | None = None

    def open(self, conn: psycopg.Connection) -> Standing:
        """Check access at connection open and record whether this user is in `planner.console_user`."""
        now, current = _lookup(conn, self.user, self.role)
        self.known_at_open = now is not Standing.UNKNOWN
        self.current_role = current
        return now

    def revoked(self, conn: psycopg.Connection) -> Revoked | None:
        """Why this connection must end now, or None when it may continue."""
        if not self.user:
            return None
        now, current = _lookup(conn, self.user, self.role)
        self.current_role = current
        if now is Standing.DEPROVISIONED:
            return Revoked.DEPROVISIONED
        if now is Standing.DEMOTED:
            return Revoked.DEMOTED
        if self.known_at_open and now is Standing.UNKNOWN:
            return Revoked.DEPROVISIONED
        return None
