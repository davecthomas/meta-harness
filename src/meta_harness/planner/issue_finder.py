"""Finding issues to pick for a goal, by key or by text.

    GET /v1/trackers/issues/list    the open issues of a tracker to pick from, without their descriptions
    GET /v1/trackers/issues/search  the open issues whose description has some words
    GET /v1/trackers/issues/find    issues by key, each with why it cannot be picked when it cannot

The picker once asked for a whole Jira project, descriptions included, on each letter typed and for each repo.
On 2026-12-01 typing sent 214 such requests in twelve minutes: they ran past Jira's connections and the planner
answered nothing else. So the console keeps the list and matches keys and titles itself, and asks the tracker
only for descriptions, once the typing stops.

A search is bounded: it has SEARCH_SECONDS, SEARCHES_AT_ONCE run together, and a person's newest one ends the one
before it. Only issues the caller may pick are read: a GitHub issue of a repo they can read, and a Jira issue of
the goal's project. A key's ref is checked by the rule goal create uses (planner/refs.py), so Find refuses what
create would refuse, in the same words.
"""

from meta_harness import goal_repos, passes, spoken
from meta_harness import errors
import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any, NamedTuple
from urllib.parse import parse_qs, urlsplit

from fastapi import Depends, FastAPI, Query

from meta_harness.planner import epics, store
from meta_harness.planner import refs as ref_rule
from meta_harness.trackers import registry as tracker_registry
from meta_harness.trackers.base import Issue, Listed, Listing, TrackerError

log = logging.getLogger("meta_harness.planner")

SEARCH_SECONDS = 15.0
SEARCHES_AT_ONCE = 4
SEARCH_MOST = 50
# How many keys one request takes, and how many are read at once.
KEYS_MOST = 50
READS_AT_ONCE = 5
NUMBER = re.compile(r"^#?(\d+)$")
JIRA_KEY = re.compile(r"^(?:jira:)?([A-Za-z][A-Za-z0-9_]+)-(\d+)$")
GITHUB_KEY = re.compile(r"^(?:github:)?([\w.-]+/[\w.-]+)#(\d+)$")


GITHUB_LINK = re.compile(r"/([\w.-]+/[\w.-]+)/(issues|pull)/(\d+)/?")
JIRA_LINK = re.compile(r"/browse/([A-Za-z][A-Za-z0-9_]+-\d+)/?")
JIRA_KEY_ONLY = re.compile(r"^[A-Za-z][A-Za-z0-9_]+-\d+$")


class _Link(NamedTuple):
    """An issue link: the tracker it is of, the host, the key it names and whether it is a pull request."""

    scheme: str
    host: str
    key: str
    pull: bool


def _link(typed: str) -> _Link | None:
    """The issue an address names, or None when it is no issue link of GitHub or Jira."""
    if not re.match(r"https?://", typed, re.IGNORECASE):
        return None
    try:
        parts = urlsplit(typed)
        host = (parts.hostname or "").lower()
        wanted = parse_qs(parts.query).get("selectedIssue", [""])[0]
    except ValueError:
        return None
    if host in ("github.com", "www.github.com"):
        if found := GITHUB_LINK.fullmatch(parts.path):
            return _Link("github", host, f"{found[1]}#{found[3]}", found[2] == "pull")
        return None
    if found := JIRA_LINK.fullmatch(parts.path):
        return _Link("jira", host, found[1].upper(), False)
    if JIRA_KEY_ONLY.match(wanted):
        return _Link("jira", host, wanted.upper(), False)
    return None


def key_named(typed: str) -> str:
    """What a typed entry is called in an answer: the key a link names, else the entry itself."""
    link = _link(typed.strip())
    return link.key if link else typed


def ref_of(key: str, scheme: str, repos: list[str], project: str, site: str = "") -> str:
    """The ref a typed key names in this tracker: VL-12, vl-12 or 12 in a Jira project; owner/name#12, #12 or 12
    on GitHub, where a number alone is of the one repo shown. An issue link names the same as its key. project:
    the Jira project the goal uses. site: the start of the goal's Jira issue addresses, to tell its links from
    another site's.

    Raises:
        ValueError: It names no issue this goal's tracker could have, with what to type.
    """
    typed = key.strip()
    number = NUMBER.match(typed)
    if link := _link(typed):
        if link.scheme != scheme:
            title = {"github": "GitHub", "jira": "Jira"}
            raise ValueError(
                f"{link.key} is a {title.get(link.scheme, link.scheme)} issue, "
                f"and this goal's issues are in {title.get(scheme, scheme)}"
            )
        if link.pull:
            raise ValueError(f"{link.key} is a pull request, not an issue")
        if scheme == "jira":
            ours = urlsplit(site).hostname or ""
            if link.host != ours.lower():
                raise ValueError(f"{link.key} is on {link.host}, not this goal's Jira site")
            return f"jira:{link.key}"
        return f"github:{link.key}"
    if scheme == "jira":
        if number and project:
            return f"jira:{project}-{number[1]}"
        if found := JIRA_KEY.match(typed):
            return f"jira:{found[1].upper()}-{found[2]}"
        raise ValueError(f"{typed} is not an issue key. Type one such as {project or 'PROJ'}-123")
    if scheme == "github":
        if number and len(repos) == 1:
            return f"github:{goal_repos.item_repo(repos)}#{number[1]}"
        if number:
            raise ValueError(f"{typed} may be in any of {len(repos)} repos. Type owner/name#{number[1]}")
        if found := GITHUB_KEY.match(typed):
            return f"github:{found[1]}#{found[2]}"
        raise ValueError(f"{typed} is not an issue. Type one such as owner/name#123")
    return typed


def _of(issue: Issue) -> Listed:
    return Listed(issue.ref, issue.number, issue.title, tuple(issue.labels), issue.status, issue.updated_at)


def _repo_of(ref: str) -> str:
    """The repo a GitHub issue is in. Other trackers' refs name none."""
    found = GITHUB_KEY.match(ref) if ref.startswith("github:") else None
    return found[1] if found else ""


def _has_words(text: str, words: list[str]) -> bool:
    """Whether the text has every word, the last of which may be unfinished, whatever the case."""
    has = re.findall(r"\w+", text.lower())
    return all(w in has for w in words[:-1]) and any(w.startswith(words[-1]) for w in has)


def register(
    app: FastAPI,
    operator: Any,
    readable: Callable[[list[str], str], Awaitable[list[str]]],
    trackers: Any,
    bound_tracker: ref_rule.Bind,
    goal_settings: Callable[[str | None], dict],
) -> None:
    """Adds the routes. readable: the repos asked for that the caller can read, or 404. trackers: the planner's,
    which the ref rule asks. bound_tracker and goal_settings: the tracker for a goal to be, and what it tells the
    tracker."""
    searching: dict[str, asyncio.Task] = {}
    room = asyncio.Semaphore(SEARCHES_AT_ONCE)

    async def source_for(repos: str, tracker: str | None, settings: str | None, who: str) -> tuple[Any, list, dict]:
        names = await readable([name.strip() for name in repos.split(",") if name.strip()], who)
        told = goal_settings(settings)
        return bound_tracker(tracker, names, told), names, told

    async def every(source: Any, names: list[str]) -> dict[str, Issue]:
        found: dict[str, Issue] = {}
        for issues in await asyncio.gather(*(source.list_open(name, None) for name in names)):
            found.update({issue.ref: issue for issue in issues})
        return found

    async def rows(issues: list[Listed]) -> list[dict[str, Any]]:
        def held() -> tuple[set[str], dict[str, str]]:
            refs = [issue.ref for issue in issues]
            with app.state.pool.connection() as conn:
                return epics.among(refs), store.holders(conn, refs)

        made, holders = await asyncio.to_thread(held)
        return [
            {
                "ref": issue.ref,
                "number": issue.number,
                "title": issue.title,
                "labels": list(issue.labels),
                "status": issue.status,
                "updated_at": issue.updated_at,
                "repo": _repo_of(issue.ref),
                # Another person's goal has no name here: the goal that picks the issue is told it was left out.
                "held_by": holders.get(issue.ref) or None,
            }
            for issue in issues
            # Not the epics Muxxy made: none of them is work for a goal to pick.
            if issue.ref not in made
        ]

    @app.get(
        "/v1/trackers/issues/list",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Lists the open issues in the goal's tracker that a goal could pick.",
                (
                    "list the open issues",
                    "show the issues I can pick",
                    "what issues are open in the tracker",
                ),
            )
        ),
    )
    async def listed(
        repos: str = "", tracker: str | None = None, settings: str | None = None, who: str = Depends(operator)
    ) -> dict:
        """The open issues to pick from, without their descriptions. age_seconds: how long ago they were read
        from the tracker. error: why the newest read failed, when these are from the one before."""
        source, names, _ = await source_for(repos, tracker, settings, who)
        if read := getattr(source, "open_listing", None):
            found: Listing = await read()
        else:
            found = Listing(tuple(_of(issue) for issue in (await every(source, names)).values()))
        return {"issues": await rows(list(found.issues)), "age_seconds": int(found.age), "error": found.error}

    @app.get(
        "/v1/trackers/issues/search",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Searches the tracker's open issues for words.",
                (
                    "search the issues for {q}",
                    "find issues about {q}",
                    "look for an issue with {q}",
                ),
                takes={"q": spoken.Input.words()},
            )
        ),
    )
    async def search(
        q: str = Query(min_length=1, max_length=200),
        repos: str = "",
        tracker: str | None = None,
        settings: str | None = None,
        who: str = Depends(operator),
    ) -> dict:
        """The open issues whose description has every word of q, the last of which may be unfinished. more:
        there are others. superseded: a newer search by the same person ended this one. error: why descriptions
        were not searched. It is no failed status, because the console sends a failed read again, and the
        adapter has already tried again."""
        source, names, _ = await source_for(repos, tracker, settings, who)
        words = re.findall(r"\w+", q.lower())

        async def run() -> list[Listed]:
            async with room:
                if find := getattr(source, "search_text", None):
                    return list(await find(q, SEARCH_MOST + 1))
                issues = (await every(source, names)).values() if words else []
                return [_of(issue) for issue in issues if _has_words(issue.body, words)][: SEARCH_MOST + 1]

        if (before := searching.get(who)) and not before.done():
            before.cancel()
        task = searching[who] = passes.awaited("issue search", run(), everywhere=True)
        try:
            done, _ = await asyncio.wait({task}, timeout=SEARCH_SECONDS)
        finally:
            # Out of time, or the request itself was dropped: nothing more is read for it.
            if not task.done():
                task.cancel()
            if searching.get(who) is task:
                del searching[who]
        if not done:
            late = f"The tracker took over {int(SEARCH_SECONDS)} seconds. Try again, or use fewer words."
            log.warning("issue search: the tracker took over %s seconds", SEARCH_SECONDS, extra={"problem": "outside"})
            return {"issues": [], "more": False, "superseded": False, "error": late}
        if task.cancelled():
            return {"issues": [], "more": False, "superseded": True, "error": ""}
        try:
            found = task.result()
        except TrackerError as err:
            log.warning("issue search: %s", err, extra={"problem": "outside"})
            return {"issues": [], "more": False, "superseded": False, "error": str(err)}
        shown = await rows(found[:SEARCH_MOST])
        return {"issues": shown, "more": len(found) > SEARCH_MOST, "superseded": False, "error": ""}

    @app.get(
        "/v1/trackers/issues/find",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Looks up issues by their keys and says why one cannot be picked.",
                (
                    "look up the issues {keys}",
                    "can I pick the issues {keys}",
                    "check the issues {keys}",
                ),
                takes={"keys": spoken.Input.issues()},
            )
        ),
    )
    async def find(
        keys: str = Query(min_length=1, max_length=4000),
        repos: str = "",
        tracker: str | None = None,
        settings: str | None = None,
        who: str = Depends(operator),
    ) -> dict:
        """Each key, separated by commas, spaces or new lines, read from the tracker by itself: its issue, and
        why it cannot be picked when it cannot. An issue's repo is known only here for a tracker that names it
        in the description."""
        source, names, told = await source_for(repos, tracker, settings, who)
        # An issue is named once, by its key, however many links or keys name it.
        typed = list({key_named(key): key for key in re.split(r"[\s,]+", keys) if key}.values())
        if len(typed) > KEYS_MOST:
            raise errors.YoursToFix(f"Find at most {KEYS_MOST} issues at once, not {len(typed)}")
        scheme = str(getattr(source, "scheme", "") or tracker or "github")
        site = str((getattr(source, "issue_url_prefix", None) or (lambda: ""))() or "")
        project = str(told.get("project") or (tracker_registry.settings(scheme) or {}).get("default_project") or "")
        # An answer names the issue by its key, never by the link it was typed as.
        named: dict[str, str] = {}
        unnamed: dict[str, str] = {}
        for entry in typed:
            key = key_named(entry)
            try:
                named[key] = ref_of(entry, scheme, names, project, site)
            except ValueError as err:
                unnamed[key] = str(err)
        # Each ref is checked as goal create checks it, before it is read: none outside what the caller may pick.
        answered = ref_rule.answers(named.values(), names, trackers, bound_tracker, scheme, told)
        allowed = {name.lower() for name in names}
        reads = asyncio.Semaphore(READS_AT_ONCE)

        async def one(key: str) -> tuple[str, Issue | None, str]:
            if key in unnamed:
                return key, None, unnamed[key]
            answer = answered[named[key]]
            if answer.refused:
                return key, None, answer.why(key)
            try:
                async with reads:
                    issue = await source.read(answer.ref)
            except (ValueError, TrackerError) as err:
                return key, None, str(err)
            if issue.state != "open":
                return key, issue, f"{key} is closed"
            if issue.repo and issue.repo.lower() not in allowed:
                return key, issue, f"{key} is for {issue.repo}, which is not one of the goal's repos"
            return key, issue, ""

        # In the order typed.
        read = await asyncio.gather(*(one(key_named(entry)) for entry in typed))
        shown = {row["ref"]: row for row in await rows([_of(issue) for _, issue, _ in read if issue])}
        found = []
        for key, issue, why in read:
            row = shown.get(issue.ref) if issue else None
            if issue and row is None:
                why = why or f"{key} is an epic Muxxy made for a goal, which no goal can pick"
            found.append({"key": key, "issue": row, "why": why})
        return {"found": found}
