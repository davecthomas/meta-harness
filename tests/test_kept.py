# Created by the meta-harness in run t-d9ba4e7a94fb:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Kept answers (meta_harness/kept.py): built once, kept by audience, dropped by the changes they name."""

import asyncio
import json
import logging
import threading
import time
import uuid
from collections.abc import AsyncGenerator, Collection

import pytest

from meta_harness import kept, passes
from meta_harness.events.following import Follower


class Stream:
    """A service's follower and the event log it hears, with the events a test gives it."""

    def __init__(self) -> None:
        self.follower = Follower("test", self)
        self.said: list[str] = []
        self.down = False
        # Set once the follower has taken every line there is.
        self.taken = asyncio.Event()

    def add(self, event_type: str) -> None:
        event = {"event_id": uuid.uuid4().hex, "event_type": event_type, "goal_id": None, "payload": {}}
        self.said += [f"id: {len(self.said) + 1}", f"data: {json.dumps(event)}", ""]

    async def live(self, from_position: int, types: Collection[str], quiet: float) -> AsyncGenerator[str, None]:
        if self.down:
            raise ConnectionError("the event service is down")
        yield ": tail open"
        yield "id: 0"
        for line in self.said:
            yield line
        self.taken.set()
        await asyncio.Event().wait()


@pytest.fixture(autouse=True)
def fresh():
    kept.reset()
    yield
    kept.reset()


def _follow(stream: Stream) -> None:
    """What the follower hears of the log on one connection, until the log has no more to say, or the failure of a
    log that cannot be read."""

    async def one_connection() -> None:
        stream.taken = asyncio.Event()
        turn, taken = asyncio.ensure_future(stream.follower.turn()), asyncio.ensure_future(stream.taken.wait())
        await asyncio.wait({turn, taken}, return_when=asyncio.FIRST_COMPLETED)
        await passes.ended(turn, taken)

    asyncio.run(one_connection())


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


def test_an_event_this_process_records_drops_what_its_kinds_name_before_the_stream_brings_it_back():
    """A sysadmin dismissed a problem and the page read Needs you at once: the planner served the list from before
    the dismissal, since its stream pass had not yet read the event the dismissal recorded."""
    import httpx

    from meta_harness import remote
    from meta_harness.events.client import EventClient

    stream = Stream()
    _follow(stream)
    answers = kept.Answers()
    builds = []

    def build() -> tuple[int, bool]:
        builds.append(1)
        return len(builds), True

    client = EventClient("http://events.test", source="test")
    client.http = remote.connect_sync(
        "events", "http://events.test",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"positions": [1]})),
    )  # fmt: skip
    try:
        assert answers.answer(("k",), "admin", build, kinds=("health",)) == 1
        client.emit("goal_titled", {"goal_id": "g-1"})  # changes a goal, which this answer does not name
        assert answers.answer(("k",), "admin", build, kinds=("health",)) == 1
        client.emit("health_problem_changed", {"signature": "s", "state": "dismissed", "from": "filed", "reason": "x"})
        assert answers.answer(("k",), "admin", build, kinds=("health",)) == 2, "no stream read came between"
    finally:
        client.close()


def test_an_answer_that_names_a_kind_is_not_served_while_the_stream_is_unread_nor_once_it_fails():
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


def test_a_log_that_cannot_be_read_is_said_once_until_it_is_heard_again(caplog):
    """System health knows the problem by its words, so they stay as they are."""
    stream = Stream()
    said = "could not read the event stream for what changed, so kept answers are built again: ConnectionError: "
    with caplog.at_level(logging.WARNING, logger="meta_harness.kept"):
        stream.down = True
        _follow(stream)
        _follow(stream)
        assert [r.getMessage() for r in caplog.records] == [said + "the event service is down"]
        stream.down = False
        _follow(stream)
        stream.down = True
        _follow(stream)
    assert len(caplog.records) == 2


def test_a_timed_answer_that_names_a_kind_stands_until_its_limit_though_the_stream_was_heard_31_seconds_ago():
    """Each request read GitHub again while the planner had not read the event stream."""
    kept._heard = time.monotonic() - 31
    answers = kept.Answers()
    builds = []

    def build() -> tuple[int, bool]:
        builds.append(1)
        return len(builds), True

    assert answers.answer(("timed",), "admin", build, kinds=("repo",), seconds=60) == 1
    assert answers.answer(("timed",), "admin", build, kinds=("repo",), seconds=60) == 1
    assert answers.answer(("untimed",), "admin", build, kinds=("repo",)) == 2
    assert answers.answer(("untimed",), "admin", build, kinds=("repo",)) == 3, "with no limit, today's rule holds"
    assert answers.answer(("brief",), "admin", build, kinds=("repo",), seconds=0.05) == 4
    time.sleep(0.1)
    assert answers.answer(("brief",), "admin", build, kinds=("repo",), seconds=0.05) == 5, "past its limit it goes"


def test_a_timed_answer_stands_while_the_stream_cannot_be_read_and_the_next_read_drops_it():
    stream = Stream()
    _follow(stream)
    answers = kept.Answers()
    builds = []

    def build() -> tuple[int, bool]:
        builds.append(1)
        return len(builds), True

    assert answers.answer(("k",), "admin", build, kinds=("repo",), seconds=60) == 1
    stream.down = True
    _follow(stream)
    _follow(stream)
    assert answers.answer(("k",), "admin", build, kinds=("repo",), seconds=60) == 1, "a failed read drops nothing"
    stream.down = False
    _follow(stream)
    assert answers.answer(("k",), "admin", build, kinds=("repo",), seconds=60) == 2, "a change may have been missed"


def test_a_build_that_raises_after_a_good_one_leaves_the_good_one_for_that_audience():
    answers = kept.Answers()
    down = {"now": False}

    async def build() -> tuple[str, bool]:
        if down["now"]:
            raise ConnectionError("down")
        return "good", True

    async def ask(who: str) -> str:
        try:
            return await answers.answer_async(("k",), who, build, kinds=("repo",), last_good=60)
        except ConnectionError:
            return answers.last(("k",), who) or "nothing"

    assert asyncio.run(ask("admin")) == "good"
    answers.drop("repo")
    down["now"] = True
    assert asyncio.run(ask("admin")) == "good", "the last good answer stands in for the failed build"
    assert asyncio.run(ask("own:pat@example.com")) == "nothing", "and only for the audience it was built for"


def test_the_last_good_answer_goes_after_its_age_and_is_kept_only_when_asked_for():
    answers = kept.Answers()
    answers.answer(("brief",), "admin", lambda: ("good", True), last_good=0.05)
    answers.answer(("plain",), "admin", lambda: ("good", True))
    answers.answer(("unkept",), "admin", lambda: ("partial", False), last_good=60)
    answers.clear()
    assert answers.last(("brief",), "admin") == "good", "a clear leaves the last good answer"
    assert answers.last(("plain",), "admin") is None
    assert answers.last(("unkept",), "admin") is None, "an answer the build says not to keep is no good one"
    time.sleep(0.1)
    assert answers.last(("brief",), "admin") is None


def test_a_renewal_builds_though_an_answer_is_kept_and_one_that_fails_leaves_it():
    answers = kept.Answers()
    reads = iter(["first", "second"])

    async def build() -> tuple[str, bool]:
        found = next(reads, None)
        if found is None:
            raise ConnectionError("down")
        return found, True

    async def ask(renew: bool) -> str:
        return await answers.answer_async(("k",), "admin", build, renew=renew)

    assert asyncio.run(ask(renew=False)) == "first"
    assert asyncio.run(ask(renew=False)) == "first"
    assert asyncio.run(ask(renew=True)) == "second"
    assert asyncio.run(ask(renew=False)) == "second"
    with pytest.raises(ConnectionError):
        asyncio.run(ask(renew=True))
    assert asyncio.run(ask(renew=False)) == "second", "a failed renewal leaves what was kept"


def test_an_answer_kept_for_an_admin_is_not_served_to_a_user_nor_one_user_to_another():
    answers = kept.Answers()

    def built_for(name: str):
        return lambda: (f"for {name}", True)

    admin = kept.audience("admin", "dave@example.com")
    pat = kept.audience("user", "pat@example.com")
    sam = kept.audience("user", "sam@example.com")
    assert answers.answer(("k",), admin, built_for("admin")) == "for admin"
    assert answers.answer(("k",), pat, built_for("pat")) == "for pat"
    assert answers.answer(("k",), sam, built_for("sam")) == "for sam"
    assert answers.answer(("k",), admin, built_for("nobody")) == "for admin"
    assert answers.answer(("k",), pat, built_for("nobody")) == "for pat"


def test_a_user_made_a_muxxy_dev_is_not_served_what_was_kept_for_them_as_a_user():
    """A Muxxy dev reads more than a user (access_levels.py), so their answers are kept apart, each dev's alone."""
    answers = kept.Answers()
    assert answers.answer(("k",), kept.audience("user", "pat@example.com"), lambda: ("as a user", True)) == "as a user"
    as_dev = kept.audience("muxxy_dev", "pat@example.com")
    assert answers.answer(("k",), as_dev, lambda: ("as a dev", True)) == "as a dev"
    other_dev = kept.audience("muxxy_dev", "sam@example.com")
    assert answers.answer(("k",), other_dev, lambda: ("for sam", True)) == "for sam"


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


def test_an_answer_that_names_event_types_is_dropped_by_those_and_stands_through_the_rest_of_their_kind():
    stream = Stream()
    _follow(stream)
    answers = kept.Answers()
    builds = []

    def ask() -> int:
        return answers.answer(("k",), "admin", lambda: (builds.append(1) or len(builds), True), on=("goal_met",))

    assert ask() == 1
    stream.add("goal_titled")  # the same kind, goal, and nothing this answer is made from
    _follow(stream)
    assert ask() == 1
    stream.add("goal_met")
    _follow(stream)
    assert ask() == 2
    kept.lost(ConnectionError("down"))
    assert ask() == 3, "with the stream unread, one that names a type may be out of date, as one that names a kind"


def test_an_answer_cannot_name_an_event_type_that_no_service_hears():
    for unheard in ("goal_mett", "debug_ping"):  # not registered, and one that changes nothing
        with pytest.raises(kept.NotHeard, match=unheard):
            kept.Answers().answer(("k",), "admin", lambda: (1, True), on=(unheard,))


def test_no_event_type_is_named_as_a_kind_is():
    assert not kept.EVENT_KINDS & kept.CHANGES.keys(), "a drop names both in one list"


def test_a_dropped_answer_is_served_at_once_while_the_next_is_built_behind_it():
    answers = kept.Answers()
    gate = asyncio.Event()
    builds = []

    async def build() -> tuple[int, bool]:
        builds.append(1)
        if len(builds) > 1:
            await gate.wait()
        return len(builds), True

    async def ask(who: str = "admin") -> tuple[int, bool]:
        return await answers.at_once("test answer", ("k",), who, build, on=("goal_met",))

    async def run() -> None:
        kept.heard()
        assert await ask() == (1, False), "the first asker waits for the build"
        assert await ask() == (1, False) and len(builds) == 1
        kept.recorded("goal_met")
        assert await ask() == (1, True) and await ask() == (1, True), "nobody waits, however many ask"
        gate.set()
        await passes.settled()
        assert await ask() == (2, False) and len(builds) == 2, "built once for all of them"
        assert await ask("own:ana") == (3, False), "one person is never served another's last answer"

    asyncio.run(run())


def test_a_build_behind_the_last_answer_that_fails_is_told_once_and_to_the_next_who_asks(caplog):
    answers = kept.Answers()
    down = False

    async def build() -> tuple[str, bool]:
        if down:
            raise ConnectionError("the event service is down")
        return "built", True

    async def ask() -> tuple[str, bool]:
        return await answers.at_once("test answer", ("k",), "admin", build, on=("goal_met",))

    async def run() -> None:
        nonlocal down
        kept.heard()
        assert await ask() == ("built", False)
        down = True
        kept.recorded("goal_met")
        assert [await ask() for _ in range(5)] == [("built", True)] * 5
        await passes.settled()
        assert len([r for r in caplog.records if r.levelno == logging.ERROR]) == 1, (
            "one build failed, however many asked"
        )
        with pytest.raises(ConnectionError):
            await ask()
        down = False
        assert await ask() == ("built", False)

    asyncio.run(run())
