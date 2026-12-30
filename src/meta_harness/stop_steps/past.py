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
from meta_harness.stop_steps.facts import Change, Facts, Known, runs_since
from meta_harness.stop_steps.stops import Stop, Story, Told
from meta_harness.supervisor import failures

# How a start ended: it stopped on the same thing, or on another or further on, a review passed its pull request or Muxxy
# merged that, its pull request was left with no review that passed on record, it closed another way, somebody canceled
# it, or it still goes on.
SAME, OTHER, PASSED, WAITS = "same", "other", "passed", "waits"
CLOSED, CANCELED, GOING = "closed", "canceled", "going"
# What was asked for when that is no one request of the Task API (steps.STEPS): an old event that does not say which kind
# of retry it was, an issue that was taken in again with the words it had by then, and nothing on record.
AGAIN, TAKEN_IN, UNSAID = "again", "taken_in", "unsaid"
# The requests that an old event tells alike: a person's, and Muxxy's, which never raises a limit.
_RETRIES = (steps.RETRY, steps.HIGH, steps.MORE)
_OWN_RETRIES = (steps.RETRY, steps.HIGH)
# Who started a task when no record says.
UNKNOWN = "unknown"
# Why a task is left ready when a review passed its pull request, and why one closes when its run merged it. A task is
# ready too when no model could review it, or when GitHub or a security review refused its merge.
_REVIEW_PASSED = (
    "ready_for_merge",
    "ready_no_goal",
    "ready_off_hours",
    "held_for_operator",
    "held_for_approval",
    "improve_held",
)
# Why one is left ready after a review that passed or after a merge that a person asked for past its findings: what the
# review came to says which.
_REVIEWED_OR_ASKED = ("base_failing", "base_pending", *failures.REVIEW_KINDS)
_MERGED = "merged"
# The events read beside those `stops.history` reads.
ALSO = ("pull_request_merged", "plan_updated")

# What the table says of a kind of start: it never offers it, or only after a change, such as the end of what stopped the
# task, or it does. EITHER: that depends on what no record says. KEEPS: the row keeps the steps of today's rules.
NEVER, AFTER, OFFERED, EITHER, KEEPS = "never", "after", "offered", "either", "keeps"


class Kind(NamedTuple):
    """One kind of start. reads_as: what the stop that stood reads as, "" when nothing was in the way. request: a request
    of the Task API, or one of the three above. who: stops.MUXXY, stops.PERSON or UNKNOWN. before: who had started the
    task on this same thing already, a person before Muxxy, "" when nobody had. With nothing in the way, only request and
    who are said."""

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
        stood = stops.standing(*then)
        who = _who(stop.answered_who)
        kind = Kind("", False, request, who)
        if stood is not None:
            tries = decide.tries(stood, stops.streak(*then), runs_since(then, stood))
            kind = Kind(stood.reads_as or "", bool(stood.pr_url), request, who, _who_before(tries))
        until, ended = _ended(task, stood, at)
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
        return stops.asked(stop.answered_by, stop.answered_who)
    if stop.answered_who == stops.MUXXY and stop.answered_by == steps.RUN_AGAIN:
        # One on a stronger model begins from the base, so this went on from its work with what it had.
        return steps.RETRY
    return {steps.MERGE: steps.MERGES, steps.START_OVER: steps.RESTART}.get(stop.answered_by, AGAIN)


def _starts(each: Told) -> bool:
    return each.what in stops.STARTS


def _reopens(each: Told) -> bool:
    return each.what == "task_status_changed" and each.says.get("from") == "closed"


def _who(answered_who: str | None) -> str:
    if not answered_who:
        return UNKNOWN
    return stops.MUXXY if answered_who == stops.MUXXY else stops.PERSON


def _who_before(tries: list[Stop]) -> str:
    """Who had started the task on the same thing before, as the table counts it (decide.tries)."""
    who = {_who(stop.answered_who) for stop in tries if stop.answered_at is not None}
    return next((each for each in (stops.PERSON, UNKNOWN, stops.MUXXY) if each in who), "")


def _ended(task: Known, stood: Stop | None, at: datetime) -> tuple[datetime | None, str]:
    """When the work of a start ended, and how: at the task's next stop, or once its pull request was ready or the task
    closed."""
    story = task.story
    later = next((stop for stop in story.stops if stop.at > at), None)
    since = [each for each in story.told if each.at > at and (later is None or each.at < later.at)]
    for each in since:
        to = each.says.get("to") if each.what == "task_status_changed" else ""
        if to in ("ready", "closed"):
            told = [other for other in story.told if other.at <= each.at]
            return each.at, _came_to(to, each.says.get("reason_kind"), told, at)
    if later is None:
        status = str(task.row["status"])
        if status not in ("ready", "closed"):
            return None, GOING
        return None, _came_to(status, task.row.get("reason_kind"), story.told, at)
    if later.status == stops.CANCELED:
        return later.at, CANCELED
    return later.at, SAME if stood is not None and _stopped_again(story, stood, later) else OTHER


def _came_to(status: str, why: str | None, told: list[Told], at: datetime) -> str:
    """What a start came to whose task was left ready or closed for this reason. told: the task's events until then. at:
    when it was started."""
    if status == "ready":
        if why in _REVIEWED_OR_ASKED:
            # A review from before the start may stand still: the start only had to merge. One of a pull request that
            # another took the place of says nothing of that one.
            since = _opened_at(told)
            verdicts = [
                each.says.get("verdict")
                for each in stops.settled(told)
                if each.what == "pull_request_reviewed" and (since is None or each.at >= since)
            ]
            return PASSED if verdicts[-1:] == ["clean"] else WAITS
        return PASSED if why in _REVIEW_PASSED else WAITS
    # The workflow says that it merged. Before it did, its event told of that. The planner tells of a merge it found.
    merged = [each for each in told if each.what == "pull_request_merged" and each.at > at]
    ours = not why and any(each.says.get("source") == "run" for each in merged)
    return PASSED if why == _MERGED or ours else CLOSED


def _opened_at(told: list[Told]) -> datetime | None:
    """When the task's newest pull request was first told of, None when nothing told of one. A start that goes on at a
    pull request tells of it again."""
    opened = [each for each in told if each.what == "pull_request_opened"]
    return next((each.at for each in opened if each.says.get("pr_url") == opened[-1].says.get("pr_url")), None)


def _stopped_again(story: Story, stood: Stop, later: Stop) -> bool:
    """Whether the task stopped here as it had before, with nothing in between that got past it."""
    if (later.reads_as, bool(later.pr_url)) != (stood.reads_as, bool(stood.pr_url)):
        return False
    then = stops.until(story, later.at)
    return any((stop.at, stop.id) == (stood.at, stood.id) for stop in stops.streak(*then)[:-1])


# What the table says of a kind of start.


def says(kind: Kind) -> str:
    """What the table says of this kind of start, by the rules that decide a stopped task's steps. Everything but the
    stop is in the start's favor: its goal runs and has room, and nothing else is in the way. AFTER covers a failure that
    nothing had read yet too, which has no step until something has."""
    if table.row(kind.reads_as, kind.has_pull).condition == conditions.HELD:
        return KEEPS
    found = {_says(each) for each in _may_be(kind)}
    return found.pop() if len(found) == 1 else EITHER


def _may_be(kind: Kind) -> Iterator[Kind]:
    """Every kind of start that one with something left unsaid may be."""
    for who in (stops.MUXXY, stops.PERSON) if kind.who == UNKNOWN else (kind.who,):
        for before in (stops.MUXXY, stops.PERSON) if kind.before == UNKNOWN else (kind.before,):
            requests = (kind.request,)
            if kind.request == AGAIN:
                requests = _RETRIES if who != stops.MUXXY else (*_OWN_RETRIES, *((steps.REVIEW,) * kind.has_pull))
            yield from (kind._replace(who=who, before=before, request=request) for request in requests)


@functools.cache
def _says(kind: Kind) -> str:
    found = {_offers(kind, stop, facts) for stop, facts in _cases(kind)}
    return OFFERED if OFFERED in found else AFTER if AFTER in found else NEVER


def _offers(kind: Kind, stop: Stop, facts: Facts) -> str:
    """Whether the start is offered in one case, and whether that is only because what stopped the task is over."""
    comes = decide.offered(stop, facts)
    named = (comes.own,) if kind.who == stops.MUXXY else comes.names
    if comes.state == conditions.UNREADABLE:
        # No record says whether it is over, as for the GitHub app: only the press that says so starts the task.
        over = table.row(kind.reads_as, kind.has_pull).over
        return AFTER if over and steps.among(kind.request, (over,)) else NEVER
    if not steps.among(kind.request, filter(None, named)):
        return NEVER
    changed = comes.condition != conditions.NOTHING and comes.state == conditions.OVER
    changed = changed or facts.pushed or (facts.pull == "closed" and kind.reads_as != _LEFT_CLOSED)
    return AFTER if changed or comes.reads_as != kind.reads_as else OFFERED


_AT = datetime(2026, 1, 1, tzinfo=UTC)
_LEFT_CLOSED = "pull_left_closed"


def _cases(kind: Kind) -> Iterator[tuple[Stop, Facts]]:
    """The stop in every case that changes what is offered: while what stopped the task holds and once it is over, with
    and without a stronger model left, by what the pull request's review came to and whether a person closed that or
    pushed to it since, and with every try of Muxxy's own left or only the one it took."""
    own = kind.who == stops.MUXXY
    parked = ("review_unresolved", "failed") if kind.has_pull else ("failed",)
    reviews = ("", "findings", "passed") if kind.has_pull else ("",)
    pulls = [("", False)]
    if kind.has_pull:
        pulls = [("closed", False)]
        if kind.reads_as != _LEFT_CLOSED:
            pulls += [("open", False), ("open", True)]
    every = [frozenset(steps.STEPS), *(frozenset({step}) for step in steps.STEPS if steps.among(kind.request, (step,)))]
    left = every if own else [frozenset[str]()]
    for over, status, stronger, review, (pull, pushed), own_left in itertools.product(
        (False, True), parked, (True, False), reviews, pulls, left
    ):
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
            "answered_over": over,
            "checks_passed": over,
            "new_words": over,
            "disk_gb": 2 if over else 1,
            "change": Change(closed=over),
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
                pull=pull,
                pushed=pushed,
                muxxys=True,
                review_passed=review == "passed",
                findings_left=review == "findings",
                insecure=False,
                switch=False,
                actions_down=False,
                stronger=stronger,
                too_big=True,
                over_turns=False,
                share=None,
                limit_usd="1",
                more_usd="2",
                own_left=own_left,
                **gone,
            ),
        )
