"""What Muxxy itself changes on an issue a goal holds: its words, and its status.

A person who edits a stopped task's issue, or moves it, asks for the task to run again. Muxxy does both too: it adds
the sections an issue lacks, writes one again from a check, and moves one along as its task goes on. So each is kept on
the issue's link as Muxxy did it (`muxxy_words` and `moved_to` of planner.issue_link), and whoever reads the issue later
can tell a person's change from Muxxy's own.

Every edit of an issue's text goes through `edit` and every move through `move`. `tests/planner/test_own_edits.py` fails
code that calls the tracker for either another way. Moving an issue to its project's pick-up status is
`filings.move`'s: an issue there is ready whoever put it there, so nothing here keeps it.
"""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from typing import Any, LiteralString

import psycopg

from meta_harness import db, errors, outbound
from meta_harness.planner import copies
from meta_harness.trackers.base import Issue, Moved, TrackerError, with_section

log = logging.getLogger("meta_harness.planner")


class Edit:
    """An edit of an issue under way. Each write goes through it, so what Muxxy wrote is known when it ends."""

    def __init__(self, writer: Any, ref: str) -> None:
        self._writer, self._ref = writer, ref
        # What the tracker took: each section added, and whether the issue was written again whole.
        self.sections: list[tuple[str, str]] = []
        self.rewritten = False

    async def add_section(self, heading: str, text: str) -> None:
        await self._writer.add_section(self._ref, heading, text)
        self.sections.append((heading, text))

    async def rewrite(self, title: str, body: str) -> None:
        await self._writer.rewrite(self._ref, title, body)
        self.rewritten = True


@contextlib.asynccontextmanager
async def edit(writer: Any, ref: str, source: str) -> AsyncIterator[Edit]:
    """Makes an edit of Muxxy's to the issue's title or body, through the `Edit` it gives. The issue is read before it and
    again after it, and the hash of its words is saved as Muxxy's own (copies.issue_words). source: who wrote the text
    (outbound). A person's words are a person's edit, though Muxxy's account writes them, so nothing is saved for them.

    It saves nothing either when the words before the edit were not ones Muxxy knew: the task's own, or its last edit's.
    A person changed them, and that change still counts. So does one made during the edit: after added sections, the
    issue has to say what it said before with those sections and nothing else. An edit that failed part of the way is
    saved as far as it got, and one that wrote nothing is not saved.

    An issue written again whole is saved as it reads after that, since a tracker may not give a whole body back word for
    word. A person's change in the moment between that write and the read is then taken for Muxxy's.

    A read or a save that fails is logged, and the edit stands: it may then be taken for a person's."""
    known = [] if source == outbound.PERSON else await asyncio.to_thread(_known, ref)
    before = await _read(writer, ref) if known else None
    made = Edit(writer, ref)
    try:
        yield made
    finally:
        if before is not None and copies.issue_words(before.title, before.body) in known:
            await _keep(writer, ref, before, made)


async def _keep(writer: Any, ref: str, before: Issue, made: Edit) -> None:
    """Saves the issue's words as Muxxy's own, when what Muxxy wrote is all that changed since before."""
    if not (made.sections or made.rewritten):
        return
    now = await _read(writer, ref)
    if now is None:
        return
    body = before.body
    for heading, text in made.sections:
        body = with_section(body, heading, text)
    words = copies.issue_words(now.title, now.body)
    if made.rewritten or words == copies.issue_words(before.title, body):
        await asyncio.to_thread(_save, ref, "muxxy_words", words)


async def move(writer: Any, ref: str, status: str) -> str:
    """Moves the issue to one of the trackers' statuses (trackers/base.py STATUSES), and keeps the status it is in now by
    the tracker's own name for it. Returns that name, "" when Muxxy did not move the issue there.

    The link says that the move is under way before the tracker is asked. A tracker may make a move and lose its answer.
    The next try then finds the issue there already, and only that mark says who moved it. Without the mark a person did.

    Raises:
        TrackerError: The tracker refused the move.
    """
    asked_before = await asyncio.to_thread(_mark_move, ref, status)
    try:
        now: Moved = await writer.set_status(ref, status)
    except (TrackerError, ValueError) as err:
        if not getattr(err, "retryable", False):
            # Refused, so nothing moved. A person's move there later is that person's.
            await asyncio.to_thread(_save, ref, "moving_to", None)
        raise
    ours = now.moved or bool(now.status and asked_before == status)
    await asyncio.to_thread(_save, ref, *(("moved_to", now.status) if ours else ("moving_to", None)))
    return now.status if ours else ""


async def _read(writer: Any, ref: str) -> Issue | None:
    """The issue as its tracker has it now, None when it cannot be read."""
    try:
        return await writer.read(ref)
    except Exception as err:  # noqa: BLE001 - only the record of whose edit it was is missing
        log.warning("could not read %s to keep Muxxy's own edit of it: %s", ref, err, extra={"problem": "outside"})
        return None


def _known(ref: str) -> list[str]:
    """The words of the issue Muxxy knows: those its last edit left, and those its task was made from. None for an issue
    no goal holds or no task ran from, whose task will be made from the words it has then."""
    try:
        with db.session(autocommit=True) as conn:
            row = conn.execute(
                "SELECT l.muxxy_words, t.words FROM planner.issue_link l LEFT JOIN tasks.task t ON t.id = l.task_id "
                "WHERE l.ref = %s",
                (ref,),
            ).fetchone()
    except (psycopg.Error, errors.MuxxyError) as err:
        _unkept(ref, err)
        return []
    return [words for words in row or () if words]


# The one statement for each column of the link this module writes.
_SAVES: dict[str, LiteralString] = {
    "muxxy_words": "UPDATE planner.issue_link SET muxxy_words = %s WHERE ref = %s",
    # Saved with the end of the move, so a mark that is left always means that nobody knows how the move ended.
    "moved_to": "UPDATE planner.issue_link SET moved_to = %s, moving_to = NULL WHERE ref = %s",
    "moving_to": "UPDATE planner.issue_link SET moving_to = %s WHERE ref = %s",
}


def _mark_move(ref: str, status: str) -> str | None:
    """Keeps on the issue's link that Muxxy is about to move it to this status, and returns the status of a move that
    began before and whose end nobody knows."""
    try:
        with db.session(autocommit=True) as conn, conn.transaction():
            row = conn.execute("SELECT moving_to FROM planner.issue_link WHERE ref = %s FOR UPDATE", (ref,)).fetchone()
            conn.execute(_SAVES["moving_to"], (status, ref))
    except (psycopg.Error, errors.MuxxyError) as err:
        _unkept(ref, err)
        return None
    return row[0] if row else None


def _save(ref: str, column: str, value: str | None) -> None:
    try:
        with db.session(autocommit=True) as conn:
            conn.execute(_SAVES[column], (value, ref))
    except (psycopg.Error, errors.MuxxyError) as err:
        _unkept(ref, err)


def _unkept(ref: str, err: Exception) -> None:
    log.warning("could not keep what Muxxy changed on %s: %s", ref, err, extra={"problem": "outside"})
