"""said.sentences splits text as the console's `sentences` does (console/src/said.ts): both meet the cases in
tests/sentences_cases.json, so a page and the services count the same sentences."""

import json
from pathlib import Path

import pytest

from meta_harness import said

CASES = json.loads((Path(__file__).parent / "sentences_cases.json").read_text())


@pytest.mark.parametrize("case", CASES, ids=[c["text"][:40] or "empty" for c in CASES])
def test_sentences_meets_the_cases_the_console_meets(case: dict) -> None:
    assert said.sentences(case["text"]) == case["sentences"]
