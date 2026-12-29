"""A goal's description goes through the writing pass as an engineer's text, wherever a model writes or rewrites one.

The form shows a description, and then the planner and the coding agents work from it. As an operator's text it came
back in the console's own voice, with other words for what the person had named, and without each sentence that named
code (run_service/writing.py `_last_step`).
"""

import httpx
import pytest

from meta_harness import outbound
from meta_harness.planner import drafting, enrich, spec_draft
from meta_harness.planner.tracker import Issue
from meta_harness.run_service import writing

# A description an operator's page would lose: its one sentence names code.
STATEMENT = "Rename the function load_orders to read_orders in the orders module."


def _gateway(monkeypatch: pytest.MonkeyPatch, data: dict) -> httpx.MockTransport:
    """A HTTP Gateway whose model answers with `data`."""
    monkeypatch.setenv("GATEWAY_URL", "http://gateway")
    monkeypatch.setenv("GATEWAY_API_KEY", "gw-key")
    answer = {"data": data, "finish_reason": "complete", "usd_cost": "0"}
    return httpx.MockTransport(lambda request: httpx.Response(200, json=answer))


async def _improved(monkeypatch: pytest.MonkeyPatch) -> str:
    transport = _gateway(monkeypatch, {"statement": STATEMENT, "added": [], "questions": ["Which module?"]})
    return (await enrich.propose(enrich.Known(statement="Rename load_orders."), transport)).statement


async def _from_a_document(monkeypatch: pytest.MonkeyPatch) -> str:
    transport = _gateway(monkeypatch, {"title": "Rename load_orders", "statement": STATEMENT})
    return (await spec_draft.draft("orders.md", "Rename load_orders to read_orders.", transport)).statement


async def _from_issues(monkeypatch: pytest.MonkeyPatch) -> str:
    drafted = {"title": "Rename load_orders", "statement": STATEMENT, "theme": "The orders module.", "modality": "fix"}
    issue = Issue(
        ref="github:o/a#1", repo="o/a", number=1, title="Rename it", body="Body.", labels=["orders"], state="open"
    )
    return (await drafting.draft_goal("orders", [issue], transport=_gateway(monkeypatch, drafted))).statement


WRITERS = {
    "Improve with AI": _improved,
    "a draft from a document": _from_a_document,
    "a draft from issues": _from_issues,
}


@pytest.mark.parametrize("writer", WRITERS)
async def test_a_goals_description_is_cleaned_as_an_engineers_text(writer: str, monkeypatch: pytest.MonkeyPatch):
    readers: dict[str, str] = {}

    async def check_all(texts, transport=None, **how):
        readers.update({text: how["reader"] for text in texts})
        return [writing.Outcome(text=text) for text in texts]

    monkeypatch.setattr(writing, "check_all", check_all)

    made = await WRITERS[writer](monkeypatch)

    assert made == STATEMENT
    assert readers[STATEMENT] == writing.ENGINEER, "the planner and the coding agents work from a description"


async def test_a_question_improve_with_ai_asks_is_still_an_operators_text(monkeypatch: pytest.MonkeyPatch):
    readers: dict[str, str] = {}

    async def check_all(texts, transport=None, **how):
        readers.update({text: how["reader"] for text in texts})
        return [writing.Outcome(text=text) for text in texts]

    monkeypatch.setattr(writing, "check_all", check_all)

    await _improved(monkeypatch)

    assert readers["Which module?"] == writing.OPERATOR


def test_a_page_that_shows_an_engineers_text_keeps_every_sentence_of_it():
    shown = outbound.for_console(outbound.BODY, reader=drafting.STATEMENT_READER)
    outcome = writing.Outcome(text=STATEMENT)

    assert shown.audience == outbound.ENGINEER
    assert writing._last_step(outcome, STATEMENT, shown.audience).text == STATEMENT
    assert writing._last_step(outcome, STATEMENT, outbound.for_console(outbound.BODY).audience).text != STATEMENT
