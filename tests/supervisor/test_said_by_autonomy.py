# Created by the meta-harness in run t-b6972bb4aaac:run-1 on harness:pi-careful/claude:claude-opus-5-5.

"""What a task's served sentence says at each level of autonomy (said.served). At Assertive and YOLO the goal's owner
asked not to be asked: the sentence is one sentence, what Muxxy does or what is the person's, and the cause goes
under Details with the reason as written. At Chill and Standard it is what it was before autonomy. The voice's
detail still sets how many words the sentence runs to. said.py decides no button: supervisor/moves.py and
planner/actions.py do."""

import ast
import json
from pathlib import Path

import pytest

from meta_harness import said

ROOT = Path(__file__).resolve().parents[2]
CASES = [case for case in json.loads((ROOT / "tests/said_cases.json").read_text()) if case.get("kind")]
TONE_DETAILS = [
    {"tone": tone, "detail": detail} for tone in said.voice_settings.TONES for detail in said.voice_settings.DETAILS
]
NAMED = ({"number": 903, "checks": ["lint", "test"], "round": 2, "key": "VL-7", "files": ["ci.yml"]}, {})


def _key(voice: dict) -> str:
    return f"{voice['tone']}.{voice['detail']}"


def test_the_shared_cases_hold_kinds():
    assert CASES, "tests/said_cases.json holds no case with a kind"


@pytest.mark.parametrize("case", CASES, ids=[c["kind"] for c in CASES])
def test_each_kind_in_the_cases_is_one_sentence_at_yolo_and_todays_at_standard(case: dict):
    raw, kind, facts, voice = case["raw"], case["kind"], case["facts"], case["voice"]
    yolo = said.served(raw, kind, facts, "yolo")
    standard = said.served(raw, kind, facts, "standard")
    assert yolo["wordings"][_key(voice)] == case["served"]["yolo"]
    assert len(said.sentences(yolo["wordings"][_key(voice)])) == 1
    assert standard["wordings"][_key(voice)] == case["served"]["standard"]
    # Today's: what served sent before it took the goal's autonomy.
    assert standard == said.served(raw, kind, facts)
    assert standard["wordings"][_key(voice)] == said.say(raw, voice, kind, facts).text


@pytest.mark.parametrize("kind", sorted(said.KINDS))
def test_every_kind_is_one_sentence_at_assertive_and_yolo_at_every_voice(kind: str):
    for autonomy in said.BRIEF_AT:
        for facts in NAMED:
            served = said.served("raw words for the log", kind, facts, autonomy)
            assert len(said.sentences(served["text"])) == 1, (kind, served["text"])
            for key, text in served["wordings"].items():
                assert len(said.sentences(text)) == 1, (kind, key, text)
                assert said.breaks(text) == [], (kind, key, text)
            # The cause, and the reason as written, are under Details.
            assert served["details"]["wordings"] == said.served("raw words for the log", kind, facts)["wordings"]
            assert served["raw"] == "raw words for the log"
            assert served["autonomy"] == autonomy


@pytest.mark.parametrize("autonomy", ["ask", "standard", None])
def test_chill_and_standard_send_what_was_sent_before(autonomy):
    for kind in said.KINDS:
        assert said.served("raw", kind, NAMED[0], autonomy) == said.served("raw", kind, NAMED[0])
    old = "run 2 on harness:pi/claude:claude-sonnet-5-5 ended for good at 0123456789ab"
    assert said.served(old, autonomy=autonomy) == said.served(old)


def test_the_one_sentence_says_what_muxxy_does_or_what_is_the_persons():
    assert said.served("", "retry_due", {}, "yolo")["text"] == "Muxxy retries it now."
    assert (
        said.served("", "needs_model_key", {}, "full")["text"]
        == "Add a model key in Settings, under Model keys, then retry the task."
    )
    assert said.served("", "merged", {"number": 9}, "yolo")["text"] == "Pull request #9 merged."


def test_a_record_with_no_kind_keeps_its_first_sentence_at_yolo():
    from meta_harness import outside

    sentence = outside.says("github_actions")
    served = said.served(sentence, autonomy="yolo")
    assert served["text"] == sentence.split(". ")[0] + "."
    assert served["details"]["text"] == sentence
    assert said.served("", autonomy="yolo")["text"] == ""


def test_the_voices_detail_sets_the_word_count_inside_the_sentence():
    raw = "the run went on " + " ".join(f"step{n}" for n in range(1, 80))
    served = said.served(raw, autonomy="yolo")
    for tone in said.voice_settings.TONES:
        for detail in said.voice_settings.DETAILS:
            text = served["wordings"][f"{tone}.{detail}"]
            assert len(text.split()) <= said.WORDS[detail], (detail, text)
            assert len(said.sentences(text)) == 1
    assert len(served["wordings"]["casual.low"].split()) < len(served["wordings"]["casual.high"].split())


def test_every_kind_said_alone_by_what_happened_is_a_kind():
    assert said.SAYS_WHAT <= set(said.KINDS)


def test_said_decides_no_button():
    """No import of what decides buttons, and nothing in what it serves is a move or a button."""
    from meta_harness.supervisor import moves

    tree = ast.parse((ROOT / "src/meta_harness/said.py").read_text())
    imported = {
        alias.name for node in ast.walk(tree) if isinstance(node, ast.Import | ast.ImportFrom) for alias in node.names
    } | {node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert not imported & {"moves", "actions", "meta_harness.supervisor.moves", "meta_harness.planner.actions"}
    for autonomy in ("ask", "standard", "full", "yolo"):
        for kind in said.KINDS:
            served = said.served("raw", kind, {}, autonomy)
            assert not set(served) & {"moves", "recommended", "buttons", "actions", *moves.MOVES}, (kind, served)
