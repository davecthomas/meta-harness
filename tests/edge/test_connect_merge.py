"""An AI app merges a task's pull request at `/mcp` (edge/connect_merge.py, docs/specs/connect-apps.md part 4)."""

from typing import Any

import pytest

from .connecting import connected, edge_over, tool
from .test_connect_plans import ANA, GOAL, NO_SUCH_GOAL, as_person, goal, planner_with
from .test_connect_progress import ISSUES_READ, row

REF = "github:acme/web#4"
PULL = "https://github.com/acme/web/pull/40"
SEND = "POST /v1/tasks/t-4/merge"


def planner(allows: bool = True, action: str = "merge", **goals: Any) -> Any:
    found = planner_with(goals or None)
    found.answers[ISSUES_READ] = {"issues": [row(4, "attention", "Needs you", pr_url=PULL)]}
    found.answers["GET /v1/me/settings"] = {"planner": {}, "apps_may_merge": allows}
    found.answers["GET /v1/needs"] = {"needs": [{"action": action, "task_id": "t-4"}]}
    found.answers[SEND] = {"id": "t-4"}
    return found


def merge(tmp_path: Any, found: Any, **asked: str) -> dict[str, Any]:
    with edge_over(tmp_path, found) as client:
        sent = {"goal": GOAL, "task": REF, **asked}
        return tool(client, connected(client)["access_token"], "merge_pull_request", sent)


def test_it_presses_merge_where_muxxy_offers_one(tmp_path):
    found = planner()

    said = merge(tmp_path, found)

    assert not said["refused"], said["text"]
    assert said["facts"]["pull_request"] == PULL
    assert as_person(found)[-1] == SEND


@pytest.mark.parametrize(
    "found, asked, why",
    [
        (planner(allows=False), {}, "Your apps may not merge"),
        (planner(action="approve_change"), {}, "offers no Merge"),
        (planner(), {"task": "github:acme/web#5"}, "no task with this ref"),
        (planner(**{GOAL: goal(owner=ANA)}), {}, NO_SUCH_GOAL),
    ],
)
def test_it_merges_nothing_else(tmp_path, found, asked, why):
    said = merge(tmp_path, found, **asked)

    assert said["refused"] and why in said["text"]
    assert SEND not in as_person(found)
