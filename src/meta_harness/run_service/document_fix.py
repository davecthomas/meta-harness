"""The fix of a goal's document, as the run service meets its task (planner/document_improve.py).

The task is a document's fix by its kind (kinds.DOCUMENT_FIX), and its request carries the one file it edits, its
task's one path (TaskSpec.only_path). Two things differ from any other task's run, and both are the control plane's,
never the run's:

- For an epic, an issue or an upload, the pull request adds the document as a new file. Before the task's first run,
  `add_first` commits the document as Muxxy read it, the task's seed, so the pull request's first commit holds it and
  its second the fixes the run makes.
- Muxxy merges a document's fix only when its pull request changes the document alone (`held`), at every level of
  autonomy. One that changes another file waits on its owner, whose Merge on the task's page merges it.

A run workflow that started before every task stored its kind sends none: its fix's row says, as the planner wrote
it (`path_of`, `seed_of`, tests/test_compat.py LEGACY).
"""

import asyncio
from pathlib import Path

from meta_harness import clients, code_hosts, db
from meta_harness.run_service import provenance, security_review
from meta_harness.tasks import kinds
from meta_harness.tasks.client import TaskClient

# The words the detail of a merge held for the document's owner starts with (MergeResult.held is
# failures.HELD_IMPROVE). The workflow reads them only in a merge's answer from before `held` was sent
# (workflows.held_of).
HELD_WORDS = "held for its owner"


def path_of(task_id: str, kind: str | None, only_path: str, task_type: str) -> str | None:
    """The one file a document's fix edits, which its pull request may change alone and still be merged by Muxxy: ""
    for a fix that names no one file, whose pull request is always held (`held`), and None for any other task. kind and
    only_path: as the request carries them; kind None from a run workflow that started before every task stored its
    kind, whose type and fix's row say (`_before_kinds`)."""
    if kind is not None:
        return only_path if kind == kinds.DOCUMENT_FIX else None
    found = _before_kinds(task_id, task_type)
    return found[0] if found else None


def seed_of(task_id: str, kind: str | None, only_path: str, task_type: str) -> tuple[str, str] | None:
    """For a document's fix that adds the document as a new file: its path and the text its first commit holds, the
    task's seed. None for any other task. A run workflow from before every task stored its kind has its fix's row
    say.

    Raises:
        TaskApiError: The Task API would not give the task.
    """
    if kind is None:
        found = _before_kinds(task_id, task_type)
        return (found[0], found[1]) if found and found[1] is not None else None
    if kind != kinds.DOCUMENT_FIX or not only_path or not task_id:
        return None
    seed = _tasks().seed(task_id)
    return (only_path, str(seed)) if seed is not None else None


def _tasks() -> TaskClient:
    return clients.tasks(strict=True)


def _before_kinds(task_id: str, task_type: str) -> tuple[str, str | None] | None:
    """For a run workflow that started before every task stored its kind (tests/test_compat.py LEGACY): the path and
    seed of the document fix whose task it is, read from the fix's row as the planner wrote it, or None. Only a docs
    task may be one, or a request that names no type, from a workflow from before the type was sent."""
    if not task_id or task_type not in ("docs", ""):
        return None
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT path, seed FROM planner.document_fix WHERE task_id = %s LIMIT 1", (task_id,)
        ).fetchone()
    return (str(row[0]), None if row[1] is None else str(row[1])) if row else None


async def add_first(
    task_id: str, run_id: str, workspace: Path, git_dir: Path, kind: str | None, only_path: str, task_type: str
) -> bool:
    """Commits the document as Muxxy read it in the clone of a fix task's first run, for a fix that adds it as a new
    file. Returns whether the task is one. Raises code_hosts.CodeHostError when the file is there with other text."""
    found = await asyncio.to_thread(seed_of, task_id, kind, only_path, task_type)
    if found is None:
        return False
    path, text = found
    signed = provenance.Provenance(provenance.COMMIT, task=task_id, run=run_id)
    message = provenance.commit_message(f"Add {path} as Muxxy read it", signed)
    await code_hosts.of().add_first(workspace, git_dir, path, text if text.endswith("\n") else text + "\n", message)
    return True


async def held(only: str, repo: str, number: int) -> str:
    """Why Muxxy may not merge the pull request of the fix of the document at `only`, or "" when it may: it changes
    another file besides the document, or more files than GitHub lists."""
    files = await code_hosts.of().pull_request_files(repo, number)
    paths = {p for f in files for p in (f.get("path"), f.get("previous_path")) if p}
    # GitHub lists only so many: the rest may change anything.
    return _why(only, paths, len(files) >= security_review.MAX_FILES)


async def held_local(only: str, repo: str, base: str, head_sha: str) -> str:
    """held, for a local bare repo's branch, which merges with no pull request (code_hosts.merge_local): the same
    rule, at every level of autonomy."""
    return _why(only, set(await code_hosts.local_changed(repo, base, head_sha)), False)


def _why(only: str, paths: set[str], unlisted: bool) -> str:
    """Why a fix of the document at `only` that changes `paths` is held for its owner, or "" when it changes the
    document alone. only "": the fix names no one file, so nothing tells which change is the document's. unlisted: the
    code host lists only some of its files."""
    if not only:
        return (
            f"{HELD_WORDS}: it fixes the goal's document but does not name the document's file. Muxxy merges a "
            "document's fix only when it changes the document alone. Read the change, then use Merge on the task's page."
        )
    others = sorted(paths - {only})
    if unlisted:
        shown = "more files than GitHub lists"
    elif not others:
        return ""
    else:
        shown = ", ".join(others[:5]) + (f" and {len(others) - 5} more" if len(others) > 5 else "")
    return (
        f"{HELD_WORDS}: it fixes the document {only} and changes {shown} too. Muxxy merges a document's fix only "
        "when it changes the document alone. Read the change, then use Merge on the task's page."
    )
