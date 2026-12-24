"""What `mh stop-steps` prints: for each stopped task, what today's rules offer beside what the table of its steps does,
and for each cause, how the past starts that the table would have refused ended. It reads, and writes nothing.

Before the table decides any step, a person reads this: a row that would have refused starts that passed is corrected
first (docs/specs/actions-that-fix-the-cause.md, Build plan).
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
from meta_harness.stop_steps import facts, past, stops, table
from meta_harness.stop_steps.decide import Next
from meta_harness.stop_steps.past import CANCELED, GOING, OTHER, PASSED, SAME, Start
from meta_harness.stop_steps.stops import Stop, Story
from meta_harness.supervisor import failures

# The tasks read: those stopped, and those a start may have brought to their end.
_STATUSES = [*stops.STOPPED, "closed"]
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
    SAME: "stopped the same way",
    OTHER: "stopped on something else",
    PASSED: "passed",
    CANCELED: "was canceled",
    GOING: "still runs",
}
_LACKS = {
    "app": "whether the GitHub App had the access",
    "change": "whether the change it needed was merged",
    "dev": "whether the owner was a Muxxy dev",
    "disk": "how much disk a run had",
    "github": "whether GitHub was connected",
    "key": "whether there was a model key",
    "limit": "whether the check's time limit was raised",
    "model": "what a model made of the failure",
    "systems": "whether the system was down",
    "tier": "the model tier that ran",
    "words": "the issue's words",
}


@dataclass
class Tally:
    """The past starts after stops of one cause."""

    starts: int = 0
    # Those the table would have refused, by how they ended, and what the ones that stopped the same way cost.
    refused: Counter[str] = field(default_factory=Counter)
    cost: Decimal = Decimal(0)
    no_cost: int = 0
    # Those the record does not decide, and the facts it lacks.
    undecided: int = 0
    lacks: Counter[str] = field(default_factory=Counter)
    # What the Task API noted before the start, by whether the step was offered, and how the start ended.
    noted: dict[bool, Counter[str]] = field(default_factory=lambda: {True: Counter(), False: Counter()})

    def add(self, start: Start) -> None:
        self.starts += 1
        if start.was_offered is not None:
            self.noted[start.was_offered][start.ended] += 1
        if start.offered is None:
            self.undecided += 1
            self.lacks.update(start.lacks)
        elif not start.offered:
            self.refused[start.ended] += 1
            if start.ended == SAME:
                self.cost += start.usd or Decimal(0)
                self.no_cost += start.usd is None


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
    causes: dict[str, Tally]
    refused_key: Counter[str]
    out_of_turns: Counter[str]


def read(conn: psycopg.Connection, events: Any, now: datetime | None = None) -> Report:
    """Reads every stopped and closed task. It takes their ids once and then reads _BATCH of them at a time, so a task
    that moves meanwhile hides no other. events: the event client. No transaction is open while events are read, so conn
    must be autocommit."""
    from meta_harness import outside
    from meta_harness.tasks import store

    ids = store.matching_ids(conn, None, _STATUSES, None)
    seen = past.Seen(outside.seen_in(pages.every(events.read, event_type=outside.EVENT)))
    report = Report([], {}, Counter(), Counter())
    for start in range(0, len(ids), _BATCH):
        _add(report, conn, events, store.rows_of(conn, ids[start : start + _BATCH]), seen, now)
    return report


def _add(
    report: Report,
    conn: psycopg.Connection,
    events: Any,
    rows: dict[str, dict[str, Any]],
    seen: past.Seen,
    now: datetime | None,
) -> None:
    """Counts these tasks in the report."""
    stories = stops.history(conn, events.read, rows, also=past.ALSO)
    costs = _costs(conn, list(rows))
    stopped = {task_id: row for task_id, row in rows.items() if row["status"] in stops.STOPPED}
    current = stop_steps.of(stopped.values(), events, now)
    today = facts.today(stopped.values())
    for task_id, row in rows.items():
        story = stories[task_id]
        starts = past.starts(row, story, costs.get(task_id, []), seen)
        for start in starts:
            report.causes.setdefault(start.stop.reads_as or table.UNKNOWN, Tally()).add(start)
        for stop in (each for each in story.stops if each.status != stops.CANCELED):
            reads_as = table.reading(stop, row)
            if failures.from_words(stop.reason).refused_key:
                report.refused_key[reads_as] += 1
            if reads_as in _OUT_OF_TURNS and not stop.pr_url:
                report.out_of_turns[_mostly_done(story, stop)] += 1
        if task_id in current:
            found = current[task_id]
            after = _after(starts, found.stop)
            report.tasks.append(Compared(task_id, row["status"], tuple(today.get(task_id, ())), found, after))


def _costs(conn: psycopg.Connection, task_ids: list[str]) -> dict[str, list[tuple[datetime, Decimal | None]]]:
    found: dict[str, list[tuple[datetime, Decimal | None]]] = {}
    for task_id, at, usd in conn.execute(
        "SELECT task_id, ended_at, spent_usd FROM run_service.run WHERE task_id = ANY(%s) ORDER BY ended_at",
        (task_ids,),
    ):
        found.setdefault(task_id, []).append((at, usd))
    return found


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
    yield "Past starts of stopped tasks, by cause"
    if not report.causes:
        yield "  none"
    for cause, tally in sorted(report.causes.items(), key=lambda each: (-each[1].starts, each[0])):
        yield from _cause_lines(cause, tally)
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
        yield f"  the start since, {task.after.step}, {_ENDED[task.after.ended]}"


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


def _cause_lines(cause: str, tally: Tally) -> Iterator[str]:
    decided = tally.starts - tally.undecided
    yield f"{cause}: {_n(tally.starts)} {_starts(tally.starts)}"
    if decided:
        yield f"  the table refuses {_n(tally.refused.total())} of {_n(decided)}"
    for ended, count in tally.refused.most_common():
        cost = f", which cost {display.money(tally.cost)}" if ended == SAME else ""
        unsaid = f". The cost of {_n(tally.no_cost)} is not known" if ended == SAME and tally.no_cost else ""
        yield f"  refused, and it {_ENDED[ended]}: {_n(count)}{cost}{unsaid}"
    if tally.undecided:
        missing = ", ".join(_LACKS[name] for name, _ in tally.lacks.most_common() if name)
        yield f"  the records do not decide {_n(tally.undecided)}. They lack: {missing}"
    for offered, word in ((True, "offered"), (False, "not offered")):
        for ended, count in tally.noted[offered].most_common():
            yield f"  recorded as {word}, and it {_ENDED[ended]}: {_n(count)}"


def _counted(what: str, counts: dict[str, int]) -> Iterable[str]:
    yield f"{what}: {_n(sum(counts.values()))}"
    for name, count in counts.items():
        yield f"  {name}: {_n(count)}"


def _starts(count: int) -> str:
    return "start" if count == 1 else "starts"


def _n(count: int) -> str:
    return display.number(count, 0)
