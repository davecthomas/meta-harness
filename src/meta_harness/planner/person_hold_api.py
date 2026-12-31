# Created by the meta-harness in run t-91252669fd45:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A person's Plan again on one issue.

    POST /v1/goals/{id}/issues/{ref}/plan-again    free the issue and start the planning run that decides on it

Three kinds of issue offer it. One the plan left for a person (person_steps.py): its Done button closes it as done, and
this is the other answer, that the plan was wrong or the step no longer stands. One a planning run could not plan
(plan_holds.py). And one that nothing moves (stuck.py), whatever holds it. Any other issue, and a goal that has ended,
get an error that says so. What the press does is plan_issue_again.py's, which Muxxy also uses itself.
"""

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import Depends, FastAPI

from meta_harness import spoken

log = logging.getLogger(__name__)


def register(
    app: FastAPI, operator: Callable[..., str], plan: Callable[[str, str, str], Awaitable[dict[str, Any]]]
) -> None:
    """Adds the route. plan(goal_id, ref, who) plans one issue again (plan_issue_again.planner)."""

    @app.post(
        "/v1/goals/{goal_id}/issues/{ref:path}/plan-again",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "It takes an issue ref with a path in it, and the goal page's Plan again button on a held issue does it."
            )
        ),
    )
    async def plan_issue_again(goal_id: str, ref: str, who: str = Depends(operator)) -> dict:
        """Free the issue and plan the goal again. 404 for a goal that is not there, 409 for an issue that does not wait
        to be planned again in this goal, a goal that has ended, or one that cannot be planned again now. Answers the
        ref, whether it stayed free and, when no planning run started, why."""
        answer = await plan(goal_id, ref, who)
        if said := answer.get("said"):
            log.warning(
                "goal %s: %s was freed to plan again, but no planning run started: %s",
                goal_id,
                ref,
                " ".join(said),
                extra={"problem": "work"},
            )
        return answer
