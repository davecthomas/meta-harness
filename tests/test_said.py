"""What Muxxy says to a person (said.py): plain words at the owner's voice, and nothing written for the log."""

import json
from pathlib import Path

import pytest

from meta_harness import said

# The console builds from its own folder alone, so the shared cases live there (console/src/said_cases.json).
CASES = json.loads((Path(__file__).parent.parent / "console" / "src" / "said_cases.json").read_text())


@pytest.mark.parametrize("case", CASES, ids=[c["raw"][:40] or "empty" for c in CASES])
def test_a_log_reason_becomes_plain_words_at_the_voice_asked_for(case: dict) -> None:
    """The console's copy (console/src/said.ts) is held to the same cases, so the two say the same words."""
    result = said.say(case["raw"], case["voice"])
    assert result.text == case["text"]
    assert result.raw == case["raw"]
    assert said.leaks(result.text) == []


RAW = [
    'GitHub PUT /repos/o/r/pulls/9/merge answered 405: {"message":"nope"} (mergeable_state blocked)',
    "run 3 on harness:pi/claude:claude-sonnet-5-5 ended for good at 0123456789ab",
    'RuntimeError: Task API 500: {"detail": "boom"}',
    "its checks passed at eaa81f1b623e; merged as 0123456789abcdef",
    "the supervisor read mergeable_state unknown from GET /repos/o/r/pulls/1",
]


@pytest.mark.parametrize("raw", RAW)
@pytest.mark.parametrize("detail", ["low", "medium", "high"])
@pytest.mark.parametrize("tone", ["casual", "balanced", "formal"])
def test_no_voice_shows_a_person_what_was_written_for_the_log(raw: str, detail: str, tone: str) -> None:
    """A commit hash, a model's id, an API path, JSON, a field name and an exception's name stay under Details."""
    result = said.say(raw, {"tone": tone, "detail": detail})
    assert said.leaks(result.text) == [], result.text
    assert result.raw == raw


def test_low_detail_is_shorter_than_high() -> None:
    raw = "; ".join(f"step {n} finished and the next one began" for n in range(1, 6))
    low = said.say(raw, {"detail": "low"}).text
    high = said.say(raw, {"detail": "high"}).text
    assert len(low.split()) < len(high.split())
    assert len(low.split()) <= said.WORDS["low"]


def test_every_outside_sentence_is_said_as_written_by_both_writers() -> None:
    """outside.says writes for a person already; said.ts keeps the same shape (console/src/said_cases.json)."""
    from meta_harness import outside

    for system in outside.SYSTEMS:
        sentence = outside.says(system)
        assert said.say(sentence, {"tone": "casual", "detail": "low"}).text == sentence
        assert said.leaks(sentence) == []
