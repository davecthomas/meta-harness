"""The form the person's open page gives a spoken conversation (docs/technical-design.md, "Talk with Muxxy").

A console page that can be filled in by voice gives the conversation its form: the step that is open, what each step
asks and still lacks, each field with its value and its choices, and its buttons. The console sends it in a `form`
frame, again each time it changes, and sends null once no open page has one (console/src/features/speech/form.ts).

This module reads that frame, says what the model is told of it, and holds the `form` tool's words. talk_actions.py
fills the form in and presses its buttons.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from meta_harness.spoken import KINDS

# The tool's name, as the model calls it.
NAME = "form"
# The most choices of one field the model is told: a person hears them.
CHOICES_MOST = 8
FORM_SCHEMA: dict[str, Any] = {
    "name": NAME,
    "description": (
        "The form on the person's open page, such as New goal. With no input it returns the form: the open step, what "
        "each step asks and lacks, its fields and its buttons. `set` fills in fields, and a step that then lacks "
        "nothing opens the next. `press` presses a button, after `set` when both are given. A button that saves is "
        "pressed only once the person has said yes: the first call returns the question to ask."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "set": {
                "type": "object",
                "description": (
                    "The fields to fill in: each field's `name`, with what the person said for it. It replaces what "
                    "the field holds, and null empties the field. A list for a field whose kind is `repos` or `issues`."
                ),
                "additionalProperties": True,
            },
            "press": {"type": "string", "description": "The label of the button to press, as the form gives it."},
        },
    },
}

# What the model is told.
NO_FORM = (
    "No form is open in the person's console. For a new goal, open the page New goal with `find` and `open`. When "
    "`open` returns no form, create the goal with `do`."
)
UNREAD = "Nothing was filled in, since you had not read this form yet. This is what it holds. Call `form` again."
CHANGED = (
    "Nothing was filled in or pressed, because the person changed the form first. This is what it holds now. Go on "
    "from it, and keep what the person changed."
)
NOT_ON_FORM = "The form has no such field now."
NO_BUTTON = "The form has no such button now. Press one it lists."
NOT_PRESSED = "It was not pressed, because not everything was filled in."
NO_WORD = "The console has not said whether the form was filled in. Call `form` with no input to see what it holds now."
PRESS_FIRST = (
    "Not pressed yet. Say what the form holds in one short sentence and ask the person whether to do this. Call "
    "`form` again with only the same `press` once they say yes."
)
ASKS = "The form asks a question now. Ask the person, then press the button that says their answer."

# Why a call did not do what it asked, as the person reads it in what Muxxy understood (talk_lines.py).
WHY_UNREAD = "Muxxy had not read the form yet. It reads it first."
WHY_CHANGED = "You changed the form first, so Muxxy reads it again."
WHY_NO_WORD = "The console did not say whether the form was filled in. Check the screen."


@dataclass(frozen=True)
class Form:
    """One form as the console last sent it."""

    # The form's name, and the address of the page it is on.
    name: str
    page: str
    # Counts the person's changes and Muxxy's own: a fill names the version it was made against.
    version: int
    step: int
    # What the form is for so far, such as the new goal's title.
    about: str
    steps: list[dict[str, Any]]
    # Each field by its name, in the form's order. `kind` is one of `spoken.KINDS`.
    fields: dict[str, dict[str, Any]]
    # Each button by its label.
    buttons: dict[str, dict[str, Any]]
    # A question the form waits on, such as whether a goal is the same work as another.
    asks: str = ""
    # What Improve with AI left open, for the person to answer.
    questions: list[str] = field(default_factory=list)

    def value(self, name: str) -> Any:
        """What a field holds, or None for a field the form does not have now."""
        return (self.fields.get(name) or {}).get("value")


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _rows(value: Any, key: str) -> list[dict[str, Any]]:
    """The dicts of a list that have words under a key."""
    return [one for one in value if isinstance(one, dict) and _text(one.get(key))] if isinstance(value, list) else []


def read(sent: Any) -> Form | None:
    """The form a frame holds, or None when no open page has one. A frame with no name or version holds none."""
    if not isinstance(sent, dict) or not _text(sent.get("name")) or not isinstance(sent.get("version"), int):
        return None
    step = sent.get("step")
    return Form(
        name=_text(sent["name"]),
        page=_text(sent.get("page")),
        version=sent["version"],
        step=step if isinstance(step, int) else 0,
        about=_text(sent.get("about")),
        steps=_rows(sent.get("steps"), "question"),
        fields={one["name"]: one for one in _rows(sent.get("fields"), "name") if one.get("kind") in KINDS},
        buttons={one["label"]: one for one in _rows(sent.get("buttons"), "label")},
        asks=_text(sent.get("asks")),
        questions=[text for one in sent.get("questions") or [] if (text := _text(one))],
    )


def label_of(one: dict[str, Any]) -> str:
    """What the page calls a field, or its name when it gives no label."""
    return _text(one.get("label")) or str(one["name"])


def words_of(choice: dict[str, Any]) -> str:
    """A choice as people say it."""
    said = choice.get("words") or []
    return str(said[0] if said else choice.get("value"))


def _held(one: dict[str, Any]) -> Any:
    """What a field holds, as people say it: a choice by its words, anything else as it is."""
    value = one.get("value")
    if isinstance(value, list):
        return value
    named = [words_of(each) for each in one.get("choices") or [] if each.get("value") == value]
    return named[0] if named else value


def _field(one: dict[str, Any], here: bool) -> dict[str, Any]:
    """A field as the model is told it. here: whether the open step shows it, and then its first choices are told."""
    told = {"name": one["name"], "label": label_of(one), "kind": one["kind"], "step": one.get("step")}
    value = _held(one)
    if value not in (None, "", []):
        told["value"] = value
    if one.get("needed"):
        told["needed"] = True
    choices = one.get("choices") or []
    if here and choices:
        told["choices"] = [words_of(each) for each in choices[:CHOICES_MOST]]
        if len(choices) > CHOICES_MOST:
            told["more_choices"] = len(choices) - CHOICES_MOST
    return told


def told(form: Form) -> dict[str, Any]:
    """The form as the model is told it. A field's text is whole, since a person's answer is added to it."""
    said = {
        "name": form.name,
        "open_step": form.step,
        "steps": [
            {key: one[key] for key in ("step", "question", "answer", "lacks") if one.get(key)} for one in form.steps
        ],
        "fields": [_field(one, one.get("step") == form.step) for one in form.fields.values()],
        "buttons": [
            {"press": label, **({"not_now": one["why"]} if one.get("why") else {})}
            for label, one in form.buttons.items()
        ],
        "asks": form.asks,
        "open_questions": form.questions,
    }
    return {key: value for key, value in said.items() if value not in ("", [])}


def say(form: dict[str, Any]) -> list[str]:
    """What the person can say next about a form as `told` gives it: the answers to its question, else the choices of
    what the open step still needs, else the buttons that can be pressed."""
    ready = [str(one["press"]) for one in form.get("buttons") or [] if not one.get("not_now")]
    if form.get("asks"):
        return ready
    needed = [one for one in form.get("fields") or [] if one.get("needed") and one.get("choices")]
    return [str(each) for each in needed[0]["choices"]] if needed else ready
