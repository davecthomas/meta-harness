"""One structured choice per invitation. Only numbers issued in that invitation can name a source or a parent."""

import json
import re
from dataclasses import dataclass, field

from meta_harness import call_provenance, errors
from meta_harness.chatroom import store, voices
from meta_harness.chatroom.categories import CATEGORIES
from meta_harness.outbound import credentials

# What Agent Chat calls an update from a run, by the kind of post it became. The room works it out, so no answer can get
# it wrong.
NOTE_TYPES = {"insight": "discovery", "proposal": "design choice"}
# The first choice means silence. Only the second permits an unsolicited post.
SIGNALS = {"note": ["routine", "durable_choice"], "auto": ["repeat", "changes_decision"]}


def _text(key: str) -> dict:
    """A text field with the limit it is cut to: a model cannot keep to a limit it was never told."""
    return {"type": "string", "description": f"At most {store.LIMITS[key]} characters."}


def _or_null(offered: dict) -> dict:
    """The same field, or null for a field the choice leaves out. A list of values takes null as a second branch,
    the one form every provider's structured output takes."""
    if "enum" in offered:
        return {"anyOf": [offered, {"type": "null"}]}
    return {**offered, "type": [offered["type"], "null"]}


# Every field a choice can hold. A turn offers those it can use.
FIELDS: dict[str, dict] = {
    "kind": {"enum": list(store.POSTS)},
    "sources": {"type": "array", "items": {"type": "integer"}, "minItems": 1, "uniqueItems": True},
    "parent": {"type": "integer", "description": "The thread a chat_reply joins. Null for chat_post."},
    "text": _text("text"),
    "why": _text("why"),
    "alternative": _text("alternative"),
    "seat": {"type": "integer", "enum": list(voices.SEATS)},
    "subject": _text("subject"),
    "category": {"enum": list(CATEGORIES)},
    "topic": _text("topic"),
}
LABELS = ("subject", "category", "topic")
# Why an answer can't be used. The log holds this code and none of the answer.
REASONS = ("fields", "length", "question", "sources", "text")
# What an answer says when it adds nothing.
AGREES = {"i agree", "agreed", "yes", "same here"}
# ai.ask counts UTF-8 bytes of the entire encoded call. Leave room under model.TURN.max_bytes for the
# instructions, charter, writing rules, skill chain, schema and envelope.
CONTEXT_BYTES = 2700


class Rejected(errors.OutsideError):
    """The model's answer can't be used. It carries a code for the log and no text for a person."""

    def __init__(self, reason: str) -> None:
        super().__init__()
        # Anything but a listed code could be the model's words.
        self.reason = reason if reason in REASONS else "fields"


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
    automatic: bool = False
    developer: str = ""

    @property
    def turn(self) -> str:
        """A person asking for an answer needs no architecture decision."""
        return "note" if self.note else "auto" if self.automatic else "direct"

    def request(self) -> tuple[str, dict]:
        """Number only records that fit. Keep the parent, root and proposal ahead of optional history. Which model made
        a record, and when, never shortens a record. Optional history gets it last, in the room that is left."""
        data: dict = {"turn": self.turn, "speakers": self.speakers, "sources": []}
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
        # A first name is optional, quoted data. Never let it displace a required record or stand in for a seat.
        name = self.developer.strip()
        if re.fullmatch(r"[^\W\d_]+(?:[ ’'-][^\W\d_]+)*", name) and credentials.redact(name)[0] == name:
            data["developer"] = name
            if not fits():
                del data["developer"]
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
        """Require the signal before the post on unsolicited turns and never ask for one on a direct request.

        A model that writes fields in the schema's order can skip an optional one and never return to it. So no
        field is optional, and null says the choice leaves a field out. It offers only what this turn can use.
        """
        parents = [n for n, match in enumerate(self.matches, 1) if match["eligible"]] if self.note else [1]
        signals = SIGNALS.get(self.turn)
        offered = {"signal": {"enum": signals}} if signals else {}
        tools = (
            (["quiet"] if signals else []) + (["chat_reply"] if parents else []) + (["chat_post"] if self.note else [])
        )
        offered["tool"] = {"enum": tools}
        properties = {**FIELDS, "parent": {**FIELDS["parent"], "enum": parents}}
        if not parents:
            del properties["parent"]
        if self.note:
            properties["kind"] = {"enum": list(NOTE_TYPES)}
        else:
            for key in LABELS:
                del properties[key]
        if self.seat is not None:
            del properties["seat"]
        offered.update({key: _or_null(value) for key, value in properties.items()})
        return {"type": "object", "required": list(offered), "properties": offered, "additionalProperties": False}

    def read(self, answer: dict) -> dict | None:
        """The post an answer makes, with its `sources` and the `parent` it replies to, or None to stay quiet.

        A missing or wrong signal means silence, not a failed call to retry. For a choice worth posting, the room
        still repairs labels, seat and source numbers from the records it offered.

        Raises:
            Rejected: The answer has no text.
        """
        signals = SIGNALS.get(self.turn)
        if answer.get("tool") == "quiet" or (signals and answer.get("signal") != signals[1]):
            return None
        text, why, alternative = (_kept(answer, key) for key in ("text", "why", "alternative"))
        claim = words(text)
        if not claim:
            raise Rejected("text")
        kind = answer.get("kind")
        if signals:
            if not isinstance(kind, str) or not self._adds_choice(kind, claim, why, alternative):
                return None
        elif not why:
            kind = "message"
        elif kind not in ("message", "insight"):
            kind = "proposal" if alternative and words(alternative) != claim else "insight"
        match = self._match(answer) if self.note else None
        if self.note and not match and answer.get("tool") != "chat_post":
            return None
        seats = match["eligible"] if match else [s["seat"] for s in self.speakers]
        seat = self.seat or (answer.get("seat") if answer.get("seat") in seats else seats[0])
        post = {"kind": kind, "text": text, "seat": seat, "sources": self._cited(answer)}
        if signals or kind != "message":
            post["why"] = why
        if kind == "proposal" or (signals and kind == "insight"):
            post["alternative"] = alternative
        if match:
            post["parent"] = answer["parent"]
        elif self.note:
            # The first sentence names a thread the answer gave no subject.
            post["subject"] = _kept(answer, "subject") or excerpt(
                re.split(r"(?<=[.?!])\s", text)[0], store.LIMITS["subject"]
            )
            post["topic"] = _kept(answer, "topic") or None
            post["category"] = answer["category"] if answer.get("category") in CATEGORIES else None
        if self.note:
            post["note_type"] = NOTE_TYPES[kind]
        return post

    def _adds_choice(self, kind: str, claim: list[str], why: str, alternative: str) -> bool:
        """Require the visible post to explain the choice, or what changes it, beyond the model's signal."""
        if kind not in store.POSTS or (self.note and kind == "message"):
            return False
        reason = words(why)
        if len(reason) < 2 or reason == claim or " ".join(claim) in AGREES or " ".join(reason) in AGREES:
            return False
        if self.automatic:
            parent = self.sources[0]
            if reason in (words(parent["text"]), words(parent.get("why") or "")):
                return False
        if kind == "message":
            return True
        other = words(alternative)
        return bool(other) and other not in (claim, reason)

    def _match(self, answer: dict) -> dict | None:
        """A note may join only a listed thread with an eligible seat."""
        number = answer.get("parent") if answer.get("tool") == "chat_reply" else None
        if type(number) is not int or not 1 <= number <= len(self.matches):
            return None
        return self.matches[number - 1] if self.matches[number - 1]["eligible"] else None

    def _cited(self, answer: dict) -> list[int]:
        """The record numbers it cites that were in the request. Source 1 is what the turn is about, so it stands in for
        none."""
        given = answer.get("sources")
        numbers = (
            [n for n in given if type(n) is int and 1 <= n <= len(self.sources)] if isinstance(given, list) else []
        )
        return list(dict.fromkeys(numbers)) or [1]


def _kept(answer: dict, key: str) -> str:
    """A text field as the room keeps it: redacted and cut to its limit, or empty when the answer gives none."""
    value = answer.get(key)
    return excerpt(value.replace("\0", "").strip(), store.LIMITS[key]) if isinstance(value, str) else ""
