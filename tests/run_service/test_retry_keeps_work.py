"""A task sent back after a failure that was not the work's goes on from its last try's work, on the same model.

The send-back sets the task's resume to failures.GOES_ON (tests/tasks/test_retry_keeps_work.py). The new workflow
keeps the last coding run's work as a commit that is never pushed, the way a paused run's is, and its first run goes
on from it on that run's pair, told why. With that work or that pair gone, the first run starts from the base, as
before. The workflow runs against the review loop's scripted activities, with stand-ins for the task service, for
resume_state and for keep_paused_work. No model, gateway or GitHub is called.
"""

import os

import pytest
from temporalio import activity
from temporalio.exceptions import ApplicationError

from meta_harness.run_service.resume_activities import ResumeState
from meta_harness.run_service.shared import Attempt
from meta_harness.run_service.workflows import RESUMED, RETRIED
from meta_harness.supervisor import failures

from .test_replay import HISTORIES
from .test_resume import _resume
from .test_review_loop import AUTHOR, CLEAN, Script, _pair, env  # noqa: F401 - env is a fixture

# The pair of the run that failed, other than the one the route puts first, so going first is the retry's doing.
KEPT_BY = _pair("pi-lean", "openai", "sol")
FAILED = Attempt(
    1,
    "standard",
    KEPT_BY.label,
    "run-task-t-1:run-1",
    "final",
    "run_harness failed (TimeoutError): activity timed out",
    "1.00",
)


def _failed_outside(last_by=KEPT_BY) -> ResumeState:
    return ResumeState(attempts=[FAILED], last_run=FAILED.run_id, last_by=last_by)


def _keeps(answer):
    """A keep_paused_work stand-in that records the runs it was asked to keep, and answers answer (or raises it)."""
    asked: list[str] = []

    @activity.defn(name="keep_paused_work")
    async def keep_paused_work(run_id: str) -> bool:
        asked.append(run_id)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    return keep_paused_work, asked


async def test_a_retry_after_a_failure_outside_the_work_goes_on_from_its_kept_work_on_the_same_model(env):  # noqa: F811
    keep, asked = _keeps(True)
    script = Script(verdicts=[CLEAN])

    result, statuses = await _resume(env, script, failures.GOES_ON, _failed_outside(), extra=[keep])

    assert asked == [FAILED.run_id], "the last try's work is kept before the first run"
    first = script.runs[0]
    assert (first.from_run, first.candidate.label) == (FAILED.run_id, KEPT_BY.label)
    assert first.prompt.startswith(RETRIED) and not first.prompt.startswith(RESUMED)
    assert first.run_id.endswith(":run-2"), "numbered after the earlier run"
    assert result.outcome == "clean" and [r.prompt for r in script.runs][1:] == ["review"]
    assert statuses[-1].status == "ready"


async def test_a_retry_whose_last_run_left_no_work_starts_from_the_base(env):  # noqa: F811
    # The run changed nothing, or its folder was deleted after the failed task's days ran out.
    keep, asked = _keeps(False)
    script = Script(verdicts=[CLEAN])

    result, _ = await _resume(env, script, failures.GOES_ON, _failed_outside(), extra=[keep])

    assert asked == [FAILED.run_id]
    first = script.runs[0]
    assert (first.from_run, first.candidate.label) == ("", AUTHOR.label), "the route's pair, from the base"
    assert not first.prompt.startswith(RETRIED) and result.outcome == "clean"


async def test_a_retry_whose_pair_is_gone_starts_from_the_base_and_keeps_nothing(env):  # noqa: F811
    keep, asked = _keeps(True)
    script = Script(verdicts=[CLEAN])

    result, _ = await _resume(env, script, failures.GOES_ON, _failed_outside(last_by=None), extra=[keep])

    assert asked == []
    assert (script.runs[0].from_run, script.runs[0].candidate.label) == ("", AUTHOR.label)
    assert result.outcome == "clean"


async def test_a_retry_whose_work_cannot_be_kept_starts_from_the_base_and_does_not_fail(env):  # noqa: F811
    keep, asked = _keeps(ApplicationError("git: disk full", type="CodeHostError", non_retryable=True))
    script = Script(verdicts=[CLEAN])

    result, _ = await _resume(env, script, failures.GOES_ON, _failed_outside(), extra=[keep])

    assert asked == [FAILED.run_id]
    assert script.runs[0].from_run == "" and result.outcome == "clean"


async def test_a_retry_after_the_works_own_failure_keeps_nothing(env):  # noqa: F811
    # The send-back left resume empty: the task's first run starts from the base, as it always did.
    keep, asked = _keeps(True)
    script = Script(verdicts=[CLEAN])

    await _resume(env, script, "", ResumeState(attempts=[FAILED]), extra=[keep])

    assert asked == [] and script.runs[0].from_run == "" and script.runs[0].candidate.label == AUTHOR.label


@pytest.mark.skipif(not os.environ.get("MH_RECORD_HISTORIES"), reason="records histories only when asked")
async def test_record_the_retry_keeps_work_history(env):  # noqa: F811
    # After the retry-keeps-work patch: a task retried after a failure that was not the work's goes on from it.
    if (HISTORIES / "patched-retry-keeps-work.json").exists():
        pytest.skip("recorded already: an old history is what a deploy finds running, so it stays as it is")
    keep, _ = _keeps(True)
    await _resume(
        env,
        Script(verdicts=[CLEAN]),
        failures.GOES_ON,
        _failed_outside(),
        record="patched-retry-keeps-work",
        extra=[keep],
    )
