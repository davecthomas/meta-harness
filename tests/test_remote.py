"""The one way Muxxy calls another system over HTTP (meta_harness.remote), and the ratchet that keeps it so."""

import asyncio
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from websockets.asyncio.server import ServerConnection, serve

from meta_harness import errors, remote, retrying

SRC = Path(__file__).resolve().parents[1] / "src" / "meta_harness"
BUILDS = re.compile(r"\bhttpx\.(Async)?Client\(")
# A WebSocket client's import. Only remote.py has one: every other module opens a socket with `Remote.socket`.
DIALS = re.compile(r"^\s*(import|from)\s+(websockets|wsproto|httpx_ws)\b", re.MULTILINE)
# The two clients with loops of their own (AGENTS.md): the edge passes a
# browser's request through to a service and streams the answer back as it comes, and the sandbox asks a harness
# server that is still starting until it answers. Every other caller is on remote.connect.
OWN_LOOPS = {
    "edge/app.py": 1,
    "run_service/sandbox.py": 1,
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


class _Each:
    """A caller that numbers each try, and keeps what it is told of them."""

    def __init__(self) -> None:
        self.numbered, self.told = 0, []

    def headers(self) -> dict[str, str]:
        self.numbered += 1
        return {"X-Try": str(self.numbered)}

    def ended(self, sent: dict[str, str], answer: Any, headers: dict[str, str]) -> None:
        self.told.append((sent["X-Try"], answer, headers.get("x-own")))


async def test_a_caller_that_asks_signs_each_try_and_hears_what_came_of_it():
    seen: list[str | None] = []
    left = iter(
        [
            httpx.ConnectError("never left"),
            httpx.ReadTimeout("no answer"),
            httpx.Response(503, json={"message": "Busy"}),
            httpx.Response(200, json={"n": 1}, headers={"X-Own": "a"}),
        ]
    )

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("X-Try"))
        given = next(left)
        if isinstance(given, Exception):
            raise given
        return given

    each = _Each()
    async with remote.connect("github", "https://a.test", transport=httpx.MockTransport(answer), each_try=each) as api:
        assert await api.get("/x") == {"n": 1}
    assert seen == ["1", "2", "3", "4"]
    # The one that never left is not told.
    lost, refused, answered = each.told
    assert lost[0] == "2" and isinstance(lost[1], remote.Unreachable)
    assert refused[0] == "3" and isinstance(refused[1], remote.Refused) and refused[1].detail == "Busy"
    assert answered == ("4", {"n": 1}, "a")


async def test_a_call_its_caller_stopped_waiting_for_counts_as_sent():
    async def never(request: httpx.Request) -> httpx.Response:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    each = _Each()
    async with remote.connect("github", "https://a.test", transport=httpx.MockTransport(never), each_try=each) as api:
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.01):
                await api.get("/x")
    [(number, answer, _)] = each.told
    assert number == "1" and isinstance(answer, remote.Unreachable)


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
        str(path.relative_to(SRC)): len(BUILDS.findall(path.read_text(encoding="utf-8")))
        for path in SRC.rglob("*.py")
        if path.name != "remote.py" and BUILDS.search(path.read_text(encoding="utf-8"))
    }
    assert found == OWN_LOOPS, "call the system through meta_harness.remote.connect"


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


class _Reads(httpx.AsyncBaseTransport):
    """A network that reads an upload one piece at a time, and answers each request with the next of its steps: a
    status, or an exception to raise once the body is read."""

    def __init__(self, *steps: int | type[httpx.TransportError]) -> None:
        self.steps = list(steps)
        self.requests = 0
        # The pieces the caller had made when each one arrived here, and the pieces themselves.
        self.made: list[int] = []
        self.arrived_when: list[int] = []
        self.body: list[bytes] = []

    async def pieces(self, count: int):
        for number in range(count):
            self.made.append(number)
            yield b"%d" % number

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        assert isinstance(request.stream, httpx.AsyncByteStream)
        async for piece in request.stream:
            self.arrived_when.append(len(self.made))
            self.body.append(piece)
        step = self.steps.pop(0)
        if isinstance(step, type):
            raise step("no", request=request)
        return httpx.Response(step, json={"detail": "too much"} if step >= 400 else {"kept": True})


async def test_an_upload_is_sent_as_it_is_read_and_its_answer_is_a_calls():
    network = _Reads(200)
    async with remote.connect("task sandbox agent", "http://box.test", transport=network) as box:
        assert await box.upload("/files", network.pieces(5), params={"most": 9}) == {"kept": True}
    assert network.body == [b"0", b"1", b"2", b"3", b"4"]
    assert network.arrived_when == [1, 2, 3, 4, 5], "each piece leaves before the next is read, so none wait in memory"


@pytest.mark.parametrize("step", [503, 502, 429, 413, httpx.ReadTimeout, httpx.ConnectError])
async def test_an_upload_that_fails_is_sent_once_and_raises(step):
    network = _Reads(step, 200)
    async with remote.connect("task sandbox agent", "http://box.test", transport=network) as box:
        with pytest.raises(remote.Refused if isinstance(step, int) else remote.Unreachable):
            await box.upload("/files", network.pieces(2))
    assert network.requests == 1 and network.body == [b"0", b"1"], "its pieces are gone, so nothing is sent again"


async def test_a_download_comes_in_pieces_and_a_refused_or_cut_one_raises():
    async def pieces(cut: bool = False):
        yield b"one"
        yield b"two"
        if cut:
            raise httpx.RemoteProtocolError("the answer was cut short")

    for cut in (False, True):
        network = httpx.MockTransport(lambda request, cut=cut: httpx.Response(200, content=pieces(cut)))
        read: list[bytes] = []
        async with remote.connect("task sandbox agent", "http://box.test", transport=network) as box:
            if cut:
                with pytest.raises(remote.Unreachable):
                    async for piece in box.download("/files"):
                        read.append(piece)
            else:
                read = [piece async for piece in box.download("/files")]
        assert read == [b"one", b"two"]

    refuses = _answers(404, json={"detail": "no such run", "error": "Missing"})
    async with remote.connect("task sandbox agent", "http://box.test", transport=refuses) as box:
        with pytest.raises(remote.Refused) as refused:
            [piece async for piece in box.download("/files")]
    assert (refused.value.status, refused.value.detail) == (404, "no such run") and "Missing" in refused.value.body


async def test_a_socket_carries_text_and_bytes_both_ways_until_the_system_closes_it():
    wire, seen = remote.Staged().say("hello", b"\x01\x02").end(), []
    async with remote.connect("gateway", "https://gw.test", remote.bearer("k"), transport=wire.answers(seen)) as api:
        async with api.socket("/v1/talk", headers={"X-Asked": "1"}) as socket:
            await socket.send("hi")
            frames = [frame async for frame in socket]
            # The system has closed it: one more frame goes nowhere, and the socket still says it is over.
            await socket.send("late")
            assert await socket.receive() is None
    assert frames == ["hello", b"\x01\x02"]
    assert wire.sent == ["hi"] and wire.closed == (remote.DONE, "")
    asked = seen[0]
    assert asked.method == "GET" and asked.url.path == "/v1/talk"
    assert (asked.headers["upgrade"], asked.headers["authorization"], asked.headers["x-asked"]) == (
        "websocket",
        "Bearer k",
        "1",
    )


async def test_a_socket_the_system_fails_raises_refused_with_its_code_and_a_lost_one_unreachable():
    failed = remote.Staged().say("one").end(4429, "too many sessions")
    async with remote.connect("gateway", "https://gw.test", transport=failed.answers()) as api:
        async with api.socket("/v1/talk") as socket:
            assert await socket.receive() == "one"
            with pytest.raises(remote.Refused) as refused:
                await socket.receive()
            with pytest.raises(remote.Refused):
                await socket.send("more")
    err = refused.value
    assert (err.system, err.where, err.status, err.detail) == ("gateway", "WS /v1/talk", 4429, "too many sessions")

    async with remote.connect("gateway", "https://gw.test", transport=remote.Staged().lose().answers()) as api:
        async with api.socket("/v1/talk") as socket:
            with pytest.raises(remote.Unreachable) as lost:
                await socket.receive()
    assert lost.value.where == "WS /v1/talk"


async def test_a_handshake_is_a_call_like_any_other_refused_with_its_status_and_retried_when_never_made():
    async with remote.connect("gateway", "https://gw.test", transport=_answers(403, json={"detail": "no"})) as api:
        with pytest.raises(remote.Refused) as refused:
            async with api.socket("/v1/talk"):
                pass
    assert (refused.value.status, refused.value.detail, refused.value.where) == (403, "no", "WS /v1/talk")

    tries = []

    def never_made(request: httpx.Request) -> httpx.Response:
        tries.append(request)
        raise httpx.ConnectError("no", request=request)

    async with remote.connect("gateway", "https://gw.test", transport=httpx.MockTransport(never_made)) as api:
        with pytest.raises(remote.Unreachable):
            async with api.socket("/v1/talk"):
                pass
    assert len(tries) == remote.SYSTEMS["gateway"].policy.attempts

    turned_away = iter([httpx.Response(503), httpx.Response(101, extensions={remote.WIRE: remote.Staged().end()})])
    async with remote.connect(
        "gateway", "https://gw.test", transport=httpx.MockTransport(lambda request: next(turned_away))
    ) as api:
        async with api.socket("/v1/talk") as socket:
            assert await socket.receive() is None


async def test_a_socket_over_the_network_is_signed_and_carries_frames_and_the_systems_close():
    """The real dial, against a server on this machine."""
    asked = []

    async def system(connection: ServerConnection) -> None:
        asked.append(connection.request)
        async for frame in connection:
            if frame == "fail":
                await connection.close(4403, "not allowed")
                return
            await connection.send(frame.upper() if isinstance(frame, str) else frame[::-1])

    async with serve(system, "127.0.0.1", 0) as server:
        base = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        async with remote.connect("gateway", base, remote.bearer("k")) as api:
            async with api.socket("/v1/talk", headers={"X-Asked": "1"}) as socket:
                await socket.send("hi")
                assert await socket.receive() == "HI"
                await socket.send(b"\x01\x02")
                assert await socket.receive() == b"\x02\x01"
                await socket.send("fail")
                with pytest.raises(remote.Refused) as refused:
                    await socket.receive()
            async with api.socket("/v1/talk") as socket:
                await socket.send("still open")
                assert await socket.receive() == "STILL OPEN"
    assert (refused.value.status, refused.value.detail) == (4403, "not allowed")
    assert asked[0].path == "/v1/talk"
    assert (asked[0].headers["Authorization"], asked[0].headers["X-Asked"]) == ("Bearer k", "1")


async def test_a_handshake_the_network_refuses_keeps_the_systems_status_and_no_system_is_unreachable():
    def refuse(connection: ServerConnection, request: object) -> object:
        return connection.respond(403, "not you\n")

    async def never(connection: ServerConnection) -> None:
        raise AssertionError("the handshake was refused")

    async with serve(never, "127.0.0.1", 0, process_request=refuse) as server:
        port = server.sockets[0].getsockname()[1]
        async with remote.connect("gateway", f"http://127.0.0.1:{port}") as api:
            with pytest.raises(remote.Refused) as refused:
                async with api.socket("/v1/talk"):
                    pass
    assert (refused.value.status, refused.value.detail) == (403, "not you")

    # The server is gone now: nothing listens on its port.
    async with remote.connect("gateway", f"http://127.0.0.1:{port}") as api:
        with pytest.raises(remote.Unreachable):
            async with api.socket("/v1/talk"):
                pass


def test_no_module_but_remote_imports_a_websocket_client():
    found = sorted(
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if path.name != "remote.py" and DIALS.search(path.read_text(encoding="utf-8"))
    )
    assert found == [], "open a socket to another system with Remote.socket (meta_harness.remote)"
