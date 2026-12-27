"""One structured choice per invitation. Only numbers issued in that invitation can name a source or a parent."""

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from jsonschema import Draft202012Validator

from meta_harness import call_provenance, errors
from meta_harness.chatroom import store, voices
from meta_harness.chatroom.categories import CATEGORIES
from meta_harness.outbound import credentials

# What Agent Chat calls an update from a run, by the kind of post it became. The room works it out, so no answer can get
# it wrong.
NOTE_TYPES = {"insight": "discovery", "proposal": "design choice", "message": "question"}


def _text(key: str) -> dict:
    """A text field with the limit check_text holds it to: a model cannot keep to a limit it was never told."""
    return {"type": "string", "description": f"At most {store.LIMITS[key]} characters."}


def _or_null(offered: dict) -> dict:
    """The same field, or null for a field the choice leaves out. A list of values takes null as a second branch,
    the one form every provider's structured output takes."""
    if "enum" in offered:
        return {"anyOf": [offered, {"type": "null"}]}
    return {**offered, "type": [offered["type"], "null"]}


def given(answer: dict) -> dict:
    """The fields the model gave a value. Null is how it leaves a field out."""
    return {key: value for key, value in answer.items() if value is not None}


# Every field a choice can hold. A turn offers those it can use.
FIELDS: dict[str, dict] = {
    "tool": {"enum": ["quiet", "chat_reply", "chat_post"]},
    "kind": {"enum": list(store.POSTS)},
    "sources": {"type": "array", "items": {"type": "integer"}, "minItems": 1, "uniqueItems": True},
    "parent": {"type": "integer", "description": "The thread a chat_reply joins. Null for chat_post."},
    "ask": {"type": "integer", "enum": list(voices.SEATS), "description": "A seat a question is for. Else null."},
    "text": _text("text"),
    "why": _text("why"),
    "alternative": _text("alternative"),
    "seat": {"type": "integer", "enum": list(voices.SEATS)},
    "subject": _text("subject"),
    "category": {"enum": list(CATEGORIES)},
    "topic": _text("topic"),
}
LABELS = ("subject", "category", "topic")
# Why an answer was rejected, and what the model is told before its one more try. The log holds the code and none of the
# answer.
REASONS = {
    "fields": "A field your choice needs is missing or has the wrong type.",
    "tool": "Use a tool this turn offers.",
    "kind": "Use a listed kind.",
    "sources": "Cite source numbers from the records.",
    "seat": "Use a seat that may speak here.",
    "parent": "A chat_reply needs a listed parent. A chat_post has none.",
    "category": "Use a listed category.",
    "ask": "Ask another seat, not your own.",
    "length": "A text field is empty or over its limit.",
    "agreement": "Add a point. Don't only agree.",
    "alternative": "The alternative must differ from the text.",
    "question": "End a question with a question mark.",
}
# ai.ask counts UTF-8 bytes of the entire encoded call. Leave room under model.TURN.max_bytes for the
# instructions, charter, writing rules, skill chain, schema and envelope.
CONTEXT_BYTES = 2700


class Rejected(errors.OutsideError):
    """The model's answer breaks a rule of the room. It carries a code for the log and no text for a person."""

    def __init__(self, reason: str, missing: Iterable[str] = ()) -> None:
        super().__init__()
        # Anything but a listed code could be the model's words.
        self.reason = reason if reason in REASONS else "fields"
        # The needed fields the answer left out, by the room's own names for them.
        self.missing = tuple(sorted(set(missing) & FIELDS.keys()))

    @property
    def logged(self) -> str:
        """The reason for the log, with the needed fields the answer left out."""
        return self.reason + (": " + ", ".join(self.missing) if self.missing else "")


def _json(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def naming(offered: dict) -> tuple[str, dict]:
    """Give a speaker no history or identity, just the options still open."""
    if not all(offered.values()):
        raise errors.SettingError()
    return _json(offered), {
        "type": "object",
        "properties": {k: {"type": "array", "items": {"type": "string", "enum": v}} for k, v in offered.items()},
        "additionalProperties": False,
        "required": list(offered),
    }


def again(records: str, wrong: Rejected) -> str:
    """The same records, with what was wrong with the last answer."""
    told = " ".join((REASONS[wrong.reason], *(f"Give {name}." for name in wrong.missing)))
    return _json({**json.loads(records), "rejected": told})


def words(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


def excerpt(text: str, limit: int) -> str:
    """Redact the full value before a cut could conceal a credential from the scanner."""
    clean = credentials.redact(text)[0]
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


def _record(row: dict, number: int, limit: int) -> dict:
    """Project only the words and attribution the seat can quote, never a link it could follow."""
    result: dict = {"number": number}
    for key in (
        "kind",
        "text",
        "why",
        "alternative",
        "subject",
        "topic",
        "category",
        "note_type",
        "verdict",
        "role",
        "path",
        "evidence",
    ):
        if row.get("parent_id") and key in ("subject", "topic", "category"):
            continue
        if row.get(key):
            result[key] = excerpt(row[key], limit)
    for key in ("seat", "eligible"):
        if key in row:
            result[key] = row[key]
    return result


def _made(row: dict) -> dict:
    """Which model made a record, and when, as far as its call says: the run's call for evidence, and the architect's
    own call for a post."""
    call = row.get("provenance") or call_provenance.shown(row.get("call") or (row.get("source") or {}).get("made_by"))
    return {key: call[key] for key in ("model_version", "at") if call and call[key]}


@dataclass
class Invitation:
    """The private lookup tables for one answer. For known threads source 1 is always the exact parent."""

    speakers: list[dict]
    # None leaves the choice of speaker to the model.
    seat: int | None
    note: str = ""
    sources: list[dict] = field(default_factory=list)
    matches: list[dict] = field(default_factory=list)
    required: int = 1
    # The post before this one is owed a reply, so the speaker can't stay quiet.
    owed: bool = False

    def request(self) -> tuple[str, dict]:
        """Number only records that fit. Keep the parent, root and proposal ahead of optional history. Which model made
        a record, and when, never shortens a record. Optional history gets it last, in the room that is left."""
        data: dict = {"speakers": self.speakers, "sources": []}
        if self.note:
            data.update(note=excerpt(self.note, 300), matches=[])
        else:
            data.update({"parent": 1} if self.seat is None else {"seat": self.seat, "parent": 1})

        def fits(budget: int = CONTEXT_BYTES) -> bool:
            return len(json.dumps(_json(data), ensure_ascii=False).encode()) <= budget

        def name_calls(start: int) -> None:
            for record, row in list(zip(data["sources"], self.sources))[start:]:
                made = _made(row)
                record.update(made)
                if not fits():
                    for key in made:
                        del record[key]

        # Shorten excerpts together until even a long comparison includes both insights.
        for limit in (240, 120, 60, 30):
            data["sources"] = [_record(row, i, limit) for i, row in enumerate(self.sources[: self.required], 1)]
            if fits():
                break
        else:
            raise errors.OutsideError()
        name_calls(0)
        # Reserve room for matching threads even when an attempt has many file events.
        for key, rows, limit in (("sources", self.sources, 240), ("matches", self.matches, 100)):
            budget = CONTEXT_BYTES - 900 if key == "sources" and self.matches else CONTEXT_BYTES
            start = self.required if key == "sources" else 0
            for number, row in enumerate(rows[start:], start + 1):
                data[key].append(_record(row, number, limit))
                if not fits(budget):
                    data[key].pop()
                    del rows[number - 1 :]
                    break
        if not self.sources:
            raise errors.OutsideError()
        name_calls(self.required)
        return _json(data), self.schema()

    def schema(self) -> dict:
        """What the model is offered: every field required, and every field but the tool also null.

        A model that writes fields in the schema's order can skip an optional one and never return to it. So no
        field is optional, and null says the choice leaves a field out.
        """
        offered = {key: value if key == "tool" else _or_null(value) for key, value in self._rules().items()}
        return {"type": "object", "required": list(offered), "properties": offered, "additionalProperties": False}

    def _rules(self) -> dict:
        """Only what can be valid this turn. A reply cannot open another thread or change the invited seat."""
        parents = [n for n, match in enumerate(self.matches, 1) if match["eligible"]] if self.note else [1]
        tools = (
            ([] if self.owed else ["quiet"])
            + (["chat_reply"] if parents else [])
            + (["chat_post"] if self.note else [])
        )
        properties = {**FIELDS, "tool": {"enum": tools}, "parent": {**FIELDS["parent"], "enum": parents}}
        if not parents:
            del properties["parent"]
        if not self.note:
            for key in LABELS:
                del properties[key]
        if self.seat is not None:
            del properties["seat"]
        return properties

    def _needed(self, tool: object, kind: object) -> set[str]:
        """The fields this choice can't do without."""
        if tool == "quiet":
            return {"tool"}
        needed = {"tool", "kind", "text", "sources"}
        if kind in ("insight", "proposal"):
            needed.add("why")
        if kind == "proposal":
            needed.add("alternative")
        if self.seat is None:
            needed.add("seat")
        return needed | ({"parent"} if tool == "chat_reply" else set(LABELS))

    def read(self, answer: dict) -> dict | None:
        """Drop fields the choice has no use for, then reject any other mistake as a whole.

        A parent on a new thread leaves the destination in doubt, so that is a mistake too. A null field is a field left
        out.
        """
        answer = given(answer)
        tool, kind = answer.get("tool"), answer.get("kind")
        if answer.keys() - FIELDS.keys():
            raise Rejected("fields")
        if tool == "chat_post" and "parent" in answer:
            raise Rejected("parent")
        needed = self._needed(tool, kind)
        used = needed | ({"ask"} if tool == "chat_reply" and kind == "message" else set())
        answer = {k: v for k, v in answer.items() if k in used}
        rules = {"type": "object", "required": ["tool"], "properties": self._rules(), "additionalProperties": False}
        if wrong := next(Draft202012Validator(rules).iter_errors(answer), None):
            raise Rejected(str(wrong.path[0]) if wrong.path else "fields")
        if missing := needed - answer.keys():
            raise Rejected("fields", missing)
        if tool == "quiet":
            return None
        for n in answer["sources"]:
            if type(n) is not int or not 1 <= n <= len(self.sources):
                raise Rejected("sources")
        seat = answer.get("seat", self.seat)
        if type(seat) is not int or seat not in {s["seat"] for s in self.speakers}:
            raise Rejected("seat")
        if tool == "chat_reply":
            parent = answer["parent"]
            if type(parent) is not int:
                raise Rejected("parent")
            if self.note and seat not in self.matches[parent - 1]["eligible"]:
                raise Rejected("seat")
        if "ask" in answer and (type(answer["ask"]) is not int or answer["ask"] == seat):
            raise Rejected("ask")
        fields = {
            k: v.strip() if isinstance(v, str) else v
            for k, v in answer.items()
            if k not in ("tool", "parent", "sources")
        }
        fields["seat"] = seat
        if self.note:
            fields["note_type"] = NOTE_TYPES[fields["kind"]]
        check_text(fields)
        return fields


def check_text(fields: dict) -> None:
    """Enforce the same limits before and after the writing pass."""
    for key in store.LIMITS.keys() & fields.keys():
        value = fields[key]
        if not value.strip() or len(value) > store.LIMITS[key] or "\0" in value:
            raise Rejected("length")
    claim = words(fields["text"])
    if not claim or " ".join(claim) in {"i agree", "agreed", "yes", "same here"}:
        raise Rejected("agreement")
    if fields.get("alternative") and claim == words(fields["alternative"]):
        raise Rejected("alternative")
    if (fields.get("ask") or fields.get("note_type") == "question") and not fields["text"].endswith("?"):
        raise Rejected("question")
