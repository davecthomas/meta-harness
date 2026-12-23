"""The issues a sentence names, read by the rule of the tracker its own issue is in (trackers/refs.py named_in)."""

import pytest

from meta_harness.trackers import github, refs


@pytest.mark.parametrize(
    ("beside", "text", "named"),
    [
        ("github:o/r#9", "#8 adds the reader, and o/other#12 ships it", ["github:o/r#8", "github:o/other#12"]),
        ("github:o/r#9", "see https://github.com/o/other/issues/12.", ["github:o/other#12"]),
        ("github:o/r#9", "the rest of #9 waits for a release", []),
        ("jira:VL-9", "VL-8 reads UTF-8, and VL-9 writes it", ["jira:VL-8", "jira:UTF-8"]),
        ("mh:i-0123456789ab", "mh:i-ba9876543210 reads it", ["mh:i-ba9876543210"]),
        ("github:o/r#9", "a release that reads the new format", []),
    ],
)
def test_a_sentence_names_issues_as_its_own_issues_tracker_writes_them(beside: str, text: str, named: list[str]):
    assert refs.named_in(text, beside) == named


def test_a_pull_request_reads_as_one_with_the_issues_it_closes() -> None:
    text = "Closes #12\n\nFixes o/other#3, resolves https://github.com/o/r/issues/4. It closes 5 gaps. See #9."
    data = {"number": 80, "title": "Read it", "state": "closed", "closed_at": "2026-12-22T10:00:00Z", "body": text}
    assert github._issue("o/r", {**data, "pull_request": {}}).closes == [
        "github:o/r#12",
        "github:o/other#3",
        "github:o/r#4",
    ]
    issue = github._issue("o/r", data)
    assert issue.closes is None and issue.closed_at == "2026-12-22T10:00:00Z"
    assert refs.named_in("https://github.com/o/r/pull/80 reads it", "github:o/r#1") == ["github:o/r#80"]
