"""Optional work beside a run. An offer belongs to one invocation, never to a cached run ID."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from meta_harness import clients, passes
from meta_harness.chatroom.client import Offer
from meta_harness.run_service.shared import HarnessRequest
from meta_harness.tasks import kinds

HANDOFF = "Chatroom handoff"
MAX_IN_FLIGHT = 8
log = logging.getLogger(__name__)


def _start[T](stage: str, call: Callable[[], Awaitable[T]]) -> asyncio.Task[T | None] | None:
    """Take a free place or drop the work. No queue of notes builds up during an outage."""
    if len(passes.running(HANDOFF)) >= MAX_IN_FLIGHT:
        return None

    async def attempt() -> T | None:
        try:
            return await call()
        except Exception as err:  # A refusal can echo the note. Keep it out of pass status and logs.
            log.warning("Chatroom %s failed: %s", stage, type(err).__name__, extra={"problem": "outside"})
            return None

    return passes.once(HANDOFF, attempt(), everywhere=True)


def check(request: HarnessRequest) -> asyncio.Task[Offer | None] | None:
    """Start the check beside the clone. Only Chatroom can verify the live attempt and its owner's consent."""
    # A security review is the one run on a repo that never receives its guidance.
    if (
        not request.task_id
        or not request.repo
        or not request.guidance
        or request.reads
        or request.task_type == "smoke"
        or (request.task_type != "plan" and request.task_kind in (kinds.PLAN_REVIEW, kinds.DOCUMENT_REVIEW))
        or not clients.has_key()
    ):
        return None
    task, run, repo = request.task_id, request.run_id, request.repo
    return _start("offer", lambda: clients.chatroom().offer(task, run, repo))


def ready(checking: asyncio.Task[Offer | None] | None) -> Offer | None:
    """Use consent known at sandbox start. Chatroom can still check the finished work if consent arrives later."""
    if checking is None or not checking.done() or checking.cancelled():
        return None
    return checking.result()


def send(offer: Offer, frame: dict[str, Any]) -> bool:
    """Consume the first valid note, even when the pool is full. Never take an ID from the sandbox."""
    data = frame.get("data")
    if frame.get("run_id") != offer.run_id or not isinstance(data, dict) or data.keys() != {"text"}:
        return False
    text = data["text"]
    if not isinstance(text, str) or len(text) > 300 or not text.strip():
        return False
    if "\x00" in text or any("\ud800" <= char <= "\udfff" for char in text):
        return False
    _start("delivery", lambda: clients.chatroom().note(offer, text))
    return True
