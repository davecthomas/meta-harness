"""How far Muxxy trusts a Muxxy dev with its own code: the record, the level it gives, and the spot checks.

Every merge to Muxxy's own repo deploys, and the deployed code can read every credential Muxxy holds. So a Muxxy dev's
change waits for a second person until their record says they need none (docs/technical-design.md, "Muxxy devs").

`planner.trust_record` holds one entry for each thing that moved a dev's trust, and nothing else decides it:

- approved: a change of theirs that waited merged on its first look;
- sent_back: whoever read it sent it back;
- withdrawn: its author closed or restarted it while it waited;
- reverted: a later merge undid it (`undone_by`), or a sysadmin marked it so;
- mark_removed: the sysadmin took such an entry off, and it counts no more;
- started_over: every entry before it counts no more.

`level` answers one of three. New: the sysadmin has decided on fewer than `to_start` of the dev's changes, so there is
no score. Then the score is the share approved among the dev's last `last` entries: Reviewed below `trusted_percent`,
and Trusted at or above it. The numbers are the `trust` configuration kind (config/trust.py), which only a sysadmin
reads. A dev is served their level and never the score, an entry or a number.

A change counts for its goal's owner, once, and a change to docs alone counts for nobody (`deploys`). One in
`spot_check_one_in` of a trusted dev's changes waits for the sysadmin all the same (`spot_check`).

Every read here is the deployment's own: a dev's own request asks whether they are trusted, and the row rules leave
the record out for them.
"""

import hashlib
import hmac
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness import access_levels, db, errors
from meta_harness.config import trust as settings
from meta_harness.config.trust import Numbers
from meta_harness.events.client import stable_event_id
from meta_harness.tasks import store as task_store
from meta_harness.work import Work

# The levels, and what each means: no score yet, a score below the bar, and one at or above it.
NEW, REVIEWED, TRUSTED = "new", "reviewed", "trusted"

# What an entry says happened.
APPROVED, SENT_BACK, WITHDRAWN = "approved", "sent_back", "withdrawn"
REVERTED, MARK_REMOVED, STARTED_OVER = "reverted", "mark_removed", "started_over"
# The decisions on a change that waited: one of them a change, until the record is started over.
DECISIONS = (APPROVED, SENT_BACK, WITHDRAWN)
# The decisions a reviewer made, which a new dev needs before they have a score. A withdrawn change was never read.
REVIEWS = (APPROVED, SENT_BACK)
# The entries the score is the share of.
COUNTED = (*DECISIONS, REVERTED)

# Why a change waited for someone who is not its author, as an entry and the task's page name it.
NEW_DEV, NOT_TRUSTED, SPOT_CHECK, PROTECTED_FILE = "new_dev", "not_trusted", "spot_check", "protected_file"
SYSADMIN_GOAL, UNKNOWN_AUTHOR, OUTSIDE_PUSH = "sysadmin_goal", "unknown_author", "outside_push"

# Who an entry Muxxy adds by itself names: a merge it found undid another.
MUXXY = "Muxxy"

READS = Work.for_deployment("how far a Muxxy dev is trusted")
# What a deploy never ships, as deploy/production_needs.py says it: a change to these alone counts for nobody.
# tests/planner/test_trust.py holds the two to each other.
DOC_PREFIXES = ("docs/",)
DOC_FILES = ("README.md", "AGENTS.md")


@dataclass(frozen=True)
class Score:
    """A dev's standing by their record: the level, the share approved in whole percent (None while New), and how many
    entries it is the share of."""

    level: str
    share: int | None = None
    of: int = 0


@dataclass(frozen=True)
class Added:
    """An entry just added, and the dev's level before and after it."""

    id: int
    dev: str
    outcome: str
    before: str
    after: str


def _name(dev: str) -> str:
    return dev.strip().lower()


def deploys(paths: Iterable[str]) -> bool:
    """Whether a change to these paths reaches production. With no path known, it is taken to."""
    changed = [path for path in paths if path]
    return not changed or not all(path.startswith(DOC_PREFIXES) or path in DOC_FILES for path in changed)


# The record


def entries(conn: psycopg.Connection, dev: str) -> list[dict[str, Any]]:
    """Every entry of the dev's record, oldest first, each with its task's title."""
    with db.step_as(conn, READS), conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            "SELECT r.id, r.outcome, r.task_id, t.title, r.change, r.why, r.reason, r.decided_by, r.yolo, r.at "
            f"FROM planner.trust_record r LEFT JOIN ({task_store.TASKS_TO_JOIN}) t ON t.id = r.task_id "
            "WHERE r.dev = %s ORDER BY r.id",
            (_name(dev),),
        ).fetchall()


def standing_entries(record: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The entries that count, oldest first: the ones since the record last started over, less each reverted entry
    whose mark was removed."""
    since: list[dict[str, Any]] = []
    for entry in record:
        if entry["outcome"] == STARTED_OVER:
            since = []
        elif entry["outcome"] == MARK_REMOVED:
            since = [e for e in since if not (e["outcome"] == REVERTED and e["task_id"] == entry["task_id"])]
        else:
            since.append(entry)
    return since


def score_of(record: Sequence[dict[str, Any]], numbers: Numbers) -> Score:
    """What a record comes to under these numbers."""
    counted = [entry for entry in standing_entries(record) if entry["outcome"] in COUNTED]
    if sum(entry["outcome"] in REVIEWS for entry in counted) < numbers.to_start:
        return Score(NEW)
    last = counted[-numbers.last :]
    approved = sum(entry["outcome"] == APPROVED for entry in last)
    # Whole numbers throughout: a share a hair under the bar never reads as at it.
    level = TRUSTED if approved * 100 >= numbers.trusted_percent * len(last) else REVIEWED
    return Score(level, approved * 100 // len(last), len(last))


def score(conn: psycopg.Connection, dev: str) -> Score:
    """The dev's standing now.

    Raises:
        settings.BadNumbers: The trust numbers cannot be used, so nobody's level is known.
    """
    return score_of(entries(conn, dev), settings.numbers())


def level(dev: str, conn: psycopg.Connection | None = None) -> str:
    """How far Muxxy trusts this Muxxy dev: New, Reviewed or Trusted. The one function that says it. Anyone with no
    record is New."""
    if conn is not None:
        return score(conn, dev).level
    with db.session(READS, autocommit=True) as own:
        return score(own, dev).level


def _level_now(conn: psycopg.Connection, dev: str) -> str:
    """The dev's level, or New while the trust numbers cannot be used: nobody is trusted then, and a record still
    takes entries, so a dev whose role ends starts over whatever the numbers say."""
    try:
        return score(conn, dev).level
    except settings.BadNumbers:
        return NEW


def levels(conn: psycopg.Connection, devs: Iterable[str]) -> dict[str, Score]:
    """Each dev's standing, by email, from one read of the record."""
    wanted = sorted({_name(dev) for dev in devs})
    if not wanted:
        return {}
    numbers = settings.numbers()
    found: dict[str, list[dict[str, Any]]] = {dev: [] for dev in wanted}
    with db.step_as(conn, READS), conn.cursor(row_factory=dict_row) as cur:
        for row in cur.execute(
            "SELECT dev, outcome, task_id, at FROM planner.trust_record WHERE dev = ANY(%s) ORDER BY id", (wanted,)
        ).fetchall():
            found[row["dev"]].append(row)
    return {dev: score_of(record, numbers) for dev, record in found.items()}


# How long this process answers `is_trusted` from its last read. The goals' lists ask it of each goal they show. A
# merge and the press that allows one never read it: they work out the level afresh (change_authors.py).
KNOWN_SECONDS = 5.0
_known: dict[str, tuple[float, bool]] = {}


def is_trusted(user: str) -> bool:
    """Whether this person is a Muxxy dev now and trusted, for the access table (access_levels.level): what a page
    offers them. Answered from memory for a few seconds. Nobody is while the trust numbers cannot be used, and every
    list still answers."""
    dev = _name(user)
    read_at, known = _known.get(dev, (float("-inf"), False))
    if time.monotonic() - read_at < KNOWN_SECONDS:
        return known
    from meta_harness.planner import users

    with db.session(READS, autocommit=True) as conn:
        found = users.role_of(conn, dev) == "muxxy_dev" and _level_now(conn, dev) == TRUSTED
    _known[dev] = (time.monotonic(), found)
    return found


def forget() -> None:
    """Drops what `is_trusted` remembers, after a change to a record, a role or the numbers."""
    _known.clear()


def _held(conn: psycopg.Connection, dev: str) -> None:
    """Takes the dev's record for this transaction, so two entries added at once are counted one after the other."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"trust:{dev}",))


def _insert(
    conn: psycopg.Connection,
    dev: str,
    outcome: str,
    by: str,
    task_id: str | None = None,
    change: str | None = None,
    why: str | None = None,
    reason: str = "",
    yolo: bool = False,
) -> Added:
    """Adds one entry and says how the dev's level moved. The caller holds the record (`_held`)."""
    before = _level_now(conn, dev)
    with db.step_as(conn, READS):
        row = conn.execute(
            "INSERT INTO planner.trust_record (dev, outcome, task_id, change, why, reason, decided_by, yolo) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (dev, outcome, task_id, change, why, reason, by, yolo),
        ).fetchone()
    assert row is not None
    forget()
    return Added(int(row[0]), dev, outcome, before, _level_now(conn, dev))


def decided(
    conn: psycopg.Connection,
    dev: str,
    outcome: str,
    by: str,
    task_id: str,
    change: str,
    why: str,
    reason: str = "",
    yolo: bool = False,
) -> list[Added]:
    """Records what became of a change of the dev's that waited: approved, sent_back or withdrawn. A change has one
    such entry until the record is started over, so a second decision on it adds nothing. A spot check sent back
    starts the record over. Someone who is no Muxxy dev now gets none: their record started over as their role ended,
    and Muxxy closes what they left waiting because of that (former_devs.py), not for what is in it. Returns the
    entries added."""
    from meta_harness.planner import users

    dev = _name(dev)
    with conn.transaction():
        _held(conn, dev)
        with db.step_as(conn, READS):
            if users.role_of(conn, dev) != access_levels.MUXXY_DEV:
                return []
        if any(e["outcome"] in DECISIONS and e["change"] == change for e in standing_entries(entries(conn, dev))):
            return []
        added = [_insert(conn, dev, outcome, by, task_id, change, why, reason, yolo)]
        if outcome == SENT_BACK and why == SPOT_CHECK:
            added.append(_insert(conn, dev, STARTED_OVER, by, reason="A spot check was sent back"))
        return added


def start_over(conn: psycopg.Connection, dev: str, by: str, reason: str = "") -> list[Added]:
    """Starts the dev's record over: no entry before now counts, and the dev is New. A record with nothing that
    counts has nothing to start over, and gets no entry."""
    dev = _name(dev)
    with conn.transaction():
        _held(conn, dev)
        if not standing_entries(entries(conn, dev)):
            return []
        return [_insert(conn, dev, STARTED_OVER, by, reason=reason)]


# Merges, and the merges that undo them


def _lines_mark(lines: Sequence[str]) -> str:
    """A fingerprint of lines in order, blank ones and trailing spaces left out; "" for none."""
    said = [line.rstrip() for line in lines if line.strip()]
    return hashlib.sha256("\n".join(said).encode()).hexdigest() if said else ""


def fingerprint(files: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """What a merged change is known by later: for each file its path, the path it was moved from, and a fingerprint of
    the lines it gained and of those it lost. files: as the code host lists a pull request's, with each one's patch.
    A file with no patch, a binary one or one too large to show, has no fingerprints (`added` and `removed` None)."""
    kept = []
    for file in files:
        patch = file.get("patch")
        lines = str(patch).splitlines() if patch is not None else []
        kept.append(
            {
                "path": str(file.get("path") or ""),
                "previous_path": str(file.get("previous_path") or ""),
                "added": _lines_mark([line[1:] for line in lines if line.startswith("+")]) if patch else None,
                "removed": _lines_mark([line[1:] for line in lines if line.startswith("-")]) if patch else None,
            }
        )
    return kept


def undoes(later: Sequence[dict[str, Any]], earlier: Sequence[dict[str, Any]]) -> bool:
    """Whether a merged change undoes an earlier one: every file the earlier one changed gets back exactly the lines
    it lost and loses exactly the lines it gained. The later change may touch other files too. Fingerprints as
    `fingerprint` gives them. A change in which no file's lines can be compared is undone by none."""
    by_path = {file["path"]: file for file in later}
    compared = False
    for file in earlier:
        # A file the earlier change moved goes back to where it was.
        back = by_path.get(file["previous_path"] or file["path"])
        if back is None or (file["previous_path"] and back["previous_path"] != file["path"]):
            return False
        if back["added"] != file["removed"] or back["removed"] != file["added"]:
            return False
        compared = compared or bool(file["added"] or file["removed"])
    return compared


def merged(
    conn: psycopg.Connection,
    task_id: str,
    change: str,
    owner: str | None,
    files: Sequence[dict[str, Any]],
    reviewed_by: str | None = None,
    approval: dict[str, Any] | None = None,
) -> list[Added]:
    """Records a change that merged to Muxxy's own repo, and what it does to the trust records.

    owner: the goal's owner when they are a Muxxy dev, whose change it is; None for anyone else's, which is kept for
    nobody and may still undo a dev's. change: its pull request's address. files: as the code host lists them.
    reviewed_by: who approved it, None when it merged with no second person. approval: for a change whose approval
    adds an entry, its `why` and whether it was a YOLO; None when it adds none, as when it was sent back first.
    Returns the entries added. A change to docs alone adds nothing."""
    marks = fingerprint(files)
    paths = [path for mark in marks for path in (mark["path"], mark["previous_path"]) if path]
    if not deploys(paths):
        return []
    added: list[Added] = []
    if owner and reviewed_by and approval is not None:
        added += decided(
            conn, owner, APPROVED, reviewed_by, task_id, change, str(approval["why"]), yolo=bool(approval.get("yolo"))
        )
    added += _reverts(conn, change, marks, paths)
    if owner:
        with db.step_as(conn, READS):
            conn.execute(
                "INSERT INTO planner.muxxy_change (change, task_id, dev, files, reviewed_by) VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (change) DO NOTHING",
                (change, task_id, _name(owner), Jsonb(marks), reviewed_by),
            )
    return added


def _reverts(conn: psycopg.Connection, change: str, marks: list[dict[str, Any]], paths: list[str]) -> list[Added]:
    """Adds a reverted entry for each Muxxy dev's merged change this one undoes, unless it has one."""
    with db.step_as(conn, READS), conn.cursor(row_factory=dict_row) as cur:
        earlier = cur.execute(
            "SELECT change, task_id, dev, files FROM planner.muxxy_change m WHERE change <> %s AND EXISTS "
            "(SELECT 1 FROM jsonb_array_elements(m.files) f WHERE f->>'path' = ANY(%s)) ORDER BY merged_at",
            (change, paths),
        ).fetchall()
    added = []
    for one in earlier:
        if undoes(marks, one["files"]):
            added += _mark(conn, one["dev"], one["task_id"], one["change"], MUXXY, f"{change} undid it")
    return added


def _mark(conn: psycopg.Connection, dev: str, task_id: str, change: str, by: str, reason: str) -> list[Added]:
    """Adds the one reverted entry of a merged change. None when it has one."""
    with conn.transaction():
        _held(conn, dev)
        if _is_marked(entries(conn, dev), task_id):
            return []
        return [_insert(conn, dev, REVERTED, by, task_id, change, reason=reason)]


def _is_marked(record: Sequence[dict[str, Any]], task_id: str) -> bool:
    """Whether the change's last such entry says it was reverted, and not that the mark was removed."""
    marks = [e["outcome"] for e in record if e["task_id"] == task_id and e["outcome"] in (REVERTED, MARK_REMOVED)]
    return bool(marks) and marks[-1] == REVERTED


def mark_reverted(conn: psycopg.Connection, dev: str, task_id: str, by: str) -> list[Added]:
    """The sysadmin says a merged change of the dev's was reverted. A second mark adds nothing.

    Raises:
        errors.NotThere: The task has no merged change of the dev's that counts.
    """
    dev = _name(dev)
    with db.step_as(conn, READS):
        row = conn.execute(
            "SELECT change FROM planner.muxxy_change WHERE dev = %s AND task_id = %s ORDER BY merged_at DESC LIMIT 1",
            (dev, task_id),
        ).fetchone()
    if row is None:
        raise errors.NotThere(f"{task_id} is no merged change of {dev}'s. Reload the record and choose one it lists")
    return _mark(conn, dev, task_id, str(row[0]), by, "Marked by a sysadmin")


def remove_mark(conn: psycopg.Connection, dev: str, task_id: str, by: str) -> list[Added]:
    """Takes the reverted entry of a change off: it counts no more. The removal is an entry of its own.

    Raises:
        errors.NotThere: The change is not marked as reverted.
    """
    dev = _name(dev)
    with conn.transaction():
        _held(conn, dev)
        record = entries(conn, dev)
        if not _is_marked(record, task_id):
            raise errors.NotThere(f"{task_id} is not marked as reverted. Reload the record to see what is")
        change = next(e["change"] for e in reversed(record) if e["task_id"] == task_id and e["outcome"] == REVERTED)
        return [_insert(conn, dev, MARK_REMOVED, by, task_id, change)]


def changes(conn: psycopg.Connection, dev: str) -> list[dict[str, Any]]:
    """The dev's merged changes, newest first: the task and its title, the pull request, when it merged, who reviewed
    it (None for nobody), and whether it is marked as reverted."""
    record = entries(conn, dev)
    with db.step_as(conn, READS), conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            "SELECT m.change, m.task_id, t.title, m.reviewed_by, m.merged_at FROM planner.muxxy_change m "
            f"LEFT JOIN ({task_store.TASKS_TO_JOIN}) t ON t.id = m.task_id "
            "WHERE m.dev = %s ORDER BY m.merged_at DESC, m.change",
            (_name(dev),),
        ).fetchall()
    return [{**row, "reverted": _is_marked(record, row["task_id"])} for row in rows]


# Spot checks


def spot_check(conn: psycopg.Connection, task_id: str, one_in: int) -> bool:
    """Whether this task's change, a trusted dev's, is one the sysadmin reads all the same. Drawn from the task's id
    and a secret, so a task that runs again draws the same answer, and nobody can work it out from the id.

    Raises:
        errors.Fault: The secret is missing, so nothing can be drawn.
    """
    with db.step_as(conn, READS):
        row = conn.execute("SELECT secret FROM planner.trust_secret").fetchone()
    if row is None or not row[0]:
        raise errors.Fault("planner.trust_secret holds no secret, so no spot check can be drawn. Run `mh migrate`")
    drawn = hmac.new(str(row[0]).encode(), task_id.encode(), hashlib.sha256).digest()
    return int.from_bytes(drawn[:8], "big") % one_in == 0


# Over time, and who is told


def over_time(record: Sequence[dict[str, Any]], numbers: Numbers) -> list[tuple[datetime, Score]]:
    """The dev's standing after each entry, oldest first, by these numbers: what User activity draws."""
    return [(entry["at"], score_of(record[: at + 1], numbers)) for at, entry in enumerate(record)]


def tell(events: Any, added: Sequence[Added]) -> None:
    """Says that entries were added, once the caller's transaction has ended. Each entry's event names no goal, task or
    owner, so only sysadmins receive it (owners.event_clause). A dev whose level moved is told of that alone, on an
    event that names only them, and the first time they reach Trusted they get a notice, once ever."""
    from meta_harness.planner import notices

    for one in added:
        events.emit(
            "trust_entry_added",
            {"email": one.dev, "outcome": one.outcome},
            actor="planner",
            event_id=stable_event_id("trust_entry_added", one.id),
        )
        if one.before != one.after:
            events.emit(
                "trust_level_changed",
                {"owner": one.dev},
                actor="planner",
                event_id=stable_event_id("trust_level_changed", one.id),
            )
        if one.after == TRUSTED:
            facts = {"label": "Your trust level"}
            notices.add(events, one.dev, notices.TRUSTED, notices.TRUSTED, link="/settings#trust", facts=facts)
