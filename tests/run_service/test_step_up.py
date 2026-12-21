"""A task's coding run still going at its turn checkpoint hands its work to the tier above (docs/specs/run-step-up.md).

The route names the tier above and its models. A run that may step up is told so (HarnessRequest.step_up), and the
run activity turns that into the harness's turn checkpoint from the Advanced settings. A run that ends `step_up` has
its work kept and its brief written by step_up_work, and the tier above's first model goes on from that work, once.
The workflow runs against the review loop's scripted activities. No model, gateway or GitHub is called.
"""

import os
from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest
from temporalio import activity
from temporalio.activity import _Definition
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment
from temporalio.worker import Worker

from meta_harness.run_service import activities, pause_activities, routing, task_activities
from meta_harness.run_service.shared import (
    AttemptRecord,
    HarnessRequest,
    HarnessResult,
    RouteRecord,
    RouteRequest,
    RouteResult,
    RunTaskInput,
    StepUpRequest,
    StepUpWork,
    TaskSpec,
)
from meta_harness.run_service.workflows import STEP_UP, RunTask

from .test_replay import HISTORIES, _public, _task_activities
from .test_review_loop import AUTHOR, CLEAN, QUEUE, REPO, Script, _pair, env  # noqa: F401 - env is a fixture

# The tier above's first pair: another model, so a handover gains something.
STRONG = _pair("pi-careful", "openai", "luna")
# The tier above's first pair on the run's own model: a handover would only lose the run's context.
SAME_MODEL = _pair("pi-careful", "claude", "sonnet")
BRIEF = "Another model worked on this task.\n\n"
PLAN = [{"step": "Read the code", "status": "done"}, {"step": "Write the tests", "status": "pending"}]


@dataclass
class World:
    """The task and its route as a test sets them, and what the workflow asked for."""

    above: list = field(default_factory=lambda: [STRONG])
    # The task's own max_tier ("" for none, None for a workflow from before it was sent) and its ceiling.
    own_ceiling: str | None = ""
    ceiling: str = "standard"
    # Whether step_up_work fails, as a git error it cannot get past does.
    keep_fails: bool = False
    kept: list[StepUpRequest] = field(default_factory=list)
    routes: list[RouteRecord] = field(default_factory=list)
    attempts: list[AttemptRecord] = field(default_factory=list)


def _stopped(request: HarnessRequest) -> HarnessResult:
    """What run_harness returns for a run still going at its 50-turn checkpoint."""
    return HarnessResult(
        attempt=1,
        run_id=request.run_id,
        status="ERROR",
        end_reason=STEP_UP,
        reattached=False,
        turns=50,
        failed_calls=0,
        tokens_in=10,
        tokens_out=5,
        usd=1.0,
        files_changed=["app.py"],
        answer="Half done: the fix is in, the tests are not.",
        spend_limit_usd=request.spend_limit_usd,
        grant_spent_usd="1.00",
        error="The run was still going at its 50-turn checkpoint, so a stronger model goes on from its work.",
        plan=PLAN,
    )


async def _run(env, world: World, script: Script, record: str = ""):  # noqa: F811
    base = script.activities()
    scripted_run = next(a for a in base if _Definition.from_callable(a).name == "run_harness")

    @activity.defn(name="route")
    async def route(request: RouteRequest) -> RouteResult:
        return RouteResult(
            tier="standard",
            method="ceiling",
            confidence=0.96,
            candidates=[AUTHOR],
            tiers=["easy", "standard", "complex"],
            on_exhausted="fail",
            classifier_usd="0",
            config_id="c",
            thinking="medium",
            above="complex" if world.above else "",
            above_candidates=list(world.above),
            above_thinking="high",
        )

    @activity.defn(name="run_harness")
    async def run_harness(request: HarnessRequest) -> HarnessResult:
        if request.step_up:
            script.runs.append(request)
            return _stopped(request)
        return await scripted_run(request)

    @activity.defn(name="step_up_work")
    async def step_up_work(request: StepUpRequest) -> StepUpWork:
        world.kept.append(request)
        if world.keep_fails:
            raise ApplicationError("git add failed: the disk is full", type="CodeHostError", non_retryable=True)
        return StepUpWork(from_run=request.run_id, told=BRIEF)

    @activity.defn(name="load_task")
    async def load_task(task_id: str) -> TaskSpec:
        return TaskSpec(
            task_id=task_id,
            status="queued",
            repo=REPO,
            title="Fix the bug",
            description="The bug is in app.py.",
            checks=["pytest -q"],
            pin="",
            floor="standard",
            ceiling=world.ceiling,
            spend_limit_usd="10.00",
            closes="owner/repo#1",
            own_ceiling=world.own_ceiling,
        )

    @activity.defn(name="record_route")
    async def record_route(record: RouteRecord) -> None:
        world.routes.append(record)

    @activity.defn(name="record_attempt")
    async def record_attempt(record: AttemptRecord) -> None:
        world.attempts.append(record)

    mine = [route, run_harness, step_up_work, load_task, record_route, record_attempt]
    replaced = {_Definition.from_callable(a).name for a in mine}
    kept = [a for a in [*base, *_task_activities(True, "")] if _Definition.from_callable(a).name not in replaced]
    async with Worker(env.client, task_queue=QUEUE, workflows=[RunTask], activities=[*kept, *mine]):
        handle = await env.client.start_workflow(
            RunTask.run, RunTaskInput(task="", repo="", task_id="t-1"), id="run-task-t-1", task_queue=QUEUE
        )
        result = await handle.result()
        if record:
            # A step up's history, for test_replay to replay against later code (its docstring says why).
            history = await handle.fetch_history()
            (HISTORIES / f"{record}.json").write_text(_public(history.to_json()))
    return result


async def test_a_run_still_going_at_its_checkpoint_hands_its_work_to_the_tier_above(env):  # noqa: F811
    world, script = World(), Script(verdicts=[CLEAN])
    record = "patched-run-step-up" if os.environ.get("MH_RECORD_HISTORIES") else ""
    if record and (HISTORIES / f"{record}.json").exists():
        record = ""

    result = await _run(env, world, script, record)

    first, second = script.runs[0], script.runs[1]
    assert first.step_up and first.candidate.label == AUTHOR.label, "the size cap's tier, told it may step up"
    assert world.kept == [StepUpRequest(first.run_id, 50, PLAN, "Half done: the fix is in, the tests are not.")]
    assert second.candidate.label == STRONG.label, "the tier above's first model, past the size cap"
    assert second.from_run == first.run_id, "on the stopped run's kept work"
    assert second.prompt.startswith(BRIEF) and second.thinking == "high"
    assert not second.step_up, "a workflow steps up once"
    stepped = world.routes[-1]
    assert (stepped.route.tier, stepped.route.method) == ("complex", STEP_UP), (
        "what reads the task's tier reads complex"
    )
    coding = [(a.attempt.tier, a.attempt.decision) for a in world.attempts][:2]
    assert coding == [("standard", STEP_UP), ("complex", "finished")]
    assert result.outcome == "clean"


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"above": [SAME_MODEL]}, "the tier above starts with the run's own model"),
        ({"above": []}, "the run is on the top tier, or no model above has a key"),
        ({"own_ceiling": "standard"}, "the task's own max_tier is its tier"),
        ({"own_ceiling": None}, "a workflow from before own_ceiling cannot tell a person's ceiling from its size's"),
    ],
)
async def test_a_run_gets_no_checkpoint_when_a_step_up_cannot_help_or_is_not_allowed(env, change, why):  # noqa: F811
    world, script = World(**change), Script(verdicts=[CLEAN])

    result = await _run(env, world, script)

    assert not script.runs[0].step_up, why
    assert world.kept == [] and result.outcome == "clean"


async def test_a_workflow_from_before_own_ceiling_with_no_ceiling_may_step_up(env):  # noqa: F811
    world, script = World(own_ceiling=None, ceiling=""), Script(verdicts=[CLEAN])

    await _run(env, world, script)

    assert script.runs[0].step_up


async def test_a_handover_whose_work_cannot_be_kept_ends_the_run_as_one_at_its_limit_did(env):  # noqa: F811
    world, script = World(keep_fails=True), Script(verdicts=[CLEAN])

    with pytest.raises(WorkflowFailureError):
        await _run(env, world, script)

    assert len(script.runs) == 1, "no stronger run starts"
    assert [a.attempt.decision for a in world.attempts] == [STEP_UP]


# --- The pieces outside the workflow ---


def _request(step_up: bool, max_turns: int = 80) -> HarnessRequest:
    pair = _pair("pi-lean", "claude", "sonnet")
    pair.profile["max_turns"] = max_turns
    return HarnessRequest(run_id="run-task-t-1:run-1", prompt="task", candidate=pair, step_up=step_up)


@pytest.mark.parametrize(
    ("step_up", "setting", "max_turns", "sent"),
    [
        (True, 50, 80, 50),
        (True, 0, 80, None),
        (True, 80, 80, None),
        (False, 50, 80, None),
    ],
)
def test_the_run_body_carries_the_checkpoint_only_for_a_run_that_may_step_up_below_its_own_limit(
    monkeypatch, step_up, setting, max_turns, sent
):
    from meta_harness.config import advanced

    monkeypatch.setattr(advanced, "value", lambda key: setting if key == "step_up_turns" else advanced.value(key))
    monkeypatch.setattr(activities, "run_skills", lambda profile: [])
    monkeypatch.setattr(routing, "output_limit", lambda model: 1000)

    body = activities.run_body(_request(step_up, max_turns), "grant")

    assert body.get("step_up_turns") == sent


def _tier(name: str, *pairs: tuple[str, str], thinking: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        name=name, candidates=[SimpleNamespace(engine=e, model=m) for e, m in pairs], thinking=thinking
    )


def test_the_tier_above_is_the_next_one_in_order_with_its_models_the_payer_has_a_key_for(monkeypatch):
    monkeypatch.setattr(routing, "candidate", lambda engine, model: _pair("pi-careful", engine, model))
    config = SimpleNamespace(
        tiers=[
            _tier("standard", ("claude", "sonnet")),
            _tier("complex", ("openai-responses", "sol"), ("claude", "opus"), thinking="high"),
        ]
    )

    name, pairs, thinking = routing.above(config, "standard", None)
    assert (name, [p.model for p in pairs], thinking) == ("complex", ["sol", "opus"], "high")
    _, keyed, _ = routing.above(config, "standard", ["anthropic"])
    assert [p.model for p in keyed] == ["opus"], "only the models the owner's keys can run"
    assert routing.above(config, "complex", None) == ("", [], None), "nothing above the top tier"
    assert routing.above(config, "standard", ["google"]) == ("", [], None), "no key for any model above"


def test_only_a_step_up_is_recorded_under_attempt_finished_v3():
    assert task_activities.attempt_version(STEP_UP) == task_activities.STEP_UP_VERSION == 3
    assert task_activities.attempt_version("finished") == task_activities.ATTEMPT_FINISHED_VERSION == 2


async def test_step_up_work_keeps_the_work_and_writes_the_brief(monkeypatch):
    kept: list[str] = []

    async def keep(run_id: str) -> bool:
        kept.append(run_id)
        return True

    monkeypatch.setattr(pause_activities, "_keep", keep)

    work = await ActivityEnvironment().run(
        pause_activities.step_up_work, StepUpRequest("run-task-t-1:run-1", 50, PLAN, "Half done.")
    )

    assert kept == ["run-task-t-1:run-1"] and work.from_run == "run-task-t-1:run-1"
    assert (
        "50 turns" in work.told
        and "- Read the code (done)" in work.told
        and "- Write the tests (not started)" in work.told
    )
    assert "Half done." in work.told and work.told.endswith("\n\n")


async def test_step_up_work_of_a_run_that_left_nothing_says_the_new_model_has_no_work_to_go_on_from(monkeypatch):
    async def keep(run_id: str) -> bool:
        return False

    monkeypatch.setattr(pause_activities, "_keep", keep)

    work = await ActivityEnvironment().run(pause_activities.step_up_work, StepUpRequest("run-task-t-1:run-1", 50))

    assert work.from_run == ""
    assert pause_activities.WORK_NOT_KEPT in work.told and pause_activities.WORK_KEPT not in work.told
    assert "It kept none." in work.told and "It left none." in work.told
