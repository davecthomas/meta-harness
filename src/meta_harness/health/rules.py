"""A logged problem's kind and priority, from its log call's mark and its sightings (docs/specs/system-health.md).

The kind decides what happens to a problem. A log call that knows its kind marks it, and that mark wins, but for a
work mark on a problem that named WORK_SPREAD or more tasks or goals in a week, which is Muxxy's. Otherwise
the first rule that matches decides: an outside system's outage behind it; a warning that names the same few tasks
or goals, which belongs to that work; and every other problem, which is a defect Muxxy may file and fix.

Only a defect has a priority. It is high while any line holds: its count or its spread over the last day, or hours
on end with no hour free of it, which the sysadmin sets; or an ERROR the scheduler or the run service logged in the
last day, which stopped tasks. A problem the setting lines made high falls only after a day under all of them, so
it never flaps. One the ERROR rule alone made high falls once that day no longer holds such an ERROR.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

OUTAGE, SETUP, WORK, DEFECT = "outage", "setup", "work", "defect"
KINDS = (OUTAGE, SETUP, WORK, DEFECT)
HIGH, NORMAL = "high", "normal"
# What made a problem high: the sysadmin's lines, or the ERROR rule.
BY_LINES, BY_ERROR = "lines", "error"
# The levels a defect is at whatever names it.
ERRORS = ("ERROR", "CRITICAL")
# The services whose ERROR stops tasks from starting or finishing.
STOPPING = ("scheduler", "run service")
# How many different tasks or goals a warning may name in a week and still belong to that work.
SPREAD_WEEK = 3
# How many different tasks or goals a problem its log call marked work may name in a week and still be theirs.
# Past it, one template that every task shares (a run that failed, a review left unresolved) is Muxxy's.
WORK_SPREAD = 10
# The longest gap between two sightings of a problem that goes on: the reporter holds a problem an hour, then
# sends at its next record, so a problem every fifty minutes is sent about every hundred.
GAP = timedelta(hours=2)
DAY = timedelta(days=1)


@dataclass(frozen=True)
class Lines:
    """The sysadmin's lines for a high defect (the System health settings' `high.*`), with the spec's defaults."""

    per_day: int = 20
    spread: int = 3
    hours: int = 6


@dataclass(frozen=True)
class Sighting:
    """One report of a problem: when, from which service, at what level, how many times since the last one, and
    the task and goal ids its message named."""

    at: datetime
    service: str
    level: str
    count: int
    named: tuple[str, ...] = ()


def kind(mark: str | None, sightings: list[Sighting], outage: bool) -> str:
    """The problem's kind from its mark and its last week of sightings. outage: an outside system's outage is
    behind it (actions.waits_out)."""
    if mark == WORK and len({n for s in sightings for n in s.named}) >= WORK_SPREAD:
        return DEFECT
    if mark in (SETUP, WORK, DEFECT):
        return mark
    if outage:
        return OUTAGE
    if any(s.level in ERRORS for s in sightings):
        return DEFECT
    named = {n for s in sightings for n in s.named}
    if sightings and all(s.named for s in sightings) and len(named) < SPREAD_WEEK:
        return WORK
    return DEFECT


def shared(mark: str | None, sightings: list[Sighting]) -> bool:
    """Whether `kind` calls the problem a defect only for how many tasks or goals it named: a line its log call
    marked work that named WORK_SPREAD of them, or an unmarked warning, naming some in every sighting, that named
    SPREAD_WEEK. Either is a task's own failure that many tasks shared: unresolved reviews, a merge conflict."""
    named = {n for s in sightings for n in s.named}
    if mark == WORK:
        return len(named) >= WORK_SPREAD
    if mark is not None or any(s.level in ERRORS for s in sightings):
        return False
    return bool(sightings) and all(s.named for s in sightings) and len(named) >= SPREAD_WEEK


def hours_on_end(sightings: list[Sighting], now: datetime) -> float:
    """How many hours the problem has gone on up to now with no hour free of it: 0 when it last happened more than
    a gap ago."""
    times = sorted((s.at for s in sightings), reverse=True)
    if not times or now - times[0] > GAP:
        return 0.0
    start = times[0]
    for at in times[1:]:
        if start - at > GAP:
            break
        start = at
    return (now - start).total_seconds() / 3600


def lines_hold(sightings: list[Sighting], lines: Lines, now: datetime) -> bool:
    """Whether any of the sysadmin's lines holds: its count or its spread over the last day, or its hours on end."""
    day = [s for s in sightings if now - s.at <= DAY]
    if sum(s.count for s in day) >= lines.per_day:
        return True
    if len({n for s in day for n in s.named}) >= lines.spread:
        return True
    return hours_on_end(sightings, now) >= lines.hours


def error_holds(sightings: list[Sighting], now: datetime) -> bool:
    """Whether the scheduler or the run service logged it at ERROR in the last day."""
    return any(now - s.at <= DAY and s.level in ERRORS and s.service in STOPPING for s in sightings)


@dataclass(frozen=True)
class Priority:
    """A problem's priority, what made it high, and when the lines last stopped holding for one they made high."""

    priority: str = NORMAL
    high_by: str | None = None
    quiet_since: datetime | None = None


def priority(
    of_kind: str, sightings: list[Sighting], lines: Lines, now: datetime, was: Priority = Priority()
) -> Priority:
    """The problem's priority now, from what it was at the last sweep. Only a defect is ever high."""
    if of_kind != DEFECT:
        return Priority()
    if lines_hold(sightings, lines, now):
        return Priority(HIGH, BY_LINES)
    if was.priority == HIGH and was.high_by == BY_LINES:
        quiet = was.quiet_since or now
        if now - quiet < DAY:
            return Priority(HIGH, BY_LINES, quiet)
    if error_holds(sightings, now):
        return Priority(HIGH, BY_ERROR)
    return Priority()


SEEN, SUGGESTED, FILED, FIXING, DISMISSED = "seen", "suggested", "filed", "fixing", "dismissed"
# A fix's states after its goal (health/verifying.py): its pull request merged, 24 quiet hours after its deploy, or
# back after that deploy, which reopens the issue and files the problem again.
FIX_MERGED, VERIFIED, REGRESSED = "fix_merged", "verified", "regressed"
# The states a problem is kept in whatever its quiet week says: a fix is under way or waits on its deploy.
KEPT = (FIXING, FIX_MERGED, REGRESSED)
# The states a sysadmin may dismiss a problem from: the three the state diagram sends to dismissed, and a merged
# fix that waits on a deploy or came back, which a sysadmin may stop following.
DISMISSABLE = (SUGGESTED, FILED, FIXING, FIX_MERGED, REGRESSED)
# How long a dismissal holds: a day, a week, or for good (no end).
DISMISS_FOR = {"day": DAY, "week": timedelta(days=7), "good": None}


@dataclass(frozen=True)
class Dismissal:
    """A dismissal's end, or None for one that is for good."""

    until: datetime | None


def state(
    was: str,
    of_kind: str,
    suggestions: bool,
    rose: bool,
    current: bool,
    now: datetime,
    dismissal: Dismissal | None = None,
) -> str:
    """The problem's state now, from what it was. A defect seen this week is suggested while suggestions are on;
    one no longer a defect, one gone quiet past its week, or any once suggestions are off, goes back to seen. A dismissal holds until its time ends, or until the
    problem rises to high (rose) after one that was not for good. current: the problem was seen in the last week.
    Filing and fixing are moved on by what files and fixes, never here."""
    back = SUGGESTED if of_kind == DEFECT and suggestions and current else SEEN
    if was == DISMISSED:
        if dismissal is None or dismissal.until is None:
            return DISMISSED
        return back if now >= dismissal.until or rose else DISMISSED
    if was in (SEEN, SUGGESTED):
        return back
    return was
