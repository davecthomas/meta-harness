"""Whether what a person said is a clear yes to Muxxy's question: anything else leaves the command not run."""

import pytest

from meta_harness.planner.talk_yes import Answer, answer


@pytest.mark.parametrize(
    "said",
    [
        "Yes",
        "Yes.",
        "yeah, merge it",
        "Sure!",
        "Okay",
        "Go ahead.",
        "Yes please do it",
        "That\u2019s right.",
        "OK, do it",
    ],
)
def test_a_clear_yes(said):
    assert answer(said) is Answer.YES


@pytest.mark.parametrize(
    "said", ["No", "No.", "nope", "Don\u2019t do it", "No, wait, yes", "I'm not sure", "Stop", "never", "Yes... no."]
)
def test_any_word_of_a_no_makes_it_a_no(said):
    assert answer(said) is Answer.NO


@pytest.mark.parametrize(
    "said",
    [
        "",
        " ",
        "Hmm.",
        "Yes?",
        "Okay, what else needs me?",
        "Yes, but make it forty.",
        "Wait.",
        "Okay, forget it.",
        "Sure, later.",
        "Okay so what does that do",
        "Merge it.",
        "Yesterday",
        "Do items",
    ],
)
def test_what_is_neither_is_no_clear_answer(said):
    assert answer(said) is Answer.UNCLEAR
