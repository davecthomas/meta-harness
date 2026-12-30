"""The run worker drops a frame of a type it does not list. A sandbox that a release with Chatroom started may still
send its private `chat_note` frame, which holds a person's words, to a worker without Chatroom."""

from typing import Any

import pytest

from meta_harness.run_service import activities, harness_client

NOTE: dict[str, Any] = {"id": 7, "type": "chat_note", "run_id": "t-1:run-1", "data": {"text": "what the run noted"}}


def test_a_frame_of_a_type_the_worker_does_not_list_is_not_kept_forwarded_or_printed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[Any] = []
    monkeypatch.setattr(activities.events, "emit", lambda *event, **about: sent.append(event))
    progress: dict[str, Any] = {"files_changed": [], "answer": None, "turns": 0}

    activities._record(progress, NOTE)
    activities._forward("t-1", NOTE)

    assert progress == {"files_changed": [], "answer": None, "turns": 0}
    assert sent == []
    assert harness_client.describe(NOTE) is None
