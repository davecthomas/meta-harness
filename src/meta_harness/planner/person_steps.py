"""Work only a person can do: a step no change to the repository makes, such as granting a permission.

A plan leaves such an issue out with a reason that starts "Needs a person:" and says the step, and may end it with
"Where: <place>", the place the step is done: a Muxxy settings page (`config:<kind>`) or the GitHub App
(`github_app`), as System health's setup cards name them (problems.FIX_AT). An address is never taken from a
plan, whose words can come from an issue anyone wrote. The planner reads that opening once, when it gathers the
plan, and keeps the item's kind in its own field (plans.kind_of): the step's words go through the writing pass,
and the place after "Where:" is kept as it was written. The
issue stays the goal's, held with the kind `person`: it never runs, and Needs you offers the place as its first
button (docs/technical-design.md, "Creating a goal").
"""

import re

from meta_harness import problems
from meta_harness.run_service.shared import NEEDS_PERSON_REASON, needs_person

# What a plan's reason, or a run's check, starts with (run_service/shared.py).
PREFIX = NEEDS_PERSON_REASON
# The hold's kind on the issue's link (supervisor/failures.py HOLDS).
HOLD = "person"
# Where the step is done, at the end of the reason.
WHERE = re.compile(r"\s*Where:\s*(\S+?)\s*\.?\s*$", re.I)


def wanted(reason: str | None) -> bool:
    """Whether a run's check says a person does its work. A plan's item says so with its kind (plans.kind_of)."""
    return needs_person(reason)


def parts(reason: str) -> tuple[str, str]:
    """The step's words, and the place it ends with as written ("Where: github_app"), or "" for none. The
    writing pass reads only the words: the place is Muxxy's to read back."""
    text = reason.strip()[len(PREFIX) :].strip() if wanted(reason) else reason.strip()
    found = WHERE.search(text)
    if found is None:
        return text, ""
    return text[: found.start()].rstrip(), text[found.start() :].strip()


def step(reason: str) -> tuple[str, str | None]:
    """The step a person takes, and where it is done: None when the reason names no place, or one that is not a
    Muxxy settings page or the GitHub App."""
    text, where = parts(reason)
    found = WHERE.search(where)
    if found is None:
        return text, None
    place = found.group(1).rstrip(".")
    return text, place if problems.FIX_AT.match(place) and not place.startswith("https://") else None


def told(reason: str) -> str:
    """What the issue's readers are told of a step only a person can take: the step, from the held reason."""
    said = step(reason)[0]
    return f"No code change can do this. {said[:1].upper()}{said[1:]}"
