"""A former Muxxy dev's change to Muxxy's own repo is never pushed and never merged (run_service/repo_holder.py), by
anyone, whatever the run was started with."""

import uuid

import pytest
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from meta_harness import code_hosts, db, migrations, owners
from meta_harness.planner import muxxy_devs
from meta_harness.run_service import activities, repo_holder
from meta_harness.run_service.errors_interceptor import as_activity
from meta_harness.run_service.shared import MergeRequest, PublishRequest
from meta_harness.supervisor import failures

import goal_rows

pytestmark = pytest.mark.db

OWN = "acme/muxxy"
ROOT, PAT, ANA, GONE = "root@example.com", "pat@example.com", "ana@example.com", "gone@example.com"


@pytest.fixture
def people(monkeypatch):
    """A sysadmin, a Muxxy dev, a user and a deprovisioned Muxxy dev, on a deployment whose own repo is acme/muxxy."""
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: OWN)
    with db.connect(autocommit=True) as conn:
        migrations.apply(conn)
        conn.execute("DELETE FROM planner.console_user")
        for email, role, dev, status in (
            (ROOT, "admin", False, "active"),
            (PAT, "user", True, "active"),
            (ANA, "user", False, "active"),
            (GONE, "user", True, "deprovisioned"),
        ):
            conn.execute(
                "INSERT INTO planner.console_user (email, role, muxxy_dev, status, invited_by) "
                "VALUES (%s, %s, %s, %s, 'x')",
                (email, role, dev, status),
            )


def _goal(owner: str) -> str:
    with db.connect(autocommit=True) as conn:
        return goal_rows.insert(conn, owner, repos=[OWN])


def _task_of(goal_id: str) -> str:
    task_id = f"t-{uuid.uuid4().hex[:12]}"
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, description, "
            "acceptance_checks, status) VALUES (%s, 'planner', %s, %s, 'code', %s, 2, 't', 'd', '[]', 'running')",
            (task_id, task_id, OWN, goal_id),
        )
    return task_id


@pytest.mark.parametrize(("owner", "holds"), [(ROOT, True), (PAT, True), (owners.SYSTEM, True), (ANA, False), (GONE, False)])  # fmt: skip
async def test_only_a_goal_whose_owner_may_hold_muxxys_repo_pushes_or_merges_there(people, owner, holds):
    goal = _goal(owner)
    for goal_id, task_id in ((goal, ""), ("", _task_of(goal))):
        if holds:
            await repo_holder.check(goal_id, task_id, "Acme/Muxxy", repo_holder.PUSHED)
            continue
        with pytest.raises(repo_holder.NotHeld, match="nothing was merged: the owner of this task's goal is not a"):
            await repo_holder.check(goal_id, task_id, "Acme/Muxxy", repo_holder.MERGED)
        await repo_holder.check(goal_id, task_id, "acme/api", repo_holder.PUSHED)


async def test_a_task_of_no_goal_passes_and_a_goal_that_is_not_there_does_not(people):
    await repo_holder.check("", "", OWN, repo_holder.PUSHED)
    await repo_holder.check("", "t-none", OWN, repo_holder.PUSHED)
    with pytest.raises(repo_holder.NotHeld):
        await repo_holder.check("g-none", "", OWN, repo_holder.PUSHED)


async def test_a_task_names_its_own_goal_whatever_the_request_says(people):
    task = _task_of(_goal(ANA))
    with pytest.raises(repo_holder.NotHeld):
        await repo_holder.check(_goal(PAT), task, OWN, repo_holder.MERGED)


def _publish(goal_id: str) -> PublishRequest:
    return PublishRequest(
        run_id="run-1", repo=OWN, ticket="", title="Fix it", candidate="harness:pi/x:y", summary="Fixed.",
        spent_usd="0.10", task_id="", goal_id=goal_id,
    )  # fmt: skip


async def test_the_role_taken_away_while_the_task_runs_stops_its_push(people, monkeypatch):
    pushed: list[str] = []

    async def publish(self: code_hosts.GitHub, **kwargs: object) -> None:
        pushed.append(str(kwargs["repo"]))

    monkeypatch.setattr(code_hosts.GitHub, "publish", publish)
    goal = _goal(PAT)
    await ActivityEnvironment().run(activities.publish, _publish(goal))
    assert pushed == [OWN], "a Muxxy dev's change is pushed"
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.console_user SET muxxy_dev = false WHERE email = %s", (PAT,))

    with pytest.raises(repo_holder.NotHeld, match="nothing was pushed"):
        await ActivityEnvironment().run(activities.publish, _publish(goal))
    assert pushed == [OWN]


@pytest.mark.parametrize("by_operator", [False, True])
async def test_the_role_taken_away_between_the_approval_and_the_merge_stops_the_merge(people, monkeypatch, by_operator):
    """Whoever asks for the merge: the goal's own, the Task Manager or the sysadmin's press."""
    merged: list[int] = []

    async def merge(self: code_hosts.GitHub, repo: str, number: int, head: str, *args: object, **kwargs: object):  # noqa: ANN202
        merged.append(number)
        return "merged", "m1", head, ""

    async def files(self: code_hosts.GitHub, repo: str, number: int) -> list[dict]:
        return [{"path": "src/app.py", "previous_path": None}]

    monkeypatch.setattr(code_hosts.GitHub, "merge_pull_request", merge)
    monkeypatch.setattr(code_hosts.GitHub, "pull_request_files", files)
    monkeypatch.setattr(activities.events, "emit", lambda *args, **kwargs: None)
    goal = _goal(PAT)
    request = MergeRequest(
        task_id=_task_of(goal), repo=OWN, pr_url=f"https://github.com/{OWN}/pull/7", branch="mh/t-1", base="main",
        head_sha="abc", goal_id=goal, asked_for=True, by_operator=by_operator,
    )  # fmt: skip
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.console_user SET muxxy_dev = false WHERE email = %s", (PAT,))
    with pytest.raises(repo_holder.NotHeld, match="nothing was merged"):
        await ActivityEnvironment().run(activities.merge_pr, request)
    assert merged == []

    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.console_user SET muxxy_dev = true WHERE email = %s", (PAT,))
    assert (await ActivityEnvironment().run(activities.merge_pr, request)).state == "merged" and merged == [7]


def test_the_refusal_is_not_tried_again_and_only_a_sysadmin_lifts_it():
    left = as_activity(repo_holder.NotHeld("nothing was pushed"))
    assert isinstance(left, ApplicationError) and left.non_retryable and left.type == "NotAMuxxyDev"
    assert failures.CAUSES[left.type].lift == failures.PERSON and left.type in failures.PERSON_LIFTS
