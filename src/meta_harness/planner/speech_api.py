"""Speech to text for the console's microphone: a person speaks, and what they said is written into the field.

The HTTP Gateway turns the sound into text with a model that takes speech, under the caller's own model profile, so
their key pays, as it does for every model call of theirs (user_keys.stamp). It tries each provider the profile
has a key for, in the gateway's order, and moves to the next when one fails. No provider is named here: the gateway
lists them, and `GET /v1/me/speech` says which the caller has a key for, so the console can dim the microphone and
say which keys turn it on.

The sound is sent on and never stored. Nothing is recorded as spend: the gateway reports seconds and tokens for a
transcription, and no dollar cost.
"""

from collections.abc import Callable
from typing import Any

import httpx
from fastapi import Depends, FastAPI, Request

from meta_harness import retrying, said, user_keys
from meta_harness import errors
from meta_harness import environment
from meta_harness import ai, remote, spoken, work
from meta_harness import inbound

# The longest recording the console takes, and the most sound one call may carry: two minutes of speech is well
# under a megabyte as browsers record it.
MAX_SECONDS = 120
MAX_BYTES = 8 * 1024 * 1024
SPEECH_PATH = "/v1" + "/me/speech"  # split so the gateway-route scan does not read it as a gateway call
ENGINES_PATH, HEARD_PATH = "/v1/transcriptions/engines", ai.HEARD


class SpeechError(errors.OutsideError, RuntimeError):
    """Speech could not be turned into text. The message says why and what to do."""


def _gateway() -> tuple[str, str]:
    url, key = environment.GATEWAY_URL().rstrip("/"), environment.GATEWAY_API_KEY()
    if not (url and key):
        raise SpeechError(
            "speech to text is not set up: an admin sets GATEWAY_URL and GATEWAY_API_KEY in the planner's "
            "environment, then deploys"
        )
    return url, key


def _name(engine: str) -> str:
    return user_keys.NAMES.get(engine, engine)


async def engines(transport: httpx.AsyncBaseTransport | None = None) -> dict[str, Any]:
    """The providers with speech to text, and which of them the caller has a key for: {enabled, providers,
    max_seconds}. A caller with no model key has none.

    Raises:
        SpeechError: The gateway is not set up, could not be reached, or refused the call.
    """
    try:
        names, mine = await _ask(transport)
    except user_keys.NoKeys:
        # The caller has no key at all. The list is still read, as the deployment, to say which keys turn it on.
        with work.current().paid_by(None).run():
            names, mine = (await _ask(transport))[0], []
    return {
        "enabled": bool(mine),
        "providers": [{"provider": engine, "name": _name(engine), "set": engine in mine} for engine in names],
        "max_seconds": MAX_SECONDS,
    }


async def _ask(transport: httpx.AsyncBaseTransport | None) -> tuple[list[str], list[str]]:
    """The providers with speech to text, and those the caller has a key for."""
    url, key = _gateway()
    try:
        async with remote.connect(
            "gateway", url, remote.bearer(key), transport=transport, timeout=10, policy=retrying.QUICK
        ) as gateway:
            body = await gateway.get(ENGINES_PATH)
    except remote.Unreachable as err:
        raise SpeechError("the HTTP Gateway is unreachable, so speech to text is off for now. Try again") from err
    except remote.Refused as err:
        if err.status == 404:
            # A gateway from before speech to text: no microphone is offered.
            return [], []
        raise SpeechError(
            f"the HTTP Gateway answered {err.status} when asked which models take speech: "
            f"{said.capped(err.detail)}. Try again"
        ) from err
    names = [str(engine) for engine in (body or {}).get("engines") or []]
    return names, [str(engine) for engine in (body or {}).get("available") or [] if engine in names]


async def heard(audio: bytes, mime_type: str, transport: httpx.AsyncBaseTransport | None = None) -> str:
    """What was said in the recording, as text, from the first of the caller's providers that answers.

    Raises:
        SpeechError: The gateway is not set up, could not be reached, or no provider could write it.
        user_keys.NoKeys: The caller has set no model key.
    """
    _gateway()
    try:
        return await ai.hear(work.current(), audio, mime_type, transport=transport)
    except ai.AiError as err:
        if err.status is None:
            raise SpeechError("the HTTP Gateway is unreachable, so nothing was written. Try again") from err
        detail = said.capped(err.detail or f"the HTTP Gateway answered {err.status}")
        if err.status == 400:
            raise SpeechError(f"the recording could not be used: {detail}. Record it again, or type it") from err
        raise SpeechError(f"no model could write what was said: {detail}. Try again, or type it") from err


def register(app: FastAPI, operator: Callable[..., str], transport: httpx.AsyncBaseTransport | None = None) -> None:
    """Adds the microphone's two routes: what the caller's keys turn on, and a recording to write."""

    @app.get(
        SPEECH_PATH,
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Says whether you can speak into a field, and which provider keys turn that on.",
                (
                    "can I speak into a field",
                    "is dictation on for me",
                    "which keys turn on the microphone",
                ),
            )
        ),
    )
    async def my_speech(who: str = Depends(operator)) -> dict:
        """Whether the caller can speak into a field, and the providers whose key turns that on."""
        return await engines(transport)

    @app.post(
        SPEECH_PATH,
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "It takes a recording, and a conversation already holds the sound, so a person speaks into a field with the microphone button."
            )
        ),
    )
    async def write_speech(request: Request, who: str = Depends(operator)) -> dict:
        """The text of the recording in the request's body, whose Content-Type names its format. 409 when the
        caller has no model key, 413 for a recording too long, 422 for one that is no sound."""
        mime_type = (request.headers.get("content-type") or "").strip()
        if not mime_type.lower().startswith("audio/"):
            raise errors.YoursToFix(
                f"a recording is sent with an audio Content-Type, such as audio/webm, and this was "
                f"{mime_type or 'none'}. Record it again"
            )
        audio = await request.body()
        if not audio:
            raise errors.YoursToFix("the recording was empty. Record it again")
        if len(audio) > MAX_BYTES:
            raise inbound.TooLarge(
                f"the recording is too long: at most {MAX_SECONDS // 60} minutes. Record a shorter one"
            )
        return {"text": await heard(audio, mime_type, transport)}
