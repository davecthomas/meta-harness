"""The kinds of thing a goal's page and a task's page show, and how each is found and said
(docs/technical-design.md, "Talk with Muxxy").

`ROWS` holds one row for each kind: the words people use for it, how its things are found newest first, what a
person may narrow it by, the kinds that belong to one, and the page that shows one. `look` gives the newest things
of a kind as Muxxy says them, finished or not, and `new` what happened last, of any kind. `card` gives what the page of
a goal, a plan or a task shows beside what its own tool answers with.

Both read through the clients a conversation holds, as the person asking, so the row rules and
`owners.event_clause` decide what they get. A finder lives in a module of finders (things_work.py, things_more.py)
and imports nothing from here, so a new kind is a new finder and one row below. A kind with no list route is found by
its events, through `things_events.newest`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from meta_harness import display, errors, passes, shown
from meta_harness.planner import goal_types, overview_activity, things_events, things_more, things_work

# One thing as a finder gives it. It holds:
#   `id`       what tells it from the others of its kind;
#   `name`     what it is called, with the task or the goal it belongs to when its own name does not say;
#   `says`     where it stands, in one sentence of said.py;
#   `at`       the time that counts, as the service wrote it;
#   `goal_id`, `task_id`  the goal and the task it belongs to, "" for none;
#   `goal`, `task`        their titles, "" when the read did not give them.
# A finder may add keys of its own, which `look` leaves out.
Thing = dict[str, Any]


class Source(Protocol):
    """What a finder reads through: the clients and reads of a conversation (talk_tools.Session)."""

    # The Task API client and the event client.
    tasks: Any
    events: Any
    # The planner's own reads of goals and plans (talk_tools.Reads).
    reads: Any
    # The person's own time zone, "" for the deployment's.
    zone: str


class Finder(Protocol):
    """Finds the newest things of one kind, newest first, finished or not, and no more than `most`.

    goal, task: the id of the goal or the task they must belong to, "" for any. which: one of the row's `narrows`
    words, "" for all. One that stops before the end of what it searches gives its things as
    things_events.StoppedEarly."""

    def __call__(self, source: Source, *, goal: str, task: str, which: str, most: int) -> Awaitable[list[Thing]]: ...


@dataclass(frozen=True)
class Row:
    """One kind of thing."""

    # The kind's one word, which a tool takes.
    name: str
    # The words people use for it. The first is how a line of Muxxy speech-to-speech history names it.
    called: tuple[str, ...]
    # Where its things are read.
    found: Finder
    # The words a person may narrow the kind by, each a value of one of its fields.
    narrows: tuple[str, ...] = ()
    # The kinds that belong to one, in the order a card gives them.
    parts: tuple[str, ...] = ()
    # The console page that shows one, by the id the console gives the page (console/src/features/speech/pages.ts),
    # such as `task.checks`. "" for none.
    page: str = ""

    @property
    def many(self) -> str:
        """Several of the kind, in the first words people use for it, such as `tasks`, `checks` or `reviews of a pull
        request`."""
        word, of, whose = self.called[0].partition(" of ")
        return f"{word if word.endswith('s') else f'{word}s'}{of}{whose}"


# Every kind, by its name. A row is added here and its finder written beside its kind's reads.
ROWS: dict[str, Row] = {
    of.name: of
    for of in (
        # The work (things_work.py).
        Row(
            "goal",
            ("goal",),
            things_work.goals,
            narrows=(things_work.OPEN, things_work.ENDED, *(each.name for each in goal_types.TYPES)),
            parts=("task",),
            page="page:/goals/:goal",
        ),
        Row("plan", ("plan",), things_work.plans, page="goal.plan"),
        Row(
            "task",
            ("task",),
            things_work.tasks,
            narrows=shown.STAGES,
            parts=("run", "pull_request", "checks", "review"),
            page="page:/tasks/:task",
        ),
        Row("run", ("run", "attempt"), things_work.runs, page="task.attempts"),
        Row(
            "pull_request",
            ("pull request", "PR"),
            things_work.pull_requests,
            narrows=tuple(things_work.PULL_STATES.values()),
            page="task.changes",
        ),
        Row("checks", ("checks", "CI", "the build"), things_work.checks, page="task.checks"),
        Row("review", ("review of a pull request",), things_work.reviews, page="task.reviews"),
    )
}


class NoSuchKind(errors.YoursToFix):
    """A kind, or a word to narrow one by, that the table does not hold."""


def row(kind: str, which: str = "") -> Row:
    """The row of a kind, checked against what it may be narrowed by."""
    found = ROWS.get(kind)
    if found is None:
        raise NoSuchKind(f"There is no kind of thing named {kind}.", f"Use one of: {', '.join(ROWS)}.")
    if which and which not in found.narrows:
        remedy = f"Use one of: {', '.join(found.narrows)}." if found.narrows else "Leave `which` out."
        raise NoSuchKind(f"The kind `{kind}` cannot be narrowed by `{which}`.", remedy)
    return found


def heard(of: Row, one: Thing, zone: str = "") -> dict[str, Any]:
    """One thing as Muxxy is given it: what it is called, where it stands, when, and the page that shows it with the
    goal and the task that page is about."""
    told = {"name": one.get("name") or "", "says": one.get("says") or ""}
    if one.get("at"):
        told["when"] = display.day_time(one["at"], zone=zone or None)
    for key in ("goal", "task"):
        if one.get(key):
            told[key] = one[key]
    return {**told, "page": of.page} if of.page else told


def _more(found: list[Thing], most: int) -> bool:
    """Whether there are, or may be, more things than the `most` an answer names."""
    return len(found) > most or isinstance(found, things_events.StoppedEarly)


async def look(
    source: Source, kind: str, *, goal: str = "", task: str = "", which: str = "", most: int
) -> dict[str, Any]:
    """The newest things of a kind, newest first and finished or not: up to `most` as Muxxy says them, and whether
    there are, or may be, more. goal, task: the id of the goal or the task they belong to."""
    of = row(kind, which)
    found = await of.found(source, goal=goal, task=task, which=which, most=most + 1)
    return {
        "kind": kind,
        "things": [heard(of, one, source.zone) for one in found[:most]],
        "more": _more(found, most),
    }


# The kind of thing each link of an Activity line names (overview_activity._item).
LINKED = {"goal": "goal", "task": "task", "issue": "issue", "pr": "pull_request"}


def happened(item: dict[str, Any], zone: str = "") -> dict[str, Any]:
    """One item of the Overview's Activity as Muxxy is given it: its line as plain text, when it happened, the goal and
    the task it names, and the page that shows the thing it is about, which its line names first."""
    line = item["line"]
    links = [part for part in (*line, *(item.get("context") or ())) if not isinstance(part, str)]
    about = links[0]["kind"] if links else ""
    told = {
        "says": "".join(part if isinstance(part, str) else part["label"] for part in line),
        "when": display.day_time(item["at"], zone=zone or None),
    }
    # An approved plan links each of its tasks, so a line about a goal names no task.
    for kind in ("goal",) if about == "goal" else ("goal", "task"):
        if label := next((link["label"] for link in links if link["kind"] == kind), ""):
            told[kind] = label
    of = ROWS.get(LINKED.get(about, ""))
    return {**told, "page": of.page} if of and of.page else told


async def new(source: Source, *, goal: str = "", task: str = "", most: int) -> dict[str, Any]:
    """What happened last, however long ago: up to `most` items of the Overview's Activity as Muxxy says them, and
    whether there are more. goal, task: the id of the goal or the task they must be about, "" for any."""
    found = await asyncio.to_thread(overview_activity.latest, source.events, most, goal_id=goal, task_id=task)
    return {"things": [happened(item, source.zone) for item in found["items"]], "more": found["more"]}


async def _part(
    source: Source, kind: str, held: dict[str, str], found: list[Thing] | None, most: int
) -> dict[str, Any]:
    """The things of one kind that belong to what a card is about: how many there are, when the read says, and the
    newest by name with where each stands. found: every one of them, when whoever asked has read them already."""
    of, whole = row(kind), found is not None
    if found is None:
        found = await of.found(source, **held, which="", most=most + 1)
    # A read that came back full, or that stopped early, says only that there are more.
    counted = {"count": len(found)} if whole or not _more(found, most) else {"more": True}
    told = (heard(of, one, source.zone) for one in found[:most])
    newest = [{key: value for key, value in one.items() if key != "page"} for one in told]
    return {"kind": kind, **counted, "newest": newest, "page": of.page}


async def card(
    source: Source, kind: str, one: Thing, *, most: int, known: Mapping[str, list[Thing]] | None = None
) -> dict[str, Any]:
    """What a page shows beside the answer about one goal, one plan or one task:
      `when`   the time that counts for it, in the person's time zone;
      `parts`  for each kind that belongs to it and has any: the kind, how many, and up to `most` of the newest with
               where each stands. One that could not be read says so, since the rest of the answer stands;
      `page`   the page that shows it, by its id, as each part has its own.

    one: the thing, as its kind's finder gives it. known: every thing of a part, newest first, for one whoever asked has
    read already. A part with none is left out and gives no count, since a reader who may not see a goal's spend is
    given none of its runs (owners.spend_events)."""
    of, held = (
        row(kind),
        {"goal": "", "task": one["task_id"]} if one["task_id"] else {"goal": one["goal_id"], "task": ""},
    )
    parts = await passes.together(
        *(
            passes.part(
                f"talk: the {each} part of a card",
                lambda each=each: _part(source, each, held, (known or {}).get(each), most),
            )
            for each in of.parts
        )
    )
    when = {"when": display.day_time(one["at"], zone=source.zone or None)} if one.get("at") else {}
    told = [
        {"kind": each, "unread": True} if part is None else part for each, part in zip(of.parts, parts, strict=True)
    ]
    # A part that names nothing stays when that is not to say there is none: it could not be read, or there may be more.
    shows = [part for part in told if part.get("unread") or part.get("more") or part["newest"]]
    return {**when, "parts": shows, "page": of.page}


# The kinds read from a goal's own rows and events (things_more.py).
ROWS |= {
    of.name: of
    for of in (
        Row("issue", ("issue", "ticket"), things_more.issues, page="goal.work"),
        Row("plan_review", ("plan review",), things_more.plan_reviews, page="goal.plan"),
        Row("document_review", ("document review",), things_more.document_reviews, page="goal.overview"),
        Row("update", ("update", "progress report"), things_more.goal_updates, page="goal.overview"),
        Row("deploy", ("deploy", "release", "what went live"), things_more.deploys, page="page:/repos"),
    )
}
