"""A spoken conversation between a person and Muxxy (docs/technical-design.md, "Talk with Muxxy").

The console opens one socket, `WS /v1/me/talk`, and `hold` runs the conversation on it: it opens the model's
side through `ai.converse`, under the person's own `Work`, and passes sound and frames both ways. The model
answers only from what its tools return (talk_tools.py), and its instructions are the locked skill
`talk-with-muxxy`.

Between the console and the planner, sound is bytes both ways. The console sends `pages` first (what it can open
for the person, and the person's time zone), then `text` (words typed, or a suggestion pressed), `page` (the page
the person has open: talk_page.py), `form` (the form on its open page that voice can fill in, or null once there is
none: talk_form.py), `opened` and `filled` (what a page it was asked to open did, and a form it was asked to fill
in) and `end`. An older console also sends `commands` first, which is read and ignored. The planner sends
`started`, the gateway's own frames a person's screen draws (`PASSED`), `understood` for each thing Muxxy
understood, `suggest` (things the person can say: about their open page until they speak, then after each tool
call), `ask`, `answered`, `open` and `fill` (a question to show, the question over, the page to open, what to fill
in on the form and the button to press), `ending` when Muxxy stops listening (talk_ending.py), and last `ended`, with
why the conversation ended and what it cost. Each side ignores a frame it does not know, since a deploy runs an old
one of either beside a new one.

No sound and none of the words are kept. For each tool call, and each reply with none, the planner keeps one
line of what Muxxy understood, which holds no words either (talk_lines.py). One log line says who talked, for
how long, what it cost and which tools the model called.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import httpx
import psycopg

from meta_harness import access, ai, display, errors, inbound, owners, passes, prompts
from meta_harness.talk_frames import FAILED, LIMIT, OFF, QUIET, TIME, YOU
from meta_harness import talk_frames
from meta_harness import work as works
from meta_harness.config import skills as shipped_skills
from meta_harness.planner import (
    planning,
    talk_actions,
    talk_catalog,
    talk_ending,
    talk_form,
    talk_lines,
    talk_page,
    talk_tools,
    talk_turns,
    voice,
)

log = logging.getLogger("meta_harness.planner.talk")

# The locked skill that is the model's instructions. The prompt `talk` holds it.
SKILL = "talk-with-muxxy"
# The tool that searches the catalog of spoken entries.
FIND = "find"
# What the model is told of the person's role (config/prompts/talk_role.txt).
SYSADMIN = "The person is a sysadmin."
NOT_SYSADMIN = "The person is not a sysadmin, so what only a sysadmin can do is not theirs to do."
# The gateway's frames a person's screen draws, passed to the console as they are.
PASSED = frozenset({"transcript", "user_speech_started", "user_speech_ended", "interrupted", "turn_end"})
# The most words one typed frame may hold, and the most sound one frame may (the gateway's own limit).
MAX_TEXT, MAX_SOUND = 2000, 128 * 1024
# How long a console has to send its `pages` frame, which says the pages it can open. A console sends it as the
# socket opens. (The name is from when the first frame was `commands`.)
COMMANDS_WITHIN = 2.0
# How many times a conversation whose gateway socket was lost is opened again before the person is told. Each
# opening already retries its handshake, so more than one would leave the person in silence.
REOPENS = 1
# How many of the last things said a reopened conversation goes on from.
REMEMBERED = 40
# How often an open conversation checks that the person still has the access and role it opened with, and how many
# consecutive database errors end it.
ACCESS_CHECK_SECONDS = 1.0
ACCESS_CHECK_FAILURES = 3
ACCESS_RETRY_SECONDS = 0.1
# What the person reads for each way a conversation ends that needs no more words (talk_frames.py names them).
SAYS = {
    YOU: "You ended the conversation.",
    TIME: "The conversation reached its time limit. Press Talk with Muxxy to start another.",
    QUIET: "The conversation ended after a long silence. Press Talk with Muxxy to start another.",
}
REVOKED_SAYS = {
    access.Revoked.DEPROVISIONED: "Your access to Muxxy ended. Ask an admin if you still need it.",
    access.Revoked.DEMOTED: "Your role changed. Reload the page and press Talk with Muxxy to start another.",
}
ENDED_BY_MODEL = "The model ended the conversation. Press Talk with Muxxy to start another."
BROKE = "Muxxy could not go on with the conversation. Press Talk with Muxxy to start another."
# The gateway's reasons for ending one (`session.ended`), as the names above.
GATEWAY_REASONS = {"client": YOU, "max_duration": TIME, "idle": QUIET}


def check_settings() -> None:
    """Raises RuntimeError when the conversation's skill is missing or not locked."""
    shipped_skills.check_locked([SKILL])


def instructions() -> prompts.Prompt:
    """What the model is told (config/prompts/talk_role.txt): the locked skill, the planner's voice, then the person's role."""
    return prompts.render(
        "talk_role",
        skill=shipped_skills.shipped_text(SKILL),
        voice=voice.tone_and_detail(planning.settings()),
        role=SYSADMIN if works.current().is_admin else NOT_SYSADMIN,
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
    # Its id at the gateway, and what it has cost over every opening.
    id: str = ""
    usd: Decimal = Decimal(0)
    # Set once the model's side has opened for the first time and the console was told so (`started`). A console from
    # before `pages` may send its first frame sooner, and that frame waits for this.
    opened: asyncio.Event = field(default_factory=asyncio.Event)
    # The last things said, for a conversation opened again to go on from. Kept only while it runs.
    said: list[dict[str, str]] = field(default_factory=list)
    # Why it ended and what the person reads, once it has.
    reason: str = ""
    says: str = ""
    # The console's side of the conversation, and each call under way.
    console: talk_actions.Console = field(init=False)
    runs: set[asyncio.Task[Any]] = field(default_factory=set)
    # The conversation's own id, which its lines of what Muxxy understood are kept by, and the person's work they
    # are kept under.
    conversation: str = ""
    work: works.Work = field(default_factory=works.current)
    # Whether the person has spoken in this conversation: what the model does before that answers nothing they said,
    # so it has no line. And whether they have spoken with no tool called since: a turn that ends so was a reply with
    # no tool call, which has its line too.
    talked: bool = False
    heard: bool = False
    # Which of the model's turns answers what the person last said, for the model's side open now.
    turns: talk_turns.Turns = field(default_factory=talk_turns.Turns)
    # How long Muxxy has listened with nothing useful heard.
    listening: talk_ending.Listening = field(default_factory=talk_ending.Listening)
    # Database pool for checking that the person's access and role still hold; None in tests without a database.
    pool: Any = None
    guard: access.Guard = field(init=False)
    revoked: access.Revoked | None = None

    def __post_init__(self) -> None:
        self.conversation = self.session.conversation
        self.console = talk_actions.Console(functools.partial(_to, self.person), allowed=self.allowed)
        self.guard = access.Guard(self.work.for_user, self.work.role)

    async def allowed(self) -> bool:
        """Whether the person still has the access and role the conversation opened with, asked just before a change."""
        return not await _check_revoked(self)

    def spoke(self, words: str | None = None) -> None:
        """Notes that the person has said something: a command may run, and what Muxxy does next has its line.
        words: what they typed or pressed. Words said aloud come later, as a transcript."""
        self.talked = self.heard = True
        self.console.speaks(words)
        self.turns.spoke()
        self.listening.spoke(typed=words is not None)


def _open_access(held: _Held) -> access.Revoked | None:
    if held.pool is None or not held.guard.user:
        return None
    with held.pool.connection() as conn:
        now = held.guard.open(conn)
    if now is access.Standing.DEPROVISIONED:
        return access.Revoked.DEPROVISIONED
    if now is access.Standing.DEMOTED:
        return access.Revoked.DEMOTED
    return None


def _revoked_now(held: _Held) -> access.Revoked | None:
    if held.pool is None or not held.guard.user:
        return None
    with held.pool.connection() as conn:
        return held.guard.revoked(conn)


def _mark_revoked(held: _Held, revoked: access.Revoked) -> None:
    held.revoked = revoked
    held.reason, held.says = OFF, REVOKED_SAYS[revoked]


def _access_error() -> errors.OutsideError:
    return errors.OutsideError("Muxxy could not check your access.", "Press Talk with Muxxy again.")


async def _run_access_check(held: _Held, fn: Callable[[_Held], access.Revoked | None]) -> access.Revoked | None:
    """Runs one access check, retrying transient database errors before failing closed."""
    for attempt in range(1, ACCESS_CHECK_FAILURES + 1):
        try:
            return await asyncio.to_thread(fn, held)
        except psycopg.Error as err:
            if attempt >= ACCESS_CHECK_FAILURES:
                raise _access_error() from err
            log.warning(
                "talk: access check for %s failed (try %d of %d): %s",
                held.guard.user,
                attempt,
                ACCESS_CHECK_FAILURES,
                err,
                extra={"problem": "outside"},
            )
            await asyncio.sleep(ACCESS_RETRY_SECONDS * attempt)
    return None


async def _check_revoked(held: _Held) -> bool:
    """Checks whether this conversation's access was revoked; marks the ending when it was."""
    if held.revoked is not None:
        return True
    if held.pool is None or not held.guard.user:
        return False
    revoked = await _run_access_check(held, _revoked_now)
    if revoked is None:
        return False
    _mark_revoked(held, revoked)
    return True


async def _watch_access(held: _Held) -> None:
    """Ends an open conversation promptly if the person is deprovisioned or demoted from admin."""
    failures = 0
    while True:
        await asyncio.sleep(ACCESS_CHECK_SECONDS)
        if held.revoked is not None:
            return
        try:
            revoked = await asyncio.to_thread(_revoked_now, held)
        except psycopg.Error as err:
            failures += 1
            log.warning(
                "talk: access check for %s failed (%d of %d): %s",
                held.guard.user,
                failures,
                ACCESS_CHECK_FAILURES,
                err,
                extra={"problem": "outside"},
            )
            if failures >= ACCESS_CHECK_FAILURES:
                raise _access_error() from err
            continue
        failures = 0
        if revoked is not None:
            _mark_revoked(held, revoked)
            return


async def _to(person: inbound.Socket, kind: str, **fields: Any) -> None:
    await person.send(json.dumps({"type": kind, **fields}))


async def _shows(held: _Held, frame: dict[str, Any]) -> None:
    """Keeps the page the person has open now, as a `page` frame says it. A page that shows another goal or task than
    the one before moves the conversation onto it, since that is the one the person now means. A change of tab moves
    nothing, and neither does a page that shows no goal or task: the conversation stays on the one last spoken of."""
    session = held.session
    pages = session.catalog.pages(session.conversation) if session.catalog is not None else []
    before, session.page = session.page, talk_page.at(frame, pages)
    now = session.page
    if (now.goal or now.task) and (now.goal, now.task) != (before.goal, before.task):
        session.on(goal=now.goal, task=now.task)
    await _offers_first(held)


async def _offers_first(held: _Held) -> None:
    """Gives the console things the person can say about their open page, while they have said nothing yet. A page
    that comes before the conversation has opened is offered as it opens, since a console shows no suggestion sooner."""
    if held.opened.is_set() and not held.talked:
        await _to(held.person, "suggest", say=talk_tools.on_page(held.session.page))


async def _taken(held: _Held, frame: str | bytes) -> bool:
    """Takes one frame the person sent. False when it ends the conversation."""
    if held.revoked is not None:
        return False
    talk = held.talk
    try:
        if isinstance(frame, bytes):
            if talk is not None and len(frame) <= MAX_SOUND:
                await talk.send(frame)
            return True
        try:
            sent = json.loads(frame)
        except ValueError:
            return True
        kind = sent.get("type") if isinstance(sent, dict) else None
        if kind == "end":
            return False
        if kind == "page":
            await _shows(held, sent)
        elif kind == "form":
            held.console.shows(sent.get("form"))
        elif kind in ("opened", "filled"):
            if await _check_revoked(held):
                return False
            talk_actions.answered(held.console, sent)
        elif kind == "text" and talk is not None and str(sent.get("text") or "").strip():
            if await _check_revoked(held):
                return False
            # Words typed or a suggestion pressed, such as Yes: the person has spoken.
            held.spoke(str(sent["text"]))
            await talk.send({"type": "text", "text": str(sent["text"]).strip()[:MAX_TEXT]})
    except ai.AiError:
        # The model's side is gone. What is sent meanwhile is dropped, and the other side decides what next.
        pass
    return True


def _zone_sent(frame: dict[str, Any]) -> str:
    """The person's time zone, as a console's `pages` frame holds it. "" for none, as an older console sends, and for
    one the services do not know, so a time is then said in the deployment's zone and the conversation goes on."""
    zone = frame.get("zone")
    return zone if isinstance(zone, str) and zone in display.time_zones() else ""


async def _first(held: _Held) -> tuple[bool, str | bytes | None]:
    """Takes what a console sends before the conversation opens: its pages and the person's time zone, once. An older
    console sends a `commands` frame first, which is ignored. Returns whether the person is still there, and their
    first frame when it is something else, for `_from_person` to take: a console from before pages sends its open page
    first, and has none. A console that sends no pages is waited for no longer than `COMMANDS_WITHIN` in all."""
    deadline = time.monotonic() + COMMANDS_WITHIN
    while True:
        try:
            frame = await asyncio.wait_for(held.person.receive(), max(deadline - time.monotonic(), 0))
        except TimeoutError:
            return True, None
        if frame is None:
            return False, None
        try:
            loaded = json.loads(frame) if isinstance(frame, str) else None
        except ValueError:
            loaded = None
        sent: dict[str, Any] = loaded if isinstance(loaded, dict) else {}
        kind = sent.get("type")
        if kind == "commands":
            continue
        if kind != "pages":
            return True, frame
        held.session.zone = _zone_sent(sent)
        if held.session.catalog is not None:
            # This conversation's own pages: no other conversation finds them.
            held.session.catalog.set_pages(held.conversation, talk_catalog.pages_sent(sent))
        return True, None


async def _from_person(held: _Held, first: str | bytes | None = None) -> None:
    """Passes what the person sends to the model until they end the conversation or leave. first: a frame
    they sent before the model's side opened."""
    if first is not None:
        await held.opened.wait()
    frame = first if first is not None else await held.person.receive()
    while frame is not None and await _taken(held, frame):
        frame = await held.person.receive()


async def _understood(held: _Held, line: talk_lines.Line, call: str = "") -> None:
    """Keeps the line of what Muxxy understood, then shows it to the person (the `understood` frame). Kept first, since
    the end of a conversation stops what is still under way: a line the person saw is in their log, unless its write
    failed. call: the tool call's id, when it was one."""
    await talk_lines.keep(held.work, line)
    await held.person.send(json.dumps(line.frame(call)))


async def _answered(
    held: _Held,
    talk: ai.Conversation,
    call: dict[str, Any],
    name: str,
    result: dict[str, Any],
    failed: bool,
    took: talk_tools.Took,
) -> None:
    """Keeps the line of what Muxxy understood of a tool call and shows it to the person, then gives the model its
    result and the console what the person can say next. A call made before the person has spoken has no line."""
    line = talk_lines.called(held.conversation, name, result, failed, took) if held.talked else None
    if line is not None:
        if line.ended != talk_lines.MISSED:
            held.listening.helped()
        await _understood(held, line, str(call.get("tool_call_id") or ""))
    await talk.send(
        {"type": "tool_result", "tool_call_id": call.get("tool_call_id"), "result": result, "is_error": failed}
    )
    await _to(held.person, "suggest", say=talk_tools.said_next(held.session, name, result, failed))


# A tool that runs beside the model's frames: what the call gave, and where to note what the planner made of it.
Beside = Callable[[Any, talk_tools.Took], Awaitable[tuple[dict[str, Any], bool]]]


def _beside(held: _Held) -> dict[str, Beside]:
    """The tools that run beside the model's frames, by name, so a slow search, route or page never holds the model's
    voice or a spoken yes. Each runs as the person the conversation is for."""
    session, console, work = held.session, held.console, held.work
    return {
        FIND: lambda given, took: talk_tools.answer(session, FIND, given, took),
        talk_actions.TOOL: lambda given, took: talk_actions.ask(session, work, given, took),
        talk_actions.DO: lambda given, took: talk_actions.do(session, console, work, given, took),
        talk_actions.OPEN: lambda given, took: talk_actions.open_page(session, console, given, took),
        talk_actions.FORM: lambda given, took: talk_actions.fill_form(session, console, work, given, took),
    }


async def _runs(held: _Held, talk: ai.Conversation, call: dict[str, Any], name: str, tool: Beside) -> None:
    """Answers one call to a tool that runs beside the model's frames."""
    took = talk_tools.Took()
    with held.listening.working():
        result, failed = await tool(call.get("input"), took)
        if held.revoked is not None:
            # The conversation is ending: neither the model nor the page is told more.
            return
        try:
            await _answered(held, talk, call, name, result, failed, took)
        except ai.AiError:
            # The model's side went while the tool ran. What it did stands, the page shows it, and the person can ask
            # again.
            pass


async def _stops(held: _Held, call: dict[str, Any]) -> None:
    """Ends the conversation because the person asked Muxxy to stop listening. A tool call still under way finishes
    first, so a change asked for in the same breath is made and has its line."""
    # Nothing more the person says goes to the model.
    held.talk = None
    held.session.called.append(talk_ending.STOP)
    if held.runs:
        await asyncio.wait(set(held.runs), timeout=talk_ending.FINISH_SECONDS)
    if held.talked:
        line = talk_lines.called(held.conversation, talk_ending.STOP, {"ran": True}, False, talk_tools.Took())
        await _understood(held, line, str(call.get("tool_call_id") or ""))
    held.reason = YOU
    await _to(held.person, talk_ending.ENDING)


async def _hears_nothing(held: _Held) -> None:
    """Returns once Muxxy has listened long enough with nothing useful heard."""
    await held.opened.wait()
    while (left := held.listening.left(replying=held.turns.due)) > 0:
        await asyncio.sleep(min(left, talk_ending.LOOK_SECONDS))


async def _from_model(held: _Held, talk: ai.Conversation) -> None:
    """Passes the model's sound and frames to the person, and answers its tool calls, until its side ends."""
    beside = _beside(held)
    async for frame in talk:
        if isinstance(frame, bytes):
            held.listening.plays(frame)
            await held.person.send(frame)
            continue
        kind = frame.get("type")
        if kind == "session.started":
            held.id = talk.id
            held.turns = talk_turns.Turns()
            held.listening.opened(frame.get("output_sample_rate_hertz"))
            if not held.opened.is_set():
                await _to(
                    held.person,
                    "started",
                    input_rate=frame.get("input_sample_rate_hertz"),
                    output_rate=frame.get("output_sample_rate_hertz"),
                    max_seconds=frame.get("max_session_seconds"),
                )
                held.opened.set()
                await _offers_first(held)
        elif kind == "tool_call":
            if await _check_revoked(held):
                return
            # What the person said led to a call, and the call's own line says what Muxxy understood.
            held.heard = False
            held.turns.call()
            name = str(frame.get("name") or "")
            if name == talk_ending.STOP:
                await _stops(held, frame)
                return
            if (tool := beside.get(name)) is not None:
                running = passes.once(f"talk: {name}", _runs(held, talk, frame, name, tool), everywhere=True)
                held.runs.add(running)
                running.add_done_callback(held.runs.discard)
                continue
            took = talk_tools.Took()
            with held.listening.working():
                result, failed = await talk_tools.answer(held.session, name, frame.get("input"), took)
                await _answered(held, talk, frame, name, result, failed, took)
        elif kind == "session.ended":
            held.reason = GATEWAY_REASONS.get(str(frame.get("reason") or ""), FAILED)
        elif kind in PASSED:
            if kind == "user_speech_started":
                held.turns.speaking()
                held.listening.speaking = True
            elif kind == "interrupted":
                held.listening.cut_off()
            elif kind == "user_speech_ended":
                if await _check_revoked(held):
                    return
                held.spoke()
            elif kind == "turn_end" and held.turns.ended():
                # A question the person answered without a yes is over.
                await talk_actions.passed_by(held.console)
                if held.heard:
                    # The person spoke, and Muxxy answered with no tool call.
                    held.heard = False
                    line = talk_lines.replied(held.conversation)
                    await _understood(held, line)
            if kind == "transcript" and frame.get("final") and frame.get("role") == "user":
                if await _check_revoked(held):
                    return
                # An answer's words, which the planner reads for itself before a question's command runs.
                held.console.hears(str(frame.get("text") or ""))
            if kind == "transcript" and frame.get("final") and str(frame.get("text") or "").strip():
                held.said.append({"role": str(frame.get("role") or "assistant"), "text": str(frame["text"])})
                del held.said[:-REMEMBERED]
            await held.person.send(json.dumps(frame))


async def _run(held: _Held, model: str, transport: httpx.AsyncBaseTransport | None) -> None:
    """Holds the conversation to its end, opening the model's side again when its socket is lost."""
    here, first = await _first(held)
    if not here:
        held.reason = YOU
        return
    if await _check_revoked(held):
        return
    system = instructions()
    tools = [*talk_tools.schemas(), talk_actions.OPEN_SCHEMA, talk_form.FORM_SCHEMA, talk_ending.STOP_SCHEMA]
    mine = works.current()
    # What the person sends is read from the first opening to the end, across every opening after it.
    up: asyncio.Task[None] | None = None
    try:
        for tries_left in range(REOPENS, -1, -1):
            talk = ai.converse(mine, model, system=system, tools=tools, history=list(held.said), transport=transport)
            try:
                async with talk:
                    held.talk = talk
                    # This copy's own conversation: its frames run wherever the person's socket is.
                    up = up or passes.awaited("talk: what the person sends", _from_person(held, first), everywhere=True)
                    down = passes.awaited("talk: what the model sends", _from_model(held, talk), everywhere=True)
                    watch = (
                        passes.awaited("talk: check access", _watch_access(held), everywhere=True)
                        if held.pool is not None and held.guard.user
                        else None
                    )
                    hush = passes.awaited("talk: hear nothing useful", _hears_nothing(held), everywhere=True)
                    active = {up, down, hush} | ({watch} if watch is not None else set())
                    try:
                        await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
                        if watch is not None and watch.done():
                            watch.result()
                        elif down.done():
                            down.result()
                        elif hush.done() and not held.revoked:
                            hush.result()
                            held.reason, held.says = QUIET, talk_ending.NOTHING_HEARD
                            await _to(held.person, talk_ending.ENDING)
                        elif not held.revoked:
                            up.result()
                            # The person ended it or left. Leaving the block ends the model's side.
                            held.reason = YOU
                    finally:
                        # Stop forwarding to the gateway before `talk.__aexit__` waits for its closing report.
                        held.talk = None
                        # A call still under way has no model to answer: the console's word on it is dropped.
                        if held.revoked is not None:
                            await passes.ended(up, down, watch, hush, *held.runs)
                        else:
                            await passes.ended(down, watch, hush, *held.runs)
            except ai.AiError as err:
                if held.revoked is not None:
                    return
                # Lost with no word from the gateway: open it again before the person is told.
                if (
                    err.status is None
                    and held.opened.is_set()
                    and tries_left
                    and up is not None
                    and not up.done()
                    and not await _check_revoked(held)
                ):
                    continue
                if held.revoked is not None:
                    return
                raise
            finally:
                # After the block, which reads the gateway's last report of what it cost.
                held.talk = None
                held.usd += talk.usd
            if held.revoked is None and talk.stopped is not None:
                held.reason, held.says = LIMIT, errors.told(talk.stopped, "WS", held.person.path)[1]
            return
    finally:
        await passes.ended(up)


async def hold(
    person: inbound.Socket,
    session: talk_tools.Session,
    model: str,
    can: dict[str, Any],
    transport: httpx.AsyncBaseTransport | None = None,
    pool: Any = None,
) -> None:
    """Runs one conversation on a person's socket and closes it. model: the Talk with Muxxy job's, "" when it
    has none. can: whether the person may talk (`talk_api.standing`). Every way it ends is told to the person in
    one `ended` frame: why, in a sentence that says what to do, and what it cost."""
    held = _Held(person, session, pool=pool)
    try:
        initial = await _run_access_check(held, _open_access) if held.pool is not None and held.guard.user else None
        if initial is not None:
            _mark_revoked(held, initial)
        elif model and not can.get("enabled"):
            held.reason, held.says = OFF, needs_key(can)
        else:
            if session.catalog is not None:
                await asyncio.to_thread(session.catalog.refresh)
            await _run(held, model, transport)
    except errors.MuxxyError as err:
        # No model, a spend limit reached before it opened, no key, or the gateway's failure: each says what to
        # do. It is logged and worded as an API's answer is (errors.told).
        held.reason, held.says = (FAILED if held.opened.is_set() else OFF), errors.told(err, "WS", person.path)[1]
    except Exception as err:  # noqa: BLE001 - the person is still told that it ended
        log.error(
            "talk: a conversation failed: %s: %s", type(err).__name__, err, exc_info=err, extra={"problem": "defect"}
        )
        held.reason, held.says = FAILED, BROKE
    if session.catalog is not None:
        session.catalog.drop_pages(session.conversation)
    reason = held.reason or FAILED
    await person.send(talk_frames.ended(reason, held.says or SAYS.get(reason, ENDED_BY_MODEL), str(held.usd)))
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
