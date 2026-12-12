# Created by the meta-harness in run t-a1307f64522b:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

from meta_harness import inbound
from meta_harness.tasks import steering
import pytest


def _event(kind: str, run: str, position: int, run_kind: str = "task") -> dict:
    """A run event. A run_prompt names the run's kind, as every one does (run_prompt v1 requires it)."""
    payload = {"kind": run_kind} if kind == "run_prompt" else {}
    return {"event_type": kind, "run_id": run, "payload": payload, "position": position}


def test_a_run_is_in_progress_from_its_prompt_until_its_attempt_finishes():
    assert not steering.run_in_progress([])
    assert steering.run_in_progress([_event("run_prompt", "r1", 1)])
    done = [_event("run_prompt", "r1", 1), _event("attempt_finished", "r1", 2)]
    assert not steering.run_in_progress(done)
    assert steering.run_in_progress([*done, _event("run_prompt", "r2", 3)])


def _unread() -> list[dict]:
    raise AssertionError("a message that needs no run read the run events")


def test_a_steer_with_no_run_is_refused_with_what_the_task_waits_for():
    task = {"status": "running", "said": {"text": "It waits for the checks."}}
    with pytest.raises(inbound.Refused, match="waits for the checks"):
        steering.refuse_without_run(task, "next_turn", lambda: [])


def test_other_messages_and_a_run_in_progress_pass():
    steering.refuse_without_run({}, "pause", _unread)
    steering.refuse_without_run({"status": "running"}, "next_turn", lambda: [_event("run_prompt", "r1", 1)])


def test_only_a_steer_to_a_running_task_reads_the_run_events():
    """Pause, resume and choose act on the task, so they reach it while the event service is down."""
    for when in ("pause", "resume", "choose"):
        steering.refuse_without_run({"status": "running"}, when, _unread)
    steering.refuse_without_run({"status": "queued"}, "next_turn", _unread)


def test_a_steer_while_only_a_review_runs_is_refused_and_says_so():
    """A reviewer's agent does not change the work, so a steer to it would change nothing. The console offers the
    Steer box only while a coding or fix run is going, and the API agrees."""
    task = {"status": "running", "said": {"text": "Muxxy is reviewing the pull request."}}
    review = [
        _event("run_prompt", "r1", 1),
        _event("attempt_finished", "r1", 2),
        _event("run_prompt", "r2", 3, "review"),
    ]
    assert not steering.run_in_progress(review)
    for when in sorted(steering.STEERS):
        with pytest.raises(inbound.Refused, match="Only a review is running") as refused:
            steering.refuse_without_run(task, when, lambda: review)
        assert "reviewing the pull request" in str(refused.value.reasons)


def test_a_steer_while_a_coding_or_fix_run_is_going_passes_beside_a_review():
    task = {"status": "running"}
    fix_after_review = [
        _event("run_prompt", "r1", 1, "review"),
        _event("attempt_finished", "r1", 2),
        _event("run_prompt", "r2", 3, "fix"),
    ]
    both_going = [_event("run_prompt", "r1", 1, "task"), _event("run_prompt", "r2", 2, "review")]
    for events in (fix_after_review, both_going):
        assert steering.run_in_progress(events)
        steering.refuse_without_run(task, "next_turn", lambda: events)
