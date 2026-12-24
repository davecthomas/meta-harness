"""A pull request goal's task works on a pull request Muxxy did not open (tasks/kinds.py PULL_REQUEST,
docs/specs/review-and-fix-a-pull-request.md): every start goes to the review loop on it, with no coding run. One that
only reviews (PULL_REQUEST_REVIEW) posts one review and pushes nothing.

The RunTask workflow runs against the review loop's scripted activities, with stand-ins for the task service and for
resume_state, which reads the pull request. No model, gateway or GitHub is called.
"""

import os

from temporalio import activity
from temporalio.activity import _Definition
from temporalio.worker import Worker

from meta_harness.run_service.resume_activities import ResumeState
from meta_harness.run_service.restart_activities import RestartRequest
from meta_harness.run_service.shared import (
    PublishResult,
    RouteRecord,
    RunTaskInput,
    TaskSpec,
    TaskStatusRequest,
)
from meta_harness.run_service.workflows import RunTask, version_kind
from meta_harness.tasks import kinds

from .test_replay import HISTORIES, _public, _task_activities
from .test_review_loop import AUTHOR, CHANGES, CLEAN, QUEUE, REPO, Script, env  # noqa: F401 - env is a fixture

PR = f"https://github.com/{REPO}/pull/12"
# The author's own branch, which Muxxy never named: its fixes go there.
THEIRS = "dana/fix-login"


def _pull(state: str = "open", work: str = "") -> ResumeState:
    published = PublishResult(branch=THEIRS, base="main", commit="h1", files=[], pr_url=PR, created=False)
    return ResumeState(pr_state=state, published=published, author=None, attempts=[], work_sha=work)


async def _adopted(
    env,  # noqa: F811
    script: Script,
    state: ResumeState,
    resume: str = "",
    record: str = "",
    extra=(),
    kind: str = kinds.PULL_REQUEST,
):
    statuses: list[TaskStatusRequest] = []
    routes: list[RouteRecord] = []

    @activity.defn(name="load_task")
    async def load_task(task_id: str) -> TaskSpec:
        return TaskSpec(
            task_id=task_id,
            status="queued",
            repo=REPO,
            title="Review and fix #12: Fix the login",
            description="Check the error handling.",
            checks=[],
            pin="",
            floor="",
            ceiling="",
            spend_limit_usd="10.00",
            closes="",
            goal_id="",
            resume=resume,
            task_type="feature",
            task_kind=kind,
            external_ref="pull-request:g-1",
        )

    @activity.defn(name="resume_state")
    async def resume_state(task_id: str) -> ResumeState:
        return state

    @activity.defn(name="set_task_status")
    async def set_task_status(request: TaskStatusRequest) -> str:
        statuses.append(request)
        return request.status

    @activity.defn(name="record_route")
    async def record_route(record: RouteRecord) -> None:
        routes.append(record)

    base = [*script.activities(), *_task_activities(True, "")]
    replaced = {"load_task", "set_task_status", "record_route", *(_Definition.from_callable(a).name for a in extra)}
    kept = [a for a in base if _Definition.from_callable(a).name not in replaced]
    activities = [*kept, load_task, resume_state, set_task_status, record_route, *extra]
    async with Worker(env.client, task_queue=QUEUE, workflows=[RunTask], activities=activities):
        handle = await env.client.start_workflow(
            RunTask.run,
            RunTaskInput(task="", repo="", task_id="t-1"),
            id=f"run-task-t-1-{kind}-{resume}",
            task_queue=QUEUE,
        )
        result = await handle.result()
        if record:
            # A history of the new path, for test_replay to replay against later code (its docstring says why).
            history = await handle.fetch_history()
            (HISTORIES / f"{record}.json").write_text(_public(history.to_json()))
    return result, statuses, routes


async def test_its_first_start_reviews_the_pull_request_and_pushes_each_fix_to_the_authors_branch(env):  # noqa: F811
    script = Script(verdicts=[CHANGES, CLEAN], fix_commits=["h2"])

    result, statuses, routes = await _adopted(env, script, _pull())

    assert [r.prompt for r in script.runs] == ["review", "fix", "review"], "no coding run"
    assert script.waited_on[0] == "h1", "the loop starts at the pull request's head"
    fix = script.runs[1]
    assert fix.candidate.label == AUTHOR.label and fix.branch == THEIRS, "the routed pair fixes it, on its branch"
    assert [request.branch for request in script.publish_requests] == [THEIRS], "pushed to the author's branch"
    assert [route.route.tier for route in routes] == ["standard"], "its fixer is routed and the route recorded"
    assert script.runs[0].candidate.label != AUTHOR.label and script.runs[2].candidate.label != AUTHOR.label, (
        "the fixer never reviews"
    )
    assert result.outcome == "clean" and result.harness is None
    assert (statuses[-1].status, statuses[-1].pr_url) == ("ready", PR)


async def test_a_pull_request_that_merged_closes_the_task_with_no_run(env):  # noqa: F811
    script = Script()

    result, statuses, routes = await _adopted(env, script, _pull("merged"), resume="review")

    assert result.outcome == "merged" and not script.runs and not routes
    assert statuses[-1].status == "closed"


async def test_a_pull_request_closed_without_merging_cancels_the_task_with_no_run(env):  # noqa: F811
    script = Script()

    result, statuses, routes = await _adopted(env, script, _pull("closed", work="h0"))

    assert not script.runs and not routes, "nothing runs on a closed pull request, and no first run starts"
    end = statuses[-1]
    assert (end.status, end.reason_kind) == ("canceled", "pull_closed_before")
    assert (end.pr_url, end.pull_head, end.work_sha) == (PR, "h1", "h0"), "its stop says where the pull request stood"


async def test_a_start_over_of_it_reviews_and_never_closes_the_pull_request(env):  # noqa: F811
    closed: list[RestartRequest] = []

    @activity.defn(name="close_for_restart")
    async def close_for_restart(request: RestartRequest) -> str:
        closed.append(request)
        return "closed"

    script = Script(verdicts=[CLEAN])

    result, _, _ = await _adopted(env, script, _pull(), resume="restart", extra=[close_for_restart])

    assert not closed, "Muxxy never closes a pull request it did not open"
    assert [r.prompt for r in script.runs] == ["review"] and result.outcome == "clean"


async def test_its_path_has_a_recorded_history(env):  # noqa: F811
    # Recorded once, with MH_RECORD_HISTORIES=1, and never rewritten: test_replay replays it against later code.
    name = "patched-adopted-pull-request"
    record = name if os.environ.get("MH_RECORD_HISTORIES") and not (HISTORIES / f"{name}.json").exists() else ""
    script = Script(verdicts=[CHANGES, CLEAN], fix_commits=["h2"])

    await _adopted(env, script, _pull(), record=record)

    assert (HISTORIES / f"{name}.json").is_file()


async def test_one_that_only_reviews_posts_one_review_and_pushes_nothing(env):  # noqa: F811
    script = Script(verdicts=[CHANGES, CLEAN], fix_commits=["h2"])

    result, statuses, routes = await _adopted(env, script, _pull(), kind=kinds.PULL_REQUEST_REVIEW)

    assert [r.prompt for r in script.runs] == ["review"], "one review run, and no fix run for its findings"
    assert [posted.round_no for posted in script.posted] == [1], "its review is posted on the pull request"
    assert not script.publish_requests and not script.bases_asked and not script.merge_requests, "nothing pushed"
    assert result.outcome == "reviewed"
    assert (statuses[-1].status, statuses[-1].reason_kind, statuses[-1].pr_url) == ("closed", "pull_reviewed", PR)


async def test_one_that_only_reviews_still_reviews_when_its_checks_failed(env):  # noqa: F811
    script = Script(checks={"h1": "failed"}, verdicts=[CLEAN])

    result, statuses, _ = await _adopted(env, script, _pull(), kind=kinds.PULL_REQUEST_REVIEW)

    assert [r.prompt for r in script.runs] == ["review"], "no fix run for the failed check"
    assert not script.publish_requests and not script.bases_asked
    reviewing = [s for s in statuses if s.reason_kind == "reviewing"]
    assert [s.reason_facts.get("found") for s in reviewing] == ["failed"], "the card says the checks failed"
    assert result.outcome == "reviewed" and statuses[-1].status == "closed"


async def test_a_merge_asked_of_one_that_only_reviews_reviews_and_never_merges(env):  # noqa: F811
    script = Script(verdicts=[CLEAN])

    result, _, _ = await _adopted(env, script, _pull(), resume="merge", kind=kinds.PULL_REQUEST_REVIEW)

    assert [r.prompt for r in script.runs] == ["review"] and not script.merge_requests
    assert result.outcome == "reviewed"


async def test_its_review_only_path_has_a_recorded_history(env):  # noqa: F811
    # Recorded once, with MH_RECORD_HISTORIES=1, and never rewritten: test_replay replays it against later code.
    name = "patched-adopted-review-only"
    record = name if os.environ.get("MH_RECORD_HISTORIES") and not (HISTORIES / f"{name}.json").exists() else ""
    script = Script(verdicts=[CHANGES])

    await _adopted(env, script, _pull(), record=record, kind=kinds.PULL_REQUEST_REVIEW)

    assert (HISTORIES / f"{name}.json").is_file()


def test_its_merge_names_no_kind_so_the_authors_title_decides():
    assert version_kind("feature", adopted=True) == ""
    assert version_kind("feature") == "feature" and version_kind("bug") == "fix"
