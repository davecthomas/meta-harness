"""Each past start of a stopped task: whether the table of its steps (stop_steps/table.py) would have offered that start,
and how it ended. `mh stop-steps` counts them (stop_steps/compare.py).

A record from before `tasks.stop` lacks some of what the table reads, such as the issue's words at that time. Each such
fact is tried both ways. When the answer is the same either way, the start is decided. When it is not, nothing decides
it, and the facts that would are named.

The start did begin a run, so its goal was running then, had room for it, and no system that a run needs was down.
"""

import itertools
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
from typing import Any

from meta_harness.stop_steps import conditions, decide, facts, steps, stops, table
from meta_harness.stop_steps.facts import Change, Facts, Known
from meta_harness.stop_steps.stops import Stop, Story, Told

# How a start ended: it stopped on the same condition, or on another one, it got through, somebody canceled it, or it
# still goes on.
SAME, OTHER, PASSED, CANCELED, GOING = "same", "other", "passed", "canceled", "going"
# The events read beside those `stops.history` reads.
ALSO = ("security_reviewed", "task_routed", "plan_updated")
# An amount and a disk size as good as any, where only whether there is one matters.
_MORE, _A_DISK = "1", 1_000_000
# What one condition reads that no record keeps, by its fact's name, while it holds and once it is over.
_HELD_OR_OVER: dict[str, tuple[str, dict[str, Any], dict[str, Any]]] = {
    conditions.NO_MODEL_KEY: ("key", {"has_key": False}, {"has_key": True}),
    conditions.NO_GITHUB: ("github", {"has_github": False}, {"has_github": True}),
    conditions.NOT_A_MUXXY_DEV: ("dev", {"muxxy_dev": False}, {"muxxy_dev": True}),
    conditions.CHECK_LIMIT_LOW: ("limit", {"limit_raised": False}, {"limit_raised": True}),
    conditions.CHANGE_NOT_MERGED: ("change", {"change": Change(waits=("?",))}, {"change": Change(closed=True)}),
}


@dataclass(frozen=True)
class Seen:
    """What was seen of the systems outside Muxxy, oldest first. None when it could not be read."""

    observations: list[Any] | None = None

    def down(self, system: str, at: datetime) -> bool | None:
        """Whether the system was down then, None when nothing had been seen of it."""
        from meta_harness import outside

        then = [each for each in self.observations or () if each.system == system and each.at <= at.timestamp()]
        return outside.fold(then, at.timestamp()).is_down(system) if then else None


@dataclass(frozen=True)
class Start:
    """One start after a stop. usd: what its runs cost, None when a run's record does not say. offered: whether the
    table would have offered it, None when the record does not decide that, and `lacks` names what it lacks."""

    stop: Stop
    step: str
    who: str
    at: datetime
    ended: str
    usd: Decimal | None
    offered: bool | None
    lacks: tuple[str, ...] = ()
    was_offered: bool | None = None


@dataclass(frozen=True)
class _Asked:
    """A start as its stop's record has it."""

    at: datetime
    step: str
    who: str
    was_offered: bool | None = None
    # The requests it may have been: an event does not say whether a retry raised the task's limit.
    requests: tuple[str, ...] = field(default=())


def starts(
    row: dict[str, Any], story: Story, costs: Iterable[tuple[datetime, Decimal | None]], seen: Seen
) -> list[Start]:
    """Every start of a task that a stop stood in the way of, oldest first. row: the task's. costs: when each of its
    runs ended, and what it spent."""
    found: list[Start] = []
    costs = list(costs)
    own = 0
    for asked in _asked(story):
        then = _until(story, asked)
        task = facts.known(row, then)
        if task.stop is not None:
            until, ended = _ended(row, story, task.stop, asked.at)
            asked = _stronger_than_before(story, task, asked, until)
            offered, lacks = _offered(task, _facts(task, asked.at, own, seen), asked, story, seen)
            spent = [usd for at, usd in costs if asked.at < at and (until is None or at <= until)]
            usd = None if None in spent else sum((each for each in spent if each is not None), Decimal(0))
            found.append(
                Start(task.stop, asked.step, asked.who, asked.at, ended, usd, offered, lacks, asked.was_offered)
            )
        own = own + 1 if asked.who == stops.MUXXY else 0
    return found


def _asked(story: Story) -> list[_Asked]:
    """The starts that answered the task's stops. A cancel and the failure before it may have the same one."""
    found: dict[datetime, _Asked] = {}
    for stop in story.stops:
        if stop.answered_at is None or not stop.answered_by:
            continue
        who = stop.answered_who or stops.PERSON
        request = steps.STEPS[stop.answered_by].request
        requests = (request, steps.MORE) if stop.id is None and request == steps.RETRY else (request,)
        if who == stops.MUXXY and stop.answered_by == steps.REVIEW_AGAIN:
            requests = (steps.REVIEW,)
        found[stop.answered_at] = _Asked(stop.answered_at, stop.answered_by, who, stop.was_offered, requests)
    return [found[at] for at in sorted(found)]


def _until(story: Story, asked: _Asked) -> Story:
    """What had happened when the task was started, with this start not yet on its stops."""
    blank = {"answered_by": None, "answered_who": None, "answered_at": None, "was_offered": None}
    before = []
    for stop in (each for each in story.stops if each.at <= asked.at):
        if stop.answered_at is not None and stop.answered_at >= asked.at:
            stop = replace(stop, **blank)
        if stop.fixed_at is not None and stop.fixed_at > asked.at:
            stop = replace(stop, fixed_at=None)
        before.append(stop)
    ran = [run for run in story.runs if run.ended_at <= asked.at]
    return Story(before, ran, [each for each in story.told if each.at <= asked.at])


def _ended(row: dict[str, Any], story: Story, stop: Stop, at: datetime) -> tuple[datetime | None, str]:
    """When the work a start began ended, and how: at the task's next stop, or once it was ready to merge."""
    later = [each for each in story.stops if each.at > at]
    good = [each.at for each in story.told if each.at > at and _went_through(each)]
    if later and (not good or later[0].at <= good[0]):
        if later[0].status == stops.CANCELED:
            return later[0].at, CANCELED
        same = table.condition_of(_read_again(later[0], row)) == table.condition_of(stop)
        return later[0].at, SAME if same else OTHER
    if good:
        return good[0], PASSED
    return None, PASSED if row["status"] in ("ready", "closed") else GOING


def _read_again(stop: Stop, row: dict[str, Any]) -> Stop:
    return replace(stop, reads_as=table.reading(stop, row))


def _went_through(each: Told) -> bool:
    return each.what == "task_status_changed" and each.says.get("to") in ("ready", "closed")


def _stronger_than_before(story: Story, task: Known, asked: _Asked, until: datetime | None) -> _Asked:
    """The start as one on a stronger model, when an event only says that the task was retried and its next run was
    routed to a tier above every one before."""
    if asked.requests == (steps.HIGH,) or steps.STEPS[asked.step].request not in (steps.RETRY, steps.REVIEW):
        return asked
    from meta_harness.run_service import routing

    names = routing.tier_names()
    before = facts.tier_then(task, names, False)
    after = [
        str(each.says.get("tier") or "")
        for each in story.told
        if each.what == "task_routed" and each.at > asked.at and (until is None or each.at <= until)
    ][:1]
    if not before or not after or after[0] not in names or names.index(after[0]) <= names.index(before):
        return asked
    step = steps.FIX_STRONGER if task.stop is not None and task.stop.pr_url else steps.STRONGER
    return replace(asked, step=step, requests=(steps.HIGH,))


def _facts(task: Known, at: datetime, own: int, seen: Seen) -> Facts:
    """What the record says of the task as it stood when it was started. own: how many starts of Muxxy's own came since
    a person's, which today's rules allow a few of."""
    from meta_harness.run_service import routing, task_activities
    from meta_harness.tasks import kinds, store

    stop, newest = task.stop, task.newest
    assert stop is not None
    heads = [str(each.says["head_sha"]) for each in task.story.told if each.says.get("head_sha")]
    names, top = routing.tier_names(), task_activities.FLOOR_FOR_COMPLEXITY["high"]
    tier = facts.tier_then(task, names, False)
    reviewed = facts.reviewed(task.story.told, stop, newest.head_sha or (heads[-1] if heads else ""))
    reviewed.pop("unread")
    system = table.system_of(task.reads_as)
    closed = task.reads_as == "pull_left_closed"
    return Facts(
        now=at,
        goal="active",
        share=None,
        issue=True,
        switch=False,
        actions_down=False,
        over_turns=False,
        work_kept=True,
        has_key=True,
        status=newest.status,
        ended_by=newest.ended_by or "",
        streak=tuple(task.streak),
        after=tuple(facts.runs_after(task)),
        pull=("closed" if closed else "open") if newest.pr_url else "",
        muxxys=not kinds.adopted(task.row),
        review_only=kinds.of(task.row) == kinds.PULL_REQUEST_REVIEW,
        stronger=tier in names and top in names and names.index(tier) < names.index(top),
        too_big=True,
        limit_usd=_MORE,
        more_usd=_MORE,
        own_left=frozenset(steps.STEPS) if own < store.MAX_DRIVES else frozenset(),
        system_down=bool(system and seen.down(system, at)),
        # A stop that waits for a person's word keeps today's steps, so whatever started it is one of them.
        today=tuple(steps.STEPS),
        **reviewed,
    )


# A fact that no record keeps, by its name, and what the stop and the facts are either way.
_EitherWay = tuple[str, tuple[tuple[dict[str, Any], dict[str, Any]], ...]]


def _unknown(task: Known, asked: _Asked, story: Story, seen: Seen) -> list[_EitherWay]:
    """The facts that the record of this start lacks."""
    from meta_harness.run_service import routing

    stop = task.stop
    assert stop is not None
    condition = table.condition_of(stop)
    found: list[_EitherWay] = []
    if condition in _HELD_OR_OVER:
        name, held, over = _HELD_OR_OVER[condition]
        found.append((name, (({}, held), ({}, over))))
    if condition == conditions.DISK_FULL:
        given = {"limits": {"a run": {"disk_gb": 1}}}
        found.append(("disk", ((given, {"disk_gb": 0}), (given, {"disk_gb": _A_DISK}))))
    system = table.system_of(task.reads_as)
    if condition == conditions.SYSTEM_DOWN and (not system or seen.down(system, asked.at) is None):
        found.append(("systems", (({}, {"system_down": True}), ({}, {"system_down": False}))))
    if conditions.CONDITIONS[condition].words and not task.newest.pr_url:
        words = next((each.words for each in story.stops if each.at > asked.at), task.row.get("words"))
        if None in (words, stop.words):
            found.append(("words", (({}, {"new_words": False}), ({}, {"new_words": True}))))
        elif words != stop.words:
            found.append(("", (({}, {"new_words": True}),)))
    if not facts.tier_then(task, routing.tier_names(), False):
        found.append(("tier", (({}, {"stronger": False}), ({}, {"stronger": True}))))
    return found


def _offered(task: Known, then: Facts, asked: _Asked, story: Story, seen: Seen) -> tuple[bool | None, tuple[str, ...]]:
    """Whether the table offered the start, and what the record lacks when that depends on it."""
    stop = task.stop
    assert stop is not None
    if table.condition_of(stop) == conditions.APP_MISSING:
        return None, ("app",)
    if task.reads_as == table.UNREAD:
        return None, ("model",)
    unknown = _unknown(task, asked, story, seen)
    answers: dict[tuple[int, ...], bool] = {}
    for which in itertools.product(*(range(len(ways)) for _, ways in unknown)):
        on_stop: dict[str, Any] = {}
        on_facts: dict[str, Any] = {}
        for (_, ways), index in zip(unknown, which, strict=True):
            on_stop |= ways[index][0]
            on_facts |= ways[index][1]
        found = decide.offered(replace(stop, **on_stop), replace(then, **on_facts))
        names = (*found.names, found.own) if found.own else found.names
        answers[which] = any(steps.among(request, names) for request in asked.requests)
    if len(set(answers.values())) == 1:
        return next(iter(answers.values())), ()
    return None, tuple(
        name for index, (name, _) in enumerate(unknown) if any(_turns(answers, which, index) for which in answers)
    )


def _turns(answers: dict[tuple[int, ...], bool], which: tuple[int, ...], index: int) -> bool:
    """Whether this fact alone changes the answer from this one."""
    others = (each for each in answers if (*each[:index], *each[index + 1 :]) == (*which[:index], *which[index + 1 :]))
    return any(answers[each] != answers[which] for each in others)
