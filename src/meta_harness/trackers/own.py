"""The meta-harness's own tracker: issues kept in the meta-harness and in no outside system.

A goal's plan can hold tasks the planner wrote that no tracker has. An operator may add them to the goal's
tracker when the plan is approved, or keep them here. A goal that uses no tracker keeps all its work here: it
leaves no record anywhere but its pull requests.

An issue here is a row of `planner.own_issue`, and its ref is `mh:<id>`. It is an issue like any other to the
rest of the planner: read, listed by label, held, sized, made a task, and closed when its task's pull request
merges. So nothing outside this adapter knows whether a goal's issue is in Jira, in GitHub or here.

Nothing here calls another service, so no call can fail for a tracker's reasons. An issue that does not exist
is a TrackerError that repeating will not mend.
"""

import asyncio
import json
import re
import secrets
from collections.abc import Callable, Sequence
from typing import Any

import psycopg
from psycopg.rows import dict_row

from meta_harness import outbound
from meta_harness import db
from meta_harness.issue_text import acceptance_checks, issue_paths
from meta_harness.planner import rows as planner_rows
from meta_harness.trackers.base import (
    ASSIGNEE,
    DONE,
    NO_STATUS,
    STATUSES,
    Issue,
    Login,
    Pickup,
    Ready,
    Source,
    Supported,
    TrackerError,
    assignee_setting,
    check_assignee,
    check_section,
    unknown_person,
    with_section,
)

SCHEME = "mh"
REF = re.compile(r"^mh:(?P<id>i-[0-9a-f]{12})$")
# "Depends on: mh:i-0123456789ab, mh:i-..." lines in a body, as the planner writes them.
DEPENDS_LINE = re.compile(r"^\s*depends on:\s*(.+)$", re.IGNORECASE | re.MULTILINE)
DEPENDS_ITEM = re.compile(r"\bmh:i-[0-9a-f]{12}\b")
COLUMNS = "id, number, repo, title, body, labels, state, status, pr_url, updated_at"


def ref_for(issue_id: str) -> str:
    return f"mh:{issue_id}"


def parse_ref(ref: str) -> str:
    """The id a ref names."""
    match = REF.match(ref)
    if not match:
        raise ValueError(f"{ref!r} is not mh:i-<12 hex digits>, a task kept in Muxxy")
    return match["id"]


def refs_in(text: str) -> list[str]:
    """The tasks kept in Muxxy that a sentence names, as refs."""
    return list(dict.fromkeys(DEPENDS_ITEM.findall(text)))


def _issue(row: dict[str, Any]) -> Issue:
    body = row["body"] or ""
    depends: list[str] = []
    for line in DEPENDS_LINE.findall(body):
        depends += DEPENDS_ITEM.findall(line)
    ref = ref_for(row["id"])
    return Issue(
        ref=ref,
        repo=row["repo"],
        number=int(row["number"]),
        title=row["title"],
        body=body,
        labels=list(row["labels"] or []),
        state=row["state"],
        depends_on=[dep for dep in dict.fromkeys(depends) if dep != ref],
        checks=acceptance_checks(body),
        updated_at=row["updated_at"].isoformat() if row["updated_at"] else "",
        paths=issue_paths(body),
        # The planner wrote it, or an operator did in the plan: never an outsider's.
        author="meta-harness",
        author_association="OWNER",
        # No time of the close is kept: the last change to a closed one is the nearest.
        closed_at=row["updated_at"].isoformat() if row["state"] == "closed" and row["updated_at"] else "",
    )


# An email address as the console keeps a user's: something, an @, and a domain with a dot.
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def check_goal(settings: dict[str, Any], site: dict[str, Any] | None = None) -> list[str]:
    """Why a goal's settings for the own tracker cannot be used; empty when they can. Its one setting,
    `assignee`, is a console user's email when it is set."""
    return check_assignee(settings, lambda value: bool(EMAIL.match(value)), "a console user's email")


class OwnTracker:
    scheme = SCHEME
    # A task's progress is recorded on its issue here, and its merge closes it: nothing else would.
    writes_progress = True

    def __init__(self, connect: Callable[[], psycopg.Connection] | None = None, source: Source | None = None) -> None:
        self.connect = connect or (lambda: db.session(autocommit=True))
        self.source = source

    async def account(self) -> None:
        """None: Muxxy keeps these tasks itself, and signs in nowhere for them."""
        return None

    async def login(self) -> Login:
        """Nothing to check: no sign-in (`account`)."""
        return Login()

    def bound(self, source: Source) -> "OwnTracker":
        return OwnTracker(self.connect, source)

    def _all(self, query: str, params: tuple) -> list[dict[str, Any]]:
        with self.connect() as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(query, params)
            return cur.fetchall() if cur.description else []

    def _users(self, read: Callable[..., list[dict[str, str]]], *asked: str) -> list[dict[str, str]]:
        """The console's users that a read of the planner's gives (planner/rows.py)."""
        with self.connect() as conn:
            return read(conn, *asked)

    def _one(self, ref: str) -> dict[str, Any]:
        found = self._all(f"SELECT {COLUMNS} FROM planner.own_issue WHERE id = %s", (parse_ref(ref),))
        if not found:
            raise TrackerError(
                f"{ref} is not a task Muxxy keeps: it may have been removed. Remove it from the goal.",
                retryable=False,
                status=404,
            )
        return found[0]

    async def list_open(self, repo: str, label: str | None) -> list[Issue]:
        clause, params = ("", (repo,)) if label is None else (" AND %s = ANY(labels)", (repo, label))
        query = f"SELECT {COLUMNS} FROM planner.own_issue WHERE state = 'open' AND lower(repo) = lower(%s){clause} ORDER BY number"
        return [_issue(row) for row in await asyncio.to_thread(self._all, query, params)]

    async def list_labeled(self, label: str, repos: Sequence[str]) -> list[Issue]:
        clause, params = (
            ("", (label,)) if not repos else (" AND lower(repo) = ANY(%s)", (label, [r.lower() for r in repos]))
        )
        query = (
            f"SELECT {COLUMNS} FROM planner.own_issue WHERE state = 'open' AND %s = ANY(labels){clause} ORDER BY number"
        )
        return [_issue(row) for row in await asyncio.to_thread(self._all, query, params)]

    async def list_assigned(self, repo: str) -> list[Issue]:
        return []

    async def read(self, ref: str) -> Issue:
        try:
            return _issue(await asyncio.to_thread(self._one, ref))
        except ValueError as err:
            raise TrackerError(str(err), retryable=False) from err

    async def ensure_label(self, repo: str, label: str) -> None:
        return None

    async def label_ready(self, repo: str, label: str) -> bool:
        return True

    async def has_comment(self, ref: str, marker: str) -> bool:
        rows = await asyncio.to_thread(
            self._all, "SELECT comments FROM planner.own_issue WHERE id = %s", (parse_ref(ref),)
        )
        return any(marker in note["body"].splitlines() for row in rows for note in row["comments"])

    async def create_issue(
        self, repo: str, title: str, body: str, labels: list[str], parent: str | None = None
    ) -> Issue:
        """Keeps one issue in the meta-harness. Its issues have no parent, so parent is ignored."""
        outbound.require(title, "an issue's title", outbound.OWN, title=True)
        outbound.require(body, "an issue's body", outbound.OWN)
        issue_id = f"i-{secrets.token_hex(6)}"
        query = (
            "INSERT INTO planner.own_issue (id, repo, title, body, labels) VALUES (%s, %s, %s, %s, %s) "
            f"RETURNING {COLUMNS}"
        )
        made = await asyncio.to_thread(self._all, query, (issue_id, repo, title, body, list(dict.fromkeys(labels))))
        return _issue(made[0])

    async def comment(self, ref: str, body: str) -> str:
        """Keeps the comment with the issue. There is no page to link to."""
        outbound.require(body, "a comment on an issue", outbound.OWN)
        query = "UPDATE planner.own_issue SET comments = comments || %s::jsonb, updated_at = now() WHERE id = %s RETURNING id"
        note = json.dumps([{"body": body}])
        if not await asyncio.to_thread(self._all, query, (note, parse_ref(ref))):
            await self.read(ref)
        return ""

    async def add_section(self, ref: str, heading: str, text: str) -> None:
        """Adds a `## heading` section to the end of the issue's body, keeping what the body says. The body is
        written only if no one changed it since it was read, so a change made meanwhile is not lost. A heading
        the body has already is refused before anything is written. Every issue here is the meta-harness's own,
        so there is no label to add first."""
        outbound.require(heading, "a section's heading", outbound.OWN, title=True)
        outbound.require(text, "a section of an issue's body", outbound.OWN)
        row = await asyncio.to_thread(self._one, ref)
        check_section(ref, row["body"] or "", heading)
        body = with_section(row["body"] or "", heading, text)
        query = (
            "UPDATE planner.own_issue SET body = %s, updated_at = now() "
            "WHERE id = %s AND body IS NOT DISTINCT FROM %s RETURNING id"
        )
        if not await asyncio.to_thread(self._all, query, (body, row["id"], row["body"])):
            raise TrackerError(f"{ref}'s body changed while a section was being added to it. Try again.")

    async def mark(self, ref: str) -> None:
        """Every issue here is the meta-harness's own: there is nothing to tell apart."""
        return None

    async def add_label(self, ref: str, label: str) -> None:
        """Adds the label to the issue, once: one it has already is left as it is."""
        query = (
            "UPDATE planner.own_issue SET labels = array_append(labels, %s), updated_at = now() "
            "WHERE id = %s AND NOT (%s = ANY(labels)) RETURNING id"
        )
        if not await asyncio.to_thread(self._all, query, (label, self._id(ref), label)):
            # Nothing changed: the issue has the label already, or is not kept, which read says.
            await self.read(ref)

    async def remove_label(self, ref: str, label: str) -> None:
        """Takes the label off the issue; one it lacks changes nothing."""
        query = (
            "UPDATE planner.own_issue SET labels = array_remove(labels, %s), updated_at = now() "
            "WHERE id = %s AND %s = ANY(labels) RETURNING id"
        )
        if not await asyncio.to_thread(self._all, query, (label, self._id(ref), label)):
            await self.read(ref)

    async def ready_status(self) -> Pickup:
        """No statuses: this tracker has none but open and closed, so an open issue is ready."""
        return Pickup(NO_STATUS)

    async def make_ready(self, ref: str) -> Ready:
        """Nothing to move: this tracker has no status but open and closed."""
        return Ready(NO_STATUS)

    async def close_unplanned(self, ref: str) -> bool:
        """The meta-harness's own issues have no status for work that will not be done: the issue is closed."""
        row = await asyncio.to_thread(self._one, ref)
        if row["state"] == "closed":
            return False
        query = "UPDATE planner.own_issue SET state = 'closed', updated_at = now() WHERE id = %s RETURNING id"
        await asyncio.to_thread(self._all, query, (row["id"],))
        return True

    async def rewrite(self, ref: str, title: str, body: str) -> None:
        """Replaces the issue's title and body."""
        outbound.require(title, "an issue's title", outbound.OWN, title=True)
        outbound.require(body, "an issue's body", outbound.OWN)
        await asyncio.to_thread(self._one, ref)
        query = "UPDATE planner.own_issue SET title = %s, body = %s, updated_at = now() WHERE id = %s"
        await asyncio.to_thread(self._all, query, (title, body, parse_ref(ref)))

    async def set_status(self, ref: str, status: str) -> str:
        if status not in STATUSES:
            raise ValueError(f"{status!r} is not one of {', '.join(STATUSES)}")
        row = await asyncio.to_thread(self._one, ref)
        state = "closed" if status == DONE else "open"
        if (row["status"], row["state"]) == (status, state):
            return ""
        query = "UPDATE planner.own_issue SET status = %s, state = %s, updated_at = now() WHERE id = %s RETURNING id"
        await asyncio.to_thread(self._all, query, (status, state, row["id"]))
        return status

    async def link_branch(self, ref: str, url: str, branch: str) -> None:
        """Nothing to do: the issue keeps its pull request, which shows its branch."""

    async def link_pull_request(self, ref: str, pr_url: str, title: str) -> None:
        query = "UPDATE planner.own_issue SET pr_url = %s, updated_at = now() WHERE id = %s RETURNING id"
        if not await asyncio.to_thread(self._all, query, (pr_url, parse_ref(ref))):
            await self.read(ref)

    def _id(self, ref: str) -> str:
        try:
            return parse_ref(ref)
        except ValueError as err:
            raise TrackerError(str(err), retryable=False) from err

    async def assignee(self, ref: str) -> str:
        """The email of the console user the issue is assigned to; "" when no one is."""
        query = "SELECT assignee FROM planner.own_issue WHERE id = %s"
        found = await asyncio.to_thread(self._all, query, (self._id(ref),))
        if not found:
            await self.read(ref)
        return str(found[0]["assignee"] or "")

    async def assign(self, ref: str, person: str) -> bool:
        """Assigns an issue that has no assignee to a console user, by email in any case. A deprovisioned user
        or an email the console does not know is refused before anything is written."""
        issue_id = self._id(ref)
        found = await asyncio.to_thread(self._users, planner_rows.email_kept, person.strip())
        if not found:
            raise unknown_person(ref, person, "the console's users")
        email = found[0]["email"]
        query = (
            "UPDATE planner.own_issue SET assignee = %s, updated_at = now() "
            "WHERE id = %s AND assignee IS NULL RETURNING id"
        )
        if await asyncio.to_thread(self._all, query, (email, issue_id)):
            return True
        # Nothing changed: the issue has an assignee already, or is not kept, which read says.
        await self.read(ref)
        return False

    async def people(self, repo: str) -> list[dict[str, str]]:
        """The console's users who may sign in, by email: any of them can be assigned an issue of any repo."""
        found = await asyncio.to_thread(self._users, planner_rows.emails_that_sign_in)
        return [{"value": row["email"], "label": row["email"]} for row in found]

    async def choices(self, setting: str, scope: dict[str, str] | None = None) -> list[dict[str, str]]:
        """What the console offers for a setting: for `assignee`, the console's users who may sign in, by email."""
        if setting != ASSIGNEE:
            return []
        return await self.people(str((scope or {}).get("repo") or ""))

    def url(self, ref: str) -> str | None:
        """No page outside the console shows the issue."""
        return None

    def repo_of(self, ref: str) -> str:
        """The repo the issue was written for.

        Raises:
            ValueError: The ref is not one of these, or names an issue that is not kept.
        """
        try:
            return str(self._one(ref)["repo"])
        except TrackerError as err:
            raise ValueError(str(err)) from err


SPEC = Supported(
    SCHEME,
    "None: no issue tracking",
    "The goal's tasks are kept in Muxxy and in no outside tracker. Its pull requests are the only "
    "record outside Muxxy.",
    build=OwnTracker,
    writes_progress=True,
    goal_settings=[assignee_setting("the console's users, by email")],
    check_goal=check_goal,
)
