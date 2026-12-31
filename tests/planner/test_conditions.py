"""What is true now and what of the caller's work it affects: the list every page's notices are drawn from
(planner/conditions.py, planner/outside_work.py). No Postgres."""

import contextlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meta_harness import outside, said, spoken
from meta_harness.edge import app as edge
from meta_harness.planner import conditions, outside_api, outside_work, store
from meta_harness.run_service import base_repair
from meta_harness.supervisor import rules, standing
from meta_harness.tasks.client import TaskApiError
from meta_harness.trackers.base import TrackerError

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


@dataclass
class Tracker:
    """A goal's tracker, told each task's progress or not."""

    writes_progress: bool = True


def _client(tasks: Tasks, tracker: Tracker | None = None) -> TestClient:
    app = FastAPI()
    said.install_scrubber(app)
    conditions.register(app, lambda: "dave", tasks, lambda goal: tracker or Tracker())
    outside_api.register(app, lambda: "dave", tasks)
    return TestClient(app, raise_server_exceptions=False)


def _served(tasks: Tasks, where: str = "", tracker: Tracker | None = None) -> list[dict]:
    answer = _client(tasks, tracker).get(f"/v1/conditions{where}").json()
    assert answer["checked_at"]
    return answer["conditions"]


@pytest.mark.parametrize(
    "task,uses,not_used",
    [
        (_waits_for_checks(), {ACTIONS, "github_pulls"}, {"github_git", "model_provider"}),
        # A model works on it, so an outage at GitHub or in the tracker its issue came from is not its news.
        (_task(external_ref="jira:AB-1"), set(outside_work.MODELS), {ACTIONS, "github_git", "tracker_jira"}),
        (_task(external_ref="github:o/r#4"), set(outside_work.MODELS), {"tracker_github_issues"}),
        (_task(pr_url=PULL, reason_kind="fixing_findings"), set(outside_work.MODELS), {ACTIONS, "github_pulls"}),
        (_task(status="queued"), {"github_git"}, {ACTIONS, "model_provider"}),
        (_task(status="ready", pr_url=PULL), {"github_api", "github_pulls"}, {ACTIONS, "github_git"}),
        (_task(status="queued", external_ref="jira:AB-1"), {"github_git"}, {"tracker_jira"}),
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

    says = outside.notice(ACTIONS, trouble=kind == conditions.TROUBLE)
    assert "needed from you" not in says, "the page may show other work that does need the reader"
    assert found == {
        "key": f"{kind}:{ACTIONS}",
        "kind": kind,
        "tone": "info",
        "says": says,
        "since": NOW.isoformat(),
        "url": outside.GITHUB_STATUS_URL,
        "label": "GitHub Actions status",
        "system": ACTIONS,
        "affects": {"everything": False, "tasks": ["t-1", "t-2"], "goals": ["g-1"], "repos": []},
    }


def test_a_task_a_system_holds_is_affected_whatever_its_step(world):
    held = {"owner": "outside", "situation": "waits_on_outside", "system": ACTIONS, "outside": ACTIONS}
    world["health"] = _trouble(ACTIONS)
    [found] = _served(Tasks(_task("t-1", "failed", standing=held), _task("t-2", "failed")))
    assert found["affects"]["tasks"] == ["t-1"]


def test_an_issue_with_no_task_and_a_repos_default_branch_affect_their_goals(world):
    world["health"] = _down(ACTIONS)
    world["goals"] = [
        {"id": "g-1", "repos": ["o/fine"]},
        {"id": "g-2", "repos": ["O/R"]},
        {"id": "g-3", "repos": ["o/fine"]},
    ]
    held = {"held_kind": "outside", "held_system": ACTIONS, "held_reason": "it waits"}
    world["links"] = {"g-1": [{"state": "open", "task_id": None, **held}, {"state": "closed", "task_id": None, **held}]}
    world["bases"] = {"o/r": {"state": base_repair.RUNNING}, "o/fine": {"state": "passed"}}

    [found] = _served(Tasks())

    assert found["affects"]["repos"] == ["o/r"]
    assert found["affects"]["goals"] == ["g-1", "g-2"], "one by its issue, one by its repo, and not the third"


def test_a_system_of_muxxys_own_affects_everything_and_no_work_is_read_for_it(world):
    own = next(system for system in outside.SYSTEMS if system.ours)
    world["health"] = outside.Health(_down(own.id) | _down(ACTIONS))
    tasks = Tasks(_waits_for_checks())
    [found] = _served(tasks, "/everywhere")
    assert found["affects"]["everything"] is True and found["says"] == outside.notice(own.id)
    assert tasks.reads == 0
    assert [each["key"] for each in _served(tasks)] == [f"{conditions.DOWN}:{ACTIONS}"], "no page says it twice"


@pytest.mark.parametrize("part", ["tasks", "goals"])
def test_work_that_cannot_be_read_fails_the_read_and_never_drops_a_notice(world, monkeypatch, part):
    """The console keeps its last answer when a read fails and reads again. An answer with part of the work took away
    notices that still held, and nothing read it again."""
    own = next(system for system in outside.SYSTEMS if system.ours)
    world["health"] = outside.Health(_down(ACTIONS) | _down(own.id))
    tasks = Tasks(_waits_for_checks())

    def refuses(*_: object) -> list[dict]:
        raise TaskApiError(503, "no answer") if part == "tasks" else psycopg.OperationalError("no answer")

    monkeypatch.setattr(*((tasks, "list") if part == "tasks" else (store, "list_goals")), refuses)
    client = _client(tasks)

    assert client.get("/v1/conditions").status_code == 503
    assert [each["key"] for each in _served(tasks, "/everywhere")] == [f"{conditions.DOWN}:{own.id}"]
    # Which systems are down is still the answer there, with no count of what they hold.
    down = client.get("/v1/outside").json()["down"]
    assert {each["id"]: each["held"] for each in down} == {ACTIONS: None, own.id: None}


def test_tasks_whose_standing_could_not_be_read_fail_the_read_too(world):
    """The Task API answers with a stand-in for each task then, which names none of what they really wait on."""
    world["health"] = _down(ACTIONS)
    assert (
        _client(Tasks(_task("t-1", "ready", pr_url=PULL, standing=standing.unread()))).get("/v1/conditions").status_code
        == 503
    )


@pytest.mark.parametrize("on,affected", [("checks_pending", ["t-1"]), ("unknown", [])])
def test_a_merge_that_waits_is_actions_news_only_when_checks_have_not_finished(world, on, affected):
    """GitHub had not said yet whether a pull request could merge, and its page said that GitHub Actions had trouble."""
    world["health"] = _trouble(ACTIONS)
    decision = rules._to_merge(rules.Facts(status="ready", mergeable=on))
    assert decision.situation == "merge_waiting"
    waits = {
        "owner": decision.owner,
        "situation": decision.situation,
        "checks_pending": standing.checks_pending(decision.situation, decision.facts),
    }
    [found] = _served(Tasks(_task("t-1", "ready", pr_url=PULL, standing=waits)))
    assert found["affects"]["tasks"] == affected


@pytest.mark.parametrize(
    "progress,tracker,affected",
    [
        # Jira has not been told that the task started.
        (None, Tracker(), ["t-1"]),
        ("in_progress", Tracker(), []),
        # A tracker that is told no progress is owed none.
        (None, Tracker(writes_progress=False), []),
    ],
)
def test_a_tracker_is_a_tasks_news_only_while_an_update_is_owed_to_it(world, progress, tracker, affected):
    world["health"] = _down("tracker_jira")
    world["goals"] = [{"id": "g-1", "repos": []}]
    world["links"] = {"g-1": [{"ref": "jira:AB-1", "state": "open", "task_id": "t-1", "progress": progress}]}
    [found] = _served(Tasks(_task(external_ref="jira:AB-1")), tracker=tracker)
    assert found["affects"]["tasks"] == affected


def test_a_tracker_that_is_not_connected_is_owed_nothing_and_fails_no_read(world):
    world["health"] = _down("tracker_jira")
    world["goals"] = [{"id": "g-1", "repos": []}]
    world["links"] = {"g-1": [{"ref": "jira:AB-1", "state": "open", "task_id": "t-1", "progress": None}]}

    def gone(goal: dict) -> Tracker:
        raise TrackerError("Jira is not connected")

    assert [piece.uses for piece in outside_work.pieces(Tasks(_task()), gone)] == [frozenset(outside_work.MODELS)]


def test_a_new_kind_of_condition_is_a_new_finder_and_the_work_is_read_once_for_all(world, monkeypatch):
    world["health"] = _down(ACTIONS)

    async def quota(reader: conditions.Reader) -> list[conditions.Condition]:
        affects = conditions.Affects(tasks=tuple(piece.task for piece in await reader.work() if piece.task))
        return [conditions.Condition("quota_low:a", "quota_low", "warning", "One model is near its limit.", affects)]

    monkeypatch.setattr(conditions, "FINDERS", [*conditions.FINDERS, quota])
    tasks = Tasks(_waits_for_checks("t-1"), _task("t-2"))

    found = _served(tasks)

    assert [each["kind"] for each in found] == [conditions.DOWN, "quota_low"]
    assert found[1]["affects"]["tasks"] == ["t-1", "t-2"]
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
    assert edge.target_for("/v1/conditions/everywhere") == "http://planner.test"
    routes = [one for one in spoken.api_routes(app) if one.path.startswith("/v1/conditions")]
    assert len(routes) == 2
    assert all(isinstance((one.openapi_extra or {})[spoken.KEY], spoken.Unspoken) for one in routes)
