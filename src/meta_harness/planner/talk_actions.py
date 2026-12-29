# Created by Muxxy in run t-72d47537e0f4:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""What a spoken call does to a route, and the checks `do` and `ask` share (docs/specs/voice-find.md).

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
import time
from collections.abc import Awaitable, Callable
import json
import math
import re
import urllib.parse
import uuid
from dataclasses import dataclass, field
from typing import Any

from meta_harness import errors, goal_repos, passes, remote
from meta_harness import said as plain_words
from meta_harness import work as works
from meta_harness.planner import talk_catalog, talk_tools, talk_yes
from meta_harness.planner import watch as watching

# What a spoken caller can give a route besides the goal or the task: an amount in dollars, or words.
AMOUNT, WORDS = "amount", "words"
# The longest label of a question's stand-in command.
LABEL_MOST = 80
# How long the planner waits for the words of an answer, which come a moment after the person stops speaking.
WORDS_WITHIN = 4.0
# The most characters of words a command is given, and of a statement the draft route wrote (`GoalIn`'s limit).
WORDS_MOST, DRAFT_MOST = 2000, 4000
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


def words(value: Any, most: int = WORDS_MOST) -> str | None:
    """The words a command takes, or None when there are none."""
    return (value.strip()[:most] or None) if isinstance(value, str) else None


# The route whose answer holds a statement it wrote.
DRAFT_PATH = "/v1/goals/draft-from-spec"
# The route that creates a goal.
GOAL_PATH = "/v1/goals"
# New goal's address in the console, which opens when the person can fix why a goal they asked for was not created.
NEW_GOAL_PAGE = "/goals/new"
NO_BUDGET = "A watch needs a budget. Ask the person how much it may spend, in dollars, then call again with it."
NO_STATEMENT = "Ask the person what the goal should do, then call again with their words as the statement."


def note_draft(session: talk_tools.Session, text: str) -> None:
    """Notes text the draft route wrote in this conversation, so a call that gives it back keeps it whole up to
    DRAFT_MOST characters, not the WORDS_MOST of what a person says."""
    session.__dict__.setdefault("drafted", set()).add(text.strip())


def number(value: Any, whole: bool = False) -> int | float | None:
    """A plain number as said: a number or its digits. whole: only a whole number from zero, as a path takes one."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip().lstrip("#")
        value = int(value) if value.isdigit() else value
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return None if whole and (not isinstance(value, int) or value < 0) else value


def switch(value: Any) -> bool | None:
    """On or off as said: a true or false, or the words yes, no, on, off, true and false."""
    if isinstance(value, bool):
        return value
    said = str(value).strip().casefold() if isinstance(value, str) else ""
    return {"yes": True, "true": True, "on": True, "no": False, "false": False, "off": False}.get(said)


@dataclass(frozen=True)
class Command:
    """What a question waits on, as the conversation keeps it: its id, its name and one sentence that says it."""

    id: str
    label: str
    says: str


@dataclass
class Asked:
    """A question the person has yet to answer: the call that asked it, the command and what it was given."""

    id: str
    command: Command
    given: dict[str, Any]
    # When it was asked, the words the person has said since, and whether all of them are in.
    at: float = field(default_factory=time.monotonic)
    said: list[str] = field(default_factory=list)
    heard: asyncio.Event = field(default_factory=asyncio.Event)

    async def answer(self) -> talk_yes.Answer:
        """What the person answered, once the words are in. Words that do not come are no clear answer."""
        try:
            await asyncio.wait_for(self.heard.wait(), WORDS_WITHIN)
        except TimeoutError:
            return talk_yes.Answer.UNCLEAR
        return talk_yes.answer(" ".join(self.said))

    def again(self) -> None:
        """The question is asked again: what was said so far answered nothing."""
        self.at, self.said = time.monotonic(), []
        self.heard.clear()


@dataclass
class Console:
    """The console's side of one conversation: its questions and the pages it opens."""

    # Sends the console one frame: its type, then its fields.
    send: Callable[..., Awaitable[None]]
    # Whether the person has said something since the last command was asked or run.
    spoke: bool = False
    # The question the person has yet to answer.
    asked: Asked | None = None
    # Each page the console has yet to answer for, by the call's id.
    waits: dict[str, asyncio.Future[dict[str, Any]]] = field(default_factory=dict)
    # When the person said each thing whose words are still to come, oldest first.
    unheard: list[float] = field(default_factory=list)

    def speaks(self, words: str | None = None) -> None:
        """The person said something: a command may run, and a question may have its answer. words: what they
        typed or the button they pressed. Words said aloud come later (hears)."""
        self.spoke = True
        if words is None:
            self.unheard.append(time.monotonic())
        elif self.asked is not None:
            self.asked.said.append(words)
        self._heard()

    def hears(self, words: str) -> None:
        """The words of the oldest thing the person said aloud whose words are still to come, "" for a noise.
        They answer a question only when the person said them after it was asked."""
        # A noise may never get its words, and then the next words are not its own.
        self.unheard = [at for at in self.unheard if time.monotonic() - at < WORDS_WITHIN]
        at = self.unheard.pop(0) if self.unheard else 0.0
        if self.asked is not None and at > self.asked.at:
            self.asked.said.append(words)
        self._heard()

    def _heard(self) -> None:
        """Notes whether every word said since the question was asked is in."""
        if self.asked is None:
            return
        if self.asked.said and not any(at > self.asked.at for at in self.unheard):
            self.asked.heard.set()
        else:
            self.asked.heard.clear()


async def passed_by(console: Console) -> None:
    """Ends a question the person answered without a yes: they spoke, and the model's answer to that ended with
    the command not run (talk_turns.py says which turn is the answer). The console takes the question off the
    screen."""
    asked = console.asked
    if asked is not None and console.spoke:
        console.asked = None
        await console.send("answered", id=asked.id)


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


def _unfit(one: dict[str, Any]) -> str:
    """An input a route could not take: its name and what is wrong with it, as the console says it (client.ts)."""
    name = " ".join(str(part) for part in one.get("loc") or [] if part != "body").replace("_", " ")
    return f"{name}: {one.get('msg')}" if name else str(one.get("msg"))


def _reason(err: remote.Refused) -> str:
    """The reason and remedy a route refused with, in its own words and with the internals taken out."""
    said = err.said().get("detail", err.detail)
    if isinstance(said, dict):
        said = " ".join(str(each) for each in said.get("reasons") or [])
    if isinstance(said, list):
        said = "; ".join(_unfit(one) for one in said)
    return plain_words.scrub_detail(str(said or err.detail))


def _theirs_to_fix(err: remote.Refused) -> bool:
    """Whether the person can fix why a route refused: they change what they asked for, or a setting (errors.py). A
    route answers 422 with no kind for an input it could not take, such as a title that is too long."""
    kind = err.said().get("kind")
    return kind in (errors.YOURS, errors.SETTING) or (kind is None and err.status == errors.YoursToFix.answers_with)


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


def _asks_first(entry: dict[str, Any], takes: dict[str, Any], given: dict[str, Any]) -> bool:
    """Whether a value the call gives for an input is one the entry says to ask first, such as `end`."""
    listed: dict[str, list[Any]] = entry.get("asks_first") or {}
    return any(
        name in given and name in takes and _choice(takes[name], given[name]) in values
        for name, values in listed.items()
    )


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


def _spec_source(body: dict[str, Any], repos: list[str]) -> dict[str, Any]:
    """The body with its spec's source set: a file comes from the named repo, or the only repo in `repos`, and a
    ref is an issue. The repos of a spec from a file's repo are that repo."""
    spec = body.get("spec")
    if not isinstance(spec, dict):
        return body
    made = {**body, "spec": {**spec}}
    if "path" in spec:
        made["spec"]["source"] = "file"
        if "repo" not in spec and len(repos) == 1:
            made["spec"]["repo"] = goal_repos.item_repo(repos)
        if not made.get("repos") and "repo" in made["spec"]:
            made["repos"] = [made["spec"]["repo"]]
    elif "ref" in spec:
        made["spec"]["source"] = "issue"
    return made


def _watch_body(body: dict[str, Any], took: talk_tools.Took) -> tuple[dict[str, Any], Instead | None]:
    """A watching goal's title and statement are its label's. Other words for them are refused, and a watch with
    no budget is asked about before anything is called."""
    label = str(body.get("label") or "").strip()
    if body.get("watch") is not True or not label:
        return body, None
    title, statement = watching.title(label), watching.statement(label)
    try:
        watching.refuse_text(label, body.get("title"), body.get("statement", statement))
    except errors.YoursToFix as err:
        return body, _refuse(took, WHY_INPUT, str(err))
    made = {**body, "title": title, "statement": statement}
    if made.get("max_usd") is None:
        return made, ({"tell": NO_BUDGET}, False)
    return made, None


def _goal_read(body: dict[str, Any]) -> dict[str, str]:
    """What the question before a create reads back: the title, the repos and the level."""
    shown = {"title": body.get("title"), "repos": ", ".join(body.get("repos") or []), "level": body.get("autonomy")}
    return {name: plain_words.capped(str(value), SAYS_MOST) for name, value in shown.items() if value}


def _goal_body(
    route: str, body: dict[str, Any], repos: list[str], took: talk_tools.Took
) -> tuple[dict[str, Any], Instead | None]:
    """The body of a goal to create, or to draft one from a spec, as the routes take it (docs/specs/voice-find.md).
    A create also asks first for what the person has not said: a watch's budget, a label goal's statement."""
    body = _spec_source(body, repos)
    if route != GOAL_PATH:
        return body, None
    body, instead = _watch_body(body, took)
    if instead is None and body.get("label") and body.get("watch") is not True and not body.get("statement"):
        return body, ({"tell": NO_STATEMENT}, False)
    return body, instead


# What a lookup gives: the value, or the answer to refuse the call with.
Instead = tuple[dict[str, Any], bool]
NO_REPO = "Say which repo that is in."
ISSUE_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_]*-\d+$")
ISSUE_OF_REPO = re.compile(r"^[\w.-]+/[\w.-]+#\d+$")
ISSUE_NUMBER = re.compile(r"^#?(\d+)$")
# The words of a problem that say nothing about which one it is.
FILLER = frozenset({"the", "a", "an", "problem", "issue", "error"})


def _plain(text: str) -> str:
    """Words as a person says them and a file name holds them: lower case, one space between each."""
    return re.sub(r"[^a-z0-9]+", " ", text.casefold()).strip()


def _tiers[T](*tiers: list[T]) -> list[T]:
    """The first tier that has any: the closest way a name fits."""
    return next((one for one in tiers if one), [])


def _spec_fits(said: str, paths: list[str]) -> list[str]:
    """The files a name says: the path as said, else the file whose name is it, else the only one that holds it."""
    want = _plain(said)
    stems = {path: _plain(path.rsplit("/", 1)[-1].rsplit(".", 1)[0]) for path in paths}
    return _tiers(
        [path for path in paths if path.casefold() == said.strip().casefold()],
        [path for path in paths if want and stems[path] == want],
        [path for path in paths if want and want in stems[path]],
    )


def _repo_fits(said: str, names: list[str]) -> list[str]:
    """The repos a name says: its full name, else the part after the owner."""
    want = said.strip().casefold()
    return _tiers(
        [name for name in names if name.casefold() == want],
        [name for name in names if name.partition("/")[2].casefold() == want],
    )


def _problem_fits(said: str, problems: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The problems the words say, by what their summary or message says."""
    want = _plain(said)
    tokens = [word for word in want.split() if word not in FILLER]
    texts = [(one, _plain(str(one.get("summary") or "")), _plain(str(one.get("message") or ""))) for one in problems]
    return _tiers(
        [one for one, summary, message in texts if want and want in (summary, message)],
        [one for one, summary, message in texts if want and (want in summary or want in message)],
        [one for one, summary, message in texts if tokens and set(tokens) <= set(f"{summary} {message}".split())],
    )


def _person_fits(said: str, users: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The users the words say: by email, else by first name or the start of their email."""
    want = said.strip().casefold()
    return _tiers(
        [one for one in users if str(one.get("email") or "").casefold() == want],
        [
            one
            for one in users
            if want
            in (str(one.get("first_name") or "").casefold(), str(one.get("email") or "").partition("@")[0].casefold())
        ],
    )


class _Lookups:
    """What a call's inputs are matched against, read as the person: their repos, a repo's spec files, System
    health's problems, the users and the goal's tracker. Each is read at most once for a call."""

    def __init__(
        self, session: talk_tools.Session, work: works.Work, took: talk_tools.Took, ids: dict[str, str], given: dict
    ) -> None:
        self.session, self.work, self.took, self.ids, self.given = session, work, took, ids, given
        self.repos: list[str] = []
        self.reads: dict[str, Any] = {}

    def refuse(self, tell: str) -> Instead:
        return _refuse(self.took, WHY_INPUT, tell)

    def which(self, what: str, fits: list[str]) -> Instead:
        """What to tell the model when a name fits none or several: nothing was called."""
        if not fits:
            return {"found": 0, "tell": f"No {what} fits that. Ask the person to say it another way."}, False
        return {"found": len(fits), "which": fits[: talk_tools.SUGGESTED]}, False

    async def read(self, path: str) -> tuple[Any, Instead | None]:
        """A route's answer as the person, or what to refuse with when it cannot be read."""
        if path not in self.reads:
            client = self.session.client("planner")
            if client is None:
                return None, _refuse(self.took, WHY_NOT_FOUND, NOT_FOUND)
            try:
                self.reads[path] = await asyncio.to_thread(client.call, self.work, "GET", path, None)
            except remote.Unreachable:
                self.took.failed = NOT_READ
                return None, ({"error": NOT_READ}, True)
            except remote.Refused as err:
                return None, _refuse(self.took, _reason(err), _reason(err))
        return self.reads[path], None

    async def repo(self, value: Any) -> tuple[str | None, Instead | None]:
        """One of the person's repos, by its full name or the part after the owner."""
        said = str(value or "").strip()
        answer, instead = await self.read("/v1/repos")
        if instead is not None or not said:
            return None, instead or self.refuse(NO_REPO)
        names = [str(one.get("name") or "") for one in (answer or {}).get("repos") or []]
        fits = _repo_fits(said, names)
        if len(fits) == 1:
            return fits[0], None
        return None, self.which("repo", fits)

    async def many(self, value: Any) -> tuple[list[str] | None, Instead | None]:
        """Each of the repos a call names, once."""
        found: list[str] = []
        for each in value if isinstance(value, list) else [value]:
            one, instead = await self.repo(each)
            if one is None:
                return None, instead
            if one not in found:
                found.append(one)
        return found, None

    async def spec(self, value: Any) -> tuple[str | None, Instead | None]:
        """A likely spec file of the one repo the call names, found as a goal is found by title."""
        said = str(value or "").strip()
        if len(self.repos) != 1:
            return None, self.refuse("Say which repo the spec is in.")
        owner, _, name = goal_repos.item_repo(self.repos).partition("/")
        answer, instead = await self.read(
            f"/v1/repos/{urllib.parse.quote(owner)}/{urllib.parse.quote(name)}/spec-files"
        )
        if instead is not None or not said:
            return None, instead or self.refuse("Say which spec file you mean.")
        paths = [str(one.get("path") or "") for one in (answer or {}).get("files") or []]
        fits = _spec_fits(said, paths)
        if len(fits) == 1:
            return fits[0], None
        return None, self.which("spec file", fits)

    async def signature(self, value: Any) -> tuple[str | None, Instead | None]:
        """The signature of the System health problem the words say, as the health list holds it."""
        said = str(value or "").strip()
        answer, instead = await self.read("/v1/sysadmin/health")
        if instead is not None or not said:
            return None, instead or self.refuse("Say which problem you mean.")
        problems = [*(answer or {}).get("problems", []), *(answer or {}).get("quiet", [])]
        fits = _problem_fits(said, problems)
        if len(fits) == 1:
            return str(fits[0]["signature"]), None
        return None, self.which("problem", [str(one.get("summary") or one.get("message") or "") for one in fits])

    async def email(self, value: Any) -> tuple[str | None, Instead | None]:
        """The email of the user the words say, by the email or the first name the users list holds."""
        said = str(value or "").strip()
        answer, instead = await self.read("/v1/admin/users")
        if instead is not None or not said:
            return None, instead or self.refuse("Say which person you mean.")
        fits = _person_fits(said, (answer or {}).get("users") or [])
        if len(fits) == 1:
            return str(fits[0]["email"]), None
        return None, self.which("person", [str(one.get("first_name") or one["email"]) for one in fits])

    async def scheme(self) -> str:
        """The tracker an issue key is given: the one the call names, else the goal's, else GitHub, which a goal
        with none uses."""
        named = self.given.get("tracker")
        if isinstance(named, str) and named.strip():
            return named.strip().casefold()
        if "goal" in self.ids:
            answer, _ = await self.read(f"/v1/goals/{urllib.parse.quote(self.ids['goal'], safe='')}")
            return str((answer or {}).get("tracker") or "github")
        return "github"

    async def issues(self, name: str, value: Any) -> tuple[Any, Instead | None]:
        """Issue keys as the planner holds them, with the tracker in front: VL-1523 becomes jira:VL-1523, and a
        number with its repo becomes github:owner/name#12. A name that ends in s takes a list, else one ref."""
        said = value if isinstance(value, list) else [value]
        scheme, refs = await self.scheme(), []
        for each in said:
            text = str(each or "").strip()
            if ":" in text:
                ref = text
            elif ISSUE_KEY.match(text):
                ref = f"{scheme}:{text.upper()}"
            elif ISSUE_OF_REPO.match(text):
                ref = f"{scheme}:{text}"
            elif (found := ISSUE_NUMBER.match(text)) and len(self.repos) == 1:
                ref = f"{scheme}:{goal_repos.item_repo(self.repos)}#{found[1]}"
            elif found:
                return None, self.refuse(f"Say which repo issue {found[1]} is in.")
            else:
                return None, self.refuse(f"{text or 'That'} is not an issue key. Say it as VL-1523 or owner/name#12.")
            refs.append(ref)
        return (refs if name.endswith("s") else refs[0]) if refs else None, None


# Kinds whose values the others are checked against: the repos come first.
FIRST = ("repo", "repos")
# The numbers a path takes by name.
NUMBERED = ("round_no", "finding")
# The path parameters found in a list the person may read, not said.
LISTED = ("signature", "email")


async def _filled(
    lookups: _Lookups, name: str, kind: str, wanted: dict[str, Any], value: Any, hole: bool
) -> tuple[Any, Instead | None]:
    """An input as the route takes it, checked by its kind, or what to refuse the call with. hole: the route's
    path names it, so a problem or a person it names is found in System health or the users list."""
    if hole and name == "signature":
        return await lookups.signature(value)
    if hole and name == "email":
        return await lookups.email(value)
    if kind == "repo":
        found, instead = await lookups.repo(value)
        lookups.repos = [found] if found else lookups.repos
        return found, instead
    if kind == "repos":
        many, instead = await lookups.many(value)
        lookups.repos = many or lookups.repos
        return many, instead
    if kind == "spec":
        return await lookups.spec(value)
    if kind == "issues":
        return await lookups.issues(name, value)
    if kind == AMOUNT:
        return amount(value), None
    if kind == WORDS:
        drafted = lookups.session.__dict__.get("drafted") or ()
        return words(value, DRAFT_MOST if str(value).strip() in drafted else WORDS_MOST), None
    if kind == "choice":
        return _choice(wanted, value), None
    if kind == "number":
        return number(value, whole=hole and name in NUMBERED), None
    if kind == "switch":
        return switch(value), None
    return value, None


async def _query(
    session: talk_tools.Session,
    work: works.Work,
    entry: dict[str, Any],
    given: dict[str, Any],
    took: talk_tools.Took,
    body: bool = False,
    seen: dict[str, dict[str, str]] | None = None,
) -> tuple[str, dict[str, Any], Instead | None]:
    """The path with its holes filled and the query, or the answer to refuse the call with. A goal or a task an
    input takes, or a hole of the path names, is the one the call's `goal` or `task` found. Every other input is
    checked by its kind before any call: a repo, a spec file, an issue key, a problem or a person is found in
    what the person may read. body: the inputs are a change's, kept as they are given and placed by their names.
    seen: gets each goal or task found."""
    takes: dict[str, Any] = entry.get("takes") or {}
    path = route = str(entry["path"])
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
    lookups = _Lookups(session, work, took, ids, given)
    query: dict[str, Any] = {}
    for name in sorted(takes, key=lambda each: _kind_of(takes, each) not in FIRST):
        kind = _kind_of(takes, name)
        if kind in ids:
            query[name] = ids[kind]
        elif name in given:
            value, instead = await _filled(lookups, name, kind, takes[name], given[name], name in holes)
            if instead is not None:
                return path, {}, instead
            if isinstance(value, bool) and not body:
                value = "true" if value else "false"
            usable = (str, int, float, bool, list, dict) if body else (str, int, float)
            if value is None or not isinstance(value, usable):
                return path, {}, _refuse(took, WHY_INPUT, f"The {name} given was not usable.")
            query[name] = value
            # A problem or a person found in a list is a pick, not words to read back.
            if kind in (AMOUNT, WORDS) and not (name in holes and name in LISTED):
                took.carried = (*took.carried, kind)
    for hole in holes:
        if hole in ("goal_id", "task_id"):
            value = ids.get(hole.removesuffix("_id"))
        elif hole in ("owner", "name") and isinstance(query.get("repo"), str):
            value = query["repo"].partition("/")[0 if hole == "owner" else 2]
        else:
            value = query.pop(hole, None)
        if value is None:
            return path, {}, _refuse(took, WHY_INPUT, f"The {hole} is missing.")
        path = path.replace("{" + hole + "}", urllib.parse.quote(str(value), safe=""))
    path_repo = {"owner", "name"} <= holes
    query = {name: value for name, value in query.items() if name not in holes and not (path_repo and name == "repo")}
    if not body:
        return path, query, None
    made = _nested(query)
    if str(entry.get("method")).upper() == "POST" and route in (GOAL_PATH, DRAFT_PATH):
        made, instead = _goal_body(route, made, lookups.repos, took)
        if instead is not None:
            return path, {}, instead
    return path, made, None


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
    drafts = entry.get("path") == DRAFT_PATH and str(entry.get("method")).upper() == "POST"
    path, query, instead = await _query(session, work, entry, given, took, body=drafts)
    if instead is not None:
        return instead
    client = session.client(str(entry.get(talk_catalog.SERVICE) or ""))
    if client is None:
        return _refuse(took, WHY_NOT_FOUND, NOT_FOUND)
    try:
        # The work the conversation holds, never the work in effect.
        if drafts:
            answer = await asyncio.to_thread(client.call, work, str(entry["method"]), path, None, query)
        else:
            answer = await asyncio.to_thread(client.call, work, str(entry["method"]), path, query or None)
    except remote.Unreachable:
        took.failed = NOT_READ
        return {"error": NOT_READ}, True
    except remote.Refused as err:
        return _refuse(took, _reason(err), _reason(err))
    made = fit(answer)
    if entry.get("path") == DRAFT_PATH and isinstance(answer, dict) and isinstance(answer.get("statement"), str):
        # The drafted statement goes to the model whole, and `do` keeps it whole when it is given back.
        whole = plain_words.capped(answer["statement"], DRAFT_MOST)
        note_draft(session, whole)
        made["statement"] = whole
    return made, False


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
# The id of the stand-in command a question of `do` is kept under (`Asked` takes a command).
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
    command = Command(QUESTION, stored.says[:LABEL_MOST] or DO, stored.says or DO)
    return Asked(call, command, {"stored": stored})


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
        refused = _refuse(took, _reason(err), _reason(err))
        if (stored.method, stored.path) == ("POST", GOAL_PATH) and _theirs_to_fix(err):
            return await _with_new_goal(session, console, refused)
        return refused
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
    path, body, instead = await _query(session, work, entry, given, took, body=True, seen=seen)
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
    if entry.get("path") == GOAL_PATH and str(entry.get("method")).upper() == "POST":
        read = {**read, **_goal_read(body)}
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
    first = (
        not entry.get("at_once")
        or bool(took.carried)
        or stored.method == "DELETE"
        or wanted in session.by_words
        or _asks_first(entry, takes, given)
    )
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
# Said to the model beside why a goal was not created.
NEW_GOAL_OPEN = (
    "New goal is open in the console now. Tell the person why the goal was not created, and that New goal is open for "
    "them to create it there."
)
NEW_GOAL_NOT_OPEN = (
    "New goal did not open in the console. Tell the person why the goal was not created, and that they can press New "
    "goal in the menu to create it there."
)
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


async def _show(console: Console, address: str) -> bool | None:
    """Asks the console to open the page at an address: whether it did, or None when it did not say in time."""
    call = f"o-{uuid.uuid4().hex[:12]}"
    waits = console.waits[call] = asyncio.get_running_loop().create_future()
    try:
        await console.send("open", id=call, address=address)
        return bool((await asyncio.wait_for(waits, OPENED_WITHIN)).get("ok"))
    except TimeoutError:
        return None
    finally:
        console.waits.pop(call, None)


async def _with_new_goal(session: talk_tools.Session, console: Console, refused: Instead) -> Instead:
    """The answer to a create the person can fix, with New goal opened for them and the model told so. A console that
    did not list New goal among its pages, as one from before it did, is not asked to open it."""
    pages = session.catalog.entries(session.conversation) if session.catalog is not None else []
    if not any(one.get("address") == NEW_GOAL_PAGE and one.get("may_open", True) for one in pages):
        return refused
    result, failed = refused
    return {**result, "tell": NEW_GOAL_OPEN if await _show(console, NEW_GOAL_PAGE) else NEW_GOAL_NOT_OPEN}, failed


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
    ok = await _show(console, where)
    if ok is None:
        took.failed = WHY_NO_OPENED_WORD
        return {"error": NO_OPENED_WORD}, True
    if not ok:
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
