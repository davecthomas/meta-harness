# Created by Muxxy in run t-2cbb55befe00:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Finding one of a goal's issues from free words (planner/issue_words.py)."""

import asyncio

import pytest

from meta_harness import errors
from meta_harness.planner import issue_words

LINKS = [
    {"ref": "github:acme/web-app#12", "repo": "acme/web-app", "title": "Export button does nothing"},
    {"ref": "github:acme/api#12", "repo": "acme/api", "title": "Rate limit the export route"},
    {"ref": "jira:VL-1531", "repo": "", "title": "Add a dark theme"},
    {"ref": "github:acme/web-app#40", "repo": "acme/web-app", "title": "Export button is too small"},
]


@pytest.mark.parametrize(
    ("words", "ref"),
    [
        ("issue 12 in the web app", "github:acme/web-app#12"),
        ("number 12 in the api", "github:acme/api#12"),
        ("VL-1531", "jira:VL-1531"),
        ("vl 1531", "jira:VL-1531"),
        ("issue 40", "github:acme/web-app#40"),
        ("the dark theme issue", "jira:VL-1531"),
        ("the export button issue does nothing", "github:acme/web-app#12"),
        ("rate limit", "github:acme/api#12"),
    ],
)
def test_words_find_an_issue_by_its_ref_or_its_title(words: str, ref: str) -> None:
    assert issue_words.pick(words, LINKS)["ref"] == ref


@pytest.mark.parametrize("words", ["issue 12", "the export button issue", "export"])
def test_words_that_fit_several_issues_are_refused_with_those_that_fit(words: str) -> None:
    with pytest.raises(errors.YoursToFix) as refused:
        issue_words.pick(words, LINKS)
    assert "More than one" in str(refused.value)
    assert "#12" in str(refused.value) or "#40" in str(refused.value)


def test_words_that_fit_no_issue_are_refused_with_the_goals_issues() -> None:
    with pytest.raises(errors.YoursToFix) as refused:
        issue_words.pick("the billing page", LINKS)
    assert "No issue" in str(refused.value) and "VL-1531 Add a dark theme" in str(refused.value)


def test_a_ref_given_beside_words_is_used_as_it_is() -> None:
    assert asyncio.run(issue_words.ref_of("g-1", "github:a/b#1", "something else")) == "github:a/b#1"


@pytest.mark.parametrize("words", [None, "", "  "])
def test_neither_a_ref_nor_words_is_refused(words: str | None) -> None:
    with pytest.raises(errors.YoursToFix):
        asyncio.run(issue_words.ref_of("g-1", None, words))
