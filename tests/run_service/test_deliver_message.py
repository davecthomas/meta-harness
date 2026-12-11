"""deliver_message says when the run's harness server did not take a message, apart from any other answer.

Only the workflow knows whether the run is still to come or has ended, so the activity says what it met and the
workflow decides (RunTask._deliver). While a run's sandbox starts, its container is not running, then its server has
no token, then it has no run: a message in any of those was dropped as if the run had ended.
"""

from contextlib import asynccontextmanager

import pytest

from meta_harness import remote
from meta_harness.run_service import harness_client, sandbox
from meta_harness.run_service.activities import NOT_TAKEN, deliver_message
from meta_harness.run_service.shared import DeliverRequest, OperatorMessage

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
