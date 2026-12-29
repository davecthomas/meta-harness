"""The ADR agent: it writes a post of a thread up as a decision, with the rule for the repo's AGENTS.md
(docs/specs/repo-decisions.md).

It is no architect. It has no seat, and what it writes is a draft for the room's owner to approve (chatroom/drafts.py).
It writes when the decision form asks, and when Muxxy asks because the architects' discussion ended
(decisions.offer). It names a line of the file or a current decision by the number it was given, so it cannot make one
up.
"""

import json
from dataclasses import asdict, dataclass, field
from typing import Any

from jsonschema import Draft202012Validator

from meta_harness import prompts, skill_chain
from meta_harness.chatroom import model, tools
from meta_harness.planner import decisions, repo_rules
from meta_harness.run_service import writing

READY, SETTLE, DECIDED = "ready", "settle", "decided"
# The most characters of each text it writes. The decision's are the planner's (decisions_api.DecisionIn).
LIMITS = {"title": 80, "stands": 600, "why": 300, "rule": 300, "question": 300}
POINTS, POINT = 3, 300
# The most decisions, and the most lines, one decision can go against. The planner takes no more.
AGAINST = 20
# How much of each kind of record one request holds, in bytes as they are sent. With the instructions they stay under
# model.WRITE.max_bytes, which the tests hold them to.
THREAD_BYTES, DECISION_BYTES, FILE_BYTES = 24_000, 14_000, 62_000
# What a record's number and the marks around it add to it.
EACH = 14
# The longest line of the file it is given. A longer one is no sentence, and the planner takes none.
LINE = 2_000


def chain() -> list[skill_chain.Link]:
    """The skills the answer runs, in order: how to weigh and word a decision, how to write the rule, how to say it to a
    person who hasn't read the code, then the plain-language skill, told who reads it and the tone the work in effect
    asks for."""
    reader = prompts.render("adr-reader", tone=writing.tone())
    plain = skill_chain.Step(writing.filed()["plain_skill"], told=reader)
    return ["adr-review", "agents-md-rule", "plain-decision", plain]


def _bytes(record: object) -> int:
    """How long a record is inside a request, whose prompt is itself a string of JSON."""
    return len(json.dumps(json.dumps(record, ensure_ascii=False), ensure_ascii=False).encode())


def _fitting[T](records: list[T], most: int) -> list[T]:
    """The first records that fit in this many bytes."""
    for number, record in enumerate(records):
        most -= _bytes(record) + EACH
        if most < 0:
            return records[:number]
    return records


def _post(entry: dict[str, Any], speakers: dict[int, str], number: int) -> dict[str, Any]:
    """A post as it is quoted: who said it and its words, with no link and no ID."""
    words = {key: entry[key] for key in ("text", "why", "alternative", "evidence", "verdict") if entry.get(key)}
    who = speakers.get(entry["seat"], "an architect") if entry["seat"] else "the owner"
    return {"number": number, "who": who, "kind": entry["kind"], **words}


@dataclass
class Records:
    """What one ask gives the ADR agent, and what each number in its answer stands for.

    thread: every post, oldest first. post: the id of the picked one. changes: the repo's decision that the picked
    proposal replaces already. before: the last answer, when the ask changes it."""

    repo: str
    thread: list[dict[str, Any]]
    post: str
    speakers: dict[int, str]
    standing: decisions.Standing
    note: str = ""
    changes: str | None = None
    before: dict[str, Any] | None = None
    lines: dict[int, str] = field(init=False)
    decided: dict[int, dict[str, Any]] = field(init=False)

    def __post_init__(self) -> None:
        self._picked = next(n for n, entry in enumerate(self.thread) if entry["id"] == self.post)
        said = [line for line in repo_rules.sentences(self.standing.text or "") if len(line) <= LINE]
        self.lines = dict(enumerate(_fitting(said, FILE_BYTES), 1))
        self._lines_left = len(said) - len(self.lines)
        # The one being replaced is always told, however many newer ones there are.
        current = sorted(self.standing.decisions, key=lambda one: one["id"] != self.changes)
        told = _fitting([{k: one[k] for k in ("title", "stands", "rule")} for one in current], DECISION_BYTES)
        self.decided = dict(enumerate(current[: len(told)], 1))
        self._decisions_left = len(current) - len(told)

    def _posts(self) -> tuple[list[dict[str, Any]], int]:
        """The thread as far as it fits: the picked post and the opening one, then the newest."""
        posts = [_post(entry, self.speakers, number) for number, entry in enumerate(self.thread, 1)]
        first = list(dict.fromkeys([self._picked, 0]))
        order = first + [n for n in reversed(range(len(posts))) if n not in first]
        kept = _fitting([posts[n] for n in order], THREAD_BYTES)
        return sorted(kept, key=lambda post: post["number"]), len(posts) - len(kept)

    def request(self) -> prompts.Prompt:
        """The records as the prompt holds them."""
        posts, posts_left = self._posts()
        numbers = {one["id"]: number for number, one in self.decided.items()}
        data: dict[str, Any] = {
            "repo": self.repo,
            "post": self._picked + 1,
            "thread": posts,
            "file": {"name": self.standing.file, "lines": self.lines},
            "decisions": {
                number: {key: one[key] for key in ("title", "stands", "rule")} for number, one in self.decided.items()
            },
            "left_out": {"posts": posts_left, "lines": self._lines_left, "decisions": self._decisions_left},
        }
        if self.changes in numbers:
            data["changes"] = numbers[self.changes]
        if self.before:
            data["before"] = {key: self.before[key] for key in ("title", "stands", "why", "rule", "points")}
        if self.note:
            data["note"] = self.note
        return prompts.render("adr-input", records=json.dumps(data, ensure_ascii=False, separators=(",", ":")))

    def _heading(self, number: int | None) -> str:
        """The heading's own words, or none for a line that is no heading: the rule then goes where it fits."""
        line = self.lines[number] if number else ""
        return line.lstrip("#").strip() if line.startswith("#") else ""

    def read(self, answer: dict[str, Any], *, settles: bool = True) -> dict[str, Any]:
        """The answer with each number turned into what it stands for. Its texts are not checked yet (`write`).
        settles: as for `schema`.

        Raises:
            tools.Rejected: It leaves out a field, or names a number it was not given."""
        if next(Draft202012Validator(schema(settles)).iter_errors(answer), None):
            raise tools.Rejected("fields")
        line, decision, view = answer["said_by_line"], answer["said_by_decision"], answer["view"]
        if view == SETTLE and not answer["question"]:
            raise tools.Rejected("question")
        if view == DECIDED and line is None and decision is None:
            raise tools.Rejected("sources")
        try:
            against = [self.decided[number] for number in dict.fromkeys(answer["against_decisions"][:AGAINST])]
            lines = {number: self.lines[number] for number in dict.fromkeys(answer["against_lines"][:AGAINST])}
            said_by = None
            if view == DECIDED:
                said_by = {"decision": _named(self.decided[decision])} if decision else {"line": self.lines[line or 0]}
            heading = self._heading(answer["heading"])
        except KeyError as err:
            raise tools.Rejected("sources") from err
        replaced = [one for one in self.decided.values() if one["id"] == self.changes]
        return {
            "view": view,
            "question": answer["question"] if view == SETTLE else None,
            **{key: answer[key] for key in ("title", "stands", "why", "rule")},
            "heading": heading,
            "points": answer["points"][:POINTS],
            "said_by": said_by,
            "decisions": [{**_named(one), "replaced": True} for one in replaced]
            + [{**_named(one), "replaced": False} for one in against if one not in replaced],
            "lines": [{"number": number, "text": text} for number, text in lines.items()],
            "file": self.standing.file,
            "unread": self.standing.text is None,
        }


def _named(decision: dict[str, Any]) -> dict[str, Any]:
    return {key: decision[key] for key in ("id", "title", "decided_at")}


def _text(most: int, what: str = "") -> dict[str, Any]:
    """A text field with the limit it is held to: a model cannot keep to a limit it was never told."""
    return {"type": "string", "description": f"{what}At most {most} characters."}


def _maybe(kind: dict[str, Any]) -> dict[str, Any]:
    return {**kind, "type": [kind["type"], "null"]}


_NUMBER = {"type": "integer"}
_NUMBERS = {"type": "array", "items": _NUMBER}
_FIELDS: dict[str, dict[str, Any]] = {
    "points": {"type": "array", "items": _text(POINT), "description": f"At most {POINTS}."},
    "against_decisions": _NUMBERS,
    "against_lines": _NUMBERS,
    "view": {"enum": [READY, SETTLE, DECIDED]},
    "question": _maybe(_text(LIMITS["question"])),
    "said_by_decision": _maybe(_NUMBER),
    "said_by_line": _maybe(_NUMBER),
    **{key: _text(LIMITS[key]) for key in ("title", "stands", "why", "rule")},
    "heading": _maybe(_NUMBER),
}


def schema(settles: bool) -> dict[str, Any]:
    """What an answer must hold. settles: whether it may leave the owner a question to settle first. Every field is
    required, and null says one has no use: a model that writes in the schema's order can skip an optional field and
    never return to it."""
    properties = _FIELDS if settles else {**_FIELDS, "view": {"enum": [READY, DECIDED]}}
    return {"type": "object", "required": list(_FIELDS), "properties": properties, "additionalProperties": False}


async def _checked(text: str, most: int) -> str:
    """The text as it will be kept: redacted, and within its limit after that."""
    checked = str(await model.prepare(text)).strip()
    if not checked or len(checked) > most or "\0" in checked:
        raise tools.Rejected("length")
    return checked


async def write(
    owner: str, role: str, confirmed: str, records: Records, *, settles: bool = True
) -> tuple[dict[str, Any], dict[str, Any]]:
    """One paid call, and the draft it gives with the call that wrote it. confirmed: the models the owner was shown.
    settles: whether it may leave a question open. It may not when Muxxy asks, since nobody is there to answer one.

    Raises:
        tools.Rejected: The answer cannot be used.
        outbound.Blocked: A text could not be redacted.
        And what `model.call` raises."""
    answer, made_by = await model.call(
        model.DECISION,
        model.WRITE,
        owner,
        role,
        records.repo,
        confirmed,
        prompts.render("adr-decision"),
        records.request(),
        schema(settles),
        chain=chain,
    )
    draft = records.read(answer, settles=settles)
    for key in ("title", "rule"):
        draft[key] = " ".join(draft[key].split())
    for key, most in LIMITS.items():
        if draft[key]:
            draft[key] = await _checked(draft[key], most)
        elif key != "question":
            raise tools.Rejected("length")
    draft["points"] = [await _checked(point, POINT) for point in draft["points"]]
    return draft, asdict(made_by)
