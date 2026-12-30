"""The page a person has open in the console, as a spoken conversation knows it (docs/technical-design.md, "Talk with
Muxxy").

The console lists the pages it can open in its `pages` frame (talk_catalog.pages_sent). Each has an address pattern: a
path with `:goal` or `:task` in place of an id, which may end in `?tab=<id>`. This module is the one place that reads
those patterns, both ways: `filled` gives the address of a page to open, and `read` finds the ids in the address of a
page that is open. `at` turns a `page` frame into the record of the open page (`Open`).

It holds the patterns and the record, and calls nothing.
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass
from typing import Any

# The longest id of a goal or a task, and the longest other text, that a `page` frame may give.
ID_MOST, TEXT_MOST = 64, 300
_HOLE = re.compile(r":(goal|task)\b")
# What an id is made of. An id goes into a service's path, so text that is anything else is no id.
_ID = re.compile(r"[\w-]+")


@dataclass(frozen=True)
class Open:
    """The page the person has open: its name and what it shows, in the console's words, and the ids of the goal and the
    task on it. Each is "" when the page has none, and all are "" until the console says which page is open."""

    label: str = ""
    says: str = ""
    goal: str = ""
    task: str = ""


def holes(pattern: str) -> list[str]:
    """What a page's address takes: `goal`, `task`, both or neither, each once."""
    return list(dict.fromkeys(_HOLE.findall(pattern)))


def filled(pattern: str, about: dict[str, str]) -> str:
    """The address of a page to open. about: the id for each of the pattern's holes."""
    return _HOLE.sub(lambda hole: urllib.parse.quote(about[hole.group(1)], safe=""), pattern)


def _parts(address: str) -> tuple[str, str]:
    """An address's path, and its tab or ""."""
    path, _, query = address.partition("?")
    return path.rstrip("/") or "/", urllib.parse.parse_qs(query).get("tab", [""])[0]


def read(pattern: str, address: str) -> dict[str, str] | None:
    """The id in each of the pattern's holes at an address, or None when the address is not that page's. A pattern with
    no tab fits every tab of its page."""
    (path, tab), (its_path, its_tab) = _parts(pattern), _parts(address)
    wanted, given = path.split("/"), its_path.split("/")
    if (tab and tab != its_tab) or len(wanted) != len(given):
        return None
    found: dict[str, str] = {}
    for part, value in zip(wanted, given, strict=True):
        if hole := _HOLE.fullmatch(part):
            found[hole.group(1)] = _id(urllib.parse.unquote(value))
        elif part != value:
            return None
    return found


def _id(value: Any) -> str:
    """An id a frame gives, cut to the most, or "" for a value that is no id."""
    text = _text(value)[:ID_MOST]
    return text if _ID.fullmatch(text) else ""


def _text(value: Any) -> str:
    return value.strip()[:TEXT_MOST] if isinstance(value, str) else ""


def at(frame: dict[str, Any], pages: list[dict[str, Any]]) -> Open:
    """The page a `page` frame says is open. pages: the conversation's page entries.

    The entry is the one whose address fits the frame's, with the fewest holes, so New goal is no goal's page, and the
    open tab's own before its page's. When none fits, or an older console gave no address, the record holds the
    frame's title and the ids the frame itself names."""
    address, title = _text(frame.get("address")), _text(frame.get("title"))
    fits = [(one, ids) for one in pages if address and (ids := read(str(one["address"]), address)) is not None]
    if not fits:
        return Open(title, "", _id(frame.get("goal")), _id(frame.get("task")))
    one, ids = min(fits, key=lambda fit: (len(fit[1]), not _parts(str(fit[0]["address"]))[1]))
    return Open(_text(one.get("label")) or title, _text(one.get("says")), ids.get("goal", ""), ids.get("task", ""))
