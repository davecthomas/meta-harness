# Created by the meta-harness in run t-7a5b526a44d8:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Where a setup problem is fixed, as the Health card's button: its label and its address.

A log call that marks a problem `setup` names where the sysadmin fixes it (`extra={"fix_at": ...}`,
problems.FIX_AT). The card draws one button for it, labeled by where it goes, as the problem's recommended move.
A place with no page to open, the deployment's environment, has no button: the card's words say what to set.
"""

import logging
import time
from collections.abc import Callable
from typing import Any

from meta_harness import problems
from meta_harness.health import rules

log = logging.getLogger(__name__)

# The page that lists a person's own GitHub Apps: where the button goes while the App's own page is not known.
GITHUB_APP = "https://github.com/settings/apps"
CONFIG = "config:"
# The GitHub App's permissions page, alone or with the permissions a call asked for (problems.FIX_AT).
APP = "github_app"
ENVIRONMENT = "environment:"
# The console's Users page, where a sysadmin adds a person or raises their role.
USERS = "/sysadmin/users"
# The one kind whose page opens at a field (`/config?kind=advanced&field=<key>`).
ADVANCED = "advanced"
# How long the Apps' pages are kept: an App's owner and name rarely change, and a read that failed is not
# repeated at every load of the Health page.
PAGES_SECONDS = 3600.0
_pages: tuple[float, dict[str, str]] | None = None


def app_pages(read: Callable[[], dict[str, str]], now: Callable[[], float] = time.monotonic) -> dict[str, str]:
    """Each configured GitHub App's permissions page, by the owner whose repos it is configured for
    (github_app.GitHubApps.pages), read at most once an hour. Never raises: with no answer the button opens the
    page that lists a person's Apps. read: what asks GitHub."""
    global _pages
    if _pages is not None and now() - _pages[0] < PAGES_SECONDS:
        return _pages[1]
    try:
        found = dict(read())
    except Exception as err:  # noqa: BLE001 - the card still has a button, to the general page
        log.warning("the GitHub App's own page could not be read: %s", err, extra={"problem": "outside"})
        found = {}
    _pages = (now(), found)
    return found


def app_page(pages: dict[str, str], message: str) -> str:
    """The page of the App a problem is about: the one configured for an owner whose repo its message names,
    else the only one. "" when several are configured and the message names none of their owners."""
    said = message.lower()
    named = [page for owner, page in pages.items() if f"{owner.lower()}/" in said]
    if named:
        return named[0]
    return next(iter(pages.values())) if len(pages) == 1 else ""


def install_page(app: str) -> str:
    """The page that installs an App on more repos, from its permissions page (app_page): both are tabs of the App's
    settings on GitHub. The general page for one that is not known."""
    return app.removesuffix("/permissions") + "/installations" if app.endswith("/permissions") else GITHUB_APP


def button(fix_at: str | None, app: str = "", field: str = "") -> dict[str, str] | None:
    """The button for a destination: its `label`, and `to` (a console path) or `href` (a page outside Muxxy).
    None when there is no destination, it is not one of problems.FIX_AT's, or it has no page to open. app: the
    GitHub App's own permissions page, when it is known. field: the Advanced setting the problem names, which the
    Advanced tab scrolls to and opens (`&field=`)."""
    if not fix_at or not problems.FIX_AT.match(fix_at):
        return None
    if fix_at.startswith(ENVIRONMENT):
        return None
    if fix_at.startswith(CONFIG):
        # A place that names its setting (`config:system_health.assignee`) opens its kind's page.
        kind = fix_at[len(CONFIG) :].split(".", 1)[0]
        to = f"/config?kind={kind}" + (f"&field={field}" if field and kind == ADVANCED else "")
        return {"label": "Open the settings", "to": to}
    if fix_at == "users":
        return {"label": "Open Users", "to": USERS}
    if fix_at.startswith(APP):
        return {"label": "Open the GitHub App", "href": app or GITHUB_APP}
    return {"label": "Open the page", "href": fix_at}


def field_of(fix_at: str | None, message: str) -> str:
    """The Advanced setting a problem names, for its button to open: the key its place names
    (`config:advanced.<key>`, a stored value that fell back), else the field its message says a sysadmin can change
    (advanced.named), as a reached cap says it under `config:advanced`. "" for a problem of another kind's page."""
    page = f"{CONFIG}{ADVANCED}"
    if fix_at != page and not str(fix_at or "").startswith(f"{page}."):
        return ""
    from meta_harness.config import advanced

    key = str(fix_at)[len(page) + 1 :]
    return key if key in advanced.SETTINGS else advanced.named(message)


def apply(problem: dict[str, Any], fix_at: str | None, pages: dict[str, str] | None = None) -> None:
    """Gives a setup problem its button as the first of its moves and the recommended one. problem: as the Health
    page shows it. pages: each GitHub App's own page (app_pages). A problem of another kind, or with no
    destination, is left as it was."""
    if problem.get("kind") != rules.SETUP or problem.get("applies") is False:
        # One that no longer applies has no buttons: nothing is left to fix.
        return
    message = str(problem.get("message") or "")
    found = button(fix_at, app_page(pages or {}, message), field_of(fix_at, message))
    if not found:
        return
    problem["open_fix"] = found
    problem["buttons"] = ["open_fix", *problem["buttons"]]
    problem["recommended"] = "open_fix"
    problem["why_first"] = ""
