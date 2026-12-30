"""How close each goal is to a text, by meaning, and the goals closest to a search.

The Goals page's search, and Talk with Muxxy's, is the goal list with a text (`GET /v1/goals?q=`): the route reads
every goal the list would show, and `closest` ranks them. New goal's similar goals check (similar_goals.py) ranks a
person's open goals with the same `compare`.

A goal is compared by its title and its description, as one vector kept in `planner.goal_embedding`. It is made the
first time the goal is compared, and again when that text or the model changes, so a search of goals seen before
embeds only its own words (docs/technical-design.md, "Goals page").
"""

from __future__ import annotations

import asyncio
import hashlib
import math
from collections.abc import Sequence
from typing import Any, NamedTuple

import httpx
from psycopg.rows import dict_row

from meta_harness import ai, db, work

# How many goals a search gives back.
MOST = 10
# The longest text a search takes.
SEARCH_CHARS = 200

Goal = dict[str, Any]


class Kept(NamedTuple):
    """A goal's vector as it is kept: the model that made it, and the hash of the text it was made from."""

    model: str
    vector: list[float]
    text_hash: str


def cosine(a: list[float], b: list[float]) -> float:
    """How alike two vectors point, from -1 to 1; 0 when either has no length or they differ in size."""
    if len(a) != len(b):
        return 0.0
    norm = math.sqrt(math.sumprod(a, a)) * math.sqrt(math.sumprod(b, b))
    return math.sumprod(a, b) / norm if norm else 0.0


def text_of(goal: Goal) -> str:
    """What a goal is compared by: its title and its description."""
    return f"{goal.get('title') or ''}\n{goal.get('statement') or ''}".strip()


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _kept(goal_ids: Sequence[str]) -> dict[str, Kept]:
    """The vector kept for each of these goals, by id. A goal never compared has none."""
    # Binary, as a thousand goals' vectors are a million and a half numbers.
    with db.session(autocommit=True) as conn, conn.cursor(row_factory=dict_row, binary=True) as cur:
        cur.execute(
            "SELECT goal_id, model, vector, text_hash FROM planner.goal_embedding WHERE goal_id = ANY(%s)",
            (list(goal_ids),),
        )
        return {row["goal_id"]: Kept(row["model"], row["vector"], row["text_hash"]) for row in cur.fetchall()}


def _keep(made: dict[str, Kept]) -> None:
    """Keeps each goal's new vector, by its id. It is the deployment's own work: a person's search also ranks goals
    they may read and not change, and what is kept there is made from the goal's own text and is no change of the
    person's to it."""
    with db.session(work.Work.for_deployment("keeping goals' vectors"), autocommit=True) as conn, conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO planner.goal_embedding (goal_id, model, vector, text_hash) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (goal_id) DO UPDATE SET model = EXCLUDED.model, vector = EXCLUDED.vector, "
            "text_hash = EXCLUDED.text_hash, made_at = now()",
            [(goal_id, one.model, one.vector, one.text_hash) for goal_id, one in made.items()],
        )


async def compare(
    text: str, goals: Sequence[Goal], model: str, transport: httpx.AsyncBaseTransport | None = None
) -> list[tuple[float, Goal]]:
    """Each goal with its cosine to the text, the closest first. The caller read the goals as whoever is asking, so
    none is here that they may not read. One call embeds the text and every goal with no vector of its text as it is
    now by this model, and those vectors are kept.

    Raises:
        ai.AiError, ai.NoModel: The texts could not be embedded. Nothing is kept.
    """
    if not goals:
        return []
    texts = {goal["id"]: text_of(goal) for goal in goals}
    hashes = {goal_id: _hash(words) for goal_id, words in texts.items()}
    kept = await asyncio.to_thread(_kept, list(texts))
    stale = [i for i in texts if i not in kept or (kept[i].model, kept[i].text_hash) != (model, hashes[i])]
    asked, *vectors = await ai.embed(
        work.current(), "embed", model, [text, *(texts[i] for i in stale)], transport=transport
    )
    made = {i: Kept(model, vector, hashes[i]) for i, vector in zip(stale, vectors, strict=True)}
    if made:
        await asyncio.to_thread(_keep, made)
    kept |= made

    def ranked() -> list[tuple[float, Goal]]:
        scored = [(cosine(asked, kept[goal["id"]].vector), goal) for goal in goals]
        return sorted(scored, key=lambda found: found[0], reverse=True)

    return await asyncio.to_thread(ranked)


async def closest(
    words: str, goals: Sequence[Goal], model: str, transport: httpx.AsyncBaseTransport | None = None
) -> list[tuple[float, Goal]]:
    """The goals closest in meaning to the words, at most MOST, the closest first, each with its similarity: 0 to 1, to
    4 places. There is no cut-off, so the closest come back however far they are. A goal with no title and no
    description has nothing to compare and is left out.

    Raises:
        ai.AiError, ai.NoModel: As `compare`.
    """
    found = await compare(words, [goal for goal in goals if text_of(goal)], model, transport)
    return [(round(min(max(score, 0.0), 1.0), 4), goal) for score, goal in found[:MOST]]
