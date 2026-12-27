"""What a person tells Muxxy to do in a conversation (docs/technical-design.md, "Talk with Muxxy").

The console has one list of commands (console/src/commands.ts): what each button, shortcut and palette entry
runs. When a conversation starts, the console sends the ones a spoken caller can run, and the model gets one
tool, `run`, that names a command by its id. One tool keeps what the model carries on every turn small,
however many commands the console has.

The planner checks every call here before the console sees it. The command is one the console sent. The
person has said something since the last command, so nothing a tool returned can set off a second one. Each
goal or task it is about is one the person can see. A command the console marks as one that asks first, and any
command given an amount or words, comes back to the model as a question: it runs on a second call, the same way,
once the person's own words are a clear yes (talk_yes.py). The console then runs the command as its palette does
and says what happened, and the model is told where the goal or the task stands now and what needs the person
next.

What the planner made of each call is noted in a `talk_tools.Took`, for the line that records what Muxxy
understood (talk_lines.py): the command, what it was about, which of an amount and words it carried, and why
it did not run.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from meta_harness import errors, passes
from meta_harness import said as plain_words
from meta_harness.planner import talk_actions, talk_tools, talk_yes
from meta_harness.planner.talk_actions import NO_AMOUNT, NO_WORDS
from meta_harness.planner.talk_actions import NOT_ASKED as NOT_ASKED
from meta_harness.planner.talk_actions import WAIT as WAIT
from meta_harness.planner.talk_actions import WHY_NOT_ASKED as WHY_NOT_ASKED
from meta_harness.planner.talk_actions import WHY_WAIT as WHY_WAIT

# The tool's name, as the model calls it.
TOOL = "run"
# What a spoken caller can give a command: the goal or the task it is about, an amount in dollars, or words.
ABOUT, AMOUNT, WORDS = ("goal", "task"), talk_actions.AMOUNT, talk_actions.WORDS
GIVES = (*ABOUT, AMOUNT, WORDS)
# The most commands one console may send, and the longest id, label and sentence of one.
MOST, ID_MOST, LABEL_MOST, SAYS_MOST = 300, 64, 80, 300
# How long the console has to say what a command did before the model is told it has not.
RAN_WITHIN = 30.0
# How long the planner waits for the words of an answer, which come a moment after the person stops speaking.
WORDS_WITHIN = 4.0

DESCRIPTION = (
    "Does one thing in Muxxy for the person, as pressing its button does. Call it only when the person asked "
    "for that thing, once for each thing they say. `command` is one of the ids listed below. Give the goal's or "
    "the task's title whenever you know it. A command marked `asks first` comes back as a question, and so does "
    "any command given an amount or words. Ask the person, then call it again the same way once they say yes."
    "\n\n"
)
# Said to the model in place of a run.
ASK = (
    "Not run yet. Ask the person this in one short question, with the amount or the words read back. Call "
    "`run` again the same way only once they say yes."
)
NOT_CLEAR = (
    "Not run. The person's answer was no clear yes. Ask them again in one short question, and tell them to say "
    "yes or no."
)
SAID_NO = "Not run, because the person said no. Say that you left it as it is."
NO_WORD = (
    "The console has not said what happened. Tell the person it may not have run, and that the page shows "
    "where it stands."
)
REFUSED = "The console could not run it and gave no reason. Tell the person to try it on the page."
# Why a call did not run, as the person reads it in what Muxxy understood (talk_lines.py). An error's reason is
# written for the person already, and so is the console's, unless it repeats the words or the amount the command
# was given, which no line may hold.
WHY_NO_COMMAND = "Muxxy chose a command it does not have. Say it another way, or use the page."
WHY_NO = "You said no."
WHY_REFUSED = "The console could not run it. Try it on the page."
WHY_NO_WORD = "The console did not say whether it ran. Check the page to see where it stands."
WHY_BROKE = "Muxxy could not do it. Try again, or use the page."


@dataclass(frozen=True)
class Command:
    """One thing the console can do, as the console told the conversation."""

    id: str
    # Its name and one sentence that says what it does.
    label: str
    says: str
    # What it takes before it can run, and what it may also be given (GIVES).
    takes: tuple[str, ...] = ()
    may: tuple[str, ...] = ()
    # Whether Muxxy asks first, and whether it changes anything. One that opens a page changes nothing.
    asks: bool = False
    changes: bool = True

    @property
    def line(self) -> str:
        """The command as the model reads it in the tool's description."""
        notes = [
            f"takes {', '.join(self.takes)}" if self.takes else "",
            f"may take {', '.join(self.may)}" if self.may else "",
            "asks first" if self.asks else "",
        ]
        return f"{self.id}: {self.label}. {self.says} ({'; '.join(n for n in notes if n) or 'takes nothing'})"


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
    """The console's side of one conversation's commands."""

    # Sends the console one frame: its type, then its fields.
    send: Callable[..., Awaitable[None]]
    # The commands the console said it can run, by id. None: the console sent none, as one from before
    # commands does.
    commands: dict[str, Command] = field(default_factory=dict)
    # Whether the person has said something since the last command was asked or run.
    spoke: bool = False
    # The question the person has yet to answer.
    asked: Asked | None = None
    # Each run the console has yet to answer, by the call's id.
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


def _kinds(value: Any) -> tuple[str, ...] | None:
    """What a command takes, or None when it takes something a spoken caller cannot give."""
    kinds = [str(kind) for kind in value] if isinstance(value, list) else []
    return tuple(kinds) if all(kind in GIVES for kind in kinds) else None


def sent(frame: dict[str, Any]) -> dict[str, Command]:
    """The commands a console's `commands` frame holds, by id. One that takes something a spoken caller cannot
    give, such as an issue of a goal, is left out, and so is one with no id, name or sentence."""
    listed = frame.get("commands")
    found: dict[str, Command] = {}
    for one in listed[:MOST] if isinstance(listed, list) else []:
        if not isinstance(one, dict):
            continue
        name, label, says = (str(one.get(key) or "").strip() for key in ("id", "label", "says"))
        takes = _kinds(one.get("takes"))
        if not name or len(name) > ID_MOST or not label or not says or takes is None:
            continue
        may = tuple(kind for kind in _kinds(one.get("may")) or () if kind not in takes)
        found[name] = Command(
            name,
            label[:LABEL_MOST],
            says[:SAYS_MOST],
            takes,
            may,
            bool(one.get("asks")),
            bool(one.get("changes", True)),
        )
    return found


def schema(commands: dict[str, Command]) -> dict[str, Any]:
    """The `run` tool as the model is told of it: every command by id, with what it does and what it takes."""
    return {
        "name": TOOL,
        "description": DESCRIPTION + "\n".join(command.line for command in commands.values()),
        "input_schema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "enum": list(commands), "description": "The command's id."},
                "goal": {"type": "string", "description": "The goal's title, or the words the person called it by."},
                "task": {"type": "string", "description": "The task's title, or the words the person called it by."},
                "amount": {"type": "number", "description": "Dollars, for a command that takes an amount."},
                "words": {"type": "string", "description": "The person's own words, for a command that takes words."},
            },
            "required": ["command"],
        },
    }


def _repeats(says: str, given: dict[str, Any]) -> bool:
    """Whether the console's sentence repeats the words or the amount a command was given."""
    words, amount = str(given.get(WORDS) or ""), given.get(AMOUNT)
    if words and words.casefold() in says.casefold():
        return True
    forms = {f"{amount:.2f}", f"{amount:g}"} if amount is not None else set()
    return any(re.search(rf"(?<![\d.]){re.escape(form)}(?!\d)", says) for form in forms)


async def _given(
    session: talk_tools.Session, command: Command, given: dict[str, Any]
) -> tuple[dict[str, Any], str, dict[str, Any] | None]:
    """What the console is given to run a command with, the title of what the command is about, and what to
    tell the model when something the command takes is missing or fits several."""
    out: dict[str, Any] = {}
    title = ""
    for kind in ABOUT:
        if kind in command.takes:
            thing, instead = await talk_actions.thing(session, kind, given.get(kind))
            if thing is None:
                return out, title, instead
            out[kind], title = thing["id"], thing["title"]
    for kind, read, missing in ((AMOUNT, talk_actions.amount, NO_AMOUNT), (WORDS, talk_actions.words, NO_WORDS)):
        if kind in command.takes or (kind in command.may and given.get(kind) is not None):
            value = read(given.get(kind))
            if value is None:
                return out, title, {"tell": missing}
            out[kind] = value
    return out, title, None


async def _ran(console: Console, call: str, command: Command, given: dict[str, Any]) -> dict[str, Any] | None:
    """Has the console run a command, and returns what it said happened: None when it said nothing in time."""
    waits = console.waits[call] = asyncio.get_running_loop().create_future()
    try:
        await console.send("run", id=call, command=command.id, given=given)
        return await asyncio.wait_for(waits, RAN_WITHIN)
    except TimeoutError:
        return None
    finally:
        console.waits.pop(call, None)


def ran(console: Console, frame: dict[str, Any]) -> None:
    """Takes the console's word on a command it ran (its `ran` frame): whether it ran, and why not."""
    waits = console.waits.get(str(frame.get("id") or ""))
    if waits is not None and not waits.done():
        waits.set_result(frame)


async def passed_by(console: Console) -> None:
    """Ends a question the person answered without a yes: they spoke, and the model's answer to that ended with
    the command not run (talk_turns.py says which turn is the answer). The console takes the question off the
    screen."""
    asked = console.asked
    if asked is not None and console.spoke:
        console.asked = None
        await console.send("answered", id=asked.id)


def _question(command: Command, given: dict[str, Any], title: str, tell: str) -> dict[str, Any]:
    """What the model is told to ask the person before a command runs."""
    values = {kind: given[kind] for kind in (AMOUNT, WORDS) if kind in given}
    return {"ask": {"does": command.label, "about": title, **values}, "tell": tell}


async def _decide(
    session: talk_tools.Session, console: Console, call: str, given: dict[str, Any], took: talk_tools.Took
) -> tuple[dict[str, Any], bool]:
    command = console.commands.get(str(given.get("command") or ""))
    if command is None:
        took.refused = WHY_NO_COMMAND
        return {
            "error": f"There is no command {str(given.get('command') or '')[:ID_MOST]!r}. Use an id from the list."
        }, True
    took.command, took.label = command.id, command.label
    if not talk_actions.has_spoken(console):
        return talk_actions.unspoken(console, took)
    out, title, instead = await _given(session, command, given)
    # Which of an amount and words the command was given: the fact, never the value.
    took.carried = tuple(kind for kind in (AMOUNT, WORDS) if kind in out)
    if instead is not None:
        return instead, False
    asked = console.asked
    answered = asked is not None and (asked.command.id, asked.given) == (command.id, out)
    answer = await asked.answer() if asked is not None and answered else None
    if not talk_actions.has_spoken(console) or console.asked is not asked:
        # Another call took what the person said while this one was read.
        return talk_actions.unspoken(console, took)
    # What the person said is spent on this command, whether it is asked or run.
    console.spoke = False
    if asked is not None and answer is talk_yes.Answer.UNCLEAR:
        # The question stands, and stays on the screen.
        asked.again()
        return _question(command, out, title, NOT_CLEAR), False
    console.asked = None
    if asked is not None:
        await console.send("answered", id=asked.id)
    if answer is talk_yes.Answer.NO:
        took.refused = WHY_NO
        return {"tell": SAID_NO}, False
    if (command.asks or AMOUNT in out or WORDS in out) and not answered:
        console.asked = Asked(call, command, out)
        await console.send("ask", id=call, command=command.id, given=out, about=title)
        return _question(command, out, title, ASK), False
    said = await _ran(console, call, command, out)
    if said is None:
        took.failed = WHY_NO_WORD
        return {"error": NO_WORD}, True
    if not said.get("ok"):
        refused = plain_words.scrub_detail(str(said.get("says") or REFUSED))[:SAYS_MOST]
        told = bool(said.get("says")) and not _repeats(refused, out)
        took.refused = refused if told else WHY_REFUSED
        return {"error": refused}, True
    done = {"ran" if command.changes else "opened": command.label, **({"about": title} if title else {})}
    return {**done, **await talk_actions.after(session, command.changes, out)}, False


async def run(
    session: talk_tools.Session, console: Console, call: str, given: Any, took: talk_tools.Took | None = None
) -> tuple[dict[str, Any], bool]:
    """A `run` call's result and whether it is an error, as the gateway's `tool_result` takes them. A call that
    cannot run is answered and never raised: the gateway ends a conversation whose call goes unanswered.
    took: where to note what the planner made of the call."""
    taken = given if isinstance(given, dict) else {}
    session.called.append(f"{TOOL} {str(taken.get('command') or '')[:ID_MOST]}")
    took = talk_tools.Took() if took is None else took
    with talk_tools.taking(took):
        try:
            return await passes.run("talk: the run tool", lambda: _decide(session, console, call, taken, took))
        except errors.MuxxyError as err:
            # passes.run logged it. The model is told as an API's caller is, with the internals taken out.
            took.failed = plain_words.scrub_detail(str(err))
            return {"error": took.failed}, True
        except Exception:  # noqa: BLE001 - recorded and logged by passes.run; the conversation goes on
            took.failed = WHY_BROKE
            return {"error": talk_tools.NOT_NOW}, True
