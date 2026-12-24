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

log = logging.getLogger("meta_harness.planner")


@contextlib.asynccontextmanager
async def edit(writer: Any, ref: str, source: str) -> AsyncIterator[None]:
    """Wraps an edit Muxxy makes to the issue's title or body. The issue is read again after it, and the hash of its
    words is saved as Muxxy's own (copies.issue_words). source: who wrote the text (outbound). A person's words are a
    person's edit, though Muxxy's account writes them, so nothing is saved for them.

    It saves nothing either when the words before the edit were not ones Muxxy knew: the task's own, or its last edit's.
    A person changed them, and that change still counts. An edit that failed part of the way is saved as far as it got.
    A read or a save that fails is logged, and the edit stands: it may then be taken for a person's."""
    known = [] if source == outbound.PERSON else await asyncio.to_thread(_known, ref)
    ours = bool(known) and await _words(writer, ref) in known
    try:
        yield
    finally:
        if ours and (now := await _words(writer, ref)):
            await asyncio.to_thread(_save, ref, "muxxy_words", now)


async def move(writer: Any, ref: str, status: str) -> str:
    """Moves the issue to one of the trackers' statuses (trackers/base.py STATUSES), and keeps the status it is in now by
    the tracker's own name for it. Returns that name, "" when the issue did not change.

    Raises:
        TrackerError: The tracker refused the move.
    """
    moved_to: str = await writer.set_status(ref, status)
    if moved_to:
        await asyncio.to_thread(_save, ref, "moved_to", moved_to)
    return moved_to


async def _words(writer: Any, ref: str) -> str:
    """The hash of the issue's words as its tracker has them now, "" when it cannot be read."""
    try:
        issue = await writer.read(ref)
    except Exception as err:  # noqa: BLE001 - only the record of whose edit it was is missing
        log.warning("could not read %s to keep Muxxy's own edit of it: %s", ref, err, extra={"problem": "outside"})
        return ""
    return copies.issue_words(issue.title, issue.body)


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
    "moved_to": "UPDATE planner.issue_link SET moved_to = %s WHERE ref = %s",
}


def _save(ref: str, column: str, value: str) -> None:
    try:
        with db.session(autocommit=True) as conn:
            conn.execute(_SAVES[column], (value, ref))
    except (psycopg.Error, errors.MuxxyError) as err:
        _unkept(ref, err)


def _unkept(ref: str, err: Exception) -> None:
    log.warning("could not keep what Muxxy changed on %s: %s", ref, err, extra={"problem": "outside"})
