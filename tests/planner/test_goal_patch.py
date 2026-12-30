"""PATCH /v1/goals/{id} without Postgres: which fields a patch sends to the store, and what it refuses first."""

import contextlib
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from meta_harness.planner import service as planner_service
from meta_harness.planner import goal_changes, specs, start_after, store, sweep
from meta_harness.planner.service import create_app
from meta_harness.planner.tracker import Issue

OPERATOR = {"Authorization": "Bearer op-key"}
REPO = "davecthomas/meta-harness"


class Events:
    def __init__(self):
        self.events = []

    def emit(self, event_type, payload=None, **fields):
        self.events.append((event_type, payload or {}))

    def read(self, **query):
        return {"events": [], "next_position": None}


def read_without_a_database(monkeypatch) -> None:
    """The goal's own read, which a send that changes the goal answers, over no database: what only Postgres
    holds reads as empty."""
    monkeypatch.setattr(store, "links", lambda conn, goal_id: [])
    monkeypatch.setattr(goal_changes, "changes_of", lambda goal_id: [])
    monkeypatch.setattr(start_after, "standing", lambda conn, goal: [])
    monkeypatch.setattr(specs, "summary", lambda conn, goal_id: None)


class Conn:
    """A connection whose transaction does nothing: the store's reads and writes are replaced below."""

    def transaction(self):
        return contextlib.nullcontext()


class Pool:
    @contextlib.contextmanager
    def connection(self):
        yield Conn()

    def close(self):
        pass


@pytest.fixture(autouse=True)
def registry(monkeypatch):
    """The example repo registry, whatever the machine has."""
    from meta_harness.planner import repos
    from meta_harness.run_service.paths import REPO_ROOT

    monkeypatch.setenv("MH_REPOS_CONFIG", str(REPO_ROOT / "config" / "repos.example.json"))
    monkeypatch.delenv("MH_CONFIG_SOURCE", raising=False)
    repos._file_registry.cache_clear()
    yield
    repos._file_registry.cache_clear()


@pytest.fixture
def patched(monkeypatch):
    """The planner over a store whose update records the fields it is given and changes them all."""
    sent: list[dict] = []
    goal = {
        "id": "g-1",
        "status": "active",
        "label": "bug",
        "repos": [REPO],
        "max_usd": Decimal("10"),
        "max_parallel": 2,
        "priority": 0,
    }

    def update(conn, goal_id, only_if=None, dropped=None, **fields):
        sent.append(fields)
        before = {k: goal.get(k) for k in fields}
        if "repos" in fields and dropped is not None:
            # An issue with no task yet, held in a repo the goal no longer names.
            dropped.extend(f"github:{r}#1" for r in goal["repos"] if r not in fields["repos"])
        goal.update(fields)
        return dict(goal), before

    monkeypatch.setattr(planner_service.db, "pool", lambda url=None: Pool())
    monkeypatch.setattr(store, "update", update)
    # Read by the look for another goal that watches a new label (watch.refuse_change): this goal watches none.
    monkeypatch.setattr(store, "get", lambda conn, goal_id: dict(goal))
    read_without_a_database(monkeypatch)
    events = Events()
    app = create_app(events, None, None, operator_keys={"op-key": "dave"}, service_keys={}, sweep_seconds=0)
    with TestClient(app) as client:
        yield client, sent, events


def test_a_patch_sends_only_the_fields_given_and_clears_those_sent_as_null(patched):
    client, sent, events = patched

    assert client.patch("/v1/goals/g-1", json={"max_usd": None}, headers=OPERATOR).status_code == 200
    assert client.patch("/v1/goals/g-1", json={"label": None}, headers=OPERATOR).status_code == 200
    assert client.patch("/v1/goals/g-1", json={"title": None, "priority": 3}, headers=OPERATOR).status_code == 200

    assert sent == [{"max_usd": None}, {"label": None}, {"priority": 3}]
    changes = [p["changes"] for t, p in events.events if t == "goal_changed"]
    assert changes[0] == {"max_usd": {"from": "10", "to": None}}


def test_a_patch_takes_a_label_and_registered_repos_by_their_registry_names(patched):
    client, sent, _ = patched
    other = "davecthomas/ai-api-unified"

    changed = client.patch(
        "/v1/goals/g-1", json={"label": "mh:next", "repos": [REPO, other.upper(), other]}, headers=OPERATOR
    )

    assert changed.status_code == 200, changed.text
    assert sent == [{"label": "mh:next", "repos": [REPO, other]}]


def test_a_change_of_repos_records_each_issue_it_let_go(patched):
    client, _, events = patched
    other = "davecthomas/ai-api-unified"

    assert client.patch("/v1/goals/g-1", json={"repos": [other]}, headers=OPERATOR).status_code == 200

    assert ("issue_dropped", {"ref": f"github:{REPO}#1", "goal_id": "g-1"}) in events.events


async def test_a_sweep_makes_no_task_for_a_picked_issue_outside_the_goals_repos(monkeypatch):
    other = "davecthomas/ai-api-unified"
    links = [
        {"ref": f"github:{other}#5", "repo": other, "task_id": None, "refused_reason": None, "state": "open"},
        {"ref": f"github:{REPO}#6", "repo": REPO, "task_id": None, "refused_reason": None, "state": "open"},
    ]
    read: list[str] = []
    taken: list[str] = []

    class Tracker:
        async def read(self, ref):
            read.append(ref)
            return SimpleNamespace(ref=ref, state="open", repo=REPO)

    async def take_in(goal, issue, *args):
        taken.append(issue.ref)

    monkeypatch.setattr(sweep, "_links", lambda goal_id: links)
    monkeypatch.setattr(sweep, "_take_in", take_in)
    goal = {"id": "g-1", "repos": [REPO.upper()]}

    await sweep._take_in_added(goal, set(), Tracker(), None, None, sweep.SweepResult("g-1"), {})

    assert read == taken == [f"github:{REPO}#6"]


async def test_a_sweep_reads_each_added_issue_as_its_tracker_gives_it(monkeypatch):
    """The repo Muxxy gave an issue whose tracker names none is put in where every issue is taken in
    (sweep._take_in_one, through issue_repo.given), so a label's issue and one added by key work the same way.
    tests/planner/test_issue_repo.py and test_label_watch.py show the task made in that repo."""
    other = "davecthomas/ai-api-unified"
    open_link = {"task_id": None, "refused_reason": None, "state": "open"}
    links = [
        {**open_link, "ref": "jira:PICK-1", "repo": other, "repo_reason": "It changes the client."},
        {**open_link, "ref": "jira:PICK-2", "repo": REPO, "repo_reason": None},
    ]
    taken: list[tuple[str, str]] = []

    class Tracker:
        async def read(self, ref):
            # A goal with two repos: Jira cannot tell which the issue is for.
            return Issue(ref=ref, repo="", number=1, title="t", body="", labels=[], state="open")

    async def take_in(goal, issue, *args):
        taken.append((issue.ref, issue.repo))

    monkeypatch.setattr(sweep, "_links", lambda goal_id: links)
    monkeypatch.setattr(sweep, "_take_in", take_in)

    await sweep._take_in_added(
        {"id": "g-1", "repos": [REPO, other]}, set(), Tracker(), None, None, sweep.SweepResult("g-1"), {}
    )

    assert taken == [("jira:PICK-1", ""), ("jira:PICK-2", "")]


@pytest.mark.parametrize(
    ("body", "names"),
    [
        ({"repos": []}, "repo"),
        ({"repos": [REPO, "o/unknown"]}, "o/unknown"),
        ({"label": ""}, "label"),
        ({"max_usd": "0"}, "max_usd"),
        ({"max_parallel": 0}, "max_parallel"),
    ],
)
def test_a_patch_the_planner_refuses_reaches_no_store(patched, body, names):
    client, sent, _ = patched
    refused = client.patch("/v1/goals/g-1", json=body, headers=OPERATOR)
    assert refused.status_code == 422 and names in str(refused.json()["detail"])
    assert sent == []


def test_a_patch_with_adversarial_review_saves_it_apart_from_the_store(patched, monkeypatch):
    client, sent, _ = patched
    saved: list[tuple[str, bool]] = []
    monkeypatch.setattr(planner_service.plan_review, "set_enabled", lambda goal_id, on: saved.append((goal_id, on)))

    both = client.patch("/v1/goals/g-1", json={"adversarial_review": True, "priority": 2}, headers=OPERATOR)
    alone = client.patch("/v1/goals/g-1", json={"adversarial_review": False}, headers=OPERATOR)

    assert both.status_code == alone.status_code == 200
    assert saved == [("g-1", True), ("g-1", False)]
    assert sent == [{"priority": 2}]


def test_a_patch_without_adversarial_review_does_not_save_it(patched, monkeypatch):
    client, _, _ = patched
    saved: list[tuple[str, bool]] = []
    monkeypatch.setattr(planner_service.plan_review, "set_enabled", lambda goal_id, on: saved.append((goal_id, on)))

    assert client.patch("/v1/goals/g-1", json={"priority": 1}, headers=OPERATOR).status_code == 200
    assert client.patch("/v1/goals/g-1", json={"adversarial_review": None}, headers=OPERATOR).status_code == 200

    assert saved == []
