"""What needs the operator is decided in one place, and every page reads that one answer."""

import re
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from meta_harness.planner import actions
from meta_harness.supervisor.goals import goal_standing

from .test_planner import OPERATOR, Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import WritingTracker, _feature, _planned, draft

ROOT = Path(__file__).resolve().parents[2]
PR = "https://github.com/o/r/pull/7"


@pytest.fixture
def world():
    from meta_harness.planner.service import create_app

    events, tasks = Events(), FakeTasks()
    app = create_app(
        events, WritingTracker(), tasks, operator_keys={"op-key": "dave"}, service_keys={}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        yield client, events, tasks


def _mine(client, goal_id: str) -> list[dict]:
    return [n for n in client.get("/v1/needs", headers=OPERATOR).json()["needs"] if n["goal_id"] == goal_id]


def test_a_plan_waiting_for_approval_needs_the_operator_everywhere_at_once(world):
    """The Overview's report said a plan waited for approval while the list under it, the tile and the goal's
    own badge said nothing needed anyone: each had its own rules."""
    client, events, tasks = world
    goal = _feature(client, statement="Add exports")
    assert _mine(client, goal["id"]) == [], "a plan still being drafted needs nobody"
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["standing"]["state"] == "held"

    _planned(client, events, tasks, goal, [draft("store"), draft("api", ("store",))])

    [need] = _mine(client, goal["id"])
    assert (need["action"], need["asks"], need["goal"]) == ("approve_plan", "Approve the plan", "Add exports")
    assert need["what"] == "The plan is ready, with 2 new tasks. None of its tasks start until you approve it."
    assert need["key"] == f"approve_plan:{goal['id']}"
    # The goal's own badge, its panel and the Overview's report rows say the same, from the same list.
    standing = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["standing"]
    assert (standing["state"], standing["reason"]) == ("needs_you", "its plan waits for you")
    panel = client.get(f"/v1/goals/{goal['id']}/updates", headers=OPERATOR).json()["needs"]
    assert [n["action"] for n in panel] == ["approve_plan"]

    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    assert not [n for n in _mine(client, goal["id"]) if n["action"] == "approve_plan"], "approved: asked no more"


def test_a_tasks_place_in_the_list_is_the_task_managers_word_not_its_status():
    failed = {"id": "t-1", "status": "failed", "pr_url": None}
    mine = {"owner": "operator", "situation": "failed", "reason": "it failed twice", "since": "2026-11-23T10:00:00Z"}
    its = {"owner": "supervisor", "situation": "retrying", "reason": "it retries", "since": "2026-11-23T10:00:00Z"}

    assert actions.waits_on_operator(failed), "not looked at yet: judged by its status"
    assert actions.waits_on_operator({**failed, "standing": mine})
    assert not actions.waits_on_operator({**failed, "standing": its}), "the Task Manager is about to retry it"
    assert not actions.waits_on_operator({**failed, "standing": {**mine, "situation": "goal_not_active"}})
    assert actions.waits_on_operator({"id": "t-2", "status": "running", "standing": mine}), "stuck, and the operator's"
    assert not actions.waits_on_operator({"id": "t-3", "status": "ready", "pr_url": PR}, auto_merge=True)


def test_each_need_says_what_it_asks_and_a_task_of_no_goal_is_listed_too():
    budget = {"id": "t-1", "title": "Export", "status": "running", "waiting_on": "budget", "external_ref": "mh:i-1"}
    asked = {**budget, "budget_request": {"for": "task", "add_usd": "2.5"}}
    review = {"id": "t-2", "title": "Import", "status": "running", "waiting_on": "review", "external_ref": "mh:i-2"}

    [limit] = actions.for_task(budget)
    assert (limit["action"], limit["asks"], limit["title"], limit["goal_id"]) == (
        "open_task",
        "Raise the spend limit",
        "Export",
        "",
    )
    assert actions.for_task(asked)[0]["asks"] == "Grant $2.50 more"
    assert actions.for_task(review)[0]["asks"] == "Decide on the review"
    assert actions.for_task({"id": "t-3", "title": "Done", "status": "closed", "waiting_on": "review"}) == []
    over = {"id": "g-1", "status": "active", "budget_state": "over", "max_usd": "40.00"}
    [past] = actions.for_goal(over, [], [])
    assert (past["action"], past["asks"]) == ("raise_budget", "Over budget")
    assert past["what"] == "The goal is past its budget of $40.00 and keeps running."
    assert set(actions.ASKS) >= {*actions.ACTIONS, *actions.STATE_ACTIONS} - {"open_task"} | {"open_task"}


def test_a_goal_being_planned_is_held_until_its_plan_waits_on_the_operator():
    assert goal_standing("planning", [])["state"] == "held"
    waiting = goal_standing("planning", [], plan_waits=True)
    assert (waiting["state"], waiting["ask"]) == (
        "needs_you",
        "Read the plan on its page, then approve it or ask for a new one.",
    )
    assert goal_standing("active", [], plan_waits=True)["state"] != "needs_you", "only a goal being planned"


def test_every_place_that_says_what_needs_the_operator_reads_the_one_list():
    """A new page or control that works it out for itself is how they came to disagree."""
    planner = ROOT / "src" / "meta_harness" / "planner"
    service, overview = (planner / "service.py").read_text(), (planner / "overview.py").read_text()
    # The goal's badge, the goal's panel, the report's facts and buttons, and the answers' buttons.
    assert "needs.plan_waits(needs.of_goal(" in service and "needs.by_id" in service
    assert overview.count("all_needs.") >= 2 and "all_needs.of_goal(goal, tasks, MAX_NEEDS)" in overview
    # needs.py decides through actions.py alone.
    assert "actions.for_goal(" in (planner / "needs.py").read_text()

    console = ROOT / "console" / "src"
    shared = (console / "features" / "overview" / "needsYou.ts").read_text()
    assert '"/v1/needs"' in shared
    # The console's copy decides nothing: no rule on a task's or a goal's status, standing or wait.
    rules = re.findall(r"\b(?:status|waiting_on|budget_state)\s*===|standing\??\.(?:owner|state)", shared)
    assert rules == [], f"needsYou.ts works something out for itself: {rules}"
    # Each page that lists or counts what needs the operator takes it from that copy.
    for page in ("features/overview/Overview.tsx", "components/Inbox.tsx", "features/overview/WorkReport.tsx"):
        assert "needsYou" in (console / page).read_text(), page
    readers = [p for p in console.rglob("*.ts*") if ".test." not in p.name and '"/v1/needs"' in p.read_text()]
    assert [p.name for p in readers] == ["needsYou.ts"], "one copy of the list, read in one place"
    # The Board and the Graph put an issue in Needs attention only when the list asks about it: a failed check,
    # a failed task or a wait on an issue's own fields once put it there while Muxxy was fixing it (2026-12-01).
    goals = console / "features" / "goals"
    board = (goals / "GoalBoard.tsx").read_text()
    assert re.findall(r'return "attention"', board) == ['return "attention"'], "one way into Needs attention"
    assert 'if (need(issue)) return "attention";' in board
    for name in ("GoalBoard.tsx", "splits.ts"):
        assert (
            'checks?.state === "failed"' not in re.sub(r"//.*", "", (goals / name).read_text()).split("standing(")[0]
        ), name
    assert "decided in one place" in (ROOT / "AGENTS.md").read_text()
    # A need's buttons come from the action it carries: no component switches on a task's status.
    actions_page = re.sub(r"//.*", "", (goals / "needActions.tsx").read_text())
    assert not re.search(r"switch\s*\(\s*\w+\.status\b|\.status\s*===", actions_page), (
        "needActions.tsx reads a task's status"
    )


def _real_events():
    """The planner over the real event service's access rules: an EventClient whose HTTP goes to that app."""
    from meta_harness.events.client import EventClient, new_event
    from meta_harness.events.service import create_app as events_app

    events_key = {"ev-key": "planner"}
    app = events_app(service_keys=events_key)
    with TestClient(app, headers={"Authorization": "Bearer ev-key"}) as http:
        reader = EventClient(base_url="http://events.test")
        reader.http = http
        reader.append(
            [
                new_event(
                    "service_problem",
                    "planner",
                    {
                        "service": "tasks",
                        "level": "ERROR",
                        "count": 2,
                        "signature": f"sig-{uuid.uuid4().hex}",
                        "message": "could not read the thing",
                    },
                ),
                new_event(
                    "settings_checked",
                    "planner",
                    {
                        "service": f"svc-{uuid.uuid4().hex[:6]}",
                        "defaulted": [{"setting": "MH_X", "value": "z", "default": "5", "fix": "Set MH_X to a number"}],
                    },
                ),
            ]
        )
        yield reader


@pytest.fixture
def edge(migrated):  # noqa: F811
    from meta_harness.planner.service import create_app

    for reader in _real_events():
        app = create_app(
            reader, WritingTracker(), FakeTasks(), operator_keys={}, service_keys={"edge-key": "edge"},
            sweep_seconds=0, titler=_no_title,
        )  # fmt: skip
        with TestClient(app) as client:
            yield client


def _as(who: str, role: str) -> dict:
    return {"Authorization": "Bearer edge-key", "X-MH-Actor": who, "X-MH-Role": role}


def _actions(client, who: str, role: str) -> set[str]:
    response = client.get("/v1/needs", headers=_as(who, role))
    assert response.status_code == 200
    return {n["action"] for n in response.json()["needs"]}


def test_a_sysadmin_sees_service_problems_and_bad_settings_and_another_user_sees_neither(edge):
    assert {"fix_problem", "fix_setting"} <= _actions(edge, "root@example.com", "admin")
    assert not {"fix_problem", "fix_setting"} & _actions(edge, "ana@example.com", "user")


def test_the_planner_passes_the_role_on_for_an_admin_and_for_another_user(monkeypatch):
    from meta_harness import owners
    from meta_harness.planner.service import create_app

    seen: list[dict] = []

    class Spy(Events):
        def read(self, *args, **kwargs):
            seen.append(owners.for_headers())
            return super().read(*args, **kwargs)

    app = create_app(
        Spy(), WritingTracker(), FakeTasks(), operator_keys={}, service_keys={"edge-key": "edge"},
        sweep_seconds=0, titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        client.get("/v1/needs", headers=_as("root@example.com", "admin"))
        admin_seen, seen[:] = list(seen), []
        client.get("/v1/needs", headers=_as("ana@example.com", "user"))
    assert admin_seen and all(h == {"X-MH-For": "root@example.com", "X-MH-For-Admin": "1"} for h in admin_seen)
    assert seen and all(h == {"X-MH-For": "ana@example.com"} for h in seen)


def test_an_unreadable_event_service_is_said_to_a_sysadmin_only():
    from meta_harness.planner.service import create_app

    class Broken(Events):
        def read(self, *args, **kwargs):
            raise RuntimeError("down")

    app = create_app(
        Broken(), WritingTracker(), FakeTasks(), operator_keys={}, service_keys={"edge-key": "edge"},
        sweep_seconds=0, titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        titles = [n["title"] for n in client.get("/v1/needs", headers=_as("root@example.com", "admin")).json()["needs"]]
        assert "Cannot read reported problems" in titles and "Cannot read settings reports" in titles
        assert client.get("/v1/needs", headers=_as("ana@example.com", "user")).json()["needs"] == []


def test_a_sysadmin_does_not_see_another_users_goals(edge):
    from .test_planning import REPO

    body = {"statement": "Add exports", "repos": [REPO], "modality": "feature"}
    made = edge.post("/v1/goals", json=body, headers=_as("ana@example.com", "user"))
    assert made.status_code == 201, made.text
    root = _as("root@example.com", "admin")

    assert edge.get(f"/v1/goals/{made.json()['id']}", headers=root).status_code == 404
    assert all(n["goal_id"] != made.json()["id"] for n in edge.get("/v1/needs", headers=root).json()["needs"])
