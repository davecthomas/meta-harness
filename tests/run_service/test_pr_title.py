"""A pull request's title from a task's text, for a task with no title and no ticket: its first sentence."""

from meta_harness.run_service import activities


def test_the_title_is_the_first_sentence_whole_past_an_abbreviation() -> None:
    assert activities._title_from("Use e.g. a cache for the parser. Then more.") == "Use e.g. a cache for the parser"


def test_the_title_ends_at_the_first_line() -> None:
    assert activities._title_from("Fix the parser\nIt breaks on a blank line.") == "Fix the parser"


def test_a_list_item_s_number_ends_no_title() -> None:
    assert activities._title_from("1. Fix the parser. Then more.") == "1. Fix the parser"


def test_a_long_first_sentence_is_cut_at_a_word_under_the_limit() -> None:
    title = activities._title_from("Make the parser read every kind of blank line, e.g. a tab, " * 3 + "and stop.")
    assert len(title) <= 75 and title.endswith("...") and not title[:-3].endswith(" ")
