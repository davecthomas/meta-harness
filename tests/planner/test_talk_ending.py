"""How a spoken conversation ends with no press: the person asks Muxxy to stop listening, or Muxxy hears nothing it can
use for a while."""

import asyncio
import json

import pytest
from planner.test_talk import ANA, Gateway, _frame, _Model, _opened, served  # noqa: F401
from talk_people import Person

from meta_harness import remote
from meta_harness import work as works
from meta_harness.config import skills
from meta_harness.planner import talk, talk_ending, talk_tools
from meta_harness.planner.talk_ending import MORE_SECONDS, REPLY_SECONDS, SECONDS, Listening

STOP_CALL = {"type": "tool_call", "tool_call_id": "c-9", "name": talk_ending.STOP, "input": {}}
# A second of Muxxy's voice, at the rate `_listening` gives it.
RATE = 100
SECOND = b"\x00" * (2 * RATE)


class Asked(Gateway):
    """A gateway whose model takes what the person says as a wish that it stops listening, and would speak on."""

    def react(self, frame: str | bytes) -> list[str | bytes] | None:
        if isinstance(frame, str) and json.loads(frame)["type"] == "text":
            self.words.append(json.loads(frame)["text"])
            return [json.dumps(STOP_CALL), b"\x07", _frame("turn_end")]
        return super().react(frame)


def test_asked_to_stop_listening_muxxy_turns_the_microphone_off_at_once_and_says_nothing(served, talk_lines_in_memory):  # noqa: F811
    gateway = Asked()
    with served(gateway).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        _opened(ws)
        ws.send_json({"type": "text", "text": "Stop listening."})
        understood = ws.receive_json()
        assert (understood["type"], understood["tool"], understood["ended"]) == ("understood", "stop_listening", "ran")
        # No sound comes between: the next frame turns the microphone off, and the last one says why.
        assert ws.receive_json() == {"type": "ending"}
        ended = ws.receive_json()
        assert (ended["type"], ended["reason"], ended["says"]) == ("ended", "you", talk.SAYS[talk.YOU])
        assert ws.receive() == {"type": "websocket.close", "code": 1000, "reason": ""}
    assert json.loads(gateway.wire.sent[-1]) == {"type": "session.end"} and gateway.wire.closed == (remote.DONE, "")
    assert [line.tool for _, line in talk_lines_in_memory] == ["stop_listening"]


async def test_a_change_under_way_is_finished_before_muxxy_stops_listening():
    person, done = Person(), []
    held = talk._Held(person, talk_tools.Session(None))

    async def merges() -> None:
        await asyncio.sleep(0)
        done.append("merged")

    held.runs.add(asyncio.ensure_future(merges()))
    with works.Work.as_user("ana@example.test").run():
        await talk._from_model(held, _Model([STOP_CALL, b"\x07"]))
    assert done == ["merged"] and held.reason == talk.YOU
    assert [json.loads(frame) for frame in person.got] == [{"type": "ending"}]


def test_a_conversation_in_which_nothing_useful_is_heard_ends_and_says_why(served, monkeypatch):  # noqa: F811
    monkeypatch.setattr(talk_ending, "SECONDS", 0.05)
    gateway = Gateway()
    with served(gateway).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        _opened(ws)
        assert ws.receive_json() == {"type": "ending"}
        ended = ws.receive_json()
        assert (ended["reason"], ended["says"], ended["usd"]) == ("quiet", talk_ending.NOTHING_HEARD, "0.02")
    assert json.loads(gateway.wire.sent[-1]) == {"type": "session.end"}


@pytest.mark.parametrize(
    ("name", "result", "useful"),
    [("needs", {"count": 0, "need": None}, True), ("find", {"found": 0}, False), ("find", {"found": 1}, True)],
    ids=["a tool answered", "nothing found", "something found"],
)
async def test_what_was_heard_is_useful_once_a_tool_has_an_answer_for_it(name: str, result: dict, useful: bool):
    held, call = talk._Held(Person(), talk_tools.Session(None)), {"tool_call_id": "c-1"}
    with works.Work.as_user("ana@example.test").run():
        held.spoke()
        await talk._answered(held, _Model([]), call, name, result, False, talk_tools.Took())
    assert held.listening.useful is useful


class Clock:
    """A clock a test moves."""

    now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


def _listening(clock: Clock) -> Listening:
    listening = Listening(clock=clock)
    listening.opened(RATE)
    return listening


def test_the_time_starts_at_the_end_of_the_last_useful_reply(clock):
    listening = _listening(clock)
    assert listening.left(replying=False) == SECONDS
    clock.now += 30
    listening.spoke(typed=False)
    listening.helped()
    # The voice comes faster than it plays: three seconds of it, all at once.
    for _ in range(3):
        listening.plays(SECOND)
    assert listening.left(replying=False) == SECONDS + 3
    clock.now += 3 + SECONDS
    assert listening.left(replying=False) == 0


def test_a_reply_to_nothing_useful_does_not_start_the_time_again(clock):
    listening = _listening(clock)
    clock.now += 20
    listening.spoke(typed=False)
    listening.plays(SECOND)
    assert listening.left(replying=False) == SECONDS - 20
    # Late in the time, the person still has a moment to say it again.
    clock.now += 24
    listening.spoke(typed=False)
    listening.plays(SECOND)
    assert listening.left(replying=False) == 1 + REPLY_SECONDS


def test_voices_in_the_room_never_keep_muxxy_listening(clock):
    listening, began = _listening(clock), clock.now
    while listening.left(replying=False) > 0:
        clock.now += 1
        listening.speaking = True
        listening.spoke(typed=False)
        listening.plays(SECOND)
    assert SECONDS < clock.now - began <= SECONDS + MORE_SECONDS + 2


@pytest.mark.parametrize("speaking", [True, False], ids=["the person speaks", "a reply is under way"])
def test_nobody_is_cut_off_while_they_speak_or_wait_for_a_reply(clock, speaking: bool):
    listening = _listening(clock)
    clock.now += SECONDS + 1
    listening.speaking = speaking
    assert listening.left(replying=not speaking) == MORE_SECONDS - 1
    clock.now += MORE_SECONDS
    assert listening.left(replying=not speaking) < 0


def test_words_typed_or_pressed_start_the_time_again_and_a_tool_call_holds_it(clock):
    listening = _listening(clock)
    clock.now += 40
    listening.spoke(typed=True)
    assert listening.left(replying=False) == SECONDS
    with listening.working():
        clock.now += SECONDS * 3
        assert listening.left(replying=False) > 0
    assert listening.left(replying=False) < 0


def test_a_reply_cut_off_starts_the_time_when_it_stopped(clock):
    listening = _listening(clock)
    listening.spoke(typed=True)
    for _ in range(20):
        listening.plays(SECOND)
    clock.now += 5
    listening.cut_off()
    assert listening.left(replying=False) == SECONDS


def test_the_skill_says_when_to_stop_listening():
    assert f"`{talk_ending.STOP}`" in skills.shipped_text(talk.SKILL)
