"""Each past start of a stopped task, as the records have it: what was asked for, who asked and how it ended. `mh
stop-steps` counts them (stop_steps/compare.py), beside what the table of a stopped task's steps says of such a start.

What Muxxy knew at the moment of a past start is not worked out again: whether a system was down then, or what the issue
said. `was_offered` says for each start since it was first noted whether the table offered it (stop_steps/noted.py).
"""

import functools
import itertools
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, NamedTuple

from meta_harness.stop_steps import conditions, decide, steps, stops, table
from meta_harness.stop_steps.facts import Change, Facts, Known
from meta_harness.stop_steps.stops import Stop, Story, Told

# How a start ended: it stopped on the same thing or on another, its pull request was ready or merged, it closed with no
# merge of its own, somebody canceled it, or it still goes on.
SAME, OTHER, PASSED, CLOSED, CANCELED, GOING = "same", "other", "passed", "closed", "canceled", "going"
# What was asked for when that is no one request of the Task API (steps.STEPS): an old event that does not say which kind
# of retry it was, an issue that was taken in again with the words it had by then, and nothing on record.
AGAIN, TAKEN_IN, UNSAID = "again", "taken_in", "unsaid"
# The requests that an old event tells alike.
_RETRIES = (steps.RETRY, steps.HIGH, steps.MORE)
# The events read beside those `stops.history` reads.
ALSO = ("pull_request_merged", "plan_updated")

# What the table says of a kind of start: it never offers it, or only once what stopped the task is over, or it does.
# EITHER: that depends on which kind of retry it was.
NEVER, AFTER, OFFERED, EITHER = "never", "after", "offered", "either"


class Kind(NamedTuple):
    """One kind of start. reads_as: what the stop that stood reads as, "" when nothing was in the way. request: a request
    of the Task API, or one of the three above. who: stops.MUXXY or stops.PERSON. before: who had started the task on
    this same thing already, a person before Muxxy, "" when nobody had."""

    reads_as: str
    has_pull: bool
    request: str
    who: str
    before: str = ""


@dataclass(frozen=True)
class Start:
    """One start after a stop. usd: what its runs cost. was_offered: as the stop has it."""

    kind: Kind
    at: datetime
    ended: str
    usd: Decimal
    was_offered: bool | None = None


def starts(task: Known) -> list[Start]:
    """Every start of the task after a stop, oldest first. A cancel and the failure before it may have the same one. A
    closed issue that was opened again is new work, so it is none."""
    answered = {stop.answered_at: stop for stop in task.story.stops if stop.answered_at is not None}
    found = []
    for at, stop in sorted(answered.items()):
        request = _asked(task.story, stop, at)
        if request is None:
            continue
        then = stops.until(task.story, at)
        stood, before = stops.standing(*then), stops.streak(*then)[:-1]
        who = stops.MUXXY if stop.answered_who == stops.MUXXY else stops.PERSON
        kind = Kind("", bool(stop.pr_url), request, who)
        if stood is not None:
            kind = Kind(stood.reads_as or "", bool(stood.pr_url), request, who, _who_before(before))
        until, ended = _ended(task, stood, at, request)
        spent = (run.usd for run in task.story.runs if at < run.ended_at and (until is None or run.ended_at <= until))
        found.append(Start(kind, at, ended, sum((usd for usd in spent if usd), Decimal(0)), stop.was_offered))
    return found


def _asked(story: Story, stop: Stop, at: datetime) -> str | None:
    """What was asked for by the start that answered this stop, None for an issue that was opened again."""
    until = min((each.at for each in story.stops if each.at > at), default=None)
    told = next((each for each in story.told if each.at >= at and (_starts(each) or _reopens(each))), None)
    if told is not None and (until is None or told.at < until):
        if _reopens(told):
            return None
        if told.says.get("renewed"):
            return TAKEN_IN
    if not stop.answered_by:
        return UNSAID
    if stop.id is not None:
        return stops.asked(stop)
    return {steps.MERGE: steps.MERGES, steps.START_OVER: steps.RESTART}.get(stop.answered_by, AGAIN)


def _starts(each: Told) -> bool:
    return each.what in stops.STARTS


def _reopens(each: Told) -> bool:
    return each.what == "task_status_changed" and each.says.get("from") == "closed"


def _who_before(streak: list[Stop]) -> str:
    """Who had started the task on the same thing before, as the table counts it (decide)."""
    if any(stop.answered_at is not None and stop.answered_who != stops.MUXXY for stop in streak):
        return stops.PERSON
    return stops.MUXXY if streak else ""


def _ended(task: Known, stood: Stop | None, at: datetime, request: str) -> tuple[datetime | None, str]:
    """When the work of a start ended, and how: at the task's next stop, or once its pull request was ready or merged.
    A merge that a person made by hand passed nothing."""
    story = task.story
    later = next((stop for stop in story.stops if stop.at > at), None)
    since = [each for each in story.told if each.at > at and (later is None or each.at < later.at)]
    for each in since:
        to = each.says.get("to") if each.what == "task_status_changed" else ""
        if to == "ready":
            return each.at, PASSED
        if to == "closed":
            # A merge that was asked for may need no run. An older event of a merge by hand does not say so.
            worked = request == steps.MERGES or any(at < run.ended_at <= each.at for run in story.runs)
            merged = [other for other in since if other.what == "pull_request_merged"]
            by_hand = any(other.says.get("merged_by") for other in merged)
            return each.at, PASSED if worked and merged and not by_hand else CLOSED
    if later is None:
        return None, {"ready": PASSED, "closed": CLOSED}.get(str(task.row["status"]), GOING)
    if later.status == stops.CANCELED:
        return later.at, CANCELED
    return later.at, SAME if stood is not None and later.reads_as == stood.reads_as else OTHER


# What the table says of a kind of start.


def says(kind: Kind) -> str:
    """What the table says of this kind of start, by the rules that decide a stopped task's steps. Everything but the
    stop is in the start's favor: its goal runs and has room, and nothing else is in the way. AFTER covers a failure that
    nothing had read yet too, which has no step until something has."""
    if kind.request != AGAIN:
        return _says(kind)
    requests = (*_RETRIES, steps.REVIEW) if kind.who == stops.MUXXY and kind.has_pull else _RETRIES
    found = {_says(kind._replace(request=request)) for request in requests}
    return found.pop() if len(found) == 1 else EITHER


@functools.cache
def _says(kind: Kind) -> str:
    found = {_offers(kind, stop, facts) for stop, facts in _cases(kind)}
    return OFFERED if OFFERED in found else AFTER if AFTER in found else NEVER


def _offers(kind: Kind, stop: Stop, facts: Facts) -> str:
    """Whether the start is offered in one case, and whether that is only because what stopped the task is over."""
    comes = decide.offered(stop, facts)
    named = (comes.own,) if kind.who == stops.MUXXY else comes.names
    if comes.state == conditions.UNREADABLE:
        # Nothing records whether it is over, so nothing is offered. It would be once that is known.
        return (
            AFTER if steps.among(kind.request, filter(None, (table.row(kind.reads_as, kind.has_pull).over,))) else NEVER
        )
    if not steps.among(kind.request, filter(None, named)):
        return NEVER
    stands = comes.condition != conditions.NOTHING and comes.state == conditions.OVER
    return AFTER if stands or comes.reads_as != kind.reads_as else OFFERED


_AT = datetime(2026, 1, 1, tzinfo=UTC)


def _cases(kind: Kind) -> Iterator[tuple[Stop, Facts]]:
    """The stop in every case that changes what is offered: while what stopped the task holds and once it is over, with
    and without a stronger model left, and by what the pull request's review came to."""
    own = kind.who == stops.MUXXY
    goal_money = table.row(kind.reads_as, kind.has_pull).condition == conditions.MONEY_GOAL
    parked = ("review_unresolved", "failed") if kind.has_pull else ("failed",)
    reviews = ("", "findings", "passed") if kind.has_pull else ("",)
    for over, status, stronger, review in itertools.product((False, True), parked, (True, False), reviews):
        stop = Stop(
            "",
            _AT,
            status,
            id=2,
            reads_as=kind.reads_as,
            pr_url="the pull request" if kind.has_pull else None,
            limits={"the run": {"disk_gb": 1}},
            fixed_at=_AT if over else None,
        )
        earlier = replace(
            stop,
            id=1,
            at=_AT - timedelta(hours=1),
            answered_by=steps.RUN_AGAIN,
            answered_who=kind.before,
            answered_at=_AT,
        )
        gone: dict[str, Any] = {
            "system_down": not over,
            "has_key": over,
            "has_github": over,
            "muxxy_dev": over,
            "limit_raised": over,
            "checks_passed": over,
            "new_words": over,
            "disk_gb": 2 if over else 1,
            "change": Change(closed=over),
            "share": Decimal(0) if goal_money and not over else None,
            "readable_since": _AT - 2 * decide.UNREAD_FOR if over else None,
        }
        yield (
            stop,
            Facts(
                now=_AT,
                status=status,
                streak=(earlier, stop) if kind.before else (stop,),
                goal="active",
                # A person is asked for what Muxxy does itself elsewhere.
                asks=not own,
                merges=True,
                issue=True,
                work_kept=True,
                pull=("closed" if kind.reads_as == "pull_left_closed" else "open") if kind.has_pull else "",
                muxxys=True,
                review_passed=review == "passed",
                findings_left=review == "findings",
                insecure=False,
                switch=False,
                actions_down=False,
                stronger=stronger,
                too_big=True,
                over_turns=False,
                limit_usd="1",
                more_usd="2",
                own_left=frozenset(steps.STEPS) if own else frozenset(),
                today=tuple(steps.STEPS),
                **gone,
            ),
        )
