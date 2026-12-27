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
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from meta_harness import errors, passes, remote
from meta_harness import said as plain_words
from meta_harness import work as works
from meta_harness.planner import talk_catalog, talk_tools, talk_yes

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


def _choice(wanted: Any, value: Any) -> Any:
    """The value of the choice a person's words name, or None for words that name none. An input with no list of
    choices takes what it is given."""
    choices = wanted.get("choices") or []
    if not choices:
        return value
    said = str(value).strip().casefold()
    for one in choices:
        if said == str(one.get("value")).casefold() or said in (
            str(word).casefold() for word in one.get("words") or []
        ):
            return one.get("value")
    return None


def _nested(flat: dict[str, Any]) -> dict[str, Any]:
    """Inputs with a dotted name, such as `spec.path`, placed inside the body."""
    body: dict[str, Any] = {}
    for name, value in flat.items():
        parts = name.split(".")
        here = body
        for part in parts[:-1]:
            here = here.setdefault(part, {})
        here[parts[-1]] = value
    return body


async def _query(
    session: talk_tools.Session,
    entry: dict[str, Any],
    given: dict[str, Any],
    took: talk_tools.Took,
    body: bool = False,
    seen: dict[str, dict[str, str]] | None = None,
) -> tuple[str, dict[str, Any], tuple[dict[str, Any], bool] | None]:
    """The path with its holes filled and the query, or the answer to refuse the call with. A goal or a task an
    input takes, or a hole of the path names, is the one the call's `goal` or `task` found. body: the inputs are
    a change's, kept as they are given and placed by their names. seen: gets each goal or task found."""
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
            if seen is not None:
                seen[kind] = found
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
            elif kind == "choice":
                value = _choice(takes[name], value)
            if isinstance(value, bool) and not body:
                value = "true" if value else "false"
            usable = (str, int, float, bool, list, dict) if body else (str, int, float)
            if value is None or not isinstance(value, usable):
                return path, {}, _refuse(took, WHY_INPUT, f"The {name} given was not usable.")
            query[name] = value
            took.carried = (*took.carried, kind) if kind in (AMOUNT, WORDS) else took.carried
    for hole in holes:
        value = ids.get(hole.removesuffix("_id")) if hole in ("goal_id", "task_id") else query.pop(hole, None)
        if value is None:
            return path, {}, _refuse(took, WHY_INPUT, f"The {hole} is missing.")
        path = path.replace("{" + hole + "}", urllib.parse.quote(str(value), safe=""))
    query = {name: value for name, value in query.items() if name not in holes}
    return path, _nested(query) if body else query, None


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


# The tool that makes a change, as the model calls it.
DO = "do"
# Said to the model in place of a change that is asked first, and after an answer that was no clear yes.
ASK_FIRST = (
    "Not done yet. Ask the person this in one short question. Call `do` again with only the question's id once "
    "they say yes."
)
NOT_CLEAR = (
    "Not done. The person's answer was no clear yes. Ask again in one short question, and tell them to say yes or no."
)
SAID_NO = "Not done, because the person said no. Say that you left it as it is."
CHANGED = "Not done. The question's id takes no inputs. Call `do` again with only the id, or ask for the change anew."
NOT_A_CHANGE = "That does not change anything, so `do` cannot call it. Use `ask` for a question."
# The console's own words for a change that got no answer (CHECK_FIRST in console/src/action.ts).
CHECK_FIRST = (
    "No answer came back, so Muxxy may have made the change anyway. The page now shows where things stand: "
    "check it before you try again."
)
WHY_NOT_A_CHANGE = "Muxxy tried to change something that is a question. Ask again."
WHY_NO = "You said no."
WHY_CHANGED = "Muxxy sent other inputs than the ones you were asked about. Say it again."
WHY_NO_ANSWER = "The change got no answer. Check the page to see whether it was made."
# The id of the stand-in command a question of `do` is kept under (talk_commands.Asked takes a command).
QUESTION = "talk: do"
SAYS_MOST = 300


@dataclass(frozen=True)
class Stored:
    """A change asked about and not yet answered: the call it runs on a yes, with the body whole. It holds the
    goal and the task it is about as the planner found them, and the inputs as the person was shown them."""

    method: str
    path: str
    body: dict[str, Any]
    service: str
    says: str
    about: dict[str, dict[str, str]]
    inputs: dict[str, Any]
    # What the call was given, to know a second call that repeats other inputs, and the amount or the words read back.
    sent: dict[str, Any]
    read: dict[str, Any]

    @property
    def title(self) -> str:
        return next((one["title"] for one in reversed(list(self.about.values()))), "")


def _asked(call: str, stored: Stored) -> Any:
    """The question as the console's conversation keeps it, so a spoken answer reaches it as a command's does."""
    from meta_harness.planner import talk_commands  # noqa: PLC0415 - it imports this module

    command = talk_commands.Command(QUESTION, stored.says[: talk_commands.LABEL_MOST] or DO, stored.says or DO)
    return talk_commands.Asked(call, command, {"stored": stored})


def _stored_of(console: Console, wanted: str) -> Any:
    """The question the person has yet to answer, when `wanted` is its id."""
    asked = console.asked
    if asked is not None and asked.id == wanted and isinstance(asked.given.get("stored"), Stored):
        return asked
    return None


def _inputs(given: dict[str, Any], seen: dict[str, dict[str, str]]) -> dict[str, Any]:
    """Every input as the person is shown it: the goal and the task by title, the rest as given."""
    shown = {name: value for name, value in given.items() if name not in (*OWN, *seen)}
    return {**{kind: one["title"] for kind, one in seen.items()}, **shown}


def _ask_frame(call: str, entry: dict[str, Any], stored: Stored) -> dict[str, Any]:
    return {"id": call, "command": entry["id"], "says": stored.says, "about": stored.title, "given": stored.inputs}


def _question(call: str, stored: Stored, tell: str) -> dict[str, Any]:
    """What the model is told to ask before a change is made: its id and words, and the title of what it is
    about. Never the body."""
    shown = {"id": call, "does": stored.says, "about": stored.title, **stored.read}
    return {"ask": {k: v for k, v in shown.items() if v != ""}, "tell": tell}


async def _make(
    session: talk_tools.Session,
    console: Console,
    work: works.Work,
    stored: Stored,
    took: talk_tools.Took,
) -> tuple[dict[str, Any], bool]:
    """Calls the stored route as the person and tells Muxxy what it answered. The console is told of the change
    whether or not an answer came, since a change with no answer may have been saved."""
    client = session.client(stored.service)
    if client is None:
        return _refuse(took, WHY_NOT_FOUND, NOT_FOUND)
    about = {kind: one["id"] for kind, one in stored.about.items()}
    try:
        answer = await asyncio.to_thread(client.call, work, stored.method, stored.path, None, stored.body)
    except (remote.Unreachable, TimeoutError):
        took.failed = WHY_NO_ANSWER
        await console.send("changed", goal=about.get("goal", ""), task=about.get("task", ""))
        return {"error": CHECK_FIRST}, True
    except remote.Refused as err:
        return _refuse(took, _reason(err), _reason(err))
    await console.send("changed", goal=about.get("goal", ""), task=about.get("task", ""))
    done = {"ran": stored.says, **({"about": stored.title} if stored.title else {}), "answer": fit(answer)}
    return {**done, **await after(session, True, about)}, False


async def _reply(
    session: talk_tools.Session,
    console: Console,
    work: works.Work,
    asked: Any,
    given: dict[str, Any],
    took: talk_tools.Took,
) -> tuple[dict[str, Any], bool]:
    """The second call: the person's answer to a question decides whether its stored change is made."""
    stored: Stored = asked.given["stored"]
    took.label = stored.says
    for kind, one in stored.about.items():
        talk_tools.note(talk_tools.Found(kind, one["id"], one["title"]))
    if any(name != "id" and stored.sent.get(name) != value for name, value in given.items()):
        return _refuse(took, WHY_CHANGED, CHANGED)
    if not has_spoken(console):
        return unspoken(console, took)
    answer = await asked.answer()
    if not has_spoken(console) or console.asked is not asked:
        return unspoken(console, took)
    console.spoke = False
    if answer is talk_yes.Answer.UNCLEAR:
        asked.again()
        return _question(asked.id, stored, NOT_CLEAR), False
    console.asked = None
    await console.send("answered", id=asked.id)
    if answer is talk_yes.Answer.NO:
        took.refused = WHY_NO
        return {"tell": SAID_NO}, False
    return await _make(session, console, work, stored, took)


def _entry_of(session: talk_tools.Session, wanted: str) -> dict[str, Any] | None:
    if wanted in session.found and session.catalog is not None:
        return next((one for one in session.catalog.entries(session.conversation) if one.get("id") == wanted), None)
    return None


async def _do(
    session: talk_tools.Session,
    console: Console,
    work: works.Work,
    given: dict[str, Any],
    took: talk_tools.Took,
) -> tuple[dict[str, Any], bool]:
    wanted = str(given.get("id") or "")
    asked = _stored_of(console, wanted)
    if asked is not None:
        return await _reply(session, console, work, asked, given, took)
    entry = _entry_of(session, wanted)
    if entry is None:
        return _refuse(took, WHY_NOT_FOUND, NOT_FOUND)
    took.label = str(entry.get("says") or "")
    if talk_tools._kind(entry) != "change":
        return _refuse(took, WHY_NOT_A_CHANGE, NOT_A_CHANGE)
    if not has_spoken(console):
        return unspoken(console, took)
    seen: dict[str, dict[str, str]] = {}
    path, body, instead = await _query(session, entry, given, took, body=True, seen=seen)
    if instead is not None:
        return instead
    service = str(entry.get(talk_catalog.SERVICE) or "")
    if not has_spoken(console):
        return unspoken(console, took)
    # What the person said is spent on this change, whether it is asked or made.
    console.spoke = False
    takes: dict[str, Any] = entry.get("takes") or {}
    read = {
        name: plain_words.capped(str(value), SAYS_MOST)
        for name, value in given.items()
        if _kind_of(takes, name) in (AMOUNT, WORDS)
    }
    stored = Stored(
        str(entry["method"]).upper(),
        path,
        body,
        service,
        str(entry.get("says") or ""),
        seen,
        _inputs(given, seen),
        {name: value for name, value in given.items() if name != "id"},
        read,
    )
    if console.asked is not None:
        await console.send("answered", id=console.asked.id)
        console.asked = None
    first = not entry.get("at_once") or bool(took.carried) or stored.method == "DELETE" or wanted in session.by_words
    if not first:
        return await _make(session, console, work, stored, took)
    call = f"q-{uuid.uuid4().hex[:12]}"
    console.asked = _asked(call, stored)
    await console.send("ask", **_ask_frame(call, entry, stored))
    return _question(call, stored, ASK_FIRST), False


async def do(
    session: talk_tools.Session,
    console: Console,
    work: works.Work,
    given: Any,
    took: talk_tools.Took | None = None,
) -> tuple[dict[str, Any], bool]:
    """A `do` call's result and whether it is an error, as the gateway's `tool_result` takes them. Nothing is
    raised: the gateway ends a conversation whose call goes unanswered. work: the conversation's, which the
    route is called as. took: where to note what the planner made of the call."""
    taken = given if isinstance(given, dict) else {}
    session.called.append(DO)
    took = talk_tools.Took() if took is None else took
    with talk_tools.taking(took):
        try:
            return await passes.run("talk: the do tool", lambda: _do(session, console, work, taken, took))
        except errors.MuxxyError as err:
            took.failed = plain_words.scrub_detail(str(err))
            return {"error": took.failed}, True
        except Exception:  # noqa: BLE001 - recorded and logged by passes.run; the conversation goes on
            took.failed = talk_tools.WHY_NOT_READ
            return {"error": talk_tools.NOT_NOW}, True


# The tool that opens a found page in the console, as the model calls it.
OPEN = "open"
# How long the console has to say whether it opened a page before the model is told it did not say.
OPENED_WITHIN = 30.0
NOT_A_PAGE = "That is not a page. Use `ask` for a question and `do` for a change."
NO_OPENED_WORD = (
    "The console has not said whether the page opened. Tell the person it may not have, and that they can open it "
    "from the menu."
)
NOT_OPENED = "The console could not open that page. Tell the person to open it from the menu."
WHY_NOT_A_PAGE = "Muxxy tried to open something that is not a page. Ask again."
WHY_NOT_OPENED = "The console did not open the page. Open it from the menu."
WHY_NO_OPENED_WORD = "The console did not say whether the page opened. Check the screen."
OPEN_SCHEMA: dict[str, Any] = {
    "name": OPEN,
    "description": (
        "Opens a page `find` returned, whose kind is `page`, in the person's console. Give its `id`, and the goal's "
        "or the task's title when the page is about one."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "The id `find` returned for the page."},
            "goal": {"type": "string", "description": "The goal's title, or the words the person called it by."},
            "task": {"type": "string", "description": "The task's title, or the words the person called it by."},
        },
        "required": ["id"],
    },
}
_PLACE = re.compile(r":(goal|task)\b")


def opened(console: Console, frame: dict[str, Any]) -> None:
    """Takes the console's word on a page it was asked to open (its `opened` frame)."""
    waits = console.waits.get(str(frame.get("id") or ""))
    if waits is not None and not waits.done():
        waits.set_result(frame)


async def _open(
    session: talk_tools.Session, console: Console, given: dict[str, Any], took: talk_tools.Took
) -> tuple[dict[str, Any], bool]:
    entry = _entry_of(session, str(given.get("id") or ""))
    if entry is None:
        return _refuse(took, WHY_NOT_FOUND, NOT_FOUND)
    took.label = str(entry.get("says") or "")
    address = str(entry.get("address") or "")
    if talk_tools._kind(entry) != "page" or not address:
        return _refuse(took, WHY_NOT_A_PAGE, NOT_A_PAGE)
    about, title = {}, ""
    for kind in dict.fromkeys(_PLACE.findall(address)):
        one, instead = await thing(session, kind, given.get(kind))
        if one is None and instead is not None:
            return instead, False
        if one is not None:
            about[kind], title = one["id"], one["title"]
    where = _PLACE.sub(lambda hole: urllib.parse.quote(about[hole.group(1)], safe=""), address)
    call = f"o-{uuid.uuid4().hex[:12]}"
    waits = console.waits[call] = asyncio.get_running_loop().create_future()
    try:
        await console.send("open", id=call, address=where)
        said = await asyncio.wait_for(waits, OPENED_WITHIN)
    except TimeoutError:
        took.failed = WHY_NO_OPENED_WORD
        return {"error": NO_OPENED_WORD}, True
    finally:
        console.waits.pop(call, None)
    if not said.get("ok"):
        took.refused = WHY_NOT_OPENED
        return {"error": NOT_OPENED}, True
    return {"opened": took.label, **({"about": title} if title else {})}, False


async def open_page(
    session: talk_tools.Session, console: Console, given: Any, took: talk_tools.Took | None = None
) -> tuple[dict[str, Any], bool]:
    """An `open` call's result and whether it is an error, as the gateway's `tool_result` takes them. The page is
    one `find` returned in this conversation. Its address has the goal or the task filled in, and the console is
    asked to open it. Nothing is raised: the gateway ends a conversation whose call goes unanswered."""
    taken = given if isinstance(given, dict) else {}
    session.called.append(OPEN)
    took = talk_tools.Took() if took is None else took
    with talk_tools.taking(took):
        try:
            return await passes.run("talk: the open tool", lambda: _open(session, console, taken, took))
        except errors.MuxxyError as err:
            took.failed = plain_words.scrub_detail(str(err))
            return {"error": took.failed}, True
        except Exception:  # noqa: BLE001 - recorded and logged by passes.run; the conversation goes on
            took.failed = talk_tools.WHY_NOT_READ
            return {"error": talk_tools.NOT_NOW}, True
