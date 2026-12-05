"""Speech to text for the console's microphone: a person speaks, and what they said is written into the field.

The HTTP Gateway turns the sound into text with a model that takes speech, under the caller's own model profile, so
their key pays, as it does for every model call of theirs (user_keys.stamp). It tries each provider the profile
has a key for, in the gateway's order, and moves to the next when one fails. No provider is named here: the gateway
lists them, and `GET /v1/me/speech` says which the caller has a key for, so the console can dim the microphone and
say which keys turn it on.

The sound is sent on and never stored. Nothing is recorded as spend: the gateway reports seconds and tokens for a
transcription, and no dollar cost.
"""

import base64
from collections.abc import Callable
from typing import Any

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request

from meta_harness import retrying, said, user_keys
from meta_harness import errors
from meta_harness import environment
from meta_harness import work

# The longest recording the console takes, and the most sound one call may carry: two minutes of speech is well
# under a megabyte as browsers record it.
MAX_SECONDS = 120
MAX_BYTES = 8 * 1024 * 1024
ENGINES_PATH, HEARD_PATH = "/v1/transcriptions/engines", "/v1/transcriptions"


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
        names, mine = _listed(await _ask(transport))
    except user_keys.NoKeys:
        # The caller has no key at all. The list is still read, as the deployment, to say which keys turn it on.
        with work.current().paid_by(None).run():
            names, mine = _listed(await _ask(transport))[0], []
    return {
        "enabled": bool(mine),
        "providers": [{"provider": engine, "name": _name(engine), "set": engine in mine} for engine in names],
        "max_seconds": MAX_SECONDS,
    }


async def _ask(transport: httpx.AsyncBaseTransport | None) -> httpx.Response:
    url, key = _gateway()
    try:
        async with httpx.AsyncClient(timeout=10, transport=retrying.async_transport(transport, retrying.QUICK)) as http:
            return await http.get(f"{url}{ENGINES_PATH}", headers={"Authorization": f"Bearer {key}"})
    except httpx.HTTPError as err:
        raise SpeechError(
            f"the HTTP Gateway is unreachable, so speech to text is off for now: {err}. Try again"
        ) from err


def _listed(answer: httpx.Response) -> tuple[list[str], list[str]]:
    if answer.status_code == 404:
        # A gateway from before speech to text: no microphone is offered.
        return [], []
    if answer.status_code != 200:
        raise SpeechError(
            f"the HTTP Gateway answered {answer.status_code} when asked which models take speech: "
            f"{said.capped(answer.text)}. Try again"
        )
    body = answer.json()
    names = [str(engine) for engine in body.get("engines") or []]
    return names, [str(engine) for engine in body.get("available") or [] if engine in names]


async def heard(audio: bytes, mime_type: str, transport: httpx.AsyncBaseTransport | None = None) -> str:
    """What was said in the recording, as text, from the first of the caller's providers that answers.

    Raises:
        SpeechError: The gateway is not set up, could not be reached, or no provider could write it.
        user_keys.NoKeys: The caller has set no model key.
    """
    url, key = _gateway()
    body = {"audio_base64": base64.b64encode(audio).decode("ascii"), "mime_type": mime_type}
    try:
        # Sent once: the gateway has already tried each provider, and a second try is paid for again.
        async with httpx.AsyncClient(timeout=60, transport=retrying.async_transport(transport)) as http:
            answer = await http.post(f"{url}{HEARD_PATH}", json=body, headers={"Authorization": f"Bearer {key}"})
    except httpx.HTTPError as err:
        raise SpeechError(f"the HTTP Gateway is unreachable, so nothing was written: {err}. Try again") from err
    if answer.status_code == 200:
        return str(answer.json().get("text") or "").strip()
    detail = _why(answer)
    if answer.status_code == 400:
        raise SpeechError(f"the recording could not be used: {detail}. Record it again, or type it")
    raise SpeechError(f"no model could write what was said: {detail}. Try again, or type it")


def _why(answer: httpx.Response) -> str:
    """The gateway's own reason, as a sentence's worth of text."""
    try:
        found = answer.json().get("detail")
    except (ValueError, AttributeError):
        found = None
    return said.capped(found if isinstance(found, str) and found else f"the HTTP Gateway answered {answer.status_code}")


def register(app: FastAPI, operator: Callable[..., str], transport: httpx.AsyncBaseTransport | None = None) -> None:
    """Adds the microphone's two routes: what the caller's keys turn on, and a recording to write."""

    @app.get("/v1/me/speech")
    async def my_speech(who: str = Depends(operator)) -> dict:
        """Whether the caller can speak into a field, and the providers whose key turns that on."""
        try:
            return await engines(transport)
        except SpeechError as err:
            raise HTTPException(status_code=502, detail=str(err)) from err

    @app.post("/v1/me/speech")
    async def write_speech(request: Request, who: str = Depends(operator)) -> dict:
        """The text of the recording in the request's body, whose Content-Type names its format. 409 when the
        caller has no model key, 413 for a recording too long, 422 for one that is no sound."""
        mime_type = (request.headers.get("content-type") or "").strip()
        if not mime_type.lower().startswith("audio/"):
            raise HTTPException(
                status_code=422,
                detail=f"a recording is sent with an audio Content-Type, such as audio/webm, and this was "
                f"{mime_type or 'none'}. Record it again",
            )
        audio = await request.body()
        if not audio:
            raise HTTPException(status_code=422, detail="the recording was empty. Record it again")
        if len(audio) > MAX_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"the recording is too long: at most {MAX_SECONDS // 60} minutes. Record a shorter one",
            )
        try:
            return {"text": await heard(audio, mime_type, transport)}
        except SpeechError as err:
            raise HTTPException(status_code=502, detail=str(err)) from err
