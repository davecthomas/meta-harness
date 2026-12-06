"""Asks a model provider whether a user's key works, before the key is saved.

Each provider is asked for its list of models, which costs nothing. The key goes in a header and never in the
address, so no log of the request has it. What the provider answers is never shown either: an answer about a
key can repeat part of it.
"""

import httpx

from meta_harness import user_keys
from meta_harness import errors
from meta_harness import remote

TIMEOUT_SECONDS = 15.0


class Refused(errors.SettingError, RuntimeError):
    """The provider says the key does not work. The message says what to do."""


class Unchecked(errors.OutsideError, RuntimeError):
    """The provider could not say whether the key works. The message says what to do."""


def _request(provider: str, key: str) -> tuple[str, dict[str, str]]:
    if provider == "anthropic":
        return "https://api.anthropic.com/v1/models?limit=1", {"x-api-key": key, "anthropic-version": "2023-06-01"}
    if provider == "openai":
        return "https://api.openai.com/v1/models", {"Authorization": f"Bearer {key}"}
    if provider == "typesafe":
        return "https://api.typesafe.ai/v1/models", {"Authorization": f"Bearer {key}"}
    return "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1", {"x-goog-api-key": key}


# The answers that mean the key does not work. An OpenAI key may be limited to making model calls: it is then
# refused its list of models (403), and works for what Muxxy uses it for. Google answers 400 for a wrong key.
REFUSALS = {"anthropic": (401, 403), "openai": (401,), "google": (400, 401, 403), "typesafe": (401, 403)}
# The answers that mean the provider knows the key: used too fast (429), or OpenAI's limited key.
KNOWN = {"anthropic": (429,), "openai": (403, 429), "google": (429,), "typesafe": (429,)}


async def check(provider: str, key: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
    """Returns when the provider accepts the key.

    Raises:
        Refused: The provider does not accept it.
        Unchecked: The provider could not be reached, or gave an answer that does not say.
    """
    name = user_keys.NAMES[provider]
    url, headers = _request(provider, key)
    status = 200
    try:
        async with remote.connect("model provider", transport=transport, timeout=TIMEOUT_SECONDS) as provider_api:
            await provider_api.get(url, headers=headers)
    except remote.Refused as err:
        status = err.status
    except remote.Unreachable:
        raise Unchecked(f"{name} could not be reached to check the key, so it was not saved. Save it again") from None
    if status in REFUSALS[provider]:
        raise Refused(f"{name} refused this key, so it was not saved. Paste the whole key again, or get a new one")
    if status >= 300 and status not in KNOWN[provider]:
        raise Unchecked(f"{name} could not check the key (it answered {status}), so it was not saved. Save it again")
