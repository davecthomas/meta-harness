"""What Muxxy can find out in a spoken conversation (docs/technical-design.md, "Talk with Muxxy").

The model answers a person only from what these tools return. Each runs as the person in the conversation, under
the request's `Work`, so it returns only what that person may see. A tool is its schema, which the model is
told, and the coroutine that answers a call. A new tool is a new entry in `TOOLS`.

What needs the person comes from the one list that decides it (planner/needs.py), never from a goal's or a
task's own fields.

What the planner makes of each call, for the line that records what Muxxy understood (talk_lines.py), is a
`Took`: the goal or the task the call was about, as the planner found it, and why it was refused or failed. A
tool notes the goal or the task it found with `note`, and the call it answers is the only one that sees it.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import re
import uuid
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from meta_harness import ai, clients, errors, owners, passes, shown
from meta_harness import said as plain_words
from meta_harness import work as works
from meta_harness.outbound import findings as plain_lines
from meta_harness.planner import goal_moves, plan_view, things_more, things_work
from meta_harness.planner import needs as needs_list
from meta_harness.planner import talk_catalog, talk_form, talk_page, things
from meta_harness.planner.goal_search import cosine

log = logging.getLogger("meta_harness.planner.talk")

# The most goals, tasks of a plan, findings and names to choose from that one answer holds: a person hears them.
MOST = 8
# The most things to say that one `suggest` frame offers, and the longest title one of them names.
SUGGESTED, NAMED = 4, 40
# The longest name a tool searches for, as the search itself takes.
NAME_MOST = 200
# Things a person can say, offered as buttons (the console's `suggest` frame).
MORE, SHOW, NEXT, NEEDS, GOALS, THIS_GOAL, THIS_TASK, ITS_PLAN, YES, NO = (
    "Tell me more",
    "Show me",
    "Next",
    "What needs me?",
    "How are my goals doing?",
    "How is this goal doing?",
    "How is this task doing?",
    "What is in its plan?",
    "Yes",
    "No",
)


@dataclass(frozen=True)
class Reads:
    """The planner's own reads, as its pages are served them (service.py): a tool answers from these and builds
    nothing of its own. Each runs as the person in the conversation."""

    # The person's open goals, each as every list shows it.
    goals: Callable[[], list[dict]]
    # One goal as every list shows it.
    goal: Callable[[str], dict]
    # One goal's plan as its page shows it.
    plan: Callable[[str], dict]
    # The goals and tasks a text names, as the command palette's search finds them.
    search: Callable[[str], dict]
    # A page of the person's goals, ended ones too, as the goal list orders, narrows and shows them (goals_page in
    # service.py says what it takes).
    goal_page: Callable[..., dict] | None = None
    # Each run of a task that ended, oldest first, as its page's Attempts tab reads them (task_attempts.recorded).
    attempts: Callable[[str], list[dict]] | None = None
    # One goal's issues as its Work tab shows them (GET /v1/goals/{goal_id}/issues).
    issues: Callable[[str], Awaitable[dict]] | None = None


@dataclass
class Session:
    """What one conversation's tools share: what they read through, and what Muxxy has said so far."""

    # The Task API client and the event client, as the needs list reads them.
    tasks: Any
    events: Any = None
    # The planner's reads of goals and plans. None where only the needs list is read.
    reads: Reads | None = None
    # Where each need Muxxy described stood in the list, by its key: where "next" goes on from once the person
    # has dealt with that need and it has left the list.
    told: dict[str, int] = field(default_factory=dict)
    # Each tool the model called, in order, for the conversation's one log line.
    called: list[str] = field(default_factory=list)
    # The page the person has open. Only the console's `page` frame sets it (talk.py), so it holds whatever a tool
    # speaks of.
    page: talk_page.Open = field(default_factory=talk_page.Open)
    # The person's own time zone, such as "America/Chicago", as the console sent it when the conversation opened.
    # "" until it is sent: a time is then written in the deployment's zone.
    zone: str = ""
    # The goal and the task the conversation is on: the ones a tool last spoke of, or the ones on a page the person
    # opened since. A tool called with no name answers about these, so "it" needs no name.
    goal: str = ""
    task: str = ""
    # What `find` searches, which only a conversation the planner opens has (talk_api.py), and the conversation's id,
    # which holds its own pages in the catalog.
    catalog: talk_catalog.Catalog | None = None
    conversation: str = field(default_factory=lambda: str(uuid.uuid4()))
    # The ids `find` and `page` returned in this conversation: `ask`, `do` and `open` take no other.
    found: set[str] = field(default_factory=set)
    # Which of them `find` returned matched by words only: `do` asks first for one, whatever it says.
    by_words: set[str] = field(default_factory=set)
    # The client of each service a found route is called through, by the name the catalog gives the service. A
    # service with none here is called as `clients` gives it.
    services: dict[str, Any] = field(default_factory=dict)

    def client(self, service: str) -> Any:
        """The client of a service, or None for a name that is no service. The planner's own routes are called
        through its client too, so they meet the row rules and sysadmin checks a console call meets."""
        if service in self.services:
            return self.services[service]
        known = {"planner": clients.planner, "scheduler": clients.scheduler}
        if service in known:
            return known[service]()
        return {"tasks": self.tasks, "events": self.events}.get(service)

    def on(self, goal: str = "", task: str = "") -> None:
        """The conversation is on this goal, this task, or the task and its goal."""
        self.goal, self.task = goal, task


@dataclass(frozen=True)
class Found:
    """A goal or a task a call was about, as the planner found it: its kind, its id and the title on its own row."""

    kind: str
    id: str
    title: str


@dataclass
class Took:
    """What the planner made of one call, for the line that records what Muxxy understood (talk_lines.py). It
    holds nothing the call was given: the goal or the task it was about as the planner found it, for `run` the
    command and which of an amount and words it carried, for `look` the kind of thing as its label, and why it was
    refused or failed, for the person."""

    found: Found | None = None
    command: str = ""
    label: str = ""
    carried: tuple[str, ...] = ()
    refused: str = ""
    failed: str = ""


# The record of the call being answered. A command's call is answered in a task of its own and every other call
# in turn, so what one call notes is never another's.
_taking: contextvars.ContextVar[Took | None] = contextvars.ContextVar("talk_took", default=None)


@contextmanager
def taking(took: Took) -> Iterator[Took]:
    """Inside the block, what the planner makes of the call it answers is noted in `took`."""
    token = _taking.set(took)
    try:
        yield took
    finally:
        _taking.reset(token)


def note(found: Found) -> Found:
    """Notes the goal or the task the call being answered is about, and returns it."""
    took = _taking.get()
    if took is not None and found.id:
        took.found = found
    return found


async def titled(session: Session, kind: str, one: dict[str, Any]) -> Found:
    """The goal or the task a call is about, with the title on its own row: the one the search found, or read as
    the person when the call named it by its id alone, so one they cannot see is not found."""
    if not one.get("title"):
        read = reads(session).goal if kind == "goal" else session.tasks.get
        one = await asyncio.to_thread(read, one["id"])
    title = one.get("title") or plain_words.capped(str(one.get("statement") or ""))
    return Found(kind, str(one["id"]), str(title))


@dataclass(frozen=True)
class Tool:
    # What the model is told of it: its name, when to call it and what it takes (the gateway's `tools`). A function
    # builds it for a tool whose choices come from a table, so a new row of the table needs no change here.
    told: dict[str, Any] | Callable[[], dict[str, Any]]
    # Answers one call with data for the model.
    run: Callable[[Session, dict[str, Any]], Awaitable[dict[str, Any]]]
    # Things the person can say next, from what the call returned.
    say: Callable[[dict[str, Any]], list[str]] = lambda result: [NEEDS]

    @property
    def schema(self) -> dict[str, Any]:
        return self.told() if callable(self.told) else self.told

    @property
    def name(self) -> str:
        return str(self.schema["name"])


def _schema(tool: str, description: str, /, **takes: str) -> dict[str, Any]:
    """A tool as the model is told of it. takes: each input's name and what it is; every input is text."""
    return {
        "name": tool,
        "description": description,
        "input_schema": {
            "type": "object",
            "properties": {key: {"type": "string", "description": what} for key, what in takes.items()},
            "additionalProperties": False,
        },
    }


# The name that always means the goal or the task on the person's open page (meant).
OPEN_PAGE = "open page"
SCHEMA_NO_NAME = (
    "Call it with no name for the one the conversation is on: the one last spoken of, else the one on the person's "
    f"open page. The name `{OPEN_PAGE}` is always the one on the person's open page, and a task's page has its goal "
    "too. The name `most recent` is the newest, finished or not: the goal that started last, or was created last if it "
    "has not started, and the task whose status changed last. `most recent started` is the one that started last, and "
    "`most recent created` the one created last."
)
# What a card adds to an answer about one goal, one plan or one task (things.card).
SCHEMA_CARD = (
    "`when` is {when}. `parts` holds {parts}: for each kind that has any, how many there are and the newest, each with "
    "where it stands and when. `more` in place of a count says there are, or may be, more than it names. A part marked "
    "`unread` could not be read just now, so say that and not that it has none. "
    "`page` is the id of the page that shows it, which `open` takes."
)
# How a call names a goal or a task it is about.
CALLED_GOAL, CALLED_TASK = (
    f"The {kind}'s title, the words the person called it by, or `{OPEN_PAGE}` for the one on their open page."
    for kind in ("goal", "task")
)
NEEDS_SCHEMA = _schema(
    "needs",
    "What needs the person now: how many things, and one of them. Call it with no input for the first. Call it "
    "with `after`, the key of the need you described last, for the one after it. `need` is null when there is "
    "no other.",
    after="The key of the need you described last.",
)
GOALS_SCHEMA = _schema("goals", "The person's open goals: each one's title and where it stands.")
GOAL_SCHEMA = _schema(
    "goal",
    "One goal: where it stands, its tasks by stage, what it has cost and what it needs from the person. "
    + SCHEMA_CARD.format(
        when="when it started, or when it was created if it has not", parts="its newest tasks, finished ones too"
    )
    + f" {SCHEMA_NO_NAME}",
    name=CALLED_GOAL,
)
PLAN_SCHEMA = _schema(
    "plan",
    "One goal's plan: its tasks by title, new ones and picked issues alike, its figures, what it asks now and its "
    "review's open findings. `when` is when its newest version was saved or approved. `page` is the id of the page "
    f"that shows it, which `open` takes. {SCHEMA_NO_NAME}",
    name=CALLED_GOAL,
)
TASK_SCHEMA = _schema(
    "task",
    "One task: where it stands and why, whether it has a pull request, what it has cost and what it needs from the "
    "person. "
    + SCHEMA_CARD.format(
        when="when its status last changed",
        parts="the runs that ended, its pull request, its checks and its reviews",
    )
    + f" {SCHEMA_NO_NAME}",
    name=CALLED_TASK,
)


def _heard(need: dict[str, Any]) -> dict[str, Any]:
    """One need as the model is given it: its key to ask for the next by, the goal it is about, its sentence
    as a page draws it (without an outside system's own error text) and what the person can do about it."""
    return {
        "key": need["key"],
        "goal": need.get("goal") or "",
        "about": need.get("title") or "",
        "says": (need.get("said") or {}).get("text") or need.get("what") or "",
        "can": need.get("asks") or "",
    }


async def _listed(session: Session) -> list[dict]:
    """The needs list now: the one place that says what needs the person (planner/needs.py)."""
    return await asyncio.to_thread(needs_list.gather, session.tasks, session.events)


async def _needs_of(session: Session, goal: str = "", task: str = "") -> list[dict[str, Any]]:
    """What a goal or a task needs from the person, from the needs list and never from its own fields."""
    found = await _listed(session)
    return [_heard(n) for n in found if (task and n.get("task_id") == task) or (goal and n.get("goal_id") == goal)]


async def first_need(session: Session) -> dict[str, Any]:
    """How many things need the person and the first of them, for an answer that ends with what is next. The
    conversation stays on what it was on: only a need Muxxy was asked for moves it (needs)."""
    found = await _listed(session)
    return {"count": len(found), "need": _heard(found[0]) if found else None}


async def needs(session: Session, given: dict[str, Any]) -> dict[str, Any]:
    """How many things need the person, and one of them: the first, or the one after the need `after` names."""
    found = await _listed(session)
    keys = [need["key"] for need in found]
    after = str(given.get("after") or "")
    at = 0
    if after in keys:
        at = keys.index(after) + 1
    elif after in session.told:
        # That need was dealt with and left the list, so the one after it now stands where it stood.
        at = session.told[after]
    if at >= len(found):
        return {"count": len(found), "need": None}
    session.told[keys[at]] = at
    goal_id, task_id = str(found[at].get("goal_id") or ""), str(found[at].get("task_id") or "")
    session.on(goal=goal_id, task=task_id)
    # The need's goal, by the title on the goal's row; a task of no goal by its own.
    if goal_id:
        note(Found("goal", goal_id, str(found[at].get("goal") or "")))
    elif task_id:
        note(Found("task", task_id, str(found[at].get("title") or "")))
    return {"count": len(found), "position": at + 1, "need": _heard(found[at])}


def reads(session: Session) -> Reads:
    """The planner's reads this conversation was given."""
    if session.reads is None:
        raise errors.Fault("This conversation was given no way to read goals.", "Send this message to a sysadmin.")
    return session.reads


async def meant(session: Session, given: dict[str, Any], kind: str) -> tuple[dict | None, dict[str, Any] | None]:
    """The goal or the task a call is about, as the search found it, or what to tell the model in its place.
    With a name: the one whose title is the name, else the only one the name fits, an open one before one that
    has ended; several are offered by title to ask the person which. With no name: the one the conversation is
    on, else the one on the person's open page. OPEN_PAGE always means the one on the open page."""
    name = str(given.get("name") or "").strip()[:NAME_MOST]
    if name.casefold() in RECENT:
        return await _most_recent(session, kind, name.casefold())
    if not name or name.casefold() == OPEN_PAGE:
        on = "" if name else (session.goal if kind == "goal" else session.task)
        on = on or await _on_page(session, kind)
        if on:
            return {"id": on}, None
        label = session.page.label
        where = (
            f"The person's open page is {label}, which shows no {kind}." if label else "No page is known to be open."
        )
        return None, {"found": 0, "tell": f"{where} Ask the person which {kind} they mean."}
    rows = (await asyncio.to_thread(reads(session).search, name)).get(f"{kind}s") or []
    fit, instead = _fitting(name, [(kind, one) for one in rows], kind)
    return (fit[1] if fit else None), instead


# A goal or a task the search found, with which of the two it is.
type Fit = tuple[str, dict[str, Any]]


def _same(name: str, fits: list[Fit]) -> list[Fit]:
    """Those whose whole title is the name."""
    return [fit for fit in fits if str(fit[1].get("title") or "").casefold() == name.casefold()]


def _fitting(name: str, fits: list[Fit], what: str) -> tuple[Fit | None, dict[str, Any] | None]:
    """The one of these a name means (meant), or what to tell the model in its place. what: what they are, in words."""
    fits = _same(name, fits) or fits
    # A canceled goal that shares a title with an open one is not what the person means.
    fits = [fit for fit in fits if not _ended(*fit)] or fits
    if len(fits) == 1:
        return fits[0], None
    if not fits:
        return None, {
            "found": 0,
            "tell": f"No {what} fits that name. For the one on the person's open page, call again with the name "
            f"`{OPEN_PAGE}`. For any other, ask the person to say it another way.",
        }
    return None, {"found": len(fits), "which": [str(one.get("title") or "") for _, one in fits[:SUGGESTED]]}


async def _on_page(session: Session, kind: str) -> str:
    """The id of the goal or the task the person's open page shows, "" for none. A task's page shows the task's goal
    too, which the task's own row names, read as the person."""
    page = session.page
    if kind == "task" or page.goal or not page.task:
        return page.task if kind == "task" else page.goal
    row = await asyncio.to_thread(session.tasks.get, page.task)
    return str(row.get("goal_id") or "")


RECENT = ("most recent started", "most recent created", "most recent")


def _start(one: dict) -> str:
    """When a task started, or "" if it has not: it has once it is past queued. Its work_began_at is set only by a
    send-back, so a first run falls back to the row's other times.

    A task's row does not say when its first run began, so finished tasks go by when each was created. Nor does it say
    whether a canceled one ever ran: one with no pull request and no send-back counts as never started, which is how
    a canceled goal leaves the tasks that were still queued."""
    if shown.stage(one) == shown.QUEUED:
        return ""
    if one.get("status") == "canceled" and not one.get("pr_url") and not one.get("work_began_at"):
        return ""
    # A task that ended last changed as it ended, so when it was created is closer to its start.
    began = one.get("created_at") if _ended("task", one) else one.get("updated_at") or one.get("created_at")
    return str(one.get("work_began_at") or began or "")


async def _most_recent(session: Session, kind: str, which: str) -> tuple[dict | None, dict[str, Any] | None]:
    """The person's newest goal or task, finished or not: the first its kind's row finds (planner/things.py), or the one
    that started or was created last. Another person's row is never in the lists these are read from."""
    if kind == "goal":
        reads(session)
    if which == "most recent":
        found = await things.row(kind).found(session, goal="", task="", which="", most=1)
        pick = {"id": found[0]["id"], "title": found[0]["name"]} if found else None
    elif kind == "goal":
        last = things_work.last_started if which.endswith("started") else things_work.last_created
        pick = await asyncio.to_thread(last, session)
    else:
        rows = await asyncio.to_thread(things_work.task_rows, session)
        at = {one["id"]: _start(one) if which.endswith("started") else str(one.get("created_at") or "") for one in rows}
        pick = max((one for one in rows if at[one["id"]]), key=lambda one: at[one["id"]], default=None)
    if pick is None:
        return None, {"found": 0, "tell": f"No {kind} fits that. Ask the person which {kind} they mean."}
    return pick, None


def _ended(kind: str, one: dict) -> bool:
    """Whether a goal or a task the search found has ended, from its status."""
    if kind == "goal":
        return one.get("status") in goal_moves.ENDED
    return shown.stage(one) in (shown.DONE, shown.STOPPED)


def _standing(goal: dict) -> dict[str, Any]:
    """Where a goal stands, in the words its pages use: its status, and whether it moves or what holds it."""
    stands = goal.get("standing") or {}
    return {
        # A goal with no title goes by its statement, shortened at a sentence's end.
        "title": goal.get("title") or plain_words.capped(str(goal.get("statement") or "")),
        "status": goal.get("status") or "",
        "standing": stands.get("state") or "",
        "why": stands.get("reason") or "",
        # Marked so Muxxy can tell them apart when a sysadmin asks about their goals.
        **({"system_health": True} if owners.for_sysadmin(goal) else {}),
    }


async def _card(
    session: Session, kind: str, one: dict[str, Any], known: dict[str, list[dict[str, Any]]] | None = None
) -> dict[str, Any]:
    """What a page shows beside the answer about this goal, plan or task (things.card), with a page named only when the
    person may open it, so `open` takes each one this names."""
    told = await things.card(session, kind, one, most=MOST, known=known)
    for each in (told, *told["parts"]):
        if "page" in each and not page_of(session, each["page"]):
            del each["page"]
    return told


async def goals(session: Session, given: dict[str, Any]) -> dict[str, Any]:
    """The person's open goals, newest first: how many, and the first few by title with where each stands."""
    found = await asyncio.to_thread(reads(session).goals)
    return {"count": len(found), "goals": [_standing(goal) for goal in found[:MOST]], "more": max(0, len(found) - MOST)}


async def goal(session: Session, given: dict[str, Any]) -> dict[str, Any]:
    """One goal: where it stands, its tasks by stage, what it has cost and what it needs from the person, with the card
    its page shows (things.card)."""
    one, instead = await meant(session, given, "goal")
    if one is None:
        return instead or {}
    row = await asyncio.to_thread(reads(session).goal, one["id"])
    its_tasks, asked = await passes.together(
        things_work.current_tasks(session, row["id"]), _needs_of(session, goal=row["id"])
    )
    session.on(goal=row["id"])
    stands = _standing(row)
    note(Found("goal", str(row["id"]), stands["title"]))
    return {
        **stands,
        "tasks": things_work.by_stage(its_tasks),
        "cost_usd": row.get("cost_usd"),
        "budget_usd": None if row.get("max_usd") is None else str(row["max_usd"]),
        "needs_count": len(asked),
        "needs": asked[:1],
        **await _card(session, "goal", things_work.goal_thing(row), {"task": its_tasks}),
    }


async def plan(session: Session, given: dict[str, Any]) -> dict[str, Any]:
    """One goal's plan: its tasks by title, its figures, what it asks now and its review's open findings, with the card
    its page shows (things.card)."""
    one, instead = await meant(session, given, "goal")
    if one is None:
        return instead or {}
    note(await titled(session, "goal", one))
    served, newest = await passes.together(
        asyncio.to_thread(reads(session).plan, one["id"]),
        passes.part(
            "talk: when a plan last changed",
            lambda: things.row("plan").found(session, goal=one["id"], task="", which="", most=1),
        ),
    )
    session.on(goal=one["id"])
    if not served.get("plan"):
        decision = served.get("decision") or {}
        found = {"plan": None, "says": decision.get("says") or "This goal has no plan."}
        # A goal not at its Plan stage has its stages up to its stop in place of a plan (plan_steps.of).
        return {**found, "steps": decision["steps"]} if decision.get("steps") else found
    glance, decision = served.get("glance") or {}, served.get("decision") or {}
    findings = [f for f in (served.get("review") or {}).get("findings") or [] if f.get("status") == "open"]
    # The tasks the Plan page counts: the new ones, and the issues the plan takes as they are.
    its_tasks = plan_view.tasks_of(served["plan"])
    version = newest[0] if newest else {"goal_id": one["id"], "task_id": ""}
    return {
        "task_count": len(its_tasks),
        "tasks": [str(each.get("title") or "") for each in its_tasks[:MOST]],
        "may_spend_usd": glance.get("may_spend_usd"),
        "budget_usd": glance.get("budget_usd"),
        "open_questions": glance.get("open_questions") or 0,
        "says": decision.get("says") or "",
        "can": [str(button.get("label") or "") for button in decision.get("buttons") or []],
        "open_findings": len(findings),
        "findings": [plain_lines.brief(f, str(f.get("says") or f.get("title") or "")) for f in findings[:MOST]],
        **await _card(session, "plan", version),
    }


def _why(row: dict[str, Any]) -> str:
    """Why a task waits, or what it is at, in the sentence its row serves, in the order its page picks one: why the
    scheduler holds it, what a queued one waits for, the Task Manager's account of it, then its own. "" for none."""
    panel = (row.get("standing") or {}).get("panel") or {}
    served = ((row.get("held") or {}).get("said"), row.get("starts"), panel.get("said"), row.get("said"))
    return next((str(one["text"]) for one in served if isinstance(one, dict) and one.get("text")), "")


async def _cost(session: Session, row: dict[str, Any]) -> str | None:
    """What a task has cost, in dollars: the total its page shows, which its spend route adds up and its row does not
    hold. None when that could not be read, and for a person who may not see it, whose row then names no spend limit
    (owners.hide_spend)."""
    if "max_usd" not in row:
        return None
    path = f"/v1/tasks/{row['id']}/spend"
    spent = await passes.part(
        "talk: what a task cost", lambda: asyncio.to_thread(session.tasks.call, works.current(), "GET", path)
    )
    return ((spent or {}).get("totals") or {}).get("usd")


async def task(session: Session, given: dict[str, Any]) -> dict[str, Any]:
    """One task: where it stands and why, whether it has a pull request, what it has cost and what it needs from the
    person, with the card its page shows (things.card)."""
    one, instead = await meant(session, given, "task")
    if one is None:
        return instead or {}
    row = await asyncio.to_thread(session.tasks.get, one["id"])
    asked, cost, card = await passes.together(
        _needs_of(session, task=row["id"]), _cost(session, row), _card(session, "task", things_work.task_thing(row))
    )
    session.on(goal=str(row.get("goal_id") or ""), task=row["id"])
    note(Found("task", str(row["id"]), str(row.get("title") or "")))
    return {
        "title": row.get("title") or "",
        "stage": shown.stage(row),
        "status": row.get("status") or "",
        "why": _why(row),
        "has_pull_request": bool(row.get("pr_url")),
        "cost_usd": cost,
        "needs_count": len(asked),
        "needs": asked[:1],
        **card,
    }


def _look_schema() -> dict[str, Any]:
    """The `look` tool as the model is told of it, its kinds and their words as the table of kinds holds them now."""
    rows = things.ROWS.values()
    narrowed = "; ".join(f"`{row.name}` takes {', '.join(row.narrows)}" for row in rows if row.narrows)
    schema = _schema(
        "look",
        "The newest things of one kind, finished ones too, each with when it happened. With no kind, what is new: the "
        "last things that happened. Call it for a list, for `what's new`, and for a kind no other tool answers about. "
        "`more` says whether there are others. Issues with no goal named are those of the "
        f"{things_more.GOALS} goals that started last, so say that an older goal may have a newer one. To show a thing, give `open` its `page` as the `id`, with its `task` "
        "when it has one, else its `goal`.",
        kind="The kind of thing, by the words people use for it. Leave it out for what is new. "
        + "; ".join(f"`{row.name}`: {', '.join(row.called)}" for row in rows),
        of="The goal or the task they belong to: its title, the words the person called it by, "
        f"`{OPEN_PAGE}` for the one on their open page, or `most recent` for the newest. Leave it out for all of the "
        "person's own.",
        which=f"One word to narrow the kind by: {narrowed}. Leave it out for all of them.",
    )
    schema["input_schema"]["properties"]["kind"]["enum"] = list(things.ROWS)
    return schema


def _looks_for(kind: str, which: str) -> None:
    """Notes the kind a `look` call is for, by the word its line names it by, and checks that the table of kinds holds
    it and can be narrowed so. The model is told what to use in its place, and the person to ask again."""
    took = _taking.get() or Took()
    row = things.ROWS.get(kind)
    took.label = row.many if row else OTHER_KIND if kind else ""
    try:
        if kind:
            things.row(kind, which)
        elif which:
            raise things.NoSuchKind(f"What is new cannot be narrowed by {which}.", "Leave `which` out, or give a kind.")
    except things.NoSuchKind:
        took.refused = WHY_NO_KIND
        raise


async def _belonging(session: Session, name: str, kind: str) -> tuple[Found | None, dict[str, Any] | None]:
    """The goal or the task that things of a kind belong to, or what to tell the model in its place. The words are
    matched against goals and tasks alike, as `meant` matches one of them: a whole title first. A kind that is no part
    of a task belongs to a goal: words that are no title are looked for in goals first, and a task stands for its
    goal."""
    task_row = things.ROWS.get("task")
    of_task = not kind or (task_row is not None and kind in task_row.parts)
    if name.casefold() == OPEN_PAGE or name.casefold() in RECENT:
        # The narrowest the words can mean: the task, unless the open page shows only a goal.
        only_goal = name.casefold() == OPEN_PAGE and session.page.goal and not session.page.task
        about = "task" if of_task and not only_goal else "goal"
        one, instead = await meant(session, {"name": name}, about)
    else:
        found = await asyncio.to_thread(reads(session).search, name)
        goals_fit, tasks_fit = ([(each, one) for one in found.get(f"{each}s") or []] for each in ("goal", "task"))
        both = [*goals_fit, *tasks_fit]
        fits = both if of_task else goals_fit or tasks_fit
        fit, instead = _fitting(name, _meant_by_title(session, _same(name, both)) or fits, "goal or task")
        about, one = fit or ("", None)
    if one is None:
        return None, instead
    if about == "goal":
        its_goal = note(await titled(session, "goal", one))
        session.on(goal=its_goal.id)
        return its_goal, None
    row = await asyncio.to_thread(session.tasks.get, one["id"])
    goal_id, task_id = str(row.get("goal_id") or ""), str(row["id"])
    session.on(goal=goal_id, task=task_id)
    its_task = note(Found("task", task_id, str(row.get("title") or "")))
    return (its_task if of_task or not goal_id else await titled(session, "goal", {"id": goal_id})), None


def _meant_by_title(session: Session, same: list[Fit]) -> list[Fit]:
    """Which of several with one title may be meant, since asking by title would not tell them apart: the one the
    conversation is on, else the goals, since a goal has what its task of the same title has."""
    on = [fit for each in (session.task, session.goal) for fit in same if each and fit[1]["id"] == each]
    return on[:1] or [fit for fit in same if fit[0] == "goal"] or same


def _with_page(session: Session, kind: str, one: dict[str, Any], held: Found | None) -> dict[str, Any]:
    """One thing with what `open` needs to show it: a page the person may open, and the title of the goal or the task
    that page is about. A thing with no such title holds no page, since `open` would show another's. held: the goal or
    the task whoever asked named, which a finder gives no title of."""
    titles = {held.kind: held.title} if held else {}
    if kind in ("goal", "task"):
        titles[kind] = one.get("name") or ""
    told = {**titles, **{key: value for key, value in one.items() if key != "page"}}
    page = page_of(session, str(one.get("page") or ""))
    if not page or session.catalog is None:
        return told
    entries = session.catalog.entries(session.conversation)
    address = next((str(each.get("address") or "") for each in entries if each.get("id") == page), "")
    return {**told, "page": page} if all(told.get(about) for about in talk_page.holes(address)) else told


async def look(session: Session, given: dict[str, Any]) -> dict[str, Any]:
    """The newest things of a kind, or what is new with no kind, finished ones too: the first few with when each
    happened and its page, and whether there are more. `of` holds them to one goal or one task."""
    kind, of, which = (str(given.get(key) or "").strip()[:NAME_MOST] for key in ("kind", "of", "which"))
    _looks_for(kind, which)
    held, instead = await _belonging(session, of, kind) if of else (None, None)
    if instead is not None:
        return instead
    ids = {held.kind: held.id} if held else {}
    if kind:
        told = await things.look(session, kind, **ids, which=which, most=MOST)
    else:
        told = await things.new(session, **ids, most=MOST)
    return {**told, "things": [_with_page(session, kind, one, held) for one in told["things"]]}


FIND_SCHEMA = _schema(
    "find",
    "Finds what Muxxy can answer, change or show for a request no other tool answers. Give `what` in the person's "
    "words, without names. It returns the best matches, each with its id, its kind, what it says, what it takes and "
    "whether it runs at once. `found` is 0 when nothing fits. A match marked `only_sysadmin` is not the person's to use.",
    what="What the person wants, in their own words, such as `pause this goal`.",
)
ASK_SCHEMA: dict[str, Any] = {
    "name": "ask",
    "description": (
        "Answers a question `find` or `page` returned, whose kind is `question`. Give its `id`, and the goal's or "
        "the task's title when it is about one, and each input by its name in `takes`. It never changes anything. A "
        "long answer comes back cut."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "The id returned for the question."},
            "goal": {"type": "string", "description": CALLED_GOAL},
            "task": {"type": "string", "description": CALLED_TASK},
        },
        "required": ["id"],
        "additionalProperties": True,
    },
}
DO_SCHEMA: dict[str, Any] = {
    "name": "do",
    "description": (
        "Makes a change `find` or `page` returned, whose kind is `change`. Call it only for something the person "
        "asked for, once for each thing they say. Give its `id`, and the goal's or the task's title when it is about "
        "one, and each input by its name in `takes`. A change that does not run at once comes back as a question "
        "with its own `id`. Ask the person, then call `do` again with only that `id` once they say yes."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "The id returned for the change, or the question's id."},
            "goal": {"type": "string", "description": CALLED_GOAL},
            "task": {"type": "string", "description": CALLED_TASK},
        },
        "required": ["id"],
        "additionalProperties": True,
    },
}
# A word a request and a phrase share too often to say what they are about.
COMMON = frozenset(
    (
        "a",
        "an",
        "the",
        "this",
        "that",
        "these",
        "those",
        "my",
        "our",
        "your",
        "me",
        "i",
        "we",
        "you",
        "it",
        "its",
        "to",
        "of",
        "for",
        "on",
        "in",
        "at",
        "by",
        "with",
        "and",
        "or",
        "please",
        "can",
        "could",
        "would",
        "will",
        "do",
        "does",
        "is",
        "are",
        "be",
        "show",
        "tell",
        "give",
        "let",
        "get",
        "want",
        "need",
        "now",
    )
)
# A phrase matched by words needs at least this share of the request's words.
WORD_SHARE = 0.5
Scored = list[tuple[float, dict[str, Any]]]


def _words(text: str) -> set[str]:
    """The less common words of a text, in lower case."""
    return {word for word in re.findall(r"[a-z0-9]+", text.casefold()) if word not in COMMON}


def _by_words(what: str, entries: list[dict[str, Any]]) -> Scored:
    """Each entry scored by the share of the request's words that its best phrase holds."""
    asked = _words(what)
    if not asked:
        return []
    return [
        (max((len(asked & _words(text)) / len(asked) for text in talk_catalog.phrases_of(one)), default=0.0), one)
        for one in entries
    ]


def closeness(vector: list[float], phrases: list[list[float]]) -> float:
    """An entry's score for a request: the cosine of the request and the entry's closest phrase, 0.0 with none."""
    return max((cosine(vector, each) for each in phrases), default=0.0)


async def _by_meaning(session: Session, chosen: str, what: str, entries: list[dict[str, Any]]) -> Scored:
    """Each entry scored by the closeness of its best phrase to the request, both as vectors."""
    catalog = session.catalog
    assert catalog is not None
    await catalog.embed(chosen, session.conversation)
    [mine] = await ai.embed(works.current(), talk_catalog.JOB, chosen, [what])
    scored: Scored = []
    for one in entries:
        held = [v for t in talk_catalog.phrases_of(one) if (v := catalog.vector(chosen, t)) is not None]
        scored.append((closeness(mine, held), one))
    return scored


def _kind(entry: dict[str, Any]) -> str:
    if entry.get("kind") == "page":
        return "page"
    return "question" if entry.get("question") or not entry.get("changes") else "change"


def _may_use(entry: dict[str, Any], admin: bool) -> bool:
    """Whether the person may use an entry: a sysadmin's is a sysadmin's alone, and a page opens only for who may read
    it. admin: whether the person is a sysadmin."""
    return (admin or not entry.get("admin")) and (_kind(entry) != "page" or bool(entry.get("may_open", True)))


def _answer_of(entry: dict[str, Any], by_words: bool = False) -> dict[str, Any]:
    """One entry as the model is given it: its id, kind, words, inputs and whether it runs at once."""
    return {
        "id": entry["id"],
        "kind": _kind(entry),
        "says": entry.get("says") or "",
        "takes": entry.get("takes") or {},
        "at_once": bool(entry.get("at_once")),
        **({"by_words": True} if by_words else {}),
    }


def _returns(session: Session, answers: list[dict[str, Any]], by_words: bool = False) -> None:
    """Notes the entries the model is given, so `ask`, `do` and `open` take their ids from now on."""
    for answer in answers:
        if "id" in answer:
            session.found.add(str(answer["id"]))
            (session.by_words.add if by_words else session.by_words.discard)(str(answer["id"]))


def page_of(session: Session, page: str) -> str:
    """The id of a console page an answer may name: the page's own id when the console listed it for this
    conversation and the person may open it, else "". The id is noted, so `open` takes it."""
    if not page or session.catalog is None:
        return ""
    admin = works.current().is_admin
    for one in session.catalog.entries(session.conversation):
        if one.get("id") == page and _kind(one) == "page" and _may_use(one, admin):
            _returns(session, [{"id": page}])
            return page
    return ""


async def find(session: Session, given: dict[str, Any]) -> dict[str, Any]:
    """The entries that fit what the person said: the `most` best above the cutoff, held to what they may use. A
    sysadmin's entry that fits better than any they may use comes back with its words and no id. With no usable
    embedding the request is matched by its words, and each match says so."""
    what = str(given.get("what") or "").strip()[:NAME_MOST]
    if session.catalog is None or not what:
        return {"found": 0}
    entries = session.catalog.entries(session.conversation)
    chosen, by_words = talk_catalog.model(), False
    scored: Scored | None = None
    if chosen:
        try:
            scored = await _by_meaning(session, chosen, what, entries)
        except errors.MuxxyError as err:
            log.warning(
                "talk: find matched by words, as embedding failed: %s: %s",
                type(err).__name__,
                err,
                extra={"problem": "outside"},
            )
    if scored is None:
        scored, by_words = _by_words(what, entries), True
    settings = talk_catalog.settings()
    need = WORD_SHARE if by_words else settings.cutoff
    admin = works.current().is_admin
    # Pages the person may not open are left out, with no answer that says so.
    mine = [(score, one) for score, one in scored if _may_use(one, admin)]
    best = max((score for score, _ in mine), default=-1.0)
    matches = [(score, _answer_of(one, by_words)) for score, one in mine if score >= need]
    if not admin:
        barred = [(score, one) for score, one in scored if one.get("admin") and _kind(one) != "page" and score >= need]
        top = max(barred, key=lambda each: each[0], default=None)
        if top is not None and top[0] > best:
            matches.append((top[0], {"says": top[1].get("says") or "", "only_sysadmin": True}))
    matches.sort(key=lambda each: each[0], reverse=True)
    kept = [answer for _, answer in matches[: settings.most]]
    _returns(session, kept, by_words)
    return {"found": len(kept), "matches": kept} if kept else {"found": 0}


PAGE_SCHEMA = _schema(
    "page",
    "What the person has open in the console now: the page, the goal or the task it shows, where that stands, and what "
    "Muxxy can answer or do there. Call it for `this page`, `here`, `what am I looking at` or `what can I do here`. "
    "Each entry under `offers` has an id: `ask` takes the questions, `do` the changes and `open` the pages, each about "
    "the goal or the task on the page. `more` counts the entries left out, which `find` finds.",
)
# The tool that takes each kind of entry, in the order a `page` answer keeps them.
TAKEN_BY = {"question": "ask", "page": "open", "change": "do"}
# The most entries a `page` answer holds. A goal's page has more. The changes come last, the ones that run at once
# first among them, such as Pause, and the rest are cut.
OFFERED_MOST = 40


def _given_by_page(wants: Any, kind: str) -> bool:
    """Whether an input an entry takes is the goal or the task (kind) that the page shows."""
    return isinstance(wants, dict) and wants.get("kind") == kind


def _offers(session: Session, kind: str) -> dict[str, Any]:
    """What the person can ask, open and do about the goal or the task (kind) on their page: each entry they may use
    that takes one, under the tool that takes the entry, and how many were left out."""
    entries = session.catalog.entries(session.conversation) if session.catalog is not None else []
    admin, order = works.current().is_admin, list(TAKEN_BY)
    fits = [
        one
        for one in entries
        if _may_use(one, admin) and any(_given_by_page(wants, kind) for wants in (one.get("takes") or {}).values())
    ]
    fits.sort(key=lambda one: (order.index(_kind(one)), not one.get("at_once")))
    kept = [_answer_of(one) for one in fits[:OFFERED_MOST]]
    _returns(session, kept)
    offers: dict[str, Any] = {tool: [] for tool in TAKEN_BY.values()}
    for one in kept:
        # Its group says its kind, and the page is the goal or the task it takes.
        one["takes"] = {key: wants for key, wants in one["takes"].items() if not _given_by_page(wants, kind)}
        offers[TAKEN_BY[one.pop("kind")]].append({key: value for key, value in one.items() if value})
    return {**offers, "more": len(fits) - len(kept)}


async def page(session: Session, given: dict[str, Any]) -> dict[str, Any]:
    """The page the person has open: its name and what it shows, the goal or the task on it as their own tools answer
    about one, and what the person can ask, open and do there."""
    here = session.page
    if not (here.label or here.goal or here.task):
        return {"tell": "No page is known to be open. Ask the person which goal or task they mean."}
    told = {"page": here.label, "shows": here.says}
    if not (here.goal or here.task):
        return told
    kind, about = ("task", task) if here.task else ("goal", goal)
    return {**told, kind: await about(session, {"name": OPEN_PAGE}), "offers": _offers(session, kind)}


def _after_find(result: dict[str, Any]) -> list[str]:
    """With several matches, their sentences, shortened, for the person to say."""
    matches = result.get("matches") or []
    if len(matches) < 2:
        return [NEEDS]
    return [plain_words.capped(str(each.get("says") or ""), NAMED) for each in matches if each.get("says")]


def _after_page(result: dict[str, Any]) -> list[str]:
    """What the goal or the task on the page needs, then what fits the page."""
    return [*_can(result.get("task") or result.get("goal") or {}), *([ITS_PLAN] if "goal" in result else []), NEEDS]


def on_page(page: talk_page.Open) -> list[str]:
    """What a person can say about the page they have open, before they have said anything."""
    if page.task:
        return [THIS_TASK, NEEDS]
    return [THIS_GOAL, ITS_PLAN, NEEDS] if page.goal else [NEEDS, GOALS]


def _after_needs(result: dict[str, Any]) -> list[str]:
    return [MORE, NEXT] if result.get("need") else [GOALS]


def _after_goals(result: dict[str, Any]) -> list[str]:
    """One goal to ask about by name, for each of the first few whose title is short enough to say."""
    return [*_tell_about([str(g.get("title") or "") for g in result.get("goals") or []]), NEEDS]


def _tell_about(titles: list[str]) -> list[str]:
    """What to say to hear about each of the first few titles short enough to say, each once."""
    return [f"Tell me about {title}" for title in dict.fromkeys(titles) if 0 < len(title) <= NAMED][: SUGGESTED - 1]


def _after_look(result: dict[str, Any]) -> list[str]:
    """Show me, when the newest thing has a page, then the tasks and goals the first few things name."""
    found = result.get("things") or []
    shows = [SHOW] if found and found[0].get("page") else []
    about = _tell_about([str(one.get("task") or one.get("goal") or "") for one in found])
    return [*shows, *about[: SUGGESTED - 1 - len(shows)], NEEDS]


TOOLS: tuple[Tool, ...] = (
    Tool(NEEDS_SCHEMA, needs, _after_needs),
    Tool(GOALS_SCHEMA, goals, _after_goals),
    Tool(GOAL_SCHEMA, goal, lambda result: [ITS_PLAN, NEEDS]),
    Tool(PLAN_SCHEMA, plan, lambda result: [NEEDS, GOALS]),
    Tool(TASK_SCHEMA, task),
    Tool(_look_schema, look, _after_look),
    Tool(PAGE_SCHEMA, page, _after_page),
    Tool(FIND_SCHEMA, find, _after_find),
)
BY_NAME = {tool.name: tool for tool in TOOLS}
# Said to the model when a tool failed in a way that has no words of its own.
NOT_NOW = "That could not be read. Tell the person so, and that they can ask again."
# Why a call was refused or failed, as the person reads it in what Muxxy understood (talk_lines.py).
WHY_NO_TOOL = "Muxxy asked for a tool it does not have. Ask your question again."
WHY_NOT_READ = "Muxxy could not read it. Ask again."
WHY_NO_KIND = "Muxxy looked for something it does not have. Ask your question again."
# What the line of a `look` call is about when the model named a kind there is none of.
OTHER_KIND = "your goals and tasks"


def schemas() -> list[dict[str, Any]]:
    """Every tool as the model is told of it."""
    return [*(tool.schema for tool in TOOLS), ASK_SCHEMA, DO_SCHEMA]


def _can(result: dict[str, Any]) -> list[str]:
    """What an answer says the person can do, as its buttons are labeled: a plan's, or the one need's."""
    need = result.get("need") or next(iter(result.get("needs") or []), None) or {}
    can = result.get("can")
    return [str(label) for label in (can if isinstance(can, list) else [need.get("can")]) if label]


def said_next(session: Session, name: str, result: dict[str, Any], failed: bool) -> list[str]:
    """Up to four things the person can say after a tool's answer, for the console to offer. After an answer
    that asks which goal or task was meant: their titles. After a command's question: yes and no. After one with a
    form: what the form takes next. After one that failed: what always works. What the answer says the person can do comes first, since `do` is always offered and saying it does it. An answer of no tool here that ends with the next need, as a command's does, is followed as
    the needs are."""
    if failed and not result.get("form"):
        return [NEEDS]
    if result.get("which"):
        return [str(title) for title in result["which"]][:SUGGESTED]
    if result.get("ask"):
        return [YES, NO]
    if result.get("form"):
        return talk_form.say(result["form"])[:SUGGESTED]
    if name in BY_NAME:
        said = BY_NAME[name].say(result)
    else:
        said = _after_needs(result) if "need" in result else [NEEDS]
    offered: list[str] = [*_can(result), *said]
    # Each thing to say once, in order.
    return [words for at, words in enumerate(offered) if words not in offered[:at]][:SUGGESTED]


async def answer(session: Session, name: str, given: Any, took: Took | None = None) -> tuple[dict[str, Any], bool]:
    """A tool call's result and whether it is an error, as the gateway's `tool_result` takes them. A tool that
    does not exist and one that failed are answered as errors and never raised: the gateway ends a conversation
    whose call goes unanswered. took: where to note what the planner made of the call."""
    session.called.append(name)
    took = Took() if took is None else took
    tool = BY_NAME.get(name)
    if tool is None:
        took.refused = WHY_NO_TOOL
        return {"error": f"There is no tool named {name}."}, True
    taken = given if isinstance(given, dict) else {}
    with taking(took):
        try:
            return await passes.run(f"talk: the {name} tool", lambda: tool.run(session, taken)), False
        except errors.MuxxyError as err:
            # passes.run logged it. The model is told as an API's caller is, with the internals taken out.
            took.failed = plain_words.scrub_detail(str(err))
            return {"error": took.failed}, True
        except Exception:  # noqa: BLE001 - recorded and logged by passes.run; the conversation goes on
            took.failed = WHY_NOT_READ
            return {"error": NOT_NOW}, True
