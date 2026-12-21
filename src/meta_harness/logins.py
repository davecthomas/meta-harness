"""Who a person is in text written to Muxxy's own repo: their GitHub login, never their email.

Muxxy's own repo is public, and a commit's message stays in it for good. A person signs in to the console with their
work email, and that email is how Muxxy's own records name them. So everything written to the repo passes here first:
the code host's adapter and the GitHub tracker give each request's body to `on_repo`, and the adapter each commit
message it writes. Each console user's email becomes their GitHub login, or UNNAMED for one who has connected no
GitHub account. Text for any other repo is left as it is.

The files a change holds are the repo's own work and pass as they are, reviewed like any change.
"""

import asyncio
import re
from collections.abc import Mapping
from typing import Any

from meta_harness import db
from meta_harness.work import Work

# A person who has no login to name them by.
UNNAMED = "a Muxxy user"
# An email in a text, one in a link included, where its "@" is escaped.
EMAIL = re.compile(r"[\w.+-]+(?:@|%40)[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", re.I)
NOREPLY = "users.noreply.github.com"
WORK = Work.for_deployment("naming people on Muxxy's own repo")


def of(emails: set[str]) -> dict[str, str]:
    """The name each console user among these emails has on Muxxy's own repo, by email in lower case. An email that is
    no console user's is left out: it is part of what the text is about."""
    if not emails:
        return {}
    with db.session(WORK, autocommit=True) as conn:
        rows = conn.execute(
            "SELECT lower(u.email), max(c.login) FROM planner.console_user u "
            "LEFT JOIN planner.github_connection c ON lower(c.identity) = lower(u.email) "
            "WHERE lower(u.email) = ANY(%s) GROUP BY 1",
            (sorted(emails),),
        ).fetchall()
    return {email: login or UNNAMED for email, login in rows}


def _emails(value: Any) -> set[str]:
    """Every email in a request's body, in lower case."""
    if isinstance(value, str):
        return {found.lower().replace("%40", "@") for found in EMAIL.findall(value)}
    if isinstance(value, Mapping):
        return {email for item in value.values() for email in _emails(item)}
    if isinstance(value, list | tuple):
        return {email for item in value for email in _emails(item)}
    return set()


def _renamed(value: Any, names: dict[str, str]) -> Any:
    if isinstance(value, str):
        return EMAIL.sub(lambda m: names.get(m[0].lower().replace("%40", "@"), m[0]), value)
    if isinstance(value, Mapping):
        return {key: _renamed(item, names) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_renamed(item, names) for item in value]
    return value


async def on_repo(repo: str, value: Any) -> Any:
    """What is written to the repo, a text or a request's body, with each console user's email as their GitHub login
    when the repo is Muxxy's own. Reads the database only for a text there that holds an email. A read that fails
    raises, so nothing is written with an email it could not look up."""
    from meta_harness.planner import muxxy_devs

    if not value or not muxxy_devs.on_muxxy([repo]) or not (found := _emails(value)):
        return value
    names = await asyncio.to_thread(of, found)
    return _renamed(value, names) if names else value


def noreply(login: str, user_id: int | None) -> str:
    """The address GitHub credits to the account and shows no one's email in. One without the account's id, from a
    connection made before Muxxy kept it, credits only an account GitHub still knows by the short form."""
    return f"{user_id}+{login}@{NOREPLY}" if user_id else f"{login}@{NOREPLY}"
