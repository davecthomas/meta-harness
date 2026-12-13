"""Which of the model's turns answers what the person last said: the planner ends a question only there."""

import json

from planner.test_talk import ANA, _frame, served  # noqa: F401
from planner.test_talk_commands import SENT
from planner.test_talk_lines import Tasks, _reads

from meta_harness import remote
from meta_harness.planner import talk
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
    asks to cancel a goal, is still asking as the person answers, and calls the command again on a yes."""

    def __init__(self) -> None:
        self.wire = remote.Staged(self.react)
        self.results: list[dict] = []
        self.asking = False

    def _call(self, command: str) -> list[str]:
        given = {"command": command, "goal": "Export button"}
        return [_frame("tool_call", tool_call_id=f"c-{len(self.results)}", name="run", input=given), _frame("turn_end")]

    def react(self, frame: str | bytes) -> list[str] | None:
        sent = json.loads(frame)
        if sent["type"] == "session.start":
            return [_frame("session.started", session_id="s-1", input_sample_rate_hertz=16000,
                           output_sample_rate_hertz=24000, max_session_seconds=480)]  # fmt: skip
        if sent["type"] == "text":
            # The question's own turn ends only now, after the person has answered it.
            over, self.asking = [_frame("turn_end")] if self.asking else [], False
            if sent["text"] in (talk.OPENING, "No"):
                return [
                    *over,
                    _frame("transcript", role="assistant", text="All right.", final=True),
                    _frame("turn_end"),
                ]
            return [*over, *self._call("goals.cancel")]
        if sent["type"] == "tool_result":
            self.results.append(sent["result"])
            self.asking = "ask" in sent["result"]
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


def test_a_yes_said_while_muxxy_is_still_asking_runs_the_command(served):  # noqa: F811
    gateway = Real()
    with served(gateway, tasks=Tasks(), reads=_reads()).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        ws.send_json(SENT)
        ws.send_json({"type": "text", "text": "Cancel the export button goal."})
        [_, ask] = _until(ws, "ask")
        ws.send_json({"type": "text", "text": "Yes"})
        # The question ends as its command runs, and is not asked again.
        answered, run = _until(ws, "run", "ask")
        assert (answered, run["type"]) == ({"type": "answered", "id": ask["id"]}, "run")
        assert run["command"] == "goals.cancel"
        ws.send_json({"type": "ran", "id": run["id"], "ok": True})
        ws.send_json({"type": "end"})
        assert [frame["type"] for frame in _until(ws, "ended")] == ["ended"]
    assert [next(iter(result)) for result in gateway.results][:1] == ["ask"]


def test_a_no_said_while_muxxy_is_still_asking_takes_the_question_away_once_muxxy_has_answered(served):  # noqa: F811
    gateway = Real()
    with served(gateway, tasks=Tasks(), reads=_reads()).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        ws.send_json(SENT)
        ws.send_json({"type": "text", "text": "Cancel the export button goal."})
        [_, ask] = _until(ws, "ask")
        ws.send_json({"type": "text", "text": "No"})
        assert _until(ws, "answered") == [{"type": "answered", "id": ask["id"]}]
        ws.send_json({"type": "end"})
        assert [frame["type"] for frame in _until(ws, "ended")] == ["ended"]
