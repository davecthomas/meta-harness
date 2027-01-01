"""The causes Muxxy can check, so a problem stops applying when its cause is gone and no sooner (rules.applies).

- A permission the GitHub App lacked: the problem's place names it (`github_app:actions=write`), and the App's
  installation says what it grants now (github_app.GitHubApps.granted).
- A setting the settings check holds (fallback.py): the problem's place names it, and each service's newest
  `settings_checked` report lists the settings it still runs on a default for.

Any other problem is judged by when it was last seen. A check that cannot be made answers "not known", and the
problem's last answer stands.

One cause is looked for before anything meets it: every permission the code asks of the App on Muxxy's own repo
(`own_repo`). A Muxxy dev's goal has no other access there, so a permission the App lacks would stop its task halfway.
"""

import logging
import re
import time
from collections.abc import Callable, Mapping
from typing import Any

from meta_harness import code_hosts
from meta_harness.health import causes, rules
from meta_harness.health.destination import APP, CONFIG, ENVIRONMENT
from meta_harness.trackers import github as issues

log = logging.getLogger("meta_harness.health")

# The file whose lines are the settings check's own: a place in the environment that another file names (a
# missing key, a missing App) is held by no report.
SETTINGS_CHECK = "src/meta_harness/fallback.py"
# How long the Apps' grants are kept: a sweep runs each minute, and a grant changes when a sysadmin changes it.
GRANTS_SECONDS = 300.0
# What a card says once its check passes.
GRANTED = "The GitHub App has the permission now"
SET_RIGHT = "The setting is fixed now"

_grants: tuple[float, dict[str, dict[str, str]] | None] | None = None


def app_grants(
    read: Callable[[], dict[str, dict[str, str]]], now: Callable[[], float] = time.monotonic
) -> dict[str, dict[str, str]] | None:
    """What each configured GitHub App's installation grants, by owner, read at most once in five minutes. None
    when GitHub could not be asked: the problems it would decide keep their last answer. read: what asks GitHub."""
    global _grants
    if _grants is not None and now() - _grants[0] < GRANTS_SECONDS:
        return _grants[1]
    try:
        found: dict[str, dict[str, str]] | None = dict(read())
    except Exception as err:  # noqa: BLE001 - the last answer stands, and the next read asks again
        log.warning(
            "what the GitHub App's installation grants could not be read: %s", err, extra={"problem": "outside"}
        )
        found = None
    _grants = (now(), found)
    return found


def app_owner(grants: Mapping[str, dict[str, str] | None], message: str) -> str | None:
    """Identify the installation even if GitHub did not answer for the named owner."""
    owners = set(re.findall(r"(?<![\w.-])([a-z0-9-]+)(?=/[\w.-]+)", message.lower()))
    if len(owners) == 1:
        return owners.pop()
    matches = [owner.lower() for owner in grants if not owners or owner.lower() in owners]
    return matches[0] if len(matches) == 1 else None


def grants_for(grants: Mapping[str, dict[str, str] | None], owner: str | None) -> dict[str, str] | None:
    """Only the App for the matched owner can answer a permission check."""
    return next((found for name, found in grants.items() if name.lower() == owner), None)


def lacks(wanted: dict[str, str], granted: dict[str, str]) -> bool:
    """Whether an installation lacks any of the permissions at the level asked for: write covers read."""
    return any(
        granted.get(name) not in ((level, "write") if level == "read" else ("write",)) for name, level in wanted.items()
    )


def asked() -> dict[str, str]:
    """Every permission the code asks of the GitHub App, each at the highest level a call asks for, from the sets the
    calls themselves send."""
    wanted: dict[str, str] = {}
    for asks in (*code_hosts.APP_ASKS, *issues.APP_ASKS):
        for name, level in asks.items():
            wanted[name] = "write" if "write" in (level, wanted.get(name)) else level
    return wanted


# What the App lacked on Muxxy's own repo when it was last looked at, so each lack is logged once while it lasts.
_lacked: dict[str, str] = {}
# The repo GitHub last answered for since this process started, so it is not asked again while nothing is missing.
_answered_for = ""


def own_repo(repo: str, grants: Callable[[], dict[str, dict[str, str]] | None]) -> dict[str, str]:
    """Logs each permission the App lacks on Muxxy's own repo as one setup problem, which names them and where they
    are granted, and returns them. It is logged again only when what is missing changes, and `checker` says when the
    cause is gone. repo: Muxxy's own repo. grants: asks what each App's installation grants, by owner (app_grants).

    GitHub is asked once for the repo after the planner starts, since a new version may need a new permission. After
    that it is asked only while the App lacks something: nothing tells Muxxy when a permission is granted, and one
    that is granted stays. Nothing is said when GitHub could not be asked, or no App is set up for the repo's owner."""
    global _lacked, _answered_for
    owner = repo.split("/", 1)[0].lower()
    if not owner or (repo == _answered_for and not _lacked):
        return {}
    found = grants()
    if found is None:
        return {}
    _answered_for = repo
    granted = grants_for(found, owner)
    if granted is None:
        return {}
    missing = {name: level for name, level in asked().items() if lacks({name: level}, granted)}
    if missing and missing != _lacked:
        named = ", ".join(f"{name}: {level}" for name, level in sorted(missing.items()))
        log.error(
            "the GitHub App lacks permissions Muxxy needs on %s, its own repo: %s. A sysadmin grants them in the GitHub "
            "App's settings, then accepts them on its installation",
            repo,
            named,
            extra={"problem": "setup", "fix_at": code_hosts.app_place(missing)},
        )
    _lacked = missing
    return missing


def setting(problem: dict[str, Any]) -> str:
    """The name the settings check holds a problem's setting under, or "" for a problem it holds none for: a
    configuration setting its place names (`config:system_health.assignee`), or a setting of the environment
    that the settings check itself logged."""
    place = str(problem.get("fix_at") or "")
    if place.startswith(CONFIG) and "." in place:
        return place[len(CONFIG) :]
    if place.startswith(ENVIRONMENT) and problem.get("path") == SETTINGS_CHECK:
        return place[len(ENVIRONMENT) :]
    return ""


def permissions(place: str) -> dict[str, str]:
    """The permissions and levels named by a GitHub App problem, if any."""
    return causes.grants(place) if place.startswith(f"{APP}:") else {}


def checker(
    grants: Callable[[], dict[str, dict[str, str]] | None],
    held: Callable[[], set[str] | None],
) -> Callable[[dict[str, Any]], rules.CauseCheck | None]:
    """What checks a problem's cause for one sweep: None for a cause that cannot be checked. grants: what each
    App's installation grants, by owner (app_grants). held: the settings the services still run on a default
    for, or None when their reports could not be read. Each is asked at most once, and only when a problem
    needs it."""
    asked: dict[str, Any] = {}

    def once(name: str, ask: Callable[[], Any]) -> Any:
        if name not in asked:
            asked[name] = ask()
        return asked[name]

    def check(problem: dict[str, Any]) -> rules.CauseCheck | None:
        if problem.get("kind") != rules.SETUP:
            return None
        place = str(problem.get("fix_at") or "")
        wanted = permissions(place)
        if wanted:
            found = once("grants", grants) or {}
            granted = grants_for(found, app_owner(found, str(problem.get("message") or "")))
            return rules.CauseCheck(None if granted is None else lacks(wanted, granted), GRANTED)
        name = setting(problem)
        if name:
            names = once("held", held)
            return rules.CauseCheck(None if names is None else name in names, SET_RIGHT)
        return None

    return check
