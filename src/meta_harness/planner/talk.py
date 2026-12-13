"""A spoken conversation between a person and Muxxy (docs/technical-design.md, "Talk with Muxxy").

The console opens one socket, `WS /v1/me/talk`, and `hold` runs the conversation on it: it opens the model's
side through `ai.converse`, under the person's own `Work`, and passes sound and frames both ways. The model
answers only from what its tools return (talk_tools.py), and its instructions are the locked skill
`talk-with-muxxy`.

Between the console and the planner, sound is bytes both ways. The console sends `text` (words typed, or a
suggestion pressed), `page` (the goal or the task its open page shows) and `end`. The planner sends `started`,
the gateway's own frames a person's screen draws (`PASSED`), `suggest` after each tool call (things the person
can say next), and last `ended`, with why the conversation ended and what it cost.

Nothing is kept: no sound and none of the words. One log line says who talked, for how long, what it cost and
which tools the model called.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import httpx

from meta_harness import ai, errors, inbound, owners, passes, prompts
from meta_harness import work as works
from meta_harness.config import skills as shipped_skills
from meta_harness.planner import planning, talk_tools, voice

log = logging.getLogger("meta_harness.planner.talk")

# The locked skill that is the model's instructions. The prompt `talk` holds it.
SKILL = "talk-with-muxxy"
# What opens every conversation, sent as typed words, so Muxxy speaks first.
OPENING = "What needs me?"
# The gateway's frames a person's screen draws, passed to the console as they are.
PASSED = frozenset({"transcript", "user_speech_started", "user_speech_ended", "interrupted", "turn_end"})
# The most words one typed frame may hold, and the most sound one frame may (the gateway's own limit).
MAX_TEXT, MAX_SOUND = 2000, 128 * 1024
# The longest id of a goal or a task a `page` frame may name.
ID_MOST = 64
# How many times a conversation whose gateway socket was lost is opened again before the person is told. Each
# opening already retries its handshake, so more than one would leave the person in silence.
REOPENS = 1
# How many of the last things said a reopened conversation goes on from.
REMEMBERED = 40
# Why a conversation ended, as the `ended` frame names it, and what the person reads for each.
YOU, TIME, QUIET, LIMIT, OFF, FAILED = "you", "time", "quiet", "limit", "off", "failed"
SAYS = {
    YOU: "You ended the conversation.",
    TIME: "The conversation reached its time limit. Press Talk with Muxxy to start another.",
    QUIET: "The conversation ended after a long silence. Press Talk with Muxxy to start another.",
}
ENDED_BY_MODEL = "The model ended the conversation. Press Talk with Muxxy to start another."
BROKE = "Muxxy could not go on with the conversation. Press Talk with Muxxy to start another."
# The gateway's reasons for ending one (`session.ended`), as the names above.
GATEWAY_REASONS = {"client": YOU, "max_duration": TIME, "idle": QUIET}


def check_settings() -> None:
    """Raises RuntimeError when the conversation's skill is missing or not locked."""
    shipped_skills.check_locked([SKILL])


def instructions() -> prompts.Prompt:
    """What the model is told (config/prompts/talk.txt): the locked skill, then the planner's voice."""
    return prompts.render(
        "talk", skill=shipped_skills.shipped_text(SKILL), voice=voice.tone_and_detail(planning.settings())
    )


def needs_key(can: dict[str, Any]) -> str:
    """What a person with no key for the conversation's model reads. can: `talk_api.standing`'s answer."""
    names = " or ".join(provider["name"] for provider in can.get("providers") or []) or "model"
    return (
        f"Talking with Muxxy runs on your own {names} key, and you have not set one. "
        "Add it in Settings, under Model keys."
    )


@dataclass
class _Held:
    """One conversation as `hold` keeps it while it runs."""

    person: inbound.Socket
    session: talk_tools.Session
    started: float = field(default_factory=time.monotonic)
    # The model's side now, for the person's frames: it changes when a lost conversation is opened again.
    talk: ai.Conversation | None = None
    # Its id at the gateway, what it has cost over every opening, and whether Muxxy has been asked to open it.
    id: str = ""
    usd: Decimal = Decimal(0)
    opened: bool = False
    # The last things said, for a conversation opened again to go on from. Kept only while it runs.
    said: list[dict[str, str]] = field(default_factory=list)
    # Why it ended and what the person reads, once it has.
    reason: str = ""
    says: str = ""


async def _to(person: inbound.Socket, kind: str, **fields: Any) -> None:
    await person.send(json.dumps({"type": kind, **fields}))


async def _from_person(held: _Held) -> None:
    """Passes what the person sends to the model until they end the conversation or leave."""
    while True:
        frame = await held.person.receive()
        if frame is None:
            return
        talk = held.talk
        try:
            if isinstance(frame, bytes):
                if talk is not None and len(frame) <= MAX_SOUND:
                    await talk.send(frame)
                continue
            try:
                sent = json.loads(frame)
            except ValueError:
                continue
            kind = sent.get("type") if isinstance(sent, dict) else None
            if kind == "end":
                return
            if kind == "page":
                # The page the person has open now: "this goal" means the one it shows.
                held.session.on(goal=str(sent.get("goal") or "")[:ID_MOST], task=str(sent.get("task") or "")[:ID_MOST])
                continue
            if kind == "text" and talk is not None and str(sent.get("text") or "").strip():
                await talk.send({"type": "text", "text": str(sent["text"]).strip()[:MAX_TEXT]})
        except ai.AiError:
            # The model's side is gone. What is sent meanwhile is dropped, and the other side decides what next.
            continue


async def _from_model(held: _Held, talk: ai.Conversation) -> None:
    """Passes the model's sound and frames to the person, and answers its tool calls, until its side ends."""
    async for frame in talk:
        if isinstance(frame, bytes):
            await held.person.send(frame)
            continue
        kind = frame.get("type")
        if kind == "session.started":
            held.id = talk.id
            if not held.opened:
                held.opened = True
                await _to(
                    held.person,
                    "started",
                    input_rate=frame.get("input_sample_rate_hertz"),
                    output_rate=frame.get("output_sample_rate_hertz"),
                    max_seconds=frame.get("max_session_seconds"),
                )
                await talk.send({"type": "text", "text": OPENING})
        elif kind == "tool_call":
            name = str(frame.get("name") or "")
            result, failed = await talk_tools.answer(held.session, name, frame.get("input"))
            await talk.send(
                {
                    "type": "tool_result",
                    "tool_call_id": frame.get("tool_call_id"),
                    "result": result,
                    "is_error": failed,
                }
            )
            await _to(held.person, "suggest", say=talk_tools.said_next(name, result, failed))
        elif kind == "session.ended":
            held.reason = GATEWAY_REASONS.get(str(frame.get("reason") or ""), FAILED)
        elif kind in PASSED:
            if kind == "transcript" and frame.get("final") and str(frame.get("text") or "").strip():
                held.said.append({"role": str(frame.get("role") or "assistant"), "text": str(frame["text"])})
                del held.said[:-REMEMBERED]
            await held.person.send(json.dumps(frame))


async def _over(*tasks: asyncio.Task[Any]) -> None:
    """Stops what is still running of a conversation's two sides and waits until each has stopped, so nothing
    reads or writes a socket that is about to be closed."""
    passes.stop(*tasks)
    await asyncio.gather(*tasks, return_exceptions=True)


async def _run(held: _Held, model: str, transport: httpx.AsyncBaseTransport | None) -> None:
    """Holds the conversation to its end, opening the model's side again when its socket is lost."""
    system, tools = instructions(), talk_tools.schemas()
    mine = works.current()
    # What the person sends is read from the first opening to the end, across every opening after it.
    up: asyncio.Task[None] | None = None
    try:
        for tries_left in range(REOPENS, -1, -1):
            talk = ai.converse(mine, model, system=system, tools=tools, history=list(held.said), transport=transport)
            try:
                async with talk:
                    held.talk = talk
                    up = up or passes.awaited("talk: what the person sends", _from_person(held))
                    down = passes.awaited("talk: what the model sends", _from_model(held, talk))
                    try:
                        await asyncio.wait({up, down}, return_when=asyncio.FIRST_COMPLETED)
                        if down.done():
                            down.result()
                        else:
                            # The person ended it or left. Leaving the block ends the model's side.
                            held.reason = YOU
                    finally:
                        await _over(down)
            except ai.AiError as err:
                # Lost with no word from the gateway: open it again before the person is told.
                if err.status is None and held.opened and tries_left and up is not None and not up.done():
                    continue
                raise
            finally:
                # After the block, which reads the gateway's last report of what it cost.
                held.talk = None
                held.usd += talk.usd
            if talk.stopped is not None:
                held.reason, held.says = LIMIT, errors.told(talk.stopped, "WS", held.person.path)[1]
            return
    finally:
        if up is not None:
            await _over(up)


async def hold(
    person: inbound.Socket,
    session: talk_tools.Session,
    model: str,
    can: dict[str, Any],
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    """Runs one conversation on a person's socket and closes it. model: the Talk with Muxxy job's, "" when it
    has none. can: whether the person may talk (`talk_api.standing`). Every way it ends is told to the person in
    one `ended` frame: why, in a sentence that says what to do, and what it cost."""
    held = _Held(person, session)
    try:
        if model and not can.get("enabled"):
            held.reason, held.says = OFF, needs_key(can)
        else:
            await _run(held, model, transport)
    except errors.MuxxyError as err:
        # No model, a spend limit reached before it opened, no key, or the gateway's failure: each says what to
        # do. It is logged and worded as an API's answer is (errors.told).
        held.reason, held.says = (FAILED if held.opened else OFF), errors.told(err, "WS", person.path)[1]
    except Exception as err:  # noqa: BLE001 - the person is still told that it ended
        log.error(
            "talk: a conversation failed: %s: %s", type(err).__name__, err, exc_info=err, extra={"problem": "defect"}
        )
        held.reason, held.says = FAILED, BROKE
    reason = held.reason or FAILED
    await _to(person, "ended", reason=reason, says=held.says or SAYS.get(reason, ENDED_BY_MODEL), usd=str(held.usd))
    await person.close()
    log.info(
        "talk: %s talked with Muxxy for %d seconds (conversation %s): it ended by %s, cost $%s and called %s",
        owners.asking() or "an operator",
        time.monotonic() - held.started,
        held.id or "never opened",
        reason,
        held.usd,
        ", ".join(session.called) or "no tool",
    )
