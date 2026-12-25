"""What a change to Muxxy's own repo waits for, and the approval a person gave it (`tasks.approval`).

A Muxxy dev's change to Muxxy's own repo waits until someone who may approve it does (planner/change_authors.py). This
module keeps the wait, the approval and what ended it, one row for each task. `standing_for` is the one rule on whether
an approval still covers the change at the commit to be merged. run_service/change_gate.py asks it before every merge,
so nothing a workflow or a caller says stands in for an approval.

An approval holds while Muxxy brings in the base, resolves a conflict and fixes failed checks, as long as it stays
inside the files the approver read and touches no protected one. YOLO holds through whatever Muxxy's review changes. A
run an author asks for ends either, and so do a change to the issue's words and a push that was not Muxxy's (pushes.py).

approval_api.py has the presses. The comment of a change sent back is kept here for the people who read the task, and
no agent's prompt reads it.
"""

from collections.abc import Awaitable, Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, LiteralString

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness import db, errors
from meta_harness.planner import muxxy_devs
from meta_harness.tasks import pushes
from meta_harness.work import Work

# Nothing decided, waiting for a person, approved, sent back to its author, and merged.
OPEN, WAITING, SAID_YES, SENT_BACK, MERGED = "open", "waiting", "approved", "sent_back", "merged"
# What the approver was when they pressed: a sysadmin, a trusted Muxxy dev, the operator key, or the goal's own owner
# merging a change that needed nobody else.
SYSADMIN, TRUSTED_DEV, OPERATOR_KEY, OWNER = "sysadmin", "trusted", "operator_key", "owner"
# The approvers whose word covers a protected file.
AS_SYSADMIN = frozenset({SYSADMIN, OPERATOR_KEY})

KEEPS = Work.for_deployment("what a change to Muxxy's own repo waits for")
REWORDED = "The issue's words changed after it was approved."
NO_LONGER = "This change does not wait for an approval any more. Reload the page to see where it stands"


class ApprovalError(errors.NotNow, RuntimeError):
    """A press on a change that does not wait for it. The message says what to do."""


@dataclass(frozen=True)
class Shown:
    """What an approver is shown of a pull request: its commit, its files and which of them are protected."""

    pr_url: str
    head_sha: str
    # Each file's path, previous_path, status, additions and deletions.
    files: Sequence[dict[str, Any]] = ()
    protected: Sequence[str] = ()

    @property
    def paths(self) -> frozenset[str]:
        """Every path the change touches, a moved file's old path included."""
        return paths_of(self.files)


@dataclass(frozen=True)
class Approver:
    """Who pressed, and what they were."""

    who: str
    approved_as: str

    @property
    def sysadmin(self) -> bool:
        return self.approved_as in AS_SYSADMIN


@dataclass(frozen=True)
class Held:
    """Whether an approval covers a change now. why: when it does not, what ended it; "" when there was none.
    changed: the files that changed since it was given."""

    stands: bool
    why: str = ""
    changed: tuple[str, ...] = field(default=())


def paths_of(files: Iterable[dict[str, Any]]) -> frozenset[str]:
    """Every path these files name, a moved file's old path included."""
    return frozenset(str(path) for file in files for path in (file.get("path"), file.get("previous_path")) if path)


def get(conn: psycopg.Connection, task_id: str) -> dict[str, Any] | None:
    """The task's row, or None when its change never waited and was never approved here."""
    return for_tasks(conn, [task_id]).get(task_id)


def for_tasks(conn: psycopg.Connection, task_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    """The rows of these tasks, by task."""
    if not task_ids:
        return {}
    with db.step_as(conn, KEEPS), conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute("SELECT * FROM tasks.approval WHERE task_id = ANY(%s)", (list(task_ids),)).fetchall()
    return {row["task_id"]: row for row in rows}


def waited(row: dict[str, Any] | None, pr_url: str) -> bool:
    """Whether this pull request has waited for a person, so everyone who reads its task was told that it does, and
    why. Before that only whoever may approve it is told (approval_api.py)."""
    return row is not None and row["pr_url"] == pr_url and row["waits_since"] is not None


def _locked(conn: psycopg.Connection, task_id: str) -> dict[str, Any]:
    """The task's row here, made when it has none, held until the caller's transaction ends. A press takes the task's
    own row before it (store.hold, store.requeue)."""
    conn.execute("INSERT INTO tasks.approval (task_id) VALUES (%s) ON CONFLICT (task_id) DO NOTHING", (task_id,))
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute("SELECT * FROM tasks.approval WHERE task_id = %s FOR UPDATE", (task_id,)).fetchone()
    assert row is not None
    return row


def _show(conn: psycopg.Connection, task_id: str, shown: Shown) -> None:
    """Keeps what the approver is shown. A new pull request is a new change, which has not waited and which nobody has
    sent back."""
    kept = [
        {key: file.get(key) for key in ("path", "previous_path", "status", "additions", "deletions")}
        for file in shown.files
    ]
    conn.execute(
        "UPDATE tasks.approval SET pr_url = %s, head_sha = %s, files = %s, protected_files = %s, "
        "sent_back_at = CASE WHEN pr_url = %s THEN sent_back_at END, "
        "waits_since = CASE WHEN pr_url = %s THEN waits_since END, updated_at = now() WHERE task_id = %s",
        (
            shown.pr_url,
            shown.head_sha,
            Jsonb(kept),
            list(shown.protected),
            shown.pr_url,
            shown.pr_url,
            task_id,
        ),
    )


def wait(
    conn: psycopg.Connection,
    task_id: str,
    needs: str,
    why: str,
    authors: Collection[str],
    shown: Shown,
    ended: str = "",
    changed: Sequence[str] = (),
) -> bool:
    """Puts the change to wait for its approver, with what they are shown. ended: why an approval it had no longer
    covers it, and changed: the files that changed since. Returns whether it is a new wait: the same change waiting
    for the same person at the same commit is not."""
    with db.step_as(conn, KEEPS):
        row = _locked(conn, task_id)
        same = (row["state"], row["pr_url"], row["head_sha"], row["needs"]) == (
            WAITING,
            shown.pr_url,
            shown.head_sha,
            needs,
        )
        _show(conn, task_id, shown)
        conn.execute(
            "UPDATE tasks.approval SET state = %s, needs = %s, why = %s, authors = %s, "
            "waits_since = CASE WHEN state = %s AND pr_url = %s THEN COALESCE(waits_since, now()) ELSE now() END "
            "WHERE task_id = %s",
            (WAITING, needs, why, sorted(authors), WAITING, shown.pr_url, task_id),
        )
        if ended:
            _end(conn, task_id, ended, changed)
        return not same


def begin(conn: psycopg.Connection, task_id: str, needs: str, why: str, authors: Collection[str], shown: Shown) -> None:
    """Puts a change nothing was decided on to wait, as its approver presses on it before its review passed: from then
    on its author is told that it waits, and closing it counts as closing any other that does."""
    with db.step_as(conn, KEEPS):
        row = _locked(conn, task_id)
        if row["state"] == OPEN or row["pr_url"] != shown.pr_url:
            wait(conn, task_id, needs, why, authors, shown)


def approve(
    conn: psycopg.Connection,
    task_id: str,
    approver: Approver,
    shown: Shown,
    words: str,
    needs: str = "",
    why: str = "",
    authors: Collection[str] = (),
    yolo: bool = False,
) -> None:
    """Records an approval of the change as it was shown. words: a hash of the issue's words as the approver's
    decision found them. needs, why, authors: what the change waited for, "" when it needed nobody."""
    with db.step_as(conn, KEEPS):
        _locked(conn, task_id)
        _show(conn, task_id, shown)
        conn.execute(
            "UPDATE tasks.approval SET state = %s, needs = %s, why = %s, authors = %s, approved_by = %s, "
            "approved_as = %s, yolo = %s, approved_at = now(), approved_head = %s, approved_paths = %s, "
            "approved_words = %s, ended_at = NULL, ended_why = '', changed_since = '{}', "
            "round_asked_at = CASE WHEN %s THEN now() ELSE round_asked_at END WHERE task_id = %s",
            (
                SAID_YES,
                needs,
                why,
                sorted(authors),
                approver.who.strip().lower(),
                approver.approved_as,
                yolo,
                shown.head_sha,
                sorted(shown.paths),
                words,
                yolo,
                task_id,
            ),
        )


def refresh(conn: psycopg.Connection, task_id: str, shown: Shown) -> None:
    """Shows the approver the pull request as it is now, for a change that waits and got a commit since."""
    with db.step_as(conn, KEEPS):
        _locked(conn, task_id)
        _show(conn, task_id, shown)


def ask_round(conn: psycopg.Connection, task_id: str) -> None:
    """An approver asked for a new review round of the change that waits. It waits again once the round is done."""
    with db.step_as(conn, KEEPS):
        _locked(conn, task_id)
        conn.execute(
            "UPDATE tasks.approval SET round_asked_at = now(), updated_at = now() WHERE task_id = %s", (task_id,)
        )


def send_back(conn: psycopg.Connection, task_id: str, who: str, comment: str, shown: Shown) -> None:
    """An approver sent the change that waits back to its author, with why.

    Raises:
        ApprovalError: It does not wait any more: someone approved it or sent it back since the press was made.
    """
    with db.step_as(conn, KEEPS):
        row = _locked(conn, task_id)
        if row["state"] != WAITING or row["pr_url"] != shown.pr_url:
            raise ApprovalError(NO_LONGER)
        _show(conn, task_id, shown)
        conn.execute(
            "UPDATE tasks.approval SET state = %s, sent_back_at = now(), sent_back_by = %s, sent_back_comment = %s "
            "WHERE task_id = %s",
            (SENT_BACK, who, comment, task_id),
        )


def _end(conn: psycopg.Connection, task_id: str, why: str, changed: Sequence[str] = ()) -> None:
    conn.execute(
        "UPDATE tasks.approval SET ended_at = now(), ended_why = %s, changed_since = %s, updated_at = now() "
        "WHERE task_id = %s AND approved_at IS NOT NULL AND ended_at IS NULL",
        (why, sorted(changed), task_id),
    )


def end(conn: psycopg.Connection, task_id: str, why: str) -> bool:
    """Ends the task's approval, as when an author asks for a run: the change waits again before it merges. Returns
    whether there was one to end."""
    with db.step_as(conn, KEEPS):
        row = conn.execute("SELECT state FROM tasks.approval WHERE task_id = %s FOR UPDATE", (task_id,)).fetchone()
        if row is None:
            return False
        stood = _stood(conn, task_id)
        _end(conn, task_id, why)
        conn.execute(
            "UPDATE tasks.approval SET state = %s WHERE task_id = %s AND state = ANY(%s)",
            (OPEN, task_id, [SAID_YES, MERGED]),
        )
        return stood


def _stood(conn: psycopg.Connection, task_id: str) -> bool:
    row = conn.execute(
        "SELECT approved_at IS NOT NULL AND ended_at IS NULL FROM tasks.approval WHERE task_id = %s", (task_id,)
    ).fetchone()
    return bool(row and row[0])


def left(conn: psycopg.Connection, task_id: str) -> dict[str, Any] | None:
    """The change that waited is closed, or its task starts over. Returns the row of a change that was waiting, for
    its author's record, and None for any other."""
    with db.step_as(conn, KEEPS):
        row = get(conn, task_id)
        if row is None:
            return None
        _end(conn, task_id, "Its task was closed or started over.")
        conn.execute("UPDATE tasks.approval SET state = %s, updated_at = now() WHERE task_id = %s", (OPEN, task_id))
        return row if row["state"] == WAITING else None


def merged(conn: psycopg.Connection, task_id: str, pr_url: str) -> None:
    """The change merged. A YOLO goes on to cover the pull request that repairs this one's merge commit."""
    with db.step_as(conn, KEEPS):
        conn.execute(
            "UPDATE tasks.approval SET state = %s, pr_url = %s, updated_at = now() WHERE task_id = %s",
            (MERGED, pr_url, task_id),
        )


def steer(conn: psycopg.Connection, task_id: str, who: str) -> None:
    """Keeps that this person's own words went to a fix run of the task, so they are an author of its change."""
    with db.step_as(conn, KEEPS):
        _locked(conn, task_id)
        conn.execute(
            "UPDATE tasks.approval SET steered_by = (SELECT array_agg(DISTINCT name) FROM "
            "unnest(steered_by || %s::text[]) AS name), updated_at = now() WHERE task_id = %s",
            ([who.strip().lower()], task_id),
        )


def hand_back(conn: psycopg.Connection, task_id: str, why: str) -> bool:
    """A YOLO could not finish: Muxxy's review ended without passing the change, so it waits for the sysadmin again.
    Returns whether there was one."""
    with db.step_as(conn, KEEPS):
        row = conn.execute("SELECT state FROM tasks.approval WHERE task_id = %s FOR UPDATE", (task_id,)).fetchone()
        if row is None or not is_yolo(get(conn, task_id)):
            return False
        _end(conn, task_id, why)
        conn.execute(
            "UPDATE tasks.approval SET state = %s, needs = %s, waits_since = now() WHERE task_id = %s",
            (WAITING, SYSADMIN, task_id),
        )
        return True


def pressed_by_sysadmin(row: dict[str, Any] | None, pr_url: str) -> bool:
    """Whether a sysadmin asked for the merge of exactly this pull request and nothing ended that since."""
    return bool(
        row
        and row["approved_at"]
        and row["ended_at"] is None
        and row["state"] == SAID_YES
        and row["pr_url"] == pr_url
        and row["approved_as"] in AS_SYSADMIN
    )


def is_yolo(row: dict[str, Any] | None) -> bool:
    """Whether a sysadmin's YOLO is the task's approval now, so Muxxy's review decides what a person would."""
    return bool(
        row
        and row["yolo"]
        and row["approved_at"]
        and row["ended_at"] is None
        and row["approved_as"] in AS_SYSADMIN
        and row["state"] in (SAID_YES, MERGED)
    )


def round_asked_after(task_id: str, reviewed_at: datetime | None) -> bool:
    """Whether an approver asked for a new review round after this review ended (asked_after), read now."""
    if not muxxy_devs.holds_changes():
        return False
    with db.session(KEEPS, autocommit=True) as conn:
        return asked_after(get(conn, task_id), reviewed_at)


def asked_after(row: dict[str, Any] | None, reviewed_at: datetime | None, before: datetime | None = None) -> bool:
    """Whether an approver asked for a new review round after this review ended, by the task's row, so it does not stand
    in for the round. A review whose time is not known does not either. before: leaves out one asked for from then
    on."""
    asked = row["round_asked_at"] if row else None
    if asked is None or (before is not None and asked >= before):
        return False
    return reviewed_at is None or reviewed_at <= asked


async def standing_for(
    row: dict[str, Any] | None,
    now: Shown,
    words: str,
    may_still: bool,
    pushed: Callable[[str], Awaitable[bool]],
    moved: Callable[[str, str], Awaitable[list[str] | None]],
    protected: Callable[[Iterable[str]], Collection[str]],
) -> Held:
    """Whether the task's approval covers its pull request as it is now. It fails closed: what cannot be read is
    taken as changed.

    now: the pull request at the commit to be merged. words: a hash of the issue's words now. may_still: whether the
    approver may approve this change now. pushed(since): whether every push since that commit was Muxxy's own, or
    since the branch's start for "". moved(before, after): the files whose change differs between two commits of the
    pull request, None when they cannot be read. protected(paths): those only a sysadmin merges."""
    if row is None or row["approved_at"] is None:
        return Held(False)
    if row["ended_at"] is not None:
        return Held(False, row["ended_why"], tuple(row["changed_since"]))
    if row["state"] not in (SAID_YES, MERGED):
        return Held(False)
    if not may_still:
        who = row["approved_by"] or "Its approver"
        if not row["needs"]:
            # They asked for the merge of a change that waited for nobody then.
            return Held(False, f"{who} asked for the merge, and someone else has to approve it first.")
        return Held(False, f"{who} may no longer approve it.")
    if words != row["approved_words"]:
        return Held(False, REWORDED)
    if row["yolo"] and row["approved_as"] not in AS_SYSADMIN:
        return Held(False, "Only a sysadmin can press YOLO.")
    # A YOLO that merged goes on to the pull request that repairs its merge commit. No other approval covers a second.
    if row["state"] == MERGED and not row["yolo"] or row["state"] == SAID_YES and now.pr_url != row["pr_url"]:
        return Held(False, "It has another pull request since it was approved.")
    if now.head_sha == row["approved_head"]:
        return Held(True)
    own = await pushed(row["approved_head"] if now.pr_url == row["pr_url"] else pushes.NEW_BRANCH)
    if row["yolo"] and own:
        return Held(True)
    found = await moved(row["approved_head"], now.head_sha)
    if not own:
        why = "Someone pushed to its branch on GitHub, outside Muxxy, after it was approved."
        return Held(False, why, tuple(sorted(found or ())))
    if found is None:
        return Held(False, "It has new commits since it was approved, and Muxxy could not read what they changed.")
    # A file the update moved is known by both its paths.
    touched = set(found) | {str(f["previous_path"]) for f in now.files if f.get("previous_path") and f["path"] in found}
    if (touched | now.paths) - set(row["approved_paths"]):
        changed = touched | (now.paths - set(row["approved_paths"]))
        return Held(False, "Muxxy changed files the approver had not read.", tuple(sorted(changed)))
    if protected(touched):
        return Held(False, "Muxxy changed a protected file after it was approved.", tuple(sorted(touched)))
    return Held(True)


# The columns of an approval that another package's query joins: the query puts this where the table's name would be, and
# each name in it stays when the table changes.
APPROVALS_TO_JOIN: LiteralString = "SELECT task_id, steered_by FROM tasks.approval"
