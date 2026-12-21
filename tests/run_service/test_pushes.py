"""Which commits on a pull request are Muxxy's own (tasks/pushes.py): what each push built on, as the clone that made it
knows (code_hosts/github.py _built_on), and what the kept pushes lead to."""

import asyncio
from pathlib import Path

import pytest
from temporalio.testing import ActivityEnvironment

from meta_harness import code_hosts
from meta_harness.run_service import activities, base_activities, change_gate
from meta_harness.run_service.shared import BaseRequest, PublishRequest
from meta_harness.tasks import pushes

from tests.muxxy_change import OWN, READ, world  # noqa: F401
from tests.planner.test_planner import migrated  # noqa: F401
from tests.planner.test_trust import people  # noqa: F401

from .test_code_host import _git, origin  # noqa: F401


async def _run(host: Path, at: Path, text: str, branch: str = "", push: str = "mh/task", merge_base: str = ""):
    """One run of Muxxy's: a clone of the branch, a change, and its push. Returns what was published."""
    workspace, git_dir = at / "workspace", at / "git"
    await code_hosts.of().clone(str(host), workspace, git_dir, branch=branch, merge_base=merge_base)
    (workspace / "hello.txt").write_text(text)
    return await _publish(host, at, push)


async def _publish(host: Path, at: Path, push: str = "mh/task"):
    return await code_hosts.of().publish(
        repo=str(host), workspace=at / "workspace", git_dir=at / "git", branch=push, title="t", body="b",
        commit_message="m", pr_record=at / "pull-request.md",
    )  # fmt: skip


def _someone_pushes(host: Path, at: Path, branch: str, text: str, name: str = "hello.txt") -> str:
    """A commit pushed to the branch by hand, which says it is Muxxy's."""
    _git("clone", "--quiet", "--branch", branch, str(host), str(at), cwd=host.parent)
    (at / name).write_text(text)
    _git("add", ".", cwd=at)
    _git("-c", "user.name=Muxxy", "-c", "user.email=muxxy@example.com", "commit", "--quiet", "-m", "m", cwd=at)
    _git("push", "--quiet", "origin", branch, cwd=at)
    return _git("rev-parse", "HEAD", cwd=at)


async def test_a_push_knows_the_commit_it_built_on(origin: Path, tmp_path: Path):  # noqa: F811
    first = await _run(origin, tmp_path / "r1", "one\n")
    assert first.before == "", "a new branch starts from the base"
    fix = await _run(origin, tmp_path / "r2", "two\n", branch="mh/task")
    assert fix.before == first.commit
    # The push was made and its record was not: the activity's next try says the same.
    again = await _publish(origin, tmp_path / "r2")
    assert (again.commit, again.before) == (fix.commit, first.commit)

    theirs = _someone_pushes(origin, tmp_path / "by-hand", "mh/task", "theirs\n")
    onto = await _run(origin, tmp_path / "r3", "three\n", branch="mh/task")
    assert onto.before == theirs, "a commit that says it is Muxxy's is someone else's all the same"


async def test_a_conflict_muxxy_resolved_was_built_on_the_branch(origin: Path, tmp_path: Path):  # noqa: F811
    first = await _run(origin, tmp_path / "r1", "one\n")
    _someone_pushes(origin, tmp_path / "main", "main", "the base moved\n")
    fix = await _run(origin, tmp_path / "r2", "both\n", branch="mh/task", merge_base="main")
    assert fix.before == first.commit
    assert len(_git("rev-list", "--parents", "-1", fix.commit, cwd=origin).split()) == 3, "a merge of the two"


async def test_a_new_branch_that_starts_from_someone_elses_work_says_so(origin: Path, tmp_path: Path):  # noqa: F811
    await _run(origin, tmp_path / "r1", "one\n", push="mh/theirs")
    _someone_pushes(origin, tmp_path / "by-hand", "mh/theirs", "theirs\n")
    taken = await _run(origin, tmp_path / "r2", "two\n", branch="mh/theirs", push="mh/task")
    assert taken.before is None


def test_the_pushes_lead_back_only_through_commits_muxxy_made():
    kept = {"c": "b", "b": "a", "a": "", "y": "x", "loop": "pool", "pool": "loop"}
    assert pushes.leads(kept, "", "c") and pushes.leads(kept, "b", "c") and pushes.leads(kept, "c", "c")
    for since, head in (("", "y"), ("a", "y"), ("c", "a"), ("", "unknown"), ("", "loop")):
        assert not pushes.leads(kept, since, head), (since, head)


@pytest.mark.db
def test_a_push_is_kept_for_a_task_on_muxxys_own_repo_alone(world):  # noqa: F811
    task = world.task()
    change_gate.keep_push(task, "acme/other", "elsewhere", "")
    change_gate.keep_push(task, OWN, "nobody-knows", None)
    change_gate.keep_push("", OWN, "no-task", "")
    kept = pushes.of(world.conn, task)
    assert kept == {world.host.head: ""}
    # What was kept of a commit stands: a later word on the same one changes nothing.
    change_gate.keep_push(task, OWN, world.host.head, "another")
    assert pushes.of(world.conn, task) == kept


def _published(world, monkeypatch, task: str, change: dict[str, str], before: str | None) -> str:  # noqa: F811
    """The publish activity's own run for the task, whose push made this change. Returns the pull request's head."""
    head = world.host.push(change)

    async def publish(**_: object) -> code_hosts.Published:
        return code_hosts.Published("mh/t", "main", head, [*change], world.url(task), False, before=before)

    async def description(*_: object) -> str:
        return ""

    monkeypatch.setattr(code_hosts.GitHub, "publish", staticmethod(publish))
    monkeypatch.setattr(code_hosts.GitHub, "description", staticmethod(description))
    request = PublishRequest(
        run_id=f"{task}:r", repo=OWN, ticket="", title="t", candidate="harness:a/b:c", summary="", spent_usd="0",
        task_id=task,
    )  # fmt: skip
    asyncio.run(ActivityEnvironment().run(activities.publish, request))
    return head


@pytest.mark.db
def test_the_publish_records_its_push_so_an_approval_holds_through_it_and_not_through_one_it_cannot_place(
    world,  # noqa: F811
    monkeypatch,
):
    task = world.task()
    read = world.host.head
    world.approve(task)
    fixed = _published(world, monkeypatch, task, {READ: "+two"}, read)
    assert pushes.of(world.conn, task)[fixed] == read
    assert world.due(task).state == change_gate.APPROVED
    # A push whose clone found someone else's commit under it, or could not say, is nobody's Muxxy knows.
    unknown = _published(world, monkeypatch, task, {READ: "+three"}, None)
    assert unknown not in pushes.of(world.conn, task)
    assert world.due(task).state == change_gate.WAITS and world.merge(task).state == "blocked"


@pytest.mark.db
def test_bringing_the_base_in_before_a_review_records_the_merge_muxxy_made(world, monkeypatch):  # noqa: F811
    task = world.task()
    read = world.host.head
    world.approve(task)
    brought = world.host.push({READ: "+one"})

    async def bring(repo: str, number: int, base: str, head: str, provenance: object = None):
        return "head_changed", "", brought, f"{code_hosts.BROUGHT} main into the branch: 1 new commits"

    async def same(*_: object) -> bool:
        return True

    monkeypatch.setattr(code_hosts.GitHub, "bring_base_in", staticmethod(bring))
    monkeypatch.setattr(code_hosts.GitHub, "same_diff", staticmethod(same))
    request = BaseRequest(task, OWN, world.url(task), "main", read)
    asyncio.run(ActivityEnvironment().run(base_activities.bring_base, request))
    assert pushes.of(world.conn, task)[brought] == read
    assert world.due(task).state == change_gate.APPROVED
