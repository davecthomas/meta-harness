"""A specification loaded with a goal, which its planning task breaks down into tasks.

    GET /v1/goals/{id}/spec   the goal's specification: its name, its text and where it lives

A goal is usually planned over issues someone wrote. This is for work that has none yet: the operator loads a
product requirements document, a design document or the like when creating the goal, and the planning task
reads it as the source for what to build. It decomposes all of it into tasks sized for one pull request each,
and the plan is reviewed and approved as any other. On approval the plan's tasks are created under one epic
that stands for the whole, unless the goal turned that off (epics.py).

The specification is text: Markdown or plain. It is kept as loaded, one per goal. It is written by whoever
creates the goal, a signed-in operator, and is still data in the planning prompt, not instructions to the
planning agent.

Beside its text it keeps where the document lives (`Lives`): a file in one of the goal's repos, with the repo and
its path; an issue of the goal's tracker, with its ref; or an upload. One saved before that was kept has no
source, and counts as an upload.

A specification is sent as `SpecIn`, to the create route and to the draft from a specification (spec_draft.py),
and both check it with `check`.

Registered by the planner service's create_app.
"""

from meta_harness import errors
from meta_harness import spoken
from meta_harness import prompts
from dataclasses import dataclass
from typing import Any, Callable, Literal

import psycopg
from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from meta_harness import db
from meta_harness.planner import goal_types
from meta_harness.planner.tracker import task_text

# The most a specification holds. Longer than this is several goals' worth of work.
MAX_CHARS = 200_000
# The most of it a planning prompt carries, unless the planning configuration's spec_chars says otherwise.
PROMPT_CHARS = 60_000
# The files a specification may be: Markdown or text (spec_files.py lists and reads them).
EXTENSIONS = (".md", ".markdown", ".mdx", ".txt")
# Where a specification lives: a file in one of the goal's repos, an issue of its tracker, or an upload.
Source = Literal["file", "issue", "upload"]
FILE: Source = "file"
ISSUE: Source = "issue"
UPLOAD: Source = "upload"


@dataclass(frozen=True)
class Lives:
    """Where a goal's specification lives. source: None for one saved before the source was kept, which counts as
    an upload. repo and path: the file's, for a file. ref: the issue's, for an issue."""

    source: Source | None = None
    repo: str | None = None
    path: str | None = None
    ref: str | None = None


# A specification that is neither its text nor an issue's ref, or both.
ONE_OF_TWO = (
    "a specification is its text, with a name, an issue's ref such as jira:PROJ-12, or a file's repo and path: "
    "send one of the three"
)
# A specification whose source does not match the rest of what was sent.
SOURCE_MISMATCH = (
    "The specification's source does not match the rest of it. Send file with the repo and the path, or with the repo "
    "and the text, issue with the ref, or upload with the text. Or leave out the source and the repo."
)


class SpecIn(BaseModel):
    """A goal's specification, one of two ways: a document's text, with its name, or an issue of the goal's
    tracker by ref (a Jira epic), whose description is the specification."""

    # What the document is called: its file name, or a title, and for a file in a repo its path. Left out for an
    # issue: its key and title.
    name: str | None = Field(default=None, max_length=200)
    # Its text, as Markdown or plain text.
    text: str | None = Field(default=None, min_length=1, max_length=MAX_CHARS)
    # The issue that holds it, as jira:PROJ-12. The plan's tasks are created under that issue.
    ref: str | None = Field(default=None, min_length=1, max_length=200)
    # Where the document lives: a file in one of the goal's repos, sent with its repo; an issue, sent by ref; or an
    # upload. Left out: an issue when a ref is sent, else not known, which counts as an upload (Lives).
    source: Source | None = None
    # The repo that holds the file, for a file.
    repo: str | None = Field(default=None, min_length=1, max_length=200)
    # The file's path in that repo, to have it read there: sent with source file and the repo, and with no text.
    path: str | None = Field(default=None, min_length=1, max_length=500)


def check(spec: SpecIn) -> None:
    """Refuses a specification that is not one of the two ways, or whose source does not match the rest of it:
    a file comes with its repo and its text, an issue with its ref, and an upload with its text. One sent with no
    source names no repo.

    A file may also be sent by reference: source file, its repo and its path, with no text.

    Raises:
        YoursToFix: What is wrong with the specification, and what to send.
    """
    if [spec.text, spec.ref, spec.path].count(None) != 2:
        raise errors.YoursToFix(ONE_OF_TWO)
    if spec.path is not None and (spec.source != FILE or spec.repo is None):
        raise errors.YoursToFix(SOURCE_MISMATCH)
    sent_as_issue = spec.source is not None and (spec.source == ISSUE) != (spec.ref is not None)
    if sent_as_issue or (spec.source == FILE) != (spec.repo is not None):
        raise errors.YoursToFix(SOURCE_MISMATCH)


def file_path(path: str) -> str | None:
    """The path of a file in a repo that a specification may be, as the read of one takes it: no leading slash, no
    `..` and a Markdown or text extension. None for any other."""
    path = path.strip().lstrip("/")
    if ".." in path.split("/") or not path.lower().endswith(EXTENSIONS):
        return None
    return path


def by_path(spec: SpecIn) -> bool:
    """Whether the specification names a file to be read in a repo, rather than carrying its text."""
    return spec.path is not None


def repo_named(repo: str | None, names: list[str]) -> str | None:
    """The goal's repo a specification names, spelled as the goal spells it, or None when it names none of them."""
    return next((name for name in names if name.lower() == str(repo).strip().lower()), None)


def file_lives(spec: SpecIn, names: list[str]) -> Lives:
    """Where a specification sent as text lives: the file it was read from, in the repo as the goal names it, or an
    upload. A file whose repo the goal does not name, or whose path the read of a file would refuse (file_path), is
    kept as an upload, the copy it was sent, so Muxxy never reads or changes a file the goal does not name for it.
    One sent with no source keeps none."""
    if spec.source != FILE:
        return Lives(spec.source)
    repo = repo_named(spec.repo, names)
    path = file_path(spec.name or "")
    if repo is None or path is None:
        return Lives(UPLOAD)
    return Lives(FILE, repo=repo, path=path)


def save(conn: psycopg.Connection, goal_id: str, name: str, body: str, who: str, lives: Lives) -> None:
    """Keeps the goal's specification and where it lives, in place of one it had. Every caller says where it lives,
    so a new text never keeps the place of the one it replaces."""
    with conn.transaction():
        conn.execute(
            "INSERT INTO planner.goal_spec (goal_id, name, body, created_by, source, repo, path, ref) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (goal_id) DO UPDATE SET name = EXCLUDED.name, body = EXCLUDED.body, "
            "created_by = EXCLUDED.created_by, created_at = now(), source = EXCLUDED.source, "
            "repo = EXCLUDED.repo, path = EXCLUDED.path, ref = EXCLUDED.ref",
            (goal_id, name, body, who, lives.source, lives.repo, lives.path, lives.ref),
        )


def get(conn: psycopg.Connection, goal_id: str) -> dict[str, Any] | None:
    """The goal's specification and where it lives, or None when it has none. One saved before its source was
    kept is an upload."""
    row = conn.execute(
        "SELECT name, body, created_by, created_at, source, repo, path, ref FROM planner.goal_spec WHERE goal_id = %s",
        (goal_id,),
    ).fetchone()
    if row is None:
        return None
    return {
        "name": row[0],
        "text": row[1],
        "created_by": row[2],
        "created_at": row[3].isoformat(),
        "source": row[4] or UPLOAD,
        "repo": row[5],
        "path": row[6],
        "ref": row[7],
    }


def summary(conn: psycopg.Connection, goal_id: str) -> dict[str, Any] | None:
    """The specification's name and length, for a goal's own record: its text is read apart."""
    row = conn.execute("SELECT name, length(body) FROM planner.goal_spec WHERE goal_id = %s", (goal_id,)).fetchone()
    return {"name": row[0], "chars": row[1]} if row else None


def of(goal_id: str) -> dict[str, Any] | None:
    """The goal's specification, read on a connection of its own."""
    with db.session(autocommit=True) as conn:
        return get(conn, goal_id)


def from_text(conn: psycopg.Connection, goal: dict[str, Any]) -> bool:
    """Whether a saved goal plans from text, so it needs no open issue to plan: its type is a spec goal, which breaks
    its specification down, or a describe goal, which drafts its own issues (goal_types.FROM_TEXT). Its first planning
    run and the wait of a goal saved with Start after both ask this one rule.

    The type the goal stores wins over its fields: a goal stored as an issues goal plans from issues whatever its
    modality, and one stored as a spec goal plans from its specification. The two agree because the type is worked out
    from those fields once, as the goal is saved (goal_types.for_new), and no route changes a goal's modality, its
    specification or its watch after that. A route that does must store the type its new fields make."""
    return goal_types.of(conn, goal) in goal_types.FROM_TEXT


def prompt_block(spec: dict[str, Any], chars: int = PROMPT_CHARS) -> str:
    """The planning prompt's block for a goal's specification (config/prompts/plan-goal-spec.txt): what it is
    for, then its text between markers, and the blank line that ends it. The text goes in as an issue's does
    (task_text): no HTML comment, and no line shaped like a marker."""
    body = task_text(spec["text"]).strip()
    cut = len(body) > chars
    return (
        prompts.render(
            "plan-goal-spec",
            name=spec["name"],
            cut=prompts.render("plan-goal-spec-cut", chars=str(chars)).text + "\n" if cut else "",
            body=body[:chars] + (" [cut]" if cut else ""),
        ).text
        + "\n\n"
    )


def register(app: FastAPI, operator: Callable[..., str], load: Callable[[str], dict]) -> None:
    """Adds the route. load(goal_id) reads the goal or answers 404."""

    @app.get(
        "/v1/goals/{goal_id}/spec",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "The route returns the specification's text, which can't be said. Open the spec on the goal's page."
            )
        ),
    )
    def read_spec(goal_id: str, who: str = Depends(operator)) -> dict:
        """The specification the goal was created with: its name, its text and where it lives."""
        load(goal_id)
        spec = of(goal_id)
        if spec is None:
            raise errors.NotThere("this goal was created without a specification")
        return spec
