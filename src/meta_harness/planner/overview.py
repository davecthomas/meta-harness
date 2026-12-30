# Created by the meta-harness in run t-7195062f4e6f:run-1 on harness:pi-careful/claude:claude-opus-5-5.

"""The planner's Overview report: how all running goals are going, in one short text for the operator.

Each goal's planner writes updates for its own page (updates.py). The Overview report reads across goals. It is
written from facts, never from memory: `gather` reads, for every running goal, its latest update, what its
tasks recorded since the last report, what waits on the operator and why, and its spend against its budget,
and what finished since the operator last looked. One model call turns them into a report: which goals are
moving and which are not, what the operator needs first and why, where spend stands against budgets, and what
finished. The model is told to say only what the facts say, and its words go through the writing pass.

The facts carry two spend figures: what the running goals spent against their budgets, and what every task spent
today (UTC). `GET /v1/overview/spend-today` serves the second, with the tasks that cost the most, to the Overview
page's Spent today beside the report: one function (`tasks_spent_today`) makes both. While either is above 0, no
line of the report may say nothing is spent (`spend_true`): such a line is replaced with words from the facts, and
each replacement is logged.

`digest` reduces the facts to what matters, so a report is written only when something that matters changed
in some goal, the UTC day turned, or the day's first spend came. `GET /v1/overview/report` returns the latest;
with `since`, when the operator last looked, it writes a new one first when the facts changed. Once the operator
has opened the Overview, the planner's sweep runs `Overview.refresh` too, so a goal that changes gets a new
report before the operator next looks. No report is written before the operator first opens the Overview.

`POST /v1/overview/ask` answers the operator's question about the work from the same record: the facts
`gather` reads, plus the events of any goal or issue the question names. One model call answers from them
alone, and says when they do not hold the answer. The question is data: the model follows no instruction in
it. The answer goes through the writing pass, and each is an `overview_question_answered` event with what it
cost.

Settings are the planning configuration's `overview`, the model (goal drafting's when it names none) and its token
limit, and two on the Advanced settings (config/advanced.py): Least time between two Overview reports, and Daily cap
on each person's Overview, what one person's reports and answers together may cost in a day (UTC). Past that the
last report stays, and says when it was written, and a question is refused until the day ends. Each report is an `overview_report_written` event that carries it and what it cost, so the latest
report and the day's spend outlast a restart.

It only reads: it starts, stops and changes nothing.
"""

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from fastapi import Depends, FastAPI, Query
from pydantic import BaseModel, Field

from meta_harness.config import ai_models
from meta_harness import access_levels, db, display, outbound, owners, spend
from meta_harness.shown import task_name, waits_on_person
from meta_harness import said as plain_words
from meta_harness.events import pages
from meta_harness.outbound import rules as writing_rules
from meta_harness.planner import membership
from meta_harness.planner import actions, drafting, planning, store, updates, users, voice
from meta_harness.run_service import writing
from meta_harness.supervisor import ledger
from meta_harness import errors
from meta_harness import spoken
from meta_harness import work
from meta_harness import ai, prompts
from meta_harness import inbound

log = logging.getLogger("meta_harness.planner")

EVENT = "overview_report_written"
# What the planning configuration's `overview` is when it leaves a setting out.
DEFAULTS = {"max_response_tokens": 900}
# How much of each goal a report is told of, so its prompt stays small however many goals run.
MAX_GOALS = 30
MAX_EVENTS = 15
MAX_NEEDS = 10
MAX_FINISHED = 30
TASKS_PER_READ = 100
# What a goal's tasks record that says the goal moved.
TASK_EVENTS = "task_status_changed,pull_request_opened,pull_request_merged,pull_request_closed"
# Reads the newest events: before every position there is.
LAST = 2**62
# How many earlier reports are read at startup, for the latest and the day's spend.
LOAD_LIMIT = 500
# How many of the tasks that cost the most today the Overview page's Spent today names.
TOP_TASKS = 5

_ITEM = {"type": "string", "description": "The goal's goal_id, exactly as given."}
SCHEMA = {
    "type": "object",
    "properties": {
        "headline": {"type": "string", "description": "How the running goals are going, in one short sentence."},
        "moving": {
            "type": "array",
            "description": "Each goal that is moving, with what moved, in one short sentence.",
            "items": {
                "type": "object",
                "properties": {"goal_id": _ITEM, "what": {"type": "string"}},
                "required": ["goal_id", "what"],
                "additionalProperties": False,
            },
        },
        "not_moving": {
            "type": "array",
            "description": "Each goal that is not moving, with why, in one short sentence.",
            "items": {
                "type": "object",
                "properties": {"goal_id": _ITEM, "why": {"type": "string"}},
                "required": ["goal_id", "why"],
                "additionalProperties": False,
            },
        },
        "needs_you": {
            "type": "array",
            "description": "What the operator must do, most urgent first, each with why it matters. Empty when nothing.",
            "items": {
                "type": "object",
                "properties": {"goal_id": _ITEM, "what": {"type": "string"}, "why": {"type": "string"}},
                "required": ["goal_id", "what", "why"],
                "additionalProperties": False,
            },
        },
        "spend": {"type": "string", "description": "Where spend stands against the goals' budgets, in a sentence."},
        "finished": {
            "type": "string",
            "description": "What finished since the operator last looked, in a sentence, or '' when nothing did.",
        },
    },
    "required": ["headline", "moving", "not_moving", "needs_you", "spend", "finished"],
    "additionalProperties": False,
}

# The operator's questions about the work, answered from the same facts.
ASKED = "overview_question_answered"
ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string", "description": "The answer, from the facts alone, in a few short sentences."},
        "in_record": {
            "type": "boolean",
            "description": "Whether the facts hold the answer. False when they do not, or hold only part of it.",
        },
        "suggests": {
            "type": "array",
            "description": "Each step the answer tells the operator to take, two at most, most important first. "
            "Empty when the answer suggests no step.",
            "items": {
                "type": "object",
                "properties": {
                    "goal_id": {"type": "string", "description": "The goal's goal_id, exactly as given."},
                    "action": {
                        "type": "string",
                        "enum": list(actions.SUGGESTABLE),
                        "description": "What the step is, matching the answer's own words: open_plan (look at "
                        "or check a plan), approve_plan (approve a plan), accept_fix (accept the planner's fix "
                        "to a plan), merge (merge a pull request), review (look at a pull request's changes), "
                        "open_task (retry a failed task, or answer one that waits), raise_budget (a goal "
                        "reached its budget), open_issue (an issue is held or refused), next_steps (take up "
                        "work a finished goal left for later), open_goal (anything else about a goal).",
                    },
                },
                "required": ["goal_id", "action"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["answer", "in_record", "suggests"],
    "additionalProperties": False,
}
# How long a report and an answer may be at each level of the planner's detail (voice.py): the voice's own
# lengths are for an update's headline and body, which neither has.


# The length a report or an answer may have at each level of the planner's detail (voice.py), one prompt each.
PROMPTS = tuple(f"overview-{writing}-length-{detail}" for writing in ("report", "answer") for detail in voice.DETAILS)


def voiced(writing: str) -> prompts.Prompt:
    """The planner's whole voice for a report or an answer: its tone and detail (voice.instructions), and the
    length its detail allows this kind of writing (config/prompts/overview-*-length-*.txt). writing: `report` or
    `answer`."""
    config = planning.settings()
    length = prompts.render(f"overview-{writing}-length-{voice.of(config)['detail']}")
    return prompts.joined(" ", [voice.tone_and_detail(config), length])


NOT_IN_RECORD = "The record does not hold the answer."
# How a question names a goal or an issue: a goal by its id, an issue by its ref, with or without its tracker.
GOAL_ID = re.compile(r"\bg-[0-9a-f]{12}\b")
ISSUE_REFS = (
    (re.compile(r"\b(?:github|jira|mh):[^\s,;()]+"), "{0}"),
    (re.compile(r"(?<![\w:/])([\w.-]+/[\w.-]+#\d+)"), "github:{0}"),
    (re.compile(r"(?<![\w:-])([A-Z][A-Z0-9]+-\d+)\b"), "jira:{0}"),
    (re.compile(r"(?<![\w:])(i-[0-9a-f]{12})\b"), "mh:{0}"),
)
# How much of what a question names its model is told of.
MAX_NAMED = 5
MAX_NAMED_EVENTS = 40
MAX_DETAIL = 300
MAX_QUESTION = 2000


# What a page says in place of the error text, which it keeps under Details.
REPORT_UNWRITTEN = "Muxxy could not write a new report."
FACTS_UNREAD = "Muxxy could not read the goals to write a report. It tries again on the next request."


class OverviewError(errors.OutsideError, RuntimeError):
    """A report could not be written. The message says why."""


# The Advanced setting a reached Overview cap names, served beside it as `fix_field` so the console links the field
# for a sysadmin, and how its sentence ends.
CAP = "overview_max_usd"
RAISE_CAP = "A sysadmin can raise Daily cap on each person's Overview."


class OverLimit(errors.SettingError, RuntimeError):
    """Today's reports and answers have spent the Overview's daily cap, one for each person's Overview. The message
    says when that resets. A setting's error, since a sysadmin raises the cap (Daily cap on each person's Overview,
    on the Advanced settings)."""

    fix_at = "config:advanced"
    fix_field = CAP

    def __init__(self, spent: Decimal, limit: Decimal) -> None:
        self.resets_at = datetime.combine(datetime.now(UTC).date() + timedelta(days=1), time(), UTC)
        super().__init__(
            f"Today's Overview reports and answers have spent {display.money(spent)} of their "
            f"{display.money(limit)} limit, so no question is answered until the limit resets at "
            f"{display.date_time(self.resets_at, zone_name=True)} (midnight UTC). {RAISE_CAP}"
        )

    def retry_after(self) -> int:
        """Seconds until the limit resets, for a Retry-After header."""
        return max(1, int((self.resets_at - datetime.now(UTC)).total_seconds()) + 1)


@dataclass
class Written:
    headline: str
    moving: list[dict[str, str]] = field(default_factory=list)
    not_moving: list[dict[str, str]] = field(default_factory=list)
    needs_you: list[dict[str, str]] = field(default_factory=list)
    spend: str = ""
    finished: str = ""
    model: str = ""
    usd_cost: str = "0"
    # The model call that wrote it (ai.Answer.call), for its event alone.
    request_id: str = ""


@dataclass
class Answered:
    answer: str
    in_record: bool = True
    model: str = ""
    usd_cost: str = "0"
    # The model call that wrote it (ai.Answer.call), for its event alone.
    request_id: str = ""
    # The steps the answer tells the operator to take: [{"goal_id": ..., "action": ...}].
    suggests: list[dict[str, str]] = field(default_factory=list)


# Writes a report from the facts and the report before it.
Writer = Callable[[dict[str, Any], dict[str, Any] | None], Awaitable[Written]]
# Answers a question from the facts it is given.
Asker = Callable[[dict[str, Any], str], Awaitable[Answered]]


def settings() -> dict[str, Any]:
    """The planning configuration's `overview`, with what it leaves out, and the two Advanced settings read now:
    `min_seconds` and `max_usd`. With no model of its own, a report is written by the model that drafts and names
    goals (config/planner.json's goal_drafting)."""
    from meta_harness.config import advanced

    config = {**DEFAULTS, **(planning.settings().get("overview") or {})}
    config["min_seconds"] = advanced.value("overview_min_seconds")
    config["max_usd"] = advanced.value("overview_max_usd")
    if not config.get("model"):
        drafter = drafting.settings()
        config["model"] = f"{drafter['engine']}:{drafter['model']}"
    # The first of the job's models the payer has a key for (config/ai_models.py).
    config["model"] = ai_models.first_model("report", config["model"])
    return config


def check(document: dict[str, Any]) -> list[str]:
    """Problems with a planning configuration's `overview`. Its `min_seconds` and `max_usd` moved to the Advanced
    settings, which hold their ranges: here they keep only their type, until a later change removes them."""
    found = document.get("overview", {})
    if not isinstance(found, dict):
        return ["overview must be an object: the settings of the planner's Overview report"]
    reasons = []
    model = found.get("model", "")
    if not isinstance(model, str) or (model and not all(model.partition(":")[::2])):
        reasons.append("overview.model must be <engine>:<model>, or left out to use goal drafting's model")
    tokens = found.get("max_response_tokens", 1)
    if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < 1:
        reasons.append("overview.max_response_tokens must be a whole number above 0: the most tokens one report may be")
    seconds = found.get("min_seconds", 1)
    if isinstance(seconds, bool) or not isinstance(seconds, int):
        reasons.append("overview.min_seconds must be a whole number: the least seconds between two reports")
    try:
        if not Decimal(str(found.get("max_usd", "1.00"))).is_finite():
            raise InvalidOperation
    except InvalidOperation:
        reasons.append(
            "overview.max_usd must be an amount: the most the Overview's reports and answers may cost in a day"
        )
    return reasons


def check_settings() -> None:
    """Raises RuntimeError naming what is wrong with the planning configuration's `overview`."""
    if reasons := check(planning.settings()):
        raise RuntimeError(f"the planning configuration's overview: {'; '.join(reasons)}")


def _when(value: Any) -> datetime | None:
    if not value:
        return None
    found = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def _after(value: Any, since: datetime | None) -> bool:
    when = _when(value)
    return bool(when and (since is None or when > since))


def needs(goal: dict, links: list[dict], tasks: list[dict]) -> list[dict[str, str]]:
    """What waits on the operator in the goal, and why, for the report's model to put into words: each kind of
    need with the task or issue it is about. It is the one list every page reads (needs.of_goal), so the
    report never says a goal needs the operator when the list under it says nothing does."""
    from meta_harness.planner import needs as all_needs

    found = all_needs.of_goal(goal, tasks, MAX_NEEDS)
    return [{"need": need["action"], "about": need["title"], "why": need["what"]} for need in found]


def counted(links: list[dict], tasks: list[dict]) -> list[dict]:
    """The goal's tasks that count as its work: not the task of a split issue whose parts run in its place, since
    the parts' tasks do that work. It is the Board's rule (board.counts), so the report agrees with every page."""
    from meta_harness.planner import board

    by_id = {t["id"]: t for t in tasks}
    left_out = {
        link["task_id"]
        for link in links
        if link.get("task_id") in by_id and not board.counts(link, by_id[link["task_id"]])
    }
    return [t for t in tasks if t["id"] not in left_out]


def goal_facts(
    goal: dict,
    links: list[dict],
    tasks: list[dict],
    update: dict | None,
    changes: list[dict],
    remedies: list[dict],
    latest_remedy: dict | None = None,
) -> dict[str, Any]:
    """What the records say of one running goal now, for a report."""
    tasks = counted(links, tasks)
    moved = [_when(t.get("status_changed_at")) for t in tasks] + [_when((update or {}).get("created_at"))]
    return {
        "goal_id": goal["id"],
        "title": goal.get("title") or (goal.get("statement") or "")[:120],
        "status": goal["status"],
        "latest_update": {k: update.get(k) for k in ("headline", "body", "next", "created_at")} if update else None,
        "last_moved_at": max((m for m in moved if m), default=None),
        "changes_since_last_report": changes[:MAX_EVENTS],
        "unstuck_since_last_report": [{"did": r["did"], "outcome": r["outcome"]} for r in remedies][:MAX_EVENTS],
        "latest_remedy": (
            {"created_at": str(latest_remedy.get("created_at")), "outcome": latest_remedy.get("outcome")}
            if latest_remedy
            else None
        ),
        "tasks": sorted(
            ([t["id"], t["status"], bool(t.get("pr_url")), bool(waits_on_person(t))] for t in tasks),
            key=lambda row: row[0],
        ),
        "needs_operator": needs(goal, links, tasks),
        "spend": {
            "budget_usd": goal.get("max_usd"),
            "spent_usd": goal.get("spent_usd"),
            "budget_state": goal.get("budget_state", "ok"),
        },
    }


@dataclass(frozen=True)
class SpentToday:
    """What every task's runs spent in one UTC day, by task. The report's facts and the Overview page's Spent today
    both come from it (tasks_spent_today), so the two cannot show different sums."""

    # The UTC day, as YYYY-MM-DD.
    day: str
    # Each task's sum that day, by task id.
    tasks: dict[str, Decimal] = field(default_factory=dict)

    @property
    def total(self) -> Decimal:
        """What every task spent that day."""
        return sum(self.tasks.values(), Decimal(0))

    def top(self, most: int = TOP_TASKS) -> list[tuple[str, Decimal]]:
        """The tasks that cost the most, most first. A tie goes by task id, so every read gives the same order."""
        return sorted(self.tasks.items(), key=lambda item: (-item[1], item[0]))[:most]

    def served(self) -> dict[str, Any]:
        """What GET /v1/overview/spend-today answers."""
        return {
            "day": self.day,
            "spent_usd": str(self.total),
            "top": [{"task_id": task, "spent_usd": str(usd)} for task, usd in self.top()],
        }


def facts(
    goals: list[dict[str, Any]],
    finished: list[dict],
    since: datetime | None,
    newest: int = 0,
    today: SpentToday | None = None,
) -> dict[str, Any]:
    """The facts a report is written from: each running goal's, the spend across them, and what finished.
    today: what every task spent today (tasks_spent_today), the figure the page shows beside the report."""
    today = today or SpentToday(day="")
    spent = sum((Decimal(str(g["spend"]["spent_usd"] or 0)) for g in goals), Decimal(0))
    budgets = [Decimal(str(g["spend"]["budget_usd"])) for g in goals if g["spend"]["budget_usd"] is not None]
    unseen = goals[MAX_GOALS:]
    return {
        "goals": [{**g, "tasks": len(g["tasks"])} for g in goals[:MAX_GOALS]],
        "goals_not_shown": len(unseen),
        "goals_not_shown_changed": sum(
            1 for g in unseen if g["changes_since_last_report"] or g["unstuck_since_last_report"]
        ),
        # Every running goal, for the digest. The prompt shows only the first MAX_GOALS.
        "_digest_rows": [_digest_row(g) for g in goals],
        # The newest task event position read. It moves only when a new event arrives.
        "_digest_position": newest,
        # The UTC day, and whether anything is spent in it: a new day and the day's first spend each make a new
        # report, so a report never says yesterday's figure or nothing spent for long. The figure itself is left
        # out, or each finished run would write a report.
        "_digest_day": [today.day, today.total > 0],
        "spend": {
            "spent_usd": str(spent),
            "budget_usd": str(sum(budgets, Decimal(0))) if budgets else None,
            "spent_today_usd": str(today.total),
        },
        "operator_last_looked": since.isoformat() if since else None,
        "finished_since_operator_looked": finished[:MAX_FINISHED],
    }


def _digest_row(g: dict[str, Any]) -> list[Any]:
    """What one goal adds to the digest."""
    update = g.get("latest_update") or {}
    return [
        g["goal_id"],
        g["status"],
        g["tasks"],
        sorted([n["need"], n["about"]] for n in g["needs_operator"]),
        g["spend"]["budget_state"],
        # The latest planner update: a new or revised one has a new time.
        update.get("created_at"),
        # The newest remedy and its outcome. It stays the same once a report has seen it.
        g.get("latest_remedy"),
    ]


def digest(found: dict[str, Any]) -> str:
    """The facts reduced to what a report is worth writing for: for every running goal, its status, where each
    of its tasks is, what waits on the operator, where it stands against its budget, its latest update, and the
    changes and remedies since the last report; and the UTC day, and whether anything is spent in it. Spend within
    a budget band, today's figure once above 0, the words of a reason and when the operator last looked change
    without any goal moving, and are left out."""
    rows = sorted(found["_digest_rows"], key=lambda row: str(row[0]))
    key = [rows, found.get("_digest_position", 0), found.get("_digest_day")]
    return hashlib.sha256(json.dumps(key, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _shown(found: dict[str, Any]) -> dict[str, Any]:
    """The facts as the model is given them: without the digest's own rows, which cover every goal."""
    return {k: v for k, v in found.items() if not k.startswith("_digest_")}


def running_goals() -> list[dict]:
    """The goals a report covers: every running one whoever asks runs (owners.held), not those they only read. A
    paused goal is not running."""
    with db.session(autocommit=True) as conn:
        found = store.list_goals(conn, list(store.RUNNING_GOAL_STATUSES))
    return owners.held(found)


def finished_goals(since: datetime | None) -> list[dict]:
    """The goals met since the operator last looked, of those whoever asks runs (owners.held)."""
    with db.session(autocommit=True) as conn:
        found = [g for g in store.list_goals(conn, ["met"]) if _after(g.get("closed_at"), since)]
    return owners.held(found)


def tasks_spent_today(events: Any, now: datetime | None = None) -> SpentToday:
    """What each task's runs spent since the UTC day began: the sum of spent_usd on today's attempt_finished
    events, by task. A paused, met or canceled goal's task counts. A run with no task counts for no task. The
    events client reads as whoever asks, and the figure covers the tasks of the goals they run (owners.held_tasks),
    not those of goals they only read."""
    start = spend.day(now or datetime.now(UTC))
    ended = pages.every(events.read, event_type="attempt_finished", since=start.isoformat())
    with db.session(autocommit=True) as conn:
        theirs = owners.held_tasks(conn, sorted({str(e["task_id"]) for e in ended if e.get("task_id")}))
    tasks: dict[str, Decimal] = {}
    for event in ended:
        if (task := event.get("task_id")) and task in theirs:
            usd = Decimal(str((event.get("payload") or {}).get("spent_usd") or 0))
            tasks[task] = tasks.get(task, Decimal(0)) + usd
    return SpentToday(start.date().isoformat(), tasks)


def _changes(events: Any, tasks: list[dict], position: int) -> tuple[list[dict], int]:
    """What the goal's tasks recorded after position, newest last, and the newest position read."""
    names = {t["id"]: task_name(t) for t in tasks}
    found: list[dict] = []
    ids = list(names)
    for start in range(0, len(ids), TASKS_PER_READ):
        chunk = ",".join(ids[start : start + TASKS_PER_READ])
        page = events.read(
            from_position=position, before_position=LAST, limit=MAX_EVENTS, task_id=chunk, event_type=TASK_EVENTS
        )
        found += page["events"]
    found.sort(key=lambda e: int(e["position"]))
    newest = max((int(e["position"]) for e in found), default=position)
    changes = []
    for event in found[-MAX_EVENTS:]:
        payload = event.get("payload") or {}
        change = {"task": names.get(event.get("task_id") or "", ""), "what": event["event_type"]}
        if event["event_type"] == "task_status_changed":
            change.update({"from": payload.get("from"), "to": payload.get("to")})
        changes.append(change)
    return changes, newest


def gather(tasks: Any, events: Any, before: dict | None, since: datetime | None) -> tuple[dict[str, Any], int]:
    """The facts of every running goal now, and the newest event position read. before: the last report, whose
    position and time bound what changed since it. since: when the operator last looked, for what finished."""
    position = int((before or {}).get("position") or 0)
    reported = _when((before or {}).get("written_at"))
    newest = position
    goals, finished = [], []
    for goal in running_goals():
        with db.session(autocommit=True) as conn:
            links = store.links(conn, goal["id"])
        of_goal = counted(links, membership.current(tasks.list(None, goal["id"], None)))
        update = next(iter(updates.latest(goal["id"], 1)), None)
        changes, read_to = _changes(events, of_goal, position)
        newest = max(newest, read_to)
        every = ledger.read(None, goal["id"], 20)
        remedies = [r for r in every if _after(r["created_at"], reported)]
        latest = max(every, key=lambda r: str(r["created_at"]), default=None)
        goals.append(goal_facts(goal, links, of_goal, update, changes, remedies, latest))
        title = goal.get("title") or (goal.get("statement") or "")[:120]
        for task in of_goal:
            if task["status"] == "closed" and task.get("task_type") != "plan":
                if _after(task.get("status_changed_at"), since):
                    finished.append({"goal": title, "task": task_name(task), "pull_request": task.get("pr_url")})
    for goal in finished_goals(since):
        finished.append({"goal": goal.get("title") or (goal.get("statement") or "")[:120], "goal_met": True})
    return facts(goals, finished, since, newest, tasks_spent_today(events)), newest


def named(question: str, found: dict[str, Any]) -> tuple[list[str], list[str]]:
    """The goal ids and issue refs a question names: a goal by its id or by a running goal's title, an issue by
    its ref, with or without its tracker's prefix."""
    goal_ids = list(dict.fromkeys(GOAL_ID.findall(question)))
    lowered = question.casefold()
    for goal in found["goals"]:
        title = str(goal.get("title") or "").strip().casefold()
        if len(title) >= 4 and title in lowered and goal["goal_id"] not in goal_ids:
            goal_ids.append(goal["goal_id"])
    refs: list[str] = []
    for pattern, form in ISSUE_REFS:
        for match in pattern.findall(question):
            ref = form.format(match.rstrip(".?!:"))
            if ref not in refs:
                refs.append(ref)
    return goal_ids[:MAX_NAMED], refs[:MAX_NAMED]


def _events_of(events: Any, names: dict[str, str], goal_id: str | None = None) -> list[dict[str, Any]]:
    """The newest events these tasks recorded, oldest first, each in brief. names: each task's id and name.
    goal_id: the goal whose own events, such as goal_changed, which carry no task id, are read too."""
    ids = list(names)
    found: list[dict] = []
    for start in range(0, len(ids), TASKS_PER_READ):
        chunk = ",".join(ids[start : start + TASKS_PER_READ])
        found += events.read(from_position=0, before_position=LAST, limit=MAX_NAMED_EVENTS, task_id=chunk)["events"]
    if goal_id:
        found += events.read(from_position=0, before_position=LAST, limit=MAX_NAMED_EVENTS, goal_id=goal_id)["events"]
    found = list({int(e["position"]): e for e in found}.values())
    found.sort(key=lambda e: int(e["position"]))
    return [
        {
            "task": names.get(event.get("task_id") or "", ""),
            "what": event["event_type"],
            "at": event.get("time_utc"),
            "detail": json.dumps(event.get("payload") or {}, default=str)[:MAX_DETAIL],
        }
        for event in found[-MAX_NAMED_EVENTS:]
    ]


def named_records(tasks: Any, events: Any, question: str, found: dict[str, Any]) -> dict[str, Any]:
    """What the record holds of each goal and issue the question names: the goal's or the issue's state, and the
    events of its tasks. A goal id the record lacks is said to be missing; a ref it lacks is left out, since a
    word shaped like a ref need not be one."""
    goal_ids, refs = named(question, found)
    goals, issues = [], []
    for goal_id in goal_ids:
        try:
            with db.session(autocommit=True) as conn:
                goal = store.get(conn, goal_id)
        except store.NotFound:
            goals.append({"goal_id": goal_id, "in_record": False})
            continue
        with db.session(autocommit=True) as conn:
            of_goal = counted(store.links(conn, goal_id), membership.current(tasks.list(None, goal_id, None)))
        goals.append(
            {
                "goal_id": goal_id,
                "title": goal.get("title") or (goal.get("statement") or "")[:120],
                "status": goal["status"],
                "tasks": [
                    {"task": task_name(t), "status": t["status"], "pull_request": t.get("pr_url")} for t in of_goal
                ],
                "events": _events_of(events, {t["id"]: task_name(t) for t in of_goal}, goal_id),
            }
        )
    for ref in refs:
        with db.session(autocommit=True) as conn:
            link = store.link(conn, ref)
        if not link:
            continue
        task_id = link.get("task_id")
        issues.append(
            {
                "ref": ref,
                "title": link.get("title"),
                "goal_id": link.get("goal_id"),
                "state": link.get("state"),
                "held_reason": link.get("held_reason"),
                "refused_reason": link.get("refused_reason"),
                "events": _events_of(events, {task_id: link.get("title") or ref}) if task_id else [],
            }
        )
    return {"goals": goals, "issues": issues}


async def _structured(
    system: prompts.Prompt,
    prompt: prompts.Prompt,
    schema: dict[str, Any],
    transport: httpx.AsyncBaseTransport | None,
    purpose: str | None = None,
    config: dict[str, Any] | None = None,
    last: prompts.Piece = "",
) -> ai.Answer:
    """One model call for the Overview, a narrative or next steps (meta_harness/ai.py), with the writing rules
    after its prompt and then `last`, and its answer when the model finished. config: the caller's model and its
    max_response_tokens, the Overview's by default."""
    config = config or settings()
    try:
        answer = await ai.ask(
            work.current(),
            "report",
            str(config["model"]),
            writing_rules.after(system, last),
            prompt,
            schema,
            max_tokens=int(config["max_response_tokens"]),
            transport=transport,
            purpose=purpose,
        )
    except errors.MuxxyError as err:
        raise OverviewError(str(err)) from err
    return answer


async def answer_question(
    given: dict[str, Any], question: str, transport: httpx.AsyncBaseTransport | None = None
) -> Answered:
    """One model call that answers the question from the facts given, through the HTTP Gateway. The question is
    sent as a JSON string, so nothing in it can close its section of the prompt."""
    config = settings()
    system = prompts.render(
        "overview-answer",
        open_plan=prompts.one_of("open_plan", actions.SUGGESTABLE),
        approve_plan=prompts.one_of("approve_plan", actions.SUGGESTABLE),
        voice=voiced("answer"),
    )
    prompt = prompts.render(
        "overview-answer-input", facts=json.dumps(given, indent=1, default=str), question=json.dumps(question)
    )
    answer = await _structured(system, prompt, ANSWER_SCHEMA, transport)
    data = answer.data
    return Answered(
        answer=str(data.get("answer") or "").strip(),
        in_record=data.get("in_record") is not False,
        model=str(config["model"]),
        usd_cost=answer.usd,
        request_id=answer.call.request_id,
        suggests=[
            {"goal_id": str(step.get("goal_id") or "").strip(), "action": str(step.get("action") or "").strip()}
            for step in data.get("suggests") or []
            if isinstance(step, dict)
        ],
    )


async def write_report(
    found: dict[str, Any], before: dict[str, Any] | None, transport: httpx.AsyncBaseTransport | None = None
) -> Written:
    """One model call that writes the report, through the HTTP Gateway's /v1/structured."""
    config = settings()
    last = {k: before.get(k) for k in ("headline", "moving", "not_moving", "needs_you", "spend")} if before else None
    prompt = prompts.render(
        "overview-report-input",
        facts=json.dumps(_shown(found), indent=1, default=str),
        last=json.dumps(last, indent=1) if last else prompts.render("no-last-update"),
    )
    # The planner's whole voice: tone, detail, and the length its detail allows a report.
    answer = await _structured(prompts.render("overview-report", voice=voiced("report")), prompt, SCHEMA, transport)
    data = answer.data

    def items(name: str, keys: tuple[str, ...]) -> list[dict[str, str]]:
        return [{k: str(item.get(k) or "").strip() for k in keys} for item in data.get(name) or []]

    return Written(
        headline=str(data.get("headline") or "").strip(),
        moving=items("moving", ("goal_id", "what")),
        not_moving=items("not_moving", ("goal_id", "why")),
        needs_you=items("needs_you", ("goal_id", "what", "why")),
        spend=str(data.get("spend") or "").strip(),
        finished=str(data.get("finished") or "").strip(),
        model=str(config["model"]),
        usd_cost=answer.usd,
        request_id=answer.call.request_id,
    )


# Words that say no money is spent.
NO_SPEND = re.compile(
    r"\bno\s+(?:spend|spending|money|cost|costs)\b|\bnothing\b[^.]{0,20}\bspent\b|\bspent\s+(?:nothing|zero)\b"
    r"|\bnot\s+(?:yet\s+)?spent\b|\bno\s+\w+\s+(?:has|have)\s+been\s+spent\b|\$\s*0(?:\.0+)?\s+(?:spent|so far)",
    re.IGNORECASE,
)


# What a goal's budget_state says in a spend line built from the facts. A goal whose budget is ok is not named.
BUDGET_SAID = {"over": "Over budget", "blocked": "Stopped at budget"}


def _figure(found: dict[str, Any], key: str) -> Decimal:
    try:
        return Decimal(str((found.get("spend") or {}).get(key) or 0))
    except InvalidOperation:
        return Decimal(0)


def _running(found: dict[str, Any]) -> str:
    """How many goals are running, from the facts."""
    count = len(found.get("goals") or []) + int(found.get("goals_not_shown") or 0)
    if not count:
        return "No goals are running."
    return f"{count} goal{'s are' if count != 1 else ' is'} running."


def spend_line(found: dict[str, Any]) -> str:
    """Where spend stands, from the facts alone: what every task spent today, what the running goals spent
    against their budgets, and each goal over or stopped at its budget, so no such goal drops out of the line."""
    parts = []
    if (today := _figure(found, "spent_today_usd")) > 0:
        parts.append(f"Spent today: {display.money(today)}.")
    if found.get("goals"):
        budget = (found.get("spend") or {}).get("budget_usd")
        of = f" of {display.money(budget)} in budgets" if budget is not None else ""
        parts.append(f"The running goals have spent {display.money(_figure(found, 'spent_usd'))}{of}.")
    named: dict[str, list[str]] = {}
    for goal in found.get("goals") or []:
        state = str((goal.get("spend") or {}).get("budget_state") or "ok")
        if state != "ok":
            named.setdefault(BUDGET_SAID.get(state, BUDGET_SAID["over"]), []).append(
                str(goal.get("title") or goal.get("goal_id") or "").rstrip(".")
            )
    parts += [f"{said}: {', '.join(titles)}." for said, titles in named.items()]
    return " ".join(parts)


def spend_true(written: Written, found: dict[str, Any]) -> list[str]:
    """Takes out of the report each line that says nothing is spent while the facts show spend above 0, as
    updates.written_true keeps an update from calling an open goal done. Spend is above 0 when what every task
    spent today is (the figure the page shows beside the report) or what the running goals spent is.

    The spend line becomes spend_line, from the facts. Any other line loses the sentences that say so, and one
    left with nothing gets the facts' words. Each replaced line is logged with the model's words, so System
    health shows how often the model contradicts the figure. Changes `written` in place, and returns the lines
    it replaced."""
    if _figure(found, "spent_today_usd") <= 0 and _figure(found, "spent_usd") <= 0:
        return []
    replaced = []
    for holder, key in _slots(written):
        text = _got(holder, key)
        if not NO_SPEND.search(text):
            continue
        if holder is written and key == "spend":
            kept = spend_line(found)
        elif not (kept := _without_no_spend(text)):
            # Nothing is left: the headline says how many goals run, and any other line where spend stands.
            kept = _running(found) if holder is written and key == "headline" else spend_line(found)
        log.warning(
            "the Overview replaced a line that said nothing is spent while the facts show spend above 0: %r",
            text,
            extra={"problem": "outside"},
        )
        _put(holder, key, kept)
        replaced.append(text)
    return replaced


def _without_no_spend(text: str) -> str:
    """The text less each sentence that says nothing is spent."""
    return " ".join(part for part in plain_words.sentences(text) if not NO_SPEND.search(part))


def _slots(written: Written) -> list[tuple[Any, str]]:
    """Each line of the report a person reads, as what holds it and its key: the headline, the spend line, what
    finished, and the words of each row."""
    slots: list[tuple[Any, str]] = [(written, "headline"), (written, "spend"), (written, "finished")]
    for name, key in (("moving", "what"), ("not_moving", "why"), ("needs_you", "what"), ("needs_you", "why")):
        slots += [(item, key) for item in getattr(written, name)]
    return slots


def _got(holder: Any, key: str) -> str:
    return str(holder[key] if isinstance(holder, dict) else getattr(holder, key))


def _put(holder: Any, key: str, text: str) -> None:
    if isinstance(holder, dict):
        holder[key] = text
    else:
        setattr(holder, key, text)


async def _checked(written: Written) -> dict | None:
    """Sends the report's words through the outbound pipeline before a person reads them, as an update's are
    (updates._checked). Changes `written` in place. Returns the pass's record, or None when it looked at
    nothing.

    A line the writing pass leaves nothing of keeps the words as they reached that pass, so one emptied line
    does not cost the whole report. Any other stage that blocks (redaction) stops the report, so a credential
    never reaches the page.

    Raises:
        OverviewError: A stage other than the writing pass blocked a line.
    """
    where = outbound.for_console()
    slots = _slots(written)

    async def one(text: str) -> outbound.Checked | str:
        try:
            return await outbound.prepare(text, where)
        except outbound.Blocked as err:
            if err.stage != "deslop":
                raise
            log.warning("The Overview shows a line as the model wrote it: %s", err, extra={"problem": "work"})
            # The text as it reached the writing pass: a credential redaction took out stays out.
            return err.text

    try:
        checked = list(await asyncio.gather(*(one(_got(*slot)) for slot in slots)))
    except outbound.Blocked as err:
        log.warning("The Overview could not save a report: %s", err, extra={"problem": "work"})
        raise OverviewError(f"the report was left out: {err}") from err
    for (holder, key), text in zip(slots, checked, strict=True):
        _put(holder, key, str(text))
    passed = [text for text in checked if isinstance(text, outbound.Checked)]
    return writing.record("overview", outbound.writing_outcomes(passed))


def _named(items: list[dict[str, str]], titles: dict[str, str]) -> list[dict[str, str]]:
    """Each item with its goal's title. A goal id the facts do not hold is cleared."""
    return [
        {
            **item,
            "goal_id": item["goal_id"] if item["goal_id"] in titles else "",
            "goal": titles.get(item["goal_id"], ""),
        }
        for item in items
    ]


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


def _cost(report: dict[str, Any]) -> Decimal:
    """What a report cost: its model call and its writing pass's rewrites."""
    passed = report.get("writing") if isinstance(report.get("writing"), dict) else {}
    try:
        return Decimal(str(report.get("usd_cost") or 0)) + Decimal(str(passed.get("usd_cost") or 0))
    except InvalidOperation:
        return Decimal(0)


class Overview:
    """The latest report and what reports and answers cost each day, kept by the planner and loaded once from the
    event log, whose `overview_report_written` and `overview_question_answered` events carry both. One report or
    answer is written at a time, so two cannot both pass the day's limit."""

    def __init__(
        self,
        events: Any,
        tasks: Any,
        writer: Writer | None = None,
        asker: Asker | None = None,
        owner: str | None = None,
    ) -> None:
        self.events, self.tasks = events, tasks
        # Whose report this is: a console user's, over their own goals, or with no owner the one an operator's
        # key reads, over every goal. Each owner has their own report and their own day's spend (Overviews).
        self.owner = owner
        self.writer = writer or write_report
        self.asker = asker or answer_question
        self.latest: dict[str, Any] | None = None
        self.spent: dict[str, Decimal] = {}
        self.loaded = False
        self.lock = asyncio.Lock()
        # Why the last report could not be written, so a failure the sweep meets each pass is logged once.
        self.failed: str | None = None

    def load(self) -> None:
        """Reads the latest report and each day's spend from the event log, once.

        Raises:
            OverviewError: The event service could not be read.
        """
        if self.loaded:
            return
        try:
            found = self._pages(EVENT)
            answers = self._pages(ASKED)
        except Exception as err:  # noqa: BLE001 - said to the caller; the next request reads again
            log.error(
                "planner: the event service could not be read: %s: %s",
                type(err).__name__,
                err,
                extra={"problem": "outside"},
            )
            raise OverviewError(f"the event service could not be read: {err}. Check the event service") from err
        mine = lambda event: ((event.get("payload") or {}).get("owner") or None) == self.owner  # noqa: E731
        for event in sorted(filter(mine, found), key=lambda e: int(e["position"])):
            report = dict(event.get("payload") or {})
            # The record's, and no part of what the page is given.
            report.pop("request_id", None)
            day = str(report.get("written_at") or event.get("time_utc") or "")[:10]
            self.spent[day] = self.spent.get(day, Decimal(0)) + _cost(report)
            self.latest = report
        for event in filter(mine, answers):
            answer = dict(event.get("payload") or {})
            day = str(answer.get("answered_at") or event.get("time_utc") or "")[:10]
            self.spent[day] = self.spent.get(day, Decimal(0)) + _cost(answer)
        self.loaded = True

    def _pages(self, event_type: str) -> list[dict[str, Any]]:
        """Every event of the type from the start of the current UTC day to now, newest page first. Stops at a
        page that reaches an earlier day, or at a short page, which is the log's start."""
        today = _today()
        found: list[dict[str, Any]] = []
        before = LAST
        while True:
            page = self.events.read(before_position=before, limit=LOAD_LIMIT, event_type=event_type)["events"]
            found += page
            if len(page) < LOAD_LIMIT:
                return found
            oldest = min(page, key=lambda e: int(e["position"]))
            if str(oldest.get("time_utc") or "")[:10] < today or int(oldest["position"]) >= before:
                return found
            before = int(oldest["position"])

    def spent_today(self) -> Decimal:
        return self.spent.get(_today(), Decimal(0))

    def view(
        self,
        written: bool = False,
        note: str | None = None,
        error: str | None = None,
        stale: bool = False,
        coming: bool = False,
        error_said: str = "",
        fix_field: str | None = None,
    ) -> dict[str, Any]:
        """error_said: the sentence a page draws for `error`, which it keeps under Details, marked as an outside
        system's.

        stale: the goals have moved since the report was written and no new one could be written yet. Its
        words are then about how things were, and a page must not show them as how things stand.

        fix_field: the Advanced setting the note names, which the console links for a sysadmin."""
        return {
            "report": self.latest,
            "written": written,
            "note": note,
            "fix_field": fix_field,
            "error": error,
            "said": plain_words.fixed(error_said, error, "overview_failed", "outside")
            if error and error_said
            else None,
            "stale": stale,
            "coming": coming,
        }

    def _needs(self, goal_id: str, most: int = actions.MAX_FOR_GOAL) -> tuple[dict, list[dict]]:
        """The goal, and what its records say it needs now: the one list every page reads (needs.py)."""
        from meta_harness.planner import needs as all_needs

        return all_needs.by_id(goal_id, self.tasks, most)

    def suggested(self, suggests: list[dict[str, str]]) -> list[dict]:
        """The buttons for the steps an answer suggests, each checked against its goal's records as the answer
        is given (actions.suggested), with the goal's title. A step about a goal the records do not hold, or
        one that cannot be read, gets none. A goal's button is given once."""
        found: list[dict] = []
        for step in suggests[: actions.MAX_SUGGESTED]:
            if step["action"] not in actions.SUGGESTABLE or not GOAL_ID.fullmatch(step["goal_id"]):
                continue
            try:
                goal, needs = self._needs(step["goal_id"], most=20)
            except Exception as err:  # noqa: BLE001 - the answer still reads; it only lacks this button
                log.warning(
                    "the Overview could not read goal %s for an answer's step: %s",
                    step["goal_id"],
                    err,
                    extra={"problem": "outside"},
                )
                continue
            title = goal.get("title") or (goal.get("statement") or "")[:80]
            for button in actions.suggested(step["action"], goal, needs):
                key = (button["goal_id"], button["action"], button["ref"])
                if key not in {(b["goal_id"], b["action"], b["ref"]) for b in found}:
                    found.append({**button, "goal": title})
        return found

    def actions(self, report: dict[str, Any] | None) -> dict[str, list[dict]]:
        """What each goal the report says needs the operator, or is not moving, needs now: the buttons for its
        rows, by goal id: the one list (needs.of_goal), so at YOLO no button is offered for a step Muxxy takes
        itself. Read from the records as the report is read, not kept with it, so a button is true now however
        old the report's words are. A goal that cannot be read gets none."""
        rows = [*((report or {}).get("needs_you") or []), *((report or {}).get("not_moving") or [])]
        found: dict[str, list[dict]] = {}
        for goal_id in list(dict.fromkeys(row.get("goal_id") or "" for row in rows))[:MAX_GOALS]:
            if not goal_id:
                continue
            try:
                found[goal_id] = [{**need, "said": actions.said_of(need)} for need in self._needs(goal_id)[1]]
            except Exception as err:  # noqa: BLE001 - a row with no button still reads; the next read tries again
                log.warning(
                    "the Overview could not read what goal %s needs now: %s", goal_id, err, extra={"problem": "outside"}
                )
        return found

    async def report(self, since: datetime | None = None) -> dict[str, Any]:
        """The latest report. With since, a new one is written first when the facts changed since the last,
        unless the last is under min_seconds old or today's reports have spent max_usd. A report that cannot
        be written leaves the last, with the error.

        Raises:
            OverviewError: The event log could not be read for the latest report.
        """
        async with self.lock:
            await asyncio.to_thread(self.load)
            if since is None:
                return self.view()
            return await self._write(since)

    async def refresh(self) -> dict[str, Any] | None:
        """The sweep's turn: a new report when something that matters changed in a goal since the last, for the
        operator's next look. It keeps the last report's since, so what finished gathers until the operator
        looks. None, with nothing read, before the operator first opened the Overview or while the last report
        is under min_seconds old. Past max_usd the last report stays and no model is called, as for a request.

        Raises:
            OverviewError: The event log could not be read for the latest report.
        """
        async with self.lock:
            await asyncio.to_thread(self.load)
            before = self.latest
            since = _when((before or {}).get("since"))
            if before is None or since is None:
                return None
            written_at = _when(before.get("written_at"))
            if written_at and (datetime.now(UTC) - written_at).total_seconds() < float(settings()["min_seconds"]):
                return None
            return await self._write(since)

    def _failed(self, said: str) -> None:
        """Logs why a report could not be written, once for each new reason."""
        if said != self.failed:
            # Most often the facts could not be read or the model could not write the report.
            log.error("planner: %s", said, extra={"problem": "outside"})
        self.failed = said

    @spend.records("overview_report_written")
    async def _write(self, since: datetime) -> dict[str, Any]:
        """A new report, when the facts changed since the last and min_seconds and max_usd allow one. Called
        with the lock held and the event log loaded."""
        config = settings()
        before = self.latest
        try:
            found, position = await asyncio.to_thread(gather, self.tasks, self.events, before, since)
        except Exception as err:  # noqa: BLE001 - said in the answer; the last report stands
            log.error(
                "planner: the Overview's facts could not be read: %s: %s",
                type(err).__name__,
                err,
                extra={"problem": "outside"},
            )
            self._failed(f"the Overview's facts could not be read: {err}")
            return self.view(
                error=f"the goals' facts could not be read: {err}. The next request reads them again",
                error_said=FACTS_UNREAD,
            )
        state = digest(found)
        if before and before.get("digest") == state:
            return self.view()
        written_at = _when(before.get("written_at")) if before else None
        if written_at and (datetime.now(UTC) - written_at).total_seconds() < float(config["min_seconds"]):
            return self.view(
                note="The next report comes when the minimum time between reports has passed.",
                stale=True,
                coming=True,
            )
        limit = Decimal(str(config["max_usd"]))
        if self.spent_today() >= limit:
            return self.view(
                note=f"Today's reports have spent {display.money(self.spent_today())} of their "
                f"{display.money(limit)} limit, so no new one is written until tomorrow (UTC). {RAISE_CAP}",
                stale=before is not None,
                fix_field=CAP,
            )
        try:
            if found["goals"] or found["finished_since_operator_looked"]:
                written = await self.writer(found, before)
            else:
                # No goal runs and nothing finished: there is nothing for a model to say.
                written = Written(headline=_running(found))
            if not written.headline:
                raise OverviewError("the model wrote an empty report")
            spend_true(written, found)
            passed = await _checked(written)
        except OverviewError as err:
            self._failed(f"the Overview report could not be written: {err}")
            return self.view(error=str(err), stale=before is not None, error_said=REPORT_UNWRITTEN)
        self.failed = None
        titles = {g["goal_id"]: g["title"] for g in found["goals"]}
        report = {
            "digest": state,
            "headline": written.headline,
            "moving": _named(written.moving, titles),
            "not_moving": _named(written.not_moving, titles),
            "needs_you": _named(written.needs_you, titles),
            "spend": written.spend,
            "finished": written.finished,
            "finished_items": found["finished_since_operator_looked"],
            "goals": len(found["goals"]) + found["goals_not_shown"],
            "since": since.isoformat(),
            "position": position,
            "model": written.model,
            "usd_cost": written.usd_cost,
            "written_at": datetime.now(UTC).isoformat(),
        }
        # Only a pass that did something is recorded, as on an update's event.
        if writing.worth_recording(passed):
            report["writing"] = passed
        if self.owner:
            report["owner"] = self.owner
        self.events.emit(EVENT, {**report, "request_id": written.request_id}, actor="planner")
        self.latest = report
        self.spent[_today()] = self.spent_today() + _cost(report)
        return self.view(written=True)

    @spend.records("overview_question_answered")
    async def ask(self, question: str, who: str, since: datetime | None = None) -> dict[str, Any]:
        """The answer to the operator's question, from the facts a report is written from and the events of what
        the question names. since: when the operator last looked, for what finished; the latest report's when
        left out.

        Raises:
            OverLimit: Today's reports and answers have spent max_usd. No model is called.
            OverviewError: The facts could not be read, or the model could not answer.
        """
        async with self.lock:
            await asyncio.to_thread(self.load)
            limit = Decimal(str(settings()["max_usd"]))
            if self.spent_today() >= limit:
                raise OverLimit(self.spent_today(), limit)
            if since is None:
                since = _when((self.latest or {}).get("since"))
            try:
                found, _ = await asyncio.to_thread(gather, self.tasks, self.events, self.latest, since)
                records = await asyncio.to_thread(named_records, self.tasks, self.events, question, found)
            except Exception as err:  # noqa: BLE001 - said to the caller
                log.error(
                    "planner: the Overview's facts could not be read: %s: %s",
                    type(err).__name__,
                    err,
                    extra={"problem": "outside"},
                )
                raise OverviewError(f"the goals' facts could not be read: {err}. Ask again") from err
            if found["goals"] or found["finished_since_operator_looked"] or records["goals"] or records["issues"]:
                answered = await self.asker({"overview": _shown(found), "named": records}, question)
            else:
                # The record holds nothing to answer from: there is nothing for a model to say.
                answered = Answered(
                    answer=f"{NOT_IN_RECORD} No goal is running, nothing finished, and the question names no goal "
                    "or issue the record holds.",
                    in_record=False,
                )
            # An empty answer is no answer from the record. Its call is still counted below.
            text = answered.answer or NOT_IN_RECORD
            where = outbound.for_console()
            checked: outbound.Checked | None = None
            blocked: outbound.Blocked | None = None
            try:
                checked = await outbound.prepare(text, where)
            except outbound.Blocked as err:
                blocked = err
            passed = writing.record(
                "overview_answer", outbound.writing_outcomes([checked] if checked is not None else [])
            )
            answer = {
                "question": question,
                "answer": str(checked) if checked is not None else "",
                "in_record": answered.in_record and bool(answered.answer),
                "goals_named": [g["goal_id"] for g in records["goals"]],
                "issues_named": [i["ref"] for i in records["issues"]],
                "model": answered.model,
                "usd_cost": answered.usd_cost,
                "answered_at": datetime.now(UTC).isoformat(),
            }
            if writing.worth_recording(passed):
                answer["writing"] = passed
            if self.owner:
                answer["owner"] = self.owner
            self.events.emit(ASKED, {**answer, "request_id": answered.request_id}, actor=who)
            self.spent[_today()] = self.spent_today() + _cost(answer)
            shown = {k: v for k, v in answer.items() if k != "writing"}
            if checked is None:
                # Every sentence of the answer broke the text rule: the page says so, with the answer as written
                # under Details.
                log.warning("an Overview answer was left out: %s", blocked, extra={"problem": "work"})
                shown["said"] = plain_words.not_plain(text)
            # The buttons for what the answer suggests, checked against the records now. Not part of the
            # answer's event: they are true when given, and worked out again whenever they are wanted.
            shown["actions"] = await asyncio.to_thread(self.suggested, answered.suggests) if checked else []
            return shown


class Question(BaseModel):
    # The operator's question about the work. It is data: the model follows no instruction in it.
    question: str = Field(min_length=1, max_length=MAX_QUESTION)
    # When the operator last looked, as ISO 8601, for what finished. Left out: the latest report's.
    since: str | None = Field(default=None, max_length=64)


class Overviews:
    """Each owner's Overview: a console user's report covers their own goals, is kept apart from every other
    user's, and has its own day's spend. An operator's key, which names no user, reads the one over every goal.

    A user's Overview is made the first time they open it. The sweep then keeps the open ones current
    (refresh). After a restart a user's report is read from the event log when they next open the Overview."""

    def __init__(self, events: Any, tasks: Any, writer: Writer | None = None, asker: Asker | None = None) -> None:
        self.events, self.tasks, self.writer, self.asker = events, tasks, writer, asker
        self.each: dict[str | None, Overview] = {}

    def mine(self) -> Overview:
        """The Overview of whoever is asking (owners.asking)."""
        owner = owners.asking()
        if owner not in self.each:
            self.each[owner] = Overview(self.events, self.tasks, self.writer, self.asker, owner=owner)
        return self.each[owner]

    async def report(self, since: datetime | None = None) -> dict[str, Any]:
        return await self.mine().report(since)

    async def ask(self, question: str, who: str, since: datetime | None = None) -> dict[str, Any]:
        return await self.mine().ask(question, who, since)

    def actions(self, report: dict[str, Any] | None) -> dict[str, list[dict]]:
        return self.mine().actions(report)

    async def refresh(self) -> None:
        """The sweep's turn, for each owner whose Overview is open: a new report when their goals changed.
        One owner's failure is logged and does not stop the next owner's."""
        for owner, overview in list(self.each.items()):
            # Read as the owner stands now, in their role: a sysadmin's report holds the sysadmin goals, and one who
            # is no longer an admin gets none of them in a report written after the change.
            with work.Work.as_user(owner, await asyncio.to_thread(_role, owner)).run():
                try:
                    await overview.refresh()
                except OverviewError as err:
                    overview._failed(f"the Overview report could not be refreshed: {err}")


def _role(owner: str | None) -> str:
    """This owner's role now, by the console's users (users.role_of). A user for nobody, and when the users cannot
    be read: a report then leaves out what only their role reads, such as the sysadmin goals, until the next
    refresh."""
    if not owner:
        return access_levels.USER
    try:
        with db.session(autocommit=True) as conn:
            return users.role_of(conn, owner)
    except Exception as err:  # noqa: BLE001 - the report is written without the sysadmin goals this time
        # A fixed query on the users' table: only the database failing to answer reaches here.
        log.warning(
            "the Overview could not read whether %s is an admin: %s. It is read again next pass",
            owner,
            err,
            extra={"problem": "outside"},
        )
        return access_levels.USER


def register(app: FastAPI, operator: Callable[..., str], overview: "Overview | Overviews") -> None:
    """The Overview's routes, registered by the planner service's create_app.

    GET  /v1/overview/report[?since=<when the operator last looked>]
    GET  /v1/overview/spend-today
    POST /v1/overview/ask {question, since?}
    """

    @app.get(
        "/v1/overview/spend-today",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Says what the work you can see spent today and which tasks cost the most.",
                (
                    "what did we spend today",
                    "how much was spent today",
                    "show today's spend",
                ),
            )
        ),
    )
    async def overview_spend_today(who: str = Depends(operator)) -> dict:
        """What every task the asker can see spent today (UTC), and the TOP_TASKS that cost the most: the figure
        the report's facts carry, from the same function, so the page and the report agree."""
        return (await asyncio.to_thread(tasks_spent_today, overview.events)).served()

    @app.get(
        "/v1/overview/report",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Reads the latest Overview report on what is moving, what is stuck and what needs you.",
                (
                    "show the overview report",
                    "what is moving and what is stuck",
                    "give me the overview",
                ),
            )
        ),
    )
    async def overview_report(
        since: str | None = Query(default=None, max_length=64), who: str = Depends(operator)
    ) -> dict:
        """The latest Overview report. With since, a new one is written first when the facts changed. report is
        null before the first; note says why an older one is shown, error why a new one could not be written."""
        try:
            looked = _when(since) if since else None
        except ValueError as err:
            raise errors.YoursToFix("since must be a date and time, as ISO 8601") from err
        try:
            shown = await overview.report(looked)
        except OverviewError as err:
            raise errors.OutsideError(
                f"the Overview report could not be read: {err}. Reload the page to try again"
            ) from err
        # What each goal in the report needs now, for the buttons on its rows.
        return {**shown, "actions": await asyncio.to_thread(overview.actions, shown.get("report"))}

    @app.post(
        "/v1/overview/ask",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Answers a question about the work from the record the Overview report is written from.",
                (
                    "ask the overview {question}",
                    "what does the record say about {question}",
                    "answer my question about the work",
                ),
                takes={"body.question": spoken.Input.words()},
                question=True,
            )
        ),
    )
    async def overview_ask(body: Question, who: str = Depends(operator)) -> dict:
        """The answer to the operator's question about the work, from the record the report is written from.
        in_record is false when the record does not hold the answer. Past the day's max_usd it answers 429 with
        when the limit resets, and calls no model."""
        question = body.question.strip()
        if not question:
            raise errors.YoursToFix("the question is empty. Type a question, then ask")
        try:
            looked = _when(body.since) if body.since else None
        except ValueError as err:
            raise errors.YoursToFix("since must be a date and time, as ISO 8601") from err
        try:
            return await overview.ask(question, who, looked)
        except OverLimit as err:
            raise inbound.TooMany(str(err), err.retry_after()) from err
        except OverviewError as err:
            raise errors.OutsideError(f"the question could not be answered: {err}. Ask it again") from err
