"""A base whose own checks fail is rerun once for everyone who looks, and its failure then stands
(run_service/base_repair.py)."""

import asyncio
import uuid

import pytest
from temporalio.testing import ActivityEnvironment

from meta_harness import db, migrations
from meta_harness.run_service import activities, base_repair, code_host
from meta_harness.run_service.code_host import CheckRun, CodeHostError
from meta_harness.run_service.shared import BaseRepairRequest, MergeChecksRequest

pytestmark = pytest.mark.db


class Host:
    """A code host with one branch: its head, each commit's checks, and the workflow runs that were rerun."""

    def __init__(self, monkeypatch):
        self.head = "c1"
        self.runs: dict[str, list[CheckRun]] = {}
        self.attempts: dict[int, int] = {}
        self.reran: list[int] = []
        self.queued = 0
        self.refuses = False
        for name in ("branch_head", "check_runs", "run_attempt", "rerun_failed_jobs", "failed_job_log"):
            monkeypatch.setattr(code_host, name, getattr(self, name))
        monkeypatch.setattr(code_host, "pending_suites", self.pending_suites)
        monkeypatch.setattr(base_repair, "most_reruns", lambda: 1)

    async def branch_head(self, repo, branch):
        return self.head

    async def check_runs(self, repo, sha):
        return list(self.runs.get(sha, []))

    async def pending_suites(self, repo, sha):
        return self.queued

    async def run_attempt(self, repo, run_id):
        return self.attempts.get(run_id, 1)

    async def rerun_failed_jobs(self, repo, run_id):
        await asyncio.sleep(0.01)
        if self.refuses:
            raise CodeHostError("403: no")
        self.reran.append(run_id)
        self.attempts[run_id] = self.attempts.get(run_id, 1) + 1

    async def failed_job_log(self, repo, run_id, check):
        return "curl: (22) The requested URL returned error: 403"

    def checks(self, *conclusions, sha=None, run=7):
        """Sets the head's checks: a conclusion each, or None for one that still runs."""
        self.runs[sha or self.head] = [
            CheckRun(f"check-{n}", "completed" if c else "in_progress", c, "", run) for n, c in enumerate(conclusions)
        ]


@pytest.fixture
def host(monkeypatch):
    with db.connect(autocommit=True) as conn:
        migrations.apply(conn)
    return Host(monkeypatch)


@pytest.fixture
def repo():
    name = f"Owner/base-{uuid.uuid4().hex[:8]}"
    yield name
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM run_service.base_repair WHERE repo = %s", (name.lower(),))


def _rerun_shown(repo: str) -> None:
    """The time a rerun has to show has passed."""
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE run_service.base_repair SET rerun_at = now() - interval '1 hour' WHERE repo = %s", (repo.lower(),)
        )


async def test_a_failed_job_is_rerun_once_for_everyone_and_then_passes(host, repo):
    host.checks("success", "failure")

    looks = await asyncio.gather(*(base_repair.look(repo, "main", f"g-{n}") for n in range(5)))

    assert host.reran == [7], "five tasks looked at once, and one rerun was asked for"
    assert {found.state for found in looks} == {"rerunning"}
    assert [found.reran for found in looks if found.reran] == [["check-1"]]
    # The old failure still shows for a moment, then the rerun's job runs.
    assert (await base_repair.look(repo, "main")).state == "rerunning"
    host.checks("success", None)
    assert (await base_repair.look(repo, "main")).state == "rerunning", "the job that runs is the rerun's"
    host.checks("success", "success")
    assert (await base_repair.look(repo, "main")).state == "healthy"
    assert host.reran == [7] and base_repair.current(repo)["state"] == "healthy"


async def test_a_job_that_fails_again_stands_with_its_log_and_is_not_rerun(host, repo):
    host.checks("failure")
    await base_repair.look(repo, "main", "g-1")
    _rerun_shown(repo)

    assert (await base_repair.look(repo, "main", "g-2")).state == "failed"
    _rerun_shown(repo)
    assert (await base_repair.look(repo, "main", "g-2")).state == "failed"

    kept = base_repair.current(repo)
    assert host.reran == [7] and kept["goal_id"] == "g-1", "the goal that found it keeps it"
    [check] = kept["checks"]
    assert check["name"] == "check-0" and "error: 403" in check["output"]
    assert check["url"] == f"https://github.com/{repo}/actions/runs/7"


async def test_a_check_that_is_no_actions_job_or_cannot_be_rerun_fails_at_once(host, repo):
    host.checks("failure", run=None)
    assert (await base_repair.look(repo, "main")).state == "failed" and host.reran == []

    host.head, host.refuses = "c2", True
    host.checks("failure")
    assert (await base_repair.look(repo, "main")).state == "failed"


async def test_a_failure_waits_for_the_rest_of_its_run_and_a_new_commit_for_its_checks_to_start(host, repo):
    host.checks("failure", None)
    assert (await base_repair.look(repo, "main")).state == "running" and host.reran == []

    host.head, host.queued = "c2", 1
    assert (await base_repair.look(repo, "main")).state == "running", "it has no check yet, and has not passed"
    host.queued = 0
    assert (await base_repair.look(repo, "main")).state == "healthy", "the repo runs no checks"
    assert base_repair.current(repo)["commit_sha"] == "c2"


async def test_a_canceled_check_and_a_local_repo_are_healthy(host, repo):
    host.checks("success", "cancelled", "skipped")
    assert (await base_repair.look(repo, "main")).state == "healthy"
    assert (await base_repair.look("/tmp/origin.git", "main")).state == "healthy"


async def test_an_operator_can_rerun_what_stands_however_often_it_ran(host, repo):
    with pytest.raises(base_repair.RepairError, match="Reload the page"):
        await base_repair.rerun(repo)
    host.checks("failure")
    host.attempts[7] = 5
    assert (await base_repair.look(repo, "main")).state == "failed" and host.reran == []

    assert await base_repair.rerun(repo) == ["check-0"] and host.reran == [7]
    assert (await base_repair.look(repo, "main")).state == "rerunning"
    with pytest.raises(base_repair.RepairError):
        await base_repair.rerun(repo)

    _rerun_shown(repo)
    assert (await base_repair.look(repo, "main")).state == "failed"
    host.refuses = True
    with pytest.raises(base_repair.RepairError, match="Start a fix task instead"):
        await base_repair.rerun(repo)
    assert base_repair.current(repo)["state"] == "failed", "a refused rerun leaves the failure standing"


async def test_the_task_that_repairs_the_base_merges_while_it_fails_and_no_other_does(host, repo, monkeypatch):
    host.checks("failure", run=None)
    wait = {"minutes": 30}
    monkeypatch.setattr(activities, "merge_wait_minutes", lambda: wait["minutes"])
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.base_fix (repo, commit_sha, goal_id, ref) VALUES (%s, 'c1', 'g-1', 'mh:fix')",
            (repo.lower(),),
        )
    run = ActivityEnvironment().run
    try:
        assert (await run(activities.repair_base, BaseRepairRequest(repo, "main", issue="mh:other"))).state == "failed"
        assert (await run(activities.repair_base, BaseRepairRequest(repo, "main"))).state == "failed"
        assert (await run(activities.repair_base, BaseRepairRequest(repo, "main", issue="mh:fix"))).state == "healthy"
        wait["minutes"] = 0
        assert (await run(activities.repair_base, BaseRepairRequest(repo, "main"))).state == "healthy"
    finally:
        with db.connect(autocommit=True) as conn:
            conn.execute("DELETE FROM planner.base_fix WHERE repo = %s", (repo.lower(),))


async def test_a_tasks_own_merge_reruns_a_failed_job_before_any_fix_run(host, repo, monkeypatch):
    host.checks("failure")
    recorded = []

    async def record(task_id, sha, names, most, situation, next_step):
        recorded.append((task_id, names, situation))

    async def newest(repo, base, sha):
        return host.head

    async def slept(seconds):
        # The rerun passes while the task waits.
        host.checks("success")

    async def nobody(task_id):
        return None

    monkeypatch.setattr(activities, "_record_rerun", record)
    monkeypatch.setattr(activities, "_who_pays", nobody)
    monkeypatch.setattr(activities, "merge_wait_minutes", lambda: 60)
    monkeypatch.setattr(activities, "_live", lambda repo, result: {})
    monkeypatch.setattr(activities.events, "emit", lambda *args, **kwargs: None)
    monkeypatch.setattr(code_host, "newest_containing", newest)
    monkeypatch.setattr(activities.asyncio, "sleep", slept)

    result = await ActivityEnvironment().run(
        activities.wait_merge_checks, MergeChecksRequest(repo=repo, merge_sha="c1", base="main", task_id="t-9")
    )

    assert result.state == "passed" and host.reran == [7]
    assert recorded == [("t-9", ["check-0"], "base_failed")]
    assert base_repair.current(repo)["task_id"] == "t-9", "what its merge broke is its own to fix"


async def test_an_older_merges_job_is_not_rerun_over_a_newer_commit(host, repo, monkeypatch):
    monkeypatch.setattr(activities, "merge_wait_minutes", lambda: 60)
    host.head = "c2"
    request = MergeChecksRequest(repo=repo, merge_sha="c1", base="main", task_id="t-9")

    assert await ActivityEnvironment().run(activities._rerunning_merge, request) is False
    assert host.reran == []


async def test_nothing_is_rerun_once_the_base_has_a_newer_commit(host, repo, monkeypatch):
    """A failed job may be a deploy: run again on an older commit, it would put old code over new."""
    host.checks("failure")

    async def merged_meanwhile(name, run_id):
        host.head = "c2"
        return 1

    monkeypatch.setattr(code_host, "run_attempt", merged_meanwhile)
    assert (await base_repair.look(repo, "main")).state == "running" and host.reran == []

    host.checks("failure", run=None, sha="c2")
    assert (await base_repair.look(repo, "main")).state == "failed"
    host.head = "c3"
    with pytest.raises(base_repair.RepairError, match="newer commit"):
        await base_repair.rerun(repo)
    assert host.reran == []
