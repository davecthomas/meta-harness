"""What a goal needs from the operator now, read from its records alone, as the actions a page offers."""

from meta_harness import said
from meta_harness.planner import actions

from .test_planner import _number, migrated, registry  # noqa: F401
from . import test_sizing
from .test_sizing import CHECKS, REPO, _goal, _sweep, _task

world = test_sizing.world  # the fixture, for the sweep test below

PR = "https://github.com/o/r/pull/7"


def _kinds(goal: dict, links: list[dict], tasks: list[dict], **more) -> list[tuple[str, str]]:
    return [
        (a["action"], a["ref"]) for a in actions.for_goal({"id": "g-1", "label": "mh:x", **goal}, links, tasks, **more)
    ]


def test_each_task_and_issue_that_waits_on_the_operator_gets_the_action_its_state_calls_for():
    links = [
        {"ref": "mh:i-1", "state": "open", "task_id": "t-1"},
        {"ref": "mh:i-2", "state": "open", "task_id": "t-2"},
        {"ref": "mh:i-3", "state": "open", "task_id": "t-3"},
        {"ref": "mh:i-4", "state": "open", "task_id": "t-4"},
        {"ref": "mh:i-5", "state": "open", "task_id": None, "held_reason": "sized large: 4 areas"},
        {"ref": "mh:i-6", "state": "closed", "task_id": "t-6"},
    ]
    tasks = [
        {"id": "t-1", "status": "ready", "pr_url": PR},
        {"id": "t-2", "status": "failed", "pr_url": None},
        {"id": "t-3", "status": "running", "pr_url": None},
        {"id": "t-4", "status": "review_unresolved", "pr_url": PR},
        {"id": "t-6", "status": "failed", "pr_url": None},
    ]
    active = {"status": "active", "auto_merge": False}

    found = actions.for_goal({"id": "g-1", "label": "mh:x", **active}, links, tasks)

    assert [(a["action"], a["ref"], a["task_id"]) for a in found] == [
        ("merge", "mh:i-1", "t-1"),
        ("retry", "mh:i-2", "t-2"),
        ("settle_review", "mh:i-4", "t-4"),
    ], "a running task and a closed issue need nothing, and no more than three are given"
    assert all(a["goal_id"] == "g-1" and a["label"] == "mh:x" for a in found)
    # With fewer ahead of it, the held issue is offered to be split or run.
    assert _kinds(active, links[4:], []) == [("split_or_run", "mh:i-5")]
    # A goal that merges by itself asks nobody to merge.
    assert _kinds({**active, "auto_merge": True}, links[:1], tasks[:1]) == []


def test_a_plan_is_offered_for_approval_only_when_it_can_be_approved():
    planning = {"status": "planning", "plan_task_id": None}

    assert _kinds(planning, [], [], plan={"version": 1, "invalid": []}) == [("approve_plan", "")]
    assert _kinds(planning, [], [], plan={"version": 1, "invalid": ["too large"]}) == [("fix_plan", "")]
    assert _kinds(planning, [], [], plan=None) == [], "no plan yet: the planner is drafting"
    resizing = {**planning, "plan_task_id": "t-9"}
    assert _kinds(resizing, [], [], plan={"version": 1, "invalid": ["too large"]}) == []
    # While a second model checks this version, nothing about the plan is asked: its findings may change it.
    assert _kinds(planning, [], [], plan={"version": 1, "invalid": [], "reviewing": True}) == []
    assert _kinds(planning, [], [], plan={"version": 1, "invalid": ["too large"], "reviewing": True}) == []
    fix = {"fixes": ["a gap"], "changes": ["Adds: a task"]}
    # While the planner's fix waits, the plan is not offered for approval: one decision at a time.
    assert [k for k, _ in _kinds(planning, [], [], plan={"version": 1, "invalid": []}, suggestion=fix)] == [
        "accept_fix"
    ]
    assert _kinds({"status": "budget_exhausted"}, [], []) == [("raise_budget", "")]


def test_a_suggested_step_gets_the_goals_own_needs_of_its_kind_or_the_way_to_the_goal():
    goal = {"id": "g-1", "label": "mh:x", "status": "active"}
    needs = [
        {"action": "merge", "ref": "mh:i-1", "task_id": "t-1"},
        {"action": "retry", "ref": "mh:i-2", "task_id": "t-2"},
        {"action": "merge", "ref": "mh:i-3", "task_id": "t-3"},
        {"action": "merge", "ref": "mh:i-4", "task_id": "t-4"},
    ]

    def kinds(wanted: str, about: dict = goal, given: list[dict] = needs) -> list[tuple[str, str]]:
        return [(b["action"], b.get("says") or b["ref"]) for b in actions.suggested(wanted, about, given)]

    assert kinds("merge") == [("merge", "mh:i-1"), ("merge", "mh:i-3")], "two at most"
    assert kinds("open_task") == [("merge", "mh:i-1"), ("retry", "mh:i-2")]
    assert kinds("raise_budget") == [("open_goal", "goal")], "the records hold no such need: open the goal"
    assert kinds("open_plan") == [("open_goal", "goal")], "an active goal's plan is approved already"
    assert kinds("open_plan", {**goal, "status": "planning"}, []) == [("open_goal", "plan")]
    assert kinds("next_steps", {**goal, "status": "met"}, []) == [("open_goal", "next_steps")]
    assert kinds("next_steps") == [("open_goal", "goal")], "a running goal has not left anything for later yet"


def test_each_action_says_what_its_button_is_for_from_the_records():
    """A row on the Overview carried "Accept the fix" with nothing to say what fix, or of what."""
    planning = {"id": "g-1", "label": "mh:x", "status": "planning", "plan_task_id": None}
    plan = {"version": 2, "invalid": [], "drafts": [{}, {}, {}]}
    fix = {"fixes": ["a gap"], "changes": ["Adds: track compaction after release"]}

    [accept] = actions.for_goal(planning, [], [], plan, fix)
    [approve] = actions.for_goal(planning, [], [], plan)

    assert (
        accept["what"]
        == "The planner drafted a fix for gaps in this goal's plan. Accepting it makes a new plan version."
    )
    assert accept["changes"] == ["Adds: track compaction after release"]
    assert approve["what"] == "The plan is ready, with 3 new tasks. None of its tasks start until you approve it."
    drafts = [{"draft_id": "api", "title": "Add the export API"}]
    [stuck] = actions.for_goal(
        planning,
        [],
        [],
        {
            **plan,
            "drafts": drafts,
            "invalid": ["the task api is too large for one pull request."],
            "invalid_facts": {
                "the task api is too large for one pull request.": {
                    "kind": "sized",
                    "draft_id": "api",
                    "large": True,
                    "missing": [],
                }
            },
        },
    )
    assert stuck["what"] == (
        'The plan can\'t be approved yet. "Add the export API" is too big for one pull request. Plan again to fix it.'
    )

    links = [
        {"ref": "mh:i-1", "state": "open", "task_id": "t-1", "title": "Export as CSV"},
        {"ref": "mh:i-2", "state": "open", "task_id": "t-2", "title": "Import"},
        {"ref": "mh:i-3", "state": "open", "task_id": None, "title": "Search", "held_reason": "sized large: 4 areas"},
    ]
    tasks = [
        {"id": "t-1", "status": "ready", "pr_url": PR, "name": "CSV export"},
        {"id": "t-2", "status": "failed", "pr_url": None, "title": "Import", "status_reason": "ran out of turns."},
    ]
    said = [a["what"] for a in actions.for_goal({"id": "g-1", "status": "active", "auto_merge": False}, links, tasks)]
    assert said == [
        "CSV export: PR #7 passed checks and review.",
        "Import failed. Muxxy recorded: ran out of turns. Retry runs it again.",
        "Search has not started. This issue is too large for one pull request, and Muxxy didn't split it. Press Split, "
        "or Run as one task.",
    ]
    spent = actions.for_goal({"id": "g-1", "status": "budget_exhausted", "max_usd": "40.00"}, [], [])
    assert spent[0]["what"] == "The goal has spent its budget of $40.00, so its work has stopped."


_PLANNING = {"id": "g-1", "status": "planning"}


def _core(decision: dict) -> dict:
    """The decision's sentence and buttons, without what a page draws around them."""
    return {key: decision[key] for key in ("state", "says", "buttons", "yolo_stop") if key in decision}


def test_a_running_review_offers_approve_now_as_a_link_and_no_button():
    plan = {"version": 2, "drafts": [{}]}
    review = {"state": "running", "version": 2, "model": "Gemini"}

    found = actions.plan_decision(_PLANNING, plan, review=review)

    assert found["state"] == "improving"
    assert found["buttons"] == []
    assert found["link"] == {"action": "approve_plan", "label": "Approve now"}
    assert "link" not in actions.plan_decision(_PLANNING, plan)


def test_a_canceled_review_of_an_older_version_offers_another():
    plan = {"version": 3, "drafts": [{}]}
    review = {"state": "canceled", "version": 2}

    found = actions.plan_decision(_PLANNING, plan, review=review, review_usd="4.00")
    bare = actions.plan_decision(_PLANNING, plan, review=review)
    same = actions.plan_decision(_PLANNING, plan, review={**review, "version": 3}, review_usd="4.00")

    assert [b["action"] for b in found["buttons"]][:2] == ["approve_plan", "review_plan"]
    assert found["buttons"][1]["label"] == "Review again (up to $4)"
    assert bare["buttons"][1]["label"] == "Review again"
    assert all(b["action"] != "review_plan" for b in same["buttons"])


def test_yolo_spend_stop_keeps_approve_for_a_ready_plan_and_stops_runs():
    goal = {"id": "g-1", "status": "planning", "autonomy": "yolo", "plan_task_id": None}
    plan = {"version": 1, "drafts": [{}]}
    reason = "planning has spent its limit"
    stop = "YOLO stopped: planning has spent its limit."

    ready = actions.plan_decision(goal, plan, yolo_stop=reason)
    assert ready["buttons"][0]["action"] == "approve_plan"
    assert ready.get("yolo_stop") is None

    invalid = actions.plan_decision(goal, {**plan, "invalid": ["too large"]}, yolo_stop=reason)
    assert _core(invalid) == {
        "state": "stopped",
        "says": stop,
        "buttons": [{"action": "replan", "label": "Plan again"}],
        "yolo_stop": stop,
    }

    stopped = actions.plan_decision(goal, {**plan, "stopped_at": "turns"}, yolo_stop=reason)
    assert stopped["buttons"][0]["action"] == "replan"
    assert stopped["yolo_stop"] == stop

    # Open serious findings: YOLO takes no step (Plan again is first and bounded), and the owner keeps Approve
    # with N open, as they have at every other autonomy.
    review = {"findings": [{"status": "open", "severity": "blocking", "says": "a problem"}], "counts": {"found": 1}}
    blocked = actions.plan_decision(goal, plan, review=review, yolo_stop=reason, planning_usd="2.00")
    assert _core(blocked) == {
        "state": "stopped",
        "says": stop,
        "buttons": [
            {"action": "replan", "label": "Plan again (up to $2)"},
            {"action": "approve_plan", "label": "Approve with 1 open"},
        ],
        "yolo_stop": stop,
    }
    two = {**review, "findings": [*review["findings"], {"status": "open", "severity": "blocking", "says": "another"}]}
    assert actions.plan_decision(goal, plan, review=two, yolo_stop=reason)["buttons"][1] == {
        "action": "approve_plan",
        "label": "Approve with 2 open",
    }


def test_a_plan_being_approved_says_its_progress_and_offers_no_button():
    plan = {"version": 1, "drafts": [{"draft_id": "a"}, {"draft_id": "b"}], "created": {"a": "o/r#1"}}

    waiting = actions.plan_decision(_PLANNING, plan)
    assert any(b["action"] == "approve_plan" for b in waiting["buttons"])

    running = actions.plan_decision(_PLANNING, {**plan, "approving": True})
    assert _core(running) == {
        "state": "approving",
        "says": "Starting the goal. Creating its tasks: 1 of 2 so far.",
        "buttons": [],
    }
    # Once the goal has started, the plan reads as approved, whatever the claim says.
    done = actions.plan_decision({"id": "g-1", "status": "active"}, {**plan, "approving": True})
    assert done["state"] == "approved"


def test_a_plan_reads_as_approved_only_when_it_was():
    plan = {"version": 1, "drafts": [{"draft_id": "a"}]}

    approved = actions.plan_decision({"status": "active", "plan_approved_at": "2026-11-29T10:00:00Z"}, plan)
    assert approved["says"] == "This plan is approved. Its 1 task is now part of the goal."
    # A goal from before approvals were dated, still running: its plan was approved.
    assert actions.plan_decision({"status": "active"}, plan)["says"].startswith("This plan is approved.")

    # Canceled or set aside while it was still planning: nobody approved this plan, and the page said they had.
    canceled = actions.plan_decision({"status": "canceled", "plan_approved_at": None}, plan)
    assert canceled["says"] == "This plan was not approved: the goal was canceled."
    assert canceled["buttons"] == [] and canceled["state"] == "not_approved", "its badge said Approved"
    assert canceled["starts"] == "", "no stage of it waits on an approval"
    assert approved["state"] == "approved" and approved["starts"] == ""
    assert (
        actions.plan_decision({"status": "paused"}, plan)["says"]
        == "This plan was not approved: the goal has not started."
    )
    # Paused after its plan was approved: still approved.
    assert actions.plan_decision({"status": "paused", "plan_approved_at": "x"}, plan)["says"].startswith(
        "This plan is approved."
    )


def test_a_merge_no_model_reviewed_says_so_and_never_says_it_passed_review():
    need = {"action": "merge"}
    task = {"title": "Export", "status": "ready", "status_reason": "the pull request has no reviewer: none is set"}
    said = actions.said(need, {"id": "g-1", "status": "active"}, None, task, None)
    assert said == "Export: no model could review its pull request. Review the change, then merge it."
    passed = {**task, "status_reason": "review round 1 came back clean"}
    assert actions.said(need, {"id": "g-1", "status": "active"}, None, passed, None).endswith(
        "passed checks and review."
    )


def test_a_task_the_kill_switch_stopped_needs_the_operator_with_or_without_a_goal():
    standing = {
        "owner": "operator",
        "situation": "stopped_by_switch",
        "reason": "the kill switch stopped it",
        "ask": "Retry it to continue",
    }
    task = {"id": "t-1", "title": "Add export", "status": "canceled", "stopped_by_switch": True, "standing": standing}

    (need,) = actions.for_task(task)

    assert need["action"] == "open_task" and need["task_id"] == "t-1"
    assert need["what"] == "Add export: the kill switch stopped it. Retry it to continue."
    assert actions.for_task({**task, "stopped_by_switch": False}) == []


def test_a_workflow_change_that_waits_is_said_and_opens_the_task():
    task = {"id": "t-1", "title": "Retry the download", "status": "running", "waiting_on": "workflow_change"}

    (need,) = actions.for_task(task)

    assert (need["action"], need["asks"]) == ("open_task", "Approve a workflow change")
    assert need["what"].startswith("Retry the download changed a workflow file. Nothing is pushed until you")


def test_a_planning_goal_whose_task_has_not_started_says_it_waits_and_offers_nothing():
    """The Plan page draws this state, so no page reads the goal's raw status to decide it (test_needs.py)."""
    found = actions.plan_decision({**_PLANNING, "plan_task_id": None}, None)
    assert (found["state"], found["buttons"]) == ("waiting", [])
    assert said.breaks(found["says"]) == []
    assert actions.plan_decision({**_PLANNING, "plan_task_id": "t-1"}, None)["state"] == "drafting"
    assert actions.plan_decision({**_PLANNING, "status": "active", "plan_task_id": None}, None)["state"] == "none"
    assert actions.plan_decision({**_PLANNING, "plan_task_id": None}, None, choosing=True)["state"] == "choosing"


# A GitHub connection missing a permission Muxxy asks for (github_user.SCOPE) is one need.

ACTIVE = {"status": "active", "auto_merge": False, "acts_as": "dave", "repos": ["acme/web"]}
SAYS = "Muxxy needs one more GitHub permission: to change workflow files"


def _held_access(ref: str) -> dict:
    return {
        "ref": ref,
        "state": "open",
        "task_id": None,
        "held_reason": "it changes .github/workflows/ci.yml, and Muxxy may not change a workflow file",
        "held_kind": "access",
    }


def test_a_connection_missing_a_scope_gets_one_need_at_every_level_and_none_once_it_has_it():
    from meta_harness import github_user

    missing = github_user.missing_scopes("repo")
    assert missing == ["workflow"]
    assert github_user.missing_scopes("repo,workflow") == []
    for autonomy in ("ask", "yolo"):
        found = actions.for_goal({"id": "g-1", **ACTIVE, "autonomy": autonomy}, [], [], missing=missing)
        assert [(a["action"], a["what"], a["scope"]) for a in found] == [("grant_github", SAYS, "workflow")]
    assert actions.for_goal({"id": "g-1", **ACTIVE}, [], [], missing=[]) == []


def test_a_scope_added_to_scope_brings_the_need_back_for_a_connection_made_before(monkeypatch):
    from meta_harness import github_user

    made_before = "repo workflow"
    assert github_user.missing_scopes(made_before) == []
    monkeypatch.setattr(github_user, "SCOPE", "repo workflow admin:org")
    assert github_user.missing_scopes(made_before) == ["admin:org"]
    found = actions.for_goal({"id": "g-1", **ACTIVE}, [], [], missing=github_user.missing_scopes(made_before))
    assert [(a["action"], a["scope"], a["what"]) for a in found] == [
        ("grant_github", "admin:org", "Muxxy needs one more GitHub permission: admin:org")
    ]


def test_three_issues_held_for_the_missing_permission_point_to_one_need():
    from meta_harness.planner import needs

    links = [_held_access(f"mh:i-{n}") for n in (1, 2, 3)]
    found = actions.for_goal({"id": "g-1", **ACTIVE}, links, [], missing=["workflow"])

    assert [(a["action"], a["issues"]) for a in found] == [("grant_github", ["mh:i-1", "mh:i-2", "mh:i-3"])]
    # Without the need, the same issues are asked about one by one: to take the workflow file out of their Paths,
    # never to split or run them, which the hold refuses.
    alone = actions.for_goal({"id": "g-1", **ACTIVE}, links, [], missing=[])
    assert [a["action"] for a in alone] == ["edit_issue"] * 3
    # Two goals of the same connection ask once, naming the issues of both.
    other = [{**a, "goal_id": "g-2", "issues": ["mh:i-9"]} for a in found]
    both = needs.one_each([*found, *other])
    assert len(both) == 1 and both[0]["issues"] == ["mh:i-1", "mh:i-2", "mh:i-3", "mh:i-9"]
    assert both[0]["what"] == f"{SAYS}. 4 issues change a workflow file and wait for it", "it counts both goals'"


def test_the_permission_need_counts_its_held_issues_the_same_before_and_after_the_goal_is_saved():
    """The New goal page counted the issues that wait for the permission, and the saved goal's need did not."""
    one = actions.for_goal({"id": "g-1", **ACTIVE}, [_held_access("mh:i-1")], [], missing=["workflow"])
    two = actions.for_goal(
        {"id": "g-1", **ACTIVE}, [_held_access("mh:i-1"), _held_access("mh:i-2")], [], missing=["workflow"]
    )
    [new] = actions.for_new_goal({"a#1": [".github/workflows/ci.yml"]}, ["workflow"], "dave")

    assert one[0]["what"] == new["what"] == f"{SAYS}. 1 issue changes a workflow file and waits for it"
    assert two[0]["what"] == f"{SAYS}. 2 issues change a workflow file and wait for it"
    assert actions.for_goal({"id": "g-1", **ACTIVE}, [], [], missing=["workflow"])[0]["what"] == SAYS


def test_issues_held_for_the_missing_permission_are_tried_again_at_the_next_sweep_after_approval(world, monkeypatch):
    from meta_harness import db
    from meta_harness.planner import store
    from meta_harness import code_hosts

    client, events, tracker, tasks, sizer = world
    access = {"why": "dave's GitHub connection was made without that permission. Press Reconnect GitHub in Settings"}

    async def why(repo):
        return access["why"]

    monkeypatch.setattr(code_hosts.GitHub, "why_no_workflows", staticmethod(why))
    goal = _goal(client)
    refs = []
    for n in range(3):
        body = f"Change workflow {n}, a different file each time.\n\nPaths: .github/workflows/ci{n}.yml\n\n{CHECKS}"
        ref = tracker.add(REPO, _number(), body=body, labels=[goal["label"]])
        tracker.issues[ref].author_association = "OWNER"
        refs.append(ref)

    assert sorted(_sweep(client, goal)["held"]) == sorted(refs)
    with db.connect(autocommit=True) as conn:
        links = store.links(conn, goal["id"])
    assert {link["held_kind"] for link in links} == {"access"}
    found = actions.for_goal(
        {"id": goal["id"], "status": "active", "label": goal["label"], "acts_as": "dave@example.com", "repos": [REPO]},
        links,
        [],
        missing=["workflow"],
    )
    assert [(a["action"], sorted(a["issues"])) for a in found] == [("grant_github", sorted(refs))]

    # The person approves: the connection now has the scope, and the next sweep runs the three.
    access["why"] = ""
    assert _sweep(client, goal)["held"] == []
    assert all(_task(tasks, ref) is not None for ref in refs)


def test_a_plan_with_a_task_that_loosens_a_guard_waits_for_a_persons_answer_at_every_level():
    """No task starts before a person answers, at YOLO too: the plan offers no approval, and the need says why."""
    from meta_harness.planner import plans, yolo

    gap = f"{plans.GUARD_GAP} the issue says 'remove the spend limit check'. Do it as asked?"
    plan = {"version": 1, "invalid": [], "gaps": [gap]}
    planning = {"status": "planning", "plan_task_id": None}
    assert _kinds(planning, [], [], plan=plan) == [("answer_plan", "")]
    for autonomy in ("ask", "yolo"):
        goal = {"id": "g-1", "label": "mh:x", "title": "g", **planning, "autonomy": autonomy}
        decision = actions.plan_decision(goal, plan)
        assert decision["state"] == "asks" and decision["buttons"] == []
        assert yolo.stopped(goal, decision) == "", "YOLO takes no step on it"
    said_now = actions.said({"action": "answer_plan"}, planning, None, None, plan)
    assert "No task starts until you answer" in said_now
    assert _kinds(planning, [], [], plan={**plan, "gaps": []}) == [("approve_plan", "")], "answered: it is approved"


def test_a_guard_question_comes_before_the_planners_fix_and_the_review():
    """YOLO presses a fix's first button: a fix that could drop the question must not be offered first, and
    "Approve now" during a review would be refused while it is open."""
    from meta_harness.planner import plans

    gap = f"{plans.GUARD_GAP} the issue says 'skip the review'. Do it as asked?"
    plan = {"version": 1, "invalid": [], "gaps": [gap], "review_due": True}
    goal = {"id": "g-1", "label": "mh:x", "title": "g", "status": "planning", "plan_task_id": None, "autonomy": "yolo"}
    fix = {"fixes": [{"gap": gap, "change": "drop it"}]}
    assert actions.plan_decision(goal, plan, suggestion=fix)["state"] == "asks"
    review = {"state": "running", "version": 1}
    decision = actions.plan_decision(goal, {**plan, "review_due": False}, review=review)
    assert decision["state"] == "asks" and "link" not in decision


def test_a_goal_with_no_repo_found_asks_its_owner_to_choose_them():
    goal = {"status": "planning", "repos": [], "repo_reasons": {}}

    found = actions.for_goal({"id": "g-1", "label": "mh:x", **goal}, [], [])

    assert [(a["action"], a["asks"]) for a in found] == [("no_repo_found", actions.ASKS["no_repo_found"])]
    assert found[0]["what"]
    # Before the pick, and once repos are set, nothing is asked.
    assert _kinds({**goal, "repo_reasons": None}, [], []) == []
    assert _kinds({**goal, "repos": ["o/r"], "repo_reasons": {"o/r": "why"}}, [], []) == []


WAITING = {"id": "g-1", "label": "", "status": "paused", "statement": "Export", "start_after": ["g-2"]}


def test_a_waiting_goal_with_something_to_plan_is_offered_start_now_and_one_with_nothing_the_goal_that_stopped():
    awaited = [{"id": "g-2", "title": "Crash", "status": "paused", "holds": []}]

    [start] = actions.for_goal(WAITING, [], [], awaited=awaited)
    [other] = actions.for_goal(WAITING, [], [], awaited=awaited, startable=False)

    assert (start["action"], start["asks"]) == ("resume", "Start now")
    assert start["what"] == "Export waits for Crash, which is paused."
    assert (other["action"], other["awaited_id"]) == (actions.AWAITED, "g-2")
    assert other["asks"] == actions.ASKS[actions.AWAITED]
    assert other["what"] == (
        "Export waits for Crash, which is paused. Other goals hold the issues this goal waits to take, so starting "
        "it now would find nothing to plan."
    )


def test_a_waiting_goal_with_nothing_to_plan_is_sent_to_the_stopped_goal_that_holds_its_issue():
    awaited = [
        {"id": "g-2", "title": "Crash", "status": "paused", "holds": []},
        {"id": "g-3", "title": "Login", "status": "budget_exhausted", "holds": ["o/r#4"]},
    ]

    [need] = actions.for_goal(WAITING, [], [], awaited=awaited, startable=False)

    assert need["awaited_id"] == "g-3"
    assert need["what"] == (
        "Export waits to take issues that Login holds, and Login is out of budget. Starting this goal now would "
        "find nothing to plan."
    )
    # Nothing it waits for has stopped: it waits, and nobody is asked.
    moving = [{**other, "status": "active"} for other in awaited]
    assert actions.for_goal(WAITING, [], [], awaited=moving, startable=False) == []


def test_a_health_needs_title_is_its_summarys_first_sentence_whole_and_its_what_goes_on_from_there():
    """The summary splits as said.sentences splits it: an abbreviation ends no sentence."""
    problem = {"summary": "The planner, e.g. its sweep, stopped. The task waits for a person.", "service": "planner"}
    for need in (actions.file_need(problem), actions.send_need(problem)):
        assert need["title"] == "The planner, e.g. its sweep, stopped"
        assert need["what"].startswith("The task waits for a person. ")


def test_a_need_is_served_as_one_sentence_and_a_trackers_error_is_its_raw():
    sentence = "The planner logged a problem."
    plain = actions.said_of({"what": f"{sentence} Start a goal to fix it."})
    assert plain["text"] == f"{sentence} Start a goal to fix it."
    assert plain["raw_by"] == "muxxy"
    assert set(plain["wordings"].values()) == {plain["text"]}

    need = actions.file_need({"message": "boom", "service": "planner", "filing_error": "tracker said 422."})
    said = actions.said_of(need)
    assert said["raw"] == "tracker said 422"
    assert said["raw_by"] == "outside"
    assert "tracker said 422" not in said["text"]
    assert "Muxxy could not file it. File it as an issue" in said["text"]
