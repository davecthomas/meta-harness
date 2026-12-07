"""The Reviews tab shows each round's words as its pull request shows them: after the writing pass."""

from meta_harness.tasks import reviews


def _event(position: int, event_type: str, payload: dict) -> dict:
    return {"position": position, "event_type": event_type, "payload": payload, "time_utc": "2026-12-06T00:00:00Z"}


def test_a_rounds_summary_and_findings_are_the_writing_passs_rewrites():
    events = [
        _event(1, "review_submitted", {"summary": "A robust change.", "findings": [{"body": "Delve into x."}]}),
        _event(
            2,
            "writing_checked",
            {
                "kind": "review",
                "round": 1,
                "changes": [
                    {"before": "A robust change.", "after": "A sound change."},
                    {"before": "Delve into x.", "after": "Check x."},
                ],
            },
        ),
        _event(3, "pull_request_reviewed", {"round": 1, "verdict": "changes", "reviewer": "m"}),
        _event(4, "writing_checked", {"kind": "pull_request", "changes": [{"before": "Check x.", "after": "no"}]}),
    ]
    [shown] = reviews.rounds({"status": "running"}, events)
    assert shown["summary"] == "A sound change."
    assert [f["body"] for f in shown["findings"]] == ["Check x."]


def test_a_round_the_pass_did_not_change_shows_its_words_as_written():
    events = [
        _event(1, "review_submitted", {"summary": "Fine.", "findings": [{"body": "Rename y."}]}),
        _event(2, "pull_request_reviewed", {"round": 1, "verdict": "changes", "reviewer": "m"}),
    ]
    [shown] = reviews.rounds({"status": "running"}, events)
    assert (shown["summary"], shown["findings"][0]["body"]) == ("Fine.", "Rename y.")
    assert "writing_checked" in reviews.SHOWN_EVENT_TYPES
