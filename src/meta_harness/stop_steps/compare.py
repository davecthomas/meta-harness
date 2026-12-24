"""What `mh stop-steps` prints: for each stopped task, what today's rules offer beside what the table of its steps does,
and for each cause, how the past starts of a stopped task ended, beside what the table says of them. It reads, and writes
nothing.

Before the table decides any step, a person reads this: a row that refuses starts that passed is corrected first
(docs/specs/actions-that-fix-the-cause.md, Build plan).
"""

from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

import psycopg

from meta_harness import display, stop_steps
from meta_harness.events import pages
from meta_harness.stop_steps import facts, past, steps, stops, table
from meta_harness.stop_steps.decide import Next
from meta_harness.stop_steps.past import Kind, Start
from meta_harness.stop_steps.stops import Stop, Story
from meta_harness.supervisor import failures

# How many tasks are read together. One read of their events names no more than this.
_BATCH = pages.IDS_PER_READ
_OUT_OF_TURNS = ("max_turns", "turn_limit")
# How much of its own checklist a run that ran out of turns had done.
MOST, HALF, NO_LIST, NO_RUN = "most", "half", "no list", "no run"
_CHECKLIST = {
    MOST: "most of the run's own checklist was done",
    HALF: "half of it or less was done",
    NO_LIST: "the run kept no checklist",
    NO_RUN: "the records do not name the run",
}

_ENDED = {
    past.SAME: "stopped the same way",
    past.OTHER: "stopped on something else, or further on",
    past.PASSED: "passed",
    past.WAITS: "left its pull request with no review that passed on record",
    past.CLOSED: "closed another way",
    past.CANCELED: "was canceled",
    past.GOING: "still runs",
}
_ASKED = {
    steps.RETRY: "a retry",
    steps.HIGH: "a stronger model",
    steps.MORE: "a higher spend limit",
    steps.MERGES: "the merge",
    steps.RESTART: "a start over",
    steps.REVIEW: "another review",
    past.AGAIN: "a retry of some kind",
    past.TAKEN_IN: "the issue again",
    past.UNSAID: "a start with no record of what it was",
}
_WHO = {stops.MUXXY: "Muxxy", stops.PERSON: "a person", past.UNKNOWN: "someone the records do not name"}
_BEFORE = {
    "": "the first",
    stops.MUXXY: "after a try of Muxxy's own",
    stops.PERSON: "after a person's try",
    past.UNKNOWN: "after a try with no record of whose",
}
_SAYS = {
    past.NEVER: "The table never offers it",
    past.AFTER: "The table offers it only after a change, such as the end of what stopped the task",
    past.OFFERED: "The table offers it",
    past.EITHER: "The table offers it in some cases only, and the record does not say which this was",
    past.KEEPS: "The table keeps the steps of today's rules for it",
}


@dataclass
class Tally:
    """The past starts of one kind, by how they ended. cost: what those that stopped the same way cost. noted: whether
    the table offered each, where that was noted, and how the start ended."""

    ended: Counter[str] = field(default_factory=Counter)
    cost: Decimal = Decimal(0)
    noted: Counter[tuple[bool, str]] = field(default_factory=Counter)

    def add(self, start: Start) -> None:
        self.ended[start.ended] += 1
        if start.ended == past.SAME:
            self.cost += start.usd
        if start.was_offered is not None:
            self.noted[start.was_offered, start.ended] += 1


@dataclass(frozen=True)
class Compared:
    """One stopped task: the steps today's rules offer, what the table says, and the start after its stop, if any."""

    task_id: str
    status: str
    today: tuple[str, ...]
    next: Next
    after: Start | None


@dataclass(frozen=True)
class Report:
    """Everything the command prints. refused_key: how many stops of each cause a provider's refusal of the payer's own
    key or credit made. out_of_turns: how many stops ran out of turns with no pull request, by how much of the run's own
    checklist was done (_CHECKLIST)."""

    tasks: list[Compared]
    starts: dict[Kind, Tally]
    refused_key: Counter[str]
    out_of_turns: Counter[str]


def read(conn: psycopg.Connection, events: Any, now: datetime | None = None) -> Report:
    """Reads every task, since one that works again or has closed was started after its stops. It takes their ids once
    and then reads _BATCH of them at a time, so a task that moves meanwhile hides no other. events: the event client. No
    transaction is open while events are read, so conn must be autocommit."""
    from meta_harness.tasks import store

    ids = store.matching_ids(conn, None, None, None)
    report = Report([], {}, Counter(), Counter())
    for start in range(0, len(ids), _BATCH):
        _add(report, conn, events, store.rows_of(conn, ids[start : start + _BATCH]), now)
    return report


def _add(
    report: Report, conn: psycopg.Connection, events: Any, rows: dict[str, dict[str, Any]], now: datetime | None
) -> None:
    """Counts these tasks in the report."""
    from meta_harness.tasks import store

    stories = stops.history(conn, events.read, rows, also=past.ALSO)
    stopped = {task_id: row for task_id, row in rows.items() if row["status"] in stops.STOPPED}
    current = stop_steps.of(stopped.values(), events, now)
    today = facts.today(stopped.values())
    # One that stopped again meanwhile has steps of two stops, so it is left out.
    since = {task_id: row["status_changed_at"] for task_id, row in store.rows_of(conn, list(stopped)).items()}
    current = {id_: found for id_, found in current.items() if since.get(id_) == stopped[id_]["status_changed_at"]}
    for task_id, row in rows.items():
        task = facts.known(row, stories[task_id])
        starts = past.starts(task)
        for start in starts:
            report.starts.setdefault(start.kind, Tally()).add(start)
        for stop in task.story.stops:
            reads_as = stop.reads_as or table.UNKNOWN
            if failures.from_words(stop.reason).refused_key:
                report.refused_key[reads_as] += 1
            if reads_as in _OUT_OF_TURNS and not stop.pr_url:
                report.out_of_turns[_mostly_done(task.story, stop)] += 1
        if task_id in current:
            found = current[task_id]
            after = _after(starts, found.stop)
            report.tasks.append(Compared(task_id, row["status"], tuple(today.get(task_id, ())), found, after))


def _after(starts: list[Start], stop: Stop | None) -> Start | None:
    """The last start after the stop that stands."""
    return next((start for start in reversed(starts) if stop is not None and start.at > stop.at), None)


def _mostly_done(story: Story, stop: Stop) -> str:
    """How much of its own checklist the run that ran out of turns had done, by that run's newest checklist: a run
    beside it or before it kept another."""
    ran_out = [run["id"] for run in stop.runs if run.get("end_reason") in _OUT_OF_TURNS]
    if not ran_out and len(stop.runs) == 1:
        ran_out = [stop.runs[0]["id"]]
    if not ran_out:
        return NO_RUN
    kept = {
        each.says["run_id"]: each.says.get("steps") or []
        for each in story.told
        if each.what == "plan_updated" and each.says.get("run_id") in ran_out
    }
    if not any(kept.values()):
        return NO_LIST
    return MOST if any(_most(list_) for list_ in kept.values()) else HALF


def _most(checklist: list[dict[str, Any]]) -> bool:
    return sum(step.get("status") == "done" for step in checklist) * 2 > len(checklist)


# What is printed.


def lines(report: Report) -> Iterator[str]:
    """The report, a line at a time."""
    yield f"Stopped tasks: {_n(len(report.tasks))}"
    for task in report.tasks:
        yield from _task_lines(task)
    yield ""
    yield "Past starts of stopped tasks, by what stopped them"
    yield "A run whose cost nobody could learn counts its whole spend limit."
    yield from _start_lines(report.starts)
    yield ""
    yield from _counted(
        "Stops where a provider refused the payer's own key or credit", dict(report.refused_key.most_common())
    )
    turns = report.out_of_turns
    yield f"Stops that ran out of turns with no pull request: {_n(turns.total())}"
    for done, words in _CHECKLIST.items():
        if turns[done]:
            yield f"  {words}: {_n(turns[done])}"


def _task_lines(task: Compared) -> Iterator[str]:
    found = task.next
    yield f"{task.task_id}  {task.status}  {found.reads_as or 'nothing in the way'}"
    yield f"  today: {', '.join(task.today) or 'no step'}"
    yield f"  table: {', '.join(_said(found)) or 'no step'}"
    if task.after is None:
        yield "  it was not started since"
    else:
        yield f"  the start since: {_asked(task.after.kind)}. It {_ENDED[task.after.ended]}"


def _asked(kind: Kind) -> str:
    return f"{_WHO[kind.who]} asked for {_ASKED[kind.request]}"


def _start_lines(starts: dict[Kind, Tally]) -> Iterator[str]:
    """The kinds of start under what stopped the task, those with the most starts first."""
    stood: dict[tuple[str, bool], dict[Kind, Tally]] = {}
    for kind, tally in starts.items():
        stood.setdefault((kind.reads_as, kind.has_pull), {})[kind] = tally
    if not stood:
        yield "  none"
    counts = {where: sum(tally.ended.total() for tally in kinds.values()) for where, kinds in stood.items()}
    for where in sorted(stood, key=lambda each: (-counts[each], each)):
        reads_as, has_pull = where
        named = f"{reads_as}, with {'a' if has_pull else 'no'} pull request" if reads_as else "nothing in the way"
        yield f"{named}: {_n(counts[where])}"
        for kind, tally in sorted(stood[where].items(), key=lambda each: (-each[1].ended.total(), each[0])):
            yield from _kind_lines(kind, tally)


def _kind_lines(kind: Kind, tally: Tally) -> Iterator[str]:
    line = f"  {_asked(kind)}"
    if kind.reads_as:
        line += f", {_BEFORE[kind.before]}"
    line += f": {_n(tally.ended.total())}"
    # The table says nothing of a start with no stop in its way, or whose request is no step.
    if kind.reads_as and kind.request not in (past.TAKEN_IN, past.UNSAID):
        line += f". {_SAYS[past.says(kind)]}"
    yield line
    for ended, count in tally.ended.most_common():
        yield f"    {_ENDED[ended]}: {_n(count)}{f', which cost {display.money(tally.cost)}' if ended == past.SAME else ''}"
    for (offered, ended), count in tally.noted.most_common():
        yield f"    noted as {'offered' if offered else 'not offered'}, and it {_ENDED[ended]}: {_n(count)}"


def _said(found: Next) -> Iterator[str]:
    if found.own:
        yield f"Muxxy's own {found.own}"
    yield from found.names
    if found.waits_for:
        # Which ones is another goal's own business, and this output is copied around.
        yield f"waits for other work ({_n(len(found.waits_for))})"
    if found.says and found.says != found.reads_as:
        yield f"says {found.says}"
    if found.unread:
        yield f"could not read {' and '.join(found.unread)}"


def _counted(what: str, counts: dict[str, int]) -> Iterable[str]:
    yield f"{what}: {_n(sum(counts.values()))}"
    for name, count in counts.items():
        yield f"  {name}: {_n(count)}"


def _n(count: int) -> str:
    return display.number(count, 0)
