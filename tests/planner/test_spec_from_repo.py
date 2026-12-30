# Created by Muxxy in run t-04ec2a697948:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A goal from a spec named by repo and path: drafted and created with the file read by the control plane."""

import pytest
from fastapi.testclient import TestClient

from meta_harness import code_hosts
from meta_harness.planner import specs
from meta_harness.planner.spec_draft import SpecDraft

from .test_planner import OPERATOR, REPO, Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401
from .test_spec_files import Apps

MADE = SpecDraft("Data export", "Users can export their data as CSV.", "claude:m", "0.002")
BY_PATH = {"source": "file", "repo": REPO, "path": "docs/exports-prd.md"}
TEXT = "# Exports\n\nUsers can export their data.\n"


@pytest.fixture
def world(monkeypatch):
    from meta_harness.planner.service import create_app

    apps, asked = Apps(), []

    async def drafter(name, text):
        asked.append((name, text))
        return MADE

    monkeypatch.setattr(code_hosts.github, "apps", lambda: apps)
    app = create_app(
        Events(), FakeTracker(), FakeTasks(), operator_keys={"op-key": "dave"}, service_keys={}, sweep_seconds=0,
        titler=_no_title, apps=apps, spec_drafter=drafter,
    )  # fmt: skip
    with TestClient(app) as client:
        yield client, asked


def draft(client, spec):
    return client.post("/v1/goals/draft-from-spec", json={"spec": spec, "repos": [REPO]}, headers=OPERATOR)


def create(client, spec, **fields):
    body = {"title": "Data export", "statement": "Export data", "repos": [REPO], "spec": spec, **fields}
    return client.post("/v1/goals", json=body, headers=OPERATOR)


def test_a_draft_reads_the_file_by_repo_and_path_and_saves_nothing(world):
    client, asked = world

    before = client.get("/v1/goals", headers=OPERATOR).json()["goals"]

    answered = draft(client, BY_PATH)

    assert answered.status_code == 200, answered.text
    assert (answered.json()["title"], answered.json()["statement"]) == (MADE.title, MADE.statement)
    assert asked == [("exports-prd.md", TEXT)]
    assert client.get("/v1/goals", headers=OPERATOR).json()["goals"] == before


def test_a_goal_created_by_repo_and_path_keeps_the_files_text_as_its_spec(world):
    client, _ = world

    made = create(client, BY_PATH)

    assert made.status_code == 201, made.text
    kept = client.get(f"/v1/goals/{made.json()['id']}/spec", headers=OPERATOR).json()
    assert (kept["name"], kept["text"], kept["source"], kept["repo"], kept["path"]) == (
        "exports-prd.md",
        TEXT,
        "file",
        REPO,
        "docs/exports-prd.md",
    )


@pytest.mark.parametrize("make", [draft, create])
def test_a_path_the_repo_does_not_have_is_refused(world, make):
    client, asked = world

    answered = make(client, {**BY_PATH, "path": "docs/nope.md"})

    assert answered.status_code == 404, answered.text
    assert asked == []


@pytest.mark.parametrize("make", [draft, create])
def test_a_file_that_is_not_markdown_or_text_is_refused(world, make):
    client, _ = world

    assert make(client, {**BY_PATH, "path": "src/app.py"}).status_code == 422


def test_a_repo_that_is_not_the_goals_is_refused_when_creating(world):
    client, _ = world

    answered = create(client, {**BY_PATH, "repo": "someone/else"})

    assert answered.status_code in (403, 404, 422), answered.text


def test_a_goal_by_path_still_needs_its_statement(world):
    client, _ = world

    answered = client.post(
        "/v1/goals", json={"title": "Data export", "repos": [REPO], "spec": BY_PATH}, headers=OPERATOR
    )

    assert answered.status_code == 422


@pytest.mark.parametrize(
    "spec",
    [
        {"source": "file", "repo": REPO},
        {"source": "file", "repo": REPO, "path": "a.md", "text": "x", "name": "a.md"},
        {"source": "upload", "repo": REPO, "path": "a.md"},
        {"source": "file", "path": "a.md"},
    ],
)
def test_a_spec_with_no_source_of_text_or_a_mixed_one_is_refused(spec):
    with pytest.raises(Exception):
        specs.check(specs.SpecIn(**spec))


def test_the_draft_is_a_question_in_the_spoken_list(world):
    client, _ = world

    [entry] = [e for e in client.get("/v1/spoken").json()["entries"] if e["path"] == "/v1/goals/draft-from-spec"]

    assert entry["question"] is True
    assert entry["takes"] == {
        "spec.repo": {"kind": "repo"},
        "spec.path": {"kind": "spec"},
        "spec.ref": {"kind": "issues"},
        "repos": {"kind": "repos"},
    }
