"""What a goal's stage needs from the planner, given once by the planner (service.py) to the stages' turns
(stages.Stage.turn) and to the routes of the stages that take it (document_flow.register)."""

from collections.abc import Awaitable, Callable, Coroutine
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Any

from meta_harness.planner.store import Load


@dataclass(frozen=True)
class Deps:
    """What a goal's stage needs from the planner. tracker(goal): the goal's tracker. load(goal_id): the goal's row.
    planned(goal, who): starts the first planning run of a goal that just moved to its plan (service.plan_asked).
    served(goal_id): the goal as its own read serves it, so a page shows the answer at once in every list. held(goal_id):
    holds the goal for one step a request does itself, so no turn of it runs meanwhile (service.goal_turn). turn(goal):
    the goal's turn, now, once nothing else holds it (service.review_asked). failures: what each goal's stage last
    could not do, so the same failure is logged once."""

    tasks: Any
    events: Any
    tracker: Callable[[dict], Any]
    load: Load
    planned: Callable[[dict, str], Awaitable[Any]]
    served: Callable[[str], Awaitable[dict]]
    held: Callable[[str], AbstractAsyncContextManager[None]]
    turn: Callable[[dict], Coroutine[Any, Any, None]]
    failures: dict[str, str] = field(default_factory=dict)
