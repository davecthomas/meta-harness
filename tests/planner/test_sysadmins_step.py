"""What a stopped task waits for that only a sysadmin gives (planner/actions.py for_sysadmin): what the GitHub App
lacks, and a step on GitHub's own pages for a goal whose owner has no access there. Each sysadmin is asked, whoever
owns the goal. The owner is asked nothing, and reads that a sysadmin has the next step. No test calls GitHub."""

import json

import pytest
from fastapi.testclient import TestClient

from meta_harness import acting, db, work
from meta_harness.planner import activity, needs, store
from meta_harness.planner.service import create_app
from meta_harness.supervisor import rules
from meta_harness.supervisor.rules import Decision, Facts, decide

from .test_app_permission_need import PAGE, end_goals
from .test_dev_app_access import ANA, OTHER, PAT, ROOT, as_person, goal_of, team  # noqa: F401
from .test_github_connection import configured  # noqa: F401
from .test_muxxy_devs import OWN
from .test_planner import OPERATOR, Events, FakeTasks, FakeTracker, _no_title, _number, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db

INSTALL = "https://github.com/organizations/acme/settings/apps/muxxy/installations"
PR = f"https://github.com/{OWN}/pull/7"


@pytest.fixture(autouse=True)
def the_app(team, monkeypatch):  # noqa: F811
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.issue_link SET held_kind = NULL, held_reason = NULL WHERE held_kind = 'access'")
    monkeypatch.setattr(needs, "app_page", lambda goal: "" if acting.of(goal) else PAGE)
    yield
    work.Work.from_request(None).begin()
    end_goals()


@pytest.fixture
def tasks() -> FakeTasks:
    return FakeTasks()


@pytest.fixture
def client(team, tasks):  # noqa: F811
    app = create_app(
        Events(), FakeTracker(), tasks, operator_keys={"op-key": ROOT}, service_keys={"svc": "console"},
        sweep_seconds=0, titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as made:
        yield made


def _decided(cause: str, owner_on_github: bool = False) -> tuple[str, str | None, Decision]:
    """What the Task Manager finds of a task in this state: its status, its pull request and the decision."""
    if cause == "merge blocked":
        facts = Facts(
            status="ready",
            pull="open",
            goal="active",
            mergeable="blocked",
            auto_merge=True,
            owner_on_github=owner_on_github,
        )
        return "ready", PR, decide(facts)
    if cause == "canceled":
        return (
            "canceled",
            PR,
            decide(Facts(status="canceled", pull="open", goal="active", owner_on_github=owner_on_github)),
        )
    return "failed", None, decide(Facts(status="failed", goal="active", permission=cause))


RECORDED = {"github_app_permission": "GrantMissing", "github_app": "RepoNotInstalled", "model_key": "NoModelKey"}


def _stopped(tasks, owner: str, repo: str, cause: str, acts_as: str | None = "", looked: bool = True) -> tuple:
    """A goal of this owner whose one task stopped, and the task. acts_as: "" for its owner, None for the App. looked:
    whether the Task Manager has looked at it."""
    goal = goal_of(owner, [repo])
    ref = f"github:{repo}#{_number()}"
    status, pr_url, decision = _decided(cause)
    task = tasks.create(external_ref=ref, repo=repo, goal_id=goal["id"], title="Fix the merge", task_type="bug", description="x")  # fmt: skip
    task.update(status=status, pr_url=pr_url, name="Fix the merge")
    if cause in RECORDED:
        task.update(reason_kind="run_error", reason_facts={"cause": RECORDED[cause]}, status_reason="it stopped")
    if looked:
        task["standing"] = {
            "owner": decision.owner, "situation": decision.situation, "reason": decision.reason, "ask": decision.ask,
            "moves": list(decision.moves), "since": "2026-12-21T00:00:00+00:00",
        }  # fmt: skip
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.goal SET status = 'active', plan_approved_at = now(), acts_as = %s WHERE id = %s",
            (owner if acts_as == "" else acts_as, goal["id"]),
        )
        store.add_refs(conn, goal["id"], [(ref, repo)])
        conn.execute("UPDATE planner.issue_link SET task_id = %s WHERE ref = %s", (task["id"], ref))
    return goal["id"], task


def _asked(client, who: str, role: str = "user") -> list[dict]:
    return client.get("/v1/needs", headers=as_person(who, role)).json()["needs"]


@pytest.mark.parametrize("looked", [True, False])
@pytest.mark.parametrize(
    "cause, page, asks",
    [("github_app_permission", PAGE, "Give a GitHub permission"), ("github_app", INSTALL, "Open the GitHub App")],
)
def test_what_the_app_lacks_for_a_devs_task_is_asked_of_a_sysadmin_with_its_page(
    client, tasks, cause, page, asks, looked
):
    goal, task = _stopped(tasks, PAT, OWN, cause, looked=looked)

    assert [n for n in _asked(client, PAT, "muxxy_dev") if n["goal_id"] == goal] == []
    read = client.get(f"/v1/goals/{goal}", headers=as_person(PAT, "muxxy_dev")).json()
    if looked:
        assert read["standing"]["state"] == "waits_sysadmin"
        assert read["standing"]["said"]["text"] == (
            "It waits for a sysadmin to give the GitHub App what a task needs. Retry the task after that."
        )
    for path in (f"/v1/goals/{goal}", f"/v1/goals/{goal}/issues", f"/v1/goals/{goal}/unstick", "/v1/goals"):
        answer = client.get(path, headers=as_person(PAT, "muxxy_dev"))
        assert answer.status_code == 200 and "settings/apps" not in json.dumps(answer.json()), path

    [need] = [n for n in _asked(client, ROOT, "admin") if n["goal_id"] == goal]
    assert (need["action"], need["link"], need["asks"], need["task_id"]) == ("grant_github", page, asks, task["id"])
    assert "Fix the merge" in need["what"] and "GitHub App" in need["what"]
    theirs = client.get(f"/v1/goals/{goal}", headers=as_person(ROOT, "admin")).json()["standing"]
    # Before the Task Manager has looked, the goal says it moves, as for any stop.
    assert theirs["state"] == ("needs_you" if looked else "moving")


@pytest.mark.parametrize("cause", ["merge blocked", "canceled"])
def test_a_step_on_github_for_a_devs_pull_request_is_asked_of_a_sysadmin(client, tasks, cause):
    goal, task = _stopped(tasks, PAT, OWN, cause)
    assert [n for n in _asked(client, PAT, "muxxy_dev") if n["goal_id"] == goal] == []
    read = client.get(f"/v1/goals/{goal}", headers=as_person(PAT, "muxxy_dev")).json()
    assert read["standing"]["said"]["text"] == (
        "It waits for a sysadmin's step on a pull request. The task's page says which step."
    )
    [need] = [n for n in _asked(client, ROOT, "admin") if n["goal_id"] == goal]
    assert (need["action"], need["task_id"], need["given_by"]) == ("open_task", task["id"], "sysadmin")
    assert "waits for a sysadmin" in need["what"] and "link" not in need


def test_another_users_task_that_works_as_the_app_asks_each_sysadmin_and_not_its_owner(client, tasks):  # noqa: F811
    """No sysadmin's list holds another user's goal, so without this nobody would be asked."""
    goal, task = _stopped(tasks, ANA, OTHER, "github_app_permission", acts_as=None)
    paused, _ = _stopped(tasks, ANA, OTHER, "github_app_permission", acts_as=None)
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET status = 'paused' WHERE id = %s", (paused,))
    assert [n for n in _asked(client, ANA) if n["goal_id"] in (goal, paused)] == []
    [need] = [n for n in _asked(client, ROOT, "admin") if n["action"] == "grant_github"]
    assert (need["goal_id"], need["task_id"], need["link"]) == (goal, task["id"], PAGE), (
        "and a paused goal asks nothing"
    )
    assert client.get(f"/v1/goals/{goal}", headers=as_person(ANA)).json()["standing"]["state"] == "waits_sysadmin"
    # Work that names nobody, such as the planner's watch, reads the need, so its change is told.
    assert goal in [n["goal_id"] for n in client.get("/v1/needs", headers=OPERATOR).json()["needs"]]


def test_what_is_the_owners_own_is_still_asked_of_them(client, tasks):  # noqa: F811
    """A model key is the owner's, and a goal that uses its owner's connection now needs nothing of the App."""
    key, _ = _stopped(tasks, PAT, OWN, "model_key")
    hers, _ = _stopped(tasks, ANA, OTHER, "github_app_permission")
    assert key in [n["goal_id"] for n in _asked(client, PAT, "muxxy_dev")]
    assert hers in [n["goal_id"] for n in _asked(client, ANA)]
    assert [n for n in _asked(client, ROOT, "admin") if n["goal_id"] in (key, hers)] == []


def test_what_waits_for_a_sysadmin_costs_the_list_no_read_of_the_task_api(client, tasks, monkeypatch):  # noqa: F811
    """Whoever reads the list, it reads once what a person has, once what an outside system has, and once the tasks of
    the goals of theirs, together (needs._tasks_of). A goal outside a sysadmin's list that waits for one adds
    nothing."""
    dev_goal, _ = _stopped(tasks, PAT, OWN, "github_app_permission")
    outside, _ = _stopped(tasks, ANA, OTHER, "github_app_permission", acts_as=None)
    read: list[str] = []
    named: list[str] = []
    for name in ("page", "list", "held_by", "of_goals"):
        real = getattr(tasks, name)

        def counted(*args: object, _real=real, _name=name, **more: object) -> object:  # noqa: ANN001
            if _name == "of_goals":
                named.extend(args[0])
            read.append(
                f"held by {args[0]}" if _name == "held_by" else f"the tasks of {args[0 if _name == 'of_goals' else 1]}"
            )
            return _real(*args, **more)

        monkeypatch.setattr(tasks, name, counted)
    for who, role, theirs, other in (
        (ROOT, "admin", dev_goal, outside),
        (PAT, "muxxy_dev", dev_goal, outside),
        (ANA, "user", outside, dev_goal),
    ):
        read.clear()
        named.clear()
        asked = _asked(client, who, role)
        assert len(read) == len(set(read)), f"{who}: nothing is read twice"
        assert {one for one in read if one.startswith("held")} == {"held by operator", "held by outside"}
        assert len([one for one in read if one.startswith("the tasks")]) == 1, f"{who}: one read of the goals' tasks"
        assert theirs in named and other not in named, who
        assert (outside in [need["goal_id"] for need in asked]) == (who == ROOT)


def test_the_rest_of_the_list_is_served_while_the_tasks_cannot_be_read(client, tasks, monkeypatch):  # noqa: F811
    goal, _ = _stopped(tasks, PAT, OWN, "github_app_permission")

    def fails(owner: str) -> list[dict]:
        raise RuntimeError("the task service does not answer")

    monkeypatch.setattr(tasks, "held_by", fails)
    assert goal in [n["goal_id"] for n in _asked(client, ROOT, "admin")]


def test_a_devs_pull_request_waits_on_the_sysadmin_in_the_activity_list_and_not_on_the_dev(team):  # noqa: F811
    _, pr_url, decision = _decided("merge blocked")
    task = {"status": "ready", "pr_url": pr_url, "standing": {"owner": "operator", "situation": decision.situation}}
    for who, state in ((PAT, "in_review"), (ROOT, "waiting"), (None, "waiting")):
        with work.Work.as_user(who, "admin" if who == ROOT else "muxxy_dev").run():
            assert activity.pr_state(task, []) == state, who


def test_every_step_only_a_sysadmin_takes_is_a_persons_in_the_task_managers_rules():
    assert {_decided(cause)[2].situation for cause in ("github_app", "github_app_permission", "merge blocked", "canceled")} == set(rules.FOR_SYSADMIN)  # fmt: skip
    for cause in ("merge blocked", "canceled"):
        theirs = _decided(cause, owner_on_github=True)[2]
        assert theirs.situation not in rules.FOR_SYSADMIN and "sysadmin" not in theirs.ask
        assert "waits for a sysadmin" in _decided(cause)[2].ask
