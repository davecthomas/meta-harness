"""close_for_restart: a task started over leaves its old pull request closed and its branch gone.

An operator starts a task over when its pull request is not worth finishing: it conflicts beyond repair, or the
work took a wrong turn. The task then runs fresh from the current base. Its old pull request is closed with a
comment saying why, and its branch is deleted, so the new run's branch and pull request are the only ones.
Only the control plane writes to the code host, so the workflow does this, never the task service.

The close is recorded here too, as `pull_request_closed`. The planner's sweep records the end only of the pull
request a task holds now. Once the new run publishes, the task holds the new one, so the sweep never reads the old
one again.
"""

from dataclasses import dataclass

from temporalio import activity
from temporalio.exceptions import ApplicationError

from meta_harness import outbound
from meta_harness.run_service import events, provenance
from meta_harness import code_hosts

SAID = (
    "Closed: an operator started this task over from the latest default branch. A new pull request replaces this "
    "one, and this branch is deleted."
)


@dataclass
class RestartRequest:
    task_id: str
    repo: str
    pr_url: str
    branch: str


@activity.defn
async def close_for_restart(request: RestartRequest) -> str:
    """Closes the task's open pull request with a comment, deletes its branch, and records the close. Returns
    what it did. A local repo has no pull request on a code host: nothing is done. A pull request already closed,
    or a branch already gone, is left as it is, so a retried activity repeats nothing. A pull request that had
    merged did not close, so no close is recorded: its merge is its end."""
    if code_hosts.is_local(request.repo):
        return "a local repo has no pull request to close"
    signed = provenance.Provenance(provenance.COMMENT, task=request.task_id)
    try:
        repo, number = code_hosts.pr_number(request.pr_url)
        body = await outbound.prepare(SAID, outbound.Context(outbound.GITHUB, outbound.COMMENT, outbound.FIXED))
        closed = await code_hosts.of().close_pull_request(repo, number, body, request.branch, provenance=signed)
    except code_hosts.CodeHostError as err:
        raise ApplicationError(str(err), type="CodeHostError", non_retryable=not err.retryable) from err
    if not closed.startswith(code_hosts.LEFT_MERGED):
        events.emit(
            "pull_request_closed",
            {"pr_url": request.pr_url},
            task_id=request.task_id,
            # The id the goal sweep makes for the same close (planner/sweep.py _emit_end), so a retry, or a sweep
            # that finds it, records it once.
            event_id=events.stable_id(request.task_id, "pull_request_closed", request.pr_url),
        )
    activity.logger.info("close_for_restart: %s: %s", request.pr_url, closed)
    return closed
