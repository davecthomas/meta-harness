"""One structured choice per invitation. Only numbers issued in that invitation can name a source or a parent."""

import json
import re
from dataclasses import dataclass, field

from jsonschema import Draft202012Validator

from meta_harness import errors
from meta_harness.chatroom import store, voices
from meta_harness.chatroom.categories import CATEGORIES
from meta_harness.outbound import credentials

NOTE_TYPES = ("discovery", "design choice", "question")
# ai.ask counts UTF-8 bytes of the entire encoded call. Leave room in its
# 8 KiB for the charter, writing rules, instructions, schema and envelope.
CONTEXT_BYTES = 2700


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


@dataclass
class Invitation:
    """The private lookup tables for one answer. For known threads source 1 is always the exact parent."""

    speakers: list[dict]
    seat: int | None
    note: str = ""
    sources: list[dict] = field(default_factory=list)
    matches: list[dict] = field(default_factory=list)
    required: int = 1

    def request(self) -> tuple[str, dict]:
        """Number only records that fit. Keep the parent, root and proposal ahead of optional history."""
        data: dict = {"speakers": self.speakers, "sources": []}
        if self.note:
            data.update(note=excerpt(self.note, 300), matches=[])
        else:
            data.update(seat=self.seat, parent=1)
        # Shorten excerpts together until even a long comparison includes both insights.
        for limit in (240, 120, 60, 30):
            data["sources"] = [_record(row, i, limit) for i, row in enumerate(self.sources[: self.required], 1)]
            if len(json.dumps(_json(data), ensure_ascii=False).encode()) <= CONTEXT_BYTES:
                break
        else:
            raise errors.OutsideError()
        # Reserve room for matching threads even when an attempt has many file events.
        for key, rows, limit in (("sources", self.sources, 240), ("matches", self.matches, 100)):
            budget = CONTEXT_BYTES - 900 if key == "sources" and self.matches else CONTEXT_BYTES
            start = self.required if key == "sources" else 0
            for number, row in enumerate(rows[start:], start + 1):
                data[key].append(_record(row, number, limit))
                if len(json.dumps(_json(data), ensure_ascii=False).encode()) > budget:
                    data[key].pop()
                    del rows[number - 1 :]
                    break
        if not self.sources:
            raise errors.OutsideError()
        return _json(data), self.schema()

    def schema(self) -> dict:
        """A reply cannot open another thread or change the invited seat."""
        properties: dict = {
            "tool": {"enum": ["quiet", "chat_reply"] + (["chat_post"] if self.note else [])},
            "kind": {"enum": list(store.POSTS)},
            "sources": {"type": "array", "items": {"type": "integer"}, "minItems": 1, "uniqueItems": True},
            "parent": {"type": "integer"},
            "ask": {"type": "integer", "enum": list(voices.SEATS)},
            "text": {"type": "string"},
            "why": {"type": "string"},
            "alternative": {"type": "string"},
        }
        if self.note:
            properties.update(
                note_type={"enum": list(NOTE_TYPES)},
                seat={"type": "integer", "enum": list(voices.SEATS)},
                subject={"type": "string"},
                category={"enum": list(CATEGORIES)},
                topic={"type": "string"},
            )
        return {"type": "object", "required": ["tool"], "properties": properties, "additionalProperties": False}

    def read(self, answer: dict) -> dict | None:
        """Reject a malformed choice as a whole. It never buys another attempt or a different tool."""
        if not Draft202012Validator(self.schema()).is_valid(answer):
            raise errors.OutsideError()
        if answer == {"tool": "quiet"}:
            return None
        tool, kind = answer["tool"], answer.get("kind")
        needed = {"tool", "kind", "text", "sources"}
        if kind in ("insight", "proposal"):
            needed.add("why")
        if kind == "proposal":
            needed.add("alternative")
        if self.note:
            needed.update(("seat", "note_type"))
        if tool == "chat_post":
            needed.update(("subject", "category", "topic"))
        elif tool == "chat_reply":
            needed.add("parent")
            if kind == "message" and "ask" in answer:
                needed.add("ask")
        else:
            raise errors.OutsideError()
        if needed != answer.keys():
            raise errors.OutsideError()
        for n in answer["sources"]:
            if type(n) is not int or not 1 <= n <= len(self.sources):
                raise errors.OutsideError()
        seat = answer.get("seat", self.seat)
        if type(seat) is not int or seat not in {s["seat"] for s in self.speakers}:
            raise errors.OutsideError()
        if tool == "chat_reply":
            parent = answer["parent"]
            if type(parent) is not int or not 1 <= parent <= (len(self.matches) if self.note else 1):
                raise errors.OutsideError()
            if self.note and seat not in self.matches[parent - 1]["eligible"]:
                raise errors.OutsideError()
        if self.note and (kind == "message") != (answer["note_type"] == "question"):
            raise errors.OutsideError()
        if "ask" in answer and (type(answer["ask"]) is not int or answer["ask"] == seat):
            raise errors.OutsideError()
        fields = {
            k: v.strip() if isinstance(v, str) else v
            for k, v in answer.items()
            if k not in ("tool", "parent", "sources")
        }
        fields["seat"] = seat
        check_text(fields)
        return fields


def check_text(fields: dict) -> None:
    """Enforce the same limits before and after the writing pass."""
    for key in store.LIMITS.keys() & fields.keys():
        value = fields[key]
        if not value.strip() or len(value) > store.LIMITS[key] or "\0" in value:
            raise errors.OutsideError()
    claim = words(fields["text"])
    if not claim or " ".join(claim) in {"i agree", "agreed", "yes", "same here"}:
        raise errors.OutsideError()
    if fields.get("alternative") and claim == words(fields["alternative"]):
        raise errors.OutsideError()
    if (fields.get("ask") or fields.get("note_type") == "question") and not fields["text"].endswith("?"):
        raise errors.OutsideError()
