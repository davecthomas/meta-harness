"""Where a goal's document lives: reading its current text there, and telling it a review's findings.

A spec goal's document is reviewed, and then planned, from one text: before each review and before the plan, Muxxy
reads the document where it lives and saves that text as the goal's specification (specs.save), with where it lives.
Where it lives is one interface (`Place`) with one adapter for each source a specification has (specs.Lives):

- **A file in one of the goal's repos:** its text at the default branch's newest commit, through the code host as the
  goal's work (code_hosts.of). The findings are on the goal page.
- **An issue of the goal's tracker** (an epic, or an issue whose description is the document): its description,
  through the goal's tracker. The findings are on the goal page, and the issue gets them in one comment, through
  outbound.prepare.
- **An upload:** the text as it was saved. The findings are on the goal page.

Each records where it read the text (`Read.read_from`): the commit the file was read at, the issue's update time, or
the upload. That record never makes a new version: a document's version is its text's hash (document_review.version).

Each also names the file a fix lands in (`Place.lands_in`, document_improve.py): a file in a repo is fixed in place,
and an epic, an issue or an upload becomes a new file, `docs/<name>.md` in the goal's first repo, whose pull request's
first commit adds the document as Muxxy read it. Once that pull request merges, the goal's specification records the
new file (`moved_to`), and Muxxy never edits the epic's or the issue's description.
"""

import asyncio
import base64
import re
from dataclasses import dataclass
from typing import Any, Protocol

from meta_harness import code_hosts, db, errors, goal_repos, outbound, work
from meta_harness.run_service.provenance import COMMENT, Provenance
from meta_harness.planner import specs
from meta_harness.trackers.base import TrackerError, post_decision


class Unreadable(errors.OutsideError):
    """The document could not be read where it lives: the code host or the tracker failed, or what it holds there is
    not a text Muxxy can read. The message says why."""


@dataclass(frozen=True)
class Read:
    """The document's text as Muxxy read it, and where it read it."""

    text: str
    read_from: str


@dataclass(frozen=True)
class Lands:
    """The one file a fix of the document edits: its repo and path, and whether the pull request adds it as a new
    file, whose first commit holds the document as Muxxy read it."""

    repo: str
    path: str
    new: bool


# The folder a new file for an epic, an issue or an upload goes in, in the goal's first repo.
NEW_FOLDER = "docs"


def new_path(name: str, goal_id: str) -> str:
    """The new file an epic, an issue or an upload becomes: docs/<name>.md, its name made of the document's name in
    lower case, letters, digits and dashes, else the goal's id."""
    stem = re.sub(r"\.(md|markdown|mdx|txt)$", "", str(name or "").strip(), flags=re.IGNORECASE)
    slug = re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-")[:60].strip("-")
    return f"{NEW_FOLDER}/{slug or goal_id}.md"


def _new_file(goal: dict[str, Any], spec: dict[str, Any]) -> Lands:
    return Lands(
        goal_repos.item_repo(goal.get("repos") or []), new_path(str(spec.get("name") or ""), str(goal["id"])), True
    )


class Place(Protocol):
    """Where a goal's document lives."""

    async def read(self, goal: dict[str, Any], spec: dict[str, Any]) -> Read:
        """The document's current text. Raises Unreadable."""
        ...

    async def tell(self, goal: dict[str, Any], spec: dict[str, Any], text: str, who: str) -> bool:
        """Tells the place a review's findings, as `text`, a model's words through outbound.prepare, when the place
        takes them. Returns whether it was told."""
        ...

    def lands_in(self, goal: dict[str, Any], spec: dict[str, Any]) -> Lands:
        """The one file a fix of the document edits: the file itself, or a new docs/<name>.md in the goal's first
        repo."""
        ...


class File:
    """A file in one of the goal's repos, at its default branch's newest commit."""

    async def read(self, goal: dict[str, Any], spec: dict[str, Any]) -> Read:
        repo, path = str(spec.get("repo") or ""), str(spec.get("path") or "")
        host = code_hosts.of(work.current())
        try:
            # Read at the commit it names, so the text is that commit's even when another lands between the calls.
            sha = str((await host.head_commit(repo) or {}).get("sha") or "")
            found = await host.file(repo, path, ref=sha)
        except code_hosts.CodeHostError as err:
            raise Unreadable(f"{path} in {repo} could not be read: {err}") from err
        if not isinstance(found, dict) or found.get("type") != "file" or found.get("encoding") != "base64":
            raise Unreadable(f"{path} in {repo} is not a text file Muxxy can read")
        try:
            text = base64.b64decode(found.get("content") or "").decode("utf-8")
        except (ValueError, UnicodeDecodeError) as err:
            raise Unreadable(f"{path} in {repo} is not a text file: {err}") from err
        if not text.strip():
            raise Unreadable(f"{path} in {repo} is empty")
        commit = sha[:12]
        return Read(text[: specs.MAX_CHARS], f"{repo} {path} at commit {commit}" if commit else f"{repo} {path}")

    async def tell(self, goal: dict[str, Any], spec: dict[str, Any], text: str, who: str) -> bool:
        # A file's findings are on the goal page: a review changes nothing in the repo.
        return False

    def lands_in(self, goal: dict[str, Any], spec: dict[str, Any]) -> Lands:
        return Lands(str(spec.get("repo") or ""), str(spec.get("path") or ""), False)


class Issue:
    """An issue of the goal's tracker, whose description is the document."""

    def __init__(self, tracker: Any) -> None:
        self.tracker = tracker

    async def read(self, goal: dict[str, Any], spec: dict[str, Any]) -> Read:
        ref = str(spec.get("ref") or "")
        try:
            issue = await self.tracker.read(ref)
        except (TrackerError, ValueError) as err:
            raise Unreadable(f"{ref} could not be read: {err}") from err
        if not (issue.body or "").strip():
            raise Unreadable(f"{ref} has no description")
        when = f" as updated {issue.updated_at}" if issue.updated_at else ""
        return Read(issue.body[: specs.MAX_CHARS], f"{ref}{when}")

    async def tell(self, goal: dict[str, Any], spec: dict[str, Any], text: str, who: str) -> bool:
        ref = str(spec.get("ref") or "")
        signed = Provenance(COMMENT, goal=goal["id"], by=who)
        body = await outbound.for_tracker(text, ref, outbound.COMMENT, outbound.GENERATED, provenance=signed)
        # Not progress: a decision on the document, so it reaches every tracker, a router's included.
        return await post_decision(self.tracker, ref, body)

    def lands_in(self, goal: dict[str, Any], spec: dict[str, Any]) -> Lands:
        return _new_file(goal, spec)


class Upload:
    """A document uploaded with the goal: the text it was saved with."""

    async def read(self, goal: dict[str, Any], spec: dict[str, Any]) -> Read:
        return Read(str(spec.get("text") or ""), "the uploaded copy")

    async def tell(self, goal: dict[str, Any], spec: dict[str, Any], text: str, who: str) -> bool:
        return False

    def lands_in(self, goal: dict[str, Any], spec: dict[str, Any]) -> Lands:
        return _new_file(goal, spec)


def of(spec: dict[str, Any], tracker: Any) -> Place:
    """Where the specification lives, as its adapter. tracker: the goal's tracker (sweep.goal_tracker)."""
    if spec.get("source") == specs.FILE and spec.get("repo") and spec.get("path"):
        return File()
    if spec.get("source") == specs.ISSUE and spec.get("ref"):
        return Issue(tracker)
    return Upload()


def lives(spec: dict[str, Any]) -> specs.Lives:
    """Where the specification lives, as specs.save keeps it."""
    return specs.Lives(spec.get("source"), spec.get("repo"), spec.get("path"), spec.get("ref"))


async def refresh(goal: dict[str, Any], tracker: Any, who: str) -> tuple[dict[str, Any], str] | None:
    """Reads the goal's document where it lives and saves that text as its specification, with where it lives, so
    the review and the plan read one text. Returns the specification saved and where its text was read, or None for
    a goal with none.

    A new text keeps the specification's first author: who saved the document, not the reader who found it changed.

    Raises:
        Unreadable: The document could not be read where it lives. The specification is left as it was.
    """
    saved = await asyncio.to_thread(specs.of, goal["id"])
    if saved is None:
        return None
    spec: dict[str, Any] = saved
    read = await of(spec, tracker).read(goal, spec)
    if read.text != spec["text"]:

        def save() -> None:
            with db.session() as conn:
                specs.save(conn, goal["id"], spec["name"], read.text, spec.get("created_by") or who, lives(spec))

        await asyncio.to_thread(save)
        return {**spec, "text": read.text}, read.read_from
    return spec, read.read_from


def moved_to(conn: Any, goal_id: str, spec: dict[str, Any], lands: Lands, who: str) -> None:
    """Records that the goal's document is now the file its fix added, once that fix's pull request merged: an epic,
    an issue or an upload lives on as that file from here on. The text stays as saved until the next read of it."""
    specs.save(conn, goal_id, lands.path, str(spec["text"]), who, specs.Lives(specs.FILE, lands.repo, lands.path))
