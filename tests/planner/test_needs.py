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


# A decision made in the browser from a record's raw fields: a status compared, a wait compared, a standing's
# owner or state compared, a status looked up in a list. Each is how a page came to say something the services
# never said: "N issues need you" beside a list that asked for nothing, Retry on a task GitHub's outage held.
RAW_FIELD_RULES = re.compile(
    r"\.(?:status|task_status|goalStatus)\s*[!=]==|\bstatus\s*[!=]==\s*\""
    r"|waiting_on\s*[!=]==|budget_state\s*[!=]==|standing\??\.(?:owner|state)\s*[!=]=="
    r"|\.includes\((?:\w+\??\.)?(?:status|task_status)(?:\s*\?\?\s*\"\")?\)"
    r"|\.has\((?:\w+\??\.)?(?:status|task_status)(?:\s*\?\?\s*\"\")?\)"
    r"|switch\s*\(\s*(?:\w+\.)?status\b"
)

# Why a file that matches is let be. Three reasons only, and the third is a debt.
OTHER = "another thing's status: "  # not a task's or a goal's: an HTTP answer's, a check's, a run's, a user's
DISPLAY = "display only: "  # which words, icon, color or panel a served state draws; it asks nothing of anyone
OWED = "needs a served decision: "  # the browser still decides; names the field a service should serve instead

# Every console file with such a rule, by its path under console/src. A file not here that gains one fails
# test_every_place_that_says_what_needs_the_operator_reads_the_one_list; so does an entry whose file no longer
# has one, so the list shrinks as each OWED entry is served. Do not add an OWED entry for new code: serve the
# decision (planner/needs.py, the supervisor's standing and moves) and draw it.
RAW_FIELD_RULES_ALLOWED = {
    "App.tsx": OTHER + "an HTTP answer's (401, 403), for the sign-in screen and the refusal",
    "api.ts": DISPLAY + "goalStatus names a paused goal that never started not_started, for its badge",
    "client.ts": OTHER + "an HTTP answer's, for which requests are tried again",
    "components/NavTree.tsx": DISPLAY + "a finished task's row is dimmed and a canceled one struck through",
    "components/NoSuchRecord.tsx": OTHER + "an HTTP 404",
    "components/Outside.tsx": DISPLAY
    + "the one helper every page asks what an outside system holds; it reads the served standing.owner and no status",
    "components/StatusIcon.tsx": DISPLAY + "which status's icon turns",
    "features/admin/UserStatsPage.tsx": OTHER + "a user's account",
    "features/admin/UsersPage.tsx": OTHER + "a user's account",
    "features/goals/AlreadyDone.tsx": OWED
    + "lists tasks closed as already done from task.status and the opening words of status_reason; wants task.already_done",
    "features/goals/CancelGoal.tsx": OWED
    + "the dialog counts what a cancel stops from each task's status; wants the counts from GET /v1/goals/{id}/cancel-effects",
    "features/goals/FixIssue.tsx": OWED
    + "hides Fix with AI while the issue's task runs, from issue.task_status; wants issue.fixable. Also an HTTP 409",
    "features/goals/GoalBoard.tsx": OWED
    + "an issue's column, its checks badge's color and its 'Checks failed' line come from task_status, checks.state and "
    "status_reason; wants issue.column and issue.says. Needs attention and the outside state are read as served",
    "features/goals/GoalFailures.tsx": DISPLAY
    + "an ended goal's count of what it left unfinished, which asks nothing; what needs the operator is read from the list",
    "features/goals/GoalHistory.tsx": DISPLAY
    + "folds ended goals and finished tasks, and lists moving tasks before waiting ones; which need you is read from the list",
    "features/goals/GoalPage.tsx": OWED
    + "Pause, Start, Resume, Raise budget, Reopen and Cancel show by goal.status; wants goal.standing.moves",
    "features/goals/GoalPlan.tsx": OWED
    + "the embedded plan's Approve and Plan again go by goal.status and the plan's fields, and its note reads "
    "goal.autonomy; wants the plan's served decision (plan.decision), as the plan page draws",
    "features/goals/GoalStanding.tsx": DISPLAY + "draws the served goal.standing.state; reads no status",
    "features/goals/RemoveIssue.tsx": OWED + "the dialog's words go by the task's status; wants issue.remove_effect",
    "features/goals/RunningTimer.tsx": DISPLAY + "the timer's label by whether the goal ended or paused",
    "features/goals/SetAside.tsx": OWED + "Try again shows by the goal's status; wants issue.set_aside_retry",
    "features/goals/budget.tsx": OWED
    + "the budget alert and Raise budget come from goal.status, budget_state and the browser's own sum of spend; wants "
    "goal.standing.moves with raise_budget, and the alert's sentence",
    "features/goals/splits.ts": OWED
    + "whether a split issue's parts stand in for it, and which column it draws in, from task_status; wants issue.column",
    "features/goals/sizing.tsx": OTHER + "an HTTP 409, when a split was claimed first and its drafts are kept",
    "features/goals/tabs/OverviewTab.tsx": DISPLAY + "which panels a goal being planned shows",
    "features/goals/tabs/PlanTab.tsx": OWED
    + "Plan again shows for an active or stalled goal; wants plan.decision.buttons on an approved plan",
    "features/goals/tabs/SettingsTab.tsx": DISPLAY + "Met or Ended beside the date the goal closed",
    "features/goals/tabs/WorkTab.tsx": DISPLAY
    + "the view a goal opens on, a running row's edge and the empty list's words; Remove shows while the goal is open",
    "features/goals/tabs/index.ts": DISPLAY + "the tab a goal opens on",
    "features/performance/GoalCosts.tsx": DISPLAY + "met goals' costs are summed apart",
    "features/plan/PlanPage.tsx": OWED
    + "which review findings block, and whether Review again shows, come from finding.status and review.state; wants "
    "plan.decision to carry both. Approval itself is drawn from plan.decision",
    "features/tasks/BudgetHold.tsx": OWED
    + "the budget hold shows for status running and waiting_on budget; wants standing.moves with raise_task_budget and "
    "end_task",
    "features/tasks/Checks.tsx": OTHER + "a code host check's (queued, completed)",
    "features/tasks/OperatorReview.tsx": OWED
    + "the verdict form shows for waiting_on operator_review; wants standing.moves with give_verdict and release_review",
    "features/tasks/Plan.tsx": OTHER + "a step of the agent's own plan",
    "features/tasks/Reviews.tsx": OWED
    + "Send to fix now shows for waiting_on review; wants standing.moves with proceed_review",
    "features/tasks/SpendReport.tsx": OTHER + "how a run ended",
    "features/tasks/TaskActions.tsx": OWED
    + "Retry on a canceled task, and Mark done or Cancel on a parked one, go by status; wants standing.moves to carry "
    "retry for a canceled task, and clear. Merge and Retry are read from the moves",
    "features/tasks/TaskFailure.tsx": DISPLAY
    + "red for a failed task and orange for an unresolved one, and how a run ended; drawn only for a task nothing holds",
    "features/tasks/TaskManagerPanel.tsx": DISPLAY
    + "the Task Manager's opening words by the served standing.owner; the buttons are the served moves",
    "features/tasks/TaskPage.tsx": OWED
    + "Cancel task shows for queued, blocked and running; wants standing.moves with cancel for a task Muxxy has. The "
    "rest is which panels a running task shows",
    "features/tasks/Timeline.tsx": OTHER + "how a run ended",
    "features/tasks/WaitLine.tsx": DISPLAY + "the line under a queued or blocked task",
    "features/tasks/WaitingToStart.tsx": OWED
    + "the panel for a queued or blocked task takes whose move a hold is from hold.ts; wants task.held.yours and its move",
    "features/tasks/WorkflowApproval.tsx": OWED
    + "the approval shows for waiting_on workflow_change; wants standing.moves with approve_workflow_change",
    "features/tasks/budgetAnswer.ts": OWED + "as BudgetHold.tsx: wants standing.moves with raise_task_budget",
    "features/tasks/diagnosis.ts": OWED
    + "what went wrong and its remedies are worked out from the words of status_reason; wants task.standing.diagnosis "
    "(summary, cause, fix) beside the moves",
    "features/tasks/hold.ts": OWED
    + "whether a hold is the operator's to lift is a table by its kind; wants task.held.yours and its move",
    "features/tasks/nextSteps.ts": OWED
    + "the recommended way out of a failure by status; wants standing.moves for every failed task, as drawn when served",
    "features/tasks/path.ts": DISPLAY + "a blocked task's step, and the agent's own plan steps",
    "features/tasks/reviewing.tsx": DISPLAY
    + "the banner that an agent is reviewing a running task, which asks nothing",
    "features/tasks/shownStatus.ts": DISPLAY
    + "a running task with an open pull request shows as in review, and one past its merge as merged",
    "terminal.ts": OTHER + "how a run ended, and a step of the agent's plan",
}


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
    # No page decides from a record's raw fields what needs a person, what failed or which button to offer. Every
    # console file is read, so a new page cannot be forgotten: one with such a rule is named here with its reason.
    found = {}
    for path in sorted(console.rglob("*.ts*")):
        if ".test." in path.name:
            continue
        rules = RAW_FIELD_RULES.findall(re.sub(r"//.*", "", path.read_text()))
        if rules:
            found[path.relative_to(console).as_posix()] = sorted(set(rules))
    new = {name: rules for name, rules in found.items() if name not in RAW_FIELD_RULES_ALLOWED}
    assert not new, (
        f"these console files decide from a record's raw fields: {new}. Read the served decision instead (the needs "
        "list through needsYou.ts, a task's standing and moves, a goal's standing, heldBy in components/Outside.tsx)"
    )
    gone = sorted(set(RAW_FIELD_RULES_ALLOWED) - set(found))
    assert not gone, f"these files no longer decide from raw fields: take them off RAW_FIELD_RULES_ALLOWED: {gone}"
    for name, why in RAW_FIELD_RULES_ALLOWED.items():
        assert why.startswith((OTHER, DISPLAY, OWED)) and len(why.split(": ", 1)[1]) > 10, f"{name} needs its reason"
    # What an outside system holds is asked of one helper, which reads the served fields.
    outside = (console / "components" / "Outside.tsx").read_text()
    assert "export function heldBy(" in outside and "status_reason" not in outside
    askers = [
        p.relative_to(console).as_posix()
        for p in console.rglob("*.ts*")
        if ".test." not in p.name
        and re.search(r"owner\s*[!=]==\s*\"outside\"|standing\??\.outside\b|\brepo\??\.held_by\b", p.read_text())
    ]
    assert askers == ["components/Outside.tsx"], f"only heldBy reads what an outside system holds: {askers}"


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

