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
# Why a person who is not a Muxxy dev cannot run or pick an issue on a goal on Muxxy's own repo.
NOT_YOURS_TO_RUN = (
    "Only a Muxxy dev can run or add an issue on a goal that works on {repo}, Muxxy's own repo. A sysadmin can "
    "make you one on the Users page"
)
# Why a person who is not a Muxxy dev cannot name Muxxy's own repo for a goal.
NOT_YOURS = (
    "Only a Muxxy dev can start or change a goal that works on {repo}, Muxxy's own repo. A sysadmin can make you "
    "one on the Users page"
)


@dataclass(frozen=True)
class Devs:
    """The Muxxy devs and admins who may still sign in: their emails, and the GitHub logins they connected. filed:
    the issues Muxxy filed for work on its own repo (planner.filing), such as System health's and the parts of a
    Muxxy dev's issue it split: their words came from text that already passed this rule, or from Muxxy itself."""

    emails: frozenset[str] = frozenset()
    logins: frozenset[str] = frozenset()
    filed: frozenset[str] = frozenset()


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
                "SELECT login FROM planner.github_connection WHERE login IS NOT NULL AND state = 'connected' "
                "AND lower(identity) = ANY(%s)",
                (sorted(emails),),
            ).fetchall()
        }
        filed = {
            str(row[0])
            for row in conn.execute(
                "SELECT ref FROM planner.filing WHERE ref IS NOT NULL AND lower(repo) = %s", (own_repo(),)
            ).fetchall()
        }
    return Devs(frozenset(emails), frozenset(logins), frozenset(filed))


def wrote(issue: Issue, found: Devs) -> bool:
    """Whether a Muxxy dev wrote the issue, as its tracker names its author."""
    scheme = issue.ref.partition(":")[0]
    if scheme == own.SCHEME or issue.ref in found.filed:
        return True
    if scheme == "jira":
        return bool(issue.author_email) and issue.author_email.lower() in found.emails
    if scheme == "github":
        return bool(issue.author) and issue.author.lower() in found.logins
    return False


# Who changed each Jira issue's words (JiraTracker.editors), by the issue and the time it was last updated: an
# issue's history changes only when the issue does, and a sweep asks of each issue every pass.
_edited: dict[tuple[str, str], tuple[str, ...]] = {}
EDITED_KEPT_MOST = 2000


async def _editors(issue: Issue, source: Any) -> tuple[str, ...] | None:
    """Who other than Muxxy changed the issue's words, as its tracker's history names them; None when the tracker
    keeps no such history (GitHub, where only the repo's collaborators may edit another's issue) or could not be
    read, which counts as no Muxxy dev's: the next pass asks again."""
    ask = getattr(source, "editors", None) if issue.ref.startswith("jira:") else None
    if ask is None:
        return ()
    key = (issue.ref, issue.updated_at)
    if key not in _edited:
        try:
            found = tuple(await ask(issue.ref))
        except Exception:  # noqa: BLE001 - an unread history is no Muxxy dev's, until the next pass reads it
            return None
        if len(_edited) >= EDITED_KEPT_MOST:
            _edited.clear()
        _edited[key] = found
    return _edited[key]


async def outsider(issue: Issue, goal: dict[str, Any], found: Devs | None = None, source: Any | None = None) -> bool:
    """Whether a person reads the issue before its words become an agent's: on a goal that works on Muxxy's own
    repo, one no Muxxy dev wrote, or whose words someone other than a Muxxy dev changed since (a Jira issue's
    history, read from source, the goal's tracker); on any other goal, one opened by someone with no write access
    to its repo (tracker.outside_author). found: the Muxxy devs, read once for many issues; read here when not
    given."""
    if not works_on_muxxy(goal):
        return outside_author(issue)
    found = found if found is not None else await asyncio.to_thread(devs)
    if not wrote(issue, found):
        return True
    editors = await _editors(issue, source) if source is not None else ()
    return editors is None or any(email.lower() not in found.emails for email in editors)


def why_held(issue: Issue) -> str:
    """What a goal on Muxxy's own repo says of an issue no Muxxy dev wrote."""
    return NOT_A_DEV.format(who=issue.author_email or issue.author or "someone")


def may_hold(conn: Any, owner: str, repos: Iterable[str]) -> bool:
    """Whether a goal with this owner may work in these repos: any but Muxxy's own, which only a goal owned by a
    Muxxy dev, an admin or Muxxy itself (owners.SYSTEM) works in. The goals' store asks it of every goal it saves
    with repos (store.create, store.update), so no way a goal's repos change, a model's pick or a label watch's
    included, gives a goal no Muxxy dev owns Muxxy's own repo. conn: the store's connection."""
    from meta_harness import owners

    return not on_muxxy(repos) or owners.is_system(owner) or users.is_muxxy_dev(conn, owner)


def check_reader(conn: Any, goal_id: str) -> None:
    """Refuses a person who is no Muxxy dev pressing Run as written, or picking an issue by hand, on a goal on
    Muxxy's own repo. Either says a person read the issue (sweep.py), and on Muxxy's own repo only a Muxxy dev's
    reading counts. The goals' store asks it at both (store.run_anyway, store.add_refs). Work no person asked for
    is the deployment's own. conn: the store's connection.

    Raises:
        auth.NotAllowed: The person is no Muxxy dev, and the goal works on Muxxy's own repo.
    """
    from meta_harness import auth, owners

    who = owners.asking()
    if who is None:
        return
    row = conn.execute("SELECT repos FROM planner.goal WHERE id = %s", (goal_id,)).fetchone()
    if row is not None and on_muxxy(row[0] or []) and not users.is_muxxy_dev(conn, who):
        raise auth.NotAllowed(NOT_YOURS_TO_RUN.format(repo=own_repo()))


def may_name(repos: Iterable[str], who: str) -> bool:
    """Whether the person may name these repos for a goal: any but Muxxy's own, which only a Muxxy dev or an admin
    names. Reads the database when Muxxy's own repo is among them."""
    if not on_muxxy(repos):
        return True
    with db.session(autocommit=True) as conn:
        return users.is_muxxy_dev(conn, who)
