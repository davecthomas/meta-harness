# Created by Muxxy in run t-72d47537e0f4:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""What a spoken call does to a route, and the checks `run` and the coming `do` share (docs/specs/voice-find.md).

The checks: the person has spoken since the last change was asked or made, the goal or task is one the person can
see, an amount is above zero and words are not empty. The answer that says where a goal or task stands now and what
needs the person next is shared too.

`ask` calls a found question route as the person. The route is one `find` returned in this conversation and is
a question, not a change. The call goes to the client of the service the entry came from, under the conversation's
own `Work`, so the route meets the row rules and sysadmin checks a console call meets. The answer is made fit to
say: it holds no ids or links, lists are short and text is cut.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import urllib.parse
from typing import TYPE_CHECKING, Any

from meta_harness import errors, passes, remote
from meta_harness import said as plain_words
from meta_harness import work as works
from meta_harness.planner import talk_catalog, talk_tools

if TYPE_CHECKING:
    from meta_harness.planner.talk_commands import Console

# What a spoken caller can give a route besides the goal or the task: an amount in dollars, or words.
AMOUNT, WORDS = "amount", "words"
# The most characters of words a command is given.
WORDS_MOST = 2000
NOT_ASKED = (
    "The person has said nothing since the last command, so this one did not run. Run one command for each "
    "thing the person says. Say what you did, and ask whether they want this too."
)
NO_AMOUNT = "This command takes an amount in dollars. Ask the person how much."
NO_WORDS = "This command takes the person's own words. Ask the person what to say."
WAIT = "The person has not answered the question yet, so nothing ran. Wait for their answer."
WHY_NOT_ASKED = "Muxxy tried a second command before you spoke again. Ask for it if you want it."
WHY_WAIT = "Muxxy tried to run it before you answered its question. Answer the question first."

# The tool's name, as the model calls it, and the inputs of a call that are not the route's own.
TOOL = "ask"
OWN = ("id", "goal", "task")
# The longest string, and the longest whole answer, that is said.
STRING_MOST, ANSWER_MOST = 300, 6000
NOT_FOUND = "That was not found in this conversation. Use `find` first, and ask only for what it returned."
NOT_A_QUESTION = "That changes something, so `ask` cannot call it. It is not a question."
NOT_READ = "That could not be read."
# Why a call was refused, as the person reads it in what Muxxy understood (talk_lines.py).
WHY_NOT_FOUND = "Muxxy asked for something it had not found. Ask your question again."
WHY_NOT_A_QUESTION = "Muxxy tried to change something by asking a question. Say what you want done."
WHY_INPUT = "Muxxy gave the question something it does not take. Ask again."
# A key that names an id, a link, a path, a branch or a commit is never said.
_DROPPED = frozenset(
    ("id", "ids", "url", "urls", "link", "links", "href", "uri", "path", "paths", "branch", "branches")
    + ("commit", "commits", "sha", "ref", "refs", "dir", "directory")
)
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_HOLE = re.compile(r"\{(\w+)\}")


def amount(value: Any) -> float | None:
    """An amount in dollars as a command takes it, or None for what is no amount above zero."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        return None
    return round(float(value), 2)


def words(value: Any) -> str | None:
    """The words a command takes, or None when there are none."""
    return (value.strip()[:WORDS_MOST] or None) if isinstance(value, str) else None


def has_spoken(console: Console) -> bool:
    """Whether the person has said something since the last change was asked or run."""
    return console.spoke


def unspoken(console: Console, took: talk_tools.Took) -> tuple[dict[str, Any], bool]:
    """The answer to a call the person has said nothing for."""
    waiting = console.asked is not None
    took.refused = WHY_WAIT if waiting else WHY_NOT_ASKED
    return {"error": WAIT if waiting else NOT_ASKED}, True


async def thing(session: talk_tools.Session, kind: str, name: Any) -> tuple[dict[str, str] | None, dict | None]:
    """The goal or the task a call is about, as its id and title, or what to tell the model in its place.
    One the conversation is on is read as the person, so a goal or a task they cannot see is not found."""
    one, instead = await talk_tools.meant(session, {"name": name}, kind)
    if one is None:
        return None, instead
    found = talk_tools.note(await talk_tools.titled(session, kind, one))
    return {"id": found.id, "title": found.title}, None


async def after(session: talk_tools.Session, changes: bool, given: dict[str, Any]) -> dict[str, Any]:
    """Where what a change was about stands now, and what needs the person next: what Muxxy says once the
    change has been made. A read that fails leaves its part out, since the change itself was made."""
    told: dict[str, Any] = {}
    if changes and (given.get("task") or given.get("goal")):
        kind = "task" if given.get("task") else "goal"
        session.on(**{kind: given[kind]})
        read = talk_tools.task if kind == "task" else talk_tools.goal
        told["now"] = await passes.part(f"talk: the {kind} after a command", lambda: read(session, {}))
    following = await passes.part("talk: the needs after a command", lambda: talk_tools.first_need(session))
    return {**told, **(following or {})}


def _keep(key: str) -> bool:
    """Whether a key is said: one that holds an id, a link, a path, a branch or a commit is not."""
    return not any(part in _DROPPED for part in re.split(r"[^a-z0-9]+", _CAMEL.sub("_", key).lower()))


def _goals(rows: list[Any]) -> bool:
    return bool(rows) and all(
        isinstance(one, dict) and str(one.get("id") or "").startswith("g-") and "status" in one for one in rows
    )


class _Fit:
    """Makes one route's answer fit to say, and notes whether anything was cut."""

    def __init__(self) -> None:
        self.cut = False

    def one(self, value: Any) -> Any:
        if isinstance(value, str):
            if len(value) > STRING_MOST:
                self.cut = True
            return plain_words.capped(value, STRING_MOST)
        if isinstance(value, dict):
            return self.mapping(value)
        if isinstance(value, list):
            return [self.one(each) for each in value[: talk_tools.MOST]]
        return value

    def mapping(self, value: dict[str, Any]) -> dict[str, Any]:
        found: dict[str, Any] = {}
        for key, each in value.items():
            if not _keep(str(key)):
                continue
            if isinstance(each, list) and _goals(each):
                found[str(key)] = [talk_tools._standing(goal) for goal in each[: talk_tools.MOST]]
            else:
                found[str(key)] = self.one(each)
            if isinstance(each, list) and len(each) > talk_tools.MOST:
                found[f"{key}_more"] = len(each) - talk_tools.MOST
        return found

    def top(self, value: Any) -> dict[str, Any]:
        """The whole answer: a list of goals in the short form `goals` uses, any other list cut to the most, with
        how many more."""
        if isinstance(value, list):
            more = max(0, len(value) - talk_tools.MOST)
            if _goals(value):
                items: list[Any] = [talk_tools._standing(goal) for goal in value[: talk_tools.MOST]]
            else:
                items = [self.one(each) for each in value[: talk_tools.MOST]]
            return {"items": items, "more": more}
        return self.mapping(value) if isinstance(value, dict) else {"answer": self.one(value)}


def fit(value: Any) -> dict[str, Any]:
    """A route's answer made fit to say. Over 6000 characters it is cut and marked `cut`."""
    maker = _Fit()
    made = maker.top(value)
    text = json.dumps(made, default=str)
    if len(text) > ANSWER_MOST:
        return {"cut": True, "answer": text[:ANSWER_MOST]}
    return {**made, "cut": True} if maker.cut else made


def _reason(err: remote.Refused) -> str:
    """The reason and remedy a route refused with, in its own words and with the internals taken out."""
    said = err.said().get("detail", err.detail)
    if isinstance(said, dict):
        said = " ".join(str(each) for each in said.get("reasons") or [])
    return plain_words.scrub_detail(str(said or err.detail))


def _refuse(took: talk_tools.Took, why: str, tell: str) -> tuple[dict[str, Any], bool]:
    took.refused = why
    return {"error": tell}, True


def _kind_of(takes: dict[str, Any], name: str) -> str:
    return str((takes.get(name) or {}).get("kind") or "")


async def _query(
    session: talk_tools.Session, entry: dict[str, Any], given: dict[str, Any], took: talk_tools.Took
) -> tuple[str, dict[str, Any], tuple[dict[str, Any], bool] | None]:
    """The path with its holes filled and the query, or the answer to refuse the call with. A goal or a task an
    input takes, or a hole of the path names, is the one the call's `goal` or `task` found."""
    takes: dict[str, Any] = entry.get("takes") or {}
    path = str(entry["path"])
    holes = set(_HOLE.findall(path))
    odd = [name for name in given if name not in OWN and name not in takes]
    if odd:
        return path, {}, _refuse(took, WHY_INPUT, f"This question takes no {', '.join(sorted(odd))}.")
    ids: dict[str, str] = {}
    for kind in ("goal", "task"):
        if f"{kind}_id" in holes or any(_kind_of(takes, name) == kind for name in takes):
            found, instead = await thing(session, kind, given.get(kind))
            if found is None:
                return path, {}, (instead or {}, False)
            ids[kind] = found["id"]
    query: dict[str, Any] = {}
    for name, kind in ((name, _kind_of(takes, name)) for name in takes):
        if kind in ids:
            query[name] = ids[kind]
        elif name in given:
            value = given[name]
            if kind == AMOUNT:
                value = amount(value)
            elif kind == WORDS:
                value = words(value)
            if isinstance(value, bool):
                value = "true" if value else "false"
            if value is None or not isinstance(value, str | int | float):
                return path, {}, _refuse(took, WHY_INPUT, f"The {name} given was not usable.")
            query[name] = value
            took.carried = (*took.carried, kind) if kind in (AMOUNT, WORDS) else took.carried
    for hole in holes:
        value = ids.get(hole.removesuffix("_id")) if hole in ("goal_id", "task_id") else query.pop(hole, None)
        if value is None:
            return path, {}, _refuse(took, WHY_INPUT, f"The {hole} is missing.")
        path = path.replace("{" + hole + "}", urllib.parse.quote(str(value), safe=""))
    query = {name: value for name, value in query.items() if name not in holes}
    return path, query, None


async def _ask(
    session: talk_tools.Session, work: works.Work, given: dict[str, Any], took: talk_tools.Took
) -> tuple[dict[str, Any], bool]:
    wanted = str(given.get("id") or "")
    entry = None
    if wanted in session.found and session.catalog is not None:
        entry = next((one for one in session.catalog.entries(session.conversation) if one.get("id") == wanted), None)
    if entry is None:
        return _refuse(took, WHY_NOT_FOUND, NOT_FOUND)
    took.label = str(entry.get("says") or "")
    if talk_tools._kind(entry) != "question":
        return _refuse(took, WHY_NOT_A_QUESTION, NOT_A_QUESTION)
    path, query, instead = await _query(session, entry, given, took)
    if instead is not None:
        return instead
    client = session.client(str(entry.get(talk_catalog.SERVICE) or ""))
    if client is None:
        return _refuse(took, WHY_NOT_FOUND, NOT_FOUND)
    try:
        # The work the conversation holds, never the work in effect.
        answer = await asyncio.to_thread(client.call, work, str(entry["method"]), path, query or None)
    except remote.Unreachable:
        took.failed = NOT_READ
        return {"error": NOT_READ}, True
    except remote.Refused as err:
        return _refuse(took, _reason(err), _reason(err))
    return fit(answer), False


async def ask(
    session: talk_tools.Session, work: works.Work, given: Any, took: talk_tools.Took | None = None
) -> tuple[dict[str, Any], bool]:
    """An `ask` call's result and whether it is an error, as the gateway's `tool_result` takes them. Nothing is
    raised: the gateway ends a conversation whose call goes unanswered. work: the conversation's, which the route
    is called as. took: where to note what the planner made of the call."""
    taken = given if isinstance(given, dict) else {}
    session.called.append(TOOL)
    took = talk_tools.Took() if took is None else took
    with talk_tools.taking(took):
        try:
            return await passes.run("talk: the ask tool", lambda: _ask(session, work, taken, took))
        except errors.MuxxyError as err:
            took.failed = plain_words.scrub_detail(str(err))
            return {"error": took.failed}, True
        except Exception:  # noqa: BLE001 - recorded and logged by passes.run; the conversation goes on
            took.failed = talk_tools.WHY_NOT_READ
            return {"error": talk_tools.NOT_NOW}, True
