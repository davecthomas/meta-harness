"""The Reviews tab shows each round's words as its pull request shows them: after the writing pass."""

from meta_harness import call_provenance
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
    # A review from before the calls had names has none.
    assert shown["provenance"] is None
    assert "writing_checked" in reviews.SHOWN_EVENT_TYPES


def test_each_round_names_the_model_call_that_made_its_review_and_no_other():
    def call(n: int) -> dict:
        return {"model_version": f"claude-haiku-4-5-2025100{n}", "request_id": str(n) * 32, "response_id": f"msg_{n}"}

    events = [
        _event(1, "review_submitted", {"summary": "Two gaps.", "call": call(1)}),
        _event(2, "pull_request_reviewed", {"round": 1, "verdict": "changes", "reviewer": "m"}),
        _event(3, "review_submitted", {"summary": "A security review.", "call": call(2)}),
        _event(4, "review_submitted", {"summary": "Fine.", "call": call(3)}),
        _event(5, "pull_request_reviewed", {"round": 2, "verdict": "clean", "reviewer": "m"}),
    ]
    first, second = reviews.rounds({"status": "running"}, events)
    assert first["provenance"] == call_provenance.shown(call(1)) and first["provenance"]["request_id"] == "1" * 32
    assert second["provenance"] == call_provenance.shown(call(3))
    assert "msg_" not in str([first, second])
