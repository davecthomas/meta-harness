"""deliver_message says when the run's harness server did not take a message, apart from any other answer.

Only the workflow knows whether the run is still to come or has ended, so the activity says what it met and the
workflow decides (RunTask._deliver). While a run's sandbox starts, its container is not running, then its server has
no token, then it has no run: a message in any of those was dropped as if the run had ended.

While a task's parallel attempts run, the workflow hands a message to each of them.
"""

import asyncio
import os
from contextlib import asynccontextmanager

import pytest
from temporalio import activity
from temporalio.activity import _Definition
from temporalio.worker import Worker

from meta_harness import remote
from meta_harness.run_service import harness_client, sandbox
from meta_harness.run_service.activities import NOT_TAKEN, deliver_message
from meta_harness.run_service.shared import (
    DeliverRequest,
    HarnessRequest,
    OperatorMessage,
    RunTaskInput,
    run_id_for,
)
from meta_harness.run_service.workflows import RunTask

from .test_goal_pause import parallel
from .test_replay import HISTORIES, _public, _task_activities
from .test_review_loop import CLEAN, QUEUE, Script, env  # noqa: F401 - env is a fixture
from .waits import beating

RUN = "run-task-t-1:run-1"
BOX = sandbox.Sandbox(name="mh-run", url="http://mh-run:8080", token="t", proxy="http://127.0.0.1:1", created=False)


def _request(when: str = "next_turn") -> DeliverRequest:
    return DeliverRequest(run_id=RUN, message=OperatorMessage(message_id=7, text="Use the helper.", when=when))


def _server(monkeypatch: pytest.MonkeyPatch, answer: Exception | None) -> list[str]:
    """Stands in for the run's harness server, which answers each POST with `answer`: raised, or 202 when None."""
    posted: list[str] = []

    class Server:
        async def post(self, path: str, **_: object) -> dict:
            posted.append(path)
            if answer is not None:
                raise answer
            return {}

    @asynccontextmanager
    async def client(box: sandbox.Sandbox):
        yield Server()

    async def find(run_id: str) -> sandbox.Sandbox:
        return BOX

    monkeypatch.setattr(sandbox, "find", find)
    monkeypatch.setattr(harness_client, "client", client)
    return posted


async def test_no_sandbox_is_not_taken_and_names_no_end(monkeypatch: pytest.MonkeyPatch) -> None:
    async def find(run_id: str) -> None:
        return None

    monkeypatch.setattr(sandbox, "find", find)
    said = await deliver_message(_request())
    assert said.startswith(NOT_TAKEN) and RUN in said
    assert "ended" not in said, "the activity cannot tell a sandbox still to start from one gone"


@pytest.mark.parametrize(
    ("status", "detail"),
    [(401, "Send Authorization: Bearer <the server's token>."), (409, "No run in progress to stop.")],
)
async def test_a_server_with_no_token_or_no_run_yet_did_not_take_it(
    monkeypatch: pytest.MonkeyPatch, status: int, detail: str
) -> None:
    posted = _server(monkeypatch, remote.Refused("harness", "POST /stop", status, detail))
    said = await deliver_message(_request("stop"))
    assert posted == ["/stop"]
    assert said.startswith(NOT_TAKEN) and str(status) in said


async def test_any_other_refusal_is_said_as_it_was(monkeypatch: pytest.MonkeyPatch) -> None:
    _server(monkeypatch, remote.Refused("harness", "POST /messages", 400, "Send {text, when}."))
    said = await deliver_message(_request())
    assert not said.startswith(NOT_TAKEN)
    assert said == "the harness server answered 400: Send {text, when}."


async def test_a_message_the_server_takes_is_delivered(monkeypatch: pytest.MonkeyPatch) -> None:
    posted = _server(monkeypatch, None)
    assert await deliver_message(_request()) == "delivered"
    assert posted == ["/messages"]


async def test_a_steer_while_parallel_attempts_run_reaches_each_of_them(env):  # noqa: F811 - env is the fixture
    """The workflow named no run in progress while a task's attempts ran. A steer the Task API took then was
    dropped as "no run in progress", and reached no agent."""
    name = "patched-every-run-in-progress-steer"
    first = [run_id_for(f"run-task-{name}", n) for n in (1, 2)]
    script = Script(verdicts=[CLEAN])
    runs: list[HarnessRequest] = []
    taken: list[DeliverRequest] = []
    reached = {run_id: asyncio.Event() for run_id in first}
    both = asyncio.Event()
    activities = parallel([*script.activities(), *_task_activities(True, "")])
    by_name = {_Definition.from_callable(a).name: a for a in activities}

    @activity.defn(name="run_harness")
    async def run_harness(request: HarnessRequest):
        runs.append(request)
        if request.run_id in reached:
            if set(first) <= {r.run_id for r in runs}:
                both.set()
            await beating(reached[request.run_id])
        return await by_name["run_harness"](request)

    @activity.defn(name="deliver_message")
    async def deliver_message(request: DeliverRequest) -> str:
        taken.append(request)
        if request.run_id in reached:
            reached[request.run_id].set()
        return "delivered"

    activities = [a for a in activities if _Definition.from_callable(a).name != "run_harness"]
    async with Worker(
        env.client, task_queue=QUEUE, workflows=[RunTask], activities=[*activities, run_harness, deliver_message]
    ):
        handle = await env.client.start_workflow(
            RunTask.run, RunTaskInput(task="", repo="", task_id=f"t-{name}"), id=f"run-task-{name}", task_queue=QUEUE
        )
        await asyncio.wait_for(both.wait(), timeout=30)
        named = await handle.query(RunTask.current_run_id)
        await handle.signal(
            RunTask.operator_message, OperatorMessage(message_id=7, text="Use the existing helper.", when="next_turn")
        )
        await handle.signal(RunTask.operator_message, OperatorMessage(message_id=9, text="1", when="choose"))
        await handle.result()
        history = await handle.fetch_history()

    assert sorted((t.run_id, t.message.message_id) for t in taken) == [(run_id, 7) for run_id in first]
    assert named in first, "make status and make watch find an attempt in progress"
    path = HISTORIES / f"{name}.json"
    if os.environ.get("MH_RECORD_HISTORIES") and not path.exists():
        path.write_text(_public(history.to_json()))
