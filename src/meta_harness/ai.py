"""Every call Muxxy's services make to an AI model (AGENTS.md).

A feature says what it wants: the work the call is for, the job, the model, the prompts and the shape of the
answer. This module does everything else, the same way for every call: it refuses work that named nobody to pay,
checks the spend limits, finds the HTTP Gateway, signs and sends the call under the payer's keys with the job's
fallbacks, retries, reads the answer, records each try with what it cost and which call it was, whether it answered
or failed, and fails with one error that says what to do.

Twelve features each did all of that by hand, and each did only the parts its author remembered: three checked
a spend limit, and one named no payer, which refused every Muxxy Health summary for a day (2026-12-05).

    answer = await ai.ask(work.current(), "report", model, system, prompt, SCHEMA, max_tokens=400)
    answer.data, answer.model, answer.usd, answer.call

A feature that cannot use every finished answer gives `ask` its `check`: a function that reads the answer's data and
says what is wrong with it. `ask` then asks again with what was wrong, so no feature checks an answer after the call
and leaves its next try to send the same request, which the gateway answers from its cache with the same answer.

A spoken conversation is one call that stays open (`converse`). The same holds for it: who pays, the limits, the
payer's keys, its cost.

    async with ai.converse(work.current(), model, system=instructions, tools=tools) as talk:
        async for frame in talk:
            ...
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx

from meta_harness import call_provenance, environment, errors, prompts, remote, retrying, spend, user_keys
from meta_harness.call_provenance import CallProvenance
from meta_harness.work import Work

log = logging.getLogger(__name__)

STRUCTURED = "/v1/structured"
# The most times one call asks a model: once, then again for each answer the caller's check rejects.
ASKS = 3
# What a request tells the gateway's response cache: give no kept answer, and keep this one in its place. A request
# that says nothing may get a kept answer, and its own is kept.
BYPASS = {"cache": "bypass"}
# The longest one model call may take. A call that plans or splits a large issue says so with `timeout`.
SECONDS = 60.0
# The gateway's socket for a spoken conversation, and the job a conversation is made and counted as.
SPOKEN, TALK = "/v1/speech-to-speech", "talk"
# How long a conversation that is being ended waits for the gateway's last report of what it cost.
LAST_REPORT_SECONDS = 5.0
# The header that names a request to the gateway, which keeps the id on its cost record and its log. An id the gateway
# does not accept is replaced with one of its own, which its answer gives.
REQUEST_ID = "X-Request-Id"
# What a close of the gateway's socket means as the status its HTTP routes answer with, which is how a failure
# is told apart everywhere else (outside.classify). Any other close is the gateway or the provider failing.
CLOSES = {4400: 400, 4401: 401, 4403: 403, 4408: 408, 4429: 429}


class AiError(errors.OutsideError):
    """A model call failed: the gateway or the provider did not answer, refused, or the model did not finish.
    `sent` says whether the call reached the gateway, so a caller that counts tries counts only those."""

    def __init__(
        self, what: str, do: str = "Try again.", sent: bool = True, finish: str = "", status: int | None = None
    ) -> None:
        self.sent = sent
        # The gateway's status and its own reason, when it answered with a failure.
        self.status, self.detail = status, ""
        # Why the model stopped, when it answered without finishing: "length" for an answer cut at its limit.
        self.finish = finish
        super().__init__(what, do)


# Whether a feature can use an answer: given its data, what is wrong with it, as a sentence the model can act on and a
# person can read, or None when nothing is. A check whose reading takes long, such as a script's, is awaited, so it does
# not hold up the service.
Check = Callable[[dict[str, Any]], str | None | Awaitable[str | None]]


class UnusableAnswer(errors.Fault):
    """The model finished each of its answers, and the caller's check rejected them all. Muxxy wrote the request and
    the check, so a request no answer satisfies is Muxxy's own fault, never an outage of the gateway or a provider.

    wrong: what the check said of the last answer. answer: that answer, with what every ask cost together, for a
    caller that goes on with what it can still use of it. asks: how many times the model was asked."""

    sent = True

    def __init__(self, wrong: str, answer: Answer, asks: int = ASKS) -> None:
        self.wrong, self.answer = wrong, answer
        super().__init__(
            f"Muxxy could not use the model's answer after {asks} {'try' if asks == 1 else 'tries'}. {wrong}",
            "Try again, and tell a sysadmin if it happens twice.",
        )


# How a call that reached the model or the gateway fails. All either says to do is try again, so a feature says its own
# next step in place of that. Every other error names a setting, a key or a limit, and its next step stays.
CALL_FAILED = (AiError, UnusableAnswer)


class NoModel(errors.SettingError):
    """The job has no model, or the gateway is not set: nothing can be asked until an admin sets it."""

    sent = False


class NoPayer(errors.Fault):
    """The work named nobody to pay for the call, not even the deployment, so it was not made."""

    sent = False


@dataclass(frozen=True)
class Answer:
    """What a model call gave back."""

    data: dict[str, Any]
    # The model that was asked, as engine:model.
    model: str
    # What the call cost, as the gateway said it: every ask of it, with every provider call each made, one that failed
    # before the model that answered included. A caller takes the cost from here, never from `raw`.
    usd: str
    # The gateway's whole answer, for a caller that reads more of it, such as its token counts.
    raw: dict[str, Any]
    # Which call answered: the gateway's id for it, and the model with its exact version.
    call: CallProvenance = CallProvenance()


def then(err: errors.MuxxyError, again: str) -> str:
    """A failed call's text with the feature's own next step in place of "Try again": what to press, or where to
    write it by hand. An error that names a setting or a limit keeps its own."""
    return f"{err.what} {again}" if isinstance(err, CALL_FAILED) else str(err)


def empty(data: dict[str, Any], *names: str) -> str | None:
    """What a check says of an answer that leaves a text empty, naming each such field, or None when all hold text."""
    left = [name for name in names if not str(data.get(name) or "").strip()]
    return f"It has no {' and no '.join(left)}." if left else None


def _gateway() -> tuple[str, str]:
    url, key = environment.GATEWAY_URL().rstrip("/"), environment.GATEWAY_API_KEY()
    if not (url and key):
        raise NoModel(
            "This service has no HTTP Gateway set, so it cannot call a model.",
            "A sysadmin sets GATEWAY_URL and GATEWAY_API_KEY in the service's environment and restarts it.",
        )
    return url, key


def gateway_configured() -> bool:
    """Whether this service has an address and key for model calls, without sending a request."""
    try:
        _gateway()
    except NoModel:
        return False
    return True


def _checked(work: Work, job: str) -> None:
    """Refuses a call no one pays for, and one over a spend limit."""
    if not (work.named or work.payer_named):
        raise NoPayer(
            f"A {job} model call named nobody to pay for it, so Muxxy did not make it.",
            "This is a fault in Muxxy. Send this message to a sysadmin.",
        )
    spend.allow(work, job)


async def ask(
    work: Work,
    job: str,
    model: str,
    system: str | prompts.Prompt,
    prompt: str | prompts.Prompt,
    schema: dict[str, Any],
    *,
    max_tokens: int,
    max_input_tokens: int | None = None,
    timeout: float = SECONDS,
    transport: httpx.AsyncBaseTransport | None = None,
    repeat: bool = False,
    policy: retrying.Policy | None = None,
    extra: dict[str, Any] | None = None,
    purpose: str | None = None,
    check: Check | None = None,
    again_within: float | None = None,
) -> Answer:
    """One structured answer from a model.

    work: who the call is for and whose keys pay. job: the job in AI models it is made for, which names the
    payer's profile for it and the limit it counts against. model: engine:model. policy: how it retries, when
    not as the gateway's row in remote.SYSTEMS says. repeat: the call is harmless to
    send again after an answer that may have been acted on. extra: more fields of the gateway's request.
    purpose: what the spend limits count the call as, when a feature has a limit of its own; the job otherwise.
    system and prompt: text, or a prompt from config/prompts (prompts.render), whose name and digest the call's
    cost record keeps, so a change in what a call costs or answers can be traced to the prompt's text.
    max_input_tokens: optional local check, counting one token per UTF-8 byte of the whole request, schema
    included. This is a conservative estimate, not a provider token count or a limit on the bill.
    check: what makes a finished answer one the caller can use. An answer it rejects is asked for again, with what was
    wrong added to the prompt, up to ASKS asks in all, each under the spend limits. The cache never gives the rejected
    answer again. When the cache gave it, the same request first goes to the model, and that counts as no ask.
    again_within: how many seconds after the call began it may still send another request for a rejected answer, for a
    caller with a time limit of its own. None sets no such limit.

    Raises:
        NoPayer: The work named nobody to pay.
        spend.OverLimit: A spend limit is reached.
        NoModel: The job has no model, or the gateway is not set.
        AiError: The gateway could not be reached or refused, or the model did not finish.
        UnusableAnswer: The check rejected every answer, or rejected one after `again_within` had passed.
    """
    began = time.monotonic()
    engine, _, name = model.partition(":")
    if not name or engine == "none":
        raise NoModel(f"The {job} job has no model to ask.", "A sysadmin picks one under Configuration, AI models.")
    _checked(work, purpose or job)
    url, key = _gateway()
    tries = _Tries(work, purpose or job, model)
    body = {
        "engine": engine,
        "model": name,
        "system_prompt": _text(system),
        "response_schema": schema,
        "max_response_tokens": max_tokens,
        **(extra or {}),
    }
    headers = {**remote.bearer(key), user_keys.JOB_HEADER: job, user_keys.WORKFLOW_HEADER: spend.workflow(job)}
    # The prompt this ask sends, and what it tells the gateway's cache.
    asked: str | prompts.Prompt = prompt
    cache: dict[str, str] = {}
    # What was wrong with the answers so far, and what each request cost.
    wrong: list[str] = []
    costs: list[str] = []
    asks = 1
    try:
        with work.run():
            async with remote.connect(
                "gateway",
                url,
                transport=transport,
                timeout=timeout,
                repeat=retrying.always if repeat else None,
                policy=policy,
                each_try=tries,
            ) as gateway:
                while True:
                    request = {**body, "prompt": _text(asked), **cache}
                    if max_input_tokens is not None and _size(request) > max_input_tokens:
                        raise AiError(
                            "The request is too long for this model call.", "Send less text.", sent=bool(costs)
                        )
                    tries.used = [use for p in (system, asked) if isinstance(p, prompts.Prompt) for use in p.uses]
                    result = await gateway.post(STRUCTURED, json=request, headers=headers)
                    costs.append(tries.usd)
                    data = _finished(result)
                    answer = Answer(data=data, model=model, usd=_together(costs), raw=result, call=tries.call)
                    found = check(data) if check else None
                    problem = await found if isinstance(found, Awaitable) else found
                    if not problem:
                        return answer
                    log.info("the %s job's answer from %s was not usable: %s", job, model, problem)
                    if again_within is not None and time.monotonic() - began > again_within:
                        raise UnusableAnswer(problem, answer, asks)
                    if tries.call.cache_hit and not cache:
                        # An earlier call was given this answer too. The same request, sent past the cache, replaces it.
                        cache = BYPASS
                        continue
                    if asks == ASKS:
                        raise UnusableAnswer(problem, answer, asks)
                    asks += 1
                    # Every problem so far, so that an answer which puts one right does not bring back another.
                    wrong = list(dict.fromkeys([*wrong, problem]))
                    told = prompts.render("answer-not-usable", wrong="\n".join(f"- {line}" for line in wrong))
                    asked, cache = prompts.joined("\n\n", [prompt, told]), BYPASS
    except remote.Unreachable as err:
        raise AiError("The HTTP Gateway did not answer, so the model was not asked.") from err
    except remote.Refused as err:
        raise _refused(err) from err


def _size(request: dict[str, Any]) -> int:
    """How many bytes a request is as JSON."""
    return len(json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _finished(result: Any) -> dict[str, Any]:
    """The data of an answer the model finished. Raises AiError, with why the model stopped, for any other."""
    told = result if isinstance(result, dict) else {"finish_reason": "no answer"}
    finish, data = told.get("finish_reason"), told.get("data")
    if finish != "complete" or not isinstance(data, dict):
        raise AiError(f"The model did not finish ({finish}).", finish=str(finish or ""))
    return data


def _together(costs: list[str]) -> str:
    """What several requests cost together. One request's cost stays as the gateway wrote it."""
    return costs[0] if len(costs) == 1 else format(sum(map(spend.amount, costs), Decimal(0)), "f")


def _text(given: str | prompts.Prompt) -> str:
    return given.text if isinstance(given, prompts.Prompt) else given


def _told(body: str) -> dict[str, Any]:
    """The fields of the gateway's failed answer; none when it is not a JSON object."""
    try:
        found = json.loads(body)
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def _usd(told: Any) -> str:
    """What a request cost, from the gateway's answer or its failed answer: every provider call it made
    (`usd_total`), or the answering call alone (`usd_cost`) when one of them has no known price. "0" for neither."""
    given = told if isinstance(told, dict) else {}
    usd = given.get("usd_total")
    if usd is None:
        usd = given.get("usd_cost")
    return str(usd) if spend.amount(usd) else "0"


class _Tries:
    """The tries of one model call, as they are sent (remote.EachTry). Each goes under an id of its own, since the
    gateway keeps one record for each request, and leaves one row whatever came of it: a provider can charge for a try
    that then fails. A try that never left leaves none. The spend limits are checked again before each try after the
    first, since the one before it can have cost money.

    purpose: what the spend limits count it as. model: the model on its row; none is the engine the answer names.
    used: the prompts on its row."""

    def __init__(self, work: Work, purpose: str, model: str = "", used: list[str] | None = None) -> None:
        self.work, self.purpose, self.model, self.used = work, purpose, model, used
        # The id of the last try, what it cost and which call it was: the answer's own, once there is one.
        self.sent, self.usd, self.call = "", "0", CallProvenance()

    def headers(self) -> dict[str, str]:
        if self.sent:
            spend.allow(self.work, self.purpose)
        self.sent = uuid.uuid4().hex
        return {REQUEST_ID: self.sent}

    def ended(self, sent: dict[str, str], answer: Any, headers: dict[str, str]) -> None:
        told, status = answer if isinstance(answer, dict) else {}, spend.ANSWERED
        # A failure's body can name the engine that failed. With an error in it, no model answered.
        if isinstance(answer, remote.Refused):
            told, status = {"error": "", **_told(answer.body)}, spend.FAILED
        elif isinstance(answer, remote.Unreachable):
            told, status = {"error": ""}, spend.LOST
        self.usd = _usd(told)
        self.call = call_provenance.of_gateway(told, headers.get(REQUEST_ID.lower()) or sent[REQUEST_ID])
        model = self.model or call_provenance.identifier(told.get("engine"))
        spend.record(self.work, self.purpose, self.usd, model, self.used, status=status, call=self.call)


def _code(body: str) -> str:
    """The gateway's own error code in its failed answer, such as `provider_error`; empty when it holds none."""
    code = _told(body).get("error")
    return code if isinstance(code, str) and code.isidentifier() else ""


def _failed(status: int, code: str, detail: str, told: bool = True) -> AiError:
    """The error for a failure the gateway told. Its text names the gateway's code after its status, so
    outside.classify tells a provider's failure from the gateway's own, then its reason unless `told` is False
    for a caller that words the reason itself. `status` and `detail` are the gateway's."""
    named = f" ({code})" if code else ""
    reason = f": {detail.rstrip('. ')}" if told and detail and detail != code else ""
    failed = AiError(f"The HTTP Gateway answered {status}{named}{reason}.", status=status)
    failed.detail = detail
    return failed


def _refused(err: remote.Refused, told: bool = True) -> AiError:
    """The error for an answer the gateway gave with a failure."""
    return _failed(err.status, _code(err.body), err.detail, told)


def _lost() -> AiError:
    """The error for a conversation whose socket was lost."""
    return AiError("The HTTP Gateway stopped answering, so the conversation ended.", "Start it again.")


# The gateway's route for speech to text.
HEARD, SPEECH = "/v1/transcriptions", "speech"
# The most texts one call embeds: the gateway refuses more.
EMBED_MOST = 256


async def embed(
    work: Work, job: str, model: str, texts: list[str], *, transport: httpx.AsyncBaseTransport | None = None
) -> list[list[float]]:
    """One vector for each text, in the texts' order. Embedding the same texts again is harmless, so a call
    whose answer was lost is sent again.

    Raises:
        NoPayer, spend.OverLimit, NoModel: As `ask`.
        AiError: The gateway could not be reached or refused, or gave another number of vectors than texts.
    """
    engine, _, name = model.partition(":")
    if not texts:
        return []
    if not name or engine == "none":
        raise NoModel(
            f"The {job} job has no model to turn text into numbers.",
            "A sysadmin picks one under Configuration, AI models.",
        )
    _checked(work, job)
    url, key = _gateway()
    found: list[list[float]] = []
    try:
        with work.run():
            async with remote.connect(
                "gateway", url, transport=transport, repeat=retrying.always, each_try=_Tries(work, job, model)
            ) as gateway:
                for start in range(0, len(texts), EMBED_MOST):
                    batch = texts[start : start + EMBED_MOST]
                    result = await gateway.post(
                        "/v1/embeddings",
                        json={"engine": engine, "model": name, "inputs": batch},
                        headers={**remote.bearer(key), user_keys.WORKFLOW_HEADER: spend.workflow(job)},
                    )
                    result = result if isinstance(result, dict) else {}
                    vectors = sorted(result.get("vectors") or [], key=lambda v: v["index"])
                    if len(vectors) != len(batch):
                        raise AiError(f"The HTTP Gateway returned {len(vectors)} vectors for {len(batch)} texts.")
                    found += [list(v["embedding"]) for v in vectors]
    except remote.Unreachable as err:
        raise AiError("The HTTP Gateway did not answer, so nothing was embedded.") from err
    except remote.Refused as err:
        raise _refused(err) from err
    return found


async def hear(work: Work, audio: bytes, mime_type: str, *, transport: httpx.AsyncBaseTransport | None = None) -> str:
    """What was said in a recording, as text, from the first of the payer's providers that answers. Sent once:
    the gateway has already tried each provider, and a second try is paid for again.

    Raises:
        NoPayer, spend.OverLimit, NoModel: As `ask`.
        AiError: The gateway could not be reached, or refused: `status` and `detail` are its answer.
    """
    import base64

    _checked(work, SPEECH)
    url, key = _gateway()
    body = {"audio_base64": base64.b64encode(audio).decode("ascii"), "mime_type": mime_type}
    try:
        with work.run():
            async with remote.connect(
                "gateway", url, remote.bearer(key), transport=transport, each_try=_Tries(work, SPEECH)
            ) as gateway:
                headers = {user_keys.WORKFLOW_HEADER: spend.workflow(SPEECH)}
                result = await gateway.post(HEARD, json=body, headers=headers)
    except remote.Unreachable as err:
        raise AiError("The HTTP Gateway did not answer, so nothing was written.") from err
    except remote.Refused as err:
        raise _refused(err, told=False) from err
    return str(result.get("text") or "").strip() if isinstance(result, dict) else ""


class Conversation:
    """One spoken conversation with a model, open on the gateway (`converse`). Sound goes in and comes out as
    bytes, and everything else as the gateway's frames, which its docs/speech-to-speech.md lists. `send` takes
    either, and iterating gives either until the conversation is over.

    What it costs is recorded as it grows, at each of the gateway's reports, so the spend limits count a
    conversation while it runs, and one that is cut off loses only what it cost since its last report. A limit
    reached at a report ends the conversation, and `stopped` then holds the limit's own error.

    Each of its rows names the one request it is. One that failed or was lost leaves a row that says so, and so does
    one that ended with nothing to pay.
    """

    def __init__(
        self,
        work: Work,
        model: str,
        system: prompts.Prompt,
        start: dict[str, Any],
        transport: httpx.AsyncBaseTransport | None,
    ) -> None:
        self.work, self.model, self.system = work, model, system
        # The gateway's id for it, once it has started, and what it has cost so far.
        self.id, self.usd = "", Decimal(0)
        # Which call it is, from the gateway's first frame.
        self.call = CallProvenance()
        # Why Muxxy ended it, when it did: a spend limit that was reached, or totals it could not read.
        self.stopped: errors.MuxxyError | None = None
        self._start, self._transport = start, transport
        self._open = contextlib.AsyncExitStack()
        self._socket: remote.Socket | None = None
        # The gateway's own word on why it failed, which comes just before it closes the socket.
        self._error: dict[str, Any] = {}
        self._over = False
        # Whether it has a row, and whether what became of it is recorded.
        self._recorded = self._settled = False

    async def __aenter__(self) -> Conversation:
        """Opens it. Raises as `converse` says."""
        engine, _, name = self.model.partition(":")
        if not name or engine == "none":
            raise NoModel(
                "No model is chosen for talking with Muxxy.", "A sysadmin picks one under Configuration, AI models."
            )
        _checked(self.work, TALK)
        url, key = _gateway()
        tries = _Tries(self.work, TALK, self.model, list(self.system.uses))
        try:
            with self.work.run():
                gateway = await self._open.enter_async_context(
                    remote.connect("gateway", url, remote.bearer(key), transport=self._transport, each_try=tries)
                )
                self._socket = await self._open.enter_async_context(
                    gateway.socket(
                        SPOKEN, headers={user_keys.JOB_HEADER: TALK, user_keys.WORKFLOW_HEADER: spend.workflow(TALK)}
                    )
                )
            self.call = CallProvenance(request_id=tries.sent)
            await self.send(
                {
                    "type": "session.start",
                    "engine": engine,
                    "model": name,
                    "system_prompt": self.system.text,
                    **self._start,
                }
            )
        except BaseException as err:
            await self._open.aclose()
            if isinstance(err, remote.Unreachable):
                raise AiError("The HTTP Gateway did not answer, so the conversation did not start.") from err
            if isinstance(err, remote.Refused):
                raise _refused(err) from err
            raise
        return self

    async def __aexit__(self, *exc: object) -> None:
        """Ends it when it is still open, however the caller left, so the last of what it cost is counted,
        and closes the socket."""
        try:
            if not self._over:
                await self.end()
        finally:
            # Ended, and the gateway never said so.
            self._settle(spend.LOST)
            await self._open.aclose()

    async def send(self, frame: bytes | dict[str, Any]) -> None:
        """Sends sound, or one of the gateway's frames: typed text, a tool's result, the end.

        Raises:
            AiError: The gateway stopped answering, or ended the conversation with a failure.
        """
        assert self._socket is not None, "open the conversation in an `async with` first"
        try:
            await self._socket.send(frame if isinstance(frame, bytes) else json.dumps(frame))
        except remote.Unreachable as err:
            self._settle(spend.LOST)
            raise _lost() from err
        except remote.Refused as err:
            self._settle(spend.FAILED)
            raise self._closed(err) from err

    async def end(self) -> None:
        """Ends it the ordinary way and reads on, for a few seconds at most, to the gateway's last report."""
        with contextlib.suppress(AiError, TimeoutError):
            await self.send({"type": "session.end"})
            async with asyncio.timeout(LAST_REPORT_SECONDS):
                async for _ in self:
                    pass

    def __aiter__(self) -> Conversation:
        return self

    async def __anext__(self) -> bytes | dict[str, Any]:
        """The next of the model's sound or the gateway's frames. Raises as `send`."""
        assert self._socket is not None, "open the conversation in an `async with` first"
        try:
            raw = await self._socket.receive()
        except remote.Unreachable as err:
            self._over = True
            self._settle(spend.LOST)
            raise _lost() from err
        except remote.Refused as err:
            self._over = True
            self._settle(spend.FAILED)
            raise self._closed(err) from err
        if raw is None:
            self._over = True
            self._settle(spend.ANSWERED)
            raise StopAsyncIteration
        if isinstance(raw, bytes):
            return raw
        try:
            frame = json.loads(raw)
        except ValueError:
            frame = None
        if not isinstance(frame, dict):
            raise AiError("The HTTP Gateway sent a frame that is not one of its own, so the conversation ended.")
        kind = frame.get("type")
        if kind == "session.started":
            self.id = str(frame.get("session_id") or "")
            self.call = call_provenance.of_gateway(frame, self.call.request_id)
        elif kind == "usage":
            await self._count(frame, check=True)
        elif kind == "session.ended":
            await self._count(frame.get("usage") or {}, check=False)
        elif kind == "error":
            self._error = frame
        return frame

    async def _count(self, usage: dict[str, Any], check: bool) -> None:
        """Records what the conversation has cost since the last report. `check`: ends it when that reaches a
        spend limit, or when the totals cannot be read, since a call whose limit cannot be checked is not made."""
        total = spend.amount(usage.get("usd_cost"))
        if total > self.usd:
            self._record(total - self.usd, spend.ANSWERED)
            self.usd = total
        if not check or self.stopped is not None:
            return
        try:
            spend.allow(self.work, TALK)
        except (spend.OverLimit, errors.Fault) as err:
            self.stopped = err
            await self.send({"type": "session.end"})

    def _record(self, usd: Decimal, status: str) -> None:
        self._recorded = True
        uses = list(self.system.uses)
        spend.record(self.work, TALK, usd, self.model, uses, status=status, call=self.call)

    def _settle(self, status: str) -> None:
        """Records what became of it, once: the first word on it stands. Its reports already recorded what it cost."""
        if not self._settled and (status != spend.ANSWERED or not self._recorded):
            self._record(Decimal(0), status)
        self._settled = True

    def _closed(self, err: remote.Refused) -> AiError:
        """The error for a close the gateway gave with a failure, worded from its own `error` frame."""
        status = CLOSES.get(err.status, err.status if 400 <= err.status < 600 else 502)
        code = str(self._error.get("code") or "")
        return _failed(status, code, str(self._error.get("message") or err.detail or ""))


def converse(
    work: Work,
    model: str,
    *,
    system: prompts.Prompt,
    tools: list[dict[str, Any]] | None = None,
    history: list[dict[str, str]] | None = None,
    extra: dict[str, Any] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Conversation:
    """A spoken conversation with a model, for an `async with`, which opens it and ends it.

    work: who it is for and whose keys pay. model: engine:model, a model that takes and gives speech. system:
    its instructions, a prompt from config/prompts (prompts.render), whose name and digest each record of the
    conversation's cost keeps. tools: what it may call, each `{name, description, input_schema}`; the caller runs a
    call and answers it with a `tool_result` frame. history: what was said before, to go on from, each
    `{role, text}`. extra: more fields of the gateway's `session.start`, such as the voice and the sound's rate.

    Opening it raises:
        NoPayer: The work named nobody to pay.
        spend.OverLimit: A spend limit is reached.
        NoModel: No model is chosen, or the gateway is not set.
        AiError: The gateway could not be reached, or refused.
    """
    start = {"tools": tools or [], "history": history or [], **(extra or {})}
    return Conversation(work, model, system, start, transport)
