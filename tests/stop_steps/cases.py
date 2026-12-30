"""Every reading of a stop in every state it can be in, and what `decide.offered` says of each.

`tests/stop_steps/every_reading.json` holds the answers, so a changed row shows as a change to that file. After a change
that is meant, write it again with `uv run python -m tests.stop_steps.cases` and read what changed."""

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from meta_harness.stop_steps import conditions, steps, table
from meta_harness.stop_steps.decide import Next, offered
from meta_harness.stop_steps.facts import Change, Facts
from meta_harness.stop_steps.stops import Stop

RECORDED = Path(__file__).with_name("every_reading.json")
PR = "https://github.com/o/r/pull/7"
AT = datetime(2027, 1, 4, 9, tzinfo=UTC)
# A system with no row of its own, and a cause this code does not know.
READINGS = (*table.ROWS, "tracker_jira", "a_cause_from_later_code")
# The conditions a task falls in only on a pull request.
_ON_A_PULL_REQUEST = (
    conditions.CHECK_LIMIT_LOW,
    conditions.CHECK_FAILING,
    conditions.FINDINGS,
    conditions.CONFLICT,
    conditions.PULL_CLOSED,
    conditions.MERGED,
)
# The states in which every reading has the same answer. They have a test of their own and are not recorded.
ENDED = ("goal met", "goal canceled", "issue left", "issue split", "issue being split")
_ALL_LEFT = frozenset(steps.STEPS)
NO_ROOM: dict[str, Any] = {"share": Decimal(0)}
# What a fact says once each condition is over. One not here is over from the start, or no fact ends it.
_ENDED: dict[str, tuple[dict[str, Any], dict[str, Any], str]] = {
    # condition: what holds it, what ends it, and the name it is unread by.
    conditions.SYSTEM_DOWN: ({"system_down": True, "down": frozenset({"github_api"})}, {}, "systems"),
    conditions.CHANGE_NOT_MERGED: (
        {"change": Change(waits=("o/r#2",))},
        {"change": Change(closed=True)},
        "change",
    ),
    conditions.CHECK_LIMIT_LOW: ({}, {"answered_over": True}, "answer"),
    conditions.APP_MISSING: ({}, {"answered_over": True}, "answer"),
    conditions.CONFLICT: ({}, {"answered_over": True}, ""),
    conditions.PULL_CLOSED: ({}, {"answered_over": True}, ""),
    conditions.DISK_FULL: ({"disk_gb": 10}, {"disk_gb": 20}, "disk"),
    conditions.NO_MODEL_KEY: ({"has_key": False}, {"has_key": True}, "key"),
    conditions.NO_GITHUB: ({}, {"has_github": True}, "github"),
    conditions.NOT_A_MUXXY_DEV: ({}, {"muxxy_dev": True}, "dev"),
    conditions.MONEY_GOAL: (NO_ROOM, {"share": None}, "room"),
    conditions.FINDINGS: ({}, {"review_passed": True}, "reviews"),
    conditions.FIX_UNFINISHED: ({}, {"review_passed": True}, "reviews"),
    conditions.CHECK_FAILING: ({}, {"checks_passed": True}, "reviews"),
}


@dataclass(frozen=True)
class Case:
    """One reading in one state, and what comes next."""

    reading: str
    has_pull: bool
    state: str
    stop: Stop
    facts: Facts
    next: Next


def stopped(reading: str, has_pull: bool, minute: int = 0, **fields: Any) -> Stop:
    """A stop that reads as this. One on a pull request parks there."""
    on_pull = {"pr_url": PR, "head_sha": "h", "work_sha": "w"} if has_pull else {}
    fields = {"limits": {"r": {"disk_gb": 10}}, "runs": [{"id": "r", "turns": 81, "usd": "2"}], **on_pull, **fields}
    status = "review_unresolved" if has_pull else "failed"
    return Stop("t-1", AT + timedelta(minutes=minute), status, id=minute + 1, reads_as=reading, **fields)


def known(stop: Stop, **changed: Any) -> Facts:
    """The plain facts of a stop: its condition holds, a stronger model is left, and nothing has been tried."""
    condition = table.condition_of(stop)
    holds = _ENDED.get(condition, ({}, {}, ""))[0]
    plain: dict[str, Any] = {
        "now": stop.at + timedelta(minutes=1),
        "status": stop.status,
        "streak": (stop,),
        "goal": "active",
        "share": None,
        "issue": True,
        "muxxys": True,
        "work_kept": True,
        "insecure": False,
        "switch": False,
        "system_down": False,
        "actions_down": False,
        "over_turns": False,
        "has_key": True,
        "readable_since": stop.at,
        "pull": ("closed" if stop.reads_as == "pull_left_closed" else "open") if stop.pr_url else "",
        "stronger": True,
        "own_left": _ALL_LEFT,
        "limit_usd": "5.00",
        "more_usd": "10.00",
        "disk_gb": 10,
        "today": (steps.MERGE_AS_IS, steps.OPEN_PULL_REQUEST) if stop.pr_url else (steps.RUN_AGAIN,),
    }
    return Facts(**{**plain, **holds, **changed})


def _used_up(stop: Stop, **changed: Any) -> Facts:
    """Muxxy has no try left and no stronger model."""
    return known(stop, **{"own_left": frozenset(), "stronger": False, "too_big": True, **changed})


def _after(stop: Stop, step: str, who: str = "pat") -> Stop:
    """The same stop once before, answered with this step."""
    return replace(stop, id=0, at=stop.at - timedelta(hours=1), answered_by=step, answered_who=who, answered_at=stop.at)


def _canceled(stop: Stop, turns: int | None, step: str = steps.RUN_AGAIN) -> tuple[Stop, Facts]:
    """The stop, answered with this step, and a person's cancel of the run after it at this many turns, None for one that
    never ran."""
    answered = replace(stop, answered_by=step, answered_who="pat", answered_at=stop.at)
    after = () if turns is None else ({"id": "r2", "turns": turns, "minutes": turns, "usd": str(turns / 40)},)
    return answered, _used_up(
        answered, status="canceled", ended_by="person", after=after, stronger=turns is None or turns < 81
    )


def _over(stop: Stop) -> tuple[Stop, Facts]:
    ends = _ENDED.get(table.condition_of(stop), ({}, {}, ""))[1]
    fixed = replace(stop, fixed_at=stop.at)
    plain = {"system_down": False, "down": frozenset()}
    return fixed, known(fixed, **{**plain, **ends})


def _states(stop: Stop) -> Iterator[tuple[str, Stop, Facts]]:
    """Each state, by name."""
    row = table.row(stop.reads_as or "", bool(stop.pr_url))
    yield "first", stop, known(stop)
    yield "at ask", stop, known(stop, asks=True)
    yield "no try and no stronger model left", stop, _used_up(stop)
    # A start over begins a new streak, so it never comes before the same stop in one.
    tried = [offer.step for offer in row.offers if steps.STEPS[offer.step].request not in ("", steps.RESTART)]
    for step in dict.fromkeys(tried):
        stronger = step not in (steps.STRONGER, steps.FIX_STRONGER)
        yield f"again after {step}", stop, _used_up(stop, streak=(_after(stop, step), stop), stronger=stronger)
    yield "canceled early", *_canceled(stop, 5)
    yield "canceled late", *_canceled(stop, 152)
    yield "canceled before it ran", *_canceled(stop, None)
    yield "over", *_over(stop)
    yield "over at ask", *(lambda over: (over[0], replace(over[1], asks=True)))(_over(stop))
    name = _ENDED.get(row.condition, ({}, {}, ""))[2]
    if name:
        yield "unreadable", stop, known(stop, unread=frozenset({name}))
    up = {"system_down": False, "down": frozenset()}
    yield "no room", stop, _used_up(stop, **NO_ROOM, **up)
    yield "no room at the ceiling", stop, _used_up(stop, at_ceiling=True, **NO_ROOM, **up)
    yield "goal paused", stop, _used_up(stop, goal="paused")
    yield "goal met", stop, known(stop, goal="met")
    yield "goal met, issue set aside", stop, _used_up(stop, goal="met", set_aside=True)
    yield "goal canceled", stop, known(stop, goal="canceled")
    yield "issue left", stop, known(stop, left=True, holder="g-2")
    yield "issue split", stop, known(stop, split=True)
    yield "issue being split", stop, known(stop, splitting=True)
    yield "no issue", stop, _used_up(stop, goal="none", issue=False)
    yield "unread for hours", stop, known(stop, now=stop.at + timedelta(hours=2))
    yield "GitHub Actions down", stop, _used_up(stop, actions_down=True)
    yield "system down", stop, _used_up(stop, down=frozenset({"temporal"}))
    yield "switch on", stop, _used_up(stop, switch=True)
    if stop.pr_url:
        yield from _on_a_pull_request(stop)


def _on_a_pull_request(stop: Stop) -> Iterator[tuple[str, Stop, Facts]]:
    failed = replace(stop, status="failed")
    yield "failed", failed, _used_up(failed)
    yield "failed, review passed", failed, _used_up(failed, review_passed=True)
    yield "review passed", stop, _used_up(stop, review_passed=True)
    yield "review passed, goal merges", stop, _used_up(stop, review_passed=True, merges=True)
    yield "review passed, security review did not", stop, _used_up(stop, review_passed=True, insecure=True, merges=True)
    yield "checks passed, no review", stop, known(stop, checks_passed=True, merges=True)
    yield "somebody pushed", stop, _used_up(stop, pushed=True)
    yield "pull request closed", stop, _used_up(stop, pull="closed")
    yield "pull request merged", stop, _used_up(stop, pull="merged")
    yield "not Muxxy's pull request", stop, _used_up(stop, muxxys=False)
    yield "review only", stop, _used_up(stop, muxxys=False, review_only=True, review_passed=True)


def _with_none(reading: str) -> bool:
    """Whether a task with no pull request can stop on this."""
    outside = reading == "checks_stopped_outside"
    return not outside and table.row(reading, False).condition not in _ON_A_PULL_REQUEST


def every() -> list[Case]:
    """Each reading, with a pull request and with none, in each state."""
    return [
        Case(reading, has_pull, state, stop, facts, offered(stop, facts))
        for reading in READINGS
        for has_pull in ((False, True) if _with_none(reading) else (True,))
        for state, stop, facts in _states(stopped(reading, has_pull))
    ]


def _line(found: Next) -> str:
    """What comes next, in one line."""
    says = "its reading" if found.says == found.reads_as else found.says
    parts = [f"{found.who}: {', '.join(found.names) or 'no step'}", f"says {says}"]
    parts += [f"Muxxy {found.own}"] if found.own else []
    parts += [f"waits for {', '.join(found.waits_for)}"] if found.waits_for else []
    parts += [f"cannot read {', '.join(found.unread)}"] if found.unread else []
    parts += [f"short at {found.short}"] if found.short else []
    return "; ".join(parts)


def recorded(cases: list[Case]) -> dict[str, dict[str, str]]:
    """Every answer, with the states that have it. The readings that have the same answers are one entry."""
    answers: dict[tuple[str, bool], dict[str, str]] = {}
    for case in (each for each in cases if each.state not in ENDED):
        answers.setdefault((case.reading, case.has_pull), {})[case.state] = _line(case.next)
    alike: dict[str, list[tuple[str, bool]]] = {}
    for key, states in answers.items():
        alike.setdefault(json.dumps([key[1], states]), []).append(key)
    return {
        f"{'on a pull request' if keys[0][1] else 'no pull request'}: {', '.join(reading for reading, _ in keys)}": (
            _by_answer(answers[keys[0]])
        )
        for keys in alike.values()
    }


def _by_answer(states: dict[str, str]) -> dict[str, str]:
    """The states by the answer they have."""
    found: dict[str, list[str]] = {}
    for state, answer in states.items():
        found.setdefault(answer, []).append(state)
    return {answer: "; ".join(them) for answer, them in found.items()}


def _write(path: Path, say: Callable[[str], None] = print) -> None:
    path.write_text(json.dumps(recorded(every()), indent=1) + "\n")
    say(f"wrote {path}")


if __name__ == "__main__":
    _write(RECORDED)
