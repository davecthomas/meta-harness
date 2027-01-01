# Created by Muxxy in run t-0cfdf34512da:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""How a route says what it does, so Muxxy's voice assistant can match a person's request to it.

A route declares a `Spoken` entry (or `Unspoken`, with a reason) through `route(...)` as its `openapi_extra`. The
words then sit beside the route, and a change to the route changes them. `entries` reads them back from an app,
`register` serves them as `GET /v1/spoken`, and `problems` holds the phrase rules the route test and this module share.
"""

from __future__ import annotations

import enum
import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI
from fastapi.routing import APIRoute

from meta_harness import access_levels
from meta_harness.errors import Fault

KEY = "x-spoken"
MIN_PHRASES, MAX_PHRASES, MAX_PHRASE_LENGTH = 3, 6, 80
# The dependencies that make a route one only services call. Each service defines its own, so they match by name.
SERVICE_DEPENDENCIES = frozenset({"service_only", "service", "worker"})

KINDS = ("goal", "task", "amount", "number", "words", "choice", "switch", "repo", "repos", "spec", "issues")

# What a phrase must not hold: an id, a path with a slash, a link, a branch name.
PATTERNS: dict[str, re.Pattern[str]] = {
    "an id": re.compile(
        r"\b[gt]-[0-9a-f]{12}\b|\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE
    ),
    "a path with a slash": re.compile(r"/|\\"),
    "a link": re.compile(r"\bhttps?\b", re.IGNORECASE),
    "a branch name": re.compile(
        r"\b(?:feat|feature|fix|chore|docs|test|ci|mh|muxxy|task|goal|origin|refs|heads)/|\bbranch\s+\S*[/_]\S*",
        re.IGNORECASE,
    ),
}


class BadEntry(Fault):
    """A spoken entry that is built wrong, which is a mistake in the code that declares it."""


@dataclass(frozen=True)
class Choice:
    """One choice of a `choice` input: the words people use for it and the value the route takes."""

    words: tuple[str, ...]
    value: str


@dataclass(frozen=True)
class Input:
    """What a person can give a route by voice. Build one with a constructor named for its kind."""

    kind: str
    choices: tuple[Choice, ...] = ()

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise BadEntry(f"Unknown input kind {self.kind!r}.", f"Use one of: {', '.join(KINDS)}.")
        if self.kind == "choice" and not self.choices:
            raise BadEntry("A choice input has no choices.", "Give each choice its words and its value.")

    @classmethod
    def goal(cls) -> Input:
        """A goal, found by name or by when it started."""
        return cls("goal")

    @classmethod
    def task(cls) -> Input:
        """A task, found by name or by when it was created."""
        return cls("task")

    @classmethod
    def amount(cls) -> Input:
        """Dollars above zero."""
        return cls("amount")

    @classmethod
    def number(cls) -> Input:
        """A plain number."""
        return cls("number")

    @classmethod
    def words(cls) -> Input:
        """Free words."""
        return cls("words")

    @classmethod
    def choice(cls, *choices: Choice) -> Input:
        """One of a fixed set, each with the words people use for it."""
        return cls("choice", tuple(choices))

    @classmethod
    def switch(cls) -> Input:
        """On or off."""
        return cls("switch")

    @classmethod
    def repo(cls) -> Input:
        """One of the person's repos."""
        return cls("repo")

    @classmethod
    def repos(cls) -> Input:
        """Several of the person's repos."""
        return cls("repos")

    @classmethod
    def spec(cls) -> Input:
        """A specification file in the repo the same call names."""
        return cls("spec")

    @classmethod
    def issues(cls) -> Input:
        """One or more issue keys or numbers, as the person says them."""
        return cls("issues")

    def as_data(self) -> dict[str, Any]:
        """The input as plain data, for the answer and the hash."""
        data: dict[str, Any] = {"kind": self.kind}
        if self.choices:
            data["choices"] = [{"words": list(one.words), "value": one.value} for one in self.choices]
        return data


@dataclass(frozen=True)
class Spoken:
    """What a route does, in words Muxxy can match a request against.

    says: one sentence on what the route does or answers. phrases: three to six things a person would say for it.
    takes: what a person can give it, by the name the route reads it by (`spec.path` points inside the body).
    at_once: a change that runs as soon as it is said. admin: only a sysadmin may call it, checked in the route's own
    code. question: a route that saves nothing though its method is not GET. asks_first: an input name and the values
    of it that ask first even when the entry is `at_once`, such as `end` for an action that ends a task.
    """

    says: str
    phrases: tuple[str, ...]
    takes: dict[str, Input] = field(default_factory=dict)
    at_once: bool = False
    admin: bool = False
    question: bool = False
    asks_first: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in self.asks_first:
            if name not in self.takes:
                raise BadEntry(f"asks_first names {name!r}, which is not in takes.", "Name an input the entry takes.")


class Never(enum.Enum):
    """Why nothing Muxxy says can hold what a closed route holds. These are the only four reasons."""

    TOO_LONG = "Its text is too long to say, such as a diff, a file or a terminal. `open` shows it."
    FORM = "It is a form's own data."
    SETTINGS = "It is the person's own settings."
    PROGRAM = "No page shows it, since only a probe or another program calls it."


@dataclass(frozen=True)
class Unspoken:
    """A route a person can call but should not use by voice. `why` is one sentence for a reader of the code.

    A GET of the planner or the task service also gives one of the two below. tests/test_spoken_routes.py fails one
    that gives neither, unless it is in the test's list of those still to move.

    answered_by: what Muxxy says in its place. It is a kind, by its name in `things.ROWS` (planner/things.py), such as
    `task`, or a `Spoken` route, by its method and its path as declared, such as `GET /v1/tasks/{task_id}/reviews`.
    never: why nothing Muxxy says can take its place.
    """

    why: str
    answered_by: str = ""
    never: Never | None = None

    def __post_init__(self) -> None:
        if self.answered_by and self.never is not None:
            raise BadEntry("A closed route gives both answered_by and never.", "Give the one that is true.")


def route(entry: Spoken | Unspoken) -> dict[str, Any]:
    """The `openapi_extra` of a route, so the entry is part of the route's declaration."""
    return {KEY: entry}


def callable(route: Any) -> bool:  # noqa: A001
    """Whether a person can call the route: it has neither service dependency. The rule is deliberately wide."""
    found: list[Any] = list(route.dependant.dependencies)
    while found:
        one = found.pop()
        if getattr(one.call, "__name__", "") in SERVICE_DEPENDENCIES:
            return False
        found.extend(one.dependencies)
    return True


def api_routes(app: FastAPI) -> list[Any]:
    """Every API route of an app, including those added with `include_router`.

    FastAPI keeps an included router as one item of `app.routes` and resolves its routes, with the prefix and
    dependencies of the inclusion, in `effective_route_contexts`. Such a context has the `path`, `methods`,
    `endpoint`, `openapi_extra` and `dependant` of the route, so a caller reads both kinds the same way.
    """
    found: list[Any] = []
    for one in app.routes:
        if isinstance(one, APIRoute):
            found.append(one)
        else:
            contexts = getattr(one, "effective_route_contexts", None)
            if contexts is not None:
                found.extend(each for each in contexts() if isinstance(each.original_route, APIRoute))
    return found


def _entry_of(route: Any) -> Spoken | Unspoken | None:
    """The entry a route declared, or None."""
    found = (route.openapi_extra or {}).get(KEY)
    return found if isinstance(found, Spoken | Unspoken) else None


def _sysadmins_only(method: str, path: str) -> bool:
    """Whether the table gives the area this request asks for, at the level it needs, to the admin alone."""
    asked = access_levels.asks(method, path)
    if asked is None:
        return False
    area, wanted = asked
    held = [
        role
        for role in access_levels.ROLES
        if access_levels.at_least(access_levels.level(role, area, "", trusted=False), wanted)
    ]
    return held == [access_levels.ADMIN]


def entries(app: FastAPI, service: str) -> list[dict[str, Any]]:
    """The spoken entries of an app's routes, each with the method and path as its id. FastAPI lists the routes of an
    included router in `app.routes`, so they are read here too. An `Unspoken` route and a route with no words are left out."""
    found: list[dict[str, Any]] = []
    for one in api_routes(app):
        entry = _entry_of(one)
        if not isinstance(entry, Spoken):
            continue
        for method in sorted((one.methods or set()) - {"HEAD", "OPTIONS"}):
            found.append(
                {
                    "id": f"{method} {one.path}",
                    "method": method,
                    "path": one.path,
                    "says": entry.says,
                    "phrases": list(entry.phrases),
                    "takes": {name: kind.as_data() for name, kind in entry.takes.items()},
                    "at_once": entry.at_once,
                    "question": entry.question,
                    "asks_first": {name: list(values) for name, values in entry.asks_first.items()},
                    "changes": method != "GET",
                    "admin": entry.admin or _sysadmins_only(method, one.path),
                }
            )
    return sorted(found, key=lambda each: (each["path"], each["method"]))


def hash_of(found: list[dict[str, Any]]) -> str:
    """A hash of the entries: the same for the same entries, different when any word changes."""
    return hashlib.sha256(json.dumps(found, sort_keys=True).encode()).hexdigest()[:16]


def problems(entry: dict[str, Any]) -> list[str]:
    """What is wrong with one entry's words, as sentences. Empty when it passes."""
    found: list[str] = []
    phrases = entry.get("phrases") or []
    if not str(entry.get("says") or "").strip():
        found.append("It has no `says`.")
    if not MIN_PHRASES <= len(phrases) <= MAX_PHRASES:
        found.append(f"It has {len(phrases)} phrases. Give {MIN_PHRASES} to {MAX_PHRASES}.")
    for phrase in phrases:
        if len(phrase) > MAX_PHRASE_LENGTH:
            found.append(f"The phrase {phrase[:20]!r}... is over {MAX_PHRASE_LENGTH} characters.")
        for name, pattern in PATTERNS.items():
            if pattern.search(phrase):
                found.append(f"The phrase {phrase!r} names {name}.")
    return found


def register(app: FastAPI, service: str) -> None:
    """Add `GET /v1/spoken` to an app: `{hash, entries}`. Any caller may read it."""

    @app.get(
        "/v1/spoken",
        openapi_extra=route(
            Unspoken(
                "It lists what Muxxy can do by voice, which a conversation reads when it opens.", never=Never.PROGRAM
            )
        ),
    )
    def spoken() -> dict[str, Any]:
        found = entries(app, service)
        return {"hash": hash_of(found), "entries": found}
