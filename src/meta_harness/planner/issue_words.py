# Created by Muxxy in run t-2cbb55befe00:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Finding one of a goal's issues from free words, such as "issue 12 in the web app" or "the export button issue".

The issues searched are the ones the goal's Work tab lists (`store.links`, which leaves out an issue that left the
goal, as `membership` records it). A ref matches by its number or key as said, and an issue by its title. A name
that fits none or several is refused with the issues that fit, so the person can say it again.
"""

import asyncio
import re

from pydantic import BaseModel, Field

from meta_harness import db, errors, work
from meta_harness.planner import splits, store


class Named(BaseModel):
    """The body of a route that acts on one of a goal's issues: its `ref` as the console sends it, or `words`
    that name it. A route given both uses `ref`."""

    ref: str | None = Field(default=None, min_length=1, max_length=300)
    words: str | None = Field(default=None, max_length=300)


# Words that say "issue" or point at it, and carry no part of its title.
FILLER = frozenset(
    [
        *("a", "an", "the", "this", "that", "issue", "issues", "ticket", "number", "no"),
        *("in", "on", "of", "for", "to", "please", "it", "its", "my", "our", "goal"),
        *("run", "retry", "split", "fix", "draft", "undo", "again", "anyway"),
    ]
)
# The most issues a reason names, so a goal with many does not fill it.
MOST_LISTED = 8


def _tokens(text: str) -> list[str]:
    """The lowercase words and numbers of a text, with each mark between them dropped."""
    return re.findall(r"[a-z0-9]+", text.casefold())


def _has(sentence: list[str], phrase: list[str]) -> bool:
    """Whether the phrase's tokens appear together, in order, among the sentence's."""
    n = len(phrase)
    return n > 0 and any(sentence[i : i + n] == phrase for i in range(len(sentence) - n + 1))


def _number(ref: str) -> str:
    """The digits an issue ends in: 12 for github:o/r#12, 1531 for jira:VL-1531."""
    found = re.search(r"(\d+)$", ref)
    return found.group(1) if found else ""


def _named(link: dict) -> str:
    return f"{splits.short(link['ref'])} {link.get('title') or ''}".strip()


def _listed(links: list[dict]) -> str:
    shown = [_named(link) for link in links[:MOST_LISTED]]
    more = len(links) - len(shown)
    return "; ".join(shown) + (f"; and {more} more" if more > 0 else "")


def _by_ref(said: list[str], links: list[dict]) -> list[dict]:
    """The issues whose number or key the words say, narrowed by the repo they name when several fit."""
    found = [
        link
        for link in links
        if _has(said, _tokens(splits.short(link["ref"]))) or (_number(link["ref"]) and _number(link["ref"]) in said)
    ]
    if len(found) > 1:
        # "issue 12 in the web app": the repo's name tells two issues with one number apart.
        in_repo = [one for one in found if _has(said, _tokens((one.get("repo") or "").rsplit("/", 1)[-1]))]
        return in_repo or found
    return found


def _by_title(said: list[str], links: list[dict]) -> list[dict]:
    """The issues whose title holds every word the person said, or sits whole inside what they said."""
    wanted = [word for word in said if word not in FILLER]
    found = []
    for link in links:
        title = _tokens(link.get("title") or "")
        if title and (_has(said, title) or (wanted and set(wanted) <= set(title))):
            found.append(link)
    if len(found) > 1:
        exact = [one for one in found if _tokens(one.get("title") or "") == wanted]
        return exact or found
    return found


def pick(words: str, links: list[dict]) -> dict:
    """The one of these issue links the words name.

    Raises:
        errors.YoursToFix: The words fit no issue, or fit several. The reason lists the issues that fit.
    """
    said = _tokens(words)
    found = _by_ref(said, links) or _by_title(said, links)
    if len(found) == 1:
        return found[0]
    if found:
        raise errors.YoursToFix(
            f"More than one issue of this goal fits {words!r}: {_listed(found)}.",
            "Say its number or more of its title.",
        )
    raise errors.YoursToFix(
        f"No issue of this goal fits {words!r}." + (f" Its issues are: {_listed(links)}." if links else ""),
        "Say an issue's number or title as the Work tab shows it.",
    )


async def ref_of(goal_id: str, ref: str | None, words: str | None) -> str:
    """The ref a route acts on: `ref` when given, even beside `words`; else the issue `words` names.

    Without a ref, whoever asks must be able to change the goal before anything else is said, so a person who may
    only read it is refused as every write refuses them, and learns nothing of its issues. With a ref, the route
    checks that itself.

    Raises:
        NotFound: They may not read the goal.
        auth.NotAllowed: They may read the goal and not change it.
        errors.YoursToFix: Neither was given, or the words fit no issue or several.
    """
    if ref:
        return ref
    said = (words or "").strip()

    def links() -> list[dict]:
        with db.session(work.current(), autocommit=True) as conn:
            store.get_to_change(conn, goal_id)
            return store.links(conn, goal_id) if said else []

    listed = await asyncio.to_thread(links)
    if not said:
        raise errors.YoursToFix("No issue was named.", "Give the issue's ref, or say its number or title.")
    return pick(said, listed)["ref"]
