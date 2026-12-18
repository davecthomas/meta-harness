"""Who may steer the agents that change Muxxy's own code.

Muxxy merges and deploys changes to its own repo by itself at Assertive and YOLO, and that code runs with Muxxy's
keys. So a goal on Muxxy's own repo is a Muxxy dev's:

- Only a Muxxy dev, or an admin, names Muxxy's own repo for a goal (`may_name`). The check of the repos a goal
  may name is the one place every goal's repos pass (planner/service.py goal_repos), at its start and at each
  change.
- Such a goal reads every issue no Muxxy dev wrote as an outsider's (`outsider`): the issue waits for a person to
  read it, including its raw text, and press Run as written, as an outsider's GitHub issue does on any repo. Every
  place that asks whether an issue is an outsider's asks here.

A sysadmin marks who is a Muxxy dev on the Users page (planner/users.py). Who wrote an issue is its author as its
tracker says: a Jira issue's reporter by email, and a GitHub issue's author by the GitHub login a Muxxy dev
connected. Muxxy's own tracker's issues are written by its goals' plans and their owners. An issue whose writer the
tracker does not name is an outsider's.
"""

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from meta_harness import db
from meta_harness.health import settings as health_settings
from meta_harness.planner import users
from meta_harness.planner.tracker import Issue, outside_author
from meta_harness.trackers import own

# What a goal on Muxxy's own repo says of an issue it holds for a person to read.
NOT_A_DEV = (
    "written by {who}, who is not a Muxxy dev. A Muxxy dev reads the issue, including its raw text, then presses "
    "Run as written"
)
# Why a person who is not a Muxxy dev cannot name Muxxy's own repo for a goal.
NOT_YOURS = (
    "Only a Muxxy dev can start or change a goal that works on {repo}, Muxxy's own repo. A sysadmin can make you "
    "one on the Users page"
)


@dataclass(frozen=True)
class Devs:
    """The Muxxy devs and admins who may still sign in: their emails, and the GitHub logins they connected."""

    emails: frozenset[str] = frozenset()
    logins: frozenset[str] = frozenset()


def own_repo() -> str:
    """Muxxy's own repo, as owner/name in lower case: the one the deployment runs from. "" when it cannot say."""
    return health_settings.origin().lower()


def on_muxxy(repos: Iterable[str]) -> bool:
    """Whether Muxxy's own repo is among these."""
    own_one = own_repo()
    return bool(own_one) and any(name.lower() == own_one for name in repos)


def works_on_muxxy(goal: dict[str, Any]) -> bool:
    """Whether the goal works on Muxxy's own repo."""
    return on_muxxy(goal.get("repos") or [])


def devs() -> Devs:
    """Every Muxxy dev and admin who may still sign in. Reads the database."""
    with db.session(autocommit=True) as conn:
        emails = {
            str(row[0]).lower()
            for row in conn.execute(
                "SELECT email FROM planner.console_user WHERE status <> 'deprovisioned' AND (role = 'admin' OR muxxy_dev)"
            ).fetchall()
        }
        logins = {
            str(row[0]).lower()
            for row in conn.execute(
                "SELECT login FROM planner.github_connection WHERE login IS NOT NULL AND lower(identity) = ANY(%s)",
                (sorted(emails),),
            ).fetchall()
        }
    return Devs(frozenset(emails), frozenset(logins))


def wrote(issue: Issue, found: Devs) -> bool:
    """Whether a Muxxy dev wrote the issue, as its tracker names its author."""
    scheme = issue.ref.partition(":")[0]
    if scheme == own.SCHEME:
        return True
    if scheme == "jira":
        return bool(issue.author_email) and issue.author_email.lower() in found.emails
    if scheme == "github":
        return bool(issue.author) and issue.author.lower() in found.logins
    return False


async def outsider(issue: Issue, goal: dict[str, Any], found: Devs | None = None) -> bool:
    """Whether a person reads the issue before its words become an agent's: on a goal that works on Muxxy's own
    repo, one no Muxxy dev wrote; on any other, one opened by someone with no write access to its repo
    (tracker.outside_author). found: the Muxxy devs, read once for many issues; read here when not given."""
    if not works_on_muxxy(goal):
        return outside_author(issue)
    return not wrote(issue, found if found is not None else await asyncio.to_thread(devs))


def why_held(issue: Issue) -> str:
    """What a goal on Muxxy's own repo says of an issue no Muxxy dev wrote."""
    return NOT_A_DEV.format(who=issue.author_email or issue.author or "someone")


def may_name(repos: Iterable[str], who: str) -> bool:
    """Whether the person may name these repos for a goal: any but Muxxy's own, which only a Muxxy dev or an admin
    names. Reads the database when Muxxy's own repo is among them."""
    if not on_muxxy(repos):
        return True
    with db.session(autocommit=True) as conn:
        return users.is_muxxy_dev(conn, who)
