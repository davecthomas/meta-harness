"""Every prompt Muxxy sends a model, read from one folder (docs/specs/prompts-in-one-folder.md).

A prompt is a text file in config/prompts, changed by pull request like the code that fills it. Code picks the
prompt and gives the values; the file holds the words:

    prompt = prompts.render("review-v8", repo=repo, title=title, ...)
    prompt.text, prompt.name, prompt.digest

`render` refuses a value the text needs and did not get, and a value the text never uses, so the text and the
code that fills it cannot drift apart. `check_settings` renders every prompt at startup, so a missing or broken
file stops the service with its name.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from pathlib import Path
from string import Template
from typing import TypeVar

from meta_harness import errors

FOLDER = Path(__file__).resolve().parents[2] / "config" / "prompts"
SUFFIX = ".txt"


class PromptError(errors.Fault):
    """A prompt's text and the code that fills it disagree, or the prompt is not in the folder."""


@dataclass(frozen=True)
class Prompt:
    """A filled prompt: the text a model is sent, the prompt's name, and a digest of its file, which says which
    text a call used."""

    name: str
    text: str
    digest: str

    @property
    def used(self) -> str:
        """Which prompt and which text of it a call used, as its cost record keeps it: name@digest."""
        return f"{self.name}@{self.digest}"


# A prompt as text, or as prompts.render returned it.
Text = TypeVar("Text", str, Prompt)


def then(prompt: Text, more: str) -> Text:
    """The prompt with a block after it, a blank line between, or as it is when the block is empty. A rendered
    prompt keeps its name and digest: the block is the charter or the writing rules, each a file of its own."""
    if not more:
        return prompt
    if isinstance(prompt, Prompt):
        return replace(prompt, text=f"{prompt.text}\n\n{more}")
    return f"{prompt}\n\n{more}"


def one_of(name: str, read: tuple[str, ...] | frozenset[str]) -> str:
    """A name a prompt gives the model that the code reads back, such as an action's: refused when the code no
    longer reads it, so a prompt never asks for an answer its parser drops.

    Raises:
        PromptError: The code reads no such name.
    """
    if name not in read:
        raise PromptError(f"a prompt names {name!r}, which the code that reads the answer does not know")
    return name


def path(name: str) -> Path:
    """Where the prompt's file is."""
    return FOLDER / f"{name}{SUFFIX}"


def exists(name: str) -> bool:
    """Whether the folder holds a prompt of that name."""
    return bool(name) and "/" not in name and path(name).is_file()


def source(name: str) -> str:
    """The prompt's file as written, with its placeholders.

    Raises:
        PromptError: No prompt of that name is in the folder.
    """
    if not exists(name):
        raise PromptError(f"There is no prompt {name}. Add {name}{SUFFIX} to config/prompts, or name one it holds.")
    return path(name).read_text(encoding="utf-8")


def needs(name: str) -> frozenset[str]:
    """The values the prompt's text uses."""
    return frozenset(Template(source(name)).get_identifiers())


def render(name: str, /, **values: str) -> Prompt:
    """The prompt filled with the values, which must be exactly the ones its text uses.

    Raises:
        PromptError: No prompt of that name is in the folder, or the values are not the ones its text uses.
    """
    text = source(name)
    template = Template(text)
    used = set(template.get_identifiers())
    missing, unused = sorted(used - values.keys()), sorted(values.keys() - used)
    if missing or unused:
        said = "; ".join(
            part
            for part in (
                f"it uses {', '.join(missing)}, which the code did not give" if missing else "",
                f"the code gave {', '.join(unused)}, which it never uses" if unused else "",
            )
            if part
        )
        raise PromptError(f"The prompt {name} and its code disagree: {said}. Change one to match the other.")
    return Prompt(name=name, text=template.substitute(values).strip(), digest=digest(text))


def digest(text: str) -> str:
    """A short digest of a prompt's file: equal for equal text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def names() -> list[str]:
    """Every prompt in the folder."""
    return sorted(p.stem for p in FOLDER.glob(f"*{SUFFIX}"))


def check_settings() -> None:
    """Raises RuntimeError when the folder is missing or a prompt in it is empty or cannot be filled, naming
    the file to fix."""
    if not FOLDER.is_dir():
        raise RuntimeError(f"There is no prompts folder at {FOLDER}. Restore config/prompts")
    for name in names():
        try:
            text = source(name)
            template = Template(text)
            if not text.strip():
                raise ValueError("it is empty")
            if not template.is_valid():
                raise ValueError("a $ in it is neither a value's name nor written $$")
            render(name, **{value: "x" for value in template.get_identifiers()})
        except (OSError, ValueError, PromptError) as err:
            raise RuntimeError(f"config/prompts/{name}{SUFFIX} cannot be used: {err}. Fix the file") from err
