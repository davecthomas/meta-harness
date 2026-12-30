import asyncio
import threading
import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
import starts

from meta_harness import db, migrations, remote
from meta_harness.scheduler import admission as admission_module
from meta_harness.scheduler import holds
from meta_harness.scheduler.admission import LOCK_TTL, Admission, areas_for, conflicts, has_open_pull_request
from meta_harness.tasks import kinds
from meta_harness.tasks import store as task_store
from meta_harness.tasks.client import TaskApiError

pytestmark = pytest.mark.db
# When something changed a task after it was made. One of `Tasks.add` has no times, so nothing has.
LATER = "2026-12-12T10:00:00+00:00"


@pytest.fixture(scope="module", autouse=True)
def migrated():
    try:
        with db.connect() as conn:
            migrations.apply(conn)
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


class Tasks:
    def __init__(self):
        self.tasks: dict[str, dict] = {}

    def add(self, repo, status="queued", priority=0, paths=None, goal_id=None, resume=None):
        task_id = f"t-{uuid.uuid4().hex[:10]}"
        self.tasks[task_id] = {
            "id": task_id,
            "repo": repo,
            "status": status,
            "priority": priority,
            "paths": paths or [],
            "goal_id": goal_id,
            "n": len(self.tasks),
            "resume": resume,
        }
        return task_id

    def list(self, statuses, goal_id, limit):
        rows = [t for t in self.tasks.values() if (not statuses or t["status"] in statuses)]
        rows = [t for t in rows if goal_id is None or t["goal_id"] == goal_id]
        return sorted(rows, key=lambda t: (-t["priority"], t["n"]))[:limit]

    def get(self, task_id):
        return self.tasks[task_id]

    def stopped_by_switch(self, task_id, retries):
        self.tasks[task_id]["stopped_by_switch"] = True


class Goals:
    def __init__(self):
        self.goals = {}
        # Goals that cannot be read, as when the planner does not answer.
        self.unreadable: set[str] = set()
        # What a look at a task's issue finds, by task, and each look with the start it was for.
        self.issues: dict[str, dict | Exception] = {}
        self.refreshed: list[tuple[str, bool, bool]] = []

    def get(self, goal_id):
        if goal_id in self.unreadable:
            raise ConnectionError("the planner did not answer")
        return self.goals[goal_id]

    def refresh(self, task_id, anew, person):
        self.refreshed.append((task_id, anew, person))
        found = self.issues.get(task_id, {})
        if isinstance(found, Exception):
            raise found
        return {"state": "go", "why": "", "waits": [], "written": False} | found


class Events:
    def __init__(self, spent=None):
        self.spent = spent or {}
        self.emitted = []
        # What the event service keeps: one event for each event id.
        self.stored: dict[str, tuple] = {}

    def emit(self, event_type, payload=None, **fields):
        self.emitted.append((event_type, payload, fields.get("task_id")))
        self.stored.setdefault(fields.get("event_id") or str(uuid.uuid4()), (event_type, fields.get("task_id")))

    def read(self, from_position, limit, task_id=None, event_type=None):
        # The event service takes several task ids at once, separated by commas, and each event names its task.
        return {
            "events": [
                {"task_id": one, "payload": {"spent_usd": str(s)}}
                for one in (task_id or "").split(",")
                for s in self.spent.get(one, [])
            ]
        }


@pytest.fixture
def repo():
    # The concurrency limit counts every lock, so each test starts with no locks from earlier tests.
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM scheduler.repo_area_lock WHERE repo LIKE 'test/%'")
    return f"test/repo-{uuid.uuid4().hex[:8]}"


def _admission(tasks, goals=None, events=None, max_running=5, **more):
    started = []

    async def start(task_id):
        started.append(task_id)
        tasks.tasks[task_id]["status"] = "running"

    return Admission(tasks, goals, events or Events(), start, max_running, **more), started


def test_areas_and_conflicts():
    assert areas_for({"paths": ["src/a.py", "/src/b.py", "docs/", "./docs"]}) == ["docs", "src/a.py", "src/b.py"]
    assert areas_for({"paths": []}) == []
    assert conflicts(["*"], ["docs"]) and conflicts(["src"], ["src", "docs"]) and not conflicts(["src"], ["docs"])
    # A task with no area runs beside any other, even one holding a whole-repo lock from before.
    assert not conflicts([], ["*"]) and not conflicts([], [""]) and not conflicts(["src"], [""])
    # Areas are paths: one conflicts with another that is the same path or a directory above or below it.
    goals, tasks = "console/src/features/goals", "console/src/features/tasks"
    assert not conflicts([goals], [tasks])
    assert conflicts(["console"], [goals]) and conflicts([goals + "/GoalPage.tsx"], [goals])
    assert not conflicts(["src/a"], ["src/ab"])


async def test_two_tasks_on_one_repo_area_run_in_turn(repo):
    tasks = Tasks()
    first, second = tasks.add(repo, priority=1, paths=["src"]), tasks.add(repo, paths=["src/b.py"])
    admission, started = _admission(tasks)
    result = await admission.pass_once()
    assert result.started == [first]
    assert "is changing the same files" in result.held[second]
    tasks.tasks[first]["status"] = "ready"
    result = await admission.pass_once()
    assert result.released == [first]
    assert result.started == [second]


async def test_a_task_admitted_again_after_a_retry_records_a_second_admission(repo):
    """Its id was the task alone, so the event service dropped every admission after the first, and a retried
    task's path showed a wait for the scheduler that never ended."""
    tasks, events = Tasks(), Events()
    task_id = tasks.add(repo)
    tasks.tasks[task_id]["status_changed_at"] = "2026-12-12T09:00:00+00:00"
    admission, started = _admission(tasks, events=events)
    await admission.pass_once()

    # Its run fails, and a person retries it: it joins the queue again.
    tasks.tasks[task_id]["status"] = "failed"
    await admission.pass_once()
    tasks.tasks[task_id].update(status="queued", status_changed_at="2026-12-12T10:00:00+00:00")
    await admission.pass_once()

    assert started == [task_id, task_id]
    admitted = [kind for kind, _ in events.stored.values() if kind == "task_admitted"]
    assert len(admitted) == 2, "the event service keeps both admissions"


async def test_a_task_behind_several_holders_names_them_all_in_one_order_every_pass(repo):
    tasks = Tasks()
    one, two = tasks.add(repo, priority=3, paths=["src/a"]), tasks.add(repo, priority=2, paths=["tests"])
    waiting = tasks.add(repo, paths=["src/a", "tests"])
    admission, _ = _admission(tasks)

    reasons = [(await admission.pass_once()).held[waiting] for _ in range(3)]

    assert all(r.startswith(f"{', '.join(sorted([one, two]))} are changing the same files") for r in reasons)
    assert len(set(reasons)) == 1, "the same holders give the same reason, so no new hold is recorded"


PULL = "https://github.com/o/r/pull/7"


def _held(task_id: str) -> dict | None:
    with db.connect(autocommit=True) as conn:
        return holds.get(conn, task_id)


async def test_a_task_keeps_its_paths_until_its_pull_request_merges_and_a_task_in_another_goal_waits_for_it(repo):
    tasks, goals = Tasks(), Goals()
    goals.goals["g-console"] = {"status": "active", "max_usd": None, "title": "Move the console"}
    goals.goals["g-bugs"] = {"status": "active", "max_usd": None, "title": "Issues labeled bug"}
    first = tasks.add(repo, priority=1, paths=["console/src/features/goals"], goal_id="g-console")
    tasks.tasks[first]["name"] = "Goals sends"
    later = tasks.add(repo, paths=["console/src/features"], goal_id="g-bugs")
    admission, started = _admission(tasks, goals)
    await admission.pass_once()
    assert started == [first]

    # Its pull request opens. Through its review loop, then while it waits to merge, the files stay its own.
    tasks.tasks[first]["pr_url"] = PULL
    in_review = await admission.pass_once()
    tasks.tasks[first]["status"] = "ready"
    waiting = await admission.pass_once()
    tasks.tasks[first]["status"] = "review_unresolved"
    unresolved = await admission.pass_once()

    assert waiting.released == [first], "a task waiting on its pull request gives its task slot back"
    for result in (in_review, waiting, unresolved):
        assert result.started == []
        assert result.held[later] == (
            f'"Goals sends" in goal "Move the console" has a pull request open on the same files in {repo} '
            "(console/src/features). This task starts when that pull request merges or closes"
        )
    held = _held(later)
    assert held["kind"] == "repo_area" and held["detail"] == {
        "holders": [first],
        "paths": ["console/src/features"],
        "held_paths": ["console/src/features/goals"],
        "goals": {first: "g-console"},
        "pull_requests": {first: PULL},
    }

    tasks.tasks[first]["status"] = "closed"
    assert (await admission.pass_once()).started == [later], "it starts at the pass after the merge"


@pytest.mark.parametrize("end", ["closed", "canceled", "failed"])
async def test_a_task_that_ends_frees_its_paths_even_with_its_pull_request_left_open(repo, end):
    tasks = Tasks()
    done = tasks.add(repo, status="ready", paths=["src"])
    tasks.tasks[done]["pr_url"] = PULL
    later = tasks.add(repo, paths=["src/a.py"])
    admission, started = _admission(tasks)
    assert (await admission.pass_once()).held[later].startswith(done + " has a pull request open")

    tasks.tasks[done]["status"] = end
    assert (await admission.pass_once()).started == [later]


async def test_tasks_back_at_their_own_open_pull_requests_wait_only_for_a_task_writing(repo):
    tasks = Tasks()
    writer = tasks.add(repo, priority=3, paths=["src/a"])
    admission, started = _admission(tasks)
    await admission.pass_once()
    reviewed = tasks.add(repo, priority=2, paths=["src"], resume="review")
    merging = tasks.add(repo, priority=1, paths=["src/b"], resume="merge")
    for task_id in (reviewed, merging):
        tasks.tasks[task_id]["pr_url"] = PULL
    fresh = tasks.add(repo, paths=["src/b"])

    result = await admission.pass_once()

    assert started == [writer, merging], "the merge waits for nothing, and the review waits for the task writing"
    assert result.held[reviewed].startswith(writer + " is changing the same files")
    assert result.held[fresh] == (
        f"{', '.join(sorted([reviewed, merging]))} have pull requests open on the same files in {repo} (src/b). "
        "This task starts when those pull requests merge or close"
    )

    # The writer's pull request opens: the review starts, though its paths overlap two open pull requests.
    tasks.tasks[writer]["pr_url"] = PULL
    result = await admission.pass_once()
    assert result.started == [reviewed], "two open pull requests never wait for each other"
    assert fresh in result.held


async def test_a_task_behind_a_writer_and_an_open_pull_request_names_both(repo):
    tasks = Tasks()
    ready = tasks.add(repo, status="ready", paths=["docs/x"])
    tasks.tasks[ready]["pr_url"] = PULL
    writer = tasks.add(repo, priority=1, paths=["docs/y"])
    later = tasks.add(repo, paths=["docs"])
    admission, started = _admission(tasks)

    result = await admission.pass_once()

    assert started == [writer]
    assert result.held[later] == (
        f"{writer} is changing the same files in {repo} (docs), and {ready} has a pull request open on the same "
        "files. This task starts when it finishes and that pull request merges or closes"
    )
    assert _held(later)["detail"]["holders"] == sorted([writer, ready])


async def test_a_task_with_no_paths_runs_beside_an_open_pull_request(repo):
    tasks = Tasks()
    ready = tasks.add(repo, status="ready", paths=["src"])
    tasks.tasks[ready]["pr_url"] = PULL
    anywhere = tasks.add(repo)
    admission, started = _admission(tasks)
    assert (await admission.pass_once()).started == [anywhere]


async def test_a_review_loop_that_runs_for_hours_keeps_its_lock(repo):
    tasks = Tasks()
    reviewed = tasks.add(repo, paths=["src"])
    admission, _ = _admission(tasks)
    await admission.pass_once()
    tasks.tasks[reviewed]["pr_url"] = PULL
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE scheduler.repo_area_lock SET expires_at = now() + interval '1 second' WHERE task_id = %s",
            (reviewed,),
        )
    later = tasks.add(repo, paths=["src"])

    result = await admission.pass_once()

    assert later in result.held and reviewed not in result.released
    with db.connect(autocommit=True) as conn:
        left = conn.execute(
            "SELECT min(expires_at - now()) FROM scheduler.repo_area_lock WHERE task_id = %s", (reviewed,)
        ).fetchone()[0]
    assert left > LOCK_TTL - timedelta(minutes=1), "each pass renews the lock of a task still running"


def test_which_tasks_have_an_open_pull_request():
    def task(status: str, resume: str | None = None, pr_url: str | None = PULL) -> dict:
        return {"status": status, "resume": resume, "pr_url": pr_url}

    assert all(has_open_pull_request(task(s)) for s in ("ready", "review_unresolved", "running", "taken_over"))
    assert has_open_pull_request(task("queued", "merge")) and has_open_pull_request(task("queued", "review"))
    # Started over, a task writes a new change, and its run closes the old pull request first. Queued with no
    # resume, a task reopened after its merge starts a new first run.
    assert not has_open_pull_request(task("queued", "restart"))
    assert not has_open_pull_request(task("running", "restart"))
    assert not has_open_pull_request(task("queued"))
    assert not any(has_open_pull_request(task(s)) for s in ("closed", "canceled", "failed", "blocked"))
    assert not has_open_pull_request(task("ready", pr_url=None))


NEW_PULL = "https://github.com/o/r/pull/8"
OTHER_PULL = "https://github.com/o/r/pull/9"


def _started_over(repo: str, paths: list[str]) -> str:
    """A task in the task store that waited at its pull request PULL, then was started over: queued with `restart`."""
    with db.connect(autocommit=True) as conn:
        new = task_store.NewTask(
            external_ref=f"test:{uuid.uuid4().hex[:8]}",
            repo=repo,
            task_type="bug",
            priority=2,
            title="Fix the parser",
            description="Fix the parser.",
            acceptance_checks=["the tests pass"],
            paths=paths,
        )
        task_id = task_store.create(conn, "dave", new)[0]["id"]
        task_store.set_status(conn, task_id, "running", "Muxxy started the task's run")
        task_store.set_status(conn, task_id, "ready", "its review passed", pr_url=PULL)
        starts.requeue(conn, task_id, "restart", None, "dave")
    return task_id


def _from_store(tasks: Tasks, task_id: str, reason: str | None = None, **fields) -> dict:
    """Saves what the task's run says (a reason, and any fields) in the task store, and gives the scheduler the row
    the store has now."""
    with db.connect(autocommit=True) as conn:
        if reason:
            task_store.set_status(conn, task_id, "running", reason, **fields)
        row = task_store.get(conn, task_id)
    tasks.tasks[task_id] = {**row, "n": -1}
    return row


async def test_a_task_started_over_holds_its_paths_by_its_new_pull_request_once_its_run_records_it(repo):
    """Its run closes the old pull request before it writes, so until the new one opens the task holds no pull
    request: queued, it holds nothing, and running, it holds its paths as any task writing does. Once its run
    records the new pull request, the task store ends its `restart`, and that pull request holds its paths."""
    tasks = Tasks()
    over = _started_over(repo, ["src"])
    queued = _from_store(tasks, over)
    first = tasks.add(repo, priority=3, paths=["src/a.py"])
    admission, started = _admission(tasks)

    result = await admission.pass_once()

    assert queued["resume"] == "restart" and not has_open_pull_request(queued)
    assert started == [first], "its old pull request holds nothing"
    assert result.held[over].startswith(first + " is changing the same files")

    tasks.tasks[first]["status"] = "closed"
    await admission.pass_once()
    assert started == [first, over]
    _from_store(tasks, over, "Muxxy started the task's run", reason_kind="run_started")
    # The old pull request's URL again ends nothing: only a new one does.
    running = _from_store(tasks, over, "its goal is paused, so it waits to go on", pr_url=PULL)
    reviewed = tasks.add(repo, priority=1, paths=["src/b"], resume="review")
    tasks.tasks[reviewed]["pr_url"] = OTHER_PULL
    later = tasks.add(repo, paths=["src/a.py"])

    result = await admission.pass_once()

    assert running["resume"] == "restart" and not has_open_pull_request(running)
    assert result.held[reviewed].startswith('"Fix the parser" is changing the same files')
    assert result.held[later].startswith('"Fix the parser" is changing the same files')

    opened = _from_store(tasks, over, "its pull request is open, waiting for its checks", pr_url=NEW_PULL)
    result = await admission.pass_once()

    assert opened["resume"] is None and has_open_pull_request(opened)
    assert result.started == [reviewed], "two open pull requests never wait for each other"
    assert result.held[later] == (
        f'"Fix the parser" has a pull request open on the same files in {repo} (src/a.py). This task starts when '
        "that pull request merges or closes"
    )
    assert _held(later)["detail"]["pull_requests"] == {over: NEW_PULL}


async def test_a_task_that_starts_again_has_its_issue_looked_at_first_and_no_other_task_does(repo):
    tasks, goals = Tasks(), Goals()
    goals.goals["g"] = {"status": "active", "max_usd": None}
    first, merge = tasks.add(repo, goal_id="g"), tasks.add(repo, goal_id="g", resume="merge")
    document, alone = tasks.add(repo, goal_id="g"), tasks.add(repo)
    again, back, pressed = (tasks.add(repo, goal_id="g", resume=resume) for resume in (None, "review", "restart"))
    for task_id in (merge, document, alone, again, back, pressed):
        tasks.tasks[task_id]["updated_at"] = LATER
    tasks.tasks[document]["kind"] = "document_fix"
    tasks.tasks[pressed]["resume_by"] = "operator"
    admission, started = _admission(tasks, goals, max_running=20)
    await admission.pass_once()
    assert sorted(started) == sorted([first, merge, document, alone, again, back, pressed])
    looks = {(again, True, False), (back, False, False), (pressed, True, False)}
    assert set(goals.refreshed) == looks and len(goals.refreshed) == len(looks)


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            {"state": "held", "why": "somebody moved its issue to Parked. Move the issue back to Ready to start it"},
            "The task has not started: somebody moved its issue to Parked. Move the issue back to Ready to start it",
        ),
        (
            TaskApiError(502, "Muxxy could not read the task's issue from its tracker: it answered 503."),
            "Muxxy could not read the task's issue from its tracker: it answered 503. The scheduler tries again by "
            "itself",
        ),
        (
            remote.Unreachable("planner", "POST /v1/refresh/t"),
            "Muxxy could not check the task's issue. The scheduler tries again by itself",
        ),
    ],
    ids=["its issue holds it", "its tracker is down", "the planner is down"],
)
async def test_a_task_its_issue_holds_waits_and_goes_on_by_itself_with_one_look_a_minute(repo, answer, reason):
    tasks, goals = Tasks(), Goals()
    goals.goals["g"] = {"status": "active", "max_usd": None}
    held = tasks.add(repo, goal_id="g", paths=["src"], priority=1)
    tasks.tasks[held]["updated_at"] = LATER
    other = tasks.add(repo, paths=["src/a.py"])
    goals.issues[held] = answer
    admission, started = _admission(tasks, goals)
    now = [0.0]
    admission.clock = lambda: now[0]
    result = await admission.pass_once()
    assert result.held == {held: reason} and _held(held)["kind"] == "issue"
    assert started == [other], "a task that its issue holds keeps no other from its files"
    tasks.tasks[other]["status"] = "closed"
    del goals.issues[held]
    now[0] = 59.0
    assert (await admission.pass_once()).held == {held: reason}
    assert len(goals.refreshed) == 1
    now[0] = 60.0
    assert (await admission.pass_once()).started == [held]


async def test_a_slow_look_at_an_issue_holds_up_no_other_task_and_the_next_pass_begins_with_those_it_missed(
    repo, monkeypatch
):
    monkeypatch.setattr(admission_module, "LOOKS_SECONDS", 0.3)
    tasks, goals, answers = Tasks(), Goals(), threading.Event()
    goals.goals["g"] = {"status": "active", "max_usd": None}

    def slow(priority: int) -> str:
        task_id = again(priority)
        slows.add(task_id)
        return task_id

    def again(priority: int) -> str:
        task_id = tasks.add(repo, goal_id="g", priority=priority)
        tasks.tasks[task_id]["updated_at"] = LATER
        return task_id

    def refresh(task_id: str, anew: bool, person: bool) -> dict:
        if task_id in slows:
            answers.wait()
        return Goals.refresh(goals, task_id, anew, person)

    goals.refresh, slows = refresh, set()
    first, missed, new = slow(9), again(8), tasks.add(repo)
    admission, started = _admission(tasks, goals)
    try:
        held = (await admission.pass_once()).held
        assert started == [new], "a pass ends its looks in time, and the tasks that need none start"
        assert held == {
            first: "Muxxy could not check the task's issue in time. The scheduler tries again by itself",
            missed: "The scheduler has not checked the task's issue yet. It looks at this task first next time",
        }
        second = slow(9)
        held = (await admission.pass_once()).held
        assert started == [new, missed], "the one that was missed is looked at before a new one takes the time"
        assert held[second].startswith("The scheduler has not checked") and held[first].startswith("Muxxy could not")
    finally:
        answers.set()
    monkeypatch.setattr(admission_module, "LOOKS_SECONDS", 10.0)
    assert (await admission.pass_once()).started == [second]


async def test_a_task_that_an_open_issue_blocks_now_does_not_start_and_has_no_hold(repo):
    tasks, goals = Tasks(), Goals()
    goals.goals["g"] = {"status": "active", "max_usd": None}
    blocked = tasks.add(repo, goal_id="g")
    tasks.tasks[blocked]["updated_at"] = LATER
    goals.issues[blocked] = {"state": "blocked", "waits": ["github:o/r#1"]}
    admission, started = _admission(tasks, goals)
    result = await admission.pass_once()
    assert (started, result.held) == ([], {})


async def test_a_task_waits_for_the_files_its_issue_names_now(repo):
    tasks, goals = Tasks(), Goals()
    goals.goals["g"] = {"status": "active", "max_usd": None}
    running = tasks.add(repo, priority=1, paths=["src"])
    again = tasks.add(repo, goal_id="g", paths=["docs"])
    tasks.tasks[again]["updated_at"] = LATER
    goals.issues[again] = {"written": True}

    def edited(task_id, anew, person):
        tasks.tasks[task_id] = {**tasks.tasks[task_id], "paths": ["src/a.py"]}
        return Goals.refresh(goals, task_id, anew, person)

    goals.refresh = edited
    admission, started = _admission(tasks, goals)
    result = await admission.pass_once()
    assert started == [running] and "is changing the same files" in result.held[again]


async def test_the_files_an_issue_names_now_hold_the_tasks_after_it_in_the_same_pass(repo):
    tasks, goals = Tasks(), Goals()
    goals.goals["g"] = {"status": "active", "max_usd": None}
    back = tasks.add(repo, goal_id="g", priority=1, paths=["docs"], resume="review")
    tasks.tasks[back].update(updated_at=LATER, pr_url=PULL)
    after = tasks.add(repo, paths=["src/a.py"])

    def edited(task_id, anew, person):
        tasks.tasks[task_id] = {**tasks.tasks[task_id], "paths": ["src"]}
        return {"state": "go", "why": "", "waits": [], "written": True}

    goals.refresh = edited
    admission, started = _admission(tasks, goals)
    result = await admission.pass_once()
    assert started == [back] and "has a pull request open on the same files" in result.held[after]


async def test_a_planner_from_before_the_look_lets_a_task_start(repo):
    tasks, goals = Tasks(), Goals()
    goals.goals["g"] = {"status": "active", "max_usd": None}
    again = tasks.add(repo, goal_id="g")
    tasks.tasks[again]["updated_at"] = LATER
    goals.issues[again] = TaskApiError(404, "Not Found")
    admission, started = _admission(tasks, goals)
    await admission.pass_once()
    assert started == [again]


async def test_a_task_back_only_to_merge_waits_on_no_area(repo):
    tasks = Tasks()
    running = tasks.add(repo, priority=2, paths=["console/src"])
    admission, started = _admission(tasks)
    await admission.pass_once()
    merging = tasks.add(repo, priority=1, paths=["console/src/features"], resume="merge")
    tasks.tasks[merging]["pr_url"] = PULL
    later = tasks.add(repo, paths=["console/src/features/goals"])

    result = await admission.pass_once()

    assert started == [running, merging], "the merge does not wait for the task running in its area"
    assert result.held[later].startswith(running + " is changing the same files"), (
        "the task that writes code keeps its files"
    )
    assert merging in result.held[later], "and the pull request it merges keeps its own"
    assert areas_for({"paths": ["src"], "resume": "merge"}) == [] and areas_for(
        {"paths": ["src"], "resume": "review"}
    ) == ["src"]


async def test_tasks_on_separate_areas_run_together(repo):
    tasks = Tasks()
    a, b = tasks.add(repo, paths=["src/x.py"]), tasks.add(repo, paths=["docs/y.md"])
    admission, started = _admission(tasks)
    assert sorted((await admission.pass_once()).started) == sorted([a, b])


async def test_tasks_with_no_paths_run_side_by_side_and_each_take_a_slot(repo):
    tasks = Tasks()
    ids = [tasks.add(repo) for _ in range(3)]
    admission, started = _admission(tasks, max_running=2)
    assert (await admission.pass_once()).started == ids[:2]
    assert "changing the same files" not in str((await admission.pass_once()).held)
    assert started == ids[:2]


async def test_a_goal_runs_no_more_of_its_tasks_than_its_own_limit(repo):
    tasks, goals = Tasks(), Goals()
    goals.goals["g-two"] = {"status": "active", "max_usd": None, "max_parallel": 2}
    goals.goals["g-any"] = {"status": "active", "max_usd": None, "max_parallel": None}
    mine = [tasks.add(repo, goal_id="g-two") for _ in range(3)]
    other = tasks.add(repo, goal_id="g-any")
    admission, started = _admission(tasks, goals, max_running=10)

    result = await admission.pass_once()
    assert sorted(result.started) == sorted([*mine[:2], other])
    assert (
        result.held[mine[2]]
        == "goal g-two has 2 tasks running, the most it runs at once. This one starts when one ends"
    )

    tasks.tasks[mine[0]]["status"] = "ready"
    assert (await admission.pass_once()).started == [mine[2]]


async def test_concurrency_limit(repo):
    tasks = Tasks()
    ids = [tasks.add(f"{repo}-{n}") for n in range(3)]
    admission, started = _admission(tasks, max_running=2)
    assert (await admission.pass_once()).started == ids[:2]


async def test_the_limit_is_read_each_pass_so_a_saved_change_applies_at_the_next(repo):
    tasks = Tasks()
    for area in ("a", "b", "c"):
        tasks.add(repo, paths=[f"{area}/x.py"])
    limit = {"value": 1}
    admission, started = _admission(tasks, max_running=lambda: limit["value"])
    await admission.pass_once()
    assert len(started) == 1
    limit["value"] = 3
    await admission.pass_once()
    assert len(started) == 3


async def test_a_paused_or_spent_goal_holds_its_tasks(repo):
    tasks, goals = Tasks(), Goals()
    goals.goals["g-paused"] = {"status": "paused", "max_usd": None}
    goals.goals["g-spent"] = {"status": "active", "max_usd": "1.00"}
    done = tasks.add(f"{repo}-done", status="ready", goal_id="g-spent")
    paused = tasks.add(f"{repo}-a", goal_id="g-paused")
    spent = tasks.add(f"{repo}-b", goal_id="g-spent")
    admission, started = _admission(tasks, goals, Events(spent={done: [Decimal("0.60"), Decimal("0.45")]}))
    result = await admission.pass_once()
    assert result.started == []
    assert "paused" in result.held[paused]
    assert "spent $1.05" in result.held[spent]


async def test_a_goal_whose_budget_is_all_granted_to_runs_under_way_admits_no_more_until_one_ends(repo):
    """Spend is counted when a run ends: what the goal has granted to runs under way is not there to grant
    again, so a new task would start only to wait."""
    from meta_harness.run_service import goal_grants

    tasks, goals = Tasks(), Goals()
    goal_id = f"g-{repo}"
    goals.goals[goal_id] = {"status": "active", "max_usd": "10.00", "budget_mode": "block", "budget_block_at": "10.00"}
    busy = tasks.add(f"{repo}-busy", status="running", goal_id=goal_id)
    waiting = tasks.add(f"{repo}-waiting", goal_id=goal_id)
    admission, started = _admission(tasks, goals, Events(spent={busy: [Decimal("4.00")]}))
    with db.connect(autocommit=True) as conn:
        goal_grants.reserve(conn, busy, goal_id, Decimal("6.00"))
    try:
        held = await admission.pass_once()
        assert held.started == []
        assert "spent $4.00 of its $10.00 budget and has set aside $6.00 for the runs under way" in held.held[waiting]
        assert "starts when one of those runs ends" in held.held[waiting], "the reason says what ends the wait"

        # The run is recorded having spent less than its grant: the rest is there for the next task.
        goal_grants.release(busy)
        assert (await admission.pass_once()).started == [waiting]
    finally:
        goal_grants.release(busy)


async def test_a_block_goal_is_held_at_its_blocking_line_and_a_warn_goal_never(repo):
    tasks, goals = Tasks(), Goals()
    # $1.05 spent of $1: over the budget, short of the line the planner worked out.
    goals.goals["g-over"] = {"status": "active", "max_usd": "1.00", "budget_mode": "block", "budget_block_at": "1.10"}
    goals.goals["g-line"] = {"status": "active", "max_usd": "1.00", "budget_mode": "block", "budget_block_at": "1.05"}
    goals.goals["g-warn"] = {"status": "active", "max_usd": "1.00", "budget_mode": "warn", "budget_block_at": None}
    # Its own mode blocks, but the budget policy only tracks spend: the planner serves it no blocking line.
    goals.goals["g-track"] = {"status": "active", "max_usd": "1.00", "budget_mode": "block", "budget_block_at": None}
    spent = {}
    waiting = {}
    for goal_id in goals.goals:
        done = tasks.add(f"{repo}-{goal_id}-done", status="ready", goal_id=goal_id)
        spent[done] = [Decimal("1.05")]
        waiting[goal_id] = tasks.add(f"{repo}-{goal_id}", goal_id=goal_id)
    admission, started = _admission(tasks, goals, Events(spent=spent))

    result = await admission.pass_once()

    assert set(result.started) == {waiting["g-over"], waiting["g-warn"], waiting["g-track"]}
    assert "spent $1.05 of its $1.00 budget, and stops at $1.05" in result.held[waiting["g-line"]]


async def test_a_deploys_smoke_task_starts_though_the_running_limit_is_reached(repo):
    tasks = Tasks()
    running = [tasks.add(f"{repo}-{n}", status="queued") for n in range(2)]
    admission, started = _admission(tasks, max_running=2)
    await admission.pass_once()
    assert sorted(started) == sorted(running)

    waiting = tasks.add(f"{repo}-waiting")
    smoke = tasks.add(f"{repo}-smoke")
    tasks.tasks[smoke]["task_type"] = "smoke"
    result = await admission.pass_once()

    assert smoke in started and waiting not in started
    assert smoke in result.started


async def test_a_goal_in_planning_runs_its_planning_task_and_nothing_else(repo):
    tasks, goals = Tasks(), Goals()
    goals.goals["g-plan"] = {"status": "planning", "max_usd": None}
    plan = tasks.add(f"{repo}-plan", goal_id="g-plan")
    tasks.tasks[plan]["task_type"] = "plan"
    other = tasks.add(f"{repo}-other", goal_id="g-plan")
    admission, started = _admission(tasks, goals)

    result = await admission.pass_once()

    assert started == [plan]
    assert result.held[other] == "goal g-plan is planning"


async def test_a_goal_in_planning_that_spent_to_its_blocking_line_starts_no_planning_task(repo):
    """Plan again makes a planning task whatever the goal has spent (a person's ask checks no budget in the planner).
    This hold is what keeps that task from running once the goal's budget is spent. Where budgets only track spend,
    the planner serves no blocking line and the task starts."""
    tasks, goals = Tasks(), Goals()
    goals.goals["g-spent"] = {
        "status": "planning",
        "max_usd": "1.00",
        "budget_mode": "block",
        "budget_block_at": "1.05",
    }
    goals.goals["g-track"] = {"status": "planning", "max_usd": "1.00", "budget_mode": "block", "budget_block_at": None}
    spent, plans = {}, {}
    for goal_id in goals.goals:
        done = tasks.add(f"{repo}-{goal_id}-done", status="ready", goal_id=goal_id)
        spent[done] = [Decimal("1.05")]
        plans[goal_id] = tasks.add(f"{repo}-{goal_id}-plan", goal_id=goal_id)
        tasks.tasks[plans[goal_id]]["task_type"] = "plan"
    admission, started = _admission(tasks, goals, Events(spent=spent))

    result = await admission.pass_once()

    assert started == [plans["g-track"]]
    assert "spent $1.05 of its $1.00 budget, and stops at $1.05" in result.held[plans["g-spent"]]


async def test_a_goal_reviewing_its_document_runs_only_its_review_and_fix_by_their_kind(repo):
    """In reviewing, the tasks whose kind is the document's review or its fix start (tasks/kinds.py), and no other
    task of the goal: not a plan's review, not an ordinary task, whatever its ref says."""
    tasks, goals = Tasks(), Goals()
    goals.goals["g-review"] = {"status": "reviewing", "max_usd": None, "document_fix": None}
    made = {kind: tasks.add(f"{repo}-{kind or 'ordinary'}", goal_id="g-review") for kind in ("", *kinds.KINDS)}
    for kind, task in made.items():
        tasks.tasks[task].update(kind=kind, task_type="docs" if kind == kinds.DOCUMENT_FIX else "plan")
        # A ref is never what says a task is a review.
        tasks.tasks[task]["external_ref"] = f"document-review:g-review:{kind or 'ordinary'}"
    admission, started = _admission(tasks, goals, max_running=10)

    result = await admission.pass_once()

    assert sorted(started) == sorted([made[kinds.DOCUMENT_REVIEW], made[kinds.DOCUMENT_FIX]])
    assert result.held[made[""]] == result.held[made[kinds.PLAN_REVIEW]] == "goal g-review is reviewing"


async def test_a_watching_goals_queued_task_is_admitted_while_its_intakes_plan_waits(repo):
    """An intake (planner/intake.py) plans a watching goal's new issues while the goal stays active."""
    tasks, goals = Tasks(), Goals()
    goals.goals["g-intake"] = {"status": "active", "intake_at": "2026-01-01T00:00:00+00:00", "max_usd": None}
    plan = tasks.add(f"{repo}-plan", goal_id="g-intake")
    tasks.tasks[plan]["task_type"] = "plan"
    queued = tasks.add(f"{repo}-fix", goal_id="g-intake")
    admission, started = _admission(tasks, goals)

    result = await admission.pass_once()

    assert sorted(started) == sorted([plan, queued]) and result.held == {}


async def test_the_kill_switch_admits_nothing_and_stops_running_tasks(repo):
    from meta_harness.scheduler.admission import set_kill_switch

    tasks = Tasks()
    running, queued = tasks.add(repo, status="running"), tasks.add(f"{repo}-2")
    canceled = []

    async def cancel(task_id):
        canceled.append(task_id)

    admission, started = _admission(tasks)
    admission.cancel = cancel
    set_kill_switch(True, "test", "stop everything")
    try:
        result = await admission.pass_once()
    finally:
        set_kill_switch(False, "test", "lifted")
    assert started == []
    assert canceled == [running]
    assert queued not in result.started


async def test_the_kill_switch_records_the_tasks_it_stops_and_a_failed_record_does_not_hold_up_the_stop(repo):
    from meta_harness.scheduler.admission import set_kill_switch

    tasks = Tasks()
    running, asked = tasks.add(repo, status="running"), tasks.add(f"{repo}-2", status="running")
    tasks.tasks[running]["retries"] = 2
    tasks.tasks[asked]["cancel_requested"] = True
    happened, down = [], True

    def stopped_by_switch(task_id, retries):
        if down:
            raise RuntimeError("the task service is down")
        happened.append(("marked", task_id, retries))

    async def cancel(task_id):
        happened.append(("canceled", task_id))

    tasks.stopped_by_switch = stopped_by_switch
    admission, _ = _admission(tasks)
    admission.cancel = cancel
    set_kill_switch(True, "test", "stop everything")
    try:
        await admission.pass_once()
    finally:
        set_kill_switch(False, "test", "lifted")
    assert sorted(happened) == sorted([("canceled", running), ("canceled", asked)])

    # The switch is lifted and the task has ended: what stopped it is still recorded, once, for the try it stopped.
    down = False
    tasks.tasks[running]["status"] = tasks.tasks[asked]["status"] = "canceled"
    tasks.tasks[asked]["cancel_requested"] = False
    await admission.pass_once()
    await admission.pass_once()
    assert happened[2:] == [("marked", running, 2)]


async def test_a_long_queue_hides_no_running_task_from_the_kill_switch(repo):
    from meta_harness.scheduler.admission import set_kill_switch

    tasks = Tasks()
    for n in range(1001):
        tasks.add(f"{repo}-{n}", priority=5)
    running = tasks.add(repo, status="running")
    canceled = []

    async def cancel(task_id):
        canceled.append(task_id)

    admission, _ = _admission(tasks)
    admission.cancel = cancel
    set_kill_switch(True, "test", "stop everything")
    try:
        await admission.pass_once()
    finally:
        set_kill_switch(False, "test", "lifted")
    assert canceled == [running]


async def test_a_task_behind_two_hundred_that_cannot_start_is_started(repo):
    tasks, goals = Tasks(), Goals()
    goals.goals["g-paused"] = {"id": "g-paused", "status": "paused", "max_usd": None}
    for n in range(200):
        tasks.add(f"{repo}-{n}", priority=5, goal_id="g-paused")
    last = tasks.add(repo)
    admission, started = _admission(tasks, goals)
    await admission.pass_once()
    assert started == [last]


def test_a_goals_spend_counts_every_task_it_has():
    tasks = Tasks()
    goal_id = f"g-{uuid.uuid4().hex[:8]}"
    ids = [tasks.add("test/spend", status="closed", goal_id=goal_id) for _ in range(1001)]
    admission, _ = _admission(tasks, events=Events({ids[0]: ["1.00"], ids[-1]: ["2.50"]}))
    assert admission._goal_spend(goal_id, {})[0] == Decimal("3.50")


async def test_a_cancel_request_stops_that_running_task(repo):
    tasks = Tasks()
    task_id = tasks.add(repo, status="running")
    tasks.tasks[task_id]["cancel_requested"] = True
    canceled = []

    async def cancel(task_id):
        canceled.append(task_id)

    admission, _ = _admission(tasks)
    admission.cancel = cancel
    await admission.pass_once()
    await admission.pass_once()
    assert canceled == [task_id]


async def test_a_cancel_request_stops_a_taken_over_task(repo):
    """A taken-over task's workflow still runs, and a cancel flags it as it flags a running one. The scheduler read
    only running and queued tasks, so the flag stayed and the run went on."""
    tasks = Tasks()
    task_id = tasks.add(repo, status="taken_over")
    tasks.tasks[task_id]["cancel_requested"] = True
    canceled = []

    async def cancel(task_id):
        canceled.append(task_id)

    admission, _ = _admission(tasks)
    admission.cancel = cancel
    result = await admission.pass_once()
    assert canceled == [task_id] and result.canceled == [task_id]


async def test_a_task_stopped_then_retried_is_stopped_again_when_asked(repo):
    """The workflow id is the task's id, so a retried task runs under the id that was canceled before."""
    tasks = Tasks()
    task_id = tasks.add(repo, status="running")
    tasks.tasks[task_id]["cancel_requested"] = True
    canceled = []

    async def cancel(task_id):
        canceled.append(task_id)

    admission, _ = _admission(tasks)
    admission.cancel = cancel
    await admission.pass_once()
    # The cancel took effect, and an operator retried the task: it runs again, with nothing asked of it.
    tasks.tasks[task_id].update(status="running", cancel_requested=False)
    await admission.pass_once()
    assert canceled == [task_id]

    tasks.tasks[task_id]["cancel_requested"] = True
    await admission.pass_once()
    await admission.pass_once()
    assert canceled == [task_id, task_id], "the second cancel reaches the workflow, once"


async def test_the_kill_switch_stops_a_task_that_was_stopped_and_retried_before(repo):
    from meta_harness.scheduler.admission import set_kill_switch

    tasks = Tasks()
    task_id = tasks.add(repo, status="running")
    tasks.tasks[task_id]["cancel_requested"] = True
    canceled = []

    async def cancel(task_id):
        canceled.append(task_id)

    admission, _ = _admission(tasks)
    admission.cancel = cancel
    await admission.pass_once()
    tasks.tasks[task_id].update(status="running", cancel_requested=False)
    await admission.pass_once()

    set_kill_switch(True, "test", "stop everything")
    try:
        await admission.pass_once()
    finally:
        set_kill_switch(False, "test", "lifted")
    assert canceled == [task_id, task_id]


async def test_each_operator_message_is_signaled_to_its_task_once_and_a_failed_one_waits(repo):
    tasks = Tasks()
    tasks.messages = [
        {"id": 1, "task_id": "t-a", "body": "Use the helper.", "deliver": "next_turn"},
        {"id": 2, "task_id": "t-b", "body": "", "deliver": "stop"},
    ]
    tasks.delivered = []
    tasks.pending_messages = lambda: [m for m in tasks.messages if m["id"] not in tasks.delivered]
    tasks.mark_delivered = tasks.delivered.append
    signaled = []

    async def signal(task_id, message):
        if task_id == "t-b" and not signaled:
            signaled.append(("failed", task_id))
            raise RuntimeError("no workflow yet")
        signaled.append((task_id, message))

    admission = Admission(tasks, None, Events(), lambda task_id: None, 5, signal=signal)
    await admission.pass_once()
    await admission.pass_once()

    assert tasks.delivered == [1, 2]
    assert (
        signaled[1] == ("t-a", {"message_id": 1, "text": "Use the helper.", "when": "next_turn"})
        or ("t-a", {"message_id": 1, "text": "Use the helper.", "when": "next_turn"}) in signaled
    )
    assert ("t-b", {"message_id": 2, "text": "", "when": "stop"}) in signaled


async def test_a_drain_admits_nothing_and_stops_nothing(repo):
    from meta_harness.scheduler.admission import kill_switch, set_draining

    tasks = Tasks()
    tasks.add(repo, status="running")
    queued = tasks.add(f"{repo}-2")
    canceled = []

    async def cancel(task_id):
        canceled.append(task_id)

    admission, started = _admission(tasks)
    admission.cancel = cancel
    set_draining(True, "deploy", "a deploy replaces the VM")
    try:
        assert kill_switch()["draining"] is True and kill_switch()["engaged"] is False
        result = await admission.pass_once()
    finally:
        set_draining(False, "deploy", "the VM booted")
    assert started == [] and canceled == [] and queued not in result.started
    assert (await admission.pass_once()).started == [queued]
    assert kill_switch()["running"] == 1, "the admitted task holds its area, so one task runs"


def test_the_kill_switch_api_takes_a_mode(repo):
    from fastapi.testclient import TestClient

    from meta_harness.scheduler.admission import set_draining, set_kill_switch
    from meta_harness.scheduler.service import create_app

    events = Events()
    admission, _ = _admission(Tasks(), events=events)
    app = create_app(admission, interval=0, operator_keys={"op-key": "op@example.com"}, service_keys={})
    headers = {"Authorization": "Bearer op-key"}
    try:
        with TestClient(app) as client:
            drained = client.post("/v1/kill-switch", json={"mode": "drain", "reason": "deploy"}, headers=headers).json()
            assert drained["draining"] is True and drained["engaged"] is False
            off = client.post("/v1/kill-switch", json={"mode": "off"}, headers=headers).json()
            assert off["draining"] is False and off["engaged"] is False
            assert client.post("/v1/kill-switch", json={}, headers=headers).status_code == 422
            # The edge names the role of who it acts for: a regular console user is refused here too.
            user = {**headers, "X-MH-Role": "user"}
            refused = client.post("/v1/kill-switch", json={"mode": "stop"}, headers=user)
            assert refused.status_code == 403 and refused.json()["detail"] == (
                "You can read this, but not change it. Only a sysadmin can change it. Ask a sysadmin."
            )
            assert client.get("/v1/kill-switch", headers=user).json()["engaged"] is False
    finally:
        set_draining(False, "test", "reset")
        set_kill_switch(False, "test", "reset")
    modes = [p["mode"] for t, p, _ in events.emitted if t == "kill_switch_changed"]
    assert modes == ["drain", "off"]


def test_a_deploys_smoke_task_is_not_something_running_to_stop(repo):
    """Stop everything showed in the header after every deploy with nothing to stop: the deploy's smoke task held
    a lock, and was counted as a running task."""
    from meta_harness import local_repos
    from meta_harness.scheduler.admission import kill_switch

    with db.connect(autocommit=True) as conn:
        before = kill_switch()["running"]
        conn.execute(
            "INSERT INTO scheduler.repo_area_lock (task_id, repo, area, expires_at) "
            "VALUES (%s, %s, '', now() + interval '5 minutes')",
            (f"t-smoke-{repo}", str(local_repos.smoke_repo())),
        )
        assert kill_switch()["running"] == before, "a smoke task alone leaves nothing to stop"
        conn.execute(
            "INSERT INTO scheduler.repo_area_lock (task_id, repo, area, expires_at) "
            "VALUES (%s, %s, '', now() + interval '5 minutes')",
            (f"t-work-{repo}", repo),
        )
        assert kill_switch()["running"] == before + 1
        conn.execute(
            "DELETE FROM scheduler.repo_area_lock WHERE task_id IN (%s, %s)", (f"t-smoke-{repo}", f"t-work-{repo}")
        )


def test_users_take_turns_so_one_with_many_tasks_does_not_delay_one_with_few():
    from meta_harness.scheduler.admission import fair_order
    from meta_harness.scheduler.slots import WaitingRun

    queued = [{"id": f"a{n}"} for n in range(4)] + [{"id": "b0"}, {"id": "smoke"}, {"id": "c0"}]
    owner_of = {**{f"a{n}": "ana" for n in range(4)}, "b0": "bo", "c0": "cy"}

    def order(held: dict[str, int], waiting: tuple[WaitingRun, ...] = (), given: bool = True) -> list[str]:
        """Who is offered a slot in turn, when each offer is taken (given) or none is."""
        found = []
        for turn in fair_order(list(waiting), queued, owner_of, held):
            task_id = turn.task_id if isinstance(turn, WaitingRun) else turn["id"]
            found.append(turn.run_id if isinstance(turn, WaitingRun) else task_id)
            if given and (who := owner_of.get(task_id)):
                held[who] = held.get(who, 0) + 1
        return found

    assert order({}) == ["smoke", "a0", "b0", "c0", "a1", "a2", "a3"], (
        "the deployment's own task first, then one for each user in turn, a user's own tasks in queue order"
    )
    # A user who holds slots already waits for the others to catch up.
    assert order({"ana": 2})[:4] == ["smoke", "b0", "c0", "a0"]
    # A task held for something else takes no slot, so its user's next task is offered the same one.
    assert order({}, given=False)[:4] == ["smoke", "a0", "a1", "a2"]
    # A user's waiting runs come before their queued tasks, and after the users who hold fewer slots.
    ana_waits = (WaitingRun("a9:run-2", "a9"), WaitingRun("a8:run-1", "a8"))
    owner_of |= {"a8": "ana", "a9": "ana"}
    assert order({"ana": 1}, ana_waits)[:6] == ["smoke", "b0", "c0", "a9:run-2", "a8:run-1", "a0"]


async def test_with_one_slot_left_it_goes_to_the_user_with_nothing_running(repo):
    tasks, goals = Tasks(), Goals()
    goals.goals["g-ana"] = {"status": "active", "max_usd": None, "max_parallel": None, "owner": "ana@example.com"}
    goals.goals["g-bo"] = {"status": "active", "max_usd": None, "max_parallel": None, "owner": "bo@example.com"}
    anas = [tasks.add(f"{repo}-a{n}", goal_id="g-ana") for n in range(3)]
    bos = tasks.add(f"{repo}-b", goal_id="g-bo")
    admission, started = _admission(tasks, goals, max_running=2)

    first = await admission.pass_once()

    assert first.started == [anas[0], bos], "one each, though Ana queued three first"
    assert first.held[anas[1]] == "Both task sandboxes are in use. This task starts when one is free."


# --- a system outside Muxxy that a run needs is down (meta_harness/outside.py) ---


async def test_no_run_is_started_into_a_down_system_and_each_task_is_told_in_the_one_sentence(repo):
    from meta_harness import outside
    from meta_harness.scheduler import holds

    assert "outside" in holds.KINDS
    tasks, events = Tasks(), Events()
    first, second = tasks.add(repo, paths=["a"]), tasks.add(repo, paths=["b"])
    admission, started = _admission(tasks, events=events)
    state = {"down": ["model_provider"]}

    async def health() -> outside.Health:
        return outside.Health({s: outside.State(s, down=True, since=0.0) for s in state["down"]})

    admission.health = health
    for _ in range(2):
        result = await admission.pass_once()
        assert result.started == [] and started == [], "nothing is spent on a run that would fail"
        assert result.held == {first: outside.says("model_provider"), second: outside.says("model_provider")}
    with db.connect(autocommit=True) as conn:
        held = holds.for_tasks(conn, [first, second])
    assert {h["kind"] for h in held.values()} == {"outside"}
    assert {h["detail"]["system"] for h in held.values()} == {"model_provider"}
    said_once = [p for t, p, f in events.emitted if t == "task_held"]
    assert len(said_once) == 2 and {p["kind"] for p in said_once} == {"outside"}

    # GitHub Actions being down holds no start: a run needs it only at its end, and waits there.
    state["down"] = ["github_actions", "tracker_jira"]
    assert sorted((await admission.pass_once()).started) == sorted([first, second])


async def test_a_run_that_cannot_start_because_temporal_is_down_waits_on_it_and_is_counted_against_it(repo):
    from meta_harness import outside

    tasks = Tasks()
    task = tasks.add(repo)

    class RPCError(Exception):
        pass

    async def start(task_id):
        raise RPCError("deadline exceeded")

    admission = Admission(tasks, None, Events(), start, 5)
    for _ in range(outside.GIVE_UPS):
        result = await admission.pass_once()
        assert result.started == []
    assert result.held[task] == outside.says("temporal")
    assert [d.system.id for d in await outside.down()] == ["temporal"]

    async def refused(task_id):
        raise ValueError("the task names no harness profile")

    outside.forget()
    admission.start = refused
    assert "did not start" in (await admission.pass_once()).held[task], "a start that fails on its own is said as that"


# --- a sysadmin goal's tasks run in the same slots as every other (docs/technical-design.md, Capacity) ---


def _goals():
    """A user's goal and a sysadmin goal, such as the Self-healing system goal, both active with no budget line."""
    goals = Goals()
    goals.goals["g-user"] = {"status": "active", "max_usd": None, "max_parallel": None, "owner": "ana@example.com"}
    goals.goals["g-sys"] = {
        "status": "active",
        "max_usd": None,
        "max_parallel": None,
        "owner": "system",
        "audience": "sysadmin",
    }
    return goals


async def test_a_sysadmin_goals_task_takes_a_free_slot_and_waits_on_max_parallel_as_any_task_does(repo):
    tasks, goals = Tasks(), _goals()
    users = [tasks.add(f"{repo}-u{n}", goal_id="g-user") for n in range(2)]
    admission, started = _admission(tasks, goals, max_running=2)
    await admission.pass_once()
    assert started == users

    system = tasks.add(f"{repo}-s", goal_id="g-sys")
    result = await admission.pass_once()

    assert result.started == []
    held = await asyncio.to_thread(_hold, system)
    assert held["kind"] == "system_parallel" and held["detail"] == {"sandboxes": 2}
    assert result.held[system] == held["said"]["text"], "the pass writes the sentence a person reads"

    tasks.tasks[users[0]]["status"] = "ready"
    assert (await admission.pass_once()).started == [system]


async def test_a_sysadmin_goals_tasks_may_fill_every_slot(repo):
    tasks, goals = Tasks(), _goals()
    systems = [tasks.add(f"{repo}-s{n}", goal_id="g-sys") for n in range(3)]
    admission, started = _admission(tasks, goals, max_running=3)
    await admission.pass_once()
    assert started == systems, "no slot is kept for users or for System health"


async def test_a_task_whose_goal_cannot_be_read_waits_and_starts_once_it_can_be(repo):
    tasks, goals = Tasks(), _goals()
    goals.goals["g-gone"] = {"status": "active", "max_usd": None, "max_parallel": None, "owner": "bo@example.com"}
    unknown = tasks.add(f"{repo}-gone", goal_id="g-gone")
    goals.unreadable.add("g-gone")
    admission, started = _admission(tasks, goals, max_running=1)

    result = await admission.pass_once()
    assert started == [] and "could not read goal g-gone" in result.held[unknown]
    assert (await asyncio.to_thread(_hold, unknown))["kind"] == "goal_unread"

    goals.unreadable.clear()
    assert (await admission.pass_once()).started == [unknown]


async def test_smoke_starts_when_every_slot_is_full(repo):
    tasks, goals = Tasks(), _goals()
    running = [tasks.add(f"{repo}-u", goal_id="g-user"), tasks.add(f"{repo}-s", goal_id="g-sys")]
    admission, started = _admission(tasks, goals, max_running=2)
    await admission.pass_once()
    assert sorted(started) == sorted(running)

    smoke = tasks.add(f"{repo}-smoke")
    tasks.tasks[smoke]["task_type"] = "smoke"
    assert (await admission.pass_once()).started == [smoke]


def _hold(task_id):
    with db.connect(autocommit=True) as conn:
        return holds.get(conn, task_id)


async def test_a_sysadmin_goals_own_parallel_limit_holds(repo):
    tasks, goals = Tasks(), _goals()
    goals.goals["g-sys"]["max_parallel"] = 1
    systems = [tasks.add(f"{repo}-g{n}", goal_id="g-sys") for n in range(2)]
    admission, started = _admission(tasks, goals, max_running=3)
    await admission.pass_once()
    assert started == systems[:1], "the goal's own limit still holds"


@pytest.mark.overlapping
def test_a_scheduler_beside_the_one_that_leads_admits_nothing_until_that_one_stops(repo, monkeypatch):
    """A deploy starts the scheduler's next copy beside the old one: two copies admitting at once could start one
    task twice, so only the copy that leads admits (passes.lead)."""
    import asyncio

    from fastapi.testclient import TestClient

    from meta_harness import db, passes, work
    from meta_harness.scheduler.service import create_app

    monkeypatch.setattr(passes, "LEAD_ASK_SECONDS", 0.02)
    admission, _ = _admission(Tasks(), events=Events())
    turns: list[str] = []

    async def counted() -> object:
        turns.append("admit")
        return type("Result", (), {"started": [], "canceled": []})()

    admission.pass_once = counted
    old = db.session(work.Work.for_deployment("the scheduler a deploy replaces"), autocommit=True)
    assert passes.take_lead(old, "scheduler")
    app = create_app(admission, interval=0.01, operator_keys={"op-key": "op@example.com"}, service_keys={}, lead=True)
    try:
        with TestClient(app) as client:
            assert client.get("/health").json()["leads"] is False
            client.portal.call(asyncio.sleep, 0.2)
            assert turns == [], "it admits nothing while the old copy leads"
            old.close()
            client.portal.call(asyncio.wait_for, passes.leading(), 2)
            client.portal.call(asyncio.sleep, 0.1)
            assert turns and client.get("/health").json()["leads"] is True
    finally:
        if not old.closed:
            old.close()
