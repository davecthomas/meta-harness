"""The causes Muxxy can check, so a problem stops applying when its cause is gone and no sooner (rules.applies).

- A permission the GitHub App lacked: the problem's place names it (`github_app:actions=write`), and the App's
  installation says what it grants now (github_app.GitHubApps.granted).
- A setting the settings check holds (fallback.py): the problem's place names it, and each service's newest
  `settings_checked` report lists the settings it still runs on a default for.

Any other problem is judged by when it was last seen. A check that cannot be made answers "not known", and the
problem's last answer stands.
"""

import logging
import time
from collections.abc import Callable
from typing import Any

from meta_harness.health import causes, rules
from meta_harness.health.destination import APP, CONFIG, ENVIRONMENT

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


def _owner(grants: dict[str, dict[str, str]], message: str) -> dict[str, str] | None:
    """The grants of the App a problem is about: the one configured for an owner whose repo its message names,
    else the only one. None when several are configured and the message names none of their owners."""
    said = message.lower()
    named = [found for owner, found in grants.items() if f"{owner.lower()}/" in said]
    if named:
        return named[0]
    return next(iter(grants.values())) if len(grants) == 1 else None


def lacks(wanted: dict[str, str], granted: dict[str, str]) -> bool:
    """Whether an installation lacks any of the permissions at the level asked for: write covers read."""
    return any(
        granted.get(name) not in ((level, "write") if level == "read" else ("write",)) for name, level in wanted.items()
    )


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
        wanted = causes.grants(place) if place.startswith(f"{APP}:") else {}
        if wanted:
            found = once("grants", grants)
            granted = _owner(found, str(problem.get("message") or "")) if found is not None else None
            return rules.CauseCheck(None if granted is None else lacks(wanted, granted), GRANTED)
        name = setting(problem)
        if name:
            names = once("held", held)
            return rules.CauseCheck(None if names is None else name in names, SET_RIGHT)
        return None

    return check
