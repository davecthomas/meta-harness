"""A person's Restart checks button: start a task's pull request's checks again from nothing.

    POST /v1/tasks/{id}/restart-checks    close and reopen the task's open pull request, or reopen the one
                                          Muxxy closed and GitHub would not reopen

The Task Manager restarts required checks GitHub never started by itself, once per commit
(supervisor/remedies/restart_checks.py). When they still have not started, or a merge has waited on checks for
a day, it offers the same step to a person as the move `restart_checks` (supervisor/moves.py). This is what
that button does, in full: nobody is sent to GitHub to do it.

Only the control plane writes to the code host, so it is the planner, which holds the code host's access, that
closes and reopens the pull request. It restarts and records through the one function every restart of a pull
request's checks goes through (run_service/checks_again.py restart), so the Task Manager and the run's wait for its
checks see the restart at that head. The edge sends this one task path here (edge/app.py, target_for). Who may press
it is who may see the task: the Task API refuses a task of another user's goal with 404. While GitHub Actions is down
the button does nothing useful, so it is refused with the sentence about the outage, and the task goes on waiting for
Actions.

The same press is the Reopen the pull request button. The wait for a task's checks may close its pull request to
restart them and find that GitHub would not reopen it (failures.PULL_LEFT_CLOSED). Its review loop then ends, and the
pull request stays closed with the task not over (supervisor/pulls.py left_closed). The press reopens it, the second
half of that restart, and sends the task back through its checks and review, as a person's Retry does. A pull request
a person reopened on GitHub first needs only the send-back.
"""

from meta_harness import spoken
from meta_harness import errors
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import Depends, FastAPI

from meta_harness import outside
from meta_harness import code_hosts
from meta_harness.run_service import checks_again
from meta_harness.supervisor import failures, pulls

log = logging.getLogger("meta_harness.planner")

EVENT = "pull_request_checks_restarted"


class NoPullRequest(errors.NotThere):
    """The task has no pull request, so a route about its pull request has nothing to read."""

    def __init__(self) -> None:
        super().__init__("the task has no pull request")


RESTART_CHECKS_SPOKEN = spoken.Spoken(
    "Closes the task's pull request and opens it again, so GitHub runs its checks again.",
    ("restart the task checks", "run the checks on the task again", "restart the checks"),
    takes={"task_id": spoken.Input.task()},
)


def register(
    app: FastAPI,
    operator: Callable[..., Any],
    task_pull: Callable[[str], Awaitable[tuple[dict, str, int]]],
    events: Any,
    host: code_hosts.CodeHost | None = None,
    retry: Callable[[str, str], Awaitable[Any]] | None = None,
) -> None:
    """Adds the route. task_pull(task_id): the task the caller may change, with its pull request's repo and
    number, raising 404 for a task they may not see or one with no pull request, and 403 for one of a goal they may
    only read. host: the code host (a test's).
    retry(task_id, who): sends the task back to the queue as that person's Retry, for a task whose review loop ended
    on a pull request Muxxy left closed."""
    host = host or code_hosts.of()

    @app.post("/v1/tasks/{task_id}/restart-checks", status_code=202, openapi_extra=spoken.route(RESTART_CHECKS_SPOKEN))
    async def restart_checks(task_id: str, who: str = Depends(operator)) -> dict:
        """Close and reopen the task's open pull request, so GitHub starts every check on it again. 404 for a
        task the caller may not see, 409 when the task has no open pull request or GitHub Actions is down,
        502 when the code host did not answer."""
        try:
            task, repo, number = await task_pull(task_id)
        except NoPullRequest as err:
            raise errors.NotNow(
                "the task has no open pull request, so it has no checks to restart.",
                "Retry the task instead, from its page",
            ) from err
        if (await outside.health()).is_down("github_actions"):
            raise errors.NotNow(outside.says("github_actions"))
        # Its review loop ended on the pull request Muxxy closed and GitHub would not reopen.
        left = failures.review_stop(task) == failures.PULL_LEFT_CLOSED
        unrecorded = None
        try:
            pull = await host.read_pull_request(repo, number)
            closed = pulls.left_closed(task, pull)
            if pull.state not in ("open", "draft") and not closed:
                raise errors.NotNow(
                    f"pull request #{number} is {pull.state}, so it has no checks to restart. Reload the "
                    "task's page to see where it stands"
                )
            # Recorded where the Task Manager and the run's wait read every restart, so neither restarts the checks
            # at this commit again. A person's press has no limit of tries, and its own event (EVENT, below). One
            # a person reopened on GitHub after Muxxy left it closed has had its checks started by that reopen.
            if closed or not left:
                unrecorded = await checks_again.restart(
                    repo,
                    number,
                    pull.head_sha,
                    task_id=task_id,
                    goal_id=task.get("goal_id"),
                    situation=str((task.get("standing") or {}).get("situation") or "restart_checks"),
                    because=f"{who} pressed {'Reopen the pull request' if closed else 'Restart checks'}",
                    did=f"{'reopened' if closed else 'closed and reopened'} pull request #{number}, so GitHub starts "
                    "its checks again",
                    next_step="it merges once they pass",
                    most=None,
                    host=host,
                    closed=closed,
                )
        except code_hosts.CodeHostError as err:
            down = outside.classify(err)
            detail = outside.says(down) if down is not None else f"GitHub would not restart the checks: {err}"
            raise errors.OutsideError(detail) from err
        if left and retry is not None:
            # The pull request is open again, so its checks run: the task goes back through them and its review.
            await retry(task_id, who)
        restarted = {"repo": repo, "number": number, "head_sha": pull.head_sha}
        events.emit(EVENT, restarted, task_id=task_id, actor=who)
        if unrecorded is not None:
            # The checks were restarted; only the record of it is missing.
            log.error(
                "task %s: its checks were restarted, and that could not be recorded: %s. Nothing more is needed "
                "unless the Task Manager restarts them a second time",
                task_id,
                unrecorded,
                extra={"problem": "outside"},
            )
        return {"task_id": task_id, **restarted, "restarted": True}
