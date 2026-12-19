"""Closing and reopening a pull request counts as a check's start only when a new run begins, and a pull request left
closed is a person's to reopen.

A reopen starts the workflows a pull request event runs, except one whose trigger leaves reopened out: that check's
old result stands. So the wait's restart row counts no check (checks_again.restart). Once the code host shows a newer
run of a check's workflow at the head (checks_again.reopen_started), a second row counts the restart as that check's
re-run or start (checks_again.reopened). A check with none keeps its old result, which is judged as before the
restart: its failed jobs are re-run, which GitHub does run.

A reopen that fails for good leaves the pull request closed (code_hosts.PullRequestLeftClosed). The wait ends on that
cause (failures.PULL_LEFT_CLOSED), and nothing ends the task for the close (supervisor/pulls.py left_closed). The Task
Manager asks a person to reopen it, the needs list offers the reopen, and its button reopens the pull request and
sends the task back through its checks (planner/restart_checks_api.py).
"""

import json
import logging
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meta_harness import code_hosts, errors, said
from meta_harness.code_hosts import CodeHostError, PullRequest, WorkflowRun
from meta_harness.planner import actions, restart_checks_api, sweep
from meta_harness.run_service import activities, checks_again, workflows
from meta_harness.supervisor import failures, ledger, moves, pulls, rules
from meta_harness.supervisor.rules import Facts, decide

from .test_required_checks import _github
from .test_restart_on_workflow_change import AT_LIMIT, HEAD, PULL, STOP, _behind, _wait
from .test_review_activities import PASS, RUNNING, WEB, _checks, _remedies

# When the task's review loop ended, and a close before and after it.
STOPPED_AT = "2026-12-15T10:05:00+00:00"
CLOSED_BEFORE = "2026-12-15T10:04:30Z"
CLOSED_AFTER = "2026-12-15T10:30:00Z"


def _rows(seen: dict) -> list[tuple[str, dict]]:
    """The ledger's rows the wait wrote, each as its remedy and its finding."""
    return [(row["remedy"], json.loads(row["finding"])) for row in seen["ledger"].rows]


# --- A restart counts a check's start only when a new run of it begins ---


async def test_a_reopen_that_starts_no_new_run_counts_no_start_and_the_old_stop_is_judged_as_a_first_stop(monkeypatch):
    """The check stopped at a limit of twice its usual time or more, and its workflow does not run on a reopen. The
    restart counted as its start once, so the old stop read after it went to a fix run as a second stop that never
    happened. Now nothing counts it: the old stop is judged as a first stop, and its failed jobs are re-run."""
    seen = _checks(monkeypatch, [[AT_LIMIT], [AT_LIMIT], [RUNNING], [PASS]], {7: 1})
    _behind(seen)
    seen.update(usual={WEB: 240}, reopen_starts_nothing=True)

    result = await _wait()

    assert result.state == "passed", "no fix run: the check ran again and passed"
    assert seen["restarted"] == [9] and seen["rerun"] == [7], "the restart started nothing, so the re-run did"
    (restart, asked), (reopened, read), (start, began) = _rows(seen)
    assert restart == reopened == checks_again.RESTART and start == checks_again.START
    assert asked["asked"] == [WEB] and asked["started"] == asked["rerun"] == []
    assert read["unstarted"] == [WEB] and read["started"] == read["rerun"] == []
    assert began["checks"] == [WEB] and began["commit"] == HEAD
    # The ledger counts the re-run as the check's start at this commit, and the restart as none.
    earlier = checks_again.earlier("t-1", HEAD)
    assert earlier.started == {WEB} and earlier.started_ever == {WEB: 1} and earlier.restarted
    # The timeline says the restart and the re-run; the row of what the reopen started has no event of its own.
    assert [r["remedy"] for r in _remedies(seen)] == [checks_again.RESTART, checks_again.START]
    assert read is not None and seen["ledger"].rows[1]["because"] == (
        "Muxxy reopened pull request #9, and GitHub started no new run of console web app"
    )


async def test_a_check_that_stops_again_after_that_re_run_has_stopped_twice(monkeypatch):
    seen = _checks(monkeypatch, [[AT_LIMIT], [AT_LIMIT], [RUNNING], [AT_LIMIT]], {7: 1})
    _behind(seen)
    seen.update(usual={WEB: 240}, reopen_starts_nothing=True)

    result = await _wait()

    # Its second real stop, at twice its usual time or more: the work's, with a fix run told the limit and usual time.
    assert result.state == "failed" and [(c.name, c.usual_seconds) for c in result.failed] == [(WEB, 240)]
    assert seen["restarted"] == [9] and seen["rerun"] == [7]


async def test_a_reopen_that_starts_a_new_run_counts_as_the_checks_start(monkeypatch):
    seen = _checks(monkeypatch, [[STOP], [RUNNING], [STOP]], {7: 1})
    _behind(seen)

    result = await _wait()

    assert seen["restarted"] == [9] and seen["rerun"] == []
    assert result.state == "stopped" and result.cause == failures.CHECK_STOPPED and result.stopped[0].started
    (_, asked), (_, read) = _rows(seen)
    assert asked["started"] == [] and (read["started"], read["unstarted"]) == ([WEB], [])
    assert checks_again.earlier("t-1", HEAD).started == {WEB}
    assert seen["ledger"].rows[1]["because"] == "Muxxy reopened pull request #9 to start console web app again"


async def test_only_the_checks_whose_workflow_ran_again_count_and_the_rest_are_re_run(monkeypatch):
    lint = "lint"
    stopped = code_hosts.CheckRun(lint, "completed", code_hosts.STOPPED, "", actions_run=8, stop=code_hosts.CANCELED)
    seen = _checks(monkeypatch, [[STOP, stopped], [STOP, stopped], [RUNNING, RUNNING_LINT], [PASS, PASS_LINT]], {7: 1})
    _behind(seen)
    seen["workflow_runs"] = [WorkflowRun(7, 1, "pull_request", 4), WorkflowRun(8, 2, "pull_request", 6)]

    async def restart_checks(repo, number):
        # The web app's workflow runs on a reopen; lint's leaves reopened out of its trigger.
        seen["restarted"].append(number)
        seen["workflow_runs"] = [*seen["workflow_runs"], WorkflowRun(70, 1, "pull_request", 5)]

    monkeypatch.setattr(code_hosts.GitHub, "restart_checks", staticmethod(restart_checks))

    assert (await _wait()).state == "passed"

    assert seen["restarted"] == [9] and seen["rerun"] == [8], "lint's old run is re-run, the web app's is not"
    _, (_, read), (start, began) = _rows(seen)
    assert (read["started"], read["unstarted"]) == ([WEB], [lint])
    assert start == checks_again.START and began["checks"] == [lint]


RUNNING_LINT = code_hosts.CheckRun("lint", "in_progress", None, "", actions_run=8)
PASS_LINT = code_hosts.CheckRun("lint", "completed", code_hosts.PASSED, "", actions_run=8)


async def test_a_read_of_the_runs_that_fails_counts_no_start_after_a_warning(monkeypatch, caplog):
    seen = _checks(monkeypatch, [[STOP], [STOP], [RUNNING], [PASS]], {7: 1})
    _behind(seen)

    async def restart_checks(repo, number):
        seen["restarted"].append(number)
        seen["workflow_runs"] = CodeHostError("GitHub answered 502", status=502)

    monkeypatch.setattr(code_hosts.GitHub, "restart_checks", staticmethod(restart_checks))

    with caplog.at_level(logging.WARNING):
        assert (await _wait()).state == "passed"

    assert seen["rerun"] == [7]
    assert any("could not read which workflows the reopen of" in r.getMessage() for r in caplog.records)


def test_the_wait_for_a_reopens_runs_is_as_long_as_for_a_re_runs_jobs():
    assert activities.REOPEN_SHOWS_SECONDS == activities.RERUN_SHOWS_SECONDS == 180


async def test_a_newer_run_is_one_of_the_same_workflow_event_and_branch(monkeypatch):
    old = WorkflowRun(7, 1, "pull_request", 4, "feature")
    listed = [
        old,
        WorkflowRun(8, 2, "pull_request", 9, "feature"),
        WorkflowRun(9, 1, "push", 9, "feature"),
        WorkflowRun(10, 1, "pull_request", 9, "main"),
    ]

    async def workflow_runs(repo, sha):
        return listed

    monkeypatch.setattr(code_hosts.GitHub, "workflow_runs", staticmethod(workflow_runs))
    assert await checks_again.reopen_started("o/r", HEAD, {WEB: old}) == set()
    listed.append(WorkflowRun(11, 1, "pull_request", 5, "feature"))
    assert await checks_again.reopen_started("o/r", HEAD, {WEB: old}) == {WEB}


# --- A pull request left closed is a person's ---


async def test_a_reopen_that_fails_for_good_ends_the_wait_with_nothing_counted(monkeypatch):
    seen = _checks(monkeypatch, [[STOP]], {7: 1})
    _behind(seen)
    seen["reopen_refuses"] = True

    result = await _wait()

    assert (result.state, result.cause, result.stopped) == ("stopped", failures.PULL_LEFT_CLOSED, [])
    assert seen["rerun"] == [] and seen["ledger"].rows == [] and _remedies(seen) == [], "no start, and no re-run"
    # The task's state says it, in the words its record keeps (run_service/workflows.py).
    facts = {key: value for key, value in workflows._stop_facts(result).items() if value not in (None, "", [])}
    assert facts == {} and failures.PULL_LEFT_CLOSED in failures.CHECKS_WAIT_CAUSES
    assert said.happened(result.cause, {"number": 9}) == (
        "Muxxy closed pull request #9 to start its checks again, and GitHub would not reopen it."
    )


async def test_the_code_host_tells_a_reopen_that_failed_from_a_close_that_did(monkeypatch, caplog):
    monkeypatch.setattr(code_hosts.github, "REOPEN_WAIT_SECONDS", 0.0)
    path = "/repos/o/r/pulls/9"
    _github(
        monkeypatch,
        {f"GET {path}": {"state": "open"}, f"PATCH {path} open": CodeHostError("422", retryable=False, status=422)},
    )
    with caplog.at_level(logging.ERROR), pytest.raises(code_hosts.PullRequestLeftClosed) as left:
        await code_hosts.of().restart_checks("o/r", 9)
    assert left.value.status == 422 and not left.value.retryable
    # The error log keeps its words.
    [logged] = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert logged.getMessage() == (
        "o/r: pull request 9 was closed to restart its checks and could not be reopened: 422. Reopen it on GitHub"
    )

    # A close that fails leaves the pull request open: its error is the plain one.
    _github(monkeypatch, {f"GET {path}": {"state": "open"}, f"PATCH {path} closed": CodeHostError("502", status=502)})
    with pytest.raises(CodeHostError) as refused:
        await code_hosts.of().restart_checks("o/r", 9)
    assert not isinstance(refused.value, code_hosts.PullRequestLeftClosed)


def _left(closed_at: str = CLOSED_BEFORE, state: str = "closed", cause: str = failures.PULL_LEFT_CLOSED) -> tuple:
    """A task whose review loop ended on a pull request Muxxy left closed, and that pull request as the host reads
    it."""
    task = {
        "id": "t-1",
        "name": "Add a cache",
        "status": "review_unresolved",
        "status_changed_at": STOPPED_AT,
        "pr_url": PULL,
        "goal_id": "g-1",
        "status_reason": said.happened(cause, {"number": 9}) if cause in said.KINDS else "",
        "reason_kind": cause,
        "reason_facts": {"number": 9},
    }
    pull = PullRequest("o/r", 9, PULL, state, HEAD, "main", ended_at=closed_at)
    return task, pull


def test_a_pull_request_is_left_closed_only_when_it_closed_before_its_task_stopped_on_that():
    assert pulls.left_closed(*_left())
    assert pulls.left_closed(*_left(closed_at="")), "a close with no time counts as the restart's"
    assert not pulls.left_closed(*_left(closed_at=CLOSED_AFTER)), "a person closed it after: the task ends"
    assert not pulls.left_closed(*_left(state="open"))
    assert not pulls.left_closed(*_left(state="merged"))
    assert not pulls.left_closed(*_left(cause=failures.CHECK_STOPPED))


@pytest.mark.parametrize("autonomy", ["ask", "standard", "full", "yolo"])
def test_the_task_manager_asks_a_person_to_reopen_it_and_does_not_end_the_task(autonomy: str):
    facts = Facts(
        "review_unresolved",
        pull="closed",
        goal="active",
        autonomy=autonomy,
        cause=failures.PULL_LEFT_CLOSED,
        lift="reopen_pull_request",
        left_closed=True,
        drives_left=True,
        number=9,
    )
    decision = decide(facts)
    assert (decision.owner, decision.situation, decision.kind) == ("operator", "pull_left_closed", "pull_left_closed")
    assert decision.moves[0] == "reopen_pull_request" and "reopen_pull_request" in moves.MOVES
    assert "Reopen the pull request" in decision.ask
    # Closed by a person after the task stopped: the task ends, as at any close.
    ended = decide(Facts("review_unresolved", pull="closed", goal="active", cause=failures.PULL_LEFT_CLOSED))
    assert ended.situation == "pull_request_ended"


def test_the_needs_list_offers_the_reopen():
    task, _ = _left()
    [need] = actions.for_task(task)
    assert need["action"] == actions.REOPEN and need["asks"] == "Reopen the pull request"
    assert "GitHub would not reopen it" in need["what"]
    # The Task Manager's record says the same, with the reopen first.
    standing = {"owner": "operator", "situation": "pull_left_closed", "moves": ["reopen_pull_request", "cancel"]}
    [need] = actions.for_task({**task, "standing": {**standing, "since": STOPPED_AT}})
    assert need["action"] == actions.REOPEN


async def test_the_goals_sweep_does_not_end_the_task(monkeypatch):
    task, pull = _left()
    tasks = SimpleNamespace(set_status=lambda *a: pytest.fail("the sweep ended a task Muxxy left closed"))
    events = SimpleNamespace(emit=lambda *a, **k: pytest.fail("the sweep recorded the close as the end"))
    result = sweep.SweepResult("g-1")

    await sweep.end_by_pull_request({"id": "g-1"}, task, pull, tasks, events, result)

    assert result.canceled == [] and result.merged == []


class _Host:
    """The code host the button meets: the pull request as left, and what was reopened or restarted."""

    def __init__(self, pull: PullRequest) -> None:
        self.pull = pull
        self.reopened: list[int] = []
        self.restarted: list[int] = []

    async def read_pull_request(self, repo, number):
        return self.pull

    async def reopen_pull_request(self, repo, number):
        self.reopened.append(number)

    async def restart_checks(self, repo, number):
        self.restarted.append(number)


def _press(monkeypatch, task: dict, host: _Host) -> tuple[int, list[dict], list[tuple[str, str]]]:
    """Presses the button for the task: the answer's status, the ledger rows and the retries sent."""
    written: list[dict] = []
    retried: list[tuple[str, str]] = []
    monkeypatch.setattr(ledger, "write", written.append)
    monkeypatch.setattr(restart_checks_api.outside, "health", _healthy)

    async def task_pull(task_id):
        return task, "o/r", 9

    async def retry(task_id, who):
        retried.append((task_id, who))

    app = FastAPI()
    events = SimpleNamespace(emit=lambda *a, **k: None)
    restart_checks_api.register(app, lambda: "dave@example.com", task_pull, events, host, retry=retry)
    status = TestClient(app).post("/v1/tasks/t-1/restart-checks").status_code
    return status, written, retried


async def _healthy():
    return SimpleNamespace(is_down=lambda system: False)


def test_the_button_reopens_the_pull_request_and_sends_the_task_back(monkeypatch):
    task, pull = _left()
    host = _Host(pull)

    status, written, retried = _press(monkeypatch, task, host)

    assert status == 202 and host.reopened == [9] and host.restarted == []
    assert retried == [("t-1", "dave@example.com")]
    [row] = written
    assert checks_again.restarted_at(row, HEAD), "the wait does not restart the checks again at this head"
    assert row["did"] == "reopened pull request #9, so GitHub starts its checks again"


def test_the_button_on_a_pull_request_a_person_reopened_only_sends_the_task_back(monkeypatch):
    task, pull = _left(state="open")
    host = _Host(pull)

    status, written, retried = _press(monkeypatch, task, host)

    assert status == 202 and host.reopened == host.restarted == [] and written == []
    assert retried == [("t-1", "dave@example.com")]


def test_the_button_still_refuses_a_pull_request_a_person_closed(monkeypatch):
    task, pull = _left(closed_at=CLOSED_AFTER)
    host = _Host(pull)

    with pytest.raises(errors.NotNow, match="pull request #9 is closed, so it has no checks to restart"):
        _press(monkeypatch, task, host)

    assert host.reopened == host.restarted == []


def test_a_left_closed_pull_request_is_decided_by_one_rule():
    """The Task Manager's fact and the sweep both read pulls.left_closed, and the needs list and the card read the
    cause's lift: no other place works it out."""
    assert failures.CAUSES[failures.PULL_LEFT_CLOSED].lift == actions.REOPEN == "reopen_pull_request"
    assert rules.Facts("review_unresolved").left_closed is False
