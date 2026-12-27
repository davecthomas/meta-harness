"""Check a room owner's current access and the identity of each repo outside the room lock."""

import asyncio
import re

from meta_harness import acting, code_hosts, errors, owners, work
from meta_harness.planner import reach, repo_access

ACCESS = "Muxxy can't reach this repo. Check your access in Settings."
NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]*/(?!\.{1,2}$)[a-zA-Z0-9_.-]+")


def scope_of(about: dict) -> dict:
    """Keep only the host's stable IDs, canonical name and visibility, never a guessed identity."""
    match about:
        case {"id": repo_id, "full_name": str(name), "owner": {"id": account_id}, "visibility": visibility}:
            if (
                type(repo_id) is int
                and repo_id > 0
                and type(account_id) is int
                and account_id > 0
                and NAME.fullmatch(name)
                and visibility in ("public", "private", "internal")
            ):
                return {
                    "repo_id": f"github:{repo_id}",
                    "repo_name": name,
                    "account_id": str(account_id),
                    "visibility": visibility,
                }
    raise errors.NotNow(ACCESS)


async def _access(owner: str, name: str) -> tuple[str, str]:
    """The permitted name and whose connection reads it. Only the registry or a dev's role can supply the App."""
    [repo] = await repo_access.goal_repos([name], owner)
    actor = await asyncio.to_thread(acting.for_repo, owner, repo) if reach.own_access() else ""
    return repo, actor


async def resolve(name: str) -> dict:
    """Bind a repo to the person whose room this is, regardless of who operates their goal."""
    current = work.current()
    owner = current.for_user
    if not owner or owners.is_system(owner) or owners.is_service_actor(owner):
        raise errors.NotNow(ACCESS)
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise errors.NotNow(ACCESS)
    try:
        repo, actor = await _access(owner, name)
        with current.acting(actor).run() as caller:
            about = await code_hosts.of(caller).about(repo)
        scope = scope_of(about)
        # The picker may still offer a repo after it was archived or the owner lost permission to push.
        if actor:
            permissions = about.get("permissions")
            if about.get("archived") or not isinstance(permissions, dict) or permissions.get("push") is not True:
                raise errors.NotNow(ACCESS)
        if scope["repo_name"].lower() != repo.lower():
            # A new name must not cross an account filter or change whose access read the repo.
            _, now = await _access(owner, scope["repo_name"])
            if now != actor:
                raise errors.NotNow(ACCESS)
        return scope
    except errors.MuxxyError:
        raise errors.NotNow(ACCESS) from None


async def _renamed(scope: dict) -> dict:
    """Find the current name in the owner's list, then check it like any new repo."""
    owner = work.current().for_user
    if not owner or not reach.own_access() or not await asyncio.to_thread(acting.connected, owner):
        raise errors.NotNow(ACCESS)
    try:
        offered = await reach.offered(owner)
    except errors.MuxxyError:
        raise errors.NotNow(ACCESS) from None
    for repo in offered["repos"]:
        if type(repo.get("id")) is not int or f"github:{repo['id']}" != scope.get("repo_id"):
            continue
        if repo["name"].lower() != scope["repo_name"].lower():
            return await resolve(repo["name"])
    raise errors.NotNow(ACCESS)


async def check(scope: dict) -> dict:
    """Recheck a saved source, and return it under its current name. A rename keeps its identity, a transfer or
    visibility change ends access."""
    name = scope.get("repo_name") if isinstance(scope, dict) else None
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise errors.NotNow(ACCESS)
    try:
        current = await resolve(name)
    except errors.NotNow:
        current = None
    if current is None or current["repo_id"] != scope.get("repo_id"):
        current = await _renamed(scope)
    if any(scope.get(key) != current[key] for key in ("repo_id", "account_id", "visibility")):
        raise errors.NotNow(ACCESS)
    return current
