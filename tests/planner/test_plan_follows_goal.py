"""A plan that waits follows its goal's issues (planner/planning.py follow, planner/plans.py left and unsplit).

A plan once kept the verdict it was saved with: removing an issue that its plan split into too many tasks left the
plan refused, its need in Needs you and the Inbox, and YOLO's stop, for an issue the goal no longer had."""

import pytest

from meta_harness.planner import actions, needs, plans

from .test_intake import _goal, _made, _planning, _turn_of_plan, budgets_stop, client, parts, yolo_offered  # noqa: F401
from .test_label_watch import _turn
from .test_planner import OPERATOR, REPO, _label, _number, migrated, registry  # noqa: F401
from .test_planning import draft, planned, untracked  # noqa: F401
from .test_planning import _plan as _run_ends

CHECKS = "Do it.\n\n## Acceptance checks\n\n- make test"


def _item(ref, decision="keep", replaced_by=(), depends_on=()):
    return {
        "ref": ref,
        "decision": decision,
        "kind": "",
        "reason": "",
        "depends_on": list(depends_on),
        "replaced_by": list(replaced_by),
    }


def _plan(items, drafts, issues=None):
    return {
        "items": items,
        "drafts": drafts,
        "issues": issues if issues is not None else [{"ref": i["ref"], "repo": REPO, "title": ""} for i in items],
    }


def test_an_issue_that_left_takes_its_decision_and_the_tasks_that_replaced_it():
    plan = _plan(
        [_item("a", "split", ["a1", "a2", "shared"]), _item("b", "split", ["shared"]), _item("c")],
        [draft("a1"), draft("a2", ("a1",)), draft("shared"), draft("later", ("a2", "shared"))],
    )

    drafts, items, issues = plans.left(plan, {"a"})

    assert [d["draft_id"] for d in drafts] == ["shared", "later"], "a task another split names stays"
    assert drafts[1]["depends_on"] == ["shared"], "nothing waits on a task that went"
    assert [i["ref"] for i in items] == ["b", "c"] and [i["ref"] for i in issues] == ["b", "c"]


def test_a_kept_issue_that_left_goes_and_nothing_waits_on_it():
    plan = _plan([_item("a"), _item("b", depends_on=("a",))], [draft("x", ("a",))])

    drafts, items, issues = plans.left(plan, {"a"})

    assert drafts[0]["depends_on"] == [] and items == [_item("b")] and [i["ref"] for i in issues] == ["b"]


def test_an_issue_the_plan_leaves_out_keeps_its_decision_and_a_plan_with_nothing_gone_is_unchanged():
    plan = _plan([_item("a", "leave_out"), _item("b")], [draft("x")])

    assert plans.left(plan, {"a"}) == (plan["drafts"], plan["items"], plan["issues"])
    assert plans.left(plan, set()) == (plan["drafts"], plan["items"], plan["issues"])


@pytest.mark.parametrize("now", ["keep", "leave_out"])
def test_an_edit_that_no_longer_splits_an_issue_drops_the_tasks_that_replaced_it(now):
    before = _plan([_item("a", "split", ["a1", "a2"]), _item("b", "split", ["a2"])], [])
    edited = [_item("a", now, ["a1", "a2"]), _item("b", "split", ["a2"])]

    drafts, items = plans.unsplit(before, [draft("a1"), draft("a2"), draft("new")], edited)

    assert [d["draft_id"] for d in drafts] == ["a2", "new"], "a task another split names, and a new one, stay"
    assert items[0]["replaced_by"] == [] and items[1]["replaced_by"] == ["a2"]


# --- through the service ---


def _waiting(api, fakes, split=1, kept=0):
    """A watching goal at Standard whose intake planned the issues that joined: the first `split` of them split
    into two new tasks each, the next `kept` run as they are. Returns the goal, the split refs and the kept."""
    events, tracker, tasks = fakes
    label = _label()
    goal = _made(api, label)
    refs = [tracker.add(REPO, _number(), body=CHECKS, labels=[label], title=f"Fix {n}") for n in range(split + kept)]
    _turn(api.app)
    [run] = _planning(tasks, goal)
    for n, ref in enumerate(refs[:split]):
        parts_of = [f"p{n}a", f"p{n}b"]
        events.emit(
            "issue_planned",
            {"ref": ref, "decision": "split", "reason": "Two parts.", "replaced_by": parts_of},
            task_id=run["id"],
        )
        for part in parts_of:
            events.emit("issue_drafted", draft(part), task_id=run["id"])
    for ref in refs[split:]:
        events.emit("issue_planned", {"ref": ref, "decision": "keep", "reason": "Ready."}, task_id=run["id"])
    run["status"] = "closed"
    _turn_of_plan(api, goal)
    return goal, refs[:split], refs[split:]


def _newest(api, goal):
    return api.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).json()["plan"]


def _asks(goal):
    return [n["action"] for n in needs.of_goal(_goal(goal["id"]), [])]


@pytest.mark.db
def test_removing_every_issue_an_intake_plans_ends_the_intake_and_nothing_asks(client, parts):  # noqa: F811
    events, _, _ = parts
    goal, split, _ = _waiting(client, parts, split=2)
    assert "approve_plan" in _asks(goal)

    for ref in split:
        gone = client.delete(f"/v1/goals/{goal['id']}/issues/{ref.replace('#', '%23')}", headers=OPERATOR)
        assert gone.status_code == 200, gone.text

    plan = _newest(client, goal)
    assert (plan["drafts"], plan["items"], plan["issues"], plan["invalid"]) == ([], [], [], [])
    assert _goal(goal["id"])["intake_at"] is None, "the intake has nothing left to plan"
    assert not {"approve_plan", "replan"} & set(_asks(goal))
    assert events.types().count("plan_saved") == 3, "the run's plan, then one version for each issue removed"


@pytest.mark.db
def test_removing_a_split_issue_keeps_the_rest_of_the_intakes_plan_waiting_and_clears_its_warning(client, parts):  # noqa: F811
    goal, [ref], [kept] = _waiting(client, parts, split=1, kept=1)

    assert (
        client.delete(f"/v1/goals/{goal['id']}/issues/{ref.replace('#', '%23')}", headers=OPERATOR).status_code == 200
    )

    plan = _newest(client, goal)
    assert [i["ref"] for i in plan["items"]] == [kept] and plan["drafts"] == [] and plan["invalid"] == []
    assert ref.split(":")[-1] in (plan.get("note") or ""), "the version says why it changed"
    assert _goal(goal["id"])["intake_at"], "the intake still plans the issue that stayed"
    assert "approve_plan" in _asks(goal)


@pytest.mark.db
def test_leaving_out_a_split_issue_on_the_plan_tab_drops_its_tasks(client, parts):  # noqa: F811
    goal, [ref], [kept] = _waiting(client, parts, split=1, kept=1)
    plan = _newest(client, goal)
    items = [{**i, "decision": "leave_out", "reason": "Not now."} if i["ref"] == ref else i for i in plan["items"]]

    edited = client.put(
        f"/v1/goals/{goal['id']}/plan", json={"drafts": plan["drafts"], "items": items}, headers=OPERATOR
    )

    assert edited.status_code == 200, edited.text
    after = _newest(client, goal)
    assert after["drafts"] == [], "the parts went with the split"
    assert [(i["ref"], i["decision"], i["replaced_by"]) for i in after["items"]] == [
        (ref, "leave_out", []),
        (kept, "keep", []),
    ]


@pytest.mark.db
def test_a_goal_of_picked_issues_still_being_planned_drops_a_removed_issue_from_its_waiting_plan(planned):  # noqa: F811
    api, events, github, tasks, _ = planned
    split, kept = (github.add(REPO, _number(), body=CHECKS, title=title) for title in ("Crash on save", "Wrong total"))
    made = api.post(
        "/v1/goals", json={"statement": "Fix bugs", "repos": [REPO], "refs": [split, kept]}, headers=OPERATOR
    )
    assert made.status_code == 201, made.text
    goal = made.json()
    shown = _run_ends(
        api,
        events,
        tasks,
        goal,
        [
            ("issue_planned", {"ref": split, "decision": "split", "reason": "Two parts.", "replaced_by": ["a", "b"]}),
            ("issue_drafted", draft("a")),
            ("issue_drafted", draft("b")),
            ("issue_planned", {"ref": kept, "decision": "keep", "reason": "Ready."}),
        ],
    )
    assert [d["draft_id"] for d in shown["plan"]["drafts"]] == ["a", "b"]

    gone = api.delete(f"/v1/goals/{goal['id']}/issues/{split.replace('#', '%23')}", headers=OPERATOR)

    assert gone.status_code == 200, gone.text
    plan = _newest(api, goal)
    assert plan["drafts"] == [] and [i["ref"] for i in plan["items"]] == [kept] and plan["invalid"] == []
    assert _goal(goal["id"])["status"] == "planning" and "approve_plan" in _asks(goal)


def test_a_watching_goals_issue_waiting_for_its_plan_says_muxxy_is_planning_it():
    link = {"ref": "VL-1", "held_reason": "Muxxy is planning it.", "held_kind": "after_plan"}

    watching = actions.held_view(link, muxxy_lifts=True)
    other = actions.held_view(link)

    assert watching["held_said"]["text"].startswith("Muxxy is planning this issue.")
    assert watching["held_kind"] == other["held_kind"] == "after_plan", "what lifts it stays the same"
    assert other["held_said"]["text"].startswith("This issue joined the goal after its plan was approved.")
