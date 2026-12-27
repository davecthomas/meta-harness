"""What a person tells Muxxy to do in a conversation: the planner checks each call to run a command before the
console sees it, asks first where the command's button does, and tells the model what happened."""

import asyncio
import json

import pytest

from meta_harness import errors, said
from meta_harness.planner import talk, talk_commands, talk_tools
from planner.test_talk import ANA, HEARD, NEEDS, Gateway, _frame, _until_turn_end, served  # noqa: F401
from planner.test_talk_tools import session  # noqa: F401

PAUSE = {
    "id": "goals.pause",
    "label": "Pause the goal",
    "says": "Pauses the goal, so no new task starts.",
    "takes": ["goal"],
}
SENT = {
    "type": "commands",
    "commands": [
        PAUSE,
        {"id": "goals.cancel", "label": "Cancel the goal", "says": "Cancels the goal.", "takes": ["goal"], "asks": True},
        {"id": "goals.raise_budget", "label": "Raise the goal's budget", "says": "Raises the budget.",
         "takes": ["goal"], "may": ["amount"]},
        {"id": "goals.change", "label": "Change the goal", "says": "Plans the change.", "takes": ["goal", "words"]},
        {"id": "tasks.merge", "label": "Merge the task's pull request", "says": "Merges it.", "takes": ["task"],
         "asks": True},
        {"id": "pages.tasks", "label": "Tasks", "says": "Opens the Tasks page.", "takes": [], "changes": False},
        # A spoken caller cannot give an issue of a goal, so this one is left out.
        {"id": "goals.remove_issue", "label": "Remove the issue", "says": "Removes it.", "takes": ["goal", "issue"]},
        {"id": "", "label": "Nameless", "says": "Has no id.", "takes": []},
        {"id": "no.sentence", "label": "Says nothing", "takes": []},
        "not a command",
    ],
}  # fmt: skip


class Screen:
    """The console's side: it keeps each frame the planner sends, and says what a command it ran did."""

    def __init__(self, ok: bool = True, says: str = "", silent: bool = False) -> None:
        self.got: list[dict] = []
        self.ok, self.says, self.silent = ok, says, silent
        self.console = talk_commands.Console(self.send, talk_commands.sent(SENT))

    async def send(self, kind: str, **fields: object) -> None:
        self.got.append({"type": kind, **fields})
        if kind == "run" and not self.silent:
            talk_commands.ran(self.console, {"type": "ran", "id": fields["id"], "ok": self.ok, "says": self.says})


def _says(screen: Screen, words: str) -> None:
    """The person says something, and its words come in a moment later."""
    screen.console.speaks()
    screen.console.hears(words)


@pytest.fixture
def screen() -> Screen:
    return Screen()


def test_the_consoles_commands_are_kept_by_id_and_one_a_spoken_caller_cannot_give_is_left_out():
    kept = talk_commands.sent(SENT)
    assert list(kept) == [
        "goals.pause",
        "goals.cancel",
        "goals.raise_budget",
        "goals.change",
        "tasks.merge",
        "pages.tasks",
    ]
    assert kept["goals.raise_budget"] == talk_commands.Command(
        "goals.raise_budget", "Raise the goal's budget", "Raises the budget.", ("goal",), ("amount",), False, True
    )
    assert (kept["goals.cancel"].asks, kept["pages.tasks"].changes) == (True, False)
    assert talk_commands.sent({"type": "commands", "commands": "all of them"}) == {}


def test_the_model_gets_one_tool_that_lists_every_command_with_what_it_takes():
    tool = talk_commands.schema(talk_commands.sent(SENT))
    assert tool["name"] == "run" and tool["input_schema"]["required"] == ["command"]
    assert tool["input_schema"]["properties"]["command"]["enum"] == list(talk_commands.sent(SENT))
    for line in (
        "goals.pause: Pause the goal. Pauses the goal, so no new task starts. (takes goal)",
        "goals.cancel: Cancel the goal. Cancels the goal. (takes goal; asks first)",
        "goals.raise_budget: Raise the goal's budget. Raises the budget. (takes goal; may take amount)",
        "pages.tasks: Tasks. Opens the Tasks page. (takes nothing)",
    ):
        assert line in tool["description"].splitlines()


async def test_a_command_runs_once_the_person_has_spoken_and_the_model_hears_where_things_stand(session, screen):  # noqa: F811
    screen.console.spoke = True
    result, failed = await talk_commands.run(
        session, screen.console, "c-1", {"command": "goals.pause", "goal": "Export button"}
    )
    # The console is given the goal by its id, which the planner found by the name the person said.
    assert screen.got == [{"type": "run", "id": "c-1", "command": "goals.pause", "given": {"goal": "g-2"}}]
    assert not failed and (result["ran"], result["about"]) == ("Pause the goal", "Export button")
    # Muxxy says the result from the planner's own reads: where the goal stands now, then what needs the person.
    assert (result["now"]["title"], result["now"]["tasks"]) == (
        "Export button",
        {"review": 1, "running": 1, "queued": 1},
    )
    assert (result["count"], result["need"]["key"]) == (2, "approve_plan:g-1")
    # The conversation is on the goal the command was about, and what the person said is spent.
    assert (session.goal, screen.console.spoke, session.called) == ("g-2", False, ["run goals.pause"])
    assert talk_tools.said_next(session, "run", result, failed) == ["Tell me more", "Next"]


async def test_a_command_the_console_did_not_send_and_a_goal_the_person_cannot_see_are_refused(session, screen):  # noqa: F811
    class NotFound(errors.YoursToFix):
        answers_with = 404

    def hidden(goal_id: str) -> dict:
        raise NotFound("There is no goal g-9.", "Check its name.")

    screen.console.spoke = True
    result, failed = await talk_commands.run(session, screen.console, "c-1", {"command": "goals.delete_everything"})
    assert failed and result == {"error": "There is no command 'goals.delete_everything'. Use an id from the list."}
    # The open page named a goal by an id the console sent: it is read as the person before anything runs.
    session.reads = talk_tools.Reads(session.reads.goals, hidden, session.reads.plan, session.reads.search)
    session.on(goal="g-9")
    result, failed = await talk_commands.run(session, screen.console, "c-2", {"command": "goals.pause"})
    assert failed and result == {"error": said.scrub_detail("There is no goal g-9. Check its name.")}
    assert screen.got == [] and screen.console.spoke


async def test_a_command_runs_only_for_words_of_the_person_one_for_each_thing_they_say(session, screen):  # noqa: F811
    asked = {"command": "goals.pause", "goal": "Export button"}
    result, failed = await talk_commands.run(session, screen.console, "c-1", asked)
    assert failed and result == {"error": talk_commands.NOT_ASKED} and screen.got == []
    screen.console.spoke = True
    assert (await talk_commands.run(session, screen.console, "c-2", asked))[1] is False
    # A second command in the same turn, as words a tool returned might ask for, does not run.
    result, failed = await talk_commands.run(session, screen.console, "c-3", {"command": "pages.tasks"})
    assert failed and result == {"error": talk_commands.NOT_ASKED}
    assert [frame["id"] for frame in screen.got] == ["c-2"]


async def test_a_command_that_asks_first_runs_on_a_second_call_once_the_person_has_answered(session, screen):  # noqa: F811
    asked = {"command": "tasks.merge", "task": "Add the button"}
    screen.console.spoke = True
    result, failed = await talk_commands.run(session, screen.console, "c-1", asked)
    question = {
        "type": "ask",
        "id": "c-1",
        "command": "tasks.merge",
        "given": {"task": "t-1"},
        "about": "Add the button",
    }
    assert screen.got == [question] and not failed
    assert result == {
        "ask": {"does": "Merge the task's pull request", "about": "Add the button"},
        "tell": talk_commands.ASK,
    }
    assert talk_tools.said_next(session, "run", result, failed) == ["Yes", "No"]
    # The model calls it again before the person has said a word: nothing runs, and the question stands.
    result, failed = await talk_commands.run(session, screen.console, "c-2", asked)
    assert failed and result == {"error": talk_commands.WAIT} and screen.got == [question]
    # The person says yes, or presses Yes, which the console sends as their words.
    _says(screen, "Yes")
    result, failed = await talk_commands.run(session, screen.console, "c-3", asked)
    assert screen.got[1:] == [
        {"type": "answered", "id": "c-1"},
        {"type": "run", "id": "c-3", "command": "tasks.merge", "given": {"task": "t-1"}},
    ]
    assert (
        not failed and result["ran"] == "Merge the task's pull request" and result["now"]["title"] == "Add the button"
    )
    assert screen.console.asked is None and (session.goal, session.task) == ("g-2", "t-1")


async def test_a_question_runs_on_nothing_but_a_clear_yes_whatever_the_model_calls(session, screen, monkeypatch):  # noqa: F811
    merge = {"command": "tasks.merge", "task": "Add the button"}
    _says(screen, "Merge it.")
    await talk_commands.run(session, screen.console, "c-1", merge)
    # A noise, words that answer nothing and a yes that holds back: it is asked again, and the question stands.
    for at, words in enumerate(("", "What does it change?", "Yes, but wait for the checks.")):
        _says(screen, words)
        result, failed = await talk_commands.run(session, screen.console, f"n-{at}", merge)
        assert not failed and result["tell"] == talk_commands.NOT_CLEAR and result["ask"]["about"] == "Add the button"
        assert talk_tools.said_next(session, "run", result, failed) == ["Yes", "No"]
    # Words that never come are no yes either.
    monkeypatch.setattr(talk_commands, "WORDS_WITHIN", 0.01)
    screen.console.speaks()
    result, _ = await talk_commands.run(session, screen.console, "c-2", merge)
    assert result["tell"] == talk_commands.NOT_CLEAR
    assert [frame["type"] for frame in screen.got] == ["ask"]
    # A no ends the question, and the same call after it is asked afresh.
    _says(screen, "No")
    result, failed = await talk_commands.run(session, screen.console, "c-3", merge)
    assert (result, failed) == ({"tell": talk_commands.SAID_NO}, False)
    assert screen.got[1:] == [{"type": "answered", "id": "c-1"}] and screen.console.asked is None
    _says(screen, "Yes")
    assert "ask" in (await talk_commands.run(session, screen.console, "c-4", merge))[0]
    assert "run" not in [frame["type"] for frame in screen.got]


async def test_a_yes_whose_words_come_after_the_call_still_runs_it(session, screen):  # noqa: F811
    merge = {"command": "tasks.merge", "task": "Add the button"}
    screen.console.speaks()
    await talk_commands.run(session, screen.console, "c-1", merge)
    # The words of what they said first come late, and are no answer to the question.
    screen.console.hears("Yes, merge it.")
    screen.console.speaks()
    call = asyncio.ensure_future(talk_commands.run(session, screen.console, "c-2", merge))
    await asyncio.sleep(0.01)
    assert [frame["type"] for frame in screen.got] == ["ask"]
    screen.console.hears("Yeah, go ahead.")
    assert (await call)[0]["ran"] == "Merge the task's pull request"


async def test_words_said_before_a_question_never_answer_it_however_late_they_come(session, screen, monkeypatch):  # noqa: F811
    merge = {"command": "tasks.merge", "task": "Add the button"}
    screen.console.speaks()
    await talk_commands.run(session, screen.console, "c-1", merge)
    # They have already said no when the words of the request come in.
    screen.console.speaks()
    screen.console.hears("Yes, merge it.")
    screen.console.hears("No.")
    assert (await talk_commands.run(session, screen.console, "c-2", merge))[0] == {"tell": talk_commands.SAID_NO}
    # A noise whose words never came does not take the place of a later answer.
    monkeypatch.setattr(talk_commands, "WORDS_WITHIN", 0.05)
    screen.console.speaks()
    await talk_commands.run(session, screen.console, "c-3", merge)
    await asyncio.sleep(0.06)
    _says(screen, "Yes.")
    assert (await talk_commands.run(session, screen.console, "c-4", merge))[0]["ran"]


async def test_a_press_of_yes_counts_at_once_though_a_request_still_waits_for_its_words(session, screen):  # noqa: F811
    merge = {"command": "tasks.merge", "task": "Add the button"}
    screen.console.speaks()
    await talk_commands.run(session, screen.console, "c-1", merge)
    screen.console.speaks("Yes")
    assert (await talk_commands.run(session, screen.console, "c-2", merge))[0]["ran"]


async def test_two_calls_made_at_once_run_one_command(session, screen):  # noqa: F811
    pause = {"command": "goals.pause", "goal": "Export button"}
    _says(screen, "Pause it.")
    ran = await asyncio.gather(*(talk_commands.run(session, screen.console, f"c-{n}", pause) for n in range(2)))
    assert [frame["type"] for frame in screen.got] == ["run"]
    assert sorted(failed for _, failed in ran) == [False, True]


async def test_a_command_given_an_amount_or_words_is_asked_first_with_the_value(session, screen):  # noqa: F811
    screen.console.spoke = True
    raised = {"command": "goals.raise_budget", "goal": "Speed up the build", "amount": 60}
    result, _ = await talk_commands.run(session, screen.console, "c-1", raised)
    assert result["ask"] == {"does": "Raise the goal's budget", "about": "Speed up the build", "amount": 60.0}
    assert screen.got[-1]["given"] == {"goal": "g-1", "amount": 60.0}
    # With no amount it runs at once, as its button does: the goal works its budget out.
    screen.console.spoke = True
    result, _ = await talk_commands.run(session, screen.console, "c-2", {**raised, "amount": None})
    assert result["ran"] == "Raise the goal's budget" and screen.got[-1]["given"] == {"goal": "g-1"}
    # What is no amount above zero is asked for, and so are words a command takes and was not given.
    screen.console.spoke = True
    for bad in (0, -5, True, "sixty", float("nan")):
        assert await talk_commands.run(session, screen.console, "c-3", {**raised, "amount": bad}) == (
            {"tell": talk_commands.NO_AMOUNT},
            False,
        )
    change = {"command": "goals.change", "goal": "Speed up the build"}
    assert await talk_commands.run(session, screen.console, "c-4", change) == ({"tell": talk_commands.NO_WORDS}, False)
    assert screen.console.spoke, "a call that asked for more spends none of what the person said"
    result, _ = await talk_commands.run(session, screen.console, "c-5", {**change, "words": " Skip the cache. "})
    assert result["ask"] == {"does": "Change the goal", "about": "Speed up the build", "words": "Skip the cache."}


async def test_a_name_that_fits_several_is_asked_about_and_nothing_runs(session, screen):  # noqa: F811
    screen.console.spoke = True
    result, failed = await talk_commands.run(
        session, screen.console, "c-1", {"command": "goals.pause", "goal": "Export"}
    )
    assert not failed and result == {"found": 2, "which": ["Export button", "Export endpoint"]}
    assert screen.got == [] and screen.console.spoke
    assert talk_tools.said_next(session, "run", result, failed) == ["Export button", "Export endpoint"]


async def test_a_question_the_person_passed_by_or_that_another_command_replaced_leaves_the_screen(session, screen):  # noqa: F811
    screen.console.spoke = True
    await talk_commands.run(session, screen.console, "c-1", {"command": "goals.cancel", "goal": "Export button"})
    # Muxxy's own turn ends with the question asked: it stands until the person has spoken.
    await talk_commands.passed_by(screen.console)
    assert [frame["type"] for frame in screen.got] == ["ask"]
    # The person says no, and the model's turn ends with nothing run.
    screen.console.spoke = True
    await talk_commands.passed_by(screen.console)
    assert screen.got[-1] == {"type": "answered", "id": "c-1"} and screen.console.asked is None
    # A question that another command follows is over too, and a yes to the old one runs nothing.
    await talk_commands.run(session, screen.console, "c-2", {"command": "goals.cancel", "goal": "Export button"})
    screen.console.spoke = True
    await talk_commands.run(session, screen.console, "c-3", {"command": "goals.cancel", "goal": "Speed up the build"})
    assert [(frame["type"], frame["id"]) for frame in screen.got[-3:]] == [
        ("ask", "c-2"),
        ("answered", "c-2"),
        ("ask", "c-3"),
    ]


async def test_a_command_the_console_refuses_or_says_nothing_of_is_told_to_the_model(session, monkeypatch):  # noqa: F811
    refused = Screen(ok=False, says="Two checks are still running. Wait for them, then merge.")
    refused.console.spoke = True
    result, failed = await talk_commands.run(
        session, refused.console, "c-1", {"command": "goals.pause", "goal": "Export button"}
    )
    assert failed and result == {"error": "Two checks are still running. Wait for them, then merge."}
    monkeypatch.setattr(talk_commands, "RAN_WITHIN", 0.01)
    silent = Screen(silent=True)
    silent.console.spoke = True
    result, failed = await talk_commands.run(session, silent.console, "c-2", {"command": "pages.tasks"})
    assert failed and result == {"error": talk_commands.NO_WORD} and silent.console.waits == {}
    # A word that comes too late, or for a call nobody made, goes nowhere.
    talk_commands.ran(silent.console, {"type": "ran", "id": "c-2", "ok": True})


def test_where_the_console_runs_commands_what_the_person_can_do_leads_the_things_to_say():
    need = {"count": 2, "position": 1, "need": {"key": "approve_plan:g-1", "can": "Approve the plan"}}
    plan = {"task_count": 2, "can": ["Approve the plan", "Plan again"]}
    quiet, runs = talk_tools.Session(None), talk_tools.Session(None, runs=True)
    assert talk_tools.said_next(quiet, "needs", need, False) == ["Tell me more", "Next"]
    assert talk_tools.said_next(runs, "needs", need, False) == ["Approve the plan", "Tell me more", "Next"]
    assert talk_tools.said_next(runs, "plan", plan, False) == [
        "Approve the plan",
        "Plan again",
        "What needs me?",
        "How are my goals doing?",
    ]
    goal = {"title": "Export button", "needs": [{"key": "merge:t-1", "can": "Merge"}]}
    assert talk_tools.said_next(runs, "goal", goal, False) == ["Merge", "What is in its plan?", "What needs me?"]


class Doing(Gateway):
    """A gateway whose model runs a command when the person asks for one."""

    def react(self, frame: str | bytes) -> list[str | bytes] | None:
        sent = json.loads(frame) if isinstance(frame, str) else {}
        if sent.get("type") == "text" and sent["text"] != talk.OPENING:
            self.words.append(sent["text"])
            return [
                _frame("tool_call", tool_call_id=f"r-{len(self.words)}", name="run", input={"command": "pages.tasks"})
            ]
        return super().react(frame)


def test_a_console_that_sends_its_commands_first_has_them_run_in_the_conversation(served, caplog):  # noqa: F811
    gateway = Doing()
    with caplog.at_level("INFO"), served(gateway).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        ws.send_json(SENT)
        assert ws.receive_json()["type"] == "started"
        # What the first need's button says leads the things to say, since saying it does it.
        assert _until_turn_end(ws)[0] == {"type": "suggest", "say": ["Approve the plan", "Tell me more", "Next"]}
        ws.send_json({"type": "text", "text": "Open the tasks page."})
        assert ws.receive_json() == {"type": "run", "id": "r-2", "command": "pages.tasks", "given": {}}
        ws.send_json({"type": "ran", "id": "r-2", "ok": True})
        # What Muxxy understood comes before the things to say.
        understood, suggested, *_ = _until_turn_end(ws)
        assert (understood["type"], understood["command"], understood["ended"]) == ("understood", "pages.tasks", "ran")
        assert suggested == {"type": "suggest", "say": ["Approve the plan", "Tell me more", "Next"]}
        ws.send_json({"type": "end"})
        assert ws.receive_json()["reason"] == "you"
    [start] = gateway.started
    assert [tool["name"] for tool in start["tools"]] == [
        "needs",
        "goals",
        "goal",
        "plan",
        "task",
        "find",
        "ask",
        "do",
        "open",
        "run",
    ]
    assert "pages.tasks: Tasks. Opens the Tasks page. (takes nothing)" in start["tools"][-1]["description"]
    assert gateway.results[-1]["tool_call_id"] == "r-2" and gateway.results[-1]["is_error"] is False
    assert gateway.results[-1]["result"] == {
        "opened": "Tasks",
        "count": 3,
        "need": gateway.results[0]["result"]["need"],
    }
    [line] = [r.getMessage() for r in caplog.records if "talked with Muxxy" in r.getMessage()]
    assert line.endswith("called needs, run pages.tasks")


def test_a_console_from_before_commands_has_no_tool_to_run_one(served):  # noqa: F811
    gateway = Gateway()
    with served(gateway).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        # Its first frame is its open page, which is taken as it always was.
        ws.send_json({"type": "page", "goal": "g-1"})
        assert ws.receive_json()["type"] == "started"
        assert _until_turn_end(ws)[0] == {"type": "suggest", "say": ["Tell me more", "Next"]}
        ws.send_json({"type": "end"})
    assert [tool["name"] for tool in gateway.started[0]["tools"]] == [
        "needs",
        "goals",
        "goal",
        "plan",
        "task",
        "find",
        "ask",
        "do",
        "open",
    ]
