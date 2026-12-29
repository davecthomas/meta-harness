"""Which repos a goal may name, for whoever is asking."""

import asyncio

import httpx

from meta_harness import acting, errors, inbound, owners
from meta_harness.planner import muxxy_devs, reach, repos

CONNECT_FIRST = (
    "connect your GitHub account first: a goal works on GitHub as you, in the repos your account can push to. "
    "Press Connect GitHub, then create the goal again"
)


def unreached(names: list[str], who: str) -> str:
    """What the operator can do when their list leaves out a repo."""
    if not acting.connected(who):
        return (
            f"not in the repo registry: {', '.join(names)}. Connect GitHub in Settings to work in any repo you "
            "can push to"
        )
    return (
        f"your GitHub connection cannot push to {', '.join(names)}. Pick a repo you can push to, or add the "
        "account that owns it under GitHub in Settings"
    )


async def goal_repos(
    names: list[str],
    who: str,
    goal: dict | None = None,
    together: bool = True,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[str]:
    """The repos the caller may name, spelled as the registry or GitHub spells them.

    A console user must be able to push with their own connection when the deployment uses GitHub sign-in.
    Otherwise the registry also opens a repo. Only a Muxxy dev, an admin or an operator key may name Muxxy's
    own repo. Check the combination against the goal's owner and existing repos, except for a list that is no
    one goal's, such as a person's defaults.
    """
    if owners.asking() is not None and not await asyncio.to_thread(muxxy_devs.may_name, names, who):
        raise inbound.NotAllowed(muxxy_devs.NOT_YOURS.format(repo=muxxy_devs.own_repo()))
    if together:
        owner, held = (owners.owner_of(goal), list(goal["repos"])) if goal is not None else (who, [])
        if why := await asyncio.to_thread(muxxy_devs.why_not_together, owner, names, held):
            raise errors.YoursToFix(why)
    own_access = reach.own_access()
    if own_access and not await asyncio.to_thread(acting.connected, who):
        raise errors.NotNow(CONNECT_FIRST)

    found: list[str] = []
    unknown: list[str] = []
    reachable = await reach.repos_of(who, transport=transport) if own_access else None
    for name in names:
        listed = await asyncio.to_thread(repos.get, name)
        if listed and not own_access:
            found.append(listed.name)
            continue
        if reachable is None:
            reachable = await reach.repos_of(who, transport=transport)
        if name.lower() in reachable or (listed and listed.name.lower() in reachable):
            found.append(listed.name if listed else reachable[name.lower()])
        else:
            unknown.append(name)
    if unknown:
        raise errors.YoursToFix(await asyncio.to_thread(unreached, unknown, who))
    return list(dict.fromkeys(found))
