# Created by the meta-harness in run t-a1307f64522b:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

from meta_harness import inbound
from meta_harness.tasks import steering
import pytest


def _event(kind: str, run: str, position: int) -> dict:
    return {"event_type": kind, "run_id": run, "payload": {}, "position": position}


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
