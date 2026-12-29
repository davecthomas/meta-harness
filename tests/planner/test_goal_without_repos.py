# Created by the meta-harness in run t-f2d3580dcb46:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A console user's goal planned from text may leave its repos out: Muxxy picks them before it saves."""

from types import SimpleNamespace

import pytest

from meta_harness import acting, db, github_user
from meta_harness.planner import reach, repo_pick

from .test_owners import OPERATOR, _as, _user, console  # noqa: F401
from .test_planner import REPO, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db

MINE = "ana/her-own"
OTHER = "ana/second"
REFUSAL = (
    "Pick its repos: a goal that takes issues by label or by key, or plans from a specification issue, needs them."
)


@pytest.fixture
def world(monkeypatch):
    state = SimpleNamespace(answer=[], calls=[], error=None)
    monkeypatch.setattr(github_user, "settings", lambda: object())
    monkeypatch.setattr(acting, "connected", lambda who: True)
    monkeypatch.setattr(acting, "set_for", lambda goal_id, who: None)

    async def offered(who, transport=None):
        if state.error:
            raise state.error
        return {"repos": [{"name": n, "access": "write", "pushed_at": "2026-01-01"} for n in (MINE, OTHER)]}

    async def ask(who, job, model, system, prompt, schema, **more):
        state.calls.append(str(prompt))
        return SimpleNamespace(data={"repos": state.answer}, model=model, usd="0", raw={})

    monkeypatch.setattr(reach, "offered", offered)
    monkeypatch.setattr(repo_pick.ai, "ask", ask)
    return state


def _body(**more) -> dict:
    return {"statement": "Add exports.", "modality": "feature", "start": False, **more}


def _count() -> int:
    with db.connect(autocommit=True) as conn:
        return conn.execute("SELECT count(*) FROM planner.goal").fetchone()[0]


def test_a_goal_planned_from_text_is_saved_with_the_picked_repos_and_reasons(console, world):  # noqa: F811
    world.answer = [{"name": MINE, "reason": "It holds the exports."}]
    made = console.post("/v1/goals", json=_body(), headers=_as(_user("ana")))
    assert made.status_code == 201, made.text
    assert made.json()["repos"] == [MINE]
    assert made.json()["repo_reasons"] == {MINE: "It holds the exports."}


def test_a_create_that_gives_only_a_description_is_a_described_goal(console, world):  # noqa: F811
    world.answer = [{"name": MINE, "reason": "It holds the exports."}]
    ana = _as(_user("ana"))
    made = console.post("/v1/goals", json={"statement": "Add exports.", "start": False}, headers=ana)
    assert made.status_code == 201, made.text
    goal = made.json()
    assert (goal["type"], goal["modality"], goal["source"]) == ("describe", "feature", ["prompt"])
    assert goal["repos"] == [MINE]
    # With its repos named, it is the same kind of goal.
    named = {"statement": "Add exports.", "repos": [REPO], "start": False}
    assert console.post("/v1/goals", json=named, headers=OPERATOR).json()["type"] == "describe"


@pytest.mark.parametrize(
    "named",
    [
        {"label": "bug"},
        {"spec": {"ref": "github:ana/her-own#7"}},
        {"tracker": "jira", "tracker_settings": {"project": "VL", "assigned": "yes"}},
        # A modality the request names stands: a New goal page always names one.
        {"modality": "fix"},
    ],
)
def test_a_create_that_names_its_work_still_needs_its_repos(console, world, named):  # noqa: F811
    made = console.post("/v1/goals", json={"statement": "Add exports.", **named}, headers=_as(_user("ana")))
    assert made.status_code == 422 and made.json()["detail"] == REFUSAL
    assert world.calls == []


def test_a_create_that_names_its_issues_works_on_those_issues(console, world):  # noqa: F811
    world.answer = [{"name": MINE, "reason": "It holds the exports."}]
    body = {"statement": "Fix it.", "refs": [f"github:{MINE}#7"], "start": False}
    made = console.post("/v1/goals", json=body, headers=_as(_user("ana")))
    assert made.status_code == 201, made.text
    assert made.json()["type"] == "issues"


def test_a_spec_sent_as_text_is_read_by_the_pick(console, world):  # noqa: F811
    world.answer = [{"name": OTHER, "reason": "r"}]
    spec = {"name": "prd.md", "text": "Export to CSV."}
    made = console.post("/v1/goals", json=_body(modality="fix", spec=spec), headers=_as(_user("ana")))
    assert made.status_code == 201, made.text
    assert "Export to CSV." in world.calls[0]


def test_a_pick_that_fails_or_finds_no_repo_saves_no_goal(console, world):  # noqa: F811
    before = _count()
    world.answer = []
    none = console.post("/v1/goals", json=_body(), headers=_as(_user("ana")))
    assert none.status_code == 422 and "Pick your repos" in none.json()["detail"]
    world.error = github_user.GitHubUserError("not connected")
    failed = console.post("/v1/goals", json=_body(), headers=_as(_user("ana")))
    assert failed.status_code == 422 and "GitHub" in failed.json()["detail"]
    assert _count() == before


def test_no_repos_is_refused_over_issues_a_spec_issue_or_an_operator_key(console, world):  # noqa: F811
    ana = _as(_user("ana"))
    over_issues = _body(modality="fix", label="bug")
    assert console.post("/v1/goals", json=over_issues, headers=ana).json()["detail"] == REFUSAL
    with_ref = _body(spec={"ref": "jira:VL-1"})
    assert console.post("/v1/goals", json=with_ref, headers=ana).status_code == 422
    assert console.post("/v1/goals", json=_body(), headers=OPERATOR).json()["detail"] == REFUSAL
    assert world.calls == []


def test_every_free_check_runs_before_the_paid_pick(console, world):  # noqa: F811
    ana = _as(_user("ana"))
    world.answer = [{"name": MINE, "reason": "It holds the exports."}]
    before = _count()
    unnamed = console.post("/v1/goals", json=_body(modality="fix", spec={"text": "Export to CSV."}), headers=ana)
    assert unnamed.status_code == 422 and "needs a name" in unnamed.json()["detail"]
    over_budget = console.post("/v1/goals", json=_body(max_usd=1_000_000), headers=ana)
    assert over_budget.status_code == 422 and "the most one goal may spend" in over_budget.json()["detail"]
    unknown = console.post("/v1/goals", json=_body(modality="nope"), headers=ana)
    assert unknown.status_code == 422
    assert world.calls == [] and _count() == before


def test_a_planned_goal_with_a_label_needs_repos(console, world):  # noqa: F811
    refused = console.post("/v1/goals", json=_body(label="exports"), headers=_as(_user("ana")))
    assert refused.status_code == 422 and refused.json()["detail"] == REFUSAL
    assert world.calls == []
