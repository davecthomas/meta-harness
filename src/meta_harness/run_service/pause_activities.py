"""Keeping the work of a coding or fix run that stopped before it finished, so the next run goes on from it.

Two kinds of stop keep a run's work. A run whose goal was paused stops after its current turn. A run that failed on
something that was not the work's (supervisor/failures.py goes_on) is gone with its task's workflow, and the task's
retry keeps its work as the next workflow starts. Either way the run's sandbox has ended, and the pi session in it.
Its workspace and git directory stay in the task's run folder, so its work is kept there as a commit that is never
pushed. The next run goes on from that commit through `from_run`, the way a security fix goes on from the run a
review did not pass (code_hosts.of().clone's `onto`): it gets the work uncommitted, on the commit before it.
"""

from temporalio import activity
from temporalio.exceptions import ApplicationError

from meta_harness.run_service import sandbox
from meta_harness import code_hosts
from meta_harness.run_service.shared import ref_for

# The message of the commit that keeps a run's work. It is never pushed.
KEPT_MESSAGE = "Work of a run paused with its goal"


@activity.defn
async def keep_paused_work(run_id: str) -> bool:
    """Commits whatever the run changed in its workspace, without pushing it. Returns whether the run's work is kept
    that way: a run that changed nothing gives the next run nothing to go on from, and neither does one whose clone
    never finished, whose workspace may lack the repository's files. A run kept already counts, so a retry of this
    activity, or a task retried a second time before its next run started, finds the work it kept."""
    ref = ref_for(activity.info().workflow_id or "")
    workspace, git_dir = sandbox.workspace_for(ref, run_id), sandbox.git_dir_for(ref, run_id)
    if not (git_dir / code_hosts.CLONE_DONE).is_file():
        return False
    try:
        await code_hosts.run_git(git_dir, workspace, "add", "--all")
        if not await code_hosts.run_git(git_dir, workspace, "status", "--porcelain"):
            return await code_hosts.run_git(git_dir, workspace, "log", "-1", "--format=%s") == KEPT_MESSAGE
        await code_hosts.run_git(
            git_dir,
            workspace,
            "-c",
            f"user.name={code_hosts.COMMIT_NAME}",
            "-c",
            f"user.email={code_hosts.COMMIT_EMAIL}",
            "commit",
            "--quiet",
            "--message",
            KEPT_MESSAGE,
        )
    except code_hosts.CodeHostError as err:
        raise ApplicationError(str(err), type="CodeHostError", non_retryable=not err.retryable) from err
    return True
