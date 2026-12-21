"""Muxxy's own repo, as a Muxxy dev's list of repos holds it.

A Muxxy dev has no access of their own to Muxxy's repo on GitHub, so GitHub leaves it out of the repos their
connection reaches. Their role is the permission: `reach.py` adds the repo to their list as one they can push to, and
the GitHub App reads and writes it for them (`acting.for_repo`). Every picker and reader of that list follows.
"""

import logging
import time
from typing import Any

from meta_harness import acting, code_hosts
from meta_harness.health import settings as health_settings
from meta_harness.planner import muxxy_devs, repos
from meta_harness.work import Work

log = logging.getLogger("meta_harness.planner")

# How long what GitHub said of the repo is used before it is read again. A read that failed is tried again sooner.
KEPT_SECONDS = 600.0
FAILED_SECONDS = 60.0
# When the repo is read again, and what the list says of it.
_kept: tuple[float, dict[str, Any]] | None = None


def given(identity: str) -> bool:
    """Whether this person's list holds Muxxy's own repo by their role: they are a Muxxy dev. A sysadmin's holds what
    their own connection reaches. Reads the database."""
    own = muxxy_devs.own_repo()
    return bool(own and identity) and not acting.for_repo(identity, own)


def _named() -> str:
    """The repo as the registry or the checkout spells it."""
    own = muxxy_devs.own_repo()
    listed = repos.get(own)
    origin = health_settings.origin()
    return listed.name if listed else (origin if origin.lower() == own else own)


async def entry() -> dict[str, Any]:
    """What a list of repos says of Muxxy's own, as `reach.py` says it of any other: one they can push to. GitHub is
    asked as the App and at most every KEPT_SECONDS. When it cannot be read, the last answer stands, or before a first
    one its name alone, since the role gives the repo whether GitHub answers or not."""
    global _kept
    now, name = time.monotonic(), _named()
    if _kept is not None and _kept[1]["name"].lower() == name.lower() and now < _kept[0]:
        return dict(_kept[1])
    bare = {"description": "", "private": False, "default_branch": "", "language": "", "pushed_at": ""}
    found = {"name": name, **bare, "access": "write"}
    if _kept is not None and _kept[1]["name"].lower() == name.lower():
        found = dict(_kept[1])
    wait = KEPT_SECONDS
    try:
        host = code_hosts.of(Work.for_deployment("the facts of Muxxy's own repo"))
        said = await host.about(name)
        found = {**{key: said.get(key) or empty for key, empty in bare.items()}, "name": name, "access": "write"}
    except code_hosts.CodeHostError as err:
        wait = FAILED_SECONDS
        log.warning("could not read what GitHub says of %s: %s", name, err, extra={"problem": "outside"})
    _kept = (now + wait, found)
    return dict(found)
