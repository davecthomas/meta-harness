"""The words of the email an admin sends a new user, which the sysadmin edits in the console.

    GET    /v1/admin/invite-email    the subject and the body, and whether they are the ones Muxxy ships with
    PUT    /v1/admin/invite-email    save a subject and a body
    DELETE /v1/admin/invite-email    go back to the ones Muxxy ships with

The text was written into the console, so a change to a sentence of it needed a pull request. The sysadmin
now writes the subject and the body, the body in Markdown. The console draws the email around them: the logo,
the Muxxy name and the sign-in button are not part of the text and do not change here.

Names in braces are filled in for each invite: {inviter}, the address of who sent it; {inviter-firstname},
their first name, as Google gave it when they signed in; {email}, the invited person's address; {link}, where
they sign in. {button}, on a line of its own, is where the Sign in button goes: with none, it follows the text.
Any other name in braces is refused at save, so a typing slip does not reach a new user as "{invitor}".
"""

from meta_harness import errors
import re
from collections.abc import Callable
from typing import Any

import psycopg
from fastapi import Depends, FastAPI

from meta_harness import spoken
from psycopg.rows import dict_row
from pydantic import BaseModel, Field


PLACEHOLDERS = ("inviter", "inviter-firstname", "email", "link", "button")
NAMED = re.compile(r"\{([^{}\s]*)\}")
SUBJECT = "You are invited to Muxxy"
BODY = """## {inviter} invited you to Muxxy

You state a goal. Muxxy plans the work, writes the code, and reviews and fixes it until it can merge.

**After you sign in, open Settings:**

1. **Connect GitHub.** Your goals then work in the repos you can push to, as you.
2. **Add a model key.** Your keys pay for the model calls made for your work.
3. **Press New goal.** Say what you want built or fixed.

{button}

Happy building!
-{inviter-firstname}
"""


class InviteEmailIn(BaseModel):
    subject: str = Field(min_length=1, max_length=150)
    body: str = Field(min_length=1, max_length=4000)


def check(subject: str, body: str) -> list[str]:
    """Why these cannot be the invite email; empty when they can."""
    reasons = []
    if "\n" in subject.strip() or "\r" in subject.strip():
        reasons.append("the subject is one line: take the line break out")
    if not subject.strip():
        reasons.append("the subject is empty: write a few words, such as the one Muxxy ships with")
    if not body.strip():
        reasons.append("the body is empty: write the email, or go back to the one Muxxy ships with")
    unknown = sorted({name for name in NAMED.findall(f"{subject}\n{body}") if name not in PLACEHOLDERS})
    if unknown:
        allowed = ", ".join("{" + name + "}" for name in PLACEHOLDERS)
        named = ", ".join("{" + name + "}" for name in unknown)
        reasons.append(f"{named} is not a name Muxxy fills in. Use {allowed}, or take the braces out")
    return reasons


def current(conn: psycopg.Connection) -> dict[str, Any]:
    """The invite email's subject and body: the sysadmin's when they saved one, else the ones Muxxy ships with."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT subject, body, saved_by, saved_at FROM planner.invite_email")
        row = cur.fetchone()
    shipped = {"subject": SUBJECT, "body": BODY}
    if row is None:
        return {**shipped, "shipped": True, "saved_by": None, "saved_at": None, "placeholders": list(PLACEHOLDERS)}
    return {
        "subject": row["subject"],
        "body": row["body"],
        "shipped": False,
        "saved_by": row["saved_by"],
        "saved_at": row["saved_at"].isoformat(),
        "placeholders": list(PLACEHOLDERS),
    }


def register(app: FastAPI, operator: Callable[..., Any], events: Any) -> None:
    """Adds the routes. Every user reads the invite email, and only a sysadmin changes it (access_levels.INVITES)."""

    @app.get(
        "/v1/admin/invite-email",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Says the subject and body of the email Muxxy sends to a new user.",
                (
                    "what does the invite email say",
                    "show the invite email",
                    "read me the invitation email",
                ),
            )
        ),
    )
    def read(who: str = Depends(operator)) -> dict:
        """The invite email's subject and body, and the names Muxxy fills in."""
        with app.state.pool.connection() as conn:
            return current(conn)

    @app.put(
        "/v1/admin/invite-email",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "The subject and body are long text with names Muxxy fills in, so a sysadmin edits them on the Invite email page in the admin area."
            )
        ),
    )
    def save(body: InviteEmailIn, who: str = Depends(operator)) -> dict:
        """Save the invite email's subject and body. The next invite sent uses them."""
        reasons = check(body.subject, body.body)
        if reasons:
            raise errors.YoursToFix(". ".join(reasons))
        with app.state.pool.connection() as conn:
            conn.execute(
                "INSERT INTO planner.invite_email (subject, body, saved_by) VALUES (%s, %s, %s) "
                "ON CONFLICT (one) DO UPDATE SET subject = EXCLUDED.subject, body = EXCLUDED.body, "
                "saved_by = EXCLUDED.saved_by, saved_at = now()",
                (body.subject.strip(), body.body.strip() + "\n", who),
            )
            saved = current(conn)
        events.emit("invite_email_changed", {"subject": saved["subject"], "shipped": False}, actor=who)
        return saved

    @app.delete(
        "/v1/admin/invite-email",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Goes back to the invite email Muxxy ships with.",
                (
                    "reset the invite email",
                    "use the default invite email",
                    "go back to the standard invitation",
                ),
            )
        ),
    )
    def reset(who: str = Depends(operator)) -> dict:
        """Go back to the invite email Muxxy ships with. With none saved, nothing changes."""
        with app.state.pool.connection() as conn:
            gone = conn.execute("DELETE FROM planner.invite_email")
            now = current(conn)
        if gone.rowcount:
            events.emit("invite_email_changed", {"subject": now["subject"], "shipped": True}, actor=who)
        return now
