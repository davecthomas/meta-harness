"""The plan as a person deciding on it needs it: its state, its one decision, a few figures, and its versions."""

from psycopg.types.json import Jsonb

from meta_harness import db
from meta_harness.planner import actions, plan_view, store

from .test_planner import OPERATOR, migrated, registry  # noqa: F401
from .test_planning import REPO, _feature, _planned, draft
from .test_planning import world  # noqa: F401

GOAL = {"id": "g-1", "status": "planning", "plan_task_id": None, "max_usd": "100.00"}
BY_SIZE = {"small": "3.00", "medium": "8.00", "large": "20.00"}


def _plan(**fields) -> dict:
    return {
        "drafts": [draft("store"), draft("api", ("store",))],
        "invalid": [],
        "gaps": [],
        "stopped_at": None,
        **fields,
    }


def test_the_plans_figures_are_an_upper_bound_from_each_tasks_size():
    sized = [{**draft("store"), "size": "small"}, {**draft("api", ("store",)), "size": "medium"}, draft("ui")]

    found = plan_view.glance(GOAL, _plan(drafts=sized, gaps=["A question."]), BY_SIZE, parallel=1)

    assert found["tasks"] == 3 and found["repos"] == [REPO]
    assert found["may_spend_usd"] is None and found["unsized"] == 1, "no figure is guessed for a task not sized"
    whole = plan_view.glance(GOAL, _plan(drafts=sized[:2]), BY_SIZE, parallel=1)
    assert whole["may_spend_usd"] == "11.00" and whole["unsized"] == 0
    assert found["budget_usd"] == "100.00"
    assert found["can_start"] == 1, "two wait for nothing, and the goal runs one at a time"
    assert found["open_questions"] == 1
    # Past planning its tasks say what runs: a canceled goal's plan said 7 could start right away.
    for status in ("canceled", "active", "paused"):
        assert plan_view.glance({**GOAL, "status": status}, _plan(drafts=sized), BY_SIZE, 1)["can_start"] is None


def test_a_version_is_compared_with_the_last_an_operator_made_else_the_planners_first():
    row = lambda v, source, by: {"version": v, "source": source, "created_by": by}  # noqa: E731

    assert plan_view.baseline([row(1, "planned", "planner")]) is None
    assert plan_view.baseline([row(1, "planned", "planner"), row(2, "suggested", "planner")]) == 1
    assert (
        plan_view.baseline([row(1, "planned", "planner"), row(2, "planned", "planner"), row(3, "suggested", "planner")])
        == 1
    )
    edited = [row(1, "planned", "planner"), row(2, "edited", "dave")]
    assert plan_view.baseline(edited) is None, "a version an operator made is what the next is compared with"
    assert plan_view.baseline([*edited, row(3, "planned", "planner")]) == 2
    # A plan made after one whose tasks became issues is compared with nothing before it: it plans the goal's
    # later work, and beside the built plan it read as that plan's tasks removed.
    built = [row(1, "planned", "planner"), {**row(2, "suggested", "planner"), "built": True}]
    assert plan_view.baseline([*built, row(3, "planned", "planner")]) is None
    assert plan_view.baseline([*built, row(3, "planned", "planner"), row(4, "suggested", "planner")]) == 3


def test_a_plan_ready_to_approve_asks_one_thing_and_says_what_it_may_spend():
    sized = [{**draft("store"), "size": "large"}, {**draft("api", ("store",)), "size": "large"}]
    glance = plan_view.glance(GOAL, _plan(drafts=sized), BY_SIZE, parallel=None)
    # A plan with a task not sized yet names no figure, on its sentence or its button.
    bare = actions.plan_decision(GOAL, _plan(), plan_view.glance(GOAL, _plan(), BY_SIZE, None), planning_usd="4.00")
    assert (
        bare["says"] == "2 tasks in 1 repo. Approve the plan to start its 2 tasks."
        and bare["buttons"][0]["label"] == "Approve and start"
    )

    found = actions.plan_decision(GOAL, _plan(), glance, planning_usd="4.00")

    assert found["state"] == "ready"
    assert (
        found["says"]
        == "2 tasks in 1 repo. Running them may spend up to $40 of your $100 budget. Approve the plan to start its 2 tasks."
    )
    assert found["buttons"] == [
        {"action": "approve_plan", "label": "Approve and start"},
        {"action": "replan", "label": "Plan again (up to $4)"},
    ]
    # A budget is a hard cap, and the plan says when it asks for more.
    tight = actions.plan_decision({**GOAL, "max_usd": "30.00"}, _plan(), {**glance, "budget_usd": "30.00"})
    assert "Running all of them may spend up to $40, more than your $30 budget." in tight["says"]
    assert [b["label"] for b in tight["buttons"]] == [
        "Approve and start",
        "Raise the budget",
        "Plan again",
    ], "the button names what approving can spend, and raising the budget is offered beside it"


def test_each_state_of_a_plan_has_its_sentence_and_its_buttons_the_recommended_one_first():
    said = lambda goal, plan, **more: actions.plan_decision(goal, plan, planning_usd="4.00", **more)  # noqa: E731

    drafting = said({**GOAL, "plan_task_id": "t-1"}, None)
    assert (drafting["state"], drafting["says"], drafting["buttons"]) == (
        "drafting", "The planner task is writing the plan.", []
    )  # fmt: skip
    improving = said({**GOAL, "plan_task_id": "t-2"}, _plan())
    assert improving["state"] == "improving" and improving["buttons"] == [], "nothing is asked while it works"
    # Once the run ends, the page names the step Muxxy is on until it saves the plan (VL-15420).
    written = {**GOAL, "plan_task_id": "t-1"}
    sizing = said(written, None, step={"step": "sizing", "sized": 7, "of": 22})
    assert (sizing["state"], sizing["says"]) == (
        "drafting",
        "The plan is written. Muxxy has checked the size of 7 of its 22 tasks.",
    )
    writing = said(written, None, step={"step": "writing"})
    assert writing["says"] == "The plan is written. Muxxy is rewriting it in plain words."
    assert said(written, None, step={"step": "reading"})["says"] == "The plan is written. Muxxy is reading its tasks."
    resized = said({**GOAL, "plan_task_id": "t-2"}, _plan(), step={"step": "sizing", "sized": 1, "of": 1})
    assert resized["says"] == "The new version is written. Muxxy has checked the size of 1 of its 1 task."
    # A run that failed, was canceled or stopped at a limit did not write its plan, though Muxxy sizes what it drafted.
    ended = said(written, None, step={"step": "sizing", "sized": 2, "of": 5, "wrote": False})
    assert ended["says"] == "The planner task has ended. Muxxy has checked the size of 2 of its 5 tasks."
    stopped = said(GOAL, _plan(stopped_at="turns", invalid=["planning stopped at its turns limit"]))
    assert stopped["says"] == "Planning stopped at its turns limit with 2 tasks drafted."
    assert stopped["buttons"] == [{"action": "replan", "label": "Carry on planning (up to $4)"}]
    large = "the task api is too large for one pull request."
    sized = {large: {"kind": "sized", "draft_id": "api", "large": True, "missing": []}}
    blocked = said(GOAL, _plan(invalid=[large, "another"], invalid_facts=sized))
    assert blocked["state"] == "cannot_approve"
    assert blocked["says"] == (
        'This plan can\'t be approved yet: it has 2 problems. "Build api" is too big for one pull request.'
    )
    assert [b["action"] for b in blocked["buttons"]] == ["replan"]
    waiting = said(GOAL, _plan(), suggestion={"fixes": [{"gap": "g", "change": "c"}]})
    assert waiting["says"] == "The planner drafted a fix for 1 gap in this plan."
    assert [b["label"] for b in waiting["buttons"]] == ["Accept the fix", "Keep the plan as it is"]
    approved = said({**GOAL, "status": "active"}, _plan())
    assert approved["state"] == "approved" and approved["buttons"] == []
    # Every sentence fits the decision bar: two sentences at most, and no list.
    for found in (improving, stopped, blocked, waiting, approved):
        assert found["says"].count(". ") <= 1 and len(found["says"]) <= 280, found["says"]


def test_the_plan_api_gives_the_decision_the_figures_the_changes_and_the_versions(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _feature(client)
    first = _planned(client, events, tasks, goal, [draft("store"), draft("api")])

    assert first["decision"]["state"] == "ready" and first["changes"] is None, "the first version changes nothing"
    assert first["glance"]["tasks"] == 2 and first["glance"]["repos"] == [REPO]
    assert [b["action"] for b in first["decision"]["buttons"]] == ["approve_plan", "replan"]

    client.post(f"/v1/goals/{goal['id']}/replan", json={"note": "Add tests."}, headers=OPERATOR)
    working = client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).json()
    assert working["decision"]["state"] == "improving" and working["decision"]["buttons"] == []
    second = _planned(client, events, tasks, goal, [draft("tests", ("api",))])

    assert second["changes"]["from_version"] == 1 and second["changes"]["lines"] == ["1 task added"]
    assert second["changes"]["diff"]["added"] == [{"id": "tests", "title": "Build tests"}]
    history = client.get(f"/v1/goals/{goal['id']}/plan/versions", headers=OPERATOR).json()["versions"]
    assert [(v["version"], v["source"], v["tasks"]) for v in history] == [(1, "planned", 2), (2, "planned", 3)]


def _saved(conn, goal_id: str, version: int, items: list[dict], **more) -> None:
    conn.execute(
        "INSERT INTO planner.plan (goal_id, version, drafts, invalid, source, created_by, items, issues, created) "
        "VALUES (%s, %s, %s, '[]', 'planned', 'planner', %s, '[]', %s)",
        (goal_id, version, Jsonb(more.get("drafts", [])), Jsonb(items), Jsonb(more.get("created", {}))),
    )


def test_the_earlier_list_holds_what_approved_plans_decided_as_it_stands_for_each_issue(world):  # noqa: F811
    client, *_ = world
    goal = _feature(client)["id"]
    person, kept, removed, made = (f"github:{REPO}#{n}-{goal}" for n in range(4))

    def item(ref: str, decision: str = "keep", **more) -> dict:
        return {"ref": ref, "decision": decision, "reason": "Why.", **more}

    with db.session(autocommit=True) as conn:
        _saved(
            conn,
            goal,
            100,
            [item(person, "leave_out", kind="person"), item(kept), item(removed)],
            drafts=[draft("store"), draft("api", ("store",))],
            created={"store": kept, "api": made},
        )
        # Nobody approved this one, which would have left an issue out, and a later plan took its place.
        _saved(conn, goal, 101, [item(kept, "leave_out")])
        _saved(conn, goal, 102, [])
        store.plan_for_person(conn, goal, person, REPO, "Needs a person: turn it on", None)
        for ref in (kept, removed, made):
            store.plan_keep(conn, goal, ref, REPO, [])
        store.drop_ref(conn, goal, removed)
        found = {i["ref"]: i for i in plan_view.earlier(conn, goal)}

    # What a plan leaves for a person is the goal's still, and someone has to do it. One a person removed is not.
    assert set(found) == {person, kept, made}
    assert (found[person]["decision"], found[person]["kind"]) == ("leave_out", "person")
    assert (found[kept]["decision"], found[kept]["version"]) == ("keep", 100)
    # A task the plan wrote is listed as the issue it became, and what it waits on by the issue that became.
    assert (found[made]["decision"], found[made]["depends_on"]) == ("keep", [kept])


def _kept(*refs: str) -> dict:
    return {
        "issues": [{"ref": r, "repo": REPO, "title": r} for r in refs],
        "items": [{"ref": r, "decision": "keep", "kind": "", "reason": "", "depends_on": []} for r in refs],
    }


def test_picked_issues_run_as_they_are_count_as_tasks():
    kept = _plan(drafts=[], **_kept("a#1", "a#2", "a#3"))

    found = plan_view.glance(GOAL, kept, BY_SIZE, parallel=None)

    assert found["tasks"] == 3 and found["repos"] == [REPO] and found["can_start"] == 3
    mixed = plan_view.glance(GOAL, _plan(**_kept("a#1")), BY_SIZE, parallel=None)
    assert mixed["tasks"] == 3, "two new tasks and one picked issue"
    says = actions.plan_decision(GOAL, kept, found)["says"]
    assert says.startswith("3 tasks in 1 repo.") and "Approve the plan to start its 3 tasks." in says


def _sized_plan() -> dict:
    sizes = ("small", "medium", None, "huge")
    return _plan(drafts=[{**draft(f"t{n}"), **({"size": size} if size else {})} for n, size in enumerate(sizes)])


def test_each_new_task_is_read_with_the_spend_limit_of_its_size_and_the_owners_own(monkeypatch):
    from meta_harness import overrides
    from meta_harness.planner import plan_api

    monkeypatch.setattr(plan_api.config_store, "current_document", lambda name: {"max_task_usd": "50"})
    monkeypatch.setattr(plan_api.config_store, "max_parallel", lambda: 4)
    monkeypatch.setattr(plan_api.advanced, "value", lambda name: dict(BY_SIZE))
    monkeypatch.setattr(plan_api.owners, "owner_of", lambda goal: "ana")
    mine = {}
    monkeypatch.setattr(overrides, "of", lambda user: mine)

    def read() -> list[tuple[str, str | None]]:
        by_size, _ = plan_api._limits(GOAL)
        return [(d["size"], d["limit_usd"]) for d in plan_view.sized_drafts(_sized_plan(), by_size)]

    # No size, or a size with no limit, has none.
    assert read() == [("small", "3.00"), ("medium", "8.00"), ("", None), ("huge", None)]
    mine["budgets"] = {"medium": "5"}
    assert read()[1] == ("medium", "5.00"), "the owner's own limit for the size applies"


def test_a_reader_who_may_not_see_the_spend_gets_each_tasks_size_and_no_limit():
    from meta_harness import owners

    plan = {"drafts": plan_view.sized_drafts(_sized_plan(), BY_SIZE)}

    hidden = owners.drop_spend(plan)

    assert [d["size"] for d in hidden["drafts"]] == ["small", "medium", "", "huge"]
    assert all("limit_usd" not in d for d in hidden["drafts"])
    assert all("limit_usd" in d for d in plan["drafts"]), "a reader who may see it is served it"
