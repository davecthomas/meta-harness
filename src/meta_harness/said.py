"""What Muxxy says to a person about its work: the one place that turns a reason written for the log into words
for the owner.

Workflows, the Task Manager and the planner record why something happened in a sentence written for whoever
reads the log: it may carry a commit hash, a model's id, a code host's API path and the JSON it answered, a
field name or an exception's text. A person needs to know what happened and what comes next, in plain words,
at the length and tone their voice setting asks for (planner/voice.py). `say` gives both: the plain words to
show, and the raw reason, which the console keeps one click away under Details.

The console has the same rules in `console/src/said.ts`, for the reasons it reads from events.
`tests/said_cases.json` holds the cases both must meet, so the two cannot drift apart.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from meta_harness import outside
from meta_harness.planner import voice as voices

# How many words a reason may run to at each level of detail. High keeps every clause, cleaned.
WORDS = {"low": 30, "medium": 50, "high": 120}

# Reasons whose plain words are known: the first pattern that matches the raw reason gives the words.
KNOWN: list[tuple[re.Pattern[str], Callable[[re.Match[str]], str]]] = [
    (
        re.compile(r"required status checks? (?:is|are) expected", re.I),
        lambda m: (
            "GitHub hasn't run this pull request's required checks yet, so it can't merge. "
            "Muxxy starts them again once GitHub Actions is running."
        ),
    ),
    (
        re.compile(r"GitHub Actions is having an outage", re.I),
        lambda m: (
            "GitHub Actions is having an outage, so this pull request's checks haven't started. "
            "Muxxy starts them when GitHub recovers. Nothing is needed from you."
        ),
    ),
]

# Pieces of a log reason a person never needs, each with what takes its place.
_SCRUB: list[tuple[re.Pattern[str], str]] = [
    # A code host's answer: "GitHub PUT /repos/o/r/pulls/9/merge answered 405: {...}".
    (
        re.compile(r"GitHub (?:GET|PUT|POST|PATCH|DELETE) /\S+ answered \d{3}:?\s*(?:\{.*\})?", re.S),
        "GitHub refused it",
    ),
    # JSON bodies.
    (re.compile(r"\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}", re.S), ""),
    # "(mergeable_state blocked)" and the like.
    (re.compile(r"\(\s*[a-z]+(?:_[a-z]+)+ [\w-]+\s*\)"), ""),
    # A bare request line: "GET /repos/o/r/pulls/9".
    (re.compile(r"\b(?:GET|PUT|POST|PATCH|DELETE) /\S+"), ""),
    # A harness profile and model, with the word that leads to it: "by harness:pi-review/claude:claude-opus-5-5".
    (re.compile(r"\s*\b(?:by|on|with|from) [\w.-]+:[\w.-]+/[\w.-]+:[\w.:-]+"), ""),
    (re.compile(r"\s*\b[\w.-]+:[\w.-]+/[\w.-]+:[\w.:-]+"), ""),
    # Commit hashes, with the "at" before them.
    (re.compile(r",?\s*\b(?:at|on|from|to) (?:commit )?[0-9a-f]{7,40}\b"), ""),
    (re.compile(r"\b[0-9a-f]{12,40}\b"), ""),
    # API paths.
    (re.compile(r"\s/(?:repos|v1|api)/\S+"), ""),
    # Exception class names.
    (re.compile(r"\b[A-Z][A-Za-z]+(?:Error|Exception)\b:?\s*"), ""),
    # Task ids.
    (re.compile(r"\bt-[0-9a-f]{8,}\b"), "this task"),
]
_SNAKE = re.compile(r"\b[a-z]+(?:_[a-z]+)+\b")
_CASUAL = [
    ("does not", "doesn't"),
    ("do not", "don't"),
    ("did not", "didn't"),
    ("is not", "isn't"),
    ("are not", "aren't"),
    ("was not", "wasn't"),
    ("has not", "hasn't"),
    ("have not", "haven't"),
    ("cannot", "can't"),
    ("will not", "won't"),
    ("would not", "wouldn't"),
]


@dataclass(frozen=True)
class Said:
    """A reason as a person reads it, and as it was written."""

    text: str
    raw: str

    def as_dict(self) -> dict[str, str]:
        """For an API response."""
        return {"text": self.text, "raw": self.raw}


def _scrub(text: str) -> str:
    """The reason with every piece a person never needs taken out."""
    for pattern, put in _SCRUB:
        text = pattern.sub(put, text)
    text = _SNAKE.sub(lambda m: m.group(0).replace("_", " "), text)
    text = re.sub(r"\(\s*\)", "", text)
    text = re.sub(r"\s+([,.;:])", r"\1", text)
    text = re.sub(r"\b(?:at|on|by|with|from)\s*(?=[;.,]|$)", "", text)
    text = re.sub(r"[,:]\s*(?=[;.]|$)", "", text)
    return re.sub(r"\s{2,}", " ", text).strip(" ;,:")


def _clauses(text: str, detail: str) -> str:
    """The clauses a person reads at this level of detail: the last says where things stand now, so low keeps
    it alone, medium adds the one before, high keeps them all."""
    parts = [p.strip() for p in re.split(r";\s+", text) if p.strip()]
    keep = {"low": 1, "medium": 2}.get(detail, len(parts))
    return "; ".join(parts[-keep:]) if parts else ""


def _words(text: str, most: int) -> str:
    """At most `most` words, cut at a sentence's end where one falls inside."""
    words = text.split()
    if len(words) <= most:
        return text
    cut = " ".join(words[:most])
    end = max(cut.rfind(". "), cut.rfind("? "))
    return cut[: end + 1] if end > len(cut) // 3 else cut.rstrip(",;:") + "…"


def _tone(text: str, tone: str) -> str:
    """Contractions for a casual voice, none for a formal one."""
    for full, short in _CASUAL:
        if tone == "casual":
            text = re.sub(rf"\b{full}\b", short, text)
            text = re.sub(rf"\b{full.capitalize()}\b", short.capitalize(), text)
        elif tone == "formal":
            text = re.sub(rf"\b{short}\b", full, text)
            text = re.sub(rf"\b{short.capitalize()}\b", full.capitalize(), text)
    return text


def _sentence(text: str) -> str:
    """Capitalized, ending in a stop."""
    if not text:
        return text
    text = text[0].upper() + text[1:]
    return text if text[-1] in ".?!…" else text + "."


_OUTSIDE = frozenset(outside.says(system) for system in outside.SYSTEMS)


def say(raw: str | None, voice: dict[str, Any] | None = None) -> Said:
    """The plain words for a reason written for the log, at this voice (planner/voice.py `of`)."""
    raw = (raw or "").strip()
    if not raw:
        return Said("", "")
    chosen = voices.of({"voice": voice or {}})
    if raw in _OUTSIDE:
        # The one sentence about an outside system that is down (outside.says) is written for a person already.
        return Said(_tone(raw, chosen["tone"]), raw)
    for pattern, words in KNOWN:
        found = pattern.search(raw)
        if found:
            return Said(_sentence(_tone(words(found), chosen["tone"])), raw)
    text = _clauses(_scrub(raw), chosen["detail"])
    text = _words(text, WORDS[chosen["detail"]])
    return Said(_sentence(_tone(text, chosen["tone"])), raw)


# Names that keep their capital inside a sentence.
_NAMES = ("GitHub", "Muxxy", "Jira")


def inline(raw: str | None, voice: dict[str, Any] | None = None) -> str:
    """The same words to go inside a sentence, after a name or a title: no capital, no stop."""
    line = say(raw, voice).text.rstrip(".…")
    if line[:1].isupper() and line[1:2].islower() and not line.startswith(_NAMES):
        return line[0].lower() + line[1:]
    return line


# What a reason shown to a person may never hold, whatever its voice: the test of `say` and of every path.
LEAKS = [
    re.compile(r"\b[0-9a-f]{12,40}\b"),
    re.compile(r"/repos/"),
    re.compile(r"[{}]"),
    re.compile(r"\b[a-z]+_[a-z_]+\b"),
    re.compile(r"\b[\w.-]+:[\w.-]+/[\w.-]+:"),
    re.compile(r"\b(?:GET|PUT|POST|PATCH|DELETE) /"),
    re.compile(r"Error\b|Exception\b|Traceback"),
]


def leaks(text: str) -> list[str]:
    """The pieces of text a person should never be shown, empty when it is clean."""
    return [m.group(0) for pattern in LEAKS for m in [pattern.search(text)] if m]
