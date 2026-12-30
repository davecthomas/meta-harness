# Created by the meta-harness in run t-5f6f9e6d59ca:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The read that tells the console a project's pick-up state.

    GET /v1/trackers/{scheme}/pickup?project=...  the state, status and said of `ready.pickup`

Muxxy picks up only issues in their project's pick-up status, on a tracker that has statuses. Set up Muxxy reads
this to say so, and to warn a user whose project has none chosen. The route binds the tracker to the project and
answers what `ready.pickup` finds. A tracker with no statuses answers NO_STATUS.
"""

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends

from meta_harness import spoken
from meta_harness.planner import ready
from meta_harness.trackers import registry


def router(operator: Callable[..., str], bound: Callable[[str | None, list[str], dict | None], Any]) -> APIRouter:
    """The route. bound: the planner's `bound_tracker`, which binds a tracker to a project and refuses a setting
    that cannot be used."""
    api = APIRouter()

    @api.get(
        "/v1/trackers/{scheme}/pickup",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Says which status an issue needs for Muxxy to pick it up in a tracker project.",
                (
                    "what status does Muxxy pick up",
                    "which status gets an issue picked up",
                    "is the pickup status set for the project",
                    "check the pickup status",
                ),
                takes={
                    "scheme": spoken.Input.choice(*(spoken.Choice((scheme,), scheme) for scheme in registry.SUPPORTED)),
                    "project": spoken.Input.words(),
                },
            )
        ),
    )
    async def tracker_pickup(scheme: str, project: str = "", who: str = Depends(operator)) -> dict[str, str]:
        """The pick-up state of the project: `state` (no_status, unset or chosen), the `status` an issue needs
        and, for unset, what `said` of it. 422 when the tracker is not set up or the project cannot be used,
        502 when the tracker cannot be read, each saying why."""
        settings = {"project": project} if project else {}
        found = await ready.pickup(bound(scheme, [], settings))
        return {"state": found.state, "status": found.status, "said": found.said}

    return api
