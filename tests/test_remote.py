"""The one way Muxxy calls another system over HTTP (meta_harness.remote), and the ratchet that keeps it so."""

import re
from pathlib import Path

import httpx
import pytest

from meta_harness import errors, remote, retrying

SRC = Path(__file__).resolve().parents[1] / "src" / "meta_harness"
BUILDS = re.compile(r"\bhttpx\.(Async)?Client\(")
# Files that still build an httpx client themselves. The list only shrinks: a caller moves to remote.connect, and
# a new caller starts there. The gateway's callers move with AI services, GitHub's with the code host, and a
# sibling service's with the service clients (docs/specs/service-classes.md).
NOT_MOVED = {
    "acting.py",
    "edge/app.py",
    "events/client.py",
    "github_app.py",
    "github_user.py",
    "run_service/code_host.py",
    "run_service/sandbox.py",
    "trackers/jira.py",
    "user_keys.py",
}


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    async def at_once(seconds: float) -> None:
        return None

    monkeypatch.setattr(retrying, "_async_sleep", at_once)
    monkeypatch.setattr(retrying, "_sleep", lambda seconds: None)


def _answers(status: int, **kwargs) -> httpx.MockTransport:
    return httpx.MockTransport(lambda request: httpx.Response(status, **kwargs))


async def test_a_call_returns_the_answers_data():
    async with remote.connect("github", "https://api.example.test", transport=_answers(200, json={"n": 1})) as api:
        assert await api.get("/x") == {"n": 1}
    async with remote.connect("github", "https://api.example.test", transport=_answers(204)) as api:
        assert await api.delete("/x") is None
    async with remote.connect("github", "https://api.example.test", transport=_answers(200, text="plain")) as api:
        assert await api.get("/x") == "plain"


async def test_a_failed_answer_raises_one_error_that_names_the_system_and_keeps_the_status():
    transport = _answers(404, json={"message": "Not Found"})
    async with remote.connect("github", "https://api.example.test", transport=transport) as api:
        with pytest.raises(remote.Refused) as raised:
            await api.get("/repos/a/b")
    err = raised.value
    assert isinstance(err, errors.OutsideError)
    assert (err.system, err.status, err.detail) == ("github", 404, "Not Found")
    assert "GitHub answered 404" in str(err)


async def test_no_answer_raises_unreachable_after_the_retries():
    tries = []

    def refuse(request: httpx.Request) -> httpx.Response:
        tries.append(request)
        raise httpx.ConnectError("no", request=request)

    async with remote.connect("jira", "https://jira.example.test", transport=httpx.MockTransport(refuse)) as api:
        with pytest.raises(remote.Unreachable) as raised:
            await api.get("/x")
    assert len(tries) > 1, "the retry transport is under every Remote"
    assert "Jira did not answer" in str(raised.value)


async def test_the_callers_address_and_signature_go_on_every_call():
    seen = []

    def keep(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    signed = remote.bearer("t0ken")
    async with remote.connect("gateway", "http://gw.test/", signed, transport=httpx.MockTransport(keep)) as api:
        await api.post("/v1/structured", json={"a": 1})
    assert str(seen[0].url) == "http://gw.test/v1/structured"
    assert seen[0].headers["Authorization"] == "Bearer t0ken"


def test_code_that_does_not_await_calls_the_same_way():
    with remote.connect_sync("google cloud", "https://g.test", transport=_answers(200, json={"ok": True})) as api:
        assert api.get("/x") == {"ok": True}
    with remote.connect_sync("google cloud", "https://g.test", transport=_answers(403, text="no")) as api:
        with pytest.raises(remote.Refused) as raised:
            api.post("/x")
    assert raised.value.status == 403


def test_only_remote_builds_an_http_client():
    found = {
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if path.name != "remote.py" and BUILDS.search(path.read_text(encoding="utf-8"))
    }
    added = sorted(found - NOT_MOVED)
    assert not added, f"call the system through meta_harness.remote.connect: {added}"
    assert not sorted(NOT_MOVED - found), "take what has moved out of NOT_MOVED"


async def test_a_call_whose_status_is_part_of_the_answer_gives_both():
    async with remote.connect("harness", "http://box.test", transport=_answers(202, json={"run": "t:0"})) as box:
        assert await box.answered("POST", "/run") == (202, {"run": "t:0"})
    async with remote.connect("harness", "http://box.test", transport=_answers(409, json={"error": "busy"})) as box:
        with pytest.raises(remote.Refused) as raised:
            await box.answered("POST", "/run")
    assert (raised.value.status, raised.value.detail) == (409, "busy")


async def test_a_streamed_answer_comes_line_by_line_and_a_refused_or_lost_one_raises():
    def events(request: httpx.Request) -> httpx.Response:
        assert request.headers["Last-Event-ID"] == "4"
        return httpx.Response(200, text="data: one\n\ndata: two\n\n")

    async with remote.connect("harness", "http://box.test", transport=httpx.MockTransport(events)) as box:
        lines = [line async for line in box.lines("/events", quiet=30.0, headers={"Last-Event-ID": "4"})]
    assert lines == ["data: one", "", "data: two", ""]

    async with remote.connect("harness", "http://box.test", transport=_answers(401, json={"error": "no"})) as box:
        with pytest.raises(remote.Refused) as refused:
            [line async for line in box.lines("/events")]
    assert (refused.value.status, refused.value.detail) == (401, "no")

    def lost(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("quiet", request=request)

    async with remote.connect("harness", "http://box.test", transport=httpx.MockTransport(lost)) as box:
        with pytest.raises(remote.Unreachable):
            [line async for line in box.lines("/events")]
