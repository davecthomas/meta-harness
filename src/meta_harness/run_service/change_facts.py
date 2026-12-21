"""What a pull request on Muxxy's own repo changes, as the code host says it now: its commit, its files and which of
them only a sysadmin merges. Code works these out, never a model.

The gate before a merge (change_gate.py) and the task service's approval presses (tasks/approval_api.py) both read a
change here, so what an approver is shown is what the merge checks.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from meta_harness import code_hosts
from meta_harness.run_service import security_review
from meta_harness.tasks.approvals import Shown


@dataclass(frozen=True)
class Change:
    """A pull request as the code host has it now."""

    repo: str
    number: int
    base: str
    # open, draft, merged or closed.
    state: str
    shown: Shown

    @property
    def head(self) -> str:
        return self.shown.head_sha


def protected(paths: Iterable[str]) -> list[str]:
    """The paths among these that only a sysadmin merges (activities.HELD_PATHS)."""
    from meta_harness.run_service.activities import OPERATOR_MERGE_PATHS

    return sorted({path for path in paths if path.startswith(OPERATOR_MERGE_PATHS)})


async def read(pr_url: str) -> Change:
    """The pull request now. Its commit is read before and after its files, so the files are that commit's. A list as
    long as the code host gives at most may leave a protected file out, so it is held as one (activities.UNLISTED).

    Raises:
        code_hosts.CodeHostError: It cannot be read, or it got another commit while it was. Tried again, it is read
            at that commit.
    """
    from meta_harness.run_service.activities import UNLISTED

    repo, number = code_hosts.pr_number(pr_url)
    host = code_hosts.of()
    before = await host.read_pull_request(repo, number)
    files = await host.pull_request_files(repo, number)
    after = await host.read_pull_request(repo, number)
    if not before.head_sha or before.head_sha != after.head_sha:
        raise code_hosts.CodeHostError(f"pull request {number} on {repo} got a new commit while Muxxy read it")
    shown = Shown(pr_url, after.head_sha, tuple(files))
    held = protected(shown.paths) + ([UNLISTED] if len(files) >= security_review.MAX_FILES else [])
    return Change(repo, number, after.base, after.state, Shown(pr_url, after.head_sha, tuple(files), tuple(held)))


async def moved(change: Change, before: str, after: str) -> list[str] | None:
    """The files whose change in the pull request differs between two of its commits, wherever its lines moved to.
    None when either cannot be read whole (CodeHost.moved_files)."""
    return await code_hosts.of().moved_files(change.repo, change.base, before, after)
