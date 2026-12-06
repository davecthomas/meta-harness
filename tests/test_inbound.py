"""A route returns data or raises an error of the family (docs/specs/service-classes/11-inbound-api.md).

The error's kind sets the status (errors.py) and one translator answers for every service (said.install_scrubber),
so a route that builds an `HTTPException` decides again what the error's class already says. NOT_MOVED holds how
many each file still builds. A count only goes down: raise the error itself, with `inbound.found` for a row that
is not there, and lower the number or take the file out.
"""

from pathlib import Path

from meta_harness import errors, inbound

SRC = Path(__file__).resolve().parents[1] / "src" / "meta_harness"
# The translator's own modules, which pass a framework error through.
EDGE = {"said.py", "inbound.py"}

NOT_MOVED = {
    "auth.py": 3,
    "config/api.py": 6,
    "costs/api.py": 1,
    "planner/aside_api.py": 1,
    "planner/base_fix.py": 3,
    "planner/cancel_issues.py": 1,
    "planner/close_removed.py": 1,
    "planner/enrich.py": 1,
    "planner/fix_issue.py": 6,
    "planner/health_api.py": 15,
    "planner/narratives.py": 1,
    "planner/next_steps.py": 1,
    "planner/overview.py": 5,
    "planner/plan_api.py": 1,
    "planner/restart_checks_api.py": 1,
    "planner/service.py": 11,
    "planner/spec_draft.py": 1,
    "planner/spec_files.py": 3,
    "planner/speech_api.py": 1,
    "planner/user_keys_api.py": 5,
    "planner/users.py": 2,
}


def _built() -> dict[str, int]:
    found = {str(p.relative_to(SRC)): p.read_text().count("HTTPException(") for p in SRC.rglob("*.py")}
    return {name: count for name, count in found.items() if count and name not in EDGE}


def test_no_file_builds_more_http_errors_than_it_did() -> None:
    more = {name: count for name, count in _built().items() if count > NOT_MOVED.get(name, 0)}
    assert not more, f"raise an error of the family and let its kind set the status: {more}"


def test_a_file_that_builds_fewer_lowers_its_count() -> None:
    built = _built()
    fewer = {name: built.get(name, 0) for name, count in NOT_MOVED.items() if built.get(name, 0) < count}
    assert not fewer, f"lower these in NOT_MOVED, or take out a file at 0: {fewer}"


def test_found_answers_the_standard_not_found() -> None:
    assert inbound.found({"id": 1}, "task") == {"id": 1}
    try:
        inbound.found(None, "task")
    except errors.NotThere as err:
        assert str(err) == "no such task" and err.answers_with == 404
    else:
        raise AssertionError("a missing row raised nothing")


def test_a_read_that_fails_answers_502_with_what_to_do_and_a_refusal_passes_through() -> None:
    try:
        with inbound.reading("the goal's tasks", "Reload the page to try again"):
            raise RuntimeError("connection refused")
    except errors.OutsideError as err:
        assert str(err) == "could not read the goal's tasks: connection refused. Reload the page to try again"
        assert err.answers() == 502
    else:
        raise AssertionError("a failed read raised nothing")
    try:
        with inbound.reading("the task", "Try again"):
            raise errors.NotThere("no such task")
    except errors.NotThere as err:
        assert err.answers() == 404
