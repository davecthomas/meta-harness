"""The form on the person's open page, read and filled in by voice: what the `form` tool tells the model, what it sends
the console, and what New goal is given when a goal asked for by voice is not created.

The console here holds a form as the real one does: a `fill` against an older version changes nothing, and each answer
holds the form as it is then. What the page does with a fill is the console's own tests' (useSpokenForm.test.tsx,
SpokenGoal.test.tsx)."""

import asyncio
import copy
import json
from typing import Any

import pytest

from meta_harness import remote
from meta_harness import work as works
from meta_harness.planner import talk, talk_actions, talk_catalog, talk_form, talk_lines, talk_tools

from .test_talk import Person, _Model

ANA = works.Work.as_user("ana@example.test", role="user")
REPOS = ["acme/web", "acme/api"]
LABELS = [{"value": "muxxy:bootstrap"}, {"value": "export"}]
SPECS = {"files": [{"path": "docs/specs/voice-find.md"}, {"path": "docs/specs/voice-everywhere.md"}]}


def _field(name: str, kind: str, step: int, value: Any = None, **more: Any) -> dict[str, Any]:
    return {
        "name": name,
        "label": name.replace("_", " ").capitalize(),
        "kind": kind,
        "step": step,
        "value": value,
        **more,
    }


# What New goal's form has once it is said what the goal starts from.
STARTS = {
    "describe": [
        _field("repos", "repos", 2, [], choices=[{"value": one} for one in REPOS]),
        _field("statement", "words", 3, "", needed=True, longest=4000),
        _field("label", "choice", 4, "", choices=LABELS),
        _field("max_usd", "amount", 4),
        _field("autonomy", "choice", 4, "standard", choices=[{"value": "full", "words": ["Assertive"]}]),
    ],
    "watch": [
        _field("label", "choice", 3, "", choices=LABELS, needed=True),
        _field("max_usd", "amount", 4, needed=True),
    ],
    "spec": [
        _field("repos", "repos", 2, [], choices=[{"value": one} for one in REPOS], needed=True),
        _field("spec.path", "spec", 3, "", repo="acme/web", needed=True),
        _field("spec.ref", "issues", 3, []),
    ],
    "issues": [
        _field("repos", "repos", 2, [], choices=[{"value": one} for one in REPOS], needed=True),
        _field("tracker", "choice", 2, "jira", choices=[{"value": "jira", "words": ["Jira"]}]),
        _field("refs", "issues", 3, []),
    ],
}
SOURCE = _field(
    "source", "choice", 1, choices=[{"value": one, "words": [f"From {one}"]} for one in STARTS], needed=True
)
SAVE, IMPROVE = "Save and plan", "Improve with AI"


class Page:
    """A console showing New goal's form, or no form when `form` is None. It keeps each frame it is sent."""

    def __init__(self, source: str | None = "describe", form: bool = True, answers: bool = True) -> None:
        self.frames: list[tuple[str, dict[str, Any]]] = []
        self.console = talk_actions.Console(self.send)
        self.answers = answers
        self.version = 1
        # Why the next press does not do its work, and whether a save goes to the goal's page.
        self.why = ""
        self.form: dict[str, Any] | None = None
        if form:
            fields = [dict(SOURCE), *(copy.deepcopy(STARTS[source]) if source else [])]
            fields[0]["value"] = source
            self.form = {
                "name": "New goal",
                "page": talk_actions.NEW_GOAL_PAGE,
                "about": "Export runs",
                "step": 2 if source else 1,
                "steps": [
                    {"step": 1, "question": "What does the goal start from?", "answer": source or "", "lacks": None}
                ],
                "fields": fields,
                "buttons": [{"label": IMPROVE, "why": None}, {"label": SAVE, "why": None, "asks": True}],
                "asks": "",
                "questions": [],
            }

    def tell(self) -> None:
        """The console's own `form` frame."""
        self.console.shows(self.sent())

    def sent(self) -> dict[str, Any] | None:
        return None if self.form is None else copy.deepcopy({**self.form, "version": self.version})

    def value(self, name: str) -> Any:
        return next(one["value"] for one in (self.form or {})["fields"] if one["name"] == name)

    def set(self, name: str, value: Any) -> None:
        """A change by the person's hand, or by a fill."""
        assert self.form is not None
        self.version += 1
        for one in self.form["fields"]:
            if one["name"] == name:
                one["value"] = value
        if name == "source":
            self.form["fields"] = [self.form["fields"][0], *copy.deepcopy(STARTS[value])]

    def fills(self) -> list[dict[str, Any]]:
        return [
            {key: value for key, value in sent.items() if key != "id"} for kind, sent in self.frames if kind == "fill"
        ]

    async def send(self, kind: str, **fields: Any) -> None:
        self.frames.append((kind, fields))
        if kind == "open":
            self.tell()
            talk_actions.answered(self.console, {"type": "opened", "id": fields["id"], "ok": True})
        if kind == "fill" and self.answers:
            changed = self.form is None or fields["version"] != self.version
            why = "" if changed else self.why
            if not changed:
                for name, value in fields["set"].items():
                    self.set(name, value)
                if fields["press"] == SAVE and not why:
                    self.form = None
            came = {"changed": changed, "not_set": [], "pressed": bool(fields["press"]) and not changed, "why": why}
            answer = {"type": "filled", "id": fields["id"], "form": self.sent(), **came}
            talk_actions.answered(self.console, answer)


class Service:
    """The planner's client: a repo's spec files, and every write refused as one the person can fix."""

    def __init__(self) -> None:
        self.writes: list[Any] = []

    def call(self, work, method, path, query=None, body=None):
        if method == "GET":
            return SPECS if path.endswith("/spec-files") else {"repos": [{"name": one} for one in REPOS]}
        self.writes.append(body)
        body = '{"detail": "No repo fits. Pick your repos.", "kind": "yours"}'
        raise remote.Refused("planner", "POST /v1/goals", 422, "No repo fits. Pick your repos.", body)


@pytest.fixture(autouse=True)
def standing(monkeypatch: pytest.MonkeyPatch) -> None:
    async def next_need(session):
        return {"count": 0, "need": None}

    monkeypatch.setattr(talk_tools, "first_need", next_need)


def _session(*entries: dict[str, Any]) -> talk_tools.Session:
    catalog = talk_catalog.Catalog({"planner": lambda: {"hash": "h", "entries": list(entries)}})
    catalog.refresh()
    session = talk_tools.Session(None, catalog=catalog, services={"planner": Service()})
    session.found = {one["id"] for one in entries}
    return session


def _call(page: Page, session: talk_tools.Session | None = None, **given: Any) -> tuple[dict, bool, talk_tools.Took]:
    took = talk_tools.Took()
    call = talk_actions.fill_form(session or _session(), page.console, ANA, given, took)
    result, failed = asyncio.run(call)
    return result, failed, took


def _read(page: Page) -> dict[str, Any]:
    page.tell()
    result, failed, _ = _call(page)
    assert not failed
    return result["form"]


def test_with_no_input_the_tool_gives_the_form_the_console_holds():
    form = _read(Page())
    assert (form["name"], form["open_step"]) == ("New goal", 2)
    assert form["steps"] == [{"step": 1, "question": "What does the goal start from?", "answer": "describe"}]
    by_name = {one["name"]: one for one in form["fields"]}
    # A choice reads as people say it, and only the open step's choices are given.
    assert by_name["source"]["value"] == "From describe" and "choices" not in by_name["source"]
    assert by_name["repos"]["choices"] == REPOS and by_name["statement"]["needed"]
    assert form["buttons"] == [{"press": IMPROVE}, {"press": SAVE}]


def test_a_long_list_is_told_by_its_first_eight_and_how_many_more_there_are():
    page = Page()
    page.form["fields"][1]["choices"] = [{"value": f"acme/r{n}"} for n in range(11)]
    [repos] = [one for one in _read(page)["fields"] if one["name"] == "repos"]
    assert len(repos["choices"]) == 8 and repos["more_choices"] == 3


@pytest.mark.parametrize("given", [{}, {"set": {"statement": "x"}}, {"press": SAVE}])
def test_a_console_with_no_form_open_is_told_so_and_sent_nothing(given: dict[str, Any]):
    page = Page(form=False)
    result, failed, _ = _call(page, **given)
    assert not failed and result == {"tell": talk_form.NO_FORM} and page.frames == []


def test_what_the_person_said_is_matched_with_the_forms_lists_and_sent_as_one_fill():
    page = Page()
    _read(page)
    said = {"repos": ["web"], "label": "muxxy bootstrap", "max_usd": 40, "autonomy": "assertive", "statement": "Go."}
    result, failed, _ = _call(page, set=said)
    values = {
        "repos": ["acme/web"],
        "label": "muxxy:bootstrap",
        "max_usd": 40.0,
        "autonomy": "full",
        "statement": "Go.",
    }
    assert not failed and page.fills() == [{"version": 1, "set": values, "press": ""}]
    assert result["filled"] == ["Repos", "Statement", "Label", "Max usd", "Autonomy"]
    [told] = [one["value"] for one in result["form"]["fields"] if one["name"] == "label"]
    assert told == "muxxy:bootstrap"


def test_a_field_is_known_by_its_label_and_null_empties_it():
    page = Page()
    page.set("max_usd", 40)
    _read(page)
    _call(page, set={"Max USD": None})
    assert page.fills()[0]["set"] == {"max_usd": None}


def test_what_the_goal_starts_from_goes_first_and_then_the_fields_it_brings():
    page = Page(source=None)
    _read(page)
    result, _, _ = _call(page, set={"spec.path": "voice find", "repos": ["web"], "source": "from spec"})
    assert [one["set"] for one in page.fills()] == [
        {"source": "spec"},
        {"repos": ["acme/web"], "spec.path": "docs/specs/voice-find.md"},
    ]
    assert result["filled"] == ["Source", "Repos", "Spec.path"] and "not_filled" not in result


def test_an_issue_key_takes_the_forms_tracker():
    page = Page("issues")
    _read(page)
    _call(page, set={"refs": ["vl-1523"]})
    assert page.fills()[0]["set"] == {"refs": ["jira:VL-1523"]}


@pytest.mark.parametrize(
    ("said", "tells"),
    [
        ({"repos": ["nowhere"]}, {"Repos": "No repo fits that. Ask the person to say it another way."}),
        ({"label": "nothing"}, {"Label": "No choice for Label fits that. Ask the person to say it another way."}),
        ({"taste": "sweet"}, {"taste": talk_form.NOT_ON_FORM}),
        ({"max_usd": "lots"}, {"Max usd": "Max usd does not take that. Ask the person to say it another way."}),
    ],
)
def test_a_value_the_form_does_not_take_is_not_sent_and_nothing_is_pressed(said: dict[str, Any], tells: dict[str, str]):
    page = Page()
    _read(page)
    result, failed, _ = _call(page, set={"statement": "Go.", **said}, press=IMPROVE)
    # What did fit is filled in.
    assert not failed and page.fills() == [{"version": 1, "set": {"statement": "Go."}, "press": ""}]
    assert result["not_filled"] == tells and result["not_done"] == talk_form.NOT_PRESSED
    assert "pressed" not in result


def test_a_choice_whose_list_is_still_being_read_is_not_called_wrong():
    page = Page()
    page.form["fields"][3] |= {"choices": [], "reading": True}
    _read(page)
    result, _, _ = _call(page, set={"label": "export"})
    tell = "The console is still reading the choices for Label. Read the form again, then fill it in."
    assert page.fills() == [] and result["not_filled"] == {"Label": tell}


def test_a_name_that_fits_several_choices_gives_them_to_ask_about():
    page = Page()
    page.form["fields"][3]["choices"] = [{"value": "export-ui"}, {"value": "export-api"}]
    _read(page)
    result, _, _ = _call(page, set={"label": "export"})
    assert page.fills() == [] and result["which"] == ["export-ui", "export-api"]
    assert talk_tools.said_next(_session(), "form", result, False) == ["export-ui", "export-api"]


def test_a_button_that_saves_is_pressed_only_once_the_person_says_yes():
    page = Page()
    _read(page)
    page.console.speaks("Save it and start")
    result, failed, _ = _call(page, press="save and plan")
    assert not failed and result["ask"] == {"press": SAVE, "about": "Export runs"} and page.fills() == []
    assert result["tell"] == talk_form.PRESS_FIRST
    [(kind, asked)] = page.frames
    assert (kind, asked["says"], asked["about"]) == ("ask", f"{SAVE}?", "Export runs")

    # Called again before the person has said anything, it is still not sent.
    result, failed, _ = _call(page, press=SAVE)
    assert failed and page.fills() == []

    page.console.speaks("Yes")
    result, failed, _ = _call(page, press=SAVE)
    assert not failed and page.fills() == [{"version": 1, "set": {}, "press": SAVE, "yes": True}]
    assert result["pressed"] == SAVE and "form" not in result
    assert page.console.asked is None and page.console.form is None


def test_a_no_presses_nothing_and_the_form_stays():
    page = Page()
    _read(page)
    page.console.speaks("Save it")
    _call(page, press=SAVE)
    page.console.speaks("No")
    result, _, took = _call(page, press=SAVE)
    assert result == {"tell": talk_actions.SAID_NO} and took.refused == talk_actions.WHY_NO
    assert page.fills() == [] and page.console.form is not None


def test_a_yes_saves_only_the_form_the_person_was_asked_about():
    page = Page()
    _read(page)
    page.console.speaks("Save it")
    _call(page, press=SAVE)
    # The person changes the form by hand, the model reads it again, and the yes is still to the question before that.
    page.set("max_usd", 90)
    page.tell()
    _call(page)
    page.console.speaks("Yes")
    result, failed, took = _call(page, press=SAVE)
    assert not failed and result["tell"] == talk_form.CHANGED and took.refused == talk_form.WHY_CHANGED
    assert page.form is not None and page.value("max_usd") == 90
    assert page.fills() == [{"version": 1, "set": {}, "press": SAVE, "yes": True}]


def test_why_a_save_did_not_go_through_is_told_with_the_form():
    page = Page()
    _read(page)
    page.why = "You have 3 open goals. End one first."
    page.console.speaks("Save it")
    _call(page, press=SAVE)
    page.console.speaks("Yes")
    result, failed, took = _call(page, press=SAVE)
    assert not failed and result["not_done"] == page.why == took.refused
    assert result["form"]["name"] == "New goal" and "pressed" not in result


def test_a_change_by_hand_wins_over_a_fill_and_the_next_fill_goes_on_from_it():
    page = Page()
    _read(page)
    page.set("statement", "Typed by hand")
    # The planner has the form as it is now. The model has not been told it, so what it asks for was made without it.
    page.tell()
    result, failed, _ = _call(page, set={"statement": "Said"})
    assert not failed and result["tell"] == talk_form.CHANGED and page.value("statement") == "Typed by hand"
    [held] = [one["value"] for one in result["form"]["fields"] if one["name"] == "statement"]
    assert held == "Typed by hand"
    _call(page, set={"max_usd": 5})
    assert page.fills()[-1] == {"version": 2, "set": {"max_usd": 5.0}, "press": ""}


def test_a_form_the_model_has_not_read_is_told_before_it_is_filled_in():
    page = Page()
    page.tell()
    result, _, _ = _call(page, set={"statement": "Go."})
    assert result["tell"] == talk_form.UNREAD and result["form"]["name"] == "New goal" and page.fills() == []
    _call(page, set={"statement": "Go."})
    assert len(page.fills()) == 1


def test_an_answer_to_the_forms_own_question_needs_the_person_to_have_spoken():
    page = Page()
    page.form |= {
        "asks": 'Is this the same work as "Export"?',
        "buttons": [{"label": "No, different", "answers": True}],
    }
    form = _read(page)
    assert talk_tools.said_next(_session(), "form", {"form": form}, False) == ["No, different"]
    _, failed, _ = _call(page, press="No, different")
    assert failed and page.fills() == []
    page.console.speaks("It is different")
    result, _, _ = _call(page, press="No, different")
    assert result["pressed"] == "No, different" and result["tell"] == talk_form.ASKS


@pytest.mark.parametrize("press", ["", SAVE])
def test_a_console_that_does_not_answer_leaves_no_word_that_it_was_done(monkeypatch: pytest.MonkeyPatch, press: str):
    monkeypatch.setattr(talk_actions, "FILLED_WITHIN", 0.01)
    page = Page(answers=False)
    _read(page)
    if press:
        page.console.speaks("Save it")
        _call(page, press=press)
        page.console.speaks("Yes")
        result, failed, took = _call(page, press=press)
        assert failed and result == {"error": talk_actions.CHECK_FIRST} and took.failed
    else:
        result, failed, took = _call(page, set={"statement": "Go."})
        assert failed and result == {"error": talk_form.NO_WORD} and took.failed
    assert page.console.waits == {}


NEW_GOAL = {
    "id": "page:/goals/new",
    "kind": "page",
    "says": "The form for creating a goal.",
    "phrases": ["new goal"],
    "address": talk_actions.NEW_GOAL_PAGE,
    "may_open": True,
}
CREATE = {
    "id": "POST /v1/goals",
    "method": "POST",
    "path": talk_actions.GOAL_PATH,
    "says": "Creates a goal.",
    "phrases": ["create a goal"],
    "takes": {
        "statement": {"kind": "words"},
        "repos": {"kind": "repos"},
        "label": {"kind": "words"},
        "watch": {"kind": "switch"},
        "spec.repo": {"kind": "repo"},
        "spec.path": {"kind": "spec"},
        "max_usd": {"kind": "amount"},
    },
    "changes": True,
}


def test_open_gives_the_form_of_the_page_it_opened():
    page, session = Page(source=None), _session(NEW_GOAL)
    result, failed = asyncio.run(talk_actions.open_page(session, page.console, {"id": NEW_GOAL["id"]}))
    assert not failed and result["opened"] == NEW_GOAL["says"] and result["form"]["open_step"] == 1
    # Opened and read in one call: the next fill goes through.
    _call(page, set={"source": "from watch"})
    assert page.value("source") == "watch"


def _create(page: Page, **given: Any) -> dict[str, Any]:
    """A goal asked for by voice, said yes to and refused by the route."""
    session = _session(CREATE, NEW_GOAL)
    page.console.speaks("Make a goal")
    question, _ = asyncio.run(talk_actions.do(session, page.console, ANA, {"id": CREATE["id"], **given}))
    page.console.speaks("Yes")
    result, failed = asyncio.run(talk_actions.do(session, page.console, ANA, {"id": question["ask"]["id"]}))
    assert failed and result["error"] == "No repo fits. Pick your repos."
    return result


@pytest.mark.parametrize(
    ("asked", "holds"),
    [
        ({"statement": "Add exports."}, {"source": "describe", "statement": "Add exports."}),
        (
            {"statement": "Add exports.", "repos": ["api"], "max_usd": 40},
            {"source": "describe", "statement": "Add exports.", "repos": ["acme/api"], "max_usd": 40.0},
        ),
        ({"label": "export", "watch": True, "max_usd": 25}, {"source": "watch", "label": "export", "max_usd": 25.0}),
        (
            {"statement": "Go.", "spec.path": "voice find", "spec.repo": "web"},
            {"source": "spec", "repos": ["acme/web"], "spec.path": "docs/specs/voice-find.md"},
        ),
    ],
)
def test_a_goal_not_created_opens_new_goal_and_fills_in_what_was_asked_for(
    asked: dict[str, Any], holds: dict[str, Any]
):
    page = Page(source=None)
    result = _create(page, **asked)
    assert result["tell"] == talk_actions.NEW_GOAL_FILLED and result["form"]["name"] == "New goal"
    assert {name: page.value(name) for name in holds} == holds


def test_a_goal_not_created_leaves_a_form_the_person_has_started_as_it_is():
    page = Page("watch")
    result = _create(page, statement="Add exports.")
    assert result["tell"] == talk_actions.NEW_GOAL_OPEN and result["form"]["name"] == "New goal"
    assert page.fills() == [] and page.value("source") == "watch"


@pytest.mark.parametrize(
    ("sent", "read"),
    [
        (None, None),
        ({}, None),
        ({"name": "x"}, None),
        ({"name": "x", "version": "1"}, None),
        ({"name": "x", "version": 2}, 2),
    ],
)
def test_only_a_form_with_a_name_and_a_version_is_one(sent: Any, read: int | None):
    form = talk_form.read(sent)
    assert (form.version if form else None) == read


@pytest.mark.parametrize(
    ("result", "failed", "took", "says", "ended"),
    [
        ({"form": {}}, False, talk_tools.Took(label="New goal"), "Looked at New goal.", talk_lines.ANSWERED),
        (
            {"filled": ["Budget"], "form": {}},
            False,
            talk_tools.Took(label="fill in Budget on New goal"),
            "Understood: fill in Budget on New goal. Done.",
            talk_lines.RAN,
        ),
        (
            {"ask": {"press": SAVE}, "filled": ["Budget"]},
            False,
            talk_tools.Took(label=f"press {SAVE} on New goal"),
            f"Understood: press {SAVE} on New goal. Asked you first.",
            talk_lines.ASKED,
        ),
        (
            {"tell": talk_form.CHANGED},
            False,
            talk_tools.Took(label="fill in Budget on New goal", refused=talk_form.WHY_CHANGED),
            f"Understood: fill in Budget on New goal. Not done: {talk_form.WHY_CHANGED}",
            talk_lines.REFUSED,
        ),
    ],
)
def test_the_line_of_a_form_says_what_was_done_to_it(result, failed, took, says, ended):
    line = talk_lines.called("c-1", "form", result, failed, took)
    assert (line.says, line.ended) == (says, ended)


def test_the_line_names_the_fields_and_never_what_the_person_said():
    page = Page()
    _read(page)
    _, _, took = _call(page, set={"statement": "A secret plan", "max_usd": 40}, press=IMPROVE)
    assert took.label == f"fill in Statement and Max usd and press {IMPROVE} on New goal"


async def test_a_fill_goes_out_on_the_socket_and_the_consoles_answer_comes_back_to_the_model(talk_lines_in_memory):
    """The whole way through the conversation: the console's `form` frame, the model's call, the `fill` it becomes, and
    the `filled` frame that answers it."""
    page = Page()
    held = talk._Held(Person(), _session(), work=ANA)
    held.spoke("Forty dollars")
    model = _Model([{"type": "tool_call", "tool_call_id": "c-1", "name": "form", "input": {"set": {"max_usd": 40}}}])
    assert await talk._taken(held, json.dumps({"type": "form", "form": page.sent()}))
    held.console.read = page.version
    with ANA.run():
        await talk._from_model(held, model)
        while not (sent := [one for one in map(json.loads, held.person.got) if one["type"] == "fill"]):
            await asyncio.sleep(0)
        page.set("max_usd", sent[0]["set"]["max_usd"])
        await talk._taken(held, json.dumps({"type": "filled", "id": sent[0]["id"], "form": page.sent()}))
        await asyncio.gather(*held.runs)
    assert {key: sent[0][key] for key in ("version", "set", "press")} == {
        "version": 1,
        "set": {"max_usd": 40.0},
        "press": "",
    }
    [result] = [frame for frame in model.sent if frame.get("type") == "tool_result"]
    assert result["result"]["filled"] == ["Max usd"] and not result["is_error"]
    assert [line.tool for _, line in talk_lines_in_memory] == ["form"]
