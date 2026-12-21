"""Who a person is in text written to Muxxy's own repo: their GitHub login, never their email.

Muxxy's own repo is public, and a commit's message stays in it for good. A person signs in to the console with their
work email, and that email is how Muxxy's own records name them. So everything written to the repo passes here first:
the code host's adapter and the GitHub tracker give each request's body to `on_repo`, and the adapter each commit
message it writes. Each console user's email becomes their GitHub login, or UNNAMED for one who has connected no
GitHub account. Text for any other repo is left as it is.

The console's users are read from the store and each one's own email is looked for, in any case and with its "@"
written as "%40" too, whatever stands around it. An email of no console user is part of what the text is about, and
stays. The files a change holds are the repo's own work and pass as they are, reviewed like any change.
"""

import asyncio
import html
import re
from collections.abc import Iterable, Mapping
from typing import Any, LiteralString
from urllib.parse import quote

from meta_harness import db
from meta_harness.work import Work

# A person who has no login to name them by.
UNNAMED = "a Muxxy user"
# The sign in an email, one in a link included, where it is escaped.
AT = re.compile("@|%40")
# A letter or a digit straight before an email makes it the end of a longer one, which is another person's. These end
# in one too and are no part of an email: an escaped character (\n, \x0a, %3A) and a terminal's color.
LONGER = re.compile("[a-z0-9]")
ESCAPED = re.compile(r"(?:\\[abfnrtv0]|\\x[0-9a-f]{2}|\\u[0-9a-f]{4}|%[0-9a-f]{2}|\[[0-9;]+m)\Z")
# The longest of those, and room for a color with several parts.
ESCAPE_CHARS = 16
NOREPLY = "users.noreply.github.com"
WORK = Work.for_deployment("naming people on Muxxy's own repo")

# The name each email has on Muxxy's own repo, by its domain, then by the part before its "@", in lower case.
Names = dict[str, dict[str, str]]


def _everyone() -> Names:
    """Every console user's name on Muxxy's own repo: one whose account has ended is named there too."""
    with db.session(WORK, autocommit=True) as conn:
        rows = conn.execute(
            "SELECT lower(u.email), max(c.login) FROM planner.console_user u "
            "LEFT JOIN planner.github_connection c ON lower(c.identity) = lower(u.email) GROUP BY 1"
        ).fetchall()
    return by_domain((str(email), str(login or UNNAMED)) for email, login in rows)


def by_domain(people: Iterable[tuple[str, str]]) -> Names:
    """Each (email, name), arranged for `named`. The part before the "@" is there in each way a text may write it: as
    it is, and with the characters a link or a page escapes, such as the "+" or the "'" in one."""
    found: Names = {}
    for email, name in people:
        local, _, domain = email.lower().rpartition("@")
        if not local or not domain:
            continue
        page = html.escape(local)
        for form in (quote(local, safe=""), quote(local, safe="'"), page, page.replace("&#x27;", "&#39;"), local):
            found.setdefault(domain, {})[form.lower()] = name
    return found


def named(text: str, people: Names) -> str:
    """The text with each of these people's emails as their name. Of two that fit at one place, the longer is the one
    written there, and one that only ends a longer email is left alone. Each "@" is looked at once, so the time grows
    with the text and no faster."""
    low = text.lower()
    if len(low) != len(text):
        # A few letters have a longer lower case. Kept as they are, each place in one is the same place in the other.
        low = "".join(lowered if len(lowered := char.lower()) == 1 else char for char in text)
    domains = sorted((domain for domain in people if domain in low), key=len, reverse=True)
    lengths = {domain: sorted({len(local) for local in people[domain]}, reverse=True) for domain in domains}
    parts: list[str] = []
    done = 0
    for at in AT.finditer(low) if domains else ():
        domain = next((one for one in domains if low.startswith(one, at.end())), None)
        if domain is None:
            continue
        for length in lengths[domain]:
            start = at.start() - length
            name = people[domain].get(low[start : at.start()]) if start >= done else None
            if name is not None and _whole(low, start, done):
                parts += (text[done:start], name)
                done = at.end() + len(domain)
                break
    return "".join((*parts, text[done:]))


def _whole(low: str, start: int, done: int) -> bool:
    """Whether an email that starts here is a whole one, and not the end of a longer one. done: where the last one that
    was replaced ended."""
    if start == done or not LONGER.match(low[start - 1]):
        return True
    return ESCAPED.search(low[max(done, start - ESCAPE_CHARS) : start]) is not None


def _holds_one(value: Any) -> bool:
    """Whether a text in a request's body may hold an email."""
    if isinstance(value, str):
        return AT.search(value) is not None
    if isinstance(value, Mapping):
        return any(_holds_one(item) for item in value.values())
    return isinstance(value, list | tuple) and any(_holds_one(item) for item in value)


def _renamed(value: Any, people: Names) -> Any:
    if isinstance(value, str):
        return named(value, people)
    if isinstance(value, Mapping):
        return {key: _renamed(item, people) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_renamed(item, people) for item in value]
    return value


async def on_repo(repo: str, value: Any) -> Any:
    """What is written to the repo, a text or a request's body, with each console user's email as their GitHub login
    when the repo is Muxxy's own. Reads the database only for a text there that may hold an email. A read that fails
    raises, so nothing is written with an email it could not look up."""
    from meta_harness.planner import muxxy_devs

    if not value or not muxxy_devs.on_muxxy([repo]) or not _holds_one(value):
        return value
    return _renamed(value, await asyncio.to_thread(_everyone))


def people(login: str, number: int | None, conn: Any = None) -> list[str]:
    """The console users this GitHub account is, by email in lower case: the ones whose connection holds its number.
    An account keeps its number when it is renamed, and its old login may be another's by then, so a login names
    someone only while their connection has no number yet (planner/github_api.py keep_account stores it). A connection
    that stopped working still says whose account it is. conn: the deployment's own connection, else one is opened."""
    rows = _read(
        "SELECT DISTINCT lower(u.email) FROM planner.console_user u "
        "JOIN planner.github_connection c ON lower(c.identity) = lower(u.email) "
        "WHERE c.user_id = %s OR (c.user_id IS NULL AND lower(c.login) = lower(%s)) ORDER BY 1",
        (number, login),
        conn,
    )
    return [str(email) for (email,) in rows]


def taken(login: str, conn: Any = None) -> bool:
    """Whether a console user connected a GitHub account that had this login then. conn: as `people` takes it."""
    query = "SELECT 1 FROM planner.github_connection WHERE lower(login) = lower(%s) LIMIT 1"
    return bool(_read(query, (login,), conn))


def _read(query: LiteralString, params: tuple[Any, ...], conn: Any) -> list[Any]:
    if conn is not None:
        return conn.execute(query, params).fetchall()
    with db.session(WORK, autocommit=True) as mine:
        return mine.execute(query, params).fetchall()


def noreply(login: str, user_id: int | None) -> str:
    """The address GitHub credits to the account and shows no one's email in. One without the account's id, from a
    connection made before Muxxy kept it, credits only an account GitHub still knows by the short form."""
    return f"{user_id}+{login}@{NOREPLY}" if user_id else f"{login}@{NOREPLY}"
