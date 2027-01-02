"""What Muxxy understood in a conversation: one line for each tool call and each reply with none, with none of
the words, shown to the console as it happens and served to the person who talked, and to nobody else. A
scripted wire stands in for the HTTP Gateway's socket."""

import asyncio
import dataclasses
import json
import uuid
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from meta_harness import db, migrations, remote
from meta_harness.planner import talk_actions, talk_lines, talk_page, talk_tools
from meta_harness.work import Work
from planner.test_talk import ANA, Gateway, _asks, _frame, _opened, served  # noqa: F401
from planner.test_talk_tools import GOALS, Tasks, _search, session  # noqa: F401

ANA_EMAIL, BO_EMAIL = "ana@example.test", "bo@example.test"
BO = {**ANA, "X-MH-Actor": BO_EMAIL}
# What the person gives a command, none of which a line may hold: the words, the amount, and the name they called
# the goal by.
WORDS, AMOUNT, NAME = "Skip the cache for the nightly job", 73.25, "the slow one"


class Saying:
    """The gateway's side of a conversation whose model answers each thing the person says with the calls listed for
    it, one after another (a call's input may be a function of this gateway), then speaks and ends its turn. Sound
    from the person is their speech: the gateway says it ended, then the model answers it."""

    def __init__(self, *turns: list[tuple[str, dict]]) -> None:
        self.wire = remote.Staged(self.react)
        self.turns = [list(turn) for turn in turns]
        self.calls: list[tuple[str, dict]] = []
        self.results: list[dict] = []

    def _next(self) -> list[str]:
        if self.calls:
            name, given = self.calls.pop(0)
            given = given(self) if callable(given) else given
            return [_frame("tool_call", tool_call_id=f"c-{len(self.results)}", name=name, input=given)]
        return [_frame("transcript", role="assistant", text="Done.", final=True), _frame("turn_end")]

    def _turn(self) -> list[str]:
        self.calls = self.turns.pop(0) if self.turns else []
        return self._next()

    def react(self, frame: str | bytes) -> list[str] | None:
        if isinstance(frame, bytes):
            return [_frame("user_speech_ended"), *self._turn()]
        sent = json.loads(frame)
        if sent["type"] == "session.start":
            return [_frame("session.started", session_id="s-1", input_sample_rate_hertz=16000,
                           output_sample_rate_hertz=24000, max_session_seconds=480)]  # fmt: skip
        if sent["type"] == "text":
            return self._turn()
        if sent["type"] == "tool_result":
            self.results.append(sent)
            return self._next()
        if sent["type"] == "session.end":
            self.wire.say(_frame("session.ended", reason="client", usage={"usd_cost": "0.01"})).end()
        return None


def _reads() -> talk_tools.Reads:
    """The planner's reads of goals, as the tools' own tests give them, where the name the person called the
    slow goal by finds it."""
    return talk_tools.Reads(
        goals=lambda: [dict(goal) for goal in GOALS],
        goal=lambda goal_id: dict(next(goal for goal in GOALS if goal["id"] == goal_id)),
        plan=lambda goal_id: {"plan": None, "decision": {"says": "This goal has no plan."}},
        search=lambda text: {"goals": [dict(GOALS[0])], "tasks": []} if text == NAME else _search(text),
    )


PAUSE = {
    "id": "POST /v1/goals/{goal_id}/pause",
    "method": "POST",
    "path": "/v1/goals/{goal_id}/pause",
    "says": "Pauses the goal.",
    "takes": {"goal_id": {"kind": "goal"}},
    "changes": True,
    "at_once": True,
}
CANCEL = {**PAUSE, "id": "POST /v1/goals/{goal_id}/cancel", "path": "/v1/goals/{goal_id}/cancel",
          "says": "Cancels the goal.", "at_once": False}  # fmt: skip
CHANGE_ROUTE = {**PAUSE, "id": "POST /v1/goals/{goal_id}/change", "path": "/v1/goals/{goal_id}/change",
                "says": "Plans the change.", "takes": {"goal_id": {"kind": "goal"}, "words": {"kind": "words"}}}  # fmt: skip
RAISE_ROUTE = {**PAUSE, "id": "POST /v1/goals/{goal_id}/budget", "path": "/v1/goals/{goal_id}/budget",
               "says": "Raises the budget.", "takes": {"goal_id": {"kind": "goal"}, "amount": {"kind": "amount"}}}  # fmt: skip
ROUTES = {one["id"]: one for one in (PAUSE, CANCEL, CHANGE_ROUTE, RAISE_ROUTE)}


class Planner:
    """The planner's client: it answers each change with an empty answer."""

    def call(self, work, method, path, query=None, body=None) -> dict:
        return {}


@pytest.fixture
def routes(monkeypatch):
    """The change routes above are the ones `find` returned in every conversation, called through a stand-in client."""
    monkeypatch.setattr(talk_actions, "_entry_of", lambda _session, wanted: ROUTES.get(wanted))
    monkeypatch.setattr(talk_tools.Session, "client", lambda self, service: Planner())


def _yes(saying) -> dict:
    """The input of the call that answers the question the last call came back with."""
    return {"id": saying.results[-1]["result"]["ask"]["id"]}


def _turn(ws, says: str | bytes) -> list:
    """Sends what the person says, then takes each frame up to the end of Muxxy's turn."""
    if isinstance(says, bytes):
        ws.send_bytes(says)
    else:
        ws.send_json({"type": "text", "text": says})
    got = []
    while True:
        message = ws.receive()
        frame = message["bytes"] if message.get("bytes") is not None else json.loads(message["text"])
        got.append(frame)
        if frame == {"type": "turn_end"}:
            return got


def _understood(frames: list) -> list[dict]:
    return [frame for frame in frames if isinstance(frame, dict) and frame.get("type") == "understood"]


def _end(ws) -> dict:
    ws.send_json({"type": "end"})
    return ws.receive_json()


def test_a_checked_call_writes_one_line_with_what_it_was_about_and_how_it_ended(
    served,  # noqa: F811
    talk_lines_in_memory,
    routes,
):
    pause = {"id": PAUSE["id"], "goal": "Export button"}
    gateway = Saying([("do", pause), ("do", pause)])
    with served(gateway, tasks=Tasks(), reads=_reads()).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        _opened(ws)
        frames = _turn(ws, "Pause the export button goal, then pause it again.")
        assert _end(ws)["reason"] == "you"
    ran, refused = [line for _, line in talk_lines_in_memory]
    assert (ran.tool, ran.label, ran.ended) == ("do", "Pauses the goal.", "ran")
    assert (ran.about_kind, ran.about_id, ran.about_title, ran.reason) == ("goal", "g-2", "Export button", "")
    assert ran.says == "Understood: Pauses the goal, 'Export button'. Done."
    # A second change in the same turn did not run, and its line says why in words for the person.
    assert (refused.ended, refused.reason) == ("refused", talk_actions.WHY_NOT_ASKED)
    assert refused.says == f"Understood: Pauses the goal. Not done: {talk_actions.WHY_NOT_ASKED}"
    # The console was sent each line as it was written, and each is kept under the person who talked.
    assert _understood(frames) == [ran.frame("c-0"), refused.frame("c-1")]
    assert ran.frame()["conversation"] == refused.conversation and uuid.UUID(ran.conversation)
    assert [work.for_user for work, _ in talk_lines_in_memory] == [ANA_EMAIL, ANA_EMAIL]


def _with_words(ws) -> list:
    """The person asks for a change in their own words and says yes to it, then asks for more budget: two
    questions and one command run."""
    _opened(ws)
    frames = []
    for says in ("Change the slow one: skip the cache for the nightly job.", "Yes.", "Give it $73.25 more."):
        frames += _turn(ws, says)
    assert _end(ws)["reason"] == "you"
    return frames


CHANGE = {"id": CHANGE_ROUTE["id"], "goal": NAME, "words": WORDS}
WITH_WORDS = ([("do", CHANGE)], [("do", _yes)], [("do", {"id": RAISE_ROUTE["id"], "goal": NAME, "amount": AMOUNT})])


def test_a_change_with_words_or_an_amount_writes_a_line_that_holds_neither(served, talk_lines_in_memory, routes):  # noqa: F811
    with served(Saying(*WITH_WORDS), tasks=Tasks(), reads=_reads()).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        frames = _with_words(ws)
    asked, ran, raised = [line for _, line in talk_lines_in_memory]
    assert [(line.label, line.ended, line.has_words, line.has_amount) for line in (asked, ran, raised)] == [
        ("Plans the change.", "asked", True, False),
        ("Plans the change.", "ran", False, False),
        ("Raises the budget.", "asked", False, True),
    ]
    # The goal is named by the title on its row, never by what the person called it.
    assert {line.about_title for line in (asked, ran, raised)} == {"Speed up the build"}
    assert asked.says == "Understood: Plans the change, 'Speed up the build'. Asked you first."
    kept = json.dumps([dataclasses.asdict(line) for line in (asked, ran, raised)], default=str)
    shown = json.dumps(_understood(frames))
    for value in (WORDS, str(AMOUNT), NAME):
        assert value.casefold() not in kept.casefold() and value.casefold() not in shown.casefold(), value


def test_a_reply_with_no_tool_call_writes_a_line_that_names_no_command(served, talk_lines_in_memory):  # noqa: F811
    with served(Saying([], [])).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        _opened(ws)
        typed, spoken = _turn(ws, "Thanks, that is all."), _turn(ws, b"\x05\x06")
        assert _end(ws)["reason"] == "you"
    lines = [line for _, line in talk_lines_in_memory]
    assert [(line.tool, line.command, line.label, line.about_id, line.ended) for line in lines] == [
        ("", "", "", "", "answered")
    ] * 2
    assert {line.says for line in lines} == {talk_lines.REPLIED}
    # Each comes before the end of Muxxy's turn, as the gateway's speech ended frame and the typed words led to it.
    assert _understood(typed) == [lines[0].frame()] and _understood(spoken) == [lines[1].frame()]
    assert typed[-2:] == [lines[0].frame(), {"type": "turn_end"}]


@pytest.mark.parametrize("calls", [[("do", CHANGE)], []], ids=["a change", "a reply with no tool call"])
def test_a_line_the_person_saw_is_kept_when_they_end_the_conversation_at_once(
    served,  # noqa: F811
    talk_lines_in_memory,
    monkeypatch,
    routes,
    calls: list[tuple[str, dict]],
) -> None:
    """The end of a conversation stops what is still under way, a line's write that has not begun included. The write
    is held back here before it begins: held in its thread, it would finish whatever the conversation did."""
    keep = talk_lines.keep

    async def late(work: Work, line: talk_lines.Line) -> None:
        await asyncio.sleep(0.2)
        await keep(work, line)

    monkeypatch.setattr(talk_lines, "keep", late)
    with served(Saying(calls), tasks=Tasks(), reads=_reads()).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        _opened(ws)
        ws.send_json({"type": "text", "text": "Change the slow one."})
        while (shown := ws.receive_json())["type"] != "understood":
            pass
        ws.send_json({"type": "end"})
        while ws.receive_json()["type"] != "ended":
            pass
    assert [line.says for _, line in talk_lines_in_memory] == [shown["says"]]


def test_a_line_that_cannot_be_kept_leaves_the_conversation_running(served, monkeypatch, caplog):  # noqa: F811
    def broken(work: Work, line: talk_lines.Line) -> None:
        raise RuntimeError("the database went away")

    monkeypatch.setattr(talk_lines, "_write", broken)
    with served(Gateway()).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        _opened(ws)
        frames = _asks(ws, "Next.")
        assert _end(ws)["reason"] == "you"
    # The person still saw what Muxxy understood, and each failure is logged under the line's own name.
    assert [frame["tool"] for frame in _understood(frames)] == ["needs"]
    assert caplog.text.count(f"the {talk_lines.KEEPING} pass failed") == 1


async def test_each_way_a_question_ends_is_one_sentence_for_the_person(session):  # noqa: F811
    conversation = str(uuid.uuid4())

    async def asked(name: str, given: dict) -> talk_lines.Line:
        took = talk_tools.Took()
        result, failed = await talk_tools.answer(session, name, given, took)
        return talk_lines.called(conversation, name, result, failed, took)

    line = await asked("goal", {"name": "Speed up the build"})
    assert (line.ended, line.about_kind, line.about_id) == ("answered", "goal", "g-1")
    assert line.says == "Understood a question about the goal 'Speed up the build', and answered it."
    # With no name, the plan of the goal the conversation is on, by the title on its row.
    line = await asked("plan", {})
    assert line.says == "Understood a question about the plan for 'Speed up the build', and answered it."
    line = await asked("task", {"name": "Add the button"})
    assert (line.about_kind, line.about_id) == ("task", "t-1")
    line = await asked("needs", {})
    assert (line.about_id, line.says) == ("g-1", "Understood a question about what needs you, and answered it.")
    session.page = talk_page.Open("Tasks", "Every task.")
    assert (await asked("page", {})).says == "Understood a question about the page you have open, and answered it."
    line = await asked("goal", {"name": "Export"})
    assert line.says == "Understood a question about a goal. Asked you for more."
    line = await asked("find", {"what": "what the cafeteria serves"})
    assert (line.ended, line.says) == (
        "missed",
        "Understood a question about what Muxxy can do for you. Found nothing.",
    )
    line = await asked("launch", {})
    assert (line.tool, line.ended, line.says) == (
        "",
        "refused",
        f"Understood a question. Not answered: {talk_tools.WHY_NO_TOOL}",
    )

    def broken() -> list[dict]:
        raise RuntimeError("the goal list said: <secret detail>")

    session.reads = talk_tools.Reads(broken, session.reads.goal, session.reads.plan, session.reads.search)
    line = await asked("goals", {})
    assert (line.ended, line.says) == ("failed", f"Understood a question about your goals. {talk_tools.WHY_NOT_READ}")


@pytest.fixture
def table(conn, real_talk_lines):
    """planner.talk_line, with no line of the two people these tests talk as."""
    migrations.apply(conn)
    conn.execute("DELETE FROM planner.talk_line WHERE owner IN (%s, %s)", (ANA_EMAIL, BO_EMAIL))


@pytest.mark.db
def test_a_kept_line_holds_none_of_a_changes_words_or_its_amount(served, conn, table, routes):  # noqa: F811
    with served(Saying(*WITH_WORDS), tasks=Tasks(), reads=_reads()).websocket_connect("/v1/me/talk", headers=ANA) as ws:
        _with_words(ws)
    rows = [row[0] for row in conn.execute("SELECT row_to_json(t)::text FROM planner.talk_line t WHERE owner = %s",
                                           (ANA_EMAIL,))]  # fmt: skip
    assert len(rows) == 3
    for value in (WORDS, str(AMOUNT), NAME):
        assert not any(value.casefold() in row.casefold() for row in rows), value


@pytest.mark.db
def test_the_log_serves_only_the_asking_persons_lines_by_conversation_newest_first(served, conn, table):  # noqa: F811
    ana, bo = Work.from_request(ANA_EMAIL, "member"), Work.from_request(BO_EMAIL, "member")
    older, newer, his = (str(uuid.uuid4()) for _ in range(3))
    began = datetime(2026, 12, 1, 9, tzinfo=UTC)
    took = talk_tools.Took(found=talk_tools.Found("goal", "g-1", "Speed up the build"), command="goals.pause",
                           label="Pause the goal")  # fmt: skip
    written = [
        (ana, talk_lines.replied(older), 0),
        (ana, talk_lines.called(older, "run", {"ran": "Pause the goal"}, False, took), 1),
        (ana, talk_lines.called(newer, "goals", {"count": 0}, False, talk_tools.Took()), 5),
        (bo, talk_lines.replied(his), 3),
    ]
    for work, line, minutes in written:
        talk_lines._write(work, dataclasses.replace(line, at=began + timedelta(minutes=minutes)))
    client = served()

    mine = client.get("/v1/me/talk/log", headers=ANA).json()["conversations"]
    assert [one["conversation"] for one in mine] == [newer, older]
    assert [line["says"] for line in mine[1]["lines"]] == [
        talk_lines.REPLIED,
        "Understood: Pause the goal, 'Speed up the build'. Done.",
    ]
    assert mine[1]["lines"][1] == {
        "at": (began + timedelta(minutes=1)).isoformat(),
        "tool": "run",
        "command": "goals.pause",
        "label": "Pause the goal",
        "about_kind": "goal",
        "about_id": "g-1",
        "about_title": "Speed up the build",
        "ended": "ran",
        "reason": "",
        "has_amount": False,
        "has_words": False,
        "says": "Understood: Pause the goal, 'Speed up the build'. Done.",
        "kind": "change",
        "subject": "Pause the goal",
    }
    theirs = client.get("/v1/me/talk/log", headers=BO).json()["conversations"]
    assert [one["conversation"] for one in theirs] == [his]

    # The row rule holds it whatever the query says: a person reads only their own lines, and writes no other's.
    with db.session(ana, autocommit=True) as held:
        assert {row[0] for row in held.execute("SELECT owner FROM planner.talk_line")} == {ANA_EMAIL}
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="row-level security"):
            held.execute(
                "INSERT INTO planner.talk_line (owner, conversation, ended, says) VALUES (%s, %s, 'answered', 'x') "
                "RETURNING id",
                (BO_EMAIL, uuid.uuid4()),
            )


@pytest.mark.parametrize(
    ("tool", "result", "ended", "says"),
    [
        ("find", {"found": 0}, "missed", "Understood a question about what Muxxy can do for you. Found nothing."),
        (
            "find",
            {"found": 1, "matches": [{"says": "Pauses a goal."}]},
            "answered",
            "Understood a question about what Muxxy can do for you, and answered it.",
        ),
        # A name that fits no goal comes back as a question for the person.
        ("goal", {"found": 0, "tell": "Ask."}, "unclear", "Understood a question about a goal. Asked you for more."),
        # What a route answers may count something of its own.
        ("ask", {"found": 0}, "answered", "Understood a question, and answered it."),
    ],
)
def test_only_a_find_that_finds_nothing_ends_as_a_miss(tool: str, result: dict, ended: str, says: str) -> None:
    line = talk_lines.called(str(uuid.uuid4()), tool, result, False, talk_tools.Took())
    assert (line.tool, line.ended, line.says) == (tool, ended, says)


@pytest.mark.parametrize(
    ("result", "failed", "took", "says"),
    [
        (
            {"a": 1},
            False,
            talk_tools.Took(label="Lists the goals."),
            "Understood a question: Lists the goals, and answered it.",
        ),
        (
            {"error": "x"},
            True,
            talk_tools.Took(label="Lists the goals.", refused="Only a sysadmin can read this."),
            "Understood a question: Lists the goals. Not answered: Only a sysadmin can read this.",
        ),
    ],
)
def test_an_ask_line_says_what_the_route_does_and_holds_no_words(result, failed, took, says):
    line = talk_lines.called(str(uuid.uuid4()), "ask", result, failed, took)
    assert (line.tool, line.says) == ("ask", says)
    assert (line.has_amount, line.has_words) == (False, False)


@pytest.mark.parametrize(
    ("result", "failed", "took", "says"),
    [
        (
            {"ran": "Cancels the goal."},
            False,
            talk_tools.Took(label="Cancels the goal.", found=talk_tools.Found("goal", "g-1", "Export")),
            "Understood: Cancels the goal, 'Export'. Done.",
        ),
        (
            {"ask": {"does": "Cancels the goal."}},
            False,
            talk_tools.Took(label="Cancels the goal.", carried=("words",)),
            "Understood: Cancels the goal. Asked you first.",
        ),
        (
            {"error": "x"},
            True,
            talk_tools.Took(label="Cancels the goal.", refused="You said no."),
            "Understood: Cancels the goal. Not done: You said no.",
        ),
    ],
)
def test_a_do_line_says_what_the_change_does_and_why_it_did_not_run(result, failed, took, says):
    line = talk_lines.called(str(uuid.uuid4()), "do", result, failed, took)
    assert (line.tool, line.says) == ("do", says)


EXPORT = talk_tools.Found("goal", "g-1", "Export")


@pytest.mark.parametrize(
    ("tool", "failed", "took", "kind", "subject"),
    [
        # The title stands beside the subject, so the subject says only what it is the title of.
        ("goal", False, talk_tools.Took(found=EXPORT), "question", "Goal"),
        ("plan", False, talk_tools.Took(found=EXPORT), "question", "Plan"),
        ("goal", False, talk_tools.Took(), "question", "A goal"),
        ("needs", False, talk_tools.Took(found=EXPORT), "question", "What needs you"),
        ("look", False, talk_tools.Took(label="checks"), "question", "Checks"),
        ("ask", False, talk_tools.Took(label="Lists the goals."), "question", "Lists the goals"),
        ("ask", False, talk_tools.Took(), "question", "A question"),
        ("do", False, talk_tools.Took(label="Cancels the goal.", found=EXPORT), "change", "Cancels the goal"),
        ("run", False, talk_tools.Took(label="Pause the goal"), "change", "Pause the goal"),
        ("open", False, talk_tools.Took(label="What it spent."), "page", "What it spent"),
        ("form", False, talk_tools.Took(label="New goal"), "form", "New goal"),
        ("stop_listening", False, talk_tools.Took(), "stop", "Stop listening"),
        # A tool the model made up is named by none, and a question led to it.
        ("launch", True, talk_tools.Took(refused=talk_tools.WHY_NO_TOOL), "question", "A question"),
    ],
)
def test_a_line_says_its_kind_and_what_it_was_about(tool, failed, took, kind, subject):
    shown = talk_lines.called(str(uuid.uuid4()), tool, {}, failed, took).shown()
    assert (shown["kind"], shown["subject"]) == (kind, subject)


def test_a_reply_with_no_tool_call_is_a_kind_of_its_own():
    shown = talk_lines.replied(str(uuid.uuid4())).shown()
    assert (shown["kind"], shown["subject"]) == ("reply", "Something you said")
