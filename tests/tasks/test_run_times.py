# Created by the meta-harness in run t-e4b701ed9593:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

from meta_harness import remote
from meta_harness.tasks import run_times


class Reads:
    def __init__(self, events: list[dict]) -> None:
        self.events = events
        self.calls = 0

    def read(self, from_position=0, limit=500, before_position=None, **filters):
        self.calls += 1
        return {"events": self.events}


def _event(position: int, kind: str, task: str, run: str, time: str) -> dict:
    return {
        "position": position,
        "event_type": kind,
        "task_id": task,
        "run_id": run,
        "time_utc": time,
        "payload": {},
    }


def test_two_finished_runs_add_up_and_nothing_runs() -> None:
    reads = Reads(
        [
            _event(1, "run_prompt", "a", "r1", "2025-01-01T00:00:00+00:00"),
            _event(2, "attempt_finished", "a", "r1", "2025-01-01T00:01:00+00:00"),
            _event(3, "run_prompt", "a", "r2", "2025-01-01T01:00:00+00:00"),
            _event(4, "attempt_finished", "a", "r2", "2025-01-01T01:00:30+00:00"),
        ]
    )
    assert run_times.for_tasks(reads, ["a"]) == {"a": {"run_seconds": 90.0, "running_since": None}}


def test_a_run_going_gives_its_start() -> None:
    reads = Reads(
        [
            _event(1, "run_prompt", "a", "r1", "2025-01-01T00:00:00+00:00"),
            _event(2, "attempt_finished", "a", "r1", "2025-01-01T00:01:00+00:00"),
            _event(3, "run_prompt", "a", "r2", "2025-01-01T02:00:00+00:00"),
        ]
    )
    found = run_times.for_tasks(reads, ["a"])["a"]
    assert found == {"run_seconds": 60.0, "running_since": "2025-01-01T02:00:00+00:00"}


def test_a_task_that_never_ran_gets_zero_and_null_and_a_page_costs_one_read() -> None:
    reads = Reads([_event(1, "run_prompt", "a", "r1", "2025-01-01T00:00:00+00:00")])
    found = run_times.for_tasks(reads, ["a", "b", "c"])
    assert found["b"] == {"run_seconds": 0.0, "running_since": None}
    assert found["c"] == {"run_seconds": 0.0, "running_since": None}
    assert reads.calls == 1


def test_no_tasks_read_nothing() -> None:
    reads = Reads([])
    assert run_times.for_tasks(reads, []) == {}
    assert reads.calls == 0


def test_a_page_of_1000_tasks_keeps_every_events_url_short() -> None:
    urls: list[str] = []

    class Recording(Reads):
        def read(self, from_position=0, limit=500, before_position=None, **filters):
            urls.append(filters["task_id"])
            return super().read(from_position, limit, before_position, **filters)

    ids = [f"t-{n:012x}" for n in range(1000)]
    found = run_times.for_tasks(Recording([]), ids)
    assert len(found) == 1000
    assert all(len(u.replace(",", "%2C")) < 8000 for u in urls)
    assert sorted(i for u in urls for i in u.split(",")) == sorted(ids)


def test_an_event_service_that_does_not_answer_leaves_the_times_unknown() -> None:
    class NoAnswer:
        def read(self, *args, **filters):
            raise remote.Unreachable("events", "GET /v1/events")

    unknown = {"run_seconds": None, "running_since": None}
    assert run_times.for_tasks(NoAnswer(), ["a", "b"]) == {"a": unknown, "b": unknown}


class Paged:
    """An event service that answers at most `limit` events after from_position, as the real one does."""

    def __init__(self, events: list[dict]) -> None:
        self.events = events

    def read(self, from_position=0, limit=500, before_position=None, **filters):
        return {"events": [e for e in self.events if e["position"] > from_position][:limit]}


def test_a_page_whose_tasks_have_more_than_5000_events_still_gives_the_newest_runs_start() -> None:
    """The newest events hold the run going now: a read that stops at one page of the oldest drops it."""
    recorded: list[dict] = []
    for n in range(2600):
        at = f"2025-01-01T{n // 60 % 24:02d}:{n % 60:02d}:00+00:00"
        recorded += [
            _event(2 * n + 1, "run_prompt", "a", f"r{n}", at),
            _event(2 * n + 2, "attempt_finished", "a", f"r{n}", at),
        ]
    recorded.append(_event(5201, "run_prompt", "a", "r-now", "2025-01-02T09:00:00+00:00"))

    assert run_times.for_tasks(Paged(recorded), ["a"])["a"]["running_since"] == "2025-01-02T09:00:00+00:00"
