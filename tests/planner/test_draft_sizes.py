"""A plan's new tasks are sized before the plan is shown, and the planner resizes the ones too large."""

import asyncio
import threading
import time

import pytest
from fastapi.testclient import TestClient

from meta_harness import work
from meta_harness.planner import draft_sizes, plan_api, planning, plans
from meta_harness.planner.sizing import Sized

from .test_planner import OPERATOR, Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import WritingTracker, _feature, draft


class Sizer:
    """Says a task is large while its title is in `large`, and that one in `bare` lacks its checks."""

    def __init__(self):
        self.large: set[str] = set()
        self.bare: set[str] = set()
        self.asked: list[str] = []

    async def __call__(self, issue):
        self.asked.append(issue.title)
        if issue.title in self.large:
            return Sized(
                "large", reasons=["it changes the API and the store"], split=["The API", "The store"], model="m"
            )
        return Sized("small", missing=["acceptance_checks"] if issue.title in self.bare else [], model="m")


@pytest.fixture
def world():
    from meta_harness.planner.service import create_app

    events, tracker, tasks, sizer = Events(), WritingTracker(), FakeTasks(), Sizer()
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
    with TestClient(app) as client:
        yield client, events, tasks, sizer


def _ends(client, events, tasks, goal: dict, drafts: list[dict]) -> dict:
    """The goal's running planning task ends having drafted these. Returns the plan the API then shows."""
    task = next(t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"] and t["status"] == "queued")
    for d in drafts:
        events.emit("issue_drafted", d, task_id=task["id"])
    task["status"] = "closed"
    return client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).json()


def _plan_tasks(tasks, goal: dict) -> list[dict]:
    return [t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"] and t["task_type"] == "plan"]


def test_a_task_too_large_for_one_pull_request_sends_the_planner_back_before_anyone_approves(world):
    """A plan's own tasks used to skip the sizer: one written too large ran until it was out of turns, and
    then had to be split."""
    client, events, tasks, sizer = world
    goal = _feature(client)
    sizer.large = {"Build api"}

    first = _ends(client, events, tasks, goal, [draft("store"), draft("api", ("store",))])

    assert sizer.asked == ["Build store", "Build api"], "each new task is sized, as an issue is before it runs"
    [why] = first["plan"]["invalid"]
    assert why.startswith("the task api is too large for one pull request: it changes the API and the store")
    assert "Split it into smaller tasks, or ask for a new plan" in why
    # The planner is sent back by itself, told which task and how it could split.
    assert first["planning_task_id"], "the goal has a planning task again: its page says the planner is working"
    [_, again] = _plan_tasks(tasks, goal)
    assert again["external_ref"].endswith(":resize1")
    assert "- api (Build api) is too large for one pull request" in again["description"]
    assert "It could split into: The API; The store." in again["description"]
    assert "Keep every task that is not named here as it is" in again["description"]
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 409

    # The run that resizes revises the plan: the tasks are in its prompt in full, it writes the two that replace
    # the large one and says so, and the task it does not name is kept as it was.
    assert "--- the plan so far ---" in again["description"] and "## store (" in again["description"]
    events.emit(
        "issue_planned",
        {"ref": "api", "decision": "split", "reason": "Too large.", "replaced_by": ["api-routes", "api-models"]},
        task_id=again["id"],
    )
    resized = _ends(client, events, tasks, goal, [draft("api-routes", ("store",)), draft("api-models")])

    assert [d["draft_id"] for d in resized["plan"]["drafts"]] == ["store", "api-routes", "api-models"]

    assert resized["plan"]["invalid"] == [] and resized["planning_task_id"] is None
    assert len(_plan_tasks(tasks, goal)) == 2, "sized right, the planner is not sent back again"
    sized = [e for e in events.events if e[0] == "issue_sized"]
    assert len(sized) == 4 and sized[0][1]["ref"] == f"draft:{goal['id']}:store", (
        "each sizing is recorded, with its cost"
    )
    assert sizer.asked == ["Build store", "Build api", "Build api-routes", "Build api-models"], (
        "the task the planner kept as it was is not sized again"
    )


def test_the_planner_is_sent_back_a_bounded_number_of_times_and_then_the_plan_says_what_is_wrong(world):
    client, events, tasks, sizer = world
    # Strict about its issues: a task that lacks what a run needs is sent back too, not only one too large.
    goal = _feature(client, strict_issues=True)
    sizer.large = {"Build api"}
    sizer.bare = {"Build ui"}

    for _ in range(draft_sizes.DEFAULT_ROUNDS + 1):
        shown = _ends(client, events, tasks, goal, [draft("api"), draft("ui", ("api",))])

    assert len(_plan_tasks(tasks, goal)) == draft_sizes.DEFAULT_ROUNDS + 1, "the first plan, then its resize rounds"
    assert shown["planning_task_id"] is None, "after them the plan is the operator's, with what is wrong said"
    assert shown["plan"]["invalid"] == [
        "the task api is too large for one pull request: it changes the API and the store. Split it into smaller "
        "tasks, or ask for a new plan",
        "the task ui lacks acceptance checks. Edit it to add what it lacks, or ask for a new plan",
    ]


def test_a_plan_whose_tasks_are_all_one_runs_work_is_approvable_at_once(world):
    client, events, tasks, sizer = world
    goal = _feature(client)
    # What a task lacks stops it only in a strict goal, as it does an issue the sweep takes in.
    sizer.bare = {"Build api"}

    shown = _ends(client, events, tasks, goal, [draft("store"), draft("api", ("store",))])

    assert shown["plan"]["invalid"] == [] and shown["planning_task_id"] is None
    assert len(_plan_tasks(tasks, goal)) == 1
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200


def test_a_task_whose_text_changed_is_sized_again_and_one_that_could_not_be_sized_is_tried_again(world):
    client, events, tasks, sizer = world
    goal = _feature(client)
    sizer.large = {"Build api"}
    _ends(client, events, tasks, goal, [draft("store"), draft("api", ("store",))])

    # The planner kept api's id and title and rewrote its body: new text, so a new sizing.
    sizer.large = set()
    smaller = draft("api", ("store",), body="Build only the routes.\n\n## Acceptance checks\n\n- make test")
    resized = _ends(client, events, tasks, goal, [draft("store"), smaller])

    assert resized["plan"]["invalid"] == []
    assert sizer.asked == ["Build store", "Build api", "Build api"]


def test_one_plan_is_collected_by_one_caller_at_a_time_so_each_task_is_sized_once(world):
    """Each read of the plan's page, and the sweep, once started its own sizing of the whole plan: one task
    was sized five times, and the gateway's request limit refused the rest."""
    client, events, tasks, sizer = world
    goal = _feature(client)
    task = next(t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"])
    for d in [draft("store"), draft("api", ("store",))]:
        events.emit("issue_drafted", d, task_id=task["id"])
    task["status"] = "closed"
    goal = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    asked: list[str] = []

    async def slow(issue):
        asked.append(issue.title)
        await asyncio.sleep(0.01)
        return Sized("small", model="m")

    async def five() -> list:
        return await asyncio.gather(*(planning.collect(goal, tasks, events, sizer=slow) for _ in range(5)))

    saved = [plan for plan in asyncio.run(five()) if plan]

    assert asked == ["Build store", "Build api"], "five callers at once, and each task sized once"
    assert [plan["version"] for plan in saved] == [1]


def test_a_read_of_the_plan_does_not_wait_out_the_sizing_of_its_tasks(world, monkeypatch):
    """The plan's section was a bare spinner for as long as sizing took: the read was held until every task
    of the plan was sized."""
    client, events, tasks, sizer = world
    goal = _feature(client)
    monkeypatch.setattr(plan_api, "PLAN_WAIT_SECONDS", 0.05)
    release = asyncio.Event()

    async def held(issue):
        await release.wait()
        return Sized("small", model="m")

    monkeypatch.setattr(type(sizer), "__call__", lambda self, issue: held(issue))

    shown = _ends(client, events, tasks, goal, [draft("store")])

    assert shown["plan"] is None and shown["planning_task_id"], "answered at once: the planner is still working"
    # The collecting went on behind the read. Once the sizing ends, the next read has the plan.
    client.portal.call(release.set)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        shown = client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).json()
        if shown["plan"] and not shown["planning_task_id"]:
            break
        time.sleep(0.02)
    assert shown["plan"]["version"] == 1 and shown["planning_task_id"] is None


def test_a_plans_tasks_are_sized_a_few_at_once_and_kept_in_the_drafts_order():
    """A plan of 22 tasks was sized one after another, about 25 seconds each: the plan reached its page ten
    minutes after its planning run ended."""
    goal = {"id": "g-at-once", "repos": ["o/web"]}
    drafts = [{"draft_id": f"t{n}", "title": f"Task {n}", "body": "Build it."} for n in range(15)]
    asked: list[str] = []
    running, most = 0, 0

    async def slow(issue):
        nonlocal running, most
        asked.append(issue.title)
        running += 1
        most = max(most, running)
        # The later tasks finish first, so the order kept is the drafts', not the finishing order.
        await asyncio.sleep(0.2 - 0.01 * int(issue.title.split()[1]))
        running -= 1
        return Sized("large" if issue.title in ("Task 3", "Task 11") else "small", model="m")

    events = Events()
    started = time.monotonic()
    found = asyncio.run(draft_sizes.findings(goal, drafts, slow, events))
    took = time.monotonic() - started

    assert sorted(asked) == sorted(d["title"] for d in drafts), "one sizing for each task"
    assert most == draft_sizes.SIZED_AT_ONCE
    assert took < 1.5, f"15 sizings of up to 0.2 s each, six at once, took {took:.2f} s"
    assert [f["draft_id"] for f in found] == ["t3", "t11"]
    sized = [payload["ref"] for kind, payload in events.events if kind == "issue_sized"]
    assert sized == [f"draft:g-at-once:t{n}" for n in range(15)]


def test_a_plans_task_sized_again_after_a_restart_records_each_sizing_and_its_cost():
    """The sizes a plan's tasks were given are kept in the planner's memory. A restart before the plan was saved
    sized them again, and paid again, but the second sizing's event had the first one's id: the event service
    dropped it, and the Costs page never counted that spend."""
    goal = {"id": "g-restart", "repos": ["o/web"]}
    drafts = [{"draft_id": "store", "title": "Build store", "body": "Build it."}]
    asked: list[str] = []

    async def sizer(issue):
        asked.append(issue.title)
        return Sized("small", model="m", usd_cost="0.003")

    events = Events()
    asyncio.run(draft_sizes.findings(goal, drafts, sizer, events, task_id="t-plan"))
    asyncio.run(draft_sizes.findings(goal, drafts, sizer, events, task_id="t-plan"))
    assert asked == ["Build store"], "a task kept as it was is not sized again while the planner runs"
    # What a restart forgets.
    draft_sizes._sized.pop(goal["id"])
    asyncio.run(draft_sizes.findings(goal, drafts, sizer, events, task_id="t-plan"))

    assert asked == ["Build store", "Build store"]
    stored = [e for e in events.stored.values() if e["event_type"] == "issue_sized"]
    assert [(e["payload"]["ref"], e["payload"]["usd_cost"]) for e in stored] == [
        ("draft:g-restart:store", "0.003"),
        ("draft:g-restart:store", "0.003"),
    ], "each paid sizing is its own event"


def test_the_call_that_sizes_a_plans_task_names_its_goal_and_planning_task():
    """The call's own record names the same task as its issue_sized event."""
    about: list[tuple[str, str]] = []

    async def sizer(issue):
        about.append((work.current().goal_id, work.current().task_id))
        return Sized("small", model="m")

    goal = {"id": "g-named", "repos": ["o/web"]}
    drafts = [{"draft_id": "store", "title": "Build store", "body": "Build it."}]
    asyncio.run(draft_sizes.findings(goal, drafts, sizer, Events(), task_id="t-plan"))
    assert about == [("g-named", "t-plan")]


def test_while_muxxy_sizes_an_ended_runs_tasks_the_plan_says_how_many_it_has_sized(world, monkeypatch):
    """The Plan tab said the planning run was writing the plan for ten minutes after its run had ended."""
    client, events, tasks, sizer = world
    goal = _feature(client)
    monkeypatch.setattr(plan_api, "PLAN_WAIT_SECONDS", 0.05)
    release = asyncio.Event()

    async def held(issue):
        if issue.title == "Build api":
            await release.wait()
        return Sized("small", model="m")

    monkeypatch.setattr(type(sizer), "__call__", lambda self, issue: held(issue))
    task_id = next(t["id"] for t in tasks.tasks.values() if t.get("goal_id") == goal["id"])

    shown = _ends(client, events, tasks, goal, [draft("store"), draft("api", ("store",))])
    deadline = time.monotonic() + 10
    while shown["decision"]["says"] != "The plan is written. Muxxy has checked the size of 1 of its 2 tasks.":
        assert time.monotonic() < deadline, shown["decision"]["says"]
        time.sleep(0.02)
        shown = client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).json()
    assert planning.step(goal["id"]) == {"step": "sizing", "sized": 1, "of": 2, "wrote": True, "task_id": task_id}

    client.portal.call(release.set)
    while not shown["plan"]:
        assert time.monotonic() < deadline
        time.sleep(0.02)
        shown = client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).json()
    # Asked of the read that showed the plan: the step held in memory ends a moment after the save, and this
    # test once failed on main by reading it in that moment.
    assert shown["planning_task_id"] is None, "the step clears once the plan is saved"
    assert shown["decision"]["state"] not in ("drafting", "improving"), shown["decision"]
    # Each step was told as it began, so the page read the plan at each with no timer.
    told = [payload for kind, payload in events.events if kind == "plan_collecting"]
    sizing = [{"goal_id": goal["id"], "step": "sizing", "sized": count, "of": 2} for count in (0, 1, 2)]
    assert told == [{"goal_id": goal["id"], "step": "reading"}, *sizing, {"goal_id": goal["id"], "step": "writing"}]


def test_no_read_shows_a_saved_plan_beside_a_step_still_under_way(world, monkeypatch):
    """A read found the plan saved while the step said Muxxy was still rewriting it, and main went red. Saving
    the plan and ending the step are separate moves. Held at each point between them, a read shows the plan
    still being written, or the plan saved with nothing under way: never a mix of the two."""
    client, events, tasks, sizer = world
    goal = _feature(client)
    monkeypatch.setattr(plan_api, "PLAN_WAIT_SECONDS", 0.05)
    written, saved, go_on, end = threading.Event(), threading.Event(), threading.Event(), threading.Event()
    save, to_thread = plans.save, asyncio.to_thread

    def held_save(*args, **kwargs):
        # The plan's row is written, and the save goes on.
        plan = save(*args, **kwargs)
        written.set()
        go_on.wait(10)
        return plan

    async def held_return(fn, /, *args, **kwargs):
        # The save is done, and the collecting has not yet gone on past it.
        result = await to_thread(fn, *args, **kwargs)
        if getattr(fn, "__qualname__", "") == "_collect.<locals>.save":
            saved.set()
            await to_thread(end.wait, 10)
        return result

    monkeypatch.setattr(plans, "save", held_save)
    monkeypatch.setattr(asyncio, "to_thread", held_return)
    try:
        _ends(client, events, tasks, goal, [draft("store")])
        assert written.wait(10), "the collecting reached the save"
        during = client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).json()
        go_on.set()
        assert saved.wait(10), "the save ended"
        assert planning.step(goal["id"])["step"] == "writing", "held after the save, before the step ends"
        after = client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).json()
    finally:
        go_on.set()
        end.set()

    assert during["plan"] is None and during["planning_task_id"], "the plan shows once its save is done"
    assert during["decision"]["says"] == "The plan is written. Muxxy is rewriting it in plain words."
    assert after["plan"]["version"] == 1 and after["planning_task_id"] is None
    assert after["decision"]["state"] not in ("drafting", "improving"), after["decision"]


def test_a_read_shows_the_step_only_while_the_plan_it_collects_is_unsaved():
    """A read takes the step, then reads the goal and its plan. The save can land between any two of those."""
    taken = {"step": "writing", "wrote": True, "task_id": "t-2"}
    drafting = {"id": "g", "plan_task_id": "t-2"}
    older = {"version": 1, "task_id": "t-1"}
    new = {"version": 2, "task_id": "t-2"}

    assert planning.as_read(drafting, older, taken) == (drafting, taken), "before the save"
    assert planning.as_read(drafting, None, taken) == (drafting, taken), "before the goal's first plan is saved"
    # The goal was read before the save, and the plan after it: the run is over.
    assert planning.as_read(drafting, new, taken) == ({**drafting, "plan_task_id": None}, None)
    assert planning.as_read(drafting, new, None) == ({**drafting, "plan_task_id": None}, None)
    done = {"id": "g", "plan_task_id": None}
    assert planning.as_read(done, new, taken) == (done, None), "both read after the save"
    # The run started next is not the one the step was about.
    resizing = {"id": "g", "plan_task_id": "t-3"}
    assert planning.as_read(resizing, new, taken) == (resizing, None)


def test_the_planners_work_after_a_run_names_the_planning_task_so_its_page_shows_it(world):
    """The planning task's page showed Queued, Task run and Closed: the sizing, the writing pass and the plan
    saved were recorded under the goal alone."""
    client, events, tasks, sizer = world
    goal = _feature(client)
    task = next(t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"] and t["status"] == "queued")

    _ends(client, events, tasks, goal, [draft("store"), draft("api", ("store",))])

    after = [e for e in events.stored.values() if e["event_type"] in ("issue_sized", "writing_checked", "plan_saved")]
    assert {e["event_type"] for e in after} >= {"issue_sized", "plan_saved"}
    assert all(e.get("task_id") == task["id"] for e in after), [(e["event_type"], e.get("task_id")) for e in after]


def test_a_saved_version_is_read_whole_with_its_tasks_sizes_and_starts_no_collecting(world):
    """A planning task's page reads the version its run made: the goal's newest plan may be a later one."""
    client, events, tasks, sizer = world
    goal = _feature(client)
    sizer.large = {"Build api"}
    _ends(client, events, tasks, goal, [draft("store"), draft("api", ("store",))])

    read = client.get(f"/v1/goals/{goal['id']}/plan/versions/1", headers=OPERATOR)
    assert read.status_code == 200
    assert {d["draft_id"]: d.get("size") for d in read.json()["plan"]["drafts"]} == {"store": "small", "api": "large"}
    missing = client.get(f"/v1/goals/{goal['id']}/plan/versions/9", headers=OPERATOR)
    assert missing.status_code == 404 and "version 9" in missing.json()["detail"]
