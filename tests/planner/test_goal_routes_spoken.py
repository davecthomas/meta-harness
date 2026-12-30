# Created by Muxxy in run t-1de810722522:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The goal routes of the planner say what they do, and a spoken issue key gets its tracker's prefix."""

import uuid

import pytest
from fastapi.routing import APIRoute

from meta_harness import spoken
from meta_harness.planner.service import GoalIn, with_tracker
from meta_harness.planner.watch import WatchIn

from .test_goal_tracker import REPO, _goal, world  # noqa: F401
from .test_planner import OPERATOR, migrated, registry  # noqa: F401 - fixtures

pytestmark = pytest.mark.db


@pytest.fixture
def jira_world(world):  # noqa: F811
    """A planner with GitHub and Jira, Jira the default (test_goal_tracker.world)."""
    return world


def _entry(client, method: str, path: str) -> spoken.Spoken | spoken.Unspoken:
    [route] = [r for r in client.app.routes if isinstance(r, APIRoute) and r.path == path and method in r.methods]
    return route.openapi_extra[spoken.KEY]


def test_the_create_entry_takes_each_input_new_goal_asks_for_by_its_kind(jira_world):
    client = jira_world[0]
    takes = _entry(client, "POST", "/v1/goals").takes
    assert {name: one.kind for name, one in takes.items()} == {
        "statement": "words",
        "title": "words",
        "repos": "repos",
        "spec.repo": "repo",
        "spec.path": "spec",
        "spec.ref": "issues",
        "label": "words",
        "watch": "switch",
        "refs": "issues",
        "tracker": "choice",
        "autonomy": "choice",
        "max_usd": "amount",
    }
    assert {c.value for c in takes["tracker"].choices} == {"github", "jira"}


def test_autonomy_reads_chill_standard_assertive_and_yolo(jira_world):
    autonomy = _entry(jira_world[0], "POST", "/v1/goals").takes["autonomy"]
    assert [(c.words[0], c.value) for c in autonomy.choices] == [
        ("chill", "ask"),
        ("standard", "standard"),
        ("assertive", "full"),
        ("yolo", "yolo"),
    ]


def test_each_unspoken_goal_route_names_the_console_page_that_does_it(jira_world):
    paths = ["/v1/goals/scope-need", "/v1/goals/title", "/v1/goals/draft", "/v1/goals/{goal_id}/issues/{ref:path}"]
    methods = ["POST", "POST", "POST", "DELETE"]
    for method, path in zip(methods, paths, strict=True):
        entry = _entry(jira_world[0], method, path)
        assert isinstance(entry, spoken.Unspoken) and "page" in entry.why, path


def test_a_key_said_alone_gets_the_goals_tracker_and_a_tracker_ref_stays() -> None:
    assert with_tracker(["VL-1531", "github:o/r#2"], "jira") == ["jira:VL-1531", "github:o/r#2"]


def test_a_spoken_key_added_to_a_jira_goal_is_held_as_a_jira_ref(jira_world):
    client, _, jira, _, _ = jira_world
    goal = _goal(client)
    key = f"VL-{1_000_000 + uuid.uuid4().int % 10**12}"
    ref = jira.add_key(key, [])
    added = client.post(f"/v1/goals/{goal['id']}/issues", json={"refs": [key]}, headers=OPERATOR)
    assert added.status_code == 200, added.text
    assert added.json()["added"] == [ref] == [f"jira:{key}"]


def test_another_trackers_ref_is_still_refused_on_a_jira_goal(jira_world):
    client = jira_world[0]
    goal = _goal(client)
    wrong = client.post(f"/v1/goals/{goal['id']}/issues", json={"refs": ["github:o/r#5"]}, headers=OPERATOR)
    assert wrong.status_code == 422 and "is not a jira issue" in wrong.text


def test_create_takes_a_key_said_alone_and_a_watch_switch(jira_world):
    client, _, jira, _, _ = jira_world
    ref = jira.add_key(key := f"VL-{1_000_000 + uuid.uuid4().int % 10**12}", [])
    made = client.post(
        "/v1/goals",
        json={
            "statement": "Fix it",
            "repos": [REPO],
            "refs": [key],
            "tracker_settings": {"project": "VL"},
            "start": False,
        },
        headers=OPERATOR,
    )
    assert made.status_code == 201, made.text
    held = client.get(f"/v1/goals/{made.json()['id']}", headers=OPERATOR).json()["issues"]
    assert [i["ref"] for i in held] == [ref]


def test_a_watch_of_true_is_a_watch_with_no_limits() -> None:
    assert GoalIn(statement="x", label="mh:a", watch=True).watch == WatchIn()
    assert GoalIn(statement="x", label="mh:a", watch=False).watch is None


@pytest.mark.parametrize(
    ("path", "on"),
    [("/v1/goals/{goal_id}/watch", True), ("/v1/goals/{goal_id}/base-rerun", False)],
)
def test_watch_and_base_rerun_run_at_once(jira_world, path: str, on: bool) -> None:
    entry = _entry(jira_world[0], "POST", path)
    assert isinstance(entry, spoken.Spoken) and entry.at_once
    assert ("on" in entry.takes) is on and (not on or entry.takes["on"].kind == "switch")
