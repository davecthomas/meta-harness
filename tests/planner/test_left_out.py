# Created by the meta-harness in run t-d4b8df2818a2:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""An approved plan tells each issue it leaves out: the goal, the reason and what the issue waits on."""

import asyncio

from meta_harness.planner import left_out, planning
from meta_harness.run_service import provenance

from .test_planner import OPERATOR, Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import _labeled, _plan, planned, untracked  # noqa: F401


def test_of_plan_lists_plain_leave_outs_with_their_title_reason_and_waits():
    plan = {
        "issues": [{"ref": "jira:VL-1", "title": "Old export"}, {"ref": "jira:VL-2", "title": "Keep me"}],
        "items": [
            {
                "ref": "jira:VL-1",
                "decision": "leave_out",
                "kind": "same_work",
                "reason": "Done twice.",
                "depends_on": ["jira:VL-2"],
            },
            {"ref": "jira:VL-2", "decision": "keep", "kind": "", "reason": "", "depends_on": []},
            {
                "ref": "jira:VL-3",
                "decision": "leave_out",
                "kind": "person",
                "reason": "Grant it.",
                "depends_on": [],
            },
        ],
    }

    [found] = left_out.of_plan(plan)

    assert (found.ref, found.title, found.kind, found.reason, found.waits_on) == (
        "jira:VL-1",
        "Old export",
        "same_work",
        "Done twice.",
        ["jira:VL-2"],
    )


def _approve(client, goal: dict):
    answered = client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR)
    assert answered.status_code == 200, answered.text


def _told(github, ref: str) -> list[str]:
    return [body for where, body in getattr(github, "comments", []) if where == ref]


def test_an_approved_plan_comments_once_on_the_issue_it_leaves_out(planned):  # noqa: F811
    client, events, github, tasks, _ = planned
    goal, (keep, out) = _labeled(client, github, ["Crash on save", "Old export"])
    _plan(
        client,
        events,
        tasks,
        goal,
        [
            ("issue_planned", {"ref": keep, "decision": "keep", "reason": "Ready."}),
            ("issue_planned", {"ref": out, "decision": "leave_out", "reason": "The export was removed in 2.0."}),
        ],
    )

    _approve(client, goal)

    [comment] = _told(github, out)
    assert goal["id"] in comment and "The export was removed in 2.0." in comment
    assert "waits on" not in comment
    assert provenance.parse(comment)[-1]["goal"] == goal["id"]
    assert _told(github, keep) == []

    # An approval asked again after the first settled it (a tracker refusal cut it short) tells nobody twice.
    again = asyncio.run(planning.approve(goal, github, events, "dave", originals=github))
    assert again["version"] == 1
    assert len(_told(github, out)) == 1


def test_a_left_out_issue_that_waits_on_another_names_it(planned):  # noqa: F811
    client, events, github, tasks, _ = planned
    goal, (keep, out) = _labeled(client, github, ["Crash on save", "Old export"])
    _plan(
        client,
        events,
        tasks,
        goal,
        [
            ("issue_planned", {"ref": keep, "decision": "keep", "reason": "Ready."}),
            (
                "issue_planned",
                {"ref": out, "decision": "leave_out", "reason": "Not needed yet.", "depends_on": [keep]},
            ),
        ],
    )

    _approve(client, goal)

    [comment] = _told(github, out)
    assert f"waits on #{keep.rsplit('#', 1)[-1]}" in comment
