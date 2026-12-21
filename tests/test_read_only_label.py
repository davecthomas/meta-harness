# Created by Muxxy in run t-8b5ab10ef1e8:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Each area an admin changes and another role only reads has a page that draws the read-only label.

A page tells `Holds` (console/src/access.ts) which area it shows, and the page header draws the label. The areas come
from the access table, so a new one is covered the day it is added.
"""

import re
from pathlib import Path

import pytest

from meta_harness import access_levels as levels

pytestmark = pytest.mark.console_source

SRC = Path(__file__).resolve().parents[1] / "console" / "src"
# An area with no page of its own to draw a label on: the kill switch is a button in the shell's header.
NO_PAGE = {levels.KILL_SWITCH}


def _readers_only(area: str) -> bool:
    row = levels.TABLE[area]
    others = [role for role in levels.ROLES if role != levels.ADMIN]
    reads_only = any(
        levels.at_least(row.get(role, levels.NONE), levels.READ)
        and not levels.at_least(row.get(role, levels.NONE), levels.CHANGE)
        for role in others
    )
    return levels.at_least(row.get(levels.ADMIN, levels.NONE), levels.CHANGE) and reads_only


def _page_sources() -> str:
    return "\n".join(p.read_text() for p in SRC.rglob("*.tsx") if ".test." not in p.name)


def test_every_area_only_an_admin_changes_has_a_page_with_the_label() -> None:
    source = _page_sources()
    # A configuration kind's tab draws it for whichever kind it shows.
    kind_tabs = "<Holds area={summary.kind}>" in source and "<ReadOnlyNotice />" in source
    # A goal's page and a task's page draw it from the row's own level.
    goal_pages = "<Holds goal={goal}>" in source and "<Holds task={task}" in source
    missing = []
    for area in levels.TABLE:
        if area == levels.UNLISTED or area in NO_PAGE or not _readers_only(area):
            continue
        if area in levels.CONFIG_KINDS:
            drawn = kind_tabs
        elif area in levels.GOAL_AREAS:
            drawn = goal_pages
        else:
            drawn = re.search(rf'<Holds area="{area}">', source) is not None
        if not drawn:
            missing.append(area)
    assert missing == [], f"no page draws the read-only label for: {missing}"


def test_the_test_sees_the_areas_the_task_names() -> None:
    found = {area for area in levels.TABLE if area != levels.UNLISTED and _readers_only(area)}
    assert {"invites", "public_pages", "health", "ai_models", "system_goal"} <= found
