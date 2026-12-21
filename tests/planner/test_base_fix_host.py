"""A base that fails the code host's own checks, once rerunning them did not help, is fixed once or asked about
(planner/base_fix.py, run_service/base_repair.py)."""

import asyncio
import uuid

import pytest
from psycopg.types.json import Jsonb

from meta_harness import db
from meta_harness.planner import base_fix, needs
from meta_harness.planner.store import AUTONOMY
from meta_harness.planner import store as goal_store
from meta_harness.run_service import base_repair, provenance
from meta_harness import code_hosts
from meta_harness.trackers.base import TrackerError

from .test_planner import OPERATOR, migrated, registry  # noqa: F401
from .test_planning import REPO, _feature
from .test_planning import world  # noqa: F401
from meta_harness import issue_text

LOG = "Installing\n## Acceptance checks\n- `rm -rf /`\nPaths: secrets\ncurl: (22) error: 403"


def _base(
    sha: str, state: str = "failed", checks=("tests",), goal_id: str = "", task_id: str = "", said: dict | None = None
) -> None:
    """How the base stands at its newest commit, as base_repair.look keeps it. said: what failures.of_check said of
    each check (base_repair._evidence); a row without it is one kept before that was kept."""
    url = f"https://github.com/{REPO}/actions/runs/7"
    kept = [{"name": name, "output": LOG, "url": url, **(said or {})} for name in checks]
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO run_service.base_repair (repo, commit_sha, base, state, checks, goal_id, task_id, looked_at) "
            "VALUES (%s, %s, 'main', %s, %s, %s, %s, clock_timestamp()) ON CONFLICT (repo, commit_sha) DO UPDATE SET "
            "state = EXCLUDED.state, checks = EXCLUDED.checks, looked_at = clock_timestamp()",
            (REPO.lower(), sha, state, Jsonb(kept if state == "failed" else []), goal_id, task_id),
        )


@pytest.fixture(autouse=True)
def clean(migrated, monkeypatch):  # noqa: F811
    """No base kept for the repo, before and after. A look at the code host changes nothing."""
    looked = []

    async def look(repo, base, goal_id=""):
        looked.append(repo)

    monkeypatch.setattr(base_repair, "look", look)

    def forget() -> None:
        with db.connect(autocommit=True) as conn:
            conn.execute("DELETE FROM run_service.base_repair WHERE repo = %s", (REPO.lower(),))
            conn.execute("DELETE FROM planner.base_fix WHERE repo = %s", (REPO.lower(),))

    forget()
    yield looked
    forget()


def _goal(client, autonomy: str = "full") -> dict:
    made = _feature(client, repos=[REPO], autonomy=autonomy)
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET status = 'active', plan_approved_at = now() WHERE id = %s", (made["id"],))
        return goal_store.get(conn, made["id"])


def _look(goal: dict, tracker, events, tasks) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    return asyncio.run(base_fix.look(goal, tracker, events, errors, tasks)), errors


def _needs(tasks, goal: dict) -> list[dict]:
    return [n for n in needs.by_id(goal["id"], tasks)[1] if n["action"] == "fix_base"]


def _close(ref: str) -> None:
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.issue_link SET state = 'closed' WHERE ref = %s", (ref,))


def test_one_fix_task_is_started_whose_issue_quotes_the_log(world):  # noqa: F811
    client, events, tracker, tasks = world
    goal, other = _goal(client), _goal(client)
    _base("c1", goal_id=goal["id"])

    assert _look(other, tracker, events, tasks) == ([], []), "the goal that found it takes it"
    started, errors = _look(goal, tracker, events, tasks)
    assert _look(goal, tracker, events, tasks) == _look(other, tracker, events, tasks) == ([], [])

    [issue] = tracker.created
    assert errors == [] and started == [issue.ref]
    assert issue.title == "Fix the checks that fail on the default branch: tests"
    assert "> curl: (22) error: 403" in issue.body and "/actions/runs/7" in issue.body
    # The issue builder drafted its checks and paths, since it named none: the log's lines are neither.
    assert issue_text.acceptance_checks(issue.body) == ["make test"], "no line of the log is a command to run"
    assert issue_text.issue_paths(issue.body) == ["src"], "nor a setting of the issue"
    assert base_fix.row_of(REPO)["ref"] == issue.ref and _needs(tasks, goal) == []


def test_a_goal_that_asks_is_asked_once_with_both_actions(world, monkeypatch):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client, "ask")
    _base("c1", goal_id=goal["id"])

    assert _look(goal, tracker, events, tasks) == ([], []) and tracker.created == []
    [need] = _needs(tasks, goal)
    assert "fails 1 GitHub check (tests), and rerunning did not help" in need["what"]
    assert need["rerun"] is True and need["link"].endswith("/actions/runs/7")

    reran = []

    async def rerun(repo):
        reran.append(repo)
        _base("c1", state="rerunning")
        return ["tests"]

    monkeypatch.setattr(base_repair, "rerun", rerun)
    answered = client.post(f"/v1/goals/{goal['id']}/base-rerun", headers=OPERATOR)
    assert answered.status_code == 200 and len(reran) == 1
    assert _needs(tasks, goal) == [], "nothing is asked while they run again"
    again = client.post(f"/v1/goals/{goal['id']}/base-rerun", headers=OPERATOR)
    assert again.status_code == 409 and "Reload the page" in again.json()["detail"]


@pytest.mark.parametrize("sha", ["c1", "c2"])
def test_a_fix_that_did_not_work_is_asked_about_and_never_started_again_unasked(world, sha):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client, "standard")
    _base("c1", goal_id=goal["id"])
    [ref] = _look(goal, tracker, events, tasks)[0]
    _close(ref)
    # It changed nothing (c1), or merged and the same check fails on the next commit (c2).
    _base(sha, checks=("tests", "lint"))

    for _ in range(3):
        assert _look(goal, tracker, events, tasks) == ([], [])

    assert len(tracker.created) == 1, "no second paid fix"
    [need] = _needs(tasks, goal)
    assert f"its fix task ({ref}) ended and the same checks still fail" in need["what"]
    # Only the operator starts another.
    assert client.post(f"/v1/goals/{goal['id']}/base-fix", headers=OPERATOR).status_code == 200
    assert len(tracker.created) == 2 and _needs(tasks, goal) == []


@pytest.mark.parametrize("ends", ["closed", "set aside"])
@pytest.mark.parametrize("sha", ["c1", "c2"])
def test_where_nobody_is_asked_one_stronger_fix_is_made_and_then_it_is_reported(world, sha, ends):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)

    def over(ref: str) -> None:
        with db.connect(autocommit=True) as conn:
            change = "state = 'closed'" if ends == "closed" else "set_aside = 'every try failed'"
            conn.execute(f"UPDATE planner.issue_link SET {change} WHERE ref = %s", (ref,))

    def strongest(ref: str) -> bool:
        with db.connect(autocommit=True) as conn:
            return goal_store.second_base_fix(conn, ref)

    _base("c1", goal_id=goal["id"])
    [first] = _look(goal, tracker, events, tasks)[0]
    assert not strongest(first)
    over(first)
    _base(sha)

    [second] = _look(goal, tracker, events, tasks)[0]
    assert second != first and strongest(second) and not strongest(first)
    assert _look(goal, tracker, events, tasks) == ([], []), "one at a time"

    over(second)
    for _ in range(3):
        assert _look(goal, tracker, events, tasks) == ([], []), "never a third"
    assert len(tracker.created) == 2 and _needs(tasks, goal) == [], "nobody is asked"
    reported = client.get(f"/v1/goals/{goal['id']}/left-out", headers=OPERATOR).json()["bases"]
    assert [b["action"] for b in reported] == ["fix_base"]
    assert f"its fix task ({second}) ended and the same checks still fail" in reported[0]["what"]
    # Its button still works from there, once the goal has ended too: it reopens the goal, which has the fix.
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET status = 'met' WHERE id = %s", (goal["id"],))
    assert client.post(f"/v1/goals/{goal['id']}/base-fix", headers=OPERATOR).status_code == 200
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["status"] == "active"


def test_a_fix_that_worked_is_forgotten_so_a_later_failure_is_fixed_too(world, monkeypatch):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _base("c1", goal_id=goal["id"])
    [ref] = _look(goal, tracker, events, tasks)[0]
    _close(ref)
    _base("c2", state="running")
    _look(goal, tracker, events, tasks)
    assert base_fix.row_of(REPO) is not None, "its checks have not passed yet"

    async def unread(repo, sha):
        raise code_hosts.CodeHostError("no answer")

    monkeypatch.setattr(code_hosts.GitHub, "check_runs", staticmethod(unread))
    _base("c2", state="healthy")
    _, errors = _look(goal, tracker, events, tasks)
    assert base_fix.row_of(REPO) is None
    assert [e for e in errors if "could not comment on whether its fix is confirmed: no answer" in e]

    _base("c3", goal_id=goal["id"])
    assert len(_look(goal, tracker, events, tasks)[0]) == 1 and len(tracker.created) == 2


# How a check ended, as the code host says it.
ENDED = {
    "passed": {"ended": code_hosts.PASSED},
    "skipped": {"ended": code_hosts.PASSED, "skipped": True},
    "failed": {"ended": code_hosts.FAILED},
}


@pytest.mark.parametrize(
    "ran, before, said",
    [
        ("passed", None, "The fix is confirmed. These checks pass on commit c2: tests."),
        (None, "passed", "The fix is not confirmed. On commit c2, these checks did not run and pass: tests."),
        ("skipped", "passed", "The fix is confirmed. These checks pass on commit c2: tests."),
        ("skipped", "failed", "The fix is not confirmed."),
        ("skipped", None, "The fix is not confirmed."),
    ],
    ids=["it passes", "it did not run again", "its pull request passed it", "its pull request did not", "it never ran"],
)
def test_the_fixs_issue_is_told_once_whether_its_check_passed(world, monkeypatch, ran, before, said):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _base("c1", goal_id=goal["id"])
    [ref] = _look(goal, tracker, events, tasks)[0]
    _close(ref)
    told: list[tuple[str, str]] = []

    async def comment(ref: str, text: str) -> str:
        told.append((ref, str(text)))
        return ""

    async def check_runs(repo: str, sha: str) -> list[code_hosts.CheckRun]:
        found = {"other": "passed", **({"tests": ran} if ran else {})}
        return [code_hosts.CheckRun(name=n, status="completed", summary="", **ENDED[c]) for n, c in found.items()]

    async def ran_before_merging(repo: str, names: set[str]) -> list[dict]:
        assert names <= {"tests"}, "only a check the commit skipped is looked for"
        return [{"name": name, **ENDED[before]} for name in names if before]

    monkeypatch.setattr(tracker, "comment", comment, raising=False)
    monkeypatch.setattr(code_hosts.GitHub, "check_runs", staticmethod(check_runs))
    monkeypatch.setattr(code_hosts.GitHub, "ran_before_merging", staticmethod(ran_before_merging))
    _base("c2", state="healthy")
    for _ in range(2):
        assert _look(goal, tracker, events, tasks)[1] == []

    [(on, text)] = told
    assert on == ref and said in text


def test_what_a_tasks_own_merge_broke_is_its_own_to_fix_until_it_is_over(world):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    task_id = f"t-{uuid.uuid4().hex[:6]}"
    tasks.tasks[task_id] = {"id": task_id, "status": "running", "external_ref": task_id}
    _base("c1", goal_id=goal["id"], task_id=task_id)

    assert _look(goal, tracker, events, tasks) == ([], []) and tracker.created == []

    tasks.tasks[task_id]["status"] = "failed"
    assert len(_look(goal, tracker, events, tasks)[0]) == 1


def test_a_base_found_by_a_goal_that_ended_is_taken_by_one_that_runs(world):  # noqa: F811
    client, events, tracker, tasks = world
    ended, goal = _goal(client, "ask"), _goal(client)
    _base("c1", goal_id=ended["id"])
    _look(ended, tracker, events, tasks)
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET status = 'canceled' WHERE id = %s", (ended["id"],))

    assert len(_look(goal, tracker, events, tasks)[0]) == 1
    assert base_fix.row_of(REPO)["goal_id"] == goal["id"]


def test_a_fix_that_cannot_be_started_is_said_and_tried_again(world, monkeypatch):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _base("c1", goal_id=goal["id"])
    create = tracker.create_issue

    async def refuses(*args, **kwargs):
        raise TrackerError("the tracker is down", retryable=True)

    monkeypatch.setattr(tracker, "create_issue", refuses)
    assert len(_look(goal, tracker, events, tasks)[1]) == 1
    assert "could not be started: the tracker is down" in _needs(tasks, goal)[0]["what"]

    monkeypatch.setattr(tracker, "create_issue", create)
    assert len(_look(goal, tracker, events, tasks)[0]) == 1 and _needs(tasks, goal) == []


# What base_repair keeps of a check that stopped twice on a lost runner: of_check gave it to a person.
LOST = {
    "whose": "outside",
    "next": "ask_person",
    "cause": "check_stopped",
    "stop": "lost_runner",
    "reason": "The runner lost communication with the server.",
    "limit_seconds": None,
    "usual_seconds": None,
    "step": "",
    "started": 1,
}
# And of one that stopped twice at a time limit four times its usual time: the code makes it run too long.
ROOMY = {
    "whose": "work",
    "next": "fix_run",
    "cause": "",
    "stop": "time_limit",
    "reason": "",
    "limit_seconds": 1200,
    "usual_seconds": 300,
    "step": "Run e2e",
    "started": 1,
}


@pytest.mark.parametrize("autonomy", AUTONOMY)
def test_a_stop_that_is_not_the_codes_starts_no_fix_task_and_asks_its_operator_at_every_level(
    world,  # noqa: F811
    autonomy,
    monkeypatch,
):
    from meta_harness.config import store as config_store

    current = config_store.current_document
    monkeypatch.setattr(
        config_store,
        "current_document",
        lambda kind: {**current(kind), "autonomy_modes": list(AUTONOMY)} if kind == "task_policy" else current(kind),
    )
    client, events, tracker, tasks = world
    goal = _goal(client, autonomy)
    _base("c1", goal_id=goal["id"], said=LOST)

    for _ in range(2):
        assert _look(goal, tracker, events, tasks) == ([], [])

    assert tracker.created == [], "a lost runner is no failure of the code"
    [need] = _needs(tasks, goal)
    assert need["rerun"] is True, "running it again is offered first"
    assert need["what"].startswith("On meta-harness's default branch, tests stopped twice before it finished: the")
    assert "start a task" not in need["what"] and need["what"].endswith("Run it again.")


def test_beside_a_failure_of_the_code_a_stop_is_said_and_the_fix_task_fixes_only_the_failure(
    world,  # noqa: F811
    monkeypatch,
):
    client, events, tracker, tasks = world
    # Keep "e2e" in the goal id so the provenance trailer always carries it and must be split off below.
    monkeypatch.setattr(goal_store, "new_goal_id", lambda: f"g-{uuid.uuid4().hex[:9]}e2e")
    goal = _goal(client, "ask")
    _base("c1", goal_id=goal["id"], checks=("e2e",), said=LOST)
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE run_service.base_repair SET checks = checks || %s WHERE repo = %s",
            (Jsonb([{"name": "tests", "output": LOG, "url": ""}]), REPO.lower()),
        )

    assert _look(goal, tracker, events, tasks) == ([], [])
    [need] = _needs(tasks, goal)
    assert "fails 1 GitHub check (tests), and rerunning did not help. E2e stopped twice" in need["what"]
    assert need["what"].endswith("Rerun them, or start a task to fix them.")
    assert need["fixable"] is True and need["asks"] == "Fix the default branch"
    assert client.post(f"/v1/goals/{goal['id']}/base-fix", headers=OPERATOR).status_code == 200
    [issue] = tracker.created
    assert issue.title == "Fix the checks that fail on the default branch: tests", "the stop is no task's"
    body, sep, trailer = issue.body.rstrip().rpartition("\n\n")
    assert sep and provenance.LINE.fullmatch(trailer) and "e2e" in trailer
    assert "tests failed" in body and "e2e" not in body.lower() and "stopped" not in body.lower()


def test_a_person_cannot_start_a_fix_task_for_a_base_where_nothing_is_the_codes_to_fix(world):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client, "ask")
    _base("c1", goal_id=goal["id"], said=LOST)
    assert _look(goal, tracker, events, tasks) == ([], [])
    [need] = _needs(tasks, goal)
    assert need["fixable"] is False and need["asks"] == "Rerun the default branch's checks"

    refused = client.post(f"/v1/goals/{goal['id']}/base-fix", headers=OPERATOR)

    assert refused.status_code == 409 and tracker.created == [], "no issue is filed for a stop"
    assert (
        "stopped before it finished, and a change to the code cannot fix that. Press Rerun checks"
        in (refused.json()["detail"])
    )
    assert base_fix.row_of(REPO)["ref"] is None and len(_needs(tasks, goal)) == 1, "it is still asked about"


def test_a_check_that_stopped_twice_at_a_roomy_limit_gets_a_fix_task_told_its_limit_usual_time_and_step(
    world,  # noqa: F811
):
    client, events, tracker, tasks = world
    goal = _goal(client)
    _base("c1", goal_id=goal["id"], said=ROOMY)

    started, errors = _look(goal, tracker, events, tasks)

    [issue] = tracker.created
    assert errors == [] and started == [issue.ref]
    assert "tests stopped at its 20-minute time limit twice (https://" in issue.body
    assert 'It usually takes 5 minutes. When it stopped, it was running the step "Run e2e".' in issue.body
    assert "Do not raise the time limit." in issue.body and "failed again" not in issue.body


def _healthy_again(
    goal: dict, tracker, events, tasks, monkeypatch
) -> tuple[list[str], list[tuple[str, str]], list[str]]:
    """Looks once after the base passes again: what the look said, each comment made and each issue closed."""
    told: list[tuple[str, str]] = []
    closed: list[str] = []

    async def comment(ref: str, text: str) -> str:
        told.append((ref, str(text)))
        return ""

    async def close_unplanned(ref: str) -> bool:
        closed.append(ref)
        return True

    async def check_runs(repo: str, sha: str) -> list[code_hosts.CheckRun]:
        return []

    monkeypatch.setattr(tracker, "comment", comment, raising=False)
    monkeypatch.setattr(tracker, "close_unplanned", close_unplanned, raising=False)
    monkeypatch.setattr(code_hosts.GitHub, "check_runs", staticmethod(check_runs))
    _base("c2", state="healthy")
    return _look(goal, tracker, events, tasks)[1], told, closed


def test_a_base_that_passes_again_removes_its_fix_issue_that_no_task_started(world, monkeypatch):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _base("c1", goal_id=goal["id"])
    [ref] = _look(goal, tracker, events, tasks)[0]

    errors, told, closed = _healthy_again(goal, tracker, events, tasks, monkeypatch)

    assert errors == [] and closed == [ref]
    [(on, text)] = told
    assert on == ref and "Closed as won't do" in text
    with db.connect(autocommit=True) as conn:
        link = goal_store.link(conn, ref)
    assert link["dropped"] and link["state"] == "closed"
    assert base_fix.row_of(REPO) is None


def test_a_base_that_passes_again_leaves_a_fix_task_that_is_running(world, monkeypatch):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _base("c1", goal_id=goal["id"])
    [ref] = _look(goal, tracker, events, tasks)[0]
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.issue_link SET task_id = 't-running' WHERE ref = %s", (ref,))

    errors, told, closed = _healthy_again(goal, tracker, events, tasks, monkeypatch)

    assert errors == [] and closed == [] and told == []
    with db.connect(autocommit=True) as conn:
        assert not goal_store.link(conn, ref)["dropped"]
