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

`authors` says more than whether some Muxxy dev wrote an issue: it names everyone who wrote it or changed its words,
since whoever did steered the change that came of it (change_authors.py). A tracker names Muxxy as the writer of what
Muxxy filed or edited for a person, so Muxxy keeps those names itself, in `planner.issue_authors`: as it files an
issue (issue_builder.write), as it writes a section a person accepted into one, and each time it asks whose an issue
is. A name once kept stays: the words an author took out again may be in the change already.
"""

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from meta_harness import db, environment, errors
from meta_harness.health import settings as health_settings
from meta_harness.planner import users
from meta_harness.planner.tracker import Issue, outside_author
from meta_harness.trackers import own
from meta_harness.work import Work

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


# An author no tracker names, such as a Jira reporter whose profile hides their email, or the authors of an issue Muxxy
# filed and kept none for. Nobody trusts one.
UNNAMED = "someone"
# How an author is named who is known by a GitHub login alone, since no console user connected it.
ON_GITHUB = "github:"
KEEPS = Work.for_deployment("who wrote an issue")


class Unread(errors.OutsideError):
    """Who changed an issue's words could not be read, so its authors are not known."""


@dataclass(frozen=True)
class Devs:
    """The Muxxy devs and admins who may still sign in: their emails, and the GitHub logins they connected. filed:
    the issues Muxxy filed for work on its own repo (planner.filing), such as System health's and the parts of a
    Muxxy dev's issue it split: their words came from text that already passed this rule, or from Muxxy itself.
    sysadmins: the admins among the emails."""

    emails: frozenset[str] = frozenset()
    logins: frozenset[str] = frozenset()
    filed: frozenset[str] = frozenset()
    sysadmins: frozenset[str] = frozenset()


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


def is_own(repo: str) -> bool:
    """Whether a merge to this repo is one to Muxxy's own. When the deployment cannot say which repo it runs from,
    every repo may be it once there is a Muxxy dev, so a dev's change is held rather than let through."""
    own_one = own_repo()
    return repo.strip().lower() == own_one if own_one else any_dev()


def holds_changes() -> bool:
    """Whether a change can wait for a person here: the deployment knows which repo is Muxxy's own, or it has a Muxxy
    dev. A deployment with neither never reads an approval."""
    return bool(own_repo()) or any_dev()


def any_dev() -> bool:
    """Whether anyone is a Muxxy dev."""
    with db.session(KEEPS, autocommit=True) as conn:
        return (
            conn.execute(
                "SELECT 1 FROM planner.console_user WHERE muxxy_dev AND role <> 'admin' "
                "AND status <> 'deprovisioned' LIMIT 1"
            ).fetchone()
            is not None
        )


def sysadmins(conn: Any) -> frozenset[str]:
    """Every sysadmin who may still sign in, by email: an admin by their record whom MH_SYSADMINS names, when the
    deployment sets it, as the edge tells one (edge/app.py)."""
    named = {name.strip().lower() for name in environment.MH_SYSADMINS().split(",") if name.strip()}
    rows = conn.execute(
        "SELECT lower(email) FROM planner.console_user WHERE role = 'admin' AND status <> 'deprovisioned'"
    ).fetchall()
    return frozenset(str(row[0]) for row in rows if not named or str(row[0]) in named)


def devs() -> Devs:
    """Every Muxxy dev and admin who may still sign in. Reads the database."""
    with db.session(autocommit=True) as conn:
        emails = {
            str(row[0]).lower()
            for row in conn.execute(
                "SELECT email FROM planner.console_user WHERE status <> 'deprovisioned' AND (role = 'admin' OR muxxy_dev)"
            ).fetchall()
        }
        admins = sysadmins(conn)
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
    return Devs(frozenset(emails), frozenset(logins), frozenset(filed), admins)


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


def kept(ref: str) -> tuple[str, ...] | None:
    """The authors Muxxy kept for the issue at REF, by name; None when it never kept any."""
    with db.session(KEEPS, autocommit=True) as conn:
        row = conn.execute("SELECT authors FROM planner.issue_authors WHERE ref = %s", (ref,)).fetchone()
    return tuple(row[0]) if row else None


def keep(ref: str, names: Iterable[str]) -> None:
    """Keeps these authors for the issue at REF beside the ones it has. With no name it keeps that nobody but Muxxy
    or a sysadmin wrote it, for an issue it has none for."""
    said = sorted({name.strip().lower() for name in names if name.strip()})
    with db.session(KEEPS, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.issue_authors AS now (ref, authors) VALUES (%s, %s) ON CONFLICT (ref) DO UPDATE SET "
            "authors = ARRAY(SELECT DISTINCT unnest(now.authors || EXCLUDED.authors) ORDER BY 1), kept_at = now() "
            "WHERE NOT now.authors @> EXCLUDED.authors",
            (ref, said),
        )


def people(names: Iterable[str]) -> tuple[str, ...]:
    """Who among these a person is, with sysadmins left out: a name Muxxy's own services and API keys work under is
    nobody's. For the name a write carries, such as who accepted the words it adds."""
    asked = sorted({name.strip().lower() for name in names if "@" in name})
    if not asked:
        return ()
    with db.session(KEEPS, autocommit=True) as conn:
        admins = sysadmins(conn)
    return tuple(name for name in asked if name not in admins)


def _writer(issue: Issue) -> str:
    """Who the issue's tracker says wrote it: their email, or for GitHub the console user who connected their login,
    else that login. UNNAMED when the tracker does not say."""
    if issue.author_email:
        return issue.author_email.lower()
    if not issue.ref.startswith("github:") or not issue.author:
        return UNNAMED
    with db.session(KEEPS, autocommit=True) as conn:
        row = conn.execute(
            "SELECT lower(identity) FROM planner.github_connection WHERE lower(login) = lower(%s) "
            "AND state = 'connected'",
            (issue.author,),
        ).fetchone()
    return str(row[0]) if row else f"{ON_GITHUB}{issue.author.lower()}"


async def authors(issue: Issue, source: Any | None, found: Devs | None = None) -> tuple[str, ...]:
    """Who wrote the issue and everyone who changed its words, sysadmins left out: console users by email, anyone
    else as their tracker names them, and UNNAMED for one nobody names. Empty when only Muxxy and sysadmins did.

    source: the goal's tracker, whose history names who changed a Jira issue's words. On GitHub only the repo's
    collaborators may change another person's issue. found: as `outsider` takes it.

    Raises:
        Unread: The history could not be read.
    """
    found = found if found is not None else await asyncio.to_thread(devs)
    before = await asyncio.to_thread(kept, issue.ref)
    if issue.ref.partition(":")[0] == own.SCHEME:
        # Only its goal's plan and its goal's owner write in Muxxy's own tracker, and a goal's owner is an author of
        # each of its changes anyway (change_authors.py).
        names = set(before or ())
    elif issue.ref in found.filed:
        # The tracker names Muxxy as its writer, so only what Muxxy kept says whose words it holds.
        names = set(before) if before is not None else {UNNAMED}
    else:
        names = {*(before or ()), await asyncio.to_thread(_writer, issue)}
    editors = await _editors(issue, source) if source is not None else ()
    if editors is None:
        raise Unread(f"who changed {issue.ref} could not be read from its tracker. Try again once the tracker answers")
    names |= {email.lower() or UNNAMED for email in editors}
    return tuple(sorted(names - found.sysadmins))


def of_draft(goal_id: str, split_from: str = "") -> tuple[str, ...]:
    """Whose words an issue Muxxy files holds. For a part of an issue it splits (split_from), that issue's authors.
    Else the authors of every issue the goal holds, since a plan or a follow-up is written from them all. Either way
    the goal's owner too, unless they are a sysadmin. Nobody for an issue of no goal, which Muxxy wrote by itself.
    UNNAMED stands for an issue Muxxy kept no author for, on a goal that works on Muxxy's own repo."""
    if not goal_id and not split_from:
        return ()
    from meta_harness import owners

    with db.session(KEEPS, autocommit=True) as conn:
        goal = conn.execute(
            "SELECT owner, created_by, audience, repos FROM planner.goal WHERE id = %s", (goal_id,)
        ).fetchone()
        refs = (
            [split_from]
            if split_from
            else [
                row[0]
                for row in conn.execute(
                    "SELECT ref FROM planner.issue_link WHERE goal_id = %s AND NOT dropped", (goal_id,)
                ).fetchall()
            ]
        )
        held = dict(
            conn.execute("SELECT ref, authors FROM planner.issue_authors WHERE ref = ANY(%s)", (refs,)).fetchall()
        )
    row = {"owner": goal[0], "created_by": goal[1], "audience": goal[2]} if goal else {}
    owner = "" if not row or owners.for_sysadmin(row) else owners.owner_of(row)
    names = {name for found in held.values() for name in found}
    if any(ref not in held for ref in refs) and on_muxxy((goal[3] if goal else None) or [own_repo()]):
        names.add(UNNAMED)
    return tuple(sorted({*names, *people([owner])}))


async def outsider(issue: Issue, goal: dict[str, Any], found: Devs | None = None, source: Any | None = None) -> bool:
    """Whether a person reads the issue before its words become an agent's: on a goal that works on Muxxy's own
    repo, one no Muxxy dev wrote, or whose words someone other than a Muxxy dev changed since (a Jira issue's
    history, read from source, the goal's tracker); on any other goal, one opened by someone with no write access
    to its repo (tracker.outside_author). found: the Muxxy devs, read once for many issues; read here when not
    given."""
    if not works_on_muxxy(goal):
        return outside_author(issue)
    found = found if found is not None else await asyncio.to_thread(devs)
    try:
        # Kept each time the issue is looked at, so a name stays though its words are changed again, and so what Muxxy
        # files from the goal's issues says whose words it holds (of_draft).
        await asyncio.to_thread(keep, issue.ref, await authors(issue, source, found))
    except Unread:
        return True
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
