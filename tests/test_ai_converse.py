"""A spoken conversation through meta_harness.ai.converse: who pays, the spend limits while it runs, its cost
as it grows, and how its failures are told. A staged wire stands in for the HTTP Gateway's socket."""

import json
from decimal import Decimal

import httpx
import pytest

from meta_harness import ai, errors, outside, prompts, remote, spend
from meta_harness.work import Work

MINE = Work.for_deployment("a test")
MODEL = "openai-realtime:gpt-talk"
# The conversation's instructions, as prompts.render gives a prompt from config/prompts.
SYSTEM = prompts.Prompt("talk", "Be brief.", "d1")
TOOLS = [{"name": "needs", "description": "What needs the person.", "input_schema": {"type": "object"}}]


@pytest.fixture(autouse=True)
def gateway(monkeypatch):
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "gw")


def _frame(kind: str, **fields: object) -> str:
    return json.dumps({"type": kind, **fields})


def _usage(usd: str) -> str:
    return _frame("usage", usd_cost=usd)


def _ended(usd: str, reason: str = "client") -> str:
    return _frame("session.ended", reason=reason, usage={"usd_cost": usd})


def _ends_when_asked(last: str) -> remote.Staged:
    """A gateway that answers `session.end` as the real one does: its last report, then the ordinary close."""

    def react(frame: str | bytes) -> None:
        if _kind(frame) == "session.end":
            wire.say(_ended(last)).end()

    wire = remote.Staged(react)
    return wire


def _kind(frame: str | bytes) -> str:
    return "" if isinstance(frame, bytes) else json.loads(frame).get("type", "")


def _sent(wire: remote.Staged) -> list[str]:
    return [_kind(frame) or "sound" for frame in wire.sent]


def _talk(wire: remote.Staged, seen: list[httpx.Request] | None = None, **kwargs: object) -> ai.Conversation:
    return ai.converse(
        kwargs.pop("work", MINE), kwargs.pop("model", MODEL), system=SYSTEM, transport=wire.answers(seen), **kwargs
    )


async def test_a_conversation_is_signed_started_and_carries_sound_and_frames_both_ways():
    wire = remote.Staged().say(_frame("session.started", session_id="s-1"), b"\x01\x02")
    wire.say(_frame("transcript", role="assistant", text="Hi.", final=True), _ended("0")).end()
    seen: list[httpx.Request] = []
    async with _talk(wire, seen, tools=TOOLS, extra={"voice_id": "alloy"}) as talk:
        await talk.send(b"\x09\x09")
        await talk.send({"type": "text", "text": "What needs me?"})
        got = [frame async for frame in talk]
    assert got[1] == b"\x01\x02" and [f["type"] for f in got if isinstance(f, dict)] == [
        "session.started",
        "transcript",
        "session.ended",
    ]
    assert talk.id == "s-1"
    asked = seen[0]
    assert (asked.url.path, asked.headers["authorization"]) == (ai.SPOKEN, "Bearer gw")
    # The job names whose profile pays, and never leaves the process (user_keys.stamp).
    assert "x-mh-job" not in asked.headers
    assert json.loads(wire.sent[0]) == {
        "type": "session.start",
        "engine": "openai-realtime",
        "model": "gpt-talk",
        "system_prompt": "Be brief.",
        "tools": TOOLS,
        "history": [],
        "voice_id": "alloy",
    }
    assert wire.sent[1] == b"\x09\x09" and json.loads(wire.sent[2]) == {"type": "text", "text": "What needs me?"}
    # It ended by itself, so nothing more was sent to end it.
    assert _sent(wire) == ["session.start", "sound", "text"] and wire.closed == (remote.DONE, "")


async def test_what_a_conversation_costs_is_recorded_as_it_grows_and_never_twice(spend_in_memory):
    # Each report is the running total. The last one comes with the end.
    wire = remote.Staged().say(_usage("0.010"), _usage("0.010"), b"\x00", _usage("0.030"), _ended("0.035")).end()
    async with _talk(wire) as talk:
        async for _ in talk:
            pass
    assert [(purpose, model, usd) for _, purpose, _, model, usd in spend_in_memory.rows] == [
        ("talk", MODEL, Decimal("0.010")),
        ("talk", MODEL, Decimal("0.020")),
        ("talk", MODEL, Decimal("0.005")),
    ]
    # Each record names the instructions the conversation ran on, as a single call's does.
    assert spend_in_memory.prompts == [("talk@d1",)] * 3
    assert talk.usd == Decimal("0.035")


def _rows(ledger: spend.Memory) -> list[tuple[str, str, Decimal]]:
    """Which request each row names, what became of it, and its cost."""
    return [(tried.call.request_id, tried.status, tried.usd) for tried in ledger.tries]


GATEWAYS_ID = "f" * 32
STARTED = _frame(
    "session.started", session_id="s-1", request_id=GATEWAYS_ID, engine="openai-realtime", model="gpt-talk"
)


async def test_every_row_of_a_conversation_names_the_one_request_it_is(spend_in_memory: spend.Memory) -> None:
    seen: list[httpx.Request] = []
    wire = remote.Staged().say(STARTED, _usage("0.010"), _ended("0.015")).end()
    async with _talk(wire, seen, work=MINE.on("g-1")) as talk:
        async for _ in talk:
            pass
    assert _rows(spend_in_memory) == [
        (GATEWAYS_ID, spend.ANSWERED, Decimal("0.010")),
        (GATEWAYS_ID, spend.ANSWERED, Decimal("0.005")),
    ]
    assert {(tried.call, tried.goal_id) for tried in spend_in_memory.tries} == {(talk.call, "g-1")}
    assert talk.call.served_by == "openai-realtime:gpt-talk"
    # Muxxy named the handshake. A gateway that gives no id back leaves that one.
    async with _talk(remote.Staged().say(_ended("0.01")).end(), seen) as talk:
        async for _ in talk:
            pass
    first, second = (request.headers[ai.REQUEST_ID] for request in seen)
    assert first != second and talk.call.request_id == second


@pytest.mark.parametrize(
    ("wire", "became"),
    [
        (remote.Staged().say(STARTED, _usage("0.01")).lose(), spend.LOST),
        (remote.Staged().say(STARTED, _usage("0.01"), _frame("error", code="x")).end(1011), spend.FAILED),
    ],
    ids=["lost", "failed"],
)
async def test_a_conversation_cut_off_says_so_once_beside_what_it_cost(
    spend_in_memory: spend.Memory, wire: remote.Staged, became: str
) -> None:
    with pytest.raises(ai.AiError):
        async with _talk(wire) as talk:
            async for _ in talk:
                pass
    assert _rows(spend_in_memory) == [
        (GATEWAYS_ID, spend.ANSWERED, Decimal("0.01")),
        (GATEWAYS_ID, became, Decimal(0)),
    ]


async def test_a_conversation_with_nothing_to_pay_still_leaves_its_row(spend_in_memory: spend.Memory) -> None:
    async with _talk(remote.Staged().say(STARTED, _ended("0")).end()) as talk:
        async for _ in talk:
            pass
    assert _rows(spend_in_memory) == [(GATEWAYS_ID, spend.ANSWERED, Decimal(0))]


async def test_a_conversation_the_caller_leaves_is_ended_and_its_last_cost_counted(spend_in_memory):
    wire = _ends_when_asked("0.020").say(_frame("session.started", session_id="s-2"), _usage("0.012"))
    async with _talk(wire) as talk:
        async for frame in talk:
            if isinstance(frame, dict) and frame["type"] == "usage":
                break
    assert _sent(wire) == ["session.start", "session.end"]
    assert sum(usd for *_, usd in spend_in_memory.rows) == Decimal("0.020")

    # Left by an error of the caller's own: it is still ended, and the error still raised.
    wire = _ends_when_asked("0.004")
    with pytest.raises(ZeroDivisionError):
        async with _talk(wire):
            1 / 0
    assert _sent(wire) == ["session.start", "session.end"]


async def test_no_conversation_opens_for_nobody_with_no_model_or_over_a_limit(monkeypatch, spend_in_memory):
    seen: list[httpx.Request] = []
    with pytest.raises(ai.NoPayer):
        async with _talk(remote.Staged(), seen, work=Work(named=False, payer_named=False)):
            pass
    for model in ("", "none:", "openai-realtime"):
        with pytest.raises(ai.NoModel, match="AI models"):
            async with _talk(remote.Staged(), seen, model=model):
                pass
    monkeypatch.setenv(spend.DAY_SETTING, "1")
    spend.record(MINE, "report", "1.00")
    with pytest.raises(spend.OverLimit):
        async with _talk(remote.Staged(), seen):
            pass
    assert not seen


async def test_a_conversation_that_reaches_a_limit_is_ended_and_says_which(monkeypatch, spend_in_memory):
    monkeypatch.setenv(spend.DAY_SETTING, "1")
    wire = _ends_when_asked("1.20").say(_usage("0.40"), _usage("1.10"), _usage("1.15"))
    async with _talk(wire) as talk:
        got = [frame["type"] async for frame in talk if isinstance(frame, dict)]
    assert isinstance(
        talk.stopped, spend.OverLimit
    ) and "A sysadmin can raise Cap on Muxxy's model calls in 24 hours" in str(talk.stopped)
    # It was told to end once, at the report that reached the limit, and its cost to the end is counted.
    assert _sent(wire) == ["session.start", "session.end"]
    assert got == ["usage", "usage", "usage", "session.ended"]
    assert sum(usd for *_, usd in spend_in_memory.rows) == Decimal("1.20")


async def test_a_conversation_whose_limit_cannot_be_checked_is_ended(monkeypatch):
    def unread(purposes: tuple[str, ...], since: object) -> Decimal:
        raise RuntimeError("no database")

    wire = _ends_when_asked("0.02").say(_usage("0.01"))
    async with _talk(wire) as talk:
        monkeypatch.setattr(spend, "spent", unread)
        async for _ in talk:
            pass
    assert isinstance(talk.stopped, errors.Fault)
    assert _sent(wire) == ["session.start", "session.end"]


async def test_a_failure_is_told_with_the_gateways_own_code_so_it_counts_against_the_right_system():
    told = _frame("error", code="provider_rate_limited", message="The provider is throttling.")
    wire = remote.Staged().say(told).end(4429, "provider_rate_limited")
    with pytest.raises(ai.AiError) as failed:
        async with _talk(wire) as talk:
            async for _ in talk:
                pass
    assert failed.value.what == "The HTTP Gateway answered 429 (provider_rate_limited): The provider is throttling."
    assert failed.value.status == 429
    assert outside.classify(failed.value) == outside.BY_ID["model_provider"]
    # The socket was closed and no end was asked of a conversation that is already over.
    assert _sent(wire) == ["session.start"]

    with pytest.raises(ai.AiError) as service:
        async with _talk(remote.Staged().end(1011, "internal_error")) as talk:
            async for _ in talk:
                pass
    assert service.value.what == "The HTTP Gateway answered 502: internal_error."

    with pytest.raises(ai.AiError, match="stopped answering") as lost:
        async with _talk(remote.Staged().lose()) as talk:
            async for _ in talk:
                pass
    assert lost.value.status is None

    with pytest.raises(ai.AiError, match="not one of its own"):
        async with _talk(_ends_when_asked("0").say("not json")) as talk:
            async for _ in talk:
                pass


async def test_a_conversation_the_gateway_will_not_open_says_why(monkeypatch, spend_in_memory: spend.Memory):
    denial = {"error": "model_denied", "request_id": GATEWAYS_ID}
    refused = httpx.MockTransport(lambda request: httpx.Response(403, json=denial))
    with pytest.raises(ai.AiError) as denied:
        async with ai.converse(MINE, MODEL, system=SYSTEM, transport=refused):
            pass
    assert denied.value.what == "The HTTP Gateway answered 403 (model_denied)." and denied.value.status == 403
    # It was asked, so it has its row. One that never reached the gateway, below, has none.
    assert _rows(spend_in_memory) == [(GATEWAYS_ID, spend.FAILED, Decimal(0))]

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no", request=request)

    async def at_once(seconds: float) -> None:
        return None

    from meta_harness import retrying

    monkeypatch.setattr(retrying, "_async_sleep", at_once)
    with pytest.raises(ai.AiError, match="did not start") as unreachable:
        async with ai.converse(MINE, MODEL, system=SYSTEM, transport=httpx.MockTransport(down)):
            pass
    assert unreachable.value.status is None
    assert len(spend_in_memory.tries) == 1

    monkeypatch.setenv("GATEWAY_URL", "")
    with pytest.raises(ai.NoModel, match="GATEWAY_URL"):
        async with ai.converse(MINE, MODEL, system=SYSTEM):
            pass
