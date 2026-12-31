"""The Self-healing system: New goal's card starts the goal that watches System health's label and fixes each
issue it files (planner/self_healing.py)."""

import asyncio
import dataclasses
from collections.abc import Iterator
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, owners, work
from meta_harness.config import kinds as config_kinds
from meta_harness.config import store as config_store
from meta_harness.health import decisions, rules
from meta_harness.health import settings as health_settings
from meta_harness.planner import goal_types, label_watch, reach, repo_pick, self_healing, store, watch
from meta_harness.planner.service import create_app
from meta_harness.trackers import Trackers
from meta_harness.trackers import registry as tracker_registry

from .test_goal_tracker import FakeGitHub, FakeJira
from .test_goal_types import agrees
from .test_label_watch import Tracker
from .test_planner import REPO, Events, FakeTasks, _label, _no_title, _number, migrated, registry  # noqa: F401
from .test_planner import look_ended, looks

pytestmark = pytest.mark.db

LABEL = health_settings.LABEL
ROOT = {"Authorization": "Bearer svc", "X-MH-Actor": "root@example.com", "X-MH-Role": "admin"}
ANA = {"Authorization": "Bearer svc", "X-MH-Actor": "ana@example.com", "X-MH-Role": "user"}
CARD = {"watch": {"preset": "self_healing"}, "max_usd": "60", "autonomy": "full"}
HEALTH = health_settings.Settings(
    suggestions=True, file_issues="ask", tracker="jira", project="VL", issue_type="Bug",
    assignee="acct-1", repo=REPO, lines=rules.Lines(),
)  # fmt: skip


def _stop_every_watch_of_the_label() -> None:
    """No other test's goal watches the label: one Self-healing system goal at a time is the rule under test."""
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.goal SET status = 'canceled' WHERE lower(label) = %s AND status = ANY(%s)",
            (LABEL, list(store.OPEN_GOAL_STATUSES)),
        )


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    _stop_every_watch_of_the_label()
    yield
    _stop_every_watch_of_the_label()


@pytest.fixture(autouse=True)
def budgets_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config_store, "budget_policy", lambda fresh=False: "block")


@pytest.fixture
def health(monkeypatch: pytest.MonkeyPatch) -> dict[str, health_settings.Settings]:
    """System health's settings, which a test may change: Jira, project VL, Muxxy's own repo."""
    held = {"now": HEALTH}
    monkeypatch.setattr(health_settings, "current", lambda: held["now"])
    return held


@pytest.fixture
def jira_world(monkeypatch: pytest.MonkeyPatch, health) -> Iterator[tuple[TestClient, FakeTasks]]:
    """A planner with GitHub and Jira set up, as a deployment that files System health's issues in Jira has."""
    document = {"default": "github", "trackers": {"github": {}, "jira": {"site": "https://example.atlassian.net"}}}
    monkeypatch.setattr(tracker_registry, "document", lambda: document)
    tasks = FakeTasks()
    app = create_app(
        Events(), Trackers([FakeGitHub(), FakeJira()]), tasks, operator_keys={"op-key": "dave"},
        service_keys={"svc": "console"}, sweep_seconds=0, titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        yield client, tasks
    work.Work.from_request(None).begin()


def _started(client: TestClient, **more) -> dict:
    """The Self-healing system goal, once the look it starts with has ended."""
    before = looks()
    made = client.post("/v1/goals", json={**CARD, **more}, headers=ROOT)
    assert made.status_code == 201, made.text
    look_ended(before)
    return made.json()


def test_a_sysadmin_starts_the_card_and_gets_the_systems_goal_watching_where_system_health_files(jira_world):
    client, _ = jira_world

    goal = _started(client)

    assert (goal["owner"], goal["created_by"], goal["audience"]) == (owners.SYSTEM, "root@example.com", "sysadmin")
    assert goal["label"] == LABEL and goal["watch"]["repos"] == [REPO] and goal["watch"]["stopped_at"] is None
    assert goal["tracker"] == "jira" and goal["tracker_settings"]["project"] == "VL"
    assert goal["tracker_settings"]["assignee"] == "acct-1", "the system has no tracker account of its own"
    assert goal["title"] == self_healing.TITLE and goal["statement"] == watch.statement(LABEL)
    assert (goal["status"], goal["autonomy"], Decimal(goal["max_usd"])) == ("active", "full", Decimal("60"))
    assert not goal.get("acts_as"), "it works on GitHub as the GitHub App, as System health's goals do"
    # Only a sysadmin sees it, as System health's own goals.
    assert client.get(f"/v1/goals/{goal['id']}", headers=ROOT).status_code == 200
    assert client.get(f"/v1/goals/{goal['id']}", headers=ANA).status_code == 404
    assert goal["id"] not in [g["id"] for g in client.get("/v1/goals", headers=ANA).json()["goals"]]


def test_the_cards_goal_stores_the_self_healing_type_and_never_stops_after_its_plan(jira_world):
    client, _ = jira_world

    goal = _started(client)

    with db.connect() as conn:
        kept = goal_types.stored(conn, goal["id"])
        agrees(conn, goal, str(kept.goal_type))
    assert (kept.goal_type, kept.stops_after, "plan_only" in goal) == ("self_healing", "build", False)


def test_anyone_but_a_sysadmin_is_refused_the_card(jira_world):
    client, _ = jira_world

    refused = client.post("/v1/goals", json=CARD, headers=ANA)

    assert refused.status_code == 403 and refused.json()["detail"] == self_healing.ONLY_A_SYSADMIN
    assert self_healing.watching() is None


@pytest.mark.parametrize("label", [LABEL, LABEL.upper(), f" {LABEL} "])
def test_a_plain_watch_or_any_other_goal_of_the_label_is_refused_even_for_a_sysadmin(jira_world, label):
    client, _ = jira_world
    plain = {"statement": watch.statement(label), "label": label, "max_usd": "20", "watch": {"repos": []}}
    issues = {"statement": "Fix them.", "repos": [REPO], "label": label, "start": False}

    for body in (plain, issues):
        refused = client.post("/v1/goals", json=body, headers=ROOT)
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"] == self_healing.ONLY_THE_CARD.format(label=LABEL)
    assert self_healing.watching() is None


def test_a_second_card_while_one_watches_names_the_first_and_starts_no_other(jira_world):
    client, _ = jira_world
    first = _started(client)

    second = client.post("/v1/goals", json=CARD, headers=ROOT)

    assert second.status_code == 409, second.text
    assert first["id"] in second.json()["detail"]
    with db.connect(autocommit=True) as conn:
        count = conn.execute(
            "SELECT count(*) FROM planner.goal WHERE label = %s AND status = ANY(%s)",
            (LABEL, list(store.OPEN_GOAL_STATUSES)),
        ).fetchone()[0]
    assert count == 1


def test_once_the_first_stops_watching_the_card_starts_another(jira_world):
    client, _ = jira_world
    first = _started(client)
    stopped = client.post(f"/v1/goals/{first['id']}/watch", json={"on": False}, headers=ROOT)
    assert stopped.status_code == 200, stopped.text

    assert _started(client)["id"] != first["id"]


@pytest.mark.parametrize(
    ("more", "named"),
    [
        ({"title": "Mine"}, "title"),
        ({"label": "mh:other"}, "label"),
        ({"tracker": "github"}, "tracker"),
        ({"watch": {"preset": "self_healing", "repos": [REPO]}}, "watch.repos"),
        ({"statement": "Fix whatever."}, "statement"),
        ({"priority": 3}, "priority"),
    ],
)
def test_the_card_sets_everything_but_the_budget_and_the_level(jira_world, more, named):
    client, _ = jira_world

    refused = client.post("/v1/goals", json={**CARD, **more}, headers=ROOT)

    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == self_healing.CARD_SETS.format(fields=named)


def test_the_card_still_needs_a_monthly_budget(jira_world):
    client, _ = jira_world
    refused = client.post("/v1/goals", json={"watch": {"preset": "self_healing"}, "autonomy": "standard"}, headers=ROOT)
    assert refused.status_code == 422 and refused.json()["detail"] == watch.NO_BUDGET


@pytest.mark.parametrize(
    ("changed", "says"),
    [
        ({"repo": "", "repo_missing": f"Muxxy's own repo {REPO} is not a registered repo. Register it under Repos"}, "Register it under Repos"),
        ({"project": "", "unset": ("project",)}, self_healing.NO_PLACE),
        ({"tracker": "mh", "project": ""}, self_healing.OWN_TRACKER),
    ],
)  # fmt: skip
def test_the_card_says_why_when_system_health_has_no_place_to_watch(jira_world, health, changed, says):
    client, _ = jira_world
    health["now"] = dataclasses.replace(HEALTH, **changed)

    refused = client.post("/v1/goals", json=CARD, headers=ROOT)

    assert refused.status_code == 409, refused.text
    assert says in refused.json()["detail"]


def test_a_change_to_the_goal_sets_only_its_budget_per_month_and_its_level(jira_world):
    client, _ = jira_world
    goal = _started(client)
    at = f"/v1/goals/{goal['id']}"

    changed = client.patch(at, json={"max_usd": "80", "autonomy": "standard"}, headers=ROOT)
    assert changed.status_code == 200, changed.text
    assert (Decimal(changed.json()["max_usd"]), changed.json()["autonomy"]) == (Decimal("80"), "standard")
    saved = client.post(f"{at}/change", json={"fields": {"max_usd": "90"}}, headers=ROOT)
    assert saved.status_code == 200, saved.text

    for send, path, body, named in (
        (client.patch, at, {"label": "mh:other"}, "label"),
        (client.patch, at, {"title": "Mine"}, "title"),
        (client.patch, at, {"adversarial_review": True}, "adversarial_review"),
        (client.post, f"{at}/change", {"fields": {"priority": 2}}, "priority"),
        (client.post, f"{at}/change", {"text": "Do it another way."}, "text"),
    ):
        refused = send(path, json=body, headers=ROOT)
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"] == self_healing.GOAL_CHANGES.format(fields=named)


def test_no_other_goal_may_change_to_the_label(jira_world):
    client, _ = jira_world
    made = client.post(
        "/v1/goals", json={"statement": "Fix them.", "repos": [REPO], "label": _label(), "start": False}, headers=ROOT
    )
    assert made.status_code == 201, made.text

    refused = client.patch(f"/v1/goals/{made.json()['id']}", json={"label": LABEL}, headers=ROOT)

    assert refused.status_code == 422 and refused.json()["detail"] == self_healing.ONLY_THE_CARD.format(label=LABEL)


def test_the_fixing_read_shows_the_open_goal_or_none(jira_world):
    client, tasks = jira_world
    nothing = client.get("/v1/sysadmin/self-healing", headers=ROOT)
    assert nothing.status_code == 200, nothing.text
    assert nothing.json() == {
        "label": LABEL, "title": self_healing.TITLE, "tracker": "jira", "project": "VL", "repo": REPO, "goal": None,
    }  # fmt: skip
    goal = _started(client)
    for status, task_type, parent in (
        ("running", "bug", None),
        ("ready", "bug", None),
        ("queued", "plan", None),
        ("running", "review", "t-parent"),
        ("closed", "bug", None),
        ("failed", "bug", None),
    ):
        made = tasks.create(
            goal_id=goal["id"], external_ref=f"x:{_number()}", task_type=task_type, parent_task_id=parent
        )
        tasks.tasks[made["id"]]["status"] = status
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET spent_usd = 42.1 WHERE id = %s", (goal["id"],))

    shown = client.get("/v1/sysadmin/self-healing", headers=ROOT).json()["goal"]

    assert shown == {
        "id": goal["id"], "title": self_healing.TITLE, "status": "active", "autonomy": "full", "in_progress": 2,
        "spent_usd": "42.10", "max_usd": "60.00",
    }  # fmt: skip
    assert client.get("/v1/sysadmin/self-healing", headers=ANA).status_code == 403


@pytest.fixture
def settings_kept(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """System health's saved settings as they were before the test, put back after it: other tests read them. The
    kind's own check reads the trackers set up in the database, which these tests leave alone."""
    kind = config_kinds.KINDS["system_health"]
    monkeypatch.setitem(config_kinds.KINDS, "system_health", dataclasses.replace(kind, check=lambda doc, others: []))
    with db.connect(autocommit=True) as conn:
        was = config_store.active(conn, "system_health")["version"]
    yield
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE config.active SET version = %s WHERE kind = 'system_health'", (was,))


def test_system_healths_tracker_and_project_stay_while_the_goal_watches(jira_world, settings_kept):
    client, _ = jira_world
    kept = {**health_settings.shipped(), "tracker": "jira", "project": "VL"}
    elsewhere = client.put("/v1/config/system_health", json={"document": {**kept, "project": "OPS"}}, headers=ROOT)
    assert elsewhere.status_code == 200, elsewhere.text
    assert client.put("/v1/config/system_health", json={"document": kept}, headers=ROOT).status_code == 200
    goal = _started(client)
    refusal = [self_healing.KEPT.format(title=self_healing.TITLE)]

    for moved in ({**kept, "project": "OPS"}, {**kept, "tracker": "github", "project": ""}):
        refused = client.put("/v1/config/system_health", json={"document": moved}, headers=ROOT)
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"]["reasons"] == refusal
    other = {**kept, "file_issues": "automatic"}
    assert client.put("/v1/config/system_health", json={"document": other}, headers=ROOT).status_code == 200
    # A rollback to a version that files elsewhere is a save of it, and is refused the same way.
    back = {"version": elsewhere.json()["version"]}
    rolled = client.post("/v1/config/system_health/rollback", json=back, headers=ROOT)
    assert rolled.status_code == 422 and rolled.json()["detail"]["reasons"] == refusal

    stopped = client.post(f"/v1/goals/{goal['id']}/watch", json={"on": False}, headers=ROOT)
    assert stopped.status_code == 200, stopped.text
    moved = client.put("/v1/config/system_health", json={"document": {**kept, "project": "OPS"}}, headers=ROOT)
    assert moved.status_code == 200, moved.text


def test_an_issue_system_health_files_lands_in_muxxys_own_repo_with_no_model_call(health, monkeypatch):
    """The goal is the system's, so no person's GitHub connection says where it may push: the registered repos do,
    and the issue's `Repo:` line names Muxxy's own."""
    health["now"] = dataclasses.replace(HEALTH, tracker="github", project="")
    tracker, tasks = Tracker(), FakeTasks()

    async def no_model(*args, **kwargs):
        raise AssertionError("no model is asked where System health's issue goes")

    async def no_connection(*args, **kwargs):
        raise AssertionError("no person's GitHub connection is read for the system's goal")

    monkeypatch.setattr(repo_pick, "place", no_model)
    monkeypatch.setattr(reach, "offered", no_connection)
    monkeypatch.setattr(store, "plan_covers", lambda conn, goal_id, ref, seen=frozenset(): True)
    app = create_app(
        Events(), tracker, tasks, operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        goal = _started(client)
        ref = tracker.jira(f"VL-{_number()}", LABEL, body=f"The planner logged an error.\n\nRepo: {REPO}\n")

        asyncio.run(label_watch.turn(app.state.label_watch))

        with db.session(autocommit=True) as conn:
            assert store.link(conn, ref)["repo"] == REPO
            assert store.get(conn, goal["id"])["repos"] == [REPO]
    work.Work.from_request(None).begin()


def test_after_the_switch_a_label_alone_cannot_start_a_repair(health: dict) -> None:
    health["now"] = dataclasses.replace(HEALTH, tracker="github", project="")
    tracker, tasks = Tracker(), FakeTasks()
    app = create_app(
        Events(), tracker, tasks, operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0, titler=_no_title
    )
    with TestClient(app) as client, db.session(autocommit=True) as conn:
        _started(client)
        ref = tracker.jira(f"VL-{_number()}", LABEL, body=f"Repo: {REPO}\n")
        conn.execute("UPDATE planner.health_generation SET live=%s", (decisions.GENERATION,))
        try:
            asyncio.run(label_watch.turn(app.state.label_watch))
            assert store.link(conn, ref) is None
        finally:
            conn.execute("UPDATE planner.health_generation SET live='legacy'")
            work.Work.from_request(None).begin()


def test_the_label_field_offers_every_label_but_system_healths(health):
    tracker = Tracker()
    tracker.add(REPO, _number(), labels=[LABEL, "bug"])
    tracker.add(REPO, _number(), labels=[LABEL.upper()])
    app = create_app(
        Events(), tracker, FakeTasks(), operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        listed = client.get(f"/v1/labels?repo={REPO}", headers=ROOT)
    work.Work.from_request(None).begin()

    assert listed.status_code == 200, listed.text
    assert [entry["label"] for entry in listed.json()["labels"]] == ["bug"]
