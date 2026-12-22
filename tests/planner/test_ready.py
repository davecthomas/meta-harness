"""Issues in another status than their project asks for (planner/ready.py). Muxxy picks up only issues in their
pick-up status, by one test for every goal: a person's Include, pick by hand or Run as written moves the issue there
first, and one that did not move still waits, saying why. A project with statuses and no pick-up status has nothing
ready: Muxxy files nothing there, starts no goal on it, and Needs you asks a sysadmin to choose one. The issue
builder moves each issue Muxxy creates for a goal to that status (tests/planner/test_issue_builder.py)."""

import asyncio
import dataclasses
import uuid
from typing import Any

import pytest

from meta_harness import fallback
from meta_harness.planner import actions, filings, needs, ready, splits
from meta_harness.trackers import TrackerError
from meta_harness.trackers.base import CHOSEN, MOVED, NO_STATUS, NOT_CHOSEN, THERE, UNSET, Issue, Pickup, Ready
from meta_harness.planner.sweep import issues_done
from meta_harness.work import Work

from .test_planner import OPERATOR, migrated, registry  # noqa: F401
from .test_planning import CHECKS, REPO, _feature, _labeled, _planned, draft, planned, untracked, world  # noqa: F401
from .test_sizing import world as sized  # noqa: F401

READY = "Ready for Development"
SETTING = "trackers.jira.projects.VL.pickup_status"
UNSET_SAID = (
    "The Jira project VL has no pick-up status, so Muxxy picks up none of its issues and files none there. "
    "A sysadmin chooses one under Configuration, Issue trackers, Jira, in the project VL"
)
REFUSAL = "its workflow has no move to Ready for Development from Draft. Move the issue in Jira"


class Project:
    """The goal's project as a tracker with statuses holds it: an issue whose title starts with Draft is in Draft
    until it is moved. pickup: its pick-up status, "" while nobody chose one. refuses: the workflow refuses moves."""

    def __init__(self, made: Any) -> None:
        self.client, _, self.github, _, _ = made
        self.pickup = READY
        self.refuses = False
        self.moved: list[str] = []
        listing, reading = self.github.list_open, self.github.read

        def marked(issue):
            if not self.pickup:
                return dataclasses.replace(issue, status="Draft", awaits_status=NOT_CHOSEN)
            if issue.title.startswith("Draft") and issue.ref not in self.moved:
                return dataclasses.replace(issue, status="Draft", awaits_status=READY)
            return dataclasses.replace(issue, status=READY, awaits_status="")

        async def list_open(repo, label):
            return [marked(issue) for issue in await listing(repo, label)]

        async def read(ref):
            return marked(await reading(ref))

        async def ready_status() -> Pickup:
            if not self.pickup:
                return Pickup(UNSET, setting=SETTING, said=UNSET_SAID)
            return Pickup(CHOSEN, self.pickup, SETTING)

        async def make_ready(ref: str) -> Ready:
            if not self.pickup:
                return Ready(UNSET, SETTING, UNSET_SAID)
            if self.refuses:
                raise TrackerError(REFUSAL, retryable=False)
            if ref in self.moved:
                return Ready(THERE, SETTING)
            self.moved.append(ref)
            return Ready(MOVED, SETTING)

        self.github.list_open, self.github.read = list_open, read
        self.github.ready_status, self.github.make_ready = ready_status, make_ready

    def __call__(self, titles: list[str], **fields) -> tuple[dict, list[str]]:
        return _labeled(self.client, self.github, titles, **fields)


@pytest.fixture
def make(planned, monkeypatch) -> Project:  # noqa: F811
    """Makes a goal over an issue for each title, planned as Muxxy plans it, in a project with statuses."""
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    return Project(planned)


@pytest.fixture
def make_running(untracked, monkeypatch) -> Project:  # noqa: F811
    """make, for a goal whose plan was approved as it is (conftest.plans_approved_as_is)."""
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    return Project(untracked)


def _asked(client, goal: dict, action: str = "choose_issues") -> list[dict]:
    needs = client.get("/v1/needs", headers=OPERATOR).json()["needs"]
    return [n for n in needs if n["goal_id"] == goal["id"] and n["action"] == action]


def _plan_tasks(tasks, goal: dict) -> list[dict]:
    return [t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"] and t["task_type"] == "plan"]


def _choose(client, goal: dict, **choice: list[str]):
    return client.post(f"/v1/goals/{goal['id']}/issues/statuses", json=choice, headers=OPERATOR)


def test_a_goal_whose_issues_are_all_ready_asks_nothing_and_is_planned_at_once(planned, make):  # noqa: F811
    client, _, _, tasks, _ = planned
    goal, _ = make(["One", "Two"])
    assert _asked(client, goal) == []
    assert len(_plan_tasks(tasks, goal)) == 1


def test_a_goal_asks_about_only_the_issues_that_are_not_ready_and_waits_to_be_planned(planned, make):  # noqa: F811
    client, _, _, tasks, _ = planned
    goal, (_, waiting) = make(["One", "Draft two"])
    [need] = _asked(client, goal)
    assert need["what"] == (
        f"1 issue isn't in {READY}. Choose whether to move it there and include it. Planning starts after you choose."
    )
    assert _plan_tasks(tasks, goal) == []
    with ready.db.connect(autocommit=True) as conn:
        assert [link["ref"] for link in ready.undecided(ready.store.links(conn, goal["id"]))] == [waiting]


@pytest.mark.parametrize("choice", ["include", "leave_out"])
def test_the_choice_starts_planning_with_the_ready_issues_and_the_included_ones(planned, make, choice):  # noqa: F811
    client, events, _, tasks, _ = planned
    goal, (first, waiting) = make(["One", "Draft two"])
    answered = _choose(client, goal, **{choice: [waiting]})
    assert answered.status_code == 200, answered.text
    assert answered.json()["not_moved"] == []
    assert _asked(client, goal) == []
    [task] = _plan_tasks(tasks, goal)
    assert first in task["description"]
    assert (waiting in task["description"]) is (choice == "include")
    assert make.moved == ([waiting] if choice == "include" else []), "Include moves the issue to its status first"
    assert "issue_statuses_chosen" in events.types()


def test_include_that_the_tracker_will_not_move_leaves_the_issue_waiting_and_says_why(planned, make):  # noqa: F811
    client, events, _, tasks, _ = planned
    goal, (_, waiting) = make(["One", "Draft two"])
    make.refuses = True

    answered = _choose(client, goal, include=[waiting])

    assert answered.status_code == 200, answered.text
    [not_moved] = answered.json()["not_moved"]
    assert not_moved["ref"] == waiting and REFUSAL in not_moved["reason"]
    assert answered.json()["included"] == [] and make.moved == []
    assert len(_asked(client, goal)) == 1, "it still waits, and is asked about again"
    assert _plan_tasks(tasks, goal) == []
    [chosen] = [p for t, p in events.events if t == "issue_statuses_chosen"]
    assert chosen["included"] == []


def test_an_issue_that_becomes_ready_is_no_longer_asked_about(planned, make):  # noqa: F811
    client, events, github, _, _ = planned
    goal, (_, waiting) = make(["One", "Draft two"])
    ready.record(goal, [], events)
    assert _asked(client, goal) == [] and waiting in github.issues


def test_a_choice_is_one_answer_for_an_issue_that_waits(planned, make):  # noqa: F811
    client = planned[0]
    goal, (first, waiting) = make(["One", "Draft two"])
    assert _choose(client, goal).status_code == 422
    assert _choose(client, goal, include=[waiting], leave_out=[waiting]).status_code == 422
    refused = _choose(client, goal, include=[waiting, first])
    assert refused.status_code == 409 and "no longer waits for a status" in refused.json()["detail"]
    assert make.moved == [], "one refused choice moves none of them"
    assert len(_asked(client, goal)) == 1, "one refused choice saves none of them"


WAITING = {"ref": "jira:X-1", "state": "open", "awaits_status": READY, "tracker_status": "Draft"}


@pytest.mark.parametrize("settled", ready.SETTLED)
def test_only_work_that_has_begun_settles_an_issue_whatever_its_status(settled: str) -> None:
    assert ready.SETTLED == ("task_id", "planned_at")
    assert ready.waiting(WAITING) and not ready.waiting({**WAITING, settled: "yes"})
    # No way in of its own: a pick by hand, a Run as written or an old Include still waits for its status.
    assert ready.waiting({**WAITING, "picked": True, "run_anyway": True, "status_choice": "include"})


def test_an_issue_muxxy_could_not_move_waits_whatever_its_plan_or_split_recorded() -> None:
    """The plan's record and the split's are written before the move: on the retry list, only a task settles it."""
    draft = Issue("jira:X-1", REPO, 1, "t", "b", [], "open", awaits_status=READY)
    planned_link = {**WAITING, "planned_at": "yes"}

    assert ready.recorded_only(draft, planned_link) and ready.recorded_only(draft, None, part=True)
    assert not ready.recorded_only(draft, {**planned_link, "task_id": "t-1"})
    assert not ready.recorded_only(dataclasses.replace(draft, awaits_status=""), planned_link)
    assert ready.waits(draft, planned_link, unmoved=True) and ready.waits(draft, None, part=True, unmoved=True)
    assert not ready.waits(draft, planned_link) and not ready.waits(draft, None, part=True)
    assert not ready.waits(draft, {**planned_link, "task_id": "t-1"}, unmoved=True)


def test_a_retry_list_that_cannot_be_read_holds_the_issue_for_the_next_look(monkeypatch) -> None:
    def unreadable(_: Any) -> set[str]:
        raise RuntimeError("the events service is down")

    monkeypatch.setattr(filings, "waiting_refs", unreadable)
    assert ready.unmoved(None, "jira:X-1")
    monkeypatch.setattr(filings, "waiting_refs", lambda _: {"jira:X-2"})
    assert not ready.unmoved(None, "jira:X-1") and ready.unmoved(None, "jira:X-2")


def test_a_goal_is_met_without_the_issues_left_out_and_a_yolo_goal_without_any_that_wait() -> None:
    done = {"ref": "jira:X-2", "state": "closed"}
    unchosen = {**WAITING, "awaits_status": NOT_CHOSEN}
    assert not issues_done([done, WAITING], {"autonomy": "full"}), "nobody has chosen yet"
    assert issues_done([done, {**WAITING, "status_choice": "leave_out"}], {"autonomy": "full"})
    assert issues_done([done, WAITING], {"autonomy": "yolo"})
    assert not issues_done([WAITING], {"autonomy": "yolo"}), "a goal with nothing it works on is not met"
    # A project with no pick-up status is a sysadmin's to settle: no goal goes on without its issues.
    assert not issues_done([done, unchosen], {"autonomy": "yolo"})
    assert not issues_done([done, {**unchosen, "status_choice": "leave_out"}], {"autonomy": "full"})


def test_a_yolo_goal_is_planned_at_once_without_the_issues_that_are_not_ready_and_asks_nothing(
    planned,  # noqa: F811
    make,
    monkeypatch,
):
    from meta_harness.config import store as config_store

    current = config_store.current_document
    modes = {"autonomy_modes": ["full", "yolo"]}
    monkeypatch.setattr(
        config_store,
        "current_document",
        lambda kind: {**current(kind), **modes} if kind == "task_policy" else current(kind),
    )
    client, _, _, tasks, _ = planned
    goal, (first, waiting) = make(["One", "Draft two"], autonomy="yolo")
    [task] = _plan_tasks(tasks, goal)
    assert first in task["description"] and waiting not in task["description"]
    assert _asked(client, goal) == []
    shown = client.get(f"/v1/goals/{goal['id']}/issues", headers=OPERATOR).json()["issues"]
    [listed] = [issue for issue in shown if issue["waits_for_status"]]
    assert (listed["ref"], listed["tracker_status"], listed["awaits_status"]) == (waiting, "Draft", READY)
    assert listed["pickup_unset"] is False


def test_a_sweep_starts_only_the_ready_issues_and_an_included_one_at_the_next(untracked, make_running):  # noqa: F811
    client, _, _, tasks, _ = untracked
    goal, (first, waiting) = make_running(["One", "Draft two"])
    assert goal["status"] == "active"

    def started() -> set[str]:
        assert client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR).status_code == 200
        return {t["external_ref"] for t in tasks.tasks.values() if t.get("goal_id") == goal["id"]}

    assert started() == {first}
    [need] = _asked(client, goal)
    assert need["what"] == f"1 issue isn't in {READY}. Choose whether to move it there and include it."
    assert _choose(client, goal, include=[waiting]).status_code == 200
    assert started() == {first, waiting} and make_running.moved == [waiting]
    assert _asked(client, goal) == []


# --- A project with no pick-up status ---------------------------------------------------------------------


def test_a_project_with_no_pickup_status_takes_in_nothing_and_needs_you_says_why(
    untracked,  # noqa: F811
    make_running,
    monkeypatch,
):
    """A sysadmin emptied the setting under a running goal. Nothing is ready, whatever the goal's autonomy: the
    goal says why, and Needs you asks a sysadmin to choose one with a button that opens Issue trackers."""
    client, events, _, tasks, _ = untracked
    goal, (first, second) = make_running(["One", "Draft two"])
    make_running.pickup = ""
    # The planner sends its settings report each time it changes, as it does once started (cli._report_settings).
    monkeypatch.setattr(fallback, "_resend", lambda: events.emit("settings_checked", fallback.checked("planner")))

    assert client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR).status_code == 200

    assert {t["external_ref"] for t in tasks.tasks.values() if t.get("goal_id") == goal["id"]} == set()
    shown = {i["ref"]: i for i in client.get(f"/v1/goals/{goal['id']}/issues", headers=OPERATOR).json()["issues"]}
    assert all(shown[ref]["waits_for_status"] and shown[ref]["pickup_unset"] for ref in (first, second))
    assert _asked(client, goal) == [], "nobody is asked to include an issue there"
    [mine] = _asked(client, goal, actions.CHOOSE_PICKUP)
    assert mine["what"] == actions.PICKUP_SAID and mine["asks"] == "Choose a pick-up status"
    needs = client.get("/v1/needs", headers=OPERATOR).json()["needs"]
    [deployment] = [n for n in needs if n["action"] == actions.CHOOSE_PICKUP and not n["goal_id"]]
    assert deployment["what"] == f"{UNSET_SAID}." and deployment["title"] == SETTING
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["status"] == "active"


def test_only_a_sysadmin_is_asked_to_choose_a_pickup_status():
    """Issue trackers is a sysadmin's page: anyone else is asked nothing they cannot do there."""
    choose, approve = {"action": actions.CHOOSE_PICKUP}, {"action": "approve_plan"}
    goal = {"acts_as": "ana@example.com", "owner": "ana@example.com", "repos": ["acme/web"]}

    with Work.as_user("ana@example.com").run():
        assert needs.for_reader(goal, [choose, approve]) == [approve]
    with Work.as_user("root@example.com", admin=True).run():
        assert needs.for_reader({**goal, "owner": "root@example.com"}, [choose, approve]) == [choose, approve]
    assert needs.for_reader(goal, [choose, approve]) == [choose, approve], "a service's own work reads every need"


def test_a_planning_goal_whose_project_loses_its_pickup_status_waits_and_its_plan_says_why(planned, make):  # noqa: F811
    client, _, _, tasks, _ = planned
    goal, (waiting,) = make(["Draft one"])
    make.pickup = ""

    # Its owner's answer plans the goal, which finds nothing ready: it waits for a sysadmin, and is not paused.
    answered = _choose(client, goal, leave_out=[waiting])

    assert answered.status_code == 200 and answered.json()["planned"] is True, answered.text
    assert _plan_tasks(tasks, goal) == []
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["status"] == "planning"
    decision = client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).json()["decision"]
    assert (decision["state"], decision["says"]) == ("stopped", actions.PICKUP_SAID)
    assert len(_asked(client, goal, actions.CHOOSE_PICKUP)) == 1


def test_a_new_goal_on_a_project_with_no_pickup_status_is_refused_with_where_to_choose_one(planned, make):  # noqa: F811
    client = planned[0]
    make.pickup = ""
    body = {"statement": "Fix it", "repos": [REPO], "label": _label()}

    refused = client.post("/v1/goals", json=body, headers=OPERATOR)

    assert (refused.status_code, refused.json()["error"]) == (422, "NoPickupStatus")
    assert refused.json()["detail"] == UNSET_SAID
    assert refused.json()["kind"] == "setting", "a sysadmin's setting to fix"
    make.pickup = READY
    assert client.post("/v1/goals", json=body, headers=OPERATOR).status_code == 201


def test_a_goal_on_a_tracker_with_no_statuses_is_never_refused_for_its_pickup_status(planned):  # noqa: F811
    client, _, github, _, _ = planned
    assert asyncio.run(github.ready_status()) == Pickup(NO_STATUS)
    body = {"statement": "Fix it", "repos": [REPO], "label": _label()}
    made = client.post("/v1/goals", json=body, headers=OPERATOR)
    assert made.status_code == 201, made.text
    on_own = client.post(
        "/v1/goals", json={**body, "label": _label(), "tracker": "mh", "modality": "feature"}, headers=OPERATOR
    )
    assert on_own.status_code == 201, on_own.text


def _label() -> str:
    return f"mh:{uuid.uuid4().hex[:8]}"


def _number() -> int:
    return 1_000_000 + int(uuid.uuid4().hex[:10], 16)


# --- A person's pick by hand and Run as written -----------------------------------------------------------


def test_an_issue_picked_by_hand_is_moved_to_its_pickup_status_and_one_that_will_not_move_waits(planned, make):  # noqa: F811
    client, _, github, tasks, _ = planned
    picked = github.add(REPO, _number(), title="Draft picked", body=f"Do it.\n\n{CHECKS}")
    body = {"statement": "Fix it", "repos": [REPO], "refs": [picked]}

    made = client.post("/v1/goals", json=body, headers=OPERATOR)

    assert made.status_code == 201, made.text
    assert make.moved == [picked] and made.json()["said"] == []
    [task] = _plan_tasks(tasks, made.json())
    assert picked in task["description"], "taken in from its pick-up status, as any issue"

    make.refuses = True
    other = github.add(REPO, _number(), title="Draft other", body=f"Do it.\n\n{CHECKS}")
    again = client.post("/v1/goals", json={**body, "refs": [other]}, headers=OPERATOR)
    assert again.status_code == 201, again.text
    [said] = again.json()["said"]
    assert other in said and REFUSAL in said
    assert _plan_tasks(tasks, again.json()) == [] and len(_asked(client, again.json())) == 1, "it waits"


def test_an_issue_added_by_hand_is_moved_first_and_one_that_will_not_move_says_why(untracked, make_running):  # noqa: F811
    client, _, github, _, _ = untracked
    goal, _ = make_running(["One"])
    added = github.add(REPO, _number(), title="Draft added", body=f"Do it.\n\n{CHECKS}")
    make_running.refuses = True

    answered = client.post(f"/v1/goals/{goal['id']}/issues", json={"refs": [added]}, headers=OPERATOR)

    assert answered.status_code == 200, answered.text
    [said] = answered.json()["said"]
    assert added in said and REFUSAL in said and answered.json()["added"] == [added]


def _hold(sized_world, by_hand) -> tuple[Any, dict, str]:  # noqa: F811
    """A goal holding an issue too large for one run that Muxxy did not split, for a person to split or run."""
    client, _, tracker, _, sizer = sized_world
    from .test_sizing import _goal, _sweep

    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body=f"Everything.\n\nPaths: console\n\n{CHECKS}", labels=[goal["label"]])
    sizer.answers[ref] = {"size": "large", "reasons": ["22 files"], "missing": [], "split": ["One", "Two"]}
    by_hand(ref)
    _sweep(client, goal)
    return client, goal, ref


def test_run_as_written_moves_the_issue_first_and_a_move_that_fails_leaves_it_held_and_says_why(
    sized,  # noqa: F811
    split_by_hand,
):
    client, goal, ref = _hold(sized, split_by_hand)
    tracker = sized[2]
    moves: list[str] = []
    refuses = [True]

    async def ready_status() -> Pickup:
        return Pickup(CHOSEN, READY, SETTING)

    async def make_ready(asked: str) -> Ready:
        if refuses[0]:
            raise TrackerError(REFUSAL, retryable=False)
        moves.append(asked)
        return Ready(MOVED, SETTING)

    tracker.ready_status, tracker.make_ready = ready_status, make_ready

    refused = client.post(f"/v1/goals/{goal['id']}/issues/run-anyway", json={"ref": ref}, headers=OPERATOR)
    assert refused.status_code == 422 and REFUSAL in refused.json()["detail"]
    shown = {i["ref"]: i for i in client.get(f"/v1/goals/{goal['id']}/issues", headers=OPERATOR).json()["issues"]}
    assert shown[ref]["held_reason"], "still held: nothing changed"

    refuses[0] = False
    ran = client.post(f"/v1/goals/{goal['id']}/issues/run-anyway", json={"ref": ref}, headers=OPERATOR)
    assert ran.status_code == 200, ran.text
    assert moves == [ref]


# --- The pick-up state and the move ----------------------------------------------------------------------


COMPLETE = "Build it.\n\nPaths: src/a.py\n\n## Acceptance checks\n\n- make test"


def _asks_for(tracker, moves: list[str], refuses: bool = False) -> None:
    """The tracker's project asks for a status. The issues moved to it are kept in moves."""

    async def ready_status() -> Pickup:
        return Pickup(CHOSEN, READY, SETTING)

    async def make_ready(ref: str) -> Ready:
        if refuses:
            raise TrackerError("its workflow has no move to Ready. Move the issue in Jira", retryable=False)
        moves.append(ref)
        return Ready(MOVED, SETTING)

    tracker.ready_status, tracker.make_ready = ready_status, make_ready


def test_a_plans_complete_issues_are_moved_to_the_status_once_they_are_made(world):  # noqa: F811
    client, events, tracker, tasks = world
    moves: list[str] = []
    _asks_for(tracker, moves)
    goal = _feature(client)
    _planned(client, events, tasks, goal, [draft("store", body=COMPLETE), draft("api", ("store",), body=COMPLETE)])
    approved = client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR)
    assert approved.status_code == 200, approved.text
    assert moves == [issue.ref for issue in tracker.created] and len(moves) == 2


def test_an_incomplete_task_is_not_created_and_the_refusal_says_what_it_lacks(world):  # noqa: F811
    client, events, tracker, tasks = world
    moves: list[str] = []
    _asks_for(tracker, moves)
    goal = _feature(client)
    _planned(client, events, tasks, goal, [draft("store", body=COMPLETE), draft("api")])
    refused = client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR)
    assert refused.status_code == 409
    assert "the task api lacks a Paths: line. Edit it to add what it lacks" in refused.json()["detail"]
    assert tracker.created == [] and moves == []


def test_an_issue_the_tracker_will_not_move_stays_the_goals_and_its_page_says_what_to_do(world):  # noqa: F811
    client, events, tracker, tasks = world
    _asks_for(tracker, [], refuses=True)
    goal = _feature(client)
    _planned(client, events, tasks, goal, [draft("store", body=COMPLETE)])
    filings.install(events)
    try:
        assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    finally:
        filings.install(None)
    [made] = tracker.created
    # On the one retry list, which the goal's page reads for its own issues (filings.unmoved_of).
    [said] = filings.unmoved_of(events, [{"ref": made.ref, "state": "open"}])
    assert said["ref"] == made.ref and "Move the issue in Jira" in said["reason"]
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["status"] == "active"


def test_the_page_asks_once_for_the_open_issues_that_were_not_moved() -> None:
    found = [{"ref": "jira:X-1", "reason": "no such move. Move it in Jira"}, {"ref": "jira:X-2", "reason": "same"}]
    [need] = ready.needs(found, [])
    assert need["ref"] == "jira:X-1" and "Move it in Jira" in need["what"] and "1 more" in need["what"]
    assert ready.needs(found[:1], [{"ref": "jira:X-1"}]) == []
    assert ready.needs(None, []) == []


async def test_a_tracker_with_no_statuses_asks_for_none_and_passes_the_check(monkeypatch) -> None:
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    assert await ready.pickup(object()) == Pickup(NO_STATUS)
    assert await ready.chosen(object()) == Pickup(NO_STATUS)
    assert await ready.move_in(object(), "github:o/r#1") == Pickup(NO_STATUS)


async def test_the_one_check_refuses_a_project_with_no_pickup_status_and_lists_it_once(monkeypatch) -> None:
    monkeypatch.setattr(fallback, "DEFAULTED", {})

    class Unset:
        async def ready_status(self) -> Pickup:
            return Pickup(UNSET, setting=SETTING, said=UNSET_SAID)

    with pytest.raises(ready.NoPickupStatus, match="has no pick-up status") as refused:
        await ready.chosen(Unset())
    with pytest.raises(ready.NoPickupStatus):
        await ready.move_in(Unset(), "jira:VL-1")

    assert refused.value.fix_at == "config:trackers"
    assert list(fallback.DEFAULTED) == [SETTING], "Needs you lists the project once"

    class Chosen:
        async def ready_status(self) -> Pickup:
            return Pickup(CHOSEN, READY, SETTING)

    assert (await ready.chosen(Chosen())).status == READY
    assert fallback.DEFAULTED == {}, "choosing one drops it from Needs you"


def test_what_a_splits_part_or_a_plans_task_lacks_is_said_in_its_own_words():
    assert splits.lacking("Fix it.") == ["an acceptance check under '## Acceptance checks'", "a 'Paths:' line"]
    assert splits.lacking("Fix it.\n\n## Tests\n\n- make test") == ["a 'Paths:' line"]
    assert splits.lacking("Fix it.\n\nPaths: src\n\n## Acceptance checks\n\n- make test") == []
    drafts = [
        {"draft_id": "api", "body": "Build api."},
        {"draft_id": "ui", "body": "Build ui.\n\nPaths: console/src"},
        {"draft_id": "docs", "body": "Paths: docs\n\n## Done when\n\n- the page reads right"},
    ]
    assert ready.incomplete(drafts) == [
        "the task api lacks acceptance checks and a Paths: line. Edit it to add what it lacks",
        "the task ui lacks acceptance checks. Edit it to add what it lacks",
    ]
