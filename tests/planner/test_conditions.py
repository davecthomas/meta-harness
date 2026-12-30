"""What is true now and what of the caller's work it affects: the list every page's notices are drawn from
(planner/conditions.py, planner/outside_work.py). No Postgres."""

import contextlib
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meta_harness import outside, spoken
from meta_harness.edge import app as edge
from meta_harness.planner import conditions, outside_api, outside_work, store
from meta_harness.run_service import base_repair

pytestmark = pytest.mark.console_source

NOTICE_TSX = Path(__file__).parents[2] / "console/src/components/Notice.tsx"
ACTIONS = "github_actions"
PULL = "https://github.com/o/r/pull/1"
NOW = datetime(2026, 12, 30, 20, 0, tzinfo=UTC)


def _task(task_id: str = "t-1", status: str = "running", **more: object) -> dict:
    return {"id": task_id, "status": status, "goal_id": "g-1", **more}


def _waits_for_checks(task_id: str = "t-1", **more: object) -> dict:
    return _task(task_id, pr_url=PULL, reason_kind="waiting_for_checks", **more)


class Tasks:
    """The Task API client, which lists what the caller may see."""

    def __init__(self, *tasks: dict) -> None:
        self.tasks, self.reads = list(tasks), 0

    def list(self, statuses: list[str], goal_id: str | None, limit: int | None) -> list[dict]:
        self.reads += 1
        return [task for task in self.tasks if task["status"] in statuses]


@pytest.fixture
def world(monkeypatch):
    """No goals, no repos, and every system up; a test sets each."""
    state = {"goals": [], "links": {}, "bases": {}, "health": outside.Health()}

    async def health() -> outside.Health:
        return state["health"]

    monkeypatch.setattr(outside, "health", health)
    monkeypatch.setattr(outside_work.db, "session", lambda *args, **kwargs: contextlib.nullcontext())
    monkeypatch.setattr(store, "list_goals", lambda conn, statuses: state["goals"])
    monkeypatch.setattr(store, "links", lambda conn, goal_id: state["links"].get(goal_id, []))
    monkeypatch.setattr(base_repair, "current", lambda repo: state["bases"].get(repo))
    return state


def _down(system: str) -> outside.Health:
    return outside.Health({system: outside.State(system, down=True, since=NOW.timestamp())})


def _trouble(system: str) -> outside.Health:
    return outside.Health({system: outside.State(system, trouble=True, since=NOW.timestamp())})


def _served(tasks: Tasks) -> list[dict]:
    app = FastAPI()
    conditions.register(app, lambda: "dave", tasks)
    answer = TestClient(app).get("/v1/conditions").json()
    assert answer["checked_at"]
    return answer["conditions"]


@pytest.mark.parametrize(
    "task,uses,not_used",
    [
        (_waits_for_checks(), {ACTIONS, "github_pulls"}, {"github_git", "model_provider"}),
        # A model works on it, so an outage of Actions is not its news.
        (_task(), {"github_git", "model_provider", "model_gateway"}, {ACTIONS, "github_pulls"}),
        (_task(status="queued"), {"github_git"}, {ACTIONS, "model_provider"}),
        (_task(status="ready", pr_url=PULL), {"github_api", "github_pulls"}, {ACTIONS, "github_git"}),
        (_task(external_ref="jira:AB-1"), {"tracker_jira"}, {"tracker_github_issues"}),
        (_task(external_ref="github:o/r#4"), {"tracker_github_issues"}, {"tracker_jira"}),
    ],
)
def test_a_task_uses_the_systems_its_step_goes_through_now(task, uses, not_used):
    found = outside_work.uses(task)
    assert uses <= found and not (not_used & found)


@pytest.mark.parametrize("status", ["closed", "canceled"])
def test_a_task_that_is_over_uses_nothing(status):
    assert outside_work.uses(_task(status=status, pr_url=PULL, external_ref="github:o/r#4")) == frozenset()


def test_every_system_a_task_can_use_is_one_the_registry_knows():
    named = {ACTIONS, *outside_work.PULLS, outside_work.GIT, *outside_work.MODELS, *outside_work.TRACKERS.values()}
    assert {name for name in named if outside.get(name) is None} == set()


def test_with_everything_up_nothing_is_true_and_no_work_is_read(world):
    tasks = Tasks(_waits_for_checks())
    assert _served(tasks) == []
    assert tasks.reads == 0


@pytest.mark.parametrize("state,kind", [(_down, conditions.DOWN), (_trouble, conditions.TROUBLE)])
def test_actions_down_or_in_trouble_affects_the_tasks_that_wait_for_checks_and_no_other(world, state, kind):
    """2026-12-30: GitHub Actions was slow, and every page said that all checks and merges were waiting."""
    world["health"] = state(ACTIONS)

    [found] = _served(Tasks(_waits_for_checks("t-1"), _waits_for_checks("t-2", goal_id=None), _task("t-3")))

    says = outside.says(ACTIONS) if kind == conditions.DOWN else outside.says_trouble(ACTIONS)
    assert found == {
        "key": f"{kind}:{ACTIONS}",
        "kind": kind,
        "tone": "info",
        "says": says,
        "since": NOW.isoformat(),
        "url": outside.GITHUB_STATUS_URL,
        "label": "GitHub Actions status",
        "affects": {"everything": False, "count": 2, "tasks": {"t-1": 1, "t-2": 1}, "goals": {"g-1": 1}, "repos": {}},
    }


def test_a_task_a_system_holds_is_affected_whatever_its_step(world):
    held = {"owner": "outside", "situation": "waits_on_outside", "system": ACTIONS, "outside": ACTIONS}
    world["health"] = _trouble(ACTIONS)
    [found] = _served(Tasks(_task("t-1", "failed", standing=held), _task("t-2", "failed")))
    assert found["affects"]["tasks"] == {"t-1": 1}


def test_an_issue_with_no_task_and_a_repos_default_branch_are_counted_for_their_goals(world):
    world["health"] = _down(ACTIONS)
    world["goals"] = [{"id": "g-1", "repos": ["O/R", "o/fine"]}, {"id": "g-2", "repos": ["o/r"]}]
    held = {"held_kind": "outside", "held_system": ACTIONS, "held_reason": "it waits"}
    world["links"] = {"g-1": [{"state": "open", "task_id": None, **held}, {"state": "closed", "task_id": None, **held}]}
    world["bases"] = {"o/r": {"state": base_repair.RUNNING}, "o/fine": {"state": "passed"}}

    [found] = _served(Tasks())

    assert found["affects"]["repos"] == {"o/r": 1}
    assert found["affects"]["goals"] == {"g-1": 2, "g-2": 1}
    assert found["affects"]["count"] == 2, "a repo two goals share is one piece of work"


def test_a_system_of_muxxys_own_affects_everything_and_no_work_is_read_for_it(world):
    own = next(system for system in outside.SYSTEMS if system.ours)
    world["health"] = _down(own.id)
    tasks = Tasks(_waits_for_checks())
    [found] = _served(tasks)
    assert found["affects"]["everything"] is True and found["says"] == outside.says(own.id)
    assert tasks.reads == 0


def test_work_that_cannot_be_read_leaves_the_outage_with_what_could_be(world, monkeypatch):
    world["health"] = _down(ACTIONS)

    def refuses(conn: object, statuses: list[str]) -> list[dict]:
        raise ConnectionError("the database did not answer")

    monkeypatch.setattr(store, "list_goals", refuses)
    [found] = _served(Tasks(_waits_for_checks()))
    assert found["affects"]["tasks"] == {"t-1": 1}


def test_a_new_kind_of_condition_is_a_new_finder_and_the_work_is_read_once_for_all(world, monkeypatch):
    world["health"] = _down(ACTIONS)

    async def quota(reader: conditions.Reader) -> list[conditions.Condition]:
        mine = {piece.task: 1 for piece in await reader.work() if piece.task}
        affects = conditions.Affects(count=len(mine), tasks=mine)
        return [conditions.Condition("quota_low:a", "quota_low", "warning", "One model is near its limit.", affects)]

    monkeypatch.setattr(conditions, "FINDERS", [*conditions.FINDERS, quota])
    tasks = Tasks(_waits_for_checks("t-1"), _task("t-2"))

    found = _served(tasks)

    assert [each["kind"] for each in found] == [conditions.DOWN, "quota_low"]
    assert found[1]["affects"]["tasks"] == {"t-1": 1, "t-2": 1}
    assert (found[1]["since"], found[1]["url"], found[1]["label"]) == (None, None, None)
    assert tasks.reads == 1


def test_a_tone_is_one_the_console_can_draw():
    drawn = re.search(r"const TONES = \{(.*?)\} as const", NOTICE_TSX.read_text(), re.S)
    assert drawn and set(conditions.TONES) <= set(re.findall(r"^  (\w+): \"", drawn[1], re.M))
    with pytest.raises(ValueError, match="loud"):
        conditions.Condition("k", "k", "loud", "Words.", conditions.Affects())


def test_the_count_of_held_work_is_read_from_the_same_pieces(world):
    held = {"owner": "outside", "situation": "waits_on_outside", "system": ACTIONS, "outside": ACTIONS}
    world["goals"] = [{"id": "g-1", "repos": ["o/r"]}]
    world["bases"] = {"o/r": {"state": base_repair.RUNNING, "held_by": ACTIONS}}
    # t-2 waits for checks, and nothing holds it.
    assert outside_api.held(Tasks(_task("t-1", "failed", standing=held), _waits_for_checks("t-2"))) == {ACTIONS: 2}


def test_the_edge_sends_the_conditions_to_the_planner_and_a_spoken_answer_has_its_own_route(monkeypatch):
    monkeypatch.setenv("MH_PLANNER_URL", "http://planner.test")
    assert edge.target_for("/v1/conditions") == "http://planner.test"
    app = FastAPI()
    conditions.register(app, lambda: "dave", Tasks())
    [route] = [one for one in spoken.api_routes(app) if one.path == "/v1/conditions"]
    assert isinstance((route.openapi_extra or {})[spoken.KEY], spoken.Unspoken)
