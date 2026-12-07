"""Work only a person can do: a step no change to the repository makes, such as granting a permission.

A plan leaves such an issue out with a reason that starts "Needs a person:" and says the step, and may end it with
"Where: <place>", the place the step is done: a Muxxy settings page (`config:<kind>`) or the GitHub App
(`github_app`), as System health's setup cards name them (problems.FIX_AT). An address is never taken from a
plan, whose words can come from an issue anyone wrote. The
issue stays the goal's, held with the kind `person`: it never runs, and Needs you offers the place as its first
button (docs/specs/no-plan-no-start.md).
"""

import logging
import re
from typing import Any

from meta_harness import outbound, problems
from meta_harness.planner import splits
from meta_harness.run_service.provenance import COMMENT, Provenance
from meta_harness.trackers.base import TrackerError

log = logging.getLogger(__name__)

PREFIX = "Needs a person:"
# The hold's kind on the issue's link (supervisor/failures.py HOLDS).
HOLD = "person"
# Where the step is done, at the end of the reason.
WHERE = re.compile(r"\s*Where:\s*(\S+?)\s*\.?\s*$", re.I)


def wanted(reason: str | None) -> bool:
    """Whether a plan's reason for leaving an issue out says a person does its work."""
    return (reason or "").strip().lower().startswith(PREFIX.lower())


def step(reason: str) -> tuple[str, str | None]:
    """The step a person takes, and where it is done: None when the reason names no place, or one that is not a
    Muxxy settings page or the GitHub App."""
    text = reason.strip()[len(PREFIX) :].strip() if wanted(reason) else reason.strip()
    found = WHERE.search(text)
    if found is None:
        return text, None
    place = found.group(1).rstrip(".")
    text = text[: found.start()].rstrip()
    return text, place if problems.FIX_AT.match(place) and not place.startswith("https://") else None


async def tell(tracker: Any, ref: str, said: str, goal_id: str = "", by: str = "") -> None:
    """Tell the issue's readers the step only a person can take, with the goal and who approved the plan as its
    provenance. A comment that cannot be written is logged: the goal's Needs you still shows the step."""
    try:
        body = await outbound.for_tracker(
            f"No code change can do this. {said}",
            ref,
            outbound.COMMENT,
            outbound.GENERATED,
            provenance=Provenance(COMMENT, goal=goal_id, by=by),
        )
        await splits.send(tracker, ref, body)
    except (TrackerError, ValueError, AttributeError) as err:
        log.warning(
            "could not tell %s the step a person takes: %s. The goal's Needs you shows it",
            ref,
            err,
            extra={"problem": "outside"},
        )
