# Created by the meta-harness in run t-d4b8df2818a2:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The issues an approved plan leaves out of its goal, and the comment that tells each one's readers.

A plan's leave-out decision on an issue is read here, so approval, updates and What's left read it one way.
An issue the plan leaves for a person or for a repo is not here: it stays the goal's (plans.left_for_person,
plans.left_for_repo).
"""

import logging
from dataclasses import dataclass
from typing import Any

import psycopg

from meta_harness import outbound
from meta_harness.planner import plans, splits
from meta_harness.run_service.provenance import COMMENT, Provenance
from meta_harness.trackers.base import TrackerError, post_decision

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class LeftOut:
    """One issue the plan leaves out: why, and the issues it waits on."""

    ref: str
    title: str
    kind: str
    reason: str
    waits_on: list[str]


def of_plan(plan: dict[str, Any]) -> list[LeftOut]:
    """The plan's plain leave-out decisions, in the plan's order. An issue still the goal's is left out of the
    list: one held for a person, and one held for its repo."""
    titles = {str(i.get("ref")): str(i.get("title") or "") for i in plan.get("issues") or []}
    return [
        LeftOut(
            ref=item["ref"],
            title=titles.get(item["ref"]) or item["ref"],
            kind=plans.kind_of(item),
            reason=str(item.get("reason") or ""),
            waits_on=list(item.get("depends_on") or []),
        )
        for item in plan.get("items") or []
        if item.get("decision") == plans.LEAVE_OUT and not plans.left_for_person(item) and not plans.left_for_repo(item)
    ]


def why(conn: psycopg.Connection, goal_id: str, ref: str) -> str:
    """Why the goal's approved plan left the issue out, as a person reads it: the opening of the reason's kind, which
    a plan keeps apart from the reason's words (plans.OPENINGS), then those words. "" when the plan kept the issue,
    left it with the goal, gave no reason or never decided on it."""
    item = plans.approved_decision(conn, goal_id, ref)
    left = next(iter(of_plan({"items": [item] if item else []})), None)
    if left is None or not left.reason:
        return ""
    return f"{plans.OPENINGS.get(left.kind, '')} {left.reason}".strip()


async def announce(tracker: Any, left: LeftOut, goal: dict[str, Any], by: str) -> None:
    """Tell the issue's readers the goal looked at it and set it aside, with the reason and what it waits on.
    A comment the tracker refuses is logged: the approval stands."""
    waits = f" It waits on {', '.join(splits.short(r) for r in left.waits_on)}." if left.waits_on else ""
    name = str(goal.get("statement") or goal["id"]).strip().splitlines()[0][:120]
    try:
        # The opening is this code's words, prepared with the rest below; the reason is a model's, which the
        # writing pass reads on its own.
        opening = f'The goal "{name}" ({goal["id"]}) left this issue out of its plan.{waits} Why:'
        why = await outbound.for_tracker(left.reason, left.ref, outbound.COMMENT, outbound.GENERATED)
        body = await outbound.for_tracker(
            f"{opening}\n\n{why}",
            left.ref,
            outbound.COMMENT,
            outbound.FIXED,
            provenance=Provenance(COMMENT, goal=goal["id"], by=by),
        )
        await post_decision(tracker, left.ref, body)
    except (TrackerError, ValueError, AttributeError) as err:
        log.warning(
            "could not tell %s the plan left it out: %s. The goal's plan shows it",
            left.ref,
            err,
            extra={"problem": "outside"},
        )
