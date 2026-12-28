"""The repos an operator can reach on GitHub with their own connection (github_user.py).

    GET /v1/repos/reachable    the caller's repos, each marked writable or read-only

A goal acts with what its operator can already do on GitHub, so this list is what a goal of theirs may work
in: every repo they can push to, with no installation by an org owner and no entry in the repo registry. A
repo they can only read is listed as read-only: it can be read, and no task may change it.

A Muxxy dev's list also holds Muxxy's own repo, which their role opens to them and the GitHub App reads and writes
for them (dev_repo.py). GitHub says nothing of their access to it.

The rest of the list is GitHub's own answer, read with the operator's token and held for a short time, since a picker asks
for it as the operator types. `?refresh=1` reads it again. A read that fails is retried by the HTTP client
before anything is said; when it still fails, the last good list is served with its age, and the reason.
"""

import asyncio
import logging
import time
from collections.abc import Callable
from typing import Any

import httpx
from fastapi import Depends, FastAPI, Query

from meta_harness import acting, fallback, github_user, owners, passes, spoken
from meta_harness.planner import dev_repo, github_api, muxxy_devs

SETTING = "MH_REACHABLE_REPOS_SECONDS"
DEFAULT_SECONDS = 600
# The most repos read for one operator: GitHub lists a hundred a page.
log = logging.getLogger("meta_harness.planner")
MAX_PAGES = 30
PAGES_AT_ONCE = 6
# identity -> (when read, the repos).
_held: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def hold_seconds() -> float:
    """How long a list is held before it is read again. A bad setting falls back to the default, and says so
    (fallback.py): the default is safe, since it only decides how fresh a list is."""
    return fallback.seconds(SETTING, DEFAULT_SECONDS)


def _entry(repo: dict[str, Any]) -> dict[str, Any]:
    may = repo.get("permissions") or {}
    return {
        "id": repo.get("id"),
        "name": repo["full_name"],
        "description": repo.get("description") or "",
        "private": bool(repo.get("private")),
        "default_branch": repo.get("default_branch") or "",
        "language": repo.get("language") or "",
        "pushed_at": repo.get("pushed_at") or "",
        "access": "write" if may.get("push") else "read",
    }


async def read(token: str, transport: httpx.AsyncBaseTransport | None = None) -> list[dict[str, Any]]:
    """Every repo the token can see that is not archived, most recently pushed first."""

    async def page(number: int) -> list[dict[str, Any]]:
        params = {"per_page": 100, "page": number, "sort": "pushed"}
        return await github_user.call(token, "GET", "/user/repos", transport, params=params) or []

    # Pages are read a few at a time: an operator with hundreds of repos otherwise waits on each in turn.
    batches = [await page(1)]
    first = 2
    while len(batches[-1]) == 100 and first <= MAX_PAGES:
        last = min(first + PAGES_AT_ONCE, MAX_PAGES + 1)
        got = await asyncio.gather(*(page(n) for n in range(first, last)))
        # Pages past the end come back empty, so the last one kept is the first short one.
        short = next((i for i, batch in enumerate(got) if len(batch) < 100), len(got) - 1)
        batches += got[: short + 1]
        first = last
    return [_entry(repo) for batch in batches for repo in batch if not repo.get("archived")]


async def reachable(
    identity: str, refresh: bool = False, transport: httpx.AsyncBaseTransport | None = None
) -> dict[str, Any]:
    """The operator's reachable repos: {repos, owners, chosen, age_seconds, stale, why}. repos: those of the
    accounts and organizations they chose, or all. owners: every one their connection reaches. stale: the list could not be read
    again, so this is the last good one.

    Raises:
        github_user.GitHubUserError: The operator has no working connection, or the list could not be read and
            none is held.
    """
    held = _held.get(identity)
    if held and not refresh and time.time() - held[0] < hold_seconds():
        return await _whole(identity, held, False, None)
    token = github_api.token_of(identity)
    if token is None:
        raise github_user.GitHubUserError("you have not connected GitHub. Connect it in Settings", reconnect=True)
    try:
        repos = await read(token, transport)
    except github_user.GitHubUserError as err:
        if err.reconnect:
            github_api.mark_broken(identity)
            _held.pop(identity, None)
            raise
        if held:
            return await _whole(identity, held, True, str(err))
        raise
    _held[identity] = (time.time(), repos)
    answer = await _whole(identity, _held[identity], False, None)
    await asyncio.to_thread(github_api.save_reached, identity, answer["owners"], repos)
    await github_api.keep_account(identity, token, transport)
    return answer


# The operators whose repos are being read behind an answer already given, so one read runs for each at a time.
_reading: set[str] = set()


async def _read_behind(identity: str, transport: httpx.AsyncBaseTransport | None) -> None:
    try:
        await reachable(identity, True, transport)
    except github_user.GitHubUserError as err:
        # Most often GitHub failed; a refused token also lands here, and its owner connects again.
        log.warning("could not read %s's reachable repos again: %s", identity, err, extra={"problem": "outside"})
    finally:
        _reading.discard(identity)


async def accounts(identity: str, transport: httpx.AsyncBaseTransport | None = None) -> dict[str, Any]:
    """The accounts the operator's connection reaches, without the repos, at once when they are known: from
    the list held, else as the last read found them while the repos are read again behind this answer. The
    first time, the read is waited for.

    Raises:
        github_user.GitHubUserError: As reachable does.
    """
    held = _held.get(identity)
    if held and time.time() - held[0] < hold_seconds():
        return {**_answer(identity, held, False, None), "repos": []}
    kept = await asyncio.to_thread(github_api.reached_of, identity)
    if not kept:
        return {**await reachable(identity, False, transport), "repos": []}
    if identity not in _reading:
        _reading.add(identity)
        passes.once("reachable repos", _read_behind(identity, transport), everywhere=True)
    chosen = await asyncio.to_thread(github_api.owners_of, identity)
    return {"repos": [], "owners": kept, "chosen": chosen, "age_seconds": None, "stale": False, "why": None}


# How old a held list may be and still be answered from while it is read again: past this, the read is waited for.
OFFER_STALE_SECONDS = 24 * 3600.0


async def offered(identity: str, transport: httpx.AsyncBaseTransport | None = None) -> dict[str, Any]:
    """The operator's reachable repos for a picker, at once when a list is held, in memory or kept from the last
    read: one past its time is answered from as it is and read again behind the answer, so a form does not wait
    on GitHub each time, nor after a restart. With none, or one older than a day, the read is waited for.

    Raises:
        github_user.GitHubUserError: As reachable does.
    """
    held = _held.get(identity)
    if held is None:
        # After a restart, from the list the last read kept: the picker does not wait on GitHub after a deploy.
        held = await asyncio.to_thread(github_api.reached_repos_of, identity)
        if held is not None:
            _held[identity] = held
    age = time.time() - held[0] if held else None
    if held is None or age is None or age >= OFFER_STALE_SECONDS:
        return await reachable(identity, False, transport)
    if age >= hold_seconds() and identity not in _reading:
        _reading.add(identity)
        passes.once("reachable repos", _read_behind(identity, transport), everywhere=True)
    return await _whole(identity, held, False, None)


def _owner(repo: dict[str, Any]) -> str:
    return str(repo["name"]).split("/")[0]


def _chosen(identity: str, repos: list[dict[str, Any]]) -> tuple[list[str], list[dict[str, Any]]]:
    """The owners the operator limits Muxxy to, and the repos of those; every repo when they chose none."""
    chosen = github_api.owners_of(identity)
    if not chosen:
        return [], repos
    wanted = {name.lower() for name in chosen}
    return chosen, [repo for repo in repos if _owner(repo).lower() in wanted]


def _answer(identity: str, held: tuple[float, list[dict[str, Any]]], stale: bool, why: str | None) -> dict[str, Any]:
    """What the console is told: the repos of the owners the operator chose, every owner their connection
    reaches with its count, and which they chose."""
    counts: dict[str, int] = {}
    for repo in held[1]:
        counts[_owner(repo)] = counts.get(_owner(repo), 0) + 1
    chosen, repos = _chosen(identity, held[1])
    return {
        "repos": repos,
        "owners": [{"name": name, "repos": counts[name]} for name in sorted(counts, key=str.lower)],
        "chosen": chosen,
        "age_seconds": int(time.time() - held[0]),
        "stale": stale,
        "why": why,
    }


async def _whole(
    identity: str, held: tuple[float, list[dict[str, Any]]], stale: bool, why: str | None
) -> dict[str, Any]:
    """`_answer`, with Muxxy's own repo in it for a Muxxy dev (dev_repo.py), whatever owners they chose and whatever
    GitHub says of their own access to it. It stands where its last push puts it."""
    answer = _answer(identity, held, stale, why)
    if not await asyncio.to_thread(dev_repo.given, identity):
        return answer
    own = await dev_repo.entry()
    others = [repo for repo in answer["repos"] if repo["name"].lower() != own["name"].lower()]
    before = next((i for i, repo in enumerate(others) if repo["pushed_at"] < own["pushed_at"]), len(others))
    return {**answer, "repos": [*others[:before], own, *others[before:]]}


def own_access() -> bool:
    """Whether the console user asking reads GitHub with their own access alone, so the registry opens no repo to
    them. An operator's key, and a deployment with no GitHub sign-in set up, read the registry as before."""
    return owners.asking() is not None and github_user.settings() is not None


async def repos_of(
    identity: str, write: bool = True, transport: httpx.AsyncBaseTransport | None = None
) -> dict[str, str]:
    """The repos the operator can push to with their own connection, or with write False read, lowercased name to
    name; none when they have no working connection or GitHub cannot be read."""
    if not await asyncio.to_thread(acting.connected, identity):
        return {}
    try:
        found = await offered(identity, transport)
    except github_user.GitHubUserError:
        return {}
    return {r["name"].lower(): r["name"] for r in found["repos"] if r["access"] == "write" or not write}


async def readable(who: str) -> set[str] | None:
    """The repos, lowercased, whose own facts the caller is shown: what the code host said of them (repo_health.py) and
    what was decided about them (decisions_api.py). None for every repo. Those are kept once for every caller, so a
    console user held to their own GitHub access sees them only for a repo that access reaches. An admin sees every
    repo's."""
    if owners.asking_admin() or not own_access():
        return None
    return set(await repos_of(who, write=False))


def can_push(identity: str, repo: str) -> bool | None:
    """Whether the operator's held list says they can push to the repo; None when no list is held. A Muxxy dev can
    push to Muxxy's own repo by their role."""
    if muxxy_devs.on_muxxy([repo]) and dev_repo.given(identity):
        return True
    held = _held.get(identity)
    if not held:
        return None
    return any(r["name"].lower() == repo.lower() and r["access"] == "write" for r in _chosen(identity, held[1])[1])


REACHABLE_SPOKEN = spoken.Spoken(
    "Lists the repos your GitHub access reaches.",
    ("which repos can I reach", "list the repos my github reaches", "what repos does my github access cover"),
)


def register(app: FastAPI, operator: Callable[..., str], transport: httpx.AsyncBaseTransport | None = None) -> None:
    @app.get("/v1/repos/reachable", openapi_extra=spoken.route(REACHABLE_SPOKEN))
    async def list_reachable(
        refresh: bool = Query(False), with_repos: bool = Query(True, alias="repos"), who: str = Depends(operator)
    ) -> dict:
        """The caller's repos on GitHub, each `write` or `read`. repos=0 leaves the repos out and keeps the
        accounts: an operator who can reach hundreds of repos waits for the whole list otherwise. 409 when they
        have not connected GitHub."""
        if not with_repos and not refresh:
            return await accounts(who, transport)
        found = await reachable(who, refresh, transport)
        return found if with_repos else {**found, "repos": []}
