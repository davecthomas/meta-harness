"""Which of the model's turns answers what the person last said: the planner ends a question only there."""

import json

import pytest
from planner.test_talk import ANA, Gateway, _frame, _pages, _until_turn_end, served  # noqa: F401
from planner.test_talk_lines import CANCEL, Tasks, _reads, routes  # noqa: F401

from meta_harness import remote
from meta_harness.planner import talk, talk_actions
from meta_harness.planner.talk_turns import Turns


def test_a_reply_begun_after_the_person_spoke_answers_them():
    turns = Turns()
    turns.spoke()
    assert turns.ended()


def test_a_reply_under_way_as_the_person_speaks_answers_something_earlier():
    turns = Turns()
    turns.spoke()
    # They speak over the reply, or press a suggestion during it: its turn ends, then the one that answers them.
    turns.spoke()
    assert not turns.ended()
    assert turns.ended()


def test_a_turn_that_called_a_tool_is_not_the_answer_and_the_one_after_its_result_is():
    turns = Turns()
    turns.spoke()
    turns.call()
    assert not turns.ended()
    assert turns.ended()
    # The person speaks while the tool works: the reply to its result still answers what they said before.
    turns.spoke()
    turns.call()
    turns.spoke()
    assert not turns.ended() and not turns.ended()
    turns.spoke()
    assert turns.ended()


def test_a_reply_cut_off_as_the_person_goes_on_speaking_is_not_the_answer():
    turns = Turns()
    turns.spoke()
    # A pause ended their speech too soon, and the reply to the first half is cut off.
    turns.speaking()
    assert not turns.ended()
    turns.spoke()
    assert turns.ended()


class Real:
    """The gateway's side of a conversation as the speech service sends it: each reply ends its turn, one that
    calls a tool as soon as the call is made, and words sent during a reply wait for that reply's end. Its model
    asks to cancel a goal, is still asking as the person answers, and calls `do` again with the question's id on a yes. deaf: it
    takes a no for a yes, as a model may."""

    def __init__(self, deaf: bool = False) -> None:
        self.wire = remote.Staged(self.react)
        self.no = "" if deaf else "No"
        self.results: list[dict] = []
        self.asking = False
        # The id of the question that stands, which a call after it answers.
        self.question = ""

    def _call(self) -> list[str]:
        given = {"id": self.question} if self.question else {"id": CANCEL["id"], "goal": "Export button"}
        return [_frame("tool_call", tool_call_id=f"c-{len(self.results)}", name="do", input=given), _frame("turn_end")]

    def react(self, frame: str | bytes) -> list[str] | None:
        if isinstance(frame, bytes):
            # Words said aloud, here as their own letters: the model calls the command before they are written down.
            over, self.asking = [_frame("turn_end")] if self.asking else [], False
            words = _frame("transcript", role="user", text=frame.decode(), final=True)
            return [_frame("user_speech_ended"), *over, *self._call(), words]
        sent = json.loads(frame)
        if sent["type"] == "session.start":
            return [_frame("session.started", session_id="s-1", input_sample_rate_hertz=16000,
                           output_sample_rate_hertz=24000, max_session_seconds=480)]  # fmt: skip
        if sent["type"] == "text":
            # The question's own turn ends only now, after the person has answered it.
            over, self.asking = [_frame("turn_end")] if self.asking else [], False
            if sent["text"] in (talk.OPENING, self.no):
                return [
                    *over,
                    _frame("transcript", role="assistant", text="All right.", final=True),
                    _frame("turn_end"),
                ]
            return [*over, *self._call()]
        if sent["type"] == "tool_result":
            self.results.append(sent["result"])
            self.asking = "ask" in sent["result"]
            self.question = sent["result"]["ask"]["id"] if self.asking else ""
            return [_frame("transcript", role="assistant", text="Cancel it?", final=False)] if self.asking else []
        if sent["type"] == "session.end":
            self.wire.say(_frame("session.ended", reason="client", usage={"usd_cost": "0.01"})).end()
        return None


def _until(ws, *kinds: str) -> list[dict]:
    """What the console is sent up to the first frame of these kinds, the frames that draw the words left out."""
    got = []
    while not got or got[-1]["type"] not in kinds:
        frame = ws.receive_json()
        if frame["type"] not in ("transcript", "turn_end", "understood", "suggest"):
            got.append(frame)
    return got


def _told(ws) -> None:
    """Reads on until the model has its call's answer, which the things to say next follow."""
    while ws.receive_json()["type"] != "suggest":
        pass


def test_a_yes_said_while_muxxy_is_still_asking_runs_the_command(served, routes):  # noqa: F811
    gateway = Real()
    with served(gateway, tasks=Tasks(), reads=_reads()).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        ws.send_json({"type": "text", "text": "Cancel the export button goal."})
        [_, ask] = _until(ws, "ask")
        _told(ws)
        ws.send_json({"type": "text", "text": "Yes"})
        # The question ends as its command runs, and is not asked again.
        answered, changed = _until(ws, "changed", "ask")
        assert (answered, changed["type"]) == ({"type": "answered", "id": ask["id"]}, "changed")
        ws.send_json({"type": "end"})
        assert [frame["type"] for frame in _until(ws, "ended")] == ["ended"]
    assert [next(iter(result)) for result in gateway.results][:1] == ["ask"]


def test_a_no_said_while_muxxy_is_still_asking_takes_the_question_away_once_muxxy_has_answered(served, routes):  # noqa: F811
    gateway = Real()
    with served(gateway, tasks=Tasks(), reads=_reads()).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        ws.send_json({"type": "text", "text": "Cancel the export button goal."})
        [_, ask] = _until(ws, "ask")
        _told(ws)
        ws.send_json({"type": "text", "text": "No"})
        assert _until(ws, "answered") == [{"type": "answered", "id": ask["id"]}]
        ws.send_json({"type": "end"})
        assert [frame["type"] for frame in _until(ws, "ended")] == ["ended"]


def test_a_no_the_model_takes_for_a_yes_runs_nothing(served, routes):  # noqa: F811
    gateway = Real(deaf=True)
    with served(gateway, tasks=Tasks(), reads=_reads()).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        ws.send_json({"type": "text", "text": "Cancel the export button goal."})
        [_, ask] = _until(ws, "ask")
        _told(ws)
        ws.send_json({"type": "text", "text": "No"})
        assert _until(ws, "answered", "changed") == [{"type": "answered", "id": ask["id"]}]
        _told(ws)
        ws.send_json({"type": "end"})
        assert [frame["type"] for frame in _until(ws, "ended")] == ["ended"]
    assert gateway.results[-1] == {"tell": talk_actions.SAID_NO}


def test_an_answer_said_aloud_is_read_from_its_own_words_though_they_come_after_the_call(served, routes):  # noqa: F811
    gateway = Real(deaf=True)
    with served(gateway, tasks=Tasks(), reads=_reads()).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        ws.send_bytes(b"Cancel the export button goal.")
        [*_, ask] = _until(ws, "ask")
        _told(ws)
        ws.send_bytes(b"Hmm.")
        _told(ws)
        ws.send_bytes(b"No, leave it.")
        assert _until(ws, "answered", "changed")[-1] == {"type": "answered", "id": ask["id"]}
        _told(ws)
        ws.send_bytes(b"Cancel it, please.")
        _until(ws, "ask")
        _told(ws)
        ws.send_bytes(b"Yes.")
        _until(ws, "changed")
        _told(ws)
        ws.send_json({"type": "end"})
        _until(ws, "ended")
    assert [next(iter(result)) for result in gateway.results] == ["ask", "ask", "tell", "ask", "ran"]


OLD_COMMANDS = _frame(
    "commands", commands=[{"id": "goals.pause", "label": "Pause the goal", "says": "Pauses it.", "takes": ["goal"]}]
)


@pytest.mark.parametrize(
    "frames", [[OLD_COMMANDS, _pages("goals")], [_pages("goals"), OLD_COMMANDS]], ids=["first", "after"]
)
def test_a_commands_frame_from_an_older_console_is_ignored_and_the_conversation_goes_on(served, frames):  # noqa: F811
    gateway = Gateway()
    with served(gateway).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        for frame in frames:
            ws.send_text(frame)
        assert ws.receive_json()["type"] == "started"
        _until_turn_end(ws)
        ws.send_json({"type": "text", "text": "Next."})
        _until_turn_end(ws)
        ws.send_json({"type": "end"})
        assert ws.receive_json()["reason"] == "you"
    assert gateway.words == [talk.OPENING, "Next."]


def test_the_planner_offers_no_run_tool_and_sends_no_run_frame_to_a_console_that_sent_commands(served):  # noqa: F811
    gateway = Gateway()
    with served(gateway).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        ws.send_text(OLD_COMMANDS)
        ws.send_text(_pages("goals"))
        frames = [ws.receive_json()]
        frames += _until_turn_end(ws)
        ws.send_json({"type": "end"})
    assert "run" not in [tool["name"] for tool in gateway.started[0]["tools"]]
    assert "run" not in [frame["type"] for frame in frames if isinstance(frame, dict)]
