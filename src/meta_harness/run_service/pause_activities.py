"""Keeping the work of a coding or fix run that stopped because its goal was paused.

A paused run stops after its current turn. Its sandbox ends with it, and the pi session in it. Its workspace and
git directory stay in the task's run folder, so its work is kept there as a commit that is never pushed. On
resume, the next run goes on from that commit through `from_run`, the way a security fix goes on from the run a
review did not pass (code_hosts.of().clone's `onto`): it gets the work uncommitted, on the commit before it.
"""

from temporalio import activity
from temporalio.exceptions import ApplicationError

from meta_harness.run_service import sandbox
from meta_harness import code_hosts
from meta_harness.run_service.shared import ref_for

# The message of the commit that keeps a paused run's work. It is never pushed.
KEPT_MESSAGE = "Work of a run paused with its goal"


@activity.defn
async def keep_paused_work(run_id: str) -> bool:
    """Commits whatever the paused run changed in its workspace, without pushing it. Returns whether there was
    anything to keep: a run that changed nothing gives the next run nothing to go on from."""
    ref = ref_for(activity.info().workflow_id or "")
    workspace, git_dir = sandbox.workspace_for(ref, run_id), sandbox.git_dir_for(ref, run_id)
    if not git_dir.is_dir():
        return False
    try:
        await code_hosts.run_git(git_dir, workspace, "add", "--all")
        if not await code_hosts.run_git(git_dir, workspace, "status", "--porcelain"):
            return False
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
