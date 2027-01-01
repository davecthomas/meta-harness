"""Each kind a conversation looks up names a page the console has (planner/things.py `Row.page`). The console builds a
page's id from its address or its tab (features/speech/pages.ts), and an answer leaves out a page the console does not
list, so a renamed tab would drop it without a word."""

import re
from pathlib import Path

import pytest

from meta_harness.planner import things

pytestmark = pytest.mark.console_source

FEATURES = Path(__file__).resolve().parents[2] / "console" / "src" / "features"


def _page_ids() -> set[str]:
    """The id of every page and navigation entry a feature declares, and of each tab of a goal and a task."""
    addresses = [
        address
        for path in FEATURES.rglob("index.ts*")
        for address in re.findall(r'\b(?:address|to): "(/[^"]*)"', path.read_text(encoding="utf-8"))
    ]
    tabs = {"goal": "goals/tabs/index.ts", "task": "tasks/tabs.ts"}
    return {f"page:{address}" for address in addresses} | {
        f"{page}.{tab}"
        for page, source in tabs.items()
        for tab in re.findall(r'\bid: "([a-z]+)"', (FEATURES / source).read_text(encoding="utf-8"))
    }


def test_every_kind_names_a_page_the_console_lists():
    ids = _page_ids()
    assert {"page:/tasks/:task", "goal.plan", "task.checks"} <= ids, "the check no longer finds the console's pages"
    assert {row.name: row.page for row in things.ROWS.values() if row.page not in {"", *ids}} == {}
