"""Every call Muxxy's services make to an AI model (AGENTS.md).

A feature says what it wants: the work the call is for, the job, the model, the prompts and the shape of the
answer. This module does everything else, the same way for every call: it refuses work that named nobody to pay,
checks the spend limits, finds the HTTP Gateway, signs and sends the call under the payer's keys with the job's
fallbacks, retries, reads the answer, records what it cost, and fails with one error that says what to do.

Twelve features each did all of that by hand, and each did only the parts its author remembered: three checked
a spend limit, and one named no payer, which refused every Muxxy Health summary for a day (2026-12-05).

    answer = await ai.ask(work.current(), "report", model, system, prompt, SCHEMA, max_tokens=400)
    answer.data, answer.model, answer.usd
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import httpx

from meta_harness import environment, errors, prompts, remote, retrying, spend, user_keys
from meta_harness.work import Work

STRUCTURED = "/v1/structured"
# The longest one model call may take. A call that plans or splits a large issue says so with `timeout`.
SECONDS = 60.0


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
    # What the call cost, as the gateway said it.
    usd: str
    # The gateway's whole answer, for a caller that reads more of it: its token counts, its request id.
    raw: dict[str, Any]


def then(err: errors.MuxxyError, again: str) -> str:
    """A failed call's text with the feature's own next step in place of "Try again": what to press, or where to
    write it by hand. An error that names a setting or a limit keeps its own."""
    return f"{err.what} {again}" if isinstance(err, AiError) else str(err)


def _gateway() -> tuple[str, str]:
    url, key = environment.GATEWAY_URL().rstrip("/"), environment.GATEWAY_API_KEY()
    if not (url and key):
        raise NoModel(
            "This service has no HTTP Gateway set, so it cannot call a model.",
            "A sysadmin sets GATEWAY_URL and GATEWAY_API_KEY in the service's environment and restarts it.",
        )
    return url, key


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
    timeout: float = SECONDS,
    transport: httpx.AsyncBaseTransport | None = None,
    repeat: bool = False,
    policy: retrying.Policy | None = None,
    extra: dict[str, Any] | None = None,
    purpose: str | None = None,
) -> Answer:
    """One structured answer from a model.

    work: who the call is for and whose keys pay. job: the job in AI models it is made for, which names the
    payer's profile for it and the limit it counts against. model: engine:model. policy: how it retries, when
    not as the gateway's row in remote.SYSTEMS says. repeat: the call is harmless to
    send again after an answer that may have been acted on. extra: more fields of the gateway's request.
    purpose: what the spend limits count the call as, when a feature has a limit of its own; the job otherwise.
    system and prompt: text, or a prompt from config/prompts (prompts.render), whose name and digest the call's
    cost record keeps, so a change in what a call costs or answers can be traced to the prompt's text.

    Raises:
        NoPayer: The work named nobody to pay.
        spend.OverLimit: A spend limit is reached.
        NoModel: The job has no model, or the gateway is not set.
        AiError: The gateway could not be reached or refused, or the model did not finish.
    """
    engine, _, name = model.partition(":")
    if not name or engine == "none":
        raise NoModel(f"The {job} job has no model to ask.", "A sysadmin picks one under Configuration, AI models.")
    _checked(work, purpose or job)
    url, key = _gateway()
    body = {
        "engine": engine,
        "model": name,
        "system_prompt": _text(system),
        "prompt": _text(prompt),
        "response_schema": schema,
        "max_response_tokens": max_tokens,
        **(extra or {}),
    }
    headers = {**remote.bearer(key), user_keys.JOB_HEADER: job}
    try:
        with work.run():
            async with remote.connect(
                "gateway",
                url,
                transport=transport,
                timeout=timeout,
                repeat=retrying.always if repeat else None,
                policy=policy,
            ) as gateway:
                result = await gateway.post(STRUCTURED, json=body, headers=headers)
    except remote.Unreachable as err:
        raise AiError("The HTTP Gateway did not answer, so the model was not asked.") from err
    except remote.Refused as err:
        raise _refused(err) from err
    cost = str(result.get("usd_cost") or "0") if isinstance(result, dict) else "0"
    spend.record(
        work,
        purpose or job,
        cost,
        model,
        [use for p in (system, prompt) if isinstance(p, prompts.Prompt) for use in p.uses],
    )
    data = result.get("data") if isinstance(result, dict) else None
    if not isinstance(result, dict) or result.get("finish_reason") != "complete" or not isinstance(data, dict):
        finish = result.get("finish_reason") if isinstance(result, dict) else "no answer"
        raise AiError(f"The model did not finish ({finish}).", finish=str(finish or ""))
    return Answer(data=data, model=model, usd=cost, raw=result)


def _text(given: str | prompts.Prompt) -> str:
    return given.text if isinstance(given, prompts.Prompt) else given


def _code(body: str) -> str:
    """The gateway's own error code in its failed answer, such as `provider_error`; empty when it holds none."""
    try:
        found = json.loads(body)
    except ValueError:
        return ""
    code = found.get("error") if isinstance(found, dict) else None
    return code if isinstance(code, str) and code.isidentifier() else ""


def _refused(err: remote.Refused, told: bool = True) -> AiError:
    """The error for an answer the gateway gave with a failure. Its text names the gateway's code after its status,
    so outside.classify tells a provider's failure from the gateway's own, then its reason unless `told` is False
    for a caller that words the reason itself. `status` and `detail` are the answer's."""
    code = _code(err.body)
    named = f" ({code})" if code else ""
    reason = f": {err.detail.rstrip('. ')}" if told and err.detail and err.detail != code else ""
    failed = AiError(f"The HTTP Gateway answered {err.status}{named}{reason}.", status=err.status)
    failed.detail = err.detail
    return failed


# The gateway's route for speech to text.
HEARD = "/v1/transcriptions"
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
            async with remote.connect("gateway", url, transport=transport, repeat=retrying.always) as gateway:
                for start in range(0, len(texts), EMBED_MOST):
                    batch = texts[start : start + EMBED_MOST]
                    result = await gateway.post(
                        "/v1/embeddings",
                        json={"engine": engine, "model": name, "inputs": batch},
                        headers=remote.bearer(key),
                    )
                    result = result if isinstance(result, dict) else {}
                    spend.record(work, job, str(result.get("usd_cost") or "0"), model)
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

    _checked(work, "speech")
    url, key = _gateway()
    body = {"audio_base64": base64.b64encode(audio).decode("ascii"), "mime_type": mime_type}
    try:
        with work.run():
            async with remote.connect("gateway", url, remote.bearer(key), transport=transport) as gateway:
                result = await gateway.post(HEARD, json=body)
    except remote.Unreachable as err:
        raise AiError("The HTTP Gateway did not answer, so nothing was written.") from err
    except remote.Refused as err:
        raise _refused(err, told=False) from err
    result = result if isinstance(result, dict) else {}
    spend.record(work, "speech", str(result.get("usd_cost") or "0"), str(result.get("engine") or ""))
    return str(result.get("text") or "").strip()
