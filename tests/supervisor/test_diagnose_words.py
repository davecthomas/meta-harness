"""The supervisor's reading of a failure is shown on the task's page: its why goes through the writing pass."""

import asyncio

import httpx

from meta_harness import work
from meta_harness.planner import updates
from meta_harness.run_service import writing
from meta_harness.supervisor import diagnose


def test_a_diagnosis_why_is_said_after_the_writing_pass(monkeypatch):
    monkeypatch.setenv("GATEWAY_URL", "http://gateway")
    monkeypatch.setenv("GATEWAY_API_KEY", "k")
    monkeypatch.setattr(updates, "settings", lambda: {"model": "claude:test-model"})

    async def check_all(texts, transport=None, **how):
        return [writing.Outcome(text="The host was down.", before=t, kept=True) for t in texts]

    monkeypatch.setattr(writing, "check_all", check_all)

    def handler(request: httpx.Request) -> httpx.Response:
        data = {"kind": diagnose.TRANSIENT, "why": "The host, crucially, was down."}
        return httpx.Response(200, json={"finish_reason": "complete", "data": data, "usd_cost": "0.0001"})

    with work.Work.for_deployment("a test").run():
        kind, why, _, _ = asyncio.run(diagnose.diagnose("connection reset", httpx.MockTransport(handler)))
    assert (kind, why) == (diagnose.TRANSIENT, "The host was down.")
