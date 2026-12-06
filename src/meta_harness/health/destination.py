# Created by the meta-harness in run t-7a5b526a44d8:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Where a setup problem is fixed, as the Health card's button: its label and its address.

A log call that marks a problem `setup` may also name where the sysadmin fixes it (`extra={"fix_at": ...}`,
problems.FIX_AT). The card draws one button for it, labeled by where it goes, as the problem's recommended move.
A setup problem with no destination keeps the card it had.
"""

from typing import Any

from meta_harness import problems
from meta_harness.health import rules

# The GitHub App's page: where its permissions are granted.
GITHUB_APP = "https://github.com/settings/apps"
CONFIG = "config:"


def button(fix_at: str | None) -> dict[str, str] | None:
    """The button for a destination: its `label`, and `to` (a console path) or `href` (a page outside Muxxy).
    None when there is no destination, or it is not one of problems.FIX_AT's."""
    if not fix_at or not problems.FIX_AT.match(fix_at):
        return None
    if fix_at.startswith(CONFIG):
        return {"label": "Open the settings", "to": f"/config?kind={fix_at[len(CONFIG) :]}"}
    if fix_at == "github_app":
        return {"label": "Open the GitHub App", "href": GITHUB_APP}
    return {"label": "Open the page", "href": fix_at}


def apply(problem: dict[str, Any], fix_at: str | None) -> None:
    """Gives a setup problem its button as the first of its moves and the recommended one. problem: as the Health
    page shows it. A problem of another kind, or with no destination, is left as it was."""
    found = button(fix_at) if problem.get("kind") == rules.SETUP else None
    if not found:
        return
    problem["open_fix"] = found
    problem["buttons"] = ["open_fix", *problem["buttons"]]
    problem["recommended"] = "open_fix"
    problem["why_first"] = ""
