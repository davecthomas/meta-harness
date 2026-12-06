"""A person's Restart checks button: start a task's pull request's checks again from nothing.

    POST /v1/tasks/{id}/restart-checks    close and reopen the task's open pull request

The Task Manager restarts required checks GitHub never started by itself, once per commit
(supervisor/remedies/restart_checks.py). When they still have not started, or a merge has waited on checks for
a day, it offers the same step to a person as the move `restart_checks` (supervisor/moves.py). This is what
that button does, in full: nobody is sent to GitHub to do it.

Only the control plane writes to the code host, so it is the planner, which holds the code host's access, that
closes and reopens the pull request (code_host.restart_checks). The edge sends this one task path here
(edge/app.py, target_for). Who may press it is who may see the task: the Task API refuses a task of another
user's goal with 404. While GitHub Actions is down the button does nothing useful, so it is refused with the
sentence about the outage, and the task goes on waiting for Actions.
"""

from meta_harness import errors
import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import Depends, FastAPI, HTTPException

from meta_harness import outside
from meta_harness.run_service import code_host
from meta_harness.supervisor import ledger

log = logging.getLogger("meta_harness.planner")

EVENT = "pull_request_checks_restarted"


class NoPullRequest(errors.NotThere):
    """The task has no pull request, so a route about its pull request has nothing to read."""

    def __init__(self) -> None:
        super().__init__("the task has no pull request")


def register(
    app: FastAPI,
    operator: Callable[..., Any],
    task_pull: Callable[[str], Awaitable[tuple[dict, str, int]]],
    events: Any,
    host: Any = None,
) -> None:
    """Adds the route. task_pull(task_id): the task the caller may see, with its pull request's repo and
    number, raising 404 for a task they may not see or one with no pull request. host: the code host (a test's)."""
    host = host or code_host

    @app.post("/v1/tasks/{task_id}/restart-checks", status_code=202)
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
        try:
            pull = await host.read_pull_request(repo, number)
            if pull.state not in ("open", "draft"):
                raise errors.NotNow(
                    f"pull request #{number} is {pull.state}, so it has no checks to restart. Reload the "
                    "task's page to see where it stands"
                )
            await host.restart_checks(repo, number)
        except code_host.CodeHostError as err:
            down = outside.classify(err)
            detail = outside.says(down) if down is not None else f"GitHub would not restart the checks: {err}"
            raise HTTPException(status_code=502, detail=detail) from err
        restarted = {"repo": repo, "number": number, "head_sha": pull.head_sha}
        events.emit(EVENT, restarted, task_id=task_id, actor=who)
        # Kept where the Task Manager keeps its own restarts, so it knows the checks were restarted at this commit.
        try:
            await asyncio.to_thread(
                ledger.write,
                {
                    "task_id": task_id,
                    "goal_id": task.get("goal_id"),
                    "situation": str((task.get("standing") or {}).get("situation") or "restart_checks"),
                    "remedy": "restart_checks",
                    "try": 1,
                    "of": None,
                    "because": f"{who} pressed Restart checks",
                    "outcome": "started",
                    "did": f"closed and reopened pull request #{number}, so GitHub starts its checks again",
                    "next": "it merges once they pass",
                    "error": None,
                    "finding": pull.head_sha,
                },
            )
        except Exception as err:  # noqa: BLE001 - the checks were restarted; only the record of it is missing
            log.error(
                "task %s: its checks were restarted, and that could not be recorded: %s. Nothing more is needed "
                "unless the Task Manager restarts them a second time",
                task_id,
                err,
                extra={"problem": "outside"},
            )
        return {"task_id": task_id, **restarted, "restarted": True}
