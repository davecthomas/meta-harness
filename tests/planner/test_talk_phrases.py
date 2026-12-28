# Created by Muxxy in run t-08cf4d8105b7:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""`mh talk phrases`: phrases that match another entry, and the entry each key case finds. A fake embedding stands
in, so no model is called."""

import asyncio
from decimal import Decimal

import pytest
from click.testing import CliRunner

from meta_harness import ai, cli, spend
from meta_harness.planner import talk_catalog, talk_phrases
from meta_harness.planner.similar_goals import cosine

WORDS = ["pause", "cost", "goal", "retry"]
PAUSE = {"id": "POST /pause", "phrases": ["pause {goal}", "pause the goal"]}
SPEND = {"id": "GET /spend", "phrases": ["cost of {goal}", "pause the cost"]}
RETRY = {"id": "POST /retry", "phrases": ["retry {task}"]}
ENTRIES = [PAUSE, SPEND, RETRY]
CASES = ("Pause the export goal", "What is the cost?")


def _vector(text: str) -> list[float]:
    return [float(word in text.lower()) for word in WORDS] + [0.1]


async def _embed(texts: list[str]) -> list[list[float]]:
    return [_vector(text) for text in texts]


def test_a_phrase_closer_to_another_entry_is_listed_with_both():
    report = asyncio.run(talk_phrases.check(ENTRIES, _embed, CASES))
    [one] = [each for each in report.crowded if each.phrase == "pause the cost"]
    assert (one.entry, one.other) == ("GET /spend", "POST /pause")
    assert one.score == pytest.approx(cosine(_vector("pause the cost"), _vector("pause the goal")))
    assert all(each.phrase != "pause {goal}" for each in report.crowded)


def test_each_key_case_reports_the_entry_closest_to_it():
    report = asyncio.run(talk_phrases.check(ENTRIES, _embed, CASES))
    assert [(each.sentence, each.entry) for each in report.found] == [
        ("Pause the export goal", "POST /pause"),
        ("What is the cost?", "GET /spend"),
    ]
    assert report.found[0].score == pytest.approx(cosine(_vector(CASES[0]), _vector("pause the goal")))


def test_the_key_cases_hold_the_spec_sentences():
    assert {
        "Pause the export goal",
        "What has the export goal cost so far?",
        "Cancel the most recent goal",
        "Retry the export button task",
        "Merge the export button task",
        "Turn on the kill switch",
    } <= set(talk_phrases.KEY_CASES)


@pytest.fixture
def command(monkeypatch: pytest.MonkeyPatch):
    ledger = spend.Memory()
    monkeypatch.setattr(spend, "ledger", ledger)

    async def embed(work, job, model, texts, **_):
        spend.record(work, job, "0.0125", model)
        return [_vector(text) for text in texts]

    monkeypatch.setattr(ai, "embed", embed)
    monkeypatch.setattr(talk_catalog, "model", lambda: "fake:m")
    monkeypatch.setattr(talk_catalog, "settings", lambda: talk_catalog.Settings(cutoff=0.55, most=2))
    monkeypatch.setattr(cli, "_talk_sources", lambda: {"planner": lambda: {"hash": "h", "entries": ENTRIES}})
    return ledger


def test_the_command_prints_both_lists_the_cutoff_and_the_cost(command):
    result = CliRunner().invoke(cli.main, ["talk", "phrases"])
    assert result.exit_code == 0, result.output
    assert "pause the cost" in result.output
    assert "POST /pause" in result.output
    assert "What needs me?" in result.output
    assert "0.55" in result.output
    assert "$0.0125" in result.output
    assert sum(usd for *_, usd in command.rows) == Decimal("0.0125")


def test_with_no_model_the_command_stops_and_names_the_job(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(talk_catalog, "model", lambda: "")
    result = CliRunner().invoke(cli.main, ["talk", "phrases"])
    assert result.exit_code != 0
    assert "talk_find" in result.output
