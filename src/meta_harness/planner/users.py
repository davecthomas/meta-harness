"""The console's users: who may sign in, and as an admin, a Muxxy dev or a regular user.

    GET    /v1/admin/users                 every user, with role, status, who invited them and their last sign-in
    POST   /v1/admin/users                 invite an email, with a role
    POST   /v1/admin/users/{email}/invite-sent   record that the console copied the invite email for this person
    PATCH  /v1/admin/users/{email}         set a user's role
    DELETE /v1/admin/users/{email}         deprovision a user: they can no longer sign in
    POST   /v1/admin/users/seed            the edge's first access list, taken only while there are no users
    POST   /v1/admin/users/{email}/signed-in   the edge reports a sign-in

The access list used to be two environment variables on the edge, so adding a person or making one an admin
was a deploy. The users are now rows here, beside each user's settings, and an admin changes them from the
console. The edge asks for the list and decides each request by it (meta_harness.edge.directory); it lets only
an admin reach these paths, and keeps the last two for itself.

There is always an admin: the last one can be neither deprovisioned nor made a regular user.

A Muxxy dev is a regular user a sysadmin lets steer the agents that change Muxxy's own code (planner/muxxy_devs.py).
The role column keeps admin and user, which every check of an admin reads, and a flag beside it marks a Muxxy dev:
the role the console shows and sets is one of the three (ROLES).
"""

import asyncio
import logging
import re
from datetime import timedelta
from typing import Any, Callable, Literal

import psycopg
from fastapi import Depends, FastAPI

from meta_harness import owners, spoken
from psycopg.rows import dict_row
from pydantic import BaseModel, Field
from meta_harness import errors
from meta_harness import work
from meta_harness.events.client import stable_event_id
from meta_harness.planner import trust

ROLES = ("admin", "muxxy_dev", "user")
Role = Literal["admin", "muxxy_dev", "user"]
log = logging.getLogger("meta_harness.planner")

# The role a user is shown with: admin or user as kept, and muxxy_dev for a user so marked.
COLUMNS = (
    "email, CASE WHEN role = 'user' AND muxxy_dev THEN 'muxxy_dev' ELSE role END AS role, status, invited_by, "
    "invited_at, last_sign_in_at, updated_at, first_name, invite_sent_at"
)
EMAIL = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class UserError(errors.YoursToFix, ValueError):
    """A change to the users the planner refuses. The message says why."""


class NotFound(errors.NotThere, LookupError):
    pass


class InviteIn(BaseModel):
    email: str = Field(pattern=EMAIL, max_length=320)
    role: Role = "user"


class DomainsIn(BaseModel):
    domains: list[str] = Field(min_length=1, max_length=50)


class RoleIn(BaseModel):
    role: Role


def _kept(role: str) -> tuple[str, bool]:
    """A role as the table keeps it: admin or user, and whether the user is a Muxxy dev."""
    return ("admin" if role == "admin" else "user"), role == "muxxy_dev"


def role_of(conn: psycopg.Connection, email: str) -> Role:
    """The role a user holds now (ROLES): a user for anyone who may no longer sign in, or is no user at all."""
    found = conn.execute(
        "SELECT CASE WHEN role = 'admin' THEN 'admin' WHEN muxxy_dev THEN 'muxxy_dev' ELSE 'user' END "
        "FROM planner.console_user WHERE lower(email) = lower(%s) AND status <> 'deprovisioned'",
        (email.strip(),),
    ).fetchone()
    return found[0] if found else "user"


def is_muxxy_dev(conn: psycopg.Connection, email: str) -> bool:
    """Whether the email is a user who may still sign in and is an admin or a Muxxy dev."""
    found = conn.execute(
        "SELECT 1 FROM planner.console_user WHERE lower(email) = lower(%s) AND status <> 'deprovisioned' "
        "AND (role = 'admin' OR muxxy_dev)",
        (email.strip(),),
    ).fetchone()
    return found is not None


class SignedInIn(BaseModel):
    first_name: str | None = Field(default=None, max_length=80)


class SeedIn(BaseModel):
    users: list[InviteIn] = Field(max_length=1000)


def _user(row: dict) -> dict:
    for key in ("invited_at", "last_sign_in_at", "updated_at", "invite_sent_at"):
        row[key] = row[key].isoformat() if row[key] else None
    return row


def list_users(conn: psycopg.Connection) -> list[dict]:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT {COLUMNS} FROM planner.console_user ORDER BY status = 'deprovisioned', email")
        return [_user(row) for row in cur.fetchall()]


def first_names(conn: psycopg.Connection, emails: list[str]) -> dict[str, str]:
    """The first name each of these users signed in with, by email. One with none known, or no user, is left out."""
    rows = conn.execute(
        "SELECT email, first_name FROM planner.console_user WHERE email = ANY(%s) AND first_name IS NOT NULL",
        (sorted(set(emails)),),
    ).fetchall()
    return {row[0]: row[1] for row in rows}


def _other_admins(cur: psycopg.Cursor, email: str) -> int:
    cur.execute(
        "SELECT count(*) AS n FROM planner.console_user WHERE role = 'admin' AND status <> 'deprovisioned' "
        "AND email <> %s",
        (email,),
    )
    return cur.fetchone()["n"]


DOMAIN = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")


def domains(conn: psycopg.Connection) -> list[str]:
    """The email domains a user may be invited from, in order."""
    return [row[0] for row in conn.execute("SELECT domain FROM planner.invite_domain ORDER BY domain").fetchall()]


def set_domains(conn: psycopg.Connection, wanted: list[str]) -> list[str]:
    """Replace the domains a user may be invited from. At least one, each a domain name such as example.com:
    an empty list would let an invite go anywhere."""
    cleaned = sorted({d.strip().lower().lstrip("@") for d in wanted if d.strip()})
    if not cleaned:
        raise UserError("name at least one domain, such as example.com: invites are limited to the domains listed")
    for domain in cleaned:
        if not DOMAIN.match(domain):
            raise UserError(f"{domain!r} is not a domain name. Write it as example.com, with no @ and no spaces")
    with conn.transaction():
        conn.execute("DELETE FROM planner.invite_domain")
        for domain in cleaned:
            conn.execute("INSERT INTO planner.invite_domain (domain) VALUES (%s)", (domain,))
    return cleaned


def invite(conn: psycopg.Connection, email: str, role: str, by: str) -> dict:
    """Let an email sign in, with a role. One who was deprovisioned is invited again; one who may already
    sign in is refused, and so is an address at a domain invites are not allowed from."""
    email = email.strip().lower()
    if owners.is_system(email):
        raise UserError(f"{owners.SYSTEM} is the owner of Muxxy's own goals, and no user may have it. Invite an email")
    allowed = domains(conn)
    if email.rpartition("@")[2] not in allowed:
        raise UserError(
            f"{email} is not at a domain invites are allowed from ({', '.join(allowed) or 'none'}). "
            "Change the allowed domains on the Invites tab of the Users page, then invite again"
        )
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT status FROM planner.console_user WHERE email = %s FOR UPDATE", (email,))
        row = cur.fetchone()
        if row and row["status"] != "deprovisioned":
            raise UserError(f"{email} is already a user ({row['status']})")
        kept, dev = _kept(role)
        cur.execute(
            "INSERT INTO planner.console_user (email, role, muxxy_dev, status, invited_by) "
            "VALUES (%s, %s, %s, 'invited', %s) "
            "ON CONFLICT (email) DO UPDATE SET role = EXCLUDED.role, muxxy_dev = EXCLUDED.muxxy_dev, "
            "status = 'invited', invited_by = EXCLUDED.invited_by, invited_at = now(), last_sign_in_at = NULL, "
            f"invite_sent_at = NULL, updated_at = now() RETURNING {COLUMNS}",
            (email, kept, dev, by),
        )
        return _user(cur.fetchone())


def invite_sent(conn: psycopg.Connection, email: str) -> dict:
    """Record that the invite email was copied and a draft opened for this person, from now. Muxxy cannot see the
    sysadmin's mailbox, so this is the press, not the delivery. A second call sets the time again."""
    email = email.strip().lower()
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT status FROM planner.console_user WHERE email = %s FOR UPDATE", (email,))
        row = cur.fetchone()
        if row is None or row["status"] == "deprovisioned":
            raise NotFound(email)
        if row["status"] != "invited":
            raise UserError(f"{email} has signed in already, so there is no invite to send")
        cur.execute(
            "UPDATE planner.console_user SET invite_sent_at = now(), updated_at = now() WHERE email = %s "
            f"RETURNING {COLUMNS}",
            (email,),
        )
        updated = cur.fetchone()
        assert updated is not None
        return _user(updated)


def unsent(conn: psycopg.Connection, older_than: timedelta) -> list[dict]:
    """The invited people whose invite email has no recorded send and who were invited at least this long ago,
    oldest first."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT email, invited_by, invited_at FROM planner.console_user "
            "WHERE status = 'invited' AND invite_sent_at IS NULL AND invited_at <= now() - %s "
            "ORDER BY invited_at, email",
            (older_than,),
        )
        return [{**row, "invited_at": row["invited_at"].isoformat()} for row in cur.fetchall()]


def set_role(conn: psycopg.Connection, email: str, role: str) -> tuple[dict, str]:
    """Set a user's role, one of ROLES. Returns (user, the role before). The last admin stays one."""
    email = email.strip().lower()
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT role, muxxy_dev, status FROM planner.console_user WHERE email = %s FOR UPDATE", (email,))
        row = cur.fetchone()
        if row is None or row["status"] == "deprovisioned":
            raise NotFound(email)
        if row["role"] == "admin" and role != "admin" and _other_admins(cur, email) == 0:
            raise UserError(f"{email} is the only admin: make someone else an admin first")
        before = "muxxy_dev" if row["role"] == "user" and row["muxxy_dev"] else row["role"]
        kept, dev = _kept(role)
        cur.execute(
            "UPDATE planner.console_user SET role = %s, muxxy_dev = %s, updated_at = now() WHERE email = %s "
            f"RETURNING {COLUMNS}",
            (kept, dev, email),
        )
        return _user(cur.fetchone()), before


def end_work(email: str, events: Any, who: str) -> dict:
    """Stops what a deprovisioned user's account was still doing: pauses their goals that review, plan or run, and
    removes their model keys and their GitHub connection. Tasks already running finish their run; no new one
    starts for a paused goal. Each pause is recorded as it is made, with who asked (who, the sysadmin) and why,
    so the goal's history and its running time miss none even when a later step fails. Returns what was ended:
    {paused, keys, github}."""
    from meta_harness import db, user_keys
    from meta_harness.planner import goal_moves, store

    email = email.strip().lower()
    paused: list[str] = []
    # The sysadmin asked for this, and the goals are another user's: it is the deployment's own work.
    with work.current().seen_by(None).run(), db.session(autocommit=True) as conn:
        # Its goals that may be paused: the ones that review, plan or run.
        rows = conn.execute(
            "SELECT id FROM planner.goal WHERE lower(COALESCE(owner, created_by)) = %s AND status = ANY(%s)",
            (email, list(goal_moves.PAUSABLE)),
        ).fetchall()
        for (goal_id,) in rows:
            try:
                goal_moves.pause_for(events, goal_id, who, owner_deprovisioned=True)
                paused.append(goal_id)
            except (store.GoalError, store.NotFound) as err:
                log.error(
                    "goal %s of %s could not be paused: %s. Pause it on its page",
                    goal_id,
                    email,
                    err,
                    extra={"problem": "work"},
                )
        providers = [row[0] for row in conn.execute("SELECT provider FROM planner.user_key WHERE email = %s", (email,))]
    for provider in providers:
        user_keys.remove(email, provider)
    with db.session(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.user_key WHERE email = %s", (email,))
        gone = conn.execute("DELETE FROM planner.github_connection WHERE lower(identity) = %s", (email,))
    return {"paused": paused, "keys": providers, "github": gone.rowcount > 0}


def deprovision(conn: psycopg.Connection, email: str) -> dict:
    """End a user's access. The last admin cannot be deprovisioned."""
    email = email.strip().lower()
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT role, status FROM planner.console_user WHERE email = %s FOR UPDATE", (email,))
        row = cur.fetchone()
        if row is None or row["status"] == "deprovisioned":
            raise NotFound(email)
        if row["role"] == "admin" and _other_admins(cur, email) == 0:
            raise UserError(f"{email} is the only admin: make someone else an admin first")
        cur.execute(
            "UPDATE planner.console_user SET status = 'deprovisioned', updated_at = now() WHERE email = %s "
            f"RETURNING {COLUMNS}",
            (email,),
        )
        return _user(cur.fetchone())


def seed(conn: psycopg.Connection, users: list[tuple[str, str]], by: str) -> int:
    """Take the edge's first access list, only while there are no users at all. Returns how many were added."""
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute("LOCK TABLE planner.console_user IN EXCLUSIVE MODE")
        cur.execute("SELECT count(*) AS n FROM planner.console_user")
        if cur.fetchone()["n"]:
            return 0
        users = [(email, role) for email, role in users if not owners.is_system(email)]
        for email, role in users:
            # An invitation waiting, like any other: a user is active once they have signed in. Marking the
            # whole first list active made 49 people who had never signed in read as users.
            kept, dev = _kept(role)
            cur.execute(
                "INSERT INTO planner.console_user (email, role, muxxy_dev, status, invited_by, invite_sent_at) "
                "VALUES (%s, %s, %s, 'invited', %s, now()) ON CONFLICT (email) DO NOTHING",
                (email.strip().lower(), kept, dev, by),
            )
        return len(users)


def signed_in(conn: psycopg.Connection, email: str, first_name: str | None = None) -> dict | None:
    """A user signed in: an invited one is active from now. The first name Google gave keeps the one known
    before when Google gave none, since the invite email signs off with it.

    Returns the user's email, first name and when they were invited when this is their first sign-in since that
    invite: their last sign-in was empty before it. None for any later sign-in, and for no such user. The read of
    the last sign-in and its update are one statement, so of two reports of the same sign-in only one is first."""
    name = (first_name or "").strip() or None
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "WITH before AS (SELECT email, last_sign_in_at FROM planner.console_user "
            "WHERE email = %s AND status <> 'deprovisioned' FOR UPDATE) "
            "UPDATE planner.console_user u SET status = 'active', last_sign_in_at = now(), updated_at = now(), "
            "first_name = COALESCE(%s, u.first_name) FROM before WHERE u.email = before.email "
            "RETURNING u.email, u.first_name, u.invited_at, before.last_sign_in_at IS NULL AS first",
            (email.strip().lower(), name),
        )
        row = cur.fetchone()
    if row is None or not row["first"]:
        return None
    return {"email": row["email"], "first_name": row["first_name"], "invited_at": row["invited_at"]}


def register(
    app: FastAPI, operator: Callable[..., str], events: Any, role_ended: Callable[[str, str], None] = lambda *_: None
) -> None:
    """Adds the users routes. Only a sysadmin reaches them (access_levels.USERS), and invite domains, which every
    user reads (access_levels.INVITES). The seed and the sign-in report are the edge's own calls, with its key.
    role_ended: starts what ends when a person becomes a user, or no user at all, by their email and the sysadmin who
    did it (former_devs.py). It is called on the service's event loop."""

    def refused(err: Exception) -> errors.MuxxyError:
        if isinstance(err, NotFound):
            return errors.NotThere(f"{err.args[0]} is not a user. Reload the Users page to see who is")
        return errors.NotNow(str(err))

    @app.get(
        "/v1/admin/users",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Lists every user with their role, sign-in state and trust level.",
                ("who are the users", "list the users", "show me everyone with access", "who can sign in"),
            )
        ),
    )
    def users(who: str = Depends(operator)) -> dict:
        """Every user, each Muxxy dev's with their trust level and share (trust_api.with_levels)."""
        from meta_harness.planner import trust_api

        with app.state.pool.connection() as conn:
            return {"users": trust_api.with_levels(conn, list_users(conn))}

    @app.post(
        "/v1/admin/users",
        status_code=201,
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Invites a person by email with a role: user, Muxxy dev or admin.",
                ("invite a user", "add a new user", "give someone access", "invite a person to Muxxy"),
                takes={
                    "email": spoken.Input.words(),
                    "role": spoken.Input.choice(
                        spoken.Choice(("user", "regular user"), "user"),
                        spoken.Choice(("muxxy dev", "developer"), "muxxy_dev"),
                        spoken.Choice(("admin", "sysadmin"), "admin"),
                    ),
                },
                at_once=True,
            )
        ),
    )
    def invite_user(body: InviteIn, who: str = Depends(operator)) -> dict:
        try:
            with app.state.pool.connection() as conn:
                user = invite(conn, body.email, body.role, who)
        except UserError as err:
            raise refused(err) from err
        # Version 2 names a Muxxy dev among the roles (events/types.py).
        events.emit("user_invited", {"email": user["email"], "role": user["role"]}, actor=who, schema_version=2)
        return user

    @app.post(
        "/v1/admin/users/{email}/invite-sent",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "The console calls it after it opens the invite email draft. A person never calls it by hand."
            )
        ),
    )
    def invite_was_sent(email: str, who: str = Depends(operator)) -> dict:
        """The console copied the invite email and opened a draft: record when."""
        try:
            with app.state.pool.connection() as conn:
                user = invite_sent(conn, email)
        except (UserError, NotFound) as err:
            raise refused(err) from err
        events.emit("user_invite_sent", {"email": user["email"]}, actor=who)
        return user

    @app.get(
        "/v1/admin/invite-domains",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Lists the email domains a person may be invited from.",
                ("which invite domains are allowed", "list the invite domains", "what domains can be invited"),
            )
        ),
    )
    def invite_domains(who: str = Depends(operator)) -> dict:
        """The email domains a user may be invited from."""
        with app.state.pool.connection() as conn:
            return {"domains": domains(conn)}

    @app.put(
        "/v1/admin/invite-domains",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Replaces the email domains a person may be invited from.",
                ("set the invite domains", "change the allowed invite domains", "replace the invite domains"),
                takes={"domains": spoken.Input.words()},
            )
        ),
    )
    def set_invite_domains(body: DomainsIn, who: str = Depends(operator)) -> dict:
        """Replace the domains a user may be invited from. Users already invited keep their access."""
        with app.state.pool.connection() as conn:
            before = domains(conn)
            now = set_domains(conn, body.domains)
        if now != before:
            events.emit("invite_domains_changed", {"from": before, "to": now}, actor=who)
        return {"domains": now}

    @app.post(
        "/v1/admin/users/seed",
        openapi_extra=spoken.route(
            spoken.Unspoken("The edge calls it with its own key to add the first users at startup.")
        ),
    )
    def seed_users(body: SeedIn, who: str = Depends(operator)) -> dict:
        with app.state.pool.connection() as conn:
            added = seed(conn, [(u.email, u.role) for u in body.users], who)
            return {"added": added, "users": list_users(conn)}

    @app.post(
        "/v1/admin/users/{email}/signed-in",
        openapi_extra=spoken.route(
            spoken.Unspoken("The edge calls it after a person signs in. A person never calls it by hand.")
        ),
    )
    def user_signed_in(email: str, body: SignedInIn | None = None, who: str = Depends(operator)) -> dict:
        with app.state.pool.connection() as conn:
            first = signed_in(conn, email, body.first_name if body else None)
        if first:
            # Every sysadmin's Inbox tells of it (planner/informs.py), and no one else is told: the event names no
            # goal and no owner (owners.event_clause). Its id names the invite, so one sign-in is told once.
            events.emit(
                "user_first_sign_in",
                {"email": first["email"], "first_name": first["first_name"]},
                actor=who,
                event_id=stable_event_id("user_first_sign_in", first["email"], since=first["invited_at"]),
            )
        return {"email": email.lower()}

    @app.patch(
        "/v1/admin/users/{email}",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Changes a user's role to user, Muxxy dev or admin.",
                ("change a user's role", "make someone an admin", "set a person's role", "make someone a muxxy dev"),
                takes={
                    "email": spoken.Input.words(),
                    "role": spoken.Input.choice(
                        spoken.Choice(("user", "regular user"), "user"),
                        spoken.Choice(("muxxy dev", "developer"), "muxxy_dev"),
                        spoken.Choice(("admin", "sysadmin"), "admin"),
                    ),
                },
                at_once=True,
            )
        ),
    )
    async def change_role(email: str, body: RoleIn, who: str = Depends(operator)) -> dict:
        def change() -> tuple[dict, bool]:
            added = []
            try:
                with app.state.pool.connection() as conn, conn.transaction():
                    user, before = set_role(conn, email, body.role)
                    # They hold no role on Muxxy's own repo from here on. One made a sysadmin still does.
                    ended = user["role"] == "user" and before != "user"
                    if ended:
                        # One added back starts as New, whatever they held between.
                        added = trust.start_over(conn, user["email"], who, "Their role changed to user")
            except (UserError, NotFound) as err:
                raise refused(err) from err
            trust.forget()
            trust.tell(events, added)
            if before != user["role"]:
                changed = {"email": user["email"], "from": before, "to": user["role"]}
                events.emit("user_role_changed", changed, actor=who)
            return user, ended

        user, ended = await asyncio.to_thread(change)
        if ended:
            role_ended(user["email"], who)
        return user

    @app.delete(
        "/v1/admin/users/{email}",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Ends a person's access and their work on Muxxy.",
                ("remove a user", "end someone's access", "deprovision a user", "take away a person's access"),
                takes={"email": spoken.Input.words()},
                at_once=True,
            )
        ),
    )
    async def deprovision_user(email: str, who: str = Depends(operator)) -> dict:
        user = await asyncio.to_thread(end_account, email, who)
        role_ended(user["email"], who)
        return user

    def end_account(email: str, who: str) -> dict:
        try:
            with app.state.pool.connection() as conn, conn.transaction():
                user = deprovision(conn, email)
                added = trust.start_over(conn, user["email"], who, "Their access ended")
        except (UserError, NotFound) as err:
            raise refused(err) from err
        trust.forget()
        trust.tell(events, added)
        events.emit("user_deprovisioned", {"email": user["email"]}, actor=who)
        # Ending sign-in alone left their goals running and merging as them, with their keys and GitHub token
        # still stored. A failure here is logged with what to do and does not undo the deprovision.
        try:
            ended = end_work(user["email"], events, who)
            log.info(
                "%s was deprovisioned: %d of their goals paused, %d model keys removed, GitHub connection %s",
                user["email"], len(ended["paused"]), len(ended["keys"]), "removed" if ended["github"] else "not set",
            )  # fmt: skip
        except Exception as err:  # noqa: BLE001 - said in the log; the user still cannot sign in
            # Most often Secret Manager or the database failed under the ending.
            log.error(
                "%s was deprovisioned, and their goals, keys or GitHub connection could not all be ended: %s: %s. "
                "Pause their goals on the Goals page and remove their secrets (aiapi-*) in Secret Manager",
                user["email"], type(err).__name__, err, extra={"problem": "outside"},
            )  # fmt: skip
        return user


def active_among(conn: psycopg.Connection, emails: list[str]) -> list[str]:
    """Those of these emails that belong to an active user: one who has signed in and still may. A person invited who
    has not signed in is left out, and so is an email in another case than the user's own."""
    rows = conn.execute(
        "SELECT email FROM planner.console_user WHERE status = 'active' AND email = ANY(%s)", (emails,)
    ).fetchall()
    return [email for (email,) in rows]
