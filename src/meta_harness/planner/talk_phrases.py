# Created by Muxxy in run t-08cf4d8105b7:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Route phrases checked by hand (docs/specs/voice-find.md): which phrase another entry matches better, and which
entry each key-case sentence finds. A person reads the scores to set `talk_find.cutoff`.

The scoring is `find`'s: an entry's score for a text is the cosine of the text and its closest phrase.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from meta_harness.planner import talk_catalog, talk_tools

# The voice-find rows of docs/specs/voice-everywhere.md, as a person says them.
KEY_CASES = (
    "Create a new goal based on the spec called voice everywhere in the Muxxy repo, running in YOLO mode",
    "Start a goal for the Jira label muxxy-bug in the web app repo",
    "Watch the Jira label muxxy-ux and work on each issue as it comes in",
    "Make a goal to fix VL-1523 and VL-1530",
    "Create a goal from the Jira epic VL-1400 in the web app repo",
    "New goal: add dark mode to the settings page, in the web app repo, chill mode",
    "Cancel the most recent goal",
    "Cancel it and close its issues",
    "How is the goal I just made doing?",
    "What needs me?",
    "Pause the export goal",
    "What has the export goal cost so far?",
    "Raise the export goal's budget to 50 dollars",
    "Add VL-1531 to the export goal",
    "How are the System health goals doing?",
    "Retry the export button task",
    "Merge the export button task",
    "Turn on the kill switch",
)

# Turns texts into vectors, in the texts' order.
Embed = Callable[[list[str]], Awaitable[list[list[float]]]]


@dataclass(frozen=True)
class Crowded:
    """A phrase whose closest phrase belongs to another entry."""

    phrase: str
    entry: str
    other: str
    score: float


@dataclass(frozen=True)
class Found:
    """The entry a key-case sentence finds. `entry` is "" when no entry has a phrase."""

    sentence: str
    entry: str
    score: float


@dataclass(frozen=True)
class Report:
    crowded: list[Crowded]
    found: list[Found]


def _best(vector: list[float], held: list[tuple[str, list[float]]]) -> tuple[str, float]:
    """The id of the entry `find` would rank first for the vector, and its score; ("", 0.0) with none."""
    by_entry: dict[str, list[list[float]]] = {}
    for entry, other in held:
        by_entry.setdefault(entry, []).append(other)
    best, score = "", 0.0
    for entry, vectors in by_entry.items():
        near = talk_tools.closeness(vector, vectors)
        if not best or near > score:
            best, score = entry, near
    return best, score


async def check(entries: list[dict[str, Any]], embed: Embed, cases: tuple[str, ...] = KEY_CASES) -> Report:
    """The phrases that match another entry better than their own, and what each key case finds.

    Raises:
        errors.MuxxyError: The embedding failed.
    """
    phrases = [(str(one["id"]), text) for one in entries for text in talk_catalog.phrases_of(one)]
    texts = sorted({text for _, text in phrases} | set(cases))
    vectors = dict(zip(texts, await embed(texts), strict=True)) if texts else {}
    held = [(entry, vectors[text]) for entry, text in phrases]
    crowded = []
    for at, (entry, text) in enumerate(phrases):
        others = [each for index, each in enumerate(held) if index != at]
        other, score = _best(vectors[text], others)
        if other and other != entry:
            crowded.append(Crowded(text, entry, other, score))
    found = [Found(case, *_best(vectors[case], held)) for case in cases]
    return Report(crowded, found)
