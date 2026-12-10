# Created by the meta-harness in run t-d9ba4e7a94fb:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Kept answers (meta_harness/kept.py): built once, kept by audience, dropped by the changes they name."""

import asyncio
import threading
import time

import pytest

from meta_harness import kept


class Stream:
    """An event service with the events a test gives it."""

    def __init__(self) -> None:
        self.events: list[dict] = []
        self.down = False

    def add(self, event_type: str) -> None:
        self.events.append({"position": len(self.events) + 1, "event_type": event_type})

    def read(
        self, from_position: int = 0, limit: int = 500, before_position: int | None = None, **filters: str
    ) -> dict:
        if self.down:
            raise ConnectionError("the event service is down")
        found = [e for e in self.events if e["position"] > from_position]
        if before_position is not None:
            found = found[-limit:]
        wanted = set(filters.get("event_type", "").split(",")) - {""}
        return {"events": [e for e in found if not wanted or e["event_type"] in wanted][:limit]}


@pytest.fixture(autouse=True)
def fresh():
    kept.reset()
    yield
    kept.reset()


def _follow(stream: Stream) -> None:
    asyncio.run(kept.follow(stream))


def test_two_requests_at_once_build_an_answer_once():
    answers = kept.Answers()
    builds, started, release = [], threading.Event(), threading.Event()

    def build() -> tuple[str, bool]:
        builds.append(1)
        started.set()
        release.wait(5)
        return "answer", True

    found: list[str] = []
    first = threading.Thread(target=lambda: found.append(answers.answer(("k",), "admin", build)))
    first.start()
    started.wait(5)
    second = threading.Thread(target=lambda: found.append(answers.answer(("k",), "admin", build)))
    second.start()
    time.sleep(0.1)
    release.set()
    first.join(5)
    second.join(5)

    assert found == ["answer", "answer"] and len(builds) == 1
    assert answers.answer(("k",), "admin", build) == "answer" and len(builds) == 1, "and it is kept"


def test_two_awaiting_requests_at_once_build_an_answer_once():
    answers = kept.Answers()
    builds = []

    async def build() -> tuple[str, bool]:
        builds.append(1)
        await asyncio.sleep(0.05)
        return "answer", True

    async def both() -> list[str]:
        return await asyncio.gather(*(answers.answer_async(("k",), "admin", build) for _ in range(2)))

    assert asyncio.run(both()) == ["answer", "answer"] and len(builds) == 1


def test_an_event_of_a_kind_an_answer_names_drops_it_and_the_next_request_builds_again():
    stream = Stream()
    _follow(stream)  # starts from the newest event
    answers = kept.Answers()
    builds = []

    def build() -> tuple[int, bool]:
        builds.append(1)
        return len(builds), True

    assert answers.answer(("k",), "admin", build, kinds=("repo",)) == 1
    assert answers.answer(("k",), "admin", build, kinds=("repo",)) == 1
    stream.add("goal_titled")  # changes a goal, which this answer does not name
    _follow(stream)
    assert answers.answer(("k",), "admin", build, kinds=("repo",)) == 1
    stream.add("base_check_ran")  # changes a repo
    _follow(stream)
    assert answers.answer(("k",), "admin", build, kinds=("repo",)) == 2


def test_an_answer_that_names_a_kind_is_not_served_while_the_stream_is_unread_and_all_goes_when_it_fails():
    stream = Stream()
    answers = kept.Answers()
    builds = []

    def build() -> tuple[int, bool]:
        builds.append(1)
        return len(builds), True

    assert answers.answer(("k",), "admin", build, kinds=("repo",)) == 1
    assert answers.answer(("k",), "admin", build, kinds=("repo",)) == 2, "the stream was never read"
    _follow(stream)
    assert answers.answer(("k",), "admin", build, kinds=("repo",)) == 3
    assert answers.answer(("k",), "admin", build, kinds=("repo",)) == 3
    stream.down = True
    _follow(stream)
    stream.down = False
    assert answers.answer(("k",), "admin", build, kinds=("repo",)) == 4, "an unreadable stream dropped it"


def test_an_answer_kept_for_an_admin_is_not_served_to_a_user_nor_one_user_to_another():
    answers = kept.Answers()

    def built_for(name: str):
        return lambda: (f"for {name}", True)

    admin = kept.audience(True, "dave@example.com")
    pat = kept.audience(False, "pat@example.com")
    sam = kept.audience(False, "sam@example.com")
    assert answers.answer(("k",), admin, built_for("admin")) == "for admin"
    assert answers.answer(("k",), pat, built_for("pat")) == "for pat"
    assert answers.answer(("k",), sam, built_for("sam")) == "for sam"
    assert answers.answer(("k",), admin, built_for("nobody")) == "for admin"
    assert answers.answer(("k",), pat, built_for("nobody")) == "for pat"


def test_a_build_that_raises_keeps_nothing():
    answers = kept.Answers()
    calls = []

    def build() -> tuple[str, bool]:
        calls.append(1)
        if len(calls) == 1:
            raise ConnectionError("down")
        return "answer", True

    with pytest.raises(ConnectionError):
        answers.answer(("k",), "admin", build)
    assert answers.answer(("k",), "admin", build) == "answer" and len(calls) == 2


def test_an_answer_built_while_a_change_dropped_answers_is_not_kept():
    answers = kept.Answers()
    calls = []

    def build() -> tuple[int, bool]:
        calls.append(1)
        answers.drop("repo")
        return len(calls), True

    assert answers.answer(("k",), "admin", build, kinds=("repo",)) == 1
    assert answers.answer(("k",), "admin", build, kinds=("repo",)) == 2


def test_an_answer_built_while_an_unrelated_kind_was_dropped_is_kept():
    _follow(Stream())
    answers = kept.Answers()
    calls = []

    def build() -> tuple[int, bool]:
        calls.append(1)
        answers.drop("task")
        return len(calls), True

    assert answers.answer(("k",), "admin", build, kinds=("repo",)) == 1
    assert answers.answer(("k",), "admin", build, kinds=("repo",)) == 1
    assert answers.answer(("j",), "admin", build) == 2
    assert answers.answer(("j",), "admin", build) == 2


def test_an_answer_the_build_says_not_to_keep_is_not_kept():
    answers = kept.Answers()
    calls = []

    def build() -> tuple[int, bool]:
        calls.append(1)
        return len(calls), False

    assert answers.answer(("k",), "admin", build) == 1 and answers.answer(("k",), "admin", build) == 2
