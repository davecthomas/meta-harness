"""A live run never waits for Chatroom. Its private frame advances the cursor and goes nowhere public."""

import asyncio
import json
from dataclasses import asdict, replace
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from temporalio.testing import ActivityEnvironment

from meta_harness import clients, passes, remote
from meta_harness.chatroom.client import Offer
from meta_harness.config import advanced
from meta_harness.events.types import HARNESS_EVENT_TYPES
from meta_harness.run_service import activities, chatroom, harness_client, sandbox
from meta_harness.run_service.shared import Candidate, HarnessRequest

RUN = "task:run-1"
OFFER = Offer("task", RUN, "start-1", 3)
NOTE = "private-note"


def frame(seq: int, text: object = NOTE, run_id: str = RUN) -> dict[str, Any]:
    return {"id": seq, "run_id": run_id, "type": "chat_note", "data": {"text": text}}


class Run:
    """One activity, its fake pi server and the two calls to Chatroom."""

    def __init__(self) -> None:
        self.env = ActivityEnvironment()
        self.beats: list[dict[str, Any]] = []
        self.env.on_heartbeat = lambda progress: self.beats.append(progress.copy())
        self.box = sandbox.Sandbox("box", "http://pi.test", "token", "", True)
        self.status = 202
        self.body: dict[str, Any] = {}
        self.frames = [frame(1)]
        self.offer = AsyncMock(return_value=OFFER)
        self.note = AsyncMock()
        self.release = AsyncMock(return_value="")
        self.public = Mock()
        profile = {"image": "test", "tools": ["write"], "max_turns": 5, "max_minutes": 1}
        candidate = Candidate("test", "profile", "engine", "model", profile)
        self.request = HarnessRequest(
            RUN, "prompt", candidate, task_id="task", repo="owner/repo", branch="work", guidance=True
        )

    def server(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/run":
            self.body = json.loads(request.content)
            return httpx.Response(self.status, json={"status": "RUNNING"})
        if request.url.path == "/events":
            end = {
                "id": len(self.frames) + 1,
                "run_id": RUN,
                "type": "run_finished",
                "data": {"status": "FINISHED", "end_reason": "completed", "turns": 1},
            }
            return httpx.Response(200, text="".join(f"data: {json.dumps(e)}\n\n" for e in [*self.frames, end]))
        if request.url.path == "/record":
            return httpx.Response(200, json={"plan": [{"step": "Read", "status": "done"}]})
        assert request.url.path == "/usage"
        return httpx.Response(200, json={"failed_calls": 0, "input_tokens": 2, "output_tokens": 1, "usd": "0.01"})

    def harness(self, box: sandbox.Sandbox) -> remote.Remote:
        return remote.connect("harness", box.url, transport=httpx.MockTransport(self.server))

    async def run(self) -> None:
        async with asyncio.timeout(5):
            result = await self.env.run(activities.run_harness, self.request)
        assert result.status == "FINISHED" and result.plan == [{"step": "Read", "status": "done"}]
        assert result.reattached == (self.status == 200)
        assert NOTE not in repr([self.beats, asdict(result), self.public.mock_calls])
        self.release.assert_awaited()


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch) -> Run:
    run = Run()

    monkeypatch.setenv("MH_SERVICE_KEY", "service")
    monkeypatch.setattr(clients, "chatroom", lambda: run)
    monkeypatch.setattr(activities.run_grants, "gateway_key", lambda: "gateway")
    monkeypatch.setattr(activities, "_clone", AsyncMock())
    monkeypatch.setattr(activities, "_lease", AsyncMock(return_value=run.box))
    monkeypatch.setattr(activities, "_guidance", AsyncMock(return_value=""))
    monkeypatch.setattr(activities, "_issue_grant", AsyncMock(return_value="grant"))
    monkeypatch.setattr(activities, "_keep_start", AsyncMock())
    monkeypatch.setattr(activities, "_keep_end", AsyncMock())
    monkeypatch.setattr(activities, "_revoke_grant", AsyncMock(return_value="0.01"))
    monkeypatch.setattr(activities, "_release", run.release)
    monkeypatch.setattr(activities.disk_watch, "limit_gb", lambda: 10)
    monkeypatch.setattr(advanced, "value", lambda name: False)
    monkeypatch.setattr(harness_client, "client", run.harness)
    monkeypatch.setattr(activities, "_forward", run.public.forward)
    monkeypatch.setattr(activities, "_record", run.public.record)
    monkeypatch.setattr(harness_client, "describe", run.public.describe)
    run.public.describe.return_value = None
    return run


async def test_the_sandbox_exits_before_delivery_and_only_the_first_valid_note_leaves(
    run: Run, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    held = asyncio.Event()

    async def refuse(offer: Offer, text: str) -> None:
        await held.wait()
        raise RuntimeError(text)  # Even a service that echoes the note must not put it in pass errors.

    run.note.side_effect = refuse
    run.frames = [
        frame(1, run_id="other"),
        frame(2, " "),
        frame(3, "x" * 301),
        frame(4, {"text": NOTE}),
        {**frame(5), "data": {"text": NOTE, "repo": "other/repo"}},
        frame(6),
        frame(6),
        frame(7, "replacement"),
    ]
    try:
        await run.run()
        run.offer.assert_awaited_once_with("task", RUN, "owner/repo")
        assert run.body == {**activities.run_body(run.request, "grant"), "allow_chat_note": True}
        # Setup and cleanup also heartbeat, but only the stream advances the cursor.
        streaming = [p["last_event_id"] for p in run.beats if p.get("started") and not p.get("finished")]
        assert streaming == [0, 1, 2, 3, 4, 5, 6, 7]
        assert run.beats[-1]["last_event_id"] == run.beats[-1]["finished"]["id"] == 9
        for method in (run.public.record, run.public.forward, run.public.describe):
            assert method.call_count == 1 and method.call_args.args[-1]["type"] == "run_finished"
        assert len(passes.running(chatroom.HANDOFF)) == 1
    finally:
        held.set()
        await passes.settled()
    run.note.assert_awaited_once_with(OFFER, NOTE)
    assert "RuntimeError" in caplog.text
    assert NOTE not in caplog.text + capsys.readouterr().out + repr(passes.statuses())


async def test_recovering_a_finished_run_never_offers_or_delivers_its_note_again(run: Run) -> None:
    await run.run()
    await passes.settled()
    run.env.info = replace(run.env.info, attempt=2, heartbeat_details=(run.beats[-1],))
    run.status = 200
    run.body = {}
    await run.run()
    await passes.settled()
    assert run.body == {}
    run.offer.assert_awaited_once()
    run.note.assert_awaited_once_with(OFFER, NOTE)


async def test_an_offer_after_checkout_can_still_reach_the_new_sandbox(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    leasing = asyncio.Event()

    async def during_setup(*args: str) -> Offer:
        await leasing.wait()
        return OFFER

    async def lease(*args: object, **kwargs: object) -> sandbox.Sandbox:
        leasing.set()
        await asyncio.gather(*passes.running(chatroom.HANDOFF))
        return run.box

    monkeypatch.setattr(activities, "_lease", lease)
    run.offer.side_effect = during_setup
    await run.run()
    await passes.settled()
    assert run.body["allow_chat_note"] is True
    run.note.assert_awaited_once_with(OFFER, NOTE)


async def test_an_offer_after_sandbox_start_never_carries_over_to_a_reused_run_id(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, held = asyncio.Event(), asyncio.Event()

    async def slow(*args: str) -> Offer:
        started.set()
        await held.wait()
        return OFFER

    async def quick_clone(*args: object) -> None:
        await started.wait()

    with monkeypatch.context() as patch:
        patch.setattr(activities, "_clone", quick_clone)
        run.offer.side_effect = slow
        try:
            await run.run()
            assert started.is_set() and "allow_chat_note" not in run.body
        finally:
            held.set()
            await passes.settled()
        run.note.assert_not_called()
    newer = replace(OFFER, start_event_id="start-2", generation=5)
    run.offer.side_effect = None
    run.offer.return_value = newer
    await run.run()
    await passes.settled()
    run.note.assert_awaited_once_with(newer, NOTE)


@pytest.mark.parametrize(
    "case", ["disabled", "down", "unsigned", "busy", "retry", "heartbeat", "box", "reattached", "old image"]
)
async def test_missing_offers_and_reattachments_cannot_deliver_a_replayed_note(
    run: Run, case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if case == "disabled":
        run.offer.return_value = None
    elif case == "down":
        run.offer.side_effect = ConnectionError("offline")
    elif case == "unsigned":
        monkeypatch.delenv("MH_SERVICE_KEY")
    elif case == "busy":
        monkeypatch.setattr(chatroom, "MAX_IN_FLIGHT", 0)
    elif case == "retry":
        run.env.info = replace(run.env.info, attempt=2)
    elif case == "heartbeat":
        run.env.info = replace(run.env.info, heartbeat_details=({"started": True},))
    elif case == "box":
        run.box.created = False
    elif case == "reattached":
        run.status = 200  # The server, not the lease, first revealed the run already existed.
    elif case == "old image":
        run.frames = []  # It ignored the optional flag and sent only run_finished.
    await run.run()
    await passes.settled()
    if case not in ("reattached", "old image"):
        assert "allow_chat_note" not in run.body
    else:
        assert run.body["allow_chat_note"] is True
    run.note.assert_not_called()


@pytest.mark.parametrize("kind", ["", "plan_review", "document_review"])
async def test_planning_runs_can_send_a_note_before_any_code_changes(run: Run, kind: str) -> None:
    run.request = replace(run.request, task_type="plan", task_kind=kind)
    await run.run()
    await passes.settled()
    run.offer.assert_awaited_once_with("task", RUN, "owner/repo")
    assert run.body["allow_chat_note"] is True
    run.note.assert_awaited_once_with(OFFER, NOTE)


@pytest.mark.parametrize(
    "changes",
    [
        {"task_id": ""},
        {"repo": ""},
        {"task_type": "smoke"},
        {"task_kind": "plan_review"},
        {"task_kind": "document_review"},
        {"task_type": "plan", "reads": ["another/repo"]},
        {"reads": ["another/repo"]},
        {"guidance": False},  # Security review
    ],
)
async def test_an_ineligible_run_never_asks_for_an_offer(run: Run, changes: dict[str, Any]) -> None:
    assert chatroom.check(replace(run.request, **changes)) is None
    run.offer.assert_not_called()


async def test_a_full_pool_drops_offers_and_notes_instead_of_queueing_them(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chatroom, "MAX_IN_FLIGHT", 1)
    assert chatroom.send(OFFER, frame(1))
    assert chatroom.send(replace(OFFER, start_event_id="other"), frame(2, "later"))
    assert chatroom.check(run.request) is None
    await passes.settled()
    run.note.assert_awaited_once_with(OFFER, NOTE)
    run.offer.assert_not_called()


def test_a_private_frame_has_no_terminal_line_or_task_event() -> None:
    assert harness_client.describe(frame(1)) is None
    assert "chat_note" not in HARNESS_EVENT_TYPES
