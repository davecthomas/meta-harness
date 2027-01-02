"""What Muxxy understood in a spoken conversation (docs/technical-design.md, "Talk with Muxxy").

For each tool call the model makes, and each time the person spoke and Muxxy answered with no tool call, the
planner writes one line: the tool, for `run` the command, the goal or the task it was about as the planner found
it, and how it ended. The console shows each line as it happens, in an `understood` frame, and
`GET /v1/me/talk/log` serves the person's lines by conversation.

A line holds none of the words: no sound, nothing the person said and nothing Muxxy said. It never holds what a
command was given, only whether it was given an amount or words, nor the name the model called a goal or a task
by. Its title is the one on the goal's or the task's own row, and its reason a sentence the planner or the console
wrote for the person.

Lines are kept under the person, in `planner.talk_line`, whose row rule lets each person read only their own
(row_rules.py).
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from psycopg.rows import dict_row

from meta_harness import db, passes
from meta_harness import said as plain_words
from meta_harness.planner import talk_actions, talk_ending, talk_tools
from meta_harness.work import Work

# How a line ended: a command ran, a page opened or a form was filled in; a command came back as a question; the planner or the
# console refused it; a tool failed or the console said nothing in time; a tool answered, or Muxxy replied with
# no tool call; the answer asked the person for more; `find` found nothing.
RAN, ASKED, REFUSED, FAILED, ANSWERED, UNCLEAR = "ran", "asked", "refused", "failed", "answered", "unclear"
MISSED = "missed"
# The tool a kept line may name that the planner no longer offers, and what a line says a command was given:
# an amount or words.
TOOL, AMOUNT, WORDS = "run", talk_actions.AMOUNT, talk_actions.WORDS
# The tool whose empty answer is a miss. Another tool's answer may hold a count of its own called `found`.
FIND = "find"
# The tools a line names. A tool the model made up is named by none.
TOOLS = (
    *(tool.name for tool in talk_tools.TOOLS),
    TOOL,
    talk_actions.TOOL,
    talk_actions.DO,
    talk_actions.OPEN,
    talk_actions.FORM,
    talk_ending.STOP,
)
# How many of a person's conversations the log serves, and the longest reason a line keeps.
CONVERSATIONS, REASON_MOST = 50, 300
# What a person asked about, by the tool that answered, and by the goal's or the task's title once it is known.
TOPICS = {
    "needs": "what needs you",
    "goals": "your goals",
    "goal": "a goal",
    "plan": "a goal's plan",
    "task": "a task",
    # With no kind. With one, the line names the kind, which is its label (_topic).
    "look": "what is new",
    "page": "the page you have open",
    FIND: "what Muxxy can do for you",
}
NAMED = {"goal": "the goal '{}'", "plan": "the plan for '{}'", "task": "the task '{}'"}
# What kind of thing the person said, by the tool that took it. Any other tool answers a question.
KINDS = {
    TOOL: "change",
    talk_actions.DO: "change",
    talk_actions.OPEN: "page",
    talk_actions.FORM: "form",
    talk_ending.STOP: "stop",
}
QUESTION, REPLY = "question", "reply"
# What a line was about in a few words: with the title of a goal or a task beside it, by the tool, and when nothing
# else says, by its kind.
TITLED = {"goal": "Goal", "plan": "Plan", "task": "Task"}
UNNAMED = {
    QUESTION: "A question",
    "change": "A change",
    "page": "A page",
    "form": "A form",
    "stop": "Stop listening",
    REPLY: "Something you said",
}
# The end of a line's sentence, by how it ended.
ENDS = {RAN: "Done.", ASKED: "Asked you first.", UNCLEAR: "Asked you for more.", MISSED: "Found nothing."}
REPLIED = "Understood what you said, and answered it."
STOPPED = "Understood that you were done, and stopped listening."
# The name a failed write is recorded and logged under.
KEEPING = "talk: a line of what Muxxy understood"
COLUMNS = (
    "conversation, at, tool, command, label, about_kind, about_id, about_title, ended, reason, has_amount, "
    "has_words, says"
)


@dataclass(frozen=True)
class Line:
    """One thing Muxxy understood in a conversation, with none of the words."""

    # The conversation, by the id the planner gave it as it started.
    conversation: str
    ended: str
    # The tool the model called, "" for a reply with no tool call; for `run`, the command's id and label; for `look`,
    # the kind of thing as its label.
    tool: str = ""
    command: str = ""
    label: str = ""
    # The goal or the task it was about: "goal" or "task", its id and the title on its own row.
    about_kind: str = ""
    about_id: str = ""
    about_title: str = ""
    # Why it was refused or failed, for the person.
    reason: str = ""
    # Whether the command was given an amount, and words.
    has_amount: bool = False
    has_words: bool = False
    at: datetime = field(default_factory=lambda: datetime.now(UTC))
    # The line in one sentence for the person, made once (_says) and kept with it.
    says: str = ""

    def shown(self) -> dict[str, Any]:
        """The line as the log serves it and the console shows it."""
        return {
            "at": self.at.astimezone(UTC).isoformat(),
            "tool": self.tool,
            "command": self.command,
            "label": self.label,
            "about_kind": self.about_kind,
            "about_id": self.about_id,
            "about_title": self.about_title,
            "ended": self.ended,
            "reason": self.reason,
            "has_amount": self.has_amount,
            "has_words": self.has_words,
            "says": self.says,
            "kind": _kind(self),
            "subject": _subject(self),
        }

    def frame(self, call: str = "") -> dict[str, Any]:
        """The `understood` frame the console is sent as the line is written. call: the id of the tool call it is
        for, which the call's `ask` and `run` frames carry too, "" for a reply with no tool call."""
        return {"type": "understood", "conversation": self.conversation, "call": call, **self.shown()}


def ended(tool: str, result: dict[str, Any], failed: bool, took: talk_tools.Took) -> str:
    """How a call of a tool ended, from what it returned to the model and what the planner made of it."""
    if took.refused:
        return REFUSED
    if failed or took.failed:
        return FAILED
    if result.get("ask"):
        return ASKED
    if any(result.get(done) for done in ("ran", "opened", "filled", "pressed")):
        return RAN
    if result.get("which") or result.get("tell"):
        return UNCLEAR
    if tool == FIND and not result.get("found"):
        return MISSED
    return ANSWERED


def _topic(line: Line) -> str:
    if line.about_title and line.tool in NAMED:
        return NAMED[line.tool].format(line.about_title)
    return line.label or TOPICS.get(line.tool, "")


def _kind(line: Line) -> str:
    """What kind of thing the person said: a question, a change, a page, a form, the end of the conversation, or
    words that Muxxy answered with no tool call. A line with no tool that was not answered is a tool the model
    made up, which a question led to."""
    if not line.tool and line.ended == ANSWERED:
        return REPLY
    return KINDS.get(line.tool, QUESTION)


def _subject(line: Line) -> str:
    """What the line was about in a few words, without the goal's or the task's title, which the line has beside
    it. It is worked out as the line is read, so a line kept before this was written has one too."""
    if line.about_title and line.tool in TITLED:
        return TITLED[line.tool]
    about = line.label.rstrip(".") or TOPICS.get(line.tool, "") or UNNAMED[_kind(line)]
    return about[:1].upper() + about[1:]


def _says(line: Line) -> str:
    """The line in one sentence for the person: what Muxxy understood, and how it ended."""
    if not line.tool and line.ended == ANSWERED:
        return REPLIED
    if line.tool == talk_ending.STOP:
        return STOPPED
    if line.tool == talk_actions.TOOL:
        named = f", '{line.about_title}'" if line.about_title else ""
        asked = f": {line.label.rstrip('.')}{named}" if line.label else ""
        if line.ended == ANSWERED:
            return f"Understood a question{asked}, and answered it."
        what, refused = f"Understood a question{asked}.", "Not answered:"
    elif line.tool == talk_actions.DO:
        named = f", '{line.about_title}'" if line.about_title else ""
        what = f"Understood: {line.label.rstrip('.')}{named}." if line.label else "Understood a change."
        refused = "Not done:"
    elif line.tool == talk_actions.OPEN:
        named = f", '{line.about_title}'" if line.about_title else ""
        what, refused = (
            (f"Understood: {line.label.rstrip('.')}{named}." if line.label else "Understood a page."),
            "Not opened:",
        )
    elif line.tool == talk_actions.FORM:
        if line.ended == ANSWERED:
            return f"Looked at {line.label}."
        what, refused = f"Understood: {line.label}." if line.label else "Understood a form.", "Not done:"
    elif line.tool == TOOL:
        named = f", '{line.about_title}'" if line.about_title else ""
        what, refused = (f"Understood: {line.label}{named}." if line.label else "Understood a command."), "Not run:"
    else:
        about = f" about {_topic(line)}" if line.tool else ""
        if line.ended == ANSWERED:
            return f"Understood a question{about}, and answered it."
        what, refused = f"Understood a question{about}.", "Not answered:"
    if line.ended == REFUSED:
        return f"{what} {refused} {line.reason}".strip()
    if line.ended == FAILED:
        return f"{what} {line.reason}".strip()
    return f"{what} {ENDS.get(line.ended, '')}".strip()


def _made(line: Line) -> Line:
    return replace(line, says=_says(line))


def called(conversation: str, tool: str, result: dict[str, Any], failed: bool, took: talk_tools.Took) -> Line:
    """The line for one tool call: what it returned to the model, and what the planner made of it (took)."""
    how = ended(tool, result, failed, took)
    found = took.found
    return _made(
        Line(
            conversation,
            how,
            tool=tool if tool in TOOLS else "",
            command=took.command,
            label=took.label,
            about_kind=found.kind if found else "",
            about_id=found.id if found else "",
            about_title=found.title if found else "",
            reason=plain_words.capped(took.refused or took.failed, REASON_MOST) if how in (REFUSED, FAILED) else "",
            has_amount=AMOUNT in took.carried,
            has_words=WORDS in took.carried,
        )
    )


def replied(conversation: str) -> Line:
    """The line for a reply with no tool call: the person spoke, and Muxxy answered without one."""
    return _made(Line(conversation, ANSWERED))


def _owner(work: Work) -> str:
    """The person whose lines these are: the one the work is for, "" for work that names nobody."""
    return work.for_user or ""


def _write(work: Work, line: Line) -> None:
    """Writes one line under the person the work is for. The write returns its row, so the row rule holds it
    to a line of that person's own."""
    with db.session(work, autocommit=True) as conn:
        conn.execute(
            f"INSERT INTO planner.talk_line (owner, {COLUMNS}) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (
                _owner(work),
                uuid.UUID(line.conversation),
                line.at,
                line.tool,
                line.command,
                line.label,
                line.about_kind,
                line.about_id,
                line.about_title,
                line.ended,
                line.reason,
                line.has_amount,
                line.has_words,
                line.says,
            ),
        ).fetchone()


async def keep(work: Work, line: Line) -> None:
    """Keeps the line under the person, in a thread. A write that fails is recorded and logged under its own
    name, and the conversation goes on."""
    await passes.part(KEEPING, lambda: asyncio.to_thread(_write, work, line))


def conversations(work: Work, most: int = CONVERSATIONS) -> list[dict[str, Any]]:
    """The person's lines by conversation, newest conversation first and each one's lines in order: their newest
    `most` conversations."""
    owner = _owner(work)
    with db.session(work, autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            "WITH recent AS (SELECT conversation, min(at) AS began FROM planner.talk_line WHERE owner = %s "
            f"GROUP BY conversation ORDER BY began DESC LIMIT %s) SELECT {COLUMNS} FROM planner.talk_line "
            "JOIN recent USING (conversation) WHERE owner = %s ORDER BY recent.began DESC, conversation, id",
            (owner, most, owner),
        ).fetchall()
    found: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        line = Line(**{**row, "conversation": str(row["conversation"])})
        found.setdefault(line.conversation, []).append(line.shown())
    return [{"conversation": conversation, "lines": lines} for conversation, lines in found.items()]
