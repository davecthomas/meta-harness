# Created by the meta-harness in run t-98a5556a9b59:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""New goal asks for the workflow permission before the goal starts, when an issue's Paths name a workflow file."""

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, github_user
from meta_harness.planner.actions import for_new_goal
from meta_harness.planner.service import create_app

from .test_github_connection import KEY, configured  # noqa: F401
from .test_planner import OPERATOR, REPO, Events, FakeTasks, _label, _no_title, migrated, registry, spied  # noqa: F401
from .test_planning import WritingTracker

CHECKS = "## Acceptance checks\n- `true`"


@pytest.fixture
def world(migrated, registry, configured):  # noqa: F811
    tracker = WritingTracker()
    app = create_app(
        Events(),
        tracker,
        FakeTasks(),
        operator_keys={"op-key": "dave"},
        service_keys={},
        sweep_seconds=0,
        titler=_no_title,
    )
    with TestClient(app) as client:
        yield client, tracker


def connect(scopes: str) -> None:
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.github_connection WHERE identity = 'dave'")
        conn.execute(
            "INSERT INTO planner.github_connection (identity, scopes, state, token) VALUES ('dave', %s, 'connected', 'x')",
            (scopes,),
        )


def ask(client, ref: str) -> list[dict]:
    body = {"repos": [REPO], "refs": [ref], "tracker": "github"}
    answer = client.post("/v1/goals/scope-need", json=body, headers=OPERATOR)
    assert answer.status_code == 200, answer.text
    return answer.json()["needs"]


def test_a_workflow_path_asks_for_the_scope_when_it_is_missing_and_not_when_it_is_there(world):
    client, tracker = world
    flow = tracker.add(REPO, 91001, body=f"Change CI.\n\nPaths: .github/workflows/ci.yml\n\n{CHECKS}")
    plain = tracker.add(REPO, 91002, body=f"Change docs.\n\nPaths: docs\n\n{CHECKS}")

    connect("repo")
    [need] = ask(client, flow)
    assert need["action"] == "grant_github" and need["scope"] == "workflow" and need["issues"] == [flow]
    assert ask(client, plain) == []

    connect("repo,workflow")
    assert ask(client, flow) == []


def test_a_ref_typed_in_other_casing_gets_its_need(world):
    """A ref is checked once, and the need names the issue that check named, whatever case was typed."""
    client, tracker = world
    flow = tracker.add(REPO, 91003, body=f"Change CI.\n\nPaths: .github/workflows/ci.yml\n\n{CHECKS}")

    connect("repo")
    [need] = ask(client, flow.replace(REPO, REPO.upper()))
    assert need["issues"] == [flow]


def test_a_ref_outside_the_goals_repos_is_refused_before_any_tracker_read(world):
    """With a label too: the refs are checked before the label's issues are listed."""
    client, tracker = world
    asked = spied(tracker)

    connect("repo")
    for label in ([], [_label()]):
        body = {"repos": [REPO], "refs": ["github:o/elsewhere#1"], "labels": label, "tracker": "github"}
        refused = client.post("/v1/goals/scope-need", json=body, headers=OPERATOR)
        assert refused.status_code == 422, refused.text
        assert "is in o/elsewhere, which is not one of the goal's repos" in refused.json()["detail"]
    assert asked == []


def test_for_new_goal_names_only_the_issues_that_change_a_workflow_file():
    paths = {
        "a#1": ["./.github/workflows/ci.yml"],
        "a#2": ["src"],
        "a#3": [".github/workflows"],
        # GitHub needs no workflows permission to push a local action.
        "a#4": [".github/actions/setup/action.yml"],
    }
    [need] = for_new_goal(paths, [github_user.WORKFLOW_SCOPE], "dave")
    assert need["issues"] == ["a#1", "a#3"] and need["signature"] == "github_scope:dave:workflow"
    assert for_new_goal(paths, [], "dave") == []
