"""The one way Muxxy's services call an AI model (meta_harness.ai), its spend limits (meta_harness.spend), and
the ratchet that keeps every caller on it."""

import ast
import asyncio
import contextlib
import dataclasses
import json
import logging
import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row

import goal_rows
from meta_harness import ai, db, errors, migrations, outside, problems, prompts, retrying, spend
from meta_harness.call_provenance import CallProvenance
from meta_harness.tasks import store as tasks
from meta_harness.work import Work

pytestmark = pytest.mark.db

SRC = Path(__file__).resolve().parents[1] / "src" / "meta_harness"
# A call built by hand: the route after an address held in a variable.
CALLS = re.compile(r"\{\w+\}/v1/structured")
SCHEMA = {"type": "object", "properties": {"name": {"type": "string"}}}
MINE = Work.for_deployment("a test")
# Files that still call the gateway's structured route themselves. The list only shrinks: each moves to ai.ask.
NOT_MOVED: set[str] = set()
# Every read of a cost by the gateway's own name for it, outside ai.py: the file, and what it reads it from. Each is
# Muxxy's own record of a cost, under the same name, but for the last.
COST_READS = {
    ("costs/model_source.py", "payload"),
    ("costs/model_source.py", "passed"),
    ("planner/overview.py", "passed"),
    ("planner/overview.py", "report"),
    ("tasks/spend.py", "payload"),
    # The gateway's answer to the router's classifier call, which ai.py does not make: `task_routed` counts it.
    ("run_service/owner_route.py", "found"),
}
# Every read of whether a model finished, outside ai.py: the file, and what it reads it from.
FINISH_READS = {
    # The Gateway's own protocol, spoken by the fake one, and the harness's, whose events the client prints.
    ("run_service/fake_gateway.py", "result"),
    ("run_service/harness_client.py", "d"),
}
# An answer each kind of call can read.
ANSWERED = {
    "finish_reason": "complete",
    "data": {"name": "x"},
    "vectors": [{"index": 0, "embedding": [0.5]}],
    "text": "hi",
    "engine": "openai",
}
# What each kind of call's row says it was for and names as its model.
ROWS = {"ask": ("report", "openai:gpt-test"), "embed": ("embed", "openai:e"), "hear": ("speech", "openai")}


@pytest.fixture(scope="module", autouse=True)
def migrated():
    try:
        with db.connect(autocommit=True) as conn:
            migrations.apply(conn)
    except Exception as err:  # noqa: BLE001 - any failure to connect means no database for this run
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


@pytest.fixture(autouse=True)
def gateway(monkeypatch, conn, spend_in_memory):
    monkeypatch.setattr(spend, "ledger", spend.Ledger())
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "gw")
    conn.execute("DELETE FROM planner.model_spend")


def _answers(result: dict, seen: list | None = None, status: int = 200) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, json=result)

    return httpx.MockTransport(handler)


async def _ask(transport, work: Work = MINE, job: str = "report", model: str = "openai:gpt-test") -> ai.Answer:
    return await ai.ask(work, job, model, "system", "prompt", SCHEMA, max_tokens=50, transport=transport)


async def _call(kind: str, transport: httpx.MockTransport) -> None:
    """One call of a kind in ROWS."""
    if kind == "ask":
        await _ask(transport)
    elif kind == "embed":
        await ai.embed(MINE, "embed", "openai:e", ["a"], transport=transport)
    else:
        await ai.hear(MINE, b"x", "audio/webm", transport=transport)


async def test_a_call_is_signed_sent_once_and_its_cost_recorded():
    seen: list[httpx.Request] = []
    done = {"finish_reason": "complete", "data": {"name": "x"}, "usd_cost": "0.0125"}
    answer = await _ask(_answers(done, seen))
    assert (answer.data, answer.model, answer.usd) == ({"name": "x"}, "openai:gpt-test", "0.0125")
    assert len(seen) == 1 and "cache" not in json.loads(seen[0].content)
    assert str(seen[0].url) == "http://gateway.test/v1/structured"
    assert seen[0].headers["Authorization"] == "Bearer gw"
    assert spend.spent((), spend.day(__import__("datetime").datetime.now(__import__("datetime").UTC))) == Decimal(
        "0.0125"
    )


@pytest.mark.parametrize("status", [200, 502])
async def test_a_call_sends_a_prompts_text_and_its_cost_record_names_the_prompt(
    conn: psycopg.Connection, status: int
) -> None:
    seen: list[httpx.Request] = []
    told = prompts.render("hello-v1")
    transport = _answers({**ANSWERED, "usd_total": "0.01"}, seen, status)

    with contextlib.nullcontext() if status == 200 else pytest.raises(ai.AiError):
        await ai.ask(MINE, "report", "openai:gpt-test", "system", told, SCHEMA, max_tokens=50, transport=transport)

    assert json.loads(seen[0].content)["prompt"] == told.text
    (row,) = conn.execute("SELECT prompts FROM planner.model_spend").fetchall()
    assert row == ([f"hello-v1@{told.digest}"],)


@pytest.mark.parametrize("status", [200, 400])
@pytest.mark.parametrize("kind", ROWS)
async def test_what_a_call_cost_counts_against_the_spend_limits_whether_it_answered_or_was_refused(
    monkeypatch: pytest.MonkeyPatch, conn: psycopg.Connection, kind: str, status: int
) -> None:
    monkeypatch.setenv(spend.DAY_SETTING, "1")
    with contextlib.nullcontext() if status == 200 else pytest.raises(ai.AiError, match="answered 400"):
        await _call(kind, _answers({**ANSWERED, "usd_total": "1.00"}, status=status))
    assert conn.execute("SELECT purpose, model FROM planner.model_spend").fetchall() == [ROWS[kind]]
    seen: list[httpx.Request] = []
    with pytest.raises(spend.OverLimit):
        await _call(kind, _answers(ANSWERED, seen))
    assert not seen


@pytest.mark.parametrize("cost", [{}, {"usd_total": None}, {"usd_total": "0"}])
@pytest.mark.parametrize("kind", ROWS)
async def test_a_refused_call_that_cost_nothing_is_a_failed_call_at_no_cost(
    conn: psycopg.Connection, kind: str, cost: dict
) -> None:
    with pytest.raises(ai.AiError, match="answered 400"):
        await _call(kind, _answers({"error": "bad_request", "detail": "bad schema", **cost}, status=400))
    assert conn.execute("SELECT status, usd FROM planner.model_spend").fetchall() == [(spend.FAILED, 0)]


# What Gateway 3.7.0 says of a call beside its answer, and what a row and an answer's `call` keep of it.
GATEWAYS_ID = "f" * 32
SERVED = {
    "request_id": GATEWAYS_ID,
    "engine": "openai",
    "model": "gpt-fallback",
    "provider": "openai",
    "provider_reported_model": "gpt-fallback-2026-11-02",
    "provider_response_id": "resp_1",
    "served_by_fallback": True,
    "cache_hit": True,
}
KEPT = {
    "request_id": GATEWAYS_ID,
    "provider": "openai",
    "model_version": "gpt-fallback-2026-11-02",
    "served_by": "openai:gpt-fallback",
    "response_id": "resp_1",
    "fell_back": True,
    "cache_hit": True,
}
NOT_KNOWN = dict.fromkeys(KEPT)


def _kept(conn: psycopg.Connection) -> list[dict]:
    """The rows the calls left, in the order they ended, without what every row has had from the start."""
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute("SELECT * FROM planner.model_spend ORDER BY at").fetchall()
    return [{k: v for k, v in row.items() if k not in ("id", "at", "payer", "prompts")} for row in rows]


def _in_turn(
    *answers: httpx.Response | Exception, sent: list[str] | None = None, bodies: list[dict] | None = None
) -> httpx.MockTransport:
    """A gateway that gives these answers one after another. sent: the id each request came under, read as it comes,
    since each try of a call is the same request. bodies: what each request asked."""
    left = iter(answers)

    def handler(request: httpx.Request) -> httpx.Response:
        if sent is not None:
            sent.append(request.headers[ai.REQUEST_ID])
        if bodies is not None:
            bodies.append(json.loads(request.content))
        answer = next(left)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return httpx.MockTransport(handler)


@pytest.fixture
def at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """A call is tried again with no wait."""

    async def no_wait(seconds: float) -> None:
        return None

    monkeypatch.setattr(retrying, "_async_sleep", no_wait)


@pytest.mark.parametrize(
    ("answer", "status", "usd", "kept"),
    [
        (httpx.Response(200, json={**ANSWERED, **SERVED, "usd_total": "0.02"}), spend.ANSWERED, "0.02", KEPT),
        # The answer came. What the feature makes of it is the feature's.
        (httpx.Response(200, json={**SERVED, "finish_reason": "length"}), spend.ANSWERED, "0", KEPT),
        # An older gateway names nothing of the call, so the id Muxxy sent stands.
        (
            httpx.Response(200, json={"finish_reason": "complete", "data": {}}),
            spend.ANSWERED,
            "0",
            {"fell_back": False, "cache_hit": False},
        ),
        (
            httpx.Response(502, json={"error": "provider_error", "request_id": GATEWAYS_ID, "usd_total": "0.01"}),
            spend.FAILED,
            "0.01",
            {"request_id": GATEWAYS_ID},
        ),
        # A failure whose body says nothing still has the id in its header.
        (
            httpx.Response(500, text="oops", headers={"X-Request-Id": GATEWAYS_ID}),
            spend.FAILED,
            "0",
            {"request_id": GATEWAYS_ID},
        ),
        (httpx.ReadError("gone"), spend.LOST, "0", {}),
    ],
    ids=["answered", "answered-unfinished", "answered-older-gateway", "failed", "failed-header-only", "lost"],
)
async def test_a_call_keeps_which_call_it_was_what_became_of_it_and_what_it_was_about(
    conn: psycopg.Connection, answer: httpx.Response | Exception, status: str, usd: str, kept: dict
) -> None:
    sent: list[str] = []
    with contextlib.suppress(ai.AiError), spend.recorded_on("goal_update_written"):
        done = await _ask(_in_turn(answer, sent=sent), work=MINE.on("g-1", "t-1").about("acme/web"))
        assert done.call.request_id == {**{"request_id": sent[0]}, **kept}["request_id"]
    assert _kept(conn) == [
        {
            **NOT_KNOWN,
            "request_id": sent[0],
            **kept,
            "purpose": "report",
            "model": "openai:gpt-test",
            "usd": Decimal(usd),
            "status": status,
            "event": "goal_update_written",
            "goal_id": "g-1",
            "task_id": "t-1",
            "repo": "acme/web",
        }
    ]


@pytest.mark.parametrize("kind", ROWS)
async def test_every_try_goes_under_its_own_id_and_leaves_its_own_row(
    conn: psycopg.Connection, at_once: None, kind: str
) -> None:
    sent: list[str] = []
    tried = [httpx.Response(503, json={"error": "provider_error", "usd_total": usd}) for usd in ("0.01", "0.02")]
    await _call(kind, _in_turn(*tried, httpx.Response(200, json={**ANSWERED, "usd_total": "0.04"}), sent=sent))
    await _call(kind, _in_turn(httpx.Response(200, json=ANSWERED), sent=sent))
    assert len(set(sent)) == 4 and all(re.fullmatch(r"[0-9a-f]{32}", one) for one in sent)
    rows = _kept(conn)
    assert [row["request_id"] for row in rows] == sent
    assert [row["status"] for row in rows] == [spend.FAILED, spend.FAILED, spend.ANSWERED, spend.ANSWERED]
    assert sum(row["usd"] for row in rows) == Decimal("0.07")


async def test_an_answer_names_the_try_that_gave_it_and_its_cost_alone(at_once: None) -> None:
    refused = httpx.Response(503, json={"error": "provider_error", "request_id": "e" * 32, "usd_total": "0.01"})
    answer = await _ask(_in_turn(refused, httpx.Response(200, json={**ANSWERED, **SERVED, "usd_total": "0.02"})))
    assert answer.usd == "0.02"
    assert {k: v for k, v in dataclasses.asdict(answer.call).items() if k != "at"} == KEPT


def _named(name: str, **more: object) -> httpx.Response:
    """A finished answer with this name."""
    return httpx.Response(200, json={**ANSWERED, "data": {"name": name}, "usd_total": "0.01", **more})


def _good(data: dict) -> str | None:
    """A caller's check: the only name it can use is "good"."""
    return None if data["name"] == "good" else f"Its name is {data['name']}."


async def _ask_for_good(
    *answers: httpx.Response | Exception,
    bodies: list[dict] | None = None,
    check: ai.Check = _good,
    again_within: float | None = None,
) -> ai.Answer:
    return await ai.ask(
        MINE,
        "report",
        "openai:gpt-test",
        "system",
        prompts.render("hello-v1"),
        SCHEMA,
        max_tokens=50,
        transport=_in_turn(*answers, bodies=bodies),
        check=check,
        again_within=again_within,
    )


async def test_a_rejected_answer_is_asked_for_again_with_what_was_wrong_past_the_cache(
    conn: psycopg.Connection,
) -> None:
    bodies: list[dict] = []
    answer = await _ask_for_good(_named("bad"), _named("worse", usd_total="0.02"), _named("good"), bodies=bodies)

    first, second, third = bodies
    assert "cache" not in first and [second["cache"], third["cache"]] == ["bypass", "bypass"]
    assert first["prompt"] == prompts.render("hello-v1").text
    assert second["prompt"].startswith(first["prompt"]) and "- Its name is bad." in second["prompt"]
    assert "- Its name is bad.\n- Its name is worse." in third["prompt"], "an answer must put every problem right"
    asked_the_same = [{k: v for k, v in body.items() if k not in ("prompt", "cache")} for body in bodies]
    assert asked_the_same == [asked_the_same[0]] * 3
    # The call cost what its asks cost together, and each ask left its own row, with the prompts it used.
    assert (answer.data, answer.usd) == ({"name": "good"}, "0.04")
    rows = conn.execute("SELECT usd, prompts FROM planner.model_spend ORDER BY at").fetchall()
    assert [usd for usd, _ in rows] == [Decimal("0.01"), Decimal("0.02"), Decimal("0.01")]
    names = [[use.partition("@")[0] for use in used] for _, used in rows]
    assert names == [["hello-v1"], ["hello-v1", "answer-not-usable"], ["hello-v1", "answer-not-usable"]]


async def test_a_rejected_answer_the_cache_gave_is_replaced_and_uses_no_ask(conn: psycopg.Connection) -> None:
    """2026-12-31: the gateway gave a kept answer Muxxy could not use to every later try for an hour."""
    bodies: list[dict] = []
    kept = _named("bad", cache_hit=True, usd_total="0")
    with pytest.raises(ai.UnusableAnswer) as raised:
        await _ask_for_good(kept, *[_named("bad")] * ai.ASKS, bodies=bodies)

    assert len(bodies) == ai.ASKS + 1
    assert bodies[1] == {**bodies[0], "cache": "bypass"}, "the same request, sent to the model"
    assert bodies[2]["prompt"] != bodies[0]["prompt"]
    assert raised.value.answer.usd == "0.03"
    assert [row["cache_hit"] for row in _kept(conn)] == [True, False, False, False]


async def test_a_kept_answer_the_check_accepts_is_used() -> None:
    bodies: list[dict] = []
    answer = await _ask_for_good(_named("good", cache_hit=True), bodies=bodies)
    assert answer.data == {"name": "good"} and answer.call.cache_hit and len(bodies) == 1


async def test_a_call_whose_asks_run_out_is_muxxys_fault_however_a_feature_wraps_it() -> None:
    bodies: list[dict] = []
    with pytest.raises(ai.UnusableAnswer) as raised:
        await _ask_for_good(_named("bad"), _named("bad"), _named("worse"), _named("good"), bodies=bodies)

    unusable = raised.value
    assert len(bodies) == ai.ASKS == 3
    assert (unusable.kind, unusable.wrong) == (errors.FAULT, "Its name is worse.")
    assert (unusable.answer.data, unusable.answer.usd) == ({"name": "worse"}, "0.03")
    assert unusable.what == "Muxxy could not use the model's answer after 3 tries. Its name is worse."
    assert ai.then(unusable, "Write it yourself.") == f"{unusable.what} Write it yourself."
    # A feature's own error over it, logged as an outage, still says whose fault it was.
    wrapped = errors.OutsideError("The goal could not be named.")
    wrapped.__cause__ = unusable
    record = logging.LogRecord("meta_harness.x", logging.WARNING, "x.py", 1, "no name: %s", (wrapped,), None)
    record.problem = "outside"
    assert problems.mark(record) == "defect" and outside.classify(wrapped) is None


async def test_a_check_may_be_awaited() -> None:
    async def good_later(data: dict) -> str | None:
        await asyncio.sleep(0)
        return _good(data)

    bodies: list[dict] = []
    answer = await _ask_for_good(_named("bad"), _named("good"), bodies=bodies, check=good_later)

    assert answer.data == {"name": "good"} and len(bodies) == 2
    assert "- Its name is bad." in bodies[1]["prompt"], "what the check said, once awaited"


@pytest.mark.parametrize(
    ("each_takes", "kept", "requests", "said"),
    [
        (10, False, 3, "after 3 tries."),
        (20, False, 2, "after 2 tries."),
        (40, False, 1, "after 1 try."),
        # Nor is the same request sent past the cache.
        (40, True, 1, "after 1 try."),
    ],
)
async def test_no_ask_starts_once_the_callers_time_has_passed(
    monkeypatch: pytest.MonkeyPatch, each_takes: int, kept: bool, requests: int, said: str
) -> None:
    now = [1000.0]
    monkeypatch.setattr(ai, "time", Mock(monotonic=lambda: now[0]))

    def slowly(data: dict) -> str | None:
        now[0] += each_takes
        return _good(data)

    bodies: list[dict] = []
    with pytest.raises(ai.UnusableAnswer, match=said) as raised:
        await _ask_for_good(*[_named("bad", cache_hit=kept)] * 4, bodies=bodies, check=slowly, again_within=30)

    assert len(bodies) == requests
    assert raised.value.answer.usd == str(Decimal("0.01") * requests)


async def test_what_the_calls_inside_cost_is_counted_whatever_ends_them(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(spend.ledger, "add", Mock(side_effect=OSError("no database")))
    with spend.counted() as tries, pytest.raises(ai.AiError, match="answered 502"):
        await _ask_for_good(_named("bad"), httpx.Response(502, json={"error": "provider_error", "usd_total": "0.05"}))
    await _ask_for_good(_named("good"))

    counted = [(tried.status, tried.usd) for tried in tries]
    assert counted == [(spend.ANSWERED, Decimal("0.01")), (spend.FAILED, Decimal("0.05"))], "and none made after"


async def test_a_spend_limit_reached_between_two_asks_stops_the_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(spend.DAY_SETTING, "1")
    bodies: list[dict] = []
    with pytest.raises(spend.OverLimit):
        await _ask_for_good(_named("bad", usd_total="1.00"), _named("good"), bodies=bodies)
    assert len(bodies) == 1


async def test_an_answer_the_model_did_not_finish_never_reaches_the_check() -> None:
    bodies: list[dict] = []
    with pytest.raises(ai.AiError, match="did not finish") as raised:
        await _ask_for_good(_named("bad", finish_reason="length"), bodies=bodies)
    assert raised.value.finish == "length" and len(bodies) == 1, "asked the same way it would be cut again"


@pytest.mark.parametrize(
    ("data", "said"),
    [
        ({"title": "Fix it", "what": "All of it"}, None),
        ({"title": " ", "what": "All of it"}, "It has no title."),
        ({"what": None}, "It has no title and no what."),
    ],
)
def test_an_empty_text_is_named(data: dict, said: str | None) -> None:
    assert ai.empty(data, "title", "what") == said


@pytest.mark.parametrize("kind", ROWS)
async def test_a_call_that_never_left_leaves_no_row(conn: psycopg.Connection, at_once: None, kind: str) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no", request=request)

    with pytest.raises(ai.AiError):
        await _call(kind, httpx.MockTransport(down))
    assert _kept(conn) == []


async def test_a_row_holds_nothing_a_call_said(conn: psycopg.Connection) -> None:
    """The prompt, the answer, a failure's text and the names of what a call is about stay out of its record, in every
    field a gateway could put them in."""
    secret = "Pelican budget is 40 million"
    said = {"request_id": secret, "provider": secret, "provider_reported_model": secret, "provider_response_id": secret}
    answered = {**ANSWERED, **said, "data": {"name": secret}, "engine": secret, "model": secret}
    calls: list[CallProvenance] = []
    for given in (
        httpx.Response(200, json=answered),
        httpx.Response(500, json={**said, "error": secret, "detail": secret}, headers={"X-Request-Id": secret}),
        httpx.Response(500, text=secret),
        httpx.ReadError(secret),
    ):
        work = MINE.on(secret, secret).about(secret)
        with contextlib.suppress(ai.AiError), spend.recorded_on(secret):
            done = await ai.ask(
                work, "report", "openai:gpt-test", secret, secret, SCHEMA, max_tokens=50, transport=_in_turn(given)
            )
            assert done.data == {"name": secret}
            calls.append(done.call)
    # A transcription's row takes its model from the engine the gateway names, so that must read as a name too.
    for given in (httpx.Response(200, json=answered), httpx.Response(500, json={**said, "engine": secret})):
        with contextlib.suppress(ai.AiError):
            await ai.hear(MINE, b"x", "audio/webm", transport=_in_turn(given))
    rows = conn.execute("SELECT to_jsonb(m)::text FROM planner.model_spend m").fetchall()
    assert len(rows) == 6 and len(calls) == 1
    assert not [text for text in [*map(str, rows), *map(str, calls)] if "elican" in text]


@pytest.mark.parametrize(
    ("total", "answering", "counted"),
    [
        # Every provider call the request made, a failed one before the fallback answered included.
        ("0.05", "0.02", "0.05"),
        # One of them has no known price, so there is no total: the answering call alone.
        (None, "0.02", "0.02"),
        (None, None, "0"),
        # A total of nothing is a total.
        ("0", "0.02", "0"),
    ],
)
async def test_an_answer_costs_every_provider_call_its_request_made(
    conn: psycopg.Connection, total: str | None, answering: str | None, counted: str
) -> None:
    answer = await _ask(_answers({**ANSWERED, "usd_total": total, "usd_cost": answering}))
    assert answer.usd == counted
    assert conn.execute("SELECT usd FROM planner.model_spend").fetchall() == [(Decimal(counted),)]


async def test_work_that_named_nobody_to_pay_makes_no_call():
    seen: list[httpx.Request] = []
    with pytest.raises(ai.NoPayer) as raised:
        await _ask(_answers({}, seen), work=Work(named=False, payer_named=False))
    assert not seen
    assert isinstance(raised.value, errors.Fault)


async def test_a_call_over_a_spend_limit_is_not_made_and_says_how_to_raise_it(monkeypatch):
    monkeypatch.setenv(spend.DAY_SETTING, "1")
    spend.record(MINE, "report", "1.00", "openai:gpt-test")
    seen: list[httpx.Request] = []
    with pytest.raises(spend.OverLimit) as raised:
        await _ask(_answers({}, seen))
    assert not seen
    assert isinstance(raised.value, errors.SettingError)
    assert "A sysadmin can raise Cap on Muxxy's model calls in 24 hours" in str(raised.value)
    # Muxxy Health's button and the console's link open the field (spend.Limit fix_at, fix_field).
    assert (raised.value.fix_at, raised.value.fix_field) == ("config:advanced", "model_calls_day_usd")


@pytest.mark.parametrize("kind", ROWS)
async def test_a_failed_try_that_reaches_a_spend_limit_is_not_sent_again(
    conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch, at_once: None, kind: str
) -> None:
    monkeypatch.setenv(spend.DAY_SETTING, "1")
    sent: list[str] = []
    failed = httpx.Response(503, json={"error": "provider_error", "usd_total": "1.00"})
    with pytest.raises(spend.OverLimit):
        await _call(kind, _in_turn(failed, httpx.Response(200, json=ANSWERED), sent=sent))
    assert len(sent) == 1
    assert [(row["status"], row["usd"]) for row in _kept(conn)] == [(spend.FAILED, Decimal("1.00"))]


async def test_texts_embedded_in_batches_stop_at_a_spend_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(spend.DAY_SETTING, "1")
    monkeypatch.setattr(ai, "EMBED_MOST", 1)
    sent: list[str] = []
    paid = httpx.Response(200, json={**ANSWERED, "usd_total": "1.00"})
    with pytest.raises(spend.OverLimit):
        await ai.embed(MINE, "embed", "openai:e", ["a", "b"], transport=_in_turn(paid, paid, sent=sent))
    assert len(sent) == 1


async def test_a_limit_covers_only_its_own_purposes(monkeypatch):
    rule = spend.limit(
        spend.Limit(
            name="a test",
            says="The test feature",
            window_says="today",
            raise_it="Raise it in Settings.",
            purposes=("draft",),
            since=spend.day,
            most=lambda: Decimal("0.50"),
        )
    )
    try:
        spend.record(MINE, "draft", "0.50")
        with pytest.raises(spend.OverLimit, match="The test feature"):
            spend.allow(MINE, "draft")
        spend.allow(MINE, "report")
    finally:
        spend._limits.pop(rule.name)


def test_personal_limits_count_one_payer_but_the_deployment_still_counts_everyone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(spend.DAY_SETTING, "2")
    rule = spend.Limit(
        name="personal",
        says="your drafts",
        window_says="today",
        raise_it="Try tomorrow.",
        purposes=("draft", "writing.draft"),
        since=spend.day,
        most=lambda: Decimal("1"),
        per_payer=True,
    )
    monkeypatch.setitem(spend._limits, rule.name, rule)
    ana = Work.as_user(" ANA@example.com ")
    bo = Work.as_user("bo@example.com")
    spend.record(ana, "draft", "0.60")
    spend.record(ana, "writing.draft", "0.40")
    spend.record(bo, "report", "0.50")
    assert rule.total(bo, datetime.now(UTC)) == 0
    assert spend.over(ana, "draft").limit == rule
    assert spend.over(ana, "writing.draft").limit == rule
    spend.allow(bo, "draft")
    with pytest.raises(errors.Fault):
        spend.allow(MINE, "draft")
    spend.record(bo, "draft", "0.50")
    assert spend.over(bo, "draft").limit.name == "model calls"


def test_a_shared_limit_counts_a_goal_its_reader_may_not_see(
    monkeypatch: pytest.MonkeyPatch, conn: psycopg.Connection
) -> None:
    """The row rules hide Bo's goal from Ana's work. What it spent still counts when her request asks for a call."""
    monkeypatch.setenv(spend.DAY_SETTING, "1")
    goal_id = goal_rows.insert(conn, "bo@example.com")
    spend.record(Work.as_user("bo@example.com").on(goal_id), "report", "1.00")
    ana = Work.from_request("ana@example.com", "user")
    with ana.run(), pytest.raises(spend.OverLimit):
        spend.allow(ana, "report")


def test_a_user_reads_no_call_made_for_another_users_goal(conn: psycopg.Connection) -> None:
    goals = {who: goal_rows.insert(conn, who) for who in ("ana@example.com", "bo@example.com")}
    for who, goal_id in goals.items():
        spend.record(Work.as_user(who).on(goal_id), "report", "0.01")

    def read(work: Work) -> set[str]:
        with db.session(work, autocommit=True) as held:
            return {goal_id for (goal_id,) in held.execute("SELECT goal_id FROM planner.model_spend")}

    assert read(Work.from_request("ana@example.com", "user")) == {goals["ana@example.com"]}
    assert read(MINE) == set(goals.values())


def test_a_call_for_a_task_is_a_call_for_its_goal(conn: psycopg.Connection) -> None:
    """The row rules go by the goal, so a row that named the task alone would be every user's to read."""
    goal_id = goal_rows.insert(conn, "bo@example.com")
    new = tasks.NewTask(f"test:{uuid4().hex}", "acme/web", "bug", 0, "Save", "", ["make test"])
    mine, _ = tasks.create(conn, "test", dataclasses.replace(new, goal_id=goal_id), internal=True)
    alone, _ = tasks.create(conn, "test", dataclasses.replace(new, external_ref=f"{new.external_ref}-b"), internal=True)
    for task_id in (mine["id"], alone["id"], "t-gone"):
        spend.record(MINE.on(task_id=task_id), "report", "0.01")
    assert conn.execute("SELECT task_id, goal_id FROM planner.model_spend ORDER BY at").fetchall() == [
        (mine["id"], goal_id),
        (alone["id"], None),
        ("t-gone", None),
    ]


@pytest.mark.parametrize(
    ("system", "prompt", "schema"), [("長" * 400, "", {}), ("", "a" * 1000, {}), ("", "", {"description": "a" * 1000})]
)
async def test_the_optional_input_check_counts_instructions_text_and_schema_before_dispatch(
    system: str, prompt: str, schema: dict
) -> None:
    seen: list[httpx.Request] = []
    with pytest.raises(ai.AiError, match="too long") as refused:
        await ai.ask(
            MINE,
            "report",
            "openai:gpt-test",
            system,
            prompt,
            schema,
            max_tokens=50,
            max_input_tokens=1000,
            transport=_answers({}, seen),
        )
    assert not refused.value.sent and not seen


async def test_a_job_with_no_model_and_a_service_with_no_gateway_say_what_to_set(monkeypatch):
    with pytest.raises(ai.NoModel, match="AI models"):
        await _ask(_answers({}), model="none:")
    monkeypatch.delenv("GATEWAY_URL")
    with pytest.raises(ai.NoModel, match="GATEWAY_URL"):
        await _ask(_answers({}))


@pytest.mark.parametrize("missing", ["GATEWAY_URL", "GATEWAY_API_KEY"])
def test_a_service_can_tell_whether_its_gateway_is_set_up_without_a_call(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    assert ai.gateway_configured()
    monkeypatch.delenv(missing)
    assert not ai.gateway_configured()


async def test_a_refusal_and_an_unfinished_answer_are_one_error_and_a_paid_call_is_still_recorded():
    with pytest.raises(ai.AiError, match="answered 400"):
        await _ask(_answers({"detail": "bad schema"}, status=400))
    with pytest.raises(ai.AiError, match="did not finish"):
        await _ask(_answers({"finish_reason": "length", "data": None, "usd_cost": "0.02"}))
    assert spend.spent((), spend.last_day(__import__("datetime").datetime.now(__import__("datetime").UTC))) == Decimal(
        "0.02"
    )


async def test_a_refusal_names_the_gateways_code_so_a_providers_failure_counts_against_the_provider():
    provider = {"error": "provider_error", "detail": "every provider failed."}
    with pytest.raises(ai.AiError) as asked:
        await _ask(_answers(provider, status=502))
    assert asked.value.what == "The HTTP Gateway answered 502 (provider_error): every provider failed."
    assert (asked.value.status, asked.value.detail) == (502, "every provider failed.")
    assert outside.classify(asked.value) == outside.BY_ID["model_provider"]

    store = {"error": "run_grant_store_unavailable"}
    with pytest.raises(ai.AiError) as embedded:
        await ai.embed(MINE, "similar", "openai:e", ["a"], transport=_answers(store, status=503))
    # A code with no reason of its own is said once.
    assert embedded.value.what == "The HTTP Gateway answered 503 (run_grant_store_unavailable)."
    assert outside.classify(embedded.value) == outside.BY_ID["model_gateway"]

    with pytest.raises(ai.AiError) as heard:
        await ai.hear(MINE, b"x", "audio/webm", transport=_answers(provider, status=502))
    # What was said is the caller's to word (planner/speech_api.py), from the detail.
    assert heard.value.what == "The HTTP Gateway answered 502 (provider_error)."
    assert (heard.value.status, heard.value.detail) == (502, "every provider failed.")
    assert outside.classify(heard.value) == outside.BY_ID["model_provider"]

    with pytest.raises(ai.AiError) as plain:
        await _ask(_answers({"detail": "bad gateway"}, status=502))
    assert plain.value.what == "The HTTP Gateway answered 502: bad gateway."


def test_only_ai_calls_the_gateways_structured_route():
    found = {
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if path.name != "ai.py" and CALLS.search(path.read_text(encoding="utf-8"))
    }
    added = sorted(found - NOT_MOVED)
    assert not added, f"ask the model through meta_harness.ai.ask: {added}"
    assert not sorted(NOT_MOVED - found), "take what has moved out of NOT_MOVED"


def _reads(tree: ast.AST, *keys: str) -> set[str]:
    """What the code reads one of these keys of the gateway's answer from, by key or with `get`."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
            read, key = node.value, node.slice
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
            read, key = node.func.value, node.args[0] if node.args else None
        else:
            continue
        if isinstance(key, ast.Constant) and key.value in keys:
            found.add(ast.unparse(read))
    return found


def test_only_ai_reads_the_cost_from_a_models_raw_answer() -> None:
    found = {
        (str(path.relative_to(SRC)), read)
        for path in SRC.rglob("*.py")
        if path.name != "ai.py"
        for read in _reads(ast.parse(path.read_text(encoding="utf-8")), "usd_cost", "usd_total")
    }
    added = sorted(found - COST_READS)
    assert not added, f"take what a model call cost from ai.Answer.usd: {added}"
    assert not sorted(COST_READS - found), "take what no longer reads a cost out of COST_READS"


def test_only_ai_reads_whether_a_model_finished() -> None:
    found = {
        (str(path.relative_to(SRC)), read)
        for path in SRC.rglob("*.py")
        if path.name != "ai.py"
        for read in _reads(ast.parse(path.read_text(encoding="utf-8")), "finish_reason")
    }
    added = sorted(found - FINISH_READS)
    assert not added, f"ai.ask answers only when the model finished. Give it a check for anything more: {added}"
    assert not sorted(FINISH_READS - found), "take what no longer reads it out of FINISH_READS"


async def test_a_call_names_its_job_or_the_event_that_records_its_cost_as_its_workflow():
    """The gateway's cost record keeps the workflow, so the Costs page counts a call an event records once."""
    seen: list[httpx.Request] = []
    done = {"finish_reason": "complete", "data": {"name": "x"}, "usd_cost": "0.01"}

    @spend.records("goal_titled")
    async def titled() -> ai.Answer:
        return await _ask(_answers(done, seen), job="write")

    await _ask(_answers(done, seen), job="write")
    with spend.recorded_on("goal_drafted"):
        await _ask(_answers(done, seen), job="write")
    await titled()
    await _ask(_answers(done, seen), job="report")
    await ai.hear(MINE, b"sound", "audio/webm", transport=_answers({"text": "hi", "usd_cost": "0"}, seen))
    assert [r.headers["X-Workflow-Id"] for r in seen] == [
        "write",
        "recorded:goal_drafted",
        "recorded:goal_titled",
        "report",
        "speech",
    ]
