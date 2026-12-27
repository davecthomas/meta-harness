# Created by Muxxy in run t-08cf4d8105b7:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Route phrases checked by hand (docs/specs/voice-find.md): which phrase another entry matches better, and which
entry each key-case sentence finds. A person reads the scores to set `talk_find.cutoff`.

The scoring is `find`'s: an entry's score for a text is the cosine of the text and its closest phrase.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from meta_harness.planner import talk_catalog
from meta_harness.planner.similar_goals import cosine

# The voice-find rows of docs/specs/voice-everywhere.md, as a person says them.
KEY_CASES = (
    "What needs me?",
    "Pause the export goal",
    "What has the export goal cost so far?",
    "Raise the export goal's budget to 50 dollars",
    "Add VL-1531 to the export goal",
    "Retry the export button task",
    "Merge the export button task",
    "Show me the goals",
    "Cancel the most recent goal",
    "How are the System health goals doing?",
    "Take me to Logs",
    "File an issue for the stuck task problem",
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
    """The id of the entry holding the closest vector, and its score; ("", 0.0) with none."""
    best, score = "", 0.0
    for entry, other in held:
        near = cosine(vector, other)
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
