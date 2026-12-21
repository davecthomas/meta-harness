"""Keeping the work of a coding or fix run that stopped before it finished, so the next run goes on from it.

Three kinds of stop keep a run's work. A run whose goal was paused stops after its current turn. A run still going
at its turn checkpoint stops after its turn too, and a stronger model goes on from its work (step_up_work). A run that
failed on something that was not the work's (supervisor/failures.py goes_on) is gone with its task's workflow, and
the task's retry keeps its work as the next workflow starts. Either way the run's sandbox has ended, and the pi session in it.
Its workspace and git directory stay in the task's run folder, so its work is kept there as a commit that is never
pushed. The next run goes on from that commit through `from_run`, the way a security fix goes on from the run a
review did not pass (code_hosts.of().clone's `onto`): it gets the work uncommitted, on the commit before it.
"""

from typing import Any

from temporalio import activity
from temporalio.exceptions import ApplicationError

from meta_harness import code_hosts, prompts
from meta_harness.run_service import sandbox
from meta_harness.run_service.shared import StepUpRequest, StepUpWork, ref_for

# The message of the commit that keeps a run's work. It is never pushed.
KEPT_MESSAGE = "Work of a run paused with its goal"
# The most of a stopped run's notes a step up's brief gives: its summary, whole when it fits.
NOTES_CHARS = 4000
# How a checklist step's status reads in the brief.
STATUS_WORDS = {"done": "done", "in_progress": "in progress", "pending": "not started"}
# What the brief says of the work, kept or not.
WORK_KEPT = (
    "Its work is in the workspace, uncommitted. Read it first with git status and git diff, keep what is right, "
    "fix what is wrong, then finish the task."
)
WORK_NOT_KEPT = "It left no work in the workspace, so you start from the base branch. Use what it learned, below."


@activity.defn
async def keep_paused_work(run_id: str) -> bool:
    """Commits whatever the run changed in its workspace, without pushing it. Returns whether the run's work is kept
    that way: a run that changed nothing gives the next run nothing to go on from, and neither does one whose clone
    never finished, whose workspace may lack the repository's files. A run kept already counts, so a retry of this
    activity, or a task retried a second time before its next run started, finds the work it kept."""
    return await _keep(run_id)


@activity.defn
async def step_up_work(request: StepUpRequest) -> StepUpWork:
    """Keeps the work of a run still going at its turn checkpoint, as a paused run's is kept, and writes the brief the
    stronger model's prompt starts with: how long the run worked, its checklist and its notes. The brief is the
    run's context the next model gets, since a new model starts a new session and has no transcript to read."""
    kept = await _keep(request.run_id)
    told = prompts.render(
        "step-up-handover",
        turns=str(request.turns),
        work=WORK_KEPT if kept else WORK_NOT_KEPT,
        checklist=_checklist(request.plan),
        notes=(request.notes or "").strip()[:NOTES_CHARS] or "It left none.",
    )
    return StepUpWork(from_run=request.run_id if kept else "", told=told.text.rstrip() + "\n\n")


def _checklist(plan: list[dict[str, Any]]) -> str:
    """The run's checklist, one step a line with its status, or that it kept none."""
    lines = [
        f"- {str(step.get('step') or '').strip()} ({STATUS_WORDS.get(str(step.get('status')), str(step.get('status')))})"
        for step in plan
        if str(step.get("step") or "").strip()
    ]
    return "\n".join(lines) or "It kept none."


async def _keep(run_id: str) -> bool:
    """Commits the run's work as keep_paused_work says, for each kind of stop that keeps it."""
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
