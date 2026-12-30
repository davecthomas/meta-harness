# Created by Muxxy in run t-d340391b453a:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""What Muxxy matches a spoken request against (docs/specs/voice-find.md).

The catalog holds the spoken entries of the planner's own routes and of the task, scheduler and event services, a
conversation's own pages, and a vector for each phrase. The settings of the `talk_find` job are in
config/planner.json.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from meta_harness import ai, fallback
from meta_harness.config import ai_models
from meta_harness.work import Work

log = logging.getLogger("meta_harness.planner.talk")

# How long a service's entries are kept before a conversation that opens reads them again.
FRESH_SECONDS = 300.0
JOB = "talk_find"
# The key that says which service an entry came from, and its value for a conversation's own page.
SERVICE, PAGE = "service", "page"

DEFAULT_CUTOFF = 0.4
DEFAULT_MOST = 5
FIX = "Set talk_find.{} in config/planner.json to a usable value, or remove it to keep {}, then restart the service"


@dataclass(frozen=True)
class Settings:
    """How close a phrase must be to a request, and how many matches are kept."""

    cutoff: float
    most: int


def _cutoff(raw: Any) -> float:
    rule = "a number from 0 to 1"
    if raw is None:
        return DEFAULT_CUTOFF
    if isinstance(raw, bool) or not isinstance(raw, int | float) or not math.isfinite(raw) or not 0 <= raw <= 1:
        return fallback.defaulted(
            "talk_find.cutoff",
            str(raw),
            DEFAULT_CUTOFF,
            rule,
            place="config:talk_find.cutoff",
            fix=FIX.format("cutoff", DEFAULT_CUTOFF),
        )
    return float(raw)


def _most(raw: Any) -> int:
    rule = "a whole number, 1 or more"
    if raw is None:
        return DEFAULT_MOST
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        return fallback.defaulted(
            "talk_find.most",
            str(raw),
            DEFAULT_MOST,
            rule,
            place="config:talk_find.most",
            fix=FIX.format("most", DEFAULT_MOST),
        )
    return raw


def settings() -> Settings:
    """`cutoff` and `most` from the file's `talk_find` key. A bad value falls back and is logged."""
    section = ai_models.planner_file().get("talk_find")
    section = section if isinstance(section, dict) else {}
    return Settings(cutoff=_cutoff(section.get("cutoff")), most=_most(section.get("most")))


def check_settings() -> None:
    """Reads the settings at startup, so a bad value is logged then."""
    settings()


def model() -> str:
    """The model that turns phrases into vectors, <engine>:<model>. "" when none is chosen: a request is then matched
    by its words."""
    chosen = ai_models.with_model(JOB, ai_models.planner_file().get(JOB) or {})
    engine, name = str(chosen.get("engine") or ""), str(chosen.get("model") or "")
    return f"{engine}:{name}" if name and engine != "none" else ""


# What a console's `pages` frame is cut to: pages, phrases of a page, characters of a phrase, and of the other texts.
PAGES_MOST, PHRASES_MOST, PHRASE_CHARS, TEXT_CHARS = 300, 6, 80, 300


def pages_sent(frame: dict[str, Any]) -> list[dict[str, Any]]:
    """The page entries a console's `pages` frame holds, cut to the limits. A page with no id, sentence or address
    is left out, and so is one that is not a dict."""
    listed = frame.get("pages")
    found: list[dict[str, Any]] = []
    for one in listed if isinstance(listed, list) else []:
        if not isinstance(one, dict):
            continue
        name, says, address = (str(one.get(key) or "").strip() for key in ("id", "says", "address"))
        if not name or not says or not address:
            continue
        phrases = [str(each).strip()[:PHRASE_CHARS] for each in one.get("phrases") or [] if str(each).strip()]
        found.append(
            {
                "id": name[:TEXT_CHARS],
                "kind": PAGE,
                "label": str(one.get("label") or "").strip()[:TEXT_CHARS],
                "says": says[:TEXT_CHARS],
                "phrases": phrases[:PHRASES_MOST],
                "address": address[:TEXT_CHARS],
                "may_open": bool(one.get("may_open", True)),
                **({"takes": one["takes"]} if isinstance(one.get("takes"), dict) else {}),
            }
        )
        if len(found) == PAGES_MOST:
            break
    return found


def said(phrase: str) -> str:
    """A phrase as it is embedded: `{goal}` and `{task}` read as "this goal" and "this task"."""
    return phrase.replace("{goal}", "this goal").replace("{task}", "this task")


def phrases_of(entry: dict[str, Any]) -> list[str]:
    """The texts of an entry's phrases, as they are embedded."""
    return [said(str(each)) for each in entry.get("phrases") or []]


@dataclass(frozen=True)
class _Copy:
    """One service's entries as last read, and when."""

    hash: str
    entries: list[dict[str, Any]]
    read_at: float


class Catalog:
    """Every spoken entry a conversation can find, and the vectors of their phrases, kept in memory."""

    def __init__(self, sources: dict[str, Callable[[], dict[str, Any]]], clock: Callable[[], float] = time.monotonic):
        """sources: each service's name and the call that reads its `{hash, entries}`."""
        self._sources = sources
        self._clock = clock
        self._copies: dict[str, _Copy] = {}
        self._pages: dict[str, list[dict[str, Any]]] = {}
        # One vector for each phrase text and model.
        self._vectors: dict[tuple[str, str], list[float]] = {}
        self._lock = threading.Lock()

    def refresh(self) -> None:
        """Reads again each service whose copy is more than five minutes old. An unchanged hash keeps the copy's
        vectors. A service that cannot be read keeps its last entries, and one with none is left out and logged."""
        for name, read in self._sources.items():
            with self._lock:
                copy = self._copies.get(name)
            if copy is not None and self._clock() - copy.read_at <= FRESH_SECONDS:
                continue
            try:
                answer = read()
                # Each entry remembers its service, so a call to it goes to that service's client.
                entries = [
                    {**one, SERVICE: name} for one in answer["entries"] if isinstance(one, dict) and one.get("id")
                ]
                found = _Copy(str(answer.get("hash") or ""), entries, self._clock())
            except Exception as err:  # noqa: BLE001 - a service that cannot be read must not stop a conversation
                log.warning(
                    "talk: could not read the spoken routes of the %s service, so %s: %s: %s",
                    name,
                    "its last ones are kept" if copy else "its routes are left out",
                    type(err).__name__,
                    err,
                    extra={"problem": "outside"},
                )
                if copy is not None:
                    with self._lock:
                        self._copies[name] = replace(copy, read_at=self._clock())
                continue
            with self._lock:
                self._copies[name] = replace(copy, read_at=found.read_at) if copy and copy.hash == found.hash else found
        self._forget()

    def entries(self, conversation: str = "") -> list[dict[str, Any]]:
        """Every service's entries, then the pages of this conversation alone."""
        with self._lock:
            return self._unlocked(conversation)

    def set_pages(self, conversation: str, pages: list[dict[str, Any]]) -> None:
        """The conversation's own pages: matched only in that conversation."""
        with self._lock:
            self._pages[conversation] = [{**page, SERVICE: PAGE} for page in pages]
        self._forget()

    def pages(self, conversation: str) -> list[dict[str, Any]]:
        """The pages of this conversation alone."""
        with self._lock:
            return list(self._pages.get(conversation, []))

    def drop_pages(self, conversation: str) -> None:
        """Drops a conversation's pages and the vectors of their phrases, as it ends."""
        with self._lock:
            self._pages.pop(conversation, None)
        self._forget()

    def _forget(self) -> None:
        """Drops the vector of each phrase no entry holds any more."""
        with self._lock:
            every = [one for copy in self._copies.values() for one in copy.entries]
            every += [page for pages in self._pages.values() for page in pages]
            held = {text for one in every for text in phrases_of(one)}
            for key in [key for key in self._vectors if key[1] not in held]:
                del self._vectors[key]

    async def embed(self, chosen: str, conversation: str = "") -> None:
        """Gives each phrase seen for the first time its vector, as the deployment's own work.

        Raises:
            errors.MuxxyError: The embedding call failed (ai.embed).
        """
        with self._lock:
            texts = sorted({t for one in self._unlocked(conversation) for t in phrases_of(one)})
            new = [t for t in texts if (chosen, t) not in self._vectors]
        if not new:
            return
        vectors = await ai.embed(Work.for_deployment("talk: the phrases Muxxy matches"), JOB, chosen, new)
        with self._lock:
            self._vectors.update({(chosen, text): vector for text, vector in zip(new, vectors, strict=True)})

    def _unlocked(self, conversation: str) -> list[dict[str, Any]]:
        found = [one for copy in self._copies.values() for one in copy.entries]
        return [*found, *self._pages.get(conversation, [])]

    def vector(self, chosen: str, text: str) -> list[float] | None:
        """The vector of a phrase's text under a model, None when it has none."""
        with self._lock:
            return self._vectors.get((chosen, text))
