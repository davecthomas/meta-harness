"""YOLO: a goal that takes its plan's recommended step itself, and where it stops (planner/yolo.py)."""

import uuid

import pytest
from fastapi.testclient import TestClient

from meta_harness import errors
from meta_harness.config import kinds
from meta_harness.config import store as config_store
from meta_harness.planner import actions, plan_api, store, yolo
from meta_harness.planner.service import create_app

from .test_planner import OPERATOR, REPO, Events, FakeTasks, FakeTracker, _label, _no_title, migrated, registry  # noqa: F401

db_test = pytest.mark.db


@pytest.fixture(autouse=True)
def yolo_offered(monkeypatch):
    """The sysadmin offers YOLO, which a deployment does not until they allow it."""
    current = config_store.current_document
    monkeypatch.setattr(
        config_store,
        "current_document",
        lambda kind: (
            {**current(kind), "autonomy_modes": list(kinds.AUTONOMY_MODES)} if kind == "task_policy" else current(kind)
        ),
    )


def _goal(**fields) -> dict:
    return {
        "id": f"g-{uuid.uuid4().hex[:10]}",
        "autonomy": "yolo",
        "status": "planning",
        "owner": "ana@example.com",
        **fields,
    }


def _decision(*actions: str) -> dict:
    return {"state": "ready", "says": "3 tasks.", "buttons": [{"action": a, "label": a} for a in actions]}


class Pressed:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.fail = fail

    async def __call__(self, goal_id: str, action: str, who: str) -> None:
        self.calls.append((goal_id, action, who))
        if self.fail:
            raise RuntimeError("the tracker refused")


@db_test
async def test_a_yolo_goal_takes_its_plans_first_button_once_as_its_owner_and_records_it():
    goal, press, events = _goal(), Pressed(), Events()
    plan = {"version": 3}

    assert await yolo.step(goal, plan, _decision("approve_plan", "replan"), press, events) == "approve_plan"
    assert press.calls == [(goal["id"], "approve_plan", "ana@example.com")], "the recommended button, as the owner"
    assert ("plan_step_taken", {"goal_id": goal["id"], "action": "approve_plan", "version": 3}) in events.events
    # The loop passes again before the goal has moved: the step is not taken twice for this version.
    assert await yolo.step(goal, plan, _decision("approve_plan"), press, events) == ""
    assert len(press.calls) == 1


@db_test
async def test_only_a_yolo_goal_in_planning_with_a_decision_to_take_is_acted_on():
    press, events = Pressed(), Events()
    for goal, decision in [
        (_goal(autonomy="full"), _decision("approve_plan")),
        (_goal(status="active"), _decision("approve_plan")),
        # The plan is being written or reviewed: no button, so nothing to take.
        (_goal(), {"state": "improving", "says": "…", "buttons": []}),
    ]:
        assert await yolo.step(goal, {"version": 1}, decision, press, events) == ""
    assert press.calls == []


@pytest.mark.parametrize("action", ["fix_findings", "replan", "review_plan"])
@db_test
async def test_a_spend_stop_blocks_each_yolo_run(action: str):
    goal, press, events = _goal(), Pressed(), Events()
    stop = "planning has spent its limit"
    decision = {**_decision(action), "yolo_stop": stop}

    assert yolo.stopped(goal, decision) == stop
    assert await yolo.step(goal, {"version": 1}, decision, press, events) == ""
    assert press.calls == []


@db_test
async def test_a_spend_stop_does_not_block_an_approval():
    goal, press, events = _goal(), Pressed(), Events()

    assert await yolo.step(goal, {"version": 1}, _decision("approve_plan"), press, events) == "approve_plan"
    assert press.calls == [(goal["id"], "approve_plan", goal["owner"])]


def test_a_plan_stopped_by_a_planning_spend_refusal_says_once_that_it_stopped(monkeypatch):
    # The planner may not start another run without asking (planning_spend.refusal), so the plan waits for its
    # owner: the page says so once, in a state of its own, and never that the planner is still at work.
    monkeypatch.setattr(actions, "invalid_said", lambda goal, plan: ["It is too big."])
    goal = _goal(plan_task_id=None)
    why = "planning has spent $5.00 of the $5 it may spend on this goal without asking"
    review = {"findings": [{"status": "open", "severity": "blocking", "says": "a problem"}], "counts": {"found": 1}}
    for plan, found in [
        ({"version": 2, "drafts": [{}], "invalid": ["too big"]}, None),
        ({"version": 2, "drafts": [{}]}, review),
    ]:
        shown = yolo.for_page(goal, plan, actions.plan_decision(goal, plan, review=found, yolo_stop=why))
        assert shown["state"] == "stopped"
        assert shown["says"] == f"YOLO stopped: {why}."
        assert shown["buttons"][0]["action"] == "replan" and "acts" not in shown and not shown.get("quiet")


@db_test
async def test_it_stops_at_a_budget_and_says_so():
    goal, press = _goal(), Pressed()
    decision = _decision("raise_budget", "replan")

    assert await yolo.step(goal, {"version": 1}, decision, press, Events()) == ""
    assert press.calls == [], "a spend limit is a hard cap: raising one is the owner's"
    assert yolo.stopped(goal, decision) == "YOLO stopped at the budget: only you can raise it."


@db_test
async def test_serious_problems_are_sent_back_twice_and_then_the_plan_waits_never_approved_with_one_open():
    goal, press, events = _goal(), Pressed(), Events()
    # What the Plan page offers with serious problems open: fix first, "Approve with n open" second.
    decision = _decision("fix_findings", "approve_plan")

    assert await yolo.step(goal, {"version": 1}, decision, press, events) == "fix_findings"
    assert await yolo.step(goal, {"version": 2}, decision, press, events) == "fix_findings"
    assert await yolo.step(goal, {"version": 3}, decision, press, events) == ""
    assert [action for _, action, _ in press.calls] == ["fix_findings", "fix_findings"]
    assert [who for _, _, who in press.calls] == ["planner", "planner"]
    assert "Every part of it still has a serious problem or waits on one" in yolo.stopped(goal, decision)


@db_test
async def test_once_its_fixes_are_used_it_goes_on_with_the_sound_part_and_the_budget_still_stops_it():
    goal, press, events = _goal(), Pressed(), Events()
    fix = _decision("fix_findings", "approve_plan")
    seen: list[int] = []

    def has_sound(plan: dict) -> bool:
        seen.append(plan["version"])
        return True

    async def step(version: int, decision: dict) -> str:
        return await yolo.step(goal, {"version": version}, decision, press, events, has_sound)

    assert [await step(1, fix), await step(2, fix)] == ["fix_findings", "fix_findings"] and seen == []
    assert await step(3, fix) == yolo.KEEP_SOUND and seen == [3]
    assert await step(3, fix) == "", "once for a version"
    assert await step(4, _decision("raise_budget", "replan")) == "", "it saves the part, and approves nothing"
    assert await step(5, _decision("approve_plan")) == "approve_plan"
    assert "approve_plan" not in [action for _, action, _ in press.calls[:-1]]


@db_test
async def test_once_its_planning_runs_are_used_an_intake_goes_on_with_the_sound_part_and_any_other_plan_waits():
    goal, press, events = _goal(), Pressed(), Events()
    replan = _decision("replan")
    sound_of = {3: True, 4: False}

    async def step(version: int) -> str:
        return await yolo.step(goal, {"version": version}, replan, press, events, lambda p: sound_of[p["version"]])

    assert [await step(1), await step(2)] == ["replan", "replan"]
    assert await step(3) == yolo.KEEP_SOUND, "an intake's plan with a sound part goes on (plan_holds.due)"
    assert await step(4) == "", "with none, the plan waits for its owner"
    assert yolo.stopped(goal, replan)


@db_test
async def test_a_step_that_fails_is_logged_with_what_to_do_and_leaves_the_plan_to_its_owner(caplog):
    goal, press, events = _goal(), Pressed(fail=True), Events()

    assert await yolo.step(goal, {"version": 1}, _decision("approve_plan"), press, events) == ""
    assert not [e for e in events.events if e[0] == "plan_step_taken"]
    assert "can press the same button on the Plan page" in caplog.text


def test_the_sysadmin_offers_every_level_but_yolo_until_the_task_policy_names_them():
    assert kinds.autonomy_modes({}) == ["ask", "standard", "full"]
    assert kinds.autonomy_modes({"autonomy_modes": ["yolo", "ask"]}) == ["ask", "yolo"], "least to most"
    assert kinds.autonomy_modes({"autonomy_modes": ["warp"]}) == ["ask", "standard", "full"]
    policy = {"max_parallel": 1, "review": {"reviewers": ["a"], "max_rounds": 1}}
    assert not [r for r in kinds.check_task_policy({**policy, "autonomy_modes": ["full", "yolo"]}) if "autonomy" in r]
    for bad in ([], ["warp"], "yolo"):
        assert any(
            "autonomy_modes must be a list" in r for r in kinds.check_task_policy({**policy, "autonomy_modes": bad})
        )


@db_test
def test_a_goal_takes_yolo_only_where_the_sysadmin_offers_it_and_then_merges_its_own_pull_requests(monkeypatch):
    app = create_app(
        Events(), FakeTracker(), FakeTasks(), operator_keys={"op-key": "dave@example.com"}, service_keys={},
        sweep_seconds=0, titler=_no_title,
    )  # fmt: skip
    current = config_store.current_document
    offered: list[str] = ["ask", "standard", "full"]
    monkeypatch.setattr(
        config_store,
        "current_document",
        lambda kind: {**current(kind), "autonomy_modes": offered} if kind == "task_policy" else current(kind),
    )
    with TestClient(app) as client:
        body = {"statement": "Fix bugs", "repos": [REPO], "label": _label(), "start": False, "autonomy": "yolo"}
        refused = client.post("/v1/goals", json=body, headers=OPERATOR)
        assert refused.status_code == 422
        assert "yolo is not a level this deployment offers" in refused.json()["detail"]
        assert "Configuration, Task policy" in refused.json()["detail"], "what to do next"
        assert client.get("/v1/me/defaults", headers=OPERATOR).json()["autonomy_modes"] == ["ask", "standard", "full"]

        offered.append("yolo")
        made = client.post("/v1/goals", json={**body, "label": _label()}, headers=OPERATOR)
        assert made.status_code == 201, made.text
        goal = made.json()
        assert (goal["autonomy"], goal["auto_merge"]) == ("yolo", True)
        assert (
            "yolo" in store.AUTONOMY
            and client.get("/v1/me/defaults", headers=OPERATOR).json()["autonomy_modes"][-1] == "yolo"
        )

        # A goal already at yolo cannot be moved back up to it once the sysadmin stops offering it.
        down = client.patch(f"/v1/goals/{goal['id']}", json={"autonomy": "standard"}, headers=OPERATOR)
        assert down.status_code == 200 and down.json()["auto_merge"] is False
        offered.remove("yolo")
        assert client.patch(f"/v1/goals/{goal['id']}", json={"autonomy": "yolo"}, headers=OPERATOR).status_code == 422


@db_test
async def test_a_yolo_goal_stops_taking_steps_once_the_sysadmin_no_longer_offers_yolo(monkeypatch):
    current = config_store.current_document
    monkeypatch.setattr(
        config_store,
        "current_document",
        lambda kind: (
            {**current(kind), "autonomy_modes": ["ask", "standard", "full"]} if kind == "task_policy" else current(kind)
        ),
    )
    press = Pressed()
    assert await yolo.step(_goal(), {"version": 1}, _decision("approve_plan"), press, Events()) == ""
    assert press.calls == []


class Refused:
    """A press refused as the approve route refuses one while an approval of the plan is already running: by its
    class. The words are another's, since YOLO reads only the class."""

    def __init__(self, refusal: Exception | None = None) -> None:
        self.calls = 0
        self.refuse = True
        self.refusal = refusal or plan_api.ApprovalRunning("another approval holds this plan")

    async def __call__(self, goal_id: str, action: str, who: str) -> None:
        self.calls += 1
        if self.refuse:
            raise self.refusal


@db_test
async def test_a_step_refused_for_an_approval_already_running_is_taken_again_next_pass():
    """On 2026-11-29 a restart left an approval holding its plan, YOLO's press was refused, and YOLO never tried
    again: the goal sat waiting on its owner while its page said YOLO would press. YOLO then matched an HTTP
    status and the refusal's words, which the route's own error carries neither of."""
    goal, press, events = _goal(), Refused(), Events()
    plan = {"version": 1}

    assert await yolo.step(goal, plan, _decision("approve_plan"), press, events) == ""
    assert not [e for e in events.events if e[0] == "plan_step_taken"]
    assert yolo.failed(goal["id"], "approve_plan", 1) is None, "the step is not handed to the owner"
    press.refuse = False
    assert await yolo.step(goal, plan, _decision("approve_plan"), press, events) == "approve_plan"
    assert press.calls == 2


@db_test
async def test_another_refusal_with_the_same_words_is_the_owners():
    """Only the class says an approval is running: another refusal is the owner's, whatever its words."""
    goal, events = _goal(), Events()
    press = Refused(errors.NotNow("this plan is being approved already: its tasks are being created now"))
    plan = {"version": 1}

    assert await yolo.step(goal, plan, _decision("approve_plan"), press, events) == ""
    press.refuse = False
    assert await yolo.step(goal, plan, _decision("approve_plan"), press, events) == "", "the step was used up"
    assert press.calls == 1


def _all_done_plan(**fields) -> dict:
    item = {"ref": "gh:o/r#1", "decision": "leave_out", "kind": "already_done", "reason": "It is in main."}
    return {"version": 2, "drafts": [], "items": [item], "gaps": ["Already done: it is in main"], **fields}


@db_test
async def test_a_yolo_goal_whose_plan_finds_every_part_done_is_not_planned_again_and_gets_no_replan_stop():
    goal, press, events = _goal(plan_task_id=None), Pressed(), Events()
    plan = _all_done_plan(invalid=["the plan runs nothing: it has no new task and keeps no issue"])
    # Planned twice already: a plan that failed for another reason would stop here.
    for version in range(1, yolo.MAX_TRIES + 1):
        yolo.claim(goal["id"], "replan", version)
    decision = actions.plan_decision(goal, plan)

    assert decision["state"] == "already_done" and decision["buttons"] == []
    assert await yolo.step(goal, plan, decision, press, events) == ""
    assert press.calls == []
    assert yolo.stopped(goal, decision, plan) == ""
    shown = yolo.for_page(goal, plan, decision)
    assert shown["state"] == "already_done" and not shown.get("quiet")
    assert "YOLO stopped" not in shown["says"]


@db_test
async def test_a_plan_with_no_tasks_for_another_reason_still_stops_after_its_planning_runs():
    goal = _goal(plan_task_id=None)
    plan = _all_done_plan(gaps=["Which format?"], invalid=["the plan has no drafts"])
    for version in range(1, yolo.MAX_TRIES + 1):
        assert yolo.claim(goal["id"], "replan", version)
    decision = actions.plan_decision(goal, plan)

    assert decision["buttons"][0]["action"] == "replan"
    assert yolo.stopped(goal, decision, plan) == yolo.STOPS["replan"]
