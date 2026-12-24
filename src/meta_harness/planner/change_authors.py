"""Whose change a task's pull request on Muxxy's own repo is, and who must approve it before it merges.

Every merge to Muxxy's own repo deploys, and the deployed code can read every credential Muxxy holds. So a change a
Muxxy dev steered merges with no second person only once they are trusted (trust.py). `standing` works that out from
the database and the tracker each time it is asked, and `Standing.need` is the one rule on who approves:

- The change's authors are its goal's owner, unless they are a sysadmin or Muxxy itself, the authors of the issue its
  task came from (muxxy_devs.authors), and whoever gave one of its fix runs findings of their own in a review.
- In a sysadmin's own goal, and for a task of no goal, a change with a Muxxy dev among its authors waits for the
  sysadmin every time. GitHub shows such a merge as the sysadmin's, so nobody else approves it.
- In any other goal, a change waits for the sysadmin while an author is new, is no Muxxy dev or cannot be named, when
  it changes a protected file, and when it is drawn for a spot check. While an author is known and not trusted, it
  waits for the sysadmin or a trusted Muxxy dev who is no author of it.

An outsider's issue that the sysadmin read and ran in a goal of theirs, or in one of Muxxy's own, is the sysadmin's
word, as on any repo. In a Muxxy dev's goal the dev read it, so its writer counts as an author.

`approvals.py` in the task service keeps what was approved, and run_service/change_gate.py asks both before a merge.
"""

import asyncio
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field, replace
from typing import Any

import psycopg
from psycopg.rows import dict_row

from meta_harness import db, logins, owners
from meta_harness.config import trust as settings
from meta_harness.planner import copies, muxxy_devs, trust
from meta_harness.planner.tracker import Tracker
from meta_harness.tasks import approvals
from meta_harness.tasks import store as task_store
from meta_harness.trackers import own
from meta_harness.trackers.base import TrackerError, scheme_of
from meta_harness.work import Work

READS = Work.for_deployment("whose change a pull request on Muxxy's own repo is")
# Who a change needs the approval of: nobody, any sysadmin, or a sysadmin or a trusted Muxxy dev who is no author.
NOBODY, SYSADMIN, TRUSTED_DEV = "", "sysadmin", "trusted"


@dataclass(frozen=True)
class Need:
    """Who must approve a change before it merges (SYSADMIN, TRUSTED_DEV or NOBODY), and why (trust.py's reasons)."""

    who: str = NOBODY
    why: str = ""


@dataclass(frozen=True)
class Standing:
    """What decides who approves one task's change. The levels are for the services: a dev is never served them."""

    task_id: str
    # Whether it is a change to Muxxy's own repo. Any other needs nobody here.
    on_muxxy: bool = False
    # The goal's owner, when their goal is no sysadmin's and not Muxxy's own: the one whose record a decision goes to.
    owner: str = ""
    # Whether a merge shows as the sysadmin's own work: a goal a sysadmin owns, or a task of no goal.
    sysadmins_own: bool = False
    # Everyone whose words steered it, sysadmins left out.
    authors: tuple[str, ...] = ()
    # Each author who is a Muxxy dev now, with their trust level.
    levels: dict[str, str] = field(default_factory=dict)
    # Whether it is drawn for a spot check, which counts only while every author is trusted.
    spot_check: bool = False
    # A hash of the issue's words now, "" when it has no issue Muxxy can read.
    words: str = ""
    # Whether the trust numbers could be used. While they cannot, nobody's level is known and a sysadmin approves the
    # change. Only a page is told so (`known`): a merge's standing raises instead.
    levels_known: bool = True

    def need(self, protected: bool) -> Need:
        """Who must approve the change. protected: whether it touches a file only a sysadmin merges."""
        if not self.on_muxxy or not self.authors:
            return Need()
        if self.sysadmins_own:
            unnamed = set(self.authors) == {muxxy_devs.UNNAMED}
            return Need(SYSADMIN, trust.UNKNOWN_AUTHOR if unnamed else trust.SYSADMIN_GOAL)
        if not self.levels_known:
            return Need(SYSADMIN)
        levels = [self.levels.get(author) for author in self.authors]
        if None in levels:
            return Need(SYSADMIN, trust.UNKNOWN_AUTHOR)
        if trust.NEW in levels:
            return Need(SYSADMIN, trust.NEW_DEV)
        trusted = all(level == trust.TRUSTED for level in levels)
        if trusted and self.spot_check:
            return Need(SYSADMIN, trust.SPOT_CHECK)
        if protected:
            return Need(SYSADMIN, trust.PROTECTED_FILE)
        return Need() if trusted else Need(TRUSTED_DEV, trust.NOT_TRUSTED)

    def untold(self) -> "Standing":
        """The standing as someone who may not approve the change reads it before it waits: with no word of a spot
        check, so nobody closes a change that was drawn for one to have another drawn in its place."""
        return replace(self, spot_check=False)

    def as_answer(self) -> dict[str, Any]:
        """The standing as the planner answers it to another service."""
        return {**asdict(self), "authors": list(self.authors)}

    @classmethod
    def from_answer(cls, answer: dict[str, Any]) -> "Standing":
        """The standing from the planner's answer. One that lacks a part raises, so nothing is taken as nobody's.

        Raises:
            KeyError: A part is missing.
        """
        return cls(
            task_id=str(answer["task_id"]),
            on_muxxy=bool(answer["on_muxxy"]),
            owner=str(answer["owner"]),
            sysadmins_own=bool(answer["sysadmins_own"]),
            authors=tuple(str(name) for name in answer["authors"]),
            levels={str(name): str(level) for name, level in answer["levels"].items()},
            spot_check=bool(answer["spot_check"]),
            words=str(answer["words"]),
            levels_known=bool(answer["levels_known"]),
        )


def task_of(conn: psycopg.Connection, task_id: str) -> dict[str, Any] | None:
    """The task with what its goal and its issue's link say of whose change it is, or None when there is none."""
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            "SELECT t.id, t.repo, t.pr_url, t.external_ref, t.goal_id, g.owner, g.created_by, g.audience, "
            "l.ref IS NOT NULL AS linked, COALESCE(l.run_anyway OR l.picked, false) AS read_by_owner, "
            "COALESCE(a.steered_by, '{}') AS steered_by "
            "FROM (" + task_store.TASKS_TO_JOIN + ") t LEFT JOIN planner.goal g ON g.id = t.goal_id "
            "LEFT JOIN (" + approvals.APPROVALS_TO_JOIN + ") a ON a.task_id = t.id "
            "LEFT JOIN planner.issue_link l ON l.ref = t.external_ref AND l.goal_id = t.goal_id WHERE t.id = %s",
            (task_id,),
        ).fetchone()


def repo_of(task: dict[str, Any]) -> str:
    """The repo the task's change merges to: its pull request's when it has one, which the merge goes by, else the
    repo it runs on."""
    from meta_harness import code_hosts

    if task.get("pr_url") and not code_hosts.is_local(task["repo"]):
        return code_hosts.pr_number(task["pr_url"])[0]
    return str(task["repo"])


def on_muxxy(task: dict[str, Any]) -> bool:
    """Whether the task's change is one to Muxxy's own repo, by its pull request or by the repo it runs on."""
    from meta_harness import code_hosts

    return not code_hosts.is_local(task["repo"]) and any(
        muxxy_devs.is_own(repo) for repo in {repo_of(task), str(task["repo"])}
    )


def _connected(conn: psycopg.Connection, names: Iterable[str]) -> dict[str, list[str]]:
    """The console users behind each author who was named by their GitHub account, for one someone has connected since.

    A name kept before Muxxy kept account numbers has its login alone. That login is trusted to name someone only
    while their connection has no number either (logins.people), as it was when the name was kept. A person whose
    connection has its number may have taken the login over since, or be the one who wrote it, so such a name is
    UNNAMED: nobody's trust covers it, and a sysadmin's own goal asks about it."""
    found: dict[str, list[str]] = {}
    for name in names:
        account = muxxy_devs.account_of(name)
        if account is None:
            continue
        login, number = account
        if people := logins.people(login, number, conn):
            found[name] = people
        elif number is None and logins.taken(login, conn):
            found[name] = [muxxy_devs.UNNAMED]
    return found


def judged(
    conn: psycopg.Connection, task: dict[str, Any], names: Iterable[str], words: str = "", for_page: bool = False
) -> Standing:
    """The standing of a task's change (`task_of`) whose issue has these authors, by the records now. The read of the
    issue is the caller's: `standing` reads its tracker, and `known` goes by the authors Muxxy kept.

    Raises:
        settings.BadNumbers: The trust numbers cannot be used, so nobody's level is known. for_page: the standing
            says so instead (levels_known).
    """
    if not on_muxxy(task):
        return Standing(task["id"])
    with db.step_as(conn, READS):
        admins = muxxy_devs.sysadmins(conn)
        behind = _connected(conn, names)
        devs = {
            str(row[0])
            for row in conn.execute(
                "SELECT lower(email) FROM planner.console_user WHERE muxxy_dev AND status <> 'deprovisioned'"
            ).fetchall()
        } - admins
        # Someone who was a Muxxy dev once, as their record says, is no outsider the sysadmin vouched for.
        once = {str(row[0]) for row in conn.execute("SELECT DISTINCT dev FROM planner.trust_record").fetchall()}
    muxxys = bool(task["goal_id"]) and owners.for_sysadmin(task)
    owner = "" if muxxys or not task["goal_id"] else owners.owner_of(task)
    sysadmins_own = not task["goal_id"] or owner in admins
    # Whoever gave a fix run their own findings wrote part of the change too (tasks/approvals.py steer).
    written = {who for name in names for who in behind.get(name, [name])} | set(task["steered_by"])
    written -= admins
    if sysadmins_own or muxxys:
        # The sysadmin read an outsider's issue before it ran here. An author nobody can name may be a Muxxy dev.
        unnamed = set() if task["read_by_owner"] else {muxxy_devs.UNNAMED}
        written &= devs | (once - admins) | unnamed
    authors = tuple(sorted(written if sysadmins_own or muxxys else {*written, owner or muxxy_devs.UNNAMED}))
    levels, drawn, levels_known = {}, False, True
    try:
        levels = {name: found.level for name, found in trust.levels(conn, [a for a in authors if a in devs]).items()}
        drawn = bool(authors) and trust.spot_check(conn, task["id"], settings.numbers().spot_check_one_in)
    except settings.BadNumbers:
        if not for_page:
            raise
        levels_known = False
    return Standing(
        task_id=task["id"],
        on_muxxy=True,
        owner="" if sysadmins_own or muxxys else owner,
        sysadmins_own=sysadmins_own,
        authors=authors,
        levels=levels,
        spot_check=drawn,
        words=words,
        levels_known=levels_known,
    )


def known(conn: psycopg.Connection, task: dict[str, Any]) -> Standing:
    """The standing by what Muxxy has kept alone, with no read of the tracker: what a page offers a person. A merge
    and a press go by `standing`. It answers while the trust numbers cannot be used, so one change nobody can judge
    never stops a list."""
    if not on_muxxy(task):
        return Standing(task["id"])
    with db.step_as(conn, READS):
        row = muxxy_devs.kept_of(conn, [str(task["external_ref"] or "")]).get(str(task["external_ref"] or ""))
    return judged(conn, task, row.names if row else (), for_page=True)


def _has_issue(task: dict[str, Any], tracker: Tracker) -> bool:
    """Whether the task works on an issue: one its goal holds, or one whose reference names a tracker. A goal's other
    work, such as a document's fix, names itself instead."""
    adapter = getattr(tracker, "adapter", None)
    scheme = scheme_of(str(task["external_ref"] or ""))
    return bool(task["linked"]) or scheme == own.SCHEME or (adapter is not None and adapter(scheme) is not None)


async def standing(task: dict[str, Any], tracker: Tracker) -> Standing:
    """The standing of a task's change (`task_of`) now: its issue is read from its tracker, with who changed its
    words, so a person who changed them since the task began counts.

    tracker: the connected trackers, which read any issue by its ref.

    Raises:
        TrackerError: The issue could not be read.
        muxxy_devs.Unread: Who changed its words could not be read.
        settings.BadNumbers: The trust numbers cannot be used.
    """
    ref, names, words = str(task["external_ref"] or ""), (), ""
    mine = await asyncio.to_thread(on_muxxy, task)
    if mine and _has_issue(task, tracker):
        names, words = await _written(ref, tracker)

    def judge() -> Standing:
        with db.session(READS, autocommit=True) as conn:
            return judged(conn, task, names, words)

    return await asyncio.to_thread(judge)


async def _written(ref: str, tracker: Tracker) -> tuple[tuple[str, ...], str]:
    """The issue's authors now and a hash of its words. One that is gone has the authors Muxxy kept, and no words."""
    source = getattr(tracker, "for_ref", lambda _: tracker)(ref)
    try:
        issue = await source.read(ref)
    except TrackerError as err:
        if err.status not in muxxy_devs.GONE:
            raise
        return await muxxy_devs.authors_of_gone(ref, source), ""
    return await muxxy_devs.authors(issue, source), copies.text_hash(issue.title, issue.body)
