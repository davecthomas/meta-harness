"""The fix of a goal's document, as the run service meets its task (planner/document_improve.py).

Two things differ from any other task's run, and both are the control plane's, never the run's:

- For an epic, an issue or an upload, the pull request adds the document as a new file. Before the task's first run,
  `add_first` commits the document as Muxxy read it, so the pull request's first commit holds it and its second the
  fixes the run makes.
- Muxxy merges a document's fix only when its pull request changes the document alone (`held`), at every level of
  autonomy. One that changes another file waits on its owner, whose Merge on the task's page merges it.

Each reads the fix's row by its task, as the planner wrote it (planner.document_fix).
"""

import asyncio
from pathlib import Path

from meta_harness import code_hosts, db
from meta_harness.run_service import provenance, security_review

# The words a merge held for the document fix's owner starts with: the run records the kind `improve_held`
# (run_service/workflows.py), and the Task Manager asks a person at every level (supervisor/rules.py).
IMPROVE_HELD = "held for its owner"


def may_be(task_type: str) -> bool:
    """Whether a task of this type may be a document's fix, whose row says for sure: a docs task, or one whose request
    names no type, as a request from the run workflow of a worker from before the type was passed names none during a
    deploy. The type is a hint that spares any other task's run a read of the table, never the answer."""
    return task_type in ("docs", "")


def seeded(task_id: str) -> tuple[str, str] | None:
    """For the task of a fix that adds the document as a new file: its path and the text its first commit holds.
    None for any other task."""
    if not task_id:
        return None
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT path, seed FROM planner.document_fix WHERE task_id = %s AND seed IS NOT NULL LIMIT 1", (task_id,)
        ).fetchone()
    return (str(row[0]), str(row[1])) if row else None


def only_file(task_id: str) -> str | None:
    """For the task of a document's fix: the one file its pull request may change and still be merged by Muxxy.
    None for any other task."""
    if not task_id:
        return None
    with db.session(autocommit=True) as conn:
        row = conn.execute("SELECT path FROM planner.document_fix WHERE task_id = %s LIMIT 1", (task_id,)).fetchone()
    return str(row[0]) if row else None


async def add_first(task_id: str, run_id: str, workspace: Path, git_dir: Path) -> bool:
    """Commits the document as Muxxy read it in the clone of a fix task's first run, for a fix that adds it as a new
    file. Returns whether the task is one. Raises code_hosts.CodeHostError when the file is there with other text."""
    found = await asyncio.to_thread(seeded, task_id)
    if found is None:
        return False
    path, text = found
    signed = provenance.Provenance(provenance.COMMIT, task=task_id, run=run_id)
    message = provenance.commit_message(f"Add {path} as Muxxy read it", signed)
    await code_hosts.of().add_first(workspace, git_dir, path, text if text.endswith("\n") else text + "\n", message)
    return True


async def held(task_id: str, repo: str, number: int) -> str:
    """Why Muxxy may not merge the pull request of a document's fix, or "" when it may: it changes another file
    besides the document, or more files than GitHub lists. "" for any other task."""
    only = await asyncio.to_thread(only_file, task_id)
    if only is None:
        return ""
    files = await code_hosts.of().pull_request_files(repo, number)
    paths = {p for f in files for p in (f.get("path"), f.get("previous_path")) if p}
    # GitHub lists only so many: the rest may change anything.
    return _why(only, paths, len(files) >= security_review.MAX_FILES)


async def held_local(task_id: str, repo: str, base: str, head_sha: str) -> str:
    """held, for a local bare repo's branch, which merges with no pull request (code_hosts.merge_local): the same
    rule, at every level of autonomy."""
    only = await asyncio.to_thread(only_file, task_id)
    if only is None:
        return ""
    return _why(only, set(await code_hosts.local_changed(repo, base, head_sha)), False)


def _why(only: str, paths: set[str], unlisted: bool) -> str:
    """Why a fix of the document at `only` that changes `paths` is held for its owner, or "" when it changes the
    document alone. unlisted: the code host lists only some of its files."""
    others = sorted(paths - {only})
    if unlisted:
        shown = "more files than GitHub lists"
    elif not others:
        return ""
    else:
        shown = ", ".join(others[:5]) + (f" and {len(others) - 5} more" if len(others) > 5 else "")
    return (
        f"{IMPROVE_HELD}: it fixes the document {only} and changes {shown} too. Muxxy merges a document's fix only "
        "when it changes the document alone. Read the change, then use Merge on the task's page."
    )
