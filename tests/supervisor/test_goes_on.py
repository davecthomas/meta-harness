"""Whose a failure is says where a retry starts: after one that was not the work's, it goes on from the kept work."""

from meta_harness.supervisor import failures


def _failed(reason: str, kind: str = "", **facts) -> dict:
    return {"status": "failed", "status_reason": reason, "reason_kind": kind or None, "reason_facts": facts or None}


def test_a_failure_on_muxxys_side_or_an_outside_systems_goes_on():
    assert failures.goes_on(_failed("run 1 stopped on Muxxy's side", "run_system_down", cause="TimeoutError"))
    assert failures.goes_on(_failed("run 1 stopped on Muxxy's side", "run_system_down", cause="harness_error"))
    assert failures.goes_on(_failed("every candidate failed (3 runs)", "every_candidate_failed", runs=3))
    assert failures.goes_on(_failed("WorkerShutdown: Worker is shutting down")), "a deploy's restart is Muxxy's own"
    assert failures.goes_on(_failed("GitHub answered 502 while the run published")), "read by its words"


def test_a_failure_of_the_work_starts_from_the_base():
    assert not failures.goes_on(_failed("run 1 ended for good", "run_ended_for_good", cause="max_turns"))
    assert not failures.goes_on(_failed("pi changed nothing", "nothing_changed"))
    # The work needs a change merged first: it was done on a base without that change.
    assert not failures.goes_on(_failed("run 1 needs work that is not on the base branch yet: x", "needs_work"))
    # What only a person gives, and a failure nobody can read, are not taken for the system's.
    assert not failures.goes_on(_failed("the task has no model key", "run_no_model_key", cause="NoModelKey"))
    assert not failures.goes_on(_failed("something nobody has seen"))


def test_only_a_failed_task_goes_on():
    down = _failed("run 1 stopped on Muxxy's side", "run_system_down", cause="TimeoutError")
    assert not failures.goes_on({**down, "status": "canceled"})
    assert not failures.goes_on({**down, "status": "review_unresolved"})
