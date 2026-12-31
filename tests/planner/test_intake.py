# Created by the meta-harness in run t-0a58c4559386:run-1 on harness:pi-careful/claude:claude-opus-5-5.

"""A watching goal's intake: its new issues are planned while it stays active (docs/technical-design.md, "The intake";
planner/intake.py)."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from meta_harness import ai, db, errors, work
from meta_harness.config import store as config_store
from meta_harness.outbound import credentials
from meta_harness.planner import (
    actions,
    intake,
    needs,
    plan_pass,
    planning,
    planning_spend,
    plans,
    review_run,
    store,
    stuck,
    watch,
)
from meta_harness.planner.service import create_app
from meta_harness.trackers import TrackerError

from .test_fix_issue import gateway  # noqa: F401
from .test_goal_changes_waiting import OFF, python_clock_off
from .test_label_watch import OTHER, Tasks, Tracker, _goal, _link, _owner_can_push_to, _places, _turn
from .test_planner import OPERATOR, REPO, Events, _label, _no_title, _number, migrated, registry  # noqa: F401
from .test_planner import look_ended, looks
from .test_sizing import FakeSizer

pytestmark = pytest.mark.db
CHECKS = "Do it.\n\n## Acceptance checks\n\n- make test"


@pytest.fixture(autouse=True)
def budgets_stop(monkeypatch):
    monkeypatch.setattr(config_store, "budget_policy", lambda fresh=False: "block")


@pytest.fixture(autouse=True)
def yolo_offered(monkeypatch):
    current = config_store.current_document
    monkeypatch.setattr(
        config_store,
        "current_document",
        lambda kind: (
            {**current(kind), "autonomy_modes": ["standard", "full", "yolo"]}
            if kind == "task_policy"
            else current(kind)
        ),
    )


@pytest.fixture
def parts(real_plans):
    return Events(), Tracker(), Tasks()


@pytest.fixture
def client(parts):
    """The planner, with sizing turned off. A test turns it on through the client's own `sizer`: other files use this
    fixture, so it asks for none they would have to import."""
    events, tracker, tasks = parts
    sizer = FakeSizer()
    sizer.off = True
    app = create_app(
        events,
        tracker,
        tasks,
        operator_keys={"op-key": "dave"},
        service_keys={},
        sweep_seconds=0,
        titler=_no_title,
        sizer=sizer,
    )
    with TestClient(app) as made:
        made.sizer = sizer
        yield made
    work.Work.from_request(None).begin()


def _made(client, label, autonomy="standard", repos=(REPO,)):
    body = {
        "statement": watch.statement(label),
        "label": label,
        "max_usd": "20",
        "watch": {"repos": list(repos)},
        "repos": list(repos),
        "autonomy": autonomy,
    }
    before = looks()
    made = client.post("/v1/goals", json=body, headers=OPERATOR)
    assert made.status_code == 201, made.text
    # The look a watching goal starts with has ended, so the test's own turn of the watch looks at the goal.
    look_ended(before)
    return made.json()


def _joins(client, tracker, label, repo=REPO, title="Fix it", body=CHECKS):
    """An issue labeled now, which the label watch takes in and sweeps the goal for."""
    ref = tracker.add(repo, _number(), body=body, labels=[label], title=title)
    _turn(client.app)
    return ref


def _planning(tasks, goal):
    return [t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"] and t["task_type"] == "plan"]


def _plan_issues(goal):
    with db.session(autocommit=True) as conn:
        row = conn.execute("SELECT plan_issues FROM planner.goal WHERE id = %s", (goal["id"],)).fetchone()
    return [i["ref"] for i in row[0] or []]


def _ends(events, task, recorded=()):
    """The planning task ends having recorded these (event type, payload)."""
    for event_type, payload in recorded:
        events.emit(event_type, payload, task_id=task["id"])
    task["status"] = "closed"


def _turn_of_plan(client, goal):
    client.portal.call(client.app.state.plan_turn, _goal(goal["id"]))


def _approve(client, goal):
    approved = client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR)
    assert approved.status_code == 200, approved.text


def _sweep(client, goal):
    swept = client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR)
    assert swept.status_code == 200, swept.text
    return swept.json()


def _work_tasks(tasks, goal):
    return {
        t["external_ref"] for t in tasks.tasks.values() if t.get("goal_id") == goal["id"] and t["task_type"] != "plan"
    }


def _starts_again(monkeypatch):
    """The planner starts again, and reads when it started from the database, as service.create_app does."""
    monkeypatch.setattr(intake, "SINCE", intake.SINCE)  # Put back after the test.
    intake.begin()


@pytest.mark.parametrize("by", [OFF, -OFF], ids=["ahead", "behind"])
def test_an_intake_plans_only_the_issues_that_joined_before_it_opened_whichever_way_pythons_clock_is_off(
    client, parts, monkeypatch, by
):
    events, tracker, tasks = parts
    python_clock_off(monkeypatch, by, intake)
    label = _label()
    goal = _made(client, label)

    first = _joins(client, tracker, label)
    [run] = _planning(tasks, goal)
    assert _plan_issues(goal) == [first], "the issue that joined before the intake opened is planned"

    second = _joins(client, tracker, label)
    opened = _goal(goal["id"])
    with db.session(autocommit=True) as conn:
        assert intake.refs(conn, opened, intake.most()) == [first], f"{second} joined later, so it waits"
    assert not intake.stranded({**opened, "plan_task_id": None}, None), "this planner opened it"


@pytest.mark.parametrize("autonomy", ["standard", "yolo"])
def test_an_issue_that_joins_starts_an_intake_with_no_press_and_the_goal_stays_active(client, parts, autonomy):
    events, tracker, tasks = parts
    label = _label()
    goal = _made(client, label, autonomy)
    assert _planning(tasks, goal) == [], "a watching goal starts with an empty approved plan"

    ref = _joins(client, tracker, label)

    opened = _goal(goal["id"])
    [run] = _planning(tasks, goal)
    assert opened["status"] == "active" and opened["intake_at"] and opened["plan_task_id"] == run["id"]
    assert _plan_issues(goal) == [ref]
    assert _link(ref)["held_reason"] == intake.HELD and _link(ref)["held_kind"] == "after_plan"
    shown = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert shown["status"] == "active" and shown["planning"] is True

    _ends(events, run)
    _turn_of_plan(client, goal)

    if autonomy == "standard":
        asked = [n["action"] for n in needs.of_goal(_goal(goal["id"]), [])]
        assert "approve_plan" in asked, asked
        assert "plan_or_run" not in asked, "the intake's plan asks, not each issue it plans"
        _approve(client, goal)
    else:
        assert "plan_step_taken" in events.types(), "Muxxy approved the plan itself"
    after = _goal(goal["id"])
    assert (after["status"], after["intake_at"]) == ("active", None)

    _sweep(client, goal)
    assert ref in _work_tasks(tasks, goal), "after approval the issue becomes a task"
    assert len(_planning(tasks, goal)) == 1, "no second intake for an issue a plan decided on"


@pytest.mark.parametrize(
    ("body", "fails", "adds"),
    [
        ("Do it.\n\n## Acceptance checks\n\n- make test", "completing", {"paths": ["src/card.py"]}),
        ("Do it.\n\nPaths: src/card.py", "completing", {"checks": ["make test"]}),
        ("Do it.\n\nPaths: src/card.py\n\n## Acceptance checks\n\n- make test", "sizing", {}),
        ("Do it.\n\n## Acceptance checks\n\n- make test", "checking", {"paths": ["src/card.py"]}),
        ("Do it.\n\n## Acceptance checks\n\n- make test", "writing", {"paths": ["src/card.py"]}),
    ],
    ids=["no paths", "no checks", "not sized", "draft stopped", "section rejected"],
)
def test_an_issue_the_builder_could_not_make_ready_starts_an_intake_whose_plan_fills_in_what_it_lacks(
    client,
    parts,
    gateway,  # noqa: F811
    monkeypatch,
    body,
    fails,
    adds,
):
    """No step before planning may keep an issue from planning: here each step the issue builder takes first fails. The
    completing one gets an empty draft, for which completing.draft_fix raises its FixError. Else the model drafts a
    path, whose check for credentials fails, or whose section the tracker does not accept."""
    events, tracker, tasks = parts
    sizer = client.sizer
    drafted = "docs/guide.md"
    paths = [drafted] if fails in ("checking", "writing") else []
    gateway["answer"] = {"acceptance_checks": [], "paths": paths, "testable_outcome": ""}
    sizer.off, sizer.fail = False, fails == "sizing"
    add_section, redact = tracker.add_section, credentials.redact

    async def add(ref, heading, text):
        if drafted in text:
            raise TrackerError("403: Muxxy may not edit it", retryable=False, status=403)
        await add_section(ref, heading, text)

    def check(text):
        if drafted in text:
            raise RuntimeError("bad pattern")
        return redact(text)

    monkeypatch.setattr(tracker, "add_section", add)
    if fails == "checking":
        monkeypatch.setattr(credentials, "enabled", lambda: True)
        monkeypatch.setattr(credentials, "redact", check)
    label = _label()
    goal = _made(client, label)

    ref = _joins(client, tracker, label, body=body)

    # A draft the builder cannot use is asked for again within the one call (ai.ASKS).
    calls = {"completing": (ai.ASKS, 0), "sizing": (0, 1), "writing": (1, 1)}.get(fails, (1, 0))
    assert (len(gateway["seen"]), len(sizer.calls)) == calls, "it was tried"
    [run] = _planning(tasks, goal)
    assert _plan_issues(goal) == [ref] and _goal(goal["id"])["plan_task_id"] == run["id"]
    assert (_link(ref)["held_kind"], _link(ref)["held_reason"]) == ("after_plan", intake.HELD)
    assert body in run["description"], "the run reads the issue as its author wrote it"

    # A sweep while the run reads the issue pays for nothing more and writes nothing into it.
    _sweep(client, goal)
    assert (len(gateway["seen"]), len(sizer.calls)) == calls and tracker.issues[ref].body == body

    _ends(events, run, [("issue_planned", {"ref": ref, "decision": "keep", "reason": "Ready.", **adds})])
    _turn_of_plan(client, goal)
    _approve(client, goal)

    issue = tracker.issues[ref]
    assert (issue.checks, issue.paths) == (["make test"], ["src/card.py"]), "the approved plan wrote what it lacked"
    _sweep(client, goal)
    assert ref in _work_tasks(tasks, goal)


def test_a_plan_turn_while_the_intake_reads_its_issues_offers_no_approval_of_the_plan_before(
    client, parts, monkeypatch
):
    events, tracker, tasks = parts
    label = _label()
    goal = _made(client, label)
    app, seen, read = client.app, {}, tracker.read

    async def slow_read(ref):
        """The intake's read of its issues, with the planner's turn and a press of Approve in the middle."""
        opened = _goal(goal["id"])
        if opened["intake_at"] and not seen:
            seen["waits"] = plan_pass.now(opened)
            await app.state.plan_turn(opened)
            seen["asks"] = app.state.plan_shown(_goal(goal["id"]))["asks"]
            seen["needs"] = [n["action"] for n in needs.of_goal(_goal(goal["id"]), [])]
            with pytest.raises(errors.NotNow):
                await app.state.press_plan(goal["id"], "approve_plan", "dave")
        return await read(ref)

    monkeypatch.setattr(tracker, "read", slow_read)
    _joins(client, tracker, label)

    assert seen["waits"] == plan_pass.STARTING
    assert seen["asks"]["buttons"] == [] and seen["asks"]["review_button"] is None, seen["asks"]
    assert not {"approve_plan", "fix_plan", "answer_plan"} & set(seen["needs"]), seen["needs"]
    [run] = _planning(tasks, goal)
    opened = _goal(goal["id"])
    assert opened["intake_at"] and opened["plan_task_id"] == run["id"], "the planner collects the intake's run"
    assert "plan_approval_started" not in events.types()


def test_an_intake_left_starting_by_a_planner_that_stopped_starts_its_run_on_the_next_sweep(client, parts, monkeypatch):
    events, tracker, tasks = parts
    label = _label()
    goal = _made(client, label)
    opened_at = {}

    async def stops(goal, *args):
        """The planner stops after opening the intake, before reading its issues or recording a task."""
        opened_at["at"] = intake._open(goal["id"])

    with monkeypatch.context() as stopped:
        stopped.setattr(intake, "start", stops)
        ref = _joins(client, tracker, label)
    assert _goal(goal["id"])["intake_at"] and _planning(tasks, goal) == []

    _sweep(client, goal)
    assert _planning(tasks, goal) == [], "a start this planner has in flight is left alone"

    _starts_again(monkeypatch)
    _sweep(client, goal)

    [run] = _planning(tasks, goal)
    resumed = _goal(goal["id"])
    assert resumed["plan_task_id"] == run["id"] and _plan_issues(goal) == [ref]
    assert intake.opened_at(resumed) == opened_at["at"], "the intake keeps the time it opened"
    assert resumed["status"] == "active" and _link(ref)["held_reason"] == intake.HELD

    _sweep(client, goal)
    assert _planning(tasks, goal) == [run], "an intake with its run recorded starts no other"


def _stopped(real, record=True, failure=None):
    """planning.start as it is when the planner stops (a deploy cancels its passes) or fails as the start ends:
    after the run started and, with record, after the goal recorded it."""

    async def start(goal, *args, **kwargs):
        task = await real(goal, *args, **{**kwargs, "record": record})
        if failure is not None:
            raise failure
        # The cancel lands at the next wait, as a deploy's does: the run's thread has recorded it by then.
        asyncio.current_task().cancel()
        await asyncio.sleep(0)
        return task

    return start


def _joins_as_planner_stops(client, tracker, label):
    ref = tracker.add(REPO, _number(), body=CHECKS, labels=[label], title="Fix it")
    with pytest.raises(asyncio.CancelledError):
        _turn(client.app)
    return ref


def test_a_planner_that_stops_once_the_intake_recorded_its_run_leaves_the_intake_open_for_the_plan_turn(
    client, parts, monkeypatch
):
    events, tracker, tasks = parts
    label = _label()
    goal = _made(client, label)

    with monkeypatch.context() as stopping:
        stopping.setattr(planning, "start", _stopped(planning.start))
        ref = _joins_as_planner_stops(client, tracker, label)

    [run] = _planning(tasks, goal)
    kept = _goal(goal["id"])
    assert kept["intake_at"] and kept["plan_task_id"] == run["id"], "the intake stays open with its run"
    assert plan_pass.planning(kept) and plan_pass.now(kept) == plan_pass.DRAFT, "the planner collects it"

    _starts_again(monkeypatch)
    _ends(events, run)
    _turn_of_plan(client, goal)

    assert "approve_plan" in [n["action"] for n in needs.of_goal(_goal(goal["id"]), [])]
    _approve(client, goal)
    _sweep(client, goal)
    assert ref in _work_tasks(tasks, goal) and len(_planning(tasks, goal)) == 1


def test_a_planner_that_stops_before_the_intake_recorded_its_run_starts_it_again_and_finds_the_same_task(
    client, parts, monkeypatch
):
    events, tracker, tasks = parts
    label = _label()
    goal = _made(client, label)

    with monkeypatch.context() as stopping:
        stopping.setattr(planning, "start", _stopped(planning.start, record=False))
        ref = _joins_as_planner_stops(client, tracker, label)

    [run] = _planning(tasks, goal)
    left = _goal(goal["id"])
    assert left["intake_at"] and not left["plan_task_id"], "the intake stays open, as a planner killed leaves it"

    _starts_again(monkeypatch)
    _sweep(client, goal)

    assert _planning(tasks, goal) == [run], "the run started again finds the task the stopped start made"
    resumed = _goal(goal["id"])
    assert resumed["plan_task_id"] == run["id"] and _plan_issues(goal) == [ref]
    assert intake.opened_at(resumed) == intake.opened_at(left), "the intake keeps the time it opened"


def test_a_start_that_fails_ends_the_intake_only_when_the_goal_has_not_recorded_its_run(client, parts, monkeypatch):
    events, tracker, tasks = parts
    label = _label()
    goal = _made(client, label)

    with monkeypatch.context() as failing:
        failing.setattr(planning, "start", _stopped(planning.start, record=False, failure=RuntimeError("lost")))
        ref = _joins(client, tracker, label)
    [run] = _planning(tasks, goal)
    ended = _goal(goal["id"])
    assert ended["intake_at"] is None and not ended["plan_task_id"], "a run the goal never recorded ends its intake"

    _sweep(client, goal)
    restarted = _goal(goal["id"])
    assert restarted["intake_at"] and restarted["plan_task_id"] == run["id"], "the next sweep starts one again"

    _ends(events, run)
    _turn_of_plan(client, goal)
    _approve(client, goal)
    _sweep(client, goal)
    assert ref in _work_tasks(tasks, goal)

    later_ref = tracker.add(REPO, _number(), body=CHECKS, labels=[label], title="Fix that")
    with monkeypatch.context() as failing:
        failing.setattr(planning, "start", _stopped(planning.start, failure=RuntimeError("lost")))
        _turn(client.app)
    [later] = [t for t in _planning(tasks, goal) if t["id"] != run["id"]]
    kept = _goal(goal["id"])
    assert kept["intake_at"] and kept["plan_task_id"] == later["id"], "a run the goal recorded keeps its intake"
    assert _plan_issues(goal) == [later_ref]


def test_an_intake_starting_waits_on_its_run_and_a_drafting_intake_says_the_other_tasks_keep_running():
    opened = datetime(2026, 1, 2, tzinfo=UTC)
    goal = {"id": "g-1", "status": "active", "watch": {"repos": []}, "intake_at": opened.isoformat()}
    before = {"version": 1, "created_at": (opened - timedelta(days=1)).isoformat(), "drafts": [], "invalid": []}
    own = {**before, "version": 2, "created_at": (opened + timedelta(minutes=1)).isoformat()}

    assert plan_pass.waits_on(goal, before, review_run.NONE, False) == plan_pass.STARTING
    assert plan_pass.waits_on(goal, own, review_run.NONE, False) == plan_pass.DECISION
    assert plan_pass.waits_on({**goal, "plan_task_id": "t-1"}, before, review_run.NONE, False) == plan_pass.DRAFT

    for autonomy in ("standard", "yolo"):
        note = actions.plan_decision({**goal, "plan_task_id": "t-1", "autonomy": autonomy}, before)["note"]
        assert "New issues wait for this plan." in note and "The goal's other tasks keep running." in note, note
        assert "No task starts" not in note


def test_two_issues_that_join_during_an_open_intake_go_into_one_later_intake(client, parts):
    events, tracker, tasks = parts
    label = _label()
    goal = _made(client, label)
    first = _joins(client, tracker, label)
    [run] = _planning(tasks, goal)

    # Titled apart: the issue builder writes the same sections into each, so alike they would be copies.
    second, third = _joins(client, tracker, label, title="Fix this"), _joins(client, tracker, label, title="Fix that")
    _sweep(client, goal)

    assert _planning(tasks, goal) == [run], "no intake starts while one is open"
    assert _plan_issues(goal) == [first]
    assert _link(second)["held_reason"] == _link(third)["held_reason"] == intake.HELD

    _ends(events, run)
    _turn_of_plan(client, goal)
    _approve(client, goal)
    _sweep(client, goal)

    later = [t for t in _planning(tasks, goal) if t["id"] != run["id"]]
    assert len(later) == 1 and _goal(goal["id"])["plan_task_id"] == later[0]["id"]
    assert _plan_issues(goal) == [second, third]
    assert first in _work_tasks(tasks, goal) and not {second, third} & _work_tasks(tasks, goal)


def test_an_issue_held_for_its_repo_stays_held_through_a_close_and_a_reopen_and_no_intake_plans_it(
    client, parts, monkeypatch
):
    """An issue of a goal with several repos that names none is held for its repo. The hold stays through a sweep,
    a close and a reopen, and no intake plans the issue in the goal's first repo."""
    _, tracker, tasks = parts
    _owner_can_push_to(monkeypatch, REPO, OTHER)
    _places(monkeypatch, None)
    tracker.goal_repos = (REPO, OTHER)
    label = _label()
    goal = _made(client, label, repos=(REPO, OTHER))
    ref = tracker.jira(f"WATCH-{_number()}", label, body=CHECKS)
    _turn(client.app)
    assert _link(ref)["held_kind"] == "no_repo" and _planning(tasks, goal) == []

    tracker.issues[ref].state = "closed"
    _sweep(client, goal)
    assert _link(ref)["state"] == "closed"
    tracker.issues[ref].state = "open"
    _turn(client.app)
    _sweep(client, goal)

    link = _link(ref)
    assert (link["state"], link["held_kind"], link["planned_at"]) == ("open", "no_repo", None), link
    assert _planning(tasks, goal) == [] and _work_tasks(tasks, goal) == set()


def test_an_intake_leaves_out_an_issue_held_for_its_repo(client, parts, monkeypatch):
    """An issue held for its repo has the goal's first repo as a stand-in on its link. An intake that another
    issue starts does not plan it there: it waits for its text to name its repo."""
    _, tracker, tasks = parts
    _owner_can_push_to(monkeypatch, REPO, OTHER)
    _places(monkeypatch, None)
    label = _label()
    goal = _made(client, label, repos=(REPO, OTHER))
    held = tracker.jira(f"WATCH-{_number()}", label, body=CHECKS)
    _turn(client.app)
    assert _link(held)["held_kind"] == "no_repo" and _planning(tasks, goal) == []

    other = _joins(client, tracker, label, OTHER)

    [run] = _planning(tasks, goal)
    assert _plan_issues(goal) == [other] and run["repo"] == OTHER
    assert _link(held)["held_kind"] == "no_repo"
    with db.session(autocommit=True) as conn:
        assert intake.refs(conn, _goal(goal["id"]), intake.most()) == [other]


def test_each_issue_links_the_planning_run_that_decides_on_it_and_its_task_the_one_that_planned_it(client, parts):
    """VL-17096: a card with no task once said "Queued" while a run planned its issue, and linked no run. Its page now
    links the run that has the issue, never the goal's newest one."""
    events, tracker, tasks = parts
    label = _label()
    goal = _made(client, label)

    def cards() -> tuple[dict, dict]:
        read = client.get(f"/v1/goals/{goal['id']}/issues", headers=OPERATOR).json()["issues"]
        served = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
        return {i["ref"]: i for i in read}, served

    first = _joins(client, tracker, label)
    [run] = _planning(tasks, goal)
    second = _joins(client, tracker, label, title="Fix this")

    on_board, served = cards()
    for ref, planned_in in ((first, run["id"]), (second, None)):
        card = on_board[ref]
        assert (card["column"], card["shown"], card["says"]) == ("running", "planning", "Muxxy is planning this issue")
        assert (card["opens"]["run"], card["opens"]["need_key"]) == (planned_in, None), "each names only its own run"
        assert "standing" not in card
    assert served["standing"]["state"] == "moving", served["standing"]
    assert [i["planning_run"] for i in served["issues"]] == [None, None], "no plan has decided on either yet"

    _ends(events, run)
    _turn_of_plan(client, goal)
    waits = needs.plan_need(needs.of_goal(_goal(goal["id"]), []))
    on_board, served = cards()
    assert on_board[first]["opens"]["run"] == run["id"]
    assert on_board[first]["opens"]["said"]["text"].startswith("This issue's plan waits for a decision.")
    assert on_board[second]["opens"]["said"]["text"].startswith("This issue is not in the plan")
    assert {on_board[ref]["opens"]["need_key"] for ref in (first, second)} == {needs.key_of(waits)}
    assert served["standing"]["state"] == "needs_you"

    # An edit of the plan comes from the run that wrote it.
    with db.session(autocommit=True) as conn:
        plan = plans.latest(conn, goal["id"])
        plans.save(
            conn, goal["id"], plan["drafts"], [], plans.EDITED, "dave", items=plan["items"], issues=plan["issues"]
        )
    assert cards()[0][first]["opens"]["run"] == run["id"]

    _approve(client, goal)
    _sweep(client, goal)
    [later] = [t for t in _planning(tasks, goal) if t["id"] != run["id"]]
    on_board, served = cards()
    assert on_board[second]["opens"]["run"] == later["id"]
    assert {i["ref"]: i["planning_run"] for i in served["issues"]} == {first: run["id"], second: None}
    _ends(events, later)
    _turn_of_plan(client, goal)
    _approve(client, goal)
    assert {i["ref"]: i["planning_run"] for i in cards()[1]["issues"]} == {first: run["id"], second: later["id"]}


def test_an_intake_run_is_given_only_the_new_issues_and_their_repos(client, parts):
    events, tracker, tasks = parts
    label = _label()
    goal = _made(client, label, repos=(REPO, OTHER))
    old = _joins(client, tracker, label, REPO, title="Old crash")
    [run] = _planning(tasks, goal)
    _ends(events, run)
    _turn_of_plan(client, goal)
    _approve(client, goal)
    _sweep(client, goal)
    assert old in _work_tasks(tasks, goal)

    new = _joins(client, tracker, label, OTHER, title="New crash")

    [later] = [t for t in _planning(tasks, goal) if t["id"] != run["id"]]
    assert _plan_issues(goal) == [new]
    assert (later["repo"], later["reads"]) == (OTHER, []), "the run works in the new issue's repo alone"
    assert "New crash" in later["description"] and "Old crash" not in later["description"]


def _earlier(client, goal):
    read = client.get(f"/v1/goals/{goal['id']}/plan/earlier", headers=OPERATOR)
    assert read.status_code == 200, read.text
    return [(i["ref"], i["decision"], i["version"]) for i in read.json()["issues"]]


def _planned_batch(client, parts, goal, label, titles, left_out=()):
    """One intake, planned and approved: issues with these titles join, and its plan leaves out the ones named."""
    events, tracker, tasks = parts
    refs = [tracker.add(REPO, _number(), body=CHECKS, labels=[label], title=title) for title in titles]
    _turn(client.app)
    [run] = [t for t in _planning(tasks, goal) if t["status"] != "closed"]
    decided = [("leave_out" if title in left_out else "keep") for title in titles]
    recorded = [
        ("issue_planned", {"ref": ref, "decision": decision, "reason": f"Why {title}."})
        for ref, decision, title in zip(refs, decided, titles, strict=True)
    ]
    _ends(events, run, recorded)
    _turn_of_plan(client, goal)
    _approve(client, goal)
    _sweep(client, goal)
    return refs


def test_a_watching_goals_earlier_plans_are_listed_newest_first_with_each_issue_once(client, parts):
    """Each batch of new issues has a plan of its own, so the newest plan alone listed one issue of 83."""
    label = _label()
    goal = _made(client, label)
    first = _planned_batch(client, parts, goal, label, ["Fix this", "Fix that"], left_out=["Fix that"])
    assert _earlier(client, goal) == [], "the newest plan is the goal's plan read"
    second = _planned_batch(client, parts, goal, label, ["Add a cache"])
    third = _planned_batch(client, parts, goal, label, ["Add a page"])

    newest = client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).json()["plan"]
    assert [i["ref"] for i in newest["issues"]] == third
    at = newest["version"]
    listed = _earlier(client, goal)
    assert listed == [(second[0], "keep", at - 1), (first[0], "keep", at - 2), (first[1], "leave_out", at - 2)]
    read = client.get(f"/v1/goals/{goal['id']}/plan/earlier", headers=OPERATOR).json()["issues"][0]
    assert (read["title"], read["repo"], read["reason"]) == ("Add a cache", REPO, "Why Add a cache.")

    # One a person took out of the goal is the goal's no longer.
    with db.session(autocommit=True) as conn:
        store.drop_ref(conn, goal["id"], second[0])
    assert [ref for ref, _, _ in _earlier(client, goal)] == first


CANCELED = {"owner": "planner", "situation": "canceled", "reason": "the task was canceled"}


def test_a_watching_goal_goes_on_without_an_issue_whose_task_a_person_canceled(client, parts):
    """Its issue stays open in the tracker, and a watching goal never takes a canceled task up again. The goal once
    called that issue stuck, asked its owner to decide on it, and logged it as Muxxy's own error."""
    events, tracker, tasks = parts
    label = _label()
    goal = _made(client, label)
    [done, canceled] = _planned_batch(client, parts, goal, label, ["Fix this", "Fix that"])
    by_ref = {t["external_ref"]: t for t in tasks.tasks.values()}
    by_ref[done]["status"] = tracker.issues[done].state = "closed"
    by_ref[canceled].update(status="canceled", goal_ended="", standing=CANCELED)

    _sweep(client, goal)

    assert _link(canceled)["set_aside"] == "its task was canceled" and by_ref[canceled]["status"] == "canceled"
    assert ("issue_set_aside", canceled) in [(kind, body.get("ref")) for kind, body in events.events]
    now = datetime.now(UTC)
    held = list(tasks.tasks.values())
    with db.session(autocommit=True) as conn:
        links = store.links(conn, goal["id"])
    for at in (now, now + 4 * stuck.AFTER):
        assert actions.for_goal(_goal(goal["id"]), links, held, now=at) == [], "nothing asks about it again"

    # A person's Retry takes it back.
    by_ref[canceled].update(status="queued", standing=None)
    _sweep(client, goal)
    assert _link(canceled)["set_aside"] is None


def test_an_intake_whose_plan_leaves_out_every_issue_can_be_approved_and_plan_again_moves_nothing(client, parts):
    events, tracker, tasks = parts
    label = _label()
    goal = _made(client, label)
    ref = _joins(client, tracker, label)
    [run] = _planning(tasks, goal)

    # Plan again reruns the intake with the person's note, and the goal stays active.
    again = client.post(f"/v1/goals/{goal['id']}/replan", json={"note": "Look again."}, headers=OPERATOR)
    assert again.status_code == 409, "not while its run drafts"
    _ends(events, run)
    _turn_of_plan(client, goal)
    again = client.post(f"/v1/goals/{goal['id']}/replan", json={"note": "Look again."}, headers=OPERATOR)
    assert again.status_code == 202, again.text
    assert again.json()["status"] == "active"
    assert _goal(goal["id"])["status"] == "active" and _goal(goal["id"])["intake_at"]
    [rerun] = [t for t in _planning(tasks, goal) if t["id"] != run["id"]]
    assert "Look again." in rerun["description"] and _plan_issues(goal) == [ref]

    _ends(events, rerun, [("issue_planned", {"ref": ref, "decision": "leave_out", "reason": "Fixed already."})])
    _turn_of_plan(client, goal)
    shown = client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).json()
    assert shown["plan"]["invalid"] == [], shown["plan"]["invalid"]

    _approve(client, goal)

    after = _goal(goal["id"])
    assert (after["status"], after["intake_at"]) == ("active", None)
    assert _link(ref)["dropped"] is True
    _sweep(client, goal)
    assert len(_planning(tasks, goal)) == 2, "an issue the plan left out starts no other intake"


def test_an_intake_plan_may_leave_out_every_issue_and_no_other_plan_may():
    issues = [{"ref": "github:o/r#1", "repo": "o/r", "title": "t"}]
    items = [{"ref": "github:o/r#1", "decision": "leave_out", "reason": "Done.", "depends_on": [], "replaced_by": []}]

    assert plans.validate([], ["o/r"], items, issues, intake=True) == []
    assert plans.validate([], ["o/r"], items, issues) == [
        "the plan runs nothing: it has no new task and keeps no issue"
    ]


def test_a_watching_goals_unasked_planning_spend_counts_from_its_open_intake():
    opened = datetime.now(UTC) - timedelta(minutes=5)
    goal_id = f"g-{uuid.uuid4().hex[:8]}"
    tasks, events = Tasks(), Events()
    for ref, at, spent in (
        (f"plan:{goal_id}:2:0:continue", opened - timedelta(hours=1), "12.00"),
        (f"plan:{goal_id}:3:0:continue", opened + timedelta(minutes=1), "1.00"),
    ):
        task = tasks.create(external_ref=ref, task_type="plan", goal_id=goal_id)
        task["created_at"] = at.isoformat()
        events.emit("attempt_finished", {"spent_usd": spent}, task_id=task["id"])
    goal = {"id": goal_id, "max_usd": "20", "spent_usd": "13", "intake_at": opened.isoformat()}

    assert planning_spend.unasked(goal_id, tasks, events) == Decimal("13.00")
    assert planning_spend.unasked(goal_id, tasks, events, opened) == Decimal("1.00")
    assert planning_spend.refusal(goal, {}, tasks, events) is None
    assert planning_spend.refusal({**goal, "intake_at": None}, {}, tasks, events).startswith(
        "planning has spent $13.00"
    )
    assert planning_spend.refusal({**goal, "spent_usd": "20"}, {}, tasks, events).startswith("the goal has spent")


def test_no_intake_starts_for_a_goal_that_spent_its_budget_or_has_one_open():
    goal = {"id": "g-1", "watch": {"repos": []}, "status": "active", "max_usd": "20", "spent_usd": "1"}

    before = intake.SINCE - timedelta(minutes=5)
    approved = {"version": 1, "created_at": (before - timedelta(days=1)).isoformat()}

    assert intake.due(goal, approved)
    assert not intake.due({**goal, "spent_usd": "20"}, approved)
    assert not intake.due({**goal, "intake_at": (intake.SINCE + timedelta(minutes=1)).isoformat()}, approved)
    assert not intake.due({**goal, "plan_task_id": "t-1"}, approved)
    assert not intake.due({**goal, "watch": None}, approved), "a goal that does not watch plans again as before"
    assert not intake.due({**goal, "status": "paused"}, approved)

    # An intake opened before this planner started, with no task and no plan of its own, was left starting.
    stranded = {**goal, "intake_at": before.isoformat()}
    assert intake.due(stranded, approved)
    assert not intake.due({**stranded, "plan_task_id": "t-1"}, approved)
    own = {"version": 2, "created_at": (before + timedelta(minutes=1)).isoformat()}
    assert not intake.due(stranded, own), "an intake whose plan waits for approval is not starting"
