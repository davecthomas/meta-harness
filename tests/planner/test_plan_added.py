# Created by the meta-harness in run t-feef52cb89d8:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The checks and Paths a planning run worked out for a kept issue (issue_planned v2): the plan view serves them,
and approving the plan writes them to the ticket (planner/fix_issue.py Fixer.add_planned)."""

import asyncio
import dataclasses
import uuid

import pytest
from fastapi.testclient import TestClient

from meta_harness import db
from meta_harness.planner import plan_view, plans, store
from meta_harness.planner.fix_issue import Fixer
from meta_harness.planner.service import create_app
from meta_harness.planner.tracker import acceptance_checks, issue_paths
from meta_harness.run_service import provenance
from meta_harness.trackers.base import check_section, with_section

from .test_planner import OPERATOR, Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import REPO, GitHubIssues, _plan
from .test_sizing import FakeSizer, _payloads

CHECK = "uv run pytest -q tests/planner/test_plan_added.py"
PATHS = ["src/meta_harness/planner", "tests/planner"]
V2 = {"decision": "keep", "reason": "Ready.", "checks": [CHECK, " `make test` "], "paths": PATHS}


class SectionGitHub(GitHubIssues):
    """The planner's GitHub stand-in that also adds sections and labels, as the real one does."""

    def __init__(self):
        super().__init__()
        self.sections: list[tuple[str, str, str]] = []
        self.marked: list[str] = []

    async def add_section(self, ref, heading, text):
        issue = self.issues[ref]
        check_section(ref, issue.body, heading)
        body = with_section(issue.body, heading, text)
        self.issues[ref] = dataclasses.replace(
            issue, body=body, checks=acceptance_checks(body), paths=issue_paths(body), updated_at=f"edited-{ref}"
        )
        self.sections.append((ref, str(heading), str(text)))

    async def mark(self, ref):
        self.marked.append(ref)


@pytest.fixture
def world(monkeypatch, real_plans):
    from meta_harness.trackers import OwnTracker, Trackers
    from meta_harness.trackers import registry as tracker_registry

    monkeypatch.setattr(tracker_registry, "document", lambda: {"default": "github", "trackers": {"github": {}}})
    events, github, tasks, sizer = Events(), SectionGitHub(), FakeTasks(), FakeSizer()
    app = create_app(
        events,
        Trackers([github, OwnTracker()]),
        tasks,
        operator_keys={"op-key": "dave"},
        service_keys={},
        sweep_seconds=0,
        titler=_no_title,
        sizer=sizer,
    )
    with TestClient(app) as client:
        yield client, events, github, tasks, sizer


def _goal_with_issue(client, github, body: str = "Do it.") -> tuple[dict, str]:
    label = f"mh:{uuid.uuid4().hex[:8]}"
    ref = github.add(REPO, 1_000_000 + uuid.uuid4().int % 10**12, labels=[label], body=body, title="Fix it")
    made = client.post("/v1/goals", json={"statement": "Fix it", "repos": [REPO], "label": label}, headers=OPERATOR)
    assert made.status_code == 201, made.text
    return made.json(), ref


def test_a_v2_keep_shows_its_checks_and_paths_in_the_plan_view(world):
    client, events, github, tasks, sizer = world
    goal, ref = _goal_with_issue(client, github)

    shown = _plan(client, events, tasks, goal, [("issue_planned", {"ref": ref, **V2})])

    [item] = shown["plan"]["items"]
    assert item["checks"] == [CHECK, "make test"] and item["paths"] == PATHS
    assert plan_view.added(shown["plan"]) == [{"ref": ref, "checks": [CHECK, "make test"], "paths": PATHS}]


def test_a_v1_event_and_a_decision_that_is_not_a_keep_read_as_before():
    kept = plans.clean_item({"ref": "a#1", "decision": "keep", "reason": "Ready."})
    out = plans.clean_item({"ref": "a#2", "decision": "leave_out", "reason": "Dup.", "checks": ["make test"]})

    assert "checks" not in kept and "paths" not in kept
    assert "checks" not in out
    assert plan_view.added({"items": [kept, out]}) == []


def test_approving_writes_the_checks_and_paths_to_the_ticket_and_sizes_it_again(world):
    client, events, github, tasks, sizer = world
    goal, ref = _goal_with_issue(client, github)
    _plan(client, events, tasks, goal, [("issue_planned", {"ref": ref, **V2})])
    sized = len(_payloads(events, "issue_sized"))

    approved = client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR)

    assert approved.status_code == 200, approved.text
    assert [(r, h) for r, h, _ in github.sections] == [(ref, "Acceptance checks"), (ref, "Paths")]
    assert github.issues[ref].checks == [CHECK, "make test"] and github.issues[ref].paths == PATHS
    text = github.sections[0][2]
    assert provenance.parse(text)[-1]["goal"] == goal["id"] and "by" not in provenance.parse(text)[-1]
    assert github.marked == [ref]
    assert len(_payloads(events, "issue_sized")) == sized + 1 and sizer.calls[-1] == ref


def test_what_a_ticket_names_only_in_a_sentence_is_written_once(world):
    client, events, github, tasks, sizer = world
    goal, ref = _goal_with_issue(client, github, "Change src/export.py and run make test.")
    with db.connect(autocommit=True) as conn:
        store.add_refs(conn, goal["id"], [(ref, REPO)])
    fixer = Fixer(github, tasks, events, None)
    item = {"ref": ref, "checks": ["make test"], "paths": ["src/export.py"]}

    assert asyncio.run(fixer.add_planned(goal, item)) == ["Acceptance checks", "Paths"]
    assert github.issues[ref].checks == ["make test"] and github.issues[ref].paths == ["src/export.py"]
    # An approval that resumes reads the sections Muxxy wrote.
    assert asyncio.run(fixer.add_planned(goal, item)) == []
    assert len(github.sections) == 2


@pytest.mark.parametrize(
    "body",
    [
        "Do it.\n\nPaths: console\n\n## Acceptance checks\n\n- make lint",
        "## Paths\n\nChange tests/planner.\n\n## Acceptance checks\n\nRun make test.",
    ],
    ids=["with both parts", "over sentences"],
)
def test_a_ticket_that_has_the_headings_gets_more_sections(world, body):
    client, events, github, tasks, sizer = world
    goal, ref = _goal_with_issue(client, github, body)
    _plan(client, events, tasks, goal, [("issue_planned", {"ref": ref, **V2})])

    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200

    assert [h for _, h, _ in github.sections] == ["More acceptance checks", "More paths"]


def test_a_ticket_whose_task_has_started_is_left_as_it_is(world):
    client, events, github, tasks, sizer = world
    goal, ref = _goal_with_issue(client, github)
    _plan(client, events, tasks, goal, [("issue_planned", {"ref": ref, **V2})])
    with db.connect(autocommit=True) as conn:
        store.add_refs(conn, goal["id"], [(ref, REPO)])
        done = conn.execute("UPDATE planner.issue_link SET task_id = %s WHERE ref = %s", ("t-running", ref))
        assert done.rowcount == 1
    tasks.tasks["t-running"] = {"id": "t-running", "status": "running", "external_ref": ref}
    before = github.issues[ref].body

    approved = client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR)

    assert approved.status_code == 200, approved.text
    assert github.sections == [] and github.marked == [] and github.issues[ref].body == before
