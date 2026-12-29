"""The ADR agent's one call: what it is given, whose keys and limits it uses, and what its answer may say
(chatroom/adr.py)."""

import json
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest

from meta_harness import ai, charter, errors, overrides, prompts, skill_chain, spend, user_keys, work
from meta_harness.chatroom import adr, model, tools
from meta_harness.config import ai_models
from meta_harness.outbound import rules
from meta_harness.planner import decisions
from test_model import ORDER, OWNER, REPO, Gateway, gateway as gateway

CONFIRMED = "claude-opus-5-5"
FILE = "# Tickets\n\n## Printing\n\n- Print a ticket once. Retry a failed print twice.\n- Name each printer.\n"
ANSWER: dict[str, Any] = {
    "points": ["The receipt was lost in one test only."],
    "against_decisions": [],
    "against_lines": [],
    "view": "ready",
    "question": None,
    "said_by_decision": None,
    "said_by_line": None,
    "title": "A clerk confirms each reprint",
    "stands": "A lost receipt never prints a second ticket by itself.",
    "why": "A retry printed two tickets for one order.",
    "rule": "Ask the clerk before a ticket is printed again.",
    "heading": 2,
}


def _post(number: int, seat: int | None = None, **fields: object) -> dict[str, Any]:
    empty = dict.fromkeys(("why", "alternative", "evidence", "verdict"), "")
    return {"id": f"post-{number}", "seat": seat, "kind": "message", "text": f"Point {number}.", **empty, **fields}


def _decided(number: int, **fields: object) -> dict[str, Any]:
    words = {"title": f"Decision {number}", "stands": "It stands.", "rule": "Do it."}
    return {"id": f"d-{number}", "decided_at": "2026-12-01T10:00:00+00:00", **words, **fields}


def _records(**fields: Any) -> adr.Records:
    given: dict[str, Any] = {
        "repo": REPO,
        "thread": [_post(1), _post(2, seat=2)],
        "post": "post-2",
        "speakers": {2: "Flint"},
        "standing": decisions.Standing("AGENTS.md", FILE, [_decided(1), _decided(2)]),
    }
    return adr.Records(**{**given, **fields})


def _told(records: adr.Records) -> dict[str, Any]:
    return json.loads(records.request().text.strip().splitlines()[-1])


async def _write(records: adr.Records | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    return await adr.write(OWNER, "user", CONFIRMED, records or _records())


async def test_an_ask_is_one_call_on_the_owners_keys_with_its_skills_in_order(
    gateway: Gateway, spend_in_memory: spend.Memory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(overrides, "of", lambda who: {"voice": {"tone": "formal"}} if who == OWNER else {})
    gateway.body["data"] = ANSWER
    draft, made_by = await _write()
    assert (draft["title"], draft["rule"], draft["heading"]) == (ANSWER["title"], ANSWER["rule"], "Printing")
    [request] = gateway.seen
    assert made_by["request_id"] == request.headers[ai.REQUEST_ID]
    assert request.headers[user_keys.CALLER_HEADER] == user_keys.user_id(OWNER)
    assert request.headers[user_keys.PROJECT_HEADER] == REPO
    body = json.loads(request.content)
    assert (body["model"], body["max_response_tokens"], body["thinking"]) == (CONFIRMED, 8192, "medium")
    told = rules.after(charter.after(prompts.render("adr-decision")))
    with work.Work.as_user(OWNER).run():
        chain = adr.chain()
    assert skill_chain.names(chain) == ["adr-review", "agents-md-rule", "plain-decision", "speak-simply"]
    assert body["system_prompt"] == str(skill_chain.after(told, chain)) and "Tone: formal" in body["system_prompt"]
    [row] = spend_in_memory.rows
    assert row[1:4] == ("decision", OWNER, f"claude:{CONFIRMED}"), "the Costs page shows it apart"
    assert model.status(OWNER)["day"]["remaining_usd"] == 0.996, "Agent Chat's limits count it"


@pytest.mark.parametrize("limit", [model.DAY, model.MONTH], ids=lambda limit: limit.name)
async def test_either_agent_chat_limit_stops_an_ask_before_it_is_sent(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch, limit: spend.Limit
) -> None:
    assert model.over(OWNER) is None
    monkeypatch.setitem(spend._limits, limit.name, replace(limit, most=lambda: Decimal(0)))
    with pytest.raises(spend.OverLimit) as blocked:
        await _write()
    assert str(blocked.value) == model.over(OWNER) and limit.window_says in str(blocked.value)
    assert not gateway.seen


async def test_a_changed_model_list_stops_an_ask_and_leaves_the_architects_consent_alone(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ai_models, "call_models", {"decision": ORDER}.get)
    with pytest.raises(errors.NotNow, match="The ADR agent's model list changed"):
        await _write()
    assert model.status(OWNER)["problem"] is None and not gateway.seen


async def test_the_largest_ask_fits_and_counts_what_it_leaves_out(gateway: Gateway) -> None:
    """A long thread, a rules file past its share and more decisions than fit, each with characters that take the most
    bytes. A prompt or a skill that grows past the limit fails here, before it refuses an ask."""
    wide = '"\\é' * 200
    thread = [_post(n, seat=2, text=wide, why=wide[:300], alternative=wide[:300]) for n in range(1, 60)]
    file = "\n".join(f'- Keep "{n}" as it is. {wide[:200]}.' for n in range(400))
    current = [_decided(n, title=wide[:80], stands=wide, rule=wide[:300]) for n in range(1, 60)]
    records = _records(
        thread=thread, post="post-30", standing=decisions.Standing("AGENTS.md", file, current), changes="d-59"
    )
    records.note, records.before = wide, {**ANSWER, "points": [wide[:300]] * 3, "stands": wide}
    gateway.body["data"] = {**ANSWER, "heading": None}
    await _write(records)
    [request] = gateway.seen
    assert len(request.content) <= model.WRITE.max_bytes
    told = _told(records)
    numbers = [post["number"] for post in told["thread"]]
    assert {1, 30, 59} <= set(numbers) and numbers == sorted(numbers), "the first, the picked and the newest"
    assert told["decisions"][str(told["changes"])]["title"] == current[58]["title"], "the one it replaces always fits"
    assert told["left_out"] == {
        "posts": 59 - len(numbers),
        "lines": 800 - len(told["file"]["lines"]),
        "decisions": 59 - len(told["decisions"]),
    }
    assert all(told["left_out"].values())


def test_it_is_told_who_said_what_and_no_id() -> None:
    records = _records(note="Keep it to paper tickets.", changes="d-2", before={**ANSWER, "id": "draft"})
    told = _told(records)
    assert [(post["who"], post["text"]) for post in told["thread"]] == [
        ("the owner", "Point 1."),
        ("Flint", "Point 2."),
    ]
    assert (told["post"], told["note"], told["changes"]) == (2, "Keep it to paper tickets.", 1)
    assert [one["title"] for one in told["decisions"].values()] == ["Decision 2", "Decision 1"]
    assert list(told["file"]["lines"].values()) == [
        "# Tickets",
        "## Printing",
        "Print a ticket once.",
        "Retry a failed print twice.",
        "Name each printer.",
    ]
    assert told["before"]["title"] == ANSWER["title"] and "id" not in told["before"]
    assert not [text for text in ("post-1", "d-1", "d-2") if text in records.request().text]


def test_a_repo_whose_file_no_run_has_read_is_told_as_no_lines() -> None:
    records = _records(standing=decisions.Standing("AGENTS.md", None, []))
    assert _told(records)["file"] == {"name": "AGENTS.md", "lines": {}}
    assert records.read({**ANSWER, "heading": None})["unread"] is True
    assert _records().read(ANSWER)["unread"] is False


def test_each_number_of_an_answer_becomes_what_it_stands_for() -> None:
    draft = _records(changes="d-2").read(
        {**ANSWER, "view": "settle", "question": "Who confirms?", "against_decisions": [1, 2, 2], "against_lines": [4]}
    )
    assert draft["question"] == "Who confirms?"
    assert [(one["id"], one["replaced"]) for one in draft["decisions"]] == [("d-2", True), ("d-1", False)]
    assert draft["lines"] == [{"number": 4, "text": "Retry a failed print twice."}]
    said = _records().read({**ANSWER, "view": "decided", "said_by_line": 5, "question": "Left over?"})
    assert said["said_by"] == {"line": "Name each printer."} and said["question"] is None
    said = _records().read({**ANSWER, "view": "decided", "said_by_decision": 2})
    assert said["said_by"]["decision"]["id"] == "d-2"
    assert _records().read({**ANSWER, "said_by_line": 5})["said_by"] is None, "only a decided view names one"
    assert _records().read({**ANSWER, "heading": 3})["heading"] == "", "a line that is no heading names none"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"against_lines": [9]}, "sources"),
        ({"against_decisions": [3]}, "sources"),
        ({"heading": 9}, "sources"),
        ({"view": "decided"}, "sources"),
        ({"view": "decided", "said_by_decision": 9}, "sources"),
        ({"view": "settle"}, "question"),
        ({"view": "maybe"}, "fields"),
        ({"rule": None}, "fields"),
        ({"approve": True}, "fields"),
    ],
)
def test_an_answer_that_names_what_it_was_not_given_is_refused(change: dict, reason: str) -> None:
    with pytest.raises(tools.Rejected) as rejected:
        _records().read({**ANSWER, **change})
    assert rejected.value.reason == reason


def test_an_ask_muxxy_made_cannot_leave_the_owner_a_question() -> None:
    settle = {**ANSWER, "view": "settle", "question": "Who confirms?"}
    with pytest.raises(tools.Rejected) as rejected:
        _records().read(settle, settles=False)
    assert rejected.value.reason == "fields"
    assert _records().read({**ANSWER, "question": "Who confirms?"}, settles=False)["question"] is None


async def test_each_text_is_redacted_and_kept_within_its_limit(gateway: Gateway) -> None:
    gateway.body["data"] = {
        **ANSWER,
        "why": "The log shows ghp_" + "a1B2" * 9 + ".",
        "rule": "Ask first.\n\nThen print.",
    }
    draft, _ = await _write()
    assert draft["why"] == "The log shows [redacted]." and draft["rule"] == "Ask first. Then print."
    gateway.body["data"] = {**ANSWER, "rule": "Ask the clerk. " * 30}
    with pytest.raises(tools.Rejected) as rejected:
        await _write()
    assert rejected.value.reason == "length"
