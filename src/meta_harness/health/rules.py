"""A logged problem's kind and priority, from what its log call says it means and its sightings
(docs/technical-design.md).

The kind decides what happens to a problem, and the cause decides the kind. The code that logs a warning or an error
says what it means (problems.MARKS). A defect mark (Muxxy's own code is wrong) makes a defect, a setup mark a setup
problem, and a work mark the work it names, but for a work mark on a problem that named WORK_SPREAD or more tasks
or goals in a week, which is Muxxy's. Another system's failure (an outside mark) is an outage while it lasts: Muxxy
retries it and waits it out. It becomes Muxxy's defect only while it goes on past the sysadmin's lines, which says
Muxxy's handling of it, its retries or its wait, is wrong. A problem that says nothing (a library's line, or one
sent before every line said) is a warning naming the same few tasks or goals, which belongs to that work, or else
is treated as another system's failure: it waits for the lines too. A known outage behind a problem makes it an
outage whatever it says.

Only a defect has a priority. It is high while any line holds: its count or its spread over the last day, or hours
on end with no hour free of it, which the sysadmin sets; or, for one its log call marked a defect, while it named a
task in the last day, which it stopped. A problem the lines made high falls only after a day under all of them, so it
never flaps. One a stopped task alone made high falls once the day holds no such sighting. How loud a line is (ERROR
or WARNING) says nothing of whose fault it is, and decides neither.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

OUTAGE, SETUP, WORK, DEFECT = "outage", "setup", "work", "defect"
KINDS = (OUTAGE, SETUP, WORK, DEFECT)
# A problem seen only while a deploy restarted the services (health/deploys.py). The sweep alone decides it: a
# sysadmin picks one of KINDS.
DEPLOY = "deploy"
# Each kind as a sentence names it: "System health now calls this problem an outage".
CALLED = {
    OUTAGE: "an outage",
    SETUP: "a setup problem",
    WORK: "a problem of the work it names",
    DEFECT: "a defect",
    DEPLOY: "one seen only during a deploy",
}
HIGH, NORMAL = "high", "normal"
# What made a problem high: the sysadmin's lines, or a defect that stopped a task.
BY_LINES, BY_TASK = "lines", "task"
# What a log call says its problem means (problems.MARKS).
OUTSIDE = "outside"
# How many different tasks or goals a warning may name in a week and still belong to that work.
SPREAD_WEEK = 3
# How many different tasks or goals a problem its log call marked work may name in a week and still be theirs.
# Past it, one template that every task shares (its earlier rounds could not be read, its guidance could not be
# recorded) is Muxxy's. A task's state is never logged as a problem, so no such line is a failed or stuck task.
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
    # For records the reporter held, when it sent them: they happened between `at` and then (store._sighted).
    until: datetime | None = None


def kind(
    mark: str | None,
    sightings: list[Sighting],
    outage: bool,
    lines: Lines = Lines(),
    now: datetime | None = None,
    was: "Priority | None" = None,
) -> str:
    """The problem's kind from what its log call says it means and its last week of sightings. outage: an outside
    system's outage is behind it (actions.waits_out). lines, now and was: the sysadmin's lines and the priority it had,
    which decide when another system's failure has gone on long enough to be Muxxy's handling at fault."""
    if mark == WORK and len({n for s in sightings for n in s.named}) >= WORK_SPREAD:
        return DEFECT
    if mark in (SETUP, WORK, DEFECT):
        return mark
    if outage:
        return OUTAGE
    named = {n for s in sightings for n in s.named}
    if mark is None and sightings and all(s.named for s in sightings) and len(named) < SPREAD_WEEK:
        return WORK
    if now is not None and _goes_on(sightings, lines, now, was or Priority()):
        return DEFECT
    return OUTAGE


def _goes_on(sightings: list[Sighting], lines: Lines, now: datetime, was: "Priority") -> bool:
    """Whether a failure Muxxy waits out has gone on past the sysadmin's lines, or did within the last day."""
    if lines_hold(sightings, lines, now):
        return True
    return was.priority == HIGH and was.high_by == BY_LINES and now - (was.quiet_since or now) < DAY


def shared(mark: str | None, sightings: list[Sighting]) -> bool:
    """Whether `kind` calls the problem a defect only for how many tasks or goals it named: a line its log call
    marked work that named WORK_SPREAD of them, or an unmarked warning, naming some in every sighting, that named
    SPREAD_WEEK. Either is a task's own failure that many tasks shared: unresolved reviews, a merge conflict."""
    named = {n for s in sightings for n in s.named}
    if mark == WORK:
        return len(named) >= WORK_SPREAD
    if mark is not None:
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


def stopped_task(mark: str | None, sightings: list[Sighting], now: datetime) -> bool:
    """Whether a problem its log call marked a defect named a task in the last day: Muxxy's own code failed that task."""
    return mark == DEFECT and any(now - s.at <= DAY and any(n.startswith("t-") for n in s.named) for s in sightings)


@dataclass(frozen=True)
class Priority:
    """A problem's priority, what made it high, and when the lines last stopped holding for one they made high."""

    priority: str = NORMAL
    high_by: str | None = None
    quiet_since: datetime | None = None


def priority(
    of_kind: str,
    sightings: list[Sighting],
    lines: Lines,
    now: datetime,
    was: Priority = Priority(),
    mark: str | None = None,
) -> Priority:
    """The problem's priority now, from what it was at the last sweep. Only a defect is ever high. mark: what its
    log call says it means."""
    if of_kind != DEFECT:
        return Priority()
    if lines_hold(sightings, lines, now):
        return Priority(HIGH, BY_LINES)
    if was.priority == HIGH and was.high_by == BY_LINES:
        quiet = was.quiet_since or now
        if now - quiet < DAY:
            return Priority(HIGH, BY_LINES, quiet)
    if stopped_task(mark, sightings, now):
        return Priority(HIGH, BY_TASK)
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


# The states a problem is served in as it stands, however quiet: a fix is under way, waits on its deploy, was
# verified or came back, or a sysadmin dismissed it.
STANDS = (*KEPT, VERIFIED, DISMISSED)
# How long after its last sighting any problem still applies, and how long an outage does: the system answered
# again once an hour passes with no failure.
SEEN_LATELY = timedelta(hours=1)


@dataclass(frozen=True)
class Applies:
    """Whether a problem still applies, and why it does not, as its card says it."""

    yes: bool = True
    why: str = ""


@dataclass(frozen=True)
class CauseCheck:
    """What a check of a problem's cause found (health/checks.py). fails: whether the cause is still there, or
    None when the check could not be made this pass. passed: what the card says once it is gone."""

    fails: bool | None
    passed: str = ""


def _since(at: datetime, quiet: timedelta) -> str:
    """When a problem was last seen, as its card says it: the day, with the time for one seen in the last day."""
    day = f"{at.strftime('%B')} {at.day}"
    return day if quiet >= DAY else f"{day}, {at.strftime('%H:%M')} UTC"


def applies(
    state: str,
    of_kind: str,
    last_seen: datetime,
    now: datetime,
    checked: CauseCheck | None = None,
    was: Applies = Applies(),
) -> Applies:
    """Whether a problem still applies: the one decision the Health page, what needs the operator and the sweep's
    own filing and fixing read. One that does not applies again at its next sighting.

    A problem seen in the last hour applies. After that, a cause Muxxy can check (checked) applies while the
    check fails, and the last answer (was) stands while the check cannot be made. Any other outage is over, and
    any other problem applies for a day after its last sighting. A problem whose fix is under way, or that a
    sysadmin dismissed, is served as it stands (STANDS)."""
    quiet = now - last_seen
    if state in STANDS or quiet <= SEEN_LATELY:
        return Applies()
    if checked is not None:
        if checked.fails is None:
            return was
        return Applies() if checked.fails else Applies(False, checked.passed)
    if of_kind != OUTAGE and quiet <= DAY:
        return Applies()
    return Applies(False, f"Not seen since {_since(last_seen, quiet)}")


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
