"""Who may steer the agents that change Muxxy's own code.

Muxxy merges and deploys changes to its own repo by itself at Assertive and YOLO, and that code runs with Muxxy's
keys. So a goal on Muxxy's own repo is a Muxxy dev's:

- Only a Muxxy dev, or an admin, names Muxxy's own repo for a goal (`may_name`). The check of the repos a goal
  may name is the one place every goal's repos pass (planner/service.py goal_repos), at its start and at each
  change.
- Such a goal reads every issue no Muxxy dev wrote as an outsider's (`outsider`): the issue waits for a person to
  read it, including its raw text, and press Run as written, as an outsider's GitHub issue does on any repo. Every
  place that asks whether an issue is an outsider's asks here.
- A Muxxy dev's goal there names no other repo (`why_not_together`), since it works there as the GitHub App and
  elsewhere as the dev (acting.of). A sysadmin's uses their own connection on every repo, so it may name any.
- What a person did there ends when they stop being one (former_devs.py), and nothing of theirs is pushed or merged
  (`may_hold`, run_service/repo_holder.py).

A sysadmin marks who is a Muxxy dev on the Users page (planner/users.py). Who wrote an issue is its author as its
tracker says: a Jira issue's reporter by email, and a GitHub issue's author by the GitHub login a Muxxy dev
connected. Muxxy's own tracker's issues are written by its goals' plans and their owners. An issue whose writer the
tracker does not name is an outsider's.

`authors` says more than whether some Muxxy dev wrote an issue: it names everyone who wrote it or changed its words,
since whoever did steered the change that came of it (change_authors.py). A tracker names Muxxy as the writer of what
Muxxy filed or edited for a person, so Muxxy keeps those names itself, in `planner.issue_authors`: as it files an
issue (issue_builder.write), as it writes a section a person accepted into one, and each time it asks whose an issue
is. A name once kept stays: the words an author took out again may be in the change already.

An issue Muxxy files is written from the issues its goal holds, so its authors are theirs. One Muxxy never read, such
as an issue closed before it kept authors, is read as the new issue is filed. One its tracker did not answer for is
kept as still to be read, and each later look at the new issue, a merge's included, reads it again.
"""

import asyncio
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from meta_harness import access_levels, db, environment, errors
from meta_harness.health import settings as health_settings
from meta_harness.planner import users
from meta_harness.planner.tracker import Issue, outside_author
from meta_harness.trackers import own
from meta_harness.trackers.base import READS_AT_ONCE, TrackerError, scheme_of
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
# Why a Muxxy dev's goal cannot add these repos (`adding`): the goal works on Muxxy's own repo already, or it does not
# and Muxxy's own is one of them. Each names only what is being added, never a repo the goal works on.
WORKS_ON_OURS = "This goal works on Muxxy's own repo, so it works on no other repo. Start another goal for {adding}"
ONE_REPO = "A goal that works on {repo}, Muxxy's own repo, works on no other repo. Start another goal for {adding}"
# What Muxxy adds to its reason for the repos it picked, when the goal needed others it cannot have beside them.
LEFT_OUT = "Start another goal for {adding}: a goal on Muxxy's own repo works on no other repo."
# Why an issue a goal watches waits, when its work is in a repo the goal cannot add. The issue is the goal's until a
# person removes it, and no other goal takes it before.
APART = (
    "This issue's work is in {repo}, and a goal on Muxxy's own repo works on no other repo. Remove the issue from this "
    "goal, then pick it in a new goal for {repo}."
)
_APART = re.compile(re.escape(APART).replace(re.escape("{repo}"), r"\S+"))


# An author no tracker names, such as a Jira reporter whose profile hides their email, or whoever wrote an issue that is
# gone. It also stands for the authors of an issue that could not be read, for as long as it cannot. Nobody trusts one.
UNNAMED = "someone"
# How an author is named who is known by a GitHub login alone, since no console user connected it.
ON_GITHUB = "github:"
KEEPS = Work.for_deployment("who wrote an issue")
# The tracker's answers for an issue that is not there any more: what Muxxy kept of its authors stands.
GONE = (404, 410)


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


@dataclass(frozen=True)
class Kept:
    """What Muxxy keeps of one issue's authors."""

    authors: tuple[str, ...] = ()
    # The issues still to be read before every author is known: ones its words were written from, or the issue itself
    # when its own writer was never read.
    unread: tuple[str, ...] = ()

    @property
    def names(self) -> tuple[str, ...]:
        """The authors as anyone asking takes them: with UNNAMED while an issue is still to be read."""
        return tuple(sorted({*self.authors, UNNAMED})) if self.unread else self.authors


def kept_of(conn: Any, refs: Iterable[str]) -> dict[str, Kept]:
    """What Muxxy keeps of these issues' authors, by ref, for the ones it keeps any of. conn: the deployment's own."""
    rows = conn.execute(
        "SELECT ref, authors, unread FROM planner.issue_authors WHERE ref = ANY(%s)", (sorted(refs),)
    ).fetchall()
    return {str(row[0]): Kept(tuple(row[1]), tuple(row[2])) for row in rows}


def kept(ref: str) -> tuple[str, ...] | None:
    """The authors Muxxy kept for the issue at REF, by name (Kept.names); None when it never kept any."""
    with db.session(KEEPS, autocommit=True) as conn:
        row = kept_of(conn, [ref]).get(ref)
    return row.names if row else None


def keep(ref: str, names: Iterable[str], unread: Iterable[str] | None = None) -> None:
    """Keeps these authors for the issue at REF beside the ones it has. unread: the issues still to be read before
    every author is known, () when none is, so with no name either nobody but Muxxy or a sysadmin wrote it. Left out,
    the names add to what is kept, and an issue nothing was kept for is itself still to be read."""
    said = sorted({name.strip().lower() for name in names if name.strip()})
    with db.session(KEEPS, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.issue_authors AS now (ref, authors, unread) VALUES (%(ref)s, %(said)s, %(unread)s) "
            "ON CONFLICT (ref) DO UPDATE SET "
            "authors = ARRAY(SELECT DISTINCT unnest(now.authors || EXCLUDED.authors) ORDER BY 1), "
            "unread = CASE WHEN %(adds)s THEN now.unread ELSE EXCLUDED.unread END, kept_at = now() "
            "WHERE NOT now.authors @> EXCLUDED.authors OR (NOT %(adds)s AND now.unread <> EXCLUDED.unread)",
            {
                "ref": ref,
                "said": said,
                "unread": [ref] if unread is None else sorted(set(unread)),
                "adds": unread is None,
            },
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

    They are kept, so a name stays though the words are changed again, a page says the same of the change, and what
    Muxxy files from the issue says whose words it holds (keep_filed).

    source: the goal's tracker, whose history names who changed a Jira issue's words. On GitHub only the repo's
    collaborators may change another person's issue. found: as `outsider` takes it.

    Raises:
        Unread: The history could not be read.
    """
    found = found if found is not None else await asyncio.to_thread(devs)

    def before() -> Kept:
        with db.session(KEEPS, autocommit=True) as conn:
            return kept_of(conn, [issue.ref]).get(issue.ref) or Kept(unread=(issue.ref,))

    row = await asyncio.to_thread(before)
    names, rest = set(row.authors), set(row.unread)
    # Only its goal's plan and its goal's owner write in Muxxy's own tracker, and a goal's owner is an author of each
    # of its changes anyway (change_authors.py). A tracker names Muxxy as the writer of what Muxxy filed, so only what
    # Muxxy kept says whose words that holds.
    if scheme_of(issue.ref) != own.SCHEME and issue.ref not in found.filed:
        names.add(await asyncio.to_thread(_writer, issue))
        rest.discard(issue.ref)
    editors = await _editors(issue, source) if source is not None else ()
    if editors is None:
        raise Unread(f"who changed {issue.ref} could not be read from its tracker. Try again once the tracker answers")
    names |= {email.lower() or UNNAMED for email in editors}
    more, unread = await _read(rest, issue.ref, source, found)
    known = Kept(tuple(sorted((names | more) - found.sysadmins)), tuple(sorted(unread)))
    await asyncio.to_thread(keep, issue.ref, known.authors, known.unread)
    return known.names


def _tracker_of(ref: str, source: Any | None) -> Any:
    """The tracker that has the issue at REF: source when it is that one, else the connected one. An issue filed in
    Muxxy's own tracker, or since its goal changed trackers, was written from issues in another."""
    if source is not None and hasattr(source, "for_ref"):
        return source.for_ref(ref)
    if source is not None and getattr(source, "scheme", scheme_of(ref)) == scheme_of(ref):
        return source
    from meta_harness import trackers

    return trackers.connected().for_ref(ref)


async def authors_of_gone(ref: str, source: Any | None) -> tuple[str, ...]:
    """The authors Muxxy kept of the issue at REF, whose tracker has it no more. UNNAMED for one it kept none of."""
    names, unread = await _read({ref}, "", source, await asyncio.to_thread(devs))
    return Kept(tuple(sorted(names)), tuple(unread)).names


async def _read(refs: Iterable[str], of: str, source: Any | None, found: Devs) -> tuple[set[str], set[str]]:
    """The authors of these issues together, and the issues whose tracker did not answer after its client's own
    retries. An issue Muxxy knows no writer of is read from its tracker and kept. One that is gone is UNNAMED's for
    good. of: the issue they are asked for, which may itself be among the ones its goal holds."""
    names: set[str] = set()
    unread: set[str] = set()
    gate = asyncio.Semaphore(READS_AT_ONCE)

    async def one(ref: str) -> None:
        async with gate:
            try:
                tracker = _tracker_of(ref, source)
                names.update(await authors(await tracker.read(ref), tracker, found))
            except TrackerError as err:
                if err.status not in GONE:
                    unread.add(ref)
                    return
                names.add(UNNAMED)
                await asyncio.to_thread(keep, ref, [UNNAMED], ())
            except Exception:  # noqa: BLE001 - whatever failed, its authors are not known until a later look reads it
                unread.add(ref)

    seen: set[str] = set() if of in refs else {of}
    todo = set(refs)
    while todo:
        seen |= todo
        said, to_read, further = await asyncio.to_thread(_known, todo)
        names |= said
        await asyncio.gather(*(one(ref) for ref in sorted(to_read)))
        todo = further - seen
    return names, unread


def _known(refs: set[str]) -> tuple[set[str], set[str], set[str]]:
    """What the database says of these issues' authors: the names it has, the issues to read from their trackers, and
    the further issues to ask the same of."""
    names: set[str] = set()
    to_read: set[str] = set()
    further: set[str] = set()
    with db.session(KEEPS, autocommit=True) as conn:
        rows = kept_of(conn, refs)
        # Each issue Muxxy filed, with the goals it was for: its tracker names Muxxy as its writer.
        filed: dict[str, list[str]] = dict(
            conn.execute(
                "SELECT ref, array_remove(array_agg(DISTINCT goal_id), NULL) FROM planner.filing "
                "WHERE ref = ANY(%s) GROUP BY ref",
                (sorted(refs),),
            ).fetchall()
        )
        for ref in refs:
            row = rows.get(ref) or Kept(unread=(ref,))
            names |= set(row.authors)
            further |= set(row.unread) - {ref}
            if ref not in row.unread:
                continue
            if ref in filed:
                # Filed by a version that kept no authors: written from what its goal holds, or has held.
                for goal_id in filed[ref]:
                    owner, _, held = _goal(conn, goal_id, dropped=True)
                    names |= set(owner)
                    further |= held
            elif scheme_of(ref) != own.SCHEME:
                to_read.add(ref)
    return names, to_read, further


def _goal(conn: Any, goal_id: str, dropped: bool = False) -> tuple[tuple[str, ...], bool, set[str]]:
    """The goal's owner as an author, () when that is a sysadmin or Muxxy itself, whether a merge of its work may be one
    to Muxxy's own repo (is_own), and the issues it holds. dropped: the ones it no longer does too."""
    from meta_harness import owners

    goal = conn.execute(
        "SELECT owner, created_by, audience, repos FROM planner.goal WHERE id = %s", (goal_id,)
    ).fetchone()
    held = conn.execute(
        "SELECT ref FROM planner.issue_link WHERE goal_id = %s AND (%s OR NOT dropped)", (goal_id, dropped)
    ).fetchall()
    row = {"owner": goal[0], "created_by": goal[1], "audience": goal[2]} if goal else {}
    owner = "" if not row or owners.for_sysadmin(row) else owners.owner_of(row)
    repos = (goal[3] if goal else None) or [own_repo()]
    return people([owner]), any(is_own(repo) for repo in repos), {str(ref) for (ref,) in held}


async def keep_filed(ref: str, goal_id: str, split_from: str = "", source: Any | None = None) -> None:
    """Keeps whose words the issue at REF, which Muxxy just filed, holds. For a part of an issue it split (split_from),
    that issue's authors. Else the authors of every issue the goal holds, since a plan or a follow-up is written from
    them all. Either way the goal's owner too, unless they are a sysadmin. Nobody for an issue of no goal, which Muxxy
    wrote by itself, and nothing for a goal that does not work on Muxxy's own repo.

    source: the tracker it was filed in. An issue that cannot be read is kept as still to be read, and does not stop
    the filing."""

    def load() -> tuple[tuple[str, ...], bool, set[str]]:
        with db.session(KEEPS, autocommit=True) as conn:
            return _goal(conn, goal_id)

    owner, mine, held = await asyncio.to_thread(load) if goal_id else ((), True, set())
    if not mine:
        return
    written_from = {split_from} if split_from else held
    names, unread = await _read(written_from - {ref}, ref, source, await asyncio.to_thread(devs))
    await asyncio.to_thread(keep, ref, {*names, *owner}, unread)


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
        await authors(issue, source, found)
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


def may_work(goal: dict[str, Any]) -> bool:
    """Whether the goal may work now: its owner may hold its repos (may_hold). Reads the database for a goal on Muxxy's
    own repo alone."""
    from meta_harness import owners

    if not works_on_muxxy(goal):
        return True
    with db.session(autocommit=True) as conn:
        return may_hold(conn, owners.owner_of(goal), goal["repos"])


def bound(owner: str, conn: Any = None) -> bool:
    """Whether a goal with this owner works on Muxxy's own repo alone, or on none but others: its owner is a Muxxy dev,
    whose goal has the App's access there and theirs elsewhere (acting.of). A sysadmin's has theirs on every repo, and
    a goal Muxxy runs on itself has the App's on every repo. conn: the caller's connection, else one is opened."""
    if conn is not None:
        return users.role_of(conn, owner) == access_levels.MUXXY_DEV
    with db.session(autocommit=True) as mine:
        return users.role_of(mine, owner) == access_levels.MUXXY_DEV


def _pair(repos: Iterable[str], held: Iterable[str]) -> tuple[str, list[str], list[str]] | None:
    """Muxxy's own repo, the others and the new ones among these repos, when a new one stands beside Muxxy's own or is
    it beside another; None when none does. held: the repos the goal has now."""
    have = {name.lower() for name in held}
    named = {name.lower(): name for name in repos}
    adding = [name for key, name in named.items() if key not in have]
    ours = [name for name in named.values() if on_muxxy([name])]
    others = [name for name in named.values() if not on_muxxy([name])]
    return (ours[0], others, adding) if adding and ours and others else None


def why_not_together(owner: str, repos: Iterable[str], held: Iterable[str] = (), conn: Any = None) -> str:
    """Why a goal with this owner may not take these repos: it is a Muxxy dev's (`bound`), and one it adds would stand
    beside Muxxy's own repo, or is Muxxy's own and would stand beside another. What to do comes with it. "" when it
    may. held: the repos the goal has now, so a list that adds none is never refused, whatever it holds. Reads the
    database only for a list that makes such a pair."""
    have = list(held)
    if (pair := _pair(repos, have)) is None or not bound(owner, conn):
        return ""
    ours, others, adding = pair
    if ours not in adding:
        return WORKS_ON_OURS.format(adding=", ".join(adding))
    # On a goal that works in another repo already, Muxxy's own is the one to start another goal for.
    new = [ours] if any(name not in adding for name in others) else others
    return ONE_REPO.format(repo=ours, adding=", ".join(new))


def fitting(owner: str, repos: Iterable[str], held: Iterable[str]) -> list[str]:
    """The repos among these that a goal with this owner, which has the held ones, may take, each by itself: a model is
    paid to pick only from repos the save takes (`may_hold`, `why_not_together`). Reads the database only when Muxxy's
    own repo is held or offered."""
    have, names = list(held), list(repos)
    if not on_muxxy([*have, *names]):
        return names
    with db.session(autocommit=True) as conn:
        return [
            name
            for name in names
            if may_hold(conn, owner, [name]) and not why_not_together(owner, [*have, name], have, conn)
        ]


def why_apart(goal: dict[str, Any], repo: str) -> str:
    """Why an issue whose work is in this repo waits on a goal that cannot add it, with the step that moves the issue
    on (APART). "" when the goal may add it."""
    from meta_harness import owners

    have = goal.get("repos") or []
    return APART.format(repo=repo) if why_not_together(owners.owner_of(goal), [*have, repo], have) else ""


def is_apart(reason: str | None) -> bool:
    """Whether an issue's recorded reason is `why_apart`'s, whose own words are the sentence a page shows (said.py)."""
    return bool(_APART.fullmatch(reason or ""))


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
