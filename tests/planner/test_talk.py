"""A spoken conversation on the planner's socket: sound and frames both ways, how it opens, the page the person has
open, the needs tool, and every way a conversation ends. A scripted wire stands in for the HTTP Gateway's socket, and the route
is the planner's own."""

import json
import logging
from decimal import Decimal

import httpx
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse

from meta_harness import inbound, owners, remote, said, spend, user_keys
from meta_harness import work as works
from meta_harness.config import skills
from meta_harness.planner import talk, talk_api, talk_catalog, talk_tools
from talk_people import Person

MODEL = {"engine": "openai-realtime", "model": "gpt-talk"}
ANA = {"Authorization": "Bearer edge-key", "X-MH-Actor": "ana@example.test", "X-MH-Role": "member"}
NEEDS = [
    {"key": "approve_plan:g-1", "goal": "Speed up the build", "title": "The plan", "what": "The plan is ready.", "asks": "Approve the plan"},
    {"key": "merge:t-2", "goal": "Export button", "title": "Add the button", "what": "It passed review.", "asks": "Merge"},
    {"key": "retry:t-3", "goal": "Export button", "title": "Fix the test", "what": "Its checks failed: E501 at x.py.",
     "said": {"text": "Its checks failed."}, "asks": "Retry or fix"},
]  # fmt: skip
HEARD = "Three things need you. First, the plan for Speed up the build is ready."


def _frame(kind: str, **fields: object) -> str:
    return json.dumps({"type": kind, **fields})


class Gateway:
    """The gateway's side of one conversation, scripted. It starts when asked, calls `needs` when words arrive,
    speaks when the tool answers, and ends with its last report when asked. `after` changes what it does once it
    has spoken."""

    def __init__(self, after: str = "", last: str = "0.02", first: str = "0.01") -> None:
        self.wire = remote.Staged(self.react)
        self.after, self.last, self.first = after, last, first
        self.started: list[dict] = []
        self.results: list[dict] = []
        self.words: list[str] = []
        self.sound: list[bytes] = []

    def react(self, frame: str | bytes) -> list[str | bytes] | None:
        if isinstance(frame, bytes):
            self.sound.append(frame)
            return None
        sent = json.loads(frame)
        kind = sent["type"]
        if kind == "session.start":
            self.started.append(sent)
            return [
                _frame(
                    "session.started",
                    session_id=f"s-{len(self.started)}",
                    input_sample_rate_hertz=16000,
                    output_sample_rate_hertz=24000,
                    max_session_seconds=480,
                )
            ]
        if kind == "text":
            self.words.append(sent["text"])
            # The first words ask for the first need, and the next for the one after it.
            last = (self.results[-1]["result"].get("need") or {}).get("key") if self.results else None
            given = {"after": last} if last else {}
            return [_frame("tool_call", tool_call_id=f"c-{len(self.words)}", name="needs", input=given)]
        if kind == "tool_result":
            self.results.append(sent)
            said_now = [
                _frame("transcript", role="assistant", text=HEARD, final=True),
                b"\x01\x02",
                _frame("turn_end"),
                _frame("usage", usd_cost=self.first),
            ]
            if self.after == "lose":
                self.wire.say(*said_now).lose()
                return None
            if self.after == "fail":
                failed = _frame("error", code="provider_rate_limited", message="The provider is throttling.")
                self.wire.say(*said_now, failed).end(4429, "provider_rate_limited")
                return None
            if self.after in ("max_duration", "idle", "provider_closed"):
                ended = _frame("session.ended", reason=self.after, usage={"usd_cost": self.last})
                self.wire.say(*said_now, ended).end()
                return None
            return said_now
        if kind == "session.end":
            self.wire.say(_frame("session.ended", reason="client", usage={"usd_cost": self.last})).end()
        return None


@pytest.fixture
def served(monkeypatch):
    """The planner's talk routes over scripted gateways, one for each time the conversation is opened."""
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "gw")
    # A test's person sends nothing before the conversation opens, where a console sends its first frame at once.
    monkeypatch.setattr(talk, "COMMANDS_WITHIN", 0.05)
    opened: list[httpx.Request] = []
    # Who was asking each time the needs list was read.
    asked: list[str | None] = []

    def make(
        *gateways: Gateway,
        needs: list[dict] | None = None,
        filed: dict | None = None,
        tasks: object = None,
        reads: talk_tools.Reads | None = None,
    ) -> TestClient:
        """tasks, reads: what the conversation's tools read goals and tasks through, for one that names them."""
        monkeypatch.setattr(talk_api, "_filed", lambda: MODEL if filed is None else filed)

        # The list itself has its own tests (tests/planner/test_needs.py). It is read as the person asking.
        def listed(tasks: object, events: object) -> list[dict]:
            asked.append(owners.asking())
            return [dict(need) for need in (NEEDS if needs is None else needs)]

        monkeypatch.setattr(talk_tools.needs_list, "gather", listed)
        coming = iter(gateways)

        def handshake(request: httpx.Request) -> httpx.Response:
            opened.append(request)
            return httpx.Response(101, extensions={remote.WIRE: next(coming).wire})

        app = FastAPI()
        said.install_scrubber(app)
        calling = inbound.identify({"edge-key": "edge"}, {}, always_a_user=True)

        async def operator(who: inbound.Caller = Depends(calling)) -> str:
            return who.actor

        talk_api.register(
            app, operator, tasks=tasks, events=None, transport=httpx.MockTransport(handshake), reads=reads
        )
        client = TestClient(app)
        client.opened, client.asked = opened, asked
        return client

    yield make
    user_keys.install(None)


def _until_turn_end(ws) -> list:
    """What the person's socket receives up to the end of Muxxy's turn."""
    got = []
    while True:
        message = ws.receive()
        got.append(message["bytes"] if message.get("bytes") is not None else json.loads(message["text"]))
        if got[-1] == {"type": "turn_end"}:
            return got


def _opened(ws, say: list[str] | None = None) -> dict:
    """Takes what the person's socket receives as the conversation opens: that it started, and what the person can say
    about the page they have open. Nothing else comes, since Muxxy waits for the person to speak."""
    started = ws.receive_json()
    assert started["type"] == "started"
    assert ws.receive_json() == {"type": "suggest", "say": say or [talk_tools.NEEDS, talk_tools.GOALS]}
    return started


def _asks(ws, says: str = talk_tools.NEEDS) -> list:
    """The person asks, in typed words, and the socket receives up to the end of Muxxy's turn."""
    ws.send_json({"type": "text", "text": says})
    return _until_turn_end(ws)


def test_a_conversation_opens_in_silence_and_sound_and_frames_pass_both_ways(served, spend_in_memory, caplog):
    gateway = Gateway()
    with caplog.at_level(logging.INFO), served(gateway).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        assert _opened(ws) == {"type": "started", "input_rate": 16000, "output_rate": 24000, "max_seconds": 480}
        # The planner sends the model no words of its own: the first are the person's.
        assert gateway.words == [] and gateway.results == []
        understood, *said = _asks(ws)
        assert (understood["type"], understood["tool"]) == ("understood", "needs")
        assert said == [
            # What the person can say next comes with the tool's answer, before Muxxy has finished speaking.
            {"type": "suggest", "say": ["Approve the plan", "Tell me more", "Next"]},
            {"type": "transcript", "role": "assistant", "text": HEARD, "final": True},
            b"\x01\x02",
            {"type": "turn_end"},
        ]
        ws.send_bytes(b"\x05\x06")
        _asks(ws, " Next. ")
        ws.send_json({"type": "end"})
        assert ws.receive_json() == {
            "type": "ended",
            "reason": "you",
            "says": "You ended the conversation.",
            "usd": "0.02",
        }
        assert ws.receive() == {"type": "websocket.close", "code": 1000, "reason": ""}
    assert gateway.words == [talk_tools.NEEDS, "Next."] and gateway.sound == [b"\x05\x06"]
    [start] = gateway.started
    assert (start["engine"], start["model"], start["history"]) == ("openai-realtime", "gpt-talk", [])
    assert [tool["name"] for tool in start["tools"]] == [
        "needs",
        "goals",
        "goal",
        "plan",
        "task",
        "look",
        "page",
        "find",
        "ask",
        "do",
        "open",
        "form",
        "stop_listening",
    ]
    assert skills.shipped_text(talk.SKILL) in start["system_prompt"] and "Tone:" in start["system_prompt"]
    first, second = gateway.results
    assert (first["tool_call_id"], first["is_error"]) == ("c-1", False)
    assert first["result"] == {
        "count": 3,
        "position": 1,
        "need": {
            "key": "approve_plan:g-1",
            "goal": "Speed up the build",
            "about": "The plan",
            "says": "The plan is ready.",
            "can": "Approve the plan",
        },
    }
    assert (second["result"]["position"], second["result"]["need"]["key"]) == (2, "merge:t-2")
    # Its cost is the person's, recorded as it grew and at the end, and the socket is closed.
    assert sum(usd for *_, usd in spend_in_memory.rows) == Decimal("0.02")
    assert {payer for _, _, payer, _, _ in spend_in_memory.rows} == {"ana@example.test"}
    assert gateway.wire.closed == (remote.DONE, "")
    # One line says who talked, what it cost and which tools ran, and none of the words.
    [line] = [r.getMessage() for r in caplog.records if "talked with Muxxy" in r.getMessage()]
    assert "ana@example.test" in line and "s-1" in line and "$0.02" in line and "needs, needs" in line
    assert HEARD not in caplog.text and "Next." not in caplog.text


def test_the_console_is_offered_what_fits_its_open_page_as_the_conversation_opens(served):
    gateway = Gateway()
    pages = [{"id": "task", "label": "A task", "says": "One task.", "address": "/tasks/:task"}]
    with served(gateway).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        ws.send_text(_frame("pages", pages=pages))
        ws.send_json({"type": "page", "address": "/tasks/t-1", "title": "", "goal": "", "task": ""})
        assert ws.receive_json()["type"] == "started"
        # The page may be read before the conversation has opened or after it, and the last thing offered fits it.
        offered = [ws.receive_json()]
        if offered[-1]["say"] == [talk_tools.NEEDS, talk_tools.GOALS]:
            offered.append(ws.receive_json())
        assert offered[-1] == {"type": "suggest", "say": [talk_tools.THIS_TASK, talk_tools.NEEDS]}
        # Another page before the person speaks is offered for too, and none after they have spoken.
        ws.send_json({"type": "page", "address": "/", "title": "Home", "goal": "", "task": ""})
        assert ws.receive_json() == {"type": "suggest", "say": [talk_tools.NEEDS, talk_tools.GOALS]}
        _asks(ws)
        ws.send_json({"type": "page", "address": "/tasks/t-1", "title": "", "goal": "", "task": ""})
        assert _asks(ws, "Next.")[0]["type"] == "understood"
        ws.send_json({"type": "end"})
        ws.receive_json()
    assert gateway.words == [talk_tools.NEEDS, "Next."]


async def test_a_person_who_leaves_ends_the_models_side(monkeypatch, spend_in_memory):
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "gw")
    gateway, person = Gateway(last="0.03"), Person(_frame("page", goal="g-1"))
    with talk.works.Work.as_user("ana@example.test").run():
        # The page closed once the conversation had opened, before Muxxy had said anything.
        await talk.hold(
            person, talk_tools.Session(None), "openai-realtime:gpt-talk", {"enabled": True}, gateway.wire.answers()
        )
    # The gateway was still asked to end, and its last report of the cost counted.
    assert json.loads(gateway.wire.sent[-1]) == {"type": "session.end"}
    assert gateway.wire.closed == (remote.DONE, "")
    assert sum(usd for *_, usd in spend_in_memory.rows) == Decimal("0.03")
    assert person.closed and json.loads(person.got[-1])["reason"] == "you"


async def test_a_person_gone_before_their_first_frame_opens_no_conversation_with_the_model(
    monkeypatch, spend_in_memory
):
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "gw")
    gateway, person = Gateway(), Person()
    with talk.works.Work.as_user("ana@example.test").run():
        await talk.hold(
            person, talk_tools.Session(None), "openai-realtime:gpt-talk", {"enabled": True}, gateway.wire.answers()
        )
    assert gateway.wire.sent == [] and spend_in_memory.rows == []
    assert person.closed and json.loads(person.got[-1]) == {
        "type": "ended",
        "reason": "you",
        "says": "You ended the conversation.",
        "usd": "0",
    }


@pytest.mark.parametrize(
    ("ends", "reason", "says"),
    [
        ("max_duration", "time", talk.SAYS[talk.TIME]),
        ("idle", "quiet", talk.SAYS[talk.QUIET]),
        ("provider_closed", "failed", talk.ENDED_BY_MODEL),
    ],
)
def test_a_conversation_the_gateway_ends_says_why_and_what_it_cost(served, ends, reason, says):
    with served(Gateway(after=ends, last="0.5")).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        _opened(ws)
        _asks(ws)
        assert ws.receive_json() == {"type": "ended", "reason": reason, "says": says, "usd": "0.5"}
        assert ws.receive() == {"type": "websocket.close", "code": 1000, "reason": ""}
    assert "Press Talk with Muxxy" in says


def test_a_failure_the_gateway_tells_is_said_with_what_to_do(served, caplog):
    with served(Gateway(after="fail")).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        _opened(ws)
        _asks(ws)
        ended = ws.receive_json()
    assert (ended["reason"], ended["usd"]) == ("failed", "0.01")
    # The person reads it as an API's caller does, and the log keeps the gateway's own code for System health.
    assert ended["says"] == "The HTTP Gateway answered 429: The provider is throttling. Try again."
    assert "WS /v1/me/talk answered 502: The HTTP Gateway answered 429 (provider_rate_limited)" in caplog.text


def test_a_lost_gateway_socket_is_opened_again_with_what_was_said_before_the_person_is_told(served):
    first, second = Gateway(after="lose"), Gateway()
    client = served(first, second)
    with client.websocket_connect("/v1/me/talk", headers=ANA) as ws:
        _opened(ws)
        _asks(ws)
        # The person is told nothing of it: no second start, and no things to say about the open page again.
        understood, *_ = _asks(ws, "Next.")
        assert understood["type"] == "understood"
        ws.send_json({"type": "end"})
        ended = ws.receive_json()
    assert (ended["reason"], ended["usd"]) == ("you", "0.03"), "both openings' costs"
    assert len(client.opened) == 2
    assert second.started[0]["history"] == [{"role": "assistant", "text": HEARD}]
    assert second.words == ["Next."]


def test_a_gateway_socket_lost_again_ends_the_conversation(served):
    with served(Gateway(after="lose"), Gateway(after="lose")).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        _opened(ws)
        _asks(ws)
        _asks(ws, "Next.")
        ended = ws.receive_json()
    assert ended["reason"] == "failed" and "stopped answering" in ended["says"] and "Start it again" in ended["says"]


def test_with_no_model_no_key_or_a_limit_reached_the_person_reads_why_and_no_conversation_opens(served, monkeypatch):
    client = served(filed={"engine": "none", "model": ""})
    with client.websocket_connect("/v1/me/talk", headers=ANA) as ws:
        ended = ws.receive_json()
    assert (ended["reason"], ended["usd"]) == ("off", "0")
    assert (
        ended["says"]
        == "No model is chosen for talking with Muxxy. A sysadmin picks one under Configuration, AI models."
    )

    user_keys.install(lambda email: "profile", providers=lambda email: ["anthropic"])
    client = served()
    with client.websocket_connect("/v1/me/talk", headers=ANA) as ws:
        ended = ws.receive_json()
    assert ended["reason"] == "off" and ended["says"] == (
        "Talking with Muxxy runs on your own OpenAI key, and you have not set one. Add it in Settings, under Model keys."
    )

    user_keys.install(None)
    monkeypatch.setenv(spend.DAY_SETTING, "1")
    spend.record(talk.works.Work.for_deployment("a test"), "report", "1.00")
    with client.websocket_connect("/v1/me/talk", headers=ANA) as ws:
        ended = ws.receive_json()
    assert ended["reason"] == "off" and "A sysadmin can raise Cap on Muxxy's model calls in 24 hours" in ended["says"]
    assert not client.opened


def test_a_limit_reached_while_talking_ends_it_and_says_how_to_raise_it(served, monkeypatch, spend_in_memory):
    monkeypatch.setenv(spend.DAY_SETTING, "1")
    gateway = Gateway(first="1.20", last="1.25")
    # Under the limit when it opens; the first report of its cost reaches it.
    with served(gateway).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        _opened(ws)
        _asks(ws)
        ended = ws.receive_json()
    assert (ended["reason"], ended["usd"]) == (
        "limit",
        "1.25",
    ) and "A sysadmin can raise Cap on Muxxy's model calls in 24 hours" in ended["says"]
    assert json.loads(gateway.wire.sent[-1]) == {"type": "session.end"}


def test_a_caller_with_no_key_of_the_services_is_refused_on_the_handshake(served):
    with pytest.raises(WebSocketDenialResponse) as refused:
        with served().websocket_connect("/v1/me/talk", headers={**ANA, "Authorization": "Bearer other"}):
            pass
    assert refused.value.status_code == 401


async def test_needs_gives_the_count_and_one_need_and_the_one_after_a_named_need(monkeypatch):
    listed = [dict(n) for n in NEEDS]
    monkeypatch.setattr(talk_tools.needs_list, "gather", lambda tasks, events: list(listed))
    session = talk_tools.Session(tasks=None)

    first = await talk_tools.needs(session, {})
    assert (first["count"], first["position"], first["need"]["key"]) == (3, 1, "approve_plan:g-1")
    second = await talk_tools.needs(session, {"after": "approve_plan:g-1"})
    assert (second["position"], second["need"]["can"]) == (2, "Merge")
    # The person dealt with the second need, so it left the list: the next one now stands where it stood.
    del listed[1]
    third = await talk_tools.needs(session, {"after": "merge:t-2"})
    assert (third["count"], third["position"], third["need"]["key"]) == (2, 2, "retry:t-3")
    # The sentence is the one a page draws, which leaves out another system's own error text.
    assert third["need"]["says"] == "Its checks failed."
    assert await talk_tools.needs(session, {"after": "retry:t-3"}) == {"count": 2, "need": None}
    # A key Muxxy never described starts from the first.
    assert (await talk_tools.needs(session, {"after": "nothing"}))["position"] == 1
    listed.clear()
    assert await talk_tools.needs(session, {}) == {"count": 0, "need": None}


async def test_every_tool_call_is_answered_once_whatever_went_wrong(monkeypatch, caplog):
    session = talk_tools.Session(tasks=None)
    assert await talk_tools.answer(session, "launch", {}) == ({"error": "There is no tool named launch."}, True)

    def broken(tasks: object, events: object) -> list[dict]:
        raise RuntimeError("the task service said: <secret detail>")

    monkeypatch.setattr(talk_tools.needs_list, "gather", broken)
    # What a tool could not read is told in Muxxy's own words, never the failure's.
    assert await talk_tools.answer(session, "needs", "not an object") == ({"error": talk_tools.NOT_NOW}, True)
    assert "the talk: the needs tool pass failed" in caplog.text
    assert session.called == ["launch", "needs"]


def test_the_open_page_is_what_a_tool_with_no_name_answers_about(monkeypatch):
    """The console says which goal its page shows, and the model then asks about "this goal" with no name."""
    seen: list[str] = []

    async def about(session: talk_tools.Session, given: dict) -> dict:
        seen.append(session.goal)
        return {"title": "Speed up the build"}

    monkeypatch.setitem(talk_tools.BY_NAME, "needs", talk_tools.Tool(talk_tools.NEEDS_SCHEMA, about))
    gateway = Gateway()
    app = FastAPI()
    talk_api.register(app, lambda: "ana@example.test", tasks=None, transport=gateway.wire.answers())
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "gw")
    monkeypatch.setattr(talk_api, "_filed", lambda: MODEL)
    with talk.works.Work.as_user("ana@example.test").run(), TestClient(app).websocket_connect("/v1/me/talk") as ws:
        _opened(ws)
        _asks(ws)
        ws.send_json({"type": "page", "goal": "g-7", "task": ""})
        _asks(ws, "Tell me about this goal.")
        ws.send_json({"type": "end"})
        ws.receive_json()
    assert seen == ["", "g-7"]


def test_the_needs_tool_reads_as_the_person_talking(served):
    client = served(Gateway())
    with client.websocket_connect("/v1/me/talk", headers=ANA) as ws:
        _opened(ws)
        _asks(ws)
        ws.send_json({"type": "end"})
        ws.receive_json()
    # The list was read under the caller's own work, so it holds only what they may see.
    assert client.asked == ["ana@example.test"]


def test_the_conversations_instructions_are_a_locked_skill_and_every_tool_is_declared():
    talk.check_settings()
    assert talk.SKILL in skills.locked()
    told = talk.instructions()
    assert told.name == "talk_role" and "Say only what a tool returned" in told.text
    assert [tool["name"] for tool in talk_tools.schemas()] == [*talk_tools.BY_NAME, "ask", "do"]
    for tool in talk_tools.schemas():
        assert tool["description"] and tool["input_schema"]["type"] == "object"
        # The model is told of every tool the skill names, and the skill names every tool.
        assert f"`{tool['name']}`" in skills.shipped_text(talk.SKILL)


@pytest.mark.parametrize(("role", "says"), [("admin", talk.SYSADMIN), ("user", talk.NOT_SYSADMIN)])
def test_the_instructions_tell_the_model_the_persons_role(role: str, says: str):
    with works.Work.as_user("ana@example.test", role=role).run():
        assert says in talk.instructions().text


class _Model:
    """The model's side of a conversation: it makes one `do` call, then sends sound, then ends."""

    id = "s-1"

    def __init__(self, frames: list) -> None:
        self.frames, self.sent = frames, []

    def __aiter__(self):
        return self._frames()

    async def _frames(self):
        for frame in self.frames:
            yield frame

    async def send(self, frame) -> None:
        self.sent.append(frame)


async def test_a_call_the_model_makes_before_the_person_has_spoken_has_no_line(monkeypatch, talk_lines_in_memory):
    monkeypatch.setattr(talk_tools.needs_list, "gather", lambda tasks, events: [])
    person, call = Person(), {"type": "tool_call", "tool_call_id": "c-1", "name": "needs", "input": {}}
    held = talk._Held(person, talk_tools.Session(None))
    with works.Work.as_user("ana@example.test").run():
        await talk._from_model(held, _Model([call]))
        assert [json.loads(frame)["type"] for frame in person.got] == ["suggest"] and talk_lines_in_memory == []
        held.spoke("What needs me?")
        await talk._from_model(held, _Model([call]))
    assert [line.tool for _, line in talk_lines_in_memory] == ["needs"]


async def test_a_slow_change_never_holds_the_models_sound(monkeypatch, spend_in_memory, talk_lines_in_memory):
    import asyncio
    import threading

    from meta_harness.planner import talk_catalog
    from planner.test_talk_actions import STOP, Screen, Writes

    release, started = threading.Event(), threading.Event()

    class Slow(Writes):
        def call(self, work, method, path, query=None, body=None):
            started.set()
            release.wait(5)
            return super().call(work, method, path, query, body)

    monkeypatch.setattr(talk_tools.needs_list, "gather", lambda tasks, events: [])
    catalog = talk_catalog.Catalog(
        {"planner": lambda: {"hash": "h", "entries": [{**STOP, "takes": {}, "path": "/v1/x"}]}}
    )
    catalog.refresh()
    session = talk_tools.Session(None, catalog=catalog, services={"planner": Slow({})}, found={STOP["id"]})
    person = Person()
    held = talk._Held(person, session)
    held.console = Screen().console
    held.spoke("Pause it")
    call = {"type": "tool_call", "tool_call_id": "c-1", "name": "do", "input": {"id": STOP["id"]}}
    model = _Model([call, b"\x07", {"type": "turn_end"}])
    with works.Work.as_user("ana@example.test").run():
        await talk._from_model(held, model)
        # The model's sound went through while the change was still in its call.
        assert await asyncio.to_thread(started.wait, 5) and b"\x07" in person.got and model.sent == []
        release.set()
        await asyncio.gather(*held.runs)
    [result] = [frame for frame in model.sent if frame.get("type") == "tool_result"]
    assert result["tool_call_id"] == "c-1" and result["result"]["ran"] and not result["is_error"]
    assert [line.tool for _, line in talk_lines_in_memory] == ["do"]


def _pages(*ids: str) -> str:
    pages = [{"id": one, "says": f"Opens {one}.", "phrases": [f"open {one}"], "address": f"/{one}"} for one in ids]
    return _frame("pages", pages=pages)


async def test_a_pages_frame_after_commands_gives_pages_to_that_conversation_alone():
    catalog = talk_catalog.Catalog({})
    first = talk._Held(
        Person(_frame("commands", commands=[]), _pages("goals")),
        talk_tools.Session(None, catalog=catalog, conversation="c1"),
    )
    second = talk._Held(Person(), talk_tools.Session(None, catalog=catalog, conversation="c2"))
    assert await talk._first(first) == (True, None)
    assert await talk._first(second) == (False, None)
    assert [one["id"] for one in catalog.entries("c1")] == ["goals"]
    assert catalog.entries("c2") == []


@pytest.mark.parametrize(
    ("sent", "zone"),
    [
        ({"zone": "Europe/Paris"}, "Europe/Paris"),
        ({"zone": "Mars/Olympus_Mons"}, ""),
        ({"zone": ["Europe/Paris"]}, ""),
        ({}, ""),
    ],
    ids=["known", "unknown", "not a name", "an older console"],
)
async def test_the_time_zone_the_console_sends_is_kept_when_the_services_know_it(sent: dict, zone: str):
    held = talk._Held(Person(_frame("pages", pages=[], **sent)), talk_tools.Session(None))
    # The conversation goes on whatever zone was sent.
    assert await talk._first(held) == (True, None)
    assert held.session.zone == zone


async def test_a_console_that_sends_only_commands_or_a_page_first_works_as_before():
    catalog = talk_catalog.Catalog({})
    only = talk._Held(
        Person(_frame("commands", commands=[])), talk_tools.Session(None, catalog=catalog, conversation="c1")
    )
    assert await talk._first(only) == (False, None)
    page = _frame("page", goal="g-1")
    other = talk._Held(Person(page, _pages("goals")), talk_tools.Session(None, catalog=catalog, conversation="c2"))
    assert await talk._first(other) == (True, page)
    assert catalog.entries("c1") == [] and catalog.entries("c2") == []
