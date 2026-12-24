"""A run that is started again under its id counts all it spent.

A run that ended on Muxxy's side with a result has its grant closed, and the workflow starts it again (RunTask._goes).
What it spends from there is on another grant, with a name of its own and what the closed ones left of the run's limit.
"""

from decimal import Decimal

import pytest
from temporalio import workflow
from temporalio.testing import ActivityEnvironment
from temporalio.worker import UnsandboxedWorkflowRunner

from meta_harness.run_service import activities
from meta_harness.run_service.shared import HarnessRequest
from meta_harness.run_service.workflows import RunTask

from .test_ended_run_record import LOST, Task
from .test_review_loop import CLEAN, Script, env  # noqa: F401 - env is a fixture
from .test_run_cost import CANDIDATE, _kept, _run_id, gateway, store  # noqa: F401 - fixtures

LIMIT = Decimal("10.00")


def _task(**given: object) -> Task:
    """A task whose review, once a run of it has finished, asks for nothing."""
    return Task(Script(verdicts=[CLEAN]), **given)


def _granted(task: Task) -> list[tuple[str, Decimal]]:
    """The grants the task's first run asked for, in turn, each with the most it may spend."""
    return [(grant, limit) for grant, limit in task.granted if grant.split(".")[0] == "run-1"]


async def test_each_go_of_a_run_spends_on_its_own_grant_and_they_add_up(env):  # noqa: F811 - the fixture
    """The second go spent less than the first, whose cost it must neither replace nor hide behind."""
    task = _task(ends={"run-1": ["harness_error", "harness_error"]}, costs=["4.00", "0.75", "0.25"])

    await task.run(env, cancel=False, record="patched-run-goes-add-up")

    assert _granted(task) == [
        ("run-1", LIMIT),
        ("run-1.go2", Decimal("6.00")),
        ("run-1.go3", Decimal("5.25")),
    ]
    assert task.told()["run-1"] == ("completed", Decimal("5.00"))


async def test_a_go_that_failed_with_no_result_is_closed_by_its_own_grant(env):  # noqa: F811 - the fixture
    task = _task(ends={"run-1": ["harness_error", LOST]}, cleanups=["0.75"], costs=["4.00"])

    await task.run(env, cancel=False)

    assert [grant.rsplit(":", 1)[1] for grant in task.closed] == ["run-1.go2"]
    assert task.told()["run-1"] == (LOST, Decimal("4.75"))


async def test_a_run_canceled_in_a_later_go_counts_every_go(env):  # noqa: F811 - the fixture
    task = _task(ends={"run-1": ["harness_error", ""]}, cleanups=["0.75"], costs=["4.00"])

    await task.run(env)

    assert [grant.rsplit(":", 1)[1] for grant in task.closed] == ["run-1.go2"]
    assert task.told() == {"run-1": ("", Decimal("4.75"))}


@pytest.mark.parametrize("goes", (["10.00"], ["6.00", "4.10"]), ids=("the first go", "a later go"))
async def test_a_run_with_nothing_left_of_its_limit_ends_on_it_and_is_not_started_again(env, goes):  # noqa: F811
    task = _task(ends={"run-1": ["harness_error"] * 3}, costs=list(goes))

    with pytest.raises(Exception):  # noqa: B017, PT011 - what the task fails with is not what this is about
        await task.run(env, cancel=False)

    assert task.started == ["run-1"] * len(goes)
    assert task.told()["run-1"] == ("spend_limit", sum(map(Decimal, goes)))
    assert "Nothing is left of its $10.00 spend limit" in task.stored["run-1"].attempt.detail


async def test_a_run_whose_grant_may_be_live_goes_on_with_it(env):  # noqa: F811 - the fixture
    """No result says what it spent, so its grant was never closed: the same one is asked for, with the same limit."""
    task = _task(ends={"run-1": ["HarnessUnavailable"]}, costs=["4.00"])

    await task.run(env, cancel=False)

    assert _granted(task) == [("run-1", LIMIT)] * 2
    assert task.told()["run-1"] == ("completed", Decimal("4.00"))


async def test_a_workflow_from_before_this_keeps_the_greater_cost(env, monkeypatch):  # noqa: F811 - the fixture
    """Its second go was asked for on the first one's grant, whose kept cost is then the greater of the two."""
    patched = workflow.patched
    monkeypatch.setattr(workflow, "patched", lambda name: name != "run-goes-add-up" and patched(name))
    task = _task(ends={"run-1": ["harness_error"]}, costs=["4.00", "4.00"])

    await task.run(env, cancel=False, workflow_runner=UnsandboxedWorkflowRunner())

    assert _granted(task) == [("run-1", LIMIT)] * 2
    assert task.told()["run-1"] == ("completed", Decimal("4.00"))


def test_a_later_go_whose_result_knows_more_than_its_cleanup_counts_beside_the_earlier_ones(monkeypatch):
    """Its cleanup, on another worker, knows no cost or a lower one, as in a wait to start the run again."""
    monkeypatch.setattr(workflow, "patched", lambda name: True)
    task = RunTask()
    task._goes["run-1"], task._heard_costs["run-1"] = [Decimal("4.00")], Decimal("0.75")

    assert [task._run_cost("run-1", said, LIMIT) for said in (None, "0.50")] == [Decimal("4.75")] * 2


@pytest.mark.db
async def test_the_gateway_and_the_store_know_each_go_by_its_grants_name(gateway, store):  # noqa: F811 - the fixtures
    run_id = _run_id()
    for grant, limit, spent in (("", "5.00", "4.00"), (f"{run_id}.go2", "1.00", "0.75")):
        request = HarnessRequest(run_id=run_id, prompt="p", candidate=CANDIDATE, spend_limit_usd=limit, grant=grant)
        await activities._issue_grant("[test]", request, "run-task-test")
        gateway.spend(request.grant_id, spent)

        closed = await ActivityEnvironment().run(activities.cleanup_run, run_id, *([grant] if grant else []))

        assert Decimal(closed.grant_spent_usd) == Decimal(spent) == _kept(request.grant_id)
        assert request.grant_id not in gateway.grants

    assert [asked["spend_limit_usd"] for asked in gateway.asked] == ["5.00", "1.00"]
    assert _kept(run_id) == Decimal("4.00"), "the first go's cost stays its own"
