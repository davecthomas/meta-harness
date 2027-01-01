"""Each logged problem, kept for a week, with its kind and priority worked out again at each sweep.

`problems.recent` holds one day of `service_problem` events, and at most 300 of them, so it cannot say how long a
problem went on or how many tasks it named in a week. `ingest` reads each new event once, after the position it
read last (`health_cursor`), into one row for the problem and one for the sighting. `refresh` works out each
problem's kind, priority and state from its last week of sightings, and forgets sightings and problems older than
that. `sweep` does both, and is what the planner calls at each pass. `listed`, `dismiss`, `choose_kind` and
`send` are the Health page's: what it shows, and what a sysadmin decides on a problem's row, which every sweep keeps.
"""

import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, NamedTuple
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness import db, problems
from meta_harness.events import problem as reports
from meta_harness.health import deploys, feeds, policy, reading, rules, trend
from meta_harness.health.reading import SETTLED
from meta_harness.planner import store as planner_store
from meta_harness.run_service import rows as run_rows
from meta_harness import errors

log = logging.getLogger("meta_harness.health")

# How many events one read takes, and how many reads one ingest makes at most: a backlog is read over sweeps.
PAGE = 500
PAGES = 20
# How long a problem is kept once it stops: a week, the window its kind and priority are read over.
WEEK = timedelta(days=7)
# The health code's own logger.
OWN_LOGGER = "meta_harness.health"
# Where the health code's lines are, and the words a message about it holds.
OWN_PATHS = ("meta_harness/health/", "meta_harness/planner/health_api.py")
OWN_WORDS = "system health"
# How many of a problem's different messages are kept for the issue it is filed as.
SAMPLES = 3
# How many of a problem's shapes of the week its check reads (shapes), the most logged first.
SHAPES = 20
# A number in a message, with a unit after it or none: a count, a time, a size. A message's shape folds each to "#"
# and keeps every word that holds a letter, so a route or a file it names stays.
NUMBER = re.compile(r"(?<![\w/.:#-])[-+]?\d+(?:[.,:]\d+)*(?:%|[A-Za-z]{1,2})?(?![\w/-])")
# An id: a goal's or a task's, a UUID, or a hex digest. Folded too: it names no page or file, and each one would
# make a shape of its own.
ID = re.compile(
    r"\b(?:[tg]-[0-9a-f]{12}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|(?=[0-9a-f]*\d)[0-9a-f]{7,40})\b"
)
# The first entry of a System health goal's source; the second is its problem's signature (health/goals.py).
SOURCE = "system_health"


def signed(payload: dict[str, Any]) -> tuple[str, str]:
    """The signature of the problem a service_problem event reports, and its template signature. Version 3 sends
    both. A version 2 event's signature is the template alone, so the problem's is worked out from it and the
    event's path, as version 3 would have sent it; a version 1 event says no path, and its signature is both."""
    name = str(payload.get("signature") or "")
    if payload.get("template_signature"):
        return name, str(payload["template_signature"])
    path = str(payload.get("path") or "")
    return (problems.with_path(name, path) if name and path else name), name


def shape(message: str) -> str:
    """A message with its numbers and ids folded to "#" and every other word kept: what the times a line was logged
    for one page, route or file share, and what tells them apart from the times it was logged for another. "Reads
    of /v1/overview ran over 2.0s: 5 since the last warning" is "Reads of /v1/overview ran over #: # since the last
    warning"."""
    return " ".join(NUMBER.sub("#", ID.sub("#", message)).split())


def _sighted(conn: psycopg.Connection, event: dict[str, Any], sent: datetime, now: datetime) -> None:
    """Records one service_problem event: its sighting, and its problem's row as the newest event says it.
    A version 1 event names its tasks and goals from its message, says nothing of where it was logged, and
    leaves a problem's mark as it was; a version 2 event's mark, or none, replaces it."""
    times = reports.observed(event, sent)
    if times is None or times[1] < now - WEEK:
        return
    first, at = times
    payload = event["payload"]
    position = reading.position(event)
    current_version = event.get("schema_version") == reports.VERSION
    if current_version:
        # Claim the batch before updating even the description. A retry can arrive under a new position.
        failure = payload.get("failure") or {}
        source = payload["source_id"]
        key = failure.get("scoped_key") or f"{source}:{payload['signature']}"
        receipt = conn.execute(
            "INSERT INTO planner.health_observation "
            "(observation_id, source_id, scoped_key, final_attempt, position, first_at, last_at, reported_at, received_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING position",
            (payload["observation_id"], source, key, failure.get("final_attempt"), position, first, at, sent, now),
        ).fetchone()
        if receipt is None:
            return
    name, template = signed(payload)
    if not name:
        return
    message = str(payload.get("message") or "")
    named = payload.get("named")
    named = sorted({str(n) for n in named}) if isinstance(named, list) else sorted(set(problems.NAMED.findall(message)))
    mark = payload.get("mark") if payload.get("mark") in problems.MARKS else None
    if mark == problems.PERSON:
        # A person's request Muxxy refused is theirs to change: the reporter never sends one, and none is kept.
        return
    second = "logger" in payload
    named_fix = payload.get("fix_at")
    fix_at = named_fix if isinstance(named_fix, str) and problems.FIX_AT.match(named_fix) else None
    service, level = str(payload.get("service") or "a service"), str(payload.get("level") or "ERROR")
    made = conn.execute(
        "INSERT INTO planner.health_problem (signature, template_signature, service, logger, level, path, line, "
        "message, mark, fix_at, first_seen, last_seen, samples) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, ARRAY[%s]) "
        "ON CONFLICT (signature) DO UPDATE SET service = EXCLUDED.service, "
        "template_signature = COALESCE(health_problem.template_signature, EXCLUDED.template_signature), "
        # The three newest different messages, which a filed issue quotes.
        "samples = CASE WHEN EXCLUDED.message = ANY(health_problem.samples) THEN health_problem.samples "
        "ELSE (ARRAY[EXCLUDED.message] || health_problem.samples)[1:%s] END, "
        "logger = COALESCE(NULLIF(EXCLUDED.logger, ''), health_problem.logger), level = EXCLUDED.level, "
        "path = COALESCE(NULLIF(EXCLUDED.path, ''), health_problem.path), "
        "line = COALESCE(EXCLUDED.line, health_problem.line), message = EXCLUDED.message, "
        "mark = CASE WHEN %s THEN EXCLUDED.mark ELSE health_problem.mark END, "
        # Where a setup problem is fixed: kept until an event names another, so an event from a service still on
        # an older version, during a deploy, never clears it.
        "fix_at = COALESCE(EXCLUDED.fix_at, health_problem.fix_at), "
        # A row kept past its quiet week for a sysadmin's choice starts again when the problem comes back.
        "first_seen = CASE WHEN health_problem.last_seen < EXCLUDED.first_seen - interval '7 days' "
        "THEN EXCLUDED.first_seen ELSE LEAST(health_problem.first_seen, EXCLUDED.first_seen) END, "
        # Preserve the last known bound on legacy frames before a newer message advances last_seen.
        "frames_at = CASE WHEN health_problem.frames IS NOT NULL "
        "THEN COALESCE(health_problem.frames_at, health_problem.last_seen) END, "
        "last_seen = EXCLUDED.last_seen, updated_at = now() "
        "WHERE health_problem.last_seen <= EXCLUDED.last_seen "
        # Whether the row is new: xmax is 0 on a row this statement inserted.
        "RETURNING (xmax = 0)",
        (
            name,
            template,
            service,
            str(payload.get("logger") or ""),
            level,
            str(payload.get("path") or ""),
            payload.get("line") if isinstance(payload.get("line"), int) else None,
            message,
            mark,
            fix_at,
            first,
            at,
            message,
            SAMPLES,
            second,
        ),
    ).fetchone()
    if made is None:
        # A late report corrects history without replacing the newest description or mark.
        conn.execute(
            "UPDATE planner.health_problem SET first_seen = %s WHERE signature = %s AND first_seen > %s",
            (first, name, first),
        )
    elif made[0] and template and template != name:
        _inherit(conn, name, template)
    raised = payload.get("frames")
    if isinstance(raised, list) and raised:
        # Where the exception the record carried was raised (problems.frames), kept from the newest report that
        # carried one: a filed issue names a cause from these alone (health/filing.py).
        kept = [str(frame)[: problems.FRAME_CHARS] for frame in raised[-problems.FRAMES :]]
        conn.execute(
            "UPDATE planner.health_problem SET frames = %s, frames_at = %s WHERE signature = %s "
            "AND (frames IS NULL OR COALESCE(frames_at, last_seen) <= %s)",
            (kept, at, name, at),
        )
    count = max(1, int(payload.get("count") or 1))
    # The reporter sends its newest message alone, so the records it held take that message's shape.
    shaped = shape(message)
    if current_version and count > 1:
        # The earlier records count from the start of their interval. Only the last one's IDs belong at its end.
        conn.execute(
            "INSERT INTO planner.health_sighting (signature, position, at, service, level, count, named, shape) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (name, -position, first, service, level, count - 1, payload["earlier_named"], shaped),
        )
        count, named = 1, payload["last_named"]
    held_through = sent if not current_version and count > 1 and first < sent else None
    conn.execute(
        "INSERT INTO planner.health_sighting (signature, position, at, service, level, count, named, shape, held_through) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
        (name, position, at, service, level, count, named, shaped, held_through),
    )


# Every table that names a problem by its signature, besides health_problem: what resign moves with a row.
NAMED_BY_SIGNATURE = ("planner.health_spend",)
# How far along a row's state is, for which of two rows a merge keeps: the one a sysadmin or a fix took further.
FURTHER = {rules.SEEN: 1, rules.SUGGESTED: 2, rules.FILED: 3, rules.DISMISSED: 5}
# What a row describes of its newest event, which a merge takes from the row the newer events reached.
NEWEST = ("service", "logger", "level", "path", "line", "message", "mark", "samples")


def _inherit(conn: psycopg.Connection, signature: str, template: str) -> None:
    """Gives a new row the lasting choices of the row moved from its template signature, which another file logged
    under the same template before signatures included the file: a kind a sysadmin chose, a dismissal for good, and
    what holds it for a sysadmin (a dismissal once, a fix that came back, a fix that ended unmerged) or what a
    sysadmin decided on that (sent_at). So a problem the sysadmin settled never comes back as new because it was
    logged from another file."""
    conn.execute(
        "UPDATE planner.health_problem n SET kind_chosen = m.kind_chosen, kind_chosen_by = m.kind_chosen_by, "
        "first_dismissed_at = m.first_dismissed_at, regressed_count = m.regressed_count, "
        "auto_failed_at = m.auto_failed_at, sent_at = m.sent_at, "
        "state = CASE WHEN m.state = 'dismissed' AND m.dismissed_until IS NULL THEN 'dismissed' ELSE n.state END, "
        "dismissed_for = CASE WHEN m.state = 'dismissed' AND m.dismissed_until IS NULL THEN m.dismissed_for END, "
        "dismissed_reason = CASE WHEN m.state = 'dismissed' AND m.dismissed_until IS NULL "
        "THEN m.dismissed_reason END, "
        "dismissed_by = CASE WHEN m.state = 'dismissed' AND m.dismissed_until IS NULL THEN m.dismissed_by END, "
        "dismissed_at = CASE WHEN m.state = 'dismissed' AND m.dismissed_until IS NULL THEN m.dismissed_at END "
        "FROM (SELECT * FROM planner.health_problem WHERE split_from = %s AND signature <> %s "
        "ORDER BY last_seen DESC LIMIT 1) m WHERE n.signature = %s",
        (template, signature, signature),
    )


def _further(row: dict[str, Any]) -> int:
    if row["state"] == rules.DISMISSED and row.get("dismissed_until") is None:
        return 6
    return FURTHER.get(row["state"], 4)


def _merged(old: dict[str, Any], kept: dict[str, Any]) -> dict[str, Any]:
    """One row from two rows of the same problem: the one taken further (dismissed for good, then dismissed, a fix
    under way or done, filed, suggested, seen; the newer on a tie) with what it lacks from the other, the newest
    event's description, the earliest first sighting and dismissal and failed start, the latest last sighting, and
    the most times it came back."""
    base, other = (old, kept) if _further(old) > _further(kept) else (kept, old)
    merged = {column: base[column] if base[column] is not None else other[column] for column in kept}
    newer = kept if kept["last_seen"] >= old["last_seen"] else old
    merged.update({column: newer[column] for column in NEWEST})
    exceptions = [row for row in (kept, old) if row.get("frames")]
    if exceptions:
        latest = max(exceptions, key=lambda row: row["frames_at"] or row["last_seen"])
        merged.update(frames=latest["frames"], frames_at=latest["frames_at"] or latest["last_seen"])
    for column, pick in (
        ("first_seen", min), ("last_seen", max), ("first_dismissed_at", min), ("auto_failed_at", min),
        ("regressed_count", max),
    ):  # fmt: skip
        values = [row[column] for row in (old, kept) if row[column] is not None]
        merged[column] = pick(values) if values else None
    return merged


def _write(conn: psycopg.Connection, row: dict[str, Any], insert: bool) -> None:
    """Writes a whole row of health_problem: a new one, or over the one with its signature."""
    values = {c: Jsonb(v) if isinstance(v, dict) else v for c, v in row.items() if c != "updated_at"}
    columns = list(values)
    if insert:
        query = sql.SQL("INSERT INTO planner.health_problem ({}) VALUES ({})").format(
            sql.SQL(", ").join(map(sql.Identifier, columns)), sql.SQL(", ").join(sql.Placeholder() * len(columns))
        )
        conn.execute(query, list(values.values()))
        return
    sets = [c for c in columns if c != "signature"]
    query = sql.SQL("UPDATE planner.health_problem SET {}, updated_at = now() WHERE signature = %s").format(
        sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(c)) for c in sets)
    )
    conn.execute(query, [values[c] for c in sets] + [row["signature"]])


def resign(conn: psycopg.Connection) -> int:
    """Moves each row keyed by a signature from before version 3 (16 hex digits, the logger and the template alone)
    to the signature version 3 sends for its file, so the next event of the problem finds its row. Returns how many
    rows moved. Never raises: a failure is logged, and the next ingest tries again.

    The row moves whole, with every choice a sysadmin made on it, its issue, its goal and its fix, and so do its
    sightings, its spend and its System health goal's source. Its old signature is kept as its
    template signature, which its issue's body names, and as split_from, which a Health page call naming it and a
    new row from another file read. When a row already holds the new signature (the planner still running the old
    code ingested a version 3 event), the two are merged. A row with no path keeps its signature, as a version 1
    event with none does. A row keyed by a version 3 signature is never worked out again: an event fills its
    template signature.

    It runs before each ingest, since the planner still running the old code keys rows by the old signature until
    the deploy restarts it, so a one-time migration could leave rows it wrote after."""
    try:
        return _resign(conn) + _resign_messages(conn)
    except Exception as err:  # noqa: BLE001 - the ingest goes on; each event finds or makes its row all the same
        log.error(
            "system health could not move the problems kept before signatures included their file: %s: %s. The next "
            "pass tries again; until then such a problem's new events land on a new row",
            type(err).__name__, err, extra={"problem": "defect"},
        )  # fmt: skip
        return 0


def _move(
    conn: psycopg.Connection,
    cur: psycopg.Cursor[dict[str, Any]],
    old: dict[str, Any],
    new: str,
    **named: Any,
) -> None:
    """Moves a row whole to the signature `new`, merged into the row already there, with its sightings, what names
    it by signature and its System health goal's source. `named` are the columns the moved row takes."""
    signature = str(old["signature"])
    kept = cur.execute("SELECT * FROM planner.health_problem WHERE signature = %s FOR UPDATE", (new,)).fetchone()
    row = _merged(old, kept) if kept else dict(old)
    row.update(signature=new, **named)
    _write(conn, row, insert=kept is None)
    cur.execute(
        "INSERT INTO planner.health_sighting (signature, position, at, service, level, count, named, shape, held_through) "
        "SELECT %s, position, at, service, level, count, named, shape, held_through FROM planner.health_sighting "
        "WHERE signature = %s ON CONFLICT DO NOTHING",
        (new, signature),
    )
    for table in NAMED_BY_SIGNATURE:
        cur.execute(
            sql.SQL("UPDATE {} SET signature = %s WHERE signature = %s").format(sql.Identifier(*table.split("."))),
            (new, signature),
        )
    planner_store.rename_source(conn, (SOURCE, signature), (SOURCE, new))
    # Its sightings go with it: they were copied to the new signature above.
    cur.execute("DELETE FROM planner.health_problem WHERE signature = %s", (signature,))


def _resign(conn: psycopg.Connection) -> int:
    moved = 0
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            "SELECT * FROM planner.health_problem WHERE template_signature IS NULL AND signature ~ %s "
            "ORDER BY signature FOR UPDATE",
            (problems.TEMPLATE_ONLY.pattern,),
        ).fetchall()
        for old in rows:
            signature = str(old["signature"])
            if not old["path"]:
                cur.execute(
                    "UPDATE planner.health_problem SET template_signature = signature WHERE signature = %s",
                    (signature,),
                )
                continue
            new = problems.with_path(signature, str(old["path"]))
            _move(conn, cur, old, new, template_signature=signature, split_from=signature)
            moved += 1
    if moved:
        log.info("system health moved %s problems to signatures that include their file", moved)
    return moved


def _resign_messages(conn: psycopg.Connection) -> int:
    """Moves each row whose signature was made from a message that held its values (a library's f-string, as
    Temporal's) to the signature made from the message with its values replaced, so one log line is one row. A row
    is moved only when a message it kept, hashed as before, gives its signature: that proves the log call had no
    values of its own, so the kept message is the template. Rows of one line merge, and each keeps its sightings
    and its issue. A moved row's old signature is kept as split_from, unless it holds one."""
    moved = 0
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            "SELECT signature, logger, path, message, samples FROM planner.health_problem "
            "WHERE path <> '' AND logger <> '' ORDER BY signature"
        ).fetchall()
        for row in rows:
            signature, path = str(row["signature"]), str(row["path"])
            for text in [row["message"], *(row["samples"] or [])]:
                if (
                    not isinstance(text, str)
                    or problems.with_path(problems.hashed(row["logger"], text), path) != signature
                ):
                    continue
                new = problems.with_path(problems.hashed(row["logger"], problems.masked(text)), path)
                if new != signature:
                    old = cur.execute(
                        "SELECT * FROM planner.health_problem WHERE signature = %s FOR UPDATE", (signature,)
                    ).fetchone()
                    if old is not None:
                        _move(conn, cur, old, new, split_from=old["split_from"] or signature)
                        moved += 1
                break
    if moved:
        log.info(
            "system health moved %s problems to signatures made from their message with its values replaced", moved
        )
    return moved


def current(conn: psycopg.Connection, signature: str) -> str:
    """The signature a problem is kept under now: its own, or, for a signature from before version 3 that a Health
    page or a call in flight still holds, the row's that was moved from it. Unchanged when neither is kept."""
    if conn.execute("SELECT 1 FROM planner.health_problem WHERE signature = %s", (signature,)).fetchone():
        return signature
    row = conn.execute(
        "SELECT signature FROM planner.health_problem WHERE split_from = %s ORDER BY last_seen DESC LIMIT 1",
        (signature,),
    ).fetchone()
    return str(row[0]) if row else signature


def ingest(conn: psycopg.Connection, events: Any, now: datetime | None = None) -> int:
    """Reads the service_problem events after the last position read, each once, and records those of the last
    week. Returns how many it read. It stops at the first event too new to have settled, which the next sweep
    reads. A read that fails raises, and the next sweep goes on from where this one stopped. A row keyed before
    signatures included the file is moved first (resign)."""
    now = now or datetime.now(UTC)
    resign(conn)
    read = 0
    through: datetime | None = None
    for _ in range(PAGES):
        row = conn.execute("SELECT position FROM planner.health_cursor WHERE id = 1").fetchone()
        after = int(row[0]) if row else 0
        settled = reading.settled(events.read(after, PAGE, event_type=problems.EVENT).get("events") or [], now)
        with conn.transaction():
            for event, at in settled:
                # An event older than the week a problem is read over, or with no time, counts for nothing.
                if at is not None and now - at <= WEEK:
                    _sighted(conn, event, at, now)
            if settled:
                last = reading.position(settled[-1][0])
                conn.execute("UPDATE planner.health_cursor SET position = %s WHERE id = 1", (last,))
        read += len(settled)
        if len(settled) < PAGE:
            # Caught up: every event that has settled is read.
            through = now - SETTLED
            break
    if through is not None:
        # A full page cannot establish a boundary: a later position may hold an earlier occurrence.
        conn.execute(
            "UPDATE planner.health_cursor SET read_through = GREATEST(COALESCE(read_through, %s), %s) WHERE id = 1",
            (through, through),
        )
    return read


def read_through(conn: psycopg.Connection) -> datetime | None:
    """Leave room for the reporter's last batch before verification counts a quiet day."""
    row = conn.execute("SELECT read_through FROM planner.health_cursor WHERE id = 1").fetchone()
    return row[0] - timedelta(seconds=problems.REPORT_SECONDS) if row and row[0] else None


def _sightings(conn: psycopg.Connection, since: datetime, only: str | None = None) -> dict[str, list[rules.Sighting]]:
    """The sightings since a time, by problem. A single earlier record occurred exactly at the first time.
    Several earlier records (negative position) span an interval bounded by the last occurrence.
    A legacy batch has only its send time as an upper bound, never as a new sighting."""
    found: dict[str, list[rules.Sighting]] = {}
    rows = conn.execute(
        "SELECT s.signature, s.at, s.service, s.level, s.count, s.named, COALESCE(s.held_through, final.at) "
        "FROM planner.health_sighting s "
        "LEFT JOIN planner.health_sighting final ON s.position < 0 AND s.count > 1 AND final.signature = s.signature "
        "AND final.position = -s.position WHERE s.at >= %s AND (%s::text IS NULL OR s.signature = %s)",
        (since, only, only),
    ).fetchall()
    for signature, at, service, level, count, named, until in rows:
        found.setdefault(signature, []).append(rules.Sighting(at, service, level, count, tuple(named or ()), until))
    return found


def seen_after(conn: psycopg.Connection, signature: str, after: datetime) -> list[rules.Sighting]:
    """The problem's sightings after a time that no deploy may have caused (health/deploys.py): what a fix's check
    and an issue's follow-up count, so a deploy's restarts never undo a fix or open a closed issue again."""
    seen = [s for s in _sightings(conn, after, signature).get(signature, []) if s.at > after]
    return deploys.outside(seen, deploys.windows(conn, after))


def shapes(conn: psycopg.Connection, signature: str, now: datetime) -> tuple[list[tuple[str, int]], int]:
    """The problem's messages of the last week by shape, the most logged first, at most SHAPES, each with how many
    times it was logged; and how many times it was logged before shapes were kept, which have none."""
    since = now - WEEK
    found = conn.execute(
        "SELECT shape, sum(count) FROM planner.health_sighting WHERE signature = %s AND at > %s AND shape IS NOT NULL "
        "GROUP BY shape ORDER BY 2 DESC, 1 LIMIT %s",
        (signature, since, SHAPES),
    ).fetchall()
    row = conn.execute(
        "SELECT COALESCE(sum(count), 0) FROM planner.health_sighting WHERE signature = %s AND at > %s "
        "AND shape IS NULL",
        (signature, since),
    ).fetchone()
    return [(str(text), int(times)) for text, times in found], int(row[0]) if row else 0


def week_counts(conn: psycopg.Connection, now: datetime) -> dict[str, int]:
    """How many times each problem was logged in the last week, as its card counts it (_counts)."""
    rows = conn.execute(
        "SELECT signature, sum(count) FROM planner.health_sighting WHERE at >= %s GROUP BY signature", (now - WEEK,)
    ).fetchall()
    return {str(signature): int(times) for signature, times in rows}


def _worked(
    conn: psycopg.Connection,
    problem: dict[str, Any],
    seen: list[rules.Sighting],
    behind: bool,
    lines: rules.Lines,
    suggestions: bool,
    now: datetime,
    may_rise: bool = True,
    windows: list[deploys.Window] | None = None,
    decides: bool = False,
    check: rules.CauseCheck | None = None,
) -> rules.Applies | None:
    """Works out one problem's kind, priority and state again, keeps what changed, and updates the row in place.
    decides: this is a sweep, which also decides whether the problem still applies (rules.applies). check: what a
    check of its cause found, or None for a cause that cannot be checked. Returns the answer it had before when
    this pass changed it, so the sweep records the change.
    A kind a sysadmin chose wins over the rules'. may_rise: whether a rise to high may end a timed dismissal. Only
    a sweep's new sightings may: a kind changed by hand never lifts a dismissal. windows: the deploys of the week.
    A problem seen only inside them is the deploy's, unless its log call marked it setup, or it is filed or a fix is under way for it, which keep
    their kind. One seen outside them too is judged by those sightings: the ones inside count nothing, but a
    problem that goes on across a deploy still goes on (deploys.bridged)."""
    was = rules.Priority(problem["priority"], problem["high_by"], problem["quiet_since"])
    found = windows or []
    # A setup problem is a person's to fix and no restart causes it, so a sighting in a window counts as one outside.
    kept = seen if problem["mark"] == rules.SETUP else deploys.outside(seen, found)
    by_deploy = bool(seen) and not kept and problem["state"] not in (rules.FILED, rules.FIXING, *rules.KEPT)
    of_kind = problem.get("kind_chosen") or (
        rules.DEPLOY if by_deploy else rules.kind(problem["mark"], kept, behind, lines, now, was)
    )
    now_is = rules.priority(of_kind, deploys.bridged(seen, found), lines, now, was, problem["mark"])
    seen = kept
    dismissal = rules.Dismissal(problem.get("dismissed_until")) if problem["state"] == rules.DISMISSED else None
    rose = may_rise and now_is.priority == rules.HIGH and was.priority != rules.HIGH
    state = rules.state(
        problem["state"], of_kind, suggestions, rose, now - problem["last_seen"] <= WEEK, now, dismissal
    )
    # A defect only for how many tasks shared it, unless a sysadmin chose its kind or an outage is behind it.
    is_shared = of_kind == rules.DEFECT and not problem.get("kind_chosen") and rules.shared(problem["mark"], seen)
    if is_shared != problem.get("shared_work"):
        conn.execute(
            "UPDATE planner.health_problem SET shared_work = %s WHERE signature = %s", (is_shared, problem["signature"])
        )
        problem["shared_work"] = is_shared
    if (of_kind, now_is, state) != (problem["kind"], was, problem["state"]):
        # A problem that leaves dismissed forgets the dismissal: its next one is the sysadmin's new choice.
        left = problem["state"] == rules.DISMISSED and state != rules.DISMISSED
        conn.execute(
            "UPDATE planner.health_problem SET kind = %s, priority = %s, high_by = %s, quiet_since = %s, state = %s, "
            "dismissed_for = CASE WHEN %s THEN NULL ELSE dismissed_for END, "
            "dismissed_until = CASE WHEN %s THEN NULL ELSE dismissed_until END, "
            "dismissed_reason = CASE WHEN %s THEN NULL ELSE dismissed_reason END, "
            "dismissed_by = CASE WHEN %s THEN NULL ELSE dismissed_by END, "
            "dismissed_at = CASE WHEN %s THEN NULL ELSE dismissed_at END, "
            "updated_at = now() WHERE signature = %s",
            (of_kind, now_is.priority, now_is.high_by, now_is.quiet_since, state, *[left] * 5, problem["signature"]),
        )
        if left:
            problem.update(dismissed_for=None, dismissed_until=None, dismissed_reason=None, dismissed_by=None)
    problem.update(
        kind=of_kind, priority=now_is.priority, high_by=now_is.high_by, quiet_since=now_is.quiet_since, state=state
    )
    if not decides:
        return None
    had = rules.Applies(applying(problem), str(problem.get("applies_reason") or ""))
    answer = rules.applies(state, of_kind, problem["last_seen"], now, check if of_kind == rules.SETUP else None, had)
    if answer == had:
        return None
    conn.execute(
        "UPDATE planner.health_problem SET applies = %s, applies_reason = %s, updated_at = now() WHERE signature = %s",
        (answer.yes, answer.why, problem["signature"]),
    )
    problem.update(applies=answer.yes, applies_reason=answer.why)
    # Only whether it applies is news to the pages and to what needs the operator: a new reason alone is not.
    return had if answer.yes != had.yes else None


def _cause(problem: dict[str, Any]) -> tuple:
    return problem["signature"], problem["fix_at"], problem["path"], problem["message"]


def _checks(
    conn: psycopg.Connection, check: Callable[[dict[str, Any]], rules.CauseCheck | None]
) -> dict[tuple, rules.CauseCheck | None]:
    """Read permissions and settings before taking the switch lock. A changed cause waits for the next sweep."""
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            "SELECT signature, fix_at, path, message FROM planner.health_problem WHERE COALESCE(kind_chosen, mark)=%s",
            (rules.SETUP,),
        ).fetchall()
    return {_cause(row): check({**row, "kind": rules.SETUP}) for row in rows}


def refresh(
    conn: psycopg.Connection,
    outage: Callable[[dict[str, Any]], bool] = lambda problem: False,
    lines: rules.Lines = rules.Lines(),
    now: datetime | None = None,
    suggestions: bool = True,
    check: Callable[[dict[str, Any]], rules.CauseCheck | None] | None = None,
    changed: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Works out each problem's kind, priority and state again from its last week, decides whether each still
    applies, forgets what is older than a week, and returns the problems. outage: whether an outside system's
    outage is behind a problem (actions.waits_out, given the problem's service, message and last_at). suggestions:
    the System health setting, which lets a defect move on to suggested. check: what a check of a problem's cause
    found (health/checks.py). changed: filled with each problem whose answer to "does it still apply" this pass
    changed.

    The rows are locked while they are worked out, so a dismissal or a kind the Health page commits meanwhile
    waits for this pass and is never written over with what the pass read before it. The page's calls lock one
    row each and hold no other, so the two never wait on each other in a circle."""
    from meta_harness.health import decision_store, setup_feed

    now = now or datetime.now(UTC)
    before = decision_store.generation(conn)
    evaluate = before.live == "legacy" or before.can_roll_back(now)
    checks = _checks(conn, check) if evaluate and check else {}
    with conn.transaction():
        generation = decision_store.generation(conn, lock=True)
        if (generation.live, generation.run_id) != (before.live, before.run_id):
            return []
        legacy = generation.live == "legacy"
        setup_feed.retain_permissions(conn, now)
        # A week without a sighting ends the legacy log entry, not a direct permission check.
        # A sysadmin's choice outlives it: a chosen kind, or a dismissal for good, is kept for the signature.
        # So is a problem a fix is under way for, or waits on, and a verified one for the week after its verification.
        # So is one whose issue is open and went without System health's label (labeled): no label finds that issue,
        # so the row is the one way back to it when the problem comes back. Once the issue closes, or is gone from
        # the tracker, the row goes.
        conn.execute(
            f"DELETE FROM planner.health_problem WHERE NOT {CURRENT} AND kind_chosen IS NULL "
            "AND NOT (state = 'dismissed' AND dismissed_until IS NULL) "
            "AND NOT (issue_labeled IS FALSE AND issue_ref IS NOT NULL AND issue_closed_at IS NULL "
            "AND issue_missing_at IS NULL) "
            "AND (%s OR (issue_ref IS NULL AND goal_id IS NULL AND fix_task_id IS NULL AND filing_since IS NULL "
            "AND NOT EXISTS (SELECT FROM planner.health_decision d WHERE d.expired_at IS NULL "
            "AND d.record->>'signature'=health_problem.signature)))",
            (now - WEEK, list(rules.KEPT), rules.VERIFIED, now - WEEK, generation.run_id is None),
        )
        conn.execute("DELETE FROM planner.health_sighting WHERE at < %s", (now - WEEK,))
        conn.execute("DELETE FROM planner.health_observation WHERE last_at < %s", (now - WEEK,))
        deploys.forget(conn, now - WEEK)
        with conn.cursor(row_factory=dict_row) as cur:
            found = cur.execute("SELECT * FROM planner.health_problem ORDER BY signature FOR UPDATE").fetchall()
        found.sort(key=lambda p: p["last_seen"], reverse=True)
        week = _sightings(conn, now - WEEK)
        windows = deploys.windows(conn, now - WEEK)
        for problem in found:
            behind = outage({**problem, "last_at": problem["last_seen"].isoformat()})
            seen = week.get(problem["signature"], [])
            cause = checks.get(_cause(problem), rules.CauseCheck(None, "")) if check else None
            had = _worked(
                conn,
                problem,
                seen,
                behind,
                lines,
                suggestions,
                now,
                may_rise=legacy,
                windows=windows,
                decides=evaluate,
                check=cause,
            )
            if legacy and had is not None and changed is not None:
                changed.append(problem)
    return [p for p in found if now - p["last_seen"] <= WEEK]


# Whether a problem belongs on the Health page's list of the week: seen in it, a fix under way or waiting on its
# deploy, or verified in it. Its values: the week's start, rules.KEPT, rules.VERIFIED and the week's start again.
CURRENT = "(last_seen >= %s OR state = ANY(%s) OR (state = %s AND verified_at >= %s))"
# A rollback must read the problem and its version together. Even a choice undone between
# reads changes xmin, while counts from the separate sightings table do not.
VERSIONED = "*, xmin::text::bigint AS revision"


# What the decisions read of a problem as the Health page shows it (decisions.result, evidence.gather, fix_feed.observe).
DECIDES = (
    "state", "kind", "kind_chosen", "priority", "last_seen", "fix_at", "dismissed", "fix", "check", "issue", "buttons",
    "goal_id", "task_id", "pattern", "held", "left_out", "goal_ended", "regressed",
)  # fmt: skip
# DECIDES of each problem as the last sweep left it. None before the first.
_decided_by: dict[str, list[Any]] | None = None


def sweep(
    events: Any,
    outage: Callable[[dict[str, Any]], bool] = lambda problem: False,
    lines: rules.Lines = rules.Lines(),
    suggestions: bool = True,
    check: Callable[[dict[str, Any]], rules.CauseCheck | None] | None = None,
    now: datetime | None = None,
) -> None:
    """Reads what was reported since the last sweep and works out every problem again, with the sysadmin's lines
    for a high defect (the System health settings' `high.*`) and their `suggestions`. It records each problem
    whose answer to "does it still apply" changed, so every open page follows. It also says when the deploys changed,
    or anything the decisions read of a problem, whoever changed it (feeds.changed). Never raises: system health is
    worth no sweep of the planner's, and a failure here is logged and tried again at the next."""
    global _decided_by
    changed: list[dict[str, Any]] = []
    # One time for both reads: a sighting settles with the deploy it was logged in, never before it.
    read_at = now or datetime.now(UTC)
    new_deploys = 0
    try:
        with db.session(autocommit=True) as conn:
            try:
                new_deploys = deploys.ingest(conn, events, read_at)
                ingest(conn, events, read_at)
            except Exception as err:  # noqa: BLE001 - what is already kept is still worked out below
                # The event service's own reads retry and log their failure; this says what it held up.
                log.warning(
                    "system health read no new problems this pass: %s. The next pass reads them",
                    err,
                    extra={"problem": "outside"},
                )
            refresh(conn, outage, lines, now=now, suggestions=suggestions, check=check, changed=changed)
            read = {s: [p.get(name) for name in DECIDES] for s, p in candidates(conn, read_at).items()}
        from meta_harness.health import verifying

        if new_deploys:
            feeds.changed(events, feeds.DEPLOYS)
        if read != _decided_by:
            feeds.changed(events, feeds.PROBLEMS)
            _decided_by = read
        for problem in changed:
            why = problem["applies_reason"] or "it was not seen again"
            reason = "it applies again" if applying(problem) else f"it no longer applies: {why}"
            verifying.record(events, problem["signature"], problem["state"], problem["state"], reason, None)
    except Exception as err:  # noqa: BLE001 - the planner's sweep goes on whatever happens here
        # Most often the rules or the rows Muxxy keeps, which only a code change fixes; a database outage is rarer.
        log.error(
            "system health could not be worked out this pass: %s. It is tried again at the next",
            err,
            extra={"problem": "defect"},
        )


class NotFound(errors.NotThere, LookupError):
    """No problem has that signature this week."""


class Refused(errors.NotNow, ValueError):
    """What the sysadmin asked cannot be done to the problem as it stands: the message says why and what to do."""


# How a row on the Health page is ordered: kind, defect first, then a dismissed one after the rest, then high
# before normal.
KIND_ORDER = (rules.DEFECT, rules.SETUP, rules.OUTAGE, rules.WORK, rules.DEPLOY)
# A word holding a digit: an id, a count, a time or an address, which changes from one time a line is logged to
# the next.
CHANGES = re.compile(r"\S*\d\S*")


def _counts(conn: psycopg.Connection, now: datetime, only: str | None = None) -> dict[str, dict[str, Any]]:
    """Each problem's counts for the last hour, day and week, the tasks and goals it named in the week, and the
    task its newest sighting named. The counts and the names are read apart, since one sighting names several.
    only: one problem's signature, to read that one alone."""
    one_of = "AND (%s::text IS NULL OR signature = %s) "
    counted = conn.execute(
        "SELECT signature, COALESCE(sum(count) FILTER (WHERE at >= %s), 0), "
        "COALESCE(sum(count) FILTER (WHERE at >= %s), 0), COALESCE(sum(count), 0) "
        f"FROM planner.health_sighting WHERE at >= %s {one_of}GROUP BY signature",
        (now - timedelta(hours=1), now - rules.DAY, now - WEEK, only, only),
    ).fetchall()
    named = dict(
        conn.execute(
            "SELECT signature, array_agg(DISTINCT n ORDER BY n) FROM planner.health_sighting, unnest(named) AS n "
            f"WHERE at >= %s {one_of}GROUP BY signature",
            (now - WEEK, only, only),
        ).fetchall()
    )
    newest = dict(
        conn.execute(
            "SELECT DISTINCT ON (signature) signature, n FROM planner.health_sighting, unnest(named) AS n "
            f"WHERE at >= %s AND n LIKE 't-%%' {one_of}ORDER BY signature, at DESC, position DESC, n",
            (now - WEEK, only, only),
        ).fetchall()
    )
    spent = _spent(conn, sorted({n for names in named.values() for n in names or [] if n.startswith("t-")}))
    points = trend.read(conn, now, only)
    return {
        signature: {
            "hour": int(hour),
            "day": int(day),
            "week": int(week),
            "named": list(named.get(signature) or []),
            "newest_task": newest.get(signature) or "",
            # What the tasks it named have spent, in dollars: what a stuck task's cause has cost.
            "tasks_usd": str(sum((spent.get(n, Decimal(0)) for n in named.get(signature) or []), Decimal(0))),
            # Its week in six-hour steps, for the card's graph (health/trend.py).
            "points": points.get(signature),
            "now": now,
        }
        for signature, hour, day, week in counted
    }


def _spent(conn: psycopg.Connection, task_ids: list[str]) -> dict[str, Decimal]:
    """What each task has spent on its runs. Nothing when the runs cannot be read: a problem then shows no cost,
    and its counts still stand."""
    if not task_ids:
        return {}
    try:
        with conn.transaction():
            rows = run_rows.spent_by_task(conn, task_ids)
    except psycopg.Error as err:
        log.warning("what the named tasks spent could not be read: %s", err, extra={"problem": "work"})
        return {}
    return {task_id: Decimal(str(usd)) for task_id, usd in rows}


def own(problem: dict[str, Any]) -> bool:
    """Whether the health code itself logged the problem, or it is about the health code: such a problem's issue
    gets no label until a sysadmin sends it (auto_hold), so a fault there cannot start fixes of itself. Its logger is
    meta_harness.health's, the line is in the health code or the Health page's calls, or the message names System
    health."""
    logger = str(problem.get("logger") or "")
    path = str(problem.get("path") or "")
    return (
        logger == OWN_LOGGER
        or logger.startswith(OWN_LOGGER + ".")
        or any(part in path for part in OWN_PATHS)
        or OWN_WORDS in str(problem.get("message") or "").lower()
    )


# What the Health page's button says that gives a held problem's issue the label.
SEND = "Send to the self-healing goal"


def _since_sent(problem: dict[str, Any], at: datetime | None) -> bool:
    """Whether a hold that began at `at` still holds: no sysadmin sent the problem since (sent_at). A hold whose start
    is not kept (None) holds until a sysadmin sends it."""
    sent = problem.get("sent_at")
    return sent is None or (at is not None and at > sent)


# Why a problem waits for a sysadmin after plans of the Self-healing system goal left its issue out: a plan did it a
# second time, or the check made after a leave-out could not tell whether the problem is a fault.
LEFT_OUT_TWICE = (
    "A plan of the Self-healing goal left its issue out twice. A sysadmin decides if the goal takes it back."
)
LEFT_OUT_UNSURE = (
    "A plan of the Self-healing goal left its issue out, and Muxxy could not tell if it is a fault. "
    "A sysadmin decides if the goal takes it back."
)
LEFT_OUT_HOLDS = (LEFT_OUT_TWICE, LEFT_OUT_UNSURE)


def _left_out_at(problem: dict[str, Any]) -> datetime | None:
    """When a plan last left the problem's issue out (plan_left_out); None when none did or the time is unreadable."""
    left = problem.get("plan_left_out")
    try:
        return datetime.fromisoformat(str(left.get("at"))) if isinstance(left, dict) else None
    except ValueError:
        return None


def _left_out_hold(problem: dict[str, Any]) -> str:
    """The hold (LEFT_OUT_HOLDS) a leave-out puts on the problem; "" for none. A second leave-out holds it, and so
    does an unsure check made after the last one (health/filing.back_from_left_out). problem: its row as kept."""
    left, at = problem.get("plan_left_out"), _left_out_at(problem)
    if at is None or not isinstance(left, dict):
        return ""
    if int(left.get("times") or 1) >= 2:
        return LEFT_OUT_TWICE
    kept = checked(problem)
    try:
        after = kept is not None and datetime.fromisoformat(str(kept.get("at"))) > at
    except ValueError:
        return ""
    return LEFT_OUT_UNSURE if after and kept is not None and kept["verdict"] == rules.UNSURE else ""


def auto_hold(problem: dict[str, Any]) -> str | None:
    """Why this problem waits for a sysadmin; None when it does not. Its issue goes without System health's label
    (labeled), so the goal that watches the label leaves it alone until a sysadmin presses SEND, which the Health
    page and Needs you offer beside this reason. A press (sent_at) lifts each hold that began before it; one that
    begins after it holds again. problem: its row as kept."""
    if own(problem) and problem.get("sent_at") is None:
        return "the health code logged it, so a sysadmin decides on its fix"
    if (int(problem.get("regressed_count") or 0) > 0 or _refiled(problem) == "regressed") and _since_sent(
        problem, problem.get("regressed_at")
    ):
        return "it came back after a fix was deployed, so a sysadmin decides on the next fix"
    if _refiled(problem) == "stale" and _since_sent(problem, problem.get("fix_stale_at")):
        return "its merged fix was never deployed, so a sysadmin decides on the next fix"
    if problem.get("first_dismissed_at") is not None and _since_sent(problem, problem.get("first_dismissed_at")):
        return "a sysadmin dismissed it before, so a sysadmin decides on its fix"
    if (why := _left_out_hold(problem)) and _since_sent(problem, _left_out_at(problem)):
        return why
    if problem.get("auto_failed_at") is not None:
        # Its issue's task ended without a merged change (health/verifying.py). A press clears it, so the next task
        # that ends so holds it again.
        return "its last fix ended without a merged change, so a sysadmin decides on the next one"
    return None


def labeled(problem: dict[str, Any]) -> bool:
    """Whether the problem's issue carries System health's label (settings.LABEL), which the Self-healing system goal
    watches and fixes: a defect that is no pattern across tasks and that auto_hold does not hold. Every other one
    waits for a sysadmin: a fix is for a defect alone, a person fixes a pattern, and a held problem's next fix is a
    sysadmin's choice. problem: its row as kept."""
    return problem.get("kind") == rules.DEFECT and not pattern(problem) and auto_hold(problem) is None


# What a press to file or send a pattern across tasks is refused with.
PATTERN = (
    "many tasks ended this way, so a person fixes it and its issue gets no label. Press File issue to file it "
    "for them, or choose its kind if it is a fault in Muxxy's code"
)


def pattern(problem: dict[str, Any]) -> bool:
    """Whether the problem is a pattern across tasks: a task's own failure that became a defect only because it
    named many tasks or goals in a week (rules.shared, kept as shared_work), with no kind a sysadmin chose. On
    2026-12-05 four of production's six high defects were these: unresolved reviews, a merge conflict. A sysadmin
    files one for a person to fix, and no fix starts from it, since a model's easy fix for "many reviews failed" is a
    weaker review. A sweep files none on its own (filing._due)."""
    return bool(problem.get("shared_work")) and problem.get("kind") == rules.DEFECT and not problem.get("kind_chosen")


def applying(problem: dict[str, Any]) -> bool:
    """Whether the problem still applies, as the last sweep decided it (rules.applies). One that does not has no
    buttons, needs no sysadmin, makes no ask and starts no fix. problem: its row, or the row as served."""
    return policy.applying(problem)


def buttons(problem: dict[str, Any]) -> list[str]:
    """What the Health page offers on a problem's row, by its state: File issue for a suggested one, or a filed one
    whose issue is gone, SEND (`send`) for a filed one whose open issue waits for a sysadmin, Dismiss for the states
    the diagram sends to dismissed, its undoing for a dismissed one, and the logs on every row. A pattern across
    tasks is never sent: a person fixes it from its issue. problem: its row as kept, with issue_held_by (held)."""
    offered = _buttons(problem)
    return [b for b in offered if b != "send"] if pattern(problem) else offered


def dismissable(problem: dict[str, Any]) -> bool:
    """Whether a sysadmin may dismiss the problem: from the states the diagram sends to dismissed, and a setup or
    outage problem that is only seen, which stays on its cause's card until a sysadmin fixes it or says they will
    not (health/causes.py)."""
    if not applying(problem):
        return False
    if problem["state"] in rules.DISMISSABLE:
        return True
    return problem["state"] == rules.SEEN and problem.get("kind") in (rules.SETUP, rules.OUTAGE)


def _buttons(problem: dict[str, Any]) -> list[str]:
    if not applying(problem):
        return ["open_logs"]
    # An issue is filed and a fix started for a defect alone: a filed problem the sweep now calls an outage, a
    # setup problem or a task's own is fixed by nobody's pull request.
    defect = problem.get("kind") == rules.DEFECT
    if defect and (
        problem["state"] == rules.SUGGESTED or (problem["state"] == rules.FILED and problem.get("issue_missing_at"))
    ):
        # A filed problem whose issue is gone from the tracker is offered to be filed again.
        return ["file_issue", "dismiss", "open_logs"]
    if defect and reopens(problem):
        # Its closed issue came back, and its check left the issue closed: the press opens it again.
        return ["file_issue", "dismiss", "open_logs"]
    if (
        defect
        and problem["state"] == rules.FILED
        and problem.get("issue_ref")
        and not problem.get("issue_closed_at")
        and not problem.get("issue_held_by")
        and auto_hold(problem)
    ):
        # Its issue is open, no other goal holds it, and it waits for a sysadmin without the label (auto_hold). The
        # press gives it the label (send). Any other open issue of a defect gains the label at its next read.
        return ["send", "dismiss", "open_logs"]
    if dismissable(problem):
        return ["dismiss", "open_logs"]
    if problem["state"] == rules.DISMISSED:
        return ["undismiss", "open_logs"]
    return ["open_logs"]


def not_a_defect(kind: str, what: str) -> str:
    """Why a press from a page that is out of date is refused for a problem the sweep no longer calls a defect.
    what: what a defect alone gets, as "an issue is filed"."""
    return (
        f"System health now calls this problem {rules.CALLED.get(kind, kind)}, and {what} only for a defect. "
        "Read the Muxxy Health page again for its kind"
    )


# The actions that require filing to be enabled, including optional ones.
ACTING = ("file_issue", "send")


def attention(problem: dict[str, Any], filing: str = "ask") -> bool:
    """Whether the Health page should show this row in Needs attention."""
    return policy.action(problem, filing) is not None


def final(problem: dict[str, Any], filing: str) -> None:
    """Apply filing permissions and the attention rule to the row before showing it."""
    if filing == "off":
        # Nothing is filed or sent while filing is off: the page says why, and offers neither button.
        problem["buttons"] = [b for b in problem["buttons"] if b not in ACTING]
    problem["attention"] = attention(problem, filing)
    problem["next_step"] = next_step(problem) if problem["summary"] else ""


def search(message: str) -> str:
    """What the Logs page searches for to find every time a problem was logged. The event carries the message as
    written, with its values filled in, not the log call's template, and the Logs page searches the text as
    written. So it is the longest stretch of the message with no word holding a digit, which every time the line
    was logged has in common."""
    stretches = [" ".join(part.split()) for part in CHANGES.split(message)]
    longest = max(stretches, key=len, default="").strip(" .,:;()'\"")
    return longest[:60]


def _iso(at: datetime | None) -> str | None:
    return at.isoformat() if at else None


def _under(problem: dict[str, Any], counted: dict[str, Any]) -> str:
    """What a work problem is listed under: the task its newest sighting named, else the first task it named,
    else the first goal. One that names no task or goal is listed under nothing."""
    if problem["kind"] != rules.WORK:
        return ""
    named = counted["named"]
    tasks = [n for n in named if n.startswith("t-")]
    return counted["newest_task"] or (tasks[0] if tasks else "") or (named[0] if named else "")


def _shown(problem: dict[str, Any], counted: dict[str, Any]) -> dict[str, Any]:
    named = counted["named"]
    shown = {
        "signature": problem["signature"],
        "service": problem["service"],
        "logger": problem["logger"],
        "level": problem["level"],
        "path": problem["path"],
        "line": problem["line"],
        "message": problem["message"],
        "kind": problem["kind"],
        "kind_chosen": bool(problem["kind_chosen"]),
        # Where a setup problem is fixed, as its log call named it; None when it named none (health/destination.py).
        "fix_at": problem.get("fix_at"),
        "priority": problem["priority"],
        "state": problem["state"],
        # Whether it still applies, as the last sweep decided it, and why it does not (rules.applies).
        "applies": applying(problem),
        "applies_reason": str(problem.get("applies_reason") or ""),
        "first_seen": _iso(problem["first_seen"]),
        "last_seen": _iso(problem["last_seen"]),
        "counts": {k: counted[k] for k in ("hour", "day", "week")},
        # Its week as a graph, where its fix deployed, and one word on its course (health/trend.py).
        "trend": trend.of(
            counted.get("points"),
            counted.get("now") or datetime.now(UTC),
            problem.get("deployed_at") or problem.get("fix_merged_at"),
        ),
        "tasks_usd": counted.get("tasks_usd") or "0",
        "tasks": [n for n in named if n.startswith("t-")],
        "goals": [n for n in named if n.startswith("g-")],
        "under": _under(problem, counted),
        "dismissed": (
            {
                "for": problem["dismissed_for"],
                "at": _iso(problem.get("dismissed_at")),
                "until": _iso(problem["dismissed_until"]),
                "reason": problem["dismissed_reason"] or "",
                "by": problem["dismissed_by"] or "",
            }
            if problem["state"] == rules.DISMISSED
            else None
        ),
        "search": search(problem["message"]),
        # A few plain sentences on what broke and what it affects, for a defect or an outage that needs Muxxy
        # (health/summary.py); "" until one is written, and while the problem does not qualify. Set below.
        "summary": "",
        "buttons": buttons(problem),
        # A task's own failure that many tasks shared: read by a sysadmin, never filed or fixed.
        "pattern": pattern(problem),
        # The issue it is filed as, once it is; kept while a later dismissal holds, since the issue is still there.
        "issue": (
            {
                "ref": problem["issue_ref"],
                "url": problem.get("issue_url") or "",
                # Closed in the tracker (and how), or not found there.
                "closed_as": problem.get("issue_closed_as") or "",
                "missing": bool(problem.get("issue_missing_at")),
                # Another open goal that holds it and works on it, so it is not sent; empty when none (held).
                "held_by": problem.get("issue_held_by") or "",
            }
            if problem.get("issue_ref")
            else None
        ),
        # Why its last filing failed, and whether an automatic pass left it unfiled.
        "filing_error": problem.get("filing_error") or "",
        "filing_waits": bool(problem.get("auto_seen_at")),
        # The goal that holds its issue while a fix is under way; kept while a later dismissal holds.
        "goal_id": problem.get("goal_id") or "",
        # The task for its issue, which the page links: the one working on it while it is fixing, the one whose
        # merge is its fix, or the last one that ended without a merged change (health/verifying.py). "" before
        # any.
        "task_id": problem.get("fix_task_id") or "",
        # Its fix once its issue's task merged one: the merge, the deploy that holds it, and its verification or how
        # many times it came back after a deploy (health/verifying.py). None before any merge.
        "fix": _fix(problem),
        # Why it waits for a sysadmin, so its issue goes without System health's label (auto_hold); "" when it does
        # not, or is no defect.
        "held": (auto_hold(problem) or "") if problem["kind"] == rules.DEFECT and not pattern(problem) else "",
        # How many times it came back after a deployed fix, which holds it for a sysadmin until one sends it, and
        # when and how often it last did; and why it was filed again after a merged fix, if it was.
        "regressed": {
            "count": int(problem.get("regressed_count") or 0),
            "at": _iso(problem.get("regressed_at")),
            "seen": int(problem.get("regressed_seen") or 0),
        },
        "refiled": _refiled(problem),
        # What the tracker or the code host refused a fix's step with, or how the step went on without them.
        "fix_error": problem.get("fix_error") or "",
        # What the check of its code found (health/assess.py); None before any check.
        "check": _check(problem),
        # What an approved plan of the Self-healing system goal said when it left its issue out; None when none did.
        "left_out": _left_out(problem),
        # The last goal whose work on its issue ended without a fix, which sent it back to filed: status is how the
        # goal ended, LET_GO when it let the issue go, or how the issue's task ended (task_id names it).
        "goal_ended": (
            {
                "id": problem["goal_ended_id"],
                "status": problem.get("goal_ended_status") or "",
                "at": _iso(problem.get("goal_ended_at")),
                # What the card says of that work, after the task or the goal it names.
                "says": _ended_says(problem),
            }
            if problem.get("goal_ended_id")
            else None
        ),
    }
    # Once its code is checked, what the check says the line reports is its summary (health/assess.py), in place of
    # health/summary.py's.
    said = (checked(problem) or {}).get("reports") or problem.get("summary")
    if said and summarized(shown):
        shown["summary"] = str(said)
    return shown


def checked(problem: dict[str, Any], closed: datetime | None = None, any_close: bool = True) -> dict[str, Any] | None:
    """What the problem's check found, as kept (health/assess.py); None before any check, or for one kept in another
    shape. any_close False: only the check made for the issue close `closed` (None for a check made before any
    close), so a problem that comes back after another close is checked again. problem: its row as kept."""
    kept = problem.get("assessment")
    if not isinstance(kept, dict) or kept.get("verdict") not in rules.VERDICTS:
        return None
    if any_close:
        return kept
    made_for = kept.get("closed")
    if closed is None or not made_for:
        return kept if closed is None and not made_for else None
    try:
        return kept if datetime.fromisoformat(str(made_for)) == closed else None
    except ValueError:
        return None


def _check(problem: dict[str, Any]) -> dict[str, Any] | None:
    """What the Health page shows of the problem's check: its verdict, what the line reports, why, the code it
    cites and when."""
    kept = checked(problem)
    if kept is None:
        return None
    return {
        "verdict": kept["verdict"],
        "reports": str(kept.get("reports") or ""),
        "reason": str(kept.get("reason") or ""),
        "cites": [str(cite) for cite in kept.get("cites") or []],
        "at": kept.get("at") or None,
        **{field: kept[field] for field in ("generation", "key", "episode") if field in kept},
    }


def _left_out(problem: dict[str, Any]) -> dict[str, Any] | None:
    left = problem.get("plan_left_out")
    if not isinstance(left, dict) or not left.get("reason"):
        return None
    return {"reason": str(left["reason"]), "goal_id": str(left.get("goal_id") or ""), "at": left.get("at") or None}


def _checked_after_left_out(problem: dict[str, Any]) -> str:
    """The reason of a check that found no fault and was made after a plan left the problem's issue out, which
    the card gives; "" for any other problem. problem: as the Health page shows it."""
    left, check = problem.get("left_out"), problem.get("check")
    if not left or not check or check["verdict"] != rules.NOT_A_BUG or not check["reason"]:
        return ""
    try:
        later = datetime.fromisoformat(str(check["at"])) > datetime.fromisoformat(str(left["at"]))
    except ValueError:
        return ""
    return str(check["reason"]) if later else ""


def reopens(problem: dict[str, Any]) -> bool:
    """Whether a sysadmin's File issue opens the defect's closed issue again: the problem came back after the close,
    and its check for that close found no fault or could not tell, so System health left the issue closed
    (filing.follow, health/verifying.py). problem: its row as kept."""
    closed = problem.get("issue_closed_at")
    kept = checked(problem, closed, any_close=False) if closed is not None else None
    return (
        kept is not None
        and kept["verdict"] != rules.BUG
        and problem.get("kind") == rules.DEFECT
        and problem["state"] == rules.FILED
        and bool(problem.get("issue_ref"))
        and not problem.get("issue_missing_at")
    )


def plan_left_out(conn: psycopg.Connection, issue_ref: str, goal_id: str, reason: str, now: datetime) -> bool:
    """An approved plan of the Self-healing system goal left the problem's issue out: its reason is kept on the
    problem, which the Health page shows and the problem's next check reads (health/assess.py). Nothing else
    changes: the problem stays as it is. False when no problem holds that issue."""
    before = conn.execute(
        "SELECT plan_left_out FROM planner.health_problem WHERE issue_ref = %s", (issue_ref,)
    ).fetchone()
    last = before[0] if before and isinstance(before[0], dict) else {}
    # How many times a plan left this issue out, so the second is told from the first (auto_hold).
    left = {
        "reason": reason.strip(),
        "goal_id": goal_id,
        "at": now.isoformat(),
        "times": int(last.get("times") or 1) + 1 if last else 1,
    }
    found = conn.execute(
        "UPDATE planner.health_problem SET plan_left_out = %s, updated_at = now() WHERE issue_ref = %s "
        "RETURNING signature",
        (Jsonb(left), issue_ref),
    ).fetchall()
    return bool(found)


# The kinds of problem that get a summary (health/summary.py): every kind, since every card is read by a person.
SUMMARIZED = (rules.DEFECT, rules.OUTAGE, rules.SETUP, rules.WORK)


def summarized(problem: dict[str, Any]) -> bool:
    """Whether a problem gets a summary: every problem that is not dismissed, whatever its kind, priority or
    state, except one on a cause's card, whose title and remedy code writes (health/causes.py). problem: as the
    Health page shows it."""
    from meta_harness.health import causes

    if causes.shares(problem):
        return False
    return problem["state"] != rules.DISMISSED and problem["kind"] in SUMMARIZED


def next_step(problem: dict[str, Any]) -> str:
    """What happens next to a summarized problem, written by code from where it stands now: shown beside its
    summary, which says only what broke and what it affects. A setup or outage problem whose cause is known says
    its cause's remedy: what to grant or set and where, or which system did not answer (health/causes.py).
    problem: as the Health page shows it, after final."""
    from meta_harness.health import causes

    if not applying(problem):
        # Its card says it no longer applies and why: nothing is left to do.
        return ""
    cause = causes.of(problem)
    if cause is not None:
        return cause.remedy
    if problem["kind"] == rules.OUTAGE:
        return "It clears once the system it depends on is back. A sysadmin may need to check that system."
    if problem["kind"] == rules.SETUP:
        return "It clears once the setting or permission it names is fixed, which a sysadmin does."
    if problem["kind"] == rules.WORK:
        return "It belongs to the work it names, whose own page says what that work waits for."
    if pattern(problem):
        if "file_issue" in problem["buttons"]:
            return (
                "Many tasks ended this way, so it needs a person to fix it. Press File issue to file an issue for them."
            )
        return "Many tasks ended this way, so it needs a person to fix it from its issue."
    if problem.get("filing_error"):
        return "Filing its issue failed. A sysadmin can file it again here."
    if again := _checked_after_left_out(problem):
        return (
            "A plan left its issue out. The problem was logged again, so Muxxy checked its code again and found no "
            f"fault. The issue stays out: {again}"
        )
    if policy.watching(problem):
        return (
            "Muxxy checks again if a file it read changes or the weekly count grows by half. "
            "After a deploy, it waits for the problem to happen again."
        )
    verdict = (problem.get("check") or {}).get("verdict")
    if verdict in (rules.NOT_A_BUG, rules.UNSURE) and "file_issue" in problem["buttons"]:
        found = "found no fault" if verdict == rules.NOT_A_BUG else "could not tell whether it is a fault"
        did = "left its issue closed" if (problem.get("issue") or {}).get("closed_as") else "filed no issue"
        return f"Muxxy checked its code and {found}, so it {did}. A sysadmin can still press File issue here."
    if "file_issue" in problem["buttons"]:
        return "A sysadmin can file an issue for it here, so a fix can start."
    if "send" in problem["buttons"] and problem.get("held") in LEFT_OUT_HOLDS:
        return f"Press {SEND} here to put its issue back in the goal, or dismiss the problem."
    if "send" in problem["buttons"]:
        return f"Its issue is filed and waits for a sysadmin. Press {SEND} here so the goal fixes it."
    if problem.get("fix_error"):
        return "A step of its fix failed. A sysadmin needs to look at it here."
    return "A sysadmin decides what to do about it here."


def _fix(problem: dict[str, Any]) -> dict[str, Any] | None:
    """A fix under way past its merge, as the row shows it; None in any other state."""
    if not problem.get("fix_sha") or problem["state"] not in (rules.FIX_MERGED, rules.VERIFIED, rules.REGRESSED):
        return None
    return {
        "sha": problem["fix_sha"],
        "pr_url": problem.get("fix_pr_url") or "",
        "merged_at": _iso(problem.get("fix_merged_at")),
        "deploy_check": problem.get("deploy_check") or "",
        "deployed_at": _iso(problem.get("deployed_at")),
        "deploy_note": problem.get("deploy_note") or "",
        "assumed": bool(problem.get("deploy_assumed")),
        "verified_at": _iso(problem.get("verified_at")),
    }


# How a goal that is still open but let the problem's issue go ended its work on it (goal_ended_status), as a goal
# that ended says its status (health/verifying.py).
LET_GO = "dropped"


def _ended_says(problem: dict[str, Any]) -> str:
    """What the Health page says after the task or the goal whose work on the problem's issue ended without a fix,
    which the card names: its issue's task when the row names one (fix_task_id), else the goal. problem: its row as
    kept."""
    if _refiled(problem):
        return "merged a fix that did not hold."
    if problem.get("fix_task_id"):
        return "ended without a merged change."
    status = str(problem.get("goal_ended_status") or "gone")
    return "let its issue go without a fix." if status == LET_GO else f"ended {status} without a fix."


def _refiled(problem: dict[str, Any]) -> str:
    """Why a filed problem was filed again after a merged fix: it came back after the deploy (regressed), or its
    deploy never passed (stale); "" for neither."""
    if problem["state"] != rules.FILED:
        return ""
    if problem.get("regressed_at"):
        return "regressed"
    return "stale" if problem.get("fix_stale_at") else ""


def held(conn: psycopg.Connection, found: list[dict[str, Any]]) -> None:
    """Marks each problem whose issue another open goal holds (`issue_held_by`): that goal works on it, so SEND is not
    offered. The problem's own goal is no other, and nor is the Self-healing system goal (planner/self_healing.py),
    which a press sends the issue to. A goal that ended holds nothing: the label watch takes its issue."""
    from meta_harness.planner import self_healing

    refs = [p["issue_ref"] for p in found if p.get("issue_ref")]
    holding: dict[str, str] = {}
    if refs:
        rows = planner_store.open_goals_with(conn, refs)
        holding = {str(row["ref"]): str(row["id"]) for row in rows if not self_healing.is_goal(row)}
    for problem in found:
        holder = holding.get(str(problem.get("issue_ref") or ""))
        problem["issue_held_by"] = holder if holder and holder != problem.get("goal_id") else ""


def locked_problems(conn: psycopg.Connection, signatures: list[str], now: datetime) -> list[dict[str, Any]]:
    """Check a rollback command against exact rows in sweep order, without following old names."""
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            f"SELECT {VERSIONED}, {CURRENT} AS recent FROM planner.health_problem "
            "WHERE signature = ANY(%s) ORDER BY signature FOR UPDATE",
            (now - WEEK, list(rules.KEPT), rules.VERIFIED, now - WEEK, signatures),
        ).fetchall()
    held(conn, rows)
    return rows


def listed(
    conn: psycopg.Connection,
    now: datetime | None = None,
    quiet: bool = False,
    *,
    rollback: UUID | None = None,
    candidates: bool = False,
) -> list[dict[str, Any]]:
    """Every problem seen in the last week, as the Health page shows it, in its order: by kind, defect first, then
    a dismissed one after the rest, then high before normal, the newest first. `under` is what a work problem is
    listed under. quiet: instead, the problems kept past their quiet week (refresh): a sysadmin's choice (a kind
    they chose, or a dismissal for good), so the choice can still be undone, and an open issue left without System
    health's label."""
    now = now or datetime.now(UTC)
    with conn.cursor(row_factory=dict_row) as cur:
        found = cur.execute(
            f"SELECT {VERSIONED if rollback else '*'} FROM planner.health_problem "
            f"WHERE {'NOT ' if quiet else ''}{CURRENT} ORDER BY last_seen DESC",
            (now - WEEK, list(rules.KEPT), rules.VERIFIED, now - WEEK),
        ).fetchall()
    counts = _counts(conn, now)
    held(conn, found)
    empty = {"hour": 0, "day": 0, "week": 0, "named": [], "newest_task": "", "tasks_usd": "0"}
    rows = [_shown(problem, counts.get(problem["signature"], empty)) for problem in found]
    if candidates:
        # The decision service checks freshness itself. Keep the old answer for the comparison only.
        for row, problem in zip(rows, found, strict=True):
            if not row["applies"]:
                row["buttons"] = buttons({**problem, "applies": True})
    if rollback:
        from meta_harness.health import selection

        for row, problem in zip(rows, found, strict=True):
            row["selection"] = [selection.legacy_member(rollback, problem).model_dump(mode="json")]
            if row["applies"]:
                row["buttons"].append("kind")
    rows.sort(
        key=lambda r: (
            KIND_ORDER.index(r["kind"]) if r["kind"] in KIND_ORDER else len(KIND_ORDER),
            r["state"] == rules.DISMISSED,
            r["priority"] != rules.HIGH,
        )
    )
    return rows


def candidates(conn: psycopg.Connection, now: datetime) -> dict[str, dict[str, Any]]:
    """Give live evaluation and offline replay the same choices, including those older than a week."""
    return {row["signature"]: row for quiet in (False, True) for row in listed(conn, now, quiet, candidates=True)}


def preview(conn: psycopg.Connection, lines: rules.Lines, now: datetime | None = None) -> dict[str, Any]:
    """What these lines would make high, among the week's defects that are not dismissed, saving nothing: the
    settings page shows it while a sysadmin edits the lines. A defect is judged from its sightings alone, with
    no memory of having been high, so the answer is the lines' and not the last sweep's. `high`: each defect
    they make high, the newest first, with whether it is high now. `defects`: how many were judged."""
    now = now or datetime.now(UTC)
    with conn.cursor(row_factory=dict_row) as cur:
        found = cur.execute(
            # Once checked, what its check says the line reports is its summary (_shown).
            "SELECT signature, service, message, COALESCE(assessment->>'reports', summary) AS summary, priority "
            f"FROM planner.health_problem WHERE {CURRENT} "
            "AND kind = %s AND state <> %s ORDER BY last_seen DESC",
            (now - WEEK, list(rules.KEPT), rules.VERIFIED, now - WEEK, rules.DEFECT, rules.DISMISSED),
        ).fetchall()
    week = _sightings(conn, now - WEEK)
    # As the sweep judges them (_worked): what a deploy's restarts logged counts nothing.
    found_windows = deploys.windows(conn, now - WEEK)
    high = [
        {
            "signature": p["signature"],
            "service": p["service"],
            # Its plain-language summary when one is written (health/summary.py), else its log line.
            "says": p.get("summary") or p["message"],
            "high_now": p["priority"] == rules.HIGH,
        }
        for p in found
        if rules.priority(
            rules.DEFECT, deploys.bridged(week.get(p["signature"], []), found_windows), lines, now
        ).priority
        == rules.HIGH
    ]
    made = {p["signature"] for p in high}
    # The defects the Health page shows as high that these lines alone would not make high: one stays high for a
    # day after its lines stop holding (rules.priority). Said beside the count, so the two pages agree.
    earlier = sum(1 for p in found if p["priority"] == rules.HIGH and p["signature"] not in made)
    return {"high": high, "defects": len(found), "earlier": earlier}


def one(conn: psycopg.Connection, signature: str, now: datetime | None = None) -> dict[str, Any]:
    """One problem as the Health page shows it, with its row as kept (`row`): what filing its issue reads.

    Raises:
        NotFound: No problem has that signature.
    """
    now = now or datetime.now(UTC)
    signature = current(conn, signature)
    with conn.cursor(row_factory=dict_row) as cur:
        found = cur.execute("SELECT * FROM planner.health_problem WHERE signature = %s", (signature,)).fetchone()
    if found is None:
        raise NotFound(signature)
    held(conn, [found])
    empty = {"hour": 0, "day": 0, "week": 0, "named": [], "newest_task": "", "tasks_usd": "0"}
    return {**_shown(found, _counts(conn, now, signature).get(signature, empty)), "row": found}


def _row(conn: psycopg.Connection, signature: str) -> dict[str, Any]:
    with conn.cursor(row_factory=dict_row) as cur:
        found = cur.execute(
            "SELECT * FROM planner.health_problem WHERE signature = %s FOR UPDATE", (signature,)
        ).fetchone()
    if found is None:
        raise NotFound(signature)
    return found


class Moved(NamedTuple):
    """What a dismissal, its undoing or a kind change did to one problem: the signature it is kept under, the state
    it left and the one it is in now, and the goal working it, if any. The caller records it (verifying.record) once
    it is committed, so Needs you and every open page read it again at once."""

    signature: str
    was: str
    state: str
    goal_id: str | None


def dismiss(
    conn: psycopg.Connection,
    signature: str,
    held_for: str,
    reason: str,
    by: str,
    now: datetime | None = None,
    *,
    selected: bool = False,
) -> Moved:
    """Dismisses a problem for a day, a week or for good, with the sysadmin's reason. Only a problem a sysadmin
    may dismiss is (dismissable)."""
    now = now or datetime.now(UTC)
    if held_for not in rules.DISMISS_FOR:
        raise Refused(f"a dismissal is for {', '.join(rules.DISMISS_FOR)}, not {held_for!r}. Pick one of those")
    if not reason.strip():
        raise Refused("a dismissal needs a reason. Say why the problem is not worth fixing")
    span = rules.DISMISS_FOR[held_for]
    signature = current(conn, signature)
    with conn.transaction():
        problem = _row(conn, signature)
        if not dismissable({**problem, "applies": True} if selected else problem):
            raise Refused(
                f"the problem is {problem['state']}, and a problem in that state is not dismissed. "
                "Read the Muxxy Health page again for its state"
            )
        conn.execute(
            "UPDATE planner.health_problem SET state = 'dismissed', dismissed_for = %s, dismissed_until = %s, "
            "dismissed_reason = %s, dismissed_by = %s, dismissed_at = %s, first_dismissed_at = COALESCE("
            "first_dismissed_at, %s), updated_at = now() WHERE signature = %s",
            (held_for, now + span if span else None, reason.strip(), by, now, now, signature),
        )
    return Moved(signature, problem["state"], rules.DISMISSED, problem.get("goal_id"))


def _again(
    conn: psycopg.Connection,
    problem: dict[str, Any],
    outage: Callable[[dict[str, Any]], bool],
    lines: rules.Lines,
    suggestions: bool,
    now: datetime,
) -> None:
    """Works one problem out again at once after a sysadmin's change, so the page shows what it did. It never
    lifts a dismissal: only a sweep's new sightings do."""
    seen = _sightings(conn, now - WEEK, problem["signature"]).get(problem["signature"], [])
    behind = outage({**problem, "last_at": problem["last_seen"].isoformat()})
    _worked(
        conn, problem, seen, behind, lines, suggestions, now, may_rise=False, windows=deploys.windows(conn, now - WEEK)
    )


def undismiss(
    conn: psycopg.Connection,
    signature: str,
    outage: Callable[[dict[str, Any]], bool] = lambda problem: False,
    lines: rules.Lines = rules.Lines(),
    suggestions: bool = True,
    now: datetime | None = None,
) -> Moved:
    """Undoes a dismissal: the problem is seen again, and suggested at once when it is a defect and suggestions
    are on."""
    now = now or datetime.now(UTC)
    signature = current(conn, signature)
    with conn.transaction():
        problem = _row(conn, signature)
        if problem["state"] != rules.DISMISSED:
            raise Refused(
                f"the problem is {problem['state']}, not dismissed, so there is no dismissal to undo. "
                "Read the Muxxy Health page again for its state"
            )
        # A goal that ended while the problem was dismissed is no longer its goal.
        conn.execute(
            "UPDATE planner.health_problem SET state = 'seen', dismissed_for = NULL, dismissed_until = NULL, "
            "dismissed_reason = NULL, dismissed_by = NULL, dismissed_at = NULL, updated_at = now(), "
            "goal_id = CASE WHEN goal_id IS NOT NULL AND NOT EXISTS (SELECT 1 "
            f"FROM ({planner_store.GOALS_TO_JOIN}) g WHERE g.id = health_problem.goal_id "
            "AND g.status = ANY(%s)) THEN NULL ELSE goal_id END WHERE signature = %s",
            (list(planner_store.OPEN_GOAL_STATUSES), signature),
        )
        problem.update(state=rules.SEEN, dismissed_until=None)
        _again(conn, problem, outage, lines, suggestions, now)
    return Moved(signature, rules.DISMISSED, problem["state"], problem.get("goal_id"))


def _unsent(problem: dict[str, Any]) -> str:
    """Why a press of SEND is refused for a problem whose row does not offer it, saying what to do. problem: its row
    as kept, with issue_held_by."""
    ref = problem.get("issue_ref")
    if not applying(problem):
        return "the problem no longer applies, so it needs no fix. Read the Muxxy Health page again"
    if problem.get("kind") != rules.DEFECT:
        return not_a_defect(str(problem.get("kind")), "an issue gets System health's label")
    if pattern(problem):
        return PATTERN
    if problem["state"] != rules.FILED:
        return (
            f"the problem is {problem['state']}, and only a filed one is sent. Read the Muxxy Health page again for "
            "its state"
        )
    if not ref:
        return "no issue is filed for this problem yet. Press File issue first"
    if problem.get("issue_missing_at"):
        return f"{ref} is gone from the tracker. Press File issue to file the problem again"
    if problem.get("issue_closed_at"):
        return f"{ref} is closed in the tracker. Reopen it there, then press {SEND} again"
    if problem.get("issue_held_by"):
        return f"{ref} belongs to goal {problem['issue_held_by']}, which works on it. Open that goal"
    return f"{ref} needs no press: it gets System health's label on its own"


def sendable(conn: psycopg.Connection, signature: str, *, selected: bool = False) -> dict[str, Any]:
    """The problem's row as SEND would find it, so the caller can act on it before the press is saved.

    Raises:
        NotFound: No problem has that signature.
        Refused: The row does not offer SEND; the message says why and what to do.
    """
    problem = _row(conn, current(conn, signature))
    held(conn, [problem])
    if "send" not in buttons({**problem, "applies": True} if selected else problem):
        raise Refused(_unsent(problem))
    return problem


def send(
    conn: psycopg.Connection, signature: str, now: datetime | None = None, *, selected: bool = False
) -> tuple[Moved, dict[str, Any]]:
    """A sysadmin's SEND on a filed problem that waits for one: its issue is to get System health's label, so the
    goal that watches the label fixes it (labeled). The row keeps when it was sent (sent_at), which lifts each hold
    that began before it (auto_hold), and forgets a task's end without a merged change (auto_failed_at), so the next
    such end holds it again. The caller gives the issue the label and records the press. Returns the move, which
    leaves the state as it was, and the row as it is now.

    Raises:
        NotFound: No problem has that signature.
        Refused: The row does not offer SEND; the message says why and what to do.
    """
    now = now or datetime.now(UTC)
    signature = current(conn, signature)
    with conn.transaction():
        problem = sendable(conn, signature, selected=selected)
        conn.execute(
            "UPDATE planner.health_problem SET sent_at = %s, auto_failed_at = NULL, updated_at = now() "
            "WHERE signature = %s",
            (now, signature),
        )
        problem.update(sent_at=now, auto_failed_at=None)
    return Moved(signature, problem["state"], problem["state"], problem.get("goal_id")), problem


# Who chose a problem's kind when a plan left its issue for a person (planner/person_steps.py).
PLANNER = "planner"


def left_for_person(conn: psycopg.Connection, issue_ref: str, goal_id: str, fix_at: str | None) -> bool:
    """The plan of the goal started on a problem left the problem's issue for a person: no change to the code fixes
    it. Its kind is setup from then on, kept as a sysadmin's choice is, so no fix starts on it again; a sysadmin
    sees it chosen by the planner and may choose again. A kind a sysadmin chose stands, and so does a place the
    problem names itself. False when the goal started on no problem with that issue."""
    found = conn.execute(
        "UPDATE planner.health_problem SET kind_chosen = %s, kind_chosen_by = %s, "
        "fix_at = COALESCE(fix_at, %s), updated_at = now() "
        "WHERE issue_ref = %s AND goal_id = %s AND kind_chosen IS NULL RETURNING signature",
        (rules.SETUP, PLANNER, fix_at, issue_ref, goal_id),
    ).fetchall()
    return bool(found)


def choose_kind(
    conn: psycopg.Connection,
    signature: str,
    of_kind: str | None,
    by: str,
    outage: Callable[[dict[str, Any]], bool] = lambda problem: False,
    lines: rules.Lines = rules.Lines(),
    suggestions: bool = True,
    now: datetime | None = None,
) -> Moved:
    """Sets the kind a sysadmin chose for a problem, which every sweep keeps for its signature from then on, or,
    with none, gives the choice back to the rules. It works out the priority and state again at once, so the page
    shows what the choice did. A dismissed problem stays dismissed."""
    now = now or datetime.now(UTC)
    if of_kind is not None and of_kind not in rules.KINDS:
        raise Refused(f"a problem's kind is one of {', '.join(rules.KINDS)}, not {of_kind!r}. Pick one of those")
    signature = current(conn, signature)
    with conn.transaction():
        problem = _row(conn, signature)
        was = problem["state"]
        conn.execute(
            "UPDATE planner.health_problem SET kind_chosen = %s, kind_chosen_by = %s, updated_at = now() "
            "WHERE signature = %s",
            (of_kind, by if of_kind else None, signature),
        )
        problem["kind_chosen"] = of_kind
        _again(conn, problem, outage, lines, suggestions, now)
    return Moved(signature, was, problem["state"], problem.get("goal_id"))


def by_signatures(conn: psycopg.Connection, signatures: list[str]) -> list[tuple[Any, ...]]:
    """The problems that have one of these as their signature, as the signature they were moved from or as their
    template's, the one last seen longest ago first: each one's signature, template signature, the signature it was
    moved from, message, and its issue's link and ref."""
    return conn.execute(
        "SELECT signature, template_signature, split_from, message, issue_url, issue_ref "
        "FROM planner.health_problem WHERE signature = ANY(%s) OR split_from = ANY(%s) "
        "OR template_signature = ANY(%s) ORDER BY last_seen",
        (signatures, signatures, signatures),
    ).fetchall()
