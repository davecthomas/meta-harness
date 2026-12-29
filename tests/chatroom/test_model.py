"""Chatroom's structured calls, personal budgets and local writing checks, with a fake gateway."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, tzinfo
from decimal import Decimal
from unittest.mock import AsyncMock

import httpx
import pytest

from meta_harness import ai, charter, errors, outbound, overrides, prompts, remote, skill_chain, spend, user_keys, work
from meta_harness.chatroom import model, service, tools, voices
from meta_harness.config import ai_models, catalog, skills
from meta_harness.outbound import credentials, rules
from meta_harness.planner import user_keys_api
from meta_harness.run_service import writing

OWNER = "ana@example.com"
OTHER = "bo@example.com"
MODEL = "claude-haiku-4-5"
ORDER = [f"claude:{MODEL}", "claude:claude-haiku-5-5"]
CONFIRMED = ", ".join(ORDER)
REPO = "kiteyard/tickets"
QUIET = {"signal": "repeat", "tool": "quiet"}


class Gateway:
    def __init__(self) -> None:
        self.seen: list[httpx.Request] = []
        self.profiles: dict[str, dict] = {}
        self.code = 200
        self.body = {"finish_reason": "complete", "data": QUIET, "usd_cost": "0.004"}

    def register(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "PUT" and request.url.path.startswith("/v1/model-profiles/")
        self.profiles[request.url.path.split("/")[-1]] = json.loads(request.content)
        return httpx.Response(200, json={})

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        return httpx.Response(self.code, json=self.body)


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch, model_catalog: catalog.Catalog) -> Iterator[Gateway]:
    monkeypatch.delenv("MH_CONFIG_SOURCE", raising=False)
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "gw")
    monkeypatch.setenv(user_keys.SETTING, "file:/unused")
    monkeypatch.setattr(user_keys_api, "_standing", {})
    monkeypatch.setattr(user_keys_api, "held", lambda owner: {"anthropic": {}})
    fake = Gateway()
    monkeypatch.setattr(user_keys_api, "_registered", {})
    monkeypatch.setattr(user_keys_api, "job_transport", httpx.MockTransport(fake.register))
    monkeypatch.setattr(remote, "_Upgrades", lambda proxy: httpx.MockTransport(fake))
    before = user_keys._resolve, user_keys._job_profile, user_keys._providers
    model.check_settings()
    try:
        yield fake
    finally:
        user_keys.install(*before)


async def _turn(owner: str = OWNER, confirmed: str = CONFIRMED) -> dict:
    invitation = tools.Invitation(
        speakers=[{"seat": 1, "name": "Quill", "voice": "Historian"}],
        seat=1,
        sources=[{"kind": "insight", "text": "The printer stores every receipt."}],
        automatic=True,
    )
    data, _ = await model.ask(owner, "admin", REPO, confirmed, *invitation.request())
    return data


async def test_a_quiet_turn_uses_the_personal_profile_and_records_the_cost_and_prompts(
    gateway: Gateway, spend_in_memory: spend.Memory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ai_models, "call_models", lambda job: ORDER[:1])
    with work.Work.for_deployment("a timer").run():
        assert await _turn(" ANA@example.com ", confirmed=MODEL) == QUIET
        assert work.current().payer is None
    [request] = gateway.seen
    assert str(request.url) == "http://gateway.test/v1/structured"
    assert (
        request.headers[user_keys.PROFILE_HEADER]
        == request.headers[user_keys.CALLER_HEADER]
        == user_keys.user_id(OWNER)
    )
    assert request.headers[user_keys.PROJECT_HEADER] == REPO
    assert request.headers[user_keys.WORKFLOW_HEADER] == "chatroom"
    body = json.loads(request.content)
    # No thinking, and room to finish: thinking counts toward the limit and once used all of a smaller one.
    assert (body["engine"], body["model"], body["max_response_tokens"], body["thinking"]) == (
        "claude",
        MODEL,
        2048,
        "off",
    )
    turn = rules.after(charter.after(prompts.render("chatroom-turn-v2")))
    assert body["system_prompt"] == str(skill_chain.after(turn, model.chain()))
    assert "printer" in body["prompt"] and "printer" not in body["system_prompt"]
    assert '"turn":"auto"' in body["prompt"]
    assert "max_input_tokens" not in body
    [row] = spend_in_memory.rows
    assert row[1:] == ("chatroom", OWNER, f"claude:{MODEL}", Decimal("0.004"))
    assert [p.partition("@")[0] for p in spend_in_memory.prompts[0]] == [
        "chatroom-turn-v2",
        "skill-chain",
        "chatroom-input",
    ]
    assert model.status(OWNER)["day"]["remaining_usd"] == 0.996


async def test_the_gateway_gets_the_confirmed_order_for_one_paid_turn(
    gateway: Gateway, spend_in_memory: spend.Memory
) -> None:
    assert model.status(OWNER)["model"] == CONFIRMED
    await _turn()
    [request] = gateway.seen
    profile = request.headers[user_keys.PROFILE_HEADER]
    assert profile.startswith(f"{user_keys.user_id(OWNER)}.chatroom.")
    assert gateway.profiles == {profile: user_keys.profile(OWNER, ["anthropic"], ORDER)}
    assert request.headers[user_keys.CALLER_HEADER] == user_keys.user_id(OWNER)
    assert json.loads(request.content)["model"] == MODEL
    assert len(spend_in_memory.rows) == 1 and not user_keys.chat_models()


async def test_a_different_fallback_requires_consent_and_cannot_replace_a_live_profile(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _turn()
    old = gateway.seen[0].headers[user_keys.PROFILE_HEADER]
    changed = [ORDER[0], "claude:claude-opus-5-5"]
    monkeypatch.setattr(ai_models, "call_models", lambda job: changed)
    with pytest.raises(errors.NotNow, match="changed"):
        await _turn()
    assert len(gateway.seen) == 1 and list(gateway.profiles) == [old]
    await _turn(confirmed=", ".join(changed))
    new = gateway.seen[1].headers[user_keys.PROFILE_HEADER]
    assert new != old and gateway.profiles[new]["completions"]["fallbacks"] == changed
    assert gateway.profiles[old]["completions"]["fallbacks"] == ORDER


async def test_only_models_with_personal_keys_are_tried_in_the_approved_order(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    order = ["openai-responses:gpt-6-luna", *ORDER[::-1]]
    monkeypatch.setattr(ai_models, "call_models", lambda job: order)
    assert model.status(OWNER)["model"] == ", ".join(order)
    await _turn(confirmed=", ".join(order))
    [request] = gateway.seen
    assert json.loads(request.content)["model"] == "claude-haiku-5-5"
    assert gateway.profiles[request.headers[user_keys.PROFILE_HEADER]]["completions"]["fallbacks"] == ORDER[::-1]


async def test_the_largest_request_keeps_the_architects_voice_last_after_plain_language(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A note any seat may answer, five threads any seat may join and records that fill their room. A prompt or a skill
    that grows past the limit fails here, before it refuses a turn."""
    monkeypatch.setattr(overrides, "of", lambda who: {"voice": {"tone": "formal"}} if who == OWNER else {})
    matches = [{"eligible": list(voices.SEATS)}] * 5
    schema = tools.Invitation([], None, note="A retry printed two copies.", matches=matches).schema()
    # The records' room counts the two quotes around them.
    await model.ask(OWNER, "user", REPO, CONFIRMED, "x" * (tools.CONTEXT_BYTES - 2), schema)
    [request] = gateway.seen
    assert len(request.content) <= model.TURN.max_bytes == 16640
    system = json.loads(request.content)["system_prompt"]
    reader = prompts.render("chatroom-reader", tone="formal")
    parts = [
        "Never ask the developer anything",
        "The ADR agent writes the choice up as a decision, and the developer approves it",
        "direct: Answer the developer's question",
        "use the first name in `developer`",
        "note: Default to signal routine and tool quiet.",
        "Use durable_choice only",
        "auto: Default to repeat and quiet.",
        "Use changes_decision and chat_reply only",
        "Don't repeat a teammate's warning.",
        "Put record numbers only in sources.",
        rules.block(),
        f'name="plain-decision">\n{skills.shipped_text("plain-decision")}\n</skill>',
        f'name="speak-simply">\n{reader}\n\n{skills.shipped_text("speak-simply")}\n</skill>',
        *(
            f'<skill label="{voice}" name="{name}">\n{skills.shipped_text(name)}\n</skill>'
            for voice, name in voices.VOICES.items()
        ),
    ]
    assert sorted(parts, key=system.index) == parts and system.endswith("</one_of>")


@pytest.mark.parametrize("unlocked", ["a voice", "the plain-language skill"])
def test_a_chain_with_a_skill_that_is_not_locked_stops_the_service_at_startup(
    unlocked: str, gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    if unlocked == "a voice":
        monkeypatch.setitem(voices.VOICES, "Skeptic", "tidy-notes")
    else:
        monkeypatch.setattr(writing, "filed", lambda: {"plain_skill": "tidy-notes"})
    with pytest.raises(RuntimeError, match="tidy-notes must be locked"):
        service.create_app(service_keys={"test-key": "edge"})


async def test_naming_draws_from_the_same_budget_without_a_project(
    gateway: Gateway, spend_in_memory: spend.Memory
) -> None:
    offered = {"names": ["Quill", "Snip"], "voices": ["Historian", "Minimalist"]}
    gateway.body["data"] = offered
    data, call = await model.ask(OWNER, "user", "", CONFIRMED, *tools.naming(offered), goal_id="g-1", task_id="t-1")
    assert data == offered
    [tried] = spend_in_memory.tries
    assert tried.call == call and call.request_id == gateway.seen[0].headers[ai.REQUEST_ID]
    assert (tried.goal_id, tried.task_id) == ("g-1", "t-1")
    [request] = gateway.seen
    assert gateway.profiles[request.headers[user_keys.PROFILE_HEADER]]["completions"]["fallbacks"] == ORDER
    assert user_keys.PROJECT_HEADER not in request.headers
    # A name is no writing: the call holds no skill chain.
    named = rules.after(charter.after(prompts.render("chatroom-name")))
    assert json.loads(request.content)["system_prompt"] == str(named)
    assert model.status(OWNER)["month"]["remaining_usd"] == 4.996


@pytest.mark.parametrize(
    "settings",
    [
        {},
        {"chatroom": None},
        {"chatroom": []},
        {"chatroom": {"engine": "claude"}},
        {"chatroom": {"model": MODEL}},
        {"chatroom": {"engine": "gone", "model": "x"}},
        {"chatroom": {"engine": "claude", "model": MODEL}, "job_fallbacks": {"chatroom": ["gone:x"]}},
        {"chatroom": {"engine": "claude", "model": MODEL}, "job_fallbacks": {"chatroom": "not a list"}},
    ],
)
def test_a_bad_file_stops_startup_by_name(settings: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ai_models, "planner_file", lambda: settings)
    with pytest.raises(errors.SettingError, match="planner.json"):
        model.check_settings()


def test_an_old_file_model_neither_stops_startup_nor_overrides_saved_chat(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        ai_models,
        "planner_file",
        lambda: dict.fromkeys(user_keys.OWN_KEYS, {"engine": "claude", "model": "claude-sonnet-4-5"}),
    )
    model.check_settings()
    monkeypatch.setattr(ai_models, "call_models", lambda job: ORDER)
    assert model._models() == ORDER
    monkeypatch.setattr(ai_models, "call_models", lambda job: None)
    with pytest.raises(ai.NoModel, match="choose a model"):
        model._models()


def test_chat_keeps_well_formed_choices_before_the_first_catalog_and_when_unlisted(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ai_models, "call_models", lambda job: ["claude:older-choice"])
    assert model._models() == ["claude:older-choice"]
    monkeypatch.setattr(catalog, "current", lambda: None)
    assert model._models() == ["claude:older-choice"]


async def test_losing_the_file_setting_blocks_calls_but_keeps_the_balances(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ai_models, "planner_file", lambda: {})
    status = model.status(OWNER)
    assert status["invalid"]
    assert status["model"] == "" and "planner.json" in status["problem"]
    assert status["day"]["remaining_usd"] == 1 and status["month"]["remaining_usd"] == 5
    with pytest.raises(ai.NoModel):
        await _turn()
    assert not gateway.seen


@pytest.mark.parametrize("missing", ["GATEWAY_URL", "GATEWAY_API_KEY"])
async def test_missing_gateway_settings_leave_the_notebook_readable(
    missing: str, gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(missing)
    status = model.status(OWNER)
    assert status["invalid"]
    assert "sysadmin" in status["problem"] and status["model"] == CONFIRMED
    with pytest.raises(ai.NoModel):
        await _turn()
    assert not gateway.seen


async def test_only_an_absent_job_keeps_the_file_choice_and_a_changed_choice_needs_confirmation(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = {"write": ["openai-responses:gpt-6-luna"], "clean_up": []}
    monkeypatch.setattr(ai_models, "call_models", jobs.get)
    assert model.status(OWNER)["model"] == CONFIRMED
    jobs["chatroom"] = []
    assert model.status(OWNER)["problem"].startswith("Ask a sysadmin")
    with pytest.raises(ai.NoModel):
        await _turn()
    jobs["chatroom"] = ["claude:claude-opus-5-5"]
    with pytest.raises(errors.NotNow, match="changed"):
        await _turn()
    assert not gateway.seen
    assert await _turn(confirmed="claude-opus-5-5") == QUIET
    assert json.loads(gateway.seen[0].content)["model"] == "claude-opus-5-5"


@pytest.mark.parametrize("owner", ["", " ", "System", "planner"])
async def test_no_deployment_owner_can_speak(owner: str, gateway: Gateway) -> None:
    with pytest.raises(errors.NotNow):
        await _turn(owner)
    assert not gateway.seen


async def test_an_admin_cannot_read_another_balance_or_charge_another_key(gateway: Gateway) -> None:
    with work.Work.as_user(OTHER, "admin").run():
        with pytest.raises(errors.NotNow):
            model.status(OWNER)
        with pytest.raises(errors.NotNow):
            await _turn(OWNER)
    assert not gateway.seen


@pytest.mark.parametrize("missing", ["unset", "off", "admin", "other provider", "removed"])
async def test_even_an_admin_needs_the_selected_models_own_key(
    missing: str, gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    if missing == "unset":
        monkeypatch.delenv(user_keys.SETTING)
    elif missing == "off":
        monkeypatch.setenv(user_keys.SETTING, "off")
    else:
        if missing == "removed":
            assert model.status(OWNER)["problem"] is None  # standing is now cached
        held = {"openai": {}} if missing == "other provider" else {}
        monkeypatch.setattr(user_keys_api, "held", lambda owner: held)
        monkeypatch.setattr(user_keys_api, "_is_admin", lambda owner: True)
    status = model.status(OWNER)
    assert status["invalid"]
    assert status["model"] == CONFIRMED and status["day"]["remaining_usd"] == 1
    assert ("personal model keys" if missing in ("unset", "off") else "Anthropic") in status["problem"]
    with pytest.raises(user_keys.NoKeys):
        await _turn()
    assert not gateway.seen


async def test_the_transport_refuses_a_lost_profile_even_after_the_key_check(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(user_keys, "_resolve", lambda owner: None)
    with pytest.raises(user_keys.NoKeys):
        await _turn()
    assert not gateway.seen


async def test_the_day_resets_before_the_month_and_neither_balance_is_shared(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 26, 21, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return now.astimezone(tz)

    monkeypatch.setattr(spend, "datetime", Clock)
    monkeypatch.setattr(model, "datetime", Clock)
    ana = work.Work.as_user(OWNER)
    spend.record(ana, "report", "10")
    for _ in range(5):
        spend.record(ana, "chatroom", "0.90", "old:model")
        spend.record(ana, "writing.chatroom", "0.10")
        with pytest.raises(spend.OverLimit) as blocked:
            await _turn()
        assert blocked.value.limit == model.DAY
        now += timedelta(days=1)
    status = model.status(OWNER)
    assert status["month"] == {"limit_usd": 5, "remaining_usd": 0, "resets_at": "2027-01-01T00:00:00+00:00"}
    assert status["day"]["remaining_usd"] == 1
    with pytest.raises(spend.OverLimit) as blocked:
        await _turn()
    assert blocked.value.limit == model.MONTH
    assert model.status(OTHER)["month"]["remaining_usd"] == 5
    assert not gateway.seen
    await _turn(OTHER)
    now += timedelta(days=1)
    assert model.status(OWNER)["day"] == {"limit_usd": 1, "remaining_usd": 1, "resets_at": "2027-01-02T00:00:00+00:00"}
    assert model.status(OWNER)["month"]["remaining_usd"] == 5
    await _turn()


def test_a_failed_settings_read_does_not_mean_the_model_was_removed(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unread() -> dict:
        raise TimeoutError("private words")

    monkeypatch.setattr(ai_models, "planner_file", unread)
    status = model.status(OWNER)
    assert not status["invalid"] and status["model"] == ""
    assert "settings" in status["problem"] and "private words" not in status["problem"]


async def test_an_unreadable_ledger_blocks_paid_turns_but_not_the_notebook(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unread(*args: object, **kwargs: object) -> Decimal:
        raise RuntimeError("private words")

    monkeypatch.setattr(spend, "spent", unread)
    status = model.status(OWNER)
    assert not status["invalid"]
    assert status["day"]["remaining_usd"] == status["month"]["remaining_usd"] == 0
    assert "budget" in status["problem"] and "private words" not in status["problem"]
    with pytest.raises(errors.Fault):
        await _turn()
    assert not gateway.seen


async def test_the_deployment_cap_still_counts_other_payers(gateway: Gateway, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(spend.DAY_SETTING, "1")
    spend.record(work.Work.as_user(OTHER), "report", "1")
    with pytest.raises(spend.OverLimit, match="Muxxy's own model calls"):
        await _turn()
    assert not gateway.seen


async def test_an_overlong_input_never_reaches_the_gateway(gateway: Gateway) -> None:
    with pytest.raises(ai.AiError, match="too long"):
        await model.ask(OWNER, "user", REPO, CONFIRMED, "x" * model.TURN.max_bytes, {})
    assert not gateway.seen


async def test_a_gateway_refusal_cannot_echo_the_input_or_buy_a_second_turn(gateway: Gateway) -> None:
    gateway.code, gateway.body = 502, {"detail": "private words"}
    with pytest.raises(ai.AiError) as failed:
        await _turn()
    assert len(gateway.seen) == 1 and "private words" not in str(failed.value)


@pytest.mark.parametrize(("finish", "kept"), [("length", "length"), ("private words", "")])
async def test_a_cut_off_answer_says_why_the_model_stopped_and_none_of_the_gateways_words(
    gateway: Gateway, finish: str, kept: str
) -> None:
    gateway.body = {"finish_reason": finish, "data": None, "usd_cost": "0.004"}
    with pytest.raises(ai.AiError) as failed:
        await _turn()
    assert failed.value.finish == kept and "private words" not in str(failed.value)
    assert len(gateway.seen) == 1


async def test_an_invalid_answer_still_costs_one_turn(gateway: Gateway) -> None:
    gateway.body["data"] = {"tool": "decide"}
    answer = await _turn()
    with pytest.raises(tools.Rejected) as rejected:
        tools.Invitation([{"seat": 1}], 1).read(answer)
    assert rejected.value.reason == "text"
    assert len(gateway.seen) == 1 and model.status(OWNER)["day"]["remaining_usd"] == 0.996


@pytest.mark.parametrize("enabled", [False, True])
async def test_a_post_is_redacted_and_its_style_is_neither_checked_nor_rewritten(
    monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    paid = AsyncMock(side_effect=AssertionError("the skill chain wrote it, so no pass runs on it again"))
    monkeypatch.setattr(ai, "ask", paid)
    monkeypatch.setattr(credentials, "enabled", lambda: False)
    monkeypatch.setattr(writing, "enabled", lambda: enabled)
    checked = await model.prepare("The log shows ghp_" + "a1B2" * 9 + ".")
    outbound.require(checked, "reply", outbound.OWN)
    assert checked == "The log shows [redacted]."
    assert checked.context.source == outbound.GENERATED and checked.context.audience == outbound.ENGINEER
    assert await model.prepare("Moreover, leverage robust tooling.") == "Moreover, leverage robust tooling."
    paid.assert_not_awaited()


async def test_a_failed_redaction_withholds_the_words_even_from_errors(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(text: str) -> None:
        raise RuntimeError(text)

    monkeypatch.setattr(credentials, "redact", broken)
    with pytest.raises(outbound.Blocked) as failed:
        await model.prepare("private words")
    assert not failed.value.text
    assert "private words" not in str(failed.value) + caplog.text
